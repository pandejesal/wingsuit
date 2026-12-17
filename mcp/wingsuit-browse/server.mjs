// MCP server: wingsuit-browse — Freefall's safety layer on top of OpenCode's
// browse MCP, for models running INSIDE OpenCode (DeepSeek, Muse Ember, ...).
//
// Why this exists (see README.md): Freefall (walidboulanouar/freefall) is a
// standalone macOS voice+screen agent with its OWN planner loop and API keys.
// Browse is a set of browser tools the host model calls. This server keeps
// Browse's execution and real signed-in browser, and adds the Freefall parts
// Browse lacks: a safety gate (deny/confirm/allow) before every mutation,
// dry-run / guide / read-only modes (dry-run is the default, like Freefall's
// CLI), an instant-command grammar, and JSONL timing telemetry with replay.
//
// The host model stays the planner — no second LLM, no extra API key.
import { execFile } from "node:child_process"
import { promisify } from "node:util"
import fs from "node:fs"
import path from "node:path"
import os from "node:os"
import { startMcpServer, jsonResult } from "../_shared/mcp.mjs"
import { load, save } from "../_shared/store.mjs"
import * as browse from "../_shared/browse.mjs"
import { classify, modeAllowsAction, MODES } from "./gate.mjs"
import { matchInstant } from "./instant.mjs"

const KEY = "wingsuit-browse"
const DEFAULTS = { tab: null, mode: "dry-run", lastScroll: null }
const RUNLOG = path.join(os.homedir(), ".config", "opencode", "state", "google-bridge", "wingsuit-browse-runs.jsonl")
const SHOT_DIR = path.join(os.homedir(), ".config", "opencode", "state", "google-bridge", "wingsuit-browse")
const run = promisify(execFile)

// Call any browse CLI tool with a JSON argument object (browse <tool> --json).
async function browseTool(tool, args) {
  const { stdout } = await run(browse.BROWSE_BIN, [tool, "--json", JSON.stringify(args)], {
    maxBuffer: 64 * 1024 * 1024, timeout: 135000, windowsHide: true,
  })
  let body = stdout.replace(/^tab:\s*\S+\s*/m, "").split(/\r?\n/).filter((l) => !/^Page:/.test(l)).join("\n").trim()
  try { return JSON.parse(body) } catch { return { raw: body } }
}

function state() { return load(KEY, DEFAULTS) }
function setState(patch) { const s = { ...state(), ...patch }; save(KEY, s); return s }

function telemetry(entry) {
  try {
    fs.mkdirSync(path.dirname(RUNLOG), { recursive: true })
    fs.appendFileSync(RUNLOG, JSON.stringify({ ts: new Date().toISOString(), ...entry }) + "\n", "utf8")
  } catch { /* telemetry never breaks a tool call */ }
}

// --- Tab lifecycle: the managed tab can go stale (the user, idle cleanup or a
// crash closed it). Every requireTab verifies it against the browse tabs list
// and forgets it on a miss, instead of failing every later call with a ghost id.
async function listTabs() {
  const out = await browse.tabs({ action: "list" })
  const data = out?.data ?? out
  if (Array.isArray(data?.tabs)) return data.tabs
  if (Array.isArray(data)) return data
  return null
}

function tabKey(t) {
  // A tab can be addressed by its numeric id or a chosen string id
  // ("work-mail"); match the managed value against BOTH or a valid tab
  // stored under a chosen id would be pruned (verifier finding).
  return [t?.tab, t?.id].filter((v) => v !== undefined && v !== null).map(String)
}

async function pruneManagedTab() {
  const s = state()
  if (s.tab === null || s.tab === undefined) return { tab: null, pruned: false }
  let open
  try { open = await listTabs() } catch { return { tab: s.tab, pruned: false } } // relay down: keep
  if (open === null) return { tab: s.tab, pruned: false }
  if (open.some((t) => tabKey(t).includes(String(s.tab)))) return { tab: s.tab, pruned: false }
  setState({ tab: null })
  telemetry({ tool: "tab-prune", stale_tab: s.tab, ms: 0 })
  return { tab: null, pruned: true, stale: s.tab }
}

async function requireTab(input) {
  const managed = await pruneManagedTab()
  const tab = input.tab ?? managed.tab
  if (tab === null || tab === undefined) {
    const stale = managed.pruned ? ` Managed tab ${managed.stale} is gone (not in the browse tabs list) and was cleared.` : ""
    throw new Error(`No tab yet: call ws_open with a URL first (or pass tab).${stale}`)
  }
  return tab
}

// The gated executor. dry-run: classify + report, post nothing.
// confirm verdict without confirm:true: stop and ask (re-call with confirm).
async function act(input) {
  const t0 = Date.now()
  const tab = await requireTab(input)
  const s = state()
  const verdict = classify(input)
  const gate = modeAllowsAction(s.mode, { mutating: true })

  if (!gate.allowed) {
    telemetry({ tool: "ws_act", action: input.action, mode: s.mode, verdict: "refused-mode", ms: Date.now() - t0 })
    return { ok: false, refused: true, mode: s.mode, reason: gate.reason, hint: "ws_observe is still available. Use ws_set_mode to change mode." }
  }
  if (verdict.verdict === "deny") {
    telemetry({ tool: "ws_act", action: input.action, mode: s.mode, verdict: "deny", reason: verdict.reason, ms: Date.now() - t0 })
    return { ok: false, denied: true, verdict: verdict.verdict, reason: verdict.reason, hint: "Blocked by the safety gate. Do not rephrase to evade it." }
  }
  if (s.mode === "dry-run") {
    telemetry({ tool: "ws_act", action: input.action, mode: s.mode, verdict: verdict.verdict, dry_run: true, ms: Date.now() - t0 })
    return { ok: true, dry_run: true, would_run: describe(input), verdict: verdict.verdict, reason: verdict.reason || "dry-run posts nothing", hint: "Looks right? ws_set_mode live, then re-call. A confirm verdict would ask you first in live mode." }
  }
  if (verdict.verdict === "confirm" && !input.confirm) {
    telemetry({ tool: "ws_act", action: input.action, mode: s.mode, verdict: "confirm-pending", reason: verdict.reason, ms: Date.now() - t0 })
    return { ok: false, needs_confirmation: true, verdict: verdict.verdict, reason: verdict.reason, would_run: describe(input), hint: "Ask the user in plain words, then re-call the same ws_act with confirm:true." }
  }

  const args = { tab }
  for (const k of ["ref", "selector", "text", "value", "key", "submit", "checked", "deltaX", "deltaY", "clickCount", "button", "force"]) {
    if (input[k] !== undefined) args[k] = input[k]
  }
  if (input.action === "fill" && input.fields) args.fields = input.fields
  const result = await browseTool(input.action, args)
  if (input.action === "scroll") setState({ lastScroll: { at: Date.now(), deltaY: input.deltaY ?? 0 } })
  telemetry({ tool: "ws_act", action: input.action, mode: s.mode, verdict: verdict.verdict, ms: Date.now() - t0 })
  return { ok: true, executed: describe(input), verdict: verdict.verdict, result }
}

