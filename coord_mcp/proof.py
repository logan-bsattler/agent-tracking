"""Proof of done for code (Ben, 2026-12-07; docs/proof-of-done-code-2026-12-07.html).

A clean compile is not done. Client code is done when it has been run and the
run is on file: a `runtime` block on the code_change result (contracts.py)
with outcome "passed" and evidence. Which code needs it: a code_change whose
spec says `"cvc": true` (CVC builds, every client) or `"proof": true` (client
code with no CVC, such as LNK, TS Tech or MAG local files). Check-ins
(`checkin_of`) and the runs themselves (`verify_of`) never do.

Ben's rulings:
  Q1  proof before check-in, ahead of auto-approval (checkin_auto.check,
      gate.check_checkin).
  Q2  "Run and check" (B1 step `verify`): when a needs-proof build lands with
      a clean compile and no passed run, the board tasks the same client's
      Local session with a code_change whose spec names `verify_of`.
  Q3  a screen, report or browse needs a user-side check (QRF, WebUI
      screenshot or qad-api); batch-only code needs a DEVL run log
      (contracts._code_change_rules).
  Q4  a run nobody could do (outcome not_run) puts an "Untested:" item in
      Ben's queue; his "Check in untested" lets the check-in through and
      stamps the decision and the pipeline note "untested".
  Q5  all client code: with no check-in, the Promote of a deliverable built on
      the code waits for the same proof (store.promote).
  Q6  no grandfathering: from the cutover every needs-proof build not yet
      checked in needs proof, however old.

A build is proven when the build itself or its newest finished verify_of run
says passed and its files are unchanged since that run, or Ben passed it by
hand. Nothing here changes until Ben's cutover:

    python -m coord_mcp.gate start-proof <decision_id>
    python -m coord_mcp.proof status          # every unproven build
    python -m coord_mcp.proof run [--dry-run] # spawn runs, Untested items
"""

from __future__ import annotations

import json
import sqlite3
import sys
from typing import Any

from .db import now

SINCE_KEY = "proof_gate_since"
STEP = "verify"
STEP_NAME = "Run and check"
SPAWNED = "Run and check:"           # the board's decision when it creates a run (policy.RULES)
UNTESTED = "Untested:"               # Ben's queue item
FIX = "Fix {id}: the run failed"     # the client's loose end after a failed run
# Ben's four calls on an unproven build (the buttons on /tests). His own
# decisions, so not in policy.RULES.
CALLS = {
    "untested_ok": "Check in untested:",
    "testing": "Ben tests by hand:",
    "kept_back": "Untested kept back:",
    "passed_by_hand": "Proven by hand:",
}
USER_SIDE = ("qrf", "webui", "qad_api")
USER_FACING = ("screen", "report", "browse")
# How the run must be shown (Q3), for the to-test list.
SHOW = "screen, report or browse: QRF output, a screenshot or a qad-api response; batch only: a DEVL run log"


def since(conn: sqlite3.Connection) -> int | None:
    r = conn.execute("SELECT value FROM meta WHERE key=?", (SINCE_KEY,)).fetchone()
    return int(r["value"]) if r else None


def active(conn: sqlite3.Connection) -> bool:
    return since(conn) is not None


def start(conn: sqlite3.Connection, decision_id: str) -> dict[str, Any]:
    """Ben's cutover: needs the decision recording his yes. A second start keeps the first."""
    if conn.execute("SELECT 1 FROM decisions WHERE id=?", (decision_id,)).fetchone() is None:
        raise ValueError(f"no decision {decision_id!r}; record Ben's go-ahead first")
    t = since(conn)
    if t is not None:
        return {"ok": True, "since": t, "already": True}
    t = now()
    conn.execute("INSERT INTO meta(key, value) VALUES (?,?)", (SINCE_KEY, str(t)))
    return {"ok": True, "since": t, "already": False, "hits": len(unproven(conn))}


def _spec(row: Any) -> dict[str, Any]:
    try:
        s = json.loads(row["spec"] or "{}")
    except ValueError:
        return {}
    return s if isinstance(s, dict) else {}


