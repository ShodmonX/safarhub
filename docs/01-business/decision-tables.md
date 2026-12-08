# Decision Tables

## Publication eligibility
| Authorization | Identity | Scheduling | Missing policy mode | Freshness | Publication |
|---|---|---|---|---|---|
| NO | any | any | any | any | HIDDEN / no AI |
| YES | SUSPICIOUS | any | any | active | HIDDEN_IDENTITY_REVIEW |
| YES | acceptable | INFEASIBLE confirmed | any | active | HIDDEN_CONFLICT |
| YES | acceptable | INDETERMINATE from MISSING | PERMISSIVE | active | VISIBLE if no other blocks |
| YES | acceptable | INDETERMINATE from MISSING | STRICT | active | HIDDEN_POLICY_REQUIRED |
| YES | acceptable | INDETERMINATE from insufficient time | any | active | CONDITIONAL: risk/review policy |
| YES | acceptable | FEASIBLE | any | stale/expired | HIDDEN_STALE |
| YES | acceptable | FEASIBLE | any | active | VISIBLE |

## Dedup vs scheduling
| Candidate A/B | Identity verified? | Same trip evidence | Decision |
|---|---|---|---|
| identical transport event | any | same msg/version | idempotent no-op |
| repost of same offer | any | high | link observation; no schedule conflict |
| seat/time edit | known | high | update assertions |
| distinct confirmed offers | same | low | run scheduling |
| distinct confirmed offers | different | low | independent |
| ambiguous source/phone | unknown | medium | identity/trip review, hide suspicious |

## Route policy
| Policy state | Mode | Canonical trip | Scheduling | Admin action | Visibility |
|---|---|---|---|---|---|
| CONFIGURED | any | Yes | evaluate | none | normal |
| MISSING | PERMISSIVE | Yes | INDETERMINATE | async upsert config task | normal blockers only |
| MISSING | STRICT | Candidate retained / admission held | POLICY_REQUIRED | async upsert task | hidden |
| STALE/INVALID | PERMISSIVE | Yes | INDETERMINATE | review policy | normal blockers only |
| STALE/INVALID | STRICT | Candidate retained | POLICY_REQUIRED | review policy | hidden |

## Time matching
| A precision | B precision | Reliable positive overlap? | Assessment |
|---|---|---|---|
| EXACT | EXACT | all candidate schedules impossible | INFEASIBLE |
| EXACT | RANGE | all plausible B times impossible | INFEASIBLE |
| EXACT | RANGE | some possible and some impossible | INDETERMINATE |
| PERIOD | EXACT | daypart only | INDETERMINATE |
| UNKNOWN | any | no direct conflict | INDETERMINATE |

## Admin decisions
| Action | Preconditions | Outcomes |
|---|---|---|
| MERGE | same trip evidence, expected_versions | trip alias, observation relink, conflict re-eval |
| REPLACE | update supersedes prior | previous listing hidden, new plan active |
| SEPARATE_IDENTITIES | strong evidence different drivers | independent feasibility checks |
| CORRECT_TIME | source/admin evidence | new time revision, re-evaluate |
| CANCEL | verified authority | cancelled, hidden from active search |
| CONFIRM_CONFLICT | impossibility proven | conflict block remains |
| CHANGE_ROUTE_POLICY | authorized admin | version++ and active trip re-evaluation |
