"""One owed list (simplicity review S3, 2026-11-27).

`owed(conn)` is everything the board says someone owes, as typed items:

    {"who": "master" | "ben", "id": ..., "kind": ..., "why": ..., "next_step": ..., "ref": ...}

`id` is the first word of the entry (a task, follow-up, intent, decision,
commitment or q<id>); `ref` is the whole entry when it carries more (an idle
session lists its tasks). The minder prompt, its Do-now batch, the /board
"Owed" panel and `python -m coord_mcp.owed` all read this one list.

KINDS is the single table behind it: each minder condition's who, why, next
step and Do-now share. store._MINDER_LABELS and store._MINDER_BATCH are
derived from it, and store.minder_owed (the dict of id lists) stays as the
layer the conditions are computed in.
"""
from __future__ import annotations

import sqlite3
from typing import Any

# key, who, why, next step, Do-now count (0 = not in the batch), Do-now label.
# The minder prints "<n> <why> (<next>) (<ids>)", so each pair reads as the
# label it replaced; next "" prints the why alone.
KINDS: tuple[tuple[str, str, str, str, int, str], ...] = (
    ("ben_direct", "master", "Ben's direct asks",
     "top priority: dispatch, read and hand back, task the loose end", 99, "Ben's direct asks"),
    ("holds", "master", "holds behind Ben with a default", "supersede, task it", 3, "holds to supersede"),
    # Only 3+ parks (split the spec) or a decision since the park (upkeep.py).
    ("parked", "master", "parked awaiting re-dispatch", "", 3, "parks to split or re-send"),
    ("upkeep", "master", "upkeep gave up", "docs/session-upkeep.md", 0, ""),
    ("stalled", "master", "picked up but the client session went silent",
     "get_session; if idle, re-dispatch", 3, "silent sessions to check"),
    # Automation review rec 6: picked up IN_FLIGHT_DAYS ago, still running, not
    # handed to a server session; a decision on the task since then quiets it.
    ("aged", "master", "in flight over 2 days",
     "check progress; split, chase or record why it runs long", 2, "long-running tasks to check"),
    ("undelivered", "master", "never delivered", "", 3, "tasks to deliver"),
    ("idle", "master", "free client sessions beside owed work 15+ min",
     "dispatch, or record why it waits", 3, "idle sessions to dispatch"),
    ("unread", "master", "result unread", "", 3, "results to read"),
    ("loose", "master", "client loose ends untasked",
     "follow-up ids; each client on its own: a busy or stuck session holds only its own client, "
     "so task the rest now", 3, "loose ends to task"),
    ("chase", "master", "waiting on outside people past the chase date",
     "resolve if answered, else task a chase draft_reply", 2,
     "chases to send or close"),
    ("failed", "master", "failed with no decision", "", 3, "failures to decide"),
    ("intents", "master", "open intents", "", 5, "oldest intents to task or dismiss"),
    ("unreviewed", "master", "client deliverables with no dod_review", "CVC code, emails", 3,
     "dod_reviews to create"),
    ("undrafted", "master", "finished drafts not yet in Outlook", "draft each, never send", 3,
     "drafts to put in Outlook"),
    # Hold or date (Ben, 2026-12-10; promises.py): a held reply not written by
    # the end of the business day its email came in on.
    ("held_reply", "master", "held replies not drafted by end of business day",
     "send a dated reply: python -m coord_mcp.promise_date <client> <kind>, then a draft_reply with "
     "promise_date and promise_task", 2, "dated replies to send"),
    ("pipeline", "master", "client-visible work with no SharePoint pipeline note", "", 3,
     "pipeline notes to add"),
    ("commitments", "master", "commitments coming due, slipped or untracked", "commitment ids", 3,
     "commitments to move"),
    ("superseded", "master", "questions superseded unanswered", "q ids; re-present each, or record why not", 1,
     "questions to re-present"),
    ("case_sla", "master", "cases past step limit for master",
     "case workflow/step +over who; waits on an agent or master: chase, re-dispatch or task the next step, "
     "or record a decision on the case why it waits", 2, "cases to chase"),
    ("case_sla_ben", "ben", "cases past step limit for Ben",
     "case workflow/step +over; put each in his queue, or record why it waits", 0, ""),
)

