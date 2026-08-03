"""Console state persistence and conservative startup upsert contracts."""

from __future__ import annotations

import asyncio
import importlib
import json
from dataclasses import replace
from pathlib import Path

import pytest

manager_module = importlib.import_module("plugins.discord-console.manager")
ConsoleManager = manager_module.ConsoleManager
ConsoleState = manager_module.ConsoleState
STATE_SCHEMA_VERSION = manager_module.STATE_SCHEMA_VERSION
layout_hash = manager_module.layout_hash
layouts_module = importlib.import_module("plugins.discord-console.layouts")
CONSOLE_LAYOUTS = layouts_module.CONSOLE_LAYOUTS


def _entry(console_type: str = "home", *, layout_digest: str = "old") -> ConsoleState:
    return ConsoleState(
        guild_id="1",
        channel_id="2",
        message_id="3",
        schema_version=STATE_SCHEMA_VERSION,
        layout_hash=layout_digest,
        console_type=console_type,
    )


@pytest.mark.parametrize(
    "contents",
    [None, "", "{not json", json.dumps({"schema_version": 999, "consoles": {}})],
)
def test_state_load_safely_handles_missing_empty_corrupt_and_unknown_schema(tmp_path, contents):
    path = tmp_path / "gateway" / "discord_console_state.json"
    if contents is not None:
        path.parent.mkdir(parents=True)
        path.write_text(contents, encoding="utf-8")

    manager = ConsoleManager(state_path=path)

    assert manager.load_state() == {}


def test_state_round_trip_is_complete_and_profile_aware(tmp_path, monkeypatch):
    monkeypatch.setattr(manager_module, "get_hermes_home", lambda: tmp_path)
    manager = ConsoleManager()
    states = {
        name: ConsoleState(
            guild_id=f"guild-{index}",
            channel_id=f"channel-{index}",
            message_id=f"message-{index}",
            schema_version=STATE_SCHEMA_VERSION,
            layout_hash=f"hash-{index}",
            console_type=name,
        )
        for index, name in enumerate(CONSOLE_LAYOUTS)
    }

    manager.write_state(states)

    assert manager.state_path == tmp_path / "gateway" / "discord_console_state.json"
    assert manager.load_state() == states


