"""The usage report page: limits, spend per day and model, sessions. Re-exported by report."""

from __future__ import annotations

import html
from datetime import datetime
from typing import Any
from . import usage
from . import report as _report


# Fixed slot per model family. Color follows the entity, never its rank.
MODEL_SLOTS = [("sonnet", 1), ("opus", 2), ("fable", 3), ("haiku", 4)]
SLOT_NAMES = {1: "Sonnet", 2: "Opus", 3: "Fable", 4: "Haiku", 5: "Other"}


def family(model: str) -> int:
    for key, slot in MODEL_SLOTS:
        if key in model:
            return slot
    return 5


def money(v: float) -> str:
    return f"${v:,.2f}"


def tokens(n: float) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.0f}k"
    return f"{int(n)}"


when = usage.when


def esc(s: Any) -> str:
    return html.escape(str(s if s is not None else ""))


CSS = """
:root { color-scheme: light;
  --surface:#fcfcfb; --page:#f9f9f7; --ink:#0b0b0b; --ink2:#52514e; --muted:#898781;
  --grid:#e1e0d9; --axis:#c3c2b7; --border:rgba(11,11,11,.10);
  --s1:#2a78d6; --s2:#eb6834; --s3:#1baf7a; --s4:#eda100; --s5:#e87ba4;
  --good:#0ca30c; --warn:#fab219; --serious:#ec835a; --critical:#d03b3b; }
@media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) { color-scheme: dark;
  --surface:#1a1a19; --page:#0d0d0d; --ink:#fff; --ink2:#c3c2b7; --muted:#898781;
  --grid:#2c2c2a; --axis:#383835; --border:rgba(255,255,255,.10);
  --s1:#3987e5; --s2:#d95926; --s3:#199e70; --s4:#c98500; --s5:#d55181; } }
:root[data-theme="dark"] { color-scheme: dark;
  --surface:#1a1a19; --page:#0d0d0d; --ink:#fff; --ink2:#c3c2b7; --muted:#898781;
  --grid:#2c2c2a; --axis:#383835; --border:rgba(255,255,255,.10);
  --s1:#3987e5; --s2:#d95926; --s3:#199e70; --s4:#c98500; --s5:#d55181; }
* { box-sizing: border-box; }
body { margin:0; background:var(--page); color:var(--ink);
  font:14px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif; padding-block:24px; padding-inline:20px; }
main { max-width:1100px; margin:0 auto; }
h1 { font-size:22px; font-weight:600; margin:0 0 4px; }
h2 { font-size:15px; font-weight:600; margin:0 0 12px; }
.sub { color:var(--ink2); margin:0 0 20px; }
.row { display:grid; grid-template-columns:repeat(auto-fit,minmax(160px,1fr)); gap:12px; margin-bottom:20px; }
.tile,.card { background:var(--surface); border:1px solid var(--border); border-radius:10px; padding:14px 16px; }
.card { margin-bottom:20px; }
.tile .label { color:var(--ink2); font-size:13px; }
.tile .value { font-size:28px; font-weight:600; line-height:1.2; margin-top:4px; }
.tile .delta { font-size:12px; color:var(--ink2); margin-top:2px; }
.tile .bar { height:6px; border-radius:3px; background:var(--grid); margin-top:8px; overflow:hidden; }
.tile .bar i { display:block; height:100%; }
.band-ok i{background:var(--s1)} .band-warn i{background:var(--warn)} .band-drain i{background:var(--critical)}
.legend { display:flex; flex-wrap:wrap; gap:14px; font-size:12px; color:var(--ink2); margin-bottom:8px; }
.legend span::before { content:""; display:inline-block; width:10px; height:10px; border-radius:2px; margin-right:6px; vertical-align:-1px; background:var(--c); }
svg { display:block; width:100%; height:auto; font:11px system-ui,sans-serif; }
svg text { fill:var(--muted); }
.axis { stroke:var(--axis); stroke-width:1; } .grid { stroke:var(--grid); stroke-width:1; }
.empty { color:var(--ink2); padding:20px 0; }
.empty code { background:var(--grid); padding:2px 6px; border-radius:4px; font-size:12px; }
table { width:100%; border-collapse:collapse; font-size:13px; }
th,td { text-align:left; padding:7px 8px; border-bottom:1px solid var(--grid); vertical-align:top; }
th { color:var(--ink2); font-weight:500; font-size:12px; }
td.n,th.n { text-align:right; font-variant-numeric:tabular-nums; white-space:nowrap; }
.wrap { overflow-x:auto; }
.dot { display:inline-block; width:8px; height:8px; border-radius:50%; margin-right:5px; vertical-align:0; }
.muted { color:var(--muted); }
.wf-steps { list-style:none; display:flex; flex-wrap:wrap; align-items:flex-start; gap:10px 0; margin:8px 0 4px; padding:0; }
.wf-node { display:flex; flex-direction:column; align-items:center; text-align:center; width:96px; position:relative; cursor:help; --c:var(--s1); }
.wf-node.ben { --c:var(--s2); }
.wf-node + .wf-node::before { content:""; position:absolute; top:11px; right:calc(50% + 14px); width:calc(100% - 28px);
  height:2px; background:var(--grid); }
.wf-node.done + .wf-node::before, .wf-node.done + .wf-node.cur::before { background:var(--s1); }
.wf-dot { width:24px; height:24px; border-radius:50%; display:flex; align-items:center; justify-content:center;
  font-size:11px; font-weight:600; border:2px solid var(--axis); color:var(--muted); background:var(--surface); }
.wf-node.ben .wf-dot { border-color:color-mix(in srgb, var(--s2) 55%, var(--axis)); }
.wf-node.opt .wf-dot { border-style:dashed; }
.wf-node.done .wf-dot { background:var(--c); border-color:var(--c); color:#fff; }
.wf-node.cur .wf-dot { border-color:var(--c); color:var(--c); box-shadow:0 0 0 4px color-mix(in srgb, var(--c) 22%, transparent); }
.wf-name { font-size:12px; line-height:1.25; margin-top:5px; color:var(--ink2); padding:0 3px; }
.wf-node.todo .wf-name { color:var(--muted); }
.wf-node.cur .wf-name { color:var(--ink); font-weight:600; }
.wf-who { font-size:10px; text-transform:uppercase; letter-spacing:.04em; color:var(--muted); }
.wf-node.ben .wf-who { color:var(--s2); font-weight:600; }
.wf-status { font-size:11px; margin-top:3px; padding:1px 6px; border-radius:9px; color:var(--ink);
  background:color-mix(in srgb, var(--c) 18%, transparent); }
.wf-this { font-size:11px; margin-top:3px; color:var(--muted); font-style:italic; }
.wf-means { font-size:13px; color:var(--ink2); margin-top:4px; }
.wf-all { font-size:12px; color:var(--ink2); margin-top:4px; }
.wf-all summary { cursor:pointer; color:var(--muted); }
.wf-all ol { margin:4px 0 0; padding-left:20px; } .wf-all li { margin:2px 0; }
.wf-node.warn { --c:var(--serious); } .wf-node.fail { --c:var(--critical); }
.wf-node.warn .wf-status, .wf-node.fail .wf-status { font-weight:600; }
.wf-node.add .wf-dot { border-color:var(--good); } .wf-node.chg .wf-dot { border-color:var(--warn); }
.wf-node.del { opacity:.55; } .wf-node.del .wf-name { text-decoration:line-through; }
.wf-diff { font-size:10px; font-weight:600; text-transform:uppercase; letter-spacing:.04em; margin-top:2px; }
.wf-node.add .wf-diff { color:var(--good); } .wf-node.chg .wf-diff { color:var(--s4); } .wf-node.del .wf-diff { color:var(--critical); }
.wf-label { font-size:12px; color:var(--muted); margin:10px 0 0; }
/* Compact: dots only, for a row in a list. Names are in the hover; the
   step a thing is at is named once beside the dots. */
.wf-line { display:inline-flex; align-items:center; gap:8px; flex-wrap:wrap; vertical-align:middle; }
.wf-steps.compact { margin:0; gap:0; flex-wrap:nowrap; display:inline-flex; align-items:center; }
.wf-steps.compact .wf-node { width:18px; }
.wf-steps.compact .wf-node + .wf-node { margin-left:6px; }
.wf-steps.compact .wf-node + .wf-node::before { top:5px; right:calc(50% + 6px); width:calc(100% - 6px); }
.wf-steps.compact .wf-dot { width:12px; height:12px; font-size:0; border-width:2px; }
.wf-steps.compact .wf-node.cur .wf-dot { box-shadow:0 0 0 3px color-mix(in srgb, var(--c) 22%, transparent); }
.wf-steps.compact .wf-name, .wf-steps.compact .wf-who, .wf-steps.compact .wf-status,
.wf-steps.compact .wf-this { display:none; }
.wf-at { font-size:12px; color:var(--ink2); } .wf-at b { color:var(--ink); }
.wf-at .tag { color:var(--c, var(--s1)); font-weight:600; }
#tip { position:fixed; pointer-events:none; background:var(--ink); color:var(--page); padding:6px 9px;
  border-radius:6px; font-size:12px; display:none; z-index:9; white-space:pre; }
.hit { opacity:0; }
"""

