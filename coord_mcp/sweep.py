"""Stale-process sweep: end scratchpad scripts and Office automation left hung.

A client agent sometimes runs a PowerShell script from its scratchpad that
drives Word or Excel through COM. If Office stops on a dialog nobody can see,
the script waits forever and its Claude shell stays open behind it, and so
does the hidden Office instance (2026-12-03: exp3.ps1 / exp5.ps1 and a
WINWORD.EXE /Automation, all found 21 hours later).

Once an hour the dashboard ends, when older than setting sweep_hours (2):
  - a powershell.exe / pwsh.exe running a .ps1 from a Claude scratchpad
    (...\\Temp\\claude\\s\\<id>\\scratchpad\\). When its parent is the Claude
    shell launcher, the parent's tree goes with it;
  - WINWORD.EXE / EXCEL.EXE started with /Automation (only scripts start
    those; a document you opened yourself never has the flag).

Nothing else: not your own PowerShell windows, not Office documents, not
claude.exe. A pid is checked again right before the kill (same name, same
command line, same start time), so a reused pid is never touched. Every
pass with something to end writes to ~/.coord/sweep.log.

    python -m coord_mcp.sweep              # dry run: what it would end
    python -m coord_mcp.sweep --yes        # end them now
    python -m coord_mcp.sweep log [-n 40]  # the tail of sweep.log
    python -m coord_mcp.queue setting sweep_hours 3
"""

from __future__ import annotations

import argparse
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable

from . import config, reaper
from .db import default_db_path

SHELLS = {"powershell.exe", "pwsh.exe"}
OFFICE = {"winword.exe", "excel.exe"}
SCRATCH = re.compile(r"\\temp\\claude\\s\\[^\\]+\\scratchpad\\[^\"]*?\.ps1", re.I)
LAUNCHER = "CLAUDE_CODE_SHELL_LAUNCHER_SCRIPT"
TICK_KEY = "sweep:last_tick"
EVERY = 3600

Procs = dict[int, dict[str, Any]]


def _kind(p: dict[str, Any]) -> str | None:
    name, cmd = (p.get("name") or "").lower(), p.get("cmd") or ""
    if name in SHELLS and SCRATCH.search(cmd):
        return "scratchpad script"
    if name in OFFICE and "/automation" in cmd.lower():
        return "Office automation"
    return None


def plan(procs: Procs, now_ts: float, hours: float) -> list[dict[str, Any]]:
    """What to end: one row per kill target, oldest first."""
    out: dict[int, dict[str, Any]] = {}
    for p in procs.values():
        kind = _kind(p)
        created = p.get("created") or 0
        if not kind or not created or now_ts - created < hours * 3600:
            continue
        target = p
        parent = procs.get(p["ppid"])
        if kind == "scratchpad script" and parent and LAUNCHER in (parent.get("cmd") or ""):
            target = parent
        m = SCRATCH.search(p["cmd"])
        out[target["pid"]] = {"pid": target["pid"], "kind": kind, "name": p["name"],
                              "age_h": round((now_ts - created) / 3600, 1),
                              "what": m.group(0).rsplit("\\", 1)[-1] if m else p["name"],
                              "check": [(q["pid"], q["name"], q["cmd"], q.get("created")) for q in (p, target)]}
    return sorted(out.values(), key=lambda r: -r["age_h"])


def _same(fresh: Procs, check: list[tuple]) -> bool:
    return all(pid in fresh and (fresh[pid]["name"], fresh[pid]["cmd"], fresh[pid].get("created")) == (n, c, t)
               for pid, n, c, t in check)


def log_path() -> Path:
    return default_db_path().parent / "sweep.log"


def run(conn: sqlite3.Connection, *, kill: bool = True, now_ts: float | None = None,
        lister: Callable[[], Procs] = reaper.list_processes,
        killer: Callable[[int], tuple[bool, str]] = reaper.kill_tree, log: Path | None = None) -> dict[str, Any]:
    hours = config.setting(conn, "sweep_hours")
    t = time.time() if now_ts is None else now_ts
    rows = plan(lister(), t, hours)
    fresh = lister() if kill and rows else {}
    stamp, lines, ended = time.strftime("%Y-%m-%d %H:%M"), [], 0
    for r in rows:
        who = f"{r['kind']} {r['what']} pid {r['pid']} ({r['age_h']} h)"
        if not kill:
            lines.append(f"{stamp} DRY   would end {who}")
            continue
        if not _same(fresh, r["check"]):
            r["ended"] = False
            lines.append(f"{stamp} SKIP  {who}: pid changed")
            continue
        ok, detail = killer(r["pid"])
        r["ended"] = ok
        ended += ok
        lines.append(f"{stamp} {'ENDED' if ok else 'FAIL '} {who}" + ("" if ok else f": {detail}"))
    if lines and kill:
        reaper._log(lines, log or log_path())
    return {"live": kill, "rows": rows, "ended": ended, "lines": lines} if rows else {"live": kill, "rows": []}


def tick(conn: sqlite3.Connection, now_ts: float | None = None, **kw: Any) -> dict[str, Any] | None:
    """The dashboard's call: a pass once an hour; None between passes and
    when there was nothing to end (so a quiet pass counts as a no-op)."""
    t = time.time() if now_ts is None else now_ts
    r = conn.execute("SELECT value FROM meta WHERE key=?", (TICK_KEY,)).fetchone()
    if r is not None and t - float(r[0] or 0) < EVERY:
        return None
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", (TICK_KEY, str(t)))
    conn.commit()
    res = run(conn, now_ts=t, **kw)
    return res if res["rows"] else None


def main(argv: list[str] | None = None) -> int:
    from .db import connect
    p = argparse.ArgumentParser(prog="python -m coord_mcp.sweep",
                                description="End hung scratchpad scripts and Office automation.")
    p.add_argument("cmd", nargs="?", choices=["run", "log"], default="run")
    p.add_argument("--yes", action="store_true", help="end them now (default: dry run)")
    p.add_argument("-n", type=int, default=40, help="log lines to show")
    a = p.parse_args(argv)
    if a.cmd == "log":
        try:
            print("\n".join(log_path().read_text(encoding="utf-8").splitlines()[-a.n:]))
        except OSError:
            print(f"no log yet at {log_path()}")
        return 0
    conn = connect()
    try:
        res = run(conn, kill=a.yes)
        hours = config.setting(conn, "sweep_hours")
    finally:
        conn.close()
    for line in res.get("lines", []):
        print(line)
    print(f"{'live' if a.yes else 'dry run'}: {len(res['rows'])} older than {hours:g} h"
          + (f", {res.get('ended', 0)} ended. Log: {log_path()}" if a.yes else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
