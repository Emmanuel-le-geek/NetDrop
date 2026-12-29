"""Palette UI/UX commune (Linear / Raycast / Arc / LocalSend) & icônes vectorielles Lucide pour NetDrop.

Toutes les icônes sont dessinées en supersampling 4× avec Pillow (anti-aliasing LANCZOS),
sans dépendance externe et sans emoji dépendant de la police système.
"""

from __future__ import annotations

import math
import os
import sys
import tkinter as tk
from pathlib import Path
from typing import Any, Callable, Optional

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageFilter

# ---------------------------------------------------------------------------
# Palette commune PC / Mac / Android (Windows 11 Depth / Glass 3D Dark)
# ---------------------------------------------------------------------------
BG_DARK = "#0A0F1C"
SURFACE = "#131C2E"
SIDEBAR_BG = "#0E1525"
CARD_BG = "#131C2E"
CARD_TOP = "#101828"
CARD_BOTTOM = "#0A0F1C"
CARD_ALT = "#182236"
HOVER_BG = "#1E2B44"
INPUT_BG = "#0D1422"
BORDER = "#1F2D46"
BORDER_HOVER = "#2D4369"
BORDER_LIGHT_TOP = "#2D4369"
BORDER_DARK_BOT = "#060911"
SCROLLBAR = "#243047"
SCROLLBAR_HOVER = "#334155"

ACCENT = "#2563EB"
ACCENT_LIGHT = "#3B82F6"
ACCENT_HOVER = "#3B82F6"
ACCENT_SUBTLE = "#152340"
CYAN = "#38BDF8"

GREEN = "#10B981"
GREEN_LIGHT = "#34D399"
GREEN_HOVER = "#059669"
GREEN_SUBTLE = "#0D2820"

RED = "#EF4444"
RED_HOVER = "#DC2626"
RED_SUBTLE = "#2B1418"

ORANGE = "#F59E0B"
ORANGE_LIGHT = "#FBBF24"
ORANGE_SUBTLE = "#2A1F0D"

GRAY = "#64748B"
PURPLE = "#8B5CF6"
PURPLE_LIGHT = "#A78BFA"
PURPLE_SUBTLE = "#1F1938"

TEXT_PRIMARY = "#F1F5F9"
TEXT_SECONDARY = "#94A3B8"
TEXT_MUTED = "#64748B"
TEXT_WHITE = "#FFFFFF"

# Dégradés sémantiques colorés (début, fin) pour les icônes dynamiques
ICON_GRADIENTS: dict[str, tuple[str, str]] = {
    "send": ("#60A5FA", "#2563EB"),
    "smartphone": ("#38BDF8", "#6366F1"),
    "download": ("#60A5FA", "#2563EB"),
    "upload": ("#38BDF8", "#3B82F6"),
    "globe": ("#38BDF8", "#6366F1"),
    "folder": ("#FBBF24", "#F59E0B"),
    "monitor": ("#60A5FA", "#6366F1"),
    "settings": ("#94A3B8", "#64748B"),
    "radar": ("#38BDF8", "#10B981"),
    "shield": ("#34D399", "#10B981"),
    "shield_off": ("#94A3B8", "#64748B"),
    "incognito": ("#A78BFA", "#7C3AED"),
    "lock": ("#34D399", "#10B981"),
    "alert": ("#FBBF24", "#EF4444"),
    "star_filled": ("#FDE047", "#F59E0B"),
    "video": ("#60A5FA", "#6366F1"),
    "music": ("#A78BFA", "#EC4899"),
    "archive": ("#FBBF24", "#F97316"),
    "file": ("#60A5FA", "#38BDF8"),
    "hard_drive": ("#38BDF8", "#3B82F6"),
    "zap": ("#FBBF24", "#38BDF8"),
    "update": ("#60A5FA", "#2563EB"),
    "check": ("#34D399", "#10B981"),
    "crown": ("#FDE047", "#F59E0B"),
    "pin": ("#60A5FA", "#3B82F6"),
}

