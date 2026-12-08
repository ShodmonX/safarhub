# Business Rules Catalog v0.4

**Status:** 6 ta asosiy policy ACCEPTED, quyidagi tafsilotlar implementation proposal. `location_name` va shahar-specific qiymatlar faqat fixture. Har qaror `reason_code`, `policy_version`, `evidence_refs` saqlaydi.

## 1. Source / ingestion
| ID | Business rule | Failure / branch |
|---|---|---|
| BR-001 | Source faqat active authorization register bo'lganda olinadi | Unauthorized: fail-closed, no AI delivery |
| BR-002 | Telegram listener faqat source adapter: metadata capture, cursor, publish | AI/dedup import forbidden |
| BR-003 | `source_id + message_id + edit_version` unique source version | Repeat delivery idempotent |
| BR-004 | Source event time va received_at alohida | Delayed delivery corrected chronology |
| BR-005 | Forward origin/forward date alohida va nullable | Sender ≠ origin author |
| BR-006 | Original raw text/hash/parse revision provenance | Post-edit previous version immutable |
| BR-007 | Deleted/revoked source events visibility & retention reviewga tushadi | No ghost resurrection |
| BR-008 | Telegram downtime recovery watermark/backfill limited and authorized | At-least-once, not assumed gapless |
| BR-009 | Single raw message multiple trip assertions mumkin | Split with positional evidence |
| BR-010 | LLM output strict JSON validation + schema and parser revision | Invalid -> review/DLQ |

## 2. Time & geography
| ID | Business rule | Failure / branch |
|---|---|---|
| BR-011 | `EXACT / RANGE / PERIOD / UNKNOWN` time model | No guessed exact from PERIOD |
| BR-012 | Raw `6 da` may be inferred using trusted message-local timestamp | 04:00→06:00, 14:00→18:00 |
| BR-013 | Inferred time tagged `INFERRED` and alternatives preserved | Ambiguous remains unresolved |
| BR-014 | 'Ertaga' references original authored timestamp if reliable | Source timestamp unknown -> ambiguous |
| BR-015 | Every source has IANA timezone; DB UTC | Correct day boundaries |
| BR-016 | Explicit daypart has precedence over shorthand heuristic | 'kechki 6' -> 18:00 |
| BR-017 | `PERIOD` search uses category, not an exact departure field | Never same as punctual clock |
| BR-018 | Location resolver uses aliases, source context, country and evidence | Ambiguous names -> candidate set |
| BR-019 | No location names or durations hardcoded in domain | Geo-independent |
| BR-020 | Multiple stops preserve roles and unknown order | No invented route topology |
| BR-021 | Implicit origin only via enabled source-region policy | Otherwise unknown |

## 3. Identity & matching
| ID | Business rule | Failure / branch |
|---|---|---|
| BR-022 | Telegram sender, forwarded author, contact, driver distinct | No phone=driver assumption |
| BR-023 | Identity collision/suspicion -> hide implicated trip pending review | HIDDEN_IDENTITY_REVIEW |
| BR-024 | Unverified but no suspicious collision is not necessarily blocked | Other policies still apply |
| BR-025 | Multiple accounts may advertise same driver's trip | Evidence-based link |
| BR-026 | Same phone could identify dispatcher with many drivers | No auto merge by phone alone |
| BR-027 | Normalize text for exact match but scope to source/day/evidence | Never global text hash drop |
| BR-028 | Identical message repeated -> observations preserved | Avoid repost rank manipulation |
| BR-029 | Update vs new trip resolved by matching with time+route+identity+evidence | Uncertain -> review |
| BR-030 | Seat count changed -> assertion version; not new trip automatically | Last authoritative evidence wins |
| BR-031 | Admin merge can be reversed with audit | No destructive collapse |
| BR-032 | One trip many observations; one multi-trip message many candidate refs | No false one-to-one |

## 4. Scheduling & policy
| ID | Business rule | Failure / branch |
|---|---|---|
| BR-033 | RoutePolicy is optional; duration and safety buffers configurable | Missing -> INDETERMINATE |
| BR-034 | MVP PERMISSIVE missing policy -> trip accepted & publish-eligible | Admin task async |
| BR-035 | Future STRICT missing policy -> candidate persisted, publication held | Never silently discard |
| BR-036 | Policy is effective-time versioned | Assessment stores revision |
| BR-037 | Same confirmed driver trips check chronological travel + turnaround + reposition | FEASIBLE/INFEASIBLE/INDETERMINATE |
| BR-038 | No arbitrary daily limit for named destination | Config-driven feasibility only |
| BR-039 | Exact impossible overlap can conflict even without route durations | Only with sufficient direct evidence |
| BR-040 | Unknown time/driver/path -> no false assertion of feasibility | INDETERMINATE |
| BR-041 | Truly infeasible independent trips -> blocking conflict and hide both | Review by admin |
| BR-042 | Policy/config changes emit re-evaluation event for active affected trips | Dedup task, bounded replay |
| BR-043 | Admin config task is deduplicated per missing route key+policy type | Idempotent upsert |

## 5. Lifecycle, visibility & admin
| ID | Business rule | Failure / branch |
|---|---|---|
| BR-044 | Trip lifecycle independent of public listing status | Expired ≠ Completed |
| BR-045 | Exact departure threshold elapsed -> listing EXPIRED | outcome stays UNKNOWN |
| BR-046 | Period-only expiry requires configured period end + uncertainty policy | If unavailable -> stale/review, no invented time |
| BR-047 | Conflicted, suspicious identity, unauthorized source, moderation -> hidden | All active blockers counted |
| BR-048 | Approved correction must cite evidence and actor | Audit append-only |
| BR-049 | New evidence after approval may reopen case, never erase history | Concurrency check |
| BR-050 | Admin offline does not block permissive route acceptance | Notification durable |
| BR-051 | A message can become stale independently of its trip | Source TTL vs trip TTL |
| BR-052 | No verified departed/completed without explicit evidence | Prevent fabricated journey |
| BR-053 | Cancelled/expired are not deleted; historical source retained within policy | Delete rights override |

## 6. Data reliability & privacy
| ID | Business rule | Failure / branch |
|---|---|---|
| BR-054 | No processing of unauthorized sources; no AI without documented rights | Fail closed before LLM |
| BR-055 | Raw content not put into logs or analytics by default | PII minimization |
| BR-056 | Event handlers idempotent, ack only after durable commit | At-least-once safe |
| BR-057 | Event payload never treated as a command/instruction for LLM or infrastructure | Prompt injection resistant |
| BR-058 | Each service owns its schema and migration history | No silent cross-schema write |
| BR-059 | Retry with bounded backoff; poison event enters DLQ | No hot requeue loop |
| BR-060 | Secrets never in git, images, logs | GitHub Secrets + mounted files |
| BR-061 | Environment and Telegram sessions isolate dev/test/prod | No production group polling in test |
| BR-062 | Prod deploy only approved release digest | Mandatory approval gate |
| BR-063 | User/data erasure/revocation workflow enforced across projections | Data subject review |
| BR-064 | Passenger booking cannot treat advertised seat count as guaranteed | Future independent confirmation |

## Precedence
1. Authorization/consent and security veto
2. Admin moderation/identity blocking veto
3. Confirmed scheduling conflict veto
4. Strict missing-policy blocking veto (when enabled)
5. Freshness/expiration veto
6. Otherwise public eligibility

**Policy missing in PERMISSIVE is NOT veto.** `INDETERMINATE` is not `FEASIBLE`; explicitly recorded.
