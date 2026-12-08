from pathlib import Path

import pika


def connect_broker(user, environment):
    if environment not in {"dev", "test", "prod"}:
        raise ValueError("Unknown broker environment")
    password = Path(f"/run/secrets/{user}").read_text().strip()
    return pika.BlockingConnection(pika.ConnectionParameters(
        host="rabbitmq",
        virtual_host=f"/ta-{environment}",
        credentials=pika.PlainCredentials(user, password),
        blocked_connection_timeout=10,
        socket_timeout=5,
    ))
