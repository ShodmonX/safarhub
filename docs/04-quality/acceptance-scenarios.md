# Acceptance Scenarios — Given / When / Then

All sample places A/B/C are abstract. `MVP` means policy mode PERMISSIVE and sources authorized unless stated otherwise.

## Scenario S-01 — Missing route config does not block
**Given** a valid authorized taxi message with a new normalized origin A and destination B; no policy for A→B  
**When** candidate passes identity and freshness checks  
**Then** one canonical trip is created, feasibility = INDETERMINATE with `ROUTE_POLICY_MISSING`; an idempotent admin task is created; listing may be VISIBLE; **admin response is not awaited**.

## S-02 — Admin offline
**Given** admin bot is offline and 100 authorized new-route ads arrive  
**When** routing lookup reports MISSING  
**Then** accepted ads keep ingesting; deduplicated tasks accumulate; no synchronous admin RPC dependency; backlog/lag metrics reflect the status.

## S-03 — Future strict feature flag
**Given** `route_policy.enforcement_mode=STRICT` is explicitly activated for new evaluations  
**When** a policy-less candidate arrives  
**Then** source and candidate are persisted, listing hidden `STRICT_ROUTE_POLICY_MISSING`, admin task created; no silent drop.

## S-04 — Policy configured later
**Given** two existing active trips share a newly configured directional route  
**When** admin publishes revision 3 duration/buffer  
**Then** scheduling re-evaluates affected trips using revision 3 and updates visibility; prior assessment retained in audit.

## S-05 — Same driver physically conflicting trips
**Given** driver identity verified same, independent 07:00 A→B and 08:00 A→B trips  
**And** configured duration+buffer+return makes second impossible  
**When** schedule engine evaluates  
**Then** conflict DETECTED, related trips are HIDDEN until resolution, with evidence and revision.

## S-06 — No false conflict from repost
**Given** same original trip ad reposted in five groups  
**When** dedup classifies same trip  
**Then** one trip and five observations; no scheduling conflict just because of duplicated ads.

## S-07 — Different drivers
**Given** distinct verified drivers advertise A→B at same exact time  
**When** scheduling evaluates  
**Then** no driver time conflict between them.

## S-08 — Shared dispatcher number
**Given** two ads share phone number but may represent different drivers  
**When** identity matching cannot verify who drives  
**Then** driver identities not auto-merged; suspicious associations are hidden until admin review.

## S-09 — Exact shorthand at 04:00
**Given** authorized authored message local time 04:00 says `6 da`  
**When** TimeResolver runs  
**Then** 06:00 is `INFERRED`, original phrase kept, version recorded.

## S-10 — Exact shorthand at 14:00
**Given** authorized authored message local time 14:00 says `6 da`  
**When** TimeResolver runs  
**Then** 18:00 is `INFERRED`, original phrase kept.

## S-11 — Morning period
**Given** a message says `ertaga ertalab`  
**When** TimeResolver runs  
**Then** service date is tomorrow, `PERIOD=MORNING`; exact departure is NULL.

## S-12 — Ambiguous time after evening
**Given** at 21:00 message says `ertaga 6 da` with no daypart  
**When** resolver lacks a safe disambiguation policy  
**Then** candidate alternatives retained, no silently invented departure.

## S-13 — Completed versus expired
**Given** a trip advertised 07:00 with no actual execution evidence  
**When** its listing expiry threshold passes  
**Then** listing EXPIRED and hidden; `execution_status=UNKNOWN`, not completed.

## S-14 — Authoritatively updated seat count
**Given** same trip observed with 3 seats, then 1 seat  
**When** later evidence is trusted and same-trip confirmed  
**Then** latest advertised seat assertion is displayed with timestamp and source; history retained.

## S-15 — Admin conflict resolution
**Given** two hidden trips under one conflict case  
**When** admin submits `MERGE_TRIPS` with expected versions and reason  
**Then** trip observation links merge logically, conflict resolved, visibility recomputed, decision immutable audit.

## S-16 — Concurrent admin decisions
**Given** reviewer A and B read conflict revision 4  
**When** A successfully saves decision as revision 5 then B attempts revision 4  
**Then** B gets stale-version error; no silent overwrite.

## S-17 — At-least-once delivery
**Given** same Rabbit event delivered 4 times due to lost ack  
**When** consumer uses inbox event id and database transaction  
**Then** one state transition/outbox event occurs; all duplicates safely ack.

## S-18 — Missing LLM permission
**Given** message from authorized source where AI use not permitted  
**When** pre-dedup chooses parse_required  
**Then** extractor AI dispatch denies; approved non-AI path if legal basis permits, else no extraction; security alert recorded.

## S-19 — Production push without approval
**Given** new main commit passed CI and candidate created  
**When** nobody authorizes prod release  
**Then** prod deployment/image digest remains unchanged.

## S-20 — Unauthorized prod approval attempt
**Given** a non-approver tries dispatching an untested arbitrary digest  
**When** release controller verifies identity and candidate manifest  
**Then** deploy rejected; prod credential inaccessible; audit event recorded.

## S-21 — Approved promotion
**Given** authorized operator approves valid candidate referencing test deployed digest D and source tree T  
**When** release controller preflight passes  
**Then** prod pulls exact digest D, runs compatible migration, smoke, and writes actor/time/digest audit.

## S-22 — Revoked source
**Given** source was authorized, then consent revoked  
**When** revocation event is applied  
**Then** no new listener/AI processing, visible data suppressed and deletion workflow starts with audit.

## S-23 — Multi-destination no order
**Given** taxi ad mentions A→B and C without stop order  
**When** normalizer creates stops  
**Then** each place has source evidence, `sequence_known=false`, no fictional route.

## S-24 — Different directional policies
**Given** policy A→B known but B→A missing  
**When** B→A trip arrives  
**Then** new policy task and INDETERMINATE; no reuse of A→B duration.

## S-25 — Broker crash around DB commit
**Given** trip state + outbox event committed but broker disconnect occurs  
**When** outbox dispatcher restarts  
**Then** eventually event published, consumers idempotent; no lost or doubly applied trip.

## S-26 — Old forward time anchor missing
**Given** a copied `ertaga` message with unknown original authored timestamp  
**When** normalization runs  
**Then** date remains ambiguous; forwarding reception time cannot silently rewrite originally intended trip date.

## S-27 — Search shows no guarantee
**Given** published trip has only advertised seat information and unverified driver  
**When** bot returns it  
**Then** UI wording labels it advertised/unverified, does not promise seats or completed ride.

## S-28 — Test/prod Telegram isolation
**Given** test listener accidentally references prod-only source ID  
**When** source policy validation executes  
**Then** event rejected, security alert, no prod collection from test.

## S-29 — Policy update vs manual decision
**Given** admin manually resolved time/identity under previous evidence  
**When** new parser or route policy event arrives  
**Then** assessment can be re-opened with new evidence, but human decision not silently erased.

## S-30 — Privacy in observability
**Given** incoming ad includes phone and Telegram ID  
**When** full pipeline logs/traces errors  
**Then** logs are redacted/tokenized, error retains correlation_id only, raw text not exposed.
