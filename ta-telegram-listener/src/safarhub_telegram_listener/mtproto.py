"""Read live messages from approved groups using a Telegram user session."""
import argparse
import asyncio
import logging
import os
import signal
from datetime import datetime
from getpass import getpass
from pathlib import Path

from safarhub_contracts.internal_http import post, secret


LOGGER = logging.getLogger(__name__)
READY = Path("/tmp/safarhub-mtproto-ready")
SESSION = "/var/lib/safarhub-telegram/user"


def heartbeat_snapshot(event_counts, last_matched_at):
    return {"event_counts": dict(event_counts), "last_matched_at": dict(last_matched_at)}


def acknowledge_heartbeat_counts(event_counts, sent_counts):
    for chat_id, sent_count in sent_counts.items():
        event_counts[chat_id] = max(0, event_counts.get(chat_id, 0) - sent_count)


def edit_revision(event):
    message = event.message
    if not message.edit_date:
        return 0
    seconds = int(message.edit_date.timestamp())
    pts = getattr(getattr(event, "original_update", None), "pts", None)
    if type(pts) is int and pts >= 0:
        # Preserve the second-level timestamp ordering across restarts; use PTS to
        # order multiple Telegram edits that share the same edit_date second.
        return seconds * 1_000_000 + pts
    return seconds


def latest_match(last_matched_at, chat_id, matched_at):
    previous = last_matched_at.get(chat_id)
    if previous is None or datetime.fromisoformat(previous) < matched_at:
        last_matched_at[chat_id] = matched_at.isoformat()


def observation(event, groups, *, mention_only=False, explicitly_mentioned=False):
    if not event.is_group or event.chat_id not in groups:
        return None
    if mention_only and not explicitly_mentioned:
        return None
    message = event.message
    if message.fwd_from is not None or type(event.sender_id) is not int or event.sender_id <= 0:
        return None
    text = message.raw_text
    if not text or not text.strip() or len(text.encode("utf-8")) > 16384:
        return None
    return {
        "chat_id": event.chat_id,
        "user_id": event.sender_id,
        "message_id": message.id,
        "authored_at": message.date.isoformat(),
        "edit_revision": edit_revision(event),
        "text": text,
    }


def invalidation(event, groups, *, mention_only=False, explicitly_mentioned=False):
    """Return metadata for an authenticated edit that removes an accepted payload."""
    if not event.is_group or event.chat_id not in groups or not event.message.edit_date:
        return None
    if event.message.fwd_from is not None or type(event.sender_id) is not int or event.sender_id <= 0:
        return None
    text = event.message.raw_text
    if text and text.strip() and (not mention_only or explicitly_mentioned):
        return None
    return {"chat_id": event.chat_id, "user_id": event.sender_id,
            "message_id": event.message.id,
            "edit_revision": edit_revision(event)}


def group_ids():
    ids = {int(value) for value in os.environ.get("TELEGRAM_GROUP_CHAT_IDS", "").split(",") if value.strip()}
    if not ids or any(group >= 0 for group in ids):
        raise ValueError("Set TELEGRAM_GROUP_CHAT_IDS to the approved numeric group IDs")
    return ids


async def deliver(payload, token, path="/mtproto/message"):
    delay = 1
    while True:
        try:
            return await asyncio.to_thread(post, "http://raw-api:8080", path, payload, token)
        except PermissionError:
            raise RuntimeError("Raw ingress service rejected the listener credential") from None
        except OSError:
            LOGGER.warning("Raw ingress unavailable, retrying the pending update")
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)


