"""Moteur léger de micro-animations 60 FPS sans récursion et finition Windows 11 DWM pour NetDrop.

Toutes les animations reposent strictement sur `widget.after(16, ...)` :
- aucun appel à `widget.update()` (zéro réentrance Tkinter),
- aucune destruction/recréation de widgets pendant une transition,
- annulation propre via `after_cancel` dès qu'un nouvel état est demandé ou si le widget est détruit,
- 0 % CPU au repos.
"""

from __future__ import annotations

import ctypes
import sys
import time
from typing import Any, Callable, Optional

# Drapeau global piloté par le réglage « Animations fluides de l'interface »
animations_enabled: bool = True

FRAME_INTERVAL_MS = 16

# Attributs DWM Windows 10/11
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWCP_ROUND = 2
DWMWA_BORDER_COLOR = 34


def set_animations_enabled(enabled: bool) -> None:
    """Active ou désactive globalement les micro-animations de l'interface."""
    global animations_enabled
    animations_enabled = bool(enabled)


def is_animations_enabled() -> bool:
    """Retourne True si les micro-animations sont actuellement actives."""
    return bool(animations_enabled)


def ease_out_cubic(t: float) -> float:
    """Courbe d'accélération douce (sortie cubique) bornée strictement sur [0.0, 1.0]."""
    x = max(0.0, min(1.0, float(t)))
    inv = 1.0 - x
    return 1.0 - (inv * inv * inv)


def parse_hex_color(color: str) -> tuple[int, int, int]:
    """Convertit une couleur hexadécimale (#RGB ou #RRGGBB) en triplet (R, G, B)."""
    raw = str(color or "#000000").strip().lstrip("#")
    if len(raw) == 3:
        raw = "".join(ch * 2 for ch in raw)
    if len(raw) != 6:
        return (0, 0, 0)
    try:
        return (int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16))
    except ValueError:
        return (0, 0, 0)


def lerp_color(c1: str, c2: str, t: float) -> str:
    """Interpole linéairement entre deux couleurs hexadécimales c1 et c2."""
    x = max(0.0, min(1.0, float(t)))
    r1, g1, b1 = parse_hex_color(c1)
    r2, g2, b2 = parse_hex_color(c2)
    r = int(round(r1 + (r2 - r1) * x))
    g = int(round(g1 + (g2 - g1) * x))
    b = int(round(b1 + (b2 - b1) * x))
    r = max(0, min(255, r))
    g = max(0, min(255, g))
    b = max(0, min(255, b))
    return f"#{r:02x}{g:02x}{b:02x}"


def _hex_to_colorref(hex_color: str) -> int:
    """Convertit #RRGGBB en COLORREF Win32 (0x00BBGGRR)."""
    r, g, b = parse_hex_color(hex_color)
    return (b << 16) | (g << 8) | r


def _widget_alive(widget: Any) -> bool:
    if widget is None:
        return False
    exists_fn = getattr(widget, "winfo_exists", None)
    if exists_fn is None:
        return True
    try:
        return bool(exists_fn())
    except Exception:
        return False


def _cancel_job(widget: Any, attr_name: str) -> None:
    job = getattr(widget, attr_name, None)
    if job is not None:
        try:
            widget.after_cancel(job)
        except Exception:
            pass
        try:
            setattr(widget, attr_name, None)
        except Exception:
            pass


def _apply_widget_colors(widget: Any, bg_hex: Optional[str], border_hex: Optional[str]) -> None:
    if not _widget_alive(widget):
        return
    kwargs: dict[str, Any] = {}
    if bg_hex is not None:
        # CustomTkinter utilise fg_color ; Tkinter classique utilise bg
        if hasattr(widget, "cget") and hasattr(widget, "_fg_color"):
            kwargs["fg_color"] = bg_hex
        else:
            kwargs["bg"] = bg_hex
    if border_hex is not None and hasattr(widget, "_border_color"):
        kwargs["border_color"] = border_hex
    if kwargs:
        try:
            widget.configure(**kwargs)
        except Exception:
            # Repli si le widget n'accepte pas fg_color
            if "fg_color" in kwargs:
                try:
                    widget.configure(bg=kwargs["fg_color"])
                except Exception:
                    pass


