"""Tests complets de la section « Service client » (PC CustomTkinter + Android + mailto natif)."""

from __future__ import annotations

import html as _html
import json
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def test_1_android_mailto_and_no_ai() -> None:
    print("[Test 1] AndroidManifest <queries mailto>, MainActivity mailto: & zéro mention IA...")
    manifest = (ROOT / "android" / "app" / "src" / "main" / "AndroidManifest.xml").read_text(encoding="utf-8")
    assert 'android:scheme="mailto"' in manifest
    assert 'android:scheme="whatsapp"' in manifest

    java_src = (ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "netdrop" / "app" / "MainActivity.java").read_text(encoding="utf-8")
    assert 'lower.startsWith("mailto:")' in java_src
    assert "Aucune application de messagerie trouvée sur cet appareil" in java_src

    for rel in ("app.py", "license_dialog.py", "web-mobile/index.html", "web-mobile/app.js"):
        txt = (ROOT / rel).read_text(encoding="utf-8")
        assert not re.search(r"\b(IA|AI|intelligence artificielle)\b", txt), f"Mention IA dans {rel}"
    print("  OK")


def test_2_pc_customer_service_tab_and_helpers() -> None:
    print("[Test 2] PC Service client : onglet sidebar, masquage WebView2, 5 WhatsApp, mailto, logs & FAQ...")
    import app

    orig_cfg = app.get_config_path
    orig_start = app.P2PEngine.start
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        app.get_config_path = lambda: tmp_dir / "config.json"  # type: ignore[assignment]
        app.P2PEngine.start = lambda self: None  # type: ignore[method-assign]
        try:
            cfg = app.load_config()
            cfg["device_id"] = "ND-SUPP-1234"
            app.save_config(cfg)

            ui = app.NetDropApp(start_minimized_cli=True)
            try:
                # 1) Onglet présent dans la sidebar juste au-dessus de Paramètres
                footer_names = list(ui.tabs._items.keys())
                assert "Service client" in footer_names and "Paramètres" in footer_names
                assert footer_names.index("Service client") < footer_names.index("Paramètres"), footer_names

                # 2) Passer de Navigateur -> Service client masque bien WebView2
                vis_calls: list[bool] = []
                orig_vis = ui.browser_view.set_visible
                ui.browser_view.set_visible = lambda v: vis_calls.append(bool(v))  # type: ignore[method-assign]
                try:
                    ui.tabs.set("Navigateur")
                    ui.tabs.set("Service client")
                    assert vis_calls[-2:] == [True, False], f"Attendu [True, False], reçu {vis_calls}"
                finally:
                    ui.browser_view.set_visible = orig_vis  # type: ignore[method-assign]

                # 3) 5 boutons WhatsApp avec motif + ID + version + plateforme + offre + Description
                assert len(ui._support_reason_buttons) == 5
                for reason in (
                    "Activation & licence",
                    "Changement d'appareil",
                    "Signaler un problème",
                    "Offres Bureau / Cyber & Flotte",
                    "Autre demande",
                ):
                    wa_url = ui.build_support_whatsapp_url(reason)
                    assert wa_url.startswith("https://wa.me/24177764630?text="), wa_url
                    decoded = urllib.parse.unquote(wa_url.split("?text=", 1)[1])
                    assert reason in decoded
                    assert "ID appareil : ND-SUPP-1234" in decoded
                    assert f"Version : v{app.APP_VERSION}" in decoded
                    assert "Plateforme : Windows" in decoded or "Plateforme : macOS" in decoded
                    assert "Offre actuelle :" in decoded
                    assert "Description : " in decoded

                # 4) Bloc e-mail secours netdropofficiel@gmail.com (Gmail web, Outlook web, mailto:)
                gmail_url = ui.build_support_gmail_url()
                assert gmail_url.startswith("https://mail.google.com/mail/?view=cm&fs=1&to=netdropofficiel@gmail.com&su="), gmail_url
                decoded_g = urllib.parse.unquote(gmail_url)
                assert "[NetDrop Support] Demande d'assistance (ND-SUPP-1234)" in decoded_g
                assert "ID appareil : ND-SUPP-1234" in decoded_g
                assert f"Version : v{app.APP_VERSION}" in decoded_g
                assert "Offre actuelle :" in decoded_g and "Description : " in decoded_g

                outlook_url = ui.build_support_outlook_url()
                assert outlook_url.startswith("https://outlook.live.com/mail/0/deeplink/compose?to=netdropofficiel@gmail.com&subject="), outlook_url
                decoded_o = urllib.parse.unquote(outlook_url)
                assert "[NetDrop Support] Demande d'assistance (ND-SUPP-1234)" in decoded_o
                assert "ID appareil : ND-SUPP-1234" in decoded_o

                mailto = ui.build_support_mailto_url()
                assert mailto.startswith("mailto:netdropofficiel@gmail.com?subject="), mailto
                decoded_m = urllib.parse.unquote(mailto)
                assert "[NetDrop Support] Demande d'assistance (ND-SUPP-1234)" in decoded_m
                assert "ID appareil : ND-SUPP-1234" in decoded_m
                assert f"Version : v{app.APP_VERSION}" in decoded_m

                # Popup sélecteur Gmail / Outlook / App mail du PC
                opened_urls: list[str] = []
                orig_wb_open = app.webbrowser.open
                app.webbrowser.open = lambda u, *_a, **_kw: opened_urls.append(str(u)) or True  # type: ignore[assignment]
                try:
                    popup = ui._open_support_email_chooser()
                    assert popup.winfo_exists()
                    assert "Gmail (navigateur)" in popup.btn_gmail.cget("text")
                    assert "Outlook / Hotmail (navigateur)" in popup.btn_outlook.cget("text")
                    assert "Application mail du PC" in popup.btn_mailto.cget("text")
                    popup.btn_gmail.invoke()
                    assert len(opened_urls) == 1 and opened_urls[0].startswith("https://mail.google.com/mail/?view=cm&fs=1&to=netdropofficiel@gmail.com&su=")
                finally:
                    app.webbrowser.open = orig_wb_open  # type: ignore[assignment]

                # 5) Dossier des logs accessible
                log_dir = ui.get_logs_dir()
                assert log_dir.is_dir()

                # 6) Copie presse-papiers
                ui._copy_to_clipboard_with_feedback("netdropofficiel@gmail.com", ui.btn_support_email_copy, "Copier l'e-mail")
                assert ui.clipboard_get() == "netdropofficiel@gmail.com"
                assert ui.btn_support_email_copy.cget("text") == "Copié !"

                # 7) Accordéon FAQ (5 questions qui s'ouvrent et se ferment)
                assert len(ui._support_faq_items) == 5
                for item in ui._support_faq_items:
                    assert item["open"] is False
                    item["toggle"]()
                    assert item["open"] is True and item["answer"].winfo_manager() == "pack"
                    item["toggle"]()
                    assert item["open"] is False and item["answer"].winfo_manager() == ""
                assert "netdropofficiel@gmail.com" in ui._support_faq_items[1]["answer"].cget("text")
            finally:
                ui.shutdown()
        finally:
            app.P2PEngine.start = orig_start  # type: ignore[method-assign]
            app.get_config_path = orig_cfg  # type: ignore[assignment]
    print("  OK")


