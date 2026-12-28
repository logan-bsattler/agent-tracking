"""Deterministic pieces of the hourly-triage routine (2026-11-16 fixes).

The routine itself is a scheduled Claude run
(~/.claude/scheduled-tasks/hourly-triage/SKILL.md). Two gaps found on
2026-11-16 came from judgement calls the run kept getting wrong, so the
calls live here, in code, and the SKILL tells the run to use them.

1. Teams sweep returned nothing. ``chat_message_search`` with BOTH
   ``afterDateTime`` and ``beforeDateTime`` intermittently answers with no
   output at all (not an empty list, not an error). Replayed on 2026-11-16:
   after 18:45Z / before 20:10Z -> nothing; after 18:45Z alone -> 9 messages,
   including Joseph Setty's 19:27Z MAG note the 20:09Z run missed. Every run
   that day passed a beforeDateTime and still advanced teams.last_check, so
   each silent empty answer lost its hour for good. Fix: search with
   ``afterDateTime`` only and cut the window here, by ``createdDateTime``
   (``teams_window``). A run whose sweep came back empty keeps last_check
   unless an unbounded check also came back empty (``teams_next_check``).

2. Overnight email was read and dropped. The six messages Ben raised by hand
   (QSM-1048881, CVC0707-32 deploy note, CVC0423-195 / QSM-1069690,
   two RaidLogAdmin overdue notices, the LNK AUX maintenance notice) were all
   inside windows the runs read. The SKILL said to skip "notifications and
   automated mail" with a count line *before* the closing-evidence check, so
   ticket mail - the main closing evidence there is - never reached it.
   Fix: ``email_kind`` separates ticket/tracker/outage mail ("signal": never
   skipped, always checked against the client's loose ends and given an
   intent) from real noise (spam digests, surveys, meeting responses).

3. An email a board task waits on (docs/email-waits.md). ``email-kind``
   also prints one ``awaited <task> <client> (...)`` line per open email
   wait the email meets (``waits.match_email``); the routine proposes an
   ``email-awaited`` intent for it instead of a plain ``email`` one.

``python -m coord_mcp.triage email-kind --subject S [--sender X]`` and
``python -m coord_mcp.triage teams-window RESULTS.json --after ISO --before
ISO [--state state.json]`` are what the routine calls.

4. Ben's own reply was invisible (RAID 685, 2026-12-03). He emailed John
   and Riddhi himself; both drafts on that thread stayed "set aside", so the
   board kept the fix on hold and said John had heard nothing since 24 Nov.
   ``sent-reply`` takes each sent mail the run reads and marks every
   finished draft on its thread as sent by Ben (``store.mark_sent``): the
   draft leaves /drafts' to-do, tasks held on it go, and his send-or-discard
   loose ends on it close. Without ``--apply`` it only lists the matches.

5. Corrections as code, not prompt lines (Ben, 2026-12-07). Each dated miss
   the SKILL carried as prose, where no judgement is needed, is a command
   here with a test that replays the miss:

   - ``estimate-queue`` (2026-12-07, step 2b): New / Needs Estimate items
     with no developer never reached the board (Creed's #337). Prints the
     items to propose: not in state.pipeline, not in state.estimate_seen,
     no estHoursLow.
   - ``window`` (2026-11-13 catch-up cap): a run reads at most 40 emails
     (inbox plus sent) or 60 Teams messages; over that, window_end is cut
     by count, never by hours.
   - ``teams-next-check`` (2026-11-16): an empty sweep moves
     teams.last_check only when an undated probe is empty too.
   - ``email-kind --attachment`` (2026-12-01): a recap, action sheet,
     question list or attachment prints ``action-check``: the run may not
     log it FYI without saying why nothing is asked of Ben.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from typing import Iterable

OVERLAP = timedelta(minutes=15)

# Ticket, tracker and environment mail: evidence about board work. Never
# skipped as "automated".
_SIGNAL_SUBJECT = [
    r"\[JIRA\]",
    r"\bQAD ticket\b",
    r"\bQSM-\d+",
    r"\bCS-?\d{5,}",
    r"\bINC\d+",
    r"\bCVC\d{3,4}-\d+",
    r"\bRAID\b",
    r"\bDEV-\d+",
    r"\bFDD\b",
    r"\b(deploy(ed|ment)?|promot(e|ed)|migrat(e|ed|ion))\b",
    r"\b(maintenance|outage|downtime)\b",
]
_SIGNAL_SENDER = [
    r"raidlog",
    r"\bjira\b",
    r"atlassian",
    r"qad\.com",
    r"arista",
    r"servicenow",
]
# Real noise: counted, never read for evidence.
_NOISE = [
    r"^(accepted|declined|tentative|canceled|cancelled):",
    r"\brate your experience\b",
    r"\bsurvey\b",
    r"barracuda",
    r"smartsheet",
    r"\bnewsletter\b",
    r"\bunsubscribe\b",
    r"anthropic",
]


# Mail that often carries an action for Ben even when it reads as FYI
# (2026-12-01: Onno's updated action sheet, Sankar's Wave-1 FDD questions).
_ACTION_HINT = [
    r"\baction (sheet|items?|list|log)\b",
    r"\b(recap|minutes|meeting summary|meeting notes)\b",
    r"\bquestions?\b",
    r"\bopen (items|points)\b",
]


def action_hint(subject: str, attachment: bool = False) -> str | None:
    """Why this email must be read for an ask of Ben before it may be logged
    FYI, or None. An attachment alone is enough: lists and questions travel
    as files."""
    low = (subject or "").lower()
    for p in _ACTION_HINT:
        m = re.search(p, low)
        if m:
            return f"subject names {m.group(0)!r}"
    if attachment:
        return "has an attachment"
    return None


def email_kind(subject: str, sender: str = "") -> str:
    """'noise', 'signal' (ticket/tracker/outage mail) or 'mail' (judge it).

    Surveys about a ticket ("rate your experience with QSM-...") are noise
    even though they name a ticket; a meeting response is noise. Everything
    naming a ticket, RAID, CVC, deploy or maintenance window is signal.
    """
    subj = (subject or "").strip()
    who = (sender or "").lower()
    low = subj.lower()
    if any(re.search(p, low) for p in _NOISE) or any(
        re.search(p, who) for p in _NOISE
    ):
        return "noise"
    if any(re.search(p, subj, re.I) for p in _SIGNAL_SUBJECT):
        return "signal"
    if any(re.search(p, who) for p in _SIGNAL_SENDER):
        return "signal"
    return "mail"


def _ts(value: str) -> datetime:
    v = value.strip().replace("Z", "+00:00")
    dt = datetime.fromisoformat(v)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _messages(items: Iterable[dict]) -> list[dict]:
    """Drop pagination markers ({"moreResults": ..., "nextOffset": ...})."""
    return [i for i in items if isinstance(i, dict) and i.get("uri")]


def teams_window(
    results: Iterable[dict],
    after: str,
    before: str,
    seen: Iterable[str] = (),
    overlap: timedelta = OVERLAP,
) -> dict:
    """Cut an afterDateTime-only sweep down to this run's window.

    Keeps messages created in [after - overlap, before) whose uri is not in
    ``seen``, oldest first. ``before`` is the run's window_end. Messages
    newer than it are left for the next run, not marked seen.
    """
    lo = _ts(after) - overlap
    hi = _ts(before)
    seen_set = set(seen)
    keep, already, later = [], 0, 0
    for m in _messages(results):
        created = _ts(m.get("createdDateTime") or m.get("lastModifiedDateTime"))
        if created >= hi:
            later += 1
            continue
        if created < lo:
            continue
        if m["uri"] in seen_set:
            already += 1
            continue
        keep.append(m)
    keep.sort(key=lambda m: m.get("createdDateTime") or "")
    return {
        "search_after": _iso(lo),
        "window_end": _iso(hi),
        "new": keep,
        "already_seen": already,
        "after_window": later,
    }


def teams_next_check(
    last_check: str, window_end: str, swept: int, probe_empty: bool
) -> str:
    """The teams.last_check to save.

    ``swept`` is how many messages the afterDateTime-only search returned
    (before filtering). A sweep that returned nothing is trusted only when a
    second, unfiltered probe (query "*", no dates, limit 1) also returned
    nothing new, i.e. ``probe_empty``; otherwise last_check stays put and
    the next run re-covers the window. A silent empty answer must never
    advance the high-water mark (2026-11-16, 20:09Z run).
    """
    if swept == 0 and not probe_empty:
        return last_check
    return window_end


def _parse_json_text(text: str):
    """JSON from a file the run saved; a text preamble before the payload
    (an MCP result saved with a note) is skipped."""
    text = text.strip()
    if text[:1] in "[{":
        return json.loads(text)
    starts = [j for j in (text.find("{"), text.find("[")) if j >= 0]
    if not starts:
        raise ValueError("no JSON in file")
    return json.loads(text[min(starts):])


def _load(path: str):
    """A saved JSON file. A saved MCP tool result ([{"type": "text", "text":
    "<json>"}], what Claude Code writes for an oversized answer) is unwrapped."""
    with open(path, encoding="utf-8") as f:
        data = _parse_json_text(f.read())
    if (isinstance(data, list) and data and isinstance(data[0], dict)
            and data[0].get("type") == "text" and "text" in data[0]):
        return _parse_json_text("".join(str(b.get("text") or "") for b in data if isinstance(b, dict)))
    return data


# --- 2026-11-16: the Teams probe ---------------------------------------------

def probe_empty(probe: Iterable[dict], last_check: str, overlap: timedelta = OVERLAP) -> bool:
    """True when the undated probe shows nothing created at or after
    last_check - overlap, so an empty sweep can be believed."""
    lo = _ts(last_check) - overlap
    for m in _messages(probe):
        created = m.get("createdDateTime") or m.get("lastModifiedDateTime")
        if created and _ts(created) >= lo:
            return False
    return True


# --- 2026-11-13: catch-up cap by count ---------------------------------------

LIMITS = {"email": 40, "teams": 60}
FALLBACK_SPAN = timedelta(hours=6)


def _item_time(m: dict) -> str | None:
    for k in ("receivedDateTime", "sentDateTime", "createdDateTime", "lastModifiedDateTime"):
        if m.get(k):
            return m[k]
    return None


def catch_up_window(items: Iterable[dict] | None, start: str, now: str, limit: int) -> dict:
    """window_end for one source.

    ``items`` is every search result in [start, now) (ids and dates are
    enough); None means the count could not be taken. Up to ``limit``: the
    window runs to now. Over it: window_end is one second after the
    limit-th oldest, so ``limit`` items are read now and the rest wait for
    the next run. Unknown count: the earlier of now and start + 6 h.
    """
    lo, hi = _ts(start), _ts(now)
    if items is None:
        end = min(hi, lo + FALLBACK_SPAN)
        return {"window_end": _iso(end), "count": None, "catching_up": end < hi,
                "behind_hours": round((hi - end).total_seconds() / 3600, 1)}
    times = sorted(_ts(t) for t in (_item_time(m) for m in items if isinstance(m, dict)) if t)
    times = [t for t in times if lo <= t < hi]
    if len(times) <= limit:
        return {"window_end": _iso(hi), "count": len(times), "catching_up": False,
                "behind_hours": 0.0}
    end = times[limit - 1] + timedelta(seconds=1)
    return {"window_end": _iso(end), "count": len(times), "catching_up": True,
            "behind_hours": round((hi - end).total_seconds() / 3600, 1)}


# --- 2026-12-07: step 2b, the estimate queue ---------------------------------

ESTIMATE_STATUSES = ("New", "Needs Estimate")


def _client_key(sp_client: str | None) -> str:
    """Board client key for a SharePoint client name, else 'unknown'."""
    if not sp_client:
        return "unknown"
    from . import hours, pipeline
    try:
        from . import db
        conn = db.connect()
        try:
            key = pipeline.map_client(sp_client, pipeline.client_keys(conn), pipeline.client_map(conn))
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 - no board: the plain key match still works
        key = pipeline.map_client(sp_client, list(hours.CLIENTS), {})
    return key or "unknown"


def _est_set(v) -> bool:
    return v is not None and str(v).strip() != ""


def _spec_link(x: dict) -> str:
    spec = x.get("functionalSpec") or x.get("functionalSpecUrl")
    if isinstance(spec, dict):
        spec = spec.get("url") or spec.get("Url")
    return str(spec) if spec else "none"


def estimate_intent(pid: str, title: str, status: str, dev: str | None, sp_client: str | None, pm: str | None,
                    spec: str, key: str) -> dict[str, str]:
    """The `pipeline` intent for one item: the wording estimate_watch and
    estimate_queue share. Cut to propose_intent's caps (200 / 1000)."""
    tail = f" needs an estimate ({status}, developer {dev or 'none'})"
    head = f"{key}: pipeline #{pid} {title}"
    if len(head) + len(tail) > 200:
        head = head[:197 - len(tail)] + "..."
    gate = "write the FDD first, no estimate without one" if spec == "none" else "size it (B1 sizing)"
    return {"summary": head + tail,
            "context": f"pipeline #{pid}; was new; client {sp_client or 'none'}; pm {pm or 'none'}; "
                       f"spec {spec[:600]}; {gate}"}


