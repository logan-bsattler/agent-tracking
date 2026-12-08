"""Data access. Pure functions over a sqlite3 connection, no MCP awareness.

This file holds tasks, landing rules, decisions and the board read. The rest
lives in the store_*.py modules by job and is re-exported at the bottom, so
`store.X` works for every name.
"""

from __future__ import annotations

from . import config
import email.utils
import json
import os
import re
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path, PureWindowsPath
from typing import Any

from . import contracts
from .db import ensure_deps, ensure_prompt_taker, ensure_promotions, now


def _id() -> str:
    return uuid.uuid4().hex[:12]


# ------------------------------------------------------------------ tasks


def duplicate_draft(conn: sqlite3.Connection, kind: str, spec: dict[str, Any],
                    assigned_to: str | None, parent_id: str | None) -> str | None:
    """The draft_reply already answering the same email, or None.

    Same email = same client, same reply_from address and reply_date, created
    in the last 14 days, not failed and not set aside. A revision (parent is a
    draft_reply) is not a duplicate. 2026-11-17: one Royal DEV-124 email became
    four draft_reply tasks and four Outlook drafts."""
    if kind != "draft_reply" or not isinstance(spec, dict):
        return None
    frm = email.utils.parseaddr(str(spec.get("reply_from") or ""))[1].lower()
    when = str(spec.get("reply_date") or "").strip()
    if not frm or not when or spec.get("duplicate_ok"):
        return None
    if parent_id:
        p = conn.execute("SELECT kind FROM tasks WHERE id=?", (parent_id,)).fetchone()
        if p and p["kind"] == "draft_reply":
            return None
    aside = {k for k, m in outlook_marks(conn).items() if m["mark"] == SET_ASIDE}
    for r in conn.execute("SELECT id, spec FROM tasks WHERE kind='draft_reply' AND state != 'failed' "
                          "AND assigned_to IS ? AND created_at >= ? ORDER BY created_at",
                          (assigned_to, now() - 14 * 86400)):
        try:
            s = json.loads(r["spec"] or "{}")
        except ValueError:
            continue
        if (r["id"] not in aside and isinstance(s, dict)
                and email.utils.parseaddr(str(s.get("reply_from") or ""))[1].lower() == frm
                and str(s.get("reply_date") or "").strip() == when):
            return r["id"]
    return None


def revision_target(conn: sqlite3.Connection, kind: str, spec: dict[str, Any] | None,
                    parent_id: str | None) -> str | None:
    """The deliverable a new deliverable task revises: spec.revises, or its
    parent when that parent is a deliverable. None when it is not a revision."""
    if kind != "deliverable":
        return None
    if isinstance(spec, dict) and spec.get("revises"):
        return str(spec["revises"])
    if parent_id:
        p = conn.execute("SELECT kind FROM tasks WHERE id=?", (parent_id,)).fetchone()
        if p is not None and p["kind"] == "deliverable":
            return parent_id
    return None


def open_revision(conn: sqlite3.Connection, target: str) -> str | None:
    """The open deliverable task already revising target, or None. One live
    revision per deliverable (MAG audit 2026-11-17, fix 3): two at once leave
    no single candidate to approve and promote."""
    r = conn.execute(
        "SELECT t.id FROM tasks t LEFT JOIN tasks p ON p.id = t.parent_id "
        "WHERE t.kind='deliverable' AND t.state='open' "
        "AND ((t.parent_id=? AND p.kind='deliverable') OR json_extract(t.spec, '$.revises')=?) "
        "ORDER BY t.created_at LIMIT 1", (target, target)).fetchone()
    return r["id"] if r else None


def check_one_revision(conn: sqlite3.Connection, kind: str, spec: dict[str, Any] | None,
                       parent_id: str | None) -> None:
    target = revision_target(conn, kind, spec, parent_id)
    if target and (live := open_revision(conn, target)):
        raise ValueError(f"deliverable {target} already has an open revision, task {live}. One live revision "
                         f"per deliverable: put these changes into {live} (or fail it first).")


_RE_PREFIX = re.compile(r"^\s*(?:(?:re|fw|fwd)\s*:\s*)+", re.I)
SAME_EMAIL_DAYS = 7


def _subject_key(subject: Any) -> str:
    return " ".join(_RE_PREFIX.sub("", str(subject or "")).split()).casefold()


def _to_key(to: Any) -> frozenset[str]:
    items = to if isinstance(to, list) else [to] if to else []
    return frozenset(a for a in (email.utils.parseaddr(str(x))[1].lower() or str(x).strip().lower()
                                 for x in items) if a)


def same_email_draft(conn: sqlite3.Connection, client: str | None, subject: Any, to: Any,
                     parent_id: str | None = None, days: int = SAME_EMAIL_DAYS) -> str | None:
    """A live draft_reply for the same client with the same subject and the
    same To recipients in the last `days`, or None. A revision (parent_id is
    a draft_reply) never matches; set-aside, revised and failed drafts do not
    count. One email, one live draft (MAG audit 2026-11-17, fix 6)."""
    subj, to_k = _subject_key(subject), _to_key(to)
    if not subj or not to_k:
        return None
    if parent_id:
        p = conn.execute("SELECT kind FROM tasks WHERE id=?", (parent_id,)).fetchone()
        if p is not None and p["kind"] == "draft_reply":
            return None
    aside = {k for k, m in outlook_marks(conn).items() if m["mark"] == SET_ASIDE}
    revised = {r["parent_id"] for r in conn.execute(
        "SELECT parent_id FROM tasks WHERE kind='draft_reply' AND parent_id IS NOT NULL")}
    for r in conn.execute("SELECT id, spec, result FROM tasks WHERE kind='draft_reply' AND state != 'failed' "
                          "AND lower(assigned_to) IS lower(?) AND created_at >= ? ORDER BY created_at DESC",
                          (client, now() - days * 86400)):
        if r["id"] in aside or r["id"] in revised:
            continue
        for raw in (r["result"], r["spec"]):
            try:
                d = json.loads(raw or "{}")
            except ValueError:
                continue
            if isinstance(d, dict) and _subject_key(d.get("subject")) == subj and _to_key(d.get("to")) == to_k:
                return r["id"]
    return None


def _same_email_error(dup: str, subject: Any) -> ValueError:
    return ValueError(f"draft_reply {dup} already answers {str(subject)[:80]!r} to the same recipients. "
                      f"One email, one live draft: revise it with parent_id={dup}. Set spec duplicate_ok=true "
                      "only for a genuinely separate message.")


