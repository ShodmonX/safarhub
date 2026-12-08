import argparse
import json
from os import environ
from pathlib import Path

import psycopg

from safarhub_contracts.broker import connect_broker
from safarhub_contracts.delivery import ConfirmedPublisher, RabbitConsumer, publish_pending

from .authorization import register_fixture_source
from .ingest import persist_observation


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("seed-demo", "consume-one"))
    action = parser.parse_args().action
    environment = environ["SAFARHUB_ENV"]
    password = Path("/run/secrets/raw_app").read_text().strip()
    with psycopg.connect(host="postgres", dbname="safarhub", user="raw_app", password=password) as db:
        if action == "seed-demo":
            fixture = json.loads(Path("fixtures/demo.json").read_text())
            register_fixture_source(db, fixture["source_id"], fixture["subject_ref"], environment)
            return
        with connect_broker("raw", environment) as broker:
            channel = broker.channel()
            consumer = RabbitConsumer(channel, "ta-raw-ingest", environment=environment)
            for method, properties, body in channel.consume(consumer.queue, inactivity_timeout=5):
                if method is None:
                    raise SystemExit("No source event reached raw ingest")
                stored = []

                def persist(conn, event):
                    stored.append(persist_observation(conn, event, environment=environment))

                consumer.handle(db, method.delivery_tag, properties, body, persist)
                channel.cancel()
                break
            if not stored or stored[0] is None:
                raise SystemExit("No raw observation was accepted")
            published = publish_pending(db, ConfirmedPublisher(broker.channel(), environment=environment), limit=100)
            print(f"Raw observation accepted: {stored[0]}. Outbox messages dispatched in this run: {published}.")


if __name__ == "__main__":
    main()