def _watched() -> bool:
    """estimate_watch proposes these items from the dashboard loop, so step 2b must not."""
    from . import config, db
    try:
        conn = db.connect()
        try:
            return config.toggle(conn, "estimate_watch")
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 - no board: step 2b works as before
        return False


def estimate_queue(payloads: Iterable, state: dict, client_key=_client_key) -> dict:
    """Step 2b: the New / Needs Estimate items to propose for an estimate.

    ``payloads`` are get_pipeline answers (any shape pipeline.sync takes).
    Skipped: ids in state.pipeline (Ben's own scan has them), ids in
    state.estimate_seen, items with estHoursLow set, any other status.
    ``seen`` is what the run merges into state.estimate_seen when it saves.
    """
    from . import pipeline
    mine = {str(k) for k in (state.get("pipeline") or {})}
    before = {str(k) for k in (state.get("estimate_seen") or {})}
    propose, skipped, seen, done = [], [], {}, set()
    for payload in payloads:
        for x in pipeline._items_of(payload):
            if x.get("id") is None:
                continue
            pid, status = str(x["id"]), str(x.get("status") or "").strip()
            if pid in done or status not in ESTIMATE_STATUSES:
                continue
            done.add(pid)
            if pid in mine:
                skipped.append({"id": pid, "why": "in state.pipeline"})
                continue
            if pid in before:
                skipped.append({"id": pid, "why": "in estimate_seen"})
                continue
            seen[pid] = status
            if _est_set(x.get("estHoursLow")):
                skipped.append({"id": pid, "why": "estHoursLow set"})
                continue
            title = str(x.get("title") or "").strip()
            pm = x.get("pm") or x.get("projectManager")
            propose.append({"id": pid, **estimate_intent(pid, title, status, x.get("developer"), x.get("client"),
                                                         pm, _spec_link(x), client_key(x.get("client")))})
    return {"propose": propose, "skipped": skipped, "seen": seen}


