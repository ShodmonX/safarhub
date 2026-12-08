# ADR-011: Approval gate in private GitHub repositories

**Status:** PROPOSED  
**Date:** 2026-11-18  
**Scope:** Taxi Aggregator v0.4

## Context
Loyiha avval reklama kuzatuvidan boshlanadi, keyin haydovchi tasdig‘i va bookingga kengayadi. Modul chegaralari va dalil provenance saqlanmasa kod keyinchalik qayta yozishga majbur qiladi.

## Decision
No automatic prod deploy solely by main push when GitHub environment required reviewers unavailable. Main push creates candidate; authorized release operator explicitly approves candidate digest in protected release-control repo/workflow.

## Consequences / Controls
Never put prod deploy credentials in service workflow. Immutable tested digest and source tree equality verification. Audit actor+digest+time; protect dispatch actor with restricted repo membership.

## Example / Acceptance consequence
Private repo GitHub Pro cannot rely on environment required-reviewer gating; branch PR approval alone is not per-deployment approval.

## Alternatives / trade-offs
- Barcha qoida va data'ni bitta mega-servicega qo‘shish — rad: boundary yo‘qoladi.
- Har noaniqlikda avtomatik tahmin qilish — rad: false merge/conflict va noto‘g‘ri publication.
- Ushbu ADR statusi PROPOSED/GATE bo‘lsa, launch oldidan tegishli review zarur.
