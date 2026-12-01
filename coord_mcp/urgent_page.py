"""/urgent: every open high-priority task, and those that failed lately,
grouped by where it stands (priority.listing). One tile and one bar segment
per stage; a chip per client filters the page.

Kept out of report.py, which imports this lazily from its request handler.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

from . import priority, visuals
from .report import esc, page

# Stage key -> bar class from visuals.CSS, so the bar and the tiles agree.
TONE = {"failed": "b-over", "parked": "b-park", "waiting": "b-queue", "sent": "b-ready", "running": "b-run"}

URGENT_CSS = """<style>
.urg-top { display:grid; grid-template-columns:repeat(auto-fit, minmax(140px, 1fr)); gap:12px; margin-bottom:12px; }
.urg-top .tile { text-decoration:none; color:inherit; border-top:4px solid var(--tone); }
.urg-top .tile.zero { opacity:.55; }
.urg-top .tile .value { font-variant-numeric:tabular-nums; }
.urg-top .tile .delta { color:var(--muted); }
.urg-bar .sbar { height:14px; margin:4px 0 6px; }
.urg-legend { display:flex; flex-wrap:wrap; gap:4px 14px; font-size:12px; color:var(--ink2); margin-bottom:10px; }
.urg-legend i { display:inline-block; width:10px; height:10px; border-radius:3px; margin-right:5px; vertical-align:-1px; }
.card.stage { border-left:5px solid var(--tone); }
.card.stage h2 .count { color:var(--muted); font-weight:400; margin-left:6px; }
ul.urows { list-style:none; margin:0; padding:0; }
ul.urows li { display:flex; gap:10px; align-items:center; padding:6px 0; border-bottom:1px solid var(--grid); font-size:13.5px; }
ul.urows li:last-child { border-bottom:0; }
ul.urows .who { flex:none; width:92px; color:var(--ink2); white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
ul.urows .who.none { color:var(--critical); font-weight:600; }
ul.urows .what { flex:1 1 0; min-width:0; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; color:inherit; }
ul.urows .kind { flex:none; font-size:12px; color:var(--muted); }
.urg-clear { font-size:15px; color:var(--good); font-weight:600; padding:18px 0; }
form.filter { display:flex; gap:6px; align-items:center; margin:0; font-size:13px; }
form.filter select { font:inherit; font-size:13px; padding:4px 6px; border-radius:6px; border:1px solid var(--axis);
  background:var(--surface); color:var(--ink); }
</style>"""

TONE_VAR = {"b-over": "var(--critical)", "b-park": "var(--serious)", "b-queue": "var(--s4)",
            "b-ready": "var(--s3)", "b-run": "var(--s1)"}


def href(level: str = "high", client: str | None = None) -> str:
    q = {k: v for k, v in (("level", level if level != "high" else None), ("client", client)) if v}
    return "/urgent" + (f"?{urlencode(q)}" if q else "")


def _row(d: dict[str, Any], t: int) -> str:
    who = d["client"] or "unassigned"
    return (f'<li><span class="who{" none" if not d["client"] else ""}">{esc(who)}</span>'
            f'<a class="what drill" href="/board/task/{esc(d["task_id"])}" title="{esc(d["title"])}">{esc(d["title"])}</a>'
            f'<span class="kind">{esc(d["kind"])}</span>{visuals.age_badge(d["since"], t)}</li>')


def urgent_page(v: dict[str, Any]) -> str:
    """`v` is priority.listing(conn, level, client)."""
    t, level, client = v["now"], v["level"], v["client"]
    rows, counts = v["rows"], v["counts"]
    word = "Urgent" if level == "high" else f"{level.capitalize()} priority"

    tiles = "".join(
        f'<a class="tile{" zero" if not counts[k] else ""}" href="#{k}" style="--tone:{TONE_VAR[TONE[k]]}">'
        f'<div class="label">{esc(lab)}</div><div class="value">{counts[k]}</div>'
        f'<div class="delta">{esc(what)}</div></a>'
        for k, lab, what in priority.STAGES)
    bar = visuals.bar([(counts[k], TONE[k], lab.lower()) for k, lab, _ in priority.STAGES])
    legend = "".join(f'<span><i class="{TONE[k]}"></i>{esc(lab)} {counts[k]}</span>'
                     for k, lab, _ in priority.STAGES if counts[k])
    items = [(c, n, href(level, c)) for c, n in sorted(v["clients"].items(), key=lambda kv: (-kv[1], kv[0]))]
    if client:
        items.insert(0, ("All clients", sum(v["clients"].values()), href(level)))
    top = (f'<div class="urg-top">{tiles}</div>'
           f'<div class="urg-bar">{bar}</div><div class="urg-legend">{legend}</div>'
           + (visuals.chips(items, current=client) if items else ""))

    cards = [top]
    if not rows:
        cards.append(f'<div class="card"><p class="urg-clear">No {esc(level)}-priority tasks open'
                     f'{" for " + esc(client) if client else ""}.</p></div>')
    for k, lab, what in priority.STAGES:
        mine = [d for d in rows if d["stage"] == k]
        if not mine:
            continue
        cards.append(f'<div class="card stage" id="{k}" style="--tone:{TONE_VAR[TONE[k]]}">'
                     f'<h2>{esc(lab)}<span class="count">{len(mine)}</span></h2>'
                     f'<p class="muted">{esc(what.capitalize())}. Oldest first; the badge is time in this stage.</p>'
                     f'<ul class="urows">{"".join(_row(d, t) for d in mine)}</ul></div>')

    opts = "".join(f'<option value="{lv}"{" selected" if lv == level else ""}>{lv}</option>' for lv in priority.LEVELS)
    keep = f'<input type="hidden" name="client" value="{esc(client)}">' if client else ""
    actions = (f'<form class="filter" method="get" action="/urgent">{keep}<label>Priority '
               f'<select name="level" onchange="this.form.submit()">{opts}</select></label>'
               f'<noscript><button>Show</button></noscript></form>')
    sub = (f"Open tasks whose priority (their own, else their chain's) is {esc(level)}, plus those that failed in "
           f"the last {v['failed_days']} days. High means Ben said urgent, a client waits, or it is an estimate. "
           f"Same list: <code>python -m coord_mcp.priority list</code>.")
    h1 = word + (f" · {esc(client)}" if client else "")
    return page("Urgent", word + " tasks", h1, sub, URGENT_CSS + "".join(cards), actions=actions, refresh=60)