def _resolve_ui_font_family() -> str:
    if sys.platform == "win32":
        windir = os.environ.get("WINDIR") or r"C:\Windows"
        if (Path(windir) / "Fonts" / "SegUIVar.ttf").is_file():
            return "Segoe UI Variable"
        return "Segoe UI"
    if sys.platform == "darwin":
        return "SF Pro Display"
    return "Helvetica"


FONT_FAMILY = _resolve_ui_font_family()
MONO_FAMILY = "Consolas" if sys.platform == "win32" else ("SF Mono" if sys.platform == "darwin" else "monospace")

# Cache des images : _PIL_CACHE indépendant du root Tk.
# Chaque CTkImage est léger et créé frais pour éviter tout TclError `pyimageN doesn't exist`
# si plusieurs fenêtres racines Tk sont créées/détruites dans le même processus.
_PIL_CACHE: dict[tuple[str, int, str, str, bool, int], Image.Image] = {}
_GRADIENT_CACHE: dict[tuple[int, str, str], Image.Image] = {}


def _resource_path(relative_path: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / relative_path


def _hex_to_rgba(color: str, alpha: int = 255) -> tuple[int, int, int, int]:
    c = (color or "#F1F5F9").strip().lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    if len(c) != 6:
        return (241, 245, 249, alpha)
    return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16), alpha)


def _draw_rounded_line(
    draw: ImageDraw.ImageDraw,
    pts: list[tuple[float, float]],
    color: tuple[int, int, int, int],
    width: int,
    closed: bool = False,
) -> None:
    if len(pts) < 2:
        return
    all_pts = list(pts) + ([pts[0]] if closed else [])
    for i in range(len(all_pts) - 1):
        draw.line([all_pts[i], all_pts[i + 1]], fill=color, width=width)
    r = width / 2.0
    for x, y in all_pts:
        draw.ellipse([x - r, y - r, x + r, y + r], fill=color)


def _arc_points(cx: float, cy: float, rx: float, ry: float, start_deg: float, end_deg: float, steps: int = 24) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for i in range(steps + 1):
        ang = math.radians(start_deg + (end_deg - start_deg) * (i / steps))
        pts.append((cx + rx * math.cos(ang), cy + ry * math.sin(ang)))
    return pts


