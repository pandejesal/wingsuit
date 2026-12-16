# freefall-win — Windows fork + OpenCode Browse hybrid: swarm contract

Read this first. Everything below is the shared contract; stay inside your
owned files. **Do not commit.** Leave changes in the working tree.

## Repos and paths

- Fork (your workplace): `C:\Users\DELL\freefall-win` — git @ upstream
  `98e1c32` (walidboulanouar/freefall, MIT). Venv already created and deps
  installed: interpreter `C:\Users\DELL\freefall-win\.venv\Scripts\python.exe`.
- Pristine upstream reference (read-only, do not edit):
  `%LOCALAPPDATA%\Temp\opencode\freefall-check`
- Hybrid MCP server (previous build): `C:\Users\DELL\.config\opencode\mcp-servers\freefall-browse\`
  (`server.mjs`, `gate.mjs`, `instant.mjs` already exist and work).

## Baseline already proven on this machine (Windows 11, Python 3.13.5)

- `python -m freefall.cli doctor` works: displays enumerated via
  `capture/displays_win.py`, keys detected (names only), brain not running.
- `python -m freefall.cli run --provider fake:demo --decider local --text "show me a dry run"`
  completes a full dry-run turn (mss capture → gate → would-post events,
  nothing injected). Note: process exited 1 despite success text — check why.
- Cargo exists via rustup but **no default toolchain** — do not depend on
  Rust for v1. Python-first: `mss` capture, `ctypes` Win32/UIA, existing
  `act/windows.py` SendInput, `act/interrupt_win.py` hooks.

## Architecture

```
OpenCode model (DeepSeek / Muse Ember, planner)
  ├─ browse MCP ................ real Brave tabs (existing)
  └─ freefall-browse MCP ....... ff_* browser tools (existing) + ff_desktop_* (new)
        └─ desktop.mjs ......... spawns `python -m freefall.cli mcp` (stdio JSON-RPC)
              └─ Freefall brain (local Session, dry-run default)
                    ├─ capture: mss (display) → window-region (new, fail-closed)
                    ├─ elements: UIA table for target window (new)
                    └─ act: SendInput via act/windows.py (live only, gated twice:
                       gate.mjs here + safety/gate.py in the brain)
