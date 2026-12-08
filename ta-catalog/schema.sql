CREATE TABLE IF NOT EXISTS places (
    id uuid PRIMARY KEY, name text NOT NULL, name_key text NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS place_aliases (
    alias text NOT NULL, place_id uuid NOT NULL REFERENCES places(id), PRIMARY KEY (alias, place_id)
);
CREATE OR REPLACE FUNCTION catalog.repair_place_alias(alias_key text, selected_place uuid)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,catalog AS $$
BEGIN
    IF alias_key IS NULL OR length(alias_key) NOT BETWEEN 1 AND 80
       OR selected_place IS NULL OR NOT EXISTS (SELECT 1 FROM catalog.places WHERE id=selected_place) THEN
        RAISE EXCEPTION 'invalid alias repair' USING ERRCODE='22023';
    END IF;
    DELETE FROM catalog.place_aliases WHERE alias=alias_key;
    INSERT INTO catalog.place_aliases(alias,place_id) VALUES (alias_key,selected_place);
END
$$;
REVOKE ALL ON FUNCTION catalog.repair_place_alias(text,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION catalog.repair_place_alias(text,uuid) TO catalog_app;
CREATE TABLE IF NOT EXISTS route_policies (
    origin uuid NOT NULL REFERENCES places(id), destination uuid NOT NULL REFERENCES places(id),
    min_minutes integer NOT NULL CHECK (min_minutes > 0),
    max_minutes integer NOT NULL CHECK (max_minutes >= min_minutes),
    buffer_minutes integer NOT NULL CHECK (buffer_minutes >= 0),
    revision integer NOT NULL CHECK (revision > 0),
    PRIMARY KEY(origin, destination)
);
CREATE TABLE IF NOT EXISTS route_review_tasks (
    origin uuid NOT NULL REFERENCES places(id),
    destination uuid NOT NULL REFERENCES places(id),
    requested_at timestamptz NOT NULL DEFAULT now(),
    resolved_at timestamptz,
    PRIMARY KEY(origin, destination)
);
CREATE TABLE IF NOT EXISTS review_cases (
    evidence_id uuid NOT NULL, offer_index integer NOT NULL, reason text NOT NULL,
    source_id uuid, subject_ref uuid,
    state text NOT NULL DEFAULT 'OPEN' CHECK (state IN ('OPEN','REJECTED','RESOLVED','SUPERSEDED')),
    revision integer NOT NULL DEFAULT 1, PRIMARY KEY(evidence_id, offer_index)
);
ALTER TABLE review_cases ADD COLUMN IF NOT EXISTS source_id uuid;
ALTER TABLE review_cases ADD COLUMN IF NOT EXISTS subject_ref uuid;
ALTER TABLE review_cases ADD COLUMN IF NOT EXISTS message_id text;
ALTER TABLE review_cases ADD COLUMN IF NOT EXISTS edit_revision bigint;
ALTER TABLE review_cases ADD COLUMN IF NOT EXISTS parsed_candidate jsonb;
ALTER TABLE review_cases DROP CONSTRAINT IF EXISTS review_cases_state_check;
ALTER TABLE review_cases ADD CONSTRAINT review_cases_state_check
    CHECK (state IN ('OPEN','REJECTED','RESOLVED','SUPERSEDED'));
CREATE TABLE IF NOT EXISTS review_decisions (
    decision_id uuid PRIMARY KEY, evidence_id uuid NOT NULL, offer_index integer NOT NULL,
    revision integer NOT NULL, actor text NOT NULL, reason text NOT NULL,
    decided_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS subjects (
    subject_ref uuid PRIMARY KEY, state text NOT NULL CHECK (state IN ('UNVERIFIED','VERIFIED','SUSPICIOUS'))
);
CREATE TABLE IF NOT EXISTS observations (
    evidence_id uuid NOT NULL, offer_index integer NOT NULL, trip_id uuid NOT NULL, subject_ref uuid NOT NULL,
    origin uuid NOT NULL REFERENCES places(id), destination uuid NOT NULL REFERENCES places(id),
    time_kind text NOT NULL, confidence text NOT NULL, service_day date NOT NULL,
    departure_start timestamptz, departure_end timestamptz, period text,
    seats integer CHECK (seats BETWEEN 0 AND 12),
    authored_at timestamptz NOT NULL, expires_at timestamptz NOT NULL,
    PRIMARY KEY (evidence_id, offer_index)
);
CREATE INDEX IF NOT EXISTS search_routes ON observations(origin, destination, service_day, expires_at);
CREATE INDEX IF NOT EXISTS observations_by_subject ON observations(subject_ref, departure_start);
CREATE TABLE IF NOT EXISTS withdrawals (evidence_id uuid PRIMARY KEY);
CREATE TABLE IF NOT EXISTS inbox_events (event_id uuid PRIMARY KEY);
CREATE TABLE IF NOT EXISTS dead_letter_events (
    event_id uuid PRIMARY KEY, consumer text NOT NULL, envelope jsonb NOT NULL,
    failure_reason text NOT NULL, delivery_attempt integer NOT NULL CHECK (delivery_attempt > 0),
    recorded_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS replay_jobs (
    job_id uuid PRIMARY KEY, event_id uuid NOT NULL, consumer text NOT NULL,
    actor text NOT NULL, environment text NOT NULL, reason text NOT NULL,
    grant_snapshot jsonb NOT NULL DEFAULT '[]'::jsonb,
    status text NOT NULL CHECK (status IN ('PENDING','RUNNING','SUCCEEDED','NOOP','REJECTED','FAILED')),
    error_code text, created_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz,
    lease_token uuid, lease_until timestamptz,
    source_id text, idempotency_key text, request_digest text,
    UNIQUE(event_id,consumer,actor,created_at)
);
CREATE UNIQUE INDEX IF NOT EXISTS replay_one_active_job ON replay_jobs(event_id,consumer)
    WHERE status IN ('PENDING','RUNNING');
ALTER TABLE replay_jobs ADD COLUMN IF NOT EXISTS grant_snapshot jsonb NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE replay_jobs ADD COLUMN IF NOT EXISTS source_id text;
ALTER TABLE replay_jobs ADD COLUMN IF NOT EXISTS source_authorization_revision integer;
ALTER TABLE replay_jobs ADD COLUMN IF NOT EXISTS idempotency_key text;
ALTER TABLE replay_jobs ADD COLUMN IF NOT EXISTS request_digest text;
CREATE UNIQUE INDEX IF NOT EXISTS replay_actor_idempotency ON replay_jobs(actor,environment,idempotency_key)
    WHERE idempotency_key IS NOT NULL;
CREATE TABLE IF NOT EXISTS replay_job_idempotency (
    actor text NOT NULL, environment text NOT NULL, idempotency_key text NOT NULL,
    job_id uuid NOT NULL REFERENCES replay_jobs(job_id) ON DELETE CASCADE,
    request_digest text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(actor,environment,idempotency_key)
);
INSERT INTO replay_job_idempotency(actor,environment,idempotency_key,job_id,request_digest)
SELECT actor,environment,idempotency_key,job_id,request_digest FROM replay_jobs
WHERE idempotency_key IS NOT NULL AND request_digest IS NOT NULL
ON CONFLICT (actor,environment,idempotency_key) DO NOTHING;
CREATE OR REPLACE FUNCTION catalog.prune_replay_jobs(retention_days integer, batch_size integer)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,catalog AS $$
DECLARE removed integer;
BEGIN
    IF retention_days IS NULL OR retention_days < 30 OR retention_days > 3650
       OR batch_size IS NULL OR batch_size < 1 OR batch_size > 1000 THEN
        RAISE EXCEPTION 'invalid replay audit retention bounds' USING ERRCODE='22023';
    END IF;
    WITH doomed AS (
        SELECT job_id FROM catalog.replay_jobs
        WHERE status IN ('SUCCEEDED','NOOP','REJECTED','FAILED')
          AND created_at < now() - make_interval(days => retention_days)
        ORDER BY created_at,job_id LIMIT batch_size
    )
    DELETE FROM catalog.replay_jobs jobs USING doomed WHERE jobs.job_id=doomed.job_id;
    GET DIAGNOSTICS removed = ROW_COUNT;
    RETURN removed;
END
$$;
REVOKE ALL ON FUNCTION catalog.prune_replay_jobs(integer,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION catalog.prune_replay_jobs(integer,integer) TO catalog_app;
REVOKE UPDATE, DELETE ON TABLE catalog.replay_jobs FROM catalog_app;
GRANT UPDATE (status,error_code,finished_at,lease_token,lease_until) ON TABLE catalog.replay_jobs TO catalog_app;
REVOKE UPDATE, DELETE ON TABLE catalog.replay_job_idempotency FROM catalog_app;
GRANT SELECT, INSERT ON TABLE catalog.replay_job_idempotency TO catalog_app;
CREATE TABLE IF NOT EXISTS parse_attempts (
    attempt_id uuid PRIMARY KEY, event_id uuid NOT NULL, evidence_id uuid NOT NULL,
    method text NOT NULL CHECK (method IN ('RULES','AI','SKIPPED','FALLBACK')),
    parser_revision text NOT NULL, provider text, model text,
    result text NOT NULL CHECK (result IN ('STARTED','UNKNOWN','SUCCEEDED','SKIPPED','FAILED','PARTIAL')),
    error_code text, latency_ms integer, input_tokens integer, output_tokens integer,
    cost_micros bigint, audit_correlation uuid NOT NULL,
    started_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz,
    CHECK (input_tokens IS NULL OR input_tokens >= 0),
    CHECK (output_tokens IS NULL OR output_tokens >= 0),
    CHECK (cost_micros IS NULL OR cost_micros >= 0)
);
ALTER TABLE parse_attempts DROP CONSTRAINT IF EXISTS parse_attempts_result_check;
ALTER TABLE parse_attempts ADD CONSTRAINT parse_attempts_result_check
    CHECK (result IN ('STARTED','UNKNOWN','SUCCEEDED','SKIPPED','FAILED','PARTIAL'));
CREATE INDEX IF NOT EXISTS parse_attempts_evidence ON parse_attempts(evidence_id,started_at DESC);
CREATE TABLE IF NOT EXISTS review_idempotency (
    actor text NOT NULL, environment text NOT NULL, idempotency_key text NOT NULL,
    request_digest text NOT NULL, response jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(actor, environment, idempotency_key)
);
CREATE TABLE IF NOT EXISTS place_admin_idempotency (
    actor text NOT NULL, environment text NOT NULL, idempotency_key text NOT NULL,
    request_digest text NOT NULL, response jsonb NOT NULL, reason text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(actor,environment,idempotency_key)
);
CREATE TABLE IF NOT EXISTS route_policy_outbox (
    event_id uuid PRIMARY KEY, environment text NOT NULL, origin uuid NOT NULL, destination uuid NOT NULL,
    actor text NOT NULL DEFAULT 'cli', reason text NOT NULL DEFAULT 'policy_update',
    idempotency_key text NOT NULL DEFAULT '', request_digest text NOT NULL DEFAULT '',
    response jsonb,
    revision integer NOT NULL, status text NOT NULL DEFAULT 'PENDING'
        CHECK (status IN ('PENDING','RUNNING','COMPLETE','FAILED')),
    requested_at timestamptz NOT NULL DEFAULT now(), completed_at timestamptz
);
ALTER TABLE route_policy_outbox ADD COLUMN IF NOT EXISTS actor text NOT NULL DEFAULT 'cli';
ALTER TABLE route_policy_outbox ADD COLUMN IF NOT EXISTS reason text NOT NULL DEFAULT 'policy_update';
ALTER TABLE route_policy_outbox ADD COLUMN IF NOT EXISTS idempotency_key text NOT NULL DEFAULT '';
ALTER TABLE route_policy_outbox ADD COLUMN IF NOT EXISTS request_digest text NOT NULL DEFAULT '';
ALTER TABLE route_policy_outbox ADD COLUMN IF NOT EXISTS response jsonb;
ALTER TABLE route_policy_outbox ADD COLUMN IF NOT EXISTS assessment jsonb NOT NULL DEFAULT '{"processed":0,"feasible":0,"infeasible":0,"indeterminate":0}'::jsonb;
ALTER TABLE route_policy_outbox ADD COLUMN IF NOT EXISTS progress_trip uuid;
ALTER TABLE route_policy_outbox ADD COLUMN IF NOT EXISTS progress_authored_at timestamptz;
ALTER TABLE route_policy_outbox ADD COLUMN IF NOT EXISTS progress_evidence uuid;
ALTER TABLE route_policy_outbox ADD COLUMN IF NOT EXISTS lease_token uuid;
ALTER TABLE route_policy_outbox ADD COLUMN IF NOT EXISTS lease_until timestamptz;
CREATE UNIQUE INDEX IF NOT EXISTS route_policy_outbox_idempotency
    ON route_policy_outbox(environment,actor,idempotency_key) WHERE idempotency_key<>'';
