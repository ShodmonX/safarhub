import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo


PERIODS = {
    "ertalab": ("MORNING", 12),
    "tushdan keyin": ("AFTERNOON", 18),
    "kechki": ("EVENING", 24),
    "kechqurun": ("EVENING", 24),
}
CLOCK = r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?!\d)"
SHORT = r"\b(1[0-2]|[1-9])\s*(?:da\b|$)"


@dataclass(frozen=True)
class TimeResolution:
    kind: str
    service_date: date
    expires_at: datetime
    start: datetime | None = None
    end: datetime | None = None
    period: str | None = None
    candidates: tuple[datetime, ...] = ()
    confidence: str = "UNKNOWN"


def localized(day, hour, minute, zone):
    naive = datetime.combine(day, time(hour, minute))
    values = {}
    for fold in (0, 1):
        local = naive.replace(tzinfo=zone, fold=fold)
        utc = local.astimezone(timezone.utc)
        if utc.astimezone(zone).replace(tzinfo=None) == naive:
            values[utc] = local
    return tuple(values.values())


def resolve_time(phrase, authored_at, source_tz, policy_revision=1, *, received_at=None):
    if authored_at.tzinfo is None:
        raise ValueError("Authorship time must be timezone-aware")
    local = authored_at.astimezone(ZoneInfo(source_tz))
    raw = (phrase or "").casefold().strip()
    day = local.date()
    explicit_day = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", raw)
    if explicit_day:
        try:
            day = date.fromisoformat(explicit_day[1])
        except ValueError:
            return TimeResolution("UNKNOWN", day, local + timedelta(hours=12))
    elif "indinga" in raw:
        day += timedelta(days=2)
    elif "ertaga" in raw:
        day += timedelta(days=1)
    midnight = datetime.combine(day, time.min, local.tzinfo)
    ttl = max((received_at or authored_at).astimezone(local.tzinfo), midnight) + timedelta(hours=12)
    period = next((value for name, value in PERIODS.items() if name in raw), None)
    clocks = list(re.finditer(CLOCK, raw))
    if "//" in raw or "/" in raw:
        candidates = tuple(
            instant for match in clocks for instant in localized(day, int(match[1]), int(match[2]), local.tzinfo)
        )
        return TimeResolution("UNKNOWN", day, ttl, candidates=candidates)
    if len(clocks) == 2 and raw[clocks[0].end():clocks[1].start()].strip() in {"-", "–", "—"}:
        first, last = (localized(day, int(match[1]), int(match[2]), local.tzinfo) for match in clocks)
        if len(first) == len(last) == 1 and first[0] < last[0]:
            return TimeResolution("RANGE", day, last[0], first[0], last[0], confidence="EXPLICIT")
    if len(clocks) == 1:
        match = clocks[0]
        times = localized(day, int(match[1]), int(match[2]), local.tzinfo)
        if len(times) == 1:
            return TimeResolution("EXACT", day, times[0], times[0], times[0], confidence="EXPLICIT")
        return TimeResolution("UNKNOWN", day, ttl, candidates=times)
    if len(clocks) > 1:
        return TimeResolution("UNKNOWN", day, ttl)
    short = re.search(SHORT, raw)
    if short:
        hour = int(short[1]) % 12
        if period:
            hour += 0 if period[0] == "MORNING" else 12
            values = localized(day, hour, 0, local.tzinfo)
            if len(values) == 1:
                return TimeResolution("EXACT", day, values[0], values[0], values[0], confidence="EXPLICIT")
            return TimeResolution("UNKNOWN", day, ttl, candidates=values)
        values = localized(day, hour, 0, local.tzinfo) + localized(day, hour + 12, 0, local.tzinfo)
        future = tuple(value for value in values if value.astimezone(timezone.utc) > authored_at)
        same_half = tuple(value for value in future if value.hour // 12 == local.hour // 12)
        selected = same_half if day == local.date() and len(same_half) == 1 else future
        if len(selected) == 1:
            return TimeResolution("EXACT", day, selected[0], selected[0], selected[0], confidence="INFERRED")
        if not future and not explicit_day and day == local.date():
            following = day + timedelta(days=1)
            future = localized(following, hour, 0, local.tzinfo) + localized(following, hour + 12, 0, local.tzinfo)
        return TimeResolution("UNKNOWN", day, ttl, candidates=future)
    if period:
        return TimeResolution("PERIOD", day, midnight + timedelta(hours=period[1]),
                              period=period[0], confidence="EXPLICIT")
    return TimeResolution("UNKNOWN", day, ttl)
