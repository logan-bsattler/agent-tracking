"""Operator prompts: what dashboard and band buttons queue for the master sessions. Re-exported by store."""

from __future__ import annotations

import sqlite3
from typing import Any
from .db import ensure_prompt_taker
from . import store as _store
from .store import (  # noqa: F401  (defined before store imports this module)
    _open_status,
)
from .store_intents import (  # noqa: F401
    propose_intent,
)


# ------------------------------------------------------------ operator prompts

# The prompts a dashboard or band button may queue for the master. Fixed text:
# a button picks one, it never writes one. Re-dispatch names a task the board
# says is parked, and nothing else.
OPERATOR_ACTIONS = {
    "next": "Next question: rebuild my queue from coord_board and present its head.",
    "board": ("Board check: run coord_board, dispatch whatever an agent can do (loose ends, "
              "awaiting_redispatch, intents), then reply Done / Next for you."),
    # Master's procedure is decision 026f568dc0c3: close what is already done
    # or moot in the world, on evidence, without asking Ben.
    "cleanup": ("Board cleanup: run the board cleanup procedure (decision 026f568dc0c3) -- verify open loose "
                "ends and stale tasks against outside evidence, close what is done or moot, fold duplicates, "
                "keep the rest -- then reply Done / Next for you."),
    "redispatch": ("Re-dispatch parked task {task_id} ({client}): check coord_get_decisions for a hold on it, "
                   "confirm the client's turn has stopped (get_session isRunning false), send the same dispatch "
                   "line, then read get_usage to confirm the clear."),
    "go": ("Go on task {task_id} ({client}: {title}): take the next step it needs now -- dispatch or "
           "re-dispatch it, task its open loose ends, or decide what is owed -- then reply Done / Next for you."),
    "answer": "Answer on {ref}: {option}\n\n(Your question: {question})",
    "intent": ("Go on intent {intent_id} ({summary}): decide what work it warrants -- write the spec, "
               "create and dispatch the task(s) and coord_resolve_intent with their ids, or dismiss it "
               "with a note -- then reply Done / Next for you."),
    # Ben's typed answers from /queue, several at once. {answers} is one
    # line per loose end, built from board rows and his text.
    "batch": ("Batch answers from /queue ({n}): handle each as Ben's answer on that loose end -- record the "
              "decision, resolve it, task what it calls for -- then reply Done / Next for you.\n{answers}"),
    "draft": ("Draft in Outlook: task {task_id} ({client}: {subject}): run `python -m coord_mcp.outlook "
              "{task_id}` for the {how}, wait for Outlook to autosave it to Drafts, never press Send, then reply "
              "Done / Next for you."),
    # Queued by the minder (minder_check), never by a page: {owed} is built
    # from board rows in minder_text.
    # Queued by direct.sweep, never by a page: a direct ask Ben gave the Desk
    # (or Duet, through the Desk) is finished. The Desk passes it on to him.
    "handback": ("Hand back to Ben: task {task_id} ({client}: {title}) is finished. {what} "
                 "Send him the result as a Duet reply (phone format, see Messages from Duet), "
                 "then reply Done."),
    "minder": ("Minder {hhmm}: master owes work -- {batch}{owed}. Run the Board check procedure for these "
               "ids only, then reply Done / Next for you."),
}
# The middle of the draft prompt: a reply all into the original's thread
# when the result names the message it answers, else a new message.
DRAFT_HOW = {
    True: ("search and body; in Outlook on the web in the Claude browser, follow its numbered steps: paste its "
           "exact search query from the Inbox with All folders (not a keyword search from Drafts), open the "
           "original, press Reply all, add any To/Cc it lists that Outlook left off, type the body above the "
           "quoted thread (both searches miss: use the compose URL it prints, and report NOT THREADED)"),
    False: "compose URL and body, open the URL in the Claude browser, type the body into the editor",
}
# Actions a page or the band may queue. The rest are the watcher's.
PAGE_ACTIONS = frozenset(k for k in OPERATOR_ACTIONS if k not in ("minder", "batch", "handback"))
COMMENT_MAX = 2000
PROMPT_TTL = 30 * 60  # an untaken click older than this is stale, not owed


