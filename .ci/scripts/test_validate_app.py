"""Tests for the checks validate_app.py runs around the render."""

import subprocess
import sys
from pathlib import Path

import pytest
import yaml

import validate_app
from validate_app import (
    check_vendored,
    homelab_charts,
    missing_requests,
    unsigned_charts,
)


@pytest.fixture(autouse=True)
def kubernetes_version(monkeypatch):
    # ci-base always sets it; main() refuses to run without one.
    monkeypatch.setenv("KUBECONFORM_KUBERNETES_VERSION", "1.37.4")


def make_app(tmp_path: Path, pin: str, copies: dict[str, str]) -> Path:
    app = tmp_path / "apps/data/postgresql"
    app.mkdir(parents=True)
    (app / "kustomization.yaml").write_text(
        yaml.safe_dump({"helmCharts": [{"name": "postgresql", "version": pin}]})
    )
    for dirname, version in copies.items():
        chart = app / "charts" / dirname / "postgresql"
        chart.mkdir(parents=True)
        (chart / "Chart.yaml").write_text(yaml.safe_dump({"version": version}))
    return app


def test_matching_copy_passes(tmp_path):
    app = make_app(tmp_path, "1.1.0", {"postgresql-1.1.0": "1.1.0"})
    assert check_vendored(app) is None


def test_missing_copy_fails(tmp_path):
    app = make_app(tmp_path, "1.2.0", {"postgresql-1.1.0": "1.1.0"})
    assert "missing" in check_vendored(app)


def test_wrong_version_inside_copy_fails(tmp_path):
    app = make_app(tmp_path, "1.1.0", {"postgresql-1.1.0": "1.0.9"})
    assert "kustomization pins 1.1.0" in check_vendored(app)


def test_stale_copy_fails(tmp_path):
    app = make_app(
        tmp_path,
        "1.1.0",
        {"postgresql-1.1.0": "1.1.0", "postgresql-1.0.0": "1.0.0"},
    )
    assert "stale vendored copies" in check_vendored(app)


@pytest.mark.parametrize("form", ["{app}", "./{app}/", "{cwd}/{app}"])
def test_main_checks_the_vendored_copy(tmp_path, monkeypatch, capsys, form):
    make_app(tmp_path, "1.2.0", {"postgresql-1.1.0": "1.1.0"})
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CRDS_CATALOG_DIR", str(tmp_path))
    arg = form.format(app="apps/data/postgresql", cwd=tmp_path)
    monkeypatch.setattr(sys, "argv", ["validate_app.py", arg])
    assert validate_app.main() == 1
    assert "vendored chart out of step" in capsys.readouterr().err


def workload(kind: str, containers: list[dict], name: str = "app") -> str:
    pod = {"containers": containers}
    if kind == "Pod":
        spec = pod
    elif kind == "CronJob":
        spec = {"jobTemplate": {"spec": {"template": {"spec": pod}}}}
    else:
        spec = {"template": {"spec": pod}}
    return yaml.safe_dump({"kind": kind, "metadata": {"name": name}, "spec": spec})


REQUESTED = {"name": "main", "resources": {"requests": {"cpu": "10m", "memory": "32Mi"}}}


def test_requested_containers_pass():
    docs = "---\n".join(workload(k, [REQUESTED]) for k in ("Deployment", "StatefulSet", "DaemonSet", "Job", "CronJob", "Pod"))
    assert missing_requests(docs) == []


def test_container_without_requests_is_reported():
    docs = workload("Deployment", [REQUESTED, {"name": "sidecar"}])
    assert missing_requests(docs) == ["Deployment/app/sidecar"]


def test_cpu_only_request_is_reported():
    docs = workload("CronJob", [{"name": "main", "resources": {"requests": {"cpu": "10m"}}}])
    assert missing_requests(docs) == ["CronJob/app/main"]


def test_init_containers_and_other_kinds_are_ignored():
    deploy = yaml.safe_load(workload("Deployment", [REQUESTED]))
    deploy["spec"]["template"]["spec"]["initContainers"] = [{"name": "init"}]
    docs = yaml.safe_dump(deploy) + "---\n" + yaml.safe_dump({"kind": "ConfigMap", "metadata": {"name": "x"}})
    assert missing_requests(docs) == []


def test_bare_equals_sign_does_not_break_parsing():
    docs = "kind: ConfigMap\nmetadata: {name: x}\ndata:\n  ops: [=, '!=']\n---\n" + workload("Deployment", [{"name": "main"}])
    assert missing_requests(docs) == ["Deployment/app/main"]


def write_kustomization(tmp_path: Path, charts: list[dict]) -> Path:
    (tmp_path / "kustomization.yaml").write_text(yaml.safe_dump({"helmCharts": charts}))
    return tmp_path


def test_homelab_charts_lists_only_the_homelab_registry(tmp_path):
    app = write_kustomization(
        tmp_path,
        [
            {"name": "searxng", "repo": "oci://registry.example.com/example-org/helm-charts", "version": "2.1.6"},
            {"name": "loki", "repo": "https://grafana.github.io/helm-charts", "version": "6.0.0"},
        ],
    )
    assert homelab_charts(app) == ["registry.example.com/example-org/helm-charts/searxng:2.1.6"]


def test_homelab_charts_without_helm_charts_is_empty(tmp_path):
    (tmp_path / "kustomization.yaml").write_text(yaml.safe_dump({"resources": ["a.yaml"]}))
    assert homelab_charts(tmp_path) == []


