param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern("^\d+\.\d+\.\d+$")]
    [string]$Version,

    [string]$Notes = "Mise à jour NetDrop v$Version."
)

$ErrorActionPreference = "Stop"

$Root = $PSScriptRoot
$AppPy = Join-Path $Root "app.py"
$ExePath = Join-Path $Root "dist\NetDrop.exe"
$Tag = "v$Version"

Write-Host "==> Mise à jour de APP_VERSION vers $Version dans app.py" -ForegroundColor Cyan
$content = Get-Content -Path $AppPy -Raw -Encoding UTF8
$updated = [regex]::Replace($content, 'APP_VERSION\s*=\s*"[^"]+"', "APP_VERSION = `"$Version`"", 1)
if ($updated -eq $content -and $content -notmatch "APP_VERSION = `"$Version`"") {
    throw "Impossible de trouver APP_VERSION dans app.py"
}
[System.IO.File]::WriteAllText($AppPy, $updated, [System.Text.UTF8Encoding]::new($false))

Write-Host "==> Compilation de NetDrop.exe..." -ForegroundColor Cyan
& (Join-Path $Root "build_exe.ps1")
if (-not (Test-Path $ExePath)) {
    throw "Échec : $ExePath introuvable après compilation."
}

Write-Host "==> Commit et push vers GitHub (main)..." -ForegroundColor Cyan
Push-Location $Root
try {
    git add -A
    git commit -m "Release $Tag"
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Aucun changement supplémentaire à commiter (poursuite de la release)." -ForegroundColor Yellow
    }
    git push origin main
    if ($LASTEXITCODE -ne 0) { throw "Échec git push." }

    Write-Host "==> Création de la GitHub Release $Tag..." -ForegroundColor Cyan
    gh release create $Tag "$ExePath#NetDrop.exe" `
        --repo "Emmanuel-le-geek/NetDrop" `
        --title "NetDrop $Tag" `
        --notes $Notes
    if ($LASTEXITCODE -ne 0) { throw "Échec gh release create." }
} finally {
    Pop-Location
}

Write-Host "Release $Tag publiée avec succès !" -ForegroundColor Green
