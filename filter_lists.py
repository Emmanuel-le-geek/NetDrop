"""Chargeur, compilateur et cache 7 jours des listes de filtres officielles communautaires.

Sources officielles :
- EasyList
- EasyPrivacy
- Liste FR
- uBlock filters & Quick fixes

Génère un snapshot compressé gzip (`filter_lists_snapshot.json.gz`) embarqué dans
PC/macOS (`assets/`) et Android (`android/app/src/main/assets/`), rafraîchi au
maximum une fois tous les 7 jours dans le cache utilisateur.
"""

from __future__ import annotations

import argparse
import datetime
import gzip
import json
import logging
import os
import re
import ssl
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("netdrop.filters")

SNAPSHOT_FILENAME = "filter_lists_snapshot.json.gz"
REFRESH_INTERVAL_SECONDS = 7 * 86400  # 7 jours strictement

FILTER_SOURCES: dict[str, str] = {
    "easylist": "https://easylist.to/easylist/easylist.txt",
    "easyprivacy": "https://easylist.to/easylist/easyprivacy.txt",
    "liste_fr": "https://raw.githubusercontent.com/easylist/listefr/master/liste_fr.txt",
    "ublock_filters": "https://raw.githubusercontent.com/uBlockOrigin/uAssets/master/filters/filters.txt",
    "ublock_quick_fixes": "https://raw.githubusercontent.com/uBlockOrigin/uAssets/master/filters/quick-fixes.txt",
}

# Domaines de base garantis présents même hors ligne
BASELINE_DOMAINS: tuple[str, ...] = (
    "doubleclick.net",
    "googlesyndication.com",
    "googleadservices.com",
    "googletagservices.com",
    "googletagmanager.com",
    "google-analytics.com",
    "popads.net",
    "popcash.net",
    "exoclick.com",
    "exosrv.com",
    "realsrv.com",
    "propellerads.com",
    "propellerclick.com",
    "adsterra.com",
    "highcpmgate.com",
    "highperformanceformat.com",
    "profitablegatecpm.com",
    "topcreativeformat.com",
    "juicyads.com",
    "trafficjunky.net",
    "clickadu.com",
    "hilltopads.net",
    "hilltopads.com",
    "admaven.com",
    "ad-maven.com",
    "mgid.com",
    "taboola.com",
    "outbrain.com",
    "revcontent.com",
    "adnxs.com",
    "criteo.com",
    "criteo.net",
    "pubmatic.com",
    "rubiconproject.com",
    "openx.net",
    "smartadserver.com",
    "adform.net",
    "amazon-adsystem.com",
    "scorecardresearch.com",
    "quantserve.com",
    "monetag.com",
    "alwingulla.com",
    "onclickalgo.com",
    "pushame.com",
    "adf.ly",
    "ouo.io",
    "shrinkme.io",
    "tsyndicate.com",
    "magsrv.com",
    "pemsrv.com",
    "adskeeper.com",
    "adtrue.com",
    "trafficstars.com",
    "adnium.com",
    "zeroredirect.com",
    "onclickads.net",
    "onclkds.com",
    "deloplen.com",
    "inpagepush.com",
    "notifpush.com",
    "betterads.org",
    "ads-twitter.com",
)

# Domaines de vérification / CAPTCHA toujours exclus du blocage
CHALLENGE_WHITELIST_DOMAINS: tuple[str, ...] = (
    "challenges.cloudflare.com",
    "recaptcha.net",
    "hcaptcha.com",
    "newassets.hcaptcha.com",
    "js.stripe.com",
    "arkoselabs.com",
    "funcaptcha.com",
)

# Domaines d'applications critiques toujours exclus du blocage (HTTP et WebSockets wss://)
TRUSTED_APP_WHITELIST_DOMAINS: tuple[str, ...] = (
    "web.whatsapp.com",
    "whatsapp.com",
    "whatsapp.net",
)

YOUTUBE_MEDIA_WHITELIST_DOMAINS: tuple[str, ...] = (
    "ytimg.com",
    "ggpht.com",
    "googlevideo.com",
    "googleusercontent.com",
)

