# Email waits: a task that starts when an expected email lands

**Built 2026-12-01.** Nothing here is breaking: no schema version bump, no
contract change, no MCP tool change. Every live session keeps working as it
does today.

## As built (differs from the proposal below)

- **Storage:** no new table. An email wait is a `task_waits` row (`waits.py`)
  of kind `email`, value `<sender>` or `<sender>|<subject words>`,
  lower-cased. Unlike the other kinds, it also holds an **open** task.
- **Met by a decision:** `Email arrived: task <id> ...`, recorded by
  `waits arrived` or the Order card's **Got it**. The loop's `wait_until`
  stamps it released (open task) or reopens the task (failed task).
- **Shell:**

  ```
  python -m coord_mcp.waits await <task> <sender> [subject words]
  python -m coord_mcp.waits arrived <task> [--msg <outlook id>] [--from <sender>]
  python -m coord_mcp.waits match --sender S --subject S
  ```

- **Triage:** `triage email-kind` prints `awaited <task> <client> (...)`
  lines after the kind. The intent source is `email-awaited`, context
  `msg <id>; task <id>; from <sender>` (all three required).
- **Chase:** `CHASE_DAYS` business days after the wait was set (no
  `--chase` date yet).
- **Ben's open questions, defaulted:** Master confirms every match;
  shell-only until `coord_set_dependency`.
- **Still to do outside this repo (Ben's OK):** the triage `SKILL.md` bullet
  and the Master `CLAUDE.md` line.

The original proposal follows.

## The problem

Some work can't start until someone outside sends something. Today's case:
after the Furlani patching meeting, the patch-notes check can't start until
Rahul sends the release list. The board can make a task wait on another
task (`task_deps`), but it can't make a task wait on an email. So there are
two ways it goes wrong:

- The task is sent out too early. The agent can't find the list, parks the
  task and retries until the list shows up. Each try costs a session turn.
- The task isn't created yet. Then the email has to be noticed, and matched
  to the work, by hand.

The triage rule added on 2026-12-01 ("an attached list that gives Ben
something to do") probably turns Rahul's email into an `email` intent. That
intent isn't linked to the task, though. Master would have to see that they
match, or it would make a second task.

## The design in one line

A task can wait on an expected email (who it's from, plus words in the
subject). The hourly triage marks the wait met when a matching email
arrives. Once it's met, the auto-dispatch that already exists sends the task
out.

## Parts

### 1. Storage: one new table, created on first use

```
email_waits(id, task_id, sender, subject_has, note, chase_at,
            created_at, met_at, met_msg)
```

- `sender`: an email address, or a name the triage can match (`rahul`).
- `subject_has`: optional words that must all appear in the subject, in any
  case (`release`).
- `chase_at`: when to chase if nothing arrives (default 5 business days, the
  same `CHASE_DAYS` the outside-waiting rows use).
- Created by an `ensure_email_waits` guard, the same way `ensure_deps` does
  it. `SCHEMA_VERSION` stays where it is.

### 2. A task with an open email wait counts as waiting

`store.waiting_on()` also lists unmet email waits, with a blocker entry of
`{"id": "email:<wait id>", "kind": "email", "title": "email from <sender>"}`.
Every caller already leaves out waiting tasks: auto-dispatch
(`sessions.py`), auto-task (`autotask.py`), upkeep and the minder. So the task
is held, and it goes out on its own when the wait is met. Nothing new has to
"start" it.

The task page's **Order** card and the board rows show "waits on email from
Rahul ('release')", plus a **Got it** button for when Ben sees the email
first.

### 3. Setting a wait

Master or Ben, from the shell (the same place the task waits live today):

```
python -m coord_mcp.deps await <task> --from <sender> [--subject <words>] [--chase YYYY-MM-DD] [note]
python -m coord_mcp.deps met <wait id> [--msg <outlook id>]
python -m coord_mcp.deps show <task>          # now also lists email waits
```

Master's `CLAUDE.md` gets one line under **Each turn**: when a task can't
start until someone outside sends something, add an `await` right after
creating the task.

### 4. Matching: the triage asks the board

The triage already runs `python -m coord_mcp.triage email-kind` on every
email. That command also prints any open wait the email matches:

```
mail
awaited 7c1e… task 3f9a… (from rahul, subject 'release')
```

On an `awaited` line, the triage proposes an intent with source
`email-awaited` and context `wait <id>; task <id>; msg <message id>; from
<sender>; received <time>`. That replaces the `email` intent it would
otherwise have made, so there's no second task.

Master handles it like `email-closes`: check that the email is the thing
expected, run `deps met <wait id> --msg <id>`, then resolve the intent. The
task goes out on the next auto-dispatch pass.

**Why Master confirms and the triage doesn't clear the wait itself:** the
triage's only coord write is `coord_propose_intent` (a hard limit in its
skill), and email content is untrusted. A wrong match costs one wasted
dispatch, and one confirm per expected email is cheap. Once the matches
prove reliable, `python -m coord_mcp.policy` could clear exact-sender
matches on its own (a later step, Ben's switch).

### 5. Nothing arrives: chase

An unmet wait past `chase_at` joins the `waiting()` rows in `owed.py`,
shown as `who = <sender>`. So the minder's existing `chase` item covers it:
Master tasks a chase `draft_reply`. Nothing new in the minder.

## The Furlani case, end to end

1. Master turns the two meeting intents into one Furlani task, "Check the
   QAD patch release notes against Furlani customs", and adds
   `deps await <task> --from rahul --subject release --chase 2026-12-08`.
2. The task sits on the board as "waits on email from Rahul". It isn't
   dispatched.
3. Rahul's email arrives. `email-kind` prints `awaited`, and the triage
   proposes `email-awaited`.
4. Master runs `deps met`. Auto-dispatch sends the task to Furlani - Local,
   and the agent finds the email by `msg`.
5. If nothing arrives by Dec 8, the minder lists a chase to Rahul.

## Work and tests

| Piece | Files | Size |
| --- | --- | --- |
| Table and guard | `db.py` | small |
| `waiting_on` includes email waits | `store_followups.py` | small |
| `await` / `met` / `show` | `deps.py`, `store_followups.py` | small |
| `awaited` line in `email-kind` | `triage.py` | small |
| `email-awaited` source and handling text | `store_intents.py` | small |
| Chase rows | `owed.py` | small |
| Order card, board row, **Got it** | dashboard | medium |
| Triage rule (one bullet) | `hourly-triage/SKILL.md`, outside this repo | Ben edits, or approves the edit |
| Master rule (one line) | `C:\development\agents\CLAUDE.md` | Ben approves |

Tests: a held task isn't dispatched and goes out once its wait is met;
matching on sender and subject (case, extra words, no subject words given);
a met wait drops off `waiting()`; a chase row shows past `chase_at`;
`smoke_stdio.py` unchanged (no MCP surface changes).

## Open questions for Ben

1. **Who confirms a match.** Master always, as proposed, or should an
   exact-address match clear the wait on its own from day one?
2. **Fold into the MCP plan.** `docs/task-dependencies.md` plans a
   `coord_set_dependency` tool for the next restart. Should email waits ride
   on it (`blocked_by: "email:<sender>"`), or stay shell-only until then?
