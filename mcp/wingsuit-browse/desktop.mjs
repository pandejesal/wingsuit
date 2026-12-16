// Desktop bridge (WINDOWS-FORK-SPEC C4): talks to the wingsuit brain
// (`python -m freefall.cli mcp`, stdio JSON-RPC / MCP) from Node, using
// Node built-ins only. The brain runs its own safety gate; classifyDesktopLines
// additionally runs every act line through gate.mjs BEFORE any brain call, so
// a deny/confirm here never reaches live input (dry-run stays the default in
// server.mjs — this module never decides modes).
//
// Bridge-fix hardening (server audit B2/B3/W1-W5):
// - Single-flight queue: callTool()/status() are serialized, so replies can
//   never be matched to the wrong request and a slow brain cannot desync us.
// - Per-call timeout kills the brain child and the NEXT call respawns it, so
//   a late reply from a timed-out call can never resolve a later call.
// - Spawn env pins FREEFALL_PORT to a value with no endpoint file
//   (~/.freefall/control-<port>.json|.sock), making the bridge local-only
//   v1: the brain's Bridge misses the endpoint and uses its own local
//   Session instead of silently routing to a `serve` brain. Override the
//   pinned value with FREEFALL_DESKTOP_PORT (integer 0-65535) only when you
//   deliberately want that endpoint lookup. Stdout lines accumulate
//   unbounded; stderr tail rides along in error messages.
import { spawn as defaultSpawn } from "node:child_process"
import fs from "node:fs"
import os from "node:os"
import path from "node:path"
import { classify } from "./gate.mjs"

const DEFAULT_PYTHON = "C:\\Users\\DELL\\wingsuit\\.venv\\Scripts\\python.exe"
const DEFAULT_CWD = "C:\\Users\\DELL\\wingsuit"
const PROTOCOL_VERSION = "2025-11-25"
const CALL_TIMEOUT_MS = 120000

function resolvePython(python, env) {
  if (python) return python
  const override = String(env?.FREEFALL_WIN_PYTHON ?? "").trim()
  return override || DEFAULT_PYTHON
}

function endpointFileExists(port) {
  try {
    const dir = path.join(os.homedir(), ".freefall")
    return (
      fs.existsSync(path.join(dir, `control-${port}.json`)) ||
      fs.existsSync(path.join(dir, `control-${port}.sock`))
    )
  } catch {
    return false
  }
}

// Pinned FREEFALL_PORT for spawned brains (local-only v1, audit B3): the
// brain looks up ~/.freefall/control-<port>.json (Windows) / .sock (POSIX)
// and silently routes to a `serve` brain when that file exists. Port 0 has
// no such endpoint file in practice (a serve brain binds a real port), so
// the brain falls back to its local Session. FREEFALL_DESKTOP_PORT (integer
// 0-65535) overrides the pin when the caller deliberately wants a specific
// endpoint lookup; invalid overrides fall back to the no-endpoint default.
function resolvePinnedPort(env = process.env) {
  const override = String(env?.FREEFALL_DESKTOP_PORT ?? "").trim()
  if (/^\d+$/.test(override)) {
    const n = Number(override)
    if (n >= 0 && n <= 65535) return String(n)
  }
  if (!endpointFileExists(0)) return "0"
  for (let p = 18765; p <= 18785; p++) {
    if (!endpointFileExists(p)) return String(p)
  }
  return "0"
}

function resolveTimeoutMs(timeoutMs, callTimeoutMs) {
  for (const candidate of [timeoutMs, callTimeoutMs]) {
    if (Number.isFinite(candidate) && candidate > 0) return candidate
  }
  return CALL_TIMEOUT_MS
}

function isChildDead(proc) {
  return !proc || proc.exitCode != null || proc.signalCode != null
}

/**
 * True when the fork venv python exists. `FREEFALL_WIN_PYTHON` in env
 * overrides the default venv interpreter path.
 */
export function desktopEnabled(env = process.env) {
  try {
    return fs.statSync(resolvePython(undefined, env)).isFile()
  } catch {
    return false
  }
}

