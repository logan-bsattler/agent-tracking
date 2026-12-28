# Estimate write-back

`coord_mcp/estimate_writeback.py`. When an estimate is approved, its low and
high hours go onto the SharePoint pipeline item (Ben, 2026-12-28). Hours only:
status and dates stay his. **Off until he approves the go-live.**

- **Approved** is a band decision (`Estimate auto-accepted ...`) or a decision
  in Ben's name that approves the exact range. A finished range is not approval.
- **A band approval must cover the whole item.** The band accepts a small first
  step as readily as a full job: on 2026-12-28, #275 had 8 h accepted for a
  config check while its 20-28 h build was held. So it counts only when every
  sizing of the item gave that range and none reads as a part.
- **It waits** when the item was sized again since, the approval names two
  ranges or another item, or Ben has an open item about the hours.
- **Hours already on an item are never changed.** One Ben item lists those that
  differ from the approval; each is shown once.
- Each write is a decision: `Estimate hours on SharePoint: pipeline #<id> ...`.

Route: the loop job queues (`estimate_writes`), the worker's `master-console`
mod claims one per tick (`/api/estimate-write/claim`), reads the item, writes
with `update_task_estimate`, reads it back and reports
(`/api/estimate-write/done`). A lost report is safe: the next claim reads the
item first. A refused write is tried again after 30 minutes.

    python -m coord_mcp.estimate_writeback dry-run      # what would be written, and why; writes nothing
    python -m coord_mcp.estimate_writeback hold 333     # never write this item (release undoes it)

## Go-live (needs Ben's yes)

1. Merge to `main`, restart the dashboard (scheduled task "Coord Usage
   Dashboard"). The mod reloads by itself.
2. `python -m coord_mcp.queue switch estimate_writeback on`.

To approve hours the code will not take on its own, record a decision whose
statement says `Approve pipeline #<id> at <low>-<high> h` and whose reason
starts `Ben:`, on the sizing task. One range, one item.

Not breaking: one table, one toggle and two routes are added; no tool or
contract changes.
