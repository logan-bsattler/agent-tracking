import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register } from 'claude-code'

import type { Parked, Question, Ready } from '../types'

// The master's console, so Ben clicks instead of typing the prompts he sends
// most, and the master clears itself instead of waiting for his "clear".
//
// 1. Band above the prompt: Next question, Board check, Board cleanup, and one
//    Re-dispatch per task the board says is parked. A press submits the prompt as Ben's.
//    When master has put a question to Ben (coord_present_question), a second
//    row carries one button per option; a press submits the board-built
//    "Answer on <id>: <option>" and closes the question on the board.
// 2. Dashboard buttons (/board, "Ask master", a task page's options) queue the
//    same prompts in coord.db; this mod takes one every 10s while the master
//    is idle and submits it. The dashboard builds the text from a fixed set
//    and stored rows, so a page cannot write the prompt.
// 3. Auto-clear. Fable fills context fast, and waiting on Ben's go left the
//    master stalled at the limit. Over COORD_MASTER_CLEAR tokens (default
//    180k) each prompt carries a note: finish the turn, record the handoff
//    decision, clear_session "self" last. coord-rules allows that clear once a
//    decision was recorded in the same turn.
// 4. Desk. Master runs as two sessions: the worker in the agents folder, and
//    Master - Desk in agents\desk, the one Ben talks to and clears by hand.
//    The desk takes only Ben-facing prompts (Next question, answers, batch
//    answers; the board decides which) and never auto-clears. Its band's
//    Board check, Board cleanup and Re-dispatch queue to the worker instead
//    of running in the desk. With no desk open the worker takes everything.
//    The band shows in the desk only (Ben, 2026-10-28): the worker still takes
//    queued prompts and auto-clears, but Ben clicks from the desk.
// 5. Wake. The worker's poll runs in its own process, which is gone after a
//    self-clear, so its queued prompts waited for an outside message. The
//    desk's tick asks the board (/api/worker/wake) whether a worker prompt has
//    waited 60s with no worker poll and, if so, sends the worker WAKE_MARK:
//    $.session.send first, and the app's send_message when that says the
//    worker is not running (it does not start a stopped session). The worker
//    consumes the marked message (no turn) and takes the prompt at once.
//    Off unless the desk's COORD_WORKER_WAKE names the worker's session id.
// 6. Outlook (Ben, 2026-12-01). Master - Outlook in agents\outlook types every
//    Outlook draft (Draft in Outlook presses and the drafts the board owes),
//    so drafting does not hold up the worker. It takes only draft prompts,
//    runs nothing else on its tick, and never auto-clears. With it closed the
//    worker takes drafts again.
// Master, desk and Outlook only: client sessions load the mod and it does nothing there.

const DASH = 'http://127.0.0.1:8765'
// The master folder itself. Not its children: a side session working in
// agent-tracking is not master, and must neither auto-clear nor take Ben's
// queued prompts.
const MASTER_ROOT = /^c:[\\/]development[\\/]agents[\\/]?$/i
const DESK_ROOT = /^c:[\\/]development[\\/]agents[\\/]desk[\\/]?$/i
const OUTLOOK_ROOT = /^c:[\\/]development[\\/]agents[\\/]outlook[\\/]?$/i
// The desktop app opens a scheduled task's session with this wrapper as its
// first prompt (hourly-triage, morning-recap, pull-outlook-meetings).
const SCHEDULED_TEXT = /^\s*<scheduled-task\b/
const FORM = { 'Content-Type': 'application/x-www-form-urlencoded' }
const MAX_BUTTONS = 5
const WAKE_MARK = 'master-console wake:'
const FALLBACK: Record<string, string> = {
  next: 'Next question: rebuild my queue from coord_board and present its head.',
  board: 'Board check: run coord_board, dispatch whatever an agent can do (loose ends, ' +
    'awaiting_redispatch, intents), then reply Done / Next for you.',
  cleanup: 'Board cleanup: run the board cleanup procedure (decision 026f568dc0c3) -- verify open loose ' +
    'ends and stale tasks against outside evidence, close what is done or moot, fold duplicates, ' +
    'keep the rest -- then reply Done / Next for you.',
}

const parked = atom({ plugin: 'master-console', key: 'parked' } as const, [])
const actions = atom({ plugin: 'master-console', key: 'actions' } as const, FALLBACK)
const question = atom({ plugin: 'master-console', key: 'question' } as const, null)
// The last ready item, drawn in the band with a real link: a toast is plain
// text, so its URL cannot be clicked (Ben, 2026-11-17).
const ready = atom({ plugin: 'master-console', key: 'ready' } as const, null)

