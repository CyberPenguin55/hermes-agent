"""End-to-end management workflows using a narrow fake Discord capability."""
from __future__ import annotations

import importlib
from pathlib import Path
from types import SimpleNamespace

import pytest

commands = importlib.import_module("plugins.discord-console.commands")
service_mod = importlib.import_module("plugins.discord-console.service")
manager_mod = importlib.import_module("plugins.discord-console.manager")
layouts_mod = importlib.import_module("plugins.discord-console.layouts")

ConsoleService = service_mod.ConsoleService
ConsoleState = manager_mod.ConsoleState
TARGETS = tuple(layouts_mod.CONSOLE_LAYOUTS)


class NotFound(Exception):
    status = 404


class Message:
    def __init__(self, message_id, channel_id, author_id="bot", *, pinned=False):
        self.id = str(message_id)
        self.channel_id = str(channel_id)
        self.author = SimpleNamespace(id=author_id)
        self.pinned = pinned


class FakeDiscordConsole:
    def __init__(self):
        self.bot_user_id = "bot"
        self.messages = {}
        self.created = []
        self.edited = []
        self.pinned = []
        self.views = []
        self.unregistered = []
        self.fail_create = set()
        self.fail_fetch = set()
        self.fail_edit = set()
        self.fail_pin = set()
        self.fail_register = set()

    async def fetch_message(self, guild_id, channel_id, message_id):
        key = (str(channel_id), str(message_id))
        if key in self.fail_fetch:
            raise RuntimeError("fetch failed")
        if key not in self.messages:
            raise NotFound()
        return self.messages[key]

    async def create_message(self, guild_id, channel_id, payload):
        channel_id = str(channel_id)
        if channel_id in self.fail_create:
            raise RuntimeError("create failed")
        message = Message(len(self.created) + 100, channel_id)
        self.messages[(channel_id, message.id)] = message
        self.created.append((str(guild_id), channel_id, payload))
        return message

    async def edit_message(self, message, payload):
        if message.id in self.fail_edit:
            raise RuntimeError("edit failed")
        self.edited.append((message.id, payload))
        return message

    async def pin_message(self, message):
        if message.id in self.fail_pin:
            raise RuntimeError("pin failed")
        self.pinned.append(message.id)
        message.pinned = True

    def register_persistent_view(self, factory, *, message_id, custom_id_prefix):
        if str(message_id) in self.fail_register:
            raise RuntimeError("registration failed")
        registration = (factory, str(message_id), custom_id_prefix)
        self.views.append(registration)
        return registration

    def unregister_persistent_view(self, registration):
        self.unregistered.append(registration)


@pytest.fixture
def service(tmp_path):
    fake = FakeDiscordConsole()
    svc = ConsoleService(fake, state_path=tmp_path / "state.json")
    return svc, fake


def args(token=None):
    base = "home=10 hermes_ops=20 mihoyo_wiki=30 mac_ops=40"
    return base if token is None else f"{base} confirm={token}"


@pytest.mark.asyncio
async def test_install_requires_exact_checklist_confirmation_then_creates_pins_and_writes(service):
    svc, fake = service
    plan = await svc.execute("install " + args(), guild_id="7", current_channel_id="10")
    assert plan.token and "Home → <#10>" in plan.text and "confirm=" in plan.text
    assert not fake.created and not svc.manager.state_path.exists()

    result = await svc.execute("install " + args(plan.token), guild_id="7", current_channel_id="10")
    assert result.ok and len(fake.created) == len(fake.pinned) == 4
    state = svc.manager.load_state()
    assert set(state) == set(TARGETS)
    assert {state[k].channel_id for k in state} == {"10", "20", "30", "40"}


@pytest.mark.asyncio
async def test_install_reuses_existing_tracked_messages_without_create(service):
    svc, fake = service
    plan = await svc.execute("install " + args(), guild_id="7", current_channel_id="10")
    await svc.execute("install " + args(plan.token), guild_id="7", current_channel_id="10")
    count = len(fake.created)
    plan2 = await svc.execute("install " + args(), guild_id="7", current_channel_id="10")
    result = await svc.execute("install " + args(plan2.token), guild_id="7", current_channel_id="10")
    assert result.ok and len(fake.created) == count
    assert len(fake.edited) == 4


