"""Deliverables, reviews, promotion, draft replies and task files. Re-exported by store."""

from __future__ import annotations

from . import config
import email.utils
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from . import contracts
from .db import ensure_promotions
from . import store as _store
from .store import (  # noqa: F401  (defined before store imports this module)
    _id,
    client_keys,
    create_task,
    open_revision,
    parks,
    record_decision,
)


# ------------------------------------------------------------ deliverables

# Files a person opens, reviews or sends. Source code, harness output and .bak
# copies are the agent's working set, not deliverables.
DELIVERABLE_EXT = {".md", ".docx", ".xlsx", ".xlsm", ".csv", ".pdf", ".html", ".htm", ".pptx", ".zip", ".txt"}
DOCS_ROOT = Path.home() / "OneDrive - Logan Consulting" / "Documents"


def _clean_path(raw: str) -> str:
    """'work/x.md (report, per-group tables)' -> 'work/x.md'. Agents annotate
    pointers in prose after the path; the path is everything before that."""
    s = re.split(r"\s+(?:\(|—|--|l\.\d)", raw.strip(), maxsplit=1)[0]
    return s.strip().strip("`'\"").rstrip(".,;:")


_EXT_END = re.compile(r"\.[A-Za-z0-9]{1,5}$")


def _named_with_paren(part: str) -> bool:
    """'work/FDD-1009 Round-Trip (QAD-MAPS) - DRAFT.docx' is one file name;
    'work/x.md (report)' and 'a.csv (x) / b.md' are a path and a note. A ' ('
    belongs to the name when the text ends in an extension and the text
    before the ' (' does not."""
    part = part.strip()
    return " (" in part and bool(_EXT_END.search(part)) and not _EXT_END.search(part.split(" (", 1)[0])


def _split_paths(raw: str) -> list[str]:
    """One pointer can name several files: 'a.csv / .md', 'dir/a.md, b.csv',
    'a.html ; b.xlsx'. A bare extension reuses the previous stem; a bare name
    its directory. A string that is itself a file on disk stands whole: real
    names carry ' (' and ', ' too ('FDD-1416 ... (35.16.13.2 xxoosold2.p).docx').
    Total: never raises (a raise here 400'd the whole /deliverables page); a
    token it cannot expand stands as written."""
    try:
        if Path(raw.strip()).is_absolute() and Path(raw.strip()).is_file():
            return [raw.strip()]
    except (OSError, ValueError):  # NUL bytes, over-long names
        pass
    # 'a (3PL).docx ; b (x).docx': split on ' ; ' first so _clean_path does not
    # cut a real file name at its ' (' and drop every file after it.
    parts = re.split(r"\s+;\s+", raw.strip())
    toks: list[str] = []
    for part in parts:
        try:
            whole = len(parts) > 1 and Path(part).is_absolute() and Path(part).is_file()
        except (OSError, ValueError):
            whole = False
        whole = whole or _named_with_paren(part)
        toks += [part.strip()] if whole else re.split(r"\s*[,;]\s+|\s+[\/|]\s+", _clean_path(part) or part.strip())
    out: list[str] = []
    for tok in toks:
        tok = tok.strip()
        if not tok or "*" in tok:
            continue
        try:
            if out and re.fullmatch(r"\.[A-Za-z0-9]{1,8}", tok):  # '.md', not '.../x.md'
                prev = Path(out[-1])
                if prev.name:  # '.' and a drive root 'C:\' have no name to give a suffix
                    tok = str(prev.with_suffix(tok))
            elif out and len(Path(tok).parts) == 1 and len(Path(out[-1]).parts) > 1:
                tok = str(Path(out[-1]).parent / tok)
        except ValueError:
            pass
        out.append(tok)
    return out


def _resolve(path: str, client: str | None, root: Path) -> Path:
    """Absolute paths stand; relative ones are tried against the client's
    folder, the documents root and home, since agents write all three."""
    p = Path(path)
    if p.is_absolute():
        return p
    parts = p.parts
    if client and len(parts) > 1 and parts[0].lower() == client.lower():
        p = Path(*parts[1:])
    tries = [root / (client or "") / p, root / Path(path), root.parent / Path(path), Path.home() / Path(path)]
    return next((c for c in tries if c.is_file()), tries[0])


def deliverables(conn: sqlite3.Connection, days: int = 14, root: Path | None = None,
                 client: str | None = None) -> dict[str, Any]:
    """Files finished tasks produced, newest first, for the operator to track.

    Read from results already on the board (data_pull output_path, code_change
    files_changed, investigation pointers), so nothing new has to be reported.
    Each file carries the open follow-ups addressed to Ben on its task: the
    deliverable and what he owes on it, side by side.
    """
    root = root or _store.DOCS_ROOT
    t = _store.now()
    # A dod_review names the file it judged, not one it made.
    sql = """SELECT id, kind, title, assigned_to, result, completed_at FROM tasks
             WHERE state='done' AND kind != 'dod_review' AND completed_at >= ?"""
    args: list[Any] = [t - days * 86400]
    if client:
        sql += " AND assigned_to = ?"
        args.append(client)
    rows = conn.execute(sql + " ORDER BY completed_at DESC", args).fetchall()
    ben: dict[str, list[str]] = {}
    for f in conn.execute("SELECT task_id, what FROM follow_ups WHERE state='open' AND lower(trim(who))='ben' ORDER BY idx"):
        ben.setdefault(f["task_id"], []).append(f["what"])
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for r in rows:
        res = json.loads(r["result"] or "{}")
        raw = (([res["output_path"]] if res.get("output_path") else [])
               + ([res["path"]] if r["kind"] == "deliverable" and res.get("path") else [])
               + ([x for x in res.get("files") or [] if isinstance(x, str)] if r["kind"] == "deliverable" else [])
               + [f.get("path", "") for f in res.get("files_changed") or [] if isinstance(f, dict)]
               + [x for x in res.get("pointers") or [] if isinstance(x, str)])
        for path in [x for item in raw for x in _split_paths(item)]:
            if Path(path).suffix.lower() not in DELIVERABLE_EXT:
                continue
            full = _resolve(path, r["assigned_to"], root)
            key = str(full).lower()
            if key in seen:  # an older task touched the same file: newest wins
                continue
            seen.add(key)
            exists = full.is_file()
            out.append({"task_id": r["id"], "title": r["title"], "kind": r["kind"],
                        "client": r["assigned_to"] or "—", "name": full.name, "path": str(full),
                        "exists": exists, "size": full.stat().st_size if exists else None,
                        "completed_at": r["completed_at"], "ben": ben.get(r["id"], []),
                        **_stage(conn, r["id"], r["kind"], full)})
    ensure_promotions(conn)
    psql = ("SELECT p.*, t.title FROM promotions p JOIN tasks t ON t.id = p.task_id "
            "WHERE p.created_at >= ?" + (" AND p.client = ?" if client else "") + " ORDER BY p.created_at DESC, p.version DESC")
    for p in conn.execute(psql, args):
        dest = Path(p["dest"])
        exists = dest.is_file()
        out.append({"task_id": p["task_id"], "title": p["title"], "kind": "deliverable", "client": p["client"],
                    "name": dest.name, "path": str(dest), "exists": exists,
                    "size": dest.stat().st_size if exists else None, "completed_at": p["created_at"],
                    "ben": [], "stage": "final", "version": p["version"], "reviews": 0})
    return {"files": out, "days": days, "client": client, "as_of": t}


# Where a deliverable stands, as the dashboard labels it. Files from other
# kinds predate the review step: in progress, with nothing to promote.
STAGES = {"draft": "in progress", "review": "awaiting review", "changes": "changes requested",
          "escalated": "escalated to Ben", "approved": "approved, ready to promote",
          "stale": "changed since approval", "promoted": "promoted", "final": "final"}


