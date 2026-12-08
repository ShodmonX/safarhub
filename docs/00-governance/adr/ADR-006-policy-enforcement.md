# ADR-006: Missing route policy is nonblocking in MVP

**Status:** ACCEPTED  
**Date:** 2026-11-18  
**Scope:** Taxi Aggregator v0.4

## Context
Loyiha avval reklama kuzatuvidan boshlanadi, keyin haydovchi tasdig‘i va bookingga kengayadi. Modul chegaralari va dalil provenance saqlanmasa kod keyinchalik qayta yozishga majbur qiladi.

## Decision
PERMISSIVE: route policy bo'lmasa ham trip qabul qilinadi, boshqa blok sabab yo'q bo'lsa visible, route config admin task queuega yuboriladi. Future STRICT rejim explicit switch bilan policy yo'qligida publication hold.

## Consequences / Controls
Policy status = MISSING, assessment = INDETERMINATE; har route uchun deduplicated admin task. Strict mode'da raw/candidate saqlanadi, data loss yo'q.

## Example / Acceptance consequence
Admin offline bo'lsa ham MVP ingestion/search davom etadi.

## Alternatives / trade-offs
- Barcha qoida va data'ni bitta mega-servicega qo‘shish — rad: boundary yo‘qoladi.
- Har noaniqlikda avtomatik tahmin qilish — rad: false merge/conflict va noto‘g‘ri publication.
- Ushbu ADR statusi PROPOSED/GATE bo‘lsa, launch oldidan tegishli review zarur.
