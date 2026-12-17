// Thin wrapper around the installed `browse` CLI. The two browser-backed MCP
// servers use the user's real, already-signed-in Chrome-family browser via the
// browse extension; this module never handles credentials itself.
import { execFile } from "node:child_process"
import { promisify } from "node:util"
import os from "node:os"
import path from "node:path"

const run = promisify(execFile)
export const BROWSE_BIN =
  process.env.BROWSE_BIN || path.join(os.homedir(), ".local", "bin", "browse.exe")
export const TAB_GROUP = "OpenCode Google Bridge"

function parse(stdout, stderr = "") {
  const match = stdout.match(/^tab:\s*(\S+)/m)
  let body = stdout
    .replace(/^tab:\s*\S+\s*/m, "")
    .split(/\r?\n/)
    .filter((line) => !/^Page:/.test(line))
    .join("\n")
    .trim()
  let data = null
  try {
    data = JSON.parse(body)
  } catch {
    // Some tools print plain text; keep it in `raw`.
  }
  return { tab: match ? match[1] : data?.tab ?? null, data, raw: body, stderr }
}

async function call(args, timeoutMs = 120000) {
  const { stdout, stderr } = await run(BROWSE_BIN, args, {
    maxBuffer: 64 * 1024 * 1024,
    timeout: timeoutMs + 15000,
    windowsHide: true,
  })
  return parse(stdout, stderr)
}

export async function status() {
  try {
    const parsed = await call(["status", "--json"], 30000)
    return { ok: true, ...(parsed.data || {}), raw: parsed.raw }
  } catch (error) {
    return { ok: false, error: String(error?.message || error) }
  }
}

export async function navigate({ url, group = TAB_GROUP, keepOpen = true, waitUntil = "settle" }) {
  const args = ["navigate", url, `--group=${group}`]
  if (keepOpen) args.push("--keepOpen")
  args.push(`--waitUntil=${waitUntil}`)
  return await call(args, 60000)
}

// Run a Playwright-style browse script in a specific tab. `code` is an async
// function body; return a JSON-serializable value to get it back.
export async function execute({ code, tab, timeoutMs = 180000 }) {
  const args = ["execute", code]
  if (tab) args.push(`--tab=${tab}`)
  args.push(`--timeoutMs=${timeoutMs}`)
  try {
    return { ok: true, ...(await call(args, timeoutMs + 20000)) }
  } catch (error) {
    return {
      ok: false,
      error: String(error?.message || error),
      stdout: error?.stdout || "",
      stderr: error?.stderr || "",
    }
  }
}

export async function snapshot(tab) {
  return await call(["snapshot", `--tab=${tab}`], 60000)
}

export async function close(tab) {
  if (!tab) return { ok: true }
  return await call(["tabs", "close", `--tab=${tab}`], 30000)
}

export async function handoff({ tab, message, timeoutMs = 300000 }) {
  const timeoutSeconds = Math.max(10, Math.ceil(timeoutMs / 1000))
  const payload = JSON.stringify({ message, tab, timeoutSeconds })
  try {
    return { ok: true, ...(await call(["handoff", "--json", payload], timeoutSeconds * 1000 + 20000)) }
  } catch (error) {
    return { ok: false, error: String(error?.message || error) }
  }
}