_PROTECTED_WHITELIST_DOMAINS: tuple[str, ...] = (
    CHALLENGE_WHITELIST_DOMAINS + TRUSTED_APP_WHITELIST_DOMAINS + YOUTUBE_MEDIA_WHITELIST_DOMAINS
)


def _is_challenge_whitelisted_domain(dom: str) -> bool:
    d = (dom or "").strip().lower().strip(".")
    return any(d == wd or d.endswith("." + wd) for wd in _PROTECTED_WHITELIST_DOMAINS)


# Protection stricte : jamais d'exclusion cosmétique ni de règle chemin touchant la vidéo ou NetDrop
_PROTECTED_TOKEN_RE = re.compile(
    r"(?:m3u8|mpd|mp4|webm|hls|dash|video|stream|player|control|netdrop|youtube|googlevideo|ytimg|ggpht|googleusercontent)",
    re.IGNORECASE,
)

_DOMAIN_RULE_RE = re.compile(r"^(@@)?\|\|([a-z0-9][a-z0-9.-]*\.[a-z]{2,})\^?(?:\$([a-z0-9,=~\-|]+))?$", re.IGNORECASE)
_ALLOWED_MODIFIERS = {
    "third-party", "3p", "script", "subdocument", "frame", "xmlhttprequest", "xhr",
    "image", "media", "other", "document", "all", "popup", "important",
}
_SAFE_COSMETIC_RE = re.compile(r"^([.#][a-zA-Z_][a-zA-Z0-9_-]{2,48})$")
_FORBIDDEN_COSMETIC_RE = re.compile(
    r"(?:video|audio|iframe|html|body|player|control|vjs|plyr|jw-|ytp-|netdrop|modal|dialog|nav|header|footer|btn|button|input|form)",
    re.IGNORECASE,
)

_refresh_lock = threading.Lock()
_refresh_in_progress = False


