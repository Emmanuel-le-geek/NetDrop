"""Module de sécurité « Bouclier NetDrop » pour PC (Windows/macOS).

Inclut :
- Mark of the Web (`Zone.Identifier`, `ZoneId=3`) sur tous les fichiers téléchargés (NTFS silencieux).
- Analyse asynchrone Windows Defender (`MpCmdRun.exe -Scan -ScanType 3`) sur les extensions à risque.
- Liste anti-phishing / anti-malware mise en cache 24 h (Phishing Army + URLhaus) en ensemble O(1).
- Blocage de traqueurs tiers essentiels (EasyPrivacy) & nettoyage des paramètres de suivi d'URL.
"""

from __future__ import annotations

import html
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger("netdrop.security")

RISKY_SCAN_EXTENSIONS: frozenset[str] = frozenset({
    ".exe", ".msi", ".bat", ".cmd", ".ps1", ".vbs", ".js",
    ".scr", ".dll", ".zip", ".rar", ".7z", ".iso", ".apk",
})

TRACKING_QUERY_PARAMS: frozenset[str] = frozenset({
    "utm_source", "utm_medium", "utm_campaign", "utm_term",
    "utm_content", "utm_id", "fbclid", "gclid", "yclid",
    "mc_eid", "mc_cid",
})

SAFE_WHITELIST_DOMAINS: tuple[str, ...] = (
    "challenges.cloudflare.com",
    "recaptcha.net",
    "gstatic.com",
    "hcaptcha.com",
    "newassets.hcaptcha.com",
    "arkoselabs.com",
    "funcaptcha.com",
    "web.whatsapp.com",
    "whatsapp.com",
    "whatsapp.net",
    "fbcdn.net",
    "cdninstagram.com",
    "google.com",
    "youtube.com",
    "youtu.be",
    "googlevideo.com",
    "ytimg.com",
    "ggpht.com",
    "googleusercontent.com",
    "tiktok.com",
    "tiktokcdn.com",
    "tiktokcdn-us.com",
    "tiktokv.com",
    "byteoversea.com",
    "netdrop-signaling.onrender.com",
)

EASYPRIVACY_TRACKER_DOMAINS: frozenset[str] = frozenset({
    "google-analytics.com",
    "analytics.google.com",
    "connect.facebook.net",
    "pixel.facebook.com",
    "bat.bing.com",
    "clarity.ms",
    "hotjar.com",
    "fullstory.com",
    "mixpanel.com",
    "segment.io",
    "segment.com",
    "amplitude.com",
    "branch.io",
    "adjust.com",
    "appsflyer.com",
    "doubleverify.com",
    "moatads.com",
    "chartbeat.com",
    "newrelic.com",
    "bam.nr-data.net",
    "omtrdc.net",
    "demdex.net",
    "krxd.net",
    "bluekai.com",
    "rlcdn.com",
    "tapad.com",
    "addthis.com",
    "sharethis.com",
    "mc.yandex.ru",
    "analytics.tiktok.com",
    "sentry.io",
    "mouseflow.com",
    "crazyegg.com",
    "kissmetrics.com",
    "optimizely.com",
    "heapanalytics.com",
})

THREAT_LIST_URLS: tuple[str, ...] = (
    "https://phishing.army/download/phishing_army_blocklist.txt",
    "https://urlhaus.abuse.ch/downloads/hostfile/",
)

THREAT_CACHE_TTL_SECONDS = 86400.0
MAX_THREAT_DOMAINS = 120000


def get_security_lists_dir() -> Path:
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "NetDrop"
    elif sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        base = (Path(appdata) / "NetDrop") if appdata else (Path.home() / ".netdrop")
    else:
        base = Path.home() / ".netdrop"
    return base / "security_lists"


def _extract_hostname(url_or_host: str) -> str:
    raw = str(url_or_host or "").strip()
    if not raw:
        return ""
    if "://" in raw:
        try:
            host = (urllib.parse.urlparse(raw).hostname or "").strip().lower().strip(".")
        except Exception:
            return ""
    else:
        host = raw.lower().split("/")[0].split(":")[0].strip().strip(".")
    if host.startswith("www."):
        host = host[4:]
    return host


def _host_matches_any(host: str, domains: tuple[str, ...] | frozenset[str]) -> bool:
    h = _extract_hostname(host)
    if not h:
        return False
    parts = h.split(".")
    for i in range(len(parts) - 1):
        cand = ".".join(parts[i:])
        if cand in domains:
            return True
    return False


