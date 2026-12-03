"""Deliverables: a working file, a definition-of-done review, and Ben's promote."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from coord_mcp import contracts, report, store
from coord_mcp.db import connect, now

CHECK = [{"item": "Every FDD has an hour estimate", "met": True}]


@pytest.fixture()
def conn(tmp_path):
    c = connect(tmp_path / "t.db")
    yield c
    c.close()


def _deliverable(conn, root, name="sizing-draft.html", client="Furlani", text="# v1"):
    (root / client / "work").mkdir(parents=True, exist_ok=True)
    (root / client / "work" / name).write_text(text, encoding="utf-8")
    tid = store.create_task(conn, "deliverable", "Sizing doc", {"q": "x"}, assigned_to=client)["task_id"]
    store.complete_task(conn, tid, {"done": True, "summary": "sized", "path": f"work/{name}",
                                    "deliverable_type": "sizing", "dod_path": "dod/sizing.md",
                                    "self_check": CHECK})
    return tid


def _review(conn, tid, verdict="approve", criteria=CHECK, findings=None):
    rid = store.create_task(conn, "dod_review", "Review sizing", {"q": "x"}, assigned_to="Furlani",
                            parent_id=tid)["task_id"]
    res = {"done": True, "verdict": verdict, "summary": "checked", "path": "work/sizing-draft.html",
           "dod_path": "dod/sizing.md", "criteria": criteria}
    if findings:
        res["findings"] = findings
    store.complete_task(conn, rid, res)
    return rid


def _stage(conn, root, tid):
    return next(d for d in store.deliverables(conn, root=root)["files"] if d["task_id"] == tid)


def test_an_approval_with_an_unmet_item_or_a_blocker_is_refused():
    base = {"done": True, "summary": "s", "path": "p.md", "dod_path": "d.md"}
    with pytest.raises(contracts.ValidationError, match="not met"):
        contracts.validate("dod_review", {**base, "verdict": "approve",
                                          "criteria": [{"item": "a", "met": False}]})
    with pytest.raises(contracts.ValidationError, match="blocker"):
        contracts.validate("dod_review", {**base, "verdict": "approve", "criteria": CHECK,
                                          "findings": [{"criterion": "a", "severity": "blocker", "note": "n"}]})
    with pytest.raises(contracts.ValidationError, match="every definition-of-done item"):
        contracts.validate("dod_review", {**base, "verdict": "approve", "criteria": []})
    ok = contracts.validate("dod_review", {**base, "verdict": "request_changes",
                                           "criteria": [{"item": "a", "met": False}]})
    assert ok["verdict"] == "request_changes"
    assert contracts.validate("dod_review", {"done": False, "reason": "no file", "retryable": True})


def test_stages_follow_the_newest_review(conn, tmp_path):
    tid = _deliverable(conn, tmp_path)
    assert _stage(conn, tmp_path, tid)["stage"] == "review"
    _review(conn, tid, "request_changes", [{"item": "Every FDD has an hour estimate", "met": False}])
    d = _stage(conn, tmp_path, tid)
    assert (d["stage"], d["reviews"]) == ("changes", 1)
    _review(conn, tid)
    d = _stage(conn, tmp_path, tid)
    assert (d["stage"], d["reviews"]) == ("approved", 2)
    names = [x["name"] for x in store.deliverables(conn, root=tmp_path)["files"]]
    assert names == ["sizing-draft.html"]  # the reviews name the same file; they are not deliverables


def test_promote_refuses_until_approved_and_unchanged(conn, tmp_path):
    tid = _deliverable(conn, tmp_path)
    with pytest.raises(ValueError, match="does not approve"):
        store.promote(conn, tid, root=tmp_path)
    _review(conn, tid, "escalate")
    with pytest.raises(ValueError, match="does not approve"):
        store.promote(conn, tid, root=tmp_path)
    _review(conn, tid)
    f = tmp_path / "Furlani" / "work" / "sizing-draft.html"
    later = now() + 120
    os.utime(f, (later, later))
    assert _stage(conn, tmp_path, tid)["stage"] == "stale"
    with pytest.raises(ValueError, match="review it again"):
        store.promote(conn, tid, root=tmp_path)
    other = store.create_task(conn, "investigation", "x", {"q": "x"})["task_id"]
    with pytest.raises(ValueError, match="only a finished deliverable"):
        store.promote(conn, other, root=tmp_path)


def test_promote_copies_a_new_version_and_never_overwrites(conn, tmp_path):
    tid = _deliverable(conn, tmp_path)
    _review(conn, tid)
    r = store.promote(conn, tid, root=tmp_path)
    out = tmp_path / "Furlani" / "deliverables" / "sizing-v1.html"
    assert r["version"] == 1 and r["dest"] == str(out) and out.read_text(encoding="utf-8") == "# v1"
    assert store.promote(conn, tid, root=tmp_path)["duplicate"] is True
    assert any("Promoted sizing-draft.html" in d["statement"] for d in store.get_decisions(conn, tid))
    assert _stage(conn, tmp_path, tid)["stage"] == "promoted"

    t2 = _deliverable(conn, tmp_path, text="# v2")
    _review(conn, t2)
    assert store.promote(conn, t2, root=tmp_path)["version"] == 2
    assert out.read_text(encoding="utf-8") == "# v1"
    final = [d for d in store.deliverables(conn, root=tmp_path)["files"] if d["stage"] == "final"]
    assert [(d["name"], d["version"]) for d in final] == [("sizing-v2.html", 2), ("sizing-v1.html", 1)]
    assert store.deliverable_path(conn, tid, str(out), root=tmp_path) == out


DRAFT_PAGE = ("<html><head><title>DRAFT - Agenda</title><style>.draft { color:red; }</style></head>\n"
              "<body>\n<p><span class=\"draft\">DRAFT</span></p>\n<h1>Agenda</h1>\n<p></p>\n"
              "<p>Draft rules <span class=\"tag draft-note\">keep</span></p>\n</body></html>")


def test_promote_strips_the_draft_title_and_badge_from_a_page(conn, tmp_path):
    tid = _deliverable(conn, tmp_path, name="agenda-DRAFT.html", text=DRAFT_PAGE)
    _review(conn, tid)
    out = Path(store.promote(conn, tid, root=tmp_path)["dest"])
    assert out.name == "agenda-v1.html"
    page = out.read_text(encoding="utf-8")
    assert "<title>Agenda</title>" in page and ">DRAFT<" not in page
    assert '<p><span class="draft">' not in page
    # Everything else stays: the CSS rule, an empty <p> the author wrote, other classes, the word in prose.
    assert ".draft { color:red; }" in page and "<p></p>" in page and "draft-note" in page and "Draft rules" in page
    src = tmp_path / "Furlani" / "work" / "agenda-DRAFT.html"
    assert src.read_text(encoding="utf-8") == DRAFT_PAGE
    assert store.promote(conn, tid, root=tmp_path)["duplicate"] is True


def test_strip_draft_marks_handles_a_trailing_title_and_leaves_clean_pages_alone():
    assert store.strip_draft_marks("<title>Agenda - DRAFT</title>") == "<title>Agenda</title>"
    assert store.strip_draft_marks("<title>Draft Agenda</title>") == "<title>Draft Agenda</title>"
    clean = "<title>Agenda</title><p>No marks</p>"
    assert store.strip_draft_marks(clean) == clean


def test_promote_needs_the_client_folder(conn, tmp_path):
    tid = store.create_task(conn, "deliverable", "x", {"q": "x"}, assigned_to="Nobody")["task_id"]
    store.complete_task(conn, tid, {"done": True, "summary": "s", "path": "a.html", "deliverable_type": "t",
                                    "dod_path": "d.md", "self_check": CHECK})
    _review(conn, tid)
    with pytest.raises(ValueError, match="no client folder"):
        store.promote(conn, tid, root=tmp_path)


def test_page_splits_final_from_in_progress_and_offers_promote(conn, tmp_path):
    tid = _deliverable(conn, tmp_path)
    _review(conn, tid)
    html = report.deliverables_page(store.deliverables(conn, root=tmp_path))
    assert "In progress" in html and 'action="/api/promote"' in html and "ready to promote" in html
    assert '<h2 class="section">Final</h2>' not in html
    store.promote(conn, tid, root=tmp_path)
    html = report.deliverables_page(store.deliverables(conn, root=tmp_path))
    assert '<h2 class="section">Final</h2>' in html and "sizing-v1.html" in html and "final v1" in html
    assert 'action="/api/promote"' not in html


def test_a_markdown_deliverable_is_refused_at_completion_and_promote(conn, tmp_path):
    base = {"done": True, "summary": "s", "deliverable_type": "sizing", "dod_path": "d.md", "self_check": CHECK}
    for path in ("work/a.md", "work/a.MD (report)", "C:/x/Notes.markdown"):
        with pytest.raises(contracts.ValidationError, match="Markdown is for agents only"):
            contracts.validate("deliverable", {**base, "path": path})
    for path in ("work/a.html", "work/FDD-SO-1.docx", "work/a.md.html", "work/plan.xlsx"):
        assert contracts.validate("deliverable", {**base, "path": path})
    # Finished before the rule: Promote still refuses it.
    (tmp_path / "Furlani" / "work").mkdir(parents=True)
    (tmp_path / "Furlani" / "work" / "old.md").write_text("# x", encoding="utf-8")
    tid = store.create_task(conn, "deliverable", "x", {"q": "x"}, assigned_to="Furlani")["task_id"]
    conn.execute("UPDATE tasks SET state='done', completed_at=?, result=? WHERE id=?",
                 (now(), '{"done": true, "path": "work/old.md"}', tid))
    _review(conn, tid)
    with pytest.raises(ValueError, match="is Markdown"):
        store.promote(conn, tid, root=tmp_path)


def test_promote_carries_the_workbook_behind_an_html_deliverable(conn, tmp_path):
    (tmp_path / "Furlani" / "work").mkdir(parents=True)
    (tmp_path / "Furlani" / "work" / "sizing-draft.xlsx").write_bytes(b"PK")
    tid = _deliverable(conn, tmp_path)
    _review(conn, tid)
    r = store.promote(conn, tid, root=tmp_path)
    out = tmp_path / "Furlani" / "deliverables"
    assert r["workbook"] == str(out / "sizing-v1.xlsx") and (out / "sizing-v1.xlsx").read_bytes() == b"PK"
    assert any("with sizing-v1.xlsx" in d["statement"] for d in store.get_decisions(conn, tid))


def test_promote_takes_both_files_a_result_path_names(conn, tmp_path):
    """'page.html ; book.xlsx (notes)': both listed, the workbook under its own
    name, promoted beside the page under the page's name."""
    work = tmp_path / "MAG" / "work"
    work.mkdir(parents=True)
    (work / "Plan-Timeline.html").write_text("<p>t</p>", encoding="utf-8")
    (work / "Plan-Breakdown.xlsx").write_bytes(b"PK")
    tid = store.create_task(conn, "deliverable", "Timeline", {"q": "x"}, assigned_to="MAG")["task_id"]
    store.complete_task(conn, tid, {"done": True, "summary": "s", "dod_path": "dod/t.md",
                                    "path": "work/Plan-Timeline.html ; work/Plan-Breakdown.xlsx (build: work/b.py)",
                                    "deliverable_type": "timeline", "self_check": CHECK})
    files = {d["name"]: d["exists"] for d in store.deliverables(conn, root=tmp_path)["files"] if d["task_id"] == tid}
    assert files == {"Plan-Timeline.html": True, "Plan-Breakdown.xlsx": True}
    _review(conn, tid)
    r = store.promote(conn, tid, root=tmp_path)
    out = tmp_path / "MAG" / "deliverables"
    assert r["dest"] == str(out / "Plan-Timeline-v1.html")
    assert (out / "Plan-Timeline-v1.xlsx").read_bytes() == b"PK"


