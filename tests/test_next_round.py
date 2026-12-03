"""Step 2 of the dispatch automation: a request_changes dod_review opens the
next round (store.next_round, switch auto_revise); after the second
request_changes in the chain the call is Ben's ("Two rounds, then Ben")."""

from __future__ import annotations

import json

import pytest

from coord_mcp import config, queue, store
from coord_mcp.db import connect

SELF = [{"item": "a", "met": True, "note": "ok"}]


@pytest.fixture()
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DOCS_ROOT", tmp_path / "docs")
    monkeypatch.setattr(store, "AGENTS_ROOT", tmp_path / "agents")
    c = connect(tmp_path / "t.db")
    config.FIXED["auto_revise"] = True
    yield c
    c.close()


def _finish(conn, tid):
    store.complete_task(conn, tid, {"done": True, "summary": "s", "path": "C:/x/report.html",
                                    "deliverable_type": "status-report", "dod_path": "dod/status-report.md",
                                    "self_check": SELF})


def _review_of(conn, tid):
    return conn.execute("SELECT id FROM tasks WHERE parent_id=? AND kind='dod_review'", (tid,)).fetchone()["id"]


def _request_changes(conn, review_id, items=("Fix the date",)):
    return store.complete_task(conn, review_id, {
        "done": True, "verdict": "request_changes", "summary": "s", "path": "p", "dod_path": "d",
        "criteria": [{"item": "a", "met": False}],
        "findings": [{"criterion": "a", "severity": "blocker", "note": "date wrong"}],
        "follow_ups": [{"who": "MAG", "what": w} for w in items]})


def _deliverable(conn):
    tid = store.create_task(conn, "deliverable", "Status report", {"format": "html", "deliverable_type": "status-report"},
                            assigned_to="MAG")["task_id"]
    _finish(conn, tid)
    return tid


def test_request_changes_opens_the_next_round(conn):
    d1 = _deliverable(conn)
    rv = _review_of(conn, d1)
    out = _request_changes(conn, rv, ("Fix the date", "Add the owner"))
    nxt = out["next_round"]
    t = conn.execute("SELECT * FROM tasks WHERE id=?", (nxt["task_id"],)).fetchone()
    assert t["kind"] == "deliverable" and t["parent_id"] == d1 and t["assigned_to"] == "MAG"
    assert t["title"] == "Revise: Status report"
    spec = json.loads(t["spec"])
    assert spec["findings"] == ["Fix the date", "Add the owner"] and spec["revises"] == d1
    assert spec["format"] == "html" and spec["deliverable_type"] == "status-report"
    fus = conn.execute("SELECT state, resolved_by FROM follow_ups WHERE task_id=?", (rv,)).fetchall()
    assert [(f["state"], f["resolved_by"]) for f in fus] == [("tasked", nxt["task_id"])] * 2


def test_round_cap_accepts_as_is_with_no_ben_item(conn, monkeypatch):
    """Ben, 2026-11-27: revise up to REVIEW_ROUNDS (4), then accept as is; no Ben item."""
    assert store.REVIEW_ROUNDS == 4
    monkeypatch.setattr(store, "REVIEW_ROUNDS", 2)  # reach the cap in two rounds
    d1 = _deliverable(conn)
    d2 = _request_changes(conn, _review_of(conn, d1))["next_round"]["task_id"]
    _finish(conn, d2)
    rv2 = _review_of(conn, d2)
    out = _request_changes(conn, rv2, ("Still wrong",))
    assert out["next_round"]["round_cap"] is True
    assert conn.execute("SELECT COUNT(*) FROM tasks WHERE kind='deliverable'").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM follow_ups WHERE task_id=? AND who='Ben'", (rv2,)).fetchone()[0] == 0
    dec = conn.execute("SELECT statement FROM decisions WHERE id=?", (out["next_round"]["decision_id"],)).fetchone()[0]
    assert dec.startswith("Round cap:") and "accepted as is" in dec
    client = conn.execute("SELECT state FROM follow_ups WHERE task_id=? AND who='MAG'", (rv2,)).fetchone()
    assert client["state"] == "dropped"


def test_an_open_revision_takes_the_findings(conn):
    d1 = _deliverable(conn)
    live = store.create_task(conn, "deliverable", "Revise by hand", {"revises": d1}, assigned_to="MAG",
                             parent_id=d1)["task_id"]
    out = _request_changes(conn, _review_of(conn, d1))
    assert out["next_round"] == {"task_id": live, "folded": True}
    assert conn.execute("SELECT COUNT(*) FROM tasks WHERE kind='deliverable'").fetchone()[0] == 2


def test_approve_and_switch_off_do_nothing(conn):
    d1 = _deliverable(conn)
    config.FIXED["auto_revise"] = False
    assert "next_round" not in _request_changes(conn, _review_of(conn, d1))
    assert conn.execute("SELECT COUNT(*) FROM tasks WHERE kind='deliverable'").fetchone()[0] == 1


def _approve(conn, review_id, items=()):
    return store.complete_task(conn, review_id, {
        "done": True, "verdict": "approve", "summary": "s", "path": "p", "dod_path": "d",
        "criteria": [{"item": "a", "met": True}],
        "findings": [{"criterion": "a", "severity": "minor", "note": "n"}] if items else [],
        "follow_ups": [{"who": "MAG", "what": w} for w in items]})


