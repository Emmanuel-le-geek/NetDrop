"""Tests automatisés — Gestion des erreurs WebView2, pages CAPTCHA (429/403/503), UA propre & barre d'adresse.

Vérifie :
1. Tests unitaires sur `should_show_custom_error_page`, `format_network_error_reason`,
   `sanitize_webview_user_agent`, `is_captcha_or_challenge_url` et `AdBlocker`.
2. Test E2E réel dans l'exécutable compilé `dist\\NetDrop\\NetDrop.exe --browser-worker` :
   - Onglet privé natif (`IsInPrivateModeEnabled == True`), User-Agent propre, `navigator.webdriver` faux/absent.
   - Réponses serveur HTTP 429 (`/sorry/index`), 403 (`/cf-403`), 503 (`/cf-503`) affichées telles quelles
     (jamais écrasées par "Page inaccessible" / "Erreur réseau : Unknown").
   - Recherche Google en onglet privé : jamais écrasée par "Page inaccessible" / "Erreur réseau : Unknown".
   - Adresse inexistante (`https://domaine-inexistant-test.invalid`) : affiche "Page inaccessible"
     avec `HostNameNotResolved`, conserve l'URL dans `tab_info` et `url_changed`, et le bouton
     "Réessayer" déclenche bien une nouvelle tentative de chargement vers cette même URL.
   - Aucune fenêtre d'erreur `.NET Framework` / `Unhandled exception`.
"""

from __future__ import annotations

import ctypes
import http.server
import json
import socketserver
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DIST_EXE = ROOT / "dist" / "NetDrop" / "NetDrop.exe"
sys.path.insert(0, str(ROOT))

import browser_adblock as ba  # noqa: E402
import browser_view as bv  # noqa: E402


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


def test_1_unit_error_classification_and_captcha_exemptions() -> None:
    print("[Test 1] Unitaires : classification erreurs WebView2, UA propre, exemptions CAPTCHA...")

    # HTTP >= 200 (dont 400/403/404/429/500/503) ne doit JAMAIS déclencher "Page inaccessible"
    for code in (200, 302, 400, 403, 404, 429, 500, 503):
        for status in ("Unknown", "ErrorHttpInvalidServerResponse", "HostNameNotResolved", ""):
            assert bv.should_show_custom_error_page(status, code, "https://www.google.com/sorry/index") is False, (
                f"Ne doit pas écraser HTTP {code} (status={status})"
            )

    # Unknown / OperationCanceled / auth avec http_code == 0 -> ne jamais écraser
    for status in ("", "Unknown", "OperationCanceled", "ValidAuthenticationCredentialsRequired", "ValidProxyAuthenticationRequired"):
        assert bv.should_show_custom_error_page(status, 0, "https://example.com/") is False, (
            f"Ne doit pas afficher Page inaccessible pour {status!r}"
        )

    # URLs locales -> jamais Page inaccessible
    assert bv.should_show_custom_error_page("HostNameNotResolved", 0, "about:blank") is False
    assert bv.should_show_custom_error_page("HostNameNotResolved", 0, "data:text/html,ok") is False
    assert bv.should_show_custom_error_page("HostNameNotResolved", 0, "") is False

    # Vraies erreurs réseau / DNS / SSL sans réponse HTTP serveur -> Page inaccessible
    for status in (
        "HostNameNotResolved",
        "CannotConnect",
        "ConnectionAborted",
        "ConnectionReset",
        "Disconnected",
        "Timeout",
        "ServerUnreachable",
        "CertificateCommonNameIsIncorrect",
        "CertificateExpired",
        "CertificateIsInvalid",
        "ErrorHttpInvalidServerResponse",
    ):
        assert bv.should_show_custom_error_page(status, 0, "https://domaine-inexistant-test.invalid") is True, (
            f"Devrait afficher Page inaccessible pour {status!r}"
        )
        reason = bv.format_network_error_reason(status)
        assert status in reason and "IA" not in reason.split()

    # User-Agent propre (ne modifie pas un UA Chromium/Edge déjà propre)
    native_edge = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36 Edg/159.0.0.0"
    )
    assert bv.sanitize_webview_user_agent(native_edge) == native_edge

    dirty_ua = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; wv) AppleWebKit/537.36 "
        "(KHTML, like Gecko) HeadlessChrome/134.0.0.0 Safari/537.36 WebView2 NetDrop/2.11.3 pywebview/5"
    )
    cleaned = bv.sanitize_webview_user_agent(dirty_ua)
    for bad in ("HeadlessChrome", "WebView", "NetDrop", "pywebview", "; wv"):
        assert bad not in cleaned, f"Marqueur indésirable {bad!r} resté dans {cleaned!r}"
    assert "Mozilla/5.0" in cleaned and "Chrome/134.0.0.0" in cleaned and "Safari/537.36" in cleaned

    assert bv.sanitize_webview_user_agent("") == bv.DEFAULT_CLEAN_USER_AGENT
    assert bv.sanitize_webview_user_agent("truncated") == bv.DEFAULT_CLEAN_USER_AGENT

    # Exemptions CAPTCHA / anti-bot (même si un domaine est ajouté de force à _blocked_domains)
    captcha_urls = [
        "https://www.google.com/sorry/index?continue=https://www.google.com/search?q=test",
        "https://www.google.fr/sorry/index",
        "https://www.google.com/recaptcha/api.js",
        "https://www.gstatic.com/recaptcha/releases/xyz/recaptcha__fr.js",
        "https://www.recaptcha.net/recaptcha/api2/anchor",
        "https://challenges.cloudflare.com/turnstile/v0/api.js",
        "https://js.hcaptcha.com/1/api.js",
    ]
    ab = ba.AdBlocker(enabled=True)
    ab._blocked_domains.update({"gstatic.com", "recaptcha.net", "challenges.cloudflare.com", "hcaptcha.com", "google.com"})
    for cu in captcha_urls:
        assert ba.is_captcha_or_challenge_url(cu) is True, f"Non reconnu comme CAPTCHA : {cu}"
        assert ab.is_ad_domain(cu) is False, f"Domaine CAPTCHA bloqué : {cu}"
        assert ab.is_ad_url(cu, cu) is False, f"URL CAPTCHA bloquée : {cu}"
        assert ab.should_block_popup(cu, cu) is False, f"Pop-up CAPTCHA bloqué : {cu}"

    assert ba.is_captcha_or_challenge_url("https://doubleclick.net/ads.js") is False
    assert ba.is_captcha_or_challenge_url("https://www.google.com/search?q=test") is False
    assert "isCaptchaPage()" in ba.DOCUMENT_START_SHIELD_JS
    assert "retry_navigation" in bv.build_error_html("https://example.invalid", "Adresse introuvable")
    print("  OK")


