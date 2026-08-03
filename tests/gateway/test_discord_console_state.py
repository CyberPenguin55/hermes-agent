"""Console state persistence and conservative startup upsert contracts."""

from __future__ import annotations

import asyncio
import importlib
import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest

manager_module = importlib.import_module("plugins.discord-console.manager")
ConsoleManager = manager_module.ConsoleManager
ConsoleState = manager_module.ConsoleState
RenderedConsole = manager_module.RenderedConsole
STATE_SCHEMA_VERSION = manager_module.STATE_SCHEMA_VERSION
layout_hash = manager_module.layout_hash
render_hash = manager_module.render_hash
layouts_module = importlib.import_module("plugins.discord-console.layouts")
CONSOLE_LAYOUTS = layouts_module.CONSOLE_LAYOUTS


def test_static_console_modules_do_not_import_real_discord_actions():
    """Gateway fallback imports must not require discord.ui.Modal."""

    assert "plugins.discord-console.actions" not in sys.modules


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


@pytest.mark.parametrize("location", ["top", "entry"])
def test_state_schema_version_rejects_bool(tmp_path, location):
    path = tmp_path / "state.json"
    payload = {
        "schema_version": STATE_SCHEMA_VERSION,
        "consoles": {"home": _entry().to_dict()},
    }
    if location == "top":
        payload["schema_version"] = True
    else:
        payload["consoles"]["home"]["schema_version"] = True
    path.write_text(json.dumps(payload), encoding="utf-8")

    assert ConsoleManager(state_path=path).load_state() == {}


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


def test_render_hash_covers_layout_and_canonical_json_render_context():
    layout = CONSOLE_LAYOUTS["home"]
    context = {"nav_urls": {"hermes_ops": "https://one"}, "renderer_schema": 2}

    assert render_hash(layout, context) == render_hash(
        layout, {"renderer_schema": 2, "nav_urls": {"hermes_ops": "https://one"}}
    )
    assert render_hash(layout, context) != render_hash(
        layout, {"nav_urls": {"hermes_ops": "https://two"}, "renderer_schema": 2}
    )
    assert render_hash(layout, context) != render_hash(
        replace(layout, title="Changed"), context
    )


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

    results = asyncio.run(manager.upsert(
        {"home": CONSOLE_LAYOUTS["home"]},
        lambda name, layout: RenderedConsole(
            payload={"content": layout.title}, fingerprint={"renderer_schema": 1}
        ),
    ))

    assert results["home"].status == "updated"
    assert edits[0][1] == {"content": "Home"}
    assert manager.load_state()["home"].layout_hash == render_hash(
        CONSOLE_LAYOUTS["home"], {"renderer_schema": 1}
    )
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
    current = replace(
        _entry(),
        layout_hash=render_hash(CONSOLE_LAYOUTS["home"], {"renderer_schema": 1}),
    )
    manager.write_state({"home": current})

    render = lambda *_: RenderedConsole(
        payload={"content": "Home"}, fingerprint={"renderer_schema": 1}
    )
    first = asyncio.run(manager.upsert({"home": CONSOLE_LAYOUTS["home"]}, render))
    second = asyncio.run(manager.upsert({"home": CONSOLE_LAYOUTS["home"]}, render))

    assert first["home"].status == second["home"].status == "unchanged"
    assert edits == []
    assert manager.load_state() == {"home": current}


