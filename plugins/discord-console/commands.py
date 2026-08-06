"""Strict parser for the ``/console`` management command."""
from __future__ import annotations

import shlex
from dataclasses import dataclass, field

from .layouts import CONSOLE_LAYOUTS

HELP = (
    "Usage: /console open\n"
    "       /console install home=<id> hermes_ops=<id> mihoyo_wiki=<id> mac_ops=<id> project_dev=<id>\n"
    "       /console install confirm=<token>\n"
    "       /console update | status | repair [confirm=<token>]\n"
    "Open shows a private temporary console in the current tracked channel. "
    "Install requires all configured channel IDs; run it from one of those channels. "
    "Every mutation first returns an exact checklist and confirmation token."
)


class CommandError(ValueError):
    pass


@dataclass(frozen=True)
class ParsedCommand:
    action: str
    channels: dict[str, str] = field(default_factory=dict)
    confirmation: str | None = None


def parse_command(raw: str, *, current_channel_id: str | None = None) -> ParsedCommand:
    try:
        words = shlex.split(raw)
    except ValueError as exc:
        raise CommandError(f"Invalid arguments: {exc}") from exc
    if not words or words[0].lower() in {"help", "-h", "--help"}:
        return ParsedCommand("help")
    action = words.pop(0).lower()
    if action not in {"install", "update", "status", "repair", "open"}:
        raise CommandError(f"Unknown subcommand {action!r}.\n{HELP}")

    values: dict[str, str] = {}
    confirmation = None
    for word in words:
        if "=" not in word:
            raise CommandError(f"Expected key=value, got {word!r}")
        key, value = word.split("=", 1)
        if not value or key in values or (key == "confirm" and confirmation is not None):
            raise CommandError(f"Invalid or duplicate argument {key!r}")
        if key == "confirm":
            confirmation = value
        elif key in CONSOLE_LAYOUTS:
            if not value.isdecimal():
                raise CommandError(f"Channel ID for {key} must be numeric")
            values[key] = value
        else:
            raise CommandError(f"Unknown argument {key!r}")

    if action == "install":
        missing = set(CONSOLE_LAYOUTS) - set(values)
        if missing and not (confirmation and not values):
            raise CommandError("Install requires every mapping: " + ", ".join(sorted(missing)))
        if len(set(values.values())) != len(values):
            raise CommandError("Each console type must map to a distinct channel")
        if (
            values
            and current_channel_id is not None
            and str(current_channel_id) not in values.values()
        ):
            raise CommandError("Run install from one of the four explicitly mapped channels")
    elif values:
        raise CommandError(f"{action} does not accept channel mappings")
    if action in {"status", "open"} and confirmation:
        raise CommandError(f"{action} is read-only and does not accept confirmation")
    return ParsedCommand(action, values, confirmation)


__all__ = ["CommandError", "HELP", "ParsedCommand", "parse_command"]
