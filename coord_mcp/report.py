"""Static HTML usage report. No server, no external assets, inline SVG.

Built to answer one question: where did the week's budget go? So it reads in
that order: limits now, limits over time, spend per day by model, when in the
day it burns, then which projects and sessions did the spending.
"""

from __future__ import annotations

import contextvars
import html
from urllib.parse import quote
import json
import os
import re
import subprocess
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from . import hours, meetings, store, usage, visuals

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
    return page("Usage", "Claude usage", "Claude usage", sub, body, refresh=refresh,
                tail=f'<div id="tip"></div><script>{JS}</script>')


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


def _order_chips(d: dict[str, Any]) -> str:
    """'Waits on X' / 'Do first: blocks Y' under a row, each a link to the
    other task, so the order is readable without opening either. Takes
    either row shape: waits_on as blocker dicts, blocks as ids."""
    out = ""
    w = d.get("waits_on") or []
    if w:
        out += ('<span class="order wait">⏸ waits on '
                + ", ".join(_task_link(b["id"], b["title"]) for b in w) + "</span>")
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
    elif any(not x["met"] for x in deps.get("waits_on", [])):
        first = '<p><b class="order wait">Do the task it waits on first.</b></p>'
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
    """Six numbers across the top, each a link to the lane it counts."""
    parked = [d for d in v["master_owes"] if d.get("parked") or d.get("stalled")]
    failed = [d for d in v["needs_you"] if d.get("failed")]
    tiles = (
        ("#flight", "Running", len(v["running"]), "k-run", "agents working now"),
        ("#flight", "Waiting", len(v["waiting"]), "k-wait", "created, not picked up"),
        ("#flight", "Parked", len(parked), "k-park", "parked or stalled, owed a re-dispatch"),
        ("#needs", "Failed", len(failed), "k-fail", "needs a fix or a ruling"),
        ("/queue", "Waiting on you", n_needs, "k-you", "open items for you"),
        ("#done", "Done today", n_done, "k-done", "last 24h"),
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


def board_page(v: dict[str, Any], refresh: int | None = 30, client: str | None = None) -> str:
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
{by_client_grp(f"Stale, over {STALE_DAYS} days", stale, "Nothing of yours is older than a week.")}
{by_client_grp("Deferred", v.get("deferred", []), "Nothing deferred.")}
{grp("Acknowledged failures", v.get("acknowledged", []), "No failures on record.", shut=True)}"""
    return page("Board", f"{'(' + str(n) + ') ' if n else ''}Coord board", "Command center", sub, body,
                actions=actions, refresh=refresh)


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
MORE = (("/board", "Board"), ("/pipeline", "Pipeline"), ("/commitments", "Commitments"), ("/workflows", "Workflows"),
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
        at = {"review": (1, "awaiting review"), "changes": (1, "changes requested"),
              "stale": (1, "changed since approval"), "escalated": (1, "escalated to Ben"),
              "approved": (2, "approved")}.get(stage)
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
    waiting, review, queued, missing, drafted or set_aside."""
    steps = _DRAFT_STEPS if review else [s for s in _DRAFT_STEPS if s[0] != "Review"]
    i = {s[0]: k for k, s in enumerate(steps)}
    stage = (review or {}).get("stage", "")
    at = {"missing": (0, "body missing", "fail"),
          "review": (i.get("Review", 0), store.STAGES.get(stage, "awaiting review"), _REVIEW_TONE.get(stage, "")),
          "waiting": (i["Into Outlook"], "to go through", ""),
          "queued": (i["Into Outlook"], "queued for master", ""),
          "set_aside": (i["Into Outlook"], "set aside", "warn"),
          "drafted": (i["Ben sends"], "in Drafts; waiting on Ben", "")}.get(state)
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
    head += _draft_card(d, queued) + _order_card(d) + _checkin_card(d)
    cards.append(where)
    return page("Board", f'{d["assigned_to"] or "Task"}: {d["title"][:60]}', h1, sub, head + "".join(cards),
                actions=go, tail=FILE_JS)


def _checkin_card(d: dict[str, Any]) -> str:
    """A check-in auto-approval in its veto window: what it rests on and one
    Veto button (checkin_auto.py). Nothing once the window has passed."""
    a = d.get("checkin_auto")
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
    state = ("drafted" if mark == "drafted" else "queued" if queued else "set_aside" if mark == store.SET_ASIDE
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
    done_states = ("drafted", "set_aside")  # nothing owed: in Drafts, or held, dropped or superseded
    todo = [d for d in rows if d["state"] not in done_states]
    counts = {k: sum(1 for d in rows if d["state"] == k)
              for k in ("waiting", "review", "queued", "missing", "drafted", "set_aside")}
    # Three tiles always (UI review O2); the rest show only while they count
    # something. Each filters the cards to what it counts; a second click
    # shows them all again.
    tiles = [("waiting", "To go", counts["waiting"], "k-you", "written, not yet in Drafts", True),
             ("late", "Late", v.get("late", 0), "k-fail", "client waiting over 24h, not yet in Drafts", True),
             ("drafted", "In Drafts", counts["drafted"], "k-done", "already typed into Outlook", True),
             ("review", "Awaiting review", counts["review"], "k-info", "a dod_review must approve it first", False),
             ("queued", "Queued", counts["queued"], "k-run", "master drafts it when idle", False),
             ("set_aside", "Set aside", counts["set_aside"], "k-alt", "held, dropped or superseded by a decision", False),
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
             "set_aside": '<b class="st-waiting">set aside</b>'}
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
                if d["exists"] and d["state"] not in ("queued", "review") else "")
        body_link = file_link(d["task_id"], d["body_path"], d["exists"], Path(d["body_path"]).name)
        why = f'<div class="note">{esc(d["summary"][:300])}</div>' if d["summary"] else ""
        why = _order_chips(d) + why
        if d["blocks"]:  # nothing sees Outlook: Ben says when it went
            btns += _dep_form("clear", "", d["task_id"], "Mark sent", "/drafts")
        owed = "".join(f'<div class="note">Ben: {esc(w[:220])}</div>' for w in d["ben"])
        when_sent = (f'drafted {_age(d["drafted"]["at"], t)} · ' if d["drafted"] else "")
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


def write(conn: sqlite3.Connection, out: Path, days: int = 7) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(usage.summary(conn, days), usage.live(conn)), encoding="utf-8")
    return out


INGEST_EVERY = 30


