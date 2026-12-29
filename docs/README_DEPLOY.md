# Déploiement du site officiel NetDrop (`docs/`)

Ce dossier contient le site vitrine 100 % statique de NetDrop (HTML5, CSS3, JavaScript vanilla), prêt à être mis en ligne gratuitement.

## Option 1 — GitHub Pages (en 3 clics)

1. Ouvrez le dépôt **`Emmanuel-le-geek/NetDrop`** sur GitHub puis allez dans **Settings → Pages**.
2. Sous **Build and deployment / Source**, sélectionnez **Deploy from a branch**.
3. Choisissez la branche **`main`**, le dossier **`/docs`**, puis cliquez sur **Save**.

Votre site sera en ligne à l'adresse :
`https://emmanuel-le-geek.github.io/NetDrop/`

## Option 2 — Cloudflare Pages (en 3 clics)

1. Connectez-vous à **Cloudflare Dashboard → Workers & Pages → Create → Pages → Connect to Git**.
2. Sélectionnez le dépôt **`Emmanuel-le-geek/NetDrop`**.
3. Configurez :
   - **Framework preset** : `None`
   - **Build command** : *(laisser vide)*
   - **Build output directory** : `docs`
   Puis cliquez sur **Save and Deploy**.

## Personnalisation rapide

- **Capture réelle de NetDrop PC** : ajoutez votre capture d'écran dans `docs/assets/preview-pc.png` — elle remplacera automatiquement la maquette de secours dans la section Hero.
- **Liens sociaux** : mettez à jour le lien TikTok ou le numéro WhatsApp directement dans `docs/index.html`.
- **Mise à jour automatique** : la version affichée et les tailles de `NetDrop_Setup.exe`, `NetDrop.apk` et des images macOS sont récupérées automatiquement depuis la dernière release GitHub.
