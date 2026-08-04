"""Real discord.py behavior contracts for Discord console actions.

The plugin is imported only in child processes so gateway's fallback discord
module and the real discord.py class graph never contaminate each other.
"""
from __future__ import annotations

from tests.gateway.discord_console_probe import probe as _probe


def test_unauthorized_action_rejects_without_dispatch_or_modal():
    _probe('''
async def run():
    adapter = Adapter(allowed=False)
    router = ConsoleActionRouter(adapter)
    i = interaction()
    await router(i, "home", "background")
    assert adapter.dispatched == []
    assert i.response.modals == []
    assert i.response.sent[0][1]["ephemeral"] is True
asyncio.run(run())
''')


def test_simple_model_and_stop_actions_dispatch_directly_without_confirmation():
    _probe('''
async def run():
    adapter = Adapter()
    router = ConsoleActionRouter(adapter)
    for action, command in (("model", "/model"), ("usage", "/usage"), ("status", "/status"), ("agents", "/agents"), ("stop", "/stop")):
        i = interaction()
        await router(i, "home", action)
        assert adapter.dispatched[-1] == (i, command)
        assert i.response.modals == []
        assert i.response.sent == []
asyncio.run(run())
''')


def test_parameter_actions_show_correct_modal_and_reject_empty_submission():
    _probe('''
async def run():
    for console_type, action, command in (
        ("mihoyo_wiki", "background", "/background"),
        ("mac_ops", "background-check", "/background"),
        ("mihoyo_wiki", "queue", "/queue"),
        ("mihoyo_wiki", "steer", "/steer"),
    ):
        adapter = Adapter()
        router = ConsoleActionRouter(adapter)
        original = interaction()
        await router(original, console_type, action)
        modal = original.response.modals[0]
        assert isinstance(modal, ConsoleCommandModal)
        assert modal.command == command

        submit = interaction()
        modal.prompt._value = "  inspect this  "
        await modal.on_submit(submit)
        assert adapter.dispatched[-1][1] == command + " inspect this"

        empty = interaction()
        modal.prompt._value = "   "
        count = len(adapter.dispatched)
        await modal.on_submit(empty)
        assert len(adapter.dispatched) == count
        assert empty.response.sent[0][1]["ephemeral"] is True
asyncio.run(run())
''')


def test_new_thread_modal_uses_native_thread_flow_and_optional_starter():
    _probe('''
async def run():
    adapter = Adapter()
    router = ConsoleActionRouter(adapter)
    original = interaction()
    await router(original, "hermes_ops", "new-thread")
    modal = original.response.modals[0]
    assert isinstance(modal, NewThreadModal)
    modal.thread_name._value = "  Incident 42  "
    modal.starter._value = "  investigate logs  "
    submit = interaction()
    await modal.on_submit(submit)
    assert adapter.threads[-1][1:] == ("Incident 42", "investigate logs", 1440)
    assert adapter.dispatched == []

    empty = interaction()
    modal.thread_name._value = "  "
    before = len(adapter.threads)
    await modal.on_submit(empty)
    assert len(adapter.threads) == before
    assert empty.response.sent[0][1]["ephemeral"] is True
asyncio.run(run())
''')


def test_component_dispatch_builds_slash_event_without_touching_console_message():
    _probe('''
async def run():
    adapter = object.__new__(DiscordAdapter)
    adapter._check_slash_authorization = AsyncMock(return_value=True)
    event = object()
    adapter._build_slash_event = MagicMock(return_value=event)
    adapter.handle_message = AsyncMock()
    for command in ("/model", "/status", "/stop"):
        i = interaction()
        i.delete_original_response = AsyncMock()
        i.edit_original_response = AsyncMock()
        i.message = SimpleNamespace(edit=AsyncMock(), delete=AsyncMock())
        assert await adapter.dispatch_console_component_command(i, command) is True
        assert i.response.deferred == [{"ephemeral": True, "thinking": True}]
        i.delete_original_response.assert_not_awaited()
        i.edit_original_response.assert_not_awaited()
        i.message.edit.assert_not_awaited()
        i.message.delete.assert_not_awaited()
    assert [call.args[1] for call in adapter._build_slash_event.call_args_list] == [
        "/model", "/status", "/stop"
    ]
    assert adapter.handle_message.await_count == 3
asyncio.run(run())
''')


def test_modal_and_confirm_submit_use_component_safe_dispatch_path():
    _probe('''
async def run():
    adapter = Adapter()
    adapter.dispatch_console_component_command = AsyncMock(return_value=True)
    router = ConsoleActionRouter(adapter)

    opened = interaction()
    await router(opened, "home", "background")
    modal = opened.response.modals[0]
    modal.prompt._value = "keep picker semantics"
    await modal.on_submit(interaction())

    opened = interaction()
    await router(opened, "home", "new")
    await opened.response.sent[0][1]["view"].confirm.callback(interaction())

    assert [call.args[1] for call in adapter.dispatch_console_component_command.await_args_list] == [
        "/background keep picker semantics", "/new"
    ]
    assert adapter.dispatched == []
asyncio.run(run())
''')


def test_adapter_dispatch_reports_real_slash_authorization_rejection():
    _probe('''
async def run():
    adapter = object.__new__(DiscordAdapter)
    adapter._check_slash_authorization = AsyncMock(return_value=False)
    adapter.handle_message = AsyncMock()
    i = interaction()
    assert await adapter.dispatch_console_command(i, "/model") is False
    adapter._check_slash_authorization.assert_awaited_once_with(i, "/model")
    adapter.handle_message.assert_not_awaited()
    assert i.response.deferred == []
asyncio.run(run())
''')


