"""End-to-end management workflows using a narrow fake Discord capability."""
from __future__ import annotations

import asyncio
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
    def __init__(self, message_id, channel_id, author_id="bot", *, pinned=False, custom_ids=()):
        self.id = str(message_id)
        self.channel_id = str(channel_id)
        self.author = SimpleNamespace(id=author_id)
        self.pinned = pinned
        self.custom_ids = tuple(custom_ids)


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
        self.fail_find = set()
        self.fetch_calls = []

    @staticmethod
    def _custom_ids(payload):
        return tuple(
            str(item.custom_id) for item in payload.view.children
            if getattr(item, "custom_id", None)
        )

    async def find_console_message(self, guild_id, channel_id, custom_id_prefix):
        channel_id = str(channel_id)
        if channel_id in self.fail_find:
            raise RuntimeError("find failed")
        for (candidate_channel, _), message in self.messages.items():
            if candidate_channel == channel_id and any(
                custom_id.startswith(custom_id_prefix) for custom_id in message.custom_ids
            ):
                return message
        return None

    async def fetch_message(self, guild_id, channel_id, message_id):
        self.fetch_calls.append((str(guild_id), str(channel_id), str(message_id)))
        key = (str(channel_id), str(message_id))
        if key in self.fail_fetch:
            raise RuntimeError("fetch failed")
        if key not in self.messages:
            raise NotFound()
        return self.messages[key]

    async def create_message(self, guild_id, channel_id, payload):
        await asyncio.sleep(0)
        channel_id = str(channel_id)
        if channel_id in self.fail_create:
            raise RuntimeError("create failed")
        message = Message(
            len(self.created) + 100, channel_id,
            custom_ids=self._custom_ids(payload),
        )
        self.messages[(channel_id, message.id)] = message
        self.created.append((str(guild_id), channel_id, payload))
        return message

    async def edit_message(self, message, payload):
        if message.id in self.fail_edit:
            raise RuntimeError("edit failed")
        self.edited.append((message.id, payload))
        message.custom_ids = self._custom_ids(payload)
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
    base = "home=10 hermes_ops=20 mihoyo_wiki=30 mac_ops=40 project_dev=50"
    return base if token is None else f"{base} confirm={token}"


@pytest.mark.asyncio
async def test_install_requires_exact_checklist_confirmation_then_creates_pins_and_writes(service):
    svc, fake = service
    plan = await svc.execute("install " + args(), guild_id="7", current_channel_id="10")
    assert plan.token and "Home → <#10>" in plan.text and "confirm=" in plan.text
    assert not fake.created and not svc.manager.state_path.exists()

    result = await svc.execute("install " + args(plan.token), guild_id="7", current_channel_id="10")
    assert result.ok and len(fake.created) == len(fake.pinned) == 5
    state = svc.manager.load_state()
    assert set(state) == set(TARGETS)
    assert {state[k].channel_id for k in state} == {"10", "20", "30", "40", "50"}


@pytest.mark.asyncio
async def test_install_plan_printed_command_is_directly_executable_without_repeating_mappings(service):
    svc, fake = service
    plan = await svc.execute(
        "install " + args(), guild_id="7", current_channel_id="10",
        invoker_user_id="alice",
    )

    printed = plan.text.rsplit("`", 2)[1]
    assert printed == f"/console install confirm={plan.token}"
    result = await svc.execute(
        printed.removeprefix("/console "), guild_id="7", current_channel_id="20",
        invoker_user_id="alice",
    )

    assert result.ok
    assert len(fake.created) == len(TARGETS)


@pytest.mark.asyncio
async def test_install_reuses_existing_tracked_messages_without_create(service):
    svc, fake = service
    plan = await svc.execute("install " + args(), guild_id="7", current_channel_id="10")
    await svc.execute("install " + args(plan.token), guild_id="7", current_channel_id="10")
    count = len(fake.created)
    plan2 = await svc.execute("install " + args(), guild_id="7", current_channel_id="10")
    result = await svc.execute("install " + args(plan2.token), guild_id="7", current_channel_id="10")
    assert result.ok and len(fake.created) == count
    assert len(fake.edited) == len(TARGETS)


