# SafarHub admin panelini ishlab chiqish rejasi

> **Ijro tartibi.** Bosqichlarni `superpowers:subagent-driven-development` yoki `superpowers:executing-plans` yordamida, har bir vazifani o‘z qabul sinovi bilan bajaring. Belgilash uchun `- [ ]` ishlatiladi.

**Sana** 2026-11-21  
**Maqsad** Operator brauzerda Telegram userbotdan kelgan xabarning kataloggacha bo‘lgan yo‘lini kuzata oladi, ko‘rikka tushgan e’lonni hal qiladi, manba roziligini boshqaradi hamda booking va reliz holatini tekshiradi. Har bir amal ruxsat va audit bilan bog‘lanadi.  
**Arxitektura** `ta-admin` brauzer UI, admin identifikatsiyasi va operator amallariga kirish qatlamini ta’minlaydi. Katalog, raw-ingest, booking va reliz amallari o‘z owner servislarida bajariladi.  
**Texnologiyalar** FastAPI, Jinja2, PostgreSQL, Alembic, RabbitMQ va Docker Compose.  
**Talablar manbasi** [Servis katalogi](../../02-architecture/service-catalog.md) · [Implementatsiya qarorlari](../../06-report/OPEN-DECISIONS.md) · [Review ADR](../../00-governance/adr/ADR-003-review.md)  
**Birinchi ishlaydigan versiya** Login, bosh sahifa, ko‘rik navbati, katalog, joy va yo‘nalishlar, manbalar va rozilik. AI ishlovi, operatsiyalar, booking va relizlar keyingi bosqichlarda ulanadi.

## Umumiy cheklovlar

- Build, migratsiya, test va runtime Docker’da. Hostga dependency o‘rnatilmaydi.
- `dev`, `test` va `prod` bir-biridan izolyatsiyalangan. Joriy muhit deploy konfiguratsiyasidan olinadi.
- Telegramdan yangi xabarlar va tahrirlarni mavjud MTProto userbot qabul qiladi. Tashqi AI ishlovi uchun joriy AI roziligi talab qilinadi.
- Domen qoidalari owner servisda qo‘llanadi. Production reliz tasdig‘i amaldagi GitHub Pro va host agent oqimi orqali o‘tadi.

## Sinovda alohida tekshiriladigan holatlar

| Holat | Kutiladigan natija | Bosqich va test |
|---|---|---|
| Operator API sahifasini ochib turganda uning source granti bekor qilindi. | Keyingi detail yoki eksport so‘rovi rad qilinadi. | 1 · `test_revoked_grant_denies_next_request` |
| Operator eski tahrirni ko‘rayotganda Telegramdan yangi versiya keldi. | Eski case versiyasidagi qaror `412` bilan rad etiladi, yangi holat ko‘rsatiladi. | 2 · `test_review_rejects_superseded_evidence` |
| Dry-run va import orasida manba proof’i yoki grant versiyasi o‘zgardi. | Apply yozmaydi va yangi preview talab etiladi. | 3 · `test_import_rejects_stale_preview` |
| AI so‘rovi tugashidan avval worker uzildi. | Natijasi tasdiqlanmagan urinish `UNKNOWN`. Replay joriy rozilikni tekshiradi. | 4 · `test_interrupted_attempt_is_unknown` |
| Receipt panelga keldi, lekin undagi digest candidate’dan farq qiladi. | Status tasdiqlangan deb ko‘rsatilmaydi. | 5 · `test_release_digest_mismatch_is_unverified` |

## 1. Mavjud kod va panelga qo‘shiladigan qismlar

