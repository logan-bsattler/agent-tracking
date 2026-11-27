"""Small visual pieces every dashboard page shares (UI review 2026-11-27):
age and late badges, stacked bars, a sparkline, a histogram, count chips.

Plain HTML and inline SVG strings. Colours come from report.CSS's
variables, so dark mode follows. Self-contained (no report import), so
report.py and the page modules can all use it.
"""
from __future__ import annotations

import html
from datetime import datetime
from typing import Any, Iterable
from urllib.parse import quote

DAY = 86400


def esc(s: Any) -> str:
    return html.escape("" if s is None else str(s), quote=True)


def span(sec: float) -> str:
    """16m, 2h, 17d: the one way an age reads."""
    m = max(int(sec), 0) // 60
    return f"{m}m" if m < 60 else f"{m // 60}h" if m < 48 * 60 else f"{m // 1440}d"


def age_tone(sec: float) -> str:
    """The age colour scale: under a day, one to three days, over three."""
    return "a-fresh" if sec < DAY else "a-day" if sec <= 3 * DAY else "a-old"


def age_badge(since: int | None, t: int, title: str = "") -> str:
    """One badge for an age, coloured by how old it is. The exact time is in
    the tooltip."""
    if not since:
        return ""
    tip = title or datetime.fromtimestamp(since).strftime("since %a %m-%d %H:%M")
    return (f'<span class="ab {age_tone(t - since)}" data-since="{int(since)}" '
            f'title="{esc(tip)}">{span(t - since)}</span>')


def due_badge(due: int | None, t: int, inferred: bool = False) -> str:
    """'17d late' or 'due 2d': one badge for a due date, the date itself in
    the tooltip. Replaces "overdue Tue 11-10 17:00 · inferred"."""
    if not due:
        return ""
    late = due < t
    when = datetime.fromtimestamp(due).strftime("%a %m-%d %H:%M")
    tip = ("was due " if late else "due ") + when + (" (inferred: nobody stated a date)" if inferred else "")
    word = f"{span(t - due)} late" if late else f"due {span(due - t)}"
    return (f'<span class="ab {"a-late" if late else "a-due"}{" inferred" if inferred else ""}" '
            f'data-due="{int(due)}" title="{esc(tip)}">{esc(word)}</span>')


def bar(parts: Iterable[tuple[float, str, str]], scale: float | None = None, title: str = "") -> str:
    """A stacked bar: a flex row of <i style="width:N%">, one per (n, css
    class, label). `scale` is the value a full-width bar stands for (the
    largest row, so bars compare across rows); the sum when None."""
    parts = [(n, c, lab) for n, c, lab in parts if n]
    total = sum(n for n, _, _ in parts)
    scale = scale or total
    if not scale:
        return '<span class="sbar empty"></span>'
    segs = "".join(f'<i class="{esc(c)}" style="width:{100 * n / scale:.2f}%" title="{esc(f"{n:g} {lab}")}"></i>'
                   for n, c, lab in parts)
    tip = title or " · ".join(f"{n:g} {lab}" for n, _, lab in parts)
    return f'<span class="sbar" title="{esc(tip)}">{segs}</span>'


def sparkline(series: list[tuple[str, list[float]]], w: int = 320, h: int = 56) -> str:
    """One <polyline> per (css class, values), all on one y scale. The values
    are evenly spaced in x."""
    vmax = max((v for _, vals in series for v in vals), default=0) or 1
    lines = []
    for cls, vals in series:
        if not vals:
            continue
        step = w / max(len(vals) - 1, 1)
        pts = " ".join(f"{i * step:.1f},{h - 3 - (v / vmax) * (h - 6):.1f}" for i, v in enumerate(vals))
        lines.append(f'<polyline class="{esc(cls)}" points="{pts}"/>')
    return (f'<svg class="spark" viewBox="0 0 {w} {h}" preserveAspectRatio="none" role="img" '
            f'aria-label="trend">{"".join(lines)}</svg>')


def histogram(buckets: list[tuple[str, int, str, str]], w: int = 320, h: int = 64, current: str = "") -> str:
    """Bars of (label, count, href, css class), each a link that filters.
    The bucket whose label is `current` is outlined."""
    n = len(buckets) or 1
    vmax = max((b[1] for b in buckets), default=0) or 1
    bw = w / n
    out = []
    for i, (label, count, href, cls) in enumerate(buckets):
        bh = max((count / vmax) * (h - 18), 1 if count else 0)
        x = i * bw + 4
        sel = " sel" if label == current else ""
        out.append(f'<a href="{esc(href)}"><title>{esc(f"{label}: {count}")}</title>'
                   f'<rect class="{esc(cls)}{sel}" x="{x:.1f}" y="{h - 14 - bh:.1f}" width="{bw - 8:.1f}" height="{bh:.1f}" rx="3"/>'
                   f'<text x="{x + (bw - 8) / 2:.1f}" y="{h - 2}" text-anchor="middle">{esc(label)}</text></a>')
    return f'<svg class="hist" viewBox="0 0 {w} {h}" role="img" aria-label="ages">{"".join(out)}</svg>'


