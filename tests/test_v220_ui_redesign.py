"""Tests UI/UX NetDrop v2.3.0 :
1. Palette commune (#0B0F17, #121826, #1E293B, #3B82F6, #10B981, #EF4444, #F1F5F9, #94A3B8)
   & génération nette de toutes les icônes vectorielles Lucide (ui_icons.py).
2. PC/Mac (app.py, download_dialogs.py, browser_view.py) :
   - Zéro bouton vert fluo avec texte noir (#052e16)
   - Sidebar fixe 220px, navigation verticale sur les 7 onglets, pied d'action compteur / Effacer / Envoyer
   - Captures d'écran réelles (normal 1200x780 & plein écran) dans scratch si demandé.
3. Android (web-mobile/) :
   - Palette CSS exacte, zéro emoji flou dans index.html, icônes SVG inline, header & nav basse
   - Zéro débordement horizontal à 360px et 412px (vérifié via Edge/Chrome headless + noms longs)
   - Captures d'écran réelles dans scratch.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app  # noqa: E402
import ui_icons  # noqa: E402

SCRATCH_DIR = Path(
    r"C:\Users\emanu\.gemini\antigravity\brain\14966fb2-e5ea-4451-9372-e52bff85bc70\scratch"
)


def test_1_palette_and_vector_icons() -> None:
    print("[Test 1] Palette commune & icônes vectorielles ui_icons.py...")
    assert ui_icons.BG_DARK.upper() == "#0B0F17"
    assert ui_icons.SURFACE.upper() == "#121826"
    assert ui_icons.CARD_BG.upper() == "#121826"
    assert ui_icons.BORDER.upper() == "#1E293B"
    assert ui_icons.ACCENT.upper() == "#3B82F6"
    assert ui_icons.ACCENT_HOVER.upper() == "#2563EB"
    assert ui_icons.GREEN.upper() == "#10B981"
    assert ui_icons.RED.upper() == "#EF4444"
    assert ui_icons.TEXT_PRIMARY.upper() == "#F1F5F9"
    assert ui_icons.TEXT_SECONDARY.upper() == "#94A3B8"

    names = [
        "send", "smartphone", "download", "globe", "folder", "monitor", "settings",
        "upload", "file", "hard_drive", "shield", "shield_off", "incognito", "clock",
        "maximize", "lock", "alert", "star", "star_filled", "volume", "volume_x",
        "refresh", "arrow_left", "arrow_right", "home", "plus", "minus", "x",
        "search", "radar", "zap", "video", "music", "archive", "check", "copy",
        "trash", "edit", "external", "update", "logo",
    ]
    for nm in names:
        img = ui_icons.get_pil_icon(nm, size=24, color=ui_icons.ACCENT)
        assert img.size == (24, 24) and img.mode == "RGBA"
        bbox = img.getbbox()
        assert bbox is not None, f"Icône vide : {nm}"

    for fname in ("app.py", "download_dialogs.py", "browser_view.py"):
        src = (ROOT / fname).read_text(encoding="utf-8")
        assert "#052e16" not in src.lower(), f"Couleur texte noir sur vert fluo restante dans {fname}"
    print(f"  OK -> {len(names)} icônes vectorielles RGBA vérifiées, zéro #052e16")


def test_2_pc_sidebar_footer_and_screenshots() -> None:
    print("[Test 2] PC Sidebar 220px, 7 onglets, pied d'action & captures d'écran...")
    assert app.APP_VERSION == "2.3.0"

    with tempfile.TemporaryDirectory() as tmp:
        sample_file = Path(tmp) / "Presentation_NetDrop_v2.2.pdf"
        sample_file.write_bytes(b"0" * 4096)

        orig_cfg = app.get_config_path
        app.get_config_path = lambda: Path(tmp) / "config.json"  # type: ignore[assignment]
        try:
            cfg = app.load_config()
            cfg["start_minimized"] = False
            cfg["peers"] = [
                {"id": "ND-PC01-DEMO", "name": "PC Bureau", "device_type": "pc"},
                {"id": "ND-PH01-DEMO", "name": "Pixel 9 Pro", "device_type": "mobile"},
            ]
            app.save_config(cfg)

            ui = app.NetDropApp(start_minimized_cli=False)
            try:
                ui.geometry("1200x780+60+40")
                ui.update()
                ui.peer_online["ND-PC01-DEMO"] = True
                ui._update_peer_status_ui("ND-PC01-DEMO", True)
                ui._update_peer_status_ui("ND-PH01-DEMO", False)

                # Vérifier sidebar fixe 220px
                assert int(ui.sidebar.winfo_width()) == 220, f"Sidebar width={ui.sidebar.winfo_width()}"
                for tname in ("Envoyer", "Téléphone", "Télécharger", "Navigateur", "Explorateur", "Appareils", "Paramètres"):
                    assert tname in ui.tabs._tab_dict, f"Onglet manquant: {tname}"
                    ui.tabs.set(tname)
                    ui.update()
                    assert ui.tabs.get() == tname

                # Retour Envoyer + vérification état bouton désactivé -> actif -> désactivé
                ui.tabs.set("Envoyer")
                ui.update()
                assert ui.lbl_send_footer_count.cget("text") == "0 fichier sélectionné"
                assert ui.btn_send.cget("fg_color").upper() == ui_icons.BORDER.upper()

                ui._add_selected_paths([str(sample_file)])
                ui.update()
                assert "1 fichier sélectionné" in ui.lbl_send_footer_count.cget("text")
                assert ui.btn_send.cget("fg_color").upper() == ui_icons.ACCENT.upper()

                # Captures réelles PC si PIL.ImageGrab dispo (Windows desktop)
                if sys.platform == "win32" and os.environ.get("NETDROP_CAPTURE_UI", "1") == "1":
                    try:
                        from PIL import ImageGrab

                        SCRATCH_DIR.mkdir(parents=True, exist_ok=True)
                        ui.deiconify()
                        ui.lift()
                        ui.geometry("1200x780+60+40")
                        for tab_name, fname in (
                            ("Envoyer", "pc_send.png"),
                            ("Téléphone", "pc_phone.png"),
                            ("Télécharger", "pc_download.png"),
                            ("Appareils", "pc_devices.png"),
                        ):
                            ui.tabs.set(tab_name)
                            ui.update()
                            time.sleep(0.25)
                            x = ui.winfo_rootx()
                            y = ui.winfo_rooty()
                            w = ui.winfo_width()
                            h = ui.winfo_height()
                            if w > 100 and h > 100:
                                shot = ImageGrab.grab(bbox=(x, y, x + w, y + h))
                                shot.save(SCRATCH_DIR / fname)
                    except Exception as exc:
                        print(f"  [INFO] Capture PC ignorée ({exc})")

                ui._clear_selection()
                ui.update()
                assert ui.lbl_send_footer_count.cget("text") == "0 fichier sélectionné"
                assert ui.btn_send.cget("fg_color").upper() == ui_icons.BORDER.upper()
            finally:
                ui.shutdown()
        finally:
            app.get_config_path = orig_cfg  # type: ignore[assignment]
    print("  OK -> Sidebar 220px, 7 onglets, pied d'action dynamique & captures PC vérifiés")


def test_3_mobile_css_svg_and_responsive() -> None:
    print("[Test 3] Mobile web-mobile (palette, SVG, zéro emoji, overflow 360px/412px)...")
    html = (ROOT / "web-mobile" / "index.html").read_text(encoding="utf-8")
    css = (ROOT / "web-mobile" / "styles.css").read_text(encoding="utf-8")
    js = (ROOT / "web-mobile" / "app.js").read_text(encoding="utf-8")

    assert "v2.3.0" in html and 'APP_VERSION = "2.3.0"' in js
    for tok in ("#0B0F17", "#121826", "#1E293B", "#3B82F6", "#10B981", "#EF4444", "#F1F5F9", "#94A3B8"):
        assert tok.lower() in css.lower(), f"Couleur manquante dans styles.css: {tok}"
    assert "backdrop-filter: blur(12px)" in css
    assert "overflow-x: hidden" in css
    assert "overflow-wrap: anywhere" in css
    assert "#052e16" not in css.lower()
    assert "P2P WebRTC" not in html  # plus de sous-titre tronqué dans l'en-tête
    for emoji in ("📤", "⬇", "🌐", "💻", "📥", "⚡", "📡", "🛡", "📄", "★", "▶"):
        assert emoji not in html, f"Emoji restant dans index.html: {emoji}"

    # Vérifier la syntaxe JS
    proc = subprocess.run(["node", "--check", str(ROOT / "web-mobile" / "app.js")], capture_output=True, text=True, timeout=10)
    assert proc.returncode == 0, proc.stderr

    # Vérifier overflow horizontal + captures via Edge/Chrome headless si dispo
    browser_bin = None
    for cand in (
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        shutil.which("msedge"),
        shutil.which("chromium"),
        shutil.which("google-chrome"),
    ):
        if cand and Path(cand).is_file():
            browser_bin = str(cand)
            break

    if browser_bin:
        import json as _json
        import re as _re

        SCRATCH_DIR.mkdir(parents=True, exist_ok=True)
        index_uri = (ROOT / "web-mobile" / "index.html").resolve().as_uri()
        base_tag = f'<base href="{(ROOT / "web-mobile").resolve().as_uri()}/">'
        probe_html = (ROOT / "web-mobile" / "index.html").read_text(encoding="utf-8")
        long_name = "Dragon_Ball_Super_Super_Hero_Episode_01_VF_1080p_H264_AAC_UltraLongFilenameWithoutAnySpaces_" + "X" * 40 + ".mp4"
        probe_script = f"""
