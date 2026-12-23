# Publier une nouvelle version de NetDrop (Inno Setup)

Ce guide décrit la procédure en **1 seule étape** pour générer `NetDrop.exe`, compiler l'installeur `NetDrop_Setup.exe` avec Inno Setup et publier la GitHub Release.

## Publication en 1 étape (recommandé)

```powershell
powershell -ExecutionPolicy Bypass -File .\publish_release.ps1 -Version "1.3.1" -Notes "Corrections de bugs et améliorations."
```

Ce script effectue automatiquement :
1. La mise à jour synchronisée de `APP_VERSION` dans `app.py` et `#define AppVersion` dans `NetDrop.iss` (avec vérification anti-boucle que le tag correspond bien à `APP_VERSION`) ;
2. La compilation de `dist\NetDrop.exe` via PyInstaller (`build_exe.ps1`) ;
3. La compilation de `dist\NetDrop_Setup.exe` via Inno Setup (`ISCC.exe /DAppVersion=... NetDrop.iss`) ;
4. Le `git add`, `git commit` et `git push origin main` ;
5. La création de la GitHub Release `vX.Y.Z` et l'upload fiable de `dist\NetDrop_Setup.exe` (via `curl.exe` HTTP/1.1).

## Prérequis
- Python `.venv` configuré (`pip install -r requirements.txt`)
- Inno Setup 6 (`ISCC.exe`)
- GitHub CLI (`gh`) authentifié sur le compte `Emmanuel-le-geek`

Dès la publication terminée, le push du tag `vX.Y.Z` déclenche automatiquement :
- `.github/workflows/build-macos.yml`, qui compile et attache à la même Release :
  - `NetDrop-macOS-arm64.dmg` (Mac Apple Silicon M1/M2/M3/M4)
  - `NetDrop-macOS-x86_64.dmg` (Mac Intel)
- `.github/workflows/build-android.yml`, qui compile, signe et attache à la même Release :
  - `NetDrop.apk` (Android, client Capacitor + WebRTC)

Les clients Windows existants détectent automatiquement `NetDrop_Setup.exe` via `https://api.github.com/repos/Emmanuel-le-geek/NetDrop/releases/latest` (installation silencieuse), les clients macOS téléchargent et ouvrent automatiquement le `.dmg` adapté à leur architecture, et l'application Android affiche un bandeau de téléchargement direct pour `NetDrop.apk`.