# The Do-now order differs from the listing order: what master clears fastest first.
BATCH_ORDER = ("ben_direct", "holds", "unread", "undelivered", "idle", "stalled", "aged", "parked", "failed",
               "intents", "held_reply", "loose", "chase", "unreviewed", "commitments", "pipeline", "superseded", "case_sla",
               "undrafted")

_BY_KEY = {k[0]: k for k in KINDS}


def label(key: str) -> str:
    """'why (next)' as the minder has always printed it."""
    _, _, why, nxt, _, _ = _BY_KEY[key]
    return f"{why} ({nxt})" if nxt else why


def minder_labels() -> tuple[tuple[str, str], ...]:
    return tuple((k[0], label(k[0])) for k in KINDS)


def minder_batch_spec() -> tuple[tuple[str, int, str], ...]:
    return tuple((k, _BY_KEY[k][4], _BY_KEY[k][5]) for k in BATCH_ORDER if _BY_KEY[k][4])


def items(by_key: dict[str, list[str]]) -> list[dict[str, Any]]:
    """store.minder_owed's dict of id lists as typed items, in KINDS order."""
    out = []
    for key, who, why, nxt, _, _ in KINDS:
        for ref in by_key.get(key) or []:
            out.append({"who": who, "id": ref.split(" ")[0], "kind": key, "why": why,
                        "next_step": nxt or why, "ref": ref})
    return out