```

Upstream MCP tools (already implemented, `src/freefall/mcp/__init__.py`):
`freefall_observe`, `freefall_run_task`, `freefall_task_status`,
`freefall_tasks`, `freefall_act`, `freefall_decide`, `freefall_point`,
`freefall_stop`, `freefall_set_mode`.

## Contracts (implement exactly)

### C1 — Window-region capture (`src/freefall/capture/backends.py`, owner I-CAP)
- `WindowMSSBackend` with `name = "mss-window"`, method
  `grab_region(rect: dict, max_edge: int) -> PIL.Image` where rect has
  `left/top/width/height` ints (physical px); uses mss per-grab instance
  (Windows mss objects are thread-affine — see existing `MSSBackend` comment).
- Fail-closed: empty/zero-size/off-screen rect raises `CaptureError`.
  Never fall back to full-screen silently.
- `make_backend` gains `"mss-window"` choice; existing names unchanged.
  Signature: `make_backend(prefer, exclude_bundle_ids, rect=None)` keyword rect;
  `grab(display, max_edge)` adapter raises `CaptureError` when no rect set
  (never falls back to display grab). `cli.py` choices gain `"mss-window"`.
- Decisions (capture audit): **full virtual-screen containment or raise**
  (no clipping — clipping breaks region↔frame 1:1 for Mapping/C3);
  minimized/off-screen rects raise via empty/partial intersection. mss does
  NOT validate (black-pads off-screen rects) — validate BEFORE grab, wrap
  `ScreenShotError`→`CaptureError`, assert shot size, strict int validation
  (reject bool/float/str), call `ensure_dpi_aware()` before rect math.
  mss factory injectable (`self._mss`) for fake-based tests.
- **Frame wiring (owner I-CAP, also owns `capture/capturer.py`):** window mode
  stamps frames with a synthetic `DisplayGeometry(x=rect.left, y=rect.top,
  width_pt=w, height_pt=h, scale=1.0)` so `act/mapping.py` clicks land right;
  capturer gains an optional target-window provider (callable → rect|None):
  `None` ⇒ NO frame (fail-closed private mode), stats counted. Occlusion
  check: target hwnd must be topmost at rect center (`WindowFromPoint`) else
  no frame — residual overlap risk documented in WINDOWS.md (GraphicsCapture
  per-window is the phase-2 fix). No gate-threshold tuning in v1 (measure TODO).

### C2 — Window enumeration (`src/freefall/capture/windows_enum.py`, NEW, owner I-ENUM)
- ctypes only (user32 + dwmapi), DPI-aware via `.._win32.ensure_dpi_aware()`.
- `list_windows() -> list[dict]`: `{hwnd, title, pid, rect:{left,top,right,bottom}, visible, cloaked}`
  — visible top-level windows only, skip cloaked (DwmGetWindowAttribute
  DWMWA_CLOOKED=14), skip empty titles. Pid via `GetWindowThreadProcessId`.
- **Canonical rect = DWM extended frame bounds** (`DWMWA_EXTENDED_FRAME_BOUNDS=9`),
  falling back to `GetWindowRect` only if the DWM call fails. This ONE rect
  definition feeds C1's grab region and C3's `region` param (amended per UIA
  audit: GetWindowRect includes ~8px invisible borders and shifts elements).
- `find_window(title_substr=None, pid=None) -> dict | None` (first match).
- Store/UWP `ax_root` (CoreWindow child) is a documented v1 limitation — not now.
- Tests must not require a specific real window: unit-test rect math/parsers
  with fakes; integration list test only asserts shape + types.

### C3 — UIA elements (`src/freefall/elements_win.py`, NEW, owner I-UIA) — AMENDED by UIA audit
- Signature: `list_elements(hwnd, pid, region, frame_size, *, deadline_s=2.0) -> list[dict]`
  where `region=(left, top, width, height)` physical px (C2 canonical rect) and
  `frame_size=(w, h)` is the DOWN-SCALED frame size (see `capture/gate.py`
  `fit_size`). Port Rust `to_frame` exactly (`clients/windows/src/uia.rs:23-34`:
  subtract region origin, scale by frame/region, round; negatives allowed).
- **True wire format** (per `elements.py parse_table`, audit verified): each dict
  `{n, role, title?, label?, id?, value?, enabled?, x, y, w, h}` with int
  `x/y/w/h`, `n` assigned 1..N AFTER filter+sort, `enabled` key present ONLY
  when False, text fields ≤200 chars. Emit at most **150** elements (prompt
  cap) sorted: enabled controls → disabled controls → text/image, then (y,x).
  Role map copied verbatim from `uia.rs:94-113`. `title=Name`, `label=HelpText`,
  `id=AutomationId`.
- **Privacy hard rule (corrected):** there is NO Password control type in UIA.
  A password field is Edit (50004) with `IsPassword=true`. Read `IsPassword`
  FIRST per node; secure ⇒ never read Name/Value, never query ValuePattern,
  never descend (descendants excluded structurally). `IsPassword` read failure
  on an editable role ⇒ fail CLOSED (treat as secure). Mirror
  `uia_win.rs:110-152` except fail-closed where Rust is fail-open.
- ValuePattern queried live ONLY for roles field/combobox/slider and never for
  secure nodes (`uia.rs:17-19`). Per-node `ProcessId` != target pid ⇒ drop subtree.
- COM threading: per-call dedicated worker thread, `CoInitializeEx(MTA)`,
  HRESULT discipline (`S_OK/S_FALSE` ⇒ we uninitialize; `RPC_E_CHANGED_MODE`
  ⇒ do not), GUIDs/vtable slots verified against SDK headers (spike first:
  root element of Notepad from worker thread; no spike pass, no walk).
  Join with deadline (~2s); on deadline return partial set (not `[]`), daemon
  thread. Never touch COM on the event-loop thread. Lazy-load
  `uiautomationcore.dll` inside the worker. `ensure_dpi_aware()` before
  `ElementFromHandle`.
- Budgets: visited ≤2000 nodes, depth ≤64, monotonic deadline checked every
  N nodes. Failure granularity: root/HRESULT ⇒ `[]`; ControlType failure ⇒
  skip node+subtree; other property failures ⇒ default/skip field; log via
  `logging.debug` NEVER print (stdout is the MCP pipe).
- Structure: pure core (`_role`, `_to_frame`, `_reads_value`, table builder) +
  injectable walker + COM provider; diag entry
  `python -m freefall.elements_win <title-substr>|<pid> [--raw]` mirroring
  `diag.rs` output (`--raw` shows SECURE nodes, values never printed).
- Tests: fake-walker unit tests incl. Edit+is_password with `value="hunter2"`
  + child (both absent, ValuePattern getter never called), pid-mismatch drop,
  sort/cap/numbering, wire round-trip through real `parse_table`; Windows-only
  Notepad shape smoke. `comtypes`/`win32com` are NOT declared deps — raw ctypes only.

### C4 — Desktop bridge (`desktop.mjs`, NEW in freefall-browse, owner I-BRIDGE)
Exports exactly:
- `desktopEnabled(env = process.env) -> boolean` — true when the fork venv
  python exists (`FREEFALL_WIN_PYTHON` override, else
  `C:\Users\DELL\freefall-win\.venv\Scripts\python.exe`).
- `createDesktopClient({python, cwd = "C:\\Users\\DELL\\freefall-win"} = {})`
  → `{ callTool(name, args), close(), status() }`:
  spawns `[python, "-m", "freefall.cli", "mcp"]`, newline-delimited JSON-RPC:
  send `initialize` (protocolVersion `"2025-11-25"`), then `tools/call`.
  `status()` → `{ok, tools:[names]}` via `tools/list`. `close()` kills child.
  120 s per-call timeout, clear error strings. Node built-ins only.
- `classifyDesktopLines(lines, {label} = {}) -> {verdict, reason, perLine}`
  using `gate.mjs` `classify`: parse `type "..."` (unescape `\"`, `\\n`→newline
  for the multiline rule), `press <chord>` → `{action:"press", key}`,
  clicks use `{action:"click", label}`. Worst verdict wins
  (deny > confirm > allow).