def test_approve_with_notes_opens_no_round_and_carries_the_notes(conn):
    """Ben 2026-12-03 (3c9c3f62ea77): an approve is never a new round. Rec 4's
    notes revision was reviewed, approved with notes again and looped."""
    d1 = _deliverable(conn)
    rv = _review_of(conn, d1)
    nxt = _approve(conn, rv, ("Tidy the legend", "Add a date"))["next_round"]
    assert nxt.get("carried") is True and "task_id" not in nxt, nxt
    assert conn.execute("SELECT COUNT(*) FROM tasks WHERE kind='deliverable'").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM follow_ups WHERE task_id=? AND state='open'", (rv,)).fetchone()[0] == 0
    from coord_mcp.direct import version_notes
    assert version_notes(conn, d1) == ["Tidy the legend; Add a date"]


def test_approve_with_no_client_notes_does_nothing(conn):
    d1 = _deliverable(conn)
    assert "next_round" not in _approve(conn, _review_of(conn, d1))
    assert conn.execute("SELECT COUNT(*) FROM tasks WHERE kind='deliverable'").fetchone()[0] == 1


def test_notes_backlog_dry_run_writes_nothing(conn):
    config.FIXED["auto_revise"] = False
    d1 = _deliverable(conn)
    rv = _review_of(conn, d1)
    _approve(conn, rv, ("Tidy the legend",))
    config.FIXED["auto_revise"] = True
    rows = store.notes_backlog(conn)
    assert [r["review_id"] for r in rows] == [rv]
    assert conn.execute("SELECT COUNT(*) FROM tasks WHERE kind='deliverable'").fetchone()[0] == 1
    store.notes_backlog(conn, apply=True)
    assert conn.execute("SELECT COUNT(*) FROM tasks WHERE kind='deliverable'").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM follow_ups WHERE task_id=? AND state='open'", (rv,)).fetchone()[0] == 0


def test_next_round_revision_is_not_held(conn):
    # 2026-11-30: the "Next round:" decision on the revision read as master
    # holding it, so revisions never auto-dispatched.
    d1 = _deliverable(conn)
    nxt = _request_changes(conn, _review_of(conn, d1))["next_round"]["task_id"]
    assert nxt not in store.held_tasks(conn, store.now())


def test_child_inherits_its_parents_client(conn):
    root = store.create_task(conn, "investigation", "Root", {"goal": "g", "priority": "normal"},
                             assigned_to="MAG", pipeline_proposal={"title": "MAG line"})["task_id"]
    kid = store.create_task(conn, "investigation", "Kid", {"goal": "g"}, parent_id=root)["task_id"]
    own = store.create_task(conn, "investigation", "Own", {"goal": "g"}, assigned_to="LNK", parent_id=root)["task_id"]
    got = dict(conn.execute("SELECT id, assigned_to FROM tasks WHERE id IN (?,?)", (kid, own)).fetchall())
    assert got == {kid: "MAG", own: "LNK"}


def test_a_round_does_not_copy_the_base_asks(conn):
    # MAG 1d2a7b373e86 (2026-12-02) redid three fixes its base had done: the spec carried them
    tid = store.create_task(conn, "deliverable", "FDDs", {"format": "docx", "changes": ["old fix"], "fixes": ["x"]},
                            assigned_to="MAG")["task_id"]
    _finish(conn, tid)
    nxt = _request_changes(conn, _review_of(conn, tid))["next_round"]
    spec = json.loads(conn.execute("SELECT spec FROM tasks WHERE id=?", (nxt["task_id"],)).fetchone()[0])
    assert "changes" not in spec and "fixes" not in spec and spec["format"] == "docx"
    assert "redo none" in spec["instructions"]


def test_a_review_of_already_revised_work_opens_no_round(conn):
    d1 = _deliverable(conn)
    rv = _review_of(conn, d1)
    d2 = store.create_task(conn, "deliverable", "Revise by hand", {"revises": d1}, assigned_to="MAG",
                           parent_id=d1)["task_id"]
    _finish(conn, d2)
    out = _request_changes(conn, rv)["next_round"]
    assert out["stale"] is True and out["newer"] == d2
    assert conn.execute("SELECT COUNT(*) FROM tasks WHERE kind='deliverable'").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM follow_ups WHERE task_id=? AND state='open'", (rv,)).fetchone()[0] == 0


def test_a_missing_absolute_checklist_falls_back_or_opens_no_review(conn, tmp_path):
    # C:/development/agents/dod/kdd.md and xlsx.md did not exist; reviews looped (2026-12-03)
    (tmp_path / "docs" / "MAG" / "dod").mkdir(parents=True)
    (tmp_path / "docs" / "MAG" / "dod" / "kdd.md").write_text("- a\n")
    gone = str(tmp_path / "agents" / "dod")
    a = store.create_task(conn, "deliverable", "KDD", {"deliverable_type": "kdd", "dod_path": gone + "/kdd.md"},
                          assigned_to="MAG")["task_id"]
    _finish(conn, a)
    spec = json.loads(conn.execute("SELECT spec FROM tasks WHERE parent_id=? AND kind='dod_review'", (a,)).fetchone()[0])
    assert spec["dod_path"] == str(tmp_path / "docs" / "MAG" / "dod" / "kdd.md")
    b = store.create_task(conn, "deliverable", "Book", {"deliverable_type": "wave", "dod_path": gone + "/xlsx.md"},
                          assigned_to="MAG")["task_id"]
    _finish(conn, b)
    assert conn.execute("SELECT 1 FROM tasks WHERE parent_id=? AND kind='dod_review'", (b,)).fetchone() is None
    d = conn.execute("SELECT statement FROM decisions WHERE task_id=?", (b,)).fetchone()[0]
    assert d.startswith(f"No review for {b}: checklist")
