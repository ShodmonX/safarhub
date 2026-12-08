import base64
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Event

import pytest
from nacl.signing import SigningKey

from ta_release_control.agent import ReleaseAgent, ReleaseError
from ta_release_control.store import Candidate, ReleaseStore
from ta_release_control.test_receipts import Receipt, sign_receipt
from ta_release_control.trust import GitHubTrust


NOW = datetime(2026, 11, 19, 4, tzinfo=UTC)
TREE = "f" * 40
DIGEST = "sha256:" + "a" * 64
OLD_DIGEST = "sha256:" + "b" * 64
CLAIMS = {
    "iss": "https://token.actions.githubusercontent.com",
    "aud": "safarhub-production",
    "exp": int((NOW + timedelta(minutes=5)).timestamp()),
    "nbf": int(NOW.timestamp()),
    "repository_id": "123",
    "ref": "refs/heads/main",
    "ref_protected": "true",
    "workflow_ref": "owner/ta-release-control/.github/workflows/deploy-prod.yml@refs/heads/main",
    "workflow_sha": "d" * 40,
    "event_name": "workflow_dispatch",
    "actor_id": "789",
    "run_id": "456",
    "run_attempt": "1",
}


def b64(value):
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


@pytest.fixture(scope="module")
def oidc(tmp_path_factory):
    key = tmp_path_factory.mktemp("oidc") / "test-key.pem"
    subprocess.run(["openssl", "genrsa", "-out", key, "2048"], check=True, capture_output=True)
    modulus = subprocess.check_output(["openssl", "rsa", "-in", key, "-noout", "-modulus"])
    jwks = {"keys": [{"kty": "RSA", "kid": "github-test-key", "alg": "RS256", "use": "sig",
                      "n": b64(bytes.fromhex(modulus.decode().split("=", 1)[1].strip())), "e": "AQAB"}]}

    def token(updates=None):
        header = b64(json.dumps({"alg": "RS256", "kid": "github-test-key"}).encode())
        claims = b64(json.dumps(CLAIMS | (updates or {})).encode())
        data = f"{header}.{claims}".encode()
        sig = subprocess.check_output(["openssl", "dgst", "-sha256", "-sign", key], input=data)
        return f"{data.decode()}.{b64(sig)}"

    return jwks, token


class Runtime:
    def __init__(self):
        self.tree = TREE
        self.steps = []
        self.image = None
        self.failure = None

    def current_main_tree(self, service):
        return self.tree

    def preflight(self, candidate):
        self.steps.append("preflight")

    def migrate(self, candidate):
        self.steps.append("migrate")
        if self.failure == "migrate":
            raise RuntimeError("broken migration")

    def switch(self, candidate):
        self.steps.append(("switch", candidate.image_digest))
        self.image = candidate.image_digest

    def readiness(self, candidate):
        self.steps.append("readiness")

    def smoke(self, candidate):
        self.steps.append("smoke")
        if self.failure == "smoke" and candidate.image_digest == DIGEST:
            raise RuntimeError("unhealthy new digest")

    def stop(self, candidate):
        if self.image == candidate.image_digest:
            self.image = None


@pytest.fixture
def gate(tmp_path, oidc):
    jwks, token = oidc
    signing_key = SigningKey.generate()
    store = ReleaseStore(tmp_path)
    runtime = Runtime()
    trust = GitHubTrust(audience=CLAIMS["aud"], repository_id="123", workflow_ref=CLAIMS["workflow_ref"],
                        workflow_sha=CLAIMS["workflow_sha"], actor_ids={"789"}, key_source=lambda: jwks)
    agent = ReleaseAgent(store, trust, {"ta-raw-ingest": signing_key.verify_key}, runtime, clock=lambda: NOW)
    receipt = Receipt("ta-raw-ingest", "a" * 40, TREE, DIGEST, "sha256:" + "c" * 64,
                      "0001_raw", "test-1", "passed", NOW - timedelta(minutes=5))
    return store, runtime, agent, token, receipt, signing_key


def candidate_from_gate(gate, receipt=None, signing_key=None):
    store, _, agent, _, original, authorized_key = gate
    value = receipt or original
    store.put_receipt(sign_receipt(value, signing_key or authorized_key))
    return agent.create_candidate(value.service, "c" * 40, value.tree_sha, value.test_deployment_id)


def test_pending_candidate_requires_dispatch_and_only_releases_tested_digest(gate):
    store, runtime, agent, token, _, _ = gate
    candidate = candidate_from_gate(gate)
    assert runtime.steps == []
    assert store.active(candidate.service) is None

    result = agent.approve_and_deploy(token(), candidate.id, "SAF-231")

    assert result.status == "succeeded"
    assert runtime.steps == ["preflight", "migrate", ("switch", DIGEST), "readiness", "smoke"]
    assert store.active(candidate.service) == candidate
    assert store.audit_log()[-1]["actor_id"] == "789"
    assert store.audit_log()[-1]["run_id"] == "456"
    assert store.audit_log()[-1]["image_digest"] == DIGEST
    assert 'safarhub_release_audit_total{service="ta-raw-ingest"} 1' in agent.metrics()


