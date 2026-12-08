import json
import re
import subprocess
from pathlib import Path

import pytest

from safarhub_observability import EventLog, Metrics


def test_observability_keeps_correlation_and_excludes_source_content():
    event = EventLog().render("webhook_rejected", correlation_id="6a498820-b759-4113-9b70-3c4e62ef741f",
                              service="ta-telegram-listener", error_code="invalid_signature",
                              phone="+998901234567", telegram_id="714987654321",
                              message_text="Some private message", traceback="source contents")
    assert json.loads(event) == {"event": "webhook_rejected", "service": "ta-telegram-listener",
                                 "correlation_id": "6a498820-b759-4113-9b70-3c4e62ef741f",
                                 "error_code": "invalid_signature"}
    with pytest.raises(ValueError):
        EventLog().render("+998901234567", service="ta-telegram-listener")
    assert "error_code" not in json.loads(EventLog().render("webhook_rejected", error_code="714987654321"))


def test_metrics_are_exported_and_every_alert_has_a_runbook():
    metrics = Metrics()
    metrics.gauge("probe_ready", "ta-raw-ingest", 1)
    metrics.observe("search_seconds", "ta-publication", 1.45)
    metrics.increment("webhook_rejected_total", "ta-telegram-listener")
    assert 'safarhub_probe_ready{service="ta-raw-ingest"} 1' in metrics.render()
    assert 'safarhub_search_seconds_bucket{service="ta-publication",le="1.5"} 1' in metrics.render()
    assert 'safarhub_webhook_rejected_total{service="ta-telegram-listener"} 1' in metrics.render()
    alerts = Path("ta-infrastructure/observability/alerts.yml").read_text()
    runbook = Path("ta-infrastructure/observability/RUNBOOK.md").read_text()
    fragments = re.findall(r"runbook_url:\s+\S+#([a-z-]+)", alerts)
    assert len(fragments) == alerts.count("- alert:") >= 8
    for fragment in fragments:
        assert f'<a id="{fragment}"></a>' in runbook


def test_restore_verifier_applies_erasure_before_serving_a_restore(tmp_path):
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)
    commands = tmp_path / "hooks"
    commands.mkdir()
    calls = tmp_path / "calls"
    for step in ("restore", "reapply-erasure", "verify-schema", "verify-erasure", "smoke"):
        script = commands / step
        script.write_text(f"#!/bin/sh\nprintf '%s\\n' '{step}' >> '{calls}'\n")
        script.chmod(0o700)
    output = tmp_path / "evidence.json"
    command = ["ta-infrastructure/scripts/restore_verify.sh", "--environment", "restore-drill",
               "--hooks", str(commands), "--recovered-at", (now - timedelta(minutes=5)).isoformat(),
               "--failure-at", now.isoformat(), "--started-at", now.isoformat(), "--output", str(output)]
    subprocess.run(command, check=True)
    assert calls.read_text().splitlines() == ["restore", "reapply-erasure", "verify-schema", "verify-erasure", "smoke"]
    evidence = json.loads(output.read_text())
    assert evidence["rpo_seconds"] == 300
    assert evidence["status"] == "passed"
    with pytest.raises(subprocess.CalledProcessError):
        subprocess.run([value if value != "restore-drill" else "prod" for value in command], check=True)
