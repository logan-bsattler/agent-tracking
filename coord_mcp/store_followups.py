"""Task order (dependencies) and resolving follow-ups. Re-exported by store."""

from __future__ import annotations

import sqlite3
from typing import Any
from .db import ensure_deps
from . import store as _store


# ------------------------------------------------------------ task order
#
# "Do B before A", so Ben can see which to execute first. The board cannot see
# a task's real-world effect: a draft_reply is done when the agent wrote it,
# not when Ben sent it. So a wait clears by itself only when its blocker is
# done and is not a draft; a draft blocker clears when Ben marks it sent.
# Dashboard and CLI only for now: no MCP tool reads or writes these yet.


def _task_row(conn: sqlite3.Connection, task_id: str) -> sqlite3.Row:
    r = conn.execute("SELECT id, kind, title, state, assigned_to FROM tasks WHERE id=?", (task_id,)).fetchone()
    if r is None:
        raise ValueError(f"no task {task_id!r}")
    return r


def _met(kind: str, state: str, cleared_at: int | None) -> bool:
    """Whether a blocker of this kind and state no longer holds anything up."""
    return bool(cleared_at) or (state == "done" and kind != "draft_reply")


def _dep(r: sqlite3.Row) -> dict[str, Any]:
    """The other end of a wait, with whether it still holds."""
    return {"id": r["id"], "title": r["title"], "state": r["state"], "kind": r["kind"],
            "client": r["assigned_to"] or "—", "note": r["note"], "cleared_at": r["cleared_at"]}


def add_dep(conn: sqlite3.Connection, task_id: str, blocked_by: str, note: str = "") -> dict[str, Any]:
    """Record that task_id waits on blocked_by. Refuses an unknown task, a
    task waiting on itself, and a wait that would close a loop. Re-adding a
    wait that was cleared sets it again."""
    ensure_deps(conn)
    a, b = _task_row(conn, task_id)["id"], _task_row(conn, blocked_by)["id"]
    if a == b:
        raise ValueError("a task cannot wait on itself")
    seen, todo = set(), [b]
    while todo:  # does the blocker already wait, at any depth, on task_id?
        x = todo.pop()
        if x == a:
            raise ValueError(f"{b} already waits on {a}; that would be a loop")
        if x not in seen:
            seen.add(x)
            todo += [r[0] for r in conn.execute("SELECT blocked_by FROM task_deps WHERE task_id=?", (x,))]
    conn.execute("INSERT INTO task_deps(task_id, blocked_by, note, created_at) VALUES (?,?,?,?) "
                 "ON CONFLICT(task_id, blocked_by) DO UPDATE SET note=excluded.note, cleared_at=NULL",
                 (a, b, (note or "").strip()[:200] or None, _store.now()))
    return {"ok": True, "task_id": a, "blocked_by": b}


def remove_dep(conn: sqlite3.Connection, task_id: str, blocked_by: str) -> dict[str, Any]:
    ensure_deps(conn)
    n = conn.execute("DELETE FROM task_deps WHERE task_id=? AND blocked_by=?", (task_id, blocked_by)).rowcount
    return {"ok": bool(n), "removed": n}


def clear_blocker(conn: sqlite3.Connection, blocked_by: str) -> dict[str, Any]:
    """Ben says the blocker is done in the world (a draft sent): every task
    waiting on it may go."""
    ensure_deps(conn)
    _task_row(conn, blocked_by)
    n = conn.execute("UPDATE task_deps SET cleared_at=? WHERE blocked_by=? AND cleared_at IS NULL",
                     (_store.now(), blocked_by)).rowcount
    return {"ok": True, "cleared": n}