def _draw_vector_icon(name: str, px: int, color: str) -> Image.Image:
    """Dessine une icône style Lucide sur un canevas 24×24 mis à l'échelle (supersampling)."""
    img = Image.new("RGBA", (px, px), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    s = px / 24.0
    w = max(2, int(round(1.9 * s)))
    col = _hex_to_rgba(color)

    def p(x: float, y: float) -> tuple[float, float]:
        return (x * s, y * s)

    def line(pts: list[tuple[float, float]], closed: bool = False, lw: Optional[int] = None) -> None:
        _draw_rounded_line(d, [p(x, y) for x, y in pts], col, lw or w, closed=closed)

    def rect(x1: float, y1: float, x2: float, y2: float, r: float = 2.0, fill: Optional[tuple[int, int, int, int]] = None) -> None:
        d.rounded_rectangle([x1 * s, y1 * s, x2 * s, y2 * s], radius=r * s, outline=col, width=w, fill=fill)

    def circle(cx: float, cy: float, r: float, fill: Optional[tuple[int, int, int, int]] = None, outline: bool = True) -> None:
        d.ellipse(
            [(cx - r) * s, (cy - r) * s, (cx + r) * s, (cy + r) * s],
            outline=col if outline else None,
            width=w if outline else 0,
            fill=fill,
        )

    if name == "logo":
        logo_path = _resource_path("assets/netdrop.png")
        if logo_path.is_file():
            try:
                loaded = Image.open(logo_path).convert("RGBA")
                return loaded.resize((px, px), Image.LANCZOS)
            except Exception:
                pass
        # Fallback vectoriel si assets/netdrop.png absent
        acc = _hex_to_rgba(ACCENT)
        d.rounded_rectangle([1.5 * s, 1.5 * s, 22.5 * s, 22.5 * s], radius=5.5 * s, fill=_hex_to_rgba(CARD_ALT), outline=acc, width=w)
        _draw_rounded_line(d, [p(6.5, 9.5), p(17.5, 9.5), p(14, 6.2)], acc, max(2, int(round(2.1 * s))))
        _draw_rounded_line(d, [p(17.5, 14.5), p(6.5, 14.5), p(10, 17.8)], _hex_to_rgba(CYAN), max(2, int(round(2.1 * s))))
        return img

    if name == "send":
        line([(21, 3), (10, 14)])
        line([(21, 3), (14.5, 21), (10.5, 13.5), (3, 9.5)], closed=True)
    elif name == "smartphone":
        rect(6.5, 2.5, 17.5, 21.5, r=2.4)
        d.ellipse([11 * s, 17.2 * s, 13 * s, 19.2 * s], fill=col)
    elif name == "download":
        line([(12, 3.5), (12, 15)])
        line([(7.2, 10.5), (12, 15.3), (16.8, 10.5)])
        line([(4, 16.5), (4, 19.2), (5, 20), (19, 20), (20, 19.2), (20, 16.5)])
    elif name == "upload":
        line([(12, 15.5), (12, 4)])
        line([(7.2, 8.8), (12, 4), (16.8, 8.8)])
        line([(4, 16.5), (4, 19.2), (5, 20), (19, 20), (20, 19.2), (20, 16.5)])
    elif name == "globe":
        circle(12, 12, 9.2)
        d.ellipse([8.3 * s, 2.8 * s, 15.7 * s, 21.2 * s], outline=col, width=w)
        line([(3.0, 12), (21.0, 12)])
        line([(4.2, 7.6), (19.8, 7.6)], lw=max(1, int(round(1.4 * s))))
        line([(4.2, 16.4), (19.8, 16.4)], lw=max(1, int(round(1.4 * s))))
    elif name == "folder":
        line([(3, 7), (3, 18.5), (4.5, 20), (19.5, 20), (21, 18.5), (21, 8.5), (19.5, 7), (11.5, 7), (9.5, 4.5), (4.5, 4.5), (3, 6)], closed=True)
    elif name == "monitor":
        rect(2.5, 3.5, 21.5, 16.2, r=2.0)
        line([(8, 20.5), (16, 20.5)])
        line([(12, 16.2), (12, 20.5)])
    elif name == "settings":
        circle(12, 12, 3.1)
        circle(12, 12, 6.8)
        for ang_deg in range(0, 360, 45):
            a = math.radians(ang_deg)
            line([(12 + 6.8 * math.cos(a), 12 + 6.8 * math.sin(a)), (12 + 9.4 * math.cos(a), 12 + 9.4 * math.sin(a))])
    elif name == "file":
        line([(6, 3), (14, 3), (19, 8), (19, 20), (18, 21), (6, 21), (5, 20), (5, 4)], closed=True)
        line([(14, 3), (14, 8.2), (19, 8.2)])
        line([(8.5, 13), (15.5, 13)], lw=max(1, int(round(1.5 * s))))
        line([(8.5, 16.6), (13.5, 16.6)], lw=max(1, int(round(1.5 * s))))
    elif name == "hard_drive":
        line([(3, 13), (5.6, 5.5), (7.2, 4.5), (16.8, 4.5), (18.4, 5.5), (21, 13)])
        rect(3, 13, 21, 20, r=2.0)
        d.ellipse([6.2 * s, 15.6 * s, 8.0 * s, 17.4 * s], fill=col)
        d.ellipse([9.8 * s, 15.6 * s, 11.6 * s, 17.4 * s], fill=col)
    elif name == "shield":
        line([(12, 2.5), (20, 5.6), (20, 11.4), (17.5, 17.0), (12, 21.5), (6.5, 17.0), (4, 11.4), (4, 5.6)], closed=True)
        line([(9.0, 12.2), (11.2, 14.4), (15.4, 9.8)])
    elif name == "shield_off":
        line([(12, 2.5), (20, 5.6), (20, 11.4), (17.5, 17.0), (12, 21.5), (6.5, 17.0), (4, 11.4), (4, 5.6)], closed=True)
        line([(4.2, 4.2), (19.8, 19.8)])
    elif name == "incognito":
        line([(3, 11.5), (21, 11.5)])
        line([(6, 11.5), (7.8, 5.2), (12, 6.2), (16.2, 5.2), (18, 11.5)])
        circle(8.2, 16.5, 2.7)
        circle(15.8, 16.5, 2.7)
        line([(10.9, 16.3), (13.1, 16.3)])
    elif name == "clock":
        circle(12, 12, 9.2)
        line([(12, 6.8), (12, 12.2), (15.8, 14.2)])
    elif name == "maximize":
        line([(4, 9), (4, 4), (9, 4)])
        line([(15, 4), (20, 4), (20, 9)])
        line([(20, 15), (20, 20), (15, 20)])
        line([(9, 20), (4, 20), (4, 15)])
    elif name == "lock":
        rect(5, 11, 19, 20.5, r=2.0)
        arc = _arc_points(12, 10.5, 4.0, 5.0, 180, 360, 20)
        line(arc)
        d.ellipse([11.0 * s, 14.7 * s, 13.0 * s, 16.7 * s], fill=col)
    elif name == "alert":
        line([(12, 3.2), (21, 19.8), (3, 19.8)], closed=True)
        line([(12, 9.2), (12, 14.0)])
        d.ellipse([11.0 * s, 16.2 * s, 13.0 * s, 18.2 * s], fill=col)
    elif name == "star" or name == "star_filled":
        pts: list[tuple[float, float]] = []
        for i in range(10):
            ang = math.radians(-90 + i * 36)
            rad = 9.4 if i % 2 == 0 else 4.2
            pts.append((12 + rad * math.cos(ang), 12.3 + rad * math.sin(ang)))
        if name == "star_filled":
            d.polygon([p(x, y) for x, y in pts], fill=col, outline=col)
        else:
            line(pts, closed=True)
    elif name == "volume":
        line([(4, 9.5), (8.2, 9.5), (13, 5.2), (13, 18.8), (8.2, 14.5), (4, 14.5)], closed=True)
        line(_arc_points(13.2, 12, 3.6, 3.6, -55, 55, 14))
        line(_arc_points(13.2, 12, 6.8, 6.8, -50, 50, 16))
    elif name == "volume_x":
        line([(4, 9.5), (8.2, 9.5), (13, 5.2), (13, 18.8), (8.2, 14.5), (4, 14.5)], closed=True)
        line([(16, 9), (21, 15)])
        line([(21, 9), (16, 15)])
    elif name == "refresh":
        line(_arc_points(12, 12, 7.6, 7.6, 35, 315, 24))
        line([(16.2, 4.0), (19.0, 7.4), (14.8, 8.2)])
    elif name == "arrow_left":
        line([(19, 12), (5.5, 12)])
        line([(11, 6.5), (5.5, 12), (11, 17.5)])
    elif name == "arrow_right":
        line([(5, 12), (18.5, 12)])
        line([(13, 6.5), (18.5, 12), (13, 17.5)])
    elif name == "home":
        line([(3.5, 10.8), (12, 3.8), (20.5, 10.8)])
        line([(5.8, 9.8), (5.8, 20), (18.2, 20), (18.2, 9.8)])
        line([(10, 20), (10, 14), (14, 14), (14, 20)])
    elif name == "plus":
        line([(12, 5.2), (12, 18.8)])
        line([(5.2, 12), (18.8, 12)])
    elif name == "minus":
        line([(5.2, 12), (18.8, 12)])
    elif name == "x":
        line([(6.2, 6.2), (17.8, 17.8)])
        line([(17.8, 6.2), (6.2, 17.8)])
    elif name == "search":
        circle(10.8, 10.8, 6.4)
        line([(15.6, 15.6), (20.4, 20.4)])
    elif name == "radar":
        circle(12, 12, 9.0)
        circle(12, 12, 4.8)
        d.ellipse([10.5 * s, 10.5 * s, 13.5 * s, 13.5 * s], fill=col)
        line([(12, 12), (18.2, 5.8)])
    elif name == "zap":
        line([(13.2, 2.5), (4.5, 13.2), (11.5, 13.2), (10.5, 21.5), (19.5, 10.5), (12.5, 10.5)], closed=True)
    elif name == "video":
        rect(2.8, 5.5, 15.8, 18.5, r=2.0)
        line([(15.8, 9.8), (21.2, 6.8), (21.2, 17.2), (15.8, 14.2)], closed=True)
    elif name == "music":
        line([(9, 17.5), (9, 5.8), (19, 3.8), (19, 15.5)])
        circle(6.8, 17.8, 2.4)
        circle(16.8, 15.8, 2.4)
    elif name == "archive":
        rect(3, 4, 21, 8.2, r=1.4)
        line([(4.6, 8.2), (4.6, 19.2), (6, 20.5), (18, 20.5), (19.4, 19.2), (19.4, 8.2)])
        line([(9.5, 13), (14.5, 13)])
    elif name == "check":
        line([(4.8, 12.6), (9.8, 17.6), (19.4, 7.2)])
    elif name == "copy":
        rect(9, 9, 20, 20, r=2.0)
        line([(14.5, 9), (14.5, 5.2), (13.3, 4), (5.2, 4), (4, 5.2), (4, 14.8), (5.2, 16), (9, 16)])
    elif name == "trash":
        line([(4, 6.5), (20, 6.5)])
        line([(9, 6.5), (9, 4.2), (15, 4.2), (15, 6.5)])
        line([(6.2, 6.5), (7.2, 20), (16.8, 20), (17.8, 6.5)])
        line([(10.3, 10.5), (10.3, 16.5)], lw=max(1, int(round(1.5 * s))))
        line([(13.7, 10.5), (13.7, 16.5)], lw=max(1, int(round(1.5 * s))))
    elif name == "edit":
        line([(4, 20), (8.2, 19.2), (19.5, 7.8), (16.2, 4.5), (4.8, 15.8)], closed=True)
        line([(14.2, 6.5), (17.5, 9.8)], lw=max(1, int(round(1.5 * s))))
    elif name == "external":
        line([(14, 4), (20, 4), (20, 10)])
        line([(20, 4), (10.5, 13.5)])
        line([(17.5, 13.5), (17.5, 19), (16.2, 20), (5.2, 20), (4, 18.8), (4, 7.8), (5.2, 6.5), (10.5, 6.5)])
    elif name == "update":
        line([(12, 3.8), (12, 14.5)])
        line([(8, 10.5), (12, 14.5), (16, 10.5)])
        circle(12, 12, 9.2)
    elif name == "crown":
        line([(3.5, 17.5), (5.0, 8.0), (9.5, 12.0), (12.0, 6.0), (14.5, 12.0), (19.0, 8.0), (20.5, 17.5)], closed=True)
        line([(4.2, 19.8), (19.8, 19.8)], lw=max(1, int(round(1.6 * s))))
    elif name == "headphones":
        d.arc([3.2 * s, 3.2 * s, 20.8 * s, 20.8 * s], start=180, end=360, fill=col, width=w)
        rect(3.2, 12.4, 7.6, 19.6, r=1.8)
        rect(16.4, 12.4, 20.8, 19.6, r=1.8)
    elif name == "mail":
        rect(2.8, 5.2, 21.2, 18.8, r=2.0)
        line([(3.6, 6.4), (12.0, 12.8), (20.4, 6.4)])
    elif name == "pin":
        line([(14.5, 4.0), (20.0, 9.5)])
        line([(18.8, 8.3), (14.2, 12.9), (14.6, 16.0), (8.0, 9.4), (11.1, 9.8), (15.7, 5.2)], closed=True)
        line([(10.8, 13.2), (4.6, 19.4)])
    else:
        circle(12, 12, 7.5)

    return img


def _make_linear_gradient(px: int, start_hex: str, end_hex: str) -> Image.Image:
    key = (px, start_hex.upper(), end_hex.upper())
    cached = _GRADIENT_CACHE.get(key)
    if cached is not None:
        return cached
    c1 = _hex_to_rgba(start_hex)
    c2 = _hex_to_rgba(end_hex)
    grad = Image.new("RGBA", (px, px))
    pix = grad.load()
    denom = max(1, (px - 1) * 2)
    for y in range(px):
        for x in range(px):
            t = (x + y) / denom
            pix[x, y] = (
                int(c1[0] + (c2[0] - c1[0]) * t),
                int(c1[1] + (c2[1] - c1[1]) * t),
                int(c1[2] + (c2[2] - c1[2]) * t),
                255,
            )
    _GRADIENT_CACHE[key] = grad
    return grad


def get_pil_icon(
    name: str,
    size: int = 18,
    color: str = TEXT_PRIMARY,
    color_end: Optional[str] = None,
    glow: bool = False,
    rotation_deg: float = 0.0,
) -> Image.Image:
    rot_i = int(round(rotation_deg)) % 360
    end_key = (color_end or "").upper()
    key = (name, int(size), str(color).upper(), end_key, bool(glow), rot_i)
    cached = _PIL_CACHE.get(key)
    if cached is not None:
        return cached
    scale = 4 if size <= 48 else 2
    hi_px = max(24, int(size) * scale)
    if color_end and name != "logo":
        mask_img = _draw_vector_icon(name, hi_px, "#FFFFFF")
        alpha = mask_img.getchannel("A")
        grad = _make_linear_gradient(hi_px, color, color_end)
        hi = grad.copy()
        hi.putalpha(alpha)
    else:
        hi = _draw_vector_icon(name, hi_px, color)
    if glow and name != "logo":
        pad = max(2, hi_px // 8)
        canvas = Image.new("RGBA", (hi_px + pad * 2, hi_px + pad * 2), (0, 0, 0, 0))
        glow_layer = hi.copy()
        g_alpha = glow_layer.getchannel("A").point(lambda a: int(a * 0.55))
        glow_layer.putalpha(g_alpha)
        canvas.paste(glow_layer, (pad, pad), glow_layer)
        canvas = canvas.filter(ImageFilter.GaussianBlur(radius=max(1.5, hi_px * 0.08)))
        canvas.alpha_composite(hi, (pad, pad))
        hi = canvas
    if rot_i != 0:
        hi = hi.rotate(-rot_i, resample=Image.BICUBIC, expand=False)
    out = hi.resize((int(size), int(size)), Image.LANCZOS)
    _PIL_CACHE[key] = out
    return out


def get_icon(
    name: str,
    size: int = 18,
    color: str = TEXT_PRIMARY,
    color_end: Optional[str] = None,
    glow: bool = False,
    rotation_deg: float = 0.0,
) -> ctk.CTkImage:
    pil_img = get_pil_icon(
        name, size=size, color=color, color_end=color_end, glow=glow, rotation_deg=rotation_deg
    )
    return ctk.CTkImage(light_image=pil_img, dark_image=pil_img, size=(int(size), int(size)))


def get_accent_icon(name: str, size: int = 18, glow: bool = True, rotation_deg: float = 0.0) -> ctk.CTkImage:
    """Retourne une icône colorée avec le dégradé sémantique (et halo doux optionnel)."""
    start_c, end_c = ICON_GRADIENTS.get(name, (ACCENT_LIGHT, ACCENT_HOVER))
    return get_icon(name, size=size, color=start_c, color_end=end_c, glow=glow, rotation_deg=rotation_deg)


# ---------------------------------------------------------------------------
# Helpers Glass 3D / Neumorphic Dark (0 GPU dédié requis)
# ---------------------------------------------------------------------------
class GlassCard(ctk.CTkFrame):
    """Carte avec relief Glass 3D : fine lumière zénithale en haut et bordure basse profonde."""

    def __init__(self, master: Any, corner_radius: int = 14, fg_color: str = CARD_TOP, **kwargs: Any) -> None:
        kwargs.pop("border_width", None)
        kwargs.pop("border_color", None)
        super().__init__(
            master,
            fg_color=fg_color,
            corner_radius=corner_radius,
            border_width=1,
            border_color=BORDER,
            **kwargs,
        )
        # Fine lueur zénithale supérieure (1px) pour donner un relief 3D épuré
        self._top_highlight = tk.Frame(self, bg=BORDER_LIGHT_TOP, height=1, bd=0, highlightthickness=0)
        self._top_highlight.place(relx=0.0, rely=0.0, relwidth=0.92, x=corner_radius, y=0)


def make_3d_button_kwargs(
    active: bool = True,
    corner_radius: int = 10,
    height: int = 40,
) -> dict[str, Any]:
    """Paramètres visuels biseautés 3D pour boutons primaires (Envoyer, Télécharger, Démarrer)."""
    if active:
        return {
            "height": height,
            "corner_radius": corner_radius,
            "fg_color": ACCENT,
            "hover_color": ACCENT_HOVER,
            "border_width": 1,
            "border_color": ACCENT_LIGHT,
            "text_color": TEXT_WHITE,
        }
    return {
        "height": height,
        "corner_radius": corner_radius,
        "fg_color": BORDER,
        "hover_color": BORDER_HOVER,
        "border_width": 1,
        "border_color": BORDER_HOVER,
        "text_color": TEXT_MUTED,
    }


# ---------------------------------------------------------------------------
# Helpers pour les barres de défilement discrètes
# ---------------------------------------------------------------------------
def style_scrollable_frame(sf: Any) -> Any:
    """Applique des couleurs discrètes #243047 sur la barre de défilement d'un CTkScrollableFrame."""
    try:
        sf.configure(
            scrollbar_button_color=SCROLLBAR,
            scrollbar_button_hover_color=SCROLLBAR_HOVER,
            scrollbar_fg_color="transparent",
        )
    except Exception:
        pass
    return sf


def set_scrollbar_visible(sf: Any, visible: bool) -> None:
    """Masque ou affiche proprement la scrollbar d'un CTkScrollableFrame selon le contenu."""
    sb = getattr(sf, "_scrollbar", None)
    if sb is None:
        return
    try:
        if visible:
            if not sb.winfo_manager():
                sb.grid(row=1, column=1, sticky="ns")
        else:
            if sb.winfo_manager():
                sb.grid_remove()
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Zone de dépôt moderne avec bordure fine en pointillés
# ---------------------------------------------------------------------------
class DashedDropZone(ctk.CTkFrame):
    """Drop zone épurée avec bordure en pointillés redessinée proprement au redimensionnement."""

    def __init__(
        self,
        master: Any,
        title: str = "Glissez-déposez vos fichiers ici",
        subtitle: str = "Sélection multiple • 100 % P2P direct (SHA-256)",
        browse_text: str = "Parcourir",
        on_browse: Optional[Callable[[], None]] = None,
        folder_text: Optional[str] = None,
        on_folder: Optional[Callable[[], None]] = None,
        height: int = 160,
    ) -> None:
        super().__init__(master, fg_color=BG_DARK, corner_radius=12, height=height)
        self._hovered = False
        self._dash_color = BORDER_HOVER

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)

        self._canvas = tk.Canvas(
            self,
            bg=SURFACE,
            highlightthickness=0,
            bd=0,
            height=height,
        )
        self._canvas.grid(row=0, column=0, sticky="nsew")
        self._canvas.bind("<Configure>", self._redraw_border)

        self.inner = ctk.CTkFrame(self._canvas, fg_color=SURFACE, corner_radius=0)
        self._inner_win = self._canvas.create_window(0, 0, window=self.inner, anchor="center")

        self.lbl_icon = ctk.CTkLabel(
            self.inner,
            text="",
            image=get_icon("upload", 28, ACCENT),
            fg_color="transparent",
        )
        self.lbl_icon.pack(pady=(6, 6))

        self.lbl_title = ctk.CTkLabel(
            self.inner,
            text=title,
            font=ctk.CTkFont(family=FONT_FAMILY, size=14, weight="bold"),
            text_color=TEXT_PRIMARY,
        )
        self.lbl_title.pack(pady=(0, 2))

        self.lbl_subtitle = ctk.CTkLabel(
            self.inner,
            text=subtitle,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11),
            text_color=TEXT_SECONDARY,
        )
        self.lbl_subtitle.pack(pady=(0, 10))

        btns = ctk.CTkFrame(self.inner, fg_color="transparent")
        btns.pack(pady=(0, 4))

        self.btn_browse = ctk.CTkButton(
            btns,
            text=browse_text,
            image=get_icon("plus", 14, TEXT_WHITE),
            compound="left",
            width=126,
            height=34,
            corner_radius=10,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color=TEXT_WHITE,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=on_browse,
        )
        self.btn_browse.pack(side="left", padx=4)

        self.btn_folder: Optional[ctk.CTkButton] = None
        if folder_text and on_folder:
            self.btn_folder = ctk.CTkButton(
                btns,
                text=folder_text,
                image=get_icon("folder", 14, TEXT_PRIMARY),
                compound="left",
                width=112,
                height=34,
                corner_radius=10,
                fg_color=CARD_ALT,
                hover_color=HOVER_BG,
                border_width=1,
                border_color=BORDER,
                text_color=TEXT_PRIMARY,
                font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
                command=on_folder,
            )
            self.btn_folder.pack(side="left", padx=4)

        for w in (self._canvas, self.inner, self.lbl_icon, self.lbl_title, self.lbl_subtitle):
            w.bind("<Enter>", lambda _e: self._set_hovered(True))
            w.bind("<Leave>", lambda _e: self._set_hovered(False))

    def _set_hovered(self, hovered: bool) -> None:
        if self._hovered == hovered:
            return
        self._hovered = hovered
        self._dash_color = ACCENT if hovered else BORDER_HOVER
        self._redraw_border()

    def _redraw_border(self, event: Optional[Any] = None) -> None:
        w = max(40, int(event.width if event else self._canvas.winfo_width()))
        h = max(40, int(event.height if event else self._canvas.winfo_height()))
        self._canvas.delete("dash_border")
        self._canvas.coords(self._inner_win, w / 2, h / 2)
        pad = 3
        r = 12
        x1, y1, x2, y2 = pad, pad, w - pad, h - pad
        # Contour arrondi en pointillés fins
        pts: list[float] = []
        for cx, cy, s_deg, e_deg in (
            (x2 - r, y1 + r, -90, 0),
            (x2 - r, y2 - r, 0, 90),
            (x1 + r, y2 - r, 90, 180),
            (x1 + r, y1 + r, 180, 270),
        ):
            for px, py in _arc_points(cx, cy, r, r, s_deg, e_deg, 6):
                pts.extend([px, py])
        pts.extend([pts[0], pts[1]])
        self._canvas.create_line(
            *pts,
            fill=self._dash_color,
            width=1.5,
            dash=(6, 5),
            tags="dash_border",
        )
        self._canvas.tag_lower("dash_border")

    def register_dnd(self, dnd_files_token: Any, callback: Callable[[Any], None]) -> None:
        for w in (self, self._canvas, self.inner, self.lbl_icon, self.lbl_title, self.lbl_subtitle):
            try:
                w.drop_target_register(dnd_files_token)  # type: ignore[attr-defined]
                w.dnd_bind("<<Drop>>", callback)  # type: ignore[attr-defined]
            except Exception:
                pass
