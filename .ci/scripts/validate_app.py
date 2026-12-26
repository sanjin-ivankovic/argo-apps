#!/usr/bin/env python3
"""
Validate one ArgoCD application directory. In this order:
  1. vendored charts (VENDORED_APPS): the committed copy matches its pin
  2. homelab charts: each pinned chart's cosign signature verifies
  3. kustomize build --enable-helm <dir> | kubeconform -strict -summary
  4. every container in the render requests cpu and memory

Step 3 catches:
  - kustomize build errors (missing files, broken patches, bad helm
    chart references, etc.)
  - kubernetes schema violations (missing required fields, wrong
    types, unknown kinds without skip-kinds)

ci-base provides what it reads from the environment; `make validate-app` sets
the same for local runs: KUBECONFORM_KUBERNETES_VERSION (required),
CRDS_CATALOG_DIR and COSIGN_PUB.

Usage:
  python3 .ci/scripts/validate_app.py apps/user/memos
  python3 .ci/scripts/validate_app.py apps/infra/longhorn
"""

import argparse
import os
import subprocess
import sys
from pathlib import Path

import yaml

# CRD schemas live in the datreeio/CRDs-catalog snapshot baked into ci-base
# at /opt/crds-catalog (homelab/ci-components .ci/docker/Dockerfile,
# CRDS_CATALOG_REF).
# kubeconform reads them via -schema-location. The only kind we still skip
# is CustomResourceDefinition itself — kubeconform can't validate the
# embedded openAPIV3Schema fields shipped by upstream charts (argo-cd,
# cert-manager, etc.), and those CRDs are maintained by chart authors so
# re-validating them here adds no signal.
SKIP_KINDS = ["CustomResourceDefinition"]

# Local path the Dockerfile extracts the catalog snapshot into. CRDS_CATALOG_DIR
# overrides it for local runs (`make crds-catalog` fetches the same snapshot).
DEFAULT_CRDS_CATALOG_DIR = "/opt/crds-catalog"

# Apps whose chart is committed under <app>/charts/<name>-<version>/<name>/.
# Their OCI source is the in-cluster Harbor, which depends on them, so a
# render-time pull would deadlock a cold bootstrap. kustomize falls back to
# pulling silently when the copy does not match the pinned version (e.g.
# after a Renovate bump), so a mismatch fails here instead.
VENDORED_APPS = {"apps/data/postgresql", "apps/data/valkey"}

# helm-charts CI signs every chart it publishes with the Vault Transit key
# (cosign, no transparency log, hence --rekor-threshold=0). Each pinned homelab
# chart must verify against the key's public half, baked into ci-base, so an
# unsigned or foreign chart fails before ArgoCD renders it. COSIGN_PUB
# overrides the key path for local runs (helm-charts/cosign.pub).
HOMELAB_CHART_REPO = "oci://registry.example.com/example-org/helm-charts"
DEFAULT_COSIGN_PUB = "/opt/ci/config/cosign.pub"

# Every container must request cpu and memory. The scheduler scores a
# container without requests as 100m CPU and 200Mi, and the descheduler counts
# it as zero, so one unrequested workload skews both and the workers drift
# apart. Init containers are not checked: they finish before the pod is
# scheduled against its neighbours' load.
WORKLOAD_KINDS = {"Deployment", "StatefulSet", "DaemonSet", "ReplicaSet", "Job", "CronJob", "Pod"}

# Seconds for one kustomize build (chart pulls included) or kubeconform run.
RENDER_TIMEOUT = 180


class ManifestLoader(yaml.SafeLoader):
    """SafeLoader that reads a bare "=" (Grafana dashboards, rules) as a string.

    YAML resolves it to the value tag, which SafeLoader cannot construct.
    """


ManifestLoader.add_constructor("tag:yaml.org,2002:value", lambda _loader, node: str(node.value))


def is_vendored(app_path: Path) -> bool:
    """Match on the resolved path, so ./apps/... or an absolute path counts too."""
    return app_path.resolve() in {Path(app).resolve() for app in VENDORED_APPS}


