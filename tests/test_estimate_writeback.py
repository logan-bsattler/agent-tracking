"""estimate_writeback: approved hours queue for SharePoint, and nothing else
does. The mod's side is played by claim() and done(); no SharePoint call here."""
from __future__ import annotations

import pytest

from coord_mcp import config, estimate_writeback as wb, pipeline, store
from coord_mcp.db import connect, now

pytestmark = pytest.mark.ben_checks  # the band settles a sizing as it lands


@pytest.fixture()
def conn(tmp_path, monkeypatch):
    monkeypatch.setitem(config.TOGGLES, "estimate_writeback", True)
    c = connect(tmp_path / "t.db")
    yield c
    c.close()


def sync(conn, *items):
    pipeline.sync(conn, {"items": [{"id": i, "title": f"Item {i}", "client": "MAG", "status": "New", **kw}
                                   for i, kw in items]})


def sized(conn, pid, low, high, title=None, asks=True, verdict="v", parent=None):
    """A finished sizing; inside the band its approval item settles by itself."""
    tid = store.create_task(conn, "investigation", title or f"Size pipeline #{pid}", {"q": "x"}, assigned_to="MAG",
                            pipeline_task_id=pid, parent_id=parent)["task_id"]
    fus = [{"who": "Ben", "what": f"Approve the estimate, {low}-{high} h", "reason": "approve"}] if asks else []
    store.complete_task(conn, tid, {"done": True, "verdict": verdict, "confidence": "high", "evidence": ["e"],
                                    "estimate": {"low_hours": low, "high_hours": high}, "follow_ups": fus})
    return tid


def ben(conn, tid, said, because="Ben: approve as is"):
    return store.record_decision(conn, said, because, tid)["decision_id"]


def close_asks(conn, tid, did):
    for f in conn.execute("SELECT id FROM follow_ups WHERE task_id=? AND state='open'", (tid,)).fetchall():
        store.resolve_follow_up(conn, f["id"], decision_id=did)


def look(conn):
    return {e["item"]["id"]: (e["action"], e["why"]) for e in wb.plan(conn)["entries"]}


def told(conn):
    return [r["what"] for r in conn.execute("SELECT what FROM follow_ups WHERE ref=? AND state='open'", (wb.REF,))]


def test_a_band_approval_is_written_once_and_recorded(conn):
    sync(conn, (1, {}))
    tid = sized(conn, "1", 8, 12)
    assert wb.run(conn)["queued"] == 1
    assert wb.claim(conn) == {"item_id": 1, "low": 8, "high": 12}
    assert wb.claim(conn) is None  # one at a time
    r = wb.done(conn, "1", "ok", 8, 12)
    d = conn.execute("SELECT * FROM decisions WHERE id=?", (r["decision_id"],)).fetchone()
    assert d["statement"] == f"Estimate hours on SharePoint: pipeline #1 8-12 h (task {tid}), written"
    assert d["task_id"] == tid and "approved in decision" in d["because"]
    assert look(conn)["1"][0] == "done"
    assert wb.run(conn)["acted"] is False and wb.claim(conn) is None


def test_a_finished_range_alone_is_not_approval(conn):
    sync(conn, (1, {}), (2, {}))
    sized(conn, "1", 20, 32)            # outside the band: Ben's item stays open
    sized(conn, "2", 8, 12, asks=False)  # nobody asked, nobody approved
    assert look(conn) == {}


def test_bens_approval_is_written(conn):
    sync(conn, (1, {}))
    tid = sized(conn, "1", 48, 76)
    close_asks(conn, tid, ben(conn, tid, "Sizing approved as is: 48-76 h, TEST 12/23"))
    assert look(conn)["1"] == ("write", None)


def test_bens_yes_without_numbers_takes_them_from_the_item_it_closed(conn):
    sync(conn, (1, {}))
    tid = sized(conn, "1", 20, 32)
    close_asks(conn, tid, ben(conn, tid, "Approved the estimate", "Ben 2026-12-28: yes"))
    assert look(conn)["1"] == ("write", None)


