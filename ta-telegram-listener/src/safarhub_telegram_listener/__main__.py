import json
from datetime import datetime, timezone
from os import environ
from pathlib import Path
from uuid import uuid4

from safarhub_contracts.broker import connect_broker
from safarhub_contracts.delivery import ConfirmedPublisher

from .source import build_synthetic_event


def main():
    environment = environ["SAFARHUB_ENV"]
    fixture = json.loads(Path("fixtures/demo.json").read_text())
    event = build_synthetic_event(
        fixture["source_id"], fixture["subject_ref"], str(uuid4()), fixture["text"],
        datetime.now(timezone.utc), environment,
    )
    with connect_broker("listener", environment) as broker:
        ConfirmedPublisher(broker.channel(), environment=environment)(event)
    print(f"Synthetic observation published: {event['event_id']}")


if __name__ == "__main__":
    main()
