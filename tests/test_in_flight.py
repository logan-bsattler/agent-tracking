"""Automation review rec 6: a task in flight over 2 days goes on the minder's list."""

from __future__ import annotations

import pytest

from coord_mcp import store, store_minder
from coord_mcp.db import connect

DAY = 86400
NOW = 100 * DAY


@pytest.fixture()
def conn(tmp_path):
    c = connect(tmp_path / "t.db")
    yield c
    c.close()


def _running(conn, picked_days_ago):
    tid = store.create_task(conn, "investigation", "Look", {"question": "q"}, assigned_to="MAG")["task_id"]
    conn.execute("UPDATE tasks SET picked_up_at=? WHERE id=?", (NOW - picked_days_ago * DAY, tid))
    return tid


def _decide(conn, tid, text, at):
    d = store.record_decision(conn, text, because="b", task_id=tid)["decision_id"]
    conn.execute("UPDATE decisions SET created_at=? WHERE id=?", (at, d))


def test_old_running_task_is_listed_until_a_decision(conn):
    old, fresh = _running(conn, 3), _running(conn, 1)
    assert store_minder.in_flight_aged(conn, NOW) == [old]
    _decide(conn, old, "Runs long: big spec", NOW - DAY)
    assert store_minder.in_flight_aged(conn, NOW) == []
    assert fresh


def test_handed_to_a_server_is_not_listed(conn):
    tid = _running(conn, 5)
    _decide(conn, tid, "Royal handed to Royal - DEVL; waiting", NOW - 4 * DAY)
    assert store_minder.in_flight_aged(conn, NOW) == []
    assert "aged" in store.minder_owed(conn, NOW)
