"""Operator view, activity and fleet strip: read-only views for the dashboard. Re-exported by store."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from typing import Any
from . import store as _store
from .store import (  # noqa: F401  (defined before store imports this module)
    _open_status,
    stalled_tasks,
)


# ------------------------------------------------------------ operator view

# Clients whose `done` is a built artifact, not a delivered change: a human
# carries it the rest of the way, so a fresh done is the operator's to act on.
MANUAL_DELIVERY = {"PBE": "built zip: OneDrive → VM → WinSCP is yours"}


def _gist(result: str | None) -> str:
    """One line from a result, for a human skimming. Never the whole result."""
    try:
        r = json.loads(result or "{}")
    except ValueError:
        return ""
    return str(r.get("reason") or r.get("verdict") or r.get("summary") or r.get("output_path") or "")


def operator_view(conn: sqlite3.Connection, recent_h: int = 48) -> dict[str, Any]:
    """The board grouped for the operator, not the master.

    The operator cannot follow the master's stream with several clients
    running, so this answers one question first: is anything waiting on me?
    Everything the master can do itself goes below that line.
    """
    t = _store.now()
    needs_you: list[dict[str, Any]] = []
    master_owes: list[dict[str, Any]] = []
    running: list[dict[str, Any]] = []
    waiting: list[dict[str, Any]] = []
    recent: list[dict[str, Any]] = []
    acknowledged: list[dict[str, Any]] = []
    stalled = stalled_tasks(conn, t)
    # A failure the master has recorded a decision on since it failed has been
    # dealt with: retried, superseded or dropped. Without this every failure
    # sat in Needs you forever, since a failed task never changes state again.
    acked = {r["task_id"] for r in conn.execute(
        """SELECT d.task_id FROM decisions d JOIN tasks t ON t.id = d.task_id
           WHERE t.state='failed' AND d.created_at >= t.completed_at""")}
    rows = conn.execute(
        """SELECT t.id, t.kind, t.title, t.state, t.assigned_to, t.result,
                  t.created_at, t.completed_at, t.picked_up_at,
                  COUNT(p.id) parks, MAX(p.created_at) last_park
           FROM tasks t LEFT JOIN task_parks p ON p.task_id = t.id
           WHERE t.state IN ('open','failed') OR t.completed_at >= ?
           GROUP BY t.id ORDER BY COALESCE(t.completed_at, t.created_at) DESC""",
        (t - recent_h * 3600,),
    )
    held = _store.held_tasks(conn, t)
    for r in rows:
        d = {"id": r["id"], "kind": r["kind"], "title": r["title"], "client": r["assigned_to"] or "—",
             "since": r["completed_at"] or r["created_at"]}
        if r["state"] == "failed":
            res = json.loads(r["result"] or "{}")
            d["note"] = _gist(r["result"]) + ("" if res.get("retryable") else " (not retryable)")
            d["failed"] = True
            (acknowledged if r["id"] in acked else needs_you).append(d)
        elif r["state"] == "open":
            status = _open_status(r["last_park"], r["picked_up_at"])
            if status == "parked":
                d["note"] = f"parked {r['parks']}x, awaiting re-dispatch"
                d["parked"] = True
                master_owes.append(d)
            elif r["id"] in stalled:
                # Picked up, then the client went quiet: not running, and
                # nobody is going to finish it unless the master looks.
                d["note"] = (f"stalled · {d['client']} silent {(t - stalled[r['id']]) // 60} min; "
                             "check get_session, then re-dispatch")
                d["stalled"] = True
                master_owes.append(d)
            elif status == "running":
                d["since"] = r["picked_up_at"]
                running.append(d)
            else:
                # Held the way the minder reads it (held_tasks()).
                if (hold := held.get(r["id"])):
                    d["held"] = True
                    d["note"] = f"held · {hold['statement']} ({hold['id']})"
                else:
                    d["note"] = "not picked up"
                waiting.append(d)
        else:
            d["note"] = _gist(r["result"])
            if d["client"] in MANUAL_DELIVERY:
                needs_you.append({**d, "note": f"{MANUAL_DELIVERY[d['client']]} · {d['note']}"})
            recent.append(d)
    running.sort(key=lambda d: d["since"])
    waiting.sort(key=lambda d: d["since"])
    loose_ends: list[dict[str, Any]] = []
    deferred: list[dict[str, Any]] = []
    from . import defer as defer_mod
    returns = defer_mod.returns_for(conn)
    for r in conn.execute(
        """SELECT f.id fid, f.task_id, f.who, f.what, f.state, f.created_at, f.intent_id, f.due_at,
                  COALESCE(t.assigned_to, f.client) assigned_to, t.title
           FROM follow_ups f LEFT JOIN tasks t ON t.id = f.task_id
           WHERE f.state IN ('open','deferred') ORDER BY f.created_at, f.idx"""
    ):
        # A Ben item has no task page: id "" renders it without a link.
        src = f"from: {r['title']}" if r["task_id"] else f"Ben item from intent {r['intent_id']}"
        d = {"id": r["task_id"] or "", "fid": r["fid"], "kind": "follow_up", "title": r["what"],
             "client": r["assigned_to"] or "—",
             "since": r["created_at"], "who": r["who"], "note": f"{r['who']} · {src}"}
        if r["due_at"] is not None:
            d["due"], d["due_basis"] = r["due_at"], "stated"
        if r["state"] == "deferred":
            d["return_on"] = returns.get(r["fid"])
            d["note"] += f" · returns {defer_mod.day(d['return_on'])}" if d["return_on"] else " · no return date"
            deferred.append(d)
        elif r["who"].strip().lower() == "ben":
            needs_you.append(d)
        elif r["who"].strip().lower() == "master":
            master_owes.append(d)
        else:
            loose_ends.append(d)  # owed by someone else: a client, a colleague
    held_by = _store.waiting_on(conn)
    holds = _store.blocking(held_by)
    for lane in (needs_you, master_owes, loose_ends, deferred, running, waiting, recent, acknowledged):
        for d in lane:
            if d["id"] in held_by:
                d["waits_on"] = held_by[d["id"]]
            if d["id"] in holds:
                d["blocks"] = holds[d["id"]]
    intents = conn.execute("SELECT COUNT(*) n FROM intents WHERE state='open'").fetchone()["n"]
    if intents:
        master_owes.append({"id": "", "kind": "intent", "title": f"{intents} open intent(s) to triage",
                            "client": "—", "since": t, "note": ""})
    return {"needs_you": needs_you, "master_owes": master_owes, "loose_ends": loose_ends,
            "deferred": deferred, "acknowledged": acknowledged,
            "running": running, "waiting": waiting, "recent": recent, "recent_h": recent_h, "as_of": t}


# A client's standing on the fleet strip, worst first. Running beats parked:
# a client with one task going and one parked shows as working.
FLEET_STATES = ("running", "stalled", "parked", "failed", "waiting", "idle")


def activity(conn: sqlite3.Connection, hours: int = 24, limit: int = 200) -> list[dict[str, Any]]:
    """Task events of the last `hours`, newest first: picked up, parked,
    completed, failed. The operator's timeline of what happened while they
    were not watching the master's stream."""
    out = []
    for r in conn.execute(
        """SELECT e.event, e.ts, e.client, e.task_id, t.title, t.kind, t.result
           FROM task_events e JOIN tasks t ON t.id = e.task_id
           WHERE e.ts >= ? ORDER BY e.ts DESC LIMIT ?""",
        (_store.now() - hours * 3600, limit),
    ):
        d = {"event": r["event"], "ts": r["ts"], "client": r["client"] or "—", "id": r["task_id"],
             "title": r["title"], "kind": r["kind"], "note": ""}
        if r["event"] in ("completed", "failed"):
            d["note"] = _gist(r["result"])
        out.append(d)
    return out


