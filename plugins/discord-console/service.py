"""Confirmed Discord console management workflows.

The service depends only on :class:`DiscordConsoleCapability`; it never sees a
Discord client.  Network operations are isolated per target and successful
state changes are merged in one atomic write.
"""
from __future__ import annotations

import asyncio
import inspect
import re
import secrets
import shlex
import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Protocol

from .commands import CommandError, HELP, ParsedCommand, parse_command
from .console import ConsoleView
from .layouts import CONSOLE_LAYOUTS, ConsoleLayout
from .manager import ConsoleManager, ConsoleState, RenderedConsole, UpsertResult, render_hash


class DiscordConsoleCapability(Protocol):
    bot_user_id: str

    async def fetch_message(self, guild_id: str, channel_id: str, message_id: str) -> Any: ...
    async def edit_message(self, message: Any, payload: Any) -> Any: ...
    async def create_message(self, guild_id: str, channel_id: str, payload: Any) -> Any: ...
    async def find_console_message(
        self, guild_id: str, channel_id: str, custom_id_prefix: str
    ) -> Any | None: ...
    async def pin_message(self, message: Any) -> None: ...
    def register_persistent_view(self, factory, *, message_id: str, custom_id_prefix: str) -> Any: ...
    def unregister_persistent_view(self, registration: Any) -> Any: ...


@dataclass(frozen=True)
class ConsolePayload:
    content: str
    view: Any


@dataclass(frozen=True)
class CommandResult:
    text: str
    ok: bool = True
    token: str | None = None


_LABELS = {
    "home": "Home",
    "hermes_ops": "Hermes 运维",
    "mihoyo_wiki": "mihoyo-wiki",
    "mac_ops": "Mac 运维",
    "project_dev": "项目开发",
}

_CONFIRMATION_ERROR = "Invalid, expired, or mismatched confirmation token"
_RAW_CONFIRMATION = re.compile(r"confirm\s*=\s*['\"]?([A-Za-z0-9_-]+)")
ConfirmationRecord = tuple[
    float, tuple[str, tuple[tuple[str, str], ...], str, str]
]


def _raw_confirmation_tokens(raw: str) -> list[str]:
    """Extract every confirmation candidate before strict command parsing."""
    try:
        words = shlex.split(raw)
    except ValueError:
        # Even malformed quoting must burn any adjacent outstanding token.
        return _RAW_CONFIRMATION.findall(raw)
    tokens = []
    for word in words:
        if "=" not in word:
            continue
        key, value = word.split("=", 1)
        if key == "confirm" and value:
            tokens.append(value)
    return tokens


def _is_missing(exc: BaseException) -> bool:
    return (
        type(exc).__name__ == "NotFound"
        or getattr(exc, "status", None) == 404
        or getattr(exc, "code", None) == 404
    )


