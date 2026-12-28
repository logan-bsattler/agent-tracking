"""Every pipeline item that needs an estimate reaches the board, from code
(Ben, 2026-12-28: "get the estimate pipeline functional").

Until now step 2b of the hourly triage run looked for these items, and the run
often skipped it. This job reads the board's pipeline cache (pipeline.sync,
every 30 minutes, no LLM) on the dashboard loop, for every developer:

- **Propose.** A New / Needs Estimate item with no hours gets one `pipeline`
  intent, unless an open intent, an open task, an open pipeline proposal or a
  finished sizing already covers it. It is proposed a second time only when it
  had no FDD and one is added: the guidelines allow no estimate without one.
- **Stuck list.** An item still without hours STUCK_DAYS business days after the
  board first had it goes on one Ben item, with its reason. Each item is shown
  once; the text follows the items and the Ben item closes when none is left.

What was proposed and shown is kept in `estimate_watch`, not in the triage's
state.json. Nothing here writes to SharePoint. A cache older than
STALE_HOURS is not acted on. Toggle: `estimate_watch`.

    python -m coord_mcp.estimate_watch dry-run    # what a pass would do; writes nothing
    python -m coord_mcp.estimate_watch stuck      # items past the limit, with reasons
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from typing import Any

from . import config, pipeline
from .db import now

TOGGLE = "estimate_watch"
STUCK_DAYS = 3  # the B1 sizing limit
STALE_HOURS = 6
REF = "estimate-watch:stuck"
SOURCE = "pipeline"

DDL = """
CREATE TABLE IF NOT EXISTS estimate_watch (
  item_id     TEXT PRIMARY KEY,           -- SharePoint item number, as text
  first_seen  INTEGER NOT NULL,           -- when the board first had it: the stuck clock
  intent_id   TEXT,                       -- the last intent proposed for it
  had_spec    INTEGER,                    -- 1/0 at that proposal; NULL: not known
  stuck_fu    TEXT                        -- the Ben item that showed it as stuck
)
"""

_ITEM = re.compile(r"\bpipeline (?:item )?#?(\d+)\b", re.I)


def _has(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def _json(raw: Any, default: Any) -> Any:
    try:
        v = json.loads(raw or "")
    except (TypeError, ValueError):
        return default
    return v if isinstance(v, type(default)) else default


def _waiting(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Cached items that need an estimate and have no hours."""
    from .triage import ESTIMATE_STATUSES
    if not _has(conn, "pipeline_items"):
        return []
    marks = ",".join("?" * len(ESTIMATE_STATUSES))
    return [dict(r) for r in conn.execute(
        f"SELECT * FROM pipeline_items WHERE status IN ({marks}) AND est_low IS NULL "
        "ORDER BY CAST(id AS INTEGER)", ESTIMATE_STATUSES)]


def _spec(item: dict[str, Any]) -> int | None:
    """1 the item has an FDD link, 0 it has none, None the cache cannot say."""
    v = item.get("spec")
    return None if v is None else int(bool(v))


def _intents(conn: sqlite3.Connection, ids: set[str]) -> dict[str, list[sqlite3.Row]]:
    """Intents that name each item, oldest first."""
    out: dict[str, list[sqlite3.Row]] = {}
    for r in conn.execute("SELECT id, summary, context, state, created_at, task_ids FROM intents "
                          "WHERE summary LIKE '%pipeline%' OR context LIKE '%pipeline%' ORDER BY created_at"):
        for pid in set(_ITEM.findall(f"{r['summary']} {r['context'] or ''}")) & ids:
            out.setdefault(pid, []).append(r)
    return out


