"""Tests obligatoires NetDrop v2.7.2 — Multi-onglets sans gel & déblocage barre d'adresse :
1. Audit statique :
   - Singleton global CoreWebView2Environment (shared_wv2_env / env_task) + file d'attente FIFO (init_queue)
   - Aucun EnsureCoreWebView2Async(None) ni Navigate("") dans les patchs load_html/load_url
   - Chargement uBlock Origin Lite unique par profil (is_profile_ubol_initialized / ubol_initialized)
   - Journalisation HRESULT vers %APPDATA%\\NetDrop\\logs\\browser.log
   - Restitution explicite du focus clavier Win32 (_focus_url_bar) + SW_SHOWNOACTIVATE (4)
   - Relais raccourcis Ctrl+T / Ctrl+W / Ctrl+L dans browser_adblock.py et app.py
2. Test E2E réel (EmbeddedBrowserFrame dans CTk topmost, vrais clics Win32 + vraies frappes clavier) :
   - Onglet 1 charge https://www.google.com/ (0 erreur 0x8007139F dans browser.log)
   - Création Onglet 2 (+) puis Onglet 3 (+) : aucun gel, page d'accueil locale, barre d'adresse vide/normal
   - uBOL chargé UNE SEULE FOIS (0 double AddBrowserExtensionAsync dans browser.log)
   - Clic Win32 dans entry_url -> frappe réelle 'youtube.com' -> Entrée -> navigation vers youtube.com
   - Alternance répétée Onglet 1 / 2 / 3 : 1 seul HWND enfant visible, Bounds exacts, focus Ctrl+L OK
   - Fermeture Onglet 2 puis Onglet 3 (×) : Onglet 1 reste parfaitement réactif
   - Fermeture du dernier onglet : réouverture propre d'un Nouvel onglet
"""

from __future__ import annotations

import ctypes
import sys
import time
from pathlib import Path

import customtkinter as ctk

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app  # noqa: E402
import browser_view  # noqa: E402
import ubol_manager  # noqa: E402

MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_WHEEL = 0x0800
KEYEVENTF_KEYUP = 0x0002
VK_CONTROL = 0x11
VK_RETURN = 0x0D
VK_L = 0x4C
VK_OEM_PERIOD = 0xBE


def _get_rect(hwnd: int) -> tuple[int, int, int, int]:
    class _RECT(ctypes.Structure):
        _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

    r = _RECT()
    ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(r))
    return (int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top))


def _visible_top_children(host_hwnd: int) -> list[int]:
    """Retourne les fenêtres enfants WebView2 (WinForms) visibles du host_frame (1 seule = l'onglet actif)."""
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


def _type_text_win32(text: str, root: ctk.CTk) -> None:
    """Envoie des frappes clavier Unicode indépendantes de la disposition (AZERTY/QWERTY)."""
    KEYEVENTF_UNICODE = 0x0004
    INPUT_KEYBOARD = 1

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", ctypes.c_ushort),
            ("wScan", ctypes.c_ushort),
            ("dwFlags", ctypes.c_ulong),
            ("time", ctypes.c_ulong),
            ("dwExtraInfo", ctypes.c_void_p),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [("ki", _KEYBDINPUT), ("pad", ctypes.c_byte * 32)]

    class _INPUT(ctypes.Structure):
        _fields_ = [("type", ctypes.c_ulong), ("u", _INPUT_UNION)]

    user32 = ctypes.windll.user32
    for ch in text:
        code = ord(ch)
        inp_dn = _INPUT(type=INPUT_KEYBOARD)
        inp_dn.u.ki = _KEYBDINPUT(wVk=0, wScan=code, dwFlags=KEYEVENTF_UNICODE, time=0, dwExtraInfo=None)
        inp_up = _INPUT(type=INPUT_KEYBOARD)
        inp_up.u.ki = _KEYBDINPUT(wVk=0, wScan=code, dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, time=0, dwExtraInfo=None)
        user32.SendInput(1, ctypes.byref(inp_dn), ctypes.sizeof(_INPUT))
        user32.SendInput(1, ctypes.byref(inp_up), ctypes.sizeof(_INPUT))
        root.update()
        time.sleep(0.025)


