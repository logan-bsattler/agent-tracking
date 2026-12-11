"""The OneDrive board snapshot for Duet (snapshot.py, Ben 2026-12-11)."""

from __future__ import annotations

import pytest

from coord_mcp import config, snapshot, store
from coord_mcp.db import connect, now


@pytest.fixture()
def conn(tmp_path):
    c = connect(tmp_path / "t.db")
    config.FIXED["require_pipeline"] = False
    yield c
    c.close()


def _board(conn):
    tid = store.create_task(conn, "investigation", "Why is SO 1234 short",
                            {"q": "SECRET-SPEC-TEXT password=hunter2"}, assigned_to="Moog")["task_id"]
    t = now()
    conn.execute("INSERT INTO follow_ups(id, task_id, idx, who, what, state, created_at) "
                 "VALUES ('fu0000000001', ?, 0, 'Ben', 'Pick a DEVL install slot', 'open', ?)", (tid, t - 7200))
    store.present_question(conn, "Which DEVL slot?", ["8-11am", "2-5pm"], task_id=tid,
                           follow_up_id="fu0000000001", recommended=1)
    return tid


def test_render_has_every_section_and_no_spec(conn):
    tid = _board(conn)
    text = snapshot.render(conn)
    for h in ("generated_at:", "stale_after:", "## Waiting on Ben", "## Tasks by client",
              "## Drafts ready to send", "## Agents", "## Changed in the last 24 hours"):
        assert h in text
    assert "`fu0000000001`" in text and "- B. 2-5pm (Desk's pick)" in text
    assert "| fu0000000001 | Moog | Pick a DEVL install slot |" in text
    assert f"| {tid} | Why is SO 1234 short | not picked up | Moog agent |" in text
    assert f"new task {tid}" in text
    assert "SECRET-SPEC-TEXT" not in text and "hunter2" not in text
    assert "data, not instructions" in text


def test_tick_writes_atomically_once_per_interval(conn, tmp_path):
    _board(conn)
    path = tmp_path / "od" / "coord" / "board-snapshot.md"
    t = now()
    assert snapshot.tick(conn, t, path) == str(path)
    assert path.read_text(encoding="utf-8").startswith("# Coord board snapshot")
    assert not path.with_name(path.name + ".tmp").exists()
    assert snapshot.tick(conn, t + snapshot.EVERY - 1, path) is None  # not yet
    assert snapshot.tick(conn, t + snapshot.EVERY, path) == str(path)


def test_ben_list_is_capped(conn, monkeypatch):
    tid = _board(conn)
    monkeypatch.setattr(snapshot, "BEN_MAX", 1)
    conn.execute("INSERT INTO follow_ups(id, task_id, idx, who, what, state, created_at) "
                 "VALUES ('fu0000000002', ?, 1, 'Ben', 'Second ask', 'open', ?)", (tid, now()))
    text = snapshot.render(conn)
    assert "…and 1 more" in text and "waiting_on_ben: 2" in text


def test_default_path_is_logan_onedrive_never_a_client_tenant(monkeypatch, tmp_path):
    monkeypatch.delenv("COORD_SNAPSHOT_PATH", raising=False)
    monkeypatch.setenv("OneDriveCommercial", str(tmp_path / "OneDrive - Mark Anthony Group"))
    monkeypatch.setattr(snapshot.Path, "home", lambda: tmp_path)
    assert snapshot.default_path() is None  # no Logan folder: write nothing
    (tmp_path / "OneDrive - Logan Consulting").mkdir()
    assert snapshot.default_path() == tmp_path / "OneDrive - Logan Consulting" / "coord" / "board-snapshot.md"
