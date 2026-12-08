"""Record the group's existing member permissions outside Telegram."""
import argparse
import json
import sys
from datetime import datetime, timezone
from hmac import digest
from os import environ
from uuid import UUID

from safarhub_contracts.internal_http import secret
from safarhub_contracts.admin_fence import lock_subject

from .authorization import retire_expired_authorization, revoke


def approved_chats():
    return {int(value) for value in environ.get("TELEGRAM_GROUP_CHAT_IDS", "").split(",") if value.strip()}


def configured_ref(name):
    value = environ.get(name, "").strip()
    return value if value and len(value) <= 200 else None


def source_proof():
    value = configured_ref("TELEGRAM_SOURCE_PERMISSION_REF")
    return f"telegram:{value}" if value else None


def opaque(kind, identifier):
    if type(identifier) is not int:
        raise ValueError("Telegram identifiers must be integers")
    return UUID(bytes=digest(secret("telegram_identity").encode(),
                             f"{kind}:{identifier}".encode(), "sha256")[:16], version=4)


def scope(chat_id, user_id):
    if type(chat_id) is not int or chat_id >= 0 or type(user_id) is not int or user_id <= 0:
        raise ValueError("Expected a Telegram group ID and member ID")
    if chat_id not in approved_chats():
        raise PermissionError("Group is outside the configured scope")
    return opaque("chat", chat_id), opaque("subject", user_id)


def grant(db, chat_id, user_id, *, ai_allowed=False):
    source, subject = scope(chat_id, user_id)
    environment = environ["SAFARHUB_ENV"]
    if type(ai_allowed) is not bool:
        raise ValueError("AI permission must be a boolean")
    proof = source_proof()
    ai_proof = configured_ref("TELEGRAM_AI_PERMISSION_REF") if ai_allowed else None
    if not proof or (ai_allowed and not ai_proof):
        raise PermissionError("Configure the permission reference for each authorized purpose")
    purposes = ["COLLECT", "PUBLISH"] + (["AI_PROCESS"] if ai_allowed else [])
    with db.transaction():
        db.execute("SET LOCAL lock_timeout='2s'")
        lock_subject(db, environment, str(source), str(subject))
        current = db.execute("SELECT revision,expires_at,revoked_at FROM source_authorizations "
                             "WHERE source_id=%s AND subject_ref=%s AND environment=%s FOR UPDATE",
                             (source, subject, environment)).fetchone()
        if current and current[2] is None and current[1] is not None and current[1] <= datetime.now(timezone.utc):
            retire_expired_authorization(db, source, subject, expected_revision=current[0],
                                         at=datetime.now(timezone.utc), environment=environment)
        db.execute("""
            INSERT INTO source_authorizations
                (source_id,subject_ref,environment,revision,effective_at,collection_epoch,purposes,proof_ref,ai_proof_ref)
            VALUES (%s,%s,%s,1,now(),now(),%s,%s,%s)
            ON CONFLICT (source_id,subject_ref,environment) DO UPDATE
            SET purposes=excluded.purposes, proof_ref=excluded.proof_ref, ai_proof_ref=excluded.ai_proof_ref,
                collection_epoch=CASE WHEN source_authorizations.revoked_at IS NOT NULL
                  OR source_authorizations.expires_at IS NOT NULL
                  OR source_authorizations.proof_ref<>excluded.proof_ref
                  OR NOT ('PUBLISH'=ANY(source_authorizations.purposes))
                  THEN now() ELSE source_authorizations.collection_epoch END,
                revoked_at=NULL, expires_at=NULL, effective_at=now(), revision=source_authorizations.revision+1
            WHERE source_authorizations.revoked_at IS NOT NULL
                OR source_authorizations.purposes<>excluded.purposes
                OR source_authorizations.proof_ref<>excluded.proof_ref
                OR source_authorizations.ai_proof_ref IS DISTINCT FROM excluded.ai_proof_ref
                OR source_authorizations.expires_at IS NOT NULL
            """, (source, subject, environment, purposes, proof, ai_proof))


def withdraw(db, chat_id, user_id):
    # Operators can erase a member's evidence even after closing the whole source.
    if type(chat_id) is not int or chat_id >= 0 or type(user_id) is not int or user_id <= 0:
        raise ValueError("Expected a Telegram group ID and member ID")
    revoke(db, opaque("chat", chat_id), opaque("subject", user_id),
           at=datetime.now(timezone.utc), environment=environ["SAFARHUB_ENV"])


def main():
    from .api import connect

    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("grant")
    one.add_argument("chat_id", type=int)
    one.add_argument("user_id", type=int)
    one.add_argument("--ai", action="store_true")
    batch = commands.add_parser("import")
    batch.add_argument("chat_id", type=int)
    remove = commands.add_parser("withdraw")
    remove.add_argument("chat_id", type=int)
    remove.add_argument("user_id", type=int)
    args = parser.parse_args()

    try:
        with connect() as db:
            if args.command == "grant":
                grant(db, args.chat_id, args.user_id, ai_allowed=args.ai)
            elif args.command == "withdraw":
                withdraw(db, args.chat_id, args.user_id)
            else:
                members = json.load(sys.stdin)
                if not isinstance(members, list) or not members:
                    raise ValueError("Expected a nonempty JSON list of permission records")
                validated_members = []
                for member in members:
                    if not isinstance(member, dict) or set(member) != {"user_id", "ai"}:
                        raise ValueError("Each record requires user_id and ai")
                    if type(member["user_id"]) is not int or type(member["ai"]) is not bool:
                        raise ValueError("Each record requires an integer user_id and boolean ai")
                    validated_members.append(member)
                for member in sorted(validated_members,
                                     key=lambda record: str(opaque("subject", record["user_id"]))):
                    grant(db, args.chat_id, member["user_id"], ai_allowed=member["ai"])
    except (ValueError, PermissionError) as error:
        parser.error(str(error))
    print("Telegram scope permissions updated")


if __name__ == "__main__":
    main()