def create_task(
    conn: sqlite3.Connection,
    kind: str,
    title: str,
    spec: dict[str, Any],
    assigned_to: str | None = None,
    parent_id: str | None = None,
    from_intent: str | None = None,
    pipeline_task_id: str | None = None,
    pipeline_proposal: Any = None,
    refuse_duplicate_draft: bool = False,
) -> dict[str, Any]:
    if kind not in contracts.CONTRACTS:
        raise ValueError(
            f"unknown task kind '{kind}'. Known kinds: {contracts.known_kinds()}. "
            "Add a contract in contracts.py before creating tasks of a new kind."
        )
    if len(title) > 80:
        raise ValueError(f"title is {len(title)} chars; cap is 80")
    if not assigned_to and parent_id:  # a child is its parent's client's work (2026-11-30)
        row = conn.execute("SELECT assigned_to FROM tasks WHERE id=?", (parent_id,)).fetchone()
        assigned_to = row[0] if row else None
    from . import gate, priority
    priority.check(spec)
    spec, estimate_warnings = priority.raise_estimate(conn, kind, title, spec)  # estimates go high (P3)
    gate.check_checkin(conn, kind, spec)  # a CVC check-in needs its code approved
    from . import pipeline
    line_warnings = pipeline.check_create(conn, kind, spec, assigned_to, parent_id, pipeline_task_id,
                                          pipeline_proposal)  # every chain names its line
    priority.check_create(conn, spec, assigned_to, parent_id)  # and every root its priority (P2)
    check_one_revision(conn, kind, spec, parent_id)
    if kind == "draft_reply" and isinstance(spec, dict) and not spec.get("duplicate_ok"):
        if same := same_email_draft(conn, assigned_to, spec.get("subject"), spec.get("to"), parent_id):
            raise _same_email_error(same, spec.get("subject"))
    dup = duplicate_draft(conn, kind, spec, assigned_to, parent_id)
    if dup and refuse_duplicate_draft:
        raise ValueError(
            f"draft_reply {dup} already answers this email ({spec.get('reply_from')}, {spec.get('reply_date')}). "
            f"Dispatch or revise that one (parent_id={dup}); if it was set aside, record that on it first. "
            "Set spec duplicate_ok=true only for a genuinely separate reply to the same message.")
    tid = _id()
    conn.execute(
        """INSERT INTO tasks(id, parent_id, kind, title, spec, state, assigned_to,
                             from_intent, created_at, pipeline_task_id)
           VALUES (?,?,?,?,?,'open',?,?,?,?)""",
        (tid, parent_id, kind, title, json.dumps(spec), assigned_to, from_intent, now(),
         pipeline_task_id),
    )
    out = {"task_id": tid, "kind": kind, "expected_result_shape": contracts.expected_shape(kind)}
    if pipeline_proposal is not None:
        prop = pipeline.propose(conn, assigned_to or "", pipeline_proposal, task_id=tid)
        pipeline_task_id = prop["pipeline_task_id"]
        conn.execute("UPDATE tasks SET pipeline_task_id=? WHERE id=?", (pipeline_task_id, tid))
        out["pipeline_proposal"] = {"id": prop["id"], "reused": prop["reused"],
                                    "next": "Ben approves it on /pipeline; its tasks move to the item when created"}
    if pipeline_task_id:
        out["pipeline_task_id"] = pipeline_task_id
    from . import queue
    warnings = estimate_warnings + line_warnings + queue.create_warnings(conn, kind, spec, pipeline_task_id, parent_id)
    if dup:
        warnings.append(f"draft_reply {dup} already answers this email; this one duplicates it")
    # Case-step advice (workflows/checks.py, 2026-11-14): never a refusal.
    from .workflows import checks
    warnings += checks.create_warnings(conn, tid, kind, title, spec, assigned_to, parent_id, from_intent,
                                       pipeline_task_id)
    if warnings:
        out["warnings"] = warnings
    return out


def _event(conn: sqlite3.Connection, task_id: str, event: str, client: str | None) -> None:
    conn.execute("INSERT INTO task_events(id, task_id, client, event, ts) VALUES (?,?,?,?,?)",
                 (_id(), task_id, client, event, now()))


def set_pipeline_task(conn: sqlite3.Connection, task_id: str, pipeline_task_id: str | None) -> dict[str, Any]:
    """Link a task to the SharePoint pipeline item it bills to. None unlinks it."""
    if pipeline_task_id and len(pipeline_task_id) > 40:
        raise ValueError(f"pipeline_task_id is {len(pipeline_task_id)} chars; cap is 40")
    cur = conn.execute("UPDATE tasks SET pipeline_task_id=? WHERE id=?", (pipeline_task_id or None, task_id))
    if cur.rowcount == 0:
        raise KeyError(f"unknown task '{task_id}'")
    return {"ok": True, "task_id": task_id, "pipeline_task_id": pipeline_task_id or None}


def get_task(conn: sqlite3.Connection, task_id: str, reader: str | None = None) -> dict[str, Any]:
    """What a worker needs to do the task: the spec plus the contract it is held to.

    reader is the calling session's client key. When it is the assignee, the
    read is the pickup and the board shows the task as running. The master
    reads tasks too, so an unnamed or other reader leaves it untouched.
    """
    row = conn.execute(
        "SELECT id, kind, title, spec, state, assigned_to, parent_id, created_at, completed_at "
        "FROM tasks WHERE id=?",
        (task_id,),
    ).fetchone()
    if row is None:
        raise KeyError(f"unknown task '{task_id}'")
    if (reader and row["state"] == "open" and row["assigned_to"]
            and reader.casefold() == row["assigned_to"].casefold()):
        conn.execute("UPDATE tasks SET picked_up_at=? WHERE id=?", (now(), task_id))
        _event(conn, task_id, "picked_up", row["assigned_to"])
    out = dict(row)
    out["spec"] = json.loads(out.pop("spec"))
    _add_times(conn, out, row)
    out["expected_result_shape"] = contracts.expected_shape(row["kind"])
    p = parks(conn, task_id)
    if p:
        out["parked_progress"] = p
        out["resume"] = (
            f"This task was parked {len(p)} time(s) by a session that ran out of context. "
            "Start from the last park's next_step. Do not redo anything under done or "
            "do_not_redo, and do not re-derive anything under verified."
        )
    return out


def _add_times(conn: sqlite3.Connection, out: dict[str, Any], row: sqlite3.Row) -> None:
    """created_at, completed_at once finished, and for a finished draft_reply
    where its Outlook draft stands. Local ISO time, as coord_list_tasks gives it."""
    from .task_list import iso, outlook_state
    out["created_at"] = iso(row["created_at"])
    out.pop("completed_at", None)
    if row["state"] != "open":
        out["completed_at"] = iso(row["completed_at"])
    if row["kind"] == "draft_reply" and row["state"] == "done":
        out["outlook"] = outlook_state(outlook_marks(conn), row["id"], row["state"])


# A park is a handover, not a result, so it is capped like one: enough to
# resume, never enough to be a second copy of the work. Anything longer belongs
# in a file the park points at.
PARK_CAPS = {"next_step": 400, "notes": 400}
# Enough for the operator's whole backlog plus the master's own; board() also
# returns the total, so anything past this shows as a count, not a silence.
LOOSE_ENDS_CAP = 100
PARK_LIST_CAPS = {"done": (20, 200), "do_not_redo": (20, 200), "verified": (20, 300)}


def park_task(
    conn: sqlite3.Connection,
    task_id: str,
    next_step: str,
    done: list[str] | None = None,
    do_not_redo: list[str] | None = None,
    verified: list[str] | None = None,
    notes: str | None = None,
    session_id: str | None = None,
) -> dict[str, Any]:
    """Hand a task's progress forward without closing it.

    For the session that cannot finish: it runs out of context, parks, clears
    itself, and is re-dispatched. get_task replays the parks, so the fresh
    session resumes instead of redoing. The task never leaves 'open'.
    """
    row = conn.execute("SELECT state, assigned_to FROM tasks WHERE id=?", (task_id,)).fetchone()
    if row is None:
        raise KeyError(f"unknown task '{task_id}'")
    if row["state"] != "open":
        raise ValueError(
            f"task '{task_id}' is {row['state']}, not open. A finished task is handed on "
            "with its result, not a park."
        )
    for name, cap in PARK_CAPS.items():
        val = {"next_step": next_step, "notes": notes}[name]
        if val and len(val) > cap:
            raise ValueError(f"{name} is {len(val)} chars; cap is {cap}")
    lists = {"done": done, "do_not_redo": do_not_redo, "verified": verified}
    for name, (max_items, max_len) in PARK_LIST_CAPS.items():
        items = lists[name] or []
        if len(items) > max_items:
            raise ValueError(f"{name} has {len(items)} items; cap is {max_items}")
        for i in items:
            if len(i) > max_len:
                raise ValueError(f"{name} item is {len(i)} chars; cap is {max_len}: {i[:60]}...")
    progress = {"next_step": next_step, "done": done or [], "do_not_redo": do_not_redo or [],
                "verified": verified or [], "notes": notes}
    pid = _id()
    conn.execute(
        "INSERT INTO task_parks(id, task_id, progress, session_id, created_at) VALUES (?,?,?,?,?)",
        (pid, task_id, json.dumps(progress), session_id, now()),
    )
    _event(conn, task_id, "parked", row["assigned_to"])
    n = conn.execute("SELECT COUNT(*) n FROM task_parks WHERE task_id=?", (task_id,)).fetchone()["n"]
    return {"ok": True, "task_id": task_id, "park_id": pid, "parks": n, "state": "open",
            "note": "Progress saved. Tell the master this task is parked and needs re-dispatch, "
                    "then clear yourself. The task stays open."}