const numOr = (v: string | undefined, d: number) => (v && Number.isFinite(Number(v)) ? Number(v) : d)
const k = (n: number) => `${Math.round(n / 1000)}k`

let isMaster = false  // the worker
let isDesk = false
let isOutlook = false
// Who this session takes prompts as, on the board (store_prompts._takes).
const taker = () => (isDesk ? 'desk' : isOutlook ? 'outlook' : 'master')
const mine = () => isMaster || isDesk || isOutlook
let busy = false
let tookAt = 'none'  // diagnostic: last prompt this process took
let ctx = 0
let clearAt = 180000
let wakeTo = ''  // the worker's session id, desk only; empty is off
let autoDispatch = false  // COORD_AUTO_DISPATCH=1: send the board's next dispatch each tick
let autoNotes = false  // COORD_AUTO_PIPELINE_NOTES=1: add the board's next SharePoint note each tick
let refresh: () => Promise<void> = async () => {}
let take: () => Promise<void> = async () => {}

// Start-up, run once by whichever hook fires first (2026-11-01). Since
// 10-30 neither master session ran its poll, as if session.start never
// reached this mod, though coord-rules' tool.call hooks still ran. Any
// hook now starts it, and a toast says it is polling.
let started: Promise<void> | undefined
function start($: EngineInterface): Promise<void> {
  return started ??= (async () => {
    const root = await $.session.root()
    isMaster = MASTER_ROOT.test(root)
    isDesk = DESK_ROOT.test(root)
    isOutlook = OUTLOOK_ROOT.test(root)
    // The folder alone is not the worker (2026-11-13): triage runs, the
    // recap and any ad hoc session opened here matched too, took minder
    // prompts and were told to auto-clear. When COORD_WORKER_ID names the
    // worker's desktop session id, only that session is the worker. With
    // either value missing the folder rule stands, as before.
    if (isMaster) {
      const workerId = (await $.env.get('COORD_WORKER_ID'))?.trim() ?? ''
      const hostId = (await $.env.get('CLAUDE_CODE_HOST_SESSION_ID'))?.trim() ?? ''
      if (workerId && hostId && workerId !== hostId) isMaster = false
    }
    if (!mine()) return
    clearAt = numOr(await $.env.get('COORD_MASTER_CLEAR'), 180000)
    if (isDesk) wakeTo = (await $.env.get('COORD_WORKER_WAKE'))?.trim() ?? ''
    autoDispatch = ((await $.env.get('COORD_AUTO_DISPATCH'))?.trim() ?? '') === '1'
    autoNotes = ((await $.env.get('COORD_AUTO_PIPELINE_NOTES'))?.trim() ?? '') === '1'
    ctx = (await $.session.usage()).context.tokens ?? 0
    refresh = async () => {
      try {
        const r = await $.http.fetch(`${DASH}/api/parked`)
        if (!r.ok) return
        const body = JSON.parse(r.text) as {
          parked: Parked[]; actions?: Record<string, string>; question?: Question | null
        }
        await update($, parked, () => body.parked)
        await update($, question, () => body.question ?? null)
        if (body.actions) await update($, actions, () => ({ ...FALLBACK, ...body.actions }))
      } catch { /* dashboard down: keep the last list; the band still has Next and Board */ }
    }
    take = async () => {
      if (!mine()) return
      if (busy) {
        // Mid-turn: take nothing, but tell the board this process is alive,
        // so the desk does not wake a worker that is busy, not gone (a wake
        // each run of any long turn), and the desk stays live.
        try {
          await $.http.fetch(`${DASH}/api/session/seen`, {
            method: 'POST', headers: FORM, body: `taker=${taker()}`,
          })
        } catch { /* dashboard down: the wake check cannot run either */ }
        return
      }
      try {
        const r = await $.http.fetch(`${DASH}/api/prompts/take`, {
          method: 'POST', headers: FORM, body: `taker=${taker()}`,
        })
        if (!r.ok) return
        const p = (JSON.parse(r.text) as { prompt: { text: string } | null }).prompt
        if (p) {
          busy = true
          tookAt = new Date().toTimeString().slice(0, 5)
          await $.prompt.submit({ text: p.text, asUser: true })
        }
      } catch { /* dashboard down: nothing queued reaches us, nothing lost */ }
    }
    await refresh()
    // One tick at a time (perf review 2026-11-19): a tick whose dashboard
    // calls outlast 10 s used to overlap the next, so each session kept two
    // or three /api/parked and dispatch claims in flight on the dashboard.
    let ticking = false
    $.clock.every(10_000, () => {
      if (ticking) return
      ticking = true
      void (async () => {
        if (!mine()) return  // a scheduled session, demoted on its prompt
        if (isOutlook) {  // drafts only: no dispatch, notes, toasts or wakes from here
          $.ui.status(`console outlook: tick ${new Date().toTimeString().slice(0, 5)}, ${busy ? 'busy' : 'idle'}, took ${tookAt}`)
          await take()
          return
        }
        await refresh()  // ~20 ms; a question master just presented shows within 10s
        await health($)
        if (wakeTo) await wake($)
        if (autoDispatch) await dispatch($)
        if (autoDispatch) await upkeep($)
        if (autoNotes) await pipelineNote($)
        await readyToast($)
        if (isMaster && !isDesk) {
          await pipelineSync($)
          await pipelineCreate($)
          await estimateWrite($)
        }
        // Diagnostic (2026-11-01): since 10-30 neither session takes prompts.
        // Shows whether this tick runs at all, and whether busy is what stops it.
        const hhmm = () => new Date().toTimeString().slice(0, 5)
        $.ui.status(`console ${isDesk ? 'desk' : 'worker'}: tick ${hhmm()}, ${busy ? 'busy' : 'idle'}, took ${tookAt}`)
        await take()
      })().finally(() => { ticking = false })
    })
    $.ui.toast(`master-console: ${isOutlook ? 'outlook' : isDesk ? 'desk' : 'worker'} polling for queued prompts`)
  })()
}

