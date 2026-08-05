"""discord.py persistent View construction for Discord consoles."""

from __future__ import annotations

from typing import Awaitable, Callable, Mapping, Optional, TypeAlias

import discord

from .layouts import ActionDef, CONSOLE_LAYOUTS, ConsoleLayout

ActionHandler: TypeAlias = Callable[
    [discord.Interaction, str, str], Awaitable[None]
]


class ConsoleActionButton(discord.ui.Button):
    """Action button whose eventual execution handler is dependency-injected."""

    def __init__(
        self,
        console_type: str,
        action: ActionDef,
        handler: Optional[ActionHandler],
        *,
        row: int,
    ) -> None:
        super().__init__(
            label=action.label,
            style=discord.ButtonStyle.secondary,
            custom_id=f"dc:{console_type}:{action.action}",
            disabled=action.disabled,
            row=row,
        )
        self.console_type = console_type
        self.action = action
        self.handler = handler

    async def callback(self, interaction: discord.Interaction) -> None:
        if self.handler is not None and not self.disabled:
            await self.handler(interaction, self.console_type, self.action.action)


class DisabledConsoleButton(discord.ui.Button):
    """A visible disabled placeholder with deliberately no execution callback."""

    def __init__(self, console_type: str, action: ActionDef, *, row: int) -> None:
        super().__init__(
            label=action.label,
            style=discord.ButtonStyle.secondary,
            custom_id=f"dc:{console_type}:{action.action}",
            disabled=True,
            row=row,
        )
        self.console_type = console_type
        self.action = action
        self.handler = None


class ConsoleMoreSelect(discord.ui.Select):
    """Category browser whose eventual handler is dependency-injected."""

    def __init__(
        self,
        console_type: str,
        layout: ConsoleLayout,
        handler: Optional[ActionHandler],
    ) -> None:
        super().__init__(
            custom_id=f"dc:{console_type}:more",
            placeholder=layout.more_menu.placeholder,
            min_values=1,
            max_values=1,
            options=[
                discord.SelectOption(
                    label=category.label,
                    value=category.value,
                    description=category.description,
                )
                for category in layout.more_menu.categories
            ],
            row=3,
        )
        self.console_type = console_type
        self.handler = handler

    async def callback(self, interaction: discord.Interaction) -> None:
        if self.handler is not None:
            await self.handler(interaction, self.console_type, f"more:{self.values[0]}")


class ConsoleView(discord.ui.View):
    """A four-row persistent console View matching design v3 section 4."""

    def __init__(
        self,
        console_type: str,
        *,
        nav_urls: Mapping[str, str],
        handler: Optional[ActionHandler] = None,
        timeout: float | None = None,
    ) -> None:
        super().__init__(timeout=timeout)
        try:
            layout = CONSOLE_LAYOUTS[console_type]
        except KeyError as exc:
            raise ValueError(f"unknown console type: {console_type}") from exc

        for link in layout.nav_links:
            try:
                url = nav_urls[link.target]
            except KeyError as exc:
                raise ValueError(f"missing navigation URL for {link.target}") from exc
            self.add_item(discord.ui.Button(label=link.label, url=url, row=0))

        for action in layout.common_actions:
            self.add_item(ConsoleActionButton(console_type, action, handler, row=1))
        for action in layout.channel_actions:
            button = (
                DisabledConsoleButton(console_type, action, row=2)
                if action.disabled
                else ConsoleActionButton(console_type, action, handler, row=2)
            )
            self.add_item(button)
        self.add_item(ConsoleMoreSelect(console_type, layout, handler))
