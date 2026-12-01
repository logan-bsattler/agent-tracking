"""coord_list_tasks, task times on get_task, and the /board created filter."""

from __future__ import annotations

from datetime import datetime

import pytest

from coord_mcp import report, store, task_list
from coord_mcp.db import connect


@pytest.fixture()
def conn(tmp_path):
    c = connect(tmp_path / "test.db")
    yield c
    c.close()


DRAFT = {"done": True, "to": "a@x.com", "subject": "RE: Furlani new field locations",
         "body_path": "C:/x/body.txt", "summary": "reply"}


def _task(conn, title, kind="investigation", client="Moog", created=None, **kw):
    tid = store.create_task(conn, kind, title, {"q": 1}, assigned_to=client, **kw)["task_id"]
    if created is not None:
        conn.execute("UPDATE tasks SET created_at=? WHERE id=?", (created, tid))
    return tid


def _finish(conn, tid, state="done", at=None, result=None):
    conn.execute("UPDATE tasks SET state=?, completed_at=?, result=? WHERE id=?",
                 (state, at or store.now(), __import__("json").dumps(result or {"done": True}), tid))


def test_parse_when():
    t = int(datetime(2026, 11, 30, 15, 0).timestamp())
    midnight = int(datetime(2026, 11, 30).timestamp())
    assert task_list.parse_when("today", t=t) == midnight
    assert task_list.parse_when("yesterday", t=t) == midnight - 86400
    assert task_list.parse_when("2d", t=t) == t - 2 * 86400
    assert task_list.parse_when("3h", t=t) == t - 3 * 3600
    assert task_list.parse_when("2026-11-30") == midnight
    assert task_list.parse_when("2026-11-30T00:00:00") == midnight
    assert task_list.parse_when("2026-11-30T00:00:00Z") == int(datetime.fromisoformat("2026-11-30T00:00:00+00:00").timestamp())
    assert task_list.parse_when(str(midnight)) == midnight
    with pytest.raises(ValueError, match="today"):
        task_list.parse_when("last tuesday")


def test_counts_and_rows_for_today(conn):
    today = task_list.parse_when("today")
    old = _task(conn, "Old work", created=today - 86400 * 3)
    _finish(conn, old)                                   # finished today, created earlier
    a = _task(conn, "New open")
    b = _task(conn, "New failed", client="Royal")
    _finish(conn, b, "failed")
    out = task_list.list_tasks(conn, created_since="today")
    assert out["counts"] == {"created": 2, "open": 1, "done": 1, "failed": 1}
    assert [r["id"] for r in out["tasks"]] == [b, a] and out["total"] == 2
    row = out["tasks"][0]
    assert set(row) == {"id", "title", "kind", "state", "client", "created_at", "completed_at", "parent_id"}
    assert row["completed_at"] and out["tasks"][1]["completed_at"] is None
    only = task_list.list_tasks(conn, created_since="today", counts_only=True)
    assert "tasks" not in only and only["counts"]["created"] == 2
    assert task_list.list_tasks(conn, client="royal")["total"] == 1
    assert task_list.list_tasks(conn, state="open")["total"] == 1
    assert task_list.list_tasks(conn, completed_since="today")["total"] == 2
    assert task_list.list_tasks(conn, created_before="today")["tasks"][0]["id"] == old


def test_filters_parent_ben_direct_and_limit(conn):
    root = _task(conn, "Root", pipeline_task_id="1")
    kid = _task(conn, "Kid", parent_id=root)
    store.create_task(conn, "investigation", "Ben ask", {"from": "ben-direct"}, assigned_to="Moog")
    assert [r["id"] for r in task_list.list_tasks(conn, parent_id=root)["tasks"]] == [kid]
    assert [r["title"] for r in task_list.list_tasks(conn, ben_direct=True)["tasks"]] == ["Ben ask"]
    assert task_list.list_tasks(conn, ben_direct=False)["total"] == 2
    lim = task_list.list_tasks(conn, limit=1)
    assert lim["shown"] == 1 and lim["total"] == 3


def test_query_matches_title_and_draft_subject(conn):
    d = _task(conn, "Reply to Corwin", kind="draft_reply")
    _finish(conn, d, result=DRAFT)
    _task(conn, "CVC0423-105 compile", kind="code_change")
    hit = task_list.list_tasks(conn, query="new field LOCATIONS")["tasks"]
    assert [r["id"] for r in hit] == [d]
    assert hit[0]["subject"] == DRAFT["subject"] and hit[0]["outlook"] == "not_drafted"
    assert task_list.list_tasks(conn, query="cvc0423-105")["total"] == 1
    store.record_decision(conn, f"{d} drafted to Outlook Drafts", task_id=d)
    assert task_list.list_tasks(conn, query="corwin")["tasks"][0]["outlook"] == "drafted"


def test_get_task_and_result_carry_times_and_outlook(conn):
    tid = _task(conn, "Reply", kind="draft_reply")
    got = store.get_task(conn, tid)
    assert got["created_at"] and "completed_at" not in got and "outlook" not in got
    _finish(conn, tid, result=DRAFT)
    got = store.get_task(conn, tid)
    assert got["completed_at"] and got["outlook"] == "not_drafted"
    res = store.get_task_result(conn, tid, ["subject"])
    assert res["created_at"] and res["completed_at"] and res["outlook"] == "not_drafted"


def test_board_created_today_kpi_and_card(conn):
    _task(conn, "Fresh one")
    v = store.operator_view(conn)
    v["created_today"] = task_list.list_tasks(conn, created_since="today")["tasks"]
    plain = report.board_page(dict(v))
    assert "Created today" in plain and 'id="created"' not in plain
    shown = report.board_page(dict(v), created="today")
    assert 'id="created"' in shown and "Fresh one" in shown