def helm_charts(app_path: Path) -> list[dict]:
    """Return the helmCharts entries of an app's kustomization."""
    kust = yaml.safe_load((app_path / "kustomization.yaml").read_text()) or {}
    return kust.get("helmCharts") or []


def check_vendored(app_path: Path) -> str | None:
    """Return an error when a vendored app's chart copy misses its pin."""
    for chart in helm_charts(app_path):
        name, version = chart["name"], str(chart["version"])
        chart_yaml = app_path / "charts" / f"{name}-{version}" / name / "Chart.yaml"
        if not chart_yaml.is_file():
            return f"missing {chart_yaml}"
        found = str(yaml.safe_load(chart_yaml.read_text()).get("version"))
        if found != version:
            return f"{chart_yaml} is version {found}, kustomization pins {version}"
        stale = [
            d.name
            for d in (app_path / "charts").iterdir()
            if d.is_dir() and d.name.startswith(f"{name}-") and d.name != f"{name}-{version}"
        ]
        if stale:
            return f"stale vendored copies next to {name}-{version}: {', '.join(stale)}"
    return None


def _pod_spec(doc: dict) -> dict:
    spec = doc.get("spec") or {}
    if doc["kind"] == "Pod":
        return spec
    if doc["kind"] == "CronJob":
        spec = ((spec.get("jobTemplate") or {}).get("spec")) or {}
    return ((spec.get("template") or {}).get("spec")) or {}


def homelab_charts(app_path: Path) -> list[str]:
    """Return the registry refs of the homelab charts an app pins."""
    return [
        f"{HOMELAB_CHART_REPO.removeprefix('oci://')}/{c['name']}:{c['version']}"
        for c in helm_charts(app_path)
        if str(c.get("repo", "")).rstrip("/") == HOMELAB_CHART_REPO
    ]


def unsigned_charts(refs: list[str], key: str) -> list[tuple[str, str]]:
    """Return (ref, reason) for each ref whose signature does not verify against key.

    The reason is cosign's last stderr line, so a registry, DNS or auth
    failure reads as itself instead of as a missing signature.
    """
    failed = []
    for ref in refs:
        try:
            result = subprocess.run(
                ["cosign", "verify", "--key", key, "--rekor-threshold=0", ref],
                capture_output=True,
                text=True,
                timeout=120,
            )
        except subprocess.TimeoutExpired:
            failed.append((ref, "cosign timed out after 120 s"))
            continue
        if result.returncode != 0:
            lines = [line for line in (result.stderr or "").splitlines() if line.strip()]
            failed.append((ref, lines[-1] if lines else f"cosign exited {result.returncode}"))
    return failed


