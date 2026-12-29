"""Master - Outlook (store_prompts OUTLOOK): it takes every Outlook draft while
it is open, the board feeds it owed drafts one at a time, and the worker takes
them back when it is closed."""

from __future__ import annotations

import pytest

from coord_mcp import config, queue, store
from coord_mcp.db import connect, now


@pytest.fixture()
def conn(tmp_path):
    c = connect(tmp_path / "t.db")
    config.FIXED["require_pipeline"] = False
    queue.set_switch(c, "auto_draft", True)  # today's behaviour; the off tests turn it off
    yield c
    c.close()


def _draft(conn, tmp_path, name="body.md"):
    f = tmp_path / name
    f.write_text("Hi,\n\nDone.\n\nThanks!\n", encoding="utf-8")
    tid = store.create_task(conn, "draft_reply", "t", {"q": "x"}, assigned_to="Moog")["task_id"]
    store.get_task(conn, tid, reader="Moog")
    store.complete_task(conn, tid, {"done": True, "to": ["a@moog.com"], "subject": "RE: x",
                                    "body_path": str(f), "summary": "s"})
    conn.execute("UPDATE tasks SET completed_at = completed_at - 3600 WHERE id=?", (tid,))
    return tid


def test_outlook_takes_drafts_and_the_worker_takes_them_back_when_it_closes(conn, tmp_path):
    tid = _draft(conn, tmp_path)
    store.queue_operator_prompt(conn, "draft", tid)
    store.queue_operator_prompt(conn, "board")
    store.mark_seen(conn, store.OUTLOOK)  # Master - Outlook is open
    assert store.queued_operator_prompts(conn, "master") == 1
    assert store.take_operator_prompt(conn, "master")["action"] == "board"
    assert store.take_operator_prompt(conn, "master") is None  # the draft is Outlook's
    got = store.take_operator_prompt(conn, store.OUTLOOK)
    assert got["action"] == "draft" and got["task_id"] == tid
    assert conn.execute("SELECT taker FROM operator_prompts WHERE id=?", (got["id"],)).fetchone()[0] == "outlook"
    # closed: no poll for OUTLOOK_STALE, so the worker takes drafts again
    store.queue_operator_prompt(conn, "draft", tid, comment="again")
    conn.execute("UPDATE meta SET value=? WHERE key='outlook_seen'", (str(now() - store.OUTLOOK_STALE - 1),))
    assert store.take_operator_prompt(conn, "master")["action"] == "draft"


def test_outlook_never_takes_other_prompts(conn):
    store.queue_operator_prompt(conn, "board")
    assert store.take_operator_prompt(conn, store.OUTLOOK) is None


def test_feed_queues_one_draft_at_a_time_and_the_minder_leaves_them_out(conn, tmp_path):
    a, b = _draft(conn, tmp_path, "a.md"), _draft(conn, tmp_path, "b.md")
    assert set(queue.undrafted(conn, now())) == {a, b}
    assert store.feed_outlook(conn) is None  # Outlook not open: the worker's, via the minder
    assert set(store.minder_owed(conn, now())["undrafted"]) == {a, b}
    store.mark_seen(conn, store.OUTLOOK)
    assert store.minder_owed(conn, now())["undrafted"] == []
    first = store.feed_outlook(conn)["task_id"]
    assert store.feed_outlook(conn) is None  # one untaken at a time
    assert store.take_operator_prompt(conn, store.OUTLOOK)["task_id"] == first
    second = store.feed_outlook(conn)["task_id"]  # the first is in progress, not owed again
    assert {first, second} == {a, b}
    store.take_operator_prompt(conn, store.OUTLOOK)
    assert store.feed_outlook(conn) is None
    store.record_decision(conn, f"{first} drafted to Outlook Drafts", "x", first)
    assert first not in queue.undrafted(conn, now())


def test_a_taken_draft_is_not_fed_again_after_prompt_ttl(conn, tmp_path):
    from coord_mcp import store_prompts
    tid = _draft(conn, tmp_path)
    store.mark_seen(conn, store.OUTLOOK)
    assert store.feed_outlook(conn)["task_id"] == tid
    store.take_operator_prompt(conn, store.OUTLOOK)
    # 45 min on, still not drafted: a backlog in the session, not a lost prompt
    conn.execute("UPDATE operator_prompts SET created_at = created_at - 2700, taken_at = taken_at - 2700")
    assert store.feed_outlook(conn) is None
    # past OUTLOOK_HOLD it is fed again
    conn.execute("UPDATE operator_prompts SET created_at = created_at - ?, taken_at = taken_at - ?",
                 (store_prompts.OUTLOOK_HOLD,) * 2)
    assert store.feed_outlook(conn)["task_id"] == tid


def test_minder_is_not_held_by_a_queued_outlook_draft(conn, tmp_path):
    _draft(conn, tmp_path)
    store.mark_seen(conn, store.OUTLOOK)
    assert store.feed_outlook(conn)
    assert store.queued_operator_prompts(conn) == 1 and store.queued_operator_prompts(conn, "master") == 0


def test_auto_draft_is_off_by_default():
    assert config.TOGGLES["auto_draft"] is False


def test_auto_draft_off_feeds_nothing_and_owes_nothing(conn, tmp_path):
    """Paused (Ben, 2026-12-29): no draft prompt reaches Master - Outlook or
    the worker unasked, and the minder lists no drafts as owed."""
    queue.set_switch(conn, "auto_draft", False)
    tid = _draft(conn, tmp_path)
    assert queue.undrafted(conn, now()) == []
    assert store.minder_owed(conn, now())["undrafted"] == []  # Outlook closed: not the worker's either
    store.mark_seen(conn, store.OUTLOOK)
    assert store.feed_outlook(conn) is None
    store.minder_check(conn, now())
    assert conn.execute("SELECT COUNT(*) FROM operator_prompts WHERE action='draft'").fetchone()[0] == 0
    # the draft itself is untouched: /drafts still shows it, waiting
    assert next(d for d in store.draft_replies(conn)["drafts"] if d["task_id"] == tid)["state"] == "waiting"


def test_auto_draft_off_keeps_bens_draft_in_outlook_button(conn, tmp_path):
    queue.set_switch(conn, "auto_draft", False)
    tid = _draft(conn, tmp_path)
    store.queue_operator_prompt(conn, "draft", tid)  # the /drafts button
    store.mark_seen(conn, store.OUTLOOK)
    got = store.take_operator_prompt(conn, store.OUTLOOK)
    assert got["action"] == "draft" and got["task_id"] == tid
