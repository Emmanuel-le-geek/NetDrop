"""Navigateur web intégré NetDrop v2.1.0 (style Google Chrome).

- WebView2 natif (Windows) / WKWebView (macOS) via pywebview dans un sous-processus dédié (`--browser-worker`).
- Blocage total des sorties vers Google Chrome / navigateur externe (`OPEN_EXTERNAL_LINKS_IN_BROWSER = False`
  + interception `NewWindowRequested` / `NavigationStarting` / `createWebViewWithConfiguration` / `window.open`).
- Multi-onglets complets (+, ×, clic milieu, raccourcis Ctrl+T/W/Tab/Shift+T/L/R/F/F5/F11/Zoom, onglets privés).
- Bloqueur de publicités intégré (Bouclier ON/OFF, compteur par onglet, liste blanche par domaine, CSS anti-overlay).
- Favoris, historique, autocomplétion, barre de progression fine, indicateur HTTPS, audio/mute et raccourci Téléchargements.
- Détection vidéo indépendante par onglet (.m3u8 master priorisé, .mpd, .mp4) et export automatique `netdrop_cookies.txt`.
"""

from __future__ import annotations

import ctypes
import email.utils
import hashlib
from http.cookies import SimpleCookie
import io
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

_IS_BROWSER_WORKER = "--browser-worker" in sys.argv
if not _IS_BROWSER_WORKER:
    import customtkinter as ctk
    import tkinter as tk
    from tkinter import Menu
    from win_drag_drop import (
        MISSING_FILE_TEXT,
        attach_file_drag_source,
        is_file_available,
    )
    _BROWSER_BASE_FRAME: Any = ctk.CTkFrame
else:
    ctk = None  # type: ignore[assignment]
    tk = None  # type: ignore[assignment]
    Menu = None  # type: ignore[assignment]
    MISSING_FILE_TEXT = "Fichier introuvable"
    attach_file_drag_source = None  # type: ignore[assignment]
    is_file_available = lambda _p: False  # type: ignore[assignment]
    _BROWSER_BASE_FRAME = object

from browser_adblock import (
    ADBLOCK_DOMAINS,
    DEFAULT_BOOKMARKS,
    DOCUMENT_START_SHIELD_JS,
    INVISIBLE_URL_CHARS_RE,
    AdBlocker,
    BrowserDataStore,
    is_builtin_safe_url,
    is_captcha_or_challenge_url,
    is_whatsapp_allowed_resource,
    is_whatsapp_host_url,
    sanitize_bookmark_url,
)
from security_shield import (
    SecurityThreatShield,
    build_threat_warning_html,
    is_safe_whitelisted_url,
    is_tracker_request,
    is_youtube_essential_url,
    is_youtube_media_whitelisted_url,
    strip_tracking_params,
)
try:
    from ui_motion import (
        animate_hover_color,
        apply_windows11_dwm,
        fade_in_window,
        fade_out_window,
    )
except Exception:  # pragma: no cover - fallback standalone
    def animate_hover_color(*_a: Any, **_k: Any) -> None:
        return None
    def apply_windows11_dwm(*_a: Any, **_k: Any) -> bool:
        return False
    def fade_in_window(*_a: Any, **_k: Any) -> None:
        return None
    def fade_out_window(_w: Any, _d: int = 110, *, on_complete: Optional[Callable[[], None]] = None) -> None:
        if on_complete is not None:
            on_complete()

# Arguments Chromium uniques (jamais deux flags --disable-features séparés).
# AsyncDns est désactivé pour utiliser le résolveur DNS système Windows et éviter les caches NXDOMAIN figés.
WEBVIEW2_BROWSER_ARGUMENTS = (
    "--disable-features=ElasticOverscroll,AsyncDns "
    "--disable-blink-features=AutomationControlled "
    "--autoplay-policy=no-user-gesture-required"
)

# Nettoyage ciblé de l'origine courante uniquement (Service Workers + Cache Storage).
# Préserve strictement les cookies, localStorage, sessionStorage et IndexedDB.
SITE_CACHE_SW_RESET_JS = r"""
(async function() {
  try {
    if ("serviceWorker" in navigator && typeof navigator.serviceWorker.getRegistrations === "function") {
      var regs = await navigator.serviceWorker.getRegistrations();
      await Promise.all(regs.map(function(r) { return r.unregister(); }));
    }
  } catch (_e) {}
  try {
    if (typeof caches !== "undefined" && typeof caches.keys === "function") {
      var keys = await caches.keys();
      await Promise.all(keys.map(function(k) { return caches.delete(k); }));
    }
  } catch (_e) {}
  return "ok";
})();
"""


def should_retry_dns_navigation(err_status: str, failed_url: str, already_retried_url: str = "") -> bool:
    """Autorise une unique nouvelle tentative silencieuse sur HostNameNotResolved pour une URL HTTP(S)."""
    clean = sanitize_bookmark_url(failed_url)
    return (
        str(err_status or "").strip() == "HostNameNotResolved"
        and bool(clean)
        and sanitize_bookmark_url(already_retried_url) != clean
    )
from video_downloader import (
    get_browser_cookies_txt_path,
    get_browser_profile_dir,
    get_category_download_dir,
    make_unique_path,
    write_netscape_cookies_file,
)
from torrent_engine import (
    is_magnet_url,
    is_torrent_url,
    parse_magnet_metadata,
)

logger = logging.getLogger("netdrop.browser")


def get_browser_log_path() -> Path:
    """Chemin permanent du journal navigateur (`%APPDATA%\\NetDrop\\logs\\browser.log`)."""
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "NetDrop" / "logs"
    elif sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        base = (
            (Path(appdata) / "NetDrop" / "logs")
            if appdata
            else (Path.home() / ".netdrop" / "logs")
        )
    else:
        base = Path.home() / ".netdrop" / "logs"
    return base / "browser.log"


def get_pinned_tabs_path() -> Path:
    """Chemin permanent du fichier d'onglets épinglés (`%APPDATA%\\NetDrop\\pinned_tabs.json`)."""
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "NetDrop"
    elif sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        base = (Path(appdata) / "NetDrop") if appdata else (Path.home() / ".netdrop")
    else:
        base = Path.home() / ".netdrop"
    return base / "pinned_tabs.json"


def get_favicons_dir() -> Path:
    """Dossier de cache disque des favicons (`%APPDATA%\\NetDrop\\favicons`)."""
    return get_pinned_tabs_path().parent / "favicons"


def get_site_permissions_path() -> Path:
    """Chemin permanent du fichier de permissions par site (`%APPDATA%\\NetDrop\\site_permissions.json`)."""
    return get_pinned_tabs_path().parent / "site_permissions.json"


PERMISSION_KIND_LABELS_FR: dict[str, str] = {
    "Notifications": "Notifications",
    "Microphone": "Microphone",
    "Camera": "Caméra",
    "ClipboardRead": "Presse-papiers",
}

CDP_PERMISSION_NAMES: dict[str, str] = {
    "Notifications": "notifications",
    "Microphone": "audioCapture",
    "Camera": "videoCapture",
    "ClipboardRead": "clipboardReadWrite",
}


def normalize_site_origin(url: str) -> str:
    """Normalise une URL en origine `scheme://host[:port]` sans `/` final ni chemin."""
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        parsed = urllib.parse.urlparse(raw)
    except Exception:
        return ""
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        return ""
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return ""
    try:
        raw_port = parsed.port
    except Exception:
        raw_port = None
    if raw_port is None or (scheme == "http" and raw_port == 80) or (scheme == "https" and raw_port == 443):
        port = ""
    else:
        port = f":{raw_port}"
    return f"{scheme}://{host}{port}"


_normalize_origin = normalize_site_origin


def apply_origin_permissions_to_webview(
    cwv: Any,
    origin: str,
    perms_map: Optional[dict[str, str]] = None,
    *,
    reset_cdp: bool = False,
    all_perms_by_origin: Optional[dict[str, dict[str, str]]] = None,
) -> dict[str, Any]:
    """Applique les permissions persistées sur CoreWebView2Profile ET via CDP (grant/resetPermissions)."""
    norm_orig = _normalize_origin(origin)
    result: dict[str, Any] = {"origin": norm_orig, "profile_calls": [], "cdp_calls": []}
    if cwv is None or not norm_orig:
        return result

    eff_perms: dict[str, str] = {}
    for k, v in (perms_map or {}).items():
        nk = normalize_permission_kind(k)
        dv = str(v or "").strip().lower()
        if nk and dv in ("allow", "deny", "default"):
            eff_perms[nk] = dv

    # 1. CoreWebView2Profile.SetPermissionStateAsync(kind, origin, state)
    profile = getattr(cwv, "Profile", None)
    set_perm_fn = getattr(profile, "SetPermissionStateAsync", None) if profile is not None else None
    if callable(set_perm_fn):
        kind_enum_cls = None
        state_enum_cls = None
        try:
            from Microsoft.Web.WebView2.Core import (  # type: ignore
                CoreWebView2PermissionKind,
                CoreWebView2PermissionState,
            )
            kind_enum_cls = CoreWebView2PermissionKind
            state_enum_cls = CoreWebView2PermissionState
        except Exception:
            kind_enum_cls = None
            state_enum_cls = None

        targets = eff_perms if eff_perms else (
            {k: "default" for k in PERMISSION_KIND_LABELS_FR} if reset_cdp else {}
        )
        for nk, dv in targets.items():
            try:
                if kind_enum_cls is not None and state_enum_cls is not None:
                    kind_arg = getattr(kind_enum_cls, nk, None)
                    state_name = "Allow" if dv == "allow" else ("Deny" if dv == "deny" else "Default")
                    state_arg = getattr(state_enum_cls, state_name, None)
                    if kind_arg is None or state_arg is None:
                        continue
                else:
                    kind_arg = nk
                    state_arg = "Allow" if dv == "allow" else ("Deny" if dv == "deny" else "Default")
                set_perm_fn(kind_arg, norm_orig, state_arg)
                result["profile_calls"].append((nk, norm_orig, dv))
            except Exception as exc_sp:
                logger.debug("SetPermissionStateAsync(%s, %s, %s) ignoré : %s", nk, norm_orig, dv, exc_sp)

    # 2. CDP Browser.grantPermissions / Browser.resetPermissions
    cdp_fn = getattr(cwv, "CallDevToolsProtocolMethodAsync", None)
    if callable(cdp_fn):
        has_non_allow = any(v != "allow" for v in eff_perms.values())
        if reset_cdp or has_non_allow or (not eff_perms and reset_cdp):
            try:
                cdp_fn("Browser.resetPermissions", "{}")
                result["cdp_calls"].append(("Browser.resetPermissions", {}))
            except Exception as exc_rst:
                logger.debug("CDP Browser.resetPermissions ignoré : %s", exc_rst)
            # Ré-appliquer immédiatement toutes les autres origines qui ont des permissions 'allow'
            restore_map = all_perms_by_origin if isinstance(all_perms_by_origin, dict) else {norm_orig: eff_perms}
            for r_orig, r_perms in restore_map.items():
                r_norm = _normalize_origin(r_orig)
                if not r_norm or not isinstance(r_perms, dict):
                    continue
                allow_list = [
                    CDP_PERMISSION_NAMES[nk]
                    for rk, rv in r_perms.items()
                    for nk in (normalize_permission_kind(rk),)
                    if nk in CDP_PERMISSION_NAMES and str(rv or "").strip().lower() == "allow"
                ]
                if allow_list:
                    payload = {"origin": r_norm, "permissions": allow_list}
                    try:
                        cdp_fn("Browser.grantPermissions", json.dumps(payload))
                        result["cdp_calls"].append(("Browser.grantPermissions", payload))
                    except Exception as exc_gr:
                        logger.debug("CDP Browser.grantPermissions(%s) ignoré : %s", r_norm, exc_gr)
        else:
            allow_cdp = [
                CDP_PERMISSION_NAMES[nk]
                for nk, dv in eff_perms.items()
                if dv == "allow" and nk in CDP_PERMISSION_NAMES
            ]
            if allow_cdp:
                payload = {"origin": norm_orig, "permissions": allow_cdp}
                try:
                    cdp_fn("Browser.grantPermissions", json.dumps(payload))
                    result["cdp_calls"].append(("Browser.grantPermissions", payload))
                except Exception as exc_g:
                    logger.debug("CDP Browser.grantPermissions(%s) ignoré : %s", norm_orig, exc_g)

    return result


def normalize_permission_kind(raw_kind: Any) -> str:
    """Convertit un enum CoreWebView2PermissionKind (ou nom) vers une clé canonique."""
    s = str(raw_kind or "").strip()
    if "." in s:
        s = s.rsplit(".", 1)[-1]
    low = s.lower()
    if low == "notifications":
        return "Notifications"
    if low == "microphone":
        return "Microphone"
    if low == "camera":
        return "Camera"
    if low == "clipboardread":
        return "ClipboardRead"
    return ""


class SitePermissionsStore:
    """Persistance atomique des permissions web par origine (Notifications, Microphone, Caméra, Presse-papiers)."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self._path = Path(path) if path is not None else get_site_permissions_path()
        self._lock = threading.Lock()
        self._data: dict[str, dict[str, str]] = {}
        self.reload()

    @property
    def path(self) -> Path:
        return self._path

    def reload(self) -> None:
        if not self._path.is_file():
            with self._lock:
                self._data = {}
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("site_permissions.json illisible (%s), réinitialisation vide.", exc)
            with self._lock:
                self._data = {}
            return
        clean: dict[str, dict[str, str]] = {}
        if isinstance(raw, dict):
            for orig, perms in raw.items():
                norm_orig = normalize_site_origin(str(orig))
                if not norm_orig or not isinstance(perms, dict):
                    continue
                entry: dict[str, str] = {}
                for k, v in perms.items():
                    nk = normalize_permission_kind(k)
                    dv = str(v or "").strip().lower()
                    if nk and dv in ("allow", "deny"):
                        entry[nk] = dv
                if entry:
                    clean[norm_orig] = entry
        with self._lock:
            self._data = clean

    def _save_locked(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_name(f"{self._path.name}.{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
            os.replace(tmp, self._path)
        except OSError as exc:
            logger.warning("Impossible d'enregistrer site_permissions.json : %s", exc)

    def get(self, origin: str, kind: str) -> Optional[str]:
        norm_orig = normalize_site_origin(origin)
        nk = normalize_permission_kind(kind)
        if not norm_orig or not nk:
            return None
        with self._lock:
            return (self._data.get(norm_orig) or {}).get(nk)

    def set(self, origin: str, kind: str, decision: str) -> bool:
        norm_orig = normalize_site_origin(origin)
        nk = normalize_permission_kind(kind)
        dec = str(decision or "").strip().lower()
        if not norm_orig or not nk or dec not in ("allow", "deny", "default"):
            return False
        with self._lock:
            if dec == "default":
                entry = self._data.get(norm_orig)
                if isinstance(entry, dict):
                    entry.pop(nk, None)
                    if not entry:
                        self._data.pop(norm_orig, None)
                    self._save_locked()
            else:
                self._data.setdefault(norm_orig, {})[nk] = dec
                self._save_locked()
        return True

    def list_all(self) -> dict[str, dict[str, str]]:
        with self._lock:
            return {orig: dict(perms) for orig, perms in sorted(self._data.items())}

    def remove_origin(self, origin: str) -> bool:
        norm_orig = normalize_site_origin(origin) or str(origin or "").strip()
        with self._lock:
            if norm_orig not in self._data:
                return False
            self._data.pop(norm_orig, None)
            self._save_locked()
        return True

    def clear_all(self) -> None:
        with self._lock:
            self._data = {}
            self._save_locked()


def flash_window_taskbar(hwnd: int, count: int = 5) -> bool:
    """Fait clignoter l'icône NetDrop dans la barre des tâches Windows (FlashWindowEx)."""
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        class _FLASHWINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", ctypes.c_uint),
                ("hwnd", ctypes.c_void_p),
                ("dwFlags", ctypes.c_uint32),
                ("uCount", ctypes.c_uint),
                ("dwTimeout", ctypes.c_uint32),
            ]

        user32 = ctypes.windll.user32
        GA_ROOT = 2
        root_hwnd = int(user32.GetAncestor(int(hwnd), GA_ROOT) or hwnd)
        FLASHW_ALL = 0x00000003
        FLASHW_TIMERNOFG = 0x0000000C
        info = _FLASHWINFO(
            cbSize=ctypes.sizeof(_FLASHWINFO),
            hwnd=ctypes.c_void_p(root_hwnd),
            dwFlags=FLASHW_ALL | FLASHW_TIMERNOFG,
            uCount=max(1, int(count)),
            dwTimeout=0,
        )
        return bool(user32.FlashWindowEx(ctypes.byref(info)))
    except Exception:
        return False


def compute_tab_strip_layout(
    available_width: int,
    pinned_count: int,
    normal_count: int,
    pinned_width: int = 38,
    normal_max: int = 180,
    normal_min: int = 68,
    gap: int = 4,
    divider_width: int = 9,
) -> dict[str, Any]:
    """Calcule les largeurs élastiques de la barre d'onglets sans jamais pousser les boutons de droite."""
    avail = max(0, int(available_width))
    p_cnt = max(0, int(pinned_count))
    n_cnt = max(0, int(normal_count))
    div_w = divider_width if (p_cnt > 0 and n_cnt > 0) else 0
    pinned_block = p_cnt * (pinned_width + gap) + div_w
    rem = max(0, avail - pinned_block)
    if n_cnt > 0:
        raw_w = (rem // n_cnt) - gap
        normal_width = max(normal_min, min(normal_max, raw_w))
    else:
        normal_width = normal_max
    total_content_width = pinned_block + n_cnt * (normal_width + gap)
    overflow = total_content_width > max(1, avail)
    show_close_inactive = normal_width >= 105
    return {
        "pinned_width": pinned_width,
        "normal_width": normal_width,
        "total_content_width": total_content_width,
        "overflow": overflow,
        "show_close_inactive": show_close_inactive,
    }


def _normalize_favicon_host(url_or_host: str) -> str:
    raw = str(url_or_host or "").strip()
    if not raw:
        return ""
    if "://" in raw:
        try:
            host = (urllib.parse.urlparse(raw).hostname or "").strip().lower()
        except Exception:
            host = ""
    else:
        host = raw.lower().split("/")[0].split(":")[0].strip()
    if host.startswith("www."):
        host = host[4:]
    return host


_FAVICON_PALETTE: tuple[str, ...] = (
    "#2563EB", "#10B981", "#8B5CF6", "#F59E0B",
    "#EF4444", "#06B6D4", "#EC4899", "#14B8A6",
)


class FaviconCache:
    """Cache disque + mémoire des favicons (PNG 18×18) avec badges initiaux de repli."""

    def __init__(self, cache_dir: Optional[Path] = None, size: int = 18) -> None:
        self._dir = Path(cache_dir) if cache_dir is not None else get_favicons_dir()
        self._size = int(size)
        self._mem_images: dict[str, Any] = {}
        self._fallback_images: dict[str, Any] = {}
        self._in_flight: set[str] = set()
        self._lock = threading.Lock()

    @property
    def cache_dir(self) -> Path:
        return self._dir

    def host_path(self, url_or_host: str) -> Optional[Path]:
        host = _normalize_favicon_host(url_or_host)
        if not host:
            return None
        digest = hashlib.sha1(host.encode("utf-8")).hexdigest()[:16]
        return self._dir / f"{digest}.png"

    def _badge_letter_and_color(self, host: str) -> tuple[str, str]:
        clean = host
        for prefix in ("web.", "m.", "app."):
            if clean.startswith(prefix) and len(clean) > len(prefix):
                clean = clean[len(prefix):]
        letter = (clean[:1] or "?").upper()
        idx = int(hashlib.sha1(host.encode("utf-8")).hexdigest()[:4], 16) % len(_FAVICON_PALETTE)
        return letter, _FAVICON_PALETTE[idx]

    def build_fallback_pil(self, url_or_host: str) -> Any:
        from PIL import Image, ImageDraw, ImageFont

        host = _normalize_favicon_host(url_or_host) or "?"
        letter, bg_hex = self._badge_letter_and_color(host)
        scale = 2
        s = self._size * scale
        img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.rounded_rectangle((0, 0, s - 1, s - 1), radius=max(4, s // 4), fill=bg_hex)
        font: Any = None
        for fpath in ("arialbd.ttf", "arial.ttf", "DejaVuSans-Bold.ttf"):
            try:
                font = ImageFont.truetype(fpath, int(s * 0.58))
                break
            except Exception:
                continue
        if font is None:
            font = ImageFont.load_default()
        try:
            bbox = draw.textbbox((0, 0), letter, font=font)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
            tx = (s - tw) / 2 - bbox[0]
            ty = (s - th) / 2 - bbox[1]
        except Exception:
            tx, ty = s * 0.3, s * 0.18
        draw.text((tx, ty), letter, fill="#FFFFFF", font=font)
        return img.resize((self._size, self._size), Image.LANCZOS)

    def get_fallback_badge(self, url_or_host: str) -> Any:
        host = _normalize_favicon_host(url_or_host) or "?"
        if host in self._fallback_images:
            return self._fallback_images[host]
        pil_img = self.build_fallback_pil(host)
        if ctk is not None:
            ctk_img = ctk.CTkImage(light_image=pil_img, dark_image=pil_img, size=(self._size, self._size))
            self._fallback_images[host] = ctk_img
            return ctk_img
        return pil_img

    def get_icon(self, url_or_host: str) -> Any:
        host = _normalize_favicon_host(url_or_host)
        if not host:
            return None
        if host in self._mem_images:
            return self._mem_images[host]
        p = self.host_path(host)
        if p is not None and p.is_file():
            try:
                from PIL import Image

                with Image.open(p) as im:
                    rgba = im.convert("RGBA").resize((self._size, self._size), Image.LANCZOS)
                if ctk is not None:
                    ctk_img = ctk.CTkImage(light_image=rgba, dark_image=rgba, size=(self._size, self._size))
                    self._mem_images[host] = ctk_img
                    return ctk_img
                return rgba
            except Exception:
                pass
        return self.get_fallback_badge(host)

    def has_cached_file(self, url_or_host: str) -> bool:
        p = self.host_path(url_or_host)
        return bool(p is not None and p.is_file())

    def fetch_async(
        self,
        url_or_host: str,
        favicon_uri: str = "",
        on_ready: Optional[Callable[[str], None]] = None,
        force: bool = False,
    ) -> None:
        host = _normalize_favicon_host(url_or_host)
        if not host:
            return
        p = self.host_path(host)
        if p is None:
            return
        if not force and p.is_file():
            return
        with self._lock:
            if host in self._in_flight:
                return
            self._in_flight.add(host)

        def _worker() -> None:
            import urllib.request

            candidates: list[str] = []
            if favicon_uri and str(favicon_uri).lower().startswith(("http://", "https://")):
                candidates.append(str(favicon_uri).strip())
            candidates.append(f"https://www.google.com/s2/favicons?sz=32&domain={urllib.parse.quote(host)}")
            saved = False
            try:
                from PIL import Image

                for cand in candidates:
                    try:
                        req = urllib.request.Request(
                            cand,
                            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
                        )
                        with urllib.request.urlopen(req, timeout=5) as resp:
                            data = resp.read(262144)
                        if not data:
                            continue
                        with Image.open(io.BytesIO(data)) as im:
                            rgba = im.convert("RGBA").resize((self._size, self._size), Image.LANCZOS)
                            self._dir.mkdir(parents=True, exist_ok=True)
                            tmp = p.with_name(f"{p.name}.{threading.get_ident()}.tmp")
                            rgba.save(tmp, format="PNG")
                            os.replace(tmp, p)
                        self._mem_images.pop(host, None)
                        saved = True
                        break
                    except Exception:
                        continue
            finally:
                with self._lock:
                    self._in_flight.discard(host)
            if saved and on_ready is not None:
                try:
                    on_ready(host)
                except Exception:
                    pass

        t = threading.Thread(target=_worker, name=f"nd-fav-{host[:12]}", daemon=True)
        t.start()


class PinnedTabsStore:
    """Persistance atomique et tolérante à la corruption des onglets épinglés non privés."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self._path = Path(path) if path is not None else get_pinned_tabs_path()

    @property
    def path(self) -> Path:
        return self._path

    def load(self) -> list[dict[str, str]]:
        if not self._path.is_file():
            return []
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("pinned_tabs.json corrompu ou illisible (%s), réinitialisation vide.", exc)
            return []
        if not isinstance(raw, list):
            return []
        result: list[dict[str, str]] = []
        seen_ids: set[str] = set()
        for item in raw:
            if not isinstance(item, dict):
                continue
            if item.get("private"):
                continue
            url = str(item.get("url") or "").strip()
            if not url.lower().startswith(("http://", "https://")):
                continue
            tid = str(item.get("id") or "").strip() or f"pin_{len(result) + 1}_{uuid.uuid4().hex[:6]}"
            if tid in seen_ids:
                tid = f"{tid}_{uuid.uuid4().hex[:4]}"
            seen_ids.add(tid)
            title = str(item.get("title") or _domain_fallback_title(url) or url).strip()[:120]
            result.append({"id": tid, "url": url, "title": title})
        return result

    def save(self, tabs_list: list[dict[str, Any]]) -> None:
        clean: list[dict[str, str]] = []
        for item in tabs_list:
            if not isinstance(item, dict):
                continue
            if not item.get("pinned") or item.get("private"):
                continue
            url = str(item.get("url") or "").strip()
            if not url.lower().startswith(("http://", "https://")):
                continue
            tid = str(item.get("id") or "").strip()
            if not tid:
                continue
            title = str(item.get("title") or _domain_fallback_title(url) or url).strip()[:120]
            clean.append({"id": tid, "url": url, "title": title})
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_name(f"{self._path.name}.tmp")
            tmp.write_text(json.dumps(clean, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self._path)
        except OSError as exc:
            logger.warning("Impossible d'enregistrer pinned_tabs.json : %s", exc)


def _setup_browser_file_logger() -> Path:
    """Attache un FileHandler UTF-8 dédié au logger `netdrop.browser` sans doublons."""
    log_path = get_browser_log_path()
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        resolved = str(log_path.resolve())
        for h in logger.handlers:
            if isinstance(h, logging.FileHandler) and str(Path(h.baseFilename).resolve()) == resolved:
                return log_path
        fh = logging.FileHandler(str(log_path), encoding="utf-8", delay=False)
        fh.setLevel(logging.INFO)
        fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        logger.addHandler(fh)
        logger.setLevel(logging.INFO)
    except Exception:
        pass
    return log_path


def _format_hresult(exc: Any) -> str:
    """Extrait le code HRESULT hexadécimal (ex. 0x8007139F) d'une exception COM/.NET."""
    if exc is None:
        return "0x00000000 (aucune exception)"
    hr_val = None
    try:
        raw_hr = getattr(exc, "HResult", None)
        if raw_hr is not None:
            hr_val = f"0x{(int(raw_hr) & 0xFFFFFFFF):08X}"
    except Exception:
        hr_val = None
    msg = str(exc)
    if not hr_val:
        m = re.search(r"0x[0-9A-Fa-f]{8}", msg)
        if m:
            hr_val = m.group(0).upper()
    if hr_val:
        return f"HRESULT={hr_val} | {msg}"
    return msg

if not _IS_BROWSER_WORKER:
    from ui_icons import (
        ACCENT,
        ACCENT_HOVER,
        ACCENT_LIGHT,
        ACCENT_SUBTLE,
        BG_DARK,
        BORDER,
        BORDER_HOVER,
        BORDER_LIGHT_TOP,
        CARD_ALT,
        CARD_BG,
        CARD_TOP,
        CYAN,
        FONT_FAMILY,
        GREEN,
        GREEN_HOVER,
        GREEN_LIGHT,
        GREEN_SUBTLE,
        HOVER_BG,
        INPUT_BG,
        ORANGE,
        ORANGE_SUBTLE,
        PURPLE,
        PURPLE_LIGHT,
        PURPLE_SUBTLE,
        RED,
        RED_HOVER,
        SURFACE,
        TEXT_PRIMARY,
        TEXT_SECONDARY,
        TEXT_WHITE,
        get_accent_icon,
        get_icon,
        make_3d_button_kwargs,
        style_scrollable_frame,
    )
else:
    BG_DARK = "#0B0F17"

# Chrome sombre plat & fluide façon Brave (sans boîtes lourdes ni bordures agressives)
_BRAVE_STRIP_BG = "#11131A"
_BRAVE_BAR_BG = "#1E222E"
_BRAVE_TAB_HOVER = "#181C26"
_BRAVE_TAB_BORDER = "#2F374B"
_BRAVE_OMNI_BG = "#12151E"
_BRAVE_OMNI_BORDER = "#2A3142"
_BRAVE_OMNI_FOCUS = "#3B82F6"
_BRAVE_DIVIDER = "#252B3B"
_BRAVE_HOVER = "#2A3142"
_BRAVE_TEXT_MUTED = "#94A3B8"
_BRAVE_BM_TEXT = "#CBD5E1"

HOME_SHORTCUTS: list[tuple[str, str, str]] = [
    ("YouTube", "https://www.youtube.com", "▶"),
    ("Facebook", "https://www.facebook.com", "f"),
    ("TikTok", "https://www.tiktok.com", "♪"),
    ("Google", "https://www.google.com", "G"),
    ("Anime-Sama", "https://anime-sama.tv", "★"),
]

VIDEO_HOST_RE = re.compile(
    r"(?:^|\.)(?:youtube\.com|youtu\.be|tiktok\.com|facebook\.com|fb\.watch|"
    r"instagram\.com|vimeo\.com|twitter\.com|x\.com|twitch\.tv|dailymotion\.com)$",
    re.IGNORECASE,
)

MEDIA_URL_RE = re.compile(
    r"(?:\.m3u8(?:\?|$|#)|\.mpd(?:\?|$|#)|/master\.m3u8|/index[^/?#]*\.m3u8|"
    r"/playlist\.m3u8|\.(?:mp4|webm|mov)(?:\?|$|#))",
    re.IGNORECASE,
)

IGNORE_SEGMENT_RE = re.compile(
    r"(?:\.ts(?:\?|$|#)|\.m4s(?:\?|$|#)|\.m4v(?:\?|$|#)|\.m4a(?:\?|$|#)|"
    r"/init\.mp4|googlevideo\.com/videoplayback|doubleclick\.net|googlesyndication|/ads/)",
    re.IGNORECASE,
)

MEDIA_CONTENT_TYPE_RE = re.compile(
    r"^(?:video/|audio/|application/vnd\.apple\.mpegurl|application/x-mpegurl|application/dash\+xml)",
    re.IGNORECASE,
)

MASTER_URL_RE = re.compile(r"/(?:master|playlist)\.m3u8", re.IGNORECASE)
FBCDN_VIDEO_HOST_RE = re.compile(r"^video[-.].*\.fbcdn\.net$", re.IGNORECASE)
FBCDN_SCONTENT_HOST_RE = re.compile(r"^scontent.*\.fbcdn\.net$", re.IGNORECASE)
FBCDN_EXTERNAL_HOST_RE = re.compile(r"^external\..*\.fbcdn\.net$", re.IGNORECASE)
FBCDN_ANY_HOST_RE = re.compile(r"(?:^|\.)fbcdn\.net$", re.IGNORECASE)
FB_PAGE_HOST_RE = re.compile(r"(?:^|\.)(?:facebook\.com|fb\.watch|fb\.com)$", re.IGNORECASE)
STATIC_ASSET_EXT_RE = re.compile(
    r"\.(?:jpe?g|png|webp|gif|svg|css|js|woff2?|ico|avif|bmp)(?:[?#]|$)",
    re.IGNORECASE,
)
IMAGE_PROXY_PATH_RE = re.compile(
    r"(?:/emg1/|/t13/|/t45\.|/t39\.|/t1\.|/t51\.|/images?/)",
    re.IGNORECASE,
)
FB_CANONICAL_VIDEO_RE = re.compile(
    r"(?:facebook\.com/(?:watch/?\?(?:.*&)?v=\d+|reel/\d+|[^/?#]+/videos/\d+|videos/\d+|permalink\.php\?|story\.php\?)|fb\.watch/[A-Za-z0-9_-]+)",
    re.IGNORECASE,
)
FB_SEARCH_OR_FEED_RE = re.compile(
    r"facebook\.com/(?:search(?:/|$|\?)|$|home\.php|\?)",
    re.IGNORECASE,
)
VIDEO_EXT_RE = re.compile(r"\.(?:mp4|webm|mov|m3u8|mpd)(?:[?#]|$)", re.IGNORECASE)


def is_facebook_url(url: str) -> bool:
    if not url:
        return False
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
        if host.startswith("www."):
            host = host[4:]
        return bool(FB_PAGE_HOST_RE.search(host))
    except Exception:
        return False


def is_facebook_canonical_video_url(url: str) -> bool:
    if not url or not re.match(r"^https?://", url, re.IGNORECASE):
        return False
    return bool(FB_CANONICAL_VIDEO_RE.search(str(url)))


def is_facebook_search_or_feed_url(url: str) -> bool:
    if not is_facebook_url(url):
        return False
    if is_facebook_canonical_video_url(url):
        return False
    return bool(FB_SEARCH_OR_FEED_RE.search(str(url)))


def is_image_or_proxy_url(url: str) -> bool:
    if not url or not re.match(r"^https?://", url, re.IGNORECASE):
        return False
    try:
        parsed = urllib.parse.urlparse(str(url))
        host = (parsed.hostname or "").lower()
        path = parsed.path or ""
        if FBCDN_EXTERNAL_HOST_RE.search(host):
            return True
        if IMAGE_PROXY_PATH_RE.search(path):
            return True
        if STATIC_ASSET_EXT_RE.search(path):
            return True
        # Vérifier aussi les paramètres proxy (&url=, &src=, &u=)
        for key, val in urllib.parse.parse_qsl(parsed.query, keep_blank_values=False):
            if key.lower() in ("url", "src", "u", "uri", "image", "img"):
                decoded = urllib.parse.unquote(val or "")
                if re.search(r"/images?/", decoded, re.IGNORECASE) or STATIC_ASSET_EXT_RE.search(decoded):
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
            if FBCDN_VIDEO_HOST_RE.search(host):
                return True
            if VIDEO_EXT_RE.search(path):
                return True
            if FBCDN_SCONTENT_HOST_RE.search(host) and re.search(r"/o1/v/t2/.*\.(?:mp4|webm|mov)$", path, re.IGNORECASE):
                return True
        except Exception:
            return False
        return False
    return False


def is_fbcdn_video_url(url: str, content_type: str = "") -> bool:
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
        if not FBCDN_ANY_HOST_RE.search(host):
            return False
        path = parsed.path or ""
        raw_ct = str(content_type or "").split(";", 1)[0].strip().lower()
        if FBCDN_VIDEO_HOST_RE.search(host):
            return bool(
                VIDEO_EXT_RE.search(path)
                or re.search(r"/o1/v/t2/", path, re.IGNORECASE)
                or re.search(r"/v/t42\.", path, re.IGNORECASE)
                or raw_ct.startswith("video/")
            )
        if FBCDN_SCONTENT_HOST_RE.search(host):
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


def is_fbcdn_dash_video_only(url: str) -> bool:
    if not is_fbcdn_video_url(url):
        return False
    low = (url or "").lower()
    try:
        parsed = urllib.parse.urlparse(url)
        params = urllib.parse.parse_qs(parsed.query)
        efg_vals = params.get("efg") or []
        efg_dec = ""
        if efg_vals:
            raw_efg = efg_vals[0]
            try:
                import base64
                pad = "=" * (-len(raw_efg) % 4)
                efg_dec = base64.urlsafe_b64decode(raw_efg + pad).decode("utf-8", errors="ignore").lower()
            except Exception:
                efg_dec = raw_efg.lower()
        if "progressive" in efg_dec:
            return False
        if "dash_" in efg_dec or ("_video" in efg_dec and "audio" not in efg_dec):
            return True
        if "bytestart" in params or "byteend" in params:
            return True
    except Exception:
        pass
    return "dash_" in low


def normalize_browser_input(raw: str) -> str:
    """Convertit une saisie barre d'adresse en URL ou recherche Google."""
    text = INVISIBLE_URL_CHARS_RE.sub("", str(raw or "")).strip()
    if not text:
        return "https://www.google.com"
    if text.lower().startswith("magnet:"):
        return text
    if re.match(r"^(?:https?|file)://", text, re.IGNORECASE):
        return text
    if text.lower().startswith("about:"):
        return text
    if " " not in text and (
        re.match(r"^(?:localhost|127\.0\.0\.1|\d{1,3}(?:\.\d{1,3}){3})(?::\d+)?(?:/.*)?$", text, re.IGNORECASE)
        or ("." in text and re.match(r"^[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?::\d+)?(?:/.*)?$", text))
    ):
        return f"https://{text}"
    return f"https://www.google.com/search?q={urllib.parse.quote_plus(text)}"


def _domain_fallback_title(url: str) -> str:
    """Retourne un titre lisible basé sur le domaine (ex. facebook.com -> Facebook)."""
    raw = str(url or "").strip()
    if not raw or raw.startswith(("about:", "data:")):
        return ""
    try:
        host = (urllib.parse.urlparse(raw).hostname or "").strip().lower()
    except Exception:
        return ""
    if host.startswith("www."):
        host = host[4:]
    if not host:
        return ""
    special = {
        "youtube.com": "YouTube",
        "youtu.be": "YouTube",
        "facebook.com": "Facebook",
        "fb.watch": "Facebook",
        "fb.com": "Facebook",
        "instagram.com": "Instagram",
        "tiktok.com": "TikTok",
        "google.com": "Google",
        "google.fr": "Google",
    }
    if host in special:
        return special[host]
    if host.endswith(".youtube.com"):
        return "YouTube"
    if host.endswith(".facebook.com"):
        return "Facebook"
    parts = host.split(".")
    base = parts[-2] if len(parts) >= 2 else parts[0]
    return base.replace("-", " ").title() if base else host


CUSTOM_NETWORK_ERROR_STATUSES: frozenset[str] = frozenset({
    "HostNameNotResolved",
    "CannotConnect",
    "ConnectionAborted",
    "ConnectionReset",
    "Disconnected",
    "Timeout",
    "ServerUnreachable",
    "RedirectFailed",
    "CertificateCommonNameIsIncorrect",
    "CertificateExpired",
    "CertificateIsInvalid",
    "CertificateRevoked",
    "ClientCertificateContainsErrors",
    "ErrorHttpInvalidServerResponse",
})

IGNORED_WEB_ERROR_STATUSES: frozenset[str] = frozenset({
    "",
    "Unknown",
    "OperationCanceled",
    "ValidAuthenticationCredentialsRequired",
    "ValidProxyAuthenticationRequired",
})

DEFAULT_CLEAN_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36 Edg/134.0.0.0"
)


def should_show_custom_error_page(
    web_error_status: Any,
    http_status_code: Any = 0,
    url: str = "",
) -> bool:
    """Retourne True uniquement pour les vraies erreurs réseau / DNS / SSL / connexion sans réponse HTTP serveur."""
    url_str = str(url or "").strip()
    if not url_str.lower().startswith(("http://", "https://")):
        return False
    try:
        http_code = int(http_status_code or 0)
    except (TypeError, ValueError):
        http_code = 0
    if http_code >= 200:
        return False
    status_name = str(web_error_status or "").strip()
    if status_name in IGNORED_WEB_ERROR_STATUSES:
        return False
    return status_name in CUSTOM_NETWORK_ERROR_STATUSES


def format_network_error_reason(web_error_status: Any) -> str:
    """Formate un message clair en français pour une vraie erreur réseau/DNS/SSL."""
    status_name = str(web_error_status or "").strip()
    if status_name == "HostNameNotResolved":
        return "Adresse introuvable (HostNameNotResolved)"
    if status_name in ("CannotConnect", "ServerUnreachable"):
        return f"Impossible de joindre le serveur ({status_name})"
    if status_name == "Disconnected":
        return "Aucune connexion Internet (Disconnected)"
    if status_name == "Timeout":
        return "Délai de connexion dépassé (Timeout)"
    if status_name in ("ConnectionReset", "ConnectionAborted"):
        return f"Connexion interrompue ({status_name})"
    if status_name.startswith("Certificate") or status_name == "ClientCertificateContainsErrors":
        return f"Certificat de sécurité invalide ({status_name})"
    if status_name == "ErrorHttpInvalidServerResponse":
        return "Réponse serveur invalide (ErrorHttpInvalidServerResponse)"
    return f"Erreur réseau : {status_name or 'échec de chargement'}"


DOWNLOADABLE_FILE_EXTENSIONS: frozenset[str] = frozenset({
    ".rar", ".zip", ".7z", ".tar", ".gz", ".bz2", ".xz", ".tgz",
    ".exe", ".msi", ".apk", ".iso", ".pkg", ".dmg", ".pdf",
    ".mp4", ".mkv", ".mov", ".webm", ".deb", ".rpm", ".bin", ".torrent",
})

DOWNLOAD_BINARY_MIME_TYPES: frozenset[str] = frozenset({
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


def is_downloadable_file_url(url: str) -> bool:
    """Retourne True si l'URL pointe directement vers un fichier téléchargeable (.rar, .zip, .exe, .iso, etc.)."""
    raw = str(url or "").strip()
    if not raw or not re.match(r"^https?://", raw, re.IGNORECASE):
        return False
    try:
        parsed = urllib.parse.urlparse(raw)
        path_unquoted = urllib.parse.unquote(parsed.path or "")
        ext = os.path.splitext(path_unquoted)[1].lower()
        if ext in DOWNLOADABLE_FILE_EXTENSIONS:
            return True
        for key, val in urllib.parse.parse_qsl(parsed.query, keep_blank_values=False):
            if key.lower() in ("filename", "file", "name", "download"):
                q_ext = os.path.splitext(urllib.parse.unquote(val or ""))[1].lower()
                if q_ext in DOWNLOADABLE_FILE_EXTENSIONS:
                    return True
    except Exception:
        return False
    return False


def is_download_response_headers(content_type: str = "", content_disposition: str = "") -> bool:
    """Retourne True si les en-têtes HTTP signalent un téléchargement de fichier binaire ou une pièce jointe."""
    cd = str(content_disposition or "").lower()
    if "attachment" in cd:
        return True
    raw_ct = str(content_type or "").split(";", 1)[0].strip().lower()
    return raw_ct in DOWNLOAD_BINARY_MIME_TYPES


def extract_download_filename(
    result_file_path: str = "",
    content_disposition: str = "",
    url: str = "",
) -> str:
    """Extrait le nom de fichier suggéré depuis ResultFilePath, Content-Disposition ou l'URL."""
    rfp = str(result_file_path or "").strip()
    if rfp:
        try:
            name = Path(rfp).name.strip()
            if name and name not in (".", ".."):
                return name
        except Exception:
            pass
    cd = str(content_disposition or "")
    if cd:
        m_star = re.search(r"filename\*\s*=\s*(?:UTF-8|utf-8)''([^;]+)", cd)
        if m_star:
            try:
                name = os.path.basename(urllib.parse.unquote(m_star.group(1).strip().strip('"'))).strip()
                if name:
                    return name
            except Exception:
                pass
        m_std = re.search(r'filename\s*=\s*"?([^";]+)"?', cd, re.IGNORECASE)
        if m_std:
            try:
                name = os.path.basename(m_std.group(1).strip().strip('"')).strip()
                if name:
                    return name
            except Exception:
                pass
    raw_u = str(url or "").strip()
    if raw_u:
        try:
            parsed = urllib.parse.urlparse(raw_u)
            name = os.path.basename(urllib.parse.unquote(parsed.path or "")).strip()
            if name:
                return name
        except Exception:
            pass
    return ""


def should_ignore_download_navigation_error(
    web_error_status: Any,
    url: str = "",
    *,
    download_recent: bool = False,
    last_download_url: str = "",
    content_type: str = "",
    content_disposition: str = "",
) -> bool:
    """Ignore ConnectionAborted / OperationCanceled déclenchés par un téléchargement direct de fichier."""
    status_name = str(web_error_status or "").strip()
    if status_name not in ("ConnectionAborted", "OperationCanceled"):
        return False
    if download_recent:
        return True
    u_clean = str(url or "").strip()
    last_clean = str(last_download_url or "").strip()
    if last_clean and u_clean and (u_clean == last_clean or u_clean.split("?", 1)[0] == last_clean.split("?", 1)[0]):
        return True
    if is_download_response_headers(content_type, content_disposition):
        return True
    if is_downloadable_file_url(u_clean):
        return True
    return False


def build_download_started_html(filename: str, url: str = "") -> str:
    """Page sobre affichée uniquement si un téléchargement direct a été ouvert dans le seul onglet vide."""
    import html as _html
    safe_name = _html.escape(str(filename or "Fichier"))
    safe_url = _html.escape(str(url or ""), quote=True)
    return f"""<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Téléchargement lancé dans NetDrop</title>
<style>
  body {{ margin:0; min-height:100vh; display:flex; align-items:center; justify-content:center;
         background:#0B0F17; color:#F1F5F9; font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif; }}
  .card {{ max-width:480px; width:90%; background:#121826; border:1px solid #1E293B; border-radius:14px;
           padding:28px; box-shadow:0 16px 40px rgba(0,0,0,0.45); }}
  h1 {{ margin:0 0 10px; font-size:20px; font-weight:700; color:#F1F5F9; }}
  .fname {{ font-size:14px; font-weight:600; color:#60A5FA; word-break:break-all; margin-bottom:10px; }}
  p {{ margin:0; font-size:12px; line-height:1.5; color:#94A3B8; word-break:break-all; }}
</style>
</head>
<body>
  <div class="card">
    <h1>Téléchargement lancé dans NetDrop</h1>
    <div class="fname">{safe_name}</div>
    <p>{safe_url}</p>
  </div>
</body>
</html>"""


def sanitize_webview_user_agent(raw_ua: str) -> str:
    """Retourne un User-Agent Chromium/Edge Windows propre sans marqueur d'automatisation ni chaîne tronquée."""
    ua = re.sub(r"\s+", " ", str(raw_ua or "").strip())
    if not ua or "Mozilla/5.0" not in ua or "Chrome/" not in ua:
        return DEFAULT_CLEAN_USER_AGENT
    cleaned = ua.replace("HeadlessChrome/", "Chrome/")
    cleaned = re.sub(r";\s*wv(?=\))", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*(?:WebView2?|pywebview[^\s]*|NetDrop[^\s]*)", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if "Mozilla/5.0" not in cleaned or "Chrome/" not in cleaned or "Safari/537.36" not in cleaned:
        return DEFAULT_CLEAN_USER_AGENT
    return cleaned


def build_error_html(failed_url: str, reason: str = "") -> str:
    """Page d'erreur sombre intégrée avec bouton Réessayer (zéro emoji, zéro mention d'IA)."""
    import html as _html
    safe_url = _html.escape(str(failed_url or ""), quote=True)
    safe_js_url = json.dumps(str(failed_url or ""))
    safe_reason = _html.escape(str(reason or "Impossible de charger la page."))
    return f"""<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Erreur de chargement</title>
<style>
  body {{ margin:0; min-height:100vh; display:flex; align-items:center; justify-content:center;
         background:#0B0F17; color:#F1F5F9; font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif; }}
  .card {{ max-width:460px; width:90%; background:#121826; border:1px solid #1E293B; border-radius:14px;
           padding:28px; box-shadow:0 16px 40px rgba(0,0,0,0.45); }}
  h1 {{ margin:0 0 8px; font-size:20px; font-weight:700; color:#F1F5F9; }}
  p {{ margin:0 0 12px; font-size:13px; line-height:1.5; color:#94A3B8; word-break:break-all; }}
  .err {{ font-size:12px; color:#FCA5A5; background:#2A1215; border:1px solid #7F1D1D; border-radius:8px; padding:8px 10px; margin-bottom:16px; }}
  button {{ height:38px; padding:0 18px; border:none; border-radius:10px; background:#3B82F6; color:#FFFFFF;
            font-size:13px; font-weight:700; cursor:pointer; }}
  button:hover {{ background:#2563EB; }}
</style>
</head>
<body>
  <div class="card">
    <h1>Page inaccessible</h1>
    <p>{safe_url}</p>
    <div class="err">{safe_reason}</div>
    <button id="retry-btn" type="button">Réessayer</button>
  </div>
  <script>
    document.getElementById("retry-btn").addEventListener("click", function() {{
      var target = {safe_js_url};
      try {{
        if (window.chrome && window.chrome.webview && typeof window.chrome.webview.postMessage === "function") {{
          window.chrome.webview.postMessage(JSON.stringify({{
            __netdrop: true,
            type: "retry_navigation",
            url: target
          }}));
          return;
        }}
      }} catch (_e) {{}}
      location.href = target;
    }});
  </script>
</body>
</html>"""


def is_known_video_platform(url: str) -> bool:
    if not url:
        return False
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
        if host.startswith("www."):
            host = host[4:]
        return bool(VIDEO_HOST_RE.search(host))
    except Exception:
        return False


def is_supported_video_page_url(url: str) -> bool:
    """Retourne True uniquement pour une vraie page vidéo supportée (pas l'accueil YouTube ni la recherche)."""
    raw = str(url or "").strip()
    if not raw:
        return False
    try:
        parsed = urllib.parse.urlparse(raw)
    except Exception:
        return False
    if parsed.scheme.lower() not in ("http", "https"):
        return False
    host = (parsed.hostname or "").strip().lower()
    if host.startswith("www."):
        host = host[4:]
    path = (parsed.path or "").strip()
    path_low = path.lower()
    qs = urllib.parse.parse_qs(parsed.query or "")

    # YouTube (/watch?v=..., /shorts/..., /live/...)
    if host in ("youtube.com", "m.youtube.com", "music.youtube.com"):
        if path_low == "/watch":
            return bool(any(str(x).strip() for x in (qs.get("v") or [])))
        if re.match(r"^/(?:shorts|live)/[^/]+", path, re.IGNORECASE):
            return True
        return False
    if host == "youtu.be":
        return bool(path.strip("/"))

    # TikTok (/@.../video/<id>, /video/<id>, vm/vt.tiktok.com/...)
    if host in ("tiktok.com", "m.tiktok.com"):
        return bool(re.match(r"^/(?:@[^/]+/)?video/\d+", path, re.IGNORECASE))
    if host in ("vm.tiktok.com", "vt.tiktok.com"):
        return bool(path.strip("/"))

    # Facebook (/videos/..., /reel/..., /watch?v=..., /watch/?v=..., fb.watch/...)
    if host in ("facebook.com", "m.facebook.com", "web.facebook.com"):
        if re.search(r"/(?:videos|reel|reels)/[^/]+", path, re.IGNORECASE):
            return True
        if path_low.rstrip("/") == "/watch" and any(str(x).strip() for x in (qs.get("v") or [])):
            return True
        return False
    if host == "fb.watch":
        return bool(path.strip("/"))

    # Instagram (/reel/..., /reels/..., /p/..., /tv/...)
    if host in ("instagram.com", "m.instagram.com"):
        return bool(re.match(r"^/(?:reels?|p|tv)/[^/]+", path, re.IGNORECASE))

    return False


def should_show_floating_download_button(url: str, has_direct_stream: bool = False) -> bool:
    """Source unique de vérité pour afficher le bouton flottant Télécharger (flux direct OU page vidéo)."""
    return bool(has_direct_stream) or is_supported_video_page_url(url)


def is_valid_floating_overlay_rect(
    x: int,
    y: int,
    bw: int,
    bh: int,
    *,
    host_x: int,
    host_y: int,
    host_w: int,
    host_h: int,
    sidebar_right: Optional[int] = None,
    toolbar_bottom: Optional[int] = None,
) -> bool:
    """Vérifie qu'un overlay flottant reste strictement dans la zone WebView2 valide."""
    if bw <= 0 or bh <= 0 or host_w < 160 or host_h < 80:
        return False
    if host_x <= 0 and host_y <= 0 and host_w <= 200:
        return False
    if x < host_x or (x + bw) > (host_x + host_w):
        return False
    if y < host_y or (y + bh) > (host_y + host_h):
        return False
    if sidebar_right is not None and x <= sidebar_right:
        return False
    if toolbar_bottom is not None and y <= toolbar_bottom:
        return False
    return True


def resolve_floating_button_state(
    url: str,
    has_direct_stream: bool = False,
    dismissed_url: str = "",
    visible: bool = True,
    native_overlay: bool = False,
) -> dict[str, Any]:
    """Garantit un UNIQUE bouton flottant actif (0 ou 1, jamais 2), même avec URL YouTube + flux détecté."""
    clean_url = str(url or "").strip()
    eligible = bool(visible) and should_show_floating_download_button(clean_url, has_direct_stream=has_direct_stream)
    if eligible and dismissed_url and str(dismissed_url).strip() == clean_url:
        eligible = False
    show_native = bool(eligible and native_overlay)
    show_dom = bool(eligible and not native_overlay)
    return {
        "show_native": show_native,
        "show_dom": show_dom,
        "active_count": int(show_native) + int(show_dom),
        "target_url": clean_url if eligible else "",
    }


def _format_shield_stats(stats: Optional[dict[str, Any]] = None) -> tuple[str, str, str]:
    s = stats if isinstance(stats, dict) else {}
    blocked = max(0, int(s.get("blocked") or 0))
    saved_mb = float(s.get("saved_mb") if s.get("saved_mb") is not None else (blocked * 0.012))
    saved_min = float(s.get("saved_min") if s.get("saved_min") is not None else (blocked * 0.0008))
    blocked_str = f"{blocked:,}".replace(",", " ")
    if saved_mb >= 1024:
        bw_str = f"{saved_mb / 1024:.1f} Go".replace(".", ",")
    else:
        bw_str = f"{saved_mb:.1f} Mo".replace(".", ",")
    if saved_min >= 60:
        t_str = f"{saved_min / 60:.1f} h".replace(".", ",")
    elif saved_min >= 1:
        t_str = f"{int(round(saved_min))} min"
    else:
        t_str = f"{int(round(saved_min * 60))} s"
    return blocked_str, bw_str, t_str


def build_home_html(private: bool = False, stats: Optional[dict[str, Any]] = None) -> str:
    """Page d'accueil épurée façon Brave (tuiles rapides, recherche centrée, statistiques bouclier)."""
    tiles = []
    for label, url, icon in HOME_SHORTCUTS:
        host = urllib.parse.urlparse(url).hostname or label
        tiles.append(
            f'<a class="tile" href="{url}" title="{host}">'
            f'<div class="tile-icon">{icon}</div>'
            f'<div class="tile-label">{label}</div>'
            f"</a>"
        )
    tiles_html = "\n".join(tiles)
    blocked_str, bw_str, t_str = _format_shield_stats(stats)
    mode_badge = (
        '<div class="priv-badge">Navigation privée active — aucun historique ni cookie enregistré</div>'
        if private
        else ""
    )
    if private:
        bg_layers = (
            "radial-gradient(62% 52% at 22% 18%, rgba(124, 58, 237, 0.34) 0%, transparent 62%),"
            "radial-gradient(58% 52% at 82% 84%, rgba(79, 70, 229, 0.28) 0%, transparent 60%),"
            "linear-gradient(155deg, #0D0B18 0%, #130F24 52%, #0B0D17 100%)"
        )
    else:
        bg_layers = (
            "radial-gradient(58% 48% at 18% 22%, rgba(168, 85, 247, 0.24) 0%, transparent 64%),"
            "radial-gradient(56% 52% at 82% 18%, rgba(37, 99, 235, 0.24) 0%, transparent 64%),"
            "radial-gradient(68% 54% at 52% 88%, rgba(14, 116, 144, 0.16) 0%, transparent 66%),"
            "linear-gradient(155deg, #0C0E18 0%, #141628 48%, #0B0F1A 100%)"
        )
    stats_card_html = (
        ""
        if private
        else f"""<div class="stats-card">
      <div class="stats-title">Statistiques NetDrop</div>
      <div class="stats-row">
        <div class="stat">
          <div class="stat-val accent-orange">{blocked_str}</div>
          <div class="stat-lbl">Traqueurs et pubs bloqués</div>
        </div>
        <div class="stat">
          <div class="stat-val accent-purple">{bw_str}</div>
          <div class="stat-lbl">Bande passante économisée</div>
        </div>
        <div class="stat">
          <div class="stat-val accent-light">{t_str}</div>
          <div class="stat-lbl">Temps gagné</div>
        </div>
      </div>
    </div>"""
    )
    placeholder = "Rechercher en navigation privée ou saisir une URL…" if private else "Rechercher sur Google ou saisir une URL…"
    return f"""<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>{"Onglet privé" if private else "Nouvel onglet"}</title>
<style>
  * {{ box-sizing: border-box; }}
  @keyframes ndFadeIn {{
    from {{ opacity: 0; transform: translateY(6px); }}
    to {{ opacity: 1; transform: translateY(0); }}
  }}
  html, body {{
    margin: 0; padding: 0; width: 100%; height: 100%; min-height: 100%;
    overflow-x: clip; overflow-y: auto;
    background: {bg_layers};
    background-attachment: fixed;
    color: #f8fafc;
    font-family: "Segoe UI Variable", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    -webkit-font-smoothing: antialiased;
  }}
  .page {{
    width: 100%; min-height: 100vh; padding: 48px 24px 32px;
    display: flex; flex-direction: column; align-items: center; justify-content: space-between;
    animation: ndFadeIn 200ms cubic-bezier(0.22, 1, 0.36, 1) both;
  }}
  .top-group {{
    width: 100%; max-width: 760px; display: flex; flex-direction: column; align-items: center;
  }}
  .priv-badge {{
    display: inline-block; margin-bottom: 22px; padding: 6px 14px; border-radius: 999px;
    background: rgba(139, 92, 246, 0.18); border: 1px solid rgba(167, 139, 250, 0.42);
    color: #e9d5ff; font-size: 12px; backdrop-filter: blur(12px);
  }}
  .tiles {{
    display: flex; flex-wrap: wrap; justify-content: center; gap: 18px;
    margin-bottom: 34px;
  }}
  .tile {{
    width: 76px; text-decoration: none; color: #e2e8f0;
    display: flex; flex-direction: column; align-items: center; gap: 7px;
    transition: transform 150ms cubic-bezier(0.22, 1, 0.36, 1);
  }}
  .tile:hover {{ transform: translateY(-2px); color: #ffffff; }}
  .tile-icon {{
    width: 50px; height: 50px; border-radius: 14px;
    display: flex; align-items: center; justify-content: center;
    background: rgba(255, 255, 255, 0.10);
    backdrop-filter: blur(16px); -webkit-backdrop-filter: blur(16px);
    border: 1px solid rgba(255, 255, 255, 0.14);
    color: #f8fafc; font-size: 20px; font-weight: 700;
    box-shadow: 0 8px 22px rgba(0, 0, 0, 0.28);
    transition: background 160ms ease, border-color 160ms ease, box-shadow 160ms ease;
  }}
  .tile:hover .tile-icon {{
    background: rgba(255, 255, 255, 0.17);
    border-color: rgba(255, 255, 255, 0.28);
    box-shadow: 0 10px 26px rgba(0, 0, 0, 0.36);
  }}
  .tile-label {{
    font-size: 11.5px; font-weight: 500; max-width: 74px;
    overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
    text-shadow: 0 1px 4px rgba(0, 0, 0, 0.5);
  }}
  .search-form {{
    display: flex; align-items: center; gap: 10px;
    width: 100%; max-width: 460px; height: 44px; padding: 0 16px;
    border-radius: 999px;
    background: rgba(15, 19, 30, 0.72);
    backdrop-filter: blur(16px); -webkit-backdrop-filter: blur(16px);
    border: 1px solid rgba(255, 255, 255, 0.14);
    box-shadow: 0 10px 30px rgba(0, 0, 0, 0.35);
    transition: border-color 160ms ease, background 160ms ease, box-shadow 160ms ease;
  }}
  .search-form:focus-within {{
    background: rgba(18, 22, 34, 0.90);
    border-color: rgba(96, 165, 250, 0.70);
    box-shadow: 0 0 0 3px rgba(59, 130, 246, 0.22), 0 12px 32px rgba(0, 0, 0, 0.42);
  }}
  .shield-dot {{
    width: 18px; height: 18px; border-radius: 6px; flex-shrink: 0;
    background: linear-gradient(135deg, #3B82F6 0%, #8B5CF6 100%);
    display: inline-flex; align-items: center; justify-content: center;
    font-size: 10px; font-weight: 800; color: #fff;
  }}
  .search-form input {{
    flex: 1; border: none; background: transparent; color: #f8fafc;
    font-size: 13.5px; outline: none;
  }}
  .search-form input::placeholder {{ color: #94a3b8; }}
  .stats-card {{
    width: 100%; max-width: 470px; margin-top: 28px;
    padding: 16px 22px; border-radius: 16px;
    background: rgba(18, 20, 32, 0.66);
    backdrop-filter: blur(18px); -webkit-backdrop-filter: blur(18px);
    border: 1px solid rgba(255, 255, 255, 0.12);
    box-shadow: 0 12px 34px rgba(0, 0, 0, 0.36);
  }}
  .stats-title {{
    font-size: 12px; font-weight: 600; color: #cbd5e1; margin-bottom: 12px; letter-spacing: 0.2px;
  }}
  .stats-row {{
    display: grid; grid-template-columns: repeat(3, 1fr); gap: 14px;
  }}
  .stat-val {{
    font-size: 20px; font-weight: 700; letter-spacing: -0.3px; margin-bottom: 2px;
  }}
  .accent-orange {{ color: #FB923C; }}
  .accent-purple {{ color: #C084FC; }}
  .accent-light {{ color: #F1F5F9; }}
  .stat-lbl {{
    font-size: 11px; color: #94a3b8; line-height: 1.3;
  }}
  .tip {{
    margin-top: 18px; color: rgba(203, 213, 225, 0.58); font-size: 11px; text-align: center;
  }}
</style>
</head>
<body>
  <div class="page">
    <div class="top-group">
      {mode_badge}
      <div class="tiles">{tiles_html}</div>
      <form class="search-form" onsubmit="var q=document.getElementById('q').value.trim(); if(!q) return false; location.href=/^https?:\\/\\//i.test(q)?q:'https://www.google.com/search?q='+encodeURIComponent(q); return false;">
        <span class="shield-dot">N</span>
        <input id="q" type="text" placeholder="{placeholder}" autofocus />
      </form>
    </div>
    <div>
      {stats_card_html}
      <div class="tip">Ctrl+T nouvel onglet • Ctrl+W fermer • Ctrl+Shift+T rouvrir • Ctrl+L URL • F11 plein écran</div>
    </div>
  </div>
</body>
</html>
"""


def _detect_stream_kind(url: str, content_type: str = "") -> str:
    low = (url or "").lower()
    ct = (content_type or "").lower()
    if ".m3u8" in low or "mpegurl" in ct:
        return "hls"
    if ".mpd" in low or "dash+xml" in ct:
        return "dash"
    if re.search(r"\.(?:mp4|webm|mov)(?:[?#]|$)", low) or "video/mp4" in ct or "video/webm" in ct or is_fbcdn_video_url(url):
        return "direct"
    return ""


def _score_stream(url: str, kind: str, is_master: bool = False, is_dash: bool = False) -> int:
    low = (url or "").lower()
    if kind == "hls" or ".m3u8" in low:
        if is_master or MASTER_URL_RE.search(low):
            return 110
        if re.search(r"/(?:index[^/?#]*|chunklist[^/?#]*)\.m3u8", low):
            return 100
        return 90
    if kind == "dash" or ".mpd" in low:
        return 85
    if kind == "direct":
        if is_dash:
            return 40
        if is_fbcdn_video_url(url):
            return 78
        return 70
    return 0


def _clean_page_title(raw_title: str) -> str:
    t = re.sub(r"^\(\d+\)\s*", "", str(raw_title or "").strip()).strip()
    if re.fullmatch(r"(?:embed|player|video|index|master|playlist)", t, re.IGNORECASE):
        return ""
    return t


class StreamTracker:
    """Suit les flux vidéo interceptés indépendamment pour chaque onglet."""

    def __init__(self, max_entries: int = 30) -> None:
        self._max_entries = max_entries
        self._lock = threading.Lock()
        self._entries: dict[str, dict[str, Any]] = {}
        self.page_url: str = ""
        self.page_title: str = ""

    def reset_for_page(self, page_url: str) -> None:
        with self._lock:
            self._entries.clear()
            self.page_url = str(page_url or "")
            self.page_title = ""

    def set_page_title(self, title: str) -> None:
        clean = _clean_page_title(title)
        if clean:
            with self._lock:
                self.page_title = clean

    def record(
        self,
        url: str,
        content_type: str = "",
        referer: str = "",
        user_agent: str = "",
        is_master: bool = False,
        cookie: str = "",
    ) -> Optional[dict[str, Any]]:
        clean_url = str(url or "").strip()
        if not clean_url or not re.match(r"^https?://", clean_url, re.IGNORECASE):
            return None
        stripped_url = strip_partial_byte_params(clean_url)
        if is_image_or_proxy_url(clean_url):
            with self._lock:
                self._entries.pop(clean_url, None)
                self._entries.pop(stripped_url, None)
            return None
        ct_ok = is_allowed_media_content_type(content_type, clean_url)
        if ct_ok is False:
            with self._lock:
                self._entries.pop(clean_url, None)
                self._entries.pop(stripped_url, None)
            return None
        if IGNORE_SEGMENT_RE.search(clean_url):
            return None
        if (
            not MEDIA_URL_RE.search(clean_url)
            and not is_fbcdn_video_url(clean_url, content_type)
            and ct_ok is not True
        ):
            return None
        kind = _detect_stream_kind(clean_url, content_type)
        if not kind:
            return None
        is_dash = kind == "direct" and is_fbcdn_dash_video_only(clean_url)
        store_url = stripped_url if (kind == "direct" and is_fbcdn_video_url(clean_url, content_type)) else clean_url
        with self._lock:
            prev = self._entries.get(store_url) or {}
            eff_master = bool(is_master or prev.get("is_master") or (kind == "hls" and MASTER_URL_RE.search(store_url)))
            eff_dash = bool(is_dash and prev.get("is_dash", True)) if prev else is_dash
            score = max(int(prev.get("score") or 0), _score_stream(store_url, kind, eff_master, eff_dash))
            eff_ref = str(referer or prev.get("referer") or self.page_url or "").strip()
            eff_ua = str(user_agent or prev.get("user_agent") or "").strip()
            eff_cookie = str(cookie or prev.get("cookie") or "").strip()
            entry = {
                "url": store_url,
                "kind": kind,
                "is_master": eff_master,
                "is_dash": eff_dash,
                "score": score,
                "referer": eff_ref,
                "user_agent": eff_ua,
                "cookie": eff_cookie,
                "timestamp": time.time(),
            }
            self._entries[store_url] = entry
            if len(self._entries) > self._max_entries:
                ordered = sorted(
                    self._entries.values(),
                    key=lambda x: (x["score"], x["timestamp"]),
                    reverse=True,
                )[: self._max_entries]
                self._entries = {e["url"]: e for e in ordered}
            return dict(entry)

    def get_best(self) -> Optional[dict[str, Any]]:
        with self._lock:
            if not self._entries:
                return None
            ordered = sorted(
                self._entries.values(),
                key=lambda x: (x["score"], x["timestamp"]),
                reverse=True,
            )
            return dict(ordered[0])

    def get_hls_pair(self) -> tuple[Optional[dict[str, Any]], Optional[dict[str, Any]]]:
        with self._lock:
            master: Optional[dict[str, Any]] = None
            media: Optional[dict[str, Any]] = None
            for item in self._entries.values():
                if item["kind"] != "hls":
                    continue
                if item["is_master"] or MASTER_URL_RE.search(item["url"]):
                    if master is None or item["timestamp"] >= master["timestamp"]:
                        master = dict(item)
                else:
                    if media is None or item["timestamp"] >= media["timestamp"]:
                        media = dict(item)
            return master, media

    def purge(self, url: str) -> None:
        clean_url = str(url or "").strip()
        if not clean_url:
            return
        stripped = strip_partial_byte_params(clean_url)
        with self._lock:
            self._entries.pop(clean_url, None)
            self._entries.pop(stripped, None)

    def resolve_download_payload(
        self,
        explicit_url: str = "",
        explicit_title: str = "",
        explicit_referer: str = "",
        explicit_post_url: str = "",
    ) -> dict[str, Any]:
        with self._lock:
            page_url = self.page_url
            page_title = self.page_title
        eff_page = explicit_referer or page_url
        eff_post = str(explicit_post_url or "").strip()
        if eff_post and not is_facebook_canonical_video_url(eff_post):
            eff_post = ""
        eff_title = _clean_page_title(explicit_title) or _clean_page_title(page_title)
        is_fb = is_facebook_url(eff_page) or is_facebook_url(explicit_url) or bool(eff_post)
        known_platform = is_known_video_platform(eff_page) or is_known_video_platform(explicit_url)

        best = self.get_best() if (not known_platform or is_fb) else None
        master, media = (None, None) if known_platform else self.get_hls_pair()

        headers: dict[str, str] = {}
        if is_fb:
            # Sur une page de recherche / fil Facebook avec permalien canonique extrait autour de la carte <video>,
            # privilégier l'URL canonique du post vidéo pour yt-dlp (évite de prendre la mauvaise vidéo ou un flux fragmenté)
            on_search_feed = is_facebook_search_or_feed_url(eff_page)
            ref = str((best or {}).get("referer") or eff_page or "").strip()
            ua = str((best or {}).get("user_agent") or "").strip()
            ck = str((best or {}).get("cookie") or "").strip()
            if ref:
                headers["Referer"] = ref
            if ua:
                headers["User-Agent"] = ua
            if ck:
                headers["Cookie"] = ck
            canonical_page = eff_post or eff_page
            explicit_clean = str(explicit_url or "").strip()
            if on_search_feed and eff_post:
                if is_fbcdn_video_url(explicit_clean) and not is_fbcdn_dash_video_only(explicit_clean):
                    return {
                        "url": strip_partial_byte_params(explicit_clean),
                        "master_url": "",
                        "media_url": "",
                        "title": eff_title,
                        "referer": ref,
                        "user_agent": ua,
                        "page_url": eff_post,
                        "http_headers": headers,
                        "source": "inapp_browser",
                    }
                return {
                    "url": eff_post,
                    "master_url": "",
                    "media_url": "",
                    "title": eff_title,
                    "referer": ref,
                    "user_agent": ua,
                    "page_url": eff_post,
                    "http_headers": headers,
                    "source": "inapp_browser",
                }
            if best and not best.get("is_dash") and not is_image_or_proxy_url(best["url"]):
                return {
                    "url": strip_partial_byte_params(best["url"]),
                    "master_url": "",
                    "media_url": "",
                    "title": eff_title,
                    "referer": ref,
                    "user_agent": ua,
                    "page_url": canonical_page,
                    "http_headers": headers,
                    "source": "inapp_browser",
                }
            target_url = eff_post or (
                explicit_clean
                if (explicit_clean and not is_image_or_proxy_url(explicit_clean))
                else canonical_page
            )
            return {
                "url": target_url,
                "master_url": "",
                "media_url": "",
                "title": eff_title,
                "referer": ref,
                "user_agent": ua,
                "page_url": canonical_page,
                "http_headers": headers,
                "source": "inapp_browser",
            }

        if best and not is_fb:
            primary = master or best
            ref = str(primary.get("referer") or best.get("referer") or eff_page or "").strip()
            ua = str(primary.get("user_agent") or best.get("user_agent") or "").strip()
            if ref:
                headers["Referer"] = ref
            if ua:
                headers["User-Agent"] = ua
            return {
                "url": primary["url"],
                "master_url": master["url"] if master else "",
                "media_url": media["url"] if media else "",
                "title": eff_title,
                "referer": ref,
                "user_agent": ua,
                "page_url": eff_page,
                "http_headers": headers,
                "source": "inapp_browser",
            }

        target_url = str(explicit_url or page_url or "").strip()
        if eff_page:
            headers["Referer"] = eff_page
        return {
            "url": target_url,
            "master_url": "",
            "media_url": "",
            "title": eff_title,
            "referer": eff_page,
            "user_agent": "",
            "page_url": eff_page,
            "http_headers": headers,
            "source": "inapp_browser",
        }


INJECTED_DETECTOR_JS = r"""
(function() {
  if (window.__netdropInAppInstalled) return;
  // Ne jamais modifier fetch / XMLHttpRequest ni injecter de DOM sur les contextes de vérification / CAPTCHA
  try {
    var _ch = (location.hostname || "").toLowerCase();
    var _cp = (location.pathname || "").toLowerCase();
    if (
      /(?:^|\.)whatsapp\.com$/i.test(_ch) ||
      /(?:^|\.)(?:gstatic\.com|recaptcha\.net|challenges\.cloudflare\.com|hcaptcha\.com|js\.stripe\.com|arkoselabs\.com|funcaptcha\.com)$/i.test(_ch) ||
      (/(?:^|\.)cloudflare\.com$/i.test(_ch) && /^\/cdn-cgi(?:\/|$)/i.test(_cp)) ||
      /^\/cdn-cgi\/(?:challenge-platform|bm)(?:\/|$)/i.test(_cp) ||
      (/(?:^|\.)google\.[a-z.]+$/i.test(_ch) && /^\/(?:sorry|recaptcha)(?:\/|$|\?)/i.test(_cp))
    ) {
      return;
    }
  } catch (_e) {}
  window.__netdropInAppInstalled = true;

  var BTN_ID = "netdrop-inapp-float-btn";
  var TOAST_ID = "netdrop-inapp-toast";
  var dismissed = false;
  var lastHref = location.href;
  var MEDIA_RE = /(?:\.m3u8(?:\?|$|#)|\.mpd(?:\?|$|#)|\/master\.m3u8|\/index[^/?#]*\.m3u8|\.(?:mp4|webm|mov)(?:\?|$|#))/i;
  var IGNORE_RE = /(?:\.ts(?:\?|$|#)|\.m4s(?:\?|$|#)|\/init\.mp4|googlevideo\.com\/videoplayback|doubleclick\.net|googlesyndication|\/ads\/)/i;
  var IMG_PROXY_RE = /(?:external\.[^/]*\.fbcdn\.net|\/emg1\/|\/t13\/|\/t45\.|\/t39\.|\/t1\.|\/t51\.|\/images?\/|\.(?:jpe?g|png|webp|gif|svg|ico|avif|bmp)(?:[?#&]|$))/i;
  var FB_CANONICAL_RE = /(?:facebook\.com\/(?:watch\/?\?(?:.*&)?v=\d+|reel\/\d+|[^/?#]+\/videos\/\d+|videos\/\d+|permalink\.php\?|story\.php\?)|fb\.watch\/[A-Za-z0-9_-]+)/i;
  var detectedUrls = new Set();
  var lastInteractedVideo = null;

  var IS_TOP = false;
  try { IS_TOP = (window === window.top); } catch (_e) { IS_TOP = false; }
  var IS_YOUTUBE = /(?:^|\.)(?:youtube\.com|youtu\.be)$/i.test((location.hostname || "").toLowerCase());
  var btnState = "idle";
  var btnResetTimer = null;
  var moTimer = null;
  var floatLabelEl = null;
  var _ndAnchorHost = null;

  function showToast(msg, isError) {
    try {
      var old = document.getElementById(TOAST_ID);
      if (old) old.remove();
      var el = document.createElement("div");
      el.id = TOAST_ID;
      el.textContent = String(msg || "");
      el.style.cssText = [
        "position:fixed", "right:14px", "top:112px", "z-index:2147483647",
        "max-width:260px", "padding:8px 12px", "border-radius:10px",
        "pointer-events:none",
        "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif",
        "font-size:11.5px", "font-weight:600", "color:#F1F5F9",
        "background:" + (isError ? "rgba(127,29,29,0.95)" : "rgba(15,23,42,0.95)"),
        "border:1px solid " + (isError ? "#EF4444" : "#3B82F6"),
        "box-shadow:0 8px 24px rgba(0,0,0,0.45)"
      ].join(";");
      (document.body || document.documentElement).appendChild(el);
      setTimeout(function() { try { el.remove(); } catch (_e) {} }, 2600);
    } catch (_e) {}
  }

  // Pont universel JS -> Natif (fonctionne aussi dans les iframes cross-origin comme ansembed.net)
  function sendToNative(type, data) {
    var payload = Object.assign({ __netdrop: true, type: type }, data || {});
    var sent = false;
    try {
      if (window.chrome && window.chrome.webview && typeof window.chrome.webview.postMessage === "function") {
        window.chrome.webview.postMessage(JSON.stringify(payload));
        sent = true;
      }
    } catch (err) {
      try { console.error("[NetDrop] webview.postMessage error:", err); } catch (_e) {}
    }
    if (!sent) {
      try {
        if (window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.netdrop) {
          window.webkit.messageHandlers.netdrop.postMessage(payload);
          sent = true;
        }
      } catch (err) {
        try { console.error("[NetDrop] webkit messageHandler error:", err); } catch (_e) {}
      }
    }
    if (!sent) {
      try {
        var api = window.pywebview && window.pywebview.api;
        if (api) {
          if (type === "request_download" && api.request_download) {
            api.request_download(payload.url || "", payload.title || "", payload.page_url || "");
            sent = true;
          } else if (type === "report_stream" && api.report_stream) {
            api.report_stream(payload.url || "", payload.title || "", payload.page_url || "", Boolean(payload.is_master));
            sent = true;
          } else if (type === "report_page" && api.report_page) {
            api.report_page(payload.page_url || "", payload.title || "");
            sent = true;
          } else if (type === "report_ad_blocked" && api.report_ad_blocked) {
            api.report_ad_blocked(payload.url || "");
            sent = true;
          } else if (type === "request_new_tab" && api.request_new_tab) {
            api.request_new_tab(payload.url || "");
            sent = true;
          }
        }
      } catch (err) {
        try { console.error("[NetDrop] pywebview.api error:", err); } catch (_e) {}
      }
    }
    if (!sent) {
      try {
        if (window.NetDropNative) {
          if (type === "request_download" && window.NetDropNative.requestDownload) {
            window.NetDropNative.requestDownload(payload.url || "", payload.title || "", payload.page_url || "");
            sent = true;
          } else if (type === "report_stream" && window.NetDropNative.reportStream) {
            window.NetDropNative.reportStream(payload.url || "", payload.title || "", payload.page_url || "", Boolean(payload.is_master));
            sent = true;
          } else if (type === "report_ad_blocked" && window.NetDropNative.reportAdBlocked) {
            window.NetDropNative.reportAdBlocked(payload.url || "");
            sent = true;
          }
        }
      } catch (err) {
        try { console.error("[NetDrop] NetDropNative error:", err); } catch (_e) {}
      }
    }
    if (!sent && type === "request_download") {
      try { console.error("[NetDrop] Pont natif indisponible pour request_download"); } catch (_e) {}
      showToast("Erreur pont NetDrop : bridge indisponible", true);
    }
    return sent;
  }

  function isImageOrProxyUrl(u) {
    if (!u) return false;
    try {
      if (IMG_PROXY_RE.test(u)) return true;
      var decoded = decodeURIComponent(u);
      if (/[?&](?:url|src|u)=[^&]*(?:\/images?\/|\.(?:jpe?g|png|webp|gif|svg|ico|avif|bmp))/i.test(decoded)) return true;
    } catch (_e) {}
    return false;
  }

  function reportStream(url, isMaster) {
    try {
      if (!url || typeof url !== "string") return;
      if (!/^https?:\/\//i.test(url)) return;
      if (isImageOrProxyUrl(url)) return;
      if (IGNORE_RE.test(url) || !MEDIA_RE.test(url)) return;
      if (detectedUrls.has(url) && !isMaster) return;
      detectedUrls.add(url);
      sendToNative("report_stream", {
        url: url,
        title: document.title || "",
        page_url: location.href,
        is_master: Boolean(isMaster),
        is_top: IS_TOP
      });
    } catch (_e) {}
  }

  function extractFacebookPostInfo(videoEl) {
    var out = { postUrl: "", postTitle: "" };
    if (!/(?:^|\.)(?:facebook\.com|fb\.watch|fb\.com)$/i.test((location.hostname || "").replace(/^www\./i, ""))) {
      return out;
    }
    var cur = videoEl;
    for (var depth = 0; cur && depth < 16; depth++, cur = cur.parentElement) {
      if (!cur.querySelectorAll) continue;
      var links = cur.querySelectorAll('a[href]');
      for (var i = 0; i < links.length; i++) {
        var href = links[i].href || links[i].getAttribute("href") || "";
        if (!href) continue;
        if (FB_CANONICAL_RE.test(href)) {
          try {
            var u = new URL(href, location.href);
            // Nettoyer les paramètres de tracking inutiles
            ["__cft__[0]", "__tn__", "mibextid"].forEach(function(k) { u.searchParams.delete(k); });
            out.postUrl = u.toString();
          } catch (_e) {
            out.postUrl = href;
          }
          var txt = (links[i].getAttribute("aria-label") || links[i].textContent || "").replace(/\s+/g, " ").trim();
          if (txt && txt.length >= 4 && txt.length <= 120 && !/^(?:facebook|regarder|voir plus|watch|réels|reels)$/i.test(txt)) {
            out.postTitle = txt;
          }
          break;
        }
      }
      if (out.postUrl) {
        if (!out.postTitle) {
          var hEl = cur.querySelector('h1, h2, h3, [dir="auto"]');
          if (hEl) {
            var ht = (hEl.textContent || "").replace(/\s+/g, " ").trim();
            if (ht && ht.length >= 4 && ht.length <= 120 && !/^(?:facebook|r[eé]sultats de la recherche)/i.test(ht)) {
              out.postTitle = ht;
            }
          }
        }
        break;
      }
      if (cur.getAttribute && cur.getAttribute("role") === "article") break;
    }
    return out;
  }

  function sniffTextForMaster(url, text) {
    try {
      if (typeof text === "string" && /#EXT-X-STREAM-INF/i.test(text)) {
        reportStream(url, true);
      }
    } catch (_e) {}
  }

  // Observation 100% passive des flux vidéo (zéro monkey-patch window.fetch / XMLHttpRequest)
  try {
    function _scanPerfResourceEntry(entry) {
      try {
        if (!entry || !entry.name) return;
        var u = String(entry.name);
        if (!u || IGNORE_RE.test(u) || IMG_PROXY_RE.test(u)) return;
        if (MEDIA_RE.test(u) || FB_VIDEO_RE.test(u)) {
          reportStream(u, false);
        }
      } catch (_e) {}
    }
    if (typeof window.PerformanceObserver === "function") {
      var _ndPerfObs = new window.PerformanceObserver(function(list) {
        try {
          var entries = list && typeof list.getEntries === "function" ? list.getEntries() : [];
          for (var i = 0; i < entries.length; i++) {
            _scanPerfResourceEntry(entries[i]);
          }
        } catch (_e) {}
      });
      _ndPerfObs.observe({ type: "resource", buffered: true });
    } else if (window.performance && typeof window.performance.getEntriesByType === "function") {
      var _existingPerf = window.performance.getEntriesByType("resource") || [];
      for (var _pi = 0; _pi < _existingPerf.length; _pi++) {
        _scanPerfResourceEntry(_existingPerf[_pi]);
      }
    }
  } catch (_e) {}

  function isKnownVideoPage() {
    var h = (location.hostname || "").replace(/^www\./i, "").toLowerCase();
    return /(?:youtube\.com|youtu\.be|tiktok\.com|facebook\.com|fb\.watch|instagram\.com|vimeo\.com|twitter\.com|x\.com|twitch\.tv|dailymotion\.com)$/.test(h);
  }

  function findMainVideo() {
    if (lastInteractedVideo && document.contains(lastInteractedVideo)) {
      var lr = lastInteractedVideo.getBoundingClientRect();
      if (lr.width >= 200 && lr.height >= 120 && lr.bottom > 0 && lr.top < window.innerHeight) {
        return lastInteractedVideo;
      }
    }
    var vids = document.querySelectorAll("video");
    var best = null, bestArea = 0;
    for (var i = 0; i < vids.length; i++) {
      var v = vids[i];
      if (!v.__ndBind) {
        v.__ndBind = true;
        v.addEventListener("mouseenter", function(e) { lastInteractedVideo = e.currentTarget; }, { passive: true });
        v.addEventListener("play", function(e) { lastInteractedVideo = e.currentTarget; }, { passive: true });
        v.addEventListener("playing", function(e) { lastInteractedVideo = e.currentTarget; }, { passive: true });
      }
      var s = v.currentSrc || v.src || "";
      if (s && /^https?:\/\//i.test(s) && !isImageOrProxyUrl(s)) reportStream(s, false);
      var r = v.getBoundingClientRect();
      if (r.width >= 200 && r.height >= 120) {
        var area = r.width * r.height;
        if (area > bestArea) { bestArea = area; best = v; }
      }
    }
    return best;
  }

  function removeDuplicateButtons(keepNode) {
    try {
      var nodes = document.querySelectorAll("#" + BTN_ID + ', [data-netdrop-ui="1"]');
      for (var i = 0; i < nodes.length; i++) {
        if (keepNode && nodes[i] === keepNode) continue;
        if (nodes[i] && nodes[i].parentNode) {
          nodes[i].parentNode.removeChild(nodes[i]);
        }
      }
    } catch (_e) {}
  }

  function isFullscreenActive() {
    try {
      return Boolean(document.fullscreenElement || document.webkitFullscreenElement);
    } catch (_e) {
      return false;
    }
  }

  function isRectUsable(r) {
    return Boolean(
      r && r.width >= 200 && r.height >= 120 &&
      r.bottom > 20 && r.top < window.innerHeight - 20 &&
      r.right > 20 && r.left < window.innerWidth - 20
    );
  }

  function findPlayerAnchor(vid) {
    if (IS_YOUTUBE) {
      var p = (location.pathname || "").toLowerCase();
      var selectors = /^\/shorts(?:\/|$)/.test(p)
        ? ["ytd-reel-video-renderer[is-active] #player-container", "#shorts-player", "#movie_player", "ytd-player"]
        : ["#movie_player", "ytd-player", "#shorts-player"];
      for (var i = 0; i < selectors.length; i++) {
        var el = document.querySelector(selectors[i]);
        if (!el) continue;
        var er = el.getBoundingClientRect();
        if (isRectUsable(er)) {
          return { container: el, video: vid || el.querySelector("video"), useAbsolute: true };
        }
      }
    }
    if (vid && document.contains(vid)) {
      var vr = vid.getBoundingClientRect();
      if (isRectUsable(vr)) {
        var parent = vid.parentElement;
        while (parent && parent !== document.body && parent !== document.documentElement) {
          var pr = parent.getBoundingClientRect();
          if (
            pr.width >= vr.width * 0.85 && pr.width <= vr.width + 80 &&
            pr.height >= vr.height * 0.85 && pr.height <= vr.height + 80
          ) {
            var pos = "";
            try { pos = window.getComputedStyle(parent).position; } catch (_e) {}
            if (pos && pos !== "static") {
              return { container: parent, video: vid, useAbsolute: true };
            }
          }
          parent = parent.parentElement;
        }
        var direct = vid.parentElement;
        if (direct && direct !== document.body && direct !== document.documentElement) {
          var dr = direct.getBoundingClientRect();
          if (dr.width <= vr.width + 60 && dr.height <= vr.height + 60) {
            try {
              if (window.getComputedStyle(direct).position === "static") {
                direct.style.position = "relative";
              }
            } catch (_e) {}
            return { container: direct, video: vid, useAbsolute: true };
          }
        }
        return { container: document.body || document.documentElement, video: vid, useAbsolute: false };
      }
    }
    return null;
  }

  function setButtonState(nextState) {
    btnState = nextState;
    var root = document.getElementById(BTN_ID);
    if (!root) return;
    if (btnResetTimer) {
      clearTimeout(btnResetTimer);
      btnResetTimer = null;
    }
    if (nextState === "opening") {
      root.style.borderColor = "#22C55E";
      root.style.background = "rgba(5, 46, 22, 0.94)";
      if (floatLabelEl) floatLabelEl.textContent = "Envoyé ✓";
      btnResetTimer = setTimeout(function() {
        setButtonState("idle");
      }, 2400);
    } else {
      root.style.borderColor = "rgba(255, 255, 255, 0.22)";
      root.style.background = "rgba(15, 20, 30, 0.86)";
      if (floatLabelEl) floatLabelEl.textContent = "Télécharger avec NetDrop";
    }
  }

  function hideButton() {
    var root = document.getElementById(BTN_ID);
    if (root) root.style.display = "none";
  }

  function isSupportedVideoPageUrl(rawUrl) {
    try {
      var u = new URL(String(rawUrl || location.href));
      if (u.protocol !== "http:" && u.protocol !== "https:") return false;
      var h = (u.hostname || "").replace(/^www\./i, "").toLowerCase();
      var p = u.pathname || "";
      if (h === "youtube.com" || h === "m.youtube.com" || h === "music.youtube.com") {
        if (/^\/watch\/?$/i.test(p)) return !!(u.searchParams.get("v") || "").trim();
        return /^\/(?:shorts|live)\/[^/]+/i.test(p);
      }
      if (h === "youtu.be") return p.replace(/^\/+|\/+$/g, "").length > 0;
      if (h === "tiktok.com" || h === "m.tiktok.com") return /^\/(?:@[^/]+\/)?video\/\d+/i.test(p);
      if (h === "vm.tiktok.com" || h === "vt.tiktok.com") return p.replace(/^\/+|\/+$/g, "").length > 0;
      if (h === "facebook.com" || h === "m.facebook.com" || h === "web.facebook.com") {
        if (/\/(?:videos|reels?)\/[^/]+/i.test(p)) return true;
        if (/^\/watch\/?$/i.test(p)) return !!(u.searchParams.get("v") || "").trim();
        return false;
      }
      if (h === "fb.watch") return p.replace(/^\/+|\/+$/g, "").length > 0;
      if (h === "instagram.com" || h === "m.instagram.com") return /^\/(?:reels?|p|tv)\/[^/]+/i.test(p);
      return false;
    } catch (_e) {
      return false;
    }
  }

  function ensureButton() {
    if (location.href !== lastHref) {
      lastHref = location.href;
      dismissed = false;
      detectedUrls.clear();
      setButtonState("idle");
      sendToNative("report_page", { page_url: location.href, title: document.title || "", is_top: IS_TOP });
    }
    if (dismissed || isFullscreenActive() || window.__ndNativeFloatOverlay === true) {
      hideButton();
      return;
    }

    var isSupportedPage = isSupportedVideoPageUrl(location.href);
    var vid = findMainVideo();
    var hasStream = detectedUrls.size > 0;
    if (!isSupportedPage && !hasStream && !(vid && !IS_YOUTUBE)) {
      hideButton();
      return;
    }

    var anchor = findPlayerAnchor(vid);
    if (!anchor || !anchor.container) {
      hideButton();
      return;
    }

    var root = document.getElementById(BTN_ID);
    if (root) {
      removeDuplicateButtons(root);
    } else {
      removeDuplicateButtons(null);
      root = document.createElement("div");
      root.id = BTN_ID;
      root.setAttribute("data-netdrop-ui", "1");
      root.setAttribute("role", "button");
      root.setAttribute("tabindex", "0");
      root.draggable = false;
      root.addEventListener("dragstart", function(ev) { ev.preventDefault(); ev.stopPropagation(); });
      root.style.cssText = [
        "position:absolute", "top:12px", "right:12px", "z-index:2147483647",
        "display:inline-flex", "align-items:center", "gap:6px",
        "padding:5px 6px 5px 10px",
        "background:rgba(15, 20, 30, 0.86)",
        "color:#F8FAFC",
        "border:1px solid rgba(255, 255, 255, 0.22)",
        "border-radius:999px",
        "box-shadow:0 6px 18px rgba(0, 0, 0, 0.45)",
        "backdrop-filter:blur(6px)", "-webkit-backdrop-filter:blur(6px)",
        "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif",
        "font-size:12px", "font-weight:600", "line-height:1",
        "white-space:nowrap", "box-sizing:border-box",
        "pointer-events:auto", "user-select:none", "cursor:pointer",
        "transition:opacity 0.16s ease, transform 0.16s ease, border-color 0.16s ease"
      ].join(";");
      root.addEventListener("mouseenter", function() {
        if (btnState !== "opening") root.style.borderColor = "#38BDF8";
      });
      root.addEventListener("mouseleave", function() {
        if (btnState !== "opening") root.style.borderColor = "rgba(255, 255, 255, 0.22)";
      });

      var dlSpan = document.createElement("span");
      var SVG_NS = "http://www.w3.org/2000/svg";
      var dlSvg = document.createElementNS(SVG_NS, "svg");
      dlSvg.setAttribute("width", "14");
      dlSvg.setAttribute("height", "14");
      dlSvg.setAttribute("viewBox", "0 0 24 24");
      dlSvg.setAttribute("fill", "none");
      dlSvg.setAttribute("stroke", "currentColor");
      dlSvg.setAttribute("stroke-width", "2.4");
      dlSvg.setAttribute("stroke-linecap", "round");
      dlSvg.setAttribute("stroke-linejoin", "round");
      dlSvg.style.cssText = "flex-shrink:0;";
      ["M12 3v12", "m7 10 5 5 5-5", "M5 21h14"].forEach(function(dStr) {
        var pEl = document.createElementNS(SVG_NS, "path");
        pEl.setAttribute("d", dStr);
        dlSvg.appendChild(pEl);
      });
      dlSpan.appendChild(dlSvg);
      floatLabelEl = document.createElement("span");
      floatLabelEl.textContent = "Télécharger avec NetDrop";
      floatLabelEl.style.cssText = "white-space:nowrap;";
      dlSpan.appendChild(floatLabelEl);
      dlSpan.style.cssText = "display:inline-flex;align-items:center;gap:6px;padding:2px 4px 2px 0;white-space:nowrap;";

      dlSpan.addEventListener("click", function(ev) {
        ev.preventDefault();
        ev.stopPropagation();
        if (btnState === "opening") return;
        root.style.transform = "translateY(1px) scale(0.97)";
        setTimeout(function() { try { root.style.transform = ""; } catch (_e) {} }, 140);
        setButtonState("opening");
        var curVid = findMainVideo();
        var rawSrc = (!isKnownVideoPage() && curVid && (curVid.currentSrc || curVid.src) && /^https?:\/\//i.test(curVid.currentSrc || curVid.src)) ? (curVid.currentSrc || curVid.src) : "";
        var directSrc = (rawSrc && !isImageOrProxyUrl(rawSrc)) ? rawSrc : "";
        var fbInfo = extractFacebookPostInfo(curVid);
        var effectiveTitle = document.title || "";
        if (fbInfo.postTitle && (!effectiveTitle || /^(?:facebook|r[eé]sultats de la recherche)/i.test(effectiveTitle))) {
          effectiveTitle = fbInfo.postTitle;
        }
        var ok = sendToNative("netdrop_download_video", {
          url: directSrc || fbInfo.postUrl || location.href,
          title: effectiveTitle,
          page_url: location.href,
          post_url: fbInfo.postUrl || "",
          is_top: IS_TOP
        });
        if (ok) {
          showToast("Ouverture dans NetDrop…", false);
        } else {
          setButtonState("idle");
        }
      });

      var closeBtn = document.createElement("button");
      closeBtn.type = "button";
      closeBtn.textContent = "×";
      closeBtn.title = "Masquer ce bouton sur cette page";
      closeBtn.style.cssText = [
        "display:inline-flex", "align-items:center", "justify-content:center",
        "width:18px", "height:18px", "border-radius:50%", "border:none",
        "background:rgba(148, 163, 184, 0.18)", "color:#CBD5E1",
        "font-size:12px", "line-height:1", "cursor:pointer", "padding:0", "flex-shrink:0"
      ].join(";");
      closeBtn.addEventListener("mouseenter", function() {
        closeBtn.style.background = "rgba(239, 68, 68, 0.85)";
        closeBtn.style.color = "#FFFFFF";
      });
      closeBtn.addEventListener("mouseleave", function() {
        closeBtn.style.background = "rgba(148, 163, 184, 0.18)";
        closeBtn.style.color = "#CBD5E1";
      });
      closeBtn.addEventListener("click", function(ev) {
        ev.preventDefault();
        ev.stopPropagation();
        dismissed = true;
        hideButton();
      });

      root.appendChild(dlSpan);
      root.appendChild(closeBtn);
    }

    if (root.parentElement !== anchor.container || _ndAnchorHost !== anchor.container) {
      anchor.container.appendChild(root);
      _ndAnchorHost = anchor.container;
    }

    root.style.display = "inline-flex";
    root.style.pointerEvents = "auto";
    if (anchor.useAbsolute) {
      root.style.position = "absolute";
      root.style.top = "12px";
      root.style.right = "12px";
      root.style.left = "auto";
    } else if (anchor.video) {
      var r = anchor.video.getBoundingClientRect();
      var topPx = Math.max(8, Math.min(window.innerHeight - 40, Math.round(r.top + 12)));
      var rightPx = Math.max(8, Math.round(window.innerWidth - r.right + 12));
      root.style.position = "fixed";
      root.style.top = topPx + "px";
      root.style.right = rightPx + "px";
      root.style.left = "auto";
    }
  }

  var lastClickEmit = 0;
  window.addEventListener("pointerdown", function() {
    var now = Date.now();
    if (now - lastClickEmit < 150) return;
    lastClickEmit = now;
    try { sendToNative("page_clicked", {}); } catch (_e) {}
  }, { capture: true, passive: true });

  function scheduleEnsure() {
    if (moTimer) return;
    moTimer = setTimeout(function() {
      moTimer = null;
      try { ensureButton(); } catch (_e) {}
    }, 250);
  }

  function _notifySpaNav() {
    dismissed = false;
    setButtonState("idle");
    if (location.href !== lastHref) {
      lastHref = location.href;
      detectedUrls.clear();
      sendToNative("report_page", { page_url: location.href, title: document.title || "", is_top: IS_TOP });
    }
    setTimeout(ensureButton, 180);
  }
  try {
    ["pushState", "replaceState"].forEach(function(fnName) {
      var origFn = history[fnName];
      if (typeof origFn !== "function") return;
      history[fnName] = function() {
        var res = origFn.apply(this, arguments);
        try { _notifySpaNav(); } catch (_e) {}
        return res;
      };
    });
  } catch (_e) {}
  window.addEventListener("yt-navigate-start", function() { dismissed = false; setButtonState("idle"); setTimeout(ensureButton, 120); });
  window.addEventListener("yt-navigate-finish", _notifySpaNav);
  window.addEventListener("popstate", _notifySpaNav);
  // Pont JS léger de fallback pour notifications web (WhatsApp Web, Discord, Gmail, Messenger)
  try {
    if (typeof window.Notification === "function" && !window.Notification.__ndWrapped) {
      var _OrigNotif = window.Notification;
      function _NDNotif(title, options) {
        try {
          sendToNative("web_notification", {
            title: String(title || ""),
            body: String((options && options.body) || ""),
            page_url: location.href
          });
        } catch (_e) {}
        return new _OrigNotif(title, options);
      }
      _NDNotif.prototype = _OrigNotif.prototype;
      try {
        Object.defineProperty(_NDNotif, "permission", { get: function() { return _OrigNotif.permission; } });
        _NDNotif.requestPermission = function(cb) { return _OrigNotif.requestPermission(cb); };
      } catch (_e) {}
      _NDNotif.__ndWrapped = true;
      window.Notification = _NDNotif;
    }
  } catch (_e) {}
  window.addEventListener("scroll", scheduleEnsure, { passive: true });
  window.addEventListener("resize", scheduleEnsure, { passive: true });
  document.addEventListener("fullscreenchange", scheduleEnsure);
  document.addEventListener("webkitfullscreenchange", scheduleEnsure);
  setInterval(ensureButton, 1400);
  try { new MutationObserver(scheduleEnsure).observe(document.documentElement, { childList: true, subtree: true }); } catch (_e) {}
  try { ensureButton(); } catch (_e) {}
  setTimeout(ensureButton, 450);
})();
"""


_ipc_lock = threading.Lock()


def _emit_ipc(msg: dict[str, Any]) -> None:
    try:
        line = json.dumps(msg, ensure_ascii=True) + "\n"
        with _ipc_lock:
            sys.stdout.write(line)
            sys.stdout.flush()
    except Exception:
        pass


def _parse_worker_args(argv: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "parent_hwnd": 0,
        "width": 1100,
        "height": 680,
        "url": "",
        "self_test": False,
        "private": False,
        "tab_id": "tab_1",
        "native_float_overlay": False,
    }
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--parent-hwnd" and i + 1 < len(argv):
            try:
                out["parent_hwnd"] = int(argv[i + 1])
            except ValueError:
                pass
            i += 1
        elif a == "--width" and i + 1 < len(argv):
            try:
                out["width"] = max(200, int(argv[i + 1]))
            except ValueError:
                pass
            i += 1
        elif a == "--height" and i + 1 < len(argv):
            try:
                out["height"] = max(200, int(argv[i + 1]))
            except ValueError:
                pass
            i += 1
        elif a == "--url" and i + 1 < len(argv):
            out["url"] = str(argv[i + 1])
            i += 1
        elif a == "--tab-id" and i + 1 < len(argv):
            out["tab_id"] = str(argv[i + 1])
            i += 1
        elif a == "--self-test":
            out["self_test"] = True
        elif a == "--private":
            out["private"] = True
        elif a == "--native-float-overlay":
            out["native_float_overlay"] = True
        i += 1
    return out


def enable_win32_dpi_awareness() -> str:
    """Alignement Per-Monitor DPI v2 du sous-processus worker sur le processus parent CustomTkinter."""
    if sys.platform != "win32":
        return "not_windows"
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = (DPI_AWARENESS_CONTEXT)-4
        res = ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        if res:
            return "per_monitor_v2"
    except Exception:
        pass
    try:
        hr = ctypes.windll.shcore.SetProcessDpiAwareness(2)
        if hr in (0, -2147024891):  # S_OK or E_ACCESSDENIED (déjà défini)
            return "per_monitor_shcore"
    except Exception:
        pass
    try:
        if ctypes.windll.user32.SetProcessDPIAware():
            return "system_aware"
    except Exception:
        pass
    return "unchanged"


def _win32_get_client_size(parent_hwnd: int, fallback_w: int, fallback_h: int) -> tuple[int, int]:
    if sys.platform == "win32" and parent_hwnd:
        try:
            class _RECT(ctypes.Structure):
                _fields_ = [
                    ("left", ctypes.c_long),
                    ("top", ctypes.c_long),
                    ("right", ctypes.c_long),
                    ("bottom", ctypes.c_long),
                ]

            rect = _RECT()
            if ctypes.windll.user32.GetClientRect(parent_hwnd, ctypes.byref(rect)):
                cw = int(rect.right - rect.left)
                ch = int(rect.bottom - rect.top)
                if cw >= 100 and ch >= 100:
                    return cw, ch
        except Exception:
            pass
    return max(100, int(fallback_w)), max(100, int(fallback_h))


def _win32_reparent_window(child_hwnd: int, parent_hwnd: int, width: int, height: int, visible: bool = True) -> bool:
    if sys.platform != "win32" or not child_hwnd or not parent_hwnd:
        return False
    try:
        user32 = ctypes.windll.user32
        GWL_STYLE = -16
        WS_CAPTION = 0x00C00000
        WS_THICKFRAME = 0x00040000
        WS_POPUP = 0x80000000
        WS_MINIMIZEBOX = 0x00020000
        WS_MAXIMIZEBOX = 0x00010000
        WS_SYSMENU = 0x00080000
        WS_CHILD = 0x40000000
        WS_VISIBLE = 0x10000000
        WS_CLIPCHILDREN = 0x02000000
        SWP_FRAMECHANGED = 0x0020
        SWP_NOZORDER = 0x0004
        SWP_NOACTIVATE = 0x0010
        SWP_SHOWWINDOW = 0x0040
        SWP_HIDEWINDOW = 0x0080

        w, h = _win32_get_client_size(parent_hwnd, width, height)
        parent_style = user32.GetWindowLongW(parent_hwnd, GWL_STYLE)
        user32.SetWindowLongW(parent_hwnd, GWL_STYLE, parent_style | WS_CLIPCHILDREN)
        style = user32.GetWindowLongW(child_hwnd, GWL_STYLE)
        style &= ~(WS_CAPTION | WS_THICKFRAME | WS_POPUP | WS_MINIMIZEBOX | WS_MAXIMIZEBOX | WS_SYSMENU)
        style |= WS_CHILD
        if visible:
            style |= WS_VISIBLE
        else:
            style &= ~WS_VISIBLE
        user32.SetWindowLongW(child_hwnd, GWL_STYLE, style)
        user32.SetParent(child_hwnd, parent_hwnd)
        swp_flags = SWP_NOZORDER | SWP_FRAMECHANGED | SWP_NOACTIVATE | (SWP_SHOWWINDOW if visible else SWP_HIDEWINDOW)
        user32.SetWindowPos(child_hwnd, 0, 0, 0, w, h, swp_flags)
        user32.MoveWindow(child_hwnd, 0, 0, w, h, True)
        return True
    except Exception as exc:
        logger.warning("Reparentage Win32 WebView2 échoué : %s", exc)
        return False


def _win32_resize_child(child_hwnd: int, width: int, height: int, parent_hwnd: int = 0) -> None:
    if sys.platform != "win32" or not child_hwnd:
        return
    try:
        w, h = _win32_get_client_size(parent_hwnd, width, height) if parent_hwnd else (max(100, int(width)), max(100, int(height)))
        ctypes.windll.user32.MoveWindow(child_hwnd, 0, 0, w, h, True)
    except Exception:
        pass


def _win32_lock_child_bounds(tab: dict[str, Any], parent_hwnd: int, fallback_w: int, fallback_h: int) -> None:
    if sys.platform != "win32" or tab.get("closing") or tab.get("disposed"):
        return
    child_hwnd = int(tab.get("child_hwnd") or 0)
    if not child_hwnd:
        return
    w, h = _win32_get_client_size(parent_hwnd, fallback_w, fallback_h) if parent_hwnd else (max(100, int(fallback_w)), max(100, int(fallback_h)))
    try:
        user32 = ctypes.windll.user32
        SWP_NOACTIVATE = 0x0010
        SWP_NOZORDER = 0x0004
        SWP_FRAMECHANGED = 0x0020
        user32.SetWindowPos(child_hwnd, 0, 0, 0, w, h, SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED)
        user32.MoveWindow(child_hwnd, 0, 0, w, h, True)
    except Exception:
        pass
    form = tab.get("form")
    if form is not None:
        try:
            from System import Action  # type: ignore
            from System.Drawing import Point, Rectangle, Size  # type: ignore
            import System.Windows.Forms as WinForms  # type: ignore

            def _apply_bounds() -> None:
                try:
                    if tab.get("closing") or tab.get("disposed") or getattr(form, "IsDisposed", False):
                        return
                    cw, ch = _win32_get_client_size(parent_hwnd, w, h) if parent_hwnd else (w, h)
                    try:
                        form.AutoScaleMode = getattr(WinForms.AutoScaleMode, "None")
                    except Exception:
                        pass
                    form.Location = Point(0, 0)
                    form.Size = Size(cw, ch)
                    form.ClientSize = Size(cw, ch)
                    bw, bh = cw, ch
                    wv = tab.get("wv_ctrl")
                    if wv is not None and not getattr(wv, "IsDisposed", False):
                        wv.Dock = WinForms.DockStyle.Fill
                        wv.Location = Point(0, 0)
                        wv.Size = Size(cw, ch)
                        wv.Bounds = Rectangle(0, 0, cw, ch)
                        try:
                            ctrl = getattr(wv, "Controller", None)
                            if ctrl is not None:
                                ctrl.Bounds = Rectangle(0, 0, cw, ch)
                                b_rect = getattr(ctrl, "Bounds", None)
                                if b_rect is not None:
                                    bw = int(b_rect.Width)
                                    bh = int(b_rect.Height)
                                if hasattr(ctrl, "NotifyParentWindowPositionChanged"):
                                    ctrl.NotifyParentWindowPositionChanged()
                        except Exception:
                            pass
                    sig = (cw, ch, bw, bh)
                    if tab.get("_last_logged_bounds") != sig:
                        tab["_last_logged_bounds"] = sig
                        logger.info(
                            "WebView2 bounds sync tab=%s: GetClientRect=(%d,%d) controller.Bounds=(%d,%d)",
                            tab.get("id", "?"), cw, ch, bw, bh,
                        )
                except Exception:
                    logger.error("Callback _apply_bounds erreur :\n%s", traceback.format_exc())

            if not getattr(form, "IsDisposed", False):
                form.BeginInvoke(Action(_apply_bounds))
        except Exception:
            pass


def _win32_set_visible(child_hwnd: int, visible: bool) -> None:
    if sys.platform != "win32" or not child_hwnd:
        return
    try:
        # SW_SHOWNOACTIVATE (4) évite de voler le focus clavier à la barre d'adresse lors d'un new_tab/switch_tab
        ctypes.windll.user32.ShowWindow(child_hwnd, 4 if visible else 0)
    except Exception:
        pass


def _win32_bring_to_top(child_hwnd: int, width: int, height: int) -> None:
    if sys.platform != "win32" or not child_hwnd:
        return
    try:
        SWP_NOACTIVATE = 0x0010
        SWP_SHOWWINDOW = 0x0040
        HWND_TOP = 0
        ctypes.windll.user32.SetWindowPos(
            child_hwnd, HWND_TOP, 0, 0, max(100, int(width)), max(100, int(height)),
            SWP_NOACTIVATE | SWP_SHOWWINDOW,
        )
    except Exception:
        pass


def _load_existing_netscape_cookies(path: Path) -> dict[tuple[str, str, str], dict[str, Any]]:
    out: dict[tuple[str, str, str], dict[str, Any]] = {}
    if not path.is_file():
        return out
    try:
        for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
            ln = raw.strip()
            if not ln or ln.startswith("#"):
                continue
            parts = raw.split("\t")
            if len(parts) < 7:
                continue
            dom, _sub, pth, sec, exp, name, val = parts[:7]
            if not dom or not name:
                continue
            try:
                exp_i = max(0, int(exp))
            except ValueError:
                exp_i = 0
            out[(dom, pth or "/", name)] = {
                "domain": dom,
                "path": pth or "/",
                "secure": sec.upper() == "TRUE",
                "expires": exp_i,
                "name": name,
                "value": val,
            }
    except Exception:
        pass
    return out


def _export_cookies_via_pywebview(
    window: Any,
    accumulated: dict[tuple[str, str, str], dict[str, Any]],
) -> int:
    try:
        cur_host = ""
        try:
            cur_url = str(window.get_current_url() or "")
            if cur_url.startswith("http"):
                cur_host = str(urllib.parse.urlparse(cur_url).hostname or "")
        except Exception:
            cur_host = ""

        raw_cookies = window.get_cookies() or []
        for c in raw_cookies:
            if isinstance(c, SimpleCookie):
                for k, m in c.items():
                    dom = str(m["domain"] or cur_host or "").strip()
                    name = str(k or "").strip()
                    pth = str(m["path"] or "/").strip() or "/"
                    if not dom or not name:
                        continue
                    exp_ts = 0
                    raw_exp = str(m["expires"] or "").strip()
                    if raw_exp:
                        try:
                            exp_ts = max(0, int(email.utils.parsedate_to_datetime(raw_exp).timestamp()))
                        except Exception:
                            exp_ts = 0
                    accumulated[(dom, pth, name)] = {
                        "domain": dom,
                        "path": pth,
                        "secure": bool(m["secure"]),
                        "expires": exp_ts,
                        "name": name,
                        "value": str(m.value or ""),
                    }
            elif hasattr(c, "domain") and hasattr(c, "name"):
                dom = str(c.domain or cur_host or "").strip()
                name = str(c.name or "").strip()
                pth = str(getattr(c, "path", "/") or "/").strip() or "/"
                if not dom or not name:
                    continue
                exp_ts = 0
                if getattr(c, "expires", None) is not None:
                    try:
                        exp_ts = max(0, int(c.expires))
                    except Exception:
                        exp_ts = 0
                accumulated[(dom, pth, name)] = {
                    "domain": dom,
                    "path": pth,
                    "secure": bool(getattr(c, "secure", False)),
                    "expires": exp_ts,
                    "name": name,
                    "value": str(getattr(c, "value", "") or ""),
                }
            elif isinstance(c, dict) and c.get("domain") and c.get("name"):
                dom = str(c["domain"]).strip()
                name = str(c["name"]).strip()
                pth = str(c.get("path") or "/").strip() or "/"
                accumulated[(dom, pth, name)] = dict(c)
    except Exception as exc:
        logger.debug("Export cookies pywebview échoué : %s", exc)
    if accumulated:
        path = write_netscape_cookies_file(list(accumulated.values()))
        _emit_ipc({"event": "cookies_exported", "count": len(accumulated), "path": path})
    return len(accumulated)


def run_browser_worker(argv: list[str]) -> int:
    """Sous-processus WebView multi-onglets avec AdBlock et blocage total des pop-ups externes."""
    try:
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    _setup_browser_file_logger()
    dpi_mode = enable_win32_dpi_awareness()
    if sys.platform == "win32":
        logger.info("Worker DPI awareness : %s", dpi_mode)
    opts = _parse_worker_args(argv)
    import webview

    # INTERDIRE formellement à pywebview d'ouvrir Google Chrome / navigateur externe
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = False

    is_private = bool(opts.get("private"))
    store = BrowserDataStore()
    adblocker = AdBlocker(
        enabled=store.get_adblock_enabled(),
        whitelist=store.get_whitelist(),
    )
    threat_shield = SecurityThreatShield()
    threat_shield.refresh_async()
    perm_store = SitePermissionsStore()
    pending_permissions: dict[str, tuple[Any, Any, str, str, str, Any]] = {}
    recent_notifs: dict[tuple[str, str, str], float] = {}
    recent_notifs_lock = threading.Lock()

    def _apply_origin_permissions_to_webview(
        cwv_target: Any,
        origin_target: str,
        *,
        reset_cdp: bool = False,
        form_obj: Any = None,
        explicit_perms: Optional[dict[str, str]] = None,
    ) -> None:
        if cwv_target is None:
            return
        norm_orig = _normalize_origin(origin_target)
        if not norm_orig:
            return
        all_saved = perm_store.list_all()
        perms_map = explicit_perms if explicit_perms is not None else all_saved.get(norm_orig, {})

        def _exec_apply() -> None:
            try:
                apply_origin_permissions_to_webview(
                    cwv_target,
                    norm_orig,
                    perms_map,
                    reset_cdp=reset_cdp,
                    all_perms_by_origin=all_saved,
                )
            except Exception as exc_ap:
                logger.debug("_apply_origin_permissions_to_webview(%s) ignoré : %s", norm_orig, exc_ap)

        if form_obj is not None:
            try:
                if getattr(form_obj, "IsDisposed", False):
                    return
                if getattr(form_obj, "InvokeRequired", False):
                    from System import Action  # type: ignore
                    form_obj.BeginInvoke(Action(_exec_apply))
                    return
            except Exception:
                pass
        _exec_apply()

    def _run_on_tab_ui(tab_obj: Optional[dict[str, Any]], fn: Callable[[], None]) -> bool:
        """Exécute fn() de façon non-bloquante sur le thread STA WinForms de l'onglet."""
        if not tab_obj or tab_obj.get("closing") or tab_obj.get("disposed"):
            return False

        def _guarded() -> None:
            try:
                if tab_obj.get("closing") or tab_obj.get("disposed"):
                    return
                fn()
            except Exception as exc_ui:
                logger.debug("_run_on_tab_ui(%s) ignoré : %s", tab_obj.get("id"), exc_ui)

        form_obj = tab_obj.get("form")
        if form_obj is not None:
            try:
                if getattr(form_obj, "IsDisposed", False):
                    return False
                if getattr(form_obj, "InvokeRequired", False):
                    from System import Action  # type: ignore
                    form_obj.BeginInvoke(Action(_guarded))
                    return True
            except Exception:
                return False
        _guarded()
        return True

    def _exec_js_nonblocking(tab_obj: Optional[dict[str, Any]], script: str) -> None:
        """Exécute du JS sans jamais bloquer _cmd_loop ni attendre _pywebviewready."""
        if not tab_obj or tab_obj.get("closing") or tab_obj.get("disposed") or not script:
            return
        if sys.platform == "win32":
            cwv_obj = tab_obj.get("cwv")
            if cwv_obj is None:
                return
            _run_on_tab_ui(tab_obj, lambda _c=cwv_obj, _s=script: _c.ExecuteScriptAsync(_s))
            return
        win_obj = tab_obj.get("window")
        if win_obj is None:
            return

        def _bg_eval() -> None:
            try:
                win_obj.evaluate_js(script)
            except Exception:
                pass

        threading.Thread(target=_bg_eval, daemon=True).start()

    def _emit_web_notification_dedup(tab_id: str, origin: str, title: str, body: str) -> None:
        clean_title = str(title or "").strip()[:160]
        clean_body = str(body or "").strip()[:280]
        norm_orig = normalize_site_origin(origin)
        host = (urllib.parse.urlparse(norm_orig).hostname or "").strip().lower() if norm_orig else ""
        if host.startswith("www."):
            host = host[4:]
        key = (tab_id, clean_title, clean_body)
        now_m = time.monotonic()
        with recent_notifs_lock:
            for k in list(recent_notifs.keys()):
                if (now_m - recent_notifs[k]) > 10.0:
                    recent_notifs.pop(k, None)
            if key in recent_notifs and (now_m - recent_notifs[key]) < 2.0:
                return
            recent_notifs[key] = now_m
        _emit_ipc({
            "event": "web_notification",
            "tab_id": tab_id,
            "origin": norm_orig,
            "domain": host or clean_title or "Site web",
            "title": clean_title or host or "Notification",
            "body": clean_body,
        })
    profile_dir = get_browser_profile_dir()
    profile_key = str(profile_dir.resolve()).lower()
    accumulated_cookies = _load_existing_netscape_cookies(get_browser_cookies_txt_path())
    cookie_lock = threading.Lock()

    tabs: dict[str, dict[str, Any]] = {}
    uid_to_tab_id: dict[str, str] = {}
    tabs_lock = threading.Lock()
    state: dict[str, Any] = {
        "active_tab_id": str(opts.get("tab_id") or "tab_1"),
        "native_float_overlay": bool(opts.get("native_float_overlay", False)),
        "visible": True,
        "width": int(opts["width"]),
        "height": int(opts["height"]),
        "last_cookie_export": 0.0,
        "anchor_window": None,
        "quitting": False,
        "shared_wv2_env": None,
        "env_task": None,
        "init_queue": [],
        "init_in_progress": False,
        "creating_private_tab": False,
        "ubol_initialized": False,
        "ubol_loading": False,
        "ubol_dir": "",
        "ubol_ext": None,
        "ubol_id": "",
        "ubol_name": "",
        "ubol_enabled": False,
    }

    # Préparer uBlock Origin Lite sur Windows (téléchargement unique dans %APPDATA%\NetDrop\extensions\ubol\)
    if sys.platform == "win32":
        try:
            import ubol_manager
            ubol_res = ubol_manager.ensure_ubol_installed(force_update=False, timeout=15)
            if ubol_res.get("ok") and ubol_res.get("path"):
                state["ubol_dir"] = str(ubol_res["path"])
                logger.info("uBlock Origin Lite prête : %s (v%s, cached=%s)", state["ubol_dir"], ubol_res.get("version"), ubol_res.get("cached"))
            else:
                logger.warning("uBlock Origin Lite indisponible, repli sur listes communautaires : %s", ubol_res.get("error"))
        except Exception as exc:
            logger.warning("Initialisation uBOL échouée (repli listes intégrées) : %s", exc)

    def _get_tab_by_uid(uid: str) -> Optional[dict[str, Any]]:
        with tabs_lock:
            tid = uid_to_tab_id.get(uid)
            return tabs.get(tid) if tid else None

    def _ensure_tab_registered(
        tab_id: str,
        win: Any,
        private_tab: bool,
        *,
        opener_tab_id: str = "",
        opener_url: str = "",
        pending_url: str = "",
    ) -> dict[str, Any]:
        with tabs_lock:
            existing = tabs.get(tab_id)
            if existing is not None and existing.get("window") is win:
                uid_to_tab_id[win.uid] = tab_id
                if opener_tab_id and not existing.get("opener_tab_id"):
                    existing["opener_tab_id"] = str(opener_tab_id)
                if opener_url and not existing.get("opener_url"):
                    existing["opener_url"] = str(opener_url)
                if pending_url and not existing.get("pending_nav_url"):
                    existing["pending_nav_url"] = str(pending_url)
                return existing
            tab: dict[str, Any] = {
                "id": tab_id,
                "window": win,
                "tracker": StreamTracker(),
                "blocked_count": 0,
                "child_hwnd": 0,
                "reparented": False,
                "private": bool(private_tab),
                "req_meta": {},
                "cwv": None,
                "zoom": 1.0,
                "muted": False,
                "closing": False,
                "disposed": False,
                "handlers": [],
                "error_url": "",
                "pending_nav_url": str(pending_url or ""),
                "last_requested_url": "",
                "dns_retry_url": "",
                "nav_urls": {},
                "user_agent": "",
                "committed_pages": 0,
                "last_loaded_url": "",
                "prev_page_url": "",
                "opener_tab_id": str(opener_tab_id or ""),
                "opener_url": str(opener_url or ""),
                "last_download_url": "",
                "last_download_filename": "",
                "download_in_progress_until": 0.0,
                "download_response_until": 0.0,
                "recent_download_responses": {},
                "auto_close_requested": False,
                "download_status_shown": False,
            }
            tabs[tab_id] = tab
            uid_to_tab_id[win.uid] = tab_id
            return tab

    def _sync_worker_tab_bounds(tab: Optional[dict[str, Any]], schedule_catchup: bool = True) -> None:
        if tab is None or tab.get("closing") or tab.get("disposed"):
            return
        if sys.platform != "win32" or not opts["parent_hwnd"]:
            return
        w, h = _win32_get_client_size(opts["parent_hwnd"], state["width"], state["height"])
        state["width"] = w
        state["height"] = h
        _win32_lock_child_bounds(tab, opts["parent_hwnd"], w, h)
        if schedule_catchup:
            for delay_s in (0.05, 0.20):
                def _late(t_ref: dict[str, Any] = tab) -> None:
                    if state["quitting"] or t_ref.get("closing") or t_ref.get("disposed"):
                        return
                    if state["active_tab_id"] != t_ref.get("id"):
                        return
                    cw, ch = _win32_get_client_size(opts["parent_hwnd"], state["width"], state["height"])
                    state["width"] = cw
                    state["height"] = ch
                    _win32_lock_child_bounds(t_ref, opts["parent_hwnd"], cw, ch)
                tmr = threading.Timer(delay_s, _late)
                tmr.daemon = True
                tmr.start()

    def _emit_security_stats(tab: Optional[dict[str, Any]]) -> None:
        if tab is None:
            return
        _emit_ipc({
            "event": "security_stats",
            "tab_id": tab["id"],
            "ads": int(tab.get("ads_blocked") or 0),
            "trackers": int(tab.get("trackers_blocked") or 0),
            "threats": int(tab.get("threats_blocked") or 0),
        })

    def _bump_blocked(tab: Optional[dict[str, Any]], blocked_url: str, category: str = "ads") -> None:
        if tab is None:
            return
        if category == "trackers":
            tab["trackers_blocked"] = int(tab.get("trackers_blocked") or 0) + 1
        elif category == "threats":
            tab["threats_blocked"] = int(tab.get("threats_blocked") or 0) + 1
        else:
            tab["ads_blocked"] = int(tab.get("ads_blocked") or 0) + 1
        tab["blocked_count"] = (
            int(tab.get("ads_blocked") or 0)
            + int(tab.get("trackers_blocked") or 0)
            + int(tab.get("threats_blocked") or 0)
        )
        _emit_ipc({
            "event": "ad_blocked",
            "tab_id": tab["id"],
            "count": tab["blocked_count"],
            "ads": int(tab.get("ads_blocked") or 0),
            "trackers": int(tab.get("trackers_blocked") or 0),
            "threats": int(tab.get("threats_blocked") or 0),
            "url": str(blocked_url or "")[:180],
        })

    # Patch propre de EdgeChrome (Windows WebView2) AVANT webview.start(...)
    # Tous les hooks s'exécutent directement dans le modèle thread-safe de pywebview/WinForms.
    if sys.platform == "win32":
        try:
            from webview.platforms import edgechromium as ec
            from webview.platforms import winforms as wf

            # Verrouillage absolu : interdit tout déplacement de la fenêtre enfant WebView2 (easy_drag / pywebviewMoveWindow)
            if opts["parent_hwnd"]:
                try:
                    def _locked_wf_move(self_bv: Any, x: Any, y: Any) -> None:
                        try:
                            from System.Drawing import Point  # type: ignore
                            self_bv.Location = Point(0, 0)
                        except Exception:
                            pass
                        return None

                    if hasattr(wf.BrowserView, "BrowserForm") and hasattr(wf.BrowserView.BrowserForm, "move"):
                        wf.BrowserView.BrowserForm.move = _locked_wf_move
                except Exception as move_exc:
                    logger.debug("Patch BrowserForm.move ignoré : %s", move_exc)

            # Patch CRITIQUE : empêcher KeyError: 'child_...' dans pywebview winforms.py BrowserForm.on_close
            # (qui faisait `del BrowserView.instances[self.uid]` sans garde-fou -> pop-up Microsoft .NET Framework)
            try:
                def _safe_wf_on_close(self_bf: Any, *_args: Any) -> None:
                    try:
                        def _shutdown() -> None:
                            try:
                                if getattr(wf, "is_cef", False):
                                    wf.CEF.shutdown()
                                elif getattr(wf, "is_chromium", False):
                                    self_bf.hide()
                                    if getattr(self_bf, "browser", None) is not None:
                                        self_bf.browser.clear_user_data()
                                wf.WinForms.Application.Exit()
                            except Exception:
                                logger.error("Callback _safe_wf_on_close._shutdown erreur :\n%s", traceback.format_exc())

                        if not getattr(wf, "is_cef", False):
                            try:
                                br = getattr(self_bf, "browser", None)
                                sem = getattr(br, "js_result_semaphore", None) if br is not None else None
                                if sem is not None:
                                    sem.release()
                            except Exception:
                                pass
                        if getattr(wf, "is_cef", False):
                            try:
                                wf.CEF.close_window(self_bf.uid)
                            except Exception:
                                pass

                        wf.BrowserView.instances.pop(getattr(self_bf, "uid", None), None)

                        pw = getattr(self_bf, "pywebview_window", None)
                        if pw is not None and pw in wf.windows:
                            try:
                                wf.windows.remove(pw)
                            except ValueError:
                                pass

                        try:
                            cl = getattr(self_bf, "closed", None)
                            if cl is not None:
                                cl.set()
                        except Exception:
                            pass

                        if len(wf.BrowserView.instances) == 0:
                            from System import Func, Type  # type: ignore
                            self_bf.Invoke(Func[Type](_shutdown))
                    except Exception:
                        logger.error("Callback BrowserForm.on_close erreur :\n%s", traceback.format_exc())

                def _safe_wf_on_closing(self_bf: Any, _sender: Any, args: Any) -> None:
                    try:
                        clg = getattr(self_bf, "closing", None)
                        should_cancel = clg.set() if clg is not None else False
                        if should_cancel:
                            args.Cancel = True
                        pw = getattr(self_bf, "pywebview_window", None)
                        if not args.Cancel and pw is not None and getattr(pw, "confirm_close", False):
                            result = wf.WinForms.MessageBox.Show(
                                self_bf.localization["global.quitConfirmation"],
                                self_bf.Text,
                                wf.WinForms.MessageBoxButtons.OKCancel,
                                wf.WinForms.MessageBoxIcon.Asterisk,
                            )
                            if result == wf.WinForms.DialogResult.Cancel:
                                args.Cancel = True
                    except Exception:
                        logger.error("Callback BrowserForm.on_closing erreur :\n%s", traceback.format_exc())

                if hasattr(wf.BrowserView, "BrowserForm"):
                    wf.BrowserView.BrowserForm.on_close = _safe_wf_on_close
                    wf.BrowserView.BrowserForm.on_closing = _safe_wf_on_closing
            except Exception as oc_exc:
                logger.warning("Patch BrowserForm.on_close ignoré : %s", oc_exc)

            _orig_ec_init = ec.EdgeChrome.__init__
            _orig_on_new_window = ec.EdgeChrome.on_new_window_request
            _orig_on_req = ec.EdgeChrome.on_web_resource_request
            _orig_on_resp = getattr(ec.EdgeChrome, "on_web_resource_response", None)
            _orig_on_ready = ec.EdgeChrome.on_webview_ready
            _orig_on_script_notify = getattr(ec.EdgeChrome, "on_script_notify", None)

            def _drain_init_queue() -> None:
                """Initialise les contrôles WebView2 séquentiellement (1 seul EnsureCoreWebView2Async à la fois)."""
                if state["init_in_progress"] or state["quitting"]:
                    return
                if state["shared_wv2_env"] is None:
                    return
                while state["init_queue"]:
                    next_ec, next_wv = state["init_queue"].pop(0)
                    next_uid = getattr(getattr(next_ec, "pywebview_window", None), "uid", "")
                    next_tab = _get_tab_by_uid(next_uid)
                    if next_tab is None or next_tab.get("closing") or next_tab.get("disposed"):
                        continue
                    try:
                        if getattr(next_wv, "IsDisposed", False) or getattr(next_ec.form, "IsDisposed", False):
                            continue
                    except Exception:
                        continue
                    state["init_in_progress"] = True
                    state["init_current_uid"] = next_uid
                    try:
                        if getattr(next_wv, "CoreWebView2", None) is not None:
                            state["init_in_progress"] = False
                            state["init_current_uid"] = ""
                            continue
                        is_priv_tab = bool(next_tab.get("private") or getattr(next_ec, "_is_private_tab", False))
                        if is_priv_tab and hasattr(state["shared_wv2_env"], "CreateCoreWebView2ControllerOptions"):
                            try:
                                ctrl_opts = state["shared_wv2_env"].CreateCoreWebView2ControllerOptions()
                                ctrl_opts.IsInPrivateModeEnabled = True
                                logger.info(
                                    "Init onglet privé natif InPrivate (tab=%s, IsInPrivateModeEnabled=True)",
                                    next_tab["id"],
                                )
                                next_wv.EnsureCoreWebView2Async(state["shared_wv2_env"], ctrl_opts)
                                return
                            except Exception as exc_priv:
                                logger.warning(
                                    "CoreWebView2ControllerOptions InPrivate indisponible, repli standard : %s",
                                    _format_hresult(exc_priv),
                                )
                        next_wv.EnsureCoreWebView2Async(state["shared_wv2_env"])
                        return
                    except Exception as exc_q:
                        state["init_in_progress"] = False
                        state["init_current_uid"] = ""
                        logger.error("EnsureCoreWebView2Async(shared_env) échoué : %s\n%s", _format_hresult(exc_q), traceback.format_exc())
                        _emit_ipc({
                            "event": "tab_error",
                            "tab_id": uid_to_tab_id.get(next_uid, ""),
                            "message": _format_hresult(exc_q),
                        })

            def _schedule_drain(form: Any) -> None:
                try:
                    from System import Action  # type: ignore
                    if form is not None and not getattr(form, "IsDisposed", False):
                        form.BeginInvoke(Action(_drain_init_queue))
                        return
                except Exception:
                    pass
                _drain_init_queue()

            def _patched_ec_init(self_ec: Any, form: Any, window: Any, cache_dir: str) -> None:
                """Initialisation 100% asynchrone avec UN SEUL CoreWebView2Environment singleton."""
                try:
                    from threading import Semaphore
                    import System.Windows.Forms as WinForms  # type: ignore
                    from System import Action  # type: ignore
                    from System.Drawing import Color as DrawColor  # type: ignore
                    from System.Threading.Tasks import Task, TaskScheduler  # type: ignore
                    from Microsoft.Web.WebView2.Core import CoreWebView2Environment, CoreWebView2EnvironmentOptions  # type: ignore
                    from Microsoft.Web.WebView2.WinForms import WebView2  # type: ignore

                    self_ec.pywebview_window = window
                    self_ec.user_data_folder = cache_dir
                    self_ec.form = form
                    try:
                        form.AutoScaleMode = getattr(WinForms.AutoScaleMode, "None")
                    except Exception:
                        pass
                    self_ec.js_results = {}
                    self_ec.js_result_semaphore = Semaphore(0)
                    self_ec.syncContextTaskScheduler = TaskScheduler.FromCurrentSynchronizationContext()
                    self_ec.url = None
                    self_ec.ishtml = False
                    self_ec.html = ""
                    self_ec._pending_url = None
                    self_ec._pending_html = None
                    self_ec._cwv_ready = False
                    self_ec._is_private_tab = bool(state.get("creating_private_tab", is_private))

                    new_wv = WebView2()
                    new_wv.Dock = WinForms.DockStyle.Fill
                    new_wv.DefaultBackgroundColor = DrawColor.FromArgb(
                        255,
                        int(window.background_color.lstrip("#")[0:2], 16),
                        int(window.background_color.lstrip("#")[2:4], 16),
                        int(window.background_color.lstrip("#")[4:6], 16),
                    )
                    form.Controls.Add(new_wv)
                    new_wv.BringToFront()
                    self_ec.webview = new_wv

                    # La fenêtre ancre cachée (uid == 'master' hors self_test) ne doit JAMAIS
                    # initialiser WebView2 sur le profil utilisateur (évite HRESULT 0x8007139F).
                    if (not opts["self_test"]) and getattr(window, "uid", "") == "master":
                        logger.info("Fenêtre ancre cachée : initialisation WebView2 ignorée.")
                        return

                    # Enregistrer l'onglet AVANT l'ajout à init_queue pour éliminer toute course
                    # avec webview.create_window() (qui appelle browser.Show() de façon synchrone).
                    pending_meta = state.get("pending_create_tab")
                    if isinstance(pending_meta, dict) and getattr(window, "uid", "") not in uid_to_tab_id:
                        reg_tab = _ensure_tab_registered(
                            str(pending_meta.get("id") or ""),
                            window,
                            bool(pending_meta.get("private", is_private)),
                            opener_tab_id=str(pending_meta.get("opener_tab_id") or ""),
                            opener_url=str(pending_meta.get("opener_url") or ""),
                            pending_url=str(pending_meta.get("url") or ""),
                        )
                        reg_tab["form"] = form
                        reg_tab["wv_ctrl"] = new_wv
                        reg_tab["ec"] = self_ec

                    new_wv.CoreWebView2InitializationCompleted += self_ec.on_webview_ready
                    new_wv.NavigationStarting += self_ec.on_navigation_start
                    new_wv.NavigationCompleted += self_ec.on_navigation_completed
                    new_wv.WebMessageReceived += self_ec.on_script_notify

                    state["init_queue"].append((self_ec, new_wv))

                    if state["shared_wv2_env"] is not None:
                        _schedule_drain(form)
                        return

                    if state["env_task"] is not None:
                        # CreateAsync est déjà en vol pour le premier onglet ; ne jamais en lancer un second !
                        return

                    env_opts = CoreWebView2EnvironmentOptions()
                    env_opts.AreBrowserExtensionsEnabled = bool(state["ubol_dir"])
                    env_opts.AdditionalBrowserArguments = WEBVIEW2_BROWSER_ARGUMENTS

                    logger.info(
                        "Création singleton CoreWebView2Environment (cache=%s, extensions=%s, args=%s)",
                        cache_dir, env_opts.AreBrowserExtensionsEnabled, env_opts.AdditionalBrowserArguments,
                    )
                    env_task = CoreWebView2Environment.CreateAsync(None, cache_dir, env_opts)
                    state["env_task"] = env_task

                    def _on_env_ready(t_env: Any) -> None:
                        try:
                            if not t_env.IsFaulted and t_env.Result is not None:
                                state["shared_wv2_env"] = t_env.Result
                                logger.info("Singleton CoreWebView2Environment prêt.")
                            else:
                                err_str = _format_hresult(t_env.Exception)
                                logger.error("CoreWebView2Environment.CreateAsync faulted : %s", err_str)
                                _emit_ipc({"event": "tab_error", "tab_id": state["active_tab_id"], "message": err_str})
                                # Tenter un environnement sans options uniquement si le premier a échoué
                                state["env_task"] = None
                                fb_task = CoreWebView2Environment.CreateAsync(None, cache_dir, None)
                                state["env_task"] = fb_task

                                def _on_fb(tf: Any) -> None:
                                    try:
                                        if not tf.IsFaulted and tf.Result is not None:
                                            state["shared_wv2_env"] = tf.Result
                                            _schedule_drain(form)
                                        else:
                                            logger.error("Fallback CreateAsync(None) échoué : %s", _format_hresult(tf.Exception))
                                    except Exception as exc_fb:
                                        logger.error("Fallback CreateAsync callback erreur : %s", _format_hresult(exc_fb))

                                fb_task.ContinueWith(Action[Task[CoreWebView2Environment]](_on_fb), self_ec.syncContextTaskScheduler)
                                return
                        except Exception as exc_e:
                            logger.error("Callback _on_env_ready erreur : %s", _format_hresult(exc_e))
                            return
                        _schedule_drain(form)

                    env_task.ContinueWith(Action[Task[CoreWebView2Environment]](_on_env_ready), self_ec.syncContextTaskScheduler)
                    return
                except Exception as exc_init:
                    logger.error("Initialisation singleton WebView2 échouée : %s", _format_hresult(exc_init))
                _orig_ec_init(self_ec, form, window, cache_dir)

            def _patched_load_html(self_ec: Any, content: str, _base: str = "") -> None:
                """Charge du HTML local via NavigateToString sans jamais rappeler EnsureCoreWebView2Async(None)."""
                priv_flag = bool(getattr(self_ec, "_is_private_tab", is_private))
                html_str = str(content or "") or build_home_html(private=priv_flag)
                self_ec.html = html_str
                self_ec.ishtml = True
                self_ec._pending_html = html_str
                self_ec._pending_url = None
                if getattr(self_ec, "_defer_initial_nav", False):
                    return
                cwv = getattr(self_ec.webview, "CoreWebView2", None)
                if cwv is None:
                    return

                def _do_nav_html() -> None:
                    try:
                        if not getattr(self_ec.webview, "IsDisposed", False) and self_ec.webview.CoreWebView2 is not None:
                            self_ec.webview.CoreWebView2.NavigateToString(html_str)
                    except Exception as exc_nh:
                        logger.error("NavigateToString échoué : %s", _format_hresult(exc_nh))

                form = getattr(self_ec, "form", None)
                if form is not None and getattr(form, "InvokeRequired", False):
                    from System import Action  # type: ignore
                    form.BeginInvoke(Action(_do_nav_html))
                else:
                    _do_nav_html()

            def _patched_load_url(self_ec: Any, url: str) -> None:
                """Navigue vers une URL sans jamais passer '' à CoreWebView2.Navigate ni déclencher EnsureCoreWebView2Async(None)."""
                clean_u = INVISIBLE_URL_CHARS_RE.sub("", str(url or "")).strip()
                if not clean_u or clean_u.lower() == "about:blank":
                    priv_flag = bool(getattr(self_ec, "_is_private_tab", is_private))
                    _patched_load_html(self_ec, build_home_html(private=priv_flag), "")
                    return
                self_ec.ishtml = False
                self_ec._pending_url = clean_u
                self_ec._pending_html = None
                if getattr(self_ec, "_defer_initial_nav", False):
                    return
                cwv = getattr(self_ec.webview, "CoreWebView2", None)
                if cwv is None:
                    return

                def _do_nav_url() -> None:
                    try:
                        if not getattr(self_ec.webview, "IsDisposed", False) and self_ec.webview.CoreWebView2 is not None:
                            self_ec.webview.CoreWebView2.Navigate(clean_u)
                    except Exception as exc_nu:
                        logger.error("CoreWebView2.Navigate(%r) échoué : %s", clean_u, _format_hresult(exc_nu))

                form = getattr(self_ec, "form", None)
                if form is not None and getattr(form, "InvokeRequired", False):
                    from System import Action  # type: ignore
                    form.BeginInvoke(Action(_do_nav_url))
                else:
                    _do_nav_url()

            def _toggle_ubol_extension(enabled_flag: bool) -> None:
                ext = state.get("ubol_ext")
                if ext is None:
                    return
                # Exécuter EnableAsync sur le thread STA WinForms d'un onglet actif
                target_form = state.get("ubol_form")
                if target_form is None:
                    with tabs_lock:
                        for t_item in tabs.values():
                            if t_item.get("form") is not None:
                                target_form = t_item["form"]
                                break
                sched = state.get("ubol_scheduler")

                def _do_toggle() -> None:
                    try:
                        from System import Action  # type: ignore
                        from System.Threading.Tasks import Task  # type: ignore

                        t_en = ext.EnableAsync(bool(enabled_flag))

                        def _after(_t: Any) -> None:
                            try:
                                cur_en = bool(ext.IsEnabled)
                                state["ubol_enabled"] = cur_en
                                logger.info("uBlock Origin Lite EnableAsync(%s) -> IsEnabled=%s", enabled_flag, cur_en)
                                _emit_ipc({
                                    "event": "ubol_status",
                                    "loaded": True,
                                    "id": str(ext.Id),
                                    "name": str(ext.Name),
                                    "enabled": cur_en,
                                    "mode": "ubol_native",
                                })
                            except Exception as exc_af:
                                logger.warning("uBOL _after erreur : %s", exc_af)

                        if sched is not None:
                            t_en.ContinueWith(Action[Task](_after), sched)
                        else:
                            t_en.ContinueWith(Action[Task](_after))
                    except Exception as exc_tg:
                        logger.warning("EnableAsync erreur : %s", exc_tg)

                if target_form is not None:
                    try:
                        from System import Action  # type: ignore
                        target_form.BeginInvoke(Action(_do_toggle))
                        return
                    except Exception:
                        pass
                _do_toggle()

            def _ensure_ubol_loaded(cwv: Any, self_ec: Any) -> None:
                import ubol_manager as _ub_mgr

                if state.get("ubol_initialized") or state.get("ubol_loading") or _ub_mgr.is_profile_ubol_initialized(profile_key):
                    # Profil déjà initialisé : ne JAMAIS rappeler AddBrowserExtensionAsync sur les onglets 2, 3, ...
                    if state.get("ubol_ext") is not None:
                        _emit_ipc({
                            "event": "ubol_status",
                            "loaded": True,
                            "id": state.get("ubol_id", ""),
                            "name": state.get("ubol_name", "uBlock Origin Lite"),
                            "enabled": bool(state.get("ubol_enabled", adblocker.is_enabled())),
                            "mode": "ubol_native",
                        })
                    return
                ubol_dir = str(state.get("ubol_dir") or "")
                if not ubol_dir:
                    state["ubol_initialized"] = True
                    _emit_ipc({
                        "event": "ubol_status",
                        "loaded": False,
                        "enabled": adblocker.is_enabled(),
                        "mode": "filter_lists",
                        "domains": adblocker.domain_count,
                    })
                    return
                state["ubol_loading"] = True
                try:
                    profile = getattr(cwv, "Profile", None)
                    if profile is None or not hasattr(profile, "AddBrowserExtensionAsync"):
                        state["ubol_loading"] = False
                        state["ubol_initialized"] = True
                        _emit_ipc({
                            "event": "ubol_status",
                            "loaded": False,
                            "enabled": adblocker.is_enabled(),
                            "mode": "filter_lists",
                            "domains": adblocker.domain_count,
                        })
                        return
                    from System import Action  # type: ignore
                    from System.Threading.Tasks import Task  # type: ignore
                    from System.Collections.Generic import IReadOnlyList  # type: ignore
                    from Microsoft.Web.WebView2.Core import CoreWebView2BrowserExtension  # type: ignore

                    def _register_ext(ext: Any) -> None:
                        state["ubol_loading"] = False
                        state["ubol_initialized"] = True
                        _ub_mgr.mark_profile_ubol_initialized(profile_key)
                        state["ubol_ext"] = ext
                        state["ubol_id"] = str(ext.Id)
                        state["ubol_name"] = str(ext.Name)
                        state["ubol_form"] = self_ec.form
                        state["ubol_scheduler"] = self_ec.syncContextTaskScheduler
                        cur_en = bool(ext.IsEnabled)
                        state["ubol_enabled"] = cur_en
                        logger.info("uBlock Origin Lite chargé (1x/profil) : id=%s name=%s IsEnabled=%s", ext.Id, ext.Name, cur_en)
                        want_en = adblocker.is_enabled()
                        if cur_en != want_en:
                            _toggle_ubol_extension(want_en)
                        else:
                            _emit_ipc({
                                "event": "ubol_status",
                                "loaded": True,
                                "id": str(ext.Id),
                                "name": str(ext.Name),
                                "enabled": cur_en,
                                "mode": "ubol_native",
                            })

                    def _on_get_exts(t_list: Any) -> None:
                        try:
                            if not t_list.IsFaulted and t_list.Result is not None:
                                for existing in t_list.Result:
                                    nm = str(getattr(existing, "Name", "") or "")
                                    if "ublock" in nm.lower() or "ubo" in nm.lower():
                                        _register_ext(existing)
                                        return
                        except Exception as exc_l:
                            logger.warning("GetBrowserExtensionsAsync erreur : %s", _format_hresult(exc_l))
                        try:
                            logger.info("AddBrowserExtensionAsync(%s)...", ubol_dir)
                            t_add = profile.AddBrowserExtensionAsync(ubol_dir)

                            def _on_added(t_res: Any) -> None:
                                try:
                                    if not t_res.IsFaulted and t_res.Result is not None:
                                        _register_ext(t_res.Result)
                                        return
                                    err_msg = _format_hresult(t_res.Exception) if t_res.Exception is not None else "inconnue"
                                    logger.warning("AddBrowserExtensionAsync échoué : %s", err_msg)
                                except Exception as exc_add:
                                    logger.warning("AddBrowserExtensionAsync callback erreur : %s", _format_hresult(exc_add))
                                state["ubol_loading"] = False
                                state["ubol_initialized"] = True
                                _emit_ipc({
                                    "event": "ubol_status",
                                    "loaded": False,
                                    "enabled": adblocker.is_enabled(),
                                    "mode": "filter_lists",
                                    "domains": adblocker.domain_count,
                                })

                            t_add.ContinueWith(Action[Task[CoreWebView2BrowserExtension]](_on_added), self_ec.syncContextTaskScheduler)
                        except Exception as exc_a:
                            state["ubol_loading"] = False
                            state["ubol_initialized"] = True
                            logger.warning("AddBrowserExtensionAsync erreur : %s", _format_hresult(exc_a))
                            _emit_ipc({
                                "event": "ubol_status",
                                "loaded": False,
                                "enabled": adblocker.is_enabled(),
                                "mode": "filter_lists",
                                "domains": adblocker.domain_count,
                            })

                    t_get = profile.GetBrowserExtensionsAsync()
                    t_get.ContinueWith(Action[Task[IReadOnlyList[CoreWebView2BrowserExtension]]](_on_get_exts), self_ec.syncContextTaskScheduler)
                except Exception as exc_ext:
                    state["ubol_loading"] = False
                    state["ubol_initialized"] = True
                    logger.warning("Chargement uBOL WebView2 impossible : %s", _format_hresult(exc_ext))
                    _emit_ipc({
                        "event": "ubol_status",
                        "loaded": False,
                        "enabled": adblocker.is_enabled(),
                        "mode": "filter_lists",
                        "domains": adblocker.domain_count,
                    })

            def _patched_new_window(self_ec: Any, sender: Any, args: Any) -> None:
                try:
                    try:
                        args.Handled = True
                    except Exception:
                        try:
                            args.set_Handled(True)
                        except Exception:
                            pass
                    tab = _get_tab_by_uid(getattr(getattr(self_ec, "pywebview_window", None), "uid", ""))
                    if tab is None or tab.get("closing") or tab.get("disposed"):
                        return
                    target_uri = ""
                    try:
                        target_uri = str(getattr(args, "Uri", "") or "")
                    except Exception:
                        target_uri = ""
                    if not target_uri:
                        try:
                            target_uri = str(args.get_Uri() or "")
                        except Exception:
                            target_uri = ""
                    page_url = tab["tracker"].page_url
                    if is_magnet_url(target_uri):
                        tab["last_download_url"] = target_uri
                        tab["download_in_progress_until"] = time.monotonic() + 6.0
                        tab["error_url"] = ""
                        mag = parse_magnet_metadata(target_uri)
                        logger.info("WebView2 NewWindow magnet intercepté -> NetDrop (%s)", mag.get("name"))
                        _emit_ipc({
                            "event": "download_request",
                            "tab_id": tab["id"],
                            "payload": {
                                "url": target_uri,
                                "title": str(mag.get("name") or "Téléchargement Torrent"),
                                "page_url": page_url,
                                "source": "inapp_browser",
                                "is_torrent": True,
                                "is_magnet": True,
                            },
                        })
                        return
                    if adblocker.should_block_popup(target_uri, page_url):
                        _bump_blocked(tab, target_uri)
                        return
                    if target_uri.lower().startswith(("http://", "https://")):
                        _emit_ipc({
                            "event": "open_new_tab",
                            "tab_id": tab["id"],
                            "url": target_uri,
                            "referer": str(tab["tracker"].page_url or tab.get("last_loaded_url") or ""),
                            "private": bool(tab.get("private")),
                        })
                except Exception:
                    logger.error("Callback _patched_new_window erreur :\n%s", traceback.format_exc())

            def _patched_web_resource_response(self_ec: Any, sender: Any, args: Any) -> None:
                # Court-circuit total sur WebView2 : évite l'énumération COM de tous les headers de réponse
                # (_on_resp_received traite déjà flux/téléchargements/erreurs WhatsApp via Headers.Contains).
                return

            def _patched_web_resource_request(self_ec: Any, sender: Any, args: Any) -> None:
                try:
                    req_uri = str(args.Request.Uri or "")
                    # Fast-path zéro-COM : ne jamais inspecter ni bloquer les miniatures/médias YouTube sur le thread UI
                    if is_youtube_media_whitelisted_url(req_uri):
                        return
                    tab = _get_tab_by_uid(getattr(getattr(self_ec, "pywebview_window", None), "uid", ""))
                    if tab is None or tab.get("closing") or tab.get("disposed"):
                        return
                    res_ctx = ""
                    try:
                        res_ctx = str(getattr(args, "ResourceContext", "") or "")
                    except Exception:
                        res_ctx = ""
                    page_url = str(
                        tab["tracker"].page_url
                        or tab.get("pending_nav_url")
                        or tab.get("last_requested_url")
                        or tab.get("last_loaded_url")
                        or ""
                    )
                    req_ref = ""
                    try:
                        if args.Request.Headers.Contains("Referer"):
                            req_ref = str(args.Request.Headers.GetHeader("Referer") or "")
                    except Exception:
                        req_ref = ""
                    if not (
                        is_youtube_essential_url(req_uri)
                        or is_captcha_or_challenge_url(req_uri)
                        or is_captcha_or_challenge_url(page_url)
                        or is_builtin_safe_url(req_uri)
                        or is_builtin_safe_url(page_url)
                        or is_whatsapp_allowed_resource(req_uri, page_url, req_ref)
                        or is_safe_whitelisted_url(req_uri)
                    ):
                        if adblocker.is_enabled() and not adblocker.is_whitelisted(page_url):
                            if res_ctx == "Document":
                                try:
                                    args.Request.Headers.SetHeader("Sec-GPC", "1")
                                except Exception:
                                    pass
                            if adblocker.is_ad_url(req_uri, page_url):
                                resp = sender.Environment.CreateWebResourceResponse(
                                    None, 403, "Blocked", "Content-Type: text/plain"
                                )
                                args.Response = resp
                                _bump_blocked(tab, req_uri, category="ads")
                                return
                            if is_tracker_request(req_uri, page_url):
                                resp = sender.Environment.CreateWebResourceResponse(
                                    None, 403, "Blocked", "Content-Type: text/plain"
                                )
                                args.Response = resp
                                _bump_blocked(tab, req_uri, category="trackers")
                                return
                    is_dl_req = is_downloadable_file_url(req_uri) or (req_uri == tab.get("pending_nav_url"))
                    is_media_req = (not is_image_or_proxy_url(req_uri)) and (MEDIA_URL_RE.search(req_uri) or ".m3u8" in req_uri.lower() or is_fbcdn_video_url(req_uri))
                    if is_media_req or is_dl_req or res_ctx == "Document":
                        ref = ""
                        ua = ""
                        ck = ""
                        try:
                            for h in args.Request.Headers.GetEnumerator():
                                lk = str(h.Key).lower()
                                if lk == "referer":
                                    ref = str(h.Value)
                                elif lk == "user-agent":
                                    ua = str(h.Value)
                                elif lk == "cookie":
                                    ck = str(h.Value)
                        except Exception:
                            pass
                        if ref or ua or ck:
                            rm = tab["req_meta"]
                            rm[req_uri] = (ref, ua, ck)
                            if len(rm) > 120:
                                for old_k in list(rm.keys())[:-120]:
                                    rm.pop(old_k, None)
                        if is_media_req and is_fbcdn_video_url(req_uri):
                            rec = tab["tracker"].record(req_uri, referer=ref, user_agent=ua, cookie=ck)
                            if rec:
                                _emit_ipc({"event": "stream_detected", "tab_id": tab["id"], "stream": rec})
                except Exception:
                    logger.error("Callback _patched_web_resource_request erreur :\n%s", traceback.format_exc())
                return

            def _patched_on_webview_ready(self_ec: Any, sender: Any, args: Any) -> None:
                tab_uid = getattr(getattr(self_ec, "pywebview_window", None), "uid", "")
                tab = _get_tab_by_uid(tab_uid)
                cwv = None
                try:
                    if tab is None or tab.get("closing") or tab.get("disposed"):
                        return
                    if not args.IsSuccess:
                        err_msg = _format_hresult(getattr(args, "InitializationException", None))
                        logger.error("CoreWebView2InitializationCompleted échoué (tab=%s) : %s", tab["id"], err_msg)
                        _emit_ipc({"event": "tab_error", "tab_id": tab["id"], "message": err_msg})
                        return

                    # Sauvegarder la navigation demandée pendant l'init et différer la nav initiale d'_orig_on_ready
                    # afin d'attacher d'abord Settings, scripts document-start, permissions et tous les handlers.
                    pyw = getattr(self_ec, "pywebview_window", None)
                    pending_url = getattr(self_ec, "_pending_url", None) or getattr(pyw, "real_url", None)
                    pending_html = getattr(self_ec, "_pending_html", None) or getattr(pyw, "html", None)
                    self_ec._defer_initial_nav = True
                    try:
                        _orig_on_ready(self_ec, sender, args)
                    finally:
                        self_ec._defer_initial_nav = False
                    self_ec._cwv_ready = True
                    cwv = sender.CoreWebView2
                    tab["cwv"] = cwv
                    tab["wv_ctrl"] = sender
                    tab["ec"] = self_ec
                    _sync_worker_tab_bounds(tab, schedule_catchup=True)
                    _emit_ipc({"event": "webview_ready", "tab_id": tab["id"]})
                    s_obj = getattr(cwv, "Settings", None)
                    if s_obj is not None:
                        try:
                            if hasattr(s_obj, "AreDefaultScriptDialogsEnabled"):
                                s_obj.AreDefaultScriptDialogsEnabled = True
                            if hasattr(s_obj, "AreDefaultContextMenusEnabled"):
                                s_obj.AreDefaultContextMenusEnabled = True
                            if hasattr(s_obj, "IsScriptEnabled"):
                                s_obj.IsScriptEnabled = True
                            if hasattr(s_obj, "IsWebMessageEnabled"):
                                s_obj.IsWebMessageEnabled = True
                        except Exception as exc_dlg:
                            logger.debug("Settings scripts/dialogs : %s", exc_dlg)
                        try:
                            raw_ua = str(getattr(s_obj, "UserAgent", "") or "")
                            # Ne jamais écraser un UA natif propre ni injecter une version figée divergente des Client Hints
                            if "Mozilla/5.0" in raw_ua and "Chrome/" in raw_ua:
                                clean_ua = sanitize_webview_user_agent(raw_ua)
                                if clean_ua and clean_ua != raw_ua:
                                    s_obj.UserAgent = clean_ua
                                tab["user_agent"] = clean_ua or raw_ua
                            else:
                                tab["user_agent"] = raw_ua
                        except Exception as exc_ua:
                            logger.debug("Settings UserAgent : %s", exc_ua)
                    try:
                        prof = getattr(cwv, "Profile", None)
                        if prof is not None and hasattr(prof, "PreferredTrackingPreventionLevel"):
                            from Microsoft.Web.WebView2.Core import CoreWebView2TrackingPreventionLevel  # type: ignore
                            prof.PreferredTrackingPreventionLevel = getattr(CoreWebView2TrackingPreventionLevel, "None")
                    except Exception as exc_tp:
                        logger.debug("PreferredTrackingPreventionLevel : %s", exc_tp)
                    is_priv_tab = bool(tab.get("private"))
                    if is_priv_tab:
                        in_priv_actual = False
                        try:
                            prof = getattr(cwv, "Profile", None)
                            if prof is not None:
                                in_priv_actual = bool(getattr(prof, "IsInPrivateModeEnabled", False))
                        except Exception:
                            pass
                        try:
                            if s_obj is not None:
                                if hasattr(s_obj, "IsGeneralAutofillEnabled"):
                                    s_obj.IsGeneralAutofillEnabled = False
                                if hasattr(s_obj, "IsPasswordAutosaveEnabled"):
                                    s_obj.IsPasswordAutosaveEnabled = False
                        except Exception as exc_st:
                            logger.debug("Settings InPrivate autofill : %s", exc_st)
                        logger.info("Onglet privé prêt (tab=%s, IsInPrivateModeEnabled=%s)", tab["id"], in_priv_actual)
                        tab["in_private_enabled"] = in_priv_actual
                    else:
                        tab["in_private_enabled"] = False
                        try:
                            from Microsoft.Web.WebView2.Core import CoreWebView2MemoryUsageTargetLevel  # type: ignore
                            if hasattr(cwv, "MemoryUsageTargetLevel"):
                                cwv.MemoryUsageTargetLevel = CoreWebView2MemoryUsageTargetLevel.Normal
                        except Exception:
                            pass
                    try:
                        shield_js = (
                            f"window.__netdropAdblock = {'true' if adblocker.is_enabled() else 'false'};\n"
                            f"window.__ndNativeFloatOverlay = {'true' if state.get('native_float_overlay', False) else 'false'};\n"
                            + DOCUMENT_START_SHIELD_JS
                            + "\n"
                            + INJECTED_DETECTOR_JS
                        )
                        cwv.AddScriptToExecuteOnDocumentCreatedAsync(shield_js)
                    except Exception as exc:
                        logger.debug("AddScriptToExecuteOnDocumentCreatedAsync: %s", exc)
                    try:
                        all_saved_init = perm_store.list_all()
                        form_init = getattr(self_ec, "form", None)
                        for saved_orig, saved_perms in all_saved_init.items():
                            _apply_origin_permissions_to_webview(
                                cwv,
                                saved_orig,
                                form_obj=form_init,
                                explicit_perms=saved_perms,
                            )
                    except Exception as exc_pi:
                        logger.debug("Initialisation permissions WebView2 ignorée : %s", exc_pi)
                except Exception:
                    logger.error("Callback _patched_on_webview_ready erreur :\n%s", traceback.format_exc())
                    return
                finally:
                    if state.get("init_current_uid") == tab_uid:
                        state["init_current_uid"] = ""
                    state["init_in_progress"] = False
                    _schedule_drain(getattr(self_ec, "form", None))

                if cwv is None or tab is None or tab.get("closing") or tab.get("disposed"):
                    return

                try:
                    def _on_nav_start(_s: Any, nav_args: Any) -> None:
                        try:
                            if tab.get("closing") or tab.get("disposed"):
                                return
                            u = str(getattr(nav_args, "Uri", "") or "")
                            if u.lower().startswith("netdrop-security://back"):
                                nav_args.Cancel = True
                                tab["error_url"] = ""
                                if getattr(cwv, "CanGoBack", False):
                                    try:
                                        cwv.GoBack()
                                        return
                                    except Exception:
                                        pass
                                _navigate_tab_home(tab)
                                return
                            if u.lower().startswith("netdrop-security://proceed"):
                                nav_args.Cancel = True
                                parsed_p = urllib.parse.urlparse(u)
                                qs_p = urllib.parse.parse_qs(parsed_p.query)
                                target_u = str((qs_p.get("url") or [""])[0] or "").strip()
                                if target_u.lower().startswith(("http://", "https://")):
                                    threat_shield.allow_host_for_session(target_u)
                                    tab["error_url"] = ""
                                    try:
                                        cwv.Navigate(target_u)
                                    except Exception:
                                        pass
                                return
                            if is_magnet_url(u):
                                nav_args.Cancel = True
                                tab["last_download_url"] = u
                                tab["download_in_progress_until"] = time.monotonic() + 6.0
                                tab["error_url"] = ""
                                mag = parse_magnet_metadata(u)
                                logger.info("WebView2 NavigationStarting magnet intercepté -> NetDrop (%s)", mag.get("name"))
                                _emit_ipc({
                                    "event": "download_request",
                                    "tab_id": tab["id"],
                                    "payload": {
                                        "url": u,
                                        "title": str(mag.get("name") or "Téléchargement Torrent"),
                                        "page_url": str(tab.get("last_loaded_url") or tab["tracker"].page_url or ""),
                                        "source": "inapp_browser",
                                        "is_torrent": True,
                                        "is_magnet": True,
                                    },
                                })
                                if int(tab.get("committed_pages") or 0) == 0 and not tab.get("closing") and not tab.get("disposed"):
                                    with tabs_lock:
                                        total_tabs = len(tabs)
                                    if total_tabs > 1:
                                        tab["auto_close_requested"] = True
                                        _emit_ipc({
                                            "event": "download_tab_auto_close",
                                            "tab_id": tab["id"],
                                            "opener_tab_id": str(tab.get("opener_tab_id") or ""),
                                            "filename": str(mag.get("name") or ""),
                                            "url": u,
                                        })
                                return
                            if AdBlocker.is_blocked_external_scheme(u):
                                nav_args.Cancel = True
                                _bump_blocked(tab, u)
                                return
                            if u.lower().startswith(("http://", "https://")):
                                nav_orig = _normalize_origin(u)
                                if nav_orig and nav_orig != tab.get("last_perm_origin"):
                                    tab["last_perm_origin"] = nav_orig
                                    saved_nav_perms = perm_store.list_all().get(nav_orig)
                                    if saved_nav_perms:
                                        _apply_origin_permissions_to_webview(
                                            cwv,
                                            nav_orig,
                                            form_obj=getattr(self_ec, "form", None),
                                            explicit_perms=saved_nav_perms,
                                        )
                                is_bad, bad_dom = threat_shield.is_threat_url(u)
                                if is_bad:
                                    nav_args.Cancel = True
                                    tab["error_url"] = u
                                    _bump_blocked(tab, u, category="threats")
                                    try:
                                        cwv.NavigateToString(build_threat_warning_html(u, bad_dom))
                                    except Exception:
                                        pass
                                    _emit_ipc({"event": "url_changed", "tab_id": tab["id"], "url": u, "title": "Site dangereux bloqué"})
                                    _emit_ipc({"event": "loading_changed", "tab_id": tab["id"], "loading": False})
                                    return
                                if (
                                    adblocker.is_enabled()
                                    and not adblocker.is_whitelisted(u)
                                    and not is_youtube_essential_url(u)
                                    and not is_safe_whitelisted_url(u)
                                ):
                                    clean_u, removed_cnt = strip_tracking_params(u)
                                    if removed_cnt > 0 and clean_u != u:
                                        nav_args.Cancel = True
                                        _bump_blocked(tab, u, category="trackers")
                                        try:
                                            cwv.Navigate(clean_u)
                                        except Exception:
                                            pass
                                        return
                            nav_id = getattr(nav_args, "NavigationId", None)
                            is_local = (not u) or u.startswith(("data:", "about:"))
                            if is_local and (tab.get("error_url") or tab.get("download_status_shown")):
                                return
                            if not is_local:
                                prev_u = str(tab.get("last_loaded_url") or tab["tracker"].page_url or "")
                                if prev_u.startswith(("http://", "https://")) and prev_u != u:
                                    tab["prev_page_url"] = prev_u
                                tab["error_url"] = ""
                                tab["download_status_shown"] = False
                                tab["auto_close_requested"] = False
                                tab["pending_nav_url"] = u
                                tab["last_requested_url"] = u
                                if sanitize_bookmark_url(u) != sanitize_bookmark_url(str(tab.get("dns_retry_url") or "")):
                                    tab["dns_retry_url"] = ""
                                if nav_id is not None:
                                    nav_urls = tab["nav_urls"]
                                    nav_urls[nav_id] = u
                                    if len(nav_urls) > 20:
                                        for old_k in list(nav_urls.keys())[:-20]:
                                            nav_urls.pop(old_k, None)
                            tab["tracker"].reset_for_page("" if is_local else u)
                            tab["blocked_count"] = 0
                            tab["ads_blocked"] = 0
                            tab["trackers_blocked"] = 0
                            tab["threats_blocked"] = 0
                            _emit_ipc({"event": "ad_blocked", "tab_id": tab["id"], "count": 0, "ads": 0, "trackers": 0, "threats": 0, "url": ""})
                            _emit_ipc({"event": "loading_changed", "tab_id": tab["id"], "loading": not is_local, "url": "" if is_local else u})
                        except Exception:
                            logger.error("Callback _on_nav_start erreur :\n%s", traceback.format_exc())

                    def _on_nav_done(_s: Any, nav_args: Any) -> None:
                        try:
                            if tab.get("closing") or tab.get("disposed"):
                                return
                            is_ok = bool(getattr(nav_args, "IsSuccess", True))
                            cur_src = str(getattr(cwv, "Source", "") or "")
                            nav_id = getattr(nav_args, "NavigationId", None)
                            tracked_url = tab["nav_urls"].pop(nav_id, "") if nav_id is not None else ""
                            if not is_ok:
                                err_status = str(getattr(nav_args, "WebErrorStatus", "") or "")
                                try:
                                    http_code = int(getattr(nav_args, "HttpStatusCode", 0) or 0)
                                except Exception:
                                    http_code = 0
                                failed_url = sanitize_bookmark_url(
                                    tracked_url
                                    if tracked_url.startswith(("http://", "https://"))
                                    else (
                                        cur_src
                                        if cur_src.startswith(("http://", "https://"))
                                        else (
                                            str(tab.get("pending_nav_url") or "")
                                            if str(tab.get("pending_nav_url") or "").startswith(("http://", "https://"))
                                            else str(tab.get("last_requested_url") or "")
                                        )
                                    )
                                )
                                now_m = time.monotonic()
                                dl_recent = (
                                    now_m <= float(tab.get("download_in_progress_until") or 0.0)
                                    or now_m <= float(tab.get("download_response_until") or 0.0)
                                )
                                resp_ct = ""
                                resp_cd = ""
                                resp_info = tab["recent_download_responses"].get(failed_url)
                                if resp_info and now_m <= float(resp_info[0]):
                                    resp_ct = str(resp_info[1] or "")
                                    resp_cd = str(resp_info[2] or "")
                                if should_ignore_download_navigation_error(
                                    err_status,
                                    failed_url,
                                    download_recent=dl_recent,
                                    last_download_url=str(tab.get("last_download_url") or ""),
                                    content_type=resp_ct,
                                    content_disposition=resp_cd,
                                ):
                                    logger.info(
                                        "NavigationCompleted ignoré (téléchargement direct : tab=%s, status=%s, url=%s)",
                                        tab["id"], err_status, failed_url,
                                    )
                                    tab["error_url"] = ""
                                    last_ok = str(tab.get("last_loaded_url") or "")
                                    if int(tab.get("committed_pages") or 0) > 0 and last_ok.startswith(("http://", "https://")):
                                        tab["tracker"].page_url = last_ok
                                        ok_title = str(getattr(cwv, "DocumentTitle", "") or "").strip() or _domain_fallback_title(last_ok)
                                        if ok_title:
                                            tab["tracker"].set_page_title(ok_title)
                                        _emit_ipc({"event": "url_changed", "tab_id": tab["id"], "url": last_ok, "title": tab["tracker"].page_title})
                                    _emit_ipc({"event": "loading_changed", "tab_id": tab["id"], "loading": False})
                                    return
                                logger.info(
                                    "NavigationCompleted non-success (tab=%s, status=%s, http=%s, url=%s)",
                                    tab["id"], err_status, http_code, failed_url,
                                )
                                if should_retry_dns_navigation(err_status, failed_url, str(tab.get("dns_retry_url") or "")):
                                    tab["dns_retry_url"] = failed_url
                                    tab["last_requested_url"] = failed_url
                                    tab["error_url"] = ""
                                    logger.info(
                                        "HostNameNotResolved (tab=%s, url=%s) -> 1 nouvelle tentative silencieuse dans 600 ms",
                                        tab["id"], failed_url,
                                    )

                                    def _retry_dns_once(_url: str = failed_url, _tab: dict[str, Any] = tab, _cwv: Any = cwv) -> None:
                                        try:
                                            if _tab.get("closing") or _tab.get("disposed"):
                                                return
                                            if _tab.get("dns_retry_url") != _url:
                                                return

                                            def _exec_retry() -> None:
                                                try:
                                                    if _tab.get("closing") or _tab.get("disposed"):
                                                        return
                                                    if _tab.get("dns_retry_url") != _url:
                                                        return
                                                    _tab["pending_nav_url"] = _url
                                                    _tab["last_requested_url"] = _url
                                                    _cwv.Navigate(_url)
                                                except Exception as exc_rn:
                                                    logger.warning("Retry DNS Navigate(%r) échoué : %s", _url, _format_hresult(exc_rn))

                                            t_form = _tab.get("form")
                                            if t_form is not None and not getattr(t_form, "IsDisposed", False) and getattr(t_form, "InvokeRequired", False):
                                                from System import Action  # type: ignore
                                                t_form.BeginInvoke(Action(_exec_retry))
                                            else:
                                                _tab["window"].load_url(_url)
                                        except Exception as exc_rt:
                                            logger.warning("Timer retry DNS erreur : %s", exc_rt)

                                    retry_timer = threading.Timer(0.6, _retry_dns_once)
                                    retry_timer.daemon = True
                                    retry_timer.start()
                                    return
                                if should_show_custom_error_page(err_status, http_code, failed_url):
                                    if tab.get("error_url") == failed_url:
                                        _emit_ipc({"event": "loading_changed", "tab_id": tab["id"], "loading": False})
                                        return
                                    tab["error_url"] = failed_url
                                    tab["last_requested_url"] = failed_url
                                    tab["tracker"].page_url = failed_url
                                    tab["tracker"].set_page_title("Page inaccessible")
                                    try:
                                        cwv.NavigateToString(build_error_html(failed_url, format_network_error_reason(err_status)))
                                    except Exception:
                                        pass
                                    _emit_ipc({"event": "url_changed", "tab_id": tab["id"], "url": failed_url, "title": "Page inaccessible"})
                                    _emit_ipc({"event": "loading_changed", "tab_id": tab["id"], "loading": False})
                                    return
                                if err_status != "OperationCanceled":
                                    tab["error_url"] = ""
                                    display_url = cur_src if cur_src.startswith(("http://", "https://")) else failed_url
                                    if display_url:
                                        tab["tracker"].page_url = display_url
                                        cur_title = str(getattr(cwv, "DocumentTitle", "") or "").strip() or _domain_fallback_title(display_url)
                                        if cur_title:
                                            tab["tracker"].set_page_title(cur_title)
                                        _emit_ipc({"event": "url_changed", "tab_id": tab["id"], "url": display_url, "title": tab["tracker"].page_title})
                                _emit_ipc({"event": "loading_changed", "tab_id": tab["id"], "loading": False})
                                return
                            cur_title = str(getattr(cwv, "DocumentTitle", "") or "").strip()
                            is_local = (not cur_src) or cur_src.startswith(("data:", "about:"))
                            if not is_local:
                                tab["error_url"] = ""
                                tab["dns_retry_url"] = ""
                                tab["pending_nav_url"] = ""
                                tab["last_requested_url"] = cur_src
                                tab["committed_pages"] = int(tab.get("committed_pages") or 0) + 1
                                tab["last_loaded_url"] = cur_src
                                final_title = cur_title or _domain_fallback_title(cur_src)
                                if final_title:
                                    tab["tracker"].set_page_title(final_title)
                                _emit_ipc({"event": "url_changed", "tab_id": tab["id"], "url": cur_src, "title": tab["tracker"].page_title})
                                try:
                                    fav_u = str(getattr(cwv, "FaviconUri", "") or "").strip()
                                    if fav_u:
                                        _emit_ipc({"event": "favicon_changed", "tab_id": tab["id"], "url": cur_src, "favicon_uri": fav_u})
                                except Exception:
                                    pass
                            _sync_worker_tab_bounds(tab, schedule_catchup=True)
                            _emit_ipc({"event": "loading_changed", "tab_id": tab["id"], "loading": False})
                        except Exception:
                            logger.error("Callback _on_nav_done erreur :\n%s", traceback.format_exc())

                    def _on_title_changed(_s: Any, _a: Any) -> None:
                        try:
                            if tab.get("closing") or tab.get("disposed"):
                                return
                            cur_src = str(getattr(cwv, "Source", "") or "")
                            is_local = (not cur_src) or cur_src.startswith(("data:", "about:"))
                            raw_t = str(getattr(cwv, "DocumentTitle", "") or "").strip()
                            if is_local:
                                if tab.get("download_status_shown"):
                                    dl_u = str(tab.get("last_download_url") or "")
                                    tab["tracker"].set_page_title("Téléchargement lancé dans NetDrop")
                                    _emit_ipc({"event": "url_changed", "tab_id": tab["id"], "url": dl_u, "title": "Téléchargement lancé dans NetDrop"})
                                    return
                                if tab.get("error_url"):
                                    err_u = tab["error_url"]
                                    tab["tracker"].set_page_title(raw_t or "Page inaccessible")
                                    _emit_ipc({"event": "url_changed", "tab_id": tab["id"], "url": err_u, "title": tab["tracker"].page_title})
                                    return
                                if raw_t:
                                    tab["tracker"].set_page_title(raw_t)
                                    _emit_ipc({"event": "url_changed", "tab_id": tab["id"], "url": "", "title": raw_t})
                                return
                            final_t = raw_t or _domain_fallback_title(cur_src)
                            if final_t:
                                tab["tracker"].set_page_title(final_t)
                            _emit_ipc({"event": "url_changed", "tab_id": tab["id"], "url": cur_src, "title": tab["tracker"].page_title})
                        except Exception:
                            logger.error("Callback _on_title_changed erreur :\n%s", traceback.format_exc())

                    def _sync_spa_navigation(_s: Any, _a: Any) -> None:
                        try:
                            if tab.get("closing") or tab.get("disposed"):
                                return
                            cur_src = str(getattr(cwv, "Source", "") or "")
                            if not cur_src or cur_src.startswith(("data:", "about:")):
                                return
                            if cur_src != tab["tracker"].page_url:
                                tab["tracker"].reset_for_page(cur_src)
                                tab["req_meta"].clear()
                                tab["last_loaded_url"] = cur_src
                                _emit_ipc({"event": "stream_cleared", "tab_id": tab["id"]})
                            raw_t = str(getattr(cwv, "DocumentTitle", "") or "").strip()
                            final_t = raw_t or _domain_fallback_title(cur_src)
                            if final_t:
                                tab["tracker"].set_page_title(final_t)
                            _emit_ipc({"event": "url_changed", "tab_id": tab["id"], "url": cur_src, "title": tab["tracker"].page_title})
                        except Exception:
                            logger.error("Callback _sync_spa_navigation erreur :\n%s", traceback.format_exc())

                    _on_source_changed = _sync_spa_navigation
                    _on_history_changed = _sync_spa_navigation

                    def _on_download_starting(_s: Any, dl_args: Any) -> None:
                        try:
                            if tab.get("closing") or tab.get("disposed"):
                                return
                            op = getattr(dl_args, "DownloadOperation", None)
                            dl_url = str(getattr(op, "Uri", "") or "").strip()
                            if not dl_url:
                                dl_url = str(
                                    tab.get("pending_nav_url")
                                    or getattr(cwv, "Source", "")
                                    or tab["tracker"].page_url
                                    or ""
                                ).strip()
                            rfp = str(getattr(dl_args, "ResultFilePath", "") or getattr(op, "ResultFilePath", "") or "")
                            cd = str(getattr(op, "ContentDisposition", "") or "")
                            mime = str(getattr(op, "MimeType", "") or "")
                            try:
                                total_bytes = int(getattr(op, "TotalBytesToReceive", 0) or 0)
                            except Exception:
                                total_bytes = 0
                            can_resume = bool(getattr(op, "CanResume", False))
                            suggested_name = extract_download_filename(rfp, cd, dl_url)

                            # Enregistrer AVANT d'annuler ou rediriger le téléchargement natif WebView2
                            tab["last_download_url"] = dl_url
                            tab["last_download_filename"] = suggested_name
                            tab["download_in_progress_until"] = time.monotonic() + 5.0
                            tab["error_url"] = ""

                            # blob: / data: (ex. MEGA, exports JS) -> laisser WebView2 télécharger vers Downloads\NetDrop\<Catégorie>
                            if dl_url.lower().startswith(("blob:", "data:")):
                                safe_name = suggested_name or "telechargement.bin"
                                cat_dir = get_category_download_dir(safe_name)
                                target_path = make_unique_path(cat_dir, safe_name)
                                dl_args.ResultFilePath = str(target_path)
                                dl_args.Cancel = False
                                dl_args.Handled = True
                                dl_id = f"wv_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"
                                dl_started_at = time.monotonic()
                                logger.info(
                                    "WebView2 DownloadStarting blob/data -> %s (tab=%s, url=%s)",
                                    target_path, tab["id"], dl_url[:80],
                                )
                                _emit_ipc({
                                    "event": "native_download_progress",
                                    "tab_id": tab["id"],
                                    "payload": {
                                        "type": "download_progress",
                                        "download_id": dl_id,
                                        "title": target_path.name,
                                        "url": dl_url[:120],
                                        "status": "downloading",
                                        "progress": 0.0,
                                        "downloaded_bytes": 0,
                                        "total_bytes": total_bytes,
                                        "speed_mbps": 0.0,
                                        "eta_seconds": None,
                                        "can_resume": False,
                                        "segments": [],
                                        "saved_path": str(target_path),
                                        "error": "",
                                        "mode": "native_blob",
                                    },
                                })
                                if op is not None:
                                    def _emit_native_state(_s2: Any = None, _a2: Any = None) -> None:
                                        try:
                                            br = int(getattr(op, "BytesReceived", 0) or 0)
                                            tb = int(getattr(op, "TotalBytesToReceive", total_bytes) or total_bytes)
                                            st_raw = str(getattr(op, "State", "") or "").lower()
                                            elapsed = max(0.05, time.monotonic() - dl_started_at)
                                            spd = (br / (1024.0 * 1024.0)) / elapsed
                                            if "completed" in st_raw:
                                                status_s = "completed"
                                                prog = 1.0
                                            elif "interrupted" in st_raw:
                                                reason = str(getattr(op, "InterruptReason", "") or "")
                                                status_s = "cancelled" if "cancel" in reason.lower() else "error"
                                                prog = (br / tb) if tb > 0 else 0.0
                                            else:
                                                status_s = "downloading"
                                                prog = min(0.99, br / tb) if tb > 0 else 0.0
                                            _emit_ipc({
                                                "event": "native_download_progress",
                                                "tab_id": tab["id"],
                                                "payload": {
                                                    "type": "download_progress",
                                                    "download_id": dl_id,
                                                    "title": target_path.name,
                                                    "url": dl_url[:120],
                                                    "status": status_s,
                                                    "progress": max(0.0, min(1.0, prog)),
                                                    "downloaded_bytes": br,
                                                    "total_bytes": max(tb, br) if status_s == "completed" else tb,
                                                    "speed_mbps": spd,
                                                    "eta_seconds": 0.0 if status_s == "completed" else None,
                                                    "can_resume": False,
                                                    "segments": [],
                                                    "saved_path": str(target_path),
                                                    "error": "" if status_s != "error" else str(getattr(op, "InterruptReason", "Échec du téléchargement")),
                                                    "mode": "native_blob",
                                                },
                                            })
                                            if status_s == "completed":
                                                _emit_ipc({
                                                    "event": "native_download_progress",
                                                    "tab_id": tab["id"],
                                                    "payload": {
                                                        "type": "download_completed",
                                                        "download_id": dl_id,
                                                        "title": target_path.name,
                                                        "saved_path": str(target_path),
                                                    },
                                                })
                                        except Exception:
                                            pass

                                    try:
                                        if hasattr(op, "BytesReceivedChanged"):
                                            op.BytesReceivedChanged += _emit_native_state
                                            tab["handlers"].append((op, "BytesReceivedChanged", _emit_native_state))
                                        if hasattr(op, "StateChanged"):
                                            op.StateChanged += _emit_native_state
                                            tab["handlers"].append((op, "StateChanged", _emit_native_state))
                                    except Exception:
                                        pass
                                return

                            dl_args.Cancel = True
                            dl_args.Handled = True

                            meta = tab["req_meta"].get(dl_url) or ("", "", "")
                            ref = str(
                                meta[0]
                                or tab.get("prev_page_url")
                                or tab.get("last_loaded_url")
                                or tab.get("opener_url")
                                or ""
                            ).strip()
                            ua = str(meta[1] or tab.get("user_agent") or "").strip()
                            ck = str(meta[2] or "").strip()
                            headers: dict[str, str] = {}
                            if ref:
                                headers["Referer"] = ref
                            if ua:
                                headers["User-Agent"] = ua
                            if ck:
                                headers["Cookie"] = ck

                            is_tor_dl = is_torrent_url(dl_url, mime, cd) or suggested_name.lower().endswith(".torrent")
                            payload: dict[str, Any] = {
                                "url": dl_url,
                                "title": suggested_name or dl_url,
                                "suggested_filename": suggested_name,
                                "filesize": total_bytes,
                                "can_resume": can_resume,
                                "mime_type": mime,
                                "content_disposition": cd,
                                "referer": ref,
                                "user_agent": ua,
                                "page_url": ref or dl_url,
                                "http_headers": headers,
                                "source": "inapp_browser",
                                "is_direct_download": not is_tor_dl,
                                "is_torrent": bool(is_tor_dl),
                            }
                            logger.info(
                                "WebView2 DownloadStarting intercepté -> NetDrop (tab=%s, file=%s, size=%s, torrent=%s, url=%s)",
                                tab["id"], suggested_name, total_bytes, is_tor_dl, dl_url,
                            )

                            finalized = {"done": False}

                            def _finalize_download_handoff(extra_cookie: str = "") -> None:
                                if finalized["done"]:
                                    return
                                finalized["done"] = True
                                if extra_cookie and not payload["http_headers"].get("Cookie"):
                                    payload["http_headers"]["Cookie"] = extra_cookie
                                if is_tor_dl and dl_url.lower().startswith(("http://", "https://")):
                                    def _fetch_tor() -> None:
                                        import tempfile
                                        import urllib.request
                                        try:
                                            tdir = Path(tempfile.gettempdir()) / "netdrop_torrents"
                                            tdir.mkdir(parents=True, exist_ok=True)
                                            req = urllib.request.Request(dl_url, headers=dict(payload["http_headers"]))
                                            with urllib.request.urlopen(req, timeout=20) as r:
                                                data = r.read(10 * 1024 * 1024)
                                            safe_tname = suggested_name if suggested_name.lower().endswith(".torrent") else f"nd_{uuid.uuid4().hex[:8]}.torrent"
                                            tor_path = tdir / safe_tname
                                            tor_path.write_bytes(data)
                                            payload["torrent_file_path"] = str(tor_path)
                                        except Exception as exc_tor:
                                            logger.warning("Téléchargement .torrent distant échoué (%s) : %s", dl_url, exc_tor)
                                        _emit_ipc({"event": "download_request", "tab_id": tab["id"], "payload": payload})
                                    threading.Thread(target=_fetch_tor, daemon=True).start()
                                else:
                                    _emit_ipc({"event": "download_request", "tab_id": tab["id"], "payload": payload})
                                if not tab.get("private"):
                                    threading.Thread(target=lambda: _export_cookies_all(tab["window"], force=True), daemon=True).start()
                                if int(tab.get("committed_pages") or 0) == 0 and not tab.get("closing") and not tab.get("disposed"):
                                    with tabs_lock:
                                        total_tabs = len(tabs)
                                    if total_tabs > 1:
                                        tab["auto_close_requested"] = True
                                        _emit_ipc({
                                            "event": "download_tab_auto_close",
                                            "tab_id": tab["id"],
                                            "opener_tab_id": str(tab.get("opener_tab_id") or ""),
                                            "filename": suggested_name,
                                            "url": dl_url,
                                        })
                                    else:
                                        tab["download_status_shown"] = True
                                        tab["tracker"].set_page_title("Téléchargement lancé dans NetDrop")
                                        try:
                                            cwv.NavigateToString(build_download_started_html(suggested_name, dl_url))
                                        except Exception:
                                            pass
                                        _emit_ipc({
                                            "event": "url_changed",
                                            "tab_id": tab["id"],
                                            "url": dl_url,
                                            "title": "Téléchargement lancé dans NetDrop",
                                        })

                            cm = getattr(cwv, "CookieManager", None)
                            if cm is not None and dl_url.startswith(("http://", "https://")) and not payload["http_headers"].get("Cookie"):
                                try:
                                    from System import Action  # type: ignore
                                    from System.Threading.Tasks import Task  # type: ignore

                                    t_ck = cm.GetCookiesAsync(dl_url)

                                    def _on_cookies(_t: Any) -> None:
                                        ck_str = ""
                                        try:
                                            if not t_ck.IsFaulted and t_ck.Result is not None:
                                                pairs = []
                                                for c_obj in t_ck.Result:
                                                    cn = str(getattr(c_obj, "Name", "") or "").strip()
                                                    cv = str(getattr(c_obj, "Value", "") or "")
                                                    if cn:
                                                        pairs.append(f"{cn}={cv}")
                                                ck_str = "; ".join(pairs)
                                        except Exception:
                                            ck_str = ""
                                        _finalize_download_handoff(ck_str)

                                    t_ck.ContinueWith(Action[Task](_on_cookies), self_ec.syncContextTaskScheduler)
                                    return
                                except Exception as exc_ck:
                                    logger.debug("GetCookiesAsync pour téléchargement direct : %s", exc_ck)
                            _finalize_download_handoff("")
                        except Exception:
                            logger.error("Callback _on_download_starting erreur :\n%s", traceback.format_exc())

                    def _on_audio(_s: Any, _a: Any) -> None:
                        try:
                            if tab.get("closing") or tab.get("disposed"):
                                return
                            playing = bool(cwv.IsDocumentPlayingAudio)
                            muted = bool(cwv.IsMuted)
                            _emit_ipc({"event": "audio_changed", "tab_id": tab["id"], "playing": playing, "muted": muted})
                        except Exception:
                            logger.error("Callback _on_audio erreur :\n%s", traceback.format_exc())

                    def _on_fullscreen(_s: Any, _a: Any) -> None:
                        try:
                            if tab.get("closing") or tab.get("disposed"):
                                return
                            fs = bool(cwv.ContainsFullScreenElement)
                            _emit_ipc({"event": "fullscreen_changed", "tab_id": tab["id"], "fullscreen": fs})
                        except Exception:
                            logger.error("Callback _on_fullscreen erreur :\n%s", traceback.format_exc())

                    def _on_web_message(_s: Any, msg_args: Any) -> None:
                        try:
                            if tab.get("closing") or tab.get("disposed"):
                                return
                            raw_msg = ""
                            try:
                                raw_msg = str(msg_args.TryGetWebMessageAsString() or "")
                            except Exception:
                                raw_msg = ""
                            if not raw_msg:
                                try:
                                    raw_json = str(getattr(msg_args, "WebMessageAsJson", "") or "")
                                    if raw_json:
                                        parsed = json.loads(raw_json)
                                        raw_msg = parsed if isinstance(parsed, str) else raw_json
                                except Exception:
                                    return
                            if not raw_msg or ('"__netdrop"' not in raw_msg and '"netdrop_download_video"' not in raw_msg):
                                return
                            try:
                                data = json.loads(raw_msg)
                            except Exception:
                                return
                            if not isinstance(data, dict):
                                return
                            mtype = str(data.get("type") or "")
                            if not data.get("__netdrop") and mtype != "netdrop_download_video":
                                return
                            if mtype in ("request_download", "netdrop_download_video"):
                                t_title = str(data.get("title") or "") or tab["tracker"].page_title
                                t_page = tab["tracker"].page_url or str(data.get("page_url") or "")
                                payload = tab["tracker"].resolve_download_payload(
                                    explicit_url=str(data.get("url") or ""),
                                    explicit_title=t_title,
                                    explicit_referer=t_page,
                                    explicit_post_url=str(data.get("post_url") or ""),
                                )
                                _emit_ipc({"event": "download_request", "tab_id": tab["id"], "payload": payload})
                                if not tab["private"]:
                                    threading.Thread(target=lambda: _export_cookies_all(tab["window"], force=True), daemon=True).start()
                            elif mtype == "report_stream":
                                s_url = str(data.get("url") or "")
                                meta = tab["req_meta"].get(s_url) or (str(data.get("page_url") or tab["tracker"].page_url), "", "")
                                ref = meta[0] if len(meta) > 0 else ""
                                ua = meta[1] if len(meta) > 1 else ""
                                ck = meta[2] if len(meta) > 2 else ""
                                if data.get("title") and (data.get("is_top") is True or not tab["tracker"].page_title):
                                    tab["tracker"].set_page_title(str(data["title"]))
                                entry = tab["tracker"].record(
                                    s_url,
                                    referer=ref,
                                    user_agent=ua,
                                    is_master=bool(data.get("is_master")),
                                    cookie=ck,
                                )
                                if entry:
                                    _emit_ipc({"event": "stream_detected", "tab_id": tab["id"], "stream": entry, "title": tab["tracker"].page_title})
                            elif mtype == "report_page":
                                if data.get("is_top") is False:
                                    return
                                p_url = str(data.get("page_url") or "")
                                if (not p_url or p_url.startswith(("data:", "about:"))) and tab.get("error_url"):
                                    return
                                if p_url and p_url != tab["tracker"].page_url:
                                    tab["tracker"].reset_for_page(p_url)
                                if data.get("title"):
                                    tab["tracker"].set_page_title(str(data["title"]))
                                _emit_ipc({"event": "url_changed", "tab_id": tab["id"], "url": p_url, "title": tab["tracker"].page_title})
                            elif mtype == "retry_navigation":
                                retry_url = sanitize_bookmark_url(
                                    str(
                                        data.get("url")
                                        or tab.get("last_requested_url")
                                        or tab.get("error_url")
                                        or tab["tracker"].page_url
                                        or ""
                                    )
                                )
                                if retry_url:
                                    tab["error_url"] = ""
                                    tab["dns_retry_url"] = ""
                                    tab["pending_nav_url"] = retry_url
                                    tab["last_requested_url"] = retry_url
                                    tab["tracker"].reset_for_page(retry_url)
                                    _emit_ipc({"event": "loading_changed", "tab_id": tab["id"], "loading": True, "url": retry_url})
                                    _emit_ipc({"event": "url_changed", "tab_id": tab["id"], "url": retry_url, "title": _domain_fallback_title(retry_url)})
                                    tab["window"].load_url(retry_url)
                            elif mtype == "report_ad_blocked":
                                _bump_blocked(tab, str(data.get("url") or ""))
                            elif mtype == "web_notification":
                                n_url = str(data.get("page_url") or tab["tracker"].page_url or "")
                                _emit_web_notification_dedup(
                                    tab["id"],
                                    n_url,
                                    str(data.get("title") or ""),
                                    str(data.get("body") or ""),
                                )
                            elif mtype == "request_new_tab":
                                u_new = str(data.get("url") or "").strip()
                                if u_new and not adblocker.should_block_popup(u_new, tab["tracker"].page_url):
                                    _emit_ipc({
                                        "event": "open_new_tab",
                                        "tab_id": tab["id"],
                                        "url": u_new,
                                        "referer": str(tab["tracker"].page_url or tab.get("last_loaded_url") or ""),
                                        "private": bool(tab.get("private")),
                                    })
                                elif u_new:
                                    _bump_blocked(tab, u_new)
                            elif mtype == "page_clicked":
                                _emit_ipc({"event": "page_clicked", "tab_id": tab["id"]})
                            elif mtype == "page_stuck_detected":
                                _emit_ipc({
                                    "event": "page_repair_needed",
                                    "tab_id": tab["id"],
                                    "url": str(data.get("url") or tab["tracker"].page_url or ""),
                                    "reason": str(data.get("reason") or "initial_startup_timeout"),
                                })
                            elif mtype == "page_healthy":
                                _emit_ipc({
                                    "event": "page_repair_cleared",
                                    "tab_id": tab["id"],
                                    "url": str(data.get("url") or ""),
                                })
                            elif mtype == "shortcut":
                                _emit_ipc({
                                    "event": "shortcut",
                                    "tab_id": tab["id"],
                                    "key": str(data.get("key") or ""),
                                    "shift": bool(data.get("shift")),
                                })
                        except Exception:
                            logger.error("Callback _on_web_message erreur :\n%s", traceback.format_exc())

                    def _on_frame_created(_s: Any, fc_args: Any) -> None:
                        try:
                            if tab.get("closing") or tab.get("disposed"):
                                return
                            frame = getattr(fc_args, "Frame", None)
                            if frame is not None and hasattr(frame, "WebMessageReceived"):
                                frame.WebMessageReceived += _on_web_message
                                tab["handlers"].append((frame, "WebMessageReceived", _on_web_message))
                        except Exception:
                            logger.error("Callback _on_frame_created erreur :\n%s", traceback.format_exc())

                    def _on_resp_received(_s: Any, r_args: Any) -> None:
                        try:
                            if tab.get("closing") or tab.get("disposed"):
                                return
                            req_uri = str(r_args.Request.Uri or "")
                            if not req_uri or is_youtube_media_whitelisted_url(req_uri) or IGNORE_SEGMENT_RE.search(req_uri):
                                return
                            status_code = 0
                            try:
                                if r_args.Response is not None:
                                    status_code = int(getattr(r_args.Response, "StatusCode", 0) or 0)
                            except Exception:
                                status_code = 0
                            if status_code < 400:
                                _path_no_q = req_uri.split("?", 1)[0].split("#", 1)[0].lower()
                                if _path_no_q.endswith((
                                    ".js", ".mjs", ".css", ".woff", ".woff2", ".ttf", ".otf",
                                    ".svg", ".png", ".jpg", ".jpeg", ".webp", ".avif", ".gif",
                                    ".ico", ".wasm", ".map",
                                )) and not is_downloadable_file_url(req_uri):
                                    return
                            eff_page = str(
                                tab["tracker"].page_url
                                or tab.get("pending_nav_url")
                                or tab.get("last_loaded_url")
                                or ""
                            )
                            if status_code >= 400 and is_whatsapp_host_url(eff_page):
                                low_u = req_uri.lower()
                                is_critical_wa = (
                                    "static.whatsapp.net" in low_u
                                    or (
                                        any(d in low_u for d in ("whatsapp.net", "fbcdn.net", "cdninstagram.com"))
                                        and bool(re.search(r"\.(?:js|css)(?:[?#]|$)", low_u))
                                    )
                                )
                                if is_critical_wa:
                                    logger.warning(
                                        "Ressource critique WhatsApp en échec (tab=%s, HTTP %s, url=%s)",
                                        tab["id"], status_code, req_uri[:160],
                                    )
                                    _emit_ipc({
                                        "event": "page_repair_needed",
                                        "tab_id": tab["id"],
                                        "url": eff_page,
                                        "reason": f"HTTP {status_code}",
                                    })
                            ct = ""
                            try:
                                if r_args.Response is not None and r_args.Response.Headers.Contains("Content-Type"):
                                    ct = str(r_args.Response.Headers.GetHeader("Content-Type") or "")
                            except Exception:
                                ct = ""
                            if is_image_or_proxy_url(req_uri) or (ct and is_allowed_media_content_type(ct, req_uri) is False):
                                tab["tracker"].purge(req_uri)
                            cd = ""
                            try:
                                if r_args.Response is not None and r_args.Response.Headers.Contains("Content-Disposition"):
                                    cd = str(r_args.Response.Headers.GetHeader("Content-Disposition") or "")
                            except Exception:
                                cd = ""
                            if is_download_response_headers(ct, cd) or is_downloadable_file_url(req_uri):
                                now_m = time.monotonic()
                                rdr = tab["recent_download_responses"]
                                rdr[req_uri] = (now_m + 10.0, ct, cd)
                                if len(rdr) > 30:
                                    for old_k in list(rdr.keys())[:-30]:
                                        rdr.pop(old_k, None)
                                if is_download_response_headers(ct, cd) or req_uri == tab.get("pending_nav_url"):
                                    tab["download_response_until"] = now_m + 5.0
                            if is_image_or_proxy_url(req_uri) or (ct and is_allowed_media_content_type(ct, req_uri) is False):
                                return
                            if not (MEDIA_CONTENT_TYPE_RE.search(ct) or is_fbcdn_video_url(req_uri, ct) or is_allowed_media_content_type(ct, req_uri) is True):
                                return
                            meta = tab["req_meta"].get(req_uri) or ("", "", "")
                            ref = meta[0] if len(meta) > 0 else ""
                            ua = meta[1] if len(meta) > 1 else ""
                            ck = meta[2] if len(meta) > 2 else ""
                            rec = tab["tracker"].record(req_uri, content_type=ct, referer=ref, user_agent=ua, cookie=ck)
                            if rec:
                                _emit_ipc({"event": "stream_detected", "tab_id": tab["id"], "stream": rec})
                        except Exception:
                            logger.error("Callback _on_resp_received erreur :\n%s", traceback.format_exc())

                    cwv.NavigationStarting += _on_nav_start
                    tab["handlers"].append((cwv, "NavigationStarting", _on_nav_start))
                    cwv.NavigationCompleted += _on_nav_done
                    tab["handlers"].append((cwv, "NavigationCompleted", _on_nav_done))
                    def _on_favicon_changed(_s: Any, _a: Any) -> None:
                        try:
                            if tab.get("closing") or tab.get("disposed"):
                                return
                            cur_src = str(getattr(cwv, "Source", "") or "")
                            fav_u = str(getattr(cwv, "FaviconUri", "") or "").strip()
                            if cur_src and fav_u:
                                _emit_ipc({"event": "favicon_changed", "tab_id": tab["id"], "url": cur_src, "favicon_uri": fav_u})
                        except Exception:
                            pass

                    def _on_permission_requested(_s: Any, perm_args: Any) -> None:
                        try:
                            if tab.get("closing") or tab.get("disposed"):
                                return
                            kind = normalize_permission_kind(getattr(perm_args, "PermissionKind", ""))
                            if not kind:
                                return
                            orig = _normalize_origin(str(getattr(perm_args, "Uri", "") or tab["tracker"].page_url or ""))
                            if not orig:
                                return
                            saved = perm_store.get(orig, kind)
                            from Microsoft.Web.WebView2.Core import CoreWebView2PermissionState  # type: ignore
                            if saved == "allow":
                                perm_args.State = CoreWebView2PermissionState.Allow
                                try:
                                    perm_args.SavesInProfile = True
                                except Exception:
                                    pass
                                try:
                                    perm_args.Handled = True
                                except Exception:
                                    pass
                                return
                            if saved == "deny":
                                perm_args.State = CoreWebView2PermissionState.Deny
                                try:
                                    perm_args.SavesInProfile = True
                                except Exception:
                                    pass
                                try:
                                    perm_args.Handled = True
                                except Exception:
                                    pass
                                return
                            deferral = perm_args.GetDeferral()
                            req_id = f"perm_{uuid.uuid4().hex[:10]}"
                            pending_permissions[req_id] = (perm_args, deferral, orig, kind, tab["id"], getattr(self_ec, "form", None))
                            host = (urllib.parse.urlparse(orig).hostname or orig).strip().lower()
                            if host.startswith("www."):
                                host = host[4:]
                            _emit_ipc({
                                "event": "permission_requested",
                                "req_id": req_id,
                                "tab_id": tab["id"],
                                "origin": orig,
                                "domain": host,
                                "kind": kind,
                            })
                        except Exception:
                            logger.error("Callback _on_permission_requested erreur :\n%s", traceback.format_exc())

                    def _on_notification_received(_s: Any, notif_args: Any) -> None:
                        try:
                            if tab.get("closing") or tab.get("disposed"):
                                return
                            notif_obj = getattr(notif_args, "Notification", None)
                            sender_uri = str(getattr(notif_args, "SenderOrigin", "") or tab["tracker"].page_url or "")
                            title_n = str(getattr(notif_obj, "Title", "") or "") if notif_obj is not None else ""
                            body_n = str(getattr(notif_obj, "Body", "") or "") if notif_obj is not None else ""
                            try:
                                notif_args.Handled = True
                            except Exception:
                                pass
                            _emit_web_notification_dedup(tab["id"], sender_uri, title_n, body_n)
                        except Exception:
                            logger.error("Callback _on_notification_received erreur :\n%s", traceback.format_exc())

                    def _on_context_menu_requested(_s: Any, cm_args: Any) -> None:
                        try:
                            if tab.get("closing") or tab.get("disposed"):
                                return
                            target_info = getattr(cm_args, "ContextMenuTarget", None)
                            if target_info is None:
                                return
                            has_link = bool(getattr(target_info, "HasLinkUri", False))
                            link_uri = str(getattr(target_info, "LinkUri", "") or "").strip() if has_link else ""
                            if not link_uri.lower().startswith(("http://", "https://")):
                                return
                            menu_items = getattr(cm_args, "MenuItems", None)
                            if menu_items is None:
                                return
                            # Retirer toute entrée ouvrant une fenêtre externe / Edge
                            try:
                                for idx in range(int(menu_items.Count) - 1, -1, -1):
                                    it_name = str(getattr(menu_items[idx], "Name", "") or "").lower()
                                    if "newwindow" in it_name or "new_window" in it_name:
                                        menu_items.RemoveAt(idx)
                            except Exception:
                                pass
                            from Microsoft.Web.WebView2.Core import CoreWebView2ContextMenuItemKind  # type: ignore
                            new_tab_item = cwv.Environment.CreateContextMenuItem(
                                "Ouvrir le lien dans un nouvel onglet",
                                None,
                                CoreWebView2ContextMenuItemKind.Command,
                            )

                            def _on_cm_open_new_tab(_sender: Any, _evt: Any, _u: str = link_uri) -> None:
                                try:
                                    if not adblocker.should_block_popup(_u, tab["tracker"].page_url):
                                        _emit_ipc({
                                            "event": "open_new_tab",
                                            "tab_id": tab["id"],
                                            "url": _u,
                                            "referer": str(tab["tracker"].page_url or tab.get("last_loaded_url") or ""),
                                            "private": bool(tab.get("private")),
                                        })
                                except Exception:
                                    pass

                            new_tab_item.CustomItemSelected += _on_cm_open_new_tab
                            menu_items.Insert(0, new_tab_item)
                        except Exception:
                            logger.debug("Callback _on_context_menu_requested erreur :\n%s", traceback.format_exc())

                    if hasattr(cwv, "ContextMenuRequested"):
                        try:
                            cwv.ContextMenuRequested += _on_context_menu_requested
                            tab["handlers"].append((cwv, "ContextMenuRequested", _on_context_menu_requested))
                        except Exception:
                            pass
                    if hasattr(cwv, "PermissionRequested"):
                        try:
                            cwv.PermissionRequested += _on_permission_requested
                            tab["handlers"].append((cwv, "PermissionRequested", _on_permission_requested))
                        except Exception:
                            pass
                    if hasattr(cwv, "NotificationReceived"):
                        try:
                            cwv.NotificationReceived += _on_notification_received
                            tab["handlers"].append((cwv, "NotificationReceived", _on_notification_received))
                        except Exception:
                            pass
                    if hasattr(cwv, "DocumentTitleChanged"):
                        cwv.DocumentTitleChanged += _on_title_changed
                        tab["handlers"].append((cwv, "DocumentTitleChanged", _on_title_changed))
                    if hasattr(cwv, "FaviconChanged"):
                        try:
                            cwv.FaviconChanged += _on_favicon_changed
                            tab["handlers"].append((cwv, "FaviconChanged", _on_favicon_changed))
                        except Exception:
                            pass
                    if hasattr(cwv, "SourceChanged"):
                        cwv.SourceChanged += _on_source_changed
                        tab["handlers"].append((cwv, "SourceChanged", _on_source_changed))
                    if hasattr(cwv, "HistoryChanged"):
                        try:
                            cwv.HistoryChanged += _on_history_changed
                            tab["handlers"].append((cwv, "HistoryChanged", _on_history_changed))
                        except Exception:
                            pass
                    if hasattr(cwv, "DownloadStarting"):
                        cwv.DownloadStarting += _on_download_starting
                        tab["handlers"].append((cwv, "DownloadStarting", _on_download_starting))
                    if hasattr(cwv, "WebResourceResponseReceived"):
                        cwv.WebResourceResponseReceived += _on_resp_received
                        tab["handlers"].append((cwv, "WebResourceResponseReceived", _on_resp_received))
                    if hasattr(cwv, "WebMessageReceived"):
                        cwv.WebMessageReceived += _on_web_message
                        tab["handlers"].append((cwv, "WebMessageReceived", _on_web_message))
                    if hasattr(cwv, "FrameCreated"):
                        cwv.FrameCreated += _on_frame_created
                        tab["handlers"].append((cwv, "FrameCreated", _on_frame_created))
                    if hasattr(cwv, "IsDocumentPlayingAudioChanged"):
                        cwv.IsDocumentPlayingAudioChanged += _on_audio
                        tab["handlers"].append((cwv, "IsDocumentPlayingAudioChanged", _on_audio))
                    if hasattr(cwv, "ContainsFullScreenElementChanged"):
                        cwv.ContainsFullScreenElementChanged += _on_fullscreen
                        tab["handlers"].append((cwv, "ContainsFullScreenElementChanged", _on_fullscreen))
                except Exception:
                    logger.error("WebView2 extra events erreur :\n%s", traceback.format_exc())

                # Une seule navigation initiale propre APRÈS attachement de tous les handlers/scripts/permissions
                try:
                    if pending_url:
                        _patched_load_url(self_ec, pending_url)
                    elif pending_html:
                        _patched_load_html(self_ec, pending_html, "")
                    if not is_priv_tab:
                        _ensure_ubol_loaded(cwv, self_ec)
                except Exception:
                    logger.error("Navigation initiale WebView2 erreur :\n%s", traceback.format_exc())

            def _patched_on_script_notify(self_ec: Any, sender: Any, args: Any) -> None:
                try:
                    tab = _get_tab_by_uid(getattr(getattr(self_ec, "pywebview_window", None), "uid", ""))
                    if tab is None or tab.get("closing") or tab.get("disposed"):
                        return
                    raw = ""
                    try:
                        raw = str(args.TryGetWebMessageAsString() or "")
                    except Exception:
                        raw = ""
                    if not raw:
                        raw = str(getattr(args, "WebMessageAsJson", "") or "")
                    if '"__netdrop"' in raw:
                        return
                except Exception:
                    logger.error("Callback _patched_on_script_notify erreur :\n%s", traceback.format_exc())
                    return
                if _orig_on_script_notify is not None:
                    try:
                        return _orig_on_script_notify(self_ec, sender, args)
                    except Exception:
                        logger.error("Callback _orig_on_script_notify erreur :\n%s", traceback.format_exc())
                        return

            ec.EdgeChrome.__init__ = _patched_ec_init
            ec.EdgeChrome.load_html = _patched_load_html
            ec.EdgeChrome.load_url = _patched_load_url
            ec.EdgeChrome.on_new_window_request = _patched_new_window
            ec.EdgeChrome.on_download_starting = lambda self_ec, sender, args: None
            ec.EdgeChrome.on_web_resource_request = _patched_web_resource_request
            if _orig_on_resp is not None:
                ec.EdgeChrome.on_web_resource_response = _patched_web_resource_response
            ec.EdgeChrome.on_webview_ready = _patched_on_webview_ready
            if _orig_on_script_notify is not None:
                ec.EdgeChrome.on_script_notify = _patched_on_script_notify
        except Exception as exc:
            logger.warning("Patch EdgeChrome échoué : %s", exc)

    # Patch macOS WKWebView (createWebViewWithConfiguration + WKContentRuleList officiel + WKWebExtension 15.4+)
    if sys.platform == "darwin":
        try:
            from webview.platforms import cocoa as mac_cocoa

            orig_cwv = mac_cocoa.BrowserView.WebKitHost.webView_createWebViewWithConfiguration_forNavigationAction_windowFeatures_

            def _mac_new_window(self_wk: Any, wv: Any, cfg: Any, action: Any, feats: Any) -> Any:
                try:
                    req = action.request()
                    target_uri = str(req.URL().absoluteString()) if req and req.URL() else ""
                    if adblocker.should_block_popup(target_uri, ""):
                        return None
                    if target_uri.lower().startswith(("http://", "https://")):
                        _emit_ipc({"event": "open_new_tab", "tab_id": state["active_tab_id"], "url": target_uri})
                        return None
                except Exception:
                    return None
                return orig_cwv(self_wk, wv, cfg, action, feats)

            mac_cocoa.BrowserView.WebKitHost.webView_createWebViewWithConfiguration_forNavigationAction_windowFeatures_ = _mac_new_window

            # Compiler et mettre en cache le WKContentRuleList officiel (EasyList/EasyPrivacy/Liste FR/uBlock)
            try:
                import WebKit  # type: ignore
                state["mac_wk_web_ext_available"] = bool(hasattr(WebKit, "WKWebExtension"))
                rule_id = f"netdrop-ubol-{adblocker.snapshot_version}"
                rule_json = AdBlocker.build_wk_content_rule_list_json()
                store_wk = WebKit.WKContentRuleListStore.defaultStore()

                def _on_rules_compiled(rule_list: Any, err: Any) -> None:
                    if rule_list is not None and err is None:
                        state["mac_content_rule_list"] = rule_list
                        _emit_ipc({
                            "event": "ubol_status",
                            "loaded": True,
                            "enabled": adblocker.is_enabled(),
                            "mode": "wk_content_rule_list",
                            "version": adblocker.snapshot_version,
                            "domains": adblocker.domain_count,
                            "wk_web_extension_available": state["mac_wk_web_ext_available"],
                        })
                    else:
                        _emit_ipc({
                            "event": "ubol_status",
                            "loaded": False,
                            "enabled": adblocker.is_enabled(),
                            "mode": "filter_lists",
                            "domains": adblocker.domain_count,
                        })

                store_wk.compileContentRuleListForIdentifier_encodedContentRuleList_completionHandler_(
                    rule_id, rule_json, _on_rules_compiled
                )
            except Exception as wk_exc:
                logger.debug("WKContentRuleList compilation ignorée : %s", wk_exc)
        except Exception as exc:
            logger.debug("Patch macOS WKWebView ignoré : %s", exc)

    def _export_cookies_all(window: Any, force: bool = False) -> None:
        if is_private:
            return
        now = time.monotonic()
        if not force and (now - state["last_cookie_export"]) < 6.0:
            return
        state["last_cookie_export"] = now
        if window is not None:
            with cookie_lock:
                _export_cookies_via_pywebview(window, accumulated_cookies)

    def _make_tab_api(tab_id: str) -> Any:
        class _TabApi:
            def report_stream(self, url: str, title: str = "", page_url: str = "", is_master: bool = False) -> bool:
                with tabs_lock:
                    tab = tabs.get(tab_id)
                if not tab:
                    return False
                if page_url and not tab["tracker"].page_url:
                    tab["tracker"].page_url = str(page_url)
                if title:
                    tab["tracker"].set_page_title(title)
                meta = tab["req_meta"].get(url) or (page_url or tab["tracker"].page_url, "", "")
                ref = meta[0] if len(meta) > 0 else ""
                ua = meta[1] if len(meta) > 1 else ""
                ck = meta[2] if len(meta) > 2 else ""
                entry = tab["tracker"].record(url, referer=ref, user_agent=ua, is_master=bool(is_master), cookie=ck)
                if entry:
                    _emit_ipc({"event": "stream_detected", "tab_id": tab_id, "stream": entry, "title": tab["tracker"].page_title})
                    return True
                return False

            def report_page(self, page_url: str, title: str = "") -> None:
                with tabs_lock:
                    tab = tabs.get(tab_id)
                if not tab:
                    return
                if page_url and page_url != tab["tracker"].page_url:
                    tab["tracker"].reset_for_page(page_url)
                if title:
                    tab["tracker"].set_page_title(title)
                _emit_ipc({"event": "url_changed", "tab_id": tab_id, "url": str(page_url or ""), "title": tab["tracker"].page_title})

            def request_download(self, url: str = "", title: str = "", page_url: str = "") -> bool:
                with tabs_lock:
                    tab = tabs.get(tab_id)
                if not tab:
                    return False
                payload = tab["tracker"].resolve_download_payload(
                    explicit_url=str(url or ""),
                    explicit_title=str(title or ""),
                    explicit_referer=str(page_url or ""),
                )
                _emit_ipc({"event": "download_request", "tab_id": tab_id, "payload": payload})
                if not tab["private"]:
                    threading.Thread(target=lambda: _export_cookies_all(tab["window"], force=True), daemon=True).start()
                return True

            def report_ad_blocked(self, url: str = "") -> None:
                with tabs_lock:
                    tab = tabs.get(tab_id)
                _bump_blocked(tab, url)

            def request_new_tab(self, url: str = "") -> None:
                u = str(url or "").strip()
                if not u:
                    return
                with tabs_lock:
                    tab = tabs.get(tab_id)
                page_url = tab["tracker"].page_url if tab else ""
                if adblocker.should_block_popup(u, page_url):
                    _bump_blocked(tab, u)
                    return
                _emit_ipc({
                    "event": "open_new_tab",
                    "tab_id": tab_id,
                    "url": u,
                    "referer": str(tab["tracker"].page_url or tab.get("last_loaded_url") or ""),
                    "private": bool(tab.get("private")) if tab else False,
                })

        return _TabApi()

    def _wire_tab_window(tab_id: str, win: Any, private_tab: bool) -> dict[str, Any]:
        tab = _ensure_tab_registered(tab_id, win, private_tab)

        def _on_response(response: Any) -> None:
            try:
                if tab.get("closing") or tab.get("disposed"):
                    return
                uri = str(getattr(response, "url", "") or "")
                status = int(getattr(response, "status_code", 0) or 0)
                if status and (status < 200 or status >= 300):
                    return
                hdrs = getattr(response, "headers", {}) or {}
                ct = ""
                if isinstance(hdrs, dict):
                    for k, v in hdrs.items():
                        if str(k).lower() == "content-type":
                            ct = str(v or "")
                            break
                meta = tab["req_meta"].get(uri) or (tab["tracker"].page_url, "", "")
                ref = meta[0] if len(meta) > 0 else ""
                ua = meta[1] if len(meta) > 1 else ""
                ck = meta[2] if len(meta) > 2 else ""
                entry = tab["tracker"].record(uri, content_type=ct, referer=ref, user_agent=ua, cookie=ck)
                if entry:
                    _emit_ipc({"event": "stream_detected", "tab_id": tab_id, "stream": entry, "title": tab["tracker"].page_title})
            except Exception:
                logger.error("Callback _on_response erreur :\n%s", traceback.format_exc())

        def _on_loaded() -> None:
            try:
                if tab.get("closing") or tab.get("disposed"):
                    return
                cur_url = str(win.get_current_url() or "")
                if cur_url and not cur_url.startswith(("data:", "about:")):
                    if cur_url != tab["tracker"].page_url:
                        tab["tracker"].reset_for_page(cur_url)
                cur_title = ""
                cwv_loaded = tab.get("cwv")
                ad_on = adblocker.is_enabled() and not adblocker.is_whitelisted(cur_url)
                if cwv_loaded is not None:
                    # Ne jamais lire cwv.DocumentTitle ni appeler ExecuteScriptAsync hors du thread STA WinForms
                    # (le titre est déjà mis à jour par _on_title_changed sur le thread STA).
                    _exec_js_nonblocking(
                        tab,
                        f"window.__netdropAdblock = {'true' if ad_on else 'false'};",
                    )
                else:
                    try:
                        cur_title = str(win.evaluate_js("document.title") or "")
                    except Exception:
                        pass
                    try:
                        win.evaluate_js(
                            f"window.__netdropAdblock = {'true' if ad_on else 'false'};\n"
                            + DOCUMENT_START_SHIELD_JS
                            + "\n"
                            + INJECTED_DETECTOR_JS
                        )
                    except Exception:
                        pass
                if cur_title:
                    tab["tracker"].set_page_title(cur_title)
                _emit_ipc({"event": "loading_changed", "tab_id": tab_id, "loading": False})
                if not cur_url or cur_url.startswith(("data:", "about:")):
                    if tab.get("download_status_shown"):
                        emit_url = str(tab.get("last_download_url") or "")
                        tab["tracker"].set_page_title("Téléchargement lancé dans NetDrop")
                    else:
                        emit_url = str(tab.get("error_url") or "")
                else:
                    emit_url = cur_url
                _emit_ipc({"event": "url_changed", "tab_id": tab_id, "url": emit_url, "title": tab["tracker"].page_title})
                if sys.platform == "win32" and opts["parent_hwnd"]:
                    _sync_worker_tab_bounds(tab, schedule_catchup=True)
                if not private_tab:
                    threading.Thread(target=lambda: _export_cookies_all(win, force=False), daemon=True).start()
            except Exception:
                logger.error("Callback _on_loaded erreur :\n%s", traceback.format_exc())

        def _on_shown() -> None:
            try:
                if tab.get("closing") or tab.get("disposed"):
                    return
                if sys.platform == "win32":
                    from webview.platforms import winforms as wf
                    form = wf.BrowserView.instances.get(win.uid)
                    if form is not None and not getattr(form, "IsDisposed", False):
                        hwnd = int(form.Handle.ToInt64())
                        tab["child_hwnd"] = hwnd
                        tab["form"] = form
                        if opts["parent_hwnd"]:
                            from System import Action  # type: ignore

                            def _reparent() -> None:
                                try:
                                    if tab.get("closing") or tab.get("disposed") or getattr(form, "IsDisposed", False):
                                        return
                                    is_vis = bool(state["visible"] and state["active_tab_id"] == tab_id)
                                    tab["reparented"] = _win32_reparent_window(
                                        hwnd, opts["parent_hwnd"], state["width"], state["height"], visible=is_vis
                                    )
                                    _sync_worker_tab_bounds(tab, schedule_catchup=True)
                                    _win32_set_visible(hwnd, is_vis)
                                    _apply_tab_visibility()
                                except Exception:
                                    logger.error("Callback _reparent erreur :\n%s", traceback.format_exc())

                            form.BeginInvoke(Action(_reparent))
                _emit_ipc({"event": "tab_created", "tab_id": tab_id, "reparented": bool(opts["parent_hwnd"])})
                if tab_id == str(opts.get("tab_id") or "tab_1"):
                    _emit_ipc({"event": "ready", "tab_id": tab_id, "reparented": bool(opts["parent_hwnd"]), "profile_dir": str(profile_dir)})
            except Exception:
                logger.error("Callback _on_shown erreur :\n%s", traceback.format_exc())

        win.events.response_received += _on_response
        win.events.loaded += _on_loaded
        win.events.shown += _on_shown
        if sys.platform == "win32" and not tab.get("reparented"):
            try:
                from webview.platforms import winforms as wf
                form_now = wf.BrowserView.instances.get(win.uid)
                if form_now is not None and not getattr(form_now, "IsDisposed", False):
                    _on_shown()
                    if tab.get("cwv") is None:
                        _schedule_drain(form_now)
            except Exception:
                pass
        return tab

    def _create_tab(
        tab_id: str,
        url: str = "",
        private_tab: bool = False,
        opener_tab_id: str = "",
        opener_url: str = "",
    ) -> Optional[dict[str, Any]]:
        api = _make_tab_api(tab_id)
        is_active = state["active_tab_id"] == tab_id
        kwargs: dict[str, Any] = {
            "width": state["width"],
            "height": state["height"],
            "frameless": bool(opts["parent_hwnd"]),
            "easy_drag": False,
            "zoomable": False,
            "draggable": False,
            "hidden": not is_active and bool(opts["parent_hwnd"]),
            "background_color": BG_DARK,
            "js_api": api,
            "text_select": True,
        }
        clean_url = (url or "").strip()
        norm_url = normalize_browser_input(clean_url) if clean_url else ""
        state["creating_private_tab"] = bool(private_tab)
        state["pending_create_tab"] = {
            "id": tab_id,
            "private": bool(private_tab),
            "url": norm_url,
            "opener_tab_id": str(opener_tab_id or ""),
            "opener_url": str(opener_url or ""),
        }
        try:
            if norm_url:
                win = webview.create_window("Navigateur NetDrop", url=norm_url, **kwargs)
            else:
                win = webview.create_window("Navigateur NetDrop", html=build_home_html(private=private_tab), **kwargs)
        finally:
            state["creating_private_tab"] = False
            state["pending_create_tab"] = None
        if win is None:
            return None
        wired = _wire_tab_window(tab_id, win, private_tab)
        wired["opener_tab_id"] = str(opener_tab_id or "")
        wired["opener_url"] = str(opener_url or "")
        if norm_url:
            wired["pending_nav_url"] = norm_url
        return wired

    # Fenêtre ancre cachée (garantit que fermer n'importe quel onglet ne stoppe pas le worker)
    if opts["self_test"]:
        first_url = opts["url"].strip()
        t_api = _make_tab_api(state["active_tab_id"])
        if first_url:
            first_win = webview.create_window(
                "Navigateur NetDrop", url=first_url, width=state["width"], height=state["height"],
                background_color=BG_DARK, js_api=t_api, text_select=True,
                easy_drag=False, zoomable=False, draggable=False,
            )
        else:
            first_win = webview.create_window(
                "Navigateur NetDrop", html=build_home_html(private=is_private),
                width=state["width"], height=state["height"], background_color=BG_DARK,
                js_api=t_api, text_select=True,
                easy_drag=False, zoomable=False, draggable=False,
            )
        _wire_tab_window(state["active_tab_id"], first_win, is_private)
    else:
        anchor = webview.create_window(
            "NetDrop Browser Host", html="<html><body style='background:#0b1220'></body></html>",
            width=100, height=100, hidden=True, frameless=True, easy_drag=False, background_color=BG_DARK,
        )
        state["anchor_window"] = anchor

    def _apply_tab_visibility() -> None:
        with tabs_lock:
            snap = list(tabs.values())
        active_id = state["active_tab_id"]
        global_vis = bool(state["visible"])
        # Passe 1 : masquer TOUS les onglets inactifs immédiatement
        inactive = [t for t in snap if (not global_vis or t["id"] != active_id)]
        active_list = [t for t in snap if (global_vis and t["id"] == active_id)]
        for t in inactive + active_list:
            is_act = bool(global_vis and t["id"] == active_id)
            if t["child_hwnd"] and not is_act:
                _win32_set_visible(t["child_hwnd"], False)
            form = t.get("form")
            if form is not None and sys.platform == "win32":
                try:
                    from System import Action  # type: ignore
                    from System.Drawing import Point, Rectangle, Size  # type: ignore
                    import System.Windows.Forms as WinForms  # type: ignore

                    def _sync_vis(t_ref: dict[str, Any] = t) -> None:
                        try:
                            if t_ref.get("closing") or t_ref.get("disposed"):
                                return
                            # Réévaluer LIVE pour éliminer toute course asynchrone
                            act = bool(state["visible"] and state["active_tab_id"] == t_ref["id"])
                            f_ref = t_ref.get("form")
                            if f_ref is not None and getattr(f_ref, "IsDisposed", False):
                                return
                            hwnd_cur = int(t_ref.get("child_hwnd") or 0)
                            wv = t_ref.get("wv_ctrl")
                            ctrl = getattr(wv, "Controller", None) if wv is not None else None
                            if not act:
                                if ctrl is not None:
                                    try:
                                        ctrl.IsVisible = False
                                    except Exception:
                                        pass
                                if wv is not None and not getattr(wv, "IsDisposed", False):
                                    wv.Visible = False
                                if hwnd_cur:
                                    _win32_set_visible(hwnd_cur, False)
                                return
                            w, h = _win32_get_client_size(opts["parent_hwnd"], state["width"], state["height"])
                            if wv is not None and not getattr(wv, "IsDisposed", False):
                                wv.Dock = WinForms.DockStyle.Fill
                                wv.Bounds = Rectangle(0, 0, w, h)
                                wv.Visible = True
                            if ctrl is not None:
                                try:
                                    ctrl.Bounds = Rectangle(0, 0, w, h)
                                    ctrl.IsVisible = True
                                except Exception:
                                    pass
                            if hwnd_cur:
                                _win32_set_visible(hwnd_cur, True)
                                _win32_bring_to_top(hwnd_cur, w, h)
                        except Exception:
                            logger.error("Callback _sync_vis erreur :\n%s", traceback.format_exc())

                    if not getattr(form, "IsDisposed", False):
                        form.BeginInvoke(Action(_sync_vis))
                except Exception:
                    pass
            elif not t["child_hwnd"]:
                try:
                    t["window"].show() if is_act else t["window"].hide()
                except Exception:
                    pass
            if is_act and t["child_hwnd"]:
                _win32_lock_child_bounds(t, opts["parent_hwnd"], state["width"], state["height"])

    def _cmd_loop() -> None:
        # Créer le premier onglet dès que webview.start() est actif
        _create_tab(state["active_tab_id"], opts["url"], is_private)
        while not state["quitting"]:
            line = sys.stdin.readline()
            if not line:
                break
            try:
                cmd = json.loads(line.strip())
            except Exception:
                continue
            action = str(cmd.get("cmd") or "").lower()
            has_explicit_tid = bool(cmd.get("tab_id"))
            tid = str(cmd.get("tab_id") or state["active_tab_id"])
            with tabs_lock:
                tab = tabs.get(tid) if has_explicit_tid else tabs.get(state["active_tab_id"])
            try:
                if action == "create_tab":
                    new_id = str(cmd.get("tab_id") or f"tab_{int(time.time()*1000)}")
                    with tabs_lock:
                        already_exists = new_id in tabs
                    if already_exists:
                        if cmd.get("activate", True):
                            state["active_tab_id"] = new_id
                            _apply_tab_visibility()
                        continue
                    if cmd.get("activate", True):
                        state["active_tab_id"] = new_id
                    try:
                        _create_tab(
                            new_id,
                            str(cmd.get("url") or ""),
                            bool(cmd.get("private", False)),
                            opener_tab_id=str(cmd.get("opener_tab_id") or ""),
                            opener_url=str(cmd.get("opener_url") or ""),
                        )
                        _apply_tab_visibility()
                    except Exception as exc_ct:
                        hr_msg = _format_hresult(exc_ct)
                        logger.error("create_tab(%s) échoué : %s", new_id, hr_msg)
                        _emit_ipc({"event": "tab_error", "tab_id": new_id, "message": hr_msg})
                elif action == "switch_tab":
                    state["active_tab_id"] = tid
                    _apply_tab_visibility()
                    with tabs_lock:
                        _sw_tab = tabs.get(tid)
                    _sync_worker_tab_bounds(_sw_tab, schedule_catchup=True)
                elif action == "close_tab":
                    with tabs_lock:
                        rem = tabs.get(tid)
                        if rem is None or rem.get("closing"):
                            continue
                        rem["closing"] = True
                        tabs.pop(tid, None)
                        rem_uid = rem["window"].uid
                        uid_to_tab_id.pop(rem_uid, None)
                        fallback_tab_id = next(iter(tabs.keys()), "")

                    # Purger la file FIFO de toute entrée appartenant à l'onglet fermé
                    try:
                        state["init_queue"] = [
                            item for item in state["init_queue"]
                            if getattr(getattr(item[0], "pywebview_window", None), "uid", "") != rem_uid
                        ]
                        if state.get("init_current_uid") == rem_uid:
                            state["init_current_uid"] = ""
                            state["init_in_progress"] = False
                            if fallback_tab_id:
                                fb_t = tabs.get(fallback_tab_id)
                                _schedule_drain(fb_t.get("form") if fb_t else None)
                    except Exception:
                        logger.error("Purge init_queue(%s) erreur :\n%s", tid, traceback.format_exc())

                    # Basculer active_tab_id et rendre le nouvel onglet visible AVANT de détruire l'ancien
                    if state["active_tab_id"] == tid and fallback_tab_id:
                        state["active_tab_id"] = fallback_tab_id
                        _apply_tab_visibility()

                    if sys.platform == "win32" and rem.get("form") is not None:
                        rem_form = rem["form"]
                        rem_wv = rem.get("wv_ctrl")
                        rem_ec = rem.get("ec")
                        rem_handlers = list(rem.get("handlers") or [])
                        rem["handlers"] = []
                        if state.get("ubol_form") is rem_form:
                            state["ubol_form"] = None
                        try:
                            from System import Action  # type: ignore
                            from webview.platforms import winforms as wf

                            def _dispose_tab() -> None:
                                rem["disposed"] = True
                                try:
                                    _win32_set_visible(int(rem.get("child_hwnd") or 0), False)
                                except Exception:
                                    pass
                                # 0) Couper instantanément audio/vidéo et stopper la page
                                rem_cwv = rem.get("cwv") or (getattr(rem_wv, "CoreWebView2", None) if rem_wv is not None else None)
                                rem_ctrl = getattr(rem_wv, "Controller", None) if rem_wv is not None else None
                                if rem_cwv is not None:
                                    try:
                                        rem_cwv.IsMuted = True
                                    except Exception:
                                        pass
                                    try:
                                        rem_cwv.Stop()
                                    except Exception:
                                        pass
                                    try:
                                        rem_cwv.Navigate("about:blank")
                                    except Exception:
                                        pass
                                # 1) Désabonner tous les handlers WebView2 / Frame / EdgeChrome
                                for target_obj, ev_name, handler_fn in rem_handlers:
                                    try:
                                        ev_obj = getattr(target_obj, ev_name, None)
                                        if ev_obj is not None:
                                            ev_obj -= handler_fn
                                    except Exception:
                                        pass
                                if rem_wv is not None and rem_ec is not None:
                                    for ev_name, attr_name in (
                                        ("CoreWebView2InitializationCompleted", "on_webview_ready"),
                                        ("NavigationStarting", "on_navigation_start"),
                                        ("NavigationCompleted", "on_navigation_completed"),
                                        ("WebMessageReceived", "on_script_notify"),
                                    ):
                                        try:
                                            fn = getattr(rem_ec, attr_name, None)
                                            ev_obj = getattr(rem_wv, ev_name, None)
                                            if fn is not None and ev_obj is not None:
                                                ev_obj -= fn
                                        except Exception:
                                            pass
                                # 2) Fermer le Controller puis libérer WebView2 & le Form WinForms
                                if rem_ctrl is not None:
                                    try:
                                        rem_ctrl.Close()
                                    except Exception:
                                        pass
                                try:
                                    if rem_wv is not None and not getattr(rem_wv, "IsDisposed", False):
                                        rem_wv.Dispose()
                                except Exception as exc_d:
                                    logger.debug("Dispose WebView2 tab %s: %s", tid, _format_hresult(exc_d))
                                try:
                                    if not getattr(rem_form, "IsDisposed", False):
                                        rem_form.Close()
                                except Exception as exc_c:
                                    logger.debug("Close form tab %s: %s", tid, _format_hresult(exc_c))
                                try:
                                    if not getattr(rem_form, "IsDisposed", False):
                                        rem_form.Dispose()
                                except Exception:
                                    pass
                                try:
                                    c_hwnd = int(rem.get("child_hwnd") or 0)
                                    if c_hwnd and ctypes.windll.user32.IsWindow(c_hwnd):
                                        ctypes.windll.user32.DestroyWindow(c_hwnd)
                                except Exception:
                                    pass
                                # 3) Filet de sécurité APRES Close() uniquement
                                wf.BrowserView.instances.pop(rem_uid, None)

                            if not getattr(rem_form, "IsDisposed", False):
                                rem_form.BeginInvoke(Action(_dispose_tab))
                        except Exception:
                            logger.error("Fermeture tab %s erreur :\n%s", tid, traceback.format_exc())
                            try:
                                rem["window"].destroy()
                            except Exception:
                                pass
                    else:
                        rem["disposed"] = True
                        try:
                            rem["window"].destroy()
                        except Exception:
                            pass
                elif action == "navigate" and tab:
                    target = normalize_browser_input(str(cmd.get("url") or ""))
                    if is_magnet_url(target):
                        tab["last_download_url"] = target
                        tab["download_in_progress_until"] = time.monotonic() + 6.0
                        tab["error_url"] = ""
                        mag = parse_magnet_metadata(target)
                        logger.info("WebView2 navigate magnet intercepté -> NetDrop (%s)", mag.get("name"))
                        _emit_ipc({
                            "event": "download_request",
                            "tab_id": tab["id"],
                            "payload": {
                                "url": target,
                                "title": str(mag.get("name") or "Téléchargement Torrent"),
                                "page_url": str(tab.get("last_loaded_url") or ""),
                                "source": "inapp_browser",
                                "is_torrent": True,
                                "is_magnet": True,
                            },
                        })
                        continue
                    tab["error_url"] = ""
                    tab["dns_retry_url"] = ""
                    tab["pending_nav_url"] = target
                    tab["last_requested_url"] = target
                    tab["tracker"].reset_for_page(target)
                    tab["req_meta"].clear()
                    tab["blocked_count"] = 0
                    _emit_ipc({"event": "stream_cleared", "tab_id": tab["id"]})
                    _emit_ipc({"event": "ad_blocked", "tab_id": tab["id"], "count": 0, "url": ""})
                    _emit_ipc({"event": "loading_changed", "tab_id": tab["id"], "loading": True, "url": target})
                    tab["window"].load_url(target)
                elif action == "home" and tab:
                    tab["error_url"] = ""
                    tab["pending_nav_url"] = ""
                    tab["tracker"].reset_for_page("")
                    tab["blocked_count"] = 0
                    tab["window"].load_html(build_home_html(private=tab["private"]))
                    _emit_ipc({"event": "url_changed", "tab_id": tab["id"], "url": "", "title": "Onglet privé" if tab["private"] else "Nouvel onglet"})
                elif action == "back" and tab:
                    cwv_b = tab.get("cwv")
                    if cwv_b is not None and sys.platform == "win32":
                        _run_on_tab_ui(tab, lambda _c=cwv_b: _c.GoBack() if getattr(_c, "CanGoBack", False) else None)
                    else:
                        _exec_js_nonblocking(tab, "history.back()")
                elif action == "forward" and tab:
                    cwv_f = tab.get("cwv")
                    if cwv_f is not None and sys.platform == "win32":
                        _run_on_tab_ui(tab, lambda _c=cwv_f: _c.GoForward() if getattr(_c, "CanGoForward", False) else None)
                    else:
                        _exec_js_nonblocking(tab, "history.forward()")
                elif action in ("hard_reload", "clear_site_cache_and_reload") and tab:
                    clear_sw = (action == "clear_site_cache_and_reload")
                    cwv_ref = tab.get("cwv")
                    t_form = tab.get("form")
                    reload_target = sanitize_bookmark_url(
                        str(
                            tab.get("error_url")
                            or tab.get("last_requested_url")
                            or tab.get("last_loaded_url")
                            or tab["tracker"].page_url
                            or ""
                        )
                    )
                    tab["error_url"] = ""
                    tab["dns_retry_url"] = ""
                    if reload_target:
                        tab["pending_nav_url"] = reload_target
                        tab["last_requested_url"] = reload_target
                        tab["tracker"].reset_for_page(reload_target)
                        _emit_ipc({"event": "loading_changed", "tab_id": tab["id"], "loading": True, "url": reload_target})
                    else:
                        _emit_ipc({"event": "loading_changed", "tab_id": tab["id"], "loading": True})

                    def _do_cache_reset(_cwv: Any = cwv_ref, _tab: dict[str, Any] = tab, _url: str = reload_target, _clear_sw: bool = clear_sw) -> None:
                        if _tab.get("closing") or _tab.get("disposed"):
                            return
                        if _cwv is not None:
                            if _clear_sw:
                                try:
                                    _cwv.ExecuteScriptAsync(SITE_CACHE_SW_RESET_JS)
                                except Exception as exc_sw:
                                    logger.warning("Reset ServiceWorker/CacheStorage erreur : %s", _format_hresult(exc_sw))
                            try:
                                _cwv.CallDevToolsProtocolMethodAsync("Network.clearBrowserCache", "{}")
                                logger.info(
                                    "Cache navigateur vidé (tab=%s, clear_sw=%s, url=%s)",
                                    _tab["id"], _clear_sw, _url,
                                )
                            except Exception as exc_cdp:
                                logger.warning("CDP Network.clearBrowserCache erreur : %s", _format_hresult(exc_cdp))

                        def _do_reload_after() -> None:
                            try:
                                if _tab.get("closing") or _tab.get("disposed"):
                                    return
                                cur_cwv = _tab.get("cwv")
                                f_obj = _tab.get("form")

                                def _exec_reload() -> None:
                                    if _tab.get("closing") or _tab.get("disposed"):
                                        return
                                    if cur_cwv is not None:
                                        cur_src = ""
                                        try:
                                            cur_src = str(getattr(cur_cwv, "Source", "") or "")
                                        except Exception:
                                            cur_src = ""
                                        if cur_src.startswith(("http://", "https://")):
                                            try:
                                                cur_cwv.CallDevToolsProtocolMethodAsync("Page.reload", '{"ignoreCache":true}')
                                                return
                                            except Exception as exc_pr:
                                                logger.debug("CDP Page.reload repli Navigate : %s", _format_hresult(exc_pr))
                                        if _url:
                                            cur_cwv.Navigate(_url)
                                            return
                                    if _url:
                                        _tab["window"].load_url(_url)
                                    else:
                                        _tab["window"].evaluate_js("location.reload()")

                                if f_obj is not None and not getattr(f_obj, "IsDisposed", False) and getattr(f_obj, "InvokeRequired", False):
                                    from System import Action  # type: ignore
                                    f_obj.BeginInvoke(Action(_exec_reload))
                                else:
                                    _exec_reload()
                            except Exception as exc_ra:
                                logger.warning("Reload sans cache erreur : %s", exc_ra)

                        delay = 0.35 if _clear_sw else 0.15
                        rt = threading.Timer(delay, _do_reload_after)
                        rt.daemon = True
                        rt.start()

                    if t_form is not None and not getattr(t_form, "IsDisposed", False) and getattr(t_form, "InvokeRequired", False):
                        from System import Action  # type: ignore
                        t_form.BeginInvoke(Action(_do_cache_reset))
                    else:
                        _do_cache_reset()
                elif action == "reload" and tab:
                    err_u = sanitize_bookmark_url(str(tab.get("error_url") or ""))
                    if not err_u:
                        cur_src_u = ""
                        try:
                            cur_src_u = str(tab["window"].get_current_url() or "")
                        except Exception:
                            cur_src_u = ""
                        if not cur_src_u or cur_src_u.startswith(("data:", "about:")):
                            err_u = sanitize_bookmark_url(str(tab.get("last_requested_url") or ""))
                    if err_u:
                        tab["error_url"] = ""
                        tab["dns_retry_url"] = ""
                        tab["pending_nav_url"] = err_u
                        tab["last_requested_url"] = err_u
                        tab["tracker"].reset_for_page(err_u)
                        _emit_ipc({"event": "loading_changed", "tab_id": tab["id"], "loading": True, "url": err_u})
                        _emit_ipc({"event": "url_changed", "tab_id": tab["id"], "url": err_u, "title": _domain_fallback_title(err_u)})
                        tab["window"].load_url(err_u)
                    else:
                        _emit_ipc({"event": "loading_changed", "tab_id": tab["id"], "loading": True})
                        cwv_r = tab.get("cwv")
                        if cwv_r is not None and sys.platform == "win32":
                            _run_on_tab_ui(tab, lambda _c=cwv_r: _c.Reload())
                        else:
                            _exec_js_nonblocking(tab, "location.reload()")
                elif action == "stop" and tab:
                    cwv_s = tab.get("cwv")
                    if cwv_s is not None and sys.platform == "win32":
                        _run_on_tab_ui(tab, lambda _c=cwv_s: _c.Stop())
                    else:
                        _exec_js_nonblocking(tab, "window.stop()")
                    _emit_ipc({"event": "loading_changed", "tab_id": tab["id"], "loading": False})
                elif action == "resize":
                    state["width"] = max(200, int(cmd.get("width") or state["width"]))
                    state["height"] = max(200, int(cmd.get("height") or state["height"]))
                    _apply_tab_visibility()
                elif action == "sync_bounds":
                    if sys.platform == "win32" and opts["parent_hwnd"]:
                        cw, ch = _win32_get_client_size(opts["parent_hwnd"], int(cmd.get("width") or state["width"]), int(cmd.get("height") or state["height"]))
                        state["width"] = max(200, cw)
                        state["height"] = max(200, ch)
                    else:
                        state["width"] = max(200, int(cmd.get("width") or state["width"]))
                        state["height"] = max(200, int(cmd.get("height") or state["height"]))
                    _apply_tab_visibility()
                    with tabs_lock:
                        _act_tab = tabs.get(state["active_tab_id"])
                    _sync_worker_tab_bounds(_act_tab, schedule_catchup=False)
                elif action == "permission_response":
                    req_id = str(cmd.get("req_id") or "")
                    decision = str(cmd.get("decision") or "deny").strip().lower()
                    remember = bool(cmd.get("remember", True))
                    entry = pending_permissions.pop(req_id, None)
                    if entry is not None:
                        perm_args, deferral, orig, kind, tid_p, form_p = entry
                        norm_orig_p = _normalize_origin(orig)
                        if remember and norm_orig_p:
                            perm_store.set(norm_orig_p, kind, "allow" if decision == "allow" else "deny")

                        def _finish_perm(
                            pa: Any = perm_args,
                            df: Any = deferral,
                            dec: str = decision,
                            p_orig: str = norm_orig_p,
                            p_tid: str = tid_p,
                        ) -> None:
                            try:
                                from Microsoft.Web.WebView2.Core import CoreWebView2PermissionState  # type: ignore
                                pa.State = CoreWebView2PermissionState.Allow if dec == "allow" else CoreWebView2PermissionState.Deny
                                try:
                                    pa.SavesInProfile = True
                                except Exception:
                                    pass
                                try:
                                    pa.Handled = True
                                except Exception:
                                    pass
                            except Exception:
                                pass
                            try:
                                df.Complete()
                            except Exception:
                                pass
                            if p_orig:
                                with tabs_lock:
                                    tab_p = tabs.get(p_tid)
                                if tab_p is not None and tab_p.get("cwv") is not None:
                                    _apply_origin_permissions_to_webview(
                                        tab_p.get("cwv"),
                                        p_orig,
                                        reset_cdp=(dec != "allow"),
                                        form_obj=None,
                                    )

                        if form_p is not None:
                            try:
                                form_p.Invoke(Action(_finish_perm))
                            except Exception:
                                _finish_perm()
                        else:
                            _finish_perm()
                elif action == "reload_site_permissions":
                    prev_all = perm_store.list_all()
                    perm_store.reload()
                    new_all = perm_store.list_all()
                    target_orig = _normalize_origin(str(cmd.get("origin") or ""))
                    req_resets = {
                        _normalize_origin(str(x))
                        for x in (cmd.get("reset_origins") or [])
                        if _normalize_origin(str(x))
                    }
                    removed_origins = (set(prev_all.keys()) - set(new_all.keys())) | req_resets
                    with tabs_lock:
                        snap_perm_tabs = list(tabs.values())
                    for t_perm in snap_perm_tabs:
                        if t_perm.get("closing") or t_perm.get("disposed"):
                            continue
                        t_cwv = t_perm.get("cwv")
                        if t_cwv is None:
                            continue
                        t_form = t_perm.get("form")
                        for rem_orig in removed_origins:
                            _apply_origin_permissions_to_webview(
                                t_cwv,
                                rem_orig,
                                reset_cdp=True,
                                form_obj=t_form,
                                explicit_perms={k: "default" for k in PERMISSION_KIND_LABELS_FR},
                            )
                        if target_orig:
                            t_perms = new_all.get(target_orig, {})
                            need_rst = (not t_perms) or any(v != "allow" for v in t_perms.values())
                            _apply_origin_permissions_to_webview(
                                t_cwv,
                                target_orig,
                                reset_cdp=need_rst,
                                form_obj=t_form,
                                explicit_perms=t_perms,
                            )
                        else:
                            if not removed_origins and any(
                                v != "allow"
                                for p_dict in new_all.values()
                                for v in p_dict.values()
                            ):
                                _apply_origin_permissions_to_webview(
                                    t_cwv,
                                    next(iter(new_all.keys()), ""),
                                    reset_cdp=True,
                                    form_obj=t_form,
                                )
                            for o_key, o_perms in new_all.items():
                                _apply_origin_permissions_to_webview(
                                    t_cwv,
                                    o_key,
                                    reset_cdp=False,
                                    form_obj=t_form,
                                    explicit_perms=o_perms,
                                )
                elif action == "set_native_float_overlay":
                    en_ov = bool(cmd.get("enabled", True))
                    state["native_float_overlay"] = en_ov
                    with tabs_lock:
                        snap_ov = list(tabs.values())
                    ov_js = (
                        f"window.__ndNativeFloatOverlay = {'true' if en_ov else 'false'};"
                        + ("var _ndfb=document.getElementById('netdrop-inapp-float-btn');if(_ndfb)_ndfb.style.display='none';" if en_ov else "")
                    )
                    for t_ov in snap_ov:
                        _exec_js_nonblocking(t_ov, ov_js)
                elif action == "set_visible":
                    state["visible"] = bool(cmd.get("visible", True))
                    _apply_tab_visibility()
                elif action == "set_adblock":
                    en = bool(cmd.get("enabled", True))
                    adblocker.set_enabled(en)
                    if "whitelist" in cmd and isinstance(cmd["whitelist"], list):
                        adblocker.whitelist = {str(x).lower().removeprefix("www.") for x in cmd["whitelist"]}
                    if sys.platform == "win32" and state.get("ubol_ext") is not None:
                        _toggle_ubol_extension(en)
                    with tabs_lock:
                        snap = list(tabs.values())
                    for t in snap:
                        eff_on = en and not adblocker.is_whitelisted(t["tracker"].page_url)
                        _exec_js_nonblocking(
                            t,
                            f"if(window.__netdropSetAdblock) window.__netdropSetAdblock({'true' if eff_on else 'false'});",
                        )
                elif action == "open_ubol_settings":
                    ext_id = str(state.get("ubol_id") or "")
                    if ext_id:
                        import ubol_manager
                        settings_url = ubol_manager.get_ubol_settings_url(ext_id)
                        _emit_ipc({"event": "open_new_tab", "tab_id": state["active_tab_id"], "url": settings_url})
                elif action == "update_ubol_and_filters":
                    def _bg_update() -> None:
                        try:
                            import filter_lists
                            f_res = filter_lists.refresh_filter_snapshot(force=True)
                            adblocker.reload_filter_lists(trigger_refresh=False)
                        except Exception:
                            f_res = {"ok": False}
                        u_res: dict[str, Any] = {"ok": False}
                        if sys.platform == "win32":
                            try:
                                import ubol_manager
                                u_res = ubol_manager.ensure_ubol_installed(force_update=True, timeout=20)
                                if u_res.get("ok") and u_res.get("path"):
                                    state["ubol_dir"] = str(u_res["path"])
                            except Exception:
                                pass
                        _emit_ipc({"event": "ubol_updated", "filters": f_res, "ubol": u_res})

                    threading.Thread(target=_bg_update, daemon=True).start()
                elif action == "set_mute" and tab:
                    muted = bool(cmd.get("muted", False))
                    tab["muted"] = muted
                    cwv = tab.get("cwv")
                    if cwv is not None and hasattr(cwv, "IsMuted"):
                        def _apply_mute(_c: Any = cwv, _m: bool = muted) -> None:
                            if hasattr(_c, "IsMuted"):
                                _c.IsMuted = _m
                        _run_on_tab_ui(tab, _apply_mute)
                    _exec_js_nonblocking(
                        tab,
                        f"document.querySelectorAll('video,audio').forEach(function(m){{m.muted={'true' if muted else 'false'};}});",
                    )
                    _emit_ipc({"event": "audio_changed", "tab_id": tab["id"], "muted": muted})
                elif action == "set_zoom" and tab:
                    z = max(0.25, min(3.0, float(cmd.get("zoom") or 1.0)))
                    tab["zoom"] = z
                    _exec_js_nonblocking(tab, f"document.documentElement.style.zoom = '{z:.2f}';")
                elif action == "find_in_page" and tab:
                    q = json.dumps(str(cmd.get("query") or ""))
                    back = "true" if cmd.get("backwards") else "false"
                    found = False
                    if sys.platform == "win32" and tab.get("cwv") is not None:
                        _exec_js_nonblocking(tab, f"window.__netdropFind ? window.__netdropFind({q}, {back}) : false")
                        found = True
                    else:
                        try:
                            found = bool(tab["window"].evaluate_js(f"window.__netdropFind ? window.__netdropFind({q}, {back}) : false"))
                        except Exception:
                            pass
                    _emit_ipc({"event": "find_result", "tab_id": tab["id"], "found": found})
                elif action == "download_current" and tab:
                    req_id = cmd.get("req_id")
                    cur_url = str(tab["tracker"].page_url or tab["window"].get_current_url() or "")
                    cur_title = str(tab["tracker"].page_title or "")
                    if not cur_title:
                        try:
                            cur_title = str(tab["window"].evaluate_js("document.title") or "")
                        except Exception:
                            pass
                    payload = tab["tracker"].resolve_download_payload(explicit_url=cur_url, explicit_title=cur_title)
                    _emit_ipc({"event": "download_request", "tab_id": tab["id"], "req_id": req_id, "payload": payload})
                    if not tab["private"]:
                        threading.Thread(target=lambda: _export_cookies_all(tab["window"], force=True), daemon=True).start()
                elif action == "export_cookies" and tab:
                    if not tab.get("private"):
                        _export_cookies_all(tab["window"], force=True)
                elif action == "tab_info" and tab:
                    req_id = cmd.get("req_id")
                    _emit_ipc({
                        "event": "tab_info",
                        "tab_id": tab["id"],
                        "req_id": req_id,
                        "private": bool(tab.get("private")),
                        "ready": bool(tab.get("cwv") is not None),
                        "child_hwnd": int(tab.get("child_hwnd") or 0),
                        "in_private_enabled": bool(tab.get("in_private_enabled", False)),
                        "url": str(tab["tracker"].page_url or ""),
                        "title": str(tab["tracker"].page_title or ""),
                        "error_url": str(tab.get("error_url") or ""),
                        "user_agent": str(tab.get("user_agent") or ""),
                        "committed_pages": int(tab.get("committed_pages") or 0),
                        "last_download_url": str(tab.get("last_download_url") or ""),
                        "last_download_filename": str(tab.get("last_download_filename") or ""),
                        "auto_close_requested": bool(tab.get("auto_close_requested", False)),
                        "download_status_shown": bool(tab.get("download_status_shown", False)),
                    })
                elif action == "eval_js" and tab:
                    req_id = cmd.get("req_id")
                    res = tab["window"].evaluate_js(str(cmd.get("js") or ""))
                    _emit_ipc({"event": "eval_result", "tab_id": tab["id"], "req_id": req_id, "result": res})
                elif action == "quit":
                    state["quitting"] = True
                    if not is_private and tab and not tab.get("private"):
                        _export_cookies_all(tab["window"], force=True)
                    time.sleep(0.1)
                    with tabs_lock:
                        all_wins = [t["window"] for t in tabs.values()]
                    for w in all_wins:
                        try:
                            w.destroy()
                        except Exception:
                            pass
                    if state["anchor_window"] is not None:
                        try:
                            state["anchor_window"].destroy()
                        except Exception:
                            pass
                    break
            except Exception as exc:
                _emit_ipc({"event": "error", "tab_id": tid, "message": str(exc)})

    def _run_self_test() -> None:
        results: dict[str, Any] = {"ok": False, "pages": {}, "cookies_path": str(get_browser_cookies_txt_path())}
        with tabs_lock:
            tab = tabs.get(state["active_tab_id"])
        win = tab["window"] if tab else None
        try:
            assert win is not None
            for label, target, host_needle in (
                ("google", "https://www.google.com", "google."),
                ("youtube", "https://www.youtube.com", "youtube."),
            ):
                win.load_url(target)
                title, html_len, cur = "", 0, ""
                for _ in range(50):
                    time.sleep(0.5)
                    try:
                        cur = str(win.get_current_url() or "").lower()
                        if host_needle not in cur:
                            continue
                        title = str(win.evaluate_js("document.title") or "")
                        html_len = int(win.evaluate_js("(document.body && document.body.innerHTML.length) || 0") or 0)
                        if title and html_len > 200:
                            break
                    except Exception:
                        pass
                results["pages"][label] = {"title": title, "html_len": html_len, "url": cur}
                _export_cookies_all(win, force=True)
            time.sleep(0.3)
            ck_p = get_browser_cookies_txt_path()
            results["cookies_exists"] = ck_p.is_file()
            results["cookies_size"] = ck_p.stat().st_size if ck_p.is_file() else 0
            results["open_external_disabled"] = (webview.settings.get("OPEN_EXTERNAL_LINKS_IN_BROWSER") is False)
            results["ok"] = (
                all(bool(v.get("title")) and int(v.get("html_len") or 0) > 200 for v in results["pages"].values())
                and results["cookies_size"] > 100
                and results["open_external_disabled"]
            )
        except Exception as exc:
            results["error"] = str(exc)
        _emit_ipc({"event": "self_test_result", "result": results})
        time.sleep(0.2)
        try:
            if win is not None:
                win.destroy()
        except Exception:
            pass

    gui_backend = "edgechromium" if sys.platform == "win32" else ("cocoa" if sys.platform == "darwin" else None)
    webview.start(
        func=_run_self_test if opts["self_test"] else _cmd_loop,
        gui=gui_backend,
        private_mode=bool(is_private and opts["self_test"]),
        storage_path=None if (is_private and opts["self_test"]) else str(profile_dir),
    )
    return 0


def normalize_bubble_status(raw_status: str) -> str:
    """Normalise un statut de téléchargement vers 4 états stricts : completed, downloading, error, cancelled."""
    s = str(raw_status or "").strip().lower()
    if s == "completed":
        return "completed"
    if s == "cancelled":
        return "cancelled"
    if s in ("error", "link_expired", "failed"):
        return "error"
    if s in ("starting", "downloading", "merging", "converting", "queued", "paused"):
        return "downloading"
    return "downloading"


def compute_bubble_height(item_count: int, *, header_h: int = 44, card_h: int = 72, max_h: int = 380) -> int:
    """Calcule la hauteur dynamique exacte de la bulle (aucun trou vide, scroll au-delà de 5 cartes)."""
    n = max(0, int(item_count or 0))
    if n == 0:
        return 96
    shown = min(5, n)
    return min(int(max_h), int(header_h) + shown * int(card_h) + 12)


def describe_bubble_card_state(rec: dict[str, Any], *, file_exists: bool) -> dict[str, Any]:
    """Source unique de vérité pour le badge et les actions affichées sur chaque carte de la bulle."""
    status = normalize_bubble_status(str(rec.get("status") or ""))
    is_paused = bool(rec.get("is_paused"))
    pct = int(round(max(0.0, min(1.0, float(rec.get("progress") or 0.0))) * 100))
    if status == "completed":
        sec_st = str(rec.get("security_status") or "").strip().lower()
        if sec_st == "threat":
            return {
                "status": "completed",
                "badge_text": "Menace détectée",
                "badge_color": RED,
                "show_progress": False,
                "progress": 1.0,
                "actions": ["delete_threat", "dismiss"],
                "can_drag": False,
            }
        if file_exists:
            if sec_st == "scanning":
                b_txt, b_col = "Analyse de sécurité...", ORANGE
            elif sec_st == "clean":
                b_txt, b_col = "Vérifié ✓", GREEN_LIGHT
            else:
                b_txt, b_col = "Terminé", GREEN_LIGHT
            return {
                "status": "completed",
                "badge_text": b_txt,
                "badge_color": b_col,
                "show_progress": False,
                "progress": 1.0,
                "actions": ["open", "folder"],
                "can_drag": True,
            }
        return {
            "status": "completed",
            "badge_text": MISSING_FILE_TEXT,
            "badge_color": ORANGE,
            "show_progress": False,
            "progress": 1.0,
            "actions": ["dismiss"],
            "can_drag": False,
        }
    if status == "downloading":
        return {
            "status": "downloading",
            "badge_text": "En pause" if is_paused else f"{pct}%",
            "badge_color": ORANGE if is_paused else CYAN,
            "show_progress": True,
            "progress": max(0.0, min(1.0, float(rec.get("progress") or 0.0))),
            "actions": ["resume" if is_paused else "pause", "cancel"],
            "can_drag": False,
        }
    if status == "error":
        return {
            "status": "error",
            "badge_text": "Erreur",
            "badge_color": RED,
            "show_progress": False,
            "progress": 0.0,
            "actions": ["retry", "dismiss"],
            "can_drag": False,
        }
    return {
        "status": "cancelled",
        "badge_text": "Annulé",
        "badge_color": TEXT_SECONDARY,
        "show_progress": False,
        "progress": 0.0,
        "actions": ["dismiss"],
        "can_drag": False,
    }


class EmbeddedBrowserFrame(_BROWSER_BASE_FRAME):
    """Interface complète style Google Chrome dans l'onglet « Navigateur » de NetDrop."""

    def __init__(
        self,
        master: Any,
        on_download_request: Callable[[dict[str, Any]], None],
        on_open_downloads: Optional[Callable[[], None]] = None,
        on_native_download_event: Optional[Callable[[dict[str, Any]], None]] = None,
        on_open_file: Optional[Callable[[str], None]] = None,
        on_open_folder: Optional[Callable[[str], None]] = None,
        on_background_notify: Optional[Callable[[str, str], None]] = None,
        on_pause_download: Optional[Callable[[str], None]] = None,
        on_resume_download: Optional[Callable[[str], None]] = None,
        on_cancel_download: Optional[Callable[[str], None]] = None,
        on_retry_download: Optional[Callable[[str], None]] = None,
        on_web_notification: Optional[Callable[[str, str, str, str], None]] = None,
        pinned_tabs_path: Optional[Path] = None,
    ) -> None:
        super().__init__(master, fg_color=BG_DARK, corner_radius=0)
        _setup_browser_file_logger()
        self._on_download_request = on_download_request
        self._on_open_downloads = on_open_downloads
        self._on_native_download_event = on_native_download_event
        self._on_open_file = on_open_file
        self._on_open_folder = on_open_folder
        self._on_background_notify = on_background_notify
        self._on_pause_download = on_pause_download
        self._on_resume_download = on_resume_download
        self._on_cancel_download = on_cancel_download
        self._on_retry_download = on_retry_download
        self._on_web_notification = on_web_notification
        self.data_store = BrowserDataStore()
        self.pinned_store = PinnedTabsStore(path=pinned_tabs_path)
        self.site_permissions = SitePermissionsStore()
        self.favicon_cache = FaviconCache()
        self.adblocker = AdBlocker(
            enabled=self.data_store.get_adblock_enabled(),
            whitelist=self.data_store.get_whitelist(),
        )

        self._proc: Optional[subprocess.Popen[str]] = None
        self._started = False
        self._destroyed = False
        self._visible = False
        self._modal_depth = 0
        self._fullscreen = False
        self._top_configure_bind_id: Optional[str] = None
        self._top_unmap_bind_id: Optional[str] = None
        self._top_focusout_bind_id: Optional[str] = None
        self._last_resize: tuple[int, int] = (0, 0)
        self._tab_seq = 0
        self._active_tab_id = ""
        self._tabs: dict[str, dict[str, Any]] = {}
        self._tab_order: list[str] = []
        self._closed_tabs: list[dict[str, Any]] = []
        self._last_new_tab_ts = 0.0
        self._tab_init_pending = False
        self._tab_init_timer: Optional[str] = None
        self._progress_anim_job: Optional[str] = None
        self._resize_after_id: Optional[str] = None
        self._bounds_catchup_jobs: list[str] = []
        self._dl_fallback_job: Optional[str] = None
        self._dl_req_seq = 0
        self._dl_pending_req_id = 0
        self._spin_job: Optional[str] = None
        self._pulse_job: Optional[str] = None
        self._pulse_phase = False
        self._suggest_win: Optional[tk.Toplevel] = None
        self._site_perm_win: Optional[tk.Toplevel] = None
        self._shield_win: Optional[tk.Toplevel] = None
        self._outside_click_bind_id: Optional[str] = None
        self._active_dl_count = 0
        self._unread_completed_count = 0
        self._recent_downloads: list[dict[str, Any]] = []
        self._dl_bubble_win: Optional[tk.Toplevel] = None
        self._dl_bubble_hide_job: Optional[str] = None
        self._dl_bubble_hovering = False
        self._dl_bubble_dragging = False
        self._dl_bubble_sig: Any = None
        self._float_dl_win: Optional[tk.Toplevel] = None
        self._float_dl_url: str = ""
        self._float_dl_btn: Optional[Any] = None
        self._float_dl_retry_job: Optional[str] = None
        self._top_map_bind_id: Optional[str] = None
        self._ubol_loaded = False
        self._ubol_id = ""
        self._ubol_enabled = bool(self.adblocker.is_enabled())
        self._adblock_mode = "filter_lists"
        self._link_refresh_session: Optional[dict[str, Any]] = None
        self._tab_strip_resize_job: Optional[str] = None
        self._tab_strip_render_job: Optional[str] = None
        self._tab_strip_last_width: int = 0
        self._tab_strip_last_struct_sig: Any = None
        self._tab_widgets: dict[str, dict[str, Any]] = {}
        self._rendering_tab_strip: bool = False
        self._render_tab_strip_pending: bool = False
        self._tab_strip_full_rebuild_count: int = 0
        self._tab_strip_inplace_update_count: int = 0
        self._tab_strip_overflow = False
        self._tab_tooltip_win: Optional[Any] = None
        self._tab_tooltip_job: Optional[str] = None
        self._tab_drag_state: Optional[dict[str, Any]] = None
        self._tab_drop_indicator: Optional[Any] = None
        self._bm_drag_state: Optional[dict[str, Any]] = None
        self._bm_drop_indicator: Optional[Any] = None
        self._bm_resize_job: Optional[str] = None
        self._bm_last_width: int = 0
        self._rendering_bookmarks: bool = False

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(4, weight=1)

        # Ligne 0 : Barre d'onglets plate & compacte façon Brave (height=34px)
        self.tab_strip = ctk.CTkFrame(self, fg_color=_BRAVE_STRIP_BG, corner_radius=0, height=34)
        self.tab_strip.grid(row=0, column=0, sticky="ew", padx=0, pady=0)
        self.tab_strip.grid_propagate(False)
        self.tab_strip.grid_columnconfigure(0, weight=1)
        self.tab_strip.grid_columnconfigure(1, weight=0)
        self.tab_strip.grid_columnconfigure(2, weight=0)
        self.tab_strip.grid_rowconfigure(0, weight=1)

        self.tab_canvas = tk.Canvas(
            self.tab_strip, bg=_BRAVE_STRIP_BG, height=30, bd=0, highlightthickness=0,
        )
        self.tab_canvas.grid(row=0, column=0, sticky="nsew", padx=(6, 2), pady=(3, 0))
        self.tab_buttons_frame = tk.Frame(self.tab_canvas, bg=_BRAVE_STRIP_BG, bd=0, highlightthickness=0)
        self._tab_canvas_win = self.tab_canvas.create_window((0, 0), window=self.tab_buttons_frame, anchor="nw")
        self.tab_canvas.bind("<Configure>", self._on_tab_strip_configure, add="+")
        self.tab_canvas.bind("<MouseWheel>", self._on_tab_strip_mousewheel, add="+")
        self.tab_canvas.bind("<Shift-MouseWheel>", self._on_tab_strip_mousewheel, add="+")

        self.tab_scroll_frame = ctk.CTkFrame(self.tab_strip, fg_color="transparent", width=48, height=28)
        self.btn_tab_scroll_left = ctk.CTkButton(
            self.tab_scroll_frame, text="‹", width=22, height=24, corner_radius=12,
            fg_color="transparent", hover_color=_BRAVE_TAB_HOVER, border_width=0,
            font=ctk.CTkFont(family=FONT_FAMILY, size=14, weight="bold"),
            command=lambda: self._scroll_tab_strip(-1),
        )
        self.btn_tab_scroll_left.pack(side="left", padx=(0, 2))
        self.btn_tab_scroll_right = ctk.CTkButton(
            self.tab_scroll_frame, text="›", width=22, height=24, corner_radius=12,
            fg_color="transparent", hover_color=_BRAVE_TAB_HOVER, border_width=0,
            font=ctk.CTkFont(family=FONT_FAMILY, size=14, weight="bold"),
            command=lambda: self._scroll_tab_strip(1),
        )
        self.btn_tab_scroll_right.pack(side="left")
        self.tab_scroll_frame.grid(row=0, column=1, sticky="e", padx=(0, 2))
        self.tab_scroll_frame.grid_remove()

        strip_actions = ctk.CTkFrame(self.tab_strip, fg_color="transparent", width=68, height=28)
        strip_actions.grid(row=0, column=2, sticky="e", padx=(2, 6))
        strip_actions.pack_propagate(False)

        self.btn_new_tab = ctk.CTkButton(
            strip_actions, text="", image=get_icon("plus", 14, TEXT_PRIMARY),
            width=28, height=26, corner_radius=13,
            fg_color="transparent", hover_color=_BRAVE_TAB_HOVER, border_width=0,
            command=lambda: self.new_tab(""),
        )
        self.btn_new_tab.pack(side="left", padx=(2, 4), pady=1)

        self.btn_new_private_tab = ctk.CTkButton(
            strip_actions, text="", image=get_accent_icon("incognito", 14, glow=False),
            width=28, height=26, corner_radius=13,
            fg_color="transparent", hover_color="#2D2454", border_width=0,
            command=lambda: self.new_tab("", private=True),
        )
        self.btn_new_private_tab.pack(side="left", pady=1)

        # Ligne 1 : Barre d'outils plate & continue façon Brave (height=40px, zéro boîte encadrée)
        nav = ctk.CTkFrame(self, fg_color=_BRAVE_BAR_BG, corner_radius=0, border_width=0, height=40)
        nav.grid(row=1, column=0, sticky="ew", padx=0, pady=0)
        nav.grid_propagate(False)
        nav.grid_columnconfigure(5, weight=1, minsize=140)
        nav.grid_rowconfigure(0, weight=1)
        self.nav_bar = nav

        btn_cfg = {
            "width": 30, "height": 30, "corner_radius": 15,
            "fg_color": "transparent", "hover_color": _BRAVE_HOVER,
            "border_width": 0, "text": "",
        }
        ctk.CTkButton(nav, image=get_icon("arrow_left", 14, TEXT_PRIMARY), command=lambda: self._send_active({"cmd": "back"}), **btn_cfg).grid(row=0, column=0, padx=(8, 1))
        ctk.CTkButton(nav, image=get_icon("arrow_right", 14, TEXT_PRIMARY), command=lambda: self._send_active({"cmd": "forward"}), **btn_cfg).grid(row=0, column=1, padx=1)
        self.btn_reload_stop = ctk.CTkButton(nav, image=get_icon("refresh", 13, TEXT_PRIMARY), command=self._on_reload_or_stop, **btn_cfg)
        self.btn_reload_stop.grid(row=0, column=2, padx=1)
        self.btn_reload_stop.bind("<Button-3>", self._show_reload_context_menu, add="+")
        for _attr in ("_canvas", "_image_label", "_text_label"):
            _sub = getattr(self.btn_reload_stop, _attr, None)
            if _sub is not None:
                try:
                    _sub.bind("<Button-3>", self._show_reload_context_menu, add="+")
                except Exception:
                    pass
        ctk.CTkButton(nav, image=get_icon("home", 14, TEXT_PRIMARY), command=self.go_home, **btn_cfg).grid(row=0, column=3, padx=(1, 6))

        self.lbl_sec = ctk.CTkLabel(nav, text="", image=get_accent_icon("lock", 13, glow=False), width=22, cursor="hand2")
        self.lbl_sec.grid(row=0, column=4, padx=(2, 2))
        self.lbl_sec.bind("<Button-1>", lambda _e: self._toggle_site_permissions_popup(), add="+")
        if hasattr(self.lbl_sec, "_image_label") and self.lbl_sec._image_label is not None:
            try:
                self.lbl_sec._image_label.bind("<Button-1>", lambda _e: self._toggle_site_permissions_popup(), add="+")
            except Exception:
                pass

        self.entry_url = ctk.CTkEntry(
            nav, height=30, corner_radius=15, fg_color=_BRAVE_OMNI_BG, border_width=1,
            border_color=_BRAVE_OMNI_BORDER, text_color=TEXT_PRIMARY,
            placeholder_text="Rechercher sur Google ou saisir une URL", state="normal",
        )
        self.entry_url.grid(row=0, column=5, sticky="ew", padx=(0, 8))
        self.entry_url.bind("<Return>", lambda _e: self._submit_url_entry())
        self.entry_url.bind("<Escape>", self._on_url_escape)
        self.entry_url.bind("<KeyRelease>", self._on_url_keyrelease)
        self.entry_url.bind("<FocusIn>", lambda _e: self.entry_url.configure(border_color=_BRAVE_OMNI_FOCUS), add="+")
        self.entry_url.bind("<FocusOut>", lambda _e: (self.entry_url.configure(border_color=_BRAVE_OMNI_BORDER), self.after(160, self._hide_suggestions)), add="+")
        self.entry_url.bind("<Button-1>", self._on_url_click, add="+")
        self.entry_url.bind("<Button-3>", self._show_url_context_menu, add="+")
        if hasattr(self.entry_url, "_entry"):
            self.entry_url._entry.bind("<Button-1>", self._on_url_click, add="+")
            self.entry_url._entry.bind("<Button-3>", self._show_url_context_menu, add="+")
            self.entry_url._entry.bind("<Return>", lambda _e: self._submit_url_entry())
            self.entry_url._entry.bind("<Escape>", self._on_url_escape)
            self.entry_url._entry.bind("<FocusIn>", lambda _e: self.entry_url.configure(border_color=_BRAVE_OMNI_FOCUS), add="+")
            self.entry_url._entry.bind("<FocusOut>", lambda _e: (self.entry_url.configure(border_color=_BRAVE_OMNI_BORDER), self.after(160, self._hide_suggestions)), add="+")
        try:
            top_w = self.winfo_toplevel()
            self._outside_click_bind_id = top_w.bind("<Button-1>", self._on_global_click, add="+")
            self._top_configure_bind_id = top_w.bind("<Configure>", self._on_host_configure, add="+")
            self._top_unmap_bind_id = top_w.bind("<Unmap>", self._on_host_unmap, add="+")
            self._top_map_bind_id = top_w.bind("<Map>", self._on_host_map, add="+")
            self._top_focusout_bind_id = top_w.bind("<FocusOut>", self._on_host_focus_out, add="+")
            self._top_focusin_bind_id = top_w.bind("<FocusIn>", self._on_host_focus_in, add="+")
        except Exception:
            self._outside_click_bind_id = None
            self._top_configure_bind_id = None
            self._top_unmap_bind_id = None
            self._top_map_bind_id = None
            self._top_focusout_bind_id = None
            self._top_focusin_bind_id = None

        star_pin_frame = ctk.CTkFrame(nav, fg_color="transparent")
        star_pin_frame.grid(row=0, column=6, padx=2)
        self.btn_star = ctk.CTkButton(
            star_pin_frame, text="", image=get_icon("star", 15, TEXT_SECONDARY),
            width=30, height=32, corner_radius=8, fg_color="transparent", hover_color=HOVER_BG,
            command=self._toggle_bookmark,
        )
        self.btn_star.pack(side="left", padx=(0, 1))
        self.btn_pin = ctk.CTkButton(
            star_pin_frame, text="", image=get_icon("pin", 14, TEXT_SECONDARY),
            width=30, height=32, corner_radius=8, fg_color="transparent", hover_color=HOVER_BG,
            command=lambda: self.toggle_pin_tab(self._active_tab_id),
        )
        self.btn_pin.pack(side="left")

        # Compteur bouclier AdBlock compact façon Brave (largeur STRICTEMENT fixe 68px)
        self.btn_adblock = ctk.CTkButton(
            nav, text="ON", image=get_accent_icon("shield", 14, glow=False), compound="left",
            width=68, height=28, corner_radius=14,
            fg_color="transparent", hover_color=_BRAVE_HOVER, border_width=0,
            text_color="#86EFAC", font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            command=self._show_adblock_menu_from_click,
        )
        self.btn_adblock.grid(row=0, column=7, padx=2)
        self.btn_adblock.bind("<Button-3>", self._show_adblock_menu)

        ctk.CTkButton(nav, text="", image=get_icon("minus", 12, _BRAVE_TEXT_MUTED), width=24, height=24, corner_radius=12, fg_color="transparent", hover_color=_BRAVE_HOVER, border_width=0, command=lambda: self._adjust_zoom(-0.1)).grid(row=0, column=8, padx=(2, 0))
        self.lbl_zoom = ctk.CTkLabel(nav, text="100%", font=ctk.CTkFont(family=FONT_FAMILY, size=10, weight="bold"), text_color=_BRAVE_TEXT_MUTED, width=34)
        self.lbl_zoom.grid(row=0, column=9, padx=0)
        ctk.CTkButton(nav, text="", image=get_icon("plus", 12, _BRAVE_TEXT_MUTED), width=24, height=24, corner_radius=12, fg_color="transparent", hover_color=_BRAVE_HOVER, border_width=0, command=lambda: self._adjust_zoom(0.1)).grid(row=0, column=10, padx=(0, 2))

        ctk.CTkButton(nav, text="", image=get_icon("clock", 14, TEXT_PRIMARY), width=28, height=28, corner_radius=14, fg_color="transparent", hover_color=_BRAVE_HOVER, command=self._open_history_dialog).grid(row=0, column=11, padx=1)
        ctk.CTkButton(nav, text="", image=get_icon("maximize", 14, TEXT_PRIMARY), width=28, height=28, corner_radius=14, fg_color="transparent", hover_color=_BRAVE_HOVER, command=self.toggle_fullscreen).grid(row=0, column=12, padx=1)

        # Raccourci téléchargements : slot STRICTEMENT fixe (56px, 0px shift quand le compteur change)
        dl_slot = ctk.CTkFrame(nav, width=56, height=30, fg_color="transparent")
        dl_slot.grid(row=0, column=13, padx=1)
        dl_slot.grid_propagate(False)
        dl_slot.grid_columnconfigure(0, weight=1)
        dl_slot.grid_rowconfigure(0, weight=1)
        self.btn_downloads_shortcut = ctk.CTkButton(
            dl_slot, text="", image=get_accent_icon("download", 14, glow=False), compound="left",
            width=56, height=28, corner_radius=14, fg_color="transparent", hover_color=_BRAVE_HOVER,
            border_width=0, border_color=_BRAVE_BAR_BG,
            text_color=TEXT_PRIMARY, font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            command=self.toggle_download_bubble,
        )
        self.btn_downloads_shortcut.grid(row=0, column=0, sticky="nsew")

        # Pastille HLS : emplacement STRICTEMENT réservé (width=102, 0px shift)
        self.hls_badge_slot = ctk.CTkFrame(nav, width=102, height=24, corner_radius=999, fg_color=_BRAVE_BAR_BG, border_width=1, border_color=_BRAVE_BAR_BG)
        self.hls_badge_slot.grid(row=0, column=14, padx=(2, 8))
        self.hls_badge_slot.grid_propagate(False)
        self.hls_badge_slot.grid_columnconfigure(0, weight=1)
        self.hls_badge_slot.grid_rowconfigure(0, weight=1)

        self.lbl_stream_badge = ctk.CTkLabel(
            self.hls_badge_slot, text="", font=ctk.CTkFont(family=FONT_FAMILY, size=10, weight="bold"),
            text_color=GREEN, width=94,
        )
        self.lbl_stream_badge.grid(row=0, column=0)

        # Barre de progression overlay 2px (position absolue en bas de nav_bar -> 0 saut vertical)
        self.loading_bar = ctk.CTkProgressBar(nav, height=2, corner_radius=0, fg_color=_BRAVE_BAR_BG, progress_color=ACCENT_LIGHT)
        self.loading_bar.set(0.0)
        self.loading_bar.place(relx=0.0, rely=1.0, relwidth=1.0, x=0, y=-1, anchor="sw")

        # Ligne 2 : Barre de favoris plate façon Brave (height=26px, icônes + texte sans boîtes)
        self.bookmarks_bar = ctk.CTkFrame(self, fg_color=_BRAVE_BAR_BG, corner_radius=0, height=26)
        self.bookmarks_bar.grid(row=2, column=0, sticky="ew", padx=0, pady=0)
        self.bookmarks_bar.pack_propagate(False)
        self.bookmarks_bar.bind("<Configure>", self._on_bookmarks_configure, add="+")
        self._render_bookmarks_bar()
        self._bookmarks_divider = tk.Frame(self.bookmarks_bar, bg=_BRAVE_DIVIDER, height=1, bd=0, highlightthickness=0)
        self._bookmarks_divider.place(relx=0.0, rely=1.0, relwidth=1.0, anchor="sw")

        # Ligne 3 : Barre Ctrl+F (masquée par défaut)
        self.find_bar = ctk.CTkFrame(self, fg_color=CARD_TOP, corner_radius=8, border_width=1, border_color=BORDER)
        self.entry_find = ctk.CTkEntry(self.find_bar, width=220, height=26, placeholder_text="Rechercher dans la page…")
        self.entry_find.pack(side="left", padx=(8, 4), pady=4)
        self.entry_find.bind("<Return>", lambda _e: self._run_find(backwards=False))
        self.entry_find.bind("<Escape>", lambda _e: self.hide_find_bar())
        ctk.CTkButton(self.find_bar, text="▲", width=26, height=26, command=lambda: self._run_find(backwards=True)).pack(side="left", padx=2)
        ctk.CTkButton(self.find_bar, text="▼", width=26, height=26, command=lambda: self._run_find(backwards=False)).pack(side="left", padx=2)
        self.lbl_find_status = ctk.CTkLabel(self.find_bar, text="", font=ctk.CTkFont(size=10), text_color=TEXT_SECONDARY)
        self.lbl_find_status.pack(side="left", padx=6)
        ctk.CTkButton(self.find_bar, text="", image=get_icon("x", 13, TEXT_SECONDARY), width=26, height=26, fg_color="transparent", hover_color=HOVER_BG, command=self.hide_find_bar).pack(side="left", padx=(2, 6))

        # Bandeau discret de capture de nouveau lien (Rafraîchir le lien façon IDM, masqué par défaut)
        self.refresh_link_banner = ctk.CTkFrame(
            self,
            fg_color=ORANGE_SUBTLE,
            corner_radius=10,
            border_width=1,
            border_color=ORANGE,
        )
        self.lbl_refresh_banner = ctk.CTkLabel(
            self.refresh_link_banner,
            text="",
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            text_color="#FDE68A",
            anchor="w",
        )
        self.lbl_refresh_banner.pack(side="left", fill="x", expand=True, padx=(12, 8), pady=6)
        self.btn_refresh_manual = ctk.CTkButton(
            self.refresh_link_banner,
            text="Coller manuellement",
            width=136,
            height=26,
            corner_radius=7,
            fg_color=CARD_ALT,
            hover_color=HOVER_BG,
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            command=self._on_refresh_banner_manual,
        )
        self.btn_refresh_manual.pack(side="left", padx=(0, 6), pady=5)
        ctk.CTkButton(
            self.refresh_link_banner,
            text="Annuler",
            width=74,
            height=26,
            corner_radius=7,
            fg_color="#2B1418",
            hover_color=RED_HOVER,
            border_width=1,
            border_color="#4C1D24",
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            command=self.cancel_link_refresh_capture,
        ).pack(side="left", padx=(0, 10), pady=5)

        # Bandeau discret de réparation en cas de blocage de chargement (ex. cache/Service Worker WhatsApp Web)
        self.page_repair_banner = ctk.CTkFrame(
            self,
            fg_color=ORANGE_SUBTLE,
            corner_radius=10,
            border_width=1,
            border_color=ORANGE,
        )
        self.lbl_repair_banner = ctk.CTkLabel(
            self.page_repair_banner,
            text="Chargement bloqué — Réparer cette page",
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            text_color="#FDE68A",
            anchor="w",
        )
        self.lbl_repair_banner.pack(side="left", fill="x", expand=True, padx=(12, 8), pady=6)
        ctk.CTkButton(
            self.page_repair_banner,
            text="Réparer cette page",
            width=142,
            height=26,
            corner_radius=7,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            command=lambda: self.clear_site_cache_and_reload(self._active_tab_id),
        ).pack(side="left", padx=(0, 6), pady=5)
        ctk.CTkButton(
            self.page_repair_banner,
            text="",
            image=get_icon("x", 12, TEXT_SECONDARY),
            width=26,
            height=26,
            corner_radius=7,
            fg_color="transparent",
            hover_color=HOVER_BG,
            command=self._dismiss_page_repair_banner,
        ).pack(side="left", padx=(0, 8), pady=5)

        # Ligne 4 : Zone hôte native WebView2
        self.host_frame = tk.Frame(self, bg=BG_DARK, highlightthickness=0, bd=0)
        self.host_frame.grid(row=4, column=0, sticky="nsew", padx=4, pady=(0, 4))
        self.host_frame.bind("<Configure>", self._on_host_configure)

        self.lbl_placeholder = ctk.CTkLabel(
            self.host_frame, text="Chargement du navigateur intégré…",
            font=ctk.CTkFont(family=FONT_FAMILY, size=14, weight="bold"), text_color=TEXT_SECONDARY,
        )
        self.lbl_placeholder.place(relx=0.5, rely=0.5, anchor="center")

        # Restaurer les onglets épinglés persistants en chargement paresseux (lazy-load)
        saved_pinned = self.pinned_store.load()
        for item in saved_pinned:
            self._register_ui_tab(
                item["id"],
                url=item["url"],
                title=item["title"],
                private=False,
                activate=False,
                pinned=True,
                materialized=False,
            )
        # Ajouter un Nouvel onglet normal à droite (actif au démarrage -> onglets épinglés restent en lazy-load)
        first_normal_id = "tab_1"
        while first_normal_id in self._tabs:
            self._tab_seq += 1
            first_normal_id = f"tab_{self._tab_seq}"
        self._register_ui_tab(
            first_normal_id,
            url="",
            title="Nouvel onglet",
            private=False,
            activate=True,
            pinned=False,
            materialized=False,
        )
        self._refresh_adblock_ui()

    def _sort_tab_order(self) -> None:
        pinned_ids = [tid for tid in self._tab_order if self._tabs.get(tid, {}).get("pinned")]
        normal_ids = [tid for tid in self._tab_order if not self._tabs.get(tid, {}).get("pinned")]
        self._tab_order = pinned_ids + normal_ids

    def _save_pinned_tabs(self) -> None:
        ordered = [self._tabs[tid] for tid in self._tab_order if tid in self._tabs]
        self.pinned_store.save(ordered)

    def pin_tab(self, tab_id: str) -> bool:
        t = self._tabs.get(tab_id)
        if t is None or t.get("closing") or t.get("private"):
            return False
        if not str(t.get("url") or "").lower().startswith(("http://", "https://")):
            return False
        t["pinned"] = True
        self._sort_tab_order()
        self._save_pinned_tabs()
        self._render_tab_strip()
        self._sync_toolbar_to_active_tab()
        return True

    def unpin_tab(self, tab_id: str) -> bool:
        t = self._tabs.get(tab_id)
        if t is None or t.get("closing"):
            return False
        t["pinned"] = False
        self._sort_tab_order()
        self._save_pinned_tabs()
        self._render_tab_strip()
        self._sync_toolbar_to_active_tab()
        return True

    def toggle_pin_tab(self, tab_id: str) -> bool:
        t = self._tabs.get(tab_id)
        if t is None or t.get("private"):
            return False
        return self.unpin_tab(tab_id) if t.get("pinned") else self.pin_tab(tab_id)

    def duplicate_tab(self, tab_id: str) -> str:
        t = self._tabs.get(tab_id)
        if t is None:
            return ""
        return self.new_tab(str(t.get("url") or ""), private=bool(t.get("private")), bypass_debounce=True)

    def close_other_tabs(self, keep_tab_id: str) -> int:
        """Ferme tous les onglets non épinglés autres que keep_tab_id."""
        to_close = [
            tid for tid in list(self._tab_order)
            if tid != keep_tab_id and not self._tabs.get(tid, {}).get("pinned") and not self._tabs.get(tid, {}).get("closing")
        ]
        for tid in to_close:
            self.close_tab(tid, record_closed=True, switch_target=keep_tab_id)
        if keep_tab_id in self._tabs and self._active_tab_id != keep_tab_id:
            self.switch_tab(keep_tab_id)
        return len(to_close)

    def reorder_tab(self, tab_id: str, target_index: int) -> bool:
        """Réorganise un onglet à l'intérieur de sa zone (épinglés entre eux, normaux entre eux) sans recharger."""
        if tab_id not in self._tabs or tab_id not in self._tab_order:
            return False
        self._sort_tab_order()
        pinned_ids = [tid for tid in self._tab_order if self._tabs.get(tid, {}).get("pinned")]
        normal_ids = [tid for tid in self._tab_order if not self._tabs.get(tid, {}).get("pinned")]
        is_pin = bool(self._tabs[tab_id].get("pinned"))
        if is_pin:
            if len(pinned_ids) < 2:
                return False
            src = pinned_ids.index(tab_id)
            dst = max(0, min(len(pinned_ids) - 1, int(target_index)))
            if src == dst:
                return False
            pinned_ids.pop(src)
            pinned_ids.insert(dst, tab_id)
        else:
            if len(normal_ids) < 2:
                return False
            src = normal_ids.index(tab_id)
            local_target = int(target_index) - len(pinned_ids)
            dst = max(0, min(len(normal_ids) - 1, local_target))
            if src == dst:
                return False
            normal_ids.pop(src)
            normal_ids.insert(dst, tab_id)
        self._tab_order = pinned_ids + normal_ids
        if is_pin:
            self._save_pinned_tabs()
        self._render_tab_strip()
        return True

    def _on_tab_strip_configure(self, event: Any = None) -> None:
        if self._destroyed or self._rendering_tab_strip:
            return
        try:
            new_w = int(getattr(event, "width", 0) or self.tab_canvas.winfo_width() or 0)
        except Exception:
            new_w = 0
        if new_w < 80:
            return
        if self._tab_strip_last_width > 0 and abs(new_w - self._tab_strip_last_width) <= 8:
            return
        self._schedule_render_tab_strip(45)

    def _schedule_render_tab_strip(self, delay_ms: int = 40) -> None:
        """Ordonnanceur avec debounce obligatoire pour coalescer les rafales d'événements onglets."""
        if self._destroyed:
            return
        for attr in ("_tab_strip_render_job", "_tab_strip_resize_job"):
            old = getattr(self, attr, None)
            if old is not None:
                try:
                    self.after_cancel(old)
                except Exception:
                    pass
                setattr(self, attr, None)
        try:
            job = self.after(max(1, int(delay_ms)), self._run_scheduled_tab_strip_render)
            self._tab_strip_render_job = job
            self._tab_strip_resize_job = job
        except Exception:
            pass

    def _run_scheduled_tab_strip_render(self) -> None:
        self._tab_strip_render_job = None
        self._tab_strip_resize_job = None
        if self._destroyed:
            return
        self._render_tab_strip()

    def _on_tab_strip_mousewheel(self, event: Any) -> None:
        if not self._tab_strip_overflow:
            return
        delta = getattr(event, "delta", 0)
        if not delta:
            return
        units = -1 if delta > 0 else 1
        try:
            self.tab_canvas.xview_scroll(units * 2, "units")
        except Exception:
            pass

    def _scroll_tab_strip(self, direction: int) -> None:
        try:
            self.tab_canvas.xview_scroll(int(direction) * 4, "units")
        except Exception:
            pass

    def _show_tab_tooltip(self, widget: Any, text: str) -> None:
        self._hide_tab_tooltip()
        clean = str(text or "").strip()
        if not clean or self._destroyed:
            return

        def _spawn() -> None:
            if self._destroyed:
                return
            try:
                x = int(widget.winfo_rootx()) + 4
                y = int(widget.winfo_rooty()) + int(widget.winfo_height()) + 4
                tip = tk.Toplevel(self)
                tip.wm_overrideredirect(True)
                tip.wm_geometry(f"+{x}+{y}")
                try:
                    tip.attributes("-topmost", True)
                except Exception:
                    pass
                lbl = tk.Label(
                    tip, text=clean[:80], bg="#0F172A", fg=TEXT_PRIMARY,
                    font=(FONT_FAMILY, 9), padx=8, pady=4,
                    highlightthickness=1, highlightbackground=BORDER,
                )
                lbl.pack()
                self._tab_tooltip_win = tip
            except Exception:
                pass

        self._tab_tooltip_job = self.after(280, _spawn)

    def _hide_tab_tooltip(self) -> None:
        if self._tab_tooltip_job is not None:
            try:
                self.after_cancel(self._tab_tooltip_job)
            except Exception:
                pass
            self._tab_tooltip_job = None
        if self._tab_tooltip_win is not None:
            try:
                self._tab_tooltip_win.destroy()
            except Exception:
                pass
            self._tab_tooltip_win = None

    def _show_tab_context_menu(self, event: Any, tab_id: str) -> None:
        t = self._tabs.get(tab_id)
        if t is None:
            return
        menu = Menu(self, tearoff=0)
        is_priv = bool(t.get("private"))
        is_pin = bool(t.get("pinned"))
        can_pin = (not is_priv) and str(t.get("url") or "").lower().startswith(("http://", "https://"))
        if is_pin:
            menu.add_command(label="Désépingler l'onglet", command=lambda x=tab_id: self.unpin_tab(x))
        else:
            menu.add_command(
                label="Épingler l'onglet",
                state="normal" if can_pin else "disabled",
                command=lambda x=tab_id: self.pin_tab(x),
            )
        menu.add_command(label="Recharger", command=lambda x=tab_id: (self.switch_tab(x), self._send_active({"cmd": "reload"})))
        can_reload_site = str(t.get("url") or "").lower().startswith(("http://", "https://"))
        menu.add_command(label="Dupliquer l'onglet", command=lambda x=tab_id: self.duplicate_tab(x))
        menu.add_command(
            label="Vider le cache de ce site et recharger",
            state="normal" if can_reload_site else "disabled",
            command=lambda x=tab_id: self.clear_site_cache_and_reload(x),
        )
        menu.add_separator()
        other_closable = any(
            tid != tab_id and not self._tabs.get(tid, {}).get("pinned")
            for tid in self._tab_order
        )
        menu.add_command(
            label="Fermer l'onglet",
            state="disabled" if is_pin else "normal",
            command=lambda x=tab_id: self.close_tab(x),
        )
        menu.add_command(
            label="Fermer les autres onglets",
            state="normal" if other_closable else "disabled",
            command=lambda x=tab_id: self.close_other_tabs(x),
        )
        try:
            menu.tk_popup(event.x_root, event.y_root)
        except Exception:
            pass

    def _register_ui_tab(
        self,
        tab_id: str,
        url: str = "",
        title: str = "Nouvel onglet",
        private: bool = False,
        activate: bool = True,
        pinned: bool = False,
        materialized: bool = True,
        insert_after_tab_id: str = "",
    ) -> None:
        self._tabs[tab_id] = {
            "id": tab_id, "url": url, "title": title, "private": private,
            "pinned": bool(pinned and not private),
            "materialized": bool(materialized),
            "loading": False, "blocked": 0, "ads_blocked": 0, "trackers_blocked": 0, "threats_blocked": 0,
            "stream": None, "favicon_uri": "", "has_unread_notif": False,
            "playing_audio": False, "muted": False, "zoom": 1.0,
            "repair_needed": False, "repair_reason": "",
        }
        if tab_id not in self._tab_order:
            if insert_after_tab_id and insert_after_tab_id in self._tab_order:
                ins_idx = self._tab_order.index(insert_after_tab_id) + 1
                self._tab_order.insert(ins_idx, tab_id)
            else:
                self._tab_order.append(tab_id)
        self._sort_tab_order()
        if activate:
            self._active_tab_id = tab_id
        if url and str(url).lower().startswith(("http://", "https://")) and not self.favicon_cache.has_cached_file(url):
            self.favicon_cache.fetch_async(
                url,
                on_ready=lambda _h, x=tab_id: self.after(
                    0,
                    lambda t_id=x: (
                        None if self._destroyed or self._update_tab_widget_in_place(t_id)
                        else self._schedule_render_tab_strip(40)
                    ),
                ) if not self._destroyed else None,
            )
        self._render_tab_strip()
        self._sync_toolbar_to_active_tab()

    def _bind_tab_drag(self, widgets: list[Any], tab_id: str) -> None:
        def _on_press(event: Any) -> None:
            self._hide_tab_tooltip()
            self._tab_drag_state = {
                "tab_id": tab_id,
                "start_x": int(getattr(event, "x_root", 0)),
                "dragging": False,
                "target_idx": self._tab_order.index(tab_id) if tab_id in self._tab_order else 0,
            }

        def _on_motion(event: Any) -> None:
            st = self._tab_drag_state
            if not st or st.get("tab_id") != tab_id:
                return
            cur_x = int(getattr(event, "x_root", 0))
            if not st["dragging"] and abs(cur_x - st["start_x"]) > 6:
                st["dragging"] = True
            if not st["dragging"]:
                return
            t_obj = self._tabs.get(tab_id)
            if not t_obj:
                return
            is_pin = bool(t_obj.get("pinned"))
            local_x = cur_x - self.tab_buttons_frame.winfo_rootx()
            best_idx = st["target_idx"]
            indicator_x = 0
            pinned_cnt = sum(1 for x in self._tab_order if self._tabs.get(x, {}).get("pinned"))
            lo = 0 if is_pin else pinned_cnt
            hi = (pinned_cnt - 1) if is_pin else (len(self._tab_order) - 1)
            for idx, (tid_i, px0, px1) in enumerate(self._tab_slot_bounds):
                if idx < lo or idx > hi:
                    continue
                mid = (px0 + px1) // 2
                if local_x >= mid:
                    best_idx = idx
                    indicator_x = px1 + 1
                elif idx == lo:
                    best_idx = lo
                    indicator_x = max(0, px0 - 2)
                    break
                else:
                    indicator_x = max(0, px0 - 2)
                    break
            st["target_idx"] = best_idx
            if self._tab_drop_indicator is None or not self._tab_drop_indicator.winfo_exists():
                self._tab_drop_indicator = tk.Frame(self.tab_buttons_frame, bg="#3B82F6", width=2, height=28, bd=0, highlightthickness=0)
            self._tab_drop_indicator.place(x=indicator_x, y=2, width=2, height=28)
            self._tab_drop_indicator.lift()

        def _on_release(_event: Any) -> None:
            st = self._tab_drag_state
            self._tab_drag_state = None
            if self._tab_drop_indicator is not None:
                try:
                    self._tab_drop_indicator.place_forget()
                except Exception:
                    pass
            if not st or st.get("tab_id") != tab_id:
                return
            if st.get("dragging"):
                self.reorder_tab(tab_id, int(st.get("target_idx", 0)))
            else:
                self.switch_tab(tab_id)

        for w in widgets:
            try:
                w.bind("<ButtonPress-1>", _on_press, add="+")
                w.bind("<B1-Motion>", _on_motion, add="+")
                w.bind("<ButtonRelease-1>", _on_release, add="+")
                w.bind("<MouseWheel>", self._on_tab_strip_mousewheel, add="+")
            except Exception:
                pass

    def _update_tab_widget_in_place(self, tab_id: str) -> bool:
        """Met à jour titre, favicon, tooltip et pastille de notification en place sans détruire la barre."""
        if self._destroyed:
            return True
        if self._rendering_tab_strip:
            self._render_tab_strip_pending = True
            return True
        t = self._tabs.get(tab_id)
        entry = self._tab_widgets.get(tab_id)
        if not t or not entry:
            return False
        pill = entry.get("pill")
        try:
            if pill is None or not pill.winfo_exists():
                return False
        except Exception:
            return False
        is_act = (tab_id == self._active_tab_id)
        is_pin = bool(t.get("pinned"))
        has_audio_btn = bool(t.get("playing_audio") or t.get("muted"))
        is_muted = bool(t.get("muted"))
        if (
            entry.get("pinned") != is_pin
            or entry.get("has_audio_btn") != has_audio_btn
            or entry.get("muted") != is_muted
        ):
            return False
        try:
            url_str = str(t.get("url") or "")
            has_unread = bool(t.get("has_unread_notif"))
            if is_pin:
                if pill is not None and entry.get("is_active") != is_act:
                    pill.configure(
                        fg_color=_BRAVE_BAR_BG if is_act else _BRAVE_STRIP_BG,
                        border_color=_BRAVE_TAB_BORDER if is_act else _BRAVE_STRIP_BG,
                    )
                    entry["is_active"] = is_act
                fav_img = self.favicon_cache.get_icon(url_str)
                if fav_img is None:
                    fav_img = get_accent_icon("globe", 14, glow=False)
                lbl_fav = entry.get("lbl_icon")
                if lbl_fav is not None and entry.get("last_img") is not fav_img:
                    lbl_fav.configure(image=fav_img)
                    entry["last_img"] = fav_img
                entry["tip_text"] = (str(t.get("title") or "").strip() or _domain_fallback_title(url_str) or "Onglet épinglé")
                dot_p = entry.get("dot")
                if dot_p is not None and entry.get("last_unread") != has_unread:
                    if has_unread:
                        dot_p.place(relx=1.0, rely=0.0, x=-4, y=4, anchor="ne")
                    else:
                        dot_p.place_forget()
                    entry["last_unread"] = has_unread
            else:
                lbl_t = entry.get("lbl_title")
                if pill is not None and entry.get("is_active") != is_act:
                    bg = "#2A2444" if (t["private"] and is_act) else (_BRAVE_BAR_BG if is_act else _BRAVE_STRIP_BG)
                    border = "#6D54C7" if (t["private"] and is_act) else (_BRAVE_TAB_BORDER if is_act else _BRAVE_STRIP_BG)
                    pill.configure(fg_color=bg, border_color=border)
                    if lbl_t is not None:
                        lbl_t.configure(
                            text_color=TEXT_PRIMARY if is_act else _BRAVE_TEXT_MUTED,
                            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold" if is_act else "normal"),
                        )
                    entry["is_active"] = is_act
                ico_name = "incognito" if t["private"] else "globe"
                use_fav = (
                    (not t["private"])
                    and url_str.lower().startswith(("http://", "https://"))
                    and self.favicon_cache.has_cached_file(url_str)
                )
                tab_img = self.favicon_cache.get_icon(url_str) if use_fav else (
                    get_accent_icon(ico_name, 13, glow=False) if is_act else get_icon(ico_name, 13, _BRAVE_TEXT_MUTED)
                )
                lbl_icon = entry.get("lbl_icon")
                if lbl_icon is not None and entry.get("last_img") is not tab_img:
                    lbl_icon.configure(image=tab_img)
                    entry["last_img"] = tab_img
                max_chars = int(entry.get("max_chars") or 12)
                raw_t = (t.get("title") or "Nouvel onglet").strip()
                short_t = (raw_t[: max_chars - 1] + "…") if len(raw_t) > max_chars else raw_t
                if lbl_t is not None and entry.get("last_text") != short_t:
                    lbl_t.configure(text=short_t)
                    entry["last_text"] = short_t
                dot_n = entry.get("dot")
                if dot_n is not None and lbl_t is not None and entry.get("last_unread") != has_unread:
                    if has_unread:
                        dot_n.pack(side="left", before=lbl_t, padx=(0, 3))
                    else:
                        dot_n.pack_forget()
                    entry["last_unread"] = has_unread
            self._tab_strip_inplace_update_count += 1
            return True
        except Exception:
            return False

    def _compute_tab_strip_layout_and_sig(self) -> tuple[int, list[str], list[str], dict[str, Any], tuple[Any, ...]]:
        pinned_ids = [tid for tid in self._tab_order if self._tabs.get(tid, {}).get("pinned")]
        normal_ids = [tid for tid in self._tab_order if not self._tabs.get(tid, {}).get("pinned")]
        try:
            avail_w = int(self.tab_canvas.winfo_width())
        except Exception:
            avail_w = 0
        if avail_w < 80:
            try:
                avail_w = max(480, int(self.winfo_width() or 1000) - 140)
            except Exception:
                avail_w = 860
        layout = compute_tab_strip_layout(avail_w, len(pinned_ids), len(normal_ids))
        struct_items = []
        for tid in self._tab_order:
            t = self._tabs.get(tid)
            if not t:
                continue
            struct_items.append((
                tid,
                bool(t.get("pinned")),
                bool(t.get("private")),
                (tid == self._active_tab_id) if (not t.get("pinned") and not layout["show_close_inactive"]) else False,
                bool(t.get("playing_audio")),
                bool(t.get("muted")),
            ))
        struct_sig = (
            tuple(struct_items),
            int(layout["pinned_width"]),
            int(layout["normal_width"]),
            bool(layout["overflow"]),
            bool(layout["show_close_inactive"]),
        )
        return avail_w, pinned_ids, normal_ids, layout, struct_sig

    def _render_tab_strip(self, *, force: bool = False) -> None:
        if self._destroyed:
            return
        if self._rendering_tab_strip:
            self._render_tab_strip_pending = True
            return
        self._rendering_tab_strip = True
        self._tab_strip_resize_job = None
        self._tab_strip_render_job = None
        try:
            self._sort_tab_order()
            avail_w, pinned_ids, normal_ids, layout, struct_sig = self._compute_tab_strip_layout_and_sig()
            self._tab_strip_last_width = avail_w

            if (
                not force
                and struct_sig == self._tab_strip_last_struct_sig
                and self._tab_widgets
                and all(tid in self._tab_widgets for tid in self._tab_order if tid in self._tabs)
            ):
                all_ok = True
                for tid in self._tab_order:
                    if tid in self._tabs and not self._update_tab_widget_in_place(tid):
                        all_ok = False
                        break
                if all_ok:
                    return

            self._tab_strip_full_rebuild_count += 1
            self._hide_tab_tooltip()
            for child in self.tab_buttons_frame.winfo_children():
                child.destroy()
            self._tab_drop_indicator = None
            self._tab_widgets = {}
            self._tab_slot_bounds: list[tuple[str, int, int]] = []

            self._tab_strip_overflow = bool(layout["overflow"])
            if self._tab_strip_overflow:
                self.tab_scroll_frame.grid()
            else:
                self.tab_scroll_frame.grid_remove()
                try:
                    self.tab_canvas.xview_moveto(0.0)
                except Exception:
                    pass

            x_cursor = 0
            for group_idx, group_ids in enumerate((pinned_ids, normal_ids)):
                if group_idx == 1 and pinned_ids and normal_ids:
                    div = tk.Frame(self.tab_buttons_frame, bg="#2D3A4F", width=1, height=20, bd=0, highlightthickness=0)
                    div.pack(side="left", padx=(3, 5), pady=6)
                    x_cursor += 9

                for tid in group_ids:
                    t = self._tabs.get(tid)
                    if not t:
                        continue
                    is_act = (tid == self._active_tab_id)
                    is_pin = bool(t.get("pinned"))
                    has_unread = bool(t.get("has_unread_notif"))
                    if is_pin:
                        bg = _BRAVE_BAR_BG if is_act else _BRAVE_STRIP_BG
                        border = _BRAVE_TAB_BORDER if is_act else _BRAVE_STRIP_BG
                        pill_w = int(layout["pinned_width"])
                        pill = ctk.CTkFrame(
                            self.tab_buttons_frame, fg_color=bg, corner_radius=8,
                            border_width=1, border_color=border, width=pill_w, height=28,
                        )
                        pill.pack(side="left", padx=(0, 3), pady=1)
                        pill.pack_propagate(False)
                        self._tab_slot_bounds.append((tid, x_cursor, x_cursor + pill_w))
                        x_cursor += pill_w + 4

                        url_str = str(t.get("url") or "")
                        fav_img = self.favicon_cache.get_icon(url_str)
                        if fav_img is None:
                            fav_img = get_accent_icon("globe", 14, glow=False)
                        lbl_fav = ctk.CTkLabel(pill, text="", image=fav_img, width=22, height=22)
                        lbl_fav.place(relx=0.5, rely=0.5, anchor="center")
                        dot_p = tk.Frame(pill, bg="#3B82F6", width=7, height=7, bd=0, highlightthickness=0)
                        if has_unread:
                            dot_p.place(relx=1.0, rely=0.0, x=-4, y=4, anchor="ne")

                        tip_text = (str(t.get("title") or "").strip() or _domain_fallback_title(url_str) or "Onglet épinglé")
                        entry: dict[str, Any] = {
                            "pill": pill,
                            "lbl_icon": lbl_fav,
                            "lbl_title": None,
                            "dot": dot_p,
                            "pinned": True,
                            "is_active": is_act,
                            "has_audio_btn": False,
                            "muted": False,
                            "last_img": fav_img,
                            "last_text": "",
                            "last_unread": has_unread,
                            "tip_text": tip_text,
                        }
                        self._tab_widgets[tid] = entry
                        for w in (pill, lbl_fav):
                            w.bind("<Button-2>", lambda _e, x=tid: self.close_tab(x))
                            w.bind("<Button-3>", lambda e, x=tid: self._show_tab_context_menu(e, x))
                            w.bind("<Enter>", lambda _e, ww=pill, ent=entry: self._show_tab_tooltip(ww, str(ent.get("tip_text") or "")), add="+")
                            w.bind("<Leave>", lambda _e: self._hide_tab_tooltip(), add="+")
                        self._bind_tab_drag([pill, lbl_fav], tid)
                    else:
                        bg = "#2A2444" if (t["private"] and is_act) else (_BRAVE_BAR_BG if is_act else _BRAVE_STRIP_BG)
                        border = "#6D54C7" if (t["private"] and is_act) else (_BRAVE_TAB_BORDER if is_act else _BRAVE_STRIP_BG)
                        pill_w = int(layout["normal_width"])
                        show_close = bool(is_act or layout["show_close_inactive"])
                        has_audio_btn = bool(t["playing_audio"] or t["muted"])
                        pill = ctk.CTkFrame(
                            self.tab_buttons_frame, fg_color=bg, corner_radius=8,
                            border_width=1, border_color=border, width=pill_w, height=28,
                        )
                        pill.pack(side="left", padx=(0, 3), pady=1)
                        pill.pack_propagate(False)
                        self._tab_slot_bounds.append((tid, x_cursor, x_cursor + pill_w))
                        x_cursor += pill_w + 4

                        ico_name = "incognito" if t["private"] else "globe"
                        url_str = str(t.get("url") or "")
                        use_fav = (not t["private"]) and url_str.lower().startswith(("http://", "https://")) and self.favicon_cache.has_cached_file(url_str)
                        tab_img = self.favicon_cache.get_icon(url_str) if use_fav else (
                            get_accent_icon(ico_name, 13, glow=False) if is_act else get_icon(ico_name, 13, TEXT_SECONDARY)
                        )
                        lbl_icon = ctk.CTkLabel(pill, text="", image=tab_img, width=18)
                        lbl_icon.pack(side="left", padx=(6, 2))
                        dot_n = tk.Frame(pill, bg="#3B82F6", width=7, height=7, bd=0, highlightthickness=0)
                        if has_unread:
                            dot_n.pack(side="left", padx=(0, 3))

                        reserve_w = 24 + (22 if has_audio_btn else 0) + (24 if show_close else 6)
                        txt_space = max(20, pill_w - reserve_w)
                        max_chars = max(3, int(txt_space / 6.7))
                        raw_t = (t["title"] or "Nouvel onglet").strip()
                        short_t = (raw_t[: max_chars - 1] + "…") if len(raw_t) > max_chars else raw_t
                        lbl_t = ctk.CTkLabel(
                            pill, text=short_t,
                            text_color=TEXT_PRIMARY if is_act else TEXT_SECONDARY,
                            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold" if is_act else "normal"),
                            anchor="w",
                        )
                        lbl_t.pack(side="left", fill="x", expand=True, padx=(0, 2))

                        if has_audio_btn:
                            a_ico = "volume_x" if t["muted"] else "volume"
                            a_col = TEXT_SECONDARY if t["muted"] else ACCENT_LIGHT
                            ctk.CTkButton(
                                pill, text="", image=get_icon(a_ico, 12, a_col), width=20, height=22, fg_color="transparent",
                                hover_color=HOVER_BG,
                                command=lambda x=tid: self.toggle_mute_tab(x),
                            ).pack(side="left")

                        if show_close:
                            ctk.CTkButton(
                                pill, text="", image=get_icon("x", 11, TEXT_SECONDARY), width=20, height=22, fg_color="transparent",
                                hover_color="#2B1418",
                                command=lambda x=tid: self.close_tab(x),
                            ).pack(side="right", padx=(0, 3))

                        self._tab_widgets[tid] = {
                            "pill": pill,
                            "lbl_icon": lbl_icon,
                            "lbl_title": lbl_t,
                            "dot": dot_n,
                            "pinned": False,
                            "is_active": is_act,
                            "has_audio_btn": has_audio_btn,
                            "muted": bool(t["muted"]),
                            "max_chars": max_chars,
                            "last_img": tab_img,
                            "last_text": short_t,
                            "last_unread": has_unread,
                            "tip_text": raw_t,
                        }
                        for w in (pill, lbl_icon, lbl_t):
                            w.bind("<Button-2>", lambda _e, x=tid: self.close_tab(x))
                            w.bind("<Button-3>", lambda e, x=tid: self._show_tab_context_menu(e, x))
                        self._bind_tab_drag([pill, lbl_icon, lbl_t], tid)

            self._tab_strip_last_struct_sig = struct_sig
            try:
                self.tab_canvas.configure(scrollregion=(0, 0, max(x_cursor, 1), 34))
            except Exception:
                pass
        finally:
            self._rendering_tab_strip = False
            if self._render_tab_strip_pending:
                self._render_tab_strip_pending = False
                self._schedule_render_tab_strip(40)

    def _on_bookmarks_configure(self, event: Any = None) -> None:
        if self._destroyed or self._rendering_bookmarks:
            return
        try:
            new_w = int(getattr(event, "width", 0) or self.bookmarks_bar.winfo_width() or 0)
        except Exception:
            new_w = 0
        if new_w < 120:
            return
        if self._bm_last_width > 0 and abs(new_w - self._bm_last_width) <= 8:
            return
        if self._bm_resize_job is not None:
            try:
                self.after_cancel(self._bm_resize_job)
            except Exception:
                pass
        self._bm_resize_job = self.after(60, self._render_bookmarks_bar)

    def _show_bookmark_context_menu(self, event: Any, url: str, title: str) -> None:
        menu = Menu(self, tearoff=0)
        menu.add_command(
            label="Ouvrir dans un nouvel onglet",
            command=lambda u=url: self.new_tab(u, bypass_debounce=True),
        )

        def _rename() -> None:
            try:
                dlg = ctk.CTkInputDialog(title="Renommer le favori", text=f"Nouveau nom pour « {title} » :")
                new_name = dlg.get_input()
                if new_name and str(new_name).strip():
                    self.data_store.rename_bookmark(url, str(new_name).strip())
                    self._render_bookmarks_bar()
            except Exception:
                pass

        menu.add_command(label="Renommer", command=_rename)
        menu.add_separator()
        menu.add_command(
            label="Supprimer",
            command=lambda u=url: (self.data_store.remove_bookmark(u), self._render_bookmarks_bar(), self._sync_toolbar_to_active_tab()),
        )
        try:
            menu.tk_popup(event.x_root, event.y_root)
        except Exception:
            pass

    def _show_bookmarks_overflow_menu(self, widget: Any, overflow_items: list[dict[str, str]]) -> None:
        menu = Menu(self, tearoff=0)
        for item in overflow_items:
            u = item["url"]
            t = item["title"]
            menu.add_command(label=t, command=lambda target=u: self.navigate(target))
        try:
            menu.tk_popup(widget.winfo_rootx(), widget.winfo_rooty() + widget.winfo_height())
        except Exception:
            pass

    def _render_bookmarks_bar(self) -> None:
        if self._destroyed or self._rendering_bookmarks:
            return
        self._rendering_bookmarks = True
        self._bm_resize_job = None
        try:
            for child in self.bookmarks_bar.winfo_children():
                if child is getattr(self, "_bookmarks_divider", None):
                    continue
                child.destroy()
            self._bm_drop_indicator = None
            bms = self.data_store.get_bookmarks()
            try:
                bar_w = int(self.bookmarks_bar.winfo_width())
            except Exception:
                bar_w = 0
            if bar_w < 120:
                bar_w = max(500, int(self.winfo_width() or 1000) - 24)
            self._bm_last_width = bar_w
            reserve_overflow = 36
            used_w = 0
            visible: list[tuple[int, dict[str, str], int]] = []
            overflow: list[dict[str, str]] = []
            for idx, bm in enumerate(bms):
                u = sanitize_bookmark_url(str(bm.get("url") or ""))
                if not u:
                    continue
                t = INVISIBLE_URL_CHARS_RE.sub("", str(bm.get("title") or u)).strip()[:22] or u[:22]
                has_fav = self.favicon_cache.has_cached_file(u)
                est_w = max(54, min(176, int(len(t) * 7.2) + (38 if has_fav else 20)))
                if used_w + est_w + 4 <= max(100, bar_w - reserve_overflow):
                    visible.append((idx, {"url": u, "title": t}, est_w))
                    used_w += est_w + 4
                else:
                    overflow.append({"url": u, "title": t})

            bm_slots: list[tuple[int, int, int]] = []
            x_cur = 8
            for orig_idx, item, est_w in visible:
                u = item["url"]
                t = item["title"]
                bm_icon = self.favicon_cache.get_icon(u) if self.favicon_cache.has_cached_file(u) else None
                b = ctk.CTkButton(
                    self.bookmarks_bar, text=t, image=bm_icon, compound="left",
                    width=est_w, height=22, corner_radius=10,
                    fg_color=_BRAVE_BAR_BG, hover_color=_BRAVE_HOVER,
                    border_width=0, text_color=_BRAVE_BM_TEXT,
                    font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="normal"),
                    command=lambda: None,
                )
                b.pack(side="left", padx=(6 if x_cur == 8 else 0, 4), pady=2)
                animate_hover_color(b, _BRAVE_BAR_BG, _BRAVE_HOVER, duration_ms=130)
                bm_slots.append((orig_idx, x_cur, x_cur + est_w))
                x_cur += est_w + 4

                def _bind_bm(btn_w: Any, b_idx: int, target_u: str, target_t: str) -> None:
                    def _on_p(ev: Any) -> None:
                        self._bm_drag_state = {"idx": b_idx, "start_x": int(getattr(ev, "x_root", 0)), "dragging": False, "target_idx": b_idx}

                    def _on_m(ev: Any) -> None:
                        st = self._bm_drag_state
                        if not st or st.get("idx") != b_idx:
                            return
                        cx = int(getattr(ev, "x_root", 0))
                        if not st["dragging"] and abs(cx - st["start_x"]) > 6:
                            st["dragging"] = True
                        if not st["dragging"]:
                            return
                        lx = cx - self.bookmarks_bar.winfo_rootx()
                        best = b_idx
                        ind_x = 0
                        for s_idx, sx0, sx1 in bm_slots:
                            if lx >= (sx0 + sx1) // 2:
                                best = s_idx
                                ind_x = sx1 + 1
                            elif s_idx == bm_slots[0][0]:
                                best = s_idx
                                ind_x = max(0, sx0 - 2)
                                break
                            else:
                                ind_x = max(0, sx0 - 2)
                                break
                        st["target_idx"] = best
                        if self._bm_drop_indicator is None or not self._bm_drop_indicator.winfo_exists():
                            self._bm_drop_indicator = tk.Frame(self.bookmarks_bar, bg="#3B82F6", width=2, height=22, bd=0, highlightthickness=0)
                        self._bm_drop_indicator.place(x=ind_x, y=3, width=2, height=22)
                        self._bm_drop_indicator.lift()

                    def _on_r(_ev: Any) -> None:
                        st = self._bm_drag_state
                        self._bm_drag_state = None
                        if self._bm_drop_indicator is not None:
                            try:
                                self._bm_drop_indicator.place_forget()
                            except Exception:
                                pass
                        if not st or st.get("idx") != b_idx:
                            return
                        if st.get("dragging"):
                            if self.data_store.reorder_bookmark(b_idx, int(st.get("target_idx", b_idx))):
                                self._render_bookmarks_bar()
                        else:
                            self.navigate(target_u)

                    for sub in (btn_w, getattr(btn_w, "_canvas", None), getattr(btn_w, "_text_label", None)):
                        if sub is None:
                            continue
                        try:
                            sub.bind("<ButtonPress-1>", _on_p, add="+")
                            sub.bind("<B1-Motion>", _on_m, add="+")
                            sub.bind("<ButtonRelease-1>", _on_r, add="+")
                            sub.bind("<Button-3>", lambda e, uu=target_u, tt=target_t: self._show_bookmark_context_menu(e, uu, tt), add="+")
                        except Exception:
                            pass

                _bind_bm(b, orig_idx, u, t)

            if overflow:
                btn_more = ctk.CTkButton(
                    self.bookmarks_bar, text="»", width=26, height=22, corner_radius=10,
                    fg_color=_BRAVE_BAR_BG, hover_color=_BRAVE_HOVER, border_width=0,
                    text_color=_BRAVE_BM_TEXT,
                    font=ctk.CTkFont(size=12, weight="bold"),
                    command=lambda: None,
                )
                btn_more.pack(side="right", padx=(4, 6), pady=2)
                btn_more.configure(command=lambda w=btn_more, items=overflow: self._show_bookmarks_overflow_menu(w, items))
        finally:
            self._rendering_bookmarks = False

    def _on_url_click(self, _event: Any = None) -> None:
        inner = getattr(self.entry_url, "_entry", self.entry_url)
        was_focused = False
        try:
            was_focused = (self.focus_get() == inner)
        except Exception:
            was_focused = False
        self.after(1, lambda sel=(not was_focused): self._focus_url_bar(select_all=sel))

    def _focus_url_bar(self, select_all: bool = False) -> None:
        """Restitue explicitement le focus clavier Win32 hors de WebView2 vers entry_url."""
        if self._destroyed:
            return
        try:
            self.entry_url.configure(state="normal")
        except Exception:
            pass
        inner = getattr(self.entry_url, "_entry", self.entry_url)
        if sys.platform == "win32":
            try:
                user32 = ctypes.windll.user32
                kernel32 = ctypes.windll.kernel32
                GA_ROOT = 2
                inner_hwnd = int(inner.winfo_id())
                top_hwnd = int(user32.GetAncestor(inner_hwnd, GA_ROOT))
                cur_tid = int(kernel32.GetCurrentThreadId())
                fg_hwnd = int(user32.GetForegroundWindow() or 0)
                fg_tid = int(user32.GetWindowThreadProcessId(fg_hwnd, None)) if fg_hwnd else 0
                if fg_tid and fg_tid != cur_tid:
                    user32.AttachThreadInput(fg_tid, cur_tid, True)
                try:
                    if top_hwnd:
                        user32.SetForegroundWindow(top_hwnd)
                        user32.SetActiveWindow(top_hwnd)
                    user32.SetFocus(inner_hwnd)
                finally:
                    if fg_tid and fg_tid != cur_tid:
                        user32.AttachThreadInput(fg_tid, cur_tid, False)
            except Exception:
                pass
        try:
            inner.focus_force()
            if select_all:
                inner.select_range(0, tk.END)
                inner.icursor(tk.END)
        except Exception:
            pass

    def _submit_url_entry(self) -> str:
        """Soumet la barre d'adresse (URL directe ou recherche Google) même sur Nouvel onglet."""
        self._hide_suggestions()
        raw = self.entry_url.get()
        if (raw or "").strip():
            self.navigate(raw)
        return "break"

    def _sync_toolbar_to_active_tab(self) -> None:
        t = self._tabs.get(self._active_tab_id)
        if not t:
            return
        url = str(t["url"] or "")
        try:
            self.entry_url.configure(state="normal")
        except Exception:
            pass
        self.entry_url.delete(0, tk.END)
        if url and not url.startswith(("data:", "about:")):
            self.entry_url.insert(0, url)
        else:
            # Réactiver le placeholder proprement si la barre n'a pas le focus
            try:
                inner = getattr(self.entry_url, "_entry", None)
                if inner is None or self.focus_get() != inner:
                    self.entry_url._activate_placeholder()
            except Exception:
                pass
        # Indicateur sécurité HTTPS
        if url.lower().startswith("https://"):
            self.lbl_sec.configure(image=get_accent_icon("lock", 14, glow=False), text="")
        elif url.lower().startswith("http://"):
            self.lbl_sec.configure(image=get_accent_icon("alert", 14, glow=False), text="")
        else:
            self.lbl_sec.configure(image=get_icon("globe", 14, TEXT_SECONDARY), text="")
        # Étoile favori
        if self.data_store.is_bookmarked(url):
            self.btn_star.configure(image=get_accent_icon("star_filled", 15, glow=False), text="")
        else:
            self.btn_star.configure(image=get_icon("star", 15, TEXT_SECONDARY), text="")
        # Bouton épingle (désactivé sur onglet privé)
        if hasattr(self, "btn_pin"):
            if t.get("private"):
                self.btn_pin.configure(state="disabled", image=get_icon("pin", 14, TEXT_SECONDARY), fg_color="transparent")
            elif t.get("pinned"):
                self.btn_pin.configure(state="normal", image=get_accent_icon("pin", 14, glow=False), fg_color=ACCENT_SUBTLE)
            else:
                self.btn_pin.configure(state="normal", image=get_icon("pin", 14, TEXT_SECONDARY), fg_color="transparent")
        # Reload / Stop (jamais de texte, toujours icône vectorielle stable)
        self.btn_reload_stop.configure(image=get_icon("x" if t["loading"] else "refresh", 14, TEXT_PRIMARY), text="")
        # Zoom
        self.lbl_zoom.configure(text=f"{int(round(t['zoom'] * 100))}%")
        # Pastille HLS : emplacement fixe 96px toujours présent (aucun décalage d'URL)
        st = t.get("stream")
        if st:
            kind = str(st.get("kind") or "").upper()
            badge = "● Master HLS" if st.get("is_master") else f"● {kind or 'Vidéo'}"
            self.lbl_stream_badge.configure(text=badge, text_color=GREEN_LIGHT)
            self.hls_badge_slot.configure(fg_color=GREEN_SUBTLE, border_color="#1D5D48")
            self._start_hls_pulse()
        elif st is None and is_supported_video_page_url(url):
            self.lbl_stream_badge.configure(text="● Plateforme", text_color=CYAN)
            self.hls_badge_slot.configure(fg_color=ACCENT_SUBTLE, border_color="#254A8A")
            self._stop_hls_pulse()
        else:
            self.lbl_stream_badge.configure(text="")
            self.hls_badge_slot.configure(fg_color=CARD_TOP, border_color=CARD_TOP)
            self._stop_hls_pulse()
        self._refresh_adblock_ui()
        self._sync_floating_download_button()

    def _start_hls_pulse(self) -> None:
        if self._pulse_job is not None or self._destroyed:
            return

        def _tick() -> None:
            if self._destroyed:
                self._pulse_job = None
                return
            t = self._tabs.get(self._active_tab_id)
            if not t or not t.get("stream"):
                self._pulse_job = None
                return
            self._pulse_phase = not self._pulse_phase
            self.lbl_stream_badge.configure(text_color=GREEN_LIGHT if self._pulse_phase else GREEN)
            self.hls_badge_slot.configure(border_color=GREEN if self._pulse_phase else "#1D5D48")
            self._pulse_job = self.after(750, _tick)

        self._pulse_job = self.after(750, _tick)

    def _stop_hls_pulse(self) -> None:
        if self._pulse_job is not None:
            try:
                self.after_cancel(self._pulse_job)
            except Exception:
                pass
            self._pulse_job = None

    def _animate_refresh_spin(self) -> None:
        if self._spin_job is not None:
            try:
                self.after_cancel(self._spin_job)
            except Exception:
                pass
            self._spin_job = None
        step = {"deg": 0}

        def _spin() -> None:
            if self._destroyed:
                return
            t = self._tabs.get(self._active_tab_id)
            if t and t.get("loading"):
                self.btn_reload_stop.configure(image=get_icon("x", 14, TEXT_PRIMARY), text="")
                self._spin_job = None
                return
            step["deg"] += 72
            if step["deg"] <= 360:
                self.btn_reload_stop.configure(image=get_icon("refresh", 14, ACCENT_LIGHT, rotation_deg=step["deg"]), text="")
                self._spin_job = self.after(32, _spin)
            else:
                self.btn_reload_stop.configure(image=get_icon("refresh", 14, TEXT_PRIMARY), text="")
                self._spin_job = None

        self._spin_job = self.after(10, _spin)

    def _refresh_adblock_ui(self) -> None:
        t = self._tabs.get(self._active_tab_id)
        cnt = int(t.get("blocked") or 0) if t else 0
        url = str(t.get("url") or "") if t else ""
        if not self.adblocker.is_enabled():
            self.btn_adblock.configure(text="OFF", width=76, image=get_icon("shield_off", 14, TEXT_SECONDARY), fg_color=CARD_ALT, border_color=BORDER, text_color=TEXT_SECONDARY)
        elif self.adblocker.is_whitelisted(url):
            self.btn_adblock.configure(text="Pause", width=76, image=get_accent_icon("shield", 14, glow=False), fg_color=ORANGE_SUBTLE, border_color=ORANGE, text_color="#FDE68A")
        else:
            label = f"{cnt}" if cnt > 0 else "ON"
            self.btn_adblock.configure(text=label, width=76, image=get_accent_icon("shield", 14, glow=False), fg_color=GREEN_SUBTLE, border_color="#1D5D48", text_color=TEXT_PRIMARY)

    def _toggle_adblock(self) -> None:
        new_val = not self.adblocker.is_enabled()
        self.adblocker.set_enabled(new_val)
        self.data_store.set_adblock_enabled(new_val)
        self._refresh_adblock_ui()
        self._send_all({"cmd": "set_adblock", "enabled": new_val, "whitelist": self.adblocker.get_whitelist()})

    def _show_url_context_menu(self, event: Any) -> None:
        menu = Menu(self, tearoff=0)
        menu.add_command(
            label="Télécharger ce lien directement (NetDrop)",
            command=self._download_url_bar_directly,
        )
        try:
            menu.tk_popup(event.x_root, event.y_root)
        except Exception:
            pass

    def _download_url_bar_directly(self) -> None:
        raw = (self.entry_url.get() or "").strip()
        if not raw:
            t = self._tabs.get(self._active_tab_id) or {}
            raw = str(t.get("url") or "").strip()
        if not raw or not re.match(r"^https?://", raw, re.IGNORECASE):
            return
        if self._on_download_request is not None:
            fname = extract_download_filename(url=raw)
            self._on_download_request({
                "url": raw,
                "title": fname or raw,
                "suggested_filename": fname if is_downloadable_file_url(raw) else "",
                "page_url": raw,
                "http_headers": {},
                "source": "inapp_browser",
                "is_direct_download": is_downloadable_file_url(raw),
            })

    def _show_adblock_menu_from_click(self) -> None:
        try:
            x = int(self.btn_adblock.winfo_rootx())
            y = int(self.btn_adblock.winfo_rooty()) + int(self.btn_adblock.winfo_height()) + 2
        except Exception:
            x, y = 100, 100
        self._open_shield_menu_at(x, y)

    def _show_adblock_menu(self, event: Any) -> None:
        self._open_shield_menu_at(int(event.x_root), int(event.y_root))

    def _hide_shield_popup(self) -> None:
        win = self._shield_win
        self._shield_win = None
        if win is not None:
            try:
                if win.winfo_exists():
                    win.destroy()
            except Exception:
                pass

    def _hide_site_permissions_popup(self) -> None:
        win = self._site_perm_win
        self._site_perm_win = None
        if win is not None:
            try:
                if win.winfo_exists():
                    win.destroy()
            except Exception:
                pass

    def _toggle_site_permissions_popup(self) -> None:
        if self._site_perm_win is not None and self._site_perm_win.winfo_exists():
            self._hide_site_permissions_popup()
            return
        self._hide_suggestions()
        self._hide_shield_popup()
        self.hide_download_bubble()
        t = self._tabs.get(self._active_tab_id) or {}
        url = str(t.get("url") or "").strip()
        if not url.lower().startswith(("http://", "https://")):
            return
        try:
            parsed = urllib.parse.urlparse(url)
            origin = _normalize_origin(url)
            domain = parsed.hostname or parsed.netloc
        except Exception:
            return
        if not origin:
            return
        top = self.winfo_toplevel()
        win = tk.Toplevel(top)
        win.withdraw()
        win.overrideredirect(True)
        try:
            win.transient(top)
        except Exception:
            pass
        try:
            win.attributes("-topmost", True)
        except Exception:
            pass
        win.configure(bg=SURFACE, bd=0, highlightthickness=0)
        card = ctk.CTkFrame(win, fg_color=SURFACE, corner_radius=12, border_width=1, border_color=BORDER_LIGHT_TOP)
        card.pack(fill="both", expand=True)

        hdr = ctk.CTkFrame(card, fg_color="transparent")
        hdr.pack(fill="x", padx=12, pady=(10, 4))
        is_https = url.lower().startswith("https://")
        ctk.CTkLabel(
            hdr, text="Permissions du site",
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).pack(side="left")
        ctk.CTkButton(
            hdr, text="", image=get_icon("x", 12, TEXT_SECONDARY),
            width=22, height=22, corner_radius=6, fg_color="transparent", hover_color=HOVER_BG,
            command=self._hide_site_permissions_popup,
        ).pack(side="right")

        ctk.CTkLabel(
            card,
            text=f"{domain}  •  {'Connexion sécurisée (HTTPS)' if is_https else 'Non sécurisé (HTTP)'}",
            font=ctk.CTkFont(family=FONT_FAMILY, size=11),
            text_color=GREEN_LIGHT if is_https else ORANGE,
            anchor="w",
        ).pack(fill="x", padx=12, pady=(0, 8))

        def _set_perm(kind_key: str, decision: str) -> None:
            self.site_permissions.set(origin, kind_key, decision)
            self._send_all({"cmd": "reload_site_permissions", "origin": origin})
            self._hide_site_permissions_popup()

        for kind_key, label_fr in PERMISSION_KIND_LABELS_FR.items():
            cur = self.site_permissions.get(origin, kind_key)
            row = ctk.CTkFrame(card, fg_color=CARD_ALT, corner_radius=8, border_width=1, border_color=BORDER)
            row.pack(fill="x", padx=10, pady=3)
            ctk.CTkLabel(
                row, text=label_fr,
                font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
                text_color=TEXT_PRIMARY, anchor="w",
            ).pack(side="left", padx=(10, 6), pady=6)
            state_txt = "Autorisé" if cur == "allow" else ("Bloqué" if cur == "deny" else "Demander")
            next_val = "deny" if cur == "allow" else "allow"
            btn_perm = ctk.CTkButton(
                row, text=state_txt, width=78, height=24, corner_radius=7,
                fg_color=GREEN_SUBTLE if cur == "allow" else (RED_SUBTLE if cur == "deny" else CARD_TOP),
                hover_color=HOVER_BG, border_width=1,
                border_color=GREEN if cur == "allow" else (RED if cur == "deny" else BORDER),
                text_color=GREEN_LIGHT if cur == "allow" else (TEXT_PRIMARY if cur == "deny" else TEXT_SECONDARY),
                font=ctk.CTkFont(family=FONT_FAMILY, size=10, weight="bold"),
                command=lambda k=kind_key, v=next_val: _set_perm(k, v),
            )
            btn_perm.pack(side="right", padx=8, pady=5)

        try:
            px = max(8, int(self.lbl_sec.winfo_rootx()))
            py = max(8, int(self.lbl_sec.winfo_rooty()) + int(self.lbl_sec.winfo_height()) + 6)
            pw = 308
            ph = 68 + len(PERMISSION_KIND_LABELS_FR) * 42 + 12
            win.geometry(f"{pw}x{ph}+{px}+{py}")
            self._site_perm_win = win
            win.deiconify()
            win.lift()
            apply_windows11_dwm(win, border_hex=BORDER_LIGHT_TOP)
            fade_in_window(win, duration_ms=140)
        except Exception:
            self._hide_site_permissions_popup()

    def _open_shield_menu_at(self, x_root: int, y_root: int) -> None:
        if self._shield_win is not None and self._shield_win.winfo_exists():
            self._hide_shield_popup()
            return
        self._hide_suggestions()
        self._hide_site_permissions_popup()
        self.hide_download_bubble()
        t = self._tabs.get(self._active_tab_id)
        url = str(t.get("url") or "") if t else ""
        ads_cnt = int((t or {}).get("ads_blocked") or 0)
        trk_cnt = int((t or {}).get("trackers_blocked") or 0)
        thr_cnt = int((t or {}).get("threats_blocked") or 0)
        en = self.adblocker.is_enabled()
        mode_lbl = "uBlock Origin Lite (actif)" if self._ubol_loaded else f"Bouclier NetDrop ({self.adblocker.domain_count} domaines)"

        top = self.winfo_toplevel()
        win = tk.Toplevel(top)
        win.withdraw()
        win.overrideredirect(True)
        try:
            win.transient(top)
        except Exception:
            pass
        try:
            win.attributes("-topmost", True)
        except Exception:
            pass
        win.configure(bg=SURFACE, bd=0, highlightthickness=0)
        card = ctk.CTkFrame(win, fg_color=SURFACE, corner_radius=12, border_width=1, border_color=BORDER_LIGHT_TOP)
        card.pack(fill="both", expand=True)

        hdr = ctk.CTkFrame(card, fg_color="transparent")
        hdr.pack(fill="x", padx=12, pady=(10, 4))
        ctk.CTkLabel(
            hdr, text="Bouclier NetDrop",
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).pack(side="left")
        ctk.CTkButton(
            hdr, text="", image=get_icon("x", 12, TEXT_SECONDARY),
            width=22, height=22, corner_radius=6, fg_color="transparent", hover_color=HOVER_BG,
            command=self._hide_shield_popup,
        ).pack(side="right")

        ctk.CTkLabel(
            card, text=mode_lbl,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11),
            text_color=GREEN_LIGHT if en else TEXT_SECONDARY, anchor="w",
        ).pack(fill="x", padx=12, pady=(0, 8))

        stats = ctk.CTkFrame(card, fg_color=CARD_ALT, corner_radius=9, border_width=1, border_color=BORDER)
        stats.pack(fill="x", padx=10, pady=(0, 8))
        for col_i, (lbl_s, val_s, col_s) in enumerate((
            ("Pubs", ads_cnt, ACCENT_LIGHT),
            ("Traqueurs", trk_cnt, ORANGE),
            ("Menaces", thr_cnt, RED),
        )):
            stats.grid_columnconfigure(col_i, weight=1)
            box = ctk.CTkFrame(stats, fg_color="transparent")
            box.grid(row=0, column=col_i, pady=8)
            ctk.CTkLabel(box, text=str(val_s), font=ctk.CTkFont(family=FONT_FAMILY, size=16, weight="bold"), text_color=col_s).pack()
            ctk.CTkLabel(box, text=lbl_s, font=ctk.CTkFont(family=FONT_FAMILY, size=10), text_color=TEXT_SECONDARY).pack()

        btn_toggle = ctk.CTkButton(
            card, text="Désactiver le bouclier" if en else "Activer le bouclier",
            height=30, corner_radius=8,
            fg_color=ACCENT if not en else CARD_ALT,
            hover_color=ACCENT_HOVER if not en else HOVER_BG,
            border_width=1, border_color=BORDER_HOVER if en else ACCENT,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            command=lambda: (self._hide_shield_popup(), self._toggle_adblock()),
        )
        btn_toggle.pack(fill="x", padx=10, pady=3)
        rows_h = 152

        if url.startswith(("http://", "https://")):
            wl = self.adblocker.is_whitelisted(url)
            ctk.CTkButton(
                card,
                text="Retirer ce site de la liste blanche" if wl else "Autoriser les pubs sur ce site",
                height=28, corner_radius=8,
                fg_color="transparent", hover_color=HOVER_BG, border_width=1, border_color=BORDER,
                font=ctk.CTkFont(family=FONT_FAMILY, size=11),
                command=lambda u=url: (self._hide_shield_popup(), self._toggle_whitelist(u)),
            ).pack(fill="x", padx=10, pady=3)
            rows_h += 34

        if self._ubol_loaded and self._ubol_id:
            ctk.CTkButton(
                card, text="Réglages uBlock Origin Lite",
                height=28, corner_radius=8,
                fg_color="transparent", hover_color=HOVER_BG, border_width=1, border_color=BORDER,
                font=ctk.CTkFont(family=FONT_FAMILY, size=11),
                command=lambda: (self._hide_shield_popup(), self._send_to_proc(self._proc, {"cmd": "open_ubol_settings"})),
            ).pack(fill="x", padx=10, pady=3)
            rows_h += 34

        ctk.CTkButton(
            card, text="Mettre à jour les filtres",
            height=28, corner_radius=8,
            fg_color="transparent", hover_color=HOVER_BG, border_width=1, border_color=BORDER,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11),
            command=lambda: (self._hide_shield_popup(), self._send_to_proc(self._proc, {"cmd": "update_ubol_and_filters"})),
        ).pack(fill="x", padx=10, pady=(3, 10))
        rows_h += 42

        try:
            sw = 290
            scr_w = int(top.winfo_screenwidth() or 1280)
            px = max(8, min(scr_w - sw - 8, int(x_root) - sw + 76))
            py = max(8, int(y_root))
            win.geometry(f"{sw}x{rows_h}+{px}+{py}")
            self._shield_win = win
            win.deiconify()
            win.lift()
            apply_windows11_dwm(win, border_hex=BORDER_LIGHT_TOP)
            fade_in_window(win, duration_ms=140)
        except Exception:
            self._hide_shield_popup()

    def _toggle_whitelist(self, url: str) -> None:
        self.adblocker.toggle_whitelist(url)
        self.data_store.set_whitelist(self.adblocker.get_whitelist())
        self._refresh_adblock_ui()
        self._send_all({"cmd": "set_adblock", "enabled": self.adblocker.is_enabled(), "whitelist": self.adblocker.get_whitelist()})

    def _toggle_bookmark(self) -> None:
        t = self._tabs.get(self._active_tab_id)
        if not t or not str(t.get("url") or "").startswith(("http://", "https://")):
            return
        self.data_store.toggle_bookmark(t["url"], t.get("title") or "")
        self._render_bookmarks_bar()
        self._sync_toolbar_to_active_tab()

    def _on_url_escape(self, _event: Any = None) -> str:
        self._hide_suggestions()
        return "break"

    def _on_host_unmap(self, _event: Any = None) -> None:
        if not self._dl_bubble_dragging:
            self.hide_download_bubble()
        self._hide_site_permissions_popup()
        self._hide_shield_popup()
        self._hide_floating_download_button()

    def _on_host_map(self, _event: Any = None) -> None:
        if not self._destroyed:
            self.after(60, self._sync_floating_download_button)

    def _hide_floating_download_button(self) -> None:
        if self._float_dl_win is not None:
            try:
                if self._float_dl_win.winfo_exists():
                    self._float_dl_win.withdraw()
            except Exception:
                pass

    def _destroy_floating_download_button(self) -> None:
        if self._float_dl_win is not None:
            try:
                if self._float_dl_win.winfo_exists():
                    self._float_dl_win.destroy()
            except Exception:
                pass
        self._float_dl_win = None
        self._float_dl_btn = None

    def _dismiss_floating_download_button(self) -> None:
        t = self._tabs.get(self._active_tab_id)
        if t is not None:
            t["float_dismissed_url"] = str(t.get("url") or "")
        self._hide_floating_download_button()

    def _reposition_floating_download_button(self) -> bool:
        win = self._float_dl_win
        if win is None or not win.winfo_exists():
            return False
        try:
            if not bool(self.host_frame.winfo_ismapped()) or not bool(self.host_frame.winfo_viewable()):
                win.withdraw()
                return False
            hx = int(self.host_frame.winfo_rootx())
            hy = int(self.host_frame.winfo_rooty())
            hw = int(self.host_frame.winfo_width())
            hh = int(self.host_frame.winfo_height())
            if hw < 160 or hh < 80:
                win.withdraw()
                return False
            top = self.winfo_toplevel()
            top_x = int(top.winfo_rootx())
            sidebar_w = getattr(top, "sidebar", None)
            if sidebar_w is not None and bool(sidebar_w.winfo_ismapped()):
                sidebar_right = int(sidebar_w.winfo_rootx()) + int(sidebar_w.winfo_width())
            else:
                self_x = int(self.winfo_rootx())
                sidebar_right = self_x if self_x > top_x else top_x
            toolbar_bottom = hy
            for tb_attr in ("nav_bar", "bookmarks_bar"):
                tb = getattr(self, tb_attr, None)
                if tb is not None and bool(tb.winfo_ismapped()):
                    tb_bot = int(tb.winfo_rooty()) + int(tb.winfo_height())
                    if tb_bot > toolbar_bottom:
                        toolbar_bottom = tb_bot
            bw, bh = 160, 32
            x = max(hx + 8, hx + hw - bw - 18)
            y = max(hy + 8, hy + 68)
            if not is_valid_floating_overlay_rect(
                x, y, bw, bh,
                host_x=hx, host_y=hy, host_w=hw, host_h=hh,
                sidebar_right=sidebar_right,
                toolbar_bottom=toolbar_bottom,
            ):
                win.withdraw()
                return False
            win.geometry(f"{bw}x{bh}+{x}+{y}")
            return True
        except Exception:
            try:
                win.withdraw()
            except Exception:
                pass
            return False

    def _on_floating_download_clicked(self) -> None:
        t = self._tabs.get(self._active_tab_id) or {}
        url = str(t.get("url") or self._float_dl_url or "").strip()
        if not url:
            return
        if is_supported_video_page_url(url) and self._on_download_request is not None:
            title = _clean_page_title(str(t.get("title") or ""))
            self._on_download_request({
                "url": url,
                "master_url": "",
                "media_url": "",
                "title": title,
                "referer": url,
                "user_agent": "",
                "page_url": url,
                "http_headers": {"Referer": url},
                "source": "inapp_browser",
            })
            return
        payload = self._build_fallback_download_payload()
        if payload and payload.get("url") and self._on_download_request is not None:
            self._on_download_request(payload)

    def _sync_floating_download_button(self) -> None:
        # Bouton désormais ancré en DOM à l'intérieur du lecteur vidéo (aucune fenêtre Tkinter flottante bleue)
        self._destroy_floating_download_button()

    def _on_host_focus_in(self, _event: Any = None) -> None:
        if not self._destroyed:
            self.after(60, self._sync_floating_download_button)

    def _on_host_focus_out(self, _event: Any = None) -> None:
        def _check_focus() -> None:
            if self._destroyed:
                return
            if not self._is_host_window_foreground():
                self._hide_floating_download_button()
            if self._dl_bubble_dragging or self._dl_bubble_win is None or not self._dl_bubble_win.winfo_exists():
                return
            try:
                focused = self.winfo_toplevel().focus_displayof()
                if focused is None:
                    self.hide_download_bubble()
                    return
                cur = focused
                while cur is not None:
                    if cur is self._dl_bubble_win or cur is self.winfo_toplevel():
                        return
                    cur = getattr(cur, "master", None)
                self.hide_download_bubble()
            except Exception:
                pass
        try:
            self.after(120, _check_focus)
        except Exception:
            pass

    def _on_global_click(self, event: Any) -> None:
        widget = getattr(event, "widget", None)
        if self._site_perm_win is not None and self._site_perm_win.winfo_exists():
            keep_perm = False
            cur_p = widget
            allowed_p = {self._site_perm_win, self.lbl_sec, getattr(self.lbl_sec, "_image_label", None)}
            while cur_p is not None:
                if cur_p in allowed_p:
                    keep_perm = True
                    break
                cur_p = getattr(cur_p, "master", None)
            if not keep_perm:
                self._hide_site_permissions_popup()
        if self._shield_win is not None and self._shield_win.winfo_exists():
            keep_sh = False
            cur_s = widget
            allowed_s = {self._shield_win, self.btn_adblock}
            for attr in ("_canvas", "_text_label", "_image_label"):
                sub = getattr(self.btn_adblock, attr, None)
                if sub is not None:
                    allowed_s.add(sub)
            while cur_s is not None:
                if cur_s in allowed_s:
                    keep_sh = True
                    break
                cur_s = getattr(cur_s, "master", None)
            if not keep_sh:
                self._hide_shield_popup()
        # Fermer la bulle de téléchargement sur clic extérieur
        if self._dl_bubble_win is not None and self._dl_bubble_win.winfo_exists():
            keep_bubble = False
            cur_b = widget
            allowed_b = {self._dl_bubble_win, self.btn_downloads_shortcut}
            for attr in ("_canvas", "_text_label", "_image_label"):
                sub = getattr(self.btn_downloads_shortcut, attr, None)
                if sub is not None:
                    allowed_b.add(sub)
            while cur_b is not None:
                if cur_b in allowed_b:
                    keep_bubble = True
                    break
                cur_b = getattr(cur_b, "master", None)
            if not keep_bubble and not self._dl_bubble_dragging:
                self.hide_download_bubble()
        if self._suggest_win is None or not self._suggest_win.winfo_exists():
            return
        if widget is None:
            self._hide_suggestions()
            return
        cur = widget
        allowed = {self.entry_url, self._suggest_win}
        if hasattr(self.entry_url, "_entry"):
            allowed.add(self.entry_url._entry)
        while cur is not None:
            if cur in allowed:
                return
            cur = getattr(cur, "master", None)
        self._hide_suggestions()

    def _on_url_keyrelease(self, event: Any) -> None:
        if event.keysym == "Escape":
            self._hide_suggestions()
            return
        if event.keysym in ("Return", "Tab", "Up", "Down"):
            return
        act_t = self._tabs.get(self._active_tab_id)
        if act_t and act_t.get("private"):
            self._hide_suggestions()
            return
        q = self.entry_url.get().strip()
        if len(q) < 2:
            self._hide_suggestions()
            return
        items = self.data_store.suggest(q, limit=6)
        if not items:
            self._hide_suggestions()
            return
        if self._suggest_win is None or not self._suggest_win.winfo_exists():
            self._suggest_win = tk.Toplevel(self)
            self._suggest_win.withdraw()
            self._suggest_win.overrideredirect(True)
            self._suggest_win.configure(bg=SURFACE, bd=0, highlightthickness=0)
        for c in self._suggest_win.winfo_children():
            c.destroy()
        for it in items:
            btn = ctk.CTkButton(
                self._suggest_win, text=f"{it['title'][:28]}  —  {it['url'][:44]}",
                height=28, anchor="w", fg_color="transparent", hover_color=CARD_ALT,
                font=ctk.CTkFont(size=11),
                command=lambda u=it["url"]: (self._hide_suggestions(), self.navigate(u)),
            )
            btn.pack(fill="x", padx=3, pady=1)
        try:
            ew = int(self.entry_url.winfo_width() or 0)
            if bool(self.entry_url.winfo_viewable()) and ew >= 100:
                x = int(self.entry_url.winfo_rootx())
                y = int(self.entry_url.winfo_rooty()) + int(self.entry_url.winfo_height()) + 2
                w = max(260, ew)
                self._suggest_win.geometry(f"{w}x{len(items)*30+6}+{x}+{y}")
                self._suggest_win.deiconify()
                self._suggest_win.lift()
            else:
                self._suggest_win.withdraw()
        except Exception:
            try:
                self._suggest_win.withdraw()
            except Exception:
                pass

    def _hide_suggestions(self) -> None:
        if self._suggest_win is not None and self._suggest_win.winfo_exists():
            try:
                self._suggest_win.destroy()
            except Exception:
                pass
        self._suggest_win = None

    def _start_progress_anim(self) -> None:
        self._stop_progress_anim()
        val = {"v": 0.15}

        def _tick() -> None:
            if self._destroyed:
                return
            t = self._tabs.get(self._active_tab_id)
            if not t or not t.get("loading"):
                self.loading_bar.set(0.0)
                return
            val["v"] = min(0.9, val["v"] + 0.08 * (1.0 - val["v"]))
            self.loading_bar.set(val["v"])
            self._progress_anim_job = self.after(120, _tick)

        self.loading_bar.set(0.15)
        self._progress_anim_job = self.after(120, _tick)

    def _stop_progress_anim(self) -> None:
        if self._progress_anim_job:
            try:
                self.after_cancel(self._progress_anim_job)
            except Exception:
                pass
            self._progress_anim_job = None
        self.loading_bar.set(0.0)

    def _on_reload_or_stop(self) -> None:
        t = self._tabs.get(self._active_tab_id)
        if t and t.get("loading"):
            self._send_active({"cmd": "stop"})
        else:
            self._animate_refresh_spin()
            self._send_active({"cmd": "reload"})

    def _show_reload_context_menu(self, event: Any) -> None:
        menu = Menu(self, tearoff=0)
        tid = self._active_tab_id
        menu.add_command(label="Recharger (F5)", command=lambda x=tid: (self._animate_refresh_spin(), self._send_to_tab(x, {"cmd": "reload"})))
        menu.add_command(label="Recharger sans cache (Ctrl+F5)", command=lambda x=tid: self.hard_reload_tab(x))
        menu.add_separator()
        menu.add_command(label="Vider le cache de ce site et recharger", command=lambda x=tid: self.clear_site_cache_and_reload(x))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        except Exception:
            pass

    def hard_reload_tab(self, tab_id: str) -> None:
        t = self._tabs.get(tab_id)
        if not t:
            return
        t["repair_needed"] = False
        self._sync_repair_banner_for_active_tab()
        self._animate_refresh_spin()
        self._send_to_tab(tab_id, {"cmd": "hard_reload"})

    def clear_site_cache_and_reload(self, tab_id: str) -> None:
        t = self._tabs.get(tab_id)
        if not t:
            return
        t["repair_needed"] = False
        t["repair_reason"] = ""
        self._sync_repair_banner_for_active_tab()
        self._animate_refresh_spin()
        self._send_to_tab(tab_id, {"cmd": "clear_site_cache_and_reload"})

    def _dismiss_page_repair_banner(self) -> None:
        t = self._tabs.get(self._active_tab_id)
        if t:
            t["repair_needed"] = False
            t["repair_reason"] = ""
        self._sync_repair_banner_for_active_tab()

    def _sync_repair_banner_for_active_tab(self) -> None:
        t = self._tabs.get(self._active_tab_id)
        need = bool(t and t.get("repair_needed"))
        if need and self._link_refresh_session is None:
            try:
                self.find_bar.grid_forget()
            except Exception:
                pass
            self.lbl_repair_banner.configure(text="Chargement bloqué — Réparer cette page")
            self.page_repair_banner.grid(row=3, column=0, sticky="ew", padx=4, pady=(2, 2))
        else:
            try:
                self.page_repair_banner.grid_forget()
            except Exception:
                pass

    def _adjust_zoom(self, delta: float, reset: bool = False) -> None:
        t = self._tabs.get(self._active_tab_id)
        if not t:
            return
        z = 1.0 if reset else max(0.5, min(2.5, round(t["zoom"] + delta, 2)))
        t["zoom"] = z
        self.lbl_zoom.configure(text=f"{int(round(z * 100))}%")
        self._send_active({"cmd": "set_zoom", "zoom": z})

    def toggle_mute_tab(self, tab_id: str) -> None:
        t = self._tabs.get(tab_id)
        if not t:
            return
        new_muted = not bool(t["muted"])
        t["muted"] = new_muted
        self._render_tab_strip()
        self._send_to_tab(tab_id, {"cmd": "set_mute", "muted": new_muted})

    def show_find_bar(self) -> None:
        self.find_bar.grid(row=3, column=0, sticky="w", padx=8, pady=(0, 3))
        self.entry_find.focus_set()

    def hide_find_bar(self) -> None:
        self.find_bar.grid_forget()

    def start_link_refresh_capture(
        self,
        download_id: str,
        filename: str,
        referer_url: str,
        on_captured: Callable[[str, dict[str, Any]], None],
        on_manual: Optional[Callable[[str], None]] = None,
        on_cancel: Optional[Callable[[str], None]] = None,
    ) -> None:
        self._link_refresh_session = {
            "download_id": download_id,
            "filename": filename,
            "referer_url": referer_url,
            "on_captured": on_captured,
            "on_manual": on_manual,
            "on_cancel": on_cancel,
        }
        self.lbl_refresh_banner.configure(
            text=f"En attente du nouveau lien pour {filename}… Cliquez sur Télécharger sur la page."
        )
        try:
            self.find_bar.grid_forget()
        except Exception:
            pass
        self.refresh_link_banner.grid(row=3, column=0, sticky="ew", padx=4, pady=(2, 2))
        if referer_url and referer_url.lower().startswith(("http://", "https://")):
            self.new_tab(referer_url, private=False, bypass_debounce=True)

    def _on_refresh_banner_manual(self) -> None:
        session = self._link_refresh_session
        if session is not None and session.get("on_manual") is not None:
            session["on_manual"](session["download_id"])

    def cancel_link_refresh_capture(self) -> None:
        session = self._link_refresh_session
        self._link_refresh_session = None
        try:
            self.refresh_link_banner.grid_forget()
        except Exception:
            pass
        if session is not None and session.get("on_cancel") is not None:
            session["on_cancel"](session["download_id"])

    def _run_find(self, backwards: bool = False) -> None:
        q = self.entry_find.get()
        if q:
            self._send_active({"cmd": "find_in_page", "query": q, "backwards": backwards})

    def toggle_fullscreen(self) -> None:
        self._fullscreen = not self._fullscreen
        try:
            self.winfo_toplevel().attributes("-fullscreen", self._fullscreen)
        except Exception:
            pass

    def _open_history_dialog(self) -> None:
        dlg = ctk.CTkToplevel(self)
        dlg.title("Historique de navigation — NetDrop")
        dlg.geometry("560x420")
        dlg.configure(fg_color=BG_DARK)
        self.track_modal(dlg)
        top = ctk.CTkFrame(dlg, fg_color="transparent")
        top.pack(fill="x", padx=12, pady=10)
        ctk.CTkLabel(top, text="Historique récent", font=ctk.CTkFont(size=15, weight="bold")).pack(side="left")
        ctk.CTkButton(top, text="Effacer tout", width=100, fg_color=RED, hover_color="#dc2626", command=lambda: (self.data_store.clear_history(), dlg.destroy())).pack(side="right")
        scroll = style_scrollable_frame(ctk.CTkScrollableFrame(dlg, fg_color=SURFACE))
        scroll.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        items = self.data_store.get_history(100)
        if not items:
            ctk.CTkLabel(scroll, text="Aucun historique enregistré.", text_color=TEXT_SECONDARY).pack(pady=24)
            return
        for it in items:
            u = str(it.get("url") or "")
            t = str(it.get("title") or u)
            ctk.CTkButton(
                scroll, text=f"{t[:42]}  —  {u[:48]}", anchor="w",
                fg_color=CARD_BG, hover_color=CARD_ALT,
                command=lambda target=u: (self.navigate(target), dlg.destroy()),
            ).pack(fill="x", padx=4, pady=2)

    @staticmethod
    def _format_dl_size(num_bytes: int) -> str:
        val = float(max(0, int(num_bytes or 0)))
        if val <= 0:
            return "—"
        for unit in ("o", "Ko", "Mo", "Go"):
            if val < 1024.0 or unit == "Go":
                return f"{val:.0f} {unit}" if unit == "o" else f"{val:.1f} {unit}"
            val /= 1024.0
        return f"{val:.1f} Go"

    def _is_host_window_foreground(self) -> bool:
        try:
            top = self.winfo_toplevel()
            if top.state() == "iconic" or not top.winfo_viewable():
                return False
            if sys.platform == "win32":
                fg = int(ctypes.windll.user32.GetForegroundWindow() or 0)
                if fg:
                    top_hwnd = int(top.winfo_id())
                    GA_ROOT = 2
                    root_hwnd = int(ctypes.windll.user32.GetAncestor(top_hwnd, GA_ROOT) or top_hwnd)
                    return fg == root_hwnd or fg == top_hwnd
            return True
        except Exception:
            return False

    def _refresh_downloads_shortcut_ui(self) -> None:
        if not hasattr(self, "btn_downloads_shortcut"):
            return
        try:
            if self._active_dl_count > 0:
                self.btn_downloads_shortcut.configure(
                    text=f" {self._active_dl_count}",
                    width=58,
                    image=get_accent_icon("download", 14, glow=False),
                    fg_color=ACCENT_SUBTLE,
                    border_width=1,
                    border_color=ACCENT_LIGHT,
                    text_color="#BFDBFE",
                )
            elif self._unread_completed_count > 0:
                badge_txt = f" {self._unread_completed_count}" if self._unread_completed_count <= 9 else " 9+"
                self.btn_downloads_shortcut.configure(
                    text=badge_txt,
                    width=58,
                    image=get_icon("download", 14, GREEN_LIGHT),
                    fg_color=GREEN_SUBTLE,
                    border_width=1,
                    border_color=GREEN,
                    text_color=GREEN_LIGHT,
                )
            else:
                self.btn_downloads_shortcut.configure(
                    text="",
                    width=58,
                    image=get_accent_icon("download", 14, glow=False),
                    fg_color="transparent",
                    border_width=0,
                    border_color=BORDER,
                    text_color=TEXT_PRIMARY,
                )
        except Exception:
            pass

    def update_active_downloads_count(self, count: int) -> None:
        self._active_dl_count = max(0, int(count or 0))
        self._refresh_downloads_shortcut_ui()

    def _bubble_state_signature(self) -> tuple[Any, ...]:
        sig = []
        for it in self._recent_downloads:
            sp = str(it.get("saved_path") or "")
            exists = (os.path.exists(sp) if it.get("status") == "completed" and sp else False)
            sig.append((
                it.get("download_id"),
                it.get("status"),
                bool(it.get("is_paused")),
                round(float(it.get("progress") or 0.0), 3),
                int(it.get("downloaded_bytes") or 0),
                int(it.get("total_bytes") or 0),
                it.get("title"),
                it.get("security_status", ""),
                exists,
            ))
        return tuple(sig)

    def update_download_security_status(self, download_id: str, security_status: str) -> None:
        """Met à jour le badge de sécurité (scanning / clean / threat) d'un téléchargement dans la bulle."""
        if self._destroyed or not download_id:
            return
        for it in self._recent_downloads:
            if it.get("download_id") == download_id:
                it["security_status"] = str(security_status or "").strip().lower()
                break
        if self._dl_bubble_win is not None and self._dl_bubble_win.winfo_exists():
            self._render_download_bubble_items()
            self.reposition_download_bubble()

    def _delete_threat_file(self, download_id: str, path: str) -> None:
        import shutil
        try:
            if path and os.path.exists(path):
                if os.path.isdir(path):
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    os.remove(path)
        except Exception:
            pass
        self.dismiss_recent_download(download_id)

    def dismiss_recent_download(self, download_id: str) -> None:
        before = len(self._recent_downloads)
        self._recent_downloads = [it for it in self._recent_downloads if it.get("download_id") != download_id]
        if len(self._recent_downloads) != before:
            self._dl_bubble_sig = None
            self._active_dl_count = sum(1 for it in self._recent_downloads if it.get("status") == "downloading" and not it.get("is_paused"))
            self._refresh_downloads_shortcut_ui()
            if self._dl_bubble_win is not None and self._dl_bubble_win.winfo_exists():
                self._render_download_bubble_items()
                self.reposition_download_bubble()

    def record_download_event(self, event: dict[str, Any]) -> None:
        if self._destroyed or not isinstance(event, dict):
            return
        did = str(event.get("download_id") or "").strip()
        if not did:
            return
        raw_status = str(event.get("status") or "").strip().lower()
        existing = next((it for it in self._recent_downloads if it["download_id"] == did), None)
        prev_status = existing["status"] if existing else ""
        if raw_status:
            norm_status = normalize_bubble_status(raw_status)
            is_paused = (raw_status == "paused")
        elif prev_status in ("error", "cancelled", "completed"):
            # Ne jamais écraser un statut terminal/erreur par un événement sans champ status
            norm_status = prev_status
            is_paused = False
        else:
            norm_status = "downloading"
            is_paused = bool(existing.get("is_paused")) if existing else False
        rec = {
            "download_id": did,
            "title": str(event.get("title") or (existing["title"] if existing else "Fichier")),
            "saved_path": str(event.get("saved_path") or (existing["saved_path"] if existing else "")),
            "url": str(event.get("url") or (existing.get("url", "") if existing else "")),
            "mode": str(event.get("mode") or (existing.get("mode", "") if existing else "")),
            "total_bytes": int(event.get("total_bytes") or (existing["total_bytes"] if existing else 0)),
            "downloaded_bytes": int(event.get("downloaded_bytes") or (existing["downloaded_bytes"] if existing else 0)),
            "progress": float(event.get("progress") if event.get("progress") is not None else (existing["progress"] if existing else 0.0)),
            "status": norm_status,
            "is_paused": is_paused,
            "error": str(event.get("error") or (existing.get("error", "") if existing else "")),
        }
        if existing is not None:
            self._recent_downloads.remove(existing)
        self._recent_downloads.insert(0, rec)
        if len(self._recent_downloads) > 15:
            del self._recent_downloads[15:]

        active_n = sum(
            1 for it in self._recent_downloads
            if it["status"] == "downloading" and not it.get("is_paused")
        )
        self._active_dl_count = active_n
        just_completed = (rec["status"] == "completed" and prev_status != "completed")
        if just_completed:
            self._unread_completed_count += 1
        self._refresh_downloads_shortcut_ui()

        if just_completed:
            if self._effective_visible() and self._is_host_window_foreground():
                self.show_download_bubble(auto_close_ms=6000)
            elif self._on_background_notify is not None:
                try:
                    sz_str = self._format_dl_size(rec["total_bytes"] or rec["downloaded_bytes"])
                    self._on_background_notify(
                        "NetDrop — Téléchargement terminé",
                        f"{rec['title']} ({sz_str}) est prêt.",
                    )
                except Exception:
                    pass
        elif self._dl_bubble_win is not None and self._dl_bubble_win.winfo_exists():
            new_sig = self._bubble_state_signature()
            if new_sig != self._dl_bubble_sig:
                self._render_download_bubble_items()
                self.reposition_download_bubble()

    def _open_file_action(self, path: str) -> None:
        if not path or not os.path.exists(path):
            return
        if os.path.isdir(path):
            self._open_folder_action(path)
            return
        if self._on_open_file is not None:
            self._on_open_file(path)
        elif sys.platform == "win32":
            try:
                os.startfile(path)  # type: ignore[attr-defined]
            except Exception:
                pass

    def _open_folder_action(self, path: str) -> None:
        if not path or not os.path.exists(path):
            return
        if self._on_open_folder is not None:
            self._on_open_folder(path)
        elif sys.platform == "win32":
            try:
                if os.path.isdir(path):
                    os.startfile(path)  # type: ignore[attr-defined]
                else:
                    subprocess.Popen(["explorer", f"/select,{os.path.normpath(path)}"])
            except Exception:
                pass

    def _cancel_bubble_hide_timer(self) -> None:
        if self._dl_bubble_hide_job is not None:
            try:
                self.after_cancel(self._dl_bubble_hide_job)
            except Exception:
                pass
            self._dl_bubble_hide_job = None

    def _schedule_bubble_hide(self, delay_ms: int) -> None:
        self._cancel_bubble_hide_timer()
        if self._destroyed or self._dl_bubble_hovering or self._dl_bubble_dragging:
            return
        try:
            self._dl_bubble_hide_job = self.after(int(delay_ms), self.hide_download_bubble)
        except Exception:
            self._dl_bubble_hide_job = None

    def toggle_download_bubble(self) -> None:
        if self._dl_bubble_win is not None and self._dl_bubble_win.winfo_exists():
            self.hide_download_bubble()
        else:
            self._unread_completed_count = 0
            self._refresh_downloads_shortcut_ui()
            self.show_download_bubble(auto_close_ms=None)

    def reposition_download_bubble(self) -> None:
        win = self._dl_bubble_win
        if win is None or not win.winfo_exists() or self._destroyed:
            return
        try:
            top = self.winfo_toplevel()
            bubble_w = 376
            bubble_h = compute_bubble_height(len(self._recent_downloads))
            btn_right = self.btn_downloads_shortcut.winfo_rootx() + self.btn_downloads_shortcut.winfo_width()
            btn_y = self.btn_downloads_shortcut.winfo_rooty() + self.btn_downloads_shortcut.winfo_height() + 6
            win_left = int(top.winfo_rootx())
            win_w = int(top.winfo_width() or top.winfo_screenwidth())
            min_x = win_left + 8
            max_x = max(min_x, win_left + win_w - bubble_w - 8)
            scr_h = int(top.winfo_screenheight())
            pos_x = max(min_x, min(max_x, btn_right - bubble_w))
            pos_y = max(8, min(scr_h - bubble_h - 12, btn_y))
            win.geometry(f"{bubble_w}x{bubble_h}+{pos_x}+{pos_y}")
        except Exception:
            pass

    def show_download_bubble(self, auto_close_ms: Optional[int] = None) -> None:
        if self._destroyed:
            return
        self._hide_suggestions()
        self._cancel_bubble_hide_timer()
        top = self.winfo_toplevel()
        if self._dl_bubble_win is None or not self._dl_bubble_win.winfo_exists():
            win = tk.Toplevel(top)
            win.withdraw()
            win.overrideredirect(True)
            try:
                win.transient(top)
            except Exception:
                pass
            try:
                win.attributes("-topmost", True)
            except Exception:
                pass
            win.configure(bg=SURFACE, bd=0, highlightthickness=0)
            win.bind("<Enter>", lambda _e: self._on_bubble_hover(True), add="+")
            win.bind("<Leave>", lambda _e: self._on_bubble_hover(False), add="+")
            self._dl_bubble_win = win
            self._dl_bubble_sig = None
        new_sig = self._bubble_state_signature()
        if new_sig != self._dl_bubble_sig or not self._dl_bubble_win.winfo_children():
            self._render_download_bubble_items()
        win = self._dl_bubble_win
        try:
            self.reposition_download_bubble()
            win.deiconify()
            win.lift()
            apply_windows11_dwm(win, border_hex=BORDER_LIGHT_TOP)
            fade_in_window(win, duration_ms=140)
        except Exception:
            pass
        if auto_close_ms is not None and auto_close_ms > 0:
            self._schedule_bubble_hide(auto_close_ms)
        self._hide_floating_download_button()

    def _on_bubble_hover(self, entering: bool) -> None:
        self._dl_bubble_hovering = bool(entering)
        if entering:
            self._cancel_bubble_hide_timer()
        elif self._dl_bubble_win is not None and self._dl_bubble_win.winfo_exists():
            self._schedule_bubble_hide(2500)

    def _render_download_bubble_items(self) -> None:
        win = self._dl_bubble_win
        if win is None or not win.winfo_exists():
            return
        self._dl_bubble_sig = self._bubble_state_signature()
        for c in win.winfo_children():
            c.destroy()
        outer = ctk.CTkFrame(win, fg_color=SURFACE, corner_radius=12, border_width=1, border_color=BORDER_LIGHT_TOP)
        outer.pack(side="top", fill="x", expand=False)

        hdr = ctk.CTkFrame(outer, fg_color="transparent", height=36)
        hdr.pack(side="top", fill="x", padx=12, pady=(8, 4), expand=False)
        ctk.CTkLabel(
            hdr, text="Téléchargements récents",
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).pack(side="left")
        ctk.CTkButton(
            hdr, text="", image=get_icon("x", 13, TEXT_SECONDARY),
            width=24, height=24, corner_radius=6, fg_color="transparent", hover_color=HOVER_BG,
            command=self.hide_download_bubble,
        ).pack(side="right", padx=(4, 0))
        ctk.CTkButton(
            hdr, text="Tout voir", width=68, height=24, corner_radius=6,
            fg_color=CARD_ALT, hover_color=HOVER_BG, border_width=1, border_color=BORDER,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            command=self._on_open_downloads_clicked,
        ).pack(side="right")

        all_items = list(self._recent_downloads)
        if not all_items:
            ctk.CTkLabel(
                outer, text="Aucun téléchargement récent.",
                font=ctk.CTkFont(family=FONT_FAMILY, size=12), text_color=TEXT_SECONDARY,
            ).pack(side="top", pady=16, expand=False)
            return

        use_scroll = len(all_items) > 5
        if use_scroll:
            list_container: Any = style_scrollable_frame(ctk.CTkScrollableFrame(outer, fg_color="transparent", height=320))
            list_container.pack(side="top", fill="x", padx=4, pady=(0, 6), expand=False)
        else:
            list_container = ctk.CTkFrame(outer, fg_color="transparent")
            list_container.pack(side="top", fill="x", padx=0, pady=(0, 6), expand=False)

        for rec in all_items:
            did = str(rec.get("download_id") or "")
            saved_path = str(rec.get("saved_path") or "")
            status = normalize_bubble_status(str(rec.get("status") or ""))
            exists = (os.path.exists(saved_path) if (status == "completed" and saved_path) else False)
            desc = describe_bubble_card_state(rec, file_exists=exists)
            actions = list(desc["actions"])
            can_drag = bool(desc["can_drag"] and saved_path and os.path.isfile(saved_path))

            row = ctk.CTkFrame(list_container, fg_color=CARD_ALT, corner_radius=9, border_width=1, border_color=BORDER)
            row.pack(side="top", fill="x", padx=10, pady=4, expand=False)

            top_r = ctk.CTkFrame(row, fg_color="transparent")
            top_r.pack(side="top", fill="x", padx=10, pady=(6, 2), expand=False)
            name_raw = str(rec.get("title") or "Fichier")
            short_name = (name_raw[:32] + "…") if len(name_raw) > 33 else name_raw
            lbl_n = ctk.CTkLabel(
                top_r, text=short_name, anchor="w",
                font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
                text_color=TEXT_PRIMARY,
            )
            lbl_n.pack(side="left", fill="x", expand=True)

            lbl_st = ctk.CTkLabel(
                top_r, text=str(desc["badge_text"]),
                font=ctk.CTkFont(family=FONT_FAMILY, size=10, weight="bold"),
                text_color=str(desc["badge_color"]),
            )
            lbl_st.pack(side="right", padx=(6, 0))

            if desc["show_progress"]:
                pbar = ctk.CTkProgressBar(row, height=5, corner_radius=3, fg_color=INPUT_BG, progress_color=ACCENT)
                pbar.set(max(0.0, min(1.0, float(desc["progress"] or 0.0))))
                pbar.pack(side="top", fill="x", padx=10, pady=(0, 3), expand=False)

            bot_r = ctk.CTkFrame(row, fg_color="transparent")
            bot_r.pack(side="top", fill="x", padx=10, pady=(0, 6), expand=False)
            sz_bytes = int(rec.get("total_bytes") or rec.get("downloaded_bytes") or 0)
            lbl_sz = ctk.CTkLabel(
                bot_r, text=self._format_dl_size(sz_bytes),
                font=ctk.CTkFont(family=FONT_FAMILY, size=11),
                text_color=TEXT_SECONDARY,
            )
            lbl_sz.pack(side="left")

            btn_open: Any = None
            btn_dir: Any = None
            if "dismiss" in actions:
                ctk.CTkButton(
                    bot_r, text="×", width=26, height=22, corner_radius=6,
                    fg_color="transparent", hover_color="#2B1418",
                    font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
                    text_color=TEXT_SECONDARY,
                    command=lambda d=did: self.dismiss_recent_download(d),
                ).pack(side="right", padx=(4, 0))
            if "cancel" in actions:
                ctk.CTkButton(
                    bot_r, text="Annuler", width=62, height=22, corner_radius=6,
                    fg_color="#2B1418", hover_color=RED_HOVER, border_width=1, border_color="#4C1D24",
                    font=ctk.CTkFont(family=FONT_FAMILY, size=10, weight="bold"),
                    command=lambda d=did: self._on_cancel_download(d) if self._on_cancel_download else self.dismiss_recent_download(d),
                ).pack(side="right", padx=(4, 0))
            if "pause" in actions:
                ctk.CTkButton(
                    bot_r, text="Pause", width=54, height=22, corner_radius=6,
                    fg_color=CARD_BG, hover_color=HOVER_BG, border_width=1, border_color=BORDER,
                    font=ctk.CTkFont(family=FONT_FAMILY, size=10, weight="bold"),
                    command=lambda d=did: self._on_pause_download(d) if self._on_pause_download else None,
                ).pack(side="right")
            if "resume" in actions:
                ctk.CTkButton(
                    bot_r, text="Reprendre", width=72, height=22, corner_radius=6,
                    fg_color=ACCENT, hover_color=ACCENT_HOVER,
                    font=ctk.CTkFont(family=FONT_FAMILY, size=10, weight="bold"),
                    command=lambda d=did: self._on_resume_download(d) if self._on_resume_download else None,
                ).pack(side="right")
            if "retry" in actions:
                ctk.CTkButton(
                    bot_r, text="Réessayer", width=74, height=22, corner_radius=6,
                    fg_color=ACCENT, hover_color=ACCENT_HOVER,
                    font=ctk.CTkFont(family=FONT_FAMILY, size=10, weight="bold"),
                    command=lambda d=did: self._on_retry_download(d) if self._on_retry_download else None,
                ).pack(side="right")
            if "delete_threat" in actions:
                ctk.CTkButton(
                    bot_r, text="Supprimer", width=74, height=22, corner_radius=6,
                    fg_color="#991B1B", hover_color="#B91C1C",
                    font=ctk.CTkFont(family=FONT_FAMILY, size=10, weight="bold"),
                    text_color="#FFFFFF",
                    command=lambda d=did, p=saved_path: self._delete_threat_file(d, p),
                ).pack(side="right")
            if "folder" in actions:
                btn_dir = ctk.CTkButton(
                    bot_r, text="Dossier", width=62, height=22, corner_radius=6,
                    fg_color=CARD_BG, hover_color=HOVER_BG, border_width=1, border_color=BORDER,
                    font=ctk.CTkFont(family=FONT_FAMILY, size=11),
                    command=lambda p=saved_path: (self.hide_download_bubble(), self._open_folder_action(p)),
                )
                btn_dir.pack(side="right", padx=(4, 0))
            if "open" in actions:
                btn_open = ctk.CTkButton(
                    bot_r, text="Ouvrir", width=60, height=22, corner_radius=6,
                    fg_color=ACCENT, hover_color=ACCENT_HOVER,
                    font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
                    command=lambda p=saved_path: (self.hide_download_bubble(), self._open_file_action(p)),
                )
                btn_open.pack(side="right")

            if can_drag and attach_file_drag_source is not None:
                def _on_miss(ls: Any = lbl_st, bo: Any = btn_open, bd: Any = btn_dir) -> None:
                    try:
                        ls.configure(text=MISSING_FILE_TEXT, text_color=ORANGE)
                        if bo is not None:
                            bo.configure(state="disabled")
                        if bd is not None:
                            bd.configure(state="disabled")
                    except Exception:
                        pass

                def _on_ds() -> None:
                    self._dl_bubble_dragging = True
                    self._cancel_bubble_hide_timer()

                def _on_de(_res: str) -> None:
                    self._dl_bubble_dragging = False
                    if self._dl_bubble_win is not None and self._dl_bubble_win.winfo_exists() and not self._dl_bubble_hovering:
                        self._schedule_bubble_hide(2000)

                attach_file_drag_source(
                    [row, top_r, bot_r, lbl_n, lbl_st, lbl_sz],
                    path_getter=lambda p=saved_path: p,
                    on_missing=_on_miss,
                    on_drag_start=_on_ds,
                    on_drag_end=_on_de,
                )

    def hide_download_bubble(self) -> None:
        self._cancel_bubble_hide_timer()
        self._dl_bubble_hovering = False
        if self._dl_bubble_win is not None:
            try:
                if self._dl_bubble_win.winfo_exists():
                    self._dl_bubble_win.destroy()
            except Exception:
                pass
        self._dl_bubble_win = None
        self._sync_floating_download_button()

    def _on_open_downloads_clicked(self) -> None:
        self.hide_download_bubble()
        self._unread_completed_count = 0
        self._refresh_downloads_shortcut_ui()
        if self._on_open_downloads is not None:
            self._on_open_downloads()

    def handle_shortcut(self, key: str, shift: bool = False) -> bool:
        """Gère les raccourcis style Chrome (Ctrl+T, W, Tab, Shift+T, L, R, F, +/-/0, F5, F11)."""
        k = key.lower()
        if k == "t" and not shift:
            self.new_tab("")
            return True
        if k == "t" and shift:
            self.reopen_closed_tab()
            return True
        if k == "n" and shift:
            self.new_tab("", private=True)
            return True
        if k == "p" and shift:
            self.toggle_pin_tab(self._active_tab_id)
            return True
        if k == "alt_left":
            self._send_active({"cmd": "back"})
            return True
        if k == "alt_right":
            self._send_active({"cmd": "forward"})
            return True
        if k == "w":
            self.close_tab(self._active_tab_id)
            return True
        if k == "tab":
            if len(self._tab_order) > 1:
                idx = self._tab_order.index(self._active_tab_id)
                self.switch_tab(self._tab_order[(idx + 1) % len(self._tab_order)])
            return True
        if k == "l":
            self._focus_url_bar(select_all=True)
            return True
        if k == "hard_reload" or (k in ("r", "f5") and shift):
            self.hard_reload_tab(self._active_tab_id)
            return True
        if k in ("r", "f5"):
            self._send_active({"cmd": "reload"})
            return True
        if k == "f":
            self.show_find_bar()
            return True
        if k in ("plus", "equal"):
            self._adjust_zoom(0.1)
            return True
        if k == "minus":
            self._adjust_zoom(-0.1)
            return True
        if k == "0":
            self._adjust_zoom(0.0, reset=True)
            return True
        if k == "f11":
            self.toggle_fullscreen()
            return True
        return False

    def _spawn_worker_proc(self, private: bool = False, initial_url: str = "", tab_id: str = "tab_1") -> Optional[subprocess.Popen[str]]:
        self.update_idletasks()
        parent_hwnd = 0
        width = max(400, self.host_frame.winfo_width() or 1000)
        height = max(300, self.host_frame.winfo_height() or 600)
        if sys.platform == "win32":
            try:
                parent_hwnd = int(self.host_frame.winfo_id())
            except Exception:
                parent_hwnd = 0

        if getattr(sys, "frozen", False):
            cmd = [sys.executable, "--browser-worker"]
        else:
            cmd = [sys.executable, str(Path(__file__).resolve().parent / "app.py"), "--browser-worker"]
        cmd.extend(["--parent-hwnd", str(parent_hwnd), "--width", str(width), "--height", str(height), "--tab-id", tab_id])
        if private:
            cmd.append("--private")
        if initial_url:
            cmd.extend(["--url", initial_url])

        kwargs: dict[str, Any] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.DEVNULL,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "bufsize": 1,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

        try:
            proc = subprocess.Popen(cmd, **kwargs)
            threading.Thread(
                target=self._read_events_loop,
                args=(proc, private),
                name="NetDropBrowserIPC",
                daemon=True,
            ).start()
            return proc
        except Exception as exc:
            logger.error("Impossible de démarrer le navigateur intégré : %s", exc)
            self.lbl_placeholder.configure(text=f"Erreur navigateur : {exc}", text_color=ORANGE)
            return None

    def ensure_started(self, initial_url: str = "", initial_private: bool = False) -> None:
        if self._started or self._destroyed:
            return
        self._started = True
        act_id = self._active_tab_id or "tab_1"
        act_t = self._tabs.get(act_id)
        if act_t is not None:
            act_t["materialized"] = True
            eff_url = initial_url or str(act_t.get("url") or "")
            eff_priv = bool(initial_private or act_t.get("private"))
        else:
            eff_url = initial_url
            eff_priv = bool(initial_private)
        self._proc = self._spawn_worker_proc(
            private=eff_priv,
            initial_url=eff_url,
            tab_id=act_id,
        )

    def _send_to_proc(self, proc: Optional[subprocess.Popen[str]], payload: dict[str, Any]) -> None:
        if proc is None or proc.poll() is not None or proc.stdin is None:
            return
        try:
            proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            proc.stdin.flush()
        except Exception:
            pass

    def _send_to_tab(self, tab_id: str, payload: dict[str, Any]) -> None:
        t = self._tabs.get(tab_id)
        if not t:
            return
        msg = dict(payload)
        msg.setdefault("tab_id", tab_id)
        self._send_to_proc(self._proc, msg)

    def _send_active(self, payload: dict[str, Any]) -> None:
        self._send_to_tab(self._active_tab_id, payload)

    def _send_all(self, payload: dict[str, Any]) -> None:
        self._send_to_proc(self._proc, payload)

    def _read_events_loop(self, proc: subprocess.Popen[str], is_priv: bool) -> None:
        if proc.stdout is None:
            return
        for line in proc.stdout:
            if self._destroyed:
                break
            raw = line.strip()
            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except Exception:
                continue
            try:
                self.after(0, lambda m=msg, p=is_priv: self._handle_worker_event(m, p))
            except Exception:
                break

    def _handle_worker_event(self, msg: dict[str, Any], is_priv: bool) -> None:
        if self._destroyed:
            return
        try:
            self._handle_worker_event_inner(msg, is_priv)
        except Exception as exc:
            ev_name = msg.get("event") if isinstance(msg, dict) else type(msg).__name__
            logger.exception("Erreur événement navigateur (%s) : %s", ev_name, exc)

    def _handle_worker_event_inner(self, msg: dict[str, Any], is_priv: bool) -> None:
        if self._destroyed or not isinstance(msg, dict):
            return
        ev = str(msg.get("event") or "")
        tid = str(msg.get("tab_id") or self._active_tab_id)
        tab = self._tabs.get(tid)

        if ev == "ready":
            if msg.get("reparented"):
                self.lbl_placeholder.place_forget()
            self._sync_active_webview_bounds(schedule_catchup=True)
            self._send_all({"cmd": "set_native_float_overlay", "enabled": False})
            self._send_all({"cmd": "set_visible", "visible": self._effective_visible()})
            self._sync_floating_download_button()
        elif ev == "webview_ready":
            if tid == self._active_tab_id:
                self._sync_active_webview_bounds(schedule_catchup=True)
        elif ev == "tab_created":
            self._hide_suggestions()
            self._release_new_tab_guard()
            if msg.get("reparented"):
                self.lbl_placeholder.place_forget()
            if tid == self._active_tab_id:
                self._sync_active_webview_bounds(schedule_catchup=True)
        elif ev == "tab_error":
            self._release_new_tab_guard()
            logger.error("Erreur onglet navigateur (%s) : %s", tid, msg.get("message"))
        elif ev == "stream_cleared" and tab:
            tab["stream"] = None
            if tid == self._active_tab_id:
                self._sync_toolbar_to_active_tab()
        elif ev == "page_clicked":
            self._hide_suggestions()
            if not self._dl_bubble_dragging:
                self.hide_download_bubble()
        elif ev == "shortcut":
            sk = str(msg.get("key") or "")
            sh = bool(msg.get("shift"))
            if sk:
                self.after(0, lambda k=sk, s=sh: self.handle_shortcut(k, shift=s))
        elif ev == "url_changed" and tab:
            url = str(msg.get("url") or "")
            title = str(msg.get("title") or "")
            if url != tab["url"]:
                tab["stream"] = None
            tab["url"] = url
            if title:
                tab["title"] = title
            if not tab["private"] and url.startswith(("http://", "https://")):
                self.data_store.add_history(url, title or url)
            if tab.get("pinned") and not tab.get("private") and url.startswith(("http://", "https://")):
                self._save_pinned_tabs()
            if not self._update_tab_widget_in_place(tid):
                self._schedule_render_tab_strip(40)
            if tid == self._active_tab_id:
                self._hide_suggestions()
                self._sync_toolbar_to_active_tab()
        elif ev == "loading_changed" and tab:
            loading = bool(msg.get("loading"))
            tab["loading"] = loading
            if tid == self._active_tab_id:
                if not loading:
                    self._hide_suggestions()
                    self._sync_active_webview_bounds(schedule_catchup=True)
                self.btn_reload_stop.configure(image=get_icon("x" if loading else "refresh", 14, TEXT_PRIMARY), text="")
                self._start_progress_anim() if loading else self._stop_progress_anim()
        elif ev == "favicon_changed" and tab:
            fav_u = str(msg.get("favicon_uri") or "").strip()
            src_u = str(msg.get("url") or tab.get("url") or "")
            if fav_u:
                tab["favicon_uri"] = fav_u
            if src_u.lower().startswith(("http://", "https://")):
                self.favicon_cache.fetch_async(
                    src_u,
                    favicon_uri=fav_u,
                    on_ready=lambda _h, x=tid: self.after(
                        0,
                        lambda t_id=x: (
                            None if self._destroyed or self._update_tab_widget_in_place(t_id)
                            else self._schedule_render_tab_strip(40)
                        ),
                    ) if not self._destroyed else None,
                )
        elif ev == "ad_blocked" and tab:
            tab["blocked"] = int(msg.get("count") or 0)
            if "ads" in msg:
                tab["ads_blocked"] = int(msg.get("ads") or 0)
            if "trackers" in msg:
                tab["trackers_blocked"] = int(msg.get("trackers") or 0)
            if "threats" in msg:
                tab["threats_blocked"] = int(msg.get("threats") or 0)
            if tid == self._active_tab_id:
                self._refresh_adblock_ui()
        elif ev == "permission_requested":
            req_id = str(msg.get("req_id") or "")
            orig = str(msg.get("origin") or "")
            dom = str(msg.get("domain") or orig or "Ce site")
            kind = normalize_permission_kind(msg.get("kind"))
            if req_id and kind:
                self._show_permission_prompt_dialog(req_id, orig, dom, kind)
        elif ev == "web_notification":
            dom = str(msg.get("domain") or "Site web")
            title_n = str(msg.get("title") or dom)
            body_n = str(msg.get("body") or "")
            if tab and (tid != self._active_tab_id or not self._effective_visible() or not self._is_host_window_foreground()):
                tab["has_unread_notif"] = True
                if not self._update_tab_widget_in_place(tid):
                    self._schedule_render_tab_strip(40)
            if self._on_web_notification is not None:
                try:
                    self._on_web_notification(tid, dom, title_n, body_n)
                except Exception:
                    pass
        elif ev == "security_stats" and tab:
            tab["ads_blocked"] = int(msg.get("ads") or 0)
            tab["trackers_blocked"] = int(msg.get("trackers") or 0)
            tab["threats_blocked"] = int(msg.get("threats") or 0)
            tab["blocked"] = tab["ads_blocked"] + tab["trackers_blocked"] + tab["threats_blocked"]
            if tid == self._active_tab_id:
                self._refresh_adblock_ui()
        elif ev == "ubol_status":
            self._ubol_loaded = bool(msg.get("loaded"))
            self._ubol_id = str(msg.get("id") or "")
            self._ubol_enabled = bool(msg.get("enabled"))
            self._adblock_mode = str(msg.get("mode") or "filter_lists")
            self._refresh_adblock_ui()
        elif ev == "open_new_tab":
            target = str(msg.get("url") or "").strip()
            if target:
                open_priv = bool(msg.get("private", tab.get("private") if tab else is_priv))
                opener_url = str(msg.get("referer") or (tab.get("url") if tab else "") or "")
                self.after(
                    0,
                    lambda u=target, p=open_priv, ot=tid, ou=opener_url: self.new_tab(
                        u, private=p, bypass_debounce=True, opener_tab_id=ot, opener_url=ou
                    ),
                )
        elif ev == "download_tab_auto_close":
            if tab and len(self._tab_order) > 1:
                opener_tid = str(msg.get("opener_tab_id") or tab.get("opener_tab_id") or "")
                if opener_tid not in self._tabs or opener_tid == tid:
                    idx = self._tab_order.index(tid) if tid in self._tab_order else -1
                    if idx > 0:
                        opener_tid = self._tab_order[idx - 1]
                    else:
                        opener_tid = next((x for x in self._tab_order if x != tid), "")
                self.after(0, lambda x=tid, sw=opener_tid: self.close_tab(x, record_closed=False, switch_target=sw))
        elif ev == "page_repair_needed" and tab:
            tab["repair_needed"] = True
            tab["repair_reason"] = str(msg.get("reason") or "")
            if tid == self._active_tab_id:
                self._sync_repair_banner_for_active_tab()
        elif ev == "page_repair_cleared" and tab:
            tab["repair_needed"] = False
            tab["repair_reason"] = ""
            if tid == self._active_tab_id:
                self._sync_repair_banner_for_active_tab()
        elif ev == "stream_detected" and tab:
            st = msg.get("stream")
            if st:
                tab["stream"] = st
                if tid == self._active_tab_id:
                    self._sync_toolbar_to_active_tab()
        elif ev == "audio_changed" and tab:
            if "playing" in msg:
                tab["playing_audio"] = bool(msg["playing"])
            if "muted" in msg:
                tab["muted"] = bool(msg["muted"])
            self._schedule_render_tab_strip(40)
        elif ev == "fullscreen_changed":
            self._fullscreen = bool(msg.get("fullscreen"))
            try:
                self.winfo_toplevel().attributes("-fullscreen", self._fullscreen)
            except Exception:
                pass
        elif ev == "find_result":
            self.lbl_find_status.configure(text="Trouvé" if msg.get("found") else "Introuvable")
        elif ev == "download_request":
            req_id = msg.get("req_id")
            try:
                req_id_int = int(req_id) if req_id not in (None, "") else None
            except (TypeError, ValueError):
                req_id_int = None
            if req_id_int is not None and req_id_int == self._dl_pending_req_id and self._dl_fallback_job is not None:
                try:
                    self.after_cancel(self._dl_fallback_job)
                except Exception:
                    pass
                self._dl_fallback_job = None
            payload = dict(msg.get("payload") or {})
            if self._link_refresh_session is not None and payload.get("url"):
                session = self._link_refresh_session
                self._link_refresh_session = None
                try:
                    self.refresh_link_banner.grid_forget()
                except Exception:
                    pass
                cb = session.get("on_captured")
                if cb is not None:
                    cb(session["download_id"], payload)
                return
            if payload.get("url") and self._on_download_request is not None:
                self._on_download_request(payload)
        elif ev == "native_download_progress":
            payload = dict(msg.get("payload") or {})
            if payload:
                self.record_download_event(payload)
                if self._on_native_download_event is not None:
                    self._on_native_download_event(payload)

    def _release_new_tab_guard(self) -> None:
        self._tab_init_pending = False
        if self._tab_init_timer is not None:
            try:
                self.after_cancel(self._tab_init_timer)
            except Exception:
                pass
            self._tab_init_timer = None

    def new_tab(
        self,
        url: str = "",
        private: bool = False,
        bypass_debounce: bool = False,
        opener_tab_id: str = "",
        opener_url: str = "",
    ) -> str:
        now = time.monotonic()
        if not bypass_debounce and (now - self._last_new_tab_ts) < 0.12:
            return self._active_tab_id
        self._last_new_tab_ts = now
        self._tab_init_pending = True
        if self._tab_init_timer is not None:
            try:
                self.after_cancel(self._tab_init_timer)
            except Exception:
                pass
        self._tab_init_timer = self.after(1200, self._release_new_tab_guard)

        self._tab_seq += 1
        tid = f"tab_{self._tab_seq}_{int(time.time())}"
        while tid in self._tabs:
            self._tab_seq += 1
            tid = f"tab_{self._tab_seq}_{int(time.time())}"
        target = normalize_browser_input(url) if (url or "").strip() else ""
        ref_after = str(opener_tab_id or self._active_tab_id or "")
        self._register_ui_tab(
            tid,
            url=target,
            title="Onglet privé" if private else "Nouvel onglet",
            private=private,
            activate=True,
            insert_after_tab_id=ref_after,
        )
        if tid in self._tabs:
            self._tabs[tid]["opener_tab_id"] = str(opener_tab_id or "")
            self._tabs[tid]["opener_url"] = str(opener_url or "")
        # Onglet privé natif WebView2 (IsInPrivateModeEnabled=True) dans le MÊME processus worker
        if not self._started or self._proc is None or self._proc.poll() is not None:
            self._started = False
            self.ensure_started(initial_url=target, initial_private=private)
        else:
            self._send_to_proc(
                self._proc,
                {
                    "cmd": "create_tab",
                    "tab_id": tid,
                    "url": target,
                    "private": bool(private),
                    "activate": True,
                    "opener_tab_id": str(opener_tab_id or ""),
                    "opener_url": str(opener_url or ""),
                },
            )
        if not target:
            self.after(20, lambda: self._focus_url_bar(select_all=False))
        self._sync_active_webview_bounds(schedule_catchup=True)
        return tid

    def reload_site_permissions(self, origin: str = "", reset_origins: Optional[list[str]] = None) -> None:
        self.site_permissions.reload()
        msg: dict[str, Any] = {"cmd": "reload_site_permissions"}
        norm_o = _normalize_origin(origin)
        if norm_o:
            msg["origin"] = norm_o
        if reset_origins:
            msg["reset_origins"] = [_normalize_origin(x) for x in reset_origins if _normalize_origin(x)]
        self._send_all(msg)

    def _show_permission_prompt_dialog(self, req_id: str, origin: str, domain: str, kind: str) -> None:
        if self._destroyed:
            return
        label_fr = PERMISSION_KIND_LABELS_FR.get(kind, kind)
        top = self.winfo_toplevel()
        dlg = ctk.CTkToplevel(top)
        dlg.title("Permission demandée")
        dlg.geometry("410x168")
        dlg.resizable(False, False)
        dlg.configure(fg_color=SURFACE)
        try:
            dlg.transient(top)
            dlg.attributes("-topmost", True)
        except Exception:
            pass
        answered = {"done": False}

        def _reply(dec: str) -> None:
            if answered["done"]:
                return
            answered["done"] = True
            self.site_permissions.set(origin, kind, dec)
            self._send_all({"cmd": "permission_response", "req_id": req_id, "decision": dec, "remember": True})
            try:
                dlg.destroy()
            except Exception:
                pass

        dlg.protocol("WM_DELETE_WINDOW", lambda: _reply("deny"))
        ctk.CTkLabel(
            dlg, text=f"{domain} souhaite accéder à : {label_fr}",
            font=ctk.CTkFont(family=FONT_FAMILY, size=14, weight="bold"),
            text_color=TEXT_PRIMARY, wraplength=370, justify="left",
        ).pack(anchor="w", padx=20, pady=(22, 6))
        ctk.CTkLabel(
            dlg, text="Votre choix sera mémorisé et pourra être réinitialisé dans Paramètres → Permissions des sites.",
            font=ctk.CTkFont(family=FONT_FAMILY, size=11),
            text_color=TEXT_SECONDARY, wraplength=370, justify="left",
        ).pack(anchor="w", padx=20, pady=(0, 18))
        btns = ctk.CTkFrame(dlg, fg_color="transparent")
        btns.pack(fill="x", padx=20, pady=(0, 16))
        ctk.CTkButton(
            btns, text="Bloquer", width=110, height=34, corner_radius=8,
            fg_color=CARD_ALT, hover_color=HOVER_BG, border_width=1, border_color=BORDER,
            command=lambda: _reply("deny"),
        ).pack(side="right", padx=(8, 0))
        ctk.CTkButton(
            btns, text="Autoriser", width=110, height=34, corner_radius=8,
            fg_color=ACCENT, hover_color=ACCENT_HOVER,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=lambda: _reply("allow"),
        ).pack(side="right")

    def switch_tab(self, tab_id: str) -> None:
        t = self._tabs.get(tab_id)
        if t is None or t.get("closing"):
            return
        self._hide_suggestions()
        self._active_tab_id = tab_id
        if self._effective_visible():
            t["has_unread_notif"] = False
        self._render_tab_strip()
        self._sync_toolbar_to_active_tab()
        self._sync_repair_banner_for_active_tab()
        if not t.get("materialized"):
            t["materialized"] = True
            if not self._started or self._proc is None or self._proc.poll() is not None:
                self._started = False
                self.ensure_started(initial_url=str(t.get("url") or ""), initial_private=bool(t.get("private")))
            else:
                self._send_to_proc(self._proc, {"cmd": "set_visible", "visible": self._effective_visible()})
                self._send_to_proc(
                    self._proc,
                    {
                        "cmd": "create_tab",
                        "tab_id": tab_id,
                        "url": str(t.get("url") or ""),
                        "private": bool(t.get("private")),
                        "activate": True,
                    },
                )
            self._sync_active_webview_bounds(schedule_catchup=True)
            return
        self._send_to_proc(self._proc, {"cmd": "set_visible", "visible": self._effective_visible()})
        self._send_to_proc(self._proc, {"cmd": "switch_tab", "tab_id": tab_id})
        self._sync_active_webview_bounds(schedule_catchup=True)

    def close_tab(self, tab_id: str, *, record_closed: bool = True, switch_target: str = "") -> None:
        t = self._tabs.get(tab_id)
        if t is None or t.get("closing") or t.get("pinned"):
            return
        t["closing"] = True
        was_private = bool(t.get("private"))
        was_active = (self._active_tab_id == tab_id)
        if record_closed and t.get("url"):
            self._closed_tabs.append({"url": t["url"], "title": t["title"], "private": was_private})
        self._tabs.pop(tab_id, None)
        if tab_id in self._tab_order:
            self._tab_order.remove(tab_id)

        # Créer le Nouvel onglet / basculer sur l'onglet restant AVANT de détruire l'ancien (0 écran noir)
        if not self._tab_order:
            self.new_tab("", bypass_debounce=True)
        elif was_active:
            next_tid = switch_target if (switch_target and switch_target in self._tab_order and not self._tabs.get(switch_target, {}).get("closing")) else self._tab_order[-1]
            self.switch_tab(next_tid)
        else:
            self._render_tab_strip()

        target_proc = self._proc
        self.after(0, lambda p=target_proc, x=tab_id: self._send_to_proc(p, {"cmd": "close_tab", "tab_id": x}))
        try:
            self.entry_url.configure(state="normal")
        except Exception:
            pass

    def reopen_closed_tab(self) -> None:
        if not self._closed_tabs:
            return
        last = self._closed_tabs.pop()
        self.new_tab(last.get("url") or "", private=bool(last.get("private")))

    def navigate(self, raw_url: str) -> None:
        self._hide_suggestions()
        if is_magnet_url(raw_url):
            mag_url = raw_url.strip()
            mag = parse_magnet_metadata(mag_url)
            if self._on_download_request is not None:
                self._on_download_request({
                    "url": mag_url,
                    "title": str(mag.get("name") or "Téléchargement Torrent"),
                    "source": "inapp_browser",
                    "is_torrent": True,
                    "is_magnet": True,
                })
            return
        target = normalize_browser_input(raw_url)
        t = self._tabs.get(self._active_tab_id)
        if t:
            t["url"] = target
            t["stream"] = None
            t["repair_needed"] = False
            t["repair_reason"] = ""
            if t.get("pinned") and not t.get("private"):
                self._save_pinned_tabs()
            self._sync_toolbar_to_active_tab()
            self._sync_repair_banner_for_active_tab()
        if not self._started:
            self.ensure_started(initial_url=target)
        else:
            self._send_active({"cmd": "navigate", "url": target})

    def go_home(self) -> None:
        self._hide_suggestions()
        t = self._tabs.get(self._active_tab_id)
        if t:
            t["url"] = ""
            t["stream"] = None
            t["repair_needed"] = False
            t["repair_reason"] = ""
            t["title"] = "Onglet privé" if t.get("private") else "Nouvel onglet"
            self._render_tab_strip()
            self._sync_toolbar_to_active_tab()
            self._sync_repair_banner_for_active_tab()
        if not self._started:
            self.ensure_started()
        else:
            self._send_active({"cmd": "home"})
            self._sync_active_webview_bounds(schedule_catchup=True)

    def _effective_visible(self) -> bool:
        return bool(self._visible and self._modal_depth == 0)

    def suspend_for_modal(self) -> None:
        self._modal_depth += 1
        self._hide_suggestions()
        self.hide_download_bubble()
        self._hide_floating_download_button()
        if self._started:
            self._send_all({"cmd": "set_visible", "visible": False})

    def resume_from_modal(self) -> None:
        if self._modal_depth > 0:
            self._modal_depth -= 1
        if self._effective_visible() and self._started:
            self.switch_tab(self._active_tab_id)
            self._sync_active_webview_bounds(schedule_catchup=True)
            self._sync_floating_download_button()

    def track_modal(self, win: Any) -> None:
        self.suspend_for_modal()
        released = {"done": False}

        def _on_destroy(ev: Any) -> None:
            if getattr(ev, "widget", None) is win and not released["done"]:
                released["done"] = True
                self.resume_from_modal()

        try:
            win.bind("<Destroy>", _on_destroy, add="+")
        except Exception:
            self.resume_from_modal()

    def set_visible(self, visible: bool) -> None:
        self._visible = bool(visible)
        if self._effective_visible():
            if not self._started:
                self.after(30, self.ensure_started)
            else:
                self.switch_tab(self._active_tab_id)
                self._sync_active_webview_bounds(schedule_catchup=True)
                self._sync_floating_download_button()
        else:
            self._hide_suggestions()
            self.hide_download_bubble()
            self._hide_floating_download_button()
            self._send_all({"cmd": "set_visible", "visible": False})

    def _cancel_bounds_catchups(self) -> None:
        for jid in self._bounds_catchup_jobs:
            try:
                self.after_cancel(jid)
            except Exception:
                pass
        self._bounds_catchup_jobs.clear()

    def _sync_active_webview_bounds(self, schedule_catchup: bool = True) -> None:
        """Relit la taille client Win32 réelle (DPI physique) et synchronise WebView2 sans décalage."""
        if not self._started or self._destroyed:
            return
        fallback_w = int(self.host_frame.winfo_width() or 0)
        fallback_h = int(self.host_frame.winfo_height() or 0)
        parent_hwnd = 0
        if sys.platform == "win32":
            try:
                parent_hwnd = int(self.host_frame.winfo_id())
            except Exception:
                parent_hwnd = 0
        w, h = _win32_get_client_size(parent_hwnd, fallback_w, fallback_h)
        if w >= 100 and h >= 100:
            self._last_resize = (w, h)
            self._send_all({"cmd": "sync_bounds", "width": w, "height": h})
        if schedule_catchup:
            self._cancel_bounds_catchups()
            for delay_ms in (50, 200):
                try:
                    jid = self.after(delay_ms, lambda: self._sync_active_webview_bounds(schedule_catchup=False))
                    self._bounds_catchup_jobs.append(jid)
                except Exception:
                    pass

    def _on_host_configure(self, _event: Any) -> None:
        if not self._started or self._destroyed:
            return
        if self._resize_after_id is not None:
            try:
                self.after_cancel(self._resize_after_id)
            except Exception:
                pass
        if self._dl_bubble_win is not None and self._dl_bubble_win.winfo_exists():
            self.reposition_download_bubble()
        if self._float_dl_win is not None and self._float_dl_win.winfo_exists():
            self._reposition_floating_download_button()
        # Debounce 20 ms pour suivre instantanément le passage en mode maximisé / resize sans tremblement
        self._resize_after_id = self.after(20, self._flush_host_resize)

    def _flush_host_resize(self) -> None:
        self._resize_after_id = None
        if not self._started or self._destroyed:
            return
        self._sync_active_webview_bounds(schedule_catchup=False)

    def _build_fallback_download_payload(self) -> Optional[dict[str, Any]]:
        t = self._tabs.get(self._active_tab_id) or {}
        st = t.get("stream") if isinstance(t.get("stream"), dict) else None
        page_url = str(t.get("url") or self.entry_url.get().strip() or "").strip()
        if not page_url and not st:
            return None
        title = _clean_page_title(str(t.get("title") or ""))
        if st and st.get("url") and not is_known_video_platform(page_url):
            hdrs: dict[str, str] = {}
            ref = str(st.get("referer") or page_url).strip()
            ua = str(st.get("user_agent") or "").strip()
            if ref:
                hdrs["Referer"] = ref
            if ua:
                hdrs["User-Agent"] = ua
            return {
                "url": str(st["url"]),
                "master_url": str(st["url"]) if st.get("is_master") else "",
                "media_url": "" if st.get("is_master") else str(st["url"]),
                "title": title,
                "referer": ref,
                "user_agent": ua,
                "page_url": page_url,
                "http_headers": hdrs,
                "source": "inapp_browser",
            }
        hdrs = {"Referer": page_url} if page_url else {}
        return {
            "url": normalize_browser_input(page_url),
            "master_url": "",
            "media_url": "",
            "title": title,
            "referer": page_url,
            "user_agent": "",
            "page_url": page_url,
            "http_headers": hdrs,
            "source": "inapp_browser",
        }

    def _on_download_clicked(self) -> None:
        if not self._started:
            payload = self._build_fallback_download_payload()
            if payload and payload.get("url"):
                self._on_download_request(payload)
            else:
                logger.info("Bouton Télécharger : aucune page ni vidéo active.")
            return
        self._dl_req_seq += 1
        req_id = self._dl_req_seq
        self._dl_pending_req_id = req_id
        if self._dl_fallback_job is not None:
            try:
                self.after_cancel(self._dl_fallback_job)
            except Exception:
                pass

        def _fallback() -> None:
            self._dl_fallback_job = None
            if self._destroyed or self._dl_pending_req_id != req_id:
                return
            fb = self._build_fallback_download_payload()
            if fb and fb.get("url") and self._on_download_request is not None:
                logger.info("Fallback téléchargement navigateur activé pour %s", fb["url"])
                self._on_download_request(fb)

        self._dl_fallback_job = self.after(800, _fallback)
        self._send_active({"cmd": "download_current", "req_id": req_id})

    def shutdown(self) -> None:
        if self._destroyed:
            return
        try:
            self._save_pinned_tabs()
        except Exception:
            pass
        self._destroyed = True
        self._stop_progress_anim()
        self._stop_hls_pulse()
        self._cancel_bounds_catchups()
        self.hide_download_bubble()
        self._hide_site_permissions_popup()
        self._hide_shield_popup()
        self._destroy_floating_download_button()
        for jattr in (
            "_resize_after_id",
            "_dl_fallback_job",
            "_spin_job",
            "_tab_init_timer",
            "_tab_strip_render_job",
            "_tab_strip_resize_job",
            "_bm_resize_job",
            "_tab_tooltip_job",
            "_float_dl_retry_job",
        ):
            job = getattr(self, jattr, None)
            if job:
                try:
                    self.after_cancel(job)
                except Exception:
                    pass
                setattr(self, jattr, None)
        self._hide_suggestions()
        for battr, ev_name in (
            ("_outside_click_bind_id", "<Button-1>"),
            ("_top_configure_bind_id", "<Configure>"),
            ("_top_unmap_bind_id", "<Unmap>"),
            ("_top_map_bind_id", "<Map>"),
            ("_top_focusout_bind_id", "<FocusOut>"),
            ("_top_focusin_bind_id", "<FocusIn>"),
        ):
            bid = getattr(self, battr, None)
            if bid:
                try:
                    self.winfo_toplevel().unbind(ev_name, bid)
                except Exception:
                    pass
                setattr(self, battr, None)
        for attr in ("_proc",):
            proc = getattr(self, attr, None)
            setattr(self, attr, None)
            if proc is not None and proc.poll() is None:
                try:
                    if proc.stdin is not None:
                        proc.stdin.write('{"cmd":"quit"}\n')
                        proc.stdin.flush()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=2.0)
                except Exception:
                    try:
                        proc.terminate()
                    except Exception:
                        pass
