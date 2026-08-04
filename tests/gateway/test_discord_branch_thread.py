"""Tests for Discord branch-thread adapter primitives.

Covers ``DiscordAdapter.create_branch_thread`` and
``DiscordAdapter.post_branch_provenance`` — the primitives used by session
branching to spin up a fresh Discord Thread/Post anchored to the invoking
channel, and to post provenance (branch origin) into it.

The discord module here is the conftest-installed MagicMock composite:
``DMChannel`` / ``Thread`` / ``ForumChannel`` are bare types (no
``TextChannel`` exists), so fake channels are built from the adapter
module's own ``discord`` namespace types, or plain objects for text
channels.
"""

import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import hermes_state
from gateway.config import GatewayConfig, Platform, PlatformConfig
from gateway.platforms.base import MessageEvent
from gateway.session import SessionSource, SessionStore

import plugins.platforms.discord.adapter as discord_adapter_module
from plugins.platforms.discord.adapter import DiscordAdapter

# The conftest-installed discord mock, as seen by the adapter itself.
_discord = discord_adapter_module.discord


@pytest.fixture(autouse=True)
def _hermes_home(tmp_path, monkeypatch):
    """Keep ThreadParticipationTracker persistence inside tmp_path."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))


def _make_adapter() -> DiscordAdapter:
    adapter = DiscordAdapter(config=PlatformConfig(enabled=True, token="test-token"))
    adapter._client = MagicMock()
    return adapter


def _source(chat_id) -> SimpleNamespace:
    return SimpleNamespace(chat_id=str(chat_id))


def _text_channel(channel_id=1001, guild_id=555):
    """A plain object that is neither DMChannel, Thread, nor ForumChannel."""
    channel = SimpleNamespace(id=channel_id)
    channel.create_thread = AsyncMock()
    channel.guild = SimpleNamespace(id=guild_id)
    return channel


def _thread(thread_id=2002, parent=None, guild_id=555):
    thread = _discord.Thread()
    thread.id = thread_id
    thread.parent = parent
    thread.guild = SimpleNamespace(id=guild_id)
    thread.send = AsyncMock()
    return thread


def _forum(forum_id=3003, guild_id=555):
    forum = _discord.ForumChannel()
    forum.id = forum_id
    forum.guild = SimpleNamespace(id=guild_id)
    forum.create_thread = AsyncMock()
    return forum


def _dm(channel_id=4004):
    dm = _discord.DMChannel()
    dm.id = channel_id
    dm.create_thread = AsyncMock()
    return dm


class TestCreateBranchThread:
    @pytest.mark.asyncio
    async def test_text_channel_creates_child_thread(self):
        adapter = _make_adapter()
        channel = _text_channel()
        new_thread = _thread(thread_id=9999)
        new_thread.name = "branch-x"
        channel.create_thread = AsyncMock(return_value=new_thread)
        adapter._client.get_channel.return_value = channel

        result = await adapter.create_branch_thread(
            _source(1001), name="branch-x", forum_starter="starter content"
        )

        assert result["success"] is True
        assert result["kind"] == "text_child"
        assert result["thread_id"] == "9999"
        assert result["thread_name"] == "branch-x"
        assert result["parent_channel_id"] == "1001"
        assert result["guild_id"] == "555"
        channel.create_thread.assert_awaited_once()
        kwargs = channel.create_thread.await_args.kwargs
        assert kwargs["name"] == "branch-x"
        assert kwargs["auto_archive_duration"] == 1440
        assert "reason" in kwargs
        assert "content" not in kwargs  # text path must NOT send forum content
        assert "9999" in adapter._threads

    @pytest.mark.asyncio
    async def test_thread_invocation_creates_sibling_in_parent(self):
        adapter = _make_adapter()
        parent = _text_channel(channel_id=1001)
        current_thread = _thread(thread_id=2002, parent=parent)
        new_thread = _thread(thread_id=8888)
        parent.create_thread = AsyncMock(return_value=new_thread)
        adapter._client.get_channel.return_value = current_thread

        result = await adapter.create_branch_thread(
            _source(2002), name="branch-y", forum_starter="starter"
        )

        assert result["success"] is True
        assert result["kind"] == "thread_sibling"
        assert result["thread_id"] == "8888"
        assert result["parent_channel_id"] == "1001"
        parent.create_thread.assert_awaited_once()
        kwargs = parent.create_thread.await_args.kwargs
        assert kwargs["name"] == "branch-y"
        assert "content" not in kwargs

    @pytest.mark.asyncio
    async def test_forum_post_invocation_creates_sibling_post_with_content(self):
        adapter = _make_adapter()
        forum = _forum(forum_id=3003)
        current_thread = _thread(thread_id=2002, parent=forum)
        new_thread = _thread(thread_id=7777)
        forum.create_thread = AsyncMock(return_value=new_thread)
        adapter._client.get_channel.return_value = current_thread

        result = await adapter.create_branch_thread(
            _source(2002), name="branch-z", forum_starter="starter body"
        )

        assert result["success"] is True
        assert result["kind"] == "forum_sibling"
        assert result["thread_id"] == "7777"
        assert result["parent_channel_id"] == "3003"
        forum.create_thread.assert_awaited_once()
        kwargs = forum.create_thread.await_args.kwargs
        assert kwargs["name"] == "branch-z"
        assert kwargs["content"] == "starter body"  # forum posts REQUIRE content
        assert "auto_archive_duration" not in kwargs
        assert "7777" in adapter._threads

    @pytest.mark.asyncio
    async def test_dm_rejected_creates_nothing(self):
        adapter = _make_adapter()
        dm = _dm()
        adapter._client.get_channel.return_value = dm

        result = await adapter.create_branch_thread(
            _source(4004), name="branch-dm", forum_starter="x"
        )

        assert result == {"error": "dm_not_supported"}
        dm.create_thread.assert_not_called()

    @pytest.mark.asyncio
    async def test_create_failure_returns_structured_error(self):
        adapter = _make_adapter()
        channel = _text_channel()
        channel.create_thread = AsyncMock(side_effect=RuntimeError("boom"))
        adapter._client.get_channel.return_value = channel

        result = await adapter.create_branch_thread(
            _source(1001), name="branch-fail", forum_starter="x"
        )

        assert result.get("success") is not True
        assert "boom" in result["error"]

    @pytest.mark.asyncio
    async def test_invalid_name_rejected(self):
        adapter = _make_adapter()
        adapter._client.get_channel.return_value = _text_channel()

        empty = await adapter.create_branch_thread(
            _source(1001), name="   ", forum_starter="x"
        )
        too_long = await adapter.create_branch_thread(
            _source(1001), name="x" * 101, forum_starter="y"
        )

        assert empty == {"error": "invalid_name"}
        assert too_long == {"error": "invalid_name"}

    @pytest.mark.asyncio
    async def test_unresolved_channel_returns_structured_error(self):
        adapter = _make_adapter()
        adapter._client.get_channel.return_value = None
        adapter._client.fetch_channel = AsyncMock(side_effect=RuntimeError("nope"))

        result = await adapter.create_branch_thread(
            _source(1001), name="branch-q", forum_starter="x"
        )

        assert result == {"error": "channel_unresolved"}


class TestPostBranchProvenance:
    @pytest.mark.asyncio
    async def test_provenance_posts_to_text_thread(self):
        adapter = _make_adapter()
        parent = _text_channel()
        thread = _thread(thread_id=2002, parent=parent)
        adapter._client.get_channel.return_value = thread

        ok = await adapter.post_branch_provenance("2002", "branched from #general")

        assert ok is True
        thread.send.assert_awaited_once_with("branched from #general")

    @pytest.mark.asyncio
    async def test_provenance_forum_prefers_starter_edit_then_fallback(self):
        adapter = _make_adapter()
        forum = _forum()
        thread = _thread(thread_id=2002, parent=forum)
        starter = SimpleNamespace(edit=AsyncMock())
        thread.starter_message = starter
        adapter._client.get_channel.return_value = thread

        ok = await adapter.post_branch_provenance("2002", "provenance text")

        assert ok is True
        starter.edit.assert_awaited_once()
        assert starter.edit.await_args.kwargs["content"] == "provenance text"
        thread.send.assert_not_called()

        # Edit failure → fall back to a follow-up message in the thread.
        starter.edit = AsyncMock(side_effect=RuntimeError("edit boom"))

        ok = await adapter.post_branch_provenance("2002", "provenance text")

        assert ok is True
        thread.send.assert_awaited_once_with("provenance text")

    @pytest.mark.asyncio
    async def test_provenance_forum_fetches_starter_when_not_cached(self):
        adapter = _make_adapter()
        forum = _forum()
        thread = _thread(thread_id=2002, parent=forum)
        # No cached starter_message on the instance.
        starter = SimpleNamespace(edit=AsyncMock())
        thread.fetch_message = AsyncMock(return_value=starter)
        adapter._client.get_channel.return_value = thread

        ok = await adapter.post_branch_provenance("2002", "provenance text")

        assert ok is True
        starter.edit.assert_awaited_once()
        thread.send.assert_not_called()

    @pytest.mark.asyncio
    async def test_provenance_never_raises(self):
        adapter = _make_adapter()
        adapter._client.get_channel.return_value = None
        adapter._client.fetch_channel = AsyncMock(side_effect=RuntimeError("fetch fail"))

        ok = await adapter.post_branch_provenance("nope", "content")

        assert ok is False


# =====================================================================
# Gateway orchestration: _handle_branch_thread_command
# =====================================================================


def _orch_source(chat_type="group", chat_id="1001", user_id="u1", guild_id="555"):
    return SessionSource(
        platform=Platform.DISCORD,
        chat_id=chat_id,
        chat_name="ops",
        chat_type=chat_type,
        user_id=user_id,
        user_name="tester",
        guild_id=guild_id,
        thread_id=chat_id if chat_type == "thread" else None,
    )


def _make_orch_runner(tmp_path, monkeypatch):
    """GatewayRunner shell with real SessionStore/SessionDB + fake Discord adapter."""
    monkeypatch.setattr(hermes_state, "DEFAULT_DB_PATH", tmp_path / "state.db")
    from gateway.run import GatewayRunner

    runner = object.__new__(GatewayRunner)
    runner.config = {"model": {"default": "test-model"}}
    store = SessionStore(sessions_dir=tmp_path, config=GatewayConfig())
    runner.session_store = store
    runner._session_db = store._db

    adapter = MagicMock()
    adapter.create_branch_thread = AsyncMock(
        return_value={
            "success": True,
            "thread_id": "9999",
            "thread_name": "my-branch",
            "parent_channel_id": "1001",
            "guild_id": "555",
            "kind": "text_child",
        }
    )
    adapter.post_branch_provenance = AsyncMock(return_value=True)
    adapter.build_source = lambda **kw: SessionSource(platform=Platform.DISCORD, **kw)
    runner.adapters = {Platform.DISCORD: adapter}
    runner._evict_cached_agent = MagicMock()
    return runner, store, adapter


def _seed_original(store, source):
    """Original session via the real get_or_create path + two messages."""
    entry = store.get_or_create_session(source)
    store._db.append_message(entry.session_id, role="user", content="hello")
    store._db.append_message(entry.session_id, role="assistant", content="world")
    return entry


def _fork_row(db):
    return db._conn.execute(
        "SELECT * FROM sessions WHERE parent_session_id IS NOT NULL"
    ).fetchone()


class TestBranchThreadOrchestration:
    @pytest.mark.asyncio
    async def test_orchestration_dm_rejected(self, tmp_path, monkeypatch):
        source = _orch_source(chat_type="dm", chat_id="dm-1")
        runner, store, adapter = _make_orch_runner(tmp_path, monkeypatch)
        event = MessageEvent(text="/branch-thread x", source=source)

        out = await runner._handle_branch_thread_command(event)

        from agent.i18n import t as _t
        assert out == _t("gateway.branch_thread.dm_rejected")
        assert adapter.create_branch_thread.await_count == 0
        rows = store._db._conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
        assert rows == 0

    @pytest.mark.asyncio
    async def test_orchestration_empty_name(self, tmp_path, monkeypatch):
        source = _orch_source()
        runner, store, adapter = _make_orch_runner(tmp_path, monkeypatch)
        event = MessageEvent(text="/branch-thread", source=source)

        out = await runner._handle_branch_thread_command(event)

        assert "branch-thread" in out
        assert adapter.create_branch_thread.await_count == 0
        rows = store._db._conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
        assert rows == 0

    @pytest.mark.asyncio
    async def test_orchestration_no_conversation(self, tmp_path, monkeypatch):
        source = _orch_source()
        runner, store, adapter = _make_orch_runner(tmp_path, monkeypatch)
        store.get_or_create_session(source)  # session row exists, zero messages
        event = MessageEvent(text="/branch-thread x", source=source)

        out = await runner._handle_branch_thread_command(event)

        assert out
        assert adapter.create_branch_thread.await_count == 0
        assert _fork_row(store._db) is None


    @pytest.mark.asyncio
    async def test_orchestration_happy_path(self, tmp_path, monkeypatch):
        source = _orch_source()
        runner, store, adapter = _make_orch_runner(tmp_path, monkeypatch)
        entry = _seed_original(store, source)
        old_key = runner._session_key_for_source(source)
        event = MessageEvent(text="/branch-thread my-branch", source=source)

        out = await runner._handle_branch_thread_command(event)

        fork = _fork_row(store._db)
        assert fork is not None
        assert fork["parent_session_id"] == entry.session_id
        cfg = json.loads(fork["model_config"])
        assert cfg["_branched_from"] == entry.session_id
        assert fork["title"] == "my-branch"
        assert fork["message_count"] == 2

        new_key = runner._session_key_for_source(
            adapter.build_source(
                chat_id="9999", chat_type="thread", thread_id="9999",
                parent_chat_id="1001", guild_id="555",
                user_id="u1", user_name="tester",
            )
        )
        assert store._entries[new_key].session_id == fork["id"]
        assert store._entries[old_key].session_id == entry.session_id

        runner._evict_cached_agent.assert_called_once_with(new_key)
        adapter.post_branch_provenance.assert_awaited_once()
        prov = adapter.post_branch_provenance.await_args
        assert prov.args[0] == "9999"
        assert entry.session_id in prov.args[1]
        assert "<#9999>" in out

    @pytest.mark.asyncio
    async def test_orchestration_fork_failure_fail_closed(self, tmp_path, monkeypatch):
        source = _orch_source()
        runner, store, adapter = _make_orch_runner(tmp_path, monkeypatch)
        _seed_original(store, source)
        runner._session_db = MagicMock()
        runner._session_db.fork_session.side_effect = RuntimeError("db boom")
        event = MessageEvent(text="/branch-thread x", source=source)

        out = await runner._handle_branch_thread_command(event)

        assert "db boom" in out
        assert adapter.create_branch_thread.await_count == 0

    @pytest.mark.asyncio
    async def test_orchestration_thread_failure_marks_fork(self, tmp_path, monkeypatch):
        source = _orch_source()
        runner, store, adapter = _make_orch_runner(tmp_path, monkeypatch)
        _seed_original(store, source)
        adapter.create_branch_thread = AsyncMock(return_value={"error": "perm denied"})
        event = MessageEvent(text="/branch-thread x", source=source)

        out = await runner._handle_branch_thread_command(event)

        fork = _fork_row(store._db)
        assert fork is not None
        cfg = json.loads(fork["model_config"])
        assert cfg.get("_branch_thread_error") == "perm denied"
        assert fork["id"] in out
        assert adapter.post_branch_provenance.await_count == 0

    @pytest.mark.asyncio
    async def test_orchestration_bind_failure_keeps_evidence(self, tmp_path, monkeypatch):
        source = _orch_source()
        runner, store, adapter = _make_orch_runner(tmp_path, monkeypatch)
        _seed_original(store, source)
        store.bind_existing_session = MagicMock(side_effect=RuntimeError("bind boom"))
        event = MessageEvent(text="/branch-thread x", source=source)

        out = await runner._handle_branch_thread_command(event)

        fork = _fork_row(store._db)
        cfg = json.loads(fork["model_config"])
        assert cfg.get("_branch_thread_error") == "bind_failed"
        assert adapter.post_branch_provenance.await_count == 1
        assert fork["id"] in out
        assert "<#9999>" in out  # INV-9: failure copy must carry the thread link

    @pytest.mark.asyncio
    async def test_orchestration_provenance_failure_still_succeeds(self, tmp_path, monkeypatch):
        source = _orch_source()
        runner, store, adapter = _make_orch_runner(tmp_path, monkeypatch)
        _seed_original(store, source)
        adapter.post_branch_provenance = AsyncMock(return_value=False)
        event = MessageEvent(text="/branch-thread x", source=source)

        out = await runner._handle_branch_thread_command(event)

        assert "<#9999>" in out


    @pytest.mark.asyncio
    async def test_orchestration_preserves_original_session_and_security_state(
        self, tmp_path, monkeypatch
    ):
        """Probe 2/3: original session row, key mapping, and per-key security
        control state must all survive a successful branch."""
        source = _orch_source()
        runner, store, adapter = _make_orch_runner(tmp_path, monkeypatch)
        entry = _seed_original(store, source)
        old_key = runner._session_key_for_source(source)

        runner._pending_approvals = {old_key: {"cmd": "rm -rf /"}}
        runner._update_prompt_pending = {old_key: True}
        runner._pending_skills_reload_notes = {old_key: ["note"]}

        event = MessageEvent(text="/branch-thread my-branch", source=source)
        await runner._handle_branch_thread_command(event)

        # Original session row: still open, no end marker.
        row = store._db._conn.execute(
            "SELECT ended_at, end_reason FROM sessions WHERE id = ?", (entry.session_id,)
        ).fetchone()
        assert row["ended_at"] is None and row["end_reason"] is None
        # Original key mapping unchanged.
        assert store._entries[old_key].session_id == entry.session_id
        # Security control state on the old key preserved.
        assert runner._pending_approvals[old_key] == {"cmd": "rm -rf /"}
        assert runner._update_prompt_pending[old_key] is True
        assert runner._pending_skills_reload_notes[old_key] == ["note"]

    @pytest.mark.asyncio
    async def test_orchestration_bind_failure_never_deletes(self, tmp_path, monkeypatch):
        """Probe 6: bind failure path must not delete/archive anything remotely."""
        source = _orch_source()
        runner, store, adapter = _make_orch_runner(tmp_path, monkeypatch)
        _seed_original(store, source)
        store.bind_existing_session = MagicMock(side_effect=RuntimeError("bind boom"))
        event = MessageEvent(text="/branch-thread x", source=source)

        await runner._handle_branch_thread_command(event)

        called = {c[0].split(".")[0] for c in adapter.mock_calls}
        assert called == {"create_branch_thread", "post_branch_provenance"}
        assert not any("delete" in name or "archive" in name for name in called)


class TestCreateBranchThreadCoverage:
    """Coverage gaps flagged by commit-3 review (defensive/compat shapes)."""

    @pytest.mark.asyncio
    async def test_top_level_forum_creates_post_with_content(self):
        adapter = _make_adapter()
        forum = _forum(forum_id=3003)
        new_thread = _thread(thread_id=7777)
        forum.create_thread = AsyncMock(return_value=new_thread)
        adapter._client.get_channel.return_value = forum

        result = await adapter.create_branch_thread(
            _source(3003), name="branch-f", forum_starter="starter content"
        )

        assert result["success"] is True
        assert result["kind"] == "forum_sibling"
        kwargs = forum.create_thread.await_args.kwargs
        assert kwargs["content"] == "starter content"

    @pytest.mark.asyncio
    async def test_forum_thread_object_compat_form(self):
        """Some discord.py shapes return an object wrapping .thread."""
        adapter = _make_adapter()
        forum = _forum(forum_id=3003)
        wrapped = _thread(thread_id=6666)
        holder = SimpleNamespace(thread=wrapped)  # no .send -> compat path
        forum.create_thread = AsyncMock(return_value=holder)
        adapter._client.get_channel.return_value = forum

        result = await adapter.create_branch_thread(
            _source(3003), name="branch-w", forum_starter="starter"
        )

        assert result["success"] is True
        assert result["thread_id"] == "6666"
        assert "6666" in adapter._threads

    @pytest.mark.asyncio
    async def test_forum_thread_unresolved_returns_structured_error(self):
        adapter = _make_adapter()
        forum = _forum(forum_id=3003)
        holder = SimpleNamespace(thread=None)  # neither .send nor usable .thread
        forum.create_thread = AsyncMock(return_value=holder)
        adapter._client.get_channel.return_value = forum

        result = await adapter.create_branch_thread(
            _source(3003), name="branch-u", forum_starter="starter"
        )

        assert result.get("success") is not True
        assert result["error"] == "thread_unresolved"
