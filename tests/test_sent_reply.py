"""RAID 685 fix: Ben's own sent reply on a thread closes the drafts on it."""

from __future__ import annotations

import pytest

from coord_mcp import store, triage
from coord_mcp.db import connect


@pytest.fixture()
def conn(tmp_path):
    c = connect(tmp_path / "t.db")
    yield c
    c.close()


def _draft(conn, tmp_path, subject="Re: RAID 685: Link in Chat Feature Screens",
           reply_date="2026-12-03T13:34:28Z", parent=None, name="d"):
    f = tmp_path / f"{name}.txt"
    f.write_text("Hi John,\n\nThe five screens.\n\nThanks!\n", encoding="utf-8")
    tid = store.create_task(conn, "draft_reply", f"LNK RAID 685 reply {name}", {"reply_date": reply_date},
                            assigned_to="LNK", parent_id=parent)["task_id"]
    store.get_task(conn, tid, reader="LNK")
    store.complete_task(conn, tid, {
        "done": True, "to": ["jpolich@loganconsulting.com"], "cc": ["rpatel@loganconsulting.com"],
        "subject": subject, "body_path": str(f), "reply_from": "jpolich@loganconsulting.com",
        "reply_date": reply_date, "summary": "Screen list for chat links.",
        "follow_ups": [{"who": "Ben", "what": "Review and send reply all to John Polich.", "reason": "send"},
                       {"who": "Ben", "what": "Rule the Production Orders view.", "reason": "judgement"}],
    })
    return tid


def _state(conn, tid):
    return next(d for d in store.draft_replies(conn)["drafts"] if d["task_id"] == tid)


def test_thread_subject_folds_prefixes():
    assert store.thread_subject("RE: Fw:  re: RAID 685:  Link") == store.thread_subject("raid 685: link")
    assert store.thread_subject("RAID 685: Link") != store.thread_subject("RAID 692: Link")


def test_set_aside_draft_is_sent_and_waits_clear(conn, tmp_path):
    tid = _draft(conn, tmp_path)
    store.record_decision(conn, f"Hold the Outlook draft of {tid}: Ben is writing his own", task_id=tid)
    assert _state(conn, tid)["state"] == store.SET_ASIDE
    fix = store.create_task(conn, "code_change", "LNK RAID 685 fix", {"q": "x"}, assigned_to="LNK")["task_id"]
    store.add_dep(conn, fix, tid, "after John has the list")
    assert fix in store.waiting_on(conn)

    hits = store.sent_matches(conn, "RE: RAID 685: Link in Chat Feature Screens", "2026-12-03T20:37:00Z",
                              ["John Polich <JPolich@loganconsulting.com>"])
    assert [h["task_id"] for h in hits] == [tid] and hits[0]["mark"] == store.SET_ASIDE
    res = store.mark_sent(conn, tid, "AAMkADBh-msg-id", "2026-12-03T20:37:00Z")
    assert res["cleared"] == 1 and len(res["resolved"]) == 1  # the send item; the judgement one stays

    d = _state(conn, tid)
    assert d["state"] == store.SENT and not d["late"] and d["sent"]
    assert fix not in store.waiting_on(conn)
    open_ben = [f["what"] for f in conn.execute("SELECT what FROM follow_ups WHERE task_id=? AND state='open'", (tid,))]
    assert open_ben == ["Rule the Production Orders view."]
    assert store.draft_replies(conn)["open"] == 0
    # Idempotent, and a later "set aside" or revision does not undo it.
    assert store.mark_sent(conn, tid, "AAMkADBh-msg-id", "2026-12-03T20:37:00Z")["already"]
    store.record_decision(conn, f"zzzzzzzzzzzz supersedes {tid}; hold the Outlook draft", task_id=tid)
    assert _state(conn, tid)["state"] == store.SENT
    assert store.sent_matches(conn, "RAID 685: Link in Chat Feature Screens", "2026-12-04T09:00:00Z") == []


def test_no_match_other_thread_earlier_send_or_other_people(conn, tmp_path):
    tid = _draft(conn, tmp_path)
    assert store.sent_matches(conn, "Re: RAID 692: Link", "2026-12-03T20:37:00Z") == []
    # Sent before the email the draft answers: not the answer to it.
    assert store.sent_matches(conn, "Re: RAID 685: Link in Chat Feature Screens", "2026-12-03T10:00:00Z") == []
    # Same subject, nobody on the draft's envelope.
    assert store.sent_matches(conn, "Re: RAID 685: Link in Chat Feature Screens", "2026-12-03T20:37:00Z",
                              ["someone@else.com"]) == []
    assert [h["task_id"] for h in store.sent_matches(
        conn, "Re: RAID 685: Link in Chat Feature Screens", "2026-12-03T20:37:00Z")] == [tid]


def test_revised_chain_all_marked(conn, tmp_path):
    first = _draft(conn, tmp_path, name="a")
    second = _draft(conn, tmp_path, parent=first, name="b")
    assert _state(conn, first)["state"] == store.SET_ASIDE  # revised by second
    hits = store.sent_matches(conn, "RE: RAID 685: Link in Chat Feature Screens", "2026-12-03T20:37:00Z")
    assert {h["task_id"] for h in hits} == {first, second}


def test_mark_sent_refuses_non_draft(conn):
    tid = store.create_task(conn, "investigation", "x", {"q": "x"}, assigned_to="LNK")["task_id"]
    with pytest.raises(ValueError):
        store.mark_sent(conn, tid, "m", "2026-12-03T20:37:00Z")


def test_cli_lists_then_applies(conn, tmp_path, monkeypatch, capsys):
    tid = _draft(conn, tmp_path)
    monkeypatch.setattr("coord_mcp.db.connect", lambda *a, **k: connect(tmp_path / "t.db"))
    args = ["sent-reply", "--subject", "RE: RAID 685: Link in Chat Feature Screens",
            "--sent", "2026-12-03T20:37:00Z", "--msg", "AAMk-1", "--to", "jpolich@loganconsulting.com"]
    assert triage._cli(args) == 0
    assert capsys.readouterr().out.strip() == f"sent {tid} LNK (was not_drafted)"
    assert _state(conn, tid)["state"] != store.SENT  # listing records nothing
    assert triage._cli(args + ["--apply"]) == 0
    assert "closed 1 Ben item(s)" in capsys.readouterr().out
    assert _state(conn, tid)["state"] == store.SENT
    assert triage._cli(args) == 0
    assert capsys.readouterr().out.strip() == "none"