// Health (2026-11-13). The dashboard's red banner only helps someone looking
// at /board, and a dead dashboard shows nothing at all. Each tick reads
// /api/health: a new set of problems toasts once, and ~3 minutes of failed
// fetches toasts "dashboard down" once, until it answers again.
const DOWN_AFTER = 180_000
let healthSig = ''
let downSince = 0
let downToasted = false
async function health($: EngineInterface): Promise<void> {
  let text: string
  try {
    const r = await $.http.fetch(`${DASH}/api/health`)
    if (!r.ok) throw new Error('not ok')
    text = r.text
  } catch {
    const t = Date.now()
    if (!downSince) downSince = t
    if (!downToasted && t - downSince >= DOWN_AFTER) {
      downToasted = true
      $.ui.toast('Dashboard down: 127.0.0.1:8765 has not answered for 3 minutes. ' +
        'The minder is not running and queued prompts are not delivered.')
    }
    return
  }
  if (downToasted) $.ui.toast('Dashboard is back.')
  downSince = 0
  downToasted = false
  try {
    const h = JSON.parse(text) as { ok: boolean; problems?: { text?: string }[] }
    const sig = h.ok ? '' : (h.problems ?? []).map(p => p.text ?? '').filter(Boolean).join('; ') || 'not ok'
    if (sig && sig !== healthSig) $.ui.toast(`Board health: ${sig.slice(0, 240)}`)
    healthSig = sig
  } catch { /* not JSON: an older dashboard without /api/health */ }
}

// Desk only: wake the worker when the board says its prompt is stuck. The
// board claims at most one wake per 120s, so a failure toasts that often.
async function wake($: EngineInterface): Promise<void> {
  try {
    const r = await $.http.fetch(`${DASH}/api/worker/wake`, { method: 'POST', headers: FORM, body: '' })
    if (!r.ok) return
    const w = (JSON.parse(r.text) as { wake: { id: number; action: string; waited: number } | null }).wake
    if (!w) return
    const text = `${WAKE_MARK} queued prompt ${w.id} (${w.action}) has waited ${w.waited}s ` +
      'and your poll is not running. No action needed: the mod takes it once you are up.'
    const sent = await $.session.send({ to: { sessionId: wakeTo }, text })
    if (sent.isDelivered) return
    // Not running: only the app's send_message starts a stopped session.
    const res = await $.mcp.call('ccd_session_mgmt', 'send_message', { session_id: wakeTo, message: text })
    const said = res.content.map(b => ('text' in b ? b.text : '') ?? '').join(' ')
    if (res.isError || !/delivered|queued/.test(said)) {
      // The fallback's answer is the useful part; the in-process reason is long
      // and only ever says the worker was not running, so it goes last.
      $.ui.toast(`Worker wake not delivered: ${said.slice(0, 300) || 'no reply from send_message'} ` +
        `(in-process: ${(sent.reason ?? '').slice(0, 60)})`)
    }
  } catch (err) {
    $.ui.toast(`Worker wake failed: ${String(err).slice(0, 160)}`)
  }
}

