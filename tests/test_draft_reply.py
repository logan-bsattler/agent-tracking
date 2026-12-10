"""draft_reply: a reply an agent wrote, turned into an Outlook draft on Ben's go."""

from __future__ import annotations

import json

import pytest

from coord_mcp import contracts, outlook, report, store
from coord_mcp.db import connect


@pytest.fixture()
def conn(tmp_path):
    c = connect(tmp_path / "t.db")
    yield c
    c.close()


BODY = "# DRAFT — reply to Corwin (not sent)\n\nTo: Corwin · Cc: Kelly\n\n---\n\nHi Corwin,\n\nSame error as last fall.\n\nBen\n"


def _draft_task(conn, tmp_path, body=BODY, done=True):
    f = tmp_path / "DRAFT-reply-Corwin.md"
    f.write_text(body, encoding="utf-8")
    tid = store.create_task(conn, "draft_reply", "Reply to Corwin re QSM", {"q": "x"}, assigned_to="Moog")["task_id"]
    store.get_task(conn, tid, reader="Moog")
    if done:
        store.complete_task(conn, tid, {
            "done": True, "to": ["corwin@moog.com"], "cc": ["kelly@moog.com", "jade@moog.com"],
            "subject": "RE: QSM-1050438 SMTP failure", "body_path": str(f),
            "in_reply_to": "Corwin, 2026-10-21 09:12", "summary": "Point QAD at the email-definition fix.",
            "follow_ups": [{"who": "Ben", "what": "Review and draft to Corwin.", "reason": "judgement"}],
        })
    return tid, f


def test_contract_envelope_only():
    shape = contracts.expected_shape("draft_reply")
    assert shape["to"] and shape["subject"] and shape["body_path"] and "cc?" in shape
    with pytest.raises(contracts.ValidationError) as ei:
        contracts.validate("draft_reply", {"done": True, "to": "corwin@moog.com", "subject": "s", "summary": "x",
                                           "body_path": "p", "body": "the whole email"})
    errs = ei.value.errors
    assert any(e.startswith("to:") for e in errs)
    assert any("body" in e and not e.startswith("body_path") for e in errs)  # a body field is off-contract


def test_compose_url_carries_envelope_not_body():
    u = outlook.compose_url(["a@x.com", " b@x.com "], ["c@x.com"], "RE: hello & goodbye")
    assert u.startswith(outlook.COMPOSE + "?to=a%40x.com%3Bb%40x.com&cc=c%40x.com&subject=RE%3A%20hello%20%26%20goodbye")
    assert "body" not in u


def test_compose_url_strips_display_names():
    u = outlook.compose_url(["Shelton King <sking@x.com>"], ["Joanne Bolt <jbolt@y.com>"], "S")
    assert "?to=sking%40x.com&cc=jbolt%40y.com&subject=S" in u and "+" not in u


def test_body_drops_draft_header_only():
    assert outlook.body_text(BODY) == "Hi Corwin,\n\nSame error as last fall.\n\nBen\n"
    plain = "Hi,\n\nno header here\n"
    assert outlook.body_text(plain) == plain
    assert outlook.body_text("# Title\nno rule follows\n") == "# Title\nno rule follows\n"


def test_draft_from_task(conn, tmp_path):
    tid, f = _draft_task(conn, tmp_path)
    d = outlook.draft(conn, tid)
    assert d["to"] == ["corwin@moog.com"] and d["cc"] == ["kelly@moog.com", "jade@moog.com"]
    assert d["exists"] and d["body"].startswith("Hi Corwin,") and d["body_path"] == str(f)
    assert "subject=RE%3A%20QSM-1050438" in d["url"]


def test_draft_refuses_other_kinds_and_unfinished(conn, tmp_path):
    other = store.create_task(conn, "investigation", "t", {"q": "x"}, assigned_to="Moog")["task_id"]
    with pytest.raises(ValueError):
        outlook.draft(conn, other)
    tid, _ = _draft_task(conn, tmp_path, done=False)
    with pytest.raises(ValueError):
        outlook.draft(conn, tid)
    with pytest.raises(ValueError):
        store.queue_operator_prompt(conn, "draft", tid)


