"""Discord console plugin public layout and persistent View API."""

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

__all__ = [
    "ActionDef",
    "ActionHandler",
    "CONSOLE_LAYOUTS",
    "ConsoleLayout",
    "ConsoleView",
    "MORE_CATEGORIES",
    "MoreCategory",
    "MoreMenu",
    "NavLink",
]


def register(ctx) -> None:
    """Expose importable APIs only; runtime wiring arrives in a later phase."""