YOUTUBE_ESSENTIAL_DOMAINS: tuple[str, ...] = (
    "ytimg.com",
    "ggpht.com",
    "googlevideo.com",
    "googleusercontent.com",
)

_SUBRESOURCE_IMAGE_OR_MEDIA_RE = re.compile(
    r"(?:/vi(?:_webp)?/[^/]+/|\.(?:jpg|jpeg|png|webp|avif|gif|ico|bmp|svg|mp4|webm|m3u8|mpd|ts|m4s)$)",
    re.IGNORECASE,
)


def is_youtube_media_whitelisted_url(url: str) -> bool:
    """Vérifie strictement par nom d'hôte exact les CDN médias/miniatures YouTube (bypass total)."""
    raw = str(url or "").strip()
    if not raw:
        return False
    try:
        host = (urllib.parse.urlparse(raw).hostname or "").strip().lower().strip(".")
    except Exception:
        return False
    if not host:
        return False
    return any(host == d or host.endswith("." + d) for d in YOUTUBE_ESSENTIAL_DOMAINS)


def is_youtube_essential_url(url: str) -> bool:
    """Retourne True pour les flux vidéo, miniatures, avatars et API lecteur indispensables à YouTube."""
    if is_youtube_media_whitelisted_url(url):
        return True
    raw = str(url or "").strip()
    if not raw:
        return False
    host = _extract_hostname(raw)
    if not host:
        return False
    if host in ("youtube.com", "m.youtube.com", "music.youtube.com"):
        try:
            path = (urllib.parse.urlparse(raw).path or "").lower()
            if path.startswith(("/youtubei/", "/s/player/", "/api/stats/")):
                return True
        except Exception:
            return False
    return False


def is_safe_whitelisted_url(url_or_host: str) -> bool:
    if is_youtube_media_whitelisted_url(url_or_host):
        return True
    return _host_matches_any(url_or_host, SAFE_WHITELIST_DOMAINS)


# ---------------------------------------------------------------------------
# 1. Mark of the Web (Zone.Identifier)
# ---------------------------------------------------------------------------

def sanitize_host_url_for_motw(url: str) -> str:
    """Nettoie l'URL source (sans query string, fragment ni identifiants) avant écriture Zone.Identifier."""
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        parsed = urllib.parse.urlparse(raw)
    except Exception:
        return ""
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https", "bittorrent"):
        return ""
    host = parsed.hostname or ""
    if not host:
        return ""
    port = f":{parsed.port}" if parsed.port else ""
    path = parsed.path or ""
    return f"{scheme}://{host}{port}{path}"[:512]


def _write_single_zone_identifier(target: Path, host_url: str = "", referrer_url: str = "") -> bool:
    lines = ["[ZoneTransfer]", "ZoneId=3"]
    clean_ref = sanitize_host_url_for_motw(referrer_url)
    clean_host = sanitize_host_url_for_motw(host_url)
    if clean_ref:
        lines.append(f"ReferrerUrl={clean_ref}")
    if clean_host:
        lines.append(f"HostUrl={clean_host}")
    payload = "\r\n".join(lines) + "\r\n"
    ads_path = f"{target}:Zone.Identifier"
    try:
        with open(ads_path, "w", encoding="utf-8", newline="") as f:
            f.write(payload)
        return True
    except OSError:
        return False


def apply_mark_of_the_web(
    file_path: str | Path,
    host_url: str = "",
    referrer_url: str = "",
    *,
    force: bool = False,
) -> bool:
    """Marque un fichier (ou dossier torrent jusqu'à 500 fichiers) avec ZoneId=3 sur Windows NTFS."""
    if sys.platform != "win32" and not force:
        return False
    try:
        p = Path(file_path)
        if not p.exists():
            return False
        if p.is_file():
            return _write_single_zone_identifier(p, host_url=host_url, referrer_url=referrer_url)
        if p.is_dir():
            ok_any = False
            count = 0
            for root, _dirs, files in os.walk(p):
                for name in files:
                    if count >= 500:
                        return ok_any
                    fp = Path(root) / name
                    if _write_single_zone_identifier(fp, host_url=host_url, referrer_url=referrer_url):
                        ok_any = True
                    count += 1
            return ok_any
        return False
    except Exception:
        return False