def needs_proof(spec: dict[str, Any]) -> bool:
    if spec.get("checkin_of") or spec.get("verify_of"):
        return False
    return spec.get("cvc") is True or spec.get("proof") is True


def _task(conn: sqlite3.Connection, task_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()


def runs(conn: sqlite3.Connection, build_id: str) -> list[sqlite3.Row]:
    """The build's Run and check tasks, oldest first."""
    return [r for r in conn.execute(
        "SELECT * FROM tasks WHERE kind='code_change' AND spec LIKE ? ORDER BY created_at, rowid",
        (f"%{build_id}%",)) if _spec(r).get("verify_of") == build_id]


def checked_in(conn: sqlite3.Connection, build_id: str) -> bool:
    return any(_spec(r).get("checkin_of") == build_id and r["state"] != "failed" for r in conn.execute(
        "SELECT spec, state FROM tasks WHERE kind='code_change' AND spec LIKE ?", (f"%{build_id}%",)))


def _runtime(row: sqlite3.Row) -> dict[str, Any] | None:
    if row["state"] != "done" or not row["result"]:
        return None
    rt = json.loads(row["result"]).get("runtime")
    return rt if isinstance(rt, dict) else None


def call(conn: sqlite3.Connection, build_id: str) -> tuple[str, dict[str, Any]] | None:
    """Ben's newest call on the build: (key, decision)."""
    for d in conn.execute("SELECT id, statement, created_at FROM decisions WHERE task_id=? ORDER BY created_at DESC, "
                          "rowid DESC", (build_id,)):
        for k, p in CALLS.items():
            if (d["statement"] or "").startswith(p):
                return k, dict(d)
    return None


def _files_changed_after(conn: sqlite3.Connection, build: sqlite3.Row, t: int) -> bool:
    from . import gate
    return any(p.is_file() and int(p.stat().st_mtime) > t for p in gate._files(build))


def _cases(rt: dict[str, Any]) -> str:
    c = rt.get("cases") or {}
    return f"{c.get('passed', 0)} of {c.get('ran', 0)} cases passed" if c else "no case count"


def state(conn: sqlite3.Connection, build_id: str) -> dict[str, Any]:
    """Where the build's proof stands. state is one of:
    passed, untested_ok (both let a check-in through), and stale, running,
    missing, not_run, failed, testing, kept_back. `label` says it in plain
    words; `blocked` is the one-line reason for the check-in card."""
    b = _task(conn, build_id)
    if b is None or b["kind"] != "code_change" or not needs_proof(_spec(b)):
        return {"state": "none", "ok": True, "label": "", "blocked": "", "runs": []}
    rs = runs(conn, build_id)
    out: dict[str, Any] = {"runs": [r["id"] for r in rs], "source": None, "runtime": None, "call": None}
    c = call(conn, build_id)
    if c:
        out["call"] = c[1]["id"]
    if c and c[0] == "passed_by_hand":
        return {**out, "state": "passed", "ok": True, "label": "Proven by hand by Ben", "blocked": ""}
    done = [(r, rt) for r in [b, *rs] if (rt := _runtime(r))]
    newest = max(done, key=lambda x: (x[0]["completed_at"] or 0)) if done else None
    if newest:
        out["source"], out["runtime"] = newest[0]["id"], newest[1]
    if newest and newest[1].get("outcome") == "passed":
        if _files_changed_after(conn, b, newest[0]["completed_at"]):
            return {**out, "state": "stale", "ok": False, "blocked": "waiting on proof",
                    "label": "Not proven: the files changed after the run; run it again"}
        rt = newest[1]
        return {**out, "state": "passed", "ok": True, "blocked": "",
                "label": f"Proven: {rt.get('how') or 'run'} on {rt.get('where') or '?'}, {_cases(rt)}"}
    open_run = next((r for r in rs if r["state"] == "open"), None)
    if c and c[0] == "untested_ok":
        return {**out, "state": "untested_ok", "ok": True, "blocked": "",
                "label": "Ben approved the check-in untested"}
    if open_run is not None:
        return {**out, "state": "running", "ok": False, "blocked": "waiting on proof",
                "label": f"Waiting on proof: {STEP_NAME} {open_run['id']} is open"}
    if c and c[0] == "testing":
        return {**out, "state": "testing", "ok": False, "blocked": "waiting on proof (Ben is testing it)",
                "label": "Ben is testing it by hand"}
    if c and c[0] == "kept_back":
        return {**out, "state": "kept_back", "ok": False, "blocked": "untested; Ben kept it back",
                "label": "Untested; Ben kept it out of check-in"}
    if newest and newest[1].get("outcome") == "failed":
        return {**out, "state": "failed", "ok": False, "blocked": "the run failed; a fix is owed",
                "label": f"Run failed: {_cases(newest[1])}; a fix is owed"}
    if newest:  # not_run
        why = newest[1].get("not_run_why") or "no reason given"
        return {**out, "state": "not_run", "ok": False, "blocked": "untested, Ben's call",
                "label": f"Untested: {why}", "why": why}
    return {**out, "state": "missing", "ok": False, "blocked": "waiting on proof",
            "label": "Not proven yet: no run recorded" + ("" if rs else f" and no {STEP_NAME} task yet")}


def require(conn: sqlite3.Connection, build_id: str, what: str) -> None:
    """Raise unless the build is proven (or Ben let it through untested). Only after the cutover."""
    if not active(conn):
        return
    s = state(conn, build_id)
    if not s["ok"]:
        raise ValueError(f"{what} refused: {build_id} is not proven ({s['label']}). "
                         f"Done means run and shown; see /tests.")


def code_of(conn: sqlite3.Connection, task_id: str) -> str | None:
    """The needs-proof code a deliverable is built on: the nearest code_change
    up its parent chain that needs proof, or None."""
    seen: set[str] = set()
    r = _task(conn, task_id)
    while r is not None and r["parent_id"] and r["parent_id"] not in seen and len(seen) < 8:
        seen.add(r["parent_id"])
        r = _task(conn, r["parent_id"])
        if r is not None and r["kind"] == "code_change":
            s = _spec(r)
            if needs_proof(s):
                return r["id"]
            if s.get("verify_of"):
                return str(s["verify_of"])
    return None


def untested(conn: sqlite3.Connection, task_id: str) -> bool:
    """For the pipeline note: is this task's code (itself, what it checks in,
    or what it is built on) let through untested?"""
    r = _task(conn, task_id)
    if r is None:
        return False
    s = _spec(r)
    code = s.get("checkin_of") or (task_id if needs_proof(s) else code_of(conn, task_id))
    return bool(code) and state(conn, str(code))["state"] == "untested_ok"


# ------------------------------------------------------------------ the loop

def _compile_ok(spec: dict[str, Any], res: dict[str, Any]) -> bool:
    """Q2: a run follows a clean compile. Code with no CVC may have no compile field."""
    c = res.get("compile")
    return c == "clean" or (c is None and spec.get("cvc") is not True)


def builds(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Finished needs-proof builds not yet checked in (Q6: however old)."""
    return [r for r in conn.execute(
        "SELECT * FROM tasks WHERE kind='code_change' AND state='done' ORDER BY completed_at, rowid")
        if needs_proof(_spec(r)) and not checked_in(conn, r["id"])]


def unproven(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    out = []
    for b in builds(conn):
        s = state(conn, b["id"])
        if not s["ok"]:
            out.append({"build": b, **s})
    return out


def _spawn_one(conn: sqlite3.Connection, b: sqlite3.Row) -> str:
    from . import queue, store
    spec = {
        "verify_of": b["id"],
        "goal": f"Run task {b['id']}'s built code and show that it works. Do not change the files.",
        "read_first": f"coord_get_task_result {b['id']} and its architect handoff's test plan "
                      f"(the build's parent chain).",
        "constraints": [
            "Run each test plan case on DEVL (or the client's test environment) and save the proof under "
            "work/evidence/.",
            "A screen, report or browse: show it from the user side (QRF output, a WebUI screenshot or a "
            "qad-api response). Batch-only code: the DEVL run log is enough.",
            "Return files_changed: [] and the runtime block. If nobody can run it, return outcome not_run "
            "with not_run_why; never pass it without a run.",
        ],
        "created_by": "board (proof.py): Run and check after a clean build",
    }
    title = f"{STEP_NAME}: {b['title']}"
    title = title if len(title) <= 80 else title[:77] + "..."
    tid = store.create_task(conn, "code_change", title, spec, assigned_to=b["assigned_to"], parent_id=b["id"],
                            pipeline_task_id=queue.pipeline_id(conn, b["id"]))["task_id"]
    if "case_id" in b.keys() and b["case_id"]:  # the column is made on first use (workflows/cases.py)
        conn.execute("UPDATE tasks SET case_id=?, case_step=? WHERE id=?", (b["case_id"], STEP, tid))
    store.record_decision(conn, f"{SPAWNED} {tid} for build {b['id']}",
                          "the build landed with no passed run; proof before check-in (Ben, 2026-12-07)", b["id"])
    return tid


def _add_item(conn: sqlite3.Connection, task_id: str, who: str, what: str) -> str:
    from .checkin_auto import _add_follow_up
    return _add_follow_up(conn, task_id, who, what)


def _has_item(conn: sqlite3.Connection, task_id: str, prefix: str, after: int) -> bool:
    return conn.execute("SELECT 1 FROM follow_ups WHERE task_id=? AND what LIKE ? AND created_at>=?",
                        (task_id, prefix + "%", after)).fetchone() is not None


def run(conn: sqlite3.Connection, dry_run: bool = False) -> list[dict[str, Any]]:
    """One pass after the cutover: a Run and check for each clean build with no
    run, an Untested item for Ben on each not_run, a fix loose end on each failed run."""
    if not active(conn):
        return []
    from . import store
    out: list[dict[str, Any]] = []
    for b in builds(conn):
        s = state(conn, b["id"])
        if s["ok"]:
            continue
        spec, res = _spec(b), json.loads(b["result"] or "{}")
        own = res.get("runtime") if isinstance(res.get("runtime"), dict) else None
        if not s["runs"] and s["state"] in ("missing", "not_run") and (own is None or own.get("outcome") == "not_run") \
                and _compile_ok(spec, res) and s["call"] is None:
            if dry_run:
                out.append({"build": b["id"], "action": "spawn"})
                continue
            with store.savepoint(conn, "proof_spawn"):
                out.append({"build": b["id"], "action": "spawned", "task_id": _spawn_one(conn, b)})
            continue
        src = _task(conn, s["source"]) if s.get("source") else None
        if s["state"] == "not_run" and src is not None and (s["runs"] or own) \
                and not _has_item(conn, b["id"], UNTESTED, src["completed_at"]):
            what = (f"{UNTESTED} {b['assigned_to'] or ''} {b['id']} {b['title'][:60]}: {s['why'][:100]}. "
                    "Check in untested / I'll test it / keep it back (on /tests)")
            out.append({"build": b["id"], "action": "untested"} if dry_run
                       else {"build": b["id"], "action": "untested", "follow_up": _add_item(conn, b["id"], "Ben", what)})
        elif s["state"] == "failed" and src is not None \
                and not _has_item(conn, b["id"], FIX.format(id=b["id"]), src["completed_at"]):
            what = (f"{FIX.format(id=b['id'])} ({_cases(s['runtime'])}; see {src['id']}). "
                    "Fix the code as a new code_change with parent_id " + b["id"])
            out.append({"build": b["id"], "action": "fix"} if dry_run
                       else {"build": b["id"], "action": "fix",
                             "follow_up": _add_item(conn, b["id"], b["assigned_to"] or "master", what)})
    if out and not dry_run:
        conn.commit()
    return out


# ------------------------------------------------------------- Ben's calls

def act(conn: sqlite3.Connection, build_id: str, key: str) -> dict[str, Any]:
    """One of Ben's buttons on /tests: record his call; every call but "I'll
    test it" closes his open Untested item."""
    from . import store
    if key not in CALLS:
        raise ValueError(f"unknown call {key!r}")
    b = _task(conn, build_id)
    if b is None or not needs_proof(_spec(b)):
        raise ValueError(f"{build_id} is not code that needs proof")
    words = {"untested_ok": f"{build_id} goes to check-in untested; the decision and pipeline note say untested",
             "testing": f"Ben runs {build_id} by hand and says when it passed",
             "kept_back": f"{build_id} is not checked in until it is tested",
             "passed_by_hand": f"Ben ran {build_id} by hand and it works"}[key]
    dec = store.record_decision(conn, f"{CALLS[key]} {words}"[:200], "Ben's call on /tests (proof of done)", build_id)
    closed = []
    if key != "testing":
        for (fid,) in conn.execute("SELECT id FROM follow_ups WHERE task_id=? AND state='open' AND what LIKE ?",
                                   (build_id, UNTESTED + "%")).fetchall():
            store.resolve_follow_up(conn, fid, decision_id=dec["decision_id"])
            closed.append(fid)
    return {"ok": True, "decision_id": dec["decision_id"], "closed": closed}


# ----------------------------------------------------------- to test by hand

def to_test(conn: sqlite3.Connection, t: int | None = None) -> list[dict[str, Any]]:
    """One row per build no session could run or that is still unproven, for
    /tests and Home: oldest first."""
    t = t or now()
    rows = []
    for u in unproven(conn):
        b = u["build"]
        rt = u.get("runtime") or {}
        plan = _test_plan(conn, b)
        rows.append({"id": b["id"], "client": b["assigned_to"] or "", "title": b["title"], "state": u["state"],
                     "label": u["label"], "why": rt.get("not_run_why") or "", "runs": u["runs"],
                     "plan": plan, "code_type": rt.get("code_type") or "",
                     "show": _show(rt.get("code_type")), "since": b["completed_at"] or b["created_at"],
                     "age": t - (b["completed_at"] or b["created_at"]),
                     "item": _open_item(conn, b["id"])})
    rows.sort(key=lambda r: r["since"])
    return rows


def _show(code_type: str | None) -> str:
    if code_type in USER_FACING:
        return f"{code_type}: QRF output, a screenshot or a qad-api response"
    if code_type == "batch":
        return "batch: a DEVL run log"
    return SHOW


def _open_item(conn: sqlite3.Connection, build_id: str) -> str | None:
    r = conn.execute("SELECT id FROM follow_ups WHERE task_id=? AND state='open' AND what LIKE ? ORDER BY created_at",
                     (build_id, UNTESTED + "%")).fetchone()
    return r["id"] if r else None


def _test_plan(conn: sqlite3.Connection, b: sqlite3.Row) -> dict[str, Any]:
    """What to test: the cases the runs report, and the handoff that holds the
    test plan (the nearest ancestor that is not code, or a code_change whose
    files name a handoff or test plan)."""
    from . import store
    cases = None
    for r in [b, *runs(conn, b["id"])]:
        rt = _runtime(r)
        if rt and rt.get("cases"):
            cases = rt["cases"]
    files: list[dict[str, Any]] = []
    src = None
    r, hops = b, 0
    while r is not None and r["parent_id"] and hops < 6:
        hops += 1
        r = _task(conn, r["parent_id"])
        if r is None:
            break
        hits = [f for f in store.task_files(conn, r["id"])
                if any(w in f["path"].lower() for w in ("handoff", "test", "design"))]
        if hits:
            src, files = r["id"], hits[:4]
            break
    return {"cases": cases, "task": src, "files": files}


def main(argv: list[str] | None = None) -> int:
    from .db import connect
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] not in ("status", "run"):
        print(__doc__.strip())
        return 2
    conn = connect()
    try:
        if argv[0] == "run":
            for r in run(conn, dry_run="--dry-run" in argv):
                print(json.dumps(r))
            return 0
        print(f"proof gate {'started ' + str(since(conn)) if active(conn) else 'not started'}")
        for u in unproven(conn):
            b = u["build"]
            print(f"{b['id']}  {b['assigned_to'] or '':<10} {u['state']:<10} {b['title'][:60]}")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
