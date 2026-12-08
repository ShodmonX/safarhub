import json
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import ValidationError


ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = json.loads((ROOT / "topology/v1.json").read_text())
ENVELOPE_SCHEMA = json.loads((ROOT / "schemas/v1/envelope.json").read_text())
PAYLOAD_SCHEMAS = {
    name: json.loads((ROOT / f"schemas/v1/events/{name}.json").read_text())
    for name in CONTRACTS
}
FORMAT_CHECKER = FormatChecker()
ENVELOPE = Draft202012Validator(ENVELOPE_SCHEMA, format_checker=FORMAT_CHECKER)
PAYLOADS = {
    name: Draft202012Validator(schema, format_checker=FORMAT_CHECKER)
    for name, schema in PAYLOAD_SCHEMAS.items()
}


def validate_event(event, *, environment, consumer_compatible=False):
    """Validate a produced event or project known fields for an older consumer."""
    if not isinstance(event, dict):
        raise ValueError("An event must be an object")
    if consumer_compatible:
        event = project_known_fields(event)
    try:
        ENVELOPE.validate(event)
        name = event["event_type"]
        contract = CONTRACTS.get(name)
        if contract is None:
            raise ValueError("Unknown event type")
        if event["environment"] != environment or event["producer"] != contract["producer"]:
            raise ValueError("Unexpected event environment or producer")
        if contract["authorization_revision_required"] and "source_authorization_revision" not in event:
            raise ValueError("Missing source authorization revision")
        PAYLOADS[name].validate(event["payload"])
    except ValidationError as error:
        # Validation messages from jsonschema can contain raw input values.
        field = ".".join(str(part) for part in error.absolute_path) or "object"
        raise ValueError(f"Event validation failed at {field} ({error.validator})") from None
    return event


def project_known_fields(event):
    known = {key: val for key, val in event.items() if key in ENVELOPE_SCHEMA["properties"]}
    schema = PAYLOAD_SCHEMAS.get(str(known.get("event_type")))
    payload = known.get("payload")
    if schema is not None and isinstance(payload, dict):
        known["payload"] = {key: val for key, val in payload.items() if key in schema["properties"]}
    return known