def _reviews(conn: sqlite3.Connection, task_id: str) -> int:
    return conn.execute("SELECT COUNT(*) FROM tasks WHERE parent_id=? AND kind='dod_review' AND state='done'",
                        (task_id,)).fetchone()[0]


def latest_review(conn: sqlite3.Connection, task_id: str) -> dict[str, Any] | None:
    """The newest finished dod_review of a deliverable task, with its verdict."""
    r = conn.execute("SELECT id, result, completed_at FROM tasks WHERE parent_id=? AND kind='dod_review' "
                     "AND state='done' ORDER BY completed_at DESC, rowid DESC LIMIT 1", (task_id,)).fetchone()
    if r is None:
        return None
    return {"id": r["id"], "completed_at": r["completed_at"],
            "verdict": json.loads(r["result"] or "{}").get("verdict")}


# request_changes rounds before a chain stops revising and is accepted as
# is, with no Ben item (Ben, 2026-11-27: was 2, then a Ben item; second
# reviews were mostly version labels and checklist nits, 73 of 83 MAG).
REVIEW_ROUNDS = 4
GATED_DOD = {"code_change": "cvc-code", "draft_reply": "client-email"}
REVIEW_BRIEF = (
    "Independent definition-of-done review of task {parent} ({kind}). You did not write it. "
    "1. Read that task's spec (coord_get_task {parent}) and its result (coord_get_task_result {parent}, "
    "fields {fields}). 2. Read the file(s) under review and the checklist at dod_path. 3. Judge every "
    "checklist item in criteria BEFORE reading the producer's self_check, so it cannot steer you. "
    "4. Put each change needed in follow_ups with who = {client}. verdict approve when every item is met "
    "and every remaining finding is non-blocker (major or minor): list those in findings and follow_ups as "
    "notes for the next version; they do not open a new round. request_changes only for a blocker or an "
    "unmet item; escalate a judgement the checklist cannot settle."
)


def review_rounds(conn: sqlite3.Connection, task_id: str) -> int:
    """request_changes verdicts among the dod_reviews of this task and every
    task of its kind above it in the parent chain: each revision is a new
    task whose parent is the one it revises."""
    row = conn.execute("SELECT kind FROM tasks WHERE id=?", (task_id,)).fetchone()
    if row is None:
        return 0
    n, seen, tid = 0, set(), task_id
    while tid and tid not in seen:
        seen.add(tid)
        for (res,) in conn.execute("SELECT result FROM tasks WHERE parent_id=? AND kind='dod_review' "
                                   "AND state='done'", (tid,)):
            n += json.loads(res or "{}").get("verdict") == "request_changes"
        up = conn.execute("SELECT t.parent_id, p.kind FROM tasks t LEFT JOIN tasks p ON p.id = t.parent_id "
                          "WHERE t.id=?", (tid,)).fetchone()
        tid = up["parent_id"] if up and up["kind"] == row["kind"] else None
    return n


def _dod_checklist(client: str | None, dtype: str) -> str:
    """The checklist for a deliverable type: <client>/dod/<type>.md, falling
    back to the agents folder's dod/<type>.md. Neither on disk: the relative
    name, for the reviewer to resolve in its own folder."""
    for base in ([_store.DOCS_ROOT / client] if client else []) + [_store.AGENTS_ROOT]:
        p = base / "dod" / f"{dtype}.md"
        if p.is_file():
            return str(p)
    return f"dod/{dtype}.md"


def _given_checklist(client: str | None, dtype: str, given: str | None) -> str | None:
    """The checklist a spec's dod_path names, made to point at a file. A
    missing absolute path (C:/development/agents/dod/xlsx.md, kdd.md) falls
    back to the client's dod/ file of the same name, then the type's own
    checklist; None when none is on disk, so no review loops on a checklist
    nobody can read (Ben, 2026-12-03). A relative path stands: the reviewer
    resolves it in its own folder."""
    if not given:
        return _dod_checklist(client, dtype)
    path = _clean_path(given) or given.strip()
    try:
        p = Path(path)
        if not p.is_absolute() or p.is_file():
            return given
        for alt in ([_store.DOCS_ROOT / client / "dod" / p.name] if client else []):
            if alt.is_file():
                return str(alt)
    except (OSError, ValueError):
        return given
    found = _dod_checklist(client, dtype)
    return found if Path(found).is_absolute() else None


def review_owed(conn: sqlite3.Connection, task_id: str) -> dict[str, Any] | None:
    """The dod_review a finished task is owed, as create_task arguments, or
    None: not a finished deliverable or gated code/email, a review already
    exists (any state), or the round cap is reached (that goes to Ben)."""
    from . import gate
    r = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    if r is None or r["state"] != "done":
        return None
    result = json.loads(r["result"] or "{}")
    if not result.get("done"):
        return None
    if r["kind"] != "deliverable" and not (r["kind"] in GATED_DOD and gate.is_gated(conn, r)):
        return None
    if conn.execute("SELECT 1 FROM tasks WHERE parent_id=? AND kind='dod_review'", (task_id,)).fetchone():
        return None
    if review_rounds(conn, task_id) >= _store.REVIEW_ROUNDS:
        return None
    spec = json.loads(r["spec"] or "{}")
    client = r["assigned_to"]
    if r["kind"] == "deliverable":
        dtype = spec.get("deliverable_type") or result.get("deliverable_type") or "deliverable"
        dod = _given_checklist(client, dtype, spec.get("dod_path") or result.get("dod_path"))
        if dod is None:
            return {"no_checklist": spec.get("dod_path") or result.get("dod_path"), "deliverable_type": dtype}
        under = [result.get("path")] + list(result.get("files") or [])
        fields = '["path", "files", "deliverable_type", "dod_path", "self_check", "summary"]'
    else:
        dtype = GATED_DOD[r["kind"]]
        dod = spec.get("dod_path") or _dod_checklist(client, dtype)
        under = ([result.get("body_path"), *(result.get("attachments") or [])] if r["kind"] == "draft_reply"
                 else [f.get("path") for f in result.get("files_changed") or [] if isinstance(f, dict)])
        fields = ('["to", "cc", "subject", "body_path", "attachments", "summary"]' if r["kind"] == "draft_reply"
                  else '["summary", "files_changed", "tests", "notes"]')
    brief = REVIEW_BRIEF.format(parent=task_id, kind=r["kind"], fields=fields, client=client or "the client")
    return {"kind": "dod_review", "title": f"DoD review: {r['title']}"[:80], "assigned_to": client,
            "parent_id": task_id,
            "spec": {"review_of": task_id, "deliverable_type": dtype, "dod_path": dod,
                     "files": [p for p in under if p], "brief": brief, "created_by": "board (auto)"}}


def create_review(conn: sqlite3.Connection, task_id: str) -> dict[str, Any] | None:
    """Create the dod_review review_owed() says a task is owed; None if none.
    Called by complete_task, inside its transaction. Dispatching it stays
    master's (a review with no side session needs the primary cleared)."""
    owed = review_owed(conn, task_id)
    if owed is None:
        return None
    if "no_checklist" in owed:
        record_decision(conn, f"No review for {task_id}: checklist {owed['no_checklist']} is not on disk and no "
                              f"{owed['deliverable_type']} checklist exists"[:200],
                        because="a review needs a checklist it can read; draft one and have Ben approve it, "
                                "then review (Ben, 2026-12-03)", task_id=task_id)
        return None
    return create_task(conn, owed["kind"], owed["title"], owed["spec"], assigned_to=owed["assigned_to"],
                       parent_id=owed["parent_id"])