def parks(conn: sqlite3.Connection, task_id: str) -> list[dict[str, Any]]:
    return [
        {"park_id": r["id"], "at": r["created_at"], **json.loads(r["progress"])}
        for r in conn.execute(
            "SELECT id, progress, created_at FROM task_parks WHERE task_id=? ORDER BY created_at",
            (task_id,),
        )
    ]


def complete_task(conn: sqlite3.Connection, task_id: str, result: dict[str, Any]) -> dict[str, Any]:
    """Validate against the kind's contract, then close. Nothing is written on rejection."""
    row = conn.execute("SELECT kind, state, assigned_to FROM tasks WHERE id=?", (task_id,)).fetchone()
    if row is None:
        raise KeyError(f"unknown task '{task_id}'")
    if row["state"] == "done":
        raise ValueError(f"task '{task_id}' is already done")
    validated = contracts.validate(row["kind"], result)
    from . import events
    from . import queue as _queue
    try:
        for _name, refuse in REFUSAL_RULES:
            refuse(conn, task_id, row, validated)
    except ValueError:
        events.note("landing.refused", True)
        events.flush(conn)
        raise
    # One transaction: the close, its loose ends and the dod_review it owes
    # land together or not at all. The tables made on first use are made
    # first: executescript commits, which would end the savepoint early.
    from .db import ensure_commitments
    _queue.ensure_routes(conn)
    _queue.ensure_tags(conn)
    ensure_commitments(conn)
    ensure_deps(conn)
    ensure_promotions(conn)
    with savepoint(conn, "complete_task"):
        out = _complete(conn, task_id, row, validated)
    for _name, rule in AFTER_CLOSE_RULES:
        rule(conn, task_id, row, validated, out)
    # Stage 0 counts (events.py): which landing rules acted on this result.
    events.note("landing.refused", False)
    for k in LANDING_KEYS:
        events.note(f"landing.{k}", bool(out.get(k)))
    events.flush(conn)
    return out


# ------------------------------------------------------------ landing rules
# complete_task runs three ordered lists (simplicity S6, 2026-11-27); the
# order matters and tests/test_policy.py pins it. A rule that closes one of
# Ben's items records a decision whose prefix is in policy.RULES.
#   1. REFUSAL_RULES, before anything is written: a ValueError refuses the
#      result. The contract check (contracts.validate) runs before them.
#   2. CLOSE_RULES, inside the close's transaction (_complete).
#   3. AFTER_CLOSE_RULES, after it: a failure never undoes the close.

def _refuse_no_reason(conn, task_id, row, validated) -> None:
    """A follow-up for Ben with no reason goes back (queue.check_reason;
    Ben, 2026-11-27)."""
    from . import queue
    queue.check_reason(validated.get("follow_ups") or [])


def _refuse_grouped(conn, task_id, row, validated) -> None:
    """Three or more same-shape rulings for Ben go back to be grouped into one
    workbook item (queue.check_grouped; Ben, 2026-11-13)."""
    from . import queue
    queue.check_grouped(validated.get("follow_ups") or [], row["assigned_to"])


def _refuse_landing(conn, task_id, row, validated) -> None:
    """The who-Ben test, repeats, and the workbook rule across his open queue
    (queue.check_landing; audit 2026-11-14)."""
    from . import queue
    queue.check_landing(conn, validated.get("follow_ups") or [], row["assigned_to"], queue.lineage(conn, task_id))


def _refuse_proof(conn, task_id, row, validated) -> None:
    """Proof of done (proof.py; Ben, 2026-12-07). A Run and check (spec
    verify_of) changes no files and returns a runtime block. A passed run's
    evidence is on disk under the client's work folder and newer than the task."""
    if row["kind"] != "code_change":
        return
    from .store_deliverables import _resolve
    t = conn.execute("SELECT spec, created_at FROM tasks WHERE id=?", (task_id,)).fetchone()
    try:
        spec = json.loads(t["spec"] or "{}")
    except ValueError:
        spec = {}
    rt = validated.get("runtime")
    if isinstance(spec, dict) and spec.get("verify_of"):
        if not isinstance(rt, dict):
            raise ValueError(f"a Run and check (verify_of {spec['verify_of']}) returns the runtime block: "
                             "outcome passed with evidence, failed, or not_run with not_run_why")
        if validated.get("files_changed"):
            raise ValueError("a Run and check changes no files: return files_changed [] (a fix is a new code_change)")
    if not isinstance(rt, dict) or rt.get("outcome") != "passed":
        return
    client = row["assigned_to"] or ""
    work = (DOCS_ROOT / client / "work").resolve()
    for ev in rt.get("evidence") or []:
        p = _resolve(ev["path"], client, DOCS_ROOT)
        if not p.is_file():
            raise ValueError(f"evidence {ev['path']!r} is not on disk; save the proof under {client}/work/evidence/")
        try:
            p.resolve().relative_to(work)
        except ValueError:
            raise ValueError(f"evidence {ev['path']!r} is not under {work}; save it in the client's work folder")
        if int(p.stat().st_mtime) < int(t["created_at"]):
            raise ValueError(f"evidence {ev['path']!r} is older than this task; save the proof of this run")


def _close_route(conn, task_id, row, validated, out) -> None:
    """Agent work and replies handed to Ben come back to this client, so they
    never reach his queue (queue.route_for says which)."""
    from . import queue
    if out.get("follow_ups") and (moved := queue.route_new(conn, task_id)):
        out["routed_to_you"] = moved


def _close_settle(conn, task_id, row, validated, out) -> None:
    """Older Ben items this result re-raises or says it covers close behind
    it; with ben_precedent on, items a ruling settles close too; then the
    estimate band (queue.settle_landing)."""
    from . import queue
    if out.get("follow_ups"):
        out.update(queue.settle_landing(conn, task_id))


def _close_review(conn, task_id, row, validated, out) -> None:
    """The dod_review a finished deliverable, gated code or email owes. Not
    echoed to the producer: the review is another session's job."""
    if out["state"] == "done":
        create_review(conn, task_id)


def _close_next_round(conn, task_id, row, validated, out) -> None:
    """request_changes (or approve with notes) opens the next round (next_round)."""
    if out["state"] != "done" or row["kind"] != "dod_review":
        return
    try:
        with savepoint(conn, "next_round"):
            if nxt := next_round(conn, task_id):
                out["next_round"] = nxt
    except Exception as e:  # noqa: BLE001 - the verdict stands whatever the next round does
        out["next_round_error"] = str(e)[:200]


def _close_set_aside(conn, task_id, row, validated, out) -> None:
    """A revised draft sets aside the one already in Outlook Drafts."""
    if out["state"] == "done" and row["kind"] == "draft_reply" and (aside := set_aside_revised(conn, task_id)):
        out["set_aside"] = aside


def _after_promote(conn, task_id, row, validated, out) -> None:
    """An approving dod_review promotes its deliverable (auto_promote; Ben,
    2026-11-15). A refusal or a disk error leaves the review landed and the
    item Ben's, as before."""
    if row["kind"] != "dod_review" or validated.get("verdict") != "approve" or not config.fixed("auto_promote"):
        return
    try:
        with savepoint(conn, "auto_promote"):
            if (ap := auto_promote(conn, task_id)) is not None:
                out["auto_promote"] = ap
    except Exception as e:  # noqa: BLE001 - the review stands whatever the copy does
        out["auto_promote"] = {"ok": False, "error": str(e)[:200]}


