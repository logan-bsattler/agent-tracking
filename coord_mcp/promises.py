"""Hold or date (Ben, 2026-12-10): the glue between a client email and the
date promised in reply (docs/promises.md).

Ben's rule: if the real answer can go out within one business day, hold the
reply and send it when the work is done. Otherwise send a short dated reply
within 4 business hours and keep the date. This module does the parts the
board can do on its own:

1. `suggest` picks the date to promise (CLI below): the kind's default in
   working days, plus one per QUEUE_PER_DAY open tasks the client already
   has, plus one for a VPN client.
2. `record_drafted`: a dated holding draft_reply (spec `promise_date`, and
   `promise_task` for the work, else its parent) that has been drafted to
   Outlook gets a commitment, to the sender, linked to the work task, due on
   the promised date. Source ref `promise:<draft id>`, so once only.
3. A task under a live commitment dispatches at high priority (priority.of).
4. `open_redates`: one working day before a promise's due date with the work
   not done, a loose end on the client asks for a re-date draft_reply, so a
   new-date note goes out before the old date passes. Ref
   `redate:<commitment>:<due_at>`, so a re-dated promise can get another.
   The work finishing closes it.
5. `held_unsent`: a held reply (spec `hold`, or waiting on another task)
   still not written by the end of the business day the email came in on is
   owed: the minder lists it as "send a dated reply".

Nothing here sends mail or adds a field to a result contract: the spec keys
are new and optional.

    python -m coord_mcp.promise_date <client> <estimate|investigation|design> [--from ISO] [--json]
"""

from __future__ import annotations

import json
import sqlite3
import sys
import uuid
from datetime import date, datetime, time as dtime
from email.utils import parseaddr
from typing import Any

# Working days to the real answer, by what the work is (Ben, 2026-12-10:
# investigation 2, estimate 3; design is a master default, Ben may override).
DEFAULT_DAYS = {"investigation": 2, "estimate": 3, "design": 5}
QUEUE_PER_DAY = 4                     # open tasks ahead of it that cost one more working day
VPN_CLIENTS = ("Moog", "Royal", "Cascade")  # server work over VPN: one more working day
EOB_HOUR = 17                         # end of the business day, local
REDATE_WORKING_DAYS = 1               # the re-date note is owed this far ahead of the date


def _tz():
    from .commitments import _tz as ctz
    return ctz()


def _spec(raw: Any) -> dict[str, Any]:
    try:
        s = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return s if isinstance(s, dict) else {}


# ------------------------------------------------------------ 1. the date


def queue_depth(conn: sqlite3.Connection, client: str) -> int:
    """Open tasks for the client that are not low priority: the work ahead."""
    from . import priority
    ids = [r["id"] for r in conn.execute(
        "SELECT id FROM tasks WHERE state='open' AND assigned_to = ? COLLATE NOCASE", (client,))]
    rank = priority.ranks(conn, ids)
    return sum(1 for t in ids if rank[t] < priority.RANK["low"])


def suggest(conn: sqlite3.Connection, client: str, kind: str, now_ts: int | None = None) -> dict[str, Any]:
    """The date to promise: {date, days, base, queue, queue_days, vpn_days}."""
    from .db import now
    from .defer import _add_business
    if kind not in DEFAULT_DAYS:
        raise ValueError(f"kind must be one of {', '.join(DEFAULT_DAYS)}, not {kind!r}")
    t = now() if now_ts is None else now_ts
    base = DEFAULT_DAYS[kind]
    depth = queue_depth(conn, client)
    queue_days = depth // QUEUE_PER_DAY
    vpn_days = 1 if client.casefold() in {c.casefold() for c in VPN_CLIENTS} else 0
    days = base + queue_days + vpn_days
    today = datetime.fromtimestamp(t, _tz()).date()
    when = _add_business(today, days, conn)
    return {"client": client, "kind": kind, "date": when.isoformat(), "weekday": when.strftime("%A"),
            "days": days, "base": base, "queue": depth, "queue_days": queue_days, "vpn_days": vpn_days}


# ------------------------------------------------------------ 2. the commitment


def _drafted(conn: sqlite3.Connection) -> set[str]:
    from .store_deliverables import outlook_marks
    return {k for k, m in outlook_marks(conn).items() if m["mark"] in ("drafted", "sent")}


