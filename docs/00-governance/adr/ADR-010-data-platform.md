# ADR-010: PostgreSQL independent data ownership

**Status:** PROPOSED  
**Date:** 2026-11-18  
**Scope:** Taxi Aggregator v0.4

## Context
Loyiha avval reklama kuzatuvidan boshlanadi, keyin haydovchi tasdig‘i va bookingga kengayadi. Modul chegaralari va dalil provenance saqlanmasa kod keyinchalik qayta yozishga majbur qiladi.

## Decision
MVP single PostgreSQL cluster optionally shared, per-service schema and role + independent Alembic version. Future separate DB possible. Search read model maintains own projection.

## Consequences / Controls
No cross-schema write/grant by default; internal ID/event boundary. Backup/PITR and schema migration scopes documented.

## Example / Acceptance consequence
Service cannot run Alembic against another service schema.

## Alternatives / trade-offs
- Barcha qoida va data'ni bitta mega-servicega qo‘shish — rad: boundary yo‘qoladi.
- Har noaniqlikda avtomatik tahmin qilish — rad: false merge/conflict va noto‘g‘ri publication.
- Ushbu ADR statusi PROPOSED/GATE bo‘lsa, launch oldidan tegishli review zarur.