def test_same_layout_changed_render_context_edits_and_only_complete_match_noops(tmp_path):
    edits = []
    nav_urls = {"hermes_ops": "https://discord.test/old"}

    async def fetch_message(*ids):
        return Message()

    async def edit_message(message, payload):
        edits.append(payload)

    def render(name, layout):
        return RenderedConsole(
            payload={"content": layout.title, "nav_urls": dict(nav_urls)},
            fingerprint={"nav_urls": dict(nav_urls), "renderer_schema": 3},
        )

    manager = ConsoleManager(
        state_path=tmp_path / "state.json", bot_user_id="bot",
        fetch_message=fetch_message, edit_message=edit_message,
    )
    old_hash = render_hash(CONSOLE_LAYOUTS["home"], {
        "nav_urls": dict(nav_urls), "renderer_schema": 3,
    })
    manager.write_state({"home": replace(_entry(), layout_hash=old_hash)})

    same = asyncio.run(manager.upsert({"home": CONSOLE_LAYOUTS["home"]}, render))
    nav_urls["hermes_ops"] = "https://discord.test/new"
    changed = asyncio.run(manager.upsert({"home": CONSOLE_LAYOUTS["home"]}, render))
    repeated = asyncio.run(manager.upsert({"home": CONSOLE_LAYOUTS["home"]}, render))

    new_hash = render_hash(CONSOLE_LAYOUTS["home"], {
        "nav_urls": dict(nav_urls), "renderer_schema": 3,
    })
    assert same["home"].status == "unchanged"
    assert changed["home"].status == "updated"
    assert repeated["home"].status == "unchanged"
    assert edits == [{
        "content": "Home", "nav_urls": {"hermes_ops": "https://discord.test/new"},
    }]
    assert manager.load_state()["home"].layout_hash == new_hash


def test_plain_render_payload_is_rejected_and_isolated_even_when_context_changes(tmp_path):
    edits = []

    async def fetch_message(*ids):
        return Message()

    async def edit_message(message, payload):
        edits.append(payload)

    def render(name, layout):
        if name == "home":
            # The changed context is visible only in this payload. Accepting a
            # plain payload would silently reduce change detection to layout-only.
            return {"content": layout.title, "context": "changed"}
        return RenderedConsole(
            payload={"content": layout.title},
            fingerprint={"renderer_schema": 1},
        )

    manager = ConsoleManager(
        state_path=tmp_path / "state.json", bot_user_id="bot",
        fetch_message=fetch_message, edit_message=edit_message,
    )
    home = replace(_entry("home"), layout_hash=layout_hash(CONSOLE_LAYOUTS["home"]))
    hermes = _entry("hermes_ops")
    manager.write_state({"home": home, "hermes_ops": hermes})

    results = asyncio.run(manager.upsert(
        {"home": CONSOLE_LAYOUTS["home"], "hermes_ops": CONSOLE_LAYOUTS["hermes_ops"]},
        render,
    ))

    saved = manager.load_state()
    assert results["home"] == manager_module.UpsertResult("failed", "invalid-render-result")
    assert results["hermes_ops"].status == "updated"
    assert saved["home"] == home
    assert saved["hermes_ops"].layout_hash == render_hash(
        CONSOLE_LAYOUTS["hermes_ops"], {"renderer_schema": 1}
    )
    assert edits == [{"content": "Hermes 运维"}]


@pytest.mark.parametrize("failure", ["renderer", "fingerprint"])
def test_render_and_fingerprint_failures_are_isolated_and_preserve_old_state(tmp_path, failure):
    edits = []

    async def fetch_message(*ids):
        return Message()

    async def edit_message(message, payload):
        edits.append(payload)

    def render(name, layout):
        if name == "home":
            if failure == "renderer":
                raise RuntimeError("render failed")
            return RenderedConsole(payload={"content": "Home"}, fingerprint=object())
        return RenderedConsole(
            payload={"content": layout.title},
            fingerprint={"renderer_schema": 1},
        )

    manager = ConsoleManager(
        state_path=tmp_path / "state.json", bot_user_id="bot",
        fetch_message=fetch_message, edit_message=edit_message,
    )
    home = _entry("home")
    hermes = _entry("hermes_ops")
    manager.write_state({"home": home, "hermes_ops": hermes})

    results = asyncio.run(manager.upsert(
        {"home": CONSOLE_LAYOUTS["home"], "hermes_ops": CONSOLE_LAYOUTS["hermes_ops"]},
        render,
    ))

    saved = manager.load_state()
    assert results["home"] == manager_module.UpsertResult("failed", f"{failure}-failed")
    assert results["hermes_ops"].status == "updated"
    assert saved["home"] == home
    assert saved["hermes_ops"].layout_hash == render_hash(
        CONSOLE_LAYOUTS["hermes_ops"], {"renderer_schema": 1}
    )
    assert edits == [{"content": "Hermes 运维"}]


