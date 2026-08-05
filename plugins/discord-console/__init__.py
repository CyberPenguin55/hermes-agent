"""Persistent Discord console plugin.

The bundled gateway plugin registers ``/console`` through the normal plugin
command contract. It binds only to the adapter's narrow management capability;
no Discord client is exposed to plugin business logic.
"""
from __future__ import annotations

from importlib import import_module
from typing import Any

from .commands import CommandError, parse_command
from .console import ActionHandler, ConsoleView
from .layouts import (
    ActionDef,
    CONSOLE_LAYOUTS,
    ConsoleLayout,
    MORE_CATEGORIES,
    MoreCategory,
    MoreMenu,
    NavLink,
)
from .manager import (
    ConsoleManager,
    ConsoleState,
    RenderedConsole,
    STATE_SCHEMA_VERSION,
    StateUpdater,
    UpsertResult,
    layout_hash,
    render_hash,
)
from .service import CommandResult, ConsolePayload, ConsoleService, DiscordConsoleCapability

__all__ = [
    "ActionDef", "ActionHandler", "CONSOLE_LAYOUTS", "CommandResult", "ConsoleLayout",
    "ConsoleActionRouter", "ConsoleCommandModal", "ConsoleConfirmView", "ConsoleManager",
    "ConsolePayload", "ConsoleService", "ConsoleState", "ConsoleView", "DiscordConsoleCapability",
    "MORE_CATEGORIES", "MoreCategory", "MoreMenu", "NavLink", "NewThreadModal",
    "BranchThreadModal",
    "RenderedConsole", "STATE_SCHEMA_VERSION", "StateUpdater", "UpsertResult",
    "layout_hash", "render_hash",
]

_ACTION_EXPORTS = {
    "ConsoleActionRouter", "ConsoleCommandModal", "ConsoleConfirmView", "NewThreadModal",
    "BranchThreadModal",
}


def __getattr__(name: str):
    if name in _ACTION_EXPORTS:
        value = getattr(import_module(f"{__name__}.actions"), name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


class _Runtime:
    def __init__(self) -> None:
        self.service: ConsoleService | None = None
        self._action_handler: Any = None

    @staticmethod
    def capability(gateway: Any):
        adapters = getattr(gateway, "adapters", {})
        adapter = next(
            (
                value for key, value in adapters.items()
                if getattr(key, "value", key) == "discord"
            ),
            None,
        )
        if adapter is None or not hasattr(adapter, "discord_console_capability"):
            return None
        return adapter.discord_console_capability()

    async def startup(self, *, gateway: Any, platform: Any = None, **_: Any) -> None:
        if platform is not None and getattr(platform, "value", platform) != "discord":
            return
        capability = self.capability(gateway)
        if capability is None or not capability.bot_user_id:
            return
        if self.service is not None:
            await self.service.dispose()
        self.service = ConsoleService(capability)
        self._action_handler = getattr(capability, "action_handler", None)
        await self.service.restore()

    async def command(self, raw_args: str, context: Any) -> str:
        if getattr(context, "platform", None) != "discord":
            return "/console management is available only from an authorized Discord channel."
        source = getattr(context, "source", None)
        guild_id = getattr(source, "guild_id", None)
        channel_id = getattr(source, "chat_id", None)
        user_id = getattr(source, "user_id", None)
        if not guild_id or not channel_id or not user_id:
            return "/console requires a Discord guild text channel (not a DM)."
        if self.service is None:
            gateway = getattr(context, "gateway_runner", None)
            capability = self.capability(gateway)
            if capability is None or not capability.bot_user_id:
                return "Discord console capability is unavailable."
            self.service = ConsoleService(capability)
            self._action_handler = getattr(capability, "action_handler", None)
            await self.service.restore()
        result = await self.service.execute(
            raw_args, guild_id=str(guild_id), current_channel_id=str(channel_id),
            invoker_user_id=str(user_id),
        )
        return result.text

    async def open_interaction(
        self, interaction: Any, raw_args: str, *, adapter: Any,
    ) -> object | None:
        """Show a private, finite-lifetime console for ``/console open``.

        Other subcommands return ``NotImplemented`` so the Discord adapter can
        route them through the ordinary plugin command path.  Authorization is
        performed by the adapter's direct-slash wrapper before this method.
        """
        try:
            parsed = parse_command(raw_args)
        except CommandError:
            return NotImplemented
        if parsed.action != "open":
            return NotImplemented

        async def reject(message: str) -> None:
            await interaction.response.send_message(message, ephemeral=True)

        if self.service is None:
            await reject("Discord console capability is unavailable.")
            return None

        guild_id = getattr(interaction, "guild_id", None)
        channel_id = (
            getattr(interaction, "channel_id", None)
            or getattr(getattr(interaction, "channel", None), "id", None)
        )
        if not guild_id or not channel_id:
            await reject("`/console open` requires a Discord guild channel (not a DM).")
            return None

        states = self.service.manager.load_state()
        if set(states) != set(CONSOLE_LAYOUTS):
            await reject("Console installation is incomplete; run `/console status` or repair it first.")
            return None
        if any(str(state.guild_id) != str(guild_id) for state in states.values()):
            await reject("Console state belongs to a different Discord server.")
            return None

        console_type = next(
            (
                key for key, state in states.items()
                if str(state.channel_id) == str(channel_id)
            ),
            None,
        )
        if console_type is None:
            await reject("This channel is not one of the tracked Console channels.")
            return None

        channels = {key: str(states[key].channel_id) for key in CONSOLE_LAYOUTS}
        layout = CONSOLE_LAYOUTS[console_type]
        body = "\n".join((f"**{layout.title}**", *layout.compact_body_lines))
        # Ephemeral component tokens are short-lived; unlike the canonical
        # pinned console this View is intentionally not persistent.
        view = ConsoleView(
            console_type,
            nav_urls={
                target: f"https://discord.com/channels/{guild_id}/{channels[target]}"
                for target in CONSOLE_LAYOUTS
            },
            handler=self._action_handler,
            timeout=15 * 60,
        )
        await interaction.response.send_message(
            body,
            view=view,
            ephemeral=True,
        )
        return None

    async def dispose(self) -> None:
        if self.service is not None:
            service, self.service = self.service, None
            await service.dispose()


def register(ctx) -> None:
    runtime = _Runtime()
    ctx.register_command(
        "console",
        runtime.command,
        description="Open or manage persistent Discord consoles",
        args_hint="open|install|update|status|repair",
        platforms=["discord"],
        direct_interaction_handler=runtime.open_interaction,
    )
    ctx.register_hook("platform_ready", runtime.startup)
    ctx.register_disposer(runtime.dispose)
