"""Failed-but-retryable is a wait, not an end (automation review 2026-11-27, rec 2).

62 tasks had failed with `retryable: true` and nothing would ever try them
again: only VPN failures came back (upkeep.vpn_tick). The real state was
"waiting on X", and no field held X. A row here holds it:

    task_waits(task_id, kind, value, since, released_at, note)

kind is one of
  date      value = epoch seconds; met when that time has passed
  decision  value = a decision id; met once a later decision supersedes or
            cites it (the decision a task is held by already exists)
  follow_up value = a loose end id; met once it is resolved (a Ben ruling)
  task      value = a task id; met once that task is done
  vpn       value = the client; met once its server answers (upkeep)
  email     value = "<sender>" or "<sender>|<subject words>"; met once an
            "Email arrived: task <id>" decision is recorded after the wait
            was set (docs/email-waits.md). Unlike the others, an email wait
            also holds an OPEN task: store.waiting_on lists it, so
            auto-dispatch leaves the task alone until the email lands.

The loop job `wait_until` reopens each failed task whose wait is met, the
same way vpn_watch does: back to open and undelivered for auto-dispatch,
behind one `Wait met:` decision. Nothing changes the failure contract:
agents still return {done, reason, retryable}; the wait is set by the
backfill (which reads the reason) or by hand.

    python -m coord_mcp.waits                        # waits and what is met
    python -m coord_mcp.waits backfill [--yes]       # read reasons of failed-retryable tasks
    python -m coord_mcp.waits set <task> <kind> <value>
    python -m coord_mcp.waits await <task> <sender> [subject words]   # an email wait
    python -m coord_mcp.waits arrived <task> [--msg <outlook id>] [--from <sender>]
    python -m coord_mcp.waits match --sender S --subject S          # open email waits an email meets

Conditional loose ends (rec 9) use the same kinds. "When DEVL is back:
rerun the harness" or "After 4b20aa71ef01 is done: ..." used to sit with
master for good. Each one's trigger is the row in follow_up_triggers (set
by hand) or, failing that, read from its text: a loose end, task or
decision id it names, the client's server (DEVL/VPN/server words, met once
vpn_watch sees it answer), or a date after "after/on/from". The autotask
pass re-checks them every loop: a met trigger makes the loose end an
ordinary client loose end, which it tasks. No trigger: master's, as before.

    python -m coord_mcp.waits triggers [--db]         # conditional loose ends and their triggers
    python -m coord_mcp.waits trigger <loose end> <kind> <value>
"""
from __future__ import annotations

import json
import re
import sqlite3
import sys
import time
from typing import Any

DDL = """
CREATE TABLE IF NOT EXISTS task_waits (
  task_id     TEXT PRIMARY KEY,
  kind        TEXT NOT NULL,
  value       TEXT NOT NULL,
  since       INTEGER NOT NULL,
  released_at INTEGER,
  note        TEXT
)
"""
FU_DDL = """
CREATE TABLE IF NOT EXISTS follow_up_triggers (
  follow_up_id TEXT PRIMARY KEY,
  kind         TEXT NOT NULL,
  value        TEXT NOT NULL,
  since        INTEGER NOT NULL,
  note         TEXT
)
"""
KINDS = ("date", "decision", "follow_up", "task", "vpn", "email")
ARRIVED_PREFIX = "Email arrived:"
DECISION_PREFIX = "Wait met:"
_ID = r"[0-9a-f]{12}"
_DATE = re.compile(r"\b(20\d\d-\d\d-\d\d)\b|\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b")


def ensure(conn: sqlite3.Connection) -> None:
    conn.execute(DDL)
    conn.execute(FU_DDL)


def now() -> int:
    return int(time.time())


def set_wait(conn: sqlite3.Connection, task_id: str, kind: str, value: str, note: str = "",
             t: int | None = None) -> None:
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    ensure(conn)
    if kind == "date":
        value = str(_to_ts(value))
    if kind == "email":
        value = email_value(value)
    conn.execute("INSERT OR REPLACE INTO task_waits(task_id, kind, value, since, released_at, note) "
                 "VALUES (?,?,?,?,NULL,?)", (task_id, kind, value, now() if t is None else t, note[:200]))