def _get_resource_path(rel_path: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / rel_path


def get_bundled_snapshot_path() -> Path:
    return _get_resource_path(f"assets/{SNAPSHOT_FILENAME}")


def get_cache_snapshot_path() -> Path:
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "NetDrop" / "filters"
    elif sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        base = (Path(appdata) / "NetDrop" / "filters") if appdata else (Path.home() / ".netdrop" / "filters")
    else:
        base = Path.home() / ".netdrop" / "filters"
    base.mkdir(parents=True, exist_ok=True)
    return base / SNAPSHOT_FILENAME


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


def _normalize_domain(raw: str) -> str:
    d = raw.strip().lower().strip(".")
    if d.startswith("www."):
        d = d[4:]
    return d


def parse_filter_lists(texts: dict[str, str], max_paths: int = 400, max_cosmetics: int = 250) -> dict[str, Any]:
    """Parse les 5 listes ABP/uBO en un snapshot compact JSON prêt à embarquer."""
    domains: set[str] = {_normalize_domain(d) for d in BASELINE_DOMAINS}
    exceptions: set[str] = set()
    path_tokens: list[str] = []
    seen_paths: set[str] = set()
    cosmetic_selectors: list[str] = []
    seen_cosmetics: set[str] = set()

    for _src_name, raw_text in texts.items():
        if not raw_text:
            continue
        for raw_line in raw_text.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("!") or line.startswith("["):
                continue

            # Filtres cosmétiques globaux sûrs (##.cls ou ###id)
            if line.startswith("##"):
                sel = line[2:].strip()
                if (
                    len(cosmetic_selectors) < max_cosmetics
                    and sel not in seen_cosmetics
                    and _SAFE_COSMETIC_RE.match(sel)
                    and not _FORBIDDEN_COSMETIC_RE.search(sel)
                    and any(k in sel.lower() for k in ("ad", "banner", "sponsor", "promo", "pop", "exo", "taboola", "outbrain", "mgid", "criteo", "pub"))
                ):
                    seen_cosmetics.add(sel)
                    cosmetic_selectors.append(sel)
                continue

            if "#@#" in line or "#?#" in line or "##" in line or "#$#" in line:
                continue

            # Règles réseau de domaines purs (||domain.tld^ ou @@||domain.tld^)
            m = _DOMAIN_RULE_RE.match(line)
            if m:
                is_exc = bool(m.group(1))
                dom = _normalize_domain(m.group(2))
                mods_raw = (m.group(3) or "").lower()
                if mods_raw:
                    parts = [p.strip() for p in mods_raw.split(",") if p.strip()]
                    if any(p.startswith(("domain=", "redirect", "csp", "removeparam", "replace", "header", "badfilter")) for p in parts):
                        continue
                    if any(p.lstrip("~") not in _ALLOWED_MODIFIERS for p in parts):
                        continue
                if not dom or "." not in dom or len(dom) > 120:
                    continue
                if is_exc:
                    exceptions.add(dom)
                else:
                    domains.add(dom)
                continue

            # Règles de chemin réseau simples et sûres
            if (
                len(path_tokens) < max_paths
                and line.startswith("/")
                and "$" not in line
                and "*" not in line
                and "^" not in line
                and "|" not in line
                and not line.startswith("//")
            ):
                tok = line.lower().strip()
                if (
                    6 <= len(tok) <= 48
                    and tok not in seen_paths
                    and not _PROTECTED_TOKEN_RE.search(tok)
                    and any(k in tok for k in ("ad", "pop", "banner", "track", "pixel", "sponsor", "vast", "vpaid", "click"))
                ):
                    seen_paths.add(tok)
                    path_tokens.append(tok)

    # Les exceptions explicites, domaines de vérification et applications de confiance l'emportent toujours
    exceptions.update(_PROTECTED_WHITELIST_DOMAINS)
    domains = {d for d in (domains - exceptions) if not _is_challenge_whitelisted_domain(d)}

    now_ts = int(time.time())
    version = datetime.datetime.utcfromtimestamp(now_ts).strftime("%Y%m%d")
    return {
        "version": version,
        "timestamp": now_ts,
        "sources": list(texts.keys()),
        "domains": sorted(domains),
        "exceptions": sorted(exceptions),
        "path_tokens": path_tokens,
        "cosmetic_selectors": cosmetic_selectors,
    }


def _read_snapshot_file(path: Path) -> Optional[dict[str, Any]]:
    if not path.is_file():
        return None
    try:
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict) and isinstance(data.get("domains"), list):
            return data
    except Exception as exc:
        logger.debug("Snapshot illisible (%s) : %s", path, exc)
    return None


def _write_snapshot_file(path: Path, snapshot: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".gz.tmp")
    raw = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    with gzip.open(tmp, "wb", compresslevel=9) as fh:
        fh.write(raw)
    tmp.replace(path)


def is_snapshot_stale(snapshot: Optional[dict[str, Any]], max_age_days: int = 7) -> bool:
    if not snapshot:
        return True
    try:
        ts = float(snapshot.get("timestamp") or 0)
    except (TypeError, ValueError):
        return True
    if ts <= 0:
        return True
    return (time.time() - ts) >= (max_age_days * 86400)


def _sanitize_loaded_snapshot(snap: dict[str, Any]) -> dict[str, Any]:
    excs = {str(d).strip().lower().strip(".") for d in (snap.get("exceptions") or []) if str(d).strip()}
    excs.update(_PROTECTED_WHITELIST_DOMAINS)
    doms = [
        d for d in (snap.get("domains") or [])
        if str(d).strip().lower().strip(".") not in excs
        and not _is_challenge_whitelisted_domain(str(d))
    ]
    out = dict(snap)
    out["domains"] = doms
    out["exceptions"] = sorted(excs)
    return out


def load_filter_snapshot() -> dict[str, Any]:
    """Charge immédiatement le snapshot le plus récent (cache utilisateur ou embarqué)."""
    cached = _read_snapshot_file(get_cache_snapshot_path())
    bundled = _read_snapshot_file(get_bundled_snapshot_path())
    if cached and bundled:
        chosen = cached if float(cached.get("timestamp") or 0) >= float(bundled.get("timestamp") or 0) else bundled
        return _sanitize_loaded_snapshot(chosen)
    if cached:
        return _sanitize_loaded_snapshot(cached)
    if bundled:
        return _sanitize_loaded_snapshot(bundled)
    return _sanitize_loaded_snapshot({
        "version": "baseline",
        "timestamp": 0,
        "sources": ["baseline"],
        "domains": sorted({_normalize_domain(d) for d in BASELINE_DOMAINS}),
        "exceptions": [],
        "path_tokens": [],
        "cosmetic_selectors": [],
    })


