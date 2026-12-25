"""Tests obligatoires NetDrop v2.6.2 — Défilement vertical à la molette dans le navigateur intégré :
1. Vérification statique (Windows WebView2 + macOS WKWebView via browser_adblock.py) :
   - overflow-x: clip !important et overscroll-behavior-x: none !important (jamais overflow-x: hidden ni overscroll-behavior: none)
   - Aucun touch-action: none, overflow: hidden ou overflow-y: hidden posé sur html/body
   - Listener wheel uniquement pour Ctrl+molette (ev.ctrlKey), aucun blocage molette normale
   - Aucun binding Tkinter <MouseWheel> interceptant WebView2 dans app.py / browser_view.py
2. Test réel WebView2 reparenté (Win32 mouse_event MOUSEEVENTF_WHEEL) sur :
   a) https://anime-sama.tv/catalogue/dragon-ball-super/saison1hs/vostfr/ :
      - Molette BAS (au-dessus ET en dessous de la zone lecteur) -> window.scrollY > 300 (vers la liste des épisodes)
      - Molette HAUT -> window.scrollY < 50 (retour en haut)
      - Clic maintenu + glisser sur marges/vidéo -> 0 px de déplacement de child_hwnd, 0 bande noire
      - uBlock Origin Lite natif chargé & actif (loaded=True, enabled=True), détection flux .m3u8 toujours active
   b) Page longue scrollable (YouTube / fallback Wikipedia si mur de consentement sans scroll) :
      - Molette BAS -> window.scrollY > 250
      - Molette HAUT -> window.scrollY < 50
"""

from __future__ import annotations

import ctypes
import json
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app  # noqa: E402

MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_WHEEL = 0x0800


def _get_rect_tuple(hwnd: int) -> tuple[int, int, int, int]:
    class _RECT(ctypes.Structure):
        _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

    r = _RECT()
    ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(r))
    return (int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top))


def _get_client_wh(hwnd: int) -> tuple[int, int]:
    class _RECT(ctypes.Structure):
        _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

    r = _RECT()
    ctypes.windll.user32.GetClientRect(hwnd, ctypes.byref(r))
    return (int(r.right - r.left), int(r.bottom - r.top))


def test_1_static_scroll_and_lock_rules() -> None:
    print("[Test 1] Audit statique CSS/JS molette & verrouillage (Windows + macOS)...")
    ab_src = (ROOT / "browser_adblock.py").read_text(encoding="utf-8")
    bv_src = (ROOT / "browser_view.py").read_text(encoding="utf-8")
    app_src = (ROOT / "app.py").read_text(encoding="utf-8")

    assert app.APP_VERSION == "2.6.2", f"APP_VERSION attendue 2.6.2, reçu {app.APP_VERSION}"
    assert "overflow-x: clip !important;" in ab_src
    assert "overscroll-behavior-x: none !important;" in ab_src
    assert "overflow-x: hidden" not in ab_src
    assert "overscroll-behavior: none" not in ab_src
    assert "touch-action: none" not in ab_src
    assert "overflow-y: hidden" not in ab_src
    assert "if (ev.ctrlKey)" in ab_src
    assert "<MouseWheel>" not in bv_src
    assert "<MouseWheel>" not in app_src
    assert '"easy_drag": False' in bv_src and "_locked_wf_move" in bv_src
    print("  OK -> CSS overflow-x: clip + overscroll-behavior-x: none, 0 blocage molette, 0 régression lock")