def _to_ts(value: str) -> int:
    if re.fullmatch(r"\d{9,}", str(value)):
        return int(value)
    from . import defer
    return defer.parse(value)


def _met(conn: sqlite3.Connection, w: sqlite3.Row, t: int) -> bool:
    k, v = w["kind"], w["value"]
    if k == "date":
        return int(v) <= t
    if k == "decision":
        return conn.execute("SELECT 1 FROM decisions WHERE created_at >= ? AND id <> ? "
                            "AND (supersedes = ? OR instr(statement, ?) > 0) LIMIT 1",
                            (w["since"], v, v, v)).fetchone() is not None
    if k == "follow_up":
        return conn.execute("SELECT 1 FROM follow_ups WHERE id=? AND state <> 'open'", (v,)).fetchone() is not None
    if k == "task":
        return conn.execute("SELECT 1 FROM tasks WHERE id=? AND state='done'", (v,)).fetchone() is not None
    if k == "vpn":
        from . import upkeep
        return bool(upkeep.vpn_answered_since(conn, v, w["since"]))
    if k == "email":
        return conn.execute("SELECT 1 FROM decisions WHERE created_at >= ? AND statement LIKE ? LIMIT 1",
                            (w["since"], f"{ARRIVED_PREFIX} task {w['task_id']}%")).fetchone() is not None
    return False