JS = """
const tip=document.getElementById('tip');
document.querySelectorAll('[data-tip]').forEach(el=>{
  el.addEventListener('mousemove',e=>{tip.textContent=el.dataset.tip;tip.style.display='block';
    tip.style.left=(e.clientX+12)+'px';tip.style.top=(e.clientY+12)+'px';});
  el.addEventListener('mouseleave',()=>tip.style.display='none');});
"""


def band(p: float | None, warn: float, drain: float) -> str:
    if p is None:
        return "band-ok"
    return "band-drain" if p >= drain else "band-warn" if p >= warn else "band-ok"


BAND_KPI = {"band-ok": "k-ok", "band-warn": "k-warn", "band-drain": "k-fail"}


def _tile(label: str, value: str, delta: str = "", bar: tuple[float, str] | None = None, cls: str = "k-info") -> str:
    """A usage number in the same tile the board's KPIs use: number, label,
    hint, and for a limit a bar coloured by how close it is."""
    b = f'<div class="bar {bar[1]}"><i style="width:{min(bar[0], 100):.0f}%"></i></div>' if bar else ""
    if bar:
        cls = BAND_KPI.get(bar[1], cls)
    return (f'<div class="kpi {cls}"><span class="n">{esc(value)}</span><span class="label">{esc(label)}</span>'
            f'<span class="hint">{esc(delta)}</span>{b}</div>')


