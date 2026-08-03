"""Contract tests for the static Discord console layouts and persistent Views."""

from __future__ import annotations

import importlib
import importlib.metadata
import inspect
import sys

import pytest

# gateway/conftest.py supplies a lightweight fallback when discord.py is absent.
# This contract deliberately loads 2.7.1, then restores the suite's module
# table so unrelated gateway tests continue using their established fallback.
_saved_discord_modules = {
    name: module
    for name, module in sys.modules.items()
    if name == "discord" or name.startswith("discord.")
}
for _name in _saved_discord_modules:
    del sys.modules[_name]
discord = importlib.import_module("discord")
assert importlib.metadata.version("discord.py") == "2.7.1"

console_plugin = importlib.import_module("plugins.discord-console")
for _name in tuple(sys.modules):
    if _name == "discord" or _name.startswith("discord."):
        del sys.modules[_name]
sys.modules.update(_saved_discord_modules)
ActionDef = console_plugin.ActionDef
CONSOLE_LAYOUTS = console_plugin.CONSOLE_LAYOUTS
ConsoleView = console_plugin.ConsoleView
MORE_CATEGORIES = console_plugin.MORE_CATEGORIES

NAV_URLS = {
    "home": "https://discord.com/channels/1/10",
    "hermes_ops": "https://discord.com/channels/1/20",
    "mihoyo_wiki": "https://discord.com/channels/1/30",
    "mac_ops": "https://discord.com/channels/1/40",
}

EXPECTED_NAV = {
    "home": ("Hermes 运维", "mihoyo-wiki", "Mac 运维"),
    "hermes_ops": ("Home", "mihoyo-wiki", "Mac 运维"),
    "mihoyo_wiki": ("Home", "Hermes 运维", "Mac 运维"),
    "mac_ops": ("Home", "Hermes 运维", "mihoyo-wiki"),
}
EXPECTED_COMMON = ("模型", "用量", "状态", "任务", "停止")
EXPECTED_CHANNEL = {
    "home": ("新会话", "历史会话", "后台任务"),
    "hermes_ops": ("新 Thread", "平台状态", "诊断", "重启"),
    "mihoyo_wiki": ("新 Thread", "分支 Thread", "后台任务", "追加队列", "调整方向"),
    "mac_ops": ("新 Thread", "后台检查", "重试", "追加队列", "调整方向"),
}
EXPECTED_MORE = {
    "会话与历史": ("new", "sessions", "resume", "title", "retry", "undo", "compress"),
    "运行中控制": ("queue", "steer", "background", "agents", "stop"),
    "模型与显示": ("model", "reasoning", "fast", "footer", "voice"),
    "Hermes 管理": ("platform", "reload-mcp", "reload-skills", "restart", "update", "debug"),
    "信息": ("usage", "status", "profile", "version", "whoami", "help", "commands"),
}


def _rows(view):
    rows = {}
    for child in view.children:
        rows.setdefault(child.row, []).append(child)
    return rows


@pytest.mark.parametrize("console_type", tuple(EXPECTED_CHANNEL))
def test_real_discord_view_matches_design_v3_four_row_layout(console_type):
    view = ConsoleView(console_type, nav_urls=NAV_URLS)
    rows = _rows(view)

    assert view.timeout is None
    assert tuple(rows) == (0, 1, 2, 3)
    assert tuple(item.label for item in rows[0]) == EXPECTED_NAV[console_type]
    assert all(isinstance(item, discord.ui.Button) for item in rows[0])
    assert all(item.style is discord.ButtonStyle.link for item in rows[0])
    assert all(item.url and item.custom_id is None for item in rows[0])

    assert tuple(item.label for item in rows[1]) == EXPECTED_COMMON
    assert len(rows[1]) == 5
    assert tuple(item.label for item in rows[2]) == EXPECTED_CHANNEL[console_type]
    for item in (*rows[1], *rows[2]):
        assert isinstance(item, discord.ui.Button)
        assert item.custom_id == f"dc:{console_type}:{item.action.action}"

    assert len(rows[3]) == 1
    more = rows[3][0]
    assert isinstance(more, discord.ui.Select)
    assert more.custom_id == f"dc:{console_type}:more"
    assert tuple(option.label for option in more.options) == tuple(EXPECTED_MORE)


def test_layouts_and_more_information_architecture_match_design_v3():
    assert tuple(CONSOLE_LAYOUTS) == tuple(EXPECTED_CHANNEL)
    assert {category.label: category.commands for category in MORE_CATEGORIES} == EXPECTED_MORE
    all_more_commands = {command for commands in EXPECTED_MORE.values() for command in commands}
    assert all_more_commands.isdisjoint({"yolo", "approve", "deny", "sethome"})

    for console_type, layout in CONSOLE_LAYOUTS.items():
        assert tuple(link.label for link in layout.nav_links) == EXPECTED_NAV[console_type]
        assert tuple(action.label for action in layout.common_actions) == EXPECTED_COMMON
        assert tuple(action.label for action in layout.channel_actions) == EXPECTED_CHANNEL[console_type]
        assert len(layout.compact_body_lines) == len(layout.common_actions) + len(layout.channel_actions)
        assert all(" — " in line for line in layout.compact_body_lines)
        assert all(action.description.strip() for action in (*layout.common_actions, *layout.channel_actions))


def test_handlers_can_be_injected_without_rewriting_view():
    calls = []

    async def handler(interaction, console_type, action):
        calls.append((interaction, console_type, action))

    view = ConsoleView("home", nav_urls=NAV_URLS, handler=handler)
    action = next(item for item in view.children if getattr(item, "custom_id", None) == "dc:home:status")
    assert action.callback is not handler
    assert inspect.iscoroutinefunction(action.callback)
    assert action.handler is handler


def test_new_thread_actions_preserve_discord_native_thread_semantics():
    new_thread_actions = [
        action
        for layout in CONSOLE_LAYOUTS.values()
        for action in layout.channel_actions
        if action.action == "new-thread"
    ]

    assert len(new_thread_actions) == 3
    assert all(action.command is None for action in new_thread_actions)
    assert all(action.action == "new-thread" for action in new_thread_actions)

    home_new = next(
        action for action in CONSOLE_LAYOUTS["home"].channel_actions
        if action.action == "new"
    )
    assert home_new.command == "/new"


def test_mihoyo_branch_thread_is_disabled_and_has_no_execution_callback():
    layout_action = next(
        action for action in CONSOLE_LAYOUTS["mihoyo_wiki"].channel_actions
        if action.action == "branch-thread"
    )
    assert isinstance(layout_action, ActionDef)
    assert layout_action.disabled is True
    assert layout_action.command is None

    view = ConsoleView("mihoyo_wiki", nav_urls=NAV_URLS)
    branch = next(item for item in view.children if getattr(item, "custom_id", None) == "dc:mihoyo_wiki:branch-thread")
    assert branch.disabled is True
    assert branch.handler is None
    assert type(branch).callback is discord.ui.Button.callback