def _press_enter_win32(root: ctk.CTk) -> None:
    user32 = ctypes.windll.user32
    user32.keybd_event(VK_RETURN, 0, 0, 0)
    user32.keybd_event(VK_RETURN, 0, KEYEVENTF_KEYUP, 0)
    root.update()
    time.sleep(0.05)


def _click_widget(widget, root: ctk.CTk, rx: int = 60, ry: int = 14) -> None:
    user32 = ctypes.windll.user32
    root.lift()
    root.update()
    ax = widget.winfo_rootx() + rx
    ay = widget.winfo_rooty() + ry
    user32.SetCursorPos(ax, ay)
    time.sleep(0.04)
    user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
    time.sleep(0.08)
    for _ in range(5):
        root.update()
        time.sleep(0.02)


def test_1_static_architecture_checks() -> None:
    print("[Test 1] Audit statique v2.7.2 (singleton env, FIFO queue, uBOL 1x, browser.log, focus)...")
    bv_src = (ROOT / "browser_view.py").read_text(encoding="utf-8")
    ab_src = (ROOT / "browser_adblock.py").read_text(encoding="utf-8")
    ub_src = (ROOT / "ubol_manager.py").read_text(encoding="utf-8")
    app_src = (ROOT / "app.py").read_text(encoding="utf-8")

    assert app.APP_VERSION == "2.7.2", app.APP_VERSION
    assert '"shared_wv2_env": None' in bv_src and '"env_task": None' in bv_src
    assert '"init_queue": []' in bv_src and "def _drain_init_queue()" in bv_src
    assert "def _patched_load_html(" in bv_src and "def _patched_load_url(" in bv_src
    assert "NavigateToString(" in bv_src
    assert "get_browser_log_path" in bv_src and "_format_hresult" in bv_src
    assert "SW_SHOWNOACTIVATE" in bv_src and "ShowWindow(child_hwnd, 4 if visible else 0)" in bv_src
    assert "def _focus_url_bar(" in bv_src and "AttachThreadInput" in bv_src
    assert "def _release_new_tab_guard(" in bv_src and "bypass_debounce" in bv_src
    assert "rem_wv.Dispose()" in bv_src and "rem_form.Close()" in bv_src
    assert 'type: "shortcut"' in ab_src
    assert '"<Control-L>"' in app_src and '"<Control-W>"' in app_src
    assert "is_profile_ubol_initialized" in ub_src and "mark_profile_ubol_initialized" in ub_src

    # Test unitaire registre uBOL
    ubol_manager.reset_profile_ubol_state()
    assert ubol_manager.is_profile_ubol_initialized("test_prof") is False
    ubol_manager.mark_profile_ubol_initialized("test_prof")
    assert ubol_manager.is_profile_ubol_initialized("test_prof") is True
    ubol_manager.reset_profile_ubol_state()
    print("  OK -> Architecture singleton/FIFO/uBOL/logging/focus vérifiée")


