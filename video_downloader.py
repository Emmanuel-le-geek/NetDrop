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

import concurrent.futures
import contextlib
import hashlib
import http.server
import json
import logging
import os
import re
import shutil
import socket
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

DIRECT_BINARY_EXTENSIONS = {
    ".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".tgz",
    ".iso", ".img", ".exe", ".msi", ".dmg", ".pkg", ".apk", ".deb", ".rpm",
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".csv",
    ".bin", ".dat", ".torrent", ".epub", ".mobi",
}

MULTI_CONN_THRESHOLD_BYTES = 2 * 1024 * 1024  # 2 MiB
MAX_CONNECTIONS = 8
PROGRESS_THROTTLE_SECONDS = 0.2
HTTP_CHUNK_SIZE = 512 * 1024  # 512 KiB
DISK_WRITE_BUFFER_SIZE = 1024 * 1024  # 1 MiB
YTDLP_HTTP_CHUNK_SIZE = 10 * 1024 * 1024  # 10 MiB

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


def format_ytdlp_error(err: str, cookies_mode: str = "none") -> str:
    raw = str(err or "Erreur de téléchargement yt-dlp.").strip()
    if cookies_mode in YOUTUBE_COOKIE_BROWSERS and is_cookie_db_locked_error(raw):
        browser_label = cookies_mode.capitalize()
        return (
            f"La base de cookies de {browser_label} est verrouillée (navigateur ouvert). "
            f"Fermez {browser_label} quelques secondes puis réessayez, "
            "ou utilisez un fichier cookies.txt dans le menu « Cookies YouTube »."
        )
    if is_youtube_reload_error(raw):
        return (
            "YouTube a demandé le rechargement de la page malgré tous les clients de secours. "
            "Cliquez sur « Mettre à jour yt-dlp » ou sélectionnez votre navigateur "
            "(ou importez cookies.txt) dans le menu « Cookies YouTube »."
        )
    if is_youtube_bot_error(raw):
        return (
            "YouTube demande une vérification anti-bot malgré tous les clients de secours. "
            "Cliquez sur « Mettre à jour yt-dlp » ou choisissez votre navigateur "
            "(Chrome, Edge, Brave, Firefox) / importez cookies.txt dans « Cookies YouTube »."
        )
    if is_drm_protected_error(raw):
        return "Cette vidéo est protégée par DRM et ne peut pas être téléchargée."
    return raw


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
        err = (proc.stderr or proc.stdout or "Échec conversion ffmpeg H.264/AAC").strip()
        raise RuntimeError(f"Conversion MP4 universelle échouée : {err}")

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
        return False, "Installation automatique de ffmpeg non prise en charge sur ce système."

    last_err = "Aucune source ffmpeg accessible."
    with tempfile.TemporaryDirectory(prefix="netdrop_ffmpeg_") as tmp_dir:
        zip_path = Path(tmp_dir) / "ffmpeg.zip"
        for url in urls:
            try:
                size = _download_file_stream(url, zip_path, progress_cb=progress_cb, timeout=180)
                if size < 100 * 1024:
                    raise ValueError("Archive ffmpeg incomplète.")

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

    return False, f"Échec installation ffmpeg : {last_err}"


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
                return False, f"Échec mise à jour yt-dlp : {msg}"
            vproc = subprocess.run(
                [sys.executable, "-c", "import yt_dlp; print(yt_dlp.version.__version__)"],
                capture_output=True,
                text=True,
                timeout=10,
                **_win_subprocess_kwargs(),
            )
            ver = vproc.stdout.strip() if vproc.returncode == 0 else _get_bundled_ytdlp_version()
            return True, f"yt-dlp mis à jour ({ver})"
        except Exception as exc:
            return False, f"Échec mise à jour yt-dlp : {exc}"

    # Mode compilé (.exe / .app) : nightly prioritaire, repli stable
    if sys.platform == "win32":
        dl_urls = [YTDLP_WIN_NIGHTLY_URL, YTDLP_WIN_BIN_URL]
        bin_name = "yt-dlp.exe"
    elif sys.platform == "darwin":
        dl_urls = [YTDLP_MAC_NIGHTLY_URL, YTDLP_MAC_BIN_URL]
        bin_name = "yt-dlp_macos"
    else:
        return False, "Mise à jour automatique yt-dlp non supportée sur cette plateforme."

    tools_dir = get_tools_dir()
    target = tools_dir / bin_name
    tmp_path = tools_dir / f"{bin_name}.tmp"
    last_err = "Aucune source accessible."
    for dl_url in dl_urls:
        try:
            size = _download_file_stream(dl_url, tmp_path, progress_cb=progress_cb, timeout=180)
            if size < 500 * 1024:
                raise ValueError("Binaire yt-dlp incomplet.")
            _make_executable(tmp_path)
            vproc = subprocess.run(
                [str(tmp_path), "--version"],
                capture_output=True,
                text=True,
                timeout=15,
                **_win_subprocess_kwargs(),
            )
            if vproc.returncode != 0 or not vproc.stdout.strip():
                raise ValueError("Le binaire yt-dlp téléchargé ne répond pas correctement.")
            ver = vproc.stdout.strip().splitlines()[0]
            os.replace(tmp_path, target)
            _make_executable(target)
            return True, f"yt-dlp mis à jour ({ver})"
        except Exception as exc:
            last_err = str(exc)
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
    return False, f"Échec mise à jour yt-dlp : {last_err}"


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


