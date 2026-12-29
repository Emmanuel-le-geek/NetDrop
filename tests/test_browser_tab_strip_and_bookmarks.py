"""Tests unitaires : barre d'onglets élastique style Brave, onglets épinglés favicon-only, réorganisation & favoris."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from browser_adblock import BrowserDataStore
from browser_view import (
    EmbeddedBrowserFrame,
    FaviconCache,
    PinnedTabsStore,
    compute_tab_strip_layout,
)


class TestElasticTabStripLayout(unittest.TestCase):
    def test_five_tabs_comfortable_no_overflow(self) -> None:
        layout = compute_tab_strip_layout(available_width=1100, pinned_count=1, normal_count=4)
        self.assertEqual(layout["pinned_width"], 38)
        self.assertEqual(layout["normal_width"], 180)
        self.assertFalse(layout["overflow"])
        self.assertTrue(layout["show_close_inactive"])

    def test_fifteen_tabs_compress_and_hide_inactive_close(self) -> None:
        layout = compute_tab_strip_layout(available_width=1100, pinned_count=2, normal_count=13)
        self.assertGreaterEqual(layout["normal_width"], 68)
        self.assertLessEqual(layout["normal_width"], 180)
        self.assertLess(layout["normal_width"], 105)
        self.assertFalse(layout["show_close_inactive"])
        self.assertFalse(layout["overflow"])

    def test_thirty_tabs_trigger_overflow_without_infringing_min_width(self) -> None:
        layout = compute_tab_strip_layout(available_width=1100, pinned_count=3, normal_count=27)
        self.assertEqual(layout["normal_width"], 68)
        self.assertTrue(layout["overflow"])
        self.assertFalse(layout["show_close_inactive"])
        self.assertGreater(layout["total_content_width"], 1100)


class TestFaviconCache(unittest.TestCase):
    def test_fallback_badge_and_host_path(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cache = FaviconCache(cache_dir=Path(td), size=18)
            p_wa = cache.host_path("https://web.whatsapp.com/")
            p_fc = cache.host_path("https://filecr.com/home")
            self.assertIsNotNone(p_wa)
            self.assertIsNotNone(p_fc)
            self.assertNotEqual(p_wa, p_fc)
            letter_wa, _ = cache._badge_letter_and_color("web.whatsapp.com")
            letter_fc, _ = cache._badge_letter_and_color("filecr.com")
            self.assertEqual(letter_wa, "W")
            self.assertEqual(letter_fc, "F")
            img = cache.build_fallback_pil("https://web.whatsapp.com/")
            self.assertEqual(img.size, (18, 18))


class TestPinnedTabsAndBookmarkReorder(unittest.TestCase):
    def test_pinned_tab_reorder_and_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "pinned_tabs.json"
            store = PinnedTabsStore(path=p)
            fake = EmbeddedBrowserFrame.__new__(EmbeddedBrowserFrame)
            fake.pinned_store = store
            fake._tabs = {
                "p1": {"id": "p1", "url": "https://web.whatsapp.com", "title": "WhatsApp", "pinned": True, "private": False},
                "p2": {"id": "p2", "url": "https://www.youtube.com", "title": "YouTube", "pinned": True, "private": False},
                "p3": {"id": "p3", "url": "https://filecr.com", "title": "FileCR", "pinned": True, "private": False},
                "n1": {"id": "n1", "url": "https://example.com", "title": "Example", "pinned": False, "private": False},
                "n2": {"id": "n2", "url": "https://wikipedia.org", "title": "Wiki", "pinned": False, "private": False},
            }
            fake._tab_order = ["p1", "p2", "p3", "n1", "n2"]
            fake._render_tab_strip = lambda: None  # type: ignore[method-assign]

            # Déplacer p3 en première position (zone épinglée uniquement)
            self.assertTrue(EmbeddedBrowserFrame.reorder_tab(fake, "p3", 0))
            self.assertEqual(fake._tab_order, ["p3", "p1", "p2", "n1", "n2"])
            reloaded = store.load()
            self.assertEqual([x["id"] for x in reloaded], ["p3", "p1", "p2"])

            # Tentative de déplacer un épinglé dans la zone normale -> borné dans la zone épinglée
            self.assertTrue(EmbeddedBrowserFrame.reorder_tab(fake, "p3", 99))
            self.assertEqual(fake._tab_order[:3], ["p1", "p2", "p3"])
            self.assertEqual(fake._tab_order[3:], ["n1", "n2"])

            # Déplacer un onglet normal ne passe jamais avant les épinglés
            self.assertTrue(EmbeddedBrowserFrame.reorder_tab(fake, "n2", 0))
            self.assertEqual(fake._tab_order, ["p1", "p2", "p3", "n2", "n1"])

    def test_bookmark_reorder_and_rename_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "browser_data.json"
            store = BrowserDataStore(path=p)
            initial = store.get_bookmarks()
            self.assertGreaterEqual(len(initial), 3)
            first_url = initial[0]["url"]
            second_url = initial[1]["url"]

            self.assertTrue(store.reorder_bookmark(0, 2))
            reloaded = BrowserDataStore(path=p)
            bms = reloaded.get_bookmarks()
            self.assertEqual(bms[0]["url"], second_url)
            self.assertEqual(bms[2]["url"], first_url)

            self.assertTrue(reloaded.rename_bookmark(first_url, "Mon Site Favori"))
            reloaded2 = BrowserDataStore(path=p)
            found = [b for b in reloaded2.get_bookmarks() if b["url"] == first_url]
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0]["title"], "Mon Site Favori")

    def test_pinned_tab_source_invariants(self) -> None:
        src = (ROOT / "browser_view.py").read_text(encoding="utf-8")
        self.assertIn("def compute_tab_strip_layout(", src)
        self.assertIn("class FaviconCache:", src)
        self.assertIn("Fermer les autres onglets", src)
        self.assertIn("Ouvrir dans un nouvel onglet", src)
        self.assertIn("pinned_width: int = 38", src)
        self.assertIn("lbl_fav.place(relx=0.5, rely=0.5, anchor=\"center\")", src)
        self.assertIn("tab_scroll_frame", src)
        self.assertIn("btn_tab_scroll_left", src)
        self.assertIn("btn_tab_scroll_right", src)
        self.assertIn("FaviconChanged", src)


if __name__ == "__main__":
    unittest.main()
