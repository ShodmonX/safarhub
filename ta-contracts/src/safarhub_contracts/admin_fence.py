"""Namespaced advisory locks shared by catalog review and raw consent writes."""


def lock_subject(connection, environment: str, source_id: str, subject_ref: str) -> None:
    connection.execute("SET LOCAL lock_timeout='2s'")
    connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                       (f"safarhub-admin-v1:subject:{environment}:{source_id}:{subject_ref}",))


def lock_message(connection, environment: str, source_id: str, message_id: str) -> None:
    connection.execute("SET LOCAL lock_timeout='2s'")
    connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                       (f"safarhub-admin-v1:message:{environment}:{source_id}:{message_id}",))