def awaited_lines(subject: str, sender: str) -> list[str]:
    """`awaited ...` lines for the open email waits this email meets. A board
    that cannot be read prints nothing: the kind line is what the run needs."""
    if not sender:
        return []
    try:
        from . import db, waits
        conn = db.connect()
        try:
            hits = waits.match_email(conn, sender, subject)
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 - the triage must still get its kind
        return []
    return [f"awaited {m['task_id']} {m['client'] or '-'} (from {m['sender']}"
            + (f", subject {m['words']!r}" if m["words"] else "") + ")" for m in hits]


def sent_reply(subject: str, sent: str, msg: str, to: list[str], apply: bool) -> int:
    """One line per draft Ben's sent mail answers: `sent <task> <client>
    (was <mark>)`, or `none`. With apply, each is marked sent on the board."""
    from . import db, store
    conn = db.connect()
    try:
        hits = store.sent_matches(conn, subject, sent, to)
        for h in hits:
            line = f"sent {h['task_id']} {h['client'] or '-'} (was {h['mark']})"
            if apply:
                res = store.mark_sent(conn, h["task_id"], msg, sent)
                line += (f" decision {res['decision_id']}, cleared {res['cleared']} wait(s), "
                         f"closed {len(res['resolved'])} Ben item(s)")
            print(line)
        if not hits:
            print("none")
    finally:
        conn.close()
    return 0


