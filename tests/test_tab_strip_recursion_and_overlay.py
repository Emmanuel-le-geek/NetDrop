"""Tests unitaires : anti-récursion _render_tab_strip, debounce, mises à jour en place et validation overlay flottant."""

from __future__ import annotations

import ast
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import browser_view as bv


class TestTabStripRecursionAndOverlay(unittest.TestCase):
    def test_500_event_burst_no_recursion_coalesced_and_inplace(self) -> None:
        import customtkinter as ctk

        root = ctk.CTk()
        root.geometry("1100x700+80+80")
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as td:
                panel = bv.EmbeddedBrowserFrame(
                    root,
                    on_download_request=lambda _p: None,
                    pinned_tabs_path=Path(td) / "pinned.json",
                )
                panel.data_store = bv.BrowserDataStore(Path(td) / "bdata.json")
                panel.pack(fill="both", expand=True)
                root.update_idletasks()

                # Créer 2 onglets épinglés + 3 onglets normaux
                panel._register_ui_tab("pin_wa", url="https://web.whatsapp.com/", title="WhatsApp", pinned=True, activate=False)
                panel._register_ui_tab("pin_yt", url="https://www.youtube.com/", title="YouTube", pinned=True, activate=False)
                panel._register_ui_tab("tab_a", url="https://example.com/a", title="Article A", activate=True)
                panel._register_ui_tab("tab_b", url="https://www.youtube.com/watch?v=abc123", title="Vidéo 1", activate=False)
                panel._register_ui_tab("tab_c", url="https://news.ycombinator.com/", title="HN", activate=False)
                root.update_idletasks()

                baseline_rebuilds = panel._tab_strip_full_rebuild_count
                baseline_inplace = panel._tab_strip_inplace_update_count
                last_w = max(200, int(panel._tab_strip_last_width or 860))

                # Rafale de 500 événements consécutifs + jitter <Configure> ±4 px
                for i in range(500):
                    mod = i % 5
                    if mod == 0:
                        panel._handle_worker_event(
                            {"event": "url_changed", "tab_id": "pin_wa", "url": "https://web.whatsapp.com/", "title": f"({i}) WhatsApp"},
                            False,
                        )
                    elif mod == 1:
                        panel._handle_worker_event(
                            {
                                "event": "url_changed",
                                "tab_id": "tab_b",
                                "url": f"https://www.youtube.com/watch?v=vid{i}",
                                "title": f"YouTube Vidéo #{i} — Titre long",
                            },
                            False,
                        )
                    elif mod == 2:
                        panel._handle_worker_event(
                            {"event": "web_notification", "tab_id": "tab_c", "domain": "news.ycombinator.com", "title": "Notif", "body": f"#{i}"},
                            False,
                        )
                    elif mod == 3:
                        panel._handle_worker_event(
                            {"event": "audio_changed", "tab_id": "tab_b", "playing": bool((i // 20) % 2), "muted": False},
                            False,
                        )
                    else:
                        panel._handle_worker_event(
                            {"event": "url_changed", "tab_id": "tab_a", "url": f"https://example.com/p/{i}", "title": f"Page {i}"},
                            False,
                        )
                    if i % 10 == 0:
                        jitter = 3 if (i % 20 == 0) else -3
                        panel._on_tab_strip_configure(SimpleNamespace(width=last_w + jitter))

                # Un vrai redimensionnement (> 8 px) coalescé
                panel._on_tab_strip_configure(SimpleNamespace(width=last_w + 48))

                # Drainer la file after(...) sans appel réentrant
                deadline = time.monotonic() + 1.0
                while time.monotonic() < deadline:
                    root.update()
                    if panel._tab_strip_render_job is None and not panel._render_tab_strip_pending:
                        break
                    time.sleep(0.01)

                rebuilds_delta = panel._tab_strip_full_rebuild_count - baseline_rebuilds
                inplace_delta = panel._tab_strip_inplace_update_count - baseline_inplace
                self.assertLessEqual(
                    rebuilds_delta,
                    15,
                    f"Trop de reconstructions complètes ({rebuilds_delta}) pour 500 événements (attendu <= 15)",
                )
                self.assertGreaterEqual(
                    inplace_delta,
                    100,
                    f"Pas assez de mises à jour en place ({inplace_delta}) pour 500 événements (attendu >= 100)",
                )
                panel.shutdown()
        finally:
            root.destroy()

    def test_reentrancy_guard_and_worker_exception_containment(self) -> None:
        fake = bv.EmbeddedBrowserFrame.__new__(bv.EmbeddedBrowserFrame)
        fake._destroyed = False
        fake._rendering_tab_strip = True
        fake._render_tab_strip_pending = False
        fake._tab_strip_full_rebuild_count = 0

        # Doit retourner immédiatement sans entrer dans la reconstruction
        bv.EmbeddedBrowserFrame._render_tab_strip(fake)
        self.assertTrue(fake._render_tab_strip_pending)
        self.assertEqual(fake._tab_strip_full_rebuild_count, 0)

        # Un événement worker malformé ne doit jamais lever d'exception
        fake._rendering_tab_strip = False
        fake._active_tab_id = "tab_1"
        fake._tabs = {}
        bv.EmbeddedBrowserFrame._handle_worker_event(fake, {"event": "download_request", "req_id": "NOT_AN_INT"}, False)
        bv.EmbeddedBrowserFrame._handle_worker_event(fake, None, False)  # type: ignore[arg-type]

    def test_floating_overlay_geometry_validation_and_source_invariants(self) -> None:
        # Cas invalides : sidebar, barre d'outils, (0, 0) non initialisé, hôte minuscule
        self.assertFalse(
            bv.is_valid_floating_overlay_rect(10, 120, 160, 32, host_x=220, host_y=112, host_w=1000, host_h=600, sidebar_right=220, toolbar_bottom=112)
        )
        self.assertFalse(
            bv.is_valid_floating_overlay_rect(900, 90, 160, 32, host_x=220, host_y=112, host_w=1000, host_h=600, sidebar_right=220, toolbar_bottom=112)
        )
        self.assertFalse(
            bv.is_valid_floating_overlay_rect(0, 0, 160, 32, host_x=0, host_y=0, host_w=160, host_h=90, sidebar_right=220, toolbar_bottom=112)
        )
        self.assertFalse(
            bv.is_valid_floating_overlay_rect(100, 100, 160, 32, host_x=50, host_y=50, host_w=120, host_h=60, sidebar_right=0, toolbar_bottom=40)
        )
        # Cas valides : intérieur WebView2 normal et écran secondaire avec X négatif
        self.assertTrue(
            bv.is_valid_floating_overlay_rect(1042, 180, 160, 32, host_x=220, host_y=112, host_w=1000, host_h=600, sidebar_right=220, toolbar_bottom=112)
        )
        self.assertTrue(
            bv.is_valid_floating_overlay_rect(-500, 200, 160, 32, host_x=-1200, host_y=120, host_w=1000, host_h=600, sidebar_right=-1200, toolbar_bottom=120)
        )

        # Invariants source sur browser_view.py
        src = (ROOT / "browser_view.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        self.assertNotIn("self._float_dl_win = ctk.CTkToplevel", src)
        self.assertNotIn("self._suggest_win = ctk.CTkToplevel", src)
        self.assertNotIn("win = ctk.CTkToplevel(top)\n            win.overrideredirect(True)", src)
        self.assertIn("def _schedule_render_tab_strip(", src)
        self.assertIn("def _update_tab_widget_in_place(", src)
        self.assertIn("self._rendering_tab_strip = True", src)
        self.assertIn("def _sync_floating_download_button(self) -> None:\n        # Bouton désormais ancré en DOM", src)
        self.assertIn("is_valid_floating_overlay_rect(", src)

        # Aucun .update() ou .update_idletasks() dans _render_tab_strip, _reposition_floating_download_button, _handle_worker_event
        checked = {"_render_tab_strip", "_reposition_floating_download_button", "_handle_worker_event", "_handle_worker_event_inner"}
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name in checked:
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute):
                        self.assertNotIn(
                            sub.func.attr,
                            ("update", "update_idletasks"),
                            f"Appel interdit .{sub.func.attr}() trouvé dans {node.name}",
                        )


if __name__ == "__main__":
    unittest.main()