// Dispatch in code (2026-11-13). The board picks the next task a free client
// session should get (coord_mcp.sessions.next_dispatch) and leases it to one
// caller, so the desk and the worker ticking at once never both send it.
// Sent through the app's send_message, read as wake() reads it, and reported
// back so the board stamps the task (or counts the failure). One per tick.
// Off unless COORD_AUTO_DISPATCH=1.
async function dispatch($: EngineInterface): Promise<void> {
  type Dispatch = { task_id: string; client: string; session_id: string; message: string }
  let d: Dispatch | null = null
  try {
    const r = await $.http.fetch(`${DASH}/api/dispatch/claim`, {
      method: 'POST', headers: FORM, body: `claimer=${isDesk ? 'desk' : 'master'}`,
    })
    if (!r.ok) return
    d = (JSON.parse(r.text) as { dispatch: Dispatch | null }).dispatch
  } catch { return /* dashboard down: nothing claimed, nothing lost */ }
  if (!d) return
  let status = 'error'
  let said = ''
  try {
    const res = await $.mcp.call('ccd_session_mgmt', 'send_message', { session_id: d.session_id, message: d.message })
    said = res.content.map(b => ('text' in b ? b.text : '') ?? '').join(' ')
    const m = res.isError ? null : said.match(/delivered|queued/)
    if (m) status = m[0]
  } catch (err) {
    said = String(err)
  }
  try {
    await $.http.fetch(`${DASH}/api/dispatch/sent`, {
      method: 'POST', headers: FORM,
      body: `task_id=${encodeURIComponent(d.task_id)}&status=${status}&detail=${encodeURIComponent(said.slice(0, 400))}`,
    })
  } catch { /* the lease lapses; the board retries after its wait */ }
  if (status === 'error') $.ui.toast(`Auto-dispatch of ${d.task_id} to ${d.client} failed: ${said.slice(0, 160)}`)
}

// Session upkeep (2026-11-24, coord_mcp/upkeep.py). The board keeps the
// state for parked re-dispatch, the check that a session's clear fired, and
// restarts after a coord update; it leases one row a tick and names the app
// call it needs: get_session (is the session idle?), send (the Do task line,
// or the clear request), get_usage (did the clear fire?). This makes the call
// and reports what came back. Runs with auto-dispatch; the board's switches
// (vpn_watch, auto_redispatch, clear_check, code_restart) decide the rest.
async function upkeep($: EngineInterface): Promise<void> {
  type Up = { key: string; action: 'get_session' | 'send' | 'get_usage'; session_id: string; task_id: string | null;
    client: string | null; message?: string }
  let u: Up | null = null
  try {
    const r = await $.http.fetch(`${DASH}/api/upkeep/claim`, {
      method: 'POST', headers: FORM, body: `claimer=${isDesk ? 'desk' : 'master'}`,
    })
    if (!r.ok) return
    u = (JSON.parse(r.text) as { upkeep: Up | null }).upkeep
  } catch { return /* dashboard down, or an older board without upkeep */ }
  if (!u) return
  const text = (res: { content: { text?: string }[] }) => res.content.map(b => ('text' in b ? b.text : '') ?? '').join(' ')
  let body = `key=${encodeURIComponent(u.key)}`
  let said = ''
  try {
    if (u.action === 'get_session') {
      const res = await $.mcp.call('ccd_session_mgmt', 'get_session', { session_id: u.session_id })
      said = text(res)
      const m = res.isError ? null : said.match(/"isRunning"\s*:\s*(true|false)/)
      body += `&running=${m ? m[1] : ''}`
    } else if (u.action === 'get_usage') {
      const res = await $.mcp.call('ccd_session_mgmt', 'get_usage', { session_id: u.session_id })
      said = text(res)
      const i = said.indexOf('{')
      body += `&usage=${encodeURIComponent(!res.isError && i >= 0 ? said.slice(i) : '')}`
    } else {
      const res = await $.mcp.call('ccd_session_mgmt', 'send_message', { session_id: u.session_id, message: u.message ?? '' })
      said = text(res)
      const m = res.isError ? null : said.match(/delivered|queued/)
      body += `&status=${m ? m[0] : 'error'}`
    }
  } catch (err) {
    said = String(err)
    body += u.action === 'send' ? '&status=error' : ''
  }
  try {
    await $.http.fetch(`${DASH}/api/upkeep/report`, {
      method: 'POST', headers: FORM, body: `${body}&detail=${encodeURIComponent(said.slice(0, 300))}`,
    })
  } catch { /* the lease lapses; the board offers the row again */ }
}

