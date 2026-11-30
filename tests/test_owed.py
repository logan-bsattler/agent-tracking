"""The one owed list (owed.py, simplicity review S3): typed items, the minder
text derived from the same table, and the /board panel."""

from __future__ import annotations

import pytest

from coord_mcp import owed, report, store
from coord_mcp.db import connect, now

MIN = 60


@pytest.fixture()
def conn(tmp_path):
    c = connect(tmp_path / "t.db")
    yield c
    c.close()


def test_every_minder_condition_has_a_kind():
    assert set(dict(store._MINDER_LABELS)) == {k[0] for k in owed.KINDS}
    assert all(k in dict(store._MINDER_LABELS) for k in owed.BATCH_ORDER)


def test_items_are_typed_and_carry_the_next_step():
    found = owed.items({"undelivered": ["aaa111bbb222"], "idle": ["MAG local_mag (x1)"],
                        "case_sla_ben": ["c1 wf/step +2h"]})
    assert [i["kind"] for i in found] == ["undelivered", "idle", "case_sla_ben"]
    idle = found[1]
    assert idle == {"who": "master", "id": "MAG", "kind": "idle", "ref": "MAG local_mag (x1)",
                    "why": "free client sessions beside owed work 15+ min",
                    "next_step": "dispatch, or record why it waits"}
    assert found[0]["next_step"] == "never delivered"  # no next step of its own: the why
    assert found[2]["who"] == "ben"
    assert owed.counts(found) == {"master": 2, "ben": 1}


def test_owed_lists_an_undelivered_task_and_bens_queue(conn):
    tid = store.create_task(conn, "investigation", "t", {"q": "x"}, assigned_to="MAG")["task_id"]
    conn.execute("UPDATE tasks SET created_at=? WHERE id=?", (now() - 60 * MIN, tid))
    store.get_task(conn, tid, reader="MAG")
    store.complete_task(conn, tid, {"done": True, "verdict": "v", "confidence": "high", "evidence": ["e"],
                                    "follow_ups": [{"who": "Ben", "what": "Approve the scope change", "reason": "approve"}]})
    found = owed.owed(conn, now())
    ben = [i for i in found if i["who"] == "ben"]
    assert [i["kind"] for i in ben] == ["ben_item"]
    assert owed.owed(conn, now(), who="ben") == ben


def test_minder_status_carries_the_typed_list_and_board_draws_it(conn):
    m = store.minder_status(conn)
    assert m["owed_items"] == [] and m["owed_by_who"] == {}
    v = store.operator_view(conn)
    v["minder"] = {**m, "owed_items": owed.items({"unread": ["abcdef012345"]})}
    page = report.board_page(v)
    assert 'id="owed"' in page and 'href="/id/abcdef012345"' in page and "result unread" in page
    v["minder"] = m
    assert "Nothing owed." in report.board_page(v)


def test_cli_prints_the_list(tmp_path, monkeypatch, capsys):
    import coord_mcp.db as db
    monkeypatch.setattr(db, "connect", lambda *a, **k: connect(tmp_path / "c.db"))
    assert owed.main([]) == 0
    assert "0 owed" in capsys.readouterr().out


def test_outside_people_are_waiting_rows_chased_after_five_business_days(conn):
    # Feature review rec 2: a loose end on an outside person is a waiting-on
    # row with a chase date; only past that date does master owe a chase.
    INV = {"done": True, "verdict": "v", "confidence": "high", "evidence": ["e"]}
    tid = store.create_task(conn, "investigation", "src", {"q": "x"}, assigned_to="MAG")["task_id"]
    store.get_task(conn, tid, reader="MAG")
    store.complete_task(conn, tid, {**INV, "follow_ups": [
        {"who": "Shannon Nelson", "what": "Confirm the site 20 cut-off"},
        {"who": "MAG", "what": "Check the totals"}]})
    rows = owed.waiting(conn)
    assert [w["who"] for w in rows] == ["Shannon Nelson"] and not rows[0]["due"]
    assert owed.chase_owed(conn, now()) == []
    late = now() + 10 * 24 * 3600
    assert owed.chase_owed(conn, late) == [f"{rows[0]['id']} Shannon Nelson"]
    assert any(i["kind"] == "chase" for i in owed.owed(conn, late))