@pytest.mark.asyncio
async def test_install_pin_failure_is_pending_and_confirmed_install_retries_without_create(service):
    svc, fake = service
    fake.fail_pin.add("100")
    plan = await svc.execute("install " + args(), guild_id="7", current_channel_id="10")
    first = await svc.execute("install " + args(plan.token), guild_id="7", current_channel_id="10")
    assert not first.ok
    assert "home: created/failed-pin (tracked for safe retry)" in first.text
    assert "home: created+pinned" not in first.text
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
    replacement_id = str(len(TARGETS) + 100)
    fake.fail_pin.add(replacement_id)

    repair_plan = await svc.execute("repair", guild_id="7", current_channel_id="10")
    first = await svc.execute(f"repair confirm={repair_plan.token}", guild_id="7", current_channel_id="10")
    assert not first.ok and len(fake.created) == len(TARGETS) + 1
    replacement = svc.manager.load_state()["home"]
    assert replacement.message_id == replacement_id
    status = await svc.execute("status", guild_id="7", current_channel_id="10")
    assert not status.ok and "pin=pending" in status.text

    fake.fail_pin.clear()
    repair_plan = await svc.execute("repair", guild_id="7", current_channel_id="10")
    retry = await svc.execute(f"repair confirm={repair_plan.token}", guild_id="7", current_channel_id="10")
    assert retry.ok and len(fake.created) == len(TARGETS) + 1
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
    assert not fake.created[len(TARGETS):]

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
    assert len(fake.views) == len(TARGETS) - 1 and len(fake.created) == created

    repair_plan = await svc.execute("repair", guild_id="7", current_channel_id="10")
    repaired = await svc.execute(f"repair confirm={repair_plan.token}", guild_id="7", current_channel_id="10")
    assert "mihoyo_wiki: repaired" in repaired.text
    assert len(fake.created) == created + 1

    await svc.dispose()
    await svc.dispose()
    assert len(fake.unregistered) == len(TARGETS) - 1


def test_parser_help_invalid_and_current_channel_requirement():
    assert commands.parse_command("").action == "help"
    assert commands.parse_command("help").action == "help"
    with pytest.raises(commands.CommandError):
        commands.parse_command("explode")
    with pytest.raises(commands.CommandError):
        commands.parse_command("install home=1 hermes_ops=2 mihoyo_wiki=3 mac_ops=4", current_channel_id="9")
    parsed = commands.parse_command("install confirm=token", current_channel_id="9")
    assert parsed.action == "install" and parsed.confirmation == "token"
    assert parsed.channels == {}


@pytest.mark.asyncio
async def test_confirmation_is_user_bound_consumed_on_mismatch_and_not_replayable(service):
    svc, fake = service
    plan = await svc.execute("install " + args(), guild_id="7", current_channel_id="10", invoker_user_id="alice")
    stolen = await svc.execute(f"install confirm={plan.token}", guild_id="7", current_channel_id="10", invoker_user_id="bob")
    assert not stolen.ok and not fake.created
    replay = await svc.execute(f"install confirm={plan.token}", guild_id="7", current_channel_id="10", invoker_user_id="alice")
    assert not replay.ok and not fake.created


@pytest.mark.asyncio
async def test_install_mappingless_confirmation_fails_closed_for_guild_channel_expiry_and_replay(tmp_path):
    now = [100.0]
    fake = FakeDiscordConsole()
    svc = ConsoleService(
        fake, state_path=tmp_path / "state.json", clock=lambda: now[0],
        confirmation_ttl=900,
    )

    guild_plan = await svc.execute(
        "install " + args(), guild_id="7", current_channel_id="10",
        invoker_user_id="alice",
    )
    wrong_guild = await svc.execute(
        f"install confirm={guild_plan.token}", guild_id="8", current_channel_id="10",
        invoker_user_id="alice",
    )
    assert not wrong_guild.ok
    assert not (await svc.execute(
        f"install confirm={guild_plan.token}", guild_id="7", current_channel_id="10",
        invoker_user_id="alice",
    )).ok

    channel_plan = await svc.execute(
        "install " + args(), guild_id="7", current_channel_id="10",
        invoker_user_id="alice",
    )
    wrong_channel = await svc.execute(
        f"install confirm={channel_plan.token}", guild_id="7", current_channel_id="99",
        invoker_user_id="alice",
    )
    assert not wrong_channel.ok
    assert not (await svc.execute(
        f"install confirm={channel_plan.token}", guild_id="7", current_channel_id="10",
        invoker_user_id="alice",
    )).ok

    expired_plan = await svc.execute(
        "install " + args(), guild_id="7", current_channel_id="10",
        invoker_user_id="alice",
    )
    now[0] += 901
    expired = await svc.execute(
        f"install confirm={expired_plan.token}", guild_id="7", current_channel_id="10",
        invoker_user_id="alice",
    )
    replay = await svc.execute(
        f"install confirm={expired_plan.token}", guild_id="7", current_channel_id="10",
        invoker_user_id="alice",
    )
    assert not expired.ok and not replay.ok
    assert not fake.created