def test_create_warns_when_a_deliverable_names_no_format(conn):
    warn = lambda spec: [w for w in store.create_task(conn, "deliverable", "t", spec, assigned_to="MAG",
                                                      pipeline_task_id="SP-1").get("warnings", [])]
    assert "missing" in warn({"q": "x"})[0]
    assert "Markdown is for agents only" in warn({"format": "md"})[0]
    assert warn({"format": "html + xlsx"}) == []


def test_a_pattern_path_is_refused_and_each_named_file_promotes_alone(conn, tmp_path):
    """'FDD-<1413|1414> <title>.docx' names nothing (MAG, 2026-11-02): refused
    at completion; a batch lists each file and Ben promotes them one by one."""
    work = tmp_path / "MAG" / "work"
    work.mkdir(parents=True)
    for n in ("FDD-1413 - DRAFT.docx", "FDD-1414 - DRAFT.docx"):
        (work / n).write_bytes(n.encode())
    tid = store.create_task(conn, "deliverable", "FDDs", {"q": "x"}, assigned_to="MAG")["task_id"]
    base = {"done": True, "summary": "s", "dod_path": "dod/fdd.md", "deliverable_type": "fdd", "self_check": CHECK}
    for bad in ("work/FDD-<1413|1414> <title> - DRAFT.docx", "work/FDD-1413 ... - DRAFT.docx"):
        with pytest.raises(contracts.ValidationError, match="pattern, not a file"):
            store.complete_task(conn, tid, {**base, "path": bad})
    store.complete_task(conn, tid, {**base, "path": "work/FDD-1413 - DRAFT.docx",
                                    "files": ["work/FDD-1414 - DRAFT.docx"]})
    _review(conn, tid)
    files = {d["name"]: d["stage"] for d in store.deliverables(conn, root=tmp_path)["files"] if d["task_id"] == tid}
    assert files == {"FDD-1413 - DRAFT.docx": "approved", "FDD-1414 - DRAFT.docx": "approved"}
    r = store.promote(conn, tid, root=tmp_path, path=str(work / "FDD-1414 - DRAFT.docx"))
    assert r["dest"] == str(tmp_path / "MAG" / "deliverables" / "FDD-1414-v1.docx")
    files = {d["name"]: d["stage"] for d in store.deliverables(conn, root=tmp_path)["files"]
             if d["task_id"] == tid and d["stage"] != "final"}
    assert files == {"FDD-1413 - DRAFT.docx": "approved", "FDD-1414 - DRAFT.docx": "promoted"}
    with pytest.raises(ValueError, match="not a file this deliverable names"):
        store.promote(conn, tid, root=tmp_path, path=str(work / "other.docx"))