def test_adapter_open_thread_delegates_to_real_thread_helper_not_command_dispatch():
    _probe('''
async def run():
    adapter = object.__new__(DiscordAdapter)
    adapter._handle_thread_create_slash = AsyncMock()
    adapter.dispatch_console_command = AsyncMock()
    i = interaction()
    assert await adapter.open_thread(i, "Planning", "starter", 1440) is True
    adapter._handle_thread_create_slash.assert_awaited_once_with(
        i, "Planning", "starter", 1440
    )
    adapter.dispatch_console_command.assert_not_awaited()
asyncio.run(run())
''')


def test_more_category_is_ephemeral_information_only():
    _probe('''
async def run():
    adapter = Adapter()
    router = ConsoleActionRouter(adapter)
    i = interaction()
    await router(i, "home", "more:sessions")
    content, kwargs = i.response.sent[0]
    assert kwargs["ephemeral"] is True
    assert "/new" in content and "/resume" in content
    assert adapter.dispatched == []
asyncio.run(run())
''')


def test_disabled_action_is_acknowledged_without_execution():
    _probe('''
async def run():
    import dataclasses
    original = actions.CONSOLE_LAYOUTS["mihoyo_wiki"]
    disabled_action = dataclasses.replace(
        next(a for a in original.channel_actions if a.action == "branch-thread"),
        disabled=True,
    )
    patched = dataclasses.replace(
        original,
        channel_actions=tuple(
            disabled_action if a.action == "branch-thread" else a
            for a in original.channel_actions
        ),
    )
    actions.CONSOLE_LAYOUTS = dict(actions.CONSOLE_LAYOUTS, mihoyo_wiki=patched)
    try:
        adapter = Adapter()
        router = ConsoleActionRouter(adapter)
        i = interaction()
        await router(i, "mihoyo_wiki", "branch-thread")
        assert adapter.dispatched == [] and adapter.threads == []
        assert i.response.sent[0][1]["ephemeral"] is True
        assert "unavailable" in i.response.sent[0][0].lower()
        assert i.response.modals == []
    finally:
        actions.CONSOLE_LAYOUTS = dict(actions.CONSOLE_LAYOUTS, mihoyo_wiki=original)
asyncio.run(run())
''')


def test_branch_thread_action_shows_modal_and_dispatches_branch_command():
    _probe('''
async def run():
    adapter = Adapter()
    router = ConsoleActionRouter(adapter)
    original = interaction()
    await router(original, "mihoyo_wiki", "branch-thread")
    modal = original.response.modals[0]
    assert isinstance(modal, BranchThreadModal)

    submit = interaction()
    modal.branch_name._value = "  调研分支  "
    await modal.on_submit(submit)
    assert adapter.dispatched[-1][1] == "/branch-thread 调研分支"

    empty = interaction()
    modal.branch_name._value = "   "
    count = len(adapter.dispatched)
    await modal.on_submit(empty)
    assert len(adapter.dispatched) == count
    assert empty.response.sent[0][1]["ephemeral"] is True
asyncio.run(run())
''')


def test_unknown_and_cross_layout_actions_fail_closed():
    _probe('''
async def run():
    adapter = Adapter()
    router = ConsoleActionRouter(adapter)
    for console_type, action in (("home", "restart"), ("mac_ops", "debug"), ("home", "bogus")):
        i = interaction()
        await router(i, console_type, action)
        assert adapter.auth == []
        assert adapter.dispatched == [] and adapter.threads == []
        assert i.response.sent and i.response.sent[0][1]["ephemeral"] is True
asyncio.run(run())
''')


def test_unknown_console_is_ephemerally_acknowledged_without_side_effects():
    _probe('''
async def run():
    adapter = Adapter()
    i = interaction()
    await ConsoleActionRouter(adapter)(i, "deleted-console", "status")
    assert adapter.auth == []
    assert adapter.dispatched == [] and adapter.threads == []
    assert i.response.sent[0][1]["ephemeral"] is True
    assert "unknown console" in i.response.sent[0][0].lower()
asyncio.run(run())
''')


def test_rejected_route_uses_followup_when_interaction_is_already_responded():
    _probe('''
async def run():
    adapter = Adapter()
    router = ConsoleActionRouter(adapter)
    i = interaction(response_done=True)
    await router(i, "deleted-console", "status")
    assert i.response.sent == []
    assert i.followup.sent[0][1]["ephemeral"] is True

    import dataclasses
    original = actions.CONSOLE_LAYOUTS["mihoyo_wiki"]
    disabled_action = dataclasses.replace(
        next(a for a in original.channel_actions if a.action == "branch-thread"),
        disabled=True,
    )
    patched = dataclasses.replace(
        original,
        channel_actions=tuple(
            disabled_action if a.action == "branch-thread" else a
            for a in original.channel_actions
        ),
    )
    actions.CONSOLE_LAYOUTS = dict(actions.CONSOLE_LAYOUTS, mihoyo_wiki=patched)
    try:
        no_followup = interaction(response_done=True, with_followup=False)
        await router(no_followup, "mihoyo_wiki", "branch-thread")
        assert no_followup.response.sent == []
        assert adapter.auth == [] and adapter.dispatched == [] and adapter.threads == []
    finally:
        actions.CONSOLE_LAYOUTS = dict(actions.CONSOLE_LAYOUTS, mihoyo_wiki=original)
asyncio.run(run())
''')