/**
 * Lazy stdio MCP client for the freefall brain. Spawns
 * [python, "-m", "freefall.cli", "mcp"] on first use, sends `initialize`
 * (protocolVersion followed by `notifications/initialized`), then serves
 * `tools/call` / `tools/list`. 120 s per-call timeout by default; errors
 * carry the brain's message text (or a stderr tail) so failures read clearly.
 *
 * Extensions beyond SPEC C4 (for the required fake-child tests; defaults
 * preserve C4 behavior):
 * - `{spawnImpl}`: spawn function with child_process.spawn's signature,
 *   defaulting to node:child_process spawn. Tests inject a fake child.
 * - `{timeoutMs}` (alias `{callTimeoutMs}`): per-call timeout override.
 *   On timeout the brain child is killed and detached, the timed-out call
 *   rejects, and the next call respawns a fresh child (no desync).
 * All operations (callTool and status alike) run through one single-flight
 * queue, so at most one JSON-RPC request is ever in flight.
 */
export function createDesktopClient({ python, cwd = DEFAULT_CWD, spawnImpl = defaultSpawn, timeoutMs, callTimeoutMs } = {}) {
  const effectiveTimeoutMs = resolveTimeoutMs(timeoutMs, callTimeoutMs)
  let child = null
  let started = null
  let nextId = 1
  let buffer = ""
  let stderrTail = ""
  let generation = 0
  let epoch = 0
  let queueTail = Promise.resolve()
  const pending = new Map()

  function stderrHint() {
    const tail = stderrTail.trim().slice(-400)
    return tail ? `; stderr: ${tail}` : ""
  }

  function failAll(error) {
    for (const entry of pending.values()) {
      clearTimeout(entry.timer)
      entry.reject(error)
    }
    pending.clear()
  }

  // Single-flight queue: tasks run one at a time in enqueue order; a
  // rejected task never blocks the tasks behind it.
  function enqueue(task) {
    const run = queueTail.then(() => task())
    queueTail = run.then(() => undefined, () => undefined)
    return run
  }

  function closedError() {
    return new Error("freefall brain client closed")
  }

  // Detach + kill the current child (timeout path). Bumping `generation`
  // first makes every handler captured by the old child stale, so its late
  // stdout/exit can never resolve or fail a later call. `started` is
  // cleared synchronously, so the next queued call respawns fresh.
  function killAndReset(proc) {
    generation++
    if (!proc || child === proc) child = null
    started = null
    buffer = ""
    try { proc?.stdin?.end?.() } catch { /* already gone */ }
    try { proc?.kill?.() } catch { /* already gone */ }
  }

  function onStdout(chunk) {
    // Accumulate without any size cap: a reply line may arrive in many
    // chunks (or one huge one) and is only parsed once its newline lands.
    buffer += typeof chunk === "string" ? chunk : chunk.toString("utf8")
    let index
    while ((index = buffer.indexOf("\n")) !== -1) {
      const line = buffer.slice(0, index).trim()
      buffer = buffer.slice(index + 1)
      if (!line) continue
      let message
      try {
        message = JSON.parse(line)
      } catch {
        continue // tolerate non-JSON noise on the brain's stdout
      }
      const entry = pending.get(message.id)
      if (!entry) continue // notification or reply to an already-timed-out call
      pending.delete(message.id)
      clearTimeout(entry.timer)
      if (message.error) {
        const detail = message.error.message || JSON.stringify(message.error)
        entry.reject(new Error(`freefall brain ${entry.method} failed: ${detail}${stderrHint()}`))
      } else {
        entry.resolve(message.result)
      }
    }
  }

  function request(method, params) {
    return new Promise((resolve, reject) => {
      const proc = child
      if (isChildDead(proc)) {
        reject(new Error(`freefall brain is not running (cannot send ${method})`))
        return
      }
      const id = nextId++
      const timer = setTimeout(() => {
        pending.delete(id)
        const hint = stderrHint()
        killAndReset(proc)
        reject(new Error(
          `freefall brain ${method} timed out after ${effectiveTimeoutMs / 1000}s; ` +
          `killed brain child so the next call respawns (no desync)${hint}`,
        ))
      }, effectiveTimeoutMs)
      pending.set(id, { resolve, reject, timer, method })
      try {
        proc.stdin.write(JSON.stringify({ jsonrpc: "2.0", id, method, params }) + "\n", (err) => {
          if (err) {
            pending.delete(id)
            clearTimeout(timer)
            reject(new Error(`failed to write ${method} to the freefall brain: ${err.message}`))
          }
        })
      } catch (err) {
        pending.delete(id)
        clearTimeout(timer)
        reject(new Error(`failed to write ${method} to the freefall brain: ${err.message}`))
      }
    })
  }

  function notify(method, params) {
    try {
      child?.stdin?.write(JSON.stringify({ jsonrpc: "2.0", method, params }) + "\n")
    } catch { /* the next request surfaces a dead brain */ }
  }

  function ensureStarted() {
    if (started) return started
    if (child && !isChildDead(child)) {
      // A live child with no startup promise is stale by definition
      // (timeout/close/exit clear both together); replace it.
      const stale = child
      generation++
      child = null
      try { stale.kill?.() } catch { /* replacing a stale brain */ }
    }
    const gen = ++generation
    const py = resolvePython(python, process.env)
    let myStarted
    myStarted = (async () => {
      buffer = ""
      stderrTail = ""
      let proc
      try {
        proc = spawnImpl(py, ["-m", "freefall.cli", "mcp"], {
          cwd,
          env: { ...process.env, FREEFALL_PORT: resolvePinnedPort(process.env) },
          stdio: ["pipe", "pipe", "pipe"],
          windowsHide: true,
        })
      } catch (err) {
        if (gen === generation) child = null
        throw new Error(`freefall brain failed to start (${py}): ${err.message}`)
      }
      if (gen !== generation) {
        // Superseded (closed/killed) before spawn returned: don't leak it.
        try { proc?.kill?.() } catch { /* already gone */ }
        throw closedError()
      }
      child = proc
      try { proc.stdout?.setEncoding?.("utf8") } catch { /* fake-child tolerance */ }
      proc.stdout?.on?.("data", (chunk) => {
        if (gen !== generation) return // stale child from a killed generation
        onStdout(chunk)
      })
      try { proc.stderr?.setEncoding?.("utf8") } catch { /* fake-child tolerance */ }
      proc.stderr?.on?.("data", (chunk) => {
        if (gen !== generation) return
        stderrTail = (stderrTail + (typeof chunk === "string" ? chunk : chunk.toString("utf8"))).slice(-4000)
      })
      proc.on?.("error", (err) => {
        if (gen !== generation) return
        if (child === proc) child = null
        if (started === myStarted) started = null
        failAll(new Error(`freefall brain failed to start (${py}): ${err.message}${stderrHint()}`))
      })
      proc.on?.("exit", (code, signal) => {
        if (gen !== generation) return
        if (child === proc) child = null
        if (started === myStarted) started = null
        if (pending.size) {
          const how = signal ? `signal ${signal}` : `code ${code}`
          failAll(new Error(`freefall brain exited (${how}) before replying${stderrHint()}`))
        }
      })
      await request("initialize", {
        protocolVersion: PROTOCOL_VERSION,
        capabilities: {},
        clientInfo: { name: "wingsuit-browse-desktop", version: "0.1.0" },
      })
      if (gen !== generation) throw closedError()
      notify("notifications/initialized", {})
    })()
    started = myStarted
    myStarted.catch(() => { if (started === myStarted) started = null })
    return myStarted
  }

  function callTool(name, args = {}) {
    const myEpoch = epoch
    return enqueue(async () => {
      if (myEpoch !== epoch) throw closedError()
      await ensureStarted()
      if (myEpoch !== epoch) throw closedError()
      const result = await request("tools/call", { name, arguments: args ?? {} })
      if (result?.isError) {
        const text = (result.content ?? [])
          .filter((c) => c.type === "text")
          .map((c) => c.text)
          .join("\n")
          .trim()
        throw new Error(`freefall tool ${name} error: ${text || JSON.stringify(result)}${stderrHint()}`)
      }
      return result
    })
  }

  function status() {
    const myEpoch = epoch
    return enqueue(async () => {
      try {
        if (myEpoch !== epoch) throw closedError()
        await ensureStarted()
        if (myEpoch !== epoch) throw closedError()
        const result = await request("tools/list", {})
        const tools = Array.isArray(result?.tools) ? result.tools.map((t) => t.name).filter(Boolean) : []
        return { ok: true, tools }
      } catch (err) {
        return { ok: false, tools: [], reason: err?.message || String(err) }
      }
    })
  }

  async function close() {
    epoch++
    const proc = child
    generation++
    child = null
    started = null
    buffer = ""
    failAll(closedError())
    if (isChildDead(proc)) return
    // Register the exit listener BEFORE killing so a synchronous exit
    // (real or fake child) cannot be missed.
    const exited = new Promise((resolve) => {
      try { proc.once("exit", resolve) } catch { queueMicrotask(resolve) }
    })
    try { proc.stdin?.end?.() } catch { /* already gone */ }
    try { proc.kill() } catch { /* already gone */ }
    const grace = new Promise((resolve) => setTimeout(resolve, 3000))
    if (await Promise.race([exited.then(() => true), grace.then(() => false)])) return
    try { proc.kill("SIGKILL") } catch { /* already gone */ }
    await Promise.race([exited, new Promise((resolve) => setTimeout(resolve, 2000))])
  }

  return { callTool, close, status }
}

