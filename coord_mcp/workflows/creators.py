"""One owner per loose end: the rule behind "never a second task for the same
step" (simplicity review S4 / Stage 3, 2026-11-27).

Five pieces of code turn a loose end into a task: the workflow engine
(engine.run), the loose-end pass (autotask.run_loose), Ben's direct asks
(direct.autotask), review rounds (store.next_round) and check-in release
(checkin_auto.create_checkin). Master does the rest by hand. Each one used
to carry its own "not mine" checks. `owner(conn, follow_up_id)` is the one
answer to "whose is this loose end", in the order the stage plan names:

    master   : on Ben, master, an outside person, or no client
    checkin  : the "Check in <id> as its own code_change" item check-in
               release leaves
    direct   : any loose end in a Ben-direct chain (its reviews too)
    engine   : a task in a case whose workflow the engine drives
    next_round: a dod_review's loose end (its verdict opens the round)
    autotask : any other client loose end the pass may take
    master   : one the pass leaves (conditional, reads as Ben's)

The switch (S4, 2026-11-30): with toggle `one_creator` on, each creator asks
`claims(conn, follow_up_id, <its name>)` before it turns a loose end into a
task, and leaves any loose end owned by someone else (master included). Off
by default: on 2026-11-30 the live board showed 1 mismatch in the 42 loose
ends tasked since 2026-11-27 (an engine step on an item that reads as Ben's),
so the comparison below keeps running until a week is clean.

    python -m coord_mcp.queue switch one_creator on

Record-only comparison (the plan's "run old and new side by side for a week"):
every loose end resolved by a task goes through store.resolve_follow_up,
which calls `observe()`. It compares the owner with the creator the new task
names (spec created_by, or the engine's decision) and counts agree /
mismatch in events.py (`next_step.agree`, `next_step.mismatch`); each
mismatch is also kept in `next_step_log` for the comparison. Nothing is
refused and no creator changes behaviour. When a week shows no mismatch,
the old creators' own checks can give way to `owner()`.

    python -m coord_mcp.workflows.creators            # owners of open loose ends, mismatches
    python -m coord_mcp.workflows.creators --days 14
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from typing import Any

# Decisions a task creator writes when it makes a task. Any match on one of
# these is the board, not master acting (sla.AUTOMATED_PREFIXES,
# store.NOT_HOLD_PREFIXES include them all).
from ..policy import CREATOR as CREATOR_PREFIXES  # noqa: E402 - one list: policy.RULES

CREATORS = ("engine", "autotask", "direct", "next_round", "checkin", "master")

LOG_DDL = """
CREATE TABLE IF NOT EXISTS next_step_log (
  at          INTEGER NOT NULL,
  follow_up_id TEXT NOT NULL,
  task_id     TEXT NOT NULL,
  creator     TEXT NOT NULL,
  owner       TEXT NOT NULL,
  why         TEXT
)
"""
_CHECKIN = re.compile(r"^Check in \S+ as its own code_change")


def _spec(raw: Any) -> dict[str, Any]:
    try:
        v = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return v if isinstance(v, dict) else {}


def owner(conn: sqlite3.Connection, follow_up_id: str) -> tuple[str, str]:
    """(owner, why) for a loose end, open or not. Reads only."""
    from .. import direct, store
    from ..autotask import _CONDITIONAL_MORE, _WAITS_BEN
    from ..queue import bens_own
    f = conn.execute("SELECT f.who, f.what, f.task_id FROM follow_ups f WHERE f.id=?", (follow_up_id,)).fetchone()
    if f is None:
        raise KeyError(follow_up_id)
    who = (f["who"] or "").strip().casefold()
    if not f["task_id"] or who in ("ben", "master") or who not in store.client_keys(conn):
        return "master", "not a client's loose end"
    what = f["what"] or ""
    if _CHECKIN.match(what):
        return "checkin", "check-in release item"
    src = conn.execute("SELECT * FROM tasks WHERE id=?", (f["task_id"],)).fetchone()
    if src is None:
        return "master", "source task missing"
    if direct.is_direct(conn, src["id"]):
        return "direct", "Ben-direct chain"
    if direct._engine_case(conn, src):
        return "engine", "workflow-engine case"
    if src["kind"] == "dod_review":
        return "next_round", "on a dod_review (its verdict decides)"
    if direct.waits(what) or _WAITS_BEN.search(what) or _CONDITIONAL_MORE.search(what):
        return "master", "conditional or a status note"
    if bens_own(what):
        return "master", "reads as Ben's"
    return "autotask", "a client loose end"


def claims(conn: sqlite3.Connection, follow_up_id: str, name: str) -> bool:
    """May creator `name` turn this loose end into a task? Always yes with
    toggle one_creator off (each creator's own checks decide, as before);
    with it on, only when owner() names it. Never raises: a loose end owner()
    cannot read is left alone (False) when the toggle is on."""
    from .. import config
    if name not in CREATORS:
        raise ValueError(f"unknown creator {name!r}; known: {', '.join(CREATORS)}")
    if not config.toggle(conn, "one_creator"):
        return True
    try:
        return owner(conn, follow_up_id)[0] == name
    except Exception:  # noqa: BLE001 - an unreadable loose end stays for master
        return False


def creator(conn: sqlite3.Connection, task_id: str) -> str:
    """Which piece of code made this task, from its spec or the engine's decision."""
    t = conn.execute("SELECT spec FROM tasks WHERE id=?", (task_id,)).fetchone()
    by = str(_spec(t["spec"] if t else None).get("created_by") or "").casefold()
    if "auto-task" in by:
        return "autotask"
    if by.startswith("board (auto): check-in"):
        return "checkin"
    if by.startswith("board (auto): next round"):
        return "next_round"
    if by.startswith("ben-direct"):
        return "direct"
    if by.startswith("workflow engine") or conn.execute(
            "SELECT 1 FROM decisions WHERE task_id=? AND statement LIKE 'Workflow engine:%' LIMIT 1",
            (task_id,)).fetchone():
        return "engine"
    return "master"


def observe(conn: sqlite3.Connection, follow_up_id: str, task_id: str, t: int | None = None) -> str | None:
    """Record-only check, called as a loose end is resolved by a task. Returns
    'agree' or 'mismatch'; never raises, never refuses.

    Master tasking a loose end the board owns is not a mismatch (he may
    always act first); the board tasking one it does not own is."""
    try:
        from .. import events
        from ..db import now
        own, why = owner(conn, follow_up_id)
        made = creator(conn, task_id)
        ok = made == own or made == "master"
        events.note("next_step.agree" if ok else "next_step.mismatch", True, t)
        if not ok:
            conn.execute(LOG_DDL)
            conn.execute("INSERT INTO next_step_log VALUES (?,?,?,?,?,?)",
                         (now() if t is None else t, follow_up_id, task_id, made, own, why))
        return "agree" if ok else "mismatch"
    except Exception:  # noqa: BLE001 - counting never costs the resolve
        return None


def report(conn: sqlite3.Connection, days: int = 7, now_ts: int | None = None) -> dict[str, Any]:
    """Owners of the open loose ends now, and mismatches in the last `days`."""
    from ..db import now
    t = now() if now_ts is None else now_ts
    owners: dict[str, int] = {}
    for r in conn.execute("SELECT id FROM follow_ups WHERE state='open' AND task_id IS NOT NULL"):
        o, _ = owner(conn, r["id"])
        owners[o] = owners.get(o, 0) + 1
    conn.execute(LOG_DDL)
    mism = [dict(r) for r in conn.execute("SELECT * FROM next_step_log WHERE at >= ? ORDER BY at DESC",
                                          (t - days * 86400,))]
    return {"open_by_owner": owners, "mismatches": mism}


def main(argv: list[str] | None = None) -> int:
    from ..db import connect
    p = argparse.ArgumentParser(prog="python -m coord_mcp.workflows.creators",
                                description="Who owns each loose end, and where a creator disagreed.")
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    conn = connect()
    try:
        r = report(conn, a.days)
    finally:
        conn.close()
    if a.json:
        print(json.dumps(r, indent=1))
        return 0
    print("open loose ends by owner: " + ", ".join(f"{k} {v}" for k, v in sorted(r["open_by_owner"].items())))
    print(f"{len(r['mismatches'])} mismatch(es) in {a.days} days")
    for m in r["mismatches"][:40]:
        print(f"  {m['follow_up_id']} -> {m['task_id']}: made by {m['creator']}, owner {m['owner']} ({m['why']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
