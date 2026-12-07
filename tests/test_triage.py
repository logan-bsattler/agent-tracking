"""hourly-triage helpers: the 2026-11-16 Teams and overnight-email gaps."""
import json

import pytest

from coord_mcp import triage


# --- email_kind: the six hand-raised emails were all "signal" -------------

@pytest.mark.parametrize(
    "subject,sender",
    [
        ("QAD ticket:  QSM-1048881 - Promote CVC0534-63 to TEST", "QAD Support"),
        ("Re: LNK CVC Deployment: Checklist : 13th November", "Rahul Singh"),
        ("QAD ticket:  QSM-1069690 - DEV-137 Pre-Shipper Print - Pack Codes", ""),
        ("[JIRA] Updates for CVC0423-195: DEV-137 Pre-Shipper Reprint Update", "Arista"),
        ("A RAID item assigned to you is overdue", "RaidLogAdmin"),
        ("RE: LNK IT Maintenance Notification: QAD AUX 11/17/2026", "John Polich"),
    ],
)
def test_ticket_and_outage_mail_is_signal(subject, sender):
    assert triage.email_kind(subject, sender) == "signal"


def test_overdue_notice_is_signal_by_sender_alone():
    assert triage.email_kind("Reminder", "raidlogadmin@loganconsulting.com") == "signal"


@pytest.mark.parametrize(
    "subject,sender",
    [
        ("Please rate your experience with QSM-1069690: DEV-137", "QAD"),
        ("Accepted: MAG stand-up", "Stephen Ludwig"),
        ("Your weekly digest", "Barracuda Email Protection"),
        ("Changes to sheet", "Smartsheet"),
    ],
)
def test_noise(subject, sender):
    assert triage.email_kind(subject, sender) == "noise"


def test_plain_mail_is_left_to_judgement():
    assert triage.email_kind("Lunch Thursday?", "Shelton King") == "mail"


# --- teams_window: afterDateTime-only sweep, cut in code -----------------

def _msg(uri, created):
    return {"uri": uri, "createdDateTime": created, "summary": "x"}


SWEEP = [
    _msg("u-later", "2026-11-16T21:29:48.000Z"),
    _msg("u-shelton", "2026-11-16T21:00:41.000Z"),
    _msg("u-setty", "2026-11-16T19:27:17.000Z"),
    _msg("u-old", "2026-11-16T18:30:00.000Z"),
    {"moreResults": True, "nextOffset": 4},
]


def test_window_keeps_the_message_the_bounded_search_lost():
    # The 20:09Z run: last_check 19:00Z, window_end 20:10Z.
    out = triage.teams_window(SWEEP, "2026-11-16T19:00:00Z", "2026-11-16T20:10:00Z")
    assert [m["uri"] for m in out["new"]] == ["u-setty"]
    assert out["search_after"] == "2026-11-16T18:45:00Z"
    assert out["after_window"] == 2  # left for the next run, not marked seen


def test_window_skips_seen_and_orders_oldest_first():
    out = triage.teams_window(
        SWEEP, "2026-11-16T19:00:00Z", "2026-11-16T22:00:00Z", seen=["u-shelton"]
    )
    assert [m["uri"] for m in out["new"]] == ["u-setty", "u-later"]
    assert out["already_seen"] == 1


def test_overlap_reaches_back_15_minutes():
    out = triage.teams_window(SWEEP, "2026-11-16T18:40:00Z", "2026-11-16T19:00:00Z")
    assert [m["uri"] for m in out["new"]] == ["u-old"]


def test_naive_times_are_utc():
    out = triage.teams_window(SWEEP, "2026-11-16T19:00:00", "2026-11-16T20:10:00")
    assert [m["uri"] for m in out["new"]] == ["u-setty"]


# --- teams_next_check: a silent empty answer never advances the mark -----

def test_empty_sweep_without_probe_keeps_last_check():
    assert (
        triage.teams_next_check("2026-11-16T19:09:42Z", "2026-11-16T20:10:00Z", 0, False)
        == "2026-11-16T19:09:42Z"
    )


def test_empty_sweep_confirmed_by_probe_advances():
    assert (
        triage.teams_next_check("2026-11-16T19:09:42Z", "2026-11-16T20:10:00Z", 0, True)
        == "2026-11-16T20:10:00Z"
    )


