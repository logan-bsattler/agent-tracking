"""Decisions the board writes by itself: one list (simplicity S6, 2026-11-27).

Before this, three modules each kept their own tuple of decision prefixes
(store.NOT_HOLD_PREFIXES, workflows.sla.AUTOMATED_PREFIXES,
workflows.creators.CREATOR_PREFIXES) plus upkeep.DECISION_PREFIXES, and a new
rule had to be added to the right ones by hand. Each row here names the
prefix, the code that writes it, and what it is:

- ``creator``: a task creator recording the task it made (creators.py).
- ``not_hold``: bookkeeping, never a hold, even on an undelivered task.
- ``automated``: the board acting, not master, so it never quiets a case's
  step limit (workflows/sla.py).
- ``ben_close``: closes one of Ben's loose ends on his behalf. Together these
  rows are the Ben-queue policy list: every automatic way an item leaves his
  queue, in the order a result meets them at landing, then the daily ones.

The old tuple names stay, derived from this list, with the same members.
Decision texts are unchanged: master's manual and the minder match on them.
"""

from __future__ import annotations

# (prefix, writer, tags). Order inside a tag is the order a result meets the
# rule; tests/test_policy.py pins the ben_close order. Every ben_close row is
# also automated: the board closing a Ben item is not master acting on a case
# (2026-11-30: Estimate auto-accepted and Auto-promoted: were missing, so they
# quieted a case's step limit).
RULES: tuple[tuple[str, str, frozenset[str]], ...] = tuple((p, w, frozenset(t)) for p, w, t in (
    # task creators
    ("Workflow engine:", "workflows/engine.py", {"creator", "not_hold", "automated"}),
    ("Engine drafted reply", "workflows/engine.py", {"creator", "not_hold", "automated"}),
    ("Auto-task:", "autotask.py", {"creator", "not_hold", "automated"}),
    ("Check-in released", "checkin_auto.py", {"creator", "not_hold", "automated"}),
    ("Run and check:", "proof.py", {"creator", "not_hold", "automated"}),
    # bookkeeping that never holds
    ("Proceed on master default", "master (holds become working defaults)", {"not_hold"}),
    ("Ben-direct hand-back", "direct.py", {"not_hold"}),
    ("VPN watch:", "upkeep.py", {"not_hold", "upkeep"}),
    ("Upkeep:", "upkeep.py", {"not_hold", "upkeep"}),
    ("Wait met:", "waits.py", {"not_hold", "automated"}),
    # Setting a priority reorders work; until 2026-12-01 it held the task.
    ("Priority of", "priority.set_priority", {"not_hold"}),
    # A review opening or feeding a revision records it on that task; until
    # 2026-11-30 these read as master holding it, so no revision auto-dispatched.
    ("Next round:", "store_deliverables.next_round", {"not_hold", "automated"}),
    ("Notes round:", "store_deliverables.next_round", {"not_hold", "automated"}),
    ("Findings of review", "store_deliverables.next_round, direct.py", {"not_hold", "automated"}),
    # Ben-queue policy, at landing (store.complete_task, in this order)
    ("Covered:", "queue.settle_landing (ben_cover)", {"automated", "ben_close"}),
    ("Master default: Ben loose end", "queue.settle_landing (ben_precedent)", {"automated", "ben_close"}),
    ("Estimate auto-accepted", "estimate.settle (auto band)", {"automated", "ben_close"}),
    ("Auto-promoted:", "store.auto_promote", {"automated", "ben_close"}),
    # Ben-queue policy, on the loop
    ("Precedent:", "workflows/precedent.py", {"automated", "ben_close"}),
    ("Check-in auto-approved", "checkin_auto.py", {"automated", "ben_close"}),
    ("Auto-deferred", "queue.expire (14-day expiry)", {"automated", "ben_close"}),
    ("Expired twice:", "queue.expire (second expiry closes, rec 1(b))", {"automated", "ben_close"}),
    # other board records
    ("Check-in auto-approval", "checkin_auto.py (lapsed, withdrawn)", {"automated"}),
    ("Return dates", "defer.py", {"automated"}),
    ("Restated deliverable", "store.restate", {"automated"}),
    ("Pipeline note", "master / pipeline notes", {"automated"}),
))


def prefixes(tag: str) -> tuple[str, ...]:
    """Every prefix carrying tag, in list order."""
    return tuple(p for p, _w, tags in RULES if tag in tags)


def writer(statement: str) -> str | None:
    """Which board rule wrote this decision, or None (master or Ben)."""
    for p, w, _tags in RULES:
        if statement.startswith(p):
            return w
    return None


CREATOR = prefixes("creator")
NOT_HOLD = prefixes("not_hold")
AUTOMATED = prefixes("automated")
UPKEEP = prefixes("upkeep")
BEN_CLOSE = prefixes("ben_close")


def main() -> int:
    for p, w, tags in RULES:
        print(f"{p:<32} {','.join(sorted(tags)):<32} {w}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
