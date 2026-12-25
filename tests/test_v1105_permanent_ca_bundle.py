"""Tests obligatoires NetDrop v1.10.5 :
1. Certificat TLS permanent (%APPDATA%\\NetDrop\\certs\\cacert.pem), variables env
   (SSL_CERT_FILE, REQUESTS_CA_BUNDLE, CURL_CA_BUNDLE) et packaging PyInstaller (--collect-data certifi).
2. Suppression volontaire du REQUESTS_CA_BUNDLE temporaire (_MEIxxxxxx) sur le segment 10 (~83-95 %)
   d'un téléchargement HLS multi-connexions (12 segments) : détection automatique, restauration vers
   cacert.pem permanent + session.verify, relance uniquement du segment échoué et fin à 100 % (H.264/AAC).
3. Résilience totale si certifi.where() ET cacert.pem sur disque disparaissent (restauration depuis cache RAM
   et export PEM des certificats système).
"""

from __future__ import annotations

import http.server
import os
import re
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any
from unittest import mock

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import video_downloader as vd  # noqa: E402


class _ReusableTCPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def test_1_permanent_ca_and_packaging() -> None:
    print("[Test 1] Bundle CA permanent & packaging PyInstaller...")
    ca_path_str = vd.ensure_permanent_ca_bundle()
    assert ca_path_str, "ensure_permanent_ca_bundle() a renvoyé vide"
    ca_path = Path(ca_path_str)
    expected_path = vd.get_permanent_cacert_path()
    assert ca_path == expected_path, f"{ca_path} != {expected_path}"
    assert ca_path.is_file() and ca_path.stat().st_size > 10 * 1024, f"cacert.pem invalide: {ca_path}"
    txt = ca_path.read_text(encoding="utf-8", errors="replace")
    assert "-----BEGIN CERTIFICATE-----" in txt
    assert os.environ.get("SSL_CERT_FILE") == ca_path_str
    assert os.environ.get("REQUESTS_CA_BUNDLE") == ca_path_str
    assert os.environ.get("CURL_CA_BUNDLE") == ca_path_str
    if sys.platform == "win32":
        assert "appdata" in ca_path_str.lower() and "netdrop" in ca_path_str.lower() and "_mei" not in ca_path_str.lower()

    build_ps1 = (ROOT / "build_exe.ps1").read_text(encoding="utf-8")
    assert "--collect-data certifi" in build_ps1
    assert "--hidden-import certifi" in build_ps1
    mac_yml = (ROOT / ".github" / "workflows" / "build-macos.yml").read_text(encoding="utf-8")
    assert "--collect-data certifi" in mac_yml
    assert "--hidden-import certifi" in mac_yml
    reqs = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert "certifi" in reqs.lower()
    print(f"  OK -> {ca_path} ({ca_path.stat().st_size} o) + env vars + packaging OK")