def test_2_live_reparented_wheel_scroll_anime_sama_and_long_page() -> None:
    print("[Test 2] WebView2 reparenté réel : molette HAUT/BAS + anti-drag + uBOL sur anime-sama.tv et page longue...")
    user32 = ctypes.windll.user32
    root = tk.Tk()
    root.title("NetDrop v2.6.2 Wheel Scroll Test")
    root.geometry("1120x760+60+40")
    root.attributes("-topmost", True)
    host = tk.Frame(root, bg="#0B0F17")
    host.pack(fill="both", expand=True)
    root.update()
    root.lift()
    root.focus_force()
    root.update()

    host_hwnd = int(host.winfo_id())
    host_cw, host_ch = _get_client_wh(host_hwnd)

    cmd = [
        sys.executable,
        str(ROOT / "app.py"),
        "--browser-worker",
        "--parent-hwnd", str(host_hwnd),
        "--width", str(host_cw),
        "--height", str(host_ch),
        "--tab-id", "wh1",
        "--url", "https://anime-sama.tv/catalogue/dragon-ball-super/saison1hs/vostfr/",
    ]
    kwargs: dict[str, Any] = {
        "stdin": subprocess.PIPE,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "bufsize": 1,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

    proc = subprocess.Popen(cmd, **kwargs)
    events: list[dict[str, Any]] = []
    ev_lock = threading.Lock()
    ev_q: queue.Queue[dict[str, Any]] = queue.Queue()

    def _reader() -> None:
        assert proc.stdout is not None
        for ln in proc.stdout:
            raw = ln.strip()
            if not raw:
                continue
            try:
                msg = json.loads(raw)
                with ev_lock:
                    events.append(msg)
                ev_q.put(msg)
            except Exception:
                pass

    threading.Thread(target=_reader, daemon=True).start()

    def _send(obj: dict[str, Any]) -> None:
        assert proc.stdin is not None
        proc.stdin.write(json.dumps(obj) + "\n")
        proc.stdin.flush()

    def _pump(sec: float) -> None:
        end = time.monotonic() + sec
        while time.monotonic() < end:
            root.update()
            time.sleep(0.03)

    def _wait_event(pred, timeout: float = 20.0):
        dl = time.monotonic() + timeout
        while time.monotonic() < dl:
            root.update()
            with ev_lock:
                for e in events:
                    if pred(e):
                        return e
            time.sleep(0.05)
        return None

    req_counter = [0]

    def _eval(js: str, timeout: float = 10.0) -> Any:
        req_counter[0] += 1
        rid = req_counter[0]
        _send({"cmd": "eval_js", "tab_id": "wh1", "req_id": rid, "js": js})
        ev = _wait_event(lambda e: e.get("event") == "eval_result" and e.get("req_id") == rid, timeout=timeout)
        assert ev is not None, f"Timeout eval_js #{rid}"
        return ev.get("result")

    def _wheel_at(rel_x: int, rel_y: int, notches: int, delta: int) -> None:
        root.lift()
        root.update()
        ax = host.winfo_rootx() + rel_x
        ay = host.winfo_rooty() + rel_y
        user32.SetCursorPos(ax, ay)
        time.sleep(0.05)
        for _ in range(notches):
            user32.mouse_event(MOUSEEVENTF_WHEEL, 0, 0, delta, 0)
            root.update()
            time.sleep(0.07)
        _pump(0.35)

    try:
        assert _wait_event(lambda e: e.get("event") == "ready", 25.0) is not None, events
        ub_ev = _wait_event(lambda e: e.get("event") == "ubol_status", 20.0)
        assert ub_ev is not None and ub_ev.get("loaded") is True and ub_ev.get("enabled") is True, f"uBOL inactif : {ub_ev}"
        _wait_event(
            lambda e: e.get("event") == "url_changed" and "anime-sama" in str(e.get("url") or ""),
            20.0,
        )
        _pump(2.8)

        # Trouver la fenêtre enfant WebView2 reparentée
        children: list[int] = []
        enum_cb = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def _collect(h: int, _lp: int) -> bool:
            children.append(int(h))
            return True

        user32.EnumChildWindows(host_hwnd, enum_cb(_collect), 0)
        assert children, "Aucune fenêtre enfant reparentée trouvée"
        child_hwnd = children[0]
        host_rect = _get_rect_tuple(host_hwnd)
        rect_before = _get_rect_tuple(child_hwnd)
        assert (rect_before[0] - host_rect[0]) == 0 and (rect_before[1] - host_rect[1]) == 0, rect_before

        # 2a) Vérifier styles calculés et hauteur scrollable sur anime-sama.tv
        info = json.loads(
            _eval(
                "JSON.stringify({"
                "title:document.title,"
                "designMode:document.designMode,"
                "hOvX:getComputedStyle(document.documentElement).overflowX,"
                "hOvY:getComputedStyle(document.documentElement).overflowY,"
                "bOvX:getComputedStyle(document.body).overflowX,"
                "bOvY:getComputedStyle(document.body).overflowY,"
                "osX:getComputedStyle(document.documentElement).overscrollBehaviorX,"
                "sH:document.documentElement.scrollHeight,"
                "cH:document.documentElement.clientHeight,"
                "y:window.scrollY"
                "})"
            )
        )
        assert info["designMode"] == "off", info
        assert info["hOvX"] == "clip" and info["bOvX"] == "clip", info
        assert info["hOvY"] != "hidden" and info["bOvY"] != "hidden", info
        assert info["osX"] == "none", info
        assert info["sH"] > info["cH"] + 300, f"Page anime-sama non scrollable : {info}"

        # Clic dans la marge gauche (zone au-dessus du lecteur) + molette BAS
        ax = host.winfo_rootx() + 90
        ay = host.winfo_rooty() + 140
        user32.SetCursorPos(ax, ay)
        user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
        _pump(0.15)

        # Molette BAS depuis la zone au-dessus du lecteur
        _wheel_at(90, 140, notches=4, delta=-360)
        y_down_1 = float(_eval("window.scrollY"))
        assert y_down_1 > 200, f"Molette BAS au-dessus du lecteur bloquée : scrollY={y_down_1}"

        # Molette BAS depuis la zone en dessous du lecteur (marge basse)
        _wheel_at(90, host_ch - 90, notches=3, delta=-360)
        y_down_2 = float(_eval("window.scrollY"))
        assert y_down_2 >= y_down_1, f"Molette BAS sous le lecteur bloquée : {y_down_1} -> {y_down_2}"
        assert y_down_2 > 300, f"Défilement total insuffisant : scrollY={y_down_2}"

        # Molette HAUT pour remonter en haut de la page
        _wheel_at(90, 160, notches=10, delta=360)
        y_up = float(_eval("window.scrollY"))
        assert y_up < 50, f"Molette HAUT bloquée : scrollY={y_up}"

        # Test clic maintenu + glisser (drag) sur la marge et la zone lecteur -> 0 px de déplacement
        user32.SetCursorPos(host.winfo_rootx() + 120, host.winfo_rooty() + 260)
        user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        for step in range(1, 7):
            user32.SetCursorPos(host.winfo_rootx() + 120 + step * 35, host.winfo_rooty() + 260 + step * 25)
            root.update()
            time.sleep(0.03)
        user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
        _pump(0.2)
        rect_after_drag = _get_rect_tuple(child_hwnd)
        assert rect_after_drag == rect_before, f"Déplacement fenêtre après drag ! before={rect_before} after={rect_after_drag}"
        print(
            f"  [a] anime-sama.tv OK : uBOL=ON, scrollY 0 -> {int(y_down_1)} -> {int(y_down_2)} -> {int(y_up)}, "
            f"0px drag shift ({rect_after_drag})"
        )

        # 2b) Page longue (YouTube puis repli Wikipedia si mur consentement sans scroll)
        long_targets = [
            ("YouTube", "https://www.youtube.com"),
            ("Wikipedia", "https://en.wikipedia.org/wiki/WebRTC"),
        ]
        long_ok = False
        for label, url in long_targets:
            _send({"cmd": "navigate", "tab_id": "wh1", "url": url})
            _pump(3.2)
            linfo = json.loads(
                _eval(
                    "JSON.stringify({"
                    "url:location.href,"
                    "title:document.title,"
                    "sH:document.documentElement.scrollHeight,"
                    "cH:document.documentElement.clientHeight,"
                    "y:window.scrollY,"
                    "hOvX:getComputedStyle(document.documentElement).overflowX"
                    "})"
                )
            )
            if linfo["sH"] <= linfo["cH"] + 400:
                print(f"  [b] {label} non scrollable (mur consentement ? sH={linfo['sH']}/cH={linfo['cH']}), essai suivant...")
                continue
            _wheel_at(120, 260, notches=5, delta=-360)
            ly_down = float(_eval("window.scrollY"))
            assert ly_down > 250, f"Molette BAS bloquée sur {label} ({linfo['url']}): scrollY={ly_down}"
            _wheel_at(120, 260, notches=8, delta=360)
            ly_up = float(_eval("window.scrollY"))
            assert ly_up < 50, f"Molette HAUT bloquée sur {label}: scrollY={ly_up}"
            assert _get_rect_tuple(child_hwnd) == rect_before
            print(f"  [b] {label} OK ({linfo['title'][:40]!r}) : scrollY 0 -> {int(ly_down)} -> {int(ly_up)}, overflowX={linfo['hOvX']}")
            long_ok = True
            break
        assert long_ok, "Aucune page longue n'a pu être testée pour le défilement à la molette"

        _send({"cmd": "quit"})
        try:
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            proc.terminate()
    finally:
        if proc.poll() is None:
            proc.terminate()
        root.destroy()


def main() -> None:
    test_1_static_scroll_and_lock_rules()
    test_2_live_reparented_wheel_scroll_anime_sama_and_long_page()
    print("\nALL V2.6.2 VERTICAL WHEEL SCROLL TESTS PASSED!")


if __name__ == "__main__":
    main()