def _normal_priority() -> None:
    """Lift this process to normal CPU, I/O and memory priority on Windows.

    Task Scheduler starts a task at priority 7 unless told otherwise: CPU
    BelowNormal, I/O and memory priority low. Best effort; a failure leaves
    the priority as it was.
    """
    import sys
    if sys.platform != "win32":
        return
    try:
        import ctypes
        from ctypes import wintypes
        k32, nt = ctypes.windll.kernel32, ctypes.windll.ntdll
        me = wintypes.HANDLE(-1)  # GetCurrentProcess(); its int restype would truncate it
        k32.SetPriorityClass(me, 0x20)  # NORMAL_PRIORITY_CLASS
        mem = ctypes.c_ulong(5)  # MEMORY_PRIORITY_NORMAL, ProcessMemoryPriority = 0
        k32.SetProcessInformation(me, 0, ctypes.byref(mem), ctypes.sizeof(mem))
        io = ctypes.c_ulong(2)  # IoPriorityNormal, ProcessIoPriority = 33
        nt.NtSetInformationProcess(me, 33, ctypes.byref(io), ctypes.sizeof(io))
    except Exception:
        pass


ERROR_LOG_MAX = 2 * 1024 * 1024


def loop_error(connect, where: str, log: Path | None = None) -> None:
    """The ingest/minder loop caught an exception (call from the except block).

    Appends the traceback to ~/.coord/dashboard-errors.log, unless the file
    is already over ERROR_LOG_MAX, and stores a short line in meta for
    store.health(). Never raises: the loop must keep going."""
    import sys
    import traceback
    exc = sys.exc_info()[1]
    tb = traceback.format_exc()
    try:
        log = log or Path.home() / ".coord" / "dashboard-errors.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        if log.exists() and log.stat().st_size >= ERROR_LOG_MAX:
            # Rotate, keeping one old file: a full log once hid every new error.
            log.replace(log.with_name(log.name + ".1"))
        with log.open("a", encoding="utf-8") as f:
            f.write(f"--- {datetime.now().isoformat(timespec='seconds')} {where}\n{tb}\n")
    except Exception:
        pass
    try:
        conn = connect()
        try:
            store.record_loop_error(conn, where, f"{type(exc).__name__}: {exc}")
        finally:
            conn.close()
    except Exception:
        pass


DRAFT_DONE = ("drafted", "set_aside")  # nothing owed: in Drafts, or held, dropped or superseded


def header_state(conn: sqlite3.Connection) -> dict[str, Any]:
    """What every page's header shows (UI review X1, X7, H1): the queue and
    drafts pills, the usage pill and the health problems. serve() caches it
    for 30 s."""
    from . import queue
    dr = store.draft_replies(conn, days=30)
    q = usage.latest_quota(conn) or {}
    try:
        warn = bool(usage.weekly_burn(conn).get("hits_limit_before_reset"))
    except Exception:
        warn = False
    return {"waiting": queue.waiting_count(conn)["total"],
            "drafts": sum(1 for d in dr["drafts"] if d["state"] not in DRAFT_DONE), "drafts_late": dr.get("late", 0),
            "quota": {"five": q.get("five_hour_pct"), "week": q.get("seven_day_pct"), "warn": warn} if q else None,
            "health": store.health(conn)}


def home_data(conn: sqlite3.Connection, hdr: dict[str, Any] | None = None) -> dict[str, Any]:
    """Everything the home page draws. `hdr` is header_state's answer when
    the caller already has it."""
    from . import direct, queue
    t = int(datetime.now().timestamp())
    hdr = hdr or header_state(conn)
    v = store.operator_view(conn)
    bq = queue.ben_queue(conn)
    head = [d for g in bq["groups"] for d in g["items"]]
    per_client: dict[str, int] = {}
    for d in head:
        per_client[d.get("client") or "unassigned"] = per_client.get(d.get("client") or "unassigned", 0) + 1
    overdue = conn.execute("SELECT COUNT(*) FROM commitments WHERE state IN ('open','slipped') "
                           "AND due_at IS NOT NULL AND due_at < ?", (t,)).fetchone()[0]
    return {"as_of": t, "waiting": queue.waiting_count(conn, t), "drafts": hdr.get("drafts", 0),
            "drafts_late": hdr.get("drafts_late", 0), "overdue": overdue, "parked": len(store.parked_tasks(conn)),
            "spark": store.done_vs_created(conn, 14, t), "running": len(v["running"]), "queued": len(v["waiting"]),
            "ready": direct.ready_items(conn, limit=5), "head": head, "per_client": per_client,
            "fleet": store.fleet(conn, v, hours.CLIENTS, hours=7 * 24)}


HOME_CSS = """<style>.kpis.home{grid-template-columns:repeat(4,minmax(0,1fr))}
ul.oneline{list-style:none;padding:0;margin:0}
ul.oneline li{display:flex;gap:8px;align-items:center;padding:5px 0;border-bottom:1px solid var(--grid)}
ul.oneline li .what{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.crows{display:grid;gap:6px}
.crow{display:grid;grid-template-columns:10px 90px 1fr 48px;gap:10px;align-items:center;color:var(--ink);text-decoration:none}
.key{display:inline-block;width:9px;height:9px;border-radius:2px;margin-left:8px}</style>"""


def _one_line(since: int, t: int, client: str | None, what: str, href: str, button: str) -> str:
    """One row on Home's Next for you: age badge, client, the item, one button."""
    return (f'<li data-since="{int(since)}">{visuals.age_badge(since, t)} <span class="age">{esc(client or "")}</span> '
            f'<a class="what" href="{href}" title="{esc(what)}">{esc(what)}</a>{button}</li>')


