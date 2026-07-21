# build_and_push.ps1
# Builds and pushes all 6 EDES model containers from the EDES_container/ root context.
# Run from the EDES_container/ directory.

param(
    [string]$Registry = "",
    [string]$Tag = "1.0.0"
)

# Auto-detect registry from parent .env if not specified
if (-not $Registry) {
    $EnvFile = Join-Path $PSScriptRoot ".." "human-digital-twin" "Code" ".env"
    if (Test-Path $EnvFile) {
        $EnvContent = Get-Content $EnvFile | Where-Object { $_ -match "^REGISTRY_PORT=" }
        if ($EnvContent) {
            $Port = ($EnvContent -split "=")[1].Trim()
            $Registry = "localhost:${Port}"
            Write-Host "[INFO] Auto-detected registry: $Registry" -ForegroundColor Cyan
        }
    }
    if (-not $Registry) {
        $Registry = "localhost:5000"
        Write-Host "[INFO] Using default registry: $Registry" -ForegroundColor Cyan
    }
}

$Models = @(
    @{ Name = "edes-cgm-estimator";   Dockerfile = "edes-cgm-estimator/Dockerfile" },
    @{ Name = "edes-ogtt3-estimator"; Dockerfile = "edes-ogtt3-estimator/Dockerfile" },
    @{ Name = "edes-ogtt4-estimator"; Dockerfile = "edes-ogtt4-estimator/Dockerfile" },
    @{ Name = "edes-cgm-predictor";   Dockerfile = "edes-cgm-predictor/Dockerfile" },
    @{ Name = "edes-ogtt3-predictor"; Dockerfile = "edes-ogtt3-predictor/Dockerfile" },
    @{ Name = "edes-ogtt4-predictor"; Dockerfile = "edes-ogtt4-predictor/Dockerfile" }
)

$Failed = @()

foreach ($Model in $Models) {
    $ImageName = "$Registry/$($Model.Name):$Tag"
    Write-Host ""
    Write-Host "==> Building $ImageName" -ForegroundColor Green
    Write-Host "    Dockerfile: $($Model.Dockerfile)"

    docker build -f $Model.Dockerfile -t $ImageName .
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[ERROR] Build failed for $($Model.Name)" -ForegroundColor Red
        $Failed += $Model.Name
        continue
    }

    Write-Host "==> Pushing $ImageName" -ForegroundColor Green
    docker push $ImageName
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[ERROR] Push failed for $($Model.Name)" -ForegroundColor Red
        $Failed += $Model.Name
    }
}

Write-Host ""
if ($Failed.Count -eq 0) {
    Write-Host "[OK] All 6 EDES containers built and pushed successfully." -ForegroundColor Green
} else {
    Write-Host "[WARN] Failed containers: $($Failed -join ', ')" -ForegroundColor Yellow
    exit 1
}

Write-Host ""
Write-Host "Next steps:" -ForegroundColor Cyan
Write-Host "  1. POST ontology/ontology.json  to /ontology/upload"
Write-Host "  2. POST each manifest.json      to /model/upload  (x6)"
Write-Host "  3. POST workflow/service_manifest_*.json to /service/upload  (x3)"
Write-Host "     -- or use: ./start_demo.sh from the repo root"
