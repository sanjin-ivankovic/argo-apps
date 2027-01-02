#!/usr/bin/env python3
"""
Show what a merge request changes in the cluster: render every changed app
at the MR's merge base and at its head, and diff the manifests per resource.

Writes the full report to --output and prints it, colored and cut to
LOG_LINES, to the job log. A change is never a failure; only a render error
exits 1 (validate:apps reports the same error for the head).

The version labels of a resource itself are left out: a chart bump changes
them everywhere. In a pod template they count, because there they restart the
pods; the summary lists every workload that restarts. The values of a rendered Secret are replaced by a hash, so a chart
that generates one does not publish it in the report.

Usage:
  python3 .ci/scripts/diff_apps.py --output rendered-diff.txt
"""

import argparse
import difflib
import hashlib
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

import detect_apps
from validate_app import RENDER_TIMEOUT, ManifestLoader

LOG_LINES = 1500
NOISE_LABELS = ("helm.sh/chart", "app.kubernetes.io/version", "chart")
ROLLING_KINDS = ("Deployment", "StatefulSet", "DaemonSet")

Key = tuple[str, str, str]


class RenderError(Exception):
    """kustomize could not build an app."""


class ReadableDumper(yaml.SafeDumper):
    """Multi-line strings as blocks, so a ConfigMap diffs line by line."""


def _represent_str(dumper: yaml.SafeDumper, value: str) -> yaml.Node:
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style="|" if "\n" in value else None)


ReadableDumper.add_representer(str, _represent_str)
ReadableDumper.ignore_aliases = lambda *_: True


def touched_apps(files: list[str]) -> list[str]:
    """App dirs of the changed files, deleted ones included."""
    parts = [Path(f).parts for f in files]
    return sorted({"/".join(p[:3]) for p in parts if len(p) > 3 and p[0] == detect_apps.APPS_ROOT})


def render(app_dir: Path) -> str:
    """The manifests of an app, or an empty string when the dir is not one."""
    if not detect_apps.is_app_dir(app_dir):
        return ""
    try:
        run = subprocess.run(
            ["kustomize", "build", "--enable-helm", str(app_dir)],
            capture_output=True, text=True, timeout=RENDER_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        raise RenderError(f"kustomize build timed out after {RENDER_TIMEOUT} s") from None
    if run.returncode != 0:
        raise RenderError(run.stderr.strip())
    return run.stdout


def clean(doc: dict) -> None:
    labels = (doc.get("metadata") or {}).get("labels") or {}
    for label in NOISE_LABELS:
        labels.pop(label, None)


def redact(doc: dict) -> None:
    if doc.get("kind") != "Secret":
        return
    for field in ("data", "stringData"):
        for key, value in (doc.get(field) or {}).items():
            digest = hashlib.sha256(str(value).encode()).hexdigest()[:12]
            doc[field][key] = f"<redacted sha256:{digest}>"


def resources(manifests: str) -> dict[Key, dict]:
    out = {}
    for doc in yaml.load_all(manifests, Loader=ManifestLoader):
        if not isinstance(doc, dict):
            continue
        clean(doc)
        redact(doc)
        meta = doc.get("metadata") or {}
        out[(doc.get("kind", "?"), meta.get("namespace", ""), meta.get("name", "?"))] = doc
    return out


def images(node: object) -> set[str]:
    if isinstance(node, dict):
        found = {node["image"]} if isinstance(node.get("image"), str) else set()
        return found.union(*(images(v) for v in node.values()))
    if isinstance(node, list):
        return set().union(*(images(v) for v in node))
    return set()


def label(key: Key) -> str:
    kind, namespace, name = key
    return f"{kind} {namespace}/{name}" if namespace else f"{kind} {name}"


def restarts(old: dict, new: dict) -> bool:
    def template(doc: dict) -> object:
        return (doc.get("spec") or {}).get("template")

    return new.get("kind") in ROLLING_KINDS and template(old) != template(new)


def dump(doc: dict | None) -> list[str]:
    if doc is None:
        return []
    return yaml.dump(doc, Dumper=ReadableDumper, sort_keys=True, width=1000).splitlines()


def compare(app: str, old: dict[Key, dict], new: dict[Key, dict]) -> list[str]:
    """Report lines for one app: a summary, then one diff per resource."""
    removed = sorted(old.keys() - new.keys())
    added = sorted(new.keys() - old.keys())
    changed = sorted(k for k in old.keys() & new.keys() if old[k] != new[k])
    lines = [f"=== {app}: {len(changed)} changed, {len(added)} added, {len(removed)} removed ==="]
    if old and not new:
        lines.append("WARNING: the app is gone. ArgoCD deletes all its resources, PVCs included.")
    lines += [f"  removed  {label(k)}" for k in removed]
    lines += [f"  added    {label(k)}" for k in added]
    lines += [f"  changed  {label(k)}" for k in changed]
    lines += [f"  restarts {label(k)}" for k in changed if restarts(old[k], new[k])]
    before, after = images(list(old.values())), images(list(new.values()))
    lines += [f"  image -  {i}" for i in sorted(before - after)]
    lines += [f"  image +  {i}" for i in sorted(after - before)]
    for key in changed + added + removed:
        diff = difflib.unified_diff(
            dump(old.get(key)), dump(new.get(key)),
            f"main: {label(key)}", f"MR: {label(key)}", lineterm="",
        )
        lines += ["", *diff]
    return [*lines, ""]


def color(line: str) -> str:
    if line.startswith(("===", "---", "+++")):
        return f"\033[1m{line}\033[0m"
    if line.startswith(("-", "WARNING", "  removed", "  restarts", "  image -")):
        return f"\033[31m{line}\033[0m"
    if line.startswith(("+", "  added", "  image +")):
        return f"\033[32m{line}\033[0m"
    return line


def report(apps: list[str], base_tree: Path) -> tuple[list[str], bool]:
    lines, ok = [], True
    for app in apps:
        try:
            old, new = resources(render(base_tree / app)), resources(render(Path(app)))
        except RenderError as e:
            lines += [f"=== {app}: render failed ===", str(e), ""]
            ok = False
            continue
        if old and new and (base_tree / app / "config.yaml").is_file() and not Path(app, "config.yaml").is_file():
            lines.append(f"WARNING: {app}/config.yaml is gone. ArgoCD deletes the app and all its resources, PVCs included.")
        lines += compare(app, old, new)
    return lines, ok


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True, help="File for the full report")
    args = parser.parse_args()

    base = detect_apps.diff_base()
    if base is None:
        print("[diff_apps] no base commit to compare with", file=sys.stderr)
        return 1
    apps = touched_apps(detect_apps.changed_files() or [])
    with tempfile.TemporaryDirectory() as tmp:
        tree = Path(tmp) / "base"
        added = detect_apps.git("worktree", "add", "--quiet", "--detach", str(tree), base)
        if added.returncode != 0:
            print(f"[diff_apps] git worktree: {added.stderr.strip()}", file=sys.stderr)
            return 1
        try:
            lines, ok = report(apps, tree)
        finally:
            detect_apps.git("worktree", "remove", "--force", str(tree))

    lines = lines or ["No app is changed."]
    Path(args.output).write_text("\n".join(lines) + "\n")
    print("\n".join(color(line) for line in lines[:LOG_LINES]))
    if len(lines) > LOG_LINES:
        print(f"... {len(lines) - LOG_LINES} more lines in {args.output} (job artifact)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
