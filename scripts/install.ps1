<#
.SYNOPSIS
  Create .venv (if missing) and install freefall in editable mode with dev extras.

.DESCRIPTION
  Windows counterpart of scripts/install.sh (brain only; there is no Swift
  app build on Windows). PowerShell 5.1-safe: no && chaining; every native
  command's $LASTEXITCODE is checked explicitly.

  Usage (from anywhere):
    powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1

  Needs a system Python 3.11+ on PATH (`python`, or the `py -3` launcher).
  Nothing is installed system-wide; dependencies go into .\.venv only.
#>
$ErrorActionPreference = 'Stop'

# --- Resolve fork root (this script lives in <root>\scripts) -----------------
$ScriptRoot = $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($ScriptRoot)) {
    $Root = (Get-Location).Path
} else {
    $Root = Split-Path -Parent $ScriptRoot
}
$VenvDir    = Join-Path $Root '.venv'
$VenvPython = Join-Path $VenvDir 'Scripts\python.exe'

function Test-Python311 {
    param(
        [Parameter(Mandatory = $true)][string]$Exe,
        [string[]]$Prefix = @()
    )
    & $Exe @Prefix -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' | Out-Null
    return ($LASTEXITCODE -eq 0)
}

# --- 1. Create .venv with the system Python, if missing ----------------------
if (Test-Path -LiteralPath $VenvPython) {
    Write-Host "==> venv already present: $VenvPython"
} else {
    $systemPython = $null
    $systemPrefix = @()

    $pythonCmd = Get-Command -Name 'python' -ErrorAction SilentlyContinue
    if ($null -ne $pythonCmd) {
        if (Test-Python311 -Exe $pythonCmd.Source) {
            $systemPython = $pythonCmd.Source
        }
    }
    if ($null -eq $systemPython) {
        $pyCmd = Get-Command -Name 'py' -ErrorAction SilentlyContinue
        if ($null -ne $pyCmd) {
            if (Test-Python311 -Exe $pyCmd.Source -Prefix @('-3')) {
                $systemPython = $pyCmd.Source
                $systemPrefix = @('-3')
            }
        }
    }
    if ($null -eq $systemPython) {
        Write-Host 'error: Python 3.11 or newer was not found on PATH.'
        Write-Host 'Install Python from https://www.python.org/downloads/windows/ (tick "Add python.exe to PATH"), then re-run this script.'
        exit 1
    }

    Write-Host "==> Creating venv at $VenvDir"
    & $systemPython @systemPrefix -m venv $VenvDir
    if ($LASTEXITCODE -ne 0) {
        Write-Host "error: 'python -m venv' failed with exit code $LASTEXITCODE."
        exit $LASTEXITCODE
    }
    if (-not (Test-Path -LiteralPath $VenvPython)) {
        Write-Host "error: venv creation did not produce $VenvPython."
        exit 1
    }
}

& $VenvPython --version
if ($LASTEXITCODE -ne 0) {
    Write-Host "error: $VenvPython --version failed with exit code $LASTEXITCODE."
    exit $LASTEXITCODE
}

# --- 2. Install freefall (editable) with dev extras into the venv ------------
Write-Host '==> Installing freefall (editable, dev extras): pip install -e ".[dev]"'
Push-Location -LiteralPath $Root
try {
    & $VenvPython -m pip install --disable-pip-version-check -e '.[dev]'
    $pipExit = $LASTEXITCODE
} finally {
    Pop-Location
}
if ($pipExit -ne 0) {
    Write-Host "error: pip install failed with exit code $pipExit."
    exit $pipExit
}

& $VenvPython -m freefall.cli --version | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Host 'error: the brain did not import after install; see the pip output above.'
    exit $LASTEXITCODE
}
Write-Host '    brain installed (pinned dependencies, editable)'

# --- 3. Next steps ------------------------------------------------------------
Write-Host ''
Write-Host 'Next steps (run from the fork root):'
Write-Host "  & `"$VenvPython`" -m freefall.cli doctor"
Write-Host "  powershell -ExecutionPolicy Bypass -File `"$Root\scripts\demo.ps1`""
Write-Host "  powershell -ExecutionPolicy Bypass -File `"$Root\scripts\run-brain.ps1`""
exit 0
