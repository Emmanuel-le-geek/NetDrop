"""NetDrop — Application Windows de bureau P2P 100% WebRTC (CustomTkinter + pystray).

Permet de transférer des fichiers et dossiers directement d'un PC vers un ou plusieurs
autres PC à travers Internet sans aucun stockage serveur.
"""

from __future__ import annotations

import multiprocessing
import sys

if __name__ == "__main__" and "--browser-worker" in sys.argv:
    multiprocessing.freeze_support()
    from browser_view import run_browser_worker
    sys.exit(run_browser_worker([a for a in sys.argv[1:] if a != "--browser-worker"]))

import argparse
import ctypes
import json
import logging
import os
import platform
import plistlib
import queue
import random
import re
import socket
import subprocess
import tempfile
import threading
import time
import tkinter as tk
from datetime import datetime
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox
from typing import Any, Optional

import customtkinter as ctk
from PIL import Image, ImageDraw

try:
    import pystray
except ImportError:
    pystray = None  # type: ignore[assignment]

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
    HAS_DND = True
except Exception:
    DND_FILES = None
    TkinterDnD = None  # type: ignore[assignment]
    HAS_DND = False

from p2p_engine import (
    DEFAULT_STUN_SERVERS,
    P2PEngine,
    add_windows_firewall_rules,
    check_windows_firewall_rules,
    detect_active_vpn_adapters,
    is_windows_admin,
    list_local_drives,
)
from download_dialogs import (
    ANALYZING_QUALITY_LABEL,
    DEFAULT_CATEGORIES,
    DownloadInfoDialog,
    DownloadProgressDialog,
)
from license_dialog import LicenseDialog
from license_manager import (
    AUTO_CHECK_INTERVAL_SECONDS,
    LicenseManager,
)
from browser_view import EmbeddedBrowserFrame
from win_drag_drop import (
    MISSING_FILE_TEXT,
    attach_file_drag_source,
    is_file_available,
)
from torrent_engine import (
    TorrentEngine,
    generate_high_random_port,
    get_default_torrents_dir,
    is_magnet_url,
    is_torrent_url,
    is_valid_torrent_listen_port,
)
from video_downloader import (
    BrowserBridgeServer,
    DownloadManager,
    _is_likely_direct_binary,
    analyze_url,
    default_quality_options,
    download_ffmpeg_binary,
    ensure_permanent_ca_bundle,
    find_ffmpeg,
    get_category_download_dir,
    get_ytdlp_version,
    update_ytdlp,
)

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
    GRAY,
    GREEN,
    GREEN_HOVER,
    GREEN_LIGHT,
    GREEN_SUBTLE,
    HOVER_BG,
    INPUT_BG,
    MONO_FAMILY,
    ORANGE,
    ORANGE_SUBTLE,
    RED,
    RED_HOVER,
    RED_SUBTLE,
    SCROLLBAR,
    SCROLLBAR_HOVER,
    SIDEBAR_BG,
    SURFACE,
    TEXT_MUTED,
    TEXT_PRIMARY,
    TEXT_SECONDARY,
    TEXT_WHITE,
    DashedDropZone,
    GlassCard,
    get_accent_icon,
    get_icon,
    make_3d_button_kwargs,
    set_scrollbar_visible,
    style_scrollable_frame,
)
from ui_motion import (
    animate_hover_color,
    animate_progress,
    animate_slide_indicator,
    apply_windows11_dwm,
    fade_in_window,
    fade_out_window,
    set_animations_enabled,
)

logger = logging.getLogger("netdrop.app")

# ---------------------------------------------------------------------------
# Version & configuration réseau / mises à jour
# ---------------------------------------------------------------------------
APP_VERSION = "2.11.29"
ENGINE_UPDATE_INTERVAL_SECONDS = 4 * 24 * 3600  # 4 jours
SUPPORT_WHATSAPP_FALLBACK = "24177764630"
SUPPORT_EMAIL = "netdropofficiel@gmail.com"
SETUP_ASSET_NAME = "NetDrop_Setup.exe"
MACOS_DMG_ARM64 = "NetDrop-macOS-arm64.dmg"
MACOS_DMG_X86_64 = "NetDrop-macOS-x86_64.dmg"
MACOS_LAUNCH_AGENT_LABEL = "com.netdrop.app"
_INTERNAL_SIGNALING_URL = "wss://netdrop-signaling.onrender.com"
GITHUB_REPO = "Emmanuel-le-geek/NetDrop"
GITHUB_RELEASES_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
GITHUB_RELEASES_LIST_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases?per_page=15"
GITHUB_RELEASES_URL = f"https://github.com/{GITHUB_REPO}/releases/latest"
AUTOSTART_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_VALUE_NAME = "NetDrop"


def resource_path(relative_path: str) -> Path:
    """Résout le chemin d'une ressource aussi bien en dev qu'en .exe PyInstaller."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / relative_path


def get_config_path() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "NetDrop" / "config.json"
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "NetDrop" / "config.json"
    return Path.home() / ".netdrop" / "config.json"


def generate_device_id() -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    part1 = "".join(random.choices(alphabet, k=4))
    part2 = "".join(random.choices(alphabet, k=4))
    return f"ND-{part1}-{part2}"


def parse_version(version_str: str) -> tuple[int, ...]:
    """Convertit un tag comme 'v1.2.3' en tuple numérique comparable (1, 2, 3)."""
    cleaned = version_str.strip().lstrip("vV")
    nums = re.findall(r"\d+", cleaned)
    return tuple(int(n) for n in nums) if nums else (0,)


def is_newer_version(latest: str, current: str) -> bool:
    """Retourne True si `latest` est strictement plus récent que `current`."""
    l_parts = list(parse_version(latest))
    c_parts = list(parse_version(current))
    width = max(len(l_parts), len(c_parts))
    l_parts.extend([0] * (width - len(l_parts)))
    c_parts.extend([0] * (width - len(c_parts)))
    return tuple(l_parts) > tuple(c_parts)


def get_expected_update_asset_name() -> str:
    """Retourne le nom exact de l'asset de mise à jour attendu pour la plateforme/architecture courante."""
    if sys.platform == "darwin":
        arch = platform.machine().lower()
        return MACOS_DMG_ARM64 if arch in ("arm64", "aarch64") else MACOS_DMG_X86_64
    return SETUP_ASSET_NAME


def _extract_release_asset(data: dict[str, Any], expected_asset: str) -> dict[str, Any]:
    """Extrait l'asset exact attendu pour la plateforme courante depuis un objet release GitHub."""
    tag = str(data.get("tag_name") or "").strip()
    version = tag.lstrip("vV")
    html_url = str(data.get("html_url") or GITHUB_RELEASES_URL)
    download_url = html_url
    asset_name = ""
    asset_size = 0
    has_setup_asset = False

    # Windows : seul NetDrop_Setup.exe est utilisé (ignore strictement NetDrop.exe portable).
    # macOS : sélectionne le .dmg correspondant à l'architecture (arm64 ou x86_64).
    for asset in data.get("assets") or []:
        name = str(asset.get("name") or "")
        url = str(asset.get("browser_download_url") or "")
        if name.lower() == expected_asset.lower() and url:
            download_url = url
            asset_name = name
            try:
                asset_size = int(asset.get("size") or 0)
            except (TypeError, ValueError):
                asset_size = 0
            has_setup_asset = True
            break

    return {
        "tag_name": tag,
        "version": version,
        "html_url": html_url,
        "download_url": download_url,
        "asset_name": asset_name,
        "asset_size": asset_size,
        "has_setup_asset": has_setup_asset,
        "has_exe_asset": has_setup_asset,
        "platform_asset_type": "dmg" if sys.platform == "darwin" else "setup_exe",
        "notes": str(data.get("body") or ""),
    }


def _fetch_github_json(url: str, timeout: float) -> Any:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"NetDrop/{APP_VERSION}",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_latest_release(timeout: float = 8.0) -> dict[str, Any]:
    """Interroge GitHub Releases en recherchant l'asset de la plateforme (repli sur releases récentes)."""
    expected_asset = get_expected_update_asset_name()
    latest_data = _fetch_github_json(GITHUB_RELEASES_API, timeout=timeout)
    latest_info = _extract_release_asset(latest_data, expected_asset)
    if latest_info["has_setup_asset"]:
        return latest_info

    # Si l'asset attendu manque sur /releases/latest, parcourir les releases récentes non-draft/non-prerelease.
    try:
        releases = _fetch_github_json(GITHUB_RELEASES_LIST_API, timeout=timeout)
        if isinstance(releases, list):
            for rel in releases:
                if not isinstance(rel, dict):
                    continue
                if rel.get("draft") or rel.get("prerelease"):
                    continue
                candidate = _extract_release_asset(rel, expected_asset)
                if candidate["has_setup_asset"]:
                    return candidate
    except Exception:
        pass
    return latest_info


def download_update_exe(
    download_url: str,
    version: str,
    expected_size: int = 0,
    progress_cb: Optional[Any] = None,
    timeout: float = 30.0,
    asset_name: str = "",
) -> Path:
    """Télécharge l'installeur Windows dans %TEMP% ou le .dmg macOS dans ~/Downloads et vérifie sa taille."""
    safe_ver = re.sub(r"[^0-9A-Za-z._-]", "_", version.strip()) or "latest"
    is_dmg = (
        sys.platform == "darwin"
        or asset_name.lower().endswith(".dmg")
        or download_url.lower().endswith(".dmg")
    )
    if is_dmg:
        dl_dir = Path.home() / "Downloads"
        dl_dir.mkdir(parents=True, exist_ok=True)
        stem = Path(asset_name or get_expected_update_asset_name()).stem
        part_path = dl_dir / f"{stem}-v{safe_ver}.dmg.part"
        final_path = dl_dir / f"{stem}-v{safe_ver}.dmg"
    else:
        tmp_dir = Path(tempfile.gettempdir())
        part_path = tmp_dir / f"NetDrop_Setup_{safe_ver}.exe.part"
        final_path = tmp_dir / f"NetDrop_Setup_{safe_ver}.exe"
    part_path.unlink(missing_ok=True)
    final_path.unlink(missing_ok=True)

    req = urllib.request.Request(
        download_url,
        headers={"User-Agent": f"NetDrop/{APP_VERSION}"},
    )
    downloaded = 0
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            header_len = 0
            cl = resp.headers.get("Content-Length")
            if cl and cl.isdigit():
                header_len = int(cl)
            total = expected_size if expected_size > 0 else header_len

            with part_path.open("wb") as fh:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    fh.write(chunk)
                    downloaded += len(chunk)
                    if progress_cb is not None:
                        progress_cb(downloaded, total)

        if downloaded <= 0:
            raise ValueError("Le fichier téléchargé est vide.")
        if expected_size > 0 and downloaded != expected_size:
            raise ValueError(f"Taille téléchargée invalide ({downloaded} / {expected_size} octets).")
        if header_len > 0 and downloaded != header_len:
            raise ValueError(f"Téléchargement incomplet ({downloaded} / {header_len} octets).")
        if not is_dmg:
            with part_path.open("rb") as fh:
                magic = fh.read(2)
            if magic != b"MZ":
                raise ValueError("Le fichier téléchargé n'est pas un installeur Windows valide.")

        part_path.replace(final_path)
        return final_path
    except Exception:
        part_path.unlink(missing_ok=True)
        final_path.unlink(missing_ok=True)
        raise


download_update_setup = download_update_exe


def launch_macos_dmg_update(dmg_path: Path) -> tuple[bool, str]:
    """Ouvre l'image disque .dmg sous macOS pour permettre le glisser-déposer vers Applications."""
    resolved = dmg_path.resolve()
    if not resolved.exists():
        return False, f"Image disque .dmg introuvable : {resolved}"
    try:
        subprocess.Popen(["open", str(resolved)], close_fds=True)
        return (
            True,
            f"Image disque ouverte ({resolved.name}). Glissez NetDrop dans Applications pour terminer la mise à jour.",
        )
    except Exception as exc:
        return False, f"Impossible d'ouvrir l'image disque .dmg : {exc}"


def launch_windows_setup_update(
    setup_path: Path,
    start_minimized: bool = False,
) -> tuple[bool, str]:
    """Lance l'installeur Inno Setup NetDrop_Setup.exe en mode silencieux avec relance automatique."""
    if not getattr(sys, "frozen", False):
        return False, "Installation automatique active uniquement dans la version compilée NetDrop.exe."
    resolved = setup_path.resolve()
    if not resolved.exists():
        return False, f"Installeur introuvable : {resolved}"

    cmd = [
        str(resolved),
        "/VERYSILENT",
        "/SUPPRESSMSGBOXES",
        "/NORESTART",
        "/CLOSEAPPLICATIONS",
        "/AUTOSTART",
    ]
    if start_minimized:
        cmd.append("/MINIMIZED")

    try:
        subprocess.Popen(cmd, close_fds=True)
        return True, "Installation de la mise à jour..."
    except Exception as exc:
        return False, f"Impossible de lancer l'installeur : {exc}"


def get_autostart_command() -> str:
    """Retourne la commande complète inscrite dans la clé Run de Windows."""
    if getattr(sys, "frozen", False):
        return f'"{Path(sys.executable).resolve()}" --minimized'
    script = Path(__file__).resolve()
    return f'"{Path(sys.executable).resolve()}" "{script}" --minimized'


def is_windows_autostart_enabled() -> bool:
    """Vérifie si l'entrée de démarrage automatique NetDrop existe dans HKCU\\...\\Run."""
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_REG_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, AUTOSTART_VALUE_NAME)
            return bool(str(val).strip())
    except FileNotFoundError:
        return False
    except OSError:
        return False
    except Exception:
        return False


def set_windows_autostart(enabled: bool) -> tuple[bool, str]:
    """Crée ou supprime l'entrée HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run\\NetDrop."""
    if sys.platform != "win32":
        return False, "Le démarrage automatique Windows n'est disponible que sous Windows."
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_REG_PATH, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, AUTOSTART_VALUE_NAME, 0, winreg.REG_SZ, get_autostart_command())
                return True, "Démarrage automatique activé (lancement réduit près de l'horloge)."
            try:
                winreg.DeleteValue(key, AUTOSTART_VALUE_NAME)
            except FileNotFoundError:
                pass
            return True, "Démarrage automatique désactivé."
    except Exception as exc:
        return False, f"Impossible de modifier le registre Windows : {exc}"


def get_macos_launch_agent_path() -> Path:
    """Retourne le chemin du fichier LaunchAgent macOS pour le démarrage automatique."""
    return Path.home() / "Library" / "LaunchAgents" / f"{MACOS_LAUNCH_AGENT_LABEL}.plist"


def get_macos_autostart_args() -> list[str]:
    """Retourne la liste ProgramArguments du LaunchAgent macOS avec --minimized."""
    if getattr(sys, "frozen", False):
        return [str(Path(sys.executable).resolve()), "--minimized"]
    return [str(Path(sys.executable).resolve()), str(Path(__file__).resolve()), "--minimized"]


def is_macos_autostart_enabled() -> bool:
    """Vérifie si le LaunchAgent macOS NetDrop est présent."""
    if sys.platform != "darwin":
        return False
    return get_macos_launch_agent_path().exists()


def set_macos_autostart(enabled: bool) -> tuple[bool, str]:
    """Crée ou supprime ~/Library/LaunchAgents/com.netdrop.app.plist sous macOS."""
    if sys.platform != "darwin":
        return False, "Le LaunchAgent macOS n'est disponible que sous macOS."
    plist_path = get_macos_launch_agent_path()
    try:
        if enabled:
            plist_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "Label": MACOS_LAUNCH_AGENT_LABEL,
                "ProgramArguments": get_macos_autostart_args(),
                "RunAtLoad": True,
                "KeepAlive": False,
            }
            with plist_path.open("wb") as fh:
                plistlib.dump(payload, fh)
            return True, "Démarrage automatique macOS activé (LaunchAgent créé)."
        plist_path.unlink(missing_ok=True)
        return True, "Démarrage automatique macOS désactivé."
    except Exception as exc:
        return False, f"Impossible de modifier le LaunchAgent macOS : {exc}"


def is_autostart_enabled() -> bool:
    """Vérifie si le démarrage automatique est activé sur l'OS courant."""
    if sys.platform == "win32":
        return is_windows_autostart_enabled()
    if sys.platform == "darwin":
        return is_macos_autostart_enabled()
    return False


def set_autostart(enabled: bool) -> tuple[bool, str]:
    """Active ou désactive le démarrage automatique selon la plateforme."""
    if sys.platform == "win32":
        return set_windows_autostart(enabled)
    if sys.platform == "darwin":
        return set_macos_autostart(enabled)
    return False, "Le démarrage automatique n'est pas supporté sur cet OS."


def load_config() -> dict[str, Any]:
    path = get_config_path()
    default_receive = str(Path.home() / "Downloads" / "NetDrop")
    default_name = socket.gethostname() or "Mon-PC"
    defaults: dict[str, Any] = {
        "device_id": generate_device_id(),
        "device_name": default_name,
        "receive_dir": default_receive,
        "start_minimized": False,
        "minimize_to_tray": True,
        "notifications_enabled": True,
        "auto_disable_vpn": False,
        "auto_update": True,
        "launch_at_startup": is_autostart_enabled(),
        "remote_access_enabled": False,
        "remote_allow_delete": False,
        "remote_notify_access": True,
        "shared_roots": [{"name": "Dossier NetDrop", "path": default_receive}],
        "stun_servers": list(DEFAULT_STUN_SERVERS),
        "ignored_nearby_ids": [],
        "yt_cookies_mode": "none",
        "yt_cookies_file": "",
        "show_download_popups": True,
        "download_categories": list(DEFAULT_CATEGORIES),
        "category_paths": {},
        "direct_download_connections": "auto",
        "torrent_stop_seeding": True,
        "torrent_listen_port": 0,
        "defender_scan_enabled": True,
        "ui_animations_enabled": True,
        "last_engine_update_check": 0.0,
        "peers": [],
    }
    if not path.exists():
        save_config(defaults)
        return defaults
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            return defaults
        loaded.pop("signaling_url", None)
        for k, v in defaults.items():
            if k not in loaded:
                loaded[k] = v
        loaded["launch_at_startup"] = is_autostart_enabled()
        if not loaded.get("device_id"):
            loaded["device_id"] = generate_device_id()
        if not is_valid_torrent_listen_port(loaded.get("torrent_listen_port")):
            loaded["torrent_listen_port"] = generate_high_random_port()
            save_config(loaded)
        if not isinstance(loaded.get("peers"), list):
            loaded["peers"] = []
        cats = list(loaded.get("download_categories") or [])
        for dc in DEFAULT_CATEGORIES:
            if dc not in cats:
                cats.append(dc)
        loaded["download_categories"] = cats
        raw_dd = loaded.get("direct_download_connections", "auto")
        if str(raw_dd).strip().lower() == "auto":
            loaded["direct_download_connections"] = "auto"
        else:
            try:
                dd_conn = int(raw_dd)
            except (TypeError, ValueError):
                dd_conn = 0
            loaded["direct_download_connections"] = dd_conn if dd_conn in (4, 8, 16, 24) else "auto"
        return loaded
    except Exception as exc:
        logger.warning("Erreur de lecture config.json: %s", exc)
        return defaults


def save_config(cfg: dict[str, Any]) -> None:
    path = get_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    clean_cfg = {k: v for k, v in cfg.items() if k != "signaling_url"}
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(clean_cfg, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def format_bytes(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} o"
    if num_bytes < 1024**2:
        return f"{num_bytes / 1024:.1f} Ko"
    if num_bytes < 1024**3:
        return f"{num_bytes / (1024**2):.2f} Mo"
    return f"{num_bytes / (1024**3):.2f} Go"


def format_eta(seconds: Optional[float]) -> str:
    if seconds is None or seconds < 0:
        return "—"
    total = int(round(seconds))
    if total < 60:
        return f"{total} s"
    minutes, secs = divmod(total, 60)
    if minutes < 60:
        return f"{minutes}m {secs:02d}s"
    hours, mins = divmod(minutes, 60)
    return f"{hours}h {mins:02d}m"


def get_extension_dir() -> Path:
    """Localise (ou extrait de façon persistante) le dossier browser-extension/."""
    import shutil

    # 1) Dossier installé à côté de NetDrop.exe (Inno Setup)
    exe_ext = Path(sys.executable).resolve().parent / "browser-extension"
    if (exe_ext / "manifest.json").is_file():
        return exe_ext

    # 2) Mode développement
    dev_ext = Path(__file__).resolve().parent / "browser-extension"
    if (dev_ext / "manifest.json").is_file():
        return dev_ext

    # 3) Extrait depuis le bundle PyInstaller vers un dossier utilisateur persistant
    persistent = get_config_path().parent / "browser-extension"
    bundled = resource_path("browser-extension")
    if (bundled / "manifest.json").is_file():
        persistent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(bundled, persistent, dirs_exist_ok=True)
    return persistent


def open_file_default(target_path: str) -> None:
    path = Path(target_path)
    if not path.exists():
        return
    try:
        if sys.platform == "win32":
            os.startfile(str(path))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
    except Exception as exc:
        logger.warning("Impossible d'ouvrir le fichier %s: %s", target_path, exc)


def open_in_explorer(target_path: str) -> None:
    path = Path(target_path)
    if not path.exists():
        return
    try:
        if sys.platform == "win32":
            if path.is_file():
                subprocess.Popen(["explorer", "/select,", str(path)])
            else:
                os.startfile(str(path))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
    except Exception as exc:
        logger.warning("Impossible d'ouvrir %s: %s", target_path, exc)


def load_tray_image() -> Image.Image:
    png_path = resource_path("assets/netdrop.png")
    if png_path.exists():
        try:
            return Image.open(png_path).convert("RGBA")
        except Exception:
            pass
    # Secours si l'icône n'est pas trouvée
    img = Image.new("RGBA", (64, 64), (15, 23, 42, 255))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([4, 4, 60, 60], radius=14, outline=(56, 189, 248, 255), width=4)
    draw.ellipse([18, 22, 30, 34], fill=(34, 197, 94, 255))
    draw.ellipse([34, 30, 46, 42], fill=(59, 130, 246, 255))
    return img


# Classe de base combinant CustomTkinter et TkinterDnD si disponible
if HAS_DND and TkinterDnD is not None:
    class _BaseWindow(ctk.CTk, TkinterDnD.DnDWrapper):  # type: ignore[misc]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self.dnd_enabled = False
            try:
                self.TkdndVersion = TkinterDnD._require(self)
                self.dnd_enabled = True
            except Exception as exc:
                logger.warning("Glisser-déposer natif indisponible: %s", exc)
else:
    class _BaseWindow(ctk.CTk):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self.dnd_enabled = False


class TransferCard(ctk.CTkFrame):
    """Carte visuelle de progression pour un transfert (envoi ou réception) par PC."""

    def __init__(
        self,
        master: Any,
        transfer_id: str,
        direction: str,
        peer_id: str,
        peer_name: str,
        item_name: str,
        total_bytes: int,
        on_cancel: Any,
        on_dismiss: Any,
        on_pause: Any = None,
        on_resume: Any = None,
    ) -> None:
        super().__init__(
            master,
            fg_color=CARD_ALT,
            corner_radius=10,
            border_width=1,
            border_color=BORDER,
        )
        self.transfer_id = transfer_id
        self.direction = direction
        self.peer_id = peer_id
        self.peer_name = peer_name
        self.item_name = item_name
        self.saved_path = ""
        self._on_cancel = on_cancel
        self._on_dismiss = on_dismiss
        self._on_pause = on_pause
        self._on_resume = on_resume
        self._last_ui_update = 0.0
        self._last_status = ""
        self._cancelling = False
        self._paused = False
        self._toggle_busy = False

        self.grid_columnconfigure(0, weight=1)

        top = ctk.CTkFrame(self, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 4))
        top.grid_columnconfigure(0, weight=1)

        arrow = "↑ Vers" if direction == "send" else "↓ De"
        self.lbl_title = ctk.CTkLabel(
            top,
            text=f"{arrow} {peer_name}  •  {item_name}",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        )
        self.lbl_title.grid(row=0, column=0, sticky="w")

        self.lbl_status = ctk.CTkLabel(
            top,
            text="Connexion...",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=ORANGE,
        )
        self.lbl_status.grid(row=0, column=1, padx=(8, 0))

        self.progress = ctk.CTkProgressBar(
            self,
            height=10,
            corner_radius=5,
            fg_color="#0f172a",
            progress_color=ACCENT,
        )
        self.progress.set(0.0)
        self.progress.grid(row=1, column=0, sticky="ew", padx=12, pady=4)

        bottom = ctk.CTkFrame(self, fg_color="transparent")
        bottom.grid(row=2, column=0, sticky="ew", padx=12, pady=(2, 10))
        bottom.grid_columnconfigure(0, weight=1)

        self.lbl_meta = ctk.CTkLabel(
            bottom,
            text=f"0%  •  0 o / {format_bytes(total_bytes)}  •  0.00 Mo/s  •  ETA —",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_SECONDARY,
            anchor="w",
        )
        self.lbl_meta.grid(row=0, column=0, sticky="w")

        self.btn_open = ctk.CTkButton(
            bottom,
            text="Ouvrir",
            width=66,
            height=26,
            fg_color=CARD_BG,
            hover_color="#25344f",
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=11),
            command=lambda: open_in_explorer(self.saved_path),
        )

        self.btn_pause_resume = ctk.CTkButton(
            bottom,
            text="⏸ Pause",
            width=92,
            height=26,
            fg_color=CARD_BG,
            hover_color="#25344f",
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._handle_pause_resume_click,
        )

        self.btn_action = ctk.CTkButton(
            bottom,
            text="Annuler",
            width=84,
            height=26,
            fg_color="#7f1d1d",
            hover_color="#991b1b",
            font=ctk.CTkFont(size=11),
            command=self._handle_cancel_click,
        )
        self.btn_action.grid(row=0, column=2, padx=(6, 0))

    def _unlock_pause_toggle(self) -> None:
        self._toggle_busy = False
        try:
            if self.winfo_exists() and not self._cancelling and self._last_status in ("transferring", "paused"):
                self.btn_pause_resume.configure(state="normal")
        except Exception:
            pass

    def _handle_pause_resume_click(self) -> None:
        if self._toggle_busy or self._cancelling or self._last_status in ("completed", "cancelled", "failed"):
            return
        self._toggle_busy = True
        self.btn_pause_resume.configure(state="disabled")
        try:
            self.after(450, self._unlock_pause_toggle)
        except Exception:
            self._toggle_busy = False
        if self._paused:
            if self._on_resume is not None:
                self._on_resume(self.transfer_id)
        else:
            if self._on_pause is not None:
                self._on_pause(self.transfer_id)

    def _handle_cancel_click(self) -> None:
        if self._cancelling or self._last_status in ("completed", "cancelled", "failed"):
            return
        self._cancelling = True
        self._paused = False
        self.btn_pause_resume.grid_forget()
        self.lbl_status.configure(text="Annulation…", text_color=ORANGE)
        self.btn_action.configure(state="disabled", text="Annulation…")
        self._on_cancel(self.transfer_id)

    def update_state(self, event: dict[str, Any]) -> None:
        status = str(event.get("status") or "")
        now = time.monotonic()
        if status == "transferring" and self._last_status == "transferring" and (now - self._last_ui_update) < 0.18:
            return
        self._last_ui_update = now
        self._last_status = status

        progress = float(event.get("progress") or 0.0)
        transferred = int(event.get("transferred_bytes") or 0)
        total = int(event.get("total_bytes") or 0)
        speed = float(event.get("speed_mbps") or 0.0)
        eta = event.get("eta_seconds")
        error = str(event.get("error") or "")
        saved = str(event.get("saved_path") or "")
        transport = str(event.get("transport") or "")
        is_lan = transport == "lan_http"
        mode_prefix = "Local • " if is_lan else ""
        if saved:
            self.saved_path = saved

        animate_progress(self.progress, max(0.0, min(1.0, progress)), duration_ms=180)
        pct = int(round(progress * 100))

        if self._cancelling and status not in ("cancelled", "completed", "failed"):
            self.lbl_status.configure(text="Annulation…", text_color=ORANGE)
            return
        if status == "queued":
            self._paused = False
            self.btn_pause_resume.grid_forget()
            self.lbl_status.configure(text="En file d'attente", text_color=TEXT_SECONDARY)
            self.progress.configure(progress_color=GRAY)
            self.lbl_meta.configure(text=f"En attente d'envoi  •  {format_bytes(total)}")
        elif status == "connecting":
            self._paused = False
            self.btn_pause_resume.grid_forget()
            self.lbl_status.configure(text="Connexion P2P...", text_color=ORANGE)
            self.progress.configure(progress_color=ORANGE)
            self.lbl_meta.configure(text=f"0%  •  0 o / {format_bytes(total)}")
        elif status == "transferring":
            self._paused = False
            self.lbl_status.configure(text=f"{mode_prefix}En cours", text_color=CYAN)
            self.progress.configure(progress_color=CYAN if is_lan else ACCENT)
            self.lbl_meta.configure(
                text=f"{pct}%  •  {format_bytes(transferred)} / {format_bytes(total)}  •  "
                f"{speed:.2f} Mo/s  •  Restant : {format_eta(eta)}"
            )
            if self._on_pause is not None:
                self.btn_pause_resume.configure(
                    text="⏸ Pause",
                    fg_color=CARD_BG,
                    hover_color="#25344f",
                    border_width=1,
                    border_color=BORDER,
                    state=("disabled" if self._toggle_busy else "normal"),
                )
                self.btn_pause_resume.grid(row=0, column=1, padx=(6, 0))
        elif status == "paused":
            self._paused = True
            paused_by = str(event.get("paused_by") or "local")
            label_pause = "Mis en pause par l'autre appareil" if paused_by == "remote" else "En pause"
            self.lbl_status.configure(text=label_pause, text_color=ORANGE)
            self.progress.configure(progress_color=ORANGE)
            self.progress.set(max(0.0, min(1.0, progress)))
            self.lbl_meta.configure(
                text=f"{pct}%  •  {format_bytes(transferred)} / {format_bytes(total)}  •  0 Ko/s"
            )
            if self._on_resume is not None:
                self.btn_pause_resume.configure(
                    text="▶ Reprendre",
                    fg_color=ACCENT,
                    hover_color=ACCENT_HOVER,
                    border_width=0,
                    state=("disabled" if self._toggle_busy else "normal"),
                )
                self.btn_pause_resume.grid(row=0, column=1, padx=(6, 0))
        elif status == "reconnecting":
            self._paused = False
            self.btn_pause_resume.grid_forget()
            self.lbl_status.configure(text="Reprise...", text_color=ORANGE)
            self.progress.configure(progress_color=ORANGE)
            msg = error or "Reconnexion automatique en cours..."
            self.lbl_meta.configure(
                text=f"{pct}%  •  {format_bytes(transferred)} / {format_bytes(total)}  •  {msg}"
            )
        elif status == "completed":
            self._cancelling = False
            self._paused = False
            self.btn_pause_resume.grid_forget()
            self.lbl_status.configure(
                text=("Terminé ✓ (Local • SHA-256 OK)" if is_lan else "Terminé ✓ (SHA-256 OK)"),
                text_color=GREEN,
            )
            self.progress.configure(progress_color=GREEN)
            self.progress.set(1.0)
            avg_speed = float(event.get("avg_speed_mbps") or 0.0)
            dur = event.get("duration_seconds")
            if avg_speed > 0 and dur is not None:
                self.lbl_meta.configure(
                    text=f"100%  •  {format_bytes(total)} vérifiés (SHA-256)  •  {avg_speed:.2f} Mo/s ({float(dur):.1f} s)"
                )
            else:
                self.lbl_meta.configure(text=f"100%  •  {format_bytes(total)} vérifiés par SHA-256")
            if self.saved_path:
                self.btn_open.grid(row=0, column=1, padx=(6, 0))
            self.btn_action.configure(
                state="normal",
                text="Fermer",
                fg_color=CARD_BG,
                hover_color="#25344f",
                command=lambda: self._on_dismiss(self.transfer_id),
            )
        elif status == "cancelled":
            self._cancelling = False
            self._paused = False
            self.btn_pause_resume.grid_forget()
            cancelled_by = str(event.get("cancelled_by") or "")
            label_cancel = "Annulé par l'autre appareil" if cancelled_by == "remote" else "Transfert annulé"
            self.lbl_status.configure(text=label_cancel, text_color=GRAY)
            self.progress.configure(progress_color=GRAY)
            self.lbl_meta.configure(text=f"{label_cancel} à {pct}%")
            self.btn_action.configure(
                state="normal",
                text="Fermer",
                fg_color=CARD_BG,
                hover_color="#25344f",
                command=lambda: self._on_dismiss(self.transfer_id),
            )
        elif status == "failed":
            self._cancelling = False
            self._paused = False
            self.btn_pause_resume.grid_forget()
            self.lbl_status.configure(text="Échec", text_color=RED)
            self.progress.configure(progress_color=RED)
            self.lbl_meta.configure(text=error or "Erreur lors du transfert.")
            self.btn_action.configure(
                state="normal",
                text="Fermer",
                fg_color=CARD_BG,
                hover_color="#25344f",
                command=lambda: self._on_dismiss(self.transfer_id),
            )


    def set_peer_name(self, new_name: str) -> None:
        self.peer_name = new_name
        arrow = "↑ Vers" if self.direction == "send" else "↓ De"
        self.lbl_title.configure(text=f"{arrow} {new_name}  •  {self.item_name}")


class DownloadCard(ctk.CTkFrame):
    """Carte visuelle de progression pour un téléchargement vidéo ou fichier direct."""

    def __init__(
        self,
        master: Any,
        download_id: str,
        title: str,
        total_bytes: int,
        mode: str,
        on_cancel: Any,
        on_dismiss: Any,
        on_send_pc: Any,
        on_send_phone: Any,
        on_pause: Any = None,
        on_resume: Any = None,
        on_open_details: Any = None,
        on_refresh_link: Any = None,
    ) -> None:
        super().__init__(
            master,
            fg_color=CARD_ALT,
            corner_radius=10,
            border_width=1,
            border_color=BORDER,
        )
        self.download_id = download_id
        self.title_text = title
        self.saved_path = ""
        self.mode = mode
        self._on_cancel = on_cancel
        self._on_dismiss = on_dismiss
        self._on_send_pc = on_send_pc
        self._on_send_phone = on_send_phone
        self._on_pause = on_pause
        self._on_resume = on_resume
        self._on_open_details = on_open_details
        self._on_refresh_link = on_refresh_link
        self._last_ui_update = 0.0
        self._last_status = ""
        self._target_progress = 0.0
        self._display_progress = 0.0
        self._max_progress = 0.0
        self._max_percent = 0
        self._last_total_bytes = 0
        self._smooth_speed = 0.0
        self._last_nonzero_speed = 0.0
        self._last_nonzero_speed_at = 0.0
        self._last_text_update = 0.0
        self._anim_after_id: Optional[str] = None
        self._anim_active = False
        self._pulse_phase = 0.0

        self.grid_columnconfigure(0, weight=1)

        top = ctk.CTkFrame(self, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 4))
        top.grid_columnconfigure(0, weight=1)

        self.lbl_title = ctk.CTkLabel(
            top,
            text=f"↓  {title}",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        )
        self.lbl_title.grid(row=0, column=0, sticky="w")

        self.lbl_status = ctk.CTkLabel(
            top,
            text="Préparation...",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=ORANGE,
        )
        self.lbl_status.grid(row=0, column=1, padx=(8, 0))

        self.lbl_security_badge = ctk.CTkLabel(
            top,
            text="",
            font=ctk.CTkFont(size=10, weight="bold"),
            text_color=ORANGE,
        )
        self.lbl_security_badge.grid(row=0, column=2, padx=(8, 0))
        self.lbl_security_badge.grid_remove()

        self.progress = ctk.CTkProgressBar(
            self,
            height=10,
            corner_radius=5,
            fg_color="#0f172a",
            progress_color=ACCENT,
        )
        self.progress.set(0.0)
        self.progress.grid(row=1, column=0, sticky="ew", padx=12, pady=4)

        bottom = ctk.CTkFrame(self, fg_color="transparent")
        bottom.grid(row=2, column=0, sticky="ew", padx=12, pady=(2, 10))
        bottom.grid_columnconfigure(0, weight=1)

        size_hint = format_bytes(total_bytes) if total_bytes > 0 else "—"
        self.lbl_meta = ctk.CTkLabel(
            bottom,
            text=f"0%  •  0 o / {size_hint}  •  0.00 Mo/s  •  ETA —",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_SECONDARY,
            anchor="w",
        )
        self.lbl_meta.grid(row=0, column=0, sticky="w")

        self.actions_frame = ctk.CTkFrame(bottom, fg_color="transparent")
        self.actions_frame.grid(row=0, column=1, sticky="e")

        self.btn_open_file = ctk.CTkButton(
            self.actions_frame,
            text="Ouvrir le fichier",
            width=108,
            height=26,
            fg_color=CARD_BG,
            hover_color="#25344f",
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=11),
            command=lambda: open_file_default(self.saved_path),
        )

        self.btn_open_dir = ctk.CTkButton(
            self.actions_frame,
            text="Ouvrir le dossier",
            width=108,
            height=26,
            fg_color=CARD_BG,
            hover_color="#25344f",
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=11),
            command=lambda: open_in_explorer(self.saved_path),
        )

        self.btn_send_pc = ctk.CTkButton(
            self.actions_frame,
            text="Envoyer vers un appareil",
            width=156,
            height=26,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=lambda: self._on_send_pc(self.saved_path),
        )

        self.btn_send_phone = ctk.CTkButton(
            self.actions_frame,
            text="Téléphone",
            image=get_icon("smartphone", 13, TEXT_WHITE),
            compound="left",
            width=102,
            height=28,
            corner_radius=8,
            fg_color=CARD_BG,
            hover_color=HOVER_BG,
            border_width=1,
            border_color=BORDER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=lambda: self._on_send_phone(self.saved_path),
        )

        self.btn_details = ctk.CTkButton(
            self.actions_frame,
            text="Détails",
            width=62,
            height=26,
            fg_color=CARD_BG,
            hover_color="#25344f",
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=11),
            command=lambda: self._on_open_details(self.download_id) if self._on_open_details else None,
        )
        if self._on_open_details is not None:
            self.btn_details.pack(side="left", padx=(6, 0))

        self.btn_refresh_link = ctk.CTkButton(
            self.actions_frame,
            text="Rafraîchir le lien",
            width=114,
            height=26,
            fg_color="#78350F",
            hover_color="#92400E",
            border_width=1,
            border_color=ORANGE,
            text_color="#FDE68A",
            font=ctk.CTkFont(size=11, weight="bold"),
            command=lambda: self._on_refresh_link(self.download_id) if self._on_refresh_link else None,
        )

        self.btn_pause = ctk.CTkButton(
            self.actions_frame,
            text="Pause",
            width=66,
            height=26,
            fg_color=CARD_BG,
            hover_color="#25344f",
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=lambda: self._on_pause(self.download_id) if self._on_pause else None,
        )

        self.btn_resume = ctk.CTkButton(
            self.actions_frame,
            text="Reprendre",
            width=78,
            height=26,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=lambda: self._on_resume(self.download_id) if self._on_resume else None,
        )

        self.btn_action = ctk.CTkButton(
            self.actions_frame,
            text="Annuler",
            width=70,
            height=26,
            fg_color="#7f1d1d",
            hover_color="#991b1b",
            font=ctk.CTkFont(size=11),
            command=lambda: self._on_cancel(self.download_id),
        )
        self.btn_action.pack(side="left", padx=(6, 0))

        self.btn_delete_threat = ctk.CTkButton(
            self.actions_frame,
            text="Supprimer",
            width=82,
            height=26,
            fg_color="#991B1B",
            hover_color="#B91C1C",
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._delete_threat_file,
        )

    def _delete_threat_file(self) -> None:
        import shutil
        p = self.saved_path
        try:
            if p and os.path.exists(p):
                if os.path.isdir(p):
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    os.remove(p)
        except Exception:
            pass
        self.lbl_security_badge.configure(text="Fichier supprimé", text_color=TEXT_SECONDARY)
        self.lbl_security_badge.grid()
        self.lbl_status.configure(text="Fichier supprimé", text_color=TEXT_SECONDARY)
        self.btn_delete_threat.pack_forget()
        self.btn_open_file.configure(state="disabled")
        self.btn_send_pc.configure(state="disabled")
        self.btn_send_phone.configure(state="disabled")

    def set_security_status(self, status: str) -> None:
        st = str(status or "").strip().lower()
        if st == "scanning":
            self.lbl_security_badge.configure(text="Analyse de sécurité...", text_color=ORANGE)
            self.lbl_security_badge.grid()
            self.btn_delete_threat.pack_forget()
        elif st == "clean":
            self.lbl_security_badge.configure(text="Vérifié ✓", text_color=GREEN)
            self.lbl_security_badge.grid()
            self.btn_delete_threat.pack_forget()
        elif st == "threat":
            self.lbl_security_badge.configure(text="Menace détectée", text_color=RED)
            self.lbl_security_badge.grid()
            self.btn_open_file.configure(state="disabled")
            self.btn_send_pc.configure(state="disabled")
            self.btn_send_phone.configure(state="disabled")
            self.btn_delete_threat.pack(side="left", padx=(6, 0))
        else:
            self.lbl_security_badge.grid_remove()
            self.btn_delete_threat.pack_forget()

    def _mark_file_missing(self) -> None:
        try:
            self.lbl_status.configure(text=MISSING_FILE_TEXT, text_color=ORANGE)
            self.btn_open_file.configure(state="disabled")
            self.btn_open_dir.configure(state="disabled")
            self.btn_send_pc.configure(state="disabled")
            self.btn_send_phone.configure(state="disabled")
        except Exception:
            pass

    def _show_completed_buttons(self) -> None:
        self.btn_refresh_link.pack_forget()
        self.btn_pause.pack_forget()
        self.btn_resume.pack_forget()
        self.btn_action.pack_forget()
        exists = bool(self.saved_path and os.path.exists(self.saved_path))
        is_dir = bool(exists and os.path.isdir(self.saved_path))
        self.btn_open_file.configure(state="normal" if (exists and not is_dir) else "disabled")
        self.btn_open_dir.configure(state="normal" if exists else "disabled")
        self.btn_send_pc.configure(state="normal" if (exists and not is_dir) else "disabled")
        self.btn_send_phone.configure(state="normal" if (exists and not is_dir) else "disabled")
        if not is_dir:
            self.btn_open_file.pack(side="left", padx=(6, 0))
        else:
            self.btn_open_file.pack_forget()
        self.btn_open_dir.pack(side="left", padx=(6, 0))
        self.btn_send_pc.pack(side="left", padx=(6, 0))
        self.btn_send_phone.pack(side="left", padx=(6, 0))
        self.btn_action.configure(
            text="×",
            width=30,
            fg_color=CARD_BG,
            hover_color="#25344f",
            command=lambda: self._on_dismiss(self.download_id),
        )
        self.btn_action.pack(side="left", padx=(6, 0))
        if not exists:
            self.lbl_status.configure(text=MISSING_FILE_TEXT, text_color=ORANGE)
        elif not is_dir:
            attach_file_drag_source(
                [self, self.lbl_title, self.lbl_meta, self.lbl_status],
                path_getter=lambda: self.saved_path,
                on_missing=self._mark_file_missing,
                tooltip_text="Glisser pour partager ou déplacer ce fichier",
            )

    def _start_progress_anim(self) -> None:
        if self._anim_active or not self.winfo_exists():
            return
        self._anim_active = True
        self._animate_progress()

    def _stop_progress_anim(self) -> None:
        self._anim_active = False
        if self._anim_after_id is not None:
            try:
                self.after_cancel(self._anim_after_id)
            except Exception:
                pass
            self._anim_after_id = None

    def _animate_progress(self) -> None:
        self._anim_after_id = None
        if not self._anim_active or not self.winfo_exists():
            self._anim_active = False
            return
        if self._last_status in ("merging", "converting"):
            import math
            self._pulse_phase += 0.18
            val = 0.94 + 0.045 * (0.5 + 0.5 * math.sin(self._pulse_phase))
            self._display_progress = val
            self.progress.set(val)
        else:
            diff = self._target_progress - self._display_progress
            if diff < 0:
                self._display_progress = self._target_progress
            elif diff > 0:
                if abs(diff) < 0.002:
                    self._display_progress = self._target_progress
                else:
                    self._display_progress = max(self._display_progress, self._display_progress + diff * 0.22)
            max_cap = 0.99 if self._last_status == "downloading" else 1.0
            self._display_progress = min(max_cap, max(0.0, self._display_progress))
            self.progress.set(self._display_progress)
        self._anim_after_id = self.after(33, self._animate_progress)

    def destroy(self) -> None:
        self._stop_progress_anim()
        super().destroy()

    def update_state(self, event: dict[str, Any]) -> None:
        status = str(event.get("status") or "")
        now = time.monotonic()
        if status == "downloading" and self._last_status == "downloading" and (now - self._last_ui_update) < 0.05:
            return
        self._last_ui_update = now
        self._last_status = status

        title = str(event.get("title") or "")
        if title and title != self.title_text:
            self.title_text = title
            self.lbl_title.configure(text=f"↓  {title}")

        raw_progress = max(0.0, min(1.0, float(event.get("progress") or 0.0)))
        downloaded = int(event.get("downloaded_bytes") or 0)
        total = int(event.get("total_bytes") or 0)
        mode = str(event.get("mode") or self.mode)
        self.mode = mode
        is_torrent = (mode == "torrent")
        if is_torrent:
            # Source de vérité absolue pour les torrents : (done_bytes / total_bytes)
            if status == "completed" and total > 0:
                progress = 1.0
            elif total > 0:
                progress = max(0.0, min(1.0, max(0, min(downloaded, total)) / float(total)))
            else:
                progress = 0.0
            self._max_progress = progress
        elif status == "queued" or (status == "cancelled"):
            self._max_progress = 0.0
            self._max_percent = 0
            self._last_total_bytes = 0
            self._display_progress = 0.0
            progress = min(0.99, raw_progress)
        elif status == "completed":
            progress = 1.0
            self._max_progress = 1.0
        elif status in ("downloading", "merging", "converting"):
            if status == "downloading" and total > 0:
                if (self._last_total_bytes == 0 and self._max_progress > 0.5) or (
                    self._last_total_bytes > 0 and total > self._last_total_bytes * 1.5
                ):
                    self._max_progress = 0.0
                    self._max_percent = 0
                    self._display_progress = 0.0
                    self._last_text_update = 0.0
            if total > 0:
                self._last_total_bytes = total
            progress = min(0.99, max(self._max_progress, min(0.99, raw_progress)))
            self._max_progress = progress
        else:
            progress = min(0.99, max(self._max_progress, raw_progress))
        raw_speed = float(event.get("speed_mbps") or 0.0)
        if raw_speed > 0:
            self._smooth_speed = raw_speed if self._smooth_speed <= 0 else (0.35 * raw_speed + 0.65 * self._smooth_speed)
            self._last_nonzero_speed = self._smooth_speed
            self._last_nonzero_speed_at = now
            speed = self._smooth_speed
        elif status == "downloading" and self._last_nonzero_speed > 0.0 and (now - self._last_nonzero_speed_at) < 1.5:
            speed = self._last_nonzero_speed
        else:
            speed = self._smooth_speed if status == "downloading" else raw_speed
        eta = event.get("eta_seconds")
        error = str(event.get("error") or "")
        saved = str(event.get("saved_path") or "")
        if saved:
            self.saved_path = saved

        self._target_progress = progress
        pct_float = max(0.0, min(100.0, progress * 100.0))
        if is_torrent:
            pct = 100 if (status == "completed" and total > 0) else (0 if total <= 0 else int(pct_float if pct_float >= 10 else round(pct_float)))
            self._max_percent = pct
            pct_str = "100%" if (status == "completed" and total > 0) else ("0%" if total <= 0 else (f"{pct_float:.1f}%".replace(".", ",") if pct_float < 10.0 else f"{int(pct_float)}%"))
        else:
            raw_pct = int(round(pct_float))
            if status in ("downloading", "merging", "converting"):
                pct = min(99, max(self._max_percent, raw_pct))
                self._max_percent = pct
            elif status == "completed":
                pct = 100
                self._max_percent = 100
            else:
                pct = min(99, raw_pct)
            pct_str = f"{pct}%"
        mode_tag = "Multi-connexions • " if mode in ("direct_multi", "hls") else ""

        if status == "queued":
            self._stop_progress_anim()
            self._display_progress = 0.0
            self.progress.set(0.0)
            self.lbl_status.configure(text="En file d'attente", text_color=TEXT_SECONDARY)
            self.progress.configure(progress_color=GRAY)
            self.lbl_meta.configure(text="Ajouté (« Plus tard ») — prêt à démarrer.")
            self.btn_resume.configure(text="Démarrer")
            self.btn_resume.pack(side="left", padx=(6, 0), before=self.btn_action)
        elif status == "paused":
            self._stop_progress_anim()
            self.btn_pause.pack_forget()
            self.lbl_status.configure(text="En pause", text_color=ORANGE)
            self.progress.configure(progress_color=ORANGE)
            self.lbl_meta.configure(text="Téléchargement en pause — reprenez quand vous voulez.")
            if self._on_refresh_link is not None:
                self.btn_refresh_link.pack(side="left", padx=(6, 0), before=self.btn_action)
            self.btn_resume.configure(text="Reprendre")
            self.btn_resume.pack(side="left", padx=(6, 0), before=self.btn_action)
        elif status == "link_expired":
            self._stop_progress_anim()
            self.lbl_status.configure(text="Lien expiré", text_color=ORANGE)
            self.progress.configure(progress_color=ORANGE)
            self.lbl_meta.configure(text="Lien expiré — cliquez sur Rafraîchir le lien")
            if self._on_refresh_link is not None:
                self.btn_refresh_link.pack(side="left", padx=(6, 0), before=self.btn_action)
            self.btn_resume.configure(text="Reprendre")
            self.btn_resume.pack(side="left", padx=(6, 0), before=self.btn_action)
        elif status == "starting":
            self.btn_refresh_link.pack_forget()
            self.btn_resume.pack_forget()
            if mode == "torrent" and self._on_pause is not None:
                self.btn_pause.pack(side="left", padx=(6, 0), before=self.btn_action)
            else:
                self.btn_pause.pack_forget()
            self._smooth_speed = 0.0
            self.lbl_status.configure(text="Démarrage...", text_color=ORANGE)
            self.progress.configure(progress_color=ORANGE)
            self.lbl_meta.configure(text=f"{mode_tag}Connexion à la source...")
            self._start_progress_anim()
        elif status == "downloading":
            self.btn_resume.pack_forget()
            if mode == "torrent" and self._on_pause is not None:
                self.btn_pause.pack(side="left", padx=(6, 0), before=self.btn_action)
            else:
                self.btn_pause.pack_forget()
            if mode == "torrent":
                self.lbl_status.configure(text="Torrent • Téléchargement", text_color=CYAN)
            else:
                self.lbl_status.configure(text=f"{mode_tag}Téléchargement", text_color=CYAN)
            self.progress.configure(progress_color=ACCENT)
            if self._last_text_update == 0.0 or (now - self._last_text_update) >= 0.5:
                self._last_text_update = now
                total_txt = format_bytes(total) if total > 0 else "—"
                if mode == "torrent":
                    ul_kbps = float(event.get("upload_kbps") or 0.0)
                    seeds = int(event.get("num_seeds") or 0)
                    peers = int(event.get("num_peers") or 0)
                    self.lbl_meta.configure(
                        text=f"{pct_str}  •  {format_bytes(downloaded)} / {total_txt}  •  "
                        f"↓ {speed:.2f} Mo/s  •  ↑ {ul_kbps:.0f} Ko/s  •  "
                        f"{seeds} sources • {peers} pairs  •  Restant : {format_eta(eta)}"
                    )
                else:
                    self.lbl_meta.configure(
                        text=f"{pct_str}  •  {format_bytes(downloaded)} / {total_txt}  •  "
                        f"{speed:.2f} Mo/s  •  Restant : {format_eta(eta)}"
                    )
            self._start_progress_anim()
        elif status == "merging":
            self.lbl_status.configure(text="Finalisation / Fusion...", text_color=ORANGE)
            self.progress.configure(progress_color=ORANGE)
            self.lbl_meta.configure(text="Assemblage et optimisation MP4 (faststart)...")
            self._start_progress_anim()
        elif status == "converting":
            self.lbl_status.configure(text="Conversion H.264/AAC...", text_color=ORANGE)
            self.progress.configure(progress_color=ORANGE)
            self.lbl_meta.configure(text="Conversion audio/vidéo H.264/AAC...")
            self._start_progress_anim()
        elif status == "completed":
            self._stop_progress_anim()
            self._target_progress = 1.0
            self._display_progress = 1.0
            self.lbl_status.configure(text="Terminé ✓", text_color=GREEN)
            self.progress.configure(progress_color=GREEN)
            self.progress.set(1.0)
            self.lbl_meta.configure(text=f"100%  •  {format_bytes(total)}  •  Enregistré dans {Path(self.saved_path).parent.name}")
            if self.saved_path:
                self._show_completed_buttons()
        elif status == "cancelled":
            self._stop_progress_anim()
            self.btn_pause.pack_forget()
            self.lbl_status.configure(text="Annulé", text_color=GRAY)
            self.progress.configure(progress_color=GRAY)
            self.lbl_meta.configure(text="Téléchargement annulé par l'utilisateur.")
            self.btn_action.configure(
                text="Fermer",
                width=70,
                fg_color=CARD_BG,
                hover_color="#25344f",
                command=lambda: self._on_dismiss(self.download_id),
            )
        elif status == "error":
            self._stop_progress_anim()
            self.btn_pause.pack_forget()
            self.lbl_status.configure(text="Erreur", text_color=RED)
            self.progress.configure(progress_color=RED)
            self.lbl_meta.configure(text=error or "Erreur lors du téléchargement.")
            self.btn_action.configure(
                text="Fermer",
                width=70,
                fg_color=CARD_BG,
                hover_color="#25344f",
                command=lambda: self._on_dismiss(self.download_id),
            )


class UpdateDialog(ctk.CTkToplevel):
    """Fenêtre modale moderne intégrée pour afficher les notes de version et suivre la mise à jour."""

    def __init__(
        self,
        master: Any,
        release: dict[str, Any],
        current_version: str,
        on_update_now: Any,
        on_close: Any,
    ) -> None:
        super().__init__(master)
        self._on_update_now = on_update_now
        self._on_close = on_close

        version = str(release.get("version") or "?")
        size_bytes = int(release.get("asset_size") or 0)
        notes = str(release.get("notes") or "").strip() or "Aucune note de version fournie."
        size_label = f"  •  {format_bytes(size_bytes)}" if size_bytes > 0 else ""

        self.title(f"Mise à jour NetDrop v{version}")
        self.geometry("520x420")
        self.minsize(460, 360)
        self.configure(fg_color=SURFACE)
        self.transient(master)
        apply_windows11_dwm(self)
        fade_in_window(self, duration_ms=140)
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        ctk.CTkLabel(
            self,
            text=f"Nouvelle version disponible : v{version}",
            font=ctk.CTkFont(size=18, weight="bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=0, sticky="w", padx=22, pady=(20, 2))

        ctk.CTkLabel(
            self,
            text=f"Installée : v{current_version}  →  Nouvelle : v{version}{size_label}",
            font=ctk.CTkFont(size=12),
            text_color=CYAN,
            anchor="w",
        ).grid(row=1, column=0, sticky="w", padx=22, pady=(0, 12))

        self.txt_notes = ctk.CTkTextbox(
            self,
            fg_color=CARD_BG,
            border_width=1,
            border_color=BORDER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=12),
            wrap="word",
        )
        self.txt_notes.insert("1.0", notes)
        self.txt_notes.configure(state="disabled")
        self.txt_notes.grid(row=2, column=0, sticky="nsew", padx=22, pady=(0, 12))

        self.progress = ctk.CTkProgressBar(
            self,
            height=10,
            corner_radius=5,
            fg_color="#0f172a",
            progress_color=GREEN,
        )
        self.progress.set(0.0)
        self.progress.grid(row=3, column=0, sticky="ew", padx=22, pady=(0, 4))

        init_status = (
            "Prêt à télécharger l'image disque .dmg dans Téléchargements."
            if sys.platform == "darwin"
            else "Prêt à télécharger et installer directement dans NetDrop."
        )
        self.lbl_status = ctk.CTkLabel(
            self,
            text=init_status,
            font=ctk.CTkFont(size=11),
            text_color=TEXT_SECONDARY,
            anchor="w",
        )
        self.lbl_status.grid(row=4, column=0, sticky="w", padx=22, pady=(0, 12))

        btn_row = ctk.CTkFrame(self, fg_color="transparent")
        btn_row.grid(row=5, column=0, sticky="e", padx=22, pady=(0, 18))

        self.btn_later = ctk.CTkButton(
            btn_row,
            text="Plus tard",
            width=104,
            height=40,
            corner_radius=10,
            fg_color=CARD_ALT,
            hover_color=HOVER_BG,
            border_width=1,
            border_color=BORDER,
            text_color=TEXT_PRIMARY,
            command=self._handle_close,
        )
        self.btn_later.grid(row=0, column=0, padx=(0, 8))

        self.btn_update = ctk.CTkButton(
            btn_row,
            text="Mettre à jour maintenant",
            image=get_icon("update", 15, TEXT_WHITE),
            compound="left",
            width=210,
            height=40,
            corner_radius=10,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color=TEXT_WHITE,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._on_update_now,
        )
        self.btn_update.grid(row=0, column=1)

        self.protocol("WM_DELETE_WINDOW", self._handle_close)

    def _handle_close(self) -> None:
        try:
            self._on_close()
        finally:
            self.destroy()

    def set_progress(self, downloaded: int, total: int, pct: int) -> None:
        frac = (downloaded / total) if total > 0 else 0.0
        self.progress.set(max(0.0, min(1.0, frac)))
        if total > 0:
            self.lbl_status.configure(
                text=f"Téléchargement : {pct}%  ({format_bytes(downloaded)} / {format_bytes(total)})",
                text_color=CYAN,
            )
        else:
            self.lbl_status.configure(
                text=f"Téléchargement : {format_bytes(downloaded)}",
                text_color=CYAN,
            )
        self.btn_update.configure(state="disabled", text=f"Téléchargement {pct}%...")

    def set_status(self, text: str, color: str = TEXT_SECONDARY, busy: bool = False, btn_text: str = "Mettre à jour maintenant") -> None:
        self.lbl_status.configure(text=text, text_color=color)
        self.btn_update.configure(state="disabled" if busy else "normal", text=btn_text)


class SidebarTabView:
    """Gestionnaire d'onglets latéral (sidebar fixe 220px) compatible avec l'API CTkTabview."""

    def __init__(self, nav_parent: Any, content_parent: Any, footer_parent: Optional[Any] = None) -> None:
        self._nav_parent = nav_parent
        self._content_parent = content_parent
        self._footer_parent = footer_parent
        self._tab_dict: dict[str, ctk.CTkFrame] = {}
        self._items: dict[str, tuple[ctk.CTkFrame, ctk.CTkFrame, ctk.CTkButton, str]] = {}
        self._visible_nav_names: list[str] = []
        self._nav_row_indices: dict[str, int] = {}
        self._hidden_tabs: set[str] = set()
        self._current: str = ""
        self._command: Optional[Any] = None
        self._row_idx = 0
        self._slide_indicator = ctk.CTkFrame(
            self._nav_parent, width=3, height=24, corner_radius=2, fg_color=ACCENT_LIGHT
        )

    def get_visible_nav_names(self) -> list[str]:
        return list(self._visible_nav_names)

    def add(self, name: str, icon_name: str = "monitor", footer: bool = False, show_in_sidebar: bool = True) -> ctk.CTkFrame:
        frame = ctk.CTkFrame(self._content_parent, fg_color=BG_DARK, corner_radius=0)
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(0, weight=1)
        self._tab_dict[name] = frame

        if not show_in_sidebar:
            self._hidden_tabs.add(name)
            if not self._current:
                self.set(name, trigger=False)
            return frame

        parent = self._footer_parent if (footer and self._footer_parent is not None) else self._nav_parent
        row_box = ctk.CTkFrame(parent, fg_color="transparent", corner_radius=10, height=40)
        if footer and self._footer_parent is not None:
            row_box.pack(fill="x", padx=12, pady=(0, 6))
        else:
            row_box.grid(row=self._row_idx, column=0, sticky="ew", padx=12, pady=2)
            self._nav_row_indices[name] = self._row_idx
            self._row_idx += 1
            self._visible_nav_names.append(name)
        row_box.grid_columnconfigure(1, weight=1)
        row_box.grid_propagate(False)

        indicator = ctk.CTkFrame(row_box, width=3, height=22, corner_radius=2, fg_color="transparent")
        indicator.grid(row=0, column=0, padx=(4, 2), pady=9)

        btn = ctk.CTkButton(
            row_box,
            text=f"  {name}",
            image=get_icon(icon_name, 17, TEXT_SECONDARY),
            compound="left",
            anchor="w",
            height=38,
            corner_radius=9,
            fg_color="transparent",
            hover_color=HOVER_BG,
            text_color=TEXT_SECONDARY,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="normal"),
            command=lambda n=name: self.set(n),
        )
        btn.grid(row=0, column=1, sticky="ew", padx=(0, 4), pady=1)
        animate_hover_color(
            row_box,
            SIDEBAR_BG,
            HOVER_BG,
            duration_ms=140,
            is_active_cb=lambda n=name: self._current == n,
        )

        self._items[name] = (row_box, indicator, btn, icon_name)
        if not self._current:
            self.set(name, trigger=False)
        return frame

    def configure(self, command: Optional[Any] = None) -> None:
        if command is not None:
            self._command = command

    def get(self) -> str:
        return self._current

    def set(self, name: str, trigger: bool = True) -> None:
        if name not in self._tab_dict:
            return
        self._current = name
        highlight_name = "Envoyer" if (name in self._hidden_tabs and "Envoyer" in self._items) else name
        slide_target_y: Optional[float] = None
        for tname, frame in self._tab_dict.items():
            if tname == name:
                frame.grid(row=0, column=0, sticky="nsew")
            else:
                frame.grid_forget()
            item = self._items.get(tname)
            if item is None:
                continue
            row_box, indicator, btn, icon_name = item
            is_nav_item = tname in self._nav_row_indices
            if tname == highlight_name:
                row_box.configure(fg_color=ACCENT_SUBTLE, border_width=1, border_color=BORDER_LIGHT_TOP)
                if is_nav_item:
                    indicator.configure(fg_color="transparent")
                    try:
                        mapped_y = int(row_box.winfo_y())
                    except Exception:
                        mapped_y = 0
                    row_idx = self._nav_row_indices[tname]
                    slide_target_y = float(mapped_y + 8 if mapped_y > 0 else (row_idx * 44 + 10))
                else:
                    indicator.configure(fg_color=ACCENT_LIGHT)
                btn.configure(
                    fg_color="transparent",
                    hover_color=ACCENT_SUBTLE,
                    text_color=TEXT_PRIMARY,
                    image=get_accent_icon(icon_name, 17, glow=True),
                    font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
                )
            else:
                row_box.configure(fg_color="transparent", border_width=0)
                indicator.configure(fg_color="transparent")
                btn.configure(
                    fg_color="transparent",
                    hover_color=HOVER_BG,
                    text_color=TEXT_SECONDARY,
                    image=get_icon(icon_name, 17, TEXT_SECONDARY),
                    font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="normal"),
                )
        if slide_target_y is not None:
            animate_slide_indicator(self._slide_indicator, slide_target_y, duration_ms=180, x=15)
        else:
            try:
                self._slide_indicator.place_forget()
            except Exception:
                pass
        if trigger and self._command is not None:
            try:
                self._command()
            except Exception as exc:
                logger.debug("SidebarTabView command error: %s", exc)


class NetDropApp(_BaseWindow):
    """Fenêtre principale CustomTkinter de NetDrop."""

    def __init__(self, start_minimized_cli: bool = False) -> None:
        super().__init__()

        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")
        ensure_permanent_ca_bundle()

        self.config_data = load_config()
        set_animations_enabled(bool(self.config_data.get("ui_animations_enabled", True)))
        self._start_hidden = bool(start_minimized_cli or self.config_data.get("start_minimized", False))
        if self._start_hidden and sys.platform == "win32":
            # Masquer immédiatement avant la construction pour éviter tout flash de fenêtre au démarrage
            self.withdraw()

        self.selected_paths: list[str] = []
        self.phone_selected_paths: list[str] = []
        self.peer_online: dict[str, bool] = {}
        self.peer_types: dict[str, str] = {}
        self.lan_peers: dict[str, dict[str, Any]] = {}
        self.nearby_devices: dict[str, dict[str, Any]] = {}
        self._lan_ip_display: str = ""
        self.peer_checkbox_vars: dict[str, tk.BooleanVar] = {}
        self.phone_checkbox_vars: dict[str, tk.BooleanVar] = {}
        self.peer_status_widgets: dict[str, tuple[ctk.CTkLabel, ctk.CTkLabel]] = {}
        self.peer_explore_buttons: dict[str, ctk.CTkButton] = {}
        self.phone_status_widgets: dict[str, tuple[ctk.CTkLabel, ctk.CTkLabel]] = {}
        self.device_status_dots: dict[str, tuple[ctk.CTkLabel, ctk.CTkLabel]] = {}
        self.transfer_cards: dict[str, TransferCard] = {}
        self.phone_transfer_cards: dict[str, TransferCard] = {}
        self.download_cards: dict[str, DownloadCard] = {}
        self.progress_dialogs: dict[str, DownloadProgressDialog] = {}
        self._active_info_dialogs: dict[str, DownloadInfoDialog] = {}
        self._dl_completion_opts: dict[str, dict[str, Any]] = {}
        self._dl_last_events: dict[str, dict[str, Any]] = {}
        self._dl_analysis: Optional[dict[str, Any]] = None
        self._dl_quality_map: dict[str, dict[str, Any]] = {}
        self._dl_analyzing = False
        self._checking_video_engine = False
        self._remote_dl_sendback: dict[str, dict[str, str]] = {}
        self.event_queue: queue.Queue[dict[str, Any]] = queue.Queue()
        self._tray_icon: Any = None
        self._quitting = False
        self._checking_update = False
        self._downloading_update = False
        self._latest_release: Optional[dict[str, Any]] = None
        self._downloaded_update_path: Optional[Path] = None
        self._update_dialog: Optional[UpdateDialog] = None
        self._license_dialog: Optional[LicenseDialog] = None
        self._trial_banner_dismissed: bool = False
        self.license_manager = LicenseManager(
            device_id=self.config_data["device_id"],
            device_name=str(self.config_data.get("device_name") or ""),
            state_path=get_config_path().parent / "license_state.json",
        )
        self._checking_vpn = False
        self._configuring_firewall = False
        self._active_vpns: list[dict[str, str]] = []
        self._peer_allow_vars: dict[str, tk.BooleanVar] = {}
        self._explorer_peer_id: str = ""
        self._explorer_peer_label_map: dict[str, str] = {}
        self._explorer_current_path: Optional[str] = None
        self._explorer_parent_path: Optional[str] = None
        self._explorer_allow_delete: bool = False
        self._explorer_entries: list[dict[str, Any]] = []
        self._explorer_selected: Optional[dict[str, Any]] = None
        self._explorer_row_frames: dict[str, ctk.CTkFrame] = {}
        self._explorer_busy: bool = False
        self._explorer_tracked_transfers: set[str] = set()
        self._explorer_upload_target: dict[str, tuple[str, str]] = {}
        self._last_fs_notify_at: float = 0.0

        self.title(f"NetDrop v{APP_VERSION} — Transfert P2P Direct")
        self.geometry("1160x760")
        self.minsize(960, 640)
        self.configure(fg_color=BG_DARK)

        if sys.platform == "win32":
            ico_path = resource_path("assets/netdrop.ico")
            if ico_path.exists():
                try:
                    self.iconbitmap(str(ico_path))
                except Exception:
                    pass

        self._build_ui()
        self._refresh_peer_lists()
        self._refresh_license_ui()
        if sys.platform == "win32":
            self.after(20, lambda: apply_windows11_dwm(self, border_hex=BORDER))

        # Démarrage du moteur P2P WebRTC
        peer_ids = [p["id"] for p in self.config_data.get("peers", []) if isinstance(p, dict) and p.get("id")]
        allowed_peers = [
            p["id"]
            for p in self.config_data.get("peers", [])
            if isinstance(p, dict) and p.get("id") and p.get("allow_explore", False)
        ]
        self.engine = P2PEngine(
            device_id=self.config_data["device_id"],
            device_name=self.config_data["device_name"],
            signaling_url=_INTERNAL_SIGNALING_URL,
            receive_dir=self.config_data["receive_dir"],
            peers=peer_ids,
            stun_servers=self.config_data.get("stun_servers", DEFAULT_STUN_SERVERS),
            auto_disable_vpn=bool(self.config_data.get("auto_disable_vpn", False)),
            remote_access_enabled=bool(self.config_data.get("remote_access_enabled", False)),
            remote_allow_delete=bool(self.config_data.get("remote_allow_delete", False)),
            remote_notify_access=bool(self.config_data.get("remote_notify_access", True)),
            shared_roots=list(self.config_data.get("shared_roots", [])),
            remote_allowed_peers=allowed_peers,
            app_version=APP_VERSION,
            on_event=self.event_queue.put,
        )
        self.engine.start()
        self.downloader = DownloadManager(on_event=self._on_downloader_event)
        self.downloader.set_direct_connections(self.config_data.get("direct_download_connections", "auto"))
        self.downloader.set_cookies_config(
            str(self.config_data.get("yt_cookies_mode") or "none"),
            str(self.config_data.get("yt_cookies_file") or ""),
        )
        if not hasattr(self, "torrent_engine"):
            tor_port = int(self.config_data.get("torrent_listen_port") or 0)
            if not is_valid_torrent_listen_port(tor_port):
                tor_port = generate_high_random_port()
                self.config_data["torrent_listen_port"] = tor_port
                save_config(self.config_data)
            self.torrent_engine = TorrentEngine(
                on_event=self._on_downloader_event,
                stop_seeding_on_complete=bool(self.config_data.get("torrent_stop_seeding", True)),
                listen_port=tor_port,
            )
            self.after(1500, self._restore_saved_torrents_async)
        self.browser_bridge = BrowserBridgeServer(app_version=APP_VERSION, on_enqueue=self.event_queue.put)
        bridge_ok = self.browser_bridge.start()
        self._refresh_bridge_status_ui(bridge_ok)
        self._verify_browser_bridge_async()

        # Icône dans la barre des tâches Windows (System Tray)
        self._setup_tray()

        self.protocol("WM_DELETE_WINDOW", self._on_close_requested)
        self.after(50, self._poll_engine_events)
        self.after(1200, self._check_vpn_async)
        self.after(1800, self._check_firewall_async)
        self.after(2000, lambda: self._check_for_updates(manual=False))
        self.after(1500, self._schedule_license_sync_startup)
        self.after(6000, self._schedule_silent_engine_update_check)

        if self._start_hidden:
            self.after(50, self._hide_to_tray)
        else:
            self.after(0, self._maximize_window)

    # ------------------------------------------------------------------
    # Construction de l'interface
    # ------------------------------------------------------------------

    def _build_section_header(self, parent: Any, title: str, subtitle: str, row: int = 0) -> ctk.CTkFrame:
        hdr = ctk.CTkFrame(parent, fg_color="transparent")
        hdr.grid(row=row, column=0, columnspan=2, sticky="ew", pady=(0, 14))
        hdr.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            hdr,
            text=title,
            font=ctk.CTkFont(family=FONT_FAMILY, size=22, weight="bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            hdr,
            text=subtitle,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12),
            text_color=TEXT_SECONDARY,
            anchor="w",
        ).grid(row=1, column=0, sticky="w", pady=(2, 0))
        return hdr

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=0, minsize=220)
        self.grid_columnconfigure(1, weight=0, minsize=1)
        self.grid_columnconfigure(2, weight=1)
        self.grid_rowconfigure(0, weight=1)

        # Barre latérale fixe (220px) effet verre dépoli sombre
        self.sidebar = ctk.CTkFrame(
            self,
            fg_color=SIDEBAR_BG,
            corner_radius=0,
            width=220,
        )
        self.sidebar.grid(row=0, column=0, sticky="nsew")
        self.sidebar.grid_propagate(False)
        self.sidebar.grid_columnconfigure(0, weight=1)
        self.sidebar.grid_rowconfigure(2, weight=1)

        # Séparateur vertical subtil 1px
        ctk.CTkFrame(self, fg_color=BORDER, width=1, corner_radius=0).grid(row=0, column=1, sticky="ns")

        # En-tête de la sidebar : logo + nom + badge version discret
        brand_frame = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        brand_frame.grid(row=0, column=0, sticky="ew", padx=18, pady=(20, 18))
        brand_frame.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            brand_frame,
            text="",
            image=get_icon("logo", 28, ACCENT),
        ).grid(row=0, column=0, rowspan=2, padx=(0, 10), sticky="w")

        ctk.CTkLabel(
            brand_frame,
            text="NetDrop",
            font=ctk.CTkFont(family=FONT_FAMILY, size=17, weight="bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=1, sticky="w")

        ver_badge = ctk.CTkLabel(
            brand_frame,
            text=f"v{APP_VERSION}",
            font=ctk.CTkFont(family=FONT_FAMILY, size=10, weight="bold"),
            text_color=TEXT_SECONDARY,
            fg_color=CARD_ALT,
            corner_radius=6,
            padx=7,
            pady=1,
        )
        ver_badge.grid(row=1, column=1, sticky="w", pady=(1, 0))

        # Menu de navigation principal
        nav_label = ctk.CTkLabel(
            self.sidebar,
            text="NAVIGATION",
            font=ctk.CTkFont(family=FONT_FAMILY, size=10, weight="bold"),
            text_color=TEXT_MUTED,
            anchor="w",
        )
        nav_label.grid(row=1, column=0, sticky="w", padx=22, pady=(0, 6))

        self.sidebar_nav = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        self.sidebar_nav.grid(row=2, column=0, sticky="new")
        self.sidebar_nav.grid_columnconfigure(0, weight=1)

        # Pied de sidebar : Paramètres, badge MAJ discret & pastille statut serveur
        sidebar_footer = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        sidebar_footer.grid(row=3, column=0, sticky="ew", pady=(8, 16))
        sidebar_footer.grid_columnconfigure(0, weight=1)

        ctk.CTkFrame(sidebar_footer, fg_color=BORDER, height=1, corner_radius=0).pack(fill="x", padx=16, pady=(0, 10))

        settings_slot = ctk.CTkFrame(sidebar_footer, fg_color="transparent")
        settings_slot.pack(fill="x")

        self.btn_sidebar_license = ctk.CTkButton(
            sidebar_footer,
            text="Essai Pro",
            image=get_icon("crown", 14, ORANGE),
            compound="left",
            height=34,
            corner_radius=9,
            fg_color=ACCENT_SUBTLE,
            hover_color=HOVER_BG,
            border_width=1,
            border_color=BORDER_HOVER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            command=lambda: self._open_license_dialog(),
        )
        self.btn_sidebar_license.pack(fill="x", padx=14, pady=(4, 4))

        self.btn_header_update = ctk.CTkButton(
            sidebar_footer,
            text=f"v{APP_VERSION} • MAJ",
            image=get_icon("update", 14, TEXT_SECONDARY),
            compound="left",
            height=34,
            corner_radius=9,
            fg_color=CARD_ALT,
            hover_color=HOVER_BG,
            border_width=1,
            border_color=BORDER,
            text_color=TEXT_SECONDARY,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            command=self._on_header_update_clicked,
        )
        self.btn_header_update.pack(fill="x", padx=14, pady=(4, 8))

        status_pill = ctk.CTkFrame(
            sidebar_footer,
            fg_color=INPUT_BG,
            corner_radius=10,
            border_width=1,
            border_color=BORDER,
        )
        status_pill.pack(fill="x", padx=14)

        self.sig_dot = ctk.CTkLabel(
            status_pill,
            text="●",
            font=ctk.CTkFont(size=12),
            text_color=ORANGE,
        )
        self.sig_dot.grid(row=0, column=0, padx=(10, 6), pady=7)

        self.sig_label = ctk.CTkLabel(
            status_pill,
            text="Connexion...",
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            text_color=TEXT_SECONDARY,
            anchor="w",
        )
        self.sig_label.grid(row=0, column=1, padx=(0, 10), pady=7, sticky="w")

        # Zone principale (colonne 2) avec padding généreux 24px
        self.main_area = ctk.CTkFrame(self, fg_color=BG_DARK, corner_radius=0)
        self.main_area.grid(row=0, column=2, sticky="nsew")
        self.main_area.grid_columnconfigure(0, weight=1)
        self.main_area.grid_rowconfigure(2, weight=1)

        # Bannière de mise à jour (masquée tant qu'aucune nouvelle version n'est détectée)
        self.update_banner = ctk.CTkFrame(
            self.main_area,
            fg_color=ACCENT_SUBTLE,
            corner_radius=12,
            border_width=1,
            border_color=ACCENT,
        )
        self.update_banner.grid_columnconfigure(0, weight=1)

        self.lbl_banner_text = ctk.CTkLabel(
            self.update_banner,
            text="",
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        )
        self.lbl_banner_text.grid(row=0, column=0, sticky="w", padx=(14, 8), pady=10)

        self.btn_banner_install = ctk.CTkButton(
            self.update_banner,
            text="Mettre à jour",
            width=142,
            height=32,
            corner_radius=9,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color=TEXT_WHITE,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=self._start_or_open_update,
        )
        self.btn_banner_install.grid(row=0, column=1, padx=4, pady=8)

        ctk.CTkButton(
            self.update_banner,
            text="Notes de version",
            width=120,
            height=32,
            corner_radius=9,
            fg_color=CARD_ALT,
            hover_color=HOVER_BG,
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11),
            command=self._open_update_dialog,
        ).grid(row=0, column=2, padx=4, pady=8)

        ctk.CTkButton(
            self.update_banner,
            text="",
            image=get_icon("x", 14, TEXT_SECONDARY),
            width=30,
            height=30,
            fg_color="transparent",
            hover_color=HOVER_BG,
            command=self._dismiss_update_banner,
        ).grid(row=0, column=3, padx=(2, 8), pady=8)

        self.banner_progress = ctk.CTkProgressBar(
            self.update_banner,
            height=6,
            corner_radius=3,
            fg_color=INPUT_BG,
            progress_color=ACCENT,
        )
        self.banner_progress.set(0.0)

        # Bandeau discret de fin d'essai (J-2 / J-1 ou resynchronisation) — fermable
        self.trial_reminder_banner = ctk.CTkFrame(
            self.main_area,
            fg_color=ORANGE_SUBTLE,
            corner_radius=12,
            border_width=1,
            border_color=ORANGE,
        )
        self.trial_reminder_banner.grid_columnconfigure(0, weight=1)

        self.lbl_trial_reminder_text = ctk.CTkLabel(
            self.trial_reminder_banner,
            text="",
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            text_color="#FDE68A",
            anchor="w",
        )
        self.lbl_trial_reminder_text.grid(row=0, column=0, sticky="w", padx=(14, 8), pady=8)

        self.btn_trial_whatsapp = ctk.CTkButton(
            self.trial_reminder_banner,
            text="Activer sur WhatsApp",
            width=158,
            height=30,
            corner_radius=9,
            fg_color=GREEN,
            hover_color="#059669",
            text_color="#04130D",
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=self._open_trial_reminder_whatsapp,
        )
        self.btn_trial_whatsapp.grid(row=0, column=1, padx=4, pady=6)

        ctk.CTkButton(
            self.trial_reminder_banner,
            text="Voir les offres",
            width=108,
            height=30,
            corner_radius=9,
            fg_color=CARD_ALT,
            hover_color=HOVER_BG,
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11),
            command=lambda: self._open_license_dialog(""),
        ).grid(row=0, column=2, padx=4, pady=6)

        ctk.CTkButton(
            self.trial_reminder_banner,
            text="",
            image=get_icon("x", 14, TEXT_SECONDARY),
            width=28,
            height=28,
            fg_color="transparent",
            hover_color=HOVER_BG,
            command=self._dismiss_trial_reminder_banner,
        ).grid(row=0, column=3, padx=(2, 8), pady=6)

        # Conteneur des vues contrôlé par SidebarTabView (compatible avec self.tabs)
        self.content_host = ctk.CTkFrame(self.main_area, fg_color=BG_DARK, corner_radius=0)
        self.content_host.grid(row=2, column=0, sticky="nsew")
        self.content_host.grid_columnconfigure(0, weight=1)
        self.content_host.grid_rowconfigure(0, weight=1)

        self.tabs = SidebarTabView(self.sidebar_nav, self.content_host, footer_parent=settings_slot)

        self.tab_send = self.tabs.add("Envoyer", icon_name="send", show_in_sidebar=True)
        self.tab_download = self.tabs.add("Télécharger", icon_name="download", show_in_sidebar=True)
        self.tab_browser = self.tabs.add("Navigateur", icon_name="globe", show_in_sidebar=True)
        # Sous-vues conservées sans encombrer la sidebar (accessibles depuis Envoyer / cartes appareils)
        self.tab_phone = self.tabs.add("Téléphone", icon_name="smartphone", show_in_sidebar=False)
        self.tab_explorer = self.tabs.add("Explorateur", icon_name="folder", show_in_sidebar=False)
        self.tab_devices = self.tabs.add("Appareils", icon_name="monitor", show_in_sidebar=False)
        self.tab_support = self.tabs.add("Service client", icon_name="headphones", footer=True, show_in_sidebar=True)
        self.tab_settings = self.tabs.add("Paramètres", icon_name="settings", footer=True, show_in_sidebar=True)
        self.tabs.configure(command=self._on_tab_changed)

        self._build_send_tab()
        self._build_phone_tab()
        self._build_download_tab()
        self._build_browser_tab()
        self._build_explorer_tab()
        self._build_devices_tab()
        self._build_support_tab()
        self._build_settings_tab()
        self.tabs.set("Envoyer", trigger=False)

    def _build_browser_tab(self) -> None:
        self.tab_browser.grid_columnconfigure(0, weight=1)
        self.tab_browser.grid_rowconfigure(0, weight=1)
        self.browser_view = EmbeddedBrowserFrame(
            self.tab_browser,
            on_download_request=self._on_inapp_browser_download,
            on_open_downloads=lambda: self.tabs.set("Télécharger"),
            on_native_download_event=self._on_downloader_event,
            on_open_file=open_file_default,
            on_open_folder=open_in_explorer,
            on_background_notify=lambda t, m: self._notify(title=t, message=m),
            on_pause_download=self._dl_pause,
            on_resume_download=self._dl_resume,
            on_cancel_download=self._dl_cancel,
            on_retry_download=self._dl_retry_from_bubble,
            on_web_notification=self._on_browser_web_notification,
        )
        self.browser_view.grid(row=0, column=0, sticky="nsew")
        self._bind_browser_shortcuts()

    def _bind_browser_shortcuts(self) -> None:
        def _dispatch(key: str, shift: bool = False) -> Optional[str]:
            if hasattr(self, "browser_view") and self.tabs.get() == "Navigateur":
                if self.browser_view.handle_shortcut(key, shift=shift):
                    return "break"
            return None

        for seq, key, sh in (
            ("<Control-t>", "t", False),
            ("<Control-T>", "t", True),
            ("<Control-N>", "n", True),
            ("<Control-P>", "p", True),
            ("<Control-w>", "w", False),
            ("<Control-W>", "w", False),
            ("<Control-Tab>", "tab", False),
            ("<Control-l>", "l", False),
            ("<Control-L>", "l", False),
            ("<Control-r>", "r", False),
            ("<Control-R>", "hard_reload", True),
            ("<Control-Shift-r>", "hard_reload", True),
            ("<Control-Shift-R>", "hard_reload", True),
            ("<Control-f>", "f", False),
            ("<Alt-Left>", "alt_left", False),
            ("<Alt-Right>", "alt_right", False),
            ("<Control-plus>", "plus", False),
            ("<Control-equal>", "equal", False),
            ("<Control-minus>", "minus", False),
            ("<Control-0>", "0", False),
            ("<F5>", "f5", False),
            ("<Control-F5>", "hard_reload", False),
            ("<F11>", "f11", False),
        ):
            try:
                self.bind(seq, lambda _e, k=key, s=sh: _dispatch(k, s))
            except Exception:
                pass

    def _on_tab_changed(self) -> None:
        current = self.tabs.get()
        if hasattr(self, "browser_view"):
            try:
                self.browser_view.set_visible(current == "Navigateur")
            except Exception:
                pass
        if current == "Service client" and hasattr(self, "_refresh_support_info"):
            try:
                self._refresh_support_info()
            except Exception:
                pass

    def _on_inapp_browser_download(self, payload: dict[str, Any]) -> None:
        if not payload or not payload.get("url"):
            return
        self.event_queue.put({
            "type": "browser_enqueue",
            "url": str(payload.get("url") or ""),
            "title": str(payload.get("title") or ""),
            "source": "inapp_browser",
            "http_headers": dict(payload.get("http_headers") or {}),
            "master_url": str(payload.get("master_url") or ""),
            "media_url": str(payload.get("media_url") or ""),
            "page_url": str(payload.get("page_url") or ""),
            "suggested_filename": str(payload.get("suggested_filename") or ""),
            "filesize": int(payload.get("filesize") or 0),
            "can_resume": bool(payload.get("can_resume", False)),
            "mime_type": str(payload.get("mime_type") or ""),
            "is_direct_download": bool(payload.get("is_direct_download", False)),
            "is_torrent": bool(payload.get("is_torrent", False)),
            "is_magnet": bool(payload.get("is_magnet", False)),
            "torrent_file_path": str(payload.get("torrent_file_path") or ""),
        })

    def _build_send_tab(self) -> None:
        self.tab_send.grid_columnconfigure(0, weight=1)
        self.tab_send.grid_rowconfigure(0, weight=1)
        page = ctk.CTkFrame(self.tab_send, fg_color="transparent")
        page.grid(row=0, column=0, sticky="nsew", padx=24, pady=20)
        page.grid_columnconfigure(0, weight=11, uniform="send_cols")
        page.grid_columnconfigure(1, weight=9, uniform="send_cols")
        page.grid_rowconfigure(4, weight=1)

        self._build_section_header(
            page,
            "Envoyer",
            "Transférez vos fichiers et dossiers en direct vers vos PC et téléphones (100 % P2P chiffré).",
            row=0,
        )

        # Bandeau d'avertissement VPN (affiché uniquement si un VPN actif est détecté)
        self.vpn_banner = ctk.CTkFrame(
            page,
            fg_color=ORANGE_SUBTLE,
            corner_radius=12,
            border_width=1,
            border_color=ORANGE,
        )
        self.vpn_banner.grid_columnconfigure(0, weight=1)

        self.lbl_vpn_banner = ctk.CTkLabel(
            self.vpn_banner,
            text="",
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            text_color="#FDE68A",
            anchor="w",
            justify="left",
            wraplength=610,
        )
        self.lbl_vpn_banner.grid(row=0, column=0, sticky="w", padx=(14, 8), pady=8)

        ctk.CTkButton(
            self.vpn_banner,
            text="Revérifier",
            width=86,
            height=28,
            corner_radius=8,
            fg_color="#3D2B0F",
            hover_color="#523A14",
            border_width=1,
            border_color=ORANGE,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            command=self._check_vpn_async,
        ).grid(row=0, column=1, padx=4, pady=6)

        ctk.CTkButton(
            self.vpn_banner,
            text="",
            image=get_icon("x", 13, "#FDE68A"),
            width=28,
            height=28,
            fg_color="transparent",
            hover_color="#3D2B0F",
            command=self.vpn_banner.grid_forget,
        ).grid(row=0, column=2, padx=(2, 8), pady=6)

        # Bandeau d'avertissement pare-feu Windows (affiché uniquement si une règle entrante manque)
        self.firewall_banner = ctk.CTkFrame(
            page,
            fg_color=ORANGE_SUBTLE,
            corner_radius=12,
            border_width=1,
            border_color=ORANGE,
        )
        self.firewall_banner.grid_columnconfigure(0, weight=1)

        self.lbl_firewall_banner = ctk.CTkLabel(
            self.firewall_banner,
            text="Le pare-feu Windows peut bloquer les transferts P2P.",
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            text_color="#FDE68A",
            anchor="w",
            justify="left",
            wraplength=560,
        )
        self.lbl_firewall_banner.grid(row=0, column=0, sticky="w", padx=(14, 8), pady=8)

        self.btn_firewall_banner = ctk.CTkButton(
            self.firewall_banner,
            text="Autoriser dans le pare-feu",
            width=185,
            height=30,
            corner_radius=8,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            command=self._on_allow_firewall_clicked,
        )
        self.btn_firewall_banner.grid(row=0, column=1, padx=4, pady=6)

        ctk.CTkButton(
            self.firewall_banner,
            text="",
            image=get_icon("x", 13, "#FDE68A"),
            width=28,
            height=28,
            fg_color="transparent",
            hover_color="#3D2B0F",
            command=self.firewall_banner.grid_forget,
        ).grid(row=0, column=2, padx=(2, 8), pady=6)

        # Colonne gauche : Zone de dépôt moderne + sélection compacte
        drop_card = ctk.CTkFrame(
            page,
            fg_color=CARD_BG,
            corner_radius=14,
            border_width=1,
            border_color=BORDER,
        )
        drop_card.grid(row=2, column=0, sticky="nsew", padx=(0, 10), pady=(0, 12))
        drop_card.grid_columnconfigure(0, weight=1)
        drop_card.grid_rowconfigure(1, weight=1)

        dnd_hint = (
            "Glissez-déposez vos fichiers ici"
            if self.dnd_enabled
            else "Sélectionnez vos fichiers à envoyer"
        )
        self.drop_zone = DashedDropZone(
            drop_card,
            title=dnd_hint,
            subtitle="Fichiers ou dossiers • Chiffrement DTLS & SHA-256",
            browse_text="Parcourir",
            on_browse=self._choose_files,
            folder_text="Dossier",
            on_folder=self._choose_folder,
            height=154,
        )
        self.drop_zone.grid(row=0, column=0, sticky="ew", padx=14, pady=(14, 10))
        self.lbl_drop_title = self.drop_zone.lbl_title

        list_wrap = ctk.CTkFrame(drop_card, fg_color="transparent")
        list_wrap.grid(row=1, column=0, sticky="nsew", padx=14, pady=(0, 12))
        list_wrap.grid_columnconfigure(0, weight=1)
        list_wrap.grid_rowconfigure(1, weight=1)

        self.lbl_drop_summary = ctk.CTkLabel(
            list_wrap,
            text="Aucun élément sélectionné",
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            text_color=TEXT_SECONDARY,
            anchor="w",
        )
        self.lbl_drop_summary.grid(row=0, column=0, sticky="w", pady=(0, 4))

        self.selected_files_scroll = style_scrollable_frame(
            ctk.CTkScrollableFrame(
                list_wrap,
                fg_color=INPUT_BG,
                corner_radius=10,
                height=96,
            )
        )
        self.selected_files_scroll.grid(row=1, column=0, sticky="nsew")
        self.selected_files_scroll.grid_columnconfigure(0, weight=1)

        if self.dnd_enabled and DND_FILES is not None:
            self.drop_zone.register_dnd(DND_FILES, self._on_drop_files)
            for dnd_widget in (drop_card, self.selected_files_scroll):
                try:
                    dnd_widget.drop_target_register(DND_FILES)  # type: ignore[attr-defined]
                    dnd_widget.dnd_bind("<<Drop>>", self._on_drop_files)  # type: ignore[attr-defined]
                except Exception as exc:
                    logger.warning("Enregistrement DnD échoué: %s", exc)

        # Colonne droite : PC appairés multi-destinataires
        peers_card = ctk.CTkFrame(
            page,
            fg_color=CARD_BG,
            corner_radius=14,
            border_width=1,
            border_color=BORDER,
        )
        peers_card.grid(row=2, column=1, sticky="nsew", padx=(10, 0), pady=(0, 12))
        peers_card.grid_columnconfigure(0, weight=1)
        peers_card.grid_rowconfigure(2, weight=1)

        peers_header = ctk.CTkFrame(peers_card, fg_color="transparent")
        peers_header.grid(row=0, column=0, sticky="ew", padx=16, pady=(14, 8))
        peers_header.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            peers_header,
            text="Destinataires",
            font=ctk.CTkFont(family=FONT_FAMILY, size=14, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=0, column=0, sticky="w")

        self.btn_add_device_quick = ctk.CTkButton(
            peers_header,
            text="+ Ajouter",
            width=82,
            height=28,
            corner_radius=8,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color=TEXT_WHITE,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            command=lambda: self.tabs.set("Appareils"),
        )
        self.btn_add_device_quick.grid(row=0, column=1, padx=(0, 6), sticky="e")

        ctk.CTkButton(
            peers_header,
            text="Scanner",
            image=get_icon("radar", 13, TEXT_PRIMARY),
            compound="left",
            width=82,
            height=28,
            corner_radius=8,
            fg_color=CARD_ALT,
            hover_color=HOVER_BG,
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            command=self._scan_nearby_devices,
        ).grid(row=0, column=2, padx=(0, 6), sticky="e")

        ctk.CTkButton(
            peers_header,
            text="En ligne",
            width=74,
            height=28,
            corner_radius=8,
            fg_color=CARD_ALT,
            hover_color=HOVER_BG,
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            command=self._select_all_online,
        ).grid(row=0, column=3, sticky="e")

        # Bandeau compact : appareils à proximité (même Wi-Fi / iPhone Safari)
        self.send_nearby_frame = ctk.CTkFrame(
            peers_card,
            fg_color="#0F1623",
            corner_radius=10,
            border_width=1,
            border_color=BORDER,
        )
        self.send_nearby_frame.grid(row=1, column=0, sticky="ew", padx=10, pady=(0, 8))
        self.send_nearby_frame.grid_columnconfigure(0, weight=1)
        self._refresh_send_nearby_ui()

        self.send_peers_scroll = style_scrollable_frame(
            ctk.CTkScrollableFrame(
                peers_card,
                fg_color="transparent",
                height=190,
            )
        )
        self.send_peers_scroll.grid(row=2, column=0, sticky="nsew", padx=10, pady=(0, 12))
        self.send_peers_scroll.grid_columnconfigure(0, weight=1)

        # Pied d'action compact aligné à droite
        action_bar = ctk.CTkFrame(
            page,
            fg_color=CARD_BG,
            corner_radius=12,
            border_width=1,
            border_color=BORDER,
        )
        action_bar.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(0, 12))
        action_bar.grid_columnconfigure(0, weight=1)

        self.lbl_send_footer_count = ctk.CTkLabel(
            action_bar,
            text="0 fichier sélectionné",
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            text_color=TEXT_SECONDARY,
            anchor="w",
        )
        self.lbl_send_footer_count.grid(row=0, column=0, sticky="w", padx=16, pady=10)

        ctk.CTkButton(
            action_bar,
            text="Effacer",
            width=92,
            height=40,
            corner_radius=10,
            fg_color=CARD_ALT,
            hover_color=HOVER_BG,
            border_width=1,
            border_color=BORDER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=self._clear_selection,
        ).grid(row=0, column=1, padx=(0, 8), pady=10)

        self.btn_send = ctk.CTkButton(
            action_bar,
            text="Envoyer",
            image=get_icon("send", 15, TEXT_MUTED),
            compound="left",
            width=168,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
            command=self._on_send_clicked,
            **make_3d_button_kwargs(active=False, corner_radius=10, height=40),
        )
        self.btn_send.grid(row=0, column=2, padx=(0, 12), pady=10)

        self._refresh_selected_files_ui()

        # Zone transferts en cours / terminés
        transfers_box = ctk.CTkFrame(
            page,
            fg_color=CARD_BG,
            corner_radius=14,
            border_width=1,
            border_color=BORDER,
        )
        transfers_box.grid(row=4, column=0, columnspan=2, sticky="nsew")
        transfers_box.grid_columnconfigure(0, weight=1)
        transfers_box.grid_rowconfigure(1, weight=1)

        transfers_header = ctk.CTkFrame(transfers_box, fg_color="transparent")
        transfers_header.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 4))
        transfers_header.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            transfers_header,
            text="Transferts actifs et récents",
            font=ctk.CTkFont(family=FONT_FAMILY, size=14, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=0, column=0, sticky="w")
        self.btn_cancel_all_transfers = ctk.CTkButton(
            transfers_header,
            text="Tout annuler",
            width=98,
            height=24,
            corner_radius=7,
            fg_color="#3B141A",
            hover_color="#5C1B24",
            border_width=1,
            border_color="#7F1D1D",
            text_color="#FECACA",
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            command=self._cancel_all_transfers,
        )
        self.btn_cancel_all_transfers.grid(row=0, column=1, sticky="e")
        self.btn_cancel_all_transfers.grid_remove()

        self.transfers_scroll = style_scrollable_frame(ctk.CTkScrollableFrame(transfers_box, fg_color="transparent"))
        self.transfers_scroll.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 12))
        self.transfers_scroll.grid_columnconfigure(0, weight=1)

        self.lbl_no_transfers = ctk.CTkLabel(
            self.transfers_scroll,
            text="Aucun transfert en cours. Les fichiers reçus apparaîtront ici automatiquement.",
            font=ctk.CTkFont(family=FONT_FAMILY, size=12),
            text_color=TEXT_SECONDARY,
        )
        self.lbl_no_transfers.grid(row=0, column=0, pady=24)
        set_scrollbar_visible(self.transfers_scroll, False)

    def _build_devices_tab(self) -> None:
        self.tab_devices.grid_columnconfigure(0, weight=1)
        self.tab_devices.grid_rowconfigure(0, weight=1)
        dev_page = ctk.CTkFrame(self.tab_devices, fg_color="transparent")
        dev_page.grid(row=0, column=0, sticky="nsew", padx=24, pady=20)
        dev_page.grid_columnconfigure(0, weight=1)
        dev_page.grid_rowconfigure(4, weight=1)

        dev_hdr = self._build_section_header(
            dev_page,
            "Appareils",
            "Gérez votre identifiant unique, les détections Wi-Fi et vos PC ou téléphones appairés.",
            row=0,
        )
        ctk.CTkButton(
            dev_hdr,
            text="← Retour à Envoyer",
            width=142,
            height=30,
            corner_radius=8,
            fg_color=CARD_ALT,
            hover_color=HOVER_BG,
            border_width=1,
            border_color=BORDER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            command=lambda: self.tabs.set("Envoyer"),
        ).grid(row=0, column=1, rowspan=2, sticky="e", padx=(12, 0))

        # Mon ID
        my_card = ctk.CTkFrame(
            dev_page,
            fg_color=CARD_BG,
            corner_radius=14,
            border_width=1,
            border_color=BORDER,
        )
        my_card.grid(row=1, column=0, sticky="ew", pady=(0, 12))
        my_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            my_card,
            text="Mon identifiant NetDrop unique",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=0, column=0, columnspan=2, sticky="w", padx=16, pady=(14, 4))

        ctk.CTkLabel(
            my_card,
            text="Partagez cet ID avec vos autres PC pour vous appairer.",
            font=ctk.CTkFont(size=12),
            text_color=TEXT_SECONDARY,
        ).grid(row=1, column=0, columnspan=2, sticky="w", padx=16, pady=(0, 10))

        self.entry_my_id = ctk.CTkEntry(
            my_card,
            font=ctk.CTkFont(family="Consolas", size=16, weight="bold"),
            height=40,
            fg_color=SURFACE,
            border_color=BORDER,
        )
        self.entry_my_id.insert(0, self.config_data["device_id"])
        self.entry_my_id.configure(state="readonly")
        self.entry_my_id.grid(row=2, column=0, sticky="ew", padx=(16, 8), pady=(0, 16))

        self.btn_copy_id = ctk.CTkButton(
            my_card,
            text="Copier",
            width=110,
            height=40,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._copy_my_id,
        )
        self.btn_copy_id.grid(row=2, column=1, padx=(0, 16), pady=(0, 10))

        self.lbl_lan_ip = ctk.CTkLabel(
            my_card,
            text="Réseau local (hors ligne) : détection de l'IP...",
            font=ctk.CTkFont(size=11),
            text_color=CYAN,
            anchor="w",
        )
        self.lbl_lan_ip.grid(row=3, column=0, sticky="w", padx=(16, 8), pady=(0, 14))

        self.btn_copy_lan_ip = ctk.CTkButton(
            my_card,
            text="Copier IP",
            width=110,
            height=28,
            fg_color=CARD_ALT,
            hover_color="#25344f",
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._copy_lan_ip,
        )
        self.btn_copy_lan_ip.grid(row=3, column=1, padx=(0, 16), pady=(0, 14))

        # Appareils détectés à proximité (UDP 47892 + secours même IP publique)
        nearby_card = ctk.CTkFrame(
            dev_page,
            fg_color=CARD_BG,
            corner_radius=14,
            border_width=1,
            border_color=BORDER,
        )
        nearby_card.grid(row=2, column=0, sticky="ew", pady=(0, 12))
        nearby_card.grid_columnconfigure(0, weight=1)

        nearby_header = ctk.CTkFrame(nearby_card, fg_color="transparent")
        nearby_header.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 4))
        nearby_header.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            nearby_header,
            text="  Appareils détectés à proximité",
            image=get_icon("radar", 16, ACCENT),
            compound="left",
            font=ctk.CTkFont(family=FONT_FAMILY, size=14, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=0, column=0, sticky="w")

        self.btn_reset_ignored_nearby = ctk.CTkButton(
            nearby_header,
            text="Réafficher masqués",
            width=128,
            height=28,
            fg_color="transparent",
            hover_color="#25344f",
            border_width=1,
            border_color=BORDER,
            text_color=TEXT_SECONDARY,
            font=ctk.CTkFont(size=11),
            command=self._reset_ignored_nearby,
        )
        self.btn_reset_ignored_nearby.grid(row=0, column=1, padx=(0, 6))

        self.btn_scan_nearby = ctk.CTkButton(
            nearby_header,
            text="Scanner",
            width=96,
            height=28,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._scan_nearby_devices,
        )
        self.btn_scan_nearby.grid(row=0, column=2)

        self.nearby_scroll = style_scrollable_frame(ctk.CTkScrollableFrame(nearby_card, fg_color="transparent", height=84))
        try:
            self.nearby_scroll._parent_canvas.configure(height=84)
        except Exception:
            pass
        self.nearby_scroll.grid(row=1, column=0, sticky="ew", padx=10, pady=(0, 10))
        self.nearby_scroll.grid_columnconfigure(0, weight=1)
        self._refresh_nearby_devices_ui()

        # Ajouter un PC distant
        add_card = ctk.CTkFrame(
            dev_page,
            fg_color=CARD_BG,
            corner_radius=14,
            border_width=1,
            border_color=BORDER,
        )
        add_card.grid(row=3, column=0, sticky="ew", pady=(0, 12))
        add_card.grid_columnconfigure(0, weight=1)
        add_card.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            add_card,
            text="Ajouter un PC ou téléphone distant",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=0, column=0, columnspan=4, sticky="w", padx=16, pady=(14, 8))

        self.entry_new_id = ctk.CTkEntry(
            add_card,
            placeholder_text="ID distant (ex: ND-AB12-CD34)",
            height=38,
            fg_color=SURFACE,
            border_color=BORDER,
        )
        self.entry_new_id.grid(row=1, column=0, sticky="ew", padx=(16, 6), pady=(0, 16))

        self.entry_new_name = ctk.CTkEntry(
            add_card,
            placeholder_text="Nom personnalisé (ex: PC Bureau)",
            height=38,
            fg_color=SURFACE,
            border_color=BORDER,
        )
        self.entry_new_name.grid(row=1, column=1, sticky="ew", padx=6, pady=(0, 16))

        self.var_new_device_type = tk.StringVar(value="PC")
        ctk.CTkOptionMenu(
            add_card,
            values=["PC", "Téléphone"],
            variable=self.var_new_device_type,
            width=116,
            height=38,
            fg_color=SURFACE,
            button_color=CARD_ALT,
        ).grid(row=1, column=2, padx=6, pady=(0, 16))

        ctk.CTkButton(
            add_card,
            text="Ajouter",
            width=100,
            height=38,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._add_peer,
        ).grid(row=1, column=3, padx=(6, 16), pady=(0, 16))

        # Liste des appareils sauvegardés
        list_card = ctk.CTkFrame(
            dev_page,
            fg_color=CARD_BG,
            corner_radius=14,
            border_width=1,
            border_color=BORDER,
        )
        list_card.grid(row=4, column=0, sticky="nsew")
        list_card.grid_columnconfigure(0, weight=1)
        list_card.grid_rowconfigure(1, weight=1)

        ctk.CTkLabel(
            list_card,
            text="Appareils enregistrés (sauvegarde locale JSON)",
            font=ctk.CTkFont(family=FONT_FAMILY, size=14, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=0, column=0, sticky="w", padx=16, pady=(12, 6))

        self.devices_scroll = style_scrollable_frame(ctk.CTkScrollableFrame(list_card, fg_color="transparent"))
        self.devices_scroll.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 10))
        self.devices_scroll.grid_columnconfigure(0, weight=1)

    def get_logs_dir(self) -> Path:
        """Retourne et crée le dossier permanent des journaux NetDrop (%APPDATA%\\NetDrop\\logs)."""
        try:
            from browser_view import get_browser_log_path
            log_dir = get_browser_log_path().parent
        except Exception:
            log_dir = get_config_path().parent / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        return log_dir

    def get_support_context(self) -> dict[str, str]:
        """Collecte les informations techniques courantes pour le Service client."""
        dev_id = str(getattr(self, "device_id", "") or self.config_data.get("device_id") or "—")
        plat = "macOS" if sys.platform == "darwin" else "Windows"
        tier_label = "Version gratuite"
        wa_raw = SUPPORT_WHATSAPP_FALLBACK
        if hasattr(self, "license_manager") and self.license_manager is not None:
            try:
                st = self.license_manager.get_status()
                tier = str(st.get("tier") or "free")
                if tier == "pro":
                    tier_label = f"NetDrop Pro — {st.get('plan_label') or st.get('plan') or 'Pro'}"
                elif tier == "trial":
                    days = int(st.get("trial_days_left") or 1)
                    tier_label = f"Essai Pro ({days} j restant{'s' if days > 1 else ''})"
                else:
                    tier_label = "Version gratuite"
                raw_phone = str(st.get("support_whatsapp") or "").strip()
                if raw_phone:
                    wa_raw = raw_phone
            except Exception:
                pass
        from license_manager import normalize_whatsapp_digits
        digits = normalize_whatsapp_digits(wa_raw) or SUPPORT_WHATSAPP_FALLBACK
        return {
            "device_id": dev_id,
            "version": f"v{APP_VERSION}",
            "platform": plat,
            "tier_label": tier_label,
            "whatsapp_digits": digits,
        }

    def build_support_whatsapp_url(self, reason_label: str) -> str:
        """Construit un lien WhatsApp pré-rempli avec le motif et les informations techniques."""
        ctx = self.get_support_context()
        body = (
            "Bonjour NetDrop,\n"
            f"Motif : {reason_label}\n"
            f"ID appareil : {ctx['device_id']}\n"
            f"Version : {ctx['version']}\n"
            f"Plateforme : {ctx['platform']}\n"
            f"Offre actuelle : {ctx['tier_label']}\n\n"
            "Description : "
        )
        return f"https://wa.me/{ctx['whatsapp_digits']}?text={urllib.parse.quote(body)}"

    def _get_support_email_parts(self) -> tuple[str, str]:
        """Retourne l'objet et le corps pré-remplis pour le support par e-mail."""
        ctx = self.get_support_context()
        subject = f"[NetDrop Support] Demande d'assistance ({ctx['device_id']})"
        body = (
            "Bonjour NetDrop,\n\n"
            f"ID appareil : {ctx['device_id']}\n"
            f"Version : {ctx['version']}\n"
            f"Plateforme : {ctx['platform']}\n"
            f"Offre actuelle : {ctx['tier_label']}\n\n"
            "Description : "
        )
        return subject, body

    def build_support_gmail_url(self) -> str:
        """Construit un lien de rédaction Gmail web pré-rempli vers netdropofficiel@gmail.com."""
        subject, body = self._get_support_email_parts()
        return (
            "https://mail.google.com/mail/?view=cm&fs=1"
            f"&to={urllib.parse.quote(SUPPORT_EMAIL, safe='@')}"
            f"&su={urllib.parse.quote(subject)}"
            f"&body={urllib.parse.quote(body)}"
        )

    def build_support_outlook_url(self) -> str:
        """Construit un lien de rédaction Outlook/Hotmail web pré-rempli vers netdropofficiel@gmail.com."""
        subject, body = self._get_support_email_parts()
        return (
            "https://outlook.live.com/mail/0/deeplink/compose"
            f"?to={urllib.parse.quote(SUPPORT_EMAIL, safe='@')}"
            f"&subject={urllib.parse.quote(subject)}"
            f"&body={urllib.parse.quote(body)}"
        )

    def build_support_mailto_url(self) -> str:
        """Construit un lien mailto pré-rempli vers netdropofficiel@gmail.com."""
        subject, body = self._get_support_email_parts()
        return (
            f"mailto:{SUPPORT_EMAIL}"
            f"?subject={urllib.parse.quote(subject)}"
            f"&body={urllib.parse.quote(body)}"
        )

    def _open_support_email_chooser(self) -> ctk.CTkToplevel:
        """Ouvre une petite fenêtre permettant de choisir Gmail web, Outlook web ou l'application mail du PC."""
        prev = getattr(self, "_support_email_popup", None)
        if prev is not None:
            try:
                if prev.winfo_exists():
                    prev.destroy()
            except Exception:
                pass

        dlg = ctk.CTkToplevel(self)
        self._support_email_popup = dlg
        dlg.title("Envoyer un e-mail")
        dlg.geometry("390x250")
        dlg.resizable(False, False)
        dlg.configure(fg_color=CARD_BG)
        dlg.transient(self)

        try:
            self.update_idletasks()
            px = self.winfo_rootx() + max(0, (self.winfo_width() - 390) // 2)
            py = self.winfo_rooty() + max(0, (self.winfo_height() - 250) // 2)
            dlg.geometry(f"390x250+{px}+{py}")
        except Exception:
            pass

        if hasattr(self, "browser_view"):
            try:
                self.browser_view.track_modal(dlg)
            except Exception:
                pass

        wrap = ctk.CTkFrame(dlg, fg_color="transparent")
        wrap.pack(fill="both", expand=True, padx=20, pady=18)

        ctk.CTkLabel(
            wrap,
            text="Choisir comment envoyer l'e-mail",
            font=ctk.CTkFont(family=FONT_FAMILY, size=14, weight="bold"),
            text_color="#FFFFFF",
            anchor="w",
        ).pack(fill="x")

        ctk.CTkLabel(
            wrap,
            text=f"Destinataire : {SUPPORT_EMAIL}",
            font=ctk.CTkFont(family=MONO_FAMILY, size=11),
            text_color="#93C5FD",
            anchor="w",
        ).pack(fill="x", pady=(2, 14))

        def _launch(url_builder: Any) -> None:
            url = url_builder()
            try:
                dlg.destroy()
            except Exception:
                pass
            webbrowser.open(url)

        dlg.btn_gmail = ctk.CTkButton(
            wrap,
            text="Gmail (navigateur) — Recommandé",
            image=get_icon("mail", 14, TEXT_WHITE),
            compound="left",
            height=38,
            corner_radius=9,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color=TEXT_WHITE,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=lambda: _launch(self.build_support_gmail_url),
        )
        dlg.btn_gmail.pack(fill="x", pady=(0, 8))

        dlg.btn_outlook = ctk.CTkButton(
            wrap,
            text="Outlook / Hotmail (navigateur)",
            image=get_icon("globe", 14, TEXT_SECONDARY),
            compound="left",
            height=36,
            corner_radius=9,
            fg_color=CARD_ALT,
            hover_color=HOVER_BG,
            border_width=1,
            border_color=BORDER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=lambda: _launch(self.build_support_outlook_url),
        )
        dlg.btn_outlook.pack(fill="x", pady=(0, 8))

        dlg.btn_mailto = ctk.CTkButton(
            wrap,
            text="Application mail du PC",
            image=get_icon("external", 14, TEXT_SECONDARY),
            compound="left",
            height=36,
            corner_radius=9,
            fg_color=CARD_ALT,
            hover_color=HOVER_BG,
            border_width=1,
            border_color=BORDER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=lambda: _launch(self.build_support_mailto_url),
        )
        dlg.btn_mailto.pack(fill="x")

        try:
            dlg.lift()
            dlg.focus_force()
        except Exception:
            pass
        return dlg

    def _copy_to_clipboard_with_feedback(self, text: str, button: ctk.CTkButton, orig_text: str) -> None:
        try:
            self.clipboard_clear()
            self.clipboard_append(text)
            self.update_idletasks()
        except Exception:
            return
        try:
            button.configure(text="Copié !")
            self.after(2000, lambda b=button, t=orig_text: b.winfo_exists() and b.configure(text=t))
        except Exception:
            pass

    def _open_logs_folder(self) -> None:
        log_dir = self.get_logs_dir()
        try:
            if sys.platform == "win32":
                os.startfile(str(log_dir))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(log_dir)], close_fds=True)
            else:
                subprocess.Popen(["xdg-open", str(log_dir)], close_fds=True)
        except Exception as exc:
            messagebox.showerror("Dossier des logs", f"Impossible d'ouvrir {log_dir} :\n{exc}", parent=self)

    def _refresh_support_info(self) -> None:
        if not hasattr(self, "_support_info_labels"):
            return
        ctx = self.get_support_context()
        for key in ("device_id", "version", "platform", "tier_label"):
            lbl = self._support_info_labels.get(key)
            if lbl is not None:
                lbl.configure(text=ctx[key])

    def _build_support_tab(self) -> None:
        self.tab_support.grid_columnconfigure(0, weight=1)
        self.tab_support.grid_rowconfigure(0, weight=1)

        self.support_scroll = style_scrollable_frame(ctk.CTkScrollableFrame(self.tab_support, fg_color="transparent"))
        self.support_scroll.grid(row=0, column=0, sticky="nsew", padx=20, pady=16)
        self.support_scroll.grid_columnconfigure(0, weight=1)

        # En-tête
        head_card = ctk.CTkFrame(
            self.support_scroll,
            fg_color=CARD_BG,
            corner_radius=12,
            border_width=1,
            border_color=BORDER,
        )
        head_card.pack(fill="x", pady=(0, 14))
        head_inner = ctk.CTkFrame(head_card, fg_color="transparent")
        head_inner.pack(fill="x", padx=18, pady=16)
        ctk.CTkLabel(
            head_inner,
            text="",
            image=get_icon("headphones", 26, ACCENT),
        ).pack(side="left", padx=(0, 14))
        title_box = ctk.CTkFrame(head_inner, fg_color="transparent")
        title_box.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(
            title_box,
            text="Service client NetDrop",
            font=ctk.CTkFont(family=FONT_FAMILY, size=22, weight="bold"),
            text_color="#FFFFFF",
            anchor="w",
        ).pack(fill="x")
        ctk.CTkLabel(
            title_box,
            text="Assistance rapide via WhatsApp • Gabon & International",
            font=ctk.CTkFont(family=FONT_FAMILY, size=13),
            text_color="#CBD5E1",
            anchor="w",
        ).pack(fill="x", pady=(2, 0))

        # Bloc 1 — Comment pouvons-nous vous aider ? (5 motifs WhatsApp)
        help_card = ctk.CTkFrame(
            self.support_scroll,
            fg_color=CARD_BG,
            corner_radius=12,
            border_width=1,
            border_color=BORDER,
        )
        help_card.pack(fill="x", pady=(0, 14))
        ctk.CTkLabel(
            help_card,
            text="Comment pouvons-nous vous aider ?",
            font=ctk.CTkFont(family=FONT_FAMILY, size=15, weight="bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        ).pack(fill="x", padx=18, pady=(14, 10))

        reasons_grid = ctk.CTkFrame(help_card, fg_color="transparent")
        reasons_grid.pack(fill="x", padx=14, pady=(0, 10))
        reasons_grid.grid_columnconfigure(0, weight=1, uniform="sup_r")
        reasons_grid.grid_columnconfigure(1, weight=1, uniform="sup_r")

        support_reasons = [
            ("Activation & licence", "Clé ND-PRO, renouvellement, paiement"),
            ("Changement d'appareil", "Téléphone ou PC remplacé / perdu"),
            ("Signaler un problème", "Bug, téléchargement, carte, navigateur"),
            ("Offres Bureau / Cyber & Flotte", "Devis multi-postes ou véhicules"),
            ("Autre demande", "Question générale"),
        ]
        self._support_reason_buttons: dict[str, ctk.CTkFrame] = {}

        for idx, (r_title, r_sub) in enumerate(support_reasons):
            row = idx // 2
            col = idx % 2
            span = 2 if idx == 4 else 1
            tile = ctk.CTkFrame(
                reasons_grid,
                fg_color=CARD_ALT,
                corner_radius=10,
                border_width=1,
                border_color=BORDER,
                cursor="hand2",
            )
            tile.grid(row=row, column=col, columnspan=span, sticky="nsew", padx=5, pady=5)
            inner = ctk.CTkFrame(tile, fg_color="transparent")
            inner.pack(fill="x", padx=14, pady=12)

            lbl_t = ctk.CTkLabel(
                inner,
                text=r_title,
                font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
                text_color="#FFFFFF",
                anchor="w",
            )
            lbl_t.pack(fill="x")
            lbl_s = ctk.CTkLabel(
                inner,
                text=r_sub,
                font=ctk.CTkFont(family=FONT_FAMILY, size=11),
                text_color="#94A3B8",
                anchor="w",
            )
            lbl_s.pack(fill="x", pady=(2, 0))
            lbl_go = ctk.CTkLabel(
                inner,
                text="Contacter sur WhatsApp →",
                font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
                text_color="#34D399",
                anchor="w",
            )
            lbl_go.pack(fill="x", pady=(6, 0))

            def _open_wa(_e: Any = None, title: str = r_title) -> None:
                webbrowser.open(self.build_support_whatsapp_url(title))

            for w in (tile, inner, lbl_t, lbl_s, lbl_go):
                w.bind("<Button-1>", _open_wa)
            self._support_reason_buttons[r_title] = tile

        # Sous-bloc discret : Support par e-mail (secours / international)
        email_box = ctk.CTkFrame(
            help_card,
            fg_color=INPUT_BG,
            corner_radius=10,
            border_width=1,
            border_color=BORDER,
        )
        email_box.pack(fill="x", padx=18, pady=(2, 16))
        email_box.grid_columnconfigure(0, weight=1)

        email_meta = ctk.CTkFrame(email_box, fg_color="transparent")
        email_meta.grid(row=0, column=0, sticky="w", padx=14, pady=10)
        ctk.CTkLabel(
            email_meta,
            text="Support par e-mail (secours / international)",
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        ).pack(anchor="w")
        ctk.CTkLabel(
            email_meta,
            text=SUPPORT_EMAIL,
            font=ctk.CTkFont(family=MONO_FAMILY, size=12),
            text_color="#93C5FD",
            anchor="w",
        ).pack(anchor="w", pady=(2, 0))

        email_btns = ctk.CTkFrame(email_box, fg_color="transparent")
        email_btns.grid(row=0, column=1, sticky="e", padx=14, pady=10)

        self.btn_support_email_send = ctk.CTkButton(
            email_btns,
            text="Envoyer un e-mail",
            image=get_icon("mail", 14, TEXT_WHITE),
            compound="left",
            height=34,
            width=156,
            corner_radius=8,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color=TEXT_WHITE,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=self._open_support_email_chooser,
        )
        self.btn_support_email_send.pack(side="left", padx=(0, 8))

        self.btn_support_email_copy = ctk.CTkButton(
            email_btns,
            text="Copier l'e-mail",
            image=get_icon("copy", 14, TEXT_SECONDARY),
            compound="left",
            height=34,
            width=136,
            corner_radius=8,
            fg_color=CARD_ALT,
            hover_color=HOVER_BG,
            border_width=1,
            border_color=BORDER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=lambda: self._copy_to_clipboard_with_feedback(
                SUPPORT_EMAIL, self.btn_support_email_copy, "Copier l'e-mail"
            ),
        )
        self.btn_support_email_copy.pack(side="left")

        # Bloc 2 — Carte "Vos informations d'assistance"
        info_card = ctk.CTkFrame(
            self.support_scroll,
            fg_color=CARD_BG,
            corner_radius=12,
            border_width=1,
            border_color=BORDER,
        )
        info_card.pack(fill="x", pady=(0, 14))
        ctk.CTkLabel(
            info_card,
            text="Vos informations d'assistance",
            font=ctk.CTkFont(family=FONT_FAMILY, size=15, weight="bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        ).pack(fill="x", padx=18, pady=(14, 10))

        info_grid = ctk.CTkFrame(info_card, fg_color=INPUT_BG, corner_radius=10, border_width=1, border_color=BORDER)
        info_grid.pack(fill="x", padx=18, pady=(0, 12))
        info_grid.grid_columnconfigure(1, weight=1)

        self._support_info_labels: dict[str, ctk.CTkLabel] = {}
        info_rows = [
            ("device_id", "ID appareil"),
            ("version", "Version"),
            ("platform", "Plateforme"),
            ("tier_label", "Statut licence"),
        ]
        for r_idx, (k, label_txt) in enumerate(info_rows):
            ctk.CTkLabel(
                info_grid,
                text=f"{label_txt} :",
                font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
                text_color=TEXT_SECONDARY,
                anchor="w",
            ).grid(row=r_idx, column=0, sticky="w", padx=(14, 12), pady=(8 if r_idx == 0 else 4, 8 if r_idx == 3 else 4))
            val_lbl = ctk.CTkLabel(
                info_grid,
                text="—",
                font=ctk.CTkFont(family=MONO_FAMILY if k == "device_id" else FONT_FAMILY, size=12, weight="bold"),
                text_color="#F1F5F9",
                anchor="w",
            )
            val_lbl.grid(row=r_idx, column=1, sticky="w", padx=(0, 14), pady=(8 if r_idx == 0 else 4, 8 if r_idx == 3 else 4))
            self._support_info_labels[k] = val_lbl

        info_btns = ctk.CTkFrame(info_card, fg_color="transparent")
        info_btns.pack(fill="x", padx=18, pady=(0, 14))

        def _copy_all_info() -> None:
            ctx = self.get_support_context()
            txt = (
                f"ID appareil : {ctx['device_id']}\n"
                f"Version : {ctx['version']}\n"
                f"Plateforme : {ctx['platform']}\n"
                f"Statut licence : {ctx['tier_label']}"
            )
            self._copy_to_clipboard_with_feedback(txt, self.btn_support_copy_info, "Copier mes infos")

        self.btn_support_copy_info = ctk.CTkButton(
            info_btns,
            text="Copier mes infos",
            image=get_icon("copy", 14, TEXT_WHITE),
            compound="left",
            height=36,
            width=158,
            corner_radius=9,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color=TEXT_WHITE,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=_copy_all_info,
        )
        self.btn_support_copy_info.pack(side="left", padx=(0, 10))

        self.btn_support_open_logs = ctk.CTkButton(
            info_btns,
            text="Ouvrir le dossier des logs",
            image=get_icon("folder", 14, TEXT_SECONDARY),
            compound="left",
            height=36,
            width=206,
            corner_radius=9,
            fg_color=CARD_ALT,
            hover_color=HOVER_BG,
            border_width=1,
            border_color=BORDER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=self._open_logs_folder,
        )
        self.btn_support_open_logs.pack(side="left")

        # Bloc 3 — Questions fréquentes (accordéon dépliable)
        faq_card = ctk.CTkFrame(
            self.support_scroll,
            fg_color=CARD_BG,
            corner_radius=12,
            border_width=1,
            border_color=BORDER,
        )
        faq_card.pack(fill="x", pady=(0, 20))
        ctk.CTkLabel(
            faq_card,
            text="Questions fréquentes",
            font=ctk.CTkFont(family=FONT_FAMILY, size=15, weight="bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        ).pack(fill="x", padx=18, pady=(14, 10))

        faq_entries = [
            (
                "Comment activer ma clé ND-PRO ?",
                "Ouvrir Abonnement & Licence, coller la clé ND-PRO-XXXX-XXXX-XXXX et cliquer sur Activer.",
            ),
            (
                "Quels sont les moyens de paiement ?",
                f"Au Gabon : Airtel Money et Moov Money via WhatsApp. Hors Gabon : contactez le support WhatsApp ou envoyez un e-mail à {SUPPORT_EMAIL} pour activer votre accès.",
            ),
            (
                "Google Play Protect affiche « Analyse recommandée » à l'installation Android : que faire ?",
                "C'est normal pour une application installée hors Play Store : appuyez simplement sur « Analyser l'appli » puis « Installer ».",
            ),
            (
                "Puis-je changer de téléphone ou de PC avec ma licence ?",
                "Oui, jusqu'à 2 changements d'appareil sur 30 jours. En cas de perte ou panne, contactez le Service client avec votre ID appareil.",
            ),
            (
                "Pourquoi le trafic GPS en direct ne s'affiche pas ?",
                "Le trafic en direct est inclus dans l'essai 7 jours, l'offre Plus (1 téléphone actif à la fois) et Flotte. La carte 3D et les alertes communautaires restent accessibles gratuitement.",
            ),
        ]

        self._support_faq_items: list[dict[str, Any]] = []
        for idx, (q_txt, a_txt) in enumerate(faq_entries):
            item_box = ctk.CTkFrame(
                faq_card,
                fg_color=INPUT_BG,
                corner_radius=10,
                border_width=1,
                border_color=BORDER,
            )
            item_box.pack(fill="x", padx=18, pady=(0, 8 if idx < len(faq_entries) - 1 else 16))

            ans_lbl = ctk.CTkLabel(
                item_box,
                text=a_txt,
                font=ctk.CTkFont(family=FONT_FAMILY, size=12),
                text_color="#CBD5E1",
                anchor="w",
                justify="left",
                wraplength=760,
            )
            state: dict[str, Any] = {"open": False, "box": item_box, "answer": ans_lbl, "question": q_txt}

            q_btn = ctk.CTkButton(
                item_box,
                text=f"+  {q_txt}",
                anchor="w",
                height=38,
                corner_radius=8,
                fg_color="transparent",
                hover_color=HOVER_BG,
                text_color="#F1F5F9",
                font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
            )

            def _toggle(st: dict[str, Any] = state, btn: ctk.CTkButton = q_btn, qt: str = q_txt, al: ctk.CTkLabel = ans_lbl) -> None:
                st["open"] = not st["open"]
                if st["open"]:
                    btn.configure(text=f"−  {qt}")
                    al.pack(fill="x", padx=16, pady=(0, 12))
                else:
                    btn.configure(text=f"+  {qt}")
                    al.pack_forget()

            q_btn.configure(command=_toggle)
            q_btn.pack(fill="x", padx=6, pady=2)
            state["button"] = q_btn
            state["toggle"] = _toggle
            self._support_faq_items.append(state)

        self._refresh_support_info()

    def _build_settings_tab(self) -> None:
        self.tab_settings.grid_columnconfigure(0, weight=1)
        self.tab_settings.grid_rowconfigure(0, weight=1)

        self.settings_scroll = style_scrollable_frame(ctk.CTkScrollableFrame(self.tab_settings, fg_color="transparent"))
        self.settings_scroll.grid(row=0, column=0, sticky="nsew", padx=20, pady=16)
        self.settings_scroll.grid_columnconfigure(0, weight=1)

        # Carte Licence NetDrop Pro & Mises à jour (en haut de l'onglet Paramètres)
        top_settings_box = ctk.CTkFrame(self.settings_scroll, fg_color="transparent")
        top_settings_box.grid(row=0, column=0, sticky="ew", padx=4, pady=(6, 8))
        top_settings_box.grid_columnconfigure(0, weight=1)

        license_card = ctk.CTkFrame(
            top_settings_box,
            fg_color=CARD_BG,
            corner_radius=12,
            border_width=1,
            border_color=BORDER,
        )
        license_card.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        license_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            license_card,
            text="Licence NetDrop Pro",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=0, column=0, sticky="w", padx=18, pady=(14, 2))

        self.lbl_settings_license_status = ctk.CTkLabel(
            license_card,
            text="Chargement du statut...",
            font=ctk.CTkFont(size=12),
            text_color=TEXT_SECONDARY,
            anchor="w",
        )
        self.lbl_settings_license_status.grid(row=1, column=0, sticky="w", padx=18, pady=(0, 12))

        self.btn_settings_license = ctk.CTkButton(
            license_card,
            text="Gérer l'abonnement / Activer une clé",
            width=238,
            height=36,
            corner_radius=10,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color=TEXT_WHITE,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=lambda: self._open_license_dialog(),
        )
        self.btn_settings_license.grid(row=0, column=1, rowspan=2, padx=18, pady=12, sticky="e")

        # Carte Mises à jour & Version (en haut de l'onglet Paramètres)
        update_card = ctk.CTkFrame(
            top_settings_box,
            fg_color=CARD_BG,
            corner_radius=12,
            border_width=1,
            border_color=BORDER,
        )
        update_card.grid(row=1, column=0, sticky="ew", pady=0)
        update_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            update_card,
            text="Mises à jour & Version",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=0, column=0, sticky="w", padx=18, pady=(14, 2))

        self.lbl_update_status = ctk.CTkLabel(
            update_card,
            text=f"Version installée : NetDrop v{APP_VERSION}",
            font=ctk.CTkFont(size=12),
            text_color=TEXT_SECONDARY,
            anchor="w",
        )
        self.lbl_update_status.grid(row=1, column=0, sticky="w", padx=18, pady=(0, 6))

        update_btns = ctk.CTkFrame(update_card, fg_color="transparent")
        update_btns.grid(row=0, column=1, rowspan=2, padx=18, pady=12, sticky="e")

        self.btn_install_update = ctk.CTkButton(
            update_btns,
            text="Installer",
            width=124,
            height=36,
            corner_radius=10,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color=TEXT_WHITE,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=self._start_or_open_update,
        )

        self.btn_check_update = ctk.CTkButton(
            update_btns,
            text="Vérifier les mises à jour",
            width=185,
            height=34,
            fg_color=CARD_ALT,
            hover_color="#25344f",
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=lambda: self._check_for_updates(manual=True),
        )
        self.btn_check_update.grid(row=0, column=1, padx=(6, 0))

        self.update_progress_bar = ctk.CTkProgressBar(
            update_card,
            height=8,
            corner_radius=4,
            fg_color="#0f172a",
            progress_color=GREEN,
        )
        self.update_progress_bar.set(0.0)

        self.var_auto_update = tk.BooleanVar(
            value=bool(self.config_data.get("auto_update", True))
        )
        ctk.CTkSwitch(
            update_card,
            text="Télécharger et installer les mises à jour automatiquement",
            variable=self.var_auto_update,
            progress_color=ACCENT,
            command=self._on_auto_update_toggled,
        ).grid(row=3, column=0, columnspan=2, sticky="w", padx=18, pady=(2, 14))

        # Carte Paramètres généraux
        card = ctk.CTkFrame(
            self.settings_scroll,
            fg_color=CARD_BG,
            corner_radius=12,
            border_width=1,
            border_color=BORDER,
        )
        card.grid(row=1, column=0, sticky="ew", padx=4, pady=(4, 8))
        card.grid_columnconfigure(0, weight=1)

        # Dossier de réception
        ctk.CTkLabel(
            card,
            text="Dossier de réception par défaut",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=0, column=0, columnspan=3, sticky="w", padx=18, pady=(16, 4))

        self.entry_receive_dir = ctk.CTkEntry(
            card,
            height=36,
            fg_color=SURFACE,
            border_color=BORDER,
        )
        self.entry_receive_dir.insert(0, self.config_data["receive_dir"])
        self.entry_receive_dir.grid(row=1, column=0, sticky="ew", padx=(18, 6), pady=(0, 12))

        ctk.CTkButton(
            card,
            text="Parcourir...",
            width=100,
            height=36,
            fg_color=CARD_ALT,
            hover_color="#25344f",
            border_width=1,
            border_color=BORDER,
            command=self._browse_receive_dir,
        ).grid(row=1, column=1, padx=4, pady=(0, 12))

        ctk.CTkButton(
            card,
            text="Ouvrir",
            width=76,
            height=36,
            fg_color=CARD_ALT,
            hover_color="#25344f",
            border_width=1,
            border_color=BORDER,
            command=lambda: open_in_explorer(self.entry_receive_dir.get().strip()),
        ).grid(row=1, column=2, padx=(4, 18), pady=(0, 12))

        # Nom du PC
        ctk.CTkLabel(
            card,
            text="Nom de ce PC",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=2, column=0, columnspan=3, sticky="w", padx=18, pady=(4, 4))

        self.entry_device_name = ctk.CTkEntry(
            card,
            height=36,
            fg_color=SURFACE,
            border_color=BORDER,
        )
        self.entry_device_name.insert(0, self.config_data["device_name"])
        self.entry_device_name.grid(row=3, column=0, columnspan=3, sticky="ew", padx=18, pady=(0, 12))

        # Options démarrage automatique, réduction & notifications
        is_mac = sys.platform == "darwin"
        self.var_launch_startup = tk.BooleanVar(
            value=bool(self.config_data.get("launch_at_startup", False))
        )
        ctk.CTkSwitch(
            card,
            text=(
                "Lancer automatiquement au démarrage de macOS (réduit dans le Dock)"
                if is_mac
                else "Lancer automatiquement au démarrage de Windows (réduit près de l'horloge)"
            ),
            variable=self.var_launch_startup,
            progress_color=ACCENT,
            command=self._on_autostart_toggled,
        ).grid(row=6, column=0, columnspan=3, sticky="w", padx=18, pady=6)

        self.var_start_min = tk.BooleanVar(value=bool(self.config_data.get("start_minimized", False)))
        ctk.CTkSwitch(
            card,
            text=(
                "Lancer réduit dans le Dock macOS"
                if is_mac
                else "Lancer réduit dans la barre des tâches (System Tray)"
            ),
            variable=self.var_start_min,
            progress_color=ACCENT,
        ).grid(row=7, column=0, columnspan=3, sticky="w", padx=18, pady=6)

        self.var_min_to_tray = tk.BooleanVar(value=bool(self.config_data.get("minimize_to_tray", True)))
        ctk.CTkSwitch(
            card,
            text=(
                "Réduire dans le Dock lors de la fermeture de la fenêtre"
                if is_mac
                else "Réduire dans le System Tray lors de la fermeture de la fenêtre"
            ),
            variable=self.var_min_to_tray,
            progress_color=ACCENT,
        ).grid(row=8, column=0, columnspan=3, sticky="w", padx=18, pady=6)

        self.var_notifications = tk.BooleanVar(value=bool(self.config_data.get("notifications_enabled", True)))
        ctk.CTkSwitch(
            card,
            text=(
                "Afficher une notification macOS à la fin d'une réception"
                if is_mac
                else "Afficher une notification Windows à la fin d'une réception"
            ),
            variable=self.var_notifications,
            progress_color=ACCENT,
        ).grid(row=9, column=0, columnspan=3, sticky="w", padx=18, pady=6)

        self.var_ui_animations = tk.BooleanVar(value=bool(self.config_data.get("ui_animations_enabled", True)))
        ctk.CTkSwitch(
            card,
            text="Animations fluides de l'interface",
            variable=self.var_ui_animations,
            progress_color=ACCENT,
            command=self._on_ui_animations_toggled,
        ).grid(row=10, column=0, columnspan=3, sticky="w", padx=18, pady=(6, 16))

        # Enregistrer
        save_row = ctk.CTkFrame(card, fg_color="transparent")
        save_row.grid(row=11, column=0, columnspan=3, sticky="ew", padx=18, pady=(0, 18))
        save_row.grid_columnconfigure(0, weight=1)

        self.lbl_settings_feedback = ctk.CTkLabel(
            save_row,
            text=f"Configuration : {get_config_path()}",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_SECONDARY,
            anchor="w",
        )
        self.lbl_settings_feedback.grid(row=0, column=0, sticky="w")

        btn_save_settings = ctk.CTkButton(
            save_row,
            text="Enregistrer les paramètres",
            width=200,
            height=38,
            corner_radius=8,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._save_settings,
        )
        btn_save_settings.grid(row=0, column=1, sticky="e")
        animate_hover_color(btn_save_settings, ACCENT, ACCENT_HOVER, duration_ms=140)

        # Carte Téléchargements & Maintenance
        dl_settings_card = ctk.CTkFrame(
            self.settings_scroll,
            fg_color=CARD_BG,
            corner_radius=12,
            border_width=1,
            border_color=BORDER,
        )
        dl_settings_card.grid(row=2, column=0, sticky="ew", padx=4, pady=(4, 8))
        dl_settings_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            dl_settings_card,
            text="Téléchargements & Maintenance",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=0, column=0, columnspan=2, sticky="w", padx=18, pady=(14, 6))

        ctk.CTkLabel(
            dl_settings_card,
            text="Connexions parallèles (téléchargement direct)",
            font=ctk.CTkFont(size=12),
            text_color=TEXT_SECONDARY,
            anchor="w",
        ).grid(row=1, column=0, sticky="w", padx=18, pady=(2, 12))

        raw_cur_conn = self.config_data.get("direct_download_connections", "auto")
        cur_conn_lbl = "Auto" if str(raw_cur_conn).strip().lower() == "auto" else str(raw_cur_conn)
        if cur_conn_lbl not in ("Auto", "8", "16", "24"):
            cur_conn_lbl = "Auto"
        self.var_direct_connections = tk.StringVar(value=cur_conn_lbl)
        self.seg_direct_connections = ctk.CTkSegmentedButton(
            dl_settings_card,
            values=["Auto", "8", "16", "24"],
            variable=self.var_direct_connections,
            width=220,
            height=30,
            fg_color=SURFACE,
            selected_color=ACCENT,
            selected_hover_color=ACCENT_HOVER,
            unselected_color=CARD_ALT,
            unselected_hover_color="#25344f",
            command=self._on_direct_connections_changed,
        )
        self.seg_direct_connections.grid(row=1, column=1, sticky="e", padx=18, pady=(2, 12))

        ctk.CTkFrame(dl_settings_card, fg_color=BORDER, height=1).grid(
            row=2, column=0, columnspan=2, sticky="ew", padx=18, pady=(0, 10)
        )

        engine_info_col = ctk.CTkFrame(dl_settings_card, fg_color="transparent")
        engine_info_col.grid(row=3, column=0, sticky="w", padx=18, pady=(0, 14))
        ctk.CTkLabel(
            engine_info_col,
            text="Moteur vidéo",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        ).pack(anchor="w")
        self.lbl_video_engine_status = ctk.CTkLabel(
            engine_info_col,
            text="Moteur vidéo prêt",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_SECONDARY,
            anchor="w",
        )
        self.lbl_video_engine_status.pack(anchor="w")

        self.btn_check_video_engine = ctk.CTkButton(
            dl_settings_card,
            text="Vérifier la mise à jour du moteur vidéo",
            width=268,
            height=34,
            corner_radius=10,
            fg_color=CARD_ALT,
            hover_color="#25344f",
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._on_check_video_engine_clicked,
        )
        self.btn_check_video_engine.grid(row=3, column=1, sticky="e", padx=18, pady=(0, 14))

        self.var_torrent_stop_seeding = tk.BooleanVar(
            value=bool(self.config_data.get("torrent_stop_seeding", True))
        )
        self.chk_torrent_stop_seeding = ctk.CTkCheckBox(
            dl_settings_card,
            text="Arrêter le partage BitTorrent une fois terminé",
            variable=self.var_torrent_stop_seeding,
            font=ctk.CTkFont(size=12),
            text_color=TEXT_PRIMARY,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            border_color=BORDER,
            command=self._on_torrent_stop_seeding_toggled,
        )
        self.chk_torrent_stop_seeding.grid(row=4, column=0, columnspan=2, sticky="w", padx=18, pady=(0, 8))

        self.var_defender_scan = tk.BooleanVar(
            value=bool(self.config_data.get("defender_scan_enabled", True))
        )
        self.chk_defender_scan = ctk.CTkCheckBox(
            dl_settings_card,
            text="Analyser automatiquement les fichiers téléchargés (Windows Defender)",
            variable=self.var_defender_scan,
            font=ctk.CTkFont(size=12),
            text_color=TEXT_PRIMARY,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            border_color=BORDER,
            command=self._on_defender_scan_toggled,
        )
        self.chk_defender_scan.grid(row=5, column=0, columnspan=2, sticky="w", padx=18, pady=(0, 8))

        tor_port_row = ctk.CTkFrame(dl_settings_card, fg_color="transparent")
        tor_port_row.grid(row=6, column=0, columnspan=2, sticky="ew", padx=18, pady=(0, 14))
        ctk.CTkLabel(
            tor_port_row,
            text="Port d'écoute BitTorrent (49152–65535) :",
            font=ctk.CTkFont(size=12),
            text_color=TEXT_SECONDARY,
        ).pack(side="left", padx=(0, 8))
        self.entry_torrent_port = ctk.CTkEntry(
            tor_port_row,
            width=96,
            height=30,
            corner_radius=8,
            fg_color=INPUT_BG,
            border_color=BORDER,
            text_color=TEXT_PRIMARY,
        )
        self.entry_torrent_port.insert(0, str(self.config_data.get("torrent_listen_port") or ""))
        self.entry_torrent_port.pack(side="left", padx=(0, 8))
        ctk.CTkButton(
            tor_port_row,
            text="Appliquer",
            width=88,
            height=30,
            corner_radius=8,
            fg_color=CARD_ALT,
            hover_color=HOVER_BG,
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._on_apply_torrent_port,
        ).pack(side="left")

        ctk.CTkButton(
            tor_port_row,
            text="Permissions des sites",
            width=168,
            height=30,
            corner_radius=8,
            fg_color=CARD_ALT,
            hover_color=HOVER_BG,
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._open_site_permissions_dialog,
        ).pack(side="right")

        # Carte Réseau, Pare-feu & Anti-blocage P2P
        net_card = ctk.CTkFrame(
            self.settings_scroll,
            fg_color=CARD_BG,
            corner_radius=12,
            border_width=1,
            border_color=BORDER,
        )
        net_card.grid(row=3, column=0, sticky="ew", padx=4, pady=(4, 8))
        net_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            net_card,
            text="Réseau, Pare-feu & Anti-blocage P2P",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=0, column=0, sticky="w", padx=18, pady=(14, 2))

        self.var_auto_disable_vpn = tk.BooleanVar(
            value=bool(self.config_data.get("auto_disable_vpn", False))
        )

        if sys.platform == "win32":
            ctk.CTkLabel(
                net_card,
                text="Autorisez NetDrop dans le pare-feu Windows (profils Privé et Public) pour éviter le blocage des connexions WebRTC directes.",
                font=ctk.CTkFont(size=11),
                text_color=TEXT_SECONDARY,
                anchor="w",
                justify="left",
                wraplength=540,
            ).grid(row=1, column=0, sticky="w", padx=18, pady=(0, 8))

            self.btn_firewall = ctk.CTkButton(
                net_card,
                text="Autoriser NetDrop dans le pare-feu Windows",
                width=290,
                height=36,
                fg_color=CARD_ALT,
                hover_color="#25344f",
                border_width=1,
                border_color=BORDER,
                font=ctk.CTkFont(size=12, weight="bold"),
                command=self._on_allow_firewall_clicked,
            )
            self.btn_firewall.grid(row=2, column=0, sticky="w", padx=18, pady=(0, 12))

            ctk.CTkCheckBox(
                net_card,
                text="Désactiver temporairement le VPN pendant un transfert (avancé, droits admin requis)",
                variable=self.var_auto_disable_vpn,
                checkbox_width=18,
                checkbox_height=18,
                fg_color=ACCENT,
                hover_color=ACCENT_HOVER,
                font=ctk.CTkFont(size=12),
            ).grid(row=3, column=0, sticky="w", padx=18, pady=(2, 2))

            ctk.CTkLabel(
                net_card,
                text=(
                    "Désactivé par défaut. La carte virtuelle VPN est automatiquement réactivée à la fin, "
                    "en cas d'annulation ou d'erreur. Peut être bloqué par certains antivirus."
                ),
                font=ctk.CTkFont(size=11),
                text_color=TEXT_SECONDARY,
                anchor="w",
                justify="left",
                wraplength=760,
            ).grid(row=4, column=0, sticky="w", padx=(42, 18), pady=(0, 8))

            self.lbl_network_status = ctk.CTkLabel(
                net_card,
                text="État réseau : vérification VPN en cours...",
                font=ctk.CTkFont(size=11),
                text_color=TEXT_SECONDARY,
                anchor="w",
                justify="left",
                wraplength=760,
            )
            self.lbl_network_status.grid(row=5, column=0, sticky="w", padx=18, pady=(0, 14))
        else:
            self.btn_firewall = None
            os_label = "macOS" if sys.platform == "darwin" else "cet OS"
            note = (
                "Sous macOS, si un transfert P2P est bloqué, autorisez NetDrop dans "
                "Réglages Système → Réseau → Coupe-feu (et ajoutez NetDrop aux exclusions "
                "de votre VPN / Split Tunneling si vous en utilisez un)."
                if sys.platform == "darwin"
                else "La configuration automatique du pare-feu et de la carte VPN est réservée à Windows."
            )
            ctk.CTkLabel(
                net_card,
                text=note,
                font=ctk.CTkFont(size=11),
                text_color=TEXT_SECONDARY,
                anchor="w",
                justify="left",
                wraplength=760,
            ).grid(row=1, column=0, sticky="w", padx=18, pady=(0, 8))

            self.lbl_network_status = ctk.CTkLabel(
                net_card,
                text=f"Configuration pare-feu / VPN gérée manuellement sous {os_label}.",
                font=ctk.CTkFont(size=11),
                text_color=CYAN,
                anchor="w",
                justify="left",
                wraplength=760,
            )
            self.lbl_network_status.grid(row=2, column=0, sticky="w", padx=18, pady=(0, 14))

        bridge_row = ctk.CTkFrame(net_card, fg_color="transparent")
        bridge_row.grid(row=9, column=0, sticky="ew", padx=18, pady=(4, 14))
        bridge_row.grid_columnconfigure(0, weight=1)
        self.lbl_settings_bridge_status = ctk.CTkLabel(
            bridge_row,
            text="Pont extension navigateur (127.0.0.1:47895) : vérification…",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_SECONDARY,
            anchor="w",
        )
        self.lbl_settings_bridge_status.grid(row=0, column=0, sticky="w")
        ctk.CTkButton(
            bridge_row,
            text="Redémarrer le pont",
            width=150,
            height=28,
            fg_color=CARD_ALT,
            hover_color="#25344f",
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=11),
            command=self._restart_browser_bridge,
        ).grid(row=0, column=1, sticky="e", padx=(8, 0))

        # Carte Accès distant & Explorateur P2P
        fs_card = ctk.CTkFrame(
            self.settings_scroll,
            fg_color=CARD_BG,
            corner_radius=12,
            border_width=1,
            border_color=BORDER,
        )
        fs_card.grid(row=4, column=0, sticky="ew", padx=4, pady=(4, 8))
        fs_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            fs_card,
            text="Accès distant & Explorateur P2P",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=0, column=0, sticky="w", padx=18, pady=(14, 2))

        ctk.CTkLabel(
            fs_card,
            text="Désactivé par défaut. Autorisez individuellement les PC appairés dans l'onglet « Appareils ».",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_SECONDARY,
            anchor="w",
        ).grid(row=1, column=0, sticky="w", padx=18, pady=(0, 8))

        self.var_remote_access = tk.BooleanVar(
            value=bool(self.config_data.get("remote_access_enabled", False))
        )
        ctk.CTkSwitch(
            fs_card,
            text="Autoriser l'accès distant à mes fichiers",
            variable=self.var_remote_access,
            progress_color=ACCENT,
            command=self._on_remote_settings_toggled,
        ).grid(row=2, column=0, sticky="w", padx=18, pady=4)

        self.var_remote_delete = tk.BooleanVar(
            value=bool(self.config_data.get("remote_allow_delete", False))
        )
        ctk.CTkSwitch(
            fs_card,
            text="Autoriser la suppression à distance",
            variable=self.var_remote_delete,
            progress_color=RED,
            command=self._on_remote_settings_toggled,
        ).grid(row=3, column=0, sticky="w", padx=18, pady=4)

        self.var_remote_notify = tk.BooleanVar(
            value=bool(self.config_data.get("remote_notify_access", True))
        )
        ctk.CTkSwitch(
            fs_card,
            text="Notifier lorsqu'un PC distant explore ou modifie mes fichiers",
            variable=self.var_remote_notify,
            progress_color=ACCENT,
            command=self._on_remote_settings_toggled,
        ).grid(row=4, column=0, sticky="w", padx=18, pady=(4, 10))

        ctk.CTkLabel(
            fs_card,
            text="Racines partagées autorisées",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=5, column=0, sticky="w", padx=18, pady=(4, 4))

        self.shared_roots_scroll = style_scrollable_frame(
            ctk.CTkScrollableFrame(
                fs_card,
                fg_color=INPUT_BG,
                corner_radius=10,
                height=96,
            )
        )
        self.shared_roots_scroll.grid(row=6, column=0, sticky="ew", padx=18, pady=(0, 8))
        self.shared_roots_scroll.grid_columnconfigure(0, weight=1)

        roots_btn_row = ctk.CTkFrame(fs_card, fg_color="transparent")
        roots_btn_row.grid(row=7, column=0, sticky="w", padx=18, pady=(0, 14))

        ctk.CTkButton(
            roots_btn_row,
            text="+ Ajouter un dossier...",
            width=160,
            height=32,
            fg_color=CARD_ALT,
            hover_color="#25344f",
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._add_shared_folder,
        ).grid(row=0, column=0, padx=(0, 8))

        default_drive = "/" if sys.platform != "win32" else "C:\\"
        drive_options = [d["path"] for d in list_local_drives()] or [default_drive]
        self.var_drive_choice = tk.StringVar(value=drive_options[0])
        self.menu_drive_choice = ctk.CTkOptionMenu(
            roots_btn_row,
            values=drive_options,
            variable=self.var_drive_choice,
            width=96,
            height=32,
            fg_color=SURFACE,
            button_color=CARD_ALT,
        )
        self.menu_drive_choice.grid(row=0, column=1, padx=(0, 6))

        ctk.CTkButton(
            roots_btn_row,
            text="+ Ajouter ce lecteur",
            width=142,
            height=32,
            fg_color=CARD_ALT,
            hover_color="#25344f",
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._add_shared_drive,
        ).grid(row=0, column=2)

        self._refresh_shared_roots_ui()

    # ------------------------------------------------------------------
    # Onglet Télécharger (yt-dlp + ffmpeg + HTTP direct multi-connexions)
    # ------------------------------------------------------------------

    def _build_download_tab(self) -> None:
        self.tab_download.grid_columnconfigure(0, weight=1)
        self.tab_download.grid_rowconfigure(0, weight=1)
        dl_page = ctk.CTkFrame(self.tab_download, fg_color="transparent")
        dl_page.grid(row=0, column=0, sticky="nsew", padx=24, pady=20)
        dl_page.grid_columnconfigure(0, weight=1)
        dl_page.grid_rowconfigure(3, weight=1)

        self._build_section_header(
            dl_page,
            "Télécharger",
            "Récupérez des vidéos (HLS multi-connexions, YouTube, TikTok) et fichiers en H.264/AAC.",
            row=0,
        )

        # Carte saisie URL
        url_card = ctk.CTkFrame(
            dl_page,
            fg_color=CARD_BG,
            corner_radius=14,
            border_width=1,
            border_color=BORDER,
        )
        url_card.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        url_card.grid_columnconfigure(0, weight=1)

        hdr = ctk.CTkFrame(url_card, fg_color="transparent")
        hdr.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 6))
        hdr.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            hdr,
            text="Télécharger une vidéo ou un fichier",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=0, sticky="w")

        tools_bar = ctk.CTkFrame(hdr, fg_color="transparent")
        tools_bar.grid(row=0, column=1, sticky="e")

        self.btn_open_extension = ctk.CTkButton(
            tools_bar,
            text="Extension navigateur",
            width=146,
            height=26,
            fg_color=CARD_ALT,
            hover_color="#25344f",
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=11),
            command=self._dl_open_extension_folder,
        )
        self.btn_open_extension.pack(side="left", padx=0)

        # Barre secondaire : Cookies de session & pop-ups IDM
        dl_prefs_row = ctk.CTkFrame(url_card, fg_color="transparent")
        dl_prefs_row.grid(row=2, column=0, sticky="ew", padx=14, pady=(0, 10))
        dl_prefs_row.grid_columnconfigure(3, weight=1)

        ctk.CTkLabel(
            dl_prefs_row,
            text="Cookies de session :",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=TEXT_SECONDARY,
        ).grid(row=0, column=0, padx=(0, 6))

        cookie_label_map = {
            "none": "Aucun (Auto)",
            "netdrop": "Navigateur intégré NetDrop",
            "chrome": "Chrome",
            "edge": "Edge",
            "brave": "Brave",
            "firefox": "Firefox",
            "file": "Fichier cookies.txt",
        }
        cur_ck_mode = str(self.config_data.get("yt_cookies_mode") or "none").lower()
        self.var_yt_cookies = tk.StringVar(value=cookie_label_map.get(cur_ck_mode, "Aucun (Auto)"))
        self.menu_yt_cookies = ctk.CTkOptionMenu(
            dl_prefs_row,
            values=["Aucun (Auto)", "Navigateur intégré NetDrop", "Chrome", "Edge", "Brave", "Firefox", "Importer cookies.txt…"],
            variable=self.var_yt_cookies,
            width=204,
            height=28,
            fg_color=CARD_ALT,
            button_color=ACCENT,
            button_hover_color=ACCENT_HOVER,
            dropdown_fg_color=CARD_BG,
            command=self._dl_on_cookies_changed,
        )
        self.menu_yt_cookies.grid(row=0, column=1, padx=(0, 6))

        self.btn_cookies_help = ctk.CTkButton(
            dl_prefs_row,
            text="?",
            width=28,
            height=28,
            corner_radius=6,
            fg_color=CARD_ALT,
            hover_color="#25344f",
            border_width=1,
            border_color=BORDER,
            text_color=CYAN,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._dl_show_cookies_help,
        )
        self.btn_cookies_help.grid(row=0, column=2, padx=(0, 8))

        cur_ck_file = str(self.config_data.get("yt_cookies_file") or "")
        ck_hint = f"({Path(cur_ck_file).name})" if (cur_ck_mode == "file" and cur_ck_file) else ""
        self.lbl_cookies_file = ctk.CTkLabel(
            dl_prefs_row,
            text=ck_hint,
            font=ctk.CTkFont(size=10),
            text_color=CYAN,
            anchor="w",
        )
        self.lbl_cookies_file.grid(row=0, column=3, sticky="w")

        self.var_show_dl_popups = tk.BooleanVar(value=bool(self.config_data.get("show_download_popups", True)))
        self.chk_show_dl_popups = ctk.CTkCheckBox(
            dl_prefs_row,
            text="Fenêtres pop-up (style IDM)",
            variable=self.var_show_dl_popups,
            font=ctk.CTkFont(size=11),
            text_color=TEXT_PRIMARY,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            command=self._dl_toggle_popups,
        )
        self.chk_show_dl_popups.grid(row=0, column=4, sticky="e")

        self.lbl_bridge_warn = ctk.CTkLabel(
            url_card,
            text="",
            font=ctk.CTkFont(size=10),
            text_color=ORANGE,
            anchor="w",
        )

        input_row = ctk.CTkFrame(url_card, fg_color="transparent")
        input_row.grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 12))
        input_row.grid_columnconfigure(0, weight=1)

        self.entry_dl_url = ctk.CTkEntry(
            input_row,
            placeholder_text="Collez un lien YouTube, TikTok, direct, magnet:? ou ouvrez un .torrent...",
            height=38,
            fg_color="#0f172a",
            border_color=BORDER,
            text_color=TEXT_PRIMARY,
        )
        self.entry_dl_url.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self.entry_dl_url.bind("<Return>", lambda _e: self._dl_analyze_clicked())

        ctk.CTkButton(
            input_row,
            text="Coller",
            width=74,
            height=38,
            fg_color=CARD_ALT,
            hover_color="#25344f",
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._dl_paste_url,
        ).grid(row=0, column=1, padx=(0, 6))

        ctk.CTkButton(
            input_row,
            text="Ouvrir .torrent",
            width=116,
            height=38,
            fg_color=CARD_ALT,
            hover_color="#25344f",
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._dl_open_torrent_file,
        ).grid(row=0, column=2, padx=(0, 6))

        self.btn_dl_analyze = ctk.CTkButton(
            input_row,
            text="Analyser",
            width=102,
            height=38,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._dl_analyze_clicked,
        )
        self.btn_dl_analyze.grid(row=0, column=3)

        # Carte résultat & options de téléchargement
        opts_card = ctk.CTkFrame(
            dl_page,
            fg_color=CARD_BG,
            corner_radius=14,
            border_width=1,
            border_color=BORDER,
        )
        opts_card.grid(row=2, column=0, sticky="ew", pady=(0, 12))
        opts_card.grid_columnconfigure(0, weight=1)

        info_row = ctk.CTkFrame(opts_card, fg_color="transparent")
        info_row.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 6))
        info_row.grid_columnconfigure(0, weight=1)

        self.lbl_dl_title = ctk.CTkLabel(
            info_row,
            text="Collez un lien puis cliquez sur « Analyser » (ou directement « Télécharger »).",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        )
        self.lbl_dl_title.grid(row=0, column=0, sticky="w")

        self.lbl_dl_info = ctk.CTkLabel(
            info_row,
            text="Durée : —",
            font=ctk.CTkFont(size=11),
            text_color=CYAN,
            anchor="w",
        )
        self.lbl_dl_info.grid(row=1, column=0, sticky="w", pady=(2, 0))

        ctrl_row = ctk.CTkFrame(opts_card, fg_color="transparent")
        ctrl_row.grid(row=1, column=0, sticky="ew", padx=14, pady=(4, 12))
        ctrl_row.grid_columnconfigure(1, weight=1)

        default_opts = default_quality_options()
        self._dl_quality_map = {q["label"]: q for q in default_opts}
        q_labels = [q["label"] for q in default_opts]
        self.var_dl_quality = tk.StringVar(value=q_labels[0])

        q_col = ctk.CTkFrame(ctrl_row, fg_color="transparent")
        q_col.grid(row=0, column=0, sticky="w", padx=(0, 12))
        ctk.CTkLabel(
            q_col,
            text="Qualité / Format",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_SECONDARY,
            anchor="w",
        ).pack(anchor="w", pady=(0, 2))
        self.menu_dl_quality = ctk.CTkOptionMenu(
            q_col,
            values=q_labels,
            variable=self.var_dl_quality,
            width=220,
            height=34,
            fg_color=CARD_ALT,
            button_color=ACCENT,
            button_hover_color=ACCENT_HOVER,
            dropdown_fg_color=CARD_BG,
        )
        self.menu_dl_quality.pack(anchor="w")

        dest_col = ctk.CTkFrame(ctrl_row, fg_color="transparent")
        dest_col.grid(row=0, column=1, sticky="ew", padx=(0, 12))
        dest_col.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            dest_col,
            text="Dossier de destination",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_SECONDARY,
            anchor="w",
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 2))

        self.entry_dl_dest = ctk.CTkEntry(
            dest_col,
            height=34,
            fg_color="#0f172a",
            border_color=BORDER,
            text_color=TEXT_PRIMARY,
        )
        self.entry_dl_dest.insert(0, str(self.config_data.get("receive_dir") or ""))
        self.entry_dl_dest.grid(row=1, column=0, sticky="ew", padx=(0, 6))

        ctk.CTkButton(
            dest_col,
            text="Parcourir",
            width=86,
            height=34,
            fg_color=CARD_ALT,
            hover_color="#25344f",
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=11),
            command=self._dl_browse_dest,
        ).grid(row=1, column=1)

        btn_col = ctk.CTkFrame(ctrl_row, fg_color="transparent")
        btn_col.grid(row=0, column=2, sticky="s")
        ctk.CTkLabel(btn_col, text=" ", font=ctk.CTkFont(size=11)).pack(pady=(0, 2))
        self.btn_dl_start = ctk.CTkButton(
            btn_col,
            text="Télécharger",
            image=get_icon("download", 15, TEXT_WHITE),
            compound="left",
            width=158,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
            command=self._dl_start_clicked,
            **make_3d_button_kwargs(active=True, corner_radius=10, height=40),
        )
        self.btn_dl_start.pack()

        # Liste des téléchargements en cours et récents
        list_card = ctk.CTkFrame(
            dl_page,
            fg_color=CARD_BG,
            corner_radius=14,
            border_width=1,
            border_color=BORDER,
        )
        list_card.grid(row=3, column=0, sticky="nsew")
        list_card.grid_columnconfigure(0, weight=1)
        list_card.grid_rowconfigure(1, weight=1)

        ctk.CTkLabel(
            list_card,
            text="Téléchargements en cours et récents",
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=0, sticky="w", padx=16, pady=(12, 6))

        self.downloads_scroll = style_scrollable_frame(
            ctk.CTkScrollableFrame(
                list_card,
                fg_color=INPUT_BG,
                corner_radius=10,
                border_width=1,
                border_color=BORDER,
            )
        )
        self.downloads_scroll.grid(row=1, column=0, sticky="nsew", padx=14, pady=(0, 14))
        self.downloads_scroll.grid_columnconfigure(0, weight=1)

        self.lbl_no_downloads = ctk.CTkLabel(
            self.downloads_scroll,
            text="Aucun téléchargement pour le moment.",
            font=ctk.CTkFont(family=FONT_FAMILY, size=12),
            text_color=TEXT_SECONDARY,
        )
        self.lbl_no_downloads.grid(row=0, column=0, pady=28)
        set_scrollbar_visible(self.downloads_scroll, False)

        # Accepter le glisser-déposer direct de fichiers .torrent dans l'onglet Télécharger
        if self.dnd_enabled and DND_FILES is not None:
            for dnd_w in (url_card, list_card, self.downloads_scroll):
                try:
                    dnd_w.drop_target_register(DND_FILES)  # type: ignore[attr-defined]
                    dnd_w.dnd_bind("<<Drop>>", self._on_dl_drop_torrent)  # type: ignore[attr-defined]
                except Exception:
                    pass

    def _should_run_silent_engine_check(self) -> bool:
        try:
            last_ts = float(self.config_data.get("last_engine_update_check") or 0.0)
        except (TypeError, ValueError):
            last_ts = 0.0
        return (time.time() - last_ts) >= ENGINE_UPDATE_INTERVAL_SECONDS

    def _schedule_silent_engine_update_check(self) -> None:
        if self._quitting:
            return
        need_media = find_ffmpeg() is None
        need_engine = self._should_run_silent_engine_check()
        if not need_media and not need_engine:
            return

        def _worker() -> None:
            if need_media:
                try:
                    ok_ff, msg_ff = download_ffmpeg_binary()
                    if ok_ff:
                        logger.info("Composant média installé silencieusement : %s", msg_ff)
                    else:
                        logger.warning("Installation silencieuse composant média échouée : %s", msg_ff)
                except Exception as exc:
                    logger.warning("Erreur installation silencieuse composant média : %s", exc)
            if need_engine:
                try:
                    ok_eng, msg_eng = update_ytdlp()
                    logger.info("Vérification silencieuse moteur vidéo (ok=%s) : %s", ok_eng, msg_eng)
                    if ok_eng and not self._quitting:
                        self.event_queue.put({"type": "engine_update_timestamp_saved", "ts": time.time()})
                except Exception as exc:
                    logger.warning("Erreur mise à jour silencieuse moteur vidéo : %s", exc)

        threading.Thread(target=_worker, name="NetDropSilentEngineCheck", daemon=True).start()

    def _on_check_video_engine_clicked(self) -> None:
        if self._checking_video_engine:
            return
        self._checking_video_engine = True
        if hasattr(self, "btn_check_video_engine"):
            self.btn_check_video_engine.configure(state="disabled", text="Vérification…")
        if hasattr(self, "lbl_video_engine_status"):
            self.lbl_video_engine_status.configure(text="Vérification en cours…", text_color=CYAN)

        def _worker() -> None:
            try:
                if find_ffmpeg() is None:
                    ok_ff, msg_ff = download_ffmpeg_binary()
                    logger.info("Installation composant média depuis Paramètres (ok=%s) : %s", ok_ff, msg_ff)
                old_ver = get_ytdlp_version()
                ok, raw_msg = update_ytdlp()
                new_ver = get_ytdlp_version()
                logger.info(
                    "Mise à jour moteur vidéo demandée (ok=%s, old=%s, new=%s) : %s",
                    ok, old_ver, new_ver, raw_msg,
                )
                updated = bool(ok and new_ver and old_ver and new_ver != old_ver)
                self.event_queue.put({
                    "type": "video_engine_update_result",
                    "ok": ok,
                    "updated": updated,
                })
            except Exception as exc:
                logger.warning("Erreur vérification moteur vidéo : %s", exc)
                self.event_queue.put({
                    "type": "video_engine_update_result",
                    "ok": False,
                    "updated": False,
                })

        threading.Thread(target=_worker, name="NetDropUpdateVideoEngine", daemon=True).start()

    def _dl_paste_url(self) -> None:
        try:
            text = self.clipboard_get().strip()
        except Exception:
            text = ""
        if text:
            self.entry_dl_url.delete(0, tk.END)
            self.entry_dl_url.insert(0, text)

    def _dl_browse_dest(self) -> None:
        current = self.entry_dl_dest.get().strip() or str(self.config_data.get("receive_dir") or "")
        folder = filedialog.askdirectory(title="Choisir le dossier de téléchargement", initialdir=current or None)
        if folder:
            self.entry_dl_dest.delete(0, tk.END)
            self.entry_dl_dest.insert(0, folder)

    def _dl_on_cookies_changed(self, label: str) -> None:
        mapping = {
            "Aucun (Auto)": "none",
            "Navigateur intégré NetDrop": "netdrop",
            "Chrome": "chrome",
            "Edge": "edge",
            "Brave": "brave",
            "Firefox": "firefox",
        }
        if label == "Importer cookies.txt…":
            chosen = filedialog.askopenfilename(
                title="Choisir un fichier cookies.txt (format Netscape)",
                filetypes=[("Fichiers texte", "*.txt"), ("Tous les fichiers", "*.*")],
            )
            if not chosen:
                cur_mode = str(self.config_data.get("yt_cookies_mode") or "none")
                inv = {
                    "none": "Aucun (Auto)",
                    "netdrop": "Navigateur intégré NetDrop",
                    "chrome": "Chrome",
                    "edge": "Edge",
                    "brave": "Brave",
                    "firefox": "Firefox",
                    "file": "Fichier cookies.txt",
                }
                self.var_yt_cookies.set(inv.get(cur_mode, "Aucun (Auto)"))
                return
            self.config_data["yt_cookies_mode"] = "file"
            self.config_data["yt_cookies_file"] = chosen
            self.var_yt_cookies.set("Fichier cookies.txt")
            if hasattr(self, "lbl_cookies_file"):
                self.lbl_cookies_file.configure(text=f"({Path(chosen).name})")
        else:
            mode = mapping.get(label, "none")
            self.config_data["yt_cookies_mode"] = mode
            if hasattr(self, "lbl_cookies_file"):
                self.lbl_cookies_file.configure(text="")
        save_config(self.config_data)
        self.downloader.set_cookies_config(
            str(self.config_data.get("yt_cookies_mode") or "none"),
            str(self.config_data.get("yt_cookies_file") or ""),
        )
        if not hasattr(self, "torrent_engine"):
            tor_port = int(self.config_data.get("torrent_listen_port") or 0)
            if not is_valid_torrent_listen_port(tor_port):
                tor_port = generate_high_random_port()
                self.config_data["torrent_listen_port"] = tor_port
                save_config(self.config_data)
            self.torrent_engine = TorrentEngine(
                on_event=self._on_downloader_event,
                stop_seeding_on_complete=bool(self.config_data.get("torrent_stop_seeding", True)),
                listen_port=tor_port,
            )
            self.after(1500, self._restore_saved_torrents_async)

    def _dl_show_cookies_help(self) -> None:
        messagebox.showinfo(
            "Aide — Cookies de session (cookies.txt)",
            "Quand Chrome ou Edge est ouvert, Windows verrouille sa base de cookies.\n\n"
            "La méthode la plus fiable (sans fermer votre navigateur) :\n"
            "1. Installez l'extension « Get cookies.txt LOCALLY » dans Chrome/Edge.\n"
            "2. Ouvrez le site (YouTube, Facebook, Instagram, TikTok…) connecté et exportez cookies.txt.\n"
            "3. Dans le menu « Cookies de session » de NetDrop, choisissez « Importer cookies.txt… ».",
        )

    def _dl_toggle_popups(self) -> None:
        self.config_data["show_download_popups"] = bool(self.var_show_dl_popups.get())
        save_config(self.config_data)

    def _dl_add_category(self, name: str) -> list[str]:
        cats = list(self.config_data.get("download_categories") or DEFAULT_CATEGORIES)
        clean = name.strip()
        if clean and clean not in cats:
            cats.append(clean)
            self.config_data["download_categories"] = cats
            save_config(self.config_data)
        return cats

    def _dl_remember_category_path(self, category: str, folder: str) -> None:
        cat_paths = dict(self.config_data.get("category_paths") or {})
        cat_paths[category] = folder
        self.config_data["category_paths"] = cat_paths
        save_config(self.config_data)

    def _restore_saved_torrents_async(self) -> None:
        if self._quitting or not hasattr(self, "torrent_engine"):
            return
        threading.Thread(
            target=lambda: self.torrent_engine.restore_saved_torrents(),
            name="NetDropTorrentRestore",
            daemon=True,
        ).start()

    def _on_torrent_stop_seeding_toggled(self) -> None:
        val = bool(self.var_torrent_stop_seeding.get())
        self.config_data["torrent_stop_seeding"] = val
        if hasattr(self, "torrent_engine"):
            self.torrent_engine.set_stop_seeding_on_complete(val)
        save_config(self.config_data)

    def _on_apply_torrent_port(self) -> None:
        raw = self.entry_torrent_port.get().strip() if hasattr(self, "entry_torrent_port") else ""
        try:
            port = int(raw)
        except ValueError:
            messagebox.showwarning("Port invalide", "Entrez un numéro de port entre 49152 et 65535.")
            return
        if not is_valid_torrent_listen_port(port):
            messagebox.showwarning(
                "Port non recommandé",
                "Choisissez un port entre 49152 et 65535 (la plage 6881–6889 est souvent bridée).",
            )
            return
        self.config_data["torrent_listen_port"] = port
        save_config(self.config_data)
        if hasattr(self, "torrent_engine"):
            try:
                self.torrent_engine.set_listen_port(port)
            except Exception as exc:
                messagebox.showwarning("Port d'écoute", str(exc))
                return
        messagebox.showinfo("Port mis à jour", f"Port d'écoute BitTorrent réglé sur {port}.")

    def _dl_open_torrent_file(self) -> None:
        path = filedialog.askopenfilename(
            title="Ouvrir un fichier .torrent — NetDrop",
            filetypes=[("Fichiers Torrent", "*.torrent"), ("Tous les fichiers", "*.*")],
        )
        if path:
            self._start_torrent_input(path)

    def _on_dl_drop_torrent(self, event: Any) -> None:
        raw = str(getattr(event, "data", "") or "").strip()
        if not raw:
            return
        try:
            paths = list(self.tk.splitlist(raw))
        except Exception:
            paths = [raw]
        for p in paths:
            s = str(p).strip().strip('"')
            if s.lower().endswith(".torrent") and Path(s).is_file():
                self._start_torrent_input(s)

    def _start_torrent_input(self, value: str, dest_dir: str = "") -> bool:
        val = str(value or "").strip()
        if not val or not hasattr(self, "torrent_engine"):
            return False
        allowed, reason = self.license_manager.can_start_download(kind="torrent")
        if not allowed:
            self._open_license_dialog(reason=reason)
            return True
        target_dir = dest_dir or str(get_default_torrents_dir())
        try:
            if is_magnet_url(val):
                did = self.torrent_engine.start_magnet(val, dest_dir=target_dir)
                if self.config_data.get("show_download_popups", True):
                    from torrent_engine import parse_magnet_metadata as _pmm
                    m_info = _pmm(val)
                    self._open_progress_dialog(did, url=val, filename=str(m_info.get("name") or "Téléchargement Torrent"))
                else:
                    self.tabs.set("Télécharger")
                return True
            if Path(val).is_file() and val.lower().endswith(".torrent"):
                did = self.torrent_engine.start_torrent_file(val, dest_dir=target_dir)
                if self.config_data.get("show_download_popups", True):
                    from torrent_engine import parse_torrent_file as _ptf
                    try:
                        t_name = str(_ptf(val).get("name") or Path(val).stem)
                    except Exception:
                        t_name = Path(val).stem
                    self._open_progress_dialog(did, url=val, filename=t_name)
                else:
                    self.tabs.set("Télécharger")
                return True
        except Exception as exc:
            logger.warning("Impossible de démarrer le torrent (%s) : %s", val, exc)
            messagebox.showwarning("Torrent", f"Impossible de démarrer ce téléchargement :\n{exc}")
            return True
        return False

    def _dl_analyze_clicked(self) -> None:
        if self._dl_analyzing:
            return
        url = self.entry_dl_url.get().strip()
        if not url:
            messagebox.showwarning("Lien requis", "Collez un lien vidéo, magnet:? ou fichier direct.")
            return
        if is_magnet_url(url) or (url.lower().endswith(".torrent") and Path(url).is_file()):
            self._start_torrent_input(url)
            self.entry_dl_url.delete(0, tk.END)
            return
        self._dl_analyzing = True
        self._dl_analysis = None
        self.btn_dl_analyze.configure(state="disabled", text="Analyse...")
        self.menu_dl_quality.configure(values=[ANALYZING_QUALITY_LABEL], state="disabled")
        self.var_dl_quality.set(ANALYZING_QUALITY_LABEL)
        self.lbl_dl_title.configure(text="Analyse du lien en cours...", text_color=CYAN)
        self.lbl_dl_info.configure(text="Récupération du titre, de la durée et des qualités...", text_color=TEXT_SECONDARY)
        ck_mode = str(self.config_data.get("yt_cookies_mode") or "none")
        ck_file = str(self.config_data.get("yt_cookies_file") or "")

        def _worker() -> None:
            res = analyze_url(url, cookies_mode=ck_mode, cookies_file=ck_file)
            self.event_queue.put({"type": "url_analysis_result", "result": res, "url": url})

        threading.Thread(target=_worker, name="NetDropAnalyzeURL", daemon=True).start()

    def _handle_url_analysis_result(self, res: dict[str, Any]) -> None:
        self._dl_analyzing = False
        self.btn_dl_analyze.configure(state="normal", text="Analyser")
        if not res.get("ok"):
            fallback_opts = list(self._dl_quality_map.values()) or default_quality_options()
            fb_labels = [q["label"] for q in fallback_opts]
            self.menu_dl_quality.configure(values=fb_labels, state="normal")
            if self.var_dl_quality.get() == ANALYZING_QUALITY_LABEL:
                self.var_dl_quality.set(fb_labels[0])
            err = str(res.get("error") or "Impossible d'analyser ce lien.")
            self.lbl_dl_title.configure(text="Échec de l'analyse", text_color=RED)
            self.lbl_dl_info.configure(text=err, text_color=ORANGE)
            return

        self._dl_analysis = res
        title = str(res.get("title") or "Vidéo")
        dur_str = str(res.get("duration_str") or "—")
        mode = str(res.get("mode") or "ytdlp")
        fsize = int(res.get("filesize") or 0)
        uploader = str(res.get("uploader") or "")

        parts = [f"Durée : {dur_str}"]
        if fsize > 0:
            parts.append(f"Taille : {format_bytes(fsize)}")
        if uploader:
            parts.append(uploader)
        if mode == "direct":
            parts.append("Lien direct (reprise & multi-connexions)" if res.get("supports_range") else "Lien direct HTTP")

        self.lbl_dl_title.configure(text=title, text_color=TEXT_PRIMARY)
        self.lbl_dl_info.configure(text="  •  ".join(parts), text_color=CYAN)

        qualities = list(res.get("qualities") or default_quality_options())
        self._dl_quality_map = {q["label"]: q for q in qualities}
        labels = [q["label"] for q in qualities]
        self.menu_dl_quality.configure(values=labels, state="normal")
        self.var_dl_quality.set(labels[0])

    def _open_download_info_dialog(
        self,
        url: str,
        initial_title: str = "",
        analysis: Optional[dict[str, Any]] = None,
        http_headers: Optional[dict[str, str]] = None,
        master_url: str = "",
        source: str = "",
        page_url: str = "",
    ) -> DownloadInfoDialog:
        qualities = list((analysis or {}).get("qualities") or default_quality_options())
        default_dir = self.entry_dl_dest.get().strip() or str(self.config_data.get("receive_dir") or "")
        mode = str((analysis or {}).get("mode") or "ytdlp")
        fsize = int((analysis or {}).get("filesize") or 0)
        eff_headers = dict(http_headers or {})
        eff_ck_mode = str(self.config_data.get("yt_cookies_mode") or "none")
        eff_ck_file = str(self.config_data.get("yt_cookies_file") or "")
        if source == "inapp_browser" and eff_ck_mode == "none":
            try:
                from browser_view import get_browser_cookies_txt_path
                ck_path = get_browser_cookies_txt_path()
                if ck_path.is_file() and ck_path.stat().st_size > 100:
                    eff_ck_mode = "netdrop"
            except Exception:
                pass
        direct_info = None
        if analysis and mode == "direct":
            direct_info = {
                "ok": True,
                "url": str(analysis.get("url") or url),
                "filename": str(analysis.get("direct_filename") or initial_title),
                "total_bytes": fsize,
                "supports_range": bool(analysis.get("supports_range")),
                "range_probed": bool(analysis.get("range_probed", True)),
                "content_type": str(analysis.get("content_type") or ""),
            }

        def _on_start_payload(payload: dict[str, Any]) -> None:
            q_obj = dict(payload["quality"] or {})
            req_h = self._extract_requested_height(q_obj)
            dl_kind = self._classify_download_kind(str(payload.get("url") or ""), str(payload.get("mode") or ""))
            active_dl = self.downloader.get_active_download_count()
            allowed_dl, reason_dl = self.license_manager.can_start_download(
                kind=dl_kind,
                active_downloads_count=active_dl,
                is_queue_or_batch=False,
            )
            if not allowed_dl:
                self._open_license_dialog(reason=reason_dl)
                return
            if dl_kind != "direct":
                allowed, reason = self.license_manager.can_start_video_download(
                    requested_height=req_h,
                    active_downloads_count=active_dl,
                    is_queue_or_batch=False,
                )
                if not allowed:
                    self._open_license_dialog(reason=reason)
                    return
            constraints = self.license_manager.get_video_download_constraints()
            if constraints.get("max_height") and not q_obj.get("is_audio") and str(q_obj.get("id") or "best") == "best":
                q_obj["max_height"] = int(constraints["max_height"])
            did = self.downloader.start_download(
                url=payload["url"],
                quality=q_obj,
                dest_dir=payload["dest_dir"],
                title=payload["title"],
                mode=payload["mode"],
                direct_info=payload.get("direct_info"),
                custom_filename=payload.get("custom_filename", ""),
                category=payload.get("category", "Autres"),
                description=payload.get("description", ""),
                http_headers=payload.get("http_headers") or eff_headers,
                max_workers_override=constraints.get("max_workers"),
                page_url=payload.get("page_url") or page_url,
            )
            if dl_kind != "direct":
                self.license_manager.record_video_download()
            self._refresh_license_ui()
            self._open_progress_dialog(did, payload["url"], payload.get("custom_filename") or payload["title"])

        def _on_queue_payload(payload: dict[str, Any]) -> None:
            dl_kind = self._classify_download_kind(str(payload.get("url") or ""), str(payload.get("mode") or ""))
            allowed_q, reason_q = self.license_manager.can_start_download(
                kind=dl_kind,
                active_downloads_count=self.downloader.get_active_download_count(),
                is_queue_or_batch=True,
            )
            if not allowed_q:
                self._open_license_dialog(reason=reason_q)
                return
            self.downloader.queue_download(
                url=payload["url"],
                quality=payload["quality"],
                dest_dir=payload["dest_dir"],
                title=payload["title"],
                mode=payload["mode"],
                direct_info=payload.get("direct_info"),
                custom_filename=payload.get("custom_filename", ""),
                category=payload.get("category", "Autres"),
                description=payload.get("description", ""),
                http_headers=payload.get("http_headers") or eff_headers,
            )

        dlg = DownloadInfoDialog(
            master=self,
            url=url,
            default_dir=default_dir,
            qualities=qualities,
            categories=list(self.config_data.get("download_categories") or DEFAULT_CATEGORIES),
            category_paths=dict(self.config_data.get("category_paths") or {}),
            initial_title=str((analysis or {}).get("title") or initial_title),
            initial_filesize=fsize,
            initial_mode=mode,
            initial_direct_info=direct_info,
            initial_http_headers=eff_headers,
            initial_page_url=page_url,
            on_start=_on_start_payload,
            on_queue=_on_queue_payload,
            on_add_category=self._dl_add_category,
            on_remember_category_path=self._dl_remember_category_path,
            analyzing=(analysis is None),
        )
        self._active_info_dialogs[url] = dlg
        if hasattr(self, "browser_view"):
            try:
                self.browser_view.track_modal(dlg)
            except Exception:
                pass
        if analysis:
            dlg.apply_analysis(analysis)
        else:
            def _bg_analyze() -> None:
                res = analyze_url(
                    url,
                    cookies_mode=eff_ck_mode,
                    cookies_file=eff_ck_file,
                    http_headers=eff_headers or None,
                    title_hint=initial_title,
                    master_url=master_url,
                    page_url=page_url,
                )
                self.event_queue.put({"type": "url_analysis_result", "result": res, "url": url})

            threading.Thread(target=_bg_analyze, name="NetDropAnalyzePopup", daemon=True).start()
        return dlg

    def _open_progress_dialog(self, download_id: str, url: str = "", filename: str = "") -> DownloadProgressDialog:
        existing = self.progress_dialogs.get(download_id)
        if existing is not None and existing.winfo_exists():
            try:
                existing.lift()
                existing.focus_force()
            except Exception:
                pass
            return existing

        last_ev = self._dl_last_events.get(download_id) or {}
        eff_url = url or str(last_ev.get("url") or "")
        eff_name = filename or str(last_ev.get("title") or "Téléchargement")
        peers = [p for p in self.config_data.get("peers", []) if isinstance(p, dict) and p.get("id")]
        is_tor = (str(last_ev.get("mode") or "") == "torrent") or (
            hasattr(self, "torrent_engine") and self.torrent_engine.has_download(download_id)
        )
        dlg = DownloadProgressDialog(
            master=self,
            download_id=download_id,
            url=eff_url,
            filename=eff_name,
            peers=peers,
            on_pause=self._dl_pause,
            on_resume=self._dl_resume,
            on_cancel=self._dl_cancel,
            on_rate_limit=self._dl_rate_limit,
            on_open_file=open_file_default,
            on_open_folder=open_in_explorer,
            on_close=self._on_progress_dialog_closed,
            on_refresh_link=self._dl_refresh_link,
            mode="torrent" if is_tor else str(last_ev.get("mode") or ""),
            on_upload_rate_limit=self._dl_upload_rate_limit,
            on_stop_seeding_change=self._dl_torrent_stop_seeding,
            initial_stop_seeding=bool(self.config_data.get("torrent_stop_seeding", True)),
        )
        self.progress_dialogs[download_id] = dlg
        if last_ev:
            dlg.update_state(last_ev)
        return dlg

    def _on_progress_dialog_closed(self, download_id: str) -> None:
        dlg = self.progress_dialogs.get(download_id)
        if dlg is not None:
            try:
                self._dl_completion_opts[download_id] = dlg.get_completion_options()
            except Exception:
                pass
        self.progress_dialogs.pop(download_id, None)

    def _dl_pause(self, download_id: str) -> None:
        if hasattr(self, "torrent_engine") and self.torrent_engine.has_download(download_id):
            self.torrent_engine.pause(download_id)
            return
        self.downloader.pause_download(download_id)

    def _dl_resume(self, download_id: str) -> None:
        if hasattr(self, "torrent_engine") and self.torrent_engine.has_download(download_id):
            self.torrent_engine.resume(download_id)
            return
        self.downloader.resume_download(download_id)

    def _dl_refresh_link(self, download_id: str) -> None:
        ctx = self.downloader.get_download_context(download_id)
        if not ctx:
            messagebox.showwarning("Rafraîchir le lien", "Contexte de reprise introuvable pour ce téléchargement.")
            return
        fname = str(ctx.get("filename") or "fichier")
        referer_url = str(ctx.get("referer") or "")

        dlg = ctk.CTkToplevel(self)
        dlg.title("Rafraîchir le lien — NetDrop")
        dlg.geometry("500x260")
        dlg.resizable(False, False)
        dlg.configure(fg_color=BG_DARK)
        if hasattr(self, "browser_view"):
            try:
                self.browser_view.track_modal(dlg)
            except Exception:
                pass
        dlg.grab_set()

        card = ctk.CTkFrame(dlg, fg_color=CARD_BG, corner_radius=12, border_width=1, border_color=BORDER)
        card.pack(fill="both", expand=True, padx=14, pady=14)

        ctk.CTkLabel(
            card,
            text=f"Rafraîchir le lien : {fname}",
            font=ctk.CTkFont(family=FONT_FAMILY, size=14, weight="bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        ).pack(fill="x", padx=16, pady=(14, 4))
        ctk.CTkLabel(
            card,
            text="Ouvrez la page d'origine pour capter automatiquement le nouveau lien, ou collez-le manuellement.",
            font=ctk.CTkFont(family=FONT_FAMILY, size=11),
            text_color=TEXT_SECONDARY,
            wraplength=440,
            justify="left",
            anchor="w",
        ).pack(fill="x", padx=16, pady=(0, 12))

        entry_manual = ctk.CTkEntry(
            card,
            height=34,
            corner_radius=10,
            fg_color=INPUT_BG,
            border_color=BORDER,
            text_color=TEXT_PRIMARY,
            placeholder_text="https://... (coller le nouveau lien)",
        )
        entry_manual.pack(fill="x", padx=16, pady=(0, 12))

        btn_row = ctk.CTkFrame(card, fg_color="transparent")
        btn_row.pack(fill="x", padx=16, pady=(0, 12))

        def _do_auto() -> None:
            dlg.destroy()
            if not hasattr(self, "browser_view"):
                self._dl_refresh_manual_prompt(download_id)
                return
            self.tabs.set("Navigateur")
            self.browser_view.start_link_refresh_capture(
                download_id=download_id,
                filename=fname,
                referer_url=referer_url,
                on_captured=lambda d_id, pl: self._apply_refreshed_link(
                    d_id,
                    str(pl.get("url") or ""),
                    http_headers=dict(pl.get("http_headers") or {}),
                ),
                on_manual=self._dl_refresh_manual_prompt,
            )

        def _do_manual() -> None:
            val = entry_manual.get().strip()
            if not val:
                messagebox.showwarning("Lien requis", "Collez d'abord le nouveau lien HTTP/HTTPS.", parent=dlg)
                return
            dlg.destroy()
            self._apply_refreshed_link(download_id, val)

        ctk.CTkButton(
            btn_row,
            text="Ouvrir la page d'origine (auto)",
            height=36,
            corner_radius=10,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=_do_auto,
        ).pack(side="left", padx=(0, 8))
        ctk.CTkButton(
            btn_row,
            text="Coller un nouveau lien",
            height=36,
            corner_radius=10,
            fg_color=CARD_ALT,
            hover_color=HOVER_BG,
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=_do_manual,
        ).pack(side="left", padx=(0, 8))
        ctk.CTkButton(
            btn_row,
            text="Annuler",
            width=76,
            height=36,
            corner_radius=10,
            fg_color="#2B1418",
            hover_color=RED_HOVER,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            command=dlg.destroy,
        ).pack(side="right")

    def _dl_refresh_manual_prompt(self, download_id: str) -> None:
        in_dlg = ctk.CTkInputDialog(
            text="Collez le nouveau lien de téléchargement (http:// ou https://) :",
            title="Coller un nouveau lien",
        )
        new_u = (in_dlg.get_input() or "").strip()
        if new_u:
            if hasattr(self, "browser_view"):
                self.browser_view.cancel_link_refresh_capture()
            self._apply_refreshed_link(download_id, new_u)

    def _apply_refreshed_link(
        self,
        download_id: str,
        new_url: str,
        http_headers: Optional[dict[str, str]] = None,
        force_restart_on_mismatch: bool = False,
    ) -> None:
        def _worker() -> None:
            res = self.downloader.refresh_link(
                download_id,
                new_url,
                http_headers=http_headers,
                force_restart_on_mismatch=force_restart_on_mismatch,
            )

            def _ui_done() -> None:
                if res.get("ok"):
                    return
                if res.get("size_mismatch"):
                    exp_s = format_bytes(int(res.get("expected_size") or 0))
                    new_s = format_bytes(int(res.get("new_size") or 0))
                    ok_restart = messagebox.askyesno(
                        "Taille différente",
                        f"La taille du nouveau lien ({new_s}) diffère du téléchargement partiel ({exp_s}).\n\n"
                        "Voulez-vous redémarrer le téléchargement depuis 0 % ?",
                    )
                    if ok_restart:
                        self._apply_refreshed_link(
                            download_id,
                            new_url,
                            http_headers=http_headers,
                            force_restart_on_mismatch=True,
                        )
                    return
                messagebox.showwarning(
                    "Rafraîchir le lien",
                    str(res.get("error") or "Impossible de reprendre avec ce lien."),
                )

            if not self._quitting:
                self.after(0, _ui_done)

        threading.Thread(target=_worker, name="NetDropRefreshLink", daemon=True).start()

    def _dismiss_update_banner(self) -> None:
        self.update_banner.grid_forget()
        if hasattr(self, "browser_view"):
            try:
                self.after(20, self.browser_view.reposition_download_bubble)
            except Exception:
                pass

    def _dl_retry_from_bubble(self, download_id: str) -> None:
        if hasattr(self, "torrent_engine") and self.torrent_engine.has_download(download_id):
            self.torrent_engine.resume(download_id)
            return
        last_ev = self._dl_last_events.get(download_id) or {}
        if str(last_ev.get("status") or "") == "link_expired":
            self._dl_refresh_link(download_id)
            return
        self.downloader.resume_download(download_id)

    def _dl_rate_limit(self, download_id: str, bytes_per_sec: int) -> None:
        if hasattr(self, "torrent_engine") and self.torrent_engine.has_download(download_id):
            self.torrent_engine.set_download_limit(download_id, bytes_per_sec)
            return
        self.downloader.set_rate_limit(download_id, bytes_per_sec)

    def _dl_upload_rate_limit(self, download_id: str, bytes_per_sec: int) -> None:
        if hasattr(self, "torrent_engine") and self.torrent_engine.has_download(download_id):
            self.torrent_engine.set_upload_limit(download_id, bytes_per_sec)

    def _dl_torrent_stop_seeding(self, download_id: str, enabled: bool) -> None:
        if hasattr(self, "torrent_engine") and self.torrent_engine.has_download(download_id):
            self.torrent_engine.set_torrent_stop_seeding(download_id, enabled)

    def _on_downloader_event(self, event: dict[str, Any]) -> None:
        """Route immédiatement les événements de téléchargement vers le thread principal Tk."""
        if self._quitting:
            return
        try:
            self.after(0, lambda ev=dict(event): self._handle_engine_event(ev) if not self._quitting else None)
        except Exception:
            try:
                self.event_queue.put(event)
            except Exception:
                pass

    def _refresh_bridge_status_ui(self, bridge_ok: bool) -> None:
        if bridge_ok:
            if hasattr(self, "lbl_bridge_warn"):
                self.lbl_bridge_warn.grid_forget()
            if hasattr(self, "lbl_settings_bridge_status"):
                self.lbl_settings_bridge_status.configure(
                    text=f"● Pont extension navigateur : actif sur http://127.0.0.1:{self.browser_bridge.bound_port}",
                    text_color=GREEN,
                )
        else:
            err = self.browser_bridge.last_error or "port 47895 déjà utilisé"
            if hasattr(self, "lbl_bridge_warn"):
                self.lbl_bridge_warn.configure(
                    text=f"Pont extension (port 47895) indisponible : {err}",
                    text_color=ORANGE,
                )
                self.lbl_bridge_warn.grid(row=3, column=0, sticky="w", padx=14, pady=(0, 8))
            if hasattr(self, "lbl_settings_bridge_status"):
                self.lbl_settings_bridge_status.configure(
                    text=f"Pont extension navigateur (127.0.0.1:47895) indisponible : {err}",
                    text_color=ORANGE,
                )

    def _verify_browser_bridge_async(self) -> None:
        """Vérifie activement au démarrage que http://127.0.0.1:47895/status répond {ok: true}."""
        def _worker() -> None:
            import urllib.request
            port = self.browser_bridge.port
            for _attempt in range(5):
                if self._quitting:
                    return
                if not self.browser_bridge.running:
                    self.browser_bridge.start()
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/status", timeout=2.0) as resp:
                        data = json.loads(resp.read().decode("utf-8"))
                        if resp.status == 200 and data.get("ok"):
                            if not self._quitting:
                                self.after(0, lambda: self._refresh_bridge_status_ui(True) if not self._quitting else None)
                            return
                except Exception:
                    time.sleep(0.5)
            if not self._quitting:
                self.after(0, lambda: self._refresh_bridge_status_ui(self.browser_bridge.running) if not self._quitting else None)

        threading.Thread(target=_worker, name="NetDropVerifyBridge", daemon=True).start()

    def _restart_browser_bridge(self) -> None:
        try:
            self.browser_bridge.stop()
        except Exception:
            pass
        ok = self.browser_bridge.start()
        self._refresh_bridge_status_ui(ok)

    def _dl_start_clicked(self) -> None:
        url = self.entry_dl_url.get().strip()
        if not url:
            messagebox.showwarning("Lien requis", "Collez un lien vidéo, magnet:? ou fichier direct.")
            return
        if is_magnet_url(url) or (url.lower().endswith(".torrent") and Path(url).is_file()):
            self._start_torrent_input(url)
            self.entry_dl_url.delete(0, tk.END)
            return
        dest_dir = self.entry_dl_dest.get().strip() or str(self.config_data.get("receive_dir") or "")
        if not dest_dir:
            messagebox.showwarning("Destination requise", "Choisissez un dossier de destination.")
            return

        analysis = self._dl_analysis if (self._dl_analysis and self._dl_analysis.get("url") == url) else None
        chosen_label = self.var_dl_quality.get()
        quality = self._dl_quality_map.get(chosen_label) or default_quality_options()[0]
        is_direct_url = _is_likely_direct_binary(url)
        mode = str(analysis.get("mode") if analysis else ("direct" if is_direct_url else "ytdlp"))
        title = str(analysis.get("title") if analysis else url)
        eff_dest_dir = dest_dir
        if mode == "direct" and Path(dest_dir).name.lower() == "netdrop":
            try:
                eff_dest_dir = str(get_category_download_dir(title if analysis else url, base_dir=Path(dest_dir)))
            except Exception:
                eff_dest_dir = dest_dir
        direct_info = None
        if analysis and mode == "direct":
            direct_info = {
                "ok": True,
                "url": str(analysis.get("url") or url),
                "filename": str(analysis.get("direct_filename") or title),
                "total_bytes": int(analysis.get("filesize") or 0),
                "supports_range": bool(analysis.get("supports_range")),
                "range_probed": bool(analysis.get("range_probed", True)),
                "content_type": str(analysis.get("content_type") or ""),
            }

        # Lancement depuis l'interface principale : progression intégrée dans l'onglet Télécharger
        # (les fenêtres pop-up IDM sont réservées aux requêtes venant de l'extension navigateur).
        q_obj = dict(quality or {})
        dl_kind = self._classify_download_kind(url, mode)
        active_dl = self.downloader.get_active_download_count()
        allowed_dl, reason_dl = self.license_manager.can_start_download(
            kind=dl_kind,
            active_downloads_count=active_dl,
            is_queue_or_batch=False,
        )
        if not allowed_dl:
            self._open_license_dialog(reason=reason_dl)
            return
        if dl_kind != "direct":
            allowed, reason = self.license_manager.can_start_video_download(
                requested_height=self._extract_requested_height(q_obj),
                active_downloads_count=active_dl,
                is_queue_or_batch=False,
            )
            if not allowed:
                self._open_license_dialog(reason=reason)
                return
        constraints = self.license_manager.get_video_download_constraints()
        if constraints.get("max_height") and not q_obj.get("is_audio") and str(q_obj.get("id") or "best") == "best":
            q_obj["max_height"] = int(constraints["max_height"])
        self.downloader.start_download(
            url=url,
            quality=q_obj,
            dest_dir=eff_dest_dir,
            title=title,
            mode=mode,
            direct_info=direct_info,
            max_workers_override=constraints.get("max_workers"),
        )
        if dl_kind != "direct":
            self.license_manager.record_video_download()
        self._refresh_license_ui()

    def _dl_cancel(self, download_id: str) -> None:
        if hasattr(self, "torrent_engine") and self.torrent_engine.has_download(download_id):
            self.torrent_engine.cancel(download_id)
            return
        self.downloader.cancel_download(download_id)

    def _dl_dismiss_card(self, download_id: str) -> None:
        card = self.download_cards.pop(download_id, None)
        if card is not None:
            card.destroy()
        if not self.download_cards:
            self.lbl_no_downloads.grid(row=0, column=0, pady=28)

    def _dl_send_to_pc(self, saved_path: str) -> None:
        if not saved_path or not Path(saved_path).exists():
            messagebox.showwarning("Fichier introuvable", "Le fichier téléchargé n'existe plus à cet emplacement.")
            return
        self._add_selected_paths([saved_path])
        self.tabs.set("Envoyer")

    def _dl_send_to_phone(self, saved_path: str) -> None:
        if not saved_path or not Path(saved_path).exists():
            messagebox.showwarning("Fichier introuvable", "Le fichier téléchargé n'existe plus à cet emplacement.")
            return
        self._add_phone_selected_paths([saved_path])
        self.tabs.set("Téléphone")

    def _dl_open_extension_folder(self) -> None:
        ext_dir = get_extension_dir()
        if not (ext_dir / "manifest.json").is_file():
            messagebox.showwarning(
                "Extension introuvable",
                f"Le dossier browser-extension est introuvable :\n{ext_dir}",
            )
            return
        open_in_explorer(str(ext_dir))
        messagebox.showinfo(
            "Installer l'extension NetDrop (Chrome / Edge / Brave)",
            "Pour activer le bouton flottant « Télécharger avec NetDrop » sur vos vidéos :\n\n"
            "1. Ouvrez chrome://extensions (ou edge://extensions / brave://extensions).\n"
            "2. Activez « Mode développeur » en haut à droite.\n"
            "3. Cliquez sur « Charger l'extension non empaquetée » et sélectionnez :\n"
            f"{ext_dir}",
        )

    # ------------------------------------------------------------------
    # Onglet Explorateur de fichiers distant (100 % P2P)
    # ------------------------------------------------------------------

    def _build_explorer_tab(self) -> None:
        self.tab_explorer.grid_columnconfigure(0, weight=1)
        self.tab_explorer.grid_rowconfigure(0, weight=1)
        exp_page = ctk.CTkFrame(self.tab_explorer, fg_color="transparent")
        exp_page.grid(row=0, column=0, sticky="nsew", padx=24, pady=20)
        exp_page.grid_columnconfigure(0, weight=1)
        exp_page.grid_rowconfigure(3, weight=1)

        exp_hdr = self._build_section_header(
            exp_page,
            "Explorateur",
            "Parcourez les dossiers partagés d'un PC distant autorisé et déposez vos fichiers en P2P.",
            row=0,
        )
        ctk.CTkButton(
            exp_hdr,
            text="← Retour à Envoyer",
            width=142,
            height=30,
            corner_radius=8,
            fg_color=CARD_ALT,
            hover_color=HOVER_BG,
            border_width=1,
            border_color=BORDER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            command=lambda: self.tabs.set("Envoyer"),
        ).grid(row=0, column=1, rowspan=2, sticky="e", padx=(12, 0))

        # Barre supérieure : choix PC, Retour, Actualiser
        top_bar = ctk.CTkFrame(
            exp_page,
            fg_color=CARD_BG,
            corner_radius=14,
            border_width=1,
            border_color=BORDER,
        )
        top_bar.grid(row=1, column=0, sticky="ew", pady=(0, 8))
        top_bar.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            top_bar,
            text="PC distant :",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=0, column=0, padx=(14, 6), pady=10)

        self.var_explorer_peer = tk.StringVar(value="Aucun PC en ligne")
        self.menu_explorer_peer = ctk.CTkOptionMenu(
            top_bar,
            values=["Aucun PC en ligne"],
            variable=self.var_explorer_peer,
            fg_color=SURFACE,
            button_color=CARD_ALT,
            height=32,
            command=self._on_explorer_peer_selected,
        )
        self.menu_explorer_peer.grid(row=0, column=1, sticky="w", padx=(0, 8), pady=10)

        self.btn_exp_back = ctk.CTkButton(
            top_bar,
            text="← Retour",
            width=88,
            height=32,
            fg_color=CARD_ALT,
            hover_color="#25344f",
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=12),
            command=self._explorer_go_back,
        )
        self.btn_exp_back.grid(row=0, column=2, padx=4, pady=10)

        self.btn_exp_refresh = ctk.CTkButton(
            top_bar,
            text="Actualiser",
            width=96,
            height=32,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._explorer_refresh,
        )
        self.btn_exp_refresh.grid(row=0, column=3, padx=(4, 14), pady=10)

        # Barre de chemin (fil d'Ariane)
        path_bar = ctk.CTkFrame(
            exp_page,
            fg_color=INPUT_BG,
            corner_radius=10,
            border_width=1,
            border_color=BORDER,
        )
        path_bar.grid(row=2, column=0, sticky="ew", pady=(0, 10))
        path_bar.grid_columnconfigure(0, weight=1)

        self.lbl_explorer_path = ctk.CTkLabel(
            path_bar,
            text="Sélectionnez un PC en ligne et cliquez sur Actualiser.",
            font=ctk.CTkFont(family=MONO_FAMILY, size=12),
            text_color=CYAN,
            anchor="w",
        )
        self.lbl_explorer_path.grid(row=0, column=0, sticky="ew", padx=12, pady=8)

        # Zone principale : liste des racines / dossiers / fichiers
        list_card = ctk.CTkFrame(
            exp_page,
            fg_color=CARD_BG,
            corner_radius=14,
            border_width=1,
            border_color=BORDER,
        )
        list_card.grid(row=3, column=0, sticky="nsew", pady=(0, 10))
        list_card.grid_columnconfigure(0, weight=1)
        list_card.grid_rowconfigure(1, weight=1)

        hdr = ctk.CTkFrame(list_card, fg_color="transparent")
        hdr.grid(row=0, column=0, sticky="ew", padx=16, pady=(10, 4))
        hdr.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(hdr, text="Nom", font=ctk.CTkFont(size=11, weight="bold"), text_color=TEXT_SECONDARY, anchor="w").grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(hdr, text="Taille", width=100, font=ctk.CTkFont(size=11, weight="bold"), text_color=TEXT_SECONDARY, anchor="e").grid(row=0, column=1, padx=8)
        ctk.CTkLabel(hdr, text="Modifié le", width=130, font=ctk.CTkFont(size=11, weight="bold"), text_color=TEXT_SECONDARY, anchor="e").grid(row=0, column=2, padx=(8, 4))

        self.explorer_scroll = style_scrollable_frame(ctk.CTkScrollableFrame(list_card, fg_color="transparent"))
        self.explorer_scroll.grid(row=1, column=0, sticky="nsew", padx=8, pady=(0, 10))
        self.explorer_scroll.grid_columnconfigure(0, weight=1)

        if self.dnd_enabled and DND_FILES is not None:
            for dnd_w in (list_card, self.explorer_scroll):
                try:
                    dnd_w.drop_target_register(DND_FILES)  # type: ignore[attr-defined]
                    dnd_w.dnd_bind("<<Drop>>", self._on_explorer_drop_files)  # type: ignore[attr-defined]
                except Exception:
                    pass

        # Barre d'actions
        actions = ctk.CTkFrame(exp_page, fg_color="transparent")
        actions.grid(row=4, column=0, sticky="ew", pady=(0, 6))

        self.btn_exp_mkdir = ctk.CTkButton(
            actions,
            text="Nouveau dossier",
            width=128,
            height=34,
            fg_color=CARD_ALT,
            hover_color="#25344f",
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._explorer_mkdir,
        )
        self.btn_exp_mkdir.grid(row=0, column=0, padx=(0, 6))

        self.btn_exp_upload = ctk.CTkButton(
            actions,
            text="Déposer ici...",
            width=120,
            height=34,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._explorer_upload_here,
        )
        self.btn_exp_upload.grid(row=0, column=1, padx=6)

        self.btn_exp_download = ctk.CTkButton(
            actions,
            text="Télécharger",
            width=116,
            height=34,
            fg_color=CARD_ALT,
            hover_color="#25344f",
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._explorer_download_selected,
        )
        self.btn_exp_download.grid(row=0, column=2, padx=6)

        self.btn_exp_rename = ctk.CTkButton(
            actions,
            text="Renommer",
            width=102,
            height=34,
            fg_color=CARD_ALT,
            hover_color="#25344f",
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=12),
            command=self._explorer_rename_selected,
        )
        self.btn_exp_rename.grid(row=0, column=3, padx=6)

        self.btn_exp_delete = ctk.CTkButton(
            actions,
            text="Supprimer",
            width=102,
            height=34,
            fg_color="#7f1d1d",
            hover_color="#991b1b",
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._explorer_delete_selected,
        )
        # Masqué tant que le PC distant n'autorise pas la suppression

        # Barre d'état & progression
        status_row = ctk.CTkFrame(exp_page, fg_color="transparent")
        status_row.grid(row=5, column=0, sticky="ew", pady=(2, 0))
        status_row.grid_columnconfigure(0, weight=1)

        self.lbl_explorer_status = ctk.CTkLabel(
            status_row,
            text="Astuce : double-cliquez sur un dossier pour l'ouvrir, ou glissez des fichiers ici pour les déposer.",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_SECONDARY,
            anchor="w",
        )
        self.lbl_explorer_status.grid(row=0, column=0, sticky="w")

        self.explorer_progress = ctk.CTkProgressBar(
            status_row,
            width=200,
            height=8,
            corner_radius=4,
            fg_color="#0f172a",
            progress_color=GREEN,
        )
        self.explorer_progress.set(0.0)

        self._render_explorer_placeholder("Sélectionnez un PC en ligne et cliquez sur « Actualiser ».")

    # ------------------------------------------------------------------
    # Sélection / glisser-déposer (multi-fichiers additif)
    # ------------------------------------------------------------------

    @staticmethod
    def _item_size_bytes(path: Path) -> int:
        try:
            if path.is_file():
                return path.stat().st_size
            total = 0
            for root, _, files in os.walk(path):
                for fname in files:
                    try:
                        total += (Path(root) / fname).stat().st_size
                    except OSError:
                        pass
            return total
        except OSError:
            return 0

    def _add_selected_paths(self, new_paths: list[str]) -> None:
        existing = {str(Path(p).resolve()) for p in self.selected_paths}
        for raw in new_paths:
            if not raw:
                continue
            p = Path(raw)
            if not p.exists():
                continue
            resolved = str(p.resolve())
            if resolved not in existing:
                self.selected_paths.append(resolved)
                existing.add(resolved)
        self._refresh_selected_files_ui()

    def _remove_selected_path(self, path_to_remove: str) -> None:
        self.selected_paths = [p for p in self.selected_paths if p != path_to_remove]
        self._refresh_selected_files_ui()

    def _update_send_action_state(self) -> None:
        if hasattr(self, "btn_send") and hasattr(self, "lbl_send_footer_count"):
            n = len(self.selected_paths)
            if n == 0:
                self.lbl_send_footer_count.configure(text="0 fichier sélectionné", text_color=TEXT_SECONDARY)
                self.btn_send.configure(
                    image=get_icon("send", 15, TEXT_MUTED),
                    **make_3d_button_kwargs(active=False, corner_radius=10, height=40),
                )
            else:
                lbl = "fichier sélectionné" if n == 1 else "fichiers sélectionnés"
                self.lbl_send_footer_count.configure(text=f"{n} {lbl}", text_color=TEXT_PRIMARY)
                self.btn_send.configure(
                    image=get_icon("send", 15, TEXT_WHITE),
                    **make_3d_button_kwargs(active=True, corner_radius=10, height=40),
                )
        if hasattr(self, "btn_send_phone") and hasattr(self, "lbl_phone_footer_count"):
            pn = len(self.phone_selected_paths)
            if pn == 0:
                self.lbl_phone_footer_count.configure(text="0 fichier sélectionné", text_color=TEXT_SECONDARY)
                self.btn_send_phone.configure(
                    image=get_icon("send", 15, TEXT_MUTED),
                    **make_3d_button_kwargs(active=False, corner_radius=10, height=40),
                )
            else:
                lbl = "fichier sélectionné" if pn == 1 else "fichiers sélectionnés"
                self.lbl_phone_footer_count.configure(text=f"{pn} {lbl}", text_color=TEXT_PRIMARY)
                self.btn_send_phone.configure(
                    image=get_icon("send", 15, TEXT_WHITE),
                    **make_3d_button_kwargs(active=True, corner_radius=10, height=40),
                )

    def _refresh_selected_files_ui(self) -> None:
        for w in self.selected_files_scroll.winfo_children():
            w.destroy()

        if not self.selected_paths:
            self.lbl_drop_summary.configure(text="Aucun élément sélectionné", text_color=TEXT_SECONDARY)
            ctk.CTkLabel(
                self.selected_files_scroll,
                text="Les fichiers sélectionnés apparaîtront ici.",
                font=ctk.CTkFont(family=FONT_FAMILY, size=11),
                text_color=TEXT_MUTED,
            ).grid(row=0, column=0, pady=22)
            set_scrollbar_visible(self.selected_files_scroll, False)
            self._update_send_action_state()
            return

        total_size = 0
        for idx, item_str in enumerate(self.selected_paths):
            p = Path(item_str)
            size_b = self._item_size_bytes(p)
            total_size += size_b
            ico_name = "folder" if p.is_dir() else "file"

            frow = ctk.CTkFrame(
                self.selected_files_scroll,
                fg_color=CARD_ALT,
                corner_radius=8,
                border_width=1,
                border_color=BORDER,
            )
            frow.grid(row=idx, column=0, sticky="ew", pady=2, padx=2)
            frow.grid_columnconfigure(1, weight=1)

            ctk.CTkLabel(
                frow,
                text="",
                image=get_icon(ico_name, 14, ACCENT if p.is_dir() else TEXT_SECONDARY),
            ).grid(row=0, column=0, padx=(9, 6), pady=6)

            ctk.CTkLabel(
                frow,
                text=p.name,
                font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
                text_color=TEXT_PRIMARY,
                anchor="w",
            ).grid(row=0, column=1, sticky="w", padx=(0, 6), pady=5)

            ctk.CTkLabel(
                frow,
                text=format_bytes(size_b),
                font=ctk.CTkFont(family=FONT_FAMILY, size=10),
                text_color=TEXT_SECONDARY,
            ).grid(row=0, column=2, padx=4, pady=5)

            ctk.CTkButton(
                frow,
                text="",
                image=get_icon("x", 12, TEXT_SECONDARY),
                width=24,
                height=24,
                fg_color="transparent",
                hover_color=RED_SUBTLE,
                command=lambda sp=item_str: self._remove_selected_path(sp),
            ).grid(row=0, column=3, padx=(2, 6), pady=4)

        count = len(self.selected_paths)
        label = "élément" if count == 1 else "éléments"
        self.lbl_drop_summary.configure(
            text=f"{count} {label} sélectionné(s)  •  Taille totale : {format_bytes(total_size)}",
            text_color=ACCENT,
        )
        set_scrollbar_visible(self.selected_files_scroll, count > 2)
        self._update_send_action_state()

    def _choose_files(self) -> None:
        paths = filedialog.askopenfilenames(title="Choisir un ou plusieurs fichiers")
        if paths:
            self._add_selected_paths(list(paths))

    def _choose_folder(self) -> None:
        folder = filedialog.askdirectory(title="Choisir un dossier à envoyer")
        if folder:
            self._add_selected_paths([folder])

    def _clear_selection(self) -> None:
        self.selected_paths = []
        self._refresh_selected_files_ui()

    def _on_drop_files(self, event: Any) -> None:
        try:
            items = list(self.tk.splitlist(event.data))
        except Exception:
            items = [event.data]
        valid = [str(Path(i)) for i in items if i and Path(i).exists()]
        if valid:
            self._add_selected_paths(valid)

    # ------------------------------------------------------------------
    # Gestion des appareils appairés
    # ------------------------------------------------------------------

    def _copy_my_id(self) -> None:
        self.clipboard_clear()
        self.clipboard_append(self.config_data["device_id"])
        self.btn_copy_id.configure(text="Copié ✓")
        self.after(1500, lambda: self.btn_copy_id.configure(text="Copier"))

    def _copy_lan_ip(self) -> None:
        if not self._lan_ip_display:
            info = self.engine.get_lan_info() if hasattr(self, "engine") else {}
            self._lan_ip_display = str(info.get("lan_ip") or "")
        if not self._lan_ip_display:
            return
        self.clipboard_clear()
        self.clipboard_append(self._lan_ip_display)
        self.btn_copy_lan_ip.configure(text="Copié ✓")
        self.after(1500, lambda: self.btn_copy_lan_ip.configure(text="Copier IP"))

    def _scan_nearby_devices(self) -> None:
        if hasattr(self, "engine"):
            found = self.engine.scan_nearby()
            if isinstance(found, dict):
                self.nearby_devices = dict(found)
        self._refresh_nearby_devices_ui()
        if hasattr(self, "btn_scan_nearby"):
            self.btn_scan_nearby.configure(text="Scan…")
            self.after(1200, lambda: self.btn_scan_nearby.configure(text="Scanner") if not self._quitting else None)

    def _add_nearby_device(self, dev: dict[str, Any]) -> None:
        pid = str(dev.get("id") or "").strip().upper()
        if not pid or pid == self.config_data["device_id"].upper():
            return
        name = str(dev.get("name") or pid).strip()
        dtype = "mobile" if str(dev.get("type") or "pc").lower() == "mobile" else "pc"
        peers: list[dict[str, Any]] = self.config_data.setdefault("peers", [])
        existing = next((p for p in peers if str(p.get("id", "")).upper() == pid), None)
        if existing is not None:
            existing["name"] = name
            existing["device_type"] = dtype
        else:
            allowed, reason = self.license_manager.can_add_device(len(peers))
            if not allowed:
                self._open_license_dialog(reason=reason)
                return
            peers.append({"id": pid, "name": name, "device_type": dtype})
        self.peer_types[pid] = dtype
        ignored = list(self.config_data.get("ignored_nearby_ids") or [])
        if pid in ignored:
            self.config_data["ignored_nearby_ids"] = [x for x in ignored if x != pid]
        save_config(self.config_data)
        self._refresh_peer_lists()
        self._refresh_nearby_devices_ui()
        self._sync_peers_with_engine()

    def _ignore_nearby_device(self, pid: str) -> None:
        clean = str(pid or "").strip().upper()
        if not clean:
            return
        ignored = list(self.config_data.get("ignored_nearby_ids") or [])
        if clean not in ignored:
            ignored.append(clean)
            self.config_data["ignored_nearby_ids"] = ignored
            save_config(self.config_data)
        self._refresh_nearby_devices_ui()

    def _reset_ignored_nearby(self) -> None:
        self.config_data["ignored_nearby_ids"] = []
        save_config(self.config_data)
        self._refresh_nearby_devices_ui()

    def _send_to_nearby_peer(self, pid: str, name: str) -> None:
        if not self.selected_paths:
            messagebox.showinfo(
                "Aucun fichier sélectionné",
                f"Sélectionnez d'abord au moins un fichier à envoyer vers {name}.",
            )
            return
        allowed, reason = self.license_manager.can_send_p2p(
            self._compute_paths_file_sizes(self.selected_paths),
            active_transfers_count=self._count_active_p2p_transfers(),
        )
        if not allowed:
            self._open_license_dialog(reason=reason)
            return
        self._check_vpn_async(pending_send={
            "paths": list(self.selected_paths),
            "targets": [pid],
            "peer_names": {pid: name},
        })

    def _refresh_send_nearby_ui(self) -> None:
        if not hasattr(self, "send_nearby_frame"):
            return
        for w in self.send_nearby_frame.winfo_children():
            w.destroy()
        ignored_ids = {str(x).upper() for x in (self.config_data.get("ignored_nearby_ids") or [])}
        my_id = str(self.config_data.get("device_id") or "").upper()
        items = [
            dev for pid, dev in self.nearby_devices.items()
            if pid.upper() != my_id and pid.upper() not in ignored_ids
        ]
        ctk.CTkLabel(
            self.send_nearby_frame,
            text="À proximité (même Wi-Fi)",
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            text_color=CYAN,
            anchor="w",
        ).grid(row=0, column=0, columnspan=2, sticky="w", padx=10, pady=(6, 4))
        if not items:
            ctk.CTkLabel(
                self.send_nearby_frame,
                text="Aucun appareil détecté sur ce Wi-Fi.",
                font=ctk.CTkFont(family=FONT_FAMILY, size=11),
                text_color=TEXT_SECONDARY,
                anchor="w",
            ).grid(row=1, column=0, columnspan=2, sticky="w", padx=10, pady=(0, 8))
            return
        for i, dev in enumerate(items[:4]):
            pid = str(dev.get("id") or "")
            name = str(dev.get("name") or pid)
            ctk.CTkLabel(
                self.send_nearby_frame,
                text=f"{name} ({pid})",
                font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
                text_color=TEXT_PRIMARY,
                anchor="w",
            ).grid(row=i + 1, column=0, sticky="w", padx=(10, 6), pady=(2, 6 if i == min(len(items), 4) - 1 else 2))
            ctk.CTkButton(
                self.send_nearby_frame,
                text="Envoyer",
                width=74,
                height=24,
                corner_radius=7,
                fg_color=ACCENT,
                hover_color=ACCENT_HOVER,
                text_color=TEXT_WHITE,
                font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
                command=lambda _p=pid, _n=name: self._send_to_nearby_peer(_p, _n),
            ).grid(row=i + 1, column=1, sticky="e", padx=(0, 10), pady=(2, 6 if i == min(len(items), 4) - 1 else 2))

    def _refresh_nearby_devices_ui(self) -> None:
        self._refresh_send_nearby_ui()
        if not hasattr(self, "nearby_scroll"):
            return
        for w in self.nearby_scroll.winfo_children():
            w.destroy()

        saved_ids = {str(p.get("id") or "").upper() for p in self.config_data.get("peers", [])}
        ignored_ids = {str(x).upper() for x in (self.config_data.get("ignored_nearby_ids") or [])}
        candidates = [
            dev for pid, dev in self.nearby_devices.items()
            if pid.upper() not in saved_ids
            and pid.upper() not in ignored_ids
            and pid.upper() != self.config_data["device_id"].upper()
        ]

        if hasattr(self, "btn_reset_ignored_nearby"):
            if ignored_ids:
                self.btn_reset_ignored_nearby.grid(row=0, column=1, padx=(0, 6))
            else:
                self.btn_reset_ignored_nearby.grid_forget()

        if not candidates:
            ctk.CTkLabel(
                self.nearby_scroll,
                text="Aucun nouvel appareil détecté pour l'instant.\nLancez NetDrop sur le même Wi-Fi puis cliquez sur « Scanner ».",
                font=ctk.CTkFont(family=FONT_FAMILY, size=11),
                text_color=TEXT_SECONDARY,
                justify="center",
            ).grid(row=0, column=0, pady=18)
            set_scrollbar_visible(self.nearby_scroll, False)
            return

        for idx, dev in enumerate(candidates):
            pid = str(dev.get("id") or "")
            name = str(dev.get("name") or pid)
            dtype = "mobile" if str(dev.get("type") or "pc").lower() == "mobile" else "pc"
            ico_name = "smartphone" if dtype == "mobile" else "monitor"
            source = str(dev.get("source") or "udp")
            badge_text = "À proximité (Wi-Fi)" if source == "udp" else "Même réseau"

            nrow = ctk.CTkFrame(
                self.nearby_scroll,
                fg_color=CARD_ALT,
                corner_radius=10,
                border_width=1,
                border_color=BORDER,
            )
            nrow.grid(row=idx, column=0, sticky="ew", pady=3, padx=2)
            nrow.grid_columnconfigure(1, weight=1)

            ctk.CTkLabel(
                nrow,
                text="",
                image=get_icon(ico_name, 16, ACCENT),
            ).grid(row=0, column=0, padx=(12, 8), pady=8)

            ctk.CTkLabel(
                nrow,
                text=f"{name}  ({pid})",
                font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
                text_color=TEXT_PRIMARY,
                anchor="w",
            ).grid(row=0, column=1, sticky="w", padx=(0, 6), pady=8)

            ctk.CTkLabel(
                nrow,
                text=badge_text,
                font=ctk.CTkFont(family=FONT_FAMILY, size=10, weight="bold"),
                text_color=CYAN,
                fg_color=ACCENT_SUBTLE,
                corner_radius=6,
                padx=8,
                pady=2,
            ).grid(row=0, column=2, padx=(0, 8))

            ctk.CTkButton(
                nrow,
                text="Masquer",
                width=72,
                height=28,
                corner_radius=8,
                fg_color="transparent",
                hover_color=HOVER_BG,
                border_width=1,
                border_color=BORDER,
                text_color=TEXT_SECONDARY,
                font=ctk.CTkFont(family=FONT_FAMILY, size=11),
                command=lambda p=pid: self._ignore_nearby_device(p),
            ).grid(row=0, column=3, padx=(0, 6))

            ctk.CTkButton(
                nrow,
                text="Ajouter",
                image=get_icon("plus", 13, TEXT_WHITE),
                compound="left",
                width=88,
                height=28,
                corner_radius=8,
                fg_color=ACCENT,
                hover_color=ACCENT_HOVER,
                text_color=TEXT_WHITE,
                font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
                command=lambda d=dict(dev): self._add_nearby_device(d),
            ).grid(row=0, column=4, padx=(0, 10))
        set_scrollbar_visible(self.nearby_scroll, len(candidates) > 2)

    def _peer_status_display(self, pid: str) -> tuple[str, str]:
        lan = self.lan_peers.get(pid)
        online = bool(self.peer_online.get(pid, False))
        if lan is not None:
            ip = str(lan.get("ip") or "")
            if online:
                return CYAN, f"Local ({ip})" if ip else "Local"
            return CYAN, f"Local • {ip}" if ip else "Local (hors ligne)"
        if online:
            return GREEN, "En ligne"
        return GRAY, "Hors ligne"

    def _build_phone_tab(self) -> None:
        self.tab_phone.grid_columnconfigure(0, weight=1)
        self.tab_phone.grid_rowconfigure(0, weight=1)
        ppage = ctk.CTkFrame(self.tab_phone, fg_color="transparent")
        ppage.grid(row=0, column=0, sticky="nsew", padx=24, pady=20)
        ppage.grid_columnconfigure(0, weight=11, uniform="phone_cols")
        ppage.grid_columnconfigure(1, weight=9, uniform="phone_cols")
        ppage.grid_rowconfigure(3, weight=1)

        self._build_section_header(
            ppage,
            "Téléphone",
            "Transférez vos photos et fichiers vers votre mobile en direct.",
            row=0,
        )

        # Colonne gauche : Zone de dépôt moderne + sélection
        pdrop_card = ctk.CTkFrame(
            ppage,
            fg_color=CARD_BG,
            corner_radius=14,
            border_width=1,
            border_color=BORDER,
        )
        pdrop_card.grid(row=1, column=0, sticky="nsew", padx=(0, 10), pady=(0, 12))
        pdrop_card.grid_columnconfigure(0, weight=1)
        pdrop_card.grid_rowconfigure(1, weight=1)

        self.phone_drop_zone = DashedDropZone(
            pdrop_card,
            title="Glissez-déposez vos médias ici",
            subtitle="Photos, vidéos ou fichiers • Enregistrement direct sur mobile",
            browse_text="Parcourir",
            on_browse=self._choose_phone_files,
            height=154,
        )
        self.phone_drop_zone.grid(row=0, column=0, sticky="ew", padx=14, pady=(14, 10))

        plist_wrap = ctk.CTkFrame(pdrop_card, fg_color="transparent")
        plist_wrap.grid(row=1, column=0, sticky="nsew", padx=14, pady=(0, 12))
        plist_wrap.grid_columnconfigure(0, weight=1)
        plist_wrap.grid_rowconfigure(1, weight=1)

        self.lbl_phone_drop_summary = ctk.CTkLabel(
            plist_wrap,
            text="Aucun élément sélectionné",
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            text_color=TEXT_SECONDARY,
            anchor="w",
        )
        self.lbl_phone_drop_summary.grid(row=0, column=0, sticky="w", pady=(0, 4))

        self.phone_files_scroll = style_scrollable_frame(
            ctk.CTkScrollableFrame(
                plist_wrap,
                fg_color=INPUT_BG,
                corner_radius=10,
                height=96,
            )
        )
        self.phone_files_scroll.grid(row=1, column=0, sticky="nsew")
        self.phone_files_scroll.grid_columnconfigure(0, weight=1)

        if self.dnd_enabled and DND_FILES is not None:
            self.phone_drop_zone.register_dnd(DND_FILES, self._on_phone_drop_files)
            for dnd_widget in (pdrop_card, self.phone_files_scroll):
                try:
                    dnd_widget.drop_target_register(DND_FILES)  # type: ignore[attr-defined]
                    dnd_widget.dnd_bind("<<Drop>>", self._on_phone_drop_files)  # type: ignore[attr-defined]
                except Exception:
                    pass

        # Colonne droite : Téléphones appairés + ajout rapide
        phones_card = ctk.CTkFrame(
            ppage,
            fg_color=CARD_BG,
            corner_radius=14,
            border_width=1,
            border_color=BORDER,
        )
        phones_card.grid(row=1, column=1, sticky="nsew", padx=(10, 0), pady=(0, 12))
        phones_card.grid_columnconfigure(0, weight=1)
        phones_card.grid_rowconfigure(1, weight=1)

        phead = ctk.CTkFrame(phones_card, fg_color="transparent")
        phead.grid(row=0, column=0, sticky="ew", padx=16, pady=(14, 8))
        phead.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            phead,
            text="Téléphones appairés",
            font=ctk.CTkFont(family=FONT_FAMILY, size=14, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=0, column=0, sticky="w")

        ctk.CTkButton(
            phead,
            text="Scanner",
            image=get_icon("radar", 13, TEXT_PRIMARY),
            compound="left",
            width=82,
            height=28,
            corner_radius=8,
            fg_color=CARD_ALT,
            hover_color=HOVER_BG,
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            command=self._scan_nearby_devices,
        ).grid(row=0, column=1, sticky="e")

        self.phone_peers_scroll = style_scrollable_frame(
            ctk.CTkScrollableFrame(
                phones_card,
                fg_color="transparent",
                height=130,
            )
        )
        self.phone_peers_scroll.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 8))
        self.phone_peers_scroll.grid_columnconfigure(0, weight=1)

        qadd_row = ctk.CTkFrame(phones_card, fg_color="transparent")
        qadd_row.grid(row=2, column=0, sticky="ew", padx=12, pady=(2, 12))
        qadd_row.grid_columnconfigure(0, weight=1)
        qadd_row.grid_columnconfigure(1, weight=1)

        self.entry_phone_id = ctk.CTkEntry(
            qadd_row,
            placeholder_text="ID (ND-XXXX-XXXX)",
            height=34,
            corner_radius=9,
            fg_color=INPUT_BG,
            border_color=BORDER,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11),
        )
        self.entry_phone_id.grid(row=0, column=0, sticky="ew", padx=(0, 4))

        self.entry_phone_name = ctk.CTkEntry(
            qadd_row,
            placeholder_text="Nom (ex: Pixel)",
            height=34,
            corner_radius=9,
            fg_color=INPUT_BG,
            border_color=BORDER,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11),
        )
        self.entry_phone_name.grid(row=0, column=1, sticky="ew", padx=(0, 4))

        ctk.CTkButton(
            qadd_row,
            text="Ajouter",
            image=get_icon("plus", 13, TEXT_PRIMARY),
            compound="left",
            width=84,
            height=34,
            corner_radius=9,
            fg_color=CARD_ALT,
            hover_color=HOVER_BG,
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            command=self._add_phone_quick,
        ).grid(row=0, column=2)

        # Pied d'action compact aligné à droite
        paction = ctk.CTkFrame(
            ppage,
            fg_color=CARD_BG,
            corner_radius=12,
            border_width=1,
            border_color=BORDER,
        )
        paction.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(0, 12))
        paction.grid_columnconfigure(0, weight=1)

        self.lbl_phone_footer_count = ctk.CTkLabel(
            paction,
            text="0 fichier sélectionné",
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            text_color=TEXT_SECONDARY,
            anchor="w",
        )
        self.lbl_phone_footer_count.grid(row=0, column=0, sticky="w", padx=16, pady=10)

        ctk.CTkButton(
            paction,
            text="Effacer",
            width=92,
            height=40,
            corner_radius=10,
            fg_color=CARD_ALT,
            hover_color=HOVER_BG,
            border_width=1,
            border_color=BORDER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=self._clear_phone_selection,
        ).grid(row=0, column=1, padx=(0, 8), pady=10)

        self.btn_send_phone = ctk.CTkButton(
            paction,
            text="Envoyer",
            image=get_icon("send", 15, TEXT_MUTED),
            compound="left",
            width=168,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
            command=self._on_send_phone_clicked,
            **make_3d_button_kwargs(active=False, corner_radius=10, height=40),
        )
        self.btn_send_phone.grid(row=0, column=2, padx=(0, 12), pady=10)

        self._refresh_phone_files_ui()

        # Zone transferts téléphone
        ptransfers_box = ctk.CTkFrame(
            ppage,
            fg_color=CARD_BG,
            corner_radius=14,
            border_width=1,
            border_color=BORDER,
        )
        ptransfers_box.grid(row=3, column=0, columnspan=2, sticky="nsew")
        ptransfers_box.grid_columnconfigure(0, weight=1)
        ptransfers_box.grid_rowconfigure(1, weight=1)

        ctk.CTkLabel(
            ptransfers_box,
            text="Transferts PC ↔ Téléphone",
            font=ctk.CTkFont(family=FONT_FAMILY, size=14, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=0, column=0, sticky="w", padx=16, pady=(12, 4))

        self.phone_transfers_scroll = style_scrollable_frame(ctk.CTkScrollableFrame(ptransfers_box, fg_color="transparent"))
        self.phone_transfers_scroll.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 12))
        self.phone_transfers_scroll.grid_columnconfigure(0, weight=1)

        self.lbl_no_phone_transfers = ctk.CTkLabel(
            self.phone_transfers_scroll,
            text="Aucun transfert mobile en cours.",
            font=ctk.CTkFont(family=FONT_FAMILY, size=12),
            text_color=TEXT_SECONDARY,
        )
        self.lbl_no_phone_transfers.grid(row=0, column=0, pady=24)
        set_scrollbar_visible(self.phone_transfers_scroll, False)

    def _add_phone_selected_paths(self, new_paths: list[str]) -> None:
        existing = {str(Path(p).resolve()) for p in self.phone_selected_paths}
        for raw in new_paths:
            if not raw:
                continue
            p = Path(raw)
            if not p.exists():
                continue
            resolved = str(p.resolve())
            if resolved not in existing:
                self.phone_selected_paths.append(resolved)
                existing.add(resolved)
        self._refresh_phone_files_ui()

    def _remove_phone_selected_path(self, path_to_remove: str) -> None:
        self.phone_selected_paths = [p for p in self.phone_selected_paths if p != path_to_remove]
        self._refresh_phone_files_ui()

    def _refresh_phone_files_ui(self) -> None:
        for w in self.phone_files_scroll.winfo_children():
            w.destroy()
        if not self.phone_selected_paths:
            self.lbl_phone_drop_summary.configure(text="Aucun élément sélectionné", text_color=TEXT_SECONDARY)
            ctk.CTkLabel(
                self.phone_files_scroll,
                text="Les photos, vidéos ou fichiers apparaîtront ici.",
                font=ctk.CTkFont(family=FONT_FAMILY, size=11),
                text_color=TEXT_MUTED,
            ).grid(row=0, column=0, pady=22)
            set_scrollbar_visible(self.phone_files_scroll, False)
            self._update_send_action_state()
            return
        total_size = 0
        for idx, item_str in enumerate(self.phone_selected_paths):
            p = Path(item_str)
            size_b = self._item_size_bytes(p)
            total_size += size_b
            frow = ctk.CTkFrame(
                self.phone_files_scroll,
                fg_color=CARD_ALT,
                corner_radius=8,
                border_width=1,
                border_color=BORDER,
            )
            frow.grid(row=idx, column=0, sticky="ew", pady=2, padx=2)
            frow.grid_columnconfigure(1, weight=1)
            ctk.CTkLabel(
                frow,
                text="",
                image=get_icon("folder" if p.is_dir() else "file", 14, ACCENT if p.is_dir() else TEXT_SECONDARY),
            ).grid(row=0, column=0, padx=(9, 6), pady=6)
            ctk.CTkLabel(
                frow,
                text=p.name,
                font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
                text_color=TEXT_PRIMARY,
                anchor="w",
            ).grid(row=0, column=1, sticky="w", padx=(0, 6), pady=5)
            ctk.CTkLabel(frow, text=format_bytes(size_b), font=ctk.CTkFont(family=FONT_FAMILY, size=10), text_color=TEXT_SECONDARY).grid(row=0, column=2, padx=4)
            ctk.CTkButton(
                frow,
                text="",
                image=get_icon("x", 12, TEXT_SECONDARY),
                width=24,
                height=24,
                fg_color="transparent",
                hover_color=RED_SUBTLE,
                command=lambda sp=item_str: self._remove_phone_selected_path(sp),
            ).grid(row=0, column=3, padx=(2, 6), pady=4)
        count = len(self.phone_selected_paths)
        self.lbl_phone_drop_summary.configure(
            text=f"{count} élément(s)  •  Taille totale : {format_bytes(total_size)}",
            text_color=ACCENT,
        )
        set_scrollbar_visible(self.phone_files_scroll, count > 2)
        self._update_send_action_state()

    def _choose_phone_files(self) -> None:
        paths = filedialog.askopenfilenames(
            title="Choisir fichiers, photos ou vidéos pour le téléphone",
            filetypes=[
                ("Tous les fichiers", "*.*"),
                ("Images & Vidéos", "*.jpg *.jpeg *.png *.webp *.gif *.mp4 *.mov *.mkv"),
            ],
        )
        if paths:
            self._add_phone_selected_paths(list(paths))

    def _clear_phone_selection(self) -> None:
        self.phone_selected_paths = []
        self._refresh_phone_files_ui()

    def _on_phone_drop_files(self, event: Any) -> None:
        try:
            items = list(self.tk.splitlist(event.data))
        except Exception:
            items = [event.data]
        valid = [str(Path(i)) for i in items if i and Path(i).exists()]
        if valid:
            self._add_phone_selected_paths(valid)

    def _add_phone_quick(self) -> None:
        pid = self.entry_phone_id.get().strip().upper()
        name = self.entry_phone_name.get().strip() or pid
        if not pid:
            messagebox.showwarning("ID requis", "Saisissez l'identifiant du téléphone (ND-XXXX-XXXX).")
            return
        if pid == self.config_data["device_id"].upper():
            messagebox.showwarning("ID invalide", "Vous ne pouvez pas ajouter ce PC comme téléphone.")
            return
        peers: list[dict[str, Any]] = self.config_data.setdefault("peers", [])
        existing = next((p for p in peers if str(p.get("id", "")).upper() == pid), None)
        if existing is not None:
            existing["device_type"] = "mobile"
            if name and name != pid:
                existing["name"] = name
        else:
            allowed, reason = self.license_manager.can_add_device(len(peers))
            if not allowed:
                self._open_license_dialog(reason=reason)
                return
            peers.append({"id": pid, "name": name, "device_type": "mobile"})
        self.peer_types[pid] = "mobile"
        save_config(self.config_data)
        self.entry_phone_id.delete(0, tk.END)
        self.entry_phone_name.delete(0, tk.END)
        self._refresh_peer_lists()
        self._sync_peers_with_engine()

    def _on_send_phone_clicked(self) -> None:
        if not self.phone_selected_paths:
            messagebox.showwarning("Aucun fichier", "Choisissez au moins un fichier, photo ou vidéo.")
            return
        targets: list[str] = []
        seen_t: set[str] = set()
        for p in self.config_data.get("peers", []):
            pid = p.get("id")
            if p.get("device_type") == "mobile" and pid and pid not in seen_t:
                if self.phone_checkbox_vars.get(pid, tk.BooleanVar(value=False)).get():
                    targets.append(pid)
                    seen_t.add(pid)
        for pid, info in self.lan_peers.items():
            if str(info.get("device_type") or "").lower() == "mobile" and pid not in seen_t:
                if self.phone_checkbox_vars.get(pid, tk.BooleanVar(value=False)).get():
                    targets.append(pid)
                    seen_t.add(pid)
        if not targets:
            messagebox.showwarning("Aucun téléphone", "Cochez au moins un téléphone destinataire.")
            return
        allowed, reason = self.license_manager.can_send_p2p(
            self._compute_paths_file_sizes(self.phone_selected_paths),
            active_transfers_count=self._count_active_p2p_transfers(),
        )
        if not allowed:
            self._open_license_dialog(reason=reason)
            return
        peer_names = {p["id"]: p.get("name", p["id"]) for p in self.config_data.get("peers", [])}
        for pid, info in self.lan_peers.items():
            peer_names.setdefault(pid, str(info.get("device_name") or pid))
        pending_send = {
            "paths": list(self.phone_selected_paths),
            "targets": list(targets),
            "peer_names": peer_names,
        }
        self._check_vpn_async(pending_send=pending_send)

    def _dismiss_phone_card(self, transfer_id: str) -> None:
        card = self.phone_transfer_cards.pop(transfer_id, None)
        if card is not None:
            card.destroy()
        if not self.phone_transfer_cards:
            self.lbl_no_phone_transfers.grid(row=0, column=0, pady=24)

    def _is_mobile_peer(self, peer_id: str) -> bool:
        if self.peer_types.get(peer_id) == "mobile":
            return True
        for p in self.config_data.get("peers", []):
            if p.get("id") == peer_id and str(p.get("device_type") or "").lower() == "mobile":
                return True
        return False

    def _add_peer(self) -> None:
        pid = self.entry_new_id.get().strip().upper()
        name = self.entry_new_name.get().strip() or pid
        dtype = "mobile" if self.var_new_device_type.get() == "Téléphone" else "pc"
        if not pid:
            messagebox.showwarning("ID requis", "Veuillez saisir l'identifiant de l'appareil distant.")
            return
        if pid == self.config_data["device_id"].upper():
            messagebox.showwarning("ID invalide", "Vous ne pouvez pas ajouter votre propre PC.")
            return
        peers: list[dict[str, str]] = self.config_data.setdefault("peers", [])
        if any(str(p.get("id", "")).upper() == pid for p in peers):
            messagebox.showinfo("Déjà présent", f"L'appareil {pid} est déjà dans votre liste.")
            return
        allowed, reason = self.license_manager.can_add_device(len(peers))
        if not allowed:
            self._open_license_dialog(reason=reason)
            return

        peers.append({"id": pid, "name": name, "device_type": dtype})
        self.peer_types[pid] = dtype
        save_config(self.config_data)
        self.entry_new_id.delete(0, tk.END)
        self.entry_new_name.delete(0, tk.END)
        self._refresh_peer_lists()
        self._sync_peers_with_engine()

    def _apply_peer_rename(self, peer_id: str, new_name: str) -> bool:
        clean_name = new_name.strip()
        if not clean_name:
            return False
        updated = False
        for peer in self.config_data.get("peers", []):
            if peer.get("id") == peer_id:
                peer["name"] = clean_name
                updated = True
                break
        if not updated:
            return False
        save_config(self.config_data)
        self._refresh_peer_lists()
        self._sync_peers_with_engine()
        for card in self.transfer_cards.values():
            if card.peer_id == peer_id:
                card.set_peer_name(clean_name)
        return True

    def _rename_peer(self, peer_id: str, current_name: str) -> None:
        dialog = ctk.CTkToplevel(self)
        dialog.title("Renommer l'appareil")
        dialog.geometry("400x185")
        dialog.resizable(False, False)
        dialog.configure(fg_color=SURFACE)
        dialog.transient(self)
        dialog.grab_set()
        dialog.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            dialog,
            text=f"Nouveau nom pour {peer_id}",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=0, column=0, sticky="w", padx=20, pady=(18, 6))

        entry = ctk.CTkEntry(
            dialog,
            height=38,
            fg_color=CARD_BG,
            border_color=BORDER,
        )
        entry.insert(0, current_name)
        entry.select_range(0, tk.END)
        entry.grid(row=1, column=0, sticky="ew", padx=20, pady=(0, 14))
        entry.focus_set()

        btn_frame = ctk.CTkFrame(dialog, fg_color="transparent")
        btn_frame.grid(row=2, column=0, sticky="e", padx=20, pady=(0, 16))

        def _confirm(event: Any = None) -> None:
            new_name = entry.get().strip()
            if not new_name:
                messagebox.showwarning("Nom requis", "Veuillez saisir un nom pour cet appareil.", parent=dialog)
                return
            self._apply_peer_rename(peer_id, new_name)
            dialog.destroy()

        ctk.CTkButton(
            btn_frame,
            text="Annuler",
            width=90,
            height=34,
            fg_color=CARD_ALT,
            hover_color="#25344f",
            border_width=1,
            border_color=BORDER,
            command=dialog.destroy,
        ).grid(row=0, column=0, padx=(0, 8))

        ctk.CTkButton(
            btn_frame,
            text="Enregistrer",
            width=110,
            height=34,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=_confirm,
        ).grid(row=0, column=1)

        entry.bind("<Return>", _confirm)

    def _remove_peer(self, peer_id: str) -> None:
        self.config_data["peers"] = [
            p for p in self.config_data.get("peers", []) if p.get("id") != peer_id
        ]
        self.peer_checkbox_vars.pop(peer_id, None)
        save_config(self.config_data)
        self._refresh_peer_lists()
        self._sync_peers_with_engine()

    def _sync_peers_with_engine(self) -> None:
        peers = self.config_data.get("peers", [])
        peer_ids = [p["id"] for p in peers if p.get("id")]
        peer_names = {p["id"]: p.get("name", p["id"]) for p in peers if p.get("id")}
        allowed = [p["id"] for p in peers if p.get("id") and p.get("allow_explore", False)]
        self.engine.update_peers(peer_ids, peer_names)
        self.engine.update_config(remote_allowed_peers=allowed)
        self._refresh_explorer_peer_menu()

    def _on_peer_allow_toggled(self, peer_id: str) -> None:
        var = self._peer_allow_vars.get(peer_id)
        if var is None:
            return
        allowed_flag = bool(var.get())
        for p in self.config_data.get("peers", []):
            if p.get("id") == peer_id:
                p["allow_explore"] = allowed_flag
                break
        save_config(self.config_data)
        self._sync_peers_with_engine()

    def _refresh_peer_lists(self) -> None:
        # Nettoyer les listes
        for w in self.send_peers_scroll.winfo_children():
            w.destroy()
        for w in self.devices_scroll.winfo_children():
            w.destroy()
        if hasattr(self, "phone_peers_scroll"):
            for w in self.phone_peers_scroll.winfo_children():
                w.destroy()
        self.peer_status_widgets.clear()
        self.peer_explore_buttons.clear()
        self.phone_status_widgets.clear()
        self.device_status_dots.clear()

        peers: list[dict[str, str]] = list(self.config_data.get("peers", []))
        saved_ids = {str(p.get("id") or "") for p in peers}
        ignored_ids = {str(x).upper() for x in (self.config_data.get("ignored_nearby_ids") or [])}
        lan_only_peers: list[dict[str, Any]] = []
        seen_extra: set[str] = set()
        for pid, info in self.lan_peers.items():
            if pid and pid not in saved_ids and pid.upper() not in ignored_ids:
                seen_extra.add(pid)
                lan_only_peers.append(
                    {
                        "id": pid,
                        "name": str(info.get("device_name") or pid),
                        "device_type": str(info.get("device_type") or "pc").lower(),
                        "_lan_only": True,
                    }
                )
        for pid, dev in self.nearby_devices.items():
            if pid and pid not in saved_ids and pid not in seen_extra and pid.upper() not in ignored_ids:
                seen_extra.add(pid)
                lan_only_peers.append(
                    {
                        "id": pid,
                        "name": str(dev.get("name") or pid),
                        "device_type": str(dev.get("type") or "pc").lower(),
                        "_lan_only": True,
                    }
                )
        send_candidates: list[dict[str, Any]] = list(peers) + lan_only_peers

        if not send_candidates:
            ctk.CTkLabel(
                self.send_peers_scroll,
                text="Aucun PC appairé ni détecté en local.\nAjoutez-en un dans « Appareils » ou lancez NetDrop sur le même Wi-Fi.",
                font=ctk.CTkFont(size=12),
                text_color=TEXT_SECONDARY,
                justify="center",
            ).grid(row=0, column=0, pady=24)
        if not peers:
            ctk.CTkLabel(
                self.devices_scroll,
                text="Aucun appareil enregistré pour le moment.",
                font=ctk.CTkFont(size=12),
                text_color=TEXT_SECONDARY,
            ).grid(row=0, column=0, pady=24)
        if not send_candidates and hasattr(self, "phone_peers_scroll"):
            ctk.CTkLabel(
                self.phone_peers_scroll,
                text="Aucun téléphone enregistré ni détecté en local.\nAjoutez son ID ci-dessous.",
                font=ctk.CTkFont(size=12),
                text_color=TEXT_SECONDARY,
                justify="center",
            ).grid(row=0, column=0, pady=20)
            return

        phone_row_idx = 0
        for idx, peer in enumerate(send_candidates):
            pid = str(peer.get("id") or "")
            pname = str(peer.get("name") or pid)
            is_lan_only = bool(peer.get("_lan_only", False))
            dtype = str(peer.get("device_type") or self.peer_types.get(pid) or "pc").lower()
            is_mobile = dtype == "mobile"
            ico_name = "smartphone" if is_mobile else "monitor"
            online = self.peer_online.get(pid, False)
            is_lan = pid in self.lan_peers
            dot_color, status_text = self._peer_status_display(pid)
            pill_bg = GREEN_SUBTLE if dot_color == GREEN else (ACCENT_SUBTLE if dot_color == CYAN else SURFACE)

            # Carte appareil dans l'onglet Envoyer
            row = ctk.CTkFrame(
                self.send_peers_scroll,
                fg_color=CARD_ALT,
                corner_radius=12,
                border_width=1,
                border_color=BORDER,
            )
            row.grid(row=idx, column=0, sticky="ew", pady=3, padx=2)
            row.grid_columnconfigure(2, weight=1)

            var = self.peer_checkbox_vars.get(pid)
            if var is None:
                var = tk.BooleanVar(value=bool(online or is_lan))
                self.peer_checkbox_vars[pid] = var

            chk = ctk.CTkCheckBox(
                row, text="", variable=var, width=20, checkbox_width=18, checkbox_height=18,
                fg_color=ACCENT, hover_color=ACCENT_HOVER, border_color=BORDER_HOVER, corner_radius=5,
            )
            chk.grid(row=0, column=0, padx=(10, 6), pady=10)

            avatar = ctk.CTkFrame(row, width=34, height=34, corner_radius=10, fg_color=SURFACE, border_width=1, border_color=BORDER)
            avatar.grid(row=0, column=1, padx=(0, 10), pady=8)
            avatar.grid_propagate(False)
            dot = ctk.CTkLabel(avatar, text="", image=get_icon(ico_name, 16, dot_color if (online or is_lan) else TEXT_SECONDARY))
            dot.place(relx=0.5, rely=0.5, anchor="center")

            meta = ctk.CTkFrame(row, fg_color="transparent")
            meta.grid(row=0, column=2, sticky="ew", pady=6)
            ctk.CTkLabel(
                meta,
                text=pname,
                font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
                text_color=TEXT_PRIMARY,
                anchor="w",
            ).pack(anchor="w")
            ctk.CTkLabel(
                meta,
                text=pid,
                font=ctk.CTkFont(family=MONO_FAMILY, size=10),
                text_color=TEXT_SECONDARY,
                anchor="w",
            ).pack(anchor="w")

            st_lbl = ctk.CTkLabel(
                row,
                text=status_text,
                font=ctk.CTkFont(family=FONT_FAMILY, size=10, weight="bold"),
                text_color=dot_color,
                fg_color=pill_bg,
                corner_radius=8,
                padx=9,
                pady=3,
            )
            st_lbl.grid(row=0, column=3, padx=(8, 6 if (not is_mobile and (online or is_lan)) else 12))
            self.peer_status_widgets[pid] = (dot, st_lbl)

            if not is_mobile:
                exp_btn = ctk.CTkButton(
                    row,
                    text="Explorer",
                    image=get_icon("folder", 12, TEXT_PRIMARY),
                    compound="left",
                    width=78,
                    height=26,
                    corner_radius=8,
                    fg_color=CARD_BG,
                    hover_color=HOVER_BG,
                    border_width=1,
                    border_color=BORDER,
                    text_color=TEXT_PRIMARY,
                    font=ctk.CTkFont(family=FONT_FAMILY, size=10, weight="bold"),
                    command=lambda p=pid: self._open_explorer_for_peer(p),
                )
                if online or is_lan:
                    exp_btn.grid(row=0, column=4, padx=(0, 10))
                self.peer_explore_buttons[pid] = exp_btn

            # Carte appareil dans l'onglet Téléphone (uniquement appareils mobiles)
            if is_mobile and hasattr(self, "phone_peers_scroll"):
                prow = ctk.CTkFrame(
                    self.phone_peers_scroll,
                    fg_color=CARD_ALT,
                    corner_radius=12,
                    border_width=1,
                    border_color=BORDER,
                )
                prow.grid(row=phone_row_idx, column=0, sticky="ew", pady=3, padx=2)
                prow.grid_columnconfigure(2, weight=1)
                phone_row_idx += 1

                pvar = self.phone_checkbox_vars.get(pid)
                if pvar is None:
                    pvar = tk.BooleanVar(value=bool(online or is_lan))
                    self.phone_checkbox_vars[pid] = pvar

                ctk.CTkCheckBox(
                    prow, text="", variable=pvar, width=20, checkbox_width=18, checkbox_height=18,
                    fg_color=ACCENT, hover_color=ACCENT_HOVER, border_color=BORDER_HOVER, corner_radius=5,
                ).grid(row=0, column=0, padx=(10, 6), pady=10)

                pavatar = ctk.CTkFrame(prow, width=34, height=34, corner_radius=10, fg_color=SURFACE, border_width=1, border_color=BORDER)
                pavatar.grid(row=0, column=1, padx=(0, 10), pady=8)
                pavatar.grid_propagate(False)
                pdot = ctk.CTkLabel(pavatar, text="", image=get_icon("smartphone", 16, dot_color if (online or is_lan) else TEXT_SECONDARY))
                pdot.place(relx=0.5, rely=0.5, anchor="center")

                pmeta = ctk.CTkFrame(prow, fg_color="transparent")
                pmeta.grid(row=0, column=2, sticky="ew", pady=6)
                ctk.CTkLabel(
                    pmeta,
                    text=pname,
                    font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
                    text_color=TEXT_PRIMARY,
                    anchor="w",
                ).pack(anchor="w")
                ctk.CTkLabel(
                    pmeta,
                    text=pid,
                    font=ctk.CTkFont(family=MONO_FAMILY, size=10),
                    text_color=TEXT_SECONDARY,
                    anchor="w",
                ).pack(anchor="w")

                pst = ctk.CTkLabel(
                    prow,
                    text=status_text,
                    font=ctk.CTkFont(family=FONT_FAMILY, size=10, weight="bold"),
                    text_color=dot_color,
                    fg_color=pill_bg,
                    corner_radius=8,
                    padx=9,
                    pady=3,
                )
                pst.grid(row=0, column=3, padx=(8, 12))
                self.phone_status_widgets[pid] = (pdot, pst)

            if is_lan_only:
                continue

            # Carte appareil dans l'onglet Appareils (appareils enregistrés uniquement)
            drow = ctk.CTkFrame(
                self.devices_scroll,
                fg_color=CARD_ALT,
                corner_radius=12,
                border_width=1,
                border_color=BORDER,
            )
            drow.grid(row=idx, column=0, sticky="ew", pady=4, padx=2)
            drow.grid_columnconfigure(1, weight=1)

            davatar = ctk.CTkFrame(drow, width=36, height=36, corner_radius=10, fg_color=SURFACE, border_width=1, border_color=BORDER)
            davatar.grid(row=0, column=0, padx=(12, 10), pady=8)
            davatar.grid_propagate(False)
            ddot = ctk.CTkLabel(davatar, text="", image=get_icon(ico_name, 17, dot_color if (online or is_lan) else TEXT_SECONDARY))
            ddot.place(relx=0.5, rely=0.5, anchor="center")

            dmeta = ctk.CTkFrame(drow, fg_color="transparent")
            dmeta.grid(row=0, column=1, sticky="ew", pady=6)
            ctk.CTkLabel(
                dmeta,
                text=pname,
                font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
                text_color=TEXT_PRIMARY,
                anchor="w",
            ).pack(anchor="w")
            ctk.CTkLabel(
                dmeta,
                text=pid,
                font=ctk.CTkFont(family=MONO_FAMILY, size=10),
                text_color=TEXT_SECONDARY,
                anchor="w",
            ).pack(anchor="w")

            dst = ctk.CTkLabel(
                drow,
                text=status_text,
                font=ctk.CTkFont(family=FONT_FAMILY, size=10, weight="bold"),
                text_color=dot_color,
                fg_color=pill_bg,
                corner_radius=8,
                padx=9,
                pady=3,
            )
            dst.grid(row=0, column=2, padx=8)
            self.device_status_dots[pid] = (ddot, dst)

            allow_var = self._peer_allow_vars.get(pid)
            if allow_var is None:
                allow_var = tk.BooleanVar(value=bool(peer.get("allow_explore", False)))
                self._peer_allow_vars[pid] = allow_var
            else:
                allow_var.set(bool(peer.get("allow_explore", False)))

            ctk.CTkCheckBox(
                drow,
                text="Autoriser accès",
                variable=allow_var,
                checkbox_width=16,
                checkbox_height=16,
                fg_color=ACCENT,
                hover_color=ACCENT_HOVER,
                font=ctk.CTkFont(family=FONT_FAMILY, size=11),
                command=lambda p=pid: self._on_peer_allow_toggled(p),
            ).grid(row=0, column=3, padx=(4, 8))

            ctk.CTkButton(
                drow,
                text="Renommer",
                width=84,
                height=30,
                corner_radius=8,
                fg_color=CARD_BG,
                hover_color=HOVER_BG,
                border_width=1,
                border_color=BORDER,
                font=ctk.CTkFont(family=FONT_FAMILY, size=11),
                command=lambda p=pid, n=pname: self._rename_peer(p, n),
            ).grid(row=0, column=4, padx=(0, 6))

            ctk.CTkButton(
                drow,
                text="Supprimer",
                width=84,
                height=30,
                corner_radius=8,
                fg_color=RED_SUBTLE,
                hover_color=RED_HOVER,
                border_width=1,
                border_color="#4C1D24",
                text_color=TEXT_PRIMARY,
                font=ctk.CTkFont(family=FONT_FAMILY, size=11),
                command=lambda p=pid: self._remove_peer(p),
            ).grid(row=0, column=5, padx=(0, 12))

        set_scrollbar_visible(self.send_peers_scroll, len(send_candidates) > 3)
        set_scrollbar_visible(self.devices_scroll, len(peers) > 4)
        if hasattr(self, "phone_peers_scroll"):
            set_scrollbar_visible(self.phone_peers_scroll, phone_row_idx > 2)

        if hasattr(self, "phone_peers_scroll") and phone_row_idx == 0:
            ctk.CTkLabel(
                self.phone_peers_scroll,
                text="Aucun téléphone enregistré.\nAjoutez son ID ci-dessous.",
                font=ctk.CTkFont(size=12),
                text_color=TEXT_SECONDARY,
                justify="center",
            ).grid(row=0, column=0, pady=20)

        self._refresh_explorer_peer_menu()

    def _update_peer_status_ui(self, peer_id: str, online: bool) -> None:
        self.peer_online[peer_id] = online
        dot_color, status_text = self._peer_status_display(peer_id)
        is_active = bool(online or peer_id in self.lan_peers)
        pill_bg = GREEN_SUBTLE if dot_color == GREEN else (ACCENT_SUBTLE if dot_color == CYAN else SURFACE)
        is_mob = self._is_mobile_peer(peer_id)
        ico_name = "smartphone" if is_mob else "monitor"
        ico_color = dot_color if is_active else TEXT_SECONDARY
        if peer_id in self.peer_status_widgets:
            dot, lbl = self.peer_status_widgets[peer_id]
            dot.configure(image=get_icon(ico_name, 16, ico_color), text="")
            lbl.configure(text=status_text, text_color=dot_color, fg_color=pill_bg)
            exp_btn = self.peer_explore_buttons.get(peer_id)
            if exp_btn is not None and exp_btn.winfo_exists():
                if not is_mob and is_active:
                    lbl.grid_configure(padx=(8, 6))
                    exp_btn.grid(row=0, column=4, padx=(0, 10))
                else:
                    lbl.grid_configure(padx=(8, 12))
                    exp_btn.grid_forget()
        if peer_id in self.phone_status_widgets:
            pdot, plbl = self.phone_status_widgets[peer_id]
            pdot.configure(image=get_icon("smartphone", 16, ico_color), text="")
            plbl.configure(text=status_text, text_color=dot_color, fg_color=pill_bg)
        if peer_id in self.device_status_dots:
            ddot, dlbl = self.device_status_dots[peer_id]
            ddot.configure(image=get_icon(ico_name, 17, ico_color), text="")
            dlbl.configure(text=status_text, text_color=dot_color, fg_color=pill_bg)
        self._refresh_explorer_peer_menu()

    def _select_all_online(self) -> None:
        for pid, var in self.peer_checkbox_vars.items():
            var.set(bool(self.peer_online.get(pid, False) or pid in self.lan_peers))

    # ------------------------------------------------------------------
    # Transferts
    # ------------------------------------------------------------------

    def _on_send_clicked(self) -> None:
        if not self.selected_paths:
            messagebox.showwarning("Aucun fichier", "Veuillez choisir ou glisser un fichier ou un dossier.")
            return
        targets = [pid for pid, var in self.peer_checkbox_vars.items() if var.get()]
        if not targets:
            messagebox.showwarning("Aucun destinataire", "Cochez au moins un PC destinataire.")
            return
        allowed, reason = self.license_manager.can_send_p2p(
            self._compute_paths_file_sizes(self.selected_paths),
            active_transfers_count=self._count_active_p2p_transfers(),
        )
        if not allowed:
            self._open_license_dialog(reason=reason)
            return

        offline = [
            pid for pid in targets
            if not self.peer_online.get(pid, False) and pid not in self.lan_peers
        ]
        if offline:
            proceed = messagebox.askyesno(
                "Destinataire(s) hors ligne",
                f"{len(offline)} PC sélectionné(s) semble(nt) hors ligne.\n"
                "Voulez-vous tout de même tenter l'envoi ?",
            )
            if not proceed:
                return

        peer_names = {p["id"]: p.get("name", p["id"]) for p in self.config_data.get("peers", [])}
        for pid, info in self.lan_peers.items():
            peer_names.setdefault(pid, str(info.get("device_name") or pid))
        pending_send = {
            "paths": list(self.selected_paths),
            "targets": list(targets),
            "peer_names": peer_names,
        }
        self._check_vpn_async(pending_send=pending_send)

    def _pause_transfer(self, transfer_id: str) -> None:
        if hasattr(self.engine, "pause_transfer"):
            self.engine.pause_transfer(transfer_id)

    def _resume_transfer(self, transfer_id: str) -> None:
        if hasattr(self.engine, "resume_transfer"):
            self.engine.resume_transfer(transfer_id)

    def _cancel_transfer(self, transfer_id: str) -> None:
        self.engine.cancel_transfer(transfer_id)

    def _cancel_all_transfers(self) -> None:
        for card in list(self.transfer_cards.values()):
            if card._last_status in ("queued", "connecting", "transferring", "paused", "reconnecting") and not card._cancelling:
                card._handle_cancel_click()
        if hasattr(self.engine, "cancel_all_transfers"):
            self.engine.cancel_all_transfers()
        if hasattr(self, "btn_cancel_all_transfers"):
            self.btn_cancel_all_transfers.grid_remove()

    def _refresh_cancel_all_visibility(self) -> None:
        if not hasattr(self, "btn_cancel_all_transfers"):
            return
        active_cnt = sum(
            1 for c in self.transfer_cards.values()
            if c._last_status in ("queued", "connecting", "transferring", "paused", "reconnecting")
        )
        if active_cnt >= 2:
            self.btn_cancel_all_transfers.grid()
        else:
            self.btn_cancel_all_transfers.grid_remove()

    def _dismiss_card(self, transfer_id: str) -> None:
        card = self.transfer_cards.pop(transfer_id, None)
        if card is not None:
            card.destroy()
        self._refresh_cancel_all_visibility()
        if not self.transfer_cards:
            self.lbl_no_transfers.grid(row=0, column=0, pady=24)

    # ------------------------------------------------------------------
    # Paramètres
    # ------------------------------------------------------------------

    def _browse_receive_dir(self) -> None:
        folder = filedialog.askdirectory(
            title="Choisir le dossier de réception",
            initialdir=self.entry_receive_dir.get().strip() or str(Path.home()),
        )
        if folder:
            self.entry_receive_dir.delete(0, tk.END)
            self.entry_receive_dir.insert(0, folder)

    def _on_autostart_toggled(self) -> None:
        desired = bool(self.var_launch_startup.get())
        ok, msg = set_autostart(desired)
        if not ok:
            self.var_launch_startup.set(is_autostart_enabled())
            self.lbl_settings_feedback.configure(text=msg, text_color=ORANGE)
        else:
            self.config_data["launch_at_startup"] = desired
            save_config(self.config_data)
            self.lbl_settings_feedback.configure(text=msg, text_color=GREEN)

    def _on_auto_update_toggled(self) -> None:
        self.config_data["auto_update"] = bool(self.var_auto_update.get())
        save_config(self.config_data)

    def _on_defender_scan_toggled(self) -> None:
        self.config_data["defender_scan_enabled"] = bool(self.var_defender_scan.get())
        save_config(self.config_data)

    def _on_direct_connections_changed(self, value: str) -> None:
        raw = str(value or "").strip().lower()
        if raw == "auto":
            self.config_data["direct_download_connections"] = "auto"
            self.downloader.set_direct_connections("auto")
            save_config(self.config_data)
            return
        try:
            n = int(raw)
        except (TypeError, ValueError):
            n = 0
        if n not in (4, 8, 16, 24):
            self.config_data["direct_download_connections"] = "auto"
            self.downloader.set_direct_connections("auto")
        else:
            self.config_data["direct_download_connections"] = n
            self.downloader.set_direct_connections(n)
        save_config(self.config_data)

    def _on_ui_animations_toggled(self) -> None:
        enabled = bool(self.var_ui_animations.get())
        self.config_data["ui_animations_enabled"] = enabled
        set_animations_enabled(enabled)
        save_config(self.config_data)

    def _save_settings(self) -> None:
        receive_dir = self.entry_receive_dir.get().strip()
        device_name = self.entry_device_name.get().strip() or socket.gethostname()

        if not receive_dir:
            messagebox.showwarning("Champ requis", "Veuillez renseigner un dossier de réception.")
            return

        Path(receive_dir).mkdir(parents=True, exist_ok=True)
        self.config_data["receive_dir"] = receive_dir
        self.config_data["device_name"] = device_name
        self.config_data.pop("signaling_url", None)
        self.config_data["start_minimized"] = bool(self.var_start_min.get())
        self.config_data["minimize_to_tray"] = bool(self.var_min_to_tray.get())
        self.config_data["notifications_enabled"] = bool(self.var_notifications.get())
        self.config_data["auto_disable_vpn"] = bool(self.var_auto_disable_vpn.get())
        self.config_data["auto_update"] = bool(self.var_auto_update.get())
        self.config_data["launch_at_startup"] = bool(self.var_launch_startup.get())
        self.config_data["remote_access_enabled"] = bool(self.var_remote_access.get())
        self.config_data["remote_allow_delete"] = bool(self.var_remote_delete.get())
        self.config_data["remote_notify_access"] = bool(self.var_remote_notify.get())
        if hasattr(self, "var_defender_scan"):
            self.config_data["defender_scan_enabled"] = bool(self.var_defender_scan.get())
        if hasattr(self, "var_ui_animations"):
            anim_on = bool(self.var_ui_animations.get())
            self.config_data["ui_animations_enabled"] = anim_on
            set_animations_enabled(anim_on)
        save_config(self.config_data)

        set_autostart(bool(self.var_launch_startup.get()))

        self.engine.update_config(
            device_name=device_name,
            receive_dir=receive_dir,
            auto_disable_vpn=bool(self.var_auto_disable_vpn.get()),
            remote_access_enabled=bool(self.var_remote_access.get()),
            remote_allow_delete=bool(self.var_remote_delete.get()),
            remote_notify_access=bool(self.var_remote_notify.get()),
            shared_roots=list(self.config_data.get("shared_roots", [])),
        )
        self.lbl_settings_feedback.configure(text="Paramètres enregistrés ✓", text_color=GREEN)
        self.after(
            2500,
            lambda: self.lbl_settings_feedback.configure(
                text=f"Configuration : {get_config_path()}", text_color=TEXT_SECONDARY
            ),
        )

    # ------------------------------------------------------------------
    # Événements du moteur P2P (drainés sur le thread Tk)
    # ------------------------------------------------------------------

    def _poll_engine_events(self) -> None:
        try:
            while True:
                event = self.event_queue.get_nowait()
                self._handle_engine_event(event)
        except queue.Empty:
            pass
        if not self._quitting:
            self.after(50, self._poll_engine_events)

    def _handle_engine_event(self, event: dict[str, Any]) -> None:
        etype = event.get("type")

        if etype == "lan_info":
            lan_ip = str(event.get("lan_ip") or "")
            port = int(event.get("http_port") or 0)
            self._lan_ip_display = lan_ip
            if hasattr(self, "lbl_lan_ip"):
                if lan_ip and port:
                    self.lbl_lan_ip.configure(
                        text=f"Réseau local (hors ligne) : {lan_ip} (port {port})",
                        text_color=CYAN,
                    )
                else:
                    self.lbl_lan_ip.configure(
                        text="Réseau local : aucune interface LAN active",
                        text_color=TEXT_SECONDARY,
                    )
            return

        if etype == "nearby_devices_updated":
            devs = event.get("devices") or {}
            if isinstance(devs, dict):
                self.nearby_devices = dict(devs)
                self._refresh_nearby_devices_ui()
                self._refresh_peer_lists()
            return

        if etype == "lan_peers_updated":
            peers_map = event.get("peers") or {}
            if isinstance(peers_map, dict):
                self.lan_peers = dict(peers_map)
                for pid, info in self.lan_peers.items():
                    dtype = str(info.get("device_type") or "").strip().lower()
                    if dtype in ("pc", "mobile"):
                        self.peer_types[pid] = dtype
                self._refresh_peer_lists()
            return

        if etype == "signaling_status":
            status = event.get("status")
            self._sig_connected = (status == "connected")
            if status == "connected":
                self.sig_dot.configure(text_color=GREEN)
                self.sig_label.configure(text="Serveur connecté", text_color=TEXT_PRIMARY)
                if not getattr(self, "_sig_pulse_job", None):
                    def _sig_pulse() -> None:
                        if self._quitting or not getattr(self, "_sig_connected", False):
                            self._sig_pulse_job = None
                            return
                        p = not getattr(self, "_sig_pulse_phase", False)
                        self._sig_pulse_phase = p
                        self.sig_dot.configure(text_color=GREEN_LIGHT if p else GREEN)
                        self._sig_pulse_job = self.after(950, _sig_pulse)
                    self._sig_pulse_job = self.after(950, _sig_pulse)
            elif status == "reconnecting":
                self.sig_dot.configure(text_color=ORANGE)
                self.sig_label.configure(text="Reconnexion...", text_color=TEXT_SECONDARY)
            elif status == "connecting":
                self.sig_dot.configure(text_color=ORANGE)
                self.sig_label.configure(text="Connexion...", text_color=TEXT_SECONDARY)
            else:
                self.sig_dot.configure(text_color=RED)
                self.sig_label.configure(text="Hors ligne", text_color=TEXT_SECONDARY)
            return

        if etype == "presence_snapshot":
            statuses = event.get("statuses") or {}
            types_changed = False
            for pid, info in statuses.items():
                online = bool(info.get("online", False))
                dtype = str(info.get("device_type") or "").strip().lower()
                self.peer_online[pid] = online
                if dtype in ("pc", "mobile"):
                    self.peer_types[pid] = dtype
                    for p in self.config_data.get("peers", []):
                        if p.get("id") == pid and p.get("device_type") != dtype:
                            p["device_type"] = dtype
                            types_changed = True
                self._update_peer_status_ui(pid, online)
            if types_changed:
                save_config(self.config_data)
                self._refresh_peer_lists()
            return

        if etype == "presence":
            pid = str(event.get("peer_id") or "")
            online = bool(event.get("online", False))
            dtype = str(event.get("device_type") or "").strip().lower()
            self.peer_online[pid] = online
            types_changed = False
            if dtype in ("pc", "mobile"):
                self.peer_types[pid] = dtype
                for p in self.config_data.get("peers", []):
                    if p.get("id") == pid and p.get("device_type") != dtype:
                        p["device_type"] = dtype
                        types_changed = True
            if types_changed:
                save_config(self.config_data)
                self._refresh_peer_lists()
            else:
                self._update_peer_status_ui(pid, online)
            return

        if etype == "presence_reset":
            for pid in list(self.peer_online.keys()):
                self.peer_online[pid] = False
                self._update_peer_status_ui(pid, False)
            return

        if etype == "transfer_progress":
            tid = str(event.get("transfer_id") or "")
            if not tid:
                return
            card = self.transfer_cards.get(tid)
            if card is None:
                self.lbl_no_transfers.grid_forget()
                card = TransferCard(
                    self.transfers_scroll,
                    transfer_id=tid,
                    direction=str(event.get("direction") or "send"),
                    peer_id=str(event.get("peer_id") or ""),
                    peer_name=str(event.get("peer_name") or event.get("peer_id") or "PC"),
                    item_name=str(event.get("item_name") or "Fichier"),
                    total_bytes=int(event.get("total_bytes") or 0),
                    on_cancel=self._cancel_transfer,
                    on_dismiss=self._dismiss_card,
                    on_pause=self._pause_transfer,
                    on_resume=self._resume_transfer,
                )
                card.pack(fill="x", padx=2, pady=4)
                self.transfer_cards[tid] = card
            card.update_state(event)
            self._refresh_cancel_all_visibility()
            peer_id_ev = str(event.get("peer_id") or "")
            if self._is_mobile_peer(peer_id_ev) and hasattr(self, "phone_transfers_scroll"):
                pcard = self.phone_transfer_cards.get(tid)
                if pcard is None:
                    self.lbl_no_phone_transfers.grid_forget()
                    pcard = TransferCard(
                        self.phone_transfers_scroll,
                        transfer_id=tid,
                        direction=str(event.get("direction") or "send"),
                        peer_id=peer_id_ev,
                        peer_name=str(event.get("peer_name") or peer_id_ev or "Téléphone"),
                        item_name=str(event.get("item_name") or "Fichier"),
                        total_bytes=int(event.get("total_bytes") or 0),
                        on_cancel=self._cancel_transfer,
                        on_dismiss=self._dismiss_phone_card,
                        on_pause=self._pause_transfer,
                        on_resume=self._resume_transfer,
                    )
                    pcard.pack(fill="x", padx=2, pady=4)
                    self.phone_transfer_cards[tid] = pcard
                pcard.update_state(event)
            if tid in self._explorer_tracked_transfers:
                pct = int(round(float(event.get("progress") or 0.0) * 100))
                self.explorer_progress.grid(row=0, column=1, padx=(8, 0))
                self.explorer_progress.set(float(event.get("progress") or 0.0))
                status = str(event.get("status") or "")
                item = str(event.get("item_name") or "Fichier")
                if status == "transferring":
                    self.lbl_explorer_status.configure(text=f"Transfert {item} : {pct}%", text_color=CYAN)
                elif status == "completed":
                    self.lbl_explorer_status.configure(text=f"Transfert terminé ✓ : {item}", text_color=GREEN)
                    self.explorer_progress.grid_forget()
                elif status == "failed":
                    self.lbl_explorer_status.configure(text=f"Échec transfert {item} : {event.get('error', '')}", text_color=RED)
                    self.explorer_progress.grid_forget()
            return

        if etype == "transfer_completed":
            tid = str(event.get("transfer_id") or "")
            if tid in self._explorer_tracked_transfers:
                self._explorer_tracked_transfers.discard(tid)
                up_info = self._explorer_upload_target.pop(tid, None)
                if up_info is not None:
                    up_peer, up_dir = up_info
                    if up_peer == self._explorer_peer_id and up_dir == self._explorer_current_path:
                        self._explorer_refresh()
            if event.get("direction") == "receive" and self.config_data.get("notifications_enabled", True):
                item_name = str(event.get("item_name") or "Fichier")
                sender = str(event.get("peer_name") or "Un PC")
                size_txt = format_bytes(int(event.get("total_bytes") or 0))
                self._notify(
                    title="NetDrop — Fichier reçu",
                    message=f"{item_name} ({size_txt}) reçu de {sender} (SHA-256 vérifié).",
                )
            return

        if etype == "fs_rpc_result":
            self._handle_fs_rpc_result(event)
            return

        if etype == "remote_fs_activity":
            self._handle_remote_fs_activity(event)
            return

        if etype == "update_check_result":
            self._handle_update_check_result(event)
            return

        if etype == "update_download_progress":
            self._handle_update_download_progress(event)
            return

        if etype == "update_download_done":
            self._handle_update_download_done(event)
            return

        if etype == "vpn_check_result":
            self._handle_vpn_check_result(event)
            return

        if etype == "firewall_result":
            self._handle_firewall_result(event)
            return

        if etype == "firewall_status":
            self._handle_firewall_status(event)
            return

        if etype == "vpn_notice":
            self._handle_vpn_notice(event)
            return

        if etype == "url_analysis_result":
            res = event.get("result") or {}
            req_url = str(event.get("url") or res.get("url") or "")
            self._handle_url_analysis_result(res)
            info_dlg = self._active_info_dialogs.get(req_url)
            if info_dlg is not None and info_dlg.winfo_exists():
                info_dlg.apply_analysis(res)
            elif info_dlg is not None:
                self._active_info_dialogs.pop(req_url, None)
            return

        if etype == "download_progress":
            did = str(event.get("download_id") or "")
            if not did:
                return
            self._dl_last_events[did] = dict(event)
            if hasattr(self, "browser_view"):
                try:
                    self.browser_view.record_download_event(event)
                except Exception:
                    pass
            card = self.download_cards.get(did)
            if card is None:
                self.lbl_no_downloads.grid_forget()
                card = DownloadCard(
                    self.downloads_scroll,
                    download_id=did,
                    title=str(event.get("title") or "Téléchargement"),
                    total_bytes=int(event.get("total_bytes") or 0),
                    mode=str(event.get("mode") or "ytdlp"),
                    on_cancel=self._dl_cancel,
                    on_dismiss=self._dl_dismiss_card,
                    on_send_pc=self._dl_send_to_pc,
                    on_send_phone=self._dl_send_to_phone,
                    on_pause=self._dl_pause,
                    on_resume=self._dl_resume,
                    on_open_details=lambda d_id: self._open_progress_dialog(d_id),
                    on_refresh_link=self._dl_refresh_link,
                )
                first_card = next(iter(self.download_cards.values()), None)
                if first_card is not None and first_card.winfo_manager() == "pack":
                    card.pack(fill="x", padx=2, pady=4, before=first_card)
                else:
                    card.pack(fill="x", padx=2, pady=4)
                self.download_cards[did] = card
            card.update_state(event)
            pdlg = self.progress_dialogs.get(did)
            if pdlg is not None and pdlg.winfo_exists():
                pdlg.update_state(event)
            return

        if etype == "download_completed":
            did = str(event.get("download_id") or "")
            saved_path = str(event.get("saved_path") or "")
            t_name = str(event.get("title") or "Fichier")
            sz = format_bytes(int(event.get("total_bytes") or 0))
            if hasattr(self, "browser_view"):
                try:
                    comp_ev = dict(event)
                    comp_ev["status"] = "completed"
                    comp_ev["progress"] = 1.0
                    self.browser_view.record_download_event(comp_ev)
                except Exception:
                    pass
            pdlg = self.progress_dialogs.get(did)
            comp_opts = self._dl_completion_opts.pop(did, None) or {}
            if pdlg is not None and pdlg.winfo_exists():
                try:
                    comp_opts = pdlg.get_completion_options()
                except Exception:
                    pass
            should_notify = comp_opts.get("notify", self.config_data.get("notifications_enabled", True))
            if should_notify:
                self._notify(title="NetDrop — Téléchargement terminé", message=f"{t_name} ({sz}) est prêt.")
            if saved_path and Path(saved_path).exists():
                deferred_open = False
                if sys.platform == "win32" and bool(self.config_data.get("defender_scan_enabled", True)):
                    try:
                        from security_shield import is_risky_download_path, scan_file_async
                        if is_risky_download_path(saved_path):
                            deferred_open = bool(comp_opts.get("open_file") and Path(saved_path).is_file())
                            dl_card = self.download_cards.get(did)
                            if dl_card is not None and dl_card.winfo_exists():
                                dl_card.set_security_status("scanning")
                            if hasattr(self, "browser_view"):
                                self.browser_view.update_download_security_status(did, "scanning")

                            def _apply_scan_res(res: dict[str, Any], _did: str = did, _sp: str = saved_path, _auto_open: bool = deferred_open) -> None:
                                st = str(res.get("status") or "")
                                ui_st = st if st in ("clean", "threat") else ""
                                c_obj = self.download_cards.get(_did)
                                if c_obj is not None and c_obj.winfo_exists():
                                    c_obj.set_security_status(ui_st)
                                if hasattr(self, "browser_view"):
                                    self.browser_view.update_download_security_status(_did, ui_st)
                                if st == "threat":
                                    self._notify(
                                        title="NetDrop — Menace détectée",
                                        message=f"Le fichier {t_name} a été signalé par Windows Defender. L'ouverture est bloquée.",
                                    )
                                elif st == "clean" and _auto_open and Path(_sp).is_file():
                                    open_file_default(_sp)

                            scan_file_async(saved_path, lambda r: self.after(0, lambda rr=r: _apply_scan_res(rr)))
                    except Exception as exc_sc:
                        logger.debug("Analyse Defender ignorée : %s", exc_sc)
                if not deferred_open and comp_opts.get("open_file") and Path(saved_path).is_file():
                    open_file_default(saved_path)
                if comp_opts.get("open_folder"):
                    open_in_explorer(saved_path)
                if comp_opts.get("send_to_peer") and comp_opts.get("target_peer_id") and Path(saved_path).is_file():
                    tp_id = str(comp_opts["target_peer_id"])
                    try:
                        self.engine.send_paths([saved_path], [tp_id])
                    except Exception as exc:
                        logger.warning("Envoi auto après téléchargement échoué: %s", exc)
            if comp_opts.get("shutdown_pc") and sys.platform == "win32":
                try:
                    cflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    subprocess.Popen(
                        ["shutdown", "/s", "/t", "60", "/c", "NetDrop : téléchargement terminé, arrêt du PC dans 60 s."],
                        creationflags=cflags,
                    )
                    self._notify(title="NetDrop — Arrêt planifié", message="Le PC s'éteindra dans 60 secondes.")
                except Exception as exc:
                    logger.warning("Arrêt PC planifié impossible : %s", exc)
            sendback = self._remote_dl_sendback.pop(did, None)
            if sendback and saved_path and Path(saved_path).is_file():
                pid = sendback["peer_id"]
                pname = sendback["peer_name"]
                try:
                    self.engine.send_paths([saved_path], [pid], peer_names={pid: pname})
                    self._notify(
                        title="NetDrop — Renvoi vers le téléphone",
                        message=f"{t_name} est en cours d'envoi vers {pname}.",
                    )
                except Exception as exc:
                    logger.warning("Impossible de renvoyer %s vers %s: %s", t_name, pname, exc)
            return

        if etype == "browser_enqueue":
            url = str(event.get("url") or "").strip()
            title = str(event.get("title") or "").strip()
            source = str(event.get("source") or "browser_ext").strip().lower()
            http_headers = dict(event.get("http_headers") or {})
            master_url = str(event.get("master_url") or "").strip()
            page_url = str(event.get("page_url") or "").strip()
            suggested_filename = str(event.get("suggested_filename") or "").strip()
            filesize = int(event.get("filesize") or 0)
            can_resume = bool(event.get("can_resume", False))
            mime_type = str(event.get("mime_type") or "").strip()
            is_direct_download = bool(event.get("is_direct_download", False))
            is_torrent = bool(event.get("is_torrent", False))
            is_magnet = bool(event.get("is_magnet", False))
            tor_file_path = str(event.get("torrent_file_path") or "").strip()
            if not url and not tor_file_path:
                return
            if is_magnet or is_torrent or is_magnet_url(url) or is_torrent_url(url, mime_type):
                if tor_file_path and Path(tor_file_path).is_file():
                    self._start_torrent_input(tor_file_path)
                    return
                if is_magnet_url(url):
                    self._start_torrent_input(url)
                    return
            direct_analysis = None
            if is_direct_download and suggested_filename:
                ext = os.path.splitext(suggested_filename)[1].lstrip(".").lower() or "bin"
                direct_analysis = {
                    "ok": True,
                    "mode": "direct",
                    "url": url,
                    "title": suggested_filename,
                    "duration": None,
                    "duration_str": "—",
                    "uploader": "",
                    "filesize": filesize,
                    "direct_filename": suggested_filename,
                    "supports_range": can_resume,
                    "range_probed": False,
                    "content_type": mime_type,
                    "qualities": [{
                        "id": "direct",
                        "label": "Fichier direct (multi-connexions)" if can_resume else "Fichier direct",
                        "format_spec": "direct",
                        "is_audio": False,
                        "ext": ext,
                    }],
                    "error": "",
                }
            is_browser_source = source in ("browser_ext", "popup", "context_menu", "inapp_browser")
            if is_browser_source and self.config_data.get("show_download_popups", True):
                # Ouvrir UNIQUEMENT la petite pop-up IDM indépendante, sans afficher la grande fenêtre principale
                self._open_download_info_dialog(
                    url=url,
                    initial_title=suggested_filename or title,
                    analysis=direct_analysis,
                    http_headers=http_headers,
                    master_url=master_url,
                    source=source,
                    page_url=page_url,
                )
            else:
                self._show_window()
                self.tabs.set("Télécharger")
                self.entry_dl_url.delete(0, tk.END)
                self.entry_dl_url.insert(0, url)
                if title:
                    self.lbl_dl_title.configure(text=title, text_color=TEXT_PRIMARY)
                self._dl_analyze_clicked()
            return

        if etype == "remote_dl_request":
            url = str(event.get("url") or "").strip()
            quality_id = str(event.get("quality") or "best").strip().lower()
            send_back = bool(event.get("send_back", False))
            peer_id = str(event.get("peer_id") or "").strip()
            peer_name = str(event.get("peer_name") or peer_id).strip()
            if not url:
                return
            q_opts = default_quality_options()
            chosen_q = dict(next((q for q in q_opts if q["id"] == quality_id), q_opts[0]))
            dl_kind = self._classify_download_kind(url, "ytdlp")
            allowed_dl, reason_dl = self.license_manager.can_start_download(
                kind=dl_kind,
                active_downloads_count=self.downloader.get_active_download_count(),
                is_queue_or_batch=False,
            )
            if not allowed_dl:
                self._open_license_dialog(reason=reason_dl)
                return
            allowed, reason = self.license_manager.can_start_video_download(
                requested_height=self._extract_requested_height(chosen_q),
                active_downloads_count=self.downloader.get_active_download_count(),
                is_queue_or_batch=False,
            )
            if not allowed:
                self._open_license_dialog(reason=reason)
                return
            constraints = self.license_manager.get_video_download_constraints()
            if constraints.get("max_height") and not chosen_q.get("is_audio") and str(chosen_q.get("id") or "best") == "best":
                chosen_q["max_height"] = int(constraints["max_height"])
            dest_dir = self.entry_dl_dest.get().strip() or str(self.config_data.get("receive_dir") or "")
            did = self.downloader.start_download(
                url=url,
                quality=chosen_q,
                dest_dir=dest_dir,
                title=f"[{peer_name}] {url}",
                mode="ytdlp",
                max_workers_override=constraints.get("max_workers"),
            )
            self.license_manager.record_video_download()
            self._refresh_license_ui()
            if send_back and peer_id:
                self._remote_dl_sendback[did] = {"peer_id": peer_id, "peer_name": peer_name}
            self.tabs.set("Télécharger")
            if self.config_data.get("notifications_enabled", True):
                self._notify(
                    title="NetDrop — Téléchargement distant",
                    message=f"{peer_name} a demandé le téléchargement d'une vidéo ({chosen_q['label']}).",
                )
            return

        if etype == "engine_update_timestamp_saved":
            ts_val = float(event.get("ts") or time.time())
            self.config_data["last_engine_update_check"] = ts_val
            try:
                save_config(self.config_data)
            except Exception:
                pass
            return

        if etype == "video_engine_update_result":
            self._checking_video_engine = False
            ok = bool(event.get("ok"))
            updated = bool(event.get("updated"))
            if hasattr(self, "btn_check_video_engine"):
                self.btn_check_video_engine.configure(
                    state="normal",
                    text="Vérifier la mise à jour du moteur vidéo",
                )
            if ok:
                self.config_data["last_engine_update_check"] = time.time()
                try:
                    save_config(self.config_data)
                except Exception:
                    pass
                if hasattr(self, "lbl_video_engine_status"):
                    status_txt = "Mise à jour installée" if updated else "Moteur à jour"
                    self.lbl_video_engine_status.configure(text=status_txt, text_color=GREEN)
            else:
                if hasattr(self, "lbl_video_engine_status"):
                    self.lbl_video_engine_status.configure(
                        text="Impossible de vérifier la mise à jour pour le moment.",
                        text_color=ORANGE,
                    )
            return

    # ------------------------------------------------------------------
    # Détection VPN & Pare-feu Windows (anti-blocage P2P)
    # ------------------------------------------------------------------

    def _check_vpn_async(self, pending_send: Optional[dict[str, Any]] = None) -> None:
        if self._checking_vpn and pending_send is None:
            return
        self._checking_vpn = True

        def _worker() -> None:
            try:
                adapters = detect_active_vpn_adapters()
            except Exception as exc:
                logger.debug("Erreur détection VPN: %s", exc)
                adapters = []
            self.event_queue.put(
                {
                    "type": "vpn_check_result",
                    "adapters": adapters,
                    "pending_send": pending_send,
                }
            )

        threading.Thread(target=_worker, name="NetDropVpnCheck", daemon=True).start()

    def _handle_vpn_check_result(self, event: dict[str, Any]) -> None:
        self._checking_vpn = False
        adapters = event.get("adapters") or []
        self._active_vpns = list(adapters)

        if adapters:
            names = ", ".join(a.get("display_name") or a.get("name") or "VPN" for a in adapters)
            self.lbl_vpn_banner.configure(
                text=(
                    f"VPN actif détecté : {names}. Les VPN peuvent bloquer les transferts P2P directs — "
                    "ajoutez NetDrop.exe aux exclusions du VPN (Split Tunneling) ou mettez-le en pause."
                )
            )
            self.vpn_banner.grid(row=0, column=0, columnspan=2, sticky="ew", padx=4, pady=(6, 4))
            self.lbl_network_status.configure(
                text=f"VPN actif détecté : {names}",
                text_color=ORANGE,
            )
        else:
            self.vpn_banner.grid_forget()
            if sys.platform == "win32":
                self.lbl_network_status.configure(
                    text="Aucun VPN actif détecté ✓",
                    text_color=GREEN,
                )

        pending = event.get("pending_send")
        if isinstance(pending, dict):
            try:
                self.engine.send_paths(
                    pending["paths"],
                    pending["targets"],
                    peer_names=pending.get("peer_names"),
                )
                self.license_manager.record_p2p_send()
                self._refresh_license_ui()
            except Exception as exc:
                messagebox.showerror("Erreur d'envoi", str(exc))

    def _check_firewall_async(self) -> None:
        if sys.platform != "win32" or self._quitting:
            return

        def _worker() -> None:
            try:
                status = check_windows_firewall_rules()
            except Exception as exc:
                status = {"checked": False, "ok": True, "message": str(exc)}
            self.event_queue.put({"type": "firewall_status", **status})

        threading.Thread(target=_worker, name="NetDropFirewallCheck", daemon=True).start()

    def _handle_firewall_status(self, event: dict[str, Any]) -> None:
        if not event.get("checked", False):
            return
        ok = bool(event.get("ok", True))
        msg = str(event.get("message") or "")
        if not ok:
            if hasattr(self, "lbl_firewall_banner") and hasattr(self, "firewall_banner"):
                self.lbl_firewall_banner.configure(text=msg or "Le pare-feu Windows peut bloquer les transferts P2P.")
                self.firewall_banner.grid(row=1, column=0, columnspan=2, sticky="ew", padx=0, pady=(0, 10))
            if hasattr(self, "lbl_network_status"):
                self.lbl_network_status.configure(text=msg, text_color=ORANGE)
        else:
            if hasattr(self, "firewall_banner"):
                self.firewall_banner.grid_forget()

    def _on_allow_firewall_clicked(self) -> None:
        if self._configuring_firewall:
            return
        self._configuring_firewall = True
        if self.btn_firewall is not None:
            self.btn_firewall.configure(state="disabled", text="Configuration en cours...")
        if hasattr(self, "btn_firewall_banner"):
            self.btn_firewall_banner.configure(state="disabled", text="Configuration...")
        self.lbl_network_status.configure(
            text="Application des règles pare-feu Windows (validez la demande administrateur si affichée)...",
            text_color=TEXT_SECONDARY,
        )

        def _worker() -> None:
            try:
                ok, message = add_windows_firewall_rules()
            except Exception as exc:
                ok, message = False, f"Erreur inattendue : {exc}"
            self.event_queue.put(
                {
                    "type": "firewall_result",
                    "ok": ok,
                    "message": message,
                }
            )

        threading.Thread(target=_worker, name="NetDropFirewall", daemon=True).start()

    def _handle_firewall_result(self, event: dict[str, Any]) -> None:
        self._configuring_firewall = False
        if self.btn_firewall is not None:
            self.btn_firewall.configure(
                state="normal",
                text="Autoriser NetDrop dans le pare-feu Windows",
            )
        if hasattr(self, "btn_firewall_banner"):
            self.btn_firewall_banner.configure(
                state="normal",
                text="Autoriser dans le pare-feu",
            )
        ok = bool(event.get("ok", False))
        message = str(event.get("message") or "")
        self.lbl_network_status.configure(
            text=message,
            text_color=GREEN if ok else ORANGE,
        )
        if ok and hasattr(self, "firewall_banner"):
            self.firewall_banner.grid_forget()

    def _handle_vpn_notice(self, event: dict[str, Any]) -> None:
        level = str(event.get("level") or "info")
        message = str(event.get("message") or "")
        if not message:
            return
        color = GREEN if level == "success" else (RED if level == "error" else (ORANGE if level == "warning" else CYAN))
        self.lbl_network_status.configure(text=message, text_color=color)
        if level in ("warning", "error"):
            self.lbl_vpn_banner.configure(text=message)
            self.vpn_banner.grid(row=0, column=0, columnspan=2, sticky="ew", padx=4, pady=(6, 4))

    # ------------------------------------------------------------------
    # Gestion des racines partagées & Explorateur distant (UI + RPC)
    # ------------------------------------------------------------------

    def _on_remote_settings_toggled(self) -> None:
        self.config_data["remote_access_enabled"] = bool(self.var_remote_access.get())
        self.config_data["remote_allow_delete"] = bool(self.var_remote_delete.get())
        self.config_data["remote_notify_access"] = bool(self.var_remote_notify.get())
        if hasattr(self, "var_defender_scan"):
            self.config_data["defender_scan_enabled"] = bool(self.var_defender_scan.get())
        if hasattr(self, "var_ui_animations"):
            anim_on = bool(self.var_ui_animations.get())
            self.config_data["ui_animations_enabled"] = anim_on
            set_animations_enabled(anim_on)
        save_config(self.config_data)
        self.engine.update_config(
            remote_access_enabled=bool(self.var_remote_access.get()),
            remote_allow_delete=bool(self.var_remote_delete.get()),
            remote_notify_access=bool(self.var_remote_notify.get()),
        )

    def _refresh_shared_roots_ui(self) -> None:
        for w in self.shared_roots_scroll.winfo_children():
            w.destroy()
        roots: list[dict[str, str]] = self.config_data.get("shared_roots", [])
        if not roots:
            ctk.CTkLabel(
                self.shared_roots_scroll,
                text="Aucun dossier partagé. Ajoutez un dossier ou un lecteur ci-dessous.",
                font=ctk.CTkFont(size=11),
                text_color=TEXT_SECONDARY,
            ).grid(row=0, column=0, pady=18)
            return

        for idx, entry in enumerate(roots):
            label = str(entry.get("name") or entry.get("path") or "")
            path_str = str(entry.get("path") or "")
            rrow = ctk.CTkFrame(
                self.shared_roots_scroll,
                fg_color=CARD_ALT,
                corner_radius=6,
                border_width=1,
                border_color=BORDER,
            )
            rrow.grid(row=idx, column=0, sticky="ew", pady=2, padx=2)
            rrow.grid_columnconfigure(0, weight=1)
            ctk.CTkLabel(
                rrow,
                text="",
                image=get_icon("folder", 14, ACCENT),
            ).grid(row=0, column=0, padx=(10, 6), pady=6)
            ctk.CTkLabel(
                rrow,
                text=f"{label}   ({path_str})",
                font=ctk.CTkFont(family=FONT_FAMILY, size=11),
                text_color=TEXT_PRIMARY,
                anchor="w",
            ).grid(row=0, column=1, sticky="w", padx=(0, 8), pady=4)
            rrow.grid_columnconfigure(1, weight=1)
            rrow.grid_columnconfigure(0, weight=0)
            ctk.CTkButton(
                rrow,
                text="",
                image=get_icon("x", 12, TEXT_SECONDARY),
                width=24,
                height=24,
                fg_color="transparent",
                hover_color=RED_SUBTLE,
                command=lambda p=path_str: self._remove_shared_root(p),
            ).grid(row=0, column=2, padx=6, pady=2)

    def _add_shared_root_entry(self, name: str, path_str: str) -> None:
        clean_path = str(Path(path_str).expanduser().resolve())
        roots: list[dict[str, str]] = self.config_data.setdefault("shared_roots", [])
        if any(os.path.normcase(str(r.get("path", ""))) == os.path.normcase(clean_path) for r in roots):
            return
        roots.append({"name": name.strip() or clean_path, "path": clean_path})
        save_config(self.config_data)
        self._refresh_shared_roots_ui()
        self.engine.update_config(shared_roots=list(roots))

    def _add_shared_folder(self) -> None:
        folder = filedialog.askdirectory(title="Choisir un dossier à partager")
        if folder:
            self._add_shared_root_entry(Path(folder).name or folder, folder)

    def _add_shared_drive(self) -> None:
        drive = self.var_drive_choice.get().strip()
        if drive:
            if drive == "/":
                label = "Macintosh HD (/)" if sys.platform == "darwin" else "Racine (/)"
            elif drive.startswith("/"):
                label = Path(drive).name or drive
            else:
                label = f"Disque ({drive.rstrip(chr(92))})"
            self._add_shared_root_entry(label, drive)

    def _remove_shared_root(self, path_str: str) -> None:
        self.config_data["shared_roots"] = [
            r for r in self.config_data.get("shared_roots", []) if r.get("path") != path_str
        ]
        save_config(self.config_data)
        self._refresh_shared_roots_ui()
        self.engine.update_config(shared_roots=list(self.config_data["shared_roots"]))

    def _handle_remote_fs_activity(self, event: dict[str, Any]) -> None:
        peer_name = str(event.get("peer_name") or event.get("peer_id") or "Un PC")
        action = str(event.get("action") or "")
        path_str = str(event.get("path") or "")
        logger.info("Activité explorateur distant : %s -> %s (%s)", peer_name, action, path_str)
        if not self.config_data.get("remote_notify_access", True):
            return
        labels = {
            "fs_list_roots": "affiche vos dossiers partagés",
            "fs_list_dir": f"explore {Path(path_str).name or path_str}",
            "fs_mkdir": f"a créé le dossier {Path(path_str).name}",
            "fs_rename": f"a renommé vers {Path(path_str).name}",
            "fs_delete": f"a supprimé {Path(path_str).name}",
            "fs_upload_here": f"a déposé {Path(path_str).name}",
            "fs_download": f"télécharge {Path(path_str).name}",
        }
        desc = labels.get(action, action)
        now = time.monotonic()
        if action in ("fs_list_roots", "fs_list_dir"):
            if now - self._last_fs_notify_at < 20.0:
                return
            self._last_fs_notify_at = now
        self._notify(title="NetDrop — Accès distant", message=f"{peer_name} {desc}.")

    def _open_explorer_for_peer(self, peer_id: str) -> None:
        self._explorer_peer_id = peer_id
        self._explorer_current_path = None
        self._explorer_parent_path = None
        self._explorer_selected = None
        self.tabs.set("Explorateur")
        self._refresh_explorer_peer_menu()
        if peer_id and self.peer_online.get(peer_id, False):
            self._explorer_refresh()

    def _refresh_explorer_peer_menu(self) -> None:
        if not hasattr(self, "menu_explorer_peer"):
            return
        online_peers = [
            p for p in self.config_data.get("peers", [])
            if p.get("id") and self.peer_online.get(p["id"], False)
        ]
        self._explorer_peer_label_map.clear()
        if not online_peers:
            self.menu_explorer_peer.configure(values=["Aucun PC en ligne"])
            self.var_explorer_peer.set("Aucun PC en ligne")
            self._explorer_peer_id = ""
            return

        values = []
        selected_label = ""
        for p in online_peers:
            pid = p["id"]
            lbl = f"{p.get('name', pid)} ({pid})"
            values.append(lbl)
            self._explorer_peer_label_map[lbl] = pid
            if pid == self._explorer_peer_id:
                selected_label = lbl

        self.menu_explorer_peer.configure(values=values)
        if selected_label:
            self.var_explorer_peer.set(selected_label)
        else:
            self.var_explorer_peer.set(values[0])
            self._explorer_peer_id = online_peers[0]["id"]

    def _on_explorer_peer_selected(self, label: str) -> None:
        pid = self._explorer_peer_label_map.get(label, "")
        self._explorer_peer_id = pid
        self._explorer_current_path = None
        self._explorer_parent_path = None
        self._explorer_selected = None
        if pid:
            self._explorer_refresh()

    def _explorer_peer_display_name(self) -> str:
        for p in self.config_data.get("peers", []):
            if p.get("id") == self._explorer_peer_id:
                return str(p.get("name") or self._explorer_peer_id)
        return self._explorer_peer_id or "PC distant"

    def _update_explorer_breadcrumb(self) -> None:
        pname = self._explorer_peer_display_name()
        if not self._explorer_current_path:
            self.lbl_explorer_path.configure(text=f"{pname}  >  Racines partagées")
            return
        raw_path = self._explorer_current_path
        if raw_path.startswith("/"):
            parts = [seg for seg in raw_path.split("/") if seg]
            crumb = f"{pname}  >  /" if not parts else f"{pname}  >  /  >  " + "  >  ".join(parts)
            self.lbl_explorer_path.configure(text=crumb)
            return
        parts = [seg for seg in raw_path.replace("/", "\\").split("\\") if seg]
        if len(parts) == 1 and parts[0].endswith(":"):
            crumb = f"{pname}  >  {parts[0]}\\"
        else:
            crumb = f"{pname}  >  " + "  >  ".join(parts)
        self.lbl_explorer_path.configure(text=crumb)

    def _render_explorer_placeholder(self, text: str, color: str = TEXT_SECONDARY) -> None:
        for w in self.explorer_scroll.winfo_children():
            w.destroy()
        self._explorer_row_frames.clear()
        ctk.CTkLabel(
            self.explorer_scroll,
            text=text,
            font=ctk.CTkFont(size=12),
            text_color=color,
            justify="center",
            wraplength=640,
        ).grid(row=0, column=0, pady=36, padx=20)

    def _run_fs_async(self, action: str, payload: Optional[dict[str, Any]] = None) -> None:
        pid = self._explorer_peer_id
        if not pid:
            self.lbl_explorer_status.configure(text="Aucun PC distant en ligne sélectionné.", text_color=ORANGE)
            return
        if self._explorer_busy:
            return
        self._explorer_busy = True
        self.lbl_explorer_status.configure(text="Communication P2P en cours...", text_color=CYAN)

        def _worker() -> None:
            try:
                res = self.engine.fs_request(pid, action, payload or {}, timeout=20.0)
                self.event_queue.put({"type": "fs_rpc_result", "action": action, "peer_id": pid, "res": res})
            except Exception as exc:
                self.event_queue.put(
                    {
                        "type": "fs_rpc_result",
                        "action": action,
                        "peer_id": pid,
                        "res": {"ok": False, "error": str(exc)},
                    }
                )

        threading.Thread(target=_worker, name="NetDropFsRpc", daemon=True).start()

    def _explorer_refresh(self) -> None:
        if not self._explorer_peer_id:
            self._render_explorer_placeholder("Aucun PC distant en ligne. Vérifiez que votre autre PC est connecté.")
            self.lbl_explorer_status.configure(text="Aucun PC en ligne sélectionné.", text_color=ORANGE)
            return
        if self._explorer_current_path:
            self._run_fs_async("fs_list_dir", {"path": self._explorer_current_path})
        else:
            self._run_fs_async("fs_list_roots", {})

    def _explorer_go_back(self) -> None:
        if not self._explorer_current_path:
            return
        if self._explorer_parent_path:
            self._explorer_current_path = self._explorer_parent_path
            self._run_fs_async("fs_list_dir", {"path": self._explorer_current_path})
        else:
            self._explorer_current_path = None
            self._explorer_parent_path = None
            self._run_fs_async("fs_list_roots", {})

    def _handle_fs_rpc_result(self, event: dict[str, Any]) -> None:
        self._explorer_busy = False
        action = str(event.get("action") or "")
        res = event.get("res") or {}
        if not res.get("ok"):
            err = str(res.get("error") or "Erreur d'accès au PC distant.")
            self.lbl_explorer_status.configure(text=err, text_color=RED)
            if action in ("fs_list_roots", "fs_list_dir"):
                self._render_explorer_placeholder(err, color=ORANGE)
            return

        if "allow_delete" in res:
            self._explorer_allow_delete = bool(res.get("allow_delete", False))
            if self._explorer_allow_delete and self._explorer_current_path:
                self.btn_exp_delete.grid(row=0, column=4, padx=6)
            else:
                self.btn_exp_delete.grid_forget()

        if action == "fs_list_roots":
            self._explorer_current_path = None
            self._explorer_parent_path = None
            self._explorer_selected = None
            self.btn_exp_delete.grid_forget()
            self._update_explorer_breadcrumb()
            roots = res.get("roots") or []
            self._explorer_entries = [
                {
                    "name": str(r.get("name") or r.get("path")),
                    "path": str(r.get("path")),
                    "is_dir": True,
                    "is_root": True,
                    "free_bytes": int(r.get("free_bytes") or 0),
                    "total_bytes": int(r.get("total_bytes") or 0),
                }
                for r in roots
            ]
            self._render_explorer_entries()
            self.lbl_explorer_status.configure(
                text=f"{len(roots)} racine(s) partagée(s) disponible(s).",
                text_color=GREEN,
            )
            return

        if action == "fs_list_dir":
            self._explorer_current_path = str(res.get("path") or "")
            self._explorer_parent_path = res.get("parent")
            self._explorer_selected = None
            self._update_explorer_breadcrumb()
            self._explorer_entries = list(res.get("entries") or [])
            self._render_explorer_entries()
            if self._explorer_allow_delete:
                self.btn_exp_delete.grid(row=0, column=4, padx=6)
            self.lbl_explorer_status.configure(
                text=f"{len(self._explorer_entries)} élément(s).",
                text_color=GREEN,
            )
            return

        if action in ("fs_mkdir", "fs_rename", "fs_delete"):
            msgs = {
                "fs_mkdir": "Dossier créé ✓",
                "fs_rename": "Élément renommé ✓",
                "fs_delete": "Élément supprimé ✓",
            }
            self.lbl_explorer_status.configure(text=msgs[action], text_color=GREEN)
            self._explorer_refresh()
            return

        if action == "fs_download":
            tids = res.get("transfer_ids") or []
            for t in tids:
                self._explorer_tracked_transfers.add(str(t))
            self.lbl_explorer_status.configure(
                text=f"Téléchargement lancé : {res.get('name', 'Fichier')}...",
                text_color=CYAN,
            )
            return

    def _render_explorer_entries(self) -> None:
        for w in self.explorer_scroll.winfo_children():
            w.destroy()
        self._explorer_row_frames.clear()

        if not self._explorer_entries:
            self._render_explorer_placeholder("Ce dossier est vide.")
            return

        for idx, item in enumerate(self._explorer_entries):
            path_str = str(item.get("path") or "")
            is_dir = bool(item.get("is_dir", False))
            is_root = bool(item.get("is_root", False))
            name = str(item.get("name") or path_str)

            row = ctk.CTkFrame(
                self.explorer_scroll,
                fg_color=CARD_ALT,
                corner_radius=6,
                border_width=1,
                border_color=BORDER,
            )
            row.grid(row=idx, column=0, sticky="ew", pady=2, padx=2)
            row.grid_columnconfigure(0, weight=1)
            self._explorer_row_frames[path_str] = row

            ico_name = "hard_drive" if is_root else ("folder" if is_dir else "file")
            ico_col = ACCENT if (is_root or is_dir) else TEXT_SECONDARY
            if is_root:
                total_b = int(item.get("total_bytes") or 0)
                free_b = int(item.get("free_bytes") or 0)
                size_txt = f"{format_bytes(free_b)} libres" if total_b > 0 else "Dossier"
                date_txt = f"/ {format_bytes(total_b)}" if total_b > 0 else ""
            else:
                size_txt = "—" if is_dir else format_bytes(int(item.get("size") or 0))
                mtime = float(item.get("mtime") or 0.0)
                date_txt = datetime.fromtimestamp(mtime).strftime("%d/%m/%Y %H:%M") if mtime > 0 else ""

            row.grid_columnconfigure(1, weight=1)
            row.grid_columnconfigure(0, weight=0)
            lbl_icon = ctk.CTkLabel(row, text="", image=get_icon(ico_name, 15, ico_col))
            lbl_icon.grid(row=0, column=0, padx=(10, 6), pady=7)
            lbl_name = ctk.CTkLabel(row, text=name, font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold" if is_dir else "normal"), text_color=TEXT_PRIMARY, anchor="w")
            lbl_name.grid(row=0, column=1, sticky="ew", padx=(0, 6), pady=7)
            lbl_size = ctk.CTkLabel(row, text=size_txt, width=105, font=ctk.CTkFont(family=FONT_FAMILY, size=11), text_color=TEXT_SECONDARY, anchor="e")
            lbl_size.grid(row=0, column=2, padx=6)
            lbl_date = ctk.CTkLabel(row, text=date_txt, width=125, font=ctk.CTkFont(family=FONT_FAMILY, size=11), text_color=TEXT_SECONDARY, anchor="e")
            lbl_date.grid(row=0, column=3, padx=(6, 10))

            for widget in (row, lbl_icon, lbl_name, lbl_size, lbl_date):
                widget.bind("<Button-1>", lambda e, it=item: self._select_explorer_item(it))
                if is_dir:
                    widget.bind("<Double-Button-1>", lambda e, p=path_str: self._open_explorer_dir(p))

    def _select_explorer_item(self, item: dict[str, Any]) -> None:
        self._explorer_selected = item
        selected_path = str(item.get("path") or "")
        for p, frame in self._explorer_row_frames.items():
            if p == selected_path:
                frame.configure(fg_color="#1d4ed8", border_color=CYAN)
            else:
                frame.configure(fg_color=CARD_ALT, border_color=BORDER)

    def _open_explorer_dir(self, path_str: str) -> None:
        self._explorer_current_path = path_str
        self._run_fs_async("fs_list_dir", {"path": path_str})

    def _prompt_text_modal(self, title: str, label: str, initial: str = "") -> Optional[str]:
        result: dict[str, Optional[str]] = {"value": None}
        dialog = ctk.CTkToplevel(self)
        dialog.title(title)
        dialog.geometry("400x180")
        dialog.resizable(False, False)
        dialog.configure(fg_color=SURFACE)
        dialog.transient(self)
        dialog.grab_set()
        if hasattr(self, "browser_view"):
            try:
                self.browser_view.track_modal(dialog)
            except Exception:
                pass
        dialog.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(dialog, text=label, font=ctk.CTkFont(size=13, weight="bold"), text_color=TEXT_PRIMARY).grid(
            row=0, column=0, sticky="w", padx=20, pady=(18, 6)
        )
        entry = ctk.CTkEntry(dialog, height=36, fg_color=CARD_BG, border_color=BORDER)
        if initial:
            entry.insert(0, initial)
            entry.select_range(0, tk.END)
        entry.grid(row=1, column=0, sticky="ew", padx=20, pady=(0, 14))
        entry.focus_set()

        btns = ctk.CTkFrame(dialog, fg_color="transparent")
        btns.grid(row=2, column=0, sticky="e", padx=20, pady=(0, 14))

        def _ok(event: Any = None) -> None:
            val = entry.get().strip()
            if not val:
                return
            result["value"] = val
            dialog.destroy()

        ctk.CTkButton(btns, text="Annuler", width=88, height=32, fg_color=CARD_ALT, hover_color="#25344f", border_width=1, border_color=BORDER, command=dialog.destroy).grid(row=0, column=0, padx=(0, 8))
        ctk.CTkButton(btns, text="Valider", width=96, height=32, fg_color=ACCENT, hover_color=ACCENT_HOVER, font=ctk.CTkFont(size=12, weight="bold"), command=_ok).grid(row=0, column=1)
        entry.bind("<Return>", _ok)
        self.wait_window(dialog)
        return result["value"]

    def _explorer_mkdir(self) -> None:
        if not self._explorer_current_path:
            self.lbl_explorer_status.configure(text="Ouvrez d'abord un dossier partagé.", text_color=ORANGE)
            return
        name = self._prompt_text_modal("Nouveau dossier", "Nom du nouveau dossier :")
        if name:
            self._run_fs_async("fs_mkdir", {"path": self._explorer_current_path, "name": name})

    def _explorer_rename_selected(self) -> None:
        item = self._explorer_selected
        if not item or item.get("is_root"):
            self.lbl_explorer_status.configure(text="Sélectionnez un fichier ou dossier à renommer.", text_color=ORANGE)
            return
        new_name = self._prompt_text_modal("Renommer", f"Nouveau nom pour « {item.get('name')} » :", initial=str(item.get("name") or ""))
        if new_name:
            self._run_fs_async("fs_rename", {"path": item["path"], "new_name": new_name})

    def _explorer_delete_selected(self) -> None:
        item = self._explorer_selected
        if not item or item.get("is_root"):
            self.lbl_explorer_status.configure(text="Sélectionnez un fichier ou dossier à supprimer.", text_color=ORANGE)
            return
        if not self._explorer_allow_delete:
            self.lbl_explorer_status.configure(text="La suppression à distance est désactivée sur ce PC.", text_color=ORANGE)
            return
        if messagebox.askyesno("Confirmer la suppression", f"Supprimer définitivement « {item.get('name')} » sur le PC distant ?"):
            self._run_fs_async("fs_delete", {"path": item["path"]})

    def _explorer_download_selected(self) -> None:
        item = self._explorer_selected
        if not item or item.get("is_root"):
            self.lbl_explorer_status.configure(text="Sélectionnez un fichier ou dossier à télécharger.", text_color=ORANGE)
            return
        self._run_fs_async("fs_download", {"path": item["path"]})

    def _explorer_upload_paths(self, paths: list[str]) -> None:
        if not self._explorer_peer_id:
            self.lbl_explorer_status.configure(text="Aucun PC distant sélectionné.", text_color=ORANGE)
            return
        if not self._explorer_current_path:
            self.lbl_explorer_status.configure(text="Ouvrez d'abord un dossier distant pour y déposer des fichiers.", text_color=ORANGE)
            return
        try:
            tids = self.engine.send_paths(
                paths,
                [self._explorer_peer_id],
                peer_names={self._explorer_peer_id: self._explorer_peer_display_name()},
                target_dir=self._explorer_current_path,
            )
            for t in tids:
                self._explorer_tracked_transfers.add(t)
                self._explorer_upload_target[t] = (self._explorer_peer_id, self._explorer_current_path)
            self.lbl_explorer_status.configure(text=f"Dépôt P2P lancé ({len(tids)} élément(s))...", text_color=CYAN)
        except Exception as exc:
            self.lbl_explorer_status.configure(text=f"Erreur d'envoi : {exc}", text_color=RED)

    def _explorer_upload_here(self) -> None:
        paths = filedialog.askopenfilenames(title="Déposer un ou plusieurs fichiers dans le dossier distant")
        if paths:
            self._explorer_upload_paths(list(paths))

    def _on_explorer_drop_files(self, event: Any) -> None:
        try:
            items = list(self.tk.splitlist(event.data))
        except Exception:
            items = [event.data]
        valid = [str(Path(i)) for i in items if i and Path(i).exists()]
        if valid:
            self._explorer_upload_paths(valid)

    # ------------------------------------------------------------------
    # Vérificateur & installateur de mise à jour (GitHub Releases)
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Licences & Abonnements NetDrop Pro
    # ------------------------------------------------------------------

    @staticmethod
    def _compute_paths_file_sizes(paths: list[str]) -> list[int]:
        sizes: list[int] = []
        for raw in paths:
            try:
                p = Path(raw)
                if p.is_file():
                    sizes.append(p.stat().st_size)
                elif p.is_dir():
                    for child in p.rglob("*"):
                        if child.is_file():
                            try:
                                sizes.append(child.stat().st_size)
                            except OSError:
                                pass
            except OSError:
                pass
        return sizes

    @staticmethod
    def _extract_requested_height(quality: Optional[dict[str, Any]]) -> Optional[int]:
        if not isinstance(quality, dict) or quality.get("is_audio"):
            return None
        for key in ("reencode_height", "max_height", "height"):
            val = quality.get(key)
            if val:
                try:
                    return int(val)
                except (TypeError, ValueError):
                    pass
        q_id = str(quality.get("id") or "").lower()
        return {"2160p": 2160, "4k": 2160, "1440p": 1440, "1080p": 1080, "720p": 720, "480p": 480, "360p": 360}.get(q_id)

    @staticmethod
    def _classify_download_kind(url: str, mode: str = "") -> str:
        low_url = str(url or "").strip().lower()
        low_mode = str(mode or "").strip().lower()
        if low_url.startswith("magnet:") or low_url.endswith(".torrent"):
            return "torrent"
        if re.search(r"\.(m3u8|mpd)(\?|$)", low_url):
            return "hls"
        if low_mode == "direct":
            return "direct"
        return "video"

    def _count_active_p2p_transfers(self) -> int:
        active_states = {"queued", "connecting", "transferring", "paused", "reconnecting"}
        count = 0
        for card in list(self.transfer_cards.values()):
            if getattr(card, "_last_status", "") in active_states:
                count += 1
        for card in list(self.phone_transfer_cards.values()):
            if getattr(card, "_last_status", "") in active_states:
                count += 1
        return count

    def _dismiss_trial_reminder_banner(self) -> None:
        self._trial_banner_dismissed = True
        if hasattr(self, "trial_reminder_banner"):
            try:
                self.trial_reminder_banner.grid_forget()
            except Exception:
                pass

    def _open_trial_reminder_whatsapp(self) -> None:
        try:
            url = self.license_manager.build_trial_reminder_whatsapp_url()
            if url:
                import webbrowser
                webbrowser.open(url)
        except Exception as exc:
            logger.debug("Impossible d'ouvrir WhatsApp rappel essai : %s", exc)

    def _schedule_license_sync_startup(self) -> None:
        if self._quitting:
            return

        def _worker() -> None:
            try:
                self.license_manager.fetch_config()
                self.license_manager.sync_trial_status()
                self.license_manager.check()
            except Exception:
                pass
            if not self._quitting:
                try:
                    self.after(0, self._refresh_license_ui)
                except Exception:
                    pass

        threading.Thread(target=_worker, name="NetDropLicenseSync", daemon=True).start()
        try:
            self.after(int(AUTO_CHECK_INTERVAL_SECONDS * 1000), self._schedule_license_sync_startup)
        except Exception:
            pass

    def _refresh_license_ui(self, status: Optional[dict[str, Any]] = None) -> None:
        st = status if isinstance(status, dict) else self.license_manager.get_status()
        tier = st.get("tier")
        if hasattr(self, "trial_reminder_banner") and hasattr(self, "lbl_trial_reminder_text"):
            days_left = int(st.get("trial_days_left") or 0)
            suspended = bool(st.get("trial_suspended"))
            show_banner = False
            banner_txt = ""
            if not self._trial_banner_dismissed:
                if suspended and tier != "pro":
                    show_banner = True
                    banner_txt = "Horloge système modifiée : reconnectez-vous à internet pour resynchroniser votre essai."
                elif tier == "trial" and 1 <= days_left <= 2:
                    show_banner = True
                    if days_left == 1:
                        banner_txt = "Dernier jour d'essai gratuit — activez votre licence pour garder toutes les fonctions."
                    else:
                        banner_txt = f"Plus que {days_left} jours d'essai gratuit — pensez à activer votre licence."
            if show_banner:
                self.lbl_trial_reminder_text.configure(text=banner_txt)
                self.trial_reminder_banner.grid(row=1, column=0, sticky="ew", padx=20, pady=(10, 0))
            else:
                self.trial_reminder_banner.grid_forget()
        badge = str(st.get("badge_text") or "Abonnement")
        if hasattr(self, "btn_sidebar_license"):
            if tier == "pro":
                fg = ORANGE_SUBTLE if st.get("offline_grace") else GREEN_SUBTLE
                bcol = ORANGE if st.get("offline_grace") else GREEN
                tcol = "#FDE68A" if st.get("offline_grace") else GREEN
                ico_col = ORANGE if st.get("offline_grace") else GREEN
            elif tier == "trial":
                fg = ACCENT_SUBTLE
                bcol = BORDER_HOVER
                tcol = TEXT_PRIMARY
                ico_col = ORANGE
            else:
                fg = CARD_ALT
                bcol = BORDER_HOVER
                tcol = TEXT_PRIMARY
                ico_col = ORANGE
            self.btn_sidebar_license.configure(
                text=badge,
                fg_color=fg,
                border_color=bcol,
                text_color=tcol,
                image=get_icon("crown", 14, ico_col),
            )
        if hasattr(self, "lbl_settings_license_status"):
            if tier == "pro":
                exp = "À vie" if st.get("is_lifetime") else str(st.get("expires_at") or "")[:10]
                extra = " (mode hors ligne)" if st.get("offline_grace") else ""
                txt = (
                    f"NetDrop Pro — {st.get('plan_label')}{extra}  •  "
                    f"Expiration : {exp}  •  Appareils : {st.get('devices_used')}/{st.get('max_devices')}"
                )
                col = ORANGE if st.get("offline_grace") else GREEN
            elif tier == "trial":
                days = int(st.get("trial_days_left") or 1)
                txt = f"Essai gratuit actif : {days} jour{'s' if days > 1 else ''} restant{'s' if days > 1 else ''} (fonctions Pro débloquées)."
                col = CYAN
            else:
                lim = st.get("free_limits") or {}
                txt = (
                    f"Version gratuite  •  P2P : {st.get('daily_p2p_used')}/{lim.get('p2p_transfers_per_day', 5)} aujourd'hui  •  "
                    f"Vidéo : {st.get('daily_video_used')}/{lim.get('video_downloads_per_day', 3)} aujourd'hui"
                )
                col = TEXT_SECONDARY
            self.lbl_settings_license_status.configure(text=txt, text_color=col)

    def _open_license_dialog(self, reason: str = "") -> None:
        if self._license_dialog is not None:
            try:
                if self._license_dialog.winfo_exists():
                    self._license_dialog.set_reason(reason)
                    self._license_dialog.refresh_view()
                    self._license_dialog.lift()
                    self._license_dialog.focus_force()
                    return
            except Exception:
                pass
        self._license_dialog = LicenseDialog(
            master=self,
            license_manager=self.license_manager,
            reason=reason,
            on_status_changed=self._refresh_license_ui,
        )
        if hasattr(self, "browser_view"):
            try:
                self.browser_view.track_modal(self._license_dialog)
            except Exception:
                pass

    def _on_header_update_clicked(self) -> None:
        if self._latest_release is not None:
            self._open_update_dialog()
        elif not self._downloading_update:
            self._check_for_updates(manual=True)

    def _open_update_dialog(self) -> None:
        if self._latest_release is None:
            self._check_for_updates(manual=True)
            return
        if self._update_dialog is not None and self._update_dialog.winfo_exists():
            self._update_dialog.deiconify()
            self._update_dialog.lift()
            self._update_dialog.focus_force()
            return
        self._update_dialog = UpdateDialog(
            self,
            release=self._latest_release,
            current_version=APP_VERSION,
            on_update_now=self._start_or_open_update,
            on_close=lambda: setattr(self, "_update_dialog", None),
        )
        if hasattr(self, "browser_view"):
            try:
                self.browser_view.track_modal(self._update_dialog)
            except Exception:
                pass
        if self._downloaded_update_path is not None and self._downloaded_update_path.exists():
            self._update_dialog.progress.set(1.0)
            self._update_dialog.set_status(
                "Mise à jour téléchargée et vérifiée. Prête à être installée.",
                color=GREEN,
                busy=False,
                btn_text="Mettre à jour maintenant",
            )

    def _start_or_open_update(self) -> None:
        if self._downloaded_update_path is not None and self._downloaded_update_path.exists():
            self._apply_downloaded_update(self._downloaded_update_path, prompt_if_busy=True)
            return
        if self._latest_release is not None and self._latest_release.get("has_setup_asset"):
            self._start_update_download(self._latest_release, auto=False)
        else:
            expected = get_expected_update_asset_name()
            self.lbl_update_status.configure(
                text=f"Aucun installeur {expected} disponible dans cette release.",
                text_color=ORANGE,
            )

    def _check_for_updates(self, manual: bool = False) -> None:
        if self._checking_update or self._downloading_update:
            return
        self._checking_update = True
        if manual:
            self.btn_check_update.configure(state="disabled", text="Vérification...")
            self.lbl_update_status.configure(
                text="Recherche d'une nouvelle version sur GitHub...",
                text_color=TEXT_SECONDARY,
            )

        def _worker() -> None:
            try:
                release = fetch_latest_release(timeout=8.0)
                self.event_queue.put(
                    {
                        "type": "update_check_result",
                        "manual": manual,
                        "ok": True,
                        "release": release,
                    }
                )
            except urllib.error.HTTPError as exc:
                self.event_queue.put(
                    {
                        "type": "update_check_result",
                        "manual": manual,
                        "ok": False,
                        "status_code": exc.code,
                        "error": f"HTTP {exc.code}",
                    }
                )
            except Exception as exc:
                self.event_queue.put(
                    {
                        "type": "update_check_result",
                        "manual": manual,
                        "ok": False,
                        "status_code": None,
                        "error": str(exc),
                    }
                )

        threading.Thread(target=_worker, name="NetDropUpdateCheck", daemon=True).start()

    def _handle_update_check_result(self, event: dict[str, Any]) -> None:
        self._checking_update = False
        manual = bool(event.get("manual", False))
        self.btn_check_update.configure(state="normal", text="Vérifier les mises à jour")

        if not event.get("ok"):
            if manual:
                code = event.get("status_code")
                if code == 404:
                    msg = f"Aucune release publiée pour le moment (v{APP_VERSION})."
                else:
                    msg = "Impossible de joindre GitHub (hors ligne ou erreur réseau)."
                self.lbl_update_status.configure(text=msg, text_color=ORANGE)
            return

        release = event.get("release") or {}
        latest_ver = str(release.get("version") or "").strip()
        if latest_ver and is_newer_version(latest_ver, APP_VERSION) and release.get("has_setup_asset"):
            self._latest_release = release
            self.btn_header_update.configure(
                text=f"MAJ v{latest_ver}",
                image=get_icon("update", 14, TEXT_WHITE),
                fg_color=ACCENT,
                hover_color=ACCENT_HOVER,
                border_color=ACCENT,
                text_color=TEXT_WHITE,
            )
            self.btn_install_update.configure(text=f"Installer v{latest_ver}")
            self.btn_install_update.grid(row=0, column=0)
            self.btn_banner_install.configure(text="Mettre à jour")
            self.lbl_banner_text.configure(
                text=f"Nouvelle version disponible : NetDrop v{latest_ver} (installée : v{APP_VERSION})"
            )
            self.update_banner.grid(row=0, column=0, sticky="ew", padx=24, pady=(16, 0))
            if hasattr(self, "browser_view"):
                try:
                    self.after(20, self.browser_view.reposition_download_bubble)
                except Exception:
                    pass
            self.lbl_update_status.configure(
                text=f"Mise à jour disponible : v{latest_ver} (installée : v{APP_VERSION})",
                text_color=CYAN,
            )
            if self.state() == "withdrawn" and self.config_data.get("notifications_enabled", True):
                self._notify(
                    title="NetDrop — Mise à jour disponible",
                    message=f"La version v{latest_ver} est disponible et prête à être installée.",
                )

            if self.config_data.get("auto_update", True):
                self._start_update_download(release, auto=not manual)
            elif manual:
                self._open_update_dialog()
        else:
            self._latest_release = None
            self.btn_header_update.configure(
                text=f"v{APP_VERSION} • MAJ",
                image=get_icon("update", 14, TEXT_SECONDARY),
                fg_color=CARD_ALT,
                hover_color=HOVER_BG,
                border_color=BORDER,
                text_color=TEXT_SECONDARY,
            )
            self.btn_install_update.grid_forget()
            if manual:
                self.lbl_update_status.configure(
                    text=f"NetDrop est à jour (v{APP_VERSION}) ✓",
                    text_color=GREEN,
                )

    def _start_update_download(self, release: dict[str, Any], auto: bool = False) -> None:
        if self._downloading_update:
            return
        url = str(release.get("download_url") or "")
        version = str(release.get("version") or "").strip()
        expected_size = int(release.get("asset_size") or 0)
        if not url or not version:
            self.lbl_update_status.configure(
                text="URL de téléchargement introuvable dans la release GitHub.",
                text_color=ORANGE,
            )
            return

        self._downloading_update = True
        self.btn_check_update.configure(state="disabled")
        self.btn_install_update.configure(state="disabled", text="Téléchargement...")
        self.btn_banner_install.configure(state="disabled", text="Téléchargement...")
        self.btn_header_update.configure(text="MAJ : 0%")
        self.update_progress_bar.set(0.0)
        self.update_progress_bar.grid(row=2, column=0, columnspan=2, sticky="ew", padx=18, pady=(0, 8))
        self.banner_progress.set(0.0)
        self.banner_progress.grid(row=1, column=0, columnspan=4, sticky="ew", padx=14, pady=(0, 8))
        self.lbl_update_status.configure(
            text=f"Téléchargement de NetDrop v{version}...",
            text_color=CYAN,
        )

        last_pct = [-1]

        def _on_progress(downloaded: int, total: int) -> None:
            pct = int(downloaded * 100 / total) if total > 0 else 0
            if pct != last_pct[0] or downloaded == total:
                last_pct[0] = pct
                self.event_queue.put(
                    {
                        "type": "update_download_progress",
                        "downloaded": downloaded,
                        "total": total,
                        "pct": pct,
                        "version": version,
                    }
                )

        def _worker() -> None:
            try:
                path = download_update_exe(
                    download_url=url,
                    version=version,
                    expected_size=expected_size,
                    progress_cb=_on_progress,
                    asset_name=str(release.get("asset_name") or ""),
                )
                self.event_queue.put(
                    {
                        "type": "update_download_done",
                        "ok": True,
                        "path": str(path),
                        "version": version,
                        "auto": auto,
                    }
                )
            except Exception as exc:
                self.event_queue.put(
                    {
                        "type": "update_download_done",
                        "ok": False,
                        "error": str(exc),
                        "version": version,
                        "auto": auto,
                    }
                )

        threading.Thread(target=_worker, name="NetDropUpdateDL", daemon=True).start()

    def _handle_update_download_progress(self, event: dict[str, Any]) -> None:
        downloaded = int(event.get("downloaded") or 0)
        total = int(event.get("total") or 0)
        pct = max(0, min(100, int(event.get("pct") or 0)))
        version = str(event.get("version") or "")
        frac = (downloaded / total) if total > 0 else 0.0
        self.update_progress_bar.set(frac)
        self.banner_progress.set(frac)
        self.btn_header_update.configure(text=f"MAJ : {pct}%")
        if total > 0:
            self.lbl_update_status.configure(
                text=f"Téléchargement v{version} : {pct}% ({format_bytes(downloaded)} / {format_bytes(total)})",
                text_color=CYAN,
            )
        else:
            self.lbl_update_status.configure(
                text=f"Téléchargement v{version} : {format_bytes(downloaded)}",
                text_color=CYAN,
            )
        if self._update_dialog is not None and self._update_dialog.winfo_exists():
            self._update_dialog.set_progress(downloaded, total, pct)

    def _handle_update_download_done(self, event: dict[str, Any]) -> None:
        self._downloading_update = False
        version = str(event.get("version") or "")
        self.btn_check_update.configure(state="normal")
        self.btn_install_update.configure(state="normal", text=f"Installer v{version}")
        self.btn_banner_install.configure(state="normal", text="Mettre à jour maintenant")

        if not event.get("ok"):
            self.update_progress_bar.grid_forget()
            self.banner_progress.grid_forget()
            self.btn_header_update.configure(text=f"MAJ disponible : v{version}")
            err = str(event.get("error") or "Erreur réseau")
            msg = f"Échec du téléchargement v{version} : {err}"
            self.lbl_update_status.configure(text=msg, text_color=ORANGE)
            if self._update_dialog is not None and self._update_dialog.winfo_exists():
                self._update_dialog.progress.set(0.0)
                self._update_dialog.set_status(msg, color=ORANGE, busy=False, btn_text="Réessayer")
            return

        new_exe = Path(str(event.get("path")))
        self._downloaded_update_path = new_exe
        self.update_progress_bar.set(1.0)
        self.banner_progress.set(1.0)
        msg = f"NetDrop v{version} téléchargé et vérifié. Prêt à installer !"
        self.lbl_update_status.configure(text=msg, text_color=GREEN)
        self.btn_header_update.configure(text=f"Installer v{version}")
        if self._update_dialog is not None and self._update_dialog.winfo_exists():
            self._update_dialog.progress.set(1.0)
            self._update_dialog.set_status(msg, color=GREEN, busy=False, btn_text="Mettre à jour maintenant")
        self._apply_downloaded_update(new_exe, prompt_if_busy=True)

    def _apply_downloaded_update(self, setup_path: Path, prompt_if_busy: bool = True) -> None:
        if sys.platform == "darwin":
            ok, msg = launch_macos_dmg_update(setup_path)
            color = GREEN if ok else RED
            self.lbl_update_status.configure(text=msg, text_color=color)
            self.btn_header_update.configure(text="DMG ouvert ✓" if ok else "Erreur MAJ")
            if self._update_dialog is not None and self._update_dialog.winfo_exists():
                self._update_dialog.set_status(
                    msg,
                    color=color,
                    busy=False,
                    btn_text="Ouvrir le .dmg" if ok else "Réessayer",
                )
            if ok and self.config_data.get("notifications_enabled", True):
                self._notify(title="NetDrop — Mise à jour prête", message=msg)
            return

        if not getattr(sys, "frozen", False):
            # En mode développement Python, on ne lance pas l'installeur automatiquement
            msg = f"Mode dev : installeur vérifié prêt dans {setup_path}"
            self.lbl_update_status.configure(text=msg, text_color=GREEN)
            if self._update_dialog is not None and self._update_dialog.winfo_exists():
                self._update_dialog.set_status(msg, color=GREEN, busy=False, btn_text="Fermer")
            return

        if self.engine.has_active_transfers():
            msg = "Mise à jour prête — terminez vos transferts puis cliquez sur « Mettre à jour maintenant »."
            self.lbl_update_status.configure(text=msg, text_color=CYAN)
            if self._update_dialog is not None and self._update_dialog.winfo_exists():
                self._update_dialog.set_status(msg, color=CYAN, busy=False, btn_text="Mettre à jour maintenant")
            if prompt_if_busy and self.config_data.get("notifications_enabled", True):
                self._notify(
                    title="NetDrop — Mise à jour prête",
                    message="Cliquez sur « Mettre à jour maintenant » une fois vos transferts terminés.",
                )
            return

        installing_msg = "Installation de la mise à jour..."
        self.lbl_update_status.configure(text=installing_msg, text_color=GREEN)
        self.btn_header_update.configure(text="Installation...")
        if self._update_dialog is not None and self._update_dialog.winfo_exists():
            self._update_dialog.set_status(installing_msg, color=GREEN, busy=True, btn_text="Installation...")
        try:
            self.update_idletasks()
        except Exception:
            pass

        start_minimized = (self.state() == "withdrawn")
        ok, msg = launch_windows_setup_update(setup_path, start_minimized=start_minimized)
        if not ok:
            self.lbl_update_status.configure(text=msg, text_color=RED)
            if self._update_dialog is not None and self._update_dialog.winfo_exists():
                self._update_dialog.set_status(msg, color=RED, busy=False, btn_text="Réessayer")
            return

        # Libérer proprement System Tray et threads puis quitter immédiatement pour éviter tout verrou
        self._quitting = True
        if self._tray_icon is not None:
            try:
                self._tray_icon.stop()
            except Exception:
                pass
        try:
            self.engine.stop()
        except Exception:
            pass
        try:
            self.downloader.shutdown()
        except Exception:
            pass
        try:
            if hasattr(self, "torrent_engine"):
                self.torrent_engine.shutdown()
        except Exception:
            pass
        try:
            if hasattr(self, "browser_view"):
                self.browser_view.shutdown()
        except Exception:
            pass
        try:
            self.browser_bridge.stop()
        except Exception:
            pass
        os._exit(0)

    def _open_update_download(self) -> None:
        self._open_update_dialog()

    def _open_update_page(self) -> None:
        self._open_update_dialog()

    # ------------------------------------------------------------------
    # System Tray (pystray) & Notifications Windows
    # ------------------------------------------------------------------

    def _setup_tray(self) -> None:
        # Sur macOS, AppKit interdit l'exécution de pystray sur un thread secondaire en parallèle de Tk.
        if sys.platform == "darwin":
            self._tray_icon = None
            return
        if pystray is None:
            return
        try:
            image = load_tray_image()
            menu = pystray.Menu(
                pystray.MenuItem("Ouvrir NetDrop", self._tray_show_window, default=True),
                pystray.MenuItem("Ouvrir le dossier de réception", self._tray_open_folder),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Quitter", self._tray_quit),
            )
            self._tray_icon = pystray.Icon("NetDrop", image, "NetDrop — P2P Direct", menu)
            threading.Thread(target=self._tray_icon.run, name="NetDropTray", daemon=True).start()
        except Exception as exc:
            logger.warning("Impossible de créer l'icône System Tray: %s", exc)
            self._tray_icon = None

    def _focus_browser_tab_from_notification(self, tab_id: str) -> None:
        self._show_window()
        try:
            self.tabs.set("Navigateur")
        except Exception:
            pass
        if hasattr(self, "browser_view") and tab_id:
            try:
                self.browser_view.switch_tab(tab_id)
            except Exception:
                pass

    def _show_clickable_web_toast(self, tab_id: str, site_name: str, title: str, body: str) -> None:
        try:
            prev = getattr(self, "_web_notif_toast", None)
            if prev is not None and prev.winfo_exists():
                prev.destroy()
        except Exception:
            pass
        try:
            win = tk.Toplevel(self)
            win.withdraw()
            win.overrideredirect(True)
            win.attributes("-topmost", True)
            win.configure(bg=CARD_BG, bd=0, highlightthickness=0)
            w, h = 330, 88
            sw = int(win.winfo_screenwidth() or 1280)
            sh = int(win.winfo_screenheight() or 720)
            win.geometry(f"{w}x{h}+{max(12, sw - w - 18)}+{max(12, sh - h - 54)}")
            card = ctk.CTkFrame(win, fg_color=CARD_BG, corner_radius=12, border_width=1, border_color=ACCENT_LIGHT)
            card.pack(fill="both", expand=True)
            display_title = str(title or site_name or "Notification")[:48]
            display_body = (str(body or "").strip() or "Appel entrant ou nouveau message")[:90]
            lbl_hdr = ctk.CTkLabel(
                card, text=f"{site_name}  •  {display_title}", anchor="w",
                font=ctk.CTkFont(size=12, weight="bold"), text_color="#FFFFFF",
            )
            lbl_hdr.pack(fill="x", padx=12, pady=(12, 2))
            lbl_msg = ctk.CTkLabel(
                card, text=display_body, anchor="w", justify="left", wraplength=300,
                font=ctk.CTkFont(size=11), text_color="#CBD5E1",
            )
            lbl_msg.pack(fill="x", padx=12, pady=(0, 10))

            def _destroy_toast() -> None:
                try:
                    if win.winfo_exists():
                        win.destroy()
                except Exception:
                    pass

            def _open(_e: Any = None) -> None:
                fade_out_window(win, duration_ms=110, on_complete=_destroy_toast)
                self._focus_browser_tab_from_notification(tab_id)

            for widget in (card, lbl_hdr, lbl_msg):
                widget.bind("<Button-1>", _open)
            self._web_notif_toast = win
            win.deiconify()
            apply_windows11_dwm(win, border_hex=ACCENT_LIGHT)
            fade_in_window(win, duration_ms=140)
            win.after(8000, lambda: fade_out_window(win, duration_ms=110, on_complete=_destroy_toast) if win.winfo_exists() else None)
        except Exception as exc:
            logger.debug("Toast notification web échoué : %s", exc)

    def _on_browser_web_notification(self, tab_id: str, domain: str, title: str, body: str) -> None:
        if self._quitting:
            return
        is_fg = False
        try:
            is_fg = (self.state() != "withdrawn") and (self.focus_displayof() is not None)
        except Exception:
            is_fg = False
        if not is_fg:
            try:
                from browser_view import flash_window_taskbar
                flash_window_taskbar(int(self.winfo_id()), count=5)
            except Exception:
                pass
        notif_title = f"{domain} — {title}" if (title and title.lower() != domain.lower()) else (title or domain)
        notif_body = body.strip() if body.strip() else "Appel entrant ou nouvelle notification"
        self._notify(title=notif_title, message=notif_body)
        self._show_clickable_web_toast(tab_id, domain, title, notif_body)

    def _open_site_permissions_dialog(self) -> None:
        from browser_view import PERMISSION_KIND_LABELS_FR
        if not hasattr(self, "browser_view"):
            return
        store = self.browser_view.site_permissions
        dlg = ctk.CTkToplevel(self)
        dlg.title("Permissions des sites")
        dlg.geometry("540x380")
        dlg.configure(fg_color=SURFACE if "SURFACE" in globals() else "#0F172A")
        try:
            dlg.transient(self)
            dlg.grab_set()
        except Exception:
            pass
        if hasattr(self, "browser_view"):
            self.browser_view.track_modal(dlg)
        hdr = ctk.CTkFrame(dlg, fg_color="transparent")
        hdr.pack(fill="x", padx=18, pady=(16, 8))
        ctk.CTkLabel(
            hdr, text="Permissions des sites",
            font=ctk.CTkFont(size=16, weight="bold"), text_color=TEXT_PRIMARY,
        ).pack(side="left")

        scroll = ctk.CTkScrollableFrame(dlg, fg_color="transparent")
        scroll.pack(fill="both", expand=True, padx=14, pady=6)

        def _refresh() -> None:
            for w in scroll.winfo_children():
                w.destroy()
            all_perms = store.list_all()
            if not all_perms:
                ctk.CTkLabel(
                    scroll, text="Aucune permission enregistrée pour le moment.",
                    font=ctk.CTkFont(size=12), text_color=TEXT_SECONDARY,
                ).pack(pady=24)
                return
            for origin, perms in all_perms.items():
                row = ctk.CTkFrame(scroll, fg_color=CARD_ALT, corner_radius=10, border_width=1, border_color=BORDER)
                row.pack(fill="x", padx=4, pady=4)
                txt_parts = [
                    f"{PERMISSION_KIND_LABELS_FR.get(k, k)} : {'Autorisé' if v == 'allow' else 'Bloqué'}"
                    for k, v in sorted(perms.items())
                ]
                left = ctk.CTkFrame(row, fg_color="transparent")
                left.pack(side="left", fill="x", expand=True, padx=12, pady=8)
                ctk.CTkLabel(left, text=origin, font=ctk.CTkFont(size=12, weight="bold"), text_color=TEXT_PRIMARY, anchor="w").pack(anchor="w")
                ctk.CTkLabel(left, text="  •  ".join(txt_parts), font=ctk.CTkFont(size=11), text_color=TEXT_SECONDARY, anchor="w").pack(anchor="w")
                ctk.CTkButton(
                    row, text="Réinitialiser", width=96, height=28, corner_radius=8,
                    fg_color=CARD_BG, hover_color=HOVER_BG, border_width=1, border_color=BORDER,
                    command=lambda o=origin: (store.remove_origin(o), self.browser_view.reload_site_permissions(reset_origins=[o]), _refresh()),
                ).pack(side="right", padx=12, pady=8)

        ctk.CTkButton(
            hdr, text="Tout réinitialiser", width=128, height=28, corner_radius=8,
            fg_color="#7F1D1D", hover_color="#991B1B",
            command=lambda: (
                (lambda _keys: (store.clear_all(), self.browser_view.reload_site_permissions(reset_origins=_keys), _refresh()))(
                    list(store.list_all().keys())
                )
            ),
        ).pack(side="right")
        _refresh()

    def _notify(self, title: str, message: str) -> None:
        if self._tray_icon is not None:
            try:
                self._tray_icon.notify(message, title)
            except Exception as exc:
                logger.debug("Notification tray échouée: %s", exc)
        elif sys.platform == "darwin":
            try:
                safe_title = str(title).replace("\\", "\\\\").replace('"', '\\"')
                safe_msg = str(message).replace("\\", "\\\\").replace('"', '\\"')
                subprocess.Popen(
                    ["osascript", "-e", f'display notification "{safe_msg}" with title "{safe_title}"'],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except Exception as exc:
                logger.debug("Notification macOS échouée: %s", exc)

    def _maximize_window(self) -> None:
        if self._quitting:
            return
        try:
            if sys.platform == "win32":
                self.state("zoomed")
            elif sys.platform == "darwin":
                self.geometry(f"{self.winfo_screenwidth()}x{self.winfo_screenheight()}+0+0")
            else:
                try:
                    self.attributes("-zoomed", True)
                except Exception:
                    self.geometry(f"{self.winfo_screenwidth()}x{self.winfo_screenheight()}+0+0")
        except Exception:
            pass

    def _hide_to_tray(self) -> None:
        # Toujours maintenir le pont HTTP local 127.0.0.1:47895 actif en arrière-plan
        if hasattr(self, "browser_bridge") and not self.browser_bridge.running and not self._quitting:
            try:
                self.browser_bridge.start()
            except Exception:
                pass
        if self._tray_icon is not None:
            self.withdraw()
        else:
            self.iconify()

    def _show_window(self) -> None:
        self.deiconify()
        self._maximize_window()
        self.after(0, self._maximize_window)
        try:
            self.attributes("-topmost", True)
            self.lift()
            self.focus_force()
            self.after(150, lambda: self.attributes("-topmost", False))
        except Exception:
            pass

    def _tray_show_window(self, icon: Any = None, item: Any = None) -> None:
        self.after(0, self._show_window)

    def _tray_open_folder(self, icon: Any = None, item: Any = None) -> None:
        self.after(0, lambda: open_in_explorer(self.config_data["receive_dir"]))

    def _tray_quit(self, icon: Any = None, item: Any = None) -> None:
        self.after(0, self.shutdown)

    def _on_close_requested(self) -> None:
        if self.config_data.get("minimize_to_tray", True):
            self._hide_to_tray()
        else:
            self.shutdown()

    def shutdown(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        try:
            self.engine.stop()
        except Exception:
            pass
        try:
            self.downloader.shutdown()
        except Exception:
            pass
        try:
            if hasattr(self, "torrent_engine"):
                self.torrent_engine.shutdown()
        except Exception:
            pass
        try:
            if hasattr(self, "browser_view"):
                self.browser_view.shutdown()
        except Exception:
            pass
        try:
            self.browser_bridge.stop()
        except Exception:
            pass
        if self._tray_icon is not None:
            try:
                self._tray_icon.stop()
            except Exception:
                pass
        self.destroy()


def main() -> None:
    if "--browser-worker" in sys.argv:
        from browser_view import run_browser_worker
        sys.exit(run_browser_worker([a for a in sys.argv[1:] if a != "--browser-worker"]))

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    ensure_permanent_ca_bundle()
    parser = argparse.ArgumentParser(description="NetDrop — Transfert de fichiers P2P")
    parser.add_argument(
        "--minimized",
        action="store_true",
        help="Lance NetDrop réduit dans la barre des tâches (System Tray)",
    )
    args, _ = parser.parse_known_args()

    app = NetDropApp(start_minimized_cli=args.minimized)
    app.mainloop()


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
