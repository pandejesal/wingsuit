# Freefall on Windows (`freefall-win`)

Status snapshot — read this before trusting any claim below. Verified on
Windows 11, Python 3.13.5, fork at `C:\Users\DELL\freefall-win` (git
`98e1c32`, upstream `walidboulanouar/freefall`), venv interpreter
`C:\Users\DELL\freefall-win\.venv\Scripts\python.exe`, on 2026-12-15.
Items marked **TBD** were not reproduced or not run; do not treat them as
proven. The swarm contract is `WINDOWS-FORK-SPEC.md` (contracts C1–C6);
nothing in this fork is committed by the swarm — changes sit in the working
tree.

PowerShell 5.1 syntax throughout (no `&&`, no POSIX shell assumptions).

---

## What works today on Windows

All entries below were executed on this machine unless marked otherwise.

### Doctor — works

```powershell
& "C:\Users\DELL\freefall-win\.venv\Scripts\python.exe" -m freefall.cli doctor
```

Observed (exit code 0): version line, permission rows via
`_perm_checks_windows` (`src/freefall/cli.py`) — Screen capture `ok`
("no permission prompt on Windows"), Input injection `limited`
("elevated targets need running as administrator" when not elevated),
Microphone `not checked` (`--voice` extra not installed, see below);
displays enumerated via `capture/displays_win.py` (ctypes `EnumDisplayMonitors`
+ DPI-aware, physical px) — e.g. `id 1 main: origin (0,0) 1920x1080 px @1x`
plus cursor position; provider key rows print env var **names only, never
values**; local-server rows (ollama/lmstudio/vllm "not running" when absent);
`Brain on 127.0.0.1:8765: not running (start with freefall serve)` when no
brain is up (that is the normal state, not an error — see Troubleshooting);
pointer lane and ChatGPT-plan rows. `doctor` returns 0 even when fixes are
listed.

### Demo dry-run — works, injects nothing

```powershell
& "C:\Users\DELL\freefall-win\.venv\Scripts\python.exe" -m freefall.cli run --provider fake:demo --decider local --text "show me a dry run"
# or equivalently:
powershell -ExecutionPolicy Bypass -File .\scripts\demo.ps1
```

Observed: `mode=dry-run (nothing is injected)`, capture line
`capture: mss display 1 1920x1080 px @1x, <= 1280 px, 4 fps max, change-gated`,
`input tap on: Esc twice within 1 s stops everything`, scripted turns
(`say`/`move`/`click`/`type`/`done`), each line gated `allow` and printed as
`would post: ...` events — nothing is posted to any app. Ends with
`result: done after 1 turn(s), 5 command(s)` and writes
`runs\<session>.jsonl`. `--dry-run` is explicit in `scripts/demo.ps1`; it is
also the CLI default (`--live` is opt-in, see Safety). Exit code: observed
`0` on 2026-12-15 — see Troubleshooting for the recorded exit-1 quirk (TBD).

### Capture backends — `mss` only on Windows (v1)

- `make_backend("auto")` resolves to `MSSBackend` (`name = "mss"`) on
  Windows (`src/freefall/capture/backends.py`): whole-display grab via `mss`,
  one `mss` instance per grab (Windows `mss` objects are thread-affine),
  CPU downscale to `max_edge`. `bench capture -n 3` verified working
  (exit 0). Frames pass the change gate (`capture/gate.py`: mean-abs-diff
  threshold + heartbeat) before reaching the model.
