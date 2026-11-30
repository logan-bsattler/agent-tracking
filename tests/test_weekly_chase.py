"""Automation review rec 7: a weekly chase list, one Ben item per client."""

from __future__ import annotations

import pytest

from coord_mcp import config, owed, store
from coord_mcp.db import connect

DAY = 86400
NOW = 1_800_000_000


@pytest.fixture()
def conn(tmp_path):
    c = connect(tmp_path / "t.db")
    config.set_toggle(c, "weekly_chase", True)
    yield c
    c.close()


def _waiting_on(conn, who, client="MAG"):
    tid = store.create_task(conn, "investigation", "Look", {"question": "q"}, assigned_to=client)["task_id"]
    conn.execute("INSERT INTO follow_ups(id, task_id, idx, who, what, state, created_at) "
                 "VALUES (?,?,0,?,'send the file','open',?)", (tid + "f", tid, who, NOW - 30 * DAY))
    return tid + "f"


def _chase_items(conn):
    return conn.execute("SELECT id, client, what, state FROM follow_ups WHERE ref LIKE 'chase:%'").fetchall()


def test_one_item_per_client_once_a_week_then_closed(conn):
    a = _waiting_on(conn, "Dave Roe")
    _waiting_on(conn, "Emily Durdan")
    _waiting_on(conn, "Jim Ward", client="Yamamoto")
    assert len(owed.weekly_chase(conn, NOW)["opened"]) == 2
    items = {r["client"]: r for r in _chase_items(conn)}
    assert "Chase 2 loose end(s) MAG" in items["MAG"]["what"] and "Dave Roe, Emily Durdan" in items["MAG"]["what"]
    assert owed.weekly_chase(conn, NOW + 60) is None  # same week
    conn.execute("UPDATE follow_ups SET state='dropped' WHERE id=? OR who='Emily Durdan'", (a,))
    r = owed.weekly_chase(conn, NOW + 7 * DAY)
    assert len(r["closed"]) == 1 and len(r["refreshed"]) == 1
    states = {x["client"]: x["state"] for x in _chase_items(conn)}
    assert states["MAG"] != "open" and states["Yamamoto"] == "open"


def test_toggle_off_does_nothing(conn):
    _waiting_on(conn, "Dave Roe")
    config.set_toggle(conn, "weekly_chase", False)
    assert owed.weekly_chase(conn, NOW) is None
