# SafarHub

SafarHub ruxsatli Telegram guruhlaridagi e’lonlarni qidiriladigan reys katalogiga aylantiradi. Docker Compose lokal API, PostgreSQL va RabbitMQ’ni ishga tushiradi.

## Lokal tekshiruv

```sh
make demo
SAFARHUB_ENV=test make check
make booking-demo
SAFARHUB_ENV=test make restore-smoke
```

`make demo` sintetik e’lonni source containeridan RabbitMQ orqali PostgreSQL va katalogga olib o‘tadi. Oxirida qidiruvdagi reysni chiqaradi. `make booking-demo` tasdiqlangan o‘rin uchun bron oqimini sintetik ma’lumotda ko‘rsatadi. Docker’dan tashqarida Python yoki paket menejeri kerak emas.

`make up` lokal API’larni ishga tushiradi. `make down` containerlarni to‘xtatadi va volume’larni saqlaydi. Dev va test o‘z tarmog‘i, volume’i va credentiallari bilan ishlaydi. DB va broker portlari hostga chiqarilmaydi.

## Telegram userbotni ulash

1. `.env.telegram.example` faylini `.env` nomi bilan nusxalang. Telegram ilovasining API ID’sini `TELEGRAM_API_ID`ga yozing. `make bootstrap` bilan lokal secretlar katalogini tayyorlang va Telegram API hash’ni `.secrets/dev/telegram_api_hash` fayliga yozing. `TELEGRAM_GROUP_CHAT_IDS`ga ruxsatli guruhlarning vergul bilan ajratilgan raqamli ID’larini, `TELEGRAM_SOURCE_PERMISSION_REF`ga ruxsat dalili identifikatorini kiriting.
2. `make telegram-login` orqali guruhga a’zo Telegram akkauntiga kiring. Login kodi va 2FA paroli terminalda kiritiladi. Userbot sessiyasi Docker volume’da saqlanadi.
3. `make prepare` bilan lokal servislarni tayyorlang. Guruh a’zolaridan olingan rozilikni operator reyestriga import qiling.

```sh
docker compose -f compose.yml -f compose.telegram.yml run --rm -T telegram-consent import -1001234567890 < /path/to/approved-members.json
```

JSON formati `[{"user_id":123456789,"ai":false}]`. Har bir a’zo uchun `ai:true` faqat OpenRouter ishloviga alohida ruxsat olinganda yoziladi. Bunda `TELEGRAM_AI_PERMISSION_REF` va `.secrets/dev/openrouter_api_key` ham sozlanadi. Bitta a’zo uchun `telegram-consent grant <group-id> <member-id> [--ai]`, rozilik qaytarilsa `telegram-consent withdraw <group-id> <member-id>` ishlatiladi.

Userbotni `make telegram-up` bilan ishga tushiring. OpenRouter yoqilsa `SAFARHUB_AI_ENABLED=1 make telegram-up` ishlating. Guruhga oddiy e’lon yozing. Masalan, `Toshkent → Samarqand, ertaga ertalab, 2 ta joy`. Userbot ruxsatli a’zolarning yangi matnli xabarlari, media izohlari va tahrirlarini qabul qiladi. Katalog e’lonlarga o‘xshash matnni ajratadi. Noaniq e’lon uchun ruxsat bo‘lsa OpenRouter orqali **GPT-6 Luna** (`openai/gpt-6-luna`) ishlatiladi. [OpenRouter modeli](https://openrouter.ai/openai/gpt-6-luna) · [Telegram kontent litsenziyasi](https://telegram.org/tos/content-licensing)

```sh
docker compose run --rm --no-deps tools python -m safarhub_catalog.probe Toshkent Samarqand
```

`TELEGRAM_MENTION_ONLY=0` standart rejim. Keyin `1` ga o‘zgartirsangiz userbot faqat o‘ziga aniq mention qilingan xabarlarni oladi. `make telegram-down` userbot va katalog konteynerini to‘xtatadi. Sessiya volume’da qoladi.

## Lokal operator buyruqlari

```sh
docker compose run --rm catalog-admin place Olot
docker compose run --rm catalog-admin place Toshkent --alias Tashkent
docker compose run --rm catalog-admin policy Toshkent Samarqand 240 300 30
docker compose run --rm catalog-admin cases
docker compose run --rm catalog-admin prune-replay-audit
```

`prune-replay-audit` keeps terminal replay records within the configured retention
period and removes at most `CATALOG_REPLAY_AUDIT_RETENTION_BATCH` rows per run.
The period is bounded to 30–3650 days and the batch to 1–1000 rows.

O‘rinlar qidiruvda e’lon qilingan deb ko‘rsatiladi. Booking o‘rinlari o‘z tasdiqlangan inventariga ega. Guruh pilotida booking amallari alohida Docker entry point orqali sinovdan o‘tadi.

[Implementatsiya rejasi](docs/superpowers/plans/2026-11-18-safarhub.md)
