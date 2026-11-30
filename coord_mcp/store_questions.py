"""Ben's questions: present, answer, close; email triage view. Re-exported by store."""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any
from . import store as _store
from .store_prompts import (  # noqa: F401
    OPERATOR_ACTIONS,
)


# ------------------------------------------------------------------ questions

QUESTION_MAX = 500
OPTION_MAX = 200
OPTIONS_MAX = 6
# Where a question's document may live: the master's own folder and the
# client folders. The dashboard serves that one file to a page, so a path
# elsewhere (a key, another user's profile) is refused when it is presented.
AGENTS_ROOT = Path(__file__).resolve().parents[2]


def _ensure_question_path(conn: sqlite3.Connection) -> None:
    """Add questions.path on first use, the way ensure_deps adds task_deps: a
    SCHEMA_VERSION bump would ping-pong a full init with every coord server
    still on the old code. Old code reads the column as an extra in q.*."""
    if "path" not in {r[1] for r in conn.execute("PRAGMA table_info(questions)")}:
        conn.execute("ALTER TABLE questions ADD COLUMN path TEXT")


def _question_doc(path: str | None) -> str | None:
    """The document a question is about, resolved, or None. Refuses a path
    that is not an existing file under AGENTS_ROOT or DOCS_ROOT."""
    if not path or not path.strip():
        return None
    p = Path(path.strip()).expanduser()
    if not p.is_absolute():
        raise ValueError(f"path must be absolute: {path!r}")
    p = p.resolve()
    if not any(p.is_relative_to(r.resolve()) for r in (_store.AGENTS_ROOT, _store.DOCS_ROOT)):
        raise ValueError(f"path must be under {_store.AGENTS_ROOT} or {_store.DOCS_ROOT}")
    if not p.is_file():
        raise ValueError(f"no file at {p}")
    return str(p)


def present_question(conn: sqlite3.Connection, question: str, options: list[str], task_id: str | None = None,
                     follow_up_id: str | None = None, recommended: int | None = None,
                     path: str | None = None) -> dict[str, Any]:
    """Store the question master is putting to Ben; it closes the one before.

    The band and the task page draw one button per option. A press sends a
    prompt built from this row, so the text master wrote here is the only
    text an answer can carry.

    With neither task_id nor follow_up_id it is board-wide, answered as
    "Answer on q<id>". `path` is the document behind it, linked from the band
    and Next up.
    """
    question = (question or "").strip()
    options = [str(o).strip() for o in options or []]
    if not question or len(question) > QUESTION_MAX:
        raise ValueError(f"question must be 1-{QUESTION_MAX} characters")
    if not 2 <= len(options) <= OPTIONS_MAX:
        raise ValueError(f"give 2-{OPTIONS_MAX} options")
    if any(not o or len(o) > OPTION_MAX for o in options):
        raise ValueError(f"each option must be 1-{OPTION_MAX} characters")
    if len(set(options)) != len(options):
        raise ValueError("options repeat")
    if recommended is not None and not 0 <= recommended < len(options):
        raise ValueError(f"recommended is an option index, 0-{len(options) - 1}")
    if follow_up_id:
        fu = conn.execute("SELECT task_id FROM follow_ups WHERE id=?", (follow_up_id,)).fetchone()
        if fu is None:
            raise KeyError(f"unknown follow-up '{follow_up_id}'")
        if task_id and task_id != fu["task_id"]:
            raise ValueError(f"follow-up '{follow_up_id}' belongs to "
                             + (f"task '{fu['task_id']}'" if fu["task_id"] else "no task (a Ben item)")
                             + f", not '{task_id}'")
        # A Ben item has no task; the follow-up alone keeps the question
        # from being board-wide, and its ref is the follow-up id.
        task_id = fu["task_id"]
    if task_id and not conn.execute("SELECT 1 FROM tasks WHERE id=?", (task_id,)).fetchone():
        raise KeyError(f"unknown task '{task_id}'")
    doc = _question_doc(path)
    _ensure_question_path(conn)
    t = _store.now()
    # Superseded, not answered: the minder lists a board-wide one until a
    # decision cites q<id> (docs/ben-only-replies.md section 3).
    conn.execute("UPDATE questions SET superseded_at=? WHERE closed_at IS NULL AND superseded_at IS NULL", (t,))
    # task_id is NOT NULL in the table; '' is board-wide, and reads give None.
    cur = conn.execute(
        "INSERT INTO questions(task_id, follow_up_id, question, options, recommended, created_at, path) "
        "VALUES (?,?,?,?,?,?,?)",
        (task_id or "", follow_up_id, question, json.dumps(options), recommended, t, doc))
    return {"ok": True, "question_id": cur.lastrowid, "task_id": task_id or None,
            "follow_up_id": follow_up_id, "ref": follow_up_id or task_id or f"q{cur.lastrowid}", "path": doc}