def test_3_android_support_ui_360_and_412() -> None:
    print("[Test 3] Android Service client (360 px & 412 px) : header, fullscreen, 4 onglets, WhatsApp, e-mail, FAQ...")
    edge = shutil.which("msedge") or r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
    if not Path(edge).is_file():
        print("  SKIP (Edge non trouvé)")
        return

    app_uri = (ROOT / "web-mobile" / "index.html").as_uri()
    for width in (360, 412):
        with tempfile.TemporaryDirectory() as prof:
            wrapper = Path(prof) / "support_check.html"
            wrapper.write_text(
                f"""<!doctype html><html><head><meta charset="utf-8"></head>
<body style="margin:0"><iframe id="f" src="{app_uri}" style="width:{width}px;height:820px;border:0"></iframe>
<script>
const f = document.getElementById("f");
f.onload = () => {{
  setTimeout(() => {{
    const d = f.contentDocument;
    const w = f.contentWindow;
    const issues = [];
    const headerItems = [
      d.querySelector(".brand"),
      d.getElementById("btn-header-license"),
      d.querySelector(".status-pill"),
      d.getElementById("btn-open-support"),
      d.getElementById("btn-open-settings")
    ].filter(Boolean).map(el => ({{ id: el.id || el.className, r: el.getBoundingClientRect() }}));
    for (let i = 0; i < headerItems.length; i++) {{
      if (headerItems[i].r.right > w.innerWidth + 1) issues.push("clip:" + headerItems[i].id + ":" + headerItems[i].r.right);
      for (let j = i + 1; j < headerItems.length; j++) {{
        const a = headerItems[i].r, b = headerItems[j].r;
        const ox = Math.min(a.right, b.right) - Math.max(a.left, b.left);
        const oy = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
        if (ox > 1 && oy > 1) issues.push("overlap:" + headerItems[i].id + ":" + headerItems[j].id);
      }}
    }}
    const tabs = d.querySelectorAll(".tab-bar .tab-btn").length;
    const supRect = d.getElementById("btn-open-support").getBoundingClientRect();
    const supVisibleNormal = supRect.width > 0 && supRect.height > 0;
    d.body.classList.add("map-tab-active", "map-nav-fullscreen");
    const supRectFs = d.getElementById("btn-open-support").getBoundingClientRect();
    const supHiddenFs = supRectFs.height === 0 || w.getComputedStyle(d.querySelector(".app-header")).display === "none";
    d.body.classList.remove("map-tab-active", "map-nav-fullscreen");

    d.getElementById("btn-open-support").click();
    setTimeout(() => {{
      const modal = d.querySelector("#support-modal .support-modal");
      const reasonBtns = Array.from(d.querySelectorAll("#support-reasons-list .support-reason-btn"));
      const faqItems = Array.from(d.querySelectorAll("#support-faq-list .support-faq-item"));
      const mailUrl = d.getElementById("btn-support-email-send").getAttribute("data-mailto-url") || "";
      const waOk = reasonBtns.length === 5 && reasonBtns.every(b => (b.getAttribute("data-wa-url") || "").startsWith("https://wa.me/24177764630?text="));
      faqItems[1].querySelector(".support-faq-q").click();
      const faqOpen = faqItems[1].classList.contains("is-open") && faqItems[1].textContent.includes("netdropofficiel@gmail.com");
      const res = {{
        width: w.innerWidth,
        issues,
        tabs,
        supVisibleNormal,
        supHiddenFs,
        waOk,
        mailOk: mailUrl.startsWith("mailto:netdropofficiel@gmail.com?subject="),
        faqCount: faqItems.length,
        faqOpen,
        modalOverflow: modal.scrollWidth > modal.clientWidth + 1,
        pageOverflow: d.documentElement.scrollWidth > d.documentElement.clientWidth + 1,
      }};
      document.body.setAttribute("data-res", JSON.stringify(res));
    }}, 200);
  }}, 400);
}};
</script></body></html>""",
                encoding="utf-8",
            )
            proc = subprocess.run(
                [
                    str(edge),
                    "--headless=new",
                    "--disable-gpu",
                    f"--user-data-dir={prof}",
                    "--allow-file-access-from-files",
                    f"--window-size={max(width, 500)},900",
                    "--dump-dom",
                    "--virtual-time-budget=3500",
                    wrapper.as_uri(),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=35,
            )
            m = re.search(r'data-res="([^"]+)"', proc.stdout)
            assert m is not None, f"Pas de résultat DOM Android {width}px"
            res = json.loads(_html.unescape(m.group(1)))
            assert not res["issues"], f"{width}px header issues: {res}"
            assert res["tabs"] == 4, res
            assert res["supVisibleNormal"] and res["supHiddenFs"], res
            assert res["waOk"] and res["mailOk"], res
            assert res["faqCount"] == 5 and res["faqOpen"], res
            assert not res["modalOverflow"] and not res["pageOverflow"], res
            print(f"  Android {width}px -> OK (header 0 overlap/clip, masqué plein écran, 4 onglets, 5 WhatsApp, mailto, 5 FAQ)")
    print("  OK")


def main() -> None:
    test_1_android_mailto_and_no_ai()
    test_2_pc_customer_service_tab_and_helpers()
    test_3_android_support_ui_360_and_412()
    print("\nALL CUSTOMER SERVICE (PC + ANDROID + EMAIL) TESTS PASSED!")


if __name__ == "__main__":
    main()
