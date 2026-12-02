"""Dispatch in code: the session registry, next_dispatch's choice, the claim
lease, the sent report, the health problem and minder's quiet window."""

from __future__ import annotations

import pytest

from coord_mcp import sessions, store
from coord_mcp.db import connect, now

INV = {"done": True, "verdict": "v", "confidence": "high", "evidence": ["e"]}
OLD = 10 * 60  # past DISPATCH_AFTER


@pytest.fixture()
def conn(tmp_path):
    c = connect(tmp_path / "t.db")
    sessions.set_session(c, "MAG", "primary", "local_mag")
    yield c
    c.close()


def _task(conn, kind="investigation", client="MAG", age=OLD, spec=None, parent=None):
    tid = store.create_task(conn, kind, "t", spec or {"q": "x"}, assigned_to=client, parent_id=parent)["task_id"]
    conn.execute("UPDATE tasks SET created_at=? WHERE id=?", (now() - age, tid))
    return tid


def test_seed_loads_the_thirteen_primaries(tmp_path):
    c = connect(tmp_path / "s.db")
    sessions.seed(c)
    rows = sessions.list_sessions(c)
    assert len(rows) == 13 and {r["role"] for r in rows} == {"primary"}
    pc = next(r for r in rows if r["client"] == "P&C")
    assert pc["session_id"] == "local_12ca855c-2ea1-4d76-93e9-9a3ce626255d" and pc["title"] == "P&C Local session"
    assert next(r for r in rows if r["client"] == "Moog")["title"] == "Moog - Local"
    sessions.seed(c)  # idempotent
    assert len(sessions.list_sessions(c)) == 13
    with pytest.raises(ValueError):
        sessions.set_session(c, "MAG", "tertiary", "x")
    c.close()


