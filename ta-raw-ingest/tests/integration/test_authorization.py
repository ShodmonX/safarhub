from datetime import datetime, timezone
import json
from os import environ
from pathlib import Path
from time import sleep
from uuid import uuid4

import pika
import psycopg
import pytest

from safarhub_raw_ingest import authorization
from safarhub_raw_ingest.api import active_evidence, record_listener_heartbeat
from safarhub_contracts.delivery import ConfirmedPublisher, RabbitConsumer, publish_pending
from safarhub_contracts.admin_fence import lock_subject
from safarhub_raw_ingest.authorization import check, revoke, revoke_ai_permission, reconcile_expired, register_fixture_source
from safarhub_raw_ingest.ingest import invalidate_observation, persist_observation
from safarhub_raw_ingest.source_permissions import grant as grant_source_permission, opaque
from safarhub_telegram_listener.source import build_source_event, build_synthetic_event


AT = datetime(2026, 11, 19, 1, tzinfo=timezone.utc)


@pytest.fixture
def database():
    with psycopg.connect(
        host="postgres", dbname="safarhub", user="raw_app",
        password=Path("/run/secrets/raw_app").read_text(),
    ) as connection:
        try:
            yield connection
        finally:
            connection.rollback()


def test_only_collection_and_publication_are_authorized_by_fixture(database):
    environment = environ["SAFARHUB_ENV"]
    source, actor = uuid4(), uuid4()
    evidence = register_fixture_source(database, source, actor, environment)
    assert check(database, actor, source, "message", "COLLECT", AT, environment).allowed
    assert check(database, actor, source, "message", "PUBLISH", AT, environment).allowed
    assert not check(database, actor, source, "message", "AI_PROCESS", AT, environment).allowed
    assert not check(database, actor, source, "message", "CONTACT_RELAY", AT, environment).allowed
    assert not check(database, uuid4(), source, "message", "COLLECT", AT, environment).allowed
    assert not check(database, actor, source, "message", "COLLECT", AT, "prod").allowed
    assert evidence == 1


def test_ingest_keeps_one_encrypted_version_and_outbox_event(database):
    environment = environ["SAFARHUB_ENV"]
    source, actor = uuid4(), uuid4()
    register_fixture_source(database, source, actor, environment)
    event = build_synthetic_event(source, actor, "fixture-1", "A to B 06:00", AT, environment)

    first = persist_observation(database, event, environment=environment, at=AT)
    second = persist_observation(database, event, environment=environment, at=AT)

    assert first == second
    message = database.execute(
        "SELECT encrypted_content FROM message_versions WHERE id = %s", (first,),
    ).fetchone()[0]
    assert "A to B 06:00" not in message
    assert database.execute(
        "SELECT count(*) FROM outbox_events WHERE envelope->'payload'->>'raw_version_id' = %s",
        (str(first),),
    ).fetchone() == (1,)


def test_active_metadata_handles_fixture_infinite_effective_time(database):
    environment = environ["SAFARHUB_ENV"]
    source, actor = uuid4(), uuid4()
    register_fixture_source(database, source, actor, environment)
    event = build_synthetic_event(source, actor, f"infinite-effective-{uuid4()}", "synthetic ride", AT, environment)
    reference = persist_observation(database, event, environment=environment, at=AT)

    row = active_evidence(database, [reference], environment)[0]

    assert row[0] == reference
    assert row[9] == ["COLLECT", "PUBLISH"]
    assert row[10] == 1
    assert row[11] is None