def test_button_queues_the_draft_prompt(conn, tmp_path):
    tid, _ = _draft_task(conn, tmp_path)
    assert store.queue_operator_prompt(conn, "draft", tid)["ok"]
    text = store.take_operator_prompt(conn)["text"]
    assert text.startswith(f"Draft in Outlook: task {tid} (Moog: RE: QSM-1050438")
    assert "never press Send" in text and f"coord_mcp.outlook {tid}" in text


def test_task_page_shows_draft_card(conn, tmp_path):
    tid, f = _draft_task(conn, tmp_path)
    page = report.task_page(store.task_detail(conn, tid), tid)
    assert "Draft reply" in page and 'value="draft"' in page and "Hi Corwin," in page
    assert "corwin@moog.com" in page and "Open compose in my browser" in page
    assert "# DRAFT" not in page.split('class="draft-body"')[1].split("</pre>")[0]
    assert "Master drafts it when idle" in report.task_page(store.task_detail(conn, tid), tid, queued=True)


def test_task_page_without_body_file_has_no_button(conn, tmp_path):
    tid, f = _draft_task(conn, tmp_path)
    f.unlink()
    page = report.task_page(store.task_detail(conn, tid), tid)
    assert "Draft reply" in page and 'value="draft"' not in page and "not on disk" in page


def test_cli_prints_url_then_body(conn, tmp_path, monkeypatch, capsys):
    tid, _ = _draft_task(conn, tmp_path)
    monkeypatch.setenv("COORD_DB", str(tmp_path / "t.db"))
    assert outlook.main([tid]) == 0
    out = capsys.readouterr().out
    assert out.startswith(outlook.COMPOSE) and "Subject: RE: QSM-1050438" in out and out.rstrip().endswith("Ben")
    assert outlook.main(["nope"]) == 1


# ---- reply all ---------------------------------------------------------------
#
# A result that names the message it answers is drafted as a Reply all on that
# message, so it threads, quotes, and takes its recipients from Outlook.


def _reply_task(conn, tmp_path):
    f = tmp_path / "DRAFT-reply-all.md"
    f.write_text("Hi all,\n\nFixed.\n\nThanks!\n", encoding="utf-8")
    tid = store.create_task(conn, "draft_reply", "Reply all re QSM", {"q": "x"}, assigned_to="Moog")["task_id"]
    store.get_task(conn, tid, reader="Moog")
    store.complete_task(conn, tid, {
        "done": True, "to": ["corwin@moog.com"], "cc": ["kelly@moog.com"],
        "subject": "RE: FW: QSM-1050438 SMTP failure", "body_path": str(f),
        "reply_from": "Corwin Hale <corwin@moog.com>", "reply_date": "2026-10-21 09:12",
        "summary": "Tell the thread it is fixed.",
    })
    return tid


def test_search_query_strips_reply_chain_and_display_name():
    assert (outlook.search_query("Corwin Hale <corwin@moog.com>", "RE: Fwd: re: Cutover \"plan\"")
            == 'from:corwin@moog.com subject:"Cutover plan"')
    assert outlook.search_query("corwin@moog.com", "RE:") == "from:corwin@moog.com"


def test_reply_from_makes_it_a_reply_all(conn, tmp_path):
    tid = _reply_task(conn, tmp_path)
    d = outlook.draft(conn, tid)
    assert d["reply_all"] and d["search"] == 'from:corwin@moog.com subject:"QSM-1050438 SMTP failure"'
    assert d["url"].startswith(outlook.COMPOSE)  # the fallback stays
    old, _ = _draft_task(conn, tmp_path)
    assert not outlook.draft(conn, old)["reply_all"]  # in_reply_to alone is a label, not a message


def test_reply_all_prompt_and_cli(conn, tmp_path, monkeypatch, capsys):
    tid = _reply_task(conn, tmp_path)
    store.queue_operator_prompt(conn, "draft", tid)
    text = store.take_operator_prompt(conn)["text"]
    assert "press Reply all" in text and "never press Send" in text and "compose URL" in text
    monkeypatch.setenv("COORD_DB", str(tmp_path / "t.db"))
    assert outlook.main([tid]) == 0
    out = capsys.readouterr().out
    assert out.startswith(outlook.MAIL + "\n") and 'from:corwin@moog.com subject:"QSM' in out
    assert "sent 2026-10-21 09:12" in out and "Compose URL: " + outlook.COMPOSE in out


