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


# ----------------------------------------------------------- 2. refusal rule

from coord_mcp import config, gate, proof, store  # noqa: E402
from coord_mcp.db import connect, now  # noqa: E402

DAY = 86400


@pytest.fixture()
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DOCS_ROOT", tmp_path / "docs")
    c = connect(tmp_path / "t.db")
    config.FIXED["auto_checkin"] = True
    yield c
    c.close()


def _age(path, secs=-60):
    t = now() + secs
    os.utime(path, (t, t))


def _build(conn, tmp_path, client="Royal", spec=None, compile_="clean", runtime=None):
    src = tmp_path / f"xx{now()}{len(list(tmp_path.iterdir()))}.p"
    src.write_text("/* v1 */", encoding="utf-8")
    tid = store.create_task(conn, "code_change", "Fix shipper", spec or {"q": "x", "cvc": True},
                            assigned_to=client)["task_id"]
    res = {"done": True, "summary": "fixed", "files_changed": [{"path": str(src)}]}
    if compile_:
        res["compile"] = compile_
    if runtime:
        res["runtime"] = runtime
    store.complete_task(conn, tid, res)
    _age(src, -3600)
    return tid, src


def _evidence(client="Royal", name="run.png"):
    p = store.DOCS_ROOT / client / "work" / "evidence" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("proof", encoding="utf-8")
    return str(p)


def _verify(conn, build, client="Royal"):
    return store.create_task(conn, "code_change", "Run and check", {"verify_of": build}, assigned_to=client,
                             parent_id=build)["task_id"]


PASSED = {"outcome": "passed", "code_type": "screen", "how": "qrf", "where": "DEVL",
          "cases": {"ran": 2, "passed": 2, "failed": 0}}


def test_verify_needs_runtime_and_no_files(conn, tmp_path):
    b, _ = _build(conn, tmp_path)
    v = _verify(conn, b)
    with pytest.raises(ValueError, match="runtime"):
        store.complete_task(conn, v, dict(BASE))
    with pytest.raises(ValueError, match="changes no files"):
        store.complete_task(conn, v, {**BASE, "files_changed": [{"path": "x.p"}],
                                      "runtime": {"outcome": "not_run", "not_run_why": "no DEVL"}})
    store.complete_task(conn, v, {**BASE, "runtime": {"outcome": "not_run", "not_run_why": "no DEVL"}})


def test_evidence_must_exist_under_work_and_be_new(conn, tmp_path):
    b, _ = _build(conn, tmp_path)
    v = _verify(conn, b)
    with pytest.raises(ValueError, match="not on disk"):
        store.complete_task(conn, v, {**BASE, "runtime": {**PASSED, "evidence": [
            {"path": str(store.DOCS_ROOT / "Royal" / "work" / "nope.png"), "what": "x"}]}})
    outside = tmp_path / "elsewhere.png"
    outside.write_text("x", encoding="utf-8")
    with pytest.raises(ValueError, match="not under"):
        store.complete_task(conn, v, {**BASE, "runtime": {**PASSED, "evidence": [{"path": str(outside), "what": "x"}]}})
    old = _evidence(name="old.png")
    _age(old, -10 * DAY)
    with pytest.raises(ValueError, match="older"):
        store.complete_task(conn, v, {**BASE, "runtime": {**PASSED, "evidence": [{"path": old, "what": "x"}]}})
    store.complete_task(conn, v, {**BASE, "runtime": {**PASSED, "evidence": [{"path": _evidence(), "what": "x"}]}})


# ------------------------------------------------------------- 3. B1 step

def test_b1_has_run_and_check_between_build_and_review():
    from coord_mcp.workflows import definitions
    d = definitions.get("B1")
    keys = [s["key"] for s in d["steps"]]
    assert keys.index("build") < keys.index("verify") < keys.index("review")
    assert definitions.step_for(d, "code_change", {"verify_of": "abc"}, keys.index("build")) == "verify"
    assert definitions.step_for(d, "code_change", {"checkin_of": "abc"}) == "checkin"
    assert definitions.step_for(d, "code_change", {"cvc": True}, keys.index("handoff")) == "build"
    assert definitions.step_for(d, "code_change", {"verify_of": "x"}, keys.index("checkin")) == "verify"