@pytest.mark.parametrize("said,because", [
    ("Hold the 20-32 h until Ben approves", "Ben: not yet"),
    ("Ben has not approved 20-32 h", "Ben: no"),
    ("Reviewed and approved 20-32 h", "dod_review approve; master default; Ben may override"),
    ("Approved 20-32 h", "Ben's queue: #1 approval pending"),
    ("Approved 20-32 h", "Ben must confirm"),
    ("Approved the approach", "Ben: go ahead"),
    ("Approved 24-40 h", "Ben: yes"),  # not a range anyone sized
])
def test_what_does_not_count_as_bens_approval(conn, said, because):
    sync(conn, (1, {}))
    ben(conn, sized(conn, "1", 20, 32), said, because)
    assert look(conn) == {}


def test_a_band_approval_of_a_piece_of_the_item_is_not_written(conn):
    sync(conn, (1, {}), (2, {}), (3, {}), (4, {}))
    sized(conn, "1", 128, 180, asks=False)
    sized(conn, "1", 12, 16)                                  # a spike beside its build
    sized(conn, "2", 8, 8, verdict="Size an 8 h config check first; hold the build (20-28 h)")
    sized(conn, "3", 12, 16, title="RAID 779 label print")    # work on a broad line, not its sizing
    root = sized(conn, "4", 2, 16, asks=False)
    sized(conn, "4", 8, 8, title="#4 estimate", parent=root)
    got = look(conn)
    assert got["1"] == ("wait", "the item has other ranges too: 128-180 h")
    assert got["2"][0] == "wait" and "part of the item" in got["2"][1]
    assert "3" not in got
    assert got["4"][0] == "wait"
    assert wb.run(conn)["queued"] == 0


def test_an_item_sized_again_waits_for_a_new_approval(conn, monkeypatch):
    sync(conn, (1, {}))
    t = now()
    sized(conn, "1", 20, 24)
    monkeypatch.setattr(store, "now", lambda: t + 60)
    b = sized(conn, "1", 12, 16, asks=False)
    assert "sized again at 12-16 h" in look(conn)["1"][1]
    monkeypatch.setattr(store, "now", lambda: t + 120)
    ben(conn, b, "Approve 12-16 h for this item")
    assert look(conn)["1"] == ("write", None)


def test_an_approval_that_names_other_items_or_ranges_waits(conn):
    sync(conn, (1, {}), (2, {}), (3, {}))
    a = sized(conn, "1", 20, 32)
    did = ben(conn, a, "Approve 20-32 h on #2, drop #1")
    assert look(conn)["1"] == ("wait", "the approval also names #2")
    store.record_decision(conn, "Approve 20-32 h on pipeline #2", "Ben: that one", a, supersedes=did)
    assert look(conn) == {"2": ("write", None)}
    c = sized(conn, "3", 40, 56)
    ben(conn, c, "Approve 40-56 h add-on, 88-120 h total")
    assert look(conn)["3"] == ("wait", "the approval names more than one range")


def test_an_open_question_about_the_hours_or_a_hold_waits(conn):
    sync(conn, (1, {}), (2, {}))
    a = sized(conn, "1", 48, 76)
    close_asks(conn, a, ben(conn, a, "Approved 48-76 h"))
    other = sized(conn, "2", 8, 12)
    conn.execute("INSERT INTO follow_ups(id, task_id, idx, who, what, state, created_at) VALUES "
                 "('q', ?, 9, 'Ben', 'Pick the pipeline #1 developer: Jay quoted 16 h', 'open', ?)", (other, now()))
    assert look(conn)["1"][1] == "Ben's item q about its hours is open"
    wb.run(conn)
    conn.commit()
    pipeline._set_meta(conn, wb.HOLD_KEY, ["2"])
    conn.commit()
    assert look(conn)["2"] == ("wait", "held")
    assert wb.claim(conn) is None  # held after it was queued
    wb.run(conn)
    assert conn.execute("SELECT COUNT(*) FROM estimate_writes").fetchone()[0] == 0