def test_2_e2e_multitab_no_freeze_focus_and_close() -> None:
    print("[Test 2] E2E réel : 3 onglets, Google -> + -> + -> saisie 'youtube.com' -> switch -> close -> 0x8007139F=0...")
    import subprocess
    import tempfile
    import threading

    log_path = browser_view.get_browser_log_path()
    log_offset = log_path.stat().st_size if log_path.is_file() else 0

    tmp_prof_ctx = tempfile.TemporaryDirectory(prefix="nd_v262_prof_")
    tmp_prof_dir = tmp_prof_ctx.name

    ctk.set_appearance_mode("dark")
    root = ctk.CTk()
    root.title("NetDrop v2.7.2 Multi-Tab Focus Test")
    root.geometry("1120x780+50+35")
    root.attributes("-topmost", True)

    bf = browser_view.EmbeddedBrowserFrame(root, on_download_request=lambda _p: None)
    bf.pack(fill="both", expand=True)

    # Utiliser un profil isolé pour le test afin de ne pas entrer en conflit avec une instance NetDrop.exe déjà ouverte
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
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
        )
        threading.Thread(target=bf._read_events_loop, args=(proc, private), daemon=True).start()
        return proc

    bf._spawn_worker_proc = _isolated_spawn

    def pump(sec: float) -> None:
        end = time.monotonic() + sec
        while time.monotonic() < end:
            root.update()
            time.sleep(0.025)

    def wait_until(pred, timeout: float = 15.0) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            root.update()
            if pred():
                return True
            time.sleep(0.04)
        return False

    try:
        root.update()
        bf.set_visible(True)
        pump(1.2)

        # 1) Onglet 1 charge https://www.google.com/
        t1 = bf._active_tab_id
        bf.navigate("https://www.google.com/")
        ok_g = wait_until(lambda: "google." in str(bf._tabs.get(t1, {}).get("url") or "").lower() and not bf._tabs.get(t1, {}).get("loading"), 18.0)
        assert ok_g, f"Onglet 1 n'a pas chargé google.com : {bf._tabs.get(t1)}"
        pump(1.0)
        assert bf.entry_url.cget("state") == "normal"
        print(f"  [1] Onglet 1 Google OK : title={bf._tabs[t1]['title']!r} url={bf._tabs[t1]['url']!r}")

        # 2) Créer Onglet 2 via bouton '+' (sans gel)
        t0_tab2 = time.monotonic()
        bf.btn_new_tab.invoke()
        pump(0.4)
        assert len(bf._tab_order) == 2, f"Onglet 2 non créé : {bf._tab_order}"
        t2 = bf._active_tab_id
        assert t2 != t1
        # Attendre la libération du garde-fou tab_created (< 4s)
        assert wait_until(lambda: not bf._tab_init_pending, 6.0), "Garde-fou tab_init_pending bloqué sur Onglet 2 !"
        dt2 = time.monotonic() - t0_tab2
        pump(1.0)
        assert bf._tabs[t2]["url"] == "", f"URL de Nouvel onglet non vide : {bf._tabs[t2]}"
        assert bf.entry_url.cget("state") == "normal"
        assert bf.entry_url.get() == ""
        print(f"  [2] Onglet 2 ('Nouvel onglet') créé en {dt2:.2f}s, barre d'adresse vide & normal")

        # 3) Créer Onglet 3 via bouton '+' (sans gel)
        t0_tab3 = time.monotonic()
        bf.btn_new_tab.invoke()
        pump(0.4)
        assert len(bf._tab_order) == 3, f"Onglet 3 non créé : {bf._tab_order}"
        t3 = bf._active_tab_id
        assert t3 not in (t1, t2)
        assert wait_until(lambda: not bf._tab_init_pending, 6.0), "Garde-fou tab_init_pending bloqué sur Onglet 3 !"
        dt3 = time.monotonic() - t0_tab3
        pump(0.8)
        assert bf._tabs[t3]["url"] == ""
        assert bf.entry_url.cget("state") == "normal"
        print(f"  [3] Onglet 3 ('Nouvel onglet') créé en {dt3:.2f}s sans gel")

        # 4) Cliquer dans la barre d'adresse de l'Onglet 3, taper 'youtube.com' et appuyer sur Entrée
        _click_widget(bf.entry_url, root, rx=80, ry=16)
        _type_text_win32("youtube.com", root)
        typed_val = bf.entry_url.get()
        assert typed_val.lower() == "youtube.com", f"Saisie clavier perdue dans entry_url : {typed_val!r}"
        _press_enter_win32(root)
        ok_yt = wait_until(lambda: "youtube." in str(bf._tabs.get(t3, {}).get("url") or "").lower(), 15.0)
        assert ok_yt, f"Entrée sur Nouvel onglet n'a pas navigué vers youtube.com : {bf._tabs.get(t3)}"
        pump(1.2)
        print(f"  [4] Clic Win32 + frappe 'youtube.com' + Entrée OK -> {bf._tabs[t3]['url']!r}")

        # 5) Alterner plusieurs fois entre Onglet 1, Onglet 2, Onglet 3 : 1 seul enfant visible + Bounds exacts + Ctrl+L
        host_hwnd = int(bf.host_frame.winfo_id())
        host_r = _get_rect(host_hwnd)
        for tid_seq, expected_sub in ((t1, "google."), (t2, ""), (t3, "youtube."), (t1, "google.")):
            bf.switch_tab(tid_seq)
            pump(0.45)
            vis_kids = _visible_top_children(host_hwnd)
            assert len(vis_kids) == 1, f"Nombre d'onglets visibles inattendu sur {tid_seq} : {len(vis_kids)} ({vis_kids})"
            kr = _get_rect(vis_kids[0])
            assert abs(kr[0] - host_r[0]) <= 2 and abs(kr[1] - host_r[1]) <= 2 and abs(kr[2] - host_r[2]) <= 4, f"Bounds incorrects : {kr} vs {host_r}"
            cur_u = str(bf._tabs[tid_seq]["url"] or "").lower()
            if expected_sub:
                assert expected_sub in cur_u, cur_u
            assert bf.entry_url.cget("state") == "normal"
            # Vérifier raccourci Ctrl+L donne le focus à entry_url._entry
            bf.handle_shortcut("l")
            pump(0.1)
            assert root.focus_get() == bf.entry_url._entry, f"Ctrl+L n'a pas focalisé entry_url sur {tid_seq} : {root.focus_get()}"
        print("  [5] Alternance 1->2->3->1 OK : 1 seul HWND visible, Bounds exacts, Ctrl+L focus OK")

        # 6) Vérifier saisie clavier après switch vers Onglet 1
        _click_widget(bf.entry_url, root, rx=100, ry=16)
        bf.handle_shortcut("l")
        pump(0.08)
        _type_text_win32("ok", root)
        assert bf.entry_url.get().lower() == "ok", f"Frappe clavier après switch échouée : {bf.entry_url.get()!r}"
        # Restaurer l'URL de l'onglet 1
        bf._sync_toolbar_to_active_tab()

        # 7) Fermer Onglet 2 puis Onglet 3 avec close_tab ('×'), vérifier réactivité Onglet 1
        bf.close_tab(t2)
        pump(0.4)
        bf.close_tab(t3)
        pump(0.6)
        assert bf._tab_order == [t1], bf._tab_order
        assert bf._active_tab_id == t1
        assert bf.entry_url.cget("state") == "normal"
        vis_after = _visible_top_children(host_hwnd)
        assert len(vis_after) == 1, f"Attendu 1 onglet visible après fermeture 2 & 3 : {len(vis_after)}"
        print("  [6] Fermeture Onglet 2 & 3 OK -> Onglet 1 reste pleinement réactif")

        # 8) Fermer le dernier onglet -> doit ouvrir proprement un Nouvel onglet
        bf.close_tab(t1)
        pump(0.8)
        assert len(bf._tab_order) == 1 and bf._active_tab_id != t1, f"Nouvel onglet de secours non ouvert : {bf._tab_order}"
        assert bf._tabs[bf._active_tab_id]["url"] == ""
        assert bf.entry_url.cget("state") == "normal"
        print("  [7] Fermeture du dernier onglet -> Nouvel onglet ouvert proprement")

        # 9) Vérifier browser.log : 0 erreur 0x8007139F et <= 1 AddBrowserExtensionAsync
        log_tail = ""
        if log_path.is_file():
            raw = log_path.read_bytes()
            log_tail = raw[log_offset:].decode("utf-8", errors="replace")
        assert "0x8007139F" not in log_tail, f"Erreur HRESULT 0x8007139F détectée dans browser.log !\n{log_tail}"
        add_calls = log_tail.count("AddBrowserExtensionAsync(")
        assert add_calls <= 1, f"AddBrowserExtensionAsync rappelé {add_calls} fois !\n{log_tail}"
        print(f"  [8] browser.log propre : 0 erreur 0x8007139F, AddBrowserExtensionAsync={add_calls}")

    finally:
        bf.shutdown()
        try:
            root.destroy()
        except Exception:
            pass
        time.sleep(0.3)
        try:
            tmp_prof_ctx.cleanup()
        except Exception:
            pass


def main() -> None:
    test_1_static_architecture_checks()
    test_2_e2e_multitab_no_freeze_focus_and_close()
    print("\nALL V2.7.2 MULTITAB, FOCUS & NO-FREEZE TESTS PASSED!")


if __name__ == "__main__":
    main()
