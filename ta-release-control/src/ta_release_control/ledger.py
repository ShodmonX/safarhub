import fcntl
import json
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from .test_receipts import COMMIT, SERVICE, canonical, match, sign_receipt


class TestLedger:
    def __init__(self, state):
        self.state = Path(state)
        self.state.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self._connection() as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS deployments (
                service TEXT NOT NULL, position INTEGER NOT NULL, commit_sha TEXT NOT NULL, tree_sha TEXT NOT NULL,
                status TEXT NOT NULL, receipt TEXT, PRIMARY KEY (service, position), UNIQUE(service, commit_sha)
            )""")

    @contextmanager
    def _connection(self):
        with closing(sqlite3.connect(self.state / "test.sqlite3", timeout=30)) as conn, conn:
            conn.row_factory = sqlite3.Row
            yield conn

    def entries(self, service):
        with self._connection() as conn:
            rows = conn.execute("SELECT * FROM deployments WHERE service=? ORDER BY position", (service,)).fetchall()
        return [dict(row) for row in rows]

    def receipts(self, service):
        return [json.loads(row["receipt"]) for row in self.entries(service) if row["receipt"]]

    def _update(self, service, position, status, signed=None):
        payload = canonical(signed).decode("ascii") if signed else None
        with self._connection() as conn:
            conn.execute("UPDATE deployments SET status=?, receipt=? WHERE service=? AND position=?",
                         (status, payload, service, position))

    def reconcile(self, service, first_parent, ci_status, deploy, signing_key):
        history = list(first_parent)
        if not match(SERVICE, service) or any(not match(COMMIT, sha) or not match(COMMIT, tree) for sha, tree in history):
            raise ValueError("invalid protected first-parent history")
        with (self.state / f"{service}.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self._reconcile_locked(service, history, ci_status, deploy, signing_key)

    def _reconcile_locked(self, service, history, ci_status, deploy, signing_key):
        rows = self.entries(service)
        previous = [(row["commit_sha"], row["tree_sha"]) for row in rows]
        shared = min(len(previous), len(history))
        if previous[:shared] != history[:shared]:
            raise ValueError("protected test history diverged from its deployment ledger")

        with self._connection() as conn:
            conn.executemany("INSERT INTO deployments VALUES (?, ?, ?, ?, 'waiting', NULL)",
                             ((service, position, *history[position]) for position in range(len(rows), len(history))))

        for row in self.entries(service):
            if row["status"] in {"deployed", "ci_failed", "deployment_failed"}:
                continue
            commit, tree, position = row["commit_sha"], row["tree_sha"], row["position"]
            ci = ci_status(commit)
            if ci in {None, "pending"}:
                self._update(service, position, "missing_trigger" if ci is None else "waiting")
                return
            if ci == "failure":
                self._update(service, position, "ci_failed")
                continue
            if ci != "success":
                raise ValueError("unknown CI outcome")
            self._update(service, position, "deploying")
            receipt = deploy(commit, tree)
            if (receipt.service, receipt.test_commit_sha, receipt.tree_sha) != (service, commit, tree):
                raise ValueError("test receipt does not match protected first-parent entry")
            outcome = "deployed" if receipt.smoke_result == "passed" else "deployment_failed"
            self._update(service, position, outcome, sign_receipt(receipt, signing_key))