function describe(input) {
  const target = input.label ? ` "${input.label}"` : input.selector ? ` ${input.selector}` : input.ref ? ` ref ${input.ref}` : ""
  let extra = ""
  if (input.action === "type" || input.action === "fill") extra = ` ${JSON.stringify(String(input.text ?? input.value ?? "").slice(0, 80))}`
  else if (input.action === "press") extra = ` ${input.key}`
  else if (input.action === "scroll") extra = ` deltaY=${input.deltaY ?? 0}`
  return `${input.action}${target}${extra}`
}

// Mode discipline for the expanded browser surface: the same refusals as
// ws_act (guide/read-only never mutate, dry-run plans without running), with
// telemetry under each tool's own name. `run` performs the real browse call.
async function gated(tool, input, { mutating = true, tab, wouldRun = "", run }) {
  const t0 = Date.now()
  const s = state()
  const gate = modeAllowsAction(s.mode, { mutating })
  if (!gate.allowed) {
    telemetry({ tool, mode: s.mode, verdict: "refused-mode", ms: Date.now() - t0 })
    return { ok: false, refused: true, mode: s.mode, reason: gate.reason, hint: "ws_observe is still available. Use ws_set_mode to change mode." }
  }
  if (mutating && s.mode === "dry-run") {
    telemetry({ tool, mode: s.mode, verdict: "dry-run", dry_run: true, ms: Date.now() - t0 })
    return { ok: true, dry_run: true, would_run: wouldRun, verdict: "allow", reason: "dry-run posts nothing", hint: "Looks right? ws_set_mode live, then re-call." }
  }
  try {
    const result = await run()
    telemetry({ tool, mode: s.mode, verdict: "executed", ...(tab !== undefined && tab !== null ? { tab } : {}), ms: Date.now() - t0 })
    return { ok: true, mode: s.mode, ...(tab !== undefined && tab !== null ? { tab } : {}), ...(wouldRun ? { executed: wouldRun } : {}), result }
  } catch (err) {
    telemetry({ tool, mode: s.mode, verdict: "error", reason: err.message, ms: Date.now() - t0 })
    return { ok: false, mode: s.mode, reason: `${tool} failed: ${err.message}` }
  }
}

function payload(out) {
  return out?.data ?? out?.raw ?? null
}

// Screenshots: the browse CLI only writes images inside its file roots
// (default: the temp dir), so capture there, move the file into the state dir,
// and return only its path and size — never inline base64.
async function saveScreenshot(input) {
  const t0 = Date.now()
  const tab = await requireTab(input)
  const tmpDir = path.join(os.tmpdir(), "opencode", "wingsuit-browse")
  const name = `shot-${Date.now()}-${process.pid}.png`
  const tmpPath = path.join(tmpDir, name)
  fs.mkdirSync(tmpDir, { recursive: true })
  const args = { tab, path: tmpPath }
  if (input.fullPage) args.fullPage = true
  if (input.ref) args.ref = input.ref
  if (input.selector) args.selector = input.selector
  if (input.labels) args.labels = true
  let out
  try { out = await browse.screenshot(args) }
  catch (err) {
    telemetry({ tool: "ws_screenshot", mode: state().mode, tab, verdict: "error", ms: Date.now() - t0 })
    return { ok: false, mode: state().mode, tab, reason: `screenshot failed: ${err.message}` }
  }
  if (!fs.existsSync(tmpPath)) {
    telemetry({ tool: "ws_screenshot", mode: state().mode, tab, verdict: "no-file", ms: Date.now() - t0 })
    return { ok: false, mode: state().mode, tab, reason: "browse did not save a screenshot file (no inline image is ever returned)" }
  }
  fs.mkdirSync(SHOT_DIR, { recursive: true })
  const finalPath = path.join(SHOT_DIR, name)
  try { fs.renameSync(tmpPath, finalPath) }
  catch { fs.copyFileSync(tmpPath, finalPath); fs.unlinkSync(tmpPath) }
  const bytes = fs.statSync(finalPath).size
  const data = out?.data ?? {}
  const labels = Array.isArray(data) ? data : Array.isArray(data.labels) ? data.labels : null
  const meta = Array.isArray(data) ? {} : data
  telemetry({ tool: "ws_screenshot", mode: state().mode, tab, bytes, ms: Date.now() - t0 })
  return { ok: true, mode: state().mode, tab, path: finalPath, bytes, width: meta.width ?? null, height: meta.height ?? null, format: meta.format ?? "png", ...(labels ? { labels } : {}) }
}

// --- Desktop tools (ws_desktop_*): same gate + modes, Freefall brain over
// stdio. The bridge (desktop.mjs, SPEC C4) is loaded lazily via dynamic
// import so the browser tools above keep working when it is absent, and the
// client is a lazy singleton — spawning the brain is deferred until a live
// desktop call needs it (dry-run never calls the brain at all).
const DESKTOP_FRAME_DIR = path.join(os.homedir(), ".config", "opencode", "state", "google-bridge", "wingsuit-desktop")
const DEFAULT_DESKTOP_PYTHON = "C:\\Users\\DELL\\wingsuit\\.venv\\Scripts\\python.exe"
// Audit F1/F2 (verified in brain code): the local MCP path cannot inject live
// input today — WireSink hardcodes DryRunBackend and local modes lock to
// dry-run, so freefall_act comes back "(ok, simulated)". T1 adds gated
// local-live later; until then never claim a live desktop action executed.
const BRAIN_LOCAL_NOTE = "freefall mcp (local, dry-run/simulated until T1)"
const BRAIN_SIMULATED_REASON = "brain local path is simulated-only until T1 gated local-live lands"

let desktopModulePromise = null
let desktopClient = null

function loadDesktopModule() {
  if (!desktopModulePromise) {
    desktopModulePromise = import("./desktop.mjs").catch((err) => { desktopModulePromise = null; throw err })
  }
  return desktopModulePromise
}

async function getDesktop() {
  let mod
  try { mod = await loadDesktopModule() }
  catch (err) { return { ok: false, enabled: false, reason: `desktop bridge (desktop.mjs) unavailable: ${err.message}` } }
  let enabled
  try {
    enabled = typeof mod.desktopEnabled === "function"
      ? !!mod.desktopEnabled()
      : fs.existsSync(process.env.FREEFALL_WIN_PYTHON || DEFAULT_DESKTOP_PYTHON)
  } catch (err) { return { ok: false, enabled: false, reason: `desktopEnabled check failed: ${err.message}` } }
  if (!enabled) return { ok: false, enabled: false, reason: `Freefall Windows brain python not found (set FREEFALL_WIN_PYTHON or install the fork venv at ${DEFAULT_DESKTOP_PYTHON})` }
  if (typeof mod.createDesktopClient !== "function") return { ok: false, enabled: true, reason: "desktop.mjs does not export createDesktopClient" }
  if (!desktopClient) {
    try { desktopClient = mod.createDesktopClient({}) }
    catch (err) { return { ok: false, enabled: true, reason: `desktop client create failed: ${err.message}` } }
    if (!desktopClient || typeof desktopClient.callTool !== "function") {
      desktopClient = null
      return { ok: false, enabled: true, reason: "createDesktopClient did not return a client with callTool" }
    }
  }
  return { ok: true, enabled: true, mod, client: desktopClient }
}

