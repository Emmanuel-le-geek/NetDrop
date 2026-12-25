"""Tests obligatoires NetDrop v1.10.4 :
1. Aucune fausse liste de qualités pendant « Analyse du lien en cours… » (DownloadInfoDialog & onglet Télécharger),
   menu désactivé sur « Analyse des qualités... » puis réactivé en succès ou en erreur.
2. Flux HLS mono-piste 1080p (~882 Mo sur 22:55) : propose
   - 1080p MP4 (HLS — direct, ~882 Mo)  (sans '(estimée)')
   - 720p MP4 (réencodé H.264)          (avec '(estimée)')
   - 480p MP4 (réencodé H.264)          (avec '(estimée)')
   - Audio MP3 (320 kbps)
3. Téléchargement réel HLS 1080p (4 segments 1920x1080 H.264/AAC) en mode direct,
   réencodé 720p (scale=-2:720) et réencodé 480p (scale=-2:480), vérifié via probe_media_codecs().
"""

from __future__ import annotations

import http.server
import re
import socketserver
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
import download_dialogs as dd  # noqa: E402
import video_downloader as vd  # noqa: E402


class _ReusableTCPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def _make_media_playlist(seg_count: int, seg_dur: float) -> str:
    lines = [
        "#EXTM3U",
        "#EXT-X-VERSION:3",
        f"#EXT-X-TARGETDURATION:{max(1, int(round(seg_dur)) + 1)}",
        "#EXT-X-MEDIA-SEQUENCE:0",
    ]
    for i in range(seg_count):
        lines.append(f"#EXTINF:{seg_dur:.3f},")
        lines.append(f"seg_{i:03d}.ts")
    lines.append("#EXT-X-ENDLIST")
    return "\n".join(lines) + "\n"


