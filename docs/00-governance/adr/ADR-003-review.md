# ADR-003: Who resolves conflicts

**Status:** ACCEPTED  
**Date:** 2026-11-18  
**Scope:** Taxi Aggregator v0.4

## Context
Loyiha avval reklama kuzatuvidan boshlanadi, keyin haydovchi tasdig‘i va bookingga kengayadi. Modul chegaralari va dalil provenance saqlanmasa kod keyinchalik qayta yozishga majbur qiladi.

## Decision
MVP da conflict/identity review admin tomonidan; kelajakda tasdiqlangan haydovchi botda faqat o'z tripini tasdiqlashi, update yoki cancel qilishi mumkin.

## Consequences / Controls
Decision append-only audit: actor, evidence, action, reason, policy revision, optimistic concurrency. Bot verification must precede driver authority.

## Example / Acceptance consequence
Adminning eski decisioni yangi dalil chiqqanda avtomatik yuvilmaydi: reopen reason bilan qayta review.

## Alternatives / trade-offs
- Barcha qoida va data'ni bitta mega-servicega qo‘shish — rad: boundary yo‘qoladi.
- Har noaniqlikda avtomatik tahmin qilish — rad: false merge/conflict va noto‘g‘ri publication.
- Ushbu ADR statusi PROPOSED/GATE bo‘lsa, launch oldidan tegishli review zarur.
