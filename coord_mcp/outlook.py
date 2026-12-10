"""A draft_reply result as an Outlook draft: Save, never Send.

Outlook COM is not an option from an agent session (the MAPI namespace hangs
even with Outlook open), so a draft is written through Outlook on the web.
This module is the part that needs no browser: it turns a task's result into
the body text to type and one of two ways into an editor, which Outlook
autosaves to Drafts. Nothing here sends mail.

- Reply all, when the result names the message it answers (`reply_from`):
  the search that finds that message in Outlook on the web, where master
  opens it and presses Reply all. Threaded, with the quoted history, and the
  recipients are Outlook's own; the result's to/cc only add to them.
- New message otherwise: the compose deeplink (to, cc, subject in the URL).

Attachments (result `attachments`, 2026-11-23): the built-in browser pane
cannot upload a file, so a draft with attachments is typed in Ben's Chrome
(Claude in Chrome), whose file_upload tool fills Outlook's hidden file input.
Every file must be on disk, or the draft is refused; one over UPLOAD_MAX is
listed for Ben to attach by hand.

    python -m coord_mcp.outlook <task_id>        # URL, then the body
    python -m coord_mcp.outlook <task_id> --json # the same as one object
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
import re
from typing import Any
from email.utils import parseaddr
from urllib.parse import quote, urlencode

COMPOSE = "https://outlook.office.com/mail/deeplink/compose"
# 2026-11-17: a click on the body editor put the caret inside Ben's signature,
# so every body landed after the disclaimer or between his name and address.
TYPING = ("Typing: click the body editor, press ctrl+Home so the caret sits on the first line, "
          "above the signature (and above the quoted thread), then type. Check the screenshot: "
          "the greeting must come before the signature line. One Outlook draft per task: if this "
          "task (or the email it answers) is already in Drafts, open that draft instead of a new one.")
# 2026-12-10: drafts stopped landing in the thread. The drafting subagents
# opened Drafts first, typed a few subject words into the search there, saw
# no original and fell back to a new message. The printed query, run from the
# Inbox with "All folders", found the original at once. So the CLI now spells
# the order out, and a fallback draft says so.
FINDING = (
    "Reply all. Find the original first. Do not start from Drafts and do not shorten the query.",
    "1. Open {mail}, click the search box, paste this query exactly, press Enter.",
    "   The scope next to the box must read \"All folders\".",
    "     {search}",
    "{sent}"
    "   No hit: search again with  {fallback}",
    "2. A [Draft] in the results is this reply already drafted: open it, check it, stop.",
    "3. Open the original (newest from the sender), press Reply all, add any To/Cc below",
    "   that Outlook left off, type the body above the quoted thread.",
    "4. Only if both searches find nothing: use the Compose URL and start your report",
    "   with \"NOT THREADED: original not found\" and the queries you ran.",
)
MAIL = "https://outlook.office.com/mail/"
# Claude in Chrome's file_upload takes at most 10 MB per call; master sends
# one file per call, so this is the cap per file.
UPLOAD_MAX = 10 * 1024 * 1024
ATTACHING = ("Attachments: do this draft in Chrome (Claude in Chrome), not the Claude browser. After the body, "
             "find Outlook's file input (find \"file\" or read_page; never click Attach, it opens a picker "
             "you cannot see), then file_upload one path per call. Wait until each shows in the attachment "
             "list, and until Outlook autosaves, then screenshot.")
_PREFIX = re.compile(r"^\s*(?:(?:re|fw|fwd)\s*:\s*)+", re.I)


def _addrs(xs: list[str]) -> str:
    """Bare addresses, ';'-joined. Outlook does not parse 'Name <addr>' from
    the deeplink: on 2026-10-22 it kept a garbled To and dropped the Cc."""
    return ";".join(parseaddr(a)[1] or a.strip() for a in xs if a.strip())


def compose_url(to: list[str], cc: list[str] | None = None, subject: str = "") -> str:
    """The Outlook-on-the-web compose deeplink with the envelope filled in.
    The body is never in the URL: it is long, and the URL would be the one
    place it could be truncated without anyone noticing. Spaces go as %20:
    Outlook shows a '+' literally."""
    q: list[tuple[str, str]] = [("to", _addrs(to))]
    if cc:
        q.append(("cc", _addrs(cc)))
    if subject:
        q.append(("subject", subject))
    return COMPOSE + "?" + urlencode(q, quote_via=quote)


def search_query(reply_from: str, subject: str) -> str:
    """The Outlook search that finds the message being answered: its sender
    and its subject without the RE:/FW: chain, which differs from message to
    message along a thread."""
    core = _core(subject)
    addr = parseaddr(reply_from)[1]
    if "@" not in addr:  # a display name only: parseaddr keeps its first word
        name = reply_from.replace('"', "").strip()
        q = f'from:"{name}"' if " " in name else f"from:{name}"
    else:
        q = f"from:{addr}"
    return f'{q} subject:"{core}"' if core else q


def _core(subject: str) -> str:
    return _PREFIX.sub("", subject).replace('"', "").strip()


def fallback_query(subject: str) -> str | None:
    """Subject alone: finds the thread when the sender is written differently
    in Outlook (an alias, a display name), and any draft already made for it."""
    core = _core(subject)
    return f'subject:"{core}"' if core else None


def body_text(raw: str) -> str:
    """The body as it should read in the email.

    The file is the body. One concession to how agents already write drafts:
    a leading '# DRAFT ...' heading with To/Cc lines, closed by a '---' rule
    within the first dozen lines, is a header for the reader, not the body,
    and is dropped."""
    lines = raw.replace("\r\n", "\n").split("\n")
    if lines and lines[0].startswith("# "):
        for i, line in enumerate(lines[1:13], 1):
            if line.strip() == "---":
                lines = lines[i + 1:]
                break
    return "\n".join(lines).strip("\n") + "\n"


def draft(conn: sqlite3.Connection, task_id: str) -> dict[str, Any]:
    """Everything needed to put one task's reply into Outlook Drafts.

    Raises ValueError when the task is not a finished draft_reply: the button
    and the CLI both refuse rather than compose an empty draft."""
    r = conn.execute("SELECT id, kind, title, assigned_to, result FROM tasks WHERE id=?", (task_id,)).fetchone()
    if r is None:
        raise ValueError(f"no task {task_id!r}")
    if r["kind"] != "draft_reply":
        raise ValueError(f"task {task_id} is a {r['kind']}, not a draft_reply")
    res = json.loads(r["result"]) if r["result"] else None
    if not res or not res.get("done"):
        raise ValueError(f"task {task_id} has no finished draft")
    from .gate import require_approved
    require_approved(conn, task_id, "Draft in Outlook")
    from .holds import require_ruled
    require_ruled(conn, task_id, "Draft in Outlook")  # a reply on a master default waits for Ben's answer
    d = draft_from_result(r["id"], r["assigned_to"], r["title"], res)
    gone = [a["path"] for a in d["attachments"] if not a["exists"]]
    if gone:  # a draft that silently drops its attachment is worse than none
        raise ValueError(f"task {task_id}: attachment not on disk: {'; '.join(gone)}")
    return d


def draft_from_result(task_id: str, client: str | None, title: str, res: dict[str, Any]) -> dict[str, Any]:
    """The draft from a validated draft_reply result (see draft)."""
    from .store import DOCS_ROOT, _resolve  # lazy: store imports this module lazily too

    # Agents write body_path relative to their client folder, not our cwd.
    path = _resolve(str(Path(res["body_path"]).expanduser()), client, DOCS_ROOT)
    exists = path.is_file()
    body = body_text(path.read_text(encoding="utf-8", errors="replace")) if exists else ""
    reply_from = (res.get("reply_from") or "").strip()
    attachments = []
    for a in res.get("attachments") or []:
        ap = _resolve(str(Path(a).expanduser()), client, DOCS_ROOT)
        size = ap.stat().st_size if ap.is_file() else None
        attachments.append({"path": str(ap), "exists": size is not None, "size": size,
                            "too_big": size is not None and size > UPLOAD_MAX})
    return {
        "task_id": task_id, "client": client, "title": title,
        "to": list(res.get("to") or []), "cc": list(res.get("cc") or []),
        "subject": res["subject"], "in_reply_to": res.get("in_reply_to"),
        "reply_all": bool(reply_from), "reply_from": reply_from or None,
        "reply_date": res.get("reply_date"),
        "search": search_query(reply_from, res["subject"]) if reply_from else None,
        "fallback_search": fallback_query(res["subject"]) if reply_from else None,
        "body_path": str(path), "exists": exists, "body": body, "attachments": attachments,
        # The compose deeplink stays even for a reply all: it is the fallback
        # when the original cannot be found, and Ben's own-browser link.
        "url": compose_url(res.get("to") or [], res.get("cc"), res["subject"]),
    }


def main(argv: list[str] | None = None) -> int:
    from .db import connect
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__.strip())
        return 2
    conn = connect()
    try:
        d = draft(conn, argv[0])
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    finally:
        conn.close()
    if "--json" in argv:
        print(json.dumps(d, indent=2))
        return 0
    if d["reply_all"]:
        print(MAIL)
        print()
        sent = f"     (sent {d['reply_date']})\n" if d["reply_date"] else ""
        print("\n".join(FINDING).format(mail=MAIL, search=d["search"], sent=sent,
                                       fallback=d["fallback_search"] or d["search"]))
        print(f"Compose URL: {d['url']}")
    else:
        print(d["url"])
    print()
    print(f"To: {'; '.join(d['to'])}")
    if d["cc"]:
        print(f"Cc: {'; '.join(d['cc'])}")
    print(f"Subject: {d['subject']}")
    if d["in_reply_to"]:
        print(f"In reply to: {d['in_reply_to']}")
    print(f"Body: {d['body_path']}" + ("" if d["exists"] else "  (NOT ON DISK)"))
    for a in d["attachments"]:
        mb = f"{a['size'] / 1048576:.1f} MB"
        print(f"Attach: {a['path']}  ({mb}" + (", over 10 MB: Ben attaches it by hand)" if a["too_big"] else ")"))
    print(TYPING)
    if d["attachments"]:
        print(ATTACHING)
    print("-" * 40)
    print(d["body"], end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
