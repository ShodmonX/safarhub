#!/bin/sh
set -eu

source_db="safarhub_restore_source_$$"
restore_db="safarhub_restore_verify_$$"
snapshot=$(mktemp)
ledger=$(mktemp)
source_created=0
restore_created=0
fixture_id=$(cat /proc/sys/kernel/random/uuid)
source_id=$(cat /proc/sys/kernel/random/uuid)
subject_ref=$(cat /proc/sys/kernel/random/uuid)
fixture_epoch=$(date -u '+%Y-%m-%dT%H:%M:%S.%NZ')
cleanup() {
    if [ "$restore_created" -eq 1 ]; then dropdb --if-exists --username=postgres "$restore_db"; fi
    if [ "$source_created" -eq 1 ]; then dropdb --if-exists --username=postgres "$source_db"; fi
    rm -f "$snapshot" "$ledger"
}
trap cleanup EXIT HUP INT TERM

# Copy only the dedicated test database; the source and restored clones are disposable.
pg_dump --username=postgres --format=custom --file="$snapshot" safarhub
createdb --username=postgres "$source_db"
source_created=1
pg_restore --exit-on-error --username=postgres --dbname="$source_db" "$snapshot"
psql --quiet --tuples-only --no-align --username=postgres --dbname="$source_db" \
    -v ON_ERROR_STOP=1 -v fixture_id="$fixture_id" -v source_id="$source_id" \
    -v subject_ref="$subject_ref" -v fixture_epoch="$fixture_epoch" <<'SQL'
INSERT INTO raw.source_authorizations
  (source_id,subject_ref,environment,revision,effective_at,collection_epoch,purposes,proof_ref)
VALUES (:'source_id'::uuid,:'subject_ref'::uuid,'test',1,now()-interval '1 minute',
        :'fixture_epoch'::timestamptz,ARRAY['COLLECT','PUBLISH'],'synthetic-fixture');
INSERT INTO raw.message_versions
  (id,source_id,subject_ref,message_id,edit_revision,authorization_revision,authored_at,received_at,
   encrypted_content,content_hash,permission_ref,collection_epoch)
VALUES (:'fixture_id'::uuid,:'source_id'::uuid,:'subject_ref'::uuid,
        'restore-fixture-' || :'fixture_id',1,1,now(),now(),
        'fixture-only-synthetic-ciphertext','fixture-only-hash','synthetic-fixture',:'fixture_epoch'::timestamptz);
SQL

# This archive is deliberately captured before the synthetic evidence is erased.
pg_dump --username=postgres --format=custom --file="$snapshot" "$source_db"
createdb --username=postgres "$restore_db"
restore_created=1
pg_restore --exit-on-error --username=postgres --dbname="$restore_db" "$snapshot"
psql --quiet --tuples-only --no-align --username=postgres --dbname="$restore_db" \
    -v ON_ERROR_STOP=1 -v fixture_id="$fixture_id" <<'SQL'
SET safarhub.restore_fixture_id = :'fixture_id';
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM raw.message_versions
                 WHERE id=current_setting('safarhub.restore_fixture_id')::uuid
                   AND encrypted_content='fixture-only-synthetic-ciphertext'
                   AND revoked_at IS NULL) THEN
    RAISE EXCEPTION 'Pre-erasure fixture was not present in restored snapshot';
  END IF;
  IF NOT EXISTS (
      SELECT 1 FROM raw.message_versions m JOIN raw.source_authorizations g USING(source_id,subject_ref)
      WHERE m.id=current_setting('safarhub.restore_fixture_id')::uuid
        AND m.revoked_at IS NULL AND m.encrypted_content IS NOT NULL
        AND m.permission_ref=g.proof_ref AND m.collection_epoch=g.collection_epoch
        AND g.environment='test' AND g.revoked_at IS NULL AND g.effective_at<=now()
        AND (g.expires_at IS NULL OR g.expires_at>now()) AND 'PUBLISH'=ANY(g.purposes)
        AND (g.proof_ref='synthetic-fixture' OR false)
        AND NOT EXISTS (SELECT 1 FROM raw.message_versions newer
          WHERE newer.source_id=m.source_id AND newer.message_id=m.message_id
            AND newer.edit_revision>m.edit_revision)) THEN
    RAISE EXCEPTION 'Modeled publication predicate did not admit pre-erasure fixture';
  END IF;
