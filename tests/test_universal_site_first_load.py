"""Tests unitaires : chargement initial fiable sur tous les sites (Facebook, WhatsApp, YouTube, Instagram, etc.)."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from browser_adblock import DOCUMENT_START_SHIELD_JS
from browser_view import INJECTED_DETECTOR_JS
from security_shield import is_tracker_request


class TestUniversalSiteFirstLoad(unittest.TestCase):
    def test_no_com_flood_and_sec_gpc_only_on_document(self) -> None:
        src = (ROOT / "browser_view.py").read_text(encoding="utf-8")

        resp_start = src.index("def _patched_web_resource_response(")
        resp_end = src.index("def _patched_web_resource_request(", resp_start)
        resp_body = src[resp_start:resp_end]
        self.assertNotIn("_orig_on_resp(", resp_body)

        req_start = src.index("def _patched_web_resource_request(")
        req_end = src.index("def _patched_on_webview_ready(", req_start)
        req_body = src[req_start:req_end]
        self.assertNotIn("_orig_on_req(", req_body)
        self.assertIn('if res_ctx == "Document":', req_body)
        self.assertLess(req_body.index('if res_ctx == "Document":'), req_body.index('SetHeader("Sec-GPC", "1")'))

    def test_deferred_single_initial_nav_after_all_handlers(self) -> None:
        src = (ROOT / "browser_view.py").read_text(encoding="utf-8")
        ready_start = src.index("def _patched_on_webview_ready(")
        ready_end = src.index("def _patched_on_script_notify(", ready_start)
        ready_body = src[ready_start:ready_end]

        self.assertIn("self_ec._defer_initial_nav = True", ready_body)
        self.assertIn("self_ec._defer_initial_nav = False", ready_body)

        nav_idx = ready_body.index("_patched_load_url(self_ec, pending_url)")
        for handler_sym in (
            "AddScriptToExecuteOnDocumentCreatedAsync(shield_js)",
            "cwv.NavigationStarting += _on_nav_start",
            "cwv.NavigationCompleted += _on_nav_done",
            "cwv.WebResourceResponseReceived += _on_resp_received",
        ):
            self.assertLess(ready_body.index(handler_sym), nav_idx, f"{handler_sym} doit précéder la nav initiale")

        # Dans _on_loaded, ne jamais bloquer avec win.evaluate_js ni accéder au COM hors STA quand cwv est présent
        loaded_start = src.index("def _on_loaded() -> None:")
        loaded_end = src.index("def _on_shown() -> None:", loaded_start)
        loaded_body = src[loaded_start:loaded_end]
        self.assertIn("if cwv_loaded is not None:", loaded_body)
        self.assertIn("_exec_js_nonblocking(", loaded_body)
        self.assertNotIn("cwv_loaded.DocumentTitle", loaded_body)
        self.assertNotIn("cwv_loaded.ExecuteScriptAsync", loaded_body)
        self.assertLess(loaded_body.index("_exec_js_nonblocking("), loaded_body.index("else:"))
        self.assertLess(loaded_body.index("else:"), loaded_body.index("win.evaluate_js("))

    def test_cmd_loop_never_blocks_on_evaluate_js(self) -> None:
        src = (ROOT / "browser_view.py").read_text(encoding="utf-8")
        cmd_start = src.index("def _cmd_loop() -> None:")
        cmd_end = src.index("def _on_worker_exit(", cmd_start) if "def _on_worker_exit(" in src[cmd_start:] else src.index("elif action == \"download_current\"", cmd_start)
        cmd_body = src[cmd_start:cmd_end]
        for sym in (
            'elif action == "back"',
            'elif action == "forward"',
            'elif action == "reload"',
            'elif action == "stop"',
            'elif action == "set_native_float_overlay"',
            'elif action == "set_adblock"',
            'elif action == "set_mute"',
            'elif action == "set_zoom"',
        ):
            idx = cmd_body.index(sym)
            next_idx = cmd_body.find("\n                elif action", idx + len(sym))
            chunk = cmd_body[idx : (next_idx if next_idx > 0 else len(cmd_body))]
            self.assertNotIn("evaluate_js(", chunk, f"{sym} ne doit jamais appeler evaluate_js() en synchrone")
        self.assertIn("def _run_on_tab_ui(", src)
        self.assertIn("def _exec_js_nonblocking(", src)

    def test_live_worker_startup_no_deadlock(self) -> None:
        if sys.platform != "win32":
            self.skipTest("WebView2 live test Windows uniquement.")
        import json
        import threading
        import time

        p = subprocess.Popen(
            [
                sys.executable,
                str(ROOT / "app.py"),
                "--browser-worker",
                "--width", "900",
                "--height", "600",
                "--tab-id", "tab_1",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        events: list[dict] = []
        ev_lock = threading.Lock()
        ready_ev = threading.Event()
        loaded_ev = threading.Event()

        def _send(obj: dict) -> None:
            assert p.stdin is not None
            p.stdin.write(json.dumps(obj) + "\n")
            p.stdin.flush()

        def _reader() -> None:
            assert p.stdout is not None
            for line in p.stdout:
                try:
                    msg = json.loads(line.strip())
                except Exception:
                    continue
                with ev_lock:
                    events.append(msg)
                if msg.get("event") == "ready":
                    ready_ev.set()
                    # Reproduit EXACTEMENT la rafale d'EmbeddedBrowserFrame à la réception de 'ready'
                    _send({"cmd": "sync_bounds", "width": 900, "height": 600})
                    _send({"cmd": "set_native_float_overlay", "enabled": False})
                    _send({"cmd": "set_visible", "visible": True})
                elif msg.get("event") == "url_changed" and "example.com" in str(msg.get("url") or "") and "Example Domain" in str(msg.get("title") or ""):
                    loaded_ev.set()

        t = threading.Thread(target=_reader, daemon=True)
        t.start()
        try:
            self.assertTrue(ready_ev.wait(timeout=12.0), f"Worker ready timeout, events={events}")
            time.sleep(0.3)
            _send({"cmd": "navigate", "tab_id": "tab_1", "url": "https://example.com/"})
            self.assertTrue(loaded_ev.wait(timeout=12.0), f"Navigate deadlocked! events={events}")
        finally:
            try:
                _send({"cmd": "quit"})
            except Exception:
                pass
            try:
                p.wait(timeout=5.0)
            except Exception:
                p.kill()

    def test_passive_performance_observer_and_js_syntax(self) -> None:
        self.assertNotIn("window.fetch =", INJECTED_DETECTOR_JS)
        self.assertNotIn("XMLHttpRequest.prototype.open =", INJECTED_DETECTOR_JS)
        self.assertNotIn("XMLHttpRequest.prototype.send =", INJECTED_DETECTOR_JS)
        self.assertIn("PerformanceObserver", INJECTED_DETECTOR_JS)

        for label, js_src in (
            ("DOCUMENT_START_SHIELD_JS", DOCUMENT_START_SHIELD_JS),
            ("INJECTED_DETECTOR_JS", INJECTED_DETECTOR_JS),
        ):
            with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
                fh.write(js_src)
                tmp_path = fh.name
            try:
                r = subprocess.run(["node", "--check", tmp_path], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, f"{label} syntax error:\n{r.stderr}")
            finally:
                os.remove(tmp_path)

    def test_meta_first_party_allowed_third_party_blocked(self) -> None:
        self.assertFalse(is_tracker_request("https://connect.facebook.net/fr_FR/sdk.js", "https://www.facebook.com/"))
        self.assertFalse(is_tracker_request("https://connect.facebook.net/en_US/sdk.js", "https://www.instagram.com/"))
        self.assertFalse(is_tracker_request("https://connect.facebook.net/en_US/sdk.js", "https://www.messenger.com/"))
        self.assertTrue(is_tracker_request("https://connect.facebook.net/en_US/fbevents.js", "https://shop.example.org/"))
        self.assertTrue(is_tracker_request("https://www.google-analytics.com/analytics.js", "https://www.facebook.com/"))

    def test_meta_app_page_carveout_in_shield_js(self) -> None:
        self.assertIn("function isMetaAppPage()", DOCUMENT_START_SHIELD_JS)
        self.assertIn("if (!isMetaAppPage())", DOCUMENT_START_SHIELD_JS)
        self.assertIn("isMetaAppPage()", DOCUMENT_START_SHIELD_JS)


if __name__ == "__main__":
    unittest.main()
