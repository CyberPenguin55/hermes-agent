"""Persistent Discord view registration tests."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from gateway.config import PlatformConfig
from tests.gateway._plugin_adapter_loader import load_plugin_adapter


DiscordAdapter = load_plugin_adapter("discord").DiscordAdapter


class _Component:
    def __init__(self, custom_id):
        self.custom_id = custom_id

    def is_dispatchable(self):
        return True

    def is_persistent(self):
        return self.custom_id is not None


class _LinkButton:
    custom_id = None

    def __init__(self, url):
        self.url = url

    def is_dispatchable(self):
        return False

    def is_persistent(self):
        return bool(self.url)


class _View:
    def __init__(self, *, timeout=None, custom_ids=("console:open",)):
        self.timeout = timeout
        self.children = [_Component(value) for value in custom_ids]


@pytest.mark.asyncio
async def test_persistent_views_are_added_with_message_id_and_prefix():
    adapter = DiscordAdapter(PlatformConfig(enabled=True, token="fake"))
    adapter._client = SimpleNamespace(add_view=MagicMock())
    adapter.register_persistent_view(
        lambda: _View(), message_id="123", custom_id_prefix="console:"
    )

    await adapter._register_persistent_views()

    adapter._client.add_view.assert_called_once()
    view = adapter._client.add_view.call_args.args[0]
    assert view.timeout is None
    assert adapter._client.add_view.call_args.kwargs == {"message_id": 123}


def test_registration_after_connected_startup_is_installed_immediately():
    adapter = DiscordAdapter(PlatformConfig(enabled=True, token="fake"))
    adapter._client = SimpleNamespace(add_view=MagicMock())
    adapter._ready_event.set()

    registration = adapter.register_persistent_view(
        lambda: _View(), message_id="123", custom_id_prefix="console:"
    )

    adapter._client.add_view.assert_called_once()
    assert registration in adapter._persistent_view_registrations


@pytest.mark.asyncio
async def test_persistent_view_allows_link_button_alongside_callback_button():
    adapter = DiscordAdapter(PlatformConfig(enabled=True, token="fake"))
    adapter._client = SimpleNamespace(add_view=MagicMock())

    view = SimpleNamespace(
        timeout=None,
        children=[
            _LinkButton("https://example.com/docs"),
            _Component("console:open"),
        ],
    )
    adapter.register_persistent_view(
        lambda: view, message_id="123", custom_id_prefix="console:"
    )

    await adapter._register_persistent_views()

    adapter._client.add_view.assert_called_once_with(view, message_id=123)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "view",
    [
        _View(timeout=30),
        _View(custom_ids=(None,)),
        _View(custom_ids=("other:open",)),
    ],
)
async def test_invalid_persistent_views_are_rejected(view, caplog):
    adapter = DiscordAdapter(PlatformConfig(enabled=True, token="fake"))
    adapter._client = SimpleNamespace(add_view=MagicMock())
    adapter.register_persistent_view(
        lambda: view, message_id="123", custom_id_prefix="console:"
    )

    await adapter._register_persistent_views()

    adapter._client.add_view.assert_not_called()
    assert "persistent view" in caplog.text.lower()


@pytest.mark.asyncio
async def test_persistent_view_failure_isolated_and_slash_sync_continues(monkeypatch):
    adapter = DiscordAdapter(PlatformConfig(enabled=True, token="fake"))
    client = SimpleNamespace(
        add_view=MagicMock(),
        tree=SimpleNamespace(sync=AsyncMock(return_value=[])),
    )
    adapter._client = client
    adapter.register_persistent_view(
        lambda: (_ for _ in ()).throw(RuntimeError("factory boom")),
        message_id="1",
        custom_id_prefix="bad:",
    )
    adapter.register_persistent_view(
        lambda: _View(custom_ids=("good:open",)),
        message_id="2",
        custom_id_prefix="good:",
    )
    monkeypatch.setattr(adapter, "_get_discord_command_sync_policy", lambda: "bulk")

    await adapter._run_post_connect_initialization()

    client.add_view.assert_called_once()
    assert client.add_view.call_args.kwargs == {"message_id": 2}
    client.tree.sync.assert_awaited_once()
