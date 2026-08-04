"""Tests for SessionDB.fork_session — the atomic branch/fork primitive."""

import json
import sqlite3
import time

import pytest

from hermes_state import SessionDB


@pytest.fixture()
def db(tmp_path):
    """Create a SessionDB with a temp database file."""
    db_path = tmp_path / "test_state.db"
    session_db = SessionDB(db_path=db_path)
    yield session_db
    session_db.close()


# Every messages column except the AUTOINCREMENT id — fork must copy all of
# these verbatim (this is why _insert_message_rows is not reusable here: it
# would not preserve active/compacted).
_COPIED_COLUMNS = (
    "role, content, tool_call_id, tool_calls, tool_name, timestamp, token_count, "
    "finish_reason, reasoning, reasoning_content, reasoning_details, "
    "codex_reasoning_items, codex_message_items, platform_message_id, "
    "observed, active, compacted"
)


def _raw_messages(session_db, session_id):
    """All copied columns of every message row of *session_id*, in insertion order."""
    cursor = session_db._conn.execute(
        f"SELECT {_COPIED_COLUMNS} FROM messages WHERE session_id = ? ORDER BY id",
        (session_id,),
    )
    return [tuple(row) for row in cursor.fetchall()]


def _make_parent(session_db, parent_id="parent-1", model="parent-model"):
    """Parent session with 5 messages: plain user/assistant turns, one
    assistant turn carrying a 2-entry tool_calls list plus its tool result,
    and one compacted row (active=0, compacted=1) constructible only via SQL."""
    session_db.create_session(
        session_id=parent_id,
        source="cli",
        model=model,
        model_config={"temperature": 0.7},
        user_id="user-1",
        cwd="/tmp/parent-cwd",
    )
    session_db.append_message(parent_id, role="user", content="hello")
    session_db.append_message(
        parent_id,
        role="assistant",
        content="let me check",
        tool_calls=[
            {"id": "tc1", "type": "function",
             "function": {"name": "terminal", "arguments": "{}"}},
            {"id": "tc2", "type": "function",
             "function": {"name": "read_file", "arguments": "{}"}},
        ],
    )
    session_db.append_message(
        parent_id, role="tool", content="out1", tool_call_id="tc1", tool_name="terminal"
    )
    session_db.append_message(parent_id, role="assistant", content="done", finish_reason="stop")
    # Compacted row — fork must copy it verbatim, active/compacted flags included.
    session_db._conn.execute(
        "INSERT INTO messages (session_id, role, content, timestamp, token_count, "
        "observed, active, compacted) "
        "VALUES (?, 'user', 'old compacted turn', ?, 42, 1, 0, 1)",
        (parent_id, time.time() - 3600),
    )
    # Keep the parent's counters honest for the SQL-inserted row.
    session_db._conn.execute(
        "UPDATE sessions SET message_count = message_count + 1 WHERE id = ?",
        (parent_id,),
    )
    return parent_id


