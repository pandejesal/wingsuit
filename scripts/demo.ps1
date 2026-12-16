<#
.SYNOPSIS
  Safe dry-run demo: fake provider plans a turn, nothing is injected.

.DESCRIPTION
  Runs the proven command:
    .venv\Scripts\python.exe -m freefall.cli run --provider fake:demo `
        --decider local --dry-run --text "show me a dry run"
  --dry-run is explicit (it is also the CLI default) so this script can
  never post real input; no extra arguments are forwarded, by design.
  The CLI exit code is propagated unchanged. PowerShell 5.1-safe.

  Usage:
    powershell -ExecutionPolicy Bypass -File .\scripts\demo.ps1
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
Write-Host '==> Dry-run demo (fake:demo provider, nothing is injected)'
& $VenvPython -m freefall.cli run --provider fake:demo --decider local --dry-run --text 'show me a dry run'
$exitCode = $LASTEXITCODE
if ($null -eq $exitCode) { $exitCode = 0 }
exit $exitCode
