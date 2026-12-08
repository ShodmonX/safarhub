# Time Semantics & Resolver Contract

## Canonical model
`time_type ∈ EXACT | RANGE | PERIOD | UNKNOWN`, `origin ∈ EXPLICIT | INFERRED | ADMIN_CORRECTED`, `precision`, `timezone`, `service_date`, `raw_text`, `message_timestamp`, `original_forward_timestamp`, `candidate_instants[]`, `resolution_confidence`, `resolver_version`.

```json
{
  "time_type": "EXACT", "origin": "INFERRED", "raw_text": "6 da",
  "source_local_timestamp": "2026-11-18T14:00:00+05:00",
  "departure_local": "2026-11-18T18:00:00+05:00",
  "timezone": "Asia/Tashkent", "candidate_instants": [],
  "resolver_version": "time-v1", "confidence": "CONTEXTUAL"
}
```

## Interpretation order
1. Respect explicit date, 24h clock and daypart (`ertalab`, `kechki`, `tushdan keyin`).
2. Respect source-time **authorship** anchor; if old forward original time missing, cannot reliably resolve `ertaga`.
3. `ertalab` alone remains `PERIOD/MORNING`; no fabricated departure.
4. If short form `6 da` and trusted local message timestamp: time candidate set `[06:00,18:00]` on date anchor; select only if context and lead-time disambiguate.
5. Evidence conflicting or multiple future candidates -> `UNKNOWN`/`AMBIGUOUS` with candidates, not guessed timestamp.
6. `6//6:30` could be range or alternative; preserve raw delimiters and annotate uncertainty.
7. `today/tomorrow` may cross date boundary; only IANA timezone determines calendar day.

## Required examples
| Message posted | Text | Expected |
|---|---|---|
| 04:00, 18 Nov | `6 da ketamiz` | 18 Nov **06:00**, INFERRED |
| 14:00, 18 Nov | `6 da ketamiz` | 18 Nov **18:00**, INFERRED |
| 17:55, 18 Nov | `6 da ketamiz` | 18 Nov **18:00**, INFERRED; optional SHORT_NOTICE warning |
| 19:00, 18 Nov | `6 da ketamiz` | Next-day 06/18 ambiguity unless more text or approved heuristic |
| 21:00, 18 Nov | `ertaga ertalab` | 19 Nov, PERIOD=MORNING |
| 21:00, 18 Nov | `ertaga kechki 6 da` | 19 Nov **18:00**, EXPLICIT daypart + normalized |
| 21:00, 18 Nov | `ertaga 6 da` | 19 Nov **06/18** alternatives, default review policy |
| 21:00, 18 Nov | `ertaga soat 07:00` | 19 Nov **07:00**, EXPLICIT |

### Time range matching
- EXACT vs EXACT: normalize to UTC instant and apply scheduling buffer.
- EXACT vs RANGE: feasibility may have min/max bound; only `INFEASIBLE` when **all** plausible selections are impossible; otherwise `INDETERMINATE`.
- PERIOD vs EXACT: period is a categorical search facet, not certified interval; if needed optional search window tagged `display_only`.
- PERIOD vs PERIOD: no forced overlap/infeasible assumption.
- UNKNOWN: no hard chronological conclusion unless direct same-time contradiction exists elsewhere.

### Freshness
- EXACT/RANGE expiration thresholds policy-configured from latest departure bound; default zero grace is proposed, not accepted.
- PERIOD without exact end: use admin-configured period-end *for listing expiry only*; record `expiry_basis=POLICY_PERIOD_END`, not fabricated departure.
- If period-end config missing: hide as stale after configurable message-age TTL; preserve unresolved trip; never claim completed.

### Design API
`TimeResolutionResult{status, departure_window, period_category, candidates, evidence, warnings, policy_version}`. `TimeResolver` deterministic and independently unit-tested. LLM only extracts raw temporal phrases and contextual cues; it does not choose final instant.