@pytest.mark.asyncio
async def test_install_mapping_change_fails_closed_without_edit_or_state_change(service):
    svc, fake = service
    plan = await svc.execute("install " + args(), guild_id="7", current_channel_id="10", invoker_user_id="alice")
    await svc.execute("install " + args(plan.token), guild_id="7", current_channel_id="10", invoker_user_id="alice")
    before = svc.manager.state_path.read_bytes()
    edited = len(fake.edited)
    changed = "home=11 hermes_ops=20 mihoyo_wiki=30 mac_ops=40 project_dev=50"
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
    project_registration_failed = state["project_dev"]
    fake.fail_register.add(project_registration_failed.message_id)
    created = len(fake.created)

    results = await svc.restore()
    assert results["home"].reason == "missing"
    assert results["hermes_ops"].reason == "wrong-author"
    assert results["mihoyo_wiki"].reason == "fetch-failed"
    assert results["mac_ops"].reason == "registration-failed"
    assert not fake.views and len(fake.created) == created
    assert {message_id for message_id, _ in fake.edited} == {
        registration_failed.message_id, project_registration_failed.message_id,
    }


@pytest.mark.asyncio
async def test_confirmation_ttl_capacity_and_first_attempt_consumption(tmp_path):
    now = [100.0]
    fake = FakeDiscordConsole()
    svc = ConsoleService(fake, state_path=tmp_path / "state.json", clock=lambda: now[0], confirmation_ttl=900, confirmation_capacity=2)
    first = await svc.execute("install " + args(), guild_id="7", current_channel_id="10", invoker_user_id="alice")
    second = await svc.execute("install " + args(), guild_id="7", current_channel_id="10", invoker_user_id="alice")
    third = await svc.execute("install " + args(), guild_id="7", current_channel_id="10", invoker_user_id="alice")
    assert not (await svc.execute("install " + args(first.token), guild_id="7", current_channel_id="10", invoker_user_id="alice")).ok
    assert not (await svc.execute("install " + args(second.token), guild_id="7", current_channel_id="10", invoker_user_id="bob")).ok
    assert not (await svc.execute("install " + args(second.token), guild_id="7", current_channel_id="10", invoker_user_id="alice")).ok
    now[0] += 901
    assert not (await svc.execute("install " + args(third.token), guild_id="7", current_channel_id="10", invoker_user_id="alice")).ok
    assert not (await svc.execute("install " + args(third.token), guild_id="7", current_channel_id="10", invoker_user_id="alice")).ok
    assert not fake.created


@pytest.mark.asyncio
@pytest.mark.parametrize("state_kind", ["foreign", "incomplete"])
async def test_invalid_confirmation_does_not_read_or_probe_persisted_state(service, state_kind):
    svc, fake = service
    state = ConsoleState("8" if state_kind == "foreign" else "7", "10", "secret-message", 1, "secret-hash", "home")
    svc.manager.write_state({"home": state})
    original_load = svc.manager.load_state
    state_reads = []

    def observed_load():
        state_reads.append(True)
        return original_load()

    svc.manager.load_state = observed_load
    result = await svc.execute(
        "update confirm=invalid", guild_id="7", current_channel_id="10",
        invoker_user_id="alice",
    )

    assert result.text == "Invalid, expired, or mismatched confirmation token"
    assert not result.ok
    assert not state_reads
    assert not fake.fetch_calls


