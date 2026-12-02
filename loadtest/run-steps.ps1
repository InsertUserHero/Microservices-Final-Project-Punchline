<#
.SYNOPSIS
  Run one load-test configuration (one "run") as a series of load steps, saving Locust's CSV and
  HTML results for each step under loadtest/results/<Run>/.

  One Locust user is one room of 8 players, so -Rooms 5,10,20,30,40 means 40 to 320 players.
  Locust cannot fork on Windows, so this starts a master plus -Workers worker processes.

.EXAMPLE
  # Local smoke test against docker compose (1 and 2 rooms, 45 s each)
  ./loadtest/run-steps.ps1 -Target http://localhost:8080 -Run local-smoke -Rooms 1,2 -StepSeconds 45 -Workers 0

.EXAMPLE
  # Cloud run A: input and scoring fixed at 1 replica (see loadtest/README.md for the setup commands)
  ./loadtest/run-steps.ps1 -Target http://<cluster-ip> -Run A-1-replica -Kube
#>
param(
    [Parameter(Mandatory)] [string]$Target,
    [Parameter(Mandatory)] [string]$Run,
    [int[]]$Rooms = @(5, 10, 20, 30, 40),
    [int]$StepSeconds = 120,
    [int]$CooldownSeconds = 30,
    [int]$Workers = 4,
    [double]$SpawnRate = 2,
    [int]$PlayersPerRoom = 8,
    [int]$Audience = 0,
    [switch]$Kube       # also save kubectl replicas, pod CPU/memory and HPA state after each step
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$locust = Join-Path $root ".venv/Scripts/locust.exe"
$locustfile = Join-Path $PSScriptRoot "locustfile.py"
if (-not (Test-Path $locust)) {
    throw "Locust is not installed: .venv\Scripts\python -m pip install -r loadtest\requirements.txt"
}
$Target = $Target.TrimEnd("/")
$out = Join-Path $PSScriptRoot "results/$Run"
New-Item -ItemType Directory -Force $out | Out-Null

# Fail fast if the target is not reachable.
try { Invoke-WebRequest "$Target/api/rooms/docs" -UseBasicParsing -TimeoutSec 10 | Out-Null }
catch { throw "Cannot reach $Target ($($_.Exception.Message))" }

function Invoke-Kubectl([string[]]$kubeArgs) {
    # kubectl writes notes such as "No resources found" (e.g. no HPA during runs A-C) to stderr;
    # in Windows PowerShell that must not count as an error.
    $ErrorActionPreference = "Continue"
    (& kubectl @kubeArgs 2>&1 | ForEach-Object {
        if ($_ -is [System.Management.Automation.ErrorRecord]) { $_.Exception.Message } else { "$_" }
    }) -join "`n"
}

function Save-Kube([string]$prefix) {
    if (-not $Kube) { return }
    $lines = @("# $(Get-Date -Format o)", "",
               "## kubectl get deploy", (Invoke-Kubectl @("get", "deploy", "-n", "punchline")), "",
               "## kubectl get hpa", (Invoke-Kubectl @("get", "hpa", "-n", "punchline")), "",
               "## kubectl top pods", (Invoke-Kubectl @("top", "pods", "-n", "punchline")))
    $lines | Set-Content -Encoding utf8 "$prefix-kube.txt"
}

$common = @("-f", $locustfile, "--host", $Target, "--players-per-room", $PlayersPerRoom, "--audience", $Audience,
            "--loglevel", "WARNING")
$meta = [ordered]@{ run = $Run; target = $Target; players_per_room = $PlayersPerRoom; audience = $Audience;
                    step_seconds = $StepSeconds; workers = $Workers; steps = @() }

foreach ($n in $Rooms) {
    $players = $n * ($PlayersPerRoom + $Audience)
    $prefix = Join-Path $out ("rooms-{0:d3}" -f $n)
    Write-Host "==> $Run : $n rooms ($players simulated people) for $StepSeconds s" -ForegroundColor Cyan
    Save-Kube "$prefix-before"
    $started = Get-Date

    $stepArgs = $common + @("--headless", "-u", $n, "-r", $SpawnRate, "-t", "${StepSeconds}s",
                            "--csv", $prefix, "--html", "$prefix.html", "--only-summary", "--stop-timeout", "5")
    $workerProcs = @()
    if ($Workers -gt 0) {
        $stepArgs += @("--master", "--expect-workers", $Workers, "--expect-workers-max-wait", 60)
        # Start-Process does not quote arguments, and this repo's path has spaces: quote them here.
        $workerArgs = ($common + @("--worker", "--master-host", "127.0.0.1")) |
            ForEach-Object { if ("$_" -match '\s') { '"' + $_ + '"' } else { "$_" } }
        for ($w = 0; $w -lt $Workers; $w++) {
            $workerProcs += Start-Process -FilePath $locust -WindowStyle Hidden -PassThru `
                -ArgumentList ($workerArgs -join " ")
        }
    }
    # Locust prints its summary on stderr; in Windows PowerShell that must not count as an error.
    $ErrorActionPreference = "Continue"
    & $locust @stepArgs 2>&1 |
        ForEach-Object { if ($_ -is [System.Management.Automation.ErrorRecord]) { $_.Exception.Message } else { "$_" } } |
        Where-Object { $_ -and $_ -ne "System.Management.Automation.RemoteException" } | Tee-Object -FilePath "$prefix-console.txt" | Select-Object -Last 14
    $ErrorActionPreference = "Stop"
    $workerProcs | Where-Object { -not $_.HasExited } | Stop-Process -Force -ErrorAction SilentlyContinue

    Save-Kube "$prefix-after"
    $meta.steps += [ordered]@{ rooms = $n; players = $players; started = $started.ToString("o"); ended = (Get-Date).ToString("o") }
    $meta | ConvertTo-Json -Depth 4 | Set-Content -Encoding utf8 (Join-Path $out "meta.json")

    if ($n -ne $Rooms[-1]) {
        # Rooms from the step that just ended play out their timers with nobody answering; let them drain.
        Write-Host "    cooling down for $CooldownSeconds s"
        Start-Sleep -Seconds $CooldownSeconds
    }
}
Write-Host "`nDone. Results in $out. Chart every run with: .venv\Scripts\python loadtest\analyze.py" -ForegroundColor Green
