"""NetDrop — Application Windows de bureau P2P 100% WebRTC (CustomTkinter + pystray).

Permet de transférer des fichiers et dossiers directement d'un PC vers un ou plusieurs
autres PC à travers Internet sans aucun stockage serveur.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import queue
import random
import re
import socket
import subprocess
import sys
import threading
import tkinter as tk
import urllib.error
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
    detect_active_vpn_adapters,
)

logger = logging.getLogger("netdrop.app")

# ---------------------------------------------------------------------------
# Version & configuration réseau / mises à jour
# ---------------------------------------------------------------------------
APP_VERSION = "1.1.0"
DEFAULT_SIGNALING_URL = "wss://netdrop-signaling.onrender.com"
GITHUB_REPO = "Emmanuel-le-geek/NetDrop"
GITHUB_RELEASES_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
GITHUB_RELEASES_URL = f"https://github.com/{GITHUB_REPO}/releases/latest"

# ---------------------------------------------------------------------------
# Thème & constantes visuelles
# ---------------------------------------------------------------------------
BG_DARK = "#0b1220"
SURFACE = "#111a2e"
CARD_BG = "#162238"
CARD_ALT = "#1c2b45"
BORDER = "#263653"
ACCENT = "#3b82f6"
ACCENT_HOVER = "#2563eb"
CYAN = "#38bdf8"
GREEN = "#22c55e"
ORANGE = "#f59e0b"
RED = "#ef4444"
GRAY = "#64748b"
TEXT_PRIMARY = "#f8fafc"
TEXT_SECONDARY = "#94a3b8"


def resource_path(relative_path: str) -> Path:
    """Résout le chemin d'une ressource aussi bien en dev qu'en .exe PyInstaller."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / relative_path


def get_config_path() -> Path:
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


