# Supervised live-input smoke for Wingsuit's gated local-live path.
#
# What it does (only with your consent and your focus):
#   1. Requires Notepad to be the FOREGROUND window (click into it first).
#      If it is not, it aborts without posting anything.
#   2. Spawns the brain MCP with FREEFALL_LOCAL_LIVE=1 (off by default),
#      arms background mode (installs the Esc-twice monitor for the duration),
#      types one harmless line into Notepad via real SendInput, then disarms.
#   3. Reads the text back through UI Automation and discards the file.
#
# Usage:  open Notepad, click into it, then run:
#   powershell -ExecutionPolicy Bypass -File scripts\live-smoke.ps1
$ErrorActionPreference = "Stop"

Add-Type @"
using System; using System.Runtime.InteropServices;
public class WsFg { [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
[DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid); }
"@

$np = Get-Process notepad -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
if (-not $np) { Write-Output "ABORT: open Notepad first, then run this again."; exit 0 }
$h = [WsFg]::GetForegroundWindow(); $fp = 0
$null = [WsFg]::GetWindowThreadProcessId($h, [ref]$fp)
if ($fp -ne $np.Id) {
  Write-Output "ABORT: Notepad (pid $($np.Id)) is not focused - click into its window and rerun. Nothing was posted."
  exit 0
}

$root = Split-Path -Parent $PSScriptRoot
$pyFile = Join-Path $env:LOCALAPPDATA "Temp\opencode\wingsuit-live-smoke.py"
@'
import subprocess, json, os, sys
root = sys.argv[1]
env = {**os.environ, "FREEFALL_LOCAL_LIVE": "1"}
child = subprocess.Popen([os.path.join(root, ".venv", "Scripts", "python.exe"), "-m", "freefall.cli", "mcp"],
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env, cwd=root)
_id = [0]
def send(obj):
    child.stdin.write(json.dumps(obj) + "\n"); child.stdin.flush()
    return json.loads(child.stdout.readline())
send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "live-smoke", "version": "0"}}})
def tool(name, args=None):
    _id[0] += 1
    r = send({"jsonrpc": "2.0", "id": _id[0], "method": "tools/call", "params": {"name": name, "arguments": args or {}}})
    txt = r["result"]["content"][0]["text"]
    try: return json.loads(txt)
    except Exception: return txt
try:
    print("set_mode background:", tool("freefall_set_mode", {"mode": "background"}))
    obs = tool("freefall_observe")
    print("observe backend/mode:", obs.get("backend"), "/", obs.get("mode"))
    print("act:", tool("freefall_act", {"lines": ["type \"wingsuit live smoke\""]}))
finally:
    print("disarm:", tool("freefall_set_mode", {"mode": "dry-run"}))
    tool("freefall_stop")
    child.kill()
'@ | Set-Content -LiteralPath $pyFile -Encoding UTF8

& (Join-Path $root ".venv\Scripts\python.exe") $pyFile $root
Write-Output "--- UIA read-back ---"
& (Join-Path $root ".venv\Scripts\python.exe") -m freefall.elements_win Notepad 2>&1 | Select-String -Pattern "wingsuit" | ForEach-Object { $_.Line.Trim() }
Stop-Process -Id $np.Id -Force
Write-Output "Notepad closed (unsaved text discarded)"
