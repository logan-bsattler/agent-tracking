"""/m: the board for a phone. Same data as /board (serve() builds one view
for both), laid out for one thumb: today's flow and the agent mix as
pictures, the three master buttons, master's open question, then the things
that move work along (Ready for you, Parked, Failed) as cards with one
button each, and the clients as a grid of lights.

Every button posts to the endpoints /board already uses (/api/prompt,
/api/ready/seen) with Accept: application/json, so nothing new can be
queued from here that /board could not queue. Reached from a phone through
`tailscale serve`; see COORD_ALLOWED_ORIGINS in report.serve.

Kept out of report.py, which imports this lazily from its request handler.
"""

from __future__ import annotations

import math
from typing import Any

from .report import esc

STATE_ORDER = {"failed": 0, "running": 1, "stalled": 2, "parked": 3, "idle": 4}
NEXT_MAX = 5
FAILED_MAX = 8


def _age(ts: float | int | None, t: int) -> str:
    if not ts:
        return ""
    s = max(0, int(t - ts))
    for size, unit in ((86400, "d"), (3600, "h"), (60, "m")):
        if s >= size:
            return f"{s // size}{unit}"
    return "now"


def _ring(done: int, created: int) -> str:
    """Today's flow as a ring: the green arc is done's share of done + created."""
    total = done + created
    frac = done / total if total else 0
    r, c = 52, 2 * math.pi * 52
    return (f'<svg class="ring" viewBox="0 0 120 120" aria-hidden="true">'
            f'<circle cx="60" cy="60" r="{r}" class="ring-bg"/>'
            f'<circle cx="60" cy="60" r="{r}" class="ring-fg" stroke-dasharray="{c * frac:.1f} {c:.1f}" '
            f'transform="rotate(-90 60 60)"/></svg>')


def _bar(parts: list[tuple[int, str]]) -> str:
    total = sum(n for n, _ in parts)
    if not total:
        return '<div class="bar empty"></div>'
    return '<div class="bar">' + "".join(
        f'<i class="{cls}" style="flex:{n}"></i>' for n, cls in parts if n) + "</div>"


def _post(path: str, fields: dict[str, str], label: str, cls: str = "", gone: bool = False) -> str:
    """A button the page's script sends as a form post; `gone` removes its card on success."""
    data = "".join(f' data-f-{esc(k)}="{esc(v)}"' for k, v in fields.items())
    return (f'<button class="btn {cls}" data-post="{esc(path)}"{data}'
            f'{" data-gone=1" if gone else ""}>{esc(label)}</button>')


def _card(client: str, title: str, href: str, age: str, button: str = "", tone: str = "") -> str:
    return (f'<div class="card {tone}"><div class="body"><div class="meta"><span class="tag">{esc(client or "—")}</span>'
            f'<span class="age">{esc(age)}</span></div>'
            f'<a class="title" href="{esc(href)}">{esc(title)}</a></div>'
            + (f'<div class="side">{button}</div>' if button else "") + "</div>")


def _section(sid: str, title: str, n: int, body: str, tone: str = "") -> str:
    if not n:
        return ""
    return (f'<section id="{sid}" class="{tone}"><h2>{esc(title)}<b>{n}</b></h2>{body}</section>')