def task_deps(conn: sqlite3.Connection, task_id: str) -> dict[str, Any]:
    """Both directions for one task: what it waits on, and what waits on it.
    `clear_as` is set when this task holds others up and only Ben can say it
    is done (a draft: "sent")."""
    ensure_deps(conn)
    cols = "t.id, t.kind, t.title, t.state, t.assigned_to, d.note, d.cleared_at"
    waits = []
    for r in conn.execute(f"SELECT {cols} FROM task_deps d JOIN tasks t ON t.id = d.blocked_by "
                          "WHERE d.task_id=? ORDER BY d.created_at", (task_id,)):
        waits.append({**_dep(r), "met": _met(r["kind"], r["state"], r["cleared_at"])})
    me = conn.execute("SELECT kind, state FROM tasks WHERE id=?", (task_id,)).fetchone()
    blocks = []
    for r in conn.execute(f"SELECT {cols} FROM task_deps d JOIN tasks t ON t.id = d.task_id "
                          "WHERE d.blocked_by=? ORDER BY d.created_at", (task_id,)):
        blocks.append({**_dep(r), "met": bool(me) and _met(me["kind"], me["state"], r["cleared_at"])})
    from . import waits as waits_mod  # an email wait (docs/email-waits.md)
    e = waits_mod.email_blocker(conn, task_id)
    if e is not None:
        waits.append(e)
    held = any(not b["met"] for b in blocks)
    return {"waits_on": waits, "blocks": blocks,
            "clear_as": "sent" if held and me and me["kind"] == "draft_reply" else None}


def waiting_on(conn: sqlite3.Connection) -> dict[str, list[dict[str, Any]]]:
    """Every task with a wait that still holds, to its unmet blockers. What
    the board and drafts pages mark rows with."""
    ensure_deps(conn)
    out: dict[str, list[dict[str, Any]]] = {}
    for r in conn.execute("SELECT d.task_id waiter, t.id, t.kind, t.title, t.state, t.assigned_to, d.note, "
                          "d.cleared_at FROM task_deps d JOIN tasks t ON t.id = d.blocked_by ORDER BY d.created_at"):
        if not _met(r["kind"], r["state"], r["cleared_at"]):
            out.setdefault(r["waiter"], []).append(_dep(r))
    from . import waits  # an open task held by an email not yet landed (docs/email-waits.md)
    for tid, b in waits.email_holds(conn).items():
        out.setdefault(tid, []).append(b)
    return out


def blocking(held_by: dict[str, list[dict[str, Any]]]) -> dict[str, list[str]]:
    """waiting_on turned round: each blocker to the tasks it holds up."""
    out: dict[str, list[str]] = {}
    for tid, bs in held_by.items():
        for b in bs:
            out.setdefault(b["id"], []).append(tid)
    return out


def client_walk(conn: sqlite3.Connection, client: str | None, done: bool) -> list[dict[str, Any]]:
    """The client's tasks that still want a Go, oldest first, in one of two
    walks that never mix: done ones with a loose end still open, or every
    task not done."""
    if not client:
        return []
    where = ("t.state = 'done' AND EXISTS (SELECT 1 FROM follow_ups f WHERE f.task_id = t.id AND f.state = 'open')"
             if done else "t.state != 'done'")
    return [dict(r) for r in conn.execute(
        f"""SELECT t.id, t.title, t.state, t.created_at, t.rowid seq FROM tasks t
            WHERE t.assigned_to = ? AND {where} ORDER BY t.rowid""", (client,))]


def next_for_client(conn: sqlite3.Connection, d: dict[str, Any]) -> dict[str, Any] | None:
    """The task Ben moves to after this one: the next in the client's walk of
    the same side (done stays with done, not done with not done), wrapping to
    its start, with his place in it. None when nothing else waits."""
    walk = client_walk(conn, d.get("assigned_to"), d.get("state") == "done")
    others = [t for t in walk if t["id"] != d["id"]]
    if not others:
        return None
    here = conn.execute("SELECT rowid FROM tasks WHERE id=?", (d["id"],)).fetchone()[0]
    after = [t for t in others if t["seq"] > here]
    nxt = dict((after or others)[0])
    nxt["pos"], nxt["of"] = [t["id"] for t in walk].index(nxt["id"]) + 1, len(walk)
    return nxt


