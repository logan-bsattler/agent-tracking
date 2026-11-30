"""The stall alarm (automation review 2026-11-27, rec 1).

autotask stopped for 2 days and nothing said so: a loop that fails every
tick, or runs and does nothing while work waits for it, looked the same as
one with nothing to do. `loop_jobs` (events.py) keeps each job's last run,
last act and the start of its current run of failures. This reads it:

- failing: a job has raised on every pass for FAIL_MINUTES;
- ignored: master took the last two minder prompts and touched none of
  the Do-now ids the older one named (rec 3);
- idle: a job has work it should take (its probe below) and has acted on
  nothing for `stall_hours`, counted from the later of its last act and its
  oldest waiting item.

`run(conn)` is a loop job: it stores the stalls for store.health() (the
/board banner and /api/health read them, so a page never recomputes them)
and sends one Windows notification per new stall (alerts.notify).

    python -m coord_mcp.stall        # what is stalled now
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from typing import Any, Callable

from . import events

FAIL_MINUTES = 60
CURRENT_KEY = "stall:current"      # the last pass's stalls, JSON, for health()
ALERTED_PREFIX = "stall:alerted:"  # one row per stall notified, cleared when it ends


def _autotask(conn: sqlite3.Connection, t: int) -> tuple[int, int | None]:
    from . import autotask
    ids = [i for g in autotask.plan_loose(conn, t)["create"] for i in g["follow_ups"]]
    if not ids:
        return 0, None
    marks = ",".join("?" * len(ids))
    return len(ids), conn.execute(f"SELECT MIN(created_at) FROM follow_ups WHERE id IN ({marks})", ids).fetchone()[0]


def _defer(conn: sqlite3.Connection, t: int) -> tuple[int, int | None]:
    from . import defer
    rows = defer.due(conn, t)
    return len(rows), min((r["return_on"] for r in rows), default=None)


def _engine(conn: sqlite3.Connection, t: int) -> tuple[int, int | None]:
    from .workflows import cases, engine
    if not (cases.enabled() and engine.enabled()):
        return 0, None
    plans = [p for p in engine.run(conn, dry_run=True, t=t) if "stop" not in p]
    prev = [p["prev"] for p in plans if p.get("prev")]
    if not prev:
        return len(plans), None
    marks = ",".join("?" * len(prev))
    return len(plans), conn.execute(f"SELECT MIN(completed_at) FROM tasks WHERE id IN ({marks})", prev).fetchone()[0]


def _wait_until(conn: sqlite3.Connection, t: int) -> tuple[int, int | None]:
    from . import waits
    rows = waits.met(conn, t)
    return len(rows), min((r["since"] for r in rows), default=None)


# loop job name -> what it should be acting on now: (count, oldest ts).
PROBES: dict[str, Callable[[sqlite3.Connection, int], tuple[int, int | None]]] = {
    "autotask": _autotask,
    "defer": _defer,
    "engine": _engine,
    "wait_until": _wait_until,
}


def _hhmm(ts: int) -> str:
    return time.strftime("%m-%d %H:%M", time.localtime(ts))


def stalls(conn: sqlite3.Connection, now_ts: int | None = None) -> list[dict[str, Any]]:
    """[{key, job, since, text, detail}] for every stalled loop job; [] when healthy.
    A probe that raises is skipped: the job's own failure shows as 'failing'."""
    from . import config
    t = int(time.time()) if now_ts is None else now_ts
    hours = config.setting(conn, "stall_hours")
    out: list[dict[str, Any]] = []
    for j in events.jobs(conn):
        name, since = j["name"], j.get("failing_since")
        if since and t - since >= FAIL_MINUTES * 60:
            out.append({"key": f"stall_failing:{name}", "job": name, "since": since,
                        "text": f"loop job {name} failing on every pass since {_hhmm(since)}",
                        "detail": j.get("error_text") or ""})
            continue
        probe = PROBES.get(name)
        if probe is None:
            continue
        try:
            n, oldest = probe(conn, t)
        except Exception:  # noqa: BLE001
            continue
        if not n:
            continue
        since = max(j.get("last_acted") or 0, oldest or t)
        if t - since >= hours * 3600:
            out.append({"key": f"stall_idle:{name}", "job": name, "since": since,
                        "text": f"loop job {name} has done nothing since {_hhmm(since)} with {n} item(s) waiting for it",
                        "detail": "python -m coord_mcp.events; ~/.coord/dashboard-errors.log"})
    try:
        if (ig := ignored_minder(conn)) is not None:
            out.append(ig)
    except sqlite3.Error:
        pass
    return out