def _probe_direct_url(url: str, timeout: int = 15) -> dict[str, Any]:
    """Sonde un lien HTTP direct (taille, nom de fichier, support des requêtes Range)."""
    headers_req = {"User-Agent": USER_AGENT}
    try:
        req = urllib.request.Request(url, headers=headers_req, method="HEAD")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            accept_ranges = str(resp.headers.get("Accept-Ranges") or "").lower()
            supports_range = "bytes" in accept_ranges
            content_type = str(resp.headers.get("Content-Type") or "").lower()
            filename = _filename_from_url_and_headers(resp.geturl() or url, resp.headers)
            return {
                "ok": True,
                "url": resp.geturl() or url,
                "filename": filename,
                "total_bytes": total,
                "supports_range": supports_range,
                "content_type": content_type,
            }
    except Exception:
        pass

    # Repli : GET Range: bytes=0-0 (utile si le serveur refuse HEAD)
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": USER_AGENT, "Range": "bytes=0-0"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", resp.getcode())
            content_range = str(resp.headers.get("Content-Range") or "")
            total = 0
            supports_range = False
            if status == 206 and "/" in content_range:
                supports_range = True
                total_str = content_range.rsplit("/", 1)[-1].strip()
                if total_str.isdigit():
                    total = int(total_str)
            else:
                total = int(resp.headers.get("Content-Length") or 0)
                supports_range = "bytes" in str(resp.headers.get("Accept-Ranges") or "").lower()
            content_type = str(resp.headers.get("Content-Type") or "").lower()
            filename = _filename_from_url_and_headers(resp.geturl() or url, resp.headers)
            return {
                "ok": True,
                "url": resp.geturl() or url,
                "filename": filename,
                "total_bytes": total,
                "supports_range": supports_range,
                "content_type": content_type,
            }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def _is_likely_direct_binary(url: str) -> bool:
    parsed = urllib.parse.urlparse(url)
    ext = os.path.splitext(parsed.path)[1].lower()
    return ext in DIRECT_BINARY_EXTENSIONS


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
            err = (proc.stderr or proc.stdout or "Échec analyse yt-dlp").strip()
            raise RuntimeError(err.splitlines()[-1] if err else "Échec analyse yt-dlp")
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
) -> dict[str, Any]:
    """Extrait les métadonnées vidéo avec repli par copie temporaire de la base Cookies Chromium."""
    try:
        return _extract_ytdlp_info_once(
            url,
            cookies_mode=cookies_mode,
            cookies_file=cookies_file,
            alt_clients=alt_clients,
            player_clients=player_clients,
        )
    except Exception as exc:
        mode = (cookies_mode or "none").strip().lower()
        if mode in ("chrome", "edge", "brave") and is_cookie_db_locked_error(str(exc)):
            tmp_profile = _try_copy_chromium_cookies_profile(mode)
            if tmp_profile is not None:
                try:
                    return _extract_ytdlp_info_once(
                        url,
                        cookies_mode=mode,
                        cookies_file=cookies_file,
                        alt_clients=alt_clients,
                        player_clients=player_clients,
                        cookies_profile=str(tmp_profile),
                    )
                finally:
                    shutil.rmtree(tmp_profile, ignore_errors=True)
        raise