@pytest.mark.asyncio
async def test_install_pin_failure_is_pending_and_confirmed_install_retries_without_create(service):
    svc, fake = service
    fake.fail_pin.add("100")
    plan = await svc.execute("install " + args(), guild_id="7", current_channel_id="10")
    first = await svc.execute("install " + args(plan.token), guild_id="7", current_channel_id="10")
    assert not first.ok
    assert set(svc.manager.load_state()) == set(TARGETS)
    created = len(fake.created)

    status = await svc.execute("status", guild_id="7", current_channel_id="10")
    assert not status.ok and "home:" in status.text and "pin=pending" in status.text

    fake.fail_pin.clear()
    retry_plan = await svc.execute("install " + args(), guild_id="7", current_channel_id="10")
    retry = await svc.execute("install " + args(retry_plan.token), guild_id="7", current_channel_id="10")
    assert retry.ok and len(fake.created) == created
    assert any(message_id == "100" for message_id, _ in fake.edited)
    assert fake.pinned.count("100") == 1
    status = await svc.execute("status", guild_id="7", current_channel_id="10")
    assert status.ok and all("pin=pinned" in line for line in status.text.splitlines())


@pytest.mark.asyncio
async def test_repair_created_pin_failure_is_retried_by_repair_without_duplicate_create(service):
    svc, fake = service
    plan = await svc.execute("install " + args(), guild_id="7", current_channel_id="10")
    await svc.execute("install " + args(plan.token), guild_id="7", current_channel_id="10")
    old = svc.manager.load_state()["home"]
    del fake.messages[(old.channel_id, old.message_id)]
    fake.fail_pin.add("104")

    repair_plan = await svc.execute("repair", guild_id="7", current_channel_id="10")
    first = await svc.execute(f"repair confirm={repair_plan.token}", guild_id="7", current_channel_id="10")
    assert not first.ok and len(fake.created) == 5
    replacement = svc.manager.load_state()["home"]
    assert replacement.message_id == "104"
    status = await svc.execute("status", guild_id="7", current_channel_id="10")
    assert not status.ok and "pin=pending" in status.text

    fake.fail_pin.clear()
    repair_plan = await svc.execute("repair", guild_id="7", current_channel_id="10")
    retry = await svc.execute(f"repair confirm={repair_plan.token}", guild_id="7", current_channel_id="10")
    assert retry.ok and len(fake.created) == 5
    assert fake.messages[(replacement.channel_id, replacement.message_id)].pinned


@pytest.mark.asyncio
async def test_repair_never_pins_wrong_author_or_fetch_failed_messages(service):
    svc, fake = service
    plan = await svc.execute("install " + args(), guild_id="7", current_channel_id="10")
    await svc.execute("install " + args(plan.token), guild_id="7", current_channel_id="10")
    state = svc.manager.load_state()
    fake.messages[(state["home"].channel_id, state["home"].message_id)].author.id = "other"
    fake.fail_fetch.add((state["hermes_ops"].channel_id, state["hermes_ops"].message_id))
    fake.pinned.clear()

    repair_plan = await svc.execute("repair", guild_id="7", current_channel_id="10")
    result = await svc.execute(f"repair confirm={repair_plan.token}", guild_id="7", current_channel_id="10")
    assert not result.ok
    assert state["home"].message_id not in fake.pinned
    assert state["hermes_ops"].message_id not in fake.pinned


@pytest.mark.asyncio
async def test_restore_registers_owned_unpinned_without_pinning_and_reports_pending(service):
    svc, fake = service
    plan = await svc.execute("install " + args(), guild_id="7", current_channel_id="10")
    await svc.execute("install " + args(plan.token), guild_id="7", current_channel_id="10")
    state = svc.manager.load_state()["home"]
    fake.messages[(state.channel_id, state.message_id)].pinned = False
    fake.pinned.clear()

    results = await svc.restore()
    assert results["home"].status == "registered"
    assert results["home"].reason == "pin-pending"
    assert state.message_id not in fake.pinned


@pytest.mark.asyncio
async def test_update_status_repair_wrong_author_and_partial_failure(service):
    svc, fake = service
    plan = await svc.execute("install " + args(), guild_id="7", current_channel_id="10")
    await svc.execute("install " + args(plan.token), guild_id="7", current_channel_id="10")
    before = svc.manager.state_path.read_bytes()

    status = await svc.execute("status", guild_id="7", current_channel_id="10")
    assert "identity=match" in status.text and "fetch=ok" in status.text and "layout=match" in status.text
    assert svc.manager.state_path.read_bytes() == before

    state = svc.manager.load_state()
    missing = state["home"]
    del fake.messages[(missing.channel_id, missing.message_id)]
    foreign = state["hermes_ops"]
    fake.messages[(foreign.channel_id, foreign.message_id)].author.id = "other"
    fake.fail_create.add(missing.channel_id)

    update_plan = await svc.execute("update", guild_id="7", current_channel_id="10")
    update = await svc.execute(f"update confirm={update_plan.token}", guild_id="7", current_channel_id="10")
    assert "home: stale/missing" in update.text
    assert "hermes_ops: failed/wrong-author" in update.text
    assert not fake.created[4:]

    repair_plan = await svc.execute("repair", guild_id="7", current_channel_id="10")
    repair = await svc.execute(f"repair confirm={repair_plan.token}", guild_id="7", current_channel_id="10")
    assert "home: failed/create-failed" in repair.text
    assert "hermes_ops: failed/wrong-author" in repair.text
    after = svc.manager.load_state()
    assert after["home"] == missing and after["hermes_ops"] == foreign


