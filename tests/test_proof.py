"""Proof of done for code (proof.py; Ben, 2026-12-07)."""

from __future__ import annotations

import os

import pytest

from coord_mcp import contracts

BASE = {"done": True, "summary": "built", "files_changed": []}
EV = [{"path": "C:/x/work/evidence/run.png", "what": "screen after save"}]


def _rt(**kw):
    return {**BASE, "runtime": kw}


# ------------------------------------------------------------- 1. contract

def test_runtime_is_optional():
    assert "runtime" not in contracts.validate("code_change", dict(BASE))


def test_passed_with_evidence_is_accepted():
    r = contracts.validate("code_change", _rt(outcome="passed", code_type="screen", how="qrf", where="DEVL",
                                              cases={"ran": 3, "passed": 3, "failed": 0}, evidence=EV))
    assert r["runtime"]["outcome"] == "passed"


@pytest.mark.parametrize("rt, bit", [
    ({"outcome": "not_run"}, "not_run_why"),
    ({"outcome": "passed", "code_type": "batch", "how": "devl_log"}, "evidence"),
    ({"outcome": "passed", "code_type": "batch", "evidence": EV}, "how"),
    ({"outcome": "passed", "how": "devl_log", "evidence": EV}, "code_type"),
    ({"outcome": "passed", "code_type": "batch", "how": "devl_log", "evidence": EV,
      "cases": {"ran": 2, "passed": 1, "failed": 1}}, "cases.failed"),
    ({"outcome": "passed", "code_type": "report", "how": "devl_log", "evidence": EV}, "user side"),
])
def test_runtime_rules_refuse(rt, bit):
    with pytest.raises(contracts.ValidationError) as e:
        contracts.validate("code_change", _rt(**rt))
    assert bit in str(e.value)


def test_batch_with_devl_log_is_accepted():
    contracts.validate("code_change", _rt(outcome="passed", code_type="batch", how="devl_log", evidence=EV))


def test_not_run_with_why_is_accepted():
    contracts.validate("code_change", _rt(outcome="not_run", not_run_why="no DEVL access"))
