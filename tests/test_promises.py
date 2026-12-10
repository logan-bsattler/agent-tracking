"""Hold or date (Ben, 2026-12-10): promise_date, the commitment on a dated
reply in Drafts, high priority under a commitment, the re-date note and the
held reply owed at end of business day (promises.py)."""

from __future__ import annotations

import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from coord_mcp import commitments as cm
from coord_mcp import owed, priority, promises, store
from coord_mcp.db import connect

TZ = "America/Detroit"


def _ts(s: str) -> int:
    return int(datetime.fromisoformat(s).replace(tzinfo=ZoneInfo(TZ)).timestamp())


@pytest.fixture()
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("COORD_TZ", TZ)
    monkeypatch.setenv("COORD_HOLIDAYS", "2026-12-25")
    c = connect(tmp_path / "t.db")
    yield c
    c.close()


def _task(conn, client="MAG", kind="investigation", spec=None, parent=None, title="t"):
    return store.create_task(conn, kind, title, spec or {"q": "x"}, assigned_to=client,
                             parent_id=parent)["task_id"]


def _finish_draft(conn, tid, tmp_path, subject="RE: Labels"):
    body = tmp_path / f"{tid}.md"
    body.write_text("Hi,\n\nWe will have it by Monday.\n\nThanks!\n", encoding="utf-8")
    conn.execute("UPDATE tasks SET state='done', completed_at=?, result=? WHERE id=?",
                 (store.now(), json.dumps({"done": True, "to": ["dave@client.com"], "subject": subject,
                                           "body_path": str(body), "reply_from": "Dave Roe <dave@client.com>",
                                           "reply_date": "2026-12-10T09:00:00-05:00", "summary": "dated"}), tid))


# ------------------------------------------------------------ 1. the date


def test_suggest_defaults_and_vpn(conn):
    thu = _ts("2026-12-10T10:00")
    assert promises.suggest(conn, "MAG", "investigation", thu)["date"] == "2026-12-14"  # Thu + 2 wd = Mon
    assert promises.suggest(conn, "MAG", "estimate", thu)["date"] == "2026-12-15"
    s = promises.suggest(conn, "Moog", "investigation", thu)
    assert s["vpn_days"] == 1 and s["date"] == "2026-12-15"
    with pytest.raises(ValueError):
        promises.suggest(conn, "MAG", "guess", thu)


def test_suggest_adds_a_day_per_queue_block_and_skips_holidays(conn):
    for _ in range(promises.QUEUE_PER_DAY):
        _task(conn, "MAG")
    _task(conn, "MAG", spec={"q": "x", "priority": "low"})  # low work does not count
    s = promises.suggest(conn, "MAG", "investigation", _ts("2026-12-22T10:00"))
    assert s["queue"] == promises.QUEUE_PER_DAY and s["queue_days"] == 1 and s["days"] == 3
    assert s["date"] == "2026-12-28"  # Tue + 3 working days, skipping the 25th and the weekend