class ConsoleService:
    def __init__(
        self, capability: DiscordConsoleCapability, *, state_path: Path | None = None,
        clock=time.monotonic, confirmation_ttl: float = 15 * 60,
        confirmation_capacity: int = 128,
    ):
        self.capability = capability
        self.manager = ConsoleManager(
            state_path=state_path,
            bot_user_id=str(capability.bot_user_id),
            fetch_message=capability.fetch_message,
            edit_message=capability.edit_message,
        )
        self._clock = clock
        self._confirmation_ttl = confirmation_ttl
        self._confirmation_capacity = max(1, confirmation_capacity)
        self._confirmations: OrderedDict[str, ConfirmationRecord] = OrderedDict()
        self._mutation_lock = asyncio.Lock()
        self._registrations: list[Any] = []
        self._disposed = False

    def _nav_urls(self, channels: Mapping[str, str], guild_id: str) -> dict[str, str]:
        return {
            target: f"https://discord.com/channels/{guild_id}/{channels[target]}"
            for target in CONSOLE_LAYOUTS
        }

    def _render(self, console_type: str, channels: Mapping[str, str], guild_id: str) -> RenderedConsole:
        layout = CONSOLE_LAYOUTS[console_type]
        handler = getattr(self.capability, "action_handler", None)
        view = ConsoleView(
            console_type,
            nav_urls=self._nav_urls(channels, guild_id),
            handler=handler,
        )
        body = "\n".join((f"**{layout.title}**", *layout.compact_body_lines))
        fingerprint = {
            "guild_id": str(guild_id),
            "channels": {key: str(channels[key]) for key in sorted(channels)},
        }
        return RenderedConsole(ConsolePayload(body, view), fingerprint)

    def _digest(self, console_type: str, channels: Mapping[str, str], guild_id: str) -> str:
        rendered = self._render(console_type, channels, guild_id)
        return render_hash(CONSOLE_LAYOUTS[console_type], rendered.fingerprint)

    def _plan(self, action: str, channels: Mapping[str, str], guild_id: str, user_id: str) -> CommandResult:
        identity = tuple((key, str(channels[key])) for key in CONSOLE_LAYOUTS)
        token = secrets.token_urlsafe(18)
        now = self._clock()
        self._confirmations[token] = (
            now + self._confirmation_ttl,
            (str(action), identity, str(guild_id), str(user_id)),
        )
        while len(self._confirmations) > self._confirmation_capacity:
            self._confirmations.popitem(last=False)
        lines = [f"{action.upper()} plan — no Discord messages have been changed:"]
        lines.extend(f"- {_LABELS[key]} → <#{channel_id}>" for key, channel_id in identity)
        lines.append(f"Confirm this exact per-target checklist with `/console {action} confirm={token}`")
        return CommandResult("\n".join(lines), token=token)

    def _consume(
        self, saved: ConfirmationRecord | None, parsed: ParsedCommand,
        guild_id: str, user_id: str, current_channel_id: str,
    ) -> Mapping[str, str]:
        if saved is None:
            raise CommandError(_CONFIRMATION_ERROR)
        expires_at, expected = saved
        expected_action, expected_identity, expected_guild, expected_user = expected
        restored = dict(expected_identity)
        if (
            self._clock() > expires_at
            or expected_action != str(parsed.action)
            or expected_guild != str(guild_id)
            or expected_user != str(user_id)
            or str(current_channel_id) not in restored.values()
            or (parsed.channels and {
                str(key): str(value) for key, value in parsed.channels.items()
            } != restored)
        ):
            raise CommandError(_CONFIRMATION_ERROR)
        return restored

    async def execute(
        self, raw: str, *, guild_id: str, current_channel_id: str,
        invoker_user_id: str = "",
    ) -> CommandResult:
        raw_tokens = _raw_confirmation_tokens(raw)
        if raw_tokens:
            # Confirmation attempts are one-shot even when parsing fails.  Pop
            # under the mutation lock before parser or persisted-state access.
            async with self._mutation_lock:
                saved_records = [
                    saved
                    for token in dict.fromkeys(raw_tokens)
                    if (saved := self._confirmations.pop(token, None)) is not None
                ]
                if len(raw_tokens) != 1 or len(saved_records) != 1:
                    return CommandResult(_CONFIRMATION_ERROR, ok=False)
                try:
                    parsed = parse_command(raw, current_channel_id=current_channel_id)
                    if parsed.confirmation != raw_tokens[0]:
                        return CommandResult(_CONFIRMATION_ERROR, ok=False)
                    return await self._execute_mutation(
                        parsed, str(guild_id), str(invoker_user_id),
                        str(current_channel_id), saved_confirmation=saved_records[0],
                    )
                except CommandError:
                    return CommandResult(_CONFIRMATION_ERROR, ok=False)
        try:
            parsed = parse_command(raw, current_channel_id=current_channel_id)
            if parsed.action == "help":
                return CommandResult(HELP)
            if parsed.action == "open":
                return CommandResult(
                    "Use the Discord slash command `/console open` to show a private temporary console.",
                    ok=False,
                )
            if parsed.action == "status":
                return await self.status(str(guild_id))
            return await self._execute_mutation(
                parsed, str(guild_id), str(invoker_user_id), str(current_channel_id)
            )
        except CommandError as exc:
            return CommandResult(str(exc), ok=False)

    async def _execute_mutation(
        self, parsed: ParsedCommand, guild_id: str, invoker_user_id: str,
        current_channel_id: str,
        *, saved_confirmation: ConfirmationRecord | None = None,
    ) -> CommandResult:
        # Authenticate and consume confirmation attempts before persisted state
        # access so invalid tokens cannot probe state shape or guild ownership.
        if parsed.confirmation:
            channels = self._consume(
                saved_confirmation, parsed, guild_id, invoker_user_id,
                current_channel_id,
            )
            states = self.manager.load_state()
            if parsed.action in {"update", "repair"}:
                current_mapping = (
                    {key: states[key].channel_id for key in CONSOLE_LAYOUTS}
                    if set(states) == set(CONSOLE_LAYOUTS) else None
                )
                if (
                    current_mapping != dict(channels)
                    or any(state.guild_id != guild_id for state in states.values())
                ):
                    return CommandResult("Confirmation rejected: state changed", ok=False)
            if parsed.action == "install":
                return await self.install(channels, guild_id)
            if parsed.action == "update":
                return await self.update(channels, guild_id)
            return await self.repair(channels, guild_id)

        states = self.manager.load_state()
        foreign = [key for key, state in states.items() if state.guild_id != guild_id]
        if foreign:
            return CommandResult(
                "\n".join(f"{key}: failed/guild-mismatch" for key in foreign),
                ok=False,
            )
        if parsed.action == "install":
            channels = parsed.channels
        else:
            if set(states) != set(CONSOLE_LAYOUTS):
                return CommandResult(
                    f"{parsed.action} requires four tracked consoles; run /console install first.",
                    ok=False,
                )
            channels = {key: states[key].channel_id for key in CONSOLE_LAYOUTS}

        return self._plan(parsed.action, channels, guild_id, invoker_user_id)

    async def _fetch_owned(self, state: ConsoleState) -> tuple[Any | None, str]:
        try:
            message = await self.capability.fetch_message(
                state.guild_id, state.channel_id, state.message_id
            )
        except Exception as exc:
            return (None, "missing" if _is_missing(exc) else "fetch-failed")
        if message is None:
            return None, "missing"
        author_id = getattr(getattr(message, "author", None), "id", None)
        if author_id is None or str(author_id) != str(self.capability.bot_user_id):
            return None, "wrong-author"
        return message, "ok"

    async def _find_owned(
        self, guild_id: str, channel_id: str, console_type: str,
    ) -> tuple[Any | None, str]:
        try:
            message = await self.capability.find_console_message(
                str(guild_id), str(channel_id), f"dc:{console_type}:"
            )
        except Exception:
            return None, "find-failed"
        if message is None:
            return None, "missing"
        author_id = getattr(getattr(message, "author", None), "id", None)
        if author_id is None or str(author_id) != str(self.capability.bot_user_id):
            return None, "wrong-author"
        return message, "ok"

    @staticmethod
    def _is_pinned(message: Any) -> bool:
        """Use Discord's fetched message state as the pin source of truth."""
        return getattr(message, "pinned", False) is True

    async def _ensure_pinned(self, message: Any) -> bool:
        if self._is_pinned(message):
            return True
        try:
            await self.capability.pin_message(message)
        except Exception:
            return False
        # discord.py may not refresh Message.pinned in-place. A successful
        # request is sufficient now; the next fetch verifies server state.
        return True

    async def install(self, channels: Mapping[str, str], guild_id: str) -> CommandResult:
        old_states = self.manager.load_state()
        updates: dict[str, ConsoleState] = {}
        lines: list[str] = []
        mismatches = [
            console_type for console_type, old in old_states.items()
            if old.guild_id != str(guild_id)
            or old.channel_id != str(channels.get(console_type, ""))
        ]
        if mismatches:
            return CommandResult(
                "\n".join(f"{key}: failed/channel-mismatch" for key in mismatches),
                ok=False,
            )
        for console_type in CONSOLE_LAYOUTS:
            old = old_states.get(console_type)
            if old is not None:
                message, reason = await self._fetch_owned(old)
                if reason == "wrong-author":
                    lines.append(f"{console_type}: failed/wrong-author")
                    continue
                if reason == "ok":
                    try:
                        rendered = self._render(console_type, channels, guild_id)
                        await self.capability.edit_message(message, rendered.payload)
                    except Exception:
                        lines.append(f"{console_type}: failed/edit-failed")
                        continue
                    updates[console_type] = ConsoleState(
                        guild_id, str(channels[console_type]), old.message_id, old.schema_version,
                        self._digest(console_type, channels, guild_id), console_type,
                    )
                    if await self._ensure_pinned(message):
                        lines.append(f"{console_type}: updated+pinned")
                    else:
                        lines.append(f"{console_type}: updated/failed-pin (tracked for safe retry)")
                    continue
                # Missing tracked messages are intentionally not recreated by install.
                lines.append(f"{console_type}: stale/{reason}; use repair")
                continue
            rendered = self._render(console_type, channels, guild_id)
            message, find_reason = await self._find_owned(
                guild_id, str(channels[console_type]), console_type
            )
            if find_reason not in {"ok", "missing"}:
                lines.append(f"{console_type}: failed/{find_reason}")
                continue
            if find_reason == "ok":
                try:
                    await self.capability.edit_message(message, rendered.payload)
                except Exception:
                    lines.append(f"{console_type}: failed/edit-failed")
                    continue
                outcome = "reused+pinned"
            else:
                try:
                    message = await self.capability.create_message(
                        guild_id, str(channels[console_type]), rendered.payload
                    )
                except Exception:
                    lines.append(f"{console_type}: failed/create-failed")
                    continue
                outcome = "installed+pinned"
            updates[console_type] = ConsoleState(
                guild_id, str(channels[console_type]), str(message.id), 1,
                self._digest(console_type, channels, guild_id), console_type,
            )
            if not await self._ensure_pinned(message):
                lines.append(f"{console_type}: created/failed-pin (tracked for safe retry)")
            else:
                lines.append(f"{console_type}: {outcome}")
        if updates:
            try:
                self.manager.update_state(lambda current: {**current, **updates})
            except Exception:
                lines.append("state: failed/state-write")
        return CommandResult("\n".join(lines), ok=all("failed" not in line and "stale" not in line for line in lines))

    async def update(self, channels: Mapping[str, str], guild_id: str) -> CommandResult:
        async def render(console_type: str, layout: ConsoleLayout) -> RenderedConsole:
            return self._render(console_type, channels, guild_id)

        try:
            results = await self.manager.upsert(CONSOLE_LAYOUTS, render)
        except Exception:
            return CommandResult("state: failed/state-write", ok=False)
        lines = []
        for key, result in results.items():
            status = "failed" if result.reason == "wrong-author" else result.status
            if result.reason:
                status += f"/{result.reason}"
            lines.append(f"{key}: {status}")
        return CommandResult("\n".join(lines), ok=all(r.status in {"updated", "unchanged"} for r in results.values()))

    async def repair(self, channels: Mapping[str, str], guild_id: str) -> CommandResult:
        states = self.manager.load_state()
        updates: dict[str, ConsoleState] = {}
        lines = []
        for console_type in CONSOLE_LAYOUTS:
            old = states[console_type]
            message, reason = await self._fetch_owned(old)
            if reason == "ok":
                if await self._ensure_pinned(message):
                    lines.append(f"{console_type}: healthy+pinned")
                else:
                    lines.append(f"{console_type}: healthy/failed-pin (tracked for safe retry)")
                continue
            if reason == "wrong-author":
                lines.append(f"{console_type}: failed/wrong-author")
                continue
            if reason == "fetch-failed":
                lines.append(f"{console_type}: failed/fetch-failed")
                continue
            rendered = self._render(console_type, channels, guild_id)
            message, find_reason = await self._find_owned(
                guild_id, old.channel_id, console_type
            )
            if find_reason not in {"ok", "missing"}:
                lines.append(f"{console_type}: failed/{find_reason}")
                continue
            if find_reason == "ok":
                try:
                    await self.capability.edit_message(message, rendered.payload)
                except Exception:
                    lines.append(f"{console_type}: failed/edit-failed")
                    continue
            else:
                try:
                    message = await self.capability.create_message(
                        guild_id, old.channel_id, rendered.payload
                    )
                except Exception:
                    lines.append(f"{console_type}: failed/create-failed")
                    continue
            updates[console_type] = ConsoleState(
                guild_id, old.channel_id, str(message.id), old.schema_version,
                self._digest(console_type, channels, guild_id), console_type,
            )
            if not await self._ensure_pinned(message):
                lines.append(f"{console_type}: repaired/failed-pin (tracked)")
            else:
                lines.append(f"{console_type}: repaired")
        if updates:
            try:
                self.manager.update_state(lambda current: {**current, **updates})
            except Exception:
                lines.append("state: failed/state-write")
        return CommandResult("\n".join(lines), ok=all("failed" not in line for line in lines))

    async def status(self, guild_id: str) -> CommandResult:
        states = self.manager.load_state()
        if any(state.guild_id != str(guild_id) for state in states.values()):
            # Status is a read boundary too: do not probe or disclose persisted
            # Discord identities when any part of the console set is foreign.
            return CommandResult("status unavailable: guild-mismatch", ok=False)
        channels = {key: state.channel_id for key, state in states.items()}
        lines = []
        for console_type in CONSOLE_LAYOUTS:
            state = states.get(console_type)
            if state is None:
                lines.append(f"{console_type}: identity=untracked fetch=stale layout=stale pin=unknown")
                continue
            identity = "match" if state.guild_id == guild_id and state.console_type == console_type else "mismatch"
            message, reason = await self._fetch_owned(state)
            fetch = "ok" if reason == "ok" else f"stale/{reason}"
            pin = "pinned" if reason == "ok" and self._is_pinned(message) else "pending"
            if set(channels) == set(CONSOLE_LAYOUTS):
                expected = self._digest(console_type, channels, state.guild_id)
                layout = "match" if expected == state.layout_hash else "stale"
            else:
                layout = "stale"
            lines.append(
                f"{console_type}: channel={state.channel_id} message={state.message_id} "
                f"identity={identity} fetch={fetch} layout={layout} pin={pin}"
            )
        return CommandResult(
            "\n".join(lines),
            ok=all(
                "stale" not in line and "mismatch" not in line and "pin=pending" not in line
                for line in lines
            ),
        )

    async def restore(self) -> dict[str, UpsertResult]:
        """Reconcile owned tracked messages, then register only safe results."""
        states = self.manager.load_state()
        channels = {key: state.channel_id for key, state in states.items()}
        results: dict[str, UpsertResult] = {}
        if set(channels) != set(CONSOLE_LAYOUTS):
            return {key: UpsertResult("stale", "incomplete-state") for key in CONSOLE_LAYOUTS}
        if len({state.guild_id for state in states.values()}) != 1:
            return {key: UpsertResult("stale", "guild-mismatch") for key in CONSOLE_LAYOUTS}
        async def render(console_type: str, layout: ConsoleLayout) -> RenderedConsole:
            return self._render(console_type, channels, states[console_type].guild_id)

        reconciled = await self.manager.upsert(CONSOLE_LAYOUTS, render)
        for console_type, state in states.items():
            result = reconciled[console_type]
            if result.status not in {"updated", "unchanged"}:
                results[console_type] = result
                continue
            factory = lambda ct=console_type, gid=state.guild_id: self._render(ct, channels, gid).payload.view
            try:
                registration = self.capability.register_persistent_view(
                    factory, message_id=state.message_id, custom_id_prefix=f"dc:{console_type}:"
                )
            except Exception:
                results[console_type] = UpsertResult("failed", "registration-failed")
                continue
            self._registrations.append(registration)
            message, reason = await self._fetch_owned(state)
            if reason != "ok":
                results[console_type] = UpsertResult("registered", f"pin-{reason}")
            elif not self._is_pinned(message):
                results[console_type] = UpsertResult("registered", "pin-pending")
            else:
                results[console_type] = UpsertResult("registered")
        return results

    async def dispose(self) -> None:
        if self._disposed:
            return
        self._disposed = True
        registrations, self._registrations = self._registrations, []
        for registration in registrations:
            try:
                result = self.capability.unregister_persistent_view(registration)
                if inspect.isawaitable(result):
                    await result
            except Exception:
                continue
        self._confirmations.clear()


__all__ = [
    "CommandResult", "ConsolePayload", "ConsoleService", "DiscordConsoleCapability",
]