@pytest.mark.asyncio
async def test_wrong_action_consumes_confirmation_before_state_access(service):
    svc, fake = service
    plan = await svc.execute(
        "install " + args(), guild_id="7", current_channel_id="10",
        invoker_user_id="alice",
    )
    wrong = await svc.execute(
        f"repair confirm={plan.token}", guild_id="7", current_channel_id="10",
        invoker_user_id="alice",
    )
    replay = await svc.execute(
        f"install confirm={plan.token}", guild_id="7", current_channel_id="10",
        invoker_user_id="alice",
    )

    assert wrong.text == replay.text == "Invalid, expired, or mismatched confirmation token"
    assert not wrong.ok and not replay.ok
    assert not fake.created and not fake.fetch_calls


@pytest.mark.asyncio
@pytest.mark.parametrize("raw_with_token", [
    "status confirm={token}",
    "install home=10 confirm={token}",
    "install confirm={token} confirm={token}",
    "install home=not-a-channel confirm={token}",
    "install confirm={token} '",
])
async def test_raw_confirmation_is_consumed_before_parser_rejection_without_state_access(
    service, raw_with_token,
):
    svc, fake = service
    plan = await svc.execute(
        "install " + args(), guild_id="7", current_channel_id="10",
        invoker_user_id="alice",
    )
    state_reads = []
    original_load = svc.manager.load_state

    def observed_load():
        state_reads.append(True)
        return original_load()

    svc.manager.load_state = observed_load
    rejected = await svc.execute(
        raw_with_token.format(token=plan.token),
        guild_id="7", current_channel_id="10", invoker_user_id="alice",
    )
    replay = await svc.execute(
        f"install confirm={plan.token}",
        guild_id="7", current_channel_id="10", invoker_user_id="alice",
    )

    generic = "Invalid, expired, or mismatched confirmation token"
    assert rejected.text == replay.text == generic
    assert not rejected.ok and not replay.ok
    assert not state_reads and not fake.fetch_calls and not fake.created


@pytest.mark.asyncio
@pytest.mark.parametrize("quoted", ["'{token}'", '"{token}"'])
async def test_quoted_confirmation_executes_normally(service, quoted):
    svc, fake = service
    plan = await svc.execute(
        "install " + args(), guild_id="7", current_channel_id="10",
        invoker_user_id="alice",
    )

    result = await svc.execute(
        f"install confirm={quoted.format(token=plan.token)}",
        guild_id="7", current_channel_id="10", invoker_user_id="alice",
    )

    assert result.ok
    assert len(fake.created) == len(TARGETS)


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", [
    "install confirm={one} confirm={two}",
    "install confirm='{one}' confirm=\"{two}\"",
])
async def test_distinct_duplicate_confirmations_consume_all_tokens_without_state_access(
    service, raw,
):
    svc, fake = service
    one = await svc.execute(
        "install " + args(), guild_id="7", current_channel_id="10",
        invoker_user_id="alice",
    )
    two = await svc.execute(
        "install " + args(), guild_id="7", current_channel_id="10",
        invoker_user_id="alice",
    )
    state_reads = []
    original_load = svc.manager.load_state

    def observed_load():
        state_reads.append(True)
        return original_load()

    svc.manager.load_state = observed_load
    rejected = await svc.execute(
        raw.format(one=one.token, two=two.token),
        guild_id="7", current_channel_id="10", invoker_user_id="alice",
    )
    replays = [
        await svc.execute(
            f"install confirm={token}",
            guild_id="7", current_channel_id="10", invoker_user_id="alice",
        )
        for token in (one.token, two.token)
    ]

    generic = "Invalid, expired, or mismatched confirmation token"
    assert rejected.text == generic and not rejected.ok
    assert all(replay.text == generic and not replay.ok for replay in replays)
    assert not state_reads and not fake.fetch_calls and not fake.created


@pytest.mark.asyncio
@pytest.mark.parametrize("opening_quote", ["'", '"'])
async def test_unmatched_confirmation_quote_consumes_token_without_state_access(
    service, opening_quote,
):
    svc, fake = service
    plan = await svc.execute(
        "install " + args(), guild_id="7", current_channel_id="10",
        invoker_user_id="alice",
    )
    state_reads = []
    original_load = svc.manager.load_state

    def observed_load():
        state_reads.append(True)
        return original_load()

    svc.manager.load_state = observed_load
    rejected = await svc.execute(
        f"install confirm={opening_quote}{plan.token}",
        guild_id="7", current_channel_id="10", invoker_user_id="alice",
    )
    replay = await svc.execute(
        f"install confirm={plan.token}",
        guild_id="7", current_channel_id="10", invoker_user_id="alice",
    )

    generic = "Invalid, expired, or mismatched confirmation token"
    assert rejected.text == replay.text == generic
    assert not rejected.ok and not replay.ok
    assert not state_reads and not fake.fetch_calls and not fake.created