def test_cli_prints_the_date(conn, capsys, monkeypatch, tmp_path):
    from coord_mcp import db
    monkeypatch.setattr(db, "connect", lambda *a, **k: connect(tmp_path / "t.db"))
    assert promises.main(["Royal", "estimate", "--from", "2026-12-10T10:00"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("2026-12-16 (Wednesday): 4 working days = 3 for an estimate + 1 for VPN")
    assert '"promise_date": "2026-12-16"' in out


# ------------------------------------------------------------ 2. the commitment, 3. priority


def test_dated_reply_in_drafts_records_a_commitment_once(conn, tmp_path):
    work = _task(conn, "MAG", title="Find why labels misprint")
    reply = _task(conn, "MAG", "draft_reply", {"q": "x", "promise_date": "2026-12-14",
                                               "reply_from": "Dave Roe <dave@client.com>"}, parent=work)
    _finish_draft(conn, reply, tmp_path)
    assert promises.record_drafted(conn) == []  # not in Outlook yet
    assert priority.of(conn, work) == "normal"
    store.record_decision(conn, f"{reply} drafted to Outlook Drafts", "minder", task_id=reply)
    ids = promises.record_drafted(conn)
    assert len(ids) == 1
    c = cm.get(conn, ids[0])
    assert c["task_id"] == work and c["to_who"] == "Dave Roe" and c["to_email"] == "dave@client.com"
    assert c["source"] == "email" and c["source_ref"] == f"promise:{reply}"
    assert datetime.fromtimestamp(c["due_at"], ZoneInfo(TZ)).date().isoformat() == "2026-12-14"
    assert promises.record_drafted(conn) == []  # once only
    # 3. the work and anything under it now dispatch high
    child = _task(conn, "MAG", parent=work)
    assert priority.of(conn, work) == "high" and priority.of(conn, child) == "high"
    assert priority.ranks(conn, [work])[work] == priority.RANK["high"]


def test_promise_task_overrides_the_parent(conn, tmp_path):
    work = _task(conn, "MAG")
    reply = _task(conn, "MAG", "draft_reply", {"q": "x", "promise_date": "2026-12-14", "promise_task": work})
    _finish_draft(conn, reply, tmp_path)
    store.record_decision(conn, f"{reply} drafted to Outlook Drafts", "minder", task_id=reply)
    cm.sweep(conn, _ts("2026-12-10T12:00"))  # the minder's sweep does it too
    assert cm.list_commitments(conn, "MAG")[0]["task_id"] == work


# ------------------------------------------------------------ 4. the re-date note


def _promise(conn, tmp_path, due="2026-12-14"):
    work = _task(conn, "MAG")
    reply = _task(conn, "MAG", "draft_reply", {"q": "x", "promise_date": due}, parent=work)
    _finish_draft(conn, reply, tmp_path)
    store.record_decision(conn, f"{reply} drafted to Outlook Drafts", "minder", task_id=reply)
    cid = promises.record_drafted(conn)[0]
    return work, reply, cid


def _redates(conn):
    return conn.execute("SELECT * FROM follow_ups WHERE ref LIKE 'redate:%'").fetchall()


def test_redate_note_a_working_day_out_while_work_is_open(conn, tmp_path):
    work, reply, cid = _promise(conn, tmp_path)  # due Mon 2026-12-14 17:00
    assert promises.open_redates(conn, _ts("2026-12-10T12:00")) == []  # Thursday: too early
    got = promises.open_redates(conn, _ts("2026-12-11T18:00"))  # Friday evening: a working day out
    assert len(got) == 1
    f = _redates(conn)[0]
    assert f["who"] == "MAG" and f["task_id"] == reply and cid in f["what"] and "draft_reply" in f["what"]
    assert promises.open_redates(conn, _ts("2026-12-11T19:00")) == []  # once per date
    # the loose end is a client loose end, so master (or autotask) tasks it
    assert f["who"].casefold() in store.client_keys(conn)


def test_redate_note_closes_when_work_lands_and_none_when_done(conn, tmp_path):
    work, reply, cid = _promise(conn, tmp_path)
    assert promises.open_redates(conn, _ts("2026-12-11T18:00"))
    conn.execute("UPDATE tasks SET state='done', completed_at=? WHERE id=?", (store.now(), work))
    promises.open_redates(conn, _ts("2026-12-11T19:00"))
    assert _redates(conn)[0]["state"] != "open"
    work2, _, _ = _promise(conn, tmp_path, "2026-12-15")
    conn.execute("UPDATE tasks SET state='done', completed_at=? WHERE id=?", (store.now(), work2))
    assert promises.open_redates(conn, _ts("2026-12-14T18:00")) == []


def test_a_new_date_gets_a_new_note(conn, tmp_path):
    work, reply, cid = _promise(conn, tmp_path)
    promises.open_redates(conn, _ts("2026-12-11T18:00"))
    d = store.record_decision(conn, f"Commitment {cid} re-dated", "client told", task_id=work)
    cm.set_(conn, cid, due="2026-12-18", decision_id=d["decision_id"], now_ts=_ts("2026-12-11T18:30"))
    assert promises.open_redates(conn, _ts("2026-12-17T18:00"))
    assert len(_redates(conn)) == 2


# ------------------------------------------------------------ 5. held, not drafted


def test_eob_after():
    import os
    os.environ.setdefault("COORD_TZ", TZ)
    assert promises.eob_after(_ts("2026-12-10T09:00")) == _ts("2026-12-10T17:00")
    assert promises.eob_after(_ts("2026-12-11T18:00")) == _ts("2026-12-14T17:00")  # Fri evening -> Mon
    assert promises.eob_after(_ts("2026-12-12T10:00")) == _ts("2026-12-14T17:00")  # Saturday -> Mon


def test_held_reply_owed_after_eob_until_a_dated_reply_exists(conn):
    work = _task(conn, "MAG")
    held = _task(conn, "MAG", "draft_reply", {"q": "x", "hold": True, "reply_from": "dave@client.com",
                                              "reply_date": "2026-12-10T09:00:00-05:00"}, parent=work)
    _task(conn, "MAG", "draft_reply", {"q": "x", "reply_date": "2026-12-10T09:00:00-05:00"})  # not held
    assert promises.held_unsent(conn, _ts("2026-12-10T16:00")) == []
    assert promises.held_unsent(conn, _ts("2026-12-10T17:30")) == [held]
    found = [i for i in owed.owed(conn, _ts("2026-12-10T17:30")) if i["kind"] == "held_reply"]
    assert [i["id"] for i in found] == [held] and "dated reply" in found[0]["next_step"]
    _task(conn, "MAG", "draft_reply", {"q": "x", "promise_date": "2026-12-14"}, parent=work)
    assert promises.held_unsent(conn, _ts("2026-12-10T17:30")) == []


def test_waiting_on_open_work_counts_as_held(conn):
    from coord_mcp.db import ensure_deps
    ensure_deps(conn)
    work = _task(conn, "MAG")
    reply = _task(conn, "MAG", "draft_reply", {"q": "x", "reply_date": "2026-12-10T09:00:00-05:00"})
    conn.execute("INSERT INTO task_deps(task_id, blocked_by, created_at) VALUES (?,?,?)", (reply, work, store.now()))
    assert promises.held_unsent(conn, _ts("2026-12-11T09:00")) == [reply]
    conn.execute("UPDATE tasks SET state='done' WHERE id=?", (work,))
    assert promises.held_unsent(conn, _ts("2026-12-11T09:00")) == []