def home_page(h: dict[str, Any], refresh: int | None = 60) -> str:
    """Home ("/", UI review H1): what needs Ben or is stuck, whether work is
    moving, his next five, and one bar per client."""
    t, w = h["as_of"], h["waiting"]
    tiles = (("/queue", w["total"], "for you", f'{w["over_3d"]} over 3d', "k-you"),
             ("/drafts", h["drafts"], "drafts to send", f'{h["drafts_late"]} late', "k-fail"),
             ("/commitments", h["overdue"], "promises overdue", "", "k-park"),
             ("/board", h["parked"], "parked agents", "", "k-park"))
    row1 = '<div class="kpis home">' + "".join(
        f'<a class="kpi {cls}{" zero" if not n else ""}" href="{href}"><span class="n">{n}</span>'
        f'<span class="label">{esc(label)}</span><span class="hint">{esc(hint)}</span></a>'
        for href, n, label, hint, cls in tiles) + "</div>"
    sp = h["spark"]
    first = datetime.fromtimestamp(sp["start"]).strftime("%d %b")
    row2 = (f'<div class="card" id="moving"><h2>Is work moving? <span class="age">{len(sp["done"])} days</span></h2>'
            f'<p><b>{sp["done"][-1] if sp["done"] else 0}</b> done today · <b>{h["running"]}</b> running · '
            f'<b>{h["queued"]}</b> queued</p>'
            f'{visuals.sparkline([("l-made", sp["made"]), ("l-done", sp["done"])])}'
            f'<p class="age">{esc(first)} to today · <span style="color:var(--good)">done</span> vs '
            f'<span style="color:var(--s1)">created</span>; a widening gap is a growing backlog</p></div>')
    rows = [_one_line(r["created_at"], t, r.get("client"), r["title"], f'/board/task/{esc(r["root_id"])}',
                      f'<form method="post" action="/api/ready/seen" class="act"><input type="hidden" name="root" '
                      f'value="{esc(r["root_id"])}"><button>Seen</button></form>') for r in h["ready"][:5]]
    shown = h["head"][:5 - len(rows)]
    for d in shown:
        href = f'/board/task/{esc(d["task_id"])}' if d.get("task_id") else "/queue"
        rows.append(_one_line(d["created_at"], t, d.get("client"), d["what"], href,
                              f'<a class="btn" href="{href}">{"Answer" if d.get("presented") else "Open"}</a>'))
    more = w["total"] - len(shown)
    row3 = ('<div class="card" id="next"><h2>Next for you</h2>'
            + (f'<ul class="oneline">{"".join(rows)}</ul>' if rows else '<p class="clear">Nothing needs you.</p>')
            + (f'<p><a href="/queue">+{more} more → Queue</a></p>' if more > 0 else "") + "</div>")
    fl = [(r, h["per_client"].get(r["client"], 0)) for r in h["fleet"]]
    size = lambda r, you: you + r["parked"] + r.get("stalled", 0) + r["waiting"] + r["running"] + r["done"]  # noqa: E731
    busy = [(r, you) for r, you in fl if size(r, you)]
    quiet = [r["client"] for r, you in fl if not size(r, you)]
    scale = max((size(r, you) for r, you in busy), default=1)
    lines = "".join(
        f'<a class="crow" href="/board?client={quote(r["client"])}">{visuals.dot(r["state"])}'
        f'<span class="name">{esc(r["client"])}</span>'
        + visuals.bar([(you, "b-you", "for you"), (r["parked"] + r.get("stalled", 0), "b-park", "parked"),
                       (r["waiting"] + r["running"], "b-queue", "queued or running"), (r["done"], "b-done", "done 7d")], scale)
        + f'<span class="age" title="last activity">{visuals.span(t - r["last"]) if r["last"] else "never"}</span></a>'
        for r, you in busy)
    row4 = ('<div class="card" id="clients"><h2>Clients <span class="age"><i class="key b-you"></i> for you '
            '<i class="key b-park"></i> parked <i class="key b-queue"></i> queued <i class="key b-done"></i> done 7d</span></h2>'
            f'<div class="crows">{lines}</div>'
            + (f'<p class="age">{len(quiet)} quiet: {esc(", ".join(quiet))}</p>' if quiet else "") + "</div>")
    return page("Home", f"{'(' + str(w['total']) + ') ' if w['total'] else ''}coord", "Home", "",
                HOME_CSS + row1 + row2 + row3 + row4, refresh=refresh)


def health_banner(problems: list[dict[str, Any]] | None) -> str:
    """A red card listing store.health() problems; nothing when healthy."""
    if not problems:
        return ""
    rows = "".join(f'<li><b>{esc(p["text"])}</b>'
                   + (f' <span class="age">{esc(p["detail"])}</span>' if p.get("detail") else "") + "</li>"
                   for p in problems)
    return ('<div class="card grp alert" id="health"><h2>Dashboard health'
            f'<span class="count">{len(problems)}</span></h2><ul>{rows}</ul></div>')