def _after_warnings(conn, task_id, row, validated, out) -> None:
    """Case-step advice (workflows/checks.py) and an unmet self_check: never a refusal."""
    from .workflows import checks
    if warnings := checks.complete_warnings(conn, task_id) + self_check_warnings(row["kind"], validated):
        out["warnings"] = warnings


def _after_hand_back(conn, task_id, row, validated, out) -> None:
    out.update(_hand_back(conn, task_id))


REFUSAL_RULES = (("reason", _refuse_no_reason), ("grouped", _refuse_grouped), ("landing", _refuse_landing),
                 ("proof", _refuse_proof))
CLOSE_RULES = (("route", _close_route), ("settle", _close_settle), ("review", _close_review),
               ("next_round", _close_next_round), ("set_aside", _close_set_aside))
AFTER_CLOSE_RULES = (("auto_promote", _after_promote), ("warnings", _after_warnings),
                     ("hand_back", _after_hand_back))


# What complete_task's out names when a landing rule acted (events.py).
LANDING_KEYS = ("routed_to_you", "covered", "settled_by_ruling", "estimate_auto_accepted", "next_round",
                "auto_promote", "set_aside", "hand_back_tasks", "ready_for_ben", "warnings")


def self_check_warnings(kind: str, result: dict[str, Any]) -> list[str]:
    """A deliverable handed in with its own self_check unmet: the producer
    knew. Never a refusal (MAG audit 2026-11-17, fix 2)."""
    if kind != "deliverable" or not result.get("done"):
        return []
    unmet = [str(c.get("item"))[:80] for c in result.get("self_check") or []
             if isinstance(c, dict) and c.get("met") is False]
    if not unmet:
        return []
    return [f"self_check has {len(unmet)} unmet item(s): {'; '.join(unmet[:5])}. Fix them in the file now, "
            "before the reviewer reads it, or say in the item's note why it cannot be met. A review that "
            "finds what you already knew costs a round."]


def _hand_back(conn: sqlite3.Connection, task_id: str) -> dict[str, Any]:
    """A direct ask's result goes back to Ben finished (direct.py): its
    agent-shaped loose ends become tasks now, and a finished chain becomes a
    ready item. After the close, never part of it: a failure here leaves the
    result landed, and the minder lists what is still owed."""
    from . import direct
    if not direct.is_direct(conn, task_id):
        return {}
    out: dict[str, Any] = {"ben_direct": True}
    try:
        with savepoint(conn, "hand_back"):
            if tasked := direct.autotask(conn, task_id):
                out["hand_back_tasks"] = tasked
        # sweep takes its own write lock per chain, after a lock-free scan.
        if ready := direct.sweep(conn):
            out["ready_for_ben"] = [r["root_id"] for r in ready]
    except Exception as e:  # noqa: BLE001 - the result stands whatever the hand-back does
        out["hand_back_error"] = str(e)[:200]
        # Said back to the caller, and logged where the minder reads it.
        try:
            record_loop_error(conn, "hand_back", f"{task_id}: {e}"[:200])
        except Exception:  # noqa: BLE001
            pass
    return out


class savepoint:
    """A SAVEPOINT around a block: released on success, rolled back on error.
    Tolerates a nested executescript having committed it already (nothing to
    release then), so a table created on first use cannot turn a success
    into an error."""

    def __init__(self, conn: sqlite3.Connection, name: str, immediate: bool = True):
        self.conn, self.name, self.immediate = conn, name, immediate
        self.began = False
        self.outer = False

    def __enter__(self):
        self.outer = not self.conn.in_transaction
        # Outermost, a bare SAVEPOINT is a deferred BEGIN: a block that reads
        # and then writes on a stale WAL snapshot fails at once with
        # "database is locked", and busy_timeout never applies. So the
        # outermost one takes the write lock up front (2026-11-18), unless
        # the block is long reads that seldom write (immediate=False), where
        # holding the lock through the reads would cost every other writer.
        if self.immediate and not self.conn.in_transaction:
            self.conn.execute("BEGIN IMMEDIATE")
            self.began = True
        self.conn.execute(f"SAVEPOINT {self.name}")
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            if exc_type is not None:
                self.conn.execute(f"ROLLBACK TO {self.name}")
            self.conn.execute(f"RELEASE {self.name}")
        except sqlite3.OperationalError:
            pass  # already committed by an executescript inside the block
        if self.outer and not self.began and self.conn.in_transaction:
            # A bare outermost SAVEPOINT (immediate=False) is its own
            # transaction. If ROLLBACK TO / RELEASE failed above ("database is
            # locked"), it is still open: end it, or every later BEGIN on this
            # connection fails (autotask went silent 2026-11-25 this way).
            try:
                self.conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            if exc_type is None:
                raise sqlite3.OperationalError(f"savepoint {self.name}: release failed, rolled back")
        if self.began and self.conn.in_transaction:
            try:
                self.conn.execute("COMMIT" if exc_type is None else "ROLLBACK")
            except sqlite3.Error:
                # Never leave a write transaction open on a long-lived
                # connection: it would hold the lock until the process exits.
                if self.conn.in_transaction:
                    self.conn.execute("ROLLBACK")
                if exc_type is None:
                    raise
        return False


def _complete(conn: sqlite3.Connection, task_id: str, row: sqlite3.Row, validated: dict[str, Any]) -> dict[str, Any]:
    state = "done" if validated.get("done") else "failed"
    conn.execute(
        "UPDATE tasks SET state=?, result=?, result_version=?, completed_at=? WHERE id=?",
        (state, json.dumps(validated), contracts.CONTRACT_VERSION, now(), task_id),
    )
    _event(conn, task_id, state if state == "failed" else "completed", row["assigned_to"])
    fus = validated.get("follow_ups") or []
    from . import queue
    ids = [_id() for _ in fus]
    conn.executemany(
        "INSERT INTO follow_ups(id, task_id, idx, who, what, state, created_at) VALUES (?,?,?,?,?,'open',?)",
        [(ids[i], task_id, i, f["who"], f["what"], now()) for i, f in enumerate(fus)],
    )
    for i, f in enumerate(fus):
        if f.get("reason") and queue.is_ben(f["who"]):
            queue.tag(conn, ids[i], f["reason"])
    out = {"ok": True, "task_id": task_id, "state": state}
    if fus:
        out["follow_ups"] = len(fus)
    for _name, rule in CLOSE_RULES:
        rule(conn, task_id, row, validated, out)
    return out


def set_aside_revised(conn: sqlite3.Connection, task_id: str) -> str | None:
    """A revised draft landed and the draft it revises is already in Ben's
    Outlook Drafts: record that one as set aside, so the Outlook step never
    types or keeps a stale one (MAG audit 2026-11-17, fix 6). Returns the
    decision id, or None."""
    r = conn.execute("SELECT t.parent_id, p.kind FROM tasks t JOIN tasks p ON p.id = t.parent_id "
                     "WHERE t.id=?", (task_id,)).fetchone()
    if r is None or r["kind"] != "draft_reply":
        return None
    if outlook_marks(conn).get(r["parent_id"], {}).get("mark") != "drafted":
        return None
    d = record_decision(conn, f"{r['parent_id']} set aside: superseded by {task_id} ({task_id} supersedes "
                              f"{r['parent_id']}); delete it from Outlook Drafts",
                        because="one email, one live draft (MAG audit 2026-11-17)", task_id=r["parent_id"])
    return d["decision_id"]


# A draft Ben asked a client session for in chat, not through a task master
# created. It is filed as a finished draft_reply, so it takes the same road as
# any other: /drafts, the client-email review gate, the minder's "finished
# drafts not yet in Outlook", and master's python -m coord_mcp.outlook.
BEN_DIRECT = "ben-direct"
ASKED_MAX = 300