def _tasks(conn: sqlite3.Connection, ids: list[str], named: dict[str, list[sqlite3.Row]]
           ) -> dict[str, list[sqlite3.Row]]:
    """Each item's board tasks, oldest first: linked to it, or made from an
    intent naming it. One read for all items: tasks is a big table."""
    made = {pid: {t for i in named.get(pid, []) for t in _json(i["task_ids"], [])} for pid in ids}
    every = sorted(set().union(*made.values()))
    # ids first, so the scan reads no spec or result it does not need
    hits = [r[0] for r in conn.execute(
        f"SELECT id FROM tasks WHERE pipeline_task_id IN ({','.join('?' * len(ids))})", ids)] if ids else []
    want = sorted(set(hits) | set(every))
    rows = conn.execute("SELECT id, kind, title, spec, state, result, created_at, pipeline_task_id FROM tasks "
                        f"WHERE id IN ({','.join('?' * len(want))}) ORDER BY created_at", want).fetchall()
    return {pid: [r for r in rows if r["pipeline_task_id"] == pid or r["id"] in made[pid]] for pid in ids}


def _sized(tasks: list[sqlite3.Row]) -> tuple[str, str] | None:
    """The latest finished sizing: (task id, 'L-H h', or '' with no numbers)."""
    from . import priority
    for t in reversed(tasks):
        if t["state"] != "done":
            continue
        est = _json(t["result"], {}).get("estimate")
        low, high = (est.get("low_hours"), est.get("high_hours")) if isinstance(est, dict) else (None, None)
        if low and high:
            return t["id"], f"{low:g}-{high:g} h"
        if t["kind"] == "deliverable" and priority.is_estimate(t["kind"], t["title"], _json(t["spec"], {})):
            return t["id"], ""
    return None


def _owed_by(conn: sqlite3.Connection, tasks: list[sqlite3.Row]) -> list[str]:
    if not tasks:
        return []
    marks = ",".join("?" * len(tasks))
    return [r[0] for r in conn.execute(
        f"SELECT who FROM follow_ups WHERE state='open' AND task_id IN ({marks}) ORDER BY created_at",
        [t["id"] for t in tasks])]


def _reason(conn: sqlite3.Connection, item: dict[str, Any], tasks: list[sqlite3.Row], sized: tuple[str, str] | None,
            ours: set[str]) -> str:
    """Why an item still has no hours, in the words the stuck list groups by."""
    from . import queue
    who = _owed_by(conn, tasks)
    bens = any(queue.is_ben(w) for w in who)
    if sized:
        return "sized, waiting on Ben" if bens else "sized, hours not on the item"
    if bens:
        return "waiting on Ben"
    if any(w.strip().casefold() not in ours for w in who):
        return "waiting on client"
    if any(t["state"] == "open" for t in tasks):
        return "in work"
    return {0: "no FDD", 1: "FDD there, not sized", None: "not sized"}[_spec(item)]