def chips(items: Iterable[tuple[str, int, str]], current: str | None = None, more_after: int = 0) -> str:
    """Client chips with counts: (label, count, href). Past `more_after`
    (0 = never) the rest fold behind '+N'."""
    items = list(items)
    def one(label: str, count: int, href: str) -> str:
        sel = " sel" if label == current else ""
        return f'<a class="chip{sel}" href="{esc(href)}">{esc(label)} <b>{count}</b></a>'
    if more_after and len(items) > more_after:
        head, rest = items[:more_after], items[more_after:]
        return (f'<div class="chips">{"".join(one(*i) for i in head)}'
                f'<details class="more-chips"><summary class="chip">+{len(rest)}</summary>'
                f'{"".join(one(*i) for i in rest)}</details></div>')
    return f'<div class="chips">{"".join(one(*i) for i in items)}</div>'


def client_href(base: str, client: str) -> str:
    return f"{base}?client={quote(client, safe='')}"


def dot(state: str, title: str = "") -> str:
    """A session-state dot: running (green), parked (amber), else idle (grey)."""
    return f'<i class="sdot sd-{esc(state)}" title="{esc(title or state)}"></i>'


CSS = """
.ab { display:inline-block; font-size:11.5px; font-weight:600; line-height:1.5; padding:0 6px; border-radius:999px;
  font-variant-numeric:tabular-nums; white-space:nowrap; vertical-align:1px;
  background:color-mix(in srgb, var(--ab) 14%, transparent); color:var(--ab); }
.ab.a-fresh { --ab:var(--good); } .ab.a-day { --ab:var(--s4); } .ab.a-old, .ab.a-late { --ab:var(--critical); }
.ab.a-due { --ab:var(--serious); } .ab.inferred { border:1px dashed currentColor; }
.sbar { display:flex; height:10px; border-radius:999px; overflow:hidden; background:var(--grid); min-width:40px; }
.sbar.empty { opacity:.5; }
.sbar i { display:block; height:100%; }
.sbar i + i { box-shadow:inset 1px 0 0 var(--surface); }
.b-you { background:var(--critical); } .b-park { background:var(--serious); } .b-queue { background:var(--s4); }
.b-run { background:var(--s1); } .b-done { background:var(--good); } .b-ben { background:var(--s5); }
.b-master { background:var(--s4); } .b-agent { background:var(--s1); } .b-over { background:var(--critical); }
.b-final { background:var(--good); } .b-ready { background:var(--s3); } .b-prog { background:var(--s1); }
.b-muted { background:var(--axis); }
.spark { width:100%; height:56px; display:block; } .spark polyline { fill:none; stroke-width:2; vector-effect:non-scaling-stroke; }
.spark .l-done { stroke:var(--good); } .spark .l-made { stroke:var(--s1); stroke-dasharray:4 3; }
.hist { width:100%; max-width:420px; height:72px; display:block; }
.hist rect { fill:var(--axis); } .hist rect.h0 { fill:var(--good); } .hist rect.h1 { fill:var(--s4); }
.hist rect.h2 { fill:var(--serious); } .hist rect.h3, .hist rect.h4 { fill:var(--critical); }
.hist rect.sel { stroke:var(--ink); stroke-width:2; } .hist text { font-size:10px; fill:var(--ink2); }
.hist a:hover rect { opacity:.8; }
.chips { display:flex; flex-wrap:wrap; gap:6px; align-items:center; margin:8px 0 12px; }
.chip { display:inline-flex; gap:6px; align-items:center; padding:3px 10px; border-radius:999px; font-size:13px;
  background:var(--surface); border:1px solid var(--border); color:var(--ink); text-decoration:none; cursor:pointer; }
.chip b { font-variant-numeric:tabular-nums; } .chip.sel { background:var(--ink); color:var(--page); }
.chip.red { border-color:var(--critical); color:var(--critical); }
.more-chips { display:contents; } .more-chips > summary { list-style:none; } .more-chips > summary::-webkit-details-marker { display:none; }
.sdot { display:inline-block; width:8px; height:8px; border-radius:50%; background:var(--muted); flex:none; }
.sdot.sd-running { background:var(--good); } .sdot.sd-parked, .sdot.sd-stalled { background:var(--s4); }
.sdot.sd-failed { background:var(--critical); }
"""
