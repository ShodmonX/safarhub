# Edge Case Catalog (location-agnostic)

Each case should become BDD and unit tests. Place A/B/C only abstract places.

| EC | Input | Expected invariant/outcome |
|---|---|---|
| 01 | Driver D 07:00 A→B and 08:00 A→B; duration prohibits return | If distinct confirmed trips, conflict hidden |
| 02 | 07:00 A→B, 08:30 B→A | Compute one-way+turnaround; not hardcoded roundtrip |
| 03 | Driver goes A→B then A→C | Compute reposition B→A; unknown -> indeterminate |
| 04 | Earlier ad PERIOD=morning, newer ad EXACT=07:00 | Possible same-trip update; match first |
| 05 | At 04:00 says '6 da' | Infer 06:00 local, provenance inferred |
| 06 | At 14:00 says '6 da' | Infer 18:00 local, provenance inferred |
| 07 | At 19:00 says '6 da' | Ambiguous next-day candidates, no silent exact |
| 08 | 'Ertaga ertalab' | Tomorrow PERIOD, not 07:00 |
| 09 | 'Ertaga soat 07:00' from old forward | Use authored time if trustworthy, else ambiguous |
| 10 | At 23:59 'ertaga' | Relative date anchored by source local timezone |
| 11 | 06:00/06:30 slashes | Determine range vs alternatives; don't assume blindly |
| 12 | Same contact advertises two vehicles | Dispatcher possibility, identity review |
| 13 | One Telegram author advertises many drivers | Sender != driver, no forced conflicts |
| 14 | Identical advert five groups | Five observations; safe single trip after matching |
| 15 | Same text tomorrow | Don't drop as old duplicate |
| 16 | Seat count 3→1 | Assertion update, no new trip unless other evidence |
| 17 | Time 07:00→08:00 | Update/replacement review before separate trip |
| 18 | Same route and time from different verified drivers | Separate legitimate trips |
| 19 | No duration configured for new route | Create trip, INDETERMINATE, admin task, MVP visible |
| 20 | Admin offline at route discovery | Queue admin task; processing continues |
| 21 | Route policy added later | Re-evaluate affected active trips and publication |
| 22 | Route policy tightened later | Existing visible offer may become hidden; audit |
| 23 | Two place aliases same spelling different districts | Ambiguous place, no geocoding guess |
| 24 | One trip with 3 destinations, unknown order | Preserve stops and sequence_known=false |
| 25 | Message lacks origin but source has enabled default | Apply source policy with inferred provenance |
| 26 | Message lacks origin and no source default | Unknown origin; review based on materiality |
| 27 | Future STRICT switched ON | Missing-policy candidates held, no raw loss |
| 28 | Source approval withdrawn | Stop ingest/AI, remove visibility, retention workflow |
| 29 | Forward origin metadata hidden | NULL; do not fabricate Telegram user ID |
| 30 | Source deletes or edits message | Preserve version in allowed retention; re-evaluate active trip |
| 31 | LLM invalid JSON/timeout | bounded retry, no malformed trip |
| 32 | LLM hallucinated place/phone | Schema/domain validation; reject ungrounded assertion |
| 33 | Pre-dedup crash after output before ack | At least once; idempotency avoids duplicate |
| 34 | Broker unavailable after DB commit | Outbox republish, eventual event delivery |
| 35 | Service upgrades event schema while consumers old | Additive v1; compatibility test before release |
| 36 | Two admin reviewers modify same conflict | CAS rejects stale decision, requires refresh |
| 37 | Listing departs time, no departure evidence | EXPIRED, execution remains unknown |
| 38 | Expired trip receives new repost | Not auto resurrect; requires explicit fresh identity |
| 39 | Bot user repeats same search rapidly | Rate-limit and pagination, no leakage |
| 40 | Production rollback after schema migration | Expand/contract DB compatibility; avoid unsafe downgrade |
| 41 | Test listener accidentally points at prod group | Config policy denies, environment boundary alert |
| 42 | Telegram data without AI permission reaches LLM enqueue | Consent guard deny; critical security metric |
| 43 | Shift from PERMISSIVE to STRICT mid-flight | Revisioned config, snapshot decisions, atomic policy change |
| 44 | Route duration configured A→B but not B→A | Different directional policy; B→A unknown |
| 45 | Policy absent but exact simultaneous trips same verified driver | Direct impossibility can be flagged independent of duration |
| 46 | Driver identity not verified but no collisions | Not automatically hidden just for being unverified |
| 47 | Driver verified but contact changed | Link versioned; old observations preserved |
| 48 | Time zone of source differs from user's current zone | Source local parsing, normalized UTC, user-local rendering |
| 49 | Phone in advert belongs to service desk | Contact ≠ owner, never direct RBAC proof |
| 50 | New AI parser version disagrees with old admin decision | Mark new evidence, no overwrite of manual decision |

## Categorization
Critical (P0): EC-19, 20, 28, 33, 34, 36, 37, 41, 42. High (P1): EC-01, 07, 12, 14, 15, 17, 21, 27, 40, 43, 50. Remaining P2 initially, promote by risk review.