_DO_NOW = re.compile(r"Do now,(.*?)Full list:", re.S)
_ANY_ID = re.compile(r"\b([0-9a-f]{12})\b")


def _touched(conn: sqlite3.Connection, i: str, since: int) -> bool:
    """Did anything happen to this id (task, loose end or intent) since?"""
    q = [
        ("SELECT 1 FROM decisions WHERE created_at >= ? AND (task_id = ? OR instr(statement, ?) > 0) LIMIT 1",
         (since, i, i)),
        ("SELECT 1 FROM tasks WHERE parent_id = ? AND created_at >= ? LIMIT 1", (i, since)),
        ("SELECT 1 FROM tasks WHERE id = ? AND (result_read_at >= ? OR dispatched_at >= ? OR picked_up_at >= ?)",
         (i, since, since, since)),
        ("SELECT 1 FROM follow_ups WHERE id = ? AND resolved_at >= ?", (i, since)),
        ("SELECT 1 FROM intents WHERE id = ? AND resolved_at >= ?", (i, since)),
    ]
    for sql, args in q:
        try:
            if conn.execute(sql, args).fetchone():
                return True
        except sqlite3.OperationalError:  # a column an old board lacks
            continue
    return False


def ignored_minder(conn: sqlite3.Connection) -> dict[str, Any] | None:
    """The worker took the last two minder prompts and touched none of the
    Do-now ids the older one named (automation review rec 3). None otherwise."""
    rows = conn.execute("SELECT text, taken_at FROM operator_prompts WHERE action='minder' AND taken_at > 0 "
                        "ORDER BY taken_at DESC LIMIT 2").fetchall()
    if len(rows) < 2:
        return None
    older = rows[1]
    m = _DO_NOW.search(older["text"] or "")
    ids = list(dict.fromkeys(_ANY_ID.findall(m.group(1)))) if m else []
    if not ids or any(_touched(conn, i, older["taken_at"]) for i in ids):
        return None
    return {"key": "stall_ignored:minder", "job": "minder", "since": older["taken_at"],
            "text": f"master took two minder prompts since {_hhmm(older['taken_at'])} and acted on none of "
                    f"the {len(ids)} Do-now id(s)",
            "detail": ", ".join(ids[:8])}


def current(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """The stalls the last pass stored (cheap; for health())."""
    r = conn.execute("SELECT value FROM meta WHERE key=?", (CURRENT_KEY,)).fetchone()
    try:
        return json.loads(r[0]) if r else []
    except (TypeError, ValueError):
        return []


def run(conn: sqlite3.Connection, now_ts: int | None = None,
        notify: Callable[[str, str], Any] | None = None) -> list[str]:
    """Store this pass's stalls and notify each new one once. Returns the
    texts notified."""
    if notify is None:
        from .alerts import notify
    found = stalls(conn, now_ts)
    sent = []
    keys = {s["key"] for s in found}
    with conn:
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", (CURRENT_KEY, json.dumps(found)))
        for s in found:
            k = ALERTED_PREFIX + s["key"]
            r = conn.execute("SELECT value FROM meta WHERE key=?", (k,)).fetchone()
            if r is None or r[0] != str(s["since"]):
                notify("coord: automation stalled", s["text"])
                sent.append(s["text"])
                conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", (k, str(s["since"])))
        for (k,) in conn.execute("SELECT key FROM meta WHERE key LIKE ?", (ALERTED_PREFIX + "%",)).fetchall():
            if k[len(ALERTED_PREFIX):] not in keys:
                conn.execute("DELETE FROM meta WHERE key=?", (k,))
    return sent


def main(argv: list[str] | None = None) -> int:
    from .db import connect
    conn = connect()
    try:
        found = stalls(conn)
    finally:
        conn.close()
    for s in found:
        print(s["text"] + (f"  ({s['detail']})" if s["detail"] else ""))
    if not found:
        print("no stalled loop jobs")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
