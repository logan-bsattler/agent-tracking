"""Result contracts, one per task kind.

A contract is a dict of field name -> field spec. complete_task validates the
worker's result against it and rejects anything off-shape, so prose cannot
reach the lead's context. Adding a kind is a dict entry here; nothing else
changes.

Field spec keys:
    type      "str" | "int" | "num" | "bool" | "enum" | "list" | "dict"
              ("num" is an int or a float)
    required  bool (default False)
    max       str: max characters; list: max items
    values    enum: allowed values
    items     list: field spec for each element
    fields    dict: nested contract
"""

from __future__ import annotations

import json
import re
from typing import Any

CONTRACT_VERSION = 1

_FILE = {
    "path": {"type": "str", "max": 400, "required": True},
    "added": {"type": "int"},
    "removed": {"type": "int"},
}

_FINDING = {
    "severity": {"type": "enum", "values": ["blocker", "major", "minor", "nit"], "required": True},
    "file": {"type": "str", "max": 400, "required": True},
    "line": {"type": "int"},
    "note": {"type": "str", "max": 200, "required": True},
}

# Next steps and open questions, as data rather than prose. A finished task
# whose result only *mentions* remaining work leaves nothing on the board to
# say so; each item here becomes a follow_ups row the master must resolve.
_FOLLOW_UPS = {
    "type": "list", "max": 10,
    "items": {"type": "dict", "fields": {
        "who": {"type": "str", "max": 40, "required": True},
        "what": {"type": "str", "max": 200, "required": True},
        # Why an item for Ben is his. Required when who is Ben (Ben,
        # 2026-11-27): coord_complete_task, coord_file_draft and
        # coord_file_work refuse a Ben item without it (queue.check_reason).
        # The schema cannot say "required if", so the check is in code.
        "reason": {"type": "enum", "values": ["send", "approve", "scope", "access", "judgement"]},
    }},
}

# A sizing's headline range in hours, as numbers (Ben, 2026-11-15). Optional
# and additive: with it, an estimate inside the auto band (coord_mcp/estimate.py)
# is accepted without Ben; without it, his approval item stays his.
_ESTIMATE = {
    "type": "dict",
    "fields": {
        "low_hours": {"type": "num", "required": True},
        "high_hours": {"type": "num", "required": True},
    },
}

# One definition-of-done item, judged. `item` is the checklist line as the
# DoD file words it, so producer and reviewer can be compared line by line.
_CRITERION = {
    "item": {"type": "str", "max": 200, "required": True},
    "met": {"type": "bool", "required": True},
    "note": {"type": "str", "max": 200},
}

_DOD_FINDING = {
    "criterion": {"type": "str", "max": 200, "required": True},
    "severity": {"type": "enum", "values": ["blocker", "major", "minor"], "required": True},
    "note": {"type": "str", "max": 200, "required": True},
}

# Proof of done (Ben, 2026-12-07; coord_mcp/proof.py): the built code was run
# and the run is on file. Optional for validation; a needs-proof build is not
# checked in or promoted without a passed run once the proof gate starts.
_RUNTIME = {
    "type": "dict",
    "fields": {
        "outcome": {"type": "enum", "values": ["passed", "failed", "not_run"], "required": True},
        "code_type": {"type": "enum", "values": ["screen", "report", "browse", "batch"]},
        "how": {"type": "enum", "values": ["qrf", "webui", "qad_api", "devl_log", "other"]},
        "where": {"type": "str", "max": 80},
        "cases": {"type": "dict", "fields": {
            "ran": {"type": "int", "required": True},
            "passed": {"type": "int", "required": True},
            "failed": {"type": "int", "required": True},
        }},
        "evidence": {"type": "list", "max": 10, "items": {"type": "dict", "fields": {
            "path": {"type": "str", "max": 400, "required": True},
            "what": {"type": "str", "max": 120, "required": True},
        }}},
        "not_run_why": {"type": "str", "max": 200},
    },
}