async def run(command):
    from telethon import TelegramClient, events
    from telethon.tl.types import MessageEntityMention, MessageEntityMentionName

    if command == "listen":
        groups = group_ids()
        if not os.environ.get("TELEGRAM_SOURCE_PERMISSION_REF", "").strip():
            raise ValueError("Set the Telegram source permission reference")
        token = secret("telegram_ingest_token")
    api_id = int(os.environ.get("TELEGRAM_API_ID", "0"))
    api_hash = secret("telegram_api_hash")
    if api_id <= 0 or len(api_hash) != 32 or any(char not in "0123456789abcdefABCDEF" for char in api_hash):
        raise ValueError("Set TELEGRAM_API_ID and the Telegram API hash file")
    os.umask(0o077)
    client = TelegramClient(SESSION, api_id, api_hash, sequential_updates=True, receive_updates=False)
    client.session.save_entities = False
    try:
        if command == "login":
            await client.connect()
            if not await client.is_user_authorized():
                phone = input("Telegram user phone number: ").strip()
                if not phone.removeprefix("+").isdigit():
                    raise ValueError("Enter the Telegram user phone number")
                await client.start(phone=phone, code_callback=lambda: getpass("Telegram login code: "))
            account = await client.get_me()
            if not account or account.bot:
                raise ValueError("The Telegram session must belong to a user account")
            print("Telegram user session saved in the Docker volume.")
            return

        await client.connect()
        account = await client.get_me()
        if not account or account.bot:
            raise ValueError("Create the Telegram user session with make telegram-login")
        available = set()
        async for dialog in client.iter_dialogs():
            if dialog.is_group and dialog.id in groups:
                available.add(dialog.id)
                if available == groups:
                    break
        if available != groups:
            raise ValueError("At least one approved group is unavailable to the current user session")

        mention_only = os.environ.get("TELEGRAM_MENTION_ONLY", "0") == "1"
        username = f"@{account.username.casefold()}" if account.username else None
        failed = None
        event_counts = {chat_id: 0 for chat_id in groups}
        last_matched_at = {}

        async def on_message(event):
            nonlocal failed
            mentioned = mention_only and any(
                (isinstance(entity, MessageEntityMentionName) and entity.user_id == account.id) or
                (isinstance(entity, MessageEntityMention) and text.casefold() == username)
                for entity, text in event.message.get_entities_text()
            )
            payload = observation(event, groups, mention_only=mention_only, explicitly_mentioned=mentioned)
            if payload is not None:
                matched_at = event.message.edit_date or event.message.date
                latest_match(last_matched_at, payload["chat_id"], matched_at)
            if payload is None:
                invalidation_payload = invalidation(event, groups, mention_only=mention_only,
                                                    explicitly_mentioned=mentioned)
                if invalidation_payload is not None:
                    try:
                        await deliver(invalidation_payload, token, "/mtproto/invalidate")
                    except (ValueError, RuntimeError) as error:
                        failed = type(error).__name__
                        asyncio.create_task(client.disconnect())
                return
            try:
                response = await deliver(payload, token)
                if response and response.get("reference"):
                    event_counts[payload["chat_id"]] += 1
            except (ValueError, RuntimeError) as error:
                failed = type(error).__name__
                # Disconnect from outside this update task so Telethon can finish cancelling it.
                asyncio.create_task(client.disconnect())

        async def heartbeat():
            while client.is_connected():
                READY.touch()
                snapshot = heartbeat_snapshot(event_counts, last_matched_at)
                try:
                    await asyncio.to_thread(post, "http://raw-api:8080", "/mtproto/heartbeat",
                                             {"chat_ids": sorted(groups), **snapshot}, token)
                    acknowledge_heartbeat_counts(event_counts, snapshot["event_counts"])
                except (OSError, ValueError, PermissionError):
                    LOGGER.warning("Listener heartbeat could not reach raw ingress")
                await asyncio.sleep(10)

        client.add_event_handler(on_message, events.NewMessage(chats=groups))
        client.add_event_handler(on_message, events.MessageEdited(chats=groups))
        await client.set_receive_updates(True)
        loop = asyncio.get_running_loop()
        loop.add_signal_handler(signal.SIGTERM, lambda: asyncio.create_task(client.disconnect()))
        tick = asyncio.create_task(heartbeat())
        try:
            LOGGER.info("Telegram user listener ready for %d approved group(s)", len(groups))
            await client.run_until_disconnected()
        finally:
            tick.cancel()
            READY.unlink(missing_ok=True)
        if failed:
            raise RuntimeError(f"Raw ingress stopped ({failed})")
    finally:
        await client.disconnect()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("login", "listen"))
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger("telethon").setLevel(logging.WARNING)
    args = parser.parse_args()
    try:
        asyncio.run(run(args.command))
    except (OSError, ValueError, RuntimeError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
