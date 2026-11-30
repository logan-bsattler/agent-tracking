"""One owner per loose end, record-only (workflows/creators.py, Stage 3)."""

from __future__ import annotations

import pytest

from coord_mcp import autotask, config, events, sessions, store
from coord_mcp.db import connect, now
from coord_mcp.workflows import creators, sla

INV = {"done": True, "verdict": "v", "confidence": "high", "evidence": ["e"]}
LATER = now() + (store.MINDER_LOOSE + 5) * 60


@pytest.fixture()
def conn(tmp_path):
    c = connect(tmp_path / "t.db")
    sessions.set_session(c, "MAG", "primary", "local_mag")
    config.FIXED["auto_task_loose"] = True
    yield c
    c.close()


def _done(conn, follow_ups, kind="investigation"):
    tid = store.create_task(conn, kind, "src", {"q": "x"}, assigned_to="MAG")["task_id"]
    store.get_task(conn, tid, reader="MAG")
    store.complete_task(conn, tid, {**INV, "follow_ups": follow_ups})
    return tid, [r["id"] for r in conn.execute("SELECT id FROM follow_ups WHERE task_id=? ORDER BY idx", (tid,))]


def test_owner_reads_who_and_text(conn):
    _, (plain, ben, outside, cond) = _done(conn, [
        {"who": "MAG", "what": "Check the ld_det totals"},
        {"who": "Ben", "what": "Approve the estimate", "reason": "approve"},
        {"who": "Shannon Nelson", "what": "Confirm the cut-off"},
        {"who": "MAG", "what": "Only if the client agrees, rerun the load"}])
    assert creators.owner(conn, plain)[0] == "autotask"
    assert creators.owner(conn, ben)[0] == "master"
    assert creators.owner(conn, outside)[0] == "master"
    assert creators.owner(conn, cond)[0] == "master"


def test_the_pass_agrees_and_a_wrong_creator_is_logged_not_refused(conn):
    src, (fid,) = _done(conn, [{"who": "MAG", "what": "Check the ld_det totals"}])
    events._buf.clear()
    out = autotask.run_loose(conn, LATER)
    assert out and "error" not in out[0]
    assert any(k[1] == "next_step.agree" for k in events._buf)
    assert creators.report(conn)["mismatches"] == []
    # A task claiming the engine made it for a loose end the pass owns: logged, still resolved.
    _, (fid2,) = _done(conn, [{"who": "MAG", "what": "Verify the CIM file"}])
    t = store.create_task(conn, "investigation", "x", {"q": "y", "created_by": "workflow engine (x)"},
                          assigned_to="MAG", parent_id=src)["task_id"]
    assert store.resolve_follow_up(conn, fid2, task_id=t)["state"] == "tasked"
    m = creators.report(conn)["mismatches"]
    assert [(x["follow_up_id"], x["creator"], x["owner"]) for x in m] == [(fid2, "engine", "autotask")]


def test_master_tasking_first_is_never_a_mismatch(conn):
    src, (fid,) = _done(conn, [{"who": "MAG", "what": "Check the ld_det totals"}])
    t = store.create_task(conn, "investigation", "x", {"q": "y"}, assigned_to="MAG", parent_id=src)["task_id"]
    assert creators.observe(conn, fid, t) == "agree"


def test_creator_decisions_are_board_bookkeeping_everywhere():
    for p in creators.CREATOR_PREFIXES:
        assert p in store.NOT_HOLD_PREFIXES and p in sla.AUTOMATED_PREFIXES


def test_claims_is_yes_with_the_toggle_off_and_owner_with_it_on(conn):
    _, (plain, ben) = _done(conn, [{"who": "MAG", "what": "Check the ld_det totals"},
                                   {"who": "Ben", "what": "Approve the estimate", "reason": "approve"}])
    assert config.toggle(conn, "one_creator") is False  # off by default (S4, 2026-11-30)
    assert creators.claims(conn, ben, "autotask") and creators.claims(conn, plain, "engine")
    config.set_toggle(conn, "one_creator", True)
    assert creators.claims(conn, plain, "autotask")
    assert not creators.claims(conn, plain, "engine")
    assert not creators.claims(conn, ben, "autotask")
    assert not creators.claims(conn, "no-such-id", "autotask")
    with pytest.raises(ValueError):
        creators.claims(conn, plain, "nobody")


def test_with_one_creator_on_the_pass_leaves_a_loose_end_it_does_not_own(conn, monkeypatch):
    _, (fid,) = _done(conn, [{"who": "MAG", "what": "Check the ld_det totals"}])
    config.set_toggle(conn, "one_creator", True)
    assert [g["follow_ups"] for g in autotask.plan_loose(conn, LATER)["create"]] == [[fid]]
    monkeypatch.setattr(creators, "owner", lambda c, f: ("engine", "test"))
    plan = autotask.plan_loose(conn, LATER)
    assert plan["create"] == [] and plan["left"].get("owned by another creator (one_creator)") == 1
    assert autotask.run_loose(conn, LATER) == []
