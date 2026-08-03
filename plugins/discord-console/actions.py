"""Discord console action routing, modals, and local confirmations."""
from __future__ import annotations

from typing import Any

import discord

from .layouts import CONSOLE_LAYOUTS, MORE_CATEGORIES


_MODAL_COMMANDS = {
    "background": "/background",
    "background-check": "/background",
    "queue": "/queue",
    "steer": "/steer",
}
_CONFIRMATIONS = {
    "new": (
        "/new",
        "Start a new current conversation? The existing history remains available, but the active session will change.",
    ),
    "restart": (
        "/restart",
        "Restart Hermes Gateway? Running work will enter the normal drain flow before restart.",
    ),
    "debug": (
        "/debug",
        "Run diagnostics? The debug command may upload logs, configuration diagnostics, and system information for support.",
    ),
}
_MORE_BY_VALUE = {category.value: category for category in MORE_CATEGORIES}


class ConsoleCommandModal(discord.ui.Modal):
    """Collect one required prompt and dispatch it as a Gateway command."""

    prompt = discord.ui.TextInput(
        label="Prompt",
        style=discord.TextStyle.paragraph,
        required=True,
        max_length=4000,
    )

    def __init__(self, adapter: Any, command: str, *, title: str) -> None:
        super().__init__(title=title)
        self.adapter = adapter
        self.command = command

    async def on_submit(self, interaction: discord.Interaction) -> None:
        value = str(self.prompt.value or "").strip()
        if not value:
            await interaction.response.send_message(
                "Please enter a non-empty prompt.", ephemeral=True,
            )
            return
        await self.adapter.dispatch_console_command(
            interaction, f"{self.command} {value}",
        )


class NewThreadModal(discord.ui.Modal):
    """Collect native Discord thread parameters without emulating /new."""

    thread_name = discord.ui.TextInput(
        label="Thread name", required=True, max_length=100,
    )
    starter = discord.ui.TextInput(
        label="Optional first message",
        style=discord.TextStyle.paragraph,
        required=False,
        max_length=4000,
    )

    def __init__(self, adapter: Any) -> None:
        super().__init__(title="Create a new Thread")
        self.adapter = adapter

    async def on_submit(self, interaction: discord.Interaction) -> None:
        name = str(self.thread_name.value or "").strip()
        if not name:
            await interaction.response.send_message(
                "Please enter a non-empty thread name.", ephemeral=True,
            )
            return
        starter = str(self.starter.value or "").strip()
        await self.adapter.open_thread(interaction, name, starter, 1440)


class ConsoleConfirmView(discord.ui.View):
    """Single-use, invoker-bound confirmation for a console command."""

    def __init__(self, adapter: Any, command: str, user_id: str) -> None:
        super().__init__(timeout=300)
        self.adapter = adapter
        self.command = command
        self.user_id = user_id
        self.resolved = False

    async def _authorize_invoker(self, interaction: discord.Interaction) -> bool:
        if str(getattr(getattr(interaction, "user", None), "id", "")) == self.user_id:
            return True
        await interaction.response.send_message(
            "Only the user who opened this confirmation can answer it.",
            ephemeral=True,
        )
        return False

    def _finish(self) -> None:
        self.resolved = True
        for child in self.children:
            child.disabled = True
        self.stop()

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.danger)
    async def confirm(
        self, interaction: discord.Interaction, button: discord.ui.Button,
    ) -> None:
        if self.resolved or not await self._authorize_invoker(interaction):
            return
        self._finish()
        await self.adapter.dispatch_console_command(interaction, self.command)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(
        self, interaction: discord.Interaction, button: discord.ui.Button,
    ) -> None:
        if self.resolved or not await self._authorize_invoker(interaction):
            return
        self._finish()
        await interaction.response.edit_message(content="Cancelled.", view=self)


class ConsoleActionRouter:
    """Route persistent console component actions through narrow adapter APIs."""

    def __init__(self, adapter: Any) -> None:
        self.adapter = adapter

    async def __call__(
        self, interaction: discord.Interaction, console_type: str, action: str,
    ) -> None:
        layout = CONSOLE_LAYOUTS.get(console_type)
        if layout is None:
            return
        allowed_actions = {
            item.action: item
            for item in (*layout.common_actions, *layout.channel_actions)
        }
        is_more = action.startswith("more:")
        if not is_more and action not in allowed_actions:
            await interaction.response.send_message(
                "Unknown console action.", ephemeral=True,
            )
            return
        if not is_more and allowed_actions[action].disabled:
            return

        if is_more:
            if not await self.adapter.check_console_authorization(interaction, "/help"):
                return
            category = _MORE_BY_VALUE.get(action.partition(":")[2])
            if category is None:
                await interaction.response.send_message(
                    "Unknown command category.", ephemeral=True,
                )
                return
            commands = "\n".join(f"• `/{command}`" for command in category.commands)
            await interaction.response.send_message(
                f"**{category.label}** — {category.description}\n{commands}\n\n"
                "Use Discord slash commands to view arguments and run one.",
                ephemeral=True,
            )
            return

        if action in _MODAL_COMMANDS:
            command = _MODAL_COMMANDS[action]
            if not await self.adapter.check_console_authorization(interaction, command):
                return
            await interaction.response.send_modal(
                ConsoleCommandModal(self.adapter, command, title=f"Run {command}"),
            )
            return

        if action == "new-thread":
            if not await self.adapter.check_console_authorization(interaction, "/thread"):
                return
            await interaction.response.send_modal(NewThreadModal(self.adapter))
            return

        confirmation = _CONFIRMATIONS.get(action)
        if confirmation is not None:
            command, preview = confirmation
            if not await self.adapter.check_console_authorization(interaction, command):
                return
            user_id = str(getattr(getattr(interaction, "user", None), "id", ""))
            await interaction.response.send_message(
                preview,
                view=ConsoleConfirmView(self.adapter, command, user_id),
                ephemeral=True,
            )
            return

        command = allowed_actions[action].command
        if command is not None:
            await self.adapter.dispatch_console_command(interaction, command)
            return
        await interaction.response.send_message(
            "Unknown console action.", ephemeral=True,
        )