// Ben's direct asks, handed back (2026-11-16, coord_mcp/direct.py). When a
// chain he asked for himself is finished, the board records one ready item;
// this toasts it once (the desk while it is live, else the worker) with the
// link. Not a question: the item waits on /board's Ready for you card.
async function readyToast($: EngineInterface): Promise<void> {
  let r: Ready | null = null
  try {
    const res = await $.http.fetch(`${DASH}/api/ready/claim`, {
      method: 'POST', headers: FORM, body: `claimer=${isDesk ? 'desk' : 'master'}`,
    })
    if (!res.ok) return
    r = (JSON.parse(res.text) as { ready: Ready | null }).ready
  } catch { return }
  if (!r) return
  const item = r
  await update($, ready, () => item)
  $.ui.toast(`Ready for you${r.client ? ` (${r.client})` : ''}: ${r.title.slice(0, 80)}. ${r.what.slice(0, 200)} ` +
    `${DASH}/board/task/${r.root_id}`, { timeoutMs: 20000 })
}

// Pipeline notes in code (2026-11-13). The board writes the one factual line
// (coord_mcp.queue.pipeline_note_text) for work that reached the client and
// leases one at a time; this adds it with sharepoint-pipeline's add_task_note
// ({id: SharePoint item number, note}) and reports back, and an ok records
// the "Pipeline note <id>: <note>" decision. Off unless
// COORD_AUTO_PIPELINE_NOTES=1.
async function pipelineNote($: EngineInterface): Promise<void> {
  type Note = { task_id: string; pipeline_id: string; item_id: number; note: string }
  let n: Note | null = null
  try {
    const r = await $.http.fetch(`${DASH}/api/pipeline-note/claim`, { method: 'POST', headers: FORM, body: '' })
    if (!r.ok) return
    n = (JSON.parse(r.text) as { note: Note | null }).note
  } catch { return }
  if (!n) return
  let status = 'error'
  let said = ''
  try {
    const res = await $.mcp.call('sharepoint-pipeline', 'add_task_note', { id: n.item_id, note: n.note })
    said = res.content.map(b => ('text' in b ? b.text : '') ?? '').join(' ')
    if (!res.isError) status = 'ok'
  } catch (err) {
    said = String(err)
  }
  try {
    await $.http.fetch(`${DASH}/api/pipeline-note/done`, {
      method: 'POST', headers: FORM,
      body: `task_id=${encodeURIComponent(n.task_id)}&status=${status}&detail=${encodeURIComponent(said.slice(0, 200))}`,
    })
  } catch { /* the lease lapses; the board offers it again */ }
  if (status === 'error') $.ui.toast(`Pipeline note for ${n.task_id} (item ${n.pipeline_id}) failed: ${said.slice(0, 160)}`)
}

// Pipeline lines (2026-11-15, coord_mcp/pipeline.py). Worker only. Every
// 30 minutes the board's cache of the SharePoint pipeline is refreshed from
// sharepoint-pipeline's get_pipeline (/api/pipeline/sync), so /pipeline can
// rank lines and the creation rule can check item numbers. A failed read
// keeps the old cache (the board refuses an empty payload).
//
// 2026-11-16: the first version never filled the cache and said nothing.
// get_pipeline's whole answer (~225k characters, notes included) is over the
// engine's MCP result cap, so $.mcp.call can hand back the "exceeds maximum
// allowed tokens. Output has been saved to <file>" stub instead of JSON, and a
// throw or hang in the old code left no trace. Now each stage is reported to
// the board (meta pipeline_sync_last, /api/pipeline/sync/report; `python -m
// coord_mcp.pipeline sync-status`), the call has a time limit, a saved-to-file
// answer is read back with $.fs, and only the fields the cache keeps are posted.
const SYNC_EVERY = 30 * 60_000
const SYNC_RETRY = 5 * 60_000  // after a failure
const SYNC_TIMEOUT = 120_000
const SYNC_FIELDS = ['id', 'title', 'client', 'status', 'priority', 'developer', 'startDate', 'endDate',
  'estHoursLow', 'estHoursHigh', 'pct', 'cvcTicket', 'modified', 'pm', 'functionalSpec'] as const