# A round's spec is the base's minus its own asks: 'changes', 'fixes' and
# 'ask' were done by the base, and copying them had the next round redo them
# (MAG 1d2a7b373e86, 2026-12-02: three 12-01 fixes redone from a stale list).
_REVISE_DROP = ("checkin_of", "created_by", "follow_up", "findings", "revises", "notes", "from",
                "instructions", "review_of", "changes", "fixes", "ask")


def next_round(conn: sqlite3.Connection, review_id: str) -> dict[str, Any] | None:
    """A dod_review that requests changes opens the next round (switch
    auto_revise): a task of the reviewed work's kind, parent = that work, the
    findings in its spec, and each client loose end of the review resolved
    with it. An open revision of the same work takes the findings instead.
    Past REVIEW_ROUNDS request_changes in the chain there is no new round:
    the work is accepted as is, behind a decision, with no Ben item.
    An approving review of a deliverable that leaves client loose ends (notes
    for the next version) opens no round: the notes are recorded on the work
    (direct.NEXT_VERSION) and reach its next revision's spec, or fold into a
    revision already open. Rec 4 (2026-11-30) opened a revision instead; its
    review approved with notes again and re-opened rounds on unchanged files
    up to 5 times (Ben, 2026-12-03, decision 3c9c3f62ea77).
    A direct ask's review is direct.autotask's. Returns what it did, or None."""
    from . import direct, queue
    if not config.fixed("auto_revise"):
        return None
    rv = conn.execute("SELECT * FROM tasks WHERE id=?", (review_id,)).fetchone()
    if rv is None or rv["kind"] != "dod_review" or rv["state"] != "done" or not rv["parent_id"]:
        return None
    result = json.loads(rv["result"] or "{}")
    verdict = result.get("verdict")
    if verdict not in ("request_changes", "approve") or direct.is_direct(conn, review_id):
        return None
    with_notes = verdict == "approve"
    base = conn.execute("SELECT * FROM tasks WHERE id=?", (rv["parent_id"],)).fetchone()
    if base is None or base["kind"] not in (("deliverable",) if with_notes else ("deliverable", *GATED_DOD)):
        return None
    clients = client_keys(conn)
    fus = [f for f in conn.execute("SELECT id, who, what FROM follow_ups WHERE task_id=? AND state='open' "
                                   "ORDER BY idx, rowid", (review_id,))
           if (f["who"] or "").strip().casefold() in clients]
    if with_notes and not fus:
        return None
    from .workflows.creators import claims
    if not all(claims(conn, f["id"], "next_round") for f in fus):  # toggle one_creator
        return None
    findings = [f["what"] for f in fus] or [
        f"{x.get('criterion')}: {x.get('note')}" for x in result.get("findings") or [] if isinstance(x, dict)]
    name = base["title"].removeprefix("Revise: ")
    if not with_notes and review_rounds(conn, base["id"]) >= _store.REVIEW_ROUNDS:
        lin = _same_kind_chain(conn, base["id"])
        reviews = [r for (r,) in conn.execute(
            "SELECT id FROM tasks WHERE kind='dod_review' AND state='done' AND parent_id IN "
            f"({','.join('?' * len(lin))}) ORDER BY completed_at", lin)]
        d = record_decision(conn, _store.clip(f"Round cap: {name} ({base['id']}) accepted as is after "
                                              f"{_store.REVIEW_ROUNDS} rounds; reviews ", reviews),
                            because=f"{_store.REVIEW_ROUNDS} request_changes rounds reached; no Ben item "
                                    "(Ben, 2026-11-27)", task_id=review_id)
        for f in fus:
            _store.resolve_follow_up(conn, f["id"], decision_id=d["decision_id"])
        return {"round_cap": True, "accepted": True, "decision_id": d["decision_id"]}
    live = (open_revision(conn, base["id"]) if base["kind"] == "deliverable" else
            (r["id"] if (r := conn.execute("SELECT id FROM tasks WHERE parent_id=? AND kind=? AND state='open' "
                                           "ORDER BY created_at LIMIT 1", (base["id"], base["kind"])).fetchone())
             else None))
    newer = conn.execute("SELECT id FROM tasks WHERE parent_id=? AND kind=? AND state='done' "
                         "ORDER BY completed_at DESC LIMIT 1", (base["id"], base["kind"])).fetchone()
    if newer and not live:
        # The review judged work a finished revision has already replaced: the
        # review is stale, not the newest work (Ben, 2026-12-03).
        d = record_decision(conn, _store.clip(f"Stale review: {review_id} judged {base['id']}, which {newer['id']} "
                                              "already revised; no round from it: ", findings, "; "),
                            because="a round needs a review of the newest revision", task_id=review_id)
        for f in fus:
            _store.resolve_follow_up(conn, f["id"], decision_id=d["decision_id"])
        return {"stale": True, "newer": newer["id"], "decision_id": d["decision_id"]}
    if with_notes and not live:
        from .direct import NEXT_VERSION
        d = record_decision(conn, _store.clip(f"{NEXT_VERSION}{base['id']}: ", findings, "; "),
                            because=f"approved with notes by review {review_id}; carried to the next "
                                    "version, not a new round (Ben, 2026-12-03)", task_id=base["id"])
        for f in fus:
            _store.resolve_follow_up(conn, f["id"], decision_id=d["decision_id"])
        return {"carried": True, "notes": True, "decision_id": d["decision_id"]}
    if live:
        record_decision(conn, f"Findings of review {review_id} folded into open revision {live}: "
                              + "; ".join(findings)[:1500],
                        because="one live revision per work item (MAG audit 2026-11-17)", task_id=live)
        for f in fus:
            _store.resolve_follow_up(conn, f["id"], task_id=live)
        return {"task_id": live, "folded": True, **({"notes": True} if with_notes else {})}
    spec = {k: v for k, v in json.loads(base["spec"] or "{}").items() if k not in _REVISE_DROP}
    spec.update({"findings": findings[:20], "created_by": f"board (auto): next round after review {review_id}",
                 "instructions": f"Revise task {base['id']}'s work to meet every finding of review {review_id}, "
                                 "starting from the newest revision on disk. Its earlier asks are done: redo none. "
                                 "Write in work/, never deliverables/."})
    if base["kind"] == "deliverable":
        spec["revises"] = base["id"]
        from .direct import version_notes
        if notes := version_notes(conn, base["id"]):
            spec["notes"] = notes[:5]
    new = create_task(conn, base["kind"], f"Revise: {name}"[:80], spec, assigned_to=base["assigned_to"],
                      parent_id=base["id"])
    tid = new["task_id"]
    for f in fus:
        _store.resolve_follow_up(conn, f["id"], task_id=tid)
    if with_notes:
        record_decision(conn, f"Notes round: {base['kind']} {tid} revises {base['id']} with the notes of "
                              f"approving review {review_id}",
                        because="approve with notes becomes one revision task (automation review rec 4; "
                                "switch auto_revise)", task_id=tid)
    else:
        record_decision(conn, f"Next round: {base['kind']} {tid} revises {base['id']} per review {review_id}",
                        because="request_changes opens the next round (switch auto_revise)", task_id=tid)
    return {"task_id": tid, "kind": base["kind"], "follow_ups": [f["id"] for f in fus],
            **({"notes": True} if with_notes else {})}


def notes_backlog(conn: sqlite3.Connection, apply: bool = False) -> list[dict[str, Any]]:
    """Run next_round over finished approving reviews of deliverables that
    still hold open loose ends (rec 4's backlog). Without apply everything is
    rolled back: a dry run. Returns one row per review that would act."""
    ids = [r["id"] for r in conn.execute(
        "SELECT r.id FROM tasks r JOIN tasks b ON b.id = r.parent_id WHERE r.kind='dod_review' AND "
        "r.state='done' AND b.kind='deliverable' AND json_extract(r.result, '$.verdict')='approve' AND "
        "EXISTS (SELECT 1 FROM follow_ups f WHERE f.task_id=r.id AND f.state='open') ORDER BY r.completed_at")]
    out = []
    conn.execute("BEGIN")
    try:
        for rid in ids:
            if nxt := next_round(conn, rid):
                out.append({"review_id": rid, **nxt})
    finally:
        conn.execute("COMMIT" if apply else "ROLLBACK")
    return out