def mobile_page(v: dict[str, Any]) -> str:
    """`v` is the /board view (serve()'s board_view)."""
    t = int(v["as_of"])
    needs = v.get("needs_you") or []
    failed = [d for d in needs if d.get("failed")]
    parked = v.get("parked") or []
    running, waiting = v.get("running") or [], v.get("waiting") or []
    stalled = [d for d in v.get("master_owes") or [] if d.get("stalled") and not d.get("parked")]
    done = len([d for d in v.get("recent") or [] if t - d["since"] <= 86400])
    created = len(v.get("created_today") or [])
    waiting_on_you = v.get("waiting_total", len(needs))
    ready = v.get("ready") or []
    q = v.get("question")
    net = done - created

    # Hero: what waits on Ben, and today's flow.
    hero = (f'<div class="hero"><a class="you" href="/queue"><span class="n">{waiting_on_you}</span>'
            f'<span class="l">waiting on you</span></a>'
            f'<div class="flow">{_ring(done, created)}<div class="flow-txt">'
            f'<span class="n {"good" if net >= 0 else "bad"}">{"+" if net >= 0 else ""}{net}</span>'
            f'<span class="l">net today</span><span class="s">{done} done · {created} new</span></div></div></div>')

    agents = [(len(running), "c-run", "Running"), (len(waiting), "c-wait", "Waiting"),
              (len(parked) + len(stalled), "c-park", "Parked"), (len(failed), "c-fail", "Failed")]
    agent_strip = (f'<div class="agents">{_bar([(n, c) for n, c, _ in agents])}<div class="legend">'
                   + "".join(f'<a href="#{"failed" if c == "c-fail" else "parked" if c == "c-park" else "clients"}" '
                             f'class="{c}{" zero" if not n else ""}"><span class="n">{n}</span>'
                             f'<span class="l">{lab}</span></a>' for n, c, lab in agents)
                   + "</div></div>")

    queued = v.get("queued", 0)
    actions = ('<div class="actions">'
               + _post("/api/prompt", {"action": "next"}, "Next question", "primary big")
               + _post("/api/prompt", {"action": "board"}, "Board check")
               + _post("/api/prompt", {"action": "cleanup"}, "Cleanup")
               + "</div>"
               + (f'<p class="queued">{queued} queued for master</p>' if queued else ""))

    ask = ""
    if q:
        tid = q.get("task_id") or ""
        btns = "".join(
            _post("/api/prompt", {"action": "answer", "question": str(q["id"]), "option": str(i)}, o,
                  "primary" if i == q.get("recommended") else "", gone=True)
            for i, o in enumerate(q.get("options") or []))
        open_link = f' <a href="/board/task/{esc(tid)}">open</a>' if tid else ""
        ask = (f'<section id="ask" class="ask"><h2>Master asks</h2><div class="card hl">'
               f'<p class="q">{esc(q.get("question_labeled") or q.get("question") or "")}{open_link}</p>'
               f'<div class="opts">{btns}</div></div></section>')

    ready_cards = "".join(
        _card(r.get("client") or "", r["title"], f'/board/task/{r["root_id"]}', _age(r.get("created_at"), t),
              _post("/api/ready/seen", {"root": r["root_id"]}, "✓", "round", gone=True), "swipe")
        for r in ready)
    parked_cards = "".join(
        _card(d["client"], d["title"], f'/board/task/{d["id"]}',
              f'parked {d.get("parks", 1)}× · {_age(d.get("parked_at"), t)}',
              _post("/api/prompt", {"action": "redispatch", "task": d["id"]}, "Re-dispatch", "primary", gone=True),
              "t-park")
        for d in parked)
    failed_cards = "".join(
        _card(d["client"], d["title"], f'/board/task/{d["id"]}' if d.get("id") else "/board#needs",
              _age(d["since"], t),
              _post("/api/prompt", {"action": "go", "task": d["id"]}, "Go", gone=True) if d.get("id") else "",
              "t-fail")
        for d in sorted(failed, key=lambda d: -d["since"])[:FAILED_MAX])

    rest = sorted((d for d in needs if not d.get("failed")),
                  key=lambda d: (bool(d.get("waits_on")), d["since"]))[:NEXT_MAX]
    next_cards = "".join(
        _card(d["client"], d["title"], f'/board/task/{d["id"]}' if d.get("id") else "/queue", _age(d["since"], t))
        for d in rest)

    fleet = sorted(v.get("fleet") or [], key=lambda r: (STATE_ORDER.get(r["state"], 9), -(r.get("last") or 0)))
    tiles = "".join(
        f'<a class="tile st-{esc(r["state"])}" href="/board?client={esc(r["client"])}">'
        f'<div class="th"><i class="light"></i><b>{esc(r["client"])}</b><span>{esc(r["state"])}</span></div>'
        + _bar([(r.get("running", 0), "c-run"), (r.get("stalled", 0) + r.get("parked", 0), "c-park"),
                (r.get("waiting", 0), "c-wait"), (r.get("failed", 0), "c-fail"), (r.get("needs", 0), "c-you"),
                (r.get("done", 0), "c-done")])
        + (f'<div class="doing">{esc((r.get("task") or "")[:60])}</div>' if r.get("task") else "")
        + f'<div class="last">{esc(_age(r.get("last"), t) + " ago" if r.get("last") else "quiet")}</div></a>'
        for r in fleet)

    ok = v.get("health_ok", True)
    body = (f'<header><span class="brand"><i class="dot {"ok" if ok else "bad"}"></i>coord</span>'
            f'<span class="upd" id="upd" data-t="{t}">just now</span>'
            f'<a class="full" href="/board">Full board</a></header><main>'
            f'{hero}{agent_strip}{actions}{ask}'
            + _section("failed", "Failed", len(failed), failed_cards, "danger")
            + _section("parked", "Parked", len(parked), parked_cards)
            + _section("ready", "Ready for you", len(ready),
                       '<p class="hint">Swipe right or tap ✓ to clear.</p>' + ready_cards)
            + _section("next", "Next for you", len(rest), next_cards
                       + (f'<a class="more" href="/queue">All {waiting_on_you} on /queue →</a>'
                          if waiting_on_you > len(rest) else ""))
            + (f'<section id="clients"><h2>Clients<b>{len(fleet)}</b></h2><div class="grid">{tiles}</div></section>'
               if fleet else "")
            + (('<section><p class="clear">All clear. Nothing waits on you.</p></section>')
               if not (ready or failed or parked or rest or q) else "")
            + '</main><div id="toast" role="status"></div>')

    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
            '<meta name="theme-color" content="#0f1115"><meta name="apple-mobile-web-app-capable" content="yes">'
            '<meta name="mobile-web-app-capable" content="yes">'
            f'<title>{"(" + str(waiting_on_you) + ") " if waiting_on_you else ""}coord</title>'
            f'<style>{CSS}</style></head><body>{body}<script>{JS}</script></body></html>')