def test_withdrawal_is_idempotent_and_does_not_revoke_unrelated_sources(database):
    environment = environ["SAFARHUB_ENV"]
    first, second, actor = uuid4(), uuid4(), uuid4()
    for source in (first, second):
        register_fixture_source(database, source, actor, environment)
    accepted = build_synthetic_event(first, actor, "same-1", "synthetic advert", AT, environment)
    version = persist_observation(database, accepted, environment=environment, at=AT)

    revoke(database, first, actor, at=AT, environment=environment)
    revoke(database, first, actor, at=AT, environment=environment)

    assert persist_observation(database, accepted, environment=environment, at=AT) is None
    assert not check(database, actor, first, "same-1", "PUBLISH", AT, environment).allowed
    assert check(database, actor, second, "same-1", "PUBLISH", AT, environment).allowed
    assert database.execute(
        "SELECT revoked_at FROM message_versions WHERE id = %s", (version,),
    ).fetchone() == (AT,)
    assert database.execute(
        "SELECT count(*) FROM outbox_events WHERE envelope->>'event_type' = 'raw.message_revoked.v1'"
        " AND envelope->'payload'->>'raw_version_id' = %s",
        (str(version),),
    ).fetchone() == (1,)


def test_ai_only_revocation_keeps_publication_and_raw_evidence(database):
    environment = environ["SAFARHUB_ENV"]
    source, actor = uuid4(), uuid4()
    register_fixture_source(database, source, actor, environment)
    database.execute("UPDATE source_authorizations SET purposes=ARRAY['COLLECT','PUBLISH','AI_PROCESS'],"
                     "ai_proof_ref='fixture-ai' WHERE source_id=%s AND subject_ref=%s", (source, actor))
    event = build_synthetic_event(source, actor, "ai-only-1", "synthetic advert", AT, environment)
    version = persist_observation(database, event, environment=environment, at=AT)

    revoke_ai_permission(database, source, actor, at=AT, environment=environment)

    assert check(database, actor, source, "ai-only-1", "PUBLISH", AT, environment).allowed
    assert not check(database, actor, source, "ai-only-1", "AI_PROCESS", AT, environment).allowed
    assert database.execute("SELECT revoked_at,encrypted_content IS NOT NULL FROM message_versions WHERE id=%s",
                            (version,)).fetchone() == (None, True)


def test_startup_reconciliation_erases_expired_grant_evidence(database):
    environment = environ["SAFARHUB_ENV"]
    source, actor = uuid4(), uuid4()
    register_fixture_source(database, source, actor, environment)
    event = build_synthetic_event(source, actor, "expired-1", "synthetic advert", AT, environment)
    version = persist_observation(database, event, environment=environment, at=AT)
    database.execute("UPDATE source_authorizations SET expires_at=%s WHERE source_id=%s AND subject_ref=%s",
                     (AT.replace(year=AT.year - 1), source, actor))
    database.commit()

    assert reconcile_expired(database, at=AT, environment=environment) == 1
    assert database.execute("SELECT revoked_at,encrypted_content FROM message_versions WHERE id=%s",
                            (version,)).fetchone() == (AT, None)


def test_expiry_reconciliation_rechecks_renewal_after_subject_lock(database, monkeypatch):
    environment = environ["SAFARHUB_ENV"]
    source, actor = uuid4(), uuid4()
    register_fixture_source(database, source, actor, environment)
    database.execute("UPDATE source_authorizations SET expires_at=%s WHERE source_id=%s AND subject_ref=%s",
                     (AT.replace(year=AT.year - 1), source, actor))
    database.commit()
    original_lock = authorization.lock_subject
    renewed = False

    def renew_before_recheck(connection, env, source_ref, subject_ref):
        nonlocal renewed
        if not renewed:
            renewed = True
            connection.execute("UPDATE source_authorizations SET expires_at=%s,revision=revision+1 "
                               "WHERE source_id=%s AND subject_ref=%s AND environment=%s",
                               (AT.replace(year=AT.year + 1), source, actor, environment))
        original_lock(connection, env, source_ref, subject_ref)

    monkeypatch.setattr(authorization, "lock_subject", renew_before_recheck)

    assert authorization.reconcile_expired(database, at=AT, environment=environment) == 0
    assert database.execute("SELECT revoked_at,revision FROM source_authorizations "
                            "WHERE source_id=%s AND subject_ref=%s", (source, actor)).fetchone() == (None, 2)


