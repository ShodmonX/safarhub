# ADR-014: Operational traceability and reliability

**Status:** PROPOSED  
**Date:** 2026-11-18  
**Scope:** Taxi Aggregator v0.4

## Context
Loyiha avval reklama kuzatuvidan boshlanadi, keyin haydovchi tasdig‘i va bookingga kengayadi. Modul chegaralari va dalil provenance saqlanmasa kod keyinchalik qayta yozishga majbur qiladi.

## Decision
Distributed correlation_id/causation_id, consumer lag, queue age, parse rates, false merge review, expiration backlog, deployment success tracked. Human-triggered replay is audited.

## Consequences / Controls
Structured logs redact contact and raw text; test/dev use synthetic messages; alerts runbooks and SLO.

## Example / Acceptance consequence
Spike in DLQ or lag invokes incident runbook and possible LLM disable kill-switch.

## Alternatives / trade-offs
- Barcha qoida va data'ni bitta mega-servicega qo‘shish — rad: boundary yo‘qoladi.
- Har noaniqlikda avtomatik tahmin qilish — rad: false merge/conflict va noto‘g‘ri publication.
- Ushbu ADR statusi PROPOSED/GATE bo‘lsa, launch oldidan tegishli review zarur.