- `--capture-backend sck` is rejected on Windows ("sck is macOS-only; use
  `--capture-backend mss`"). `--exclude-app` is likewise macOS-only and
  raises on Windows (see Configuration).
- The local brain Session self-captures when no client is connected:
  `server/session.py` `call()` builds `Capturer(make_backend("auto"), …)`,
  so MCP `observe` works with no app attached, in dry-run.
- **Window-region capture (SPEC C1):** `WindowMSSBackend` (`mss-window`) in
  `capture/backends.py` + target-window support in `Capturer`: fail-closed
  full-virtual-screen containment (never clips or black-pads), synthetic
  `DisplayGeometry` stamped on frames so clicks map correctly, and a
  topmost-at-center occlusion check (`WindowFromPoint` → `GetAncestor(GA_ROOT)`).
  **C2:** `capture/windows_enum.py` enumerates visible top-level windows using
  DWM extended frame bounds (`GetWindowRect` fallback only on DWM failure).
  CLI: `--window-title` / `--target-app` (fail-closed when not found).
- **Residual capture risks (accepted v1):** mss region grab is a screen
  BitBlt, so a window overlapping the target *elsewhere than the rect center*
  can still appear in the frame; the occlusion check only covers the center
  point. Per-window `Windows.Graphics.Capture` (Rust client) is the phase-2
  fix. Store/UWP apps expose the frame host rather than the app's CoreWindow
  (documented v1 limitation).

### Brain serve / MCP — start and answer

- `serve` (WebSocket brain, `ws://127.0.0.1:8765/v1/session`):
  verified startup on an alternate port — the process printed
  `brain listening on ws://…/v1/session (...)` and opened the port.
  Windows has no asyncio Unix socket, so the local control channel is a
  loopback TCP port with a random per-run token in
  `%USERPROFILE%\.freefall\control-<port>.json` (`src/freefall/server/__init__.py`).
- `mcp` (stdio, and `--http 127.0.0.1:8766` with `FREEFALL_MCP_TOKEN`):
  verified over stdio — `initialize` + `tools/list` returned the 9 upstream
  tools: `freefall_observe`, `freefall_run_task`, `freefall_task_status`,
  `freefall_tasks`, `freefall_act`, `freefall_decide`, `freefall_point`,
  `freefall_stop`, `freefall_set_mode` (`src/freefall/mcp/__init__.py`).
  With no app connected the MCP bridge uses a local Session (above) and
  stays `dry-run`; the app is the only live input backend upstream.

```powershell
& "C:\Users\DELL\freefall-win\.venv\Scripts\python.exe" -m freefall.cli serve
& "C:\Users\DELL\freefall-win\.venv\Scripts\python.exe" -m freefall.cli mcp
# or see scripts\run-brain.ps1
```

### Input injection & hooks — code present, live path not exercised here

- Live agent input backend on Windows is `WindowsBackend` (`name =
  "sendinput"`, `src/freefall/act/windows.py`): `ctypes` `SendInput` only,
  no new dependencies. Every injected event carries `OUR_TAG` in
  `dwExtraInfo` so the hook can tell agent input from user input. Dry-run
  uses `DryRunBackend` (records events, posts nothing).
- User-input hooks (`src/freefall/act/interrupt_win.py`):
  `WH_KEYBOARD_LL` + `WH_MOUSE_LL` low-level hooks, listen-only — they
  always `CallNextHookEx` and never modify or block events. The demo above
  installed the tap successfully (`input tap on: ...` line) in dry-run,
  which exercises hook installation on this machine.
- **Not verified in this session (by design — tests must never post real
  input):** actual `--live` `SendInput` delivery end-to-end. The code path
  exists and is gated (below); treat live acting as code-complete but
  not end-to-end proven on this machine (TBD).

### Safety gate (brain side) — Windows rules present

`src/freefall/safety/gate.py`: hard-deny rules first (low risk score never
overrides), then always-confirm combos, then decider risk score
(threshold 0.6, 2.5 s timeout, offline `LocalDecider` fallback). Windows
specifics: `WINDOWS_DENY_TEXT` regex (checked against raw typed text —
`del`/`rd`/`diskpart`/`shutdown`/`taskkill`/`bcdedit`/`cipher /w`,
PowerShell `Remove-Item`/`Stop-Process`/`Invoke-Expression`, `-EncodedCommand`,
`format-volume`, `sc delete`, `reg delete|import|restore`,
`vssadmin delete`, …), `WINDOWS_CONFIRM_COMBOS` (`Shift+Delete` deletes
permanently → confirm), `WINDOWS_SAFE_COMBOS` (`Ctrl+L/T/F/C/A/Z/R/Tab/=/+/-`,
`Shift+Tab`, … skip the risk check).

### Hybrid `freefall-browse` MCP — browser tools work; desktop tools present

Server: `%USERPROFILE%\.config\opencode\mcp-servers\freefall-browse\`
(`server.mjs`, `gate.mjs`, `instant.mjs`, plus `desktop.mjs`).

- Existing browser tools (`ff_status`, `ff_set_mode`, `ff_open`,
  `ff_observe`, `ff_act`, `ff_run`, `ff_instant`, `ff_replay`, `ff_stop`)
  drive the real signed-in browser through the OpenCode `browse` MCP and
  were the previously built, working layer. They are unchanged by the
  desktop work.
- Desktop tools (`ff_desktop_status`, `ff_desktop_observe`,
  `ff_desktop_act`, `ff_desktop_task`, `ff_desktop_stop`) are present in
  `server.mjs` as of this writing, backed by `desktop.mjs` (SPEC C4/C5):
  a lazy stdio client spawning
  `python -m freefall.cli mcp` in the fork root (venv python from
  `FREEFALL_WIN_PYTHON` override, else
  `C:\Users\DELL\freefall-win\.venv\Scripts\python.exe`), newline-delimited
  JSON-RPC, 120 s per-call timeout, Node built-ins only. Whether the full
  live desktop path has been exercised end-to-end beyond the brain-side
  `tools/list` smoke above is **TBD** — dry-run paths make no brain call
  at all, by design.

---

## What does not work (yet)

- **No Windows GUI app.** Upstream's app is a macOS Swift menu-bar app
  (`app/`). On Windows there is only the Python brain/CLI plus the hybrid
  MCP layer above. The upstream Rust client in `clients/windows/` is a CLI
  binary (`freefall-windows`, `src/main.rs` runner with `windows`/`elements`
  diagnostic subcommands), not a GUI companion with overlay/injection UI.
- **Rust capture pending.** `clients/windows/Cargo.toml` enables Win32/DWM/
  COM/UIA features only; capture via `Graphics_Capture` is noted there as
  future work ("Capture adds Graphics_Capture later"). v1 is Python-first
  (`mss` + `ctypes`). It also cannot be built on this machine today: rustup
  has **no default toolchain** (`cargo --version` exits 1 with "no default
  is configured"; `rustup show` reports no active toolchain). Do not depend
  on Rust for v1.
- **Window-region capture & enumeration pending** (SPEC C1/C2, not in tree
  at time of writing): no `mss-window` backend, no `windows_enum.py`. A
  consequence: the brain currently sees the whole selected display.
- **Element acting is client-side upstream — not available brain-side.**
  `Executor` refuses element verbs ("element commands need a client with an
  element table", `src/freefall/act/executor.py`); `Session` only accepts
  element tables (`ax.elements`) from a client bound to one `target_app`
  that is not a local session. The v1 hybrid therefore uses coordinate/text
  command lines. UIA *read* for context (SPEC C3, `elements_win.py`, ctypes
  COM, password elements and their descendants excluded entirely) is
  **pending / not in tree at time of writing**.
- **`chatgpt:` provider is non-functional on Windows (phase-2).** It shells
  out to a trusted Codex CLI (`codex login`, `codex app-server`);
  `doctor` on this machine reports "Codex CLI not found". Do not select it
  on Windows until phase-2.
- **Microphone voice** needs the optional extra (`pip install
  "freefall[voice]"`, `sounddevice`); `doctor` reports it `not checked`
  without it. `--voice-file` (WAV) does not need the microphone.
- **Live voice mode / pointer lane** exist upstream but are not part of the
  verified Windows v1 surface above (pointer lane needs an external
  Dexter server and a client capturing one target app).

---

## Commands (PowerShell)

Fork root for all relative commands below: `C:\Users\DELL\freefall-win`.

```powershell
# 0. Install (creates .venv if missing, then: pip install -e ".[dev]")
powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1

# 1. Check the machine (displays, key names only, brain port, plain-word fixes)
& ".\.venv\Scripts\python.exe" -m freefall.cli doctor

# 2. Safe demo dry-run (fake provider, local decider, nothing injected)
powershell -ExecutionPolicy Bypass -File .\scripts\demo.ps1
& ".\.venv\Scripts\python.exe" -m freefall.cli run --provider fake:demo --decider local --dry-run --text "show me a dry run"

# 3. Brain server (WebSocket, default ws://127.0.0.1:8765/v1/session; Ctrl-C stops)
powershell -ExecutionPolicy Bypass -File .\scripts\run-brain.ps1
& ".\.venv\Scripts\python.exe" -m freefall.cli serve

# 4. Brain MCP over stdio (what desktop.mjs spawns)
& ".\.venv\Scripts\python.exe" -m freefall.cli mcp

# 5. Measure capture (read-only; grabs frames, injects nothing)
& ".\.venv\Scripts\python.exe" -m freefall.cli bench capture -n 3

# 6. Replay the latest recorded run's timing table
& ".\.venv\Scripts\python.exe" -m freefall.cli replay runs\
```

API keys come from the environment at call time and are never written to
config or logs (doctor prints names only).

```powershell
# Per-shell only (affects this PowerShell session and processes it starts):
$env:OPENROUTER_API_KEY = "<your key>"

# Persistent for your user (applies to NEW shells / restarted OpenCode):
[Environment]::SetEnvironmentVariable("OPENROUTER_API_KEY", "<your key>", "User")
# then open a new terminal (and restart OpenCode) before expecting it.
# Avoid `setx` — it can truncate/mangle long or special-character values.
```

---

## Configuration

Lookup order (later wins, `src/freefall/config.py`): built-in defaults →
user config → `./freefall.toml` → `FREEFALL_*` environment → CLI flags.

```powershell
# Copy the Windows example and pass it explicitly (fully trusted):
Copy-Item .\freefall.windows.toml.example .\freefall.toml
& ".\.venv\Scripts\python.exe" -m freefall.cli doctor --config .\freefall.toml
```

- **Trusted locations:** `%USERPROFILE%\.config\freefall\config.toml`
  (user config) or an explicit `--config <path>`. These may set everything,
  including `decider`, keys/`key_envs`, `base_urls`, safety thresholds.
- **Untrusted:** a repo-root `.\freefall.toml` is deliberately restricted —
  safety-relevant keys are **silently dropped with a warning** (stderr):
  `decider`, `base_urls`, `keys`/`key_envs`, `risk_check`, `risk_threshold`,
  `risk_timeout_s`, `confirmations`, `pointer`, `dexter_url`,
  `dexter_allow_cleartext`, `codex_bin`. Ordinary keys such as `provider`
  and `display` **survive**. If a setting "doesn't stick", this is the
  usual cause — move it to the user config or pass `--config`.
- **Avoid needing two keys:** the upstream default decider is
  `openai:gpt-6-luna`, which needs `OPENAI_API_KEY` *in addition to* the
  provider key. Set `decider = "local"` (trusted config) or pass
  `--decider local` on the CLI to use the offline heuristic decider with
  no extra key. (One `OPENROUTER_API_KEY` then suffices for an OpenRouter
  provider; `fake:demo` + `local` need no key at all.)
- **Never set `exclude_bundle_ids` on Windows** — non-empty raises
  `CaptureError` ("Windows captures the entire selected display").
  `--exclude-app` is likewise rejected on Windows.
- **Providers:** `provider = "openrouter:<model>"` (default upstream,
  needs `OPENROUTER_API_KEY`), `provider = "ollama:<model>"` (local,
  commented in the example; pull the model first, use the exact
  `ollama list` name), `provider = "fake:demo"` (offline demo, dry-run
  only — the CLI refuses `--live` with it). `display = 1` selects the
  first display; `0` is the display under the cursor (see `doctor`).
- **Paths:** `data_dir` does **not** move the brain control file — it is
  always `%USERPROFILE%\.freefall\control-<port>.json` (loopback port +
  per-run token; `server/__init__.py socket_path`). `runs_dir` defaults to
  the CWD-relative `runs\`; set it to an absolute path if logs must not
  depend on the working directory.
- Config never stores secrets: it names the env var holding each key
  (`[keys] vendor = "ENV_NAME"`), never the value.

---

## Hybrid architecture (OpenCode Browse + Freefall brain)

```
OpenCode model (DeepSeek / Muse Ember, planner — no second LLM, no extra key)
  ├─ browse MCP ................ real Brave tabs (existing)
  └─ freefall-browse MCP ....... ff_* browser tools (existing)
        └─ ff_desktop_* ........ desktop tools (server.mjs + desktop.mjs)
              └─ spawns `python -m freefall.cli mcp` (stdio JSON-RPC)
                    └─ Freefall brain (local Session, dry-run default)
                          ├─ capture: mss whole display (v1)
                          │     └─ window-region: SPEC C1 (pending)
                          ├─ elements: UIA read: SPEC C3 (pending)
                          └─ act: SendInput via act/windows.py (live only,
                             gated twice: gate.mjs here + safety/gate.py)
```

| Layer | Tools | Notes |
|---|---|---|
| `browse` (via ff_*) | `ff_open`, `ff_observe`, `ff_act`, `ff_run`, `ff_instant`, … | Real signed-in Brave/Chrome tabs; snapshot refs over coordinates. |
| `freefall-browse` desktop | `ff_desktop_status`, `ff_desktop_observe`, `ff_desktop_act`, `ff_desktop_task`, `ff_desktop_stop` | Same gate + modes as browser tools. `ff_desktop_observe` calls `freefall_observe`, saves the JPEG to `%USERPROFILE%\.config\opencode\state\google-bridge\freefall-desktop\frame-<seq>.jpg` and returns only `{seq, mode, tasks, frame_path}` — **never inline base64**. |
| Brain MCP | `freefall_observe`, `freefall_run_task`, `freefall_task_status`, `freefall_tasks`, `freefall_act`, `freefall_point`, `freefall_decide`, `freefall_stop`, `freefall_set_mode` | Upstream, already implemented. `freefall_point` needs the optional pointer lane. |

Desktop gating (`server.mjs` + `desktop.mjs` `classifyDesktopLines`): every
`ff_desktop_act` line is classified through `gate.mjs` *before* any brain
call (worst verdict wins: deny > confirm > allow). In **dry-run** mode it
returns `{dry_run:true, would_run}` and makes **no brain call**; `guide` /
`read-only` refuse; `live` + deny is blocked; `live` + confirm without
`confirm:true` returns `needs_confirmation` (ask the user, re-call with
`confirm:true`); `live` + allow/confirmed calls brain `freefall_act`.
`ff_desktop_task`: dry-run → `{dry_run:true, would_run_task}` (no brain
call); live → `freefall_run_task`. `ff_desktop_stop` calls `freefall_stop`
(best-effort) and drops the server mode back to dry-run. `ff_stop` (browser
side) likewise returns to dry-run — nothing is posted until
`ff_set_mode live` again.

Brain-side, mode must also validate: a `local` Session only ever allows
`dry-run` (`modes = {"dry-run"}`), `drive` additionally requires explicit
app consent, and the brain re-runs every line through `safety/gate.py`
before the executor. Two independent gates, both fail-closed.

---

## Safety model

- **Dry-run is the default everywhere:** CLI default (`--dry-run`; `Config.dry_run = true`),
  local brain Session (`dry-run` only), MCP without an app, and
  `freefall-browse` (`DEFAULTS.mode = "dry-run"`). Dry-run prints/gates
  commands and posts nothing; `confirm` verdicts are reported as "would ask".
- **Esc twice stops everything:** `KillSwitch` (`src/freefall/safety/killswitch.py`)
  triggers on two Esc key-downs within 1.0 s; held keys/buttons are released.
  Windows hooks are listen-only and ignore our own tagged input
  (`OUR_TAG` in `dwExtraInfo`). In `--live`, your own mouse/keyboard input
  also pauses the agent; if the input monitor fails to start, live mode is
  refused (Windows `--live --no-tap` is rejected outright in `cli.py cmd_run`).
- **Gate order:** deny rules → always-confirm rules → risk score
  (≥ 0.6 asks; missing answer counts as "no" in live terminal confirm) →
  allow. A low risk score never overrides deny/confirm rules.
  `confirmations = false` / `--no-confirm` turns confirms into allows but
  **deny rules still apply**. `ff_stop` / `ff_desktop_stop` immediately
  return to dry-run.
- **Going live (CLI)** requires typing `live` at the prompt (or
  `--yes-live`): "LIVE mode moves your mouse and types on this computer.
  Esc twice stops it." The `fake:` scripted provider is refused for
  `--live` (it does not look at the screen).
- **Privacy:** key values are never printed by `doctor` or stored in
  config/logs (env var names only). Password/screenshot handling upstream:
  whole-display frames go to the provider you configured — use a local
  model (`ollama:`) if nothing may leave the machine. SPEC C3's UIA reader
  (pending) must exclude Password elements and their descendants entirely.

---

## Troubleshooting

- **Demo/CLI exit code 1 despite success text — TBD.** The SPEC baseline
  recorded exit 1 for the demo dry-run; a rerun on 2026-12-15 exited **0**
  with `result: done`. Per `cli.py` (`_run_async`), exit 0 requires
  status ∈ {done, asked, max_turns} (plus `unverified` in dry-run);
  anything else exits 1 (2 = usage/capture/monitor refusal, 130 = Ctrl-C).
  Not reproduced; cause unknown. If you see it: read the `result:` line,
  then the `run_done` status in the printed `runs\*.jsonl` log — that
  status is what decided the exit code. Suspects to check first:
  task stopped/errored vs completed (the `done` path depends on the
  `step_done` verdict, which sits exactly at the 0.5 threshold in the
  observed run).
- **"Input injection limited" / SendInput fails into an app:** Windows
  **UIPI** — a non-elevated process cannot inject into an elevated target.
  `doctor` reports this as `limited` when the shell is not administrator;
  `SendInput` failures say the target "may be elevated (UIPI)".
  Fix only if you actually need to act on that elevated window: re-run the
  *same* command from an elevated PowerShell. Do not elevate by default.
- **Rust refuses to build (`cargo` exits 1, "no default is configured"):**
  expected on this machine — rustup has no default toolchain. v1 needs no
  Rust. If you ever build `clients/windows`, first
  `rustup default stable` (downloads a toolchain); that is a deliberate
  machine change, not part of setup.
- **`Brain on 127.0.0.1:8765: not running` in doctor:** normal when no
  `serve` is running. The MCP bridge does not need it (local Session
  self-captures, dry-run). Start one with `scripts\run-brain.ps1` only if
  you want a persistent WebSocket brain. Port already in use: the error
  prints `netstat -ano | findstr :<port>`, or pass `--port`.
- **`sck is macOS-only` / `--exclude-app requires macOS`:** use
  `--capture-backend mss` (the Windows default) and drop `--exclude-app`.
- **A config value seems ignored:** `./freefall.toml` drops safety/key
  settings with an stderr warning (see Configuration). Use
  `%USERPROFILE%\.config\freefall\config.toml` or `--config <path>`.
- **"No model is reachable":** set the provider's key in the environment
  (per-shell `$env:…` or persistent `[Environment]::SetEnvironmentVariable`
  + new shell), start Ollama, or use the offline demo
  (`--provider fake:demo --decider local`). With `decider = "local"` you do
  not also need `OPENAI_API_KEY`.
- **`Microphone … not checked`:** optional; install with
  `& ".\.venv\Scripts\python.exe" -m pip install "freefall[voice]"`
  only if you want `--voice`. Not needed for text/MCP use.

---

## Phase-2 list

1. **Rust capture** for `clients/windows` (`Graphics_Capture`), once a
   default toolchain is deliberately installed; Python `mss` remains v1.
2. **Window-region capture (SPEC C1)** + **window enumeration (SPEC C2)** —
   fail-closed region grabs instead of whole-display capture.
3. **UIA element read (SPEC C3)** — context tables for the planner
   (password-excluding); element *acting* would additionally need a
   Windows client with a target-app element table (upstream design).
4. **Windows GUI companion app** (overlay, modes, push-to-talk) — today
   there is none; OpenCode + `freefall-browse` is the interface.
5. **`chatgpt:` provider on Windows** (trusted Codex CLI discovery/login).
6. **MSI installer** / signed packaging for the fork (today: `scripts/install.ps1`).
7. Live-path hardening: end-to-end `--live` SendInput verification suite
   (fakes/dry-run only in tests, per contract), elevation/UIPI UX guidance.

## Verification note

Recorded 2026-12-15 on the machine above: `doctor` (exit 0, displays
enumerated, brain not running), demo dry-run (exit 0, `would post` events,
`result: done`; SPEC baseline exit-1 **not reproduced — TBD**),
`bench capture -n 3` (exit 0), brain `serve` startup smoke (port opened,
listening line printed), brain `mcp` stdio `tools/list` smoke (9 tools),
hook installation exercised via the demo's input-tap line. **Not run:**
any `--live` input posting, Rust builds (no default toolchain), microphone
voice, and end-to-end `ff_desktop_*` live acting (TBD).
