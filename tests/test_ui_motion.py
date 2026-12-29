"""Tests unitaires : moteur ui_motion (easing, lerp_color, fallback 0 ms, DWM Win11 & polish UI)."""

from __future__ import annotations

import ast
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import ui_motion


class _FakeWidget:
    def __init__(self, initial_progress: float = 0.0) -> None:
        self.after_calls = 0
        self.progress = initial_progress
        self.placed: tuple[int, int] | None = None
        self.alpha: float | None = None
        self.configured: dict[str, object] = {}
        self.bindings: dict[str, list[object]] = {}
        self._fg_color = "#000000"
        self._border_color = "#000000"

    def winfo_exists(self) -> bool:
        return True

    def after(self, _ms: int, fn: object) -> str:
        self.after_calls += 1
        return f"job_{self.after_calls}"

    def after_cancel(self, _job: str) -> None:
        pass

    def set(self, val: float) -> None:
        self.progress = float(val)

    def get(self) -> float:
        return self.progress

    def place(self, *, x: int = 0, y: int = 0) -> None:
        self.placed = (int(x), int(y))

    def lift(self) -> None:
        pass

    def attributes(self, name: str, val: float | None = None) -> float:
        if val is not None:
            self.alpha = float(val)
        return float(self.alpha or 1.0)

    def configure(self, **kwargs: object) -> None:
        self.configured.update(kwargs)

    def cget(self, key: str) -> object:
        return self.configured.get(key)

    def bind(self, event: str, fn: object, add: str = "") -> None:
        self.bindings.setdefault(event, []).append(fn)


class TestUiMotionMath(unittest.TestCase):
    def test_ease_out_cubic_endpoints_clamping_and_monotonic(self) -> None:
        self.assertEqual(ui_motion.ease_out_cubic(0.0), 0.0)
        self.assertEqual(ui_motion.ease_out_cubic(1.0), 1.0)
        self.assertEqual(ui_motion.ease_out_cubic(-0.5), 0.0)
        self.assertEqual(ui_motion.ease_out_cubic(1.5), 1.0)

        vals = [ui_motion.ease_out_cubic(i / 20.0) for i in range(21)]
        for prev, curr in zip(vals, vals[1:]):
            self.assertGreater(curr, prev, f"ease_out_cubic doit être strictement croissante ({prev} -> {curr})")
        # Courbe ease-out : plus rapide au début qu'à la fin
        self.assertGreater(ui_motion.ease_out_cubic(0.5), 0.5)

    def test_lerp_color_midpoint_and_endpoints(self) -> None:
        self.assertEqual(ui_motion.lerp_color("#000000", "#ffffff", 0.0), "#000000")
        self.assertEqual(ui_motion.lerp_color("#000000", "#ffffff", 1.0), "#ffffff")
        self.assertEqual(ui_motion.lerp_color("#000000", "#ffffff", 0.5), "#808080")
        self.assertEqual(ui_motion.lerp_color("#000000", "#ffffff", -1.0), "#000000")
        self.assertEqual(ui_motion.lerp_color("#000000", "#ffffff", 2.0), "#ffffff")
        self.assertEqual(ui_motion.lerp_color("#2563EB", "#3B82F6", 0.5), "#3072f0")

    def test_disabled_animations_apply_final_state_in_zero_ms(self) -> None:
        prev = ui_motion.is_animations_enabled()
        ui_motion.set_animations_enabled(False)
        try:
            bar = _FakeWidget(0.1)
            ui_motion.animate_progress(bar, 0.85, duration_ms=180)
            self.assertAlmostEqual(bar.progress, 0.85)
            self.assertEqual(bar.after_calls, 0)

            ind = _FakeWidget()
            ind._nd_slide_y = 10.0  # type: ignore[attr-defined]
            ui_motion.animate_slide_indicator(ind, 98.0, duration_ms=180, x=15)
            self.assertEqual(ind.placed, (15, 98))
            self.assertEqual(ind.after_calls, 0)

            win = _FakeWidget()
            ui_motion.fade_in_window(win, duration_ms=140)
            self.assertEqual(win.alpha, 1.0)
            self.assertEqual(win.after_calls, 0)

            done = {"called": False}
            ui_motion.fade_out_window(win, duration_ms=110, on_complete=lambda: done.__setitem__("called", True))
            self.assertEqual(win.alpha, 0.0)
            self.assertTrue(done["called"])
            self.assertEqual(win.after_calls, 0)

            btn = _FakeWidget()
            ui_motion.animate_hover_color(btn, "#131C2E", "#1E2B44", border_normal="#1F2D46", border_hover="#2D4369")
            self.assertIn("<Enter>", btn.bindings)
            self.assertIn("<Leave>", btn.bindings)
            btn.bindings["<Enter>"][0](None)  # type: ignore[operator]
            self.assertEqual(btn.configured.get("fg_color"), "#1E2B44")
            self.assertEqual(btn.configured.get("border_color"), "#2D4369")
            self.assertEqual(btn.after_calls, 0)
        finally:
            ui_motion.set_animations_enabled(prev)

    def test_source_and_packaging_invariants(self) -> None:
        motion_src = (ROOT / "ui_motion.py").read_text(encoding="utf-8")
        tree = ast.parse(motion_src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                self.assertNotIn(
                    node.func.attr,
                    ("update", "update_idletasks"),
                    f"Appel interdit .{node.func.attr}() dans ui_motion.py",
                )
        self.assertEqual(ui_motion.DWMWA_USE_IMMERSIVE_DARK_MODE, 20)
        self.assertEqual(ui_motion.DWMWA_WINDOW_CORNER_PREFERENCE, 33)
        self.assertEqual(ui_motion.DWMWCP_ROUND, 2)
        self.assertEqual(ui_motion.DWMWA_BORDER_COLOR, 34)

        app_src = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn("Animations fluides de l'interface", app_src)
        self.assertIn("animate_slide_indicator(", app_src)
        self.assertIn("apply_windows11_dwm(", app_src)

        bv_src = (ROOT / "browser_view.py").read_text(encoding="utf-8")
        self.assertIn("Permissions du site", bv_src)
        self.assertIn("backdrop-filter: blur(12px)", bv_src)
        self.assertIn("translateY(-3px)", bv_src)
        self.assertIn("180ms cubic-bezier(0.22, 1, 0.36, 1)", bv_src)

        spec = (ROOT / "NetDrop.spec").read_text(encoding="utf-8")
        rel = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        mac = (ROOT / ".github" / "workflows" / "build-macos.yml").read_text(encoding="utf-8")
        self.assertIn("'ui_motion'", spec)
        self.assertIn("--hidden-import ui_motion", rel)
        self.assertIn("--hidden-import ui_motion", mac)


if __name__ == "__main__":
    unittest.main()