def read_mark_of_the_web(file_path: str | Path) -> str:
    """Lit le flux NTFS `:Zone.Identifier` d'un fichier (chaîne vide si absent ou non supporté)."""
    try:
        with open(f"{file_path}:Zone.Identifier", "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


# ---------------------------------------------------------------------------
# 2. Analyse asynchrone Windows Defender (MpCmdRun.exe)
# ---------------------------------------------------------------------------

def is_risky_download_path(path: str | Path) -> bool:
    try:
        p = Path(path)
        if not p.exists():
            return False
        if p.is_file():
            return p.suffix.lower() in RISKY_SCAN_EXTENSIONS
        if p.is_dir():
            scanned = 0
            for _root, _dirs, files in os.walk(p):
                for name in files:
                    scanned += 1
                    if Path(name).suffix.lower() in RISKY_SCAN_EXTENSIONS:
                        return True
                    if scanned >= 500:
                        return False
        return False
    except Exception:
        return False


def find_defender_mpcmdrun() -> Optional[Path]:
    if sys.platform != "win32":
        return None
    pf = os.environ.get("ProgramFiles") or r"C:\Program Files"
    cand = Path(pf) / "Windows Defender" / "MpCmdRun.exe"
    if cand.is_file():
        return cand
    return None


def scan_file_with_defender(file_path: str | Path, timeout: float = 90.0) -> dict[str, Any]:
    """Lance MpCmdRun.exe -Scan -ScanType 3 sur le fichier/dossier donné (sans fenêtre console)."""
    mpcmd = find_defender_mpcmdrun()
    if mpcmd is None:
        return {"status": "unavailable", "exit_code": -1, "label": ""}
    p = Path(file_path)
    if not p.exists():
        return {"status": "error", "exit_code": -1, "label": ""}
    kwargs: dict[str, Any] = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "timeout": float(timeout),
        "check": False,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    try:
        proc = subprocess.run(
            [str(mpcmd), "-Scan", "-ScanType", "3", "-File", str(p)],
            **kwargs,
        )
        rc = int(proc.returncode)
        if rc == 0:
            return {"status": "clean", "exit_code": 0, "label": "Vérifié ✓"}
        if rc == 2:
            return {"status": "threat", "exit_code": 2, "label": "Menace détectée"}
        return {"status": "error", "exit_code": rc, "label": ""}
    except subprocess.TimeoutExpired:
        return {"status": "error", "exit_code": -2, "label": ""}
    except Exception as exc:
        logger.debug("Erreur scan Windows Defender : %s", exc)
        return {"status": "error", "exit_code": -3, "label": ""}


def scan_file_async(
    file_path: str | Path,
    on_result: Callable[[dict[str, Any]], None],
    timeout: float = 90.0,
) -> threading.Thread:
    def _worker() -> None:
        res = scan_file_with_defender(file_path, timeout=timeout)
        try:
            on_result(res)
        except Exception:
            pass

    t = threading.Thread(target=_worker, name="nd-defender-scan", daemon=True)
    t.start()
    return t


# ---------------------------------------------------------------------------
# 3. Nettoyage des paramètres de suivi & détection de traqueurs
# ---------------------------------------------------------------------------

def strip_tracking_params(url: str) -> tuple[str, int]:
    """Supprime uniquement les paramètres de suivi (utm_*, fbclid, gclid, yclid, mc_eid...)."""
    raw = str(url or "").strip()
    if not raw or "?" not in raw:
        return raw, 0
    if is_youtube_media_whitelisted_url(raw):
        return raw, 0
    try:
        parsed = urllib.parse.urlparse(raw)
    except Exception:
        return raw, 0
    if parsed.scheme.lower() not in ("http", "https"):
        return raw, 0
    if _SUBRESOURCE_IMAGE_OR_MEDIA_RE.search(parsed.path or ""):
        return raw, 0
    pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    kept: list[tuple[str, str]] = []
    removed = 0
    for k, v in pairs:
        if k.strip().lower() in TRACKING_QUERY_PARAMS:
            removed += 1
        else:
            kept.append((k, v))
    if removed == 0:
        return raw, 0
    new_query = urllib.parse.urlencode(kept, doseq=True)
    cleaned = urllib.parse.urlunparse((
        parsed.scheme,
        parsed.netloc,
        parsed.path,
        parsed.params,
        new_query,
        parsed.fragment,
    ))
    return cleaned, removed


_META_FIRST_PARTY_HOSTS: tuple[str, ...] = (
    "facebook.com",
    "fb.com",
    "fb.watch",
    "messenger.com",
    "instagram.com",
    "whatsapp.com",
)

_META_RESOURCE_DOMAINS: tuple[str, ...] = (
    "facebook.com",
    "facebook.net",
    "fbcdn.net",
    "cdninstagram.com",
    "instagram.com",
    "whatsapp.com",
    "whatsapp.net",
)


def is_tracker_request(req_url: str, page_url: str = "") -> bool:
    """Retourne True uniquement pour les domaines traqueurs tiers non protégés par la liste blanche."""
    if is_youtube_media_whitelisted_url(req_url):
        return False
    req_host = _extract_hostname(req_url)
    if not req_host:
        return False
    if is_youtube_essential_url(req_url):
        return False
    if is_safe_whitelisted_url(req_host):
        return False
    page_host = _extract_hostname(page_url)
    # Autorise les ressources first-party Meta (ex. connect.facebook.net sur facebook.com)
    if page_host and _host_matches_any(page_host, _META_FIRST_PARTY_HOSTS) and _host_matches_any(req_host, _META_RESOURCE_DOMAINS):
        return False
    # Sur WhatsApp et pages de défi/CAPTCHA, on ne bloque rien ; sur YouTube, les traqueurs tiers externes restent bloqués.
    if page_host and page_host not in ("youtube.com", "m.youtube.com", "music.youtube.com") and is_safe_whitelisted_url(page_host):
        return False
    if page_host and (req_host == page_host or req_host.endswith("." + page_host) or page_host.endswith("." + req_host)):
        return False
    return _host_matches_any(req_host, EASYPRIVACY_TRACKER_DOMAINS)


# ---------------------------------------------------------------------------
# 4. Bouclier anti-phishing / anti-malware (cache 24 h, ensemble O(1))
# ---------------------------------------------------------------------------

def _parse_blocklist_text(raw_text: str, out: set[str], limit: int = MAX_THREAT_DOMAINS) -> None:
    for line in raw_text.splitlines():
        if len(out) >= limit:
            break
        s = line.strip()
        if not s or s.startswith("#") or s.startswith("!"):
            continue
        if s.startswith(("127.0.0.1", "0.0.0.0")):
            parts = s.split()
            if len(parts) >= 2:
                s = parts[1].strip()
            else:
                continue
        dom = _extract_hostname(s)
        if not dom or "." not in dom or " " in dom:
            continue
        if dom in ("localhost", "localhost.localdomain"):
            continue
        if is_safe_whitelisted_url(dom):
            continue
        out.add(dom)


class SecurityThreatShield:
    """Ensemble O(1) de domaines malveillants/phishing avec rafraîchissement asynchrone 24 h."""

    def __init__(self, cache_path: Optional[Path] = None) -> None:
        self._cache_path = Path(cache_path) if cache_path is not None else (get_security_lists_dir() / "threat_domains.json")
        self._lock = threading.Lock()
        self._domains: set[str] = set()
        self._session_bypass: set[str] = set()
        self._updated_at: float = 0.0
        self._refreshing = False
        self._load_cache()

    @property
    def domain_count(self) -> int:
        with self._lock:
            return len(self._domains)

    def _load_cache(self) -> None:
        if not self._cache_path.is_file():
            return
        try:
            data = json.loads(self._cache_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                raw_list = data.get("domains") or []
                clean = {
                    _extract_hostname(d) for d in raw_list
                    if isinstance(d, str) and "." in d and not is_safe_whitelisted_url(d)
                }
                with self._lock:
                    self._domains = clean
                    self._updated_at = float(data.get("updated_at") or 0.0)
        except Exception as exc:
            logger.debug("Cache threat_domains illisible : %s", exc)

    def _save_cache(self, domains: set[str], updated_at: float) -> None:
        try:
            self._cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._cache_path.with_name(f"{self._cache_path.name}.tmp")
            payload = {"updated_at": float(updated_at), "domains": sorted(domains)[:MAX_THREAT_DOMAINS]}
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self._cache_path)
        except OSError as exc:
            logger.debug("Impossible d'écrire threat_domains.json : %s", exc)

    def set_domains_for_testing(self, domains: set[str] | list[str]) -> None:
        clean = {_extract_hostname(d) for d in domains if _extract_hostname(d) and not is_safe_whitelisted_url(d)}
        with self._lock:
            self._domains = clean
            self._updated_at = time.time()

    def allow_host_for_session(self, url_or_host: str) -> None:
        host = _extract_hostname(url_or_host)
        if host:
            with self._lock:
                self._session_bypass.add(host)

    def is_threat_url(self, url: str) -> tuple[bool, str]:
        if is_youtube_media_whitelisted_url(url):
            return False, ""
        host = _extract_hostname(url)
        if not host:
            return False, ""
        if is_youtube_essential_url(url) or is_safe_whitelisted_url(host):
            return False, ""
        with self._lock:
            if host in self._session_bypass:
                return False, ""
            parts = host.split(".")
            for i in range(len(parts) - 1):
                cand = ".".join(parts[i:])
                if cand in self._session_bypass:
                    return False, ""
                if cand in self._domains:
                    return True, cand
        return False, ""

    def refresh_async(self, force: bool = False) -> None:
        with self._lock:
            if self._refreshing:
                return
            if not force and self._updated_at > 0 and (time.time() - self._updated_at) < THREAT_CACHE_TTL_SECONDS:
                return
            self._refreshing = True

        def _worker() -> None:
            collected: set[str] = set()
            try:
                for src in THREAT_LIST_URLS:
                    try:
                        req = urllib.request.Request(src, headers={"User-Agent": "NetDrop/2.11"})
                        with urllib.request.urlopen(req, timeout=8) as resp:
                            raw = resp.read(6 * 1024 * 1024).decode("utf-8", errors="ignore")
                        _parse_blocklist_text(raw, collected)
                    except Exception as exc:
                        logger.debug("Téléchargement liste menace %s échoué : %s", src, exc)
                if collected:
                    now = time.time()
                    with self._lock:
                        self._domains = collected
                        self._updated_at = now
                    self._save_cache(collected, now)
                    logger.info("Bouclier NetDrop : %d domaines malveillants chargés.", len(collected))
            finally:
                with self._lock:
                    self._refreshing = False

        threading.Thread(target=_worker, name="nd-threat-refresh", daemon=True).start()


def build_threat_warning_html(blocked_url: str, domain: str) -> str:
    """Page locale d'avertissement rouge bloquant les sites de phishing ou logiciels malveillants."""
    safe_domain = html.escape(domain or _extract_hostname(blocked_url) or "inconnu")
    safe_url = html.escape(blocked_url or "")
    proceed_href = "netdrop-security://proceed?url=" + urllib.parse.quote(str(blocked_url or ""), safe="")
    return f"""<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Site dangereux bloqué par NetDrop</title>
<style>
  body {{
    margin: 0; font-family: "Segoe UI", system-ui, sans-serif;
    background: #1A0B0E; color: #FEE2E2;
    display: flex; align-items: center; justify-content: center; min-height: 100vh;
  }}
  .card {{
    max-width: 560px; width: 92%; background: #2A1015;
    border: 1px solid #991B1B; border-radius: 16px; padding: 32px;
    box-shadow: 0 20px 60px rgba(0,0,0,0.45);
  }}
  .badge {{
    display: inline-block; padding: 5px 12px; border-radius: 999px;
    background: #7F1D1D; color: #FECACA; font-size: 12px; font-weight: 700;
    letter-spacing: 0.4px; margin-bottom: 16px;
  }}
  h1 {{ margin: 0 0 10px; font-size: 24px; color: #FFFFFF; }}
  p {{ margin: 0 0 14px; font-size: 14px; line-height: 1.55; color: #FECACA; }}
  .domain {{
    font-family: Consolas, monospace; font-size: 13px; background: #14080A;
    border: 1px solid #7F1D1D; border-radius: 8px; padding: 10px 12px;
    word-break: break-all; color: #FCA5A5; margin-bottom: 22px;
  }}
  .actions {{ display: flex; flex-direction: column; gap: 12px; }}
  .btn-safe {{
    display: inline-block; text-align: center; text-decoration: none;
    background: #DC2626; color: #FFFFFF; font-weight: 700; font-size: 14px;
    padding: 12px 20px; border-radius: 10px;
  }}
  .btn-safe:hover {{ background: #B91C1C; }}
  .bypass {{
    font-size: 12px; color: #FCA5A5; opacity: 0.78; text-align: center;
    text-decoration: underline;
  }}
</style>
</head>
<body>
  <div class="card">
    <div class="badge">Bouclier NetDrop</div>
    <h1>Site dangereux bloqué par NetDrop</h1>
    <p>L'accès à ce site a été bloqué car son domaine figure dans une liste récente d'hameçonnage (phishing) ou de distribution de logiciels malveillants.</p>
    <div class="domain">{safe_domain}<br><span style="opacity:0.65">{safe_url[:160]}</span></div>
    <div class="actions">
      <a class="btn-safe" href="netdrop-security://back">Retour en sécurité</a>
      <a class="bypass" href="{proceed_href}">Continuer malgré le risque</a>
    </div>
  </div>
</body>
</html>"""
