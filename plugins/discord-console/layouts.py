"""Static layout definitions for the four Discord console surfaces."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class NavLink:
    label: str
    target: str


@dataclass(frozen=True)
class ActionDef:
    label: str
    action: str
    command: Optional[str]
    description: str
    disabled: bool = False


@dataclass(frozen=True)
class MoreCategory:
    label: str
    value: str
    commands: tuple[str, ...]
    description: str


@dataclass(frozen=True)
class MoreMenu:
    placeholder: str
    categories: tuple[MoreCategory, ...]


@dataclass(frozen=True)
class ConsoleLayout:
    console_type: str
    target_channel_id: Optional[str]
    title: str
    compact_body_lines: tuple[str, ...]
    nav_links: tuple[NavLink, ...]
    common_actions: tuple[ActionDef, ...]
    channel_actions: tuple[ActionDef, ...]
    more_menu: MoreMenu


COMMON_ACTIONS = (
    ActionDef("模型", "model", "/model", "切换本频道或 Thread 的模型。"),
    ActionDef("用量", "usage", "/usage", "查看 token、缓存、限流与额度。"),
    ActionDef("状态", "status", "/status", "查看当前 session、模型与上下文。"),
    ActionDef("任务", "agents", "/agents", "查看运行中的 Agent 与后台任务。"),
    ActionDef("停止", "stop", "/stop", "立即中断当前运行且不要求确认。"),
)

MORE_CATEGORIES = (
    MoreCategory("会话与历史", "sessions", ("new", "sessions", "resume", "title", "retry", "undo", "compress"), "新建、恢复与整理会话。"),
    MoreCategory("运行中控制", "runtime", ("queue", "steer", "background", "agents", "stop"), "控制当前运行和后台任务。"),
    MoreCategory("模型与显示", "model-display", ("model", "reasoning", "fast", "footer", "voice"), "调整模型、推理与显示选项。"),
    MoreCategory("Hermes 管理", "hermes-admin", ("platform", "reload-mcp", "reload-skills", "restart", "update", "debug"), "管理 Hermes 服务与扩展。"),
    MoreCategory("信息", "information", ("usage", "status", "profile", "version", "whoami", "help", "commands"), "查看身份、版本、状态与帮助。"),
)
MORE_MENU = MoreMenu("更多指令", MORE_CATEGORIES)


def _body(actions: tuple[ActionDef, ...]) -> tuple[str, ...]:
    return tuple(f"**{action.label}** — {action.description}" for action in actions)


def _layout(
    console_type: str,
    title: str,
    nav_links: tuple[NavLink, ...],
    channel_actions: tuple[ActionDef, ...],
) -> ConsoleLayout:
    return ConsoleLayout(
        console_type=console_type,
        target_channel_id=None,
        title=title,
        compact_body_lines=_body(COMMON_ACTIONS + channel_actions),
        nav_links=nav_links,
        common_actions=COMMON_ACTIONS,
        channel_actions=channel_actions,
        more_menu=MORE_MENU,
    )


CONSOLE_LAYOUTS = {
    "home": _layout(
        "home", "Home",
        (NavLink("Hermes 运维", "hermes_ops"), NavLink("mihoyo-wiki", "mihoyo_wiki"), NavLink("Mac 运维", "mac_ops"), NavLink("项目开发", "project_dev")),
        (
            ActionDef("新会话", "new", "/new", "开新对话并要求二次确认。"),
            ActionDef("分支 Thread", "branch-thread", None, "从当前会话分出带完整历史的新 Thread。"),
            ActionDef("历史会话", "sessions", "/sessions", "浏览可恢复的旧 session。"),
            ActionDef("后台任务", "background", "/background", "并行执行另一项工作。"),
        ),
    ),
    "hermes_ops": _layout(
        "hermes_ops", "Hermes 运维",
        (NavLink("Home", "home"), NavLink("mihoyo-wiki", "mihoyo_wiki"), NavLink("Mac 运维", "mac_ops"), NavLink("项目开发", "project_dev")),
        (
            ActionDef("新 Thread", "new-thread", None, "为新工作开启一个 Thread。"),
            ActionDef("平台状态", "platform", "/platform", "查看 Gateway 平台连接状态。"),
            ActionDef("诊断", "debug", "/debug", "说明上传范围并确认后收集诊断。"),
            ActionDef("重启", "restart", "/restart", "确认后按 drain 流程重启 Gateway。"),
        ),
    ),
    "mihoyo_wiki": _layout(
        "mihoyo_wiki", "mihoyo-wiki",
        (NavLink("Home", "home"), NavLink("Hermes 运维", "hermes_ops"), NavLink("Mac 运维", "mac_ops"), NavLink("项目开发", "project_dev")),
        (
            ActionDef("新 Thread", "new-thread", None, "为新工作开启一个 Thread。"),
            ActionDef("分支 Thread", "branch-thread", None, "从当前会话分出带完整历史的新 Thread。"),
            ActionDef("后台任务", "background", "/background", "通过输入窗口并行执行另一项工作。"),
            ActionDef("追加队列", "queue", "/queue", "通过输入窗口向当前运行追加工作。"),
            ActionDef("调整方向", "steer", "/steer", "通过输入窗口调整当前运行方向。"),
        ),
    ),
    "mac_ops": _layout(
        "mac_ops", "Mac 运维",
        (NavLink("Home", "home"), NavLink("Hermes 运维", "hermes_ops"), NavLink("mihoyo-wiki", "mihoyo_wiki"), NavLink("项目开发", "project_dev")),
        (
            ActionDef("新 Thread", "new-thread", None, "为新工作开启一个 Thread。"),
            ActionDef("后台检查", "background-check", "/background", "在后台并行执行系统检查。"),
            ActionDef("重试", "retry", "/retry", "重试上一项失败的工作。"),
            ActionDef("追加队列", "queue", "/queue", "通过输入窗口向当前运行追加工作。"),
            ActionDef("调整方向", "steer", "/steer", "通过输入窗口调整当前运行方向。"),
        ),
    ),
    "project_dev": _layout(
        "project_dev", "项目开发",
        (NavLink("Home", "home"), NavLink("Hermes 运维", "hermes_ops"), NavLink("mihoyo-wiki", "mihoyo_wiki"), NavLink("Mac 运维", "mac_ops")),
        (
            ActionDef("新 Thread", "new-thread", None, "为新工作开启一个 Thread。"),
            ActionDef("分支 Thread", "branch-thread", None, "从当前会话分出带完整历史的新 Thread。"),
            ActionDef("后台任务", "background", "/background", "通过输入窗口并行执行另一项工作。"),
            ActionDef("追加队列", "queue", "/queue", "通过输入窗口向当前运行追加工作。"),
            ActionDef("调整方向", "steer", "/steer", "通过输入窗口调整当前运行方向。"),
        ),
    ),
}