def kpis(s: dict[str, Any]) -> str:
    qv = s["quota"]
    t = s["totals"]
    out = []
    if qv and (qv["five_hour_pct"] is not None or qv["seven_day_pct"] is not None):
        age = (s["generated"] - qv["ts"]) // 60
        for label, pk, rk, warn, hard in (("5-hour limit used", "five_hour_pct", "five_hour_reset", 75, 90),
                                          ("Weekly limit used", "seven_day_pct", "seven_day_reset", 85, 95)):
            if qv[pk] is None:
                continue
            out.append(_tile(label, f"{qv[pk]:.0f}%",
                             f"resets {when(qv[rk])}" if qv.get(rk) else f"read {age}m ago",
                             (qv[pk], band(qv[pk], warn, hard))))
    elif usage.hook_wired():
        out.append(_tile("Limits", "pending", "hook is wired; a session started since then will report on its next prompt",
                         cls="k-plain"))
    else:
        out.append(_tile("Limits", "n/a", "run: python -m coord_mcp.usage setup", cls="k-plain"))
    prev = s["prev_cost"]
    delta = f"vs {money(prev)} previous {s['days']}d" if prev else "no previous period"
    out.append(_tile(f"Spend, last {s['days']} days", money(t["cost"]), delta))
    if s["days"] != 30 and "cost_30d" in s:
        p30 = s["prev_cost_30d"]
        out.append(_tile("Spend, last 30 days", money(s["cost_30d"]),
                         f"vs {money(p30)} previous 30d" if p30 else "no previous period"))
    out.append(_tile("Requests", f"{t['requests']:,}", f"{t['sessions']} sessions", cls="k-alt"))
    total_in = t["cache_read"] + t["input_tokens"] + t["cache_write"]
    hit = (t["cache_read"] / total_in * 100) if total_in else 0
    out.append(_tile("Cache hit rate", f"{hit:.0f}%", f"{tokens(t['cache_write'])} tokens written to cache", cls="k-alt"))
    sub = (t["subagent_cost"] / t["cost"] * 100) if t["cost"] else 0
    out.append(_tile("Output tokens", tokens(t["output_tokens"]), f"{sub:.0f}% of spend in subagents", cls="k-alt"))
    a = s["attribution"]
    if a["claude_code_share"] is not None:
        share = a["claude_code_share"] * 100
        out.append(_tile("Limit used by Claude Code", f"{share:.0f}%",
                         f"{100 - share:.0f}% went to chat, Desktop or another machine",
                         (share, "band-ok")))
    return '<div class="kpis">' + "".join(out) + "</div>"


# ------------------------------------------------------------------ charts

W, H, PL, PR, PT, PB = 1000, 260, 44, 12, 12, 28


def _yaxis(vmax: float, fmt, steps: int = 4) -> tuple[str, float]:
    if vmax <= 0:
        vmax = 1
    parts = []
    for i in range(steps + 1):
        v = vmax * i / steps
        y = PT + (H - PT - PB) * (1 - i / steps)
        cls = "axis" if i == 0 else "grid"
        parts.append(f'<line class="{cls}" x1="{PL}" x2="{W - PR}" y1="{y:.1f}" y2="{y:.1f}"/>')
        parts.append(f'<text x="{PL - 6}" y="{y + 4:.1f}" text-anchor="end">{esc(fmt(v))}</text>')
    return "".join(parts), vmax


def quota_chart(s: dict[str, Any]) -> str:
    snaps = s["snapshots"]
    if len(snaps) < 2:
        if usage.hook_wired():
            return ('<div class="empty">The statusLine hook is wired but has not reported yet. Sessions started '
                    'before it was wired do not run it; the chart fills in from the next new session\'s first '
                    'prompt onward.</div>')
        return ('<div class="empty">No limit history yet. Run '
                '<code>python -m coord_mcp.usage setup</code> once; every prompt then records the 5-hour and '
                'weekly percentages here.</div>')
    t0, t1 = s["start"], s["end"]
    grid, _ = _yaxis(100, lambda v: f"{v:.0f}%")
    x = lambda ts: PL + (W - PL - PR) * (ts - t0) / max(t1 - t0, 1)  # noqa: E731
    y = lambda p: PT + (H - PT - PB) * (1 - p / 100)  # noqa: E731
    lines = []
    gap_s = 90 * 60  # don't draw a line across a period with no readings
    for key, slot in (("five_hour_pct", 1), ("seven_day_pct", 2)):
        segs: list[list[tuple[float, float]]] = []
        prev_ts = None
        for r in snaps:
            if r[key] is None:
                continue
            if prev_ts is None or r["ts"] - prev_ts > gap_s:
                segs.append([])
            segs[-1].append((x(r["ts"]), y(r[key])))
            prev_ts = r["ts"]
        if not segs:
            continue
        for seg in segs:
            if len(seg) == 1:
                lines.append(f'<circle cx="{seg[0][0]:.1f}" cy="{seg[0][1]:.1f}" r="2" fill="var(--s{slot})"/>')
                continue
            d = "M" + " L".join(f"{px:.1f},{py:.1f}" for px, py in seg)
            lines.append(f'<path d="{d}" fill="none" stroke="var(--s{slot})" stroke-width="2" '
                         f'stroke-linejoin="round" stroke-linecap="round"/>')
        px, py = segs[-1][-1]
        lines.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="4" fill="var(--s{slot})" stroke="var(--surface)" stroke-width="2"/>')
    hits = "".join(
        f'<rect class="hit" x="{x(r["ts"]) - 6:.1f}" y="{PT}" width="12" height="{H - PT - PB}" '
        f'data-tip="{esc(when(r["ts"]))}\n5h {r["five_hour_pct"] or 0:.0f}%  7d {r["seven_day_pct"] or 0:.0f}%"/>'
        for r in snaps)
    labels = "".join(
        f'<text x="{x(int(datetime.strptime(d, "%Y-%m-%d").timestamp())):.0f}" y="{H - 8}" text-anchor="middle">'
        f'{datetime.strptime(d, "%Y-%m-%d").strftime("%a %d")}</text>' for d in s["days_list"])
    src = s.get("quota_sources") or []
    note = ""
    if "desktop" in src:
        note = ('<p class="sub" style="margin:6px 0 0">Includes Claude Desktop\'s own plan-usage history, which '
                'covers the whole shared pool. Lines break where there were no readings.</p>')
    legend = '<div class="legend"><span style="--c:var(--s1)">5-hour window</span><span style="--c:var(--s2)">Weekly window</span></div>'
    return legend + f'<svg viewBox="0 0 {W} {H}">{grid}{"".join(lines)}{hits}{labels}</svg>' + note