| Qism | Hozirgi imkoniyat | Panel uchun ish |
|---|---|---|
| Telegram va raw-ingest | MTProto userbot konfiguratsiyadagi guruhlardan yangi xabar va tahrirlarni oladi. Rozilik CLI orqali import qilinadi va bekor qilinadi. | Manba holati, a’zolar roziligi, dalilga bog‘langan ishlov holati, importni oldindan tekshirish va bekor qilish jarayoni. |
| Katalog | `catalog-admin` joy, alias, policy, subject va ko‘rik amallarini bajaradi. Katalog API reys qidiruvini beradi. | CLI bilan umumiy owner amallari, operator uchun ro‘yxat/detail API, dalil va versiya bo‘yicha ko‘rik. |
| AI | Qoidali parser birinchi ishlaydi. Ruxsat va konfiguratsiya mos bo‘lsa noaniq qismni OpenRouter orqali to‘ldiradi. | Har ishlov urinishining metama’lumotlari, sabab va natija, model xatolari hamda provider bergan foydalanish ko‘rsatkichlari. |
| Booking | `BookingStore` driver challenge, so‘rov, joy ajratish, ikki tomon tasdig‘i, bekor qilish, dispute va notification outboxni yuritadi. Docker demo sintetik. | Ichki booking API va operator ekranlari. Real notification holati delivery adapter ulangach ko‘rinadi. |
| Relizlar | Host agent va ledger test tasdiqlari, kandidat, deploy va rollbackni yuritadi. Sample hosted adapter raw-ingest uchun yozilgan. | Hostdagi tasdiqlangan holatning faqat o‘qiladigan nusxasi va mavjud GitHub approval oqimiga havola. `ta-admin` uchun test va prod deploy adapteri. |

[Userbot](../../../ta-telegram-listener/src/safarhub_telegram_listener/mtproto.py) · [Raw API](../../../ta-raw-ingest/src/safarhub_raw_ingest/api.py) · [Rozilik CLI](../../../ta-raw-ingest/src/safarhub_raw_ingest/source_permissions.py) · [Katalog CLI](../../../ta-catalog/src/safarhub_catalog/admin.py) · [Parser runtime](../../../ta-catalog/src/safarhub_catalog/runtime.py) · [Booking](../../../ta-booking/README.md) · [Reliz nazorati](../../../ta-release-control/README.md)

## 2. Arxitektura va ishga tushirish