def record_drafted(conn: sqlite3.Connection, now_ts: int | None = None) -> list[str]:
    """A commitment for each dated holding reply now in Outlook Drafts.
    Returns the new commitment ids."""
    from . import commitments
    from .db import ensure_commitments
    ensure_commitments(conn)
    rows = conn.execute("SELECT id, title, parent_id, assigned_to, spec, result FROM tasks "
                        "WHERE kind='draft_reply' AND state='done' AND spec LIKE '%promise_date%'").fetchall()
    if not rows:
        return []
    done = {r["source_ref"] for r in conn.execute(
        "SELECT source_ref FROM commitments WHERE source_ref LIKE 'promise:%'")}
    drafted = _drafted(conn)
    out = []
    for r in rows:
        ref = f"promise:{r['id']}"
        spec = _spec(r["spec"])
        if ref in done or r["id"] not in drafted or not spec.get("promise_date"):
            continue
        work = spec.get("promise_task") or r["parent_id"]
        if not work:
            continue
        res = _spec(r["result"])
        sender = (res.get("reply_from") or spec.get("reply_from") or "").strip()
        to = (res.get("to") or [None])[0]
        who = sender or to or "client"
        email = parseaddr(sender)[1] or (parseaddr(to)[1] if to else "") or None
        wt = conn.execute("SELECT title FROM tasks WHERE id=?", (work,)).fetchone()
        # The work task's id keeps two promises on one thread apart (add refuses a duplicate what).
        what = f"Answer to {res.get('subject') or r['title']} (task {work}: {wt['title'] if wt else ''})"
        try:
            c = commitments.add(conn, r["assigned_to"] or "internal", (parseaddr(who)[0] or who)[:200],
                                what[:commitments.WHAT_MAX], str(spec["promise_date"]),
                                said_at=now_ts, to_email=email, source="email", source_ref=ref,
                                task_id=work, now_ts=now_ts)
        except ValueError:
            continue  # a bad link or the same promise already live: nothing to add
        out.append(c["id"])
    return out


# ------------------------------------------------------------ 4. the re-date note


def open_redates(conn: sqlite3.Connection, now_ts: int, tz: Any = None) -> list[str]:
    """A loose end on the client for each promise coming due with its work
    not done; the work done closes an open one. Returns new loose end ids."""
    from . import commitments, store
    from .db import ensure_commitments
    ensure_commitments(conn)
    horizon = commitments.working_days_after(now_ts, REDATE_WORKING_DAYS, tz)
    opened = []
    for c in conn.execute("""SELECT c.*, t.state task_state, d.id draft_id, d.assigned_to client_key
                             FROM commitments c JOIN tasks t ON t.id = c.task_id
                             LEFT JOIN tasks d ON 'promise:' || d.id = c.source_ref
                             WHERE c.source_ref LIKE 'promise:%' AND c.state IN ('open','slipped')
                               AND c.due_at IS NOT NULL""").fetchall():
        if c["task_state"] == "done" or c["due_at"] > horizon:
            continue
        ref = f"redate:{c['id']}:{c['due_at']}"
        if conn.execute("SELECT 1 FROM follow_ups WHERE ref=?", (ref,)).fetchone():
            continue
        hang = c["draft_id"] or c["task_id"]
        who = c["client_key"] or c["client"]
        when = datetime.fromtimestamp(c["due_at"], commitments._tz(tz)).strftime("%a %Y-%m-%d")
        what = (f"Re-date note: we promised {c['to_who']} {when} and task {c['task_id']} is not done. "
                f"draft_reply (Reply all) with a new date before then, then re-date commitment {c['id']}")[:300]
        idx = conn.execute("SELECT COALESCE(MAX(idx), -1) + 1 FROM follow_ups WHERE task_id=?",
                           (hang,)).fetchone()[0]
        fid = uuid.uuid4().hex[:12]
        conn.execute("INSERT INTO follow_ups(id, task_id, idx, who, what, state, created_at, client, due_at, ref) "
                     "VALUES (?,?,?,?,?,'open',?,?,?,?)",
                     (fid, hang, idx, who, what, now_ts, c["client"], c["due_at"], ref))
        opened.append(fid)
    # The work landed: an open re-date note is not needed.
    for f in conn.execute("""SELECT f.id, c.task_id FROM follow_ups f
                             JOIN commitments c ON f.ref LIKE 'redate:' || c.id || ':%'
                             JOIN tasks t ON t.id = c.task_id
                             WHERE f.state='open' AND f.ref LIKE 'redate:%' AND t.state='done'""").fetchall():
        d = store.record_decision(conn, f"Re-date note {f['id']} not needed: task {f['task_id']} is done",
                                  "the real answer can go out instead (hold or date, Ben 2026-12-10)",
                                  task_id=f["task_id"])
        store.resolve_follow_up(conn, f["id"], decision_id=d["decision_id"])
    return opened


