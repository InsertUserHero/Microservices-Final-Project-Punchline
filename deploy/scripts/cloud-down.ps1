<#
.SYNOPSIS
  Tear down everything Punchline runs on DigitalOcean, so nothing keeps billing.
  Deletes: the Kubernetes cluster, its nodes, the load balancer and Kafka's volume.
  Keeps:   container images on ghcr.io, the free MongoDB Atlas cluster, your local secrets/.

.EXAMPLE
  ./deploy/scripts/cloud-down.ps1            # asks you to type the cluster name
  ./deploy/scripts/cloud-down.ps1 -Force     # no prompt
#>
param(
    [string]$ClusterName = "punchline",
    [switch]$Force
)

$ErrorActionPreference = "Stop"

function Test-Native([scriptblock]$cmd) {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try { & $cmd *> $null; return ($LASTEXITCODE -eq 0) }
    finally { $ErrorActionPreference = $previous }
}

if (-not $Force) {
    $answer = Read-Host "This deletes cluster '$ClusterName', its load balancer and Kafka volume. Type the cluster name to confirm"
    if ($answer -ne $ClusterName) { Write-Host "Cancelled."; exit 1 }
}

if (Test-Native { doctl kubernetes cluster get $ClusterName }) {
    Write-Host "==> Deleting the punchline namespace (removes the load balancer and volume first)" -ForegroundColor Cyan
    doctl kubernetes cluster kubeconfig save $ClusterName
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    kubectl delete namespace punchline --wait=true --timeout=300s
    $ErrorActionPreference = $previous

    Write-Host "==> Deleting cluster '$ClusterName' and any resources still attached to it" -ForegroundColor Cyan
    doctl kubernetes cluster delete $ClusterName --dangerous --force
    if ($LASTEXITCODE -ne 0) { throw "cluster delete failed; check the DigitalOcean control panel" }
}
else {
    Write-Host "Cluster '$ClusterName' does not exist; checking for leftovers only."
}

Write-Host "`n==> Leftover check (both lists should be empty of punchline resources)" -ForegroundColor Cyan
Write-Host "Load balancers:"
doctl compute load-balancer list --format ID,Name,IP,Status
Write-Host "Volumes:"
doctl compute volume list --format ID,Name,Size,DropletIDs
Write-Host "Clusters:"
doctl kubernetes cluster list --format ID,Name,Status
Write-Host "`nDelete any leftover punchline load balancer or volume with:"
Write-Host "  doctl compute load-balancer delete <id> --force"
Write-Host "  doctl compute volume delete <id> --force"
