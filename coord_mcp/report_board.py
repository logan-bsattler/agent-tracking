"""The /board command-center page and its shared CSS and scripts. Re-exported by report."""

from __future__ import annotations

from urllib.parse import quote
import contextvars
import re
from datetime import datetime
from pathlib import Path
from typing import Any
from . import report as _report
from . import visuals
from .report import (  # noqa: F401  (defined before report imports this module)
    health_banner,
)
from .report_usage import (  # noqa: F401
    esc,
    when,
)


DRAFT_CSS = """.card.draft .btns{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin-top:10px}
.card.draft h2 .count{margin-left:8px}
.card.draft{scroll-margin-top:12px}
.order{display:block;margin-top:3px;font-size:12px}.order.wait{color:var(--serious,#c98500)}.order.first{color:var(--s1)}
.card.order-card ul{margin:4px 0 8px}.card.order-card form{display:inline}.card.order-card form.add{display:flex;gap:6px;flex-wrap:wrap;margin-top:8px}
.draft-body{white-space:pre-wrap;font:13px/1.45 ui-sans-serif,system-ui,sans-serif;background:var(--bg2,#f6f7f9);border:1px solid var(--line,#dde1e6);border-radius:8px;padding:12px 14px;margin:8px 0;max-height:60vh;overflow:auto}"""

BOARD_CSS = """
details.client { border-top:1px solid var(--grid); }
details.client summary { cursor:pointer; padding:8px 0; font-weight:600; list-style-position:inside; }
details.client summary .count { margin-left:8px; }
.grp { margin-bottom:20px; }
.grp h2 .count { color:var(--muted); font-weight:400; margin-left:6px; }
.grp.alert { border-color:var(--critical); border-width:2px; }
.grp.alert h2 { color:var(--critical); }
.item { display:grid; grid-template-columns:90px 1fr auto; gap:4px 12px; padding:8px 0; border-bottom:1px solid var(--grid); }
.item:last-child { border-bottom:0; }
.client { font-weight:600; }
.item .note { grid-column:2 / 4; color:var(--ink2); font-size:13px; }
.item.bare { grid-template-columns:1fr auto; } .item.bare .note { grid-column:1 / 3; }
.item form.go { grid-column:2 / 4; display:flex; gap:6px; align-items:center; margin-top:2px; }
.item form.go input[name=comment] { flex:1; max-width:52ch; font:inherit; font-size:13px; padding:4px 8px;
  border:1px solid var(--axis); border-radius:6px; background:var(--page); color:var(--ink); }
.item form.go button { font-size:13px; padding:4px 12px; } .item form.go .muted { font-size:12px; }
h3.type { font-size:13px; text-transform:uppercase; letter-spacing:.04em; color:var(--ink2); margin:14px 0 2px; }
h3.type .count { color:var(--muted); font-weight:400; margin-left:6px; }
.next .head { font-size:16px; } .next .head .item { border-bottom:2px solid var(--s1); }
.next .behind { color:var(--ink2); }
.item .age { color:var(--muted); font-size:12px; white-space:nowrap; font-variant-numeric:tabular-nums; }
.item code { color:var(--muted); font-size:12px; }
.clear { color:var(--good); font-weight:600; }
nav { margin:0 0 16px; font-size:13px; } nav a { color:var(--s1); }
a.drill { color:var(--ink); text-decoration:none; border-bottom:1px dotted var(--axis); }
a.drill:hover { color:var(--s1); border-bottom-color:var(--s1); }
dl.kv { display:grid; grid-template-columns:minmax(110px,max-content) 1fr; gap:6px 16px; margin:0; }
dl.kv dt { color:var(--ink2); font-size:13px; } dl.kv dd { margin:0; min-width:0; overflow-wrap:anywhere; }
dl.kv dl.kv { padding:6px 0 6px 10px; border-left:2px solid var(--grid); }
ul.vals { margin:0; padding-left:18px; } ul.vals li { margin:2px 0; overflow-wrap:anywhere; }
.state { display:inline-block; padding:1px 8px; border-radius:10px; font-size:12px; font-weight:600;
  border:1px solid currentColor; margin-left:8px; vertical-align:3px; }
.st-done { color:var(--good); } .st-failed { color:var(--critical); } .st-open { color:var(--s1); }
.st-approved, .st-final, .st-promoted { color:var(--good); } .st-review, .st-draft { color:var(--s1); }
.st-changes, .st-stale, .st-escalated { color:var(--serious); }
h2.section { margin:18px 0 2px; font-size:15px; }
.actions { margin-bottom:20px; } .actions .btns { display:flex; flex-wrap:wrap; gap:8px; align-items:center; }
form.act { display:inline; margin:0; }
form.act button { font:inherit; font-size:13px; padding:5px 12px; border-radius:6px; cursor:pointer;
  border:1px solid var(--axis); background:var(--surface); color:var(--ink); }
form.act button.primary { background:var(--s1); border-color:var(--s1); color:#fff; font-weight:600; }
form.act button:hover { border-color:var(--s1); }
ul.parked { list-style:none; margin:12px 0 0; padding:0; }
ul.parked li { padding:6px 0; border-top:1px solid var(--grid); overflow-wrap:anywhere; }
ul.parked .age { color:var(--muted); font-size:12px; margin-left:6px; }
form.go textarea { width:100%; box-sizing:border-box; font:inherit; font-size:14px; padding:8px; border-radius:6px;
  border:1px solid var(--axis); background:var(--page); color:var(--ink); resize:vertical; }
form.go .btns { display:flex; gap:10px; align-items:center; margin-top:8px; }
form.go button { font:inherit; font-size:14px; padding:6px 18px; border-radius:6px; cursor:pointer;
  background:var(--s1); border:1px solid var(--s1); color:#fff; font-weight:600; }
a.file { color:var(--s1); text-decoration:none; border-bottom:1px solid transparent; cursor:pointer; }
a.file:hover { border-bottom-color:var(--s1); }
a.reveal { display:inline-block; margin-left:4px; color:var(--muted); cursor:pointer; vertical-align:-2px; }
a.reveal:hover { color:var(--s1); } a.reveal svg { width:14px; height:14px; display:inline; }
.file.gone { color:var(--muted); text-decoration:line-through; text-decoration-color:var(--axis); cursor:not-allowed; }
ul.files { list-style:none; margin:0; padding:0; } ul.files li { padding:4px 0; overflow-wrap:anywhere; }
ul.files .where { color:var(--muted); font-size:12px; }
.card > h2 .count { color:var(--muted); font-weight:400; margin-left:6px; }
.card > h2 .count { color:var(--muted); font-weight:400; margin-left:6px; }
#opened { position:fixed; bottom:16px; right:16px; background:var(--ink); color:var(--page); padding:8px 12px;
  border-radius:6px; font-size:13px; display:none; z-index:9; max-width:60ch; overflow-wrap:anywhere; }
"""


def _age(ts: int, t: int) -> str:
    m = max(t - ts, 0) // 60
    return f"{m}m ago" if m < 60 else f"{m // 60}h ago" if m < 48 * 60 else f"{m // 1440}d ago"


