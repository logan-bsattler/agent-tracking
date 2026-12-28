"""The dashboard's background jobs, as one list (simplicity review, 2026-11-27).

report.serve's ingest thread calls `run(conn, connect, loop_error)` once a
pass, after the usage ingest. Each job is a plain function of the
connection; one that raises is logged under its own name and the rest still
run. Every run is counted in events.py as acted / no-op / error, so the
paths that never fire show up (Stage 0).

Each job's last run, last act and last error are kept in `loop_jobs`
(events.py); the last job, `stall`, reads them and raises the stall alarm
(stall.py: dashboard banner plus a Windows notification).
"""
from __future__ import annotations

import sqlite3
import sys
import time
from typing import Any, Callable

from . import events


def _closes(conn):
    from . import store
    return store.auto_close_intents(conn)


def _minder(conn):
    from . import store
    return store.minder_check(conn)


def _expire(conn):
    from . import queue
    return queue.expire_due(conn)


def _passive(conn):
    from .workflows import passive
    return passive.due(conn)


def _chase(conn):
    from . import owed
    return owed.weekly_chase(conn)


def _defer(conn):
    from . import defer
    return defer.reopen_due(conn)


def _cases(conn):
    from .workflows import cases
    if not cases.enabled():
        return None
    return cases.sync(conn)


def _engine(conn):
    from .workflows import cases, engine
    if not (cases.enabled() and engine.enabled()):
        return None
    return engine.run(conn)


def _autotask(conn):
    from . import autotask
    # run_loose returns a failed group with its error instead of raising;
    # raise here so the job is logged as failed.
    groups = autotask.run_loose(conn)
    if errs := [g for g in groups if g.get("error")]:
        raise RuntimeError("; ".join(f"{g['client']} from {g['source']}: {g['error']}" for g in errs)[:500])
    return groups


def _proof(conn):
    from . import proof
    return proof.run(conn)  # inactive until Ben's proof cutover (gate start-proof)


def _checkin(conn):
    from . import checkin_auto
    return checkin_auto.run(conn)  # inactive until the review gate starts


def _propose(conn):
    from .workflows import propose
    return propose.weekly(conn)


def _estimate_watch(conn):
    from . import estimate_watch
    return estimate_watch.run(conn)


def _estimate_writeback(conn):
    from . import estimate_writeback
    return estimate_writeback.run(conn)


def _live_only() -> bool:
    return "pytest" not in sys.modules


def _reaper(conn):
    if not _live_only():  # lists processes
        return None
    from . import reaper
    return reaper.tick(conn)


def _sweep(conn):
    if not _live_only():  # lists and ends processes
        return None
    from . import sweep
    return sweep.tick(conn)


def _upkeep(conn):
    if not _live_only():  # opens sockets and lists processes
        return None
    from . import upkeep
    return upkeep.tick(conn)


def _auto_read(conn):
    from . import store_minder
    return store_minder.auto_read(conn)


def _wait_until(conn):
    from . import waits
    return waits.release(conn)


def _snapshot(conn):
    if not _live_only():  # writes to OneDrive
        return None
    from . import snapshot
    return snapshot.tick(conn)


def _stall(conn):
    from . import stall
    # no desktop toast from a test run
    return stall.run(conn, notify=None if _live_only() else (lambda title, body: None))


RETENTION_KEY = "loop:retention_day"


def _retention(conn):
    """Once a day: token rows and quota snapshots past their keep days, and
    rule_events past events.KEEP_DAYS (S10)."""
    from . import config
    from .db import now
    day = time.strftime("%Y-%m-%d")
    r = conn.execute("SELECT value FROM meta WHERE key=?", (RETENTION_KEY,)).fetchone()
    if r is not None and r[0] == day:
        return None
    t = now()
    n = 0
    for table, setting in (("requests", "requests_keep_days"), ("quota_snapshots", "quota_keep_days")):
        cut = t - int(config.setting(conn, setting) * 86400)
        n += conn.execute(f"DELETE FROM {table} WHERE ts < ?", (cut,)).rowcount or 0
    n += events.prune(conn)
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", (RETENTION_KEY, day))
    conn.commit()
    return n


# (name, job) in run order. The names are what loop_error and events record.
JOBS: list[tuple[str, Callable[[sqlite3.Connection], Any]]] = [
    ("closes", _closes),          # closes intents with id-match evidence (store.auto_close_intents)
    ("auto_read", _auto_read),    # results whose loose ends are all handled count as read (rec 5)
    ("minder", _minder),          # wakes master when work is owed (store.minder_check)
    ("expire", _expire),          # daily: Ben's stale undated items deferred (queue.expire_due)
    ("passive", _passive),        # daily: Ben items at passive steps (toggle passive_close)
    ("chase", _chase),            # weekly: one Ben item per client to chase outside people (owed.py)
    ("defer", _defer),            # deferred items whose return date came (defer.reopen_due)
    ("workflows", _cases),        # attach tasks to cases, re-derive them (workflows/cases.py)
    ("engine", _engine),          # next agent step's task (workflows/engine.py, COORD_WORKFLOW_ENGINE=1)
    ("autotask", _autotask),      # client loose ends become child tasks (autotask.py)
    ("proof", _proof),            # Run and check tasks, Untested items, failed-run fixes (proof.py)
    ("checkin_auto", _checkin),   # check-in auto-approval (inactive until the gate starts)
    ("propose", _propose),        # weekly workflow miner, Monday 06:30 local
    ("estimate_watch", _estimate_watch),  # items needing an estimate become intents; stuck ones, one Ben item
    ("estimate_writeback", _estimate_writeback),  # approved hours queue for SharePoint (toggle, off by default)
    ("reaper", _reaper),          # idle client sessions (reaper.py; toggle idle_reaper)
    ("sweep", _sweep),            # hourly: hung scratchpad scripts, Office automation (sweep.py)
    ("upkeep", _upkeep),         # VPN probe and restart plan (upkeep.py)
    ("retention", _retention),    # daily trim of requests / quota_snapshots / rule_events
    ("wait_until", _wait_until),
    ("snapshot", _snapshot),      # every 15 min: OneDrive/coord/board-snapshot.md for Duet (snapshot.py)  # failed-retryable tasks whose wait is met (waits.py)
    ("stall", _stall),            # stall alarm over loop_jobs, as of the last flush (stall.py)
]


def run(conn: sqlite3.Connection, connect: Callable[[], sqlite3.Connection],
        on_error: Callable[[Callable[[], sqlite3.Connection], str], None],
        after: dict[str, Callable[[sqlite3.Connection, Any], Any]] | None = None) -> dict[str, str]:
    """One pass of every job. `on_error(connect, name)` is called from the
    except block of a job that raised. `after` runs a hook right after the
    named job, with that job's result (None if it raised): the dashboard
    rebuilds its minder cache from the owed list minder_check just read.
    Returns {name: outcome}."""
    out: dict[str, str] = {}
    for name, job in JOBS:
        res = None
        try:
            res = job(conn)
            out[name] = events.ACTED if events.acted(res) else events.NOOP
            err = None
        except Exception as e:  # noqa: BLE001 - one job never stops the rest
            out[name] = events.ERROR
            err = f"{type(e).__name__}: {e}"
            on_error(connect, name)
        events.note(f"loop.{name}", out[name])
        events.job(name, out[name], err)
        if after and name in after:
            try:
                after[name](conn, res)
            except Exception:  # noqa: BLE001
                on_error(connect, f"{name}_after")
    events.flush(conn)
    return out
