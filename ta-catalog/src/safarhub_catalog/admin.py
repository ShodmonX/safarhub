import argparse
import json
import os
from pathlib import Path

import psycopg

from safarhub_contracts.internal_http import secret

from .catalog import add_place, decide_review, set_route_policy
from .extract import Offer


def seed_place(db, name, alias=None):
    """Add a built-in name only when its alias is unambiguous; operator writes stay strict."""
    try:
        return add_place(db, name, alias)
    except ValueError as error:
        if str(error) == "alias_conflict":
            return None
        raise


def migrate():
    with psycopg.connect(host="postgres", dbname="safarhub", user="catalog_migrator",
                         password=secret("catalog_migrator"), connect_timeout=5) as db:
        db.execute("SELECT pg_advisory_xact_lock(74566003)")
        db.execute(Path("ta-catalog/schema.sql").read_text())
        for place in ("A", "B", "Toshkent", "Samarqand", "Buxoro", "Andijon", "Namangan", "Farg‘ona",
                      "Navoiy", "Nukus", "Urganch", "Qarshi", "Termiz", "Jizzax", "Guliston"):
            seed_place(db, place)
        for canonical, alias in (("Toshkent", "Tashkent"), ("Toshkent", "Ташкент"),
                                 ("Samarqand", "Samarkand"), ("Samarqand", "Самарканд")):
            seed_place(db, canonical, alias)


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate")
    commands.add_parser("prune-replay-audit")
    places = commands.add_parser("place")
    places.add_argument("name")
    places.add_argument("--alias")
    policy = commands.add_parser("policy")
    for key in ("origin", "destination"):
        policy.add_argument(key)
    for key in ("minimum", "maximum", "buffer"):
        policy.add_argument(key, type=int)
    subject = commands.add_parser("subject")
    subject.add_argument("subject_ref")
    subject.add_argument("state", choices=("UNVERIFIED", "VERIFIED", "SUSPICIOUS"))
    commands.add_parser("cases")
    decision = commands.add_parser("decision")
    decision.add_argument("evidence_id")
    decision.add_argument("offer_index", type=int)
    decision.add_argument("revision", type=int)
    decision.add_argument("actor")
    decision.add_argument("reason")
    decision.add_argument("state", choices=("REJECTED", "RESOLVED"))
    decision.add_argument("--origin")
    decision.add_argument("--destination")
    decision.add_argument("--when")
    decision.add_argument("--seats", type=int)
    options = parser.parse_args()
    if options.command == "migrate":
        migrate()
        return
    from .runtime import connect, raw_request
    with connect() as db:
        if options.command == "prune-replay-audit":
            try:
                retention_days = int(os.environ.get("CATALOG_REPLAY_AUDIT_RETENTION_DAYS", "365"))
                batch_size = int(os.environ.get("CATALOG_REPLAY_AUDIT_RETENTION_BATCH", "1000"))
            except (TypeError, ValueError):
                parser.error("Catalog replay audit retention settings must be integers")
            try:
                removed = db.execute("SELECT catalog.prune_replay_jobs(%s,%s)",
                                     (retention_days, batch_size)).fetchone()[0]
            except psycopg.errors.InvalidParameterValue:
                parser.error("Catalog replay audit retention settings are outside their bounds")
            print(json.dumps({"removed": removed, "retention_days": retention_days,
                              "batch_size": batch_size}))
        elif options.command == "place":
            print(add_place(db, options.name, options.alias))
        elif options.command == "policy":
            try:
                set_route_policy(db, options.origin, options.destination, options.minimum, options.maximum,
                                 options.buffer, environment=__import__("os").environ["SAFARHUB_ENV"])
            except ValueError as error:
                parser.error("Invalid route duration, buffer, or route: " + str(error))
        elif options.command == "subject":
            db.execute("INSERT INTO subjects VALUES (%s,%s) ON CONFLICT (subject_ref)"
                       " DO UPDATE SET state=excluded.state", (options.subject_ref, options.state))
        elif options.command == "cases":
            for row in db.execute("SELECT evidence_id,offer_index,reason,state,revision FROM review_cases ORDER BY evidence_id"):
                print(*row)
            for row in db.execute("""
                SELECT first.name,last.name FROM route_review_tasks task
                JOIN places first ON first.id=task.origin
                JOIN places last ON last.id=task.destination
                WHERE task.resolved_at IS NULL ORDER BY task.requested_at
            """):
                print("ROUTE_POLICY_MISSING", *row)
        else:
            evidence = raw_request("/evidence", [options.evidence_id])["evidence"]
            if not evidence:
                parser.error("Evidence has been withdrawn")
            offer = None
            if options.state == "RESOLVED":
                if (not options.origin or not options.destination
                        or (options.seats is not None and not 0 <= options.seats <= 12)):
                    parser.error("Provide a verified origin and destination")
                offer = Offer(options.origin, options.destination, options.when, options.seats,
                              0, len(evidence["text"]))
            if not decide_review(
                db, options.evidence_id, options.offer_index, options.revision, options.actor,
                options.reason, options.state, evidence=evidence,
                active_evidence=lambda: raw_request("/evidence", [options.evidence_id])["evidence"],
                environment=__import__("os").environ["SAFARHUB_ENV"], offer=offer,
            ):
                parser.error("Unknown case, inactive evidence, or stale revision")


if __name__ == "__main__":
    main()
