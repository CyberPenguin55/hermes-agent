"""Discord console plugin public layout and persistent View API."""

from .console import ActionHandler, ConsoleView
from .actions import (
    ConsoleActionRouter,
    ConsoleCommandModal,
    ConsoleConfirmView,
    NewThreadModal,
)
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


def register(ctx) -> None:
    """Expose importable console APIs; deployment wiring remains explicit."""