def test_cli_set_and_list(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("COORD_DB", str(tmp_path / "cli.db"))
    assert sessions.main(["set", "LNK", "side", "local_lnk2", "--title", "LNK - Local 2"]) == 0
    assert sessions.main(["list"]) == 0
    out = capsys.readouterr().out
    assert "local_lnk2" in out and "1 registered" in out


def test_oldest_undelivered_task_goes_to_the_primary(conn):
    a = _task(conn, age=OLD + 60)
    _task(conn)
    d = store.next_dispatch(conn)
    assert d == {"task_id": a, "client": "MAG", "role": "primary", "session_id": "local_mag",
                 "kind": "investigation", "message": f"Do task {a}. Start with coord_get_task."}


def test_a_new_task_waits_for_masters_own_send(conn):
    _task(conn, age=10)
    assert store.next_dispatch(conn) is None


def test_a_busy_session_gets_nothing(conn):
    running = _task(conn, age=OLD + 60)
    store.get_task(conn, running, reader="MAG")
    _task(conn)
    assert store.next_dispatch(conn) is None


def test_a_parked_task_holds_its_session_and_is_never_sent(conn):
    p = _task(conn, age=OLD + 60)
    store.get_task(conn, p, reader="MAG")
    store.park_task(conn, p, next_step="resume")
    _task(conn)
    assert store.next_dispatch(conn) is None  # the clear must not be cancelled
    conn.execute("UPDATE tasks SET state='done' WHERE id=?", (p,))
    assert store.next_dispatch(conn)["task_id"] != p


def test_an_old_park_no_longer_holds_its_session(conn):
    # MAG sat idle with 30 open: stale parks blocked every send (2026-12-01).
    p = _task(conn, age=OLD + 60)
    store.get_task(conn, p, reader="MAG")
    store.park_task(conn, p, next_step="resume")
    old = now() - sessions.PARK_BUSY - 1
    conn.execute("UPDATE tasks SET picked_up_at=? WHERE id=?", (old - 60, p))
    conn.execute("UPDATE task_parks SET created_at=? WHERE task_id=?", (old, p))
    n = _task(conn)
    assert store.next_dispatch(conn)["task_id"] == n


def test_side_kinds_go_to_the_side_session_when_one_exists(conn):
    running = _task(conn, kind="code_change", age=OLD + 60)
    store.get_task(conn, running, reader="MAG")
    draft = _task(conn, kind="draft_reply")
    assert store.next_dispatch(conn) is None  # no side session: the primary is busy
    sessions.set_session(conn, "MAG", "side", "local_mag2")
    d = store.next_dispatch(conn)
    assert (d["task_id"], d["role"], d["session_id"]) == (draft, "side", "local_mag2")


def test_a_review_with_no_side_session_is_left_for_master(conn):
    _task(conn, kind="dod_review")
    assert store.next_dispatch(conn) is None
    sessions.set_session(conn, "MAG", "side", "local_mag2")
    assert store.next_dispatch(conn)["session_id"] == "local_mag2"


def test_unregistered_held_and_waiting_tasks_are_skipped(conn):
    _task(conn, client="Royal")
    held = _task(conn)
    store.record_decision(conn, "hold until Monday", "waiting on access", task_id=held)
    assert store.next_dispatch(conn) is None
    blocker = _task(conn, client="Royal")
    waiter = _task(conn)
    store.add_dep(conn, waiter, blocker)
    assert store.next_dispatch(conn) is None


def _busy_on(conn, sid, kind="draft_reply"):
    t = _task(conn, kind=kind, age=OLD + 60)
    store.get_task(conn, t, reader="MAG")
    conn.execute("UPDATE tasks SET dispatch_session=? WHERE id=?", (sid, t))
    return t


def test_add_side_registers_local_3_after_the_main_side(conn):
    first = sessions.add_side(conn, "MAG", "local_mag2")  # no side yet: becomes the side row
    assert first["title"] == "MAG - Local 2"
    r = sessions.add_side(conn, "MAG", "local_mag3")
    assert r["title"] == "MAG - Local 3"
    reg = sessions.registry(conn)["mag"]
    assert reg["side"] == "local_mag2" and reg["sides"] == ["local_mag2", "local_mag3"]
    assert [x["session_id"] for x in sessions.list_sessions(conn)] == ["local_mag", "local_mag2", "local_mag3"]
    for dup in ("local_mag", "local_mag2", "local_mag3"):
        with pytest.raises(ValueError):
            sessions.add_side(conn, "MAG", dup)
    assert sessions.remove_side(conn, "local_mag3") and not sessions.remove_side(conn, "local_mag3")
    assert sessions.registry(conn)["mag"]["sides"] == ["local_mag2"]


def test_a_side_kind_goes_to_a_free_extra_side_session(conn):
    sessions.set_session(conn, "MAG", "side", "local_mag2")
    sessions.add_side(conn, "MAG", "local_mag3")
    _busy_on(conn, "local_mag2")
    draft = _task(conn, kind="draft_reply")
    d = store.next_dispatch(conn)
    assert (d["task_id"], d["role"], d["session_id"]) == (draft, "side", "local_mag3")
    _busy_on(conn, "local_mag3")
    assert store.next_dispatch(conn) is None  # every side busy; primary-only kinds are not side work


def test_dry_run_fills_every_side_session(conn):
    sessions.set_session(conn, "MAG", "side", "local_mag2")
    sessions.add_side(conn, "MAG", "local_mag3")
    a, b = _task(conn, kind="draft_reply"), _task(conn, kind="investigation")
    sends = sessions.dry_run(conn)["sends"]
    assert {(d["task_id"], d["session_id"]) for d in sends} == {(a, "local_mag2"), (b, "local_mag3")}


def test_a_review_skips_the_side_session_that_produced_the_work(conn):
    sessions.set_session(conn, "MAG", "side", "local_mag2")
    work = store.create_task(conn, "deliverable", "d", {"q": "x"}, assigned_to="MAG")["task_id"]
    conn.execute("UPDATE tasks SET dispatch_session='local_mag2' WHERE id=?", (work,))
    review = _task(conn, kind="dod_review", parent=work)
    assert store.next_dispatch(conn) is None  # only side wrote it: the primary clears first
    sessions.add_side(conn, "MAG", "local_mag3")
    d = store.next_dispatch(conn)
    assert (d["task_id"], d["session_id"]) == (review, "local_mag3")


def test_an_older_board_gains_the_extra_side_table(conn):
    conn.execute("DROP TABLE extra_side_sessions")
    assert sessions.list_sessions(conn)[0]["session_id"] == "local_mag"
    sessions.add_side(conn, "MAG", "local_mag2")
    sessions.add_side(conn, "MAG", "local_mag3")
    assert sessions.registry(conn)["mag"]["sides"] == ["local_mag2", "local_mag3"]


def test_cli_add_side(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("COORD_DB", str(tmp_path / "c.db"))
    assert sessions.main(["set", "MAG", "side", "local_mag2"]) == 0
    assert sessions.main(["add-side", "MAG", "local_mag3"]) == 0
    assert "MAG - Local 3" in capsys.readouterr().out
    assert sessions.main(["remove-side", "local_mag3"]) == 0
    assert sessions.main(["remove-side", "local_mag3"]) == 1


def test_a_checkin_is_dispatched_like_any_code_change(conn):
    code = store.create_task(conn, "code_change", "c", {"q": "x"}, assigned_to="MAG")["task_id"]
    store.complete_task(conn, code, {"done": True, "summary": "s", "files_changed": [{"path": "a.p"}]})
    ci = _task(conn, kind="code_change", spec={"checkin_of": code})
    assert store.next_dispatch(conn)["task_id"] == ci


def test_claim_leases_and_sent_stamps_the_task(conn):
    a = _task(conn)
    sessions.set_session(conn, "LNK", "primary", "local_lnk")
    b = _task(conn, client="LNK")
    first = sessions.claim(conn, "master")
    assert first["task_id"] == a and first["attempt_id"]
    second = sessions.claim(conn, "desk")  # the other process: the next session's task, never the same
    assert second["task_id"] == b
    assert sessions.claim(conn, "desk") is None
    sessions.dispatch_sent(conn, a, "delivered", "delivered")
    r = conn.execute("SELECT dispatched_at, dispatch_status, dispatch_session FROM tasks WHERE id=?", (a,)).fetchone()
    assert r["dispatched_at"] and r["dispatch_status"] == "delivered" and r["dispatch_session"] == "local_mag"
    with pytest.raises(ValueError):
        sessions.dispatch_sent(conn, a, "delivered")  # no open claim left
    with pytest.raises(ValueError):
        sessions.dispatch_sent(conn, b, "sent")


def test_a_dispatched_task_occupies_its_session_and_is_resent_late(conn):
    a = _task(conn, age=OLD + 60)
    b = _task(conn)
    t = now()
    sessions.claim(conn, now_ts=t)
    sessions.dispatch_sent(conn, a, "queued", now_ts=t)
    assert sessions.next_dispatch(conn, t + 60) is None  # b waits: a is in flight
    later = t + sessions.RESEND_AFTER + 1
    d = sessions.next_dispatch(conn, later)
    assert d["task_id"] == a  # never picked up: sent again, b still behind it
    store.get_task(conn, a, reader="MAG")
    assert sessions.next_dispatch(conn, later) is None
    store.complete_task(conn, a, INV)
    assert sessions.next_dispatch(conn, later)["task_id"] == b


def test_an_expired_lease_frees_the_task_after_the_retry_wait(conn):
    a = _task(conn)
    t = now()
    sessions.claim(conn, now_ts=t)
    assert sessions.next_dispatch(conn, t + sessions.LEASE + 1) is None
    assert sessions.next_dispatch(conn, t + sessions.RETRY_AFTER + 1)["task_id"] == a


def test_two_errors_in_a_row_are_a_health_problem(conn):
    a = _task(conn)
    t = now()
    sessions.claim(conn, now_ts=t)
    sessions.dispatch_sent(conn, a, "error", "session not found", now_ts=t)
    assert sessions.trouble(conn) == []
    assert conn.execute("SELECT dispatch_status FROM tasks WHERE id=?", (a,)).fetchone()[0] == "error"
    assert sessions.next_dispatch(conn, t + 10) is None  # retry waits
    t2 = t + sessions.RETRY_AFTER + 1
    assert sessions.claim(conn, now_ts=t2)["task_id"] == a
    sessions.dispatch_sent(conn, a, "error", "session not found", now_ts=t2)
    [p] = [h for h in store.health(conn) if h["key"] == "dispatch"]
    assert "local_mag" in p["text"] and p["detail"] == "session not found"
    t3 = t2 + sessions.RETRY_AFTER + 1
    sessions.claim(conn, now_ts=t3)
    sessions.dispatch_sent(conn, a, "delivered", now_ts=t3)
    assert sessions.trouble(conn) == []


def test_minder_is_quiet_for_what_code_sent(conn):
    a = _task(conn, age=store.MINDER_UNDELIVERED * 60 + 120)
    t = now()
    assert a in store.minder_owed(conn, t)["undelivered"]
    sessions.claim(conn, now_ts=t)
    sessions.dispatch_sent(conn, a, "delivered", now_ts=t)
    assert a not in store.minder_owed(conn, t)["undelivered"]
    assert a in store.minder_owed(conn, t + sessions.MINDER_QUIET + 1)["undelivered"]


def test_dispatch_endpoints(tmp_path, monkeypatch):
    import functools
    import json
    import socket
    import threading
    import time
    import urllib.request

    from coord_mcp import report, usage

    monkeypatch.setattr(usage, "ingest", lambda conn: None)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    make = functools.partial(connect, tmp_path / "srv.db")
    c = make()
    sessions.set_session(c, "MAG", "primary", "local_mag")
    tid = _task(c)
    threading.Thread(target=report.serve, args=(make, port), daemon=True).start()
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.05)

    def post(path, body=b""):
        try:
            with urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=body),
                                        timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    code, body = post("/api/dispatch/claim", b"claimer=desk")
    assert code == 200 and body["dispatch"]["task_id"] == tid
    assert body["dispatch"]["message"] == f"Do task {tid}. Start with coord_get_task."
    assert post("/api/dispatch/claim", b"claimer=master")[1] == {"dispatch": None}
    assert post("/api/dispatch/sent", f"task_id={tid}&status=bogus".encode())[0] == 400
    code, body = post("/api/dispatch/sent", f"task_id={tid}&status=delivered&detail=ok".encode())
    assert code == 200 and body["status"] == "delivered"
    hand = _task(c)
    assert post("/api/dispatch/manual", b"task_id=nosuchtask00")[0] == 400
    code, body = post("/api/dispatch/manual", f"task_id={hand}&session_id=local_mag".encode())
    assert code == 200 and body == {"ok": True, "task_id": hand, "stamped": True, "session_id": "local_mag"}
    row = c.execute("SELECT dispatch_status, dispatch_session FROM tasks WHERE id=?", (hand,)).fetchone()
    assert (row["dispatch_status"], row["dispatch_session"]) == ("manual", "local_mag")
    assert post("/api/dispatch/manual", f"task_id={hand}&phase=bogus".encode())[0] == 400
    sessions.set_session(c, "LNK", "primary", "local_lnk")
    c.execute("UPDATE tasks SET created_at=? WHERE id=?", (now() - OLD, _task(c, client="LNK")))
    lnk = post("/api/dispatch/claim", b"claimer=desk")[1]["dispatch"]
    assert lnk["session_id"] == "local_lnk"
    other = _task(c, client="LNK")
    code, body = post("/api/dispatch/manual", f"task_id={other}&session_id=local_lnk&phase=pending".encode())
    assert code == 409 and body["claimed_task"] == lnk["task_id"]  # auto is sending to that session now
    assert post("/api/session/seen", b"taker=master") == (200, {"ok": True})
    assert store.worker_live(c)
    c.close()


