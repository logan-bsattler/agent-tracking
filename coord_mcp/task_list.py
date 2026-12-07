"""coord_list_tasks: tasks by date, state, kind, client or text, with counts.

Read-only. Built for the desk, which may not open coord.db itself: one call
answers "what was created and finished today" with the counts and the rows.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta
from typing import Any

from .db import now

LIST_DEFAULT = 50
LIST_MAX = 200

WHEN_FORMATS = ("'today', 'yesterday', '<N>d' or '<N>h' ago, YYYY-MM-DD, YYYY-MM-DDTHH:MM[:SS] "
                "(local time unless it ends in Z or an offset), or epoch seconds")


def parse_when(s: str | int | None, *, t: int | None = None) -> int | None:
    """Epoch seconds for a time the caller typed. Board timestamps are epoch
    integers, so a raw ISO string compared against them in SQL matches nothing:
    every filter converts through here first."""
    if s is None or s == "":
        return None
    if isinstance(s, int):
        return s
    v = s.strip()
    low = v.lower()
    t = now() if t is None else t
    midnight = datetime.fromtimestamp(t).replace(hour=0, minute=0, second=0, microsecond=0)
    if low == "today":
        return int(midnight.timestamp())
    if low == "yesterday":
        return int((midnight - timedelta(days=1)).timestamp())
    if m := re.fullmatch(r"(\d+)\s*([dh])", low):
        return t - int(m.group(1)) * (86400 if m.group(2) == "d" else 3600)
    if re.fullmatch(r"\d{9,11}", v):
        return int(v)
    try:
        d = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(f"cannot read time '{s}'. Use {WHEN_FORMATS}") from None
    return int(d.timestamp())  # a naive value is local time


def iso(ts: int | None) -> str | None:
    """Local time, readable, and accepted back by parse_when."""
    return datetime.fromtimestamp(ts).isoformat(timespec="seconds") if ts else None


def _filters(created_since, created_before, completed_since, kind, client, parent_id, ben_direct, query):
    where, args = [], []
    if created_since is not None:
        where.append("created_at >= ?")
        args.append(created_since)
    if created_before is not None:
        where.append("created_at < ?")
        args.append(created_before)
    if completed_since is not None:
        where.append("completed_at >= ?")
        args.append(completed_since)
    if kind:
        where.append("kind = ?")
        args.append(kind)
    if client:
        where.append("lower(assigned_to) = ?")
        args.append(client.lower())
    if parent_id:
        where.append("parent_id = ?")
        args.append(parent_id)
    if ben_direct is not None:
        where.append(("" if ben_direct else "NOT ") + "COALESCE(json_extract(spec, '$.from') = 'ben-direct', 0)")
    if query:
        q = f"%{query.lower()}%"
        where.append("(lower(title) LIKE ? OR lower(COALESCE(json_extract(result, '$.subject'), '')) LIKE ?)")
        args += [q, q]
    return where, args


def _where(parts: list[str]) -> str:
    return (" WHERE " + " AND ".join(parts)) if parts else ""


def list_tasks(
    conn: sqlite3.Connection, *, created_since: str | None = None, created_before: str | None = None,
    completed_since: str | None = None, state: str | None = None, kind: str | None = None,
    client: str | None = None, parent_id: str | None = None, ben_direct: bool | None = None,
    query: str | None = None, counts_only: bool = False, limit: int = LIST_DEFAULT,
) -> dict[str, Any]:
    """Rows newest first, plus counts for the range.

    counts: created (created in the range), open (of those, still open),
    done and failed (finished in the range: from completed_since, else
    created_since, up to created_before). kind, client, parent_id, ben_direct
    and query narrow the counts too; state does not, since it is what they
    split by."""
    lo, hi, done_lo = parse_when(created_since), parse_when(created_before), parse_when(completed_since)
    if state and state not in ("open", "done", "failed"):
        raise ValueError(f"state '{state}' is not one of open, done, failed")
    common = dict(kind=kind, client=client, parent_id=parent_id, ben_direct=ben_direct, query=query)

    w, a = _filters(lo, hi, None, **common)
    created = {r["state"]: r["n"] for r in conn.execute(
        f"SELECT state, COUNT(*) n FROM tasks{_where(w)} GROUP BY state", a)}
    fin_lo = done_lo if done_lo is not None else lo
    w, a = _filters(None, None, fin_lo, **common)
    if hi is not None:
        w.append("completed_at < ?")
        a.append(hi)
    w.append("state IN ('done','failed')")
    finished = {r["state"]: r["n"] for r in conn.execute(
        f"SELECT state, COUNT(*) n FROM tasks{_where(w)} GROUP BY state", a)}
    out: dict[str, Any] = {
        "counts": {"created": sum(created.values()), "open": created.get("open", 0),
                   "done": finished.get("done", 0), "failed": finished.get("failed", 0)},
        "range": {"since": iso(lo if lo is not None else done_lo), "before": iso(hi)},
    }
    if counts_only:
        return out

    w, a = _filters(lo, hi, done_lo, **common)
    if state:
        w.append("state = ?")
        a.append(state)
    total = conn.execute(f"SELECT COUNT(*) n FROM tasks{_where(w)}", a).fetchone()["n"]
    rows = conn.execute(
        "SELECT id, title, kind, state, assigned_to, created_at, completed_at, parent_id, "
        "CASE WHEN kind = 'draft_reply' THEN json_extract(result, '$.subject') END subject "
        f"FROM tasks{_where(w)} ORDER BY created_at DESC, rowid DESC LIMIT ?", (*a, limit)).fetchall()
    marks = None
    tasks = []
    for r in rows:
        d = {"id": r["id"], "title": r["title"], "kind": r["kind"], "state": r["state"],
             "client": r["assigned_to"], "created_at": iso(r["created_at"]),
             "completed_at": iso(r["completed_at"]), "parent_id": r["parent_id"]}
        if r["kind"] == "draft_reply":
            if marks is None:
                from .store import outlook_marks
                marks = outlook_marks(conn)
            d["subject"] = r["subject"]
            d["outlook"] = outlook_state(marks, r["id"], r["state"])
        tasks.append(d)
    out.update({"tasks": tasks, "total": total, "shown": len(tasks)})
    return out


def outlook_state(marks: dict[str, dict[str, Any]], task_id: str, state: str) -> str | None:
    """Where a draft_reply's Outlook draft stands, from the decisions recorded
    on it: drafted, set_aside, sent (Ben replied on the thread himself), owed, or not_drafted. None while the task is open."""
    if state != "done":
        return None
    return (marks.get(task_id) or {}).get("mark") or "not_drafted"