def apply_windows11_dwm(
    window: Any,
    *,
    border_hex: str = "#1E293B",
    round_corners: bool = True,
    dark_titlebar: bool = True,
) -> bool:
    """Applique les attributs DWM natifs Windows 11 (titre sombre, coins arrondis, bordure fine).

    Silencieux sous Windows 10, macOS et Linux.
    """
    if sys.platform != "win32" or not _widget_alive(window):
        return False
    try:
        wid = int(window.winfo_id())
        if not wid:
            return False
        user32 = ctypes.windll.user32
        dwmapi = ctypes.windll.dwmapi
        hwnd = int(user32.GetParent(wid) or wid)
        ok = False
        if dark_titlebar:
            val_dark = ctypes.c_int(1)
            rc = dwmapi.DwmSetWindowAttribute(
                hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, ctypes.byref(val_dark), ctypes.sizeof(val_dark)
            )
            ok = ok or (rc == 0)
        if round_corners:
            val_round = ctypes.c_int(DWMWCP_ROUND)
            rc = dwmapi.DwmSetWindowAttribute(
                hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, ctypes.byref(val_round), ctypes.sizeof(val_round)
            )
            ok = ok or (rc == 0)
        if border_hex:
            val_border = ctypes.c_uint32(_hex_to_colorref(border_hex))
            rc = dwmapi.DwmSetWindowAttribute(
                hwnd, DWMWA_BORDER_COLOR, ctypes.byref(val_border), ctypes.sizeof(val_border)
            )
            ok = ok or (rc == 0)
        return ok
    except Exception:
        return False


def animate_hover_color(
    widget: Any,
    normal_hex: str,
    hover_hex: str,
    duration_ms: int = 140,
    *,
    border_normal: Optional[str] = None,
    border_hover: Optional[str] = None,
    is_active_cb: Optional[Callable[[], bool]] = None,
) -> None:
    """Attache une transition douce de fond/bordure au survol (<Enter> / <Leave>)."""
    if widget is None:
        return

    def _run_transition(entering: bool) -> None:
        if not _widget_alive(widget):
            return
        if is_active_cb is not None:
            try:
                if is_active_cb():
                    return
            except Exception:
                pass
        _cancel_job(widget, "_nd_hover_job")
        start_bg = str(getattr(widget, "_nd_hover_bg", normal_hex if entering else hover_hex))
        end_bg = hover_hex if entering else normal_hex
        start_bd = (
            str(getattr(widget, "_nd_hover_bd", border_normal if entering else border_hover))
            if (border_normal is not None and border_hover is not None)
            else None
        )
        end_bd = (
            (border_hover if entering else border_normal)
            if (border_normal is not None and border_hover is not None)
            else None
        )

        if not animations_enabled or duration_ms <= 0:
            _apply_widget_colors(widget, end_bg, end_bd)
            try:
                widget._nd_hover_bg = end_bg
                if end_bd is not None:
                    widget._nd_hover_bd = end_bd
            except Exception:
                pass
            return

        t0 = time.monotonic()
        dur_s = max(0.016, float(duration_ms) / 1000.0)

        def _step() -> None:
            try:
                widget._nd_hover_job = None
            except Exception:
                pass
            if not _widget_alive(widget):
                return
            if is_active_cb is not None:
                try:
                    if is_active_cb():
                        return
                except Exception:
                    pass
            progress = min(1.0, (time.monotonic() - t0) / dur_s)
            eased = ease_out_cubic(progress)
            cur_bg = lerp_color(start_bg, end_bg, eased)
            cur_bd = (
                lerp_color(start_bd, end_bd, eased)
                if (start_bd is not None and end_bd is not None)
                else None
            )
            _apply_widget_colors(widget, cur_bg, cur_bd)
            try:
                widget._nd_hover_bg = cur_bg
                if cur_bd is not None:
                    widget._nd_hover_bd = cur_bd
            except Exception:
                pass
            if progress < 1.0:
                try:
                    widget._nd_hover_job = widget.after(FRAME_INTERVAL_MS, _step)
                except Exception:
                    pass

        _step()

    # Mémorise les bornes et attache Enter / Leave (avec add="+" pour préserver les bindings existants)
    try:
        widget._nd_hover_bg = normal_hex
        if border_normal is not None:
            widget._nd_hover_bd = border_normal
    except Exception:
        pass
    try:
        if not getattr(widget, "_nd_hover_bound", False):
            widget._nd_hover_bound = True
            widget.bind("<Enter>", lambda _e: _run_transition(True), add="+")
            widget.bind("<Leave>", lambda _e: _run_transition(False), add="+")
    except Exception:
        pass


