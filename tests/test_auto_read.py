"""Automation review rec 5: a done result whose loose ends the board has all
handled counts as read, so the minder lists only exceptions."""

from __future__ import annotations

import pytest

from coord_mcp import config, store, store_minder
from coord_mcp.db import connect


@pytest.fixture()
def conn(tmp_path):
    c = connect(tmp_path / "t.db")
    config.set_toggle(c, "auto_read", True)
    yield c
    c.close()


def _done(conn, follow_ups):
    tid = store.create_task(conn, "investigation", "Look", {"question": "q"}, assigned_to="Master")["task_id"]
    conn.execute("UPDATE tasks SET state='done', completed_at=1000, result='{}' WHERE id=?", (tid,))
    for i, state in enumerate(follow_ups):
        conn.execute("INSERT INTO follow_ups(id, task_id, idx, who, what, state, created_at) "
                     "VALUES (?,?,?,?,?,?,1000)", (f"{tid}-{i}", tid, i, "Ben", "x", state))
    return tid


def test_only_fully_handled_results_are_marked_read(conn):
    handled = _done(conn, ["tasked", "dropped"])
    still_open = _done(conn, ["tasked", "open"])
    none = _done(conn, [])
    assert store_minder.auto_read(conn, 2000) == 1
    read = {r[0]: r[1] for r in conn.execute("SELECT id, result_read_at FROM tasks")}
    assert read[handled] == 2000 and read[still_open] is None and read[none] is None


def test_toggle_off_marks_nothing(conn):
    _done(conn, ["tasked"])
    config.set_toggle(conn, "auto_read", False)
    assert store_minder.auto_read(conn, 2000) == 0
