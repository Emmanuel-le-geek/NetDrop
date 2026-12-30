---
trigger: always_on
description: Règles anti-régression permanentes NetDrop — correctifs verrouillés et procédure obligatoire avant toute modification.
---

# Règles Anti-Régression Permanentes — NetDrop

> Ce fichier est la source de vérité des correctifs verrouillés de NetDrop.
> Un miroir synchronisé est maintenu à la racine dans [PROTECTED_FIXES.md](PROTECTED_FIXES.md).

## 1. Règles de travail strictes

1. **Lire avant d'éditer :** avant toute modification de code, de configuration, de script de build ou de documentation, lire `.agent/rules/anti-regression.md` (ou `PROTECTED_FIXES.md`).
2. **Modifications ciblées uniquement :** ne jamais réécrire un fichier complet lorsqu'une édition ciblée suffit.
3. **Périmètre strict :** ne jamais toucher à un module, un fichier ou une plateforme hors du périmètre explicitement demandé.
4. **Confidentialité & présentation utilisateur :** zéro secret commité ; aucune mention d'IA ni de noms techniques internes dans les textes visibles par l'utilisateur (`app.py`, `web-mobile/`, `docs/`, `README.md`).

---

## 2. Correctifs verrouillés à ne JAMAIS casser

### A. Navigateur PC — Anti-pub & miniatures YouTube
**Fichiers :** `security_shield.py`, `browser_adblock.py`, `browser_view.py`
- Liste blanche stricte par nom d'hôte (**AVANT** toute règle mot-clé/regex) pour `ytimg.com`, `*.ytimg.com`, `*.ggpht.com`, `*.googlevideo.com`, `*.googleusercontent.com` via `is_youtube_media_whitelisted_url`, `is_youtube_essential_url` et `is_youtube_media_safe_url`.
- Préservation intégrale des paramètres signés `sqp` et `rs` dans `strip_tracking_params` (ne jamais retirer de paramètres sur les miniatures et flux médias).
- Fast-path zéro-COM dans `_patched_web_resource_request`, `_patched_web_resource_response` et `_on_resp_received`.
- Carve-out `isYouTubePage()` dans `applyPageLock()` et reprise automatique `recoverYouTubeThumbnails()`.

### B. Navigateur PC — Persistance des permissions (Notifications, Caméra, Micro)
**Fichiers :** `browser_view.py`
- Normalisation stricte de l'origine par `_normalize_origin` / `normalize_site_origin` (`scheme://host[:port]` en minuscules, ports par défaut `80`/`443` retirés, sans chemin ni slash final).
- Stockage persistant JSON dans `SitePermissionsStore`.
- Triple synchronisation via `apply_origin_permissions_to_webview` :
  1. `SetPermissionStateAsync` sur le profil WebView2 ;
  2. `SavesInProfile = True` et `Handled = True` dans les handlers `PermissionRequested` ;
  3. Synchronisation CDP (`Browser.grantPermissions` / `Browser.resetPermissions`).

### C. Navigateur PC — Chargement initial multi-sites & Anti-deadlock WebView2 STA
**Fichiers :** `browser_view.py`, `browser_adblock.py`, `security_shield.py`
- Ne jamais appeler `window.evaluate_js(...)` en synchrone dans `_cmd_loop()` ni accéder au COM hors thread STA dans `_on_loaded()` — toujours passer par `_run_on_tab_ui` / `_exec_js_nonblocking`.
- Conserver une seule navigation initiale différée (`_defer_initial_nav`) après installation de tous les handlers, scripts et permissions.
- Utiliser `PerformanceObserver` passif (zéro monkey-patch de `window.fetch` / `XMLHttpRequest`).
- Conserver la liste blanche Meta first-party (`isMetaAppPage()`).

