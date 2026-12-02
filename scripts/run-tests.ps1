<#
.SYNOPSIS
  Run every unit/API test suite (no Docker needed), and optionally the end-to-end
  and resilience tests against the running docker compose stack.

.EXAMPLE
  ./scripts/run-tests.ps1            # unit + API tests for the library and every service
  ./scripts/run-tests.ps1 -E2E       # also play full games through http://localhost:8080
  ./scripts/run-tests.ps1 -E2E -Resilience   # also restart/kill containers mid-game
#>
param([switch]$E2E, [switch]$Resilience)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root ".venv/Scripts/python.exe"
if (-not (Test-Path $python)) {
    throw "Create the virtualenv first: python -m venv .venv; .venv\Scripts\python -m pip install -e libs/punchline-common pytest bcrypt websockets"
}

# Each service has its own `app` package, so each suite runs from its own folder.
$suites = @("libs/punchline-common") + (Get-ChildItem (Join-Path $root "services") -Directory |
    Where-Object { Test-Path (Join-Path $_.FullName "tests") } | ForEach-Object { "services/$($_.Name)" })
if ($E2E) { $suites += "tests/e2e:test_full_game.py"; $suites += "tests/e2e:test_accounts.py"; $suites += "tests/e2e:test_ai_players.py" }
if ($Resilience) { $suites += "tests/e2e:test_resilience.py" }

$failed = @()
foreach ($suite in $suites) {
    $dir, $target = $suite.Split(":")
    if (-not $target) { $target = "tests" }
    Write-Host "==> $dir" -ForegroundColor Cyan
    Push-Location (Join-Path $root $dir)
    try {
        & $python -m pytest -q -p no:cacheprovider $target
        if ($LASTEXITCODE -ne 0) { $failed += $dir }
    }
    finally { Pop-Location }
}

if ($failed) {
    Write-Host "`nFAILED: $($failed -join ', ')" -ForegroundColor Red
    exit 1
}
Write-Host "`nAll $($suites.Count) suites passed." -ForegroundColor Green
