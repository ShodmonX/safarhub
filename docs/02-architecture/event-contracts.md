# Event Catalog & Contract Ownership

## General contract
Every event must have the envelope specified in [messaging.md](messaging.md), JSON Schema revision, producer owner, compatibility tests, PII classification, retry behavior, consumer idempotency key and retention requirement.

| Event | Producer | Minimum payload | Consumer | PII exposure |
|---|---|---|---|---|
| `source.message_observed.v1` | listener | source_id, chat_id, message_id, source timestamps, edit_revision, encrypted content pointer or bounded payload | raw-ingest | restricted |
| `raw.message_persisted.v1` | raw-ingest | raw_version_id, authorization_revision, content_hash | pre-dedup | none in event |
| `raw.message_revoked.v1` | raw-ingest | raw_version_id, reason | all projections | none |
| `pre_dedup.parse_required.v1` | pre-dedup | raw_version_id, parser schema version, consent ref | extractor | none |
| `pre_dedup.reuse_suggested.v1` | pre-dedup | raw_version_id, prior_extraction_ref | trip-core | none |
| `extraction.completed.v1` | extractor | extraction_id, raw_version_id, parser_revision | resolver | none |
| `candidate.normalized.v1` | resolver | candidate_id, resolution_revision | identity, trip-core | none |
| `identity.assessed.v1` | identity | candidate_id, identity_relation_id, confidence_class, revision | trip, scheduling | pseudonymous |
| `identity.review_required.v1` | identity | case_ref, candidate_ids, reasons | admin, publication | pseudonymous |
| `trip.created.v1` | trip-core | trip_id, version | scheduling, publication | none |
| `trip.updated.v1` | trip-core | trip_id, version, changed_fields | scheduling, publication | none |
| `trip.expired.v1` | trip-core | trip_id, listing_revision | publication | none |
| `policy.route_config_requested.v1` | route-policy | route_key, task_key, missing_fields | admin | none |
| `policy.route_updated.v1` | route-policy | route_key, policy_revision | scheduling | none |
| `scheduling.assessed.v1` | scheduling | trip_refs, assessment_id, result, policy_refs | publication | none |
| `scheduling.conflict_detected.v1` | scheduling | case_id, related_trip_ids, reason | admin, publication | none |
| `admin.conflict_resolved.v1` | admin | case_id, decision_id, expected_versions | trip, scheduling | audit-restricted |
| `listing.published.v1` | publication | trip_id, public_projection_version | search-bot | none |
| `listing.hidden.v1` | publication | trip_id, blockers, projection_version | search-bot | none |

## JSON Schema sketch: extraction result
```json
{
  "schema_version": 1,
  "raw_version_id": "uuid",
  "offers": [
    {
      "source_span": {"start": 0, "end": 45},
      "origin": {"raw": "Place A", "candidates": []},
      "destinations": [{"raw": "Place B", "candidates": []}],
      "departure": {"raw": "ertalab", "type": "PERIOD", "period": "MORNING"},
      "seats_advertised": null,
      "contacts": [],
      "vehicle": null,
      "parcel_accepted": null,
      "ambiguities": ["DEPARTURE_EXACT_TIME_UNKNOWN"]
    }
  ]
}
```
`source_span` is an example annotation; offsets may be codepoint/index implementation-specific and require explicit normalization specification to avoid Unicode mismatch. Never include LLM free-form inference as verified fact; preserve raw phrase and evidence.

## Contract release checklist
- Schema source-owned and tested in shared contract test registry; no shared DB ORM.
- Additive fields optional + defaults; unknown fields ignored conservatively; required field changes force v2.
- `event_id` unique, `aggregate.version` included and idempotency tested.
- Each consumer can handle old/new mixed versions while services deploy independently.
- Security: event payload not contain original phone number when ID/reference suffices; source consent gate before raw/AI.