class TestForkSession:
    def test_fork_copies_all_messages_verbatim(self, db):
        parent_id = _make_parent(db)

        copied = db.fork_session(
            parent_session_id=parent_id,
            new_session_id="fork-1",
            source="discord",
        )

        assert copied == 5
        parent_rows = _raw_messages(db, parent_id)
        fork_rows = _raw_messages(db, "fork-1")
        assert len(fork_rows) == 5
        # Verbatim column copy in the same order — content, timestamps,
        # tool_calls JSON, active/compacted flags all identical.
        assert fork_rows == parent_rows
        # Order is insertion order (AUTOINCREMENT id), preserved by the copy.
        assert [r[0] for r in fork_rows] == ["user", "assistant", "tool", "assistant", "user"]
        assert fork_rows[-1][-2:] == (0, 1)  # compacted row: active=0, compacted=1

        fork_row = db.get_session("fork-1")
        assert fork_row["message_count"] == 5
        # fork_session recomputes tool_call_count as the number of messages
        # carrying tool_calls — append_message instead accumulates the length
        # of each tool_calls list (the parent's counter is 2 here). The
        # recomputed value is the source of truth for the fork.
        assert fork_row["tool_call_count"] == 1
        parent_row = db.get_session(parent_id)
        assert parent_row["tool_call_count"] == 2  # list-length semantics

    def test_fork_preserves_lineage(self, db):
        parent_id = _make_parent(db)

        db.fork_session(
            parent_session_id=parent_id,
            new_session_id="fork-1",
            source="discord",
            model="caller-model",
            model_config={"temperature": 0.2, "_branched_from": "spoofed"},
        )

        row = db.get_session("fork-1")
        assert row["parent_session_id"] == parent_id
        cfg = json.loads(row["model_config"])
        # The primitive forces the real lineage key — the caller cannot spoof it.
        assert cfg["_branched_from"] == parent_id
        # Other caller-supplied model_config keys survive.
        assert cfg["temperature"] == 0.2
        # The parent's non-empty model wins over the caller's.
        assert row["model"] == "parent-model"
        # user_id / cwd are inherited from the parent row.
        assert row["user_id"] == "user-1"
        assert row["cwd"] == "/tmp/parent-cwd"
        assert row["source"] == "discord"

        # The caller's model is used when the parent row has none.
        db.create_session(session_id="parent-2", source="cli")
        db.fork_session(
            parent_session_id="parent-2",
            new_session_id="fork-2",
            source="discord",
            model="caller-model",
        )
        row2 = db.get_session("fork-2")
        assert row2["model"] == "caller-model"
        assert json.loads(row2["model_config"]) == {"_branched_from": "parent-2"}

    def test_fork_fail_closed_on_copy_error(self, db):
        parent_id = _make_parent(db)
        parent_before = db.get_session(parent_id)
        parent_msgs_before = _raw_messages(db, parent_id)

        # Abort every INSERT into messages for the fork's id: the copy step
        # fails mid-transaction, after the sessions-row INSERT already ran.
        db._conn.execute(
            "CREATE TRIGGER fail_fork_copy BEFORE INSERT ON messages "
            "WHEN NEW.session_id = 'fork-boom' "
            "BEGIN SELECT RAISE(ABORT, 'simulated copy failure'); END"
        )

        with pytest.raises(sqlite3.DatabaseError):
            db.fork_session(
                parent_session_id=parent_id,
                new_session_id="fork-boom",
                source="discord",
            )

        # The whole fork rolled back: no session row, no message rows.
        assert db.get_session("fork-boom") is None
        assert _raw_messages(db, "fork-boom") == []
        # Parent row and parent messages are exactly as before.
        assert db.get_session(parent_id) == parent_before
        assert _raw_messages(db, parent_id) == parent_msgs_before

    def test_fork_rejects_duplicate_new_id(self, db):
        parent_id = _make_parent(db)
        db.fork_session(
            parent_session_id=parent_id,
            new_session_id="fork-1",
            source="discord",
            title="original fork",
        )

        with pytest.raises(sqlite3.IntegrityError):
            db.fork_session(
                parent_session_id=parent_id,
                new_session_id="fork-1",  # duplicate — strict INSERT must fail
                source="slack",
                title="usurper fork",
            )

        # The pre-existing fork is not overwritten.
        row = db.get_session("fork-1")
        assert row["source"] == "discord"
        assert row["title"] == "original fork"
        assert row["message_count"] == 5
        assert len(_raw_messages(db, "fork-1")) == 5

    def test_fork_missing_parent_raises(self, db):
        with pytest.raises(ValueError):
            db.fork_session(
                parent_session_id="no-such-parent",
                new_session_id="fork-orphan",
                source="discord",
            )

        # Zero writes.
        session_count = db._conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
        message_count = db._conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        assert session_count == 0
        assert message_count == 0

    def test_fork_title_conflict_derives_unique(self, db):
        _make_parent(db, parent_id="parent-a")
        _make_parent(db, parent_id="parent-b")

        db.fork_session(
            parent_session_id="parent-a",
            new_session_id="fork-a",
            source="discord",
            title="Branch Chat",
        )
        db.fork_session(
            parent_session_id="parent-b",
            new_session_id="fork-b",
            source="discord",
            title="Branch Chat",
        )

        title_a = db.get_session_title("fork-a")
        title_b = db.get_session_title("fork-b")
        assert title_a == "Branch Chat"
        assert title_b  # non-empty
        assert title_a != title_b
        # Derived through the existing get_next_title_in_lineage helper.
        assert title_b == "Branch Chat #2"

    def test_fork_does_not_touch_parent(self, db):
        parent_id = _make_parent(db)
        db.end_session(parent_id, "compression")

        def snapshot(sid):
            return tuple(
                db._conn.execute(
                    "SELECT started_at, ended_at, end_reason, model_config, "
                    "message_count, tool_call_count, title FROM sessions WHERE id = ?",
                    (sid,),
                ).fetchone()
            )

        before = snapshot(parent_id)
        db.fork_session(
            parent_session_id=parent_id,
            new_session_id="fork-1",
            source="discord",
            title="forked copy",
        )
        after = snapshot(parent_id)

        assert after == before
        # Parent messages untouched as well.
        assert len(_raw_messages(db, parent_id)) == 5