def done_vs_created(conn: sqlite3.Connection, days: int = 14, now_ts: int | None = None) -> dict[str, list[int]]:
    """Tasks finished and created per local day over the last `days` days,
    oldest first: the home page's "Is work moving?" sparkline. One query."""
    t = _store.now() if now_ts is None else now_ts
    first = datetime.fromtimestamp(t).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days - 1)
    start = int(first.timestamp())
    done, made = [0] * days, [0] * days
    for which, ts in conn.execute(
            "SELECT 'd', completed_at FROM tasks WHERE state='done' AND completed_at >= ? "
            "UNION ALL SELECT 'c', created_at FROM tasks WHERE created_at >= ?", (start, start)):
        i = (datetime.fromtimestamp(ts).date() - first.date()).days
        if 0 <= i < days:
            (done if which == "d" else made)[i] += 1
    return {"done": done, "made": made, "start": start}


def fleet(conn: sqlite3.Connection, v: dict[str, Any], clients: tuple[str, ...] = (),
          hours: int = 24) -> list[dict[str, Any]]:
    """One row per client for the fleet strip: what it is doing now, what it
    owes the operator, and when it last did anything. `clients` fixes the
    order; any assignee the board knows that is not in it is appended."""
    t = v["as_of"]
    known = [r["assigned_to"] for r in conn.execute(
        "SELECT DISTINCT assigned_to FROM tasks WHERE assigned_to IS NOT NULL ORDER BY assigned_to")]
    names = list(clients) + [c for c in known if c not in clients]
    last = {r["client"]: r["ts"] for r in conn.execute(
        "SELECT client, MAX(ts) ts FROM task_events WHERE client IS NOT NULL GROUP BY client")}
    rows = []
    for c in names:
        mine = lambda key: [d for d in v.get(key, []) if d.get("client") == c]  # noqa: E731
        parked = [d for d in mine("master_owes") if d.get("parked")]
        stalled = [d for d in mine("master_owes") if d.get("stalled")]
        failed = [d for d in mine("needs_you") if d.get("failed")]
        needs = [d for d in mine("needs_you") if t - d["since"] <= 7 * 86400]
        done = [d for d in mine("recent") if t - d["since"] <= hours * 3600]
        running, waiting = mine("running"), mine("waiting")
        state = ("running" if running else "stalled" if stalled else "parked" if parked else "failed" if failed
                 else "waiting" if waiting else "idle")
        rows.append({"client": c, "state": state, "running": len(running), "waiting": len(waiting),
                     "parked": len(parked), "stalled": len(stalled), "failed": len(failed), "needs": len(needs), "done": len(done),
                     "last": last.get(c), "task": (running or stalled or parked or waiting or [{}])[0].get("title", "")})
    return rows
