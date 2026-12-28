"""NetDrop — Fenêtre moderne d'abonnement en colonnes verticales comparatives (PC/Mac)."""

from __future__ import annotations

import datetime as dt
import threading
import tkinter as tk
import webbrowser
from tkinter import messagebox
from typing import Any, Callable, Optional

import customtkinter as ctk

from license_manager import (
    DEFAULT_OFFERS,
    LicenseManager,
    format_eur_approx,
    format_license_key_input,
)
from ui_icons import (
    ACCENT,
    ACCENT_HOVER,
    BG_DARK,
    BORDER,
    BORDER_HOVER,
    CARD_ALT,
    CARD_BG,
    CYAN,
    FONT_FAMILY,
    GREEN,
    HOVER_BG,
    INPUT_BG,
    MONO_FAMILY,
    ORANGE,
    ORANGE_SUBTLE,
    RED,
    RED_SUBTLE,
    TEXT_MUTED,
    TEXT_PRIMARY,
    TEXT_SECONDARY,
    TEXT_WHITE,
    style_scrollable_frame,
)


def _format_price_fcfa(price: int, currency: str = "FCFA") -> str:
    return f"{int(price or 0):,}".replace(",", " ") + f" {currency}"


def _format_expiry_fr(expires_at: Optional[str], is_lifetime: bool) -> str:
    if is_lifetime or not expires_at:
        return "À vie — n'expire jamais"
    raw = str(expires_at).strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(raw).astimezone()
        return parsed.strftime("%d/%m/%Y à %H:%M")
    except Exception:
        return str(expires_at)