def serve(connect, port: int = 8765, days: int = 7, open_browser: bool = False) -> int:
    """Localhost server that re-renders on every request; a background thread
    re-ingests every INGEST_EVERY seconds.

    Ingest used to run inline on "/" and /hours under a lock. Its writes wait
    on the coord servers' (busy_timeout, per transcript), so a page load took
    anywhere from 1 s to a minute and queued every other "/" behind it. Pages
    now only read; WAL readers never wait on a writer.

    That did not fix it. The stall (1.5 s to 236 s for "/", 2026-10-19) was
    the scheduled task: Task Scheduler's default priority 7 starts the process
    BelowNormal with low I/O and memory priority, so every page read lost the
    disk to whatever else the machine was doing. A copy of this server run by
    hand against the same db answered in 0.4 s at the same moments. The task
    now runs at priority 4, and _normal_priority() undoes a priority-7 launch
    in case it is ever re-registered with the default.

    "/" is also built by the ingest thread after each pass and served from
    that copy, so a page load costs no query or render time; it is at most
    one pass (INGEST_EVERY) behind, which the 60-second refresh hides.

    The page carries a 60-second meta refresh, so a browser tab left open is
    a live dashboard. Bound to 127.0.0.1 only.

    Threaded, because a browser that holds a connection open would otherwise
    stall every other request. `connect` makes one sqlite connection per
    request, since a connection cannot cross threads; ingest has one thread,
    so nothing races on the transcript offsets.
    """
    import webbrowser
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    _normal_priority()
    home: list[tuple[float, bytes]] = []  # (built at, page); one slot, swapped whole
    # minder_status, built by the ingest thread after each minder pass. It
    # walks every direct chain (1.5 s on the 2026-11-19 board, 13-15 s before
    # 9d74834), and the master-console mod asked for it every 10 s from each
    # master session via /api/parked. Served from here unless stale; the
    # queued-prompt count is always read live.
    minder: list[tuple[float, dict[str, Any]]] = []

    def build_minder(conn, owed: dict[str, list[str]] | None = None) -> dict[str, Any]:
        m = store.minder_status(conn, owed=owed)
        minder[:] = [(time.monotonic(), m)]
        return m

    def minder_status(conn) -> dict[str, Any]:
        cached = minder[0] if minder else None
        if cached and time.monotonic() - cached[0] < 2 * INGEST_EVERY:
            return {**cached[1], "queued": store.queued_operator_prompts(conn)}
        return build_minder(conn)

    def build_home(conn) -> bytes:
        body = home_page(home_data(conn, header(conn))).encode("utf-8")
        home[:] = [(time.monotonic(), body)]
        return body

    # Every page's header state (nav pills, usage pill, health dot), at most
    # 30 s old: one slot, swapped whole.
    hdr: list[tuple[float, dict[str, Any]]] = []

    def header(conn) -> dict[str, Any]:
        cached = hdr[0] if hdr else None
        if cached and time.monotonic() - cached[0] < 30:
            return cached[1]
        try:
            h = header_state(conn)
        except Exception:
            loop_error(connect, "header")
            h = {}
        hdr[:] = [(time.monotonic(), h)]
        return h

    def ingest_loop() -> None:
        while True:
            try:
                conn = connect()
                try:
                    # Its own try: a "database is locked" on the heartbeat
                    # must not skip the whole pass (minder, engine, autotask,
                    # defer...) for INGEST_EVERY.
                    try:
                        try:
                            store.heartbeat(conn)  # first, so a hung pass reads stale
                        except sqlite3.OperationalError:
                            time.sleep(2)  # behind another writer: once more, then go on
                            store.heartbeat(conn)
                    except Exception:
                        loop_error(connect, "heartbeat")
                    # The home page is built on request and cached there
                    # (2 * INGEST_EVERY), not here: 1.4-2.7 s a pass whether
                    # or not anyone looked (efficiency review 2026-11-27).
                    usage.ingest(conn)
                    # Closes intents with id-match evidence are settled in
                    # code first (store.auto_close_intents), so the minder
                    # never wakes master for them.
                    try:
                        store.auto_close_intents(conn)
                    except Exception:
                        loop_error(connect, "closes")
                    # The minder (store.minder_check) rides this pass: it
                    # reads the board and, when master owes work it is not
                    # acting on, queues one wake prompt. Its own try, so a
                    # failure there never costs an ingest.
                    owed = None
                    try:
                        mc = store.minder_check(conn)
                        if mc.get("reason") != "disabled":  # disabled reads nothing
                            owed = mc.get("owed")
                    except Exception:
                        loop_error(connect, "minder")
                    try:
                        build_minder(conn, owed)  # the owed list minder_check just read
                    except Exception:
                        loop_error(connect, "minder_status")
                    # Once a day: Ben's stale, undated loose ends are
                    # deferred behind one decision (queue.expire_due).
                    try:
                        from . import queue
                        queue.expire_due(conn)
                    except Exception:
                        loop_error(connect, "expire")
                    # Once a day: Ben's loose ends at passive workflow steps
                    # (read it / use the result) close themselves (workflows/passive.py).
                    try:
                        from .workflows import passive
                        passive.due(conn)
                    except Exception:
                        loop_error(connect, "passive")
                    # Deferred loose ends whose return date has come go
                    # back on the board, one decision per batch (defer.py).
                    try:
                        from . import defer
                        defer.reopen_due(conn)
                    except Exception:
                        loop_error(connect, "defer")
                    # Workflow cases (workflows/cases.py): attach new tasks to
                    # their case and re-derive where each open case stands.
                    # Bookkeeping only; COORD_WORKFLOW_SYNC=0 turns it off.
                    try:
                        from .workflows import cases
                        if cases.enabled():
                            cases.sync(conn)
                    except Exception:
                        loop_error(connect, "workflows")
                    # The workflow engine (workflows/engine.py) creates the
                    # next agent step's task when a result lands. Off unless
                    # COORD_WORKFLOW_ENGINE=1; never at a Ben step, never
                    # a check-in, never a dispatch.
                    try:
                        from .workflows import cases, engine
                        if cases.enabled() and engine.enabled():
                            engine.run(conn)
                    except Exception:
                        loop_error(connect, "engine")
                    # Board auto-tasking (autotask.py): client loose ends become
                    # child tasks, one undelivered per client at a time. Behind
                    # switch auto_task_loose (off); never a dispatch.
                    try:
                        from . import autotask
                        # run_loose returns a failed group with its error
                        # instead of raising; raise here so loop_error logs it.
                        errs = [g for g in autotask.run_loose(conn) if g.get("error")]
                        if errs:
                            raise RuntimeError("; ".join(f"{g['client']} from {g['source']}: {g['error']}"
                                                         for g in errs)[:500])
                    except Exception:
                        loop_error(connect, "autotask")
                    # Check-in auto-approval (checkin_auto.py): inactive until
                    # the review gate starts; behind switch auto_checkin. Only
                    # the approval is automatic, never the check-in.
                    try:
                        from . import checkin_auto
                        checkin_auto.run(conn)
                    except Exception:
                        loop_error(connect, "checkin_auto")
                    # The weekly workflow miner (workflows/propose.py): Monday
                    # 06:30 local, once a week, behind the workflow_propose switch.
                    try:
                        from .workflows import propose
                        propose.weekly(conn)
                    except Exception:
                        loop_error(connect, "propose")
                    # The idle-session reaper (reaper.py): every
                    # idle_reaper_interval minutes it ends (switch
                    # idle_reaper on) or only logs (off, the default) idle
                    # client sessions' claude.exe. Not under pytest.
                    try:
                        import sys as _sys
                        if "pytest" not in _sys.modules:
                            from . import reaper
                            reaper.tick(conn)
                    except Exception:
                        loop_error(connect, "reaper")
                    # Session upkeep (upkeep.py): the VPN probe and the
                    # restart plan for sessions on old coord code. Not under
                    # pytest: it opens sockets and lists processes.
                    try:
                        import sys as _sys
                        if "pytest" not in _sys.modules:
                            from . import upkeep
                            upkeep.tick(conn)
                    except Exception:
                        loop_error(connect, "upkeep")
                finally:
                    conn.close()
            except Exception:  # a locked db or a vanished file: the next pass gets it
                loop_error(connect, "ingest")
            time.sleep(INGEST_EVERY)

    threading.Thread(target=ingest_loop, name="ingest", daemon=True).start()
    # Names whatever thread holds the write lock past 10 s (lockwatch.py).
    # Not under pytest: tests serve throwaway boards, and their dumps landed
    # in the live ~/.coord/lock-holders.log (perf review 2026-11-19).
    import sys
    if "pytest" not in sys.modules:
        try:
            from . import lockwatch
            c = connect()
            try:
                db_file = c.execute("PRAGMA database_list").fetchone()[2]
            finally:
                c.close()
            if db_file:
                lockwatch.start(db_file)
        except Exception:  # noqa: BLE001 - a diagnostic never stops the dashboard
            loop_error(connect, "lockwatch")

    class H(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            from urllib.parse import parse_qs
            path, _, query = self.path.partition("?")
            path = path.rstrip("/")
            self._query = parse_qs(query)
            self._type, self._disp, self._sandbox = "text/html; charset=utf-8", None, False
            self._redirect = None
            conn = connect()
            try:
                try:
                    if not path.startswith("/api/"):
                        HEADER.set(header(conn))
                    body = self._body(conn, path)
                except ValueError as e:  # a bad date in the query string
                    self.send_error(400, str(e))
                    return
            finally:
                conn.close()
            if body is None:
                self.send_error(404)
                return
            if self._redirect:
                self.send_response(302)
                self.send_header("Location", self._redirect)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", self._type)
            if self._disp:
                self.send_header("Content-Disposition", f'attachment; filename="{self._disp}"')
            if self._sandbox:
                self.send_header("Content-Security-Policy", "sandbox")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj: Any, cors: str | None = None) -> None:
            body = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            if cors:
                self.send_header("Access-Control-Allow-Origin", cors)
                self.send_header("Vary", "Origin")
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _foreign(self) -> bool:
            """A POST from some other site's page in Ben's browser. Each one
            ends in a prompt to the master, so only this origin, or no browser
            at all (the mod's own fetch), may send one."""
            origin = self.headers.get("Origin")
            if origin and origin not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
                return True
            return self.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site")

        def do_OPTIONS(self):  # noqa: N802
            """CORS preflight, only for the GTK import. Chrome's Private Network
            Access asks a public page's request to localhost for the extra
            Allow-Private-Network header."""
            from . import team_time
            path = self.path.partition("?")[0].rstrip("/")
            origin = self.headers.get("Origin") or ""
            if path != "/team-time/import" or origin not in team_time.ALLOWED_ORIGINS:
                self.send_error(403, "cross-origin request refused")
                return
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Methods", "POST")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Private-Network", "true")
            self.send_header("Access-Control-Max-Age", "600")
            self.send_header("Vary", "Origin")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _team_time_import(self) -> None:
            """POST /team-time/import: one GTK period's rows, replacing that
            period. From the GTK page (CORS), or no browser at all."""
            from . import team_time
            origin = self.headers.get("Origin")
            if origin and origin not in team_time.ALLOWED_ORIGINS:
                self.send_error(403, "cross-origin request refused")
                return
            n = int(self.headers.get("Content-Length") or 0)
            if n > team_time.MAX_BODY:
                self._json(413, {"ok": False, "error": "body too large"}, origin)
                return
            try:
                payload = json.loads(self.rfile.read(n).decode("utf-8") or "null")
                conn = connect()
                try:
                    target = team_time.path_for(conn)
                finally:
                    conn.close()
                e = team_time.save(target, payload)
            except (ValueError, UnicodeDecodeError) as err:  # JSONDecodeError is a ValueError
                self._json(400, {"ok": False, "error": str(err)}, origin)
                return
            self._json(200, {"ok": True, "period": e["period"], "people": len(e["people"]),
                             "rows": sum(len(p["rows"]) for p in e["people"])}, origin)

        def do_POST(self):  # noqa: N802
            from urllib.parse import parse_qs
            path = self.path.partition("?")[0].rstrip("/")
            if path == "/team-time/import":
                self._team_time_import()
                return
            if self._foreign():
                self.send_error(403, "cross-origin request refused")
                return
            n = int(self.headers.get("Content-Length") or 0)
            form = parse_qs(self.rfile.read(n).decode("utf-8")) if n else {}
            conn = connect()
            try:
                if path == "/api/prompt":
                    try:
                        one = lambda k: (form.get(k) or [""])[0]  # noqa: E731
                        r = store.queue_operator_prompt(conn, one("action"), one("task") or None, one("comment"),
                                                        one("question") or None, one("option") or None,
                                                        intent_id=one("intent") or None,
                                                        email={k: one(k) for k in
                                                               ("client", "sender", "summary", "received")})
                    except ValueError as e:
                        self._json(400, {"ok": False, "error": str(e)})
                        return
                    if "json" in (self.headers.get("Accept") or ""):
                        self._json(200, r)
                        return
                    self.send_response(303)
                    back = (form.get("back") or ["/board"])[0]
                    if not re.fullmatch(r"(/board(/task/[0-9a-f]{12})?|/intents(\?[\w=&%+.-]*)?)", back):
                        back = "/board"
                    sent = r.get("intent_id") or "1"
                    self.send_header("Location", back + ("&" if "?" in back else "?") + f"queued={sent}")
                    self.end_headers()
                    return
                if path == "/api/workflow-proposal":  # Approve / Defer / Reject on /workflows/proposed/<id>
                    from .workflows import propose
                    pid, act = (form.get("id") or [""])[0], (form.get("action") or [""])[0]
                    try:
                        if act == "approve":
                            propose.adopt(conn, pid)
                        elif act in ("reject", "defer"):
                            propose.reject(conn, pid, defer=act == "defer")
                        else:
                            raise ValueError(f"unknown action {act!r}")
                    except (KeyError, ValueError) as e:
                        self._json(400, {"ok": False, "error": str(e)})
                        return
                    self.send_response(303)
                    self.send_header("Location", "/workflows/proposed/" + re.sub(r"[^A-Za-z0-9+_-]", "", pid))
                    self.end_headers()
                    return
                if path == "/api/open":  # a file link on a task or deliverables page
                    tid, want = (form.get("task") or [""])[0], (form.get("path") or [""])[0]
                    how = (form.get("how") or ["open"])[0]
                    f = store.task_file(conn, tid, want) if how in ("open", "reveal") else None
                    if f is None:
                        self._json(404, {"ok": False, "error": "not a file on this task"})
                        return
                    try:
                        open_path(f, how)
                    except OSError as e:  # no app for the type, or it vanished since the check
                        self._json(500, {"ok": False, "error": str(e)})
                        return
                    self._json(200, {"ok": True, "path": str(f), "how": how})
                    return
                if path == "/api/meeting/assign":  # the Hours page's Classify button
                    one = lambda k: (form.get(k) or [""])[0].strip()  # noqa: E731
                    # The page posts subject.N / client.N per row; a bare subject/client is one pick.
                    keys = [k[8:] for k in form if k.startswith("subject.")] if "subject" not in form else [None]
                    sfx = lambda k, i: f"{k}.{i}" if i is not None else k  # noqa: E731
                    picks = [(one(sfx("subject", i)), one(sfx("client", i))) for i in keys]
                    picks = [(s, c) for s, c in picks if c]
                    if not picks or not all(s for s, _ in picks):
                        self._json(400, {"ok": False, "error": "pick a client for at least one subject"})
                        return
                    try:
                        meetings.seed(conn)
                        meetings.assign_many(conn, picks)
                    except ValueError as e:
                        self._json(400, {"ok": False, "error": str(e)})
                        return
                    back = one("back")
                    if not re.fullmatch(r"/hours(\?[\w=&%+.-]*)?", back):
                        back = "/hours"
                    self.send_response(303)
                    self.send_header("Location", back)
                    self.end_headers()
                    return
                if path == "/api/dep":  # the Order card and the drafts walk
                    one = lambda k: (form.get(k) or [""])[0].strip()  # noqa: E731
                    try:
                        act, task, blocker = one("action"), one("task"), one("blocker")
                        if act == "add":
                            store.add_dep(conn, task, blocker, one("note"))
                        elif act == "remove":
                            store.remove_dep(conn, task, blocker)
                        elif act == "clear":
                            store.clear_blocker(conn, blocker)
                        else:
                            raise ValueError(f"unknown action {act!r}")
                    except ValueError as e:
                        self._json(400, {"ok": False, "error": str(e)})
                        return
                    back = one("back")
                    if not re.fullmatch(r"/board/task/[0-9a-f]{12}|/drafts", back):
                        back = "/board"
                    self.send_response(303)
                    self.send_header("Location", back)
                    self.end_headers()
                    return
                if path == "/api/queue":  # the batch on /queue: Ben's own clicks
                    from . import queue
                    act = (form.get("action") or [""])[0]
                    ids = form.get("id") or []
                    answers = {k[2:]: v[0] for k, v in form.items() if k.startswith("a.")}
                    try:
                        ret = ((form.get("return_date") or [""])[0].strip()
                               or (form.get("return_on") or [""])[0].strip() or None)
                        r = queue.apply(conn, act, ids, answers, (form.get("note") or [""])[0],
                                        return_on=ret if act == "defer" else None)
                    except (ValueError, KeyError) as e:
                        self._json(400, {"ok": False, "error": str(e)})
                        return
                    if "json" in (self.headers.get("Accept") or ""):
                        self._json(200, r)
                        return
                    word = {"agent": "sent to agents", "defer": "deferred", "drop": "dropped",
                            "answer": "answers sent to master"}[act]
                    if r.get("return_on"):
                        word += f', back {r["return_on"]}'
                    self.send_response(303)
                    self.send_header("Location", "/queue?done=" + quote(f'{r["count"]} {word}'))
                    self.end_headers()
                    return
                if path == "/api/commitment":  # /commitments: Ben's Done, Drop and Re-date
                    from . import commitments
                    one = lambda k: (form.get(k) or [""])[0].strip()  # noqa: E731
                    try:
                        r = commitments.act(conn, one("action"), one("id"), one("due") or None, one("note"))
                    except ValueError as e:
                        self._json(400, {"ok": False, "error": str(e)})
                        return
                    if "json" in (self.headers.get("Accept") or ""):
                        self._json(200, r)
                        return
                    word = {"done": "kept", "drop": "dropped", "redate": "re-dated"}[one("action")]
                    self.send_response(303)
                    self.send_header("Location", "/commitments?done=" + quote(f'{one("id")} {word}'))
                    self.end_headers()
                    return
                if path == "/api/project":  # /client/<key>: Ben's add, edit and attach
                    from . import projects
                    one = lambda k: (form.get(k) or [""])[0].strip()  # noqa: E731
                    act = one("action")
                    try:
                        if act == "add":
                            if one("client") not in client_keys(conn):
                                raise ValueError(f"unknown client {one('client')!r}")
                            projects.add(conn, one("client"), one("title"), one("goal") or None, one("pipeline") or None)
                        elif act == "set":
                            projects.update(conn, one("project"), by="ben",
                                            **{k: (form.get(k) or [None])[0] for k in
                                               ("title", "goal", "state", "summary", "next_step")},
                                            pipeline_ids=(form.get("pipeline") or [None])[0])
                        elif act == "attach":
                            if not form.get("task"):
                                raise ValueError("tick at least one task")
                            projects.attach(conn, one("project"), form["task"])
                        else:
                            raise ValueError(f"unknown action {act!r}")
                    except ValueError as e:
                        self._json(400, {"ok": False, "error": str(e)})
                        return
                    back = one("back")
                    if not re.fullmatch(r"/client/[\w%.-]+", back):
                        back = "/clients"
                    self.send_response(303)
                    self.send_header("Location", back)
                    self.end_headers()
                    return
                if path == "/api/checkin-veto":  # Veto on /board/task: Ben's click cancels a check-in auto-approval
                    from . import checkin_auto
                    tid = (form.get("task") or [""])[0].strip()
                    try:
                        checkin_auto.veto(conn, tid)
                        conn.commit()
                    except ValueError as e:
                        self._json(400, {"ok": False, "error": str(e)})
                        return
                    self.send_response(303)
                    self.send_header("Location", "/board/task/" + re.sub(r"[^0-9a-f]", "", tid))
                    self.end_headers()
                    return
                if path == "/api/promote":  # Promote on /deliverables: Ben's click, never an agent's
                    try:
                        r = store.promote(conn, (form.get("task") or [""])[0].strip(),
                                          path=(form.get("path") or [""])[0].strip() or None)
                    except ValueError as e:
                        self._json(400, {"ok": False, "error": str(e)})
                        return
                    if "json" in (self.headers.get("Accept") or ""):
                        self._json(200, r)
                        return
                    self.send_response(303)
                    self.send_header("Location", promote_back((form.get("back") or [""])[0], r["version"]))
                    self.end_headers()
                    return
                if path == "/api/session/seen":  # the mod's heartbeat while its session is mid-turn
                    store.mark_seen(conn, (form.get("taker") or ["master"])[0])
                    self._json(200, {"ok": True})
                    return
                if path == "/api/prompts/take":  # taker=desk from Master - Desk, else the worker
                    taker = (form.get("taker") or ["master"])[0]
                    self._json(200, {"prompt": store.take_operator_prompt(conn, taker)})
                    return
                if path == "/api/upkeep/claim":  # the mod's tick: one upkeep app call (upkeep.py)
                    from . import upkeep
                    self._json(200, {"upkeep": upkeep.claim(conn, (form.get("claimer") or [""])[0])})
                    return
                if path == "/api/upkeep/report":  # the mod's answer for that call
                    from . import upkeep
                    one = lambda k: (form.get(k) or [""])[0].strip()  # noqa: E731
                    try:
                        usage = json.loads(one("usage")) if one("usage") else None
                    except ValueError:
                        usage = None
                    try:
                        r = upkeep.report(conn, one("key"), running=one("running") or None,
                                          status=one("status") or None, usage=usage, detail=one("detail") or None)
                    except ValueError as e:
                        self._json(400, {"ok": False, "error": str(e)})
                        return
                    self._json(200, r)
                    return
                if path == "/api/dispatch/claim":  # the mod's tick: one task to send, under a lease
                    from . import sessions
                    self._json(200, {"dispatch": sessions.claim(conn, (form.get("claimer") or [""])[0])})
                    return
                if path == "/api/dispatch/sent":  # the mod's report on that send
                    from . import sessions
                    one = lambda k: (form.get(k) or [""])[0].strip()  # noqa: E731
                    try:
                        r = sessions.dispatch_sent(conn, one("task_id"), one("status"), one("detail"))
                    except ValueError as e:
                        self._json(400, {"ok": False, "error": str(e)})
                        return
                    self._json(200, r)
                    return
                if path == "/api/dispatch/manual":  # coord-rules saw master hand-send "Do task <id>"
                    from . import sessions
                    one = lambda k: (form.get(k) or [""])[0].strip()  # noqa: E731
                    try:
                        r = sessions.mark_manual(conn, one("task_id"), one("session_id") or None,
                                                 phase=one("phase") or "sent", detail=one("detail") or None)
                    except ValueError as e:
                        self._json(400, {"ok": False, "error": str(e)})
                        return
                    self._json(409 if r.get("conflict") else 200, r)  # 409: auto-dispatch is sending now
                    return
                if path == "/api/pipeline-note/claim":  # the mod's tick: one SharePoint note, under a lease
                    from . import queue
                    self._json(200, {"note": queue.pipeline_note_claim(conn)})
                    return
                if path == "/api/pipeline-note/done":  # the mod's report on that add_task_note
                    from . import queue
                    one = lambda k: (form.get(k) or [""])[0].strip()  # noqa: E731
                    try:
                        r = queue.pipeline_note_done(conn, one("task_id"), one("status"), one("detail"))
                    except ValueError as e:
                        self._json(400, {"ok": False, "error": str(e)})
                        return
                    self._json(200, r)
                    return
                if path in ("/api/pipeline/proposal", "/api/pipeline/set"):  # Ben's clicks on /pipeline
                    from . import pipeline
                    one = lambda k: (form.get(k) or [""])[0].strip()  # noqa: E731
                    back = one("back")
                    if not re.fullmatch(r"/pipeline(\?client=[\w%.+-]*)?", back):
                        back = "/pipeline"
                    try:
                        if path == "/api/pipeline/proposal":
                            r = pipeline.decide(conn, one("proposal"), one("action"), one("item") or None)
                            done = f'proposal {r["proposal_id"]}: ' + (
                                f'linked to item {r["pipeline_id"]}, {r["relinked"]} task(s) moved'
                                if "pipeline_id" in r else r["state"])
                        else:
                            r = pipeline.set_task(conn, one("task"), one("item"))
                            done = f'task {r["task_id"]}: line {r["pipeline_task_id"] or "none"}'
                        key = "done"
                    except (KeyError, ValueError) as e:
                        if "json" in (self.headers.get("Accept") or ""):
                            self._json(400, {"ok": False, "error": str(e)})
                            return
                        done, key = str(e).strip("'\""), "error"
                    else:
                        if "json" in (self.headers.get("Accept") or ""):
                            self._json(200, r)
                            return
                    self.send_response(303)
                    self.send_header("Location", back + ("&" if "?" in back else "?") + f"{key}={quote(done[:300])}")
                    self.end_headers()
                    return
                if path == "/api/pipeline/sync":  # the worker's mod: get_pipeline's answer, every 30 minutes
                    from . import pipeline
                    try:
                        r = pipeline.sync(conn, (form.get("payload") or [""])[0])
                    except ValueError as e:
                        self._json(400, {"ok": False, "error": str(e)})
                        return
                    self._json(200, r)
                    return
                if path == "/api/pipeline/sync/report":  # the worker's mod: each sync stage, so a silent failure shows
                    from . import pipeline
                    g = lambda k: (form.get(k) or [""])[0]
                    self._json(200, pipeline.sync_report(conn, g("stage") or "unknown", g("ok") == "1", g("detail")))
                    return
                if path == "/api/pipeline/create/claim":  # the mod's tick: one approved proposal, under a lease
                    from . import pipeline
                    self._json(200, {"create": pipeline.claim_create(conn)})
                    return
                if path == "/api/pipeline/create/done":  # the mod's report on that create_task
                    from . import pipeline
                    one = lambda k: (form.get(k) or [""])[0].strip()  # noqa: E731
                    try:
                        r = pipeline.create_done(conn, one("proposal_id"), one("status"), one("detail"),
                                                 one("item_id") or None)
                    except (KeyError, ValueError) as e:
                        self._json(400, {"ok": False, "error": str(e)})
                        return
                    self._json(200, r)
                    return
                if path == "/api/ready/claim":  # the mod's tick: one finished direct ask to toast
                    from . import direct
                    self._json(200, {"ready": direct.claim_announce(conn, (form.get("claimer") or ["master"])[0])})
                    return
                if path == "/api/ready/seen":  # Seen on /board's Ready for you card
                    from . import direct
                    root = (form.get("root") or [""])[0].strip()
                    ok = direct.valid_id(root) and direct.mark_seen(conn, root)
                    if "json" in (self.headers.get("Accept") or ""):
                        self._json(200, {"ok": ok})
                        return
                    self.send_response(303)
                    self.send_header("Location", "/board")
                    self.end_headers()
                    return
                if path == "/api/worker/wake":  # the desk's tick: should it wake the worker?
                    self._json(200, {"wake": store.claim_worker_wake(conn)})
                    return
                if path == "/api/question/close":  # the band answered it in chat
                    self._json(200, {"closed": store.close_question(conn, (form.get("question") or [None])[0])})
                    return
            finally:
                conn.close()
            self.send_error(404)

        def _body(self, conn, path):
            if path == "/api/parked":
                self._type = "application/json"
                from . import lookup
                return json.dumps({"parked": store.parked_tasks(conn),
                                   "queued": store.queued_operator_prompts(conn),
                                   "question": lookup.label_question(conn, store.current_question(conn)),
                                   "minder": minder_status(conn),
                                   "actions": {k: v for k, v in store.OPERATOR_ACTIONS.items()
                                               if k in store.PAGE_ACTIONS and k != "redispatch"}}
                                  ).encode("utf-8")
            if path == "/api/ready":
                from . import direct
                self._type = "application/json"
                return json.dumps({"ready": direct.ready_items(conn)}).encode("utf-8")
            if path == "/api/health":
                self._type = "application/json"
                problems = store.health(conn)
                return json.dumps({"ok": not problems, "problems": problems,
                                   "heartbeat_age_s": store.heartbeat_age(conn)}).encode("utf-8")
            if path == "/board":
                v = store.operator_view(conn)
                v["parked"] = store.parked_tasks(conn)
                v["queued"] = store.queued_operator_prompts(conn)
                from . import lookup
                v["question"] = lookup.label_question(conn, store.current_question(conn))
                v["minder"] = minder_status(conn)
                from . import direct
                v["ready"] = direct.ready_items(conn)
                v["fleet"] = store.fleet(conn, v, hours.CLIENTS)
                v["activity"] = store.activity(conn)
                from . import sessions
                v["idle"] = sessions.idle_sessions(conn)
                from . import commitments
                commitments.annotate(v, commitments.due_map(conn))
                try:  # today's meeting briefs; never costs the board
                    from .workflows import briefs
                    v["briefs_card"] = briefs.board_card(briefs.today(conn, int(time.time())))
                except Exception:
                    v["briefs_card"] = ""
                from . import pipeline_page
                v["pipeline_strip"] = pipeline_page.board_strip(conn)
                v["waiting_total"] = header(conn).get("waiting", 0)
                client = (self._query.get("client") or [""])[0].strip() or None
                return board_page(v, client=client).encode("utf-8")
            if path == "/upkeep":
                from . import upkeep
                return page("Upkeep", "coord upkeep", "Session upkeep",
                            "VPN watch, parked re-dispatch, clear checks, restarts after a coord update",
                            upkeep.page_html(conn), refresh=60).encode("utf-8")
            if path == "/pipeline":
                from . import pipeline, pipeline_page
                client = (self._query.get("client") or [""])[0].strip() or None
                keys = [k for k in client_keys(conn) if k not in pipeline.NOT_CLIENTS]
                if client and client not in keys:
                    return None
                err = (self._query.get("error") or [""])[0]
                flash = err or (self._query.get("done") or [""])[0] or None
                return pipeline_page.pipeline_page(pipeline.lines(conn, client), client, keys, flash,
                                                   bad=bool(err)).encode("utf-8")
            if m := re.fullmatch(r"/board/question/(\d+)/file", path):
                # Only the path master stored with the question (store._question_doc
                # held it to the agents and client folders), never one a request names.
                f = store.question_file(conn, m.group(1))
                if f is None:
                    return None
                ext = f.suffix.lower()
                if ext in INLINE_TYPES:
                    self._type, self._sandbox = INLINE_TYPES[ext], ext in (".html", ".htm")
                else:
                    self._type, self._disp = "application/octet-stream", f.name
                return f.read_bytes()
            if path.startswith("/board/task/"):
                tid = path.rsplit("/", 1)[1]
                return task_page(store.task_detail(conn, tid), tid,
                                 queued="queued" in self._query).encode("utf-8")
            if path == "/clients":
                from . import client_pages, projects
                t = int(time.time())
                return client_pages.clients_page(projects.clients_overview(conn, client_keys(conn), t), t).encode("utf-8")
            if path.startswith("/client/"):
                from urllib.parse import unquote
                from . import client_pages, projects
                key = unquote(path[len("/client/"):])
                if key not in client_keys(conn):
                    return None
                from . import commitments
                view = commitments.annotate(projects.client_view(conn, key), commitments.due_map(conn))
                return client_pages.client_page(view).encode("utf-8")
            if path == "/deliverables":
                # Not `days`: assigning it here would shadow serve()'s and break "/".
                window = int((self._query.get("days") or ["14"])[0] or 14)
                client = (self._query.get("client") or [""])[0].strip() or None
                v = store.deliverables(conn, days=max(1, min(window, 365)), client=client)
                v["q"] = (self._query.get("q") or [""])[0].strip()
                return deliverables_page(v).encode("utf-8")
            if path == "/find":
                from . import lookup
                q = (self._query.get("q") or [""])[0].strip()[:200]
                client = (self._query.get("client") or [""])[0].strip() or None
                r = lookup.find(conn, q, client)
                known = lookup.labels(conn, lookup.ids_in(*(n["text"] for n in r["notes"]),
                                                          *(n.get("because") for n in r["notes"])))
                return lookup.find_page(r, client_keys(conn), known).encode("utf-8")
            if m := re.fullmatch(r"/id/([0-9a-zA-Z]{2,12})", path):
                # Any id, one click: the task page when it is a task, else /find on it.
                tid = m.group(1).lower()
                if conn.execute("SELECT 1 FROM tasks WHERE id=?", (tid,)).fetchone():
                    self._redirect = f"/board/task/{tid}"
                else:
                    self._redirect = f"/find?q={tid}"
                return b""
            if path == "/queue":
                from . import lookup, queue
                bq = queue.ben_queue(conn)
                bq["id_labels"] = lookup.labels(conn, lookup.ids_in(
                    *(d["what"] for g in bq["groups"] for d in g["items"]),
                    *(d["what"] for d in bq.get("deferred", []))))
                return queue_page(bq, (self._query.get("done") or [""])[0][:200], None,
                                  (self._query.get("client") or [""])[0].strip() or None,
                                  (self._query.get("age") or [""])[0].strip() or None).encode("utf-8")
            if path == "/commitments":
                from . import commitments
                client = (self._query.get("client") or [""])[0].strip() or None
                st = (self._query.get("state") or ["live"])[0].strip() or "live"
                st = st if st in COMMITMENT_STATES else "live"
                commitments.sweep(conn)
                rows = commitments.list_commitments(conn, client, None if st == "all" else st)
                return commitments_page(rows, client_keys(conn), client, st,
                                        (self._query.get("done") or [""])[0][:200]).encode("utf-8")
            if path == "/drafts":
                window = int((self._query.get("days") or ["30"])[0] or 30)
                client = (self._query.get("client") or [""])[0].strip() or None
                return drafts_page(store.draft_replies(conn, days=max(1, min(window, 365)),
                                                       client=client)).encode("utf-8")
            if path.startswith("/brief/"):
                from urllib.parse import unquote
                from .workflows import briefs
                b = briefs.brief(conn, unquote(path[len("/brief/"):]), int(time.time()))
                return briefs.render(b).encode("utf-8") if b else None
            if path == "/workflows/proposed" or path.startswith("/workflows/proposed/"):
                from .workflows import propose
                return (propose.render(conn, path[len("/workflows/proposed/"):] or None) or "").encode("utf-8") or None
            if path == "/workflows":
                from .workflows import view
                wf = (self._query.get("wf") or [""])[0].strip() or None
                waits = (self._query.get("waits") or [""])[0].strip() or None
                return view.render(view.overview(conn), wf, waits).encode("utf-8")
            if path == "/intents":
                window = int((self._query.get("days") or ["7"])[0] or 7)
                client = (self._query.get("client") or [""])[0].strip() or None
                v = store.triage_emails(conn, days=max(1, min(window, 90)), client=client)
                v["owed"] = "owed" in self._query
                v["queued"] = (self._query.get("queued") or [""])[0]
                return intents_page(v).encode("utf-8")
            if path == "/deliverables/file":
                f = store.deliverable_path(conn, (self._query.get("task") or [""])[0],
                                           (self._query.get("path") or [""])[0])
                if f is None:
                    return None
                ext = f.suffix.lower()
                if ext in INLINE_TYPES:
                    # An agent wrote this HTML; it must not script the dashboard's origin.
                    self._type, self._sandbox = INLINE_TYPES[ext], ext in (".html", ".htm")
                else:
                    self._type, self._disp = "application/octet-stream", f.name
                return f.read_bytes()
            if path in ("/team-time", "/team-time.csv"):
                from . import team_time
                data = team_time.load(team_time.path_for(conn))
                period = (self._query.get("period") or [""])[0].strip() or None
                if path == "/team-time.csv":
                    known = team_time.periods(data)
                    period = period if period in known else (known[0] if known else None)
                    if period is None:
                        return None
                    self._type = "text/csv; charset=utf-8"
                    self._disp = f"team-time-{team_time.period_date(period).isoformat()}.csv"
                    return team_time.to_csv(data["periods"][period]).encode("utf-8")
                return team_time_page(data, period).encode("utf-8")
            if path in ("/hours", "/hours.csv"):
                start, end, client = hours_range(self._query)
                rows = hours.breakdown(conn, start, end, client)
                if path == "/hours.csv":
                    self._type, self._disp = "text/csv; charset=utf-8", f"hours-{start}-{end}.csv"
                    return hours_csv(rows).encode("utf-8")
                un = meetings.unclassified(conn, hours.parse_day(start), hours.parse_day(end))
                return hours_page(rows, start, end, client, hours.push_to_pipeline(conn, rows), unclassified=un,
                                  choices=sorted(set(hours._clients(conn).values()))).encode("utf-8")
            if path == "/usage":
                return render(usage.summary(conn, days), usage.live(conn), refresh=60).encode("utf-8")
            if path == "":
                cached = home[0] if home else None
                if cached and time.monotonic() - cached[0] < 2 * INGEST_EVERY:
                    return cached[1]
                return build_home(conn)  # built on request, then cached
            return None

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    srv.daemon_threads = True
    url = f"http://127.0.0.1:{port}/"
    print(f"serving {url}  (Ctrl+C to stop)")
    if open_browser:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0