def file_draft(conn: sqlite3.Connection, client: str | None, result: dict[str, Any], asked: str | None = None,
               title: str | None = None, parent_id: str | None = None,
               pipeline_task_id: str | None = None, root: Path | None = None) -> dict[str, Any]:
    """Put a draft a client agent already wrote on the board as a finished
    draft_reply assigned to that client. One step: the task never sits open,
    so nothing reads it as undelivered and no one dispatches it.

    client is the calling session's key (server.READER), never the caller's
    say-so, so a session can only file drafts as itself. result is the
    draft_reply contract, done: true. The body file must already be on disk.
    parent_id names the draft this one revises; filing the same body file a
    second time without it is refused, so one reply is never drafted twice.
    """
    from . import queue
    root = DOCS_ROOT if root is None else root
    if not client or client.strip().casefold() == DESK or client.strip().casefold() not in client_keys(conn):
        raise ValueError(f"coord_file_draft is for client sessions, and {client!r} is not a client key. "
                         "Master creates a draft_reply task with coord_create_task instead.")
    if not isinstance(result, dict) or result.get("done") is not True:
        raise ValueError('file a finished draft: result needs "done": true. A draft you could not write is not '
                         "filed; tell Ben in chat.")
    if asked is not None and len(asked) > ASKED_MAX:
        raise ValueError(f"asked is {len(asked)} chars; cap is {ASKED_MAX}")
    validated = contracts.validate("draft_reply", result)
    queue.check_reason(validated.get("follow_ups") or [])
    queue.check_grouped(validated.get("follow_ups") or [], client)
    body = _resolve(str(Path(validated["body_path"]).expanduser()), client, root)
    if not body.is_file():
        raise ValueError(f"body_path {validated['body_path']!r} is not on disk (looked at {body}). "
                         "Write the body file first, then file it.")
    if parent_id is not None:
        p = conn.execute("SELECT kind, assigned_to FROM tasks WHERE id=?", (parent_id,)).fetchone()
        if p is None:
            raise KeyError(f"unknown task '{parent_id}'")
        if p["kind"] != "draft_reply" or (p["assigned_to"] or "").casefold() != client.casefold():
            raise ValueError(f"parent_id {parent_id} must be one of {client}'s draft_reply tasks: "
                             "the draft this one revises")
    else:
        for r in conn.execute("SELECT id, result FROM tasks WHERE kind='draft_reply' AND state='done' "
                              "AND lower(assigned_to)=lower(?) ORDER BY completed_at DESC", (client,)):
            prior = json.loads(r["result"] or "{}").get("body_path")
            if prior and _resolve(str(Path(prior).expanduser()), client, root) == body:
                raise ValueError(f"{validated['body_path']} is already on the board as task {r['id']}. "
                                 f"If this is a revision of it, file again with parent_id={r['id']}.")
        if same := same_email_draft(conn, client, validated["subject"], validated["to"]):
            raise _same_email_error(same, validated["subject"])
    queue.check_landing(conn, validated.get("follow_ups") or [], client, queue.lineage(conn, parent_id))
    spec = {"from": BEN_DIRECT, "asked": asked, "reply_date": validated.get("reply_date")}
    spec = {k: v for k, v in spec.items() if v}
    title = (title or validated["subject"]).strip()[:80] or "Draft reply"
    # Tables complete_task makes on first use are made before the savepoint:
    # executescript commits, which would end it early.
    from .db import ensure_commitments
    queue.ensure_routes(conn)
    queue.ensure_tags(conn)
    ensure_commitments(conn)
    ensure_deps(conn)
    ensure_promotions(conn)
    with savepoint(conn, "file_draft"):
        tid = _id()
        t = now()
        conn.execute(
            """INSERT INTO tasks(id, parent_id, kind, title, spec, state, assigned_to, created_at,
                                 picked_up_at, pipeline_task_id)
               VALUES (?,?,'draft_reply',?,?,'open',?,?,?,?)""",
            (tid, parent_id, title, json.dumps(spec), client, t, t, pipeline_task_id or None),
        )
        _event(conn, tid, "picked_up", client)  # no "filed" event: the CHECK list is schema
        row = conn.execute("SELECT kind, state, assigned_to FROM tasks WHERE id=?", (tid,)).fetchone()
        out = _complete(conn, tid, row, validated)
    review = conn.execute("SELECT id FROM tasks WHERE parent_id=? AND kind='dod_review'", (tid,)).fetchone()
    out.update({"kind": "draft_reply", "from": BEN_DIRECT,
                "next": ("Master types it into Outlook Drafts" +
                         (" once its dod_review approves it" if review else "") +
                         ". Do not paste it into Outlook yourself, and do not message master.")})
    out.update(_hand_back(conn, tid))
    return out


def file_work(conn: sqlite3.Connection, client: str | None, kind: str, result: dict[str, Any], title: str,
              asked: str | None = None, parent_id: str | None = None, pipeline_task_id: str | None = None,
              spec: dict[str, Any] | None = None, root: Path | None = None) -> dict[str, Any]:
    """file_draft for every kind Ben asks a client session for directly
    (direct.FILE_KINDS): finished work lands as a done task assigned to the
    caller, flagged ben-direct, and takes the same road as dispatched work
    (a deliverable's dod_review and promote, the review gate for code) on
    its way back to Ben. A draft_reply goes through file_draft.

    spec carries what a reviewer needs beyond the result (a deliverable's
    deliverable_type, dod_path and format; cvc for CVC code); the flag and
    `asked` are added. parent_id is a task of the caller's this revises or
    follows."""
    from . import direct, queue
    if kind == "draft_reply":
        return file_draft(conn, client, result, asked, title, parent_id, pipeline_task_id, root)
    if not client or client.strip().casefold() == DESK or client.strip().casefold() not in client_keys(conn):
        raise ValueError(f"coord_file_work is for client sessions, and {client!r} is not a client key. "
                         "The Desk creates a task with coord_create_task(ben_direct=true) instead.")
    if kind not in direct.FILE_KINDS:
        raise ValueError(f"kind {kind!r} cannot be filed; one of {', '.join(direct.FILE_KINDS)}")
    if not isinstance(result, dict) or result.get("done") is not True:
        raise ValueError('file finished work: result needs "done": true. Work you could not finish is not '
                         "filed; tell Ben in chat.")
    if asked is not None and len(asked) > ASKED_MAX:
        raise ValueError(f"asked is {len(asked)} chars; cap is {ASKED_MAX}")
    if not title or len(title) > 80:
        raise ValueError("title is required, 80 chars at most")
    validated = contracts.validate(kind, result)
    queue.check_reason(validated.get("follow_ups") or [])
    queue.check_grouped(validated.get("follow_ups") or [], client)
    sp = dict(spec or {})
    sp.pop("checkin_of", None)  # a check-in is never filed: it needs its code approved first (gate.py)
    if kind == "deliverable":
        missing = [k for k in ("deliverable_type", "dod_path", "format") if not sp.get(k)]
        if missing:
            raise ValueError(f"a deliverable needs spec {', '.join(missing)}: its review reads them")
    if parent_id is not None:
        p = conn.execute("SELECT assigned_to FROM tasks WHERE id=?", (parent_id,)).fetchone()
        if p is None:
            raise KeyError(f"unknown task '{parent_id}'")
        if (p["assigned_to"] or "").casefold() != client.casefold():
            raise ValueError(f"parent_id {parent_id} must be one of {client}'s tasks")
    check_one_revision(conn, kind, sp, parent_id)
    queue.check_landing(conn, validated.get("follow_ups") or [], client, queue.lineage(conn, parent_id))
    sp.update({"from": BEN_DIRECT, **({"asked": asked} if asked else {})})
    from .db import ensure_commitments
    queue.ensure_routes(conn)
    queue.ensure_tags(conn)
    ensure_commitments(conn)
    ensure_deps(conn)
    ensure_promotions(conn)
    with savepoint(conn, "file_work"):
        tid = _id()
        t = now()
        conn.execute(
            """INSERT INTO tasks(id, parent_id, kind, title, spec, state, assigned_to, created_at,
                                 picked_up_at, pipeline_task_id)
               VALUES (?,?,?,?,?,'open',?,?,?,?)""",
            (tid, parent_id, kind, title.strip(), json.dumps(sp), client, t, t, pipeline_task_id or None),
        )
        _event(conn, tid, "picked_up", client)
        row = conn.execute("SELECT kind, state, assigned_to FROM tasks WHERE id=?", (tid,)).fetchone()
        out = _complete(conn, tid, row, validated)
    out.update({"kind": kind, "from": BEN_DIRECT,
                "next": "The board hands it back to Ben finished (review, promote, follow-ups tasked). "
                        "Do not message master."})
    if warnings := self_check_warnings(kind, validated):
        out["warnings"] = warnings
    out.update(_hand_back(conn, tid))
    return out


