"""Stage 0 of the simplicity review: loop jobs and landing rules are counted."""
from __future__ import annotations

from coord_mcp import config, events, loop, queue, stall
from coord_mcp.db import connect


def test_acted_reads_the_usual_shapes():
    assert not events.acted(None) and not events.acted([]) and not events.acted({"fired": False, "owed": {1: 2}})
    assert events.acted({"applied": True}) and events.acted([{"id": 1}]) and events.acted(3)
    assert not events.acted({"attached_cases": 0, "recomputed": 0, "changed": 0})


def test_run_counts_every_job_and_logs_a_failure(tmp_path, monkeypatch):
    c = connect(tmp_path / "t.db")

    def boom(conn):
        raise RuntimeError("x")
    monkeypatch.setattr(loop, "JOBS", [("ok", lambda conn: {"applied": True}), ("quiet", lambda conn: None),
                                       ("bad", boom)])
    errs = []
    out = loop.run(c, lambda: c, lambda connect, name: errs.append(name))
    assert out == {"ok": "acted", "quiet": "no-op", "bad": "error"} and errs == ["bad"]
    loop.run(c, lambda: c, lambda connect, name: None)
    rows = {r["name"]: r for r in events.summary(c)}
    assert rows["loop.ok"]["acted"] == 2 and rows["loop.quiet"]["no-op"] == 2 and rows["loop.bad"]["error"] == 2
    j = {r["name"]: r for r in events.jobs(c)}
    assert j["ok"]["last_acted"] and j["quiet"]["last_acted"] is None and j["bad"]["error_text"] == "RuntimeError: x"


def test_real_jobs_run_on_an_empty_board(tmp_path):
    c = connect(tmp_path / "t.db")
    errs = []
    loop.run(c, lambda: c, lambda connect, name: errs.append(name))
    assert errs == []
    assert loop.run(c, lambda: c, lambda connect, name: None)["checkin_auto"] == "no-op"  # gate not started
    assert {r["name"] for r in events.jobs(c)} >= {"minder", "passive", "checkin_auto"}


def test_retired_switch_is_ignored_with_a_warning(tmp_path, recwarn):
    c = connect(tmp_path / "t.db")
    queue.set_switch(c, "auto_revise", False)
    assert c.execute("SELECT 1 FROM meta WHERE key='switch:auto_revise'").fetchone() is None
    assert any("retired" in str(w.message) for w in recwarn.list)
    c.execute("INSERT INTO meta(key, value) VALUES ('switch:auto_revise', 'off')")
    assert config.stale_rows(c) == [("auto_revise", "off")]


def test_stall_is_the_last_loop_job_and_quiet_on_an_empty_board(tmp_path):
    c = connect(tmp_path / "t.db")
    assert loop.JOBS[-1][0] == "stall"
    out = loop.run(c, lambda: c, lambda connect, name: None)
    assert out.get("stall") == "no-op", out
    assert stall.current(c) == []