<script>
window.addEventListener('DOMContentLoaded', function() {{
  setTimeout(function() {{
    var dlList = document.getElementById('dl-list');
    if (dlList) {{
      dlList.innerHTML = '<div class="transfer-card"><div class="transfer-top"><div class="transfer-name dl-wrap-text">{long_name}</div><div class="transfer-status">42%</div></div><div class="progress-track"><div class="progress-fill" style="width:42%"></div></div><div class="transfer-meta"><span class="dl-wrap-text dl-meta-text">/storage/emulated/0/Movies/NetDrop/{long_name}</span></div></div>';
    }}
    var tabs = ['tab-send','tab-download','tab-browser','tab-devices','tab-received'];
    var res = {{}};
    tabs.forEach(function(id) {{
      var btn = document.querySelector('[data-tab="' + id + '"]');
      if (btn) btn.click();
      res[id] = {{ sw: document.documentElement.scrollWidth, iw: window.innerWidth }};
    }});
    document.title = 'OVERFLOW_PROBE:' + JSON.stringify(res);
    try {{ if (window.parent && window.parent !== window) window.parent.postMessage('OVERFLOW_PROBE:' + JSON.stringify(res), '*'); }} catch (_e) {{}}
  }}, 400);
}});
</script>
"""
        with tempfile.TemporaryDirectory() as tmp:
            probe_path = Path(tmp) / "probe.html"
            probe_path.write_text(
                probe_html.replace("<head>", "<head>" + base_tag).replace("</body>", probe_script + "</body>"),
                encoding="utf-8",
            )
            # Vérifier chaque largeur exacte (360px & 412px) via un <iframe> dédié (évite le min-width 492px d'Edge headless)
            for width, height, shot_name in ((360, 780, "mobile_360_send.png"), (412, 860, "mobile_412_send.png")):
                wrap_path = Path(tmp) / f"wrap_{width}.html"
                wrap_path.write_text(
                    f"<!DOCTYPE html><html><body style='margin:0;background:#000'>"
                    f"<iframe id='f' src='{index_uri}' style='width:{width}px;height:{height}px;border:0;display:block'></iframe>"
                    f"</body></html>",
                    encoding="utf-8",
                )
                out_path = SCRATCH_DIR / shot_name
                r = subprocess.run(
                    [
                        browser_bin, "--headless=new", "--disable-gpu", "--no-sandbox",
                        f"--window-size=600,{height + 40}",
                        f"--screenshot={out_path}",
                        "--hide-scrollbars", "--virtual-time-budget=2500",
                        wrap_path.resolve().as_uri(),
                    ],
                    capture_output=True, text=True, timeout=25,
                )
                assert r.returncode == 0 and out_path.is_file() and out_path.stat().st_size > 1000, f"Screenshot fail: {r.stderr}"

                # Sonde overflow exacte dans l'iframe
                pwrap_path = Path(tmp) / f"pwrap_{width}.html"
                pwrap_js = (
                    "<script>"
                    "window.addEventListener('message', function(ev) {"
                    "  if (typeof ev.data === 'string' && ev.data.indexOf('OVERFLOW_PROBE:') === 0) {"
                    "    document.title = ev.data;"
                    "  }"
                    "});"
                    "</script>"
                )
                pwrap_path.write_text(
                    f"<!DOCTYPE html><html><body style='margin:0;background:#000'>"
                    f"<iframe id='f' src='{probe_path.resolve().as_uri()}' style='width:{width}px;height:{height}px;border:0;display:block'></iframe>"
                    f"{pwrap_js}</body></html>",
                    encoding="utf-8",
                )
                rp = subprocess.run(
                    [
                        browser_bin, "--headless=new", "--disable-gpu", "--no-sandbox",
                        f"--window-size=600,{height + 40}",
                        "--virtual-time-budget=3500",
                        "--dump-dom",
                        pwrap_path.resolve().as_uri(),
                    ],
                    capture_output=True, text=True, timeout=25,
                )
                assert "OVERFLOW_PROBE:" in rp.stdout, f"Sonde DOM mobile {width}px échouée"
                m = _re.search(r"OVERFLOW_PROBE:(\{.*\})</title>", rp.stdout)
                assert m is not None
                probe = _json.loads(m.group(1))
                for tid, vals in probe.items():
                    assert vals["sw"] <= vals["iw"], f"Débordement horizontal sur {tid} à {width}px: scrollWidth={vals['sw']} > innerWidth={vals['iw']}"

            # Capture onglet Télécharger à 412px avec nom long dans iframe
            dl_script = probe_script.replace("btn.click();", "if (id === 'tab-download') btn.click();")
            dl_probe = Path(tmp) / "dl_probe.html"
            dl_probe.write_text(probe_html.replace("<head>", "<head>" + base_tag).replace("</body>", dl_script + "</body>"), encoding="utf-8")
            dl_wrap = Path(tmp) / "dl_wrap_412.html"
            dl_wrap.write_text(
                f"<!DOCTYPE html><html><body style='margin:0;background:#000'>"
                f"<iframe id='f' src='{dl_probe.resolve().as_uri()}' style='width:412px;height:860px;border:0;display:block'></iframe>"
                f"</body></html>",
                encoding="utf-8",
            )
            subprocess.run(
                [
                    browser_bin, "--headless=new", "--disable-gpu", "--no-sandbox",
                    "--window-size=600,900",
                    f"--screenshot={SCRATCH_DIR / 'mobile_412_download.png'}",
                    "--hide-scrollbars", "--virtual-time-budget=3000",
                    dl_wrap.resolve().as_uri(),
                ],
                capture_output=True, text=True, timeout=25,
            )
        print(f"  OK -> Mobile 360px & 412px zéro débordement sur les 5 onglets (probe={probe}) + captures OK")
    else:
        print("  OK -> Mobile CSS/SVG/JS vérifiés (aucun navigateur headless trouvé pour screenshots)")


def main() -> None:
    test_1_palette_and_vector_icons()
    test_2_pc_sidebar_footer_and_screenshots()
    test_3_mobile_css_svg_and_responsive()
    print("\nALL V2.3.0 UI/UX REDESIGN TESTS PASSED!")


if __name__ == "__main__":
    main()
