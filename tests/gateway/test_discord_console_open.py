"""Tests for /console open — ephemeral Discord console view.

Tests cover:
  1. Plugin metadata: direct_interaction_handler stored and backward-compatible
  2. Discord auto-registration: direct handler used vs. _run_simple_slash fallback
  3. commands.py: parse_command accepts "open"
  4. service.execute: text-path "open" returns Discord-only message
  5. open_interaction direct handler: auth, channel lookup, view construction,
     timeout, no manager writes, non-open fallthrough — using real discord.py probes
"""

from __future__ import annotations

import asyncio
import importlib
import subprocess
import sys
import textwrap
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


# ---------------------------------------------------------------------------
# Helpers to ensure a mock discord module is installed in sys.modules
# ---------------------------------------------------------------------------

def _ensure_discord_mock():
    if "discord" in sys.modules and hasattr(sys.modules["discord"], "__file__"):
        return  # real discord installed
    if sys.modules.get("discord") is not None:
        return  # already mocked

    discord_mod = MagicMock()
    discord_mod.Intents.default.return_value = MagicMock()
    discord_mod.DMChannel = type("DMChannel", (), {})
    discord_mod.Thread = type("Thread", (), {})
    discord_mod.ForumChannel = type("ForumChannel", (), {})
    discord_mod.Interaction = object

    class _FakeGroup:
        def __init__(self, *, name, description, parent=None):
            self.name = name
            self.description = description
            self.parent = parent
            self._children: dict = {}
            if parent is not None:
                parent.add_command(self)

        def add_command(self, cmd):
            self._children[cmd.name] = cmd

    class _FakeCommand:
        def __init__(self, *, name, description, callback, parent=None):
            self.name = name
            self.description = description
            self.callback = callback
            self.parent = parent

    discord_mod.app_commands = SimpleNamespace(
        describe=lambda **kwargs: (lambda fn: fn),
        choices=lambda **kwargs: (lambda fn: fn),
        autocomplete=lambda **kwargs: (lambda fn: fn),
        Choice=lambda **kwargs: SimpleNamespace(**kwargs),
        Group=_FakeGroup,
        Command=_FakeCommand,
    )
    ext_mod = MagicMock()
    commands_mod = MagicMock()
    commands_mod.Bot = MagicMock
    ext_mod.commands = commands_mod

    sys.modules["discord"] = discord_mod
    sys.modules.setdefault("discord.ext", ext_mod)
    sys.modules.setdefault("discord.ext.commands", commands_mod)


_ensure_discord_mock()


# ---------------------------------------------------------------------------
# Part 1: Plugin metadata — direct_interaction_handler stored and back-compat
# ---------------------------------------------------------------------------

def _make_manager_and_ctx():
    """Return a (PluginManager, PluginContext) pair with a minimal manifest."""
    from hermes_cli.plugins import PluginContext, PluginManager, PluginManifest
    manager = PluginManager.__new__(PluginManager)
    manager._plugin_commands = {}
    manager._plugin_tool_names = set()
    manager._cli_ref = None
    manifest = PluginManifest(name="testplugin")
    ctx = PluginContext(manifest, manager)
    return manager, ctx


def test_register_command_stores_direct_interaction_handler():
    """register_command with direct_interaction_handler stores it in metadata."""
    manager, ctx = _make_manager_and_ctx()

    async def my_handler(raw_args):
        pass

    async def direct_handler(interaction, args, *, adapter):
        pass

    ctx.register_command(
        "mycmd",
        my_handler,
        description="test command",
        args_hint="<arg>",
        platforms=["discord"],
        direct_interaction_handler=direct_handler,
    )

    meta = manager._plugin_commands["mycmd"]
    assert meta["direct_interaction_handler"] is direct_handler


def test_register_command_without_direct_handler_is_none():
    """Backward compat: existing register_command without direct handler → None."""
    manager, ctx = _make_manager_and_ctx()

    async def my_handler(raw_args):
        pass

    ctx.register_command(
        "legacycmd",
        my_handler,
        description="legacy",
        args_hint="<arg>",
    )

    meta = manager._plugin_commands["legacycmd"]
    assert "direct_interaction_handler" in meta
    assert meta["direct_interaction_handler"] is None


# ---------------------------------------------------------------------------
# Part 2: Discord auto-registration — direct handler vs. _run_simple_slash
# ---------------------------------------------------------------------------