def test_edit_failure_does_not_persist_new_render_hash(tmp_path):
    async def fetch_message(*ids):
        return Message()

    async def edit_message(message, payload):
        raise RuntimeError("edit failed")

    manager = ConsoleManager(
        state_path=tmp_path / "state.json", bot_user_id="bot",
        fetch_message=fetch_message, edit_message=edit_message,
    )
    old = _entry()
    manager.write_state({"home": old})

    result = asyncio.run(manager.upsert(
        {"home": CONSOLE_LAYOUTS["home"]},
        lambda *_: RenderedConsole(
            payload={"content": "Home"},
            fingerprint={"renderer_schema": 2},
        ),
    ))["home"]

    assert result == manager_module.UpsertResult("failed", "edit-failed")
    assert manager.load_state()["home"] == old


def test_concurrent_managers_merge_successful_hash_updates(tmp_path):
    path = tmp_path / "state.json"
    initial = {"home": _entry("home"), "hermes_ops": _entry("hermes_ops")}
    ConsoleManager(state_path=path).write_state(initial)
    both_edits_started = asyncio.Event()
    release_edits = asyncio.Event()
    edit_count = 0

    async def fetch_message(*ids):
        return Message()

    async def edit_message(message, payload):
        nonlocal edit_count
        edit_count += 1
        if edit_count == 2:
            both_edits_started.set()
        await release_edits.wait()

    managers = [
        ConsoleManager(
            state_path=path,
            bot_user_id="bot",
            fetch_message=fetch_message,
            edit_message=edit_message,
        )
        for _ in range(2)
    ]

    async def run_concurrently():
        tasks = [
            asyncio.create_task(managers[0].upsert(
                {"home": CONSOLE_LAYOUTS["home"]},
                lambda *_: RenderedConsole(payload="home", fingerprint={"revision": 1}),
            )),
            asyncio.create_task(managers[1].upsert(
                {"hermes_ops": CONSOLE_LAYOUTS["hermes_ops"]},
                lambda *_: RenderedConsole(payload="ops", fingerprint={"revision": 2}),
            )),
        ]
        await asyncio.wait_for(both_edits_started.wait(), timeout=1)
        release_edits.set()
        return await asyncio.gather(*tasks)

    results = asyncio.run(run_concurrently())
    saved = ConsoleManager(state_path=path).load_state()

    assert results[0]["home"].status == "updated"
    assert results[1]["hermes_ops"].status == "updated"
    assert saved["home"].layout_hash == render_hash(
        CONSOLE_LAYOUTS["home"], {"revision": 1}
    )
    assert saved["hermes_ops"].layout_hash == render_hash(
        CONSOLE_LAYOUTS["hermes_ops"], {"revision": 2}
    )


def test_concurrent_identity_change_wins_over_completed_network_edit(tmp_path):
    path = tmp_path / "state.json"
    old = _entry("home")
    manager = ConsoleManager(state_path=path)
    manager.write_state({"home": old})
    edit_started = asyncio.Event()
    release_edit = asyncio.Event()

    async def fetch_message(*ids):
        return Message()

    async def edit_message(message, payload):
        edit_started.set()
        await release_edit.wait()

    updater = ConsoleManager(
        state_path=path,
        bot_user_id="bot",
        fetch_message=fetch_message,
        edit_message=edit_message,
    )
    replacement = replace(old, message_id="replacement", layout_hash="newer-state")

    async def race_identity_change():
        task = asyncio.create_task(updater.upsert(
            {"home": CONSOLE_LAYOUTS["home"]},
            lambda *_: RenderedConsole(payload="home", fingerprint={"revision": 1}),
        ))
        await asyncio.wait_for(edit_started.wait(), timeout=1)
        manager.update_state(lambda states: {**states, "home": replacement})
        release_edit.set()
        return await task

    result = asyncio.run(race_identity_change())["home"]

    assert result == manager_module.UpsertResult("conflict", "identity-changed")
    assert manager.load_state()["home"] == replacement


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
        lambda name, layout: RenderedConsole(
            payload={"content": layout.title}, fingerprint={"renderer_schema": 1}
        ),
    ))

    saved = manager.load_state()
    assert results["home"].status == "updated"
    assert results["hermes_ops"].status == "failed"
    assert saved["home"].layout_hash == render_hash(
        CONSOLE_LAYOUTS["home"], {"renderer_schema": 1}
    )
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
