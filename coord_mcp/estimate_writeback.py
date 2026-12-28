"""Approved estimate hours go onto their SharePoint pipeline item, from code
(Ben, 2026-12-28: "yes, hours only"; status and dates stay his).

The route is the pipeline notes' one: a dashboard loop job queues a write, the
worker's master-console mod claims it (/api/estimate-write/claim), reads the
item, calls sharepoint-pipeline's update_task_estimate, reads it back and
reports (/api/estimate-write/done). Off until Ben turns the toggle on.

**Approved** is one of two decisions, never a finished range alone:

- the band's own `Estimate auto-accepted L-H h ... on task T` (estimate.py);
- Ben's: `because` opens with his name, the statement approves, and it names
  the range (or it closed the task's "approve the estimate" item).

The range must be that of a finished sizing of the whole item. The band accepts
a small first step (an 8 h check before a held 20-28 h build) as readily as a
whole job, so its approval counts only when every sizing of the item gave that
one range and none reads as a part (_PART). These wait too, and stay on the
stuck list: an approval that names two ranges or other items, an item sized
again since, and one whose hours Ben has an open item about. Hours already on
an item are never changed: Ben is told once when they differ.

    python -m coord_mcp.estimate_writeback dry-run      # what would be written, and why; writes nothing
    python -m coord_mcp.estimate_writeback hold <item>  # never write this one
    python -m coord_mcp.estimate_writeback release <item>
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from typing import Any

from . import config, estimate, pipeline
from .db import now

TOGGLE = "estimate_writeback"
REF = "estimate-writeback:differs"
HOLD_KEY = "estimate_writeback_hold"
SINCE_DAYS = 60       # an older approval is not acted on
STALE_HOURS = 6       # nor is a cache older than this
LEASE = 180           # a claim not reported within this is free again
RETRY = 30 * 60       # a write SharePoint refused waits this long
DONE = "Estimate hours on SharePoint"

DDL = """
CREATE TABLE IF NOT EXISTS estimate_writes (
  item_id     TEXT NOT NULL,              -- SharePoint item number, as text
  decision_id TEXT NOT NULL,              -- the approval
  task_id     TEXT NOT NULL,              -- the sizing
  low         REAL NOT NULL,
  high        REAL NOT NULL,
  state       TEXT NOT NULL CHECK (state IN ('queued','written','differs')),
  not_before  INTEGER NOT NULL DEFAULT 0, -- a live claim or a refused write, until then
  claimed     INTEGER NOT NULL DEFAULT 0,
  found       TEXT,                       -- differs: the hours the item has
  told_fu     TEXT,                       -- differs: the Ben item that says so
  detail      TEXT,
  created_at  INTEGER NOT NULL,
  PRIMARY KEY (item_id, decision_id)
)
"""

_BAND = re.compile(r"^Estimate auto-accepted ([\d.]+)-([\d.]+) h\b.* on task ([0-9a-f]{12})")
_RANGE = re.compile(r"(?<![\d.\-/])(\d+(?:\.\d+)?)\s*(?:-|–|to)\s*(\d+(?:\.\d+)?)\s*(?:h|hrs?|hours)\b", re.I)
_BEN_SAID = re.compile(r"^Ben\b(?!'s (queue|queues)\b)(?! (may|to|must|should|still|has|needs)\b)", re.I)
_APPROVES = re.compile(r"\b(approve[sd]?|accept(s|ed)?)\b", re.I)
_NOT_YET = re.compile(r"^\W*(hold|defer|case|notes?|covered|handoff|pipeline|promoted)\b"
                      r"|\b(until|once|unless|waits?|waiting|pending|reject\w*|declin\w*|not|n't)\b", re.I)
_PIPELINE_ID = re.compile(r"\bpipeline (?:item )?#?(\d+)\b", re.I)
_HASH_ID = re.compile(r"(?<!\w)#(\d+)\b")
# the hours are for a piece of the item, or for what is left of it
_PART = re.compile(r"\b(spike|add[- ]?on|phase|remaining|first|check only|config check|proof|fallback|held|hold|"
                   r"indicative|placeholder|ballpark|excludes?|excluding|not including|only)\b", re.I)
_HOURSY = re.compile(r"\b(hours?|estimates?|sizing)\b|\d\s*h\b", re.I)


def _json(raw: Any) -> dict[str, Any]:
    try:
        v = json.loads(raw or "")
    except (TypeError, ValueError):
        return {}
    return v if isinstance(v, dict) else {}


def _has(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def _fmt(r: tuple[float, float]) -> str:
    return f"{r[0]:g}-{r[1]:g} h"


def _ids(text: str) -> set[str]:
    return set(_PIPELINE_ID.findall(text)) | set(_HASH_ID.findall(text))


def ranges(text: str) -> set[tuple[float, float]]:
    return {(float(a), float(b)) for a, b in _RANGE.findall(text or "")}


def held(conn: sqlite3.Connection) -> set[str]:
    return set(pipeline._meta(conn, HOLD_KEY) or [])


def _estimate(raw: Any) -> tuple[float, float] | None:
    e = _json(raw).get("estimate")
    if not isinstance(e, dict):
        return None
    low, high = e.get("low_hours"), e.get("high_hours")
    ok, _, _ = estimate.check(low, high, float("inf"), float("inf"))
    return (float(low), float(high)) if ok else None


def _sizings(conn: sqlite3.Connection, pid: str) -> list[dict[str, Any]]:
    """Finished sizings of the whole item, oldest first: on it or under a task
    on it, and either an estimate task or one that names the item."""
    from . import priority
    out = []
    for r in conn.execute(
            """WITH RECURSIVE t(id) AS (SELECT id FROM tasks WHERE pipeline_task_id=?
                 UNION SELECT c.id FROM tasks c JOIN t ON c.parent_id=t.id
                       WHERE c.pipeline_task_id IS NULL OR c.pipeline_task_id=?)
               SELECT k.id, k.kind, k.title, k.spec, k.result, k.completed_at FROM tasks k JOIN t ON k.id=t.id
               WHERE k.state='done' AND k.result LIKE '%low_hours%' ORDER BY k.completed_at, k.rowid""", (pid, pid)):
        hours = _estimate(r["result"])
        if hours and (priority.is_estimate(r["kind"], r["title"], _json(r["spec"]))
                      or pid in _ids(f"{r['title']} {r['spec']}")):
            res = _json(r["result"])
            out.append({"task": r["id"], "hours": hours, "at": r["completed_at"] or 0,
                        "part": _PART.search(f"{r['title']} {res.get('verdict') or ''} {res.get('summary') or ''}")})
    return out


def approvals(conn: sqlite3.Connection, now_ts: int) -> list[dict[str, Any]]:
    """Standing estimate approvals, oldest first:
    {id, task, by: band|ben, ranges, named: item ids it names, at}."""
    from . import queue
    out = []
    for d in conn.execute(
            "SELECT id, task_id, statement, because, created_at FROM decisions WHERE created_at >= ? AND task_id IS NOT NULL "
            "AND (statement LIKE 'Estimate auto-accepted %' OR because LIKE 'Ben%') "
            "AND id NOT IN (SELECT supersedes FROM decisions WHERE supersedes IS NOT NULL) "
            "ORDER BY created_at, rowid", (now_ts - SINCE_DAYS * 86400,)).fetchall():
        said, because = d["statement"], d["because"] or ""
        base = {"id": d["id"], "task": d["task_id"], "at": d["created_at"], "said": said}
        if m := _BAND.match(said):
            out.append({**base, "task": m[3], "by": "band", "ranges": {(float(m[1]), float(m[2]))},
                        "named": set(), "asked": set()})
            continue
        if not (_BEN_SAID.match(because) and _APPROVES.search(said)) or _NOT_YET.search(said):
            continue
        closed = [f["what"] for f in conn.execute(
            "SELECT who, what FROM follow_ups WHERE resolved_by=? AND state='dropped'", (d["id"],))
            if queue.is_ben(f["who"]) and _HOURSY.search(f["what"])]
        hours = ranges(said) or (ranges(closed[0]) if len(closed) == 1 else set())
        if hours:
            out.append({**base, "by": "ben", "ranges": hours, "named": _ids(said),
                        "asked": set().union(*map(_ids, closed)) if closed else set()})
    return out


def _target(conn: sqlite3.Connection, a: dict[str, Any], items: dict[str, dict[str, Any]]
            ) -> tuple[str | None, str | None]:
    """(item, why it waits) for one approval. The task's own item, or the one
    the approval names as `pipeline #N`. Any other item it names makes it wait."""
    from . import queue
    pid = queue.pipeline_id(conn, a["task"])
    said = set(_PIPELINE_ID.findall(a["said"])) & set(items)
    if len(said) == 1:
        return said.pop(), None
    if pid not in items:
        return None, None
    client = items[pid]["client"]
    # "#400" is as likely a client's issue number: it counts only when it is an item of this client
    others = {i for i in (a["named"] | a["asked"]) - {pid} if i in items and items[i]["client"] == client}
    return pid, (f"the approval also names #{', #'.join(sorted(others))}" if others else None)


def _open_question(conn: sqlite3.Connection, pid: str, rows: list[sqlite3.Row]) -> str | None:
    return next((r["id"] for r in rows if pid in _ids(r["what"]) and _HOURSY.search(r["what"])), None)


def plan(conn: sqlite3.Connection, now_ts: int | None = None) -> dict[str, Any]:
    """What a pass would queue. Reads only. Each entry: {item, hours, task,
    approval, action: write|differs|done|wait, why}."""
    from . import estimate_watch, queue
    t = now() if now_ts is None else now_ts
    synced = pipeline.synced_at(conn) if _has(conn, "pipeline_items") else None
    if synced is None or t - synced > STALE_HOURS * 3600:
        return {"stale": True, "synced_at": synced, "entries": []}
    items = pipeline.items(conn)
    by: dict[str, list[tuple[dict[str, Any], str | None]]] = {}
    for a in approvals(conn, t):
        pid, why = _target(conn, a, items)
        if pid:
            by.setdefault(pid, []).append((a, why))
    asks = [r for r in conn.execute("SELECT id, who, what, ref FROM follow_ups WHERE state='open' ORDER BY created_at")
            if queue.is_ben(r["who"]) and r["ref"] not in (REF, estimate_watch.REF)]
    stop = held(conn)
    out = []
    for pid, found in sorted(by.items(), key=lambda kv: int(kv[0]) if kv[0].isdigit() else 0):
        item, sized = items[pid], _sizings(conn, pid)
        whole = {s["hours"] for s in sized}
        own = {a["task"]: _estimate(r["result"]) for a, _ in found
               if (r := conn.execute("SELECT result FROM tasks WHERE id=? AND state='done'", (a["task"],)).fetchone())}
        real = []  # approvals of a sizing of this item, with the one range each settles
        for a, why in found:
            named = pid in _PIPELINE_ID.findall(a["said"])
            hit = a["ranges"] & (whole | ({own[a["task"]]} if named and own.get(a["task"]) else set()))
            if a["by"] == "band" and a["task"] not in {s["task"] for s in sized}:
                hit = set()  # accepted for a piece of the item, not the item
            if len(hit) == 1:
                real.append((a, why, hit.pop()))
        if not real:
            continue
        a, why, hours = real[-1]
        approved = set().union(*(x["ranges"] for x, _ in found))
        task = next((s["task"] for s in reversed(sized) if s["hours"] == hours), a["task"])
        has = (item.get("est_low"), item.get("est_high"))
        if has != (None, None):
            action, why = ("done", None) if has == hours else ("differs", None)
        elif pid in stop:
            action, why = "wait", "held"
        elif why:
            action = "wait"
        elif sized and sized[-1]["hours"] != hours and (a["by"] == "band" or sized[-1]["at"] > a["at"]):
            action, why = "wait", f"sized again at {_fmt(sized[-1]['hours'])} (task {sized[-1]['task']}), not approved"
        elif a["by"] == "band" and (other := (approved | whole) - {hours}):
            action, why = "wait", "the item has other ranges too: " + ", ".join(map(_fmt, sorted(other)))
        elif a["by"] == "ben" and len(a["ranges"]) > 1:
            action, why = "wait", "the approval names more than one range"
        elif m := (_PART.search(a["said"]) if a["by"] == "ben" else next((x["part"] for x in sized if x["part"]), None)):
            action, why = "wait", f"may be part of the item only ('{m[0]}')"
        elif q := _open_question(conn, pid, asks):
            action, why = "wait", f"Ben's item {q} about its hours is open"
        elif not pid.isdigit():
            action, why = "wait", "not a SharePoint item number"
        else:
            action = "write"
        out.append({"item": item, "hours": hours, "task": task, "approval": a, "action": action, "why": why,
                    "has": has})
    return {"stale": False, "synced_at": synced, "entries": out}


def _tell(conn: sqlite3.Connection, t: int) -> str | None:
    """One open Ben item for hours that differ; each difference is shown once."""
    from . import store
    from .store_intents import BEN_ITEM_WHAT_MAX
    new = conn.execute("SELECT * FROM estimate_writes WHERE state='differs' AND told_fu IS NULL ORDER BY created_at, "
                       "rowid").fetchall()
    if not new:
        return None
    live = conn.execute("SELECT id FROM follow_ups WHERE ref=? AND state='open'", (REF,)).fetchone()
    fid = live["id"] if live else store._id()
    rows = [*(conn.execute("SELECT * FROM estimate_writes WHERE told_fu=? ORDER BY created_at, rowid", (fid,)) if live
              else ()), *new]
    text = "Approved hours differ from the pipeline item's; nothing changed. Which stands? " + "; ".join(
        f"#{r['item_id']} has {r['found']}, approved {_fmt((r['low'], r['high']))}" for r in rows)
    if len(text) > BEN_ITEM_WHAT_MAX:
        more = " ... (python -m coord_mcp.estimate_writeback dry-run)"
        text = text[:BEN_ITEM_WHAT_MAX - len(more)].rsplit(";", 1)[0] + more
    if live:
        conn.execute("UPDATE follow_ups SET what=? WHERE id=?", (text, fid))
    else:
        task = new[0]["task_id"]
        idx = conn.execute("SELECT COALESCE(MAX(idx), -1) + 1 FROM follow_ups WHERE task_id=?", (task,)).fetchone()[0]
        conn.execute("INSERT INTO follow_ups(id, task_id, idx, who, what, state, created_at, client, ref) "
                     "VALUES (?,?,?,'Ben',?,'open',?,'Internal',?)", (fid, task, idx, text, t, REF))
    conn.execute("UPDATE estimate_writes SET told_fu=? WHERE state='differs' AND told_fu IS NULL", (fid,))
    return fid


def run(conn: sqlite3.Connection, now_ts: int | None = None) -> dict[str, Any] | None:
    """One pass (loop job `estimate_writeback`): the queue follows the plan."""
    from . import store
    if not config.toggle(conn, TOGGLE):
        return None
    t = now() if now_ts is None else now_ts
    p = plan(conn, t)
    if p["stale"]:
        return None
    conn.execute(DDL)
    queued = differs = 0
    with store.savepoint(conn, "estimate_writeback"):
        want = {(e["item"]["id"], e["approval"]["id"]) for e in p["entries"] if e["action"] == "write"}
        for r in conn.execute("SELECT item_id, decision_id FROM estimate_writes WHERE state='queued' "
                              "AND claimed=0").fetchall():
            if tuple(r) not in want:  # held, re-sized or filled in since
                conn.execute("DELETE FROM estimate_writes WHERE item_id=? AND decision_id=?", tuple(r))
        for e in p["entries"]:
            if e["action"] not in ("write", "differs"):
                continue
            n = conn.execute(
                "INSERT OR IGNORE INTO estimate_writes(item_id, decision_id, task_id, low, high, state, found, created_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (e["item"]["id"], e["approval"]["id"], e["task"], *e["hours"],
                 "queued" if e["action"] == "write" else "differs",
                 _found(*e["has"]) if e["action"] == "differs" else None, t)).rowcount
            queued += n if e["action"] == "write" else 0
            differs += n if e["action"] == "differs" else 0
        _tell(conn, t)
    return {"acted": bool(queued or differs), "queued": queued, "differs": differs}


def _found(low: Any, high: Any) -> str:
    return f"{'none' if low is None else format(low, 'g')}-{'none' if high is None else format(high, 'g')} h"


# ------------------------------------------------------------ the mod's side

def claim(conn: sqlite3.Connection, now_ts: int | None = None) -> dict[str, Any] | None:
    """One queued write under a lease, one at a time: {item_id, low, high}."""
    if not config.toggle(conn, TOGGLE) or not _has(conn, "estimate_writes"):
        return None
    t = now() if now_ts is None else now_ts
    conn.execute("BEGIN IMMEDIATE")
    try:
        r = None
        if not conn.execute("SELECT 1 FROM estimate_writes WHERE state='queued' AND claimed=1 AND not_before > ?",
                            (t,)).fetchone():
            stop = held(conn)
            r = next((x for x in conn.execute("SELECT * FROM estimate_writes WHERE state='queued' AND not_before <= ? "
                                              "ORDER BY created_at, rowid", (t,)) if x["item_id"] not in stop), None)
        if r:
            conn.execute("UPDATE estimate_writes SET claimed=1, not_before=? WHERE item_id=? AND decision_id=?",
                         (t + LEASE, r["item_id"], r["decision_id"]))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return {"item_id": int(r["item_id"]), "low": r["low"], "high": r["high"]} if r else None


def done(conn: sqlite3.Connection, item_id: str, status: str, low: float | None = None, high: float | None = None,
         detail: str = "", now_ts: int | None = None) -> dict[str, Any]:
    """The mod's report. ok: low and high are what the item reads after the
    write. has_hours: it already had them, and nothing was written. error: free
    again after RETRY. Hours that are not the approved ones go to Ben."""
    from . import store
    t = now() if now_ts is None else now_ts
    if status not in ("ok", "has_hours", "error"):
        raise ValueError(f"status must be ok, has_hours or error, not {status!r}")
    r = (conn.execute("SELECT * FROM estimate_writes WHERE item_id=? AND state='queued' AND claimed=1", (item_id,))
         .fetchone() if _has(conn, "estimate_writes") else None)
    if r is None:
        raise ValueError(f"item {item_id!r} has no open estimate-write claim")
    key = (r["item_id"], r["decision_id"])
    match = (low, high) == (r["low"], r["high"])
    if status == "error" or (status == "ok" and not match):
        said = detail if status == "error" else f"read back {_found(low, high)}; {detail}"
        conn.execute("UPDATE estimate_writes SET claimed=0, not_before=?, detail=? WHERE item_id=? AND decision_id=?",
                     (t + RETRY, said[:300], *key))
        return {"ok": True, "item_id": item_id, "status": "error", "detail": said[:200]}
    with store.savepoint(conn, "estimate_write_done"):
        conn.execute("UPDATE pipeline_items SET est_low=?, est_high=? WHERE id=?", (low, high, item_id))
        if not match:
            conn.execute("UPDATE estimate_writes SET state='differs', claimed=0, found=?, detail=? "
                         "WHERE item_id=? AND decision_id=?", (_found(low, high), detail[:300], *key))
            return {"ok": True, "item_id": item_id, "status": "differs", "follow_up": _tell(conn, t)}
        how = "written" if status == "ok" else "already there"
        dec = store.record_decision(
            conn, f"{DONE}: pipeline #{item_id} {_fmt((low, high))} (task {r['task_id']}), {how}",
            f"approved in decision {r['decision_id']}; hours only, status and dates stay Ben's (Ben, 2026-12-28)",
            r["task_id"])
        conn.execute("UPDATE estimate_writes SET state='written', claimed=0, detail=? WHERE item_id=? AND decision_id=?",
                     (dec["decision_id"], *key))
    return {"ok": True, "item_id": item_id, "status": "ok", "decision_id": dec["decision_id"]}


# ------------------------------------------------------------------- CLI

def main(argv: list[str] | None = None) -> int:
    a = argparse.ArgumentParser(prog="python -m coord_mcp.estimate_writeback",
                                description="Approved estimate hours, onto their SharePoint items.")
    a.add_argument("cmd", choices=("dry-run", "hold", "release"))
    a.add_argument("item", nargs="?")
    args = a.parse_args(argv)
    from .db import connect
    conn = connect()
    try:
        if args.cmd != "dry-run":
            if not (args.item or "").isdigit():
                a.error("name one SharePoint item number")
            ids = held(conn) | {args.item} if args.cmd == "hold" else held(conn) - {args.item}
            pipeline._set_meta(conn, HOLD_KEY, sorted(ids) or None)
            conn.commit()
            print(f"held: {', '.join('#' + i for i in sorted(ids)) or 'none'}")
            return 0
        p = plan(conn)
        if p["stale"]:
            print(f"pipeline cache is over {STALE_HOURS} h old or empty; a pass does nothing")
            return 1
        print(f"toggle {'on' if config.toggle(conn, TOGGLE) else 'off'}; approvals of the last {SINCE_DAYS} days")
        for title, action in (("WOULD WRITE", "write"), ("WAITS", "wait"), ("DIFFERS, left alone", "differs"),
                              ("ALREADY THERE", "done")):
            rows = [e for e in p["entries"] if e["action"] == action]
            print(f"\n{title} ({len(rows)})")
            for e in rows:
                i, d = e["item"], e["approval"]
                print(f"#{i['id']}  {_fmt(e['hours'])}  [{i['status']}] {i['title'][:60]}\n"
                      f"    approved by {d['by']}, decision {d['id']}, sizing {e['task']}: {d['said'][:150]}"
                      + (f"\n    waits: {e['why']}" if e["why"] else "")
                      + (f"\n    item has {_found(*e['has'])}" if action == "differs" else ""))
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
