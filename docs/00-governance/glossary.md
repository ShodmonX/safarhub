# Domain Glossary

| Termin | Normativ ma'no |
|---|---|
| Source | Qonuniy ishlashga ruxsat etilgan Telegram chat/channel yoki boshqa adapter |
| RawMessage | Source message'ning immutable versiyali dalili, Telegram chat/message/edit ID, vaqt va metadata |
| Observation | RawMessage'dan chiqarilgan e'lon kuzatuvi, provenance bilan |
| Advertisement | Taksi xizmatiga oid ajratilgan mazmun; bir xabarda bir nechta offer bo'lishi mumkin |
| Assertion | Muayyan e'lon tomonidan bildirilgan fakt/da'vo (`1 seat`, `07:00`, `origin=X`) |
| TripCandidate | Trip bo'lishi mumkin bo'lgan assertionlar to'plami; hali merge/new qarori yo'q |
| Trip | Bir xizmat ko'rsatish rejasining mantiqiy identifikatori; bajarilgan safar dalili emas |
| TripStop | Reys xizmat ko'rsatadigan manzil; `pickup/dropoff/waypoint`, `sequence_known` alohida |
| DriverIdentity | Dalil bilan aniqlangan yoki taxmin qilingan shaxs; `contact` bilan bir xil emas |
| Contact | Telefon, username yoki aloqa kanali; dispetcherga tegishli bo'lishi mumkin |
| SourceAccount | Xabar yuborgan Telegram account; real driver bo'lishi shart emas |
| RouteTemplate | `location_id`lardan tuzilgan qayta ishlatiladigan yo'nalish tasviri |
| RoutePolicy | Baholash uchun optional davomiylik/buffer va effective version; nazorat uchun konfiguratsiya |
| Scheduling Assessment | `FEASIBLE / INFEASIBLE / INDETERMINATE` qiymatli policy evaluatsiyasi |
| Conflict | Bir yoki ko'p trip/identity/assertion orasida tekshirish zarur ziddiyat |
| Publication | Foydalanuvchi search botida ko'rsatish; trip yaratilishidan mustaqil |
| Visibility Block | Bir nechta parallel yashirish sabablari (`IDENTITY_REVIEW`, `CONFLICT`, `MODERATION`, `STALE`, `POLICY_REQUIRED`) |
| Listing Expiry | E'lonni ommaviy qidiruvdan chiqarish; actual ride outcome emas |
| Evidence | Source versiyasi, admin decision, driver confirmation yoki ularning bog'lanishlari |
| Admission | Raw signalni qabul qilish, e'lonni parse qilish, canonical trip'ga biriktirish va publication to'rt mustaqil jarayon |
| Policy Enforcement Mode | MVP `PERMISSIVE`, future optional `STRICT`; missing route policy behavior |
| Admin Task | Asinxron bajariladigan konfiguratsiya/review vazifasi; MVP ingestion'ni bloklamaydi |
| PII | Telefon, Telegram ID, foydalanuvchi identifikatori va boshqalar |
| DLQ | Dead Letter Queue, retry tugagan eventlarni inson/ops review uchun saqlash |
| Outbox/Inbox | Reliable event publish/idempotent consume uchun transaction patternlar |

## Namespace va kod standartlari
- DB: UUID/ULID, UTC timestamptz, `source_timezone` IANA, ISO-8601.
- Event: `<domain>.<past_tense_action>.v1`, routing key `domain.entity.action.v1`.
- Xabar display qilingan telefon har doim PII policy bo'yicha redacted/contact-link bo'lishi mumkin.
- Time precision: `EXACT`, `RANGE`, `PERIOD`, `UNKNOWN`; provenance `EXPLICIT`, `INFERRED`, `ADMIN_CORRECTED`.
- Status emas, reason set orqali visibility boshqariladi.