def resolve_follow_up(
    conn: sqlite3.Connection,
    follow_up_id: str,
    task_id: str | None = None,
    decision_id: str | None = None,
    defer: bool = False,
    reopen: bool = False,
    return_on: Any = None,
) -> dict[str, Any]:
    """Close a loose end: 'tasked' by a child task, or 'dropped' by a decision.

    defer parks it as 'deferred' behind a decision naming its trigger: still
    owed, but off the board's loose ends, until its return date (return_on:
    a date, a preset or a count of business days; default
    defer.DEFAULT_DAYS business days), when the dashboard reopens it.
    reopen puts a deferred one back now.
    """
    row = conn.execute("SELECT state FROM follow_ups WHERE id=?", (follow_up_id,)).fetchone()
    if row is None:
        raise KeyError(f"unknown follow-up '{follow_up_id}'")
    if reopen:
        if task_id or decision_id or defer:
            raise ValueError("reopen takes no task_id, decision_id or defer")
        if return_on not in (None, ""):
            raise ValueError("reopen takes no return_on")
        if row["state"] != "deferred":
            raise ValueError(f"follow-up '{follow_up_id}' is {row['state']}; only a deferred one reopens")
        conn.execute("UPDATE follow_ups SET state='open', resolved_by=NULL, resolved_at=NULL WHERE id=?",
                     (follow_up_id,))
        left = conn.execute("SELECT COUNT(*) n FROM follow_ups WHERE state='open'").fetchone()["n"]
        return {"ok": True, "follow_up_id": follow_up_id, "state": "open", "resolved_by": None,
                "loose_ends_left": left}
    from . import commitments
    commitments.check_resolve(conn, follow_up_id)  # rule C2: only the commitment closes Ben's item
    if defer and (task_id or not decision_id):
        raise ValueError("defer needs decision_id (the decision naming what it waits on) and no task_id")
    if return_on not in (None, "") and not defer:
        raise ValueError("return_on goes with defer=true")
    from . import defer as defer_mod
    ret = defer_mod.parse(return_on, conn=conn) if defer else None
    if bool(task_id) == bool(decision_id):
        raise ValueError("give exactly one of task_id (it became a task) or decision_id (recorded why not)")
    if row["state"] not in ("open", "deferred") or (defer and row["state"] == "deferred"):
        raise ValueError(f"follow-up '{follow_up_id}' is already {row['state']}")
    if task_id and not conn.execute("SELECT 1 FROM tasks WHERE id=?", (task_id,)).fetchone():
        raise KeyError(f"unknown task '{task_id}'. Create the child task first.")
    if decision_id and not conn.execute("SELECT 1 FROM decisions WHERE id=?", (decision_id,)).fetchone():
        raise KeyError(f"unknown decision '{decision_id}'. Record the decision first.")
    state = "tasked" if task_id else "deferred" if defer else "dropped"
    conn.execute("UPDATE follow_ups SET state=?, resolved_by=?, resolved_at=? WHERE id=?",
                 (state, task_id or decision_id, _store.now(), follow_up_id))
    if task_id:  # record-only: does the creator own this loose end? (workflows/creators.py, Stage 3)
        from .workflows import creators
        creators.observe(conn, follow_up_id, task_id)
    if ret is not None:
        defer_mod.set_return(conn, follow_up_id, ret, decision_id)
    left = conn.execute("SELECT COUNT(*) n FROM follow_ups WHERE state='open'").fetchone()["n"]
    out = {"ok": True, "follow_up_id": follow_up_id, "state": state, "resolved_by": task_id or decision_id,
           "loose_ends_left": left}
    if ret is not None:
        out["return_on"] = defer_mod.day(ret)
    return out
