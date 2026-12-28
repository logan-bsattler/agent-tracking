"""estimate_watch: every item that needs an estimate reaches the board once,
and the ones stuck without hours reach Ben once. No SharePoint call here."""
from __future__ import annotations

import json

import pytest

from coord_mcp import config, estimate_watch as ew, loop, pipeline, store, triage
from coord_mcp.db import connect

NOW = 1_796_655_600  # 2026-12-07, a Monday
DAY = 86400


@pytest.fixture()
def conn(tmp_path, monkeypatch):
    monkeypatch.setitem(config.TOGGLES, "estimate_watch", True)
    monkeypatch.setattr(store, "now", lambda: NOW)
    c = connect(tmp_path / "t.db")
    yield c
    c.close()


def item(pid, status="New", spec="http://x/fdd.docx", **kw):
    return {"id": pid, "title": f"Item {pid}", "client": "MAG", "status": status, "functionalSpec": spec,
            "pm": "Pat", "developer": None, **kw}


def sync(conn, *items, t=NOW):
    pipeline.sync(conn, {"items": list(items)}, now_ts=t)


def intents(conn, state="open"):
    return [dict(r) for r in conn.execute("SELECT * FROM intents WHERE state=? ORDER BY rowid", (state,))]


def ben(conn, state="open"):
    return [dict(r) for r in conn.execute("SELECT * FROM follow_ups WHERE ref=? AND state=?", (ew.REF, state))]


def finish(conn, tid, estimate=None, follow_ups=()):
    res = {"done": True, "verdict": "v", "confidence": "high", "evidence": ["e"], "follow_ups": list(follow_ups)}
    if estimate:
        res["estimate"] = {"low_hours": estimate[0], "high_hours": estimate[1]}
    store.complete_task(conn, tid, res)


def task(conn, pid, title="Look at it"):
    return store.create_task(conn, "investigation", title, {"q": "x"}, assigned_to="MAG",
                             pipeline_task_id=pid)["task_id"]


def test_proposes_each_item_once_for_every_developer(conn):
    sync(conn, item(1, developer="Ben Sattler"), item(2, "Needs Estimate"), item(3, estHoursLow=8),
         item(4, "In Development"))
    out = ew.run(conn, NOW)
    assert len(out["proposed"]) == 2
    got = intents(conn)
    assert got[0]["summary"] == "MAG: pipeline #1 Item 1 needs an estimate (New, developer Ben Sattler)"
    assert got[1]["context"] == ("pipeline #2; was new; client MAG; pm Pat; spec http://x/fdd.docx; "
                                 "size it (B1 sizing)")
    assert {i["trust"] for i in got} == {"untrusted"}
    assert ew.run(conn, NOW)["acted"] is False
    store.resolve_intent(conn, got[0]["id"], note="no")
    assert ew.run(conn, NOW)["proposed"] == []


def test_no_fdd_says_so_and_is_proposed_again_when_one_lands(conn):
    sync(conn, item(1, spec=None))
    ew.run(conn, NOW)
    first = intents(conn)[0]
    assert "write the FDD first" in first["context"]
    sync(conn, item(1))
    assert ew.run(conn, NOW)["proposed"] == []  # the first is still open
    store.resolve_intent(conn, first["id"], note="held for an FDD")
    assert len(ew.run(conn, NOW)["proposed"]) == 1
    store.resolve_intent(conn, intents(conn)[0]["id"], note="no")
    assert ew.run(conn, NOW)["proposed"] == []


@pytest.mark.parametrize("cover", ["open task", "sized", "open intent", "old intent", "email proposal"])
def test_covered_items_are_skipped(conn, cover):
    sync(conn, item(1))
    if cover == "open task":
        task(conn, "1")
    elif cover == "sized":
        finish(conn, task(conn, "1"), (8, 12))
    elif cover == "email proposal":
        pipeline.propose(conn, "MAG", "item 1")
    else:
        iid = store.propose_intent(conn, "MAG: pipeline #1 needs an estimate", "pipeline")["intent_id"]
        if cover == "old intent":
            store.resolve_intent(conn, iid, note="x")
    assert ew.run(conn, NOW)["proposed"] == []


def test_item_number_is_matched_whole(conn):
    sync(conn, item(1))
    store.propose_intent(conn, "MAG: pipeline #12 needs an estimate", "pipeline")
    assert len(ew.run(conn, NOW)["proposed"]) == 1