def test_new_message_prompt_unchanged(conn, tmp_path):
    tid, _ = _draft_task(conn, tmp_path)
    store.queue_operator_prompt(conn, "draft", tid)
    text = store.take_operator_prompt(conn)["text"]
    assert "Reply all" not in text and "open the URL in the Claude browser" in text


def test_task_page_shows_reply_all(conn, tmp_path):
    tid = _reply_task(conn, tmp_path)
    page = report.task_page(store.task_detail(conn, tid), tid)
    assert "reply all to" in page and "corwin@moog.com" in page and "not in the thread" in page


# ---- the drafts walk -------------------------------------------------------
#
# Every finished draft on one page, in the order Ben works them, so he never
# has to open a task to find out whether a reply is waiting on him.


def _second_draft(conn, tmp_path, name="DRAFT-reply-Kelly.md", client="Royal"):
    f = tmp_path / name
    f.write_text("Hi Kelly,\n\nShipping Monday.\n\nBen\n", encoding="utf-8")
    tid = store.create_task(conn, "draft_reply", "Reply to Kelly re cutover", {"q": "x"},
                            assigned_to=client)["task_id"]
    store.get_task(conn, tid, reader=client)
    store.complete_task(conn, tid, {"done": True, "to": ["kelly@royal.com"], "subject": "RE: cutover",
                                    "body_path": str(f), "summary": "Confirm the Monday date."})
    return tid, f


def test_drafts_lists_only_finished_draft_replies(conn, tmp_path):
    tid, _ = _draft_task(conn, tmp_path)
    store.create_task(conn, "investigation", "not a draft", {"q": "x"}, assigned_to="Moog")
    unfinished, _ = _draft_task(conn, tmp_path, done=False)
    v = store.draft_replies(conn)
    assert [d["task_id"] for d in v["drafts"]] == [tid]
    assert v["drafts"][0]["state"] == "waiting" and v["open"] == 1
    assert v["drafts"][0]["body"].startswith("Hi Corwin,")  # the '# DRAFT' header is not the body
    assert v["drafts"][0]["ben"] == ["Review and draft to Corwin."]


def test_drafts_state_follows_the_queue_then_the_decision(conn, tmp_path):
    tid, _ = _draft_task(conn, tmp_path)
    store.queue_operator_prompt(conn, "draft", tid)
    assert store.draft_replies(conn)["drafts"][0]["state"] == "queued"
    store.take_operator_prompt(conn)
    store.record_decision(conn, f"{tid} drafted to Outlook Drafts", "Ben reviewed it", task_id=tid)
    d = store.draft_replies(conn)["drafts"][0]
    assert d["state"] == "drafted" and d["drafted"]["at"] and store.draft_replies(conn)["open"] == 0


def test_drafts_missing_body_is_its_own_state(conn, tmp_path):
    tid, f = _draft_task(conn, tmp_path)
    f.unlink()
    d = store.draft_replies(conn)["drafts"][0]
    assert d["state"] == "missing" and not d["exists"]
    page = report.drafts_page(store.draft_replies(conn))
    assert "body missing" in page and 'value="draft"' not in page  # nothing to type into Outlook


def test_drafts_page_walks_unworked_first_oldest_first(conn, tmp_path):
    first, _ = _draft_task(conn, tmp_path)
    second, _ = _second_draft(conn, tmp_path)
    store.record_decision(conn, f"{first} drafted to Outlook Drafts", "done", task_id=first)
    v = store.draft_replies(conn)
    assert [d["task_id"] for d in v["drafts"]] == [second, first]  # waiting leads, drafted trails
    page = report.drafts_page(v)
    assert f'id="d-{second}"' in page and "1 of 1" in page and "last one" in page
    assert "Hi Kelly," in page and "Hi Corwin," in page
    assert "in Drafts" in page and "Shipping Monday" in page


def test_drafts_walk_longest_waiting_client_first(conn, tmp_path):
    first, _ = _draft_task(conn, tmp_path)  # no reply_date: waits since its task began
    second, _ = _second_draft(conn, tmp_path)
    res = json.loads(conn.execute("SELECT result FROM tasks WHERE id=?", (second,)).fetchone()[0])
    res["reply_date"] = "2026-01-05T09:00Z"  # the client wrote long before either task existed
    conn.execute("UPDATE tasks SET result=? WHERE id=?", (json.dumps(res), second))
    v = store.draft_replies(conn, days=3650)
    assert [d["task_id"] for d in v["drafts"]] == [second, first]
    assert [d["client_since_from"] for d in v["drafts"]] == ["email", "task"]
    page = report.drafts_page(v)
    assert "client waiting" in page and ">open " in page