def _same_kind_chain(conn: sqlite3.Connection, task_id: str) -> list[str]:
    """task_id and every task of its kind above it in the parent chain."""
    out, tid = [], task_id
    kind = conn.execute("SELECT kind FROM tasks WHERE id=?", (task_id,)).fetchone()["kind"]
    while tid and tid not in out:
        out.append(tid)
        up = conn.execute("SELECT t.parent_id, p.kind FROM tasks t LEFT JOIN tasks p ON p.id = t.parent_id "
                          "WHERE t.id=?", (tid,)).fetchone()
        tid = up["parent_id"] if up and up["kind"] == kind else None
    return out


def _stage(conn: sqlite3.Connection, task_id: str, kind: str, path: Path) -> dict[str, Any]:
    if kind != "deliverable":
        from . import gate
        g = gate.stage(conn, task_id)  # CVC code and client emails: reviewed, never promoted
        out = {"stage": "draft", "reviews": 0} if g is None else {**g, "reviews": _reviews(conn, task_id)}
        if kind == "code_change":
            from . import proof
            if proof.active(conn):
                out["proof"] = proof.state(conn, task_id)  # the stepper's Run and check
        return out
    n = conn.execute("SELECT COUNT(*) FROM tasks WHERE parent_id=? AND kind='dod_review' AND state='done'",
                     (task_id,)).fetchone()[0]
    rev = latest_review(conn, task_id)
    if rev is None:
        return {"stage": "review", "reviews": n}
    stage = {"approve": "approved", "request_changes": "changes", "escalate": "escalated"}[rev["verdict"]]
    if stage == "approved":
        ensure_promotions(conn)
        # Each file of a multi-file deliverable is promoted on its own; a
        # workbook travels with its page, so any promotion covers it.
        srcs = {s.lower() for (s,) in conn.execute("SELECT src FROM promotions WHERE task_id=? AND review_id=?",
                                                   (task_id, rev["id"]))}
        if srcs and (str(path).lower() in srcs or path.suffix.lower() in (".xlsx", ".xlsm")):
            stage = "promoted"
        elif path.is_file() and int(path.stat().st_mtime) > rev["completed_at"]:
            stage = "stale"
    return {"stage": stage, "reviews": n, "review_id": rev["id"]}


def _named_files(result: dict[str, Any], client: str | None, root: Path) -> list[Path]:
    """Every file a deliverable result names: its path, then its files."""
    raw = [result.get("path") or ""] + [f for f in result.get("files") or [] if isinstance(f, str)]
    return [_resolve(p, client, root) for item in raw for p in _split_paths(item)]


_DRAFT_TITLE = re.compile(r"(<title[^>]*>)(.*?)(</title>)", re.I | re.S)
_DRAFT_WORD = re.compile(r"^\s*DRAFT\s*[-:–—|]\s*|\s*[-:–—|]\s*DRAFT\s*$|^\s*DRAFT\s*$")
_DRAFT_ELEM = re.compile(r"<(\w+)\b[^>]*\bclass=[\"'][^\"']*(?<![\w-])draft(?![\w-])[^\"']*[\"'][^>]*>.*?</\1\s*>",
                         re.I | re.S)
_EMPTIED_P = re.compile(r"[ \t]*<p\b[^>]*>\s*\x00\s*</p>[ \t]*\r?\n?", re.I)


def strip_draft_marks(html: str) -> str:
    """The client copy of a DRAFT page: 'DRAFT - ' (or ' - DRAFT') off its
    <title>, every element with class 'draft' (the badge) removed, and a <p>
    left empty by that removal dropped. The rest of the page is unchanged."""
    out = _DRAFT_TITLE.sub(lambda m: m.group(1) + _DRAFT_WORD.sub("", m.group(2)) + m.group(3), html, count=1)
    if out == html and not _DRAFT_ELEM.search(html):
        return html
    out = _DRAFT_ELEM.sub("\x00", out)
    return _EMPTIED_P.sub("", out).replace("\x00", "")


def promote(conn: sqlite3.Connection, task_id: str, root: Path | None = None,
            path: str | None = None, by: str = "Ben promoted it from /deliverables") -> dict[str, Any]:
    """Copy an approved deliverable into <client>/deliverables as <name>-vN.

    Ben's click on /deliverables, or the board itself when an approving
    dod_review lands (auto_promote); never an agent's: the client folder is
    what the client sees. Refused unless the task is a finished deliverable whose
    newest dod_review approves it and the file is unchanged since that review.
    Never overwrites: each promotion is a new version beside the last.
    `path` picks one file of a deliverable that names several (a batch of
    FDDs); without it the page, else the first file, is promoted.
    """
    import hashlib
    import shutil

    root = root or _store.DOCS_ROOT
    ensure_promotions(conn)
    r = conn.execute("SELECT kind, state, assigned_to, result FROM tasks WHERE id=?", (task_id,)).fetchone()
    if r is None:
        raise ValueError(f"no task {task_id!r}")
    if r["kind"] != "deliverable" or r["state"] != "done":
        raise ValueError("only a finished deliverable task can be promoted")
    rev = latest_review(conn, task_id)
    if rev is None or rev["verdict"] != "approve":
        raise ValueError("its newest dod_review does not approve it; review it first")
    from . import proof
    if code := proof.code_of(conn, task_id):  # Q5: no check-in, so Promote waits on the code's proof
        proof.require(conn, code, "Promote")
    client = r["assigned_to"]
    folder = root / (client or "")
    if not client or not folder.is_dir():
        raise ValueError(f"no client folder for {client!r} under {root}")
    # 'page.html ; book.xlsx' names both files: the page is the deliverable.
    named = _named_files(json.loads(r["result"]), client, root)
    if not named:
        raise ValueError("its result names no file")
    if path:
        src = next((p for p in named if str(p).lower() == str(Path(path)).lower()), None)
        if src is None:
            raise ValueError(f"{path} is not a file this deliverable names")
    else:
        src = next((p for p in named if p.suffix.lower() in (".html", ".htm")), named[0])
    if not src.is_file():
        raise ValueError(f"{src} is not on disk")
    if contracts.MARKDOWN.search(src.name):
        raise ValueError(f"{src.name} is Markdown: {contracts.FORMAT_RULE}. Revise it before promoting")
    # The workbook an HTML deliverable is backed by travels with it, under the
    # page's name: the one the result names, else the page's namesake.
    book = next((b for b in [p for p in named if p.suffix.lower() in (".xlsx", ".xlsm")]
                 + [src.with_suffix(x) for x in (".xlsx", ".xlsm")] if b.is_file()), None) \
        if src.suffix.lower() in (".html", ".htm") else None
    for f in [src] + ([book] if book else []):
        if int(f.stat().st_mtime) > rev["completed_at"]:
            raise ValueError(f"{f.name} changed after review {rev['id']} approved it; review it again")
    sha = hashlib.sha256(src.read_bytes()).hexdigest()
    same = conn.execute("SELECT dest, version FROM promotions WHERE task_id=? AND sha256=?",
                        (task_id, sha)).fetchone()
    if same:
        return {"ok": True, "duplicate": True, "dest": same["dest"], "version": same["version"]}
    out_dir = folder / "deliverables"
    out_dir.mkdir(exist_ok=True)
    stem = re.sub(r"[-_ ]+draft(?=$|[-_ ])", "", src.stem, flags=re.I) or src.stem
    # A source already named 'x-v1' (an agent's client copy) numbers as x, not x-v1-v1.
    stem = re.sub(r"-v\d+$", "", stem, flags=re.I) or stem
    v = 1
    while (out_dir / f"{stem}-v{v}{src.suffix}").exists() or (book and (out_dir / f"{stem}-v{v}{book.suffix}").exists()):
        v += 1
    dest = out_dir / f"{stem}-v{v}{src.suffix}"
    shutil.copy2(src, dest)
    if src.suffix.lower() in (".html", ".htm"):
        # The client copy carries no DRAFT marker (DoD 6.6): the filename loses
        # it above; the page's <title> and its DRAFT badge lose it here.
        text = src.read_text(encoding="utf-8")
        clean = strip_draft_marks(text)
        if clean != text:
            dest.write_text(clean, encoding="utf-8")
            shutil.copystat(src, dest)
    book_dest = out_dir / f"{stem}-v{v}{book.suffix}" if book else None
    if book:
        shutil.copy2(book, book_dest)
    pid = _id()
    conn.execute("INSERT INTO promotions(id, task_id, review_id, client, src, dest, version, sha256, created_at) "
                 "VALUES (?,?,?,?,?,?,?,?,?)", (pid, task_id, rev["id"], client, str(src), str(dest), v, sha, _store.now()))
    also = f" with {book_dest.name}" if book_dest else ""
    dec = record_decision(conn, f"Promoted {src.name} to {client}/deliverables as {dest.name}{also}"[:200],
                          f"dod_review {rev['id']} approved it; {by}"[:200], task_id)
    return {"ok": True, "duplicate": False, "promotion_id": pid, "dest": str(dest), "version": v,
            "decision_id": dec["decision_id"], **({"workbook": str(book_dest)} if book_dest else {})}


