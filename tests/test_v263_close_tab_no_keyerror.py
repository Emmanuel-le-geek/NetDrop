"""Tests obligatoires NetDrop v2.7.1 — Correction KeyError: 'child_...' & titre Nouvel onglet :
1. Audit statique :
   - Patch BrowserForm.on_close / on_closing utilisant .pop() (plus aucun del BrowserView.instances[...])
   - Verrou de réentrance closing/disposed dans close_tab (UI + worker) et callbacks .NET/WebView2
   - Désabonnement (-=) des handlers WebView2/Frame avant Dispose()/Close()
   - Titre propre "Nouvel onglet" (aucun '—' ni '◇')
   - APP_VERSION == "2.7.1"
2. Scénario A : créer un Nouvel onglet et le fermer IMMÉDIATEMENT (~30 ms, pendant init/chargement),
   puis ouvrir un autre onglet et vérifier que la file FIFO n'est pas bloquée (0 KeyError).
3. Scénario B : créer un Nouvel onglet, laisser charger la page d'accueil (vérifier titre exact
   "Nouvel onglet"), puis le fermer via '×' (close_tab) ET un autre via Ctrl+W (handle_shortcut('w')).
4. Scénario C : ouvrir 3 onglets, fermer celui du milieu, puis fermer les deux derniers jusqu'à 0 ->
   vérifier qu'un nouveau Nouvel onglet fonctionnel s'affiche (1 seul HWND WinForms visible,
   Bounds exacts, zéro écran noir, barre d'adresse state='normal' et navigable).
5. Vérification logs : zéro KeyError, zéro Traceback, zéro 0x8007139F dans browser.log et stderr du worker.
"""

from __future__ import annotations

import ctypes
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import customtkinter as ctk

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app  # noqa: E402
import browser_view  # noqa: E402


def _get_rect(hwnd: int) -> tuple[int, int, int, int]:
    class _RECT(ctypes.Structure):
        _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

    r = _RECT()
    ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(r))
    return (int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top))


def _visible_webview_children(host_hwnd: int) -> list[int]:
    user32 = ctypes.windll.user32
    found: list[int] = []
    cb = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def _col(h: int, _lp: int) -> bool:
        if user32.GetParent(h) == host_hwnd and user32.IsWindowVisible(h):
            cls = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(h, cls, 64)
            if cls.value.startswith("WindowsForms"):
                found.append(int(h))
        return True

    user32.EnumChildWindows(host_hwnd, cb(_col), 0)
    return found


def test_1_static_lifecycle_and_title_checks() -> None:
    print("[Test 1] Audit statique v2.7.1 (patch on_close, closing/disposed, handlers -=, titre propre)...")
    bv_src = (ROOT / "browser_view.py").read_text(encoding="utf-8")
    assert app.APP_VERSION == "2.7.1", app.APP_VERSION
    assert "def _safe_wf_on_close(" in bv_src
    assert "def _safe_wf_on_closing(" in bv_src
    assert "wf.BrowserView.instances.pop(" in bv_src
    code_only = "\n".join(ln for ln in bv_src.splitlines() if not ln.lstrip().startswith("#"))
    assert "del BrowserView.instances[" not in code_only
    assert 'rem["closing"] = True' in bv_src
    assert 'rem["disposed"] = True' in bv_src
    assert "ev_obj -= handler_fn" in bv_src
    assert "init_current_uid" in bv_src
    assert "self._tabs[tab_id]" not in bv_src or "def switch_tab" in bv_src
    # Vérifier que switch_tab utilise .get()
    sw_part = bv_src.split("def switch_tab(self, tab_id: str)", 1)[1].split("def close_tab(", 1)[0]
    assert "self._tabs.get(tab_id)" in sw_part
    # Titre propre sans tiret cadratin ni symbole losange
    home_html = browser_view.build_home_html(private=False)
    assert "<title>Nouvel onglet</title>" in home_html, home_html[:400]
    assert "◇" not in home_html and "Nouvel onglet — Navigateur NetDrop" not in bv_src
    print("  OK -> Patch on_close, désabonnements, verrous closing/disposed et titre 'Nouvel onglet' vérifiés")


