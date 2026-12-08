# PostgreSQL Data Model — Logical ERD and Ownership

## Architecture decision
Initially one PostgreSQL cluster/instance can host **one schema and one DB role per service**, per environment. Services never access another service's tables directly. Separation allows future move to independent DB instances without rewriting domain logic. Database-level FK cannot cross service schemas; application uses external IDs, read models and event contracts.

```mermaid
erDiagram
  RAW_MESSAGE_VERSION ||--o{ EXTRACTION_RESULT : source_evidence
  EXTRACTION_RESULT ||--o{ TRIP_CANDIDATE : proposes
  TRIP ||--o{ TRIP_OBSERVATION : observed_by
  TRIP ||--o{ TRIP_STOP : serves
  DRIVER_IDENTITY ||--o{ IDENTITY_LINK : connected_to
  TRIP ||--o{ TRIP_ASSERTION : has
  ROUTE_POLICY ||--o{ SCHEDULING_ASSESSMENT : evaluated_with
  TRIP ||--o{ VISIBILITY_REASON : blocked_by
  ADMIN_CASE ||--o{ ADMIN_DECISION : resolved_by
```
`ERD` is logical; FK lines between schemas are documentation-level associations, not DB foreign keys.

## Tables and minimum columns
| Owner schema | Table | Important fields and constraints |
|---|---|---|
| `raw` | `sources` | id, source_type, timezone, authorization_state/revision, region_policy_ref, UNIQUE(source_external_key) |
| `raw` | `message_versions` | id, source_id, external_chat_id, external_message_id, edit_revision, sent_at, forward_origin_at nullable, received_at, content_encrypted, content_sha256, deleted_at, UNIQUE(source_id,external_message_id,edit_revision) |
| `raw` | `source_authorizations` | source_id, purpose, legal_basis_ref, AI_allowed, expires_at, revocation_at, version |
| `pre_dedup` | `fingerprints` | source_message_version_id, content_hash, normalized_hash, parser_version, match_scope, decision |
| `extraction` | `results` | raw_version_id, extractor_version, provider, schema_version, normalized_json, validity, created_at |
| `resolver` | `places` | id, canonical_name, parent_id, country_code, status, lat/lon nullable |
| `resolver` | `place_aliases` | id, place_id, alias_normalized, script, locale, source_scope, UNIQUE scoped |
| `resolver` | `time_resolutions` | id, candidate_id, time_type, origin, local_date, exact_utc nullable, period nullable, candidates_json, timezone, resolver_version |
| `identity` | `contacts` | id, kind, ciphertext, normalized_hash HMAC, classification, created_at |
| `identity` | `driver_identities` | id, display_name nullable, verification_state, identity_version |
| `identity` | `identity_links` | id, driver_id, source_account_ref/contact_ref, evidence_id, confidence_class, status, valid_from/to |
| `trip` | `trip_candidates` | id, source_observation_ref, status, normalized_resolution_ref, created_at |
| `trip` | `trips` | id, lifecycle_status, listing_status, driver_ref nullable, route_ref nullable, version, created_at |
| `trip` | `trip_observations` | trip_id, source_message_version_id, offer_index, observed_at, UNIQUE(source_message_version_id,offer_index), unless explicit multi-link design |
| `trip` | `trip_assertions` | id, trip_id, field_key, raw_value, typed_json, provenance_ref, asserted_at, supersedes_id nullable |
| `trip` | `trip_stops` | id, trip_id, place_ref, role, ordered_position nullable, sequence_known bool, evidence_ref |
| `policy` | `route_policies` | id, origin_place_ref, dest_place_ref, duration_min/max NULLABLE, buffer_min NULLABLE, effective_from/to, revision |
| `policy` | `route_config_tasks` | id, route_key, missing_fields, task_state, created_at, UNIQUE(active_task_key) partial |
| `scheduling` | `assessments` | id, trip_a_ref, trip_b_ref nullable, feasibility, reason_codes, route_policy_revision nullable, identity_revision, input_hash |
| `scheduling` | `conflicts` | id, reason, state, impact_trip_refs, evidence_json, conflict_revision |
| `admin` | `cases` | id, category, status, assigned_to nullable, opened_at, evidence_refs |
| `admin` | `decisions` | id, case_id, actor_id, action, reason, evidence_refs, expected_versions, created_at |
| `publication` | `visible_trips` | trip_id PK, snapshot_version, public_json_safe, freshness_at, visible flag |
| `publication` | `visibility_reasons` | trip_id, reason_code, source_case_ref, is_active, UNIQUE(trip_id,reason_code,source_case_ref) |
| All owner schemas | `outbox_events` | event_id PK, aggregate_id, version, type, payload, published_at nullable, attempt_count |
| All consumer schemas | `inbox_events` | event_id PK, first_seen_at, producer, processed_version, status |

## Essential DB constraints and indexes
- Primary IDs UUID, `timestamptz` with UTC; source-local timezone as IANA string.
- `CHECK (duration_min IS NULL OR duration_min > 0)`; `duration_max >= duration_min` when both present. **Unknown duration != 0**.
- Partial unique current route policy direction+scope+version or explicit exclusion constraint for overlapping effective windows; avoid overlapping active effective policies.
- `raw.message_versions (source_id, external_message_id, edit_revision) UNIQUE`; text-hash is not a global unique trip key.
- `trip.trip_observations` source_version+offer_index UNIQUE; split with evidence positions and canonical redirection on admin merge.
- `trip.trips` `version` monotonic integer, compare-and-swap `UPDATE ... WHERE version = :expected`; check rowcount.
- `scheduling.assessments` composite dedup index over `(input_hash, policy_revision)`.
- `outbox_events(published_at, created_at)` partial index WHERE published_at IS NULL; inbox unique event_id.
- `publication.visible_trips` covering indexes for known `origin_id`, `destination_id`, `service_date`, visibility, freshness; avoid expensive joins on search bot.
- Partition raw messages only after actual growth; don't prematurely over-partition.
- PII `contacts` encrypted at rest with separately managed keys, normalized contact matching using keyed HMAC vs plain SHA-256 to resist enumeration.

## Per-service DB Role Matrix
```text
role ta_trip_owner: USAGE/CREATE in schema trip; full DDL in trip only
role ta_trip_app:   USAGE + DML in schema trip only; no superuser, no CREATE
role ta_publication_app: no direct SELECT on trip schema
role ta_migrator_trip: DDL in trip schema, deploy only; not app runtime
```
Use `ALTER DEFAULT PRIVILEGES` per owner and sequence grants. Do not give `pg_read_all_data`, `pg_write_all_data` or broad cross-schema privileges by default. Use TLS and separate credentials for test/prod. PostgreSQL superuser not used in app.

## Ownership-preserving future split
Move a schema to independent DB only after events and read model fully decoupled. No cross-schema DB FK, stored procedure calls or ORM references as hidden dependency. Reconcile via owner APIs/events.
