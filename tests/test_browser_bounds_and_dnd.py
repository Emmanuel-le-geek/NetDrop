"""Tests des correctifs WebView2 (cadrage nouveaux onglets), bulle téléchargement et drag-and-drop CF_HDROP."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import browser_view
import win_drag_drop


def test_1_home_html_fullscreen_centered() -> None:
    print("[Test 1] build_home_html : plein écran centré sans décalage...")
    for priv in (False, True):
        html = browser_view.build_home_html(private=priv)
        assert "overflow-x: clip;" in html
        assert "min-height: 100vh;" in html
        assert "justify-content: center;" in html
    print("  OK")


def test_2_bounds_sync_wiring() -> None:
    print("[Test 2] Synchronisation bornes WebView2 (DPI awareness, AutoScaleMode.None, GetClientRect, 50/200 ms)...")
    src = (ROOT / "browser_view.py").read_text(encoding="utf-8")
    assert "def enable_win32_dpi_awareness(" in src
    assert "SetProcessDpiAwarenessContext" in src
    assert 'form.AutoScaleMode = getattr(WinForms.AutoScaleMode, "None")' in src
    assert "def _sync_active_webview_bounds(" in src
    assert "def _sync_worker_tab_bounds(" in src
    assert 'elif action == "sync_bounds":' in src
    assert "for delay_ms in (50, 200):" in src
    assert "for delay_s in (0.05, 0.20):" in src
    assert "self.after(20, self._flush_host_resize)" in src
    assert "WebView2 bounds sync tab=" in src
    assert '"event": "webview_ready"' in src
    assert "NotifyParentWindowPositionChanged" in src
    assert "GetClientRect" in src
    assert 'self._sync_active_webview_bounds(schedule_catchup=True)' in src
    html = browser_view.build_home_html(private=False)
    assert "width: 100%; max-width: 600px;" in html
    # enable_win32_dpi_awareness() doit s'exécuter avant import webview
    assert src.find("dpi_mode = enable_win32_dpi_awareness()") < src.find("import webview\n")
    print("  OK")


def test_3_download_bubble_wiring_and_ui() -> None:
    print("[Test 3] Bulle flottante ↓ (Toplevel overrideredirect, top 5, pause survol, notif arrière-plan)...")
    bv_src = (ROOT / "browser_view.py").read_text(encoding="utf-8")
    assert "def record_download_event(" in bv_src
    assert "def show_download_bubble(" in bv_src
    assert "def hide_download_bubble(" in bv_src
    assert "def toggle_download_bubble(" in bv_src
    assert "auto_close_ms=6000" in bv_src
    assert "win.overrideredirect(True)" in bv_src
    assert 'win.attributes("-topmost", True)' in bv_src
    assert "self._recent_downloads" in bv_src
    assert "def reposition_download_bubble(" in bv_src
    assert "def normalize_bubble_status(" in bv_src
    assert "def describe_bubble_card_state(" in bv_src
    assert "def compute_bubble_height(" in bv_src
    assert 'pack(side="top", fill="x", padx=10, pady=4, expand=False)' in bv_src
    assert '"<Unmap>"' in bv_src and '"<FocusOut>"' in bv_src
    assert "self._dl_bubble_dragging" in bv_src

    app_src = (ROOT / "app.py").read_text(encoding="utf-8")
    assert "self.browser_view.record_download_event(" in app_src
    assert "on_background_notify=" in app_src
    assert "on_open_file=open_file_default" in app_src
    assert "on_open_folder=open_in_explorer" in app_src
    assert "def _mark_file_missing(" in app_src
    assert "attach_file_drag_source(" in app_src
    print("  OK")


def test_4_native_cf_hdrop_data_object() -> None:
    print("[Test 4] Drag-and-drop natif Windows CF_HDROP (DataFormats.FileDrop + fichier manquant)...")
    assert win_drag_drop.start_native_file_drag([str(ROOT / "fichier_inexistant_999.mp3")]) == "missing"
    assert not win_drag_drop.is_file_available("")
    assert not win_drag_drop.is_file_available(str(ROOT / "fichier_inexistant_999.mp3"))

    with tempfile.NamedTemporaryFile(delete=False, suffix=".mp3") as tf:
        tf.write(b"ID3" + b"\x00" * 64)
        tmp_path = tf.name
    try:
        assert win_drag_drop.is_file_available(tmp_path)
        if sys.platform == "win32":
            data_obj = win_drag_drop.build_winforms_filedrop_object([tmp_path])
            import System.Windows.Forms as WinForms  # type: ignore

            assert data_obj.GetDataPresent(WinForms.DataFormats.FileDrop)
            files = list(data_obj.GetData(WinForms.DataFormats.FileDrop))
            assert files == [os.path.abspath(tmp_path)]
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
    assert not win_drag_drop.is_file_available(tmp_path)
    assert win_drag_drop.start_native_file_drag([tmp_path]) == "missing"

    spec = (ROOT / "NetDrop.spec").read_text(encoding="utf-8")
    assert "'win_drag_drop'" in spec
    print("  OK")


def test_5_bubble_runtime_behavior() -> None:
    print("[Test 5] Test runtime bulle de téléchargement (WhatsApp blob -> auto 6s + notif arrière-plan)...")
    import tkinter as tk
    from tkinterdnd2 import TkinterDnD

    root = TkinterDnD.Tk()
    root.withdraw()
    notifs: list[tuple[str, str]] = []
    with tempfile.NamedTemporaryFile(delete=False, suffix=".ogg") as tf:
        tf.write(b"OggS" + b"\x00" * 128)
        audio_path = tf.name
    try:
        bv = browser_view.EmbeddedBrowserFrame(
            root,
            on_download_request=lambda _p: None,
            on_open_downloads=lambda: None,
            on_background_notify=lambda t, m: notifs.append((t, m)),
        )
        # Fenêtre retirée (arrière-plan) -> doit déclencher la notification Windows discrète
        bv.record_download_event({
            "download_id": "wv_wa_1",
            "title": "WhatsApp Audio 2026-12-29.ogg",
            "saved_path": audio_path,
            "total_bytes": 132,
            "downloaded_bytes": 132,
            "progress": 1.0,
            "status": "completed",
            "mode": "native_blob",
        })
        assert len(notifs) == 1, f"Notification arrière-plan attendue, obtenu : {notifs}"
        assert "WhatsApp Audio" in notifs[0][1]
        assert bv._unread_completed_count == 1

        # Ouvrir la bulle manuellement -> remet le compteur à 0 et affiche les items
        bv.toggle_download_bubble()
        assert bv._unread_completed_count == 0
        assert bv._dl_bubble_win is not None and bv._dl_bubble_win.winfo_exists()
        assert len(bv._recent_downloads) == 1
        bv.hide_download_bubble()
        assert bv._dl_bubble_win is None
        bv.shutdown()
    finally:
        root.destroy()
        try:
            os.remove(audio_path)
        except OSError:
            pass
    print("  OK")


def test_6_bubble_four_states_and_height() -> None:
    print("[Test 6] Mapping strict des 4 états (completed/downloading/error/cancelled) & hauteur dynamique...")
    # Hauteur dynamique sans trou vide (plafonnée à 380px au-delà de 5 cartes)
    assert browser_view.compute_bubble_height(0) == 96
    h1 = browser_view.compute_bubble_height(1)
    h2 = browser_view.compute_bubble_height(2)
    h5 = browser_view.compute_bubble_height(5)
    h8 = browser_view.compute_bubble_height(8)
    assert 96 < h1 < h2 < h5 <= 380
    assert h8 == 380

    # Normalisation des statuts
    assert browser_view.normalize_bubble_status("completed") == "completed"
    assert browser_view.normalize_bubble_status("downloading") == "downloading"
    assert browser_view.normalize_bubble_status("paused") == "downloading"
    assert browser_view.normalize_bubble_status("starting") == "downloading"
    assert browser_view.normalize_bubble_status("merging") == "downloading"
    assert browser_view.normalize_bubble_status("link_expired") == "error"
    assert browser_view.normalize_bubble_status("error") == "error"
    assert browser_view.normalize_bubble_status("cancelled") == "cancelled"

    # completed + fichier présent
    st_ok = browser_view.describe_bubble_card_state({"status": "completed", "progress": 1.0}, file_exists=True)
    assert st_ok["badge_text"] == "Terminé"
    assert st_ok["actions"] == ["open", "folder"]
    assert st_ok["can_drag"] is True

    # completed + fichier absent
    st_miss = browser_view.describe_bubble_card_state({"status": "completed", "progress": 1.0}, file_exists=False)
    assert "open" not in st_miss["actions"] and "folder" not in st_miss["actions"]
    assert st_miss["can_drag"] is False

    # downloading (jamais Ouvrir / Dossier)
    st_dl = browser_view.describe_bubble_card_state({"status": "downloading", "progress": 0.42}, file_exists=False)
    assert st_dl["badge_text"] == "42%"
    assert st_dl["show_progress"] is True
    assert "pause" in st_dl["actions"] and "cancel" in st_dl["actions"]
    assert "open" not in st_dl["actions"] and "folder" not in st_dl["actions"]

    # error (jamais Ouvrir / Dossier, Réessayer + Retirer)
    st_err = browser_view.describe_bubble_card_state({"status": "error", "progress": 0.2}, file_exists=False)
    assert st_err["badge_text"] == "Erreur"
    assert "retry" in st_err["actions"] and "dismiss" in st_err["actions"]
    assert "open" not in st_err["actions"] and "folder" not in st_err["actions"]

    # cancelled (jamais Ouvrir / Dossier, Retirer uniquement)
    st_can = browser_view.describe_bubble_card_state({"status": "cancelled", "progress": 0.2}, file_exists=False)
    assert st_can["badge_text"] == "Annulé"
    assert st_can["actions"] == ["dismiss"]
    assert "open" not in st_can["actions"] and "folder" not in st_can["actions"]

    # Persistance du badge Erreur lors d'un événement ultérieur sans status
    from tkinterdnd2 import TkinterDnD
    root = TkinterDnD.Tk()
    root.withdraw()
    try:
        bv = browser_view.EmbeddedBrowserFrame(root, on_download_request=lambda _p: None)
        bv.record_download_event({"download_id": "e1", "title": "bad.zip", "status": "error", "error": "HTTP 403"})
        bv.record_download_event({"download_id": "e1", "title": "bad.zip"})  # sans status
        rec = next(it for it in bv._recent_downloads if it["download_id"] == "e1")
        assert rec["status"] == "error", f"Le statut Erreur ne doit pas disparaître: {rec}"
        bv.shutdown()
    finally:
        root.destroy()
    print("  OK")


def main() -> None:
    test_1_home_html_fullscreen_centered()
    test_2_bounds_sync_wiring()
    test_3_download_bubble_wiring_and_ui()
    test_4_native_cf_hdrop_data_object()
    test_5_bubble_runtime_behavior()
    test_6_bubble_four_states_and_height()
    print("\nALL BROWSER BOUNDS, DOWNLOAD BUBBLE & CF_HDROP TESTS PASSED!")


if __name__ == "__main__":
    main()
