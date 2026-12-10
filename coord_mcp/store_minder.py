"""The master-minder: what the master owes, held tasks, and the minder prompt. Re-exported by store."""

from __future__ import annotations

from . import config
import json
import os
import re
import sqlite3
from typing import Any
from . import store as _store
from .store import (  # noqa: F401  (defined before store imports this module)
    client_keys,
    client_last_seen,
    savepoint,
    stalled_tasks,
)
from .store_followups import (  # noqa: F401
    waiting_on,
)
from .store_prompts import (  # noqa: F401
    OPERATOR_ACTIONS,
    _enqueue,
    feed_outlook,
    outlook_live,
    parked_tasks,
    queued_operator_prompts,
)


# ------------------------------------------------------------------ minder
#
# Master only acts when a prompt reaches it, and the board fills with work it
# owes while no prompt comes: a park whose re-dispatch it forgot, a task it
# created and never delivered, a result nobody has read yet, a client
# loose end nobody tasked, an intent nobody triaged. The minder runs inside the
# dashboard's ingest pass and, when any of those has sat past its threshold,
# queues one "Minder HH:MM" prompt through the operator queue. It is a wake-up
# with ids in it, not a routine: the mod submits it only when master is idle,
# so it never interrupts a turn, and it is built here from rows, never from a
# request.


def _env_minutes(name: str, default: int) -> int:
    """Minutes from COORD_MINDER_<name>, else the default."""
    try:
        return int(os.environ.get(f"COORD_MINDER_{name}", default))
    except ValueError:
        return default


MINDER_ENABLED = os.environ.get("COORD_MINDER", "on").strip().lower() not in ("off", "0", "false", "no")
MINDER_PARKED = _env_minutes("PARKED", 10)            # parked, awaiting re-dispatch
MINDER_UNDELIVERED = _env_minutes("UNDELIVERED", 15)  # open, never picked up, never parked
MINDER_STALLED = _env_minutes("STALLED", 20)          # picked up, client session silent since
MINDER_UNREAD = _env_minutes("UNREAD", 3)             # done or failed, no lead read since: the wake-up
MINDER_LOOSE = _env_minutes("LOOSE", 30)              # open client follow-up with no child task still going
MINDER_FAILED = _env_minutes("FAILED", 30)            # failed, no decision since
MINDER_INTENTS = _env_minutes("INTENTS", 15)          # open intent
MINDER_HOLD = _env_minutes("HOLD", 7 * 24 * 60)       # undelivered with a decision this recent is held
MINDER_EVERY = _env_minutes("EVERY", 60)              # same owed list again: at most one per this, doubling
MINDER_MAX = _env_minutes("MAX", 4 * 60)              # ...per identical repeat, up to this
MINDER_SOON = _env_minutes("SOON", 15)                # owed list changed: this after master took the last
MINDER_IDS = 5                                        # ids listed per condition; the rest is a count


# Decisions that are bookkeeping, not a hold, even on an undelivered task: the
# workflow engine recording the task it created (and the reply it drafted past
# a hold), and a hold turned into a working default ("Holds become working
# defaults": the work goes out now; only its outward steps wait, and
# holds.pending_gate enforces that, not dispatch). LIKE is case-insensitive.
from .policy import NOT_HOLD as NOT_HOLD_PREFIXES  # noqa: E402 - one list: policy.RULES


_DISPATCH_STMT = re.compile(r"^\s*(desk:\s*)?(dispatch|re-?dispatch|send)\b", re.I)


def hold_lifted(conn: sqlite3.Connection, decision_id: str, statement: str | None) -> bool:
    """The newest decision on an undelivered task does not hold it: it says
    the hold is lifted or released, or to dispatch the task, or it was
    superseded or lifted by a later decision citing it (holds.hold_live)."""
    from . import holds
    s = statement or ""
    if holds._LIFT.search(s) or _DISPATCH_STMT.search(s) or not holds.hold_live(conn, decision_id):
        return True
    # A ruling that supersedes the hold ("Ben ruled: go ahead") lifts it,
    # unless it restates a hold of its own.
    r = conn.execute("SELECT supersedes FROM decisions WHERE id=?", (decision_id,)).fetchone()
    return bool(r and r["supersedes"]) and not holds.is_hold(s)