def attribution_chart(s: dict[str, Any]) -> str:
    """Limit consumed per day, split into what Claude Code explains and what it doesn't."""
    a = s["attribution"]
    if not a["points"]:
        note = usage.desktop_quota_note()
        return ('<div class="empty">Not enough limit readings in this period to attribute consumption.'
                + (f'<br><br>{esc(note)}' if note else "") + "</div>")
    days = s["days_list"]
    per_day = a["per_day"]
    tot = {d: sum(per_day.get(d, {}).values()) for d in days}
    grid, vmax = _yaxis(max(max(tot.values()), 1) * 1.1, lambda v: f"{v:.0f}")
    n = len(days)
    band_w = (W - PL - PR) / n
    bw = min(24, band_w * 0.6)
    ph = H - PT - PB
    bars, labels = [], []
    for i, d in enumerate(days):
        cx = PL + band_w * (i + 0.5)
        x0 = cx - bw / 2
        segs = [(k, v) for k, v in (("claude_code", per_day.get(d, {}).get("claude_code", 0)),
                                    ("elsewhere", per_day.get(d, {}).get("elsewhere", 0))) if v > 0]
        y_cursor = PT + ph
        for j, (key, v) in enumerate(segs):
            slot = 1 if key == "claude_code" else 2
            h = ph * v / vmax
            y0 = y_cursor - h
            gap = 2 if j < len(segs) - 1 else 0
            top = j == len(segs) - 1
            shape = (f'<path d="{_top_rounded(x0, y0, bw, max(h - gap, 0))}" fill="var(--s{slot})"/>' if top
                     else f'<rect x="{x0:.1f}" y="{y0:.1f}" width="{bw:.1f}" height="{max(h - gap, 0):.1f}" fill="var(--s{slot})"/>')
            bars.append(shape)
            y_cursor = y0
        tip = (f"{datetime.strptime(d, '%Y-%m-%d').strftime('%a %d %b')}  {tot[d]:.0f} pts\n"
               + "\n".join(f"{'Claude Code' if k == 'claude_code' else 'Elsewhere'} {v:.0f}" for k, v in segs))
        bars.append(f'<rect class="hit" x="{PL + band_w * i:.1f}" y="{PT}" width="{band_w:.1f}" height="{ph}" data-tip="{esc(tip)}"/>')
        if tot[d] >= 0.6 * vmax / 1.1:
            labels.append(f'<text x="{cx:.1f}" y="{y_cursor - 5:.1f}" text-anchor="middle" style="fill:var(--ink2)">{tot[d]:.0f}</text>')
        labels.append(f'<text x="{cx:.1f}" y="{H - 8}" text-anchor="middle">{datetime.strptime(d, "%Y-%m-%d").strftime("%a %d")}</text>')
    legend = ('<div class="legend"><span style="--c:var(--s1)">Claude Code</span>'
              '<span style="--c:var(--s2)">Elsewhere (chat, Desktop, mobile, other machines)</span></div>')
    extra = ""
    if a["unattributed"]:
        extra = (f'<p class="sub" style="margin:8px 0 0">{a["unattributed"]:.0f} further points rose across gaps longer '
                 f'than six hours between readings, too coarse to attribute either way.</p>')
    return (legend + f'<svg viewBox="0 0 {W} {H}">{grid}{"".join(bars)}{"".join(labels)}</svg>'
            + '<p class="sub" style="margin:10px 0 0">Percentage points of the 5-hour window consumed per day. A rise '
            'counts as Claude Code when a local request falls in the same interval, and as elsewhere when none does.</p>' + extra)


def _top_rounded(x: float, y: float, w: float, h: float, r: float = 4) -> str:
    r = min(r, h, w / 2)
    return (f"M{x:.1f},{y + h:.1f} V{y + r:.1f} Q{x:.1f},{y:.1f} {x + r:.1f},{y:.1f} "
            f"H{x + w - r:.1f} Q{x + w:.1f},{y:.1f} {x + w:.1f},{y + r:.1f} V{y + h:.1f} Z")