def test_restate_replaces_a_pattern_path_with_the_files(conn, tmp_path):
    work = tmp_path / "MAG" / "work"
    work.mkdir(parents=True)
    (work / "FDD-1415 - DRAFT.docx").write_bytes(b"a")
    (work / "FDD-1423 - DRAFT.docx").write_bytes(b"b")
    tid = store.create_task(conn, "deliverable", "FDDs", {"q": "x"}, assigned_to="MAG")["task_id"]
    # A result from before the rule, written straight to the row.
    conn.execute("UPDATE tasks SET state='done', completed_at=?, result=? WHERE id=?",
                 (now(), '{"done": true, "summary": "s", "path": "MAG/work/FDD-1415 ... - DRAFT.docx", '
                  '"deliverable_type": "fdd", "dod_path": "d", "self_check": []}', tid))
    with pytest.raises(ValueError, match="not on disk"):
        store.restate_files(conn, tid, ["work/nope.docx"], root=tmp_path)
    r = store.restate_files(conn, tid, ["work/FDD-1415 - DRAFT.docx", "work/FDD-1423 - DRAFT.docx"], root=tmp_path)
    names = {d["name"]: d["exists"] for d in store.deliverables(conn, root=tmp_path)["files"] if d["task_id"] == tid}
    assert names == {"FDD-1415 - DRAFT.docx": True, "FDD-1423 - DRAFT.docx": True}
    assert any(d["id"] == r["decision_id"] for d in store.get_decisions(conn, tid))