def held_tasks(conn: sqlite3.Connection, now_ts: int) -> dict[str, dict[str, Any]]:
    """Undelivered open tasks master is keeping back on purpose: task id -> its
    newest decision.

    A decision on an undelivered task within MINDER_HOLD is a hold (waiting on
    a refresh, an access grant, the task ahead of it). A week, not hours:
    holds wait on people outside the board, and a 12 h window had master
    restating the same hold, and asking Ben, every day.

    A hold lapses early once its client has gone free after it: active since
    the decision, then quiet for MINDER_UNDELIVERED with nothing running or
    parked. Many holds are "after X finishes" or "once the client has
    cleared", and the client that finishes X cannot wake master by itself
    (a self-clear has no turn left to announce in). Restating a hold that
    still stands quiets it until the client next goes free.

    Bookkeeping decisions (NOT_HOLD_PREFIXES) never count: an engine-created
    task is dispatched like master's own.
    """
    from .db import ensure_dispatch
    ensure_dispatch(conn)  # tasks.reopened_at
    busy = {r[0] for r in conn.execute(
        """SELECT DISTINCT t.assigned_to FROM tasks t WHERE t.state='open' AND t.assigned_to IS NOT NULL
             AND (t.picked_up_at IS NOT NULL OR EXISTS (SELECT 1 FROM task_parks p WHERE p.task_id = t.id))""")}
    # Active is any request from the client's folder (a turn that moved no
    # task, such as the self-clear before a review) or a task event.
    seen = client_last_seen(conn, now_ts - MINDER_HOLD * 60)
    for r in conn.execute("SELECT client, MAX(ts) FROM task_events WHERE client IS NOT NULL AND ts > ? "
                          "GROUP BY client", (now_ts - MINDER_HOLD * 60,)):
        seen[r[0].casefold()] = max(seen.get(r[0].casefold(), 0), r[1])
    out = {}
    lift = config.fixed("hold_lift")
    not_holds = " ".join(f"AND d.statement NOT LIKE '{p}%'" for p in NOT_HOLD_PREFIXES)
    for r in conn.execute(
        f"""SELECT t.id task_id, t.assigned_to, d.id, d.statement, MAX(d.created_at) created_at
           FROM tasks t JOIN decisions d ON d.task_id = t.id
           WHERE t.state='open' AND t.picked_up_at IS NULL AND d.created_at > ? {not_holds}
             AND d.created_at >= COALESCE(t.reopened_at, 0)
           GROUP BY t.id""", (now_ts - MINDER_HOLD * 60,)):
        if lift and hold_lifted(conn, r["id"], r["statement"]):
            continue  # the lifting decision makes it dispatchable at once (switch hold_lift)
        last = seen.get((r["assigned_to"] or "").casefold())
        free = (r["assigned_to"] not in busy and last is not None
                and r["created_at"] < last <= now_ts - MINDER_UNDELIVERED * 60)
        if not free:
            out[r["task_id"]] = {"id": r["id"], "statement": r["statement"], "created_at": r["created_at"]}
    return out


IN_FLIGHT_DAYS = 2