class LicenseDialog(ctk.CTkToplevel):
    """Modale NetDrop Pro en grandes colonnes verticales SaaS (Particuliers / Entreprises, Mensuel / Annuel)."""

    def __init__(
        self,
        master: Any,
        license_manager: LicenseManager,
        reason: str = "",
        on_status_changed: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> None:
        super().__init__(master)
        self.license_manager = license_manager
        self._reason = str(reason or "").strip()
        self._on_status_changed = on_status_changed
        self._busy = False
        self._formatting_key = False
        self._audience: str = "personal"  # "personal" | "business"
        self._billing_cycle: str = "monthly"  # "monthly" | "annual"
        self._selected_plan: str = "plus_monthly"
        self._raw_offers: list[dict[str, Any]] = []
        self._offer_cards: dict[str, ctk.CTkFrame] = {}
        self._offer_title_labels: dict[str, ctk.CTkLabel] = {}
        self._offer_badge_labels: dict[str, ctk.CTkLabel] = {}
        self._offer_data: dict[str, dict[str, Any]] = {}
        self._cta_buttons: dict[str, ctk.CTkButton] = {}
        self._wake_timer_id: Optional[str] = None

        self.title("NetDrop Pro — Abonnement & Licence")
        try:
            scr_w = int(self.winfo_screenwidth() or 1280)
            scr_h = int(self.winfo_screenheight() or 720)
        except Exception:
            scr_w, scr_h = 1280, 720
        win_w = min(1100, max(960, scr_w - 60))
        win_h = min(720, max(600, scr_h - 80))
        self.geometry(f"{win_w}x{win_h}")
        self.minsize(960, 600)
        self.configure(fg_color=BG_DARK)
        self.transient(master)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        self._build_ui()
        self.refresh_view()

        try:
            self.lift()
            self.focus_force()
            self.update_idletasks()
            px = master.winfo_rootx() + max(0, (master.winfo_width() - win_w) // 2)
            py = master.winfo_rooty() + max(0, (master.winfo_height() - win_h) // 2)
            self.geometry(f"{win_w}x{win_h}+{px}+{py}")
        except Exception:
            pass

    def _on_close(self) -> None:
        self._cancel_wake_timer()
        try:
            self.destroy()
        except Exception:
            pass

    def _cancel_wake_timer(self) -> None:
        if self._wake_timer_id is not None:
            try:
                self.after_cancel(self._wake_timer_id)
            except Exception:
                pass
            self._wake_timer_id = None

    def set_reason(self, reason: str) -> None:
        self._reason = str(reason or "").strip()
        if self._reason:
            self.lbl_reason.configure(text=self._reason)
            self.reason_banner.pack(fill="x", padx=20, pady=(4, 8), before=self.status_bar)
        else:
            self.reason_banner.pack_forget()

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # ------------------------------------------------------------------
        # En-tête supérieur propre sur une seule ligne
        # ------------------------------------------------------------------
        header = ctk.CTkFrame(
            self,
            fg_color=CARD_BG,
            corner_radius=0,
            border_width=1,
            border_color=BORDER,
        )
        header.grid(row=0, column=0, sticky="ew")
        header.grid_columnconfigure(0, weight=1)

        head_left = ctk.CTkFrame(header, fg_color="transparent")
        head_left.grid(row=0, column=0, sticky="w", padx=(22, 12), pady=12)

        title_row = ctk.CTkFrame(head_left, fg_color="transparent")
        title_row.pack(anchor="w")

        ctk.CTkLabel(
            title_row,
            text="Nos offres",
            font=ctk.CTkFont(family=FONT_FAMILY, size=25, weight="bold"),
            text_color="#FFFFFF",
            anchor="w",
        ).pack(side="left")

        self.lbl_status_badge = ctk.CTkLabel(
            title_row,
            text="Essai gratuit",
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            text_color=TEXT_WHITE,
            fg_color=ACCENT,
            corner_radius=7,
            padx=10,
            pady=3,
        )
        self.lbl_status_badge.pack(side="left", padx=(12, 0))

        self.lbl_offline_badge = ctk.CTkLabel(
            title_row,
            text="Mode hors ligne",
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            text_color="#FDE68A",
            fg_color=ORANGE_SUBTLE,
            corner_radius=7,
            padx=9,
            pady=2,
        )

        self.btn_refresh = ctk.CTkButton(
            title_row,
            text="Actualiser",
            width=82,
            height=26,
            corner_radius=7,
            fg_color=CARD_ALT,
            hover_color=HOVER_BG,
            border_width=1,
            border_color=BORDER,
            text_color=TEXT_SECONDARY,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            command=self._on_refresh_clicked,
        )
        self.btn_refresh.pack(side="left", padx=(8, 0))

        self.btn_deactivate = ctk.CTkButton(
            title_row,
            text="Désactiver",
            width=88,
            height=26,
            corner_radius=7,
            fg_color=RED_SUBTLE,
            hover_color="#451A22",
            border_width=1,
            border_color=RED,
            text_color="#FCA5A5",
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            command=self._on_deactivate_clicked,
        )

        ctk.CTkLabel(
            head_left,
            text="Transferts P2P, téléchargements HD/4K, navigateur anti-pub et GPS 3D trafic en direct.",
            font=ctk.CTkFont(family=FONT_FAMILY, size=13),
            text_color="#CBD5E1",
            anchor="w",
        ).pack(anchor="w", pady=(2, 0))

        head_right = ctk.CTkFrame(header, fg_color="transparent")
        head_right.grid(row=0, column=1, sticky="e", padx=(8, 18), pady=12)

        # 1. Sélecteur pilule Particuliers | Entreprises
        self.audience_toggle = ctk.CTkFrame(
            head_right,
            fg_color=INPUT_BG,
            corner_radius=10,
            border_width=1,
            border_color=BORDER,
        )
        self.audience_toggle.pack(side="left", padx=(0, 8))

        self.btn_aud_personal = ctk.CTkButton(
            self.audience_toggle,
            text="Particuliers",
            width=96,
            height=30,
            corner_radius=8,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color=TEXT_WHITE,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=lambda: self._set_audience("personal"),
        )
        self.btn_aud_personal.pack(side="left", padx=3, pady=3)

        self.btn_aud_business = ctk.CTkButton(
            self.audience_toggle,
            text="Entreprises",
            width=96,
            height=30,
            corner_radius=8,
            fg_color="transparent",
            hover_color=HOVER_BG,
            text_color=TEXT_SECONDARY,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=lambda: self._set_audience("business"),
        )
        self.btn_aud_business.pack(side="left", padx=(0, 3), pady=3)

        # 2. Toggle Mensuel | Annuel + pastille -17 %
        self.billing_toggle = ctk.CTkFrame(
            head_right,
            fg_color=INPUT_BG,
            corner_radius=10,
            border_width=1,
            border_color=BORDER,
        )
        self.billing_toggle.pack(side="left", padx=(0, 10))

        self.btn_billing_monthly = ctk.CTkButton(
            self.billing_toggle,
            text="Mensuel",
            width=74,
            height=30,
            corner_radius=8,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color=TEXT_WHITE,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=lambda: self._set_billing_cycle("monthly"),
        )
        self.btn_billing_monthly.pack(side="left", padx=3, pady=3)

        self.btn_billing_annual = ctk.CTkButton(
            self.billing_toggle,
            text="Annuel",
            width=66,
            height=30,
            corner_radius=8,
            fg_color="transparent",
            hover_color=HOVER_BG,
            text_color=TEXT_SECONDARY,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=lambda: self._set_billing_cycle("annual"),
        )
        self.btn_billing_annual.pack(side="left", padx=(0, 2), pady=3)

        self.lbl_discount_pill = ctk.CTkLabel(
            self.billing_toggle,
            text="-17 %",
            font=ctk.CTkFont(family=FONT_FAMILY, size=10, weight="bold"),
            text_color="#6EE7B7",
            fg_color="#064E3B",
            corner_radius=6,
            padx=6,
            pady=2,
        )
        self.lbl_discount_pill.pack(side="left", padx=(2, 5), pady=5)
        self.lbl_discount_pill.bind("<Button-1>", lambda _e: self._set_billing_cycle("annual"))

        ctk.CTkButton(
            head_right,
            text="Fermer",
            width=74,
            height=34,
            corner_radius=9,
            fg_color=CARD_ALT,
            hover_color=HOVER_BG,
            border_width=1,
            border_color=BORDER,
            text_color=TEXT_SECONDARY,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=self._on_close,
        ).pack(side="left")

        # ------------------------------------------------------------------
        # Corps scrollable principal
        # ------------------------------------------------------------------
        self.scroll = style_scrollable_frame(ctk.CTkScrollableFrame(self, fg_color="transparent"))
        self.scroll.grid(row=1, column=0, sticky="nsew", padx=6, pady=6)

        # Bannière contextuelle si ouvert suite à une limite atteinte
        self.reason_banner = ctk.CTkFrame(
            self.scroll,
            fg_color=ORANGE_SUBTLE,
            corner_radius=10,
            border_width=1,
            border_color=ORANGE,
        )
        self.lbl_reason = ctk.CTkLabel(
            self.reason_banner,
            text=self._reason,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            text_color="#FDE68A",
            wraplength=980,
            justify="left",
            anchor="w",
        )
        self.lbl_reason.pack(fill="x", padx=14, pady=8)
        if self._reason:
            self.reason_banner.pack(fill="x", padx=20, pady=(4, 8))

        # Fine ligne de détail de statut + jauges gratuites (compactes, masquées hors gratuit)
        self.status_bar = ctk.CTkFrame(self.scroll, fg_color="transparent")
        self.status_bar.pack(fill="x", padx=22, pady=(4, 8))

        self.lbl_status_details = ctk.CTkLabel(
            self.status_bar,
            text="",
            font=ctk.CTkFont(family=FONT_FAMILY, size=12),
            text_color=TEXT_SECONDARY,
            anchor="w",
            justify="left",
            wraplength=980,
        )
        self.lbl_status_details.pack(fill="x")

        self.gauges_frame = ctk.CTkFrame(self.status_bar, fg_color="transparent")
        self.gauges_frame.grid_columnconfigure(0, weight=1)
        self.gauges_frame.grid_columnconfigure(1, weight=1)

        p2p_box = ctk.CTkFrame(self.gauges_frame, fg_color=INPUT_BG, corner_radius=8, border_width=1, border_color=BORDER)
        p2p_box.grid(row=0, column=0, sticky="ew", padx=(0, 6), pady=2)
        self.lbl_gauge_p2p = ctk.CTkLabel(
            p2p_box,
            text="Transferts P2P : 0/5 aujourd'hui",
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        )
        self.lbl_gauge_p2p.pack(fill="x", padx=10, pady=(5, 3))
        self.bar_gauge_p2p = ctk.CTkProgressBar(p2p_box, height=6, corner_radius=3, fg_color=BORDER, progress_color=BORDER)
        self.bar_gauge_p2p.pack(fill="x", padx=10, pady=(0, 6))
        self.bar_gauge_p2p.set(0.0)

        vid_box = ctk.CTkFrame(self.gauges_frame, fg_color=INPUT_BG, corner_radius=8, border_width=1, border_color=BORDER)
        vid_box.grid(row=0, column=1, sticky="ew", padx=(6, 0), pady=2)
        self.lbl_gauge_vid = ctk.CTkLabel(
            vid_box,
            text="Téléchargements vidéo : 0/3 aujourd'hui",
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        )
        self.lbl_gauge_vid.pack(fill="x", padx=10, pady=(5, 3))
        self.bar_gauge_vid = ctk.CTkProgressBar(vid_box, height=6, corner_radius=3, fg_color=BORDER, progress_color=BORDER)
        self.bar_gauge_vid.pack(fill="x", padx=10, pady=(0, 6))
        self.bar_gauge_vid.set(0.0)

        # Grille principale de grandes colonnes verticales SaaS
        self.columns_container = ctk.CTkFrame(self.scroll, fg_color="transparent")
        self.columns_container.pack(fill="x", padx=14, pady=(2, 12))

        # Barre horizontale compacte d'activation de clé (~48 px)
        self.activation_bar = ctk.CTkFrame(
            self.scroll,
            fg_color=CARD_BG,
            corner_radius=11,
            border_width=1,
            border_color=BORDER,
        )
        self.activation_bar.pack(fill="x", padx=20, pady=(4, 6))
        act_row = ctk.CTkFrame(self.activation_bar, fg_color="transparent")
        act_row.pack(fill="x", padx=14, pady=6)
        act_row.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            act_row,
            text="Clé Pro :",
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=0, column=0, padx=(0, 10))

        self.entry_key = ctk.CTkEntry(
            act_row,
            placeholder_text="ND-PRO-XXXX-XXXX-XXXX",
            height=36,
            corner_radius=8,
            fg_color=INPUT_BG,
            border_color=BORDER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(family=MONO_FAMILY, size=13, weight="bold"),
        )
        self.entry_key.grid(row=0, column=1, sticky="ew", padx=(0, 8))
        self.entry_key.bind("<KeyRelease>", self._on_key_release)
        self.entry_key.bind("<Return>", lambda _e: self._on_activate_clicked())

        self.btn_activate = ctk.CTkButton(
            act_row,
            text="Activer",
            width=110,
            height=36,
            corner_radius=8,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color=TEXT_WHITE,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=self._on_activate_clicked,
        )
        self.btn_activate.grid(row=0, column=2, padx=(0, 12))

        self.lbl_status_id = ctk.CTkLabel(
            act_row,
            text=f"ID : {self.license_manager.device_id}",
            font=ctk.CTkFont(family=MONO_FAMILY, size=11),
            text_color=TEXT_MUTED,
        )
        self.lbl_status_id.grid(row=0, column=3, sticky="e")

        self.lbl_feedback = ctk.CTkLabel(
            self.activation_bar,
            text="",
            font=ctk.CTkFont(family=FONT_FAMILY, size=12),
            text_color=TEXT_SECONDARY,
            anchor="w",
            justify="left",
            wraplength=980,
        )

        # Pied de page propre avec 20 px de marge basse
        self.lbl_payment_hint = ctk.CTkLabel(
            self.scroll,
            text=(
                "Gabon : Airtel Money / Moov Money via WhatsApp  •  "
                "International & hors Gabon : WhatsApp ou netdropofficiel@gmail.com  •  "
                "Clé ND-PRO reçue immédiatement après paiement."
            ),
            font=ctk.CTkFont(family=FONT_FAMILY, size=13),
            text_color="#94A3B8",
            anchor="center",
            justify="center",
            wraplength=1000,
        )
        self.lbl_payment_hint.pack(fill="x", padx=22, pady=(8, 6))

        ctk.CTkFrame(self.scroll, fg_color="transparent", height=20).pack(fill="x")

    def _on_key_release(self, event: Any) -> None:
        if self._formatting_key:
            return
        if getattr(event, "keysym", "") in (
            "Left", "Right", "Up", "Down", "Shift_L", "Shift_R", "Control_L", "Control_R", "Tab", "BackSpace"
        ):
            return
        raw = self.entry_key.get()
        formatted = format_license_key_input(raw)
        if formatted != raw:
            self._formatting_key = True
            try:
                self.entry_key.delete(0, tk.END)
                self.entry_key.insert(0, formatted)
            finally:
                self._formatting_key = False

    def _update_toggle_styles(self) -> None:
        is_biz = self._audience == "business"
        self.btn_aud_personal.configure(
            fg_color="transparent" if is_biz else ACCENT,
            hover_color=HOVER_BG if is_biz else ACCENT_HOVER,
            text_color=TEXT_SECONDARY if is_biz else TEXT_WHITE,
        )
        self.btn_aud_business.configure(
            fg_color=ACCENT if is_biz else "transparent",
            hover_color=ACCENT_HOVER if is_biz else HOVER_BG,
            text_color=TEXT_WHITE if is_biz else TEXT_SECONDARY,
        )
        is_ann = self._billing_cycle == "annual"
        self.btn_billing_monthly.configure(
            fg_color="transparent" if is_ann else ACCENT,
            hover_color=HOVER_BG if is_ann else ACCENT_HOVER,
            text_color=TEXT_SECONDARY if is_ann else TEXT_WHITE,
        )
        self.btn_billing_annual.configure(
            fg_color=ACCENT if is_ann else "transparent",
            hover_color=ACCENT_HOVER if is_ann else HOVER_BG,
            text_color=TEXT_WHITE if is_ann else TEXT_SECONDARY,
        )

    def _set_audience(self, audience: str) -> None:
        target = "business" if audience == "business" else "personal"
        if target == self._audience:
            return
        self._audience = target
        self._update_toggle_styles()
        self._rebuild_columns(self._raw_offers or [dict(o) for o in DEFAULT_OFFERS])

    def _set_billing_cycle(self, cycle: str) -> None:
        target = "annual" if cycle == "annual" else "monthly"
        if target == self._billing_cycle:
            return
        self._billing_cycle = target
        self._update_toggle_styles()
        self._rebuild_columns(self._raw_offers or [dict(o) for o in DEFAULT_OFFERS])

    def _get_raw_offer(self, plan_id: str) -> dict[str, Any]:
        for o in self._raw_offers:
            if str(o.get("plan") or "") == plan_id:
                return dict(o)
        for o in DEFAULT_OFFERS:
            if str(o.get("plan") or "") == plan_id:
                return dict(o)
        return {}

    def _build_columns_spec(self, tier: str) -> list[dict[str, Any]]:
        is_annual = self._billing_cycle == "annual"

        if self._audience == "personal":
            st_raw = self._get_raw_offer("starter_monthly")
            pl_raw = self._get_raw_offer("plus_monthly")
            st_price = int(st_raw.get("annual_price") or 10000) if is_annual else int(st_raw.get("price") or 1000)
            pl_price = int(pl_raw.get("annual_price") or 25000) if is_annual else int(pl_raw.get("price") or 2000)
            pl_reg = int(pl_raw.get("regular_price") or 2500)
            period = "/ an" if is_annual else "/ mois"
            dur = 365 if is_annual else 30

            free_cta = "Plan actuel" if tier == "free" else "Inclus gratuitement"
            return [
                {
                    "plan": "free",
                    "orderable": False,
                    "title": "Gratuit",
                    "tagline": "Pour découvrir NetDrop au quotidien.",
                    "badge": "",
                    "head_bg": "#182032",
                    "head_border": "#273449",
                    "badge_bg": "#334155",
                    "badge_fg": "#E2E8F0",
                    "price_display": "0 FCFA",
                    "period_display": "/ mois",
                    "strike_price": "",
                    "eur_display": "Sans carte ni engagement",
                    "cta_text": free_cta,
                    "quota_title": "1 appareil • 5 transferts P2P/j (500 Mo) • 3 vidéos/j (720p)",
                    "quota_note": "Aucune carte requise",
                    "features": [
                        (True, "Navigateur anti-pub illimité"),
                        (True, "Carte 3D simple & alertes communautaires"),
                        (False, "Transferts & vidéos HD/4K illimités"),
                        (False, "GPS 3D trafic en direct & routes bis"),
                    ],
                },
                {
                    "plan": "starter_annual" if is_annual else "starter_monthly",
                    "orderable": True,
                    "offer": {
                        **st_raw,
                        "plan": "starter_annual" if is_annual else "starter_monthly",
                        "label": "Essentiel Annuel" if is_annual else "Essentiel",
                        "price": st_price,
                        "currency": "FCFA",
                        "duration_days": dur,
                        "max_devices": int(st_raw.get("max_devices") or 1),
                    },
                    "title": "Essentiel",
                    "tagline": "Transferts et téléchargements sans limites.",
                    "badge": "-17 %" if is_annual else "",
                    "head_bg": "#1E293B",
                    "head_border": "#334155",
                    "badge_bg": "#064E3B",
                    "badge_fg": "#6EE7B7",
                    "price_display": _format_price_fcfa(st_price, "FCFA"),
                    "period_display": period,
                    "strike_price": "",
                    "eur_display": f"{format_eur_approx(st_price)} {period}",
                    "cta_text": "Choisir Essentiel Annuel" if is_annual else "Choisir Essentiel",
                    "quota_title": "1 appareil (PC ou téléphone)",
                    "quota_note": "+750 FCFA/mois par appareil supp.",
                    "features": [
                        (True, "Transferts P2P illimités (sans limite de taille)"),
                        (True, "Téléchargements vidéo Full HD & 4K illimités"),
                        (True, "Navigateur anti-pub + Carte 3D & alertes"),
                        (True, "2 calculs trafic en direct / jour offerts"),
                        (False, "Trafic GPS en direct continu & routes bis"),
                    ],
                },
                {
                    "plan": "plus_annual" if is_annual else "plus_monthly",
                    "orderable": True,
                    "offer": {
                        **pl_raw,
                        "plan": "plus_annual" if is_annual else "plus_monthly",
                        "label": "Plus Annuel" if is_annual else "Plus",
                        "price": pl_price,
                        "currency": "FCFA",
                        "duration_days": dur,
                        "max_devices": int(pl_raw.get("max_devices") or 2),
                    },
                    "title": "Plus",
                    "tagline": "L'expérience complète PC + téléphone + GPS live.",
                    "badge": "★ Populaire • -17 %" if is_annual else "★ Populaire",
                    "head_bg": "#1D4ED8",
                    "head_border": "#60A5FA",
                    "badge_bg": "#FFFFFF",
                    "badge_fg": "#1E3A8A",
                    "price_display": _format_price_fcfa(pl_price, "FCFA"),
                    "period_display": period,
                    "strike_price": "" if is_annual else f"{pl_reg:,}".replace(",", " "),
                    "eur_display": (
                        f"{format_eur_approx(pl_price)} {period}"
                        if is_annual
                        else f"• {format_eur_approx(pl_price)} • Lancement"
                    ),
                    "cta_text": "Choisir Plus Annuel — WhatsApp" if is_annual else "Choisir Plus — WhatsApp",
                    "quota_title": "2 appareils (ex. 1 PC + 1 téléphone)",
                    "quota_note": "Trafic en direct actif sur 1 téléphone à la fois",
                    "features": [
                        (True, "Tout Essentiel inclus"),
                        (True, "GPS 3D trafic en direct (30 trajets/jour)"),
                        (True, "Routes vert / orange / rouge & routes bis auto"),
                        (True, "Alertes embouteillages & temps d'arrivée réel"),
                    ],
                },
            ]

        # Onglet Entreprises — 2 très grandes colonnes côte à côte
        bus_raw = self._get_raw_offer("business_monthly")
        ent_raw = self._get_raw_offer("enterprise_annual")
        fl_raw = self._get_raw_offer("fleet_monthly")
        bus_price = int(ent_raw.get("price") or 90000) if is_annual else int(bus_raw.get("price") or 10000)
        bus_period = "/ an" if is_annual else "/ mois"
        bus_dur = 365 if is_annual else 30
        fl_price = int(fl_raw.get("price") or 1500)

        return [
            {
                "plan": "enterprise_annual" if is_annual else "business_monthly",
                "orderable": True,
                "offer": {
                    **bus_raw,
                    "plan": "enterprise_annual" if is_annual else "business_monthly",
                    "label": "Bureau / Cyber Annuel" if is_annual else "Bureau / Cyber",
                    "price": bus_price,
                    "currency": "FCFA",
                    "duration_days": bus_dur,
                    "max_devices": int((ent_raw if is_annual else bus_raw).get("max_devices") or 15),
                },
                "title": "Bureau / Cyber",
                "tagline": "Idéal équipes, studios et cybercafés.",
                "badge": "Meilleure valeur" if is_annual else "Multi-postes",
                "head_bg": "#172554",
                "head_border": "#3B82F6",
                "badge_bg": "#1E3A8A",
                "badge_fg": "#93C5FD",
                "price_display": _format_price_fcfa(bus_price, "FCFA"),
                "period_display": bus_period,
                "strike_price": "",
                "eur_display": f"{format_eur_approx(bus_price)} {bus_period}",
                "cta_text": "Commander Bureau / Cyber Annuel" if is_annual else "Commander Bureau / Cyber",
                "quota_title": "Jusqu'à 15 postes inclus",
                "quota_note": "+500 FCFA/mois ou +5 000 FCFA/an par poste supp.",
                "features": [
                    (True, "Transferts P2P & vidéos HD/4K illimités"),
                    (True, "Navigateur anti-pub sur tous les postes"),
                    (True, "Carte 3D simple & alertes communautaires"),
                    (False, "Trafic GPS en direct (voir offre Flotte)"),
                ],
            },
            {
                "plan": "fleet_monthly",
                "orderable": True,
                "offer": {
                    **fl_raw,
                    "plan": "fleet_monthly",
                    "label": "Flotte / Taxis / Livraison",
                    "price": fl_price,
                    "currency": "FCFA",
                    "duration_days": 30,
                    "max_devices": 1,
                },
                "title": "Flotte / Taxis / Livraison",
                "tagline": "Guidage trafic temps réel pour vos véhicules.",
                "badge": "Mobilité Pro",
                "head_bg": "#064E3B",
                "head_border": "#10B981",
                "badge_bg": "#047857",
                "badge_fg": "#D1FAE5",
                "price_display": f"dès {_format_price_fcfa(fl_price, 'FCFA')}",
                "period_display": "/ véhicule / mois",
                "strike_price": "",
                "eur_display": f"{format_eur_approx(fl_price)} / véhicule / mois",
                "cta_text": "Demander un devis WhatsApp",
                "quota_title": "1 appareil par véhicule (dès 5 véhicules)",
                "quota_note": "Tarif dégressif selon la taille de la flotte",
                "features": [
                    (True, "GPS 3D trafic en direct (50 trajets/jour)"),
                    (True, "Routes bis automatiques & alertes en temps réel"),
                    (True, "Suivi & activation dédiée sur WhatsApp"),
                ],
            },
        ]

    def _rebuild_columns(self, offers: list[dict[str, Any]]) -> None:
        for w in self.columns_container.winfo_children():
            w.destroy()
        self._offer_cards.clear()
        self._offer_title_labels.clear()
        self._offer_badge_labels.clear()
        self._offer_data.clear()
        self._cta_buttons.clear()

        self._raw_offers = [dict(o) for o in (offers or DEFAULT_OFFERS)]
        self._update_toggle_styles()

        status = self.license_manager.get_status()
        tier = str(status.get("tier") or "free")
        specs = self._build_columns_spec(tier)

        n_cols = len(specs)
        uniform_key = "saas_cols" if n_cols == 3 else "saas_cols_biz"
        for i in range(3):
            self.columns_container.grid_columnconfigure(i, weight=0, uniform="")
        for i in range(n_cols):
            self.columns_container.grid_columnconfigure(i, weight=1, uniform=uniform_key)
        self.columns_container.grid_rowconfigure(0, weight=1)

        wrap_w = 275 if n_cols == 3 else 430
        pad_x = 8 if n_cols == 3 else 12

        for col_idx, spec in enumerate(specs):
            plan = str(spec["plan"])
            if spec.get("orderable") and spec.get("offer"):
                self._offer_data[plan] = spec["offer"]

            col_frame = ctk.CTkFrame(self.columns_container, fg_color="transparent")
            col_frame.grid(row=0, column=col_idx, sticky="nsew", padx=pad_x, pady=4)
            self._offer_cards[plan] = col_frame

            # Partie haute : carte colorée arrondie
            head_card = ctk.CTkFrame(
                col_frame,
                fg_color=spec["head_bg"],
                corner_radius=16,
                border_width=2 if plan.startswith("plus") else 1,
                border_color=spec["head_border"],
            )
            head_card.pack(fill="x")

            head_inner = ctk.CTkFrame(head_card, fg_color="transparent")
            head_inner.pack(fill="x", padx=20, pady=20)

            top_line = ctk.CTkFrame(head_inner, fg_color="transparent")
            top_line.pack(fill="x")

            lbl_title = ctk.CTkLabel(
                top_line,
                text=spec["title"],
                font=ctk.CTkFont(family=FONT_FAMILY, size=20, weight="bold"),
                text_color="#FFFFFF",
                anchor="w",
            )
            lbl_title.pack(side="left")
            self._offer_title_labels[plan] = lbl_title

            if spec.get("badge"):
                lbl_badge = ctk.CTkLabel(
                    top_line,
                    text=spec["badge"],
                    font=ctk.CTkFont(family=FONT_FAMILY, size=10, weight="bold"),
                    text_color=spec["badge_fg"],
                    fg_color=spec["badge_bg"],
                    corner_radius=8,
                    padx=9,
                    pady=3,
                )
                lbl_badge.pack(side="right", padx=(8, 0))
                self._offer_badge_labels[plan] = lbl_badge

            ctk.CTkLabel(
                head_inner,
                text=spec["tagline"],
                font=ctk.CTkFont(family=FONT_FAMILY, size=13),
                text_color="#E2E8F0" if plan.startswith("plus") else "#CBD5E1",
                anchor="w",
                justify="left",
                wraplength=wrap_w,
            ).pack(fill="x", pady=(6, 12))

            price_row = ctk.CTkFrame(head_inner, fg_color="transparent")
            price_row.pack(fill="x")

            ctk.CTkLabel(
                price_row,
                text=spec["price_display"],
                font=ctk.CTkFont(family=FONT_FAMILY, size=28, weight="bold"),
                text_color="#FFFFFF",
                anchor="w",
            ).pack(side="left")

            ctk.CTkLabel(
                price_row,
                text=f" {spec['period_display']}",
                font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
                text_color="#CBD5E1",
                anchor="w",
            ).pack(side="left", pady=(8, 0))

            eur_row = ctk.CTkFrame(head_inner, fg_color="transparent")
            eur_row.pack(fill="x", pady=(2, 14))

            if spec.get("strike_price"):
                ctk.CTkLabel(
                    eur_row,
                    text=spec["strike_price"],
                    font=ctk.CTkFont(family=FONT_FAMILY, size=13, overstrike=True),
                    text_color="#BFDBFE",
                    anchor="w",
                ).pack(side="left", padx=(0, 6))

            ctk.CTkLabel(
                eur_row,
                text=spec["eur_display"],
                font=ctk.CTkFont(family=FONT_FAMILY, size=13),
                text_color="#DBEAFE" if plan.startswith("plus") else "#94A3B8",
                anchor="w",
            ).pack(side="left")

            if spec.get("orderable"):
                cta_btn = ctk.CTkButton(
                    head_inner,
                    text=spec["cta_text"],
                    height=42,
                    corner_radius=10,
                    fg_color="#FFFFFF",
                    hover_color="#E2E8F0",
                    text_color="#0F172A",
                    font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
                    command=lambda p=plan: self._on_buy_plan(p),
                )
            else:
                cta_btn = ctk.CTkButton(
                    head_inner,
                    text=spec["cta_text"],
                    height=42,
                    corner_radius=10,
                    fg_color="#243047",
                    hover_color="#243047",
                    text_color="#CBD5E1",
                    font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
                    state="disabled",
                    text_color_disabled="#CBD5E1",
                )
            cta_btn.pack(fill="x")
            self._cta_buttons[plan] = cta_btn

            # Partie basse : bloc quotas + liste comparative ✓ / ✕
            body_card = ctk.CTkFrame(
                col_frame,
                fg_color="#0F172A",
                corner_radius=14,
                border_width=1,
                border_color="#1E293B",
            )
            body_card.pack(fill="both", expand=True, pady=(10, 0))

            body_inner = ctk.CTkFrame(body_card, fg_color="transparent")
            body_inner.pack(fill="both", expand=True, padx=16, pady=16)

            ctk.CTkLabel(
                body_inner,
                text=spec["quota_title"],
                font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
                text_color="#F1F5F9",
                anchor="w",
                justify="left",
                wraplength=wrap_w,
            ).pack(fill="x")

            if spec.get("quota_note"):
                ctk.CTkLabel(
                    body_inner,
                    text=spec["quota_note"],
                    font=ctk.CTkFont(family=FONT_FAMILY, size=12),
                    text_color="#94A3B8",
                    anchor="w",
                    justify="left",
                    wraplength=wrap_w,
                ).pack(fill="x", pady=(3, 0))

            ctk.CTkFrame(body_inner, height=1, fg_color="#1E293B").pack(fill="x", pady=(12, 10))

            for included, feat_text in spec["features"]:
                row_f = ctk.CTkFrame(body_inner, fg_color="transparent")
                row_f.pack(fill="x", pady=5)
                row_f.grid_columnconfigure(1, weight=1)

                ctk.CTkLabel(
                    row_f,
                    text="✓" if included else "✕",
                    font=ctk.CTkFont(family=FONT_FAMILY, size=14, weight="bold"),
                    text_color="#34D399" if included else "#64748B",
                    width=20,
                    anchor="nw",
                ).grid(row=0, column=0, sticky="nw")

                ctk.CTkLabel(
                    row_f,
                    text=feat_text,
                    font=ctk.CTkFont(family=FONT_FAMILY, size=14),
                    text_color="#F1F5F9" if included else "#64748B",
                    anchor="w",
                    justify="left",
                    wraplength=wrap_w - 28,
                ).grid(row=0, column=1, sticky="ew", padx=(4, 0))

    def _on_buy_plan(self, plan: str) -> None:
        self._selected_plan = plan
        offer = self._offer_data.get(plan) or DEFAULT_OFFERS[1]
        url = self.license_manager.build_whatsapp_purchase_url(offer)
        if not url:
            messagebox.showinfo(
                "Commande NetDrop Pro",
                "Le contact de paiement n'est pas encore chargé.\n"
                "Vérifiez votre connexion internet et cliquez sur « Actualiser ».",
                parent=self,
            )
            return
        try:
            webbrowser.open(url)
            self._show_feedback(
                f"Demande ouverte pour {offer.get('label')} sur WhatsApp. Collez la clé reçue ci-dessus.",
                CYAN,
            )
        except Exception as exc:
            messagebox.showerror("Erreur d'ouverture", str(exc), parent=self)

    def _show_feedback(self, text: str, color: str = TEXT_SECONDARY) -> None:
        self.lbl_feedback.configure(text=text, text_color=color)
        if text:
            if not self.lbl_feedback.winfo_manager():
                self.lbl_feedback.pack(fill="x", padx=14, pady=(0, 8))
        else:
            self.lbl_feedback.pack_forget()

    def refresh_view(self) -> None:
        status = self.license_manager.get_status()
        tier = status["tier"]

        if tier == "pro":
            self.lbl_status_badge.configure(text=f"NetDrop Pro — {status['plan_label']}", fg_color=GREEN)
            exp_txt = _format_expiry_fr(status.get("expires_at"), bool(status.get("is_lifetime")))
            key_txt = status.get("masked_key") or "—"
            self.lbl_status_details.configure(
                text=(
                    f"Expiration : {exp_txt}  •  "
                    f"Appareils utilisés : {status['devices_used']} / {status['max_devices']}  •  "
                    f"Clé : {key_txt}"
                ),
                text_color=TEXT_PRIMARY,
            )
            self.gauges_frame.pack_forget()
            self.btn_deactivate.pack(side="left", padx=(6, 0))
            if status.get("offline_grace"):
                self.lbl_offline_badge.configure(
                    text=f"Hors ligne ({int(status.get('offline_grace_hours_left') or 0)} h)"
                )
                self.lbl_offline_badge.pack(side="left", padx=(6, 0))
            else:
                self.lbl_offline_badge.pack_forget()
        elif tier == "trial":
            days = int(status.get("trial_days_left") or 1)
            self.lbl_status_badge.configure(
                text=f"Essai Pro : {days} j restant{'s' if days > 1 else ''}",
                fg_color=ACCENT,
            )
            self.lbl_offline_badge.pack_forget()
            self.btn_deactivate.pack_forget()
            max_dev = int(status.get("max_devices") or 1)
            trial_dev_txt = "1 appareil" if max_dev == 1 else f"jusqu'à {max_dev} appareils appairés"
            self.lbl_status_details.configure(
                text=(
                    "Toutes les fonctions Pro sont débloquées pendant votre essai gratuit de 7 jours "
                    f"({trial_dev_txt})."
                ),
                text_color=TEXT_SECONDARY,
            )
            self.gauges_frame.pack_forget()
        else:
            self.lbl_status_badge.configure(text="Version gratuite", fg_color=BORDER_HOVER)
            self.lbl_offline_badge.pack_forget()
            self.btn_deactivate.pack_forget()
            limits = status["free_limits"]
            p2p_used = int(status["daily_p2p_used"])
            p2p_max = int(limits.get("p2p_transfers_per_day", 5))
            p2p_mb = int(limits.get("p2p_max_file_mb", 500))
            vid_used = int(status["daily_video_used"])
            vid_max = int(limits.get("video_downloads_per_day", 3))
            vid_h = int(limits.get("video_max_height", 720))

            extra_note = ""
            if status.get("offline_grace_expired"):
                extra_note = " Délai hors ligne de 72 h dépassé — reconnectez-vous pour réactualiser votre licence."
            elif status.get("token_expired"):
                extra_note = " Votre licence a expiré."
            elif status.get("trial_tampered"):
                extra_note = " Vérification locale de l'essai invalide."

            self.lbl_status_details.configure(
                text=f"Version gratuite • 1 appareil • Limites : max {p2p_mb} Mo/fichier P2P, max {vid_h}p et 1 téléchargement simultané.{extra_note}",
                text_color=TEXT_SECONDARY,
            )
            self.lbl_gauge_p2p.configure(text=f"Transferts P2P : {p2p_used} / {p2p_max} aujourd'hui")
            self.bar_gauge_p2p.set(min(1.0, p2p_used / max(1, p2p_max)))
            self.bar_gauge_p2p.configure(
                progress_color=BORDER if p2p_used == 0 else (RED if p2p_used >= p2p_max else ACCENT)
            )

            self.lbl_gauge_vid.configure(text=f"Téléchargements vidéo : {vid_used} / {vid_max} aujourd'hui")
            self.bar_gauge_vid.set(min(1.0, vid_used / max(1, vid_max)))
            self.bar_gauge_vid.configure(
                progress_color=BORDER if vid_used == 0 else (RED if vid_used >= vid_max else CYAN)
            )
            self.gauges_frame.pack(fill="x", pady=(6, 0))

        self._rebuild_columns(list(status.get("offers") or DEFAULT_OFFERS))

    def _set_busy(self, busy: bool, status_text: str = "", color: str = TEXT_SECONDARY) -> None:
        self._busy = busy
        state = "disabled" if busy else "normal"
        self.btn_activate.configure(state=state)
        self.btn_refresh.configure(state=state)
        self.btn_deactivate.configure(state=state)
        if status_text:
            self._show_feedback(status_text, color)

    def _schedule_wake_hint(self) -> None:
        self._cancel_wake_timer()

        def _hint() -> None:
            if self._busy and self.winfo_exists():
                self._show_feedback(
                    "Serveur en cours de réveil… patientez encore quelques secondes (jusqu'à 60 s).",
                    ORANGE,
                )

        self._wake_timer_id = self.after(4000, _hint)

    def _notify_parent(self) -> None:
        if self._on_status_changed is not None:
            try:
                self._on_status_changed(self.license_manager.get_status())
            except Exception:
                pass

    def _on_activate_clicked(self) -> None:
        if self._busy:
            return
        code = self.entry_key.get().strip()
        if not code:
            self._show_feedback("Veuillez saisir votre clé d'activation.", ORANGE)
            return
        self._set_busy(True, "Vérification de la clé en cours…", CYAN)
        self._schedule_wake_hint()

        def _worker() -> None:
            res = self.license_manager.activate(code)
            self.after(0, lambda: self._finish_activate(res))

        threading.Thread(target=_worker, name="NetDropLicenseActivate", daemon=True).start()

    def _finish_activate(self, res: dict[str, Any]) -> None:
        self._cancel_wake_timer()
        if not self.winfo_exists():
            return
        self._set_busy(False)
        if res.get("ok"):
            self.entry_key.delete(0, tk.END)
            self.reason_banner.pack_forget()
            self._show_feedback(str(res.get("message") or "Licence activée !"), GREEN)
            self.refresh_view()
            self._notify_parent()
        else:
            self._show_feedback(str(res.get("message") or "Activation refusée."), RED)

    def _on_refresh_clicked(self) -> None:
        if self._busy:
            return
        self._set_busy(True, "Actualisation du statut et des offres…", CYAN)
        self._schedule_wake_hint()

        def _worker() -> None:
            cfg_res = self.license_manager.fetch_config()
            chk_res = self.license_manager.check()
            self.after(0, lambda: self._finish_refresh(cfg_res, chk_res))

        threading.Thread(target=_worker, name="NetDropLicenseRefresh", daemon=True).start()

    def _finish_refresh(self, cfg_res: dict[str, Any], chk_res: dict[str, Any]) -> None:
        self._cancel_wake_timer()
        if not self.winfo_exists():
            return
        self._set_busy(False)
        self.refresh_view()
        self._notify_parent()
        if chk_res.get("offline") or not cfg_res.get("ok"):
            self._show_feedback(
                str(chk_res.get("message") or cfg_res.get("message") or "Mode hors ligne."),
                ORANGE,
            )
        elif not chk_res.get("ok"):
            self._show_feedback(str(chk_res.get("message") or "Statut mis à jour."), RED)
        else:
            self._show_feedback("Statut et offres à jour ✓", GREEN)

    def _on_deactivate_clicked(self) -> None:
        if self._busy:
            return
        confirm = messagebox.askyesno(
            "Désactiver cet appareil",
            "Voulez-vous libérer la place occupée par cet appareil sur votre licence NetDrop Pro ?",
            parent=self,
        )
        if not confirm:
            return
        self._set_busy(True, "Désactivation de cet appareil…", CYAN)
        self._schedule_wake_hint()

        def _worker() -> None:
            res = self.license_manager.deactivate()
            self.after(0, lambda: self._finish_deactivate(res))

        threading.Thread(target=_worker, name="NetDropLicenseDeactivate", daemon=True).start()

    def _finish_deactivate(self, res: dict[str, Any]) -> None:
        self._cancel_wake_timer()
        if not self.winfo_exists():
            return
        self._set_busy(False)
        if res.get("ok"):
            self._show_feedback(str(res.get("message") or "Appareil désactivé."), GREEN)
            self.refresh_view()
            self._notify_parent()
        else:
            self._show_feedback(str(res.get("message") or "Échec de la désactivation."), RED)