CONTRACTS: dict[str, dict[str, dict[str, Any]]] = {
    "code_change": {
        "done": {"type": "bool", "required": True},
        "summary": {"type": "str", "max": 300, "required": True},
        "files_changed": {
            "type": "list", "max": 30, "required": True,
            "items": {"type": "dict", "fields": _FILE},
        },
        "tests": {
            "type": "dict",
            "fields": {
                "ran": {"type": "int", "required": True},
                "passed": {"type": "int", "required": True},
                "failed": {"type": "int", "required": True},
            },
        },
        "branch": {"type": "str", "max": 100},
        "notes": {"type": "str", "max": 300},
        # The build/dev-compile outcome, machine-readable (additive, 2026-11-15):
        # check-in auto-approval (checkin_auto.py) needs "clean"; prose is never parsed.
        "compile": {"type": "enum", "values": ["clean", "warnings", "errors", "not_run"]},
        # The run of the built code (proof of done, 2026-12-07). Optional and
        # additive; check-in and Promote wait on outcome passed (proof.py).
        "runtime": _RUNTIME,
        "follow_ups": _FOLLOW_UPS,
    },
    "investigation": {
        "done": {"type": "bool", "required": True},
        "verdict": {"type": "str", "max": 200, "required": True},
        "confidence": {"type": "enum", "values": ["low", "medium", "high"], "required": True},
        "evidence": {
            "type": "list", "max": 10, "required": True,
            "items": {"type": "str", "max": 200},
        },
        "pointers": {"type": "list", "max": 20, "items": {"type": "str", "max": 400}},
        "estimate": _ESTIMATE,
        "follow_ups": _FOLLOW_UPS,
    },
    "review": {
        "done": {"type": "bool", "required": True},
        "verdict": {"type": "enum", "values": ["approve", "request_changes", "block"], "required": True},
        "summary": {"type": "str", "max": 300, "required": True},
        "findings": {"type": "list", "max": 20, "items": {"type": "dict", "fields": _FINDING}},
        "follow_ups": _FOLLOW_UPS,
    },
    "data_pull": {
        "done": {"type": "bool", "required": True},
        "output_path": {"type": "str", "max": 400, "required": True},
        "rows": {"type": "int", "required": True},
        "columns": {"type": "list", "max": 50, "items": {"type": "str", "max": 80}},
        "summary": {"type": "str", "max": 300},
        "estimate": _ESTIMATE,
        "follow_ups": _FOLLOW_UPS,
    },
    # An email reply the agent wrote and nobody sent. The body lives in a
    # file (long, and prose); the result carries only the envelope and where
    # the body is. The dashboard turns it into an Outlook draft on Ben's go.
    "draft_reply": {
        "done": {"type": "bool", "required": True},
        "to": {"type": "list", "max": 10, "required": True, "items": {"type": "str", "max": 120}},
        "cc": {"type": "list", "max": 10, "items": {"type": "str", "max": 120}},
        "subject": {"type": "str", "max": 200, "required": True},
        "body_path": {"type": "str", "max": 400, "required": True},
        "in_reply_to": {"type": "str", "max": 200},
        # The message being answered, so master can open it in Outlook and
        # press Reply all: threaded, quoted, recipients from Outlook itself.
        # Without reply_from the draft is a new message to `to` and `cc`.
        "reply_from": {"type": "str", "max": 120},
        "reply_date": {"type": "str", "max": 40},
        # Files to attach, one full path each (2026-11-23). Optional and
        # additive. A deliverable goes as its promoted copy in
        # <client>/deliverables/. Master uploads them in Chrome (outlook.py).
        "attachments": {"type": "list", "max": 10, "items": {"type": "str", "max": 400}},
        "summary": {"type": "str", "max": 300, "required": True},
        "follow_ups": _FOLLOW_UPS,
    },
    # A client-facing file in progress. It lives in the client's working
    # folder; only an approving dod_review lets Ben promote it to the client's
    # deliverables folder (store.promote). self_check is the producer's own
    # pass over the definition of done, before any reviewer sees it.
    "deliverable": {
        "done": {"type": "bool", "required": True},
        "summary": {"type": "str", "max": 300, "required": True},
        "path": {"type": "str", "max": 400, "required": True},
        # More files of the same deliverable, one full path each, when `path`
        # cannot hold them all (a batch of FDDs). Each is promoted on its own.
        "files": {"type": "list", "max": 30, "items": {"type": "str", "max": 400}},
        "deliverable_type": {"type": "str", "max": 60, "required": True},
        "dod_path": {"type": "str", "max": 400, "required": True},
        "self_check": {"type": "list", "max": 30, "required": True,
                       "items": {"type": "dict", "fields": _CRITERION}},
        "estimate": _ESTIMATE,
        "follow_ups": _FOLLOW_UPS,
    },
    # An independent pass over a deliverable against its definition of done.
    # Created with parent_id = the deliverable task, in a session that did not
    # write it. Every DoD item is judged in `criteria`; `escalate` hands it to
    # Ben (a judgement the checklist cannot settle, or the round cap reached).
    "dod_review": {
        "done": {"type": "bool", "required": True},
        "verdict": {"type": "enum", "values": ["approve", "request_changes", "escalate"], "required": True},
        "summary": {"type": "str", "max": 300, "required": True},
        "path": {"type": "str", "max": 400, "required": True},
        "dod_path": {"type": "str", "max": 400, "required": True},
        "criteria": {"type": "list", "max": 30, "required": True,
                     "items": {"type": "dict", "fields": _CRITERION}},
        "findings": {"type": "list", "max": 20, "items": {"type": "dict", "fields": _DOD_FINDING}},
        "follow_ups": _FOLLOW_UPS,
    },
}