def test_hours_on_the_item_are_left_and_ben_is_told_once(conn):
    sync(conn, (1, {"estHoursLow": 10, "estHoursHigh": 16}), (2, {"estHoursLow": 5}), (3, {}))
    for pid in "123":
        sized(conn, pid, 8, 12)
    out = wb.run(conn)
    assert out["queued"] == 1 and out["differs"] == 2
    assert len(told(conn)) == 1 and "#1 has 10-16 h, approved 8-12 h" in told(conn)[0] and "#2 has 5-none h" in told(conn)[0]
    wb.claim(conn)  # filled in on SharePoint since the last sync
    assert wb.done(conn, "3", "has_hours", 6, 6)["status"] == "differs"
    assert len(told(conn)) == 1 and "#3 has 6-6 h" in told(conn)[0]
    fid = conn.execute("SELECT id FROM follow_ups WHERE ref=?", (wb.REF,)).fetchone()[0]
    store.resolve_follow_up(conn, fid, decision_id=ben(conn, None, "Leave them"))
    assert wb.run(conn)["acted"] is False and told(conn) == []


def test_a_lost_report_is_safe_and_an_error_waits(conn):
    sync(conn, (1, {}))
    sized(conn, "1", 8, 12)
    t = now()
    wb.run(conn, t)
    assert wb.claim(conn, t) and wb.claim(conn, t + 5) is None
    assert wb.claim(conn, t + wb.LEASE + 1)["item_id"] == 1  # the lease lapsed
    assert wb.done(conn, "1", "ok", None, None, now_ts=t)["status"] == "error"  # read back empty: not recorded
    assert wb.claim(conn, t + 5) is None
    assert wb.claim(conn, t + wb.RETRY + 1)
    assert wb.done(conn, "1", "has_hours", 8, 12)["status"] == "ok"  # the first write had landed
    with pytest.raises(ValueError):
        wb.done(conn, "1", "ok", 8, 12)


def test_off_by_default_and_a_stale_cache_does_nothing(conn, monkeypatch):
    sync(conn, (1, {}))
    sized(conn, "1", 8, 12)
    assert wb.run(conn, now() + 7 * 3600) is None
    wb.run(conn)
    monkeypatch.setitem(config.TOGGLES, "estimate_writeback", False)
    assert wb.run(conn) is None and wb.claim(conn) is None


def test_the_toggle_ships_off():
    assert config.TOGGLES["estimate_writeback"] is False


def test_dry_run_writes_nothing(conn, monkeypatch, capsys):
    from coord_mcp import db
    sync(conn, (1, {}))
    sized(conn, "1", 8, 12)
    conn.commit()
    path = conn.execute("PRAGMA database_list").fetchone()[2]
    monkeypatch.setattr(db, "connect", lambda *a: connect(path))
    assert wb.main(["dry-run"]) == 0
    assert "WOULD WRITE (1)\n#1  8-12 h" in capsys.readouterr().out
    assert not wb._has(conn, "estimate_writes")


def test_the_mods_two_routes(conn):
    import json
    import socket
    import threading
    import time
    import urllib.error
    import urllib.parse
    import urllib.request

    from coord_mcp import report
    sync(conn, (1, {}))
    sized(conn, "1", 10, 12.5)
    wb.run(conn)
    conn.commit()
    path = conn.execute("PRAGMA database_list").fetchone()[2]
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    threading.Thread(target=report.serve, args=(lambda: connect(path),), kwargs={"port": port}, daemon=True).start()

    def post(route, **form):
        for _ in range(50):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/estimate-write/{route}",
                                            data=urllib.parse.urlencode(form).encode()) as r:
                    return json.loads(r.read())
            except urllib.error.HTTPError:
                raise
            except OSError:
                time.sleep(0.1)
        raise AssertionError("no answer")

    assert post("claim") == {"write": {"item_id": 1, "low": 10, "high": 12.5}}
    assert post("claim") == {"write": None}
    assert post("done", item_id=1, status="ok", low="10", high="12.5", detail="")["status"] == "ok"
    with pytest.raises(urllib.error.HTTPError):
        post("done", item_id=1, status="ok", low="10", high="12.5")