def _by_client(rows: list[dict[str, Any]], t: int, scope: str = "") -> str:
    """One collapsible line per client, so a busy Needs-you reads as a short
    list of names with counts and opens only where you drill in. The client is
    the group heading, so the rows inside drop their client column."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        groups.setdefault(r.get("client") or "—", []).append(r)
    return "".join(
        f'<details class="client" data-client="{esc(scope + c)}"><summary>{esc(c)}<span class="count">{len(g)}</span></summary>'
        f'{_items(g, t, "", client=False)}</details>'
        for c, g in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0])))


# Needs-you items sorted by what Ben has to do, so a sitting can take one kind
# at a time. A keyword guess on the item's text; failed tasks are always Fix.
NEED_TYPES = ("Fix failed", "Do in DEVL / on a server", "Review & send", "Decide")
STALE_DAYS = 7


def need_type(d: dict[str, Any]) -> str:
    if d.get("failed"):
        return "Fix failed"
    w = d["title"].lower()
    if re.search(r"\b(devl|compile|run t\d+|test plan|winscp|kiro)\b", w):
        return "Do in DEVL / on a server"
    if re.search(r"\b(review|send|forward|route)\b", w):
        return "Review & send"
    return "Decide"


def _answer_buttons(q: dict[str, Any], back: str) -> str:
    """One button per option of master's open question; a press queues
    "Answer on <ref>: <option>" for master, then returns to `back`."""
    return "".join(
        f'<form method="post" action="/api/prompt" class="act"><input type="hidden" name="action" value="answer">'
        f'<input type="hidden" name="question" value="{q["id"]}"><input type="hidden" name="option" value="{i}">'
        f'<input type="hidden" name="back" value="{esc(back)}">'
        f'<button{" class=primary" if i == q["recommended"] else ""}>{esc(o)}</button></form>'
        for i, o in enumerate(q["options"]))


def question_doc_href(q: dict[str, Any]) -> str:
    """Where the dashboard shows the document a question was presented with."""
    return f'/board/question/{int(q["id"])}/file'


def _next_up(rows: list[dict[str, Any]], t: int, q: dict[str, Any] | None = None) -> str:
    """The one thing to do first, and the three behind it. Master's open
    question leads when there is one: it is the head of Ben's queue as master
    ordered it. Otherwise failures lead, since they gate dispatch, then oldest."""
    order = sorted(rows, key=lambda d: (bool(d.get("waits_on")), not d.get("failed"), d["since"]))
    if q:
        tid = q.get("task_id") or ""
        link = (f' <a class="drill" href="/board/task/{esc(tid)}">open</a>' if tid else "")
        if q.get("path"):  # a board-wide question has no task page; its document is the drill-down
            link += f' <a class="drill" href="{question_doc_href(q)}">{esc(Path(q["path"]).name)}</a>'
        head = (f'<div class="head"><p class="ask">{esc(q.get("question_labeled") or q["question"])}{link}</p>'
                f'<div class="btns">{_answer_buttons(q, "/board")}</div></div>')
        behind = [d for d in order if not q.get("follow_up_id") or d.get("fid") != q["follow_up_id"]][:3]
    elif rows:
        head, behind = f'<div class="head">{_items([order[0]], t, "")}</div>', order[1:4]
    else:
        return ""
    return (f'<div class="card grp next"><h2>Next up</h2>{head}'
            + (f'<div class="behind">{_items(behind, t, "")}</div>' if behind else "") + "</div>")


# Every card on the board pages folds on a click of its heading. The board
# auto-refreshes, so the folded set lives in localStorage, keyed by page path
# and heading text (the count badge stripped, so a changing count keeps it).
COLLAPSE_CSS = """
.card > h2 { cursor: pointer; user-select: none; }
.card > h2::before { content: "\\25BE  "; color: var(--muted, #888); }
.card.collapsed > h2::before { content: "\\25B8  "; }
.card.collapsed > :not(h2) { display: none; }
"""
COLLAPSE_JS = """<script>
try { const k = "coord-collapsed", x = "coord-expanded",
    c = new Set(JSON.parse(localStorage.getItem(k) || "[]")), e = new Set(JSON.parse(localStorage.getItem(x) || "[]"));
  document.querySelectorAll(".card > h2").forEach(h => {
    const card = h.parentElement, label = h.cloneNode(true), shut = card.dataset.fold === "closed";
    label.querySelectorAll(".count").forEach(s => s.remove());
    const key = location.pathname + "|" + label.textContent.trim();
    if (shut ? !e.has(key) : c.has(key)) card.classList.add("collapsed");
    h.addEventListener("click", () => {
      const folded = card.classList.toggle("collapsed");
      if (shut) { folded ? e.delete(key) : e.add(key); } else { folded ? c.add(key) : c.delete(key); }
      try { localStorage.setItem(k, JSON.stringify([...c])); localStorage.setItem(x, JSON.stringify([...e])); }
      catch (err) {} }); }); } catch (err) {}
</script>"""


def _button(action: str, label: str, task: str = "", primary: bool = False) -> str:
    hidden = f'<input type="hidden" name="task" value="{esc(task)}">' if task else ""
    return (f'<form method="post" action="/api/prompt" class="act"><input type="hidden" name="action" '
            f'value="{esc(action)}">{hidden}<button{" class=primary" if primary else ""}>{esc(label)}</button></form>')


# ---- command-center board -------------------------------------------------

AGE_BUCKETS = ((86400, "fresh"), (3 * 86400, "day"), (7 * 86400, "week"))
EVENT_WORDS = {"picked_up": "picked up", "parked": "parked", "completed": "done", "failed": "failed"}


def _age_bucket(since: int, t: int) -> str:
    gap = max(t - since, 0)
    for limit, name in AGE_BUCKETS:
        if gap <= limit:
            return name
    return "old"


def due_chip(d: dict[str, Any], t: int | None = None) -> str:
    """The due badge on a task row: the effective due date of a commitment
    over it (docs/commitments.md), "17d late" or "due 2d", the date and
    "inferred" in the tooltip (UI review X4)."""
    due = d.get("due")
    if not due:
        return ""
    t = t or int(datetime.now().timestamp())
    return " " + visuals.due_badge(due, t, d.get("due_basis") == "inferred")


def return_chip(d: dict[str, Any]) -> str:
    """When a deferred item comes back on its own (coord_mcp/defer.py)."""
    if "return_on" not in d:
        return ""
    from . import defer  # the date in Ben's zone, the same one defer.day and the return date use
    label = ("returns " + datetime.fromtimestamp(d["return_on"], defer._tz()).strftime("%a %m-%d"))         if d["return_on"] else "no return date"
    return (f' <span class="return-chip" data-return="{int(d["return_on"] or 0)}" style="font-size:12px;'
            f'color:var(--muted,#777);border:1px solid currentColor;border-radius:8px;padding:0 5px">'
            f'{esc(label)}</span>')


def _task_link(tid: str, title: str = "") -> str:
    text = f"{title[:60]} " if title else ""
    return f'<a class="drill" href="/board/task/{esc(tid)}">{esc(text)}<code>{esc(tid[:8])}</code></a>'


def _blocker_ref(b: dict[str, Any]) -> str:
    """A task link, or plain text for an email wait (no task to open)."""
    if b.get("kind") == "email":
        return f'<span class="email-wait">✉ {esc(b["title"])}</span>'
    return _task_link(b["id"], b["title"])


def _order_chips(d: dict[str, Any]) -> str:
    """'Waits on X' / 'Do first: blocks Y' under a row, each a link to the
    other task, so the order is readable without opening either. Takes
    either row shape: waits_on as blocker dicts, blocks as ids."""
    out = ""
    w = d.get("waits_on") or []
    if w:
        out += ('<span class="order wait">⏸ waits on '
                + ", ".join(_blocker_ref(b) for b in w) + "</span>")
    b = d.get("blocks") or []
    if b:
        out += ('<span class="order first">▶ do first: holds up '
                + ", ".join(_task_link(x) for x in b) + "</span>")
    return out


def _dep_form(action: str, task: str, blocker: str, label: str, back: str, primary: bool = False) -> str:
    return (f'<form method="post" action="/api/dep"><input type="hidden" name="action" value="{esc(action)}">'
            f'<input type="hidden" name="task" value="{esc(task)}"><input type="hidden" name="blocker" '
            f'value="{esc(blocker)}"><input type="hidden" name="back" value="{esc(back)}">'
            f'<button{" class=primary" if primary else ""}>{esc(label)}</button></form>')


def _order_card(d: dict[str, Any]) -> str:
    """The task page's Order card: what this task waits on, what waits on
    it, and a way to add a wait. A draft blocker clears only when Ben marks
    it sent, since nothing on the board sees Outlook."""
    deps, me, back = d.get("deps") or {}, d["id"], f'/board/task/{d["id"]}'
    def state(x: dict[str, Any]) -> str:
        if x["cleared_at"]:
            return f'<span class="st-done">cleared {when(x["cleared_at"])}</span>'
        if x["met"]:
            return '<span class="st-done">done</span>'
        return '<b class="st-failed">not yet</b>' + (" (a draft: clears when marked sent)"
                                                       if x["kind"] == "draft_reply" else "")
    items = []
    for x in deps.get("waits_on", []):
        if x["kind"] == "email":  # an email from outside (docs/email-waits.md): Ben may see it first
            got = "" if x["met"] else _dep_form("arrived", me, x["id"], "Got it", back, primary=True)
            items.append(f'<li>Waits on {_blocker_ref(x)} — {state(x)}'
                         + (f' <span class="muted">— {esc(x["note"])}</span>' if x["note"] else "")
                         + f' {got}{_dep_form("remove", me, x["id"], "Remove", back)}</li>')
            continue
        clear = (_dep_form("clear", me, x["id"], "Mark it sent", back)
                 if not x["met"] and x["kind"] == "draft_reply" else "")
        items.append(f'<li>Waits on {_task_link(x["id"], x["title"])} <span class="muted">{esc(x["client"])} · '
                     f'{esc(x["state"])}</span> — {state(x)}'
                     + (f' <span class="muted">— {esc(x["note"])}</span>' if x["note"] else "")
                     + f' {clear}{_dep_form("remove", me, x["id"], "Remove", back)}</li>')
    for x in deps.get("blocks", []):
        items.append(f'<li>Holds up {_task_link(x["id"], x["title"])} <span class="muted">{esc(x["client"])} · '
                     f'{esc(x["state"])}</span> — {state(x)}'
                     + (f' <span class="muted">— {esc(x["note"])}</span>' if x["note"] else "")
                     + f' {_dep_form("remove", x["id"], me, "Remove", back)}</li>')
    first = ""
    if deps.get("clear_as") == "sent":
        first = (f'<p><b class="order first">Do this one first.</b> Once it is sent, '
                 f'{_dep_form("clear", "", me, "Mark sent", back, primary=True)}</p>')
    elif any(not x["met"] and x["kind"] != "email" for x in deps.get("waits_on", [])):
        first = '<p><b class="order wait">Do the task it waits on first.</b></p>'
    elif any(not x["met"] for x in deps.get("waits_on", [])):
        first = '<p><b class="order wait">Held for an email. Press Got it if you see it first.</b></p>'
    add = (f'<form class="add" method="post" action="/api/dep"><input type="hidden" name="action" value="add">'
           f'<input type="hidden" name="task" value="{esc(me)}"><input type="hidden" name="back" value="{esc(back)}">'
           f'<input name="blocker" placeholder="task id this waits on" size="16" pattern="[0-9a-f]{{12}}" required>'
           f'<input name="note" placeholder="why (optional)" size="30" maxlength="200">'
           f'<button>Add wait</button></form>')
    body = f'<ul class="vals">{"".join(items)}</ul>' if items else '<p class="empty">No order set.</p>'
    return f'<div class="card order-card"><h2>Order</h2>{first}{body}{add}</div>'


def _items(rows: list[dict[str, Any]], t: int, empty: str, client: bool = True, verb: str = "") -> str:
    """One row per item. `verb` ("running", "waiting") prefixes the age."""
    if not rows:
        return f'<p class="empty">{esc(empty)}</p>'
    out = []
    for d in rows:
        tid = ""  # the row links to the task; the id shows only there (UI review X6)
        title = (f'<a class="drill" href="/board/task/{esc(d["id"])}">{esc(d["title"])}</a>' if d["id"]
                 else esc(d["title"]))
        note = f'<div class="note">{esc(d["note"][:220])}</div>' if d.get("note") else ""
        note += _order_chips(d)
        who = f'<div class="client">{esc(d["client"])}</div>' if client else ""
        tid += due_chip(d, t) + return_chip(d)
        age = (esc(verb) + " " if verb else "") + visuals.age_badge(d["since"], t)
        out.append(f'<div class="item{"" if client else " bare"}" data-since="{int(d["since"])}" '
                   f'data-age="{_age_bucket(d["since"], t)}">{who}'
                   f'<div>{title}{tid}</div><div class="age">{age}</div>{note}</div>')
    return "".join(out)


def _kpis(v: dict[str, Any], n_needs: int, n_done: int) -> str:
    """Seven numbers across the top, each a link to the lane it counts."""
    parked = [d for d in v["master_owes"] if d.get("parked") or d.get("stalled")]
    failed = [d for d in v["needs_you"] if d.get("failed")]
    tiles = (
        ("#flight", "Running", len(v["running"]), "k-run", "agents working now"),
        ("#flight", "Waiting", len(v["waiting"]), "k-wait", "created, not picked up"),
        ("#flight", "Parked", len(parked), "k-park", "parked or stalled, owed a re-dispatch"),
        ("#needs", "Failed", len(failed), "k-fail", "needs a fix or a ruling"),
        ("/queue", "Waiting on you", n_needs, "k-you", "open items for you"),
        ("#done", "Done today", n_done, "k-done", "last 24h"),
        ("/board?created=today#created", "Created today", len(v.get("created_today") or []), "k-done",
         "since midnight"),
    )
    return '<div class="kpis">' + "".join(
        f'<a class="kpi {cls}{" zero" if not n else ""}" href="{href}"><span class="n">{n}</span>'
        f'<span class="label">{esc(label)}</span><span class="hint">{esc(hint)}</span></a>'
        for href, label, n, cls, hint in tiles) + "</div>"


def _fleet(rows: list[dict[str, Any]], t: int, selected: str | None, base: str = "/board") -> str:
    """One tile per client: a status light, what it is on, and what it owes.
    A click narrows the page (`base`) to that client; a second click widens it again."""
    if not rows:
        return ""
    scale = max(r["running"] + r.get("stalled", 0) + r["parked"] + r["waiting"] + r["failed"] + r["needs"] + r["done"]
                for r in rows) or 1
    tiles = []
    for r in rows:
        parts = [(r["running"], "b-run", "running"), (r.get("stalled", 0), "b-park", "stalled"),
                 (r["parked"], "b-park", "parked"), (r["waiting"], "b-queue", "waiting"),
                 (r["failed"], "b-over", "failed"), (r["needs"], "b-you", "for you"), (r["done"], "b-done", "done")]
        bits = [visuals.bar(parts, scale)] if any(n for n, _, _ in parts) else []
        last = f'last activity {_age(r["last"], t)}' if r["last"] else "no activity yet"
        task = f'<div class="doing">{esc(r["task"][:70])}</div>' if r["task"] else ""
        href = base if selected == r["client"] else f'{base}?client={quote(r["client"])}'
        tiles.append(
            f'<a class="fleet-tile st-{r["state"]}{" selected" if selected == r["client"] else ""}" href="{href}">'
            f'<div class="head"><i class="light"></i><span class="name">{esc(r["client"])}</span>'
            f'<span class="state-word">{esc(r["state"])}</span></div>{task}'
            f'<div class="bits">{bits[0] if bits else "<span class=muted>quiet</span>"}</div>'
            f'<div class="last">{esc(last)}</div></a>')
    return f'<div class="fleet">{"".join(tiles)}</div>'


def _in_flight(v: dict[str, Any], t: int) -> str:
    """Running, held, not picked up, and parked (with its Re-dispatch button)."""
    parked = v.get("parked", [])
    held = [d for d in v["waiting"] if d.get("held")]
    loose = [d for d in v["waiting"] if not d.get("held")]
    parked_rows = "".join(
        f'<div class="item parked-row" data-since="{d["parked_at"]}" data-age="{_age_bucket(d["parked_at"], t)}">'
        f'<div class="client">{esc(d["client"])}</div>'
        f'<div><a class="drill" href="/board/task/{esc(d["id"])}">{esc(d["title"])}</a></div>'
        f'<div class="age">parked {d["parks"]}x · {visuals.age_badge(d["parked_at"], t)}</div>'
        f'<div class="note">{_button("redispatch", "Re-dispatch", d["id"], primary=True)}</div></div>'
        for d in parked)
    return (f'<div class="card lane" id="flight"><h2>In flight<span class="count">'
            f'{len(v["running"]) + len(v["waiting"]) + len(parked)}</span></h2>'
            f'<h3 class="type">Running<span class="count">{len(v["running"])}</span></h3>'
            f'{_items(v["running"], t, "Nothing picked up and in progress.", verb="running")}'
            + (f'<h3 class="type">Held<span class="count">{len(held)}</span></h3>'
               f'{_items(held, t, "", verb="waiting")}' if held else "") +
            f'<h3 class="type">Not picked up<span class="count">{len(loose)}</span></h3>'
            f'{_items(loose, t, "Every open task has been picked up or held.", verb="waiting")}'
            f'<h3 class="type">Parked<span class="count">{len(parked)}</span></h3>'
            f'{parked_rows or "<p class=empty>No parked tasks.</p>"}</div>')


def _day_label(day, today) -> str:
    gap = (today - day).days
    return "Today" if gap == 0 else "Yesterday" if gap == 1 else day.strftime("%a %b %d")


def _done(rows: list[dict[str, Any]], t: int) -> str:
    """Finished tasks grouped by day, newest first, each with its one-line gist."""
    if not rows:
        return '<p class="empty">Nothing finished recently.</p>'
    today = datetime.fromtimestamp(t).date()
    groups: dict[str, list[dict[str, Any]]] = {}
    for d in sorted(rows, key=lambda d: -d["since"]):
        groups.setdefault(_day_label(datetime.fromtimestamp(d["since"]).date(), today), []).append(d)
    return "".join(f'<h3 class="type">{esc(k)}<span class="count">{len(g)}</span></h3>{_items(g, t, "")}'
                   for k, g in groups.items())


def _timeline(events: list[dict[str, Any]], t: int, hours: int, cap: int = 80) -> str:
    """Every board event of the last day as one line: when, what, which task."""
    if not events:
        return f'<p class="empty">No agent activity in the last {hours}h.</p>'
    shown, more = events[:cap], max(len(events) - cap, 0)
    today = datetime.fromtimestamp(t).date()
    out, day_shown = [], None
    for e in shown:
        at = datetime.fromtimestamp(e["ts"])
        if at.date() != day_shown:
            day_shown = at.date()
            out.append(f'<div class="tl-day">{esc(_day_label(day_shown, today))}</div>')
        note = f' <span class="tl-note">{esc(e["note"][:140])}</span>' if e.get("note") else ""
        out.append(f'<div class="tl ev-{esc(e["event"])}" data-since="{e["ts"]}"><span class="tl-time">{at.strftime("%H:%M")}</span>'
                   f'<i class="tl-dot"></i><span class="tl-word">{esc(EVENT_WORDS.get(e["event"], e["event"]))}</span>'
                   f'<b class="tl-client">{esc(e["client"])}</b>'
                   f'<span class="tl-what"><a class="drill" href="/board/task/{esc(e["id"])}">{esc(e["title"])}</a>{note}</span></div>')
    if more:
        out.append(f'<p class="muted">and {more} earlier events</p>')
    return f'<div class="timeline">{"".join(out)}</div>'


# "new" marks what arrived since Ben last pressed Mark seen. The timestamp
# lives in localStorage, so the 30-second refresh does not wipe it.
SEEN_JS = """<script>
// Rows newer than Ben's last look get a thin blue left edge (UI review X2). The
// last look moves only on a real click or key press, never on auto-refresh.
try { const key = "coord-lastlook", seen = Number(localStorage.getItem(key) || 0), opened = Math.floor(Date.now() / 1000);
  if (seen) document.querySelectorAll("[data-since]").forEach(el => {
    if (Number(el.dataset.since) > seen) el.classList.add("unseen"); });
  const look = () => { try { localStorage.setItem(key, String(opened)); } catch (e) {} };
  addEventListener("pointerdown", look, {once: true}); addEventListener("keydown", look, {once: true});
} catch (e) {}
</script>"""


MINDER_TITLE = ("Master-minder: the dashboard queues a wake prompt to master when the board shows work "
                "it owes and is not acting on (parked, never delivered, result unread, client loose end "
                "untasked, open intent). The same owed list waits COORD_MINDER_EVERY (60m), doubling per "
                "identical repeat up to COORD_MINDER_MAX (4h); a changed one COORD_MINDER_SOON (15m) after "
                "master took the last. Off with COORD_MINDER=off.")


def minder_line(m: dict[str, Any] | None, t: int) -> str:
    """'Minder: last 14:05 (3m ago), eligible, nothing owed' or the reason
    there is none to show. The tail says why it is not firing, in the order
    minder_check tests: rate limit, nothing owed, a prompt already queued.
    Without minder_status's counts it says only when it may fire next."""
    if not m:
        return "Minder: unknown"
    if not m.get("enabled"):
        return "Minder: off"
    last = m.get("last_fired")
    nxt = m.get("next_eligible") or t
    owed, queued = m.get("owed"), m.get("queued") or 0
    if nxt > t:
        why = f"rate limit until {when(nxt)}" + (f", {owed} owed" if owed else "")
    elif owed is None:
        why = "eligible now"
    elif not owed:
        why = "eligible, nothing owed"
    elif queued:
        why = f"eligible, {owed} owed, held behind {queued} queued prompt{'s' if queued > 1 else ''}"
    else:
        why = f"eligible, {owed} owed, fires on the next pass"
    head = f"last {when(last)} ({_age(last, t)})" if last else "never fired"
    return f"Minder: {head}, {why}"


def _idle(rows: list[dict[str, Any]], t: int) -> str:
    """Free client sessions beside owed, dispatchable work (sessions.idle_sessions).
    Nothing renders when none are idle: it is an alarm, not a lane."""
    if not rows:
        return ""
    items = "".join(
        f'<li><b>{esc(o["client"])}</b> <code>{esc(o["session_id"])}</code> ({esc(o.get("role", ""))}), '
        f'idle {max(0, (t - o["idle_since"]) // 60)} min beside '
        + ", ".join(f'<a class="drill" href="/board/task/{esc(tid)}"><code>{esc(tid[:8])}</code></a>'
                    for tid in o["task_ids"]) + "</li>"
        for o in rows)
    return (f'<div class="card lane alert" id="idle"><h2>Idle beside owed work<span class="count">{len(rows)}</span></h2>'
            f'<p class="muted">Free client sessions with dispatchable work waiting 15+ min: dispatch, '
            f'or record why it waits.</p><ul>{items}</ul></div>')


def _ready_card(items: list, t: int) -> str:
    """Ben's direct asks, finished and handed back (direct.py): one line each, with Seen."""
    if not items:
        return ""
    rows = "".join(
        f'<li data-since="{int(r["created_at"])}">{visuals.age_badge(r["created_at"], t)} '
        f'<span class="age">{esc(r.get("client") or "")}</span> '
        f'<a href="/board/task/{esc(r["root_id"])}" title="{esc(r["what"])}">{esc(r["title"])}</a> '
        f'<form method="post" action="/api/ready/seen" class="act" style="display:inline">'
        f'<input type="hidden" name="root" value="{esc(r["root_id"])}"><button>Seen</button></form></li>'
        for r in items)
    return (f'<div class="card" id="ready"><h2>Ready for you<span class="count">{len(items)}</span></h2>'
            f'<ul>{rows}</ul></div>')


def _created_card(rows: list[dict[str, Any]], t: int) -> str:
    """Tasks created since midnight (coord_list_tasks rows), newest first."""
    items = [{"id": d["id"], "title": d["title"], "client": d.get("client") or "",
              "since": int(datetime.fromisoformat(d["created_at"]).timestamp()),
              "note": f'{d["kind"]} · {d["state"]}'} for d in rows]
    return (f'<div class="card grp lane" id="created"><h2>Created today<span class="count">{len(rows)}</span></h2>'
            f'{_items(items, t, "Nothing created today.")}</div>')


def board_page(v: dict[str, Any], refresh: int | None = 30, client: str | None = None,
               created: str | None = None) -> str:
    """Operator command center: the fleet, what is in flight, what finished,
    what waits on Ben, and a timeline of what happened. `client` narrows every
    list to one client; the fleet strip stays whole so the way back is a click."""
    t = v["as_of"]
    fleet_rows = v.get("fleet", [])
    if client:
        v = {**v, **{k: [d for d in v[k] if d.get("client") == client]
                     for k in ("needs_you", "master_owes", "loose_ends", "running", "waiting",
                               "recent", "deferred", "acknowledged") if k in v}}
        v["parked"] = [d for d in v.get("parked", []) if d.get("client") == client]
        v["activity"] = [e for e in v.get("activity", []) if e.get("client") == client]
        v["idle"] = [o for o in v.get("idle", []) if o.get("client") == client]
        v["created_today"] = [d for d in v.get("created_today") or [] if d.get("client") == client]
    fresh =[d for d in v["needs_you"] if t - d["since"] <= STALE_DAYS * 86400]
    stale = [d for d in v["needs_you"] if t - d["since"] > STALE_DAYS * 86400]
    n = len(fresh)
    typed: dict[str, list[dict[str, Any]]] = {}
    for d in sorted(fresh, key=lambda d: (not d.get("failed"), -d["since"])):
        typed.setdefault(need_type(d), []).append(d)
    needs = "".join(
        f'<h3 class="type">{esc(k)}<span class="count">{len(typed[k])}</span></h3>{_by_client(typed[k], t, k + "|")}'
        for k in NEED_TYPES if k in typed)
    if not v["needs_you"]:
        needs = '<p class="clear">Nothing needs you.</p>'
    elif not fresh:
        needs = f'<p class="empty">Nothing from the last {STALE_DAYS} days; the rest is under Stale.</p>'
    done_24h = [d for d in v["recent"] if t - d["since"] <= 86400]
    queued = v.get("queued", 0)
    queued_note = (f'<span class="age">{queued} queued for master</span>' if queued
                   else '<span class="age">sent to master when idle</span>')
    minder_note = f'<span class="age minder" title="{esc(MINDER_TITLE)}">{esc(minder_line(v.get("minder"), t))}</span>'
    scope = (f'<span class="scope">showing <b>{esc(client)}</b> · '
             f'<a href="/client/{quote(client, safe="")}">projects</a> · <a href="/board">all clients</a></span>'
             if client else "")
    def grp(title: str, rows: list, empty: str, cls: str = "", shut: bool = False) -> str:
        fold = ' data-fold="closed"' if shut else ""
        return (f'<div class="card grp {cls}"{fold}><h2>{esc(title)}<span class="count">{len(rows)}</span></h2>'
                f"{_items(rows, t, empty)}</div>")
    def by_client_grp(title: str, rows: list, empty: str) -> str:
        body = _by_client(rows, t, title + "|") if rows else f'<p class="empty">{esc(empty)}</p>'
        return (f'<div class="card grp" data-fold="closed"><h2>{esc(title)}<span class="count">{len(rows)}</span></h2>'
                f"{body}</div>")
    sub = f"as of {when(t)}{' · refreshes every ' + str(refresh) + 's' if refresh else ''} · straight from ~/.coord/coord.db {scope}"
    actions = (f'{_button("next", "Next question", primary=True)}{_button("board", "Board check")}'
               f'{_button("cleanup", "Board cleanup")}{queued_note}{minder_note}{SEEN_BOX}')
    # Health is the header dot now (UI review X7); "Waiting on you" is the one
    # number (B1) when serve() supplies it.
    body = f"""{_ready_card(v.get("ready") or [], t)}{_kpis(v, v.get("waiting_total", n), len(done_24h))}
{v.get("pipeline_strip") or ""}
{_fleet(fleet_rows, t, client)}
{_idle(v.get("idle", []), t)}
{_next_up(fresh, t, v.get("question"))}
{_created_card(v.get("created_today") or [], t) if created == "today" else ""}
<div class="lanes">
<div class="col">
<div class="card grp lane {'alert' if n else ''}" id="needs"><h2>Needs you<span class="count">{n}</span></h2>{needs}</div>
</div>
<div class="col">
{_in_flight(v, t)}
<div class="card lane" id="done"><h2>Done, last {v['recent_h']}h<span class="count">{len(v['recent'])}</span></h2>{_done(v["recent"], t)}</div>
</div>
</div>
{v["briefs_card"] if v.get("briefs_card") else ""}
<div class="card lane" id="activity"><h2>Activity, last 24h<span class="count">{len(v.get("activity", []))}</span></h2>{_timeline(v.get("activity", []), t, 24)}</div>
<script>/* the page auto-refreshes, so keep drilled-in clients open across reloads */
try {{ const k = "coord-open", o = new Set(JSON.parse(localStorage.getItem(k) || "[]"));
  document.querySelectorAll("details.client").forEach(d => {{
    if (o.has(d.dataset.client)) d.open = true;
    d.addEventListener("toggle", () => {{ d.open ? o.add(d.dataset.client) : o.delete(d.dataset.client);
      try {{ localStorage.setItem(k, JSON.stringify([...o])); }} catch (e) {{}} }}); }}); }} catch (e) {{}}
</script>
<div class="lanes">
<div class="col">{grp("Master owes", v["master_owes"], "Nothing: no parked tasks, no open intents, no follow-ups.")}</div>
<div class="col">{grp("Others owe", v["loose_ends"], "No follow-ups waiting on clients or colleagues.")}</div>
</div>
{_owed_card((v.get("minder") or {}).get("owed_items"))}
{by_client_grp(f"Stale, over {STALE_DAYS} days", stale, "Nothing of yours is older than a week.")}
{by_client_grp("Deferred", v.get("deferred", []), "Nothing deferred.")}
{grp("Acknowledged failures", v.get("acknowledged", []), "No failures on record.", shut=True)}"""
    return _report.page("Board", f"{'(' + str(n) + ') ' if n else ''}Coord board", "Command center", sub, body,
                actions=actions, refresh=refresh)


def _owed_card(found: list[dict[str, Any]] | None) -> str:
    """The minder's owed list (owed.py), one row per kind: who, why, ids, next step.
    Read from the minder cache, so it costs the page nothing. None (no cache yet) draws nothing."""
    if found is None:
        return ""
    rows: dict[str, list[dict[str, Any]]] = {}
    for i in found:
        rows.setdefault(i["kind"], []).append(i)
    if not rows:
        body = '<p class="clear">Nothing owed.</p>'
    else:
        def ref(i: dict[str, Any]) -> str:
            x = esc(i["id"])
            return f'<a href="/id/{x}">{x}</a>' if re.fullmatch(r"[0-9a-zA-Z]{2,12}", i["id"]) else x
        trs = "".join(
            f'<tr><td>{esc(g[0]["who"])}</td><td>{esc(g[0]["why"])}</td><td class="num">{len(g)}</td>'
            f'<td>{", ".join(ref(i) for i in g[:5])}{" …" if len(g) > 5 else ""}</td>'
            f'<td>{esc(g[0]["next_step"])}</td></tr>' for g in rows.values())
        body = ('<table><tr><th>Who</th><th>Owed</th><th>N</th><th>Ids</th><th>Next step</th></tr>'
                f"{trs}</table>")
    return (f'<div class="card grp" id="owed" data-fold="closed"><h2>Owed (minder list)'
            f'<span class="count">{len(found)}</span></h2>{body}</div>')


CENTER_CSS = """
body.wide main { max-width:1500px; }
.topbar { display:flex; flex-wrap:wrap; justify-content:space-between; align-items:flex-start; gap:12px 24px; margin-bottom:16px; }
.topbar .sub { margin:0; } .topbar .btns { display:flex; flex-wrap:wrap; gap:8px; align-items:center; }
.topbar .scope { margin-left:8px; } .topbar .scope a { color:var(--s1); }
.seenbox { display:inline-flex; gap:8px; align-items:center; margin-left:12px; padding-left:12px; border-left:1px solid var(--grid); }
.seenbox button { font:inherit; font-size:13px; padding:5px 12px; border-radius:6px; cursor:pointer;
  border:1px solid var(--axis); background:var(--surface); color:var(--ink); }
.kpis { display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); gap:10px; margin-bottom:14px; }
.kpi { display:block; background:var(--surface); border:1px solid var(--border); border-left:5px solid var(--k); border-radius:10px;
  padding:10px 14px; text-decoration:none; color:var(--ink); }
.kpi .n { display:block; font-size:30px; font-weight:700; line-height:1.1; color:var(--k); font-variant-numeric:tabular-nums; }
.kpi .label { display:block; font-size:13px; font-weight:600; margin-top:2px; }
.kpi .hint { display:block; font-size:11px; color:var(--muted); }
.kpi.zero .n { color:var(--muted); } .kpi.zero { border-left-color:var(--grid); }
.k-run { --k:var(--s1); } .k-wait { --k:var(--s4); } .k-park { --k:var(--serious); } .k-fail { --k:var(--critical); }
.k-you { --k:var(--critical); } .k-done { --k:var(--good); }
.fleet { display:grid; grid-template-columns:repeat(auto-fill,minmax(190px,1fr)); gap:8px; margin-bottom:16px; }
.fleet-tile { display:block; background:var(--surface); border:1px solid var(--border); border-radius:10px; padding:9px 11px;
  text-decoration:none; color:var(--ink); font-size:12px; min-height:92px; --l:var(--muted); }
.fleet-tile:hover { border-color:var(--s1); } .fleet-tile.selected { outline:2px solid var(--s1); }
.fleet-tile .head { display:flex; align-items:center; gap:7px; }
.fleet-tile .name { font-weight:700; font-size:14px; } .fleet-tile .state-word { margin-left:auto; color:var(--l); font-weight:600; }
.fleet-tile .light { width:10px; height:10px; border-radius:50%; background:var(--l); flex:none; }
.fleet-tile.st-running { --l:var(--s1); }
.fleet-tile.st-running .light { box-shadow:0 0 0 3px color-mix(in srgb, var(--s1) 25%, transparent); animation:pulse 1.6s ease-in-out infinite; }
.fleet-tile.st-parked, .fleet-tile.st-stalled { --l:var(--serious); } .fleet-tile.st-failed { --l:var(--critical); }
.fleet-tile.st-waiting { --l:var(--s4); } .fleet-tile.st-idle { --l:var(--muted); }
.fleet-tile.st-idle .name { color:var(--ink2); }
@keyframes pulse { 50% { box-shadow:0 0 0 6px color-mix(in srgb, var(--s1) 10%, transparent); } }
.fleet-tile .doing { color:var(--ink2); margin-top:4px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.fleet-tile .bits { margin-top:5px; line-height:1.5; } .fleet-tile .last { color:var(--muted); font-size:11px; margin-top:3px; }
.c-run { color:var(--s1); } .c-park { color:var(--serious); } .c-fail { color:var(--critical); } .c-wait { color:var(--s4); }
.c-you { color:var(--critical); font-weight:600; } .c-done { color:var(--good); }
.lanes { display:grid; grid-template-columns:1fr 1fr; gap:16px; align-items:start; }
.lanes .col { min-width:0; }
@media (max-width: 900px) { .lanes { grid-template-columns:1fr; } }
.lane .item { border-left:4px solid var(--grid); padding-left:10px; margin-left:-10px; }
.lane .item[data-age="fresh"] { border-left-color:var(--s1); }
.lane .item[data-age="day"] { border-left-color:var(--s4); }
.lane .item[data-age="week"] { border-left-color:var(--serious); }
.lane .item[data-age="old"] { border-left-color:var(--critical); }
.item.new { background:color-mix(in srgb, var(--s2) 8%, transparent); }
.item.new .age::after, .tl.new .tl-time::after { content:"new"; color:var(--s2); font-weight:700; font-size:11px; margin-left:6px; }
.parked-row .note form.act button { margin-top:2px; }
.timeline { max-height:480px; overflow:auto; }
.tl-day { font-size:12px; text-transform:uppercase; letter-spacing:.04em; color:var(--ink2); margin:10px 0 4px; font-weight:600; }
.tl { display:grid; grid-template-columns:52px 14px 72px 72px 1fr; gap:0 8px; align-items:baseline; padding:3px 0; font-size:13px; }
.tl-time { color:var(--muted); font-variant-numeric:tabular-nums; font-size:12px; white-space:nowrap; }
.tl-dot { width:9px; height:9px; border-radius:50%; background:var(--e); display:inline-block; vertical-align:-1px; }
.tl-word { color:var(--e); font-weight:600; font-size:12px; } .tl-client { font-weight:600; }
.tl-note { color:var(--muted); font-size:12px; } .tl-what { overflow-wrap:anywhere; }
.ev-picked_up { --e:var(--s1); } .ev-completed { --e:var(--good); } .ev-failed { --e:var(--critical); } .ev-parked { --e:var(--serious); }
.next { border-left:5px solid var(--s1); }
.k-ok { --k:var(--good); } .k-warn { --k:var(--warn); } .k-info { --k:var(--s1); } .k-alt { --k:var(--s3); }
.k-plain { --k:var(--ink2); } .k-hours { --k:var(--s1); } .k-all { --k:var(--ink); }
.kpi .bar { height:6px; border-radius:3px; background:var(--grid); margin-top:8px; overflow:hidden; }
.kpi .bar i { display:block; height:100%; }
.kpi.selected { outline:2px solid var(--s1); }
.item[hidden], .card[hidden] { display:none; }
a.kpi:hover, button.kpi:hover { border-color:var(--s1); }
button.kpi { font:inherit; text-align:left; cursor:pointer; width:100%; }
.topbar form.filter { display:flex; flex-wrap:wrap; gap:6px 10px; align-items:center; margin:0; font-size:13px; }
.topbar form.filter label { white-space:nowrap; }
.topbar form.filter input { font:inherit; font-size:13px; padding:4px 7px; border-radius:6px;
  border:1px solid var(--axis); background:var(--surface); color:var(--ink); }
.topbar form.filter input[type=number] { width:4.5em; } .topbar form.filter input[type=search] { width:22ch; }
.topbar form.filter button, .topbar a.btn { font:inherit; font-size:13px; padding:5px 12px; border-radius:6px; cursor:pointer;
  border:1px solid var(--axis); background:var(--surface); color:var(--ink); text-decoration:none; }
.topbar form.filter button:hover, .topbar a.btn:hover { border-color:var(--s1); }
.topbar form.go { display:flex; flex-wrap:wrap; gap:8px; align-items:flex-start; margin:0; }
.topbar form.go textarea { width:min(48ch, 70vw); font-size:13px; padding:6px 8px; }
.topbar form.go .btns { margin-top:0; flex-direction:column; align-items:flex-start; gap:4px; }
.topbar form.go .btns .muted { font-size:12px; }
.topbar form.go .btns .next-task { font-size:13px; }
.topbar form.go .btns .next-task.primary { font-weight:600; }
.item .what { min-width:0; overflow-wrap:anywhere; }
.item .path { color:var(--muted); font-size:12px; overflow-wrap:anywhere; }
.item .size { color:var(--muted); font-size:12px; margin-right:8px; }
.item .act { color:var(--ink2); font-size:13px; }
.lane .item.owes { background:color-mix(in srgb, var(--critical) 5%, transparent); }
.count.owed { color:var(--critical); font-weight:600; }
"""

# The finishing layer, last in the cascade so it can restyle what the page
# CSS above lays out: the sticky nav bar, depth and hover on cards and tiles,
# one look for every bare button and input (`:where` keeps specificity at
# zero, so any page's own rule still wins), and the theme toggle.
POLISH_CSS = """
:root { --page:#f4f4f1; --surface:#fff; --shadow:0 1px 2px rgba(11,11,11,.05), 0 1px 1px rgba(11,11,11,.03);
  --lift:0 6px 18px rgba(11,11,11,.09); --ring:color-mix(in srgb, var(--s1) 35%, transparent); }
@media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) { --page:#0d0d0d; --surface:#1a1a19;
  --shadow:0 1px 2px rgba(0,0,0,.5); --lift:0 6px 18px rgba(0,0,0,.6); } }
:root[data-theme="dark"] { --page:#0d0d0d; --surface:#1a1a19; --shadow:0 1px 2px rgba(0,0,0,.5); --lift:0 6px 18px rgba(0,0,0,.6); }
html { scrollbar-width:thin; scrollbar-color:var(--axis) transparent; }
body, body.wide { padding:0; -webkit-font-smoothing:antialiased; }
main { padding:20px 20px 40px; }
h1 { font-size:24px; letter-spacing:-.015em; }
a { color:var(--s1); text-decoration:none; } a:hover { text-decoration:underline; }
a.kpi:hover, a.fleet-tile:hover, a.drill:hover, a.file:hover, a.btn:hover, nav a:hover { text-decoration:none; }
code { font:12px ui-monospace,"Cascadia Code",Consolas,monospace; }
[id], .card { scroll-margin-top:64px; }
nav { position:sticky; top:0; z-index:8; margin:0; font-size:13px; border-bottom:1px solid var(--border);
  background:color-mix(in srgb, var(--page) 82%, transparent); backdrop-filter:saturate(1.4) blur(10px); }
nav .inner { max-width:1500px; margin:0 auto; padding:8px 20px; display:flex; flex-wrap:wrap; align-items:center; gap:2px; }
nav .brand { font-weight:700; letter-spacing:-.01em; margin-right:14px; color:var(--ink); display:flex; align-items:center; gap:7px; }
nav .brand i { width:10px; height:10px; border-radius:3px; background:linear-gradient(135deg, var(--s1), var(--s3)); }
nav a.tab { color:var(--ink2); padding:5px 11px; border-radius:999px; font-weight:500; transition:background .12s, color .12s; }
nav a.tab:hover { background:color-mix(in srgb, var(--ink) 7%, transparent); color:var(--ink); }
nav a.tab[aria-current] { background:var(--ink); color:var(--page); font-weight:600; }
nav #theme { margin-left:auto; border-radius:999px; padding:4px 10px; font-size:13px; line-height:1; }
.tile, .card, .kpi, .fleet-tile { box-shadow:var(--shadow); border-radius:12px; }
.kpi, .fleet-tile { transition:transform .12s ease, box-shadow .12s ease, border-color .12s ease; }
a.kpi:hover, button.kpi:hover, a.fleet-tile:hover { transform:translateY(-2px); box-shadow:var(--lift); }
.kpi .n { letter-spacing:-.02em; }
.kpi .bar, .tile .bar { border-radius:999px; }
.card > h2:hover::before { color:var(--s1); }
.lane .item { border-radius:0 6px 6px 0; transition:background .1s; }
.lane .item:hover { background:color-mix(in srgb, var(--s1) 5%, transparent); }
.item.new { background:color-mix(in srgb, var(--s2) 6%, transparent); }
.state, .proj .chip { border-radius:999px; }
tbody tr { transition:background .1s; } tbody tr:hover { background:color-mix(in srgb, var(--s1) 5%, transparent); }
th { text-transform:uppercase; letter-spacing:.04em; font-size:11px; }
.timeline, .draft-body { scrollbar-width:thin; }
.draft-body { background:var(--page); border-color:var(--border); }
:where(button, a.btn) { font:inherit; font-size:13px; padding:5px 12px; border-radius:6px; cursor:pointer;
  border:1px solid var(--axis); background:var(--surface); color:var(--ink); }
:where(button.primary) { background:var(--s1); border-color:var(--s1); color:#fff; font-weight:600; }
:where(input, select, textarea) { font:inherit; font-size:13px; padding:4px 8px; border-radius:6px;
  border:1px solid var(--axis); background:var(--surface); color:var(--ink); }
:where(input[type=checkbox], input[type=radio]) { padding:0; accent-color:var(--s1); }
button:not(.kpi):hover, a.btn:hover { border-color:var(--s1); }
button:not(.kpi):active { transform:translateY(1px); }
button.primary:hover, form.go button:hover { filter:brightness(1.08); }
:is(button, input, select, textarea, a):focus-visible { outline:2px solid var(--s1); outline-offset:2px; box-shadow:0 0 0 4px var(--ring); }
@media (prefers-reduced-motion: reduce) { * { transition:none !important; animation:none !important; } }
@media (max-width: 640px) { main { padding:14px 12px 32px; } nav .inner { padding:6px 12px; } nav .brand { display:none; } }
"""

# In <head>, before first paint, so a saved theme never flashes the other one.
THEME_HEAD = ('<script>try{var t=localStorage.getItem("coord-theme");'
              'if(t)document.documentElement.dataset.theme=t}catch(e){}</script>')
THEME_JS = """<script>
(() => { const b = document.getElementById("theme"), r = document.documentElement; if (!b) return;
  const dark = () => r.dataset.theme ? r.dataset.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
  const paint = () => { b.textContent = dark() ? "\\u2600" : "\\u263E"; b.title = dark() ? "Switch to light" : "Switch to dark"; };
  b.addEventListener("click", () => { r.dataset.theme = dark() ? "light" : "dark";
    try { localStorage.setItem("coord-theme", r.dataset.theme); } catch (e) {} paint(); });
  paint(); })();
</script>"""

# The five tabs every page shows, then what folds under More (UI review X1).
TABS = (("/", "Home"), ("/queue", "Queue"), ("/drafts", "Drafts"), ("/deliverables", "Deliverables"))
MORE = (("/board", "Board"), ("/pipeline", "Pipeline"), ("/urgent", "Urgent"), ("/commitments", "Commitments"), ("/workflows", "Workflows"), ("/tests", "To test"),
        ("/clients", "Clients"), ("/hours", "Hours"), ("/team-time", "Team Time"), ("/usage", "Usage"),
        ("/intents", "Intents"), ("/upkeep", "Upkeep"), ("/find", "Find"))
NAV = TABS + MORE

# Header state for this request (nav pills, usage pill, health dot), set by
# serve() per request; page() without it (tests) shows none of them.
HEADER: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar("coord_header", default=None)

CHROME_CSS = """
nav .tab .pill { display:inline-block; margin-left:6px; padding:0 6px; border-radius:999px; font-size:11.5px; font-weight:700;
  background:var(--critical); color:#fff; font-variant-numeric:tabular-nums; }
nav details.more { position:relative; } nav details.more > summary { list-style:none; cursor:pointer; }
nav details.more > summary::-webkit-details-marker { display:none; }
nav details.more .menu { position:absolute; z-index:20; top:100%; left:0; min-width:170px; display:flex; flex-direction:column;
  background:var(--surface); border:1px solid var(--border); border-radius:8px; padding:6px; box-shadow:0 6px 20px rgba(0,0,0,.15); }
nav details.more .menu .tab { margin:0; }
nav .right { margin-left:auto; display:flex; gap:10px; align-items:center; }
.upill { font-size:12px; padding:2px 9px; border-radius:999px; border:1px solid var(--border); color:var(--ink2); text-decoration:none; }
.upill.warn { border-color:var(--serious); color:var(--serious); }
.hdot { width:10px; height:10px; border-radius:50%; border:0; padding:0; cursor:pointer; background:var(--good); }
.hdot.bad { background:var(--critical); }
[popover] { border:1px solid var(--border); border-radius:8px; background:var(--surface); color:var(--ink);
  padding:10px 14px; max-width:520px; font-size:13.5px; }
.info { font:600 11px/1 inherit; width:18px; height:18px; border-radius:50%; border:1px solid var(--border);
  background:transparent; color:var(--ink2); cursor:pointer; vertical-align:4px; margin-left:8px; }
.unseen { box-shadow:inset 3px 0 0 var(--s1); }
"""


def _header(h: dict[str, Any] | None) -> tuple[dict[str, int], str]:
    """The nav pills ({href: count}) and the right-hand header bits: the
    usage pill and the health dot."""
    if not h:
        return {}, ""
    pills = {"/queue": h.get("waiting") or 0, "/drafts": h.get("drafts") or 0}
    right = ""
    q = h.get("quota")
    if q:
        fmt = lambda v: "?" if v is None else f"{v:.0f}%"  # noqa: E731
        tip = "weekly limit forecast to hit before reset" if q.get("warn") else "Claude usage"
        right += (f'<a class="upill{" warn" if q.get("warn") else ""}" href="/usage" title="{esc(tip)}">'
                  f'5h {fmt(q.get("five"))} · wk {fmt(q.get("week"))}</a>')
    if "health" in h:
        probs = h["health"] or []
        if probs:
            items = "".join(f'<li><b>{esc(p["text"])}</b>' + (f' <span class="age">{esc(p["detail"])}</span>' if p.get("detail") else "")
                            + "</li>" for p in probs)
            right += ('<button class="hdot bad" type="button" popovertarget="health" '
                      f'title="{len(probs)} dashboard problem(s): click for detail"></button>'
                      f'<div id="health" popover><b>Dashboard health</b><ul>{items}</ul></div>')
        else:
            right += '<span class="hdot" title="dashboard ok"></span>'
    return pills, right


# A board id with its label beside it (lookup.ref), wherever a page shows one.
ID_CSS = """
.idlabel { color: var(--muted, #888); font-size: 12px; }
a.idref { text-decoration: none; }
.where-line { font-size: 14px; }
"""

# "N new since ... · Mark seen" is gone (UI review X2); unseen rows carry a
# blue edge instead (SEEN_JS). Kept empty so the pages that add it need no edit.
SEEN_BOX = ""
