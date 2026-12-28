"""NetDrop — Fenêtre moderne d'abonnement, d'essai gratuit 7 jours et d'activation de licence."""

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
    ACCENT_SUBTLE,
    BG_DARK,
    BORDER,
    BORDER_HOVER,
    CARD_ALT,
    CARD_BG,
    CYAN,
    FONT_FAMILY,
    GREEN,
    GREEN_HOVER,
    GREEN_SUBTLE,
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
    get_icon,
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
    """Modale NetDrop Pro (statut, jauges gratuites, 5 offres, Mobile Money, activation Ed25519)."""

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
        self._selected_plan: str = "plus_monthly"
        self._billing_cycle: str = "monthly"
        self._raw_offers: list[dict[str, Any]] = []
        self._offer_cards: dict[str, ctk.CTkFrame] = {}
        self._offer_title_labels: dict[str, ctk.CTkLabel] = {}
        self._offer_badge_labels: dict[str, ctk.CTkLabel] = {}
        self._offer_data: dict[str, dict[str, Any]] = {}
        self._wake_timer_id: Optional[str] = None

        self.title("NetDrop Pro — Abonnement & Licence")
        win_w = 920
        try:
            scr_h = int(self.winfo_screenheight() or 860)
        except Exception:
            scr_h = 860
        win_h = min(780, max(660, scr_h - 80))
        self.geometry(f"{win_w}x{win_h}")
        self.minsize(880, 640)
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
            self.reason_banner.pack(fill="x", padx=20, pady=(0, 10), before=self.status_card)
        else:
            self.reason_banner.pack_forget()

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # En-tête fixe
        header = ctk.CTkFrame(self, fg_color=CARD_BG, corner_radius=0, border_width=1, border_color=BORDER)
        header.grid(row=0, column=0, sticky="ew")
        header.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            header,
            text="",
            image=get_icon("crown", 24, ORANGE),
        ).grid(row=0, column=0, rowspan=2, padx=(20, 12), pady=14)

        ctk.CTkLabel(
            header,
            text="NetDrop Pro",
            font=ctk.CTkFont(family=FONT_FAMILY, size=19, weight="bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=1, sticky="sw", pady=(12, 0))

        ctk.CTkLabel(
            header,
            text="Transferts P2P illimités, téléchargements HD/4K, GPS 3D trafic en direct et gestion multi-appareils.",
            font=ctk.CTkFont(family=FONT_FAMILY, size=13),
            text_color="#CBD5E1",
            anchor="w",
        ).grid(row=1, column=1, sticky="nw", pady=(2, 12))

        ctk.CTkButton(
            header,
            text="Fermer",
            width=84,
            height=34,
            corner_radius=9,
            fg_color=CARD_ALT,
            hover_color=HOVER_BG,
            border_width=1,
            border_color=BORDER,
            text_color=TEXT_SECONDARY,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=self._on_close,
        ).grid(row=0, column=2, rowspan=2, padx=18, pady=12)

        # Corps scrollable
        self.scroll = style_scrollable_frame(ctk.CTkScrollableFrame(self, fg_color="transparent"))
        self.scroll.grid(row=1, column=0, sticky="nsew", padx=8, pady=8)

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
            wraplength=710,
            justify="left",
            anchor="w",
        )
        self.lbl_reason.pack(fill="x", padx=14, pady=10)
        if self._reason:
            self.reason_banner.pack(fill="x", padx=20, pady=(4, 10))

        # Carte Statut actuel
        self.status_card = ctk.CTkFrame(
            self.scroll,
            fg_color=CARD_BG,
            corner_radius=12,
            border_width=1,
            border_color=BORDER,
        )
        self.status_card.pack(fill="x", padx=20, pady=(4, 12))

        st_top = ctk.CTkFrame(self.status_card, fg_color="transparent")
        st_top.pack(fill="x", padx=16, pady=(14, 6))
        st_top.grid_columnconfigure(2, weight=1)

        self.lbl_status_badge = ctk.CTkLabel(
            st_top,
            text="Essai gratuit",
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            text_color=TEXT_WHITE,
            fg_color=ACCENT,
            corner_radius=8,
            padx=12,
            pady=4,
        )
        self.lbl_status_badge.grid(row=0, column=0, sticky="w")

        self.lbl_offline_badge = ctk.CTkLabel(
            st_top,
            text="Mode hors ligne",
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            text_color="#FDE68A",
            fg_color=ORANGE_SUBTLE,
            corner_radius=7,
            padx=10,
            pady=3,
        )

        st_btns = ctk.CTkFrame(st_top, fg_color="transparent")
        st_btns.grid(row=0, column=3, sticky="e")

        self.btn_refresh = ctk.CTkButton(
            st_btns,
            text="Actualiser le statut",
            width=142,
            height=30,
            corner_radius=8,
            fg_color=CARD_ALT,
            hover_color=HOVER_BG,
            border_width=1,
            border_color=BORDER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            command=self._on_refresh_clicked,
        )
        self.btn_refresh.pack(side="left", padx=(0, 6))

        self.btn_deactivate = ctk.CTkButton(
            st_btns,
            text="Désactiver cet appareil",
            width=158,
            height=30,
            corner_radius=8,
            fg_color=RED_SUBTLE,
            hover_color="#451A22",
            border_width=1,
            border_color=RED,
            text_color="#FCA5A5",
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            command=self._on_deactivate_clicked,
        )

        self.lbl_status_details = ctk.CTkLabel(
            self.status_card,
            text="",
            font=ctk.CTkFont(family=FONT_FAMILY, size=12),
            text_color=TEXT_SECONDARY,
            anchor="w",
            justify="left",
            wraplength=710,
        )
        self.lbl_status_details.pack(fill="x", padx=16, pady=(2, 8))

        # Jauges journalières (affichées en mode Gratuit)
        self.gauges_frame = ctk.CTkFrame(self.status_card, fg_color="transparent")
        self.gauges_frame.grid_columnconfigure(0, weight=1)
        self.gauges_frame.grid_columnconfigure(1, weight=1)

        p2p_box = ctk.CTkFrame(self.gauges_frame, fg_color=INPUT_BG, corner_radius=9, border_width=1, border_color=BORDER)
        p2p_box.grid(row=0, column=0, sticky="ew", padx=(0, 6), pady=2)
        self.lbl_gauge_p2p = ctk.CTkLabel(
            p2p_box,
            text="Transferts P2P : 0/5 aujourd'hui",
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        )
        self.lbl_gauge_p2p.pack(fill="x", padx=10, pady=(7, 4))
        self.bar_gauge_p2p = ctk.CTkProgressBar(p2p_box, height=7, corner_radius=4, fg_color=BORDER, progress_color=ACCENT)
        self.bar_gauge_p2p.pack(fill="x", padx=10, pady=(0, 8))
        self.bar_gauge_p2p.set(0.0)

        vid_box = ctk.CTkFrame(self.gauges_frame, fg_color=INPUT_BG, corner_radius=9, border_width=1, border_color=BORDER)
        vid_box.grid(row=0, column=1, sticky="ew", padx=(6, 0), pady=2)
        self.lbl_gauge_vid = ctk.CTkLabel(
            vid_box,
            text="Téléchargements vidéo : 0/3 aujourd'hui",
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        )
        self.lbl_gauge_vid.pack(fill="x", padx=10, pady=(7, 4))
        self.bar_gauge_vid = ctk.CTkProgressBar(vid_box, height=7, corner_radius=4, fg_color=BORDER, progress_color=CYAN)
        self.bar_gauge_vid.pack(fill="x", padx=10, pady=(0, 8))
        self.bar_gauge_vid.set(0.0)

        self.lbl_free_browser_note = ctk.CTkLabel(
            self.gauges_frame,
            text="Navigateur intégré et bloqueur de publicités : gratuits et illimités.",
            font=ctk.CTkFont(family=FONT_FAMILY, size=11),
            text_color=GREEN,
            anchor="w",
        )
        self.lbl_free_browser_note.grid(row=1, column=0, columnspan=2, sticky="w", pady=(6, 0))

        self.lbl_status_id = ctk.CTkLabel(
            self.status_card,
            text=f"ID appareil : {self.license_manager.device_id}",
            font=ctk.CTkFont(family=MONO_FAMILY, size=11),
            text_color=TEXT_MUTED,
            anchor="w",
        )
        self.lbl_status_id.pack(fill="x", padx=16, pady=(4, 12))

        # Section Activation de clé
        act_card = ctk.CTkFrame(
            self.scroll,
            fg_color=CARD_BG,
            corner_radius=12,
            border_width=1,
            border_color=BORDER,
        )
        act_card.pack(fill="x", padx=20, pady=(0, 12))
        act_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            act_card,
            text="Activer une clé NetDrop Pro",
            font=ctk.CTkFont(family=FONT_FAMILY, size=14, weight="bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=0, columnspan=2, sticky="w", padx=16, pady=(12, 2))

        ctk.CTkLabel(
            act_card,
            text="Saisissez votre clé reçue après paiement (format ND-PRO-XXXX-XXXX-XXXX).",
            font=ctk.CTkFont(family=FONT_FAMILY, size=11),
            text_color=TEXT_SECONDARY,
            anchor="w",
        ).grid(row=1, column=0, columnspan=2, sticky="w", padx=16, pady=(0, 8))

        self.entry_key = ctk.CTkEntry(
            act_card,
            placeholder_text="ND-PRO-XXXX-XXXX-XXXX",
            height=40,
            corner_radius=10,
            fg_color=INPUT_BG,
            border_color=BORDER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(family=MONO_FAMILY, size=14, weight="bold"),
        )
        self.entry_key.grid(row=2, column=0, sticky="ew", padx=(16, 8), pady=(0, 6))
        self.entry_key.bind("<KeyRelease>", self._on_key_release)
        self.entry_key.bind("<Return>", lambda _e: self._on_activate_clicked())

        self.btn_activate = ctk.CTkButton(
            act_card,
            text="Activer",
            width=128,
            height=40,
            corner_radius=10,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color=TEXT_WHITE,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
            command=self._on_activate_clicked,
        )
        self.btn_activate.grid(row=2, column=1, padx=(0, 16), pady=(0, 6))

        self.lbl_feedback = ctk.CTkLabel(
            act_card,
            text="",
            font=ctk.CTkFont(family=FONT_FAMILY, size=11),
            text_color=TEXT_SECONDARY,
            anchor="w",
            justify="left",
            wraplength=710,
        )
        self.lbl_feedback.grid(row=3, column=0, columnspan=2, sticky="w", padx=16, pady=(2, 12))

        # Section Catalogue des 4 offres + toggle Mensuel / Annuel (-17 %)
        offers_card = ctk.CTkFrame(
            self.scroll,
            fg_color=CARD_BG,
            corner_radius=12,
            border_width=1,
            border_color=BORDER,
        )
        offers_card.pack(fill="x", padx=20, pady=(0, 16))

        offers_head = ctk.CTkFrame(offers_card, fg_color="transparent")
        offers_head.pack(fill="x", padx=16, pady=(12, 10))
        offers_head.grid_columnconfigure(0, weight=1)

        offers_titles = ctk.CTkFrame(offers_head, fg_color="transparent")
        offers_titles.grid(row=0, column=0, sticky="w")

        ctk.CTkLabel(
            offers_titles,
            text="Choisir une offre NetDrop Pro",
            font=ctk.CTkFont(family=FONT_FAMILY, size=14, weight="bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        ).pack(fill="x")

        ctk.CTkLabel(
            offers_titles,
            text="Sélectionnez une formule ci-dessous puis choisissez votre moyen de paiement.",
            font=ctk.CTkFont(family=FONT_FAMILY, size=11),
            text_color=TEXT_SECONDARY,
            anchor="w",
        ).pack(fill="x", pady=(2, 0))

        self.billing_toggle = ctk.CTkFrame(
            offers_head,
            fg_color=INPUT_BG,
            corner_radius=9,
            border_width=1,
            border_color=BORDER,
        )
        self.billing_toggle.grid(row=0, column=1, sticky="e", padx=(12, 0))

        self.btn_billing_monthly = ctk.CTkButton(
            self.billing_toggle,
            text="Mensuel",
            width=82,
            height=30,
            corner_radius=7,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color=TEXT_WHITE,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            command=lambda: self._set_billing_cycle("monthly"),
        )
        self.btn_billing_monthly.pack(side="left", padx=2, pady=2)

        self.btn_billing_annual = ctk.CTkButton(
            self.billing_toggle,
            text="Annuel (-17 %)",
            width=112,
            height=30,
            corner_radius=7,
            fg_color="transparent",
            hover_color=HOVER_BG,
            text_color=TEXT_SECONDARY,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            command=lambda: self._set_billing_cycle("annual"),
        )
        self.btn_billing_annual.pack(side="left", padx=(0, 2), pady=2)

        self.offers_grid = ctk.CTkFrame(offers_card, fg_color="transparent")
        self.offers_grid.pack(fill="x", padx=14, pady=(0, 10))
        self.offers_grid.grid_columnconfigure(0, weight=1)
        self._offers_row1 = ctk.CTkFrame(self.offers_grid, fg_color="transparent", width=1, height=1)
        self._offers_row1.pack(fill="x", expand=True)
        self._offers_row2 = ctk.CTkFrame(self.offers_grid, fg_color="transparent", width=1, height=1)
        self._offers_row2.pack(fill="x", expand=True)

        # Boutons de paiement
        self.payments_frame = ctk.CTkFrame(offers_card, fg_color="transparent")
        self.payments_frame.pack(fill="x", padx=16, pady=(2, 14))

        self.btn_buy_whatsapp = ctk.CTkButton(
            self.payments_frame,
            text="Commander via WhatsApp (Gabon & International)",
            height=40,
            corner_radius=10,
            fg_color=GREEN,
            hover_color=GREEN_HOVER,
            text_color=TEXT_WHITE,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=self._on_buy_whatsapp,
        )
        self.btn_buy_whatsapp.pack(side="left", fill="x", expand=True, padx=(0, 6))

        self.btn_buy_singpay = ctk.CTkButton(
            self.payments_frame,
            text="Payer avec SingPay",
            height=40,
            width=155,
            corner_radius=10,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color=TEXT_WHITE,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=lambda: self._on_buy_whatsapp(note="SingPay"),
        )

        self.btn_buy_lemonsqueezy = ctk.CTkButton(
            self.payments_frame,
            text="Carte bancaire (Lemon Squeezy)",
            height=40,
            width=195,
            corner_radius=10,
            fg_color=CARD_ALT,
            hover_color=HOVER_BG,
            border_width=1,
            border_color=BORDER_HOVER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=lambda: self._on_buy_whatsapp(note="Lemon Squeezy"),
        )

        self.lbl_payment_hint = ctk.CTkLabel(
            offers_card,
            text="",
            font=ctk.CTkFont(family=FONT_FAMILY, size=12),
            text_color="#94A3B8",
            anchor="w",
            justify="left",
            wraplength=820,
        )
        self.lbl_payment_hint.pack(fill="x", padx=16, pady=(0, 18))

        # Espace respirant >= 20 px en bas du scroll pour ne jamais couper le texte d'aide
        ctk.CTkFrame(self.scroll, fg_color="transparent", height=22).pack(fill="x")

    def _on_key_release(self, event: Any) -> None:
        if self._formatting_key:
            return
        if getattr(event, "keysym", "") in ("Left", "Right", "Up", "Down", "Shift_L", "Shift_R", "Control_L", "Control_R", "Tab"):
            return
        if getattr(event, "keysym", "") == "BackSpace":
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

    def _update_billing_toggle_style(self) -> None:
        is_annual = self._billing_cycle == "annual"
        self.btn_billing_monthly.configure(
            fg_color="transparent" if is_annual else ACCENT,
            hover_color=HOVER_BG if is_annual else ACCENT_HOVER,
            text_color=TEXT_SECONDARY if is_annual else TEXT_WHITE,
        )
        self.btn_billing_annual.configure(
            fg_color=ACCENT if is_annual else "transparent",
            hover_color=ACCENT_HOVER if is_annual else HOVER_BG,
            text_color=TEXT_WHITE if is_annual else TEXT_SECONDARY,
        )

    def _set_billing_cycle(self, cycle: str) -> None:
        target = "annual" if cycle == "annual" else "monthly"
        if target == self._billing_cycle:
            return
        self._billing_cycle = target
        plan_map = {
            "monthly": {
                "starter_annual": "starter_monthly",
                "plus_annual": "plus_monthly",
                "enterprise_annual": "business_monthly",
            },
            "annual": {
                "starter_monthly": "starter_annual",
                "plus_monthly": "plus_annual",
                "business_monthly": "enterprise_annual",
            },
        }
        self._selected_plan = plan_map[target].get(self._selected_plan, self._selected_plan)
        self._update_billing_toggle_style()
        self._rebuild_offers_grid(self._raw_offers or [dict(o) for o in DEFAULT_OFFERS])
        self._update_whatsapp_button()

    def _build_display_offers(self, raw_offers: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not raw_offers:
            raw_offers = [dict(o) for o in DEFAULT_OFFERS]
        ent_offer = next((o for o in raw_offers if str(o.get("plan") or "") == "enterprise_annual"), {})
        is_annual = self._billing_cycle == "annual"
        display: list[dict[str, Any]] = []

        bullets_map: dict[str, list[str]] = {
            "starter_monthly": [
                "✓ Transferts P2P & vidéos HD/4K illimités",
                "✓ Navigateur anti-pub + Carte 3D simple",
                "✓ 1 appareil (PC ou téléphone)",
            ],
            "plus_monthly": [
                "✓ Tout Essentiel inclus",
                "✓ GPS 3D avec trafic en direct & routes bis",
                "✓ 2 appareils (ex. 1 PC + 1 téléphone)",
            ],
            "business_monthly": [
                "✓ P2P, vidéos HD/4K & navigateur anti-pub",
                "✓ Jusqu'à 15 postes inclus",
                "✓ Idéal équipes, studios et cybercafés",
            ],
            "fleet_monthly": [
                "✓ GPS 3D trafic en direct (50 trajets/jour)",
                "✓ Alertes communautaires en temps réel",
                "✓ 1 appareil par véhicule (dès 5 véhicules)",
            ],
        }
        footnotes_map: dict[str, str] = {
            "starter_monthly": "+750 FCFA/mois par appareil supplémentaire",
            "plus_monthly": "Trafic en direct actif sur 1 téléphone à la fois",
            "business_monthly": "+500 FCFA/mois (+5 000 FCFA/an) par poste supplémentaire",
            "fleet_monthly": "Tarif sur devis WhatsApp selon la taille de la flotte",
        }

        for raw in raw_offers:
            plan = str(raw.get("plan") or "")
            if plan == "enterprise_annual":
                continue
            cur = str(raw.get("currency") or "FCFA")
            max_dev = int(raw.get("max_devices") or 1)
            dev_note = str(raw.get("device_note") or (f"{max_dev} appareil" if max_dev == 1 else f"Jusqu'à {max_dev} appareils"))
            bullets = list(bullets_map.get(plan, [f"✓ {dev_note}"]))
            footnote = footnotes_map.get(plan, str(raw.get("extra_device_note") or raw.get("traffic_note") or "").strip())

            if is_annual and plan == "starter_monthly" and raw.get("annual_price"):
                price = int(raw["annual_price"])
                display.append({
                    **raw,
                    "plan": "starter_annual",
                    "label": "Essentiel Annuel",
                    "price": price,
                    "currency": cur,
                    "duration_days": 365,
                    "period_unit": "/ an",
                    "highlighted": False,
                    "badge": "-17 %",
                    "bullets": bullets,
                    "footnote": footnote,
                })
            elif is_annual and plan == "plus_monthly" and raw.get("annual_price"):
                price = int(raw["annual_price"])
                display.append({
                    **raw,
                    "plan": "plus_annual",
                    "label": "Plus Annuel",
                    "price": price,
                    "currency": cur,
                    "duration_days": 365,
                    "period_unit": "/ an",
                    "highlighted": True,
                    "badge": "Populaire • -17 %",
                    "bullets": bullets,
                    "footnote": footnote,
                })
            elif is_annual and plan == "business_monthly":
                price = int(ent_offer.get("price") or raw.get("annual_price") or 90000)
                display.append({
                    **raw,
                    "plan": "enterprise_annual",
                    "label": "Bureau / Cyber Annuel",
                    "price": price,
                    "currency": cur,
                    "duration_days": 365,
                    "period_unit": "/ an",
                    "highlighted": True,
                    "badge": "Meilleure valeur",
                    "bullets": bullets,
                    "footnote": footnote,
                })
            elif plan == "fleet_monthly":
                display.append({
                    **raw,
                    "plan": "fleet_monthly",
                    "label": str(raw.get("label") or "Flotte"),
                    "price": int(raw.get("price") or 0),
                    "currency": cur,
                    "duration_days": int(raw.get("duration_days") or 30),
                    "period_unit": "/ mois",
                    "is_fleet": True,
                    "bullets": bullets,
                    "footnote": footnote,
                })
            else:
                dur = raw.get("duration_days")
                unit = "/ an" if dur == 365 else "/ mois"
                display.append({
                    **raw,
                    "plan": plan,
                    "label": str(raw.get("label") or plan),
                    "price": int(raw.get("price") or 0),
                    "currency": cur,
                    "duration_days": dur,
                    "period_unit": unit,
                    "bullets": bullets,
                    "footnote": footnote,
                })
        return display

    def _update_whatsapp_button(self) -> None:
        offer = self._offer_data.get(self._selected_plan)
        if not offer:
            return
        lbl = str(offer.get("label") or self._selected_plan)
        pnum = int(offer.get("price") or 0)
        price = _format_price_fcfa(pnum, str(offer.get("currency") or "FCFA"))
        unit = str(offer.get("period_unit") or ("/ an" if offer.get("duration_days") == 365 else "/ mois"))
        eur = format_eur_approx(pnum)
        if offer.get("is_fleet"):
            self.btn_buy_whatsapp.configure(text=f"Commander {lbl} (dès {price} {unit} • {eur}) — WhatsApp")
        else:
            self.btn_buy_whatsapp.configure(text=f"Commander {lbl} ({price} {unit} • {eur}) — WhatsApp")

    def _rebuild_offers_grid(self, offers: list[dict[str, Any]]) -> None:
        for container in (self._offers_row1, self._offers_row2):
            for w in container.winfo_children():
                w.destroy()
        self._offer_cards.clear()
        self._offer_title_labels.clear()
        self._offer_badge_labels.clear()
        self._offer_data.clear()

        self._raw_offers = [dict(o) for o in (offers or DEFAULT_OFFERS)]
        display_offers = self._build_display_offers(self._raw_offers)
        self._update_billing_toggle_style()

        if not any(o.get("plan") == self._selected_plan for o in display_offers):
            self._selected_plan = str(display_offers[0].get("plan") or "plus_monthly")

        # Grille propre 2 × 2 (Essentiel, Plus / Bureau / Cyber, Flotte)
        row1_offers = display_offers[:2]
        row2_offers = display_offers[2:4]

        for col in range(max(1, len(row1_offers))):
            self._offers_row1.grid_columnconfigure(col, weight=1, uniform="offers_r1")
        for col in range(max(1, len(row2_offers))):
            self._offers_row2.grid_columnconfigure(col, weight=1, uniform="offers_r2")

        if row2_offers:
            if not self._offers_row2.winfo_manager():
                self._offers_row2.pack(fill="x", expand=True)
        else:
            self._offers_row2.pack_forget()

        for row_parent, row_items in ((self._offers_row1, row1_offers), (self._offers_row2, row2_offers)):
            for c, offer in enumerate(row_items):
                plan = str(offer.get("plan") or "")
                self._offer_data[plan] = offer
                is_hl = bool(offer.get("highlighted"))
                badge = str(offer.get("badge") or "")
                is_sel = plan == self._selected_plan

                card = ctk.CTkFrame(
                    row_parent,
                    fg_color=ACCENT_SUBTLE if is_sel else CARD_ALT,
                    corner_radius=12,
                    border_width=2 if is_sel else 1,
                    border_color=ACCENT if is_sel else (BORDER_HOVER if is_hl else BORDER),
                    cursor="hand2",
                )
                card.grid(row=0, column=c, sticky="nsew", padx=6, pady=6)
                self._offer_cards[plan] = card

                inner = ctk.CTkFrame(card, fg_color="transparent")
                inner.pack(fill="both", expand=True, padx=18, pady=16)

                clickable_widgets: list[Any] = [card, inner]

                if badge:
                    # Badge sur une ligne dédiée au-dessus du titre : zéro chevauchement quel que soit le DPI Windows
                    lbl_b = ctk.CTkLabel(
                        inner,
                        text=badge,
                        font=ctk.CTkFont(family=FONT_FAMILY, size=10, weight="bold"),
                        text_color=CYAN if plan == "enterprise_annual" else TEXT_WHITE,
                        fg_color=ACCENT if plan in ("plus_monthly", "plus_annual") else "#1E3A5F",
                        corner_radius=6,
                        padx=9,
                        pady=3,
                    )
                    lbl_b.pack(anchor="w", pady=(0, 6))
                    self._offer_badge_labels[plan] = lbl_b
                    clickable_widgets.append(lbl_b)

                lbl_name = ctk.CTkLabel(
                    inner,
                    text=str(offer.get("label") or plan),
                    font=ctk.CTkFont(family=FONT_FAMILY, size=17, weight="bold"),
                    text_color="#FFFFFF",
                    anchor="w",
                )
                lbl_name.pack(fill="x", pady=(0, 2))
                self._offer_title_labels[plan] = lbl_name
                clickable_widgets.append(lbl_name)

                price_num = int(offer.get("price") or 0)
                cur = str(offer.get("currency") or "FCFA")
                unit = str(offer.get("period_unit") or ("/ an" if offer.get("duration_days") == 365 else "/ mois"))
                price_str = _format_price_fcfa(price_num, cur)
                eur_str = format_eur_approx(price_num)
                if offer.get("is_fleet"):
                    price_display = f"dès {price_str} / mois"
                    sub_price = (
                        f"{eur_str} / véhicule / mois • facturation mensuelle"
                        if self._billing_cycle == "annual"
                        else f"{eur_str} / véhicule / mois"
                    )
                else:
                    price_display = f"{price_str} {unit}"
                    sub_price = f"{eur_str} {unit}"

                lbl_price = ctk.CTkLabel(
                    inner,
                    text=price_display,
                    font=ctk.CTkFont(family=FONT_FAMILY, size=22, weight="bold"),
                    text_color=ACCENT if is_sel else "#FFFFFF",
                    anchor="w",
                )
                lbl_price.pack(fill="x", pady=(6, 0))
                clickable_widgets.append(lbl_price)

                lbl_eur = ctk.CTkLabel(
                    inner,
                    text=sub_price,
                    font=ctk.CTkFont(family=FONT_FAMILY, size=13),
                    text_color="#94A3B8",
                    anchor="w",
                )
                lbl_eur.pack(fill="x", pady=(2, 10))
                clickable_widgets.append(lbl_eur)

                for bullet in offer.get("bullets") or []:
                    lbl_bul = ctk.CTkLabel(
                        inner,
                        text=str(bullet),
                        font=ctk.CTkFont(family=FONT_FAMILY, size=14),
                        text_color="#E2E8F0",
                        anchor="w",
                        justify="left",
                        wraplength=360,
                    )
                    lbl_bul.pack(fill="x", pady=3)
                    clickable_widgets.append(lbl_bul)

                footnote = str(offer.get("footnote") or "").strip()
                if footnote:
                    sep = ctk.CTkFrame(inner, height=1, fg_color=BORDER)
                    sep.pack(fill="x", pady=(10, 8))
                    lbl_foot = ctk.CTkLabel(
                        inner,
                        text=footnote,
                        font=ctk.CTkFont(family=FONT_FAMILY, size=12),
                        text_color="#94A3B8",
                        anchor="w",
                        justify="left",
                        wraplength=360,
                    )
                    lbl_foot.pack(fill="x")
                    clickable_widgets.extend([sep, lbl_foot])

                for w in clickable_widgets:
                    w.bind("<Button-1>", lambda _e, pl=plan: self._select_plan(pl))

    def _select_plan(self, plan: str) -> None:
        self._selected_plan = plan
        self._rebuild_offers_grid(self._raw_offers or [dict(o) for o in DEFAULT_OFFERS])
        self._update_whatsapp_button()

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
            self.btn_deactivate.pack(side="left")
            if status.get("offline_grace"):
                self.lbl_offline_badge.configure(text=f"Mode hors ligne ({int(status.get('offline_grace_hours_left') or 0)} h restantes)")
                self.lbl_offline_badge.grid(row=0, column=1, sticky="w", padx=(8, 0))
            else:
                self.lbl_offline_badge.grid_forget()
        elif tier == "trial":
            days = int(status.get("trial_days_left") or 1)
            self.lbl_status_badge.configure(text=f"Essai Pro : {days} j restant{'s' if days > 1 else ''}", fg_color=ACCENT)
            self.lbl_offline_badge.grid_forget()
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
            self.lbl_offline_badge.grid_forget()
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

            self.gauges_frame.pack(fill="x", padx=16, pady=(2, 6), before=self.lbl_status_id)

        self._rebuild_offers_grid(list(status.get("offers") or DEFAULT_OFFERS))
        self._update_whatsapp_button()

        pm = status.get("payment_methods") or {}
        if pm.get("singpay"):
            self.btn_buy_singpay.pack(side="left", padx=(0, 6))
        else:
            self.btn_buy_singpay.pack_forget()
        if pm.get("lemonsqueezy"):
            self.btn_buy_lemonsqueezy.pack(side="left")
        else:
            self.btn_buy_lemonsqueezy.pack_forget()

        pay_note = "Gabon : Airtel Money / Moov Money via WhatsApp • International & hors Gabon : contactez-nous sur WhatsApp pour activer votre accès"
        if status.get("support_whatsapp"):
            self.lbl_payment_hint.configure(
                text=f"{pay_note}\nAprès paiement, vous recevrez une clé ND-PRO-XXXX-XXXX-XXXX à coller ci-dessus."
            )
        else:
            self.lbl_payment_hint.configure(
                text=f"{pay_note}\nLe contact WhatsApp se chargera dès la connexion au serveur."
            )

    def _set_busy(self, busy: bool, status_text: str = "", color: str = TEXT_SECONDARY) -> None:
        self._busy = busy
        state = "disabled" if busy else "normal"
        self.btn_activate.configure(state=state)
        self.btn_refresh.configure(state=state)
        self.btn_deactivate.configure(state=state)
        if status_text:
            self.lbl_feedback.configure(text=status_text, text_color=color)

    def _schedule_wake_hint(self) -> None:
        self._cancel_wake_timer()

        def _hint() -> None:
            if self._busy and self.winfo_exists():
                self.lbl_feedback.configure(
                    text="Serveur en cours de réveil… patientez encore quelques secondes (jusqu'à 60 s).",
                    text_color=ORANGE,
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
            self.lbl_feedback.configure(text="Veuillez saisir votre clé d'activation.", text_color=ORANGE)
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
            self.lbl_feedback.configure(text=str(res.get("message") or "Licence activée !"), text_color=GREEN)
            self.refresh_view()
            self._notify_parent()
        else:
            self.lbl_feedback.configure(text=str(res.get("message") or "Activation refusée."), text_color=RED)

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
            self.lbl_feedback.configure(
                text=str(chk_res.get("message") or cfg_res.get("message") or "Mode hors ligne."),
                text_color=ORANGE,
            )
        elif not chk_res.get("ok"):
            self.lbl_feedback.configure(text=str(chk_res.get("message") or "Statut mis à jour."), text_color=RED)
        else:
            self.lbl_feedback.configure(text="Statut et offres à jour ✓", text_color=GREEN)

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
            self.lbl_feedback.configure(text=str(res.get("message") or "Appareil désactivé."), text_color=GREEN)
            self.refresh_view()
            self._notify_parent()
        else:
            self.lbl_feedback.configure(text=str(res.get("message") or "Échec de la désactivation."), text_color=RED)

    def _on_buy_whatsapp(self, note: str = "") -> None:
        offer = self._offer_data.get(self._selected_plan) or DEFAULT_OFFERS[1]
        url = self.license_manager.build_whatsapp_purchase_url(offer)
        if not url:
            messagebox.showinfo(
                "Commande NetDrop Pro",
                "Le contact de paiement n'est pas encore chargé.\n"
                "Vérifiez votre connexion internet et cliquez sur « Actualiser le statut ».",
                parent=self,
            )
            return
        try:
            webbrowser.open(url)
            if note:
                self.lbl_feedback.configure(
                    text=f"Demande ouverte pour {offer.get('label')} ({note}). Collez la clé reçue ci-dessus.",
                    text_color=CYAN,
                )
        except Exception as exc:
            messagebox.showerror("Erreur d'ouverture", str(exc), parent=self)