def test_client_since_falls_back_to_the_oldest_parent(conn):
    root = store.create_task(conn, "investigation", "look", {"q": "x"}, assigned_to="Moog")["task_id"]
    conn.execute("UPDATE tasks SET created_at = created_at - 86400 WHERE id=?", (root,))
    child = store.create_task(conn, "draft_reply", "reply", {"q": "x"}, assigned_to="Moog",
                              parent_id=root)["task_id"]
    born = conn.execute("SELECT created_at FROM tasks WHERE id=?", (root,)).fetchone()[0]
    assert store._client_since(conn, child, "not a date") == (born, "task")
    assert store._client_since(conn, child, "Fri, 23 Oct 2026 18:00:00 +0000")[1] == "email"


def test_drafts_page_chains_next_draft(conn, tmp_path):
    _draft_task(conn, tmp_path)
    second, _ = _second_draft(conn, tmp_path)
    page = report.drafts_page(store.draft_replies(conn))
    assert f'href="#d-{second}">Next draft' in page and "1 of 2" in page and "2 of 2" in page


def test_drafts_page_empty_and_all_done(conn, tmp_path):
    assert "No drafts in the last" in report.drafts_page(store.draft_replies(conn))
    tid, _ = _draft_task(conn, tmp_path)
    store.record_decision(conn, f"{tid} drafted to Outlook Drafts", "done", task_id=tid)
    assert "Every draft in range is in Outlook Drafts" in report.drafts_page(store.draft_replies(conn))


def test_drafts_is_its_own_nav_page(conn, tmp_path):
    _draft_task(conn, tmp_path)
    page = report.drafts_page(store.draft_replies(conn))
    assert 'href="/drafts" aria-current=page>Drafts</a>' in page and 'href="/deliverables"' in page
    assert "Open compose in my browser" in page and "Neither sends." in page


def test_drafted_card_offers_a_retype_never_as_the_primary(conn, tmp_path):
    tid, _ = _draft_task(conn, tmp_path)
    store.record_decision(conn, f"{tid} drafted to Outlook Drafts", "done", task_id=tid)
    page = report.drafts_page(store.draft_replies(conn))
    assert "Draft again" in page and "class=primary" not in page  # two presses, two drafts


def _attach_task(conn, tmp_path, attachments):
    f = tmp_path / "body.md"
    f.write_text("Hi,\n\nAttached.\n\nThanks!\n", encoding="utf-8")
    tid = store.create_task(conn, "draft_reply", "Send the plan", {"q": "x"}, assigned_to="Moog")["task_id"]
    store.get_task(conn, tid, reader="Moog")
    store.complete_task(conn, tid, {"done": True, "to": ["a@moog.com"], "subject": "Plan", "body_path": str(f),
                                    "attachments": attachments, "summary": "Sends the plan."})
    return tid


def test_attachments_optional_in_contract():
    assert "attachments?" in contracts.expected_shape("draft_reply")
    with pytest.raises(contracts.ValidationError):
        contracts.validate("draft_reply", {"done": True, "to": ["a@x.com"], "subject": "s", "summary": "x",
                                           "body_path": "p", "attachments": "one.pdf"})


def test_draft_lists_attachments_and_says_chrome(conn, tmp_path, capsys):
    pdf = tmp_path / "plan-v1.pdf"
    pdf.write_bytes(b"%PDF-1.4 x")
    tid = _attach_task(conn, tmp_path, [str(pdf)])
    assert outlook.draft(conn, tid)["attachments"] == [
        {"path": str(pdf), "exists": True, "size": 10, "too_big": False}]
    store.queue_operator_prompt(conn, "draft", task_id=tid)
    text = conn.execute("SELECT text FROM operator_prompts WHERE task_id=?", (tid,)).fetchone()["text"]
    assert "1 attachment(s): do it in Chrome" in text
    assert str(pdf) in [f["path"] for f in store.task_files(conn, tid)]  # the page can open it


