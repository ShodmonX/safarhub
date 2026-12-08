import fcntl
import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from .test_receipts import COMMIT, DIGEST, IDENTIFIER, SERVICE, Receipt, canonical, match


@dataclass(frozen=True)
class Candidate:
    service: str
    main_commit_sha: str
    tree_sha: str
    image_digest: str
    contract_hash: str
    migration_revision: str
    test_deployment_id: str
    expires_at: str

    def __post_init__(self):
        for pattern, value in (
            (SERVICE, self.service), (COMMIT, self.main_commit_sha), (COMMIT, self.tree_sha),
            (DIGEST, self.image_digest), (DIGEST, self.contract_hash),
            (IDENTIFIER, self.migration_revision), (IDENTIFIER, self.test_deployment_id),
        ):
            if not match(pattern, value):
                raise ValueError("invalid candidate field")
        if datetime.fromisoformat(self.expires_at).utcoffset() is None:
            raise ValueError("candidate expiry must include a timezone")

    @property
    def id(self) -> str:
        return hashlib.sha256(canonical(asdict(self))).hexdigest()


@dataclass(frozen=True)
class DeploymentResult:
    candidate_id: str
    status: str
    image_digest: str
    previous_digest: str | None


class ReleaseStore:
    def __init__(self, state: Path):
        self.state = Path(state)
        self.state.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.database = self.state / "production.sqlite3"
        with self._connection() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS receipts(service TEXT, id TEXT, payload TEXT NOT NULL,
                    PRIMARY KEY (service, id));
                CREATE TABLE IF NOT EXISTS candidates(id TEXT PRIMARY KEY, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS releases(service TEXT PRIMARY KEY, candidate TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, candidate TEXT NOT NULL, service TEXT NOT NULL,
                    actor TEXT NOT NULL, reason TEXT NOT NULL, operation TEXT NOT NULL, phase TEXT NOT NULL,
                    previous TEXT, result TEXT);
                CREATE TABLE IF NOT EXISTS approved(id TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS audit(sequence INTEGER PRIMARY KEY, payload TEXT NOT NULL);
            """)

    @contextmanager
    def _connection(self):
        with closing(sqlite3.connect(self.database, timeout=30)) as conn, conn:
            conn.row_factory = sqlite3.Row
            yield conn

    @contextmanager
    def service_lock(self, service):
        if not match(SERVICE, service):
            raise ValueError("invalid service name")
        with (self.state / f"{service}.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def _put(self, table, key, payload):
        if table == "receipts":
            write = "INSERT OR IGNORE INTO receipts VALUES (?, ?, ?)"
            read = "SELECT payload FROM receipts WHERE service=? AND id=?"
        else:
            write = "INSERT OR IGNORE INTO candidates VALUES (?, ?)"
            read = "SELECT payload FROM candidates WHERE id=?"
        encoded = canonical(payload).decode("ascii")
        with self._connection() as conn:
            conn.execute(write, (*key, encoded))
            stored = conn.execute(read, key).fetchone()[0]
            if stored != encoded:
                raise ValueError("immutable release record conflict")

    def put_receipt(self, signed):
        receipt = Receipt.from_payload(signed["receipt"])
        self._put("receipts", (receipt.service, receipt.test_deployment_id), signed)

    def receipt(self, service, deployment_id):
        with self._connection() as conn:
            row = conn.execute("SELECT payload FROM receipts WHERE service=? AND id=?", (service, deployment_id)).fetchone()
        return json.loads(row[0]) if row else None

    def receipts(self, service):
        with self._connection() as conn:
            rows = conn.execute("SELECT payload FROM receipts WHERE service=?", (service,)).fetchall()
        return [json.loads(row[0]) for row in rows]

    def put_candidate(self, candidate):
        self._put("candidates", (candidate.id,), asdict(candidate))

    def candidate(self, candidate_id):
        with self._connection() as conn:
            row = conn.execute("SELECT payload FROM candidates WHERE id=?", (candidate_id,)).fetchone()
        if row is None:
            return None
        candidate = Candidate(**json.loads(row[0]))
        if candidate.id != candidate_id:
            raise ValueError("candidate identifier does not match record")
        return candidate

    def candidates_for_service(self, service, limit=10):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("candidate history limit outside bound")
        with self._connection() as conn:
            rows = conn.execute("SELECT payload FROM candidates WHERE json_extract(payload,'$.service')=? "
                                "ORDER BY rowid DESC LIMIT ?", (service, limit)).fetchall()
        rows.reverse()
        return [Candidate(**json.loads(row[0])) for row in rows]

    def active(self, service):
        with self._connection() as conn:
            row = conn.execute("SELECT candidate FROM releases WHERE service=?", (service,)).fetchone()
        return self.candidate(row[0]) if row else None

    def approved(self, candidate_id):
        with self._connection() as conn:
            return conn.execute("SELECT 1 FROM approved WHERE id=?", (candidate_id,)).fetchone() is not None

    @contextmanager
    def run_lock(self, run_id):
        with (self.state / f"run-{run_id}.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def run(self, run_id):
        with self._connection() as conn:
            row = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        return dict(row) if row else None

    def reserve(self, approval, candidate, reason, operation, previous):
        with self._connection() as conn:
            conn.execute("INSERT OR IGNORE INTO runs VALUES (?, ?, ?, ?, ?, ?, 'reserved', ?, NULL)",
                         (approval.run_id, candidate.id, candidate.service, approval.actor_id, reason, operation,
                          previous.id if previous else None))
            return dict(conn.execute("SELECT * FROM runs WHERE id=?", (approval.run_id,)).fetchone())

    def set_switching(self, run_id):
        with self._connection() as conn:
            conn.execute("UPDATE runs SET phase='switching' WHERE id=?", (run_id,))

    def incomplete(self, service):
        with self._connection() as conn:
            rows = conn.execute("SELECT * FROM runs WHERE service=? AND result IS NULL", (service,)).fetchall()
        return [dict(row) for row in rows]

    def finish(self, run_id, candidate, result, audit):
        with self._connection() as conn:
            if result.status == "succeeded":
                conn.execute("INSERT OR IGNORE INTO approved VALUES (?)", (candidate.id,))
                conn.execute("INSERT INTO releases VALUES (?, ?) ON CONFLICT (service) DO UPDATE SET candidate=excluded.candidate",
                             (candidate.service, candidate.id))
            elif result.status == "recovery_required":
                conn.execute("DELETE FROM releases WHERE service=?", (candidate.service,))
            conn.execute("UPDATE runs SET phase='complete', result=? WHERE id=?",
                         (canonical(asdict(result)).decode("ascii"), run_id))
            conn.execute("INSERT INTO audit(payload) VALUES (?)", (canonical(audit).decode("ascii"),))

    def audit(self, entry):
        with self._connection() as conn:
            conn.execute("INSERT INTO audit(payload) VALUES (?)", (canonical(entry).decode("ascii"),))

    def audit_log(self):
        with self._connection() as conn:
            rows = conn.execute("SELECT payload FROM audit ORDER BY sequence").fetchall()
        return [json.loads(row[0]) for row in rows]

    def successful_active_audit(self, service, candidate_id, image_digest):
        with self._connection() as conn:
            row = conn.execute("""SELECT payload FROM audit
                WHERE json_extract(payload,'$.service')=?
                  AND json_extract(payload,'$.candidate_id')=?
                  AND json_extract(payload,'$.image_digest')=?
                  AND json_extract(payload,'$.status')='succeeded'
                ORDER BY sequence DESC LIMIT 1""", (service, candidate_id, image_digest)).fetchone()
        return json.loads(row[0]) if row else None

    def audit_history(self, services, limit=100):
        if (not isinstance(services, (list, tuple, set)) or len(services) > 32
                or type(limit) is not int or not 1 <= limit <= 100):
            raise ValueError("invalid audit history bounds")
        services = sorted(set(services))
        if not services:
            return []
        placeholders = ",".join("?" for _ in services)
        with self._connection() as conn:
            rows = conn.execute(
                f"SELECT payload FROM audit WHERE json_extract(payload,'$.service') IN ({placeholders}) "
                "ORDER BY sequence DESC LIMIT ?", (*services, limit),
            ).fetchall()
        return [json.loads(row[0]) for row in rows]

    def audit_counts(self):
        with self._connection() as conn:
            return conn.execute("""
                SELECT coalesce(json_extract(payload, '$.service'), 'ta-release-control') AS service,
                    count(*) AS total,
                    sum(json_extract(payload, '$.status') != 'succeeded') AS failures
                FROM audit GROUP BY service
            """).fetchall()
