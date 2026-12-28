# Estimate watch

`coord_mcp/estimate_watch.py`, a dashboard loop job (Ben, 2026-12-28). It
replaces step 2b of the hourly triage, which the run often skipped.

- New / Needs Estimate items with no hours become one `pipeline` intent each,
  read from the pipeline cache with no LLM. Already covered items (open intent,
  open task, open proposal, finished sizing) are skipped. An item with no FDD is
  proposed again once an FDD is linked.
- Items still without hours after 3 business days go on one Ben item, grouped by
  reason. Each is shown once; the item closes itself when none is left.
- It never writes to SharePoint.

`python -m coord_mcp.estimate_watch dry-run` shows what a pass would do and
writes nothing. Toggle: `python -m coord_mcp.queue switch estimate_watch off`.

## Emails

Rule `require_pipeline` already makes a root client task name a pipeline item
or a proposal, and estimate_watch skips an item with either. So an email ask
and a form item meet on one item, as long as the email intent names the item.
The triage prompt line below asks for that.

## Cutover (needs Ben's yes)

1. Merge to `main`, restart the dashboard, reload the worker's
   `master-console` mod. The cache gets two new columns (`pm`, `spec`) at the
   next sync; until then the FDD shows as not known. Not breaking: columns and
   one table are added, no tool or contract changes.
2. `~/.claude/scheduled-tasks/hourly-triage/SKILL.md`: delete step 2b, and add
   to the email step: "An email that asks for an estimate or a sizing names its
   pipeline item in the intent's context as `pipeline #<id>`; search
   get_pipeline by client first. No item: say `no pipeline item`, so the task
   carries a pipeline_proposal."
   Order does not matter: with the toggle on, `triage estimate-queue` proposes
   nothing.
