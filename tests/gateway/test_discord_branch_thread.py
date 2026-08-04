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

import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from gateway.config import PlatformConfig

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
