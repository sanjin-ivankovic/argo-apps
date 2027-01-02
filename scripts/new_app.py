#!/usr/bin/env python3
"""
Create apps/<tier>/<name>/ for a homelab chart: config.yaml, kustomization.yaml,
values.yaml, the lan route and, with --secret, an ExternalSecret. The version
defaults to the newest one in Harbor. The Service and port of the route come
from the rendered chart.

Writes files only; prints the steps that are left.

Usage:
  python3 scripts/new_app.py <name> [--tier user|services] [--version X.Y.Z]
                             [--service NAME:PORT] [--secret]
"""

import argparse
import re
import subprocess
import sys
from pathlib import Path

import yaml

REPO = "oci://registry.example.com/example-org/helm-charts"
DOMAIN = "example.com"
WAVES = {"services": "5", "user": "6"}
ROOT = Path(__file__).resolve().parent.parent

CONFIG = """\
---
# Application metadata consumed by argocd/apps-set.yaml (git files generator).
namespace: {name}
syncWave: "{wave}"
createNamespace: true
"""

KUSTOMIZATION = """\
---
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization

namespace: {name}

helmCharts:
  - name: {name}
    repo: {repo}
    version: {version}
    releaseName: {name}
    namespace: {name}
    valuesFile: values.yaml

resources:
  - ingress/ingressroute.yaml
"""

VALUES = """\
---
priorityClassName: normal-priority

# Schedule on any worker node.
affinity:
  nodeAffinity:
    requiredDuringSchedulingIgnoredDuringExecution:
      nodeSelectorTerms:
        - matchExpressions:
            - key: node-role.kubernetes.io/worker
              operator: Exists

resources:
  requests:
    cpu: "{cpu}"
    memory: "{memory}"
"""

INGRESSROUTE = """\
---
apiVersion: traefik.io/v1alpha1
kind: IngressRoute
metadata:
  name: {name}-ingressroute
  namespace: {name}
spec:
  entryPoints:
    - lan
  routes:
    - kind: Rule
      match: Host(`{name}.{domain}`)
      services:
        - kind: Service
          name: {service}
          port: {port}
"""

EXTERNAL_SECRET = """\
---
apiVersion: external-secrets.io/v1
kind: ExternalSecret
metadata:
  name: {name}-secret
  namespace: {name}
spec:
  refreshInterval: 1h
  secretStoreRef:
    kind: ClusterSecretStore
    name: vault
  target:
    name: {name}-secret
    creationPolicy: Owner
  dataFrom:
    - extract:
        key: k8s/{name}/{name}-secret
"""


def helm(*args: str) -> str:
    try:
        run = subprocess.run(["helm", *args], capture_output=True, text=True, timeout=120)
    except (FileNotFoundError, subprocess.TimeoutExpired) as e:
        sys.exit(f"helm {args[0]}: {e}")
    if run.returncode != 0:
        sys.exit(f"helm {' '.join(args[:2])}: {run.stderr.strip()}")
    return run.stdout


def services(manifests: str) -> list[tuple[str, int]]:
    """(name, port) of every port of every Service in the render."""
    return [
        (doc["metadata"]["name"], port["port"])
        for doc in yaml.safe_load_all(manifests)
        if doc and doc.get("kind") == "Service"
        for port in doc["spec"].get("ports") or []
    ]


def pick_service(found: list[tuple[str, int]], wanted: str | None) -> tuple[str, int]:
    choices = ", ".join(f"{n}:{p}" for n, p in found) or "none"
    if wanted:
        match = [s for s in found if f"{s[0]}:{s[1]}" == wanted]
        if not match:
            sys.exit(f"--service {wanted}: the chart has {choices}")
        return match[0]
    if len(found) != 1:
        sys.exit(f"cannot tell which Service to route to, pass --service (the chart has: {choices})")
    return found[0]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("name", help="app name: directory, namespace, chart, release and hostname")
    parser.add_argument("--tier", choices=sorted(WAVES), default="user")
    parser.add_argument("--version", help="chart version (default: the newest)")
    parser.add_argument("--service", help="NAME:PORT, for a chart with several Services or ports")
    parser.add_argument("--secret", action="store_true", help="add an ExternalSecret <name>-secret")
    args = parser.parse_args()
    name = args.name

    if not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,51}[a-z0-9])?", name):
        parser.error("name must be lowercase letters, digits and dashes")
    # The Application name is the directory name alone, whatever the tier.
    if taken := sorted(ROOT.glob(f"apps/*/{name}")):
        sys.exit(f"{taken[0].relative_to(ROOT)} already exists")

    pin = ["--version", args.version] if args.version else []
    chart = f"{REPO}/{name}"
    version = yaml.safe_load(helm("show", "chart", chart, *pin))["version"]
    defaults = yaml.safe_load(helm("show", "values", chart, "--version", version)) or {}
    service, port = pick_service(
        services(helm("template", name, chart, "--version", version, "--namespace", name)), args.service
    )
    requests = (defaults.get("resources") or {}).get("requests") or {}
    fields = {
        "name": name, "wave": WAVES[args.tier], "repo": REPO, "version": version, "domain": DOMAIN,
        "service": service, "port": port,
        "cpu": requests.get("cpu", "25m"), "memory": requests.get("memory", "128Mi"),
    }

    files = {
        "config.yaml": CONFIG,
        "kustomization.yaml": KUSTOMIZATION,
        "values.yaml": VALUES,
        "ingress/ingressroute.yaml": INGRESSROUTE,
    }
    if args.secret:
        files["kustomization.yaml"] += f"  - secrets/{name}-secret-external-secret.yaml\n"
        files[f"secrets/{name}-secret-external-secret.yaml"] = EXTERNAL_SECRET
        if "existingSecret" in defaults:
            files["values.yaml"] += '\nexistingSecret: "{name}-secret"\n'

    app = Path("apps") / args.tier / name
    for path, template in files.items():
        target = ROOT / app / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(template.format(**fields))
        print(f"created {app / path}")

    steps = [f"set the app's own values in {app}/values.yaml (helm show values {chart} --version {version})"]
    if args.secret:
        steps.append(f"write the secret: vault kv put -mount=kv k8s/{name}/{name}-secret <key>=-")
        if "existingSecret" not in defaults:
            steps.append(f"point the chart at the Secret {name}-secret (it has no existingSecret value)")
    steps += [
        f"DNS: add {name} next to the other apps in proxmox-infra ansible/configs/technitium.yml",
        "docs: README.md, docs/ARCHITECTURE.md and docs/APPLICATIONS.md list the apps",
        f"make validate-app APP={app}",
        "a week after the merge, set the requests from real usage",
    ]
    print(f"\n{name} {version}, https://{name}.{DOMAIN} -> {service}:{port} (LAN only)\n\nLeft to do:")
    for number, step in enumerate(steps, 1):
        print(f"  {number}. {step}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