def _project(result: dict[str, Any], fields: list[str] | None) -> tuple[dict[str, Any], list[str]]:
    """The named fields, plus any names that aren't in the result.

    Silently dropping a misspelled field name reads as 'the teammate left it
    empty', which is the wrong conclusion and an expensive one to chase.
    """
    if not fields:
        return result, []
    return ({k: result[k] for k in fields if k in result},
            [k for k in fields if k not in result])


def get_task_result(
    conn: sqlite3.Connection, task_id: str, fields: list[str] | None = None,
    reader: str | None = None,
) -> dict[str, Any]:
    """The result, projected to `fields`.

    reader is the calling session's client key, as get_task takes it. When it
    is the lead (a session that is not a client), the read is recorded as
    result_read_at: that is the signal the minder uses for "result unread".
    A client reading a result is not the master acting on it, so it leaves
    the stamp alone.
    """
    row = conn.execute("SELECT id, kind, state, result, created_at, completed_at FROM tasks WHERE id=?",
                       (task_id,)).fetchone()
    if row is None:
        raise KeyError(f"unknown task '{task_id}'")
    if row["state"] != "open" and is_lead(conn, reader):
        conn.execute("UPDATE tasks SET result_read_at=? WHERE id=?", (now(), task_id))
    out: dict[str, Any] = {"task_id": row["id"], "kind": row["kind"], "state": row["state"]}
    _add_times(conn, out, row)
    if row["result"]:
        result = json.loads(row["result"])
        out["result"], unknown = _project(result, fields)
        if unknown:
            out["unknown_fields"] = unknown
            out["available_fields"] = sorted(result)
    else:
        out["result"] = None
        out["note"] = "still open; no result yet"
    return out


def _open_status(last_park: int | None, picked_up_at: int | None) -> str:
    """Where an open task stands: 'parked' (owed a re-dispatch), 'running'
    (the assignee has picked it up since any park) or 'open' (never picked up).

    A park at or after the last pickup means no one has resumed it yet.
    """
    if last_park is not None and (picked_up_at is None or last_park >= picked_up_at):
        return "parked"
    return "running" if picked_up_at is not None else "open"


def client_last_seen(conn: sqlite3.Connection, since: int) -> dict[str, int]:
    """Casefolded client key -> its latest API request since `since`.

    A pickup only says the client read the task once. Whether its session is
    still at it shows in the transcripts the usage ingest reads: any request
    whose cwd sits in the client's folder. Without this a task picked up and
    then dropped (a pause, a crash, a lost turn) read as running forever and
    the session sat idle with work queued behind it.
    """
    keys = client_keys(conn)
    out: dict[str, int] = {}
    for r in conn.execute(
        "SELECT cwd, MAX(ts) ts FROM requests WHERE ts >= ? AND cwd IS NOT NULL GROUP BY cwd", (since,)
    ):
        for part in PureWindowsPath(r["cwd"]).parts:
            k = part.casefold()
            if k in keys:
                out[k] = max(out.get(k, 0), r["ts"])
                break
    return out


def stalled_tasks(conn: sqlite3.Connection, now_ts: int) -> dict[str, int]:
    """Running tasks whose client has been silent MINDER_STALLED: id -> silent since.

    Silent since is the client's last request, or the pickup when there is
    none after it. A task picked up less than MINDER_STALLED ago is never
    stalled, so a fresh dispatch is not flagged before the ingest catches up.
    """
    cutoff = now_ts - MINDER_STALLED * 60
    rows = conn.execute(
        """SELECT t.id, t.assigned_to, t.picked_up_at, MAX(p.created_at) last_park
           FROM tasks t LEFT JOIN task_parks p ON p.task_id = t.id
           WHERE t.state='open' AND t.picked_up_at IS NOT NULL AND t.picked_up_at <= ?
           GROUP BY t.id""", (cutoff,)).fetchall()
    if not rows:
        return {}
    seen = client_last_seen(conn, min(r["picked_up_at"] for r in rows))
    out = {}
    for r in rows:
        if _open_status(r["last_park"], r["picked_up_at"]) != "running":
            continue
        last = max(seen.get((r["assigned_to"] or "").casefold(), 0), r["picked_up_at"])
        if last <= cutoff:
            out[r["id"]] = last
    return out


def client_keys(conn: sqlite3.Connection) -> set[str]:
    """Casefolded client keys: the wired list plus every assignee on the board."""
    from . import hours  # hours imports nothing of store's; keep it that way
    keys = {c.casefold() for c in hours.CLIENTS}
    keys.update(r[0].casefold() for r in conn.execute(
        "SELECT DISTINCT assigned_to FROM tasks WHERE assigned_to IS NOT NULL"))
    return keys


def is_lead(conn: sqlite3.Connection, reader: str | None) -> bool:
    """A named reader that is not a client is the lead (master). The reader
    is the session's folder name or COORD_CLIENT; the master's is neither a
    client key nor an assignee. An unnamed reader is nobody. The desk is not
    the lead either: it reads results to answer Ben, and its read must not
    tell the minder the worker has acted on them."""
    if not reader:
        return False
    r = reader.strip().casefold()
    return r != DESK and r not in client_keys(conn)


BOARD_WHAT = 120  # a loose end's what on coord_board; coord_list_follow_ups has it whole