class TestForkConcurrency:
    def test_fork_snapshot_consistent_under_concurrent_append(self, db, tmp_path):
        """Probe 7: a concurrent writer on a SECOND connection appending to the
        parent mid-fork must not leak into the fork — the fork copy is the
        transaction-start snapshot. Uses a threading barrier (no sleep-racing):
        the fork's connection proxy pauses inside the write transaction while
        the second writer spins on the SQLite write lock."""
        import threading

        parent_id = _make_parent(db)
        before = _raw_messages(db, parent_id)

        barrier_enter = threading.Barrier(2)
        barrier_release = threading.Barrier(2)

        class _PausingConn:
            def __init__(self, real):
                self._real = real

            def execute(self, sql, parameters=()):
                probe = sql.strip()
                if probe.startswith("INSERT INTO messages") and "SELECT" in probe:
                    barrier_enter.wait(timeout=10)
                    barrier_release.wait(timeout=10)
                return self._real.execute(sql, parameters)

            def __getattr__(self, name):
                return getattr(self._real, name)

        db._conn = _PausingConn(db._conn)

        # Open the second connection BEFORE the fork starts — SessionDB init
        # runs DDL writes that must not contend with the fork's write lock.
        db2 = SessionDB(db_path=tmp_path / "test_state.db")

        fork_result = {}

        def _do_fork():
            fork_result["copied"] = db.fork_session(
                parent_session_id=parent_id,
                new_session_id="fork-race",
                source="discord",
            )

        t1 = threading.Thread(target=_do_fork)
        t1.start()

        # Wait until the fork transaction holds the write lock and is paused
        # at the copy statement, then race an append from a second connection.
        try:
            barrier_enter.wait(timeout=10)
            t2 = threading.Thread(
                target=lambda: db2.append_message(parent_id, role="user", content="racing")
            )
            t2.start()
            time.sleep(0.4)  # let the second writer spin through lock retries
            barrier_release.wait(timeout=10)
            t1.join(timeout=10)
            t2.join(timeout=10)
        finally:
            db2.close()

        assert fork_result["copied"] == 5
        # Fork holds the transaction-start snapshot (5 rows, no "racing").
        assert _raw_messages(db, "fork-race") == before
        # Parent received the racing append after the fork committed.
        assert len(_raw_messages(db, parent_id)) == 6
        assert _raw_messages(db, parent_id)[-1][1] == "racing"
