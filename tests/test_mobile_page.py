"""/m, the phone board: renders from the same view as /board, and its posts
are accepted from an origin named in COORD_ALLOWED_ORIGINS and refused from
any other."""

from __future__ import annotations

import functools
import json
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from coord_mcp import config
from coord_mcp.db import connect
from coord_mcp.mobile_page import mobile_page

TAILNET = "https://pc.tail0000.ts.net"


def _view(**over):
    v = {"as_of": 1_000_000, "needs_you": [], "running": [], "waiting": [], "master_owes": [], "recent": [],
         "parked": [], "ready": [], "fleet": [], "created_today": [], "question": None, "waiting_total": 0}
    v.update(over)
    return v


def test_all_clear_when_nothing_waits():
    html = mobile_page(_view())
    assert "All clear" in html and 'data-post="/api/prompt"' in html  # the three master buttons still show


def test_cards_carry_their_one_button():
    t = 1_000_000
    html = mobile_page(_view(
        ready=[{"root_id": "aaaaaaaaaaaa", "title": "Ready <one>", "client": "MAG", "created_at": t - 3600}],
        parked=[{"id": "bbbbbbbbbbbb", "title": "Parked one", "client": "LNK", "parked_at": t - 60, "parks": 2}],
        needs_you=[{"id": "cccccccccccc", "title": "Broke", "client": "Moog", "since": t - 10, "failed": True}],
        question={"id": 7, "question": "Ship it?", "options": ["Yes", "No"], "recommended": 0},
        fleet=[{"client": "MAG", "state": "running", "running": 1, "waiting": 0, "parked": 0, "failed": 0,
                "needs": 0, "done": 3, "task": "doing x", "last": t - 30}],
        waiting_total=1))
    assert 'data-post="/api/ready/seen" data-f-root="aaaaaaaaaaaa"' in html
    assert 'data-f-action="redispatch" data-f-task="bbbbbbbbbbbb"' in html
    assert 'data-f-action="go" data-f-task="cccccccccccc"' in html
    assert 'data-f-action="answer" data-f-question="7" data-f-option="0"' in html
    assert "Ready &lt;one&gt;" in html and "Ready <one>" not in html  # titles are escaped
    assert html.index('id="failed"') < html.index('id="parked"') < html.index('id="ready"')


def test_served_and_origin_checked(tmp_path, monkeypatch):
    from coord_mcp import report
    config.FIXED["require_pipeline"] = False
    monkeypatch.setattr(report, "EXTRA_ORIGINS", (TAILNET,))
    make = functools.partial(connect, tmp_path / "m.db")
    make().close()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    threading.Thread(target=report.serve, args=(make, port), daemon=True).start()
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.05)
    base = f"http://127.0.0.1:{port}"
    page = urllib.request.urlopen(base + "/m", timeout=20).read().decode()
    assert "<title>" in page and "Next question" in page

    def post(origin):
        req = urllib.request.Request(base + "/api/ready/seen", data=urllib.parse.urlencode({"root": "0" * 12}).encode(),
                                     headers={"Accept": "application/json", "Origin": origin})
        try:
            r = urllib.request.urlopen(req, timeout=10)
            return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, None

    assert post("https://evil.example.com")[0] == 403
    status, body = post(TAILNET)
    assert status == 200 and body == {"ok": False}  # accepted; no such item
