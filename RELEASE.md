# Publier une nouvelle version de NetDrop

Ce guide décrit la procédure pour publier une mise à jour (`v1.0.1`, `v1.1.0`, `v2.0.0`, etc.) afin que tous les utilisateurs reçoivent automatiquement l'alerte de mise à jour dans NetDrop.

## Option 1 — Script automatique (recommandé)

Depuis la racine du dépôt, exécutez :

```powershell
powershell -ExecutionPolicy Bypass -File .\publish_release.ps1 -Version "1.0.1" -Notes "Corrections de bugs et améliorations de stabilité."
```

Ce script effectue automatiquement :
1. La mise à jour de `APP_VERSION` dans `app.py` ;
2. La compilation de `dist\NetDrop.exe` via `build_exe.ps1` ;
3. Le `git add`, `git commit` et `git push origin main` ;
4. La création de la GitHub Release `v1.0.1` avec `dist\NetDrop.exe` attaché en téléchargement direct.

## Option 2 — Procédure manuelle

1. Modifiez `APP_VERSION` dans `app.py` :
   ```python
   APP_VERSION = "1.0.1"
   ```
2. Compilez l'exécutable autonome :
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\build_exe.ps1
   ```
3. Vérifiez le lancement de `dist\NetDrop.exe`.
4. Commitez et poussez sur `main` :
   ```powershell
   git add app.py
   git commit -m "Release v1.0.1"
   git push origin main
   ```
5. Créez la release GitHub et attachez `NetDrop.exe` :
   ```powershell
   gh release create v1.0.1 "dist\NetDrop.exe#NetDrop.exe" `
       --repo Emmanuel-le-geek/NetDrop `
       --title "NetDrop v1.0.1" `
       --notes "Notes de version ici."
   ```

Dès que la release est publiée, les clients NetDrop en version précédente détectent automatiquement la nouvelle version via `https://api.github.com/repos/Emmanuel-le-geek/NetDrop/releases/latest`.
