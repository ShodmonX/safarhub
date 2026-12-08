import json

import pika
from psycopg.pq import TransactionStatus
from psycopg.types.json import Jsonb

from .events import CONTRACTS, validate_event

RETRY_EXCHANGE = "ta.retry.v1"
DEAD_LETTER_EXCHANGE = "ta.dlx.v1"


def consumer_queue(consumer):
    if consumer == "ta-raw-ingest":
        return "ta.raw-ingest.source.q"
    return f"ta.{consumer.removeprefix('ta-')}.events.q"


def enqueue(connection, event, *, environment):
    """Append to the outbox within the transaction of the state change."""
    if connection.info.transaction_status != TransactionStatus.INTRANS:
        raise RuntimeError("An active owner transaction is required")
    validate_event(event, environment=environment)
    connection.execute(
        "INSERT INTO outbox_events (event_id, envelope) VALUES (%s, %s)",
        (event["event_id"], Jsonb(event)),
    )


def require_idle(connection):
    if connection.info.transaction_status != TransactionStatus.IDLE:
        raise RuntimeError("Delivery requires an idle PostgreSQL connection")


def publish_pending(connection, publish, *, limit):
    require_idle(connection)
    published = 0
    for _ in range(limit):
        with connection.transaction():
            row = connection.execute("""
                SELECT event_id, envelope FROM outbox_events
                WHERE published_at IS NULL
                ORDER BY created_at, event_id
                LIMIT 1 FOR UPDATE SKIP LOCKED
            """).fetchone()
            if row is None:
                break
            event_id, event = row
            publish(event)
            connection.execute(
                "UPDATE outbox_events SET published_at = now() WHERE event_id = %s", (event_id,),
            )
            published += 1
    return published


def consume_in_transaction(connection, event, handler):
    """Apply inbox deduplication and handler effects inside the caller's owner transaction."""
    if connection.info.transaction_status != TransactionStatus.INTRANS:
        raise RuntimeError("An active owner transaction is required")
    receipt = connection.execute("""
        INSERT INTO inbox_events (event_id) VALUES (%s)
        ON CONFLICT (event_id) DO NOTHING RETURNING event_id
    """, (event["event_id"],)).fetchone()
    if receipt is None:
        return False
    handler(connection, event)
    return True


def consume(connection, event, handler):
    """Commit the inbox receipt and handler effects before returning to the ACK caller."""
    require_idle(connection)
    with connection.transaction():
        return consume_in_transaction(connection, event, handler)


def record_terminal_event(connection, event, consumer, reason, attempt):
    """Persist a validated, bounded terminal envelope before its Rabbit ACK."""
    require_idle(connection)
    validate_event(event, environment=event["environment"], consumer_compatible=True)
    if consumer not in CONTRACTS[event["event_type"]]["consumers"] or type(attempt) is not int or attempt < 1:
        raise ValueError("Invalid terminal delivery metadata")
    # Only the catalog replay consumer needs the original accepted evidence envelope.
    # Source-ingest terminal rows are operational metadata; retaining their encrypted
    # Telegram payload would outlive consent erasure.
    stored = event if consumer == "ta-catalog" else {
        key: event[key] for key in ("event_id", "event_type", "schema_version", "occurred_at",
                                    "producer", "environment", "aggregate", "correlation_id",
                                    "causation_id", "source_authorization_revision") if key in event
    } | {"payload": {}}
    with connection.transaction():
        connection.execute("""INSERT INTO dead_letter_events(event_id,consumer,envelope,failure_reason,delivery_attempt)
            VALUES (%s,%s,%s,%s,%s) ON CONFLICT (event_id) DO NOTHING""",
            (event["event_id"], consumer, Jsonb(stored), reason[:40], attempt))


class ConfirmedPublisher:
    def __init__(self, channel, *, environment):
        self.channel = channel
        self.environment = environment
        channel.confirm_delivery()

    def __call__(self, event):
        validate_event(event, environment=self.environment)
        contract = CONTRACTS[event["event_type"]]
        self.channel.basic_publish(
            exchange=contract["exchange"],
            routing_key=contract["routing_key"],
            body=json.dumps(event, separators=(",", ":")).encode(),
            properties=pika.BasicProperties(
                delivery_mode=2, content_type="application/json", message_id=event["event_id"],
            ),
            mandatory=True,
        )


class RabbitConsumer:
    def __init__(self, channel, consumer, *, environment):
        self.channel = channel
        self.consumer = consumer
        self.environment = environment
        self.queue = consumer_queue(consumer)
        channel.confirm_delivery()

    def handle(self, connection, delivery_tag, properties, body, handler):
        try:
            if len(body) > 300_000:
                raise ValueError("Oversize event")
            event = validate_event(
                json.loads(body), environment=self.environment, consumer_compatible=True,
            )
            contract = CONTRACTS[event["event_type"]]
            if self.consumer not in contract["consumers"]:
                raise ValueError("Unexpected consumer")
        except ValueError:
            self.move(delivery_tag, DEAD_LETTER_EXCHANGE, b"{}", "INVALID_EVENT", 0)
            return

        headers = properties.headers or {}
        attempt = headers.get("safarhub_delivery_attempt", 1)
        if type(attempt) is not int or attempt < 1:
            self.move(delivery_tag, DEAD_LETTER_EXCHANGE, b"{}", "INVALID_ATTEMPT", 0)
            return

        try:
            consume(connection, event, handler)
        except Exception:
            # Retry through this consumer's delayed queue. Keep the original
            # delivery unacknowledged until the retry or quarantine is confirmed.
            destination = (
                RETRY_EXCHANGE if attempt < contract["max_delivery_attempts"]
                else DEAD_LETTER_EXCHANGE
            )
            if destination == DEAD_LETTER_EXCHANGE:
                record_terminal_event(connection, event, self.consumer, "HANDLER_FAILED", attempt)
            self.move(delivery_tag, destination, body, "HANDLER_FAILED", attempt + 1)
            return
        self.channel.basic_ack(delivery_tag)

    def move(self, delivery_tag, exchange, body, reason, attempt):
        self.channel.basic_publish(
            exchange=exchange,
            routing_key=self.queue,
            body=body,
            properties=pika.BasicProperties(delivery_mode=2, content_type="application/json",
                                            headers={"failure_reason": reason,
                                                     "safarhub_delivery_attempt": attempt}),
            mandatory=True,
        )
        self.channel.basic_ack(delivery_tag)