def _dod_review_rules(r: dict[str, Any]) -> list[str]:
    """An approval is a claim that every item is met; hold it to that."""
    if r.get("verdict") != "approve":
        return []
    errors = [f"verdict approve, but criterion {c['item']!r} is not met"
              for c in r.get("criteria") or [] if isinstance(c, dict) and c.get("met") is False]
    errors += [f"verdict approve, but finding on {f['criterion']!r} is a blocker"
               for f in r.get("findings") or [] if isinstance(f, dict) and f.get("severity") == "blocker"]
    if not r.get("criteria"):
        errors.append("verdict approve needs every definition-of-done item judged in criteria")
    return errors


# Markdown is for agents only (Ben, 2026-10-28). A client reads HTML, backed by
# Excel when there is a lot of data, or the Logan format the document type
# already has (an FDD stays .docx).
MARKDOWN = re.compile(r"\.(?:md|markdown)(?=$|[\s)`'\",;])", re.I)
FORMAT_RULE = ("a client deliverable is HTML (with an .xlsx beside it when there is a lot of data), "
               "or the Logan format its type already has, such as .docx for an FDD; Markdown is for agents only")


# A pattern in place of file names ('FDD-<1413|1414> <title>.docx', 'FDD-1415
# ... .docx') names nothing on disk, so /deliverables shows it missing and
# nothing can be promoted (MAG, 2026-11-02).
PLACEHOLDER = re.compile(r"\.\.\.|…|[<>]")
PLACEHOLDER_RULE = "name every file by its full path: one in path, the rest in files"


def _deliverable_rules(r: dict[str, Any]) -> list[str]:
    if not r.get("done"):
        return []
    named = [str(r.get("path") or "")] + [str(f) for f in r.get("files") or []]
    errors = [f"path {p!r} is Markdown: {FORMAT_RULE}" for p in named if MARKDOWN.search(p)]
    errors += [f"path {p!r} is a pattern, not a file: {PLACEHOLDER_RULE}" for p in named if PLACEHOLDER.search(p)]
    return errors


def _code_change_rules(r: dict[str, Any]) -> list[str]:
    """A runtime block must back its outcome (proof.py). Q3: a screen, report
    or browse is checked from the user side; batch-only code by a DEVL log."""
    rt = r.get("runtime")
    if not isinstance(rt, dict):
        return []
    errors = []
    out = rt.get("outcome")
    if out == "not_run" and not rt.get("not_run_why"):
        errors.append("runtime outcome not_run needs not_run_why: say why nobody could run it")
    if out == "passed":
        if not rt.get("how"):
            errors.append("runtime outcome passed needs how (qrf, webui, qad_api, devl_log or other)")
        if not rt.get("code_type"):
            errors.append("runtime outcome passed needs code_type (screen, report, browse or batch)")
        if not rt.get("evidence"):
            errors.append("runtime outcome passed needs at least one evidence file")
        if (rt.get("cases") or {}).get("failed", 0) > 0:
            errors.append("runtime outcome passed, but cases.failed is above 0: report outcome failed")
        if rt.get("code_type") in ("screen", "report", "browse") and rt.get("how") \
                and rt["how"] not in ("qrf", "webui", "qad_api"):
            errors.append(f"a {rt['code_type']} is shown from the user side: how must be qrf, webui or qad_api")
    return errors


# Checks across fields, run once the shape is valid.
RULES = {"dod_review": _dod_review_rules, "deliverable": _deliverable_rules, "code_change": _code_change_rules}

# Any kind may report failure with this shape instead of its contract.
FAILURE: dict[str, dict[str, Any]] = {
    "done": {"type": "bool", "required": True},
    "reason": {"type": "str", "max": 200, "required": True},
    "retryable": {"type": "bool", "required": True},
}


def known_kinds() -> list[str]:
    return sorted(CONTRACTS)