def fetch_latest_release(timeout: float = 8.0) -> dict[str, Any]:
    """Interroge l'API GitHub Releases pour récupérer la dernière version publiée."""
    req = urllib.request.Request(
        GITHUB_RELEASES_API,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"NetDrop/{APP_VERSION}",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    tag = str(data.get("tag_name") or "").strip()
    version = tag.lstrip("vV")
    html_url = str(data.get("html_url") or GITHUB_RELEASES_URL)
    download_url = html_url
    for asset in data.get("assets") or []:
        name = str(asset.get("name") or "")
        url = str(asset.get("browser_download_url") or "")
        if name.lower().endswith(".exe") and url:
            download_url = url
            break

    return {
        "tag_name": tag,
        "version": version,
        "html_url": html_url,
        "download_url": download_url,
        "notes": str(data.get("body") or ""),
    }


def load_config() -> dict[str, Any]:
    path = get_config_path()
    default_receive = str(Path.home() / "Downloads" / "NetDrop")
    default_name = socket.gethostname() or "Mon-PC"
    defaults: dict[str, Any] = {
        "device_id": generate_device_id(),
        "device_name": default_name,
        "signaling_url": DEFAULT_SIGNALING_URL,
        "receive_dir": default_receive,
        "start_minimized": False,
        "minimize_to_tray": True,
        "notifications_enabled": True,
        "auto_disable_vpn": False,
        "stun_servers": list(DEFAULT_STUN_SERVERS),
        "peers": [],
    }
    if not path.exists():
        save_config(defaults)
        return defaults
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            return defaults
        for k, v in defaults.items():
            if k not in loaded:
                loaded[k] = v
        if not loaded.get("device_id"):
            loaded["device_id"] = generate_device_id()
        if not isinstance(loaded.get("peers"), list):
            loaded["peers"] = []
        return loaded
    except Exception as exc:
        logger.warning("Erreur de lecture config.json: %s", exc)
        return defaults


def save_config(cfg: dict[str, Any]) -> None:
    path = get_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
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
        peer_name: str,
        item_name: str,
        total_bytes: int,
        on_cancel: Any,
        on_dismiss: Any,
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
        self.saved_path = ""
        self._on_cancel = on_cancel
        self._on_dismiss = on_dismiss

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

        self.btn_action = ctk.CTkButton(
            bottom,
            text="Annuler",
            width=72,
            height=26,
            fg_color="#7f1d1d",
            hover_color="#991b1b",
            font=ctk.CTkFont(size=11),
            command=lambda: self._on_cancel(self.transfer_id),
        )
        self.btn_action.grid(row=0, column=2, padx=(6, 0))

    def update_state(self, event: dict[str, Any]) -> None:
        status = str(event.get("status") or "")
        progress = float(event.get("progress") or 0.0)
        transferred = int(event.get("transferred_bytes") or 0)
        total = int(event.get("total_bytes") or 0)
        speed = float(event.get("speed_mbps") or 0.0)
        eta = event.get("eta_seconds")
        error = str(event.get("error") or "")
        saved = str(event.get("saved_path") or "")
        if saved:
            self.saved_path = saved

        self.progress.set(max(0.0, min(1.0, progress)))
        pct = int(round(progress * 100))

        if status == "connecting":
            self.lbl_status.configure(text="Connexion P2P...", text_color=ORANGE)
            self.progress.configure(progress_color=ORANGE)
            self.lbl_meta.configure(text=f"0%  •  0 o / {format_bytes(total)}")
        elif status == "transferring":
            self.lbl_status.configure(text="En cours", text_color=CYAN)
            self.progress.configure(progress_color=ACCENT)
            self.lbl_meta.configure(
                text=f"{pct}%  •  {format_bytes(transferred)} / {format_bytes(total)}  •  "
                f"{speed:.2f} Mo/s  •  Restant : {format_eta(eta)}"
            )
        elif status == "reconnecting":
            self.lbl_status.configure(text="Reprise...", text_color=ORANGE)
            self.progress.configure(progress_color=ORANGE)
            msg = error or "Reconnexion automatique en cours..."
            self.lbl_meta.configure(
                text=f"{pct}%  •  {format_bytes(transferred)} / {format_bytes(total)}  •  {msg}"
            )
        elif status == "completed":
            self.lbl_status.configure(text="Terminé ✓ (SHA-256 OK)", text_color=GREEN)
            self.progress.configure(progress_color=GREEN)
            self.progress.set(1.0)
            self.lbl_meta.configure(text=f"100%  •  {format_bytes(total)} vérifiés par SHA-256")
            if self.saved_path:
                self.btn_open.grid(row=0, column=1, padx=(6, 0))
            self.btn_action.configure(
                text="Fermer",
                fg_color=CARD_BG,
                hover_color="#25344f",
                command=lambda: self._on_dismiss(self.transfer_id),
            )
        elif status == "cancelled":
            self.lbl_status.configure(text="Annulé", text_color=GRAY)
            self.progress.configure(progress_color=GRAY)
            self.lbl_meta.configure(text=f"Transfert annulé à {pct}%")
            self.btn_action.configure(
                text="Fermer",
                fg_color=CARD_BG,
                hover_color="#25344f",
                command=lambda: self._on_dismiss(self.transfer_id),
            )
        elif status == "failed":
            self.lbl_status.configure(text="Échec", text_color=RED)
            self.progress.configure(progress_color=RED)
            self.lbl_meta.configure(text=error or "Erreur lors du transfert.")
            self.btn_action.configure(
                text="Fermer",
                fg_color=CARD_BG,
                hover_color="#25344f",
                command=lambda: self._on_dismiss(self.transfer_id),
            )


class NetDropApp(_BaseWindow):
    """Fenêtre principale CustomTkinter de NetDrop."""

    def __init__(self, start_minimized_cli: bool = False) -> None:
        super().__init__()

        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")

        self.config_data = load_config()
        self.selected_paths: list[str] = []
        self.peer_online: dict[str, bool] = {}
        self.peer_checkbox_vars: dict[str, tk.BooleanVar] = {}
        self.peer_status_widgets: dict[str, tuple[ctk.CTkLabel, ctk.CTkLabel]] = {}
        self.device_status_dots: dict[str, tuple[ctk.CTkLabel, ctk.CTkLabel]] = {}
        self.transfer_cards: dict[str, TransferCard] = {}
        self.event_queue: queue.Queue[dict[str, Any]] = queue.Queue()
        self._tray_icon: Any = None
        self._quitting = False
        self._checking_update = False
        self._latest_release: Optional[dict[str, Any]] = None
        self._checking_vpn = False
        self._configuring_firewall = False
        self._active_vpns: list[dict[str, str]] = []

        self.title(f"NetDrop v{APP_VERSION} — Transfert P2P Direct")
        self.geometry("920x700")
        self.minsize(780, 600)
        self.configure(fg_color=BG_DARK)

        ico_path = resource_path("assets/netdrop.ico")
        if ico_path.exists():
            try:
                self.iconbitmap(str(ico_path))
            except Exception:
                pass

        self._build_ui()
        self._refresh_peer_lists()

        # Démarrage du moteur P2P WebRTC
        peer_ids = [p["id"] for p in self.config_data.get("peers", []) if isinstance(p, dict) and p.get("id")]
        self.engine = P2PEngine(
            device_id=self.config_data["device_id"],
            device_name=self.config_data["device_name"],
            signaling_url=self.config_data["signaling_url"],
            receive_dir=self.config_data["receive_dir"],
            peers=peer_ids,
            stun_servers=self.config_data.get("stun_servers", DEFAULT_STUN_SERVERS),
            auto_disable_vpn=bool(self.config_data.get("auto_disable_vpn", False)),
            on_event=self.event_queue.put,
        )
        self.engine.start()

        # Icône dans la barre des tâches Windows (System Tray)
        self._setup_tray()

        self.protocol("WM_DELETE_WINDOW", self._on_close_requested)
        self.after(50, self._poll_engine_events)
        self.after(1200, self._check_vpn_async)
        self.after(2000, lambda: self._check_for_updates(manual=False))

        if start_minimized_cli or self.config_data.get("start_minimized", False):
            self.after(50, self._hide_to_tray)

    # ------------------------------------------------------------------
    # Construction de l'interface
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        # En-tête
        header = ctk.CTkFrame(
            self,
            fg_color=SURFACE,
            corner_radius=0,
            height=64,
            border_width=1,
            border_color=BORDER,
        )
        header.grid(row=0, column=0, sticky="ew")
        header.grid_columnconfigure(1, weight=1)

        brand_frame = ctk.CTkFrame(header, fg_color="transparent")
        brand_frame.grid(row=0, column=0, padx=20, pady=12, sticky="w")

        ctk.CTkLabel(
            brand_frame,
            text="NetDrop",
            font=ctk.CTkFont(size=22, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=0, column=0, sticky="w")

        ctk.CTkLabel(
            brand_frame,
            text=f"v{APP_VERSION} • 100% P2P • WebRTC • Chiffrement DTLS • SHA-256",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_SECONDARY,
        ).grid(row=1, column=0, sticky="w")

        status_pill = ctk.CTkFrame(
            header,
            fg_color=CARD_BG,
            corner_radius=16,
            border_width=1,
            border_color=BORDER,
        )
        status_pill.grid(row=0, column=2, padx=20, pady=14, sticky="e")

        self.sig_dot = ctk.CTkLabel(
            status_pill,
            text="●",
            font=ctk.CTkFont(size=13),
            text_color=ORANGE,
        )
        self.sig_dot.grid(row=0, column=0, padx=(12, 4), pady=5)

        self.sig_label = ctk.CTkLabel(
            status_pill,
            text="Connexion au serveur...",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=TEXT_PRIMARY,
        )
        self.sig_label.grid(row=0, column=1, padx=(0, 12), pady=5)

        # Bannière de mise à jour (masquée tant qu'aucune nouvelle version n'est détectée)
        self.update_banner = ctk.CTkFrame(
            self,
            fg_color="#1e3a8a",
            corner_radius=10,
            border_width=1,
            border_color=CYAN,
        )
        self.update_banner.grid_columnconfigure(0, weight=1)

        self.lbl_banner_text = ctk.CTkLabel(
            self.update_banner,
            text="",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        )
        self.lbl_banner_text.grid(row=0, column=0, sticky="w", padx=(14, 8), pady=8)

        ctk.CTkButton(
            self.update_banner,
            text="Télécharger",
            width=108,
            height=28,
            fg_color=GREEN,
            hover_color="#16a34a",
            text_color="#052e16",
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._open_update_download,
        ).grid(row=0, column=1, padx=4, pady=6)

        ctk.CTkButton(
            self.update_banner,
            text="Notes de version",
            width=120,
            height=28,
            fg_color=CARD_BG,
            hover_color=CARD_ALT,
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=11),
            command=self._open_update_page,
        ).grid(row=0, column=2, padx=4, pady=6)

        ctk.CTkButton(
            self.update_banner,
            text="✕",
            width=28,
            height=28,
            fg_color="transparent",
            hover_color="#1e40af",
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self.update_banner.grid_forget,
        ).grid(row=0, column=3, padx=(2, 8), pady=6)

        # Onglets principaux
        self.tabs = ctk.CTkTabview(
            self,
            fg_color=BG_DARK,
            segmented_button_fg_color=SURFACE,
            segmented_button_selected_color=ACCENT,
            segmented_button_selected_hover_color=ACCENT_HOVER,
            segmented_button_unselected_color=CARD_BG,
            segmented_button_unselected_hover_color="#223252",
            corner_radius=12,
        )
        self.tabs.grid(row=2, column=0, sticky="nsew", padx=16, pady=(12, 14))

        self.tab_send = self.tabs.add("Envoyer")
        self.tab_devices = self.tabs.add("Appareils")
        self.tab_settings = self.tabs.add("Paramètres")

        self._build_send_tab()
        self._build_devices_tab()
        self._build_settings_tab()

    def _build_send_tab(self) -> None:
        self.tab_send.grid_columnconfigure(0, weight=1)
        self.tab_send.grid_columnconfigure(1, weight=1)
        self.tab_send.grid_rowconfigure(3, weight=1)

        # Bandeau d'avertissement VPN (affiché uniquement si un VPN actif est détecté)
        self.vpn_banner = ctk.CTkFrame(
            self.tab_send,
            fg_color="#451a03",
            corner_radius=10,
            border_width=1,
            border_color=ORANGE,
        )
        self.vpn_banner.grid_columnconfigure(0, weight=1)

        self.lbl_vpn_banner = ctk.CTkLabel(
            self.vpn_banner,
            text="",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#fde68a",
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
            fg_color="#78350f",
            hover_color="#92400e",
            border_width=1,
            border_color=ORANGE,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._check_vpn_async,
        ).grid(row=0, column=1, padx=4, pady=6)

        ctk.CTkButton(
            self.vpn_banner,
            text="✕",
            width=28,
            height=28,
            fg_color="transparent",
            hover_color="#78350f",
            text_color="#fde68a",
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self.vpn_banner.grid_forget,
        ).grid(row=0, column=2, padx=(2, 8), pady=6)

        # Zone gauche : Sélection / Glisser-déposer
        drop_card = ctk.CTkFrame(
            self.tab_send,
            fg_color=CARD_BG,
            corner_radius=12,
            border_width=2,
            border_color=BORDER,
        )
        drop_card.grid(row=1, column=0, sticky="nsew", padx=(4, 8), pady=(6, 8))
        drop_card.grid_columnconfigure(0, weight=1)

        dnd_hint = (
            "Glissez-déposez un fichier ou dossier ici"
            if self.dnd_enabled
            else "Sélectionnez un fichier ou un dossier à envoyer"
        )
        self.lbl_drop_title = ctk.CTkLabel(
            drop_card,
            text=dnd_hint,
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=TEXT_PRIMARY,
        )
        self.lbl_drop_title.grid(row=0, column=0, padx=16, pady=(18, 4))

        self.lbl_drop_summary = ctk.CTkLabel(
            drop_card,
            text="Aucun élément sélectionné",
            font=ctk.CTkFont(size=12),
            text_color=TEXT_SECONDARY,
            wraplength=340,
            justify="center",
        )
        self.lbl_drop_summary.grid(row=1, column=0, padx=16, pady=(0, 12))

        btn_row = ctk.CTkFrame(drop_card, fg_color="transparent")
        btn_row.grid(row=2, column=0, pady=(0, 16))

        ctk.CTkButton(
            btn_row,
            text="Choisir fichier(s)",
            width=128,
            height=34,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            command=self._choose_files,
        ).grid(row=0, column=0, padx=4)

        ctk.CTkButton(
            btn_row,
            text="Choisir dossier",
            width=118,
            height=34,
            fg_color=CARD_ALT,
            hover_color="#25344f",
            border_width=1,
            border_color=BORDER,
            command=self._choose_folder,
        ).grid(row=0, column=1, padx=4)

        ctk.CTkButton(
            btn_row,
            text="Effacer",
            width=74,
            height=34,
            fg_color="transparent",
            hover_color="#25344f",
            border_width=1,
            border_color=BORDER,
            text_color=TEXT_SECONDARY,
            command=self._clear_selection,
        ).grid(row=0, column=2, padx=4)

        if self.dnd_enabled and DND_FILES is not None:
            try:
                drop_card.drop_target_register(DND_FILES)  # type: ignore[attr-defined]
                drop_card.dnd_bind("<<Drop>>", self._on_drop_files)  # type: ignore[attr-defined]
                self.lbl_drop_title.drop_target_register(DND_FILES)  # type: ignore[attr-defined]
                self.lbl_drop_title.dnd_bind("<<Drop>>", self._on_drop_files)  # type: ignore[attr-defined]
            except Exception as exc:
                logger.warning("Enregistrement DnD échoué: %s", exc)

        # Zone droite : PC appairés multi-destinataires
        peers_card = ctk.CTkFrame(
            self.tab_send,
            fg_color=CARD_BG,
            corner_radius=12,
            border_width=1,
            border_color=BORDER,
        )
        peers_card.grid(row=1, column=1, sticky="nsew", padx=(8, 4), pady=(6, 8))
        peers_card.grid_columnconfigure(0, weight=1)
        peers_card.grid_rowconfigure(1, weight=1)

        peers_header = ctk.CTkFrame(peers_card, fg_color="transparent")
        peers_header.grid(row=0, column=0, sticky="ew", padx=14, pady=(10, 4))
        peers_header.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            peers_header,
            text="Destinataires (multi-sélection)",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=0, column=0, sticky="w")

        ctk.CTkButton(
            peers_header,
            text="Tout cocher en ligne",
            width=136,
            height=26,
            fg_color=CARD_ALT,
            hover_color="#25344f",
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=11),
            command=self._select_all_online,
        ).grid(row=0, column=1, sticky="e")

        self.send_peers_scroll = ctk.CTkScrollableFrame(
            peers_card,
            fg_color="transparent",
            height=130,
        )
        self.send_peers_scroll.grid(row=1, column=0, sticky="nsew", padx=8, pady=(0, 8))
        self.send_peers_scroll.grid_columnconfigure(0, weight=1)

        # Bouton principal Envoyer
        action_bar = ctk.CTkFrame(self.tab_send, fg_color="transparent")
        action_bar.grid(row=2, column=0, columnspan=2, sticky="ew", padx=4, pady=(2, 8))
        action_bar.grid_columnconfigure(0, weight=1)

        self.btn_send = ctk.CTkButton(
            action_bar,
            text="Envoyer aux PC sélectionnés",
            height=42,
            corner_radius=10,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            font=ctk.CTkFont(size=14, weight="bold"),
            command=self._on_send_clicked,
        )
        self.btn_send.grid(row=0, column=0, sticky="ew")

        # Zone transferts en cours / terminés
        transfers_box = ctk.CTkFrame(
            self.tab_send,
            fg_color=CARD_BG,
            corner_radius=12,
            border_width=1,
            border_color=BORDER,
        )
        transfers_box.grid(row=3, column=0, columnspan=2, sticky="nsew", padx=4, pady=(0, 4))
        transfers_box.grid_columnconfigure(0, weight=1)
        transfers_box.grid_rowconfigure(1, weight=1)

        ctk.CTkLabel(
            transfers_box,
            text="Transferts actifs et récents",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=0, column=0, sticky="w", padx=14, pady=(10, 4))

        self.transfers_scroll = ctk.CTkScrollableFrame(transfers_box, fg_color="transparent")
        self.transfers_scroll.grid(row=1, column=0, sticky="nsew", padx=8, pady=(0, 10))
        self.transfers_scroll.grid_columnconfigure(0, weight=1)

        self.lbl_no_transfers = ctk.CTkLabel(
            self.transfers_scroll,
            text="Aucun transfert en cours. Les fichiers reçus apparaîtront ici automatiquement.",
            font=ctk.CTkFont(size=12),
            text_color=TEXT_SECONDARY,
        )
        self.lbl_no_transfers.grid(row=0, column=0, pady=24)

    def _build_devices_tab(self) -> None:
        self.tab_devices.grid_columnconfigure(0, weight=1)
        self.tab_devices.grid_rowconfigure(2, weight=1)

        # Mon ID
        my_card = ctk.CTkFrame(
            self.tab_devices,
            fg_color=CARD_BG,
            corner_radius=12,
            border_width=1,
            border_color=BORDER,
        )
        my_card.grid(row=0, column=0, sticky="ew", padx=4, pady=(6, 10))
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
        self.btn_copy_id.grid(row=2, column=1, padx=(0, 16), pady=(0, 16))

        # Ajouter un PC distant
        add_card = ctk.CTkFrame(
            self.tab_devices,
            fg_color=CARD_BG,
            corner_radius=12,
            border_width=1,
            border_color=BORDER,
        )
        add_card.grid(row=1, column=0, sticky="ew", padx=4, pady=(0, 10))
        add_card.grid_columnconfigure(0, weight=1)
        add_card.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            add_card,
            text="Ajouter un PC distant",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=0, column=0, columnspan=3, sticky="w", padx=16, pady=(14, 8))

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

        ctk.CTkButton(
            add_card,
            text="Ajouter",
            width=110,
            height=38,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._add_peer,
        ).grid(row=1, column=2, padx=(6, 16), pady=(0, 16))

        # Liste des appareils sauvegardés
        list_card = ctk.CTkFrame(
            self.tab_devices,
            fg_color=CARD_BG,
            corner_radius=12,
            border_width=1,
            border_color=BORDER,
        )
        list_card.grid(row=2, column=0, sticky="nsew", padx=4, pady=(0, 4))
        list_card.grid_columnconfigure(0, weight=1)
        list_card.grid_rowconfigure(1, weight=1)

        ctk.CTkLabel(
            list_card,
            text="Appareils enregistrés (sauvegarde locale JSON)",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=0, column=0, sticky="w", padx=16, pady=(12, 6))

        self.devices_scroll = ctk.CTkScrollableFrame(list_card, fg_color="transparent")
        self.devices_scroll.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 10))
        self.devices_scroll.grid_columnconfigure(0, weight=1)

    def _build_settings_tab(self) -> None:
        self.tab_settings.grid_columnconfigure(0, weight=1)
        self.tab_settings.grid_rowconfigure(0, weight=1)

        self.settings_scroll = ctk.CTkScrollableFrame(self.tab_settings, fg_color="transparent")
        self.settings_scroll.grid(row=0, column=0, sticky="nsew")
        self.settings_scroll.grid_columnconfigure(0, weight=1)

        card = ctk.CTkFrame(
            self.settings_scroll,
            fg_color=CARD_BG,
            corner_radius=12,
            border_width=1,
            border_color=BORDER,
        )
        card.grid(row=0, column=0, sticky="ew", padx=4, pady=(6, 8))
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

        # URL serveur de signalisation
        ctk.CTkLabel(
            card,
            text="URL du serveur de signalisation WebSocket",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=4, column=0, columnspan=3, sticky="w", padx=18, pady=(4, 4))

        self.entry_signaling_url = ctk.CTkEntry(
            card,
            placeholder_text="wss://netdrop-signaling.onrender.com",
            height=36,
            fg_color=SURFACE,
            border_color=BORDER,
        )
        self.entry_signaling_url.insert(0, self.config_data["signaling_url"])
        self.entry_signaling_url.grid(row=5, column=0, columnspan=3, sticky="ew", padx=18, pady=(0, 16))

        # Options System Tray & Notifications
        self.var_start_min = tk.BooleanVar(value=bool(self.config_data.get("start_minimized", False)))
        ctk.CTkSwitch(
            card,
            text="Lancer réduit dans la barre des tâches (System Tray)",
            variable=self.var_start_min,
            progress_color=ACCENT,
        ).grid(row=6, column=0, columnspan=3, sticky="w", padx=18, pady=6)

        self.var_min_to_tray = tk.BooleanVar(value=bool(self.config_data.get("minimize_to_tray", True)))
        ctk.CTkSwitch(
            card,
            text="Réduire dans le System Tray lors de la fermeture de la fenêtre",
            variable=self.var_min_to_tray,
            progress_color=ACCENT,
        ).grid(row=7, column=0, columnspan=3, sticky="w", padx=18, pady=6)

        self.var_notifications = tk.BooleanVar(value=bool(self.config_data.get("notifications_enabled", True)))
        ctk.CTkSwitch(
            card,
            text="Afficher une notification Windows à la fin d'une réception",
            variable=self.var_notifications,
            progress_color=ACCENT,
        ).grid(row=8, column=0, columnspan=3, sticky="w", padx=18, pady=(6, 16))

        # Enregistrer
        save_row = ctk.CTkFrame(card, fg_color="transparent")
        save_row.grid(row=9, column=0, columnspan=3, sticky="ew", padx=18, pady=(0, 18))
        save_row.grid_columnconfigure(0, weight=1)

        self.lbl_settings_feedback = ctk.CTkLabel(
            save_row,
            text=f"Configuration : {get_config_path()}",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_SECONDARY,
            anchor="w",
        )
        self.lbl_settings_feedback.grid(row=0, column=0, sticky="w")

        ctk.CTkButton(
            save_row,
            text="Enregistrer les paramètres",
            width=200,
            height=38,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._save_settings,
        ).grid(row=0, column=1, sticky="e")

        # Carte Réseau, Pare-feu & Anti-blocage P2P
        net_card = ctk.CTkFrame(
            self.settings_scroll,
            fg_color=CARD_BG,
            corner_radius=12,
            border_width=1,
            border_color=BORDER,
        )
        net_card.grid(row=1, column=0, sticky="ew", padx=4, pady=(4, 8))
        net_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            net_card,
            text="Réseau, Pare-feu & Anti-blocage P2P",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=0, column=0, sticky="w", padx=18, pady=(14, 2))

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

        self.var_auto_disable_vpn = tk.BooleanVar(
            value=bool(self.config_data.get("auto_disable_vpn", False))
        )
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

        # Carte Mises à jour & Version
        update_card = ctk.CTkFrame(
            self.settings_scroll,
            fg_color=CARD_BG,
            corner_radius=12,
            border_width=1,
            border_color=BORDER,
        )
        update_card.grid(row=2, column=0, sticky="ew", padx=4, pady=(4, 6))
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
        self.lbl_update_status.grid(row=1, column=0, sticky="w", padx=18, pady=(0, 14))

        self.btn_check_update = ctk.CTkButton(
            update_card,
            text="Vérifier les mises à jour",
            width=190,
            height=36,
            fg_color=CARD_ALT,
            hover_color="#25344f",
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=lambda: self._check_for_updates(manual=True),
        )
        self.btn_check_update.grid(row=0, column=1, rowspan=2, padx=18, pady=14, sticky="e")

    # ------------------------------------------------------------------
    # Sélection / glisser-déposer
    # ------------------------------------------------------------------

    def _update_selection_summary(self) -> None:
        if not self.selected_paths:
            self.lbl_drop_summary.configure(text="Aucun élément sélectionné", text_color=TEXT_SECONDARY)
            return
        if len(self.selected_paths) == 1:
            p = Path(self.selected_paths[0])
            if p.is_dir():
                self.lbl_drop_summary.configure(text=f"Dossier : {p.name}", text_color=CYAN)
            else:
                try:
                    size_txt = format_bytes(p.stat().st_size)
                except OSError:
                    size_txt = "?"
                self.lbl_drop_summary.configure(text=f"Fichier : {p.name} ({size_txt})", text_color=CYAN)
        else:
            names = ", ".join(Path(p).name for p in self.selected_paths[:3])
            extra = f" (+{len(self.selected_paths) - 3})" if len(self.selected_paths) > 3 else ""
            self.lbl_drop_summary.configure(
                text=f"{len(self.selected_paths)} éléments : {names}{extra}",
                text_color=CYAN,
            )

    def _choose_files(self) -> None:
        paths = filedialog.askopenfilenames(title="Choisir un ou plusieurs fichiers")
        if paths:
            self.selected_paths = list(paths)
            self._update_selection_summary()

    def _choose_folder(self) -> None:
        folder = filedialog.askdirectory(title="Choisir un dossier à envoyer")
        if folder:
            self.selected_paths = [folder]
            self._update_selection_summary()

    def _clear_selection(self) -> None:
        self.selected_paths = []
        self._update_selection_summary()

    def _on_drop_files(self, event: Any) -> None:
        try:
            items = list(self.tk.splitlist(event.data))
        except Exception:
            items = [event.data]
        valid = [str(Path(i)) for i in items if i and Path(i).exists()]
        if valid:
            self.selected_paths = valid
            self._update_selection_summary()

    # ------------------------------------------------------------------
    # Gestion des appareils appairés
    # ------------------------------------------------------------------

    def _copy_my_id(self) -> None:
        self.clipboard_clear()
        self.clipboard_append(self.config_data["device_id"])
        self.btn_copy_id.configure(text="Copié ✓")
        self.after(1500, lambda: self.btn_copy_id.configure(text="Copier"))

    def _add_peer(self) -> None:
        pid = self.entry_new_id.get().strip().upper()
        name = self.entry_new_name.get().strip() or pid
        if not pid:
            messagebox.showwarning("ID requis", "Veuillez saisir l'identifiant du PC distant.")
            return
        if pid == self.config_data["device_id"].upper():
            messagebox.showwarning("ID invalide", "Vous ne pouvez pas ajouter votre propre PC.")
            return
        peers: list[dict[str, str]] = self.config_data.setdefault("peers", [])
        if any(str(p.get("id", "")).upper() == pid for p in peers):
            messagebox.showinfo("Déjà présent", f"Le PC {pid} est déjà dans votre liste.")
            return

        peers.append({"id": pid, "name": name})
        save_config(self.config_data)
        self.entry_new_id.delete(0, tk.END)
        self.entry_new_name.delete(0, tk.END)
        self._refresh_peer_lists()
        self._sync_peers_with_engine()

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
        self.engine.update_peers(peer_ids, peer_names)

    def _refresh_peer_lists(self) -> None:
        # Nettoyer les deux listes
        for w in self.send_peers_scroll.winfo_children():
            w.destroy()
        for w in self.devices_scroll.winfo_children():
            w.destroy()
        self.peer_status_widgets.clear()
        self.device_status_dots.clear()

        peers: list[dict[str, str]] = self.config_data.get("peers", [])
        if not peers:
            ctk.CTkLabel(
                self.send_peers_scroll,
                text="Aucun PC appairé.\nAjoutez-en un dans l'onglet « Appareils ».",
                font=ctk.CTkFont(size=12),
                text_color=TEXT_SECONDARY,
                justify="center",
            ).grid(row=0, column=0, pady=24)
            ctk.CTkLabel(
                self.devices_scroll,
                text="Aucun appareil enregistré pour le moment.",
                font=ctk.CTkFont(size=12),
                text_color=TEXT_SECONDARY,
            ).grid(row=0, column=0, pady=24)
            return

        for idx, peer in enumerate(peers):
            pid = peer.get("id", "")
            pname = peer.get("name", pid)
            online = self.peer_online.get(pid, False)
            dot_color = GREEN if online else GRAY
            status_text = "En ligne" if online else "Hors ligne"

            # Ligne dans l'onglet Envoyer
            row = ctk.CTkFrame(
                self.send_peers_scroll,
                fg_color=CARD_ALT,
                corner_radius=8,
                border_width=1,
                border_color=BORDER,
            )
            row.grid(row=idx, column=0, sticky="ew", pady=3, padx=2)
            row.grid_columnconfigure(2, weight=1)

            var = self.peer_checkbox_vars.get(pid)
            if var is None:
                var = tk.BooleanVar(value=online)
                self.peer_checkbox_vars[pid] = var

            chk = ctk.CTkCheckBox(row, text="", variable=var, width=22, checkbox_width=18, checkbox_height=18)
            chk.grid(row=0, column=0, padx=(10, 4), pady=8)

            dot = ctk.CTkLabel(row, text="●", font=ctk.CTkFont(size=14), text_color=dot_color)
            dot.grid(row=0, column=1, padx=(0, 6))

            info = ctk.CTkLabel(
                row,
                text=f"{pname}  ({pid})",
                font=ctk.CTkFont(size=12, weight="bold"),
                text_color=TEXT_PRIMARY,
                anchor="w",
            )
            info.grid(row=0, column=2, sticky="w")

            st_lbl = ctk.CTkLabel(
                row,
                text=status_text,
                font=ctk.CTkFont(size=11),
                text_color=dot_color,
            )
            st_lbl.grid(row=0, column=3, padx=(6, 10))
            self.peer_status_widgets[pid] = (dot, st_lbl)

            # Ligne dans l'onglet Appareils
            drow = ctk.CTkFrame(
                self.devices_scroll,
                fg_color=CARD_ALT,
                corner_radius=8,
                border_width=1,
                border_color=BORDER,
            )
            drow.grid(row=idx, column=0, sticky="ew", pady=4, padx=2)
            drow.grid_columnconfigure(1, weight=1)

            ddot = ctk.CTkLabel(drow, text="●", font=ctk.CTkFont(size=14), text_color=dot_color)
            ddot.grid(row=0, column=0, padx=(12, 8), pady=10)

            dtext = ctk.CTkLabel(
                drow,
                text=f"{pname}   —   {pid}",
                font=ctk.CTkFont(size=13, weight="bold"),
                text_color=TEXT_PRIMARY,
                anchor="w",
            )
            dtext.grid(row=0, column=1, sticky="w")

            dst = ctk.CTkLabel(drow, text=status_text, font=ctk.CTkFont(size=11), text_color=dot_color)
            dst.grid(row=0, column=2, padx=10)
            self.device_status_dots[pid] = (ddot, dst)

            ctk.CTkButton(
                drow,
                text="Supprimer",
                width=84,
                height=28,
                fg_color="#7f1d1d",
                hover_color="#991b1b",
                font=ctk.CTkFont(size=11),
                command=lambda p=pid: self._remove_peer(p),
            ).grid(row=0, column=3, padx=(0, 10))

    def _update_peer_status_ui(self, peer_id: str, online: bool) -> None:
        dot_color = GREEN if online else GRAY
        status_text = "En ligne" if online else "Hors ligne"
        if peer_id in self.peer_status_widgets:
            dot, lbl = self.peer_status_widgets[peer_id]
            dot.configure(text_color=dot_color)
            lbl.configure(text=status_text, text_color=dot_color)
        if peer_id in self.device_status_dots:
            ddot, dlbl = self.device_status_dots[peer_id]
            ddot.configure(text_color=dot_color)
            dlbl.configure(text=status_text, text_color=dot_color)

    def _select_all_online(self) -> None:
        for pid, var in self.peer_checkbox_vars.items():
            var.set(bool(self.peer_online.get(pid, False)))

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

        offline = [pid for pid in targets if not self.peer_online.get(pid, False)]
        if offline:
            proceed = messagebox.askyesno(
                "Destinataire(s) hors ligne",
                f"{len(offline)} PC sélectionné(s) semble(nt) hors ligne.\n"
                "Voulez-vous tout de même tenter l'envoi ?",
            )
            if not proceed:
                return

        peer_names = {p["id"]: p.get("name", p["id"]) for p in self.config_data.get("peers", [])}
        pending_send = {
            "paths": list(self.selected_paths),
            "targets": list(targets),
            "peer_names": peer_names,
        }
        self._check_vpn_async(pending_send=pending_send)

    def _cancel_transfer(self, transfer_id: str) -> None:
        self.engine.cancel_transfer(transfer_id)

    def _dismiss_card(self, transfer_id: str) -> None:
        card = self.transfer_cards.pop(transfer_id, None)
        if card is not None:
            card.destroy()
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

    def _save_settings(self) -> None:
        receive_dir = self.entry_receive_dir.get().strip()
        device_name = self.entry_device_name.get().strip() or socket.gethostname()
        signaling_url = self.entry_signaling_url.get().strip()

        if not receive_dir:
            messagebox.showwarning("Champ requis", "Veuillez renseigner un dossier de réception.")
            return
        if not (signaling_url.startswith("ws://") or signaling_url.startswith("wss://")):
            messagebox.showwarning(
                "URL invalide",
                "L'URL du serveur de signalisation doit commencer par ws:// ou wss://",
            )
            return

        Path(receive_dir).mkdir(parents=True, exist_ok=True)
        self.config_data["receive_dir"] = receive_dir
        self.config_data["device_name"] = device_name
        self.config_data["signaling_url"] = signaling_url
        self.config_data["start_minimized"] = bool(self.var_start_min.get())
        self.config_data["minimize_to_tray"] = bool(self.var_min_to_tray.get())
        self.config_data["notifications_enabled"] = bool(self.var_notifications.get())
        self.config_data["auto_disable_vpn"] = bool(self.var_auto_disable_vpn.get())
        save_config(self.config_data)

        self.engine.update_config(
            device_name=device_name,
            signaling_url=signaling_url,
            receive_dir=receive_dir,
            auto_disable_vpn=bool(self.var_auto_disable_vpn.get()),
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

        if etype == "signaling_status":
            status = event.get("status")
            if status == "connected":
                self.sig_dot.configure(text_color=GREEN)
                self.sig_label.configure(text="Serveur connecté")
            elif status == "reconnecting":
                self.sig_dot.configure(text_color=ORANGE)
                self.sig_label.configure(text="Reconnexion au serveur...")
            elif status == "connecting":
                self.sig_dot.configure(text_color=ORANGE)
                self.sig_label.configure(text="Connexion au serveur...")
            else:
                self.sig_dot.configure(text_color=RED)
                self.sig_label.configure(text="Serveur déconnecté")
            return

        if etype == "presence_snapshot":
            statuses = event.get("statuses") or {}
            for pid, info in statuses.items():
                online = bool(info.get("online", False))
                self.peer_online[pid] = online
                self._update_peer_status_ui(pid, online)
            return

        if etype == "presence":
            pid = str(event.get("peer_id") or "")
            online = bool(event.get("online", False))
            self.peer_online[pid] = online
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
                    peer_name=str(event.get("peer_name") or event.get("peer_id") or "PC"),
                    item_name=str(event.get("item_name") or "Fichier"),
                    total_bytes=int(event.get("total_bytes") or 0),
                    on_cancel=self._cancel_transfer,
                    on_dismiss=self._dismiss_card,
                )
                card.pack(fill="x", padx=2, pady=4)
                self.transfer_cards[tid] = card
            card.update_state(event)
            return

        if etype == "transfer_completed":
            if event.get("direction") == "receive" and self.config_data.get("notifications_enabled", True):
                item_name = str(event.get("item_name") or "Fichier")
                sender = str(event.get("peer_name") or "Un PC")
                size_txt = format_bytes(int(event.get("total_bytes") or 0))
                self._notify(
                    title="NetDrop — Fichier reçu",
                    message=f"{item_name} ({size_txt}) reçu de {sender} (SHA-256 vérifié).",
                )
            return

        if etype == "update_check_result":
            self._handle_update_check_result(event)
            return

        if etype == "vpn_check_result":
            self._handle_vpn_check_result(event)
            return

        if etype == "firewall_result":
            self._handle_firewall_result(event)
            return

        if etype == "vpn_notice":
            self._handle_vpn_notice(event)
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
            except Exception as exc:
                messagebox.showerror("Erreur d'envoi", str(exc))

    def _on_allow_firewall_clicked(self) -> None:
        if self._configuring_firewall:
            return
        self._configuring_firewall = True
        self.btn_firewall.configure(state="disabled", text="Configuration en cours...")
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
        self.btn_firewall.configure(
            state="normal",
            text="Autoriser NetDrop dans le pare-feu Windows",
        )
        ok = bool(event.get("ok", False))
        message = str(event.get("message") or "")
        self.lbl_network_status.configure(
            text=message,
            text_color=GREEN if ok else ORANGE,
        )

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
    # Vérificateur de mise à jour (GitHub Releases)
    # ------------------------------------------------------------------

    def _check_for_updates(self, manual: bool = False) -> None:
        if self._checking_update:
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
            # Hors ligne ou aucune release encore publiée : aucun blocage ni popup en vérification auto.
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
        if latest_ver and is_newer_version(latest_ver, APP_VERSION):
            self._latest_release = release
            self.lbl_banner_text.configure(
                text=f"Nouvelle version disponible : NetDrop v{latest_ver} (installée : v{APP_VERSION})"
            )
            self.update_banner.grid(row=1, column=0, sticky="ew", padx=16, pady=(10, 0))
            self.lbl_update_status.configure(
                text=f"Mise à jour disponible : v{latest_ver} (installée : v{APP_VERSION})",
                text_color=CYAN,
            )
            if self.state() == "withdrawn" and self.config_data.get("notifications_enabled", True):
                self._notify(
                    title="NetDrop — Mise à jour disponible",
                    message=f"La version v{latest_ver} est disponible sur GitHub.",
                )
            if manual:
                open_now = messagebox.askyesno(
                    "Mise à jour disponible",
                    f"NetDrop v{latest_ver} est disponible (version actuelle : v{APP_VERSION}).\n\n"
                    "Voulez-vous ouvrir la page de téléchargement ?",
                )
                if open_now:
                    self._open_update_download()
        else:
            if manual:
                self.lbl_update_status.configure(
                    text=f"NetDrop est à jour (v{APP_VERSION}) ✓",
                    text_color=GREEN,
                )

    def _open_update_download(self) -> None:
        url = (
            self._latest_release.get("download_url")
            if self._latest_release
            else GITHUB_RELEASES_URL
        )
        if url:
            webbrowser.open(url)

    def _open_update_page(self) -> None:
        url = (
            self._latest_release.get("html_url")
            if self._latest_release
            else GITHUB_RELEASES_URL
        )
        if url:
            webbrowser.open(url)

    # ------------------------------------------------------------------
    # System Tray (pystray) & Notifications Windows
    # ------------------------------------------------------------------

    def _setup_tray(self) -> None:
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

    def _notify(self, title: str, message: str) -> None:
        if self._tray_icon is not None:
            try:
                self._tray_icon.notify(message, title)
            except Exception as exc:
                logger.debug("Notification tray échouée: %s", exc)

    def _hide_to_tray(self) -> None:
        if self._tray_icon is not None:
            self.withdraw()
        else:
            self.iconify()

    def _show_window(self) -> None:
        self.deiconify()
        self.lift()
        try:
            self.focus_force()
        except Exception:
            pass

    def _tray_show_window(self, icon: Any = None, item: Any = None) -> None:
        self.after(0, self._show_window)

    def _tray_open_folder(self, icon: Any = None, item: Any = None) -> None:
        self.after(0, lambda: open_in_explorer(self.config_data["receive_dir"]))

    def _tray_quit(self, icon: Any = None, item: Any = None) -> None:
        self.after(0, self.shutdown)

    def _on_close_requested(self) -> None:
        if self.config_data.get("minimize_to_tray", True) and self._tray_icon is not None:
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
        if self._tray_icon is not None:
            try:
                self._tray_icon.stop()
            except Exception:
                pass
        self.destroy()


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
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
    main()
