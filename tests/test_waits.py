"""Automation review rec 2: failed-retryable tasks wait on something and reopen when it is met."""
from __future__ import annotations

import json

from coord_mcp import store, waits
from coord_mcp.db import connect


def _failed(c, reason, title="t"):
    tid = store.create_task(c, "investigation", title, {"question": "q"}, assigned_to="MAG")["task_id"]
    c.execute("UPDATE tasks SET state='failed', completed_at=100, result=? WHERE id=?",
              (json.dumps({"done": False, "reason": reason, "retryable": True}), tid))
    c.commit()
    return tid


def test_backfill_reads_a_task_id_and_leaves_the_rest_unread(tmp_path):
    c = connect(tmp_path / "t.db")
    dep = store.create_task(c, "investigation", "dep", {"question": "q"}, assigned_to="MAG")["task_id"]
    a = _failed(c, f"Premature: depends on {dep} landing")
    b = _failed(c, "Trigger not met")
    v = _failed(c, "VPN down")
    r = waits.backfill(c)
    assert [(f["task_id"], f["kind"], f["value"]) for f in r["set"]] == [(a, "task", dep)]
    assert [u["task_id"] for u in r["unread"]] == [b]  # VPN is vpn_watch's
    assert waits.open_waits(c) == []  # dry run wrote nothing
    waits.backfill(c, apply=True)
    assert [w["task_id"] for w in waits.open_waits(c)] == [a] and v not in waits.waiting_ids(c)


def test_a_met_wait_reopens_the_task_once_behind_a_decision(tmp_path):
    c = connect(tmp_path / "t.db")
    tid = _failed(c, "x")
    waits.set_wait(c, tid, "date", "2000000000")
    c.commit()
    assert waits.release(c, t=1999999999) == []
    assert waits.release(c, t=2000000001) == [tid]
    row = c.execute("SELECT state, picked_up_at FROM tasks WHERE id=?", (tid,)).fetchone()
    assert row["state"] == "open" and row["picked_up_at"] is None
    assert c.execute("SELECT COUNT(*) FROM decisions WHERE statement LIKE 'Wait met:%' AND task_id=?",
                     (tid,)).fetchone()[0] == 1
    assert waits.release(c, t=2000000002) == []


def test_decision_and_task_waits(tmp_path):
    c = connect(tmp_path / "t.db")
    a, b = _failed(c, "x"), _failed(c, "y")
    dep = store.create_task(c, "investigation", "dep", {"question": "q"}, assigned_to="MAG")["task_id"]
    waits.set_wait(c, a, "decision", "abcdef123456")
    waits.set_wait(c, b, "task", dep)
    assert waits.met(c) == []
    store.record_decision(c, "Ben ruled; lifts abcdef123456", because="x")  # a later decision citing it
    c.execute("UPDATE tasks SET state='done' WHERE id=?", (dep,))
    assert {w["task_id"] for w in waits.met(c)} == {a, b}


def test_a_waiting_failure_is_not_owed_and_the_loop_reopens_it(tmp_path):
    from coord_mcp import loop
    c = connect(tmp_path / "t.db")
    dep = store.create_task(c, "investigation", "dep", {"question": "q"}, assigned_to="MAG")["task_id"]
    a = _failed(c, f"depends on {dep}")
    waits.backfill(c, apply=True)
    owed = store.minder_owed(c, 10**10)
    assert a not in owed["failed"]
    c.execute("UPDATE tasks SET state='done', completed_at=200 WHERE id=?", (dep,))
    c.commit()
    assert "wait_until" in [n for n, _ in loop.JOBS]  # conftest stubs loop.run itself
    assert loop._wait_until(c) == [a]
    assert c.execute("SELECT state FROM tasks WHERE id=?", (a,)).fetchone()[0] == "open"
    assert c.execute("SELECT COUNT(*) FROM decisions WHERE statement LIKE 'Wait met:%' AND task_id=?", (a,)).fetchone()[0] == 1


def test_an_email_wait_holds_an_open_task_until_it_arrives(tmp_path):
    """docs/email-waits.md: held from dispatch, matched by sender and subject, released by the arrival decision."""
    from coord_mcp import owed
    c = connect(tmp_path / "t.db")
    tid = store.create_task(c, "investigation", "patch notes", {"question": "q"}, assigned_to="Furlani")["task_id"]
    waits.set_wait(c, tid, "email", "Rahul|Release  List", t=100)
    c.commit()
    assert store.waiting_on(c)[tid][0]["kind"] == "email"
    assert store.task_deps(c, tid)["waits_on"][0]["met"] is False
    assert waits.match_email(c, "Rahul Singh <rahul@x.com>", "RE: QAD release list for Dec") != []
    assert waits.match_email(c, "Rahul Singh", "lunch") == []
    assert waits.match_email(c, "Shelton King", "release list") == []
    assert [w["who"] for w in owed.waiting(c, 10**10) if w["task_id"] == tid] == ["rahul"]
    waits.arrived(c, tid, msg="AAMk1")
    assert tid not in store.waiting_on(c) and waits.match_email(c, "rahul", "release list") == []
    waits.release(c)
    assert c.execute("SELECT released_at FROM task_waits WHERE task_id=?", (tid,)).fetchone()[0] is not None
    assert c.execute("SELECT state FROM tasks WHERE id=?", (tid,)).fetchone()[0] == "open"


def test_an_email_wait_reopens_a_failed_task(tmp_path):
    c = connect(tmp_path / "t.db")
    tid = _failed(c, "release list not received")
    waits.set_wait(c, tid, "email", "rahul")
    c.commit()
    assert waits.release(c) == []
    waits.arrived(c, tid)
    assert waits.release(c) == [tid]


def test_triage_prints_awaited_and_the_intent_carries_the_task(tmp_path, monkeypatch, capsys):
    """email-kind names the held task; an email-awaited intent needs msg, task and from."""
    import pytest
    from coord_mcp import triage
    monkeypatch.setenv("COORD_DB", str(tmp_path / "t.db"))
    c = connect()
    tid = store.create_task(c, "investigation", "patch notes", {"question": "q"}, assigned_to="Furlani")["task_id"]
    waits.set_wait(c, tid, "email", "rahul|release")
    c.commit()
    triage._cli(["email-kind", "--subject", "Release list", "--sender", "Rahul S <rahul@x.com>"])
    out = capsys.readouterr().out.splitlines()
    assert out[1].startswith(f"awaited {tid} Furlani")
    with pytest.raises(ValueError, match="task"):
        store.propose_intent(c, "Rahul's release list", "email-awaited", "msg AAMk1; from rahul")
    store.propose_intent(c, "Rahul's release list", "email-awaited", f"msg AAMk1; task {tid}; from rahul")
    i = store.list_intents(c)[0]
    assert i["email_message"]["task"] == tid and "waits arrived" in i["handling"]


def test_the_order_card_shows_an_email_wait_with_got_it(tmp_path):
    from coord_mcp.report import _order_card, _order_chips
    c = connect(tmp_path / "t.db")
    tid = store.create_task(c, "investigation", "patch notes", {"question": "q"}, assigned_to="Furlani")["task_id"]
    waits.set_wait(c, tid, "email", "rahul|release")
    deps = store.task_deps(c, tid)
    card = _order_card({"id": tid, "deps": deps})
    assert "email from rahul" in card and "Got it" in card and "/board/task/email" not in card
    assert "/board/task/email" not in _order_chips({"waits_on": deps["waits_on"]})
    waits.remove_email(c, tid)
    assert store.task_deps(c, tid)["waits_on"] == []
