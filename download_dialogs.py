"""Fenêtres pop-up inspirées d'Internet Download Manager (IDM) pour NetDrop (thème sombre).

1. DownloadInfoDialog (« Info sur fichier téléchargé ») :
   - URL, Catégorie (+ ajout rapide), Qualité / Format, Enregistrer sous (...),
     mémorisation du chemin par catégorie, Description, icône de type & taille estimée,
     boutons « Plus tard », « Démarrer » et « Annuler ».
2. DownloadProgressDialog (« XX% • Nom_du_fichier.ext ») :
   - 3 onglets : « Statut téléchargement » (barre principale verte, Pause/Reprendre,
     barre segmentée multi-connexions bleue/rouge Canvas, tableau N. | Téléchargé | Info),
     « Limiteur de vitesse » (Ko/s ou Mo/s en temps réel),
     « Options à l'achèvement » (ouvrir fichier, ouvrir dossier, envoyer vers appareil, notification).
"""

from __future__ import annotations

import os
import re
import sys
import tkinter as tk
from collections import deque
from pathlib import Path
from tkinter import filedialog, messagebox
from typing import Any, Callable, Optional

import customtkinter as ctk

from video_downloader import (
    CATEGORY_EXTENSIONS,
    UNIVERSAL_CATEGORIES,
    check_disk_space,
    get_default_netdrop_downloads_dir,
    guess_category_for_filename,
)

