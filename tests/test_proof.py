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


# ----------------------------------------- 4-5. loop pass, Ben's calls, check-in

from coord_mcp import checkin_auto  # noqa: E402

CHECK = [{"item": "Compiles", "met": True}]


def _gates(conn):
    dec = store.record_decision(conn, "Ben approved the checklists", "his ruling")
    gate.start(conn, dec["decision_id"])
    dec = store.record_decision(conn, "Ben: proof of done goes live", "his ruling")
    return proof.start(conn, dec["decision_id"])


def _review(conn, parent):
    rid = store.create_task(conn, "dod_review", "Review", {"q": "x"}, assigned_to="Royal",
                            parent_id=parent)["task_id"]
    store.complete_task(conn, rid, {"done": True, "verdict": "approve", "summary": "ok", "path": "x.p",
                                    "dod_path": "dod/cvc-code.md", "criteria": CHECK})
    return rid


def test_nothing_before_cutover(conn, tmp_path):
    b, _ = _build(conn, tmp_path)
    assert proof.run(conn) == []
    proof.require(conn, b, "Check-in")  # no raise


def test_spawn_once_and_pass(conn, tmp_path):
    _gates(conn)
    b, _ = _build(conn, tmp_path)
    _review(conn, b)
    assert proof.state(conn, b)["state"] == "missing"
    out = proof.run(conn)
    assert [o["action"] for o in out] == ["spawned"]
    v = out[0]["task_id"]
    assert proof.run(conn) == []  # one run at a time
    assert proof.state(conn, b)["state"] == "running"
    c = checkin_auto.check(conn, b)
    assert not c["ok"] and c["why"].startswith("proof:")
    with pytest.raises(ValueError, match="not proven"):
        gate.check_checkin(conn, "code_change", {"checkin_of": b})
    assert conn.execute("SELECT 1 FROM decisions WHERE statement LIKE ?", (f"Run and check: {v}%",)).fetchone()
    store.complete_task(conn, v, {**BASE, "runtime": {**PASSED, "evidence": [{"path": _evidence(), "what": "x"}]}})
    s = proof.state(conn, b)
    assert s["state"] == "passed" and s["source"] == v
    assert checkin_auto.check(conn, b)["ok"]


def test_files_changed_after_run_is_stale(conn, tmp_path):
    _gates(conn)
    b, src = _build(conn, tmp_path)
    v = proof.run(conn)[0]["task_id"]
    store.complete_task(conn, v, {**BASE, "runtime": {**PASSED, "evidence": [{"path": _evidence(), "what": "x"}]}})
    _age(src, +120)
    assert proof.state(conn, b)["state"] == "stale"


def test_no_spawn_without_clean_compile(conn, tmp_path):
    _gates(conn)
    b, _ = _build(conn, tmp_path, compile_="warnings")
    assert proof.run(conn) == []
    assert [r["id"] for r in proof.to_test(conn)] == [b]


def test_not_proof_code_is_untouched(conn, tmp_path):
    _gates(conn)
    b, _ = _build(conn, tmp_path, client="MAG", spec={"q": "workbook script"})
    assert proof.state(conn, b)["state"] == "none"
    assert proof.run(conn) == []


def test_not_run_goes_to_ben_and_untested_check_in(conn, tmp_path):
    _gates(conn)
    b, _ = _build(conn, tmp_path)
    rid = _review(conn, b)
    v = proof.run(conn)[0]["task_id"]
    store.complete_task(conn, v, {**BASE, "runtime": {"outcome": "not_run", "not_run_why": "no DEVL login"}})
    out = proof.run(conn)
    assert [o["action"] for o in out] == ["untested"]
    assert proof.run(conn) == []  # one item per run
    item = conn.execute("SELECT * FROM follow_ups WHERE id=?", (out[0]["follow_up"],)).fetchone()
    assert item["who"] == "Ben" and item["what"].startswith("Untested:")
    row = proof.to_test(conn)[0]
    assert row["id"] == b and row["why"] == "no DEVL login" and row["item"] == item["id"]
    assert proof.state(conn, b)["blocked"] == "untested, Ben's call"
    r = proof.act(conn, b, "untested_ok")
    assert r["closed"] == [item["id"]]
    assert proof.state(conn, b)["state"] == "untested_ok"
    assert proof.untested(conn, b)
    assert proof.to_test(conn) == []
    checkin_auto.ensure(conn)
    a = checkin_auto.approve(conn, b, rid, now())
    st = conn.execute("SELECT statement FROM decisions WHERE id=?", (a["decision_id"],)).fetchone()[0]
    assert st.startswith("Check-in auto-approved for") and "untested" in st


@pytest.mark.parametrize("key, st, closes", [("testing", "testing", False), ("kept_back", "kept_back", True),
                                            ("passed_by_hand", "passed", True)])