def test_a_full_path_with_parentheses_stands_whole(tmp_path):
    f = tmp_path / "FDD-1416 Load Orders (35.16.13.2 xxoosold2.p) - DRAFT.docx"
    f.write_bytes(b"x")
    assert store._split_paths(str(f)) == [str(f)]


def test_an_elided_directory_is_not_a_bare_extension():
    raw = ("Darren .../Design/A.md; .../KDD-O2S-117 Bottle Deposit Line-Level Charges Framework.md l.221-240")
    out = store._split_paths(raw)  # used to raise ValueError and 400 the whole /deliverables page
    assert out[-1] == ".../KDD-O2S-117 Bottle Deposit Line-Level Charges Framework.md"
    assert store._split_paths("work/a.csv / .md") == ["work/a.csv", str(store.Path("work/a.md"))]


@pytest.mark.parametrize("raw", [". ; .md", "C:\\ / .md", "C:\\ ; .csv, .md", "work\x00x.md", "x" * 5000, "/ .md"])
def test_split_paths_never_raises(raw):
    # A previous token with no name ('.', a drive root) used to raise ValueError
    # from with_suffix and 400 the whole /deliverables page.
    out = store._split_paths(raw)
    assert isinstance(out, list) and all(isinstance(x, str) for x in out)
    assert store._split_paths(". ; .md") == [".", ".md"]