def test_state_write_uses_atomic_json_write(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(manager_module, "atomic_json_write", lambda *args, **kwargs: calls.append((args, kwargs)))
    manager = ConsoleManager(state_path=tmp_path / "state.json")

    manager.write_state({"home": _entry()})

    assert len(calls) == 1
    args, kwargs = calls[0]
    assert args[0] == tmp_path / "state.json"
    assert args[1]["schema_version"] == STATE_SCHEMA_VERSION
    assert args[1]["consoles"]["home"] == _entry().to_dict()
    assert kwargs == {"sort_keys": True}


def test_layout_hash_is_deterministic_and_covers_layout_changes():
    layout = CONSOLE_LAYOUTS["home"]

    assert layout_hash(layout) == layout_hash(layout)
    assert layout_hash(layout) != layout_hash(replace(layout, title="Changed"))
    assert layout_hash({"b": 2, "a": 1}) == layout_hash({"a": 1, "b": 2})


class Author:
    def __init__(self, author_id):
        self.id = author_id


class Message:
    def __init__(self, author_id="bot"):
        self.author = Author(author_id)


def test_existing_bot_message_is_edited_without_any_send_capability(tmp_path):
    edits = []

    async def fetch_message(guild_id, channel_id, message_id):
        assert (guild_id, channel_id, message_id) == ("1", "2", "3")
        return Message()

    async def edit_message(message, payload):
        edits.append((message, payload))

    manager = ConsoleManager(
        state_path=tmp_path / "state.json",
        bot_user_id="bot",
        fetch_message=fetch_message,
        edit_message=edit_message,
    )
    manager.write_state({"home": _entry()})

    results = asyncio.run(manager.upsert({"home": CONSOLE_LAYOUTS["home"]}, lambda name, layout: {"content": layout.title}))

    assert results["home"].status == "updated"
    assert edits[0][1] == {"content": "Home"}
    assert manager.load_state()["home"].layout_hash == layout_hash(CONSOLE_LAYOUTS["home"])
    assert not hasattr(manager, "send_message")


def test_matching_layout_is_noop_and_repeated_upsert_never_creates(tmp_path):
    edits = []

    async def fetch_message(*ids):
        return Message()

    async def edit_message(*args):
        edits.append(args)

    manager = ConsoleManager(
        state_path=tmp_path / "state.json", bot_user_id="bot",
        fetch_message=fetch_message, edit_message=edit_message,
    )
    current = replace(_entry(), layout_hash=layout_hash(CONSOLE_LAYOUTS["home"]))
    manager.write_state({"home": current})

    first = asyncio.run(manager.upsert({"home": CONSOLE_LAYOUTS["home"]}, lambda *_: {"content": "Home"}))
    second = asyncio.run(manager.upsert({"home": CONSOLE_LAYOUTS["home"]}, lambda *_: {"content": "Home"}))

    assert first["home"].status == second["home"].status == "unchanged"
    assert edits == []
    assert manager.load_state() == {"home": current}


def test_missing_message_is_stale_and_never_sent(tmp_path):
    async def fetch_message(*ids):
        return None

    async def edit_message(*args):
        raise AssertionError("missing messages must not be edited")

    manager = ConsoleManager(
        state_path=tmp_path / "state.json", bot_user_id="bot",
        fetch_message=fetch_message, edit_message=edit_message,
    )
    old = _entry()
    manager.write_state({"home": old})

    result = asyncio.run(manager.upsert({"home": CONSOLE_LAYOUTS["home"]}, lambda *_: {}))["home"]

    assert result.status == "stale"
    assert manager.load_state()["home"] == old


def test_wrong_author_fails_closed_and_preserves_state(tmp_path):
    async def fetch_message(*ids):
        return Message("someone-else")

    async def edit_message(*args):
        raise AssertionError("foreign messages must not be edited")

    manager = ConsoleManager(
        state_path=tmp_path / "state.json", bot_user_id="bot",
        fetch_message=fetch_message, edit_message=edit_message,
    )
    old = _entry()
    manager.write_state({"home": old})

    result = asyncio.run(manager.upsert({"home": CONSOLE_LAYOUTS["home"]}, lambda *_: {}))["home"]

    assert result.status == "stale"
    assert result.reason == "wrong-author"
    assert manager.load_state() == {"home": old}


def test_one_failure_is_isolated_and_preserves_failed_and_unrelated_old_state(tmp_path):
    edits = []

    async def fetch_message(guild_id, channel_id, message_id):
        if message_id == "bad-message":
            raise RuntimeError("network failed")
        return Message()

    async def edit_message(message, payload):
        edits.append(payload)

    manager = ConsoleManager(
        state_path=tmp_path / "state.json", bot_user_id="bot",
        fetch_message=fetch_message, edit_message=edit_message,
    )
    home = _entry("home")
    hermes = replace(_entry("hermes_ops"), message_id="bad-message")
    unrelated = replace(_entry("mac_ops"), message_id="untouched")
    manager.write_state({"home": home, "hermes_ops": hermes, "mac_ops": unrelated})

    results = asyncio.run(manager.upsert(
        {"home": CONSOLE_LAYOUTS["home"], "hermes_ops": CONSOLE_LAYOUTS["hermes_ops"]},
        lambda name, layout: {"content": layout.title},
    ))

    saved = manager.load_state()
    assert results["home"].status == "updated"
    assert results["hermes_ops"].status == "failed"
    assert saved["home"].layout_hash == layout_hash(CONSOLE_LAYOUTS["home"])
    assert saved["hermes_ops"] == hermes
    assert saved["mac_ops"] == unrelated
    assert edits == [{"content": "Home"}]


def test_no_state_is_stale_without_fetch_or_send(tmp_path):
    async def unexpected(*args):
        raise AssertionError("no capability should run without persisted identity")

    manager = ConsoleManager(
        state_path=tmp_path / "state.json", bot_user_id="bot",
        fetch_message=unexpected, edit_message=unexpected,
    )

    result = asyncio.run(manager.upsert({"home": CONSOLE_LAYOUTS["home"]}, lambda *_: {}))["home"]

    assert result.status == "stale"
    assert result.reason == "untracked"
    assert not manager.state_path.exists()