let syncedAt = 0
let syncing = false
async function syncReport($: EngineInterface, stage: string, ok: boolean, detail = ''): Promise<void> {
  try {
    await $.http.fetch(`${DASH}/api/pipeline/sync/report`, {
      method: 'POST', headers: FORM,
      body: `stage=${encodeURIComponent(stage)}&ok=${ok ? 1 : 0}&detail=${encodeURIComponent(detail.slice(0, 500))}`,
    })
  } catch { /* dashboard down: the toast below still says it */ }
}
function pipelineJson(text: string): Record<string, unknown> | null {
  const i = text.indexOf('{')
  if (i < 0) return null
  try { return JSON.parse(text.slice(i)) as Record<string, unknown> } catch { return null }
}
async function pipelineSync($: EngineInterface): Promise<void> {
  if (syncing || Date.now() - syncedAt < SYNC_EVERY) return
  syncing = true
  syncedAt = Date.now()
  const fail = async (stage: string, detail: string) => {
    syncedAt = Date.now() - SYNC_EVERY + SYNC_RETRY  // try again in 5 minutes, not every tick
    await syncReport($, stage, false, detail)
    $.ui.toast(`Pipeline sync: ${stage}: ${detail.slice(0, 160)}`)
  }
  try {
    await syncReport($, 'get_pipeline called', true)
    let text = ''
    try {
      const res = await Promise.race([
        $.mcp.call('sharepoint-pipeline', 'get_pipeline', {}),
        $.clock.sleep(SYNC_TIMEOUT).then(() => { throw new Error(`no answer in ${SYNC_TIMEOUT / 1000}s`) }),
      ])
      text = res.content.map(b => ('text' in b ? b.text : '') ?? '').join('')
      if (res.isError) return await fail('get_pipeline error', text)
    } catch (err) {
      return await fail('get_pipeline failed', String(err))
    }
    let data = pipelineJson(text)
    const saved = /saved to (.+?)\.?\s*(?:\n|$)/.exec(text)
    if (!data && saved) {
      try { data = pipelineJson(String(await $.fs.read(saved[1].trim()))) } catch (err) {
        return await fail('read saved answer failed', `${saved[1].trim()}: ${String(err)}`)
      }
    }
    if (!data) return await fail('answer not JSON', `${text.length} chars: ${text.slice(0, 300)}`)
    const slim = (v: unknown) => (Array.isArray(v) ? v : []).map(x =>
      Object.fromEntries(SYNC_FIELDS.map(k => [k, (x as Record<string, unknown>)?.[k] ?? null])))
    const payload = JSON.stringify({ items: slim(data.items), unscheduledItems: slim(data.unscheduledItems) })
    await syncReport($, 'posting', true, `${payload.length} chars from ${text.length}`)
    try {
      const r = await $.http.fetch(`${DASH}/api/pipeline/sync`, {
        method: 'POST', headers: FORM, body: `payload=${encodeURIComponent(payload)}`,
      })
      if (!r.ok) return await fail('board refused', `${r.status} ${r.text}`)
    } catch (err) {
      return await fail('post failed', String(err))
    }
  } finally {
    syncing = false
  }
}

// Each tick, one proposal Ben approved on /pipeline is created in SharePoint.
// The board leases it to this caller (/api/pipeline/create/claim), this
// creates it with sharepoint-pipeline's create_task {title, client,
// priority, note}, and the report back (/api/pipeline/create/done) reads the
// new item number from the answer and relinks every task under the proposal.
// An error is retried after 30 minutes and shows on /pipeline. Off with the
// board's switch pipeline_create.
async function pipelineCreate($: EngineInterface): Promise<void> {
  type Create = { proposal_id: string; title: string; client: string; priority: string | null; note: string }
  let c: Create | null = null
  try {
    const r = await $.http.fetch(`${DASH}/api/pipeline/create/claim`, { method: 'POST', headers: FORM, body: '' })
    if (!r.ok) return
    c = (JSON.parse(r.text) as { create: Create | null }).create
  } catch { return }
  if (!c) return
  let status = 'error'
  let said = ''
  try {
    const args: Record<string, string> = { title: c.title, client: c.client, note: c.note }
    if (c.priority) args.priority = c.priority
    const res = await $.mcp.call('sharepoint-pipeline', 'create_task', args)
    said = res.content.map(b => ('text' in b ? b.text : '') ?? '').join(' ')
    if (!res.isError) status = 'ok'
  } catch (err) {
    said = String(err)
  }
  try {
    const r = await $.http.fetch(`${DASH}/api/pipeline/create/done`, {
      method: 'POST', headers: FORM,
      body: `proposal_id=${encodeURIComponent(c.proposal_id)}&status=${status}&detail=${encodeURIComponent(said.slice(0, 2000))}`,
    })
    if (r.ok && (JSON.parse(r.text) as { status?: string }).status === 'error') status = 'error'
  } catch { /* the lease lapses; the board offers it again */ }
  if (status === 'error') $.ui.toast(`Pipeline item '${c.title.slice(0, 60)}' (${c.client}) not created: ${said.slice(0, 160)}`)
}