def in_flight_aged(conn: sqlite3.Connection, now_ts: int) -> list[str]:
    """Open tasks picked up IN_FLIGHT_DAYS ago and running since (not parked),
    with no decision saying they were handed to a server session and none on
    the task since they turned old (automation review rec 6)."""
    old = now_ts - IN_FLIGHT_DAYS * 86400
    out = []
    for r in conn.execute(
            """SELECT t.id, t.picked_up_at, MAX(p.created_at) last_park FROM tasks t
               LEFT JOIN task_parks p ON p.task_id = t.id
               WHERE t.state='open' AND t.picked_up_at IS NOT NULL AND t.picked_up_at <= ?
                 AND NOT EXISTS (SELECT 1 FROM decisions d WHERE d.task_id = t.id
                                 AND (d.created_at >= t.picked_up_at + ? OR
                                      lower(d.statement) LIKE '%handed to%'))
               GROUP BY t.id ORDER BY t.picked_up_at""", (old, IN_FLIGHT_DAYS * 86400)):
        if _store._open_status(r["last_park"], r["picked_up_at"]) == "running":
            out.append(r["id"])
    return out


def handled_results(conn: sqlite3.Connection) -> list[str]:
    """Done tasks, unread, whose loose ends are all handled (none open, at
    least one): the board did what master would have done with the result."""
    return [r[0] for r in conn.execute(
        """SELECT t.id FROM tasks t
           WHERE t.state='done' AND (t.result_read_at IS NULL OR t.result_read_at < t.completed_at)
             AND EXISTS (SELECT 1 FROM follow_ups f WHERE f.task_id = t.id)
             AND NOT EXISTS (SELECT 1 FROM follow_ups f WHERE f.task_id = t.id AND f.state = 'open')
           ORDER BY t.completed_at""")]


def auto_read(conn: sqlite3.Connection, now_ts: int | None = None) -> int:
    """Mark handled_results read (toggle auto_read; automation review rec 5).
    A failed result, or one with a loose end still open, stays unread."""
    if not config.toggle(conn, "auto_read"):
        return 0
    ids = handled_results(conn)
    if ids:
        t = now_ts or _store.now()
        conn.executemany("UPDATE tasks SET result_read_at=? WHERE id=?", [(t, i) for i in ids])
        conn.commit()
    return len(ids)


def minder_owed(conn: sqlite3.Connection, now_ts: int) -> dict[str, list[str]]:
    """Ids per condition, each past its threshold. Empty lists mean nothing owed.
    Under direct.memo(): direct_ids is read once, not once per caller."""
    from . import direct
    with direct.memo():
        return _minder_owed(conn, now_ts)


