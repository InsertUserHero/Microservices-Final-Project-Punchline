<#
.SYNOPSIS
  Create (or reuse) the DigitalOcean Kubernetes cluster and deploy Punchline to it.
  Safe to run again: every step skips or updates what already exists.

.EXAMPLE
  ./deploy/scripts/cloud-up.ps1 -GhcrOwner my-github-user
  ./deploy/scripts/cloud-up.ps1 -GhcrOwner my-github-user -Tag v2            # redeploy new images
  ./deploy/scripts/cloud-up.ps1 -GhcrOwner my-github-user -SkipBuild         # images already pushed
#>
param(
    [Parameter(Mandatory = $true)][string]$GhcrOwner,
    [string]$Tag = "v1",
    [string]$ClusterName = "punchline",
    [string]$Region = "nyc3",
    [int]$NodeCount = 2,
    [string]$NodeSize = "s-2vcpu-4gb",
    [switch]$SkipBuild
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$GhcrOwner = $GhcrOwner.ToLower()

function Write-Step([string]$text) { Write-Host "`n==> $text" -ForegroundColor Cyan }

function Invoke-Checked([string]$what, [scriptblock]$cmd) {
    & $cmd
    if ($LASTEXITCODE -ne 0) { throw "$what failed (exit code $LASTEXITCODE)" }
}

# True when a native command succeeds; its output is discarded.
function Test-Native([scriptblock]$cmd) {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try { & $cmd *> $null; return ($LASTEXITCODE -eq 0) }
    finally { $ErrorActionPreference = $previous }
}

Push-Location $root
try {
    Write-Step "Checking tools and local secrets"
    foreach ($tool in "doctl", "kubectl", "docker") {
        if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { throw "$tool is not installed (CLOUD_SETUP.md, step 1)." }
    }
    if (-not (Test-Path "secrets/jwt_private.pem")) { throw "secrets/jwt_private.pem missing: run 'python scripts/gen_keys.py' (CLOUD_SETUP.md, step 4)." }
    if (-not (Test-Path "secrets/cloud.env")) { throw "secrets/cloud.env missing: copy deploy/cloud.env.example and fill it in (CLOUD_SETUP.md, step 4)." }

    $services = Get-ChildItem "deploy/k8s/services/*.yaml" | ForEach-Object { $_.BaseName }

    Write-Step "Cluster '$ClusterName'"
    if (Test-Native { doctl kubernetes cluster get $ClusterName }) {
        Write-Host "Cluster exists; saving its kubeconfig."
        Invoke-Checked "doctl kubeconfig save" { doctl kubernetes cluster kubeconfig save $ClusterName }
    }
    else {
        Write-Host "Creating $NodeCount x $NodeSize nodes in $Region. This takes 5-10 minutes."
        Invoke-Checked "doctl cluster create" {
            doctl kubernetes cluster create $ClusterName --region $Region --version latest --count $NodeCount --size $NodeSize --wait
        }
    }

    if (-not (Test-Native { kubectl get gatewayclass cilium })) {
        Write-Warning "GatewayClass 'cilium' not found. Routing will not get a public IP; see CLOUD_SETUP.md, Troubleshooting."
    }

    if (-not $SkipBuild) {
        Write-Step "Building and pushing images ($Tag)"
        & (Join-Path $PSScriptRoot "build-push.ps1") -Owner $GhcrOwner -Tag $Tag -Services $services
    }

    Write-Step "Pointing deploy/k8s/kustomization.yaml at ghcr.io/$GhcrOwner (tag $Tag)"
    $kustomization = Join-Path $root "deploy/k8s/kustomization.yaml"
    $text = [IO.File]::ReadAllText($kustomization)
    $head = $text.Substring(0, $text.IndexOf("images:"))
    $images = "images:`n"
    foreach ($svc in $services) {
        $images += "  - name: punchline/$svc`n    newName: ghcr.io/$GhcrOwner/punchline-$svc`n    newTag: $Tag`n"
    }
    [IO.File]::WriteAllText($kustomization, $head + $images, (New-Object System.Text.UTF8Encoding($false)))

    Write-Step "Namespace and secrets"
    Invoke-Checked "namespace" { kubectl apply -f deploy/k8s/namespace.yaml }
    Invoke-Checked "jwt secret" {
        kubectl create secret generic punchline-jwt -n punchline --from-file=jwt_private.pem=secrets/jwt_private.pem --dry-run=client -o yaml | kubectl apply -f -
    }
    Invoke-Checked "app secrets" {
        kubectl create secret generic punchline-secrets -n punchline --from-env-file=secrets/cloud.env --dry-run=client -o yaml | kubectl apply -f -
    }

    Write-Step "Kafka (broker + topics)"
    Invoke-Checked "kafka-scripts configmap" {
        kubectl create configmap kafka-scripts -n punchline --from-file=scripts/create_topics.sh --dry-run=client -o yaml | kubectl apply -f -
    }
    Invoke-Checked "kafka apply" { kubectl apply -f deploy/k8s/kafka.yaml }
    Invoke-Checked "kafka rollout" { kubectl rollout status statefulset/kafka -n punchline --timeout=300s }
    Invoke-Checked "topic job" { kubectl wait --for=condition=complete job/kafka-create-topics -n punchline --timeout=300s }

    Write-Step "metrics-server (needed by the HPA and the dashboard Pods page)"
    if (Test-Native { kubectl get deployment metrics-server -n kube-system }) {
        Write-Host "Already installed."
    }
    else {
        Invoke-Checked "metrics-server" { kubectl apply -f https://github.com/kubernetes-sigs/metrics-server/releases/latest/download/components.yaml }
    }

    Write-Step "Services and routing"
    Invoke-Checked "kubectl apply -k" { kubectl apply -k deploy/k8s }
    foreach ($svc in $services) {
        Invoke-Checked "rollout $svc" { kubectl rollout status "deployment/$svc" -n punchline --timeout=300s }
    }

    Write-Step "Waiting for the load balancer IP (can take a few minutes)"
    $ip = ""
    for ($i = 0; $i -lt 60 -and -not $ip; $i++) {
        $ip = kubectl get gateway punchline -n punchline -o "jsonpath={.status.addresses[0].value}"
        if (-not $ip) { Start-Sleep -Seconds 5 }
    }
    if ($ip) {
        Write-Host "`nPunchline is up:" -ForegroundColor Green
        Write-Host "  Play:       http://$ip/   (players join on their phones with the room code)"
        Write-Host "  Dashboard:  http://$ip/admin/"
        Write-Host "  API docs:   http://$ip/api/<service>/docs, e.g. http://$ip/api/rooms/docs"
        Write-Host "`nNext (first time only): seed prompts and create an admin, CLOUD_SETUP.md step 6."
    }
    else {
        Write-Warning "No IP yet. Check: kubectl get gateway punchline -n punchline"
    }
}
finally {
    Pop-Location
}
