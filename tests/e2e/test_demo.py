import json
from pathlib import Path


def test_demo_fixture_has_no_external_identifiers():
    fixture = json.loads(Path("fixtures/demo.json").read_text())
    assert fixture["text"] == "A → B, ertaga ertalab, 2 ta joy"
    assert set(fixture) == {"source_id", "subject_ref", "text"}
