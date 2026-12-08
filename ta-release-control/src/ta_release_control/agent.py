import json
from datetime import UTC, datetime, timedelta

from nacl.exceptions import BadSignatureError

from .store import Candidate, DeploymentResult
from .test_receipts import verify_receipt
from .trust import TrustError


class ReleaseError(ValueError):
    pass


class RecordedReleaseError(ReleaseError):
    pass


MAX_RECEIPT_AGE = timedelta(hours=72)


class ReleaseAgent:
    def __init__(self, store, trust, receipt_keys, runtime, clock=lambda: datetime.now(UTC), workflow_url=None):
        self.store = store
        self.trust = trust
        self.receipt_keys = receipt_keys
        self.runtime = runtime
        self.clock = clock
        self.workflow_url = workflow_url

    def _verified_receipt(self, service, deployment_id):
        try:
            signed = self.store.receipt(service, deployment_id)
            receipt = verify_receipt(signed, self.receipt_keys[service])
        except (TypeError, KeyError, AttributeError, ValueError, BadSignatureError) as exc:
            raise ReleaseError("missing or untrusted test receipt") from exc
        if receipt.service != service or receipt.test_deployment_id != deployment_id or receipt.smoke_result != "passed":
            raise ReleaseError("test deployment did not pass for this service")
        now = self.clock()
        if not receipt.completed_at <= now < receipt.completed_at + MAX_RECEIPT_AGE:
            raise ReleaseError("test receipt is outside the 72-hour validity window")
        return receipt

    def _candidate(self, service, main_commit_sha, tree_sha, test_deployment_id):
        receipt = self._verified_receipt(service, test_deployment_id)
        if receipt.tree_sha != tree_sha:
            raise ReleaseError("test receipt and main must have the same tree")
        return Candidate(service, main_commit_sha, tree_sha, receipt.image_digest, receipt.contract_hash,
                         receipt.migration_revision, test_deployment_id,
                         (receipt.completed_at + MAX_RECEIPT_AGE).isoformat())

    def create_candidate(self, service, main_commit_sha, tree_sha, test_deployment_id=None):
        if self.runtime.current_main_tree(service) != tree_sha:
            raise ReleaseError("main tree changed")
        if test_deployment_id is None:
            eligible = []
            for signed in self.store.receipts(service):
                try:
                    receipt = self._verified_receipt(service, signed["receipt"]["test_deployment_id"])
                except ReleaseError:
                    continue
                if receipt.tree_sha == tree_sha:
                    eligible.append(receipt)
            if not eligible:
                raise ReleaseError("current main tree needs a successful test deployment")
            test_deployment_id = max(eligible, key=lambda receipt: (receipt.completed_at, receipt.test_deployment_id)).test_deployment_id
        candidate = self._candidate(service, main_commit_sha, tree_sha, test_deployment_id)
        self.store.put_candidate(candidate)
        return candidate

    def _finish(self, row, candidate, previous, status):
        result = DeploymentResult(candidate.id, status, candidate.image_digest, previous.image_digest if previous else None)
        self.store.finish(row["id"], candidate, result, {
            "at": self.clock().isoformat(), "status": status, "actor_id": row["actor"], "run_id": row["id"],
            "service": candidate.service, "candidate_id": candidate.id, "image_digest": candidate.image_digest,
            "previous_digest": result.previous_digest, "migration_revision": candidate.migration_revision,
            "operation": row["operation"], "change_reason": row["reason"],
        })
        return result

    def _rollback(self, candidate, previous):
        if previous is not None and self.store.approved(previous.id):
            try:
                self.runtime.switch(previous)
                self.runtime.readiness(previous)
                self.runtime.smoke(previous)
                return "rolled_back"
            except Exception:
                pass
        try:
            self.runtime.stop(candidate)
        except Exception:
            pass  # A failing recovery requires an operator to reconcile actual runtime state.
        return "recovery_required"

    def _recover_interrupted(self, service):
        for row in self.store.incomplete(service):
            candidate = self.store.candidate(row["candidate"])
            previous = self.store.candidate(row["previous"]) if row["previous"] else None
            status = self._rollback(candidate, previous) if row["phase"] == "switching" else "failed"
            self._finish(row, candidate, previous, status)

    def _deploy(self, approval, candidate, change_reason, operation):
        with self.store.run_lock(approval.run_id), self.store.service_lock(candidate.service):
            existing = self.store.run(approval.run_id)
            if existing and (existing["candidate"], existing["actor"], existing["operation"]) != (
                candidate.id, approval.actor_id, operation,
            ):
                raise ReleaseError("run is bound to a different release request")
            self._recover_interrupted(candidate.service)
            previous = self.store.active(candidate.service)
            row = self.store.reserve(approval, candidate, change_reason, operation, previous)
            if row["result"] is not None:
                result = DeploymentResult(**json.loads(row["result"]))
                if result.status == "rejected":
                    raise RecordedReleaseError("release request was rejected")
                return result
            switched = False
            try:
                if operation == "deploy":
                    expected = self._candidate(candidate.service, candidate.main_commit_sha, candidate.tree_sha, candidate.test_deployment_id)
                    if expected != candidate or self.runtime.current_main_tree(candidate.service) != candidate.tree_sha:
                        raise ReleaseError("candidate and current release evidence disagree")
                    self.runtime.preflight(candidate)
                    self.runtime.migrate(candidate)
                    self._verified_receipt(candidate.service, candidate.test_deployment_id)
                    if self.runtime.current_main_tree(candidate.service) != candidate.tree_sha:
                        raise ReleaseError("main tree changed during migration")
                elif not self.store.approved(candidate.id):
                    raise ReleaseError("rollback requires a previously approved digest for this service")
                self.store.set_switching(approval.run_id)
                switched = True
                self.runtime.switch(candidate)
                self.runtime.readiness(candidate)
                self.runtime.smoke(candidate)
            except Exception as exc:
                if isinstance(exc, ReleaseError) and not switched:
                    self._finish(row, candidate, previous, "rejected")
                    raise RecordedReleaseError(str(exc)) from exc
                status = self._rollback(candidate, previous) if switched else "failed"
                return self._finish(row, candidate, previous, status)
            return self._finish(row, candidate, previous, "succeeded")

    def _authorize(self, token, candidate_id, change_reason, operation):
        approval = None
        try:
            approval = self.trust.verify(token, self.clock())
            if not isinstance(change_reason, str) or not 1 <= len(change_reason.strip()) <= 160:
                raise ReleaseError("a concise change reason or ticket is required")
            if any(ord(char) < 32 or ord(char) == 127 for char in change_reason):
                raise ReleaseError("change reason must be a single line")
            candidate = self.store.candidate(candidate_id)
            if candidate is None:
                raise ReleaseError("unknown release candidate")
            return self._deploy(approval, candidate, change_reason.strip(), operation)
        except RecordedReleaseError:
            raise
        except (TrustError, ReleaseError) as exc:
            entry = {"at": self.clock().isoformat(), "status": "rejected", "operation": operation}
            if approval is not None:
                entry |= {"actor_id": approval.actor_id, "run_id": approval.run_id}
            self.store.audit(entry)
            raise ReleaseError(str(exc)) from exc

    def approve_and_deploy(self, token, candidate_id, change_reason):
        return self._authorize(token, candidate_id, change_reason, "deploy")

    def approve_and_rollback(self, token, candidate_id, change_reason):
        return self._authorize(token, candidate_id, change_reason, "rollback")

    def metrics(self):
        from safarhub_observability import Metrics

        metrics = Metrics()
        for row in self.store.audit_counts():
            metrics.increment("release_audit_total", row["service"], row["total"])
            metrics.increment("release_failed_total", row["service"], row["failures"])
        return metrics.render()

    def admin_snapshot(self, services):
        if not isinstance(services, list) or len(services) > 32 or any(
            not isinstance(service, str) or service not in self.receipt_keys for service in services
        ):
            raise ReleaseError("invalid service scope")
        deployments = []
        for service in sorted(set(services)):
            active = self.store.active(service)
            candidates = self.store.candidates_for_service(service, limit=10)
            if active and active.id not in {candidate.id for candidate in candidates}:
                candidates.append(active)
            for candidate in candidates:
                status, receipt_status = "Tayyor", "Tasdiqlanmagan"
                try:
                    receipt = self._verified_receipt(service, candidate.test_deployment_id)
                    expected = self._candidate(service, candidate.main_commit_sha, candidate.tree_sha,
                                               candidate.test_deployment_id)
                    if expected != candidate:
                        raise ReleaseError("candidate mismatch")
                    receipt_status = "Yaroqli"
                    approval_status = "Tasdiqlangan" if self.store.approved(candidate.id) else "Tasdiqlanmagan"
                    candidate_status = "Faol" if active and active.id == candidate.id else "Nomzod"
                except Exception:
                    receipt_status = "Eskirgan" if candidate.expires_at <= self.clock().isoformat() else "Tasdiqlanmagan"
                    approval_status = "Tasdiqlanmagan"
                    candidate_status = "Tasdiqlanmagan"
                    receipt = None
                last = (self.store.successful_active_audit(service, candidate.id, candidate.image_digest)
                        if active and active.id == candidate.id else None)
                deployments.append({
                    "service": service, "candidate_id": candidate.id,
                    "environment": "test", "image_digest": candidate.image_digest,
                    "contract_hash": candidate.contract_hash,
                    "migration_revision": candidate.migration_revision,
                    "test_deployment_id": candidate.test_deployment_id,
                    "receipt_status": receipt_status,
                    "receipt_at": receipt.completed_at.isoformat() if receipt else None,
                    "approval_status": approval_status, "candidate_status": candidate_status,
                    "deployed_at": last.get("at") if last else None,
                    "actor": last.get("actor_id") if last else None,
                    "run_id": last.get("run_id") if last else None,
                    "workflow_url": self.workflow_url,
                    "snapshot_at": self.clock().isoformat(),
                })
        allowed_statuses = {"succeeded", "failed", "rejected", "rolled_back", "recovery_required"}
        history = []
        for row in self.store.audit_history(sorted(set(services)), limit=100):
            if row.get("service") not in services or row.get("status") not in allowed_statuses:
                continue
            history.append({key: row.get(key) for key in (
                "at", "service", "candidate_id", "image_digest", "run_id", "actor_id", "status", "operation",
            )})
        snapshot = {"deployments": deployments, "history": history, "snapshot_at": self.clock().isoformat()}
        if len(json.dumps(snapshot, separators=(",", ":")).encode("utf-8")) > 450_000:
            raise ReleaseError("release status snapshot exceeds response bound")
        return snapshot
