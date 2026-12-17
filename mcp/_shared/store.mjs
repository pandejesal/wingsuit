// Tiny persistent JSON store for MCP server settings and browser tab ids.
import fs from "node:fs"
import path from "node:path"
import os from "node:os"

const ROOT = path.join(os.homedir(), ".config", "opencode", "state", "google-bridge")

function file(name) {
  return path.join(ROOT, `${name}.json`)
}

export function load(name, defaults = {}) {
  try {
    const raw = fs.readFileSync(file(name), "utf8")
    return { ...defaults, ...JSON.parse(raw) }
  } catch {
    return { ...defaults }
  }
}

export function save(name, data) {
  fs.mkdirSync(ROOT, { recursive: true })
  const target = file(name)
  const tmp = `${target}.tmp`
  fs.writeFileSync(tmp, JSON.stringify(data, null, 2), "utf8")
  fs.renameSync(tmp, target)
  return data
}
