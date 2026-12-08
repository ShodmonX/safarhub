import json
import math
import re
from collections import defaultdict
from threading import Lock
from uuid import UUID


EVENT_CODES = {
    "webhook_rejected": {"invalid_signature", "invalid_update", "unauthorized", "delivery_failed"},
    "consumer_failed": {"broker_unavailable", "invalid_event", "retry_exhausted", "owner_unavailable"},
    "expiry_failed": {"owner_unavailable", "retry_exhausted"},
    "erasure_failed": {"owner_unavailable", "retry_exhausted"},
    "release_failed": {"trust_rejected", "migration_failed", "smoke_failed", "recovery_required"},
    "probe_failed": {"dependency_unready"},
}


def _service_label(value):
    return isinstance(value, str) and re.fullmatch(r"ta-[a-z][a-z-]{0,59}", value) is not None


class EventLog:
    def render(self, event, *, correlation_id=None, service=None, error_code=None, **_ignored):
        if not isinstance(event, str) or event not in EVENT_CODES:
            raise ValueError("unknown operational event")
        record = {"event": event}
        if _service_label(service):
            record["service"] = service
        try:
            if isinstance(correlation_id, str) and str(UUID(correlation_id)) == correlation_id:
                record["correlation_id"] = correlation_id
        except ValueError:
            pass
        if isinstance(error_code, str) and error_code in EVENT_CODES[event]:
            record["error_code"] = error_code
        return json.dumps(record, separators=(",", ":"))


GAUGES = {
    "probe_ready", "consumer_lag", "oldest_outbox_seconds", "dlq_depth", "expiry_delay_seconds",
    "erasure_pending", "last_restore_timestamp_seconds",
}
COUNTERS = {"webhook_rejected_total", "release_audit_total", "release_failed_total", "erasure_failed_total"}
HISTOGRAMS = {
    "search_seconds": (0.25, 0.5, 1, 1.5, 2, 5),
    "publication_seconds": (15, 30, 60, 120, 300),
    "policy_reevaluation_seconds": (30, 60, 120, 300, 600),
}


class Metrics:
    def __init__(self):
        self._gauges = {}
        self._counters = defaultdict(float)
        self._histograms = {}
        self._lock = Lock()

    @staticmethod
    def _check(definitions, name, service, amount):
        if name not in definitions or not _service_label(service):
            raise ValueError("unknown metric or service")
        if type(amount) not in {float, int} or not math.isfinite(amount) or amount < 0:
            raise ValueError("metric value must be finite and nonnegative")

    def gauge(self, name, service, value):
        self._check(GAUGES, name, service, value)
        with self._lock:
            self._gauges[name, service] = value

    def increment(self, name, service, amount=1):
        self._check(COUNTERS, name, service, amount)
        with self._lock:
            self._counters[name, service] += amount

    def observe(self, name, service, value):
        self._check(HISTOGRAMS, name, service, value)
        bounds = HISTOGRAMS[name]
        with self._lock:
            buckets, count, total = self._histograms.get((name, service), ([0] * len(bounds), 0, 0.0))
            for index, bound in enumerate(bounds):
                buckets[index] += value <= bound
            self._histograms[name, service] = (buckets, count + 1, total + value)

    @staticmethod
    def _render_values(lines, kind, values):
        for name in sorted({name for name, _ in values}):
            lines.append(f"# TYPE safarhub_{name} {kind}")
            for (key, service), amount in sorted(values.items()):
                if key == name:
                    lines.append(f'safarhub_{name}{{service="{service}"}} {amount:g}')

    def render(self):
        with self._lock:
            lines = []
            self._render_values(lines, "gauge", self._gauges)
            self._render_values(lines, "counter", self._counters)
            for name in sorted({name for name, _ in self._histograms}):
                lines.append(f"# TYPE safarhub_{name} histogram")
                for (key, service), (buckets, count, total) in sorted(self._histograms.items()):
                    if key == name:
                        labels = f'service="{service}"'
                        for bound, amount in zip(HISTOGRAMS[name], buckets, strict=True):
                            lines.append(f'safarhub_{name}_bucket{{{labels},le="{bound:g}"}} {amount}')
                        lines.append(f'safarhub_{name}_bucket{{{labels},le="+Inf"}} {count}')
                        lines.append(f'safarhub_{name}_sum{{{labels}}} {total:g}')
                        lines.append(f'safarhub_{name}_count{{{labels}}} {count}')
        return "\n".join(lines) + "\n"
