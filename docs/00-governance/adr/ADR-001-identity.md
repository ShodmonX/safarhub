# ADR-001: Driver identity is uncertain

**Status:** ACCEPTED  
**Date:** 2026-11-18  
**Scope:** Taxi Aggregator v0.4

## Context
Loyiha avval reklama kuzatuvidan boshlanadi, keyin haydovchi tasdig‘i va bookingga kengayadi. Modul chegaralari va dalil provenance saqlanmasa kod keyinchalik qayta yozishga majbur qiladi.

## Decision
Telegram sender, forwarded author, advertised contact va haqiqiy haydovchi bir xil shaxs deb qabul qilinmaydi. Bir-biriga mos kelmaydigan identity dalillari bo'lsa, shubhali triplar admin tasdig'igacha yashiriladi.

## Consequences / Controls
Entity link dalil, confidence va validity bilan saqlanadi. Raqam yoki username yagona driver key emas. Shubha bo'lmagan, ammo unverified haydovchiga doir alohida policy kerak.

## Example / Acceptance consequence
Bitta telefon bilan dispetcher turli transportlarni e'lon qilsa avtomatik merge qilinmaydi.

## Alternatives / trade-offs
- Barcha qoida va data'ni bitta mega-servicega qo‘shish — rad: boundary yo‘qoladi.
- Har noaniqlikda avtomatik tahmin qilish — rad: false merge/conflict va noto‘g‘ri publication.
- Ushbu ADR statusi PROPOSED/GATE bo‘lsa, launch oldidan tegishli review zarur.
