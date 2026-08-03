"""Gateway ownership tests for process-global plugin lifecycle generations."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from gateway.config import GatewayConfig
from gateway.run import GatewayRunner
from hermes_cli.plugins import PluginManager


def _runner(token: int) -> GatewayRunner:
    runner = object.__new__(GatewayRunner)
    runner._plugin_lifecycle_token = token
    runner._restart_requested = False
    runner._restart_detached = False
    runner._restart_via_service = False
    runner._restart_task_started = False
    runner._running = True
    runner._draining = False
    runner._stop_task = None
    runner._running_agents = {}
    runner._running_agents_ts = {}
    runner._pending_messages = {}
    runner._pending_approvals = {}
    runner._background_tasks = set()
    runner._shutdown_event = MagicMock()
    runner._restart_drain_timeout = 0
    runner._exit_code = None
    runner._exit_reason = None
    runner.adapters = {}
    runner.config = GatewayConfig()
    return runner


async def _stop(runner: GatewayRunner, manager: PluginManager) -> None:
    with (
        patch("hermes_cli.plugins.get_plugin_manager", return_value=manager),
        patch.object(
            GatewayRunner,
            "_drain_active_agents",
            new_callable=AsyncMock,
            return_value=([], False),
        ),
        patch.object(GatewayRunner, "_finalize_shutdown_agents"),
        patch.object(GatewayRunner, "_update_runtime_status"),
        patch("gateway.status.remove_pid_file"),
        patch("gateway.status.write_runtime_status"),
        patch("tools.process_registry.process_registry") as process_registry,
        patch("tools.terminal_tool.cleanup_all_environments"),
        patch("tools.browser_tool.cleanup_all_browsers"),
    ):
        process_registry.kill_all = MagicMock(return_value=0)
        await runner.stop()


@pytest.mark.asyncio
async def test_stale_gateway_stop_does_not_close_newer_plugin_lifecycle():
    manager = PluginManager()
    calls = []
    manager._disposers = [(lambda: calls.append("dispose"), "plugin")]
    stale = _runner(manager.start_lifecycle())
    manager.start_lifecycle()

    await _stop(stale, manager)

    assert calls == []


@pytest.mark.asyncio
async def test_current_gateway_stop_closes_plugin_lifecycle_exactly_once():
    manager = PluginManager()
    calls = []
    manager._disposers = [(lambda: calls.append("dispose"), "plugin")]
    current = _runner(manager.start_lifecycle())

    await _stop(current, manager)
    await manager.close(current._plugin_lifecycle_token)

    assert calls == ["dispose"]
