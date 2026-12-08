#!/usr/bin/env python3
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from ta_release_control.test_receipts import COMMIT, DIGEST, IDENTIFIER, match


def run(*arguments):
    return subprocess.run(["docker", *arguments], check=True, timeout=240, capture_output=True, text=True).stdout.strip()


class ComposeService:
    def __init__(self, config, request):
        self.environment = config["environment"]
        if self.environment not in {"test", "prod"}:
            raise ValueError("release hook requires a dedicated test or prod host")
        self.service_name = request["service"]
        self.config = config["services"][self.service_name]
        self.image_repository = self.config["image_repository"]
        self.compose_cmd = ("compose", "--project-name", self.config["project"], "--file", self.config["compose_file"])
        self.app = self.config["app_service"]
        self.image = self.immutable_image(request["image_digest"]) if "image_digest" in request else None

    def immutable_image(self, digest):
        if not match(DIGEST, digest):
            raise ValueError("expected an OCI digest")
        return f"{self.image_repository}@{digest}"

    def compose(self, *arguments):
        if self.image is None:
            raise ValueError("release requires an immutable image")
        environment = os.environ | {"SAFARHUB_RELEASE_IMAGE": self.image, "SAFARHUB_ENV": self.environment}
        return subprocess.run(["docker", *self.compose_cmd, *arguments], env=environment, check=True,
                              capture_output=True, timeout=240, text=True).stdout.strip()

    def artifact(self, commit, tree):
        if not match(COMMIT, commit):
            raise ValueError("expected a validated test commit")
        tag = f"{self.image_repository}:sha-{commit}"
        run("pull", tag)
        image = json.loads(run("image", "inspect", tag))[0]
        labels = image["Config"]["Labels"]
        if labels["org.opencontainers.image.revision"] != commit or labels["org.safarhub.tree"] != tree:
            raise ValueError("image labels disagree with the protected test source")
        digest = next(ref.split("@", 1)[1] for ref in image["RepoDigests"] if ref.startswith(f"{self.image_repository}@"))
        self.image = self.immutable_image(digest)
        if not match(DIGEST, labels["org.safarhub.contract"]):
            raise ValueError("image is missing the contract hash")
        heads = run("run", "--rm", "--network", "none", self.image, *self.config["migration_heads_command"]).splitlines()
        revision = heads[0].split()[0] if len(heads) == 1 and heads[0] else ""
        if not match(IDENTIFIER, revision):
            raise ValueError("image must have a single owner migration head")
        return {"image_digest": digest, "contract_hash": labels["org.safarhub.contract"], "migration_revision": revision}

    def migrate(self, request):
        self.compose("run", "--rm", "--no-deps", self.config["migrator_service"],
                     *self.config["migration_command"], request["migration_revision"])

    def switch(self):
        self.compose("up", "--detach", "--no-deps", "--wait", "--wait-timeout", "90", "--force-recreate", self.app)

    def readiness(self):
        ids = self.compose("ps", "--quiet", self.app).splitlines()
        if len(ids) != 1:
            raise ValueError("release service does not have exactly one active container")
        container = json.loads(run("inspect", ids[0]))[0]
        if container["Config"]["Image"] != self.image or container["State"].get("Health", {}).get("Status") != "healthy":
            raise ValueError("the approved image is not healthy")

    def stop(self):
        ids = self.compose("ps", "--quiet", self.app).splitlines()
        if any(json.loads(run("inspect", container_id))[0]["Config"]["Image"] == self.image for container_id in ids):
            self.compose("stop", self.app)

    def smoke(self):
        self.compose("exec", "-T", self.app, *self.config["smoke_command"])

    def test_host_smoke(self, request, metadata):
        command = self.config.get("test_host_smoke_command")
        if command is None and self.service_name == "ta-admin":
            raise ValueError("ta-admin test deployment requires a host-owned browser smoke command")
        if command is None:
            return
        if type(command) is not list or not 1 <= len(command) <= 32:
            raise ValueError("invalid host smoke argv")
        if any(type(argument) is not str or not argument or len(argument) > 4096
               or any(ord(char) < 32 or ord(char) == 127 for char in argument)
               for argument in command):
            raise ValueError("invalid host smoke argv")
        if not Path(command[0]).is_absolute():
            raise ValueError("invalid host smoke argv")
        timeout = self.config.get("test_host_smoke_timeout_seconds", 600)
        if type(timeout) is not int or not 1 <= timeout <= 900:
            raise ValueError("invalid host smoke timeout")
        environment = {
            "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "HOME": "/tmp",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "TZ": "UTC",
            "SAFARHUB_TEST_IMAGE_DIGEST": metadata["image_digest"],
            "SAFARHUB_TEST_COMMIT_SHA": request["test_commit_sha"],
            "SAFARHUB_TEST_TREE_SHA": request["tree_sha"],
            "SAFARHUB_TEST_MIGRATION_REVISION": metadata["migration_revision"],
        }
        subprocess.run(command, check=True, shell=False, timeout=timeout, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, env=environment)

    def test_deploy(self, request):
        if self.environment != "test":
            raise ValueError("test deployment requires an isolated test host")
        metadata = self.artifact(request["test_commit_sha"], request["tree_sha"])
        result = "failed"
        previous = self.compose("ps", "--quiet", self.app)
        previous_image = json.loads(run("inspect", previous))[0]["Config"]["Image"] if previous else None
        attempted_switch = False
        try:
            self.migrate(metadata)
            attempted_switch = True
            self.switch()
            self.readiness()
            self.smoke()
            self.test_host_smoke(request, metadata)
            result = "passed"
        except (ValueError, subprocess.SubprocessError, OSError):
            if attempted_switch:
                if previous_image and previous_image.startswith(f"{self.image_repository}@"):
                    self.image = self.immutable_image(previous_image.split("@", 1)[1])
                    self.switch()
                else:
                    self.compose("stop", self.app)
        return metadata | {"smoke_result": result}

    def preflight(self, request):
        if self.environment != "prod":
            raise ValueError("production preflight requires a production host")
        candidate_id = request["candidate_id"]
        if not match(r"[a-f0-9]{64}", candidate_id):
            raise ValueError("invalid candidate evidence ID")
        evidence = json.loads((Path(self.config["evidence_dir"]) / f"{candidate_id}.json").read_bytes())
        if any(evidence.get(field) != request[field] for field in ("candidate_id", "image_digest", "contract_hash", "migration_revision")):
            raise ValueError("launch evidence does not apply to the candidate")
        required = {"source_authorization", "contract_compatibility", "expand_migration", "restore_drill", "environment_isolation", "acceptance_scenarios"}
        if set(evidence.get("verified", {})) != required or not all(isinstance(ref, str) and ref.strip() for ref in evidence["verified"].values()):
            raise ValueError("launch evidence is incomplete")
        observed = datetime.fromisoformat(evidence["valid_until"])
        if observed.utcoffset() is None or datetime.now(UTC) >= observed:
            raise ValueError("launch evidence has expired")
        run("pull", self.image)


def main():
    stage = Path(sys.argv[0]).name
    request = json.load(sys.stdin)
    config = json.loads(Path(os.environ["SAFARHUB_RUNTIME_CONFIG"]).read_bytes())
    service = ComposeService(config, request)
    if stage == "preflight":
        service.preflight(request)
    elif stage == "migrate":
        service.migrate(request)
    elif stage == "switch":
        service.switch()
    elif stage == "readiness":
        service.readiness()
    elif stage == "smoke":
        service.smoke()
    elif stage == "stop":
        service.stop()
    elif stage == "test-deploy":
        print(json.dumps(service.test_deploy(request)))
    else:
        raise ValueError("unknown host release hook")


if __name__ == "__main__":
    main()
