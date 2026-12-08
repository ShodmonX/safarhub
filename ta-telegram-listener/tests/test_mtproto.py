from datetime import datetime, timezone
from types import SimpleNamespace

from safarhub_telegram_listener.mtproto import (acknowledge_heartbeat_counts, edit_revision,
                                                heartbeat_snapshot, invalidation, latest_match,
                                                observation)


def update(text="Toshkent → Buxoro, ertaga", *, group=-100123, sender=123, edit=None, forward=None):
    at = datetime(2026, 11, 19, 4, tzinfo=timezone.utc)
    message = SimpleNamespace(id=99, date=at, edit_date=edit, raw_text=text, fwd_from=forward)
    return SimpleNamespace(chat_id=group, sender_id=sender, is_group=True, message=message)


def test_plain_group_text_is_captured_without_username_or_command():
    message = observation(update(), {-100123})
    assert message["chat_id"] == -100123
    assert message["message_id"] == 99
    assert message["edit_revision"] == 0
    assert message["text"].startswith("Toshkent")
    assert observation(update("No trip in this conversation"), {-100123})["text"].startswith("No trip")


def test_only_configured_groups_and_text_with_an_identifiable_sender():
    for event in (update(group=-100999), update(sender=None), update(sender=-111),
                  update(text=" "), update(forward=object())):
        assert observation(event, {-100123}) is None


def test_optional_mention_mode_and_edit_identity():
    edit = datetime(2026, 11, 19, 7, tzinfo=timezone.utc)
    event = update(edit=edit)
    assert observation(event, {-100123}, mention_only=True) is None
    accepted = observation(event, {-100123}, mention_only=True, explicitly_mentioned=True)
    assert accepted["message_id"] == 99
    assert accepted["edit_revision"] == int(edit.timestamp())


def test_successful_heartbeat_subtracts_only_its_snapshot_and_preserves_exact_match_time():
    chat_id = -100123
    matched = "2026-11-22T10:15:02.123456+00:00"
    counts = {chat_id: 4}
    match_times = {chat_id: matched}

    sent = heartbeat_snapshot(counts, match_times)
    counts[chat_id] += 3
    match_times[chat_id] = "2026-11-22T10:15:03.123456+00:00"
    acknowledge_heartbeat_counts(counts, sent["event_counts"])

    assert sent["event_counts"][chat_id] == 4
    assert sent["last_matched_at"][chat_id] == matched
    assert counts[chat_id] == 3
    assert match_times[chat_id] == "2026-11-22T10:15:03.123456+00:00"


def test_authenticated_empty_or_excluded_edit_emits_only_invalidation_metadata():
    edit = datetime(2026, 11, 19, 7, tzinfo=timezone.utc)
    empty = update("", edit=edit)
    result = invalidation(empty, {-100123})
    assert result == {"chat_id": -100123, "user_id": 123, "message_id": 99,
                      "edit_revision": int(edit.timestamp())}
    assert "text" not in result

    mention_removed = update("A to B", edit=edit)
    assert invalidation(mention_removed, {-100123}, mention_only=True) == result
    assert invalidation(update("A to B"), {-100123}) is None
    assert invalidation(update("", edit=edit, forward=object()), {-100123}) is None


def test_edit_revision_uses_telegram_pts_and_match_time_never_moves_backwards():
    edit = datetime(2026, 11, 19, 7, tzinfo=timezone.utc)
    first = update(edit=edit)
    first.original_update = SimpleNamespace(pts=88)
    later = update(edit=edit)
    later.original_update = SimpleNamespace(pts=91)

    assert edit_revision(later) > edit_revision(first) > int(edit.timestamp())
    accepted = observation(later, {-100123})
    excluded_edit = invalidation(later, {-100123}, mention_only=True)
    assert accepted["edit_revision"] == excluded_edit["edit_revision"]
    times = {}
    latest_match(times, -100123, datetime(2026, 11, 19, 7, 0, 2, tzinfo=timezone.utc))
    latest_match(times, -100123, datetime(2026, 11, 19, 7, 0, 1, tzinfo=timezone.utc))
    assert times[-100123] == "2026-11-19T07:00:02+00:00"
