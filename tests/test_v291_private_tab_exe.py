"""Tests obligatoires NetDrop v2.9.3 — Onglet privé natif WebView2 dans dist\\NetDrop.exe.

Vérifie :
1. Audit statique (aucun _priv_proc, CoreWebView2ControllerOptions IsInPrivateModeEnabled=True,
   dispatch précoce --browser-worker + freeze_support() avant import customtkinter,
   customtkinter ignoré en mode worker, collect_data_files/collect-data customtkinter).
2. Test E2E réel avec l'exécutable compilé dist\\NetDrop.exe --browser-worker :
   - Ouvre Facebook (onglet normal 1), Nouvel onglet (onglet normal 2), puis 2× Onglet privé
     dans LE MÊME processus worker (zéro nouveau processus NetDrop.exe !).
   - Aucune fenêtre "Unhandled exception in script" ni "Microsoft .NET Framework".
   - Vérifie l'isolation réelle : tab_info.in_private_enabled == False (normal) vs True (privé),
     cookie / localStorage écrits sur l'onglet normal NON visibles sur l'onglet privé,
     page d'accueil privée titrée "Onglet privé".
   - Ferme rapidement les 2 onglets privés (close_tab) -> zéro KeyError / 0x8007139F dans browser.log.
3. Test de lancement GUI réel de dist\\NetDrop.exe (sans toucher à un autre NetDrop.exe éventuel) :
   - Vérifie zéro popup d'erreur au démarrage et nettoie uniquement son propre PID.
"""

from __future__ import annotations

import ctypes
import json
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST_EXE = ROOT / "dist" / "NetDrop" / "NetDrop.exe"
DIST_SETUP = ROOT / "dist" / "NetDrop_Setup.exe"
THEME_DIR = ROOT / "dist" / "NetDrop" / "_internal" / "customtkinter" / "assets" / "themes"
sys.path.insert(0, str(ROOT))

import browser_view  # noqa: E402


def _find_error_popups() -> list[str]:
    user32 = ctypes.windll.user32
    found: list[str] = []
    cb = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def _enum(hwnd: int, _lp: int) -> bool:
        if user32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, buf, 256)
            title = buf.value.strip()
            low = title.lower()
            if any(k in low for k in ("unhandled exception", "microsoft .net framework", "failed to execute script")):
                found.append(title)
        return True

    user32.EnumWindows(cb(_enum), 0)
    return found


def _count_child_exe_pids(parent_pid: int) -> list[int]:
    """Retourne les PIDs NetDrop.exe dont ParentProcessId == parent_pid."""
    ps_cmd = (
        f"Get-CimInstance Win32_Process -Filter \"Name='NetDrop.exe' AND ParentProcessId={parent_pid}\" "
        "| Select-Object -ExpandProperty ProcessId"
    )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps_cmd],
        capture_output=True, text=True, timeout=10,
    )
    pids: list[int] = []
    for ln in proc.stdout.splitlines():
        ln = ln.strip()
        if ln.isdigit():
            pids.append(int(ln))
    return pids


