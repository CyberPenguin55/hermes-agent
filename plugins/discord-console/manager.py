"""Persistent state and conservative upsert logic for Discord consoles.

This module deliberately knows nothing about a Discord client.  Callers inject
only the message capabilities needed for startup reconciliation; message
creation belongs to the explicit install/repair flows.
"""

from __future__ import annotations

import hashlib
import inspect
import json
from dataclasses import asdict, dataclass, is_dataclass, replace
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping, Optional, TypeAlias

from hermes_constants import get_hermes_home
from utils import atomic_json_write

STATE_SCHEMA_VERSION = 1

FetchMessage: TypeAlias = Callable[[str, str, str], Awaitable[Any]]
EditMessage: TypeAlias = Callable[[Any, Any], Awaitable[Any]]
RenderPayload: TypeAlias = Callable[[str, Any], Any]


@dataclass(frozen=True)
class ConsoleState:
    """Stable identity and rendered-layout metadata for one console message."""

    guild_id: str
    channel_id: str
    message_id: str
    schema_version: int
    layout_hash: str
    console_type: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: Any) -> Optional["ConsoleState"]:
        if not isinstance(value, dict):
            return None
        required = {
            "guild_id",
            "channel_id",
            "message_id",
            "schema_version",
            "layout_hash",
            "console_type",
        }
        if set(value) != required:
            return None
        schema_version = value.get("schema_version")
        if type(schema_version) is not int or schema_version != STATE_SCHEMA_VERSION:
            return None
        if not all(isinstance(value[key], str) for key in required - {"schema_version"}):
            return None
        return cls(**value)


@dataclass(frozen=True)
class UpsertResult:
    """Outcome for one independently reconciled console."""

    status: str
    reason: Optional[str] = None


@dataclass(frozen=True)
class RenderedConsole:
    """Rendered payload plus the JSON-safe inputs that determine it.

    The manager combines ``fingerprint`` with the layout. The payload itself,
    especially a ``discord.ui.View``, is deliberately never hashed.
    """

    payload: Any
    fingerprint: Any


def _jsonable(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return {key: _jsonable(item) for key, item in asdict(value).items()}
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def layout_hash(layout: Any) -> str:
    """Hash all JSON-visible layout data deterministically."""

    encoded = json.dumps(
        _jsonable(layout),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def render_hash(layout: Any, fingerprint: Any) -> str:
    """Hash layout and caller-provided JSON-safe render context canonically."""

    encoded = json.dumps(
        {"layout": _jsonable(layout), "render_context": fingerprint},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _is_not_found(exc: BaseException) -> bool:
    return (
        exc.__class__.__name__ == "NotFound"
        or getattr(exc, "status", None) == 404
        or getattr(exc, "code", None) == 404
    )


class ConsoleManager:
    """Load state and reconcile only messages whose identity is already known."""

    def __init__(
        self,
        *,
        state_path: Optional[Path] = None,
        bot_user_id: Optional[str] = None,
        fetch_message: Optional[FetchMessage] = None,
        edit_message: Optional[EditMessage] = None,
    ) -> None:
        self._state_path = state_path
        self.bot_user_id = None if bot_user_id is None else str(bot_user_id)
        self.fetch_message = fetch_message
        self.edit_message = edit_message

    @property
    def state_path(self) -> Path:
        # Resolve lazily so profile context changes made before an operation are
        # honored rather than captured at module import or manager construction.
        return self._state_path or get_hermes_home() / "gateway" / "discord_console_state.json"

    def load_state(self) -> dict[str, ConsoleState]:
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, UnicodeDecodeError, json.JSONDecodeError):
            return {}
        if (
            not isinstance(raw, dict)
            or type(raw.get("schema_version")) is not int
            or raw["schema_version"] != STATE_SCHEMA_VERSION
        ):
            return {}
        consoles = raw.get("consoles")
        if not isinstance(consoles, dict):
            return {}

        result: dict[str, ConsoleState] = {}
        for key, value in consoles.items():
            state = ConsoleState.from_dict(value)
            if state is not None and key == state.console_type:
                result[key] = state
        return result

    def write_state(self, states: Mapping[str, ConsoleState]) -> None:
        payload = {
            "schema_version": STATE_SCHEMA_VERSION,
            "consoles": {
                name: state.to_dict()
                for name, state in sorted(states.items())
            },
        }
        atomic_json_write(self.state_path, payload, sort_keys=True)

    async def upsert(
        self,
        layouts: Mapping[str, Any],
        render_payload: RenderPayload,
    ) -> dict[str, UpsertResult]:
        """Reconcile tracked messages without ever creating a Discord message.

        Each item is isolated.  Failed, missing, or foreign-authored messages
        retain their exact old persisted state so install/repair can make the
        later, explicit decision to create or replace them.
        """

        states = self.load_state()
        updated_states = dict(states)
        results: dict[str, UpsertResult] = {}
        changed = False

        for console_type, layout in layouts.items():
            old = states.get(console_type)
            if old is None:
                results[console_type] = UpsertResult("stale", "untracked")
                continue
            if self.fetch_message is None or self.edit_message is None or self.bot_user_id is None:
                results[console_type] = UpsertResult("failed", "capability-unavailable")
                continue

            try:
                message = await self.fetch_message(
                    old.guild_id, old.channel_id, old.message_id
                )
            except Exception as exc:
                if _is_not_found(exc):
                    results[console_type] = UpsertResult("stale", "missing")
                else:
                    results[console_type] = UpsertResult("failed", "fetch-failed")
                continue

            if message is None:
                results[console_type] = UpsertResult("stale", "missing")
                continue
            author_id = getattr(getattr(message, "author", None), "id", None)
            if author_id is None or str(author_id) != self.bot_user_id:
                results[console_type] = UpsertResult("stale", "wrong-author")
                continue

            try:
                rendered = render_payload(console_type, layout)
                if inspect.isawaitable(rendered):
                    rendered = await rendered
            except Exception:
                results[console_type] = UpsertResult("failed", "renderer-failed")
                continue

            if isinstance(rendered, RenderedConsole):
                payload = rendered.payload
                try:
                    digest = render_hash(layout, rendered.fingerprint)
                except (TypeError, ValueError, OverflowError):
                    results[console_type] = UpsertResult("failed", "fingerprint-failed")
                    continue
            else:
                # Compatibility for payloads whose complete semantics are the
                # layout. Context-sensitive renderers return RenderedConsole.
                payload = rendered
                digest = layout_hash(layout)

            if old.layout_hash == digest:
                results[console_type] = UpsertResult("unchanged")
                continue

            try:
                await self.edit_message(message, payload)
            except Exception:
                results[console_type] = UpsertResult("failed", "edit-failed")
                continue

            updated_states[console_type] = replace(old, layout_hash=digest)
            changed = True
            results[console_type] = UpsertResult("updated")

        if changed:
            self.write_state(updated_states)
        return results


__all__ = [
    "ConsoleManager",
    "ConsoleState",
    "EditMessage",
    "FetchMessage",
    "RenderedConsole",
    "RenderPayload",
    "STATE_SCHEMA_VERSION",
    "UpsertResult",
    "layout_hash",
    "render_hash",
]
