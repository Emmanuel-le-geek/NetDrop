"""Moteur de téléchargement vidéo et fichiers directs pour NetDrop (Windows & macOS).

Fonctionnalités :
- Analyse d'URL via yt-dlp (YouTube, TikTok, Facebook, Instagram, Vimeo, X, 1000+ sites)
  avec détection des qualités disponibles (Meilleure, 4K, 1080p, 720p, 480p, Audio MP3).
- Bascule automatique en téléchargement HTTP direct multi-connexions avec reprise (.part)
  lorsqu'un lien pointe vers un fichier direct (MP4, ZIP, ISO, PDF, etc.).
- Détection et installation automatique sans droits admin de ffmpeg (Windows & macOS).
- Mise à jour intégrée de yt-dlp (via pip en mode dev ou binaire standalone en mode figé).
- Exécution des sous-processus sans fenêtre console parasite sous Windows (CREATE_NO_WINDOW).
"""

from __future__ import annotations

from collections import deque
import concurrent.futures
import contextlib
import hashlib
import http.client
import http.server
import json
import logging
import os
import re
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger("netdrop.downloader")

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

UNIVERSAL_CATEGORIES: tuple[str, ...] = (
    "Compressés",
    "Programmes",
    "Images disque",
    "Vidéos",
    "Musique",
    "Documents",
    "Autres",
)

CATEGORY_EXTENSIONS: dict[str, set[str]] = {
    "Compressés": {".rar", ".zip", ".7z", ".tar", ".gz", ".bz2", ".xz", ".tgz"},
    "Programmes": {".exe", ".msi", ".apk", ".dmg", ".pkg", ".deb", ".rpm"},
    "Images disque": {".iso", ".bin", ".cue", ".img"},
    "Vidéos": {".mp4", ".mkv", ".webm", ".avi", ".mov", ".m4v", ".flv", ".wmv"},
    "Musique": {".mp3", ".flac", ".wav", ".m4a", ".ogg", ".opus", ".aac", ".wma"},
    "Documents": {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".csv", ".epub", ".mobi"},
}

DIRECT_BINARY_EXTENSIONS = {
    ".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".tgz",
    ".iso", ".img", ".cue", ".exe", ".msi", ".dmg", ".pkg", ".apk", ".deb", ".rpm",
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".csv",
    ".bin", ".dat", ".torrent", ".epub", ".mobi",
    ".mp3", ".flac", ".wav", ".m4a", ".ogg", ".avi",
}

DIRECT_DOWNLOAD_MIME_TYPES: frozenset[str] = frozenset({
    "application/octet-stream",
    "application/x-rar-compressed",
    "application/vnd.rar",
    "application/zip",
    "application/x-zip-compressed",
    "application/x-7z-compressed",
    "application/x-tar",
    "application/gzip",
    "application/x-gzip",
    "application/x-bzip2",
    "application/x-xz",
    "application/x-msdownload",
    "application/x-msi",
    "application/vnd.android.package-archive",
    "application/x-iso9660-image",
    "application/x-apple-diskimage",
    "application/pdf",
    "application/force-download",
    "application/download",
})

_KNOWN_VIDEO_PLATFORM_RE = re.compile(
    r"(?:^|\.)(?:youtube\.com|youtu\.be|tiktok\.com|facebook\.com|fb\.watch|"
    r"instagram\.com|vimeo\.com|twitter\.com|x\.com|twitch\.tv|dailymotion\.com)$",
    re.IGNORECASE,
)


def get_default_netdrop_downloads_dir() -> Path:
    """Retourne le dossier racine par défaut (`~/Downloads/NetDrop`)."""
    return Path.home() / "Downloads" / "NetDrop"


def guess_category_for_filename(filename_or_ext: str, is_audio: bool = False) -> str:
    """Détermine la catégorie universelle NetDrop d'après le nom ou l'extension de fichier."""
    if is_audio:
        return "Musique"
    raw = str(filename_or_ext or "").strip()
    if not raw:
        return "Autres"
    if raw.lower().startswith(("http://", "https://")):
        try:
            raw = urllib.parse.unquote(urllib.parse.urlparse(raw).path or "")
        except Exception:
            pass
    ext = os.path.splitext(raw)[1].lower()
    if not ext and "." not in raw and len(raw) <= 8:
        ext = f".{raw.lower()}"
    for cat, exts in CATEGORY_EXTENSIONS.items():
        if ext in exts:
            return cat
    return "Autres"


def get_category_download_dir(
    filename_or_ext: str,
    *,
    base_dir: Optional[Path] = None,
    category: str = "",
    is_audio: bool = False,
) -> Path:
    """Retourne le sous-dossier de catégorie (`Downloads\\NetDrop\\<Catégorie>`)."""
    root = Path(base_dir) if base_dir is not None else get_default_netdrop_downloads_dir()
    cat = str(category or "").strip() or guess_category_for_filename(filename_or_ext, is_audio=is_audio)
    dest = root / cat
    dest.mkdir(parents=True, exist_ok=True)
    return dest


def is_direct_attachment_response(content_type: str = "", content_disposition: str = "") -> bool:
    """Retourne True si Content-Disposition est attachment ou Content-Type est un binaire téléchargeable."""
    cd = str(content_disposition or "").lower()
    if "attachment" in cd:
        return True
    raw_ct = str(content_type or "").split(";", 1)[0].strip().lower()
    return raw_ct in DIRECT_DOWNLOAD_MIME_TYPES


def is_known_video_platform_url(url: str) -> bool:
    """Retourne True pour les plateformes vidéo de streaming (YouTube, TikTok, Facebook, etc.)."""
    raw = str(url or "").strip()
    if not raw:
        return False
    try:
        host = (urllib.parse.urlparse(raw).hostname or "").strip().lower()
        if host.startswith("www."):
            host = host[4:]
        return bool(_KNOWN_VIDEO_PLATFORM_RE.search(host))
    except Exception:
        return False


def check_disk_space(dest_dir: Path, required_bytes: int) -> tuple[bool, int, str]:
    """Vérifie l'espace disque libre avant un téléchargement. Retourne (ok, free_bytes, message)."""
    req = max(0, int(required_bytes or 0))
    target = Path(dest_dir)
    probe_dir = target
    try:
        while not probe_dir.exists() and probe_dir != probe_dir.parent:
            probe_dir = probe_dir.parent
        usage = shutil.disk_usage(str(probe_dir))
        free = int(usage.free)
    except Exception:
        return True, 0, ""
    if req > 0 and free < req:
        drive = str(probe_dir.anchor or probe_dir)
        req_txt = f"{req / (1024**3):.2f} Go".replace(".", ",") if req >= 1024**3 else f"{req / (1024**2):.2f} Mo".replace(".", ",")
        free_txt = f"{free / (1024**3):.2f} Go".replace(".", ",") if free >= 1024**3 else f"{free / (1024**2):.2f} Mo".replace(".", ",")
        return False, free, f"Espace disque insuffisant sur {drive} : {req_txt} requis, {free_txt} disponible."
    return True, free, ""

MULTI_CONN_THRESHOLD_BYTES = 2 * 1024 * 1024  # 2 MiB
DEFAULT_DIRECT_CONNECTIONS = 8
ALLOWED_DIRECT_CONNECTIONS = (4, 8, 16, 24)
MAX_CONNECTIONS = 24
AUTO_START_CONNECTIONS = 8
AUTO_SCALE_MAX_CONNECTIONS = 16
AUTO_SCALE_EVAL_SECONDS = 4.0
AUTO_SCALE_SLOW_SEG_BPS = 250 * 1024  # 250 Ko/s par segment
DYNAMIC_SPLIT_MIN_REMAINING = 4 * 1024 * 1024  # 4 MiB
SOCKET_RCVBUF_BYTES = 4 * 1024 * 1024  # 4 MiB (BDP haute latence)
HLS_DEFAULT_CONNECTIONS = 6
HLS_MAX_CONNECTIONS = 8
PROGRESS_THROTTLE_SECONDS = 0.2
HTTP_CHUNK_SIZE = 512 * 1024  # 512 KiB
DISK_WRITE_BUFFER_SIZE = 512 * 1024  # 512 KiB
DISK_FLUSH_INTERVAL_SECONDS = 4.0
HTTP_POOL_MIN_SIZE = 32
YTDLP_HTTP_CHUNK_SIZE = 10 * 1024 * 1024  # 10 MiB


def _build_socket_options(rcvbuf: int = SOCKET_RCVBUF_BYTES) -> list[tuple[int, int, int]]:
    """Options TCP haute latence appliquées avant connect() (Window Scaling + faible latence)."""
    return [
        (socket.IPPROTO_TCP, socket.TCP_NODELAY, 1),
        (socket.SOL_SOCKET, socket.SO_RCVBUF, int(rcvbuf)),
    ]


def _tune_response_socket(resp: Any, rcvbuf: int = SOCKET_RCVBUF_BYTES) -> None:
    """Agrandi SO_RCVBUF (4 Mo) et active TCP_NODELAY=1 sur les sockets urllib ou requests/urllib3."""
    try:
        sock = getattr(getattr(getattr(resp, "fp", None), "raw", None), "_sock", None)
        if sock is None:
            sock = getattr(resp, "fp", None)
        if sock is None:
            # requests.Response -> urllib3 HTTPResponse -> _fp -> fp -> raw -> _sock
            raw = getattr(resp, "raw", None)
            fp = getattr(raw, "_fp", None)
            sock = getattr(getattr(getattr(fp, "fp", None), "raw", None), "_sock", None)
            if sock is None:
                conn = getattr(raw, "_connection", None)
                sock = getattr(conn, "sock", None)
        if sock is not None and hasattr(sock, "setsockopt"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, int(rcvbuf))
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except Exception:
        pass


def _build_high_latency_session(pool_size: int = HTTP_POOL_MIN_SIZE, rcvbuf: int = SOCKET_RCVBUF_BYTES) -> Any:
    """Construit une session requests/urllib3 optimisée haute latence (pool >= 32, SO_RCVBUF=4 Mo, TCP_NODELAY=1)."""
    import requests
    from requests.adapters import HTTPAdapter
    from urllib3.poolmanager import PoolManager

    eff_pool = max(HTTP_POOL_MIN_SIZE, int(pool_size or HTTP_POOL_MIN_SIZE))
    sock_opts = _build_socket_options(rcvbuf)

    class _HighLatencyHTTPAdapter(HTTPAdapter):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self._nd_sock_opts = list(sock_opts)
            super().__init__(*args, **kwargs)

        def init_poolmanager(self, connections: int, maxsize: int, block: bool = False, **pool_kwargs: Any) -> None:
            pool_kwargs.setdefault("socket_options", self._nd_sock_opts)
            self.poolmanager = PoolManager(
                num_pools=connections,
                maxsize=maxsize,
                block=block,
                **pool_kwargs,
            )

        def proxy_manager_for(self, proxy: str, **proxy_kwargs: Any) -> Any:
            proxy_kwargs.setdefault("socket_options", self._nd_sock_opts)
            return super().proxy_manager_for(proxy, **proxy_kwargs)

    session = requests.Session()
    adapter = _HighLatencyHTTPAdapter(
        pool_connections=eff_pool,
        pool_maxsize=eff_pool,
        max_retries=0,
    )
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    session.headers["Accept-Encoding"] = "identity"
    return session

_route_cache_lock = threading.Lock()
_route_cache: dict[str, Any] = {"ts": 0.0, "data": None}


def diagnose_network_route(host: str = "www.youtube.com", port: int = 443, force_refresh: bool = False) -> dict[str, Any]:
    """Micro-diagnostic IPv4 vs IPv6 (mis en cache 5 min) pour choisir la route la plus rapide."""
    now = time.monotonic()
    with _route_cache_lock:
        if not force_refresh and _route_cache["data"] is not None and (now - _route_cache["ts"]) < 300.0:
            return dict(_route_cache["data"])

    def _tcp_probe(family: int) -> Optional[float]:
        t0 = time.monotonic()
        try:
            infos = socket.getaddrinfo(host, port, family, socket.SOCK_STREAM)
            if not infos:
                return None
            sock = socket.create_connection(infos[0][4][:2], timeout=2.0)
            dt_ms = (time.monotonic() - t0) * 1000.0
            sock.close()
            return round(dt_ms, 1)
        except OSError:
            return None

    v4_ms = _tcp_probe(socket.AF_INET)
    v6_ms = _tcp_probe(socket.AF_INET6)

    if v4_ms is not None and (v6_ms is None or v4_ms <= v6_ms * 1.15):
        family = "ipv4"
        source_address = "0.0.0.0"
        best_ms = v4_ms
    elif v6_ms is not None:
        family = "ipv6"
        source_address = "::"
        best_ms = v6_ms
    else:
        family = "ipv4"
        source_address = "0.0.0.0"
        best_ms = None

    if best_ms is None or best_ms > 450:
        rec_conns = 4
    elif best_ms <= 160:
        rec_conns = 8
    else:
        rec_conns = 6

    result = {
        "family": family,
        "source_address": source_address,
        "ipv4_ms": v4_ms,
        "ipv6_ms": v6_ms,
        "recommended_connections": rec_conns,
    }
    with _route_cache_lock:
        _route_cache["ts"] = now
        _route_cache["data"] = dict(result)
    logger.info(
        "Diagnostic réseau : route=%s (source=%s, IPv4=%s ms, IPv6=%s ms, conns=%d)",
        family,
        source_address,
        v4_ms,
        v6_ms,
        rec_conns,
    )
    return result


def _probe_stream_speed(
    url: str,
    headers: Optional[dict[str, str]] = None,
    probe_bytes: int = 256 * 1024,
    timeout: float = 4.5,
) -> dict[str, Any]:
    """Vérifie qu'un flux HTTPS répond HTTP 206 sans 403 et mesure son débit initial."""
    req_hdrs = dict(headers or {})
    req_hdrs.setdefault("User-Agent", USER_AGENT)
    req_hdrs["Range"] = f"bytes=0-{max(1024, probe_bytes) - 1}"
    t0 = time.monotonic()
    try:
        req = urllib.request.Request(url, headers=req_hdrs, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", resp.getcode()))
            data = resp.read(probe_bytes)
            dt = max(0.005, time.monotonic() - t0)
            mbps = (len(data) / (1024.0 * 1024.0)) / dt
            return {
                "ok": status in (200, 206) and len(data) > 0,
                "status": status,
                "bytes": len(data),
                "speed_mbps": round(mbps, 2),
                "error": "",
            }
    except Exception as exc:
        return {
            "ok": False,
            "status": getattr(exc, "code", 0),
            "bytes": 0,
            "speed_mbps": 0.0,
            "error": str(exc),
        }

# URLs de téléchargement officiel des outils
FFMPEG_WIN_URLS = [
    "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
    "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip",
]
FFMPEG_MAC_URLS = [
    "https://evermeet.cx/ffmpeg/getrelease/zip",
]
YTDLP_WIN_BIN_URL = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe"
YTDLP_WIN_NIGHTLY_URL = "https://github.com/yt-dlp/yt-dlp-nightly-builds/releases/latest/download/yt-dlp.exe"
YTDLP_MAC_BIN_URL = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp_macos"
YTDLP_MAC_NIGHTLY_URL = "https://github.com/yt-dlp/yt-dlp-nightly-builds/releases/latest/download/yt-dlp_macos"

YOUTUBE_COOKIE_BROWSERS = ("chrome", "edge", "brave", "firefox")
YOUTUBE_PLAYER_CLIENT_PROFILES: list[list[str]] = [
    ["web_embedded", "default", "-tv", "-tv_downgraded"],
    ["web"],
    ["web_safari"],
    ["mweb"],
]
_js_runtime_warned = False
PROGRESS_EMIT_INTERVAL = 0.15

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_INVALID_FILENAME_RE = re.compile(r'[<>:"/\\|?*\u00b7\r\n\t\x00-\x1f]')
_YTDLP_PROGRESS_RE = re.compile(
    r"\[download\]\s+(?P<pct>\d+(?:\.\d+)?)%\s+of\s+~?\s*(?P<total>[0-9.]+\s*[KMGTP]?i?B)"
    r"(?:\s+at\s+(?P<speed>[0-9.]+\s*[KMGTP]?i?B/s|Unknown\s+B/s))?"
    r"(?:\s+ETA\s+(?P<eta>[0-9:]+|Unknown))?",
    re.IGNORECASE,
)
_YTDLP_DEST_RE = re.compile(
    r"(?:\[download\]\s+Destination:\s+|\[Merger\]\s+Merging formats into\s+\"|\[ExtractAudio\]\s+Destination:\s+|\[download\]\s+)(.+?)(?:\"\s*$|\s+has already been downloaded\s*$|\s*$)"
)
_popen_patch_lock = threading.Lock()
_popen_patch_depth = 0
_orig_subprocess_popen: Any = None


class _DownloadCancelled(Exception):
    """Exception interne levée lorsqu'un utilisateur annule un téléchargement."""


class _DownloadPaused(Exception):
    """Exception interne levée lorsqu'un utilisateur met un téléchargement en pause."""


class _DownloadLinkExpired(Exception):
    """Exception interne levée lorsqu'un lien de téléchargement a expiré (401/403/404/410 ou HTML inattendu)."""

    def __init__(self, reason: str = "Lien expiré", http_status: int = 0) -> None:
        super().__init__(reason)
        self.reason = str(reason or "Lien expiré")
        self.http_status = int(http_status or 0)


def is_expired_link_http_status(code: int) -> bool:
    """Retourne True pour les codes HTTP indiquant un lien temporaire expiré."""
    return int(code or 0) in (401, 403, 404, 410)


class _SharedRateLimiter:
    """Limiteur de débit dynamique partagé entre les threads de téléchargement (octets/s)."""

    def __init__(self, rate_bps: int = 0) -> None:
        self._lock = threading.Lock()
        self._rate_bps = max(0, int(rate_bps or 0))
        self._next_allowed = time.monotonic()

    def set_rate(self, rate_bps: int) -> None:
        with self._lock:
            self._rate_bps = max(0, int(rate_bps or 0))
            self._next_allowed = time.monotonic()

    def get_rate(self) -> int:
        with self._lock:
            return self._rate_bps

    def throttle(self, num_bytes: int, cancel_ev: threading.Event, pause_ev: threading.Event) -> None:
        if num_bytes <= 0:
            return
        with self._lock:
            rate = self._rate_bps
            if rate <= 0:
                return
            now = time.monotonic()
            delay = num_bytes / float(rate)
            if self._next_allowed < now:
                self._next_allowed = now
            target = self._next_allowed + delay
            self._next_allowed = target
            wait_sec = target - now
        if wait_sec > 0:
            deadline = time.monotonic() + min(wait_sec, 5.0)
            while time.monotonic() < deadline:
                if cancel_ev.is_set():
                    raise _DownloadCancelled()
                if pause_ev.is_set():
                    raise _DownloadPaused()
                time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))


def is_youtube_url(url: str) -> bool:
    low = (url or "").lower()
    return any(host in low for host in ("youtube.com", "youtu.be", "music.youtube.com", "m.youtube.com"))


def is_facebook_url(url: str) -> bool:
    low = (url or "").lower()
    return any(host in low for host in ("facebook.com", "fb.watch", "fb.com", "fbcdn.net"))


def is_instagram_url(url: str) -> bool:
    low = (url or "").lower()
    return any(host in low for host in ("instagram.com", "cdninstagram.com"))


_FBCDN_VIDEO_HOST_RE = re.compile(r"^video[-.].*\.fbcdn\.net$", re.IGNORECASE)
_FBCDN_SCONTENT_HOST_RE = re.compile(r"^scontent.*\.fbcdn\.net$", re.IGNORECASE)
_FBCDN_EXTERNAL_HOST_RE = re.compile(r"^external\..*\.fbcdn\.net$", re.IGNORECASE)
_IMAGE_PROXY_PATH_RE = re.compile(r"(?:/emg1/|/t13/|/t45\.|/t39\.|/t1\.|/t51\.|/images?/)", re.IGNORECASE)
_STATIC_ASSET_EXT_RE = re.compile(
    r"\.(?:jpe?g|png|webp|gif|svg|css|js|woff2?|ico|avif|bmp)(?:[?#]|$)",
    re.IGNORECASE,
)
_VIDEO_STREAM_EXT_RE = re.compile(r"\.(?:mp4|webm|mov|m3u8|mpd)(?:[?#]|$)", re.IGNORECASE)
_FB_CANONICAL_VIDEO_RE = re.compile(
    r"(?:facebook\.com/(?:watch/?\?(?:.*&)?v=\d+|reel/\d+|[^/?#]+/videos/\d+|videos/\d+|permalink\.php\?|story\.php\?)|fb\.watch/[A-Za-z0-9_-]+)",
    re.IGNORECASE,
)


def is_facebook_canonical_video_url(url: str) -> bool:
    if not url or not re.match(r"^https?://", url, re.IGNORECASE):
        return False
    return bool(_FB_CANONICAL_VIDEO_RE.search(str(url)))


def is_image_or_proxy_url(url: str) -> bool:
    if not url or not re.match(r"^https?://", url, re.IGNORECASE):
        return False
    try:
        parsed = urllib.parse.urlparse(str(url))
        host = (parsed.hostname or "").lower()
        path = parsed.path or ""
        if _FBCDN_EXTERNAL_HOST_RE.search(host):
            return True
        if _IMAGE_PROXY_PATH_RE.search(path):
            return True
        if _STATIC_ASSET_EXT_RE.search(path):
            return True
        for key, val in urllib.parse.parse_qsl(parsed.query, keep_blank_values=False):
            if key.lower() in ("url", "src", "u", "uri", "image", "img"):
                decoded = urllib.parse.unquote(val or "")
                if re.search(r"/images?/", decoded, re.IGNORECASE) or _STATIC_ASSET_EXT_RE.search(decoded):
                    return True
    except Exception:
        pass
    return False


def is_allowed_media_content_type(content_type: str, url: str = "") -> Optional[bool]:
    raw_ct = str(content_type or "").split(";", 1)[0].strip().lower()
    if not raw_ct:
        return None
    if raw_ct.startswith(("image/", "text/", "font/")) or raw_ct in (
        "application/json",
        "application/javascript",
        "application/x-javascript",
    ):
        return False
    if raw_ct.startswith(("video/", "audio/")) or raw_ct in (
        "application/vnd.apple.mpegurl",
        "application/x-mpegurl",
        "application/dash+xml",
    ):
        return True
    if raw_ct == "application/octet-stream":
        if not url or is_image_or_proxy_url(url):
            return False
        try:
            parsed = urllib.parse.urlparse(str(url))
            host = (parsed.hostname or "").lower()
            path = parsed.path or ""
            if _FBCDN_VIDEO_HOST_RE.search(host):
                return True
            if _VIDEO_STREAM_EXT_RE.search(path):
                return True
            if _FBCDN_SCONTENT_HOST_RE.search(host) and re.search(r"/o1/v/t2/.*\.(?:mp4|webm|mov)$", path, re.IGNORECASE):
                return True
        except Exception:
            return False
        return False
    return False


def is_fbcdn_direct_url(url: str, content_type: str = "") -> bool:
    if not url or not re.match(r"^https?://", url, re.IGNORECASE):
        return False
    if is_image_or_proxy_url(url):
        return False
    ct_ok = is_allowed_media_content_type(content_type, url)
    if ct_ok is False:
        return False
    try:
        parsed = urllib.parse.urlparse(url)
        host = (parsed.hostname or "").lower()
        if not host.endswith("fbcdn.net"):
            return False
        path = parsed.path or ""
        raw_ct = str(content_type or "").split(";", 1)[0].strip().lower()
        if _FBCDN_VIDEO_HOST_RE.search(host):
            return bool(
                _VIDEO_STREAM_EXT_RE.search(path)
                or re.search(r"/o1/v/t2/", path, re.IGNORECASE)
                or re.search(r"/v/t42\.", path, re.IGNORECASE)
                or raw_ct.startswith("video/")
            )
        if _FBCDN_SCONTENT_HOST_RE.search(host):
            return bool(
                raw_ct.startswith("video/")
                or re.search(r"/o1/v/t2/.*\.(?:mp4|webm|mov)$", path, re.IGNORECASE)
            )
        return False
    except Exception:
        return False


def strip_partial_byte_params(url: str) -> str:
    if not url or not re.match(r"^https?://", url, re.IGNORECASE):
        return str(url or "")
    try:
        parsed = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        filtered = [(k, v) for k, v in qs if k.lower() not in ("bytestart", "byteend")]
        if len(filtered) == len(qs):
            return str(url)
        return urllib.parse.urlunparse(parsed._replace(query=urllib.parse.urlencode(filtered)))
    except Exception:
        return str(url)


def is_facebook_login_or_age_error(err: str) -> bool:
    low = (err or "").lower()
    return any(
        needle in low
        for needle in (
            "log in to view",
            "18+ content",
            "login required",
            "cannot parse data",
            "age-restricted",
            "must log in",
            "registered users",
            "sign in to view",
            "--cookies-from-browser",
            "no video formats found",
        )
    )


def build_clean_video_filename(
    title: str,
    url: str = "",
    page_url: str = "",
    ext: str = "mp4",
) -> str:
    clean_ext = (ext or "mp4").lstrip(".").lower()
    if clean_ext not in ("mp4", "webm", "mov", "mkv", "mp3", "m4a"):
        clean_ext = "mp4"
    raw_title = re.sub(r"^\(\d+\)\s*", "", str(title or "").strip()).strip()
    stem = os.path.splitext(raw_title)[0].strip()
    low_stem = stem.lower()
    is_bare_platform = low_stem in ("", "facebook", "instagram", "reel", "watch", "video", "telechargement", "download", "meta")
    if is_bare_platform or _is_generic_media_title(raw_title):
        ref = page_url or url
        m_fb = re.search(r"facebook\.com/(reel|videos|watch)/?(?:\?v=)?(\d+)", ref, re.IGNORECASE)
        if m_fb:
            kind = m_fb.group(1).lower()
            vid = m_fb.group(2)
            return sanitize_filename(f"Facebook_{kind}_{vid}.{clean_ext}")
        m_ig = re.search(r"instagram\.com/(reel|p|tv)/([A-Za-z0-9_-]+)", ref, re.IGNORECASE)
        if m_ig:
            return sanitize_filename(f"Instagram_{m_ig.group(1).lower()}_{m_ig.group(2)}.{clean_ext}")
        if is_facebook_url(ref):
            return sanitize_filename(f"Facebook_video.{clean_ext}")
        if is_instagram_url(ref):
            return sanitize_filename(f"Instagram_video.{clean_ext}")
        return sanitize_filename(f"video.{clean_ext}")
    if not stem:
        stem = "video"
    return sanitize_filename(f"{stem}.{clean_ext}")


def is_hls_url(url: str) -> bool:
    low = (url or "").strip().lower()
    if not low.startswith(("http://", "https://")):
        return False
    return bool(re.search(r"\.m3u8(?:[?#]|$)", low))


_GENERIC_MEDIA_TITLES = {
    "", "video", "telechargement", "index", "master", "playlist",
    "embed", "player", "index-v1-a1", "chunklist",
}


def _is_generic_media_title(title: str) -> bool:
    raw = str(title or "").strip()
    if not raw:
        return True
    stem = os.path.splitext(raw)[0].strip().lower()
    stem = re.sub(r"^\(\d+\)\s*", "", stem).strip(" _-.")
    if re.search(r"(?:r[eé]sultats de la recherche|search results)", stem, re.IGNORECASE):
        return True
    return stem in _GENERIC_MEDIA_TITLES or bool(re.fullmatch(r"index[-_a-z0-9]*", stem))


def _sanitize_http_headers(extra_headers: Optional[dict[str, Any]]) -> dict[str, str]:
    clean: dict[str, str] = {}
    if not isinstance(extra_headers, dict):
        return clean
    allowed = {"referer", "origin", "user-agent", "cookie", "accept", "accept-language"}
    for k, v in extra_headers.items():
        ks = str(k or "").strip()
        vs = str(v or "").strip()
        if not ks or not vs or "\r" in ks or "\n" in ks or "\r" in vs or "\n" in vs:
            continue
        kl = ks.lower()
        if kl in allowed:
            canonical = {
                "referer": "Referer",
                "origin": "Origin",
                "user-agent": "User-Agent",
                "cookie": "Cookie",
                "accept": "Accept",
                "accept-language": "Accept-Language",
            }[kl]
            clean[canonical] = vs
    return clean


def _build_request_headers(extra_headers: Optional[dict[str, Any]] = None) -> dict[str, str]:
    hdrs: dict[str, str] = {
        "User-Agent": USER_AGENT,
        "Accept": "*/*",
    }
    hdrs.update(_sanitize_http_headers(extra_headers))
    return hdrs


def _parse_hls_attributes(attr_str: str) -> dict[str, str]:
    attrs: dict[str, str] = {}
    for m in re.finditer(r'([A-Z0-9-]+)=("([^"]*)"|[^,]*)', attr_str or ""):
        key = m.group(1).upper()
        val = m.group(3) if m.group(3) is not None else m.group(2)
        attrs[key] = val.strip()
    return attrs


