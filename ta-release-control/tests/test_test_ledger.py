from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Event

from nacl.signing import SigningKey

from ta_release_control.ledger import TestLedger as DeploymentLedger
from ta_release_control.test_receipts import Receipt, verify_receipt


HISTORY = [(char * 40, tree * 40) for char, tree in zip("1234", "abcd", strict=True)]
DIGEST = "sha256:" + "a" * 64
CONTRACT = "sha256:" + "b" * 64


def test_ledger_recovers_missed_trigger_and_records_failed_ci(tmp_path):
    ledger = DeploymentLedger(tmp_path)
    service = "ta-raw-ingest"
    outcomes = {HISTORY[0][0]: "success", HISTORY[1][0]: "failure", HISTORY[3][0]: "success"}
    deployment_order = []
    signing_key = SigningKey.generate()

    def deploy(commit, tree):
        deployment_order.append(commit)
        receipt = Receipt(service, commit, tree, DIGEST, CONTRACT, "0001_raw", commit, "passed", datetime.now(UTC))
        return receipt

    ledger.reconcile(service, HISTORY, outcomes.get, deploy, signing_key)

    assert [row["status"] for row in ledger.entries(service)] == ["deployed", "ci_failed", "missing_trigger", "waiting"]
    assert deployment_order == [HISTORY[0][0]]
    outcomes[HISTORY[2][0]] = "success"

    # A restarted host uses the same database and does not redeploy the first commit.
    reopened = DeploymentLedger(tmp_path)
    reopened.reconcile(service, HISTORY, outcomes.get, deploy, signing_key)
    assert [row["status"] for row in reopened.entries(service)] == ["deployed", "ci_failed", "deployed", "deployed"]
    assert deployment_order == [HISTORY[i][0] for i in (0, 2, 3)]
    assert all(verify_receipt(signed, signing_key.verify_key).smoke_result == "passed" for signed in reopened.receipts(service))


def test_parallel_reconcile_does_not_double_deploy(tmp_path):
    service = "ta-raw-ingest"
    ledger = DeploymentLedger(tmp_path)
    key = SigningKey.generate()
    entered = Event()
    resume = Event()
    order = []

    def deploy(commit, tree):
        order.append(commit)
        entered.set()
        assert resume.wait(3)
        return Receipt(service, commit, tree, DIGEST, CONTRACT, "0001_raw", commit, "passed", datetime.now(UTC))

    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(ledger.reconcile, service, HISTORY[:2], lambda _: "success", deploy, key)
        assert entered.wait(3)
        second = pool.submit(ledger.reconcile, service, HISTORY, lambda _: "success", deploy, key)
        resume.set()
        first.result(timeout=3)
        second.result(timeout=3)

    assert order == [commit for commit, _ in HISTORY]
    assert len(ledger.receipts(service)) == 4
