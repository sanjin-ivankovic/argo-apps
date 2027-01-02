"""Tests for diff_apps.py on manifests; the renders themselves run in CI."""

from pathlib import Path

import diff_apps

DEPLOY = """
apiVersion: apps/v1
kind: Deployment
metadata:
  name: memos
  namespace: memos
  labels: {{helm.sh/chart: memos-{chart}, app: memos}}
spec:
  template:
    metadata:
      labels: {{app: memos}}
    spec:
      containers:
        - name: memos
          image: memos:{image}
"""
SECRET = """
apiVersion: v1
kind: Secret
metadata: {{name: s, namespace: memos}}
data: {{password: {value}}}
"""


def diff(old: str, new: str) -> str:
    return "\n".join(diff_apps.compare("apps/user/memos", diff_apps.resources(old), diff_apps.resources(new)))


def test_chart_label_alone_is_no_change():
    out = diff(DEPLOY.format(chart="1.0.0", image="1"), DEPLOY.format(chart="1.1.0", image="1"))
    assert "0 changed, 0 added, 0 removed" in out


def test_pod_template_label_restarts_the_workload():
    old = DEPLOY.format(chart="1.0.0", image="1")
    out = diff(old, old.replace("labels: {app: memos}", "labels: {app: memos, app.kubernetes.io/version: '2'}"))
    assert "restarts Deployment memos/memos" in out


def test_replica_change_does_not_restart():
    old = DEPLOY.format(chart="1.0.0", image="1")
    out = diff(old, old.replace("spec:\n  template", "spec:\n  replicas: 2\n  template"))
    assert "1 changed" in out and "restarts" not in out


def test_image_change_is_listed_and_diffed():
    out = diff(DEPLOY.format(chart="1.0.0", image="1"), DEPLOY.format(chart="1.1.0", image="2"))
    assert "changed  Deployment memos/memos" in out
    assert "image -  memos:1" in out
    assert "image +  memos:2" in out
    assert "\n-      - image: memos:1" in out


def test_secret_values_are_hashed():
    out = diff(SECRET.format(value="b2xkLXZhbHVl"), SECRET.format(value="bmV3LXZhbHVl"))
    assert "changed  Secret memos/s" in out
    assert "b2xkLXZhbHVl" not in out and "bmV3LXZhbHVl" not in out


def test_removed_app_warns_about_its_volumes():
    out = diff(DEPLOY.format(chart="1.0.0", image="1"), "")
    assert "1 removed" in out
    assert "PVCs included" in out


def test_configmap_diffs_line_by_line():
    cm = "apiVersion: v1\nkind: ConfigMap\nmetadata: {{name: c}}\ndata:\n  f: |\n    one\n    {}\n    three\n"
    out = diff(cm.format("two"), cm.format("2"))
    assert "-    two" in out and "+    2" in out and "-    one" not in out


def test_touched_apps_includes_deleted_dirs():
    files = ["apps/user/gone/config.yaml", "apps/user/memos/base/a.yaml", "apps/README.md", "docs/a/b/c.md"]
    assert diff_apps.touched_apps(files) == ["apps/user/gone", "apps/user/memos"]


def test_deleted_config_yaml_warns(tmp_path, monkeypatch):
    app = "apps/user/memos"
    base, head = tmp_path / "base", tmp_path / "head"
    for tree in (base, head):
        (tree / app).mkdir(parents=True)
    (base / app / "config.yaml").touch()
    monkeypatch.chdir(head)
    monkeypatch.setattr(diff_apps, "render", lambda _dir: DEPLOY.format(chart="1", image="1"))
    lines, ok = diff_apps.report([app], base)
    assert ok
    assert "config.yaml is gone" in lines[0]


def test_render_error_is_reported(monkeypatch):
    def fail(_dir):
        raise diff_apps.RenderError("no such chart")

    monkeypatch.setattr(diff_apps, "render", fail)
    lines, ok = diff_apps.report(["apps/user/memos"], Path("/nonexistent"))
    assert not ok
    assert "no such chart" in lines
