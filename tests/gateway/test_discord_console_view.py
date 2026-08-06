"""Real discord.py contract tests for console layouts and persistent Views.

All imports of discord.py and ``plugins.discord-console`` happen in a child
process.  Gateway collection installs a fallback ``discord`` module, so loading
real discord.py in this process would leave console classes bound to a detached
module after the fallback is restored.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap

import pytest

NAV_URLS = {
    "home": "https://discord.com/channels/1/10",
    "hermes_ops": "https://discord.com/channels/1/20",
    "mihoyo_wiki": "https://discord.com/channels/1/30",
    "mac_ops": "https://discord.com/channels/1/40",
    "project_dev": "https://discord.com/channels/1/50",
}

EXPECTED_NAV = {
    "home": ("Hermes 运维", "mihoyo-wiki", "Mac 运维", "项目开发"),
    "hermes_ops": ("Home", "mihoyo-wiki", "Mac 运维", "项目开发"),
    "mihoyo_wiki": ("Home", "Hermes 运维", "Mac 运维", "项目开发"),
    "mac_ops": ("Home", "Hermes 运维", "mihoyo-wiki", "项目开发"),
    "project_dev": ("Home", "Hermes 运维", "mihoyo-wiki", "Mac 运维"),
}
EXPECTED_COMMON = ("模型", "用量", "状态", "任务", "停止")
EXPECTED_CHANNEL = {
    "home": ("新会话", "分支 Thread", "历史会话", "后台任务"),
    "hermes_ops": ("新 Thread", "平台状态", "诊断", "重启"),
    "mihoyo_wiki": ("新 Thread", "分支 Thread", "后台任务", "追加队列", "调整方向"),
    "mac_ops": ("新 Thread", "后台检查", "重试", "追加队列", "调整方向"),
    "project_dev": ("新 Thread", "分支 Thread", "后台任务", "追加队列", "调整方向"),
}
EXPECTED_MORE = {
    "会话与历史": ("new", "sessions", "resume", "title", "retry", "undo", "compress"),
    "运行中控制": ("queue", "steer", "background", "agents", "stop"),
    "模型与显示": ("model", "reasoning", "fast", "footer", "voice"),
    "Hermes 管理": ("platform", "reload-mcp", "reload-skills", "restart", "update", "debug"),
    "信息": ("usage", "status", "profile", "version", "whoami", "help", "commands"),
}

_PROBE_PREAMBLE = """
import asyncio
import importlib
import importlib.metadata
import inspect

import discord

