# Geography, Location Aliases & Search Semantics

## Domain
`Place` globally unique ID + canonical label, administrative hierarchy and optional coords; `Alias` language/script, transliteration and source locality; `SourceContext` approved service area, default origin rules; `TripStop` may have unknown sequence. A place name may occur in multiple regions. No geocoding-only guess is treated as confirmed.

## Lookup order
1. Explicit city/district/region tokens and user-provided route text.
2. Exact aliases constrained by allowed geography/source context.
3. Local variants/transliteration (`Қарши`, `Qarshi`, etc.) as data rules.
4. Ambiguous names -> `place_candidates[]`, unverified, admin review as needed.
5. Implicit origin/destination from source context only if source policy explicitly allows it.

## Search in Telegram bot
- Query filters: destination, origin, service date, exact time window or period, available seats (advertised/unverified label), parcel service, public visibility.
- Return canonical trips (not duplicate posts). Ranking: matching geography/time, confidence/freshness, source authority; cap re-post boost; never imply real-time seat guarantee.
- Report explicit time vs inferred/period visibly; hide phone until permitted policy/contact action, safety rate-limit.
- With multiple stops, match endpoints or confirmed intermediate stops, not invented shortest-path segments.
- Pagination stable by search snapshot/version; deep links to permitted source messages only.

## Future growth
Geospatial search via PostGIS is optional after demand; start PostgreSQL normalized IDs and GIN/trigram for aliases. Do not require coordinates or route policy to create trips. Dynamic route policy can later use offline/third-party routing adapter, but current admin-configured estimates remain supported via strategy interface.

## Fixtures only
Names such as Chandir, Qarshi and Toshkent (if seen in examples) are hypothetical test data and **must not** be embedded in production rules, enums, or route duration defaults.