### C5 — freefall-browse server wiring (`server.mjs`, owner I-WIRE; only owner of this file)
Add tools (lazy singleton client, telemetry like existing tools):
- `ff_desktop_status` → `{ok, enabled, mode, brain_tools?}`; disabled → `{ok:false, reason}` (not an exception).
- `ff_desktop_observe` → calls `freefall_observe`; saves `jpeg` base64 to
  `~/.config/opencode/state/google-bridge/freefall-desktop/frame-<seq>.jpg`;
  returns `{seq, mode, tasks, frame_path}` — **never inline base64**.
- `ff_desktop_act {lines:[], label?, confirm?}` → `classifyDesktopLines` first;
  our mode dry-run → `{dry_run:true, would_run}` and NO brain call;
  guide/read-only → refused; live + deny → blocked; live + confirm w/o confirm → `needs_confirmation`;
  live + allow/confirmed → `freefall_act {lines}`.
- `ff_desktop_task {text, mode?}` → dry-run: `{dry_run:true, would_run_task:text}`;
  live: `freefall_run_task {text, mode}`.
- `ff_desktop_stop` → `freefall_stop` call (best-effort) + our mode to dry-run.
Update server instructions string to mention desktop tools. Keep everything else unchanged.

### C6 — Scripts/config/Docs (owners I-SCRIPT, I-DOC, I-CONF)
- `scripts/install.ps1`: create `.venv` if missing, `pip install -e ".[dev]"`, print next steps. PS 5.1-safe (no `&&`).
- `scripts/run-brain.ps1`: `python -m freefall.cli serve` in fork root.
- `scripts/demo.ps1`: the proven fake-provider dry-run command.
- `freefall.windows.toml.example`: provider examples (openrouter default,
  ollama local with comment, fake demo), decider local, display=1.