class ValidationError(ValueError):
    def __init__(self, kind: str, errors: list[str]):
        self.kind, self.errors = kind, errors
        super().__init__("; ".join(errors))

    def render(self) -> str:
        """Everything the worker needs to fix and resend in one turn."""
        lines = [f"Result rejected for kind '{self.kind}'. Nothing was written."]
        lines += [f"  - {e}" for e in self.errors]
        lines.append("Expected shape:")
        lines.append(json.dumps(expected_shape(self.kind), indent=2))
        lines.append("Or, to report failure: " + json.dumps(_shape(FAILURE)))
        lines.append(
            "Caps are per field, in characters. Do not move overflow into another "
            "field; put long output in a file and reference its path."
        )
        return "\n".join(lines)


def _describe(spec: dict[str, Any]) -> Any:
    t = spec["type"]
    if t == "str":
        return f"str<={spec['max']}" if "max" in spec else "str"
    if t == "enum":
        return "enum " + "|".join(spec["values"])
    if t == "list":
        inner = _describe(spec["items"]) if "items" in spec else "any"
        return [f"<={spec.get('max', '?')} items of", inner]
    if t == "dict":
        return _shape(spec["fields"])
    return t


def _shape(contract: dict[str, dict[str, Any]]) -> dict[str, Any]:
    return {(k if v.get("required") else f"{k}?"): _describe(v) for k, v in contract.items()}


def expected_shape(kind: str) -> dict[str, Any]:
    """Human-readable contract. A '?' suffix marks optional fields."""
    if kind not in CONTRACTS:
        raise ValueError(f"unknown task kind '{kind}'. Known kinds: {known_kinds()}")
    return _shape(CONTRACTS[kind])


def _check(path: str, spec: dict[str, Any], val: Any, errors: list[str]) -> Any:
    t = spec["type"]
    if t == "bool":
        if not isinstance(val, bool):
            errors.append(f"{path}: expected bool, got {type(val).__name__}")
        return val
    if t == "int":
        if not isinstance(val, int) or isinstance(val, bool):
            errors.append(f"{path}: expected int, got {type(val).__name__}")
        return val
    if t == "num":
        if not isinstance(val, (int, float)) or isinstance(val, bool):
            errors.append(f"{path}: expected number, got {type(val).__name__}")
        return val
    if t == "str":
        if not isinstance(val, str):
            errors.append(f"{path}: expected str, got {type(val).__name__}")
        elif "max" in spec and len(val) > spec["max"]:
            errors.append(f"{path}: {len(val)} chars, cap is {spec['max']}")
        return val
    if t == "enum":
        if val not in spec["values"]:
            errors.append(f"{path}: {val!r} is not one of {spec['values']}")
        return val
    if t == "list":
        if not isinstance(val, list):
            errors.append(f"{path}: expected list, got {type(val).__name__}")
            return val
        if "max" in spec and len(val) > spec["max"]:
            errors.append(f"{path}: {len(val)} items, cap is {spec['max']}")
        if "items" in spec:
            return [_check(f"{path}[{i}]", spec["items"], v, errors) for i, v in enumerate(val)]
        return val
    if t == "dict":
        if not isinstance(val, dict):
            errors.append(f"{path}: expected object, got {type(val).__name__}")
            return val
        return _check_fields(f"{path}.", spec["fields"], val, errors)
    errors.append(f"{path}: contract bug, unknown type {t}")
    return val


def _check_fields(
    prefix: str, contract: dict[str, dict[str, Any]], obj: dict[str, Any], errors: list[str]
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, spec in contract.items():
        if k in obj:
            out[k] = _check(f"{prefix}{k}", spec, obj[k], errors)
        elif spec.get("required"):
            errors.append(f"{prefix}{k}: required")
    extra = sorted(set(obj) - set(contract))
    if extra:
        errors.append(f"{prefix or 'result'}: unexpected field(s) {extra}, not in the contract")
    return out


def validate(kind: str, result: dict[str, Any]) -> dict[str, Any]:
    """Return the validated result or raise ValidationError listing every problem."""
    if kind not in CONTRACTS:
        raise ValueError(f"unknown task kind '{kind}'. Known kinds: {known_kinds()}")
    if not isinstance(result, dict):
        raise ValidationError(kind, ["result must be an object"])
    contract = FAILURE if result.get("done") is False else CONTRACTS[kind]
    errors: list[str] = []
    out = _check_fields("", contract, result, errors)
    if not errors and contract is not FAILURE and kind in RULES:
        errors = RULES[kind](out)
    if errors:
        raise ValidationError(kind, errors)
    return out