def test_ben_calls(conn, tmp_path, key, st, closes):
    _gates(conn)
    b, _ = _build(conn, tmp_path)
    v = proof.run(conn)[0]["task_id"]
    store.complete_task(conn, v, {**BASE, "runtime": {"outcome": "not_run", "not_run_why": "no access"}})
    proof.run(conn)
    r = proof.act(conn, b, key)
    assert bool(r["closed"]) is closes
    assert proof.state(conn, b)["state"] == st
    with pytest.raises(ValueError):
        proof.act(conn, b, "nope")


def test_failed_run_owes_a_fix(conn, tmp_path):
    _gates(conn)
    b, _ = _build(conn, tmp_path)
    v = proof.run(conn)[0]["task_id"]
    store.complete_task(conn, v, {**BASE, "runtime": {"outcome": "failed", "code_type": "batch", "how": "devl_log",
                                                      "cases": {"ran": 2, "passed": 1, "failed": 1}}})
    out = proof.run(conn)
    assert [o["action"] for o in out] == ["fix"]
    who, what = conn.execute("SELECT who, what FROM follow_ups WHERE id=?", (out[0]["follow_up"],)).fetchone()
    assert who == "Royal" and what.startswith(f"Fix {b}: the run failed")


def test_start_proof_command(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("COORD_DB", str(tmp_path / "cli.db"))
    assert gate.main(["start-proof", "nope"]) == 1
    c = connect(tmp_path / "cli.db")
    dec = store.record_decision(c, "Ben: proof of done goes live", "his ruling")["decision_id"]
    c.commit()
    c.close()
    assert gate.main(["start-proof", dec]) == 0
    assert "proof gate started" in capsys.readouterr().out


# --------------------------------------------- 6-7. Promote gate, pipeline note

from coord_mcp import queue  # noqa: E402
from coord_mcp import store_deliverables  # noqa: E402


def _deliverable(conn, parent, client="MAG"):
    page = store.DOCS_ROOT / client / "work" / "out.html"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text("<p>x</p>", encoding="utf-8")
    _age(page, -600)
    d = store.create_task(conn, "deliverable", "Workbook page", {"q": "x"}, assigned_to=client,
                          parent_id=parent)["task_id"]
    store.complete_task(conn, d, {"done": True, "summary": "x", "path": str(page), "deliverable_type": "report",
                                  "dod_path": "dod/report.md", "self_check": CHECK})
    rid = conn.execute("SELECT id FROM tasks WHERE parent_id=? AND kind='dod_review'", (d,)).fetchone()
    rid = rid[0] if rid else store.create_task(conn, "dod_review", "Review", {"q": "x"}, assigned_to=client,
                                                parent_id=d)["task_id"]
    store.complete_task(conn, rid, {"done": True, "verdict": "approve", "summary": "ok", "path": str(page),
                                    "dod_path": "dod/report.md", "criteria": CHECK})
    return d


def test_promote_waits_on_proof_for_code_with_no_checkin(conn, tmp_path):
    config.FIXED["auto_promote"] = False
    _gates(conn)
    b, _ = _build(conn, tmp_path, client="MAG", spec={"q": "x", "proof": True}, compile_=None)
    d = _deliverable(conn, b)
    assert proof.code_of(conn, d) == b
    with pytest.raises(ValueError, match="Promote refused"):
        store_deliverables.promote(conn, d, root=store.DOCS_ROOT)
    proof.act(conn, b, "passed_by_hand")
    assert store_deliverables.promote(conn, d, root=store.DOCS_ROOT)


def test_pipeline_note_says_untested(conn, tmp_path):
    _gates(conn)
    b, _ = _build(conn, tmp_path)
    assert "(untested)" not in queue.pipeline_note_text(conn, b)
    proof.act(conn, b, "untested_ok")
    assert queue.pipeline_note_text(conn, b).endswith(" (untested)")


# ------------------------------------------------------------- 8. pages

def test_pages_render(conn, tmp_path):
    from coord_mcp import report, tests_page
    _gates(conn)
    b, _ = _build(conn, tmp_path)
    v = proof.run(conn)[0]["task_id"]
    store.complete_task(conn, v, {**BASE, "runtime": {"outcome": "not_run", "not_run_why": "no DEVL login"}})
    proof.run(conn)
    html = tests_page.tests_page(proof.to_test(conn), True)
    assert f'id="t-{b}"' in html and "Check in untested" in html and "no DEVL login" in html
    d = store_deliverables.task_detail(conn, b)
    page = report.task_page(d, b)
    assert "Check-in not auto-approved" in page and "untested, Ben&#x27;s call" in page.replace("'", "&#x27;")
    assert 'id="proof"' in page and v in page
    child = report.task_page(store_deliverables.task_detail(conn, v), v)
    assert f'/board/task/{b}' in child and 'id="proof"' in child
    assert report.home_data(conn)["to_test"] == 1
    proof.act(conn, b, "testing")
    assert "Passed by hand" in tests_page.tests_page(proof.to_test(conn), True)