# A Ben loose end that only asks for the file Promote: closed once the board
# has promoted it. One that also asks for a send, a post or a QAD promotion
# (TEST/PROD) stays his: the send step is still the gate.
_PROMOTE_ASK = re.compile(r"\bpromot(e|es|ed|ing|ion)\b", re.I)
_NOT_FILE_PROMOTE = re.compile(r"\b(send|sends|sent|mail|email|post|posts|reply|DEVL|TEST|PROD|QSM|CVC|MIGR)\b")
AUTO_BY = "auto-promoted when it landed (auto_promote)"


def auto_promote(conn: sqlite3.Connection, review_id: str, root: Path | None = None) -> dict[str, Any] | None:
    """Promote the deliverable an approving dod_review judged, every file it
    names (a workbook beside a page travels with the page), through promote()
    and its refusals unchanged. All promoted: Ben's promote-only loose ends on
    the review and the deliverable close behind a decision citing the review.
    Any refused: a decision says why and his items stay. None when the review
    is not an approving one of a finished deliverable."""
    root = root or _store.DOCS_ROOT
    rv = conn.execute("SELECT parent_id, result FROM tasks WHERE id=? AND kind='dod_review' AND state='done'",
                      (review_id,)).fetchone()
    if rv is None or not rv["parent_id"] or json.loads(rv["result"] or "{}").get("verdict") != "approve":
        return None
    tid = rv["parent_id"]
    d = conn.execute("SELECT kind, state, assigned_to, result FROM tasks WHERE id=?", (tid,)).fetchone()
    if d is None or d["kind"] != "deliverable" or d["state"] != "done":
        return None
    named = _named_files(json.loads(d["result"] or "{}"), d["assigned_to"], root)
    page = any(p.suffix.lower() in (".html", ".htm") for p in named)
    targets, seen = [], set()
    for p in named:
        if (page and p.suffix.lower() in (".xlsx", ".xlsm")) or str(p).lower() in seen:
            continue
        seen.add(str(p).lower())
        targets.append(p)
    promoted, refused = [], []
    for p in targets or [None]:
        try:
            r = promote(conn, tid, root=root, path=str(p) if p and len(targets) > 1 else None, by=AUTO_BY)
            promoted.append({"dest": r["dest"], "version": r["version"], "duplicate": r["duplicate"]})
        except ValueError as e:
            refused.append(str(e))
    if refused:
        dec = record_decision(conn, f"Auto-promote refused for deliverable {tid}: {refused[0]}"[:200],
                              f"dod_review {review_id} approved it; Promote on /deliverables stays Ben's", tid)
        return {"ok": False, "task_id": tid, "promoted": promoted, "refused": refused,
                "decision_id": dec["decision_id"]}
    from . import queue
    closed = []
    for f in conn.execute("SELECT id, task_id, who, what FROM follow_ups WHERE state='open' AND task_id IN (?,?)",
                          (review_id, tid)).fetchall():
        if queue.is_ben(f["who"]) and _PROMOTE_ASK.search(f["what"]) and not _NOT_FILE_PROMOTE.search(f["what"]):
            closed.append(f["id"])
    dec = None
    if closed:
        dec = record_decision(conn, f"Auto-promoted: Ben loose end(s) {', '.join(closed)} closed, "
                                    f"deliverable {tid} promoted"[:200],
                              f"dod_review {review_id} approved it; auto_promote (Ben, 2026-11-15)", tid)
        for fid in closed:
            _store.resolve_follow_up(conn, fid, decision_id=dec["decision_id"])
    return {"ok": True, "task_id": tid, "promoted": promoted, "closed": closed,
            **({"decision_id": dec["decision_id"]} if dec else {})}


def restate_files(conn: sqlite3.Connection, task_id: str, paths: list[str],
                  root: Path | None = None) -> dict[str, Any]:
    """Replace a finished deliverable's pattern path with the files it meant.

    For results written before the placeholder rule: 'FDD-<1413|1414> <title>
    - DRAFT.docx' names nothing, so nothing could be promoted. The first file
    becomes `path`, the rest `files`. Every file must exist, and the old path
    is kept in a decision. Reviews and completed_at are untouched, so the stage
    still follows the review that approved these files.
    """
    root = root or _store.DOCS_ROOT
    r = conn.execute("SELECT kind, state, assigned_to, result FROM tasks WHERE id=?", (task_id,)).fetchone()
    if r is None or r["kind"] != "deliverable" or r["state"] != "done":
        raise ValueError("only a finished deliverable task can have its files restated")
    if not paths:
        raise ValueError("name at least one file")
    full = [_resolve(p, r["assigned_to"], root) for p in paths]
    gone = [str(p) for p in full if not p.is_file()]
    if gone:
        raise ValueError(f"not on disk: {'; '.join(gone)}")
    res = json.loads(r["result"])
    old = res.get("path") or ""
    res["path"], res["files"] = str(full[0]), [str(p) for p in full[1:]]
    contracts.validate("deliverable", res)  # the placeholder and Markdown rules hold for the restatement too
    conn.execute("UPDATE tasks SET result=? WHERE id=?", (json.dumps(res), task_id))
    dec = record_decision(conn, f"Restated deliverable {task_id} files: {len(full)} named in place of {old}"[:200],
                          "the result named a pattern, not files; paths found and checked on disk", task_id)
    return {"ok": True, "task_id": task_id, "files": [str(p) for p in full], "decision_id": dec["decision_id"]}