from gateway.config import PlatformConfig


def _make_adapter_with_tree():
    from plugins.platforms.discord.adapter import DiscordAdapter

    class FakeCommand:
        def __init__(self, *, name, description, callback, parent=None):
            self.name = name
            self.description = description
            self.callback = callback

    class FakeTree:
        def __init__(self):
            self.commands = {}

        def command(self, *, name, description):
            def decorator(fn):
                self.commands[name] = SimpleNamespace(name=name, callback=fn)
                return fn
            return decorator

        def add_command(self, cmd):
            self.commands[cmd.name] = cmd

        def get_commands(self):
            return [SimpleNamespace(name=n) for n in self.commands]

    config = PlatformConfig(enabled=True, token="***")
    adapter = DiscordAdapter(config)
    adapter._client = SimpleNamespace(
        tree=FakeTree(),
        get_channel=lambda _id: None,
        fetch_channel=AsyncMock(),
        user=SimpleNamespace(id=99999, name="HermesBot"),
    )
    adapter._text_batch_delay_seconds = 0
    adapter._check_slash_authorization = AsyncMock(return_value=True)
    return adapter


@pytest.mark.asyncio
async def test_discord_autoregister_uses_direct_handler_when_present():
    """When plugin command has direct_interaction_handler, Discord uses it."""
    adapter = _make_adapter_with_tree()
    adapter._run_simple_slash = AsyncMock()

    called_with = []

    async def direct_handler(interaction, args, *, adapter):
        called_with.append(("direct", args))

    plugin_cmds = {
        "testopen": {
            "handler": AsyncMock(),
            "description": "Test open",
            "plugin": "testplugin",
            "args_hint": "<action>",
            "platforms": ["discord"],
            "direct_interaction_handler": direct_handler,
        }
    }

    with patch("hermes_cli.plugins.get_plugin_commands", return_value=plugin_cmds), \
         patch("hermes_cli.commands._iter_plugin_command_entries",
               return_value=[("testopen", "Test open", "<action>")]):
        adapter._register_slash_commands()

    assert "testopen" in adapter._client.tree.commands
    cmd = adapter._client.tree.commands["testopen"]

    fake_interaction = SimpleNamespace(
        user=SimpleNamespace(id=1, name="u"),
        channel=SimpleNamespace(id=42),
        channel_id=42,
        guild_id=99,
    )
    await cmd.callback(fake_interaction, args="open")

    # Direct handler was called, NOT _run_simple_slash
    assert called_with and called_with[-1][0] == "direct"
    adapter._run_simple_slash.assert_not_awaited()


@pytest.mark.asyncio
async def test_discord_autoregister_uses_simple_slash_without_direct_handler():
    """Plugin commands without direct_interaction_handler use _run_simple_slash."""
    adapter = _make_adapter_with_tree()
    adapter._run_simple_slash = AsyncMock()

    plugin_cmds = {
        "legacyplugin": {
            "handler": AsyncMock(),
            "description": "Legacy",
            "plugin": "testplugin",
            "args_hint": "<arg>",
            "platforms": ["discord"],
            "direct_interaction_handler": None,
        }
    }

    with patch("hermes_cli.plugins.get_plugin_commands", return_value=plugin_cmds), \
         patch("hermes_cli.commands._iter_plugin_command_entries",
               return_value=[("legacyplugin", "Legacy", "<arg>")]):
        adapter._register_slash_commands()

    assert "legacyplugin" in adapter._client.tree.commands
    cmd = adapter._client.tree.commands["legacyplugin"]

    fake_interaction = SimpleNamespace(
        user=SimpleNamespace(id=1, name="u"),
        channel=SimpleNamespace(id=42),
        channel_id=42,
        guild_id=99,
    )
    await cmd.callback(fake_interaction, args="something")

    adapter._run_simple_slash.assert_awaited_once()