def plan(conn: sqlite3.Connection, now_ts: int | None = None) -> dict[str, Any]:
    """What a pass would do. Reads only."""
    from . import defer, store
    t = now() if now_ts is None else now_ts
    synced = pipeline.synced_at(conn)
    if synced is None or t - synced > STALE_HOURS * 3600:
        return {"stale": True, "synced_at": synced, "items": []}
    items = _waiting(conn)
    rows = ({r["item_id"]: dict(r) for r in conn.execute("SELECT * FROM estimate_watch")}
            if _has(conn, "estimate_watch") else {})
    named = _intents(conn, {i["id"] for i in items})
    proposed = ({(r["client"], pipeline._norm(r["title"])) for r in conn.execute(
        "SELECT client, title FROM pipeline_proposals WHERE state IN ('proposed','approved')")}
        if _has(conn, "pipeline_proposals") else set())
    tasks_of = _tasks(conn, [i["id"] for i in items], named)
    ours = {k.casefold() for k in store.client_keys(conn)} | {"master", "internal"}
    out = []
    for item in items:
        pid = item["id"]
        intents, row = named.get(pid, []), rows.get(pid)
        tasks = tasks_of[pid]
        sized = _sized(tasks)
        opened = [x["id"] for x in tasks if x["state"] == "open"]
        waiting = [x["id"] for x in intents if x["state"] == "open"]
        fdd_added = bool(row and row["had_spec"] == 0 and _spec(item) == 1)
        why = (f"open intent {waiting[0]}" if waiting
               else f"open task {opened[0]}" if opened
               else f"sized ({' '.join(filter(None, sized))})" if sized
               else "open pipeline proposal" if (item["client"], pipeline._norm(item["title"])) in proposed
               else None if fdd_added
               else f"proposed before (intent {intents[-1]['id']})" if intents
               else f"proposed before (intent {row['intent_id']})" if row and row["intent_id"]
               else None)
        seen = [x["created_at"] for x in (*intents, *tasks)] + ([row["first_seen"]] if row else [])
        first = min(seen, default=t)
        out.append({"item": item, "propose": why is None, "why": why, "row": row, "first_seen": first,
                    "stuck": defer.business_days_out(STUCK_DAYS, first) <= t,
                    "reason": _reason(conn, item, tasks, sized, ours),
                    "hours": sized[1] if sized else "",
                    "anchor_task": tasks[-1]["id"] if tasks else None,
                    "anchor_intent": intents[-1]["id"] if intents else None})
    return {"stale": False, "synced_at": synced, "items": out}


def intent_for(item: dict[str, Any]) -> dict[str, str]:
    """The intent's summary and context, in the triage's step 2b wording."""
    from .triage import estimate_intent
    spec = _spec(item)
    return estimate_intent(item["id"], item["title"], item["status"], item.get("developer"), item.get("sp_client"),
                           item.get("pm"), {None: "not known", 0: "none"}.get(spec, item.get("spec")),
                           item["client"] or "unknown")


def stuck_text(entries: list[dict[str, Any]]) -> str:
    """'<reason>: #1, #2; <reason>: #3', cut to a Ben item's length."""
    from .store_intents import BEN_ITEM_WHAT_MAX
    by: dict[str, list[str]] = {}
    for e in entries:
        by.setdefault(e["reason"], []).append(
            f"#{e['item']['id']}" + (f" ({e['hours']})" if e["hours"] else ""))
    n = len(entries)
    text = (f"{n} pipeline item{'s' if n != 1 else ''} without an estimate after {STUCK_DAYS} business days. "
            + "; ".join(f"{k}: {', '.join(v)}" for k, v in sorted(by.items())))
    more = " ... (python -m coord_mcp.estimate_watch stuck)"
    return text if len(text) <= BEN_ITEM_WHAT_MAX else text[:BEN_ITEM_WHAT_MAX - len(more)].rsplit(",", 1)[0] + more


def _show_stuck(conn: sqlite3.Connection, entries: list[dict[str, Any]], t: int) -> dict[str, int]:
    """Keep the stuck Ben item current, and add the items not shown before."""
    from . import store
    new = [e for e in entries if e["stuck"] and not (e["row"] and e["row"]["stuck_fu"])]
    shown: dict[str, list[dict[str, Any]]] = {}
    for e in entries:
        if e["row"] and e["row"]["stuck_fu"]:
            shown.setdefault(e["row"]["stuck_fu"], []).append(e)
    live = conn.execute("SELECT id, what, state FROM follow_ups WHERE ref=? AND state IN ('open','deferred')",
                        (REF,)).fetchall()
    home = next((f["id"] for f in live if f["state"] == "open"), None)
    closed = 0
    for f in live:
        left = shown.get(f["id"], []) + (new if f["id"] == home else [])
        if not left:
            did = store.record_decision(conn, "Every pipeline item on the stuck estimate list has hours or moved on",
                                        "estimate_watch, read from the pipeline cache")["decision_id"]
            store.resolve_follow_up(conn, f["id"], decision_id=did)
            closed += 1
        elif (what := stuck_text(left)) != f["what"]:
            conn.execute("UPDATE follow_ups SET what=? WHERE id=?", (what, f["id"]))
    if new and home is None:
        # follow_ups needs a task or an intent behind it: the first item's
        task, intent = new[0]["anchor_task"], new[0]["anchor_intent"]
        if task is None and intent is None:
            intent = (new[0]["row"] or {}).get("intent_id")
        home = store._id()
        idx = conn.execute("SELECT COALESCE(MAX(idx), -1) + 1 FROM follow_ups WHERE task_id=?", (task,)).fetchone()[0]
        conn.execute("INSERT INTO follow_ups(id, task_id, idx, who, what, state, created_at, client, intent_id, ref) "
                     "VALUES (?,?,?,'Ben',?,'open',?,'Internal',?,?)",
                     (home, task, idx, stuck_text(new), t, None if task else intent, REF))
    for e in new:
        conn.execute("UPDATE estimate_watch SET stuck_fu=? WHERE item_id=?", (home, e["item"]["id"]))
    return {"stuck": len(new), "closed": closed}