def daily_chart(s: dict[str, Any]) -> str:
    days = s["days_list"]
    by_day = s["by_day"]
    if not any(by_day.values()):
        return '<div class="empty">No requests in this period.</div>'
    slots_used = sorted({family(m) for d in by_day.values() for m in d})
    day_tot = {d: sum(by_day.get(d, {}).values()) for d in days}
    grid, vmax = _yaxis(max(day_tot.values()) * 1.1, money)
    n = len(days)
    band_w = (W - PL - PR) / n
    bw = min(24, band_w * 0.6)
    ph = H - PT - PB
    bars, labels = [], []
    for i, d in enumerate(days):
        cx = PL + band_w * (i + 0.5)
        x0 = cx - bw / 2
        per_slot: dict[int, float] = {}
        for m, c in by_day.get(d, {}).items():
            per_slot[family(m)] = per_slot.get(family(m), 0) + c
        y_cursor = PT + ph
        segs = sorted(per_slot.items())
        for j, (slot, c) in enumerate(segs):
            h = ph * c / vmax
            top = j == len(segs) - 1
            y0 = y_cursor - h
            gap = 2 if j < len(segs) - 1 else 0
            if top:
                shape = f'<path d="{_top_rounded(x0, y0, bw, max(h - gap, 0))}" fill="var(--s{slot})"/>'
            else:
                shape = f'<rect x="{x0:.1f}" y="{y0:.1f}" width="{bw:.1f}" height="{max(h - gap, 0):.1f}" fill="var(--s{slot})"/>'
            bars.append(shape)
            y_cursor = y0
        tip = f"{datetime.strptime(d, '%Y-%m-%d').strftime('%a %d %b')}  {money(day_tot[d])}\n" + "\n".join(
            f"{SLOT_NAMES[k]} {money(v)}" for k, v in segs)
        bars.append(f'<rect class="hit" x="{PL + band_w * i:.1f}" y="{PT}" width="{band_w:.1f}" height="{ph}" data-tip="{esc(tip)}"/>')
        if day_tot[d] >= 0.6 * vmax / 1.1:  # direct labels only on the days that matter
            labels.append(f'<text x="{cx:.1f}" y="{y_cursor - 5:.1f}" text-anchor="middle" style="fill:var(--ink2)">{money(day_tot[d])}</text>')
        labels.append(f'<text x="{cx:.1f}" y="{H - 8}" text-anchor="middle">{datetime.strptime(d, "%Y-%m-%d").strftime("%a %d")}</text>')
    legend = '<div class="legend">' + "".join(
        f'<span style="--c:var(--s{k})">{SLOT_NAMES[k]}</span>' for k in slots_used) + "</div>"
    return legend + f'<svg viewBox="0 0 {W} {H}">{grid}{"".join(bars)}{"".join(labels)}</svg>'


def hour_chart(s: dict[str, Any]) -> str:
    by_hour = s["by_hour"]
    if not any(by_hour):
        return '<div class="empty">No requests in this period.</div>'
    h_ = 180
    vmax = max(by_hour) * 1.1
    ph = h_ - PT - PB
    band_w = (W - PL - PR) / 24
    bw = min(24, band_w * 0.6)
    parts = []
    for i in range(5):
        v = vmax * i / 4
        y = PT + ph * (1 - i / 4)
        parts.append(f'<line class="{"axis" if i == 0 else "grid"}" x1="{PL}" x2="{W - PR}" y1="{y:.1f}" y2="{y:.1f}"/>')
        parts.append(f'<text x="{PL - 6}" y="{y + 4:.1f}" text-anchor="end">{money(v)}</text>')
    for hr, c in enumerate(by_hour):
        x0 = PL + band_w * (hr + 0.5) - bw / 2
        hgt = ph * c / vmax
        parts.append(f'<path d="{_top_rounded(x0, PT + ph - hgt, bw, hgt)}" fill="var(--s1)"/>')
        parts.append(f'<rect class="hit" x="{PL + band_w * hr:.1f}" y="{PT}" width="{band_w:.1f}" height="{ph}" '
                     f'data-tip="{hr:02d}:00 to {hr + 1:02d}:00  {money(c)}"/>')
        if hr % 3 == 0:
            parts.append(f'<text x="{PL + band_w * (hr + 0.5):.1f}" y="{h_ - 8}" text-anchor="middle">{hr:02d}</text>')
    return f'<svg viewBox="0 0 {W} {h_}">{"".join(parts)}</svg>'