def parked_tasks(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Open tasks awaiting re-dispatch, each with the prompt its button sends."""
    out = []
    for r in conn.execute(
        """SELECT t.id, t.title, t.assigned_to, COUNT(p.id) parks, MAX(p.created_at) last_park, t.picked_up_at
           FROM tasks t JOIN task_parks p ON p.task_id = t.id
           WHERE t.state = 'open' GROUP BY t.id ORDER BY last_park"""
    ):
        if _open_status(r["last_park"], r["picked_up_at"]) != "parked":
            continue
        client = r["assigned_to"] or "unassigned"
        out.append({"id": r["id"], "title": r["title"], "client": client, "parks": r["parks"],
                    "parked_at": r["last_park"],
                    "prompt": OPERATOR_ACTIONS["redispatch"].format(task_id=r["id"], client=client)})
    return out


def intent_for_go(conn: sqlite3.Connection, intent_id: str | None,
                  email: dict[str, str] | None = None) -> sqlite3.Row:
    """The intent a Go from /intents lands on. An open one as it is; a
    dismissed one reopened (Ben overrules the triage); a tasked one refused,
    since its tasks carry their own Go. With no id, an email the triage only
    noted becomes an untrusted intent first, so master has a board row to
    resolve or dismiss."""
    if intent_id:
        r = conn.execute("SELECT id, summary, state, note FROM intents WHERE id=?", (intent_id,)).fetchone()
        if r is None:
            raise ValueError(f"no intent {intent_id!r}")
        if r["state"] == "converted":
            raise ValueError(f"intent {intent_id!r} is already tasked; Go on its task instead")
        if r["state"] == "dismissed":
            was = f"; was: {r['note']}" if r["note"] else ""
            conn.execute("UPDATE intents SET state='open', resolved_at=NULL, task_ids=NULL, note=? WHERE id=?",
                         (f"reopened by Ben from /intents{was}", intent_id))
        return r
    e = {k: (email or {}).get(k, "").strip() for k in ("client", "sender", "summary", "received")}
    if not e["summary"]:
        raise ValueError("an intent id or the email's summary is needed")
    summary = (f'{e["client"]}: {e["summary"]}' if e["client"] else e["summary"])[:200]
    ctx = "; ".join(x for x in (f'from {e["sender"]}' if e["sender"] else "",
                                f'received {e["received"]}' if e["received"] else "",
                                "triage noted it without a task; Ben raised it from /intents") if x)
    iid = propose_intent(conn, summary, "email", context=ctx[:1000], origin="dashboard",
                         trust="untrusted")["intent_id"]
    return conn.execute("SELECT id, summary, state, note FROM intents WHERE id=?", (iid,)).fetchone()


def queue_operator_prompt(conn: sqlite3.Connection, action: str, task_id: str | None = None,
                          comment: str | None = None, question_id: Any = None,
                          option: Any = None, intent_id: str | None = None,
                          email: dict[str, str] | None = None) -> dict[str, Any]:
    """Queue one of OPERATOR_ACTIONS for the master. Refuses anything else.

    `comment` is Ben's own direction from the task page, appended verbatim.
    `answer` takes a question id and an option index, never the option text:
    the text comes from what master stored with coord_present_question.
    `intent` takes an intent id, or the email fields of a noted one (see
    intent_for_go); the result names the intent it landed on.
    """
    if action not in PAGE_ACTIONS:
        raise ValueError(f"unknown action {action!r}")
    comment = (comment or "").strip()
    if len(comment) > COMMENT_MAX:
        raise ValueError(f"comment over {COMMENT_MAX} characters")
    if action == "answer":
        text, task_id = _store.answer_prompt(conn, question_id, option)
        _store.close_question(conn, question_id)
    elif action == "intent":
        r = intent_for_go(conn, intent_id, email)
        intent_id, task_id = r["id"], None
        text = OPERATOR_ACTIONS["intent"].format(intent_id=r["id"], summary=r["summary"][:120])
    elif action == "go":
        r = conn.execute("SELECT id, title, assigned_to FROM tasks WHERE id=?", (task_id or "",)).fetchone()
        if r is None:
            raise ValueError(f"no task {task_id!r}")
        text = OPERATOR_ACTIONS["go"].format(task_id=r["id"], client=r["assigned_to"] or "unassigned",
                                             title=r["title"])
    elif action == "draft":
        from .outlook import draft as _draft
        d = _draft(conn, task_id or "")  # refuses anything but a finished draft_reply
        text = OPERATOR_ACTIONS["draft"].format(task_id=d["task_id"], client=d["client"] or "unassigned",
                                                subject=d["subject"][:120], how=DRAFT_HOW[d["reply_all"]])
        if d["attachments"]:  # the Claude browser cannot upload; Chrome can
            text += f" It has {len(d['attachments'])} attachment(s): do it in Chrome, as the output says."
    elif action == "redispatch":
        task = next((d for d in parked_tasks(conn) if d["id"] == task_id), None)
        if task is None:
            raise ValueError(f"task {task_id!r} is not awaiting re-dispatch")
        text = task["prompt"]
    else:
        task_id, text = None, OPERATOR_ACTIONS[action]
    if comment:
        text += "\n\nBen's direction: " + comment
    extra = {"intent_id": intent_id} if action == "intent" else {}
    return {**_enqueue(conn, action, task_id, text), **extra}


def _enqueue(conn: sqlite3.Connection, action: str, task_id: str | None, text: str,
             t: int | None = None) -> dict[str, Any]:
    """Insert one prompt row, unless the same text is already queued live."""
    t = _store.now() if t is None else t
    dup = conn.execute(
        "SELECT id FROM operator_prompts WHERE taken_at IS NULL AND text = ? AND created_at >= ?",
        (text, t - PROMPT_TTL)).fetchone()
    if dup:
        return {"ok": True, "id": dup["id"], "duplicate": True}
    cur = conn.execute("INSERT INTO operator_prompts(action, task_id, text, created_at) VALUES (?,?,?,?)",
                       (action, task_id, text, t))
    return {"ok": True, "id": cur.lastrowid, "duplicate": False}


# Master runs as two sessions. The worker (the agents folder itself) does the
# board work and clears itself often; the desk (Master - Desk, in agents\desk)
# is the one Ben talks to and clears by hand. Prompts that ask Ben something or
# carry his answer go to the desk, the rest to the worker. The desk's mod polls
# every 10s; a desk not seen for DESK_STALE seconds is closed, and the worker
# takes everything again, so a press never waits on a session nobody opened.
DESK = "desk"
DESK_ACTIONS = frozenset({"next", "answer", "batch", "handback"})
# Desk-only: the worker never takes these, even with the desk closed, and
# they never go stale. A hand-back is for Ben through the Desk and Duet; it
# waits for the Desk to open (Ben, 2026-12-11).
DESK_ONLY = frozenset({"handback"})
DESK_STALE = 60

# A third session, Master - Outlook (agents\outlook, Ben 2026-12-01), types
# every Outlook draft so drafting does not hold up the worker: Ben's Draft in
# Outlook presses and the drafts the board owes unasked (feed_outlook). Same
# rule as the desk: while it is not seen for OUTLOOK_STALE seconds the worker
# takes its prompts again.
OUTLOOK = "outlook"
OUTLOOK_ACTIONS = frozenset({"draft"})
OUTLOOK_STALE = 60
OUTLOOK_HOLD = 4 * 3600  # a taken draft is in progress this long before it is fed again
_SEEN_KEY = {DESK: "desk_seen", OUTLOOK: "outlook_seen"}  # anything else is the worker


# The worker's poll runs inside its own process, and that process is gone
# after a self-clear or a long idle: nothing then takes its prompts until
# something outside wakes it. Its polls are recorded as worker_seen, and the
# desk, which is always open, asks claim_worker_wake each tick and wakes the
# worker when its oldest prompt has waited WAKE_AFTER with no poll in
# WORKER_STALE. One wake per WAKE_EVERY, so a wake still starting the worker
# is not sent again.
WORKER_STALE = 30  # three missed 10s polls
WAKE_AFTER = 60
WAKE_EVERY = 120


def _mark(conn: sqlite3.Connection, key: str, t: int) -> None:
    conn.execute("INSERT INTO meta(key, value) VALUES (?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(t)))


def _seen_at(conn: sqlite3.Connection, key: str) -> int | None:
    r = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return int(r["value"]) if r else None


def desk_live(conn: sqlite3.Connection, t: int | None = None) -> bool:
    seen = _seen_at(conn, "desk_seen")
    return seen is not None and seen >= (_store.now() if t is None else t) - DESK_STALE


def outlook_live(conn: sqlite3.Connection, t: int | None = None) -> bool:
    seen = _seen_at(conn, "outlook_seen")
    return seen is not None and seen >= (_store.now() if t is None else t) - OUTLOOK_STALE


def worker_live(conn: sqlite3.Connection, t: int | None = None) -> bool:
    seen = _seen_at(conn, "worker_seen")
    return seen is not None and seen >= (_store.now() if t is None else t) - WORKER_STALE


def _takes(conn: sqlite3.Connection, taker: str, t: int) -> tuple[str, list[str]]:
    """The WHERE clause for the prompts `taker` may take now."""
    for side, acts in ((DESK, DESK_ACTIONS), (OUTLOOK, OUTLOOK_ACTIONS)):
        if taker == side:
            return f"AND action IN ({','.join('?' * len(acts))})", sorted(acts)
    gone = sorted({*DESK_ONLY, *(DESK_ACTIONS if desk_live(conn, t) else ()),
                   *(OUTLOOK_ACTIONS if outlook_live(conn, t) else ())})
    if gone:
        return f"AND action NOT IN ({','.join('?' * len(gone))})", gone
    return "", []


def _taker(taker: str) -> str:
    return taker if taker in _SEEN_KEY else "master"


def take_operator_prompt(conn: sqlite3.Connection, taker: str = "master") -> dict[str, Any] | None:
    """Claim the oldest live queued prompt for `taker`, or None. Stale ones are dropped.

    taker "desk" takes DESK_ACTIONS only and marks the desk live; "outlook"
    likewise with OUTLOOK_ACTIONS; "master" takes the rest, and theirs too
    while that session is not live, and marks the worker live."""
    t = _store.now()
    ensure_prompt_taker(conn)
    conn.execute("UPDATE operator_prompts SET taken_at = -1 WHERE taken_at IS NULL AND created_at < ? "
                 f"AND action NOT IN ({','.join('?' * len(DESK_ONLY))})", (t - PROMPT_TTL, *sorted(DESK_ONLY)))
    taker = _taker(taker)
    _mark(conn, _SEEN_KEY.get(taker, "worker_seen"), t)
    where, args = _takes(conn, taker, t)
    r = conn.execute("SELECT id, action, task_id, text FROM operator_prompts WHERE taken_at IS NULL "
                     f"{where} ORDER BY created_at, id LIMIT 1", args).fetchone()
    if r is None:
        return None
    if conn.execute("UPDATE operator_prompts SET taken_at = ?, taker = ? WHERE id = ? AND taken_at IS NULL",
                    (t, taker, r["id"])).rowcount != 1:
        return None  # another taker won it
    return dict(r)


def mark_seen(conn: sqlite3.Connection, taker: str = "master", t: int | None = None) -> None:
    """The mod's heartbeat while its session is mid-turn and takes no prompt:
    the process is alive, so the desk stays live and no wake is sent to a
    worker that is busy, not gone."""
    _mark(conn, _SEEN_KEY.get(_taker(taker), "worker_seen"), _store.now() if t is None else t)


def claim_worker_wake(conn: sqlite3.Connection, t: int | None = None,
                      stamp: bool = True) -> dict[str, Any] | None:
    """Whether the desk should wake the worker now, claiming the wake if so.

    {"id", "action", "waited"} for the oldest prompt the worker would take,
    when it has waited WAKE_AFTER seconds, the worker has not polled in
    WORKER_STALE, and no wake was claimed in the last WAKE_EVERY. Else None.
    The wake carries no prompt: the worker's own poll takes it once awake.

    stamp=False leaves worker_woken alone, for a caller that may fail to
    send (the worker-wake task): it stamps with mark_worker_woken once the
    send lands, so a refused send never reads as a wake."""
    t = _store.now() if t is None else t
    if worker_live(conn, t):
        return None
    woken = _seen_at(conn, "worker_woken")
    if woken is not None and woken > t - WAKE_EVERY:
        return None
    where, args = _takes(conn, "master", t)
    r = conn.execute("SELECT id, action, created_at FROM operator_prompts WHERE taken_at IS NULL "
                     f"AND created_at >= ? AND created_at <= ? {where} ORDER BY created_at, id LIMIT 1",
                     [t - PROMPT_TTL, t - WAKE_AFTER, *args]).fetchone()
    if r is None:
        return None
    if stamp:
        _mark(conn, "worker_woken", t)
    return {"id": r["id"], "action": r["action"], "waited": t - r["created_at"]}


def mark_worker_woken(conn: sqlite3.Connection, t: int | None = None) -> None:
    """Record a wake that was actually delivered (see claim_worker_wake stamp)."""
    _mark(conn, "worker_woken", _store.now() if t is None else t)


def queued_operator_prompts(conn: sqlite3.Connection, taker: str | None = None) -> int:
    """Live untaken prompts; with `taker`, only those it would take now."""
    t = _store.now()
    where, args = _takes(conn, taker, t) if taker else ("", [])
    return conn.execute("SELECT COUNT(*) n FROM operator_prompts WHERE taken_at IS NULL AND created_at >= ? "
                        + where, [t - PROMPT_TTL, *args]).fetchone()["n"]


def feed_outlook(conn: sqlite3.Connection, now_ts: int | None = None) -> dict[str, Any] | None:
    """Queue the next owed draft for Master - Outlook, one at a time.

    Only while that session is live (else the minder lists the drafts to the
    worker, as before). Nothing when a draft prompt is still untaken. A draft
    whose prompt was taken within OUTLOOK_HOLD is in progress, not owed again:
    the session takes prompts at once and drafts them in turn, so a backlog
    can wait well past PROMPT_TTL, and re-feeding it typed the same reply
    two to seven times (2026-12-01..02). A draft Draft in Outlook refuses
    (review gate, Ben's hold, a missing attachment) is skipped: /drafts
    shows why."""
    t = _store.now() if now_ts is None else now_ts
    from . import config
    if not config.toggle(conn, "auto_draft") or not outlook_live(conn, t):
        return None  # auto_draft off: only Ben's Draft in Outlook press queues a draft
    if conn.execute("SELECT 1 FROM operator_prompts WHERE action = 'draft' AND taken_at IS NULL "
                    "AND created_at >= ?", (t - PROMPT_TTL,)).fetchone():
        return None
    taken = {r["task_id"] for r in conn.execute(
        "SELECT task_id FROM operator_prompts WHERE action = 'draft' AND taken_at >= ?", (t - OUTLOOK_HOLD,))}
    from . import queue
    for tid in queue.undrafted(conn, t, _store.MINDER_UNREAD * 60):
        if tid in taken:
            continue
        try:
            return {"task_id": tid, **queue_operator_prompt(conn, "draft", tid)}
        except ValueError:
            continue
    return None
