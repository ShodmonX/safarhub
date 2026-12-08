import json
import re
from dataclasses import asdict, dataclass
from datetime import UTC, datetime

from nacl.encoding import HexEncoder
from nacl.signing import SigningKey, VerifyKey


def canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def match(pattern: str, value: str) -> bool:
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


SERVICE = r"[a-z][a-z0-9-]{0,62}"
COMMIT = r"[a-f0-9]{40}"
DIGEST = r"sha256:[a-f0-9]{64}"
IDENTIFIER = r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}"


@dataclass(frozen=True)
class Receipt:
    service: str
    test_commit_sha: str
    tree_sha: str
    image_digest: str
    contract_hash: str
    migration_revision: str
    test_deployment_id: str
    smoke_result: str
    completed_at: datetime

    def __post_init__(self):
        for pattern, value in (
            (SERVICE, self.service), (COMMIT, self.test_commit_sha), (COMMIT, self.tree_sha),
            (DIGEST, self.image_digest), (DIGEST, self.contract_hash),
            (IDENTIFIER, self.migration_revision), (IDENTIFIER, self.test_deployment_id),
        ):
            if not match(pattern, value):
                raise ValueError("invalid test receipt field")
        if self.smoke_result not in {"passed", "failed"}:
            raise ValueError("invalid smoke result")
        if not isinstance(self.completed_at, datetime) or self.completed_at.utcoffset() is None:
            raise ValueError("test receipt timestamp must include a timezone")

    def payload(self):
        return asdict(self) | {"completed_at": self.completed_at.astimezone(UTC).isoformat()}

    @classmethod
    def from_payload(cls, value):
        return cls(**(value | {"completed_at": datetime.fromisoformat(value["completed_at"])}))


def sign_receipt(receipt: Receipt, key: SigningKey) -> dict:
    fields = receipt.payload()
    signature = key.sign(b"safarhub-test-receipt-v1\n" + canonical(fields), encoder=HexEncoder).signature
    return {"receipt": fields, "signature": signature.decode("ascii")}


def verify_receipt(signed: dict, key: VerifyKey) -> Receipt:
    fields = signed["receipt"]
    signature = signed["signature"]
    if not match(r"[a-f0-9]{128}", signature):
        raise ValueError("invalid test receipt signature encoding")
    key.verify(b"safarhub-test-receipt-v1\n" + canonical(fields), bytes.fromhex(signature))
    return Receipt.from_payload(fields)
