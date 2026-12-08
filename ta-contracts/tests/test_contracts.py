from copy import deepcopy
from uuid import uuid4

import pytest

from safarhub_contracts.events import CONTRACTS, validate_event


def source_event():
    return {
        "event_id": str(uuid4()),
        "event_type": "source.message_observed.v1",
        "schema_version": 1,
        "occurred_at": "2026-11-18T16:00:00Z",
        "producer": "ta-telegram-listener",
        "environment": "dev",
        "aggregate": {"type": "source_message", "id": str(uuid4()), "version": 1},
        "correlation_id": str(uuid4()),
        "source_authorization_revision": 1,
        "payload": {
            "source_id": str(uuid4()),
            "subject_ref": str(uuid4()),
            "message_id": "synthetic-01",
            "edit_revision": 0,
            "authored_at": "2026-11-18T16:00:00Z",
            "received_at": "2026-11-18T16:00:01Z",
            "encrypted_content": "Y2lwaGVydGV4dA==",
        },
    }


def test_every_contract_has_one_producer_and_routing_key():
    assert len(CONTRACTS) == 19
    assert all(name == item["routing_key"] for name, item in CONTRACTS.items())
    assert all(item["consumers"] and item["producer"] for item in CONTRACTS.values())


def test_source_contract_accepts_older_fixture_without_optional_metadata():
    validate_event(source_event(), environment="dev")


def test_older_consumer_ignores_future_optional_payload_field():
    event = source_event()
    event["payload"]["next_format"] = "v1 additive extension"
    compatible = validate_event(event, environment="dev", consumer_compatible=True)
    assert "next_format" not in compatible["payload"]


@pytest.mark.parametrize(("field", "value"), [
    ("event_type", "source.message.observed.v1"),
    ("occurred_at", "yesterday"),
    ("producer", "ta-raw-ingest"),
    ("environment", "prod"),
    ("source_authorization_revision", 0),
])
def test_envelope_rejects_invalid_values(field, value):
    event = source_event()
    event[field] = value
    with pytest.raises(ValueError):
        validate_event(event, environment="dev")


def test_payload_cannot_contain_cleartext():
    event = deepcopy(source_event())
    event["payload"]["text"] = "raw advert"
    with pytest.raises(ValueError):
        validate_event(event, environment="dev")
