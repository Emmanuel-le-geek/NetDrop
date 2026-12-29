"""Glisser-déposer natif Windows (CF_HDROP / DataFormats.FileDrop via OLE DoDragDrop).

Permet de glisser n'importe quel fichier terminé hors de NetDrop (Bureau,
Explorateur Windows, Premiere Pro, Filmora, CapCut, autre navigateur) ET dans
NetDrop (WhatsApp Web dans WebView2, zone d'envoi de l'onglet Envoyer).
"""
from __future__ import annotations

import logging
import os
import sys
import tkinter as tk
from typing import Any, Callable, Iterable, Optional

logger = logging.getLogger("netdrop.drag_drop")

_DRAG_ACTIVE = False
_WINFORMS_CONTROL: Any = None
DEFAULT_DRAG_TOOLTIP = "Glisser pour partager ou déplacer ce fichier"
MISSING_FILE_TEXT = "Fichier introuvable"


def is_file_available(path: str) -> bool:
    """Retourne True uniquement si le chemin pointe vers un fichier existant sur disque."""
    if not path or not isinstance(path, str):
        return False
    try:
        return os.path.isfile(path)
    except OSError:
        return False


def _filter_existing_files(filepaths: str | Iterable[str]) -> list[str]:
    items = [filepaths] if isinstance(filepaths, str) else list(filepaths or [])
    out: list[str] = []
    for p in items:
        s = str(p or "").strip()
        if s and is_file_available(s):
            out.append(os.path.abspath(s))
    return out


def build_winforms_filedrop_object(filepaths: list[str]) -> Any:
    """Construit un System.Windows.Forms.DataObject CF_HDROP (DataFormats.FileDrop)."""
    if sys.platform != "win32":
        raise RuntimeError("WinForms FileDrop disponible uniquement sous Windows.")
    valid = _filter_existing_files(filepaths)
    if not valid:
        raise FileNotFoundError(MISSING_FILE_TEXT)

    import clr  # type: ignore

    clr.AddReference("System")
    clr.AddReference("System.Windows.Forms")
    from System import Array, String  # type: ignore
    import System.Windows.Forms as WinForms  # type: ignore

    arr = Array[String](valid)
    data_obj = WinForms.DataObject()
    data_obj.SetData(WinForms.DataFormats.FileDrop, True, arr)
    return data_obj


def _ensure_ole_sta() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.ole32.OleInitialize(None)
    except Exception:
        pass


def _release_mouse_capture() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.user32.ReleaseCapture()
    except Exception:
        pass


def _get_winforms_control() -> Any:
    global _WINFORMS_CONTROL
    import clr  # type: ignore

    clr.AddReference("System.Windows.Forms")
    import System.Windows.Forms as WinForms  # type: ignore

    if _WINFORMS_CONTROL is None or getattr(_WINFORMS_CONTROL, "IsDisposed", False):
        _WINFORMS_CONTROL = WinForms.Control()
        # Assurer la création du HWND caché sur le thread STA courant
        _ = _WINFORMS_CONTROL.Handle
    return _WINFORMS_CONTROL


def _do_winforms_drag(valid_files: list[str]) -> str:
    import clr  # type: ignore

    clr.AddReference("System.Windows.Forms")
    import System.Windows.Forms as WinForms  # type: ignore

    _ensure_ole_sta()
    _release_mouse_capture()
    data_obj = build_winforms_filedrop_object(valid_files)
    ctrl = _get_winforms_control()
    effect = ctrl.DoDragDrop(data_obj, WinForms.DragDropEffects.Copy)
    eff_name = str(effect).lower()
    if "copy" in eff_name:
        return "copy"
    if "move" in eff_name:
        return "move"
    if "link" in eff_name:
        return "link"
    return "none"


def start_native_file_drag(filepaths: str | Iterable[str]) -> str:
    """Lance un OLE Drag & Drop Windows natif (CF_HDROP) pour les fichiers fournis.

    Retourne : "copy", "move", "link", "none", "missing", "busy" ou "unsupported".
    """
    global _DRAG_ACTIVE
    valid = _filter_existing_files(filepaths)
    if not valid:
        return "missing"
    if sys.platform != "win32":
        return "unsupported"
    if _DRAG_ACTIVE:
        return "busy"

    _DRAG_ACTIVE = True
    try:
        try:
            return _do_winforms_drag(valid)
        except Exception as exc:
            logger.warning("OLE DoDragDrop WinForms échoué : %s", exc)
            return "error"
    finally:
        _DRAG_ACTIVE = False


def is_drag_active() -> bool:
    return bool(_DRAG_ACTIVE)