const VERDICT_RANK = { allow: 0, confirm: 1, deny: 2 }
function worstVerdict(perLine) {
  let worst = "allow"
  for (const l of perLine ?? []) if ((VERDICT_RANK[l?.verdict] ?? 0) > VERDICT_RANK[worst]) worst = l.verdict
  return worst
}
function unescapeDesktopText(s) {
  return String(s).replace(/\\n/g, "\n").replace(/\\"/g, '"').replace(/\\\\/g, "\\")
}
// Fallback classifier (SPEC C4 grammar over gate.mjs classify) used only
// until desktop.mjs lands; fail-closed like the real one.
function fallbackClassifyDesktopLines(lines, { label } = {}) {
  const perLine = lines.map((rawLine) => {
    const line = String(rawLine)
    const t = line.trim()
    let action
    const typeM = t.match(/^type\s+"(.*)"$/is)
    const pressM = t.match(/^press\s+(.+)$/i)
    const clickM = t.match(/^click\s+(.+)$/i)
    if (typeM) action = { action: "type", text: unescapeDesktopText(typeM[1]), label }
    else if (pressM) action = { action: "press", key: pressM[1].trim(), label }
    else if (clickM) {
      const rest = clickM[1].trim()
      const quoted = rest.match(/^"(.*)"$/s)
      action = { action: "click", label: label ?? (quoted ? unescapeDesktopText(quoted[1]) : rest) }
    } else action = { action: "type", text: t, label }
    const c = classify(action)
    return { line, verdict: c.verdict, reason: c.reason }
  })
  const verdict = worstVerdict(perLine)
  return { verdict, reason: perLine.find((l) => l.verdict === verdict)?.reason || "", perLine }
}
async function classifyDesktopLinesSafe(lines, label) {
  let mod = null
  try { mod = await loadDesktopModule() } catch { mod = null }
  if (mod && typeof mod.classifyDesktopLines === "function") return await mod.classifyDesktopLines(lines, { label })
  return fallbackClassifyDesktopLines(lines, { label })
}

function tryParseJson(text) { try { return JSON.parse(text) } catch { return null } }
function unwrapBrainResult(res) {
  if (res === null || typeof res !== "object") return res
  if (Array.isArray(res)) return res
  if ("result" in res) return unwrapBrainResult(res.result)
  if (res.structuredContent && typeof res.structuredContent === "object") {
    return "result" in res.structuredContent ? res.structuredContent.result : res.structuredContent
  }
  if (Array.isArray(res.content)) {
    if (res.content.length === 1 && res.content[0]?.type === "text") {
      return tryParseJson(res.content[0].text) ?? res.content[0].text
    }
    return res.content
  }
  return res
}
// freefall_observe over MCP returns content blocks: a text block with JSON
// {seq,label,mode,tasks} and an ImageContent {type:"image", data:<base64
// jpeg>, mimeType:"image/jpeg"} — the jpeg is NOT in the text JSON. Pull the
// image block's data first, then fall back to a bounded walk for bridges
// that unwrap content into a plain object. The jpeg never leaves this
// function except as a file on disk.
function extractObserve(res) {
  let jpeg = null
  let data = null
  const root = res && typeof res === "object" && "result" in res ? res.result : res
  const content = Array.isArray(root?.content) ? root.content : Array.isArray(res?.content) ? res.content : null
  if (content) {
    for (const block of content) {
      if (block?.type === "image" && typeof block.data === "string" && !jpeg) jpeg = block.data
      if (block?.type === "text" && typeof block.text === "string" && !data) {
        const parsed = tryParseJson(block.text)
        if (parsed && typeof parsed === "object") data = parsed
      }
    }
  }
  if (!data && root?.structuredContent && typeof root.structuredContent === "object") data = root.structuredContent
  if (!jpeg || !data) {
    const stack = [res]
    let steps = 0
    while (stack.length && steps++ < 500 && (!jpeg || !data)) {
      const node = stack.pop()
      if (typeof node === "string") {
        const parsed = tryParseJson(node)
        if (parsed && typeof parsed === "object" && (parsed.jpeg || parsed.seq !== undefined || parsed.tasks)) {
          if (!data) data = parsed
          if (!jpeg && typeof parsed.jpeg === "string") jpeg = parsed.jpeg
        }
        continue
      }
      if (!node || typeof node !== "object") continue
      if (typeof node.jpeg === "string" && !jpeg) jpeg = node.jpeg
      if (node.type === "image" && typeof node.data === "string" && !jpeg) jpeg = node.data
      if (!data && (node.seq !== undefined || node.tasks !== undefined || node.mode !== undefined)) data = node
      for (const v of Object.values(node)) stack.push(v)
    }
  }
  // T2 observe fields (width/height/local/backend) pass through only when
  // the brain provides them; older brains omit them entirely.
  return {
    jpeg,
    seq: data?.seq ?? data?.frame_seq ?? null,
    mode: data?.mode ?? null,
    tasks: data?.tasks ?? [],
    ...(data?.width !== undefined ? { width: data.width } : {}),
    ...(data?.height !== undefined ? { height: data.height } : {}),
    ...(data?.local !== undefined ? { local: data.local } : {}),
    ...(data?.backend !== undefined ? { backend: data.backend } : {}),
  }
}

// T2 fields from extractObserve, present only when the brain sent them.
function observeExtra(obs) {
  return {
    ...(obs?.width !== undefined ? { width: obs.width } : {}),
    ...(obs?.height !== undefined ? { height: obs.height } : {}),
    ...(obs?.local !== undefined ? { local: obs.local } : {}),
    ...(obs?.backend !== undefined ? { backend: obs.backend } : {}),
  }
}

// Flatten every string in a brain result (bounded) for honesty checks: the
// local brain reports act outcomes as text like "type \"x\" (ok, simulated)",
// "(error: …)" or "(denied: …)" — those must never read as executed input.
function brainText(res) {
  const parts = []
  const stack = [res]
  let steps = 0
  while (stack.length && steps++ < 500) {
    const node = stack.pop()
    if (typeof node === "string") parts.push(node)
    else if (node && typeof node === "object") for (const v of Object.values(node)) stack.push(v)
  }
  return parts.join("\n")
}
function brainLooksSimulated(res) {
  const t = brainText(res)
  return /simulated/i.test(t) || /\(error[:)]/i.test(t) || /\(denied:/i.test(t) || /^denied:/im.test(t)
}
function isModeUnavailable(err) {
  return /mode unavailable on this client/i.test(err?.message ?? String(err ?? ""))
}

function desktopLines(input) {
  if (!Array.isArray(input?.lines)) return []
  return input.lines.map((l) => String(l)).filter((l) => l.trim().length > 0)
}

async function desktopAct(input) {
  const t0 = Date.now()
  const s = state()
  const lines = desktopLines(input)
  if (!lines.length) {
    telemetry({ tool: "ws_desktop_act", mode: s.mode, verdict: "invalid", ms: Date.now() - t0 })
    return { ok: false, mode: s.mode, reason: "lines must be a non-empty array of desktop command lines", hint: "Pass lines like 'type \"hello\"', 'press Control+L', 'click \"Delete\"'." }
  }
  if (input.expected_seq !== undefined && !Number.isInteger(input.expected_seq)) {
    telemetry({ tool: "ws_desktop_act", mode: s.mode, verdict: "invalid-expected-seq", ms: Date.now() - t0 })
    return { ok: false, mode: s.mode, reason: "expected_seq must be an integer frame sequence (the seq from ws_desktop_observe), or omitted", hint: "Re-observe with ws_desktop_observe and pass its seq as expected_seq, or omit expected_seq." }
  }
  let classified
  try { classified = await classifyDesktopLinesSafe(lines, input.label) }
  catch (err) {
    telemetry({ tool: "ws_desktop_act", mode: s.mode, verdict: "classify-error", ms: Date.now() - t0 })
    return { ok: false, mode: s.mode, reason: `desktop classification failed (fail-closed, nothing ran): ${err.message}`, hint: "Report this; do not retry around the gate." }
  }
  const perLine = Array.isArray(classified?.perLine) ? classified.perLine : []
  const verdict = classified?.verdict || worstVerdict(perLine)
  const reason = classified?.reason || perLine.find((l) => l.verdict === verdict)?.reason || ""
  const wouldRun = lines.join("\n")
  const gate = modeAllowsAction(s.mode, { mutating: true })
  if (!gate.allowed) {
    telemetry({ tool: "ws_desktop_act", mode: s.mode, verdict: "refused-mode", gate_verdict: verdict, ms: Date.now() - t0 })
    return { ok: false, refused: true, mode: s.mode, verdict, reason: gate.reason, hint: "ws_desktop_observe is still available. Use ws_set_mode to change mode." }
  }
  if (verdict === "deny") {
    telemetry({ tool: "ws_desktop_act", mode: s.mode, verdict: "deny", reason, ms: Date.now() - t0 })
    return { ok: false, denied: true, blocked: true, ...(s.mode === "dry-run" ? { dry_run: true } : {}), mode: s.mode, verdict, reason, would_run: wouldRun, lines, hint: "Blocked by the safety gate. Do not rephrase to evade it." }
  }
  if (s.mode === "dry-run") {
    telemetry({ tool: "ws_desktop_act", mode: s.mode, verdict, dry_run: true, ms: Date.now() - t0 })
    return { ok: true, dry_run: true, would_run: wouldRun, lines, verdict, reason: reason || "dry-run posts nothing", hint: "Looks right? ws_set_mode live, then re-call. A confirm verdict would ask you first in live mode." }
  }
  if (verdict === "confirm" && !input.confirm) {
    telemetry({ tool: "ws_desktop_act", mode: s.mode, verdict: "confirm-pending", reason, ms: Date.now() - t0 })
    return { ok: false, needs_confirmation: true, mode: s.mode, verdict, reason, would_run: wouldRun, lines, hint: "Ask the user in plain words, then re-call the same ws_desktop_act with confirm:true." }
  }
  const desk = await getDesktop()
  if (!desk.ok) {
    telemetry({ tool: "ws_desktop_act", mode: s.mode, verdict: "unavailable", reason: desk.reason, ms: Date.now() - t0 })
    return { ok: false, enabled: false, mode: s.mode, verdict, reason: desk.reason }
  }
  // T1 plumbing: with confirm:true, forward the 0-based indices of the
  // perLine verdicts that were "confirm" so the brain skips its confirm
  // ask for exactly those lines (unconfirmed confirm-lines deny there).
  // Dry-run never reaches here, so confirm:true in dry-run stays dry and
  // no brain call is made.
  const confirmed = input.confirm
    ? perLine.map((l, i) => (l?.verdict === "confirm" ? i : -1)).filter((i) => i >= 0)
    : null
  const actArgs = { lines }
  if (confirmed !== null) actArgs.confirmed = confirmed
  if (input.expected_seq !== undefined) actArgs.expected_seq = input.expected_seq
  try {
    const rawResult = await desk.client.callTool("freefall_act", actArgs)
    const result = unwrapBrainResult(rawResult)
    if (brainLooksSimulated(result) || brainLooksSimulated(rawResult)) {
      telemetry({ tool: "ws_desktop_act", mode: s.mode, verdict: "blocked-simulated", reason: BRAIN_SIMULATED_REASON, ...(confirmed !== null ? { confirmed } : {}), ...(actArgs.expected_seq !== undefined ? { expected_seq: actArgs.expected_seq } : {}), ms: Date.now() - t0 })
      return { ok: false, blocked: true, mode: s.mode, verdict, lines, reason: BRAIN_SIMULATED_REASON, raw: result }
    }
    telemetry({ tool: "ws_desktop_act", mode: s.mode, verdict, ...(confirmed !== null ? { confirmed } : {}), ...(actArgs.expected_seq !== undefined ? { expected_seq: actArgs.expected_seq } : {}), ms: Date.now() - t0 })
    return { ok: true, executed: wouldRun, lines, verdict, result }
  } catch (err) {
    if (isModeUnavailable(err)) {
      telemetry({ tool: "ws_desktop_act", mode: s.mode, verdict: "blocked-mode-unavailable", reason: err.message, ms: Date.now() - t0 })
      return { ok: false, blocked: true, mode: s.mode, verdict, lines, reason: BRAIN_SIMULATED_REASON, raw: err.message }
    }
    telemetry({ tool: "ws_desktop_act", mode: s.mode, verdict: "error", reason: err.message, ms: Date.now() - t0 })
    return { ok: false, mode: s.mode, verdict, reason: `desktop brain call failed: ${err.message}` }
  }
}

async function desktopObserve() {
  const t0 = Date.now()
  const s = state()
  const desk = await getDesktop()
  if (!desk.ok) {
    telemetry({ tool: "ws_desktop_observe", mode: s.mode, verdict: "unavailable", reason: desk.reason, ms: Date.now() - t0 })
    return { ok: false, enabled: false, mode: s.mode, reason: desk.reason }
  }
  let raw
  try { raw = await desk.client.callTool("freefall_observe", {}) }
  catch (err) {
    telemetry({ tool: "ws_desktop_observe", mode: s.mode, verdict: "error", reason: err.message, ms: Date.now() - t0 })
    return { ok: false, mode: s.mode, reason: `desktop brain call failed: ${err.message}` }
  }
  if (raw?.isError || raw?.result?.isError) {
    telemetry({ tool: "ws_desktop_observe", mode: s.mode, verdict: "brain-error", ms: Date.now() - t0 })
    return { ok: false, mode: s.mode, reason: "brain observe returned isError (no frame saved)" }
  }
  const obs = extractObserve(raw)
  if (!obs.jpeg) {
    telemetry({ tool: "ws_desktop_observe", mode: s.mode, verdict: "no-frame", seq: obs.seq, ms: Date.now() - t0 })
    return { ok: false, mode: obs.mode ?? s.mode, reason: "brain observe returned no JPEG frame", seq: obs.seq, tasks: obs.tasks, ...observeExtra(obs) }
  }
  if (!Number.isInteger(obs.seq) || obs.seq < 0) {
    telemetry({ tool: "ws_desktop_observe", mode: s.mode, verdict: "invalid-seq", seq: obs.seq, ms: Date.now() - t0 })
    return { ok: false, mode: obs.mode ?? s.mode, reason: `brain observe returned invalid seq (${JSON.stringify(obs.seq)}); frame not saved`, seq: obs.seq, tasks: obs.tasks, ...observeExtra(obs) }
  }
  const framePath = path.join(DESKTOP_FRAME_DIR, `frame-${obs.seq}.jpg`)
  try {
    fs.mkdirSync(DESKTOP_FRAME_DIR, { recursive: true })
    fs.writeFileSync(framePath, Buffer.from(obs.jpeg, "base64"))
  } catch (err) {
    telemetry({ tool: "ws_desktop_observe", mode: s.mode, verdict: "save-error", seq: obs.seq, ms: Date.now() - t0 })
    return { ok: false, mode: obs.mode ?? s.mode, reason: `saving desktop frame failed: ${err.message}`, seq: obs.seq, tasks: obs.tasks, ...observeExtra(obs) }
  }
  telemetry({ tool: "ws_desktop_observe", mode: s.mode, brain_mode: obs.mode, seq: obs.seq, ms: Date.now() - t0 })
  return { ok: true, seq: obs.seq, mode: obs.mode ?? s.mode, tasks: obs.tasks, frame_path: framePath, ...observeExtra(obs) }
}

const actProps = {
  tab: { type: ["number", "string"], description: "Tab id from ws_open/replay. Defaults to the managed tab." },
  action: { type: "string", enum: ["click", "fill", "type", "press", "select", "scroll", "drag", "hover"], description: "Browse action to gate + run." },
  ref: { type: "string", description: "Snapshot ref, e.g. e12." },
  selector: { type: "string", description: "CSS/Playwright selector." },
  label: { type: "string", description: "Visible label of the target from the snapshot line, e.g. 'Delete recipe'. The gate reads this for irreversible verbs." },
  text: { type: "string" }, value: { type: "string" },
  key: { type: "string", description: "For press: Enter, Control+Tab, ..." },
  submit: { type: "boolean" }, checked: { type: "boolean" }, confirm: { type: "boolean", description: "Set true only after the user said yes to a confirm verdict." },
  deltaX: { type: "integer" }, deltaY: { type: "integer" },
  fields: { type: "array", items: { type: "object" }, description: "For fill: several fields at once." },
}

const tools = [
  {
    name: "ws_status",
    description: "Relay/browser state, current wingsuit-browse mode (default dry-run), managed tab, and last-run telemetry count. Call first.",
    inputSchema: { type: "object", properties: {}, additionalProperties: false },
    handler: async () => {
      const relay = await browse.status()
      const managed = await pruneManagedTab()
      const runs = fs.existsSync(RUNLOG) ? fs.readFileSync(RUNLOG, "utf8").trim().split("\n").filter(Boolean).length : 0
      return jsonResult({ ok: relay.connected, mode: state().mode, tab: managed.tab, ...(managed.pruned ? { cleared_stale_tab: managed.stale } : {}), runs_logged: runs, browsers: relay.extension?.browsers ?? null, nextStep: relay.nextStep ?? null })
    },
  },
  {
    name: "ws_set_mode",
    description: "Switch mode: dry-run (plan only, posts nothing — the default), live (gated actions really run), guide (never acts, explain only), read-only (observe only).",
    inputSchema: { type: "object", properties: { mode: { type: "string", enum: MODES } }, required: ["mode"], additionalProperties: false },
    handler: async (input) => {
      // The input schema's enum is not enforced by the server (only the MCP
      // client validates it), so validate here: an unknown mode used to act
      // exactly like live (verifier-proved bypass).
      if (!MODES.includes(input.mode)) {
        return jsonResult({ ok: false, reason: `unknown mode ${JSON.stringify(input.mode)}; one of ${MODES.join(", ")}` })
      }
      return jsonResult({ ok: true, ...setState({ mode: input.mode }) })
    },
  },
  {
    name: "ws_open",
    description: "Open a URL in the browser through browse (real signed-in Brave/Chrome tabs) and remember it as the managed tab. Navigation in dry-run still opens the tab (opening is not a mutation of the page) but no click/type happens.",
    inputSchema: { type: "object", properties: { url: { type: "string" } }, required: ["url"], additionalProperties: false },
    handler: async (input) => {
      const nav = await browse.navigate({ url: input.url, group: "OpenCode Wingsuit", keepOpen: true })
      if (nav.tab) setState({ tab: nav.tab })
      return jsonResult({ tab: nav.tab, mode: state().mode, raw: nav.raw })
    },
  },
  {
    name: "ws_observe",
    description: "Snapshot the managed tab (compact refs like e12 — prefer these over coordinates). Always allowed, including guide/read-only modes.",
    inputSchema: { type: "object", properties: { tab: actProps.tab, find: { type: "string", description: "Only lines containing this text." }, interactive: { type: "boolean" } }, additionalProperties: false },
    handler: async (input) => {
      const t0 = Date.now()
      const tab = await requireTab(input)
      const args = { tab }
      if (input.find) args.find = input.find
      if (input.interactive) args.interactive = true
      const out = await browseTool("snapshot", args)
      telemetry({ tool: "ws_observe", mode: state().mode, ms: Date.now() - t0 })
      return jsonResult({ tab, mode: state().mode, snapshot: out.raw ?? out })
    },
  },
  {
    name: "ws_act",
    description: "Gate then run ONE browser action (click/fill/type/press/select/scroll/drag/hover). In dry-run it only reports what would run. Send/delete/pay/credential targets and multiline text return needs_confirmation — ask the user, then re-call with confirm:true. Pass label (the snapshot line's visible text) so the gate can classify.",
    inputSchema: { type: "object", properties: actProps, required: ["action"], additionalProperties: false },
    handler: async (input) => jsonResult(await act(input)),
  },
  {
    name: "ws_run",
    description: "Freefall-style plan: several ws_act steps in order. In dry-run returns the full classified plan and posts nothing; in live stops at the first deny/confirm so nothing slips through mid-plan.",
    inputSchema: { type: "object", properties: { tab: actProps.tab, steps: { type: "array", items: { type: "object", properties: actProps, required: ["action"] } } }, required: ["steps"], additionalProperties: false },
    handler: async (input) => {
      const results = []
      for (const step of input.steps) {
        const r = await act({ ...step, tab: input.tab ?? step.tab })
        results.push(r)
        if (!r.ok) break
      }
      return jsonResult({ ok: results.every((r) => r.ok), mode: state().mode, steps: results })
    },
  },
  {
    name: "ws_instant",
    description: "Freefall instant grammar: 'scroll down 2', 'next tab', 'zoom in', 'press Control+L', 'type hello', 'open example.com', 'again'. Matched phrases run through the same gate+mode; unmatched phrases return matched:false (do it with ws_act/ws_observe instead).",
    inputSchema: { type: "object", properties: { tab: actProps.tab, phrase: { type: "string" } }, required: ["phrase"], additionalProperties: false },
    handler: async (input) => {
      const s = state()
      const intent = matchInstant(input.phrase, { lastScroll: s.lastScroll })
      if (!intent) return jsonResult({ matched: false, phrase: input.phrase })
      if (intent.kind === "open") {
        if (s.mode === "guide" || s.mode === "read-only") return jsonResult({ matched: true, ok: false, refused: true, mode: s.mode, reason: "guide/read-only never navigates" })
        const nav = await browse.navigate({ url: intent.url, group: "OpenCode Wingsuit", keepOpen: true })
        if (nav.tab) setState({ tab: nav.tab })
        telemetry({ tool: "ws_instant", kind: "open", mode: s.mode, ms: 0 })
        return jsonResult({ matched: true, ok: true, intent, tab: nav.tab })
      }
      if (intent.kind === "scroll" || intent.kind === "repeat") {
        return jsonResult({ matched: true, ...(await act({ action: "scroll", deltaY: intent.deltaY, tab: input.tab })) })
      }
      if (intent.kind === "press") return jsonResult({ matched: true, ...(await act({ action: "press", key: intent.key, tab: input.tab })) })
      if (intent.kind === "type") return jsonResult({ matched: true, ...(await act({ action: "type", text: intent.text, tab: input.tab })) })
      return jsonResult({ matched: false, phrase: input.phrase })
    },
  },
  {
    name: "ws_replay",
    description: "Timing/verdict table from the local JSONL run log (Freefall's six-clocks, lite): newest entries first.",
    inputSchema: { type: "object", properties: { limit: { type: "integer", minimum: 1, maximum: 200 } }, additionalProperties: false },
    handler: async (input) => {
      const limit = input.limit ?? 30
      if (!fs.existsSync(RUNLOG)) return jsonResult({ runs: [], note: "no runs logged yet" })
      const lines = fs.readFileSync(RUNLOG, "utf8").trim().split("\n").filter(Boolean).slice(-limit).reverse()
      return jsonResult({ runs: lines.map((l) => { try { return JSON.parse(l) } catch { return { raw: l } } }) })
    },
  },
  {
    name: "ws_stop",
    description: "Killswitch analogue (Freefall: Esc twice): immediately drop back to dry-run. Nothing is posted until you ws_set_mode live again.",
    inputSchema: { type: "object", properties: {}, additionalProperties: false },
    handler: async () => {
      telemetry({ tool: "ws_stop", mode: "dry-run", ms: 0 })
      return jsonResult({ ok: true, ...setState({ mode: "dry-run" }) })
    },
  },
  {
    name: "ws_tabs",
    description: "List, open or close browser tabs through browse. list is always allowed (every agent tab and lent tab with its group and options); new and close are mutations and follow the same mode gate as ws_act (dry-run plans, guide/read-only refuse, live runs). new opens a background tab (keepOpen) and makes it the managed tab; close closes tab, several tabs, or a whole group and forgets the managed tab when it was among them.",
    inputSchema: { type: "object", properties: {
      action: { type: "string", enum: ["list", "new", "close"], description: "What to do: list tabs, open a new one, or close tabs." },
      tab: actProps.tab,
      tabs: { type: "array", items: { type: ["number", "string"] }, description: "For close: several tabs by id." },
      group: { type: "string", description: "new: group label. list: only that group. close: every tab opened with that group." },
      url: { type: "string", description: "For new: the URL to open (else about:blank)." },
      id: { type: "string", description: "For new: a chosen tab id like work-mail." },
    }, required: ["action"], additionalProperties: false },
    handler: async (input) => {
      if (input.action === "list") {
        const t0 = Date.now()
        const out = await browse.tabs({ action: "list", ...(input.group ? { group: input.group } : {}) })
        telemetry({ tool: "ws_tabs", action: "list", mode: state().mode, ms: Date.now() - t0 })
        return jsonResult({ ok: true, mode: state().mode, tabs: out?.data?.tabs ?? out?.data ?? out?.raw ?? null })
      }
      if (input.action === "new") {
        const wouldRun = `tabs new${input.url ? ` ${input.url}` : ""}${input.id ? ` id=${input.id}` : ""}${input.group ? ` group=${input.group}` : ""}`
        return jsonResult(await gated("ws_tabs", input, {
          mutating: true,
          wouldRun,
          run: async () => {
            const args = { action: "new", keepOpen: true }
            if (input.url) args.url = input.url
            if (input.id) args.id = input.id
            if (input.group) args.group = input.group
            const out = await browse.tabs(args)
            const tab = out?.tab ?? out?.data?.tab ?? null
            if (tab !== null) setState({ tab })
            return out?.data ?? { tab }
          },
        }))
      }
      if (input.action !== "close") {
        return jsonResult({ ok: false, mode: state().mode, reason: `unknown tabs action: ${input.action}` })
      }
      const needsTab = !input.tabs && !input.group
      const tab = needsTab ? await requireTab(input) : (input.tab ?? state().tab)
      const target = input.group ? `group=${input.group}` : input.tabs ? `tabs=${input.tabs.join(",")}` : `tab=${tab}`
      return jsonResult(await gated("ws_tabs", input, {
        mutating: true,
        tab,
        wouldRun: `tabs close ${target}`,
        run: async () => {
          const args = { action: "close" }
          if (input.group) args.group = input.group
          else if (input.tabs) args.tabs = input.tabs
          else args.tab = tab
          const out = await browse.tabs(args)
          const closed = (out?.data?.closed ?? []).map(String)
          const managed = state().tab
          if (managed !== null && managed !== undefined && closed.includes(String(managed))) setState({ tab: null })
          return out?.data ?? out?.raw ?? null
        },
      }))
    },
  },
  {
    name: "ws_close",
    description: "Close the managed (or given) tab through browse and clear the managed-tab state. Mutation: dry-run plans, guide/read-only refuse, live closes.",
    inputSchema: { type: "object", properties: { tab: actProps.tab }, additionalProperties: false },
    handler: async (input) => {
      const tab = await requireTab(input)
      return jsonResult(await gated("ws_close", input, {
        mutating: true,
        tab,
        wouldRun: `tabs close tab=${tab}`,
        run: async () => {
          const out = await browse.close(tab)
          const managed = state().tab
          if (managed !== null && managed !== undefined && String(managed) === String(tab)) setState({ tab: null })
          return out?.data ?? out?.raw ?? { closed: [tab] }
        },
      }))
    },
  },
  {
    name: "ws_screenshot",
    description: "Capture the managed tab as an image file (viewport by default; fullPage, a snapshot ref, a selector, or labels for numbered interactive elements) and return its path in the state dir plus bytes/width/height. Always allowed. Never returns inline base64.",
    inputSchema: { type: "object", properties: { tab: actProps.tab, fullPage: { type: "boolean" }, ref: { type: "string", description: "Snapshot ref of the element to capture, e.g. e12." }, selector: { type: "string", description: "Selector of the element to capture." }, labels: { type: "boolean", description: "Number visible interactive elements on the image and return the list." } }, additionalProperties: false },
    handler: async (input) => jsonResult(await saveScreenshot(input)),
  },
  {
    name: "ws_wait_for",
    description: "Wait until conditions hold (all of them): text appears (text) or disappears (textGone), the url matches (substring/glob//regex/), a ref/selector reaches state (visible/hidden/attached/detached), or simply sleep. Always allowed. timeout is milliseconds (default 10000).",
    inputSchema: { type: "object", properties: { tab: actProps.tab, text: { type: "string" }, textGone: { type: "string" }, url: { type: "string", description: "Substring, glob (* and **), or /regex/flags." }, selector: { type: "string" }, state: { type: "string", enum: ["visible", "hidden", "attached", "detached"] }, timeout: { type: "integer", minimum: 0, description: "Milliseconds to wait (default 10000)." } }, additionalProperties: false },
    handler: async (input) => {
      const tab = await requireTab(input)
      const args = { tab }
      for (const k of ["text", "textGone", "url", "selector", "state", "timeout"]) if (input[k] !== undefined) args[k] = input[k]
      const timeout = input.timeout ?? 10000
      return jsonResult(await gated("ws_wait_for", input, {
        mutating: false,
        tab,
        run: async () => payload(await browse.waitFor(args, timeout + 20000)),
      }))
    },
  },
  {
    name: "ws_network",
    description: "Capture a tab's network traffic: start (optional urlFilter/resourceTypes/methods/bodies/maxDurationMs), status (counters), stop (every exchange), cancel (discard). status is always allowed; start/stop/cancel follow the mode gate (dry-run plans, guide/read-only refuse, live runs). Exchanges come back already redacted by browse (auth/API-key headers, cookies, secret-named fields).",
    inputSchema: { type: "object", properties: {
      tab: actProps.tab,
      action: { type: "string", enum: ["start", "status", "stop", "cancel"] },
      urlFilter: { type: "string", description: "start: only URLs containing this text." },
      resourceTypes: { type: "array", items: { type: "string" }, description: "start: e.g. [\"XHR\", \"Fetch\", \"Document\"]." },
      methods: { type: "array", items: { type: "string" }, description: "start: e.g. [\"POST\"]." },
      bodies: { type: "boolean", description: "start: capture request/response bodies (browse default true)." },
      maxDurationMs: { type: "integer", minimum: 1, description: "start: end and discard the capture after this long (default 1800000)." },
    }, required: ["action"], additionalProperties: false },
    handler: async (input) => {
      const tab = await requireTab(input)
      const args = { tab, action: input.action }
      for (const k of ["urlFilter", "resourceTypes", "methods", "bodies", "maxDurationMs"]) if (input[k] !== undefined) args[k] = input[k]
      return jsonResult(await gated("ws_network", input, {
        mutating: input.action !== "status",
        tab,
        wouldRun: `network ${input.action}${input.urlFilter ? ` urlFilter=${input.urlFilter}` : ""}${input.resourceTypes ? ` types=${input.resourceTypes.join(",")}` : ""}${input.methods ? ` methods=${input.methods.join(",")}` : ""}`,
        run: async () => payload(await browse.network(args)),
      }))
    },
  },
  {
    name: "ws_console",
    description: "Opt-in capture of a tab's own console messages and uncaught errors: start, read (errorsOnly/filter/limit), stop. read is always allowed; start/stop follow the mode gate (dry-run plans, guide/read-only refuse, live runs). Pages can detect the runtime console stream, so stop it when done.",
    inputSchema: { type: "object", properties: {
      tab: actProps.tab,
      action: { type: "string", enum: ["start", "read", "stop"] },
      errorsOnly: { type: "boolean", description: "read: only console.error/assert and uncaught errors." },
      filter: { type: "string", description: "read: only entries whose text contains this (case-insensitive)." },
      limit: { type: "integer", minimum: 1, description: "read: newest entries to return (default 200)." },
    }, required: ["action"], additionalProperties: false },
    handler: async (input) => {
      const tab = await requireTab(input)
      const args = { tab, action: input.action }
      for (const k of ["errorsOnly", "filter", "limit"]) if (input[k] !== undefined) args[k] = input[k]
      return jsonResult(await gated("ws_console", input, {
        mutating: input.action !== "read",
        tab,
        wouldRun: `console ${input.action}${input.filter ? ` filter=${input.filter}` : ""}`,
        run: async () => payload(await browse.consoleCapture(args)),
      }))
    },
  },
  {
    name: "ws_handoff",
    description: "Ask the user to do something only a person can do in the tab (sign in, 2FA, payment confirmation, a captcha you couldn't clear) and wait for them. Mutation-gated: dry-run plans, guide/read-only refuse, live shows the card and waits up to timeoutSeconds (default 600) for continued/timeout/closed/cancelled. Re-read the page afterwards.",
    inputSchema: { type: "object", properties: { tab: actProps.tab, message: { type: "string", description: "What the user should do, in one or two plain sentences." }, timeoutSeconds: { type: "integer", minimum: 1, description: "How long to wait (default 600)." } }, required: ["message"], additionalProperties: false },
    handler: async (input) => {
      const tab = await requireTab(input)
      return jsonResult(await gated("ws_handoff", input, {
        mutating: true,
        tab,
        wouldRun: `handoff tab=${tab}: ${String(input.message).slice(0, 120)}`,
        run: async () => await browse.handoff({ tab, message: input.message, timeoutSeconds: input.timeoutSeconds }),
      }))
    },
  },
  {
    name: "ws_dialog",
    description: "Inspect or answer a JavaScript alert/confirm/prompt: status (always allowed), accept (promptText answers a prompt) or dismiss (mode-gated: dry-run never answers, guide/read-only refuse, live answers). While a dialog is open the page is paused and other tools fail with its message.",
    inputSchema: { type: "object", properties: { tab: actProps.tab, action: { type: "string", enum: ["status", "accept", "dismiss"] }, promptText: { type: "string", description: "For accept on a prompt() dialog." } }, required: ["action"], additionalProperties: false },
    handler: async (input) => {
      const tab = await requireTab(input)
      const args = { tab, action: input.action }
      if (input.promptText !== undefined && input.action === "accept") args.promptText = input.promptText
      return jsonResult(await gated("ws_dialog", input, {
        mutating: input.action !== "status",
        tab,
        wouldRun: `dialog ${input.action}${input.promptText !== undefined && input.action === "accept" ? ` promptText=${JSON.stringify(String(input.promptText).slice(0, 80))}` : ""}`,
        run: async () => payload(await browse.dialog(args)),
      }))
    },
  },
  {
    name: "ws_desktop_status",
    description: "Freefall Windows brain (desktop) bridge state: enabled when the fork venv python exists, current server (Node) mode, brain note, and the brain's tool list. The local brain path is dry-run/simulated only until T1 — this never claims live injection works. Disabled returns {ok:false, reason} — never an exception.",
    inputSchema: { type: "object", properties: {}, additionalProperties: false },
    handler: async () => {
      const desk = await getDesktop()
      if (!desk.ok) return jsonResult({ ok: false, enabled: desk.enabled ?? false, mode: state().mode, brain: BRAIN_LOCAL_NOTE, reason: desk.reason })
      try {
        const st = await desk.client.status()
        const brainTools = Array.isArray(st?.tools) ? st.tools : []
        return jsonResult({ ok: st?.ok !== false, enabled: true, mode: state().mode, brain: BRAIN_LOCAL_NOTE, brain_tools: brainTools, ...(st?.ok === false ? { reason: st.reason ?? "desktop brain status not ok" } : {}) })
      } catch (err) {
        return jsonResult({ ok: false, enabled: true, mode: state().mode, brain: BRAIN_LOCAL_NOTE, reason: `desktop brain status failed: ${err.message}` })
      }
    },
  },
  {
    name: "ws_desktop_observe",
    description: "Observe the Windows desktop through the Freefall brain (freefall_observe). The JPEG frame is saved to ~/.config/opencode/state/google-bridge/wingsuit-desktop/frame-<seq>.jpg and only its path is returned — never inline base64. Returns width/height (frame pixels), local and backend when the brain provides them (T2). Always allowed, including guide/read-only modes.",
    inputSchema: { type: "object", properties: {}, additionalProperties: false },
    handler: async () => jsonResult(await desktopObserve()),
  },
  {
    name: "ws_desktop_act",
    description: "Gate then run desktop command lines (e.g. 'type \"hello\"', 'press Control+L', 'click \"Delete\"') through the Freefall brain. Coordinates in click/move/scroll lines are frame pixels of the frame returned by ws_desktop_observe — bounded by that frame's width/height when the brain provides them, NOT physical screen pixels. Lines are classified first; in dry-run (default) it only reports would_run and makes NO brain call. Guide/read-only refuse, deny blocks, confirm asks (re-call with confirm:true), live+allow runs freefall_act. Honest-until-T1: the local brain path simulates only, so simulated/error results come back {ok:false, blocked:true, reason} — never claimed as executed. Pass label (visible target text) so the gate can classify. With confirm:true the 0-based indices of lines classified confirm are forwarded to the brain as confirmed (T1); expected_seq (frame seq from ws_desktop_observe) refuses the batch brain-side when the frame went stale. In dry-run neither reaches the brain.",
    inputSchema: { type: "object", properties: { lines: { type: "array", items: { type: "string" }, description: "Desktop command lines, e.g. type \"hello\", press Control+L, click \"Save\"." }, label: { type: "string", description: "Visible label of the target; the gate reads this for irreversible/credential targets." }, confirm: { type: "boolean", description: "Set true only after the user said yes to a confirm verdict." }, expected_seq: { type: "integer", description: "Frame seq from ws_desktop_observe; the brain refuses when its newest frame seq differs. Omit to skip the check." } }, required: ["lines"], additionalProperties: false },
    handler: async (input) => jsonResult(await desktopAct(input)),
  },
  {
    name: "ws_desktop_task",
    description: "Start a desktop task through the Freefall brain (freefall_run_task). In dry-run (default) returns {dry_run:true, would_run_task} and makes NO brain call; guide/read-only refuse; live passes {text, mode?} to the brain. Honest-until-T1: simulated/error brain results come back blocked, never claimed as running live. mode is the brain-side task mode (dry-run/background/drive/guide), separate from ws_set_mode.",
    inputSchema: { type: "object", properties: { text: { type: "string" }, mode: { type: "string", description: "Brain task mode pass-through: dry-run, background, drive, or guide. Omit for the brain default." } }, required: ["text"], additionalProperties: false },
    handler: async (input) => {
      const t0 = Date.now()
      const s = state()
      const text = String(input.text ?? "")
      if (!text.trim()) {
        telemetry({ tool: "ws_desktop_task", mode: s.mode, verdict: "invalid", ms: Date.now() - t0 })
        return jsonResult({ ok: false, mode: s.mode, reason: "text is required" })
      }
      const gate = modeAllowsAction(s.mode, { mutating: true })
      if (!gate.allowed) {
        telemetry({ tool: "ws_desktop_task", mode: s.mode, verdict: "refused-mode", ms: Date.now() - t0 })
        return jsonResult({ ok: false, refused: true, mode: s.mode, reason: gate.reason, hint: "ws_desktop_observe is still available. Use ws_set_mode to change mode." })
      }
      if (s.mode === "dry-run") {
        telemetry({ tool: "ws_desktop_task", mode: s.mode, verdict: "dry-run", dry_run: true, text_length: text.length, ms: Date.now() - t0 })
        return jsonResult({ ok: true, dry_run: true, would_run_task: text, mode: s.mode })
      }
      const desk = await getDesktop()
      if (!desk.ok) {
        telemetry({ tool: "ws_desktop_task", mode: s.mode, verdict: "unavailable", reason: desk.reason, ms: Date.now() - t0 })
        return jsonResult({ ok: false, enabled: false, mode: s.mode, reason: desk.reason })
      }
      const args = { text }
      if (input.mode !== undefined) args.mode = input.mode
      try {
        const rawResult = await desk.client.callTool("freefall_run_task", args)
        const result = unwrapBrainResult(rawResult)
        if (brainLooksSimulated(result) || brainLooksSimulated(rawResult)) {
          telemetry({ tool: "ws_desktop_task", mode: s.mode, verdict: "blocked-simulated", reason: BRAIN_SIMULATED_REASON, text_length: text.length, ms: Date.now() - t0 })
          return jsonResult({ ok: false, blocked: true, mode: s.mode, reason: BRAIN_SIMULATED_REASON, raw: result })
        }
        telemetry({ tool: "ws_desktop_task", mode: s.mode, text_length: text.length, ms: Date.now() - t0 })
        return jsonResult({ ok: true, mode: s.mode, result })
      } catch (err) {
        if (isModeUnavailable(err)) {
          telemetry({ tool: "ws_desktop_task", mode: s.mode, verdict: "blocked-mode-unavailable", reason: err.message, text_length: text.length, ms: Date.now() - t0 })
          return jsonResult({ ok: false, blocked: true, mode: s.mode, reason: BRAIN_SIMULATED_REASON, raw: err.message })
        }
        telemetry({ tool: "ws_desktop_task", mode: s.mode, verdict: "error", reason: err.message, ms: Date.now() - t0 })
        return jsonResult({ ok: false, mode: s.mode, reason: `desktop brain call failed: ${err.message}` })
      }
    },
  },
  {
    name: "ws_desktop_stop",
    description: "Desktop killswitch: best-effort freefall_stop on the brain, then drop this server back to dry-run. The local mode reset happens even when the bridge is unavailable.",
    inputSchema: { type: "object", properties: {}, additionalProperties: false },
    handler: async () => {
      const t0 = Date.now()
      setState({ mode: "dry-run" })
      let brainStopped = false
      let reason = null
      const desk = await getDesktop()
      if (!desk.ok) reason = desk.reason
      else {
        try { await desk.client.callTool("freefall_stop", {}); brainStopped = true }
        catch (err) { reason = `desktop brain stop failed (local mode already dry-run): ${err.message}` }
      }
      telemetry({ tool: "ws_desktop_stop", mode: "dry-run", brain_stopped: brainStopped, ms: Date.now() - t0 })
      return jsonResult({ ok: true, mode: "dry-run", brain_stopped: brainStopped, ...(reason ? { reason } : {}) })
    },
  },
]

startMcpServer({
  name: "wingsuit-browse",
  version: "0.1.0",
  instructions:
    "Freefall's safety layer over the browse browser tools, for OpenCode host models (DeepSeek / Muse Ember / any). Default mode is dry-run: ws_act/ws_run report what WOULD run and post nothing. Use ws_status, ws_open, ws_observe (snapshot refs — never guess coordinates), then ws_act with the target's visible label so the gate can catch send/delete/pay/credential actions and ask first. ws_set_mode live to actually act; ws_stop returns to dry-run. ws_instant handles scroll/next-tab/zoom/press/type/open phrases with no planner round-trip. Prefer ref over selector over coordinates. Browser surface: ws_tabs (list/new/close), ws_close, ws_screenshot (file path + size, never inline base64), ws_wait_for, ws_network, ws_console, ws_handoff and ws_dialog. Observing (tabs list, screenshot, wait, network status, console read, dialog status) is always allowed; mutating ones follow the same mode+gate as ws_act and dry-run plans them without running. The managed tab is pruned automatically when it no longer exists; ws_status says so and ws_open keeps it open. Desktop: ws_desktop_status/ws_desktop_observe/ws_desktop_act/ws_desktop_task/ws_desktop_stop drive the Freefall brain on this Windows desktop through the same mode+gate (dry-run default, frames saved to files never inlined).",
  tools,
})
