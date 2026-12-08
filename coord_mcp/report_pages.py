"""The other dashboard pages: task, deliverables, drafts, queue, commitments, intents, hours. Re-exported by report."""

from __future__ import annotations

from urllib.parse import quote
import os
import re
import subprocess
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any
from . import hours, meetings, store, visuals
from .report_usage import (  # noqa: F401
    CSS,
    esc,
    when,
)
from .report_board import (  # noqa: F401
    BOARD_CSS,
    CHROME_CSS,
    HEADER,
    MORE,
    TABS,
    _header,
    CENTER_CSS,
    COLLAPSE_CSS,
    COLLAPSE_JS,
    DRAFT_CSS,
    ID_CSS,
    NAV,
    POLISH_CSS,
    SEEN_BOX,
    SEEN_JS,
    THEME_HEAD,
    THEME_JS,
    _age,
    _age_bucket,
    _answer_buttons,
    _button,
    _dep_form,
    _fleet,
    _order_card,
    _order_chips,
    _task_link,
    due_chip,
    return_chip,
)


def client_keys(conn: sqlite3.Connection) -> list[str]:
    """Every client with a page: the known keys in their usual order, then any
    other assigned_to on the board. Master is not a client."""
    seen = list(hours.CLIENTS)
    for r in conn.execute("SELECT DISTINCT assigned_to FROM tasks WHERE assigned_to IS NOT NULL ORDER BY 1"):
        if r[0] not in seen and r[0] != "Master":
            seen.append(r[0])
    return seen


def page(current: str, title: str, h1: str, sub: str, body: str, actions: str = "",
         refresh: int | None = None, tail: str = "") -> str:
    """Every dashboard page, so none can drift from the others: the one nav
    (`current` the filled tab), the topbar (h1 with `sub` behind an (i) popover on the left, the page's actions
    on the right), the wide command-center layout, folding cards, and the
    blue edge on anything carrying data-since newer than the last look. `title` is text;
    `h1`, `sub`, `body`, `actions` and `tail` are HTML. `refresh` adds the
    meta refresh; `tail` goes after the body for a page's own scripts."""
    pills, right = _header(HEADER.get())

    def tab(href: str, label: str) -> str:
        pill = f'<b class="pill">{pills[href]}</b>' if pills.get(href) else ""
        return f'<a class="tab" href="{href}"{" aria-current=page" if label == current else ""}>{esc(label)}{pill}</a>'
    in_more = any(label == current for _, label in MORE)
    tabs = ("".join(tab(h, lab) for h, lab in TABS)
            + f'<details class="more"><summary class="tab"{" aria-current=page" if in_more else ""}>More ▾</summary>'
            f'<div class="menu">{"".join(tab(h, lab) for h, lab in MORE)}</div></details>')
    nav = (f'<nav><div class="inner"><span class="brand"><i></i>coord</span>{tabs}'
           f'<span class="right">{right}<button id="theme" type="button" aria-label="Toggle theme"></button></span></div></nav>')
    info = (f'<button class="info" type="button" popovertarget="pageinfo" aria-label="About this page">i</button>'
            f'<div id="pageinfo" popover>{sub}</div>') if sub else ""
    meta = f'<meta http-equiv="refresh" content="{refresh}">' if refresh else ""
    btns = f'<div class="btns">{actions}</div>' if actions else ""
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8">{meta}'
            f'<meta name="viewport" content="width=device-width,initial-scale=1"><title>{esc(title)}</title>'
            f'{THEME_HEAD}<style>{CSS}{BOARD_CSS}{COLLAPSE_CSS}{CENTER_CSS}{DRAFT_CSS}{POLISH_CSS}{ID_CSS}{visuals.CSS}{CHROME_CSS}</style></head>'
            f'<body class="wide">{nav}<main>'
            f'<div class="topbar"><div><h1>{h1}{info}</h1></div>{btns}</div>\n'
            f'{body}\n{COLLAPSE_JS}{SEEN_JS}{THEME_JS}{tail}</main></body></html>')


def _val(v: Any, text=esc) -> str:
    """Any JSON value as readable HTML: dicts as key/value, lists as bullets.
    `text` renders each string; task_page passes one that links file paths."""
    if isinstance(v, dict):
        if not v:
            return '<span class="muted">none</span>'
        return '<dl class="kv">' + "".join(
            f"<dt>{esc(str(k).replace('_', ' '))}</dt><dd>{_val(x, text)}</dd>" for k, x in v.items()) + "</dl>"
    if isinstance(v, list):
        if not v:
            return '<span class="muted">none</span>'
        return '<ul class="vals">' + "".join(f"<li>{_val(x, text)}</li>" for x in v) + "</ul>"
    if isinstance(v, bool):
        return "yes" if v else "no"
    if v is None:
        return '<span class="muted">—</span>'
    return text(v) if isinstance(v, str) else esc(v)


FOLDER_SVG = ('<svg viewBox="0 0 16 16" aria-hidden="true"><path fill="none" stroke="currentColor" stroke-width="1.4" '
              'stroke-linejoin="round" d="M1.5 4a1 1 0 0 1 1-1h3.6l1.5 1.6h5.9a1 1 0 0 1 1 1V12a1 1 0 0 1-1 1h-11a1 1 0 0 1-1-1z"/></svg>')


def file_link(task_id: str, path: str, exists: bool, text: str | None = None) -> str:
    """A file as Explorer would open it: the name opens it on this machine,
    the folder icon shows it in its folder. The dashboard does the opening
    (POST /api/open), since a browser will not follow file:// from http."""
    text = esc(text if text is not None else path)
    if not exists:
        return f'<span class="file gone" title="Not on disk: {esc(path)}">{text}</span>'
    attrs = f'href="#" data-task="{esc(task_id)}" data-path="{esc(path)}" data-name="{esc(Path(path).name)}"'
    return (f'<a class="file" {attrs} data-how="open" title="Open {esc(path)}">{text}</a>'
            f'<a class="reveal" {attrs} data-how="reveal" title="Show in folder">{FOLDER_SVG}</a>')


def _linker(task_id: str, files: list[dict[str, Any]], known: dict[str, Any] | None = None):
    """str -> HTML, with every path in the task's file list linked in place,
    and every board id in `known` linked with its label beside it."""
    from . import lookup
    by_raw = {r: f for f in files for r in f["raw"]}
    if not by_raw:
        return (lambda s: lookup.html(s, known)) if known else esc
    plain = (lambda s: lookup.html(s, known)) if known else esc
    pat = re.compile("|".join(re.escape(r) for r in sorted(by_raw, key=len, reverse=True)))

    def link(s: Any) -> str:
        s, out, at = str(s), [], 0
        for m in pat.finditer(s):
            f = by_raw[m.group()]
            out += [plain(s[at:m.start()]), file_link(task_id, f["path"], f["exists"], m.group())]
            at = m.end()
        return "".join(out) + plain(s[at:])
    return link


# A click on a file link posts to /api/open; the outcome shows in a toast.
FILE_JS = """<div id="opened"></div><script>
(() => { const t = document.getElementById("opened"); let h;
  const say = m => { t.textContent = m; t.style.display = "block"; clearTimeout(h);
    h = setTimeout(() => t.style.display = "none", 3000); };
  document.addEventListener("click", async e => {
    const a = e.target.closest("a[data-how]"); if (!a) return; e.preventDefault();
    const d = a.dataset;
    try { const r = await fetch("/api/open", {method: "POST", headers: {Accept: "application/json"},
        body: new URLSearchParams({task: d.task, path: d.path, how: d.how})});
      const j = await r.json();
      say(j.ok ? (d.how === "reveal" ? "Showing " : "Opening ") + d.name : (j.error || "Could not open " + d.name));
    } catch (err) { say("Could not reach the dashboard"); } }); })();
</script>"""


def open_path(p: Path, how: str = "open") -> None:
    """Open a file as a double-click in Explorer would, or select it there."""
    if how == "reveal":
        subprocess.Popen(f'explorer /select,"{p}"')
    else:
        os.startfile(str(p))  # type: ignore[attr-defined]  # Windows only, as is this dashboard


def _workflow_kv(w: dict[str, Any] | None, tid: str, with_stepper: bool = True) -> str:
    """The workflow and step rows of a task page's key/value card: which
    workflow its case runs, this task's step among the workflow's steps, and
    where the case stands now when it has moved past this task."""
    if not w:
        return ""
    wf = (f'<a class="drill" href="/workflows?wf={quote(w["workflow"] or "", safe="")}">'
          f'{esc(w["workflow"] or "—")} {esc(w["workflow_name"] or "")}</a>')
    if w["root_task_id"] and w["root_task_id"] != tid:
        wf += (f' · case root <a class="drill" href="/board/task/{esc(w["root_task_id"])}">'
               f'<code>{esc(w["root_task_id"][:8])}</code></a>')
    if w["step"]:
        step = (f'<b>{esc(w["step_name"])}</b>'
                + (f' <span class="muted">(step {w["n"]} of {w["of"]})</span>' if w["n"] else ""))
    else:
        step = '<span class="muted">not placed yet</span>'
    if w["steps"]:
        step += workflow_stepper(w) if with_stepper else ""
    elif w["case_state"] != "open":
        step += f'<div class="muted">case {esc(w["case_state"])}</div>'
    elif w["waits_on"]:
        step += f'<div class="muted">waiting on {esc(w["waits_on"])}</div>'
    return f"<dt>workflow</dt><dd>{wf}</dd><dt>step</dt><dd>{step}</dd>"


_WHO_LABEL = {"agent": "agent", "code": "board", "ben": "Ben"}
_WAITS_LABEL = {"ben": "Ben", "agent": "agent", "master": "master"}


def stepper(nodes: list[dict[str, Any]], compact: bool = False) -> str:
    """A row of step nodes, the one picture for anything that moves through
    steps: a workflow case, a deliverable, a draft, a proposed definition.

    Each node: name, who (label), state (done, cur, todo or plan), and
    optionally ben, opt (dashed), tip (hover), status (the current node's
    pill), tone (warn or fail colours it), this ("this task"), diff (add,
    chg or del). Compact draws dots only, for a row in a list, and names
    the current node once beside them."""
    items = []
    for i, n in enumerate(nodes):
        state = n.get("state") or "todo"
        cls = (f"wf-node {state}" + (" ben" if n.get("ben") else "") + (" opt" if n.get("opt") else "")
               + (f' {n["tone"]}' if n.get("tone") else "") + (f' {n["diff"]}' if n.get("diff") else ""))
        mark = "✓" if state == "done" else str(i + 1)
        sub = []
        if n.get("status"):
            sub.append(f'<span class="wf-status">{esc(n["status"])}</span>')
        if n.get("this"):
            sub.append('<span class="wf-this">this task</span>')
        if n.get("diff"):
            sub.append(f'<span class="wf-diff">{ {"add": "new", "chg": "changed", "del": "removed"}[n["diff"]] }</span>')
        tip = n.get("tip") or n["name"]
        items.append(
            f'<li class="{cls}" title="{esc(tip)}"><span class="wf-dot" aria-hidden="true">{mark}</span>'
            f'<span class="wf-name">{esc(n["name"])}</span><span class="wf-who">{esc(n.get("who") or "")}</span>'
            + "".join(sub) + "</li>")
    ol = f'<ol class="wf-steps{" compact" if compact else ""}">' + "".join(items) + "</ol>"
    if not compact:
        return ol
    cur = next((n for n in nodes if n.get("state") == "cur"), None)
    at = ""
    if cur:
        tone = {"fail": "st-failed", "warn": "st-changes"}.get(cur.get("tone") or "", "")
        status = (f' · <span class="{tone}">{esc(cur["status"])}</span>' if tone else f' · {esc(cur["status"])}'
                  ) if cur.get("status") else ""
        at = f'<span class="wf-at"><b>{esc(cur["name"])}</b>{status}</span>'
    elif nodes and all(n.get("state") == "done" for n in nodes):
        at = '<span class="wf-at muted">all steps done</span>'
    return f'<span class="wf-line">{ol}{at}</span>'