def test_cli_reconsent_erases_expired_collection_epoch_before_renewal(database, monkeypatch):
    environment = environ["SAFARHUB_ENV"]
    chat_id, user_id = -100555700001, 7456123
    source, actor = opaque("chat", chat_id), opaque("subject", user_id)
    monkeypatch.setenv("TELEGRAM_GROUP_CHAT_IDS", str(chat_id))
    monkeypatch.setenv("TELEGRAM_SOURCE_PERMISSION_REF", "cli-expiry-proof")
    grant_source_permission(database, chat_id, user_id)
    at = datetime.now(timezone.utc)
    event = build_synthetic_event(source, actor, "cli-expiry-message", "synthetic ride", at, environment)
    version = persist_observation(database, event, environment=environment, at=at)
    database.execute("UPDATE source_authorizations SET effective_at=now()-interval '2 seconds', "
                     "expires_at=now()-interval '1 second' "
                     "WHERE source_id=%s AND subject_ref=%s", (source, actor))

    grant_source_permission(database, chat_id, user_id)

    assert database.execute("SELECT revoked_at IS NOT NULL,encrypted_content FROM message_versions WHERE id=%s",
                            (version,)).fetchone() == (True, None)
    assert database.execute("SELECT count(*) FROM outbox_events WHERE envelope->>'event_type'='raw.message_revoked.v1' "
                            "AND envelope->'payload'->>'raw_version_id'=%s", (str(version),)).fetchone() == (1,)
    assert check(database, actor, source, "cli-expiry-message", "PUBLISH", datetime.now(timezone.utc),
                 environment).allowed


def test_heartbeat_keeps_exact_last_match_time_and_accumulates_counts(database):
    source = uuid4()
    first_received = datetime(2026, 11, 22, 10, 15, tzinfo=timezone.utc)
    last_matched = datetime(2026, 11, 22, 10, 14, 59, 123456, tzinfo=timezone.utc)
    later_received = datetime(2026, 11, 22, 10, 16, tzinfo=timezone.utc)

    record_listener_heartbeat(database, source, first_received, 5, last_matched)
    record_listener_heartbeat(database, source, later_received, 0, None)

    assert database.execute("SELECT received_at,event_count,matched_at FROM listener_heartbeats "
                            "WHERE source_id=%s", (source,)).fetchone() == (later_received, 5, last_matched)


def test_legacy_writer_insert_inherits_current_collection_epoch(database):
    environment = environ["SAFARHUB_ENV"]
    source, actor, message_id = uuid4(), uuid4(), "legacy-writer-transition"
    register_fixture_source(database, source, actor, environment)
    epoch = database.execute("SELECT collection_epoch FROM source_authorizations WHERE source_id=%s "
                             "AND subject_ref=%s", (source, actor)).fetchone()[0]

    inserted_epoch = database.execute("""
        INSERT INTO message_versions(id,source_id,subject_ref,message_id,edit_revision,
          authorization_revision,permission_ref,authored_at,received_at,encrypted_content,content_hash)
        VALUES (%s,%s,%s,%s,0,1,'synthetic-fixture',%s,%s,'encrypted-fixture','hash-fixture')
        RETURNING collection_epoch
    """, (uuid4(), source, actor, message_id, AT, AT)).fetchone()[0]

    assert inserted_epoch == epoch