def _make_1080p_ts(ffmpeg: str, out_path: Path, duration: float = 1.0) -> bytes:
    subprocess.run(
        [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", f"testsrc2=size=1920x1080:rate=25:duration={duration}",
            "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=44100:duration={duration}",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
            "-c:a", "aac", "-b:a", "128k",
            "-f", "mpegts", str(out_path),
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )
    return out_path.read_bytes()


def test_1_and_2_analyzing_state_and_single_1080p_menu() -> None:
    print("[Test 1 & 2] État d'analyse sans fausse liste + menu HLS mono-piste 1080p (~882 Mo)...")
    ffmpeg = vd.find_ffmpeg()
    assert ffmpeg, "ffmpeg requis"
    with tempfile.TemporaryDirectory(prefix="netdrop_v1104_ui_") as tmp:
        work = Path(tmp)
        raw_ts = _make_1080p_ts(ffmpeg, work / "seg_1080.ts", duration=1.0)
        # 275 segments de 5.0 s (= 22:55), ~3.207 MiB/seg => ~882 MiB
        reported_seg_size = int(round(882 * 1024 * 1024 / 275))
        media_txt = _make_media_playlist(275, 5.0).encode("utf-8")

        class _Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_HEAD(self) -> None:
                p = self.path.split("?", 1)[0]
                if p.endswith(".ts"):
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp2t")
                    self.send_header("Content-Length", str(reported_seg_size))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    return
                self.send_response(404)
                self.end_headers()

            def do_GET(self) -> None:
                p = self.path.split("?", 1)[0]
                if p.endswith("index-v1-a1.m3u8"):
                    self.send_response(200)
                    self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                    self.send_header("Content-Length", str(len(media_txt)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(media_txt)
                    return
                if p.endswith(".ts"):
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp2t")
                    self.send_header("Content-Length", str(len(raw_ts)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(raw_ts)
                    return
                self.send_response(404)
                self.end_headers()

        with _ReusableTCPServer(("127.0.0.1", 0), _Handler) as srv:
            port = srv.server_address[1]
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{port}"
            media_url = f"{base}/solo/sub/index-v1-a1.m3u8"

            # Analyse HLS mono-piste 1080p
            res_1080 = vd.analyze_url(media_url, title_hint="Episode 1 1080p")
            assert res_1080["ok"] and res_1080["mode"] == "hls", res_1080
            assert res_1080["duration_str"] == "22:55", res_1080["duration_str"]
            expected_labels = [
                "1080p MP4 (HLS — direct, ~882 Mo)",
                "720p MP4 (réencodé H.264)",
                "480p MP4 (réencodé H.264)",
                "Audio MP3 (320 kbps)",
            ]
            # Vérifie aussi via _build_hls_qualities directement pour un poids exact de 882 Mo
            exact_qs = vd._build_hls_qualities([], total_duration=1375.0, fallback_est_bytes=882 * 1024 * 1024, detected_height=1080)
            assert [q["label"] for q in exact_qs] == expected_labels, exact_qs
            assert exact_qs[0]["is_reencode"] is False
            assert exact_qs[1]["is_reencode"] is True and exact_qs[1]["reencode_height"] == 720
            assert exact_qs[2]["is_reencode"] is True and exact_qs[2]["reencode_height"] == 480
            assert exact_qs[3]["is_audio"] is True and exact_qs[3]["is_reencode"] is False

            # Vérifie qu'une source 720p ne propose pas 720p réencodé
            qs_720 = vd._build_hls_qualities([], total_duration=1375.0, fallback_est_bytes=500 * 1024 * 1024, detected_height=720)
            assert [q["label"] for q in qs_720] == [
                "720p MP4 (HLS — direct, ~500 Mo)",
                "480p MP4 (réencodé H.264)",
                "Audio MP3 (320 kbps)",
            ], qs_720

            # Vérifie qu'une source 480p ne propose pas 720p ni 480p réencodés
            qs_480 = vd._build_hls_qualities([], total_duration=1375.0, fallback_est_bytes=200 * 1024 * 1024, detected_height=480)
            assert [q["label"] for q in qs_480] == [
                "480p MP4 (HLS — direct, ~200 Mo)",
                "Audio MP3 (320 kbps)",
            ], qs_480

            # Test UI réel : DownloadInfoDialog avec analyzing=True
            ui = app.NetDropApp(start_minimized_cli=True)
            try:
                ui.update_idletasks()
                idlg = dd.DownloadInfoDialog(
                    master=ui,
                    url=media_url,
                    default_dir=str(work),
                    qualities=vd.default_quality_options(),
                    categories=dd.DEFAULT_CATEGORIES,
                    category_paths={},
                    initial_title="Episode 1",
                    analyzing=True,
                )
                # 1) Pendant l'analyse : aucune fausse liste (1080p/720p/480p)
                assert list(idlg.menu_quality.cget("values")) == [dd.ANALYZING_QUALITY_LABEL]
                assert idlg.menu_quality.cget("state") == "disabled"
                assert idlg.var_quality.get() == dd.ANALYZING_QUALITY_LABEL
                assert "Analyse" in idlg.lbl_analysis_status.cget("text")

                # 2) En cas d'erreur d'analyse : menu réactivé (jamais bloqué)
                idlg.apply_analysis({"ok": False, "error": "Erreur réseau simulée"})
                assert idlg.menu_quality.cget("state") == "normal"
                assert idlg.var_quality.get() != dd.ANALYZING_QUALITY_LABEL

                # 3) Retour en analyse puis résultat mono-piste 1080p exact
                idlg.set_analyzing(True)
                assert list(idlg.menu_quality.cget("values")) == [dd.ANALYZING_QUALITY_LABEL]
                assert idlg.menu_quality.cget("state") == "disabled"

                exact_res = dict(res_1080)
                exact_res["qualities"] = exact_qs
                exact_res["filesize"] = 882 * 1024 * 1024
                exact_res["filesize_is_estimate"] = True
                idlg.apply_analysis(exact_res)

                assert idlg.menu_quality.cget("state") == "normal"
                assert list(idlg.menu_quality.cget("values")) == expected_labels
                assert idlg.var_quality.get() == expected_labels[0]

                sz_1080 = idlg.lbl_filesize.cget("text")
                assert "882" in sz_1080 and "Mo" in sz_1080 and "estimée" not in sz_1080.lower(), sz_1080

                idlg._on_quality_changed("720p MP4 (réencodé H.264)")
                sz_720 = idlg.lbl_filesize.cget("text")
                assert "(estimée)" in sz_720 and "Mo" in sz_720, sz_720

                idlg._on_quality_changed("480p MP4 (réencodé H.264)")
                sz_480 = idlg.lbl_filesize.cget("text")
                assert "(estimée)" in sz_480 and "Mo" in sz_480, sz_480

                idlg._on_quality_changed("Audio MP3 (320 kbps)")
                sz_mp3 = idlg.lbl_filesize.cget("text")
                assert "estimée" not in sz_mp3.lower() and "Mo" in sz_mp3, sz_mp3

                idlg.destroy()

                # Vérifie aussi l'onglet principal Télécharger en état d'analyse / erreur / succès
                ui.entry_dl_url.delete(0, "end")
                ui.entry_dl_url.insert(0, media_url)
                ui._dl_analyzing = True
                ui.menu_dl_quality.configure(values=[dd.ANALYZING_QUALITY_LABEL], state="disabled")
                ui.var_dl_quality.set(dd.ANALYZING_QUALITY_LABEL)
                ui._handle_url_analysis_result({"ok": False, "error": "oops"})
                assert ui.menu_dl_quality.cget("state") == "normal"
                assert ui.var_dl_quality.get() != dd.ANALYZING_QUALITY_LABEL
            finally:
                ui.shutdown()

            print(f"  OK -> 1080p='{sz_1080}', 720p='{sz_720.replace(chr(10), ' ')}', 480p='{sz_480.replace(chr(10), ' ')}', mp3='{sz_mp3}'")
            srv.shutdown()


def test_3_real_hls_reencode_720p_and_480p() -> None:
    print("[Test 3] Téléchargement HLS 1080p réel + direct / réencodage 720p / réencodage 480p...")
    ffmpeg = vd.find_ffmpeg()
    assert ffmpeg, "ffmpeg requis"
    with tempfile.TemporaryDirectory(prefix="netdrop_v1104_enc_") as tmp:
        work = Path(tmp)
        seg_bytes = _make_1080p_ts(ffmpeg, work / "src_1080.ts", duration=1.0)
        playlist_txt = _make_media_playlist(4, 1.0).encode("utf-8")

        class _Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_GET(self) -> None:
                p = self.path.split("?", 1)[0]
                if p.endswith(".m3u8"):
                    self.send_response(200)
                    self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                    self.send_header("Content-Length", str(len(playlist_txt)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(playlist_txt)
                    return
                if re.search(r"seg_\d+\.ts$", p):
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp2t")
                    self.send_header("Content-Length", str(len(seg_bytes)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(seg_bytes)
                    return
                self.send_response(404)
                self.end_headers()

        with _ReusableTCPServer(("127.0.0.1", 0), _Handler) as srv:
            port = srv.server_address[1]
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            hls_url = f"http://127.0.0.1:{port}/index-v1-a1.m3u8"

            events: list[dict[str, Any]] = []
            done_events: dict[str, dict[str, Any]] = {}
            ev_lock = threading.Lock()

            def _on_ev(ev: dict[str, Any]) -> None:
                with ev_lock:
                    events.append(ev)
                    if ev.get("status") in ("completed", "error", "cancelled"):
                        done_events[str(ev.get("download_id"))] = ev

            try:
                mgr = vd.DownloadManager(on_event=_on_ev)
                qs = vd._build_hls_qualities([], total_duration=4.0, fallback_est_bytes=len(seg_bytes) * 4, detected_height=1080)
                q_by_id = {q["id"]: q for q in qs}

                def _run_one(qid: str, fname: str) -> tuple[Path, dict[str, Any]]:
                    did = mgr.start_download(
                        url=hls_url,
                        quality=q_by_id[qid],
                        dest_dir=str(work),
                        title=fname,
                        mode="hls",
                        custom_filename=fname,
                    )
                    deadline = time.monotonic() + 90
                    while time.monotonic() < deadline:
                        with ev_lock:
                            ev = done_events.get(did)
                        if ev is not None:
                            assert ev["status"] == "completed", f"Échec {qid}: {ev}"
                            p = Path(ev["saved_path"])
                            assert p.is_file() and p.stat().st_size > 0, p
                            info = vd.probe_media_codecs(p)
                            return p, info
                        time.sleep(0.1)
                    raise AssertionError(f"Timeout téléchargement {qid}")

                p1080, i1080 = _run_one("1080p", "clip_1080_direct.mp4")
                assert i1080["video_codec"] == "h264" and i1080["pix_fmt"] == "yuv420p" and i1080["audio_codec"] == "aac", i1080
                assert i1080["height"] == 1080 and i1080["width"] == 1920, i1080
                print(f"  OK direct 1080p -> {p1080.name} ({i1080['width']}x{i1080['height']}, {i1080['video_codec']}/{i1080['audio_codec']})")

                p720, i720 = _run_one("720p_reencode", "clip_720_reenc.mp4")
                assert i720["video_codec"] == "h264" and i720["pix_fmt"] == "yuv420p" and i720["audio_codec"] == "aac", i720
                assert i720["height"] == 720 and i720["width"] == 1280, i720
                print(f"  OK réencodé 720p -> {p720.name} ({i720['width']}x{i720['height']}, {i720['video_codec']}/{i720['audio_codec']})")

                p480, i480 = _run_one("480p_reencode", "clip_480_reenc.mp4")
                assert i480["video_codec"] == "h264" and i480["pix_fmt"] == "yuv420p" and i480["audio_codec"] == "aac", i480
                assert i480["height"] == 480 and abs(i480["width"] - 854) <= 2, i480
                print(f"  OK réencodé 480p -> {p480.name} ({i480['width']}x{i480['height']}, {i480['video_codec']}/{i480['audio_codec']})")

                assert any(e.get("status") == "converting" for e in events), "Statut 'converting' attendu pendant le réencodage"
            finally:
                srv.shutdown()


def main() -> None:
    test_1_and_2_analyzing_state_and_single_1080p_menu()
    test_3_real_hls_reencode_720p_and_480p()
    print("\nALL V1.10.4 HLS QUALITY MENU & REENCODE TESTS PASSED!")


if __name__ == "__main__":
    main()