@pytest.mark.asyncio
async def test_discord_direct_handler_auth_runs_before_handler():
    """Auth is checked before calling the direct interaction handler."""
    adapter = _make_adapter_with_tree()
    adapter._check_slash_authorization = AsyncMock(return_value=False)
    adapter._run_simple_slash = AsyncMock()

    handler_called = []

    async def direct_handler(interaction, args, *, adapter):
        handler_called.append(True)

    plugin_cmds = {
        "authtest": {
            "handler": AsyncMock(),
            "description": "Auth test",
            "plugin": "testplugin",
            "args_hint": "<action>",
            "platforms": ["discord"],
            "direct_interaction_handler": direct_handler,
        }
    }

    with patch("hermes_cli.plugins.get_plugin_commands", return_value=plugin_cmds), \
         patch("hermes_cli.commands._iter_plugin_command_entries",
               return_value=[("authtest", "Auth test", "<action>")]):
        adapter._register_slash_commands()

    cmd = adapter._client.tree.commands["authtest"]
    fake_interaction = SimpleNamespace(
        user=SimpleNamespace(id=1, name="u"),
        channel=SimpleNamespace(id=42),
        channel_id=42,
        guild_id=99,
    )
    await cmd.callback(fake_interaction, args="open")

    # Auth failed → handler was NOT called
    assert handler_called == []


@pytest.mark.asyncio
async def test_discord_direct_handler_notimplemented_falls_through():
    """When direct handler returns NotImplemented, dispatch falls through to gateway."""
    adapter = _make_adapter_with_tree()
    adapter._run_simple_slash = AsyncMock()

    build_called = []

    async def direct_handler(interaction, args, *, adapter):
        build_called.append(args)
        return NotImplemented

    plugin_cmds = {
        "fallthrough": {
            "handler": AsyncMock(),
            "description": "Fallthrough test",
            "plugin": "testplugin",
            "args_hint": "<action>",
            "platforms": ["discord"],
            "direct_interaction_handler": direct_handler,
        }
    }

    with patch("hermes_cli.plugins.get_plugin_commands", return_value=plugin_cmds), \
         patch("hermes_cli.commands._iter_plugin_command_entries",
               return_value=[("fallthrough", "Fallthrough test", "<action>")]):
        adapter._register_slash_commands()

    cmd = adapter._client.tree.commands["fallthrough"]

    adapter._build_slash_event = MagicMock(return_value=SimpleNamespace())
    adapter.handle_message = AsyncMock()
    fake_response = SimpleNamespace(
        defer=AsyncMock(),
        is_done=lambda: False,
    )
    fake_interaction = SimpleNamespace(
        user=SimpleNamespace(id=1, name="u"),
        channel=SimpleNamespace(id=42),
        channel_id=42,
        guild_id=99,
        response=fake_response,
        delete_original_response=AsyncMock(),
    )
    await cmd.callback(fake_interaction, args="install home=10")

    adapter._run_simple_slash.assert_awaited_once_with(
        fake_interaction,
        "/fallthrough install home=10",
        authorization_checked=True,
    )
    adapter._check_slash_authorization.assert_awaited_once()

# ---------------------------------------------------------------------------

_commands_mod = importlib.import_module("plugins.discord-console.commands")


def test_parse_command_open_is_valid():
    """parse_command('open') returns ParsedCommand with action='open'."""
    result = _commands_mod.parse_command("open")
    assert result.action == "open"
    assert result.channels == {}
    assert result.confirmation is None


def test_parse_command_open_rejects_channel_args():
    """parse_command('open home=123') raises CommandError."""
    with pytest.raises(_commands_mod.CommandError):
        _commands_mod.parse_command("open home=123")


def test_parse_command_open_rejects_confirmation():
    """parse_command('open confirm=abc') raises CommandError."""
    with pytest.raises(_commands_mod.CommandError):
        _commands_mod.parse_command("open confirm=abc")


# ---------------------------------------------------------------------------
# Part 4: service.execute("open") returns Discord-only message via text path
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_service_execute_open_returns_discord_only():
    """service.execute('open') via text path returns a non-interactive message."""
    service_mod = importlib.import_module("plugins.discord-console.service")
    ConsoleService = service_mod.ConsoleService

    capability = MagicMock()
    capability.bot_user_id = "bot123"

    # Patch the ConsoleManager inside the service module
    with patch.object(
        importlib.import_module("plugins.discord-console.service"),
        "ConsoleManager",
    ) as MockManager:
        MockManager.return_value.load_state.return_value = {}
        svc = ConsoleService(capability)
        result = await svc.execute(
            "open",
            guild_id="111",
            current_channel_id="10",
            invoker_user_id="user1",
        )
    assert isinstance(result, service_mod.CommandResult)
    # Must indicate slash-only or Discord-only; must not be ok=True with empty text
    assert "slash" in result.text.lower() or "discord" in result.text.lower() or not result.ok


