"""Tests for SessionStore.bind_existing_session (branch-thread dual-live binding).

Unlike switch_session, bind_existing_session never ends or reopens the
*target* session and never touches other keys' mappings: the original key
keeps mapping the original session while a new key is explicitly bound to a
fork session.  The only DB write is displacing a same-key race session (the
key auto-created a different session before the bind landed), which is ended
with end_reason "branch_bind_displace" while its transcript rows are kept.
"""

import pytest

from gateway.config import GatewayConfig, Platform
from gateway.session import SessionSource, SessionStore


@pytest.fixture()
def store(tmp_path, monkeypatch):
    """SessionStore backed by a throwaway SQLite DB under tmp_path.

    Pin DEFAULT_DB_PATH to tmp_path so SessionDB() can't write to the real
    ~/.hermes/state.db. (DEFAULT_DB_PATH is a module-level constant computed
    at hermes_state import time, before pytest's HERMES_HOME monkeypatch
    fires — the autouse fixture's HERMES_HOME override doesn't help here.)
    """
    import hermes_state
    monkeypatch.setattr(hermes_state, "DEFAULT_DB_PATH", tmp_path / "state.db")
    config = GatewayConfig()
    return SessionStore(sessions_dir=tmp_path, config=config)


def _source(chat_id="D123", chat_name="branch-thread"):
    return SessionSource(
        platform=Platform.DISCORD,
        chat_id=chat_id,
        chat_name=chat_name,
        chat_type="dm",
        user_id="U1",
    )


def _create_db_session(store, session_id):
    """Simulate a fork session that already exists in SQLite."""
    store._db.create_session(
        session_id=session_id,
        source=Platform.DISCORD.value,
        user_id="U1",
    )


def test_bind_creates_entry_for_new_key(store):
    """New key -> fresh entry pointing at the existing (fork) session."""
    source = _source()
    _create_db_session(store, "fork-1")

    entry = store.bind_existing_session(
        "agent:main:discord:dm:D123:T1", "fork-1", source
    )

    assert entry is not None
    assert entry.session_key == "agent:main:discord:dm:D123:T1"
    assert entry.session_id == "fork-1"
    assert entry.origin == source
    assert entry.display_name == source.chat_name
    assert entry.platform == source.platform
    assert entry.chat_type == source.chat_type
    assert entry.created_at is not None
    assert entry.updated_at is not None

    # The bound session must stay open: bind never ends/reopens the target.
    row = store._db.get_session("fork-1")
    assert row is not None
    assert row["ended_at"] is None
    assert row["end_reason"] is None


def test_bind_is_idempotent_for_same_session(store):
    """Repeating the same bind is a no-op: same entry, no field churn."""
    source = _source()
    _create_db_session(store, "fork-1")

    entry1 = store.bind_existing_session("key-1", "fork-1", source)
    entry2 = store.bind_existing_session("key-1", "fork-1", source)

    assert entry2.session_id == "fork-1"
    assert entry2.session_key == "key-1"
    assert entry2.created_at == entry1.created_at
    assert entry2.updated_at == entry1.updated_at

    # Still no end_session trace on the bound session.
    row = store._db.get_session("fork-1")
    assert row["ended_at"] is None
    assert row["end_reason"] is None


def test_bind_displaces_race_session(store):
    """Key auto-created session-A before the bind -> bind to session-B
    replaces the entry; A is ended with branch_bind_displace and its
    transcript rows are preserved as evidence (not deleted)."""
    source = _source()
    race_entry = store.get_or_create_session(source)  # session-A via auto-create
    race_session_id = race_entry.session_id
    assert race_session_id != "fork-B"
    store.append_to_transcript(race_session_id, {
        "role": "user", "content": "race message"
    })

    _create_db_session(store, "fork-B")

    entry = store.bind_existing_session(race_entry.session_key, "fork-B", source)

    assert entry is not None
    assert entry.session_key == race_entry.session_key
    assert entry.session_id == "fork-B"

    # Displaced session-A is ended with the displacement reason.
    row_a = store._db.get_session(race_session_id)
    assert row_a is not None
    assert row_a["ended_at"] is not None
    assert row_a["end_reason"] == "branch_bind_displace"

    # Transcript of the displaced session survives intact.
    messages = store._db.get_messages(race_session_id)
    assert [m["content"] for m in messages] == ["race message"]

    # The newly bound fork session stays open.
    row_b = store._db.get_session("fork-B")
    assert row_b["ended_at"] is None


def test_bind_does_not_touch_other_keys(store):
    """Binding key-2 must not mutate key-1's entry or end its session."""
    _create_db_session(store, "fork-1")
    _create_db_session(store, "fork-2")

    entry1 = store.bind_existing_session("key-1", "fork-1", _source(chat_id="D111"))
    store.bind_existing_session("key-2", "fork-2", _source(chat_id="D222"))

    current1 = store.lookup_by_session_id("fork-1")
    assert current1 is not None
    assert current1.session_key == "key-1"
    assert current1.session_id == "fork-1"
    assert current1.created_at == entry1.created_at
    assert current1.updated_at == entry1.updated_at

    # Neither session was ended by the other key's bind.
    assert store._db.get_session("fork-1")["ended_at"] is None
    assert store._db.get_session("fork-2")["ended_at"] is None


def test_bind_persists_across_reload(store, tmp_path):
    """The key -> session mapping survives via sessions.json (_save)."""
    source = _source()
    entry = store.bind_existing_session("key-1", "fork-1", source)

    store2 = SessionStore(sessions_dir=tmp_path, config=GatewayConfig())
    reloaded = store2.lookup_by_session_id("fork-1")

    assert reloaded is not None
    assert reloaded.session_key == "key-1"
    assert reloaded.session_id == "fork-1"
    assert reloaded.created_at == entry.created_at
    assert reloaded.display_name == entry.display_name
    assert reloaded.platform == entry.platform
    assert reloaded.chat_type == entry.chat_type