def test_nonempty_sweep_advances():
    assert (
        triage.teams_next_check("2026-11-16T19:09:42Z", "2026-11-16T20:10:00Z", 3, False)
        == "2026-11-16T20:10:00Z"
    )


# --- CLI ------------------------------------------------------------------

def test_cli_teams_window(tmp_path, capsys):
    res = tmp_path / "r.json"
    res.write_text(json.dumps(SWEEP))
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"teams": {"seen_uris": ["u-setty"]}}))
    rc = triage._cli([
        "teams-window", str(res), "--after", "2026-11-16T19:00:00Z",
        "--before", "2026-11-16T22:00:00Z", "--state", str(state),
    ])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert [m["uri"] for m in out["new"]] == ["u-shelton", "u-later"]


def test_cli_email_kind(capsys):
    assert triage._cli(["email-kind", "--subject", "[JIRA] Updates for CVC0707-79"]) == 0
    assert capsys.readouterr().out.strip() == "signal"


# --- 2026-12-07 step 2b: the estimate queue (every developer) -------------
# Replays the miss: an item a PM added with no developer (Creed's #337,
# Tsubaki) never reached the board, because the scan only read Ben's items.
# Titles in the fixture are stand-ins; ids, statuses and fields are the rule.

FIX = __import__("pathlib").Path(__file__).parent / "fixtures" / "triage"