# ---------------------------------------------------------------------------
# Part 5: open_interaction direct handler — real discord.py probe tests
# ---------------------------------------------------------------------------

_OPEN_PROBE_PREAMBLE = r"""
import asyncio
import importlib
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import discord

# Access the _Runtime class from the plugin's __init__ module
_dc_init = importlib.import_module("plugins.discord-console")
_Runtime = vars(_dc_init)["_Runtime"]
ConsoleState = _dc_init.ConsoleState

# Channel IDs for each console type
_CHANNEL_MAP = {
    "home": "10",
    "hermes_ops": "20",
    "mihoyo_wiki": "30",
    "mac_ops": "40",
    "project_dev": "50",
}
GUILD_ID = "111"


def make_state(console_type, guild_id=GUILD_ID):
    return ConsoleState(
        guild_id=guild_id,
        channel_id=_CHANNEL_MAP[console_type],
        message_id="999",
        schema_version=1,
        layout_hash="abc123",
        console_type=console_type,
    )


ALL_STATES = {ct: make_state(ct) for ct in _CHANNEL_MAP}


class _MockManager:
    def __init__(self, states=None):
        self._states = dict(states) if states is not None else dict(ALL_STATES)
        self.write_count = 0

    def load_state(self):
        return dict(self._states)

    def update_state(self, *args, **kwargs):
        self.write_count += 1
        raise AssertionError("open must not write manager state")


class _MockService:
    def __init__(self, manager=None):
        self.manager = manager or _MockManager()


class _Response:
    def __init__(self):
        self.sent = []
        self._done = False

    def is_done(self):
        return self._done

    async def send_message(self, content=None, **kwargs):
        self._done = True
        self.sent.append((content, kwargs))


class _MockAdapter:
    def __init__(self, allowed=True):
        self.allowed = allowed
        self.auth_calls = []
        self.registrations = []

    async def check_console_authorization(self, interaction, command):
        self.auth_calls.append(command)
        return self.allowed

    def register_persistent_view(self, *args, **kwargs):
        self.registrations.append((args, kwargs))


def make_interaction(channel_id="10", guild_id=GUILD_ID):
    return SimpleNamespace(
        response=_Response(),
        channel=SimpleNamespace(id=int(channel_id)),
        channel_id=int(channel_id),
        guild_id=int(guild_id),
    )
"""