assert importlib.metadata.version("discord.py") == "2.7.1"
console_plugin = importlib.import_module("plugins.discord-console")
ActionDef = console_plugin.ActionDef
CONSOLE_LAYOUTS = console_plugin.CONSOLE_LAYOUTS
ConsoleView = console_plugin.ConsoleView
MORE_CATEGORIES = console_plugin.MORE_CATEGORIES
NAV_URLS = {nav_urls!r}
EXPECTED_NAV = {expected_nav!r}
EXPECTED_COMMON = {expected_common!r}
EXPECTED_CHANNEL = {expected_channel!r}
EXPECTED_MORE = {expected_more!r}
""".format(
    nav_urls=NAV_URLS,
    expected_nav=EXPECTED_NAV,
    expected_common=EXPECTED_COMMON,
    expected_channel=EXPECTED_CHANNEL,
    expected_more=EXPECTED_MORE,
)


def _run_real_discord_probe(source: str) -> None:
    """Run a contract against real discord.py without touching this module graph."""
    before = {
        name: module
        for name, module in sys.modules.items()
        if name == "discord"
        or name.startswith("discord.")
        or name == "plugins.discord-console"
        or name.startswith("plugins.discord-console.")
    }
    result = subprocess.run(
        [sys.executable, "-c", _PROBE_PREAMBLE + "\n" + textwrap.dedent(source)],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    after = {
        name: module
        for name, module in sys.modules.items()
        if name == "discord"
        or name.startswith("discord.")
        or name == "plugins.discord-console"
        or name.startswith("plugins.discord-console.")
    }
    assert after == before


def test_real_discord_probe_does_not_pollute_collector_module_graph():
    _run_real_discord_probe(
        """
        view = ConsoleView("home", nav_urls=NAV_URLS)
        assert isinstance(view, discord.ui.View)
        """
    )


@pytest.mark.parametrize("console_type", tuple(EXPECTED_CHANNEL))
def test_real_discord_view_matches_design_v3_four_row_layout(console_type):
    _run_real_discord_probe(
        f"""
        console_type = {console_type!r}
        view = ConsoleView(console_type, nav_urls=NAV_URLS)
        rows = {{}}
        for child in view.children:
            rows.setdefault(child.row, []).append(child)

        assert view.timeout is None
        assert view.is_persistent()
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
            assert item.custom_id == f"dc:{{console_type}}:{{item.action.action}}"

        assert len(rows[3]) == 1
        more = rows[3][0]
        assert isinstance(more, discord.ui.Select)
        assert more.custom_id == f"dc:{{console_type}}:more"
        assert tuple(option.label for option in more.options) == tuple(EXPECTED_MORE)
        """
    )


def test_layouts_and_more_information_architecture_match_design_v3():
    _run_real_discord_probe(
        """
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
        """
    )


def test_action_handler_callback_is_awaited_with_action_arguments():
    _run_real_discord_probe(
        """
        calls = []

        async def handler(interaction, console_type, action):
            calls.append((interaction, console_type, action))

        async def exercise():
            view = ConsoleView("home", nav_urls=NAV_URLS, handler=handler)
            action = next(
                item for item in view.children
                if getattr(item, "custom_id", None) == "dc:home:status"
            )
            interaction = object()
            assert action.callback is not handler
            assert inspect.iscoroutinefunction(action.callback)
            await action.callback(interaction)
            assert calls == [(interaction, "home", "status")]

        asyncio.run(exercise())
        """
    )


def test_more_select_callback_is_awaited_with_category_action():
    _run_real_discord_probe(
        """
        calls = []

        async def handler(interaction, console_type, action):
            calls.append((interaction, console_type, action))

        async def exercise():
            view = ConsoleView("mac_ops", nav_urls=NAV_URLS, handler=handler)
            more = next(item for item in view.children if isinstance(item, discord.ui.Select))
            more._values = ["runtime"]
            interaction = object()
            await more.callback(interaction)
            assert calls == [(interaction, "mac_ops", "more:runtime")]

        asyncio.run(exercise())
        """
    )


def test_new_thread_actions_preserve_discord_native_thread_semantics():
    _run_real_discord_probe(
        """
        new_thread_actions = [
            action
            for layout in CONSOLE_LAYOUTS.values()
            for action in layout.channel_actions
            if action.action == "new-thread"
        ]
        assert len(new_thread_actions) == 4
        assert all(action.command is None for action in new_thread_actions)
        assert all(action.action == "new-thread" for action in new_thread_actions)

        home_new = next(
            action for action in CONSOLE_LAYOUTS["home"].channel_actions
            if action.action == "new"
        )
        assert home_new.command == "/new"
        """
    )


def test_mihoyo_branch_thread_is_enabled_and_routes_through_handler():
    _run_real_discord_probe(
        """
        layout_action = next(
            action for action in CONSOLE_LAYOUTS["mihoyo_wiki"].channel_actions
            if action.action == "branch-thread"
        )
        assert isinstance(layout_action, ActionDef)
        assert layout_action.disabled is False
        assert layout_action.command is None

        view = ConsoleView("mihoyo_wiki", nav_urls=NAV_URLS)
        branch = next(
            item for item in view.children
            if getattr(item, "custom_id", None) == "dc:mihoyo_wiki:branch-thread"
        )
        assert type(branch).__name__ == "ConsoleActionButton"
        assert branch.disabled is False

        calls = []
        async def _handler(interaction, console_type, action):
            calls.append((console_type, action))
        wired = ConsoleView("mihoyo_wiki", nav_urls=NAV_URLS, handler=_handler)
        wired_branch = next(
            item for item in wired.children
            if getattr(item, "custom_id", None) == "dc:mihoyo_wiki:branch-thread"
        )
        asyncio.run(wired_branch.callback(None))
        assert calls == [("mihoyo_wiki", "branch-thread")]
        """
    )
