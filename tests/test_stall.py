"""Automation review rec 1: the stall alarm over loop_jobs."""
from __future__ import annotations

from coord_mcp import events, loop, stall, store
from coord_mcp.db import connect


def _job(c, name, outcome, t, err=None):
    events.job(name, outcome, err, t=t)
    events.flush(c)


def test_failing_since_starts_on_the_first_error_and_clears_on_success(tmp_path):
    c = connect(tmp_path / "t.db")
    _job(c, "x", events.ERROR, 1000, "boom")
    _job(c, "x", events.ERROR, 2000, "boom")
    assert {j["name"]: j for j in events.jobs(c)}["x"]["failing_since"] == 1000
    _job(c, "x", events.NOOP, 3000)
    assert {j["name"]: j for j in events.jobs(c)}["x"]["failing_since"] is None


def test_a_job_failing_an_hour_is_a_stall_and_notifies_once(tmp_path):
    c = connect(tmp_path / "t.db")
    _job(c, "engine", events.ERROR, 1000, "RuntimeError: x")
    _job(c, "engine", events.ERROR, 1000 + 3600, "RuntimeError: x")
    sent = []
    note = lambda title, body: sent.append(body)  # noqa: E731
    stall.run(c, now_ts=1000 + 3600, notify=note)
    stall.run(c, now_ts=1000 + 3700, notify=note)
    assert len(sent) == 1 and "engine failing" in sent[0]
    assert [p["key"] for p in store.health(c, now_ts=1000 + 3700) if p["key"].startswith("stall")] == \
        ["stall_failing:engine"]
    _job(c, "engine", events.NOOP, 1000 + 3800)
    stall.run(c, now_ts=1000 + 3800, notify=note)
    assert stall.current(c) == [] and c.execute("SELECT COUNT(*) FROM meta WHERE key LIKE 'stall:alerted:%'").fetchone()[0] == 0


def test_idle_with_work_waiting_is_a_stall(tmp_path, monkeypatch):
    c = connect(tmp_path / "t.db")
    monkeypatch.setitem(stall.PROBES, "autotask", lambda conn, t: (4, 100))
    _job(c, "autotask", events.NOOP, 100)
    assert stall.stalls(c, now_ts=100 + 5 * 3600) == []
    found = stall.stalls(c, now_ts=100 + 6 * 3600)
    assert [s["key"] for s in found] == ["stall_idle:autotask"] and "4 item(s)" in found[0]["text"]
    _job(c, "autotask", events.ACTED, 100 + 6 * 3600)
    assert stall.stalls(c, now_ts=100 + 7 * 3600) == []  # acted since
    monkeypatch.setitem(stall.PROBES, "autotask", lambda conn, t: (0, None))
    assert stall.stalls(c, now_ts=100 + 30 * 3600) == []  # nothing waiting



def test_two_minder_prompts_with_no_do_now_id_touched_is_a_stall(tmp_path):
    c = connect(tmp_path / "t.db")
    tid = store.create_task(c, "investigation", "t", {"question": "q"}, assigned_to="MAG")["task_id"]
    text = f"Minder 10:00: master owes work -- Do now, all this turn: 1 tasks to deliver ({tid}). Full list: x"
    for taken in (1000, 2000):
        c.execute("INSERT INTO operator_prompts(action, text, created_at, taken_at) VALUES ('minder', ?, ?, ?)",
                  (text, taken - 10, taken))
    c.commit()
    assert [s["key"] for s in stall.stalls(c, now_ts=3000)] == ["stall_ignored:minder"]
    store.record_decision(c, f"dispatched {tid}", because="x", task_id=tid)  # master acted on it
    assert stall.stalls(c, now_ts=3000) == []