// Approved estimate hours (2026-12-28, coord_mcp/estimate_writeback.py). Worker
// only. Each tick claims one approved estimate, and nothing while the board's
// toggle estimate_writeback is off. The item is read first: hours already on it
// are never changed, only reported. Then update_task_estimate {id, low, high}
// and nothing else, and what the item reads afterwards goes back to the board.
async function itemHours($: EngineInterface, id: number): Promise<{ low: number | null; high: number | null }> {
  const res = await $.mcp.call('sharepoint-pipeline', 'get_task', { id })
  const text = res.content.map(b => ('text' in b ? b.text : '') ?? '').join('')
  const items = res.isError ? null : pipelineJson(text)?.items
  const it = (Array.isArray(items) ? items : []).find(x => (x as { id?: unknown })?.id === id) as
    { estHoursLow?: number | null; estHoursHigh?: number | null } | undefined
  if (!it || it.estHoursLow === undefined || it.estHoursHigh === undefined) {
    throw new Error(`item ${id} not read: ${text.slice(0, 120)}`)
  }
  return { low: it.estHoursLow, high: it.estHoursHigh }
}
async function estimateWrite($: EngineInterface): Promise<void> {
  type Write = { item_id: number; low: number; high: number }
  let w: Write | null = null
  try {
    const r = await $.http.fetch(`${DASH}/api/estimate-write/claim`, { method: 'POST', headers: FORM, body: '' })
    if (!r.ok) return
    w = (JSON.parse(r.text) as { write: Write | null }).write
  } catch { return }
  if (!w) return
  let status = 'error'
  let said = ''
  let now: { low: number | null; high: number | null } = { low: null, high: null }
  try {
    now = await itemHours($, w.item_id)
    if (now.low !== null || now.high !== null) {
      status = 'has_hours'
    } else {
      const res = await $.mcp.call('sharepoint-pipeline', 'update_task_estimate',
        { id: w.item_id, low: w.low, high: w.high })
      said = res.content.map(b => ('text' in b ? b.text : '') ?? '').join(' ')
      if (!res.isError) {
        now = await itemHours($, w.item_id)
        status = 'ok'
      }
    }
  } catch (err) {
    status = 'error'
    said = String(err)
  }
  try {
    const r = await $.http.fetch(`${DASH}/api/estimate-write/done`, {
      method: 'POST', headers: FORM,
      body: `item_id=${w.item_id}&status=${status}&low=${now.low ?? ''}&high=${now.high ?? ''}` +
        `&detail=${encodeURIComponent(said.slice(0, 300))}`,
    })
    if (r.ok) status = (JSON.parse(r.text) as { status?: string }).status ?? status
  } catch { /* the lease lapses; the next claim reads the item first, so nothing is written twice */ }
  if (status === 'error') $.ui.toast(`Estimate hours for pipeline #${w.item_id} not written: ${said.slice(0, 160)}`)
}

