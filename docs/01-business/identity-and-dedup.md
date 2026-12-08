# Identity Resolution, Pre-AI Dedup & Trip Matching

## Separate concerns (mandatory)
- `telegram-listener`: source connectivity/updates only, no dedup, no AI code.
- `pre-dedup`: cheap text/key/fingerprint checks **before** LLM. Never decides real driver identity or trip completion.
- `extractor`: authorized AI/alternative parsing; strict schema; provider switchable. Default AI-disabled if consent/legal gate failed.
- `identity-service`: driver/contact/source account relationships and human verification.
- `trip-core`: assertions, independent-trip decision, merge, update and conflict outcomes.

## Pre-AI stage
Input persisted `message_id`, `source_scope`, normalized text hash, forward metadata, original posting date and content version. Outputs: `EXACT_INGEST_DUPLICATE`, `KNOWN_CONTENT_FOR_CONTEXT`, `PARSE_REQUIRED`, `NON_TAXI_POSSIBLE`. Exact transport duplicate can safely skip redundant work; matching text repeated at a **new date**, in a **new source** or with a changed **sender** must still create source observation and may require fresh temporal interpretation. Cache schema/parser_version keyed; never blanket skip across dates.

## Candidate similarity ≠ identity
Comparison fields: direct original message reference; verified driver link; source contact/phone; origin/destination place IDs; departure date/type/window; advertised seats and vehicle; time delta; textual similarity; authority of edit/origin metadata. Phone alone is a weak shared contact signal, not certified driver ID.

## Decision classes
| Class | Result |
|---|---|
| SAME_SOURCE_VERSION | Pure idempotent no-op |
| SAME_TRIP_REPOST | Link observation, no search rank bump |
| SAME_TRIP_UPDATE | New assertion version, update canonical projection |
| REPLACEMENT | New advertised plan supersedes previous; old listing hidden |
| DISTINCT_TRIPS | Separate trips; run schedule feasibility if verified same driver |
| AMBIGUOUS | Candidate parked/review; don't prematurely merge |

## Evidence precedence (proposed)
1. Verified driver/admin explicit rebook/update/replacement with evidence.
2. Same Telegram message edit tied to original message ID and source.
3. Reliable forward origin identity plus same authored timestamp/source context.
4. Strong combination of confirmed driver, route and departure precision.
5. Same phone number, text similarity, same username — weaker signals.

High scoring model output is **not** a verified driver. Admin `MERGE`, `SPLIT`, `REPLACE`, `CORRECT`, `CANCEL` commands use version check and generate auditable events. Repeated ads should update `last_observed_at`, not boost ranking indefinitely.

## False merge vs false split
- False merge could discard real seat availability or hide independent trips; prefer review on ambiguous match.
- False split could create bogus schedule conflict; schedule engine must wait for `DISTINCT_TRIPS` decision when likely duplicate.
- Admin merge supports reversal by graph edges and redirect aliases, never destructive row deletion.
- New parser/LLM version recalculates candidates but must not silently override prior manual resolution.

## Identity suspicion rule
`UNVERIFIED` without collisions can be displayable per MVP; `SUSPICIOUS` where conflicting claims/shared contacts cause material uncertainty produces blocking visibility reason `IDENTITY_REVIEW`. All user-approved hiding decisions are therefore respected without suppressing all new unverified drivers.
