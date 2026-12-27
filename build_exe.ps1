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

& $PyInstaller `
    --noconfirm `
    --onefile `
    --windowed `
    --name NetDrop `
    --distpath $DistDir `
    --icon assets/netdrop.ico `
    --add-data "assets;assets" `
    --add-data "browser-extension;browser-extension" `
    --collect-data customtkinter `
    --collect-all customtkinter `
    --collect-all tkinterdnd2 `
    --collect-all pylibsrtp `
    --collect-binaries av `
    --collect-submodules aiortc `
    --collect-submodules pystray `
    --collect-all yt_dlp `
    --collect-data certifi `
    --hidden-import certifi `
    --collect-all webview `
    --collect-submodules clr_loader `
    --collect-submodules pythonnet `
    --hidden-import browser_view `
    --hidden-import browser_adblock `
    --hidden-import ubol_manager `
    --hidden-import filter_lists `
    --hidden-import ui_icons `
    --hidden-import license_manager `
    --hidden-import license_dialog `
    --hidden-import cryptography.hazmat.primitives.asymmetric.ed25519 `
    --hidden-import websockets.asyncio.server `
    --hidden-import websockets.asyncio.client `
    app.py

if ($LASTEXITCODE -ne 0) {
    throw "Échec de compilation PyInstaller (code $LASTEXITCODE)."
}

Write-Host "Build terminé : $(Join-Path $DistDir 'NetDrop.exe')" -ForegroundColor Green
