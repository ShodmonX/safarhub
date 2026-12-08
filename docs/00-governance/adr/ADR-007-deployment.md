# ADR-007: Independent containers, RabbitMQ, branch deploys, approval

**Status:** ACCEPTED  
**Date:** 2026-11-18  
**Scope:** Taxi Aggregator v0.4

## Context
Loyiha avval reklama kuzatuvidan boshlanadi, keyin haydovchi tasdig‘i va bookingga kengayadi. Modul chegaralari va dalil provenance saqlanmasa kod keyinchalik qayta yozishga majbur qiladi.

## Decision
Har modul alohida Docker container va service repo; listener AI/PreDedup kodi bilan bog'lanmaydi; RabbitMQ event contracts; local dev, test server, prod server; per-service test/main branch, every test push CI/CD, main push release pipeline; prod deploy explicit human action/approval bilan. DB migrations Alembic.

## Consequences / Controls
CI workflow release artifact immutable digest. Deploy approval credentials protected. Environment secrets GitHub Secrets da; host-mounted secrets guard. Test/prod RabbitMQ & PG isolation.

## Example / Acceptance consequence
GitHub private repo required-reviewer restriction mavjud; documented alternative release controller compulsory.

## Alternatives / trade-offs
- Barcha qoida va data'ni bitta mega-servicega qo‘shish — rad: boundary yo‘qoladi.
- Har noaniqlikda avtomatik tahmin qilish — rad: false merge/conflict va noto‘g‘ri publication.
- Ushbu ADR statusi PROPOSED/GATE bo‘lsa, launch oldidan tegishli review zarur.
