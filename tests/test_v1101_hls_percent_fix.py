"""Tests obligatoires NetDrop v1.10.1 :
1. Reproduction exacte du bug de la capture (139,49 Mo / 858,21 Mo bloqué à 100 %) :
   - Tick 1 avec raw_total=0 et 6 segments total=0 -> % < 10 % (JAMAIS 100 %).
   - Tick 2 avec total=858_210_000, downloaded=139_490_000, mode='hls' -> titre '16% •', lbl_downloaded '(16%)'.
   - Auto-reset si la taille totale estimée bondit (> 1,5x) au démarrage.
   - Plafond strict à 99 % pendant downloading/merging/converting.
   - 100 % uniquement sur status == 'completed'.
   - Même comportement vérifié sur DownloadCard.
2. Test réel bout-en-bout sur flux HLS (.m3u8) de 24 segments alimentant DownloadProgressDialog :
   - Vérifie la trace réelle 0 % -> ... -> 99 % -> 100 % sans 100 % prématuré.
   - Vérifie que le % du titre == % de lbl_downloaded à chaque tick.
   - Vérifie la hauteur du tableau >= 210 (6 lignes visibles sans scroll).
   - Vérifie ffprobe h264 (yuv420p) + aac.
"""

from __future__ import annotations

import http.server
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app
import video_downloader as vd