def _decrypt_aes128_cbc(data: bytes, key: bytes, iv: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    if not data:
        return b""
    cipher = Cipher(algorithms.AES(key), modes.CBC(iv))
    decryptor = cipher.decryptor()
    plain = decryptor.update(data) + decryptor.finalize()
    if plain:
        pad = plain[-1]
        if 1 <= pad <= 16 and plain[-pad:] == bytes([pad]) * pad:
            plain = plain[:-pad]
    return plain


def _fetch_text_url(url: str, headers: dict[str, str], timeout: float = 20.0) -> tuple[str, str]:
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        final_url = resp.geturl() or url
        raw = resp.read(16 * 1024 * 1024)
    return final_url, raw.decode("utf-8", errors="replace")


def _discover_sibling_master_m3u8(
    media_url: str,
    headers: Optional[dict[str, Any]] = None,
    timeout: float = 2.0,
) -> Optional[dict[str, Any]]:
    """Tente de trouver un master.m3u8 frère ou parent à partir d'une sous-playlist HLS.

    Préserve intégralement la query string (ex. ?t=sig123) et respecte un budget court (~2,2 s).
    """
    raw = (media_url or "").strip()
    if not raw or not is_hls_url(raw):
        return None
    parts = urllib.parse.urlsplit(raw)
    path = parts.path or "/"
    basename = os.path.basename(path).lower()
    if basename in ("master.m3u8", "playlist.m3u8"):
        return None

    parent_dir = path.rsplit("/", 1)[0] if "/" in path else ""
    candidate_paths: list[str] = []
    same_dir_path = f"{parent_dir}/master.m3u8" if parent_dir else "/master.m3u8"
    candidate_paths.append(same_dir_path)
    if parent_dir and "/" in parent_dir:
        grandparent_dir = parent_dir.rsplit("/", 1)[0]
        up_dir_path = f"{grandparent_dir}/master.m3u8" if grandparent_dir else "/master.m3u8"
        if up_dir_path != same_dir_path:
            candidate_paths.append(up_dir_path)

    eff_headers = _build_request_headers(headers)
    deadline = time.monotonic() + max(timeout, 2.2)

    for cand_path in candidate_paths:
        remaining = deadline - time.monotonic()
        if remaining <= 0.1:
            break
        cand_url = urllib.parse.urlunsplit((parts.scheme, parts.netloc, cand_path, parts.query, ""))
        req_timeout = max(0.5, min(timeout, remaining))
        try:
            final_url, text = _fetch_text_url(cand_url, eff_headers, timeout=req_timeout)
        except Exception as exc:
            logger.debug("Probe master.m3u8 frère échoué (%s) : %s", cand_url, exc)
            continue
        if not text or "#EXTM3U" not in text[:256] or "#EXT-X-STREAM-INF:" not in text:
            continue
        parsed = _fetch_and_parse_hls(final_url, headers=eff_headers, timeout=max(1.5, timeout))
        if parsed.get("ok") and parsed.get("variants"):
            logger.info("master.m3u8 frère découvert automatiquement : %s (%d variante(s))", final_url, len(parsed["variants"]))
            out = dict(parsed)
            out["discovered_master_url"] = final_url
            return out
    return None


def _probe_hls_size_and_resolution(
    segments: list[dict[str, Any]],
    headers: Optional[dict[str, Any]],
    total_duration: float,
    probe_resolution: bool = True,
    timeout: float = 2.0,
) -> tuple[int, int]:
    """Estime la taille totale via 4 segments répartis (10 %, 35 %, 60 %, 85 %) en parallèle
    et détecte la hauteur vidéo réelle via ffprobe sur le premier segment échantillonné.
    """
    if not segments:
        return 0, 0
    eff_headers = _build_request_headers(headers)
    n = len(segments)
    if n <= 4:
        sample_indices = list(range(n))
    else:
        sample_indices = []
        for frac in (0.10, 0.35, 0.60, 0.85):
            idx = max(0, min(n - 1, int(n * frac)))
            if idx not in sample_indices:
                sample_indices.append(idx)

    deadline = time.monotonic() + 2.8
    first_idx = sample_indices[0]

    def _probe_one(idx: int) -> tuple[int, int, float, bytes]:
        if time.monotonic() > deadline:
            return idx, 0, 0.0, b""
        seg = segments[idx]
        seg_url = str(seg.get("url") or "")
        if not seg_url:
            return idx, 0, 0.0, b""
        hdrs = dict(eff_headers)
        br = seg.get("byte_range")
        if br is not None:
            hdrs["Range"] = f"bytes={br[0]}-{br[1]}"

        session: Any = None
        try:
            import requests
            session = requests.Session()
            ca_path = ensure_permanent_ca_bundle()
            if ca_path:
                session.verify = ca_path
            session.headers.update(eff_headers)
        except Exception:
            session = None

        def _head_len() -> int:
            if session is not None:
                r = session.head(seg_url, headers=hdrs, timeout=(1.5, timeout), allow_redirects=True)
                if r.status_code < 400:
                    return int(r.headers.get("Content-Length") or 0)
                return 0
            req = urllib.request.Request(seg_url, headers=hdrs, method="HEAD")
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return int(r.headers.get("Content-Length") or 0)

        def _get_bytes(max_read: int) -> tuple[int, bytes]:
            if session is not None:
                with session.get(seg_url, headers=hdrs, stream=True, timeout=(1.5, timeout)) as r:
                    r.raise_for_status()
                    clen = int(r.headers.get("Content-Length") or 0)
                    buf = bytearray()
                    for chunk in r.iter_content(chunk_size=128 * 1024):
                        if not chunk:
                            continue
                        buf.extend(chunk)
                        if len(buf) >= max_read or time.monotonic() > deadline:
                            break
                    eff_len = clen if clen > len(buf) else len(buf)
                    return eff_len, bytes(buf)
            req = urllib.request.Request(seg_url, headers=hdrs, method="GET")
            with urllib.request.urlopen(req, timeout=timeout) as r:
                clen = int(r.headers.get("Content-Length") or 0)
                data = r.read(max_read)
                eff_len = clen if clen > len(data) else len(data)
                return eff_len, data

        seg_len = 0
        got_data = b""
        need_bytes_for_probe = probe_resolution and idx == first_idx and not seg.get("key")
        try:
            if not need_bytes_for_probe:
                try:
                    seg_len = _head_len()
                except Exception:
                    seg_len = 0
            if seg_len <= 0 or need_bytes_for_probe:
                try:
                    cap = 4 * 1024 * 1024 if need_bytes_for_probe else 4 * 1024 * 1024
                    seg_len, got_data = _get_bytes(max_read=cap)
                except Exception:
                    seg_len = 0
        finally:
            if session is not None:
                try:
                    session.close()
                except Exception:
                    pass
        return idx, seg_len, float(seg.get("duration") or 0.0), got_data

    probed_bytes = 0
    probed_dur = 0.0
    probed_count = 0
    seg_probe_bytes = b""

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(sample_indices))) as pool:
        results = list(pool.map(_probe_one, sample_indices))

    for idx, seg_len, seg_dur, got_data in results:
        if seg_len > 0:
            probed_bytes += seg_len
            probed_dur += seg_dur
            probed_count += 1
        if idx == first_idx and got_data:
            seg_probe_bytes = got_data

    est_bytes = 0
    if probed_count > 0 and probed_bytes > 0:
        if total_duration > 0.0 and probed_dur > 0.0:
            est_bytes = int(round((probed_bytes / probed_dur) * total_duration))
        else:
            est_bytes = int(round((probed_bytes / probed_count) * n))

    detected_height = 0
    if probe_resolution and seg_probe_bytes:
        ffprobe = find_ffprobe()
        if ffprobe:
            tmp_ts = None
            try:
                with tempfile.NamedTemporaryFile(suffix=".ts", delete=False) as tf:
                    tf.write(seg_probe_bytes)
                    tmp_ts = Path(tf.name)
                proc = subprocess.run(
                    [
                        ffprobe,
                        "-v", "error",
                        "-select_streams", "v:0",
                        "-show_entries", "stream=height",
                        "-of", "json",
                        str(tmp_ts),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    **_win_subprocess_kwargs(),
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    pdata = json.loads(proc.stdout)
                    streams = pdata.get("streams") or []
                    if streams and isinstance(streams[0], dict):
                        detected_height = int(streams[0].get("height") or 0)
            except Exception as exc:
                logger.debug("ffprobe hauteur segment HLS échoué : %s", exc)
            finally:
                if tmp_ts is not None:
                    try:
                        tmp_ts.unlink(missing_ok=True)
                    except OSError:
                        pass

    return max(0, est_bytes), max(0, detected_height)


def _format_compact_size_fr(num_bytes: int) -> str:
    n = max(0, int(num_bytes or 0))
    if n < 1024**2:
        return f"{n / 1024:.0f} Ko"
    mb = n / (1024**2)
    if n < 1024**3:
        if mb >= 100:
            return f"{mb:.0f} Mo"
        return f"{mb:.1f} Mo".replace(".", ",")
    return f"{n / (1024**3):.2f} Go".replace(".", ",")


def _build_hls_qualities(
    variants: list[dict[str, Any]],
    total_duration: float = 0.0,
    fallback_est_bytes: int = 0,
    detected_height: int = 0,
) -> list[dict[str, Any]]:
    options: list[dict[str, Any]] = []
    sorted_variants: list[dict[str, Any]] = []
    if variants:
        # Dédupliquer par hauteur (garder le plus haut bitrate par résolution), tri décroissant
        best_by_key: dict[tuple[int, int], dict[str, Any]] = {}
        for v in variants:
            h = int(v.get("height") or 0)
            bw = int(v.get("avg_bandwidth") or v.get("bandwidth") or 0)
            key = (h, 0) if h > 0 else (0, bw)
            prev = best_by_key.get(key)
            if prev is None or int(prev.get("avg_bandwidth") or prev.get("bandwidth") or 0) < bw:
                best_by_key[key] = v
        sorted_variants = sorted(
            best_by_key.values(),
            key=lambda x: (int(x.get("height") or 0), int(x.get("avg_bandwidth") or x.get("bandwidth") or 0)),
            reverse=True,
        )

    if len(sorted_variants) >= 2:
        for idx, v in enumerate(sorted_variants):
            h = int(v.get("height") or 0)
            eff_bw = int(v.get("avg_bandwidth") or v.get("bandwidth") or 0)
            if eff_bw > 0 and total_duration > 0.0:
                v_est = int(round((eff_bw / 8.0) * total_duration))
            elif idx == 0 and fallback_est_bytes > 0:
                v_est = int(fallback_est_bytes)
            else:
                v_est = 0
            label = f"{h}p MP4 (HLS)" if h > 0 else f"{max(1, eff_bw // 1000)} kbps MP4 (HLS)"
            options.append({
                "id": f"{h}p" if h > 0 else "best",
                "label": label,
                "format_spec": f"hls:{h}" if h > 0 else "best",
                "is_audio": False,
                "ext": "mp4",
                "max_height": h if h > 0 else None,
                "variant_url": str(v.get("url") or ""),
                "estimated_size": v_est,
                "is_estimated": v_est > 0,
                "is_reencode": False,
                "reencode_height": None,
            })
    else:
        v0 = sorted_variants[0] if sorted_variants else None
        native_height = int(v0.get("height") or 0) if v0 else int(detected_height or 0)
        native_var_url = str(v0.get("url") or "") if v0 else ""
        eff_bw = int(v0.get("avg_bandwidth") or v0.get("bandwidth") or 0) if v0 else 0
        if eff_bw > 0 and total_duration > 0.0:
            native_est = int(round((eff_bw / 8.0) * total_duration))
        else:
            native_est = int(fallback_est_bytes or 0)

        size_suffix = f", ~{_format_compact_size_fr(native_est)}" if native_est > 0 else ""
        if native_height > 0:
            label = f"{native_height}p MP4 (HLS — direct{size_suffix})"
            qid = f"{native_height}p"
        else:
            label = f"Meilleure qualité MP4 (HLS — direct{size_suffix})"
            qid = "best"
        options.append({
            "id": qid,
            "label": label,
            "format_spec": "best",
            "is_audio": False,
            "ext": "mp4",
            "variant_url": native_var_url,
            "estimated_size": native_est,
            "is_estimated": native_est > 0,
            "is_reencode": False,
            "reencode_height": None,
        })

        # Proposer le réencodage H.264 vers les résolutions inférieures (720p / 480p)
        reenc_specs = (
            (720, 2_200_000, 0.55, 0.50),
            (480, 1_000_000, 0.28, 0.25),
        )
        for target_h, bps, cap_ratio, fallback_ratio in reenc_specs:
            if native_height > 0 and target_h >= native_height:
                continue
            if total_duration > 0.0:
                reenc_est = int(round((bps / 8.0) * total_duration))
                if native_est > 0:
                    reenc_est = min(reenc_est, int(round(native_est * cap_ratio)))
            elif native_est > 0:
                reenc_est = int(round(native_est * fallback_ratio))
            else:
                reenc_est = 0
            options.append({
                "id": f"{target_h}p_reencode",
                "label": f"{target_h}p MP4 (réencodé H.264)",
                "format_spec": f"hls_reencode:{target_h}",
                "is_audio": False,
                "ext": "mp4",
                "variant_url": native_var_url,
                "max_height": None,
                "reencode_height": target_h,
                "is_reencode": True,
                "estimated_size": reenc_est,
                "is_estimated": reenc_est > 0,
            })

    audio_est = int(round((320_000 / 8.0) * total_duration)) if total_duration > 0.0 else 0
    options.append({
        "id": "mp3",
        "label": "Audio MP3 (320 kbps)",
        "format_spec": "bestaudio/best",
        "is_audio": True,
        "ext": "mp3",
        "estimated_size": audio_est,
        "is_estimated": audio_est > 0,
        "is_reencode": False,
    })
    return options


def _fetch_and_parse_hls(
    url: str,
    headers: Optional[dict[str, Any]] = None,
    max_height: Optional[int] = None,
    timeout: float = 20.0,
    _depth: int = 0,
    _variants_acc: Optional[list[dict[str, Any]]] = None,
    _selected_variant: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Télécharge et parse une playlist HLS (.m3u8 master ou media)."""
    if _depth > 3:
        return {"ok": False, "error": "Redirections de playlist HLS trop profondes."}
    eff_headers = _build_request_headers(headers)
    try:
        final_url, text = _fetch_text_url(url, eff_headers, timeout=timeout)
    except Exception as exc:
        return {"ok": False, "error": f"Impossible de lire la playlist HLS : {exc}"}

    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    if not lines or not any(ln.startswith("#EXTM3U") for ln in lines[:5]):
        return {"ok": False, "error": "Contenu HLS (.m3u8) invalide."}

    # Playlist Master -> choisir la meilleure variante et parser récursivement
    if any(ln.startswith("#EXT-X-STREAM-INF:") for ln in lines):
        variants: list[dict[str, Any]] = []
        i = 0
        while i < len(lines):
            ln = lines[i]
            if ln.startswith("#EXT-X-STREAM-INF:"):
                attrs = _parse_hls_attributes(ln.split(":", 1)[1])
                bw = int(attrs.get("BANDWIDTH") or 0)
                avg_bw = int(attrs.get("AVERAGE-BANDWIDTH") or 0)
                if bw <= 0 and avg_bw > 0:
                    bw = avg_bw
                res = attrs.get("RESOLUTION") or ""
                w, h = 0, 0
                if "x" in res.lower():
                    parts = res.lower().split("x", 1)
                    try:
                        w = int(parts[0])
                        h = int(parts[1])
                    except ValueError:
                        w, h = 0, 0
                j = i + 1
                while j < len(lines) and lines[j].startswith("#"):
                    j += 1
                if j < len(lines):
                    v_url = urllib.parse.urljoin(final_url, lines[j])
                    variants.append({
                        "url": v_url,
                        "bandwidth": bw,
                        "avg_bandwidth": avg_bw,
                        "width": w,
                        "height": h,
                        "label": f"{h}p" if h > 0 else f"{max(1, bw // 1000)}k",
                    })
                    i = j
            i += 1
        if not variants:
            return {"ok": False, "error": "Aucune variante vidéo trouvée dans le master.m3u8."}

        candidates = list(variants)
        if max_height is not None:
            fitting = [v for v in variants if int(v.get("height") or 0) <= int(max_height)]
            if fitting:
                candidates = fitting
        candidates.sort(key=lambda v: (int(v.get("height") or 0), int(v.get("avg_bandwidth") or v.get("bandwidth") or 0)), reverse=True)
        chosen = candidates[0]
        return _fetch_and_parse_hls(
            chosen["url"],
            headers=eff_headers,
            max_height=max_height,
            timeout=timeout,
            _depth=_depth + 1,
            _variants_acc=variants,
            _selected_variant=chosen,
        )

    # Playlist Media -> extraire segments, clés AES-128 éventuelles et init map fMP4
    media_seq = 0
    cur_dur = 0.0
    cur_key: Optional[dict[str, Any]] = None
    cur_byterange: Optional[tuple[int, int]] = None
    prev_br_end = 0
    init_map_url = ""
    init_map_range: Optional[tuple[int, int]] = None
    segments: list[dict[str, Any]] = []
    total_duration = 0.0

    for ln in lines:
        if ln.startswith("#EXT-X-MEDIA-SEQUENCE:"):
            try:
                media_seq = int(ln.split(":", 1)[1].strip())
            except ValueError:
                media_seq = 0
        elif ln.startswith("#EXT-X-KEY:"):
            attrs = _parse_hls_attributes(ln.split(":", 1)[1])
            method = attrs.get("METHOD", "NONE").upper()
            if method == "NONE":
                cur_key = None
            elif method == "AES-128" and attrs.get("URI"):
                key_url = urllib.parse.urljoin(final_url, attrs["URI"])
                iv_hex = attrs.get("IV") or ""
                cur_key = {"method": method, "uri": key_url, "iv_hex": iv_hex}
            else:
                return {
                    "ok": False,
                    "unsupported_encryption": True,
                    "error": f"Chiffrement HLS non supporté nativement ({method}).",
                }
        elif ln.startswith("#EXT-X-MAP:"):
            attrs = _parse_hls_attributes(ln.split(":", 1)[1])
            if attrs.get("URI"):
                init_map_url = urllib.parse.urljoin(final_url, attrs["URI"])
                br = attrs.get("BYTERANGE")
                if br and "@" in br:
                    try:
                        blen, boff = br.split("@", 1)
                        init_map_range = (int(boff), int(boff) + int(blen) - 1)
                    except ValueError:
                        init_map_range = None
        elif ln.startswith("#EXT-X-BYTERANGE:"):
            spec = ln.split(":", 1)[1].strip()
            try:
                if "@" in spec:
                    blen_s, boff_s = spec.split("@", 1)
                    blen, boff = int(blen_s), int(boff_s)
                else:
                    blen = int(spec)
                    boff = prev_br_end
                cur_byterange = (boff, boff + blen - 1)
                prev_br_end = boff + blen
            except ValueError:
                cur_byterange = None
        elif ln.startswith("#EXTINF:"):
            val = ln.split(":", 1)[1].split(",", 1)[0].strip()
            try:
                cur_dur = max(0.0, float(val))
            except ValueError:
                cur_dur = 0.0
        elif ln.startswith("#"):
            continue
        else:
            seg_url = urllib.parse.urljoin(final_url, ln)
            seq_num = media_seq + len(segments)
            segments.append({
                "index": len(segments),
                "seq": seq_num,
                "url": seg_url,
                "duration": cur_dur,
                "key": dict(cur_key) if cur_key else None,
                "byte_range": cur_byterange,
            })
            total_duration += cur_dur
            cur_dur = 0.0
            cur_byterange = None

    if not segments:
        return {"ok": False, "error": "Aucun segment média trouvé dans la playlist HLS."}

    return {
        "ok": True,
        "playlist_url": final_url,
        "variants": list(_variants_acc or []),
        "selected_variant": dict(_selected_variant) if _selected_variant else None,
        "segments": segments,
        "total_duration": total_duration,
        "init_map_url": init_map_url,
        "init_map_range": init_map_range,
        "headers": eff_headers,
    }


def is_youtube_reload_error(err: str) -> bool:
    low = (err or "").lower()
    return any(
        needle in low
        for needle in (
            "the page needs to be reloaded",
            "page needs to be reloaded",
        )
    )


def is_youtube_bot_error(err: str) -> bool:
    low = (err or "").lower()
    return any(
        needle in low
        for needle in (
            "sign in to confirm you're not a bot",
            "sign in to confirm you’re not a bot",
            "confirm you're not a bot",
            "confirm you’re not a bot",
            "--cookies-from-browser",
            "not a bot",
        )
    )


def is_format_unavailable_error(err: str) -> bool:
    low = (err or "").lower()
    return "requested format is not available" in low or "format is not available" in low


def is_http_403_error(err: str) -> bool:
    low = (err or "").lower()
    return any(
        needle in low
        for needle in (
            "http error 403",
            "403: forbidden",
            "403 forbidden",
        )
    ) or ("unable to download video data" in low and "403" in low)


def is_drm_protected_error(err: str) -> bool:
    low = (err or "").lower()
    return any(
        needle in low
        for needle in (
            "drm protected",
            "this video is drm",
            "protected by drm",
            "protégée par drm",
            "protegee par drm",
        )
    )


def is_youtube_retryable_error(err: str) -> bool:
    return (
        is_youtube_bot_error(err)
        or is_youtube_reload_error(err)
        or is_format_unavailable_error(err)
        or is_http_403_error(err)
        or is_drm_protected_error(err)
    )


def _clear_ytdlp_cache(ydl: Any = None) -> None:
    """Vide le cache yt-dlp (tokens/signatures expirés) sans jamais lever d'erreur."""
    try:
        if ydl is not None and hasattr(ydl, "cache") and ydl.cache is not None:
            ydl.cache.remove()
            return
    except Exception as exc:
        logger.debug("ydl.cache.remove() échoué: %s", exc)
    try:
        import yt_dlp
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True}) as tmp_ydl:
            tmp_ydl.cache.remove()
    except Exception as exc:
        logger.debug("Suppression cache yt-dlp échouée: %s", exc)
    # Filet de sécurité : nettoyer aussi les dossiers de cache standard
    candidates: list[Path] = []
    if sys.platform == "win32":
        for env_key in ("LOCALAPPDATA", "APPDATA"):
            base = os.environ.get(env_key)
            if base:
                candidates.append(Path(base) / "yt-dlp" / "cache")
    else:
        candidates.append(Path.home() / ".cache" / "yt-dlp")
    for cdir in candidates:
        try:
            if cdir.is_dir():
                shutil.rmtree(cdir, ignore_errors=True)
        except OSError:
            pass


def _cleanup_stage_partials(stage_dir: Path) -> None:
    """Supprime les fichiers .part / .ytdl corrompus dans stage_dir avant une relance 403."""
    if not stage_dir.is_dir():
        return
    for p in list(stage_dir.iterdir()):
        if not p.is_file():
            continue
        low = p.name.lower()
        if low.endswith((".part", ".ytdl")) or ".part-frag" in low:
            try:
                p.unlink()
            except OSError:
                pass


def is_cookie_db_locked_error(err: str) -> bool:
    low = (err or "").lower()
    return any(
        needle in low
        for needle in (
            "could not copy",
            "cookie database",
            "database is locked",
            "failed to decrypt",
            "dpapi",
            "permission denied",
            "winerror 32",
            "being used by another process",
        )
    )


def format_ytdlp_error(err: str, cookies_mode: str = "none", url: str = "") -> str:
    raw = str(err or "Impossible de télécharger cette vidéo.").strip()
    low = raw.lower()
    if cookies_mode in YOUTUBE_COOKIE_BROWSERS and is_cookie_db_locked_error(raw):
        browser_label = cookies_mode.capitalize()
        return (
            f"La base de cookies de {browser_label} est verrouillée (navigateur ouvert). "
            f"Fermez {browser_label} quelques secondes puis réessayez, "
            "ou utilisez un fichier cookies.txt dans le menu « Cookies de session »."
        )
    if is_drm_protected_error(raw):
        return "Cette vidéo est protégée par DRM et ne peut pas être téléchargée."

    is_fb = is_facebook_url(url) or "[facebook" in low or "facebook.com" in low
    is_ig = is_instagram_url(url) or "[instagram" in low or "instagram.com" in low
    is_yt = is_youtube_url(url) or "[youtube" in low or ("youtube" in low and not is_fb and not is_ig)

    if is_fb and (is_facebook_login_or_age_error(raw) or is_youtube_bot_error(raw)):
        return (
            "Cette vidéo Facebook nécessite une connexion (contenu restreint ou 18+). "
            "Connectez-vous à Facebook dans le navigateur NetDrop ou sélectionnez le navigateur / "
            "fichier cookies.txt ci-dessous."
        )
    if is_ig and (is_facebook_login_or_age_error(raw) or is_youtube_bot_error(raw)):
        return (
            "Cette vidéo Instagram nécessite une connexion (contenu privé ou restreint). "
            "Connectez-vous à Instagram dans le navigateur NetDrop ou sélectionnez le navigateur / "
            "fichier cookies.txt dans « Cookies de session »."
        )
    if is_yt or (not url and not is_fb and not is_ig):
        if is_youtube_reload_error(raw):
            return (
                "YouTube a demandé le rechargement de la page malgré tous les clients de secours. "
                "Utilisez « Vérifier la mise à jour du moteur vidéo » dans Paramètres ou sélectionnez "
                "votre navigateur (ou importez cookies.txt) dans le menu « Cookies de session »."
            )
        if is_youtube_bot_error(raw):
            return (
                "YouTube demande une vérification anti-bot malgré tous les clients de secours. "
                "Utilisez « Vérifier la mise à jour du moteur vidéo » dans Paramètres ou choisissez "
                "votre navigateur (Chrome, Edge, Brave, Firefox) / importez cookies.txt dans « Cookies de session »."
            )
    elif is_youtube_bot_error(raw) or is_facebook_login_or_age_error(raw):
        return (
            "Ce site demande une connexion ou des cookies de session valides. "
            "Connectez-vous dans le navigateur NetDrop ou sélectionnez votre navigateur / "
            "fichier cookies.txt dans le menu « Cookies de session »."
        )
    cleaned = re.sub(r"yt[-_]?dlp", "moteur vidéo", raw, flags=re.IGNORECASE)
    cleaned = re.sub(r"ffmpeg", "composant média", cleaned, flags=re.IGNORECASE)
    return cleaned


def _find_chromium_user_data_dir(browser: str) -> Optional[Path]:
    """Localise le dossier User Data d'un navigateur Chromium (Chrome, Edge, Brave)."""
    name = (browser or "").strip().lower()
    if sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA") or ""
        if not local_app:
            return None
        base = Path(local_app)
        rel_map = {
            "chrome": base / "Google" / "Chrome" / "User Data",
            "edge": base / "Microsoft" / "Edge" / "User Data",
            "brave": base / "BraveSoftware" / "Brave-Browser" / "User Data",
        }
    elif sys.platform == "darwin":
        support = Path.home() / "Library" / "Application Support"
        rel_map = {
            "chrome": support / "Google" / "Chrome",
            "edge": support / "Microsoft Edge",
            "brave": support / "BraveSoftware" / "Brave-Browser",
        }
    else:
        cfg = Path.home() / ".config"
        rel_map = {
            "chrome": cfg / "google-chrome",
            "edge": cfg / "microsoft-edge",
            "brave": cfg / "BraveSoftware" / "Brave-Browser",
        }
    cand = rel_map.get(name)
    if cand and cand.is_dir():
        return cand
    return None


def _try_copy_chromium_cookies_profile(browser: str) -> Optional[Path]:
    """Tente de copier temporairement la base Cookies Chromium (lecture seule si accessible).

    Retourne le chemin d'un dossier profil temporaire à supprimer par l'appelant,
    ou None si le fichier est absent ou verrouillé par le navigateur.
    """
    name = (browser or "").strip().lower()
    if name not in ("chrome", "edge", "brave"):
        return None
    user_data = _find_chromium_user_data_dir(name)
    if user_data is None:
        return None
    cookie_candidates = [
        Path("Default") / "Network" / "Cookies",
        Path("Default") / "Cookies",
    ]
    src_rel: Optional[Path] = None
    for rel in cookie_candidates:
        if (user_data / rel).is_file():
            src_rel = rel
            break
    if src_rel is None:
        return None

    tmp_dir = Path(tempfile.mkdtemp(prefix=f"netdrop_{name}_ck_"))
    try:
        dest_cookie = tmp_dir / src_rel
        dest_cookie.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(user_data / src_rel, dest_cookie)
        local_state = user_data / "Local State"
        if local_state.is_file():
            try:
                shutil.copy2(local_state, tmp_dir / "Local State")
            except OSError:
                pass
        return tmp_dir
    except OSError as exc:
        logger.debug("Copie temporaire des cookies %s impossible : %s", name, exc)
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return None


def get_browser_profile_dir() -> Path:
    """Retourne le dossier de profil persistant du navigateur intégré NetDrop."""
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "NetDrop" / "browser_profile"
    elif sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        base = (Path(appdata) / "NetDrop" / "browser_profile") if appdata else (Path.home() / ".netdrop" / "browser_profile")
    else:
        base = Path.home() / ".netdrop" / "browser_profile"
    base.mkdir(parents=True, exist_ok=True)
    return base


def get_browser_cookies_txt_path() -> Path:
    """Retourne le chemin du fichier cookies Netscape exporté par le navigateur intégré."""
    return get_browser_profile_dir() / "netdrop_cookies.txt"


def write_netscape_cookies_file(cookies: list[dict[str, Any]], dest_path: Optional[Path] = None) -> str:
    """Écrit de façon atomique une liste de cookies au format Netscape HTTP Cookie File."""
    target = Path(dest_path) if dest_path is not None else get_browser_cookies_txt_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# Netscape HTTP Cookie File", "# Exported automatically by NetDrop"]
    for ck in cookies:
        if not isinstance(ck, dict):
            continue
        domain = str(ck.get("domain") or "").strip()
        name = str(ck.get("name") or "").strip()
        if not domain or not name:
            continue
        include_sub = "TRUE" if domain.startswith(".") else "FALSE"
        path = str(ck.get("path") or "/").strip() or "/"
        secure = "TRUE" if ck.get("secure") else "FALSE"
        try:
            expires_val = int(float(ck.get("expires") or 0))
            if expires_val < 0:
                expires_val = 0
        except (TypeError, ValueError):
            expires_val = 0
        value = str(ck.get("value") or "").replace("\r", "").replace("\n", "").replace("\t", "")
        lines.append(f"{domain}\t{include_sub}\t{path}\t{secure}\t{expires_val}\t{name}\t{value}")
    payload = ("\n".join(lines) + "\n").encode("utf-8")
    tmp = target.with_name(f"{target.name}.tmp")
    tmp.write_bytes(payload)
    os.replace(tmp, target)
    return str(target)


def _apply_cookies_to_ydl_opts(
    opts: dict[str, Any],
    cookies_mode: str = "none",
    cookies_file: str = "",
    alt_clients: bool = False,
    player_clients: Optional[list[str]] = None,
    cookies_profile: Optional[str] = None,
) -> dict[str, Any]:
    mode = (cookies_mode or "none").strip().lower()
    if mode in YOUTUBE_COOKIE_BROWSERS:
        opts["cookiesfrombrowser"] = (mode, cookies_profile) if cookies_profile else (mode,)
    elif mode == "file" and cookies_file and Path(cookies_file).is_file():
        opts["cookiefile"] = str(cookies_file)
    elif mode in ("netdrop", "none"):
        nd_ck = get_browser_cookies_txt_path()
        try:
            if nd_ck.is_file() and nd_ck.stat().st_size > 64:
                opts["cookiefile"] = str(nd_ck)
        except OSError:
            pass
    chosen_clients = list(player_clients) if player_clients else (list(YOUTUBE_PLAYER_CLIENT_PROFILES[1]) if alt_clients else None)
    if chosen_clients:
        opts["extractor_args"] = {"youtube": {"player_client": chosen_clients}}
    return opts


def _detect_js_runtimes() -> dict[str, dict[str, str]]:
    """Détecte les runtimes JavaScript disponibles (deno, node, bun, quickjs) pour les challenges EJS yt-dlp."""
    global _js_runtime_warned
    runtimes: dict[str, dict[str, str]] = {}
    checks: list[tuple[str, list[str], list[Path]]] = [
        (
            "deno",
            ["deno"],
            [
                Path.home() / ".deno" / "bin" / "deno.exe",
                Path.home() / ".deno" / "bin" / "deno",
                Path("/opt/homebrew/bin/deno"),
            ],
        ),
        (
            "node",
            ["node"],
            [
                Path(r"C:\Program Files\nodejs\node.exe"),
                Path(r"C:\Program Files (x86)\nodejs\node.exe"),
                Path("/opt/homebrew/bin/node"),
                Path("/usr/local/bin/node"),
            ],
        ),
        (
            "bun",
            ["bun"],
            [
                Path.home() / ".bun" / "bin" / "bun.exe",
                Path.home() / ".bun" / "bin" / "bun",
                Path("/opt/homebrew/bin/bun"),
            ],
        ),
        (
            "quickjs",
            ["qjs", "quickjs"],
            [
                Path("/opt/homebrew/bin/qjs"),
                Path("/usr/local/bin/qjs"),
            ],
        ),
    ]
    for rt_name, bins, extra_paths in checks:
        found: Optional[str] = None
        for b in bins:
            w = shutil.which(b)
            if w:
                found = w
                break
        if not found:
            for p in extra_paths:
                try:
                    if p.is_file():
                        found = str(p)
                        break
                except OSError:
                    continue
        if found:
            runtimes[rt_name] = {"path": found}

    if not runtimes:
        if not _js_runtime_warned:
            _js_runtime_warned = True
            logger.warning(
                "Aucun runtime JavaScript (deno/node/bun/quickjs) détecté : "
                "certains formats YouTube peuvent échouer sur les challenges EJS."
            )
    else:
        logger.info("Runtime(s) JS détecté(s) pour yt-dlp : %s", ", ".join(runtimes.keys()))
    return runtimes


def _apply_js_runtime_to_ydl_opts(opts: dict[str, Any]) -> dict[str, Any]:
    runtimes = _detect_js_runtimes()
    if runtimes:
        opts.setdefault("js_runtimes", runtimes)
        opts.setdefault("remote_components", ["ejs:github"])
    return opts


def _apply_js_runtime_to_cli_cmd(cmd: list[str]) -> list[str]:
    runtimes = _detect_js_runtimes()
    if runtimes:
        for rt_name, cfg in runtimes.items():
            rt_path = cfg.get("path") if isinstance(cfg, dict) else ""
            if rt_path:
                cmd.extend(["--js-runtimes", f"{rt_name}:{rt_path}"])
            else:
                cmd.extend(["--js-runtimes", rt_name])
        cmd.extend(["--remote-components", "ejs:github"])
    return cmd


def _apply_http_headers_to_ydl_opts(opts: dict[str, Any], http_headers: Optional[dict[str, Any]]) -> dict[str, Any]:
    clean = _sanitize_http_headers(http_headers)
    if clean:
        merged = dict(opts.get("http_headers") or {})
        merged.update(clean)
        opts["http_headers"] = merged
    return opts


def _apply_http_headers_to_cli_cmd(cmd: list[str], http_headers: Optional[dict[str, Any]]) -> list[str]:
    clean = _sanitize_http_headers(http_headers)
    for k, v in clean.items():
        if k == "Referer":
            cmd.extend(["--referer", v])
        elif k == "User-Agent":
            cmd.extend(["--user-agent", v])
        else:
            cmd.extend(["--add-header", f"{k}:{v}"])
    return cmd


def _apply_cookies_to_cli_cmd(
    cmd: list[str],
    cookies_mode: str = "none",
    cookies_file: str = "",
    alt_clients: bool = False,
    player_clients: Optional[list[str]] = None,
    cookies_profile: Optional[str] = None,
) -> list[str]:
    mode = (cookies_mode or "none").strip().lower()
    if mode in YOUTUBE_COOKIE_BROWSERS:
        browser_arg = f"{mode}:{cookies_profile}" if cookies_profile else mode
        cmd.extend(["--cookies-from-browser", browser_arg])
    elif mode == "file" and cookies_file and Path(cookies_file).is_file():
        cmd.extend(["--cookies", str(cookies_file)])
    elif mode in ("netdrop", "none"):
        nd_ck = get_browser_cookies_txt_path()
        try:
            if nd_ck.is_file() and nd_ck.stat().st_size > 64:
                cmd.extend(["--cookies", str(nd_ck)])
        except OSError:
            pass
    chosen_clients = list(player_clients) if player_clients else (list(YOUTUBE_PLAYER_CLIENT_PROFILES[1]) if alt_clients else None)
    if chosen_clients:
        clients_csv = ",".join(chosen_clients)
        cmd.extend(["--extractor-args", f"youtube:player_client={clients_csv}"])
    return cmd


def get_tools_dir() -> Path:
    """Retourne le dossier utilisateur dédié aux outils externes (ffmpeg, yt-dlp)."""
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "NetDrop" / "bin"
    elif sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        base = (Path(appdata) / "NetDrop" / "bin") if appdata else (Path.home() / ".netdrop" / "bin")
    else:
        base = Path.home() / ".netdrop" / "bin"
    base.mkdir(parents=True, exist_ok=True)
    return base


_ca_bundle_lock = threading.Lock()
_CACHED_CACERT_BYTES: Optional[bytes] = None


def get_certs_dir() -> Path:
    """Retourne le dossier permanent des certificats TLS (jamais dans %TEMP%/_MEIxxxxxx)."""
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "NetDrop" / "certs"
    elif sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        base = (Path(appdata) / "NetDrop" / "certs") if appdata else (Path.home() / ".netdrop" / "certs")
    else:
        base = Path.home() / ".netdrop" / "certs"
    base.mkdir(parents=True, exist_ok=True)
    return base


def get_permanent_cacert_path() -> Path:
    """Retourne le chemin permanent de cacert.pem."""
    return get_certs_dir() / "cacert.pem"


def _export_system_ca_bundle_pem() -> bytes:
    """Exporte les certificats racine du système au format PEM en dernier repli."""
    try:
        ctx = ssl.create_default_context()
        der_certs = ctx.get_ca_certs(binary_form=True)
        if not der_certs:
            return b""
        parts = [ssl.DER_cert_to_PEM_cert(der) for der in der_certs]
        return "".join(parts).encode("ascii", errors="ignore")
    except Exception as exc:
        logger.debug("Export des certificats système impossible : %s", exc)
        return b""


def _write_cacert_atomic(perm_path: Path, data: bytes) -> None:
    perm_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = perm_path.with_name(f"{perm_path.name}.tmp")
    tmp_path.write_bytes(data)
    os.replace(tmp_path, perm_path)


def ensure_permanent_ca_bundle(force_refresh: bool = False) -> str:
    """Garantit un fichier cacert.pem permanent et configure SSL_CERT_FILE / REQUESTS_CA_BUNDLE / CURL_CA_BUNDLE."""
    global _CACHED_CACERT_BYTES
    with _ca_bundle_lock:
        perm_path = get_permanent_cacert_path()
        src_bytes: Optional[bytes] = None

        try:
            import certifi
            where_str = certifi.where()
            if where_str:
                where_path = Path(where_str)
                if where_path.is_file() and where_path.stat().st_size > 1024:
                    src_bytes = where_path.read_bytes()
                    _CACHED_CACERT_BYTES = src_bytes
        except Exception as exc:
            logger.debug("Lecture certifi.where() impossible : %s", exc)

        try:
            if src_bytes is not None:
                need_write = force_refresh or (not perm_path.is_file())
                if not need_write:
                    try:
                        need_write = perm_path.stat().st_size != len(src_bytes) or perm_path.read_bytes() != src_bytes
                    except OSError:
                        need_write = True
                if need_write:
                    _write_cacert_atomic(perm_path, src_bytes)
            elif perm_path.is_file() and perm_path.stat().st_size > 1024:
                try:
                    _CACHED_CACERT_BYTES = perm_path.read_bytes()
                except OSError:
                    pass
            elif _CACHED_CACERT_BYTES and len(_CACHED_CACERT_BYTES) > 1024:
                _write_cacert_atomic(perm_path, _CACHED_CACERT_BYTES)
            else:
                sys_pem = _export_system_ca_bundle_pem()
                if len(sys_pem) > 1024:
                    _CACHED_CACERT_BYTES = sys_pem
                    _write_cacert_atomic(perm_path, sys_pem)
        except Exception as exc:
            logger.warning("Écriture du bundle CA permanent impossible (%s) : %s", perm_path, exc)

        if perm_path.is_file() and perm_path.stat().st_size > 1024:
            ca_str = str(perm_path)
            os.environ["SSL_CERT_FILE"] = ca_str
            os.environ["REQUESTS_CA_BUNDLE"] = ca_str
            os.environ["CURL_CA_BUNDLE"] = ca_str
            return ca_str
        return ""


def is_tls_ca_bundle_error(exc_or_msg: Any) -> bool:
    """Détecte une erreur de bundle CA TLS manquant ou chemin _MEI invalide."""
    low = str(exc_or_msg or "").lower()
    if "could not find a suitable tls ca certificate bundle" in low:
        return True
    if "requests_ca_bundle" in low or "ssl_cert_file" in low:
        return True
    if "invalid path" in low and any(tok in low for tok in ("cacert", "cert", ".pem", "_mei", "tls", "ssl")):
        return True
    return False


def _recover_tls_session(session: Any) -> str:
    """Restaure le certificat CA permanent (ou truststore système) et met à jour session.verify."""
    ca_path = ensure_permanent_ca_bundle(force_refresh=True)
    if session is not None:
        if ca_path and Path(ca_path).is_file():
            session.verify = ca_path
        else:
            try:
                import truststore
                truststore.inject_into_ssl()
                session.verify = True
            except Exception as exc:
                logger.warning("Fallback truststore indisponible : %s", exc)
    return ca_path


# Initialise immédiatement le certificat TLS permanent et précharge requests sur le thread principal
# (évite tout deadlock GC tkinter.font.Font.__del__ lors d'un import paresseux depuis un worker HLS).
try:
    ensure_permanent_ca_bundle()
except Exception:
    pass
try:
    import requests as _requests_preload  # noqa: F401
except Exception:
    pass


def _win_subprocess_kwargs() -> dict[str, Any]:
    """Arguments pour masquer toute fenêtre console noire sous Windows."""
    if sys.platform != "win32":
        return {}
    kwargs: dict[str, Any] = {}
    create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    kwargs["creationflags"] = create_no_window
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = 0  # SW_HIDE
    kwargs["startupinfo"] = startupinfo
    return kwargs


@contextlib.contextmanager
def _suppress_windows_console_popups() -> Any:
    """Empêche yt-dlp d'ouvrir une console noire lors de ses appels ffmpeg sous Windows."""
    if sys.platform != "win32":
        yield
        return

    global _popen_patch_depth, _orig_subprocess_popen
    create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

    def _silent_popen(*args: Any, **kwargs: Any) -> Any:
        flags = int(kwargs.get("creationflags", 0) or 0)
        kwargs["creationflags"] = flags | create_no_window
        if "startupinfo" not in kwargs or kwargs["startupinfo"] is None:
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = 0
            kwargs["startupinfo"] = si
        return _orig_subprocess_popen(*args, **kwargs)

    with _popen_patch_lock:
        if _popen_patch_depth == 0:
            _orig_subprocess_popen = subprocess.Popen
            subprocess.Popen = _silent_popen  # type: ignore[misc]
        _popen_patch_depth += 1
    try:
        yield
    finally:
        with _popen_patch_lock:
            _popen_patch_depth -= 1
            if _popen_patch_depth == 0 and _orig_subprocess_popen is not None:
                subprocess.Popen = _orig_subprocess_popen  # type: ignore[misc]
                _orig_subprocess_popen = None


def sanitize_filename(name: str, max_len: int = 160) -> str:
    """Nettoie un nom de fichier pour Windows, macOS et Android."""
    raw = (name or "").strip()
    stem, ext = os.path.splitext(raw)
    if ext and re.fullmatch(r"\.[A-Za-z0-9]{1,15}", ext):
        ext = ext.lower()
    else:
        stem = raw
        ext = ""
    cleaned_stem = stem.replace("..", "_")
    cleaned_stem = _INVALID_FILENAME_RE.sub("_", cleaned_stem)
    cleaned_stem = re.sub(r"\s+", " ", cleaned_stem)
    cleaned_stem = re.sub(r"_+", "_", cleaned_stem).strip(" ._")
    if not cleaned_stem:
        cleaned_stem = "telechargement"
    keep = max(1, max_len - len(ext))
    if len(cleaned_stem) > keep:
        cleaned_stem = cleaned_stem[:keep].rstrip(" ._") or "telechargement"
    return cleaned_stem + ext


def make_unique_path(dest_dir: Path, filename: str) -> Path:
    """Évite d'écraser un fichier existant en ajoutant ' (1)', ' (2)', etc."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    safe = sanitize_filename(filename)
    candidate = dest_dir / safe
    if not candidate.exists():
        return candidate
    stem = candidate.stem
    suffix = candidate.suffix
    for i in range(1, 1000):
        alt = dest_dir / f"{stem} ({i}){suffix}"
        if not alt.exists():
            return alt
    return dest_dir / f"{stem}_{uuid.uuid4().hex[:6]}{suffix}"


def format_duration(seconds: Optional[float]) -> str:
    if seconds is None or seconds < 0:
        return "—"
    total = int(round(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _parse_size_str(text: str) -> int:
    """Convertit '12.4MiB' / '5.2 MB' en octets."""
    m = re.match(r"([0-9.]+)\s*([KMGTP]?)(i?)B", (text or "").strip(), re.IGNORECASE)
    if not m:
        return 0
    val = float(m.group(1))
    unit = m.group(2).upper()
    binary = bool(m.group(3))
    base = 1024 if binary else 1000
    mult = {"": 1, "K": base, "M": base**2, "G": base**3, "T": base**4, "P": base**5}.get(unit, 1)
    return int(val * mult)


def _parse_eta_str(text: str) -> Optional[float]:
    if not text or text.lower() == "unknown":
        return None
    parts = text.strip().split(":")
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        return None
    if len(nums) == 2:
        return float(nums[0] * 60 + nums[1])
    if len(nums) == 3:
        return float(nums[0] * 3600 + nums[1] * 60 + nums[2])
    return None


def _make_executable(path: Path) -> None:
    if sys.platform != "win32":
        mode = path.stat().st_mode
        path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


# ---------------------------------------------------------------------------
# Détection et installation automatique de ffmpeg
# ---------------------------------------------------------------------------

def find_ffmpeg() -> Optional[str]:
    """Localise ffmpeg sur le système ou dans le dossier outils NetDrop."""
    exe_name = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"

    candidates: list[Path] = [
        get_tools_dir() / exe_name,
        Path(sys.executable).resolve().parent / exe_name,
    ]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / exe_name)
    if sys.platform == "darwin":
        candidates.extend([
            Path("/opt/homebrew/bin/ffmpeg"),
            Path("/usr/local/bin/ffmpeg"),
        ])

    for cand in candidates:
        try:
            if cand.is_file():
                return str(cand)
        except OSError:
            continue

    which_path = shutil.which("ffmpeg")
    if which_path:
        return which_path
    return None


def find_ffprobe() -> Optional[str]:
    """Localise ffprobe à côté de ffmpeg ou dans le PATH."""
    exe_name = "ffprobe.exe" if sys.platform == "win32" else "ffprobe"
    ff = find_ffmpeg()
    if ff:
        sibling = Path(ff).resolve().parent / exe_name
        if sibling.is_file():
            return str(sibling)
    candidates: list[Path] = [
        get_tools_dir() / exe_name,
        Path(sys.executable).resolve().parent / exe_name,
    ]
    if sys.platform == "darwin":
        candidates.extend([
            Path("/opt/homebrew/bin/ffprobe"),
            Path("/usr/local/bin/ffprobe"),
        ])
    for cand in candidates:
        try:
            if cand.is_file():
                return str(cand)
        except OSError:
            continue
    return shutil.which("ffprobe")


def probe_media_codecs(file_path: Path) -> dict[str, Any]:
    """Inspecte les codecs vidéo/audio réels via ffprobe (ou ffmpeg -i en repli)."""
    result: dict[str, Any] = {
        "has_video": False,
        "has_audio": False,
        "video_codec": "",
        "pix_fmt": "",
        "audio_codec": "",
        "width": 0,
        "height": 0,
    }
    if not file_path.is_file():
        return result

    ffprobe = find_ffprobe()
    if ffprobe:
        try:
            proc = subprocess.run(
                [
                    ffprobe,
                    "-v", "error",
                    "-print_format", "json",
                    "-show_streams",
                    str(file_path),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
                **_win_subprocess_kwargs(),
            )
            if proc.returncode == 0 and proc.stdout.strip():
                data = json.loads(proc.stdout)
                for st in data.get("streams") or []:
                    if not isinstance(st, dict):
                        continue
                    ctype = str(st.get("codec_type") or "").lower()
                    cname = str(st.get("codec_name") or "").lower()
                    if ctype == "video" and not result["has_video"]:
                        result["has_video"] = True
                        result["video_codec"] = cname
                        result["pix_fmt"] = str(st.get("pix_fmt") or "").lower()
                        try:
                            result["width"] = int(st.get("width") or 0)
                            result["height"] = int(st.get("height") or 0)
                        except (TypeError, ValueError):
                            pass
                    elif ctype == "audio" and not result["has_audio"]:
                        result["has_audio"] = True
                        result["audio_codec"] = cname
                return result
        except Exception as exc:
            logger.debug("ffprobe a échoué sur %s : %s", file_path, exc)

    ffmpeg = find_ffmpeg()
    if ffmpeg:
        try:
            proc = subprocess.run(
                [ffmpeg, "-hide_banner", "-i", str(file_path)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=25,
                **_win_subprocess_kwargs(),
            )
            out = (proc.stderr or "") + "\n" + (proc.stdout or "")
            mv = re.search(r"Stream\s+#\d+:\d+.*Video:\s*([a-zA-Z0-9_]+)(?:.*?(yuv\w+))?", out)
            if mv:
                result["has_video"] = True
                result["video_codec"] = mv.group(1).lower()
                if mv.group(2):
                    result["pix_fmt"] = mv.group(2).lower()
            ma = re.search(r"Stream\s+#\d+:\d+.*Audio:\s*([a-zA-Z0-9_]+)", out)
            if ma:
                result["has_audio"] = True
                result["audio_codec"] = ma.group(1).lower()
        except Exception as exc:
            logger.debug("ffmpeg -i a échoué sur %s : %s", file_path, exc)
    return result


def is_universal_mp4_codecs(info: dict[str, Any]) -> bool:
    """True si le fichier utilise H.264 (yuv420p) + AAC (ou sans audio)."""
    if not info.get("has_video"):
        return False
    vcodec = str(info.get("video_codec") or "").lower()
    pix_fmt = str(info.get("pix_fmt") or "").lower()
    acodec = str(info.get("audio_codec") or "").lower()
    has_audio = bool(info.get("has_audio"))
    video_ok = vcodec == "h264" and pix_fmt in ("yuv420p", "yuvj420p")
    audio_ok = (not has_audio) or acodec == "aac"
    return video_ok and audio_ok


def ensure_universal_mp4(
    src_path: Path,
    stage_dir: Path,
    emit_status: Optional[Callable[[str], None]] = None,
) -> Path:
    """Garantit un fichier MP4 universel H.264 (yuv420p) + AAC + faststart."""
    ffmpeg = find_ffmpeg()
    if not ffmpeg or not src_path.is_file():
        return src_path

    info = probe_media_codecs(src_path)
    if not info.get("has_video"):
        return src_path

    universal = is_universal_mp4_codecs(info)
    target_mp4 = stage_dir / f"{src_path.stem}.universal.mp4"
    if target_mp4 == src_path:
        target_mp4 = stage_dir / f"{src_path.stem}.faststart.mp4"

    if emit_status is not None:
        emit_status("merging" if universal else "converting")

    if universal:
        cmd = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(src_path),
            "-c", "copy",
            "-movflags", "+faststart",
            str(target_mp4),
        ]
    else:
        logger.info(
            "Conversion MP4 universelle requise pour %s (video=%s/%s, audio=%s)",
            src_path.name,
            info.get("video_codec"),
            info.get("pix_fmt"),
            info.get("audio_codec"),
        )
        cmd = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(src_path),
            "-c:v", "libx264",
            "-pix_fmt", "yuv420p",
            "-preset", "veryfast",
            "-crf", "22",
            "-c:a", "aac",
            "-b:a", "192k",
            "-movflags", "+faststart",
            str(target_mp4),
        ]

    with _suppress_windows_console_popups():
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=900,
            **_win_subprocess_kwargs(),
        )
    if proc.returncode != 0 or not target_mp4.is_file() or target_mp4.stat().st_size <= 0:
        try:
            target_mp4.unlink(missing_ok=True)
        except OSError:
            pass
        if universal:
            # Si le simple remux faststart échoue, conserver le fichier H.264/AAC original
            return src_path
        err = (proc.stderr or proc.stdout or "Échec de la conversion audio/vidéo.").strip()
        logger.error("Conversion MP4 universelle ffmpeg échouée : %s", err)
        raise RuntimeError("Échec de la conversion audio/vidéo.")

    final_same_stem = stage_dir / f"{src_path.stem}.mp4"
    try:
        if src_path != final_same_stem and src_path.is_file():
            src_path.unlink()
    except OSError:
        pass
    try:
        os.replace(target_mp4, final_same_stem)
        return final_same_stem
    except OSError:
        return target_mp4


def _download_file_stream(
    url: str,
    dest_path: Path,
    progress_cb: Optional[Callable[[int, int], None]] = None,
    timeout: int = 120,
) -> int:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    downloaded = 0
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        total = int(resp.headers.get("Content-Length") or 0)
        with open(dest_path, "wb") as f:
            while True:
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                downloaded += len(chunk)
                if progress_cb is not None:
                    try:
                        progress_cb(downloaded, total)
                    except Exception:
                        pass
    return downloaded


def download_ffmpeg_binary(
    progress_cb: Optional[Callable[[int, int], None]] = None,
) -> tuple[bool, str]:
    """Télécharge et extrait ffmpeg dans le dossier outils de NetDrop (sans droits admin)."""
    tools_dir = get_tools_dir()
    if sys.platform == "win32":
        urls = FFMPEG_WIN_URLS
        targets = {"ffmpeg.exe", "ffprobe.exe"}
        final_name = "ffmpeg.exe"
    elif sys.platform == "darwin":
        urls = FFMPEG_MAC_URLS
        targets = {"ffmpeg"}
        final_name = "ffmpeg"
    else:
        return False, "Installation automatique du composant média non prise en charge sur ce système."

    last_err = "Aucune source accessible."
    with tempfile.TemporaryDirectory(prefix="netdrop_ffmpeg_") as tmp_dir:
        zip_path = Path(tmp_dir) / "ffmpeg.zip"
        for url in urls:
            try:
                size = _download_file_stream(url, zip_path, progress_cb=progress_cb, timeout=180)
                if size < 100 * 1024:
                    raise ValueError("Archive du composant média incomplète.")

                extracted: list[Path] = []
                with zipfile.ZipFile(zip_path, "r") as zf:
                    for member in zf.infolist():
                        base = os.path.basename(member.filename)
                        if base.lower() in targets and not member.is_dir():
                            out_tmp = Path(tmp_dir) / base
                            with zf.open(member) as src, open(out_tmp, "wb") as dst:
                                shutil.copyfileobj(src, dst)
                            out_final = tools_dir / base
                            shutil.move(str(out_tmp), str(out_final))
                            _make_executable(out_final)
                            extracted.append(out_final)

                final_bin = tools_dir / final_name
                if final_bin.is_file():
                    return True, str(final_bin)
                raise ValueError(f"{final_name} introuvable dans l'archive téléchargée.")
            except Exception as exc:
                last_err = str(exc)
                logger.warning("Échec téléchargement ffmpeg depuis %s : %s", url, exc)
                if zip_path.exists():
                    try:
                        zip_path.unlink()
                    except OSError:
                        pass

    return False, f"Échec d'installation du composant média : {last_err}"


# ---------------------------------------------------------------------------
# Version et mise à jour de yt-dlp
# ---------------------------------------------------------------------------

def find_external_ytdlp() -> Optional[Path]:
    """Retourne le binaire yt-dlp mis à jour dans le dossier outils, s'il existe."""
    name = "yt-dlp.exe" if sys.platform == "win32" else "yt-dlp_macos"
    cand = get_tools_dir() / name
    try:
        if cand.is_file() and cand.stat().st_size > 200 * 1024:
            return cand
    except OSError:
        pass
    return None


def _get_bundled_ytdlp_version() -> str:
    try:
        import yt_dlp
        return str(getattr(yt_dlp.version, "__version__", "inconnue"))
    except Exception:
        return "inconnue"


def get_ytdlp_version() -> str:
    """Retourne la version active de yt-dlp (binaire externe prioritaire)."""
    ext_bin = find_external_ytdlp()
    if ext_bin is not None:
        try:
            proc = subprocess.run(
                [str(ext_bin), "--version"],
                capture_output=True,
                text=True,
                timeout=8,
                **_win_subprocess_kwargs(),
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return proc.stdout.strip().splitlines()[0]
        except Exception:
            pass
    return _get_bundled_ytdlp_version()


def update_ytdlp(
    progress_cb: Optional[Callable[[int, int], None]] = None,
) -> tuple[bool, str]:
    """Met à jour yt-dlp vers la toute dernière version (nightly si dispo, sinon stable)."""
    if not getattr(sys, "frozen", False):
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "pip", "install", "--upgrade", "--pre", "yt-dlp"],
                capture_output=True,
                text=True,
                timeout=180,
                **_win_subprocess_kwargs(),
            )
            if proc.returncode != 0:
                proc = subprocess.run(
                    [sys.executable, "-m", "pip", "install", "--upgrade", "yt-dlp"],
                    capture_output=True,
                    text=True,
                    timeout=180,
                    **_win_subprocess_kwargs(),
                )
            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout or "").strip().splitlines()
                msg = detail[-1] if detail else f"code {proc.returncode}"
                return False, f"Échec de mise à jour du moteur vidéo : {msg}"
            vproc = subprocess.run(
                [sys.executable, "-c", "import yt_dlp; print(yt_dlp.version.__version__)"],
                capture_output=True,
                text=True,
                timeout=10,
                **_win_subprocess_kwargs(),
            )
            ver = vproc.stdout.strip() if vproc.returncode == 0 else _get_bundled_ytdlp_version()
            return True, f"Moteur vidéo mis à jour ({ver})"
        except Exception as exc:
            return False, f"Échec de mise à jour du moteur vidéo : {exc}"

    # Mode compilé (.exe / .app) : nightly prioritaire, repli stable
    if sys.platform == "win32":
        dl_urls = [YTDLP_WIN_NIGHTLY_URL, YTDLP_WIN_BIN_URL]
        bin_name = "yt-dlp.exe"
    elif sys.platform == "darwin":
        dl_urls = [YTDLP_MAC_NIGHTLY_URL, YTDLP_MAC_BIN_URL]
        bin_name = "yt-dlp_macos"
    else:
        return False, "Mise à jour automatique du moteur vidéo non supportée sur cette plateforme."

    tools_dir = get_tools_dir()
    target = tools_dir / bin_name
    tmp_path = tools_dir / f"{bin_name}.tmp"
    last_err = "Aucune source accessible."
    for dl_url in dl_urls:
        try:
            size = _download_file_stream(dl_url, tmp_path, progress_cb=progress_cb, timeout=180)
            if size < 500 * 1024:
                raise ValueError("Composant moteur vidéo incomplet.")
            _make_executable(tmp_path)
            vproc = subprocess.run(
                [str(tmp_path), "--version"],
                capture_output=True,
                text=True,
                timeout=15,
                **_win_subprocess_kwargs(),
            )
            if vproc.returncode != 0 or not vproc.stdout.strip():
                raise ValueError("Le moteur vidéo téléchargé ne répond pas correctement.")
            ver = vproc.stdout.strip().splitlines()[0]
            os.replace(tmp_path, target)
            _make_executable(target)
            return True, f"Moteur vidéo mis à jour ({ver})"
        except Exception as exc:
            last_err = str(exc)
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
    return False, f"Échec de mise à jour du moteur vidéo : {last_err}"