@pytest.mark.asyncio
async def test_repair_rebuilds_only_missing_and_startup_registers_existing_without_create(service):
    svc, fake = service
    plan = await svc.execute("install " + args(), guild_id="7", current_channel_id="10")
    await svc.execute("install " + args(plan.token), guild_id="7", current_channel_id="10")
    state = svc.manager.load_state()
    missing = state["mihoyo_wiki"]
    del fake.messages[(missing.channel_id, missing.message_id)]
    created = len(fake.created)

    recovered = await svc.restore()
    assert recovered["mihoyo_wiki"].status == "stale"
    assert len(fake.views) == 3 and len(fake.created) == created

    repair_plan = await svc.execute("repair", guild_id="7", current_channel_id="10")
    repaired = await svc.execute(f"repair confirm={repair_plan.token}", guild_id="7", current_channel_id="10")
    assert "mihoyo_wiki: repaired" in repaired.text
    assert len(fake.created) == created + 1

    await svc.dispose()
    await svc.dispose()
    assert len(fake.unregistered) == 3


def test_parser_help_invalid_and_current_channel_requirement():
    assert commands.parse_command("").action == "help"
    assert commands.parse_command("help").action == "help"
    with pytest.raises(commands.CommandError):
        commands.parse_command("explode")
    with pytest.raises(commands.CommandError):
        commands.parse_command("install home=1 hermes_ops=2 mihoyo_wiki=3 mac_ops=4", current_channel_id="9")


@pytest.mark.asyncio
async def test_confirmation_is_user_bound_consumed_on_mismatch_and_not_replayable(service):
    svc, fake = service
    plan = await svc.execute("install " + args(), guild_id="7", current_channel_id="10", invoker_user_id="alice")
    stolen = await svc.execute("install " + args(plan.token), guild_id="7", current_channel_id="10", invoker_user_id="bob")
    assert not stolen.ok and not fake.created
    replay = await svc.execute("install " + args(plan.token), guild_id="7", current_channel_id="10", invoker_user_id="alice")
    assert not replay.ok and not fake.created


@pytest.mark.asyncio
async def test_install_mapping_change_fails_closed_without_edit_or_state_change(service):
    svc, fake = service
    plan = await svc.execute("install " + args(), guild_id="7", current_channel_id="10", invoker_user_id="alice")
    await svc.execute("install " + args(plan.token), guild_id="7", current_channel_id="10", invoker_user_id="alice")
    before = svc.manager.state_path.read_bytes()
    edited = len(fake.edited)
    changed = "home=11 hermes_ops=20 mihoyo_wiki=30 mac_ops=40"
    plan = await svc.execute("install " + changed, guild_id="7", current_channel_id="11", invoker_user_id="alice")
    result = await svc.execute(f"install {changed} confirm={plan.token}", guild_id="7", current_channel_id="11", invoker_user_id="alice")
    assert not result.ok and "home: failed/channel-mismatch" in result.text
    assert len(fake.edited) == edited
    assert svc.manager.state_path.read_bytes() == before


@pytest.mark.asyncio
async def test_restore_reconciles_owned_then_registers_only_successes_with_item_isolation(service):
    svc, fake = service
    plan = await svc.execute("install " + args(), guild_id="7", current_channel_id="10", invoker_user_id="alice")
    await svc.execute("install " + args(plan.token), guild_id="7", current_channel_id="10", invoker_user_id="alice")
    state = svc.manager.load_state()
    svc.manager.write_state({key: ConsoleState(s.guild_id, s.channel_id, s.message_id, s.schema_version, "stale", s.console_type) for key, s in state.items()})
    missing = state["home"]
    del fake.messages[(missing.channel_id, missing.message_id)]
    foreign = state["hermes_ops"]
    fake.messages[(foreign.channel_id, foreign.message_id)].author.id = "other"
    fetch_failed = state["mihoyo_wiki"]
    fake.fail_fetch.add((fetch_failed.channel_id, fetch_failed.message_id))
    registration_failed = state["mac_ops"]
    fake.fail_register.add(registration_failed.message_id)
    created = len(fake.created)

    results = await svc.restore()
    assert results["home"].reason == "missing"
    assert results["hermes_ops"].reason == "wrong-author"
    assert results["mihoyo_wiki"].reason == "fetch-failed"
    assert results["mac_ops"].reason == "registration-failed"
    assert not fake.views and len(fake.created) == created
    assert [message_id for message_id, _ in fake.edited] == [registration_failed.message_id]
