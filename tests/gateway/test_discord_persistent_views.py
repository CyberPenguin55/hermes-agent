"""Persistent Discord view registration tests."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
import importlib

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
        self.stopped = False

    def stop(self):
        self.stopped = True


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


@pytest.mark.asyncio
async def test_unregister_stops_installed_view_and_post_connect_is_idempotent():
    adapter = DiscordAdapter(PlatformConfig(enabled=True, token="fake"))
    persistent_views = []

    def add_view(view, *, message_id):
        persistent_views.append(view)
        original_stop = view.stop

        def stop():
            original_stop()
            persistent_views.remove(view)

        view.stop = stop

    adapter._client = SimpleNamespace(
        add_view=MagicMock(side_effect=add_view), persistent_views=persistent_views
    )
    registration = adapter.register_persistent_view(
        lambda: _View(), message_id="123", custom_id_prefix="console:"
    )
    await adapter._register_persistent_views()
    await adapter._register_persistent_views()

    assert adapter._client.add_view.call_count == 1
    installed = registration.active_views[0]
    assert adapter._client.persistent_views == [installed]

    adapter.unregister_persistent_view(registration)

    assert installed.stopped is True
    assert adapter._client.persistent_views == []
    assert registration.active_views == []


@pytest.mark.asyncio
async def test_registration_can_rebuild_for_a_new_client_after_old_view_stops():
    adapter = DiscordAdapter(PlatformConfig(enabled=True, token="fake"))
    first = SimpleNamespace(add_view=MagicMock())
    adapter._client = first
    registration = adapter.register_persistent_view(
        lambda: _View(), message_id="123", custom_id_prefix="console:"
    )
    await adapter._register_persistent_views()
    old_view = registration.active_views[0]
    old_view.stop()

    second = SimpleNamespace(add_view=MagicMock())
    adapter._client = second
    await adapter._register_persistent_views()

    second.add_view.assert_called_once()
    assert registration.active_views == [second.add_view.call_args.args[0]]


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


@pytest.mark.asyncio
async def test_find_console_message_requires_guild_bot_author_and_exact_prefix():
    adapter = DiscordAdapter(PlatformConfig(enabled=True, token="fake"))

    def message(message_id, author_id, custom_id):
        component = SimpleNamespace(custom_id=custom_id, children=[])
        return SimpleNamespace(
            id=message_id,
            author=SimpleNamespace(id=author_id),
            components=[SimpleNamespace(children=[component])],
        )

    candidates = [
        message(1, 999, "console:home:open"),
        message(2, 42, "other:console:home:open"),
        message(3, 42, "console:home:open"),
    ]

    class Channel:
        guild = SimpleNamespace(id=7)

        async def pins(self):
            return []

        def history(self, *, limit):
            assert limit == 1000

            async def iterate():
                for candidate in candidates:
                    yield candidate

            return iterate()

    adapter._client = SimpleNamespace(
        user=SimpleNamespace(id=42),
        get_channel=lambda channel_id: Channel(),
        fetch_channel=AsyncMock(),
    )

    found = await adapter.find_console_message("7", "8", "console:home:")

    assert found.id == 3
    with pytest.raises(ValueError, match="guild"):
        await adapter.find_console_message("wrong", "8", "console:home:")


@pytest.mark.asyncio
async def test_find_console_message_searches_pins_before_bounded_history():
    adapter = DiscordAdapter(PlatformConfig(enabled=True, token="fake"))

    def message(message_id, author_id, custom_id):
        return SimpleNamespace(
            id=message_id,
            author=SimpleNamespace(id=author_id),
            components=[SimpleNamespace(custom_id=custom_id, children=[])],
        )

    pinned = message(101, 42, "console:home:open")

    class Channel:
        guild = SimpleNamespace(id=7)

        async def pins(self):
            return [
                message(99, 999, "console:home:open"),
                message(100, 42, "other:console:home:open"),
                pinned,
            ]

        def history(self, *, limit):
            raise AssertionError("history must not be fetched after a pinned match")

    adapter._client = SimpleNamespace(
        user=SimpleNamespace(id=42),
        get_channel=lambda channel_id: Channel(),
        fetch_channel=AsyncMock(),
    )

    assert await adapter.find_console_message("7", "8", "console:home:") is pinned


@pytest.mark.asyncio
async def test_find_console_message_scans_beyond_fifty_with_safety_limit():
    adapter = DiscordAdapter(PlatformConfig(enabled=True, token="fake"))
    target = SimpleNamespace(
        id=75,
        author=SimpleNamespace(id=42),
        components=[SimpleNamespace(custom_id="console:home:open", children=[])],
    )

    class Channel:
        guild = SimpleNamespace(id=7)

        async def pins(self):
            return []

        def history(self, *, limit):
            assert limit == 1000

            async def iterate():
                for index in range(74):
                    yield SimpleNamespace(
                        id=index,
                        author=SimpleNamespace(id=42),
                        components=[],
                    )
                yield target

            return iterate()

    adapter._client = SimpleNamespace(
        user=SimpleNamespace(id=42),
        get_channel=lambda channel_id: Channel(),
        fetch_channel=AsyncMock(),
    )

    assert await adapter.find_console_message("7", "8", "console:home:") is target


def test_console_capability_is_narrow_api_boundary_without_adapter_bound_methods():
    adapter = DiscordAdapter(PlatformConfig(enabled=True, token="fake"))
    capability = adapter.discord_console_capability()
    expected = {
        "action_handler", "bot_user_id", "create_message", "edit_message",
        "fetch_message", "find_console_message", "pin_message",
        "register_persistent_view", "unregister_persistent_view",
    }

    assert {name for name in dir(capability) if not name.startswith("_")} == expected
    assert not hasattr(capability, "_adapter")
    for name in expected - {"bot_user_id"}:
        method = getattr(capability, name)
        assert getattr(method, "__self__", None) is not adapter


@pytest.mark.asyncio
async def test_console_runtime_rebind_disposes_old_adapter_registrations():
    module = importlib.import_module("plugins.discord-console")

    class Service:
        instances = []

        def __init__(self, capability):
            self.capability = capability
            self.disposed = False
            self.restored = False
            self.__class__.instances.append(self)

        async def restore(self):
            self.restored = True

        async def dispose(self):
            self.disposed = True

    old_adapter = DiscordAdapter(PlatformConfig(enabled=True, token="fake"))
    old_adapter._client = SimpleNamespace(user=SimpleNamespace(id=1))
    new_adapter = DiscordAdapter(PlatformConfig(enabled=True, token="fake"))
    new_adapter._client = SimpleNamespace(user=SimpleNamespace(id=2))
    gateway = SimpleNamespace(adapters={"discord": old_adapter})
    runtime = module._Runtime()
    original = module.ConsoleService
    module.ConsoleService = Service
    try:
        await runtime.startup(gateway=gateway, platform="discord")
        first = runtime.service
        gateway.adapters["discord"] = new_adapter
        await runtime.startup(gateway=gateway, platform="discord")
    finally:
        module.ConsoleService = original

    assert first.disposed is True
    assert runtime.service.capability.bot_user_id == "2"
    assert runtime.service.restored is True