- `WINDOWS.md`: what works today on Windows, what doesn't, commands, the
  hybrid architecture, safety model, phase-2 list (Rust capture, MSI).

## Rules for every implementer

1. Stay in owned files only (ownership map in your prompt). No commits.
2. No new runtime dependencies (Freefall pins exactly on purpose) — ctypes,
   mss, PIL, Node built-ins only. Justified exception needs orchestrator OK.
3. Dry-run is the default everywhere; tests must never post real input
   (fakes / dry-run / injected fakes only).
4. Run your targeted tests and paste results in your report:
   - Python: `& "C:\Users\DELL\freefall-win\.venv\Scripts\python.exe" -m pytest <files> -q`
   - Node: `node --test <files>` in the server dir.
5. PowerShell syntax in commands you hand back (no bash-isms).
6. Report contract: files changed (paths only), what + why (short),
   test commands + pass/fail counts, leftover risks/TODOs.

## Known upstream facts to build on (do not re-derive)

- Local brain Session self-captures when no client connected:
  `server/session.py` `call()` builds `Capturer(make_backend("auto"), …)`;
  on Windows `make_backend("auto")` → `MSSBackend` (whole display).
- `Executor` refuses element verbs brain-side ("element commands need a
  client with an element table") — element acting is client-side upstream;
  v1 hybrid uses coordinate/text lines + UIA *read* for context.
- Safety gate already has Windows deny regexes + `WINDOWS_SAFE_COMBOS`.
- `cli.py` doctor has `_perm_checks_windows`; live run on Windows requires
  the input hooks (`--no-tap` rejected for live).

## Amendments from Batch A audits (orchestrator, 2026-12-15)

### From config audit (Batch B tasks)
- `config.py` owner: add `%APPDATA%\freefall\config.toml` as first trusted
  discovery path (keep `~/.config/freefall/config.toml` back-compat);
  `doctor` prints resolved config file(s) found; redact/truncate the value
  echoed in `_checked` errors (`config.py:244`); wrap env int-coercion
  failures in `ConfigError` (`config.py:302-308`).
- `cli.py`/`mcp` owner: add `--config` to the `mcp` subparser, pass through
  at `mcp/__init__.py` `load_config()` call; apply the `decider→local`
  rewrite (`cli.py:482-484` precedent) on the MCP path too.
- Never promise `chatgpt:` on Windows (non-functional, phase-2); example/docs
  must not set `exclude_bundle_ids` on Windows.

### From UIA audit
- C2/C3 amended above (canonical DWM rect; true wire format; IsPassword
  property fail-closed; worker-thread COM; 150 cap; budgets). Spike-first
  task zero for the I-UIA implementer.

### From server/session audit — CRITICAL (F1/F2)
- Upstream invariant: "The app is the only live input backend."
  `WireSink` hardcodes `DryRunBackend`; local Session modes = `{"dry-run"}`
  only. `freefall_act` locally returns "(ok, simulated)" — a silent no-op.
  SPEC C5's live branches therefore require brain task **T1** (Batch B):
  - Opt-in env `FREEFALL_LOCAL_LIVE=1` (+ `FREEFALL_LOCAL_DRIVE=1` for drive)
    constructs `make_input_backend(live=True)` + `Executor(live=True)` and
    widens local modes to dry-run/background/guide (+drive with drive env).
  - `WireGate.ask` with `ws is None`: NO 60s hang — confirm lines require a
    bridge-supplied confirmation: `Session.call("act", lines, confirmed=[idx])`
    skips the ask for those indices only; unconfirmed confirm-lines deny.
  - Local-live requires the user-input monitor (Esc-twice/takeover hook,
    `cli.py` live precedent); if it cannot install, stay dry-run (fail closed).
  - `expected_seq` on act: refuse when `ring.newest().seq != expected_seq`;
    cap `len(lines) <= 20`.
  - Observe gains additive fields `width`, `height`, `local: true`,
    `backend: "dry-run"|"windows-live"` (T2) + lightweight `status` op (T3,
    must not start capture) — same owner as T1 (session.py/dispatch.py).
- Bridge must be honest until T1: treat "simulated" results and
  mode-unavailable errors as `{blocked}` (audit B1/W2/W3); `status()` must
  not call observe (starts capture); timeout ⇒ kill+respawn (B2, queued
  bridge-fix task); pin spawn `FREEFALL_PORT` to avoid silent routing to a
  serve-brain (B3 — orchestrator decision: local-only v1, pin port).
- `freefall_observe` JPEG arrives as MCP `ImageContent`, not text JSON;
  bridge dispatches on content type (W1). Observe payload has no dims until T2.

### From interrupt audit (Batch B, feeds T1)
- MCP/serve path has NO input monitor today (only `cli run` installs one):
  Esc×2 + user-takeover are dead on the hybrid path. T1 must add a
  session-owned KillSwitch + monitor (installed only while local-live is
  armed — a process-wide LL hook in a long-lived brain is keylogger-shaped;
  lifetime = live-armed period, not MCP-server start).
- Monitor hardening owner (Batch B, `act/interrupt.py` + `act/interrupt_win.py`
  + `safety/killswitch.py`): restart-safe `start()` (clear `_ready`/`error`,
  init `_hook_thread_id=None`, guard alive thread); honest `stop()` (honor
  PostThreadMessage/join results, retryable, surface in `monitor.error`);
  Esc requires key-up between presses (autorepeat currently counts);
  coalesce mouse_move (timestamp-only, `on_user_input` on transition, no
  per-event telemetry); `KillSwitch.reset()` with explicit reset points
  (T1 wires: new task / set_mode);
  single-source `OUR_TAG` for win32 (LOW-1). T1 consumer contract:
  `monitor.start()`/`stop()`, `killswitch.stopped`, `killswitch.reset()`.

### From act audit (Batch B, two owners)
- I-ACT1 (`act/events.py` + `act/executor.py`): platform-aware `describe()`
  (win32 prints VK hex, no CG flags/ mac codes); plan-time key validation →
  `res.error` with release (no task-killing raise; dry-run must catch `fn`);
  per-button held set (hold right + click left must not strand right-down);
  dry-run must not really sleep; surface `release_all` failures; defensive
  `describe()` for missing fields.
- I-ACT2 (`act/keys.py` + `act/windows.py` + `act/mapping.py`): key alias/VK
  batch (left/right variants, underscore forms, insert/printscreen/numlock/
  scrolllock/pause/menu, f13-f24, numpad, kp_enter) + shifted-symbol policy;
  own canonical `backspace` (mac 51 / VK 0x08) keeping win32
  `delete→forwarddelete` + gate confirm intact; unicode hardening (lone
  surrogates replaced, `\x00` stripped, held-modifier divergence documented);
  wheel chunking ≤±1200/event; `ensure_dpi_aware()` in backend entry points;
  `Mapping.for_window_rect()` + `display=None` must error on win32 (no
  shot-pixel fallback). Fake-backend tests only, never post real input.

### From grammar audit (Batch B decisions, orchestrator)
- H1: prompt must warn "`cmd+…` on Windows is the Win key; `cmd+l` locks the
  PC — use `ctrl+…`". Owner I-PROMPT (`brain/prompt.py`): rewrite
  `_WINDOWS_SHORTCUTS` (add ctrl+shift+t, ctrl+w, win+e, alt+f4; forbid
  win+r/win+l/ctrl+alt+del; "Command Prompt/PowerShell/Run" not "cmd";
  Shift+Delete confirmation conditional), guide prompt platform-correct
  (no hard-coded "Mac"), grid-mode screenshot line fix. Tests: extend
  `test_windows_policy.py` prompt assertions (pixels+guide+background).
- `open "App"` decision: implement win32 resolver in the executor
  (I-ACT1, `executor.py`): `os.startfile`/ShellExecute for app names and
  folders (dry-run reports only); prompt keeps `open` instruction (now true).
- Element verbs decision: I-ACT1 implements `el_press/el_type/el_focus` from
  the command's element snapshot (center-click / click+type / click) and
  makes `el_point` error explicitly (never silent-ok). UIA table wiring into
  `Brain(elements=…)` stays OUT of v1 (parser fail-closed without a table).
- I-LOOP (`brain/loop.py`): Windows `GLOBAL_COMBOS` variant
  (alt+tab, win alone, win+tab, ctrl+esc) + platform feedback/context text.
- I-INSTANT (`instant.py` + its test expectations): platform-aware zoom
  (`control+=/-` on win32), `alt tab`/`switch app`, `new tab`/`close tab`,
  `open start menu`→`press win`, Windows path chars in `_OPEN_NAME`,
  `windows` key alias (keys owner I-ACT2 adds alias; instant uses it).
- Bridge docs: `ff_desktop_act` instructions must state coordinates are
  frame pixels of the observed frame (dims from T2 observe fields). Owner
  I-BRIDGEFIX (`desktop.mjs`): single-flight queue, timeout⇒kill+respawn,
  pin `FREEFALL_PORT` spawn env to a no-endpoint-file value (local-only v1).

### From cli audit (Batch B, owner I-CLI: `cli.py` + `tests/test_firstrun.py`)
- Doctor honesty: non-ok `Input injection` ⇒ fix line (admin for elevated
  targets) and NO "All good" while any perm is non-ok (exit code stays 0,
  documented); fold a real capture probe into perms/fixes; mic row honest
  when sounddevice absent; print resolved config file(s) (config audit).
- Exit-code hygiene: provider/decider setup + `cmd_mcp` ValueError ⇒ clean
  message + exit 2 (no traceback); guard each teardown step individually;
  keep brain-status 1 for genuine task failure; subprocess rc==0 regression
  test for the demo command (test file owned by I-CLI for this + F9).
- `serve_notes` win32 branch (`$env:` syntax, no Keychain/Freefall.app text);
  add `--key-env` to serve parser; add `--config` to `mcp` subparser
  (sets `FREEFALL_CONFIG` env for the MCP build — I-MCPHARD consumes).
- Window scoping: `--window-title`/`--target-app` on run (+serve/mcp where
  the Session accepts it), fail-closed when not found, whole-display banner
  until scoped. Uses C2 `find_window` + C1 target provider contracts.
- Minors: warn on `--display` clamp; doctor warns on `sck`/`exclude-app` on
  win32; catch KeyboardInterrupt at live-confirm prompt → 130; monitor
  start-error grace re-check. F4 (monitor on serve/mcp) is covered by T1.

### From test-suite audit (Batch C fixer owner; baseline 516 pass / 56 fail / 2 skip of 574)
- T1: `tests/test_windows_control.py` monkeypatch recursion (save real
  `server.listen` before patching) — targeted suite must go 124/125 → 125/125.
- T2: port `unix_serve` harnesses to loopback TCP in `test_elements.py`,
  `test_instant.py`, `test_chatgpt_provider.py` (mirror `test_server.py`);
  fix `NoNetwork` guard vs Proactor self-pipe. (After I-INSTANT lands.)
- T3: platform-gate POSIX tests (`test_data_dir.py`, mode asserts,
  `~/` resolution, `test_bench_client.py` fake script → python fake).
- T4 decision: Codex/`chatgpt:` unsupported on Windows v1 → `skipif win32`
  its 23 tests with documented note (no ACL ownership implementation now).
- T5 decision: gate-vocab tests platform-gated test-side (do NOT broaden
  confirm combos); `test_windows_policy.py` already covers win32 semantics.
- Standard command: the 9-file targeted set in the audit report; exact
  counts via `--junitxml` parse (PowerShell pipeline eats the summary line).
