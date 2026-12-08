# ADR-004: Dynamic route feasibility with duration and buffer

**Status:** ACCEPTED  
**Date:** 2026-11-18  
**Scope:** Taxi Aggregator v0.4

## Context
Loyiha avval reklama kuzatuvidan boshlanadi, keyin haydovchi tasdig‘i va bookingga kengayadi. Modul chegaralari va dalil provenance saqlanmasa kod keyinchalik qayta yozishga majbur qiladi.

## Decision
Hech qanday shahar/qishloq nomi uchun maxsus rule yoki per-day cap yozilmaydi. Route duration, buffer, reposition requirements admin-configurable; xabar kelganda route policy yo'q bo'lishi mumkin.

## Consequences / Controls
Engine route + temporal feasibility; `INDETERMINATE` unknown duration. Policy edits effective date va revision bilan audit qilinadi.

## Example / Acceptance consequence
Oldingi shahar nomlari test fixture xolos; 120 minut ham default emas.

## Alternatives / trade-offs
- Barcha qoida va data'ni bitta mega-servicega qo‘shish — rad: boundary yo‘qoladi.
- Har noaniqlikda avtomatik tahmin qilish — rad: false merge/conflict va noto‘g‘ri publication.
- Ushbu ADR statusi PROPOSED/GATE bo‘lsa, launch oldidan tegishli review zarur.