def test_stuck_items_reach_ben_once_with_reasons(conn):
    sync(conn, item(1, spec=None), item(2), item(3), item(4), item(5))
    ew.run(conn, NOW)
    finish(conn, task(conn, "2"), (8, 12))
    finish(conn, task(conn, "3"), None, [{"who": "Kelly Hansen", "what": "Answer the four questions"}])
    task(conn, "4")
    finish(conn, task(conn, "5"), (8, 40), [{"who": "Ben", "what": "Pick the range", "reason": "scope"}])
    everything = [item(1, spec=None), item(2), item(3), item(4), item(5)]
    sync(conn, *everything, t=NOW + 2 * DAY)
    assert ew.run(conn, NOW + 2 * DAY)["stuck"] == 0
    late = NOW + 3 * DAY  # Monday to Thursday
    sync(conn, *everything, t=late)
    assert ew.run(conn, late)["stuck"] == 5
    what = ben(conn)[0]["what"]
    for part in ("no FDD: #1", "sized, hours not on the item: #2 (8-12 h)", "waiting on client: #3", "in work: #4",
                 "sized, waiting on Ben: #5 (8-40 h)"):
        assert part in what
    assert ew.run(conn, late)["acted"] is False and len(ben(conn)) == 1


def test_stuck_item_follows_the_items_and_closes(conn):
    sync(conn, item(1), item(2))
    ew.run(conn, NOW)
    late = NOW + 3 * DAY
    sync(conn, item(1), item(2), t=late)
    ew.run(conn, late)
    sync(conn, item(1, estHoursLow=8), item(2), t=late)
    ew.run(conn, late)
    assert ben(conn)[0]["what"].startswith("1 pipeline item without") and "#1" not in ben(conn)[0]["what"]
    sync(conn, item(1, estHoursLow=8), item(2, "Complete"), t=late)
    assert ew.run(conn, late)["closed"] == 1 and ben(conn) == []


def test_a_stuck_item_ben_dropped_does_not_come_back(conn):
    sync(conn, item(1))
    ew.run(conn, NOW)
    late = NOW + 3 * DAY
    sync(conn, item(1), t=late)
    ew.run(conn, late)
    did = store.record_decision(conn, "leave it", "Ben")["decision_id"]
    store.resolve_follow_up(conn, ben(conn)[0]["id"], decision_id=did)
    assert ew.run(conn, late)["acted"] is False and ben(conn) == []


def test_long_stuck_list_fits_a_ben_item():
    es = [{"item": {"id": str(i)}, "reason": "sized, waiting on Ben", "hours": "100-150 h"} for i in range(100, 160)]
    text = ew.stuck_text(es)
    assert len(text) <= 300 and text.startswith("60 pipeline items") and "estimate_watch stuck" in text


def test_does_nothing_when_off_or_on_an_old_cache(conn):
    assert ew.run(conn, NOW) is None  # never synced
    sync(conn, item(1))
    assert ew.run(conn, NOW + 7 * 3600) is None
    config.set_toggle(conn, "estimate_watch", False)
    assert ew.run(conn, NOW) is None and intents(conn) == []


def test_plan_writes_nothing(conn):
    sync(conn, item(1))
    before = conn.total_changes
    assert ew.plan(conn, NOW)["items"][0]["propose"]
    assert conn.total_changes == before and not ew._has(conn, "estimate_watch")


def test_long_title_stays_under_the_intent_cap(conn):
    sync(conn, item(1, title="x" * 255))
    ew.run(conn, NOW)
    s = intents(conn)[0]["summary"]
    assert len(s) <= 200 and s.endswith("needs an estimate (New, developer none)")


def test_a_cache_from_before_the_columns_is_upgraded(conn):
    pipeline.ensure_pipeline(conn)
    conn.executescript("DROP TABLE pipeline_items; CREATE TABLE pipeline_items(id TEXT PRIMARY KEY, client TEXT, "
                       "sp_client TEXT, title TEXT NOT NULL, status TEXT, priority TEXT, developer TEXT, "
                       "start_date TEXT, end_date TEXT, est_low REAL, est_high REAL, pct INTEGER, cvc INTEGER, "
                       "modified TEXT, synced_at INTEGER NOT NULL);")
    old = item(2)
    del old["functionalSpec"]  # the mod before this change does not send it
    sync(conn, item(1, spec=None), old)
    assert {k: v["spec"] for k, v in pipeline.items(conn).items()} == {"1": "", "2": None}


def test_step_2b_proposes_nothing_while_the_watch_is_on(tmp_path, monkeypatch, capsys):
    db = tmp_path / "b.db"
    monkeypatch.setenv("COORD_DB", str(db))
    monkeypatch.setitem(config.TOGGLES, "estimate_watch", True)
    p, st = tmp_path / "p.json", tmp_path / "s.json"
    p.write_text(json.dumps({"items": [item(1)]}))
    st.write_text("{}")
    triage._cli(["estimate-queue", str(p), "--state", str(st)])
    assert json.loads(capsys.readouterr().out)["propose"] == []
    monkeypatch.setitem(config.TOGGLES, "estimate_watch", False)
    triage._cli(["estimate-queue", str(p), "--state", str(st)])
    assert len(json.loads(capsys.readouterr().out)["propose"]) == 1


def test_it_is_a_loop_job_before_stall():
    names = [n for n, _ in loop.JOBS]
    assert names.index("estimate_watch") < names.index("stall")
