# Simplicity review: manual edits outside this repo

From `docs/reviews/2026-11-27-simplicity.html`. The code for stages 0-1 is on
branch `claude/simplicity-stages-0-2-a0dfe6`. This file lists what Ben (or
Master, with Ben's OK) must change by hand in `C:\development\agents\CLAUDE.md`
(Master) and `C:\development\agents\desk\CLAUDE.md` (desk). This repo does not
edit them. S2 (removals) was dropped on Ben's ruling of 2026-11-27.

## Edits for Stage 1 (switches are code now)

Do these when the branch is merged and the dashboard restarted.

1. Master `CLAUDE.md`, "Also automatic" table: drop the **Switch** column.
   Those behaviours are always on now. `queue switch <name>` on one of them
   prints a warning and changes nothing (accepted until the next release).
2. Master `CLAUDE.md`: remove every "(switch `x`)" or "switch `x`, on" aside
   for these names: `ben_test`, `ben_dedupe`, `ben_cover`, `ben_group_wide`,
   `hold_rule`, `case_checks`, `defer_return`, `workflow_propose`,
   `auto_promote`, `auto_estimate`, `auto_checkin`, `require_pipeline`,
   `pipeline_create`, `require_priority`, `estimate_high`, `vpn_watch`,
   `auto_redispatch`, `clear_check`, `code_restart`, `auto_review_dispatch`,
   `hold_lift`, `auto_revise`, `auto_task_loose`, `auto_checkin_task`,
   `auto_queue`.
3. Keep the asides for the six real toggles: `idle_reaper`,
   `idle_reaper_keep_rc`, `minder_fast_wake`, `ben_precedent`, `hold_apply`,
   `passive_close`. They still work through `python -m coord_mcp.queue switch`.
4. Nothing was removed (Ben, 2026-11-27: no cuts yet). Passive close,
   projects, vpn_releases and check-in auto-approval all stay as they were.
5. Optional: one line naming `python -m coord_mcp.events`. It shows how often
   each loop job and landing rule acted, did nothing, or failed.

## Edits for Stage 2 (one owed list)

Built: `coord_mcp/owed.py`. `owed(conn)` returns typed items `{who, id, kind,
why, next_step, ref}`; `who` is master or ben. The minder prompt text is
unchanged word for word (its labels and Do-now batch now come from
`owed.KINDS`). /board has a folded "Owed (minder list)" card, and
`python -m coord_mcp.owed [--who master|ben] [--json]` prints the list. The
old functions (`store.minder_owed`, `queue.pipeline_owed`, ...) stay: they
compute the conditions. Manual edits, in the same window as the merge:

1. Master **Ben's buttons → Minder** bullet: replace the list of minder
   sections ("parked awaiting re-dispatch, never delivered, result unread,
   client loose end untasked, open intent", "finished drafts not yet in
   Outlook", "no SharePoint pipeline note", "questions superseded
   unanswered", "holds on internal work", `upkeep` flags, "cases past step
   limit", commitments coming due) with one sentence: each minder item is
   `who / id / why / next step`; do the next step for every item whose `who`
   is master.
2. Master **Each turn** step 5 (loose ends) and the **When a client parks**
   minder paragraph: point at the owed item's `next` field instead of
   restating each case.
3. Desk `CLAUDE.md`: if it quotes minder section names, replace them the
   same way. The desk never dispatches, so its `who` is ben only.
4. No client `CLAUDE.md` changes.

## Edits for the feature review recs (2026-11-27)

1. Master **Ben's buttons -> Minder**: two new items. `chase`: a loose end
   on someone outside (not Ben, master or a client) past its chase date
   (its due date, else 5 business days); resolve it if they answered, else
   task the client a chase `draft_reply`. `upkeep` may now read "auto-task
   idle since <time> with M client loose ends open": the loose-end pass has
   work and made nothing for 6 hours; check the dashboard loop
   (`python -m coord_mcp.events`) and task the loose ends by hand meanwhile.
2. `python -m coord_mcp.owed --waiting` lists the waiting-on rows.
3. Rec 1 needs Ben: (a) make `reason` required on a Ben follow-up (a
   contract change for every client agent), and (b) close an item that
   expires a second time with a decision instead of deferring it again
   (overturns his 2026-11-14 ruling). Neither is built.

## Edits for Stage 3 (one owner per loose end, record-only)

Built: `coord_mcp/workflows/creators.py`. `owner()` says whose a loose end is
(engine, autotask, direct, next_round, checkin, master). Every loose end
resolved by a task is checked against it and counted (`next_step.agree` /
`next_step.mismatch` in `python -m coord_mcp.events`); mismatches are listed by
`python -m coord_mcp.workflows.creators`. Nothing is refused yet. Not done:
switching the old creators' own checks over to `owner()`; that waits for a
week of zero mismatches. Manual edits:

1. Master **Workflow cases and the engine**, "Never create a second task for
   the same step": add one line: "`python -m coord_mcp.workflows.creators`
   shows who owns each open loose end; task only the ones it gives master."
2. Decisions starting `Auto-task:` now count as board bookkeeping on a case
   (they never quiet a case's step limit), the same as `Workflow engine:`.

## Edits for Stage 4 (one dispatcher)

The review's premise (dispatch logic written twice, in the mod and in Python)
no longer held: since 2026-11-13 (`sessions.claim`) and 2026-11-24
(`upkeep.claim`) the mod only makes the app calls the board names. Built:
`python -m coord_mcp.sessions dry-run` now shows every choice the picker would
make (send, re-dispatch, review through a cleared primary, queue) and what
upkeep has in flight, so it is the one place to see dispatch. No flag was
needed (read only). Manual edit:

1. Master **Dispatching**, "check with `python -m coord_mcp.sessions
   dry-run`": add "(it also shows parked re-dispatch, reviews through a
   cleared primary and queued short tasks)".

## Edits for Stage 5 (landing rules and one Ben-policy list)

Built (S6): `coord_mcp/policy.py` is the one list of decisions the board
writes itself, with what each is (task creator, never a hold, board acting,
closes a Ben item). `store.NOT_HOLD_PREFIXES`, `sla.AUTOMATED_PREFIXES`,
`creators.CREATOR_PREFIXES` and `upkeep.DECISION_PREFIXES` are derived from it
with the same members. Its `ben_close` rows are the Ben-policy list: every way
an item leaves his queue without him, in order. `python -m coord_mcp.policy`
prints it. `complete_task` now runs three ordered lists
(`REFUSAL_RULES`, `CLOSE_RULES`, `AFTER_CLOSE_RULES`); tests pin the order.
No decision text changed. Behaviour is unchanged.

Not built (S7, holds folded into Ben items, and the one-time migration of
`hold_defaults`): `holds apply` is Ben's to run (switch `hold_apply`, off) by
his 2026-11-14 ruling, and the migration writes the live board. Both need
Ben's go-ahead.

Gap seen, not changed: `Estimate auto-accepted` and `Auto-promoted:` are not
in the "automated" set, so they quiet a case's step limit as if master acted.

Manual edit: Master **Deciding for Ben**, "The board does some of this at
landing": add "`python -m coord_mcp.policy` lists every automatic close and
its decision prefix."

## Rules that exist only in prose

These are not in code. Keep them in the manual when it is trimmed (Stage 6),
or move each into code first:

1. Never end a turn with a free session and dispatchable work. Auto-dispatch
   covers registered sessions only.
2. One question at a time, and the queue order. /queue sorts it; how to
   present a question is prose only.
3. Do the work, then reply: no promise of work nobody owns. Could become a
   landing check on `draft_reply`.
4. Target-date replies go out within one business day, with no
   `dod_review`.
5. Draft in Outlook through one subagent at a time, one Outlook draft per
   email.
6. Split a task parked 3+ times. The minder lists it; the split is
   judgement.
7. No checklist, no deliverable spec. Could easily become a
   `coord_create_task` refusal.