def _cli(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m coord_mcp.triage")
    sub = p.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("email-kind", help="noise / signal / mail for one email")
    e.add_argument("--subject", required=True)
    e.add_argument("--sender", default="")
    e.add_argument("--attachment", action="store_true", help="the email has an attachment")
    t = sub.add_parser("teams-window", help="cut a sweep to the run window")
    t.add_argument("results", help="JSON file: list of chat_message_search items")
    t.add_argument("--after", required=True, help="state.teams.last_check")
    t.add_argument("--before", required=True, help="Teams window_end")
    t.add_argument("--state", help="state.json, for teams.seen_uris")
    r = sub.add_parser("sent-reply", help="mark drafts Ben's own sent mail answered")
    r.add_argument("--subject", required=True, help="the sent mail's subject")
    r.add_argument("--sent", required=True, help="its sentDateTime, ISO 8601")
    r.add_argument("--msg", required=True, help="its Outlook message id")
    r.add_argument("--to", nargs="*", default=[], help="its To and Cc addresses (narrows the match)")
    r.add_argument("--apply", action="store_true", help="record it; without, list the matches only")
    q = sub.add_parser("estimate-queue", help="step 2b: unestimated New / Needs Estimate items to propose")
    q.add_argument("pipelines", nargs="+", help="get_pipeline answers saved as JSON (New, Needs Estimate)")
    q.add_argument("--state", required=True, help="state.json (pipeline, estimate_seen)")
    w = sub.add_parser("window", help="catch-up cap: this run's window_end for one source")
    w.add_argument("results", nargs="*", help="JSON files of search results (ids and dates)")
    w.add_argument("--source", required=True, choices=sorted(LIMITS))
    w.add_argument("--start", required=True, help="last_email_check or teams.last_check")
    w.add_argument("--now", required=True, help="this run's start, ISO 8601")
    w.add_argument("--unknown", action="store_true", help="the count could not be taken")
    n = sub.add_parser("teams-next-check", help="the teams.last_check to save")
    n.add_argument("--last-check", required=True)
    n.add_argument("--window-end", required=True)
    n.add_argument("--swept", required=True, type=int, help="items the dated sweep returned")
    n.add_argument("--probe", help="JSON file: the undated probe's items (needed when --swept 0)")
    a = p.parse_args(argv)
    if a.cmd == "sent-reply":
        return sent_reply(a.subject, a.sent, a.msg, a.to, a.apply)
    if a.cmd == "email-kind":
        kind = email_kind(a.subject, a.sender)
        print(kind)
        hint = action_hint(a.subject, a.attachment) if kind != "noise" else None
        if hint:
            print(f"action-check {hint}")
        for line in awaited_lines(a.subject, a.sender):
            print(line)
        return 0
    if a.cmd == "estimate-queue":
        if _watched():  # an old prompt still calls this; nothing is proposed twice
            print(json.dumps({"propose": [], "skipped": [], "seen": {}, "note": "estimate_watch has this now"}))
            return 0
        with open(a.state, encoding="utf-8") as f:
            state = json.load(f)
        out = estimate_queue([_load(x) for x in a.pipelines], state)
        json.dump(out, sys.stdout, indent=1)
        print()
        return 0
    if a.cmd == "window":
        items = None
        if not a.unknown:
            items = []
            for x in a.results:
                data = _load(x)
                if isinstance(data, dict):
                    data = data.get("value") or data.get("items") or data.get("results") or []
                items += [m for m in data if isinstance(m, dict)]
        out = catch_up_window(items, a.start, a.now, LIMITS[a.source])
        if out["catching_up"]:
            out["log"] = (f"- catch-up: {a.source} {out['behind_hours']} h behind "
                          f"(slice {a.start}-{out['window_end']})")
        json.dump(out, sys.stdout, indent=1)
        print()
        return 0
    if a.cmd == "teams-next-check":
        empty = probe_empty(_load(a.probe), a.last_check) if a.probe else False
        nxt = teams_next_check(a.last_check, a.window_end, a.swept, empty)
        print(nxt)
        if nxt == a.last_check and a.swept == 0:
            print("- teams: sweep returned nothing and the probe did not confirm it; last_check kept")
        return 0
    with open(a.results, encoding="utf-8") as f:
        items = json.load(f)
    seen: list[str] = []
    if a.state:
        with open(a.state, encoding="utf-8") as f:
            seen = (json.load(f).get("teams") or {}).get("seen_uris") or []
    out = teams_window(items, a.after, a.before, seen)
    out["new"] = [
        {k: m.get(k) for k in ("uri", "chatId", "createdDateTime", "from", "summary")}
        for m in out["new"]
    ]
    json.dump(out, sys.stdout, indent=1)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