# ------------------------------------------------------------ 5. held, not drafted


def eob_after(ts: int, conn: sqlite3.Connection | None = None) -> int:
    """End of the business day an email sent at `ts` counts against: its own
    day at EOB_HOUR when that is a business day and it came before then, else
    the next business day's."""
    from .defer import _add_business, holidays
    z = _tz()
    d = datetime.fromtimestamp(ts, z)
    day: date = d.date()
    if day.weekday() >= 5 or day in holidays(conn) or d.hour >= EOB_HOUR:
        day = _add_business(day, 1, conn)
    return int(datetime.combine(day, dtime(EOB_HOUR), tzinfo=z).timestamp())


def held_unsent(conn: sqlite3.Connection, now_ts: int) -> list[str]:
    """Held replies (spec `hold`, or waiting on another open task) not yet
    written by the end of the business day their email came in on, with no
    dated reply beside them. The minder's "send a dated reply"."""
    from .store_deliverables import _client_since
    rows = conn.execute("SELECT id, parent_id, spec, created_at FROM tasks "
                        "WHERE kind='draft_reply' AND state='open' ORDER BY created_at").fetchall()
    if not rows:
        return []
    dated_parents = set()
    dated_threads = set()
    for r in conn.execute("SELECT parent_id, spec FROM tasks WHERE kind='draft_reply' "
                          "AND state != 'failed' AND spec LIKE '%promise_date%'"):
        s = _spec(r["spec"])
        for k in (r["parent_id"], s.get("promise_task")):
            if k:
                dated_parents.add(k)
        if s.get("reply_from") and s.get("reply_date"):
            dated_threads.add((s["reply_from"], s["reply_date"]))
    from .db import ensure_deps
    ensure_deps(conn)
    out = []
    for r in rows:
        s = _spec(r["spec"])
        if s.get("promise_date"):
            continue  # this one is the dated reply
        held = bool(s.get("hold")) or conn.execute(
            "SELECT 1 FROM task_deps d JOIN tasks t ON t.id = d.blocked_by "
            "WHERE d.task_id=? AND t.state='open' AND d.cleared_at IS NULL LIMIT 1", (r["id"],)).fetchone() is not None
        if not held:
            continue
        if r["parent_id"] in dated_parents or (s.get("reply_from"), s.get("reply_date")) in dated_threads:
            continue
        since, _ = _client_since(conn, r["id"], s.get("reply_date"))
        if now_ts >= eob_after(since, conn):
            out.append(r["id"])
    return out


# ------------------------------------------------------------ CLI


def main(argv: list[str] | None = None) -> int:
    import argparse
    from .db import connect
    p = argparse.ArgumentParser(prog="python -m coord_mcp.promise_date",
                                description="The date to promise in a dated holding reply (hold or date).")
    p.add_argument("client")
    p.add_argument("kind", choices=tuple(DEFAULT_DAYS))
    p.add_argument("--from", dest="start", help="count from this ISO date or time (default now)")
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    from .commitments import _epoch
    conn = connect()
    try:
        s = suggest(conn, a.client, a.kind, _epoch(a.start) if a.start else None)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    finally:
        conn.close()
    if a.json:
        print(json.dumps(s, indent=2))
        return 0
    parts = [f"{s['base']} for an {s['kind']}" if s["kind"][0] in "aeiou" else f"{s['base']} for a {s['kind']}"]
    if s["queue_days"]:
        parts.append(f"{s['queue_days']} for {s['queue']} open tasks")
    if s["vpn_days"]:
        parts.append("1 for VPN")
    print(f"{s['date']} ({s['weekday']}): {s['days']} working days = {' + '.join(parts)}")
    print(f'Spec the dated draft_reply with "promise_date": "{s["date"]}", "promise_task": "<work task id>"')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