def test_screenshot_bug_repro_dialog_and_card() -> None:
    ui = app.NetDropApp(start_minimized_cli=True)
    try:
        ui.update_idletasks()
        pdlg = ui._open_progress_dialog(
            "repro-100",
            "https://prx-de-w-3.vmpto.online/hls2/01/03039/keodhw8zkq94_n/index-v1-a1.m3u8",
            "Firefly Wedding - Saison 1.mp4",
        )
        assert int(pdlg.seg_rows_scroll.cget("height")) >= 210, pdlg.seg_rows_scroll.cget("height")

        # Tick 1 : avant fin du 1er segment .ts (raw_total=0, 6 segments avec total=0)
        pdlg.update_state({
            "status": "downloading",
            "mode": "hls",
            "title": "Firefly Wedding - Saison 1.mp4",
            "progress": 0.01,
            "downloaded_bytes": 2 * 1024 * 1024,
            "total_bytes": 0,
            "speed_mbps": 2.1,
            "eta_seconds": None,
            "segments": [
                {"id": i, "downloaded": 350 * 1024, "total": 0, "status": "Réception des données…"}
                for i in range(1, 7)
            ],
        })
        pct1 = int(re.match(r"(\d+)%", pdlg.title()).group(1))
        assert pct1 < 10, f"Faux 100% au tick 1 : {pdlg.title()!r}"
        assert pdlg._target_progress < 0.10

        # Tick 2 : exactement la capture utilisateur (139,49 Mo / 858,21 Mo -> ~16 %)
        time.sleep(0.06)
        tot_858 = int(858.21 * 1024 * 1024)
        dl_139 = int(139.49 * 1024 * 1024)
        pdlg.update_state({
            "status": "downloading",
            "mode": "hls",
            "title": "Firefly Wedding - Saison 1.mp4",
            "progress": dl_139 / tot_858,
            "downloaded_bytes": dl_139,
            "total_bytes": tot_858,
            "speed_mbps": 2.49,
            "eta_seconds": 305.0,
            "segments": [
                {"id": i, "downloaded": dl_139 // 6, "total": tot_858 // 6, "status": "Réception des données…"}
                for i in range(1, 7)
            ],
        })
        pct2 = int(re.match(r"(\d+)%", pdlg.title()).group(1))
        assert pct2 == 16, f"Attendu 16% pour 139,49/858,21 Mo, reçu {pct2}% ({pdlg.title()!r})"
        assert "(16%)" in pdlg.lbl_downloaded.cget("text"), pdlg.lbl_downloaded.cget("text")
        assert 0.15 <= pdlg._target_progress <= 0.18

        # Tick 3 : auto-reset si une estimation initiale trop basse (2 Mo -> 90%) bondit vers 858,21 Mo
        pdlg2 = ui._open_progress_dialog("repro-jump", "https://example.com/a.m3u8", "a.mp4")
        pdlg2.update_state({
            "status": "downloading", "mode": "hls", "title": "a.mp4",
            "progress": 0.90, "downloaded_bytes": 1_800_000, "total_bytes": 2_000_000,
            "speed_mbps": 1.0,
        })
        assert int(re.match(r"(\d+)%", pdlg2.title()).group(1)) == 90
        time.sleep(0.06)
        pdlg2.update_state({
            "status": "downloading", "mode": "hls", "title": "a.mp4",
            "progress": dl_139 / tot_858, "downloaded_bytes": dl_139, "total_bytes": tot_858,
            "speed_mbps": 2.5,
        })
        pct_reset = int(re.match(r"(\d+)%", pdlg2.title()).group(1))
        assert pct_reset == 16, f"Auto-reset échoué après bond de taille totale: {pct_reset}%"
        assert "(16%)" in pdlg2.lbl_downloaded.cget("text")

        # Tick 4 : 100 % prématuré pendant downloading -> plafonné strictement à 99 %
        time.sleep(0.06)
        pdlg.update_state({
            "status": "downloading", "mode": "hls", "title": "Firefly Wedding - Saison 1.mp4",
            "progress": 1.0, "downloaded_bytes": tot_858, "total_bytes": tot_858,
            "speed_mbps": 2.5,
        })
        pct_cap = int(re.match(r"(\d+)%", pdlg.title()).group(1))
        assert pct_cap == 99, f"Pas plafonné à 99% pendant downloading: {pct_cap}%"
        assert pdlg._target_progress <= 0.99

        # Tick 5 : completed -> 100 %
        pdlg.update_state({
            "status": "completed", "mode": "hls", "title": "Firefly Wedding - Saison 1.mp4",
            "progress": 1.0, "downloaded_bytes": tot_858, "total_bytes": tot_858,
            "speed_mbps": 2.5, "saved_path": "",
        })
        assert int(re.match(r"(\d+)%", pdlg.title()).group(1)) == 100

        # Vérifier DownloadCard également (auto-reset + plafond 99 % + 100 % sur completed)
        card = app.DownloadCard(
            ui.downloads_scroll,
            download_id="repro-card",
            title="Firefly.mp4",
            total_bytes=0,
            mode="hls",
            on_cancel=lambda _i: None, on_dismiss=lambda _i: None,
            on_send_pc=lambda _p: None, on_send_phone=lambda _p: None,
        )
        card.update_state({"status": "downloading", "mode": "hls", "progress": 0.92, "downloaded_bytes": 1_800_000, "total_bytes": 2_000_000, "speed_mbps": 1.0})
        time.sleep(0.06)
        card.update_state({"status": "downloading", "mode": "hls", "progress": 0.1625, "downloaded_bytes": dl_139, "total_bytes": tot_858, "speed_mbps": 2.49})
        assert "16%" in card.lbl_meta.cget("text"), card.lbl_meta.cget("text")
        time.sleep(0.06)
        card.update_state({"status": "downloading", "mode": "hls", "progress": 1.0, "downloaded_bytes": tot_858, "total_bytes": tot_858, "speed_mbps": 2.49})
        assert card._target_progress <= 0.99 and card._max_percent == 99
        card.update_state({"status": "completed", "mode": "hls", "progress": 1.0, "downloaded_bytes": tot_858, "total_bytes": tot_858, "saved_path": ""})
        assert card._target_progress == 1.0

        pdlg.destroy()
        pdlg2.destroy()
        card.destroy()
        print("[PASS] 1/2 Repro exacte capture (0% -> 16% -> auto-reset -> 99% cap -> 100% completed) OK")
    finally:
        ui.shutdown()


def test_real_hls_end_to_end_percentage_trace() -> None:
    ffmpeg = vd.find_ffmpeg()
    assert ffmpeg, "ffmpeg requis"
    with tempfile.TemporaryDirectory(prefix="netdrop_v1101_") as tmp:
        work = Path(tmp)
        src = work / "src.mp4"
        subprocess.run(
            [
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=24",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=24",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
                "-b:v", "2200k", "-g", "25", "-keyint_min", "25", "-sc_threshold", "0",
                "-c:a", "aac", "-b:a", "128k",
                str(src),
            ],
            check=True,
            capture_output=True,
            timeout=120,
        )
        hls_dir = work / "hls"
        hls_dir.mkdir()
        subprocess.run(
            [
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(src), "-c", "copy", "-f", "hls", "-hls_time", "1",
                "-hls_playlist_type", "vod",
                "-hls_segment_filename", str(hls_dir / "seg_%03d.ts"),
                str(hls_dir / "index-v1-a1.m3u8"),
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            def log_message(self, format, *args):
                return
            def do_GET(self):
                rel = self.path.split("?", 1)[0].lstrip("/")
                fp = hls_dir / rel
                if not fp.is_file():
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                data = fp.read_bytes()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                pos = 0
                while pos < len(data):
                    chunk = data[pos:pos + 32 * 1024]
                    self.wfile.write(chunk)
                    self.wfile.flush()
                    pos += len(chunk)
                    if fp.suffix == ".ts":
                        time.sleep(0.08)

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        srv.daemon_threads = True
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            events: list[dict] = []
            dest = work / "out"
            dest.mkdir()
            mgr = vd.DownloadManager(on_event=events.append)
            m3u8_url = f"http://127.0.0.1:{port}/index-v1-a1.m3u8"
            did = mgr.start_download(
                url=m3u8_url,
                quality=vd.default_quality_options()[0],
                dest_dir=str(dest),
                title="Firefly Wedding - Episode 1",
                mode="hls",
            )
            deadline = time.monotonic() + 90.0
            while time.monotonic() < deadline:
                if any(e.get("download_id") == did and e.get("status") in ("completed", "error") for e in events):
                    break
                time.sleep(0.05)

            assert not any(e.get("status") == "error" for e in events), events[-1]
            done = [e for e in events if e.get("status") == "completed"]
            assert done, "Timeout HLS"

            ui = app.NetDropApp(start_minimized_cli=True)
            try:
                ui.update_idletasks()
                pdlg = ui._open_progress_dialog(did, m3u8_url, "Firefly Wedding - Episode 1.mp4")
                pct_trace: list[int] = []
                dl_pcts: list[int] = []
                for ev in events:
                    if ev.get("download_id") != did or ev.get("type") != "download_progress":
                        continue
                    if ev.get("status") == "downloading":
                        time.sleep(0.055)
                    pdlg.update_state(ev)
                    m = re.match(r"(\d+)%", pdlg.title())
                    if not m:
                        continue
                    pct = int(m.group(1))
                    st = ev.get("status")
                    if st in ("downloading", "merging", "converting"):
                        dl_pcts.append(pct)
                        assert pct <= 99, f"100% prématuré pendant {st} : {ev}"
                    if int(ev.get("total_bytes") or 0) > 0 and st == "downloading":
                        dl_txt = pdlg.lbl_downloaded.cget("text")
                        assert f"({pct}%)" in dl_txt, f"Désync titre {pct}% vs {dl_txt!r}"
                    if not pct_trace or pct_trace[-1] != pct:
                        pct_trace.append(pct)
                pdlg.destroy()
            finally:
                ui.shutdown()

            assert dl_pcts and max(dl_pcts) <= 99, f"Max % avant completed trop élevé: {dl_pcts}"
            assert pct_trace[-1] == 100
            assert len(pct_trace) >= 5, f"Progression trop brutale: {pct_trace}"
            assert any(5 <= p <= 45 for p in pct_trace), f"Pas de valeurs intermédiaires basses: {pct_trace}"
            assert any(50 <= p <= 99 for p in pct_trace), f"Pas de valeurs intermédiaires hautes: {pct_trace}"

            saved = Path(done[-1]["saved_path"])
            codecs = vd.probe_media_codecs(saved)
            assert codecs["has_video"] and codecs["video_codec"] == "h264"
            assert codecs["pix_fmt"] in ("yuv420p", "yuvj420p")
            assert codecs["has_audio"] and codecs["audio_codec"] == "aac"
            print(f"[PASS] 2/2 Trace HLS réelle (6 segs): {'% -> '.join(map(str, pct_trace))}% | ffprobe={codecs}")
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    test_screenshot_bug_repro_dialog_and_card()
    test_real_hls_end_to_end_percentage_trace()
    print("\nALL V1.10.1 HLS PERCENT FIX TESTS PASSED!")