def board(conn: sqlite3.Connection, loose_limit: int | None = None) -> dict[str, Any]:
    """Counts by kind and state, plus one line per open or failed task.

    No specs, no results, no titles. Cost grows with open work, not with
    history. Efficiency review 10 (2026-11-27): a live row is its id, kind,
    state, client and flags (detail on coord_get_task), and a loose end's
    `what` is cut at BOARD_WHAT chars (whole text on coord_list_follow_ups).
    That took a Master read from ~9k tokens to about half.
    """
    counts: dict[str, dict[str, int]] = {}
    for r in conn.execute("SELECT kind, state, COUNT(*) n FROM tasks GROUP BY kind, state"):
        counts.setdefault(r["kind"], {})[r["state"]] = r["n"]
    # A parked task is open, but it is not waiting to be started -- it is
    # waiting to be re-dispatched, and the master may have cleared its own
    # context since the client announced the park. If the board does not carry
    # that, the announcement was the only record of it and a lost message means
    # the task sits open forever. Which is the bug parking existed to fix.
    # Open tasks first: the cap is for old failures. Ordered by age alone, a
    # backlog of 50 failures pushed every new open task off the list and the
    # master could not see work it had created.
    stalled = stalled_tasks(conn, now())
    live = []
    for r in conn.execute(
        """SELECT t.id, t.kind, t.state, t.assigned_to,
                  MAX(p.created_at) last_park, t.picked_up_at
           FROM tasks t LEFT JOIN task_parks p ON p.task_id = t.id
           WHERE t.state IN ('open','failed')
           GROUP BY t.id ORDER BY t.state = 'failed', t.created_at LIMIT 50"""
    ):
        d = dict(r)
        status = _open_status(d.pop("last_park"), d.pop("picked_up_at"))
        if d["state"] == "open" and status == "parked":
            d["awaiting_redispatch"] = True
        elif d["state"] == "open" and status == "running":
            d["picked_up"] = True
            if d["id"] in stalled:
                d["stalled"] = True
        live.append(d)
    open_intents = conn.execute("SELECT COUNT(*) n FROM intents WHERE state='open'").fetchone()["n"]
    # Done is not finished when the result named next steps. Without this the
    # board reads "nothing open" while work remains. The cap used to be 30,
    # oldest first, and silent: once the operator's backlog passed it, every
    # new follow-up was invisible and the master had no id to resolve it by.
    # The total goes out with the list so a cut is never silent again.
    # A Ben item has no task: its client and intent are on the row.
    loose = [{k: v for k, v in dict(r).items() if v is not None or k != "intent_id"} for r in conn.execute(
        """SELECT f.id, f.task_id, COALESCE(t.assigned_to, f.client) client, f.who, f.what, f.intent_id
           FROM follow_ups f LEFT JOIN tasks t ON t.id = f.task_id
           WHERE f.state='open' ORDER BY f.created_at, f.idx LIMIT ?""",
        (LOOSE_ENDS_CAP if loose_limit is None else min(loose_limit, LOOSE_ENDS_CAP),))]
    for f in loose:
        if len(f["what"] or "") > BOARD_WHAT:
            f["what"] = f["what"][:BOARD_WHAT - 1].rstrip() + "…"
    loose_total = conn.execute("SELECT COUNT(*) n FROM follow_ups WHERE state='open'").fetchone()["n"]
    deferred = conn.execute("SELECT COUNT(*) n FROM follow_ups WHERE state='deferred'").fetchone()["n"]
    out: dict[str, Any] = {"tasks_by_kind": counts, "live": live, "loose_ends": loose,
                           "loose_ends_total": loose_total, "deferred_total": deferred}
    # When the list is cut, say where the rest sit, so a capped list never
    # reads as "caught up": counts by owner and by client, each a
    # coord_list_follow_ups filter away.
    if loose_total > len(loose):
        out["loose_ends_by_who"] = {r["who"] or "?": r["n"] for r in conn.execute(
            "SELECT trim(f.who) who, COUNT(*) n FROM follow_ups f WHERE f.state='open' "
            "GROUP BY lower(trim(f.who)) ORDER BY n DESC")}
        out["loose_ends_by_client"] = {r["client"] or "?": r["n"] for r in conn.execute(
            """SELECT COALESCE(t.assigned_to, f.client) client, COUNT(*) n
               FROM follow_ups f LEFT JOIN tasks t ON t.id = f.task_id
               WHERE f.state='open' GROUP BY 1 ORDER BY n DESC""")}
    out.update({
            "open_intents": open_intents, "as_of": now()})
    return out


def list_follow_ups(
    conn: sqlite3.Connection,
    task_id: str | None = None,
    client: str | None = None,
    who: str | None = None,
    limit: int | None = None,
    offset: int = 0,
    before: str | None = None,
) -> dict[str, Any]:
    """Open loose ends narrowed by source task, client and/or owner, newest first.

    `offset` skips that many; `before` (YYYY-MM-DD) keeps those created
    before that day, so the middle of a long list can be reached.

    created_at is whole seconds, so tasks finished in the same second are
    ordered by insertion; within a task, follow-ups keep their result order.

    board() caps its list oldest first, so once the backlog passes the cap the
    newest follow-ups have no visible id to resolve by. This is the way to them.
    """
    where, args = ["f.state='open'"], []
    if task_id:
        where.append("f.task_id=?")
        args.append(task_id)
    if client:
        where.append("lower(COALESCE(t.assigned_to, f.client))=lower(?)")
        args.append(client)
    if who:
        where.append("lower(trim(f.who))=lower(trim(?))")
        args.append(who)
    if before:
        import datetime as _dt
        day = _dt.datetime.strptime(before.strip(), "%Y-%m-%d")  # local midnight, like the board's dates
        where.append("f.created_at < ?")
        args.append(int(day.timestamp()))
    sql_where = " AND ".join(where)
    rows = [{k: v for k, v in dict(r).items() if v is not None or k != "intent_id"} for r in conn.execute(
        f"""SELECT f.id, f.task_id, COALESCE(t.assigned_to, f.client) client, f.who, f.what, f.intent_id
            FROM follow_ups f LEFT JOIN tasks t ON t.id = f.task_id
            WHERE {sql_where}
            ORDER BY f.created_at DESC,
                     (SELECT MAX(g.rowid) FROM follow_ups g WHERE g.task_id = f.task_id) DESC,
                     f.idx
            LIMIT ? OFFSET ?""",
        (*args, LOOSE_ENDS_CAP if limit is None else min(limit, LOOSE_ENDS_CAP), max(offset, 0)))]
    total = conn.execute(
        f"SELECT COUNT(*) n FROM follow_ups f LEFT JOIN tasks t ON t.id = f.task_id WHERE {sql_where}", args
    ).fetchone()["n"]
    out: dict[str, Any] = {"follow_ups": rows, "total": total}
    if task_id and not rows and conn.execute("SELECT 1 FROM tasks WHERE id=?", (task_id,)).fetchone() is None:
        out["note"] = f"unknown task '{task_id}'"
    return out


# -------------------------------------------------------------- decisions

DECISION_CAP = 200


def clip(head: str, items: list[str] | None = None, sep: str = ", ", cap: int = DECISION_CAP) -> str:
    """head plus as many items as fit in cap, then "+N more": a decision
    statement or because that names a list must still pass record_decision's
    cap (defer.reopen_due raised on every batch over ~8 ids, 2026-11-24)."""
    items = [str(i) for i in items or []]
    out = head
    for n, item in enumerate(items):
        piece = (sep if n else "") + item
        left = len(items) - n - 1
        tail = f" +{left} more" if left else ""
        if len(out) + len(piece) + len(tail) > cap:
            room = cap - len(out) - len(tail) - 1
            if n == 0 and room >= 20:  # never drop the only item that would show: shorten it
                return out + item[:room] + "…" + tail
            more = f" +{len(items) - n} more"
            return out[:cap - len(more)] + more
        out += piece
    return out if len(out) <= cap else out[:cap - 1] + "…"


def record_decision(
    conn: sqlite3.Connection,
    statement: str,
    because: str | None = None,
    task_id: str | None = None,
    supersedes: str | None = None,
) -> dict[str, Any]:
    for name, val in (("statement", statement), ("because", because)):
        if val and len(val) > DECISION_CAP:
            raise ValueError(f"{name} is {len(val)} chars; cap is {DECISION_CAP}")
    did = _id()
    conn.execute(
        "INSERT INTO decisions(id, task_id, statement, because, supersedes, created_at) "
        "VALUES (?,?,?,?,?,?)",
        (did, task_id, statement, because, supersedes, now()),
    )
    return {"decision_id": did}


def get_decisions(
    conn: sqlite3.Connection, task_id: str | None = None, include_superseded: bool = False,
    limit: int | None = None, since: str | None = None, query: str | None = None,
) -> list[dict[str, Any]]:
    """Standing decisions, oldest first. With limit, the newest `limit` of
    them (still oldest first within the page). since is anything
    task_list.parse_when reads (ISO date or time, today, 3d, epoch);
    query matches statement or because, case-insensitive."""
    where, args = _decision_filters(task_id, include_superseded, since, query)
    sql = "SELECT id, task_id, statement, because, created_at FROM decisions"
    if where:
        sql += " WHERE " + " AND ".join(where)
    if limit is None:
        return [dict(r) for r in conn.execute(sql + " ORDER BY created_at, rowid", args)]
    rows = [dict(r) for r in conn.execute(sql + " ORDER BY created_at DESC, rowid DESC LIMIT ?", (*args, limit))]
    rows.reverse()
    return rows