### D. Carte 3D Android — Recherche, Clavier, GPS anti-recul, Heading-Up 3D & Trafic
**Fichiers :** `web-mobile/map_nav.js`, `web-mobile/styles.css`
- **Recherche Libreville :** `DEFAULT_CENTER` = `Libreville, Gabon` (`LIBREVILLE_RADIUS_M`), résultats locaux instantanés (`"Awen"` → `Awendjé`, `"Avor"` → `Avorbam`) et timeouts 4G stricts sur Photon/Nominatim.
- **Overlay clavier :** `body.map-search-focused` masque `.tab-bar` (`display: none !important;`) et les FABs afin que la barre d'onglets ne remonte jamais avec le clavier, complété par le filet de sécurité `@media (max-height: 480px)`.
- **Filtrage GPS anti-saut arrière :** `isAberrantGpsFix` (rejette précision `> 50 m` et sauts `> 120 m` en `< 1,5 s`), progression monotone `progressAlongDist` (`proj.alongDist >= progressAlongDist && (proj.alongDist - progressAlongDist) <= 450`), et verrouillage boulevard `evaluateHighwayMapMatch` (`40 m` / `35°`).
- **Mode 3D Heading-Up :** `computeRelativeCarAngle(routeHeading, cameraBearing)` renvoie `0°` quand la caméra suit le cap ; le `Marker` utilise `rotationAlignment: "map"` et `pitchAlignment: "map"` ; le SVG `createCarMarkerEl()` est orienté vers le haut (phares avant en haut `y="7.8"`, feux arrière rouges `#DC2626` en bas `y=46.2..49.4`).
- **Couche trafic visible :** `LAYER_TRAFFIC_TILES`, `LAYER_ROUTE_TRAFFIC_SEGMENTS`, `buildRouteTrafficOverlayFeatures` (segments orange `#F59E0B` / rouge `#EF4444`) et badge trafic persistant (`resolvePersistentTrafficBadge` / `resolveSafeTrafficStatus`).

### E. Distribution, Releases & Site officiel
**Fichiers :** `docs/`, `README.md`, `.github/workflows/`
- Ne **JAMAIS** exposer de version portable Windows (`NetDrop.exe`) dans `docs/`, `README.md` ou GitHub Releases — uniquement `NetDrop_Setup.exe` (Windows), `NetDrop.apk` (Android) et les `.dmg` macOS.
- Toujours utiliser `https://netdrop.pages.dev` comme URL officielle du site (ne jamais revenir à `emmanuel-le-geek.github.io/NetDrop` dans `docs/index.html`, `docs/script.js` ou `README.md`).

### F. Tests P2P bidirectionnels obligatoires
**Fichier :** `tests/test_p2p_bidirectional.py`
- À exécuter avant toute mise à jour, build ou release touchant le moteur P2P ou le packaging.

### G. Téléchargements Android — Annulation réelle & nettoyage
**Fichiers :** `android/app/src/main/java/com/netdrop/app/NetDropBrowserPlugin.java`, `android/app/src/main/java/com/netdrop/app/NetDropStoragePlugin.java`, `web-mobile/app.js`, `web-mobile/styles.css`
- Bouton `✕ Annuler` (`.btn-danger-soft`) affiché sur chaque téléchargement `queued` / `preparing` / `downloading`, désactivé dès le 1er clic (`Annulation…` → `Annulé`) avec actions `Relancer` / `Supprimer`, et blocage des événements de progression tardifs.
- Bouton d'action `Annuler` dans les notifications Android (`ACTION_CANCEL_BROWSER_DOWNLOAD` / `ACTION_CANCEL_DIRECT_DOWNLOAD`) via `BroadcastReceiver` enregistré avec `ContextCompat.RECEIVER_NOT_EXPORTED` et `PendingIntent` `FLAG_IMMUTABLE`.
- Coupure immédiate du flux (`activeConn.disconnect()` / `YoutubeDL.getInstance().destroyProcessById`), fermeture de la notification et suppression du fichier temporaire / entrée MediaStore incomplète (y compris garde-fou à 99 % avant finalisation).

### H. Transferts P2P — Annulation synchronisée (`transfer_cancel`)
**Fichiers :** `p2p_engine.py`, `lan_transfer.py`, `signaling_server.py`, `app.py`, `web-mobile/p2p_client.js`, `web-mobile/lan_client.js`, `web-mobile/app.js`, `netdrop-signaling/`
- Relais `transfer_cancel` dans `RELAY_TYPES` (rétrocompatible avec `cancel`), envoyé sur le canal de contrôle DataChannel ET via le serveur de signalisation.
- Arrêt immédiat côté expéditeur, fermeture propre et suppression du dossier/fichier partiel (`.part` / MediaStore `abort: true`) côté destinataire avec garde-fou 99 % avant finalisation, idempotence en cas d'annulation simultanée.
- Distinction visuelle `Transfert annulé` vs `Annulé par l'autre appareil`, anti-double-clic (`Annulation…`), bouton `Tout annuler` sur les lots (`>= 2` transferts actifs/en file).
- L'annulation d'un transfert ne ferme jamais le WebSocket de signalisation ni l'appairage : un nouveau transfert doit pouvoir démarrer immédiatement après.