# ---------------------------------------------------------------------------
# Sondage HTTP direct & analyse d'URL
# ---------------------------------------------------------------------------

def _filename_from_url_and_headers(url: str, headers: Any) -> str:
    cd = ""
    if headers is not None:
        cd = headers.get("Content-Disposition") or headers.get("content-disposition") or ""
    if cd:
        # RFC 5987 filename*=UTF-8''...
        m_star = re.search(r"filename\*\s*=\s*[^']*'[^']*'([^;\r\n]+)", cd, re.IGNORECASE)
        if m_star:
            return sanitize_filename(urllib.parse.unquote(m_star.group(1).strip(' "')))
        m_std = re.search(r'filename\s*=\s*"([^"]+)"|filename\s*=\s*([^;\r\n]+)', cd, re.IGNORECASE)
        if m_std:
            raw = (m_std.group(1) or m_std.group(2) or "").strip()
            return sanitize_filename(urllib.parse.unquote(raw))

    parsed = urllib.parse.urlparse(url)
    base = os.path.basename(urllib.parse.unquote(parsed.path))
    if base:
        return sanitize_filename(base)
    return "telechargement.bin"


def _probe_direct_url(
    url: str,
    timeout: int = 15,
    headers: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Sonde un lien HTTP direct (taille, nom de fichier, support des requêtes Range, rejet images/400/403)."""
    if is_image_or_proxy_url(url):
        return {
            "ok": False,
            "is_image": True,
            "status_code": 0,
            "content_type": "",
            "error": "URL d'image ou de miniature rejetée.",
        }
    candidates = [url]
    stripped = strip_partial_byte_params(url)
    if stripped != url:
        candidates = [stripped, url]
    base_hdrs = _build_request_headers(headers)

    last_err = ""
    last_status = 0
    for cand_url in candidates:
        head_result: Optional[dict[str, Any]] = None
        # 1) Tentative HEAD
        try:
            req = urllib.request.Request(cand_url, headers=base_hdrs, method="HEAD")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                total = int(resp.headers.get("Content-Length") or 0)
                accept_ranges = str(resp.headers.get("Accept-Ranges") or "").lower()
                supports_range = "bytes" in accept_ranges
                content_type = str(resp.headers.get("Content-Type") or "").lower()
                content_disposition = str(resp.headers.get("Content-Disposition") or "")
                is_attachment = "attachment" in content_disposition.lower()
                raw_ct = content_type.split(";", 1)[0].strip()
                if (not is_attachment) and raw_ct.startswith(("image/", "text/html", "application/json")):
                    return {
                        "ok": False,
                        "is_image": raw_ct.startswith("image/"),
                        "status_code": int(getattr(resp, "status", 200) or 200),
                        "content_type": content_type,
                        "content_disposition": content_disposition,
                        "error": f"Le serveur a renvoyé {raw_ct} au lieu d'un fichier téléchargeable.",
                    }
                filename = _filename_from_url_and_headers(resp.geturl() or cand_url, resp.headers)
                if (content_type.startswith("video/mp4") or is_fbcdn_direct_url(cand_url, content_type)) and not filename.lower().endswith(".mp4"):
                    filename = f"{os.path.splitext(filename)[0] or 'video'}.mp4"
                if total > 0 or is_attachment:
                    head_result = {
                        "ok": True,
                        "url": resp.geturl() or cand_url,
                        "filename": filename,
                        "total_bytes": total,
                        "supports_range": supports_range,
                        "range_probed": True,
                        "content_type": content_type,
                        "content_disposition": content_disposition,
                    }
                    if supports_range:
                        return head_result
        except urllib.error.HTTPError as exc:
            last_status = int(getattr(exc, "code", 0) or 0)
            last_err = str(exc)
        except Exception as exc:
            last_err = str(exc)

        # 2) Repli / vérification Range : GET Range: bytes=0-0 (utile si le serveur refuse HEAD ou omet Accept-Ranges sur HEAD)
        range_timeout = min(timeout, 6) if head_result is not None else timeout
        try:
            range_hdrs = dict(base_hdrs)
            range_hdrs["Range"] = "bytes=0-0"
            req = urllib.request.Request(cand_url, headers=range_hdrs, method="GET")
            with urllib.request.urlopen(req, timeout=range_timeout) as resp:
                status = int(getattr(resp, "status", resp.getcode()) or 200)
                content_type = str(resp.headers.get("Content-Type") or "").lower()
                content_disposition = str(resp.headers.get("Content-Disposition") or "")
                is_attachment = "attachment" in content_disposition.lower()
                raw_ct = content_type.split(";", 1)[0].strip()
                if (not is_attachment) and raw_ct.startswith(("image/", "text/html", "application/json")):
                    if head_result is not None:
                        return head_result
                    return {
                        "ok": False,
                        "is_image": raw_ct.startswith("image/"),
                        "status_code": status,
                        "content_type": content_type,
                        "content_disposition": content_disposition,
                        "error": f"Le serveur a renvoyé {raw_ct} au lieu d'un fichier téléchargeable.",
                    }
                content_range = str(resp.headers.get("Content-Range") or "")
                total = 0
                supports_range = False
                if status == 206 and "/" in content_range:
                    supports_range = True
                    total_str = content_range.rsplit("/", 1)[-1].strip()
                    if total_str.isdigit():
                        total = int(total_str)
                elif status == 206:
                    supports_range = True
                    total = int(resp.headers.get("Content-Length") or 0)
                else:
                    total = int(resp.headers.get("Content-Length") or 0)
                    supports_range = "bytes" in str(resp.headers.get("Accept-Ranges") or "").lower()
                if head_result is not None:
                    merged = dict(head_result)
                    merged["supports_range"] = bool(supports_range)
                    merged["range_probed"] = True
                    if merged["total_bytes"] <= 0 and total > 0:
                        merged["total_bytes"] = total
                    return merged
                filename = _filename_from_url_and_headers(resp.geturl() or cand_url, resp.headers)
                if (content_type.startswith("video/mp4") or is_fbcdn_direct_url(cand_url, content_type)) and not filename.lower().endswith(".mp4"):
                    filename = f"{os.path.splitext(filename)[0] or 'video'}.mp4"
                return {
                    "ok": True,
                    "url": resp.geturl() or cand_url,
                    "filename": filename,
                    "total_bytes": total,
                    "supports_range": supports_range,
                    "range_probed": True,
                    "content_type": content_type,
                    "content_disposition": content_disposition,
                }
        except urllib.error.HTTPError as exc:
            if head_result is not None:
                return head_result
            last_status = int(getattr(exc, "code", 0) or 0)
            last_err = str(exc)
        except Exception as exc:
            if head_result is not None:
                return head_result
            last_err = str(exc)
    return {
        "ok": False,
        "status_code": last_status,
        "is_image": False,
        "error": last_err or "Serveur distant inaccessible.",
    }


def _is_likely_direct_binary(url: str) -> bool:
    if is_fbcdn_direct_url(url):
        return True
    try:
        parsed = urllib.parse.urlparse(url)
        ext = os.path.splitext(urllib.parse.unquote(parsed.path or ""))[1].lower()
        if ext in DIRECT_BINARY_EXTENSIONS or ext in (".mp4", ".webm", ".mov", ".m4v", ".mkv"):
            return True
        for key, val in urllib.parse.parse_qsl(parsed.query, keep_blank_values=False):
            if key.lower() in ("filename", "file", "name", "download"):
                q_ext = os.path.splitext(urllib.parse.unquote(val or ""))[1].lower()
                if q_ext in DIRECT_BINARY_EXTENSIONS:
                    return True
    except Exception:
        return False
    return False


def _build_universal_format_spec(max_height: Optional[int] = None) -> str:
    if max_height is not None:
        h = int(max_height)
        return (
            f"bestvideo[vcodec^=avc1][height<={h}]+bestaudio[acodec^=mp4a]/"
            f"bestvideo[vcodec^=avc1][height<={h}]+bestaudio/"
            f"best[vcodec^=avc1][height<={h}]/"
            f"best[height<={h}][ext=mp4]/best[ext=mp4]/best"
        )
    return (
        "bestvideo[vcodec^=avc1]+bestaudio[acodec^=mp4a]/"
        "bestvideo[vcodec^=avc1]+bestaudio/"
        "best[vcodec^=avc1]/best[ext=mp4]/best"
    )


def default_quality_options() -> list[dict[str, Any]]:
    """Liste de qualités par défaut avant analyse."""
    return [
        {
            "id": "best",
            "label": "Meilleure qualité (MP4 H.264)",
            "format_spec": _build_universal_format_spec(),
            "is_audio": False,
            "ext": "mp4",
        },
        {
            "id": "1080p",
            "label": "1080p MP4 (H.264)",
            "format_spec": _build_universal_format_spec(1080),
            "is_audio": False,
            "ext": "mp4",
        },
        {
            "id": "720p",
            "label": "720p MP4 (H.264)",
            "format_spec": _build_universal_format_spec(720),
            "is_audio": False,
            "ext": "mp4",
        },
        {
            "id": "480p",
            "label": "480p MP4 (H.264)",
            "format_spec": _build_universal_format_spec(480),
            "is_audio": False,
            "ext": "mp4",
        },
        {
            "id": "mp3",
            "label": "Audio MP3 (320 kbps)",
            "format_spec": "bestaudio/best",
            "is_audio": True,
            "ext": "mp3",
        },
    ]


def build_qualities_from_info(info: dict[str, Any]) -> list[dict[str, Any]]:
    """Construit la liste de qualités disponibles à partir des métadonnées yt-dlp."""
    formats = info.get("formats") or []
    heights: set[int] = set()
    best_size_hint: dict[int, int] = {}
    for fmt in formats:
        if not isinstance(fmt, dict):
            continue
        vcodec = fmt.get("vcodec")
        if vcodec == "none":
            continue
        h = fmt.get("height")
        if isinstance(h, (int, float)) and h > 0:
            hi = int(h)
            heights.add(hi)
            fsize = fmt.get("filesize") or fmt.get("filesize_approx") or 0
            if fsize and fsize > best_size_hint.get(hi, 0):
                best_size_hint[hi] = int(fsize)

    max_h = max(heights) if heights else 0
    options: list[dict[str, Any]] = [
        {
            "id": "best",
            "label": "Meilleure qualité (MP4 H.264)",
            "format_spec": _build_universal_format_spec(),
            "is_audio": False,
            "ext": "mp4",
        }
    ]

    if max_h >= 2160:
        options.append({
            "id": "2160p",
            "label": "4K (2160p MP4 H.264)",
            "format_spec": _build_universal_format_spec(2160),
            "is_audio": False,
            "ext": "mp4",
        })
    if max_h >= 1080 or not heights:
        options.append({
            "id": "1080p",
            "label": "1080p MP4 (H.264)",
            "format_spec": _build_universal_format_spec(1080),
            "is_audio": False,
            "ext": "mp4",
        })
    if max_h >= 720 or not heights:
        options.append({
            "id": "720p",
            "label": "720p MP4 (H.264)",
            "format_spec": _build_universal_format_spec(720),
            "is_audio": False,
            "ext": "mp4",
        })
    if max_h >= 480:
        options.append({
            "id": "480p",
            "label": "480p MP4 (H.264)",
            "format_spec": _build_universal_format_spec(480),
            "is_audio": False,
            "ext": "mp4",
        })

    options.append({
        "id": "mp3",
        "label": "Audio MP3 (320 kbps)",
        "format_spec": "bestaudio/best",
        "is_audio": True,
        "ext": "mp3",
    })
    return options


def _extract_ytdlp_info_once(
    url: str,
    cookies_mode: str = "none",
    cookies_file: str = "",
    alt_clients: bool = False,
    player_clients: Optional[list[str]] = None,
    cookies_profile: Optional[str] = None,
    http_headers: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Extrait les métadonnées vidéo via le binaire yt-dlp mis à jour ou la lib embarquée."""
    ext_bin = find_external_ytdlp()
    if ext_bin is not None:
        cmd: list[str] = [
            str(ext_bin),
            "-J",
            "--no-playlist",
            "--no-warnings",
            "--socket-timeout", "20",
        ]
        _apply_js_runtime_to_cli_cmd(cmd)
        _apply_http_headers_to_cli_cmd(cmd, http_headers)
        _apply_cookies_to_cli_cmd(
            cmd,
            cookies_mode,
            cookies_file,
            alt_clients=alt_clients,
            player_clients=player_clients,
            cookies_profile=cookies_profile,
        )
        cmd.append(url)
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=45,
            **_win_subprocess_kwargs(),
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            logger.error("Analyse yt-dlp CLI échouée : %s", err)
            raise RuntimeError("Impossible d'analyser ce lien vidéo.")
        return json.loads(proc.stdout)

    import yt_dlp

    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": 20,
        "skip_download": True,
    }
    _apply_js_runtime_to_ydl_opts(opts)
    _apply_http_headers_to_ydl_opts(opts, http_headers)
    _apply_cookies_to_ydl_opts(
        opts,
        cookies_mode,
        cookies_file,
        alt_clients=alt_clients,
        player_clients=player_clients,
        cookies_profile=cookies_profile,
    )
    with _suppress_windows_console_popups():
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
            if not isinstance(info, dict):
                raise RuntimeError("Métadonnées vidéo indisponibles.")
            if info.get("_type") == "playlist" and info.get("entries"):
                first = next((e for e in info["entries"] if e), None)
                if isinstance(first, dict):
                    return first
            return info


