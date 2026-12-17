# Wingsuit

A computer-use stack for Windows: an open-source desktop agent brain plus a
browser/desktop MCP server that lets any OpenCode model fly it.

Wingsuit is a fork of [Freefall](https://github.com/walidboulanouar/freefall)
(MIT, the open-source alternative to OpenAI Skydive) hardened for Windows,
combined with a safety-gated MCP layer over OpenCode's `browse` browser tools.
Freefall falls; Wingsuit flies it.

## What is in here

```
src/freefall/          the brain (planner loop, safety gate, capture, UIA, server, MCP)
app/                   macOS client (upstream; not built on Windows)
clients/               Rust clients for Windows/Linux (upstream; needs a cargo toolchain)
mcp/wingsuit-browse/   the hybrid MCP server: ws_* browser tools + ws_desktop_* bridge
scripts/               install.ps1, run-brain.ps1, demo.ps1 (PowerShell 5.1)
tests/                 the brain test suite (998 tests green on Windows)
WINDOWS.md             what works on Windows today, commands, troubleshooting
WINDOWS-FORK-SPEC.md   the engineering contract this fork was built against
freefall.windows.toml.example  config example (copy to %USERPROFILE%\.config\freefall\config.toml)
```

## Quick start (Windows, PowerShell)

```powershell
# 1. brain environment (already created if you cloned a configured copy)
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"

# 2. check the machine
.\.venv\Scripts\python.exe -m freefall.cli doctor

# 3. offline dry-run demo (no key, nothing injected)
powershell -ExecutionPolicy Bypass -File scripts\demo.ps1

# 4. run the brain for the MCP bridge
powershell -ExecutionPolicy Bypass -File scripts\run-brain.ps1
```

The `wingsuit-browse` MCP server is registered in
`~/.config/opencode/opencode.jsonc` and needs no install of its own
(Node built-ins only). Its tools appear to OpenCode as `ws_*`.

## The two halves

### Brain (`src/freefall/`)

- Dry-run by default; `--live` is opt-in and requires the Esc-twice input hooks
- Safety gate: deny/confirm/allow on every command, Windows-aware (LOLBins,
  credential entry, destructive combos, irreversible verbs)
- Capture: whole display (mss) or one window (`mss-window`, fail-closed
  containment, occlusion check, DWM rects)
- UI Automation element tree with password fields fail-closed (never read,
  never descended)
- Gated local-live for MCP sessions (`FREEFALL_LOCAL_LIVE=1`, off by default):
  confirmation indices, stale-frame refusal, line caps, session-owned killswitch
- Works with any model: OpenRouter, Ollama, LM Studio, OpenAI-compatible, fake

### Hybrid MCP (`mcp/wingsuit-browse/`)

- `ws_status/ws_open/ws_observe/ws_act/ws_run/ws_instant/ws_set_mode/ws_replay/ws_stop`
  over the real signed-in Brave browser via the `browse` relay
- `ws_desktop_status/observe/act/task/stop` drive the Wingsuit brain on the
  Windows desktop through the same mode + gate (dry-run default; frames saved
  to files, never inlined)
- Default mode `dry-run`: everything is classified and reported, nothing is
  posted until `ws_set_mode live`

## Tests

```powershell
# brain (all)
.\.venv\Scripts\python.exe -m pytest tests -q

# hybrid MCP
cd mcp\wingsuit-browse
node --test gate.test.mjs instant.test.mjs desktop.test.mjs
```

## Credit

- Brain: [Freefall](https://github.com/walidboulanouar/freefall) by Walid
  Boulanouar and contributors (MIT). This fork keeps the MIT license.
- Browser execution: OpenCode's `browse` MCP + extension.

## CI

`.github/workflows/wingsuit.yml` runs the Windows suite on GitHub Actions: the
brain tests (`pytest tests -q`) and the `wingsuit-browse` MCP tests (`node --test`).
