import os
from base64 import b64decode, b64encode
from pathlib import Path
from secrets import token_urlsafe
from tempfile import NamedTemporaryFile
from nacl.public import PrivateKey
from nacl.signing import SigningKey


SECRET_NAMES = (
    "postgres_admin", "rabbit_admin", "listener", "raw", "raw_app", "raw_migrator",
    "catalog", "catalog_app", "catalog_migrator", "catalog_search_token", "catalog_token", "telegram_identity",
    "telegram_ingest_token",
    "booking_app", "booking_migrator",
    "admin_app", "admin_migrator", "admin_operator_password", "admin_internal_token",
)


def local_environment():
    environment = os.environ.get("SAFARHUB_ENV", "dev")
    if environment not in {"dev", "test"}:
        raise ValueError("The local workspace supports SAFARHUB_ENV=dev or test")
    return environment


def bootstrap():
    environment = local_environment()
    directory = Path(".secrets") / environment
    directory.parent.mkdir(mode=0o700, exist_ok=True)
    directory.mkdir(mode=0o700, exist_ok=True)
    for name in SECRET_NAMES:
        write_secret(directory / name, token_urlsafe(32))
    key = PrivateKey.generate()
    private_path = directory / "raw_private_key"
    write_secret(private_path, b64encode(bytes(key)).decode())
    private_key = PrivateKey(b64decode(private_path.read_text(), validate=True))
    write_secret(directory / "raw_public_key", b64encode(bytes(private_key.public_key)).decode())
    admin_key_path = directory / "admin_signing_key"
    if not admin_key_path.exists():
        write_secret(admin_key_path, b64encode(bytes(SigningKey.generate())).decode())
    admin_key = SigningKey(b64decode(admin_key_path.read_text(), validate=True))
    write_secret(directory / "admin_public_key", b64encode(bytes(admin_key.verify_key)).decode())


def write_secret(destination, value):
    if destination.exists():
        if not destination.read_text().strip():
            raise RuntimeError(f"Empty secret file: {destination}")
        return
    # Host directories restrict access. Each mounted file is readable by its container UID.
    with NamedTemporaryFile(mode="w", dir=destination.parent) as temporary:
        temporary.write(value)
        temporary.flush()
        os.fchmod(temporary.fileno(), 0o644)
        try:
            os.link(temporary.name, destination)
        except FileExistsError:
            pass


def read_secret(name):
    return (Path("/run/secrets") / name).read_text().strip()


if __name__ == "__main__":
    bootstrap()
