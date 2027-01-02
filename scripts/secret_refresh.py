#!/usr/bin/env python3
"""
Bring a changed Vault value to the pods that use it: refresh every
ExternalSecret that reads the path, then restart the workloads that use the
resulting Secrets. Lists both and asks before it changes anything.

Reads no secret value, neither from Vault nor from the cluster. Uses the
current kubectl context.

Usage:
  python3 scripts/secret_refresh.py k8s/<namespace>/<secret> [--dry-run]
"""

import argparse
import json
import subprocess
import sys
import time

SYNC_TIMEOUT = 60
ROLLOUT_TIMEOUT = "5m"
# Restarted first, each one awaited: the other workloads connect to them.
DATA_NAMESPACES = ("postgresql", "valkey")


def kubectl(*args: str) -> str:
    run = subprocess.run(["kubectl", *args], capture_output=True, text=True)
    if run.returncode != 0:
        sys.exit(f"kubectl {' '.join(args[:3])}: {run.stderr.strip()}")
    return run.stdout


def items(kinds: str) -> list[dict]:
    return json.loads(kubectl("get", kinds, "--all-namespaces", "-o", "json"))["items"]


def vault_paths(es: dict) -> set[str]:
    spec = es["spec"]
    paths = {d["remoteRef"]["key"] for d in spec.get("data") or []}
    return paths | {d["extract"]["key"] for d in spec.get("dataFrom") or [] if "extract" in d}


def secret_names(node: object) -> set[str]:
    """Names of the Secrets a pod spec reads, as env, envFrom or volume."""
    names: set[str] = set()
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("secretKeyRef", "secretRef", "secret") and isinstance(value, dict):
                names.add(value.get("name") or value.get("secretName") or "")
            names |= secret_names(value)
    elif isinstance(node, list):
        for value in node:
            names |= secret_names(value)
    return names - {""}


def ident(obj: dict) -> tuple[str, str]:
    return obj["metadata"]["namespace"], obj["metadata"]["name"]


def refresh(external: list[dict]) -> None:
    """Force a sync and wait until each ExternalSecret reports a new one."""
    stamp = str(time.time_ns())
    for es in external:
        namespace, name = ident(es)
        kubectl("-n", namespace, "annotate", "externalsecret", name, f"force-sync={stamp}", "--overwrite")
    for es in external:
        namespace, name = ident(es)
        before = es.get("status", {}).get("refreshTime")
        deadline = time.monotonic() + SYNC_TIMEOUT
        while True:
            status = json.loads(kubectl("-n", namespace, "get", "externalsecret", name, "-o", "json")).get("status", {})
            ready = next((c for c in status.get("conditions") or [] if c["type"] == "Ready"), {})
            if status.get("refreshTime") != before and ready.get("status") == "True":
                print(f"refreshed  {namespace}/{name}")
                break
            if time.monotonic() > deadline:
                sys.exit(f"{namespace}/{name} did not sync: {ready.get('message', 'no status')}. Nothing was restarted.")
            time.sleep(1)


def restart(workloads: list[dict]) -> None:
    for w in workloads:
        namespace, name = ident(w)
        target = f"{w['kind'].lower()}/{name}"
        kubectl("-n", namespace, "rollout", "restart", target)
        if namespace in DATA_NAMESPACES:
            kubectl("-n", namespace, "rollout", "status", target, f"--timeout={ROLLOUT_TIMEOUT}")
    for w in workloads:
        namespace, name = ident(w)
        kubectl("-n", namespace, "rollout", "status", f"{w['kind'].lower()}/{name}", f"--timeout={ROLLOUT_TIMEOUT}")
        print(f"restarted  {w['kind']} {namespace}/{name}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Refresh a changed Vault value and restart its consumers.")
    parser.add_argument("path", help="Vault path, k8s/<namespace>/<secret>")
    parser.add_argument("--dry-run", action="store_true", help="only list what would be refreshed and restarted")
    args = parser.parse_args()
    path = args.path.strip("/").removeprefix("kv/")

    external = [es for es in items("externalsecrets") if path in vault_paths(es)]
    if not external:
        sys.exit(f"no ExternalSecret reads {path}")
    secrets = {(es["metadata"]["namespace"], es["spec"].get("target", {}).get("name") or es["metadata"]["name"]) for es in external}

    workloads, parked = [], []
    for w in items("deployments,statefulsets,daemonsets"):
        namespace = w["metadata"]["namespace"]
        if any((namespace, s) in secrets for s in secret_names(w["spec"]["template"]["spec"])):
            (parked if w["spec"].get("replicas") == 0 else workloads).append(w)
    workloads.sort(key=lambda w: (ident(w)[0] not in DATA_NAMESPACES, ident(w)))

    print(f"Vault path: {path}")
    for es in external:
        print("  refresh  ExternalSecret {}/{}".format(*ident(es)))
    for w in workloads:
        print("  restart  {} {}/{}".format(w["kind"], *ident(w)))
    for w in parked:
        print("  skip     {} {}/{} (0 replicas)".format(w["kind"], *ident(w)))
    if not workloads:
        print("  no running workload uses it in its pod spec")
    if args.dry_run:
        return 0

    if input("Continue? [y/N] ").strip().lower() != "y":
        print("Nothing changed.")
        return 1
    refresh(external)
    restart(workloads)
    return 0


if __name__ == "__main__":
    sys.exit(main())
