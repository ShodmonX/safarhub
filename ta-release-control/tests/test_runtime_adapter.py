from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from ta_release_control.deploy import HookRuntime


RUNTIME_PATH = next(path for path in (
    Path("/workspace/ta-infrastructure/scripts/release/runtime.py"),
    Path("/opt/safarhub/hooks/runtime.py"),
) if path.is_file())
SPEC = importlib.util.spec_from_file_location("safarhub_release_runtime", RUNTIME_PATH)
runtime = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runtime)

COMMIT = "a" * 40
TREE = "b" * 40
DIGEST = "sha256:" + "c" * 64
OLD_DIGEST = "sha256:" + "d" * 64


@pytest.fixture
def deploy(monkeypatch):
    service = runtime.ComposeService.__new__(runtime.ComposeService)
    service.environment = "test"
    service.service_name = "ta-admin"
    service.config = {
        "image_repository": "ghcr.io/example/ta-admin",
        "project": "ta-test-admin",
        "compose_file": "/opt/safarhub/hooks/compose.admin.yml",
        "app_service": "admin-api",
        "migrator_service": "admin-migrator",
    }
    service.image_repository = service.config["image_repository"]
    service.app = service.config["app_service"]
    service.image = f"{service.image_repository}@{DIGEST}"
    events = []
    metadata = {"image_digest": DIGEST, "contract_hash": "sha256:" + "e" * 64,
                "migration_revision": "003_driver_review_capability"}
    request = {"service": "ta-admin", "test_commit_sha": COMMIT, "tree_sha": TREE,
               "test_deployment_id": "test-123"}
    monkeypatch.setattr(service, "artifact", lambda _commit, _tree: metadata)
    monkeypatch.setattr(service, "compose", lambda *args: "previous" if args[:2] == ("ps", "--quiet") else "")
    monkeypatch.setattr(runtime, "run", lambda *args: json.dumps([{
        "Config": {"Image": f"{service.image_repository}@{OLD_DIGEST}"},
    }]))
    monkeypatch.setattr(service, "migrate", lambda _metadata: events.append("migrate"))
    monkeypatch.setattr(service, "switch", lambda: events.append(f"switch:{service.image}"))
    monkeypatch.setattr(service, "readiness", lambda: events.append("readiness"))
    monkeypatch.setattr(service, "smoke", lambda: events.append("smoke"))
    return service, request, metadata, events


def test_admin_test_receipt_fails_closed_and_restores_previous_image_when_host_smoke_missing(deploy):
    service, request, _metadata, events = deploy
    new_image = service.image

    result = service.test_deploy(request)

    assert result["smoke_result"] == "failed"
    assert events == ["migrate", f"switch:{new_image}", "readiness", "smoke",
                      f"switch:{service.image_repository}@{OLD_DIGEST}"]


def test_other_test_services_keep_existing_smoke_behavior_without_host_command(deploy):
    service, request, _metadata, events = deploy
    service.service_name = request["service"] = "ta-raw-ingest"

    result = service.test_deploy(request)

    assert result["smoke_result"] == "passed"
    assert events == ["migrate", f"switch:{service.image}", "readiness", "smoke"]


@pytest.mark.parametrize("argv", [
    "/bin/true", [], [""], ["/bin/true", 5], ["relative-command"], ["/bad\x00path"], ["/opt/smoke", "bad\narg"],
])
def test_admin_test_receipt_rejects_malformed_host_smoke_argv_and_rolls_back(deploy, argv):
    service, request, _metadata, events = deploy
    service.config["test_host_smoke_command"] = argv

    result = service.test_deploy(request)

    assert result["smoke_result"] == "failed"
    assert events[-1] == f"switch:{service.image_repository}@{OLD_DIGEST}"


def test_admin_test_receipt_rejects_unbounded_host_smoke_timeout(deploy, monkeypatch):
    service, request, _metadata, events = deploy
    service.config["test_host_smoke_command"] = ["/opt/safarhub/test-smoke/admin-browser"]
    service.config["test_host_smoke_timeout_seconds"] = 901
    monkeypatch.setattr(runtime.subprocess, "run", lambda *_args, **_kwargs: pytest.fail("must fail before launch"))

    result = service.test_deploy(request)

    assert result["smoke_result"] == "failed"
    assert events[-1] == f"switch:{service.image_repository}@{OLD_DIGEST}"


def test_admin_test_receipt_requires_host_smoke_after_standard_smoke_and_passes_authoritative_identity(
    deploy, monkeypatch,
):
    service, request, _metadata, events = deploy
    service.config["test_host_smoke_command"] = ["/opt/safarhub/test-smoke/admin-browser"]
    calls = []

    def run(argv, **kwargs):
        events.append("host-smoke")
        calls.append((argv, kwargs))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(runtime.subprocess, "run", run)
    monkeypatch.setenv("SAFARHUB_TEST_FIXTURE_PASSWORD", "must-not-reach-child")
    result = service.test_deploy(request)

    assert result["smoke_result"] == "passed"
    assert events == ["migrate", f"switch:{service.image}", "readiness", "smoke", "host-smoke"]
    argv, kwargs = calls[0]
    assert argv == service.config["test_host_smoke_command"]
    assert kwargs["shell"] is False
    assert kwargs["check"] is True
    assert kwargs["stdout"] == subprocess.DEVNULL
    assert kwargs["stderr"] == subprocess.DEVNULL
    assert kwargs["timeout"] == 600
    assert kwargs["env"]["SAFARHUB_TEST_IMAGE_DIGEST"] == DIGEST
    assert kwargs["env"]["SAFARHUB_TEST_COMMIT_SHA"] == COMMIT
    assert kwargs["env"]["SAFARHUB_TEST_TREE_SHA"] == TREE
    assert kwargs["env"]["SAFARHUB_TEST_MIGRATION_REVISION"] == "003_driver_review_capability"
    assert "SAFARHUB_TEST_FIXTURE_PASSWORD" not in kwargs["env"]


def test_admin_test_receipt_rolls_back_when_host_smoke_exits_unsuccessfully(deploy, monkeypatch):
    service, request, _metadata, events = deploy
    new_image = service.image
    service.config["test_host_smoke_command"] = ["/opt/safarhub/test-smoke/admin-browser"]

    def fail(*_args, **_kwargs):
        events.append("host-smoke")
        raise subprocess.CalledProcessError(1, "admin-browser", stderr="secret-bearing output")

    monkeypatch.setattr(runtime.subprocess, "run", fail)
    result = service.test_deploy(request)

    assert result["smoke_result"] == "failed"
    assert events == ["migrate", f"switch:{new_image}", "readiness", "smoke", "host-smoke",
                      f"switch:{service.image_repository}@{OLD_DIGEST}"]
    assert "secret-bearing output" not in json.dumps(result)


@pytest.mark.parametrize("service,stage,expected_timeout", [
    ("ta-admin", "test-deploy", 3600),
    ("ta-admin", "migrate", 900),
    ("ta-raw-ingest", "test-deploy", 900),
])
def test_hook_runtime_preserves_admin_browser_smoke_and_rollback_budget(
    tmp_path, monkeypatch, service, stage, expected_timeout,
):
    hook_directory = tmp_path / service
    hook_directory.mkdir()
    (hook_directory / stage).touch()
    runtime = HookRuntime({}, {service: hook_directory})
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(stdout=b"{}")

    monkeypatch.setattr(subprocess, "run", run)

    assert runtime._execute(service, stage, {}, output=True) == {}
    assert len(calls) == 1
    assert calls[0][1]["timeout"] == expected_timeout
