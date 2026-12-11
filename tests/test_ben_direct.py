"""Ben's direct asks (direct.py): flagged, dispatched first, owed at once,
follow-ups tasked, and handed back as a ready item when the chain is finished."""

from __future__ import annotations

import pytest

from coord_mcp import config, direct, queue, sessions, store
from coord_mcp.db import connect, now


@pytest.fixture()
def conn(tmp_path):
    c = connect(tmp_path / "t.db")
    config.FIXED["require_pipeline"] = False
    yield c
    c.close()


INV = {"done": True, "verdict": "The allocation is wrong for site 20", "confidence": "high",
       "evidence": ["so_mstr 1234 shows site 20"]}


def _task(conn, spec=None, parent=None, kind="investigation", client="Moog"):
    return store.create_task(conn, kind, "Check allocations", spec or {"q": "why"}, assigned_to=client,
                             parent_id=parent)["task_id"]


def test_flag_is_inherited_down_the_chain(conn):
    root = _task(conn, {"from": "ben-direct", "asked": "Why is SO 1234 short?"})
    child = _task(conn, parent=root)
    other = _task(conn, {"note": "Ben said ben-direct in passing"})
    assert direct.is_direct(conn, root) and direct.is_direct(conn, child)
    assert not direct.is_direct(conn, other)
    assert direct.direct_ids(conn) == {root, child}


def test_dispatch_sends_direct_first_with_no_wait(conn):
    sessions.set_session(conn, "Moog", "primary", "local_moog")
    t = now()
    old = _task(conn)
    conn.execute("UPDATE tasks SET created_at=? WHERE id=?", (t - 3600, old))
    new = _task(conn, {"from": "ben-direct"})  # created this second: no DISPATCH_AFTER wait
    d = sessions.next_dispatch(conn, t)
    assert d and d["task_id"] == new


def test_minder_lists_direct_work_at_once(conn):
    root = _task(conn, {"from": "ben-direct"})
    owed = store.minder_owed(conn, now())
    assert owed["ben_direct"] == [f"{root} undelivered"]
    assert root not in owed["undelivered"]


def test_follow_ups_become_tasks_and_ready_item_lands(conn):
    root = _task(conn, {"from": "ben-direct"})
    out = store.complete_task(conn, root, {**INV, "follow_ups": [
        {"who": "Moog", "what": "Check the site 30 orders the same way"}]})
    assert out["ben_direct"] and len(out["hand_back_tasks"]) == 1
    child = out["hand_back_tasks"][0]["task_id"]
    row = conn.execute("SELECT kind, parent_id, state FROM tasks WHERE id=?", (child,)).fetchone()
    assert (row["kind"], row["parent_id"], row["state"]) == ("investigation", root, "open")
    assert not direct.chain_state(conn, root)["ready"]
    assert direct.ready_items(conn) == []
    out2 = store.complete_task(conn, child, INV)
    assert out2["ready_for_ben"] == [root]
    items = direct.ready_items(conn)
    assert [i["root_id"] for i in items] == [root] and items[0]["task_id"] == child
    # toasted once, by the desk when it is live, else the worker
    first = direct.claim_announce(conn, "desk")
    assert first and first["root_id"] == root
    assert direct.claim_announce(conn, "desk") is None
    assert direct.mark_seen(conn, root) and direct.ready_items(conn) == []


def test_ordinary_tasks_are_untouched(conn):
    tid = _task(conn)
    out = store.complete_task(conn, tid, {**INV, "follow_ups": [{"who": "Moog", "what": "Check site 30"}]})
    assert "ben_direct" not in out and direct.ready_items(conn) == []


def test_deliverable_is_ready_only_once_promoted(conn, tmp_path):
    root = store.create_task(conn, "deliverable", "Status report", {
        "from": "ben-direct", "deliverable_type": "status-report", "dod_path": "dod/status-report.md",
        "format": "html"}, assigned_to="Moog")["task_id"]
    st = direct.chain_state(conn, root)
    assert not st["ready"]
    conn.execute("UPDATE tasks SET state='done', completed_at=?, result='{\"done\": true}' WHERE id=?",
                 (now(), root))
    st = direct.chain_state(conn, root)
    assert not st["ready"] and any("not promoted" in w for w in st["waits"])


def test_file_work_lands_flagged_and_done(conn):
    out = store.file_work(conn, "Moog", "investigation", INV, "Why is SO 1234 short", asked="Why short?")
    assert out["state"] == "done" and out["from"] == "ben-direct" and out["ben_direct"]
    assert out["ready_for_ben"] == [out["task_id"]]
    with pytest.raises(ValueError):
        store.file_work(conn, "Moog", "dod_review", INV, "x")
    with pytest.raises(ValueError):
        store.file_work(conn, "desk", "investigation", INV, "x")


