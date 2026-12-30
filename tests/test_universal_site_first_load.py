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

        # Dans _on_loaded, ne jamais bloquer avec win.evaluate_js quand cwv est présent
        loaded_start = src.index("def _on_loaded() -> None:")
        loaded_end = src.index("def _on_shown() -> None:", loaded_start)
        loaded_body = src[loaded_start:loaded_end]
        self.assertIn("if cwv_loaded is not None:", loaded_body)
        self.assertIn("cwv_loaded.ExecuteScriptAsync(", loaded_body)
        self.assertLess(loaded_body.index("cwv_loaded.ExecuteScriptAsync("), loaded_body.index("else:"))
        self.assertLess(loaded_body.index("else:"), loaded_body.index("win.evaluate_js("))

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