def analyze_url(url: str, cookies_mode: str = "none", cookies_file: str = "") -> dict[str, Any]:
    """Analyse une URL vidéo (yt-dlp) ou un lien direct de fichier HTTP."""
    clean_url = (url or "").strip()
    if not clean_url or not re.match(r"^https?://", clean_url, re.IGNORECASE):
        return {
            "ok": False,
            "url": clean_url,
            "error": "Veuillez saisir une URL valide commençant par http:// ou https://",
        }

    # Si extension binaire directe évidente, sonder directement en HTTP
    if _is_likely_direct_binary(clean_url):
        probe = _probe_direct_url(clean_url)
        if probe.get("ok"):
            fname = str(probe["filename"])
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
                info = _extract_ytdlp_info(
                    clean_url,
                    cookies_mode=eff_mode,
                    cookies_file=cookies_file,
                    player_clients=profile,
                )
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
            probe = _probe_direct_url(clean_url)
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

    # Repli automatique : sondage HTTP direct
    probe = _probe_direct_url(clean_url)
    if probe.get("ok"):
        ctype = str(probe.get("content_type") or "")
        if not ctype.startswith("text/html"):
            fname = str(probe["filename"])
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
        "error": format_ytdlp_error(ytdlp_error, cookies_mode=eff_mode) if ytdlp_error else str(probe.get("error") or "Impossible d'analyser ce lien."),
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
        self._route_info: dict[str, dict[str, Any]] = {}
        self._shutdown_event = threading.Event()
        self._cookies_mode: str = "none"
        self._cookies_file: str = ""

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
                    dl_b = max(int(event.get("downloaded_bytes") or 0), int(prev.get("downloaded_bytes") or 0))
                    tot_b = max(int(event.get("total_bytes") or 0), int(prev.get("total_bytes") or 0))
                    prog = max(float(event.get("progress") or 0.0), float(prev.get("progress") or 0.0))
                    segs = list(event.get("segments") or prev.get("segments") or [])
                    self._last_progress_snap[did] = {
                        "downloaded_bytes": dl_b,
                        "total_bytes": tot_b,
                        "progress": prog,
                        "segments": segs,
                    }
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
    ) -> str:
        """Ajoute un téléchargement à la file d'attente (« Plus tard ») sans le démarrer."""
        download_id = f"dl-{uuid.uuid4().hex[:10]}"
        chosen_quality = dict(quality) if quality else default_quality_options()[0]
        display_title = (custom_filename or title or url).strip()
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
    ) -> str:
        did = download_id or f"dl-{uuid.uuid4().hex[:10]}"
        cancel_ev = threading.Event()
        pause_ev = threading.Event()
        chosen_quality = dict(quality) if quality else default_quality_options()[0]
        display_title = (custom_filename or title or url).strip()

        with self._lock:
            self._cancel_events[did] = cancel_ev
            self._pause_events[did] = pause_ev
            limiter = self._rate_limiters.get(did)
            if limiter is None:
                limiter = _SharedRateLimiter(rate_limit_bps)
                self._rate_limiters[did] = limiter
            elif rate_limit_bps > 0:
                limiter.set_rate(rate_limit_bps)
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
        )
        return True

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
        if ev is not None:
            ev.set()

    def has_active_downloads(self) -> bool:
        with self._lock:
            return any(t.is_alive() for t in self._threads.values())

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
    ) -> None:
        dest_path = Path(dest_dir).expanduser()
        run_started_at = time.monotonic()
        try:
            dest_path.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self._emit_error(download_id, display_title, mode, f"Dossier de destination invalide : {exc}")
            self._cleanup_task(download_id, keep_spec=False)
            return

        cookies_mode, cookies_file = self.get_cookies_config()
        try:
            if mode == "direct" or quality.get("id") == "direct" or _is_likely_direct_binary(url):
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
                )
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
                    )
                except (_DownloadCancelled, _DownloadPaused):
                    raise
                except Exception as exc:
                    # Si yt-dlp échoue sur un lien direct, tenter le fallback HTTP multi-connexions
                    probe = _probe_direct_url(url)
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
                        )
                    else:
                        raise RuntimeError(format_ytdlp_error(str(exc), cookies_mode=cookies_mode))

            final_size = saved.stat().st_size if saved.exists() else 0
            if final_size <= 0:
                raise RuntimeError("Le fichier téléchargé est vide ou introuvable.")

            with self._lock:
                rinfo = dict(self._route_info.pop(download_id, {}))
            elapsed_total = max(0.05, time.monotonic() - run_started_at)
            avg_speed_mbps = (final_size / (1024.0 * 1024.0)) / elapsed_total
            final_title = saved.name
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
                "segments": [{
                    "id": 1,
                    "downloaded": final_size,
                    "total": final_size,
                    "status": "Terminé",
                }],
                "saved_path": str(saved),
                "route_info": rinfo,
                "error": "",
                "mode": mode,
            })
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
            self._emit({
                "type": "download_progress",
                "download_id": download_id,
                "title": display_title,
                "url": url,
                "status": "paused",
                "progress": 0.0,
                "downloaded_bytes": 0,
                "total_bytes": int((direct_info or {}).get("total_bytes") or 0),
                "speed_mbps": 0.0,
                "eta_seconds": None,
                "can_resume": True,
                "saved_path": "",
                "error": "",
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
                "status": "Fusion audio/vidéo (ffmpeg)…",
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
            raise RuntimeError(f"Fusion ffmpeg échouée: {proc.stderr or proc.stdout}")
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
    ) -> Path:
        pause_flag = pause_ev or threading.Event()
        rate_lim = limiter or _SharedRateLimiter(0)
        ffmpeg_path = find_ffmpeg()
        is_audio = bool(quality.get("is_audio"))

        if is_audio and not ffmpeg_path:
            raise RuntimeError(
                "ffmpeg est requis pour convertir l'audio en MP3. "
                "Cliquez sur « Installer ffmpeg » puis réessayez."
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
                            "status": "Conversion H.264/AAC (ffmpeg)…" if st == "converting" else "Optimisation MP4 (faststart)…",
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
                    num = min(4, frag_cnt)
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
                "concurrent_fragment_downloads": 1,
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
    ) -> Path:
        pause_flag = pause_ev or threading.Event()
        rate_lim = limiter or _SharedRateLimiter(0)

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
                "--concurrent-fragments", "1",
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
                    raise RuntimeError(last_err_line or f"yt-dlp a quitté avec le code {rc}.")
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
    ) -> Path:
        pause_flag = pause_ev or threading.Event()
        rate_lim = limiter or _SharedRateLimiter(0)
        probe = dict(direct_info) if (direct_info and direct_info.get("ok")) else _probe_direct_url(url)
        if not probe.get("ok"):
            raise RuntimeError(str(probe.get("error") or "Serveur distant inaccessible."))

        eff_url = str(probe.get("url") or url)
        filename = sanitize_filename(custom_filename) if custom_filename else str(probe.get("filename") or display_title or "telechargement.bin")
        total_bytes = int(probe.get("total_bytes") or 0)
        supports_range = bool(probe.get("supports_range"))

        # Dossier temporaire déterministe pour permettre la reprise entre deux essais
        key_hash = hashlib.sha1(f"{eff_url}|{dest_dir.resolve()}|{filename}".encode("utf-8")).hexdigest()[:12]
        resume_dir = dest_dir / f".netdrop_dl_{key_hash}"
        final_path = make_unique_path(dest_dir, filename)

        if not supports_range or total_bytes < MULTI_CONN_THRESHOLD_BYTES:
            return self._download_single_stream(
                download_id=download_id,
                url=eff_url,
                final_path=final_path,
                resume_dir=resume_dir,
                title=filename,
                total_bytes=total_bytes,
                cancel_ev=cancel_ev,
                pause_ev=pause_flag,
                limiter=rate_lim,
            )

        num_workers = min(MAX_CONNECTIONS, max(2, total_bytes // (1024 * 1024)))
        seg_size = total_bytes // num_workers
        segments: list[tuple[int, int, int]] = []
        for idx in range(num_workers):
            start = idx * seg_size
            end = (total_bytes - 1) if idx == num_workers - 1 else (start + seg_size - 1)
            segments.append((idx, start, end))

        resume_dir.mkdir(parents=True, exist_ok=True)
        meta_path = resume_dir / "meta.json"
        if meta_path.is_file():
            try:
                old_meta = json.loads(meta_path.read_text(encoding="utf-8"))
                if int(old_meta.get("total_bytes") or -1) != total_bytes or int(old_meta.get("num_workers") or -1) != num_workers:
                    shutil.rmtree(resume_dir, ignore_errors=True)
                    resume_dir.mkdir(parents=True, exist_ok=True)
            except Exception:
                shutil.rmtree(resume_dir, ignore_errors=True)
                resume_dir.mkdir(parents=True, exist_ok=True)

        meta_path.write_text(
            json.dumps({"url": eff_url, "total_bytes": total_bytes, "num_workers": num_workers, "filename": filename}),
            encoding="utf-8",
        )

        # Comptabiliser les octets déjà présents pour la reprise
        seg_done = [0] * num_workers
        seg_total = [end - start + 1 for _, start, end in segments]
        seg_status = ["Connexion…"] * num_workers
        initial_done = 0
        for idx, start, end in segments:
            part_file = resume_dir / f"part.{idx}"
            expected_len = end - start + 1
            if part_file.is_file():
                sz = part_file.stat().st_size
                if sz > expected_len:
                    part_file.unlink()
                else:
                    seg_done[idx] = sz
                    initial_done += sz
                    if sz >= expected_len:
                        seg_status[idx] = "Terminé"

        downloaded_lock = threading.Lock()
        downloaded_bytes = initial_done
        last_emit = 0.0
        started_at = time.monotonic()
        worker_errors: list[Exception] = []

        def _snapshot_segments() -> list[dict[str, Any]]:
            return [
                {
                    "id": idx + 1,
                    "downloaded": seg_done[idx],
                    "total": seg_total[idx],
                    "status": seg_status[idx],
                }
                for idx in range(num_workers)
            ]

        def _report(force: bool = False, status: str = "downloading") -> None:
            nonlocal last_emit
            now = time.monotonic()
            if not force and (now - last_emit) < PROGRESS_EMIT_INTERVAL:
                return
            last_emit = now
            with downloaded_lock:
                done_now = downloaded_bytes
                seg_snap = _snapshot_segments()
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

        def _fetch_segment(idx: int, start: int, end: int) -> None:
            nonlocal downloaded_bytes
            part_file = resume_dir / f"part.{idx}"
            expected_len = end - start + 1
            existing = part_file.stat().st_size if part_file.is_file() else 0
            if existing >= expected_len:
                with downloaded_lock:
                    seg_status[idx] = "Terminé"
                return

            req_start = start + existing
            req = urllib.request.Request(
                eff_url,
                headers={
                    "User-Agent": USER_AGENT,
                    "Range": f"bytes={req_start}-{end}",
                },
                method="GET",
            )
            mode_open = "ab" if existing > 0 else "wb"
            with urllib.request.urlopen(req, timeout=45) as resp:
                status_code = getattr(resp, "status", resp.getcode())
                if status_code not in (200, 206):
                    raise RuntimeError(f"Réponse HTTP inattendue : {status_code}")
                if status_code == 200 and req_start > 0:
                    raise RuntimeError("Le serveur a ignoré l'en-tête Range lors de la reprise.")
                with downloaded_lock:
                    seg_status[idx] = "Réception des données…"
                with open(part_file, mode_open, buffering=DISK_WRITE_BUFFER_SIZE) as f:
                    while True:
                        if cancel_ev.is_set():
                            raise _DownloadCancelled()
                        if pause_flag.is_set():
                            with downloaded_lock:
                                seg_status[idx] = "En pause"
                            raise _DownloadPaused()
                        chunk = resp.read(HTTP_CHUNK_SIZE)
                        if not chunk:
                            break
                        rate_lim.throttle(len(chunk), cancel_ev, pause_flag)
                        f.write(chunk)
                        with downloaded_lock:
                            seg_done[idx] += len(chunk)
                            downloaded_bytes += len(chunk)
                        _report(force=False)
                with downloaded_lock:
                    seg_status[idx] = "Terminé"

        _report(force=True, status="downloading")
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=num_workers) as pool:
                futs = [pool.submit(_fetch_segment, idx, s, e) for idx, s, e in segments]
                for fut in concurrent.futures.as_completed(futs):
                    try:
                        fut.result()
                    except (_DownloadCancelled, _DownloadPaused) as ctrl_exc:
                        worker_errors.append(ctrl_exc)
                        break
                    except Exception as exc:
                        worker_errors.append(exc)
                        break

            if cancel_ev.is_set():
                shutil.rmtree(resume_dir, ignore_errors=True)
                raise _DownloadCancelled()
            if pause_flag.is_set():
                # Conserver les segments dans resume_dir pour reprise immédiate
                raise _DownloadPaused()
            if worker_errors:
                raise worker_errors[0]

            # Assemblage atomique dans le fichier final
            _report(force=True, status="merging")
            tmp_final = final_path.with_suffix(final_path.suffix + ".ndtmp")
            with open(tmp_final, "wb") as out:
                for idx, start, end in segments:
                    part_file = resume_dir / f"part.{idx}"
                    expected_len = end - start + 1
                    if not part_file.is_file() or part_file.stat().st_size != expected_len:
                        raise RuntimeError(f"Segment {idx} incomplet lors de l'assemblage.")
                    with open(part_file, "rb") as src:
                        shutil.copyfileobj(src, out, length=1024 * 1024)
            os.replace(tmp_final, final_path)
            shutil.rmtree(resume_dir, ignore_errors=True)
            return final_path
        except _DownloadCancelled:
            shutil.rmtree(resume_dir, ignore_errors=True)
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
    ) -> Path:
        pause_flag = pause_ev or threading.Event()
        rate_lim = limiter or _SharedRateLimiter(0)
        resume_dir.mkdir(parents=True, exist_ok=True)
        part_file = resume_dir / "single.part"
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT}, method="GET")
        downloaded = 0
        started_at = time.monotonic()
        last_emit = 0.0
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                if total_bytes <= 0:
                    total_bytes = int(resp.headers.get("Content-Length") or 0)
                with open(part_file, "wb", buffering=DISK_WRITE_BUFFER_SIZE) as f:
                    while True:
                        if cancel_ev.is_set():
                            raise _DownloadCancelled()
                        if pause_flag.is_set():
                            raise _DownloadPaused()
                        chunk = resp.read(HTTP_CHUNK_SIZE)
                        if not chunk:
                            break
                        rate_lim.throttle(len(chunk), cancel_ev, pause_flag)
                        f.write(chunk)
                        downloaded += len(chunk)
                        now = time.monotonic()
                        if (now - last_emit) >= PROGRESS_EMIT_INTERVAL:
                            last_emit = now
                            elapsed = max(0.001, now - started_at)
                            speed_bps = downloaded / elapsed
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
                                "can_resume": False,
                                "segments": [{
                                    "id": 1,
                                    "downloaded": downloaded,
                                    "total": max(1, total_bytes),
                                    "status": "Réception des données…",
                                }],
                                "saved_path": "",
                                "error": "",
                                "mode": "direct_single",
                            })
            os.replace(part_file, final_path)
            shutil.rmtree(resume_dir, ignore_errors=True)
            return final_path
        except _DownloadCancelled:
            shutil.rmtree(resume_dir, ignore_errors=True)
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
                try:
                    bridge._on_enqueue({
                        "type": "browser_enqueue",
                        "url": url,
                        "title": title,
                        "source": source,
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