def _extract_ytdlp_info(
    url: str,
    cookies_mode: str = "none",
    cookies_file: str = "",
    alt_clients: bool = False,
    player_clients: Optional[list[str]] = None,
    http_headers: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Extrait les métadonnées vidéo avec repli par copie temporaire de la base Cookies Chromium."""
    kwargs: dict[str, Any] = {
        "cookies_mode": cookies_mode,
        "cookies_file": cookies_file,
        "alt_clients": alt_clients,
        "player_clients": player_clients,
    }
    if http_headers:
        kwargs["http_headers"] = http_headers
    try:
        return _extract_ytdlp_info_once(url, **kwargs)
    except Exception as exc:
        mode = (cookies_mode or "none").strip().lower()
        if mode in ("chrome", "edge", "brave") and is_cookie_db_locked_error(str(exc)):
            tmp_profile = _try_copy_chromium_cookies_profile(mode)
            if tmp_profile is not None:
                try:
                    kwargs["cookies_mode"] = mode
                    kwargs["cookies_profile"] = str(tmp_profile)
                    return _extract_ytdlp_info_once(url, **kwargs)
                finally:
                    shutil.rmtree(tmp_profile, ignore_errors=True)
        raise


def analyze_url(
    url: str,
    cookies_mode: str = "none",
    cookies_file: str = "",
    http_headers: Optional[dict[str, Any]] = None,
    title_hint: str = "",
    master_url: str = "",
    page_url: str = "",
    force_direct: bool = False,
) -> dict[str, Any]:
    """Analyse une URL vidéo (HLS .m3u8 natif, yt-dlp) ou un lien direct de fichier HTTP."""
    clean_url = (url or "").strip()
    if not clean_url or not re.match(r"^https?://", clean_url, re.IGNORECASE):
        return {
            "ok": False,
            "url": clean_url,
            "error": "Veuillez saisir une URL valide commençant par http:// ou https://",
        }

    # Garde-fou strict : rejeter toute URL d'image / proxy d'image Facebook avant toute analyse
    if is_image_or_proxy_url(clean_url):
        if is_facebook_canonical_video_url(page_url):
            logger.info("URL image/proxy ignorée (%s) -> bascule sur le post Facebook canonique (%s)", clean_url, page_url)
            clean_url = str(page_url).strip()
        else:
            return {
                "ok": False,
                "url": clean_url,
                "error": (
                    "Ce lien correspond à une image ou miniature, pas à une vidéo. "
                    "Ouvrez la vidéo en plein écran ou sur sa page dédiée puis réessayez."
                ),
            }

    # Si flux HLS (.m3u8), analyser directement (master prioritaire + découverte frère) avec estimation réelle
    if is_hls_url(clean_url) or (master_url and is_hls_url(master_url)):
        hls = None
        resolved_master_url = ""
        if master_url and is_hls_url(master_url):
            cand_m = _fetch_and_parse_hls(master_url, headers=http_headers)
            if cand_m.get("ok"):
                hls = cand_m
                resolved_master_url = master_url
        if hls is None and is_hls_url(clean_url):
            hls = _fetch_and_parse_hls(clean_url, headers=http_headers)
        if hls and hls.get("ok") and not hls.get("variants") and is_hls_url(clean_url):
            discovered = _discover_sibling_master_m3u8(clean_url, hls.get("headers"), timeout=2.0)
            if discovered is not None:
                hls = discovered
                resolved_master_url = str(discovered.get("discovered_master_url") or "")
        if hls and hls.get("ok"):
            hint_clean = re.sub(r"^\(\d+\)\s*", "", str(title_hint or "").strip()).strip()
            if hint_clean and not _is_generic_media_title(hint_clean):
                resolved_title = sanitize_filename(Path(hint_clean).stem if hint_clean.lower().endswith((".mp4", ".m3u8")) else hint_clean)
            else:
                parsed_path = urllib.parse.urlparse(clean_url).path
                base_name = os.path.basename(urllib.parse.unquote(parsed_path)) or ""
                if base_name.lower().endswith(".m3u8") or _is_generic_media_title(base_name):
                    # Laisser vide pour que DownloadInfoDialog conserve document.title / tab.title
                    resolved_title = ""
                else:
                    resolved_title = sanitize_filename(base_name)
            total_dur = float(hls.get("total_duration") or 0.0)
            dur = total_dur if total_dur > 0.0 else None
            variants = list(hls.get("variants") or [])
            sel_var = hls.get("selected_variant") or {}
            detected_height = int(sel_var.get("height") or 0)

            # Méthode 1 : AVERAGE-BANDWIDTH / BANDWIDTH du master.m3u8 * durée
            eff_bw = int(sel_var.get("avg_bandwidth") or sel_var.get("bandwidth") or 0)
            est_bytes = int(round((eff_bw / 8.0) * total_dur)) if (eff_bw > 0 and total_dur > 0.0) else 0

            # Méthode 2 (fallback rapide) : 4 segments répartis (10 %, 35 %, 60 %, 85 %) + hauteur ffprobe
            if est_bytes <= 0 or (not variants and detected_height == 0):
                probe_size, probe_h = _probe_hls_size_and_resolution(
                    list(hls.get("segments") or []),
                    hls.get("headers"),
                    total_dur,
                    probe_resolution=(detected_height == 0),
                )
                if est_bytes <= 0 and probe_size > 0:
                    est_bytes = probe_size
                if detected_height == 0 and probe_h > 0:
                    detected_height = probe_h

            qualities = _build_hls_qualities(
                variants,
                total_duration=total_dur,
                fallback_est_bytes=est_bytes,
                detected_height=detected_height,
            )
            primary_size = int((qualities[0].get("estimated_size") if qualities else 0) or est_bytes or 0)
            return {
                "ok": True,
                "mode": "hls",
                "url": resolved_master_url if (resolved_master_url and variants) else clean_url,
                "title": resolved_title,
                "duration": dur,
                "duration_str": format_duration(dur),
                "uploader": "",
                "filesize": primary_size,
                "filesize_is_estimate": primary_size > 0,
                "direct_filename": "",
                "supports_range": True,
                "qualities": qualities,
                "hls_info": {
                    "playlist_url": hls["playlist_url"],
                    "segment_count": len(hls["segments"]),
                    "detected_height": detected_height,
                    "headers": _sanitize_http_headers(http_headers),
                },
                "error": "",
            }

    # Si extension binaire directe évidente, force_direct ou flux direct fbcdn.net, sonder directement en HTTP
    if force_direct or _is_likely_direct_binary(clean_url):
        is_video_ext = os.path.splitext(urllib.parse.unquote(urllib.parse.urlparse(clean_url).path or ""))[1].lower() in (".mp4", ".webm", ".mov", ".m4v", ".mkv")
        probe = _probe_direct_url(clean_url, headers=http_headers)
        if probe.get("ok"):
            raw_fname = str(probe["filename"])
            ctype = str(probe.get("content_type") or "")
            is_video_direct = ctype.startswith("video/") or is_fbcdn_direct_url(clean_url, ctype) or raw_fname.lower().endswith((".mp4", ".webm", ".mov"))
            if is_video_direct:
                ext = "mp4" if (is_fbcdn_direct_url(clean_url, ctype) or "mp4" in ctype or not os.path.splitext(raw_fname)[1]) else os.path.splitext(raw_fname)[1].lstrip(".").lower()
                fname = build_clean_video_filename(title_hint or raw_fname, url=clean_url, page_url=page_url, ext=ext)
            else:
                fname = raw_fname
                ext = os.path.splitext(fname)[1].lstrip(".").lower() or "bin"
            return {
                "ok": True,
                "mode": "direct",
                "url": str(probe["url"]),
                "title": fname,
                "category": guess_category_for_filename(fname),
                "duration": None,
                "duration_str": "—",
                "uploader": "",
                "filesize": int(probe.get("total_bytes") or 0),
                "direct_filename": fname,
                "supports_range": bool(probe.get("supports_range")),
                "content_type": ctype,
                "qualities": [{
                    "id": "direct",
                    "label": "Fichier direct (multi-connexions)" if probe.get("supports_range") else "Fichier direct",
                    "format_spec": "direct",
                    "is_audio": False,
                    "ext": ext,
                }],
                "error": "",
            }
        # Ne JAMAIS envoyer une archive / exécutable / ISO / document vers yt-dlp
        if (force_direct or not is_video_ext) and not is_fbcdn_direct_url(clean_url):
            return {
                "ok": False,
                "url": clean_url,
                "error": str(probe.get("error") or "Fichier direct inaccessible."),
            }
        # Garde-fou : si le serveur répond 400/403 ou image/* sur un flux direct vidéo,
        # basculer vers le post Facebook canonique via yt-dlp ou retourner un message clair.
        status_code = int(probe.get("status_code") or 0)
        if probe.get("is_image") or status_code in (400, 403) or is_fbcdn_direct_url(clean_url):
            if is_facebook_canonical_video_url(page_url) and page_url != clean_url:
                logger.info(
                    "Flux direct inutilisable (%s, HTTP %s) -> bascule yt-dlp sur %s",
                    probe.get("error"),
                    status_code,
                    page_url,
                )
                clean_url = str(page_url).strip()
            elif probe.get("is_image"):
                return {
                    "ok": False,
                    "url": clean_url,
                    "error": (
                        "Ce lien renvoie une image au lieu d'une vidéo. "
                        "Ouvrez la vidéo en plein écran ou sur sa page dédiée puis réessayez."
                    ),
                }
            elif status_code in (400, 403):
                return {
                    "ok": False,
                    "url": clean_url,
                    "error": (
                        f"Le serveur vidéo a refusé l'accès (HTTP {status_code}). "
                        "Ouvrez la vidéo en plein écran ou sur sa page dédiée puis relancez le téléchargement."
                    ),
                }

    # Avant d'appeler yt-dlp : HEAD rapide sur URLs hors plateformes vidéo connues
    # afin de router tout attachment / application/octet-stream / binaire vers le moteur HTTP universel.
    if (not is_known_video_platform_url(clean_url)) and (not is_hls_url(clean_url)) and (".mpd" not in clean_url.lower()):
        try:
            head_req = urllib.request.Request(clean_url, headers=_build_request_headers(http_headers), method="HEAD")
            with urllib.request.urlopen(head_req, timeout=4.0) as h_resp:
                h_ct = str(h_resp.headers.get("Content-Type") or "")
                h_cd = str(h_resp.headers.get("Content-Disposition") or "")
                if is_direct_attachment_response(h_ct, h_cd):
                    final_u = h_resp.geturl() or clean_url
                    fname = _filename_from_url_and_headers(final_u, h_resp.headers)
                    if title_hint and not os.path.splitext(fname)[1] and os.path.splitext(title_hint)[1]:
                        fname = sanitize_filename(title_hint)
                    total_h = int(h_resp.headers.get("Content-Length") or 0)
                    sup_range = "bytes" in str(h_resp.headers.get("Accept-Ranges") or "").lower()
                    ext = os.path.splitext(fname)[1].lstrip(".").lower() or "bin"
                    return {
                        "ok": True,
                        "mode": "direct",
                        "url": final_u,
                        "title": fname,
                        "category": guess_category_for_filename(fname),
                        "duration": None,
                        "duration_str": "—",
                        "uploader": "",
                        "filesize": total_h,
                        "direct_filename": fname,
                        "supports_range": sup_range,
                        "content_type": h_ct,
                        "qualities": [{
                            "id": "direct",
                            "label": "Fichier direct (multi-connexions)" if sup_range else "Fichier direct",
                            "format_spec": "direct",
                            "is_audio": False,
                            "ext": ext,
                        }],
                        "error": "",
                    }
        except Exception:
            pass

    ytdlp_error = ""
    eff_mode = (cookies_mode or "none").strip().lower()
    try:
        profiles: list[Optional[list[str]]] = (
            list(YOUTUBE_PLAYER_CLIENT_PROFILES)
            if is_youtube_url(clean_url)
            else [None]
        )
        info = None
        last_exc: Optional[Exception] = None
        for idx, profile in enumerate(profiles):
            try:
                ext_kwargs: dict[str, Any] = {
                    "cookies_mode": eff_mode,
                    "cookies_file": cookies_file,
                    "player_clients": profile,
                }
                if http_headers:
                    ext_kwargs["http_headers"] = http_headers
                info = _extract_ytdlp_info(clean_url, **ext_kwargs)
                last_exc = None
                break
            except Exception as exc:
                last_exc = exc
                if is_http_403_error(str(exc)) or is_drm_protected_error(str(exc)):
                    _clear_ytdlp_cache()
                if idx + 1 < len(profiles) and is_youtube_retryable_error(str(exc)):
                    logger.info(
                        "YouTube fallback analyse (%s -> %s) suite à : %s",
                        profile,
                        profiles[idx + 1],
                        exc,
                    )
                    continue
                raise exc
        if info is None:
            raise last_exc or RuntimeError("Impossible d'analyser la vidéo.")
        extractor = str(info.get("extractor_key") or info.get("extractor") or "").lower()
        formats = info.get("formats") or []

        # Si yt-dlp renvoie 'generic' sur un fichier vidéo/binaire direct, préférer le téléchargeur HTTP multi-connexions
        if extractor == "generic" and len(formats) <= 1:
            probe = _probe_direct_url(clean_url, headers=http_headers)
            ctype = str(probe.get("content_type") or "")
            if probe.get("ok") and not ctype.startswith("text/html"):
                fname = str(probe["filename"])
                ext = os.path.splitext(fname)[1].lstrip(".").lower() or str(info.get("ext") or "mp4")
                return {
                    "ok": True,
                    "mode": "direct",
                    "url": str(probe["url"]),
                    "title": fname,
                    "duration": info.get("duration"),
                    "duration_str": format_duration(info.get("duration")),
                    "uploader": "",
                    "filesize": int(probe.get("total_bytes") or info.get("filesize") or 0),
                    "direct_filename": fname,
                    "supports_range": bool(probe.get("supports_range")),
                    "qualities": [{
                        "id": "direct",
                        "label": "Fichier direct (multi-connexions)" if probe.get("supports_range") else "Fichier direct",
                        "format_spec": "direct",
                        "is_audio": False,
                        "ext": ext,
                    }],
                    "error": "",
                }

        duration = info.get("duration")
        fsize = int(info.get("filesize") or info.get("filesize_approx") or 0)
        return {
            "ok": True,
            "mode": "ytdlp",
            "url": clean_url,
            "title": str(info.get("title") or "Vidéo"),
            "duration": duration,
            "duration_str": format_duration(duration),
            "uploader": str(info.get("uploader") or info.get("channel") or ""),
            "filesize": fsize,
            "direct_filename": "",
            "supports_range": False,
            "qualities": build_qualities_from_info(info),
            "error": "",
        }
    except Exception as exc:
        ytdlp_error = str(exc)
        logger.debug("yt-dlp n'a pas pu analyser %s : %s", clean_url, exc)

    # Repli automatique : sondage HTTP direct (interdit pour image/*, text/html, application/json)
    probe = _probe_direct_url(clean_url, headers=http_headers)
    if probe.get("ok"):
        ctype = str(probe.get("content_type") or "")
        raw_ct = ctype.split(";", 1)[0].strip().lower()
        if not raw_ct.startswith(("text/html", "image/", "application/json")):
            raw_fname = str(probe["filename"])
            is_video_direct = ctype.startswith("video/") or is_fbcdn_direct_url(clean_url, ctype) or raw_fname.lower().endswith((".mp4", ".webm", ".mov"))
            if is_video_direct:
                ext = "mp4"
                fname = build_clean_video_filename(title_hint or raw_fname, url=clean_url, page_url=page_url, ext="mp4")
            else:
                fname = raw_fname
                ext = os.path.splitext(fname)[1].lstrip(".").lower() or "bin"
            return {
                "ok": True,
                "mode": "direct",
                "url": str(probe["url"]),
                "title": fname,
                "duration": None,
                "duration_str": "—",
                "uploader": "",
                "filesize": int(probe.get("total_bytes") or 0),
                "direct_filename": fname,
                "supports_range": bool(probe.get("supports_range")),
                "qualities": [{
                    "id": "direct",
                    "label": "Fichier direct (multi-connexions)" if probe.get("supports_range") else "Fichier direct",
                    "format_spec": "direct",
                    "is_audio": False,
                    "ext": ext,
                }],
                "error": "",
            }

    return {
        "ok": False,
        "url": clean_url,
        "error": format_ytdlp_error(ytdlp_error, cookies_mode=eff_mode, url=clean_url) if ytdlp_error else str(probe.get("error") or "Impossible d'analyser ce lien."),
    }


# ---------------------------------------------------------------------------
# Gestionnaire de téléchargements (yt-dlp + HTTP direct multi-connexions)
# ---------------------------------------------------------------------------

class DownloadManager:
    """Orchestre les téléchargements en arrière-plan (pause/reprise, limiteur, segments, cookies)."""

    def __init__(self, on_event: Callable[[dict[str, Any]], None]) -> None:
        self._on_event = on_event
        self._lock = threading.Lock()
        self._cancel_events: dict[str, threading.Event] = {}
        self._pause_events: dict[str, threading.Event] = {}
        self._rate_limiters: dict[str, _SharedRateLimiter] = {}
        self._specs: dict[str, dict[str, Any]] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._last_progress_snap: dict[str, dict[str, Any]] = {}
        self._max_progress: dict[str, float] = {}
        self._last_total_bytes: dict[str, int] = {}
        self._route_info: dict[str, dict[str, Any]] = {}
        self._shutdown_event = threading.Event()
        self._cookies_mode: str = "none"
        self._cookies_file: str = ""
        self._direct_connections_mode: str = "auto"
        self._direct_connections: int = AUTO_START_CONNECTIONS

    def set_direct_connections(self, count: int | str) -> int | str:
        raw = str(count).strip().lower()
        if raw == "auto":
            with self._lock:
                self._direct_connections_mode = "auto"
                self._direct_connections = AUTO_START_CONNECTIONS
            return "auto"
        try:
            n = int(count)
        except (TypeError, ValueError):
            with self._lock:
                self._direct_connections_mode = "auto"
                self._direct_connections = AUTO_START_CONNECTIONS
            return "auto"
        if n not in ALLOWED_DIRECT_CONNECTIONS:
            n = DEFAULT_DIRECT_CONNECTIONS
        with self._lock:
            self._direct_connections_mode = "fixed"
            self._direct_connections = n
        return n

    def get_direct_connections_mode(self) -> str:
        with self._lock:
            return self._direct_connections_mode

    def get_direct_connections(self) -> int:
        with self._lock:
            return self._direct_connections

    def set_cookies_config(self, mode: str, file_path: str = "") -> None:
        with self._lock:
            self._cookies_mode = (mode or "none").strip().lower()
            self._cookies_file = str(file_path or "").strip()

    def get_cookies_config(self) -> tuple[str, str]:
        with self._lock:
            return self._cookies_mode, self._cookies_file

    def _emit(self, event: dict[str, Any]) -> None:
        if event.get("type") == "download_progress" and event.get("download_id"):
            did = str(event["download_id"])
            st = str(event.get("status") or "")
            if st in ("downloading", "merging", "converting", "starting"):
                with self._lock:
                    prev = self._last_progress_snap.get(did) or {}
                    raw_prog = max(0.0, min(1.0, float(event.get("progress") or 0.0)))
                    new_tot = int(event.get("total_bytes") or 0)
                    prev_tot = self._last_total_bytes.get(did, 0)
                    if st == "downloading" and new_tot > 0:
                        if (prev_tot == 0 and self._max_progress.get(did, 0.0) > 0.5) or (
                            prev_tot > 0 and new_tot > prev_tot * 1.5
                        ):
                            self._max_progress[did] = 0.0
                    if new_tot > 0:
                        self._last_total_bytes[did] = new_tot
                    if st in ("downloading", "merging", "converting"):
                        capped_raw = min(0.99, raw_prog)
                        mono_prog = min(0.99, max(self._max_progress.get(did, 0.0), capped_raw))
                        self._max_progress[did] = mono_prog
                        event["progress"] = mono_prog
                    else:
                        mono_prog = min(0.99, self._max_progress.get(did, raw_prog))
                    dl_b = max(int(event.get("downloaded_bytes") or 0), int(prev.get("downloaded_bytes") or 0))
                    tot_b = max(new_tot, int(prev.get("total_bytes") or 0))
                    segs = list(event.get("segments") or prev.get("segments") or [])
                    self._last_progress_snap[did] = {
                        "downloaded_bytes": dl_b,
                        "total_bytes": tot_b,
                        "progress": mono_prog,
                        "segments": segs,
                    }
            elif st == "completed":
                with self._lock:
                    self._max_progress[did] = 1.0
            elif st == "cancelled":
                with self._lock:
                    self._max_progress.pop(did, None)
                    self._last_total_bytes.pop(did, None)
        try:
            self._on_event(event)
        except Exception as exc:
            logger.debug("Erreur émission événement download: %s", exc)

    def queue_download(
        self,
        url: str,
        quality: Optional[dict[str, Any]],
        dest_dir: str,
        title: str = "",
        mode: str = "ytdlp",
        direct_info: Optional[dict[str, Any]] = None,
        custom_filename: str = "",
        category: str = "Autres",
        description: str = "",
        rate_limit_bps: int = 0,
        http_headers: Optional[dict[str, Any]] = None,
    ) -> str:
        """Ajoute un téléchargement à la file d'attente (« Plus tard ») sans le démarrer."""
        download_id = f"dl-{uuid.uuid4().hex[:10]}"
        chosen_quality = dict(quality) if quality else default_quality_options()[0]
        display_title = (custom_filename or title or url).strip()
        clean_headers = _sanitize_http_headers(http_headers)
        spec = {
            "url": url.strip(),
            "quality": chosen_quality,
            "dest_dir": dest_dir,
            "title": display_title,
            "mode": mode,
            "direct_info": dict(direct_info) if direct_info else None,
            "custom_filename": custom_filename.strip(),
            "category": category,
            "description": description,
            "rate_limit_bps": int(rate_limit_bps or 0),
            "http_headers": clean_headers,
        }
        with self._lock:
            self._specs[download_id] = spec
            self._rate_limiters[download_id] = _SharedRateLimiter(rate_limit_bps)

        self._emit({
            "type": "download_progress",
            "download_id": download_id,
            "title": display_title,
            "url": url.strip(),
            "status": "queued",
            "progress": 0.0,
            "downloaded_bytes": 0,
            "total_bytes": int((direct_info or {}).get("total_bytes") or 0),
            "speed_mbps": 0.0,
            "eta_seconds": None,
            "can_resume": True,
            "segments": [],
            "saved_path": "",
            "error": "",
            "mode": mode,
        })
        return download_id

    def start_download(
        self,
        url: str,
        quality: Optional[dict[str, Any]],
        dest_dir: str,
        title: str = "",
        mode: str = "ytdlp",
        direct_info: Optional[dict[str, Any]] = None,
        custom_filename: str = "",
        category: str = "Autres",
        description: str = "",
        rate_limit_bps: int = 0,
        download_id: Optional[str] = None,
        http_headers: Optional[dict[str, Any]] = None,
        max_workers_override: Optional[int] = None,
        page_url: str = "",
    ) -> str:
        did = download_id or f"dl-{uuid.uuid4().hex[:10]}"
        cancel_ev = threading.Event()
        pause_ev = threading.Event()
        chosen_quality = dict(quality) if quality else default_quality_options()[0]
        display_title = (custom_filename or title or url).strip()
        clean_headers = _sanitize_http_headers(http_headers)

        with self._lock:
            self._cancel_events[did] = cancel_ev
            self._pause_events[did] = pause_ev
            if download_id is None:
                self._max_progress[did] = 0.0
            else:
                self._max_progress.setdefault(did, 0.0)
            limiter = self._rate_limiters.get(did)
            if limiter is None:
                limiter = _SharedRateLimiter(rate_limit_bps)
                self._rate_limiters[did] = limiter
            elif rate_limit_bps > 0:
                limiter.set_rate(rate_limit_bps)
            prev_spec = self._specs.get(did) or {}
            prev_resolved = str(prev_spec.get("resolved_final_path") or "") if download_id is not None else ""
            self._specs[did] = {
                "url": url.strip(),
                "quality": chosen_quality,
                "dest_dir": dest_dir,
                "title": display_title,
                "mode": mode,
                "direct_info": dict(direct_info) if direct_info else None,
                "custom_filename": custom_filename.strip(),
                "category": category,
                "description": description,
                "rate_limit_bps": limiter.get_rate(),
                "http_headers": clean_headers,
                "max_workers_override": int(max_workers_override) if max_workers_override else None,
                "page_url": str(page_url or "").strip(),
                "resolved_final_path": prev_resolved,
            }

        self._emit({
            "type": "download_progress",
            "download_id": did,
            "title": display_title,
            "url": url.strip(),
            "status": "starting",
            "progress": 0.0,
            "downloaded_bytes": 0,
            "total_bytes": int((direct_info or {}).get("total_bytes") or 0),
            "speed_mbps": 0.0,
            "eta_seconds": None,
            "can_resume": True,
            "segments": [],
            "saved_path": "",
            "error": "",
            "mode": mode,
        })

        thread = threading.Thread(
            target=self._run_task,
            args=(
                did,
                url.strip(),
                chosen_quality,
                dest_dir,
                display_title,
                mode,
                direct_info,
                custom_filename.strip(),
                cancel_ev,
                pause_ev,
                limiter,
                clean_headers,
                int(max_workers_override) if max_workers_override else None,
                str(page_url or "").strip(),
            ),
            name=f"NetDropDL-{did}",
            daemon=True,
        )
        with self._lock:
            self._threads[did] = thread
        thread.start()
        return did

    def pause_download(self, download_id: str) -> None:
        with self._lock:
            ev = self._pause_events.get(download_id)
        if ev is not None:
            ev.set()

    def resume_download(self, download_id: str) -> bool:
        with self._lock:
            spec = self._specs.get(download_id)
            t = self._threads.get(download_id)
            if spec is None:
                return False
            if t is not None and t.is_alive():
                return True
        self.start_download(
            url=spec["url"],
            quality=spec["quality"],
            dest_dir=spec["dest_dir"],
            title=spec["title"],
            mode=spec["mode"],
            direct_info=spec.get("direct_info"),
            custom_filename=spec.get("custom_filename", ""),
            category=spec.get("category", "Autres"),
            description=spec.get("description", ""),
            rate_limit_bps=int(spec.get("rate_limit_bps") or 0),
            download_id=download_id,
            http_headers=spec.get("http_headers"),
            max_workers_override=spec.get("max_workers_override"),
            page_url=spec.get("page_url", ""),
        )
        return True

    def get_download_context(self, download_id: str) -> Optional[dict[str, Any]]:
        """Retourne le contexte complet d'un téléchargement (spec + métadonnées .ndpart.json)."""
        with self._lock:
            spec = dict(self._specs.get(download_id) or {})
        if not spec:
            return None
        hdrs = dict(spec.get("http_headers") or {})
        resolved = str(spec.get("resolved_final_path") or "")
        ndpart_path = Path(resolved + ".ndpart") if resolved else None
        meta_path = Path(resolved + ".ndpart.json") if resolved else None
        meta: dict[str, Any] = {}
        if meta_path is not None and meta_path.is_file():
            try:
                loaded = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    meta = loaded
            except Exception:
                meta = {}
        total_size = int(
            meta.get("total_size")
            or meta.get("total_bytes")
            or (spec.get("direct_info") or {}).get("total_bytes")
            or 0
        )
        return {
            "download_id": download_id,
            "url": str(meta.get("url") or spec.get("url") or ""),
            "referer": str(meta.get("referer") or hdrs.get("Referer") or spec.get("page_url") or ""),
            "filename": str(meta.get("filename") or spec.get("custom_filename") or spec.get("title") or ""),
            "total_size": total_size,
            "user_agent": str(meta.get("user_agent") or hdrs.get("User-Agent") or ""),
            "cookies": str(meta.get("cookies") or hdrs.get("Cookie") or ""),
            "dest_dir": str(spec.get("dest_dir") or ""),
            "resolved_final_path": resolved,
            "ndpart_path": str(ndpart_path) if ndpart_path else "",
            "meta_path": str(meta_path) if meta_path else "",
            "mode": str(spec.get("mode") or "direct"),
        }

    def refresh_link(
        self,
        download_id: str,
        new_url: str,
        *,
        http_headers: Optional[dict[str, Any]] = None,
        force_restart_on_mismatch: bool = False,
    ) -> dict[str, Any]:
        """Met à jour l'URL (+ en-têtes/cookies) d'un téléchargement partiel et relance la reprise."""
        clean_new = str(new_url or "").strip()
        if not clean_new.lower().startswith(("http://", "https://")):
            return {"ok": False, "error": "Veuillez saisir une URL valide commençant par http:// ou https://"}

        with self._lock:
            spec_raw = self._specs.get(download_id)
            if spec_raw is None:
                return {"ok": False, "error": "Téléchargement introuvable dans la file de reprise."}
            spec = dict(spec_raw)

        merged_headers = _sanitize_http_headers(spec.get("http_headers"))
        incoming_headers = _sanitize_http_headers(http_headers)
        merged_headers.update(incoming_headers)

        resolved = str(spec.get("resolved_final_path") or "")
        ndpart_path = Path(resolved + ".ndpart") if resolved else None
        meta_path = Path(resolved + ".ndpart.json") if resolved else None
        meta: dict[str, Any] = {}
        if meta_path is not None and meta_path.is_file():
            try:
                loaded = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    meta = loaded
            except Exception:
                meta = {}

        expected_size = int(
            meta.get("total_size")
            or meta.get("total_bytes")
            or (spec.get("direct_info") or {}).get("total_bytes")
            or 0
        )

        probe = _probe_direct_url(clean_new, headers=merged_headers)
        if not probe.get("ok"):
            return {"ok": False, "error": str(probe.get("error") or "Impossible de vérifier le nouveau lien.")}

        probe_url = str(probe.get("url") or clean_new)
        new_size = int(probe.get("total_bytes") or 0)
        supports_range = bool(probe.get("supports_range"))

        if expected_size > 0 and new_size > 0 and new_size != expected_size:
            if not force_restart_on_mismatch:
                return {
                    "ok": False,
                    "size_mismatch": True,
                    "expected_size": expected_size,
                    "new_size": new_size,
                    "supports_range": supports_range,
                    "error": (
                        f"La taille du nouveau fichier ({new_size} o) diffère du téléchargement "
                        f"partiel ({expected_size} o)."
                    ),
                }
            # L'utilisateur a accepté de repartir de 0
            for p in (ndpart_path, meta_path):
                if p is not None and p.is_file():
                    try:
                        p.unlink()
                    except OSError:
                        pass
            with self._lock:
                self._max_progress[download_id] = 0.0
        elif meta_path is not None and meta_path.is_file():
            # Mettre à jour le contexte .ndpart.json en conservant intégralement segments / done
            try:
                meta["url"] = probe_url
                meta["referer"] = str(merged_headers.get("Referer") or meta.get("referer") or spec.get("page_url") or "")
                meta["user_agent"] = str(merged_headers.get("User-Agent") or meta.get("user_agent") or "")
                meta["cookies"] = str(merged_headers.get("Cookie") or meta.get("cookies") or "")
                if new_size > 0:
                    meta["total_size"] = new_size
                    meta["total_bytes"] = new_size
                tmp_m = meta_path.with_name(meta_path.name + ".tmp")
                tmp_m.write_text(json.dumps(meta), encoding="utf-8")
                os.replace(tmp_m, meta_path)
            except OSError:
                pass

        eff_filename = str(spec.get("custom_filename") or spec.get("title") or probe.get("filename") or "telechargement.bin")
        with self._lock:
            if download_id in self._specs:
                self._specs[download_id]["url"] = probe_url
                self._specs[download_id]["http_headers"] = merged_headers
                self._specs[download_id]["direct_info"] = {
                    "ok": True,
                    "url": probe_url,
                    "filename": eff_filename,
                    "total_bytes": new_size or expected_size,
                    "supports_range": supports_range,
                    "content_type": str(probe.get("content_type") or ""),
                }
                if force_restart_on_mismatch:
                    self._specs[download_id]["resolved_final_path"] = ""

        self.resume_download(download_id)
        return {
            "ok": True,
            "resumed": not force_restart_on_mismatch,
            "restarted": bool(force_restart_on_mismatch),
            "url": probe_url,
            "total_size": new_size or expected_size,
            "supports_range": supports_range,
        }

    def set_rate_limit(self, download_id: str, bytes_per_sec: int) -> None:
        bps = max(0, int(bytes_per_sec or 0))
        with self._lock:
            limiter = self._rate_limiters.get(download_id)
            if limiter is None:
                limiter = _SharedRateLimiter(bps)
                self._rate_limiters[download_id] = limiter
            else:
                limiter.set_rate(bps)
            if download_id in self._specs:
                self._specs[download_id]["rate_limit_bps"] = bps

    def cancel_download(self, download_id: str) -> None:
        with self._lock:
            ev = self._cancel_events.get(download_id)
            self._max_progress.pop(download_id, None)
            self._last_total_bytes.pop(download_id, None)
        if ev is not None:
            ev.set()

    def has_active_downloads(self) -> bool:
        with self._lock:
            return any(t.is_alive() for t in self._threads.values())

    def get_active_download_count(self) -> int:
        with self._lock:
            return sum(1 for t in self._threads.values() if t.is_alive())

    def shutdown(self) -> None:
        self._shutdown_event.set()
        with self._lock:
            for ev in self._cancel_events.values():
                ev.set()

    def _run_task(
        self,
        download_id: str,
        url: str,
        quality: dict[str, Any],
        dest_dir: str,
        display_title: str,
        mode: str,
        direct_info: Optional[dict[str, Any]],
        custom_filename: str,
        cancel_ev: threading.Event,
        pause_ev: threading.Event,
        limiter: _SharedRateLimiter,
        http_headers: Optional[dict[str, str]] = None,
        max_workers_override: Optional[int] = None,
        page_url: str = "",
    ) -> None:
        dest_path = Path(dest_dir).expanduser()
        run_started_at = time.monotonic()
        clean_headers = _sanitize_http_headers(http_headers)
        try:
            dest_path.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self._emit_error(download_id, display_title, mode, f"Dossier de destination invalide : {exc}")
            self._cleanup_task(download_id, keep_spec=False)
            return

        cookies_mode, cookies_file = self.get_cookies_config()
        try:
            if (mode == "hls" or is_hls_url(url)) and not bool(quality.get("is_audio")):
                try:
                    saved = self._download_hls_multi(
                        download_id=download_id,
                        url=str(quality.get("variant_url") or url),
                        quality=quality,
                        dest_dir=dest_path,
                        display_title=display_title,
                        custom_filename=custom_filename,
                        http_headers=clean_headers,
                        cancel_ev=cancel_ev,
                        pause_ev=pause_ev,
                        limiter=limiter,
                        max_workers_override=max_workers_override,
                    )
                except (_DownloadCancelled, _DownloadPaused):
                    raise
                except Exception as hls_exc:
                    if "non supporté nativement" in str(hls_exc).lower():
                        saved = self._download_with_ytdlp(
                            download_id=download_id,
                            url=url,
                            quality=quality,
                            dest_dir=dest_path,
                            display_title=display_title,
                            custom_filename=custom_filename,
                            cookies_mode=cookies_mode,
                            cookies_file=cookies_file,
                            cancel_ev=cancel_ev,
                            pause_ev=pause_ev,
                            limiter=limiter,
                            http_headers=clean_headers,
                            max_workers_override=max_workers_override,
                        )
                    else:
                        raise
            elif mode == "direct" or quality.get("id") == "direct" or _is_likely_direct_binary(url):
                saved = self._download_direct_http(
                    download_id=download_id,
                    url=url,
                    dest_dir=dest_path,
                    display_title=display_title,
                    direct_info=direct_info,
                    custom_filename=custom_filename,
                    cancel_ev=cancel_ev,
                    pause_ev=pause_ev,
                    limiter=limiter,
                    http_headers=clean_headers,
                    max_workers_override=max_workers_override,
                )
                # Garantie MP4 universel H.264 + AAC & bascule audio Facebook si flux vidéo seul
                if saved.suffix.lower() in (".mp4", ".webm", ".mov") and saved.is_file():
                    codec_info = probe_media_codecs(saved)
                    if is_fbcdn_direct_url(url) and page_url and not codec_info.get("has_audio"):
                        try:
                            saved.unlink()
                        except OSError:
                            pass
                        saved = self._download_with_ytdlp(
                            download_id=download_id,
                            url=page_url,
                            quality=quality,
                            dest_dir=dest_path,
                            display_title=display_title,
                            custom_filename=custom_filename,
                            cookies_mode=cookies_mode,
                            cookies_file=cookies_file,
                            cancel_ev=cancel_ev,
                            pause_ev=pause_ev,
                            limiter=limiter,
                            http_headers=clean_headers,
                            max_workers_override=max_workers_override,
                        )
                    elif codec_info.get("ok") and not is_universal_mp4_codecs(codec_info):
                        saved = ensure_universal_mp4(saved, cancel_ev=cancel_ev, delete_original=True)
            else:
                try:
                    saved = self._download_with_ytdlp(
                        download_id=download_id,
                        url=url,
                        quality=quality,
                        dest_dir=dest_path,
                        display_title=display_title,
                        custom_filename=custom_filename,
                        cookies_mode=cookies_mode,
                        cookies_file=cookies_file,
                        cancel_ev=cancel_ev,
                        pause_ev=pause_ev,
                        limiter=limiter,
                        http_headers=clean_headers,
                        max_workers_override=max_workers_override,
                    )
                except (_DownloadCancelled, _DownloadPaused):
                    raise
                except Exception as exc:
                    # Si yt-dlp échoue sur un lien direct, tenter le fallback HTTP multi-connexions
                    probe = _probe_direct_url(url, headers=clean_headers)
                    ctype = str(probe.get("content_type") or "")
                    if probe.get("ok") and not ctype.startswith("text/html"):
                        saved = self._download_direct_http(
                            download_id=download_id,
                            url=str(probe["url"]),
                            dest_dir=dest_path,
                            display_title=str(probe.get("filename") or display_title),
                            direct_info=probe,
                            custom_filename=custom_filename,
                            cancel_ev=cancel_ev,
                            pause_ev=pause_ev,
                            limiter=limiter,
                            http_headers=clean_headers,
                            max_workers_override=max_workers_override,
                        )
                    else:
                        raise RuntimeError(format_ytdlp_error(str(exc), cookies_mode=cookies_mode, url=url))

            final_size = saved.stat().st_size if saved.exists() else 0
            if final_size <= 0:
                raise RuntimeError("Le fichier téléchargé est vide ou introuvable.")

            with self._lock:
                rinfo = dict(self._route_info.pop(download_id, {}))
                snap = dict(self._last_progress_snap.get(download_id) or {})
            elapsed_total = max(0.05, time.monotonic() - run_started_at)
            avg_speed_mbps = (final_size / (1024.0 * 1024.0)) / elapsed_total
            final_title = saved.name
            prev_segs = list(snap.get("segments") or [])
            if len(prev_segs) > 1:
                done_segs = [
                    {
                        "id": s.get("id", idx + 1),
                        "downloaded": int(s.get("downloaded") or 0),
                        "total": max(1, int(s.get("downloaded") or s.get("total") or 1)),
                        "status": "Terminé",
                    }
                    for idx, s in enumerate(prev_segs)
                ]
            else:
                done_segs = [{
                    "id": 1,
                    "downloaded": final_size,
                    "total": final_size,
                    "status": "Terminé",
                }]
            self._emit({
                "type": "download_progress",
                "download_id": download_id,
                "title": final_title,
                "url": url,
                "status": "completed",
                "progress": 1.0,
                "downloaded_bytes": final_size,
                "total_bytes": final_size,
                "speed_mbps": avg_speed_mbps,
                "eta_seconds": 0.0,
                "can_resume": True,
                "segments": done_segs,
                "saved_path": str(saved),
                "route_info": rinfo,
                "error": "",
                "mode": mode,
            })
            try:
                from security_shield import apply_mark_of_the_web
                apply_mark_of_the_web(saved, host_url=url, referrer_url=str((http_headers or {}).get("Referer") or ""))
            except Exception:
                pass
            self._emit({
                "type": "download_completed",
                "download_id": download_id,
                "title": final_title,
                "saved_path": str(saved),
                "total_bytes": final_size,
                "speed_mbps": avg_speed_mbps,
                "route_info": rinfo,
                "mode": mode,
            })
            self._cleanup_task(download_id, keep_spec=False)
        except _DownloadPaused:
            with self._lock:
                snap = dict(self._last_progress_snap.get(download_id) or {})
            dl_b = int(snap.get("downloaded_bytes") or 0)
            tot_b = int(snap.get("total_bytes") or (direct_info or {}).get("total_bytes") or 0)
            prog = float(snap.get("progress") or ((dl_b / tot_b) if tot_b > 0 else 0.0))
            self._emit({
                "type": "download_progress",
                "download_id": download_id,
                "title": display_title,
                "url": url,
                "status": "paused",
                "progress": max(0.0, min(0.99, prog)),
                "downloaded_bytes": dl_b,
                "total_bytes": tot_b,
                "speed_mbps": 0.0,
                "eta_seconds": None,
                "can_resume": True,
                "segments": list(snap.get("segments") or []),
                "saved_path": "",
                "error": "",
                "mode": mode,
            })
            self._cleanup_task(download_id, keep_spec=True)
        except _DownloadLinkExpired as exp_exc:
            with self._lock:
                snap = dict(self._last_progress_snap.get(download_id) or {})
            dl_b = int(snap.get("downloaded_bytes") or 0)
            tot_b = int(snap.get("total_bytes") or (direct_info or {}).get("total_bytes") or 0)
            prog = float(snap.get("progress") or ((dl_b / tot_b) if tot_b > 0 else 0.0))
            exp_msg = "Lien expiré — cliquez sur Rafraîchir le lien"
            logger.info("Lien expiré détecté (%s, %s) -> conservation .ndpart pour reprise", download_id, exp_exc.reason)
            self._emit({
                "type": "download_progress",
                "download_id": download_id,
                "title": display_title,
                "url": url,
                "status": "link_expired",
                "link_expired": True,
                "progress": max(0.0, min(0.99, prog)),
                "downloaded_bytes": dl_b,
                "total_bytes": tot_b,
                "speed_mbps": 0.0,
                "eta_seconds": None,
                "can_resume": True,
                "segments": list(snap.get("segments") or []),
                "saved_path": "",
                "error": exp_msg,
                "referer": str(clean_headers.get("Referer") or page_url or ""),
                "mode": mode,
            })
            self._cleanup_task(download_id, keep_spec=True)
        except _DownloadCancelled:
            self._emit({
                "type": "download_progress",
                "download_id": download_id,
                "title": display_title,
                "url": url,
                "status": "cancelled",
                "progress": 0.0,
                "downloaded_bytes": 0,
                "total_bytes": 0,
                "speed_mbps": 0.0,
                "eta_seconds": None,
                "can_resume": False,
                "saved_path": "",
                "error": "",
                "mode": mode,
            })
            self._cleanup_task(download_id, keep_spec=False)
        except Exception as exc:
            logger.warning("Échec téléchargement %s : %s", url, exc)
            self._emit_error(download_id, display_title, mode, str(exc))
            self._cleanup_task(download_id, keep_spec=False)

    def _emit_error(self, download_id: str, title: str, mode: str, error: str) -> None:
        with self._lock:
            snap = dict(self._last_progress_snap.get(download_id) or {})
        dl_b = int(snap.get("downloaded_bytes") or 0)
        tot_b = int(snap.get("total_bytes") or 0)
        prog = float(snap.get("progress") or 0.0)
        if is_http_403_error(error):
            short_err = "Erreur : HTTP 403"
        elif is_drm_protected_error(error):
            short_err = "Erreur : Vidéo protégée par DRM"
        else:
            short_err = f"Erreur : {str(error)[:60]}"
        prev_segs = list(snap.get("segments") or [])
        if prev_segs:
            err_segs = [
                {
                    "id": s.get("id", idx + 1),
                    "downloaded": int(s.get("downloaded") or 0),
                    "total": int(s.get("total") or max(1, tot_b or dl_b)),
                    "status": short_err,
                }
                for idx, s in enumerate(prev_segs)
            ]
        else:
            err_segs = [{
                "id": 1,
                "downloaded": dl_b,
                "total": max(1, tot_b or dl_b),
                "status": short_err,
            }]
        self._emit({
            "type": "download_progress",
            "download_id": download_id,
            "title": title,
            "status": "error",
            "progress": prog,
            "downloaded_bytes": dl_b,
            "total_bytes": tot_b,
            "speed_mbps": 0.0,
            "eta_seconds": None,
            "can_resume": False,
            "segments": err_segs,
            "saved_path": "",
            "error": error,
            "mode": mode,
        })

    def _cleanup_task(self, download_id: str, keep_spec: bool = False) -> None:
        with self._lock:
            self._cancel_events.pop(download_id, None)
            self._pause_events.pop(download_id, None)
            self._threads.pop(download_id, None)
            if not keep_spec:
                self._specs.pop(download_id, None)
                self._rate_limiters.pop(download_id, None)
                self._last_progress_snap.pop(download_id, None)
                self._max_progress.pop(download_id, None)
                self._last_total_bytes.pop(download_id, None)

    # ------------------------------------------------------------------
    # Téléchargeur HLS (.m3u8) natif multi-connexions (6–8 threads parallèles)
    # ------------------------------------------------------------------

    def _download_hls_multi(
        self,
        download_id: str,
        url: str,
        quality: dict[str, Any],
        dest_dir: Path,
        display_title: str,
        custom_filename: str,
        http_headers: Optional[dict[str, Any]],
        cancel_ev: threading.Event,
        pause_ev: threading.Event,
        limiter: _SharedRateLimiter,
        max_workers_override: Optional[int] = None,
    ) -> Path:
        """Télécharge un flux HLS (.m3u8) en 6–8 connexions parallèles avec estimation réelle et remux MP4."""
        reencode_h = int(quality.get("reencode_height") or 0) or None
        if reencode_h:
            max_h = None
        else:
            max_h_raw = quality.get("max_height")
            if max_h_raw is None:
                q_id = str(quality.get("id") or "best")
                max_h_raw = {"2160p": 2160, "1080p": 1080, "720p": 720, "480p": 480}.get(q_id)
            max_h = int(max_h_raw) if max_h_raw else None

        playlist = _fetch_and_parse_hls(url, headers=http_headers, max_height=max_h)
        if not playlist.get("ok"):
            raise RuntimeError(str(playlist.get("error") or "Impossible de parser la playlist HLS."))

        segments = list(playlist["segments"])
        total_segments = len(segments)
        total_duration = float(playlist.get("total_duration") or 0.0)
        eff_headers = dict(playlist["headers"])
        init_map_url = str(playlist.get("init_map_url") or "")
        init_map_range = playlist.get("init_map_range")

        route = diagnose_network_route(urllib.parse.urlparse(playlist["playlist_url"]).hostname or "www.youtube.com")
        rec_conns = int(route.get("recommended_connections") or HLS_DEFAULT_CONNECTIONS)
        if total_segments >= 24 and rec_conns >= 8:
            target_workers = HLS_MAX_CONNECTIONS
        else:
            target_workers = HLS_DEFAULT_CONNECTIONS
        num_workers = max(1, min(target_workers, HLS_MAX_CONNECTIONS, total_segments))
        if max_workers_override is not None and max_workers_override >= 1:
            num_workers = min(num_workers, int(max_workers_override))

        # Partition contiguë façon IDM (N. 1 .. N. 6/8)
        slices: list[list[dict[str, Any]]] = []
        base_q, rem = divmod(total_segments, num_workers)
        cursor = 0
        for w in range(num_workers):
            sz = base_q + (1 if w < rem else 0)
            slices.append(segments[cursor:cursor + sz])
            cursor += sz

        # Dossier de reprise déterministe pour Pause / Reprendre
        key_hash = hashlib.sha1(f"hls|{url}|{dest_dir.resolve()}|{custom_filename or display_title}".encode("utf-8")).hexdigest()[:12]
        resume_dir = dest_dir / f".netdrop_hls_{key_hash}"
        resume_dir.mkdir(parents=True, exist_ok=True)
        stage_dir = dest_dir / f".netdrop_yt_{download_id[:10]}"
        stage_dir.mkdir(parents=True, exist_ok=True)

        clean_base = custom_filename or display_title or ""
        clean_base = re.sub(r"^\(\d+\)\s*", "", str(clean_base).strip()).strip()
        if _is_generic_media_title(clean_base):
            clean_stem = f"video_{key_hash[:6]}"
        else:
            clean_stem = Path(sanitize_filename(clean_base)).stem
            if _is_generic_media_title(clean_stem):
                clean_stem = f"video_{key_hash[:6]}"
        clean_title = f"{clean_stem}.mp4"

        # Pool HTTP Keep-Alive partagé (requests.Session + HTTPAdapter 8 connexions)
        http_session: Any = None
        try:
            import requests
            from requests.adapters import HTTPAdapter

            http_session = requests.Session()
            ca_path = ensure_permanent_ca_bundle()
            if ca_path:
                http_session.verify = ca_path
            adapter = HTTPAdapter(
                pool_connections=HLS_MAX_CONNECTIONS,
                pool_maxsize=HLS_MAX_CONNECTIONS,
                max_retries=0,
            )
            http_session.mount("http://", adapter)
            http_session.mount("https://", adapter)
            http_session.headers.update(eff_headers)
            http_session.headers["Connection"] = "keep-alive"
            logger.info("Pool HTTP Keep-Alive activé pour HLS (%d connexions max).", HLS_MAX_CONNECTIONS)
        except Exception as exc:
            logger.debug("requests.Session indisponible, repli urllib : %s", exc)
            http_session = None

        # Précharger les clés AES-128 éventuelles (1 seule requête par URI unique)
        key_cache: dict[str, bytes] = {}
        key_lock = threading.Lock()

        def _get_aes_key(key_uri: str) -> bytes:
            with key_lock:
                if key_uri in key_cache:
                    return key_cache[key_uri]
            kbytes = b""
            for k_attempt in range(2):
                try:
                    if http_session is not None:
                        with http_session.get(key_uri, headers=eff_headers, timeout=(10, 20)) as resp:
                            resp.raise_for_status()
                            kbytes = resp.content[:64]
                    else:
                        req_k = urllib.request.Request(key_uri, headers=eff_headers, method="GET")
                        with urllib.request.urlopen(req_k, timeout=20) as resp:
                            kbytes = resp.read(64)
                    break
                except Exception as exc:
                    if k_attempt == 0 and is_tls_ca_bundle_error(exc):
                        logger.warning("Bundle CA TLS manquant pour la clé AES, récupération : %s", exc)
                        _recover_tls_session(http_session)
                        continue
                    raise
            if len(kbytes) != 16:
                raise RuntimeError(f"Clé AES-128 invalide ({len(kbytes)} octets).")
            with key_lock:
                key_cache[key_uri] = kbytes
            return kbytes

        # État partagé de progression par worker
        lock = threading.Lock()
        worker_done = [0] * num_workers
        worker_completed_segs = [0] * num_workers
        worker_status = ["Connexion…"] * num_workers
        worker_inflight_frac = [0.0] * num_workers
        completed_seg_count = 0
        completed_seg_bytes = 0
        completed_seg_dur = 0.0
        downloaded_bytes = 0
        initial_done = 0

        for w, sl in enumerate(slices):
            for seg in sl:
                sf = resume_dir / f"seg_{seg['index']:06d}.ts"
                if sf.is_file() and sf.stat().st_size > 0:
                    sz = sf.stat().st_size
                    worker_done[w] += sz
                    worker_completed_segs[w] += 1
                    completed_seg_count += 1
                    completed_seg_bytes += sz
                    completed_seg_dur += float(seg.get("duration") or 0.0)
                    downloaded_bytes += sz
                    initial_done += sz
            if worker_completed_segs[w] >= len(sl):
                worker_status[w] = "Terminé"

        started_at = time.monotonic()
        last_emit = 0.0
        last_byte_time = started_at
        last_nonzero_speed_bps = 0.0
        smoothed_total_bytes = 0.0
        last_est_total = 0
        max_frac_local = 0.0
        speed_samples: deque[tuple[float, int]] = deque(maxlen=60)
        speed_samples.append((started_at, initial_done))

        def _estimate_total_bytes(
            dl_now: int,
            c_count: int,
            c_bytes: int,
            c_dur: float,
        ) -> int:
            nonlocal smoothed_total_bytes
            if c_count <= 0 or c_bytes <= 0:
                return 0
            if total_duration > 0.0 and c_dur > 0.0:
                raw_est = (c_bytes / c_dur) * total_duration
            else:
                raw_est = (c_bytes / c_count) * total_segments
            if smoothed_total_bytes <= 0.0 or c_count < 4:
                smoothed_total_bytes = float(raw_est)
            elif c_count < 10:
                smoothed_total_bytes = 0.5 * smoothed_total_bytes + 0.5 * float(raw_est)
            else:
                # Moyenne exponentielle lente (EMA) après 10 segments pour stabiliser la taille totale
                smoothed_total_bytes = 0.9 * smoothed_total_bytes + 0.1 * float(raw_est)
            return max(dl_now, int(round(smoothed_total_bytes)))

        def _build_worker_rows(est_total: int, default_status: Optional[str] = None) -> list[dict[str, Any]]:
            rows: list[dict[str, Any]] = []
            for w in range(num_workers):
                sl_len = max(1, len(slices[w]))
                if est_total > 0 and total_segments > 0:
                    est_w = max(worker_done[w], int(round(est_total * (sl_len / total_segments))))
                else:
                    # Ne JAMAIS renvoyer total == downloaded avant de connaître la taille réelle
                    est_w = 0
                st = default_status if default_status is not None else worker_status[w]
                rows.append({
                    "id": w + 1,
                    "downloaded": worker_done[w],
                    "total": est_w,
                    "status": st,
                })
            return rows

        def _report(force: bool = False, status: str = "downloading", row_override: Optional[str] = None) -> None:
            nonlocal last_emit, last_nonzero_speed_bps, max_frac_local, last_est_total
            now = time.monotonic()
            if not force and last_emit > 0.0 and (now - last_emit) < PROGRESS_EMIT_INTERVAL:
                return
            last_emit = now
            with lock:
                dl_now = downloaded_bytes
                c_count = completed_seg_count
                c_bytes = completed_seg_bytes
                c_dur = completed_seg_dur
                inflight = sum(worker_inflight_frac)
                lbt = last_byte_time
                speed_samples.append((now, dl_now))
                # Vitesse lissée sur fenêtre glissante de 3 secondes
                cutoff = now - 3.0
                while len(speed_samples) > 2 and speed_samples[0][0] < cutoff:
                    speed_samples.popleft()
                t_old, b_old = speed_samples[0]
                dt_win = now - t_old
                if dt_win >= 0.25 and dl_now > b_old:
                    speed_bps = (dl_now - b_old) / dt_win
                else:
                    speed_bps = max(0, dl_now - initial_done) / max(0.05, now - started_at)
                # Maintenir la dernière vitesse valide lors d'une micro-pause < 1,5 s entre segments
                if speed_bps <= 0.0 and (now - lbt) < 1.5 and last_nonzero_speed_bps > 0.0:
                    speed_bps = last_nonzero_speed_bps
                elif speed_bps > 0.0:
                    last_nonzero_speed_bps = speed_bps
                est_total = _estimate_total_bytes(dl_now, c_count, c_bytes, c_dur)
                if est_total > 0 and last_est_total > 0 and est_total > last_est_total * 1.5:
                    max_frac_local = 0.0
                if est_total > 0:
                    last_est_total = est_total
                rows = _build_worker_rows(est_total, default_status=row_override)

                if total_segments > 0:
                    seg_frac = min(0.99, max(0.0, (c_count + inflight) / total_segments))
                else:
                    seg_frac = 0.0
                if est_total > 0 and c_count >= 1:
                    byte_frac = min(0.99, max(0.0, dl_now / est_total))
                    raw_frac = min(0.99, 0.5 * seg_frac + 0.5 * byte_frac)
                else:
                    raw_frac = seg_frac
                # Progression monotone plafonnée strictement à 99 % avant la fin réelle
                if raw_frac > max_frac_local:
                    max_frac_local = min(0.99, raw_frac)
                frac = min(0.99, max_frac_local)

            if est_total > dl_now and speed_bps > 1.0:
                eta: Optional[float] = (est_total - dl_now) / speed_bps
            else:
                eta = None
            self._emit({
                "type": "download_progress",
                "download_id": download_id,
                "title": clean_title,
                "url": url,
                "status": status,
                "progress": frac,
                "downloaded_bytes": dl_now,
                "total_bytes": est_total,
                "speed_mbps": speed_bps / (1024.0 * 1024.0),
                "eta_seconds": eta,
                "can_resume": True,
                "segments": rows,
                "saved_path": "",
                "error": "",
                "mode": "hls",
            })

        def _fetch_segment_bytes(seg: dict[str, Any], worker_idx: int) -> bytes:
            hdrs = dict(eff_headers)
            br = seg.get("byte_range")
            if br is not None:
                hdrs["Range"] = f"bytes={br[0]}-{br[1]}"
            chunks: list[bytes] = []
            seg_got = 0
            if http_session is not None:
                with http_session.get(seg["url"], headers=hdrs, stream=True, timeout=(10, 25)) as resp:
                    resp.raise_for_status()
                    clen = int(resp.headers.get("Content-Length") or 0)
                    with lock:
                        worker_status[worker_idx] = "Réception des données…"
                    for chunk in resp.iter_content(chunk_size=HTTP_CHUNK_SIZE):
                        if cancel_ev.is_set():
                            raise _DownloadCancelled()
                        if pause_ev.is_set():
                            raise _DownloadPaused()
                        if not chunk:
                            continue
                        limiter.throttle(len(chunk), cancel_ev, pause_ev)
                        chunks.append(chunk)
                        seg_got += len(chunk)
                        with lock:
                            worker_done[worker_idx] += len(chunk)
                            downloaded_bytes_nonlocal_update(len(chunk))
                            worker_inflight_frac[worker_idx] = min(0.95, seg_got / clen) if clen > 0 else 0.5
                        _report(force=False)
            else:
                req = urllib.request.Request(seg["url"], headers=hdrs, method="GET")
                with urllib.request.urlopen(req, timeout=25) as resp:
                    clen = int(resp.headers.get("Content-Length") or 0)
                    with lock:
                        worker_status[worker_idx] = "Réception des données…"
                    while True:
                        if cancel_ev.is_set():
                            raise _DownloadCancelled()
                        if pause_ev.is_set():
                            raise _DownloadPaused()
                        chunk = resp.read(HTTP_CHUNK_SIZE)
                        if not chunk:
                            break
                        limiter.throttle(len(chunk), cancel_ev, pause_ev)
                        chunks.append(chunk)
                        seg_got += len(chunk)
                        with lock:
                            worker_done[worker_idx] += len(chunk)
                            downloaded_bytes_nonlocal_update(len(chunk))
                            worker_inflight_frac[worker_idx] = min(0.95, seg_got / clen) if clen > 0 else 0.5
                        _report(force=False)
            data = b"".join(chunks)
            key_meta = seg.get("key")
            if key_meta and key_meta.get("method") == "AES-128":
                key_bytes = _get_aes_key(str(key_meta["uri"]))
                iv_hex = str(key_meta.get("iv_hex") or "").strip()
                if iv_hex:
                    clean_hex = iv_hex[2:] if iv_hex.lower().startswith("0x") else iv_hex
                    iv_bytes = bytes.fromhex(clean_hex.zfill(32)[-32:])
                else:
                    iv_bytes = int(seg["seq"]).to_bytes(16, byteorder="big")
                data = _decrypt_aes128_cbc(data, key_bytes, iv_bytes)
            return data

        def downloaded_bytes_nonlocal_update(delta: int) -> None:
            nonlocal downloaded_bytes, last_byte_time
            downloaded_bytes += delta
            if delta > 0:
                last_byte_time = time.monotonic()

        def _worker_run(worker_idx: int, sl: list[dict[str, Any]]) -> None:
            nonlocal downloaded_bytes, completed_seg_count, completed_seg_bytes, completed_seg_dur
            for seg in sl:
                if cancel_ev.is_set():
                    raise _DownloadCancelled()
                if pause_ev.is_set():
                    with lock:
                        worker_status[worker_idx] = "En pause"
                    raise _DownloadPaused()
                sf = resume_dir / f"seg_{seg['index']:06d}.ts"
                if sf.is_file() and sf.stat().st_size > 0:
                    continue
                tmp_sf = resume_dir / f"seg_{seg['index']:06d}.ts.tmp"
                last_err: Optional[Exception] = None
                before_worker_done = 0
                for attempt in range(6):
                    if cancel_ev.is_set():
                        raise _DownloadCancelled()
                    if pause_ev.is_set():
                        with lock:
                            worker_status[worker_idx] = "En pause"
                        raise _DownloadPaused()
                    with lock:
                        before_worker_done = worker_done[worker_idx]
                        worker_inflight_frac[worker_idx] = 0.0
                    try:
                        data = _fetch_segment_bytes(seg, worker_idx)
                        if not data:
                            raise RuntimeError("Segment vide reçu.")
                        tmp_sf.write_bytes(data)
                        os.replace(tmp_sf, sf)
                        with lock:
                            # Ajuster si déchiffrement AES a retiré le padding PKCS7
                            raw_added = worker_done[worker_idx] - before_worker_done
                            delta_adj = len(data) - raw_added
                            if delta_adj != 0:
                                worker_done[worker_idx] += delta_adj
                                downloaded_bytes += delta_adj
                            worker_completed_segs[worker_idx] += 1
                            worker_inflight_frac[worker_idx] = 0.0
                            completed_seg_count += 1
                            completed_seg_bytes += len(data)
                            completed_seg_dur += float(seg.get("duration") or 0.0)
                        _report(force=False)
                        last_err = None
                        break
                    except (_DownloadCancelled, _DownloadPaused):
                        tmp_sf.unlink(missing_ok=True)
                        with lock:
                            delta_rb = worker_done[worker_idx] - before_worker_done
                            worker_done[worker_idx] = before_worker_done
                            downloaded_bytes = max(0, downloaded_bytes - delta_rb)
                            worker_inflight_frac[worker_idx] = 0.0
                        raise
                    except Exception as exc:
                        last_err = exc
                        tmp_sf.unlink(missing_ok=True)
                        with lock:
                            delta_rb = worker_done[worker_idx] - before_worker_done
                            worker_done[worker_idx] = before_worker_done
                            downloaded_bytes = max(0, downloaded_bytes - delta_rb)
                            worker_inflight_frac[worker_idx] = 0.0
                        if is_tls_ca_bundle_error(exc):
                            recovered_ca = _recover_tls_session(http_session)
                            logger.warning(
                                "Erreur bundle CA TLS sur segment HLS %d (tentative %d/6), "
                                "restauration vers %s et relance du segment : %s",
                                seg["index"] + 1,
                                attempt + 1,
                                recovered_ca or "certificats système",
                                exc,
                            )
                            if attempt < 5:
                                time.sleep(0.15)
                                continue
                        if attempt < 5:
                            time.sleep(min(2.5, 0.35 * (attempt + 1)))
                if last_err is not None:
                    raise last_err
            with lock:
                worker_status[worker_idx] = "Terminé"
                worker_inflight_frac[worker_idx] = 0.0
            _report(force=True)

        logger.info(
            "HLS multi-connexions démarré : %d threads, %d segments, durée=%.1fs, route=%s",
            num_workers,
            total_segments,
            total_duration,
            route.get("family"),
        )
        _report(force=True, status="downloading")

        keep_resume = False
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=num_workers) as pool:
                futs = [pool.submit(_worker_run, w, sl) for w, sl in enumerate(slices)]
                for fut in concurrent.futures.as_completed(futs):
                    fut.result()

            if cancel_ev.is_set():
                raise _DownloadCancelled()
            if pause_ev.is_set():
                keep_resume = True
                raise _DownloadPaused()

            # Télécharger le segment d'initialisation fMP4 éventuel (#EXT-X-MAP)
            init_map_bytes = b""
            if init_map_url:
                hdrs_m = dict(eff_headers)
                if init_map_range is not None:
                    hdrs_m["Range"] = f"bytes={init_map_range[0]}-{init_map_range[1]}"
                for m_attempt in range(2):
                    try:
                        if http_session is not None:
                            with http_session.get(init_map_url, headers=hdrs_m, timeout=(10, 20)) as resp:
                                resp.raise_for_status()
                                init_map_bytes = resp.content
                        else:
                            req_m = urllib.request.Request(init_map_url, headers=hdrs_m, method="GET")
                            with urllib.request.urlopen(req_m, timeout=20) as resp:
                                init_map_bytes = resp.read()
                        break
                    except Exception as exc:
                        if m_attempt == 0 and is_tls_ca_bundle_error(exc):
                            logger.warning("Bundle CA TLS manquant pour init_map fMP4, récupération : %s", exc)
                            _recover_tls_session(http_session)
                            continue
                        raise

            # Phase d'assemblage et remux MP4 universel H.264/AAC
            with lock:
                est_final = max(downloaded_bytes, completed_seg_bytes)
                merge_rows = _build_worker_rows(est_final, default_status="Terminé")
            self._emit({
                "type": "download_progress",
                "download_id": download_id,
                "title": clean_title,
                "url": url,
                "status": "merging",
                "progress": 0.99,
                "downloaded_bytes": est_final,
                "total_bytes": est_final,
                "speed_mbps": 0.0,
                "eta_seconds": 0.0,
                "can_resume": False,
                "segments": merge_rows,
                "saved_path": "",
                "error": "",
                "mode": "hls",
            })

            combined_ts = stage_dir / f"{clean_stem}.combined.ts"
            with open(combined_ts, "wb", buffering=DISK_WRITE_BUFFER_SIZE) as out:
                if init_map_bytes:
                    out.write(init_map_bytes)
                for seg in segments:
                    sf = resume_dir / f"seg_{seg['index']:06d}.ts"
                    if not sf.is_file() or sf.stat().st_size <= 0:
                        raise RuntimeError(f"Segment HLS {seg['index'] + 1}/{total_segments} manquant.")
                    with open(sf, "rb", buffering=DISK_WRITE_BUFFER_SIZE) as src:
                        shutil.copyfileobj(src, out, length=DISK_WRITE_BUFFER_SIZE)

            ffmpeg_path = find_ffmpeg()
            out_stage_file = combined_ts
            if reencode_h:
                if not ffmpeg_path:
                    raise RuntimeError("Le composant de conversion audio/vidéo est indisponible. Vérifiez la mise à jour du moteur vidéo dans Paramètres.")
                conv_rows = _build_worker_rows(est_final, default_status=f"Conversion vidéo {reencode_h}p…")
                self._emit({
                    "type": "download_progress",
                    "download_id": download_id,
                    "title": clean_title,
                    "url": url,
                    "status": "converting",
                    "progress": 0.99,
                    "downloaded_bytes": est_final,
                    "total_bytes": est_final,
                    "speed_mbps": 0.0,
                    "eta_seconds": 0.0,
                    "can_resume": False,
                    "segments": conv_rows,
                    "saved_path": "",
                    "error": "",
                    "mode": "hls",
                })
                src_info = probe_media_codecs(combined_ts)
                src_h = int(src_info.get("height") or 0)
                reencoded_mp4 = stage_dir / f"{clean_stem}.mp4"
                cmd = [
                    ffmpeg_path, "-y", "-hide_banner", "-loglevel", "error",
                    "-i", str(combined_ts),
                ]
                if src_h == 0 or src_h > reencode_h:
                    cmd.extend(["-vf", f"scale=-2:{reencode_h}"])
                cmd.extend([
                    "-c:v", "libx264",
                    "-pix_fmt", "yuv420p",
                    "-preset", "veryfast",
                    "-crf", "22",
                    "-c:a", "aac",
                    "-b:a", "192k",
                    "-movflags", "+faststart",
                    str(reencoded_mp4),
                ])
                with _suppress_windows_console_popups():
                    proc = subprocess.Popen(
                        cmd,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        **_win_subprocess_kwargs(),
                    )
                    t_enc_start = time.monotonic()
                    while proc.poll() is None:
                        if cancel_ev.is_set():
                            try:
                                proc.terminate()
                                proc.wait(timeout=3)
                            except Exception:
                                try:
                                    proc.kill()
                                except Exception:
                                    pass
                            raise _DownloadCancelled()
                        if time.monotonic() - t_enc_start > 1800:
                            try:
                                proc.kill()
                            except Exception:
                                pass
                            raise RuntimeError(f"Réencodage H.264 {reencode_h}p expiré (timeout 1800 s).")
                        time.sleep(0.25)
                    _out_s, err_s = proc.communicate()
                if proc.returncode != 0 or not reencoded_mp4.is_file() or reencoded_mp4.stat().st_size <= 0:
                    reencoded_mp4.unlink(missing_ok=True)
                    raise RuntimeError(f"Réencodage H.264 {reencode_h}p échoué : {(err_s or _out_s or '').strip()}")
                combined_ts.unlink(missing_ok=True)
                out_stage_file = reencoded_mp4
            elif ffmpeg_path:
                merged_mp4 = stage_dir / f"{clean_stem}.mp4"
                remux_cmds = [
                    [
                        ffmpeg_path, "-y", "-hide_banner", "-loglevel", "error",
                        "-i", str(combined_ts),
                        "-c", "copy",
                        "-bsf:a", "aac_adtstoasc",
                        "-movflags", "+faststart",
                        str(merged_mp4),
                    ],
                    [
                        ffmpeg_path, "-y", "-hide_banner", "-loglevel", "error",
                        "-i", str(combined_ts),
                        "-c", "copy",
                        "-movflags", "+faststart",
                        str(merged_mp4),
                    ],
                ]
                remux_ok = False
                for cmd in remux_cmds:
                    with _suppress_windows_console_popups():
                        proc = subprocess.run(
                            cmd,
                            capture_output=True,
                            text=True,
                            encoding="utf-8",
                            errors="replace",
                            timeout=600,
                            **_win_subprocess_kwargs(),
                        )
                    if proc.returncode == 0 and merged_mp4.is_file() and merged_mp4.stat().st_size > 0:
                        remux_ok = True
                        break
                if remux_ok:
                    combined_ts.unlink(missing_ok=True)
                    out_stage_file = ensure_universal_mp4(merged_mp4, stage_dir)

            with self._lock:
                self._route_info[download_id] = {
                    **route,
                    "protocol": "hls_multi",
                    "connections": num_workers,
                    "segments_total": total_segments,
                    "est_total_bytes": est_final,
                    **({"reencode_height": reencode_h} if reencode_h else {}),
                }

            final_name = clean_title if out_stage_file.suffix.lower() == ".mp4" else f"{clean_stem}{out_stage_file.suffix}"
            final_dest = make_unique_path(dest_dir, final_name)
            shutil.move(str(out_stage_file), str(final_dest))
            return final_dest
        except _DownloadPaused:
            keep_resume = True
            raise
        except _DownloadCancelled:
            keep_resume = False
            raise
        finally:
            if http_session is not None:
                try:
                    http_session.close()
                except Exception:
                    pass
            shutil.rmtree(stage_dir, ignore_errors=True)
            if not keep_resume:
                shutil.rmtree(resume_dir, ignore_errors=True)

    # ------------------------------------------------------------------
    # Voie rapide multi-connexions adaptative (4 à 8 segments, 8->4->2->1)
    # ------------------------------------------------------------------

    def _download_url_adaptive_segments(
        self,
        download_id: str,
        url: str,
        out_path: Path,
        resume_dir: Path,
        title: str,
        total_bytes: int,
        headers: Optional[dict[str, str]],
        max_connections: int,
        cancel_ev: threading.Event,
        pause_ev: threading.Event,
        limiter: _SharedRateLimiter,
        progress_offset: int = 0,
        combined_total: int = 0,
    ) -> tuple[Path, int]:
        """Télécharge un flux HTTP(S) Range en 4–8 segments avec repli adaptatif (8->4->2->1) sur 403/erreur."""
        resume_dir.mkdir(parents=True, exist_ok=True)
        eff_hdrs = dict(headers or {})
        eff_hdrs.setdefault("User-Agent", USER_AGENT)

        if total_bytes <= 0:
            probe = _probe_stream_speed(url, eff_hdrs, probe_bytes=16 * 1024, timeout=6.0)
            if not probe.get("ok"):
                raise RuntimeError(probe.get("error") or f"Flux inaccessible (HTTP {probe.get('status')})")
            try:
                req_h = urllib.request.Request(url, headers=eff_hdrs, method="HEAD")
                with urllib.request.urlopen(req_h, timeout=8) as r:
                    total_bytes = int(r.headers.get("Content-Length") or 0)
            except Exception:
                total_bytes = 0
        if total_bytes <= 0:
            raise RuntimeError("Taille totale du flux inconnue pour la segmentation Range.")

        if total_bytes >= 250 * 1024 * 1024:
            target_segs = 8
        elif total_bytes >= 100 * 1024 * 1024:
            target_segs = 6
        else:
            target_segs = 4
        num_segs = max(2, min(target_segs, max(1, int(max_connections))))
        if total_bytes < 2 * 1024 * 1024:
            num_segs = 1

        seg_size = total_bytes // num_segs
        segments: list[tuple[int, int, int]] = []
        for idx in range(num_segs):
            s = idx * seg_size
            e = (total_bytes - 1) if idx == num_segs - 1 else (s + seg_size - 1)
            segments.append((idx, s, e))

        seg_done = [0] * num_segs
        seg_total = [e - s + 1 for _, s, e in segments]
        seg_status = ["Connexion…"] * num_segs
        initial_done = 0
        for idx, s, e in segments:
            pf = resume_dir / f"part.{idx}"
            expected = e - s + 1
            if pf.is_file():
                sz = pf.stat().st_size
                if sz > expected:
                    pf.unlink(missing_ok=True)
                else:
                    seg_done[idx] = sz
                    initial_done += sz
                    if sz >= expected:
                        seg_status[idx] = "Terminé"

        lock = threading.Lock()
        downloaded_bytes = initial_done
        last_emit = 0.0
        started_at = time.monotonic()
        eff_combined_total = combined_total if combined_total > 0 else total_bytes

        def _report(force: bool = False, status: str = "downloading") -> None:
            nonlocal last_emit
            now = time.monotonic()
            if not force and last_emit > 0.0 and (now - last_emit) < PROGRESS_EMIT_INTERVAL:
                return
            last_emit = now
            with lock:
                done_now = downloaded_bytes
                snap = [
                    {
                        "id": idx + 1,
                        "downloaded": seg_done[idx],
                        "total": seg_total[idx],
                        "status": seg_status[idx],
                    }
                    for idx in range(num_segs)
                ]
            elapsed = max(0.05, now - started_at)
            session_bytes = max(0, done_now - initial_done)
            speed_bps = session_bytes / elapsed
            disp_done = progress_offset + done_now
            remaining = max(0, eff_combined_total - disp_done)
            eta = (remaining / speed_bps) if speed_bps > 1.0 else None
            frac = (disp_done / eff_combined_total) if eff_combined_total > 0 else 0.0
            self._emit({
                "type": "download_progress",
                "download_id": download_id,
                "title": title,
                "url": url,
                "status": status,
                "progress": max(0.0, min(0.99, frac)),
                "downloaded_bytes": disp_done,
                "total_bytes": eff_combined_total,
                "speed_mbps": speed_bps / (1024.0 * 1024.0),
                "eta_seconds": eta,
                "can_resume": True,
                "segments": snap,
                "saved_path": "",
                "error": "",
                "mode": "direct_multi",
            })

        def _fetch_one(idx: int, s: int, e: int) -> None:
            nonlocal downloaded_bytes
            pf = resume_dir / f"part.{idx}"
            expected = e - s + 1
            existing = pf.stat().st_size if pf.is_file() else 0
            if existing >= expected:
                with lock:
                    seg_status[idx] = "Terminé"
                return
            req_start = s + existing
            hdrs = dict(eff_hdrs)
            hdrs["Range"] = f"bytes={req_start}-{e}"
            req = urllib.request.Request(url, headers=hdrs, method="GET")
            mode_open = "ab" if existing > 0 else "wb"
            with urllib.request.urlopen(req, timeout=30) as resp:
                code = int(getattr(resp, "status", resp.getcode()))
                if code not in (200, 206):
                    raise RuntimeError(f"HTTP Error {code}")
                if code == 200 and req_start > 0:
                    raise RuntimeError("Le serveur a ignoré l'en-tête Range.")
                with lock:
                    seg_status[idx] = "Réception des données…"
                with open(pf, mode_open, buffering=DISK_WRITE_BUFFER_SIZE) as f:
                    while True:
                        if cancel_ev.is_set():
                            raise _DownloadCancelled()
                        if pause_ev.is_set():
                            with lock:
                                seg_status[idx] = "En pause"
                            raise _DownloadPaused()
                        chunk = resp.read(HTTP_CHUNK_SIZE)
                        if not chunk:
                            break
                        limiter.throttle(len(chunk), cancel_ev, pause_ev)
                        f.write(chunk)
                        with lock:
                            seg_done[idx] += len(chunk)
                            downloaded_bytes += len(chunk)
                        _report(force=False)
                with lock:
                    seg_status[idx] = "Terminé"

        worker_tiers = [w for w in (num_segs, 4, 2, 1) if w <= num_segs]
        dedup_tiers: list[int] = []
        for w in worker_tiers:
            if w not in dedup_tiers:
                dedup_tiers.append(w)

        _report(force=True, status="downloading")
        last_err: Optional[Exception] = None
        final_workers_used = num_segs
        for pass_idx in range(10):
            if cancel_ev.is_set():
                raise _DownloadCancelled()
            if pause_ev.is_set():
                raise _DownloadPaused()

            pending = [
                (idx, s, e) for idx, s, e in segments
                if not ((resume_dir / f"part.{idx}").is_file() and (resume_dir / f"part.{idx}").stat().st_size >= (e - s + 1))
            ]
            if not pending:
                break

            cur_workers = dedup_tiers[min(pass_idx, len(dedup_tiers) - 1)]
            final_workers_used = cur_workers
            pass_err: Optional[Exception] = None
            with concurrent.futures.ThreadPoolExecutor(max_workers=cur_workers) as pool:
                futs = [pool.submit(_fetch_one, idx, s, e) for idx, s, e in pending]
                for fut in concurrent.futures.as_completed(futs):
                    try:
                        fut.result()
                    except (_DownloadCancelled, _DownloadPaused):
                        raise
                    except Exception as exc:
                        pass_err = exc
                        last_err = exc
                        if is_http_403_error(str(exc)):
                            break
            if pass_err is None:
                continue
            # Conserver les octets déjà écrits et réduire le parallélisme avant reprise
            next_w = dedup_tiers[min(pass_idx + 1, len(dedup_tiers) - 1)]
            logger.warning(
                "Erreur segment (%s) — reprise adaptative %d -> %d connexion(s) (essai %d/10)",
                pass_err,
                cur_workers,
                next_w,
                pass_idx + 1,
            )
            time.sleep(min(2.0, 0.35 * (pass_idx + 1)))

        # Vérifier l'intégralité de tous les segments
        for idx, s, e in segments:
            pf = resume_dir / f"part.{idx}"
            expected = e - s + 1
            if not pf.is_file() or pf.stat().st_size != expected:
                raise last_err or RuntimeError(f"Segment {idx + 1} incomplet après 10 tentatives.")

        tmp_out = out_path.with_suffix(out_path.suffix + ".ndtmp")
        with open(tmp_out, "wb", buffering=DISK_WRITE_BUFFER_SIZE) as out:
            for idx, _, _ in segments:
                pf = resume_dir / f"part.{idx}"
                with open(pf, "rb", buffering=DISK_WRITE_BUFFER_SIZE) as src:
                    shutil.copyfileobj(src, out, length=DISK_WRITE_BUFFER_SIZE)
        os.replace(tmp_out, out_path)
        shutil.rmtree(resume_dir, ignore_errors=True)
        return out_path, final_workers_used

    def _try_fast_youtube_direct_download(
        self,
        download_id: str,
        url: str,
        quality: dict[str, Any],
        stage_dir: Path,
        display_title: str,
        custom_filename: str,
        cookies_mode: str,
        cookies_file: str,
        ffmpeg_path: str,
        route: dict[str, Any],
        cancel_ev: threading.Event,
        pause_ev: threading.Event,
        limiter: _SharedRateLimiter,
    ) -> Optional[Path]:
        """Extrait les flux HTTPS avc1+mp4a et les télécharge en multi-connexions adaptatif + fusion ffmpeg."""
        import yt_dlp

        q_id = str(quality.get("id") or "best")
        max_h_map = {"2160p": 2160, "1080p": 1080, "720p": 720, "480p": 480}
        max_h = max_h_map.get(q_id)

        info = None
        chosen_profile: Optional[list[str]] = None
        for profile in YOUTUBE_PLAYER_CLIENT_PROFILES:
            opts: dict[str, Any] = {
                "quiet": True,
                "no_warnings": True,
                "noplaylist": True,
                "skip_download": True,
                "source_address": route.get("source_address", "0.0.0.0"),
                "socket_timeout": 20,
            }
            _apply_js_runtime_to_ydl_opts(opts)
            _apply_cookies_to_ydl_opts(opts, cookies_mode, cookies_file, player_clients=profile)
            try:
                with _suppress_windows_console_popups():
                    with yt_dlp.YoutubeDL(opts) as ydl:
                        cand = ydl.extract_info(url, download=False)
                if isinstance(cand, dict) and cand.get("formats"):
                    info = cand
                    chosen_profile = profile
                    break
            except Exception as exc:
                logger.debug("Fast-path info %s échoué: %s", profile, exc)
                if is_http_403_error(str(exc)) or is_drm_protected_error(str(exc)):
                    _clear_ytdlp_cache()
        if not info:
            return None

        formats = [f for f in (info.get("formats") or []) if isinstance(f, dict)]
        v_cands = [
            f for f in formats
            if f.get("protocol") == "https"
            and (f.get("vcodec") or "").startswith("avc1")
            and f.get("url")
            and (f.get("filesize") or f.get("filesize_approx") or 0) > 2 * 1024 * 1024
            and (max_h is None or (f.get("height") or 0) <= max_h)
        ]
        a_cands = [
            f for f in formats
            if f.get("protocol") == "https"
            and f.get("vcodec") == "none"
            and (f.get("acodec") or "").startswith("mp4a")
            and f.get("url")
        ]
        if not v_cands or not a_cands:
            return None

        # Préférer la plus haute résolution avc1 HTTPS correspondant à la qualité demandée
        v_cands.sort(key=lambda x: (int(x.get("height") or 0), float(x.get("fps") or 0), float(x.get("tbr") or 0)), reverse=True)
        a_cands.sort(key=lambda x: (float(x.get("abr") or x.get("tbr") or 0)), reverse=True)
        best_a = a_cands[0]

        best_v = None
        best_probe: Optional[dict[str, Any]] = None
        for cand_v in v_cands[:3]:
            probe = _probe_stream_speed(str(cand_v["url"]), cand_v.get("http_headers"))
            if probe.get("ok"):
                best_v = cand_v
                best_probe = probe
                break
        if best_v is None or best_probe is None:
            return None

        v_size = int(best_v.get("filesize") or best_v.get("filesize_approx") or 0)
        a_size = int(best_a.get("filesize") or best_a.get("filesize_approx") or 0)
        combined = v_size + a_size
        raw_title = str(info.get("title") or display_title or "video")
        clean_title = custom_filename or f"{sanitize_filename(raw_title)}.mp4"
        max_conns = int(route.get("recommended_connections") or 6)

        v_out = stage_dir / "fast_video.mp4"
        a_out = stage_dir / "fast_audio.m4a"
        v_res = stage_dir / ".segs_v"
        a_res = stage_dir / ".segs_a"

        logger.info(
            "Fast HTTPS multi-conn activé : route=%s, client=%s, video=%s (%sp, %.1f Mo, sonde %.2f Mo/s), audio=%s, max_conns=%d",
            route.get("family"),
            chosen_profile,
            best_v.get("format_id"),
            best_v.get("height"),
            v_size / (1024 * 1024),
            best_probe.get("speed_mbps", 0.0),
            best_a.get("format_id"),
            max_conns,
        )

        _, v_workers = self._download_url_adaptive_segments(
            download_id=download_id,
            url=str(best_v["url"]),
            out_path=v_out,
            resume_dir=v_res,
            title=clean_title,
            total_bytes=v_size,
            headers=best_v.get("http_headers"),
            max_connections=max_conns,
            cancel_ev=cancel_ev,
            pause_ev=pause_ev,
            limiter=limiter,
            progress_offset=0,
            combined_total=combined,
        )
        _, a_workers = self._download_url_adaptive_segments(
            download_id=download_id,
            url=str(best_a["url"]),
            out_path=a_out,
            resume_dir=a_res,
            title=clean_title,
            total_bytes=a_size,
            headers=best_a.get("http_headers"),
            max_connections=min(4, max_conns),
            cancel_ev=cancel_ev,
            pause_ev=pause_ev,
            limiter=limiter,
            progress_offset=v_out.stat().st_size if v_out.is_file() else v_size,
            combined_total=combined,
        )

        with self._lock:
            self._route_info[download_id] = {
                **route,
                "protocol": "https_adaptive",
                "player_client": chosen_profile,
                "video_format": str(best_v.get("format_id")),
                "video_height": int(best_v.get("height") or 0),
                "audio_format": str(best_a.get("format_id")),
                "connections": v_workers,
                "audio_connections": a_workers,
                "probe_speed_mbps": best_probe.get("speed_mbps", 0.0),
            }

        self._emit({
            "type": "download_progress",
            "download_id": download_id,
            "title": clean_title,
            "url": url,
            "status": "merging",
            "progress": 0.99,
            "downloaded_bytes": combined,
            "total_bytes": combined,
            "speed_mbps": 0.0,
            "eta_seconds": 0.0,
            "can_resume": False,
            "segments": [{
                "id": 1,
                "downloaded": combined,
                "total": max(1, combined),
                "status": "Fusion audio/vidéo…",
            }],
            "saved_path": "",
            "error": "",
            "mode": "direct_multi",
        })

        stem = Path(sanitize_filename(clean_title)).stem
        merged_mp4 = stage_dir / f"{stem}.mp4"
        cmd = [
            ffmpeg_path, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(v_out),
            "-i", str(a_out),
            "-c", "copy",
            "-movflags", "+faststart",
            str(merged_mp4),
        ]
        with _suppress_windows_console_popups():
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=300,
                **_win_subprocess_kwargs(),
            )
        if proc.returncode != 0 or not merged_mp4.is_file() or merged_mp4.stat().st_size <= 0:
            logger.error("Fusion ffmpeg échouée : %s", proc.stderr or proc.stdout)
            raise RuntimeError("Échec de la fusion audio/vidéo.")
        v_out.unlink(missing_ok=True)
        a_out.unlink(missing_ok=True)
        return merged_mp4

    # ------------------------------------------------------------------
    # Téléchargement via yt-dlp (librairie embarquée ou binaire externe)
    # ------------------------------------------------------------------

    def _download_with_ytdlp(
        self,
        download_id: str,
        url: str,
        quality: dict[str, Any],
        dest_dir: Path,
        display_title: str,
        cancel_ev: threading.Event,
        custom_filename: str = "",
        cookies_mode: str = "none",
        cookies_file: str = "",
        pause_ev: Optional[threading.Event] = None,
        limiter: Optional[_SharedRateLimiter] = None,
        http_headers: Optional[dict[str, Any]] = None,
        max_workers_override: Optional[int] = None,
    ) -> Path:
        pause_flag = pause_ev or threading.Event()
        rate_lim = limiter or _SharedRateLimiter(0)
        ffmpeg_path = find_ffmpeg()
        is_audio = bool(quality.get("is_audio"))
        clean_headers = _sanitize_http_headers(http_headers)

        if is_audio and not ffmpeg_path:
            raise RuntimeError(
                "Le composant de conversion audio est indisponible. "
                "Vérifiez la mise à jour du moteur vidéo dans Paramètres puis réessayez."
            )

        format_spec = str(quality.get("format_spec") or _build_universal_format_spec())
        if not is_audio and not ffmpeg_path:
            q_id = str(quality.get("id") or "best")
            max_h_map = {"2160p": 2160, "1080p": 1080, "720p": 720, "480p": 480}
            if q_id in max_h_map:
                mh = max_h_map[q_id]
                format_spec = f"best[vcodec^=avc1][height<={mh}]/best[height<={mh}][ext=mp4]/best[height<={mh}]/best[ext=mp4]/best"
            else:
                format_spec = "best[vcodec^=avc1]/best[ext=mp4]/best"

        stage_dir = dest_dir / f".netdrop_yt_{download_id[:10]}"
        stage_dir.mkdir(parents=True, exist_ok=True)
        keep_stage = False
        route = diagnose_network_route()
        with self._lock:
            self._route_info[download_id] = dict(route)

        def _finalize_from_stage(cand_path: Path) -> Path:
            eff_cand = cand_path
            if not is_audio:
                def _emit_post_status(st: str) -> None:
                    self._emit({
                        "type": "download_progress",
                        "download_id": download_id,
                        "title": display_title,
                        "url": url,
                        "status": st,
                        "progress": 0.96 if st == "converting" else 0.99,
                        "downloaded_bytes": eff_cand.stat().st_size if eff_cand.is_file() else 0,
                        "total_bytes": eff_cand.stat().st_size if eff_cand.is_file() else 0,
                        "speed_mbps": 0.0,
                        "eta_seconds": None,
                        "can_resume": False,
                        "segments": [{
                            "id": 1,
                            "downloaded": eff_cand.stat().st_size if eff_cand.is_file() else 0,
                            "total": max(1, eff_cand.stat().st_size if eff_cand.is_file() else 1),
                            "status": "Conversion audio/vidéo…" if st == "converting" else "Optimisation MP4 (faststart)…",
                        }],
                        "saved_path": "",
                        "error": "",
                        "mode": "ytdlp",
                    })
                eff_cand = ensure_universal_mp4(eff_cand, stage_dir, emit_status=_emit_post_status)
            desired_name = custom_filename if custom_filename else eff_cand.name
            if not is_audio:
                desired_stem = Path(sanitize_filename(desired_name)).stem
                desired_name = f"{desired_stem}.mp4"
            else:
                desired_name = sanitize_filename(desired_name)
            final_dest = make_unique_path(dest_dir, desired_name)
            shutil.move(str(eff_cand), str(final_dest))
            return final_dest

        # Voie rapide : pour les vidéos avec ffmpeg, extraire les flux HTTPS directs (avc1 + mp4a)
        # et les télécharger en multi-connexions adaptatif (4 à 8 segments, repli 4 -> 2 -> 1 sur 403)
        if not is_audio and ffmpeg_path and is_youtube_url(url):
            try:
                fast_cand = self._try_fast_youtube_direct_download(
                    download_id=download_id,
                    url=url,
                    quality=quality,
                    stage_dir=stage_dir,
                    display_title=display_title,
                    custom_filename=custom_filename,
                    cookies_mode=cookies_mode,
                    cookies_file=cookies_file,
                    ffmpeg_path=ffmpeg_path,
                    route=route,
                    cancel_ev=cancel_ev,
                    pause_ev=pause_flag,
                    limiter=rate_lim,
                )
                if fast_cand is not None and fast_cand.is_file():
                    res_path = _finalize_from_stage(fast_cand)
                    shutil.rmtree(stage_dir, ignore_errors=True)
                    return res_path
            except (_DownloadCancelled, _DownloadPaused) as ctrl:
                if isinstance(ctrl, _DownloadPaused):
                    keep_stage = True
                else:
                    shutil.rmtree(stage_dir, ignore_errors=True)
                raise
            except Exception as fast_exc:
                logger.info("Voie rapide multi-connexions ignorée, bascule yt-dlp : %s", fast_exc)

        # Si une page embed non-YouTube expose un flux HLS (.m3u8), basculer sur le moteur 6–8 threads natif
        if not is_audio and ffmpeg_path and not is_youtube_url(url) and not is_hls_url(url):
            try:
                embed_info = _extract_ytdlp_info(
                    url,
                    cookies_mode=cookies_mode,
                    cookies_file=cookies_file,
                    http_headers=clean_headers or None,
                )
                fmts = [f for f in (embed_info.get("formats") or []) if isinstance(f, dict)]
                hls_fmts = [
                    f for f in fmts
                    if str(f.get("protocol") or "") in ("m3u8", "m3u8_native")
                    and f.get("url")
                    and is_hls_url(str(f.get("url")))
                ]
                if hls_fmts:
                    hls_fmts.sort(
                        key=lambda x: (int(x.get("height") or 0), float(x.get("tbr") or 0.0)),
                        reverse=True,
                    )
                    chosen_hls = hls_fmts[0]
                    merged_hdrs = dict(clean_headers)
                    merged_hdrs.update(_sanitize_http_headers(chosen_hls.get("http_headers")))
                    if "Referer" not in merged_hdrs:
                        merged_hdrs["Referer"] = url
                    hls_title = custom_filename or str(embed_info.get("title") or display_title)
                    logger.info(
                        "Page embed convertie vers HLS multi-connexions : %s (Referer=%s)",
                        chosen_hls.get("url"),
                        merged_hdrs.get("Referer"),
                    )
                    res_hls = self._download_hls_multi(
                        download_id=download_id,
                        url=str(chosen_hls["url"]),
                        quality=quality,
                        dest_dir=dest_dir,
                        display_title=hls_title,
                        custom_filename=custom_filename,
                        http_headers=merged_hdrs,
                        cancel_ev=cancel_ev,
                        pause_ev=pause_flag,
                        limiter=rate_lim,
                    )
                    shutil.rmtree(stage_dir, ignore_errors=True)
                    return res_hls
            except (_DownloadCancelled, _DownloadPaused):
                shutil.rmtree(stage_dir, ignore_errors=True)
                raise
            except Exception as hls_probe_exc:
                logger.debug("Détection HLS depuis embed ignorée : %s", hls_probe_exc)

        ext_bin = find_external_ytdlp()
        if ext_bin is not None:
            try:
                cand = self._download_with_external_ytdlp(
                    ext_bin=ext_bin,
                    download_id=download_id,
                    url=url,
                    format_spec=format_spec,
                    is_audio=is_audio,
                    ffmpeg_path=ffmpeg_path,
                    dest_dir=stage_dir,
                    display_title=display_title,
                    cancel_ev=cancel_ev,
                    custom_filename=custom_filename,
                    cookies_mode=cookies_mode,
                    cookies_file=cookies_file,
                    pause_ev=pause_flag,
                    limiter=rate_lim,
                    http_headers=clean_headers,
                )
                return _finalize_from_stage(cand)
            except _DownloadPaused:
                keep_stage = True
                raise
            finally:
                if not keep_stage:
                    shutil.rmtree(stage_dir, ignore_errors=True)

        import yt_dlp

        def _build_outtmpl() -> str:
            if custom_filename:
                stem = Path(sanitize_filename(custom_filename)).stem
                return str(stage_dir / f"{stem}.%(ext)s")
            return str(stage_dir / "%(title).140B.%(ext)s")

        def _run_attempt(
            player_clients: Optional[list[str]],
            fmt_override: Optional[str] = None,
            cookies_profile: Optional[str] = None,
            clear_cache: bool = False,
        ) -> Path:
            eff_format = fmt_override if fmt_override is not None else format_spec
            last_emit = 0.0
            last_downloaded = 0
            attempt_started_at = time.monotonic()
            captured_files: list[Path] = []
            partial_files: set[Path] = set()
            current_title = display_title

            def _make_ytdlp_segments(downloaded: int, total: int, d: dict[str, Any]) -> list[dict[str, Any]]:
                frag_idx = int(d.get("fragment_index") or 0)
                frag_cnt = int(d.get("fragment_count") or 0)
                if frag_cnt > 0:
                    num = min(HLS_DEFAULT_CONNECTIONS, frag_cnt)
                    per_slot = max(1, (total or downloaded or 1) // num)
                    segs = []
                    for i in range(num):
                        slot_frac = max(0.0, min(1.0, (frag_idx / frag_cnt) * num - i))
                        slot_done = int(per_slot * slot_frac)
                        st = "Terminé" if slot_frac >= 1.0 else ("Réception des données…" if slot_frac > 0 else "En attente…")
                        segs.append({"id": i + 1, "downloaded": slot_done, "total": per_slot, "status": st})
                    return segs
                eff_total = max(1, total or downloaded or 1)
                return [{
                    "id": 1,
                    "downloaded": downloaded,
                    "total": eff_total,
                    "status": "Terminé" if (total > 0 and downloaded >= total) else "Réception des données…",
                }]

            def _progress_hook(d: dict[str, Any]) -> None:
                nonlocal last_emit, last_downloaded, current_title
                if cancel_ev.is_set():
                    raise _DownloadCancelled()
                if pause_flag.is_set():
                    raise _DownloadPaused()

                status = d.get("status")
                fname = d.get("filename")
                if fname:
                    p = Path(str(fname))
                    if status == "downloading":
                        partial_files.add(p)
                    elif status == "finished":
                        captured_files.append(p)
                info_dict = d.get("info_dict")
                if isinstance(info_dict, dict) and info_dict.get("title"):
                    current_title = custom_filename or str(info_dict["title"])

                if status == "downloading":
                    downloaded = int(d.get("downloaded_bytes") or 0)
                    delta = max(0, downloaded - last_downloaded)
                    last_downloaded = downloaded
                    if delta > 0:
                        rate_lim.throttle(delta, cancel_ev, pause_flag)
                    now = time.monotonic()
                    if last_emit > 0.0 and (now - last_emit) < PROGRESS_EMIT_INTERVAL:
                        return
                    last_emit = now
                    total = int(d.get("total_bytes") or d.get("total_bytes_estimate") or 0)
                    frag_idx = int(d.get("fragment_index") or 0)
                    frag_cnt = int(d.get("fragment_count") or 0)
                    if frag_cnt > 0 and frag_idx >= 1 and downloaded > 0:
                        total = max(downloaded, int(round((downloaded / frag_idx) * frag_cnt)))
                    speed_bps = float(d.get("speed") or 0.0)
                    if speed_bps <= 0.0 and downloaded > 0:
                        speed_bps = downloaded / max(0.05, now - attempt_started_at)
                    eta_raw = d.get("eta")
                    if eta_raw is not None:
                        eta_val: Optional[float] = float(eta_raw)
                    elif total > downloaded and speed_bps > 1.0:
                        eta_val = (total - downloaded) / speed_bps
                    else:
                        eta_val = None
                    if total > 0:
                        frac = downloaded / total
                    elif frag_cnt > 0:
                        frac = frag_idx / frag_cnt
                    else:
                        frac = 0.0
                    self._emit({
                        "type": "download_progress",
                        "download_id": download_id,
                        "title": current_title,
                        "url": url,
                        "status": "downloading",
                        "progress": max(0.0, min(1.0, frac)),
                        "downloaded_bytes": downloaded,
                        "total_bytes": total,
                        "speed_mbps": speed_bps / (1024 * 1024),
                        "eta_seconds": eta_val,
                        "can_resume": True,
                        "segments": _make_ytdlp_segments(downloaded, total, d),
                        "saved_path": "",
                        "error": "",
                        "mode": "ytdlp",
                    })
                elif status == "finished":
                    last_emit = time.monotonic()
                    total = int(d.get("total_bytes") or d.get("downloaded_bytes") or 0)
                    self._emit({
                        "type": "download_progress",
                        "download_id": download_id,
                        "title": current_title,
                        "url": url,
                        "status": "merging",
                        "progress": 0.99,
                        "downloaded_bytes": total,
                        "total_bytes": total,
                        "speed_mbps": (total / (1024.0 * 1024.0)) / max(0.05, last_emit - attempt_started_at) if total > 0 else 0.0,
                        "eta_seconds": 0.0,
                        "can_resume": True,
                        "segments": _make_ytdlp_segments(total, total, d),
                        "saved_path": "",
                        "error": "",
                        "mode": "ytdlp",
                    })

            def _postprocessor_hook(d: dict[str, Any]) -> None:
                if cancel_ev.is_set():
                    raise _DownloadCancelled()
                if d.get("status") == "finished":
                    info_dict = d.get("info_dict")
                    if isinstance(info_dict, dict):
                        fp = info_dict.get("filepath") or info_dict.get("_filename")
                        if fp:
                            captured_files.append(Path(str(fp)))

            ydl_opts: dict[str, Any] = {
                "format": eff_format,
                "format_sort": ["vcodec:h264", "proto:https", "ext:mp4:m4a", "acodec:m4a"],
                "outtmpl": _build_outtmpl(),
                "noplaylist": True,
                "quiet": True,
                "no_warnings": True,
                "nocolor": True,
                "continuedl": not clear_cache,
                "concurrent_fragment_downloads": (
                    int(max_workers_override)
                    if (max_workers_override is not None and max_workers_override >= 1)
                    else (1 if is_youtube_url(url) else HLS_DEFAULT_CONNECTIONS)
                ),
                "http_chunk_size": YTDLP_HTTP_CHUNK_SIZE,
                "buffersize": DISK_WRITE_BUFFER_SIZE,
                "source_address": route.get("source_address", "0.0.0.0"),
                "socket_timeout": 30,
                "retries": 10,
                "fragment_retries": 10,
                "file_access_retries": 5,
                "geo_bypass": True,
                "nocheckcertificate": False,
                "progress_hooks": [_progress_hook],
                "postprocessor_hooks": [_postprocessor_hook],
            }
            if clear_cache:
                _clear_ytdlp_cache()
                _cleanup_stage_partials(stage_dir)
            cur_rate = rate_lim.get_rate()
            if cur_rate > 0:
                ydl_opts["ratelimit"] = cur_rate
            _apply_js_runtime_to_ydl_opts(ydl_opts)
            _apply_http_headers_to_ydl_opts(ydl_opts, clean_headers)
            _apply_cookies_to_ydl_opts(
                ydl_opts,
                cookies_mode,
                cookies_file,
                player_clients=player_clients,
                cookies_profile=cookies_profile,
            )
            if ffmpeg_path:
                ydl_opts["ffmpeg_location"] = str(Path(ffmpeg_path).parent)
            if is_audio:
                ydl_opts["postprocessors"] = [{
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": "320",
                }]
            elif ffmpeg_path:
                ydl_opts["merge_output_format"] = "mp4"

            before_mtimes = {
                p: p.stat().st_mtime_ns for p in stage_dir.iterdir() if p.is_file()
            }
            try:
                with _suppress_windows_console_popups():
                    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                        try:
                            info = ydl.extract_info(url, download=True)
                        except Exception as ydl_exc:
                            if is_http_403_error(str(ydl_exc)) or is_drm_protected_error(str(ydl_exc)):
                                _clear_ytdlp_cache(ydl)
                            raise
                        if cancel_ev.is_set():
                            raise _DownloadCancelled()
                        if pause_flag.is_set():
                            raise _DownloadPaused()
                        final_candidate = self._resolve_ytdlp_final_path(
                            info, captured_files, stage_dir, set(before_mtimes.keys()), before_mtimes=before_mtimes
                        )
            except _DownloadCancelled:
                self._cleanup_ytdlp_partials(partial_files)
                raise
            except _DownloadPaused:
                # Conserver les fichiers .part pour permettre la reprise ultérieure
                raise

            if final_candidate is None or not final_candidate.is_file():
                raise RuntimeError("Impossible de localiser le fichier final téléchargé.")
            return final_candidate

        profiles: list[Optional[list[str]]] = (
            list(YOUTUBE_PLAYER_CLIENT_PROFILES) if is_youtube_url(url) else [None]
        )
        last_exc: Optional[Exception] = None
        next_clear_cache = False
        try:
            for idx, profile in enumerate(profiles):
                try:
                    return _finalize_from_stage(_run_attempt(player_clients=profile, clear_cache=next_clear_cache))
                except _DownloadPaused:
                    keep_stage = True
                    raise
                except _DownloadCancelled:
                    raise
                except Exception as exc:
                    last_exc = exc
                    if is_http_403_error(str(exc)) or is_drm_protected_error(str(exc)):
                        _clear_ytdlp_cache()
                        _cleanup_stage_partials(stage_dir)
                        next_clear_cache = True
                        if idx + 1 < len(profiles):
                            reason = "HTTP 403" if is_http_403_error(str(exc)) else "DRM protected"
                            logger.warning(
                                "%s détecté sur %s — cache vidé et .part nettoyés, relance sur %s",
                                reason,
                                profile,
                                profiles[idx + 1],
                            )
                            continue
                    eff_ck_mode = (cookies_mode or "none").strip().lower()
                    if eff_ck_mode in ("chrome", "edge", "brave") and is_cookie_db_locked_error(str(exc)):
                        tmp_profile = _try_copy_chromium_cookies_profile(eff_ck_mode)
                        if tmp_profile is not None:
                            try:
                                return _finalize_from_stage(_run_attempt(
                                    player_clients=profile,
                                    cookies_profile=str(tmp_profile),
                                    clear_cache=next_clear_cache,
                                ))
                            except _DownloadPaused:
                                keep_stage = True
                                raise
                            except _DownloadCancelled:
                                raise
                            except Exception as cp_exc:
                                last_exc = cp_exc
                            finally:
                                shutil.rmtree(tmp_profile, ignore_errors=True)
                    if is_format_unavailable_error(str(exc)) and format_spec != "best":
                        logger.info("Format indisponible (%s), repli automatique sur format='best'...", format_spec)
                        try:
                            return _finalize_from_stage(_run_attempt(
                                player_clients=profile,
                                fmt_override="best",
                                clear_cache=next_clear_cache,
                            ))
                        except _DownloadPaused:
                            keep_stage = True
                            raise
                        except _DownloadCancelled:
                            raise
                        except Exception as best_exc:
                            last_exc = best_exc
                            if is_http_403_error(str(best_exc)) or is_drm_protected_error(str(best_exc)):
                                _clear_ytdlp_cache()
                                _cleanup_stage_partials(stage_dir)
                                next_clear_cache = True
                            if idx + 1 < len(profiles) and is_youtube_retryable_error(str(best_exc)):
                                continue
                            raise best_exc
                    if idx + 1 < len(profiles) and is_youtube_retryable_error(str(exc)):
                        logger.info(
                            "YouTube fallback téléchargement (%s -> %s) suite à : %s",
                            profile,
                            profiles[idx + 1],
                            exc,
                        )
                        continue
                    raise
            raise last_exc or RuntimeError("Échec du téléchargement YouTube.")
        except _DownloadPaused:
            keep_stage = True
            raise
        finally:
            if not keep_stage:
                shutil.rmtree(stage_dir, ignore_errors=True)

    def _download_with_external_ytdlp(
        self,
        ext_bin: Path,
        download_id: str,
        url: str,
        format_spec: str,
        is_audio: bool,
        ffmpeg_path: Optional[str],
        dest_dir: Path,
        display_title: str,
        cancel_ev: threading.Event,
        custom_filename: str = "",
        cookies_mode: str = "none",
        cookies_file: str = "",
        pause_ev: Optional[threading.Event] = None,
        limiter: Optional[_SharedRateLimiter] = None,
        http_headers: Optional[dict[str, Any]] = None,
    ) -> Path:
        pause_flag = pause_ev or threading.Event()
        rate_lim = limiter or _SharedRateLimiter(0)
        clean_headers = _sanitize_http_headers(http_headers)

        if custom_filename:
            stem = Path(sanitize_filename(custom_filename)).stem
            outtmpl = str(dest_dir / f"{stem}.%(ext)s")
        else:
            outtmpl = str(dest_dir / "%(title).140B.%(ext)s")

        def _run_cli(
            player_clients: Optional[list[str]],
            fmt_override: Optional[str] = None,
            cookies_profile: Optional[str] = None,
            clear_cache: bool = False,
        ) -> Path:
            eff_format = fmt_override if fmt_override is not None else format_spec
            cmd: list[str] = [
                str(ext_bin),
                "--progress",
                "--newline",
                "--no-color",
                "--no-playlist",
                "--no-warnings",
                "--retries", "10",
                "--fragment-retries", "10",
                "--file-access-retries", "5",
                "--concurrent-fragments", "1" if is_youtube_url(url) else str(HLS_DEFAULT_CONNECTIONS),
                "--geo-bypass",
                "--socket-timeout", "30",
                "--progress-template",
                "download:NETDROP_PROG:%(progress.downloaded_bytes)s|%(progress.total_bytes)s|%(progress.total_bytes_estimate)s|%(progress.speed)s|%(progress.eta)s|%(progress.fragment_index)s|%(progress.fragment_count)s",
                "-S", "vcodec:h264,proto:https,ext:mp4:m4a,acodec:m4a",
                "--http-chunk-size", str(YTDLP_HTTP_CHUNK_SIZE),
                "--buffer-size", str(DISK_WRITE_BUFFER_SIZE),
                "--force-ipv4",
                "-f", eff_format,
                "-o", outtmpl,
                "--print", "after_move:NETDROP_FILE:%(filepath)s",
            ]
            if clear_cache:
                cmd.append("--rm-cache-dir")
                _cleanup_stage_partials(dest_dir)
            else:
                cmd.append("--continue")
            cur_rate = rate_lim.get_rate()
            if cur_rate > 0:
                cmd.extend(["--limit-rate", str(cur_rate)])
            _apply_js_runtime_to_cli_cmd(cmd)
            _apply_http_headers_to_cli_cmd(cmd, clean_headers)
            _apply_cookies_to_cli_cmd(
                cmd,
                cookies_mode,
                cookies_file,
                player_clients=player_clients,
                cookies_profile=cookies_profile,
            )
            if ffmpeg_path:
                cmd.extend(["--ffmpeg-location", str(Path(ffmpeg_path).parent)])
            if is_audio:
                cmd.extend(["-x", "--audio-format", "mp3", "--audio-quality", "320K"])
            elif ffmpeg_path:
                cmd.extend(["--merge-output-format", "mp4"])
            cmd.append(url)

            before_files = {p for p in dest_dir.iterdir() if p.is_file()}
            cli_started_at = time.monotonic()
            proc_env = dict(os.environ)
            proc_env["PYTHONUNBUFFERED"] = "1"
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=proc_env,
                **_win_subprocess_kwargs(),
            )
            last_emit = 0.0
            final_file_str = ""
            last_err_line = ""
            assert proc.stdout is not None
            try:
                for raw_line in proc.stdout:
                    if cancel_ev.is_set() or pause_flag.is_set():
                        proc.terminate()
                        try:
                            proc.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                        if cancel_ev.is_set():
                            raise _DownloadCancelled()
                        raise _DownloadPaused()

                    line = _ANSI_RE.sub("", raw_line).strip()
                    if not line:
                        continue
                    if line.startswith("NETDROP_FILE:"):
                        final_file_str = line.split("NETDROP_FILE:", 1)[1].strip()
                        continue
                    if line.startswith("ERROR:"):
                        last_err_line = line[6:].strip()
                        continue

                    if line.startswith("NETDROP_PROG:"):
                        now = time.monotonic()
                        if last_emit > 0.0 and (now - last_emit) < PROGRESS_EMIT_INTERVAL:
                            continue
                        parts = line.split("NETDROP_PROG:", 1)[1].split("|")
                        if len(parts) >= 7:
                            def _to_float(v: str) -> float:
                                try:
                                    return float(v) if v not in ("", "NA", "None") else 0.0
                                except ValueError:
                                    return 0.0
                            dl_b = int(_to_float(parts[0]))
                            tot_b = int(_to_float(parts[1]) or _to_float(parts[2]))
                            spd_bps = _to_float(parts[3])
                            if spd_bps <= 0.0 and dl_b > 0:
                                spd_bps = dl_b / max(0.05, now - cli_started_at)
                            eta_raw = _to_float(parts[4])
                            eta_val: Optional[float] = eta_raw if eta_raw > 0 else ((tot_b - dl_b) / spd_bps if (tot_b > dl_b and spd_bps > 1.0) else None)
                            frag_idx = int(_to_float(parts[5]))
                            frag_cnt = int(_to_float(parts[6]))
                            frac = (dl_b / tot_b) if tot_b > 0 else ((frag_idx / frag_cnt) if frag_cnt > 0 else 0.0)
                            last_emit = now
                            self._emit({
                                "type": "download_progress",
                                "download_id": download_id,
                                "title": display_title,
                                "url": url,
                                "status": "downloading",
                                "progress": max(0.0, min(1.0, frac)),
                                "downloaded_bytes": dl_b,
                                "total_bytes": tot_b,
                                "speed_mbps": spd_bps / (1024 * 1024),
                                "eta_seconds": eta_val,
                                "can_resume": True,
                                "segments": [{
                                    "id": 1,
                                    "downloaded": dl_b,
                                    "total": max(1, tot_b or dl_b),
                                    "status": "Réception des données…",
                                }],
                                "saved_path": "",
                                "error": "",
                                "mode": "ytdlp",
                            })
                        continue

                    if "[Merger]" in line or "[ExtractAudio]" in line:
                        self._emit({
                            "type": "download_progress",
                            "download_id": download_id,
                            "title": display_title,
                            "url": url,
                            "status": "merging",
                            "progress": 0.99,
                            "downloaded_bytes": 0,
                            "total_bytes": 0,
                            "speed_mbps": 0.0,
                            "eta_seconds": 0.0,
                            "can_resume": True,
                            "segments": [],
                            "saved_path": "",
                            "error": "",
                            "mode": "ytdlp",
                        })
                        continue

                    m = _YTDLP_PROGRESS_RE.search(line)
                    if m:
                        now = time.monotonic()
                        if now - last_emit < PROGRESS_EMIT_INTERVAL:
                            continue
                        last_emit = now
                        pct = float(m.group("pct"))
                        total = _parse_size_str(m.group("total"))
                        downloaded = int(total * (pct / 100.0)) if total > 0 else 0
                        speed_bps = _parse_size_str((m.group("speed") or "").replace("/s", ""))
                        eta = _parse_eta_str(m.group("eta") or "")
                        self._emit({
                            "type": "download_progress",
                            "download_id": download_id,
                            "title": display_title,
                            "url": url,
                            "status": "downloading",
                            "progress": max(0.0, min(1.0, pct / 100.0)),
                            "downloaded_bytes": downloaded,
                            "total_bytes": total,
                            "speed_mbps": speed_bps / (1024 * 1024),
                            "eta_seconds": eta,
                            "can_resume": True,
                            "segments": [{
                                "id": 1,
                                "downloaded": downloaded,
                                "total": max(1, total),
                                "status": "Réception des données…",
                            }],
                            "saved_path": "",
                            "error": "",
                            "mode": "ytdlp",
                        })

                rc = proc.wait()
                if cancel_ev.is_set():
                    raise _DownloadCancelled()
                if pause_flag.is_set():
                    raise _DownloadPaused()
                if rc != 0:
                    if last_err_line:
                        logger.error("yt-dlp CLI terminé avec code %s : %s", rc, last_err_line)
                    raise RuntimeError(f"Impossible de télécharger cette vidéo (code {rc}).")
            finally:
                if proc.poll() is None:
                    try:
                        proc.kill()
                    except Exception:
                        pass

            if final_file_str:
                p = Path(final_file_str)
                if p.is_file():
                    return p

            new_files = [
                p for p in dest_dir.iterdir()
                if p.is_file() and p not in before_files and not p.name.endswith((".part", ".ytdl"))
            ]
            if new_files:
                return max(new_files, key=lambda x: x.stat().st_mtime)
            raise RuntimeError("Impossible de localiser le fichier final téléchargé.")

        profiles: list[Optional[list[str]]] = (
            list(YOUTUBE_PLAYER_CLIENT_PROFILES) if is_youtube_url(url) else [None]
        )
        last_exc: Optional[Exception] = None
        next_clear_cache = False
        for idx, profile in enumerate(profiles):
            try:
                return _run_cli(player_clients=profile, clear_cache=next_clear_cache)
            except (_DownloadCancelled, _DownloadPaused):
                raise
            except Exception as exc:
                last_exc = exc
                if is_http_403_error(str(exc)) or is_drm_protected_error(str(exc)):
                    _clear_ytdlp_cache()
                    _cleanup_stage_partials(dest_dir)
                    next_clear_cache = True
                    if idx + 1 < len(profiles):
                        reason = "HTTP 403" if is_http_403_error(str(exc)) else "DRM protected"
                        logger.warning(
                            "%s CLI détecté sur %s — cache vidé et .part nettoyés, relance sur %s",
                            reason,
                            profile,
                            profiles[idx + 1],
                        )
                        continue
                eff_ck_mode = (cookies_mode or "none").strip().lower()
                if eff_ck_mode in ("chrome", "edge", "brave") and is_cookie_db_locked_error(str(exc)):
                    tmp_profile = _try_copy_chromium_cookies_profile(eff_ck_mode)
                    if tmp_profile is not None:
                        try:
                            return _run_cli(
                                player_clients=profile,
                                cookies_profile=str(tmp_profile),
                                clear_cache=next_clear_cache,
                            )
                        except (_DownloadCancelled, _DownloadPaused):
                            raise
                        except Exception as cp_exc:
                            last_exc = cp_exc
                        finally:
                            shutil.rmtree(tmp_profile, ignore_errors=True)
                if is_format_unavailable_error(str(exc)) and format_spec != "best":
                    try:
                        return _run_cli(player_clients=profile, fmt_override="best", clear_cache=next_clear_cache)
                    except (_DownloadCancelled, _DownloadPaused):
                        raise
                    except Exception as best_exc:
                        last_exc = best_exc
                        if is_http_403_error(str(best_exc)) or is_drm_protected_error(str(best_exc)):
                            _clear_ytdlp_cache()
                            _cleanup_stage_partials(dest_dir)
                            next_clear_cache = True
                        if idx + 1 < len(profiles) and is_youtube_retryable_error(str(best_exc)):
                            continue
                        raise best_exc
                if idx + 1 < len(profiles) and is_youtube_retryable_error(str(exc)):
                    continue
                raise
        raise last_exc or RuntimeError("Échec du téléchargement YouTube.")

    def _resolve_ytdlp_final_path(
        self,
        info: Any,
        captured_files: list[Path],
        dest_dir: Path,
        before_files: set[Path],
        before_mtimes: Optional[dict[Path, int]] = None,
    ) -> Optional[Path]:
        def _valid(cand: Optional[Path]) -> Optional[Path]:
            if cand is not None and cand.is_file() and cand.stat().st_size > 0 and not cand.name.endswith((".part", ".ytdl")):
                return cand
            return None

        for cand in reversed(captured_files):
            ok = _valid(cand)
            if ok is not None:
                return ok
            ok_mp4 = _valid(cand.with_suffix(".mp4"))
            if ok_mp4 is not None:
                return ok_mp4

        if isinstance(info, dict):
            req_dl = info.get("requested_downloads") or []
            if req_dl and isinstance(req_dl[0], dict):
                fp = req_dl[0].get("filepath")
                if fp:
                    p = Path(str(fp))
                    ok = _valid(p) or _valid(p.with_suffix(".mp4"))
                    if ok is not None:
                        return ok
            for key in ("filepath", "_filename"):
                fp = info.get(key)
                if fp:
                    p = Path(str(fp))
                    ok = _valid(p) or _valid(p.with_suffix(".mp4"))
                    if ok is not None:
                        return ok

        if before_mtimes is not None:
            changed = [
                p for p in dest_dir.iterdir()
                if p.is_file()
                and p.stat().st_size > 0
                and not p.name.endswith((".part", ".ytdl"))
                and (p not in before_mtimes or p.stat().st_mtime_ns != before_mtimes[p])
            ]
            if changed:
                return max(changed, key=lambda x: x.stat().st_mtime_ns)

        new_files = [
            p for p in dest_dir.iterdir()
            if p.is_file() and p.stat().st_size > 0 and p not in before_files and not p.name.endswith((".part", ".ytdl"))
        ]
        if new_files:
            return max(new_files, key=lambda x: x.stat().st_mtime_ns)

        any_valid = [
            p for p in dest_dir.iterdir()
            if p.is_file() and p.stat().st_size > 0 and not p.name.endswith((".part", ".ytdl"))
        ]
        if any_valid:
            return max(any_valid, key=lambda x: x.stat().st_mtime_ns)
        return None

    def _cleanup_ytdlp_partials(self, partial_files: set[Path]) -> None:
        for p in partial_files:
            for cand in (p, Path(str(p) + ".part"), Path(str(p) + ".ytdl")):
                try:
                    if cand.is_file():
                        cand.unlink()
                except OSError:
                    pass

    # ------------------------------------------------------------------
    # Téléchargement HTTP direct multi-connexions avec reprise (.part)
    # ------------------------------------------------------------------

    def _download_direct_http(
        self,
        download_id: str,
        url: str,
        dest_dir: Path,
        display_title: str,
        direct_info: Optional[dict[str, Any]],
        cancel_ev: threading.Event,
        custom_filename: str = "",
        pause_ev: Optional[threading.Event] = None,
        limiter: Optional[_SharedRateLimiter] = None,
        max_workers_override: Optional[int] = None,
        http_headers: Optional[dict[str, Any]] = None,
        auto_scale_eval_seconds: Optional[float] = None,
        auto_scale_slow_bps: Optional[float] = None,
    ) -> Path:
        pause_flag = pause_ev or threading.Event()
        rate_lim = limiter or _SharedRateLimiter(0)
        req_hdrs = _build_request_headers(http_headers)
        req_hdrs["Accept-Encoding"] = "identity"
        probe = dict(direct_info) if (direct_info and direct_info.get("ok")) else _probe_direct_url(url, headers=http_headers)
        if not probe.get("ok"):
            raise RuntimeError(str(probe.get("error") or "Serveur distant inaccessible."))

        eff_url = str(probe.get("url") or url)
        filename = sanitize_filename(custom_filename) if custom_filename else str(probe.get("filename") or display_title or "telechargement.bin")
        total_bytes = int(probe.get("total_bytes") or 0)
        supports_range = bool(probe.get("supports_range"))

        # Ne jamais se fier aveuglément à can_resume=False remonté par WebView2 DownloadStarting
        if (
            direct_info
            and direct_info.get("ok")
            and not bool(probe.get("range_probed", True))
            and (total_bytes == 0 or total_bytes >= MULTI_CONN_THRESHOLD_BYTES)
        ):
            try:
                reprobe = _probe_direct_url(eff_url, timeout=8, headers=http_headers)
                if reprobe.get("ok"):
                    supports_range = bool(reprobe.get("supports_range"))
                    re_total = int(reprobe.get("total_bytes") or 0)
                    if re_total > 0:
                        total_bytes = re_total
                    re_url = str(reprobe.get("url") or "")
                    if re_url:
                        eff_url = re_url
                    probe["range_probed"] = True
                    probe["supports_range"] = supports_range
                    probe["total_bytes"] = total_bytes
                    if reprobe.get("content_type"):
                        probe["content_type"] = str(reprobe["content_type"])
            except Exception as exc:
                logger.debug("Re-sondage Range ignoré sur %s: %s", eff_url, exc)

        if total_bytes > 0:
            ok_space, _free_b, space_msg = check_disk_space(dest_dir, total_bytes)
            if not ok_space:
                raise RuntimeError(space_msg)

        # Réutiliser exactement le même chemin final lors d'une reprise (pause -> reprendre)
        dest_dir.mkdir(parents=True, exist_ok=True)
        with self._lock:
            spec = self._specs.get(download_id)
            prev_final = str((spec or {}).get("resolved_final_path") or "")
        if prev_final:
            final_path = Path(prev_final)
        else:
            final_path = make_unique_path(dest_dir, filename)
            with self._lock:
                if download_id in self._specs:
                    self._specs[download_id]["resolved_final_path"] = str(final_path)

        filename = final_path.name
        ndpart_path = final_path.with_name(final_path.name + ".ndpart")
        meta_path = final_path.with_name(final_path.name + ".ndpart.json")

        def _cleanup_partial() -> None:
            for p in (ndpart_path, meta_path):
                try:
                    if p.is_file():
                        p.unlink()
                except OSError:
                    pass

        is_auto_mode = False
        if max_workers_override is not None:
            if int(max_workers_override) <= 1:
                return self._download_single_stream(
                    download_id=download_id,
                    url=eff_url,
                    final_path=final_path,
                    resume_dir=dest_dir,
                    title=filename,
                    total_bytes=total_bytes,
                    cancel_ev=cancel_ev,
                    pause_ev=pause_flag,
                    limiter=rate_lim,
                    http_headers=http_headers,
                )
            target_workers = max(2, min(MAX_CONNECTIONS, int(max_workers_override)))
            pool_cap = target_workers
        else:
            is_auto_mode = (self.get_direct_connections_mode() == "auto")
            target_workers = AUTO_START_CONNECTIONS if is_auto_mode else self.get_direct_connections()
            pool_cap = AUTO_SCALE_MAX_CONNECTIONS if is_auto_mode else target_workers

        if not supports_range or total_bytes < MULTI_CONN_THRESHOLD_BYTES:
            return self._download_single_stream(
                download_id=download_id,
                url=eff_url,
                final_path=final_path,
                resume_dir=dest_dir,
                title=filename,
                total_bytes=total_bytes,
                cancel_ev=cancel_ev,
                pause_ev=pause_flag,
                limiter=rate_lim,
                http_headers=http_headers,
            )

        num_workers = min(target_workers, max(2, total_bytes // (256 * 1024)))
        seg_size = total_bytes // num_workers
        seg_list: list[dict[str, Any]] = []
        for idx in range(num_workers):
            start = idx * seg_size
            end = (total_bytes - 1) if idx == num_workers - 1 else (start + seg_size - 1)
            seg_list.append({
                "id": idx + 1,
                "start": start,
                "end": end,
                "done": 0,
                "status": "Connexion…",
                "state": "pending",
            })
        next_seg_id = len(seg_list) + 1
        resumed_ok = False

        if ndpart_path.is_file() and meta_path.is_file():
            try:
                old_meta = json.loads(meta_path.read_text(encoding="utf-8"))
                saved_segs = old_meta.get("segments") or []
                if (
                    old_meta.get("mode") == "multi"
                    and int(old_meta.get("total_bytes") or -1) == total_bytes
                    and saved_segs
                    and ndpart_path.stat().st_size == total_bytes
                ):
                    sorted_saved = sorted(
                        saved_segs,
                        key=lambda s: int(s.get("start") or 0),
                    )
                    # Vérifier que les segments couvrent exactement [0, total_bytes - 1] sans trou ni chevauchement
                    contiguous = int(sorted_saved[0].get("start", -1)) == 0
                    expected_pos = 0
                    rebuilt: list[dict[str, Any]] = []
                    for r_idx, s_meta in enumerate(sorted_saved):
                        s_start = int(s_meta.get("start", -1))
                        s_end = int(s_meta.get("end", -1))
                        if s_start != expected_pos or s_end < s_start:
                            contiguous = False
                            break
                        expected_pos = s_end + 1
                        s_len = s_end - s_start + 1
                        d = max(0, min(s_len, int(s_meta.get("done") or 0)))
                        is_done = d >= s_len
                        rebuilt.append({
                            "id": int(s_meta.get("id") or (r_idx + 1)),
                            "start": s_start,
                            "end": s_end,
                            "done": d,
                            "status": "Terminé" if is_done else "En attente…",
                            "state": "done" if is_done else "pending",
                        })
                    if contiguous and expected_pos == total_bytes:
                        seg_list = rebuilt
                        next_seg_id = max((s["id"] for s in seg_list), default=0) + 1
                        resumed_ok = True
            except Exception:
                resumed_ok = False

        def _save_meta() -> None:
            try:
                ordered = sorted(seg_list, key=lambda s: s["start"])
                meta_obj = {
                    "mode": "multi",
                    "url": eff_url,
                    "referer": str(req_hdrs.get("Referer") or ""),
                    "user_agent": str(req_hdrs.get("User-Agent") or ""),
                    "cookies": str(req_hdrs.get("Cookie") or ""),
                    "total_size": total_bytes,
                    "total_bytes": total_bytes,
                    "num_workers": num_workers,
                    "filename": filename,
                    "segments": [
                        {
                            "id": s["id"],
                            "start": s["start"],
                            "end": s["end"],
                            "done": s["done"],
                        }
                        for s in ordered
                    ],
                }
                tmp_m = meta_path.with_name(meta_path.name + ".tmp")
                tmp_m.write_text(json.dumps(meta_obj), encoding="utf-8")
                os.replace(tmp_m, meta_path)
            except OSError:
                pass

        if not resumed_ok:
            # Pré-allouer .ndpart à la taille exacte (streaming direct sans copie finale ni RAM)
            with open(ndpart_path, "wb") as pre_f:
                pre_f.truncate(total_bytes)
            _save_meta()

        initial_done = sum(int(s["done"]) for s in seg_list)
        downloaded_lock = threading.Lock()
        downloaded_bytes = initial_done
        last_emit = 0.0
        last_meta_save = time.monotonic()
        started_at = time.monotonic()
        fallback_single_ev = threading.Event()
        worker_errors: list[Exception] = []
        active_worker_cap = num_workers
        active_workers = 0
        last_step_down_at = 0.0
        single_cap_429_hits = 0
        rate_limited_ever = False
        auto_eval_s = float(auto_scale_eval_seconds if auto_scale_eval_seconds is not None else AUTO_SCALE_EVAL_SECONDS)
        auto_slow_bps = float(auto_scale_slow_bps if auto_scale_slow_bps is not None else AUTO_SCALE_SLOW_SEG_BPS)
        auto_state = "initial" if is_auto_mode else "disabled"
        pre_scale_bps = 0.0
        scale_bytes_mark = initial_done
        scale_time_mark = started_at
        http_session = _build_high_latency_session(pool_size=max(HTTP_POOL_MIN_SIZE, pool_cap + 8))
        import requests as _requests_mod

        def _interruptible_sleep(secs: float) -> bool:
            end_t = time.monotonic() + secs
            while time.monotonic() < end_t:
                if cancel_ev.is_set() or pause_flag.is_set() or fallback_single_ev.is_set():
                    return False
                time.sleep(min(0.1, end_t - time.monotonic()))
            return True

        def _snapshot_segments() -> list[dict[str, Any]]:
            ordered = sorted(seg_list, key=lambda s: s["start"])
            return [
                {
                    "id": s["id"],
                    "start": s["start"],
                    "end": s["end"],
                    "downloaded": s["done"],
                    "total": max(1, s["end"] - s["start"] + 1),
                    "status": s["status"],
                }
                for s in ordered
            ]

        def _report(force: bool = False, status: str = "downloading") -> None:
            nonlocal last_emit, last_meta_save
            now = time.monotonic()
            if not force and (now - last_emit) < PROGRESS_EMIT_INTERVAL:
                return
            last_emit = now
            with downloaded_lock:
                done_now = downloaded_bytes
                seg_snap = _snapshot_segments()
                if force or (now - last_meta_save) >= 1.0:
                    last_meta_save = now
                    _save_meta()
            elapsed = max(0.001, now - started_at)
            session_bytes = max(0, done_now - initial_done)
            speed_bps = session_bytes / elapsed
            remaining = max(0, total_bytes - done_now)
            eta = (remaining / speed_bps) if speed_bps > 1.0 else None
            frac = (done_now / total_bytes) if total_bytes > 0 else 0.0
            self._emit({
                "type": "download_progress",
                "download_id": download_id,
                "title": filename,
                "url": eff_url,
                "status": status,
                "progress": max(0.0, min(1.0, frac)),
                "downloaded_bytes": done_now,
                "total_bytes": total_bytes,
                "speed_mbps": speed_bps / (1024 * 1024),
                "eta_seconds": eta,
                "can_resume": True,
                "segments": seg_snap,
                "saved_path": "",
                "error": "",
                "mode": "direct_multi",
            })

        def _claim_next_segment() -> tuple[Optional[dict[str, Any]], bool]:
            """Réclame un segment en attente ou découpe dynamiquement la seconde moitié du plus gros segment actif.

            Retourne (segment, all_done).
            """
            nonlocal active_workers, next_seg_id
            with downloaded_lock:
                if active_workers >= active_worker_cap:
                    return None, False
                # 1) Segment déjà en attente
                for s in seg_list:
                    if s["state"] == "pending":
                        s_len = s["end"] - s["start"] + 1
                        if s["done"] >= s_len:
                            s["state"] = "done"
                            s["status"] = "Terminé"
                            continue
                        s["state"] = "active"
                        s["status"] = "Connexion…"
                        active_workers += 1
                        return s, False

                # 2) Tous terminés ?
                active_candidates = [s for s in seg_list if s["state"] == "active"]
                if not active_candidates:
                    return None, True

                # 3) Découpage dynamique (work-stealing) du segment actif ayant le plus d'octets restants
                if len(seg_list) < pool_cap * 4:
                    best_seg = None
                    best_rem = 0
                    for s in active_candidates:
                        rem = (s["end"] - s["start"] + 1) - s["done"]
                        if rem > best_rem:
                            best_rem = rem
                            best_seg = s
                    min_split = DYNAMIC_SPLIT_MIN_REMAINING if (not is_auto_mode or auto_state != "scaled_up") else (512 * 1024)
                    if best_seg is not None and best_rem > min_split:
                        cur_pos = best_seg["start"] + best_seg["done"]
                        new_start = cur_pos + (best_rem // 2)
                        old_end = best_seg["end"]
                        if new_start > cur_pos and new_start <= old_end:
                            best_seg["end"] = new_start - 1
                            new_seg: dict[str, Any] = {
                                "id": next_seg_id,
                                "start": new_start,
                                "end": old_end,
                                "done": 0,
                                "status": "Connexion…",
                                "state": "active",
                            }
                            next_seg_id += 1
                            seg_list.append(new_seg)
                            active_workers += 1
                            logger.info(
                                "Découpage dynamique : segment %d divisé (nouveau segment %d : %d–%d) sur %s",
                                best_seg["id"], new_seg["id"], new_start, old_end, eff_url,
                            )
                            return new_seg, False
                return None, False

        def _handle_rate_limit(seg: dict[str, Any], code: int) -> bool:
            """Réduit progressivement la concurrence (16->8->4->2->1) sans interrompre les autres segments.

            Retourne True si le worker doit continuer la boucle (après pause), False s'il doit quitter.
            """
            nonlocal active_workers, active_worker_cap, last_step_down_at, single_cap_429_hits, rate_limited_ever, auto_state
            do_sleep = 0.0
            with downloaded_lock:
                rate_limited_ever = True
                auto_state = "done"
                seg["state"] = "pending"
                seg["status"] = "Attente (limitation serveur)…"
                active_workers = max(0, active_workers - 1)
                if active_worker_cap > 1:
                    now_m = time.monotonic()
                    if (now_m - last_step_down_at) >= 0.35:
                        active_worker_cap = max(1, active_worker_cap // 2)
                        last_step_down_at = now_m
                        logger.info(
                            "HTTP %s -> réduction connexions à %d sur %s",
                            code, active_worker_cap, eff_url,
                        )
                    if active_workers >= active_worker_cap:
                        return False
                    do_sleep = 0.55
                else:
                    single_cap_429_hits += 1
                    if single_cap_429_hits >= 4:
                        logger.info(
                            "HTTP %s persistant à 1 connexion sur %s -> bascule continue.",
                            code, eff_url,
                        )
                        fallback_single_ev.set()
                        return False
                    do_sleep = min(4.0, float(2 ** (single_cap_429_hits - 1)))
            if do_sleep > 0:
                if not _interruptible_sleep(do_sleep):
                    if cancel_ev.is_set():
                        raise _DownloadCancelled()
                    if pause_flag.is_set():
                        raise _DownloadPaused()
                    return False
            return True

        def _worker_loop() -> None:
            nonlocal downloaded_bytes, active_workers
            while True:
                if cancel_ev.is_set():
                    raise _DownloadCancelled()
                if pause_flag.is_set():
                    raise _DownloadPaused()
                if fallback_single_ev.is_set():
                    return
                with downloaded_lock:
                    if active_workers >= active_worker_cap:
                        return
                seg, all_done = _claim_next_segment()
                if all_done:
                    return
                if seg is None:
                    if not _interruptible_sleep(0.15):
                        if cancel_ev.is_set():
                            raise _DownloadCancelled()
                        if pause_flag.is_set():
                            raise _DownloadPaused()
                        return
                    continue

                rate_limited_continue = False
                released = False
                max_retries = 4
                try:
                    for attempt in range(max_retries + 1):
                        if cancel_ev.is_set():
                            raise _DownloadCancelled()
                        if pause_flag.is_set():
                            with downloaded_lock:
                                seg["status"] = "En pause"
                                seg["state"] = "pending"
                            raise _DownloadPaused()
                        if fallback_single_ev.is_set():
                            return
                        with downloaded_lock:
                            seg_start = int(seg["start"])
                            seg_end = int(seg["end"])
                            existing = int(seg["done"])
                            expected_len = seg_end - seg_start + 1
                            if existing >= expected_len:
                                seg["status"] = "Terminé"
                                seg["state"] = "done"
                                break

                        req_start = seg_start + existing
                        seg_hdrs = dict(req_hdrs)
                        seg_hdrs["Range"] = f"bytes={req_start}-{seg_end}"
                        seg_hdrs["Accept-Encoding"] = "identity"
                        try:
                            with http_session.get(eff_url, headers=seg_hdrs, stream=True, timeout=(15, 45)) as resp:
                                _tune_response_socket(resp)
                                status_code = int(getattr(resp, "status_code", 0) or 0)
                                if status_code in (429, 503):
                                    released = True
                                    rate_limited_continue = _handle_rate_limit(seg, status_code)
                                    break
                                if is_expired_link_http_status(status_code):
                                    _save_meta()
                                    raise _DownloadLinkExpired(f"HTTP {status_code}", http_status=status_code)
                                if status_code == 416 or (status_code == 200 and req_start > 0) or (status_code == 200 and num_workers > 1):
                                    logger.info(
                                        "Téléchargement multi-connexions HTTP %s sur %s -> bascule automatique 1 connexion continue.",
                                        status_code, eff_url,
                                    )
                                    fallback_single_ev.set()
                                    return
                                if status_code not in (200, 206):
                                    raise RuntimeError(f"Réponse HTTP inattendue : {status_code}")
                                resp_ct = str(resp.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
                                if resp_ct == "text/html" and final_path.suffix.lower() not in (".html", ".htm"):
                                    _save_meta()
                                    raise _DownloadLinkExpired("Réponse HTML inattendue (lien expiré)", http_status=status_code)
                                with downloaded_lock:
                                    seg["status"] = "Réception des données…"
                                last_flush_at = time.monotonic()
                                # Descripteur propre par worker : zéro verrou global pendant seek/write
                                with open(ndpart_path, "r+b", buffering=DISK_WRITE_BUFFER_SIZE) as f:
                                    try:
                                        while True:
                                            if cancel_ev.is_set():
                                                raise _DownloadCancelled()
                                            if pause_flag.is_set():
                                                with downloaded_lock:
                                                    seg["status"] = "En pause"
                                                    seg["state"] = "pending"
                                                raise _DownloadPaused()
                                            if fallback_single_ev.is_set():
                                                return
                                            with downloaded_lock:
                                                remaining_seg = (int(seg["end"]) - int(seg["start"]) + 1) - int(seg["done"])
                                            if remaining_seg <= 0:
                                                break
                                            chunk = resp.raw.read(min(HTTP_CHUNK_SIZE, remaining_seg))
                                            if not chunk:
                                                break
                                            rate_lim.throttle(len(chunk), cancel_ev, pause_flag)
                                            with downloaded_lock:
                                                allowed = max(0, (int(seg["end"]) - int(seg["start"]) + 1) - int(seg["done"]))
                                                if allowed <= 0:
                                                    break
                                                write_offset = int(seg["start"]) + int(seg["done"])
                                                write_chunk = chunk[:allowed] if len(chunk) > allowed else chunk
                                                # Réserver la plage avant de libérer le verrou -> écriture disque 100 % sans contention
                                                seg["done"] += len(write_chunk)
                                                downloaded_bytes += len(write_chunk)
                                            try:
                                                f.seek(write_offset)
                                                f.write(write_chunk)
                                            except OSError:
                                                with downloaded_lock:
                                                    seg["done"] = max(0, int(seg["done"]) - len(write_chunk))
                                                    downloaded_bytes = max(0, downloaded_bytes - len(write_chunk))
                                                raise
                                            now_fl = time.monotonic()
                                            if (now_fl - last_flush_at) >= DISK_FLUSH_INTERVAL_SECONDS:
                                                f.flush()
                                                last_flush_at = now_fl
                                            _report(force=False)
                                    finally:
                                        try:
                                            f.flush()
                                        except OSError:
                                            pass
                                with downloaded_lock:
                                    cur_expected = int(seg["end"]) - int(seg["start"]) + 1
                                    done_after = int(seg["done"])
                                if done_after >= cur_expected:
                                    with downloaded_lock:
                                        seg["status"] = "Terminé"
                                        seg["state"] = "done"
                                    break
                                raise http.client.IncompleteRead(b"", max(0, cur_expected - done_after))
                        except (_DownloadCancelled, _DownloadPaused, _DownloadLinkExpired):
                            raise
                        except (_requests_mod.RequestException, urllib.error.URLError, TimeoutError, ConnectionResetError, http.client.HTTPException, OSError):
                            if attempt >= max_retries:
                                raise
                            backoff = min(8.0, float(2 ** attempt))
                            with downloaded_lock:
                                seg["status"] = f"Reprise dans {int(backoff)}s…"
                            if not _interruptible_sleep(backoff):
                                if cancel_ev.is_set():
                                    raise _DownloadCancelled()
                                if pause_flag.is_set():
                                    raise _DownloadPaused()
                                return
                finally:
                    if not released:
                        with downloaded_lock:
                            active_workers = max(0, active_workers - 1)
                            if seg["state"] == "active":
                                cur_len = int(seg["end"]) - int(seg["start"]) + 1
                                if seg["done"] >= cur_len:
                                    seg["state"] = "done"
                                    seg["status"] = "Terminé"
                                else:
                                    seg["state"] = "pending"
                if released and not rate_limited_continue:
                    return

        _report(force=True, status="downloading")
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=pool_cap) as pool:
                pending_futs: set[concurrent.futures.Future[Any]] = {
                    pool.submit(_worker_loop) for _ in range(num_workers)
                }
                while pending_futs:
                    done_futs, pending_futs = concurrent.futures.wait(
                        pending_futs, timeout=0.15, return_when=concurrent.futures.FIRST_COMPLETED
                    )
                    for fut in done_futs:
                        try:
                            fut.result()
                        except (_DownloadCancelled, _DownloadPaused) as ctrl_exc:
                            worker_errors.append(ctrl_exc)
                        except Exception as exc:
                            worker_errors.append(exc)
                    if cancel_ev.is_set() or pause_flag.is_set() or fallback_single_ev.is_set():
                        continue
                    if is_auto_mode and pending_futs:
                        now_m = time.monotonic()
                        with downloaded_lock:
                            done_now = downloaded_bytes
                            cur_active = active_workers
                            rem_bytes = max(0, total_bytes - done_now)
                            rl_hit = rate_limited_ever
                            st_auto = auto_state
                        if st_auto == "initial" and not rl_hit and (now_m - started_at) >= auto_eval_s:
                            elapsed = max(0.001, now_m - started_at)
                            total_bps = max(0, done_now - initial_done) / elapsed
                            avg_seg_bps = total_bps / max(1, cur_active)
                            if avg_seg_bps < auto_slow_bps and rem_bytes > (2 * 1024 * 1024) and active_worker_cap < pool_cap:
                                with downloaded_lock:
                                    pre_scale_bps = total_bps
                                    scale_bytes_mark = done_now
                                    scale_time_mark = now_m
                                    active_worker_cap = pool_cap
                                    auto_state = "scaled_up"
                                    extra = max(0, pool_cap - len(pending_futs))
                                logger.info(
                                    "Auto-scaling HTTP : %.0f Ko/s/seg (< %.0f) -> montée à %d connexions sur %s",
                                    avg_seg_bps / 1024.0, auto_slow_bps / 1024.0, pool_cap, eff_url,
                                )
                                for _ in range(extra):
                                    pending_futs.add(pool.submit(_worker_loop))
                            else:
                                auto_state = "done"
                        elif st_auto == "scaled_up" and not rl_hit and (now_m - scale_time_mark) >= auto_eval_s:
                            post_elapsed = max(0.001, now_m - scale_time_mark)
                            post_bps = max(0, done_now - scale_bytes_mark) / post_elapsed
                            if post_bps < pre_scale_bps * 1.05:
                                with downloaded_lock:
                                    active_worker_cap = num_workers
                                    auto_state = "done"
                                logger.info(
                                    "Auto-scaling HTTP : gain insuffisant (%.0f vs %.0f Ko/s) -> retour à %d connexions.",
                                    post_bps / 1024.0, pre_scale_bps / 1024.0, num_workers,
                                )
                            else:
                                auto_state = "done"
                                logger.info(
                                    "Auto-scaling HTTP : gain confirmé (%.0f vs %.0f Ko/s) -> maintien à %d connexions.",
                                    post_bps / 1024.0, pre_scale_bps / 1024.0, pool_cap,
                                )
            try:
                http_session.close()
            except Exception:
                pass

            if cancel_ev.is_set():
                _cleanup_partial()
                raise _DownloadCancelled()
            if pause_flag.is_set():
                _save_meta()
                raise _DownloadPaused()
            for we in worker_errors:
                if isinstance(we, _DownloadLinkExpired):
                    _save_meta()
                    raise we
            if fallback_single_ev.is_set():
                _cleanup_partial()
                return self._download_single_stream(
                    download_id=download_id,
                    url=eff_url,
                    final_path=final_path,
                    resume_dir=dest_dir,
                    title=filename,
                    total_bytes=total_bytes,
                    cancel_ev=cancel_ev,
                    pause_ev=pause_flag,
                    limiter=rate_lim,
                    http_headers=http_headers,
                )
            if worker_errors:
                _save_meta()
                raise worker_errors[0]

            # Tous les segments sont écrits directement dans .ndpart -> renommage atomique sans copie !
            for s in seg_list:
                s_len = int(s["end"]) - int(s["start"]) + 1
                if int(s["done"]) < s_len:
                    _save_meta()
                    raise RuntimeError(f"Segment {s['id']} incomplet ({s['done']}/{s_len} o).")
            os.replace(ndpart_path, final_path)
            try:
                from security_shield import apply_mark_of_the_web
                apply_mark_of_the_web(final_path, host_url=url, referrer_url=str((http_headers or {}).get("Referer") or ""))
            except Exception:
                pass
            try:
                if meta_path.is_file():
                    meta_path.unlink()
            except OSError:
                pass
            return final_path
        except _DownloadCancelled:
            _cleanup_partial()
            raise

    def _download_single_stream(
        self,
        download_id: str,
        url: str,
        final_path: Path,
        resume_dir: Path,
        title: str,
        total_bytes: int,
        cancel_ev: threading.Event,
        pause_ev: Optional[threading.Event] = None,
        limiter: Optional[_SharedRateLimiter] = None,
        http_headers: Optional[dict[str, Any]] = None,
    ) -> Path:
        pause_flag = pause_ev or threading.Event()
        rate_lim = limiter or _SharedRateLimiter(0)
        final_path.parent.mkdir(parents=True, exist_ok=True)
        ndpart_path = final_path.with_name(final_path.name + ".ndpart")
        meta_path = final_path.with_name(final_path.name + ".ndpart.json")
        base_hdrs = _build_request_headers(http_headers)

        def _cleanup_partial() -> None:
            for p in (ndpart_path, meta_path):
                try:
                    if p.is_file():
                        p.unlink()
                except OSError:
                    pass

        downloaded = 0
        if ndpart_path.is_file() and meta_path.is_file():
            try:
                old_meta = json.loads(meta_path.read_text(encoding="utf-8"))
                if old_meta.get("mode") == "single" and old_meta.get("url") == url:
                    downloaded = ndpart_path.stat().st_size
            except Exception:
                downloaded = 0

        def _save_meta() -> None:
            try:
                tmp_m = meta_path.with_name(meta_path.name + ".tmp")
                tmp_m.write_text(
                    json.dumps({
                        "mode": "single",
                        "url": url,
                        "referer": str(base_hdrs.get("Referer") or ""),
                        "user_agent": str(base_hdrs.get("User-Agent") or ""),
                        "cookies": str(base_hdrs.get("Cookie") or ""),
                        "total_size": total_bytes,
                        "total_bytes": total_bytes,
                        "filename": title,
                        "done": downloaded,
                    }),
                    encoding="utf-8",
                )
                os.replace(tmp_m, meta_path)
            except OSError:
                pass

        def _interruptible_sleep(secs: float) -> bool:
            end_t = time.monotonic() + secs
            while time.monotonic() < end_t:
                if cancel_ev.is_set() or pause_flag.is_set():
                    return False
                time.sleep(min(0.1, end_t - time.monotonic()))
            return True

        initial_done = downloaded
        started_at = time.monotonic()
        last_emit = 0.0
        last_meta_save = time.monotonic()
        can_resume = False
        max_retries = 4

        try:
            for attempt in range(max_retries + 1):
                if cancel_ev.is_set():
                    raise _DownloadCancelled()
                if pause_flag.is_set():
                    _save_meta()
                    raise _DownloadPaused()
                hdrs = dict(base_hdrs)
                if downloaded > 0:
                    hdrs["Range"] = f"bytes={downloaded}-"
                req = urllib.request.Request(url, headers=hdrs, method="GET")
                try:
                    with urllib.request.urlopen(req, timeout=45) as resp:
                        _tune_response_socket(resp)
                        status_code = int(getattr(resp, "status", resp.getcode()) or 200)
                        resp_ct = str(resp.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
                        if resp_ct == "text/html" and final_path.suffix.lower() not in (".html", ".htm"):
                            _save_meta()
                            raise _DownloadLinkExpired("Réponse HTML inattendue (lien expiré)", http_status=status_code)
                        if status_code == 206:
                            can_resume = True
                            mode_open = "ab"
                            cr = str(resp.headers.get("Content-Range") or "")
                            if total_bytes <= 0 and "/" in cr:
                                t_str = cr.rsplit("/", 1)[-1].strip()
                                if t_str.isdigit():
                                    total_bytes = int(t_str)
                        else:
                            mode_open = "wb"
                            if downloaded > 0:
                                downloaded = 0
                                initial_done = 0
                            if total_bytes <= 0:
                                total_bytes = int(resp.headers.get("Content-Length") or 0)
                            if total_bytes > 0:
                                ok_space, _free_b, space_msg = check_disk_space(final_path.parent, total_bytes)
                                if not ok_space:
                                    raise RuntimeError(space_msg)
                            can_resume = "bytes" in str(resp.headers.get("Accept-Ranges") or "").lower()

                        _save_meta()
                        with open(ndpart_path, mode_open, buffering=DISK_WRITE_BUFFER_SIZE) as f:
                            while True:
                                if cancel_ev.is_set():
                                    raise _DownloadCancelled()
                                if pause_flag.is_set():
                                    _save_meta()
                                    raise _DownloadPaused()
                                chunk = resp.read(HTTP_CHUNK_SIZE)
                                if not chunk:
                                    break
                                rate_lim.throttle(len(chunk), cancel_ev, pause_flag)
                                f.write(chunk)
                                downloaded += len(chunk)
                                now = time.monotonic()
                                if (now - last_meta_save) >= 1.0:
                                    last_meta_save = now
                                    _save_meta()
                                if (now - last_emit) >= PROGRESS_EMIT_INTERVAL:
                                    last_emit = now
                                    elapsed = max(0.001, now - started_at)
                                    speed_bps = max(0, downloaded - initial_done) / elapsed
                                    remaining = max(0, total_bytes - downloaded) if total_bytes > 0 else 0
                                    eta = (remaining / speed_bps) if (total_bytes > 0 and speed_bps > 1.0) else None
                                    frac = (downloaded / total_bytes) if total_bytes > 0 else 0.0
                                    self._emit({
                                        "type": "download_progress",
                                        "download_id": download_id,
                                        "title": title,
                                        "url": url,
                                        "status": "downloading",
                                        "progress": max(0.0, min(1.0, frac)),
                                        "downloaded_bytes": downloaded,
                                        "total_bytes": total_bytes,
                                        "speed_mbps": speed_bps / (1024 * 1024),
                                        "eta_seconds": eta,
                                        "can_resume": can_resume,
                                        "segments": [{
                                            "id": 1,
                                            "downloaded": downloaded,
                                            "total": max(1, total_bytes or downloaded),
                                            "status": "Réception des données…",
                                        }],
                                        "saved_path": "",
                                        "error": "",
                                        "mode": "direct_single",
                                    })
                        if total_bytes > 0 and downloaded < total_bytes:
                            raise http.client.IncompleteRead(b"", total_bytes - downloaded)
                        break
                except (_DownloadCancelled, _DownloadPaused, _DownloadLinkExpired):
                    raise
                except urllib.error.HTTPError as he:
                    code = int(getattr(he, "code", 0) or 0)
                    if is_expired_link_http_status(code):
                        _save_meta()
                        raise _DownloadLinkExpired(f"HTTP {code}", http_status=code)
                    if code not in (429, 500, 502, 503, 504) or attempt >= max_retries:
                        raise
                    retry_after = 0.0
                    try:
                        ra = str(he.headers.get("Retry-After") or "").strip() if he.headers else ""
                        if ra.isdigit():
                            retry_after = min(15.0, float(ra))
                    except Exception:
                        retry_after = 0.0
                    backoff = retry_after if retry_after > 0 else min(8.0, float(2 ** attempt))
                    _save_meta()
                    if not _interruptible_sleep(backoff):
                        if cancel_ev.is_set():
                            raise _DownloadCancelled()
                        raise _DownloadPaused()
                except (urllib.error.URLError, TimeoutError, ConnectionResetError, http.client.HTTPException, OSError):
                    if attempt >= max_retries:
                        _save_meta()
                        raise
                    backoff = min(8.0, float(2 ** attempt))
                    _save_meta()
                    if not _interruptible_sleep(backoff):
                        if cancel_ev.is_set():
                            raise _DownloadCancelled()
                        raise _DownloadPaused()

            os.replace(ndpart_path, final_path)
            try:
                from security_shield import apply_mark_of_the_web
                apply_mark_of_the_web(final_path, host_url=url, referrer_url=str((http_headers or {}).get("Referer") or ""))
            except Exception:
                pass
            try:
                if meta_path.is_file():
                    meta_path.unlink()
            except OSError:
                pass
            return final_path
        except _DownloadCancelled:
            _cleanup_partial()
            raise


# ---------------------------------------------------------------------------
# Pont HTTP local strictement sur 127.0.0.1:47895 pour l'extension navigateur
# ---------------------------------------------------------------------------

BROWSER_BRIDGE_HOST = "127.0.0.1"
BROWSER_BRIDGE_PORT = 47895


class _LocalBridgeHTTPServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class BrowserBridgeServer:
    """Mini serveur HTTP local permettant à l'extension navigateur d'envoyer des vidéos à NetDrop PC."""

    def __init__(
        self,
        app_version: str,
        on_enqueue: Callable[[dict[str, Any]], None],
        host: str = BROWSER_BRIDGE_HOST,
        port: int = BROWSER_BRIDGE_PORT,
    ) -> None:
        if host != "127.0.0.1":
            raise ValueError("Le pont HTTP navigateur doit écouter STRICTEMENT sur 127.0.0.1.")
        self.app_version = str(app_version)
        self._on_enqueue = on_enqueue
        self.host = host
        self.port = int(port)
        self._server: Optional[_LocalBridgeHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self.bound_port: int = 0
        self.running: bool = False
        self.last_error: str = ""

    def _make_handler(self) -> type[http.server.BaseHTTPRequestHandler]:
        bridge = self

        class _BridgeHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_cors_headers(self) -> None:
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Requested-With")
                self.send_header("Access-Control-Max-Age", "86400")
                self.send_header("Access-Control-Allow-Private-Network", "true")

            def _send_json(self, status: int, body: dict[str, Any]) -> None:
                raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Connection", "close")
                self._send_cors_headers()
                self.end_headers()
                self.wfile.write(raw)

            def do_OPTIONS(self) -> None:  # noqa: N802
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.send_header("Connection", "close")
                self._send_cors_headers()
                self.end_headers()

            def do_GET(self) -> None:  # noqa: N802
                path = urllib.parse.urlparse(self.path).path.rstrip("/") or "/"
                if path == "/status":
                    self._send_json(200, {
                        "ok": True,
                        "app": "netdrop",
                        "version": bridge.app_version,
                    })
                    return
                self._send_json(404, {"ok": False, "error": "Endpoint introuvable."})

            def do_POST(self) -> None:  # noqa: N802
                path = urllib.parse.urlparse(self.path).path.rstrip("/") or "/"
                if path != "/enqueue":
                    self._send_json(404, {"ok": False, "error": "Endpoint introuvable."})
                    return
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    self._send_json(400, {"ok": False, "error": "Content-Length invalide."})
                    return
                if length <= 0 or length > 64 * 1024:
                    self._send_json(400, {"ok": False, "error": "Corps JSON invalide ou trop volumineux."})
                    return
                try:
                    payload = json.loads(self.rfile.read(length).decode("utf-8"))
                except Exception:
                    self._send_json(400, {"ok": False, "error": "JSON malformé."})
                    return
                url = str(payload.get("url") or "").strip()
                if not url or not re.match(r"^https?://", url, re.IGNORECASE):
                    self._send_json(400, {"ok": False, "error": "URL http:// ou https:// requise."})
                    return
                title = str(payload.get("title") or "").strip()
                source = str(payload.get("source") or "browser_ext").strip()
                referer = str(payload.get("referer") or "").strip()
                user_agent = str(payload.get("user_agent") or "").strip()
                page_url = str(payload.get("page_url") or "").strip()
                master_url = str(payload.get("master_url") or "").strip()
                media_url = str(payload.get("media_url") or "").strip()
                raw_headers = payload.get("headers") if isinstance(payload.get("headers"), dict) else {}
                http_headers = _sanitize_http_headers(raw_headers)
                if referer and "Referer" not in http_headers:
                    http_headers["Referer"] = referer
                if user_agent and "User-Agent" not in http_headers:
                    http_headers["User-Agent"] = user_agent
                try:
                    bridge._on_enqueue({
                        "type": "browser_enqueue",
                        "url": url,
                        "title": title,
                        "source": source,
                        "referer": referer or http_headers.get("Referer", ""),
                        "page_url": page_url,
                        "master_url": master_url,
                        "media_url": media_url,
                        "http_headers": http_headers,
                    })
                except Exception as exc:
                    logger.warning("Erreur callback browser_enqueue: %s", exc)
                    self._send_json(500, {"ok": False, "error": str(exc)})
                    return
                self._send_json(200, {"ok": True, "queued": True, "url": url})

        return _BridgeHandler

    def start(self) -> bool:
        if self._server is not None:
            return True
        last_exc: Optional[OSError] = None
        for attempt in range(8):
            try:
                self._server = _LocalBridgeHTTPServer((self.host, self.port), self._make_handler())
                self.bound_port = int(self._server.server_address[1])
                self.running = True
                self.last_error = ""
                self._thread = threading.Thread(
                    target=self._server.serve_forever,
                    name="NetDropBrowserBridge",
                    daemon=True,
                )
                self._thread.start()
                ok_msg = f"[NetDrop] Pont HTTP local http://{self.host}:{self.bound_port} OK"
                logger.info(ok_msg)
                return True
            except OSError as exc:
                last_exc = exc
                self._server = None
                if attempt < 7:
                    time.sleep(0.4)
        self.running = False
        self.last_error = str(last_exc or "Port déjà utilisé")
        msg = f"[NetDrop] ERREUR pont extension navigateur sur http://{self.host}:{self.port} : {self.last_error}"
        logger.error(msg)
        try:
            print(msg, file=sys.stderr, flush=True)
        except Exception:
            pass
        return False

    def stop(self) -> None:
        self.running = False
        srv = self._server
        self._server = None
        if srv is not None:
            try:
                srv.shutdown()
            except Exception:
                pass
            try:
                srv.server_close()
            except Exception:
                pass
        self._thread = None