def _case_nodes(w: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
    """A case's steps as stepper nodes, and the index of the step it is at
    (len(steps) once done, -1 when unknown)."""
    steps = w["steps"]
    keys = [s["key"] for s in steps]
    at = w["case_at"] if w["case_at"] in keys else w["step"] if w["step"] in keys else None
    done_case = w["case_state"] != "open"
    cur = len(steps) if w["case_state"] == "done" else keys.index(at) if at else -1
    nodes = []
    for i, s in enumerate(steps):
        state = "done" if i < cur else "cur" if i == cur and not done_case else "todo"
        who = _WHO_LABEL.get(s.get("who") or "", s.get("who") or "")
        status = ""
        if state == "cur":
            status = (f'waiting on {_WAITS_LABEL.get(w["waits_on"], w["waits_on"])}' if w["waits_on"] else "now")
        means = s.get("means") or ""
        nodes.append({"name": s["name"], "who": who, "state": state, "ben": s.get("who") == "ben",
                      "opt": bool(s.get("optional")), "status": status,
                      "this": s["key"] == w["step"] and s["key"] != at,
                      "tip": f'{who}: {means}' + (" (only when needed)" if s.get("optional") else "")})
    return nodes, cur


def workflow_stepper(w: dict[str, Any], compact: bool = False) -> str:
    """The case's steps as a row of nodes: done steps filled, the step the
    case is at highlighted with what it waits on, later steps muted, and
    Ben's steps in their own colour. Each node carries what the step means
    in practice (hover), and the step the case is at says it in a caption."""
    steps = w["steps"]
    nodes, cur = _case_nodes(w)
    done_case = w["case_state"] != "open"
    if compact:
        return stepper(nodes, compact=True)
    out = stepper(nodes)
    if done_case:
        out += f'<div class="muted">case {esc(w["case_state"])}</div>'
    elif 0 <= cur < len(steps):
        lead = ("<b>Now:</b>" if steps[cur]["key"] == w["step"]
                else f'case now at {esc(steps[cur]["name"])}:')
        out += f'<div class="wf-means">{lead} {esc(steps[cur].get("means") or "")}</div>'
    out += ('<details class="wf-all"><summary>What each step means</summary><ol>' + "".join(
        f'<li><b>{esc(s["name"])}</b> <span class="muted">({esc(_WHO_LABEL.get(s.get("who") or "", ""))}'
        + (", only when needed" if s.get("optional") else "") + f')</span> {esc(s.get("means") or "")}</li>'
        for s in steps) + "</ol></details>")
    return out


def _nodes_at(steps: list[tuple[str, str, str]], cur: int, status: str = "", tone: str = "") -> list[dict[str, Any]]:
    """Fixed (name, who, what it means) steps as stepper nodes, at index cur."""
    return [{"name": name, "who": _WHO_LABEL.get(who, who), "ben": who == "ben",
             "state": "done" if i < cur else "cur" if i == cur else "todo",
             "status": status if i == cur else "", "tone": tone if i == cur else "",
             "tip": f'{_WHO_LABEL.get(who, who)}: {means}'} for i, (name, who, means) in enumerate(steps)]


_REVIEW_TONE = {"changes": "warn", "stale": "warn", "escalated": "fail"}
_DELIVERABLE_STEPS = [
    ("Written", "agent", "The client agent writes the file in work/ and checks it against the checklist."),
    ("Review", "agent", "A dod_review by a session that did not write it judges every checklist item."),
    ("Promote", "code", "Once a review approves it, the board copies it to the client's deliverables folder."),
    ("Send", "ben", "Ben sends it, usually in a draft reply that points at the promoted copy."),
]
_CODE_STEPS = [
    ("Written", "agent", "The client agent builds and dev-compiles the change; nothing is checked in."),
    ("Run and check", "agent", "A Local session runs the built code and saves proof: a screen, report or browse "
                               "from the user side, batch code a DEVL run log. If nobody can run it, Ben decides."),
    ("Review", "agent", "A dod_review against the cvc-code checklist."),
    ("Check in", "agent", "After approval and the veto window, a checkin_of task checks it into CVC."),
]


def deliverable_stepper(d: dict[str, Any], compact: bool = True) -> str:
    """Where a file stands on its way to the client: written, reviewed,
    promoted, sent. Gated CVC code stops at check-in. Empty for a file no
    review applies to (a data pull, ungated code): its label says enough."""
    stage, n = d["stage"], d.get("reviews") or 0
    if d["kind"] == "deliverable" or stage == "final":
        steps = _DELIVERABLE_STEPS
        rounds = f" · {n} review{'s' if n != 1 else ''}" if n else ""
        at = {"review": (1, "awaiting review" + rounds), "changes": (1, "changes requested" + rounds),
              "stale": (1, "changed since approval"), "escalated": (1, "escalated to Ben"),
              "approved": (2, "ready to promote"), "promoted": (3, "promoted; waiting on Ben"),
              "final": (3, f'final v{d.get("version")}; waiting on Ben')}.get(stage)
    elif d["kind"] == "code_change" and stage != "draft":
        steps = _CODE_STEPS
        pr = d.get("proof")
        if pr and not pr.get("ok"):  # proof first: a check-in waits on it (proof.py)
            tone = "fail" if pr["state"] in ("failed", "not_run", "kept_back") else "warn"
            return stepper(_nodes_at(steps, 1, pr["label"][:60], tone), compact=compact)
        at = {"review": (2, "awaiting review"), "changes": (2, "changes requested"),
              "stale": (2, "changed since approval"), "escalated": (2, "escalated to Ben"),
              "approved": (3, "approved")}.get(stage)
    else:
        return ""
    if at is None:
        return ""
    return stepper(_nodes_at(steps, at[0], at[1], _REVIEW_TONE.get(stage, "")), compact=compact)


_DRAFT_STEPS = [
    ("Written", "agent", "The client agent writes the reply body to a file; nothing sends."),
    ("Review", "agent", "A dod_review against the client-email checklist; no Outlook until it approves."),
    ("Into Outlook", "master", "Master types it into Outlook on the web; it autosaves to Ben's Drafts."),
    ("Ben sends", "ben", "Ben reads it in Drafts, edits if needed and presses Send himself."),
]


def draft_stepper(state: str, review: dict[str, Any] | None, compact: bool = False) -> str:
    """A reply's way out: written, reviewed (only when the email gate covers
    it), typed into Outlook, sent by Ben. state is draft_replies' own:
    waiting, review, queued, missing, drafted, set_aside or sent."""
    steps = _DRAFT_STEPS if review else [s for s in _DRAFT_STEPS if s[0] != "Review"]
    i = {s[0]: k for k, s in enumerate(steps)}
    stage = (review or {}).get("stage", "")
    at = {"missing": (0, "body missing", "fail"),
          "review": (i.get("Review", 0), store.STAGES.get(stage, "awaiting review"), _REVIEW_TONE.get(stage, "")),
          "waiting": (i["Into Outlook"], "to go through", ""),
          "queued": (i["Into Outlook"], "queued for master", ""),
          "set_aside": (i["Into Outlook"], "set aside", "warn"),
          "drafted": (i["Ben sends"], "in Drafts; waiting on Ben", ""),
          "sent": (len(steps), "", "")}.get(state)  # Ben's own reply went out: every step done
    if at is None:
        return ""
    return stepper(_nodes_at(steps, *at), compact=compact)


def task_page(d: dict[str, Any] | None, task_id: str = "", queued: bool = False) -> str:
    """One task in full: what was asked, what came back, and how it got there."""
    from . import lookup
    if d is None:
        return page("Board", "Coord task", "No such task",
                    f'Nothing on the board has id <code>{esc(task_id)}</code>.', "")
    took = ""
    if d["completed_at"]:
        m = (d["completed_at"] - d["created_at"]) // 60
        took = (" · took under a minute" if m < 1 else f" · took {m}m" if m < 120
                else f" · took {m // 60}h{m % 60:02d}m")
    meta = {"client": d["assigned_to"] or "—", "kind": d["kind"], "id": d["id"],
            "created": when(d["created_at"]), "finished": when(d["completed_at"]) if d["completed_at"] else "—"}
    if d["parent_id"]:
        meta["parent"] = d["parent_id"]
    if d["from_intent"]:
        meta["from intent"] = d["from_intent"]
    proj = d.get("project")
    details = ['<div class="card" data-fold="closed"><h2>Details (ids, paths, timings)</h2><dl class="kv">' + "".join(
        f"<dt>{esc(k)}</dt><dd>{esc(v)}</dd>" for k, v in meta.items())
        + (f'<dt>project</dt><dd><a class="drill" href="/client/{quote(proj["client"], safe="")}#p-{esc(proj["id"])}">'
           f'{esc(proj["title"])}</a>{"" if proj["own"] else " <span class=muted>(inherited)</span>"}</dd>'
           if proj else "")
        + _workflow_kv(d.get("workflow"), d["id"], with_stepper=False)
        + "</dl></div>"]
    cards: list[str] = []
    files = d.get("files") or []
    known = d.get("id_labels") or {}
    link = _linker(d["id"], files, known)
    w, where = d.get("where"), ""
    wf = d.get("workflow")
    top = workflow_stepper(wf) if wf and wf.get("steps") else ""
    if w and w.get("who"):
        top += (f'<p class="waiting"><span class="chip red">waiting on {esc(w["who"])} '
                f'{visuals.age_badge(w.get("since"), int(datetime.now().timestamp()))}</span> '
                f'<span title="{esc(w["line"])}">{esc(w.get("waits") or "")}</span></p>')
    if w:
        where = (f'<div class="card" data-fold="closed"><h2>Where it stands</h2><p class="where-line">{esc(w["line"])}</p>'
                        + (f'<p class="muted">Case: <a class="drill" href="{esc(w["href"])}">{esc(w["title"])}</a> · '
                           f'<a href="/find?client={quote(w["client"] or "", safe="")}">all {esc(w["client"] or "")} work</a></p>'
                           if w["kind"] == "case" else "") + '</div>')
    if files:
        items = "".join(
            f'<li title="{esc(f["path"])}">{file_link(d["id"], f["path"], f["exists"], Path(f["path"]).name)}'
            f'{"" if f["exists"] else " <span class=where>not on disk</span>"}</li>' for f in files)
        cards.append(f'<div class="card"><h2>Files<span class="count">{len(files)}</span></h2>'
                     f'<ul class="files">{items}</ul></div>')
    if d["result"] is not None:
        # The summary (or an investigation's verdict) first; the rest folds.
        key = "summary" if "summary" in d["result"] else "verdict"
        shown = {k: x for k, x in d["result"].items() if k not in ("follow_ups", key)}
        summ = d["result"].get(key)
        lead = f'<p class="summary">{link(summ) if isinstance(summ, str) else _val(summ, link)}</p>' if summ else ""
        rest = (f'<details><summary class="muted">All result fields</summary>{_val(shown, link)}</details>' if lead
                else _val(shown, link))
        cards.insert(0, f'<div class="card"><h2>Result</h2>{lead}{rest if shown else ""}</div>')
    else:
        cards.insert(0, '<div class="card"><h2>Result</h2><p class="empty">Still open; nothing reported yet.</p></div>')
    if d.get("follow_ups"):
        items = []
        for f in d["follow_ups"]:
            if f["state"] == "tasked":
                how = f'tasked → <a class="drill" href="/board/task/{esc(f["resolved_by"])}">{esc(f["resolved_by"])}</a>'
            elif f["state"] in ("dropped", "deferred"):
                how = f'{esc(f["state"])} (decision {lookup.ref(f["resolved_by"] or "", known.get(f["resolved_by"] or ""))})'
            else:
                how = '<b class="st-failed">open</b>'
            items.append(f'<li><b>{esc(f["who"])}</b>: {link(f["what"])} <span class="muted">— </span>{how}</li>')
        cards.append(f'<div class="card"><h2>Follow-ups</h2><ul class="vals">{"".join(items)}</ul></div>')
    cards.append(f'<div class="card" data-fold="closed"><h2>What was asked</h2>{_val(d["spec"], link)}</div>')
    for i, p in enumerate(d["parks"], 1):
        p = {k: v for k, v in p.items() if k not in ("park_id", "at")}
        cards.append(f'<div class="card" data-fold="closed"><h2>Park {i} of {len(d["parks"])}</h2>{_val(p, link)}</div>')
    if d["decisions"]:
        items = "".join(
            f'<li id="d-{esc(x["id"])}">{lookup.html(x["statement"], known)}'
            + (f' <span class="muted">— {lookup.html(x["because"], known)}</span>' if x["because"] else "")
            + f' <span class="muted">({when(x["created_at"])} · <code>{esc(x["id"])}</code>)</span></li>'
            for x in d["decisions"])
        cards.append(f'<div class="card" data-fold="closed"><h2>Decisions</h2><ul class="vals">{items}</ul></div>')
    if d["children"]:
        items = "".join(
            f'<li><a class="drill" href="/board/task/{esc(c["id"])}">{esc(c["title"])}</a> '
            f'<span class="muted">{esc(c["assigned_to"] or "")} · {esc(c["state"])}</span></li>'
            for c in d["children"])
        cards.append(f'<div class="card"><h2>Follow-up tasks</h2><ul class="vals">{items}</ul></div>')
    h1 = f'{esc(d["title"])}<span class="state st-{esc(d["state"])}">{esc(d["state"])}</span>'
    sub = f'{esc(d["assigned_to"] or "")} · {esc(d["kind"])}{took} · <code>{esc(d["id"])}</code>'
    cards += details
    # The Go form lives in the topbar: direction on the left, the button beside it.
    go = (f'<form class="go" method="post" action="/api/prompt">'
          f'<input type="hidden" name="action" value="go"><input type="hidden" name="task" value="{esc(d["id"])}">'
          f'<input type="hidden" name="back" value="/board/task/{esc(d["id"])}">'
          f'<textarea name="comment" rows="2" maxlength="{store.COMMENT_MAX}" '
          f'placeholder="Tell master. Optional direction, e.g. &quot;split it: schema first&quot; or &quot;hold until Monday&quot;"></textarea>'
          f'<div class="btns"><button class="primary">Go</button>'
          + ('<b class="st-done">Sent. Master picks it up when idle.</b>' if queued else
             '<span class="muted">queued for master; runs when master is idle</span>')
          + _next_link(d, queued) + '</div></form>')
    head = (f'<div class="card" id="stands">{top}</div>' if top else "")
    q = d.get("question")
    if q:
        head += (f'<div class="card go next"><h2>Master asks</h2><p>{lookup.html(q["question"], known)}</p>'
                 f'<div class="btns">{_answer_buttons(q, "/board/task/" + d["id"])}</div>'
                 f'<p class="muted">On <code>{esc(q["ref"])}</code>. A press sends master '
                 f'&quot;Answer on {esc(q["ref"])}: &lt;option&gt;&quot; when it is idle.</p></div>')
    head += _draft_card(d, queued) + _order_card(d) + _checkin_card(d) + _proof_card(d)
    cards.append(where)
    return page("Board", f'{d["assigned_to"] or "Task"}: {d["title"][:60]}', h1, sub, head + "".join(cards),
                actions=go, tail=FILE_JS)


def _proof_card(d: dict[str, Any]) -> str:
    """Proof of done (proof.py): what the run showed, or what is missing. On a
    Run and check it links back to its build; on the build, to its runs."""
    pr = d.get("proof")
    if not pr or pr["state"] == "none":
        return ""
    files = {f["path"]: f for f in d.get("files") or []}
    rt = pr.get("runtime") or {}
    rows = []
    if d.get("proof_of"):
        rows.append(("Build", f'<a href="/board/task/{esc(d["proof_of"])}">{esc(d["proof_of"])}</a>'))
    if pr.get("runs") and not d.get("proof_of"):
        rows.append(("Run and check", " ".join(f'<a href="/board/task/{esc(r)}">{esc(r)}</a>' for r in pr["runs"])))
    for k, lab in (("outcome", "Outcome"), ("code_type", "Code type"), ("how", "How"), ("where", "Where"),
                   ("not_run_why", "Why not run")):
        if rt.get(k):
            rows.append((lab, esc(str(rt[k]))))
    if rt.get("cases"):
        c = rt["cases"]
        rows.append(("Cases", esc(f'{c.get("passed", 0)} of {c.get("ran", 0)} passed, {c.get("failed", 0)} failed')))
    for ev in rt.get("evidence") or []:
        f = files.get(ev["path"])
        rows.append(("Evidence", file_link(pr.get("source") or d["id"], ev["path"],
                                           bool(f["exists"]) if f else Path(ev["path"]).is_file(),
                                           Path(ev["path"]).name) + f' <span class="muted">{esc(ev["what"])}</span>'))
    tone = "done" if pr["ok"] else ("failed" if pr["state"] in ("failed", "not_run", "kept_back") else "open")
    off = "" if pr.get("active") else ' <span class="muted">(proof gate not started: nothing waits on it yet)</span>'
    more = "" if pr["ok"] else ' <a href="/tests#t-' + esc(d.get("proof_of") or d["id"]) + '">to test</a>'
    kv = "".join(f"<dt>{lab}</dt><dd>{v}</dd>" for lab, v in rows)
    return (f'<div class="card" id="proof"><h2>Proof</h2><p><b class="st-{tone}">{esc(pr["label"])}</b>{more}{off}</p>'
            + (f'<dl class="kv">{kv}</dl>' if kv else "") + '</div>')


def _checkin_card(d: dict[str, Any]) -> str:
    """A check-in auto-approval in its veto window: what it rests on and one
    Veto button (checkin_auto.py). Nothing once the window has passed. Before
    that, a build waiting on proof says why it is not auto-approved."""
    a = d.get("checkin_auto")
    pr = d.get("proof")
    if (not a or a["state"] not in ("window", "released")) and pr and pr.get("active") and not pr["ok"]             and not d.get("proof_of") and pr["state"] != "none":
        return (f'<div class="card go next"><h2>Check-in not auto-approved</h2>'
                f'<p>Blocked: {esc(pr["blocked"])}. {esc(pr["label"])}.</p></div>')
    if not a or a["state"] not in ("window", "released") or a.get("checked_in"):
        return ""
    btn = (f'<form method="post" action="/api/checkin-veto" class="act" style="display:inline">'
           f'<input type="hidden" name="task" value="{esc(d["id"])}"><button>Veto</button></form>')
    word = (f'veto by {when(a["veto_by"])}' if a["state"] == "window"
            else "window passed; no check-in task yet")
    return (f'<div class="card go next"><h2>Check-in auto-approved</h2>'
            f'<p>Review <code>{esc(a["review_id"])}</code> approves it, files unchanged, compile clean '
            f'(decision <code>{esc(a["decision_id"])}</code>); {esc(word)}.</p>'
            f'<div class="btns">{btn}<span class="muted">cancels it; the check-in approval comes back to you</span>'
            f'</div></div>')


def _draft_card(d: dict[str, Any], queued: bool) -> str:
    """A finished draft_reply at the top of its page: the envelope, the body
    as it will read, and two ways into Outlook. 'Draft in Outlook' queues
    master to type it into Outlook on the web (autosaved to Drafts, never
    sent); the compose link opens the same envelope in Ben's own browser for
    him to paste the body himself. Nothing here sends mail."""
    from . import outlook
    if d["kind"] != "draft_reply" or not d["result"] or not d["result"].get("done"):
        return ""
    try:
        dr = outlook.draft_from_result(d["id"], d["assigned_to"], d["title"], d["result"])
    except (KeyError, OSError):
        return ""
    files = {f["path"]: f for f in d.get("files") or []}
    f = files.get(dr["body_path"])
    body_link = file_link(d["id"], dr["body_path"], bool(f and f["exists"]), Path(dr["body_path"]).name)
    sent = ('<b class="st-done">Sent. Master drafts it when idle.</b>' if queued
            else '<span class="muted">master types it into Outlook on the web; it lands in Drafts, unsent</span>')
    btns = (_button("draft", "Draft in Outlook", task=d["id"], primary=True) if dr["exists"] else "")
    rev = d.get("review")
    if rev and rev["stage"] != "approved":  # the gate: no Outlook until a dod_review approves it
        btns, sent = "", f'<b class="st-{esc(rev["stage"])}">{esc(store.STAGES[rev["stage"]])}: no Draft in Outlook until a dod_review approves it</b>'
    mark = d.get("outlook_mark")
    state = (store.SENT if mark == store.SENT else "drafted" if mark == "drafted" else "queued" if queued
             else "set_aside" if mark == store.SET_ASIDE
             else "missing" if not dr["exists"] else "review" if rev and rev["stage"] != "approved" else "waiting")
    steps = draft_stepper(state, rev and {**rev})
    return (f'<div class="card go draft"><h2>Draft reply</h2>{steps}{_draft_envelope(dr, body_link)}'
            f'<div class="btns">{btns}{sent}{_compose_link(dr)}</div></div>')


def _draft_envelope(dr: dict[str, Any], body_link: str) -> str:
    """A draft's envelope and the body as it will read. Shared, so the task
    page and the drafts walk can never show the same draft differently."""
    env = {"to": "; ".join(dr["to"]) or "—", "cc": "; ".join(dr["cc"]) or "—", "subject": dr["subject"]}
    if dr["in_reply_to"]:
        env["in reply to"] = dr["in_reply_to"]
    if dr.get("reply_all"):
        env["reply all to"] = " · ".join(x for x in (dr["reply_from"], dr["reply_date"]) if x)
        env["find it with"] = dr["search"]
    kv = "".join(f"<dt>{esc(k)}</dt><dd>{esc(v)}</dd>" for k, v in env.items())
    for a in dr.get("attachments") or []:
        note = "" if a["exists"] else " (not on disk)"
        note += " (over 10 MB: attach by hand)" if a.get("too_big") else ""
        kv += f"<dt>attach</dt><dd>{file_link(dr['task_id'], a['path'], a['exists'], Path(a['path']).name)}{esc(note)}</dd>"
    body = (f'<pre class="draft-body">{esc(dr["body"])}</pre>' if dr["exists"]
            else '<p class="empty">Body file is not on disk; nothing to draft.</p>')
    return f'<dl class="kv">{kv}<dt>body</dt><dd>{body_link}</dd></dl>{body}'


def _compose_link(dr: dict[str, Any]) -> str:
    """The same envelope in Ben's own browser, for him to paste the body.
    For a reply all it is a new message, outside the thread, and says so."""
    note = " (new message, not in the thread)" if dr.get("reply_all") else ""
    return (f'<a class="drill" href="{esc(dr["url"])}" target="_blank" rel="noopener">'
            f'Open compose in my browser{note} →</a>')


def _next_link(d: dict[str, Any], queued: bool) -> str:
    """Where Ben goes after Go: the client's next task that still wants one.
    Bold once this one is sent, so the walk reads Go, next, Go, next."""
    n = d.get("next_for_client")
    if not n:
        return ""
    side = "done" if d.get("state") == "done" else "open"
    label = f'Next {side} for {esc(d["assigned_to"])}: {esc(n["title"][:50])}'
    note = f'<span class="muted">{n["pos"]} of {n["of"]}</span>'
    cls = "drill next-task primary" if queued else "drill next-task"
    return f'<a class="{cls}" href="/board/task/{esc(n["id"])}">{label} →</a> {note}'


def _size(n: int | None) -> str:
    if n is None:
        return "—"
    return f"{n} B" if n < 1024 else f"{n / 1024:.0f} KB" if n < 1024 ** 2 else f"{n / 1024 ** 2:.1f} MB"


def promote_back(back: str, version: Any) -> str:
    """Where Promote lands: /deliverables with the filters the click came from.

    Only the page's own filter keys survive, so the redirect can never point
    anywhere but /deliverables."""
    from urllib.parse import parse_qsl, urlencode
    keep = [(k, v) for k, v in parse_qsl(back.lstrip("?")) if k in ("days", "client", "q", "k") and v]
    return "/deliverables?" + urlencode(keep + [("promoted", str(version))])


def deliverables_page(v: dict[str, Any]) -> str:
    """Files finished tasks produced, by client, each beside what Ben owes on it."""
    from urllib.parse import urlencode
    t, files = v["as_of"], v["files"]
    form = (f'<form class="filter" method="get" action="/deliverables">'
            f'<label>Last <input type="number" name="days" min="1" max="365" value="{v["days"]}"> days</label>'
            f'<label>client <input name="client" value="{esc(v["client"] or "")}" placeholder="all" size="10"></label>'
            f'<label>search <input type="search" id="dl-q" name="q" '
            f'value="{esc(v.get("q") or "")}" placeholder="file, path, task, owed…" autocomplete="off"></label>'
            f'<button>Show</button><span class="muted" id="dl-n"></span></form>')
    sub = ('Read from results on the board: deliverables, data-pull outputs, changed files and '
           'investigation pointers that a person would open. Final files are the promoted copies in each '
           'client&#39;s deliverables folder; everything else is in progress. <i>missing</i> means the result '
           'named it but it is not on disk.')
    if not files:
        return page("Deliverables", "Deliverables", "Deliverables", sub,
                    '<p class="empty">No deliverables in this range.</p>', actions=form + SEEN_BOX)
    final = [d for d in files if d["stage"] == "final"]
    working = [d for d in files if d["stage"] != "final"]
    owed_n = sum(1 for d in working if d["ben"])
    ready = sum(1 for d in working if d["stage"] == "approved" and d["kind"] == "deliverable")
    missing = sum(1 for d in files if not d["exists"])
    fresh = sum(1 for d in working if t - d["completed_at"] <= 86400)
    # Each tile filters the list to what it counts; a second click shows them all again.
    kpi = '<div class="kpis">' + "".join(
        f'<button type="button" class="kpi {cls}{" zero" if not n else ""}" data-k="{k}">'
        f'<span class="n">{n}</span>'
        f'<span class="label">{esc(label)}</span><span class="hint">{esc(hint)}</span></button>'
        for k, label, n, cls, hint in (
            ("working", "In progress", len(working), "k-info", f"last {v['days']} days"),
            ("fresh", "New today", fresh, "k-done", "finished in the last 24h"),
            ("ready", "Ready to promote", ready, "k-you", "a dod_review approved it"),
            ("owed", "Owed to you", owed_n, "k-you", "a result named a step for Ben"),
            ("final", "Final", len(final), "k-done", "promoted to a client deliverables folder"),
            ("missing", "Missing", missing, "k-fail", "named in a result, not on disk"))) + "</div>"

    def flags(d: dict[str, Any]) -> str:
        """The tiles this row counts toward, matching the sums above."""
        if d["stage"] == "final":
            f = ["final"]
        else:
            f = ["working"]
            f += ["fresh"] if t - d["completed_at"] <= 86400 else []
            f += ["ready"] if d["stage"] == "approved" and d["kind"] == "deliverable" else []
            f += ["owed"] if d["ben"] else []
        return " ".join(f + ([] if d["exists"] else ["missing"]))

    def row(d: dict[str, Any]) -> str:
        c = d["client"]
        # The full OneDrive path only on hover (UI review O3).
        name = f'<span class="dlname" title="{esc(d["path"])}">{file_link(d["task_id"], d["path"], d["exists"], d["name"])}</span>'
        if not d["exists"]:
            name += ' <b class="st-failed">missing</b>'
        elif Path(d["path"]).suffix.lower() in INLINE_TYPES:  # also readable right here
            name += (f' <a class="drill muted" href="/deliverables/file?'
                     f'{esc(urlencode({"task": d["task_id"], "path": d["path"]}))}">view</a>')
        stage = store.STAGES[d["stage"]]
        if d["stage"] == "final":
            stage += f' v{d["version"]}'
        elif d["reviews"]:
            stage += f' · {d["reviews"]} review{"s" if d["reviews"] > 1 else ""}'
        line = deliverable_stepper(d)
        name += (f' {line}' if line else f' <span class="state st-{esc(d["stage"])}">{esc(stage)}</span>')
        if d["stage"] == "approved" and d["exists"] and d["kind"] == "deliverable":
            name += (f'<form method="post" action="/api/promote" class="act" style="display:inline">'
                     f'<input type="hidden" name="task" value="{esc(d["task_id"])}">'
                     f'<input type="hidden" name="path" value="{esc(d["path"])}">'
                     f'<input type="hidden" name="back" value="">'
                     f'<button class="primary" title="Copy to {esc(c)}/deliverables as the next version">'
                     f'Promote</button></form>')
        owed = "".join(f'<div class="note">Ben: {esc(w[:220])}</div>' for w in d["ben"])
        if d.get("set_aside"):
            owed += f'<div class="note muted">Set aside: {esc(d["set_aside"]["statement"][:220])}</div>'
        hay = " ".join([d["name"], d["path"], d["title"], d["task_id"], c, stage, *d["ben"]]).lower()
        task = (f'<div class="muted">from task <a class="drill" href="/board/task/{esc(d["task_id"])}">'
                f'{esc(d["title"])}</a></div>')
        return (f'<div class="item bare dl{" owes" if d["ben"] else ""}" data-s="{esc(hay)}" '
                f'data-f="{flags(d)}" '
                f'data-since="{int(d["completed_at"])}" data-age="{_age_bucket(d["completed_at"], t)}">'
                f'<div class="what">{name}{task}</div>'
                f'<div class="age"><span class="size">{_size(d["size"])}</span>{visuals.age_badge(d["completed_at"], t)}</div>'
                f'{owed}</div>')

    def cards(rows: list[dict[str, Any]], suffix: str) -> str:
        groups: dict[str, list[dict[str, Any]]] = {}
        for d in rows:
            groups.setdefault(d["client"], []).append(d)
        out = []
        for c, g in sorted(groups.items(), key=lambda kv: -max(d["completed_at"] for d in kv[1])):
            owe = sum(1 for d in g if d["ben"])
            badge = f' <span class="count owed">{owe} owed</span>' if owe else ""
            out.append(f'<div class="card lane dlc"><h2>{esc(c)}{suffix}<span class="count">{len(g)}</span>{badge}</h2>'
                       f'{"".join(row(d) for d in g)}</div>')
        return "".join(out)

    body = kpi + client_bars(files) + '<p class="empty" id="dl-none" hidden>Nothing matches.</p>'
    if final:
        body += ('<div class="dls"><h2 class="section">Final</h2><p class="muted">In each client&#39;s '
                 '<code>deliverables</code> folder: what the client may see. Only Promote puts a file here.</p>'
                 + cards(final, " · final") + '</div>')
    body += ('<div class="dls"><h2 class="section">In progress</h2><p class="muted">Working files. A '
             '<code>deliverable</code> task goes to a <code>dod_review</code>; once one approves it, Promote '
             'copies it out.</p>'
             + (cards(working, "") or '<p class="empty">Nothing in progress in this range.</p>') + '</div>')
    return page("Deliverables", f"Deliverables ({len(files)})", "Deliverables", sub,
                body, actions=form + SEEN_BOX, tail=DELIVERABLES_JS + FILE_JS)


def client_bars(files: list[dict[str, Any]]) -> str:
    """One small stacked bar per client: in progress / ready to promote /
    final (UI review O3), on one scale so clients compare."""
    per: dict[str, list[int]] = {}
    for d in files:
        n = per.setdefault(d["client"], [0, 0, 0])
        if d["stage"] == "final":
            n[2] += 1
        elif d["stage"] == "approved" and d["kind"] == "deliverable":
            n[1] += 1
        else:
            n[0] += 1
    if not per:
        return ""
    top = max(sum(n) for n in per.values())
    rows = "".join(
        f'<div class="cbar"><span class="cname">{esc(c)}</span>'
        f'{visuals.bar([(n[0], "b-prog", "in progress"), (n[1], "b-ready", "ready to promote"), (n[2], "b-final", "final")], top)}'
        f'<span class="muted">{sum(n)}</span></div>'
        for c, n in sorted(per.items(), key=lambda kv: (-sum(kv[1]), kv[0])))
    legend = ('<div class="muted cleg"><i class="b-prog"></i> in progress <i class="b-ready"></i> ready to promote '
              '<i class="b-final"></i> final</div>')
    return (f'<style>.cbars .cbar {{ display:grid; grid-template-columns:110px 1fr 32px; gap:8px; align-items:center; '
            f'margin:3px 0; }} .cbars .cname {{ overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }} '
            f'.cleg i {{ display:inline-block; width:10px; height:10px; border-radius:2px; vertical-align:-1px; }}</style>'
            f'<div class="card cbars"><h2>By client</h2>{rows}{legend}</div>')


def drafts_page(v: dict[str, Any]) -> str:
    """Every reply an agent wrote, as one walk down the page.

    The board shows a draft as one more thing needing Ben; here it is the
    email itself, in the order he works them, with the next one a click away.
    Unworked first, the longest-waiting client first; drafted ones stay below as the record of
    what already went to Outlook. Nothing on this page sends mail.
    """
    t, rows = v["as_of"], v["drafts"]
    form = (f'<form class="filter" method="get" action="/drafts">'
            f'<label>Last <input type="number" name="days" min="1" max="365" value="{v["days"]}"> days</label>'
            f'<label>client <input name="client" value="{esc(v["client"] or "")}" placeholder="all" size="10"></label>'
            f'<button>Show</button></form>')
    sub = ('One card per finished <code>draft_reply</code>. <b>Draft in Outlook</b> queues master to type it '
           'into Outlook on the web, where it autosaves to Drafts; the compose link opens the same envelope '
           'in your own browser. Neither sends.')
    if not rows:
        return page("Drafts", "Drafts", "Email drafts", sub,
                    f'<p class="empty">No drafts in the last {v["days"]} days.</p>',
                    actions=form + SEEN_BOX)
    done_states = store.DRAFT_DONE  # nothing owed: in Drafts, held, dropped or superseded, or Ben sent his own
    todo = [d for d in rows if d["state"] not in done_states]
    counts = {k: sum(1 for d in rows if d["state"] == k)
              for k in ("waiting", "review", "queued", "missing", "drafted", "set_aside", "sent")}
    # Three tiles always (UI review O2); the rest show only while they count
    # something. Each filters the cards to what it counts; a second click
    # shows them all again.
    tiles = [("waiting", "To go", counts["waiting"], "k-you", "written, not yet in Drafts", True),
             ("late", "Late", v.get("late", 0), "k-fail", "client waiting over 24h, not yet in Drafts", True),
             ("drafted", "In Drafts", counts["drafted"], "k-done", "already typed into Outlook", True),
             ("review", "Awaiting review", counts["review"], "k-info", "a dod_review must approve it first", False),
             ("queued", "Queued", counts["queued"], "k-run", "master drafts it when idle", False),
             ("set_aside", "Set aside", counts["set_aside"], "k-alt", "held, dropped or superseded by a decision", False),
             ("sent", "Sent by you", counts["sent"], "k-done", "you replied on the thread yourself", False),
             ("missing", "Body missing", counts["missing"], "k-fail", "the file the result named is gone", False)]
    kpi = '<div class="kpis">' + "".join(
        f'<button type="button" class="kpi {cls}{" zero" if not n else ""}" data-k="{k}">'
        f'<span class="n">{n}</span>'
        f'<span class="label">{esc(label)}</span><span class="hint">{esc(hint)}</span></button>'
        for k, label, n, cls, hint, always in tiles if always or n) + "</div>"
    badge = {"waiting": '<b class="st-open">to go through</b>',
             "queued": '<b class="st-waiting">queued for master</b>',
             "missing": '<b class="st-failed">body missing</b>',
             "review": '<b class="st-review">{}</b>',
             "drafted": '<b class="st-done">in Drafts</b>',
             "set_aside": '<b class="st-waiting">set aside</b>',
             "sent": '<b class="st-done">sent by you</b>'}
    cards = []
    for d in rows:
        i = todo.index(d) if d["state"] not in done_states else None
        pos = (f'<span class="count">{i + 1} of {len(todo)}</span>' if i is not None else "")
        nxt = (f'<a class="drill next-task" href="#d-{esc(todo[i + 1]["task_id"])}">Next draft →</a>'
               if i is not None and i + 1 < len(todo)
               else '<span class="muted">last one</span>' if i is not None else "")
        # A draft already in Drafts keeps its button, so a reply Ben edited and
        # lost can be retyped -- but never as the primary one, since pressing it
        # twice leaves two drafts in the folder.
        btns = (_button("draft", "Draft again" if d["drafted"] else "Draft in Outlook",
                        task=d["task_id"], primary=d["state"] == "waiting")
                if d["exists"] and d["state"] not in ("queued", "review", "sent") else "")
        body_link = file_link(d["task_id"], d["body_path"], d["exists"], Path(d["body_path"]).name)
        why = f'<div class="note">{esc(d["summary"][:300])}</div>' if d["summary"] else ""
        why = _order_chips(d) + why
        if d["blocks"]:  # nothing sees Outlook: Ben says when it went
            btns += _dep_form("clear", "", d["task_id"], "Mark sent", "/drafts")
        owed = "".join(f'<div class="note">Ben: {esc(w[:220])}</div>' for w in d["ben"])
        when_sent = (f'you sent your own reply {_age(d["sent"]["at"], t)} · ' if d.get("sent")
                     else f'drafted {_age(d["drafted"]["at"], t)} · ' if d["drafted"] else "")
        # How long the client has waited is what orders the walk, so it leads.
        wait = _age(d["client_since"], t).removesuffix(" ago")
        late = '<b class="st-failed">late</b> · ' if d.get("late") else ""
        # Filed by the client session on Ben's own ask, not from a task master wrote.
        late += ('<span class="muted" title="Ben asked the client session directly; filed with coord_file_draft">'
                 'Ben direct</span> · ' if d.get("from") == "ben-direct" else "")
        waited = ("" if d["drafted"] else
                  f'<span class="order first" title="since the email it answers">client waiting {wait}</span> · '
                  if d["client_since_from"] == "email" else
                  f'<span class="order first" title="since the work on it began; the result has no reply_date">'
                  f'open {wait}</span> · ')
        line = (f'<div class="muted">{draft_stepper(d["state"], d["review"], compact=True) or badge[d["state"]].format(esc(d["review"]["label"]) if d["review"] else "")} · {late}{waited}{when_sent}written '
                f'{visuals.age_badge(d["completed_at"], t)} · <a class="drill" href="/board/task/{esc(d["task_id"])}">'
                f'{esc(d["title"][:60])}</a></div>')
        # Collapsed: subject, client and how long the client has waited, the
        # red tick at 24h (UI review O2). Envelope, body and notes on expand.
        head = (f'<summary><span class="dsubj">{esc(d["subject"][:90])}</span>'
                f'<span class="dclient">{esc(d["client"])}</span>'
                f'{"" if d["drafted"] else wait_bar(d["client_since"], t, d["client_since_from"])}{pos}</summary>')
        first = i == 0
        cards.append(f'<details class="card lane draft" id="d-{esc(d["task_id"])}" '
                     f'data-f="{esc(d["state"])}{" late" if d.get("late") else ""}" '
                     f'data-since="{int(d["completed_at"])}" data-age="{_age_bucket(d["completed_at"], t)}"'
                     f'{" open" if first else ""}>'
                     f'{head}<div class="dbody">{line}{why}{owed}{_draft_envelope(d, body_link)}'
                     f'<div class="btns">{btns}{_compose_link(d)}{nxt}</div></div></details>')
    lead = (f'<p class="sub">Start at the top: <a class="drill" href="#d-{esc(todo[0]["task_id"])}">'
            f'{esc(todo[0]["client"])}: {esc(todo[0]["subject"][:70])} →</a></p>' if todo
            else '<p class="clear">Every draft in range is in Outlook Drafts.</p>')
    none = '<p class="empty" id="dr-none" hidden>Nothing matches.</p>'
    return page("Drafts", f'{"(" + str(len(todo)) + ") " if todo else ""}Drafts', "Email drafts", sub,
                f'{DRAFTS_CSS}{kpi}{lead}{none}{"".join(cards)}', actions=form + SEEN_BOX, tail=DRAFTS_JS)


# A KPI tile narrows the walk to the drafts it counts; a second click, or
# Clients, shows them all. Kept in ?k= so a filtered view can be bookmarked.
DRAFTS_JS = """<script>
(() => { const cards = [...document.querySelectorAll(".card.draft[data-f]")],
    tiles = [...document.querySelectorAll(".kpi[data-k]")], none = document.getElementById("dr-none");
  if (!tiles.length) return;
  let k = "";
  try { k = new URL(location.href).searchParams.get("k") || ""; } catch (e) {}
  const run = () => {
    let shown = 0;
    cards.forEach(c => { const hit = !k || c.dataset.f.split(" ").includes(k); c.hidden = !hit; shown += hit; });
    tiles.forEach(t => t.classList.toggle("selected", t.dataset.k === k));
    none.hidden = shown > 0;
    try { const u = new URL(location.href);
      k ? u.searchParams.set("k", k) : u.searchParams.delete("k");
      history.replaceState(null, "", u); } catch (e) {} };
  tiles.forEach(t => t.addEventListener("click", () => { k = k === t.dataset.k ? "" : t.dataset.k; run(); }));
  // Next draft opens the card it jumps to.
  const open = () => { const c = location.hash && document.getElementById(location.hash.slice(1));
    if (c && c.tagName === "DETAILS") c.open = true; };
  window.addEventListener("hashchange", open); open();
  run(); })();
</script>"""
WAIT_SCALE = 72 * 3600  # a full wait bar: three days; the tick sits at 24h
DRAFTS_CSS = """<style>
details.draft > summary { display:flex; gap:10px; align-items:center; cursor:pointer; list-style:none; }
details.draft > summary::-webkit-details-marker { display:none; }
details.draft .dsubj { flex:1; min-width:0; font-weight:600; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
details.draft .dclient { color:var(--ink2); font-size:13px; white-space:nowrap; }
details.draft .dbody { margin-top:8px; }
.wbar { position:relative; display:inline-block; width:120px; height:8px; border-radius:999px; background:var(--grid); flex:none; }
.wbar > i { position:absolute; left:0; top:0; bottom:0; border-radius:999px; background:var(--s4); }
.wbar.late > i { background:var(--critical); }
.wbar > b.tick { position:absolute; top:-3px; bottom:-3px; width:2px; background:var(--critical); }
.wtext { font-size:12px; color:var(--ink2); white-space:nowrap; font-variant-numeric:tabular-nums; }
</style>"""


def wait_bar(since: int, t: int, since_from: str = "email") -> str:
    """How long the client has waited, as a bar with a red tick at 24h
    (UI review O2). Full width is three days; anything longer pins at full."""
    gap = max(t - since, 0)
    pct = min(gap / WAIT_SCALE, 1) * 100
    late = gap > 86400
    what = "since the email it answers" if since_from == "email" else "since the work on it began"
    return (f'<span class="wbar{" late" if late else ""}" title="client waiting {visuals.span(gap)} ({what})">'
            f'<i style="width:{pct:.1f}%"></i><b class="tick" style="left:{100 * 86400 / WAIT_SCALE:.2f}%"></b></span>'
            f'<span class="wtext">{visuals.span(gap)}</span>')


QUEUE_JS = """<script>
document.querySelectorAll('input.all').forEach(b => b.addEventListener('change', () =>
  document.querySelectorAll('input[data-client="' + b.dataset.client + '"]').forEach(x => x.checked = b.checked)));
// Send to agent is off while a ticked item's client has no agent session.
const noAgent = () => document.querySelectorAll('button[value="agent"]').forEach(btn =>
  btn.disabled = !!document.querySelector('input[name="id"][data-noagent]:checked'));
// The batch bar shows only once something is ticked or an answer typed.
const batch = () => { const bar = document.getElementById('batch'); if (!bar) return;
  const n = document.querySelectorAll('input[name="id"]:checked').length;
  const typed = [...document.querySelectorAll('textarea[name^="a."]')].some(x => x.value.trim());
  bar.hidden = !(n || typed); const c = document.getElementById('ticked'); if (c) c.textContent = n + ' ticked'; };
document.addEventListener('change', () => { noAgent(); batch(); }); document.addEventListener('input', batch);
noAgent(); batch();
</script>"""
QUEUE_CSS = """<style>
ul.queue li { padding:4px 0; border-bottom:1px solid var(--grid); }
ul.queue details > summary { display:flex; gap:8px; align-items:center; cursor:pointer; list-style:none; }
ul.queue details > summary::-webkit-details-marker { display:none; }
ul.queue .what { flex:1; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
ul.queue .kind { width:18px; text-align:center; color:var(--ink2); }
ul.queue .detail { margin:6px 0 4px 52px; }
#batch { position:sticky; bottom:0; z-index:10; background:var(--surface); border:1px solid var(--border);
  border-radius:8px; padding:8px 12px; box-shadow:0 -4px 16px rgba(0,0,0,.12); }
#batch[hidden] { display:none; }
</style>"""
ROUTE_WORDS = {"agent": "agent work", "reply": "a reply an agent drafts", "ben": "sent by you"}
KIND_ICON = {"reply": ("✉", "a reply an agent drafts"), "agent": ("⚙", "looks like agent work")}


def _age_label(since: int, t: int) -> str:
    from .queue import AGE_EDGES, AGE_LABELS
    return AGE_LABELS[sum(1 for e in AGE_EDGES if t - since > e)]


def queue_page(v: dict[str, Any], done: str = "", fleet: list[dict[str, Any]] | None = None,
               client: str | None = None, age: str | None = None) -> str:
    """Every loose end only Ben can settle, on one page, cleared in batches.

    An age histogram on top (a bar filters by `age`), client chips, then one
    line per item with its detail on expand (UI review Q). Tick items and
    press one action for all of them: Send to agent hands each to its task's
    client (master tasks it on the minder's next pass), Defer and Drop are
    recorded here in Ben's name, and Send answers takes whatever he typed
    under each item to master as one prompt. Below, what routing moved off
    his queue this week, so nothing leaves it unseen. `fleet` is unused
    (client chips replaced the cards) and kept for callers.
    """
    from . import lookup
    from .queue import AGE_LABELS
    known = v.get("id_labels") or {}
    t = v["as_of"]
    sub = (f'{v["total"]} open, grouped by client, the longest-waiting client first. Tick, then act on all '
           'ticked at once. Typed answers go to master in one prompt; nothing here mails a client.')
    flash = f'<p class="clear">{esc(done)}</p>' if done else ""

    def href(c: str | None = client, a: str | None = age) -> str:
        qs = "&".join(f"{k}={quote(x, safe='')}" for k, x in (("client", c), ("age", a)) if x)
        return "/queue" + ("?" + qs if qs else "")
    ages = [0] * len(AGE_LABELS)
    for g in v["groups"]:
        for d in g["items"]:
            if not client or g["client"] == client:
                ages[AGE_LABELS.index(_age_label(d["created_at"], t))] += 1
    hist = visuals.histogram([(lab, n, href(a=None if lab == age else lab), f"h{k}")
                              for k, (lab, n) in enumerate(zip(AGE_LABELS, ages))], current=age or "")
    chips = visuals.chips([(g["client"], len(g["items"]), href(c=None if g["client"] == client else g["client"]))
                           for g in v["groups"]], current=client, more_after=6)
    top = (f'<div class="card" id="ages"><h2>Waiting on you <span class="count">{v["total"]}</span>'
           + (f' <a class="age" href="/queue">clear filter</a>' if client or age else "")
           + f'</h2>{hist}{chips}</div>')
    groups = []
    for g in v["groups"]:
        if client and g["client"] != client:
            continue
        c = g["client"]
        rows = []
        for d in g["items"]:
            if age and _age_label(d["created_at"], t) != age:
                continue
            icon, tip = KIND_ICON.get(d["route"] or "", ("?", "a question only you can settle"))
            hint = (f' <span class="order" title="routing would send this to {esc(c)}">looks like '
                    f'{esc(ROUTE_WORDS[d["route"]])}</span>' if d["route"] else "")
            asked = (' <b class="st-waiting">presented</b>' if d["presented"] else "") + due_chip(d, t)
            noagent = "" if d.get("agent_ok", True) else " data-noagent=\"1\""
            src = (_task_link(d["task_id"], d["title"][:60]) if d["task_id"]
                   else "Ben item" + ("" if d.get("agent_ok", True) else " · not wired, Send to agent off"))
            first = d["what"].strip().splitlines()[0] if d["what"].strip() else ""
            if d["task_id"] and d["what"].startswith("Untested:"):  # proof.py: the row on /tests
                src += f' · <a href="/tests#t-{esc(d["task_id"])}">to test</a>'
            rows.append(
                f'<li data-since="{int(d["created_at"])}"><details><summary>'
                f'<input type="checkbox" name="id" value="{esc(d["id"])}" data-client="{esc(c)}"{noagent}>'
                f'{visuals.age_badge(d["created_at"], t)}<span class="kind" title="{esc(tip)}">{icon}</span>'
                f'<span class="what" title="{esc(d["what"])}">{esc(first)}</span>{asked}</summary>'
                f'<div class="detail">{lookup.html(d["what"], known)}{hint}<div class="muted">{src}</div>'
                f'<textarea name="a.{esc(d["id"])}" rows="1" maxlength="1000" placeholder="answer (optional)">'
                f'</textarea></div></details></li>')
        if rows:
            groups.append(
                f'<div class="card lane"><h2>{esc(c)} <span class="count">{len(rows)}</span> '
                f'<label class="muted"><input type="checkbox" class="all" data-client="{esc(c)}"> all</label></h2>'
                f'<ul class="queue">{"".join(rows)}</ul></div>')
    acts = ('<div class="btns sticky" id="batch" hidden><span class="age" id="ticked"></span>'
            '<button name="action" value="answer" class="primary">Send answers</button>'
            '<button name="action" value="agent">Send to agent</button>'
            '<button name="action" value="defer">Defer</button>'
            '<select name="return_on" title="when a deferred item comes back to your queue">'
            '<option value="">back in 1 week</option><option value="tomorrow">back tomorrow</option>'
            '<option value="3d">back in 3 business days</option><option value="2w">back in 2 weeks</option>'
            '<option value="1m">back in a month</option></select>'
            '<input type="date" name="return_date" title="or pick the day it comes back">'
            '<button name="action" value="drop">Drop (done or moot)</button>'
            '<input name="note" maxlength="300" placeholder="note for the batch (optional)" size="40"></div>')
    body = (f'<form method="post" action="/api/queue">{"".join(groups)}{acts}</form>' if groups
            else '<p class="clear">Nothing waits on you.</p>')
    dfr = [d for d in v.get("deferred", []) if not client or d.get("client") == client]
    if dfr:
        body += ('<div class="card lane" id="deferred" data-fold="closed"><h2>Deferred, coming back '
                 f'<span class="count">{len(dfr)}</span></h2><ul>' + "".join(
                     f'<li>{return_chip(d)} {esc(d.get("client") or "unassigned")} · '
                     f'<span title="{esc(d["what"])}">{esc(d["what"][:120])}</span> '
                     f'<span class="muted">{_task_link(d["task_id"]) if d["task_id"] else "Ben item"}</span></li>'
                     for d in dfr) + '</ul></div>')
    if v["moved"]:
        body += ('<div class="card lane" data-fold="closed"><h2>Sent to agents this week '
                 f'<span class="count">{len(v["moved"])}</span></h2><ul>' + "".join(
                     f'<li>{visuals.age_badge(m["created_at"], t)} {esc(m["client"])} · '
                     f'{esc(ROUTE_WORDS.get(m["why"], m["why"]))} · {esc(m["state"])} · '
                     f'<span title="{esc(m["what"])}">{esc(m["what"][:120])}</span> <span class="muted">'
                     f'{_task_link(m["task_id"]) if m["task_id"] else "Ben item"}</span></li>'
                     for m in v["moved"]) + '</ul></div>')
    return page("Queue", f'({v["total"]}) Queue' if v["total"] else "Queue", "Your queue", sub,
                QUEUE_CSS + top + flash + body, tail=QUEUE_JS)


COMMITMENT_STATES = ("live", "open", "slipped", "done", "dropped", "all")


def commitments_page(rows: list[dict[str, Any]], clients: list[str], client: str | None = None,
                     state: str = "live", done: str = "", t: int | None = None) -> str:
    """Ben's promises: open and slipped first, each by due date, with Done,
    Drop and Re-date applied in his name (each records a decision first)."""
    t = t or int(datetime.now().timestamp())
    live = [c for c in rows if c["state"] in ("open", "slipped")]
    late = sum(1 for c in live if c["due_at"] and c["due_at"] < t)
    sub = (f'{len(live)} open, {late} overdue. Done, Drop and Re-date record a decision in your name; nothing '
           'here contacts anyone.')
    filt = ('<form method="get" action="/commitments" class="btns">'
            '<select name="client"><option value="">all clients</option>'
            + "".join(f'<option{" selected" if c == client else ""}>{esc(c)}</option>' for c in clients)
            + '</select><select name="state">'
            + "".join(f'<option{" selected" if x == state else ""}>{x}</option>' for x in COMMITMENT_STATES)
            + '</select><button>Filter</button></form>')
    flash = f'<p class="clear">{esc(done)}</p>' if done else ""
    items = []
    for c in rows:
        live_row = c["state"] in ("open", "slipped")
        # One badge says how late (or how soon); "slipped" and "overdue" said
        # the same again (UI review O5). The state shows only once it is closed.
        chip = (visuals.due_badge(c["due_at"], t, c["due_basis"] == "inferred") if c["due_at"]
                else '<span class="muted">no date</span>')
        if not live_row:
            chip = f'<span class="state st-{esc(c["state"])}">{esc(c["state"])}</span>'
        what = (f'<a class="drill" href="/board/task/{esc(c["task_id"])}">{esc(c["what"])}</a>' if c["task_id"]
                else esc(c["what"]))
        tip = " · ".join(x for x in (
            c["source"] or "", c["due_text"] and f'said "{c["due_text"]}"',
            c["due_history"] and f're-dated {len(c["due_history"])}x',
            "" if c["task_id"] or c["follow_up_id"] else "nothing linked") if x)
        btns = ""
        if live_row:
            btns = ('<form method="post" action="/api/commitment" class="btns cmact">'
                    f'<input type="hidden" name="id" value="{esc(c["id"])}">'
                    '<button name="action" value="done" class="primary">Done</button>'
                    '<input name="due" size="14" maxlength="60" placeholder="Friday / 2026-11-20">'
                    '<button name="action" value="redate">Re-date</button>'
                    '<button name="action" value="drop">Drop</button>'
                    '<input name="note" size="18" maxlength="200" placeholder="note (optional)"></form>')
        items.append(
            f'<li class="cm" data-since="{int(c["created_at"])}" title="{esc(tip)}">'
            f'<span class="cmwho"><b>{esc(c["client"])}</b> · {esc(c["to_who"])}</span>'
            f'<span class="cmwhat">{what}</span>{chip}{btns}</li>')
    body = (f'{date_strip(rows, t)}<div class="card lane"><ul class="queue cms">{"".join(items)}</ul></div>'
            if items else '<p class="clear">No commitments here.</p>')
    return page("Commitments", f"({late}) Commitments" if late else "Commitments", "Commitments", sub,
                COMMITMENTS_CSS + flash + body, actions=filt)


COMMITMENTS_CSS = """<style>
ul.cms li.cm { display:flex; flex-wrap:wrap; gap:8px; align-items:center; }
ul.cms .cmwho { white-space:nowrap; } ul.cms .cmwhat { flex:1; min-width:12ch; }
ul.cms form.cmact { margin:0; gap:4px; }
svg.dstrip { width:100%; height:64px; display:block; }
svg.dstrip line.axis { stroke:var(--axis); } svg.dstrip line.today { stroke:var(--ink); stroke-dasharray:3 2; }
svg.dstrip text { font-size:10px; fill:var(--ink2); }
svg.dstrip circle { fill:var(--s1); stroke:var(--surface); stroke-width:1.5; }
svg.dstrip circle.late { fill:var(--critical); } svg.dstrip circle.closed { fill:var(--muted); }
</style>"""


def date_strip(rows: list[dict[str, Any]], t: int, w: int = 640, h: int = 64) -> str:
    """One dot per dated promise along a time line, a "today" line, past-due
    open ones red (UI review O5). Dots on the same day stack upward."""
    dated = [c for c in rows if c["due_at"]]
    if not dated:
        return ""
    lo = min(min(c["due_at"] for c in dated), t) - 86400
    hi = max(max(c["due_at"] for c in dated), t) + 86400
    pad, axis_y = 12, h - 18
    x = lambda ts: pad + (ts - lo) / (hi - lo) * (w - 2 * pad)
    out = [f'<line class="axis" x1="{pad}" x2="{w - pad}" y1="{axis_y}" y2="{axis_y}"/>',
           f'<line class="today" x1="{x(t):.1f}" x2="{x(t):.1f}" y1="4" y2="{axis_y + 4}"/>',
           f'<text x="{x(t):.1f}" y="{h - 4}" text-anchor="middle">today</text>']
    stack: dict[int, int] = {}
    for c in sorted(dated, key=lambda c: c["due_at"]):
        live = c["state"] in ("open", "slipped")
        cls = "late" if live and c["due_at"] < t else "" if live else "closed"
        cx = x(c["due_at"])
        k = int(cx // 8)
        n = stack[k] = stack.get(k, -1) + 1
        when_ = datetime.fromtimestamp(c["due_at"]).strftime("%a %m-%d")
        out.append(f'<circle class="{cls}" cx="{cx:.1f}" cy="{axis_y - 6 - 10 * n}" r="5">'
                   f'<title>{esc(c["to_who"] + ": " + c["what"] + f" (due {when_}, " + c["state"] + ")")}</title></circle>')
    for ts in (lo + 86400, hi - 86400):
        if abs(x(ts) - x(t)) > 40:
            out.append(f'<text x="{x(ts):.1f}" y="{h - 4}" text-anchor="middle">'
                       f'{datetime.fromtimestamp(ts).strftime("%m-%d")}</text>')
    return (f'<div class="card"><svg class="dstrip" viewBox="0 0 {w} {h}" role="img" '
            f'aria-label="promises by due date">{"".join(out)}</svg></div>')


def intents_page(v: dict[str, Any]) -> str:
    """Every email the hourly triage reviewed, what it did with it, and what Ben owes."""
    t, rows = v["as_of"], v["emails"]
    form = (f'<form class="filter" method="get" action="/intents">'
            f'<label>Last <input type="number" name="days" min="1" max="90" value="{v["days"]}"> days</label>'
            f'<label>client <input name="client" value="{esc(v["client"] or "")}" placeholder="all" size="10"></label>'
            f'<label>search <input type="search" id="in-q" value="{esc(v.get("q") or "")}" '
            f'placeholder="sender, client, subject…" autocomplete="off"></label>'
            f'<label><input type="checkbox" id="in-owed"{" checked" if v.get("owed") else ""}> only what I owe</label>'
            f'<button>Show</button><span class="muted" id="in-n"></span></form>')
    owed = sum(1 for d in rows if d["owed"])
    tasked = sum(1 for d in rows if d["action"] == "converted")
    dismissed = sum(1 for d in rows if d["action"] == "dismissed")
    noted = sum(1 for d in rows if d["action"] == "noted")
    open_intents = sum(1 for d in rows if d["action"] == "intent")
    sub = (f'{len(rows)} emails reviewed · {tasked} turned into tasks · {dismissed} dismissed · '
           f'{noted} noted only · <b>{owed} with a follow-up for you</b>. Follow-up is an open loose end '
           f'addressed to you on the email\'s tasks, or a reply the triage flagged as yours; the page cannot '
           f'see whether you have since replied.')
    if not rows:
        return page("Intents", "Intents", "Intents", sub, '<p class="empty">No emails in this range.</p>',
                    actions=form + SEEN_BOX)
    # Each tile filters the list to what it counts; Reviewed shows them all again.
    kpi = '<div class="kpis">' + "".join(
        f'<button type="button" class="kpi {cls}{" zero" if not n else ""}" data-k="{k}">'
        f'<span class="n">{n}</span>'
        f'<span class="label">{esc(label)}</span><span class="hint">{esc(hint)}</span></button>'
        for k, label, n, cls, hint in (
            ("", "Reviewed", len(rows), "k-info", f"emails, last {v['days']} days"),
            ("intent", "Open intents", open_intents, "k-wait", "on the board, not yet tasked"),
            ("converted", "Tasked", tasked, "k-done", "turned into board tasks"),
            ("dismissed", "Dismissed", dismissed, "k-plain", "triage saw nothing to do"),
            ("owed", "Owed to you", owed, "k-you", "a reply or a ruling is yours"))) + "</div>"
    items = []
    for d in rows:
        if d["action"] == "converted":
            act = "Tasked → " + ", ".join(
                f'<a class="drill" href="/board/task/{esc(k["id"])}">{esc(k["title"])}</a> '
                f'<span class="state st-{esc(k["state"])}">{esc(k["state"])}</span>' for k in d["tasks"])
        elif d["action"] == "dismissed":
            act = f'Dismissed<span class="muted"> · {esc((d["note"] or "")[:300])}</span>'
        elif d["action"] == "intent":
            act = f'Intent <code>{esc(d["intent_id"])}</code>'
        else:
            act = '<span class="muted">Noted, no task</span>'
        fu = "".join(f'<div class="note">Ben: {esc(w[:240])}</div>' for w in d["owed"])
        fu += _intent_go(d, v)
        hay = " ".join([d["sender"], d["client"], d["summary"], d["note"] or "", *d["owed"],
                        *(k["title"] for k in d["tasks"])]).lower()
        items.append(f'<div class="item em{" owes" if d["owed"] else ""}" data-s="{esc(hay)}" '
                     f'data-a="{esc(d["action"])}" '
                     f'data-since="{int(d["at"])}" data-age="{_age_bucket(d["at"], t)}">'
                     f'<div class="client">{esc(d["client"])}</div>'
                     f'<div class="what"><b>{esc(d["sender"])}</b> <span class="muted">{esc(d["received"] or "")}</span>'
                     f'<div>{esc(d["summary"])}</div><div class="act">{act}</div></div>'
                     f'<div class="age">{_age(d["at"], t)}</div>{fu}</div>')
    badge = f' <span class="count owed">{owed} owed</span>' if owed else ""
    table = (f'<div class="card lane"><h2>Emails<span class="count" id="in-c">{len(rows)}</span>'
             f'{badge}</h2>{"".join(items)}</div>')
    skipped = ""
    if v["skipped"]:
        n = sum(s["n"] for s in v["skipped"])
        li = "".join(f'<li><span class="muted">{esc(s["day"])} {esc(s["run"])}</span> · {s["n"]} · '
                     f'{esc(s["what"][:300])}</li>' for s in v["skipped"])
        skipped = (f'<details class="card"><summary><b>Skipped as automated</b> '
                   f'<span class="count">{n}</span></summary><ul>{li}</ul></details>')
    none = '<p class="empty" id="in-none" hidden>Nothing matches.</p>'
    return page("Intents", f"Intents ({owed} owed)", "Intents", sub, f'{kpi}{none}{table}{skipped}',
                actions=form + SEEN_BOX, tail=INTENTS_JS)


def _intent_go(d: dict[str, Any], v: dict[str, Any]) -> str:
    """Go for one email on /intents: Ben decided it needs following up. An
    open intent goes to master as it is, a dismissed one is reopened, a noted
    email becomes an intent first. A tasked one has no Go here: its tasks do."""
    from urllib.parse import urlencode
    if d["action"] == "converted":
        return ""
    back = "/intents?" + urlencode({"days": v["days"], "client": v["client"] or ""})
    iid = d.get("intent_id")
    if iid and v.get("queued") == iid:
        return '<div class="note"><b class="st-done">Sent. Master picks it up when idle.</b></div>'
    if iid:
        ident = f'<input type="hidden" name="intent" value="{esc(iid)}">'
    else:
        ident = "".join(f'<input type="hidden" name="{k}" value="{esc(d.get(k) or "")}">'
                        for k in ("client", "sender", "summary", "received"))
    hint = (' <span class="muted">reopens it</span>' if d["action"] == "dismissed" else
            ' <span class="muted">makes it an intent</span>' if d["action"] == "noted" else "")
    return (f'<form class="go" method="post" action="/api/prompt"><input type="hidden" name="action" value="intent">'
            f'{ident}<input type="hidden" name="back" value="{esc(back)}">'
            f'<input name="comment" maxlength="{store.COMMENT_MAX}" placeholder="Tell master what it needs, optional">'
            f'<button class="primary">Go</button>{hint}</form>')


# Live filter, as on Deliverables, plus the "only what I owe" toggle.
INTENTS_JS = """<script>
(() => { const q = document.getElementById("in-q"), o = document.getElementById("in-owed"),
    n = document.getElementById("in-n"), c = document.getElementById("in-c"),
    none = document.getElementById("in-none"), rows = [...document.querySelectorAll(".em")],
    tiles = [...document.querySelectorAll(".kpi[data-k]")];
  if (!q) return;
  // k: the action a tile narrowed to ("" = all). Owed to you is the checkbox.
  let k = "";
  try { k = new URL(location.href).searchParams.get("k") || ""; } catch (e) {}
  const run = () => {
    const words = q.value.toLowerCase().split(/\\s+/).filter(Boolean);
    let shown = 0;
    rows.forEach(r => { const hit = (!o.checked || r.classList.contains("owes")) &&
      (!k || r.dataset.a === k) &&
      words.every(w => r.dataset.s.includes(w)); r.hidden = !hit; shown += hit; });
    tiles.forEach(t => t.classList.toggle("selected", t.dataset.k === "owed" ? o.checked
      : t.dataset.k === k && (k || !o.checked)));
    if (c) c.textContent = shown;
    n.textContent = shown === rows.length ? "" : shown + " of " + rows.length;
    none.hidden = shown > 0;
    try { const u = new URL(location.href);
      k ? u.searchParams.set("k", k) : u.searchParams.delete("k");
      history.replaceState(null, "", u); } catch (e) {}
  };
  tiles.forEach(t => t.addEventListener("click", () => {
    const want = t.dataset.k;
    if (want === "owed") { o.checked = !o.checked; }
    else if (!want) { k = ""; o.checked = false; }
    else { k = k === want ? "" : want; }
    run(); }));
  q.addEventListener("input", run); o.addEventListener("change", run); run();
})();
</script>"""

# Live filter: every word typed must appear in the row's file, path, task,
# client or what Ben owes; a KPI tile narrows to the rows it counts. Kept in
# ?q= and ?k= so a filtered view can be bookmarked.
DELIVERABLES_JS = """<script>
(() => { const q = document.getElementById("dl-q"), n = document.getElementById("dl-n"),
    none = document.getElementById("dl-none"), rows = [...document.querySelectorAll(".dl")],
    tiles = [...document.querySelectorAll(".kpi[data-k]")];
  if (!q) return;
  q.form.addEventListener("submit", () => { if (!q.value.trim()) q.disabled = true; });
  let k = "";
  try { k = new URL(location.href).searchParams.get("k") || ""; } catch (e) {}
  const run = () => {
    const words = q.value.toLowerCase().split(/\\s+/).filter(Boolean);
    let shown = 0;
    rows.forEach(r => { const hit = (!k || r.dataset.f.split(" ").includes(k)) &&
      words.every(w => r.dataset.s.includes(w)); r.hidden = !hit; shown += hit; });
    document.querySelectorAll(".card.dlc").forEach(c => {
      const m = c.querySelectorAll(".dl:not([hidden])").length;
      c.hidden = !m; c.querySelector("h2 .count").textContent = m;
      const o = c.querySelector("h2 .owed"), w = c.querySelectorAll(".owes:not([hidden])").length;
      if (o) { o.textContent = w + " owed"; o.hidden = !w; } });
    document.querySelectorAll(".dls").forEach(s => {
      s.hidden = !!(k || words.length) && !s.querySelector(".card.dlc:not([hidden])"); });
    tiles.forEach(t => t.classList.toggle("selected", t.dataset.k === k));
    const narrowed = words.length || k;
    n.textContent = narrowed ? shown + " of " + rows.length : "";
    none.hidden = !(narrowed && !shown);
    try { const u = new URL(location.href);
      words.length ? u.searchParams.set("q", q.value.trim()) : u.searchParams.delete("q");
      k ? u.searchParams.set("k", k) : u.searchParams.delete("k");
      history.replaceState(null, "", u); } catch (e) {} };
  tiles.forEach(t => t.addEventListener("click", () => { k = k === t.dataset.k ? "" : t.dataset.k; run(); }));
  // Promote comes back to this view, filters and all, not to a bare list.
  document.querySelectorAll('form[action$="promote"] input[name="back"]').forEach(b => b.form.addEventListener("submit", () => { b.value = location.search; }));
  q.addEventListener("input", run); run(); })();
</script>"""


# What the browser is told a deliverable is. Anything else downloads.
INLINE_TYPES = {".md": "text/plain; charset=utf-8", ".txt": "text/plain; charset=utf-8",
                ".csv": "text/plain; charset=utf-8", ".pdf": "application/pdf",
                ".html": "text/html; charset=utf-8", ".htm": "text/html; charset=utf-8"}


def _h(minutes: float) -> str:
    q = hours.quarter_hours(minutes)
    return f"{q:.2f}" if q else '<span class="muted">·</span>'


def hours_csv(rows: list[dict[str, Any]]) -> str:
    """Unrounded minutes plus rounded hours, one line per day/client/task."""
    import csv
    import io
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["day", "client", "task_id", "title", "pipeline_task_id", "agent_min", "operator_min",
                "meeting_min", "total_min", "hours", "estimated"])
    for r in rows:
        w.writerow([r["day"], r["client"], r["task_id"], r["title"], r["pipeline_task_id"] or "",
                    f"{r['agent_min']:.1f}", f"{r['operator_min']:.1f}", f"{r['meeting_min']:.1f}",
                    f"{r['total_min']:.1f}",
                    f"{hours.quarter_hours(r['total_min']):.2f}", "yes" if r["estimated"] else ""])
    return buf.getvalue()


def hours_page(rows: list[dict[str, Any]], start: str, end: str, client: str | None,
               push: dict[str, Any], today=None, unclassified: list[dict[str, Any]] | None = None,
               choices: list[str] | None = None) -> str:
    """Day x client grid, then each client's tasks. A draft for the operator."""
    from datetime import date, timedelta
    from urllib.parse import urlencode
    qs = urlencode({k: v for k, v in (("start", start), ("end", end), ("client", client)) if v})
    range_qs = urlencode({"start": start, "end": end})
    # Every day in range, empty ones too, so a gap reads as a gap. Stops at
    # today: the rest of the billing period has nothing to show yet.
    lo, hi = hours.parse_day(start), min(hours.parse_day(end), today or date.today())
    days = sorted({(lo + timedelta(n)).isoformat() for n in range((hi - lo).days + 1)}
                  | {r["day"] for r in rows})
    clients = sorted({r["client"] for r in rows})
    grid: dict[tuple[str, str], float] = {}
    for r in rows:
        grid[(r["day"], r["client"])] = grid.get((r["day"], r["client"]), 0.0) + r["total_min"]
    form = (f'<form class="filter" method="get" action="/hours">'
            f'<label>From <input type="date" name="start" value="{esc(start)}"></label>'
            f'<label>to <input type="date" name="end" value="{esc(end)}"></label>'
            f'<label>client <input name="client" value="{esc(client or "")}" placeholder="all" size="10"></label>'
            f'<button>Show</button><a class="btn" href="/hours.csv?{esc(qs)}">CSV</a></form>')
    caveat = ('Draft, not a bill. Agent time is measured from transcripts (gaps between a '
              f"client's requests, each capped at {hours.IDLE_GAP // 60} min) and is not Ben's time; "
              'operator time is what <code>coord_log_time</code> recorded; meeting time is your Outlook '
              'calendar (busy and tentative, overlaps shared), which shows invitations, not attendance. '
              '<i>Internal</i> is Logan-only meetings and is never pushed. Sessions outside client folders '
              '(master, Posey) are excluded. <i>est</i> marks tasks from before pickup events were recorded, '
              'timed from creation to close. Hours round to 0.25 on this page only.')
    title = f"Hours, {start} to {end}"
    if not rows:
        return page("Hours", "Hours", title, caveat, '<p class="empty">No client activity in this range.</p>',
                    actions=form)
    # One tile per client with its hours in range, then the total; a click narrows the page.
    tiles = []
    for c in clients:
        mins = sum(grid.get((d, c), 0.0) for d in days)
        n_tasks = len({r["task_id"] for r in rows if r["client"] == c and r["task_id"] not in (hours.UNASSIGNED, meetings.MEETINGS)})
        n_days = sum(1 for d in days if grid.get((d, c), 0.0))
        href = f"/hours?{range_qs}" if client == c else f"/hours?{range_qs}&client={quote(c)}"
        tiles.append(f'<a class="kpi k-hours{" selected" if client == c else ""}" href="{esc(href)}">'
                     f'<span class="n">{_h(mins)}</span><span class="label">{esc(c)}</span>'
                     f'<span class="hint">{n_tasks} task{"" if n_tasks == 1 else "s"} · {n_days} day{"" if n_days == 1 else "s"}</span></a>')
    tiles.append(f'<a class="kpi k-all" href="/hours?{range_qs}"><span class="n">{_h(sum(grid.values()))}</span>'
                 f'<span class="label">All clients</span><span class="hint">{len(clients)} client{"" if len(clients) == 1 else "s"} '
                 f'· {len(days)} day{"" if len(days) == 1 else "s"}</span></a>')
    kpi = f'<div class="kpis">{"".join(tiles)}</div>'
    head = "".join(f'<th class="n">{esc(c)}</th>' for c in clients)
    lines = []
    for d in days:
        cells = "".join(f'<td class="n">{_h(grid.get((d, c), 0.0))}</td>' for c in clients)
        tot = sum(grid.get((d, c), 0.0) for c in clients)
        wd = hours.parse_day(d).strftime("%a")
        lines.append(f'<tr><td><span class="muted">{wd}</span> {esc(d)}</td>{cells}<td class="n"><b>{_h(tot)}</b></td></tr>')
    col = "".join(f'<td class="n"><b>{_h(sum(grid.get((d, c), 0.0) for d in days))}</b></td>' for c in clients)
    lines.append(f'<tr><td><b>Total</b></td>{col}<td class="n"><b>{_h(sum(grid.values()))}</b></td></tr>')
    table = (f'<div class="card"><h2>Hours by day</h2><div class="wrap"><table><tr><th>Day</th>{head}'
             f'<th class="n">All</th></tr>{"".join(lines)}</table></div></div>')
    per = []
    for c in clients:
        acc: dict[str, dict[str, Any]] = {}
        for r in rows:
            if r["client"] != c:
                continue
            a = acc.setdefault(r["task_id"], {**r, "agent_min": 0.0, "operator_min": 0.0, "meeting_min": 0.0,
                                              "total_min": 0.0, "days": 0})
            for f in ("agent_min", "operator_min", "meeting_min", "total_min"):
                a[f] += r[f]
            a["days"] += 1
            a["estimated"] = a["estimated"] or r["estimated"]
        trs = []
        for tid, a in sorted(acc.items(), key=lambda kv: -kv[1]["total_min"]):
            name = ('<span class="muted">meetings (Outlook)</span>' if tid == meetings.MEETINGS else
                    f'<a class="drill" href="/board/task/{esc(tid)}">{esc(a["title"] or tid)}</a>'
                    if tid != hours.UNASSIGNED else '<span class="muted">unassigned (no task open)</span>')
            est = ' <span class="muted">est</span>' if a["estimated"] else ""
            trs.append(f'<tr><td>{name}{est}</td><td>{esc(a["pipeline_task_id"] or "—")}</td>'
                       f'<td class="n">{a["days"]}</td><td class="n">{_h(a["agent_min"])}</td>'
                       f'<td class="n">{_h(a["operator_min"])}</td><td class="n">{_h(a["meeting_min"])}</td>'
                       f'<td class="n"><b>{_h(a["total_min"])}</b></td></tr>')
        tot = _h(sum(a["total_min"] for a in acc.values()))
        per.append(f'<details class="card"><summary><b>{esc(c)}</b> · {tot}h</summary><div class="wrap"><table>'
                   f'<tr><th>Task</th><th>Pipeline</th><th class="n">Days</th><th class="n">Agent</th>'
                   f'<th class="n">Operator</th><th class="n">Meetings</th><th class="n">Total</th></tr>{"".join(trs)}</table></div></details>')
    pushed = (f'<div class="card"><h2>SharePoint push</h2><p class="muted">{esc(push["note"])} · '
              f'{len(push["payload"])} pipeline item-day(s) would be sent; rows with no pipeline item are left '
              f'out until linked with <code>coord_set_pipeline_task</code>.</p></div>')
    loose = ""
    if unclassified:
        # Same choices coord_assign_meeting takes: a client key, Internal, or skip.
        opts = "".join(f'<option value="{esc(c)}">{esc(c)}</option>'
                       for c in dict.fromkeys([*(choices or hours.CLIENTS), meetings.INTERNAL])) + '<option value="skip">Skip</option>'
        back = f"/hours?{qs}" if qs else "/hours"

        # One form for the whole table: rows left at "client…" stay unclassified.
        def pick(i, u):
            return (f'<input type="hidden" name="subject.{i}" value="{esc(u["subject"])}">'
                    f'<select name="client.{i}"><option value="">client…</option>{opts}</select>')
        trs = "".join(f'<tr><td>{esc(u["subject"])}</td><td class="muted">{esc(u["organizer"] or "")}</td>'
                      f'<td class="n">{u["n"]}</td><td class="n">{_h(u["m"])}</td><td>{pick(i, u)}</td></tr>'
                      for i, u in enumerate(unclassified))
        loose = (f'<div class="card"><h2>Unclassified meetings</h2><p class="muted">Not counted yet. Pick the '
                 f'client each belongs to (or skip), then Classify once; the subjects are remembered for later '
                 f'pulls too.</p><form method="post" action="/api/meeting/assign">'
                 f'<input type="hidden" name="back" value="{esc(back)}">'
                 f'<div class="wrap"><table><tr><th>Subject</th><th>Organizer</th><th class="n">Times</th>'
                 f'<th class="n">Hours</th><th>Client</th></tr>{trs}</table></div>'
                 f'<p><button>Classify</button></p></form></div>')
    return page("Hours", "Hours", title, caveat, f'{kpi}{loose}{table}{"".join(per)}{pushed}', actions=form)


def _th(h: float) -> str:
    return f"{h:g}" if h else '<span class="muted">·</span>'


def team_time_page(data: dict[str, Any], period: str | None) -> str:
    """Ben's team's GTK hours for one period: charge code x person, then each
    person's rows by day. Read-only; the data comes from /team-time/import."""
    from . import team_time
    known = team_time.periods(data)
    sub = ('Read-only copy of GlobalToolkit timesheets, posted by the pull script in Ben&rsquo;s GTK tab. '
           'Each pull replaces its period. Nothing here writes to GTK.')
    if not known:
        return page("Team Time", "Team Time", "Team Time", sub,
                    '<p class="empty">No periods imported yet. Run gtk-pull.js in the GTK tab.</p>')
    period = period if period in known else known[0]
    e = data["periods"][period]
    opts = "".join(f'<option{" selected" if k == period else ""}>{esc(k)}</option>' for k in known)
    form = (f'<form class="filter" method="get" action="/team-time"><label>Period ending '
            f'<select name="period" onchange="this.form.submit()">{opts}</select></label>'
            f'<button>Show</button><a class="btn" href="/team-time.csv?period={quote(period)}">CSV</a></form>')
    people = e["people"]
    codes = sorted({r["charge_code"] for p in people for r in p["rows"]})
    grid = {(r_code, p["name"]): sum(r["total"] for r in p["rows"] if r["charge_code"] == r_code)
            for p in people for r_code in codes}
    head = "".join(f'<th class="n">{esc(p["name"])}</th>' for p in people)
    lines = []
    for c in codes:
        cells = "".join(f'<td class="n">{_th(grid[(c, p["name"])])}</td>' for p in people)
        lines.append(f'<tr><td>{esc(c)}</td>{cells}<td class="n"><b>{_th(sum(grid[(c, p["name"])] for p in people))}</b></td></tr>')
    tot = {p["name"]: sum(r["total"] for r in p["rows"]) for p in people}
    col = "".join(f'<td class="n" data-person="{esc(p["name"])}"><b>{tot[p["name"]]:g}</b></td>' for p in people)
    lines.append(f'<tr><td><b>Total</b></td>{col}<td class="n"><b>{sum(tot.values()):g}</b></td></tr>')
    gtk = "".join(f'<td class="n">{p["total"]:g}' + (' <span class="muted">≠</span>' if abs(p["total"] - tot[p["name"]]) > 0.001 else "")
                  + '</td>' for p in people)
    lines.append(f'<tr><td class="muted">GTK sheet total</td>{gtk}<td></td></tr>')
    status = "".join(f'<td class="n muted">{esc(p["status"] or "no sheet")}</td>' for p in people)
    lines.append(f'<tr><td class="muted">Status</td>{status}<td></td></tr>')
    table = (f'<div class="card"><h2>Hours by charge code</h2><div class="wrap"><table><tr><th>Charge code</th>{head}'
             f'<th class="n">All</th></tr>{"".join(lines)}</table></div></div>')
    days = [d for d in e["days"] if any(d in r["hours"] for p in people for r in p["rows"])]
    per = []
    for p in people:
        if not p["rows"]:
            per.append(f'<details class="card"><summary><b>{esc(p["name"])}</b> · 0h</summary>'
                       f'<p class="empty">No timesheet for this period.</p></details>')
            continue
        dh = "".join(f'<th class="n">{esc(d)}</th>' for d in days)
        trs = "".join(f'<tr><td>{esc(r["charge_code"])}</td><td>{esc(r["phase"])}</td><td>{esc(r["description"])}</td>'
                      + "".join(f'<td class="n">{_th(r["hours"].get(d, 0))}</td>' for d in days)
                      + f'<td class="n">{_th(r["ppa"])}</td><td class="n"><b>{r["total"]:g}</b></td></tr>'
                      for r in p["rows"])
        per.append(f'<details class="card"><summary><b>{esc(p["name"])}</b> · {tot[p["name"]]:g}h'
                   f' <span class="muted">{esc(p["status"] or "")}</span></summary><div class="wrap"><table>'
                   f'<tr><th>Charge code</th><th>Phase</th><th>Description</th>{dh}<th class="n">PPA</th>'
                   f'<th class="n">Total</th></tr>{trs}</table></div></details>')
    pulled = e.get("pulled_at") or e.get("imported_at") or "unknown"
    sub += f' Last pulled {esc(pulled)} (imported {esc(e.get("imported_at", ""))}).'
    return page("Team Time", "Team Time", f"Team Time, period ending {period}", sub,
                f'{table}{"".join(per)}', actions=form)


def billing_period(today=None):
    """Billing runs in half-months: the 1st to the 15th, the 16th to month end."""
    import calendar
    from datetime import date
    today = today or date.today()
    if today.day <= 15:
        return today.replace(day=1), today.replace(day=15)
    return today.replace(day=16), today.replace(day=calendar.monthrange(today.year, today.month)[1])


def hours_range(q: dict[str, list[str]]) -> tuple[str, str, str | None]:
    """start/end/client from a query string; default is the current billing period."""
    p_start, p_end = billing_period()
    start = (q.get("start") or [""])[0] or p_start.isoformat()
    end = (q.get("end") or [""])[0] or p_end.isoformat()
    client = (q.get("client") or [""])[0].strip() or None
    return start, end, client
