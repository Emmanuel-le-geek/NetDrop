# Publier une nouvelle version de NetDrop

Ce guide décrit le pipeline unifié de publication multiplateforme pour **Windows**, **Android** et **macOS**.

## Règles garanties par le pipeline
- **Windows** : le dossier local `--onedir` (`dist\NetDrop\NetDrop.exe` + `_internal\`) reste strictement local pour le développeur. **Seul `NetDrop_Setup.exe` est uploadé** sur GitHub Releases (contrôlé par `scripts/release_assets_guard.py`).
- **Toutes les plateformes sur chaque release** : chaque release `vX.Y.Z` contient :
  - `NetDrop_Setup.exe` (Windows)
  - `NetDrop.apk` (Android)
  - `NetDrop-macOS-arm64.dmg` (Mac Apple Silicon)
  - `NetDrop-macOS-x86_64.dmg` (Mac Intel)
- **Report automatique (`carry-over`)** : si une release est lancée pour une seule plateforme, les assets manquants des autres plateformes sont automatiquement repris depuis la release stable précédente (avec mention dans la section *Assets repris automatiquement*).
- **Notes UTF-8 propres** : toutes les créations/mises à jour de notes utilisent `--notes-file` (UTF-8 sans BOM) afin d'éviter tout bug d'échappement des caractères spéciaux.
- **Test P2P bidirectionnel obligatoire** : `tests/test_p2p_bidirectional.py` (Android → PC et PC → Android, SHA-256 vérifié, zéro `remote=[aucun]`) s'exécute automatiquement et bloque le build / la release en cas d'échec (localement dans `build_exe.ps1` et `publish_release.ps1`, et en CI dans le job `test-p2p` de `.github/workflows/release.yml`). Voir aussi `RELEASE_CHECKLIST.md`.

## Publication par tag Git (recommandé)
Pousser un tag `vX.Y.Z` déclenche automatiquement le workflow unifié `.github/workflows/release.yml`, qui :
1. crée la release unique `vX.Y.Z` (si absente) via `--notes-file` ;
2. compile et attache `NetDrop_Setup.exe`, `NetDrop.apk`, `NetDrop-macOS-arm64.dmg` et `NetDrop-macOS-x86_64.dmg` à la même release ;
3. exécute `scripts/release_assets_guard.py carry-over` en fin de pipeline si une plateforme a échoué ou a été exclue.

## Publication Windows locale
```powershell
powershell -ExecutionPolicy Bypass -File .\publish_release.ps1 -Version "2.10.0" -NotesFile ".\notes.md"
```
(Accepte aussi `-Notes "..."` qui est écrit dans un fichier temporaire UTF-8 passé via `--notes-file`, et `-CarryOver:$true` par défaut.)

## Mises à jour automatiques côté clients
- **Windows / macOS (`app.py`)** et **Android (`web-mobile/app.js`)** interrogent `/releases/latest`, puis parcourent automatiquement les releases récentes (`GET /repos/.../releases`) si l'asset de leur plateforme venait à manquer sur la dernière release.
- Windows télécharge et exécute **uniquement `NetDrop_Setup.exe`**.
