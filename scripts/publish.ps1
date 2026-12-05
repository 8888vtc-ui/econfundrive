<#
.SYNOPSIS
  Build, verifie, commit et push automatiquement ECOFUNDRIVE sur origin/main.
.EXAMPLE
  .\scripts\publish.ps1
  .\scripts\publish.ps1 -Message "feat: mise a jour tarifs ete"
  .\scripts\publish.ps1 -SkipAudits
#>
param(
    [string]$Message = "",
    [switch]$SkipAudits
)

$ErrorActionPreference = "Stop"

# Se placer a la racine du projet
$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
Set-Location $RepoRoot

Write-Host "`n=== 1/4 BUILD ASTRO PRODUCTION ===" -ForegroundColor Cyan
$env:ASTRO_TELEMETRY_DISABLED = "1"
npx astro build
if ($LASTEXITCODE -ne 0) {
    Write-Error "Echec du build Astro. Push annule."
    exit 1
}

if (-not $SkipAudits) {
    Write-Host "`n=== 2/4 AUDITS PLAYWRIGHT (SEO + NAVIGATION) ===" -ForegroundColor Cyan
    python scripts/audit_seo_playwright.py
    if ($LASTEXITCODE -ne 0) {
        Write-Error "Echec de l'audit SEO Playwright. Push annule."
        exit 1
    }
    python scripts/audit_navigation_links.py
    if ($LASTEXITCODE -ne 0) {
        Write-Error "Echec de l'audit Navigation Playwright. Push annule."
        exit 1
    }
} else {
    Write-Host "`n=== 2/4 AUDITS IGNORES (-SkipAudits) ===" -ForegroundColor Yellow
}

Write-Host "`n=== 3/4 GIT ADD & COMMIT ===" -ForegroundColor Cyan
git add -A
git reset -q -- playwright-audit playwright-seo-audit playwright-nav-audit 2>$null

git diff --cached --quiet
if ($LASTEXITCODE -eq 0) {
    Write-Host "Aucune modification a commiter. Tout est deja a jour." -ForegroundColor Green
    exit 0
}

if ([string]::IsNullOrWhiteSpace($Message)) {
    $ts = Get-Date -Format "yyyy-MM-dd HH:mm"
    $Message = "chore: mise a jour ECOFUNDRIVE ($ts)"
}

git commit -m $Message
if ($LASTEXITCODE -ne 0) {
    Write-Error "Echec du commit Git."
    exit 1
}

Write-Host "`n=== 4/4 GIT PUSH ORIGIN MAIN ===" -ForegroundColor Cyan
git push origin main
if ($LASTEXITCODE -ne 0) {
    Write-Error "Echec du push GitHub."
    exit 1
}

Write-Host "`n✅ Publication terminee avec succes sur origin/main !" -ForegroundColor Green