from ui_icons import (
    ACCENT,
    ACCENT_HOVER,
    ACCENT_LIGHT,
    BG_DARK,
    BORDER,
    BORDER_LIGHT_TOP,
    CARD_ALT,
    CARD_BG,
    CARD_TOP,
    CYAN,
    GRAY,
    GREEN,
    GREEN_HOVER,
    HOVER_BG,
    INPUT_BG,
    ORANGE,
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
from ui_motion import apply_windows11_dwm, fade_in_window

DEFAULT_CATEGORIES = list(UNIVERSAL_CATEGORIES)
ANALYZING_QUALITY_LABEL = "Analyse des qualités..."

_CATEGORY_EXT_MAP = CATEGORY_EXTENSIONS


def format_bytes_fr(num_bytes: int) -> str:
    n = max(0, int(num_bytes or 0))
    if n < 1024:
        return f"{n} o"
    if n < 1024**2:
        return f"{n / 1024:.1f} Ko".replace(".", ",")
    if n < 1024**3:
        return f"{n / (1024**2):.2f} Mo".replace(".", ",")
    return f"{n / (1024**3):.2f} Go".replace(".", ",")


def format_eta_fr(seconds: Optional[float]) -> str:
    if seconds is None or seconds < 0:
        return "—"
    total = int(round(seconds))
    if total < 60:
        return f"{total} s"
    m, s = divmod(total, 60)
    if m < 60:
        return f"{m}m {s:02d}s"
    h, m = divmod(m, 60)
    return f"{h}h {m:02d}m"


def guess_category_for_file(filename_or_ext: str, is_audio: bool = False) -> str:
    return guess_category_for_filename(filename_or_ext, is_audio=is_audio)


def icon_for_category(category: str) -> str:
    return {
        "Compressés": "archive",
        "Programmes": "download",
        "Images disque": "hard_drive",
        "Vidéos": "video",
        "Musique": "music",
        "Documents": "file",
    }.get(category, "folder")


_GENERIC_TITLES = {
    "", "video", "telechargement", "index", "master", "playlist",
    "embed", "player", "index-v1-a1", "chunklist", "facebook", "instagram", "reel", "watch", "meta",
}


def _is_generic_title(title: str) -> bool:
    raw = str(title or "").strip()
    if not raw:
        return True
    stem = os.path.splitext(raw)[0].strip().lower()
    stem = re.sub(r"^\(\d+\)\s*", "", stem).strip(" _-.")
    return stem in _GENERIC_TITLES or bool(re.fullmatch(r"index[-_a-z0-9]*", stem))


def _safe_filename_from_title(title: str, ext: str = "mp4", url: str = "", page_url: str = "") -> str:
    raw = re.sub(r"^\(\d+\)\s*", "", (title or "").strip()).strip()
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", raw).strip(" .")
    clean_ext = (ext or "mp4").lstrip(".").lower()
    if _is_generic_title(cleaned):
        ref = page_url or url
        m_fb = re.search(r"facebook\.com/(reel|videos|watch)/?(?:\?v=)?(\d+)", ref, re.IGNORECASE)
        if m_fb:
            cleaned = f"Facebook_{m_fb.group(1).lower()}_{m_fb.group(2)}"
        elif "instagram.com" in ref.lower():
            m_ig = re.search(r"instagram\.com/(reel|p|tv)/([A-Za-z0-9_-]+)", ref, re.IGNORECASE)
            cleaned = f"Instagram_{m_ig.group(1).lower()}_{m_ig.group(2)}" if m_ig else "Instagram_video"
        elif "facebook.com" in ref.lower() or "fb.watch" in ref.lower() or "fbcdn.net" in ref.lower():
            cleaned = "Facebook_video"
        elif not cleaned:
            cleaned = "telechargement"
    if len(cleaned) > 120:
        cleaned = cleaned[:120].rstrip(" .")
    if cleaned.lower().endswith(f".{clean_ext}"):
        return cleaned
    return f"{cleaned}.{clean_ext}"


class DownloadInfoDialog(ctk.CTkToplevel):
    """Fenêtre « Info sur fichier téléchargé » affichée avant de lancer un téléchargement."""

    def __init__(
        self,
        master: Any,
        url: str,
        default_dir: str,
        qualities: list[dict[str, Any]],
        categories: list[str],
        category_paths: dict[str, str],
        initial_title: str = "",
        initial_filesize: int = 0,
        initial_mode: str = "ytdlp",
        initial_direct_info: Optional[dict[str, Any]] = None,
        initial_http_headers: Optional[dict[str, str]] = None,
        initial_page_url: str = "",
        on_start: Optional[Callable[[dict[str, Any]], None]] = None,
        on_queue: Optional[Callable[[dict[str, Any]], None]] = None,
        on_cancel: Optional[Callable[[], None]] = None,
        on_add_category: Optional[Callable[[str], list[str]]] = None,
        on_remember_category_path: Optional[Callable[[str, str], None]] = None,
        analyzing: bool = False,
    ) -> None:
        super().__init__(master)
        self.title("Info sur fichier téléchargé — NetDrop")
        self.geometry("690x420")
        self.minsize(620, 390)
        self.configure(fg_color=BG_DARK)
        self.resizable(True, False)

        self._default_dir = default_dir
        self._categories = list(categories) if categories else list(DEFAULT_CATEGORIES)
        self._category_paths = dict(category_paths or {})
        self._qualities = list(qualities)
        self._quality_map: dict[str, dict[str, Any]] = {q["label"]: q for q in self._qualities}
        self._mode = initial_mode
        self._direct_info = dict(initial_direct_info) if initial_direct_info else None
        self._http_headers = dict(initial_http_headers or {})
        self._page_url = str(initial_page_url or "").strip()
        self._url = str(url or "").strip()
        self._title = initial_title or ""
        self._filesize = int(initial_filesize or 0)
        self._filesize_is_estimate = False
        self._filesize_is_reencode = False
        self._analyzing = bool(analyzing)
        self._on_start = on_start
        self._on_queue = on_queue
        self._on_cancel = on_cancel
        self._on_add_category = on_add_category
        self._on_remember_category_path = on_remember_category_path
        self._user_edited_path = False

        try:
            # Dissocier de la fenêtre principale et passer au-dessus du HWND enfant WebView2
            self.transient(None)  # type: ignore[arg-type]
            self.deiconify()
            self.attributes("-topmost", True)
            self.lift()
            self.focus_force()
            if sys.platform == "win32":
                try:
                    import ctypes
                    hwnd = int(self.winfo_id())
                    # HWND_TOPMOST = -1, SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW = 0x0043
                    ctypes.windll.user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0043)
                except Exception:
                    pass
            self.after(450, lambda: self.attributes("-topmost", False) if self.winfo_exists() else None)
            apply_windows11_dwm(self, border_hex=BORDER)
            fade_in_window(self, duration_ms=140)
        except Exception:
            pass

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)

        main = ctk.CTkFrame(self, fg_color=CARD_BG, corner_radius=12, border_width=1, border_color=BORDER)
        main.grid(row=0, column=0, sticky="nsew", padx=14, pady=(14, 10))
        main.grid_columnconfigure(0, weight=1)

        # Colonne gauche : champs
        left = ctk.CTkFrame(main, fg_color="transparent")
        left.grid(row=0, column=0, sticky="nsew", padx=(16, 10), pady=14)
        left.grid_columnconfigure(1, weight=1)

        # URL
        ctk.CTkLabel(left, text="URL :", font=ctk.CTkFont(size=12, weight="bold"), text_color=TEXT_SECONDARY, anchor="w").grid(
            row=0, column=0, sticky="w", padx=(0, 10), pady=6
        )
        self.entry_url = ctk.CTkEntry(left, height=36, corner_radius=10, fg_color=INPUT_BG, border_color=BORDER, text_color=TEXT_PRIMARY)
        self.entry_url.insert(0, url)
        self.entry_url.grid(row=0, column=1, columnspan=2, sticky="ew", pady=6)

        # Catégorie + bouton +
        ctk.CTkLabel(left, text="Catégorie :", font=ctk.CTkFont(size=12, weight="bold"), text_color=TEXT_SECONDARY, anchor="w").grid(
            row=1, column=0, sticky="w", padx=(0, 10), pady=6
        )
        first_ext = self._qualities[0].get("ext", "mp4") if self._qualities else "mp4"
        initial_cat = guess_category_for_file(
            initial_title or url,
            is_audio=bool(self._qualities and self._qualities[0].get("is_audio")),
        )
        if initial_cat == "Autres" and initial_mode == "ytdlp":
            initial_cat = "Vidéos"
        if initial_cat not in self._categories:
            self._categories.append(initial_cat)

        self.var_category = tk.StringVar(value=initial_cat)
        self.menu_category = ctk.CTkOptionMenu(
            left,
            values=self._categories,
            variable=self.var_category,
            height=32,
            fg_color=CARD_ALT,
            button_color=ACCENT,
            button_hover_color=ACCENT_HOVER,
            dropdown_fg_color=SURFACE,
            command=self._on_category_changed,
        )
        self.menu_category.grid(row=1, column=1, sticky="ew", pady=6, padx=(0, 6))

        self.btn_add_cat = ctk.CTkButton(
            left,
            text="",
            image=get_icon("plus", 15, TEXT_PRIMARY),
            width=36,
            height=36,
            corner_radius=10,
            fg_color=CARD_ALT,
            hover_color=HOVER_BG,
            border_width=1,
            border_color=BORDER,
            command=self._on_add_cat_clicked,
        )
        self.btn_add_cat.grid(row=1, column=2, pady=6)

        # Qualité / Format
        ctk.CTkLabel(left, text="Qualité :", font=ctk.CTkFont(size=12, weight="bold"), text_color=TEXT_SECONDARY, anchor="w").grid(
            row=2, column=0, sticky="w", padx=(0, 10), pady=6
        )
        q_labels = [q["label"] for q in self._qualities] or ["Meilleure qualité (MP4)"]
        if self._analyzing:
            self.var_quality = tk.StringVar(value=ANALYZING_QUALITY_LABEL)
            self.menu_quality = ctk.CTkOptionMenu(
                left,
                values=[ANALYZING_QUALITY_LABEL],
                variable=self.var_quality,
                state="disabled",
                height=32,
                fg_color=CARD_ALT,
                button_color=ACCENT,
                button_hover_color=ACCENT_HOVER,
                dropdown_fg_color=SURFACE,
                command=self._on_quality_changed,
            )
        else:
            self.var_quality = tk.StringVar(value=q_labels[0])
            self.menu_quality = ctk.CTkOptionMenu(
                left,
                values=q_labels,
                variable=self.var_quality,
                height=32,
                fg_color=CARD_ALT,
                button_color=ACCENT,
                button_hover_color=ACCENT_HOVER,
                dropdown_fg_color=SURFACE,
                command=self._on_quality_changed,
            )
        self.menu_quality.grid(row=2, column=1, columnspan=2, sticky="ew", pady=6)

        # Enregistrer sous + ...
        ctk.CTkLabel(left, text="Enregistrer sous :", font=ctk.CTkFont(size=12, weight="bold"), text_color=TEXT_SECONDARY, anchor="w").grid(
            row=3, column=0, sticky="w", padx=(0, 10), pady=6
        )
        target_dir = self._resolve_dir_for_category(initial_cat)
        init_name = _safe_filename_from_title(initial_title or "telechargement", first_ext, url=url, page_url=self._page_url)
        self.entry_save_as = ctk.CTkEntry(left, height=36, corner_radius=10, fg_color=INPUT_BG, border_color=BORDER, text_color=TEXT_PRIMARY)
        self.entry_save_as.insert(0, str(Path(target_dir) / init_name))
        self.entry_save_as.bind("<KeyRelease>", lambda _e: setattr(self, "_user_edited_path", True))
        self.entry_save_as.grid(row=3, column=1, sticky="ew", pady=6, padx=(0, 6))

        self.btn_browse = ctk.CTkButton(
            left,
            text="...",
            width=36,
            height=36,
            corner_radius=10,
            fg_color=CARD_ALT,
            hover_color=HOVER_BG,
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._browse_save_as,
        )
        self.btn_browse.grid(row=3, column=2, pady=6)

        # Case à cocher mémoriser chemin
        self.var_remember_path = tk.BooleanVar(value=False)
        self.chk_remember = ctk.CTkCheckBox(
            left,
            text="Rappeler ce chemin pour la catégorie sélectionnée",
            variable=self.var_remember_path,
            font=ctk.CTkFont(size=11),
            text_color=TEXT_PRIMARY,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
        )
        self.chk_remember.grid(row=4, column=1, columnspan=2, sticky="w", pady=(2, 6))

        # Description (optionnelle)
        ctk.CTkLabel(left, text="Description :", font=ctk.CTkFont(size=12, weight="bold"), text_color=TEXT_SECONDARY, anchor="w").grid(
            row=5, column=0, sticky="w", padx=(0, 10), pady=6
        )
        self.entry_description = ctk.CTkEntry(
            left,
            height=36,
            corner_radius=10,
            placeholder_text="Optionnel…",
            fg_color=INPUT_BG,
            border_color=BORDER,
            text_color=TEXT_PRIMARY,
        )
        self.entry_description.grid(row=5, column=1, columnspan=2, sticky="ew", pady=6)

        # Statut d'analyse en bas de la colonne gauche
        self.lbl_analysis_status = ctk.CTkLabel(
            left,
            text="Analyse du lien en cours…" if self._analyzing else "",
            font=ctk.CTkFont(size=11),
            text_color=CYAN,
            anchor="w",
            justify="left",
            wraplength=420,
        )
        self.lbl_analysis_status.grid(row=6, column=0, columnspan=3, sticky="w", pady=(6, 0))

        # Colonne droite : icône vectorielle & taille estimée
        right = ctk.CTkFrame(main, width=158, fg_color=CARD_ALT, corner_radius=12, border_width=1, border_color=BORDER)
        right.grid(row=0, column=1, sticky="ns", padx=(4, 16), pady=14)
        right.grid_propagate(False)
        right.grid_columnconfigure(0, weight=1)

        icon_badge = ctk.CTkFrame(right, width=68, height=68, corner_radius=18, fg_color="#16223A", border_width=1, border_color=BORDER)
        icon_badge.grid(row=0, column=0, pady=(42, 12))
        icon_badge.grid_propagate(False)
        self.lbl_type_icon = ctk.CTkLabel(
            icon_badge,
            text="",
            image=get_accent_icon(icon_for_category(initial_cat), 34, glow=True),
        )
        self.lbl_type_icon.place(relx=0.5, rely=0.5, anchor="center")

        ctk.CTkLabel(
            right,
            text="Taille estimée",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_SECONDARY,
        ).grid(row=1, column=0, pady=(4, 2))

        size_str = format_bytes_fr(self._filesize) if self._filesize > 0 else "Inconnue"
        self.lbl_filesize = ctk.CTkLabel(
            right,
            text=size_str,
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=TEXT_PRIMARY,
        )
        self.lbl_filesize.grid(row=2, column=0, pady=(0, 20))

        # Barre inférieure : 3 boutons
        btn_row = ctk.CTkFrame(self, fg_color="transparent")
        btn_row.grid(row=1, column=0, sticky="e", padx=16, pady=(0, 14))

        self.btn_later = ctk.CTkButton(
            btn_row,
            text="Plus tard",
            width=116,
            height=40,
            corner_radius=10,
            fg_color=CARD_ALT,
            hover_color=HOVER_BG,
            border_width=1,
            border_color=BORDER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._handle_later,
        )
        self.btn_later.pack(side="left", padx=(0, 8))

        self.btn_start = ctk.CTkButton(
            btn_row,
            text="Démarrer",
            image=get_icon("download", 15, TEXT_WHITE),
            compound="left",
            width=140,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._handle_start,
            **make_3d_button_kwargs(active=True, corner_radius=10, height=40),
        )
        self.btn_start.pack(side="left", padx=(0, 8))

        self.btn_cancel = ctk.CTkButton(
            btn_row,
            text="Annuler",
            width=106,
            height=40,
            corner_radius=10,
            fg_color="#2B1418",
            hover_color=RED_HOVER,
            border_width=1,
            border_color="#4C1D24",
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._handle_cancel,
        )
        self.btn_cancel.pack(side="left")

        self.protocol("WM_DELETE_WINDOW", self._handle_cancel)

    def set_analyzing(self, active: bool) -> None:
        if not self.winfo_exists():
            return
        self._analyzing = bool(active)
        if active:
            self.menu_quality.configure(values=[ANALYZING_QUALITY_LABEL], state="disabled")
            self.var_quality.set(ANALYZING_QUALITY_LABEL)
            self.lbl_analysis_status.configure(text="Analyse du lien en cours…", text_color=CYAN)
        else:
            q_labels = [q["label"] for q in self._qualities] or ["Meilleure qualité (MP4)"]
            self.menu_quality.configure(values=q_labels, state="normal")
            if self.var_quality.get() == ANALYZING_QUALITY_LABEL:
                self.var_quality.set(q_labels[0])
            self.lbl_analysis_status.configure(text="")

    @staticmethod
    def _format_display_size(size: int, is_est: bool, is_reencode: bool = False) -> str:
        if is_reencode:
            if size > 0:
                return f"~ {format_bytes_fr(size)}\n(estimée)"
            return "Variable\n(estimée)"
        if size <= 0:
            return "Inconnue"
        txt = format_bytes_fr(size)
        return f"~ {txt}" if is_est else txt

    def apply_analysis(self, res: dict[str, Any]) -> None:
        if not self.winfo_exists():
            return
        self._analyzing = False
        if not res.get("ok"):
            q_labels = [q["label"] for q in self._qualities] or ["Meilleure qualité (MP4)"]
            self.menu_quality.configure(values=q_labels, state="normal")
            if self.var_quality.get() == ANALYZING_QUALITY_LABEL:
                self.var_quality.set(q_labels[0])
            err = str(res.get("error") or "Impossible d'analyser ce lien.")
            self.lbl_analysis_status.configure(text=err, text_color=ORANGE)
            return

        self._mode = str(res.get("mode") or self._mode)
        incoming_title = str(res.get("title") or "").strip()
        if incoming_title and (not _is_generic_title(incoming_title) or _is_generic_title(self._title)):
            self._title = incoming_title
        self._filesize = int(res.get("filesize") or 0)
        self._filesize_is_estimate = bool(res.get("filesize_is_estimate"))
        self._filesize_is_reencode = False
        if self._mode == "direct":
            self._direct_info = {
                "ok": True,
                "url": str(res.get("url") or self.entry_url.get().strip()),
                "filename": str(res.get("direct_filename") or self._title),
                "total_bytes": self._filesize,
                "supports_range": bool(res.get("supports_range")),
                "range_probed": bool(res.get("range_probed", True)),
                "content_type": "",
            }

        qualities = list(res.get("qualities") or self._qualities)
        if qualities:
            self._qualities = qualities
            self._quality_map = {q["label"]: q for q in qualities}
            labels = [q["label"] for q in qualities]
            self.menu_quality.configure(values=labels, state="normal")
            self.var_quality.set(labels[0])
            q0_size = int(qualities[0].get("estimated_size") or 0)
            self._filesize_is_reencode = bool(qualities[0].get("is_reencode"))
            if q0_size > 0:
                self._filesize = q0_size
                self._filesize_is_estimate = bool(qualities[0].get("is_estimated", True))
        else:
            q_labels = [q["label"] for q in self._qualities] or ["Meilleure qualité (MP4)"]
            self.menu_quality.configure(values=q_labels, state="normal")
            if self.var_quality.get() == ANALYZING_QUALITY_LABEL:
                self.var_quality.set(q_labels[0])

        dur_str = str(res.get("duration_str") or "—")
        uploader = str(res.get("uploader") or "")
        info_parts = [f"Durée : {dur_str}"]
        if uploader:
            info_parts.append(uploader)
        if self._mode == "direct":
            info_parts.append("Direct multi-connexions" if res.get("supports_range") else "Direct HTTP")
        self.lbl_analysis_status.configure(text="  •  ".join(info_parts), text_color=GREEN)

        self.lbl_filesize.configure(
            text=self._format_display_size(self._filesize, self._filesize_is_estimate, self._filesize_is_reencode)
        )

        if not self._user_edited_path:
            ext = self._qualities[0].get("ext", "mp4") if self._qualities else "mp4"
            fname = str(res.get("direct_filename") or _safe_filename_from_title(self._title, ext, url=self._url, page_url=self._page_url))
            if self._mode == "direct" and (str(ext).lower() == "mp4" or "fbcdn.net" in self._url.lower()) and not fname.lower().endswith(".mp4"):
                fname = f"{os.path.splitext(fname)[0] or 'video'}.mp4"
            cat = guess_category_for_file(fname, is_audio=bool(self._qualities and self._qualities[0].get("is_audio")))
            if cat in self._categories:
                self.var_category.set(cat)
                self.lbl_type_icon.configure(image=get_accent_icon(icon_for_category(cat), 34, glow=True))
            target_dir = self._resolve_dir_for_category(cat)
            self.entry_save_as.delete(0, tk.END)
            self.entry_save_as.insert(0, str(Path(target_dir) / fname))

    def _resolve_dir_for_category(self, category: str) -> str:
        saved = str(self._category_paths.get(category) or "").strip()
        if saved:
            return saved
        base = Path(self._default_dir) if self._default_dir else get_default_netdrop_downloads_dir()
        if base.name.lower() == "netdrop" or not self._default_dir:
            return str(base / category)
        return str(base)

    def _on_category_changed(self, cat: str) -> None:
        self.lbl_type_icon.configure(image=get_accent_icon(icon_for_category(cat), 34, glow=True))
        current_path = self.entry_save_as.get().strip()
        filename = Path(current_path).name if current_path else "telechargement.mp4"
        new_dir = self._resolve_dir_for_category(cat)
        self.entry_save_as.delete(0, tk.END)
        self.entry_save_as.insert(0, str(Path(new_dir) / filename))

    def _on_quality_changed(self, label: str) -> None:
        if label == ANALYZING_QUALITY_LABEL:
            return
        q = self._quality_map.get(label)
        if not q:
            return
        if "estimated_size" in q or "is_reencode" in q:
            q_size = int(q.get("estimated_size") or 0)
            self._filesize = q_size
            self._filesize_is_estimate = bool(q.get("is_estimated", q_size > 0))
            self._filesize_is_reencode = bool(q.get("is_reencode", False))
            self.lbl_filesize.configure(
                text=self._format_display_size(self._filesize, self._filesize_is_estimate, self._filesize_is_reencode)
            )
        is_audio = bool(q.get("is_audio"))
        ext = str(q.get("ext") or "mp4").lstrip(".")
        current_path = self.entry_save_as.get().strip()
        p = Path(current_path) if current_path else Path(self._default_dir) / "telechargement.mp4"
        new_name = f"{p.stem}.{ext}"
        if is_audio and "Musique" in self._categories:
            self.var_category.set("Musique")
            self.lbl_type_icon.configure(image=get_icon(icon_for_category("Musique"), 34, ACCENT))
            target_dir = self._category_paths.get("Musique") or str(p.parent)
        else:
            target_dir = str(p.parent)
        self.entry_save_as.delete(0, tk.END)
        self.entry_save_as.insert(0, str(Path(target_dir) / new_name))

    def _on_add_cat_clicked(self) -> None:
        dlg = ctk.CTkInputDialog(text="Nom de la nouvelle catégorie :", title="Ajouter une catégorie")
        name = (dlg.get_input() or "").strip()
        if not name:
            return
        if self._on_add_category is not None:
            self._categories = list(self._on_add_category(name))
        elif name not in self._categories:
            self._categories.append(name)
        self.menu_category.configure(values=self._categories)
        self.var_category.set(name)
        self.lbl_type_icon.configure(image=get_icon(icon_for_category(name), 34, ACCENT))

    def _browse_save_as(self) -> None:
        current_path = self.entry_save_as.get().strip()
        p = Path(current_path) if current_path else Path(self._default_dir) / "telechargement.mp4"
        chosen = filedialog.asksaveasfilename(
            parent=self,
            title="Enregistrer sous",
            initialdir=str(p.parent) if p.parent.exists() else self._default_dir,
            initialfile=p.name,
        )
        if chosen:
            self._user_edited_path = True
            self.entry_save_as.delete(0, tk.END)
            self.entry_save_as.insert(0, chosen)

    def _collect_payload(self) -> Optional[dict[str, Any]]:
        url = self.entry_url.get().strip()
        if not url or not url.lower().startswith(("http://", "https://")):
            messagebox.showwarning("URL invalide", "Saisissez une URL commençant par http:// ou https://.", parent=self)
            return None
        save_as_str = self.entry_save_as.get().strip()
        if not save_as_str:
            messagebox.showwarning("Chemin requis", "Indiquez un chemin d'enregistrement.", parent=self)
            return None
        save_path = Path(save_as_str)
        dest_dir = str(save_path.parent)
        custom_filename = save_path.name
        category = self.var_category.get()
        if self.var_remember_path.get() and self._on_remember_category_path is not None:
            self._category_paths[category] = dest_dir
            self._on_remember_category_path(category, dest_dir)
        chosen_label = self.var_quality.get()
        if chosen_label == ANALYZING_QUALITY_LABEL:
            quality = self._qualities[0] if self._qualities else {"id": "best", "format_spec": "best", "is_audio": False, "ext": "mp4"}
        else:
            quality = self._quality_map.get(chosen_label) or (self._qualities[0] if self._qualities else {"id": "best", "format_spec": "best", "is_audio": False, "ext": "mp4"})
        return {
            "url": url,
            "dest_dir": dest_dir,
            "custom_filename": custom_filename,
            "category": category,
            "description": self.entry_description.get().strip(),
            "quality": dict(quality),
            "title": self._title or custom_filename,
            "mode": self._mode,
            "direct_info": self._direct_info,
            "http_headers": dict(self._http_headers),
            "page_url": self._page_url,
            "total_bytes": self._filesize,
        }

    def _handle_start(self) -> None:
        payload = self._collect_payload()
        if payload is None:
            return
        total_b = int(payload.get("total_bytes") or 0)
        if total_b > 0:
            ok_space, _free_b, msg = check_disk_space(Path(payload["dest_dir"]), total_b)
            if not ok_space:
                messagebox.showwarning("Espace disque insuffisant", msg, parent=self)
                return
        cb = self._on_start
        self.destroy()
        if cb is not None:
            cb(payload)

    def _handle_later(self) -> None:
        payload = self._collect_payload()
        if payload is None:
            return
        cb = self._on_queue
        self.destroy()
        if cb is not None:
            cb(payload)

    def _handle_cancel(self) -> None:
        cb = self._on_cancel
        self.destroy()
        if cb is not None:
            cb()