def test_page_shows_a_bar_per_client_and_the_path_only_on_hover(conn, tmp_path):
    """UI review O3: one stacked bar per client (in progress / ready to
    promote / final); the full path is a tooltip, not a printed line."""
    tid = _deliverable(conn, tmp_path)
    _review(conn, tid)
    v = store.deliverables(conn, root=tmp_path)
    html = report.deliverables_page(v)
    path = v["files"][0]["path"]
    assert 'class="card cbars"' in html and '<span class="cname">Furlani</span>' in html
    assert 'class="b-ready"' in html and 'title="1 ready to promote"' in html
    assert f'class="dlname" title="{path}"' in html and '<div class="path">' not in html
    assert f"<code>{tid}</code>" not in html and 'action="/api/promote"' in html


def test_split_paths_keeps_parenthesised_file_names(tmp_path):
    a = tmp_path / "FDD-319 Freight (3PL).docx"
    b = tmp_path / "FDD-420 Fcst (Year).docx"
    a.write_text("x")
    b.write_text("x")
    assert store._split_paths(f"{a} ; {b}") == [str(a), str(b)]


def test_split_paths_relative_parenthesised_names():
    raw = "work/a (3PL) - DRAFT.docx ; work/b - DRAFT.docx ; work/c (x.p) - DRAFT.docx"
    assert store._split_paths(raw) == ["work/a (3PL) - DRAFT.docx", "work/b - DRAFT.docx", "work/c (x.p) - DRAFT.docx"]


def test_split_paths_single_relative_parenthesised_name():
    # auto-promote refused these whole names as '...Round-Trip is not on disk' (2026-12-03)
    raw = "MAG/work/FDD-I2C-1009 MAPS Commission Invoice Round-Trip (QAD-MAPS) (7.13.20.18 x.p) - DRAFT rev 0.12.docx"
    assert store._split_paths(raw) == [raw]
    assert store._split_paths("work/FDD-I2P-319 MAG Freight Voucher (3PL) Upload - DRAFT.docx") == [
        "work/FDD-I2P-319 MAG Freight Voucher (3PL) Upload - DRAFT.docx"]
    assert store._split_paths("work/x.md (report, per-group tables)") == ["work/x.md"]
    assert store._split_paths("work/a.csv (x) / b.md") == ["work/a.csv"]  # a note, not one name


def test_promote_of_a_file_already_named_v1_adds_no_second_suffix(conn, tmp_path):
    # 13 MAG client copies named '...-v1.docx' were promoted as '...-v1-v1' (11-04, 12-01)
    tid = _deliverable(conn, tmp_path, name="answers-v1.html")
    _review(conn, tid)
    assert Path(store.promote(conn, tid, root=tmp_path)["dest"]).name == "answers-v1.html"
    t2 = _deliverable(conn, tmp_path, name="answers-v1.html", text="# v2")
    _review(conn, t2)
    assert Path(store.promote(conn, t2, root=tmp_path)["dest"]).name == "answers-v2.html"
