"""/tests: one list of code to test by hand (proof.to_test; Ben, 2026-12-07).

One row per build that no session could run, or that is still not proven:
what to test, why it was not run, how it must be shown, its age, and Ben's
buttons. Each row's anchor is t-<build id>; his "Untested:" queue item links
there. Kept out of report.py, which imports this lazily.
"""

from __future__ import annotations

from typing import Any

from .report import esc, page

BUTTONS = (("untested_ok", "Check in untested"), ("testing", "I'll test it"), ("kept_back", "Hold"))


def _button(build: str, key: str, label: str, primary: bool = False) -> str:
    return (f'<form method="post" action="/api/proof" class="act" style="display:inline">'
            f'<input type="hidden" name="task" value="{esc(build)}"><input type="hidden" name="call" value="{key}">'
            f'<button{" class=primary" if primary else ""}>{esc(label)}</button></form>')


def _row(r: dict[str, Any]) -> str:
    b = r["id"]
    plan = r["plan"] or {}
    what = []
    if plan.get("cases"):
        c = plan["cases"]
        what.append(f'{c.get("ran", 0)} case(s) in the last run, {c.get("passed", 0)} passed')
    if plan.get("files"):
        what.append("test plan: " + ", ".join(esc(f["path"].replace("\\", "/").rsplit("/", 1)[-1])
                                              for f in plan["files"]))
    elif plan.get("task"):
        what.append(f'test plan in <a href="/board/task/{esc(plan["task"])}">{esc(plan["task"])}</a>')
    else:
        what.append("the handoff's test plan (not found on the board)")
    btns = "".join(_button(b, k, lab, primary=(k == "untested_ok")) for k, lab in BUTTONS)
    if r["state"] == "testing":
        btns += _button(b, "passed_by_hand", "Passed by hand", primary=True)
    item = f' · queue item <code>{esc(r["item"])}</code>' if r.get("item") else ""
    return (f'<div class="card" id="t-{esc(b)}"><h2>{esc(r["client"])}: '
            f'<a href="/board/task/{esc(b)}">{esc(r["title"][:80])}</a>'
            f' <span class="age">{max(0, r["age"] // 86400)}d</span></h2>'
            f'<dl class="kv"><dt>Where it stands</dt><dd>{esc(r["label"])}{item}</dd>'
            f'<dt>What to test</dt><dd>{"; ".join(what)}</dd>'
            + (f'<dt>Why not run</dt><dd>{esc(r["why"])}</dd>' if r["why"] else "")
            + f'<dt>Show it by</dt><dd>{esc(r["show"])}</dd></dl>'
            f'<div class="btns">{btns}</div></div>')


def tests_page(rows: list[dict[str, Any]], active: bool, flash: str | None = None) -> str:
    sub = ("Client code is done when it has been run and shown, not on a clean compile. "
           "Each build here has no passed run yet. Your call: check it in untested, test it yourself, or hold it.")
    head = f'<div class="card"><p class="st-failed">{esc(flash)}</p></div>' if flash else ""
    if not active:
        head += ('<div class="card"><p class="muted">The proof gate has not started '
                 '(python -m coord_mcp.gate start-proof &lt;decision&gt;). Nothing waits on these yet.</p></div>')
    body = "".join(_row(r) for r in rows) or '<div class="card"><p class="muted">Nothing to test by hand.</p></div>'
    return page("To test", "To test", f"To test by hand ({len(rows)})", sub, head + body)
