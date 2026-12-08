# ADR-009: Evidence-first deduplication

**Status:** PROPOSED  
**Date:** 2026-11-18  
**Scope:** Taxi Aggregator v0.4

## Context
Loyiha avval reklama kuzatuvidan boshlanadi, keyin haydovchi tasdig‘i va bookingga kengayadi. Modul chegaralari va dalil provenance saqlanmasa kod keyinchalik qayta yozishga majbur qiladi.

## Decision
Exact source duplicate, same trip update, repeat advert, and distinct trips ajratiladi. False merge false splitdan ko'ra xavfliroq; ambiguous cases reviewga chiqariladi.

## Consequences / Controls
Dedup decision snapshot evidence+reason; invariant: one raw message can describe multiple legitimate trips, one trip multiple observations.

## Example / Acceptance consequence
Same text on different days never globally dropped.

## Alternatives / trade-offs
- Barcha qoida va data'ni bitta mega-servicega qo‘shish — rad: boundary yo‘qoladi.
- Har noaniqlikda avtomatik tahmin qilish — rad: false merge/conflict va noto‘g‘ri publication.
- Ushbu ADR statusi PROPOSED/GATE bo‘lsa, launch oldidan tegishli review zarur.