def _client_since(conn: sqlite3.Connection, task_id: str, reply_date: str | None) -> tuple[int, str]:
    """How long the client has waited on this reply: since the email it
    answers (`reply_date`) when that parses, else since the work on it began,
    the oldest task up its parent chain."""
    if reply_date:
        s = reply_date.strip()
        for parse in (lambda x: datetime.fromisoformat(x.replace("Z", "+00:00")),
                      email.utils.parsedate_to_datetime):
            try:
                d = parse(s)
                return int((d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()), "email"
            except (TypeError, ValueError, IndexError):
                pass
    since, seen, tid = None, set(), task_id
    while tid and tid not in seen:
        seen.add(tid)
        r = conn.execute("SELECT parent_id, created_at FROM tasks WHERE id=?", (tid,)).fetchone()
        if r is None:
            break
        since, tid = r["created_at"], r["parent_id"]
    return int(since or _store.now()), "task"


# What a decision on a draft_reply says about its Outlook draft. The latest
# decision that matches one of these wins, so a hold that is later lifted
# ("Draft X to Outlook now") reads as owed again. Anything else that merely
# mentions drafts and Outlook (a handoff listing "owed: Outlook draft of X",
# "only X goes to Outlook") says nothing about where the draft is: before
# 2026-11-16 a plain "draft" + "outlook" substring test read those as already
# in Drafts, so the minder never listed them.
_IN_DRAFTS = re.compile(r"\bdrafted (?:in)?to (?:ben's )?outlook\b|\b(?:is|are|now|already) in (?:ben's )?outlook drafts\b"
                        r"|\boutlook draft (?:for \w+ )?(?:now|already) (?:addressed|saved|exists)\b"
                        # One Outlook draft answering several tasks (2026-11-17: "covered by <id>
                        # Outlook draft" did not count, so the minder re-listed it and master made
                        # a fourth DEV-124 draft).
                        r"|\bcovered by (?:task )?[0-9a-f]{12}\b|\bsame outlook draft as\b"
                        r"|\bno second (?:outlook )?draft\b", re.I)
_SET_ASIDE = re.compile(r"^(?:hold|drop|do not|don't|no outlook draft)\b|\b(?:do not|don't|never) draft\b"
                        r"|\bout of outlook\b|\bhold (?:the )?outlook draft|\bnot email\b", re.I)
_OWED = re.compile(r"^(?:retry )?draft\b[^.;]*\boutlook\b", re.I)
_SUPERSEDES = re.compile(r"\b([0-9a-f]{12}) supersedes ([0-9a-f]{12})\b", re.I)
# Ben's own reply went out on the thread (mark_sent). Nothing is owed after
# that, whatever the draft's mark was: set aside, in Drafts or never typed.
_SENT = re.compile(r"\breply sent by ben\b", re.I)
SET_ASIDE = "set_aside"
SENT = "sent"
DRAFT_DONE = ("drafted", SET_ASIDE, SENT)  # nothing more for master to type


def outlook_marks(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """{task id: {mark, decision, at, statement}} for draft_reply tasks whose
    decisions say where the Outlook draft stands: mark "drafted" (it is in
    Ben's Drafts), SET_ASIDE (held, dropped or superseded: not owed) or
    "owed" (a decision that lifts an earlier hold). Latest decision wins,
    except SENT (Ben's reply went out on the thread): nothing undoes that.
    A draft revised by a newer draft_reply child is set aside too."""
    marks: dict[str, dict[str, Any]] = {}
    for r in conn.execute("SELECT id, task_id, statement, created_at FROM decisions "
                          "WHERE task_id IS NOT NULL AND lower(statement) LIKE '%outlook%' "
                          "OR lower(statement) LIKE '% supersedes %' ORDER BY created_at, rowid"):
        st = r["statement"] or ""
        rec = {"decision": r["id"], "at": r["created_at"], "statement": st}
        for _, old in _SUPERSEDES.findall(st):
            if marks.get(old.lower(), {}).get("mark") != SENT:
                marks[old.lower()] = {**rec, "mark": SET_ASIDE}
        if not r["task_id"] or "outlook" not in st.lower():
            continue
        mark = (SENT if _SENT.search(st) else "drafted" if _IN_DRAFTS.search(st)
                else SET_ASIDE if _SET_ASIDE.search(st) else "owed" if _OWED.search(st) else None)
        if mark and marks.get(r["task_id"], {}).get("mark") != SENT:
            marks[r["task_id"]] = {**rec, "mark": mark}
    for r in conn.execute("SELECT DISTINCT p.id, c.id cid, c.created_at FROM tasks p JOIN tasks c ON c.parent_id = p.id "
                          "WHERE p.kind = 'draft_reply' AND c.kind = 'draft_reply'"):
        if marks.get(r["id"], {}).get("mark") not in ("drafted", "owed", SENT):
            marks[r["id"]] = {"decision": None, "at": r["created_at"], "mark": SET_ASIDE,
                              "statement": f"revised by draft {r['cid']}"}
    return marks


def draft_replies(conn: sqlite3.Connection, days: int = 30, client: str | None = None) -> dict[str, Any]:
    """Finished draft_reply tasks, in the order Ben works them.

    A draft sits between the agent that wrote it and Ben's Drafts folder, and
    the board already knows where: an untaken 'draft' prompt means master is
    about to type it, and the decision master records once it lands says it
    is in Drafts. Unworked ones come first, the client who has waited longest
    first, so one pass down the page empties the backlog in follow-up order;
    drafted ones follow, newest first, as a record.
    """
    from . import gate
    from .outlook import draft_from_result
    t = _store.now()
    sql = ("SELECT id, title, assigned_to, result, spec, completed_at FROM tasks "
           "WHERE kind = 'draft_reply' AND state = 'done' AND completed_at >= ?")
    args: list[Any] = [t - days * 86400]
    if client:
        sql += " AND assigned_to = ?"
        args.append(client)
    marks = outlook_marks(conn)
    landed = {k: {"decision": m["decision"], "at": m["at"]} for k, m in marks.items() if m["mark"] == "drafted"}
    gone = {k: {"decision": m["decision"], "at": m["at"], "statement": m["statement"]}
            for k, m in marks.items() if m["mark"] == SENT}
    aside = {k: m for k, m in marks.items() if m["mark"] == SET_ASIDE}
    live = {r["task_id"] for r in conn.execute(
        "SELECT task_id FROM operator_prompts WHERE action = 'draft' AND taken_at IS NULL "
        "AND created_at >= ?", (t - _store.PROMPT_TTL,)) if r["task_id"]}
    held_by = _store.waiting_on(conn)
    holds = _store.blocking(held_by)
    ben: dict[str, list[str]] = {}
    for f in conn.execute("SELECT task_id, what FROM follow_ups WHERE state='open' "
                          "AND lower(trim(who))='ben' ORDER BY idx"):
        ben.setdefault(f["task_id"], []).append(f["what"])
    out: list[dict[str, Any]] = []
    for r in conn.execute(sql + " ORDER BY completed_at DESC", args):
        res = json.loads(r["result"] or "{}")
        if not res.get("done"):
            continue
        try:
            d = draft_from_result(r["id"], r["assigned_to"], r["title"], res)
        except (KeyError, OSError):
            continue  # off-contract or unreadable: there is no draft to show
        out_by_ben = gone.get(r["id"])
        sent = landed.get(r["id"]) or out_by_ben  # out of master's hands either way
        g = gate.stage(conn, r["id"])
        unreviewed = g is not None and g["stage"] != "approved"
        try:  # the spec's reply_date when the result left it off
            spec = json.loads(r["spec"] or "{}") or {}
            spec_date, origin = spec.get("reply_date"), spec.get("from")
        except (ValueError, AttributeError):
            spec_date = origin = None
        since, since_from = _client_since(conn, r["id"], d["reply_date"] or spec_date)
        d.update({"client": r["assigned_to"] or "—", "completed_at": r["completed_at"],
                  "client_since": since, "client_since_from": since_from,
                  "summary": res.get("summary", ""), "ben": ben.get(r["id"], []),
                  "from": origin if isinstance(origin, str) else None,
                  "queued": r["id"] in live and not out_by_ben, "drafted": sent, "sent": out_by_ben,
                  "set_aside": (aside[r["id"]] if r["id"] in aside and not sent and r["id"] not in live
                                else None),
                  "waits_on": held_by.get(r["id"], []), "blocks": holds.get(r["id"], []),
                  "review": g and {**g, "label": STAGES[g["stage"]]},
                  "state": (SENT if out_by_ben else "drafted" if sent else "queued" if r["id"] in live
                            else SET_ASIDE if r["id"] in aside
                            else "missing" if not d["exists"] else "review" if unreviewed else "waiting")})
        from .queue import REPLY_LATE
        d["late"] = not sent and d["state"] != SET_ASIDE and t - since > REPLY_LATE
        out.append(d)
    rank = {"waiting": 0, "review": 0, "missing": 0, "queued": 0, "drafted": 1, SET_ASIDE: 1, SENT: 1}
    # A draft that waits on another follows every unworked one that does
    # not, so the walk reaches its blocker first.
    out.sort(key=lambda d: (rank[d["state"]], not rank[d["state"]] and bool(d["waits_on"]),
                            -d["completed_at"] if rank[d["state"]] else d["client_since"]))
    return {"drafts": out, "days": days, "client": client, "as_of": t,
            "open": sum(1 for d in out if d["state"] not in DRAFT_DONE),
            "late": sum(1 for d in out if d["late"])}


# ------------------------------------------------- Ben's own sent reply

# Reply prefixes Outlook and other clients put on a subject, any number deep.
_SUBJ_PREFIX = re.compile(r"^\s*(?:(?:re|fw|fwd|aw|wg)\s*(?:\[\d+\])?\s*:\s*)+", re.I)
# A Ben loose end on a draft that only asks him to send (or bin) it. His own
# reply on the thread settles it; a judgement item beside it stays open.
_SEND_ASK = re.compile(r"\b(?:send|discard)\b", re.I)
SENT_LOOKBACK_DAYS = 30


def thread_subject(subject: str | None) -> str:
    """A subject with its Re:/Fw: prefixes gone, case and spacing folded: the
    one key a draft and Ben's sent mail share (drafts keep no conversation id)."""
    return " ".join(_SUBJ_PREFIX.sub("", subject or "").split()).casefold()


def _addr(a: Any) -> str:
    """The bare address of `Name <a@b>` or `a@b`, folded."""
    s = str(a or "")
    return (s[s.find("<") + 1:s.rfind(">")] if "<" in s and ">" in s else s).strip().casefold()


def _ts(value: Any) -> int | None:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    try:
        d = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        try:
            d = email.utils.parsedate_to_datetime(str(value))
        except (TypeError, ValueError, IndexError):
            return None
    return int((d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp())


def sent_matches(conn: sqlite3.Connection, subject: str, sent_at: Any,
                 recipients: list[str] | None = None) -> list[dict[str, Any]]:
    """Finished draft_replies a mail Ben sent answers: same thread subject,
    and the email the draft replies to came before his send. With recipients
    (his To and Cc), the draft's own envelope must share at least one. A
    draft already marked sent is left out. RAID 685 (2026-12-03): Ben wrote
    his own replies, both drafts sat "set aside", and the board kept the fix
    on hold and the client "waiting" since 24 Nov."""
    key, at = thread_subject(subject), _ts(sent_at)
    if not key or at is None:
        raise ValueError("a sent reply needs a subject and a sent time (ISO 8601)")
    want = {_addr(a) for a in recipients or [] if _addr(a)}
    marks = outlook_marks(conn)
    out = []
    for r in conn.execute("SELECT id, title, assigned_to, spec, result, created_at FROM tasks "
                          "WHERE kind = 'draft_reply' AND state = 'done' AND completed_at >= ? ORDER BY created_at",
                          (at - SENT_LOOKBACK_DAYS * 86400,)):
        if marks.get(r["id"], {}).get("mark") == SENT:
            continue
        try:
            res = json.loads(r["result"] or "{}") or {}
            spec = json.loads(r["spec"] or "{}") or {}
        except ValueError:
            continue
        if not isinstance(res, dict) or not res.get("done") or thread_subject(res.get("subject")) != key:
            continue
        asked = _ts(res.get("reply_date") or (spec.get("reply_date") if isinstance(spec, dict) else None))
        if (asked if asked is not None else r["created_at"]) > at:
            continue  # the email it answers came after his send: his mail is not the answer
        if want:
            env = [*(res.get("to") or []), *(res.get("cc") or []), res.get("reply_from")]
            if not want & {_addr(a) for a in env if _addr(a)}:
                continue
        out.append({"task_id": r["id"], "client": r["assigned_to"], "title": r["title"],
                    "mark": marks.get(r["id"], {}).get("mark") or "not_drafted"})
    return out


def mark_sent(conn: sqlite3.Connection, task_id: str, msg: str, sent_at: Any) -> dict[str, Any]:
    """Ben's own reply on a draft's thread went out: record it on the draft
    (its Outlook mark becomes SENT, whatever it was), clear every task held
    on the draft being sent, and close his send-or-discard loose ends on it."""
    r = conn.execute("SELECT kind, state FROM tasks WHERE id=?", (task_id,)).fetchone()
    if r is None:
        raise KeyError(f"unknown task '{task_id}'")
    if r["kind"] != "draft_reply" or r["state"] != "done":
        raise ValueError(f"{task_id} is a {r['state']} {r['kind']}; only a finished draft_reply is sent")
    at = _ts(sent_at)
    if at is None or not (msg or "").strip():
        raise ValueError("mark_sent needs the sent mail's Outlook message id and its sent time")
    if outlook_marks(conn).get(task_id, {}).get("mark") == SENT:
        return {"ok": True, "task_id": task_id, "already": True, "decision_id": None, "cleared": 0, "resolved": []}
    when = datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%d %H:%MZ")
    d = record_decision(conn, f"{task_id} reply sent by Ben {when} on its thread (Outlook msg …{msg.strip()[-24:]}); "
                              "nothing left to draft, delete any copy in Outlook Drafts",
                        because="his own sent mail on the thread is the reply (RAID 685 fix, 2026-12-07)",
                        task_id=task_id)
    from .store_followups import clear_blocker, resolve_follow_up
    cleared = clear_blocker(conn, task_id)["cleared"]
    resolved = []
    for f in conn.execute("SELECT id, what FROM follow_ups WHERE task_id=? AND state='open' "
                          "AND lower(trim(who))='ben'", (task_id,)).fetchall():
        if _SEND_ASK.search(f["what"] or ""):
            resolve_follow_up(conn, f["id"], decision_id=d["decision_id"])
            resolved.append(f["id"])
    conn.commit()
    return {"ok": True, "task_id": task_id, "already": False, "decision_id": d["decision_id"],
            "cleared": cleared, "resolved": resolved}


def deliverable_path(conn: sqlite3.Connection, task_id: str, path: str, root: Path | None = None) -> Path | None:
    """The file behind a dashboard link, only if the board lists it. The
    server never opens a path just because a URL named it."""
    for d in deliverables(conn, days=3650, root=root)["files"]:
        if d["task_id"] == task_id and d["path"] == path and d["exists"]:
            return Path(d["path"])
    return None


# What a file path in a task's text can end in: deliverables plus the
# working set an agent names (source, scripts, data).
FILE_EXT = DELIVERABLE_EXT | {".docm", ".xls", ".p", ".i", ".w", ".cls", ".py", ".ps1", ".sh", ".json",
                              ".sql", ".log", ".xml", ".yaml", ".yml", ".js", ".ts", ".tsx", ".png", ".jpg"}
_EXT = "|".join(sorted((e[1:] for e in FILE_EXT), key=len, reverse=True))
_END = r"(?![\w/\\-])(?!\.\w)"  # the extension ends the name: not 'a.md/x', 'a.mdx' or 'a.md.bak'
# An absolute path may hold spaces ('OneDrive - Logan Consulting'), so it runs
# lazily from the drive or ~ to the first extension that ends a name.
_ABS_RE = re.compile(rf"(?:[A-Za-z]:|~)[\\/][^\"'<>|*?\n`]*?\.(?:{_EXT}){_END}", re.I)
_REL_RE = re.compile(rf"[\w.~-][^\s\"'<>|*?`,;()\[\]]*\.(?:{_EXT}){_END}", re.I)


def _found(raw: str, client: str | None, root: Path) -> tuple[str, Path]:
    raw = raw.rstrip(".,;:")
    p = Path(raw).expanduser() if raw.startswith("~") else _resolve(raw, client, root)
    return raw, p


def _paths_in(text: str, client: str | None, root: Path) -> list[tuple[str, Path]]:
    """File paths named in free text, each as (what the text says, where it is).

    A relative name with no folder counts only if it is on disk ('xmfagtcp.p'
    is usually a QAD program, not a local file). One that is not on disk may be
    the tail of a name with spaces in it ('Unapproved Documents/FDD x.docx'),
    so up to eight words before it are tried as well.
    """
    out: list[tuple[str, Path]] = []
    taken: list[tuple[int, int]] = []
    for m in _ABS_RE.finditer(text):
        out.append(_found(m.group(), client, root))
        taken.append(m.span())
    for m in _REL_RE.finditer(text):
        if any(a <= m.start() < b for a, b in taken):
            continue
        raw, p = _found(m.group(), client, root)
        if not p.is_file():
            words = text[:m.start()].split(" ")[:-1] if text[:m.start()].endswith(" ") else []
            for k in range(1, min(len(words), 8) + 1):
                if "\n" in " ".join(words[-k:]):
                    break
                cand = _found(" ".join(words[-k:]) + " " + raw, client, root)
                if cand[1].is_file():
                    raw, p = cand
                    break
        if p.is_file() or "/" in raw or "\\" in raw:
            out.append((raw, p))
    # 'work/x.md/.docx' names two siblings; the text links the first.
    for i, (raw, p) in enumerate(list(out)):
        m = re.fullmatch(r"(.+\.\w+)[\\/](\.\w+)", raw)
        if m:
            first = _found(m[1], client, root)
            out[i] = first
            out.append(("", first[1].with_suffix(m[2])))
    # Splitting can leave a bare name that is not on disk: prose, as above.
    return [(r, p) for r, p in out if p.is_file() or "/" in r or "\\" in r]


def _strings(v: Any):
    if isinstance(v, str):
        yield v
    elif isinstance(v, dict):
        for x in v.values():
            yield from _strings(x)
    elif isinstance(v, list):
        for x in v:
            yield from _strings(x)


def task_files(conn: sqlite3.Connection, task_id: str, root: Path | None = None) -> list[dict[str, Any]]:
    """Every file a task names, in its spec, result, parks and follow-ups,
    plus its deliverables: [{raw, path, exists}], one per distinct file.

    `raw` is the text as the task wrote it, so the page can link it in place;
    `path` is where it resolved. This list is also the whole of what the
    dashboard will open for that task."""
    root = root or _store.DOCS_ROOT
    r = conn.execute("SELECT spec, result, assigned_to FROM tasks WHERE id=?", (task_id,)).fetchone()
    if r is None:
        return []
    texts = [*_strings(json.loads(r["spec"] or "null")), *_strings(json.loads(r["result"] or "null"))]
    texts += [x["what"] for x in conn.execute("SELECT what FROM follow_ups WHERE task_id=?", (task_id,))]
    texts += [s for p in parks(conn, task_id) for s in _strings(p)]
    out: list[dict[str, Any]] = []
    seen: dict[str, dict[str, Any]] = {}
    for t in texts:
        for raw, p in _paths_in(t, r["assigned_to"], root):
            f = seen.get(str(p).lower())
            if f is None:
                f = seen[str(p).lower()] = {"raw": [], "path": str(p), "exists": p.is_file()}
                out.append(f)
            if raw and raw not in f["raw"]:
                f["raw"].append(raw)
    for d in deliverables(conn, days=3650, root=root)["files"]:
        if d["task_id"] == task_id and d["path"].lower() not in seen:
            out.append({"raw": [], "path": d["path"], "exists": d["exists"]})
    return out


def task_file(conn: sqlite3.Connection, task_id: str, path: str, root: Path | None = None) -> Path | None:
    """The file the dashboard may open for a task: only one that the task
    itself names and that is on disk. A path that merely arrives in a request
    ('..\\..\\secret', another task's file) is never opened."""
    for f in task_files(conn, task_id, root):
        if f["path"] == path:
            p = Path(path).resolve()
            return p if p.is_file() else None
    return None


def task_detail(conn: sqlite3.Connection, task_id: str, root: Path | None = None) -> dict[str, Any] | None:
    """Everything the board holds on one task, for the operator's drill-down.

    Deliberately not an MCP tool: the master reads results by named field and
    must not be handed a whole one. This is for a person reading a page.
    """
    r = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    if r is None:
        return None
    d = dict(r)
    d["spec"] = json.loads(d["spec"] or "null")
    d["result"] = json.loads(d["result"]) if d["result"] else None
    d["parks"] = parks(conn, task_id)
    from . import projects
    pid = projects.project_of(conn, task_id)
    d["project"] = None
    if pid:
        p = projects.get(conn, pid)
        d["project"] = {"id": pid, "title": p["title"], "client": p["client"], "own": d.get("project_id") == pid}
    from .workflows import cases
    d["workflow"] = cases.task_steps(conn, [task_id]).get(task_id)
    d["decisions"] = [dict(x) for x in conn.execute(
        "SELECT id, statement, because, supersedes, created_at FROM decisions WHERE task_id=? ORDER BY created_at",
        (task_id,))]
    d["follow_ups"] = [dict(x) for x in conn.execute(
        "SELECT id, who, what, state, resolved_by, resolved_at FROM follow_ups WHERE task_id=? ORDER BY idx",
        (task_id,))]
    d["children"] = [dict(x) for x in conn.execute(
        "SELECT id, title, state, assigned_to FROM tasks WHERE parent_id=? ORDER BY created_at", (task_id,))]
    d["question"] = _store.current_question(conn, task_id)
    from . import checkin_auto
    d["checkin_auto"] = checkin_auto.row(conn, task_id)
    if d["checkin_auto"]:
        d["checkin_auto"]["checked_in"] = checkin_auto._checked_in(conn, task_id)
    d["files"] = task_files(conn, task_id, root)
    d["next_for_client"] = _store.next_for_client(conn, d)
    d["deps"] = _store.task_deps(conn, task_id)
    from . import gate
    d["review"] = gate.stage(conn, task_id)
    # Proof of done (proof.py): the build's state, or the build a Run and check is for.
    from . import proof
    spec = d["spec"] if isinstance(d["spec"], dict) else {}
    d["proof_of"] = str(spec["verify_of"]) if spec.get("verify_of") else None
    d["proof"] = None
    if d["kind"] == "code_change" and (d["proof_of"] or proof.needs_proof(spec)):
        d["proof"] = {**proof.state(conn, d["proof_of"] or task_id), "active": proof.active(conn)}
    # Where its Outlook draft stands (drafted, set aside), for the draft card's stepper.
    d["outlook_mark"] = (outlook_marks(conn).get(task_id, {}).get("mark")
                         if d["kind"] == "draft_reply" else None)
    from . import lookup
    d["where"] = lookup.status_for_task(conn, task_id)
    d["id_labels"] = lookup.labels(conn, [i for i in lookup.ids_in(
        json.dumps(d["spec"]), json.dumps(d["result"]), d["question"] and d["question"]["question"],
        *(x for dec in d["decisions"] for x in (dec["statement"], dec["because"])),
        *(f["what"] for f in d["follow_ups"]), *(f["resolved_by"] for f in d["follow_ups"])) if i != task_id])
    return d