# ------------------------------------------------------------ 2026-11-14: keep agents working

def test_earliest_due_commitment_goes_first(conn):
    from coord_mcp import commitments
    sessions.set_session(conn, "LNK", "primary", "local_lnk")
    older = _task(conn, age=OLD + 600)
    later = _task(conn, client="LNK", age=OLD + 300)
    urgent = _task(conn, age=OLD)
    commitments.add(conn, "MAG", "Pat", "send the fix", due="2026-11-16", task_id=urgent)
    commitments.add(conn, "LNK", "Lee", "send the plan", due="2026-11-20", task_id=later)
    assert store.next_dispatch(conn)["task_id"] == urgent  # before the older MAG task
    r = sessions.dry_run(conn)
    assert [d["task_id"] for d in r["sends"]] == [urgent, later]
    assert {x["task_id"]: x["why"] for x in r["left"]} == {older: "session gets an earlier task first"}


def test_dry_run_sends_one_per_session_and_says_why_the_rest_wait(conn):
    sessions.set_session(conn, "LNK", "primary", "local_lnk")
    sessions.set_session(conn, "MAG", "side", "local_mag2")
    code = _task(conn, kind="code_change", age=OLD + 300)
    code2 = _task(conn, kind="deliverable", age=OLD + 200)
    draft = _task(conn, kind="draft_reply", age=OLD + 100)
    held = _task(conn, client="LNK")
    store.record_decision(conn, "hold", "waiting on access", task_id=held)
    royal = _task(conn, client="Royal")
    new = _task(conn, client="LNK", age=10)
    r = sessions.dry_run(conn)
    assert [(d["task_id"], d["session_id"]) for d in r["sends"]] == [(code, "local_mag"), (draft, "local_mag2")]
    why = {x["task_id"]: x["why"] for x in r["left"]}
    assert why[code2] == "session gets an earlier task first"  # never a second code task to the primary
    assert why[held].startswith("held by decision")
    assert why[royal].startswith("no session registered")
    assert why[new].startswith("pacing")
    assert store.next_dispatch(conn)["task_id"] == code  # the dry run claimed nothing


