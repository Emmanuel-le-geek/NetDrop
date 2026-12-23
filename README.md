# NetDrop

**NetDrop** est une application **Windows, macOS & Android** **100 % P2P (WebRTC)** permettant d'envoyer des fichiers, photos, vidéos et dossiers directement entre vos appareils à travers Internet — **sans aucun stockage sur serveur**.

![Python 3.11](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)
![WebRTC P2P](https://img.shields.io/badge/P2P-WebRTC%20%7C%20DTLS-22c55e)
![Windows](https://img.shields.io/badge/Plateforme-Windows-0078D6?logo=windows&logoColor=white)
![macOS](https://img.shields.io/badge/Plateforme-macOS%20(arm64%20%7C%20x86__64)-000000?logo=apple&logoColor=white)
![Android](https://img.shields.io/badge/Plateforme-Android%20(APK)-3DDC84?logo=android&logoColor=white)

## Fonctionnalités

- **100 % P2P direct (WebRTC DataChannels)** : les fichiers transitent directement entre les ordinateurs avec chiffrement DTLS de bout en bout. Le serveur de signalisation sert uniquement à mettre les pairs en relation.
- **Envoi simultané 1 vers N** : cochez plusieurs PC en ligne et envoyez en parallèle (une connexion WebRTC indépendante par destinataire).
- **Intégrité SHA-256 vérifiée** : découpage en blocs de 64 Ko avec contrôle de flux mémoire et vérification cryptographique SHA-256 de chaque fichier.
- **Reprise automatique & annulation** : en cas de coupure réseau, le transfert reprend automatiquement là où il s'est arrêté grâce aux fichiers `.part`.
- **Glisser-déposer natif** : déposez un fichier, plusieurs fichiers ou un dossier entier directement dans la fenêtre.
- **Réception silencieuse & System Tray** : l'application peut tourner discrètement dans la zone de notification Windows avec alerte à chaque réception terminée.
- **Vérification automatique des mises à jour** : NetDrop vérifie automatiquement les nouvelles versions sur GitHub Releases au démarrage (et sur demande dans l'onglet **Paramètres**).

## Installation rapide (Windows)

1. Téléchargez la dernière version de **`NetDrop_Setup.exe`** depuis la page [**Releases**](https://github.com/Emmanuel-le-geek/NetDrop/releases/latest).
2. Lancez **`NetDrop_Setup.exe`** : NetDrop s'installe automatiquement dans `%LOCALAPPDATA%\Programs\NetDrop` (sans droits administrateur requis), crée les raccourcis Bureau / Menu Démarrer et se lance prêt à l'emploi.
   - *Note Windows SmartScreen :* l'installeur n'étant pas signé numériquement, Windows peut afficher un avertissement au premier lancement → cliquez sur **« Informations complémentaires »** puis **« Exécuter quand même »**.
3. NetDrop se connecte automatiquement au serveur de signalisation cloud par défaut :
   `wss://netdrop-signaling.onrender.com`
4. Les futures mises à jour se téléchargent et s'installent automatiquement en silence via **`NetDrop_Setup.exe`** directement depuis NetDrop.

*(Si le serveur gratuit Render était en veille, le premier démarrage peut prendre 15 à 25 secondes avant d'afficher la pastille verte « Serveur connecté ».)*

## Installation rapide (macOS — Apple Silicon & Intel)

1. Téléchargez le fichier `.dmg` correspondant à votre Mac depuis la page [**Releases**](https://github.com/Emmanuel-le-geek/NetDrop/releases/latest) :
   - **Apple Silicon (M1 / M2 / M3 / M4)** : `NetDrop-macOS-arm64.dmg`
   - **Intel (x86_64)** : `NetDrop-macOS-x86_64.dmg`
2. Ouvrez le `.dmg` puis glissez **`NetDrop.app`** dans le dossier **`Applications`**.
   - *Note macOS Gatekeeper :* l'application n'étant pas notariée Apple, au premier lancement faites **clic droit → Ouvrir** (ou **Réglages Système → Confidentialité et sécurité → Ouvrir quand même**).
3. La configuration et les appareils appairés sont stockés dans `~/Library/Application Support/NetDrop/config.json`, et les fichiers reçus dans `~/Downloads/NetDrop`.
4. Lorsqu'une nouvelle version est disponible, NetDrop télécharge automatiquement le bon `.dmg` dans `~/Downloads` et l'ouvre pour que vous puissiez remplacer `NetDrop.app` dans `Applications`.
5. *Pare-feu / VPN :* si un transfert direct est bloqué, autorisez NetDrop dans **Réglages Système → Réseau → Coupe-feu** (et excluez NetDrop de votre VPN si applicable).

## Installation rapide (Android)

1. Téléchargez **`NetDrop.apk`** depuis la page [**Releases**](https://github.com/Emmanuel-le-geek/NetDrop/releases/latest).
2. Ouvrez `NetDrop.apk` sur votre téléphone Android (autorisez l'installation depuis cette source si demandé).
3. L'application utilise le même protocole WebRTC P2P et le même serveur de signalisation (`wss://netdrop-signaling.onrender.com`) que Windows et macOS.
4. Les fichiers reçus sont enregistrés automatiquement dans **`Téléchargements/NetDrop`** avec vérification SHA-256.
5. L'application vérifie automatiquement les nouvelles versions sur GitHub Releases et propose le téléchargement direct de `NetDrop.apk`.

## Comment ajouter un PC et envoyer un fichier

1. Sur **chaque PC**, lancez NetDrop et ouvrez l'onglet **Appareils**.
2. Cliquez sur **Copier** pour récupérer votre identifiant unique (format `ND-XXXX-XXXX`).
3. Sur l'autre PC, saisissez cet identifiant et un nom personnalisé (ex. `PC Bureau`, `Portable`), puis cliquez sur **Ajouter**.
   - Les appareils enregistrés sont sauvegardés localement dans `%APPDATA%\NetDrop\config.json`.
4. Dans l'onglet **Envoyer**, glissez-déposez un fichier ou un dossier, cochez un ou plusieurs PC en ligne (pastille verte), puis cliquez sur **Envoyer aux PC sélectionnés**.

## Serveur de signalisation (auto-hébergement optionnel)

Le serveur WebSocket léger utilisé par défaut (zéro stockage de fichiers) est hébergé dans un dépôt séparé :
https://github.com/Emmanuel-le-geek/netdrop-signaling

Vous pouvez également exécuter `signaling_server.py` localement ou sur votre propre VPS/Render et modifier l'URL dans l'onglet **Paramètres** de NetDrop.

## Lancer depuis les sources

```powershell
git clone https://github.com/Emmanuel-le-geek/NetDrop.git
cd NetDrop
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

### Lancer les tests P2P WebRTC

```powershell
.\.venv\Scripts\python.exe tests\test_p2p.py
```

### Compiler `NetDrop.exe` et `NetDrop_Setup.exe`

```powershell
powershell -ExecutionPolicy Bypass -File .\build_exe.ps1
& "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe" NetDrop.iss
```

L'exécutable autonome est généré dans `dist\NetDrop.exe` et l'installeur Windows dans `dist\NetDrop_Setup.exe`.

## Mises à jour

La procédure pour publier une nouvelle version sur GitHub Releases est décrite dans [RELEASE.md](RELEASE.md).