### I. Navigateur PC — Chrome plat & fluide façon Brave
**Fichier :** `browser_view.py`
- Barre d'onglets compacte `34px` (`_BRAVE_STRIP_BG`), barre d'outils continue `40px` (`_BRAVE_BAR_BG`) avec omnibox pilule (`corner_radius=15` + bordure focus), barre de favoris plate `26px` avec favicons et séparateur fin `1px` placé dans `bookmarks_bar` (ligne 3 réservée à `find_bar`/bandeaux).
- Page d'accueil `build_home_html(private=False, stats=None)` façon Brave (tuiles rapides en verre dépoli, recherche centrée, carte `Statistiques NetDrop` — zéro mention d'IA ni de nom technique interne).
- Mises à jour en place (`_update_tab_widget_in_place`) au changement d'onglet actif sans détruire les widgets lorsque `show_close` ne change pas, tout en conservant `pinned_width: int = 38` et `lbl_fav.place(relx=0.5, rely=0.5, anchor="center")`.

### J. Trafic temps réel — TomTom Incident Details v5 (zéro erreur 4XX)
**Fichiers :** `netdrop-signaling/traffic_service.py`, `web-mobile/map_nav.js`
- Utiliser directement l'endpoint officiel `https://api.tomtom.com/traffic/services/5/incidentDetails` (ne jamais appeler `maps/orbis/traffic/incidentDetails` en amont).
- Validation stricte avant chaque appel : ordre `minLon,minLat,maxLon,maxLat` (6 décimales), surface `<= 8 000 km²` (`INCIDENTS_MAX_BBOX_AREA_KM2`), zoom `>= 10` (`INCIDENTS_MIN_ZOOM`), rejet de `(0,0)`, `NaN`/Inf et clé API vide, encodage URL de `fields` avec uniquement des champs v5 valides (`from,to,length,delay,events{description,code}`), `language=fr-FR`, `timeValidityFilter=present`.
- Zéro spam sur erreur `400`/`403`/`404` : log du corps nettoyé (sans clé API) et pause de 5 minutes (`300 s`), complétée par un cooldown client de `60 s` sur les mouvements de carte.

### K. Pause / Reprendre — Téléchargements Android & Transferts P2P / LAN
**Fichiers :** `android/app/src/main/java/com/netdrop/app/NetDropBrowserPlugin.java`, `android/app/src/main/java/com/netdrop/app/NetDropStoragePlugin.java`, `web-mobile/app.js`, `web-mobile/styles.css`, `web-mobile/p2p_client.js`, `web-mobile/lan_client.js`, `p2p_engine.py`, `lan_transfer.py`, `signaling_server.py`, `netdrop-signaling/signaling_server.py`, `netdrop-signaling/drop_service.py`, `app.py`
- **Téléchargements HTTP Android (onglet `Télécharger` + Navigateur intégré) :** conservation stricte du fichier `.part` et des métadonnées persistantes (URL, nom, taille, octets écrits, `ETag` / `Last-Modified`, `acceptsRanges`) à la pause ; reprise par `Range: bytes=<offset>-` + `If-Range` avec vérification `206 Partial Content` et mode append. Gestion propre si `Accept-Ranges: none` ou réponse `200 OK` au lieu de `206` : troncature du `.part` et redémarrage à `0 %` avec message « Reprise non supportée par ce serveur — redémarrage à 0 % ».
- **Téléchargements vidéo / multi-segments / HLS Android :** dossier temporaire persistant (`nd_ytdlp_parts/`) conservé à la pause et reprise avec `--continue` + `--part` pour reprendre au segment suivant.
- **Notifications Android :** actions `Pause`, `Reprendre` et `Annuler` enregistrées via `ContextCompat.RECEIVER_NOT_EXPORTED` et `PendingIntent.FLAG_IMMUTABLE`.
- **Transferts P2P & LAN synchronisés :** relais `transfer_pause` et `transfer_resume` dans `RELAY_TYPES` (`signaling_server.py` et `netdrop-signaling/signaling_server.py`), acheminés sur le DataChannel ET via signalisation (et `/upload/pause`, `/upload/resume` en LAN HTTP). `transfer_pause` fige l'envoi et la réception (`0 Ko/s`, « En pause » / « Mis en pause par l'autre appareil ») sans jamais fermer le WebSocket ni l'appairage ni déclencher de timeout ; `transfer_resume` renvoie `bytes_received` exact et l'expéditeur reprend exactement à cet offset (`seek(bytes_received)` + `file_resume_ack` + rejet des chunks en vol pendant la pause) sans doublon ni corruption SHA-256.
- **Annulation pendant la pause :** le bouton `Annuler` reste actif en état `paused` et supprime immédiatement le fichier partiel `.part` / dossier temporaire / métadonnées.