def test_admin_snapshot_reports_verified_test_receipt_and_matching_deploy_actor(gate):
    store, _runtime, agent, token, _, _ = gate
    candidate = candidate_from_gate(gate)
    before = agent.admin_snapshot([candidate.service])["deployments"][0]
    assert before["candidate_id"] == candidate.id
    assert before["receipt_status"] == "Yaroqli"
    assert before["approval_status"] == "Tasdiqlanmagan"
    assert before["candidate_status"] == "Nomzod"
    assert before["actor"] is None and before["run_id"] is None
    agent.approve_and_deploy(token(), candidate.id, "SAF-231")
    after = agent.admin_snapshot([candidate.service])["deployments"][0]
    assert after["candidate_status"] == "Faol"
    assert after["actor"] == "789"
    assert after["run_id"] == "456"
    assert after["image_digest"] == candidate.image_digest


def test_failed_later_attempt_does_not_replace_active_deploy_attribution(gate):
    store, _runtime, agent, token, _, _ = gate
    candidate = candidate_from_gate(gate)
    result = agent.approve_and_deploy(token(), candidate.id, "SAF-231")
    assert result.status == "succeeded"
    store.audit({"at": (NOW + timedelta(minutes=1)).isoformat(), "status": "failed",
                 "actor_id": "999", "run_id": "later-run", "service": candidate.service,
                 "candidate_id": candidate.id, "image_digest": candidate.image_digest})
    row = agent.admin_snapshot([candidate.service])["deployments"][0]
    assert row["candidate_status"] == "Faol"
    assert row["approval_status"] == "Tasdiqlangan"
    assert row["actor"] == "789" and row["run_id"] == "456"
    assert row["deployed_at"] == NOW.isoformat()
    assert agent.admin_snapshot([candidate.service])["history"][0]["status"] == "failed"


def test_active_release_is_preserved_after_more_than_one_hundred_newer_candidates(gate):
    import json

    store, _runtime, agent, token, _, _ = gate
    active = candidate_from_gate(gate)
    agent.approve_and_deploy(token(), active.id, "SAF-231")
    for index in range(105):
        store.put_candidate(Candidate(
            service=active.service, main_commit_sha=f"{index:040x}", tree_sha=f"{index + 1:040x}",
            image_digest="sha256:" + f"{index:064x}", contract_hash="sha256:" + "c" * 64,
            migration_revision=f"rev-{index}", test_deployment_id=f"newer-{index}",
            expires_at=(NOW + timedelta(days=2)).isoformat(),
        ))

    snapshot = agent.admin_snapshot([active.service])
    deployment = next(row for row in snapshot["deployments"] if row["candidate_id"] == active.id)
    assert deployment["candidate_status"] == "Faol"
    assert deployment["actor"] == "789" and deployment["run_id"] == "456"
    assert len(json.dumps(snapshot, separators=(",", ":")).encode()) < 512_000


def test_admin_snapshot_returns_only_bounded_allowlisted_release_history(gate):
    store, _runtime, agent, _token, _, _ = gate
    candidate = candidate_from_gate(gate)
    for index in range(105):
        store.audit({"at": (NOW + timedelta(minutes=index)).isoformat(), "status": "failed",
                     "actor_id": f"actor-{index}", "run_id": f"run-{index}",
                     "service": candidate.service, "candidate_id": candidate.id,
                     "image_digest": candidate.image_digest, "change_reason": "private reason"})
    store.audit({"at": NOW.isoformat(), "status": "succeeded", "actor_id": "other",
                 "run_id": "other-run", "service": "ta-catalog", "candidate_id": "other",
                 "image_digest": DIGEST})
    snapshot = agent.admin_snapshot([candidate.service])
    assert len(snapshot["history"]) == 100
    assert all(row["service"] == candidate.service and row["status"] == "failed"
               for row in snapshot["history"])
    assert all("change_reason" not in row for row in snapshot["history"])


@pytest.mark.parametrize("claim,value", [
    ("ref", "refs/heads/test"), ("actor_id", "999"), ("ref_protected", "false"),
    ("workflow_sha", "c" * 40), ("workflow_ref", "owner/other/deploy.yml@refs/heads/main"),
    ("run_attempt", "2"), ("exp", int(NOW.timestamp())), ("aud", "different"),
    ("repository_id", "999"), ("event_name", "push"), ("run_id", "no"),
])
def test_wrong_oidc_claim_is_audited_before_runtime_access(gate, claim, value):
    store, runtime, agent, token, _, _ = gate
    candidate = candidate_from_gate(gate)

    with pytest.raises(ReleaseError):
        agent.approve_and_deploy(token({claim: value}), candidate.id, "SAF-231")

    assert runtime.steps == []
    assert store.audit_log()[-1]["status"] == "rejected"
    assert 'safarhub_release_failed_total{service="ta-release-control"} 1' in agent.metrics()