def _minder_owed(conn: sqlite3.Connection, now_ts: int) -> dict[str, list[str]]:
    # Parked tasks and VPN failures that upkeep handles in code (upkeep.py)
    # are not master's; what it gives up on is listed under "upkeep".
    from . import upkeep
    from . import waits
    auto = upkeep.auto_parked(conn, now_ts) | upkeep.vpn_waiting_failed(conn) | waits.waiting_ids(conn)
    parked = [d["id"] for d in parked_tasks(conn) if d["parked_at"] <= now_ts - MINDER_PARKED * 60
              and d["id"] not in auto]
    # A held task is not owed (held_tasks()), nor one with a wait on the board
    # that still holds (task_deps): its blocker going done is the signal.
    held = held_tasks(conn, now_ts)
    waiting = waiting_on(conn)
    # Nor one code sent in the last half hour (sessions.next_dispatch): the
    # mod is delivering it, and master is woken only if that did not take.
    from . import sessions
    sent = sessions.recently_dispatched(conn, now_ts) | upkeep.auto_undelivered(conn, now_ts)
    undelivered = [r["id"] for r in conn.execute(
        """SELECT t.id FROM tasks t
           WHERE t.state='open' AND t.picked_up_at IS NULL AND t.created_at <= ?
             AND NOT EXISTS (SELECT 1 FROM task_parks p WHERE p.task_id = t.id)
           ORDER BY t.created_at""", (now_ts - MINDER_UNDELIVERED * 60,))
        if r["id"] not in held and r["id"] not in waiting and r["id"] not in sent]
    stalled = list(stalled_tasks(conn, now_ts))
    aged = [i for i in in_flight_aged(conn, now_ts) if i not in stalled and i not in waiting]
    # A decision on the task or a child task since it finished is the master
    # acting on the result, whether or not it fetched the result itself.
    unread = [r["id"] for r in conn.execute(
        """SELECT t.id FROM tasks t
           WHERE t.state IN ('done','failed') AND t.completed_at <= ?
             AND (t.result_read_at IS NULL OR t.result_read_at < t.completed_at)
             AND NOT EXISTS (SELECT 1 FROM decisions d WHERE d.task_id = t.id AND d.created_at >= t.completed_at)
             AND NOT EXISTS (SELECT 1 FROM tasks c WHERE c.parent_id = t.id AND c.created_at >= t.completed_at)
           ORDER BY t.completed_at""", (now_ts - MINDER_UNREAD * 60,))]
    clients = client_keys(conn)
    # A child task still open is the loose end being worked. Once every child
    # has finished (MINDER_LOOSE ago) and the loose end is still open, master
    # owes either another task or the resolve it skipped.
    cutoff = now_ts - MINDER_LOOSE * 60
    loose = [r["id"] for r in conn.execute(
        """SELECT f.id, f.who FROM follow_ups f
           WHERE f.state='open' AND f.created_at <= ?
             AND NOT EXISTS (SELECT 1 FROM tasks c WHERE c.parent_id = f.task_id
                             AND (c.state = 'open' OR c.completed_at > ?))
           ORDER BY f.created_at, f.idx""", (cutoff, cutoff))
        if r["who"].strip().casefold() in clients]
    # A failure stays in Needs you until master records a decision on it,
    # the same rule operator_view uses to acknowledge one.
    failed = [r["id"] for r in conn.execute(
        """SELECT t.id FROM tasks t
           WHERE t.state='failed' AND t.completed_at <= ?
             AND NOT EXISTS (SELECT 1 FROM decisions d WHERE d.task_id = t.id AND d.created_at >= t.completed_at)
           ORDER BY t.completed_at""", (now_ts - MINDER_FAILED * 60,)) if r["id"] not in auto]
    intents = [r["id"] for r in conn.execute(
        "SELECT id FROM intents WHERE state='open' AND created_at <= ? ORDER BY created_at",
        (now_ts - _store.MINDER_INTENTS * 60,))]
    # CVC code and client emails since the gate started: finished, and no
    # dod_review asked for. Same wait as an unread result.
    from . import gate
    unreviewed = [r["id"] for r in conn.execute(
        """SELECT t.* FROM tasks t
           WHERE t.state='done' AND t.kind IN ('code_change','draft_reply') AND t.completed_at <= ?
             AND NOT EXISTS (SELECT 1 FROM tasks c WHERE c.parent_id = t.id AND c.kind = 'dod_review')
           ORDER BY t.completed_at""", (now_ts - MINDER_UNREAD * 60,))
        if gate.is_gated(conn, r) and json.loads(r["result"] or "{}").get("done")]
    from . import queue
    # Master - Outlook drafts them while it is open (feed_outlook); else the worker.
    undrafted = [] if outlook_live(conn, now_ts) else queue.undrafted(conn, now_ts, MINDER_UNREAD * 60)
    pipeline = queue.pipeline_owed(conn, now_ts)
    superseded = superseded_questions(conn)
    # Ben's promises coming due, slipped, or untracked (docs/commitments.md).
    # The table is created on first use, so a board without one owes nothing.
    from . import commitments, promises
    owed_commitments = commitments.minder_owed(conn, now_ts)
    # Holds behind Ben recorded since hold_rule went live that it would refuse (holds.py).
    from . import holds
    owed_holds = holds.minder_owed(conn)
    # Workflow cases past their step's time limit (workflows/sla.py).
    from .workflows import sla
    over = sla.minder_owed(conn, now_ts)
    # Free client sessions sitting beside owed, dispatchable work for 15+ min
    # (sessions.idle_sessions): auto-dispatch should have sent it, so master
    # dispatches or records why it waits.
    idle = [f"{o['client']} {o['session_id']} ({','.join(o['task_ids'])})"
            for o in sessions.idle_sessions(conn, now_ts)]
    # Ben's direct asks (direct.py): owed the moment they are undelivered,
    # unread or have an untasked client loose end; listed once, here.
    from . import direct
    owed_direct = direct.minder_owed(conn, now_ts, sent, waiting)
    named = {x.split(" ")[0] for x in owed_direct}
    undelivered = [i for i in undelivered if i not in named]
    unread = [i for i in unread if i not in named]
    loose = [i for i in loose if i not in named]
    # Loose ends the board will task itself (autotask.py, switch auto_task_loose)
    # are not master's to be woken for.
    stalled_pass: list[str] = []
    if loose and config.fixed("auto_task_loose"):
        from . import autotask
        plan = autotask.plan_loose(conn, now_ts)
        mine = autotask.taken_ids(conn, now_ts, plan)
        loose = [i for i in loose if i not in mine]
        line = autotask.idle(conn, now_ts, plan)
        stalled_pass = [line] if line else []
    return {"ben_direct": owed_direct, "holds": owed_holds, "parked": parked, "upkeep": upkeep.flagged(conn) + stalled_pass, "stalled": stalled, "aged": aged, "undelivered": undelivered,
            "idle": idle, "unread": unread, "loose": loose,
            "failed": failed, "intents": intents, "unreviewed": unreviewed,
            "undrafted": undrafted, "held_reply": promises.held_unsent(conn, now_ts),
            "pipeline": pipeline, "commitments": owed_commitments,
            "superseded": superseded, "chase": _owed.chase_owed(conn, now_ts), "case_sla": over["master"], "case_sla_ben": over["ben"]}


