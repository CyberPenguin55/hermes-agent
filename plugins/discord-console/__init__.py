"""Discord console plugin public layout and persistent View API."""

from importlib import import_module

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

__all__ = [
    "ActionDef",
    "ActionHandler",
    "CONSOLE_LAYOUTS",
    "ConsoleLayout",
    "ConsoleActionRouter",
    "ConsoleCommandModal",
    "ConsoleConfirmView",
    "ConsoleManager",
    "ConsoleState",
    "ConsoleView",
    "MORE_CATEGORIES",
    "MoreCategory",
    "MoreMenu",
    "NavLink",
    "NewThreadModal",
    "RenderedConsole",
    "STATE_SCHEMA_VERSION",
    "StateUpdater",
    "UpsertResult",
    "layout_hash",
    "render_hash",
]

_ACTION_EXPORTS = {
    "ConsoleActionRouter",
    "ConsoleCommandModal",
    "ConsoleConfirmView",
    "NewThreadModal",
}


def __getattr__(name: str):
    """Load real-discord action classes only when explicitly requested."""

    if name in _ACTION_EXPORTS:
        value = getattr(import_module(f"{__name__}.actions"), name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def register(ctx) -> None:
    """Expose importable console APIs; deployment wiring remains explicit."""