def test_a_hand_sent_task_occupies_its_session(conn):
    a = _task(conn, age=OLD + 60)
    b = _task(conn)
    assert sessions.mark_manual(conn, a)["session_id"] == "local_mag"
    assert store.next_dispatch(conn) is None  # a is in flight though not yet picked up
    assert sessions.mark_manual(conn, b, "local_x")["stamped"]
    store.get_task(conn, a, reader="MAG")
    assert sessions.mark_manual(conn, a)["stamped"] is False
    with pytest.raises(ValueError):
        sessions.mark_manual(conn, "nope")


def test_idle_session_beside_owed_work(conn):
    t = now()
    a = _task(conn, age=20 * 60)
    assert [(o["session_id"], o["task_ids"]) for o in sessions.idle_sessions(conn, t)] == [("local_mag", [a])]
    assert sessions.idle_sessions(conn, t, after=30 * 60) == []
    # a task finished on that session ten minutes ago restarts the clock
    done = _task(conn, age=60 * 60)
    store.get_task(conn, done, reader="MAG")
    store.complete_task(conn, done, INV)
    conn.execute("UPDATE tasks SET completed_at=? WHERE id=?", (t - 600, done))
    assert sessions.idle_sessions(conn, t) == []
    conn.execute("UPDATE tasks SET completed_at=? WHERE id=?", (t - 1800, done))
    assert len(sessions.idle_sessions(conn, t)) == 1
    # busy is not idle; held work is not owed
    running = _task(conn, age=OLD)
    store.get_task(conn, running, reader="MAG")
    assert sessions.idle_sessions(conn, t) == []
    store.complete_task(conn, running, INV)
    conn.execute("UPDATE tasks SET completed_at=? WHERE id=?", (t - 1800, running))
    store.record_decision(conn, "hold", "access", task_id=a)
    assert sessions.idle_sessions(conn, t) == []


