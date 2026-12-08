# ADR-013: Separate booking and passenger bounded contexts

**Status:** PROPOSED  
**Date:** 2026-11-18  
**Scope:** Taxi Aggregator v0.4

## Context
Loyiha avval reklama kuzatuvidan boshlanadi, keyin haydovchi tasdig‘i va bookingga kengayadi. Modul chegaralari va dalil provenance saqlanmasa kod keyinchalik qayta yozishga majbur qiladi.

## Decision
Passenger request, availability reservation, matching and seat allocation will be independent, additive bounded contexts and events. MVP driver adverts do not imply verified seats or actual journeys.

## Consequences / Controls
Trip IDs stable; optimistic seat inventory/versioned claims, booking idempotency and state machine reserved for later.

## Example / Acceptance consequence
Avoid embedding passenger phone/booking in current raw ingest schema.

## Alternatives / trade-offs
- Barcha qoida va data'ni bitta mega-servicega qo‘shish — rad: boundary yo‘qoladi.
- Har noaniqlikda avtomatik tahmin qilish — rad: false merge/conflict va noto‘g‘ri publication.
- Ushbu ADR statusi PROPOSED/GATE bo‘lsa, launch oldidan tegishli review zarur.