class FakeRun:
    """Stands in for subprocess.run: refs in `bad` fail verification."""

    def __init__(self, bad: dict[str, str]):
        self.bad = bad
        self.calls: list[list[str]] = []

    def __call__(self, cmd, **_kwargs):
        self.calls.append(cmd)
        stderr = self.bad.get(cmd[-1], "")
        return type("Result", (), {"returncode": 1 if cmd[-1] in self.bad else 0, "stderr": stderr})()


def test_unsigned_charts_reports_only_failures_with_cosign_reason(monkeypatch):
    fake = FakeRun(bad={"r/b:1": "Getting signatures\nError: no signatures found\n"})
    monkeypatch.setattr(validate_app.subprocess, "run", fake)
    assert unsigned_charts(["r/a:1", "r/b:1"], "/k.pub") == [("r/b:1", "Error: no signatures found")]
    assert fake.calls[0] == ["cosign", "verify", "--key", "/k.pub", "--rekor-threshold=0", "r/a:1"]


def test_unsigned_charts_without_stderr_reports_exit_code(monkeypatch):
    monkeypatch.setattr(validate_app.subprocess, "run", FakeRun(bad={"r/a:1": ""}))
    assert unsigned_charts(["r/a:1"], "/k.pub") == [("r/a:1", "cosign exited 1")]


def test_unsigned_charts_reports_timeout(monkeypatch):
    def timeout(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(validate_app.subprocess, "run", timeout)
    assert unsigned_charts(["r/a:1"], "/k.pub") == [("r/a:1", "cosign timed out after 120 s")]


def test_main_reports_missing_cosign(tmp_path, monkeypatch, capsys):
    app = write_kustomization(
        tmp_path, [{"name": "x", "version": "1.0.0", "repo": validate_app.HOMELAB_CHART_REPO}]
    )

    def missing(*_args, **_kwargs):
        raise FileNotFoundError("cosign")

    monkeypatch.setattr(validate_app.subprocess, "run", missing)
    monkeypatch.setenv("CRDS_CATALOG_DIR", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["validate_app.py", str(app)])
    assert validate_app.main() == 1
    assert "cosign not found" in capsys.readouterr().err


def test_main_fails_without_crds_catalog(tmp_path, monkeypatch, capsys):
    app = write_kustomization(tmp_path, [])
    monkeypatch.setenv("CRDS_CATALOG_DIR", str(tmp_path / "missing"))
    monkeypatch.setattr(sys, "argv", ["validate_app.py", str(app)])
    assert validate_app.main() == 1
    assert "no CRD schema catalog" in capsys.readouterr().err


def test_main_fails_without_kustomization(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["validate_app.py", str(tmp_path / "apps/user/typo")])
    assert validate_app.main() == 1
    assert "has no kustomization.yaml" in capsys.readouterr().err


def test_main_fails_without_kubernetes_version(tmp_path, monkeypatch, capsys):
    app = write_kustomization(tmp_path, [])
    monkeypatch.delenv("KUBECONFORM_KUBERNETES_VERSION", raising=False)
    monkeypatch.setattr(sys, "argv", ["validate_app.py", str(app)])
    assert validate_app.main() == 1
    assert "no Kubernetes version" in capsys.readouterr().err


@pytest.mark.parametrize("content", ["", "helmCharts:\n"])
def test_kustomization_without_charts_passes(tmp_path, content):
    (tmp_path / "kustomization.yaml").write_text(content)
    assert check_vendored(tmp_path) is None
    assert homelab_charts(tmp_path) == []


@pytest.mark.parametrize("tool", ["kustomize", "kubeconform"])
def test_main_names_the_app_on_timeout(tmp_path, monkeypatch, capsys, tool):
    (tmp_path / "kustomization.yaml").write_text("")

    def fake(cmd, **kwargs):
        if cmd[0] == tool:
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(validate_app.subprocess, "run", fake)
    monkeypatch.setenv("CRDS_CATALOG_DIR", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["validate_app.py", str(tmp_path)])
    assert validate_app.main() == 1
    err = capsys.readouterr().err
    assert tool in err and "timed out after 180 s" in err and str(tmp_path) in err


@pytest.mark.parametrize(
    ("failing", "render", "code", "message"),
    [
        (None, workload("Deployment", [REQUESTED]), 0, "OK "),
        ("kustomize", "", 1, "kustomize build failed"),
        ("kubeconform", "", 1, "kubeconform reported errors"),
        (None, workload("Deployment", [{"name": "bare"}]), 1, "Deployment/app/bare"),
    ],
    ids=["valid", "kustomize-fails", "kubeconform-fails", "no-requests"],
)
def test_main_result_per_step(tmp_path, monkeypatch, capsys, failing, render, code, message):
    write_kustomization(tmp_path, [])

    def fake(cmd, **_kwargs):
        if cmd[0] == failing:
            raise subprocess.CalledProcessError(1, cmd, stderr="boom")
        return subprocess.CompletedProcess(cmd, 0, render, "")

    monkeypatch.setattr(validate_app.subprocess, "run", fake)
    monkeypatch.setenv("CRDS_CATALOG_DIR", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["validate_app.py", str(tmp_path)])
    assert validate_app.main() == code
    captured = capsys.readouterr()
    assert message in captured.out + captured.err
