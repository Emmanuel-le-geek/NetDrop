"""Tests automatisés — Téléchargeur universel HTTP multi-connexions & interception WebView2 (v2.11.5).

Vérifie :
1. Unitaires :
   - Détection d'extensions et en-têtes téléchargeables (`is_downloadable_file_url`, `is_download_response_headers`,
     `extract_download_filename`, `should_ignore_download_navigation_error`, `build_download_started_html`).
   - 7 catégories universelles (`Compressés`, `Programmes`, `Images disque`, `Vidéos`, `Musique`, `Documents`, `Autres`).
   - Vérification de l'espace disque (`check_disk_space`).
2. Moteur HTTP universel (`video_downloader.py`) :
   - (a) Téléchargement `.part1.rar` et URL sans extension (`Content-Disposition: attachment` / `application/octet-stream`)
     routés vers le moteur HTTP universel (JAMAIS `yt-dlp`).
   - Multi-connexions direct-to-`.ndpart` + **pause / reprise réelle** + SHA-256 exact + nettoyage `.ndpart`/`.ndpart.json`.
   - Renommage anti-écrasement (`OG6847-JFUEM14.part1 (1).rar`).
   - (b) Repli automatique en 1 connexion continue si le serveur refuse `Range` OU renvoie HTTP `429`/`503` sur les requêtes parallèles.
3. E2E réel dans `dist\\NetDrop\\NetDrop.exe --browser-worker` :
   - Lien `.part1.rar` dans le même onglet -> `download_request` avec nom, taille, `Cookie`, `Referer`, `User-Agent`,
     zéro `"Page inaccessible"` / `"ConnectionAborted"`.
   - Lien `.zip` en `target="_blank"` (onglet vide) -> `download_request` + `download_tab_auto_close`.
   - Téléchargement `blob:` -> non annulé, redirigé vers `Downloads\\NetDrop\\Compressés\\mega_export*.zip`, fichier écrit,
     événements `native_download_progress` (`completed`), puis nettoyé.
   - Domaine réellement inexistant (`https://domaine-inexistant-test.invalid`) -> `"Page inaccessible"` (`HostNameNotResolved`).
"""

from __future__ import annotations

import ctypes
import hashlib
import http.server
import json
import os
import re
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DIST_EXE = ROOT / "dist" / "NetDrop" / "NetDrop.exe"
sys.path.insert(0, str(ROOT))

import browser_view as bv  # noqa: E402
import video_downloader as vd  # noqa: E402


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


def test_1_unit_helpers_categories_and_disk_check() -> None:
    print("[Test 1] Unitaires : détection DL, 7 catégories, espace disque, anti-ConnectionAborted...")

    for u in (
        "https://download.example.com/OG6847-JFUEM14.part1.rar",
        "https://cdn.example.com/archive.zip?token=abc",
        "https://cdn.example.com/backup.tar.gz",
        "https://cdn.example.com/tool.7z",
        "https://cdn.example.com/setup.exe",
        "https://cdn.example.com/app.msi",
        "https://cdn.example.com/app.apk",
        "https://cdn.example.com/ubuntu.iso",
        "https://cdn.example.com/mac.dmg",
        "https://cdn.example.com/doc.pdf",
        "https://cdn.example.com/video.mkv",
        "https://cdn.example.com/file?filename=archive.rar",
    ):
        assert bv.is_downloadable_file_url(u) is True, f"Non détecté : {u}"

    assert bv.is_downloadable_file_url("https://www.google.com/search?q=test") is False
    assert bv.is_downloadable_file_url("https://example.com/index.html") is False

    assert bv.is_download_response_headers("application/x-rar-compressed", "") is True
    assert bv.is_download_response_headers("application/octet-stream", "") is True
    assert bv.is_download_response_headers("text/plain", 'attachment; filename="a.rar"') is True
    assert bv.is_download_response_headers("text/html; charset=utf-8", "") is False

    assert bv.extract_download_filename(r"C:\Users\x\Downloads\OG6847-JFUEM14.part1.rar", "", "") == "OG6847-JFUEM14.part1.rar"
    assert bv.extract_download_filename("", 'attachment; filename="test.zip"', "") == "test.zip"
    assert bv.extract_download_filename("", "attachment; filename*=UTF-8''mon%20archive.7z", "") == "mon archive.7z"
    assert bv.extract_download_filename("", "", "https://dl.test/path/game.part2.rar?sig=1") == "game.part2.rar"

    assert bv.should_ignore_download_navigation_error("ConnectionAborted", "https://mediafire.test/file.rar", download_recent=True) is True
    assert bv.should_ignore_download_navigation_error("OperationCanceled", "https://mediafire.test/file", content_disposition='attachment; filename="x.bin"') is True
    assert bv.should_ignore_download_navigation_error("ConnectionAborted", "https://mediafire.test/file.rar") is True
    assert bv.should_ignore_download_navigation_error("ConnectionAborted", "https://example.com/page.html") is False
    assert bv.should_ignore_download_navigation_error("HostNameNotResolved", "https://bad.invalid/file.rar", download_recent=True) is False

    dl_html = bv.build_download_started_html("OG6847-JFUEM14.part1.rar", "https://example.com/OG6847-JFUEM14.part1.rar")
    assert "Téléchargement lancé dans NetDrop" in dl_html
    assert "OG6847-JFUEM14.part1.rar" in dl_html

    # 7 catégories universelles
    assert list(vd.UNIVERSAL_CATEGORIES) == [
        "Compressés", "Programmes", "Images disque", "Vidéos", "Musique", "Documents", "Autres"
    ]
    cases = [
        ("OG6847-JFUEM14.part1.rar", "Compressés"),
        ("setup.exe", "Programmes"),
        ("ubuntu.iso", "Images disque"),
        ("film.mkv", "Vidéos"),
        ("track.flac", "Musique"),
        ("rapport.docx", "Documents"),
        ("inconnue.xyz123", "Autres"),
    ]
    with tempfile.TemporaryDirectory(prefix="nd_cat_") as td:
        base = Path(td)
        for fname, expected_cat in cases:
            assert vd.guess_category_for_filename(fname) == expected_cat, f"{fname} -> attendu {expected_cat}"
            p = vd.get_category_download_dir(fname, base_dir=base)
            assert p == base / expected_cat and p.is_dir()

    # Vérification espace disque
    with tempfile.TemporaryDirectory(prefix="nd_disk_") as td:
        ok, free_b, msg = vd.check_disk_space(Path(td), 1024)
        assert ok is True and free_b > 0 and msg == ""
        ok2, _free2, msg2 = vd.check_disk_space(Path(td), 10**18)
        assert ok2 is False and "Espace disque insuffisant" in msg2
    print("  OK")