def test_sweep_survives_a_commit_from_another_process_mid_scan(conn, tmp_path, monkeypatch):
    """Bug review 2026-11-27: the scan ran in a deferred transaction, so a
    commit from another process before the write made it fail at once with
    "database is locked" (SQLITE_BUSY_SNAPSHOT). The scan now holds no
    transaction, and the write re-checks under BEGIN IMMEDIATE."""
    root = _task(conn, {"from": "ben-direct"})
    store.complete_task(conn, root, INV)
    conn.execute("DELETE FROM ready_items")  # owed again
    other = connect(tmp_path / "t.db")
    real, hit = direct.chain_state, []

    def chain_state(c, r):
        if not hit:
            hit.append(1)
            assert not c.in_transaction  # the scan holds no snapshot
            other.execute("INSERT INTO meta(key, value) VALUES ('poke', '1')")
        return real(c, r)
    monkeypatch.setattr(direct, "chain_state", chain_state)
    out = direct.sweep(conn)
    assert [i["root_id"] for i in out] == [root] and not conn.in_transaction
    assert direct.sweep(conn) == []  # once
    other.close()


def test_seen_on_home_returns_home_and_clears_it(tmp_path, monkeypatch):
    """Seen on Home's Next for you goes back to Home (not /board), and the item is gone there."""
    import functools
    import socket
    import threading
    import time
    import urllib.parse
    import urllib.request

    from coord_mcp import report, usage

    monkeypatch.setattr(usage, "ingest", lambda conn: None)
    config.FIXED["require_pipeline"] = False
    make = functools.partial(connect, tmp_path / "srv.db")
    c = make()
    root = _task(c, {"from": "ben-direct"})
    store.complete_task(c, root, INV)
    assert [i["root_id"] for i in direct.ready_items(c)] == [root]
    c.close()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    threading.Thread(target=report.serve, args=(make, port), daemon=True).start()
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.05)
    base = f"http://127.0.0.1:{port}"
    home = urllib.request.urlopen(base + "/", timeout=10).read().decode()
    assert f'name="root" value="{root}"' in home and 'name="back" value="/"' in home
    body = urllib.parse.urlencode({"root": root, "back": "/"}).encode()
    with urllib.request.urlopen(urllib.request.Request(base + "/api/ready/seen", data=body), timeout=10) as r:
        assert r.url == base + "/"  # followed the 303 back to Home
        assert f'value="{root}"' not in r.read().decode()
    evil = urllib.parse.urlencode({"root": root, "back": "//evil.example"}).encode()
    with urllib.request.urlopen(urllib.request.Request(base + "/api/ready/seen", data=evil), timeout=10) as r:
        assert r.url == base + "/board"


def test_desk_ask_hands_back_to_the_desk_only(conn):
    """Ben, 2026-12-11: a direct ask the Desk created (spec.via desk) comes
    back to the Desk as a desk-only prompt, so it can tell him through Duet.
    The worker never takes it, and it does not go stale while the Desk is shut."""
    from coord_mcp import store_prompts as sp
    root = _task(conn, {"from": "ben-direct", "via": "desk"})
    plain = _task(conn, {"from": "ben-direct"})  # a client's own filed work: no hand-back prompt
    store.complete_task(conn, plain, INV)
    store.complete_task(conn, root, INV)
    rows = conn.execute("SELECT action, task_id, text, created_at FROM operator_prompts").fetchall()
    assert [(r["action"], r["task_id"]) for r in rows] == [("handback", root)]
    assert root in rows[0]["text"] and "Duet" in rows[0]["text"]
    conn.execute("UPDATE operator_prompts SET created_at = created_at - ?", (sp.PROMPT_TTL * 4,))
    assert sp.take_operator_prompt(conn, "master") is None  # desk closed: the worker still leaves it
    got = sp.take_operator_prompt(conn, "desk")
    assert got and got["action"] == "handback" and got["task_id"] == root
    with pytest.raises(ValueError):
        sp.queue_operator_prompt(conn, "handback", root)  # not a page button


def test_handback_covers_a_ready_item_recorded_by_old_code(conn):
    """A client session still on old code records the ready item with no
    hand-back prompt; the dashboard's sweep queues it, once."""
    root = _task(conn, {"from": "ben-direct", "via": "desk"})
    store.complete_task(conn, root, INV)
    conn.execute("DELETE FROM operator_prompts")  # as old code left it
    direct.sweep(conn)
    direct.sweep(conn)
    rows = conn.execute("SELECT action, task_id FROM operator_prompts").fetchall()
    assert [(r["action"], r["task_id"]) for r in rows] == [("handback", root)]
