# Checklist obligatoire avant toute release NetDrop

- [ ] **Test P2P bidirectionnel obligatoire** : exécuter `.venv\Scripts\python.exe tests\test_p2p_bidirectional.py`
  - Android → PC : `datachannel_open`, candidats distants SDP non vides (zéro `remote=[aucun]`), SHA-256 identique.
  - PC → Android : `datachannel_open`, candidats distants SDP non vides (zéro `remote=[aucun]`), SHA-256 identique.
  - Validation Node.js de `web-mobile/p2p_client.js` (extraction `a=candidate:`, tampon `_earlyIce`, types `ice_candidate` / `ice-candidate` / `candidate`).
  - Test Chromium headless réel ↔ `P2PEngine` PC (exécuté automatiquement sur les machines équipées de Chrome/Edge).
- [ ] **Règles pare-feu Windows** : `NetDrop.iss` configure les règles TCP+UDP entrantes/sortantes (`profile=private,public`) pour `{app}\NetDrop.exe` et UDP 47892.
- [ ] **Tests de non-régression** : `test_p2p.py`, `test_v291_private_tab_exe.py`, `test_customer_service.py`, `test_android_external_links.py`, `test_release_pipeline.py`, `test_license_system.py`, `test_map_navigation.py`.
- [ ] **Assets Release** : seul `NetDrop_Setup.exe` est publié pour Windows (jamais de `NetDrop.exe` portable). Toutes les plateformes (`NetDrop_Setup.exe`, `NetDrop.apk`, `NetDrop-macOS-arm64.dmg`, `NetDrop-macOS-x86_64.dmg`) sont présentes sur la release.
- [ ] **Zéro secret commité**, zéro mention d'IA dans les textes utilisateur, zéro emoji dans `web-mobile/index.html`.