def open_waits(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Waits on tasks that are still failed and not yet released."""
    ensure(conn)
    return conn.execute("SELECT w.* FROM task_waits w JOIN tasks t ON t.id = w.task_id "
                        "WHERE w.released_at IS NULL AND t.state='failed' ORDER BY w.since").fetchall()


def met(conn: sqlite3.Connection, t: int | None = None) -> list[dict[str, Any]]:
    """Open waits whose condition holds now."""
    t = now() if t is None else t
    return [dict(w) for w in open_waits(conn) if _met(conn, w, t)]


def waiting_ids(conn: sqlite3.Connection) -> set[str]:
    """Failed tasks with an open wait: the minder leaves them off 'failed'."""
    return {w["task_id"] for w in open_waits(conn)}


# ------------------------------------------------------------ email waits

def email_value(value: str) -> str:
    """'<sender>' or '<sender>|<subject words>', trimmed and lower-cased."""
    sender, _, words = (value or "").partition("|")
    sender, words = sender.strip().casefold(), " ".join(words.split()).casefold()
    if not sender:
        raise ValueError("an email wait needs a sender (a name or an address)")
    return f"{sender}|{words}" if words else sender


def email_parts(value: str) -> tuple[str, str]:
    sender, _, words = value.partition("|")
    return sender, words


def _email_waits(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Unreleased email waits on tasks still open or failed."""
    ensure(conn)
    return conn.execute("SELECT w.*, t.state, t.assigned_to FROM task_waits w JOIN tasks t ON t.id = w.task_id "
                        "WHERE w.kind='email' AND w.released_at IS NULL AND t.state IN ('open','failed') "
                        "ORDER BY w.since").fetchall()


def _blocker(w: sqlite3.Row) -> dict[str, Any]:
    """An email wait shaped like store_followups._dep, so every waiting_on
    and task_deps reader shows it."""
    sender, words = email_parts(w["value"])
    return {"id": f"email:{sender}", "title": f"email from {sender}" + (f" ({words!r})" if words else ""),
            "state": "waiting", "kind": "email", "client": "—", "note": w["note"], "cleared_at": None}


def email_holds(conn: sqlite3.Connection, t: int | None = None) -> dict[str, dict[str, Any]]:
    """Open tasks held by an email wait not yet met, to their blocker."""
    t = now() if t is None else t
    return {w["task_id"]: _blocker(w) for w in _email_waits(conn) if w["state"] == "open" and not _met(conn, w, t)}


def email_blocker(conn: sqlite3.Connection, task_id: str, t: int | None = None) -> dict[str, Any] | None:
    """The task's unreleased email wait as a blocker with `met`, or None."""
    for w in _email_waits(conn):
        if w["task_id"] == task_id:
            return {**_blocker(w), "met": _met(conn, w, now() if t is None else t)}
    return None


def match_email(conn: sqlite3.Connection, sender: str, subject: str, t: int | None = None) -> list[dict[str, Any]]:
    """Open email waits this email meets: the wait's sender appears in the
    email's sender (name or address) and every wait word in the subject."""
    t = now() if t is None else t
    who, subj = (sender or "").casefold(), " ".join((subject or "").split()).casefold()
    out = []
    for w in _email_waits(conn):
        s, words = email_parts(w["value"])
        if s in who and all(x in subj for x in words.split()) and not _met(conn, w, t):
            out.append({"task_id": w["task_id"], "client": w["assigned_to"] or "", "sender": s, "words": words})
    return out


def arrived(conn: sqlite3.Connection, task_id: str, msg: str = "", sender: str = "",
            by: str = "master") -> dict[str, Any]:
    """Record that the email a task waits on has landed: the decision that
    meets its email wait. An open task goes out on the next dispatch pass; a
    failed one is reopened by release()."""
    from .store import record_decision
    ensure(conn)
    w = conn.execute("SELECT value FROM task_waits WHERE task_id=? AND kind='email' AND released_at IS NULL",
                     (task_id,)).fetchone()
    if w is None:
        raise ValueError(f"task {task_id} has no open email wait")
    s = sender or email_parts(w["value"])[0]
    st = f"{ARRIVED_PREFIX} task {task_id} - email from {s}" + (f"; msg {msg}" if msg else "")
    return record_decision(conn, st[:500], because=f"the email it waited on landed ({by})", task_id=task_id)


def remove_email(conn: sqlite3.Connection, task_id: str) -> dict[str, Any]:
    """Drop a task's email wait (the Order card's Remove)."""
    ensure(conn)
    n = conn.execute("DELETE FROM task_waits WHERE task_id=? AND kind='email'", (task_id,)).rowcount
    if not n:
        raise ValueError(f"task {task_id} has no email wait")
    return {"ok": True, "removed": n}


def email_chase(conn: sqlite3.Connection, now_ts: int | None = None) -> list[dict[str, Any]]:
    """Email waits as owed.waiting() rows: who = the sender, chased CHASE_DAYS
    business days after the wait was set."""
    from . import defer
    from .owed import CHASE_DAYS
    now_ts = now() if now_ts is None else now_ts
    out = []
    for w in _email_waits(conn):
        if _met(conn, w, now_ts):
            continue
        sender, words = email_parts(w["value"])
        chase = defer.business_days_out(CHASE_DAYS, w["since"], conn)
        out.append({"id": w["task_id"], "task_id": w["task_id"], "who": sender,
                    "what": f"email{' ' + repr(words) if words else ''}: task {w['task_id']} waits on it",
                    "chase_on": chase, "due": chase <= now_ts})
    return out


def release(conn: sqlite3.Connection, t: int | None = None) -> list[str]:
    """Reopen every failed task whose wait is met. Returns their ids. An open
    task's met email wait is only stamped released: it was never failed."""
    from . import sessions
    from .store import record_decision
    t = now() if t is None else t
    sessions.ensure_dispatch(conn)  # the dispatch columns the reopen clears
    with conn:
        for w in _email_waits(conn):
            if w["state"] == "open" and _met(conn, w, t):
                conn.execute("UPDATE task_waits SET released_at=? WHERE task_id=?", (t, w["task_id"]))
    out = []
    for w in met(conn, t):
        with conn:
            n = conn.execute("UPDATE tasks SET state='open', result=NULL, result_version=NULL, completed_at=NULL, "
                             "picked_up_at=NULL, dispatched_at=NULL, dispatch_status=NULL, dispatch_session=NULL, "
                             "reopened_at=? WHERE id=? AND state='failed'", (t, w["task_id"])).rowcount
            conn.execute("UPDATE task_waits SET released_at=? WHERE task_id=?", (t, w["task_id"]))
            if n:
                record_decision(conn, f"{DECISION_PREFIX} {w['kind']} {w['value']}; reopened failed task "
                                      f"{w['task_id']} for auto-dispatch",
                                because="failed retryable, waiting on this (waits.py; master may override)",
                                task_id=w["task_id"])
                out.append(w["task_id"])
    return out


# ------------------------------------------------------------ loose-end triggers (rec 9)

_ENV = re.compile(r"\b(once|when|after|until)\b[^.:;]{0,30}\b(vpn|devl|server)\b", re.I)
_AFTER_DATE = re.compile(r"\b(after|on|from|once|starting)\s+(?:the\s+)?(20\d\d-\d\d-\d\d|\d{1,2}/\d{1,2}(?:/\d{2,4})?)\b",
                         re.I)


_JOINED = re.compile(r"\b(and|or)\b", re.I)


def _clause(what: str) -> str:
    for sep in (":", ",", "."):
        if sep in what:
            return what.split(sep, 1)[0]
    return what


def set_trigger(conn: sqlite3.Connection, follow_up_id: str, kind: str, value: str, note: str = "",
                t: int | None = None) -> None:
    if kind not in KINDS or kind == "email":
        raise ValueError(f"kind must be one of {', '.join(k for k in KINDS if k != 'email')}")
    ensure(conn)
    if kind == "date":
        value = str(_to_ts(value))
    conn.execute("INSERT OR REPLACE INTO follow_up_triggers(follow_up_id, kind, value, since, note) "
                 "VALUES (?,?,?,?,?)", (follow_up_id, kind, value, now() if t is None else t, note[:200]))


def guess_trigger(conn: sqlite3.Connection, what: str, client: str, task_id: str = "") -> tuple[str, str] | None:
    """The trigger a conditional loose end's condition names, or None. Only
    the condition clause is read (up to the first ':', else ',' or '.'), and
    a clause joining conditions with and/or gets none: one checkable thing
    or master keeps it."""
    what = _clause(what or "")
    if _JOINED.search(what):
        return None
    ids = [i for i in dict.fromkeys(re.findall(rf"\b({_ID})\b", what)) if i != task_id]
    for i in ids:
        if conn.execute("SELECT 1 FROM follow_ups WHERE id=?", (i,)).fetchone():
            return "follow_up", i
        if conn.execute("SELECT 1 FROM tasks WHERE id=?", (i,)).fetchone():
            return "task", i
        if conn.execute("SELECT 1 FROM decisions WHERE id=?", (i,)).fetchone():
            return "decision", i
    if _ENV.search(what) and client:
        return "vpn", client
    m = _AFTER_DATE.search(what)
    if m:
        try:
            return "date", str(_to_ts(m.group(2)))
        except (ValueError, TypeError):
            return None
    return None


def trigger(conn: sqlite3.Connection, fu: Any, client: str = "") -> dict[str, Any] | None:
    """{kind, value, since, set} for a loose end (a row with id, task_id,
    what, created_at): the stored trigger, else the one its text names."""
    try:  # no ensure() here: it runs per loose end in the autotask pass
        r = conn.execute("SELECT kind, value, since FROM follow_up_triggers WHERE follow_up_id=?",
                         (fu["id"],)).fetchone()
    except sqlite3.OperationalError:  # table not made yet: nothing set by hand
        r = None
    if r is not None:
        return {"kind": r["kind"], "value": r["value"], "since": r["since"], "set": True}
    g = guess_trigger(conn, fu["what"], client, fu["task_id"])
    return None if g is None else {"kind": g[0], "value": g[1], "since": fu["created_at"] or 0, "set": False}


def trigger_met(conn: sqlite3.Connection, trig: dict[str, Any] | None, t: int | None = None) -> bool:
    return trig is not None and _met(conn, trig, now() if t is None else t)


# ------------------------------------------------------------ backfill

def _guess(conn: sqlite3.Connection, reason: str, client: str, task_id: str = "") -> tuple[str, str] | None:
    """A wait read from a failure reason, or None when the text names nothing
    the board can check. Of the ids it names (never the task's own), the
    first match wins in this order: an open loose end, an unfinished task,
    a decision, a finished task. Then VPN, then a date."""
    ids = [i for i in dict.fromkeys(re.findall(rf"\b({_ID})\b", reason)) if i != task_id]
    found: dict[str, str] = {}
    for i in ids:
        f = conn.execute("SELECT state FROM follow_ups WHERE id=?", (i,)).fetchone()
        if f is not None:
            found.setdefault("follow_up" if f[0] == "open" else "x", i)
            continue
        t = conn.execute("SELECT state FROM tasks WHERE id=?", (i,)).fetchone()
        if t is not None:
            found.setdefault("task_done" if t[0] == "done" else "task", i)
            continue
        if conn.execute("SELECT 1 FROM decisions WHERE id=?", (i,)).fetchone():
            found.setdefault("decision", i)
    for kind in ("follow_up", "task", "decision", "task_done"):
        if kind in found:
            return kind.replace("_done", ""), found[kind]
    from . import upkeep
    if upkeep.VPN_REASON.search(reason):
        return "vpn", client
    m = _DATE.search(reason)
    if m:
        try:
            return "date", str(_to_ts(m.group(0)))
        except (ValueError, TypeError):
            return None
    return None


def candidates(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Failed tasks that said retryable, have no wait, no later child task
    and no decision since they failed: the backlog the review counted (62)."""
    ensure(conn)
    out = []
    for r in conn.execute(
            """SELECT t.id, t.assigned_to, t.result, t.completed_at FROM tasks t
               WHERE t.state='failed'
                 AND NOT EXISTS (SELECT 1 FROM task_waits w WHERE w.task_id = t.id)
                 AND NOT EXISTS (SELECT 1 FROM tasks c WHERE c.parent_id = t.id AND c.created_at >= t.completed_at)
               ORDER BY t.completed_at"""):
        try:
            res = json.loads(r["result"] or "{}")
        except ValueError:
            continue
        if res.get("done") is False and res.get("retryable") is True:
            out.append({"task_id": r["id"], "client": r["assigned_to"] or "", "since": r["completed_at"] or 0,
                        "reason": str(res.get("reason") or "")})
    return out


def backfill(conn: sqlite3.Connection, apply: bool = False, t: int | None = None) -> dict[str, list[dict[str, Any]]]:
    """Give each candidate the wait its reason names. VPN failures are left
    to vpn_watch (it already reopens them). The rest have no checkable
    trigger and are returned as `unread` for master to set by hand."""
    t = now() if t is None else t
    found: list[dict[str, Any]] = []
    unread: list[dict[str, Any]] = []
    for c in candidates(conn):
        g = _guess(conn, c["reason"], c["client"], c["task_id"])
        if g is None:
            unread.append(c)
            continue
        if g[0] == "vpn":
            continue
        f = {**c, "kind": g[0], "value": g[1]}
        f["met_now"] = _met(conn, {**f, "since": c["since"]}, t)
        found.append(f)
    if apply:
        with conn:
            for f in found:
                set_wait(conn, f["task_id"], f["kind"], f["value"], note="backfill: " + f["reason"], t=f["since"])
    return {"set": found, "unread": unread}


def main(argv: list[str] | None = None) -> int:
    import argparse
    from .db import connect
    p = argparse.ArgumentParser(prog="python -m coord_mcp.waits", description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd")
    b = sub.add_parser("backfill")
    b.add_argument("--yes", action="store_true")
    b.add_argument("--db")
    s = sub.add_parser("set")
    s.add_argument("task")
    s.add_argument("kind", choices=KINDS)
    s.add_argument("value")
    aw = sub.add_parser("await", help="hold a task until an email from <sender> lands")
    aw.add_argument("task")
    aw.add_argument("sender")
    aw.add_argument("words", nargs="*", help="words the subject must contain")
    ar = sub.add_parser("arrived", help="the awaited email landed: release the task")
    ar.add_argument("task")
    ar.add_argument("--msg", default="")
    ar.add_argument("--from", dest="sender", default="")
    mt = sub.add_parser("match", help="open email waits an email meets")
    mt.add_argument("--sender", default="")
    mt.add_argument("--subject", default="")
    tr = sub.add_parser("triggers")
    tr.add_argument("--db")
    ts = sub.add_parser("trigger")
    ts.add_argument("follow_up")
    ts.add_argument("kind", choices=KINDS)
    ts.add_argument("value")
    a = p.parse_args(argv)
    conn = connect(getattr(a, "db", None))
    try:
        if a.cmd == "set":
            set_wait(conn, a.task, a.kind, a.value, note="by hand")
            conn.commit()
            print(f"{a.task} waits on {a.kind} {a.value}")
        elif a.cmd == "await":
            if conn.execute("SELECT 1 FROM tasks WHERE id=?", (a.task,)).fetchone() is None:
                raise SystemExit(f"error: no task {a.task!r}")
            set_wait(conn, a.task, "email", a.sender + "|" + " ".join(a.words), note="by hand")
            conn.commit()
            print(f"{a.task} waits on an email from {a.sender}" + (f" ({' '.join(a.words)})" if a.words else ""))
        elif a.cmd == "arrived":
            try:
                d = arrived(conn, a.task, a.msg, a.sender)
            except ValueError as e:
                raise SystemExit(f"error: {e}")
            conn.commit()
            print(f"{a.task}: email arrived (decision {d['decision_id']}); it goes out on the next dispatch pass")
        elif a.cmd == "match":
            for m in match_email(conn, a.sender, a.subject):
                print(f"awaited task {m['task_id']} {m['client']} (from {m['sender']}"
                      + (f", subject {m['words']!r}" if m["words"] else "") + ")")
        elif a.cmd == "trigger":
            set_trigger(conn, a.follow_up, a.kind, a.value, note="by hand")
            conn.commit()
            print(f"loose end {a.follow_up} triggers on {a.kind} {a.value}")
        elif a.cmd == "triggers":
            from . import autotask
            rows = autotask.conditional(conn)
            for r in rows:
                tg = r["trigger"]
                st = "no trigger" if tg is None else (("MET " if r["met"] else "wait ") + f"{tg['kind']} {tg['value']}"
                                                       + ("" if tg["set"] else " (read)"))
                print(f"{r['id']} {r['client']:<9} {st:<34} {r['what'][:70]}")
            print(f"{len(rows)} conditional loose end(s): {sum(r['trigger'] is not None for r in rows)} with a trigger, "
                  f"{sum(r['met'] for r in rows)} met")
        elif a.cmd == "backfill":
            r = backfill(conn, apply=a.yes)
            for f in r["set"]:
                print(f"{'SET ' if a.yes else 'would set'} {f['task_id']} {f['client']}: {f['kind']} {f['value']}  "
                      f"{'(met now) ' if f['met_now'] else ''}({f['reason'][:80]})")
            for u in r["unread"]:
                print(f"no trigger {u['task_id']} {u['client']}: {u['reason'][:100]}")
            print(f"{len(r['set'])} wait(s) {'set' if a.yes else 'to set'}, {len(r['unread'])} with no trigger "
                  "(set by hand: waits set <task> date|decision|task <value>)")
        else:
            m = {w["task_id"] for w in met(conn)}
            for w in open_waits(conn):
                print(f"{'MET ' if w['task_id'] in m else '    '}{w['task_id']} {w['kind']} {w['value']}")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