END $$;
SQL

# Produce a separate, newer journal after the snapshot and apply it only to the restored clone.
psql --quiet --username=postgres --dbname="$source_db" -v ON_ERROR_STOP=1 \
    -v fixture_id="$fixture_id" <<'SQL'
UPDATE raw.message_versions SET encrypted_content=NULL,content_hash=NULL,revoked_at=now()
WHERE id=:'fixture_id'::uuid;
INSERT INTO raw.erasure_log(raw_version_id,erased_at)
SELECT id,revoked_at FROM raw.message_versions WHERE id=:'fixture_id'::uuid;
SQL
psql --quiet --tuples-only --no-align --username=postgres --dbname="$source_db" \
    -v ON_ERROR_STOP=1 -v fixture_id="$fixture_id" \
    -c "COPY (SELECT raw_version_id,erased_at FROM raw.erasure_log WHERE raw_version_id='${fixture_id}'::uuid) TO STDOUT WITH (FORMAT csv)" > "$ledger"
test -s "$ledger"
psql --quiet --username=postgres --dbname="$restore_db" -v ON_ERROR_STOP=1 \
    -c "\\copy raw.erasure_log(raw_version_id,erased_at) FROM '$ledger' WITH (FORMAT csv)"
psql --quiet --tuples-only --no-align --username=postgres --dbname="$restore_db" \
    -v ON_ERROR_STOP=1 -v fixture_id="$fixture_id" <<'SQL'
SET safarhub.restore_fixture_id = :'fixture_id';
UPDATE raw.message_versions m SET encrypted_content=NULL,content_hash=NULL,revoked_at=e.erased_at
FROM raw.erasure_log e WHERE e.raw_version_id=m.id
  AND m.id=current_setting('safarhub.restore_fixture_id')::uuid;
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM raw.erasure_log
                 WHERE raw_version_id=current_setting('safarhub.restore_fixture_id')::uuid) THEN
    RAISE EXCEPTION 'Separate erasure journal was not replayed';
  END IF;
  IF EXISTS (SELECT 1 FROM raw.message_versions
             WHERE id=current_setting('safarhub.restore_fixture_id')::uuid
               AND (encrypted_content IS NOT NULL OR revoked_at IS NULL)) THEN
    RAISE EXCEPTION 'Erasure replay left synthetic evidence readable';
  END IF;
  IF EXISTS (SELECT 1 FROM raw.message_versions m
             JOIN raw.source_authorizations g USING(source_id,subject_ref)
             WHERE m.id=current_setting('safarhub.restore_fixture_id')::uuid AND m.encrypted_content IS NOT NULL
               AND m.revoked_at IS NULL AND g.revoked_at IS NULL AND g.effective_at<=now()
               AND 'PUBLISH'=ANY(g.purposes)) THEN
    RAISE EXCEPTION 'Publication gate allowed evidence erased by the newer journal';
  END IF;
  IF EXISTS (
      SELECT 1 FROM raw.message_versions m JOIN raw.source_authorizations g USING(source_id,subject_ref)
      WHERE m.id=current_setting('safarhub.restore_fixture_id')::uuid
        AND m.revoked_at IS NULL AND m.encrypted_content IS NOT NULL
        AND m.permission_ref=g.proof_ref AND m.collection_epoch=g.collection_epoch
        AND g.environment='test' AND g.revoked_at IS NULL AND g.effective_at<=now()
        AND (g.expires_at IS NULL OR g.expires_at>now()) AND 'PUBLISH'=ANY(g.purposes)
        AND (g.proof_ref='synthetic-fixture' OR false)
        AND NOT EXISTS (SELECT 1 FROM raw.message_versions newer
          WHERE newer.source_id=m.source_id AND newer.message_id=m.message_id
            AND newer.edit_revision>m.edit_revision)) THEN
    RAISE EXCEPTION 'Modeled publication predicate still admits erased fixture';
  END IF;
END $$;
SELECT 'Pre-erasure snapshot restored; separate erasure journal replayed; modeled publication predicate denied fixture.';
SQL