def test_1_static_inprivate_and_pyinstaller() -> None:
    print("[Test 1] Audit statique (InPrivate natif, early dispatch, freeze_support, spec)...")
    bv_src = (ROOT / "browser_view.py").read_text(encoding="utf-8")
    app_src = (ROOT / "app.py").read_text(encoding="utf-8")
    spec_src = (ROOT / "NetDrop.spec").read_text(encoding="utf-8")
    ps1_src = (ROOT / "build_exe.ps1").read_text(encoding="utf-8")

    assert "_priv_proc" not in bv_src, "Ancien sous-processus _priv_proc encore présent dans browser_view.py"
    assert "CreateCoreWebView2ControllerOptions" in bv_src
    assert "IsInPrivateModeEnabled = True" in bv_src
    assert 'EnsureCoreWebView2Async(state["shared_wv2_env"], ctrl_opts)' in bv_src
    assert '_IS_BROWSER_WORKER = "--browser-worker" in sys.argv' in bv_src
    assert "IsGeneralAutofillEnabled" in bv_src
    assert "IsPasswordAutosaveEnabled" in bv_src

    assert "multiprocessing.freeze_support()" in app_src
    assert app_src.index("--browser-worker") < app_src.index("import customtkinter as ctk"), (
        "Le dispatch --browser-worker doit précéder import customtkinter"
    )

    assert "collect_data_files('customtkinter')" in spec_src
    assert "COLLECT(" in spec_src and "exclude_binaries=True" in spec_src, "NetDrop.spec doit être en mode --onedir"
    assert 'dist\\NetDrop\\*' in (ROOT / "NetDrop.iss").read_text(encoding="utf-8"), "NetDrop.iss doit embarquer dist\\NetDrop\\*"
    assert DIST_EXE.is_file(), f"{DIST_EXE} introuvable"
    assert (THEME_DIR / "blue.json").is_file(), f"blue.json manquant dans {THEME_DIR}"
    assert DIST_SETUP.is_file(), f"{DIST_SETUP} introuvable"
    assert 'top:68px' in bv_src and 'top = "68px"' in bv_src, "Bouton flottant Télécharger non décalé à top: 68px"
    assert "DocumentTitleChanged" in bv_src and "SourceChanged" in bv_src
    assert "DownloadStarting" in bv_src and "build_error_html" in bv_src
    assert "track_modal" in app_src and "suspend_for_modal" in bv_src
    assert "page_clicked" in bv_src and "stream_cleared" in bv_src
    import app
    ver_tuple = tuple(int(p) for p in app.APP_VERSION.split(".")[:3])
    assert ver_tuple >= (2, 9, 1), f"APP_VERSION attendue >= 2.9.1, reçu {app.APP_VERSION}"
    print("  OK")