def test_wrong_signature_expired_receipt_and_wrong_tree_cannot_create_candidate(gate):
    store, runtime, agent, _, receipt, _ = gate
    with pytest.raises(ReleaseError):
        candidate_from_gate(gate, signing_key=SigningKey.generate())
    with pytest.raises(ReleaseError):
        candidate_from_gate(gate, replace(receipt, completed_at=NOW - timedelta(hours=72), test_deployment_id="old"))
    with pytest.raises(ReleaseError):
        candidate_from_gate(gate, replace(receipt, tree_sha="e" * 40, test_deployment_id="different-tree"))
    assert runtime.steps == []


def test_changed_main_tree_cannot_be_deployed(gate):
    store, runtime, agent, token, _, _ = gate
    candidate = candidate_from_gate(gate)
    runtime.tree = "a" * 40
    with pytest.raises(ReleaseError):
        agent.approve_and_deploy(token(), candidate.id, "SAF-231")
    assert runtime.steps == []


def test_run_is_idempotent_and_cannot_be_rebound(gate):
    _, runtime, agent, token, receipt, _ = gate
    candidate = candidate_from_gate(gate)
    second = candidate_from_gate(gate, replace(receipt, test_deployment_id="test-2", image_digest=OLD_DIGEST))
    signed = token()
    result = agent.approve_and_deploy(signed, candidate.id, "SAF-231")
    assert agent.approve_and_deploy(signed, candidate.id, "SAF-231") == result
    with pytest.raises(ReleaseError):
        agent.approve_and_deploy(signed, second.id, "SAF-231")
    assert runtime.steps.count("migrate") == 1


@pytest.mark.parametrize("stage,expected_status,expected_switches", [
    ("migrate", "failed", [OLD_DIGEST]),
    ("smoke", "rolled_back", [OLD_DIGEST, DIGEST, OLD_DIGEST]),
])
def test_failures_only_rollback_after_switch_to_previously_approved_digest(gate, stage, expected_status, expected_switches):
    store, runtime, agent, token, receipt, _ = gate
    old = candidate_from_gate(gate, replace(receipt, image_digest=OLD_DIGEST, test_deployment_id="older"))
    agent.approve_and_deploy(token(), old.id, "SAF-1")
    candidate = candidate_from_gate(gate)
    runtime.failure = stage

    result = agent.approve_and_deploy(token({"run_id": "457"}), candidate.id, "SAF-2")

    assert result.status == expected_status
    assert runtime.image == OLD_DIGEST
    assert store.active(candidate.service) == old
    assert [step[1] for step in runtime.steps if isinstance(step, tuple)] == expected_switches


def test_second_deploy_rechecks_current_tree_after_waiting_for_service_lock(gate):
    _, runtime, agent, token, receipt, _ = gate
    candidate = candidate_from_gate(gate)
    entered = Event()
    resume = Event()
    starting_second = Event()
    before_migration = runtime.migrate

    def migrate(value):
        before_migration(value)
        entered.set()
        assert resume.wait(3)
        runtime.tree = "c" * 40

    def deploy_second():
        starting_second.set()
        return agent.approve_and_deploy(token({"run_id": "457"}), candidate.id, "SAF-2")

    runtime.migrate = migrate
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(agent.approve_and_deploy, token(), candidate.id, "SAF-1")
        assert entered.wait(3)
        second = pool.submit(deploy_second)
        assert starting_second.wait(3)
        resume.set()
        for future in (first, second):
            with pytest.raises(ReleaseError):
                future.result(timeout=3)
    assert runtime.steps == ["preflight", "migrate"]


def test_receipt_expiring_during_migration_blocks_switch(gate):
    _, runtime, agent, token, _, _ = gate
    candidate = candidate_from_gate(gate)
    now = [NOW]
    agent.clock = lambda: now[0]

    def migrate(value):
        now[0] += timedelta(hours=72)

    runtime.migrate = migrate
    with pytest.raises(ReleaseError):
        agent.approve_and_deploy(token(), candidate.id, "SAF-1")
    assert runtime.image is None


def test_first_release_failing_smoke_is_stopped_without_rollback_target(gate):
    store, runtime, agent, token, _, _ = gate
    candidate = candidate_from_gate(gate)
    runtime.failure = "smoke"

    result = agent.approve_and_deploy(token(), candidate.id, "SAF-1")

    assert result.status == "recovery_required"
    assert runtime.image is None
    assert store.active(candidate.service) is None