const VERDICT_RANK = { allow: 0, confirm: 1, deny: 2 }

// Unescape a double-quoted act-line string starting at raw[0] === '"':
// \" -> ", \\n -> newline (so the gate's multiline rule fires), \\ -> \.
function unquote(raw) {
  let out = ""
  for (let i = 1; i < raw.length; i++) {
    const ch = raw[i]
    if (ch === "\\" && i + 1 < raw.length) {
      const next = raw[++i]
      if (next === "n") out += "\n"
      else if (next === "r") out += "\r"
      else if (next === "t") out += "\t"
      else out += next
    } else if (ch === '"') {
      break
    } else {
      out += ch
    }
  }
  return out
}

function quotedAfter(text) {
  const quote = text.indexOf('"')
  return quote === -1 ? null : unquote(text.slice(quote))
}

// Canonical chord for the gate: drop whitespace around "+" and title-case
// each key, so `press shift + delete` becomes `Shift+Delete` and hits the
// gate's Shift+Delete confirm rule instead of slipping through as allow.
function normalizeChord(rest) {
  return String(rest ?? "")
    .split("+")
    .map((part) => part.trim())
    .filter(Boolean)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1).toLowerCase())
    .join("+")
}

// Canonical Freefall verbs (commands.py VERBS + element/show verbs). A
// non-blank line whose verb is not in this set is "unknown" to the gate:
// classifyDesktopLines confirms it rather than allowing by default.
const KNOWN_DESKTOP_VERBS = new Set([
  "move", "click", "double", "drag", "scroll", "type", "press", "hold", "release",
  "wait", "inspect", "say", "done", "task", "note", "point", "focus", "open", "ink",
  "circle", "arrow", "highlight", "clear", "el_press", "el_type", "el_focus",
  "el_point", "point_at",
])

