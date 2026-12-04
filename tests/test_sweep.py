"""The stale-process sweep (coord_mcp/sweep.py). Listing and kill are fakes."""

from __future__ import annotations

import pytest

from coord_mcp import sweep
from coord_mcp.db import connect

T = 2_000_000_000.0
H = 3600
PS = r"C:\windows\System32\WindowsPowerShell\v1.0\powershell.exe"
LAUNCH = f'"{PS}" -NoProfile -Command "$__claudeCodeScript = $env:CLAUDE_CODE_SHELL_LAUNCHER_SCRIPT; ..."'
SCRIPT = (f'"{PS}" -NoProfile -File C:\\Users\\b\\AppData\\Local\\Temp\\claude\\s\\0202\\scratchpad\\exp3.ps1 '
          r"C:\Users\b\AppData\Local\Temp\claude\s\0202\scratchpad\out")
WORD = r'"C:\Program Files\Microsoft Office\Root\Office16\WINWORD.EXE" /Automation -Embedding'


def _p(pid, ppid, name, cmd, age_h):
    return {"pid": pid, "ppid": ppid, "name": name, "cmd": cmd, "mb": 1, "created": T - age_h * H}


def _machine():
    ps = [_p(10, 1, "powershell.exe", LAUNCH, 21), _p(11, 10, "powershell.exe", SCRIPT, 21),  # hung: end 10
          _p(20, 1, "powershell.exe", LAUNCH, 0.5), _p(21, 20, "powershell.exe", SCRIPT, 0.5),  # fresh: keep
          _p(30, 2, "WINWORD.EXE", WORD, 21),                                                   # orphan Word: end
          _p(31, 2, "WINWORD.EXE", r'"C:\...\WINWORD.EXE" /n "C:\docs\a.docx"', 30),         # Ben's Word: keep
          _p(40, 1, "powershell.exe", PS, 50),                                                  # his window: keep
          _p(41, 1, "powershell.exe", LAUNCH, 30)]                                              # idle launcher: keep
    return {p["pid"]: p for p in ps}


@pytest.fixture()
def conn(tmp_path):
    c = connect(tmp_path / "t.db")
    yield c
    c.close()


def test_plan_ends_only_old_scratchpad_scripts_and_office_automation():
    rows = sweep.plan(_machine(), T, 2)
    assert [(r["pid"], r["kind"], r["what"]) for r in rows] == [
        (10, "scratchpad script", "exp3.ps1"), (30, "Office automation", "WINWORD.EXE")]


def test_script_without_launcher_parent_is_ended_itself():
    m = _machine()
    m[11]["ppid"] = 999
    assert 11 in [r["pid"] for r in sweep.plan(m, T, 2)]


def test_run_kills_and_logs(conn, tmp_path):
    killed = []
    res = sweep.run(conn, now_ts=T, lister=_machine, killer=lambda pid: (killed.append(pid), (True, ""))[1],
                    log=tmp_path / "sweep.log")
    assert killed == [10, 30] and res["ended"] == 2
    assert "ENDED scratchpad script exp3.ps1 pid 10" in (tmp_path / "sweep.log").read_text()


def test_dry_run_kills_nothing_and_writes_no_log(conn, tmp_path):
    res = sweep.run(conn, kill=False, now_ts=T, lister=_machine, killer=lambda pid: pytest.fail("killed"),
                    log=tmp_path / "sweep.log")
    assert len(res["rows"]) == 2 and not (tmp_path / "sweep.log").exists()


def test_reused_pid_is_left_alone(conn, tmp_path):
    calls = iter([_machine(), {**_machine(), 30: _p(30, 2, "notepad.exe", "notepad", 21)}])
    killed = []
    sweep.run(conn, now_ts=T, lister=lambda: next(calls), killer=lambda pid: (killed.append(pid), (True, ""))[1],
              log=tmp_path / "sweep.log")
    assert killed == [10]
    assert "SKIP  Office automation WINWORD.EXE pid 30" in (tmp_path / "sweep.log").read_text()


def test_setting_moves_the_age(conn):
    from coord_mcp import config
    config.set_setting(conn, "sweep_hours", 24)
    assert sweep.plan(_machine(), T, config.setting(conn, "sweep_hours")) == []


def test_tick_runs_once_an_hour_and_is_quiet_when_nothing_to_end(conn, tmp_path):
    kw = dict(lister=_machine, killer=lambda pid: (True, ""), log=tmp_path / "s.log")
    assert sweep.tick(conn, now_ts=T, **kw)["ended"] == 2
    assert sweep.tick(conn, now_ts=T + 60, **kw) is None          # within the hour
    assert sweep.tick(conn, now_ts=T + H + 1, lister=dict, killer=kw["killer"]) is None  # nothing to end


def test_cim_time():
    from coord_mcp.reaper import _cim_time
    assert _cim_time("/Date(1796386246406)/") == 1796386246.406
    assert _cim_time(None) == 0.0