def current_question(conn: sqlite3.Connection, task_id: str | None = None) -> dict[str, Any] | None:
    """The open question, with the prompt each option's button sends. None
    once it is answered or superseded, or its loose end was resolved anyway.
    With task_id, only if it is that task's."""
    r = conn.execute(
        "SELECT q.* FROM questions q LEFT JOIN follow_ups f ON f.id = q.follow_up_id "
        "WHERE q.closed_at IS NULL AND q.superseded_at IS NULL AND (q.follow_up_id IS NULL OR f.state = 'open') "
        "ORDER BY q.created_at DESC, q.id DESC LIMIT 1").fetchone()
    if r is None or (task_id and r["task_id"] != task_id):
        return None
    d = dict(r)
    d["task_id"] = d["task_id"] or None
    d.setdefault("path", None)  # a board that has never had a path column
    d["options"] = json.loads(d["options"])
    d["ref"] = d["follow_up_id"] or d["task_id"] or f"q{d['id']}"
    d["prompts"] = [OPERATOR_ACTIONS["answer"].format(ref=d["ref"], option=o, question=d["question"])
                    for o in d["options"]]
    return d


def answer_prompt(conn: sqlite3.Connection, question_id: Any, option: Any) -> tuple[str, str]:
    """(prompt text, task id) for option `option` of open question `question_id`."""
    try:
        qid, i = int(question_id), int(option)
    except (TypeError, ValueError):
        raise ValueError("answer needs a question id and an option number") from None
    q = current_question(conn)
    if q is None or q["id"] != qid:
        raise ValueError(f"question {qid} is not open: master has moved on or it was answered")
    if not 0 <= i < len(q["options"]):
        raise ValueError(f"question {qid} has no option {i}")
    return q["prompts"][i], q["task_id"]


def question_file(conn: sqlite3.Connection, question_id: Any) -> Path | None:
    """The document question `question_id` was presented with, if it is still
    on disk. Only the stored path, never one a request names."""
    try:
        qid = int(question_id)
    except (TypeError, ValueError):
        return None
    _ensure_question_path(conn)
    r = conn.execute("SELECT path FROM questions WHERE id=?", (qid,)).fetchone()
    if r is None or not r["path"]:
        return None
    p = Path(r["path"])
    return p if p.is_file() else None


def close_question(conn: sqlite3.Connection, question_id: Any) -> bool:
    """Mark a question answered, so its buttons go. True if it was open."""
    try:
        qid = int(question_id)
    except (TypeError, ValueError):
        return False
    return conn.execute("UPDATE questions SET closed_at=? WHERE id=? AND closed_at IS NULL",
                        (_store.now(), qid)).rowcount == 1


# The hourly-triage routine's per-run log: one markdown file a day, one
# "- email ..." line per message it read and did not turn into an intent.
TRIAGE_LOG = Path(__file__).resolve().parents[2] / "hourly" / "log"
_LOG_EMAIL = re.compile(
    r"^- email (?:(?P<date>\d{4}-\d{2}-\d{2}) )?(?P<time>\d{1,2}:\d{2})Z? (?P<sender>.+?) [—-] (?P<client>.+?) [—-] (?P<rest>.+)$")
_LOG_SKIPPED = re.compile(r"^- skipped(?: automated)?:\s*(?:automated\s*)?(?P<n>\d+)\s*(?P<what>.*)$")
_REPLY_OWED = re.compile(r"\bREPLY:|reply is Ben's|Ben to reply|Ben-only reply|(?<!no )reply owed", re.I)
# A dismissed email-reply intent whose note says the reply already went out.
_REPLY_DONE = re.compile(r"\banswered\b|\breplied\b|Ben's [^;.]*\b(?:mail|reply|email)\b|already (?:sent|answered)", re.I)
# A log line's pointer to the intent it raised: "intent <id>", "-> email-reply <id>".
_LOG_INTENT_REF = re.compile(r"\b(?:intent|email(?:-[a-z]+)?) ([0-9a-f]{12})\b")