def test_metadata_only_edit_invalidation_erases_prior_ciphertext_and_blocks_older_updates(database):
    environment = environ["SAFARHUB_ENV"]
    source, actor = uuid4(), uuid4()
    register_fixture_source(database, source, actor, environment)
    event = build_synthetic_event(source, actor, "metadata-invalidation", "synthetic ride", AT, environment)
    version = persist_observation(database, event, environment=environment, at=AT)

    assert invalidate_observation(database, source, actor, "metadata-invalidation", 10,
                                  environment=environment, at=AT) is True
    assert invalidate_observation(database, source, actor, "metadata-invalidation", 30,
                                  environment=environment, at=AT) is True
    delayed_edit = build_source_event(source, actor, "metadata-invalidation", "delayed edit", AT,
                                      environment, 1, edit_revision=20)
    assert persist_observation(database, delayed_edit, environment=environment, at=AT) is None
    assert database.execute("SELECT revoked_at,encrypted_content,content_hash FROM message_versions WHERE id=%s",
                            (version,)).fetchone() == (AT, None, None)
    assert database.execute("SELECT edit_revision,encrypted_content,content_hash,revoked_at "
                            "FROM message_versions WHERE source_id=%s AND message_id=%s "
                            "ORDER BY edit_revision DESC LIMIT 1", (source, "metadata-invalidation")).fetchone() == (
                                30, None, None, AT)
    assert database.execute("SELECT count(*) FROM outbox_events WHERE envelope->>'event_type'='raw.message_revoked.v1' "
                            "AND envelope->'payload'->>'raw_version_id'=%s", (str(version),)).fetchone() == (1,)
    assert invalidate_observation(database, source, actor, "metadata-invalidation", 20,
                                  environment=environment, at=AT) is False
    assert invalidate_observation(database, source, actor, "unknown-lineage", 40,
                                  environment=environment, at=AT) is False
    assert database.execute("SELECT count(*) FROM message_versions WHERE source_id=%s AND message_id=%s",
                            (source, "unknown-lineage")).fetchone() == (0,)


def test_equal_revision_invalidation_fails_closed_for_same_second_edits(database):
    environment = environ["SAFARHUB_ENV"]
    source, actor = uuid4(), uuid4()
    register_fixture_source(database, source, actor, environment)
    revision = 2**31 + 42
    event = build_source_event(source, actor, "same-second-edit", "accepted before excluded edit", AT,
                               environment, 1, edit_revision=revision)
    version = persist_observation(database, event, environment=environment, at=AT)

    assert invalidate_observation(database, source, actor, "same-second-edit", revision,
                                  environment=environment, at=AT) is True
    assert database.execute("SELECT revoked_at,encrypted_content FROM message_versions WHERE id=%s",
                            (version,)).fetchone() == (AT, None)
    replay = build_source_event(source, actor, "same-second-edit", "excluded edit content", AT,
                                environment, 1, edit_revision=revision)
    assert persist_observation(database, replay, environment=environment, at=AT) is None


def test_subject_fence_uses_a_bounded_database_lock_wait(database):
    environment, source, subject = "test", str(uuid4()), str(uuid4())
    lock_name = f"safarhub-admin-v1:subject:{environment}:{source}:{subject}"
    database.rollback()
    with psycopg.connect(host="postgres", dbname="safarhub", user="raw_app",
                         password=Path("/run/secrets/raw_app").read_text()) as holder:
        holder.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (lock_name,))
        database.execute("SET LOCAL statement_timeout='4s'")
        with pytest.raises(psycopg.errors.LockNotAvailable):
            lock_subject(database, environment, source, subject)