class _LocalChallengeHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, _format: str, *_args: Any) -> None:
        return

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/sorry/index":
            body = (
                "<!DOCTYPE html><html lang='fr'><head><meta charset='UTF-8'>"
                "<title>Vérification requise</title></head><body>"
                "<h1>Vérification requise</h1><div id='cap'>GOOGLE_429_CAPTCHA_VISIBLE</div>"
                "</body></html>"
            ).encode("utf-8")
            self.send_response(429)
        elif path == "/cf-403":
            body = (
                "<!DOCTYPE html><html lang='fr'><head><meta charset='UTF-8'>"
                "<title>Just a moment...</title></head><body>"
                "<h1>Just a moment</h1><div id='cf403'>CLOUDFLARE_403_VISIBLE</div>"
                "</body></html>"
            ).encode("utf-8")
            self.send_response(403)
        elif path == "/cf-503":
            body = (
                "<!DOCTYPE html><html lang='fr'><head><meta charset='UTF-8'>"
                "<title>Checking your browser</title></head><body>"
                "<h1>Checking</h1><div id='cf503'>CLOUDFLARE_503_VISIBLE</div>"
                "</body></html>"
            ).encode("utf-8")
            self.send_response(503)
        elif path == "/retry-test":
            body = (
                "<!DOCTYPE html><html lang='fr'><head><meta charset='UTF-8'>"
                "<title>Retry OK</title></head><body>"
                "<div id='ok'>RETRY_OK</div></body></html>"
            ).encode("utf-8")
            self.send_response(200)
        else:
            body = b"<!DOCTYPE html><html><body>NOT_FOUND</body></html>"
            self.send_response(404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class _ReusableTCPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def test_2_compiled_exe_http_errors_google_and_dns_retry() -> None:
    print("[Test 2] E2E dist\\NetDrop\\NetDrop.exe --browser-worker (429/403/503, Google privé, DNS + Réessayer)...")
    assert DIST_EXE.is_file(), f"Binaire compilé introuvable : {DIST_EXE}"

    server = _ReusableTCPServer(("127.0.0.1", 0), _LocalChallengeHandler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"

    root = tk.Tk()
    root.title("NetDrop Error & CAPTCHA Host")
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
        "--url", "",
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

    events: list[dict[str, Any]] = []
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

    def _send(payload: dict[str, Any]) -> None:
        assert proc.stdin is not None
        proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        proc.stdin.flush()

    def _wait_ev(pred: Any, start_idx: int = 0, timeout: float = 20.0) -> dict[str, Any] | None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            root.update()
            with ev_lock:
                for ev in events[start_idx:]:
                    if pred(ev):
                        return ev
            time.sleep(0.05)
        return None

    req_seq = 0

    def _eval(tab_id: str, js: str, timeout: float = 12.0) -> Any:
        nonlocal req_seq
        req_seq += 1
        rid = req_seq
        idx = len(events)
        _send({"cmd": "eval_js", "tab_id": tab_id, "req_id": rid, "js": js})
        ev = _wait_ev(lambda e: e.get("event") == "eval_result" and e.get("req_id") == rid, start_idx=idx, timeout=timeout)
        assert ev is not None, f"Pas de réponse eval_js pour {js!r}"
        return ev.get("result")

    def _tab_info(tab_id: str) -> dict[str, Any]:
        nonlocal req_seq
        req_seq += 1
        rid = req_seq
        idx = len(events)
        _send({"cmd": "tab_info", "tab_id": tab_id, "req_id": rid})
        ev = _wait_ev(lambda e: e.get("event") == "tab_info" and e.get("req_id") == rid, start_idx=idx, timeout=8.0)
        assert ev is not None, f"Pas de réponse tab_info pour {tab_id}"
        return ev

    try:
        assert _wait_ev(lambda e: e.get("event") == "ready" and e.get("tab_id") == "tab_1", timeout=25.0) is not None, (
            f"Worker non prêt. Events={events[-6:]} Stderr={stderr_lines[-6:]}"
        )

        # Créer un onglet privé natif
        idx_p = len(events)
        _send({"cmd": "create_tab", "tab_id": "tab_priv", "url": "", "private": True, "activate": True})
        assert _wait_ev(lambda e: e.get("event") == "tab_created" and e.get("tab_id") == "tab_priv", start_idx=idx_p, timeout=15.0) is not None

        info = {}
        for _ in range(40):
            info = _tab_info("tab_priv")
            if info.get("ready"):
                break
            time.sleep(0.25)
        assert info.get("ready") is True and info.get("in_private_enabled") is True, f"Onglet privé invalide : {info}"

        ua = str(info.get("user_agent") or "")
        assert "Mozilla/5.0" in ua and "Chrome/" in ua and "Safari/537.36" in ua, f"UA invalide : {ua!r}"
        for bad in ("HeadlessChrome", "WebView", "NetDrop", "pywebview"):
            assert bad not in ua, f"Marqueur {bad!r} détecté dans UA : {ua!r}"
        wd = _eval("tab_priv", "Boolean(navigator.webdriver)")
        assert wd is False, f"navigator.webdriver doit être false (reçu {wd!r})"
        print(f"  OK Onglet privé prêt, UA propre ({ua}), webdriver={wd}")

        # (1) HTTP 429, 403, 503 locaux -> affichés tels quels
        for path, marker in (
            ("/sorry/index", "GOOGLE_429_CAPTCHA_VISIBLE"),
            ("/cf-403", "CLOUDFLARE_403_VISIBLE"),
            ("/cf-503", "CLOUDFLARE_503_VISIBLE"),
        ):
            idx = len(events)
            _send({"cmd": "navigate", "tab_id": "tab_priv", "url": f"{base}{path}"})
            assert _wait_ev(
                lambda e: e.get("event") == "loading_changed" and e.get("tab_id") == "tab_priv" and e.get("loading") is False,
                start_idx=idx,
                timeout=15.0,
            ) is not None, f"Chargement non terminé pour {path}"
            time.sleep(0.3)
            txt = str(_eval("tab_priv", "(document.body && document.body.innerText) || ''") or "")
            assert marker in txt, f"Marqueur {marker} absent pour {path}. Texte={txt!r}"
            assert "Page inaccessible" not in txt, f"Page inaccessible affichée à tort pour {path} !"
            assert "Erreur réseau : Unknown" not in txt, f"Erreur réseau : Unknown affichée à tort pour {path} !"
            print(f"  OK {path} affiché tel quel ({marker})")

        # (2) Recherche Google réelle en onglet privé (ne résout jamais de CAPTCHA ; vérifie seulement absence d'écrasement)
        google_url = "https://www.google.com/search?q=netdrop"
        idx = len(events)
        _send({"cmd": "navigate", "tab_id": "tab_priv", "url": google_url})
        assert _wait_ev(
            lambda e: e.get("event") == "loading_changed" and e.get("tab_id") == "tab_priv" and e.get("loading") is False,
            start_idx=idx,
            timeout=25.0,
        ) is not None, "Chargement Google non terminé"
        time.sleep(0.5)
        g_txt = str(_eval("tab_priv", "(document.body && document.body.innerText) || ''") or "")
        assert "Page inaccessible" not in g_txt, f"Google écrasé par 'Page inaccessible' ! Texte={g_txt[:200]!r}"
        assert "Erreur réseau : Unknown" not in g_txt, f"Google écrasé par 'Erreur réseau : Unknown' ! Texte={g_txt[:200]!r}"
        g_url = str(_eval("tab_priv", "location.href") or "")
        print(f"  OK Google privé non écrasé (url={g_url[:80]})")

        # (3) Domaine inexistant -> Page inaccessible + HostNameNotResolved + URL conservée + Réessayer fonctionnel
        bad_url = "https://domaine-inexistant-test.invalid"
        idx = len(events)
        _send({"cmd": "navigate", "tab_id": "tab_priv", "url": bad_url})
        assert _wait_ev(
            lambda e: e.get("event") == "loading_changed" and e.get("tab_id") == "tab_priv" and e.get("loading") is False,
            start_idx=idx,
            timeout=20.0,
        ) is not None, "Chargement domaine inexistant non terminé"
        # Attendre le chargement de la page HTML d'erreur via NavigateToString
        err_txt = ""
        for _ in range(30):
            time.sleep(0.2)
            root.update()
            err_txt = str(_eval("tab_priv", "(document.body && document.body.innerText) || ''") or "")
            if "Page inaccessible" in err_txt and "HostNameNotResolved" in err_txt:
                break
        assert "Page inaccessible" in err_txt, f"Page inaccessible attendue. Texte={err_txt!r}"
        assert "HostNameNotResolved" in err_txt, f"HostNameNotResolved attendu. Texte={err_txt!r}"

        err_info = _tab_info("tab_priv")
        assert err_info.get("url", "").startswith(bad_url), f"URL perdue dans tab_info : {err_info}"
        assert err_info.get("error_url", "").startswith(bad_url), f"error_url manquante dans tab_info : {err_info}"

        with ev_lock:
            url_evs = [e for e in events[idx:] if e.get("event") == "url_changed" and e.get("tab_id") == "tab_priv"]
        assert url_evs and str(url_evs[-1].get("url") or "").startswith(bad_url), (
            f"Dernier url_changed a vidé l'URL : {url_evs}"
        )

        # Cliquer sur Réessayer -> doit relancer un chargement vers bad_url
        idx_retry = len(events)
        clicked = _eval("tab_priv", "(function(){var b=document.getElementById('retry-btn'); if(!b) return false; b.click(); return true;})()")
        assert clicked is True, "Bouton #retry-btn introuvable"
        retry_start = _wait_ev(
            lambda e: (
                e.get("event") == "loading_changed"
                and e.get("tab_id") == "tab_priv"
                and e.get("loading") is True
                and str(e.get("url") or "").startswith(bad_url)
            ),
            start_idx=idx_retry,
            timeout=10.0,
        )
        assert retry_start is not None, f"Clic Réessayer n'a pas relancé la navigation vers {bad_url}. Events={events[idx_retry:]}"
        # Attendre fin de la tentative de retry
        _wait_ev(
            lambda e: e.get("event") == "loading_changed" and e.get("tab_id") == "tab_priv" and e.get("loading") is False,
            start_idx=idx_retry,
            timeout=15.0,
        )
        print("  OK Page inaccessible + conservation URL + bouton Réessayer vérifiés")

        # Aucune popup .NET / Python
        popups = _find_error_popups()
        assert not popups, f"Popups d'erreur détectées : {popups}"
    finally:
        try:
            _send({"cmd": "quit"})
        except Exception:
            pass
        try:
            proc.wait(timeout=5.0)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        try:
            server.shutdown()
            server.server_close()
        except Exception:
            pass
        try:
            root.destroy()
        except Exception:
            pass


if __name__ == "__main__":
    test_1_unit_error_classification_and_captcha_exemptions()
    if "--unit-only" not in sys.argv:
        test_2_compiled_exe_http_errors_google_and_dns_retry()
    print("\nALL BROWSER ERROR & CAPTCHA TESTS PASSED!")