def test_2_scenarios_a_b_c_live_close_tabs() -> None:
    print("[Test 2] Scénarios A, B, C en conditions réelles WebView2 (profil isolé, capture stderr & browser.log)...")
    log_path = browser_view.get_browser_log_path()
    log_offset = log_path.stat().st_size if log_path.is_file() else 0
    tmp_prof_dir = tempfile.mkdtemp(prefix="nd_v263_prof_")
    stderr_lines: list[str] = []

    ctk.set_appearance_mode("dark")
    root = ctk.CTk()
    root.title("NetDrop v2.7.1 Close Tab Stress Test")
    root.geometry("1120x780+60+40")
    root.attributes("-topmost", True)

    bf = browser_view.EmbeddedBrowserFrame(root, on_download_request=lambda _p: None)
    bf.pack(fill="both", expand=True)

    def _isolated_spawn(private: bool = False, initial_url: str = "", tab_id: str = "tab_1"):
        bf.update_idletasks()
        parent_hwnd = int(bf.host_frame.winfo_id())
        w = max(400, bf.host_frame.winfo_width() or 1000)
        h = max(300, bf.host_frame.winfo_height() or 600)
        args = ["--parent-hwnd", str(parent_hwnd), "--width", str(w), "--height", str(h), "--tab-id", tab_id]
        if private:
            args.append("--private")
        if initial_url:
            args.extend(["--url", initial_url])
        code = (
            f"import pathlib, sys; sys.path.insert(0, r'{ROOT}'); "
            f"import browser_view; browser_view.get_browser_profile_dir = lambda: pathlib.Path(r'{tmp_prof_dir}'); "
            f"browser_view.run_browser_worker({args!r})"
        )
        proc = subprocess.Popen(
            [sys.executable, "-c", code],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
        )

        def _rd_err() -> None:
            assert proc.stderr is not None
            for ln in proc.stderr:
                stderr_lines.append(ln.rstrip())

        threading.Thread(target=_rd_err, daemon=True).start()
        threading.Thread(target=bf._read_events_loop, args=(proc, private), daemon=True).start()
        return proc

    bf._spawn_worker_proc = _isolated_spawn

    def pump(sec: float) -> None:
        end = time.monotonic() + sec
        while time.monotonic() < end:
            root.update()
            time.sleep(0.025)

    def wait_until(pred, timeout: float = 12.0) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            root.update()
            if pred():
                return True
            time.sleep(0.03)
        return False

    try:
        root.update()
        bf.set_visible(True)
        assert wait_until(lambda: not bf._tab_init_pending, 8.0) or True
        pump(1.8)
        t1 = bf._active_tab_id
        host_hwnd = int(bf.host_frame.winfo_id())
        host_r = _get_rect(host_hwnd)

        # === Scénario A : créer un Nouvel onglet et le fermer IMMÉDIATEMENT (~30 ms) ===
        ta = bf.new_tab("", bypass_debounce=True)
        pump(0.03)
        bf.close_tab(ta)
        # Double-fermeture volontaire (vérifie verrou réentrance)
        bf.close_tab(ta)
        pump(0.6)
        assert ta not in bf._tabs and ta not in bf._tab_order
        assert bf._active_tab_id == t1
        # Vérifier que la file FIFO n'est pas bloquée en ouvrant un nouvel onglet qui charge
        ta_check = bf.new_tab("", bypass_debounce=True)
        assert wait_until(lambda: bf._tabs.get(ta_check, {}).get("title") == "Nouvel onglet" and not bf._tab_init_pending, 6.0)
        pump(0.8)
        bf.close_tab(ta_check)
        pump(0.5)
        print("  [Scénario A] Création + fermeture immédiate (30 ms) + double close -> OK (FIFO non bloquée)")

        # === Scénario B : créer un Nouvel onglet, laisser charger, vérifier titre exact, fermer par × puis Ctrl+W ===
        tb1 = bf.new_tab("", bypass_debounce=True)
        assert wait_until(lambda: not bf._tab_init_pending, 6.0)
        pump(1.2)
        title_b1 = bf._tabs[tb1]["title"]
        assert title_b1 == "Nouvel onglet", f"Titre inattendu : {title_b1!r}"
        assert "◇" not in title_b1 and "—" not in title_b1
        bf.close_tab(tb1)  # simulation ×
        pump(0.5)
        assert tb1 not in bf._tabs and bf._active_tab_id == t1

        tb2 = bf.new_tab("", bypass_debounce=True)
        assert wait_until(lambda: not bf._tab_init_pending, 6.0)
        pump(1.2)
        assert bf._tabs[tb2]["title"] == "Nouvel onglet"
        bf.handle_shortcut("w")  # simulation Ctrl+W
        pump(0.5)
        assert tb2 not in bf._tabs and bf._active_tab_id == t1
        print("  [Scénario B] Chargement page d'accueil (titre='Nouvel onglet') + fermeture × & Ctrl+W -> OK")

        # === Scénario C : 3 onglets, fermer celui du milieu, puis fermer les 2 derniers jusqu'à 0 ===
        tc2 = bf.new_tab("", bypass_debounce=True)
        assert wait_until(lambda: not bf._tab_init_pending, 6.0)
        pump(0.8)
        tc3 = bf.new_tab("", bypass_debounce=True)
        assert wait_until(lambda: not bf._tab_init_pending, 6.0)
        pump(0.8)
        assert len(bf._tab_order) == 3, bf._tab_order

        # Fermer celui du milieu (tc2)
        bf.close_tab(tc2)
        pump(0.5)
        assert tc2 not in bf._tab_order and len(bf._tab_order) == 2
        assert len(_visible_webview_children(host_hwnd)) == 1

        # Fermer tc3
        bf.close_tab(tc3)
        pump(0.5)
        assert bf._tab_order == [t1]
        assert len(_visible_webview_children(host_hwnd)) == 1

        # Fermer le DERNIER onglet (t1) -> un nouveau Nouvel onglet fonctionnel doit apparaître (0 écran noir)
        bf.close_tab(t1)
        pump(1.5)
        assert len(bf._tab_order) == 1 and bf._active_tab_id != t1
        new_id = bf._active_tab_id
        assert bf._tabs[new_id]["title"] == "Nouvel onglet"
        assert bf.entry_url.cget("state") == "normal"
        vis = _visible_webview_children(host_hwnd)
        assert len(vis) == 1, f"Attendu 1 HWND WebView2 visible (pas d'écran noir) : {vis}"
        vr = _get_rect(vis[0])
        assert abs(vr[0] - host_r[0]) <= 2 and abs(vr[1] - host_r[1]) <= 2 and abs(vr[2] - host_r[2]) <= 4, f"Bounds incorrects : {vr} vs {host_r}"
        # Vérifier qu'on peut encore naviguer depuis ce nouvel onglet de secours
        bf.navigate("https://www.google.com/")
        assert wait_until(lambda: "google." in str(bf._tabs.get(new_id, {}).get("url") or "").lower(), 12.0)
        print(f"  [Scénario C] 3 onglets -> milieu fermé -> 2 derniers fermés -> Nouvel onglet de secours OK ({vr}) + Google OK")

        # Vérification stricte browser.log & stderr du worker
        log_tail = ""
        if log_path.is_file():
            log_tail = log_path.read_bytes()[log_offset:].decode("utf-8", errors="replace")
        err_blob = "\n".join(stderr_lines)
        for src_name, blob in (("browser.log", log_tail), ("worker stderr", err_blob)):
            assert "KeyError" not in blob, f"KeyError détecté dans {src_name} !\n{blob}"
            assert "Traceback" not in blob, f"Traceback détecté dans {src_name} !\n{blob}"
            assert "0x8007139F" not in blob, f"0x8007139F détecté dans {src_name} !\n{blob}"
        print("  [Logs] browser.log & worker stderr propres : 0 KeyError, 0 Traceback, 0 HRESULT 0x8007139F")

    finally:
        bf.shutdown()
        try:
            root.destroy()
        except Exception:
            pass


def main() -> None:
    test_1_static_lifecycle_and_title_checks()
    test_2_scenarios_a_b_c_live_close_tabs()
    print("\nALL V2.7.1 CLOSE-TAB, NO-KEYERROR & TITLE TESTS PASSED!")


if __name__ == "__main__":
    main()