def _fix(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def _key(sp):
    return {"Tsubaki": "unknown", "Cascade Die Casting": "Cascade"}.get(sp, "unknown")


def test_estimate_queue_proposes_the_unassigned_item():
    out = triage.estimate_queue([_fix("pipeline-estimate-2026-12-07.json")],
                                _fix("state-2026-12-07.json"), client_key=_key)
    assert [p["id"] for p in out["propose"]] == ["337", "343"]
    first = out["propose"][0]
    assert first["summary"] == ("unknown: pipeline #337 Tsubaki label reprint needs an estimate "
                                "(New, developer none)")
    assert "pm Creed Hensley" in first["context"]
    assert "spec https://sp.example/fs/337" in first["context"]
    assert first["context"].endswith("size it (B1 sizing)")


def test_estimate_queue_skips_ben_seen_and_estimated():
    out = triage.estimate_queue([_fix("pipeline-estimate-2026-12-07.json")],
                                _fix("state-2026-12-07.json"), client_key=_key)
    why = {s["id"]: s["why"] for s in out["skipped"]}
    assert why == {"245": "in state.pipeline", "341": "in estimate_seen", "340": "estHoursLow set"}
    assert "342" not in why  # Complete: not an estimate status at all
    # Everything newly looked at goes into estimate_seen, proposed or estimated.
    assert out["seen"] == {"337": "New", "340": "Needs Estimate", "343": "Needs Estimate"}


def test_estimate_queue_second_run_proposes_nothing():
    state = _fix("state-2026-12-07.json")
    first = triage.estimate_queue([_fix("pipeline-estimate-2026-12-07.json")], state, client_key=_key)
    state["estimate_seen"].update(first["seen"])
    again = triage.estimate_queue([_fix("pipeline-estimate-2026-12-07.json")], state, client_key=_key)
    assert again["propose"] == [] and again["seen"] == {}


def test_estimate_queue_dedupes_across_the_two_queries():
    p = _fix("pipeline-estimate-2026-12-07.json")
    out = triage.estimate_queue([p, p], {"pipeline": {}, "estimate_seen": {}}, client_key=_key)
    assert [x["id"] for x in out["propose"]] == ["337", "245", "341", "343"]


def test_cli_estimate_queue_reads_saved_mcp_output(tmp_path, capsys):
    saved = tmp_path / "new.json"  # a saved tool result with a note before the JSON
    saved.write_text("Result:\n" + (FIX / "pipeline-estimate-2026-12-07.json").read_text())
    rc = triage._cli(["estimate-queue", str(saved), "--state", str(FIX / "state-2026-12-07.json")])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert [p["id"] for p in out["propose"]] == ["337", "343"]


# --- 2026-11-13 catch-up cap: by count, never by hours --------------------

def _mails(n, start="2026-11-13T00:00:00Z", step_min=30):
    t0 = triage._ts(start)
    return [{"id": f"m{i}", "receivedDateTime": triage._iso(t0 + __import__("datetime").timedelta(minutes=step_min * i))}
            for i in range(n)]


def test_weekend_handful_clears_in_one_run():
    # The 6-hour time cap left Monday mail untriaged until 6 pm (11-13..11-16).
    out = triage.catch_up_window(_mails(12, step_min=300), "2026-11-13T00:00:00Z",
                                 "2026-11-16T13:00:00Z", 40)
    assert out == {"window_end": "2026-11-16T13:00:00Z", "count": 12,
                   "catching_up": False, "behind_hours": 0.0}


def test_over_the_limit_cuts_at_the_40th_oldest():
    # 2026-11-13: a 24-hour catch-up of ~70 mails hit the context limit.
    mails = _mails(70)
    out = triage.catch_up_window(list(reversed(mails)), "2026-11-13T00:00:00Z",
                                 "2026-11-14T12:00:00Z", 40)
    assert out["catching_up"] and out["count"] == 70
    assert out["window_end"] == "2026-11-13T19:30:01Z"  # 40th oldest is 19:30, kept
    kept = [m for m in mails if m["receivedDateTime"] < out["window_end"]]
    assert len(kept) == 40


def test_unknown_count_falls_back_to_six_hours():
    out = triage.catch_up_window(None, "2026-11-13T00:00:00Z", "2026-11-14T00:00:00Z", 40)
    assert out["window_end"] == "2026-11-13T06:00:00Z" and out["catching_up"]


def test_cli_window_writes_the_log_line(tmp_path, capsys):
    f = tmp_path / "inbox.json"
    f.write_text(json.dumps(_mails(45)))
    triage._cli(["window", str(f), "--source", "email", "--start", "2026-11-13T00:00:00Z",
                 "--now", "2026-11-14T00:00:00Z"])
    out = json.loads(capsys.readouterr().out)
    assert out["log"].startswith("- catch-up: email ")


# --- 2026-11-16 Teams probe: CLI ----------------------------------------

def test_cli_next_check_keeps_mark_when_probe_finds_setty(tmp_path, capsys):
    probe = tmp_path / "probe.json"
    probe.write_text(json.dumps([_msg("u-setty", "2026-11-16T19:27:17.000Z")]))
    triage._cli(["teams-next-check", "--last-check", "2026-11-16T19:09:42Z",
                 "--window-end", "2026-11-16T20:10:00Z", "--swept", "0", "--probe", str(probe)])
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "2026-11-16T19:09:42Z"
    assert "last_check kept" in lines[1]


def test_cli_next_check_advances_on_empty_probe(tmp_path, capsys):
    probe = tmp_path / "probe.json"
    probe.write_text(json.dumps([_msg("u-old", "2026-11-16T10:00:00Z")]))
    triage._cli(["teams-next-check", "--last-check", "2026-11-16T19:09:42Z",
                 "--window-end", "2026-11-16T20:10:00Z", "--swept", "0", "--probe", str(probe)])
    assert capsys.readouterr().out.strip() == "2026-11-16T20:10:00Z"


# --- 2026-12-01: FYI that carried an action for Ben ----------------------

@pytest.mark.parametrize(
    "subject,attachment",
    [
        ("RE: Updated action sheet - QAD & AI follow-up", False),  # Onno deVries
        ("RE: Wave-1 FDD review", True),                           # Sankar's questions file
        ("Wave-1 FDD questions", False),
        ("MAG DEV Team meeting recap", False),
    ],
)
def test_action_check_flags_the_dropped_fyis(subject, attachment, capsys):
    args = ["email-kind", "--subject", subject] + (["--attachment"] if attachment else [])
    triage._cli(args)
    assert any(l.startswith("action-check ") for l in capsys.readouterr().out.splitlines())


def test_no_action_check_on_plain_or_noise_mail(capsys):
    triage._cli(["email-kind", "--subject", "Lunch Thursday?"])
    triage._cli(["email-kind", "--subject", "Accepted: MAG meeting recap"])
    assert "action-check" not in capsys.readouterr().out


def test_cli_estimate_queue_reads_a_saved_tool_result(tmp_path, capsys):
    # Claude Code saves an oversized get_pipeline answer as MCP content blocks.
    wrapped = tmp_path / "toolu.json"
    wrapped.write_text(json.dumps([{"type": "text",
                                    "text": (FIX / "pipeline-estimate-2026-12-07.json").read_text()}]))
    triage._cli(["estimate-queue", str(wrapped), "--state", str(FIX / "state-2026-12-07.json")])
    assert [p["id"] for p in json.loads(capsys.readouterr().out)["propose"]] == ["337", "343"]
