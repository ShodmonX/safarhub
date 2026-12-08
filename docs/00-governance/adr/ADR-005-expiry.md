# ADR-005: Listing expiration does not imply ride completion

**Status:** ACCEPTED  
**Date:** 2026-11-18  
**Scope:** Taxi Aggregator v0.4

## Context
Loyiha avval reklama kuzatuvidan boshlanadi, keyin haydovchi tasdig‘i va bookingga kengayadi. Modul chegaralari va dalil provenance saqlanmasa kod keyinchalik qayta yozishga majbur qiladi.

## Decision
Ketish vaqti o'tgach e'lon automatic expired; completed emas. Faqat confirmed execution evidence bo'lsa departed/completed qayd qilinadi.

## Consequences / Controls
Listing lifecycle va execution state alohida. Unknown PERIOD uchun expiry resolution policy konfiguratsiyada, no arbitrary timestamp.

## Example / Acceptance consequence
Reys expired bo'lgandan keyin haydovchi haydab yetganini tasdiqlasa auditga actual execution status tushadi, listing qayta nashr qilinmaydi.

## Alternatives / trade-offs
- Barcha qoida va data'ni bitta mega-servicega qo‘shish — rad: boundary yo‘qoladi.
- Har noaniqlikda avtomatik tahmin qilish — rad: false merge/conflict va noto‘g‘ri publication.
- Ushbu ADR statusi PROPOSED/GATE bo‘lsa, launch oldidan tegishli review zarur.