class _ReusableTCPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def _make_download_test_handler(payload_rar: bytes, payload_zip: bytes, stats: dict[str, Any]):
    class _Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, _fmt: str, *_args: Any) -> None:
            return

        def _serve_bytes(self, data: bytes, filename: str, mime: str, *, allow_range: bool, throttle_429_range: bool, chunk_delay: float = 0.0, is_head: bool = False) -> None:
            total = len(data)
            rng = self.headers.get("Range")
            if allow_range and rng and rng.startswith("bytes="):
                stats["range_requests"] += 1
                if throttle_429_range and not rng.startswith("bytes=0-0"):
                    stats["throttled_429"] += 1
                    self.send_response(429)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                m = re.match(r"bytes=(\d+)-(\d*)", rng)
                if m:
                    s = int(m.group(1))
                    e = int(m.group(2)) if m.group(2) else (total - 1)
                    e = min(e, total - 1)
                    if s > e or s >= total:
                        self.send_response(416)
                        self.end_headers()
                        return
                    sliced = data[s:e + 1]
                    self.send_response(206)
                    self.send_header("Content-Type", mime)
                    self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Range", f"bytes {s}-{e}/{total}")
                    self.send_header("Content-Length", str(len(sliced)))
                    self.end_headers()
                    if not is_head:
                        step = 64 * 1024
                        for off in range(0, len(sliced), step):
                            try:
                                self.wfile.write(sliced[off:off + step])
                                self.wfile.flush()
                            except OSError:
                                return
                            if chunk_delay > 0:
                                time.sleep(chunk_delay)
                    return

            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            if allow_range:
                self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(total))
            self.end_headers()
            if not is_head:
                step = 64 * 1024
                for off in range(0, total, step):
                    try:
                        self.wfile.write(data[off:off + step])
                        self.wfile.flush()
                    except OSError:
                        return
                    if chunk_delay > 0:
                        time.sleep(chunk_delay)

        def do_HEAD(self) -> None:  # noqa: N802
            p = self.path.split("?", 1)[0]
            if p == "/dl/OG6847-JFUEM14.part1.rar":
                self._serve_bytes(payload_rar, "OG6847-JFUEM14.part1.rar", "application/x-rar-compressed", allow_range=True, throttle_429_range=False, is_head=True)
            elif p == "/get/12345":
                self._serve_bytes(payload_zip, "payload.bin", "application/octet-stream", allow_range=True, throttle_429_range=False, is_head=True)
            elif p == "/dl/no-range.bin":
                self._serve_bytes(payload_rar, "no-range.bin", "application/octet-stream", allow_range=False, throttle_429_range=False, is_head=True)
            elif p == "/dl/throttle-429.rar":
                self._serve_bytes(payload_rar, "throttle-429.rar", "application/x-rar-compressed", allow_range=True, throttle_429_range=True, is_head=True)
            else:
                self.send_response(404)
                self.end_headers()

        def do_GET(self) -> None:  # noqa: N802
            p = self.path.split("?", 1)[0]
            if p == "/page":
                body = (
                    "<!DOCTYPE html><html lang='fr'><head><meta charset='UTF-8'><title>MediaFire Test</title></head>"
                    "<body><a id='dl-same' href='/dl/OG6847-JFUEM14.part1.rar'>Télécharger RAR</a>"
                    "<a id='dl-blank' href='/dl/archive-test.zip' target='_blank'>Télécharger ZIP</a>"
                    "<button id='dl-blob' type='button'>Blob</button>"
                    "<script>"
                    "document.getElementById('dl-blob').addEventListener('click', function() {"
                    "  var content = new Uint8Array(65536); for (var i=0;i<content.length;i++) content[i] = i % 251;"
                    "  var b = new Blob([content], {type:'application/zip'});"
                    "  var u = URL.createObjectURL(b);"
                    "  var a = document.createElement('a'); a.href = u; a.download = 'mega_export.zip';"
                    "  document.body.appendChild(a); a.click();"
                    "});"
                    "</script></body></html>"
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Set-Cookie", "mf_session=ok123; Path=/")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif p == "/dl/OG6847-JFUEM14.part1.rar":
                self._serve_bytes(payload_rar, "OG6847-JFUEM14.part1.rar", "application/x-rar-compressed", allow_range=True, throttle_429_range=False, chunk_delay=stats.get("chunk_delay", 0.0))
            elif p == "/dl/archive-test.zip":
                self._serve_bytes(payload_zip, "archive-test.zip", "application/zip", allow_range=True, throttle_429_range=False)
            elif p == "/get/12345":
                self._serve_bytes(payload_zip, "payload.bin", "application/octet-stream", allow_range=True, throttle_429_range=False)
            elif p == "/dl/no-range.bin":
                self._serve_bytes(payload_rar, "no-range.bin", "application/octet-stream", allow_range=False, throttle_429_range=False)
            elif p == "/dl/throttle-429.rar":
                self._serve_bytes(payload_rar, "throttle-429.rar", "application/x-rar-compressed", allow_range=True, throttle_429_range=True)
            else:
                self.send_response(404)
                self.end_headers()

    return _Handler


def test_2_http_engine_multi_pause_resume_and_fallbacks() -> None:
    print("[Test 2] Moteur HTTP universel : multi-connexions, pause/reprise .ndpart, anti-écrasement, repli 1 conn...")
    payload_rar = os.urandom(3 * 1024 * 1024)  # 3 MiB -> multi-connexions (>= 2 MiB)
    payload_zip = os.urandom(128 * 1024)
    sha_rar = hashlib.sha256(payload_rar).hexdigest()

    stats: dict[str, Any] = {"range_requests": 0, "throttled_429": 0, "chunk_delay": 0.0}
    srv = _ReusableTCPServer(("127.0.0.1", 0), _make_download_test_handler(payload_rar, payload_zip, stats))
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"

    # Interdire formellement yt-dlp pendant l'analyse et le téléchargement
    orig_extract = vd._extract_ytdlp_info

    def _forbid_ytdlp(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("yt-dlp ne doit JAMAIS être appelé pour un fichier direct / attachment !")

    vd._extract_ytdlp_info = _forbid_ytdlp  # type: ignore[assignment]
    try:
        # 1) Analyse .rar -> mode=direct, catégorie=Compressés
        res_rar = vd.analyze_url(f"{base}/dl/OG6847-JFUEM14.part1.rar")
        assert res_rar["ok"] is True and res_rar["mode"] == "direct"
        assert res_rar["category"] == "Compressés" and res_rar["supports_range"] is True

        # 2) Analyse URL sans extension (/get/12345) avec Content-Disposition: attachment -> mode=direct, jamais yt-dlp
        res_ext = vd.analyze_url(f"{base}/get/12345")
        assert res_ext["ok"] is True and res_ext["mode"] == "direct"
        assert res_ext["direct_filename"] == "payload.bin"

        with tempfile.TemporaryDirectory(prefix="nd_dl_") as td:
            dest = Path(td)
            events: list[dict[str, Any]] = []
            ev_lock = threading.Lock()
            paused_ev = threading.Event()
            done_ev = threading.Event()
            err_holder: list[str] = []

            def _on_ev(e: dict[str, Any]) -> None:
                with ev_lock:
                    events.append(e)
                st = e.get("status")
                if st == "paused":
                    paused_ev.set()
                elif e.get("type") == "download_completed":
                    done_ev.set()
                elif st == "error":
                    err_holder.append(str(e.get("error") or "erreur"))
                    done_ev.set()

            dm = vd.DownloadManager(on_event=_on_ev)

            # (a) Pause réelle + vérification .ndpart/.ndpart.json + reprise -> SHA-256 exact
            stats["chunk_delay"] = 0.08
            stats["range_requests"] = 0
            did = dm.start_download(
                url=f"{base}/dl/OG6847-JFUEM14.part1.rar",
                quality={"id": "direct", "label": "Fichier direct", "format_spec": "direct", "ext": "rar"},
                dest_dir=str(dest),
                title="OG6847-JFUEM14.part1.rar",
                mode="direct",
                direct_info={
                    "ok": True,
                    "url": f"{base}/dl/OG6847-JFUEM14.part1.rar",
                    "filename": "OG6847-JFUEM14.part1.rar",
                    "total_bytes": len(payload_rar),
                    "supports_range": True,
                },
            )
            time.sleep(0.15)
            dm.pause_download(did)
            assert paused_ev.wait(timeout=8.0), "Pause non atteinte"
            ndpart = dest / "OG6847-JFUEM14.part1.rar.ndpart"
            ndmeta = dest / "OG6847-JFUEM14.part1.rar.ndpart.json"
            assert ndpart.is_file() and ndmeta.is_file(), "Fichiers .ndpart / .ndpart.json absents en pause"

            # Reprise
            stats["chunk_delay"] = 0.0
            assert dm.resume_download(did) is True
            assert done_ev.wait(timeout=15.0), f"Reprise non terminée. Erreurs={err_holder}"
            assert not err_holder, f"Erreur inattendue : {err_holder}"
            out_file = dest / "OG6847-JFUEM14.part1.rar"
            assert out_file.is_file(), "Fichier final manquant"
            assert hashlib.sha256(out_file.read_bytes()).hexdigest() == sha_rar, "SHA-256 invalide après pause/reprise"
            assert not ndpart.exists() and not ndmeta.exists(), "Fichiers partiels non nettoyés"
            assert stats["range_requests"] >= 2, f"Multi-connexions non utilisées : {stats}"
            print(f"  OK Multi-connexions + pause/reprise .ndpart + SHA-256 exact ({stats['range_requests']} requêtes Range)")

            # Anti-écrasement -> OG6847-JFUEM14.part1 (1).rar
            done_ev.clear()
            err_holder.clear()
            dm.start_download(
                url=f"{base}/dl/OG6847-JFUEM14.part1.rar",
                quality={"id": "direct", "label": "Fichier direct", "format_spec": "direct", "ext": "rar"},
                dest_dir=str(dest),
                title="OG6847-JFUEM14.part1.rar",
                mode="direct",
                direct_info={
                    "ok": True,
                    "url": f"{base}/dl/OG6847-JFUEM14.part1.rar",
                    "filename": "OG6847-JFUEM14.part1.rar",
                    "total_bytes": len(payload_rar),
                    "supports_range": True,
                },
            )
            assert done_ev.wait(timeout=15.0) and not err_holder
            dup_file = dest / "OG6847-JFUEM14.part1 (1).rar"
            assert dup_file.is_file() and hashlib.sha256(dup_file.read_bytes()).hexdigest() == sha_rar
            print("  OK Renommage anti-écrasement (OG6847-JFUEM14.part1 (1).rar)")

            # (b1) Serveur refusant Range -> 1 connexion continue
            done_ev.clear()
            err_holder.clear()
            dm.start_download(
                url=f"{base}/dl/no-range.bin",
                quality={"id": "direct", "label": "Fichier direct", "format_spec": "direct", "ext": "bin"},
                dest_dir=str(dest),
                title="no-range.bin",
                mode="direct",
            )
            assert done_ev.wait(timeout=15.0) and not err_holder
            nr_file = dest / "no-range.bin"
            assert nr_file.is_file() and hashlib.sha256(nr_file.read_bytes()).hexdigest() == sha_rar
            print("  OK Serveur sans Range -> repli 1 connexion continue")

            # (b2) Serveur renvoyant 429 sur Range parallèles -> bascule automatique 1 connexion continue
            done_ev.clear()
            err_holder.clear()
            stats["throttled_429"] = 0
            dm.start_download(
                url=f"{base}/dl/throttle-429.rar",
                quality={"id": "direct", "label": "Fichier direct", "format_spec": "direct", "ext": "rar"},
                dest_dir=str(dest),
                title="throttle-429.rar",
                mode="direct",
                direct_info={
                    "ok": True,
                    "url": f"{base}/dl/throttle-429.rar",
                    "filename": "throttle-429.rar",
                    "total_bytes": len(payload_rar),
                    "supports_range": True,
                },
            )
            assert done_ev.wait(timeout=15.0), f"Repli 429 non terminé : {err_holder}"
            assert not err_holder, f"Échec repli 429 : {err_holder}"
            t_file = dest / "throttle-429.rar"
            assert t_file.is_file() and hashlib.sha256(t_file.read_bytes()).hexdigest() == sha_rar
            assert stats["throttled_429"] >= 1
            print(f"  OK Repli automatique HTTP 429 -> 1 connexion continue (SHA-256 exact, 429={stats['throttled_429']})")
    finally:
        vd._extract_ytdlp_info = orig_extract
        srv.shutdown()
        srv.server_close()


def test_3_compiled_exe_webview2_direct_and_blob() -> None:
    print("[Test 3] E2E dist\\NetDrop\\NetDrop.exe --browser-worker (.rar, target=_blank .zip, blob:, DNS invalide)...")
    assert DIST_EXE.is_file(), f"Binaire compilé introuvable : {DIST_EXE}"

    payload_rar = os.urandom(64 * 1024)
    payload_zip = os.urandom(32 * 1024)
    stats: dict[str, Any] = {"range_requests": 0, "throttled_429": 0, "chunk_delay": 0.0}
    srv = _ReusableTCPServer(("127.0.0.1", 0), _make_download_test_handler(payload_rar, payload_zip, stats))
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"

    root = tk.Tk()
    root.title("NetDrop Universal DL Host")
    root.geometry("1040x700+80+40")
    host = tk.Frame(root, bg="#0B0F17")
    host.pack(fill="both", expand=True)
    root.update()
    host_hwnd = int(host.winfo_id())

    proc = subprocess.Popen(
        [
            str(DIST_EXE), "--browser-worker",
            "--parent-hwnd", str(host_hwnd),
            "--width", "1000", "--height", "640",
            "--tab-id", "tab_1",
            "--url", f"{base}/page",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )

    events: list[dict[str, Any]] = []
    ev_lock = threading.Lock()
    blob_saved_paths: list[Path] = []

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

    threading.Thread(target=_read_out, daemon=True).start()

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

    def _eval(tab_id: str, js: str) -> Any:
        nonlocal req_seq
        req_seq += 1
        rid = req_seq
        idx = len(events)
        _send({"cmd": "eval_js", "tab_id": tab_id, "req_id": rid, "js": js})
        ev = _wait_ev(lambda e: e.get("event") == "eval_result" and e.get("req_id") == rid, start_idx=idx, timeout=12.0)
        assert ev is not None, f"Pas de réponse eval_js pour {js!r}"
        return ev.get("result")

    def _tab_info(tab_id: str) -> dict[str, Any]:
        nonlocal req_seq
        req_seq += 1
        rid = req_seq
        idx = len(events)
        _send({"cmd": "tab_info", "tab_id": tab_id, "req_id": rid})
        ev = _wait_ev(lambda e: e.get("event") == "tab_info" and e.get("req_id") == rid, start_idx=idx, timeout=8.0)
        assert ev is not None
        return ev

    try:
        assert _wait_ev(lambda e: e.get("event") == "ready" and e.get("tab_id") == "tab_1", timeout=25.0) is not None
        assert _wait_ev(lambda e: e.get("event") == "loading_changed" and e.get("tab_id") == "tab_1" and e.get("loading") is False, timeout=15.0) is not None

        # (1) Même onglet -> .part1.rar intercepté + cookies/Referer/UA + zéro Page inaccessible / ConnectionAborted
        idx = len(events)
        _eval("tab_1", "document.getElementById('dl-same').click(); 'CLICKED'")
        dl_ev = _wait_ev(lambda e: e.get("event") == "download_request" and e.get("tab_id") == "tab_1", start_idx=idx, timeout=15.0)
        assert dl_ev is not None, f"download_request non émis pour .part1.rar. Events={events[idx:]}"
        pl = dl_ev["payload"]
        assert pl["is_direct_download"] is True
        assert pl["suggested_filename"] == "OG6847-JFUEM14.part1.rar", pl
        assert int(pl["filesize"]) == len(payload_rar), pl
        hdrs = pl.get("http_headers") or {}
        assert "mf_session=ok123" in str(hdrs.get("Cookie") or ""), f"Cookie absent : {hdrs}"
        assert "/page" in str(hdrs.get("Referer") or ""), f"Referer absent : {hdrs}"
        assert "Chrome/" in str(hdrs.get("User-Agent") or ""), f"User-Agent absent : {hdrs}"
        time.sleep(0.5)
        t1_txt = str(_eval("tab_1", "(document.body && document.body.innerText) || ''") or "")
        assert "Page inaccessible" not in t1_txt and "ConnectionAborted" not in t1_txt, f"Faux écran d'erreur : {t1_txt!r}"
        with ev_lock:
            auto_closes = [e for e in events[idx:] if e.get("event") == "download_tab_auto_close" and e.get("tab_id") == "tab_1"]
        assert not auto_closes, "L'onglet principal ayant déjà une page chargée ne doit pas se fermer"
        print("  OK Même onglet .part1.rar : download_request + Cookie/Referer/UA + zéro ConnectionAborted")

        # (2) Nouvel onglet vide (target="_blank") -> download_request + download_tab_auto_close
        idx = len(events)
        _send({"cmd": "create_tab", "tab_id": "tab_2", "url": f"{base}/dl/archive-test.zip", "private": False, "activate": True, "opener_tab_id": "tab_1", "opener_url": f"{base}/page"})
        dl_ev2 = _wait_ev(lambda e: e.get("event") == "download_request" and e.get("tab_id") == "tab_2", start_idx=idx, timeout=15.0)
        assert dl_ev2 is not None, f"download_request absent sur tab_2. Events={events[idx:]}"
        assert dl_ev2["payload"]["suggested_filename"] == "archive-test.zip", dl_ev2["payload"]
        ac_ev = _wait_ev(lambda e: e.get("event") == "download_tab_auto_close" and e.get("tab_id") == "tab_2", start_idx=idx, timeout=8.0)
        assert ac_ev is not None and ac_ev.get("opener_tab_id") == "tab_1", f"auto_close manquant : {ac_ev}"
        _send({"cmd": "close_tab", "tab_id": "tab_2"})
        time.sleep(0.3)
        print("  OK Nouvel onglet vide .zip : download_request + download_tab_auto_close vers tab_1")

        # (3) Téléchargement blob: sur un onglet dédié (évite la limite Chromium de 1 téléchargement auto par page)
        idx = len(events)
        _send({"cmd": "create_tab", "tab_id": "tab_blob", "url": f"{base}/page", "private": False, "activate": True})
        assert _wait_ev(lambda e: e.get("event") == "loading_changed" and e.get("tab_id") == "tab_blob" and e.get("loading") is False, start_idx=idx, timeout=15.0) is not None
        idx_b = len(events)
        _eval("tab_blob", "document.getElementById('dl-blob').click(); 'BLOB_CLICKED'")
        blob_done = _wait_ev(
            lambda e: (
                e.get("event") == "native_download_progress"
                and (e.get("payload") or {}).get("status") == "completed"
            ),
            start_idx=idx_b,
            timeout=15.0,
        )
        assert blob_done is not None, f"Téléchargement blob non terminé. Events={events[idx_b:]}"
        saved_p = Path(str(blob_done["payload"]["saved_path"]))
        blob_saved_paths.append(saved_p)
        assert saved_p.is_file() and saved_p.stat().st_size == 65536, f"Fichier blob invalide : {saved_p}"
        assert "Compressés" in str(saved_p), f"Catégorie incorrecte pour blob : {saved_p}"
        print(f"  OK Téléchargement blob: -> {saved_p.name} ({saved_p.parent.name}, 65536 o)")
        _send({"cmd": "close_tab", "tab_id": "tab_blob"})
        time.sleep(0.2)

        # (4) Domaine inexistant -> toujours Page inaccessible (HostNameNotResolved)
        idx = len(events)
        bad_url = "https://domaine-inexistant-test.invalid"
        _send({"cmd": "navigate", "tab_id": "tab_1", "url": bad_url})
        assert _wait_ev(lambda e: e.get("event") == "loading_changed" and e.get("tab_id") == "tab_1" and e.get("loading") is False, start_idx=idx, timeout=20.0) is not None
        err_txt = ""
        for _ in range(25):
            time.sleep(0.2)
            root.update()
            err_txt = str(_eval("tab_1", "(document.body && document.body.innerText) || ''") or "")
            if "Page inaccessible" in err_txt and "HostNameNotResolved" in err_txt:
                break
        assert "Page inaccessible" in err_txt and "HostNameNotResolved" in err_txt, f"Attendu Page inaccessible : {err_txt!r}"
        ti = _tab_info("tab_1")
        assert str(ti.get("url") or "").startswith(bad_url), ti
        print("  OK Domaine inexistant -> Page inaccessible (HostNameNotResolved) + URL conservée")

        popups = _find_error_popups()
        assert not popups, f"Popups d'erreur détectées : {popups}"
    finally:
        for bp in blob_saved_paths:
            try:
                if bp.is_file():
                    bp.unlink()
            except OSError:
                pass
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
            srv.shutdown()
            srv.server_close()
        except Exception:
            pass
        try:
            root.destroy()
        except Exception:
            pass


def test_4_multi_8_dynamic_split_and_429_stepdown() -> None:
    print("[Test 4] 8 connexions réelles (HEAD sans Accept-Ranges + handoff WebView2), découpage dynamique & step-down 429...")
    payload_6m = os.urandom(6 * 1024 * 1024)
    sha_6m = hashlib.sha256(payload_6m).hexdigest()
    payload_4m = payload_6m[:4 * 1024 * 1024]
    sha_4m = hashlib.sha256(payload_4m).hexdigest()

    state_lock = threading.Lock()
    state: dict[str, Any] = {
        "in_flight": 0,
        "max_in_flight": 0,
        "cap_429_hits": 0,
        "range_hits": 0,
        "slow_start": 0,
    }

    class _PerfHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, _fmt: str, *_args: Any) -> None:
            return

        def _send_range_or_full(self, data: bytes, filename: str, *, omit_head_accept_ranges: bool, max_concurrent_ok: int = 0, slow_first_byte_range: bool = False, all_delay: float = 0.0, is_head: bool = False) -> None:
            total = len(data)
            rng = self.headers.get("Range")
            if is_head:
                self.send_response(200)
                self.send_header("Content-Type", "application/x-rar-compressed")
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
                if not omit_head_accept_ranges:
                    self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(total))
                self.end_headers()
                return

            if rng and rng.startswith("bytes="):
                m = re.match(r"bytes=(\d+)-(\d*)", rng)
                if m:
                    s = int(m.group(1))
                    e = int(m.group(2)) if m.group(2) else (total - 1)
                    e = min(e, total - 1)
                    if s > e or s >= total:
                        self.send_response(416)
                        self.end_headers()
                        return
                    is_probe = (s == 0 and e == 0)
                    if not is_probe:
                        with state_lock:
                            state["range_hits"] += 1
                            if max_concurrent_ok > 0 and state["in_flight"] >= max_concurrent_ok:
                                state["cap_429_hits"] += 1
                                self.send_response(429)
                                self.send_header("Content-Length", "0")
                                self.end_headers()
                                return
                            state["in_flight"] += 1
                            if state["in_flight"] > state["max_in_flight"]:
                                state["max_in_flight"] = state["in_flight"]
                    try:
                        sliced = data[s:e + 1]
                        self.send_response(206)
                        self.send_header("Content-Type", "application/x-rar-compressed")
                        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
                        self.send_header("Accept-Ranges", "bytes")
                        self.send_header("Content-Range", f"bytes {s}-{e}/{total}")
                        self.send_header("Content-Length", str(len(sliced)))
                        self.end_headers()
                        step = 64 * 1024
                        slow_this = slow_first_byte_range and (not is_probe) and s == 0
                        if slow_this:
                            with state_lock:
                                state["slow_start"] += 1
                        for off in range(0, len(sliced), step):
                            try:
                                self.wfile.write(sliced[off:off + step])
                                self.wfile.flush()
                            except OSError:
                                return
                            if slow_this:
                                time.sleep(0.06)
                            elif all_delay > 0 and not is_probe:
                                time.sleep(all_delay)
                    finally:
                        if not is_probe:
                            with state_lock:
                                state["in_flight"] = max(0, state["in_flight"] - 1)
                    return

            self.send_response(200)
            self.send_header("Content-Type", "application/x-rar-compressed")
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(total))
            self.end_headers()
            self.wfile.write(data)

        def do_HEAD(self) -> None:  # noqa: N802
            p = self.path.split("?", 1)[0]
            if p == "/mf/hidden-range.rar":
                self._send_range_or_full(payload_4m, "hidden-range.rar", omit_head_accept_ranges=True, is_head=True)
            elif p == "/mf/split-6m.rar":
                self._send_range_or_full(payload_6m, "split-6m.rar", omit_head_accept_ranges=False, is_head=True)
            elif p == "/mf/cap3-4m.rar":
                self._send_range_or_full(payload_4m, "cap3-4m.rar", omit_head_accept_ranges=False, is_head=True)
            else:
                self.send_response(404)
                self.end_headers()

        def do_GET(self) -> None:  # noqa: N802
            p = self.path.split("?", 1)[0]
            if p == "/mf/hidden-range.rar":
                self._send_range_or_full(payload_4m, "hidden-range.rar", omit_head_accept_ranges=True)
            elif p == "/mf/split-6m.rar":
                self._send_range_or_full(payload_6m, "split-6m.rar", omit_head_accept_ranges=False, slow_first_byte_range=True)
            elif p == "/mf/cap3-4m.rar":
                self._send_range_or_full(payload_4m, "cap3-4m.rar", omit_head_accept_ranges=False, max_concurrent_ok=3, all_delay=0.04)
            else:
                self.send_response(404)
                self.end_headers()

    srv = _ReusableTCPServer(("127.0.0.1", 0), _PerfHandler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"

    orig_split_min = vd.DYNAMIC_SPLIT_MIN_REMAINING
    try:
        with tempfile.TemporaryDirectory(prefix="nd_perf_") as td:
            dest = Path(td)
            events: list[dict[str, Any]] = []
            ev_lock = threading.Lock()
            done_ev = threading.Event()
            err_holder: list[str] = []

            def _on_ev(e: dict[str, Any]) -> None:
                with ev_lock:
                    events.append(e)
                if e.get("type") == "download_completed":
                    done_ev.set()
                elif e.get("status") == "error":
                    err_holder.append(str(e.get("error") or "err"))
                    done_ev.set()

            dm = vd.DownloadManager(on_event=_on_ev)
            assert dm.set_direct_connections(4) == 4
            assert dm.set_direct_connections(16) == 16
            assert dm.set_direct_connections(99) == 8
            assert dm.set_direct_connections(8) == 8

            # (a) HEAD sans Accept-Ranges + handoff WebView2 (supports_range=False, range_probed=False) -> 8 segments N.1..N.8
            probe = vd._probe_direct_url(f"{base}/mf/hidden-range.rar")
            assert probe["ok"] is True and probe["supports_range"] is True and probe["range_probed"] is True, probe

            events.clear()
            done_ev.clear()
            err_holder.clear()
            dm.start_download(
                url=f"{base}/mf/hidden-range.rar",
                quality={"id": "direct", "label": "Fichier direct", "format_spec": "direct", "ext": "rar"},
                dest_dir=str(dest),
                title="hidden-range.rar",
                mode="direct",
                direct_info={
                    "ok": True,
                    "url": f"{base}/mf/hidden-range.rar",
                    "filename": "hidden-range.rar",
                    "total_bytes": len(payload_4m),
                    "supports_range": False,
                    "range_probed": False,
                },
            )
            assert done_ev.wait(timeout=15.0) and not err_holder, f"Erreur (a) : {err_holder}"
            out_a = dest / "hidden-range.rar"
            assert out_a.is_file() and hashlib.sha256(out_a.read_bytes()).hexdigest() == sha_4m
            max_segs_a = max((len(e.get("segments") or []) for e in events if e.get("type") == "download_progress"), default=0)
            assert max_segs_a == 8, f"Attendu 8 segments N.1..N.8, obtenu {max_segs_a}"
            print(f"  OK Handoff WebView2 + HEAD sans Accept-Ranges -> {max_segs_a} connexions (SHA-256 exact)")

            # (b) Découpage dynamique (work-stealing) : segment 1 ralenti, les autres workers volent sa 2e moitié
            vd.DYNAMIC_SPLIT_MIN_REMAINING = 256 * 1024
            events.clear()
            done_ev.clear()
            err_holder.clear()
            dm.set_direct_connections(4)
            dm.start_download(
                url=f"{base}/mf/split-6m.rar",
                quality={"id": "direct", "label": "Fichier direct", "format_spec": "direct", "ext": "rar"},
                dest_dir=str(dest),
                title="split-6m.rar",
                mode="direct",
                direct_info={
                    "ok": True,
                    "url": f"{base}/mf/split-6m.rar",
                    "filename": "split-6m.rar",
                    "total_bytes": len(payload_6m),
                    "supports_range": True,
                    "range_probed": True,
                },
            )
            assert done_ev.wait(timeout=20.0) and not err_holder, f"Erreur (b) : {err_holder}"
            out_b = dest / "split-6m.rar"
            assert out_b.is_file() and hashlib.sha256(out_b.read_bytes()).hexdigest() == sha_6m
            assert not (dest / "split-6m.rar.ndpart").exists()
            max_segs_b = max((len(e.get("segments") or []) for e in events if e.get("type") == "download_progress"), default=0)
            assert max_segs_b > 4, f"Découpage dynamique non déclenché (max_segs={max_segs_b})"
            print(f"  OK Découpage dynamique (work-stealing) : 4 -> {max_segs_b} segments, SHA-256 exact")

            # (c) Step-down gracieux HTTP 429 quand > 3 connexions simultanées -> réussit sans échec !
            vd.DYNAMIC_SPLIT_MIN_REMAINING = orig_split_min
            with state_lock:
                state["cap_429_hits"] = 0
                state["max_in_flight"] = 0
                state["range_hits"] = 0
            events.clear()
            done_ev.clear()
            err_holder.clear()
            dm.set_direct_connections(8)
            dm.start_download(
                url=f"{base}/mf/cap3-4m.rar",
                quality={"id": "direct", "label": "Fichier direct", "format_spec": "direct", "ext": "rar"},
                dest_dir=str(dest),
                title="cap3-4m.rar",
                mode="direct",
                direct_info={
                    "ok": True,
                    "url": f"{base}/mf/cap3-4m.rar",
                    "filename": "cap3-4m.rar",
                    "total_bytes": len(payload_4m),
                    "supports_range": True,
                    "range_probed": True,
                },
            )
            assert done_ev.wait(timeout=20.0), f"Timeout step-down 429 : {err_holder}"
            assert not err_holder, f"Échec step-down 429 : {err_holder}"
            out_c = dest / "cap3-4m.rar"
            assert out_c.is_file() and hashlib.sha256(out_c.read_bytes()).hexdigest() == sha_4m
            assert state["cap_429_hits"] >= 1, f"Le serveur devait renvoyer au moins un 429 : {state}"
            modes_c = {e.get("mode") for e in events if e.get("type") == "download_progress"}
            assert "direct_multi" in modes_c, f"Attendu mode direct_multi après step-down : {modes_c}"
            print(f"  OK Step-down gracieux HTTP 429 (429={state['cap_429_hits']}, max_in_flight={state['max_in_flight']}, SHA-256 exact)")
    finally:
        vd.DYNAMIC_SPLIT_MIN_REMAINING = orig_split_min
        srv.shutdown()
        srv.server_close()


if __name__ == "__main__":
    test_1_unit_helpers_categories_and_disk_check()
    test_2_http_engine_multi_pause_resume_and_fallbacks()
    test_4_multi_8_dynamic_split_and_429_stepdown()
    if "--no-exe" not in sys.argv:
        test_3_compiled_exe_webview2_direct_and_blob()
    print("\nALL UNIVERSAL DOWNLOADER TESTS PASSED!")
