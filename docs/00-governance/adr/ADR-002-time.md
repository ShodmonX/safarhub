# ADR-002: Ambiguous and context-dependent departure time

**Status:** ACCEPTED  
**Date:** 2026-11-18  
**Scope:** Taxi Aggregator v0.4

## Context
Loyiha avval reklama kuzatuvidan boshlanadi, keyin haydovchi tasdig‘i va bookingga kengayadi. Modul chegaralari va dalil provenance saqlanmasa kod keyinchalik qayta yozishga majbur qiladi.

## Decision
Ertalab/kechqurun PERIOD sifatida saqlanadi, exact time yaratilmaydi. Matnda “6 da” kabi 12-hour shorthand yuborilgan bo'lsa, xabar yuborilgan vaqt bilan deterministik vaqt resolver ishlaydi. 04:00 dagi “6” -> 06:00; 14:00 dagi “6” -> 18:00. Inference explicit qiymatdan alohida.

## Consequences / Controls
Time expression va timezone, date anchor, candidate alternatives, resolver version persist qilinadi. Ochiq ambiguity false certaintyga aylantirilmaydi.

## Example / Acceptance consequence
21:00 “ertaga 6” uchun explicit morning signali bo'lmasa 06/18 alternativalari saqlanishi mumkin.

## Alternatives / trade-offs
- Barcha qoida va data'ni bitta mega-servicega qo‘shish — rad: boundary yo‘qoladi.
- Har noaniqlikda avtomatik tahmin qilish — rad: false merge/conflict va noto‘g‘ri publication.
- Ushbu ADR statusi PROPOSED/GATE bo‘lsa, launch oldidan tegishli review zarur.