@pytest.mark.asyncio
async def test_confirmed_update_fails_closed_when_state_mapping_changed_after_plan(service):
    svc, fake = service
    install_plan = await svc.execute("install " + args(), guild_id="7", current_channel_id="10")
    await svc.execute(f"install confirm={install_plan.token}", guild_id="7", current_channel_id="10")
    plan = await svc.execute("update", guild_id="7", current_channel_id="10")
    states = svc.manager.load_state()
    old = states["home"]
    states["home"] = ConsoleState(
        old.guild_id, "11", old.message_id, old.schema_version,
        old.layout_hash, old.console_type,
    )
    svc.manager.write_state(states)
    fake.fetch_calls.clear()
    fake.edited.clear()

    changed = await svc.execute(f"update confirm={plan.token}", guild_id="7", current_channel_id="10")
    replay = await svc.execute(f"update confirm={plan.token}", guild_id="7", current_channel_id="10")

    assert not changed.ok and "state changed" in changed.text.lower()
    assert replay.text == "Invalid, expired, or mismatched confirmation token"
    assert not fake.fetch_calls and not fake.edited


@pytest.mark.asyncio
async def test_non_target_channel_consumes_update_confirmation(service):
    svc, fake = service
    install_plan = await svc.execute("install " + args(), guild_id="7", current_channel_id="10")
    await svc.execute(f"install confirm={install_plan.token}", guild_id="7", current_channel_id="10")
    plan = await svc.execute("update", guild_id="7", current_channel_id="10")

    rejected = await svc.execute(f"update confirm={plan.token}", guild_id="7", current_channel_id="99")
    replay = await svc.execute(f"update confirm={plan.token}", guild_id="7", current_channel_id="10")

    assert rejected.text == replay.text == "Invalid, expired, or mismatched confirmation token"
    assert not fake.edited


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["install", "update", "repair"])
async def test_mutations_fail_closed_globally_on_any_cross_guild_state(service, action):
    svc, fake = service
    install_plan = await svc.execute("install " + args(), guild_id="7", current_channel_id="10")
    await svc.execute("install " + args(install_plan.token), guild_id="7", current_channel_id="10")
    raw = "install " + args() if action == "install" else action
    plan = await svc.execute(raw, guild_id="7", current_channel_id="10")
    states = svc.manager.load_state()
    old = states["home"]
    states["home"] = ConsoleState("8", old.channel_id, old.message_id, old.schema_version, old.layout_hash, old.console_type)
    svc.manager.write_state(states)
    fake.created.clear(); fake.edited.clear(); fake.pinned.clear()
    result = await svc.execute(raw + f" confirm={plan.token}", guild_id="7", current_channel_id="10")
    assert not result.ok
    assert any(marker in result.text for marker in (
        "guild-mismatch", "channel-mismatch", "state changed",
    ))
    assert not fake.created and not fake.edited and not fake.pinned


@pytest.mark.asyncio
async def test_status_fails_closed_globally_on_any_cross_guild_state_without_disclosure(service):
    svc, fake = service
    plan = await svc.execute("install " + args(), guild_id="7", current_channel_id="10")
    await svc.execute("install " + args(plan.token), guild_id="7", current_channel_id="10")
    states = svc.manager.load_state()
    foreign = states["home"]
    states["home"] = ConsoleState(
        "8", foreign.channel_id, foreign.message_id, foreign.schema_version,
        foreign.layout_hash, foreign.console_type,
    )
    svc.manager.write_state(states)
    fake.fetch_calls.clear()

    result = await svc.execute("status", guild_id="7", current_channel_id="10")

    assert not result.ok
    assert result.text == "status unavailable: guild-mismatch"
    assert not fake.fetch_calls
    for state in states.values():
        assert state.channel_id not in result.text
        assert state.message_id not in result.text