# Derived from owed.KINDS, the one table of what each condition is, who
# owes it and the next step (simplicity review S3).
from . import owed as _owed  # noqa: E402
_MINDER_LABELS = _owed.minder_labels()


def superseded_questions(conn: sqlite3.Connection) -> list[str]:
    """'q<id>' of board-wide questions (no task, no loose end) that another
    question replaced before Ben answered, and that no decision cites since.
    A question with a loose end behind it stays owed through that loose end."""
    rows = conn.execute(
        """SELECT id FROM questions
           WHERE superseded_at IS NOT NULL AND closed_at IS NULL
             AND task_id = '' AND follow_up_id IS NULL
           ORDER BY id""").fetchall()
    out = []
    for r in rows:
        ref = f"q{r['id']}"
        pat = re.compile(rf"(?<![0-9A-Za-z]){ref}(?![0-9])")
        cited = any(pat.search(d["statement"] or "") or pat.search(d["because"] or "")
                    for d in conn.execute(
                        "SELECT statement, because FROM decisions WHERE statement LIKE ? OR because LIKE ?",
                        (f"%{ref}%", f"%{ref}%")))
        if not cited:
            out.append(ref)
    return out


# The "Do now" batch at the head of a minder prompt: the oldest few of each
# kind master can clear alone, in this order. A full list of 400 ids read as
# status, and the worker worked only what a prompt named (2026-11-25). Ben's
# own items (case_sla_ben) and what upkeep handles are not in it. One
# Outlook draft, since drafting is the only serial step.
_MINDER_BATCH = _owed.minder_batch_spec()


def minder_batch(owed: dict[str, list[str]]) -> str:
    """'Do now, all this turn: ...; then the full list: ' or '' when nothing is owed
    that master clears alone."""
    parts = []
    for key, n, label in _MINDER_BATCH:
        ids = [i.split(" ")[0] for i in (owed.get(key) or [])[:n]]
        if ids:
            parts.append(f"{len(ids)} {label} ({', '.join(ids)})")
    if not parts:
        return ""
    return ("Do now, all this turn (only Outlook drafting is one at a time): " + "; ".join(parts)
            + ". Full list: ")