def _run_open_probe(source: str) -> None:
    result = subprocess.run(
        [sys.executable, "-c", _OPEN_PROBE_PREAMBLE + "\n" + textwrap.dedent(source)],
        capture_output=True, text=True, check=False, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_open_interaction_untracked_channel_sends_ephemeral_error():
    """open_interaction with untracked channel → ephemeral error, no view."""
    _run_open_probe("""
async def run():
    runtime = _Runtime()
    runtime.service = _MockService(_MockManager(states={}))
    adapter = _MockAdapter()
    i = make_interaction(channel_id="999")
    result = await runtime.open_interaction(i, "open", adapter=adapter)
    assert result is not NotImplemented
    assert i.response.sent, "Expected an ephemeral error message"
    content, kwargs = i.response.sent[0]
    assert kwargs.get("ephemeral") is True, "Must be ephemeral"
    assert kwargs.get("view") is None, "Must not include a view"

asyncio.run(run())
""")


def test_open_interaction_wrong_guild_sends_ephemeral_error():
    """open_interaction with right channel but wrong guild → ephemeral error."""
    _run_open_probe("""
async def run():
    states = {ct: make_state(ct, guild_id="222") for ct in _CHANNEL_MAP}
    runtime = _Runtime()
    runtime.service = _MockService(_MockManager(states=states))
    adapter = _MockAdapter()
    i = make_interaction(channel_id="10", guild_id="111")
    result = await runtime.open_interaction(i, "open", adapter=adapter)
    assert result is not NotImplemented
    assert i.response.sent
    content, kwargs = i.response.sent[0]
    assert kwargs.get("ephemeral") is True
    assert kwargs.get("view") is None

asyncio.run(run())
""")


def test_open_interaction_tracked_channel_sends_ephemeral_view():
    """open_interaction with tracked channel → sends ephemeral ConsoleView."""
    _run_open_probe("""
async def run():
    runtime = _Runtime()
    runtime.service = _MockService()
    adapter = _MockAdapter()
    i = make_interaction(channel_id="10")
    result = await runtime.open_interaction(i, "open", adapter=adapter)
    assert result is not NotImplemented
    assert i.response.sent
    content, kwargs = i.response.sent[0]
    assert kwargs.get("ephemeral") is True
    view = kwargs.get("view")
    assert view is not None, "Must include a ConsoleView"

asyncio.run(run())
""")


def test_open_interaction_view_has_finite_timeout():
    """The ConsoleView sent by open_interaction has timeout != None."""
    _run_open_probe("""
async def run():
    runtime = _Runtime()
    runtime.service = _MockService()
    adapter = _MockAdapter()
    i = make_interaction(channel_id="10")
    await runtime.open_interaction(i, "open", adapter=adapter)
    view = i.response.sent[0][1]["view"]
    assert view.timeout is not None, "Ephemeral ConsoleView must have finite timeout"
    assert view.timeout > 0

asyncio.run(run())
""")


def test_open_interaction_does_not_write_manager_state():
    """open_interaction never mutates manager state."""
    _run_open_probe("""
async def run():
    manager = _MockManager()
    runtime = _Runtime()
    runtime.service = _MockService(manager)
    adapter = _MockAdapter()
    i = make_interaction(channel_id="10")
    await runtime.open_interaction(i, "open", adapter=adapter)
    assert manager.write_count == 0

asyncio.run(run())
""")


def test_open_interaction_nonopen_args_return_not_implemented():
    """open_interaction with non-open args returns NotImplemented (fallthrough)."""
    _run_open_probe("""
async def run():
    runtime = _Runtime()
    runtime.service = _MockService()
    adapter = _MockAdapter()
    for args in ("install home=10", "update", "status", "repair"):
        i = make_interaction()
        result = await runtime.open_interaction(i, args, adapter=adapter)
        assert result is NotImplemented, (
            f"Expected NotImplemented for args={args!r}, got {result!r}"
        )

asyncio.run(run())
""")


def test_open_interaction_service_none_sends_ephemeral_error():
    """open_interaction with no service available → ephemeral error, no crash."""
    _run_open_probe("""
async def run():
    runtime = _Runtime()
    runtime.service = None
    adapter = _MockAdapter()
    i = make_interaction(channel_id="10")
    result = await runtime.open_interaction(i, "open", adapter=adapter)
    assert result is not NotImplemented
    assert i.response.sent
    content, kwargs = i.response.sent[0]
    assert kwargs.get("ephemeral") is True

asyncio.run(run())
""")


def test_open_interaction_incomplete_state_fails_closed():
    """open_interaction with incomplete state (not all 4 consoles) → ephemeral error."""
    _run_open_probe("""
async def run():
    partial_states = {
        "home": make_state("home"),
        "hermes_ops": make_state("hermes_ops"),
    }
    runtime = _Runtime()
    runtime.service = _MockService(_MockManager(states=partial_states))
    adapter = _MockAdapter()
    i = make_interaction(channel_id="10")
    result = await runtime.open_interaction(i, "open", adapter=adapter)
    assert result is not NotImplemented
    assert i.response.sent
    content, kwargs = i.response.sent[0]
    assert kwargs.get("ephemeral") is True
    assert kwargs.get("view") is None, "Incomplete state must not render a view"

asyncio.run(run())
""")


def test_open_interaction_view_real_discord_semantics():
    """ConsoleView constructed for open uses real discord.py component semantics."""
    _run_open_probe("""
async def run():
    runtime = _Runtime()
    runtime.service = _MockService()
    adapter = _MockAdapter()
    i = make_interaction(channel_id="10")
    await runtime.open_interaction(i, "open", adapter=adapter)
    view = i.response.sent[0][1]["view"]
    assert isinstance(view, discord.ui.View)
    assert len(view.children) > 0
    assert view.timeout is not None

asyncio.run(run())
""")


def test_open_interaction_does_not_create_persistent_view_registration():
    """open never calls register_persistent_view on the adapter."""
    _run_open_probe("""
async def run():
    runtime = _Runtime()
    runtime.service = _MockService()
    adapter = _MockAdapter()
    i = make_interaction(channel_id="10")
    await runtime.open_interaction(i, "open", adapter=adapter)
    assert adapter.registrations == [], (
        "open must not create persistent view registrations"
    )

asyncio.run(run())
""")
