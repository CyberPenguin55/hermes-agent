"""Real discord.py confirmation behavior contracts for console actions."""
from __future__ import annotations

from tests.gateway.discord_console_probe import probe as _probe


def test_home_new_cancel_never_dispatches_and_confirm_dispatches_new():
    _probe('''
async def run():
    adapter = Adapter()
    router = ConsoleActionRouter(adapter)
    original = interaction()
    await router(original, "home", "new")
    content, kwargs = original.response.sent[0]
    assert "current conversation" in content.lower()
    assert kwargs["ephemeral"] is True
    view = kwargs["view"]
    assert adapter.dispatched == []

    cancel = interaction()
    await view.cancel.callback(cancel)
    assert adapter.dispatched == []

    original2 = interaction()
    await router(original2, "home", "new")
    confirm_view = original2.response.sent[0][1]["view"]
    confirm = interaction()
    await confirm_view.confirm.callback(confirm)
    assert adapter.dispatched[-1][1] == "/new"
asyncio.run(run())
''')


def test_restart_and_debug_show_specific_preview_before_confirmation():
    _probe('''
async def run():
    for action, expected, preview in (
        ("restart", "/restart", "drain"),
        ("debug", "/debug", "upload"),
    ):
        adapter = Adapter()
        router = ConsoleActionRouter(adapter)
        original = interaction()
        await router(original, "hermes_ops", action)
        content, kwargs = original.response.sent[0]
        assert preview in content.lower()
        assert kwargs["ephemeral"] is True
        assert adapter.dispatched == []
        confirm = interaction()
        await kwargs["view"].confirm.callback(confirm)
        assert adapter.dispatched[-1][1] == expected
asyncio.run(run())
''')


def test_more_only_actions_do_not_execute_and_stop_is_direct():
    _probe('''
async def run():
    adapter = Adapter()
    router = ConsoleActionRouter(adapter)
    for action in ("undo", "resume"):
        i = interaction()
        await router(i, "home", action)
        assert i.response.sent[0][1]["ephemeral"] is True
        assert adapter.dispatched == []
    stop = interaction()
    await router(stop, "home", "stop")
    assert adapter.dispatched[-1][1] == "/stop"
    assert stop.response.sent == []
asyncio.run(run())
''')


def test_confirm_and_modal_submit_reauthorize_new_interactions():
    _probe('''
async def run():
    adapter = Adapter()
    router = ConsoleActionRouter(adapter)
    opened = interaction()
    await router(opened, "home", "new")
    adapter.allowed = False
    await opened.response.sent[0][1]["view"].confirm.callback(interaction())
    assert adapter.auth == ["/new", "/new"] and adapter.dispatched == []

    adapter.allowed = True
    opened = interaction()
    await router(opened, "home", "background")
    modal = opened.response.modals[0]
    modal.prompt._value = "work"
    adapter.allowed = False
    await modal.on_submit(interaction())
    assert adapter.auth[-2:] == ["/background", "/background work"]
    assert adapter.dispatched == []
asyncio.run(run())
''')


def test_resolved_confirm_and_cancel_replays_acknowledge_without_side_effects():
    _probe('''
async def run():
    for first, replay in (("confirm", "confirm"), ("confirm", "cancel"), ("cancel", "confirm"), ("cancel", "cancel")):
        adapter = Adapter()
        opened = interaction()
        await ConsoleActionRouter(adapter)(opened, "home", "new")
        view = opened.response.sent[0][1]["view"]
        await getattr(view, first).callback(interaction())
        auth_before = list(adapter.auth)
        dispatch_before = list(adapter.dispatched)

        repeated = interaction()
        await getattr(view, replay).callback(repeated)
        assert adapter.auth == auth_before
        assert adapter.dispatched == dispatch_before
        assert repeated.response.sent[0][1]["ephemeral"] is True
        assert "already" in repeated.response.sent[0][0].lower()
asyncio.run(run())
''')


def test_resolved_replay_does_not_repeat_an_initial_response():
    _probe('''
async def run():
    adapter = Adapter()
    opened = interaction()
    await ConsoleActionRouter(adapter)(opened, "home", "new")
    view = opened.response.sent[0][1]["view"]
    await view.cancel.callback(interaction())

    repeated = interaction(response_done=True)
    await view.confirm.callback(repeated)
    assert repeated.response.sent == []
    assert repeated.followup.sent[0][1]["ephemeral"] is True
    assert adapter.dispatched == []
asyncio.run(run())
''')
