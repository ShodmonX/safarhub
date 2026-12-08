from datetime import datetime
from os import environ
from pathlib import Path
from uuid import uuid4

import psycopg

from safarhub_catalog.catalog import add_place, process_evidence, search, withdraw
from safarhub_catalog.catalog import validate_route_policy
from safarhub_catalog.admin import seed_place
from safarhub_catalog.extract import Offer


NOW = datetime.fromisoformat("2026-11-19T14:00:00+05:00")


def test_route_policy_bounds_match_cli_and_owner_contract():
    assert validate_route_policy(45, 180, 15) == (45, 180, 15)
    for values in ((0, 180, 15), (181, 180, 15), (45, 10081, 15), (45, 180, 1441)):
        try:
            validate_route_policy(*values)
        except ValueError as error:
            assert str(error) == "invalid_route_bounds"
        else:
            raise AssertionError(f"invalid bounds accepted: {values}")


def test_place_alias_cannot_be_assigned_to_two_canonical_places():
    with psycopg.connect(host="postgres", dbname="safarhub", user="catalog_app",
                        password=Path("/run/secrets/catalog_app").read_text()) as db:
        try:
            suffix = uuid4().hex[:8]
            add_place(db, f"Origin {suffix}", f"Shared {suffix}")
            try:
                add_place(db, f"Destination {suffix}", f"Shared {suffix}")
            except ValueError as error:
                assert str(error) == "alias_conflict"
            else:
                raise AssertionError("ambiguous alias was accepted")
        finally:
            db.rollback()


def test_catalog_seed_skips_preexisting_ambiguous_alias_without_mutating_it():
    with psycopg.connect(host="postgres", dbname="safarhub", user="catalog_app",
                        password=Path("/run/secrets/catalog_app").read_text()) as db:
        try:
            suffix = uuid4().hex[:8]
            first, second = f"Existing One {suffix}", f"Existing Two {suffix}"
            alias = f"Ambiguous Seed {suffix}"
            first_id = add_place(db, first)
            second_id = add_place(db, second)
            db.execute("INSERT INTO place_aliases(alias,place_id) VALUES (%s,%s)", (alias.casefold(), first_id))
            db.execute("INSERT INTO place_aliases(alias,place_id) VALUES (%s,%s)", (alias.casefold(), second_id))

            assert seed_place(db, f"Seeded Canonical {suffix}", alias) is None
            assert db.execute("SELECT place_id FROM place_aliases WHERE alias=%s ORDER BY place_id",
                              (alias.casefold(),)).fetchall() == [(place_id,) for place_id in sorted((first_id, second_id))]
        finally:
            db.rollback()


def test_newer_message_edit_supersedes_only_open_successor_and_exact_replay_stays_decided():
    with psycopg.connect(host="postgres", dbname="safarhub", user="catalog_app",
                        password=Path("/run/secrets/catalog_app").read_text()) as db:
        old_id, new_id, source, subject = uuid4(), uuid4(), str(uuid4()), str(uuid4())
        message_id = "opaque-message-lineage"
        base = {"text": "unresolved route", "subject_ref": subject, "scope": source,
                "message_id": message_id, "timezone": "UTC", "authored_at": NOW.isoformat(),
                "received_at": NOW.isoformat(), "authorization_revision": 1}
        offer = Offer(None, None, None, None, 0, 16, True)
        try:
            process_evidence(db, old_id, {**base, "edit_revision": 0}, offers=[offer], environment="test")
            process_evidence(db, new_id, {**base, "edit_revision": 1}, offers=[offer], environment="test")
            assert db.execute("SELECT state,reason,revision FROM review_cases WHERE evidence_id=%s",
                              (old_id,)).fetchone() == ("SUPERSEDED", "SUPERSEDED_BY_EDIT", 2)
            assert db.execute("SELECT state,revision FROM review_cases WHERE evidence_id=%s",
                              (new_id,)).fetchone() == ("OPEN", 1)
            db.execute("UPDATE review_cases SET state='REJECTED',revision=revision+1 WHERE evidence_id=%s",
                       (new_id,))
            process_evidence(db, new_id, {**base, "edit_revision": 1}, offers=[offer], environment="test")
            assert db.execute("SELECT state,revision FROM review_cases WHERE evidence_id=%s",
                              (new_id,)).fetchone() == ("REJECTED", 2)
        finally:
            db.rollback()


def test_withdrawal_preserves_case_tombstone_for_stale_selection():
    with psycopg.connect(host="postgres", dbname="safarhub", user="catalog_app",
                        password=Path("/run/secrets/catalog_app").read_text()) as db:
        evidence_id = uuid4()
        try:
            db.execute("INSERT INTO review_cases(evidence_id,offer_index,reason) VALUES (%s,0,'UNRESOLVED_OFFER')",
                       (evidence_id,))
            withdraw(db, evidence_id)
            assert db.execute(
                "SELECT state,revision FROM review_cases WHERE evidence_id=%s AND offer_index=0",
                (evidence_id,),
            ).fetchone() == ("OPEN", 1)
        finally:
            db.rollback()


def test_reposts_keep_separate_grants_but_one_public_trip():
    with psycopg.connect(host="postgres", dbname="safarhub", user="catalog_app",
                        password=Path("/run/secrets/catalog_app").read_text()) as db:
        try:
            suffix = uuid4().hex[:8]
            add_place(db, f"A {suffix}")
            add_place(db, f"B {suffix}")
            subject, scope = str(uuid4()), str(uuid4())
            evidence = {"text": f"A {suffix} → B {suffix}, ertaga ertalab, 2 ta joy",
                        "subject_ref": subject, "scope": scope, "timezone": "Asia/Tashkent",
                        "authored_at": NOW.isoformat(), "received_at": NOW.isoformat()}
            first = str(uuid4())
            second = str(uuid4())
            process_evidence(db, first, evidence)
            process_evidence(db, second, evidence)
            result = search(db, f"A {suffix}", f"B {suffix}", now=NOW, allowed=lambda refs: set(refs))
            assert len(result) == 1
            assert result[0]["schedule"] == "INDETERMINATE"
            assert result[0]["seats"] == 2
            withdraw(db, first)
            assert len(search(db, f"A {suffix}", f"B {suffix}", now=NOW,
                              allowed=lambda refs: {second})) == 1
            withdraw(db, second)
            process_evidence(db, second, evidence)
            assert not search(db, f"A {suffix}", f"B {suffix}", now=NOW, allowed=lambda refs: set(refs))
        finally:
            db.rollback()