def minder_text(owed: dict[str, list[str]], now_ts: int) -> str:
    """The prompt for what is owed: a Do-now batch (minder_batch), then a count per
    condition and up to MINDER_IDS ids each.
    Ids only, never their labels (lookup.annotate): the prompt reaches master
    as Ben's words, and a title or loose end's text can carry an email's."""
    from datetime import datetime
    parts = []
    for key, label in _MINDER_LABELS:
        ids = owed.get(key) or []
        if not ids:  # only what the worker can act on (automation review rec 3)
            continue
        shown = ", ".join(ids[:MINDER_IDS]) + (f", +{len(ids) - MINDER_IDS} more" if len(ids) > MINDER_IDS else "")
        parts.append(f"{len(ids)} {label} ({shown})")
    return OPERATOR_ACTIONS["minder"].format(hhmm=datetime.fromtimestamp(now_ts).strftime("%H:%M"),
                                             batch=minder_batch(owed), owed=", ".join(parts))


def minder_last(conn: sqlite3.Connection) -> int | None:
    """When the minder last queued a prompt, taken or not."""
    return conn.execute("SELECT MAX(created_at) t FROM operator_prompts WHERE action='minder'").fetchone()["t"]


def _minder_body(text: str) -> str:
    """A minder prompt without its 'Minder HH:MM: ' head, so two passes compare."""
    return text.split(": ", 1)[-1]


def minder_state(conn: sqlite3.Connection, now_ts: int | None = None,
                 owed: dict[str, list[str]] | None = None) -> dict[str, Any]:
    """One line's worth for the board: enabled, last fired, next eligible.

    The same owed list as the last prompt waits MINDER_EVERY from when that
    prompt was queued: master saw those ids and left them, so asking again
    soon only loops it. A different list (master cleared some, or new work
    landed) waits only MINDER_SOON from when master took the last prompt, so
    a wake that clears 1 of 10 drafts is followed by another, not by half an
    hour of idle. Without `owed` it assumes the list is unchanged.

    Each identical prompt in a row doubles the wait for the next, up to
    MINDER_MAX: a list master has left alone twice is one it is choosing to
    leave (a stalled session, a hold it has not recorded), and re-sending it
    hourly cost a full worker turn each time for nothing.

    A list one of the recent prompts already carried is not new either: a
    result lands on top of a list master is leaving (the wake for it fires
    SOON), master reads the result, and what is left is that old list again.
    It keeps its backoff, counted by how often it was sent, rather than
    firing SOON once per completion. Clients no longer message master when
    they finish, so this is the path every result takes."""
    now_ts = _store.now() if now_ts is None else now_ts
    recent = conn.execute("SELECT created_at, taken_at, text FROM operator_prompts WHERE action='minder' "
                          "ORDER BY created_at DESC, id DESC LIMIT 8").fetchall()
    r = recent[0] if recent else None
    last = r["created_at"] if r else None
    if r is None:
        nxt = now_ts
    else:
        body = _minder_body(r["text"]) if owed is None else _minder_body(minder_text(owed, now_ts))
        bodies = [_minder_body(p["text"]) for p in recent]
        if body == bodies[0]:
            streak = next((i for i, b in enumerate(bodies) if b != body), len(bodies))
        else:
            streak = bodies.count(body)
        if streak:
            nxt = last + min(MINDER_EVERY * 2 ** (streak - 1), max(MINDER_MAX, MINDER_EVERY)) * 60
        else:
            nxt = max(last, r["taken_at"] or 0) + MINDER_SOON * 60
    return {"enabled": _store.MINDER_ENABLED, "last_fired": last, "next_eligible": max(nxt, now_ts),
            "every_min": MINDER_EVERY, "soon_min": MINDER_SOON}


