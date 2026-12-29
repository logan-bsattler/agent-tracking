"""The board's real choices, in one place (simplicity review S1, 2026-11-27).

Until 2026-11-27 there were 29 switches in queue.SWITCHES, and on the live
board 28 were on. Those were no longer choices, so they are plain code now.
What is left here:

- TOGGLES: the few behaviours that are a real on/off choice, stored as meta
  `switch:<name>` rows and set with `python -m coord_mcp.queue switch`.
- SETTINGS: the numbers behind them (meta `setting:<name>`).
- RETIRED: the old switch names. They are accepted and ignored for one
  release: `queue switch <name> on|off` prints a warning and changes
  nothing, and a `switch:<name>` row left on a board is ignored (and listed
  by `queue switch`). The value is what the code now always does.

The CVC review gate is the other real choice; it lives in gate.py
(`python -m coord_mcp.gate start <decision_id>`), not here.
"""
from __future__ import annotations

import sqlite3
import warnings

TOGGLES: dict[str, bool] = {
    # the idle-session reaper (reaper.py): off is a dry run that only logs
    "idle_reaper": False,
    # the reaper leaves sessions with Remote Control on (ending one turns RC off)
    "idle_reaper_keep_rc": True,
    # the minder wakes master at once for a new intent or after its handoff
    "minder_fast_wake": False,
    # settle a new Ben item an earlier Ben ruling clearly implies (queue.ruling_for)
    "ben_precedent": False,
    # allow `python -m coord_mcp.holds apply --yes` on the existing holds (Ben's)
    "hold_apply": False,
    # passive Ben steps close themselves (workflows/passive.py). Off since the
    # first dry run (2026-11-15) found real actions parked at those steps
    "passive_close": False,
    # a done result whose loose ends the board has all handled is marked read,
    # so the minder's "result unread" holds only exceptions (automation rec 5)
    "auto_read": True,
    # once a week, one Ben item per client listing loose ends on outside
    # people past their chase date (owed.weekly_chase; automation rec 7)
    "weekly_chase": True,
    # a conditional client loose end ("When DEVL is back: ...") is tasked once
    # the trigger it names is met (waits.trigger; automation rec 9)
    "loose_triggers": True,
    # one creator per loose end (simplicity S4): each task creator takes only
    # the loose ends workflows.creators.owner() gives it. Off until the
    # record-only comparison shows a clean week: on 2026-11-30 the live board
    # had 1 mismatch in 42 loose ends tasked since 2026-11-27
    "one_creator": False,
    # items that need an estimate reach the board from the pipeline cache, and
    # the ones stuck without hours reach Ben once (estimate_watch.py)
    "estimate_watch": True,
    # approved estimate hours are written to their SharePoint item
    # (estimate_writeback.py). Off until Ben approves the go-live
    "estimate_writeback": False,
    # the board drafts finished client replies into Outlook unasked: the
    # minder feeds them to Master - Outlook (store_prompts.feed_outlook) and
    # lists them to the worker as owed (queue.undrafted). Off since
    # 2026-12-29: Ben found it too noisy. Ben's Draft in Outlook button works
    # either way
    "auto_draft": False,
}

SETTINGS: dict[str, float] = {
    "estimate_max_ratio": 1.5, "estimate_max_high": 24.0,
    "auto_checkin_hours": 4.0,  # the check-in veto window, business hours
    # the idle-session reaper (reaper.py): idle this long, checked this often
    "idle_reaper_minutes": 15.0, "idle_reaper_interval": 5.0,
    # upkeep.py: VPN probe interval; a fresh session's Messages ceiling
    # (thousands of tokens); quiet this long before a code restart
    "vpn_interval_minutes": 3.0, "clear_max_messages_k": 40.0, "restart_idle_minutes": 2.0,
    # autotask tops a client up to this many undelivered tasks
    "auto_task_buffer": 1.0,
    # a short task is queued to a busy session under this context use
    "queue_max_context_pct": 50.0,
    # retention (loop.retention, daily): token rows and quota snapshots
    "requests_keep_days": 180.0, "quota_keep_days": 30.0,
    # stall.py: a loop job with work waiting and no act this long is stalled
    "stall_hours": 6.0,
    # sweep.py: hung scratchpad scripts and Office automation older than this
    "sweep_hours": 2.0,
}

# Old switch names, accepted and ignored until the next release: the
# behaviour is always on now.
RETIRED: dict[str, bool] = {
    "ben_test": True, "ben_dedupe": True, "ben_cover": True, "ben_group_wide": True,
    "hold_rule": True, "case_checks": True, "defer_return": True, "workflow_propose": True,
    "auto_promote": True, "auto_estimate": True, "auto_checkin": True,
    "require_pipeline": True, "pipeline_create": True, "require_priority": True, "estimate_high": True,
    "vpn_watch": True, "auto_redispatch": True, "clear_check": True, "code_restart": True,
    "auto_review_dispatch": True, "hold_lift": True, "auto_revise": True, "auto_task_loose": True,
    "auto_checkin_task": True, "auto_queue": True,
}

# Behaviour that is always on in production but that a test may turn off to
# exercise something else (tests/conftest.py). Not stored, not settable.
FIXED: dict[str, bool] = {k: v for k, v in RETIRED.items() if v}


def toggle(conn: sqlite3.Connection, name: str) -> bool:
    if name not in TOGGLES:
        raise KeyError(f"unknown toggle {name!r}; known: {', '.join(TOGGLES)}")
    r = conn.execute("SELECT value FROM meta WHERE key=?", (f"switch:{name}",)).fetchone()
    return TOGGLES[name] if r is None else r[0] == "on"


def set_toggle(conn: sqlite3.Connection, name: str, on: bool) -> None:
    toggle(conn, name)  # validates the name
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", (f"switch:{name}", "on" if on else "off"))
    conn.commit()


def fixed(name: str) -> bool:
    """An always-on behaviour (a retired switch). Raises on a name that was
    never one, so a typo cannot read as off."""
    if name not in RETIRED:
        raise KeyError(f"unknown behaviour {name!r}")
    return FIXED.get(name, False)


def retired_warning(name: str) -> str:
    state = "always on now" if RETIRED[name] else "removed"
    return f"switch {name!r} is retired ({state}); ignored. It goes away next release."


def warn_retired(name: str) -> None:
    warnings.warn(retired_warning(name), DeprecationWarning, stacklevel=3)


def stale_rows(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    """`switch:<name>` meta rows left for retired names: ignored, listed so
    an operator sees that an old override no longer does anything."""
    out = []
    for r in conn.execute("SELECT key, value FROM meta WHERE key LIKE 'switch:%'"):
        name = r[0].split(":", 1)[1]
        if name in RETIRED:
            out.append((name, r[1]))
    return out


def setting(conn: sqlite3.Connection, name: str) -> float:
    if name not in SETTINGS:
        raise KeyError(f"unknown setting {name!r}; known: {', '.join(SETTINGS)}")
    r = conn.execute("SELECT value FROM meta WHERE key=?", (f"setting:{name}",)).fetchone()
    try:
        return float(r[0]) if r is not None else SETTINGS[name]
    except (TypeError, ValueError):
        return SETTINGS[name]


def set_setting(conn: sqlite3.Connection, name: str, value: float) -> None:
    setting(conn, name)  # validates the name
    if not value > 0:
        raise ValueError(f"{name} must be above 0")
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", (f"setting:{name}", repr(float(value))))
    conn.commit()