def ben_items(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Ben's open loose ends (his queue, not the deferred ones), oldest first."""
    return [{"who": "ben", "id": r["id"], "kind": "ben_item", "why": "Ben's queue",
             "next_step": "present it (one question at a time) or decide it for him", "ref": r["id"]}
            for r in conn.execute(
                "SELECT id FROM follow_ups WHERE state='open' AND lower(trim(who))='ben' "
                "ORDER BY COALESCE(due_at, 9e18), created_at, idx")]


CHASE_DAYS = 5  # business days a loose end on an outside person waits before it is chased


def waiting(conn: sqlite3.Connection, now_ts: int | None = None) -> list[dict[str, Any]]:
    """Loose ends on someone outside: not Ben, not master, not a client key
    (feature review 2026-11-27 rec 2: ~80 open on Shannon Nelson, Dave Roe ...
    that nobody could act on). Each is a waiting-on row with a chase date: its
    own due date, else CHASE_DAYS business days after it was raised. Oldest
    chase first. A view; nothing is stored."""
    from . import defer, store
    now_ts = store.now() if now_ts is None else now_ts
    inside = store.client_keys(conn) | {"ben", "master"}
    out = []
    for r in conn.execute("SELECT id, task_id, who, what, created_at, due_at FROM follow_ups "
                          "WHERE state='open' ORDER BY created_at, idx"):
        who = (r["who"] or "").strip()
        if not who or who.casefold() in inside:
            continue
        chase = r["due_at"] or defer.business_days_out(CHASE_DAYS, r["created_at"], conn)
        out.append({"id": r["id"], "task_id": r["task_id"], "who": who, "what": r["what"],
                    "chase_on": chase, "due": chase <= now_ts})
    from . import waits
    out += waits.email_chase(conn, now_ts)  # tasks held for an email from outside (docs/email-waits.md)
    out.sort(key=lambda w: w["chase_on"])
    return out


CHASE_WEEK_KEY = "chase:week"  # meta: the ISO week the weekly chase list last ran


def weekly_chase(conn: sqlite3.Connection, now_ts: int | None = None, force: bool = False) -> dict[str, Any] | None:
    """Once a week (automation review rec 7): one Ben item per client listing
    its loose ends on outside people past their chase date, hung on the task
    of the oldest one (ref `chase:<client>`). An open one is refreshed; a
    client with nothing left to chase has its item closed behind a decision.
    Toggle weekly_chase. Returns what it did, or None when not due."""
    import time
    import uuid
    from . import config, store
    now_ts = store.now() if now_ts is None else now_ts
    if not config.toggle(conn, "weekly_chase"):
        return None
    week = time.strftime("%G-W%V", time.localtime(now_ts))
    r = conn.execute("SELECT value FROM meta WHERE key=?", (CHASE_WEEK_KEY,)).fetchone()
    if r is not None and r[0] == week and not force:
        return None
    by_client: dict[str, list[dict[str, Any]]] = {}
    for w in waiting(conn, now_ts):
        if not w["due"] or not w["task_id"]:
            continue
        t = conn.execute("SELECT assigned_to FROM tasks WHERE id=?", (w["task_id"],)).fetchone()
        if t is not None and t["assigned_to"]:
            by_client.setdefault(t["assigned_to"], []).append(w)
    opened, refreshed, closed = [], [], []
    for (fid, ref) in conn.execute("SELECT id, ref FROM follow_ups WHERE state='open' AND ref LIKE 'chase:%'").fetchall():
        if ref.removeprefix("chase:") not in by_client:
            d = store.record_decision(conn, f"Weekly chase: nothing left to chase for {ref.removeprefix('chase:')}",
                                      because="every loose end on an outside person is closed or not yet due "
                                              "(automation review rec 7)")
            store.resolve_follow_up(conn, fid, decision_id=d["decision_id"])
            closed.append(fid)
    for client, rows in sorted(by_client.items()):
        who = sorted({w["who"] for w in rows})
        what = (f"Chase {len(rows)} loose end(s) {client} is waiting on from {', '.join(who)[:120]}: resolve the "
                f"answered ones, chase the rest (python -m coord_mcp.owed --waiting)")[:300]
        ref = f"chase:{client}"
        cur = conn.execute("SELECT id FROM follow_ups WHERE ref=? AND state='open'", (ref,)).fetchone()
        if cur is not None:
            conn.execute("UPDATE follow_ups SET what=? WHERE id=?", (what, cur["id"]))
            refreshed.append(cur["id"])
            continue
        tid = rows[0]["task_id"]
        idx = conn.execute("SELECT COALESCE(MAX(idx), -1) + 1 FROM follow_ups WHERE task_id=?", (tid,)).fetchone()[0]
        fid = uuid.uuid4().hex[:12]
        conn.execute("INSERT INTO follow_ups(id, task_id, idx, who, what, state, created_at, client, ref) "
                     "VALUES (?,?,?,'Ben',?,'open',?,?,?)", (fid, tid, idx, what, now_ts, client, ref))
        opened.append(fid)
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", (CHASE_WEEK_KEY, week))
    conn.commit()
    return {"opened": opened, "refreshed": refreshed, "closed": closed}


def chase_owed(conn: sqlite3.Connection, now_ts: int) -> list[str]:
    """Minder 'chase': waiting-on rows past their chase date, as '<id> <who>'."""
    return [f"{w['id']} {w['who']}" for w in waiting(conn, now_ts) if w["due"]]


def owed(conn: sqlite3.Connection, now_ts: int | None = None, who: str | None = None) -> list[dict[str, Any]]:
    """Everything owed, master's first, then Ben's. `who` filters."""
    from . import store
    now_ts = store.now() if now_ts is None else now_ts
    out = items(store.minder_owed(conn, now_ts)) + ben_items(conn)
    return [i for i in out if who is None or i["who"] == who]


def counts(found: list[dict[str, Any]]) -> dict[str, int]:
    out: dict[str, int] = {}
    for i in found:
        out[i["who"]] = out.get(i["who"], 0) + 1
    return out


def main(argv: list[str] | None = None) -> int:
    import argparse
    import json
    from .db import connect
    p = argparse.ArgumentParser(prog="python -m coord_mcp.owed", description="The one owed list.")
    p.add_argument("--who", choices=("master", "ben"))
    p.add_argument("--json", action="store_true")
    p.add_argument("--waiting", action="store_true", help="loose ends on outside people, with chase dates")
    a = p.parse_args(argv)
    conn = connect()
    try:
        if a.waiting:
            from .defer import day
            rows = waiting(conn)
            if a.json:
                print(json.dumps(rows, indent=1))
            for w in [] if a.json else rows:
                print(f"{'CHASE' if w['due'] else '     '} {day(w['chase_on'])} {w['id']} {w['who']}: {w['what'][:90]}")
            return 0
        found = owed(conn, who=a.who)
    finally:
        conn.close()
    if a.json:
        print(json.dumps(found, indent=1))
        return 0
    for i in found:
        print(f"{i['who']:<6} {i['kind']:<12} {i['ref']}  -- {i['next_step']}")
    print(f"{len(found)} owed: " + ", ".join(f"{k} {v}" for k, v in counts(found).items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