def minder_status(conn: sqlite3.Connection, now_ts: int | None = None,
                  owed: dict[str, list[str]] | None = None) -> dict[str, Any]:
    """minder_state plus what decides whether it fires: how many ids are owed
    and how many prompts are queued. For the board's line, not minder_check,
    which reads the same things in its own order. Pass the owed dict
    minder_check just returned: computing it again cost ~6 s a pass
    (efficiency review 2026-11-27)."""
    now_ts = _store.now() if now_ts is None else now_ts
    if owed is None:
        owed = minder_owed(conn, now_ts)
    found = _owed.items(owed)  # the typed owed list (owed.py), for /board's Owed panel
    return {**minder_state(conn, now_ts, owed), "owed": sum(len(v) for v in owed.values()),
            "owed_by_who": _owed.counts(found), "owed_items": found,
            "queued": queued_operator_prompts(conn)}


def _new_direct(conn: sqlite3.Connection, owed: dict[str, list[str]]) -> bool:
    """A direct ask the last minder prompt did not carry: it skips the rate limit."""
    ids = owed.get("ben_direct") or []
    if not ids:
        return False
    r = conn.execute("SELECT text FROM operator_prompts WHERE action='minder' "
                     "ORDER BY created_at DESC, id DESC LIMIT 1").fetchone()
    last = r["text"] if r else ""
    return any(i.split(" ")[0] not in last for i in ids)


def minder_check(conn: sqlite3.Connection, now_ts: int | None = None) -> dict[str, Any]:
    """One pass: queue a minder prompt if work is owed and nothing stands in the way.

    Silent when disabled (COORD_MINDER=off), when nothing is past its
    threshold, when any operator prompt is already queued (master is about to
    be woken anyway), or before minder_state's next_eligible: MINDER_EVERY
    for the same owed list, MINDER_SOON once it changed. The text dedup in
    _enqueue applies on top.

    Returns {fired, reason, owed, ...} for the caller's log or page; nothing
    here raises for an empty board.
    """
    now_ts = _store.now() if now_ts is None else now_ts
    if not _store.MINDER_ENABLED:
        return {"fired": False, "reason": "disabled", "owed": {}, **minder_state(conn, now_ts)}
    from . import commitments, direct
    commitments.sweep(conn, now_ts)  # stamp slips here, so no scheduled job is needed
    try:  # a direct chain finished by a decision (Outlook drafted) becomes ready here
        direct.sweep(conn, now_ts)  # lock-free scan, then a write lock per chain
    except Exception as e:  # noqa: BLE001 - never costs the minder
        _store.record_loop_error(conn, "direct.sweep", str(e)[:200], now_ts)
    try:  # the next owed draft to Master - Outlook, when it is open
        feed_outlook(conn, now_ts)
    except Exception as e:  # noqa: BLE001 - never costs the minder
        _store.record_loop_error(conn, "feed_outlook", str(e)[:200], now_ts)
    owed = minder_owed(conn, now_ts)
    state = minder_state(conn, now_ts, owed)
    if not any(owed.values()):
        return {"fired": False, "reason": "nothing owed", "owed": owed, **state}
    from . import autotask
    if state["next_eligible"] > now_ts and not _new_direct(conn, owed) and not autotask.fast_wake(conn, owed, now_ts):
        return {"fired": False, "reason": "rate limit", "owed": owed, **state}
    if queued_operator_prompts(conn, "master"):  # a queued Outlook draft does not hold the worker
        return {"fired": False, "reason": "a prompt is already queued", "owed": owed, **state}
    r = _enqueue(conn, "minder", None, minder_text(owed, now_ts), t=now_ts)
    fired = not r["duplicate"]
    return {"fired": fired, "reason": "queued" if fired else "duplicate", "owed": owed,
            "prompt_id": r["id"], **minder_state(conn, now_ts, owed)}
