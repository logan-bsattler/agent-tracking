"""Which paths fire: one count per loop job and landing rule, per day.

Stage 0 of the simplicity review (docs/reviews/2026-11-27-simplicity.html):
before paths are merged or removed, record how often each one acts and how
often it runs and does nothing, so later stages have a baseline.

Cheap and off the hot path. `note()` only adds to an in-memory buffer;
`flush()` writes the buffer as one upsert per (day, name, outcome) into
`rule_events`, a table that holds one row per rule per outcome per day, so it
never grows with traffic. A flush that fails is dropped silently: counting
never costs the caller.

    python -m coord_mcp.events            # the last 7 days
    python -m coord_mcp.events --days 30
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
import threading
import time
from datetime import date, timedelta
from typing import Any

DDL = """
CREATE TABLE IF NOT EXISTS rule_events (
  day      TEXT NOT NULL,
  name     TEXT NOT NULL,
  outcome  TEXT NOT NULL,
  n        INTEGER NOT NULL,
  last_at  INTEGER NOT NULL,
  PRIMARY KEY (day, name, outcome)
)
"""
# One row per loop job: when it last ran, last acted and last failed, and
# since when it has failed on every pass (failing_since, NULL once a pass
# succeeds). The stall alarm (stall.py) reads it.
JOBS_DDL = """
CREATE TABLE IF NOT EXISTS loop_jobs (
  name        TEXT PRIMARY KEY,
  last_run    INTEGER NOT NULL,
  last_acted  INTEGER,
  last_error  INTEGER,
  error_text  TEXT,
  failing_since INTEGER
)
"""
KEEP_DAYS = 90
ACTED, NOOP, ERROR = "acted", "no-op", "error"

_buf: dict[tuple[str, str, str], tuple[int, int]] = {}
_jobs: dict[str, tuple[int, str, str | None]] = {}
_lock = threading.Lock()


def acted(value: Any) -> bool:
    """Did a job's or rule's return value say it changed something? None,
    False, 0 and empty containers are a no-op; a dict is read for the usual
    keys (fired, applied, count, changed ...) before falling back to truth."""
    if isinstance(value, dict):
        for k in ("fired", "applied", "acted"):
            if k in value:
                return bool(value[k])
        for k in ("count", "changed", "recomputed", "attached_cases", "proposals", "filed", "killed"):
            if k in value and isinstance(value[k], (int, list, tuple)):
                return bool(value[k])
        return bool(value)
    return bool(value)


def note(name: str, outcome: str | bool, t: int | None = None) -> None:
    """Count one run of `name`. outcome True/False reads as acted/no-op."""
    if isinstance(outcome, bool):
        outcome = ACTED if outcome else NOOP
    t = int(time.time()) if t is None else int(t)
    key = (date.fromtimestamp(t).isoformat(), name, outcome)
    with _lock:
        n, _ = _buf.get(key, (0, 0))
        _buf[key] = (n + 1, t)


def job(name: str, outcome: str, error: str | None = None, t: int | None = None) -> None:
    """A loop job's run, for loop_jobs (written by flush)."""
    with _lock:
        _jobs[name] = (int(time.time()) if t is None else int(t), outcome, error)


def ensure(conn: sqlite3.Connection) -> None:
    conn.execute(DDL)
    conn.execute(JOBS_DDL)
    if "failing_since" not in {r[1] for r in conn.execute("PRAGMA table_info(loop_jobs)")}:
        conn.execute("ALTER TABLE loop_jobs ADD COLUMN failing_since INTEGER")  # added 2026-11-30


def jobs(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Every loop job's last_run, last_acted, last_error, error_text and failing_since."""
    ensure(conn)
    cols = ("name", "last_run", "last_acted", "last_error", "error_text", "failing_since")
    return [dict(zip(cols, r)) for r in conn.execute(f"SELECT {', '.join(cols)} FROM loop_jobs ORDER BY name")]


def flush(conn: sqlite3.Connection) -> int:
    """Write the buffer. Never inside a caller's transaction it would extend:
    call it after the work commits. Returns rows written (0 on any error)."""
    with _lock:
        rows = [(d, n, o, c, t) for (d, n, o), (c, t) in _buf.items()]
        _buf.clear()
        jrows = [(n, t, t if o == ACTED else None, t if o == ERROR else None, (e or "")[:500] or None,
                  t if o == ERROR else None) for n, (t, o, e) in _jobs.items()]
        _jobs.clear()
    if not rows and not jrows:
        return 0
    try:
        ensure(conn)
        own = not conn.in_transaction
        if own:
            conn.execute("BEGIN IMMEDIATE")
        try:
            conn.executemany(
                "INSERT INTO rule_events(day, name, outcome, n, last_at) VALUES (?,?,?,?,?) "
                "ON CONFLICT(day, name, outcome) DO UPDATE SET n = n + excluded.n, "
                "last_at = MAX(last_at, excluded.last_at)", rows)
            conn.executemany(
                "INSERT INTO loop_jobs(name, last_run, last_acted, last_error, error_text, failing_since) "
                "VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(name) DO UPDATE SET last_run = excluded.last_run, "
                "last_acted = COALESCE(excluded.last_acted, last_acted), "
                "last_error = COALESCE(excluded.last_error, last_error), "
                "error_text = COALESCE(excluded.error_text, error_text), "
                "failing_since = CASE WHEN excluded.last_error IS NULL THEN NULL "
                "ELSE COALESCE(failing_since, excluded.last_error) END", jrows)
            if own:
                conn.execute("COMMIT")
        except Exception:
            if own and conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        return len(rows) + len(jrows)
    except Exception:  # noqa: BLE001 - counting never costs the caller
        return 0


def prune(conn: sqlite3.Connection, keep_days: int = KEEP_DAYS, today: date | None = None) -> int:
    ensure(conn)
    cut = ((today or date.today()) - timedelta(days=keep_days)).isoformat()
    cur = conn.execute("DELETE FROM rule_events WHERE day < ?", (cut,))
    return cur.rowcount or 0


def summary(conn: sqlite3.Connection, days: int = 7, today: date | None = None) -> list[dict[str, Any]]:
    """Per name over the last `days`: acted, no-op and error counts, last run."""
    ensure(conn)
    since = ((today or date.today()) - timedelta(days=days - 1)).isoformat()
    out: dict[str, dict[str, Any]] = {}
    for r in conn.execute("SELECT name, outcome, SUM(n) AS n, MAX(last_at) AS last_at FROM rule_events "
                          "WHERE day >= ? GROUP BY name, outcome", (since,)):
        row = out.setdefault(r[0], {"name": r[0], ACTED: 0, NOOP: 0, ERROR: 0, "last_at": 0})
        row[r[1]] = row.get(r[1], 0) + r[2]
        row["last_at"] = max(row["last_at"], r[3] or 0)
    return sorted(out.values(), key=lambda x: x["name"])


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m coord_mcp.events",
                                description="How often each loop job and landing rule acted.")
    p.add_argument("--days", type=int, default=7)
    a = p.parse_args(argv)
    from .db import connect
    conn = connect()
    try:
        rows = summary(conn, a.days)
    finally:
        conn.close()
    print(f"{'name':<28} {'acted':>7} {'no-op':>7} {'error':>6}  last")
    for r in rows:
        last = time.strftime("%m-%d %H:%M", time.localtime(r["last_at"])) if r["last_at"] else ""
        print(f"{r['name']:<28} {r[ACTED]:>7} {r[NOOP]:>7} {r[ERROR]:>6}  {last}")
    if not rows:
        print("(nothing recorded yet)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