- `ta-admin` Docker servisi brauzerga sahifalar va `/api/admin/v1` endpointlarini bir origin orqali beradi. FastAPI, Jinja2, CSS va kichik JavaScript modullari filtr, jadval, formalar va holat yangilanishlari uchun yetarli. UI o‘zbek tilida ishlaydi. Reys sanasi `Asia/Tashkent` bo‘yicha, audit va texnik vaqtlar UTC’da saqlanadi. [FastAPI templating hujjatlari](https://fastapi.tiangolo.com/advanced/templates/)
- `admin` sxemasi operatorlar, rol va scope grantlari, server sessiyalari hamda `ta-admin`ga tegishli audit yozuvlarini saqlaydi. `admin_app` va `admin_migrator` ajratiladi. `raw`, `catalog` va `booking` sxemalarini o‘z servislari boshqaradi. Panel ularga Docker ichki tarmog‘idagi versiyalangan API’lar orqali murojaat qiladi. CLI va owner API bir xil domen funksiyalaridan foydalanadi. [Servis chegaralari](../../02-architecture/service-catalog.md)
- Brauzerdan kelgan identifikatorlar bo‘yicha operatorning kimligi va vakolati serverda aniqlanadi. Owner API panelning ichki identifikatsiyasini, foydalanuvchi uchun berilgan qisqa muddatli operator kontekstini, muhitni va resurs scope’ini tekshiradi. Ichki tokenlar mavjud Telegram ingest va katalog qidiruv tokenlaridan alohida bo‘ladi. [OWASP Authorization Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html)
- `dev` paneli `http://127.0.0.1:8088` manzilida ishlaydi. `make admin-up` bazalar va migratsiyalarni tayyorlab panelni ko‘taradi. Dev operator credentiali Docker secret orqali beriladi. `test` va `prod`da TLS va tashkilotning OIDC provayderi orqali MFA talab qilinadi. Identifikator issuer va subject juftligi bilan bog‘lanadi. Sessiya serverda saqlanadi, login paytida yangilanadi va logout, operator bloklanishi yoki grant bekor qilinishida kuchini yo‘qotadi. Cookie `HttpOnly`, `SameSite=Lax`, TLS ostida `Secure`. Holatni o‘zgartiradigan so‘rovlarda sessiyaga bog‘langan CSRF tokeni tekshiriladi. [OWASP CSRF Prevention Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html)
- Telegram session fayli userbot Docker volume’ida, API keylar tegishli Docker secretlarda saqlanadi. Panel source, listener va AI konfiguratsiyasini holat sifatida ko‘rsatadi. Guruhlarni tinglash uchun MTProto userbot ishlaydi. Oddiy rejim mos yangi xabarlarni oladi, `TELEGRAM_MENTION_ONLY=1` ga o‘tish deploy konfiguratsiyasi orqali amalga oshiriladi. Test va production alohida ma’lumotlar bazasi, RabbitMQ vhost, Telegram session va credentiallardan foydalanadi. [Amaldagi konfiguratsiya qarorlari](../../06-report/OPEN-DECISIONS.md)

## 3. Ekranlar va operator amallari

| Yo‘l | Ekran | Operator bajaradigan ish |
|---|---|---|
| `/` | Bosh sahifa | Oxirgi Telegram update vaqti, ingest va katalog holati, navbatdagi ko‘riklar, faol e’lonlar, parser xatolari va outbox kechikishini ko‘radi. Har hisobning davri va yangilangan vaqti ko‘rsatiladi. Servis uzilganda ko‘rsatkich `Mavjud emas` deb chiqadi. |
| `/reviews` | Ko‘rik navbati | Holat, sabab, manba va sana bo‘yicha filtrlaydi. Case ichida joriy dalil versiyasi, parserdan chiqqan maydonlar, oldingi qarorlar va raqobatdosh reyslarni solishtiradi. Dalilga tayangan tuzatish yoki rad etishni sabab bilan tasdiqlaydi. Blok turi va muddati domain qoidalaridan olinadi. |
| `/catalog` | Reys katalogi | Origin, destination, lokal sana, vaqt aniqligi, manba va holat bo‘yicha qidiradi. Reysda kuzatuvlar, e’lon qilingan joylar, muddati, dedup, ko‘rinish sabablari va bog‘liq ko‘rikni ko‘radi. Foydalanuvchi qidiruvida chiqadigan natija uchun alohida preview mavjud. |
| `/routes` | Joylar va yo‘nalishlar | Canonical joy va aliaslarni boshqaradi. Alias konflikti amaldagi mapping bilan ko‘rsatiladi. Yo‘nalish policy’sida min/max, buffer, manba, asos, scope, kuchga kirish vaqti va ruxsat etilgan enforcement rejimi kiritiladi. `STRICT` uchun ta’sir doirasi ko‘rsatiladi va shu scope’dagi faol reyslar qayta baholanadi. |
| `/sources` | Telegram manbalari va rozilik | Konfiguratsiyadagi guruhlar, oxirgi qabul, ishlovga o‘tgan xabarlar va rozilik holatini ko‘radi. JSON importni dry-run qiladi, mos satrlarni qo‘llaydi, rozilikni maqsad bo‘yicha tekshiradi va bekor qilish holatini kuzatadi. Yig‘ish/e’lon qilish va AI roziligi alohida ko‘rsatiladi. |
| `/parsing` | AI va parser ishlovi | Dalil ID, vaqt, usul va natija bo‘yicha filtrlaydi. `RULES`, `AI`, `FALLBACK`, `SKIPPED` va tarixiy `UNKNOWN` holatlarini, model, davomiylik, tozalangan sabab kodi va mavjud usage qiymatlarini ko‘radi. |
| `/booking` | Booking operatsiyalari | Driver challenge, tasdiqlangan inventory, so‘rov, joyni vaqtincha ajratish, ikki tomon tasdig‘i, dispute, execution dalili va xabar yetkazish holatini tekshiradi. Amaldagi `BookingStore` amallari bilan vakolatli driver review va support dispute ochishni bajaradi. E’lon qilingan joylar va tasdiqlangan inventory alohida qiymatlar sifatida turadi. |
| `/operations` | Operatsiyalar | Servis holati, broker va consumer, outbox backlog, DLQ, replay holati va correlation ID’ni ko‘radi. Ma’lum DLQ event uchun replayni so‘raydi. Consumer joriy rozilik va idempotency qoidalarini qo‘llaydi. |
| `/releases` | Relizlar | Servis va muhit bo‘yicha digest, kandidat, imzolangan test tasdig‘i, migratsiya, deploy va rollback tarixini ko‘radi. Ruxsatli operator amaldagi GitHub workflow’ga o‘tadi. |
| `/access`, `/audit` | Operatorlar va audit | Vakolatli operator hisob va grantlarni boshqaradi. Auditor vaqt, operator, resurs, amal, natija va correlation ID bo‘yicha qidiradi hamda scope’iga mos redacted CSV oladi. |

Ro‘yxatlarda server tomonda filtr va cursor pagination ishlaydi. Detail sahifasi qayta ochiladigan URL’ga ega. Ko‘rikdagi versiya to‘qnashuvida yangi holat va o‘zgarishlar ko‘rsatiladi, operator kiritgan qoralama saqlanadi. Filtr, dialog va xato holatlari klaviaturada boshqariladi. Jadval sarlavhalari va formadagi xatolar ekran o‘qigichga bog‘lanadi.

## 4. Ruxsatlar, API va audit

| Rol | Scope | Ruxsat |
|---|---|---|
| `SOURCE_ADMIN` | Muhit va Telegram manbalari | Import, joriy maqsad va proof tekshiruvi, revoke va erasure holati. |
| `ROUTE_EDITOR` | Muhit va route scope | Joy/alias va route policy tahriri, impact preview va qayta baholash holati. |
| `REVIEWER` | Muhit va berilgan manba yoki navbat | Dalilning ruxsatli ko‘rinishi, ko‘rik va identifikatsiya qarorlari. |
| `BOOKING_SUPPORT` | Muhit va booking operatsiyalari | Redacted booking ko‘rigi, dispute ochish. Driver challenge tasdig‘i uchun `booking.driver_review` granti alohida beriladi. |
| `OPS` | Muhit va servislar | Health, parser va navbat statistikasi, ruxsat berilgan DLQ replay. |
| `RELEASE_APPROVER` | Muhit va servislar | Reliz dalillarini ko‘rish va approval workflow’ga o‘tish. Yakuniy production vakolatini host agent raqamli GitHub actor ID orqali tekshiradi. |
| `AUDITOR` | Muhit va ruxsatli audit kategoriyalari | Maskalangan yozuv va cheklangan eksport. |
| `ACCESS_ADMIN` | Muhit va boshqariladigan rollar | Operatorni faollashtirish/bloklash, scope bilan grant berish va olib tashlash. Birinchi grant muhit bootstrapida yaratiladi. O‘z grantini oshirish rad etiladi. |

`BOOKING_SUPPORT` va `ACCESS_ADMIN` ushbu rejada qo‘shiladigan rollar. Bir operatorga bir nechta scope berilishi mumkin. Har list/detail/mutation uchun serverda scope tekshiriladi. Bir nechta manbadan yig‘ilgan reys kartochkasida scope tashqarisidagi dalil, atribut va hisoblar yashiriladi. Operatordan yashirilgan dalil bilan qaror chiqarish cheklangan bo‘ladi. Dalil odatda maskalangan parcha va provenans bilan ko‘rinadi. Zarur bo‘lsa, amaldagi rozilik va alohida `evidence.read_sensitive` granti bilan chegaralangan preview ochiladi va auditlanadi. Eksport maskalangan qiymatlar bilan ishlaydi.

| API guruhi | Misol endpointlar | Owner |
|---|---|---|
| Operator | `GET /me`, `GET /operators`, `POST /operators/{id}/grants`, `DELETE /operators/{id}/grants/{grant}` | `ta-admin` |
| Katalog | `GET /trips`, `GET /trips/{id}`, `GET /reviews`, `POST /reviews/{id}/decisions` | `ta-catalog` |
| Joy va policy | `POST /places`, `POST /places/{id}/aliases`, `POST /route-policies/preview`, `PUT /route-policies/{id}` | `ta-catalog` |
| Manba va rozilik | `GET /sources`, `GET /sources/{id}/messages`, `GET /sources/{id}/authorizations`, `POST /sources/{id}/imports/validate`, `POST /sources/{id}/imports`, `POST /authorizations/{id}/revocations` | `ta-raw-ingest` |
| Parser | `GET /parse-attempts`, `GET /parse-attempts/{id}` | `ta-catalog` |
| Booking | `GET /bookings`, `GET /bookings/{id}`, `POST /driver-challenges/{id}/decisions`, `POST /bookings/{id}/disputes` | `ta-booking` |
| Operatsiyalar | `GET /operations/health`, `GET /operations/dlq`, `POST /operations/dlq/{id}/replays`, `GET /operations/jobs/{id}` | Tegishli worker yoki servis |
| Reliz va audit | `GET /releases`, `GET /releases/{id}`, `GET /audit`, `GET /audit/export` | Reliz status adapteri va tegishli audit owner’i |

Endpointlar `/api/admin/v1` ga nisbatan berilgan. `GET` metodi o‘qish uchun. Ro‘yxat javobida `items`, `next_cursor`, `as_of` bor. O‘zgartirishlarda `Idempotency-Key`, `reason_code` va mavjud resurs uchun `If-Match` versiyasi ishlatiladi. Zarur izoh uzunligi cheklanadi. Javoblar `401` sessiya yo‘q, `403` amal rad etilgan, `404` mavjud bo‘lmagan yoki scope tashqarisidagi resurs, `409` domen konflikti yoki kalit boshqa payload uchun ishlatilgan, `412` eski versiya, `422` noto‘g‘ri qiymat va `503` bog‘liq servis vaqtincha ishlamayotgan holatni bildiradi. Asinxron import, replay yoki re-evaluation `202` hamda holat URL’ini qaytaradi. Takror so‘rovda joriy ruxsat tekshiriladi va bir xil kalit/payload avvalgi amal ID’sini qaytaradi.

Har yozish amali owner tranzaksiyasida append-only audit yoki durable outbox hodisasi bilan birga saqlanadi. Auditda `actor_ref`, muhit, scope, amal, resurs ID, sabab kodi, oldingi/yangi versiya, natija, `request_id` va UTC vaqti bor. Panel login, ruxsat rad etilishi, eksport va maxfiy preview auditini o‘zida yozadi. Xabar matni, kontakt, AI prompt/javobi va credential audit payloadiga kiritilmaydi. [Review ADR](../../00-governance/adr/ADR-003-review.md) · [Xavfsizlik va maxfiylik](../../02-architecture/security-and-privacy.md)

## 5. Amalga oshirish bosqichlari

### 1-bosqich. Panel, login va ruxsatlar

**Fayllar** `ta-admin/Dockerfile`, `ta-admin/src/safarhub_admin/` (`app.py`, `auth.py`, `permissions.py`, `audit.py`, `templates/`, `static/`), `ta-admin/migrations/`, `compose.admin.yml`, `Makefile`, `ta-infrastructure/postgres/roles.sql`.

- [ ] `admin` sxemasi va alohida migrator/app rollarini qo‘shish. Dev bootstrap, OIDC login, sessiya muddati, logout, CSRF, operator bloklash, scoped grants va rate limitni ulash. Test va prod uchun OIDC issuer, client va MFA claim talablarini deployment configda hujjatlash.
- [ ] Docker’da `admin-api`, `admin-migrate`, container test runner va health/readiness endpointlarini ishga tushirish. Loopback port, `make admin-up`, `make admin-down`, `make admin-check` va operator qo‘llanmasini qo‘shish.
- [ ] Sidebar va umumiy UI, rolga mos menyu, bosh sahifada servis holati va qo‘lda yangilashni chiqarish. Health, statistikalar va biznes detail so‘rovlari uchun timeout hamda aniq xato holatini berish.
- [ ] Qabul mezoni. Dev operator login qiladi va o‘z scope’ini ko‘radi. Boshqa source ID uchun detail/satr/eksport ochilmaydi. Sessiya bekor qilingach keyingi so‘rov rad etiladi. Boshqa muhit credentiali va CSRF’siz POST testlari rad etiladi. Docker Compose panel portini loopback’ka bog‘laydi.

### 2-bosqich. Ko‘rik, katalog va yo‘nalishlar

**Fayllar** `ta-catalog/src/safarhub_catalog/admin.py`, `catalog.py`, `runtime.py`, yangi `admin_api.py` va `admin_commands.py`, katalog migratsiyalari, `ta-admin` katalog sahifalari va kontrakt testlari.

- [ ] `catalog-admin` amallarini umumiy transaksion funksiyalarga ko‘chirish. API va CLI uchun case revision, active evidence, route bounds va sabab validatsiyasini yagona qilish. CLI regressiyasini `cases` va `decision` orqali tekshirish.
- [ ] Case ro‘yxati, evidence timeline va `RESOLVED`/`REJECTED` formalarini chiqarish. Tahrir yoki rozilik bekor qilinishi bilan bo‘lgan poygada stale qaror rad etiladi. Dalilni qayta tekshirish va projection update’ni amaldagi bloklash/versiyalash bilan bog‘lash.
- [ ] Katalogga operator filtrlari va public preview qo‘shish. Vaqt, expiry va joriy evidence gate qoidalarini mavjud search’dan qayta ishlatish. `EXACT`, `RANGE`, `PERIOD`, `UNKNOWN` holatlari va e’lon qilingan joy soni aniq belgilansin.
- [ ] Joy va aliaslarni boshqarish. Hozirgi route policy qatorlari va versiyalarini yangi tuzilmaga ko‘chirish. `STRICT` yangilanganda ta’sir doirasini preview qilish, owner outbox orqali scope’ga mos qayta baholashni boshlash va bajarilish holatini ko‘rsatish.
- [ ] Qabul mezoni. Sintetik noaniq e’lon review’da ochiladi, tuzatishdan keyin qidiruvda chiqadi, rad etilgan yoki expiry bo‘lgan e’lon preview’da chiqmaydi. Parallel qarordan bittasi commit bo‘ladi. Alias konflikti xatoda chiqadi. `STRICT` sinovi tegishli faol reyslarni qayta baholatadi. [Yo‘nalish qoidalari](../../01-business/route-policy-and-scheduling.md)

### 3-bosqich. Telegram manbalari va rozilik

**Fayllar** `ta-raw-ingest/src/safarhub_raw_ingest/source_permissions.py`, `authorization.py`, `erasure.py`, yangi `admin_api.py`, raw Alembic migratsiyalari, `ta-admin` source sahifalari, `ta-telegram-listener` heartbeat adapteri.

- [ ] Owner API’da amaldagi deploy allowlist va proof reference’lariga bog‘langan manbalar ro‘yxatini chiqarish. Listener heartbeat, oxirgi mos update va raw ingest holatini metama’lumot bilan ko‘rsatish. Listener uzilishi va oxirgi xabar kelgan vaqtini alohida ko‘rsatish.
- [ ] Mavjud `{ "user_id": 123, "ai": false }` formatini saqlab, importda schema, guruh scope’i, dublikat, maqsad va proof’ni tekshirish. Dry-run qo‘shiladigan, yangilanadigan va o‘zgarishsiz satrlarni ko‘rsatadi. Apply import identifikatori, payload hash va joriy scope/reviziyani tekshiradi. Eski preview bo‘lsa yangi dry-run talab qilinadi. Ro‘yxat va auditga opaque ID yoziladi.
- [ ] Revoke ekranida sabab va kutilayotgan ta’sirni ko‘rsatish. Collection/publication bekor qilinganda joriy dalil gate orqali yopiladi, raw erasure va projection withdrawal holati kuzatiladi. Faqat AI roziligi bekor qilinganda keyingi provider so‘rovlari bloklanadi. Domain expiry va restore’dan keyingi erasure reconciliation’ni tekshirish.
- [ ] Qabul mezoni. Ruxsatli a’zo xabari ishlanadi. Scope tashqarisidagi guruh va ruxsatsiz a’zo bloklanadi. Takror import grantni ko‘paytirmaydi. Revoke’dan keyin ko‘rik, preview va replay joriy gate’ni tekshiradi. Telegram sozlamalari va session mavjud operator tartibi orqali Docker’da boshqariladi. [Operatsiyalar qo‘llanmasi](../../03-delivery/operations-runbook.md)

### 4-bosqich. Parser tarixi, audit va operatsiyalar

**Fayllar** `ta-catalog/src/safarhub_catalog/{runtime,openrouter}.py`, katalog migratsiyalari, `ta-contracts` delivery, `ta-infrastructure/observability/`, `ta-admin` parsing/ops/audit sahifalari.

- [ ] `parse_attempts`da event va evidence ID, usul, parser revision, provider/model, natija, maskalangan xato, latency va audit correlation saqlash. OpenRouter modeli `openai/gpt-6-luna`. Rozilik va flag tekshiruvini AI dispatchdan oldin saqlash. Uzilishda natijasi tasdiqlanmagan urinish `UNKNOWN` sifatida ko‘rsatiladi. Eski yozuvlar uchun tarixiy taxmin kiritilmaydi. Token va xarajat provider qiymat berganda ko‘rsatiladi.
- [ ] Qabul qilingan xabardan parser urinishlari, reys yoki ko‘rikka o‘tishni ulash. Reysga o‘xshamagan xabar, `RULES` yetarli bo‘lgan holat, AI to‘ldirgan maydonlar, `AI_PERMISSION_MISSING`, timeout, noto‘g‘ri model javobi va fallback alohida sinovdan o‘tadi. Avtomatik sinovlar sintetik fixture va stub provider bilan bajariladi.
- [ ] Owner servislar chiqargan health, outbox age, queue backlog, consumer lag va DLQ statistikalarini panelda ko‘rsatish. Replay bitta tanlangan event uchun durable job yaratadi. Owner event identity va joriy holatni tekshiradi, parallel yoki takror replay qo‘shimcha reys yaratmaydi. Xato ekranida next retry yoki terminal holat ko‘rinadi.
- [ ] Audit filtrlari, scope’ga mos maskalangan CSV va retention job’ni qo‘shish. CSV kataklarida formula ishlashining oldini olish. Readiness va operatsion alertlarni [SLO hujjati](../../02-architecture/nonfunctional-and-slo.md) asosida muhit bo‘yicha sozlash.
- [ ] Qabul mezoni. Bir sinovda qoidali parser, ruxsatli AI, roziliksiz skip, provider xatosi va fallback kuzatiladi. Auditda actor va sabab topiladi. Operator va audit eksportidan raw matn, kontakt va secret qiymati chiqmaydi. DLQ replay bir marta qo‘llanadi va revoke qilingan dalilni tiklay olmaydi.

### 5-bosqich. Booking va relizlar

**Fayllar** `ta-booking/src/safarhub_booking/store.py`, booking ichki `admin_api.py`, `ta-release-control` status qo‘shimchasi, `ta-admin` booking/release sahifalari va adapter kontrakt testlari.

- [ ] Booking ichki query API, driver challenge review hamda support dispute amallarini `BookingStore` orqali ulash. Version va permission tekshiruvini yozish. Driver inventory’ni joriy driver vakolati boshqaradi, rezervatsiya tasdiqlari tegishli ikki tomonga bog‘liq. Execution tasdig‘ida verified evidence va alohida execution versiyasi talab qilinadi.
- [ ] Booking demo yozuvlari orqali request → proposal → hold → bilateral confirmation oqimini paneldan ko‘rish. Hold muddati, expired/cancelled holati, dispute va notification outbox statusini chiqarish. Yo‘lovchining Telegram oqimi va real notification adapterini integratsiya tayyor bo‘lganda tekshirish.
- [ ] Release agent yoki reconciliation job’dan maskalangan status, tasdiq va deploy tarixi snapshotini olish. Muhit, servis, digest va candidate identifikatorini ko‘rsatish. Snapshot vaqti, imzo tekshiruv natijasi va stale holatni ajratish. GitHub Pro uchun mavjud host-side gate va workflow havolasidan foydalanish.
- [ ] Qabul mezoni. Ruxsatli support bookingni ko‘rib dispute ochadi, operator brauzeri tomon tasdig‘i yoki inventory vakolatini almashtira olmaydi. Relizda tasdiqsiz yoki yaroqsiz receipt `Tasdiqlanmagan` deb chiqadi. Test relizining digest’i, candidate va audit actor’i mos keladi. [Production approval](../../03-delivery/production-approval.md)

### 6-bosqich. Docker sinovlari, pilot va production

**Fayllar** `ta-admin/tests/`, `tests/e2e/test_admin_flow.py`, `.github/workflows/ci.yml`, admin uchun build/deploy adapterlari, `Makefile`, `README.md` va operatsion runbook.

- [ ] Mavjud `SAFARHUB_ENV=test make check` regressiyasini saqlash. Yangi `make admin-check` orqali disposable muhitda permission, owner API, migratsiya va DB/RabbitMQ integratsiyasini tekshirish. Containerdagi brauzer sinovlari login, filtr, review, consent import, logout va klaviatura navigatsiyasini qamraydi.
- [ ] Toza dev bazasi hamda mavjud fixture’li bazaga migratsiyani sinash. Testda eski va yangi servis digestlari o‘tish davrida birga ishlashini tekshirish. Backup restore, erasure jurnalini qayta qo‘llash va oldingi tasdiqlangan digest’ga qaytishni yozma natija bilan bajarish.
- [ ] Sintetik datasetda 10 000 faol reys hamda parallel ingest/qidiruv bilan panel ro‘yxatlarining p95 kechikishi va production SLO ta’sirini o‘lchash. Cursor pagination, query indekslari va sog‘lom servis uzilganda degraded UI’ni tekshirish. [Yuklama va restore maqsadlari](../../06-report/OPEN-DECISIONS.md)
- [ ] Ruxsatli real test guruhi uchun qabul sinovi. Oldin oddiy reys, keyin tahrir, noaniq reys va rozilikni bekor qilish sinovdan o‘tadi. AI roziligi berilgan test a’zosi bilan noaniq xabar uchun OpenRouter natijasi parser tarixidan tekshiriladi. Har qadam `raw` → `catalog` → panel dalili va audit bilan bog‘lanadi. Booking va release sinovlari ularga mos test adapterlarida bajariladi.
- [ ] Panel image’ini GHCR’da digest bilan chiqarish, test hostida migration va browser smoke bajarish, imzolangan receipt olish. Productionga o‘tish uchun TLS/OIDC/MFA, alohida muhit secretlari, source authorization, release approval auditi va restore natijasi tekshiriladi. [CI/CD](../../03-delivery/ci-cd.md) · [Qabul ssenariylari](../../04-quality/acceptance-scenarios.md)

## 6. Bosqichlarni verifikatsiya qilish

Har yangi amal uchun avval qabul testi yoziladi, joriy kodda tegishli sabab bilan yiqilishi tekshiriladi, amal qo‘shilgach shu test va modul regressiyasi qayta bajariladi. Testlar production secretlari, Telegram session yoki jonli OpenRouter so‘rovlariga bog‘lanmaydi. `admin-check` birinchi bosqichda qo‘shiladi. U test selectorini `ADMIN_TEST_ARGS` orqali test containeridagi `pytest`ga uzatadi.

| Bosqich | Test fayli va birinchi tekshiruv |
|---|---|
| 1 | `ta-admin/tests/test_access.py` · `SAFARHUB_ENV=test make admin-check ADMIN_TEST_ARGS='-k test_revoked_grant_denies_next_request'` |
| 2 | `ta-catalog/tests/test_admin_api.py` · `SAFARHUB_ENV=test make admin-check ADMIN_TEST_ARGS='-k test_review_rejects_superseded_evidence'` |
| 3 | `ta-raw-ingest/tests/integration/test_admin_api.py` · `SAFARHUB_ENV=test make admin-check ADMIN_TEST_ARGS='-k test_import_rejects_stale_preview'` |
| 4 | `ta-catalog/tests/test_parse_attempts.py` · `SAFARHUB_ENV=test make admin-check ADMIN_TEST_ARGS='-k test_interrupted_attempt_is_unknown'` |
| 5 | `ta-admin/tests/test_releases.py` · `SAFARHUB_ENV=test make admin-check ADMIN_TEST_ARGS='-k test_release_digest_mismatch_is_unverified'` |
| 6 | `tests/e2e/test_admin_flow.py` · `SAFARHUB_ENV=test make admin-check` va `SAFARHUB_ENV=test make check` |

Yangi test buyrug‘i tanlangan ssenariy yig‘ilmaganida xato bilan chiqadi. Muvaffaqiyatli natija tegishli test o‘tganini va exit code `0` ekanini ko‘rsatadi. Pilot sinov dalillari esa tegishli muhit va image digest bilan runbook’da qayd etiladi.

## 7. Topshirish mezonlari

| Natija | Dalil |
|---|---|
| Dev panel Docker orqali ishlaydi | `make admin-up` readiness natijasi va loopback sahifasida login. Barcha build va test dependency’lari containerlarda. |
| Asosiy operator oqimi ishlaydi | Brauzer E2E’da review, katalog preview, route policy, rozilik import va revoke. Joriy CLI regressiya testlari o‘tgan. |
| Har real pilot xabarining holati tekshiriladi | Opaque message/version ID, parser urinishlari, reys yoki ko‘rik ID, sabab va vaqt panelda bog‘langan. |
| Scope va data lifecycle saqlangan | Cross-source va cross-env ruxsat testlari, eski versiya va replay, masking, erasure hamda restore sinovlari. |
| Booking va reliz holati kuzatiladi | Sintetik booking lifecycle va ruxsatli operatsiyalar, test host tasdig‘i va digest bo‘yicha reliz trace. |
| Production foydalanishga tayyor | OIDC/MFA sozlamalari, hosted preflight, yuklama va restore natijalari, runbook hamda host agent orqali reliz tasdig‘i. |

Ish tartibi `1 → 2 → 3 → 4 → 5 → 6`. Dastlabki operator pilotiga 1–3-bosqichlar va sintetik smoke yetarli. Real OpenRouter ishlovi panelda tekshiriladigan pilot uchun 4-bosqich ham talab qilinadi. To‘liq topshirish mezonlari barcha bosqichlar va muhitga xos qabul sinovlari bilan yopiladi.
