<#
.SYNOPSIS
  Build every deployable service image and push it to GitHub Container Registry.

.EXAMPLE
  ./deploy/scripts/build-push.ps1 -Owner my-github-user -Tag v1

  Log in first:  docker login ghcr.io -u <github-user>   (password = a GitHub token with write:packages)
#>
param(
    [Parameter(Mandatory = $true)][string]$Owner,
    [string]$Tag = "v1",
    # Defaults to every service that has a manifest in deploy/k8s/services/
    [string[]]$Services
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$Owner = $Owner.ToLower()   # ghcr.io image names must be lowercase

if (-not $Services) {
    $Services = Get-ChildItem (Join-Path $root "deploy/k8s/services/*.yaml") | ForEach-Object { $_.BaseName }
}

Push-Location $root
try {
    foreach ($svc in $Services) {
        $image = "ghcr.io/$Owner/punchline-${svc}:$Tag"
        # Python services share one Dockerfile; front ends bring their own.
        $dockerfile = "services/$svc/Dockerfile"
        $buildArgs = @()
        if (-not (Test-Path $dockerfile)) {
            $dockerfile = "services/Dockerfile.python"
            $buildArgs = @("--build-arg", "SERVICE=$svc")
        }
        Write-Host "==> building $image" -ForegroundColor Cyan
        docker build --platform linux/amd64 -f $dockerfile @buildArgs -t $image .
        if ($LASTEXITCODE -ne 0) { throw "docker build failed for $svc" }
        docker push $image
        if ($LASTEXITCODE -ne 0) { throw "docker push failed for $svc (did you run 'docker login ghcr.io'?)" }
    }
    Write-Host "Pushed $($Services.Count) image(s) with tag $Tag." -ForegroundColor Green
}
finally {
    Pop-Location
}
