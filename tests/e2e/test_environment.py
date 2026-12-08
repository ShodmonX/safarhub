import json
import os
from pathlib import Path
from urllib.error import HTTPError

import pika
import psycopg
import pytest
from psycopg.errors import InsufficientPrivilege

from safarhub_infrastructure.setup import rabbit_request, topology_bindings


def test_isolation():
    with psycopg.connect(
        host="postgres",
        dbname="safarhub",
        user="raw_app",
        password=Path("/run/secrets/raw_app").read_text(),
    ) as connection:
        with pytest.raises(InsufficientPrivilege):
            connection.execute("CREATE TABLE trip.forbidden (id integer)")
        connection.rollback()
        assert connection.execute("SELECT current_schema()").fetchone() == ("raw",)
        with pytest.raises(InsufficientPrivilege):
            connection.execute("CREATE TABLE raw.runtime_ddl (id integer)")

    listener_password = Path("/run/secrets/listener").read_text()
    credentials = pika.PlainCredentials("listener", listener_password)
    with pytest.raises(pika.exceptions.ProbableAccessDeniedError):
        pika.BlockingConnection(pika.ConnectionParameters(
            host="rabbitmq", virtual_host="/ta-prod", credentials=credentials,
        ))


def test_synthetic_message_reaches_raw_queue():
    environment = os.environ["SAFARHUB_ENV"]
    bindings = rabbit_request("GET", "bindings/%2Fta-" + environment)
    active = {
        (binding["source"], binding["destination"], binding["routing_key"])
        for binding in bindings
    }
    assert set(topology_bindings()) <= active

    message = {"source_id": "synthetic", "message_id": "smoke", "environment": environment}
    with connect("listener", environment) as producer:
        channel = producer.channel()
        channel.confirm_delivery()
        with pytest.raises(pika.exceptions.UnroutableError):
            channel.basic_publish("ta.source.events.v1", "unbound", b"{}", mandatory=True)
        channel.basic_publish("ta.source.events.v1", "source.message_observed.v1",
                              json.dumps(message).encode(), mandatory=True)

    with connect("raw", environment) as consumer:
        channel = consumer.channel()
        method, _, body = channel.basic_get("ta.raw-ingest.source.q")
        assert method is not None
        assert json.loads(body) == message
        channel.basic_ack(method.delivery_tag)
        with pytest.raises(pika.exceptions.ChannelClosedByBroker, match="ACCESS_REFUSED"):
            channel.basic_publish("ta.source.events.v1", "source.message_observed.v1", b"{}")
            channel.queue_declare("ta.raw-ingest.source.q", passive=True)

    with pytest.raises(HTTPError) as error:
        rabbit_request("GET", "vhosts/%2Fta-prod")
    assert error.value.code == 404


def connect(user, environment):
    password = Path(f"/run/secrets/{user}").read_text()
    return pika.BlockingConnection(pika.ConnectionParameters(
        host="rabbitmq",
        virtual_host=f"/ta-{environment}",
        credentials=pika.PlainCredentials(user, password),
    ))
