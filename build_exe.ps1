# Script de compilation PyInstaller pour NetDrop.exe
param(
    [string]$DistDir = (Join-Path $PSScriptRoot "dist")
)

$ErrorActionPreference = "Stop"

$Python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
$PyInstaller = Join-Path $PSScriptRoot ".venv\Scripts\pyinstaller.exe"

if (-not (Test-Path $PyInstaller)) {
    throw "PyInstaller introuvable dans .venv. Exécutez d'abord: pip install -r requirements.txt"
}

if (-not (Test-Path (Join-Path $PSScriptRoot "assets\netdrop.ico"))) {
    & $Python (Join-Path $PSScriptRoot "generate_icon.py")
}

Write-Host "==> Vérification P2P WebRTC bidirectionnelle obligatoire (Android <-> PC)..." -ForegroundColor Cyan
& $Python (Join-Path $PSScriptRoot "tests\test_p2p_bidirectional.py")
if ($LASTEXITCODE -ne 0) {
    throw "Échec du test P2P bidirectionnel obligatoire (code $LASTEXITCODE) — build annulé."
}

& $PyInstaller `
    --noconfirm `
    --distpath $DistDir `
    (Join-Path $PSScriptRoot "NetDrop.spec")

if ($LASTEXITCODE -ne 0) {
    throw "Échec de compilation PyInstaller (code $LASTEXITCODE)."
}

$OutExe = Join-Path $DistDir "NetDrop\NetDrop.exe"
$ThemeDir = Join-Path $DistDir "NetDrop\_internal\customtkinter\assets\themes"
if (-not (Test-Path $OutExe)) {
    throw "Exécutable introuvable après build : $OutExe"
}
if (-not (Test-Path (Join-Path $ThemeDir "blue.json"))) {
    throw "Thèmes CustomTkinter manquants dans : $ThemeDir"
}

Write-Host "Build --onedir terminé : $OutExe" -ForegroundColor Green
Write-Host "Thèmes CustomTkinter vérifiés : $ThemeDir" -ForegroundColor Green