def download_all_sources(timeout: int = 20) -> dict[str, str]:
    ctx = _build_ssl_context()
    texts: dict[str, str] = {}
    for name, url in FILTER_SOURCES.items():
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "NetDrop-FilterUpdater/1.0"})
            with urllib.request.urlopen(req, context=ctx, timeout=timeout) as resp:
                texts[name] = resp.read().decode("utf-8", errors="ignore")
            logger.info("Liste de filtres téléchargée : %s (%d octets)", name, len(texts[name]))
        except Exception as exc:
            logger.warning("Échec téléchargement liste %s (%s) : %s", name, url, exc)
    return texts


def refresh_filter_snapshot(force: bool = False, timeout: int = 20) -> dict[str, Any]:
    """Rafraîchit le cache utilisateur uniquement si >= 7 jours (ou si force=True)."""
    current = load_filter_snapshot()
    if not force and not is_snapshot_stale(current):
        return {"ok": True, "updated": False, "version": current.get("version"), "domains": len(current.get("domains") or [])}
    texts = download_all_sources(timeout=timeout)
    if not texts:
        return {"ok": False, "updated": False, "error": "Aucune liste accessible"}
    snap = parse_filter_lists(texts)
    _write_snapshot_file(get_cache_snapshot_path(), snap)
    return {
        "ok": True,
        "updated": True,
        "version": snap["version"],
        "domains": len(snap["domains"]),
        "exceptions": len(snap["exceptions"]),
        "path_tokens": len(snap["path_tokens"]),
        "cosmetic_selectors": len(snap["cosmetic_selectors"]),
    }


def refresh_filter_snapshot_async(on_done: Optional[Any] = None) -> None:
    """Lance une mise à jour en arrière-plan uniquement si le snapshot a >= 7 jours."""
    global _refresh_in_progress
    current = load_filter_snapshot()
    if not is_snapshot_stale(current):
        return
    with _refresh_lock:
        if _refresh_in_progress:
            return
        _refresh_in_progress = True

    def _worker() -> None:
        global _refresh_in_progress
        try:
            res = refresh_filter_snapshot(force=False)
            if on_done is not None:
                try:
                    on_done(res)
                except Exception:
                    pass
        finally:
            with _refresh_lock:
                _refresh_in_progress = False

    threading.Thread(target=_worker, name="NetDropFilterRefresh", daemon=True).start()


def build_embedded_snapshots() -> int:
    """CLI de build : génère les snapshots compressés PC/macOS et Android."""
    root = Path(__file__).resolve().parent
    texts = download_all_sources(timeout=30)
    if not texts:
        print("ERREUR: aucune liste téléchargée.", file=sys.stderr)
        return 1
    snap = parse_filter_lists(texts)
    out_paths = [
        root / "assets" / SNAPSHOT_FILENAME,
        root / "android" / "app" / "src" / "main" / "assets" / SNAPSHOT_FILENAME,
    ]
    for p in out_paths:
        _write_snapshot_file(p, snap)
        print(f"Snapshot écrit : {p} ({p.stat().st_size} octets)")
    print(
        f"OK version={snap['version']} sources={snap['sources']} "
        f"domains={len(snap['domains'])} exceptions={len(snap['exceptions'])} "
        f"paths={len(snap['path_tokens'])} cosmetics={len(snap['cosmetic_selectors'])}"
    )
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Gestionnaire des listes de filtres NetDrop")
    parser.add_argument("--build-snapshot", action="store_true", help="Télécharge et compile le snapshot embarqué")
    args = parser.parse_args()
    if args.build_snapshot:
        raise SystemExit(build_embedded_snapshots())