class HoverTooltip:
    """Infobulle flottante sombre native affichée au-dessus de tous les widgets (y compris WebView2)."""

    def __init__(self, widget: Any, text_getter: Callable[[], str], delay_ms: int = 420) -> None:
        self._widget = widget
        self._text_getter = text_getter
        self._delay_ms = delay_ms
        self._after_id: Optional[str] = None
        self._win: Optional[tk.Toplevel] = None
        self._last_xy: tuple[int, int] = (0, 0)

    def schedule(self, x_root: int, y_root: int) -> None:
        self.hide()
        self._last_xy = (int(x_root), int(y_root))
        try:
            self._after_id = self._widget.after(self._delay_ms, self._show)
        except Exception:
            self._after_id = None

    def _show(self) -> None:
        self._after_id = None
        try:
            if not self._widget.winfo_exists():
                return
            text = str(self._text_getter() or "").strip()
            if not text:
                return
            top = self._widget.winfo_toplevel()
            win = tk.Toplevel(top)
            win.overrideredirect(True)
            win.attributes("-topmost", True)
            win.configure(bg="#334155")
            lbl = tk.Label(
                win,
                text=text,
                bg="#0F172A",
                fg="#F1F5F9",
                font=("Segoe UI", 9),
                padx=8,
                pady=4,
            )
            lbl.pack(padx=1, pady=1)
            x, y = self._last_xy
            win.geometry(f"+{x + 12}+{y + 18}")
            self._win = win
        except Exception:
            self._win = None

    def hide(self) -> None:
        if self._after_id is not None:
            try:
                self._widget.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None
        if self._win is not None:
            try:
                if self._win.winfo_exists():
                    self._win.destroy()
            except Exception:
                pass
            self._win = None


def _is_button_widget(widget: Any) -> bool:
    if widget is None:
        return False
    cur = widget
    for _ in range(3):
        if cur is None:
            return False
        cls_name = type(cur).__name__
        if cls_name in ("CTkButton", "Button"):
            return True
        cur = getattr(cur, "master", None)
    return False


def attach_file_drag_source(
    widgets: Iterable[Any],
    path_getter: Callable[[], str],
    on_missing: Optional[Callable[[], None]] = None,
    on_drag_start: Optional[Callable[[], None]] = None,
    on_drag_end: Optional[Callable[[str], None]] = None,
    tooltip_text: str = DEFAULT_DRAG_TOOLTIP,
    threshold_px: int = 6,
) -> None:
    """Rend une série de widgets glissables vers Windows/WebView2 en CF_HDROP après 6 px."""
    state: dict[str, Any] = {
        "pressed": False,
        "dragging": False,
        "start_x": 0,
        "start_y": 0,
        "tooltip": None,
    }

    for w in widgets:
        if w is None or _is_button_widget(w):
            continue
        if getattr(w, "_nd_drag_attached", False):
            continue
        try:
            setattr(w, "_nd_drag_attached", True)
        except Exception:
            pass

        # Cibler aussi les labels/frames internes CustomTkinter pour une zone fluide
        targets: list[Any] = [w]
        for attr in ("_canvas", "_text_label", "_image_label"):
            inner = getattr(w, attr, None)
            if inner is not None and inner not in targets:
                targets.append(inner)

        if state["tooltip"] is None:
            state["tooltip"] = HoverTooltip(
                w,
                text_getter=lambda: tooltip_text if is_file_available(path_getter()) else MISSING_FILE_TEXT,
            )
        tooltip: HoverTooltip = state["tooltip"]

        for t in targets:
            def _on_enter(ev: Any, target: Any = t) -> None:
                p = path_getter()
                avail = is_file_available(p)
                try:
                    target.configure(cursor="hand2" if avail else "")
                except Exception:
                    pass
                try:
                    tooltip.schedule(getattr(ev, "x_root", 0), getattr(ev, "y_root", 0))
                except Exception:
                    pass

            def _on_leave(_ev: Any) -> None:
                tooltip.hide()

            def _on_press(ev: Any) -> None:
                tooltip.hide()
                state["pressed"] = True
                state["dragging"] = False
                state["start_x"] = int(getattr(ev, "x_root", 0) or 0)
                state["start_y"] = int(getattr(ev, "y_root", 0) or 0)

            def _on_motion(ev: Any) -> None:
                if not state["pressed"] or state["dragging"]:
                    return
                cx = int(getattr(ev, "x_root", 0) or 0)
                cy = int(getattr(ev, "y_root", 0) or 0)
                dx = cx - state["start_x"]
                dy = cy - state["start_y"]
                if (dx * dx + dy * dy) < (threshold_px * threshold_px):
                    return
                state["dragging"] = True
                state["pressed"] = False
                tooltip.hide()
                p = str(path_getter() or "")
                if not is_file_available(p):
                    if on_missing is not None:
                        try:
                            on_missing()
                        except Exception:
                            pass
                    state["dragging"] = False
                    return
                if on_drag_start is not None:
                    try:
                        on_drag_start()
                    except Exception:
                        pass
                result = "none"
                try:
                    result = start_native_file_drag([p])
                finally:
                    state["dragging"] = False
                    if on_drag_end is not None:
                        try:
                            on_drag_end(result)
                        except Exception:
                            pass

            def _on_release(_ev: Any) -> None:
                state["pressed"] = False

            def _on_destroy(_ev: Any) -> None:
                tooltip.hide()

            try:
                t.bind("<Enter>", _on_enter, add="+")
                t.bind("<Leave>", _on_leave, add="+")
                t.bind("<ButtonPress-1>", _on_press, add="+")
                t.bind("<B1-Motion>", _on_motion, add="+")
                t.bind("<ButtonRelease-1>", _on_release, add="+")
                t.bind("<Destroy>", _on_destroy, add="+")
            except Exception:
                pass
