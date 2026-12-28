"""Dashboard: write the static report, run the ingest loop, serve the pages.

The pages live in report_usage.py, report_board.py and report_pages.py and are
re-exported at the bottom, so `report.X` works for every name.

Static HTML usage report. No server, no external assets, inline SVG.

Built to answer one question: where did the week's budget go? So it reads in
that order: limits now, limits over time, spend per day by model, when in the
day it burns, then which projects and sessions did the spending.
"""

from __future__ import annotations

import contextvars
import html
from urllib.parse import quote, urlencode
import json
import os
import re
import subprocess
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from . import hours, meetings, store, usage, visuals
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


DRAFT_DONE = store.DRAFT_DONE  # nothing owed: in Drafts, set aside, or Ben sent his own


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
            "fleet": store.fleet(conn, v, hours.CLIENTS, hours=7 * 24), "to_test": _to_test(conn)}


def _to_test(conn: sqlite3.Connection) -> int:
    from . import proof
    return len(proof.to_test(conn)) if proof.active(conn) else 0


HOME_CSS = """<style>.kpis.home{grid-template-columns:repeat(5,minmax(0,1fr))}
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
             ("/board", h["parked"], "parked agents", "", "k-park"),
             ("/tests", h.get("to_test", 0), "to test by hand", "", "k-you"))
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
                      f'value="{esc(r["root_id"])}"><input type="hidden" name="back" value="/"><button>Seen</button></form>')
            for r in h["ready"][:5]]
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


# Origins besides 127.0.0.1/localhost whose pages may post to the dashboard:
# the phone's view through `tailscale serve` (https://<pc>.<tailnet>.ts.net).
# Comma-separated, exact origins only, e.g. COORD_ALLOWED_ORIGINS=https://pc.tail1234.ts.net
EXTRA_ORIGINS = tuple(o.strip().rstrip("/") for o in os.environ.get("COORD_ALLOWED_ORIGINS", "").split(",")
                      if o.strip())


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
                    # must not skip the whole pass for INGEST_EVERY.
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
                    # The background jobs, one list (loop.py): each logged
                    # under its own name when it fails, each counted in
                    # events.py as acted / no-op / error.
                    from . import loop
                    loop.run(conn, connect, loop_error, after={"minder": lambda c, res: build_minder(
                        c, (res or {}).get("owed") if (res or {}).get("reason") != "disabled" else None)})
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
            if origin and origin not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}", *EXTRA_ORIGINS):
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
                        elif act == "arrived":  # Got it: the awaited email landed
                            from . import waits
                            waits.arrived(conn, task, by="Ben, dashboard")
                        elif act == "remove" and blocker.startswith("email:"):
                            from . import waits
                            waits.remove_email(conn, task)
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
                if path == "/api/proof":  # Ben's call on /tests: check in untested, test by hand, hold, passed
                    from . import proof
                    tid = re.sub(r"[^0-9a-f]", "", (form.get("task") or [""])[0])
                    loc = "/tests#t-" + tid
                    try:
                        proof.act(conn, tid, (form.get("call") or [""])[0].strip())
                        conn.commit()
                    except ValueError as e:
                        loc = "/tests?" + urlencode({"error": str(e)[:200]})
                    self.send_response(303)
                    self.send_header("Location", loc)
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
                if path == "/api/estimate-write/claim":  # the mod's tick: one approved estimate, under a lease
                    from . import estimate_writeback
                    self._json(200, {"write": estimate_writeback.claim(conn)})
                    return
                if path == "/api/estimate-write/done":  # the mod's report: what the item reads now
                    from . import estimate_writeback
                    one = lambda k: (form.get(k) or [""])[0].strip()  # noqa: E731
                    try:
                        r = estimate_writeback.done(
                            conn, one("item_id"), one("status"), float(one("low")) if one("low") else None,
                            float(one("high")) if one("high") else None, one("detail"))
                    except ValueError as e:
                        self._json(400, {"ok": False, "error": str(e)})
                        return
                    self._json(200, r)
                    return
                if path == "/api/ready/claim":  # the mod's tick: one finished direct ask to toast
                    from . import direct
                    self._json(200, {"ready": direct.claim_announce(conn, (form.get("claimer") or ["master"])[0])})
                    return
                if path == "/api/ready/seen":  # Seen on /board's Ready for you card and Home's Next for you
                    from . import direct
                    root = (form.get("root") or [""])[0].strip()
                    ok = direct.valid_id(root) and direct.mark_seen(conn, root)
                    if "json" in (self.headers.get("Accept") or ""):
                        self._json(200, {"ok": ok})
                        return
                    back = (form.get("back") or ["/board"])[0]
                    if ok and back == "/":
                        build_home(conn)  # Home serves a cached page; rebuild it so the item is gone
                    self.send_response(303)
                    self.send_header("Location", back if back in ("/", "/board") else "/board")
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

        def _board_view(self, conn) -> dict[str, Any]:
            """What /board and /m draw: one view, so the phone never disagrees with the desk."""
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
            from . import task_list
            v["created_today"] = task_list.list_tasks(conn, created_since="today",
                                                      limit=task_list.LIST_MAX)["tasks"]
            return v

        def _body(self, conn, path):
            if path == "/api/parked":
                self._type = "application/json"
                from . import lookup
                return json.dumps({"parked": store.parked_tasks(conn),
                                   "queued": store.queued_operator_prompts(conn),
                                   "question": lookup.label_question(conn, store.current_question(conn)),
                                   "minder": {k: v for k, v in minder_status(conn).items() if k != "owed_items"},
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
                v = self._board_view(conn)
                client = (self._query.get("client") or [""])[0].strip() or None
                created = (self._query.get("created") or [""])[0].strip() or None
                return board_page(v, client=client, created=created).encode("utf-8")
            if path == "/m":  # the board for a phone (mobile_page.py), same view
                from .mobile_page import mobile_page
                v = self._board_view(conn)
                v["health_ok"] = not header(conn).get("health")
                return mobile_page(v).encode("utf-8")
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
            if path == "/tests":  # code to test by hand (proof.py)
                from . import proof, tests_page
                flash = (self._query.get("error") or [""])[0] or None
                return tests_page.tests_page(proof.to_test(conn), proof.active(conn), flash).encode("utf-8")
            if path == "/urgent":
                from . import priority, urgent_page
                level = (self._query.get("level") or ["high"])[0].strip()
                if level not in priority.LEVELS:
                    return None
                client = (self._query.get("client") or [""])[0].strip() or None
                return urgent_page.urgent_page(priority.listing(conn, level, client)).encode("utf-8")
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


# ------------------------------------------------------------ split modules
# report.py was split by job (simplicity review S8). Every moved name is
# re-exported here, so `report.X` keeps working for callers and tests.
# Moved code reads patched names (tests monkeypatch them on this module)
# through `_report.X`, so a patch here still reaches it.
from .report_usage import (  # noqa: E402,F401
    BAND_KPI,
    CSS,
    H,
    JS,
    MODEL_SLOTS,
    PB,
    PL,
    PR,
    PT,
    SLOT_NAMES,
    W,
    _live_row,
    _span,
    _tile,
    _top_rounded,
    _yaxis,
    attribution_chart,
    band,
    daily_chart,
    esc,
    family,
    group_sessions,
    hour_chart,
    kpis,
    model_table,
    money,
    now_section,
    project_table,
    quota_chart,
    render,
    runway_chart,
    session_table,
    tokens,
    when,
)
from .report_board import (  # noqa: E402,F401
    AGE_BUCKETS,
    CHROME_CSS,
    HEADER,
    MORE,
    TABS,
    _header,
    BOARD_CSS,
    CENTER_CSS,
    COLLAPSE_CSS,
    COLLAPSE_JS,
    DRAFT_CSS,
    EVENT_WORDS,
    ID_CSS,
    MINDER_TITLE,
    NAV,
    NEED_TYPES,
    POLISH_CSS,
    SEEN_BOX,
    SEEN_JS,
    STALE_DAYS,
    THEME_HEAD,
    THEME_JS,
    _age,
    _age_bucket,
    _answer_buttons,
    _button,
    _by_client,
    _day_label,
    _dep_form,
    _done,
    _fleet,
    _idle,
    _in_flight,
    _items,
    _kpis,
    _next_up,
    _order_card,
    _order_chips,
    _owed_card,
    _ready_card,
    _task_link,
    _timeline,
    board_page,
    due_chip,
    minder_line,
    need_type,
    question_doc_href,
    return_chip,
)
from .report_pages import (  # noqa: E402,F401
    COMMITMENT_STATES,
    DELIVERABLES_JS,
    DRAFTS_JS,
    FILE_JS,
    FOLDER_SVG,
    INLINE_TYPES,
    INTENTS_JS,
    QUEUE_JS,
    ROUTE_WORDS,
    _CODE_STEPS,
    _DELIVERABLE_STEPS,
    _DRAFT_STEPS,
    _REVIEW_TONE,
    _WAITS_LABEL,
    _WHO_LABEL,
    _case_nodes,
    _checkin_card,
    _compose_link,
    _draft_card,
    _draft_envelope,
    _h,
    _intent_go,
    _linker,
    _next_link,
    _nodes_at,
    _size,
    _th,
    _val,
    _workflow_kv,
    billing_period,
    client_keys,
    commitments_page,
    deliverable_stepper,
    deliverables_page,
    draft_stepper,
    drafts_page,
    file_link,
    hours_csv,
    hours_page,
    hours_range,
    intents_page,
    open_path,
    page,
    promote_back,
    queue_page,
    stepper,
    task_page,
    team_time_page,
    workflow_stepper,
)
