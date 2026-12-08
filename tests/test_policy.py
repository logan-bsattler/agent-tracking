"""One list of board-written decisions, and the landing rules' order (simplicity S6)."""

from __future__ import annotations

from coord_mcp import policy, store, upkeep
from coord_mcp.workflows import creators, sla


def test_old_prefix_names_come_from_the_one_list():
    assert set(store.NOT_HOLD_PREFIXES) == {
        "Workflow engine:", "Engine drafted reply", "Proceed on master default", "Ben-direct hand-back",
        "VPN watch:", "Upkeep:", "Wait met:", "Auto-task:", "Check-in released", "Run and check:",
        "Next round:", "Notes round:", "Findings of review", "Priority of"}
    assert set(sla.AUTOMATED_PREFIXES) == {
        "Workflow engine:", "Engine drafted reply", "Covered:", "Auto-deferred", "Return dates", "Precedent:",
        "Master default: Ben loose end", "Restated deliverable", "Pipeline note", "Check-in auto-approved",
        "Check-in released", "Check-in auto-approval", "Auto-task:", "Estimate auto-accepted",
        "Auto-promoted:", "Expired twice:", "Wait met:", "Next round:", "Notes round:", "Findings of review",
        "Run and check:"}
    assert set(creators.CREATOR_PREFIXES) == {"Workflow engine:", "Auto-task:", "Engine drafted reply",
                                              "Check-in released", "Run and check:"}
    assert upkeep.DECISION_PREFIXES == ("VPN watch:", "Upkeep:")
    assert set(policy.CREATOR) <= set(policy.NOT_HOLD) & set(policy.AUTOMATED)
    assert set(policy.BEN_CLOSE) <= set(policy.AUTOMATED)
    assert len({p for p, _w, _t in policy.RULES}) == len(policy.RULES)


def test_ben_policy_list_order():
    # landing first (complete_task order), then the loop's
    assert policy.BEN_CLOSE == ("Covered:", "Master default: Ben loose end", "Estimate auto-accepted",
                                "Auto-promoted:", "Precedent:", "Check-in auto-approved", "Auto-deferred",
                                "Expired twice:")
    assert policy.writer("Covered: Ben loose end x closed") == "queue.settle_landing (ben_cover)"
    assert policy.writer("Ben ruled: go") is None


def test_landing_rule_order_is_pinned():
    assert [n for n, _ in store.REFUSAL_RULES] == ["reason", "grouped", "landing", "proof"]
    assert [n for n, _ in store.CLOSE_RULES] == ["route", "settle", "review", "next_round", "set_aside"]
    assert [n for n, _ in store.AFTER_CLOSE_RULES] == ["auto_promote", "warnings", "hand_back"]