@pytest.mark.asyncio
async def test_restore_fails_closed_globally_on_mixed_guild_state(service):
    svc, fake = service
    plan = await svc.execute("install " + args(), guild_id="7", current_channel_id="10")
    await svc.execute("install " + args(plan.token), guild_id="7", current_channel_id="10")
    states = svc.manager.load_state()
    foreign = states["home"]
    states["home"] = ConsoleState(
        "8", foreign.channel_id, foreign.message_id, foreign.schema_version,
        foreign.layout_hash, foreign.console_type,
    )
    svc.manager.write_state(states)
    fake.fetch_calls.clear()
    fake.edited.clear()
    fake.views.clear()

    results = await svc.restore()

    assert results == {
        key: manager_mod.UpsertResult("stale", "guild-mismatch")
        for key in TARGETS
    }
    assert not fake.fetch_calls
    assert not fake.edited
    assert not fake.views


@pytest.mark.asyncio
async def test_concurrent_confirmed_installs_are_serialized_without_duplicate_create(service):
    svc, fake = service
    one = await svc.execute("install " + args(), guild_id="7", current_channel_id="10", invoker_user_id="one")
    two = await svc.execute("install " + args(), guild_id="7", current_channel_id="10", invoker_user_id="two")
    results = await asyncio.gather(
        svc.execute("install " + args(one.token), guild_id="7", current_channel_id="10", invoker_user_id="one"),
        svc.execute("install " + args(two.token), guild_id="7", current_channel_id="10", invoker_user_id="two"),
    )
    assert all(result.ok for result in results)
    assert len(fake.created) == len(TARGETS)


@pytest.mark.asyncio
async def test_concurrent_confirmed_repairs_are_serialized_without_duplicate_create(service):
    svc, fake = service
    plan = await svc.execute("install " + args(), guild_id="7", current_channel_id="10")
    await svc.execute("install " + args(plan.token), guild_id="7", current_channel_id="10")
    old = svc.manager.load_state()["home"]
    del fake.messages[(old.channel_id, old.message_id)]
    one = await svc.execute("repair", guild_id="7", current_channel_id="10", invoker_user_id="one")
    two = await svc.execute("repair", guild_id="7", current_channel_id="10", invoker_user_id="two")
    results = await asyncio.gather(
        svc.execute(f"repair confirm={one.token}", guild_id="7", current_channel_id="10", invoker_user_id="one"),
        svc.execute(f"repair confirm={two.token}", guild_id="7", current_channel_id="10", invoker_user_id="two"),
    )
    assert all(result.ok for result in results)
    assert len(fake.created) == len(TARGETS) + 1


@pytest.mark.asyncio
async def test_state_write_failure_is_explicit_and_restart_finds_and_reuses_messages(tmp_path):
    fake = FakeDiscordConsole()
    state_path = tmp_path / "state.json"
    svc = ConsoleService(fake, state_path=state_path)
    original = svc.manager.update_state
    calls = 0
    def fail_first(updater):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("disk full")
        return original(updater)
    svc.manager.update_state = fail_first
    plan = await svc.execute("install " + args(), guild_id="7", current_channel_id="10")
    first = await svc.execute("install " + args(plan.token), guild_id="7", current_channel_id="10")
    assert not first.ok and "failed/state-write" in first.text
    assert len(fake.created) == len(TARGETS) and not state_path.exists()
    restarted = ConsoleService(fake, state_path=state_path)
    plan = await restarted.execute("install " + args(), guild_id="7", current_channel_id="10")
    retry = await restarted.execute("install " + args(plan.token), guild_id="7", current_channel_id="10")
    assert retry.ok and len(fake.created) == len(TARGETS)
    assert len(fake.edited) == len(TARGETS) and set(restarted.manager.load_state()) == set(TARGETS)


@pytest.mark.asyncio
async def test_find_failure_fails_closed_without_create(service):
    svc, fake = service
    fake.fail_find.add("10")
    plan = await svc.execute("install " + args(), guild_id="7", current_channel_id="10")
    result = await svc.execute("install " + args(plan.token), guild_id="7", current_channel_id="10")
    assert not result.ok and "home: failed/find-failed" in result.text
    assert all(channel != "10" for _, channel, _ in fake.created)