def test_epoch_migration_backfills_ai_revision_and_sentinels_unmatched_0007_rows(monkeypatch):
    import importlib.util
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import create_engine
    from sqlalchemy.engine import URL

    class RollbackFixture(Exception):
        pass

    migration_path = Path(__file__).parents[2] / "alembic" / "versions" / "0008_collection_epoch_rollout_compat.py"
    spec = importlib.util.spec_from_file_location("test_epoch_rollout_migration", migration_path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine(URL.create("postgresql+psycopg", username="raw_migrator",
                                      password=Path("/run/secrets/raw_migrator").read_text(),
                                      host="postgres", database="safarhub"))
    with engine.connect() as connection:
        try:
            with connection.begin():
                connection.exec_driver_sql("DROP TRIGGER IF EXISTS message_versions_collection_epoch ON raw.message_versions")
                connection.exec_driver_sql("DROP FUNCTION IF EXISTS raw.inherit_message_collection_epoch()")
                connection.exec_driver_sql("ALTER TABLE raw.message_versions DROP COLUMN IF EXISTS collection_epoch")
                connection.exec_driver_sql("ALTER TABLE raw.source_authorizations DROP COLUMN IF EXISTS collection_epoch")
                source, subject = uuid4(), uuid4()
                effective_at = AT.replace(hour=0)
                connection.exec_driver_sql("""
                    INSERT INTO raw.source_authorizations(source_id,subject_ref,environment,revision,effective_at,
                      purposes,proof_ref,ai_proof_ref)
                    VALUES (%s,%s,'test',2,%s,ARRAY['COLLECT','PUBLISH'],'migration-proof',NULL)
                """, (source, subject, effective_at))
                accepted = uuid4()
                connection.exec_driver_sql("""
                    INSERT INTO raw.message_versions(id,source_id,subject_ref,message_id,edit_revision,
                      authorization_revision,permission_ref,authored_at,received_at,encrypted_content,content_hash)
                    VALUES (%s,%s,%s,'migration-ai-revision',0,1,'migration-proof',%s,%s,'ciphertext','hash')
                """, (accepted, source, subject, effective_at, AT))
                unmatched = uuid4()
                connection.exec_driver_sql("""
                    INSERT INTO raw.message_versions(id,source_id,subject_ref,message_id,edit_revision,
                      authorization_revision,permission_ref,authored_at,received_at,encrypted_content,content_hash)
                    VALUES (%s,%s,%s,'migration-unmatched-proof',0,1,'old-proof',%s,%s,'ciphertext','hash')
                """, (unmatched, source, subject, effective_at, AT))
                prior_epoch = uuid4()
                prior_received = AT.replace(day=18)
                connection.exec_driver_sql("""
                    INSERT INTO raw.message_versions(id,source_id,subject_ref,message_id,edit_revision,
                      authorization_revision,permission_ref,authored_at,received_at,encrypted_content,content_hash)
                    VALUES (%s,%s,%s,'migration-prior-epoch',0,1,'migration-proof',%s,%s,'ciphertext','hash')
                """, (prior_epoch, source, subject, prior_received, prior_received))
                monkeypatch.setattr(migration, "op", Operations(MigrationContext.configure(connection)))

                migration.upgrade()

                rows = dict(connection.exec_driver_sql("SELECT id,collection_epoch FROM raw.message_versions "
                                                       "WHERE id=ANY(%s::uuid[])",
                                                       ([accepted, unmatched, prior_epoch],)).fetchall())
                grant_epoch = connection.exec_driver_sql("SELECT collection_epoch FROM raw.source_authorizations "
                                                         "WHERE source_id=%s AND subject_ref=%s", (source, subject)).fetchone()[0]
                assert rows[accepted] == grant_epoch
                assert rows[unmatched] == datetime(1900, 1, 1, tzinfo=timezone.utc)
                assert rows[prior_epoch] == datetime(1900, 1, 1, tzinfo=timezone.utc)
                assert connection.exec_driver_sql("SELECT count(*) FROM raw.message_versions "
                                                  "WHERE collection_epoch IS NULL").fetchone()[0] == 0
                raise RollbackFixture
        except RollbackFixture:
            pass
    engine.dispose()


def test_epoch_migration_uses_existing_collection_epoch_when_effective_at_advanced(monkeypatch):
    import importlib.util
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import create_engine
    from sqlalchemy.engine import URL

    class RollbackFixture(Exception):
        pass

    migration_path = Path(__file__).parents[2] / "alembic" / "versions" / "0008_collection_epoch_rollout_compat.py"
    spec = importlib.util.spec_from_file_location("test_epoch_existing_column_migration", migration_path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine(URL.create("postgresql+psycopg", username="raw_migrator",
                                      password=Path("/run/secrets/raw_migrator").read_text(),
                                      host="postgres", database="safarhub"))
    with engine.connect() as connection:
        try:
            with connection.begin():
                connection.exec_driver_sql("ALTER TABLE raw.message_versions ALTER COLUMN collection_epoch DROP NOT NULL")
                connection.exec_driver_sql("DROP TRIGGER IF EXISTS message_versions_collection_epoch ON raw.message_versions")
                source, subject, message_id = uuid4(), uuid4(), uuid4()
                collection_epoch = AT.replace(day=1)
                effective_at = AT.replace(day=20)
                connection.exec_driver_sql("""
                    INSERT INTO raw.source_authorizations(source_id,subject_ref,environment,revision,effective_at,
                      collection_epoch,purposes,proof_ref,ai_proof_ref)
                    VALUES (%s,%s,'test',3,%s,%s,ARRAY['COLLECT','PUBLISH'],'migration-proof',NULL)
                """, (source, subject, effective_at, collection_epoch))
                message = connection.exec_driver_sql("""
                    INSERT INTO raw.message_versions(id,source_id,subject_ref,message_id,edit_revision,
                      authorization_revision,permission_ref,collection_epoch,authored_at,received_at,
                      encrypted_content,content_hash)
                    VALUES (%s,%s,%s,%s,0,2,'migration-proof',%s,%s,%s,'ciphertext','hash')
                    RETURNING id
                """, (uuid4(), source, subject, f"migration-existing-epoch-{message_id}", collection_epoch,
                      AT, AT)).fetchone()[0]
                connection.exec_driver_sql("UPDATE raw.message_versions SET collection_epoch=NULL WHERE id=%s",
                                           (message,))
                monkeypatch.setattr(migration, "op", Operations(MigrationContext.configure(connection)))

                migration.upgrade()

                backfilled_epoch = connection.exec_driver_sql(
                    "SELECT collection_epoch FROM raw.message_versions WHERE id=%s", (message,)
                ).fetchone()[0]
                assert backfilled_epoch == collection_epoch
                assert backfilled_epoch != datetime(1900, 1, 1, tzinfo=timezone.utc)
                raise RollbackFixture
        except RollbackFixture:
            pass
    engine.dispose()


def test_synthetic_observation_traverses_broker_and_raw_outbox(database):
    environment = environ["SAFARHUB_ENV"]
    source, actor = uuid4(), uuid4()
    register_fixture_source(database, source, actor, environment)
    database.commit()
    event = build_synthetic_event(source, actor, "broker-fixture", "A to B", AT, environment)

    try:
        with broker_connection("listener", environment) as broker:
            ConfirmedPublisher(broker.channel(), environment=environment)(event)

        with broker_connection("raw", environment) as broker:
            channel = broker.channel()
            consumer = RabbitConsumer(channel, "ta-raw-ingest", environment=environment)
            delivered = False
            for _ in range(100):
                method, properties, body = channel.basic_get(consumer.queue)
                if method is None:
                    sleep(0.02)
                    continue
                received = json.loads(body)
                consumer.handle(database, method.delivery_tag, properties, body,
                                lambda db, item: persist_observation(db, item, environment=environment))
                if received.get("event_id") == event["event_id"]:
                    delivered = True
                    break
            assert delivered

            publisher = ConfirmedPublisher(broker.channel(), environment=environment)
            for _ in range(100):
                publish_pending(database, publisher, limit=20)
                published = database.execute("""
                    SELECT published_at FROM outbox_events WHERE envelope ->> 'causation_id'=%s
                """, (event["event_id"],)).fetchone()
                if published and published[0] is not None:
                    break

        published_at = database.execute("""
            SELECT published_at FROM outbox_events
            WHERE envelope ->> 'causation_id' = %s
        """, (event["event_id"],)).fetchone()
        assert published_at and published_at[0] is not None
    finally:
        database.rollback()
        with database.transaction():
            database.execute("DELETE FROM outbox_events WHERE envelope ->> 'causation_id' = %s",
                             (event["event_id"],))
            database.execute("DELETE FROM inbox_events WHERE event_id = %s", (event["event_id"],))
            database.execute("DELETE FROM message_versions WHERE source_id = %s", (source,))
            database.execute("DELETE FROM source_authorizations WHERE source_id = %s", (source,))


def broker_connection(user, environment):
    password = Path(f"/run/secrets/{user}").read_text()
    return pika.BlockingConnection(pika.ConnectionParameters(
        host="rabbitmq", virtual_host=f"/ta-{environment}",
        credentials=pika.PlainCredentials(user, password),
    ))