def count_decisions(
    conn: sqlite3.Connection, task_id: str | None = None, include_superseded: bool = False,
    since: str | None = None, query: str | None = None,
) -> int:
    where, args = _decision_filters(task_id, include_superseded, since, query)
    sql = "SELECT COUNT(*) n FROM decisions" + (" WHERE " + " AND ".join(where) if where else "")
    return conn.execute(sql, args).fetchone()["n"]


def _decision_filters(task_id, include_superseded, since, query):
    where, args = [], []
    if task_id:
        where.append("task_id = ?")
        args.append(task_id)
    if not include_superseded:
        where.append("id NOT IN (SELECT supersedes FROM decisions WHERE supersedes IS NOT NULL)")
    if since:
        # created_at is epoch seconds: an ISO string compared to it in SQL is
        # always greater, so `since` used to match nothing (fixed 2026-11-30).
        from .task_list import parse_when
        where.append("created_at >= ?")
        args.append(parse_when(since))
    if query:
        where.append("(lower(statement) LIKE ? OR lower(COALESCE(because,'')) LIKE ?)")
        q = f"%{query.lower()}%"
        args += [q, q]
    return where, args


def board_summary(conn: sqlite3.Connection) -> dict[str, Any]:
    """Counts only, for the desktop role. No specs, results, titles or ids."""
    counts: dict[str, dict[str, int]] = {}
    for r in conn.execute("SELECT kind, state, COUNT(*) n FROM tasks GROUP BY kind, state"):
        counts.setdefault(r["kind"], {})[r["state"]] = r["n"]
    open_intents = conn.execute("SELECT COUNT(*) n FROM intents WHERE state='open'").fetchone()["n"]
    return {"tasks_by_kind": counts, "open_intents": open_intents, "as_of": now()}


# ------------------------------------------------------------ split modules
# store.py was split by job (simplicity review S8). Every moved name is
# re-exported here, so `store.X` keeps working for callers and tests.
# Moved code reads patched names (tests monkeypatch them on this module)
# through `_store.X`, so a patch here still reaches it.
from .store_intents import (  # noqa: E402,F401
    BEN_ITEM_CLIENT_MAX,
    BEN_ITEM_REF_MAX,
    BEN_ITEM_WHAT_MAX,
    CLOSE_BECAUSE,
    CLOSE_SOURCES,
    DRAFT_SOURCES,
    HANDLING_NOTE,
    INTENT_FIELD_SOURCES,
    INTENT_HANDLING,
    NO_DRAFT_MAX,
    REPLY_HANDLING,
    REPLY_SOURCE,
    STATUS_HANDLING,
    STATUS_SOURCE,
    TEAMS_HANDLING,
    TEAMS_SOURCES,
    _COMMITMENT_HANDLING,
    _FIELD_KEYS,
    _FU_ID,
    _INTENT_FIELD,
    _STATUS_FIELD,
    _STATUS_FIELDS,
    _TEAMS_ENUMS,
    _TEAMS_FIELD,
    _TEAMS_KEYS,
    _check_fields,
    _check_teams,
    _insert_ben_item,
    auto_close_intents,
    auto_close_target,
    ben_item,
    intent_fields,
    list_intents,
    propose_intent,
    resolve_intent,
    status_request,
    teams_message,
)
from .store_views import (  # noqa: E402,F401
    FLEET_STATES,
    MANUAL_DELIVERY,
    _gist,
    activity,
    done_vs_created,
    fleet,
    operator_view,
)
from .store_deliverables import (  # noqa: E402,F401
    AUTO_BY,
    DELIVERABLE_EXT,
    DOCS_ROOT,
    FILE_EXT,
    GATED_DOD,
    REVIEW_BRIEF,
    REVIEW_ROUNDS,
    DRAFT_DONE,
    SENT,
    SET_ASIDE,
    STAGES,
    _ABS_RE,
    _DRAFT_ELEM,
    _DRAFT_TITLE,
    _DRAFT_WORD,
    _EMPTIED_P,
    _END,
    _EXT,
    _IN_DRAFTS,
    _NOT_FILE_PROMOTE,
    _OWED,
    _PROMOTE_ASK,
    _REL_RE,
    _REVISE_DROP,
    _SET_ASIDE,
    _SUPERSEDES,
    _clean_path,
    _client_since,
    _dod_checklist,
    _found,
    _named_files,
    _paths_in,
    _resolve,
    _reviews,
    _same_kind_chain,
    _split_paths,
    _stage,
    _strings,
    auto_promote,
    create_review,
    deliverable_path,
    deliverables,
    draft_replies,
    latest_review,
    mark_sent,
    next_round,
    notes_backlog,
    outlook_marks,
    promote,
    restate_files,
    review_owed,
    sent_matches,
    review_rounds,
    strip_draft_marks,
    task_detail,
    task_file,
    task_files,
    thread_subject,
)
from .store_followups import (  # noqa: E402,F401
    _dep,
    _met,
    _task_row,
    add_dep,
    blocking,
    clear_blocker,
    client_walk,
    next_for_client,
    remove_dep,
    resolve_follow_up,
    task_deps,
    waiting_on,
)
from .store_prompts import (  # noqa: E402,F401
    COMMENT_MAX,
    DESK,
    DESK_ACTIONS,
    DESK_STALE,
    DRAFT_HOW,
    OPERATOR_ACTIONS,
    OUTLOOK,
    OUTLOOK_ACTIONS,
    OUTLOOK_STALE,
    PAGE_ACTIONS,
    PROMPT_TTL,
    WAKE_AFTER,
    WAKE_EVERY,
    WORKER_STALE,
    _enqueue,
    _mark,
    _seen_at,
    _takes,
    claim_worker_wake,
    desk_live,
    feed_outlook,
    intent_for_go,
    mark_seen,
    mark_worker_woken,
    outlook_live,
    parked_tasks,
    queue_operator_prompt,
    queued_operator_prompts,
    take_operator_prompt,
    worker_live,
)
from .store_minder import (  # noqa: E402,F401
    MINDER_ENABLED,
    MINDER_EVERY,
    MINDER_FAILED,
    MINDER_HOLD,
    MINDER_IDS,
    MINDER_INTENTS,
    MINDER_LOOSE,
    MINDER_MAX,
    MINDER_PARKED,
    MINDER_SOON,
    MINDER_STALLED,
    MINDER_UNDELIVERED,
    MINDER_UNREAD,
    NOT_HOLD_PREFIXES,
    _DISPATCH_STMT,
    _MINDER_BATCH,
    _MINDER_LABELS,
    _env_minutes,
    _minder_body,
    _minder_owed,
    _new_direct,
    _owed,
    held_tasks,
    hold_lifted,
    minder_batch,
    minder_check,
    minder_last,
    minder_owed,
    minder_state,
    minder_status,
    minder_text,
    superseded_questions,
)
from .store_questions import (  # noqa: E402,F401
    AGENTS_ROOT,
    OPTIONS_MAX,
    OPTION_MAX,
    QUESTION_MAX,
    TRIAGE_LOG,
    _LOG_EMAIL,
    _LOG_INTENT_REF,
    _LOG_SKIPPED,
    _REPLY_DONE,
    _REPLY_OWED,
    _ensure_question_path,
    _question_doc,
    answer_prompt,
    close_question,
    current_question,
    present_question,
    question_file,
    triage_emails,
)
from .store_health import (  # noqa: E402,F401
    HEARTBEAT_KEY,
    HEARTBEAT_STALE,
    LOOP_ERROR_KEY,
    LOOP_ERROR_RECENT,
    TRIAGE_FAILED_RUNS,
    TRIAGE_LOG_DAYS,
    TRIAGE_QUIET,
    TRIAGE_WINDOW,
    _LOG_RUN,
    _LOG_RUN_ERROR,
    health,
    heartbeat,
    heartbeat_age,
    next_dispatch,
    record_loop_error,
    triage_runs,
    triage_trouble,
)