def test_draft_without_attachments_has_none(conn, tmp_path):
    tid, _ = _draft_task(conn, tmp_path)
    assert outlook.draft(conn, tid)["attachments"] == []


def test_draft_refuses_missing_attachment(conn, tmp_path):
    tid = _attach_task(conn, tmp_path, [str(tmp_path / "gone.pdf")])
    with pytest.raises(ValueError, match="attachment not on disk"):
        outlook.draft(conn, tid)
    d = outlook.draft_from_result(tid, "Moog", "t", {"done": True, "to": ["a@x.com"], "subject": "s",
                                                     "body_path": str(tmp_path / "body.md"),
                                                     "attachments": [str(tmp_path / "gone.pdf")]})
    assert d["attachments"][0]["exists"] is False  # the page still shows it, marked


def test_big_attachment_flagged(conn, tmp_path, monkeypatch):
    big = tmp_path / "big.xlsx"
    big.write_bytes(b"x" * 20)
    monkeypatch.setattr(outlook, "UPLOAD_MAX", 10)
    tid = _attach_task(conn, tmp_path, [str(big)])
    assert outlook.draft(conn, tid)["attachments"][0]["too_big"]


def test_drafts_page_three_tiles_and_collapsed_cards_with_a_wait_bar(conn, tmp_path):
    """UI review O2: To go, Late and In Drafts always; the other tiles only
    while they count something. Each card folds to subject, client and a
    wait bar with a red tick at 24h; the envelope and body sit inside."""
    tid, _ = _draft_task(conn, tmp_path)
    res = json.loads(conn.execute("SELECT result FROM tasks WHERE id=?", (tid,)).fetchone()[0])
    res["reply_date"] = "2026-01-05T09:00Z"  # long ago: the client has waited well over 24h
    conn.execute("UPDATE tasks SET result=? WHERE id=?", (json.dumps(res), tid))
    v = store.draft_replies(conn, days=3650)
    page = report.drafts_page(v)
    tiles = page[page.index('<div class="kpis">'):page.index("</div>", page.index('<div class="kpis">'))]
    for label in ("To go", "Late", "In Drafts"):
        assert f'<span class="label">{label}</span>' in tiles
    for label in ("Queued", "Set aside", "Body missing", "Clients"):
        assert f'<span class="label">{label}</span>' not in tiles  # zero, so hidden
    card = page[page.index(f'id="d-{tid}"'):]
    assert page.count('<details class="card lane draft"') == 1
    summary = card[:card.index("</summary>")]
    assert v["drafts"][0]["subject"][:20] in summary and 'class="dclient"' in summary
    assert 'class="wbar late"' in summary and 'class="tick" style="left:33.33%"' in summary
    assert "<dl class=\"kv\">" in card and 'class="draft-body"' in card  # envelope and body on expand
    assert f"<code>{tid[:8]}</code>" not in page and 'class="ab ' in card  # no hex id; ages as badges


def test_search_query_quotes_a_display_name_and_has_a_fallback():
    # 2026-12-10: reply_from "Raquel Brown" searched as from:Raquel.
    assert (outlook.search_query("Raquel Brown", "Re: DEV 147")
            == 'from:"Raquel Brown" subject:"DEV 147"')
    assert outlook.fallback_query("RE: FW: Seat ASN") == 'subject:"Seat ASN"'
    assert outlook.fallback_query("RE:") is None


def test_cli_finds_the_original_before_anything_else(conn, tmp_path, monkeypatch, capsys):
    # 2026-12-10: subagents searched from Drafts with loose words and fell back
    # to a new message. The CLI says where, what and when to give up.
    tid = _reply_task(conn, tmp_path)
    assert outlook.draft(conn, tid)["fallback_search"] == 'subject:"QSM-1050438 SMTP failure"'
    monkeypatch.setenv("COORD_DB", str(tmp_path / "t.db"))
    assert outlook.main([tid]) == 0
    out = capsys.readouterr().out
    assert "Do not start from Drafts" in out and "All folders" in out
    assert out.index("from:corwin@moog.com") < out.index('subject:"QSM-1050438 SMTP failure"\n')
    assert "NOT THREADED" in out and out.index("NOT THREADED") < out.index("Compose URL: ")