def test_2_hls_recover_from_deleted_temp_requests_ca_bundle() -> None:
    print("[Test 2] Suppression volontaire de REQUESTS_CA_BUNDLE temporaire à ~85-95% + reprise HLS 100%...")
    ffmpeg = vd.find_ffmpeg()
    assert ffmpeg, "ffmpeg requis"
    perm_ca = str(vd.get_permanent_cacert_path())

    # 2a) Vérifie que requests lève bien l'erreur exacte quand REQUESTS_CA_BUNDLE est supprimé
    with tempfile.NamedTemporaryFile(suffix=".pem", delete=False) as tf:
        fake_ca = Path(tf.name)
        tf.write(b"temp")
    orig_env = {k: os.environ.get(k) for k in ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE")}
    try:
        os.environ["REQUESTS_CA_BUNDLE"] = str(fake_ca)
        fake_ca.unlink()
        try:
            requests.Session().get("https://127.0.0.1:1", timeout=1)
            raise AssertionError("requests aurait dû lever une erreur TLS CA bundle manquant")
        except OSError as exc:
            assert vd.is_tls_ca_bundle_error(exc), f"Erreur non détectée par is_tls_ca_bundle_error: {exc}"
    finally:
        if fake_ca.exists():
            fake_ca.unlink(missing_ok=True)
        for k, v in orig_env.items():
            if v is not None:
                os.environ[k] = v

    # 2b) Vrai téléchargement HLS 12 segments avec panne TLS injectée sur le segment 10 (une seule fois)
    with tempfile.TemporaryDirectory(prefix="netdrop_v1105_hls_") as tmp:
        work = Path(tmp)
        seg_ts = work / "sample.ts"
        subprocess.run(
            [
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=15:duration=0.6",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=0.6",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
                "-c:a", "aac", "-b:a", "96k",
                "-f", "mpegts", str(seg_ts),
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )
        seg_bytes = seg_ts.read_bytes()
        lines = ["#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-TARGETDURATION:2", "#EXT-X-MEDIA-SEQUENCE:0"]
        for i in range(12):
            lines.append("#EXTINF:0.600,")
            lines.append(f"seg_{i:03d}.ts")
        lines.append("#EXT-X-ENDLIST")
        playlist_txt = ("\n".join(lines) + "\n").encode("utf-8")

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

            # Pointer volontairement vers un faux _MEI supprimé au passage du segment 10
            mei_fake = str(Path(tempfile.gettempdir()) / "_MEI999999" / "certifi" / "cacert.pem")
            inject_state = {"fired": False, "attempts_by_seg": {}}
            inj_lock = threading.Lock()
            orig_get = requests.Session.get

            def _wrapped_get(self_sess, url, *args, **kwargs):
                m = re.search(r"seg_(\d+)\.ts", str(url))
                if m:
                    seg_num = int(m.group(1))
                    with inj_lock:
                        inject_state["attempts_by_seg"][seg_num] = inject_state["attempts_by_seg"].get(seg_num, 0) + 1
                        if seg_num == 10 and not inject_state["fired"]:
                            inject_state["fired"] = True
                            os.environ["REQUESTS_CA_BUNDLE"] = mei_fake
                            self_sess.verify = mei_fake
                            raise OSError(f"Could not find a suitable TLS CA certificate bundle, invalid path: {mei_fake}")
                return orig_get(self_sess, url, *args, **kwargs)

            done_ev: dict[str, Any] = {}
            ev_lock = threading.Lock()

            def _on_ev(ev: dict[str, Any]) -> None:
                if ev.get("status") in ("completed", "error", "cancelled"):
                    with ev_lock:
                        done_ev.update(ev)

            try:
                with mock.patch.object(requests.Session, "get", _wrapped_get):
                    mgr = vd.DownloadManager(on_event=_on_ev)
                    mgr.start_download(
                        url=hls_url,
                        quality={"id": "best", "label": "Direct", "format_spec": "best", "is_audio": False, "ext": "mp4"},
                        dest_dir=str(work),
                        title="hls_ca_recovery.mp4",
                        mode="hls",
                        custom_filename="hls_ca_recovery.mp4",
                    )
                    deadline = time.monotonic() + 60
                    while time.monotonic() < deadline:
                        with ev_lock:
                            if done_ev:
                                break
                        time.sleep(0.1)
                assert done_ev.get("status") == "completed", f"Téléchargement échoué : {done_ev}"
                assert inject_state["fired"] is True
                assert inject_state["attempts_by_seg"].get(10) == 2, f"Le segment 10 devait être relancé 1 fois : {inject_state}"
                for seg_i in range(12):
                    if seg_i != 10:
                        assert inject_state["attempts_by_seg"].get(seg_i) == 1, f"Segment {seg_i} relancé inutilement : {inject_state}"
                assert os.environ.get("REQUESTS_CA_BUNDLE") == perm_ca
                out_mp4 = Path(done_ev["saved_path"])
                assert out_mp4.is_file() and out_mp4.stat().st_size > 0
                info = vd.probe_media_codecs(out_mp4)
                assert info["video_codec"] == "h264" and info["pix_fmt"] == "yuv420p" and info["audio_codec"] == "aac", info
                # Vérifier qu'aucun dossier temporaire _MEI/temp n'est utilisé pour les segments
                assert str(work) in str(out_mp4)
                print(f"  OK -> segment 10 récupéré ({inject_state['attempts_by_seg'][10]} tentatives), autres segments=1, 100% H.264/AAC ({out_mp4.stat().st_size} o)")
            finally:
                srv.shutdown()


def test_3_recovery_when_mei_and_disk_cacert_both_missing() -> None:
    print("[Test 3] Résilience si certifi.where() (_MEI) ET cacert.pem sur disque sont supprimés...")
    perm_path = vd.get_permanent_cacert_path()
    backup_bytes = perm_path.read_bytes()
    orig_cache = vd._CACHED_CACERT_BYTES
    mei_missing = str(Path(tempfile.gettempdir()) / "_MEI000000_GONE" / "certifi" / "cacert.pem")
    try:
        # Cas A : cache RAM présent, disque + _MEI supprimés
        perm_path.unlink()
        assert not perm_path.exists()
        with mock.patch("certifi.where", return_value=mei_missing):
            restored = vd.ensure_permanent_ca_bundle(force_refresh=True)
        assert restored == str(perm_path) and perm_path.is_file() and perm_path.stat().st_size > 10 * 1024
        print("  OK Cas A -> recréé depuis cache RAM")

        # Cas B : cache RAM vide + disque supprimé + _MEI absent => export PEM système
        perm_path.unlink()
        vd._CACHED_CACERT_BYTES = None
        sys_pem = vd._export_system_ca_bundle_pem()
        assert len(sys_pem) > 1024 and b"-----BEGIN CERTIFICATE-----" in sys_pem
        with mock.patch("certifi.where", return_value=mei_missing):
            restored_sys = vd.ensure_permanent_ca_bundle(force_refresh=True)
        assert restored_sys == str(perm_path) and perm_path.is_file() and perm_path.stat().st_size > 1024
        print(f"  OK Cas B -> export certificats système ({perm_path.stat().st_size} o)")
    finally:
        vd._CACHED_CACERT_BYTES = orig_cache
        perm_path.parent.mkdir(parents=True, exist_ok=True)
        perm_path.write_bytes(backup_bytes)
        vd.ensure_permanent_ca_bundle(force_refresh=True)


def main() -> None:
    test_1_permanent_ca_and_packaging()
    test_2_hls_recover_from_deleted_temp_requests_ca_bundle()
    test_3_recovery_when_mei_and_disk_cacert_both_missing()
    print("\nALL V1.10.5 PERMANENT CA BUNDLE & TLS RECOVERY TESTS PASSED!")


if __name__ == "__main__":
    main()