def test_idle_counts_a_review_with_no_side_session_against_the_primary(conn):
    r = _task(conn, kind="dod_review", age=20 * 60)
    assert sessions.idle_sessions(conn)[0]["task_ids"] == [r]


def test_cli_dry_run_and_idle(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("COORD_DB", str(tmp_path / "cli2.db"))
    assert sessions.main(["dry-run"]) == 0
    assert sessions.main(["idle"]) == 0
    out = capsys.readouterr().out
    assert "would send (0" in out and "0 idle" in out


def test_a_pending_hand_send_holds_its_session_against_auto_dispatch(conn):
    # coord-rules claims before send_message runs, so an auto tick during the
    # send cannot give the session a second task.
    a = _task(conn, age=OLD + 60)
    b = _task(conn)
    r = sessions.mark_manual(conn, b, "local_mag", phase="pending")
    assert r["ok"] and r["pending"]
    assert sessions.claim(conn, "desk") is None  # local_mag is under the hand-send's claim
    assert sessions.mark_manual(conn, b, "local_mag", phase="sent")["stamped"]
    assert sessions.claim(conn, "desk") is None  # b now in flight there
    assert conn.execute("SELECT COUNT(*) FROM dispatch_attempts WHERE status='claimed'").fetchone()[0] == 0
    assert a  # still owed, for when b is picked up and done


def test_a_hand_send_during_an_auto_claim_is_refused(conn):
    a = _task(conn, age=OLD + 60)
    b = _task(conn)
    d = sessions.claim(conn, "desk")
    assert d["task_id"] == a
    r = sessions.mark_manual(conn, b, "local_mag", phase="pending")  # another task, same session
    assert r["ok"] is False and r["conflict"] and r["claimed_task"] == a
    r = sessions.mark_manual(conn, a, "local_mag", phase="pending")  # the same task
    assert r["ok"] is False and r["claimed_task"] == a
    sessions.dispatch_sent(conn, a, "delivered")
    # mark_manual on a task code already sent keeps code's stamp: no second in-flight
    r = sessions.mark_manual(conn, a, "local_mag", phase="sent")
    assert r["stamped"] is False and r["auto"]
    row = conn.execute("SELECT dispatch_status FROM tasks WHERE id=?", (a,)).fetchone()
    assert row["dispatch_status"] == "delivered"


def test_a_failed_hand_send_frees_the_session(conn):
    b = _task(conn)
    sessions.mark_manual(conn, b, "local_mag", phase="pending")
    assert sessions.mark_manual(conn, b, "local_mag", phase="failed", detail="session not found")["stamped"] is False
    row = conn.execute("SELECT status, detail FROM dispatch_attempts WHERE task_id=?", (b,)).fetchone()
    assert (row["status"], row["detail"]) == ("error", "session not found")
    assert conn.execute("SELECT dispatched_at FROM tasks WHERE id=?", (b,)).fetchone()[0] is None
    with pytest.raises(ValueError):
        sessions.mark_manual(conn, b, phase="bogus")


def test_coord_rules_do_task_pattern_matches_a_dispatch_line():
    """The hand-send stamp keyed off /bDo task ...b/ (literal b's) and never
    fired. Pin the pattern: it must match the dispatch line CLAUDE.md gives."""
    import re
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "mods/coord-rules/hooks/register.ts").read_text(encoding="utf-8")
    m = re.search(r"const DO_TASK = /(.+)/\s*$", src, re.M)
    assert m, "DO_TASK not found"
    pat = re.compile(m.group(1))
    assert pat.search("Do task 4b20aa71c0de. Start with coord_get_task.").group(1) == "4b20aa71c0de"
    assert not pat.search("Do task 4b20aa71c0de0")       # longer id: no partial stamp
    assert not pat.search("Redo task 4b20aa71c0de.")      # mid-word: no stamp