def fade_in_window(toplevel: Any, duration_ms: int = 140, *, target_alpha: float = 1.0) -> None:
    """Fait apparaître un Toplevel en fondu via attributes('-alpha', ...) sans bloquer."""
    if not _widget_alive(toplevel):
        return
    _cancel_job(toplevel, "_nd_fade_job")
    goal = max(0.0, min(1.0, float(target_alpha)))
    if not animations_enabled or duration_ms <= 0:
        try:
            toplevel.attributes("-alpha", goal)
            toplevel._nd_alpha = goal
        except Exception:
            pass
        return

    try:
        toplevel.attributes("-alpha", 0.0)
        toplevel._nd_alpha = 0.0
    except Exception:
        return

    t0 = time.monotonic()
    dur_s = max(0.016, float(duration_ms) / 1000.0)

    def _step() -> None:
        try:
            toplevel._nd_fade_job = None
        except Exception:
            pass
        if not _widget_alive(toplevel):
            return
        progress = min(1.0, (time.monotonic() - t0) / dur_s)
        alpha = goal * ease_out_cubic(progress)
        try:
            toplevel.attributes("-alpha", alpha)
            toplevel._nd_alpha = alpha
        except Exception:
            return
        if progress < 1.0:
            try:
                toplevel._nd_fade_job = toplevel.after(FRAME_INTERVAL_MS, _step)
            except Exception:
                pass

    try:
        toplevel._nd_fade_job = toplevel.after(FRAME_INTERVAL_MS, _step)
    except Exception:
        try:
            toplevel.attributes("-alpha", goal)
            toplevel._nd_alpha = goal
        except Exception:
            pass


def fade_out_window(
    toplevel: Any,
    duration_ms: int = 110,
    *,
    on_complete: Optional[Callable[[], None]] = None,
) -> None:
    """Fait disparaître un Toplevel en fondu puis exécute on_complete()."""
    if not _widget_alive(toplevel):
        if on_complete is not None:
            try:
                on_complete()
            except Exception:
                pass
        return
    _cancel_job(toplevel, "_nd_fade_job")
    if not animations_enabled or duration_ms <= 0:
        try:
            toplevel.attributes("-alpha", 0.0)
            toplevel._nd_alpha = 0.0
        except Exception:
            pass
        if on_complete is not None:
            try:
                on_complete()
            except Exception:
                pass
        return

    try:
        start_alpha = float(toplevel.attributes("-alpha"))
    except Exception:
        start_alpha = float(getattr(toplevel, "_nd_alpha", 1.0))
    start_alpha = max(0.0, min(1.0, start_alpha))

    t0 = time.monotonic()
    dur_s = max(0.016, float(duration_ms) / 1000.0)

    def _step() -> None:
        try:
            toplevel._nd_fade_job = None
        except Exception:
            pass
        if not _widget_alive(toplevel):
            if on_complete is not None:
                try:
                    on_complete()
                except Exception:
                    pass
            return
        progress = min(1.0, (time.monotonic() - t0) / dur_s)
        alpha = start_alpha * (1.0 - ease_out_cubic(progress))
        try:
            toplevel.attributes("-alpha", alpha)
            toplevel._nd_alpha = alpha
        except Exception:
            pass
        if progress < 1.0:
            try:
                toplevel._nd_fade_job = toplevel.after(FRAME_INTERVAL_MS, _step)
            except Exception:
                if on_complete is not None:
                    on_complete()
        elif on_complete is not None:
            try:
                on_complete()
            except Exception:
                pass

    try:
        toplevel._nd_fade_job = toplevel.after(FRAME_INTERVAL_MS, _step)
    except Exception:
        if on_complete is not None:
            on_complete()


