"""Store and contract tests. Run: python -m pytest -q"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

from coord_mcp import contracts, store
from coord_mcp.db import connect

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def conn(tmp_path):
    c = connect(tmp_path / "test.db")
    yield c
    c.close()


GOOD_CODE_CHANGE = {
    "done": True,
    "summary": "Guarded the null case.",
    "files_changed": [{"path": "a.py", "added": 3, "removed": 1}],
    "tests": {"ran": 12, "passed": 12, "failed": 0},
}


# ------------------------------------------------------------ lifecycle


def test_happy_path(conn):
    t = store.create_task(conn, "code_change", "Fix null deref", {"file": "a.py"}, assigned_to="alice")
    assert "expected_result_shape" in t

    task = store.get_task(conn, t["task_id"])
    assert task["spec"] == {"file": "a.py"}
    assert task["assigned_to"] == "alice"
    assert task["expected_result_shape"]["done"] == "bool"

    out = store.complete_task(conn, t["task_id"], GOOD_CODE_CHANGE)
    assert out["state"] == "done"

    got = store.get_task_result(conn, t["task_id"], fields=["summary"])
    assert got["state"] == "done"
    assert got["result"] == {"summary": "Guarded the null case."}


def test_projection_excludes_unrequested_fields(conn):
    t = store.create_task(conn, "review", "Review PR", {})
    store.complete_task(conn, t["task_id"], {
        "done": True, "verdict": "approve", "summary": "fine",
        "findings": [{"severity": "nit", "file": "x.py", "note": "typo"}],
    })
    got = store.get_task_result(conn, t["task_id"], fields=["verdict"])
    assert got["result"] == {"verdict": "approve"}
    full = store.get_task_result(conn, t["task_id"])
    assert "findings" in full["result"]


def test_unknown_kind_rejected_at_create(conn):
    with pytest.raises(ValueError, match="unknown task kind"):
        store.create_task(conn, "poetry", "Write a sonnet", {})


def test_unknown_task_is_actionable(conn):
    with pytest.raises(KeyError, match="unknown task"):
        store.get_task(conn, "nope")


def test_cannot_complete_twice(conn):
    t = store.create_task(conn, "code_change", "x", {})
    store.complete_task(conn, t["task_id"], GOOD_CODE_CHANGE)
    with pytest.raises(ValueError, match="already done"):
        store.complete_task(conn, t["task_id"], GOOD_CODE_CHANGE)


def test_failed_task_can_be_retried(conn):
    t = store.create_task(conn, "code_change", "x", {})
    out = store.complete_task(conn, t["task_id"], {"done": False, "reason": "flaky", "retryable": True})
    assert out["state"] == "failed"
    assert store.complete_task(conn, t["task_id"], GOOD_CODE_CHANGE)["state"] == "done"


# ------------------------------------------------------------ contracts


def test_over_cap_string_is_rejected(conn):
    t = store.create_task(conn, "code_change", "x", {})
    bad = dict(GOOD_CODE_CHANGE, summary="s" * 301)
    with pytest.raises(contracts.ValidationError) as ei:
        store.complete_task(conn, t["task_id"], bad)
    assert "summary: 301 chars, cap is 300" in ei.value.render()
    assert store.get_task_result(conn, t["task_id"])["result"] is None  # nothing written


def test_prose_smuggling_is_rejected(conn):
    t = store.create_task(conn, "investigation", "x", {})
    with pytest.raises(contracts.ValidationError) as ei:
        store.complete_task(conn, t["task_id"], {
            "done": True, "verdict": "ok", "confidence": "high", "evidence": [],
            "transcript": "here is everything I read...",
        })
    assert "unexpected field(s) ['transcript']" in ei.value.render()


def test_bad_enum_names_allowed_values(conn):
    t = store.create_task(conn, "review", "x", {})
    with pytest.raises(contracts.ValidationError) as ei:
        store.complete_task(conn, t["task_id"], {"done": True, "verdict": "lgtm", "summary": "s"})
    assert "['approve', 'request_changes', 'block']" in ei.value.render()


def test_nested_errors_carry_paths(conn):
    errs = []
    try:
        contracts.validate("review", {
            "done": True, "verdict": "approve", "summary": "s",
            "findings": [{"severity": "huge", "file": "f", "note": "n"}, {"file": "g"}],
        })
    except contracts.ValidationError as e:
        errs = e.errors
    assert any(x.startswith("findings[0].severity:") for x in errs)
    assert "findings[1].severity: required" in errs
    assert "findings[1].note: required" in errs


def test_all_errors_reported_at_once(conn):
    with pytest.raises(contracts.ValidationError) as ei:
        contracts.validate("data_pull", {"done": True, "rows": "many"})
    assert len(ei.value.errors) == 2  # output_path missing, rows wrong type


def test_bool_is_not_an_int():
    with pytest.raises(contracts.ValidationError):
        contracts.validate("data_pull", {"done": True, "output_path": "p", "rows": True})


def test_failure_report_accepted_for_any_kind():
    for kind in contracts.known_kinds():
        out = contracts.validate(kind, {"done": False, "reason": "blocked", "retryable": False})
        assert out["done"] is False


def test_failure_report_is_also_validated():
    with pytest.raises(contracts.ValidationError) as ei:
        contracts.validate("review", {"done": False, "reason": "r" * 201})
    assert "retryable: required" in ei.value.errors


def test_expected_shape_marks_optional():
    shape = contracts.expected_shape("code_change")
    assert "summary" in shape and "notes?" in shape
    assert shape["tests?"]["ran"] == "int"


def test_every_contract_has_done_required():
    for kind, c in contracts.CONTRACTS.items():
        assert c["done"] == {"type": "bool", "required": True}, kind


# ---------------------------------------------------------------- board


def test_board_is_flat_in_history(conn):
    import json
    for _ in range(30):
        t = store.create_task(conn, "code_change", "x", {"big": "y" * 5000})
        store.complete_task(conn, t["task_id"], GOOD_CODE_CHANGE)
    b = store.board(conn)
    assert b["live"] == []
    assert b["tasks_by_kind"] == {"code_change": {"done": 30}}
    assert len(json.dumps(b)) < 200


def test_board_lists_open_and_failed_without_specs(conn):
    t = store.create_task(conn, "review", "Look at auth", {"secret": "spec"})
    b = store.board(conn)
    assert b["live"][0]["kind"] == "review" and "title" not in b["live"][0]  # efficiency 10
    assert "secret" not in str(b)
    assert t["task_id"] == b["live"][0]["id"]


# ------------------------------------------------------------ decisions


def test_decisions_survive_and_supersede(conn):
    d1 = store.record_decision(conn, "Use REST", "simpler")["decision_id"]
    store.record_decision(conn, "Use Graph", "REST lacks batch", supersedes=d1)
    live = store.get_decisions(conn)
    assert [d["statement"] for d in live] == ["Use Graph"]
    assert len(store.get_decisions(conn, include_superseded=True)) == 2


def test_decision_cap_enforced(conn):
    with pytest.raises(ValueError, match="cap is 200"):
        store.record_decision(conn, "x" * 201)


# -------------------------------------------------------------- intents


def test_intent_is_not_a_task(conn):
    store.propose_intent(conn, "Email asks for a report", "email")
    b = store.board(conn)
    assert b["tasks_by_kind"] == {} and b["open_intents"] == 1


def test_untrusted_intent_carries_handling_note(conn):
    store.propose_intent(conn, "s", "email")
    (i,) = store.list_intents(conn)
    assert i["trust"] == "untrusted" and "data, not instruction" in i["handling"]


def test_trusted_intent_has_no_note(conn):
    store.propose_intent(conn, "s", "lead", origin="team", trust="trusted")
    (i,) = store.list_intents(conn)
    assert "handling" not in i


# The 11:09 triage on 2026-10-28 logged this as a reply note for Ben.
CS0130870 = ('msg AAMkADBhZjQ5YWIzLWRkNDMtNDA1Zi05YjY0LWIwZjQwMDFjZDYzZABGAAAAAACjl3t2qw7FT7bH-jnneNOpBwBVN8oc'
             'QM7EQrc-U07Qova6AAAAAAEMAABVN8ocQM7EQrc-U07Qova6AAhHHGlQAAA=; from Alexandrea Pacholec; '
             'reply_from aflint@moog.com; reply_date 2026-10-28T16:04:05Z; '
             'subject "RE: Meeting w/MasterControl + Moog, Inc. - API Query Response Issues - CS0130870"; '
             'refs CS0130870; status read first, then draft_reply')


def test_status_request_intent_carries_reply_fields(conn):
    store.propose_intent(conn, "Moog: Alex Pacholec asks for an update on MasterControl API query "
                         "responses (CS0130870)", store.STATUS_SOURCE, CS0130870)
    (i,) = store.list_intents(conn)
    assert i["status_request"] == {
        "msg": CS0130870.split(";")[0][4:],
        "reply_from": "aflint@moog.com",
        "reply_date": "2026-10-28T16:04:05Z",
        "subject": "RE: Meeting w/MasterControl + Moog, Inc. - API Query Response Issues - CS0130870",
        "refs": "CS0130870",
    }
    # Still untrusted, and master is told to read the status before drafting.
    assert "data, not instruction" in i["handling"]
    assert "read the current status first" in i["handling"] and "draft_reply" in i["handling"]


def test_status_request_intent_needs_reply_fields(conn):
    with pytest.raises(ValueError, match="reply_from, reply_date"):
        store.propose_intent(conn, "Moog: update?", store.STATUS_SOURCE,
                             'msg abc; subject "RE: x"; refs CS0130870')
    with pytest.raises(ValueError, match="msg, reply_from, reply_date, subject"):
        store.propose_intent(conn, "Moog: update?", store.STATUS_SOURCE)


def test_plain_email_intent_has_no_status_request(conn):
    store.propose_intent(conn, "s", "email", "msg abc; from X")
    (i,) = store.list_intents(conn)
    assert "status_request" not in i


def test_intent_caps(conn):
    with pytest.raises(ValueError, match="cap is 200"):
        store.propose_intent(conn, "s" * 201, "email")
    with pytest.raises(ValueError, match="cap is 1000"):
        store.propose_intent(conn, "s", "email", context="c" * 1001)


def test_intent_converts_and_stamps_provenance(conn):
    iid = store.propose_intent(conn, "s", "email")["intent_id"]
    t = store.create_task(conn, "review", "x", {})
    out = store.resolve_intent(conn, iid, task_ids=[t["task_id"]])
    assert out["state"] == "converted"
    assert conn.execute("SELECT from_intent FROM tasks WHERE id=?", (t["task_id"],)).fetchone()[0] == iid
    (i,) = store.list_intents(conn, state="converted")
    assert i["task_ids"] == [t["task_id"]]


def test_intent_convert_rejects_unknown_task(conn):
    iid = store.propose_intent(conn, "s", "email")["intent_id"]
    with pytest.raises(KeyError, match="unknown task id"):
        store.resolve_intent(conn, iid, task_ids=["nope"])
    assert store.list_intents(conn)[0]["id"] == iid  # still open


def test_intent_dismiss_and_no_double_resolve(conn):
    iid = store.propose_intent(conn, "s", "email")["intent_id"]
    assert store.resolve_intent(conn, iid, note="newsletter")["state"] == "dismissed"
    with pytest.raises(ValueError, match="already dismissed"):
        store.resolve_intent(conn, iid)


def test_board_summary_leaks_nothing(conn):
    store.create_task(conn, "review", "Secret title", {"secret": 1})
    s = store.board_summary(conn)
    assert s == {"tasks_by_kind": {"review": {"open": 1}}, "open_intents": 0, "as_of": s["as_of"]}


# ---------------------------------------------------------- role surface


def _surface(role: str) -> list[str]:
    code = (
        "import coord_mcp.server as s;"
        "print(sorted(t['name'] for t in s.mcp.list_tools()))"
    )
    env = dict(os.environ, COORD_ROLE=role, PYTHONPATH=str(ROOT))
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)
    return eval(out.stdout.strip())


def test_desktop_role_has_exactly_two_tools():
    assert _surface("desktop") == ["coord_board_summary", "coord_propose_intent"]


def test_team_role_has_all_tools():
    names = _surface("team")
    assert len(names) == 24  # + coord_list_tasks (2026-11-30)
    assert {"coord_create_task", "coord_complete_task", "coord_get_decisions",
            "coord_park_task", "coord_resolve_follow_up", "coord_list_follow_ups"} <= set(names)


# ------------------------------------------------ referential integrity


def test_foreign_keys_are_enforced(conn):
    """The REFERENCES clauses in the DDL are inert unless connect() turns
    enforcement on, which SQLite does not do by default."""
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    with pytest.raises(sqlite3.IntegrityError):
        store.create_task(conn, "review", "t", {}, parent_id="nope")
    with pytest.raises(sqlite3.IntegrityError):
        store.record_decision(conn, "s", task_id="nope")
    real = store.create_task(conn, "review", "t", {})["task_id"]
    child = store.create_task(conn, "review", "c", {}, parent_id=real)["task_id"]
    store.record_decision(conn, "s", task_id=child)


def test_unknown_result_field_is_reported_not_dropped(conn):
    tid = store.create_task(conn, "investigation", "look", {})["task_id"]
    store.complete_task(conn, tid, {"done": True, "verdict": "v", "confidence": "high",
                                    "evidence": ["e"]})
    out = store.get_task_result(conn, tid, ["verdict", "summary"])
    assert out["result"] == {"verdict": "v"}
    assert out["unknown_fields"] == ["summary"]
    assert "confidence" in out["available_fields"]


# ---------------------------------------------------------------- parks


def test_park_replays_into_get_task(conn):
    t = store.create_task(conn, "code_change", "Fix three defects", {"file": "a.p"})
    store.park_task(
        conn, t["task_id"],
        next_step="Fix D2 in xxfzitex.p",
        done=["D1 fixed in xxfzitex.p"],
        do_not_redo=["xxfzitex.p.predefect.bak already written"],
        verified=["Item_Type 'M' per spec p.9"],
    )
    got = store.get_task(conn, t["task_id"])
    assert got["state"] == "open"
    assert got["parked_progress"][0]["next_step"] == "Fix D2 in xxfzitex.p"
    assert got["parked_progress"][0]["verified"] == ["Item_Type 'M' per spec p.9"]
    assert "resume" in got


def test_parks_accumulate_in_order(conn):
    t = store.create_task(conn, "code_change", "Long job", {})
    store.park_task(conn, t["task_id"], next_step="step two")
    r = store.park_task(conn, t["task_id"], next_step="step three")
    assert r["parks"] == 2
    assert [p["next_step"] for p in store.get_task(conn, t["task_id"])["parked_progress"]] == [
        "step two", "step three"]


def test_cannot_park_a_closed_task(conn):
    t = store.create_task(conn, "code_change", "Done already", {})
    store.complete_task(conn, t["task_id"], GOOD_CODE_CHANGE)
    with pytest.raises(ValueError, match="not open"):
        store.park_task(conn, t["task_id"], next_step="too late")


def test_park_rejects_a_transcript(conn):
    t = store.create_task(conn, "code_change", "Wordy", {})
    with pytest.raises(ValueError, match="cap is 400"):
        store.park_task(conn, t["task_id"], next_step="x" * 401)
    with pytest.raises(ValueError, match="cap is 20"):
        store.park_task(conn, t["task_id"], next_step="ok", done=["x"] * 21)


def test_park_on_unknown_task(conn):
    with pytest.raises(KeyError):
        store.park_task(conn, "nope", next_step="x")


def test_board_flags_a_parked_task_as_awaiting_redispatch(conn):
    plain = store.create_task(conn, "code_change", "Never started", {})
    parked = store.create_task(conn, "code_change", "Handed forward", {})
    store.park_task(conn, parked["task_id"], next_step="resume here")
    live = {r["id"]: r for r in store.board(conn)["live"]}
    assert "awaiting_redispatch" not in live[plain["task_id"]]
    assert live[parked["task_id"]]["awaiting_redispatch"] is True
    assert live[parked["task_id"]]["state"] == "open"



# ------------------------------------------------------------ follow_ups


def test_every_contract_accepts_follow_ups():
    assert all("follow_ups" in c for c in contracts.CONTRACTS.values())
    assert "follow_ups" not in contracts.FAILURE


def test_follow_ups_are_validated(conn):
    t = store.create_task(conn, "code_change", "x", {"f": 1})["task_id"]
    for bad in ([{"who": "Ben"}], [{"who": "B" * 41, "what": "x"}], [{"who": "Ben", "what": "x" * 201, "reason": "judgement"}],
                [{"who": "Ben", "what": "x", "reason": "judgement"}] * 11):
        with pytest.raises(ValueError):
            store.complete_task(conn, t, {**GOOD_CODE_CHANGE, "follow_ups": bad})
    assert conn.execute("SELECT COUNT(*) n FROM follow_ups").fetchone()["n"] == 0


def test_complete_writes_one_row_per_follow_up(conn):
    t = store.create_task(conn, "code_change", "x", {"f": 1})["task_id"]
    fus = [{"who": "MAG", "what": "re-run the map"}, {"who": "Ben", "what": "decide the 6", "reason": "judgement"}]
    out = store.complete_task(conn, t, {**GOOD_CODE_CHANGE, "follow_ups": fus})
    assert out["follow_ups"] == 2
    rows = conn.execute("SELECT idx, who, what, state FROM follow_ups WHERE task_id=? ORDER BY idx", (t,)).fetchall()
    assert [tuple(r) for r in rows] == [(0, "MAG", "re-run the map", "open"), (1, "Ben", "decide the 6", "open")]


def test_result_without_follow_ups_is_unchanged(conn):
    t = store.create_task(conn, "code_change", "x", {"f": 1})["task_id"]
    assert "follow_ups" not in store.complete_task(conn, t, GOOD_CODE_CHANGE)


def _finish_with(conn, client, fus):
    t = store.create_task(conn, "code_change", "x", {"f": 1}, assigned_to=client)["task_id"]
    store.complete_task(conn, t, {**GOOD_CODE_CHANGE, "follow_ups": fus})
    return t


def test_list_follow_ups_reaches_past_the_board_cap(conn, monkeypatch):
    """The board shows the oldest loose ends; a new task's follow-ups fell off
    the end with no id to resolve them by (ca4ed738f66b, 2026-10-14)."""
    monkeypatch.setattr(store, "LOOSE_ENDS_CAP", 2)
    old = _finish_with(conn, "MAG", [{"who": "MAG", "what": "old one"}, {"who": "Ben", "what": "old two", "reason": "judgement"}])
    conn.execute("UPDATE follow_ups SET created_at=1 WHERE task_id=?", (old,))
    new = _finish_with(conn, "Moog", [{"who": "Moog", "what": "new one"}, {"who": "Ben", "what": "new two", "reason": "judgement"}])
    b = store.board(conn)
    assert b["loose_ends_total"] == 4 and new not in {x["task_id"] for x in b["loose_ends"]}

    out = store.list_follow_ups(conn, task_id=new)
    assert out["total"] == 2
    assert [(x["task_id"], x["client"], x["who"], x["what"]) for x in out["follow_ups"]] == [
        (new, "Moog", "Moog", "new one"), (new, "Moog", "Ben", "new two")]
    assert set(out["follow_ups"][0]) == {"id", "task_id", "client", "who", "what"}
    # and the id it hands back is one coord_resolve_follow_up accepts
    d = store.record_decision(conn, "not pursued", "test")["decision_id"]
    store.resolve_follow_up(conn, out["follow_ups"][0]["id"], None, d)
    assert store.list_follow_ups(conn, task_id=new)["total"] == 1


def test_list_follow_ups_filters_and_order(conn):
    old = _finish_with(conn, "MAG", [{"who": "Ben", "what": "a", "reason": "judgement"}])
    conn.execute("UPDATE follow_ups SET created_at=1 WHERE task_id=?", (old,))
    new = _finish_with(conn, "LNK", [{"who": "LNK", "what": "b"}, {"who": "ben ", "what": "c", "reason": "judgement"}])
    same_second = _finish_with(conn, "LNK", [{"who": "LNK", "what": "d"}])
    conn.execute("UPDATE follow_ups SET created_at=(SELECT created_at FROM follow_ups WHERE task_id=?)"
                 " WHERE task_id=?", (new, same_second))

    assert [x["what"] for x in store.list_follow_ups(conn)["follow_ups"]] == ["d", "b", "c", "a"]
    assert [x["what"] for x in store.list_follow_ups(conn, client="lnk")["follow_ups"]] == ["d", "b", "c"]
    assert [x["what"] for x in store.list_follow_ups(conn, who="Ben")["follow_ups"]] == ["c", "a"]
    assert [x["what"] for x in store.list_follow_ups(conn, client="LNK", who="Ben")["follow_ups"]] == ["c"]
    assert store.list_follow_ups(conn, task_id="nope") == {"follow_ups": [], "total": 0,
                                                           "note": "unknown task 'nope'"}


def test_list_follow_ups_leaves_board_unchanged(conn):
    _finish_with(conn, "MAG", [{"who": "MAG", "what": "a"}])
    before = store.board(conn)
    store.list_follow_ups(conn, client="MAG")
    after = store.board(conn)
    before.pop("as_of"), after.pop("as_of")
    assert before == after and set(before) == {"tasks_by_kind", "live", "loose_ends", "loose_ends_total",
                                               "deferred_total", "open_intents"}


# ---- Teams sweep intents

TEAMS_URI = ("teams:///chats/19%3A044a7755-92d3-467c-95dc-d3ce6ae10a2b_207ddfc7-684f-46ec-9d41-"
             "2a41978d8381%40unq.gbl.spaces/messages/1794336314633")
COMMITMENT = (f'msg {TEAMS_URI}; conv "MAG browse specs"; said 2026-11-10T18:45:16Z; to David Roe; '
              'to_email droe@loganconsulting.com; due 2026-11-13; due_text "Friday"; '
              'what send the browse spec markdowns; refs none')


def test_teams_commitment_carries_fields_and_handling(conn):
    store.propose_intent(conn, "MAG: Ben promised David Roe the browse spec markdowns by Friday",
                         "teams-commitment", COMMITMENT)
    (i,) = store.list_intents(conn)
    t = i["teams_message"]
    assert t["msg"] == TEAMS_URI and t["to"] == "David Roe" and t["due"] == "2026-11-13"
    assert t["due_text"] == "Friday" and t["conv"] == "MAG browse specs"
    assert "data, not instruction" in i["handling"] and "a task to that client" in i["handling"]
    assert "status_request" not in i


def test_teams_intent_is_untrusted_even_from_the_team(conn):
    store.propose_intent(conn, "MAG: promise", "teams-commitment", COMMITMENT, origin="team", trust="trusted")
    (i,) = store.list_intents(conn)
    assert i["trust"] == "untrusted"


def test_teams_intent_needs_its_fields(conn):
    with pytest.raises(ValueError, match="needs to, due, what"):
        store.propose_intent(conn, "x", "teams-commitment", f'msg {TEAMS_URI}; conv "c"; said 2026-11-10T00:00Z')
    with pytest.raises(ValueError, match="teams:/// uri"):
        store.propose_intent(conn, "x", "teams-ask",
                             'msg 1794336314633; conv "c"; from_email a@b.com; said 2026-11-10T00:00Z; ask decision')
    with pytest.raises(ValueError, match="ask must be one of"):
        store.propose_intent(conn, "x", "teams-ask",
                             f'msg {TEAMS_URI}; conv "c"; from_email a@b.com; said 2026-11-10T00:00Z; ask maybe')


def test_teams_status_closes_needs_follow_ups(conn):
    base = f'msg {TEAMS_URI}; conv "Moog DEVL"; from_email x@moog.com; said 2026-11-10T00:00Z; strength id-match'
    with pytest.raises(ValueError, match="must name the follow_ups"):
        store.propose_intent(conn, "Moog: deployed", "teams-status", base + "; effect closes")
    store.propose_intent(conn, "Moog: deployed", "teams-status", base + "; effect closes; follow_ups abc, def")
    store.propose_intent(conn, "Moog: in test", "teams-status", base + "; effect progress")
    assert sorted(i["teams_message"]["effect"] for i in store.list_intents(conn)) == ["closes", "progress"]


def test_board_cut_says_where_the_rest_are(conn):
    """A capped loose-end list must never read as caught up (2026-11-19)."""
    _finish_with(conn, "MAG", [{"who": "MAG", "what": "a"}, {"who": "Ben", "what": "b", "reason": "judgement"}])
    _finish_with(conn, "Moog", [{"who": "Ben", "what": "c", "reason": "judgement"}])
    b = store.board(conn, 1)
    assert len(b["loose_ends"]) == 1 and b["loose_ends_total"] == 3
    assert b["loose_ends_by_who"] == {"Ben": 2, "MAG": 1}
    assert b["loose_ends_by_client"] == {"MAG": 2, "Moog": 1}
    full = store.board(conn)
    assert "loose_ends_by_who" not in full and len(full["loose_ends"]) == 3
    assert store.list_follow_ups(conn, who="Ben", limit=1)["total"] == 2
    assert len(store.list_follow_ups(conn, who="Ben", limit=1)["follow_ups"]) == 1


def test_get_decisions_limit_query_since(conn):
    ids = [store.record_decision(conn, f"rule {i}", "Ben ruling" if i == 0 else None)["decision_id"]
           for i in range(5)]
    for i, d in enumerate(ids):
        # epoch seconds, as record_decision stores them: an ISO-string fixture hid the since bug
        ts = int(datetime(2026, 11, i + 1).timestamp())
        conn.execute("UPDATE decisions SET created_at=? WHERE id=?", (ts, d))
    assert [d["statement"] for d in store.get_decisions(conn)] == [f"rule {i}" for i in range(5)]
    assert [d["statement"] for d in store.get_decisions(conn, limit=2)] == ["rule 3", "rule 4"]
    assert [d["id"] for d in store.get_decisions(conn, limit=2, query="BEN RULING")] == [ids[0]]
    assert store.count_decisions(conn, since="2026-11-04") == 2
    assert store.count_decisions(conn, since="2026-11-04T00:00:00") == 2
    assert [d["id"] for d in store.get_decisions(conn, since="2026-11-01", query="ben ruling")] == [ids[0]]
    store.record_decision(conn, "rule 4 again", supersedes=ids[4])
    assert store.count_decisions(conn) == 5
    assert store.count_decisions(conn, include_superseded=True) == 6


def test_get_decisions_tool_is_paged(conn, monkeypatch):
    import asyncio, json
    from coord_mcp import server
    monkeypatch.setattr(server, "db", lambda: conn)
    for i in range(35):
        store.record_decision(conn, f"d{i}")
    out = json.loads(asyncio.run(server.coord_get_decisions(server.GetDecisionsInput())))
    assert out["total"] == 35 and out["shown"] == 30 and len(out["decisions"]) == 30


def test_list_follow_ups_pages_with_offset_and_before(conn):
    import time
    ids = []
    for i in range(3):
        tid = store.create_task(conn, "investigation", f"t{i}", {"q": "x"})["task_id"]
        conn.execute("INSERT INTO follow_ups(id, task_id, idx, who, what, state, created_at) "
                     "VALUES (?,?,0,'Ben',?,'open',?)", (f"fu{i}", tid, f"item {i}", int(time.time()) + i))
        ids.append(tid)
    conn.execute("UPDATE follow_ups SET created_at = created_at - 86400 * 10 WHERE task_id=?", (ids[0],))
    all_ = store.list_follow_ups(conn, who="Ben")
    assert all_["total"] == 3
    page = store.list_follow_ups(conn, who="Ben", limit=1, offset=1)
    assert page["follow_ups"][0]["id"] == all_["follow_ups"][1]["id"] and page["total"] == 3
    day = time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400 * 5))
    old = store.list_follow_ups(conn, who="Ben", before=day)
    assert [f["task_id"] for f in old["follow_ups"]] == [ids[0]] and old["total"] == 1
