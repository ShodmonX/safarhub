# ADR-012: Telegram API/content rights and AI pipeline

**Status:** GATE  
**Date:** 2026-11-18  
**Scope:** Taxi Aggregator v0.4

## Context
Loyiha avval reklama kuzatuvidan boshlanadi, keyin haydovchi tasdig‘i va bookingga kengayadi. Modul chegaralari va dalil provenance saqlanmasa kod keyinchalik qayta yozishga majbur qiladi.

## Decision
Before production acquisition, source-level and (where required by Telegram terms) user-level specific consent/authorization is established. No unauthorized scraping/harvesting or LLM feed of Telegram data.

## Consequences / Controls
Consent register, revocation, purpose, deletion, PII minimization, AI disabled by default on unauthorized sources. Synthetic data supports validation of the MTProto pipeline.

## Example / Acceptance consequence
Legal/ToS review required even if technical listener works.

## Alternatives / trade-offs
- Barcha qoida va data'ni bitta mega-servicega qo‘shish — rad: boundary yo‘qoladi.
- Har noaniqlikda avtomatik tahmin qilish — rad: false merge/conflict va noto‘g‘ri publication.
- Ushbu ADR statusi PROPOSED/GATE bo‘lsa, launch oldidan tegishli review zarur.
