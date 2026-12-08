# Taxi Aggregator — Complete Architecture & Business Documentation

**Version:** v0.4 (architecture baseline / design-ready, not production-certified)  
**Date:** 2026-11-18  
**Language:** Uzbek, with technical terms in English  
**Status:** Explicitly approved decisions are **ACCEPTED**; newly proposed details are **PROPOSED** until implementation review.

## Implementatsiyani boshlash

[SafarHub implementatsiya rejasi](superpowers/plans/2026-11-18-safarhub.md) sintetik MVP, production pilot va booking uchun bajarish ketma-ketligini belgilaydi. [Implementatsiya qarorlari](06-report/OPEN-DECISIONS.md) GitHub Pro, direct opt-in source, mahalliy parser, launch evidence va domen defaultlarini qayd etadi.

Admin panelning ekranlari, ruxsatlari, API chegaralari va Docker’da tekshirish bosqichlari [admin panel rejasida](superpowers/plans/2026-11-21-safarhub-admin-panel.md) berilgan.

## Maqsad
Telegram orqali ruxsat etilgan kanallardan keladigan haydovchi e'lonlarini qabul qilish, ularni dalillar asosida normallashtirish, takrorlarni aniqlash, reys lifecycle'ini yuritish, qidiruv botida chiqarish va keyinchalik yo'lovchi so'rovlari/bronlashga kengaytirish. **Har qanday joy va yo'nalish nomi faqat misoldir; geografik qoidalar hardcode qilinmaydi.**

## Muhim ogohlantirish — product launch gate
Telegram API/content-licensing shartlari scraping/aggregation va Telegram data'ni AI maqsadida ishlatishga qattiq cheklov qo'yadi. Ruxsatsiz Telegram group harvesting + LLM processing bilan production launch qilish uchun bu hujjat ruxsat bermaydi. `source-authorization` va AI processing consent guard majburiy; ruxsatli/opt-in source yoki tegishli yozma ruxsatni olish zarur. [05-research/telegram-compliance.md](05-research/telegram-compliance.md) va [06-report/REPORT.md](06-report/REPORT.md).

## Tasdiqlangan qarorlarning qisqa konspekti
- Mustaqil, alohida Docker containerlardagi modullar; RabbitMQ orqali muloqot; listener AI va dedup'dan ajratilgan.
- 3 muhit: local `dev`, server `test`, server `prod` — izolatsiyalangan data, credentials va broker.
- Har bir service alohida repo, `test` va `main` branch; `test` push -> avtomatik test deployment; `main` push -> prod release candidate; prod faqat **explicit human approval** bilan.
- Python FastAPI, PostgreSQL, Alembic, RabbitMQ, Docker Compose/GHCR/GitHub Actions bazaviy tanlov sifatida tavsiya etilgan.
- Identity shubhali yoki haqiqiy conflict bo'lsa, trip tekshirilmaguncha yashirin.
- Vaqt noaniq `ertalab` kabi bo'lsa PERIOD, aniq vaqt to'qib chiqarilmaydi; `6 da` xabar kontekstiga ko'ra `INFERRED`, xom ifoda va alternativalar saqlanadi.
- `RoutePolicy` bo'lmasa MVP'da qabul qilish va (boshqa bloklovchi sabab bo'lmasa) nashr qilish davom etadi; admin uchun non-blocking task. Future strict mode — faqat yoqilgandan keyin.
- Hech qanday biror shahar uchun kunlik limit yoki biror aniq yo'nalish uchun o'zgarmas vaqt hardcode qilinmaydi.
- Departure threshold o'tganda listing EXPIRED; completed deb hisoblanmaydi.

## Hujjatlar xaritasi
| Papka | Mazmun |
|---|---|
| `00-governance/` | Glossary, qarorlar indeksi va ADRlar |
| `01-business/` | Business rules, invariants, edge case, state machines, time, identity, routes |
| `02-architecture/` | C4, servislar, RabbitMQ, event schema, database va data ownership, privacy |
| `03-delivery/` | Repo/branch, CI/CD, prod approval, secrets, Alembic, deployment runbook |
| `04-quality/` | Test strategiyasi, executable acceptance scenarios, quality gates |
| `05-research/` | O'xshash loyihalar, official docs, Telegram compliance |
| `06-report/` | Baholash reporti, risklar, roadmap, ochiq masalalar va traceability |

## Hujjatlardan foydalanish tartibi
1. [06-report/REPORT.md](06-report/REPORT.md) va [05-research/telegram-compliance.md](05-research/telegram-compliance.md) ni o'qing.
2. [00-governance/decision-register.md](00-governance/decision-register.md) orqali ACCEPTED/PROPOSED chegarasini tekshiring.
3. Domain: [01-business/business-rules.md](01-business/business-rules.md) -> [01-business/invariants.md](01-business/invariants.md) -> [01-business/state-machines.md](01-business/state-machines.md).
4. System: [02-architecture/service-catalog.md](02-architecture/service-catalog.md), [02-architecture/messaging.md](02-architecture/messaging.md), [02-architecture/data-model.md](02-architecture/data-model.md).
5. Release: [03-delivery/ci-cd.md](03-delivery/ci-cd.md) va [03-delivery/production-approval.md](03-delivery/production-approval.md).
6. Implementationni [04-quality/acceptance-scenarios.md](04-quality/acceptance-scenarios.md) bo'yicha test-first qiling.

## Interpretatsiya
Bu ZIP — *architecture documentation*, ishlaydigan tayyor production dastur emas. YAML/JSON/Python parchalar **reference example**; real repo’da lint, infra audit, load tests va security review bilan tekshiriladi. Geografiya, vaqt va policy qiymatlari umumiy data sifatida saqlanadi. **Unknown ≠ zero; inferred ≠ explicit; advertised ≠ executed; accepted ≠ published.**
