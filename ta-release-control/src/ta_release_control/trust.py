import base64
import json
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Callable
from urllib.request import urlopen

from .test_receipts import match


ISSUER = "https://token.actions.githubusercontent.com"
JWKS_URL = ISSUER + "/.well-known/jwks"
GITHUB_ID = r"[1-9][0-9]{0,23}"


class TrustError(ValueError):
    pass


def github_keys() -> dict:
    with urlopen(JWKS_URL, timeout=10) as response:
        return json.loads(response.read(65536))


def _decode(encoded):
    if not match(r"[A-Za-z0-9_-]+", encoded):
        raise TrustError("invalid token encoding")
    return base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))


def _unique_pairs(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise TrustError("duplicate token field")
    return result


def _der(tag: int, data: bytes) -> bytes:
    length = len(data)
    if length < 128:
        return bytes([tag, length]) + data
    encoded_length = length.to_bytes((length.bit_length() + 7) // 8, "big")
    return bytes([tag, 128 + len(encoded_length)]) + encoded_length + data


def _integer(raw: bytes) -> bytes:
    return _der(2, b"\0" + raw if raw[0] >= 128 else raw)


def _verify_rs256(key, signed, signature):
    modulus = _decode(key["n"])
    exponent = _decode(key["e"])
    if int.from_bytes(modulus, "big").bit_length() < 2048 or len(modulus) > 1024:
        raise TrustError("invalid GitHub RSA key")
    rsa = _der(48, _integer(modulus) + _integer(exponent))
    rsa_algorithm_identifier = bytes.fromhex("300d06092a864886f70d0101010500")
    spki = _der(48, rsa_algorithm_identifier + _der(3, b"\0" + rsa))
    with TemporaryDirectory() as directory:
        public_key = Path(directory, "key.der")
        signature_file = Path(directory, "signature")
        public_key.write_bytes(spki)
        signature_file.write_bytes(signature)
        result = subprocess.run(
            ["openssl", "dgst", "-sha256", "-keyform", "DER", "-verify", public_key,
             "-signature", signature_file], input=signed, capture_output=True, timeout=5,
        )
    if result.returncode != 0:
        raise TrustError("invalid GitHub token signature")


@dataclass(frozen=True)
class Approval:
    actor_id: str
    run_id: str


@dataclass(frozen=True)
class GitHubTrust:
    audience: str
    repository_id: str
    workflow_ref: str
    workflow_sha: str
    actor_ids: frozenset[str]
    key_source: Callable[[], dict] = github_keys

    def verify(self, token: str, now: datetime) -> Approval:
        if not isinstance(token, str) or len(token) > 16384:
            raise TrustError("invalid GitHub token")
        try:
            header_text, claims_text, signature_text = token.split(".")
            header = json.loads(_decode(header_text), object_pairs_hook=_unique_pairs)
            if header.get("alg") != "RS256" or not match(r"[A-Za-z0-9_-]{1,128}", header.get("kid")):
                raise TrustError("unsupported GitHub token signing key")
            if "crit" in header or "b64" in header:
                raise TrustError("unsupported GitHub token header extension")
            keys = [key for key in self.key_source()["keys"] if key.get("kid") == header["kid"]]
            if len(keys) != 1 or keys[0].get("kty") != "RSA" or keys[0].get("alg", "RS256") != "RS256":
                raise TrustError("untrusted GitHub token signing key")
            if keys[0].get("use", "sig") != "sig":
                raise TrustError("untrusted GitHub signing key purpose")
            _verify_rs256(keys[0], f"{header_text}.{claims_text}".encode("ascii"), _decode(signature_text))
            claims = json.loads(_decode(claims_text), object_pairs_hook=_unique_pairs)
            required = {
                "iss": ISSUER, "aud": self.audience, "repository_id": self.repository_id,
                "ref": "refs/heads/main", "ref_protected": "true", "workflow_ref": self.workflow_ref,
                "workflow_sha": self.workflow_sha, "event_name": "workflow_dispatch", "run_attempt": "1",
            }
            if any(claims.get(name) != expected for name, expected in required.items()):
                raise TrustError("GitHub token does not match release trust policy")
            if type(claims["exp"]) is not int or type(claims["nbf"]) is not int:
                raise TrustError("invalid GitHub token validity window")
            if not claims["nbf"] <= now.timestamp() < claims["exp"]:
                raise TrustError("GitHub token is outside its validity window")
            actor_id, run_id = claims.get("actor_id"), claims.get("run_id")
            if not match(GITHUB_ID, actor_id) or actor_id not in self.actor_ids or not match(GITHUB_ID, run_id):
                raise TrustError("GitHub actor or run is unauthorized")
            return Approval(actor_id, run_id)
        except TrustError:
            raise
        except (AttributeError, KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as exc:
            raise TrustError("GitHub token could not be verified") from exc
