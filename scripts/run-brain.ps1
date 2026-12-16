<#
.SYNOPSIS
  Run the Freefall brain server (`python -m freefall.cli serve`) in the fork root.

.DESCRIPTION
  Uses the fork venv interpreter (.venv\Scripts\python.exe). Extra arguments
  are forwarded to `serve`, e.g. `--host 127.0.0.1 --port 8765`.
  Stop it with Ctrl-C. PowerShell 5.1-safe: native exit code is propagated.

  Usage:
    powershell -ExecutionPolicy Bypass -File .\scripts\run-brain.ps1
    powershell -ExecutionPolicy Bypass -File .\scripts\run-brain.ps1 --port 8765
#>
$ErrorActionPreference = 'Stop'

$ScriptRoot = $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($ScriptRoot)) {
    $Root = (Get-Location).Path
} else {
    $Root = Split-Path -Parent $ScriptRoot
}
$VenvPython = Join-Path $Root '.venv\Scripts\python.exe'

if (-not (Test-Path -LiteralPath $VenvPython)) {
    Write-Host "error: venv python not found at $VenvPython"
    Write-Host "Run scripts\install.ps1 first to create the venv and install freefall."
    exit 1
}

Set-Location -LiteralPath $Root
Write-Host "==> freefall brain (serve) - Ctrl-C to stop"
& $VenvPython -m freefall.cli serve @args
$exitCode = $LASTEXITCODE
if ($null -eq $exitCode) { $exitCode = 0 }
exit $exitCode