CSS = """
:root{--bg:#f4f5f7;--surface:#fff;--ink:#14161a;--ink2:#5b616b;--line:#e3e6ea;
--run:#2f7cf6;--wait:#8b95a5;--park:#e8a33d;--fail:#e5484d;--you:#8e5cf7;--done:#30a46c;--good:#30a46c}
@media (prefers-color-scheme:dark){:root{--bg:#0f1115;--surface:#181b21;--ink:#eceef2;--ink2:#9aa1ad;--line:#272b33}}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.4 -apple-system,BlinkMacSystemFont,"Segoe UI",system-ui,sans-serif;
padding-bottom:env(safe-area-inset-bottom)}
header{position:sticky;top:0;z-index:5;display:flex;align-items:center;gap:10px;padding:calc(10px + env(safe-area-inset-top)) 16px 10px;
background:color-mix(in srgb,var(--bg) 88%,transparent);backdrop-filter:blur(10px);border-bottom:1px solid var(--line)}
.brand{font-weight:700;font-size:17px;display:flex;align-items:center;gap:7px}
.dot{width:9px;height:9px;border-radius:50%;display:inline-block}.dot.ok{background:var(--good)}.dot.bad{background:var(--fail)}
.upd{color:var(--ink2);font-size:12px;flex:1}.full{color:var(--run);text-decoration:none;font-size:14px}
main{padding:14px 14px 40px;max-width:640px;margin:0 auto}
a{color:inherit}
.hero{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.hero>*{background:var(--surface);border-radius:18px;padding:16px;border:1px solid var(--line)}
.you{text-decoration:none;display:flex;flex-direction:column;justify-content:center;background:linear-gradient(135deg,var(--you),#6a3fe0)!important;
color:#fff;border:0!important}
.you .n{font-size:46px;font-weight:800;line-height:1;font-variant-numeric:tabular-nums}.you .l{opacity:.9;margin-top:4px}
.flow{display:flex;align-items:center;gap:10px}
.ring{width:64px;height:64px;flex:none}.ring circle{fill:none;stroke-width:14}.ring-bg{stroke:var(--line)}
.ring-fg{stroke:var(--done);stroke-linecap:round}
.flow-txt{display:flex;flex-direction:column}.flow-txt .n{font-size:26px;font-weight:800;line-height:1}
.n.good{color:var(--good)}.n.bad{color:var(--fail)}.flow-txt .l{font-size:13px}.flow-txt .s{font-size:11.5px;color:var(--ink2)}
.agents{background:var(--surface);border:1px solid var(--line);border-radius:18px;padding:14px;margin-top:12px}
.bar{display:flex;height:10px;border-radius:6px;overflow:hidden;background:var(--line);gap:2px}
.bar i{display:block;height:100%}.bar.empty{opacity:.6}
.c-run{background:var(--run)}.c-wait{background:var(--wait)}.c-park{background:var(--park)}.c-fail{background:var(--fail)}
.c-you{background:var(--you)}.c-done{background:var(--done)}
.legend{display:grid;grid-template-columns:repeat(4,1fr);margin-top:12px;text-align:center}
.legend a{text-decoration:none;background:none!important;display:flex;flex-direction:column}
.legend a.c-run .n{color:var(--run)}.legend a.c-park .n{color:var(--park)}.legend a.c-fail .n{color:var(--fail)}.legend a.zero{opacity:.45}
.legend .n{font-size:24px;font-weight:800;font-variant-numeric:tabular-nums}.legend .l{font-size:12px;color:var(--ink2)}
.actions{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-top:14px}
.btn{font:inherit;font-weight:600;border:1px solid var(--line);background:var(--surface);color:var(--ink);
border-radius:14px;padding:12px 14px;min-height:46px;cursor:pointer;transition:transform .08s,opacity .2s}
.btn:active{transform:scale(.97)}.btn.primary{background:var(--run);border-color:var(--run);color:#fff}
.btn.big{grid-column:1/-1;font-size:17px;min-height:56px}.btn[disabled]{opacity:.5}
.queued{color:var(--ink2);font-size:12.5px;text-align:center;margin:8px 0 0}
section{margin-top:22px}
h2{font-size:13px;text-transform:uppercase;letter-spacing:.06em;color:var(--ink2);margin:0 4px 8px;display:flex;align-items:center;gap:8px}
h2 b{background:var(--line);color:var(--ink);border-radius:10px;padding:1px 8px;font-size:12px;letter-spacing:0}
section.danger h2{color:var(--fail)}section.danger h2 b{background:var(--fail);color:#fff}
.hint{color:var(--ink2);font-size:12px;margin:-4px 4px 8px}
.card{background:var(--surface);border:1px solid var(--line);border-radius:14px;padding:12px 14px;margin-bottom:8px;
border-left:5px solid var(--you);transition:transform .25s,opacity .25s,max-height .3s,margin .3s,padding .3s;max-height:400px;overflow:hidden;touch-action:pan-y}
.card.t-park{border-left-color:var(--park)}.card.t-fail{border-left-color:var(--fail)}.card.hl{border-left-color:var(--run);display:block}
.card.out{opacity:0;transform:translateX(110%);max-height:0;margin:0;padding-top:0;padding-bottom:0;border-width:0}
.meta{display:flex;justify-content:space-between;font-size:12px;color:var(--ink2);margin-bottom:4px}
.tag{font-weight:700;color:var(--ink)}
.card{display:flex;gap:12px;align-items:center}.card .body{flex:1;min-width:0}
.title{text-decoration:none;font-weight:500;display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
.side{flex:none}.side .btn{min-height:44px;padding:8px 14px}
.btn.round{width:48px;height:48px;padding:0;border-radius:50%;font-size:20px;color:var(--good);border-color:color-mix(in srgb,var(--good) 45%,var(--line))}
.q{margin:0 0 10px;font-weight:500}.q a{color:var(--run)}
.opts{display:flex;flex-direction:column;gap:8px}.opts .btn{text-align:left}
.more{display:block;text-align:center;color:var(--run);text-decoration:none;padding:8px;font-size:14px}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.tile{background:var(--surface);border:1px solid var(--line);border-radius:14px;padding:12px;text-decoration:none;display:flex;flex-direction:column;gap:8px}
.th{display:flex;align-items:center;gap:6px}.th b{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.th span{font-size:11px;color:var(--ink2)}
.light{width:10px;height:10px;border-radius:50%;background:var(--wait);flex:none}
.st-running .light{background:var(--run);box-shadow:0 0 0 4px color-mix(in srgb,var(--run) 25%,transparent);animation:pulse 1.6s infinite}
.st-failed{border-color:var(--fail)}.st-failed .light{background:var(--fail)}
.st-parked .light,.st-stalled .light{background:var(--park)}.st-idle{opacity:.75}
@keyframes pulse{50%{box-shadow:0 0 0 7px transparent}}
.doing{font-size:12px;color:var(--ink2);display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.last{font-size:11px;color:var(--ink2)}
.clear{text-align:center;color:var(--good);font-weight:700;font-size:17px;padding:20px}
#toast{position:fixed;left:50%;bottom:calc(20px + env(safe-area-inset-bottom));transform:translate(-50%,40px);opacity:0;
background:var(--ink);color:var(--bg);padding:10px 16px;border-radius:12px;font-size:14px;transition:.25s;pointer-events:none;max-width:90vw}
#toast.show{opacity:1;transform:translate(-50%,0)}#toast.err{background:var(--fail);color:#fff}
"""