def runway_chart(v: dict[str, Any], key: str = "burn", hours: float = 5) -> str:
    """A limit window as a runway: where the limit is now, where the pace
    lands it, and whether that happens before the window resets. key picks
    the pace in v: "burn" for the 5-hour window, "weekly" for the week.

    The whole question is whether the projected line crosses the ceiling
    before the right-hand edge, so the chart is drawn to make exactly that
    crossing visible.
    """
    b = v.get(key) or {}
    w = b.get("window") or {}
    rows, start, end = w.get("rows") or [], w.get("start"), w.get("end")
    if not rows or not start or not end:
        return ""
    t = v["as_of"]
    b_slope, hit = b.get("pct_per_hour"), b.get("hit_at")
    certain = bool(w.get("reset_known"))
    # Without a reset time the window end is only an estimate, so don't let it
    # set the right-hand edge: the crossing and "now" both have to stay visible.
    domain_end = end if certain else max([end, t + 900] + ([hit + 600] if hit else []))
    RW, RH, rl, rr, rt, rb = 1000, 170, 46, 78, 22, 28
    plot_w, plot_h = RW - rl - rr, RH - rt - rb
    span = max(domain_end - start, 1)
    x = lambda ts: rl + plot_w * min(max(ts - start, 0), span) / span  # noqa: E731
    y = lambda p: rt + plot_h * (1 - min(max(p, 0), 100) / 100)  # noqa: E731

    parts = [f'<rect x="{rl}" y="{rt}" width="{plot_w}" height="{plot_h}" fill="var(--grid)" opacity="0.35" rx="3"/>']
    for p, label in ((100, "limit"), (0, "")):
        yy = y(p)
        parts.append(f'<line class="{"axis" if p == 0 else "grid"}" x1="{rl}" x2="{rl + plot_w}" y1="{yy:.1f}" y2="{yy:.1f}"/>')
        parts.append(f'<text x="{rl - 6}" y="{yy + 4:.1f}" text-anchor="end">{p}%</text>')
        if label:
            parts.append(f'<text x="{rl + plot_w + 6}" y="{yy + 4:.1f}">{label}</text>')

    cur = rows[-1]["pct"]
    pts = [(x(r["ts"]), y(r["pct"])) for r in rows]
    area = (f'M{pts[0][0]:.1f},{y(0):.1f} L' + " L".join(f"{px:.1f},{py:.1f}" for px, py in pts)
            + f' L{pts[-1][0]:.1f},{y(0):.1f} Z')
    parts.append(f'<path d="{area}" fill="var(--s1)" opacity="0.14"/>')
    if len(pts) > 1:
        parts.append('<path d="M' + " L".join(f"{px:.1f},{py:.1f}" for px, py in pts)
                     + '" fill="none" stroke="var(--s1)" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>')

    short = hours <= 5
    hhmm = lambda ts: datetime.fromtimestamp(ts).strftime("%H:%M" if short else "%a %d %b %H:%M")  # noqa: E731
    # The 5-hour window counts in minutes; a week in hours and days.
    mins = (lambda sec: f"{sec // 60:.0f} minutes") if short else _span  # noqa: E731
    in_h = (lambda sec: f"{sec / 3600:.1f} hours") if short else _span  # noqa: E731
    length = "Five hours" if short else "A week"
    bad = bool(b.get("hits_limit_before_reset"))
    # Three states, not two: a green verdict needs a known reset time, because
    # without one the comparison it rests on cannot be made.
    state = "unknown" if not b_slope else "over" if bad else "ok" if certain else "unclear"
    colour = {"over": "var(--critical)", "ok": "var(--good)",
              "unclear": "var(--warn)", "unknown": "var(--muted)"}[state]

    end_pct = None
    if b_slope:
        if hit and (bad or not certain) and hit <= domain_end:
            ex, ey, lbl = x(hit), y(100), f"100% at {hhmm(hit)}"
        else:
            end_pct = min(cur + b_slope * (domain_end - t) / 3600, 100)
            ex, ey = x(domain_end), y(end_pct)
            lbl = f"{end_pct:.0f}% by reset" if certain else f"{end_pct:.0f}% in {in_h(domain_end - t)}"
        parts.append(f'<path d="M{pts[-1][0]:.1f},{pts[-1][1]:.1f} L{ex:.1f},{ey:.1f}" fill="none" '
                     f'stroke="{colour}" stroke-width="2" stroke-dasharray="5 4" stroke-linecap="round"/>')
        parts.append(f'<circle cx="{ex:.1f}" cy="{ey:.1f}" r="4.5" fill="{colour}" stroke="var(--surface)" stroke-width="2"/>')
        anchor = "end" if ex > rl + plot_w * 0.72 else "start"
        parts.append(f'<text x="{ex + (-8 if anchor == "end" else 8):.1f}" y="{ey - 9:.1f}" text-anchor="{anchor}" '
                     f'style="fill:{colour};font-weight:600">{esc(lbl)}</text>')

    stale = bool(w.get("stale_estimate"))
    if not certain and not stale:  # the estimated reset is a marker inside the plot, not the edge
        exr = x(end)
        parts.append(f'<line x1="{exr:.1f}" x2="{exr:.1f}" y1="{rt}" y2="{y(0):.1f}" stroke="var(--axis)" stroke-width="1"/>')
        parts.append(f'<text x="{exr:.1f}" y="{RH - 8}" text-anchor="middle">~{hhmm(end)} reset?</text>')

    nx = x(t)
    parts.append(f'<line x1="{nx:.1f}" x2="{nx:.1f}" y1="{rt - 4}" y2="{y(0):.1f}" stroke="var(--muted)" stroke-width="1"/>')
    parts.append(f'<circle cx="{nx:.1f}" cy="{y(cur):.1f}" r="4" fill="var(--s1)" stroke="var(--surface)" stroke-width="2"/>')
    parts.append(f'<text x="{nx:.1f}" y="{rt - 8:.1f}" text-anchor="middle" style="fill:var(--ink2)">now · {cur:.0f}%</text>')
    parts.append(f'<text x="{rl}" y="{RH - 8}" text-anchor="start">{hhmm(start)} window opened</text>')
    if certain:
        parts.append(f'<text x="{rl + plot_w}" y="{RH - 8}" text-anchor="end">{hhmm(end)} resets</text>')

    dot = f'<span class="dot" style="background:{colour}"></span>'
    if state == "over":
        verdict = (f'{dot}<b>Will hit the limit</b> at {hhmm(hit)}, {mins(hit - t)} from now and '
                   f'{mins(end - hit)} before the window resets, at the current {b_slope:.{0 if short else 1}f}% per hour.')
    elif state == "ok":
        verdict = (f'{dot}<b>On track.</b> At {b_slope:.{0 if short else 1}f}% per hour the window reaches about '
                   f'{end_pct:.0f}% by the time it resets, in {in_h(end - t)}.')
    elif state == "unclear":
        guess = (f'{length} after the first reading has already passed with no reset, so the window started later '
                 'than that reading and its end cannot even be guessed.' if stale else
                 f'The marked reset is a guess at {length.lower()} after the first reading.')
        verdict = (f'{dot}<b>Pace is {b_slope:.{0 if short else 1}f}% per hour</b>, reaching 100% at {hhmm(hit)}. No reset time is known '
                   f'yet, so whether that lands before the window resets cannot be said. {guess} Open a new Claude '
                   f'Code session and its status line reports the real reset time from then on.')
    else:
        verdict = f'{dot}Not enough readings in this window yet to project a pace.'
    return (f'<p class="sub" style="margin:0 0 8px">{verdict}</p>'
            f'<svg viewBox="0 0 {RW} {RH}">{"".join(parts)}</svg>')


def _span(sec: float) -> str:
    return f"{sec / 60:.0f} minutes" if sec < 7200 else f"{sec / 3600:.1f} hours" if sec < 172800 else f"{sec / 86400:.1f} days"