def run(conn: sqlite3.Connection, now_ts: int | None = None) -> dict[str, Any] | None:
    """One pass (loop job `estimate_watch`)."""
    from . import store
    if not config.toggle(conn, TOGGLE):
        return None
    t = now() if now_ts is None else now_ts
    p = plan(conn, t)
    if p["stale"]:
        return None
    conn.execute(DDL)
    proposed = []
    with store.savepoint(conn, "estimate_watch"):
        for e in p["items"]:
            item, row = e["item"], e["row"]
            if row is None:
                conn.execute("INSERT INTO estimate_watch(item_id, first_seen, intent_id, had_spec) VALUES (?,?,?,?)",
                             (item["id"], e["first_seen"], e["anchor_intent"], _spec(item)))
            elif row["had_spec"] is None and _spec(item) is not None:
                conn.execute("UPDATE estimate_watch SET had_spec=? WHERE item_id=?", (_spec(item), item["id"]))
            if e["propose"]:
                iid = store.propose_intent(conn, source=SOURCE, origin="estimate_watch",
                                           **intent_for(item))["intent_id"]
                conn.execute("UPDATE estimate_watch SET intent_id=?, had_spec=? WHERE item_id=?",
                             (iid, _spec(item), item["id"]))
                proposed.append(iid)
        shown = _show_stuck(conn, p["items"], t)
    return {"acted": bool(proposed or shown["stuck"] or shown["closed"]), "proposed": proposed, **shown}


def main(argv: list[str] | None = None) -> int:
    a = argparse.ArgumentParser(prog="python -m coord_mcp.estimate_watch",
                                description="Pipeline items that need an estimate. Both commands only read.")
    a.add_argument("cmd", choices=("dry-run", "stuck"))
    cmd = a.parse_args(argv).cmd
    from .db import connect
    conn = connect()
    try:
        p = plan(conn)
        if p["stale"]:
            print(f"pipeline cache is over {STALE_HOURS} h old or empty; a pass does nothing")
            return 1
        on = config.toggle(conn, TOGGLE)
    finally:
        conn.close()
    late = [e for e in p["items"] if e["stuck"]]
    if cmd == "stuck":
        for e in late:
            print(f"#{e['item']['id']}  {e['reason']:<30} {e['hours']:<11} {e['item']['title'][:70]}")
        return 0
    print(f"{len(p['items'])} items need an estimate and have no hours; toggle {'on' if on else 'off'}")
    for e in p["items"]:
        i = e["item"]
        print(f"#{i['id']}  {'PROPOSE' if e['propose'] else 'skip: ' + e['why']}  | "
              f"{'STUCK: ' if e['stuck'] else ''}{e['reason']}  | {i['client'] or i['sp_client']}: {i['title'][:60]}")
    if late:
        print("Ben item:", stuck_text(late))
    return 0


if __name__ == "__main__":
    sys.exit(main())