def triage_emails(conn: sqlite3.Connection, days: int = 7, log_dir: Path | None = None,
                  client: str | None = None) -> dict[str, Any]:
    """Every email the triage routine reviewed, what it did, and what Ben owes.

    Two sources, one list: email intents on the board (turned into tasks or
    dismissed with a note), and the triage log's lines for mail it read and
    only noted. Follow-up is what Ben owes: an open loose end addressed to him
    on the intent's tasks or their children, or a reply the triage flagged.
    """
    import datetime as dt
    log_dir = log_dir or TRIAGE_LOG
    t = _store.now()
    cutoff = t - days * 86400
    out: list[dict[str, Any]] = []

    ben: dict[str, list[str]] = {}
    items: dict[str, list[str]] = {}  # Ben items (no task), by intent
    for f in conn.execute("SELECT task_id, intent_id, what FROM follow_ups WHERE state='open' "
                          "AND lower(trim(who))='ben' ORDER BY created_at, idx"):
        if f["task_id"]:
            ben.setdefault(f["task_id"], []).append(f["what"])
        elif f["intent_id"]:
            items.setdefault(f["intent_id"], []).append(f["what"])
    # A Ben item resolved since: the ask is settled, so the dismissal is not a gap.
    settled = {r["intent_id"] for r in conn.execute(
        "SELECT intent_id FROM follow_ups WHERE task_id IS NULL AND intent_id IS NOT NULL AND state != 'open'")}
    intent_ids: set[str] = set()
    raised: set[str] = set()  # summaries of intents Ben raised from noted log lines
    # email-status and email-reply are inbound asks too; before 11-13 only
    # 'email' was listed, so a dismissed only-Ben reply never showed here.
    for r in conn.execute("""SELECT id, summary, source, context, state, created_at, task_ids, note FROM intents
                             WHERE source IN ('email', 'email-status', 'email-reply') AND created_at >= ?
                             ORDER BY created_at DESC""", (cutoff,)):
        intent_ids.add(r["id"])
        if "raised it from /intents" in (r["context"] or ""):
            raised.add(r["summary"].lower())
        ctx = r["context"] or ""
        m = re.search(r"\bfrom ([^;(]+)", ctx)
        recv = re.search(r"received (\d{4}-\d{2}-\d{2} \d{1,2}:\d{2}Z?)", ctx)
        head, _, rest = r["summary"].partition(":")
        tids = json.loads(r["task_ids"] or "[]")
        tasks = []
        owed: list[str] = []
        for tid in tids:
            row = conn.execute("SELECT id, title, state, assigned_to FROM tasks WHERE id=?", (tid,)).fetchone()
            if row is None:
                continue
            tasks.append({"id": row["id"], "title": row["title"], "state": row["state"]})
            fam = [tid] + [c["id"] for c in conn.execute("SELECT id FROM tasks WHERE parent_id=?", (tid,))]
            owed += [w for x in fam for w in ben.get(x, [])]
        if r["id"] in items:
            # The Ben item is the record of what he owes (docs/ben-only-replies.md);
            # it replaces the note heuristics below.
            owed[:0] = items[r["id"]]
        elif r["id"] in settled:
            pass
        elif _REPLY_OWED.search(ctx) or _REPLY_OWED.search(r["note"] or ""):
            owed.insert(0, "Reply to the sender (triage flagged it as yours).")
        elif (r["source"] == "email-reply" and r["state"] == "dismissed"
              and not _REPLY_DONE.search(r["note"] or "")):
            # An only-Ben reply dismissed with no task (an unwired client, as
            # Essex FDD-005 on 11-11) has no loose end, so nothing else keeps it.
            owed.insert(0, "Reply to the sender: only Ben can, and the intent was dismissed with no task.")
        out.append({
            "at": r["created_at"], "received": recv.group(1) if recv else None,
            "sender": m.group(1).strip() if m else "", "client": head.strip() if rest else "",
            "summary": rest.strip() or r["summary"], "action": r["state"], "intent_id": r["id"],
            "tasks": tasks, "note": r["note"], "owed": owed,
        })

    skipped: list[dict[str, Any]] = []
    if log_dir.is_dir():
        first = dt.date.fromtimestamp(cutoff)
        for f in sorted(log_dir.glob("*.md")):
            try:
                day = dt.date.fromisoformat(f.stem)
            except ValueError:
                continue
            if day < first:
                continue
            run = "00:00"
            for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("## "):
                    hm = re.search(r"\d{1,2}:\d{2}", line)
                    run = hm.group(0) if hm else run
                    continue
                if (s := _LOG_SKIPPED.match(line)) and int(s.group("n")):
                    skipped.append({"day": f.stem, "run": run, "n": int(s.group("n")),
                                    "what": s.group("what").strip(" .;:")})
                    continue
                e = _LOG_EMAIL.match(line)
                if not e:
                    continue
                rest = e.group("rest")
                ref = _LOG_INTENT_REF.search(rest)
                if ref and ref.group(1) in intent_ids:
                    continue  # the intent row already shows this email
                hh, mm = run.split(":")
                at = int(dt.datetime(day.year, day.month, day.day, int(hh), int(mm)).timestamp())
                desc = re.sub(r"^REPLY:\s*", "", rest)
                if f'{e.group("client")}: {desc}'.lower() in raised:
                    continue  # Ben raised an intent from this line; its row shows the email
                # An intent outside the window (raised earlier that day, or days
                # before a later email cited it) is not in intent_ids; read its
                # state from the board rather than calling it open.
                action = "noted"
                if ref:
                    st = conn.execute("SELECT state FROM intents WHERE id=?", (ref.group(1),)).fetchone()
                    action = "intent" if st is None or st["state"] == "open" else st["state"]
                out.append({
                    "at": at, "received": f'{e.group("date") or f.stem} {e.group("time")}',
                    "sender": e.group("sender"), "client": e.group("client"), "summary": desc,
                    "action": action, "intent_id": ref.group(1) if ref else None,
                    "tasks": [], "note": None,
                    "owed": ["Reply to the sender (triage flagged it as yours)."] if _REPLY_OWED.search(rest) else [],
                })
    if client:
        k = client.lower()
        out = [d for d in out if k in d["client"].lower()]
    out.sort(key=lambda d: -d["at"])
    return {"as_of": t, "days": days, "client": client, "emails": out, "skipped": skipped[::-1]}
