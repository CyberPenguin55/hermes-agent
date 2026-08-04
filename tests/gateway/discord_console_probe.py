"""Isolated real-discord.py probe support for console tests."""
from __future__ import annotations

import subprocess
import sys
import textwrap

PREAMBLE = r'''
import asyncio
import importlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
import discord

actions = importlib.import_module("plugins.discord-console.actions")
ConsoleActionRouter = actions.ConsoleActionRouter
ConsoleCommandModal = actions.ConsoleCommandModal
NewThreadModal = actions.NewThreadModal
BranchThreadModal = actions.BranchThreadModal
DiscordAdapter = importlib.import_module("plugins.platforms.discord.adapter").DiscordAdapter

class Response:
    def __init__(self, done=False):
        self.sent, self.modals, self.edits, self.deferred = [], [], [], []
        self.done = done
    def is_done(self): return self.done
    def _respond(self):
        if self.done: raise discord.InteractionResponded(SimpleNamespace())
        self.done = True
    async def send_message(self, content=None, **kwargs): self._respond(); self.sent.append((content, kwargs))
    async def send_modal(self, modal): self._respond(); self.modals.append(modal)
    async def edit_message(self, **kwargs): self._respond(); self.edits.append(kwargs)
    async def defer(self, **kwargs): self._respond(); self.deferred.append(kwargs)

class Followup:
    def __init__(self): self.sent = []
    async def send(self, content=None, **kwargs): self.sent.append((content, kwargs))

class Adapter:
    def __init__(self, allowed=True):
        self.allowed, self.auth, self.dispatched, self.threads = allowed, [], [], []
    async def check_console_authorization(self, interaction, command):
        self.auth.append(command)
        if not self.allowed:
            await interaction.response.send_message("not authorized", ephemeral=True)
        return self.allowed
    async def dispatch_console_command(self, interaction, command):
        if not await self.check_console_authorization(interaction, command): return False
        self.dispatched.append((interaction, command)); return True
    async def dispatch_console_component_command(self, interaction, command):
        return await self.dispatch_console_command(interaction, command)
    async def open_thread(self, interaction, name, message="", auto_archive_duration=1440):
        if not await self.check_console_authorization(interaction, "/thread"): return False
        self.threads.append((interaction, name, message, auto_archive_duration)); return True

def interaction(user_id=7, response_done=False, with_followup=True):
    value = SimpleNamespace(response=Response(response_done), user=SimpleNamespace(id=user_id, display_name="Penguin"),
                            channel=SimpleNamespace(id=123), channel_id=123)
    if with_followup: value.followup = Followup()
    return value
'''


def probe(source: str) -> None:
    result = subprocess.run(
        [sys.executable, "-c", PREAMBLE + "\n" + textwrap.dedent(source)],
        capture_output=True, text=True, check=False, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
