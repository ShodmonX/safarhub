# Decision Register — v0.4

**Accepted** — foydalanuvchi tomonidan aniq belgilangan. **Proposed** — arxitektura tavsiyasi, implementationdan oldin review. **Gate** — ruxsat/safety ta'minlanmaguncha production release mumkin emas.

| ADR | Status | Qaror |
|---|---|---|
| [ADR-001](adr/ADR-001-identity.md) | ACCEPTED | Driver identity shubhali bo'lsa review tugaguncha yashirish |
| [ADR-002](adr/ADR-002-time.md) | ACCEPTED | PERIOD vaqt o'ylab exact qilinmaydi; `6 da` contextual inference |
| [ADR-003](adr/ADR-003-review.md) | ACCEPTED | Avval admin, keyinchalik driver bot orqali conflict resolution |
| [ADR-004](adr/ADR-004-dynamic-route.md) | ACCEPTED | Route duration+buffer configurable, hardcoded geography/special daily cap yo'q |
| [ADR-005](adr/ADR-005-expiry.md) | ACCEPTED | Auto expire ≠ completed |
| [ADR-006](adr/ADR-006-policy-enforcement.md) | ACCEPTED | MVP permissive, unknown policy nonblocking; future strict optional |
| [ADR-007](adr/ADR-007-deployment.md) | ACCEPTED | per-service Docker/RabbitMQ, dev/test/prod, test automatic, prod explicit approval, Alembic |
| [ADR-008](adr/ADR-008-service-boundaries.md) | PROPOSED | Servislararo id-only events, per-service data ownership, outbox/inbox |
| [ADR-009](adr/ADR-009-trip-matching.md) | PROPOSED | False merge'dan saqlovchi staged dedup, evidence precedence |
| [ADR-010](adr/ADR-010-data-platform.md) | PROPOSED | Shared PG instance mumkin, per-service schema/role, migratsiya ownership |
| [ADR-011](adr/ADR-011-release-approval.md) | PROPOSED | Private GitHub repos uchun separate release-control manual gate |
| [ADR-012](adr/ADR-012-compliance.md) | GATE | Telegram source authorization + AI processing rights/consent |
| [ADR-013](adr/ADR-013-future-booking.md) | PROPOSED | Booking independent bounded context; current trip model mos qoladi |
| [ADR-014](adr/ADR-014-observability.md) | PROPOSED | E2E trace/correlation, SLO, replay/DLQ |

## Decision policy

GitHub Pro va platformaning ishga tushirish yo‘li bo‘yicha ishchi qarorlar [implementatsiya reyestrida](../06-report/OPEN-DECISIONS.md) qayd etilgan. ADR maqomlari tarixiy baseline’ni ko‘rsatadi.

- Accepted qarorga zid hardcoded exception kiritilmaydi.
- PROPOSED ADRni kodga aylantirishdan oldin `accepted_by`, `accepted_at`, `reason` qaror jurnalida qayd qilinadi.
- Product/legal launch gate bilan to'qnashuv bo'lsa eng qat'iy gate ustuvor.
- ADR o'zgartirilsa, superseded document tarixga o'tkaziladi; event/API compatibility majburiy.
