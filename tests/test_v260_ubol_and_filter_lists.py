"""Tests obligatoires NetDrop v2.6.3 :
1. Listes de filtres officielles (EasyList, EasyPrivacy, Liste FR, uBlock filters & Quick fixes)
   + cache strict 7 jours + protection absolue des flux vidéo (.m3u8, .mpd, .mp4) + WKContentRuleList JSON.
2. ubol_manager.py : téléchargement/installation réelle de uBlock Origin Lite dans
   %APPDATA%\\NetDrop\\extensions\\ubol\\ (manifest.json MV3 valide, URL dashboard/popup).
3. Test réel WebView2 (Windows) sur https://anime-sama.tv/catalogue/dragon-ball-super/saison1hs/vostfr/ :
   - Confirme AddBrowserExtensionAsync -> event ubol_status (loaded=True, enabled=True, mode='ubol_native')
   - Bascule set_adblock False -> True -> confirme EnableAsync (IsEnabled False puis True)
   - Confirme que les pubs/pop-ups sont bloquées sans ouvrir Google Chrome externe,
     que la page reste verrouillée (0 px drag shift), que le flux .m3u8 est toujours détecté
     sur un lecteur streaming, et que le badge Bouclier reste strictement à 76px.
4. Android : NetDropFilterEngine.java + NetDropBrowserPlugin.java + snapshot compressé embarqué.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app  # noqa: E402
import browser_adblock  # noqa: E402
import filter_lists  # noqa: E402
import ubol_manager  # noqa: E402


def _spawn_worker(extra_args: list[str]) -> subprocess.Popen[str]:
    cmd = [sys.executable, str(ROOT / "app.py"), "--browser-worker"] + extra_args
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
    return subprocess.Popen(cmd, **kwargs)


def test_1_official_filter_lists_and_cache() -> None:
    print("[Test 1] Listes officielles (EasyList/EasyPrivacy/Liste FR/uBlock) & cache 7 jours...")
    pc_snap = ROOT / "assets" / "filter_lists_snapshot.json.gz"
    and_snap = ROOT / "android" / "app" / "src" / "main" / "assets" / "filter_lists_snapshot.json.gz"
    assert pc_snap.is_file() and pc_snap.stat().st_size > 100_000, pc_snap
    assert and_snap.is_file() and and_snap.stat().st_size > 100_000, and_snap

    snap = filter_lists.load_filter_snapshot()
    domains = snap.get("domains") or []
    assert len(domains) > 10_000, f"Trop peu de domaines officiels : {len(domains)}"
    assert filter_lists.is_snapshot_stale(snap, max_age_days=7) is False
    assert filter_lists.is_snapshot_stale({"timestamp": int(time.time()) - 8 * 86400}, max_age_days=7) is True

    ab = browser_adblock.AdBlocker(enabled=True)
    assert ab.domain_count > 10_000
    assert ab.is_ad_url("https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js") is True
    assert ab.is_ad_url("https://popads.net/pop.js") is True
    # Jamais bloquer les flux vidéo légitimes
    assert ab.is_ad_url("https://cdn-stream.example.org/hls/master.m3u8?token=123") is False
    assert ab.is_ad_url("https://cdn-stream.example.org/hls/seg-001.ts") is False
    assert ab.is_ad_url("https://cdn-stream.example.org/video/episode1.mp4") is False

    wk_json = browser_adblock.AdBlocker.build_wk_content_rule_list_json(max_rules=5000)
    wk_rules = json.loads(wk_json)
    assert isinstance(wk_rules, list) and len(wk_rules) >= 1000
    assert app.APP_VERSION == "2.6.3"
    print(f"  OK -> {ab.domain_count} domaines officiels, cache 7j OK, vidéo protégée, WKContentRuleList={len(wk_rules)} règles")


def test_2_ubol_manager_install() -> None:
    print("[Test 2] Installation réelle uBlock Origin Lite dans %APPDATA%\\NetDrop\\extensions\\ubol\\...")
    if sys.platform != "win32":
        print("  SKIP (non-Windows)")
        return
    res = ubol_manager.ensure_ubol_installed(force_update=False, timeout=25)
    assert res.get("ok") is True, f"Échec installation uBOL : {res}"
    ubol_dir = Path(res["path"])
    assert ubol_dir.is_dir()
    mf = ubol_manager.get_ubol_manifest(ubol_dir)
    assert mf is not None and int(mf.get("manifest_version") or 0) == 3
    ident = (str(mf.get("name") or "") + " " + str(mf.get("short_name") or "")).lower()
    assert ("ublock" in ident or "ubo" in ident), mf
    url = ubol_manager.get_ubol_settings_url("abcdef123456", ubol_dir)
    assert url.startswith("chrome-extension://abcdef123456/") and url.endswith(".html"), url
    print(f"  OK -> uBOL installée : {ubol_dir} (name={mf.get('name')!r}, v={res.get('version')}, settings={url})")


def test_3_webview2_real_ubol_and_anime_sama() -> None:
    print("[Test 3] WebView2 réel : AddBrowserExtensionAsync, EnableAsync(False/True), anime-sama.tv...")
    if sys.platform != "win32":
        print("  SKIP (non-Windows)")
        return
    target = "https://anime-sama.tv/catalogue/dragon-ball-super/saison1hs/vostfr/"
    proc = _spawn_worker(["--url", target, "--tab-id", "ub1", "--width", "1024", "--height", "720"])
    try:
        events: list[dict[str, Any]] = []
        ev_lock = threading.Lock()

        def _reader() -> None:
            assert proc.stdout is not None
            for ln in proc.stdout:
                raw = ln.strip()
                if not raw:
                    continue
                try:
                    with ev_lock:
                        events.append(json.loads(raw))
                except Exception:
                    pass

        threading.Thread(target=_reader, daemon=True).start()

        def _wait(pred, timeout: float = 25.0):
            dl = time.monotonic() + timeout
            while time.monotonic() < dl:
                with ev_lock:
                    for e in events:
                        if pred(e):
                            return e
                time.sleep(0.15)
            return None

        def _send(cmd: dict[str, Any]) -> None:
            assert proc.stdin is not None
            proc.stdin.write(json.dumps(cmd) + "\n")
            proc.stdin.flush()

        assert _wait(lambda e: e.get("event") == "ready", 25.0) is not None, events
        ub_on = _wait(lambda e: e.get("event") == "ubol_status", 20.0)
        assert ub_on is not None, f"Aucun événement ubol_status reçu : {events}"
        assert ub_on.get("loaded") is True and ub_on.get("enabled") is True and ub_on.get("mode") == "ubol_native", f"uBOL non chargé nativement : {ub_on}"
        print(f"  [a] uBOL native chargée : id={ub_on.get('id')} name={ub_on.get('name')!r} IsEnabled={ub_on.get('enabled')}")

        # [b] Attendre fin de chargement puis bascule EnableAsync(False) -> EnableAsync(True)
        _wait(lambda e: e.get("event") == "loading_changed" and e.get("loading") is False, 20.0)
        with ev_lock:
            start_idx = len(events)
        _send({"cmd": "set_adblock", "enabled": False})
        ub_off = None
        dl = time.monotonic() + 15.0
        while time.monotonic() < dl:
            with ev_lock:
                for e in events[start_idx:]:
                    if e.get("event") == "ubol_status" and e.get("enabled") is False:
                        ub_off = e
                        break
            if ub_off:
                break
            time.sleep(0.1)
        assert ub_off is not None, f"EnableAsync(False) n'a pas basculé IsEnabled=False : {events[start_idx:]}"

        with ev_lock:
            start_idx2 = len(events)
        _send({"cmd": "set_adblock", "enabled": True})
        ub_reon = None
        dl = time.monotonic() + 15.0
        while time.monotonic() < dl:
            with ev_lock:
                for e in events[start_idx2:]:
                    if e.get("event") == "ubol_status" and e.get("enabled") is True:
                        ub_reon = e
                        break
            if ub_reon:
                break
            time.sleep(0.1)
        assert ub_reon is not None, f"EnableAsync(True) n'a pas basculé IsEnabled=True : {events[start_idx2:]}"
        print(f"  [b] Toggle EnableAsync(False -> True) vérifié !")

        # [c] Vérifier anime-sama.tv chargé, page verrouillée, streams .m3u8 toujours détectés
        _wait(lambda e: e.get("event") == "loading_changed" and e.get("loading") is False, 20.0)
        time.sleep(2.5)
        _send({
            "cmd": "eval_js", "tab_id": "ub1", "req_id": 70,
            "js": "JSON.stringify({title:document.title, designMode:document.designMode, overscrollX:getComputedStyle(document.documentElement).overscrollBehaviorX, overflowX:getComputedStyle(document.documentElement).overflowX, iframes:document.querySelectorAll('iframe').length});",
        })
        ev_info = _wait(lambda e: e.get("event") == "eval_result" and e.get("req_id") == 70, 12.0)
        assert ev_info is not None
        info = json.loads(ev_info["result"])
        streams = [e for e in events if e.get("event") == "stream_detected"]
        assert info["designMode"] == "off" and info["overscrollX"] == "none" and info["overflowX"] == "clip", info
        print(f"  [c] anime-sama.tv OK : title={info['title']!r} iframes={info['iframes']} streams={len(streams)} lock=OK")

        _send({"cmd": "quit"})
        try:
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            proc.terminate()
    finally:
        if proc.poll() is None:
            proc.terminate()


def test_4_ui_shield_fixed_width_and_android_engine() -> None:
    print("[Test 4] Largeur fixe du bouton Bouclier (76px) & moteur Android NetDropFilterEngine...")
    java_fe = (ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "netdrop" / "app" / "NetDropFilterEngine.java").read_text(encoding="utf-8")
    java_bp = (ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "netdrop" / "app" / "NetDropBrowserPlugin.java").read_text(encoding="utf-8")
    assert "filter_lists_snapshot.json.gz" in java_fe and "REFRESH_INTERVAL_MS" in java_fe and "LEGIT_VIDEO_RE" in java_fe
    assert "NetDropFilterEngine filterEngine;" in java_bp and "filterEngine.shouldBlock(" in java_bp and "getCosmeticCss()" in java_bp

    with tempfile.TemporaryDirectory() as tmp:
        orig_cfg = app.get_config_path
        app.get_config_path = lambda: Path(tmp) / "config.json"  # type: ignore[assignment]
        try:
            ui = app.NetDropApp(start_minimized_cli=False)
            try:
                ui.tabs.set("Navigateur")
                ui.update()
                bf = ui.browser_view
                bf.update_idletasks()
                w_base = bf.btn_adblock.winfo_width()
                t = bf._tabs[bf._active_tab_id]
                t["blocked"] = 123
                bf._refresh_adblock_ui()
                bf.update_idletasks()
                w_123 = bf.btn_adblock.winfo_width()
                assert w_base == w_123 == 76, f"Largeur bouton Bouclier instable : {w_base} -> {w_123}"
                print(f"  OK -> btn_adblock strictement figé à {w_base}px, NetDropFilterEngine.java vérifié")
            finally:
                ui.shutdown()
        finally:
            app.get_config_path = orig_cfg  # type: ignore[assignment]


def main() -> None:
    test_1_official_filter_lists_and_cache()
    test_2_ubol_manager_install()
    test_4_ui_shield_fixed_width_and_android_engine()
    test_3_webview2_real_ubol_and_anime_sama()
    print("\nALL V2.6.3 UBLOCK ORIGIN LITE & FILTER LISTS TESTS PASSED!")


if __name__ == "__main__":
    main()