function parseDesktopLine(rawLine, label) {
  const line = String(rawLine ?? "").trim()
  const match = line.match(/^(\S+)\s*([\s\S]*)$/)
  const verb = (match?.[1] ?? "").toLowerCase()
  const rest = (match?.[2] ?? "").trim()
  if (verb === "type" || verb === "el_type") {
    return { action: "type", text: quotedAfter(rest) ?? rest }
  }
  if (verb === "press" || verb === "el_press") {
    return { action: "press", key: normalizeChord(rest) }
  }
  if (verb === "click" || verb === "double") {
    return { action: "click", label: quotedAfter(rest) ?? label }
  }
  return { action: verb || "unknown", label }
}

/**
 * Classify freefall act lines (e.g. `type "..."`, `press Shift+Delete`,
 * `click 120 240`) with gate.mjs `classify`. Worst verdict wins
 * (deny > confirm > allow); the overall reason is the worst line's.
 */
export function classifyDesktopLines(lines, { label } = {}) {
  const list = Array.isArray(lines) ? lines : []
  const perLine = list.map((line) => {
    const action = parseDesktopLine(line, label)
    let { verdict, reason } = classify(action)
    // Unknown verbs confirm (never default-allow a line the gate does not
    // understand); blank lines stay allow (they are no-ops).
    if (verdict === "allow" && String(line ?? "").trim() && !KNOWN_DESKTOP_VERBS.has(action.action)) {
      verdict = "confirm"
      reason = `unknown verb "${action.action}" needs confirmation`
    }
    return { line: String(line ?? ""), action: action.action, verdict, reason }
  })
  let worst = { verdict: "allow", reason: "" }
  for (const entry of perLine) {
    if (VERDICT_RANK[entry.verdict] > VERDICT_RANK[worst.verdict]) worst = entry
  }
  return { verdict: worst.verdict, reason: worst.reason, perLine }
}
