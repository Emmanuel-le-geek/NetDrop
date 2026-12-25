"""Gestionnaire de l'extension officielle uBlock Origin Lite (uBOL) pour WebView2 (Windows).

- Vérifie si uBlock Origin Lite est déjà décompressée dans `%APPDATA%\\NetDrop\\extensions\\ubol\\`.
- Sinon, télécharge la dernière release Chromium (`uBOLite_*.chromium.zip`) depuis
  `https://api.github.com/repos/uBlockOrigin/uBOL-home/releases/latest` avec le `cacert.pem`
  permanent de NetDrop, vérifie le `manifest.json` MV3 et décompresse proprement.
- En cas d'absence de réseau, retourne proprement `ok=False` pour basculer silencieusement
  sur le moteur de listes communautaires intégré (`filter_lists.py` / `browser_adblock.py`).
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import ssl
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("netdrop.ubol")

UBOL_RELEASE_API = "https://api.github.com/repos/uBlockOrigin/uBOL-home/releases/latest"
UBOL_META_FILENAME = "netdrop_ubol_meta.json"
_LOADED_PROFILES: set[str] = set()


def is_profile_ubol_initialized(profile_key: str) -> bool:
    """Indique si uBlock Origin Lite a déjà été chargé pour ce profil CoreWebView2."""
    return str(profile_key or "default").strip().lower() in _LOADED_PROFILES


def mark_profile_ubol_initialized(profile_key: str) -> None:
    """Marque ce profil CoreWebView2 comme déjà initialisé avec uBlock Origin Lite."""
    _LOADED_PROFILES.add(str(profile_key or "default").strip().lower())


def reset_profile_ubol_state() -> None:
    """Réinitialise le registre en mémoire des profils initialisés (tests / redémarrage)."""
    _LOADED_PROFILES.clear()


def get_ubol_dir() -> Path:
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "NetDrop" / "extensions" / "ubol"
    elif sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        base = (
            (Path(appdata) / "NetDrop" / "extensions" / "ubol")
            if appdata
            else (Path.home() / ".netdrop" / "extensions" / "ubol")
        )
    else:
        base = Path.home() / ".netdrop" / "extensions" / "ubol"
    return base


def _build_ssl_context() -> ssl.SSLContext:
    cafile: Optional[str] = None
    try:
        from video_downloader import ensure_permanent_ca_bundle
        cafile = ensure_permanent_ca_bundle()
    except Exception:
        cafile = None
    if not cafile:
        try:
            import certifi
            cafile = certifi.where()
        except Exception:
            cafile = None
    if cafile and Path(cafile).is_file():
        return ssl.create_default_context(cafile=cafile)
    return ssl.create_default_context()


def get_ubol_manifest(ubol_dir: Optional[Path] = None) -> Optional[dict[str, Any]]:
    target = Path(ubol_dir) if ubol_dir is not None else get_ubol_dir()
    mf = target / "manifest.json"
    if not mf.is_file():
        return None
    try:
        data = json.loads(mf.read_text(encoding="utf-8"))
        if isinstance(data, dict) and int(data.get("manifest_version") or 0) == 3 and data.get("name"):
            return data
    except Exception as exc:
        logger.debug("manifest.json uBOL invalide : %s", exc)
    return None


def is_ubol_installed() -> bool:
    return get_ubol_manifest() is not None


def _read_meta(ubol_dir: Path) -> dict[str, Any]:
    meta_path = ubol_dir / UBOL_META_FILENAME
    if not meta_path.is_file():
        return {}
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _locate_extracted_root(extract_dir: Path) -> Optional[Path]:
    if get_ubol_manifest(extract_dir) is not None:
        return extract_dir
    for child in extract_dir.iterdir():
        if child.is_dir() and get_ubol_manifest(child) is not None:
            return child
    return None


def fetch_latest_ubol_asset(timeout: int = 15) -> dict[str, Any]:
    ctx = _build_ssl_context()
    req = urllib.request.Request(
        UBOL_RELEASE_API,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "NetDrop-uBOLManager/1.0",
        },
    )
    with urllib.request.urlopen(req, context=ctx, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    tag = str(data.get("tag_name") or "").strip()
    assets = data.get("assets") or []
    for a in assets:
        name = str(a.get("name") or "")
        if name.startswith("uBOLite_") and name.endswith(".chromium.zip"):
            return {
                "tag": tag,
                "name": name,
                "size": int(a.get("size") or 0),
                "url": str(a.get("browser_download_url") or ""),
            }
    raise RuntimeError("Asset uBOLite_*.chromium.zip introuvable dans la dernière release uBOL-home.")


def ensure_ubol_installed(force_update: bool = False, timeout: int = 20) -> dict[str, Any]:
    """Garantit que uBlock Origin Lite est décompressée dans `%APPDATA%\\NetDrop\\extensions\\ubol\\`."""
    ubol_dir = get_ubol_dir()
    existing_mf = get_ubol_manifest(ubol_dir)
    if existing_mf is not None and not force_update:
        meta = _read_meta(ubol_dir)
        return {
            "ok": True,
            "path": str(ubol_dir),
            "version": str(meta.get("version") or existing_mf.get("version") or ""),
            "name": str(existing_mf.get("name") or "uBlock Origin Lite"),
            "cached": True,
        }

    try:
        asset = fetch_latest_ubol_asset(timeout=timeout)
        dl_url = asset["url"]
        if not dl_url:
            raise RuntimeError("URL de téléchargement uBOL vide.")
        ctx = _build_ssl_context()
        ubol_dir.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="nd_ubol_") as tmp_str:
            tmp_dir = Path(tmp_str)
            zip_path = tmp_dir / asset["name"]
            extract_dir = tmp_dir / "extracted"
            extract_dir.mkdir(parents=True, exist_ok=True)

            req = urllib.request.Request(dl_url, headers={"User-Agent": "NetDrop-uBOLManager/1.0"})
            with urllib.request.urlopen(req, context=ctx, timeout=timeout + 20) as resp:
                zip_bytes = resp.read()
            if not zip_bytes or len(zip_bytes) < 50_000:
                raise RuntimeError(f"Archive uBOL trop petite ({len(zip_bytes)} octets).")
            zip_path.write_bytes(zip_bytes)

            with zipfile.ZipFile(zip_path, "r") as zf:
                zf.extractall(extract_dir)

            root_dir = _locate_extracted_root(extract_dir)
            if root_dir is None:
                raise RuntimeError("manifest.json MV3 introuvable dans l'archive uBOL.")

            mf = get_ubol_manifest(root_dir) or {}
            staging_dest = ubol_dir.parent / f".ubol_tmp_{int(time.time())}"
            if staging_dest.exists():
                shutil.rmtree(staging_dest, ignore_errors=True)
            shutil.copytree(root_dir, staging_dest)

            meta = {
                "version": str(mf.get("version") or asset["tag"]),
                "tag": asset["tag"],
                "asset_name": asset["name"],
                "updated_at": int(time.time()),
            }
            (staging_dest / UBOL_META_FILENAME).write_text(
                json.dumps(meta, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )

            # Remplacement propre (conserve l'ancienne version si échec de suppression)
            backup_dir = ubol_dir.parent / f".ubol_old_{int(time.time())}"
            moved_old = False
            try:
                if ubol_dir.exists():
                    ubol_dir.rename(backup_dir)
                    moved_old = True
                staging_dest.rename(ubol_dir)
                if moved_old and backup_dir.exists():
                    shutil.rmtree(backup_dir, ignore_errors=True)
            except Exception:
                if moved_old and not ubol_dir.exists() and backup_dir.exists():
                    backup_dir.rename(ubol_dir)
                shutil.rmtree(staging_dest, ignore_errors=True)
                raise

        logger.info("uBlock Origin Lite installée : %s (%s)", ubol_dir, meta["version"])
        return {
            "ok": True,
            "path": str(ubol_dir),
            "version": meta["version"],
            "name": str(mf.get("name") or "uBlock Origin Lite"),
            "cached": False,
        }
    except Exception as exc:
        logger.warning("Téléchargement/installation uBlock Origin Lite impossible : %s", exc)
        if existing_mf is not None:
            meta = _read_meta(ubol_dir)
            return {
                "ok": True,
                "path": str(ubol_dir),
                "version": str(meta.get("version") or existing_mf.get("version") or ""),
                "name": str(existing_mf.get("name") or "uBlock Origin Lite"),
                "cached": True,
                "warning": str(exc),
            }
        return {"ok": False, "path": "", "error": str(exc)}


def get_ubol_settings_url(extension_id: str, ubol_dir: Optional[Path] = None) -> str:
    """Retourne l'URL interne chrome-extension:// vers la page de réglages uBOL (dashboard ou popup)."""
    ext_id = str(extension_id or "").strip()
    if not ext_id:
        return ""
    target = Path(ubol_dir) if ubol_dir is not None else get_ubol_dir()
    for candidate in ("dashboard.html", "popup.html", "options.html"):
        if (target / candidate).is_file():
            return f"chrome-extension://{ext_id}/{candidate}"
    mf = get_ubol_manifest(target) or {}
    opt = mf.get("options_page") or (mf.get("options_ui") or {}).get("page") or ""
    if opt:
        return f"chrome-extension://{ext_id}/{str(opt).lstrip('/')}"
    return f"chrome-extension://{ext_id}/dashboard.html"