# Posts each data-post button as a form (the fields are its data-f-* attributes),
# swipes Ready cards right to Seen, and reloads every 45 s while the page is
# visible and untouched, keeping the scroll position.
JS = """
const toast=(m,err)=>{const t=document.getElementById('toast');t.textContent=m;t.className='show'+(err?' err':'');
  clearTimeout(t._h);t._h=setTimeout(()=>t.className='',2200)};
let busy=0,touched=Date.now();
async function send(b){if(b.disabled)return;b.disabled=true;busy++;
  const f=new URLSearchParams();for(const[k,v]of Object.entries(b.dataset))if(k.startsWith('f')&&k.length>1)
    f.append(k[1].toLowerCase()+k.slice(2),v);
  try{const r=await fetch(b.dataset.post,{method:'POST',body:f,headers:{'Accept':'application/json'}});
    const j=await r.json().catch(()=>({}));
    if(!r.ok||j.ok===false)throw new Error(j.error||('HTTP '+r.status));
    toast(b.dataset.post.endsWith('/seen')?'Cleared':'Sent to master ✓');
    const c=b.closest('.ask')||b.closest('.card');if(b.dataset.gone&&c){c.classList.add('out');setTimeout(()=>c.remove(),350)}
    else b.disabled=false}
  catch(e){toast('Failed: '+e.message,true);b.disabled=false}finally{busy--}}
document.addEventListener('click',e=>{const b=e.target.closest('[data-post]');if(b){e.preventDefault();send(b)}});
document.querySelectorAll('.card.swipe').forEach(c=>{let x0=null,dx=0;
  c.addEventListener('touchstart',e=>{x0=e.touches[0].clientX;dx=0;c.style.transition='none'},{passive:true});
  c.addEventListener('touchmove',e=>{if(x0===null)return;dx=Math.max(0,e.touches[0].clientX-x0);
    c.style.transform=`translateX(${dx}px)`;c.style.opacity=1-dx/400},{passive:true});
  c.addEventListener('touchend',()=>{c.style.transition='';const b=c.querySelector('[data-post]');
    if(dx>110&&b){send(b)}else{c.style.transform='';c.style.opacity=''}x0=null})});
['touchstart','scroll','click'].forEach(ev=>addEventListener(ev,()=>touched=Date.now(),{passive:true}));
const up=document.getElementById('upd'),t0=Date.now();
setInterval(()=>{const s=Math.round((Date.now()-t0)/1000);up.textContent=s<10?'just now':'updated '+(s<60?s+'s':Math.floor(s/60)+'m')+' ago';
  if(document.visibilityState==='visible'&&!busy&&Date.now()-touched>15000&&s>=45){
    sessionStorage.setItem('m-y',scrollY);location.reload()}},5000);
addEventListener('load',()=>{const y=sessionStorage.getItem('m-y');if(y!==null){scrollTo(0,+y);sessionStorage.removeItem('m-y')}});
document.addEventListener('visibilitychange',()=>{if(document.visibilityState==='visible'&&Date.now()-t0>45000)location.reload()});
"""