def animate_progress(bar: Any, target_value: float, duration_ms: int = 180) -> None:
    """Lisse la progression d'une CTkProgressBar vers target_value sans saut brusque."""
    if not _widget_alive(bar):
        return
    target = max(0.0, min(1.0, float(target_value)))
    current = getattr(bar, "_nd_progress_val", None)
    if current is None:
        try:
            current = float(bar.get())
        except Exception:
            current = target
    _cancel_job(bar, "_nd_progress_job")

    if not animations_enabled or duration_ms <= 0 or abs(target - float(current)) < 0.002:
        try:
            bar.set(target)
            bar._nd_progress_val = target
        except Exception:
            pass
        return

    start_val = float(current)
    t0 = time.monotonic()
    dur_s = max(0.016, float(duration_ms) / 1000.0)

    def _step() -> None:
        try:
            bar._nd_progress_job = None
        except Exception:
            pass
        if not _widget_alive(bar):
            return
        progress = min(1.0, (time.monotonic() - t0) / dur_s)
        val = start_val + (target - start_val) * ease_out_cubic(progress)
        try:
            bar.set(val)
            bar._nd_progress_val = val
        except Exception:
            return
        if progress < 1.0:
            try:
                bar._nd_progress_job = bar.after(FRAME_INTERVAL_MS, _step)
            except Exception:
                pass

    try:
        bar._nd_progress_job = bar.after(FRAME_INTERVAL_MS, _step)
    except Exception:
        try:
            bar.set(target)
            bar._nd_progress_val = target
        except Exception:
            pass


def animate_slide_indicator(
    indicator: Any,
    target_y: float,
    duration_ms: int = 180,
    *,
    x: int = 14,
) -> None:
    """Fait glisser verticalement l'indicateur actif de la sidebar vers target_y."""
    if not _widget_alive(indicator):
        return
    goal_y = float(target_y)
    start_y = getattr(indicator, "_nd_slide_y", None)
    _cancel_job(indicator, "_nd_slide_job")

    if not animations_enabled or duration_ms <= 0 or start_y is None or abs(goal_y - float(start_y)) < 0.5:
        try:
            indicator.place(x=x, y=int(round(goal_y)))
            indicator._nd_slide_y = goal_y
            indicator.lift()
        except Exception:
            pass
        return

    orig_y = float(start_y)
    t0 = time.monotonic()
    dur_s = max(0.016, float(duration_ms) / 1000.0)

    def _step() -> None:
        try:
            indicator._nd_slide_job = None
        except Exception:
            pass
        if not _widget_alive(indicator):
            return
        progress = min(1.0, (time.monotonic() - t0) / dur_s)
        cur_y = orig_y + (goal_y - orig_y) * ease_out_cubic(progress)
        try:
            indicator.place(x=x, y=int(round(cur_y)))
            indicator._nd_slide_y = cur_y
            indicator.lift()
        except Exception:
            return
        if progress < 1.0:
            try:
                indicator._nd_slide_job = indicator.after(FRAME_INTERVAL_MS, _step)
            except Exception:
                pass

    try:
        indicator._nd_slide_job = indicator.after(FRAME_INTERVAL_MS, _step)
    except Exception:
        try:
            indicator.place(x=x, y=int(round(goal_y)))
            indicator._nd_slide_y = goal_y
        except Exception:
            pass