class DownloadProgressDialog(ctk.CTkToplevel):
    """Fenêtre de progression temps réel style IDM à 3 onglets."""

    def __init__(
        self,
        master: Any,
        download_id: str,
        url: str,
        filename: str,
        peers: list[dict[str, Any]],
        on_pause: Callable[[str], None],
        on_resume: Callable[[str], None],
        on_cancel: Callable[[str], None],
        on_rate_limit: Callable[[str, int], None],
        on_open_file: Callable[[str], None],
        on_open_folder: Callable[[str], None],
        on_close: Callable[[str], None],
        on_refresh_link: Optional[Callable[[str], None]] = None,
        mode: str = "",
        on_upload_rate_limit: Optional[Callable[[str, int], None]] = None,
        on_stop_seeding_change: Optional[Callable[[str, bool], None]] = None,
        initial_stop_seeding: bool = True,
    ) -> None:
        super().__init__(master)
        self.download_id = download_id
        self.url = url
        self.filename = filename
        self.mode = str(mode or "")
        self.saved_path = ""
        self._is_paused = False
        self._is_finished = False
        self._details_visible = True
        self._last_ui_update = 0.0
        self._last_text_update = 0.0
        self._last_status = ""
        self._target_progress = 0.0
        self._display_progress = 0.0
        self._max_progress = 0.0
        self._max_percent = 0
        self._smooth_speed = 0.0
        self._speed_window: deque[tuple[float, float]] = deque(maxlen=40)
        self._last_nonzero_speed = 0.0
        self._last_nonzero_speed_at = 0.0
        self._last_downloaded_bytes = 0
        self._last_total_bytes = 0
        self._last_progress = 0.0
        self._anim_after_id: Optional[str] = None
        self._anim_active = False
        self._pulse_phase = 0.0
        self._close_scheduled = False

        self._on_pause = on_pause
        self._on_resume = on_resume
        self._on_cancel = on_cancel
        self._on_rate_limit = on_rate_limit
        self._on_open_file = on_open_file
        self._on_open_folder = on_open_folder
        self._on_close = on_close
        self._on_refresh_link = on_refresh_link
        self._on_upload_rate_limit = on_upload_rate_limit
        self._on_stop_seeding_change = on_stop_seeding_change
        self._initial_stop_seeding = bool(initial_stop_seeding)

        self.title(f"0% • {filename}")
        self.geometry("680x670")
        self.minsize(590, 360)
        self.configure(fg_color=BG_DARK)

        try:
            self.transient(None)  # type: ignore[arg-type]
            self.deiconify()
            self.attributes("-topmost", True)
            self.lift()
            self.focus_force()
            self.after(350, lambda: self.attributes("-topmost", False) if self.winfo_exists() else None)
            apply_windows11_dwm(self, border_hex=BORDER)
            fade_in_window(self, duration_ms=140)
        except Exception:
            pass

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)

        self.tabs = ctk.CTkTabview(
            self,
            fg_color=BG_DARK,
            segmented_button_fg_color=SURFACE,
            segmented_button_selected_color=ACCENT,
            segmented_button_selected_hover_color=ACCENT_HOVER,
            segmented_button_unselected_color=CARD_BG,
            segmented_button_unselected_hover_color=HOVER_BG,
            corner_radius=10,
        )
        self.tabs.grid(row=0, column=0, sticky="nsew", padx=12, pady=(8, 12))

        self.tab_status = self.tabs.add("Statut téléchargement")
        self.tab_limiter = self.tabs.add("Limiteur de vitesse")
        self.tab_complete = self.tabs.add("Options à l'achèvement")

        self._build_status_tab()
        self._build_limiter_tab()
        self._build_completion_tab(peers)

        self.protocol("WM_DELETE_WINDOW", self._handle_window_close)

    def _build_status_tab(self) -> None:
        self.tab_status.grid_columnconfigure(0, weight=1)
        self.tab_status.grid_rowconfigure(3, weight=1)

        info_card = ctk.CTkFrame(self.tab_status, fg_color=CARD_BG, corner_radius=10, border_width=1, border_color=BORDER)
        info_card.grid(row=0, column=0, sticky="ew", padx=4, pady=(4, 8))
        info_card.grid_columnconfigure(1, weight=1)

        short_url = (self.url[:76] + "…") if len(self.url) > 77 else self.url
        labels = [
            ("URL / Source :", "lbl_url", short_url, TEXT_SECONDARY),
            ("Statut :", "lbl_statut", "Démarrage…", CYAN),
            ("Taille totale :", "lbl_total", "Inconnue", TEXT_PRIMARY),
            ("Téléchargé :", "lbl_downloaded", "0 o (0%)", TEXT_PRIMARY),
            ("Vitesse :", "lbl_speed", "0,00 Mo/s", TEXT_PRIMARY),
            ("Temps restant :", "lbl_eta", "—", TEXT_PRIMARY),
            ("Fonction reprise :", "lbl_resume", "Oui", GREEN),
        ]
        for row_idx, (caption, attr, init_val, color) in enumerate(labels):
            ctk.CTkLabel(
                info_card,
                text=caption,
                font=ctk.CTkFont(size=11, weight="bold"),
                text_color=TEXT_SECONDARY,
                anchor="w",
                width=120,
            ).grid(row=row_idx, column=0, sticky="w", padx=(12, 6), pady=2)
            lbl = ctk.CTkLabel(
                info_card,
                text=init_val,
                font=ctk.CTkFont(size=11, weight="bold" if attr == "lbl_statut" else "normal"),
                text_color=color,
                anchor="w",
            )
            lbl.grid(row=row_idx, column=1, sticky="ew", padx=(0, 12), pady=2)
            setattr(self, attr, lbl)

        self._peers_caption = ctk.CTkLabel(
            info_card,
            text="Sources / Pairs :",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=TEXT_SECONDARY,
            anchor="w",
            width=120,
        )
        self.lbl_peers = ctk.CTkLabel(info_card, text="0 source • 0 pair", font=ctk.CTkFont(size=11), text_color=CYAN, anchor="w")
        self._diag_caption = ctk.CTkLabel(
            info_card,
            text="Réseau :",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=TEXT_SECONDARY,
            anchor="w",
            width=120,
        )
        self.lbl_diag = ctk.CTkLabel(info_card, text="—", font=ctk.CTkFont(size=11), text_color=TEXT_SECONDARY, anchor="w")
        if self.mode == "torrent":
            self._peers_caption.grid(row=7, column=0, sticky="w", padx=(12, 6), pady=2)
            self.lbl_peers.grid(row=7, column=1, sticky="ew", padx=(0, 12), pady=2)
            self._diag_caption.grid(row=8, column=0, sticky="w", padx=(12, 6), pady=(2, 4))
            self.lbl_diag.grid(row=8, column=1, sticky="ew", padx=(0, 12), pady=(2, 4))

        # Grande barre de progression verte
        self.main_progress = ctk.CTkProgressBar(
            self.tab_status,
            height=14,
            corner_radius=7,
            fg_color=INPUT_BG,
            progress_color=ACCENT,
        )
        self.main_progress.set(0.0)
        self.main_progress.grid(row=1, column=0, sticky="ew", padx=4, pady=(0, 8))

        # 3 boutons : Cacher détails | Pause/Reprendre | Annuler
        ctrl_row = ctk.CTkFrame(self.tab_status, fg_color="transparent")
        ctrl_row.grid(row=2, column=0, sticky="ew", padx=4, pady=(0, 8))
        ctrl_row.grid_columnconfigure(1, weight=1)

        self.btn_toggle_details = ctk.CTkButton(
            ctrl_row,
            text="<< Cacher les détails",
            width=165,
            height=32,
            fg_color=CARD_ALT,
            hover_color="#25344f",
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._toggle_details,
        )
        self.btn_toggle_details.grid(row=0, column=0, sticky="w")

        self.right_btns = ctk.CTkFrame(ctrl_row, fg_color="transparent")
        self.right_btns.grid(row=0, column=2, sticky="e")

        self.btn_refresh_link = ctk.CTkButton(
            self.right_btns,
            text="Rafraîchir le lien",
            width=128,
            height=32,
            corner_radius=10,
            fg_color="#78350F",
            hover_color="#92400E",
            border_width=1,
            border_color=ORANGE,
            text_color="#FDE68A",
            font=ctk.CTkFont(size=11, weight="bold"),
            command=lambda: self._on_refresh_link(self.download_id) if self._on_refresh_link else None,
        )

        self.btn_pause = ctk.CTkButton(
            self.right_btns,
            text="Pause",
            width=110,
            height=32,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._toggle_pause,
        )
        self.btn_pause.pack(side="left", padx=(0, 6))

        self.btn_cancel = ctk.CTkButton(
            self.right_btns,
            text="Annuler",
            width=96,
            height=34,
            corner_radius=10,
            fg_color="#2B1418",
            hover_color=RED_HOVER,
            border_width=1,
            border_color="#4C1D24",
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=lambda: self._on_cancel(self.download_id),
        )
        self.btn_cancel.pack(side="left")

        self.btn_open_done = ctk.CTkButton(
            self.right_btns,
            text="Ouvrir",
            width=88,
            height=34,
            corner_radius=10,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color=TEXT_WHITE,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=lambda: self._on_open_file(self.saved_path),
        )
        self.btn_folder_done = ctk.CTkButton(
            self.right_btns,
            text="Ouvrir le dossier",
            width=128,
            height=34,
            corner_radius=10,
            fg_color=CARD_ALT,
            hover_color=HOVER_BG,
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=lambda: self._on_open_folder(self.saved_path),
        )
        self.btn_close_done = ctk.CTkButton(
            self.right_btns,
            text="Fermer",
            width=84,
            height=34,
            corner_radius=10,
            fg_color=CARD_ALT,
            hover_color=HOVER_BG,
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._handle_window_close,
        )

        # Panneau détails (Canvas segmenté + tableau N. | Téléchargé | Info)
        self.details_frame = ctk.CTkFrame(self.tab_status, fg_color=CARD_BG, corner_radius=10, border_width=1, border_color=BORDER)
        self.details_frame.grid(row=3, column=0, sticky="nsew", padx=4, pady=(0, 4))
        self.details_frame.grid_columnconfigure(0, weight=1)
        self.details_frame.grid_rowconfigure(1, weight=1)

        self.seg_canvas = tk.Canvas(
            self.details_frame,
            height=26,
            bg="#0f172a",
            highlightthickness=1,
            highlightbackground=BORDER,
        )
        self.seg_canvas.grid(row=0, column=0, sticky="ew", padx=10, pady=(10, 6))
        self.seg_canvas.bind("<Configure>", lambda _e: self._draw_segments(getattr(self, "_last_bar_segments", getattr(self, "_last_segments", []))))

        table_wrap = ctk.CTkFrame(self.details_frame, fg_color=INPUT_BG, corner_radius=8, border_width=1, border_color=BORDER)
        table_wrap.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 10))
        table_wrap.grid_columnconfigure(0, weight=1)
        table_wrap.grid_rowconfigure(1, weight=1)

        hdr = ctk.CTkFrame(table_wrap, fg_color=SURFACE, corner_radius=0, height=24)
        hdr.grid(row=0, column=0, sticky="ew")
        hdr.grid_columnconfigure(2, weight=1)
        ctk.CTkLabel(hdr, text="N.", width=42, font=ctk.CTkFont(size=11, weight="bold"), text_color=TEXT_SECONDARY).grid(row=0, column=0, padx=6, pady=2)
        ctk.CTkLabel(hdr, text="Téléchargé", width=110, font=ctk.CTkFont(size=11, weight="bold"), text_color=TEXT_SECONDARY, anchor="w").grid(row=0, column=1, padx=6, pady=2)
        ctk.CTkLabel(hdr, text="Info", font=ctk.CTkFont(size=11, weight="bold"), text_color=TEXT_SECONDARY, anchor="w").grid(row=0, column=2, sticky="w", padx=6, pady=2)

        self.seg_rows_scroll = style_scrollable_frame(ctk.CTkScrollableFrame(table_wrap, fg_color=INPUT_BG, height=215))
        self.seg_rows_scroll.grid(row=1, column=0, sticky="nsew")
        self.seg_rows_scroll.grid_columnconfigure(2, weight=1)
        self._seg_row_widgets: dict[int, tuple[ctk.CTkLabel, ctk.CTkLabel, ctk.CTkLabel]] = {}
        self._last_segments: list[dict[str, Any]] = []

    def _build_limiter_tab(self) -> None:
        card = ctk.CTkFrame(self.tab_limiter, fg_color=CARD_BG, corner_radius=10, border_width=1, border_color=BORDER)
        card.pack(fill="x", padx=8, pady=12)

        self.var_limit_enabled = tk.BooleanVar(value=False)
        ctk.CTkCheckBox(
            card,
            text="Utiliser le limiteur de vitesse",
            variable=self.var_limit_enabled,
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=TEXT_PRIMARY,
            fg_color=ACCENT,
            command=self._apply_rate_limit,
        ).pack(anchor="w", padx=16, pady=(16, 10))

        row = ctk.CTkFrame(card, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=(0, 14))

        ctk.CTkLabel(row, text="Vitesse maximale :", font=ctk.CTkFont(size=12), text_color=TEXT_SECONDARY).pack(side="left", padx=(0, 8))
        self.entry_limit_val = ctk.CTkEntry(row, width=100, height=34, corner_radius=10, fg_color=INPUT_BG, border_color=BORDER)
        self.entry_limit_val.insert(0, "500")
        self.entry_limit_val.pack(side="left", padx=(0, 6))

        self.var_limit_unit = tk.StringVar(value="Ko/s")
        ctk.CTkOptionMenu(
            row,
            values=["Ko/s", "Mo/s"],
            variable=self.var_limit_unit,
            width=84,
            height=32,
            fg_color=CARD_ALT,
            button_color=ACCENT,
            command=lambda _v: self._apply_rate_limit(),
        ).pack(side="left", padx=(0, 10))

        ctk.CTkButton(
            row,
            text="Appliquer",
            width=96,
            height=32,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._apply_rate_limit,
        ).pack(side="left")

        self.lbl_limit_status = ctk.CTkLabel(card, text="Limiteur désactivé (vitesse maximale).", font=ctk.CTkFont(size=11), text_color=TEXT_SECONDARY)
        self.lbl_limit_status.pack(anchor="w", padx=16, pady=(0, 16))

        # Section upload (visible et active pour les torrents)
        self.ul_limit_card = ctk.CTkFrame(self.tab_limiter, fg_color=CARD_BG, corner_radius=10, border_width=1, border_color=BORDER)
        self.var_ul_limit_enabled = tk.BooleanVar(value=True)
        ctk.CTkCheckBox(
            self.ul_limit_card,
            text="Limiter la vitesse d'envoi (upload)",
            variable=self.var_ul_limit_enabled,
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=TEXT_PRIMARY,
            fg_color=ACCENT,
            command=self._apply_upload_limit,
        ).pack(anchor="w", padx=16, pady=(16, 10))
        ul_row = ctk.CTkFrame(self.ul_limit_card, fg_color="transparent")
        ul_row.pack(fill="x", padx=16, pady=(0, 14))
        ctk.CTkLabel(ul_row, text="Envoi maximal :", font=ctk.CTkFont(size=12), text_color=TEXT_SECONDARY).pack(side="left", padx=(0, 8))
        self.entry_ul_limit_val = ctk.CTkEntry(ul_row, width=100, height=34, corner_radius=10, fg_color=INPUT_BG, border_color=BORDER)
        self.entry_ul_limit_val.insert(0, "300")
        self.entry_ul_limit_val.pack(side="left", padx=(0, 6))
        self.var_ul_limit_unit = tk.StringVar(value="Ko/s")
        ctk.CTkOptionMenu(
            ul_row,
            values=["Ko/s", "Mo/s"],
            variable=self.var_ul_limit_unit,
            width=84,
            height=32,
            fg_color=CARD_ALT,
            button_color=ACCENT,
            command=lambda _v: self._apply_upload_limit(),
        ).pack(side="left", padx=(0, 10))
        ctk.CTkButton(
            ul_row,
            text="Appliquer",
            width=96,
            height=32,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._apply_upload_limit,
        ).pack(side="left")
        self.lbl_ul_limit_status = ctk.CTkLabel(
            self.ul_limit_card,
            text="Envoi plafonné à 300 Ko/s (recommandé pour préserver la vitesse de téléchargement).",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_SECONDARY,
        )
        self.lbl_ul_limit_status.pack(anchor="w", padx=16, pady=(0, 16))
        if self.mode == "torrent":
            self.ul_limit_card.pack(fill="x", padx=8, pady=(0, 12))

    def _build_completion_tab(self, peers: list[dict[str, Any]]) -> None:
        card = ctk.CTkFrame(self.tab_complete, fg_color=CARD_BG, corner_radius=10, border_width=1, border_color=BORDER)
        card.pack(fill="x", padx=8, pady=12)

        self.var_open_file = tk.BooleanVar(value=False)
        self.var_open_folder = tk.BooleanVar(value=False)
        self.var_send_peer = tk.BooleanVar(value=False)
        self.var_notify_done = tk.BooleanVar(value=True)
        self.var_close_window = tk.BooleanVar(value=False)
        self.var_stop_seeding = tk.BooleanVar(value=self._initial_stop_seeding)
        self.var_shutdown_pc = tk.BooleanVar(value=False)

        ctk.CTkCheckBox(card, text="Fermer cette fenêtre à la fin", variable=self.var_close_window, fg_color=ACCENT).pack(anchor="w", padx=16, pady=(16, 8))
        ctk.CTkCheckBox(card, text="Ouvrir le fichier à la fin", variable=self.var_open_file, fg_color=ACCENT).pack(anchor="w", padx=16, pady=8)
        ctk.CTkCheckBox(card, text="Ouvrir le dossier à la fin", variable=self.var_open_folder, fg_color=ACCENT).pack(anchor="w", padx=16, pady=8)
        self.chk_stop_seeding = ctk.CTkCheckBox(
            card,
            text="Arrêter le partage une fois terminé",
            variable=self.var_stop_seeding,
            fg_color=ACCENT,
            command=lambda: self._on_stop_seeding_change(self.download_id, bool(self.var_stop_seeding.get())) if self._on_stop_seeding_change else None,
        )
        if self.mode == "torrent":
            self.chk_stop_seeding.pack(anchor="w", padx=16, pady=8)

        peer_row = ctk.CTkFrame(card, fg_color="transparent")
        peer_row.pack(fill="x", padx=16, pady=8)
        ctk.CTkCheckBox(
            peer_row,
            text="Envoyer automatiquement vers :",
            variable=self.var_send_peer,
            fg_color=ACCENT,
        ).pack(side="left", padx=(0, 10))

        self._peer_label_map: dict[str, str] = {}
        peer_labels: list[str] = []
        for p in peers:
            pid = str(p.get("id") or "")
            pname = str(p.get("name") or pid)
            if pid:
                lbl = f"{pname} ({pid})"
                peer_labels.append(lbl)
                self._peer_label_map[lbl] = pid
        if not peer_labels:
            peer_labels = ["Aucun appareil appairé"]

        self.var_target_peer = tk.StringVar(value=peer_labels[0])
        ctk.CTkOptionMenu(
            peer_row,
            values=peer_labels,
            variable=self.var_target_peer,
            width=220,
            height=30,
            fg_color=CARD_ALT,
            button_color=ACCENT,
        ).pack(side="left")

        ctk.CTkCheckBox(card, text="Afficher la notification de fin", variable=self.var_notify_done, fg_color=ACCENT).pack(anchor="w", padx=16, pady=8)
        ctk.CTkCheckBox(card, text="Éteindre le PC à la fin", variable=self.var_shutdown_pc, fg_color=ACCENT).pack(anchor="w", padx=16, pady=(8, 16))

    def get_completion_options(self) -> dict[str, Any]:
        target_id = self._peer_label_map.get(self.var_target_peer.get(), "")
        return {
            "open_file": bool(self.var_open_file.get()),
            "open_folder": bool(self.var_open_folder.get()),
            "send_to_peer": bool(self.var_send_peer.get()) and bool(target_id),
            "target_peer_id": target_id,
            "notify": bool(self.var_notify_done.get()),
            "close_window": bool(self.var_close_window.get()),
            "stop_seeding": bool(self.var_stop_seeding.get()),
            "shutdown_pc": bool(self.var_shutdown_pc.get()),
        }

    def _apply_upload_limit(self) -> None:
        if self._on_upload_rate_limit is None:
            return
        if not self.var_ul_limit_enabled.get():
            self._on_upload_rate_limit(self.download_id, 0)
            self.lbl_ul_limit_status.configure(text="Limite d'envoi désactivée.", text_color=TEXT_SECONDARY)
            return
        raw = self.entry_ul_limit_val.get().strip().replace(",", ".")
        try:
            val = float(raw)
            if val <= 0:
                raise ValueError
        except ValueError:
            self.lbl_ul_limit_status.configure(text="Veuillez entrer un nombre positif.", text_color=ORANGE)
            return
        unit = self.var_ul_limit_unit.get()
        bps = int(val * (1024 * 1024 if unit == "Mo/s" else 1024))
        self._on_upload_rate_limit(self.download_id, bps)
        self.lbl_ul_limit_status.configure(text=f"Envoi limité à : {val:g} {unit}", text_color=GREEN)

    def _apply_rate_limit(self) -> None:
        if not self.var_limit_enabled.get():
            self._on_rate_limit(self.download_id, 0)
            self.lbl_limit_status.configure(text="Limiteur désactivé (vitesse maximale).", text_color=TEXT_SECONDARY)
            return
        raw = self.entry_limit_val.get().strip().replace(",", ".")
        try:
            val = float(raw)
            if val <= 0:
                raise ValueError
        except ValueError:
            self.lbl_limit_status.configure(text="Veuillez entrer un nombre positif.", text_color=ORANGE)
            return
        unit = self.var_limit_unit.get()
        bps = int(val * (1024 * 1024 if unit == "Mo/s" else 1024))
        self._on_rate_limit(self.download_id, bps)
        self.lbl_limit_status.configure(text=f"Limite appliquée : {val:g} {unit}", text_color=GREEN)

    def _toggle_details(self) -> None:
        self._details_visible = not self._details_visible
        if self._details_visible:
            self.details_frame.grid(row=3, column=0, sticky="nsew", padx=4, pady=(0, 4))
            self.btn_toggle_details.configure(text="<< Cacher les détails")
            self.geometry("680x670")
        else:
            self.details_frame.grid_forget()
            self.btn_toggle_details.configure(text="Afficher les détails >>")
            self.geometry("680x315")

    def _toggle_pause(self) -> None:
        if self._is_finished:
            return
        if self._is_paused:
            self._is_paused = False
            self.btn_pause.configure(text="Pause")
            self._on_resume(self.download_id)
        else:
            self._is_paused = True
            self.btn_pause.configure(text="Reprendre")
            self._on_pause(self.download_id)

    def _draw_segments(self, segments: list[dict[str, Any]]) -> None:
        if not self.winfo_exists():
            return
        c = self.seg_canvas
        c.delete("all")
        w = max(20, c.winfo_width())
        h = max(16, c.winfo_height())
        if not segments:
            return
        has_fraction = all("fraction" in s for s in segments)
        if has_fraction:
            count = len(segments)
            slot_w = w / float(count)
            for idx, seg in enumerate(segments):
                x0 = idx * slot_w
                x1 = (idx + 1) * slot_w
                frac = max(0.0, min(1.0, float(seg.get("fraction") or 0.0)))
                if frac > 0.0:
                    fill_x = x0 + (x1 - x0) * frac
                    color = GREEN if frac >= 0.99 else ACCENT
                    c.create_rectangle(x0, 0, fill_x, h, fill=color, outline="")
                if idx > 0:
                    c.create_line(x0, 0, x0, h, fill="#1E293B", width=1)
            return
        has_bounds = all("start" in s and "end" in s for s in segments)
        if has_bounds:
            total_span = max(int(s.get("end") or 0) for s in segments) + 1
            if total_span > 0:
                ordered = sorted(segments, key=lambda s: int(s.get("start") or 0))
                for seg in ordered:
                    s_start = max(0, int(seg.get("start") or 0))
                    s_end = max(s_start, int(seg.get("end") or 0))
                    s_len = s_end - s_start + 1
                    done = max(0, min(s_len, int(seg.get("downloaded") or 0)))
                    x0 = (s_start / float(total_span)) * w
                    fill_x = ((s_start + done) / float(total_span)) * w
                    if fill_x > x0:
                        c.create_rectangle(x0, 0, fill_x, h, fill=ACCENT, outline="")
                    if s_start > 0:
                        c.create_line(x0, 0, x0, h, fill=RED, width=2)
                return
        count = len(segments)
        slot_w = w / float(count)
        for idx, seg in enumerate(segments):
            x0 = idx * slot_w
            x1 = (idx + 1) * slot_w
            total = int(seg.get("total") or 0)
            done = int(seg.get("downloaded") or 0)
            frac = min(1.0, done / total) if total > 0 else 0.0
            fill_x = x0 + (x1 - x0) * frac
            if fill_x > x0:
                c.create_rectangle(x0, 0, fill_x, h, fill=ACCENT, outline="")
            if idx > 0:
                c.create_line(x0, 0, x0, h, fill=RED, width=2)

    def _update_segment_rows(self, segments: list[dict[str, Any]], info_color: str = CYAN) -> None:
        desired_count = len(segments)
        for stale_idx in list(self._seg_row_widgets.keys()):
            if stale_idx > desired_count:
                for w in self._seg_row_widgets.pop(stale_idx):
                    try:
                        w.destroy()
                    except Exception:
                        pass
        for idx, seg in enumerate(segments, start=1):
            done_txt = format_bytes_fr(int(seg.get("downloaded") or 0))
            info_txt = str(seg.get("status") or "Réception des données…")
            if idx not in self._seg_row_widgets:
                l_num = ctk.CTkLabel(self.seg_rows_scroll, text=str(idx), width=42, height=22, font=ctk.CTkFont(size=11), text_color=TEXT_SECONDARY)
                l_done = ctk.CTkLabel(self.seg_rows_scroll, text=done_txt, width=110, height=22, font=ctk.CTkFont(size=11), text_color=TEXT_PRIMARY, anchor="w")
                l_info = ctk.CTkLabel(self.seg_rows_scroll, text=info_txt, height=22, font=ctk.CTkFont(size=11), text_color=info_color, anchor="w")
                l_num.grid(row=idx - 1, column=0, padx=6, pady=1)
                l_done.grid(row=idx - 1, column=1, padx=6, pady=1, sticky="w")
                l_info.grid(row=idx - 1, column=2, padx=6, pady=1, sticky="w")
                self._seg_row_widgets[idx] = (l_num, l_done, l_info)
            else:
                _, l_done, l_info = self._seg_row_widgets[idx]
                l_done.configure(text=done_txt)
                l_info.configure(text=info_txt, text_color=info_color)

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
            self.main_progress.set(val)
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
            self.main_progress.set(self._display_progress)
        self._anim_after_id = self.after(33, self._animate_progress)

    def destroy(self) -> None:
        self._stop_progress_anim()
        super().destroy()

    def update_state(self, event: dict[str, Any]) -> None:
        if not self.winfo_exists():
            return
        import time
        status = str(event.get("status") or "")
        now = time.monotonic()
        if status == "downloading" and self._last_status == "downloading" and (now - self._last_ui_update) < 0.05:
            return
        self._last_ui_update = now
        self._last_status = status

        title = str(event.get("title") or "")
        if title:
            self.filename = title

        # Source de vérité unique partagée entre le résumé du haut, la barre et le tableau du bas
        ev_mode = str(event.get("mode") or self.mode or "")
        is_torrent = (ev_mode == "torrent")
        if ev_mode == "torrent" and self.mode != "torrent":
            self.mode = "torrent"
            try:
                self._peers_caption.grid(row=7, column=0, sticky="w", padx=(12, 6), pady=2)
                self.lbl_peers.grid(row=7, column=1, sticky="ew", padx=(0, 12), pady=2)
                self._diag_caption.grid(row=8, column=0, sticky="w", padx=(12, 6), pady=(2, 4))
                self.lbl_diag.grid(row=8, column=1, sticky="ew", padx=(0, 12), pady=(2, 4))
                self.ul_limit_card.pack(fill="x", padx=8, pady=(0, 12))
                self.chk_stop_seeding.pack(anchor="w", padx=16, pady=8)
            except Exception:
                pass

        segments = list(event.get("segments") or [])
        bar_segments = list(event.get("bar_segments") or [])
        seg_sum = (sum(int(s.get("downloaded") or 0) for s in segments) if (segments and not is_torrent) else 0)

        raw_downloaded = int(event.get("downloaded_bytes") or 0)
        raw_total = int(event.get("total_bytes") or 0)
        raw_progress = max(0.0, min(1.0, float(event.get("progress") or 0.0)))

        if status == "queued" or (status == "starting" and self._last_status == "cancelled" and raw_downloaded == 0):
            self._max_progress = 0.0
            self._max_percent = 0
            self._display_progress = 0.0
            self._speed_window.clear()
            self._last_nonzero_speed = 0.0
            self._last_nonzero_speed_at = 0.0
            self._last_text_update = 0.0

        if is_torrent:
            # Vérité absolue pour les torrents : strictement (downloaded_bytes / total_bytes)
            downloaded = raw_downloaded
            total = raw_total
            if status == "completed" and total > 0:
                progress = 1.0
            elif total > 0:
                progress = max(0.0, min(1.0, max(0, min(downloaded, total)) / float(total)))
            else:
                progress = 0.0
            self._max_progress = progress
        elif status in ("error", "cancelled", "paused", "link_expired"):
            downloaded = raw_downloaded or seg_sum or self._last_downloaded_bytes
            total = raw_total or self._last_total_bytes
            progress = max(self._max_progress, raw_progress or self._last_progress)
            if status != "completed":
                progress = min(0.99, progress)
        else:
            downloaded = max(raw_downloaded, seg_sum, self._last_downloaded_bytes)
            # Ne JAMAIS substituer seg_tot à raw_total when raw_total == 0 (cause le faux 100 % au démarrage)
            total = raw_total
            # Réinitialiser max_progress si la taille totale réelle apparaît ou bondit fortement au démarrage
            if status == "downloading" and total > 0:
                if (self._last_total_bytes == 0 and self._max_progress > 0.5) or (
                    self._last_total_bytes > 0 and total > self._last_total_bytes * 1.5
                ):
                    self._max_progress = 0.0
                    self._max_percent = 0
                    self._display_progress = 0.0
                    self._last_text_update = 0.0
            if status == "completed":
                progress = 1.0
                self._max_progress = 1.0
            elif status in ("downloading", "merging", "converting"):
                if ev_mode == "hls" and raw_progress > 0.0:
                    eff_prog = min(0.99, raw_progress)
                elif total > 0:
                    eff_prog = min(0.99, max(raw_progress, min(0.99, downloaded / total)))
                else:
                    eff_prog = min(0.99, raw_progress)
                progress = min(0.99, max(self._max_progress, eff_prog))
                self._max_progress = progress
            else:
                progress = min(0.99, raw_progress)

        self._last_downloaded_bytes = downloaded
        if total > 0:
            self._last_total_bytes = total
        self._last_progress = progress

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
                pct = min(99, max(self._max_percent, raw_pct))
            pct_str = f"{pct}%"

        raw_speed = float(event.get("speed_mbps") or 0.0)
        if raw_speed > 0.0:
            self._speed_window.append((now, raw_speed))
            cutoff = now - 2.5
            while len(self._speed_window) > 2 and self._speed_window[0][0] < cutoff:
                self._speed_window.popleft()
            win_avg = sum(v for _, v in self._speed_window) / len(self._speed_window)
            self._smooth_speed = win_avg if self._smooth_speed <= 0 else (0.35 * win_avg + 0.65 * self._smooth_speed)
            self._last_nonzero_speed = self._smooth_speed
            self._last_nonzero_speed_at = now
            speed = self._smooth_speed
        elif status == "downloading" and self._last_nonzero_speed > 0.0 and (now - self._last_nonzero_speed_at) < 1.5:
            # Maintenir la vitesse affichée lors d'une micro-pause < 1,5 s entre segments
            speed = self._last_nonzero_speed
        else:
            speed = self._smooth_speed if status == "downloading" else raw_speed

        eta = event.get("eta_seconds")
        can_resume = bool(event.get("can_resume", True))
        saved = str(event.get("saved_path") or "")
        if saved:
            self.saved_path = saved

        self._target_progress = progress
        if status == "error":
            self.title(f"Erreur • {self.filename}")
        elif status == "cancelled":
            self.title(f"Annulé • {self.filename}")
        else:
            self.title(f"{pct_str} • {self.filename}")

        self.lbl_total.configure(text=format_bytes_fr(total) if total > 0 else "Inconnue")
        if total > 0:
            self.lbl_downloaded.configure(text=f"{format_bytes_fr(downloaded)} ({pct_str})")
        elif downloaded > 0:
            self.lbl_downloaded.configure(text=f"{format_bytes_fr(downloaded)} (0%)")
        else:
            self.lbl_downloaded.configure(text="0 o (0%)")
        if is_torrent:
            seeds = int(event.get("num_seeds") or 0)
            peers_n = int(event.get("num_peers") or 0)
            max_pk = float(event.get("max_peer_kbps") or 0.0)
            ul_k = float(event.get("upload_kbps") or 0.0)
            l_port = int(event.get("listen_port") or 0)
            dht_on = bool(event.get("dht_active", False))
            enc_st = str(event.get("encryption_status") or "Actif")
            ws_cnt = int(event.get("webseeds_count") or 0)
            max_txt = f" • Max pair : {max_pk:.0f} Ko/s" if max_pk > 0 else ""
            self.lbl_peers.configure(text=f"{seeds} sources • {peers_n} pairs{max_txt}")
            ws_txt = f" • WebSeeds : {ws_cnt}" if ws_cnt > 0 else ""
            self.lbl_diag.configure(
                text=f"Port {l_port or 'auto'} • DHT {'actif' if dht_on else 'inactif'} • Chiffrement {enc_st} • ↑ {ul_k:.0f} Ko/s{ws_txt}"
            )
        # Rafraîchir les libellés vitesse / ETA toutes les 500 ms pendant le téléchargement
        if status != "downloading" or self._last_text_update == 0.0 or (now - self._last_text_update) >= 0.5:
            self._last_text_update = now
            self.lbl_speed.configure(text=f"{speed:.2f} Mo/s".replace(".", ","))
            self.lbl_eta.configure(text=format_eta_fr(eta))
        self.lbl_resume.configure(text="Oui" if can_resume else "Non", text_color=GREEN if can_resume else ORANGE)

        seg_info_color = CYAN
        if status == "error":
            err_msg = str(event.get("error") or "Erreur de téléchargement.")
            low_err = err_msg.lower()
            if "403" in low_err:
                short_err = "Erreur : HTTP 403"
            elif "drm" in low_err:
                short_err = "Erreur : Vidéo protégée par DRM"
            else:
                short_err = f"Erreur : {err_msg[:60]}"
            seg_info_color = RED
            base_segs = segments or self._last_segments or [{"id": 1, "downloaded": downloaded, "total": max(1, total or downloaded)}]
            segments = [
                {
                    "id": s.get("id", idx + 1),
                    "downloaded": max(int(s.get("downloaded") or 0), downloaded if len(base_segs) == 1 else 0),
                    "total": int(s.get("total") or max(1, total or downloaded)),
                    "status": short_err,
                }
                for idx, s in enumerate(base_segs)
            ]
        elif not segments and status in ("starting", "downloading", "merging", "converting", "completed"):
            if status == "starting":
                seg_st = "Connexion…"
            elif status == "converting":
                seg_st = "Conversion audio/vidéo…"
            elif status == "merging":
                seg_st = "Fusion audio/vidéo…"
            elif status == "completed":
                seg_st = "Terminé"
            else:
                seg_st = "Réception des données…"
            segments = [{
                "id": 1,
                "downloaded": downloaded if status != "completed" else max(downloaded, total),
                "total": max(1, total or downloaded),
                "status": seg_st,
            }]
        if bar_segments:
            self._last_bar_segments = bar_segments
            self._draw_segments(bar_segments)
        elif segments:
            self._last_bar_segments = segments
            self._draw_segments(segments)
        if segments:
            self._last_segments = segments
            self._update_segment_rows(segments, info_color=seg_info_color)

        if status == "starting":
            self._smooth_speed = 0.0
            self.main_progress.configure(progress_color=GREEN)
            self.lbl_statut.configure(
                text=str(event.get("status_detail") or "Recherche de sources…" if is_torrent else "Connexion…"),
                text_color=ORANGE,
            )
            self._start_progress_anim()
        elif status == "downloading":
            self._is_paused = False
            self.btn_refresh_link.pack_forget()
            self.btn_pause.configure(text="Pause")
            self.main_progress.configure(progress_color=GREEN)
            self.lbl_statut.configure(
                text=str(event.get("status_detail") or "Réception des données…"),
                text_color=CYAN,
            )
            self._start_progress_anim()
        elif status == "merging":
            self.btn_refresh_link.pack_forget()
            self.lbl_statut.configure(text="Fusion audio/vidéo…", text_color=ORANGE)
            self._start_progress_anim()
        elif status == "converting":
            self.btn_refresh_link.pack_forget()
            self.lbl_statut.configure(text="Conversion audio/vidéo…", text_color=ORANGE)
            self._start_progress_anim()
        elif status == "paused":
            self._stop_progress_anim()
            self._is_paused = True
            self.btn_pause.configure(text="Reprendre")
            self.lbl_statut.configure(text="En pause", text_color=ORANGE)
            if self._on_refresh_link is not None:
                self.btn_refresh_link.pack(side="left", padx=(0, 6), before=self.btn_pause)
        elif status == "link_expired":
            self._stop_progress_anim()
            self._is_paused = True
            self._is_finished = False
            self.btn_pause.configure(text="Reprendre")
            self.main_progress.configure(progress_color=ORANGE)
            self.lbl_statut.configure(text="Lien expiré — cliquez sur Rafraîchir le lien", text_color=ORANGE)
            self.lbl_speed.configure(text="0,00 Mo/s")
            self.lbl_eta.configure(text="—")
            if self._on_refresh_link is not None:
                self.btn_refresh_link.pack(side="left", padx=(0, 6), before=self.btn_pause)
        elif status == "completed":
            self._stop_progress_anim()
            self._target_progress = 1.0
            self._display_progress = 1.0
            self._is_finished = True
            self.btn_refresh_link.pack_forget()
            self.title(f"100% • {self.filename}")
            self.main_progress.configure(progress_color=GREEN)
            self.main_progress.set(1.0)
            self.lbl_statut.configure(text="Terminé ✓", text_color=GREEN)
            self.btn_pause.pack_forget()
            self.btn_cancel.pack_forget()
            if self.saved_path:
                self.btn_open_done.pack(side="left", padx=(0, 6))
                self.btn_folder_done.pack(side="left", padx=(0, 6))
            self.btn_close_done.pack(side="left")
            if bool(self.var_close_window.get()) and not self._close_scheduled:
                self._close_scheduled = True
                self.after(600, self._handle_window_close)
        elif status == "cancelled":
            self._stop_progress_anim()
            self._is_finished = True
            self.btn_refresh_link.pack_forget()
            self.main_progress.configure(progress_color=GRAY)
            self.lbl_status_cancelled = True
            self.lbl_statut.configure(text="Annulé", text_color=GRAY)
            self.lbl_speed.configure(text="0,00 Mo/s")
            self.lbl_eta.configure(text="—")
            self.btn_pause.pack_forget()
            self.btn_cancel.pack_forget()
            self.btn_close_done.pack(side="left")
        elif status == "error":
            self._stop_progress_anim()
            self._is_finished = True
            self.main_progress.configure(progress_color=RED)
            self.main_progress.set(max(0.0, min(1.0, self._display_progress or progress)))
            self.lbl_speed.configure(text="0,00 Mo/s")
            self.lbl_eta.configure(text="—")
            err = str(event.get("error") or "Erreur de téléchargement.")
            self.lbl_statut.configure(text=err, text_color=RED)
            self.btn_pause.pack_forget()
            self.btn_cancel.pack_forget()
            self.btn_close_done.pack(side="left")

    def _handle_window_close(self) -> None:
        cb = self._on_close
        self.destroy()
        if cb is not None:
            cb(self.download_id)