def group_sessions(sessions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per session title: a cleared agent restarts under the same title,
    so per session it shows up as many rows. Spend and requests sum; context now
    is the most recent session's, peak the highest; live if any session is."""
    groups: dict[str, dict[str, Any]] = {}
    for s in sessions:
        key = s["title"] or s["session_id"]
        g = groups.get(key)
        if g is None:
            groups[key] = {**s, "sessions": 1}
            continue
        g["sessions"] += 1
        for f in ("cost", "cost_15m", "requests"):
            g[f] += s[f]
        g["peak_ctx"] = max(g["peak_ctx"], s["peak_ctx"])
        g["active"] = g["active"] or s["active"]
        if s["last_ts"] > g["last_ts"]:
            g.update(last_ts=s["last_ts"], last_ctx=s["last_ctx"], session_id=s["session_id"], project=s["project"])
    return sorted(groups.values(), key=lambda g: -g["cost"])


def _live_row(s: dict[str, Any], tag: str) -> str:
    title = s["title"] or s["session_id"][:8]
    live = '<span class="dot" style="background:var(--good)"></span>' if s["active"] else ""
    ctx = s["last_ctx"]
    ctx_style = ' style="color:var(--critical)"' if ctx >= 300000 else ' style="color:var(--serious)"' if ctx >= 150000 else ""
    return (f'<tr><td>{live}{esc(title[:60])}<br><span class="muted">{esc(s["project"])} · {esc(tag)}</span></td>'
            f'<td class="n">{money(s["cost"])}</td><td class="n">{money(s["cost_15m"])}</td>'
            f'<td class="n">{s["requests"]:,}</td><td class="n"{ctx_style}>{tokens(ctx)}</td>'
            f'<td class="n">{tokens(s["peak_ctx"])}</td><td class="n">{when(s["last_ts"])}</td></tr>')


def now_section(v: dict[str, Any]) -> str:
    """The current 5-hour window: burn per 15 minutes and who is spending it."""
    q, b = v["quota"], v["burn"]
    head = []
    runway = runway_chart(v)
    if runway:
        head.append(runway)
    elif q and q.get("five_hour_pct") is not None:
        head.append('<p class="sub" style="margin:0 0 10px">Not enough recent snapshots to project a burn rate.</p>')
    extra = ""
    if b.get("headroom_usd") is not None:
        extra = f' · headroom about {money(b["headroom_usd"])} at the recent rate'
    head.append(f'<p class="sub" style="margin:14px 0 10px">Spend last 15 min {money(b["spend_last_15m"])} · '
                f'last hour {money(b["spend_last_hour"])} · this window {money(v["total"])}{extra}</p>')

    buckets = v["buckets"]
    h_ = 140
    ph = h_ - PT - PB
    vmax = max(max(buckets), 0.01) * 1.1
    band_w = (W - PL - PR) / len(buckets)
    bw = min(24, band_w * 0.6)
    parts = []
    for i in range(3):
        y = PT + ph * (1 - i / 2)
        parts.append(f'<line class="{"axis" if i == 0 else "grid"}" x1="{PL}" x2="{W - PR}" y1="{y:.1f}" y2="{y:.1f}"/>')
        parts.append(f'<text x="{PL - 6}" y="{y + 4:.1f}" text-anchor="end">{money(vmax * i / 2)}</text>')
    for i, c in enumerate(buckets):
        x0 = PL + band_w * (i + 0.5) - bw / 2
        hgt = ph * c / vmax
        t0 = v["window_start"] + i * 900
        parts.append(f'<path d="{_top_rounded(x0, PT + ph - hgt, bw, hgt)}" fill="var(--s1)"/>')
        parts.append(f'<rect class="hit" x="{PL + band_w * i:.1f}" y="{PT}" width="{band_w:.1f}" height="{ph}" '
                     f'data-tip="{datetime.fromtimestamp(t0).strftime("%H:%M")} to {datetime.fromtimestamp(t0 + 900).strftime("%H:%M")}  {money(c)}"/>')
        if i % 4 == 0:
            parts.append(f'<text x="{PL + band_w * (i + 0.5):.1f}" y="{h_ - 8}" text-anchor="middle">{datetime.fromtimestamp(t0).strftime("%H:%M")}</text>')
    chart = f'<svg viewBox="0 0 {W} {h_}">{"".join(parts)}</svg>'

    groups = group_sessions(v["sessions"])
    rows = [_live_row(g, f'{g["sessions"]} sessions' if g["sessions"] > 1 else g["session_id"][:8]) for g in groups]
    head_row = ('<tr><th>Session</th><th class="n">This window</th><th class="n">Last 15m</th>'
                '<th class="n">Requests</th><th class="n">Context now</th><th class="n">Peak</th><th class="n">Last request</th></tr>')
    table = ('<div class="wrap"><table>' + head_row + "".join(rows) + "</table></div>") if rows else '<div class="empty">No requests in this window.</div>'
    if len(groups) < len(v["sessions"]):
        each = "".join(_live_row(s, s["session_id"][:8]) for s in v["sessions"])
        table += (f'<details class="client" id="each-session"><summary>Each session<span class="count muted">{len(v["sessions"])}</span></summary>'
                  f'<div class="wrap"><table>{head_row}{each}</table></div></details>'
                  # the page auto-refreshes, so keep the drill-down open across reloads
                  '<script>try { const d = document.getElementById("each-session"), k = "coord-each-session";'
                  ' d.open = localStorage.getItem(k) === "1";'
                  ' d.addEventListener("toggle", () => { try { localStorage.setItem(k, d.open ? "1" : "0"); } catch (e) {} });'
                  ' } catch (e) {}</script>')
    return "".join(head) + chart + '<p class="sub" style="margin:12px 0 6px">Spend per 15 minutes across the window. Context in red is past the guard\'s hard limit; orange is past its warning.</p>' + table


# ------------------------------------------------------------------ tables


def model_table(s: dict[str, Any]) -> str:
    rows = sorted(s["by_model"].items(), key=lambda kv: -kv[1]["cost"])
    total = sum(v["cost"] for _, v in rows) or 1
    body = "".join(
        f'<tr><td><i class="dot" style="background:var(--s{family(m)})"></i>{esc(m)}</td>'
        f'<td class="n">{money(v["cost"])}</td><td class="n">{v["cost"] / total * 100:.0f}%</td>'
        f'<td class="n">{v["requests"]:,}</td><td class="n">{tokens(v["ctx"])}</td><td class="n">{tokens(v["output"])}</td></tr>'
        for m, v in rows)
    return ('<div class="wrap"><table><tr><th>Model</th><th class="n">Spend</th><th class="n">Share</th>'
            '<th class="n">Requests</th><th class="n">Context tokens</th><th class="n">Output tokens</th></tr>'
            f"{body}</table></div>")


def project_table(s: dict[str, Any]) -> str:
    total = sum(p["cost"] for p in s["projects"]) or 1
    body = "".join(
        f'<tr><td>{esc(p["project"])}</td><td class="n">{money(p["cost"])}</td><td class="n">{p["cost"] / total * 100:.0f}%</td>'
        f'<td class="n">{p["sessions"]}</td><td class="n">{p["requests"]:,}</td><td class="n">{tokens(p["ctx_tokens"])}</td>'
        f'<td class="n">{tokens(p["output_tokens"])}</td></tr>' for p in s["projects"])
    return ('<div class="wrap"><table><tr><th>Project</th><th class="n">Spend</th><th class="n">Share</th>'
            '<th class="n">Sessions</th><th class="n">Requests</th><th class="n">Context tokens</th>'
            f'<th class="n">Output tokens</th></tr>{body}</table></div>')


def session_table(s: dict[str, Any]) -> str:
    body = []
    for r in s["sessions"]:
        dots = "".join(f'<i class="dot" style="background:var(--s{family(m)})"></i>' for m in sorted(set((r["models"] or "").split(","))))
        hit = f"{r['cache_hit'] * 100:.0f}%" if r["cache_hit"] is not None else ""
        sub = f"{r['subagent_cost'] / r['cost'] * 100:.0f}%" if r["cost"] and r["subagent_cost"] else ""
        dur = (r["last_ts"] - r["first_ts"]) // 60
        title = r["title"] or r["session_id"][:8]
        body.append(
            f'<tr><td>{esc(title[:70])}<br><span class="muted">{esc(r["project"])} · {esc(r["session_id"][:8])}</span></td>'
            f'<td>{dots}</td><td class="n">{money(r["cost"])}</td><td class="n">{sub}</td><td class="n">{r["requests"]:,}</td>'
            f'<td class="n">{tokens(r["output_tokens"])}</td><td class="n">{hit}</td>'
            f'<td class="n">{when(r["first_ts"])}<br><span class="muted">{dur // 60}h{dur % 60:02d}m</span></td></tr>')
    return ('<div class="wrap"><table><tr><th>Session</th><th>Models</th><th class="n">Spend</th>'
            '<th class="n">In subagents</th><th class="n">Requests</th><th class="n">Output</th>'
            '<th class="n">Cache hit</th><th class="n">Started</th></tr>' + "".join(body) + "</table></div>")


# ------------------------------------------------------------------ page


def render(s: dict[str, Any], v: dict[str, Any] | None = None, refresh: int | None = None) -> str:
    period = f"{datetime.fromtimestamp(s['start']).strftime('%d %b')} to {datetime.fromtimestamp(s['end']).strftime('%d %b %Y')}"
    now_card = f'<div class="card"><h2>Right now: the current 5-hour window</h2>{now_section(v)}</div>' if v else ""
    week = runway_chart(v, "weekly", 7 * 24) if v else ""
    week_card = f'<div class="card"><h2>This week: the weekly window</h2>{week}</div>' if week else ""
    sub = (f"{esc(period)} · generated {when(s['generated'])}{' · refreshes every ' + str(refresh) + 's' if refresh else ''}"
           " · spend is API-equivalent, the same figure as <code>/cost</code>")
    body = f"""{kpis(s)}
{now_card}
{week_card}
<div class="card"><h2>Limits over time</h2>{quota_chart(s)}</div>
<div class="card"><h2>Where the limit went</h2>{attribution_chart(s)}</div>
<div class="card"><h2>Spend per day, by model</h2>{daily_chart(s)}</div>
<div class="card"><h2>Spend by hour of day</h2>{hour_chart(s)}</div>
<div class="card"><h2>By model</h2>{model_table(s)}</div>
<div class="card"><h2>By project</h2>{project_table(s)}</div>
<div class="card"><h2>Sessions, most expensive first</h2>{session_table(s)}</div>
<p class="sub">Spend and sessions come from Claude Code transcripts under ~/.claude/projects, so they cover Claude Code only. Limit percentages are the shared subscription pool, read from the statusLine hook and from Claude Desktop's plan-usage history, so they also move for claude.ai chat, the Desktop app and mobile. Cache reads are priced at the cached rate; 1-hour cache writes at 2x input.</p>"""
    return _report.page("Usage", "Claude usage", "Claude usage", sub, body, refresh=refresh,
                tail=f'<div id="tip"></div><script>{JS}</script>')
