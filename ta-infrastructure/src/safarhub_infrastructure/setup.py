import base64
import json
from pathlib import Path
from urllib.parse import quote
from urllib.request import Request, urlopen

import psycopg
from psycopg import sql
from safarhub_contracts.delivery import DEAD_LETTER_EXCHANGE, RETRY_EXCHANGE, consumer_queue
from safarhub_contracts.events import CONTRACTS

from .secrets import local_environment, read_secret


def rabbit_request(method, path, data=None):
    secret = read_secret("rabbit_admin")
    credential = base64.b64encode(f"bootstrap:{secret}".encode()).decode()
    request = Request(
        f"http://rabbitmq:15672/api/{path}",
        data=json.dumps(data).encode() if data is not None else None,
        method=method,
        headers={"Authorization": f"Basic {credential}", "Content-Type": "application/json"},
    )
    with urlopen(request, timeout=10) as response:
        body = response.read()
    return json.loads(body) if body else None


def setup_database():
    with psycopg.connect(
        host="postgres", dbname="safarhub", user="postgres",
        password=read_secret("postgres_admin"),
    ) as connection:
        connection.execute("SELECT pg_advisory_xact_lock(74566001)")
        for role in ("raw_app", "raw_migrator", "catalog_app", "catalog_migrator",
                     "booking_app", "booking_migrator", "admin_app", "admin_migrator"):
            exists = connection.execute(
                "SELECT 1 FROM pg_roles WHERE rolname = %s", (role,),
            ).fetchone()
            if not exists:
                connection.execute(sql.SQL("CREATE ROLE {} LOGIN").format(sql.Identifier(role)))
            connection.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                sql.Identifier(role), sql.Literal(read_secret(role)),
            ))
        connection.execute(Path("ta-infrastructure/postgres/roles.sql").read_text())


def topology_bindings():
    for contract in CONTRACTS.values():
        for consumer in contract["consumers"]:
            yield contract["exchange"], consumer_queue(consumer), contract["routing_key"]


def setup_broker(environment):
    vhost = quote(f"/ta-{environment}", safe="")
    rabbit_request("PUT", f"vhosts/{vhost}", {})
    topology = json.loads(Path("ta-infrastructure/rabbitmq/definitions.json").read_text())
    bindings = set(topology_bindings())
    queues = {queue for _, queue, _ in bindings}
    exchanges = {exchange for exchange, _, _ in bindings} | {RETRY_EXCHANGE, DEAD_LETTER_EXCHANGE}
    for exchange in sorted(exchanges):
        rabbit_request("PUT", f"exchanges/{vhost}/{exchange}", {"type": "topic", "durable": True})
    for queue in sorted(queues):
        rabbit_request("PUT", f"queues/{vhost}/{queue}", {"durable": True})
        rabbit_request("PUT", f"queues/{vhost}/{queue}.retry", {
            "durable": True,
            "arguments": {
                "x-message-ttl": topology["retry_delay_ms"],
                "x-dead-letter-exchange": "",
                "x-dead-letter-routing-key": queue,
            },
        })
        rabbit_request("PUT", f"queues/{vhost}/{queue}.dlq", {"durable": True})
        bindings.add((RETRY_EXCHANGE, f"{queue}.retry", queue))
        bindings.add((DEAD_LETTER_EXCHANGE, f"{queue}.dlq", queue))
    for source, destination, routing_key in sorted(bindings):
        rabbit_request("POST", f"bindings/{vhost}/e/{source}/q/{destination}", {
            "routing_key": routing_key,
        })

    for user, permissions in topology["runtime_users"].items():
        rabbit_request("PUT", f"users/{user}", {"password": read_secret(user), "tags": ""})
        rabbit_request("PUT", f"permissions/{vhost}/{user}", {
            "configure": r"^$", **permissions,
        })


if __name__ == "__main__":
    environment = local_environment()
    setup_database()
    setup_broker(environment)