def test_2_compiled_exe_worker_inprivate_and_isolation() -> None:
    print("[Test 2] Exécutable compilé dist\\NetDrop.exe --browser-worker (InPrivate + isolation + fermeture rapide)...")
    log_path = browser_view.get_browser_log_path()
    log_offset = log_path.stat().st_size if log_path.is_file() else 0

    root = tk.Tk()
    root.title("NetDrop v2.9.3 EXE Worker Host")
    root.geometry("1040x700+80+40")
    host = tk.Frame(root, bg="#0B0F17")
    host.pack(fill="both", expand=True)
    root.update()
    host_hwnd = int(host.winfo_id())

    cmd = [
        str(DIST_EXE), "--browser-worker",
        "--parent-hwnd", str(host_hwnd),
        "--width", "1000", "--height", "640",
        "--tab-id", "tab_1",
        "--url", "https://example.com/",
    ]
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )

    events: list[dict] = []
    stderr_lines: list[str] = []
    ev_lock = threading.Lock()

    def _read_out() -> None:
        assert proc.stdout is not None
        for ln in proc.stdout:
            ln = ln.strip()
            if not ln:
                continue
            try:
                msg = json.loads(ln)
            except Exception:
                continue
            with ev_lock:
                events.append(msg)

    def _read_err() -> None:
        assert proc.stderr is not None
        for ln in proc.stderr:
            stderr_lines.append(ln.rstrip())

    threading.Thread(target=_read_out, daemon=True).start()
    threading.Thread(target=_read_err, daemon=True).start()

    def _send(payload: dict) -> None:
        assert proc.stdin is not None
        proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        proc.stdin.flush()

    def _wait_ev(pred, timeout: float = 20.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            root.update()
            with ev_lock:
                for ev in events:
                    if pred(ev):
                        return ev
            time.sleep(0.05)
        return None

    try:
        # 1) Attendre ready sur tab_1 (normal, example.com)
        assert _wait_ev(lambda e: e.get("event") == "ready" and e.get("tab_id") == "tab_1", 25.0) is not None, (
            f"Worker EXE non prêt. Events={events[-5:]} Stderr={stderr_lines[-5:]}"
        )
        assert _wait_ev(lambda e: e.get("event") == "loading_changed" and e.get("tab_id") == "tab_1" and e.get("loading") is False, 20.0) is not None

        # Poser un cookie de session + localStorage sur l'onglet normal
        _send({"cmd": "tab_info", "tab_id": "tab_1", "req_id": 1})
        ti1 = _wait_ev(lambda e: e.get("event") == "tab_info" and e.get("req_id") == 1, 10.0)
        assert ti1 is not None and ti1.get("in_private_enabled") is False, f"tab_1 info inattendu: {ti1}"

        _send({
            "cmd": "eval_js",
            "tab_id": "tab_1",
            "req_id": 10,
            "js": "document.cookie = 'nd_iso_test=normal_only; path=/'; localStorage.setItem('nd_iso_ls', 'normal_val'); 'SET_OK'",
        })
        assert _wait_ev(lambda e: e.get("event") == "eval_result" and e.get("req_id") == 10, 10.0) is not None

        # Compter les processus enfants PyInstaller AVANT d'ouvrir les onglets privés (1 bootloader -> 1 child Python en --onefile)
        sub_pids_before = _count_child_exe_pids(proc.pid)

        # 2) Créer Nouvel onglet normal (tab_2), naviguer vers facebook.com et vérifier titre mis à jour
        _send({"cmd": "create_tab", "tab_id": "tab_2", "url": "", "private": False, "activate": True})
        assert _wait_ev(lambda e: e.get("event") == "tab_created" and e.get("tab_id") == "tab_2", 15.0) is not None
        _send({"cmd": "navigate", "tab_id": "tab_2", "url": "https://www.facebook.com/"})
        fb_ev = _wait_ev(
            lambda e: e.get("event") == "url_changed" and e.get("tab_id") == "tab_2" and "facebook" in str(e.get("title") or "").lower(),
            20.0,
        )
        assert fb_ev is not None, f"Titre Facebook non mis à jour sur tab_2"

        # 3) Cliquer 3 fois sur "Onglet privé" (tab_p1, tab_p2, tab_p3) dans LE MÊME processus EXE
        _send({"cmd": "create_tab", "tab_id": "tab_p1", "url": "", "private": True, "activate": True})
        assert _wait_ev(lambda e: e.get("event") == "tab_created" and e.get("tab_id") == "tab_p1", 15.0) is not None
        time.sleep(0.3)
        _send({"cmd": "create_tab", "tab_id": "tab_p2", "url": "", "private": True, "activate": True})
        assert _wait_ev(lambda e: e.get("event") == "tab_created" and e.get("tab_id") == "tab_p2", 15.0) is not None
        time.sleep(0.3)
        _send({"cmd": "create_tab", "tab_id": "tab_p3", "url": "", "private": True, "activate": True})
        assert _wait_ev(lambda e: e.get("event") == "tab_created" and e.get("tab_id") == "tab_p3", 15.0) is not None
        time.sleep(0.6)

        # Bascule rapide 10 fois entre les 3 onglets + masquage section Envoyer/Télécharger + resize
        for idx in range(10):
            target_t = ["tab_1", "tab_2", "tab_p1"][idx % 3]
            _send({"cmd": "switch_tab", "tab_id": target_t})
            time.sleep(0.04)
        _send({"cmd": "set_visible", "visible": False})
        time.sleep(0.15)
        _send({"cmd": "set_visible", "visible": True})
        _send({"cmd": "resize", "width": 1120, "height": 680})
        time.sleep(0.15)
        _send({"cmd": "close_tab", "tab_id": "tab_p3"})
        time.sleep(0.1)

        # Aucun processus enfant NetDrop.exe supplémentaire (tout est dans le même worker EXE)
        sub_pids_after = _count_child_exe_pids(proc.pid)
        sub_pids_from_child = _count_child_exe_pids(sub_pids_before[0]) if len(sub_pids_before) == 1 else []
        assert sub_pids_after == sub_pids_before and not sub_pids_from_child, (
            f"Un sous-processus NetDrop.exe a été relancé : before={sub_pids_before} after={sub_pids_after} nested={sub_pids_from_child}"
        )

        # Aucune popup d'erreur
        popups = _find_error_popups()
        assert not popups, f"Popups d'erreur détectées : {popups}"

        # Vérifier page d'accueil privée + IsInPrivateModeEnabled == True (attendre init WebView2 sur STA)
        tip1 = None
        for idx in range(40):
            _send({"cmd": "tab_info", "tab_id": "tab_p1", "req_id": 200 + idx})
            tip1 = _wait_ev(lambda e, r=200 + idx: e.get("event") == "tab_info" and e.get("req_id") == r, 5.0)
            if tip1 and tip1.get("ready"):
                break
            time.sleep(0.25)
        assert tip1 is not None and tip1.get("ready") and tip1.get("in_private_enabled") is True, f"tab_p1 n'est pas InPrivate: {tip1}"

        tip2 = None
        for idx in range(40):
            _send({"cmd": "tab_info", "tab_id": "tab_p2", "req_id": 300 + idx})
            tip2 = _wait_ev(lambda e, r=300 + idx: e.get("event") == "tab_info" and e.get("req_id") == r, 5.0)
            if tip2 and tip2.get("ready"):
                break
            time.sleep(0.25)
        assert tip2 is not None and tip2.get("ready") and tip2.get("in_private_enabled") is True, f"tab_p2 n'est pas InPrivate: {tip2}"

        _send({"cmd": "eval_js", "tab_id": "tab_p2", "req_id": 11, "js": "document.title"})
        t_priv = _wait_ev(lambda e: e.get("event") == "eval_result" and e.get("req_id") == 11, 10.0)
        assert t_priv is not None and t_priv.get("result") == "Onglet privé", f"Titre privé inattendu: {t_priv}"

        # Vérifier l'isolation réelle cookies + localStorage sur https://example.com
        _send({"cmd": "navigate", "tab_id": "tab_p1", "url": "https://example.com/"})
        assert _wait_ev(lambda e: e.get("event") == "loading_changed" and e.get("tab_id") == "tab_p1" and e.get("loading") is False, 20.0) is not None
        time.sleep(0.5)
        _send({
            "cmd": "eval_js",
            "tab_id": "tab_p1",
            "req_id": 12,
            "js": "JSON.stringify({ck: document.cookie, ls: localStorage.getItem('nd_iso_ls')})",
        })
        iso_res = _wait_ev(lambda e: e.get("event") == "eval_result" and e.get("req_id") == 12, 10.0)
        assert iso_res is not None, "Pas de réponse eval_js isolation"
        iso_data = json.loads(iso_res.get("result") or "{}")
        assert "nd_iso_test" not in str(iso_data.get("ck") or ""), f"Fuite cookie vers onglet privé : {iso_data}"
        assert iso_data.get("ls") is None, f"Fuite localStorage vers onglet privé : {iso_data}"

        # Nettoyer le cookie de test sur tab_1
        _send({"cmd": "eval_js", "tab_id": "tab_1", "req_id": 13, "js": "document.cookie='nd_iso_test=; max-age=0; path=/'; localStorage.removeItem('nd_iso_ls'); 'CLEAN'"})
        _wait_ev(lambda e: e.get("event") == "eval_result" and e.get("req_id") == 13, 8.0)

        # 4) Ouvrir & fermer rapidement 5 onglets supplémentaires (y compris un onglet média/audio)
        for i in range(5):
            qid = f"tab_q_{i}"
            _send({"cmd": "create_tab", "tab_id": qid, "url": "", "private": (i % 2 == 1), "activate": True})
            time.sleep(0.05)
        for i in range(5):
            _send({"cmd": "close_tab", "tab_id": f"tab_q_{i}"})
            time.sleep(0.04)

        # Fermeture rapide des deux onglets privés (simule x puis Ctrl+W)
        _send({"cmd": "close_tab", "tab_id": "tab_p2"})
        time.sleep(0.05)
        _send({"cmd": "close_tab", "tab_id": "tab_p1"})
        time.sleep(1.0)
        root.update()
        assert proc.poll() is None, "Le worker EXE a crashé après fermeture des onglets privés!"
        popups = _find_error_popups()
        assert not popups, f"Popups d'erreur après fermeture rapide : {popups}"

        # Vérifier browser.log (tranche en OCTETS car log_offset = st_size)
        if log_path.is_file():
            new_log = log_path.read_bytes()[log_offset:].decode("utf-8", errors="replace")
            assert "KeyError" not in new_log, f"KeyError dans browser.log:\n{new_log}"
            assert "ValueError" not in new_log, f"ValueError dans browser.log:\n{new_log}"
            assert "0x8007139F" not in new_log, f"0x8007139F dans browser.log:\n{new_log}"
            assert "IsInPrivateModeEnabled=True" in new_log, f"Trace InPrivate absente dans browser.log:\n{new_log}"
        assert not any("KeyError" in ln or "FileNotFoundError" in ln for ln in stderr_lines), (
            f"Erreur stderr détectée: {stderr_lines}"
        )
        print("  OK -> 3 onglets privés InPrivate + Facebook titre + 10 bascules + 5 ouvertures/fermetures rapides + isolation OK, 0 popup")
    finally:
        try:
            _send({"cmd": "quit"})
            proc.wait(timeout=4.0)
        except Exception:
            proc.terminate()
        try:
            root.destroy()
        except Exception:
            pass


def test_3_compiled_exe_gui_smoke() -> None:
    print("[Test 3] Lancement GUI réel de dist\\NetDrop.exe (zéro popup d'exception)...")
    proc = subprocess.Popen([str(DIST_EXE)], cwd=str(ROOT))
    try:
        deadline = time.monotonic() + 16.0
        seen_window = False
        while time.monotonic() < deadline:
            popups = _find_error_popups()
            assert not popups, f"Popup d'erreur au lancement de NetDrop.exe : {popups}"
            if proc.poll() is not None:
                raise AssertionError(f"NetDrop.exe s'est fermé prématurément (code={proc.returncode})")
            # En --onefile, la fenêtre appartient au processus enfant du bootloader PyInstaller
            tree_pids = {proc.pid, *_count_child_exe_pids(proc.pid)}
            user32 = ctypes.windll.user32
            found_main = []
            cb = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

            def _enum_main(hwnd: int, _lp: int) -> bool:
                pid_buf = ctypes.c_ulong(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_buf))
                if pid_buf.value in tree_pids and user32.IsWindowVisible(hwnd):
                    buf = ctypes.create_unicode_buffer(256)
                    user32.GetWindowTextW(hwnd, buf, 256)
                    if "netdrop" in buf.value.lower():
                        found_main.append(buf.value)
                return True

            user32.EnumWindows(cb(_enum_main), 0)
            if found_main:
                seen_window = True
                break
            time.sleep(0.5)
        assert seen_window or len(_count_child_exe_pids(proc.pid)) >= 1, "NetDrop.exe non démarré"
        time.sleep(1.5)
        assert not _find_error_popups(), f"Popup d'erreur après ouverture GUI : {_find_error_popups()}"
        state_lbl = "fenêtre visible" if seen_window else "démarré réduit (System Tray)"
        print(f"  OK -> GUI NetDrop.exe {state_lbl}, zéro popup d'exception")
    finally:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            capture_output=True, text=True, timeout=10,
        )


def main() -> None:
    test_1_static_inprivate_and_pyinstaller()
    test_2_compiled_exe_worker_inprivate_and_isolation()
    test_3_compiled_exe_gui_smoke()
    print("\nALL V2.9.3 COMPILED EXE PRIVATE TAB TESTS PASSED!")


if __name__ == "__main__":
    main()
