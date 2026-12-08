import re
from dataclasses import dataclass


ROUTE = re.compile(
    r"^\s*(?P<origin>[^,|→>\n]{1,80}?)\s*(?:→|->|\s+-\s+)"
    r"\s*(?P<destination>[^,|→>\n]{1,80})\s*(?:[,|]|$)"
)
SEATS = re.compile(r"\b(\d+)\s*(?:(?:ta|та)\s*)?(?:joy|o[‘’ʻʼ']?rin|жой|ўрин)\b", re.IGNORECASE)
RIDE_WORDS = re.compile(r"\b(?:taksi|taxi|такси|boraman|boramiz|ketaman|ketamiz|йўловчи|yo[‘’ʻʼ']lovchi)\b",
                        re.IGNORECASE)
TIMED_ROUTE = re.compile(r"\b\w+dan\s+\w+ga\b.*(?:\b\d{1,2}:\d{2}\b|\bertaga\b|\bbugun\b)",
                         re.IGNORECASE)
CONTACT = re.compile(
    r"(?<!\w)(?:(?P<phone>(?!\d{4}-\d{2}-\d{2}\b)\+?\d[\d ().-]{6,}\d)"
    r"|@\w+|(?:https?://|t\.me/)\S+)"
)


@dataclass(frozen=True)
class Offer:
    origin: str | None
    destination: str | None
    when: str | None
    seats: int | None
    start: int
    end: int
    needs_review: bool = False


def redact_contacts(text, replacement):
    def replace(match):
        if match["phone"] and sum(char.isdigit() for char in match[0]) < 9:
            return match[0]
        return replacement

    return CONTACT.sub(replace, text)


def looks_like_ride(text):
    return bool(RIDE_WORDS.search(text) or SEATS.search(text)
                or any(ROUTE.match(line) or TIMED_ROUTE.search(line) for line in text.splitlines()))


def extract(text):
    offers = []
    start = 0
    for part in text.splitlines(keepends=True):
        line = part.strip()
        if line:
            origin = destination = when = seats = None
            route = ROUTE.match(line)
            if route:
                origin, destination = (name.strip() for name in route.group("origin", "destination"))
                details = redact_contacts(line[route.end():], "")
                seat_match = SEATS.search(details)
                if seat_match:
                    value = seat_match.group(1)
                    seats = int(value) if len(value) <= 2 else 100
                when = SEATS.sub("", details).strip(" ,;|") or None

            review = not origin or not destination or bool(seats is not None and not 0 <= seats <= 12)
            if seats is not None and not 0 <= seats <= 12:
                seats = None
            left = start + len(part) - len(part.lstrip())
            offers.append(Offer(origin, destination, when, seats, left, left + len(line), bool(review)))
        start += len(part)
    return offers