export const register: Register = on => {
  on('session.start', async ($, e, next) => { await start($); return next(e) })
  on('tool.call', async ($, e, next) => { await start($); return next(e) })

  on('session.measure', async ($, e, next) => {
    if (isMaster) ctx = e.context.tokens ?? ctx
    return next(e)
  })

  // The desk's wake, on the worker: starting this process was its whole job.
  // No turn, so busy stays clear and the prompt is taken now, not next tick.
  on('session.receive', async ($, e, next) => {
    await start($)
    if (!isMaster || e.agentId || !e.text.includes(WAKE_MARK)) return next(e)
    void take()
    return { consumed: 'master-console wake' }
  })

  on('prompt.submit', async ($, e, next) => {
    await start($)
    // Scheduled routines (hourly-triage, morning recap, the Outlook meetings
    // pull) run in the agents folder too, so MASTER_ROOT matched them. Once
    // their turn ended they sat idle with the poll running and took the
    // worker's queued prompts: the minder's "master owes work" landed in a
    // triage session twice on 11-12/13 and never reached master. A session
    // a schedule fires is not the worker. ('sdk' is not a signal: the desktop
    // app may hand Ben's own prompts in that way.)
    if (isMaster && (e.origin?.kind === 'scheduled-trigger' || SCHEDULED_TEXT.test(e.text))) {
      isMaster = false
      $.ui.status(undefined)
    }
    if (!mine()) return next(e)
    // The same wake, if the app hands it in as a prompt instead.
    if (isMaster && e.text.includes(WAKE_MARK)) {
      void take()
      return { drop: 'master-console: woken; the queued prompt follows' }
    }
    busy = true
    if (isDesk || isOutlook || ctx < clearAt) return next(e)  // Ben clears the desk and Outlook himself
    const note = `master-console AUTO-CLEAR: context is ${k(ctx)}, over the ${k(clearAt)} threshold. ` +
      'Do this turn\'s work, then coord_record_decision the handoff (live state plus Ben\'s question queue, ' +
      'naming any client you are waiting on), and make clear_session "self" the last call of the turn. ' +
      'Do not ask Ben first; say "cleared, handoff in <decision id>" under Done.'
    return next({ ...e, context: [...(e.context ?? []), note] })
  })

  on('turn.complete', async ($, e, next) => {
    await start($)
    if (e.agentId || !mine()) return next(e)
    busy = false
    await refresh()  // the turn may have presented a question
    return next(e)
  })

  // A self-clear is the last call of its turn, and that turn never reports
  // turn.complete: without this, busy stays set and no queued prompt is taken.
  on('session.end', async ($, e, next) => {
    if (mine() && e.reason === 'clear') busy = false
    return next(e)
  })

  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    if (!isDesk || e.props.hasSurvey) return next(e)
    const list = await read($, parked)
    const texts = await read($, actions)
    const q = await read($, question)
    const rd = await read($, ready)
    const { Box, Button, Link, Text } = $.ui.resolve(e)
    const send = (text: string) => () => { void $.prompt.submit({ text, asUser: true }) }
    // The worker's work, queued to it from the desk.
    const work = (action: string, task?: string) => () => {
      void $.http.fetch(`${DASH}/api/prompt`, {
        method: 'POST', headers: { ...FORM, Accept: 'application/json' },
        body: `action=${action}` + (task ? `&task=${task}` : ''),
      }).catch(() => { /* dashboard down: the press is lost, as a page's would be */ })
    }
    const answer = (q: Question, i: number) => () => {
      void (async () => {
        await update($, question, () => null)
        await $.prompt.submit({ text: q.prompts[i], asUser: true })
        try {
          await $.http.fetch(`${DASH}/api/question/close`, {
            method: 'POST',
            headers: FORM,
            body: `question=${q.id}`,
          })
        } catch { /* dashboard down: master's next question closes it anyway */ }
      })()
    }
    return (
      <Box flexDirection="column" rowGap={1}>
        <Box flexDirection="row" flexWrap="wrap" alignItems="center" gap={1}>
          <Button key="next" variant="primary" onPress={send(texts.next ?? FALLBACK.next)}>Next question</Button>
          <Button key="board" onPress={work('board')}>Board check</Button>
          <Button key="cleanup" onPress={work('cleanup')}>Board cleanup</Button>
          {list.slice(0, MAX_BUTTONS).map(d => (
            <Button key={`re-${d.id}`} onPress={work('redispatch', d.id)}>
              Re-dispatch {d.client} <Text dimColor>{d.id.slice(0, 8)}</Text>
            </Button>
          ))}
          {list.length > MAX_BUTTONS ? <Text dimColor>+{list.length - MAX_BUTTONS} parked on /board</Text> : null}
        </Box>
        {rd ? (
          <Box flexDirection="row" flexWrap="wrap" alignItems="center" gap={1}>
            <Text>
              Ready for you{rd.client ? ` (${rd.client})` : ''}:{' '}
              <Link href={`${DASH}/board/task/${rd.root_id}`}>{rd.title.slice(0, 80)}</Link>
              <Text dimColor> {rd.what.slice(0, 160)}</Text>
            </Text>
            <Button key="ready-done" onPress={() => { void update($, ready, () => null) }}>Dismiss</Button>
          </Box>
        ) : null}
        {q ? <Text>{q.question_labeled || q.question}</Text> : null}
        {q ? (
          <Box flexDirection="row" flexWrap="wrap" alignItems="center" gap={1}>
            <Text dimColor>
              Answer {q.task_id
                ? <Link href={`${DASH}/board/task/${q.task_id}`}>{q.ref.slice(0, 12)}</Link>
                : q.ref}
              {q.ref_label ? ` (${q.ref_label})` : null}
              {q.path ? ' · ' : null}
              {q.path ? <Link href={`${DASH}/board/question/${q.id}/file`}>{q.path.split(/[\\/]/).pop()}</Link> : null}:
            </Text>
            {q.options.map((o, i) => (
              <Button key={`ans-${q.id}-${i}`} variant={i === q.recommended ? 'primary' : undefined}
                onPress={answer(q, i)}>{o}</Button>
            ))}
          </Box>
        ) : null}
      </Box>
    )
  })
}
