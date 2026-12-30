"""Tests unitaires : liste blanche stricte ytimg/miniatures YouTube & persistance des permissions WebView2."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from browser_adblock import AdBlocker, is_youtube_media_safe_url
from browser_view import (
    SitePermissionsStore,
    _normalize_origin,
    apply_origin_permissions_to_webview,
    normalize_site_origin,
)
from security_shield import (
    SecurityThreatShield,
    is_safe_whitelisted_url,
    is_tracker_request,
    is_youtube_essential_url,
    is_youtube_media_whitelisted_url,
    strip_tracking_params,
)


class _FakeProfile:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []

    def SetPermissionStateAsync(self, kind: object, origin: str, state: object) -> None:
        self.calls.append((str(kind), str(origin), str(state)))


class _FakeWebView2:
    def __init__(self) -> None:
        self.Profile = _FakeProfile()
        self.cdp_calls: list[tuple[str, dict]] = []

    def CallDevToolsProtocolMethodAsync(self, method: str, params_json: str) -> None:
        self.cdp_calls.append((str(method), json.loads(params_json or "{}")))


class TestYtimgAndMediaWhitelist(unittest.TestCase):
    def test_thumbnail_with_ad_and_pub_in_id_is_allowed_and_intact(self) -> None:
        thumb = "https://i.ytimg.com/vi/adPub123456/hq720.jpg?sqp=-oaymwEc&rs=AOn4CL"
        yt_page = "https://www.youtube.com/"
        blocker = AdBlocker(enabled=True)
        # Simule des tokens courts/agressifs dans un snapshot distant
        blocker._path_tokens = blocker._path_tokens + ("ad", "ads", "pub", "/vi/", "/hq720")

        urls = [
            thumb,
            "https://ytimg.com/vi/adPub123456/default.jpg?sqp=-oaymwEc&rs=AOn4CL",
            "https://i1.ytimg.com/vi/adsPub999/mqdefault.jpg?sqp=-oaymwEc&rs=AOn4CL",
            "https://i9.ytimg.com/vi_webp/pubAd0001/maxresdefault.webp?sqp=-oaymwEc&rs=AOn4CL",
            "https://s.ytimg.com/yts/jsbin/player_ias-vfl/base.js",
            "https://yt3.ggpht.com/ytc/adpub_avatar=s68-c-k",
            "https://lh3.googleusercontent.com/a/ACg8ocAdPub=s96-c",
            "https://rr1---sn-4g5ednsy.googlevideo.com/videoplayback?expire=123&id=adpub",
        ]

        with tempfile.TemporaryDirectory() as td:
            shield = SecurityThreatShield(cache_path=Path(td) / "threat_domains.json")
            shield.set_domains_for_testing([
                "ytimg.com",
                "i.ytimg.com",
                "i9.ytimg.com",
                "yt3.ggpht.com",
                "lh3.googleusercontent.com",
                "rr1---sn-4g5ednsy.googlevideo.com",
            ])

            for u in urls:
                with self.subTest(url=u):
                    self.assertTrue(is_youtube_media_whitelisted_url(u))
                    self.assertTrue(is_youtube_essential_url(u))
                    self.assertTrue(is_safe_whitelisted_url(u))
                    self.assertTrue(is_youtube_media_safe_url(u))
                    self.assertFalse(blocker.is_ad_domain(u))
                    self.assertFalse(blocker.is_ad_url(u, yt_page))
                    self.assertFalse(is_tracker_request(u, yt_page))
                    bad, _ = shield.is_threat_url(u)
                    self.assertFalse(bad)

        cleaned, removed = strip_tracking_params(thumb)
        self.assertEqual(removed, 0)
        self.assertEqual(cleaned, thumb)
        self.assertIn("sqp=-oaymwEc", cleaned)
        self.assertIn("rs=AOn4CL", cleaned)

        # Même avec des paramètres de suivi ajoutés, une sous-ressource miniature/image reste intacte
        thumb_with_utm = thumb + "&utm_source=test"
        cleaned2, removed2 = strip_tracking_params(thumb_with_utm)
        self.assertEqual(removed2, 0)
        self.assertEqual(cleaned2, thumb_with_utm)

    def test_neutral_image_path_not_blocked_while_real_ads_stay_blocked(self) -> None:
        blocker = AdBlocker(enabled=True)
        blocker._path_tokens = blocker._path_tokens + ("ad", "ads", "pub")
        self.assertFalse(blocker.is_ad_url("https://images.example.org/vi/adPub123456/hq720.jpg", "https://example.org/"))
        self.assertTrue(blocker.is_ad_url("https://googleads.g.doubleclick.net/pagead/ads", "https://www.youtube.com/"))
        self.assertTrue(blocker.is_ad_url("https://example.org/pagead/ad.js", "https://example.org/"))
        self.assertTrue(blocker.is_ad_url("https://www.youtube.com/ptracking?oid=1", "https://www.youtube.com/"))
        self.assertTrue(blocker.is_ad_url("https://www.youtube.com/api/stats/ads?ns=yt", "https://www.youtube.com/"))


class TestWebView2PermissionPersistence(unittest.TestCase):
    def test_normalize_origin_and_store_lookup(self) -> None:
        self.assertEqual(_normalize_origin("https://web.whatsapp.com/send?phone=123"), "https://web.whatsapp.com")
        self.assertEqual(normalize_site_origin("https://web.whatsapp.com:443/"), "https://web.whatsapp.com")
        self.assertEqual(_normalize_origin("http://example.com:80/test"), "http://example.com")
        self.assertEqual(_normalize_origin("HTTP://LOCALHOST:8080/watch?v=1"), "http://localhost:8080")
        self.assertEqual(_normalize_origin("about:blank"), "")

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "site_permissions.json"
            store = SitePermissionsStore(path=p)
            self.assertTrue(store.set("https://web.whatsapp.com/send?phone=123", "Notifications", "allow"))
            self.assertTrue(store.set("https://www.youtube.com/watch?v=abc", "Notifications", "allow"))

            raw = json.loads(p.read_text(encoding="utf-8"))
            self.assertIn("https://web.whatsapp.com", raw)
            self.assertNotIn("https://web.whatsapp.com/", raw)
            self.assertIn("https://www.youtube.com", raw)

            reloaded = SitePermissionsStore(path=p)
            self.assertEqual(reloaded.get("https://web.whatsapp.com/chat", "Notifications"), "allow")
            self.assertEqual(reloaded.get("https://web.whatsapp.com/", "Notifications"), "allow")
            self.assertTrue(reloaded.set("https://www.youtube.com/shorts/1", "Notifications", "default"))
            reloaded2 = SitePermissionsStore(path=p)
            self.assertIsNone(reloaded2.get("https://www.youtube.com", "Notifications"))

    def test_apply_origin_permissions_syncs_profile_and_cdp(self) -> None:
        cwv = _FakeWebView2()
        res_allow = apply_origin_permissions_to_webview(
            cwv,
            "https://web.whatsapp.com/send?phone=123",
            {"Notifications": "allow", "Microphone": "allow"},
        )
        self.assertEqual(res_allow["origin"], "https://web.whatsapp.com")
        self.assertEqual(
            cwv.Profile.calls,
            [
                ("Notifications", "https://web.whatsapp.com", "Allow"),
                ("Microphone", "https://web.whatsapp.com", "Allow"),
            ],
        )
        self.assertEqual(
            cwv.cdp_calls,
            [
                (
                    "Browser.grantPermissions",
                    {"origin": "https://web.whatsapp.com", "permissions": ["notifications", "audioCapture"]},
                )
            ],
        )

        # Passage en deny sur YouTube : reset CDP puis re-grant de WhatsApp
        cwv2 = _FakeWebView2()
        apply_origin_permissions_to_webview(
            cwv2,
            "https://www.youtube.com/watch?v=abc",
            {"Notifications": "deny"},
            all_perms_by_origin={
                "https://web.whatsapp.com": {"Notifications": "allow"},
                "https://www.youtube.com": {"Notifications": "deny"},
            },
        )
        self.assertEqual(cwv2.Profile.calls, [("Notifications", "https://www.youtube.com", "Deny")])
        self.assertEqual(cwv2.cdp_calls[0], ("Browser.resetPermissions", {}))
        self.assertEqual(
            cwv2.cdp_calls[1],
            ("Browser.grantPermissions", {"origin": "https://web.whatsapp.com", "permissions": ["notifications"]}),
        )

    def test_browser_view_wires_triple_sync_and_saves_in_profile(self) -> None:
        src = (ROOT / "browser_view.py").read_text(encoding="utf-8")
        for needle in (
            "_normalize_origin = normalize_site_origin",
            "def apply_origin_permissions_to_webview(",
            "def _apply_origin_permissions_to_webview(",
            "perm_args.SavesInProfile = True",
            "perm_args.Handled = True",
            "pa.SavesInProfile = True",
            "pa.Handled = True",
            '"Browser.grantPermissions"',
            '"Browser.resetPermissions"',
            "SetPermissionStateAsync",
            'tab["last_perm_origin"] = nav_orig',
            "all_saved_init = perm_store.list_all()",
        ):
            self.assertIn(needle, src)


class TestYouTubeFirstLoadThumbnailRecovery(unittest.TestCase):
    def test_zero_com_fast_path_and_init_order(self) -> None:
        src = (ROOT / "browser_view.py").read_text(encoding="utf-8")
        self.assertIn("is_youtube_media_whitelisted_url,", src)
        self.assertIn("def _patched_web_resource_response(", src)
        self.assertIn("ec.EdgeChrome.on_web_resource_response = _patched_web_resource_response", src)

        # Vérifie que le fast-path return précède _orig_on_req et l'inspection Referer
        req_fn_start = src.index("def _patched_web_resource_request(")
        req_snippet = src[req_fn_start : req_fn_start + 1200]
        self.assertIn("if is_youtube_media_whitelisted_url(req_uri):", req_snippet)
        self.assertLess(req_snippet.index("is_youtube_media_whitelisted_url(req_uri)"), req_snippet.index("req_ref ="))

        # Vérifie que le fast-path est aussi présent dans _on_resp_received
        resp_fn_start = src.index("def _on_resp_received(")
        resp_snippet = src[resp_fn_start : resp_fn_start + 450]
        self.assertIn("is_youtube_media_whitelisted_url(req_uri)", resp_snippet)

        # Vérifie que AddScriptToExecuteOnDocumentCreatedAsync et les permissions précèdent pending_url et _ensure_ubol_loaded
        ready_start = src.index("def _patched_on_webview_ready(")
        ready_end = src.index("def _patched_on_script_notify(", ready_start)
        ready_body = src[ready_start:ready_end]
        self.assertLess(
            ready_body.index("AddScriptToExecuteOnDocumentCreatedAsync(shield_js)"),
            ready_body.index("_patched_load_url(self_ec, pending_url)"),
        )
        self.assertLess(
            ready_body.index("all_saved_init = perm_store.list_all()"),
            ready_body.index("_patched_load_url(self_ec, pending_url)"),
        )
        self.assertLess(
            ready_body.index("_patched_load_url(self_ec, pending_url)"),
            ready_body.index("_ensure_ubol_loaded(cwv, self_ec)"),
        )

    def test_apply_page_lock_youtube_carveout_and_thumb_recovery_js(self) -> None:
        ab_src = (ROOT / "browser_adblock.py").read_text(encoding="utf-8")
        # Carve-out YouTube dans applyPageLock tout en conservant overflow-x: clip ailleurs
        lock_start = ab_src.index("function applyPageLock()")
        lock_end = ab_src.index("document.addEventListener(\"dragstart\"", lock_start)
        lock_body = ab_src[lock_start:lock_end]
        self.assertIn("if (isYouTubePage() || isMetaAppPage())", lock_body)
        self.assertIn("overflow-x: clip !important;", lock_body)
        self.assertIn("max-width: 100vw !important;", lock_body)

        # Reprise auto des miniatures sans modifier sqp / rs
        rec_start = ab_src.index("var _ytThumbWakeCount = 0;")
        rec_end = ab_src.index("applyPageLock();", rec_start)
        rec_body = ab_src[rec_start:rec_end]
        for needle in (
            "ytd-thumbnail img",
            "yt-thumbnail-view-model img",
            "ytm-shorts-lockup-view-model img",
            "img.yt-core-image",
            "img.ytCoreImageHost",
            "retries >= 2",
            "2200",
            'img.loading = "eager"',
            'targetImg.removeAttribute("src")',
            'targetImg.setAttribute("src", keptSrc)',
            "_wakeYouTubeLazyObserver()",
            "_ytThumbWakeCount >= 2",
            "document.hidden",
            "yt-navigate-finish",
        ):
            self.assertIn(needle, rec_body)
        # Vérifie que le script ne modifie jamais sqp ou rs
        self.assertNotIn("replace(", rec_body)
        self.assertNotIn("searchParams", rec_body)


if __name__ == "__main__":
    unittest.main()
