"""Synthetic catalog search/ingest load smoke for an isolated test database."""
from __future__ import annotations

import argparse
import json
import statistics
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4, uuid5, NAMESPACE_URL

from psycopg import connect

from .runtime import secret
from .catalog import add_place, search


def _connection():
    return connect(host="postgres", dbname="safarhub", user="catalog_app",
                   password=secret("catalog_app"), connect_timeout=5)


def run(*, trip_count: int, duration_seconds: int, ingest_per_second: int,
        search_per_second: int) -> dict:
    if trip_count < 10000 or duration_seconds < 1 or ingest_per_second < 0 or search_per_second < 1:
        raise ValueError("requires at least 10,000 trips, positive duration/search rate")
    place_suffix = uuid4().hex
    origin_name, destination_name = f"LoadOrigin{place_suffix}", f"LoadDestination{place_suffix}"
    origin_id, destination_id = uuid5(NAMESPACE_URL, f"safarhub:place:{origin_name.lower()}"), uuid5(
        NAMESPACE_URL, f"safarhub:place:{destination_name.lower()}")
    evidence_ids: list = []
    db = _connection()
    try:
        with db.transaction():
            add_place(db, origin_name)
            add_place(db, destination_name)
            base = uuid4().int
            now = datetime.now(timezone.utc)
            rows = []
            for index in range(trip_count):
                evidence_id = uuid4()
                evidence_ids.append(evidence_id)
                rows.append((evidence_id, 0, uuid5(NAMESPACE_URL, f"load-trip:{base}:{index}"), uuid4(),
                             origin_id, destination_id, "DATE", "HIGH", date.today() + timedelta(days=1),
                             None, None, "MORNING", 2, now, now + timedelta(days=2)))
            with db.cursor() as cursor:
                cursor.executemany("""INSERT INTO observations
                    (evidence_id,offer_index,trip_id,subject_ref,origin,destination,time_kind,confidence,
                     service_day,departure_start,departure_end,period,seats,authored_at,expires_at)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""", rows)

        def one_search():
            started = time.perf_counter()
            with _connection() as connection:
                result = search(connection, origin_name, destination_name,
                                now=datetime.now(timezone.utc), allowed=lambda refs: refs,
                                service_day=date.today() + timedelta(days=1), limit=20)
            return time.perf_counter() - started, len(result)

        def one_ingest(index):
            evidence_id = uuid4()
            now = datetime.now(timezone.utc)
            trip_id = uuid5(NAMESPACE_URL, f"load-extra:{place_suffix}:{index}")
            with _connection() as connection, connection.transaction(), connection.cursor() as cursor:
                cursor.execute("""INSERT INTO observations
                    (evidence_id,offer_index,trip_id,subject_ref,origin,destination,time_kind,confidence,
                     service_day,departure_start,departure_end,period,seats,authored_at,expires_at)
                    VALUES (%s,0,%s,%s,%s,%s,'DATE','HIGH',%s,NULL,NULL,'MORNING',2,%s,%s)""",
                    (evidence_id, trip_id, uuid4(), origin_id, destination_id,
                     date.today() + timedelta(days=1), now, now + timedelta(days=2)))
            evidence_ids.append(evidence_id)

        search_intervals, ingest_intervals = [], []
        started, deadline = time.monotonic(), time.monotonic() + duration_seconds
        next_search, next_ingest = started, started
        search_period, ingest_period = 1 / search_per_second, (1 / ingest_per_second if ingest_per_second else 0)
        searches_submitted = ingests_submitted = 0
        with ThreadPoolExecutor(max_workers=max(8, search_per_second + ingest_per_second)) as pool:
            pending = {}
            while time.monotonic() < deadline:
                now_mono = time.monotonic()
                while now_mono >= next_search and next_search < deadline:
                    pending[pool.submit(one_search)] = "search"
                    searches_submitted += 1
                    next_search += search_period
                while ingest_per_second and now_mono >= next_ingest and next_ingest < deadline:
                    pending[pool.submit(one_ingest, ingests_submitted)] = "ingest"
                    ingests_submitted += 1
                    next_ingest += ingest_period
                time.sleep(0.002)
            for future in as_completed(pending):
                elapsed = future.result()
                if pending[future] == "search":
                    search_intervals.append(elapsed[0])
                else:
                    ingest_intervals.append(elapsed)
        search_ms = sorted(value * 1000 for value in search_intervals)
        p95 = search_ms[max(0, int(len(search_ms) * .95) - 1)] if search_ms else None
        return {"seeded_active_trips": trip_count, "duration_seconds": duration_seconds,
                "searches": len(search_intervals), "searches_per_second": len(search_intervals) / duration_seconds,
                "search_p50_ms": round(statistics.median(search_ms), 2) if search_ms else None,
                "search_p95_ms": round(p95, 2) if p95 is not None else None,
                "search_max_ms": round(max(search_ms), 2) if search_ms else None,
                "ingests": len(ingest_intervals), "ingests_per_second": len(ingest_intervals) / duration_seconds,
                "note": "Synthetic catalog DB benchmark; authorization is stubbed to fixture IDs and excludes raw API/network latency."}
    finally:
        with db.transaction(), db.cursor() as cursor:
            if evidence_ids:
                cursor.execute("DELETE FROM observations WHERE evidence_id = ANY(%s)", (evidence_ids,))
            cursor.execute("DELETE FROM place_aliases WHERE place_id = ANY(%s)", ([origin_id, destination_id],))
            cursor.execute("DELETE FROM places WHERE id = ANY(%s)", ([origin_id, destination_id],))
        db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trips", type=int, default=10000)
    parser.add_argument("--duration-seconds", type=int, default=10,
                        help="use 1800 for the full 30-minute target")
    parser.add_argument("--ingest-per-second", type=int, default=5)
    parser.add_argument("--search-per-second", type=int, default=20)
    args = parser.parse_args()
    import os
    if os.environ.get("SAFARHUB_ENV") != "test":
        raise SystemExit("refusing synthetic load outside SAFARHUB_ENV=test")
    print(json.dumps(run(trip_count=args.trips, duration_seconds=args.duration_seconds,
                         ingest_per_second=args.ingest_per_second,
                         search_per_second=args.search_per_second), sort_keys=True))


if __name__ == "__main__":
    main()
