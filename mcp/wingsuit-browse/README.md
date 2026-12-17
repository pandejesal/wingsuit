# wingsuit-browse — Freefall's safety layer on OpenCode's browse MCP

A local MCP server (`~/.config/opencode/mcp-servers/wingsuit-browse/server.mjs`,
registered in `opencode.jsonc` as `wingsuit-browse`) that combines:

- **Browse** (the installed `browse.exe` 0.4.0 + extension relay on
  `127.0.0.1:19988`, driving the real signed-in Brave): execution, snapshot
  refs (`e12`), network/console capture, screenshots, handoff, tab hardening.
- **Freefall** ideas ported from walidboulanouar/freefall (MIT):
  `src/freefall/safety/gate.py` → `gate.mjs` (deny / confirm / allow before
  every mutation), `src/freefall/instant.py` → `instant.mjs` (instant-command
  grammar), Freefall's modes (dry-run default, live, guide, read-only), and
  JSONL timing telemetry with replay (Freefall's six-clocks, lite).

The OpenCode host model (DeepSeek, Muse Ember, or any) stays the planner and
calls these tools. No second LLM, no extra API key — deliberately unlike
upstream Freefall, whose brain makes its own provider calls.

## Why not just use upstream Freefall here?

| | Freefall upstream | Browse (installed) | wingsuit-browse (this) |
|---|---|---|---|
| Platform | macOS 14+ app (Swift); Windows client unfinished (no capture yet, issue #63) | Windows Brave via extension — works today | Windows, via Browse |
| Who plans | Its own Python brain → own API keys (OpenAI/Anthropic/Gemini/OpenRouter/local) | The OpenCode model itself | The OpenCode model itself |
| Muse Ember 1.1 | No path (OpenCode-Go subscription, no standalone endpoint) | Native (tool calls) | Native |
| DeepSeek in OpenCode | Needs a separate direct/OpenRouter key; double loop | Native | Native |
| Targeting | Screenshot pixels + AX `#N` elements | Snapshot refs + selectors (no coordinate guessing — better for text/tool models) | Refs/selectors |
| Safety gate | Deny/confirm rules + decider model | Tab hardening only (`readOnly`, `allowedOrigins`) | Ported deny/confirm rules, local heuristic only |
| Modes | Dry-run / Background / Drive / Guide | `readOnly` per tab | Dry-run (default) / live / guide / read-only |
| Voice | Push-to-talk + spoken replies | — | — (phase 2 candidate) |
| Desktop (non-browser apps) | Any macOS app | Browser only | Browser only (phase 2: Freefall's Windows UIA/mss backends) |
| Telemetry | Six clocks + `replay`/`bench` | Per-call results | JSONL log + `ws_replay` |

## Tools

| Tool | What it does |
|---|---|
| `ws_status` | Relay/browser state, current mode, managed tab, run count |
| `ws_open` | Open a URL through browse; remembered as the managed tab |
| `ws_observe` | Compact snapshot with refs. Always allowed |
| `ws_act` | Gate, then run one action (click/fill/type/press/select/scroll/drag/hover). Dry-run reports only; confirm verdicts stop and ask (re-call with `confirm:true` after the user says yes) |
| `ws_run` | Ordered plan of `ws_act` steps; stops at first deny/confirm |
| `ws_instant` | "scroll down 2", "next tab", "zoom in", "press Control+L", `type "…"`, "open example.com", "again" — through the same gate |
| `ws_set_mode` | `dry-run` (default) / `live` / `guide` / `read-only` |
| `ws_replay` | Newest telemetry entries (tool, verdict, ms, mode) |
| `ws_stop` | Killswitch: back to dry-run immediately |
| `ws_tabs` | List / open / close tabs (`action: list \| new \| close`). `list` is always allowed; `new`/`close` follow the mode gate |
| `ws_close` | Close the managed (or given) tab and clear the managed-tab state |
| `ws_screenshot` | Save a PNG of the tab (viewport/full page/ref/selector/labels) into the state dir; returns path + bytes/width/height, never inline base64 |
| `ws_wait_for` | Wait for text / textGone / url / ref-selector state, or just sleep. Always allowed |
| `ws_network` | Network capture: `start` / `status` / `stop` / `cancel`. `status` always allowed; the rest are gated. Exchanges are redacted by browse |
| `ws_console` | Console capture: `start` / `read` / `stop`. `read` always allowed; `start`/`stop` gated |
| `ws_handoff` | Ask the user to sign in / 2FA / confirm, wait for them (gated like a mutation) |
| `ws_dialog` | Alert/confirm/prompt: `status` / `accept` / `dismiss`. `status` always allowed; answering is gated |

The managed tab is verified against `browse tabs` by `ws_status` and every
tool that needs a tab: if it was closed elsewhere it is cleared (and reported),
instead of failing later calls with a ghost id. `ws_open` opens tabs with
`keepOpen`, so they are not idle-closed.

Every mutating tool follows the same mode discipline as `ws_act`: `dry-run`
reports `would_run` and posts nothing, `guide`/`read-only` refuse, `live` runs.
Observe-type calls (tabs list, screenshot, wait, network status, console read,
dialog status) are always allowed.

Pass `label` (the snapshot line's visible text, e.g. `Delete recipe`) to
`ws_act` — the gate reads it for send/delete/pay/publish and credential
targets. Multiline typed text and dangerous shell text are confirmed/denied
exactly as in Freefall's gate.

State and the run log live in
`~/.config/opencode/state/google-bridge/wingsuit-browse.json` and
`wingsuit-browse-runs.jsonl`.

## Tests

```
node --test gate.test.mjs instant.test.mjs   # 13 tests, no browser needed
```

Proven live against Brave on 2026-12-15: dry-run click on a "Delete
everything" label → `verdict: confirm`, nothing posted; `sudo rm -rf /` typed
text → denied; guide mode refused mutations; telemetry replayed.

## Phase 2 (not built)

- Desktop observe/act on Windows using Freefall's Python Windows backends
  (`act/windows.py` SendInput, `mss` capture) or the Rust UIA client — gated
  by the same `gate.mjs` rules.
- Voice push-to-talk (Freefall `audio/`) feeding `ws_instant`/`ws_run`.
- Screenshot-label grounding fallback (Browse `screenshot {labels:true}`)
  inside `ws_observe` for canvas-heavy pages where refs are missing.
