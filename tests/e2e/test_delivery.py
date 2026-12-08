from os import environ
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from safarhub_contracts.delivery import (
    RabbitConsumer, consume, consume_in_transaction, publish_pending, record_terminal_event,
)
from test_environment import connect


@pytest.fixture
def connection():
    with psycopg.connect(
        host="postgres", dbname="safarhub", user="raw_migrator",
        password=Path("/run/secrets/raw_migrator").read_text(),
    ) as db:
        db.execute("CREATE TEMP TABLE inbox_events (event_id uuid PRIMARY KEY)")
        db.execute("""
            CREATE TEMP TABLE outbox_events (
                event_id uuid PRIMARY KEY, envelope jsonb NOT NULL,
                created_at timestamptz DEFAULT now(), published_at timestamptz
            )
        """)
        db.execute("CREATE TEMP TABLE outcomes (event_id uuid PRIMARY KEY)")
        db.execute("CREATE TEMP TABLE dead_letter_events (event_id uuid PRIMARY KEY, consumer text, envelope jsonb, "
                   "failure_reason text, delivery_attempt integer, recorded_at timestamptz DEFAULT now())")
        db.commit()
        yield db


def test_publish_after_database_commit_retries_transport_failure(connection):
    event = {"event_id": str(uuid4())}
    with connection.transaction():
        connection.execute("INSERT INTO outbox_events (event_id, envelope) VALUES (%s, %s)",
                           (event["event_id"], Jsonb(event)))

    def disconnected(_event):
        raise ConnectionError("broker disconnected")

    with pytest.raises(ConnectionError):
        publish_pending(connection, disconnected, limit=1)
    assert connection.execute("SELECT published_at FROM outbox_events").fetchone() == (None,)
    connection.commit()

    published = []
    assert publish_pending(connection, published.append, limit=1) == 1
    assert publish_pending(connection, published.append, limit=1) == 0
    assert published == [event]


def test_duplicate_delivery_commits_one_effect(connection):
    event = {"event_id": str(uuid4())}

    def handle(db, envelope):
        db.execute("INSERT INTO outcomes (event_id) VALUES (%s)", (envelope["event_id"],))

    acknowledgments = []
    for _ in range(4):
        consume(connection, event, handle)
        acknowledgments.append(connection.info.transaction_status.name)

    assert acknowledgments == ["IDLE"] * 4
    assert connection.execute("SELECT count(*) FROM outcomes").fetchone() == (1,)


def test_rollback_does_not_reserve_inbox_id(connection):
    event = {"event_id": str(uuid4())}

    def fail(db, envelope):
        db.execute("INSERT INTO outcomes VALUES (%s)", (envelope["event_id"],))
        raise RuntimeError("handler interrupted")

    with pytest.raises(RuntimeError, match="handler interrupted"):
        consume(connection, event, fail)
    assert connection.execute("SELECT count(*) FROM inbox_events").fetchone() == (0,)
    assert connection.execute("SELECT count(*) FROM outcomes").fetchone() == (0,)


def test_inbox_handler_primitive_participates_in_existing_owner_transaction(connection):
    event = {"event_id": str(uuid4())}
    with connection.transaction():
        assert consume_in_transaction(
            connection, event,
            lambda db, envelope: db.execute("INSERT INTO outcomes (event_id) VALUES (%s)",
                                             (envelope["event_id"],)),
        )
        assert connection.info.transaction_status.name == "INTRANS"
    assert connection.execute("SELECT count(*) FROM outcomes WHERE event_id=%s", (event["event_id"],)).fetchone() == (1,)


def test_terminal_valid_event_is_durable_before_dead_letter_ack(connection):
    environment = environ["SAFARHUB_ENV"]
    event_id, evidence_id = uuid4(), uuid4()
    event = {"event_id": str(event_id), "event_type": "raw.message_persisted.v1", "schema_version": 1,
             "occurred_at": "2026-11-22T00:00:00+00:00", "producer": "ta-raw-ingest",
             "environment": environment,
             "aggregate": {"type": "MessageVersion", "id": str(evidence_id), "version": 1},
             "correlation_id": str(uuid4()), "causation_id": None, "source_authorization_revision": 1,
             "payload": {"raw_version_id": str(evidence_id), "authorization_revision": 1,
                         "content_hash": "a" * 64}}
    record_terminal_event(connection, event, "ta-catalog", "HANDLER_FAILED", 5)
    stored = connection.execute("SELECT event_id,consumer,envelope,failure_reason,delivery_attempt "
                                "FROM dead_letter_events").fetchone()
    assert stored == (event_id, "ta-catalog", event, "HANDLER_FAILED", 5)


def test_raw_terminal_event_does_not_retain_encrypted_content(connection):
    environment = environ["SAFARHUB_ENV"]
    event_id, source_id, subject_ref = uuid4(), uuid4(), uuid4()
    event = {"event_id": str(event_id), "event_type": "source.message_observed.v1", "schema_version": 1,
             "occurred_at": "2026-11-22T00:00:00+00:00", "producer": "ta-telegram-listener",
             "environment": environment, "aggregate": {"type": "SourceMessage", "id": str(event_id), "version": 1},
             "correlation_id": str(uuid4()), "causation_id": None, "source_authorization_revision": 1,
             "payload": {"source_id": str(source_id), "subject_ref": str(subject_ref), "message_id": "synthetic",
                         "edit_revision": 1, "authored_at": "2026-11-22T00:00:00+00:00",
                         "received_at": "2026-11-22T00:00:00+00:00", "encrypted_content": "c2Vuc2l0aXZl"}}
    record_terminal_event(connection, event, "ta-raw-ingest", "HANDLER_FAILED", 5)
    stored = connection.execute("SELECT envelope FROM dead_letter_events WHERE event_id=%s", (event_id,)).fetchone()[0]
    assert stored["payload"] == {}
    assert "encrypted_content" not in str(stored)


def test_malformed_message_moves_to_dead_letter(connection):
    environment = environ["SAFARHUB_ENV"]
    with connect("listener", environment) as broker:
        broker.channel().basic_publish(
            "ta.source.events.v1", "source.message_observed.v1", b"not JSON",
        )

    with connect("raw", environment) as broker:
        channel = broker.channel()
        consumer = RabbitConsumer(channel, "ta-raw-ingest", environment=environment)
        method, props, body = get_message(channel, "ta.raw-ingest.source.q")
        consumer.handle(connection, method.delivery_tag, props, body, lambda *_: pytest.fail(
            "Malformed data reached the owner transaction",
        ))
        method, props, body = get_message(channel, "ta.raw-ingest.source.q.dlq")
        assert props.headers["failure_reason"] == "INVALID_EVENT"
        assert body == b"{}"
        channel.basic_ack(method.delivery_tag)


def get_message(channel, queue):
    expires = monotonic() + 5
    while monotonic() < expires:
        method, props, body = channel.basic_get(queue)
        if method:
            return method, props, body
        sleep(0.05)
    pytest.fail(f"No message reached {queue}")
