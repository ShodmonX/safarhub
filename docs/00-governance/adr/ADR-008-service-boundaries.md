# ADR-008: Bounded contexts, events, reliability

**Status:** PROPOSED  
**Date:** 2026-11-18  
**Scope:** Taxi Aggregator v0.4

## Context
Loyiha avval reklama kuzatuvidan boshlanadi, keyin haydovchi tasdig‘i va bookingga kengayadi. Modul chegaralari va dalil provenance saqlanmasa kod keyinchalik qayta yozishga majbur qiladi.

## Decision
Source adapters, raw-ingest, pre-dedup, extraction, normalization, identity, trip-core, policy, admin, search-bot, scheduler alohida deployable. Servislar default direct DB joins qilmaydi.

## Consequences / Controls
Domain ownership, event-versioning, persistent queues, publisher confirms, ack after commit, outbox/inbox, retries/DLQ. Cross-service updates are eventually consistent.

## Example / Acceptance consequence
Bot search projection eventdan yangilanadi; Rabbit down bo'lsa consumer loss'siz qayta ishlaydi.

## Alternatives / trade-offs
- Barcha qoida va data'ni bitta mega-servicega qo‘shish — rad: boundary yo‘qoladi.
- Har noaniqlikda avtomatik tahmin qilish — rad: false merge/conflict va noto‘g‘ri publication.
- Ushbu ADR statusi PROPOSED/GATE bo‘lsa, launch oldidan tegishli review zarur.