### L. Essai gratuit 7 jours sécurisé, bouclier quotas TomTom & transition douce jour 8
**Fichiers :** `netdrop-signaling/license_db.py`, `netdrop-signaling/license_service.py`, `netdrop-signaling/traffic_service.py`, `license_manager.py`, `android/app/src/main/java/com/netdrop/app/NetDropStoragePlugin.java`, `web-mobile/license.js`, `web-mobile/app.js`, `web-mobile/index.html`, `web-mobile/styles.css`, `web-mobile/map_nav.js`, `app.py`
- **Anti-réinstallation infinie :** table PostgreSQL `device_trials` (`device_fingerprint_hash` UNIQUE, `trial_started_at`, `trial_expires_at` calculés strictement avec l'horloge UTC serveur, `first_seen_ip_hash`, `last_seen_at`) + endpoint `POST /api/trial/status` retournant `status` (`active` / `expired` / `licensed`), `days_remaining`, `server_now_utc` et un `trial_token` signé courte durée. Empreintes matérielles SHA-256 stables hors dossier d'installation / `%APPDATA%` (Windows : `MachineGuid` + `VolSerial` + BIOS ; Android : `Settings.Secure.ANDROID_ID` + métadonnées `Build.*` via `getDeviceFingerprint`).
- **Anti-recul d'horloge (> 10 min) :** persistance HMAC-SHA256 de `last_seen_utc` (`last_seen_hmac`). Tout recul d'horloge locale `> 600 s` suspend immédiatement l'essai (`trial_suspended = True`, `tier = "free"`) jusqu'à resynchronisation réussie avec `POST /api/trial/status`.
- **Bouclier quotas TomTom (`traffic_service.py`) :** Section J (`TOMTOM_INCIDENTS_V5_URL`, `<= 8 000 km²`, pause `300 s` sur 4XX) intégralement préservée ; cache géographique partagé par grille (`snap_bbox_to_grid`, TTL `150 s`), plafond journalier `8` itinéraires/jour par appareil en Trial/Free, et coupe-circuit global `TOMTOM_FREE_TIER_SOFT_LIMIT_PCT=80` coupant les couches avancées pour Trial/Free tout en maintenant l'accès des comptes payants (`licensed`).
- **Transition douce jour 8 & mode gratuit :** rappels J-2 / J-1 fermables avec bouton « Activer sur WhatsApp » (tarifs dynamiques) ; en mode gratuit restent actifs le navigateur, les transferts P2P simples `<= 200 Mo` (1 à la fois), les téléchargements HTTP directs en 1 connexion (Pause & Annuler actifs), la carte de base et la recherche ; les fonctions avancées (multi-connexions, vidéo, HLS, torrent, P2P `> 200 Mo` ou lots, trafic TomTom temps réel) ouvrent la fenêtre d'activation sans jamais interrompre une tâche déjà démarrée.

### M. Navigateur PC — Isolation « Nouvel onglet » & liens externes
**Fichiers :** `browser_view.py`, `browser_adblock.py`
- **Zéro écrasement de l'onglet actif :** `_ensure_tab_registered(...)` enregistre tout nouvel onglet dès `_patched_ec_init` (via `state["pending_create_tab"]`) avant la mise en file `init_queue` pour éliminer la course synchrone avec `webview.create_window()`. Dans `_cmd_loop()`, tout message portant un `tab_id` explicite (`has_explicit_tid`) ne retombe jamais sur `active_tab_id`.
- **Bouton `+` / `Ctrl+T` & liens externes (`target="_blank"`, `Ctrl+Clic`, clic molette, menu contextuel) :** `new_tab()` utilise un anti-double-clic court (`0.12 s`) sans blocage silencieux par `_tab_init_pending`, insère le nouvel onglet juste à côté de l'onglet actif/ouvreur (`insert_after_tab_id`) et envoie strictement `create_tab`. `notifyNewTab()` passe en priorité par `postNativeMessage("request_new_tab", ...)` ; `bindNewTabLinkListeners()` intercepte `Ctrl/Meta+Clic` et `auxclick` (molette) y compris sur WhatsApp Web (sans CSS injecté ni surcharge `window.open`). `ContextMenuRequested` propose « Ouvrir le lien dans un nouvel onglet » en retirant `openLinkInNewWindow`, et `_patched_new_window` gère à la fois les propriétés C# et les accesseurs `set_Handled` / `get_Uri`.

---

## 3. Protocole obligatoire après chaque futur correctif

1. **Documenter immédiatement le correctif** dans `.agent/rules/anti-regression.md` **ET** dans son miroir `PROTECTED_FIXES.md` (en gardant les deux fichiers synchronisés).
2. **Ajouter un test automatisé correspondant** dans `tests/test_regressions.py`.
3. **Exécuter la suite anti-régression** avant de considérer la tâche comme terminée :
   ```powershell
   python -m unittest tests/test_regressions.py -v
   ```
   Résultat exigé : **100 % PASS (`OK`)**.