def missing_requests(manifests: str) -> list[str]:
    """Return '<Kind>/<name>/<container>' for containers without cpu or memory requests."""
    missing = []
    for doc in yaml.load_all(manifests, Loader=ManifestLoader):
        if not isinstance(doc, dict) or doc.get("kind") not in WORKLOAD_KINDS:
            continue
        name = (doc.get("metadata") or {}).get("name", "?")
        for container in _pod_spec(doc).get("containers") or []:
            key = f"{doc['kind']}/{name}/{container.get('name', '?')}"
            requests = (container.get("resources") or {}).get("requests") or {}
            if not ("cpu" in requests and "memory" in requests):
                missing.append(key)
    return missing


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "app_dir",
        help="Path to an app directory containing kustomization.yaml",
    )
    parser.add_argument(
        "--kubernetes-version",
        # ci-base sets KUBECONFORM_KUBERNETES_VERSION from its KUBERNETES_VERSION
        # ARG; make validate-app reads the same ARG for local runs.
        default=os.environ.get("KUBECONFORM_KUBERNETES_VERSION"),
        help="Kubernetes API version kubeconform validates against",
    )
    args = parser.parse_args()

    if not args.kubernetes_version:
        print(
            "[validate_app] no Kubernetes version: set KUBECONFORM_KUBERNETES_VERSION "
            "or pass --kubernetes-version (make validate-app sets it)",
            file=sys.stderr,
        )
        return 1

    app_path = Path(args.app_dir)
    if not (app_path / "kustomization.yaml").is_file():
        print(f"[validate_app] {app_path} has no kustomization.yaml", file=sys.stderr)
        return 1

    catalog_dir = os.environ.get("CRDS_CATALOG_DIR", DEFAULT_CRDS_CATALOG_DIR)
    if not Path(catalog_dir).is_dir():
        print(f"[validate_app] no CRD schema catalog at {catalog_dir}", file=sys.stderr)
        print("fix: make crds-catalog, or set CRDS_CATALOG_DIR", file=sys.stderr)
        return 1

    print(f"=== {app_path} ===")

    if is_vendored(app_path):
        problem = check_vendored(app_path)
        if problem:
            print(f"vendored chart out of step: {problem}", file=sys.stderr)
            print(f"fix: make vendor-chart APP={app_path}", file=sys.stderr)
            return 1

    charts = homelab_charts(app_path)
    if charts:
        key = os.environ.get("COSIGN_PUB", DEFAULT_COSIGN_PUB)
        try:
            failed = unsigned_charts(charts, key)
        except FileNotFoundError:
            print("cosign not found on PATH (ci-base ships it)", file=sys.stderr)
            return 1
        if failed:
            print(f"charts that do not verify against {key}:", file=sys.stderr)
            for ref, reason in failed:
                print(f"  {ref}: {reason}", file=sys.stderr)
            return 1

    # 1. kustomize build → captured manifest stream
    try:
        built = subprocess.run(
            ["kustomize", "build", "--enable-helm", str(app_path)],
            check=True,
            capture_output=True,
            text=True,
            timeout=RENDER_TIMEOUT,
        )
    except subprocess.CalledProcessError as e:
        print(f"kustomize build failed for {app_path}:", file=sys.stderr)
        print(e.stderr, file=sys.stderr)
        return 1
    except subprocess.TimeoutExpired:
        print(f"kustomize build timed out after {RENDER_TIMEOUT} s for {app_path}", file=sys.stderr)
        return 1

    # 2. kubeconform on the stdin manifest stream.
    # -schema-location is given twice: first the built-in catalog
    # (default = stock Kubernetes APIs), then the baked datreeio/CRDs-catalog
    # snapshot. kubeconform tries them in order — stock kinds resolve first,
    # CRDs fall through to the catalog. A missing schema becomes a hard
    # error (no silent skip) so a catalog regression surfaces immediately.
    catalog_template = (
        f"{catalog_dir}/{{{{.Group}}}}/{{{{.ResourceKind}}}}_"
        "{{.ResourceAPIVersion}}.json"
    )
    skip_arg = ",".join(SKIP_KINDS)
    try:
        subprocess.run(
            [
                "kubeconform",
                "-strict",
                "-summary",
                "-kubernetes-version",
                args.kubernetes_version,
                "-schema-location",
                "default",
                "-schema-location",
                catalog_template,
                "-skip",
                skip_arg,
                "-",
            ],
            input=built.stdout,
            check=True,
            text=True,
            timeout=RENDER_TIMEOUT,
        )
    except subprocess.CalledProcessError:
        print(f"kubeconform reported errors for {app_path} (listed above)", file=sys.stderr)
        return 1
    except subprocess.TimeoutExpired:
        print(f"kubeconform timed out after {RENDER_TIMEOUT} s for {app_path}", file=sys.stderr)
        return 1

    # 3. Resource requests on every container.
    unrequested = missing_requests(built.stdout)
    if unrequested:
        print(f"containers without cpu and memory requests in {app_path}:", file=sys.stderr)
        for key in unrequested:
            print(f"  {key}", file=sys.stderr)
        print("fix: set resources.requests (size from 7-day p95 usage)", file=sys.stderr)
        return 1

    print(f"OK {app_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
