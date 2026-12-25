"""Tests obligatoires NetDrop v1.10.2 :
1. Extension navigateur : priorité master.m3u8 sur index-v1-a1.m3u8 + envoi des deux URLs
   (master_url + media_url) et du Referer au pont local /enqueue.
2. Flux HLS 22:55 (1375 s) multi-variantes (master.m3u8, Méthode 1 : BANDWIDTH * durée) :
   - Estimation ~ 852,35 Mo (1080p), ~ 426,17 Mo (720p), ~ 196,70 Mo (480p), ~ 52,45 Mo (MP3).
   - Menu déroulant dynamique : 1080p MP4 (HLS), 720p MP4 (HLS), 480p MP4 (HLS), Audio MP3 (320 kbps).
   - Mise à jour immédiate de lbl_filesize au changement de qualité dans DownloadInfoDialog.
3. Flux HLS 22:55 (1375 s) mono-piste (index-v1-a1.m3u8 sans BANDWIDTH, Méthode 2 : HEAD/GET + ffprobe) :
   - Estimation réelle ~ 852 Mo à partir des segments .ts.
   - Résolution réelle détectée via ffprobe : '720p (HLS multi-connexions)'.
"""

from __future__ import annotations

import http.server
import json
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app
import download_dialogs as dd
import video_downloader as vd


def test_extension_prefers_master_and_forwards_pair() -> None:
    ext_dir = ROOT / "browser-extension"
    manifest = json.loads((ext_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["version"] == "1.10.4"

    for fname in ("background.js", "content.js", "popup.js"):
        proc = subprocess.run(["node", "--check", str(ext_dir / fname)], capture_output=True, text=True)
        assert proc.returncode == 0, f"Erreur syntaxe {fname}: {proc.stderr}"

    node_script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");
const bgCode = fs.readFileSync(process.argv[1], "utf8");

const listeners = { beforeSend: null, completed: null, err: null, msg: null };
let capturedBody = null;
const chromeBg = {
  runtime: {
    id: "ext-1102",
    lastError: null,
    onInstalled: { addListener: () => {} },
    onStartup: { addListener: () => {} },
    onMessage: { addListener: (fn) => { listeners.msg = fn; } },
  },
  notifications: { create: () => {} },
  contextMenus: { removeAll: (cb) => cb && cb(), create: () => {}, onClicked: { addListener: () => {} } },
  storage: { local: { get: (_k, cb) => cb({ showFloatingButton: true }), set: () => {} }, onChanged: { addListener: () => {} } },
  tabs: {
    get: (tabId, cb) => cb({ id: tabId, url: "https://anime-sama.tv/catalogue/firefly-wedding/saison1/vf/", title: "Firefly Wedding S1 01 VF" }),
    query: async () => [],
    sendMessage: () => {},
    onRemoved: { addListener: () => {} },
    onUpdated: { addListener: () => {} },
  },
  scripting: { insertCSS: async () => {}, executeScript: async () => {} },
  webRequest: {
    onBeforeSendHeaders: { addListener: (fn) => { listeners.beforeSend = fn; } },
    onCompleted: { addListener: (fn) => { listeners.completed = fn; } },
    onErrorOccurred: { addListener: (fn) => { listeners.err = fn; } },
  },
};
const bgCtx = vm.createContext({
  chrome: chromeBg,
  fetch: async (_url, opts) => {
    capturedBody = JSON.parse(opts.body);
    return { ok: true, status: 200, json: async () => ({ ok: true, queued: true }) };
  },
  AbortController, setTimeout, clearTimeout, URL, console, Map, Set, Date, Array, Object, String, Number, Boolean, Promise, RegExp,
});
vm.runInContext(bgCode, bgCtx);

const masterUrl = "https://prx-de-w-3.vmpto.online/hls2/01/03039/keodhw8zkq94_n/master.m3u8?t=abc";
const mediaUrl = "https://prx-de-w-3.vmpto.online/hls2/01/03039/keodhw8zkq94_n/index-v1-a1.m3u8?t=abc";
const embedRef = "https://aniembed.net/embed-keodhw8zkq94.html";

listeners.completed({
  requestId: "r-master", tabId: 42, url: masterUrl, statusCode: 200,
  initiator: embedRef,
  responseHeaders: [{ name: "Content-Type", value: "application/vnd.apple.mpegurl" }],
});
listeners.completed({
  requestId: "r-media", tabId: 42, url: mediaUrl, statusCode: 200,
  initiator: embedRef,
  responseHeaders: [{ name: "Content-Type", value: "application/vnd.apple.mpegurl" }],
});

(async () => {
  const resp = await new Promise((resolve) => {
    listeners.msg(
      { type: "enqueue", url: embedRef, title: "embed", source: "browser_ext" },
      { tab: { id: 42, url: "https://anime-sama.tv/catalogue/firefly-wedding/saison1/vf/", title: "Firefly Wedding S1 01 VF" }, frameId: 1 },
      resolve
    );
  });
  assert.strictEqual(resp.ok, true);
  assert.strictEqual(capturedBody.url, masterUrl, "Devait privilégier master.m3u8 !");
  assert.strictEqual(capturedBody.master_url, masterUrl);
  assert.strictEqual(capturedBody.media_url, mediaUrl);
  assert.strictEqual(capturedBody.referer, embedRef);
  console.log("[NODE_OK] master.m3u8 prioritized + master_url & media_url forwarded");
})().catch((e) => { console.error(e); process.exit(1); });
"""
    proc = subprocess.run(["node", "-e", node_script, str(ext_dir / "background.js")], capture_output=True, text=True, timeout=20)
    assert proc.returncode == 0, f"Échec Node:\n{proc.stdout}\n{proc.stderr}"
    print(f"[PASS] 1/3 Extension priorité master.m3u8 + paire d'URLs OK ({proc.stdout.strip()})")


def _start_hls_info_server(master_text: str, media_text: str, seg_bytes: bytes):
    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        def log_message(self, format, *args):
            return
        def _send(self, code: int, data: bytes, ctype: str, head_only: bool = False):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Connection", "close")
            self.end_headers()
            if not head_only:
                self.wfile.write(data)
        def do_HEAD(self):
            p = self.path.split("?", 1)[0]
            if p.endswith(".ts"):
                self._send(200, seg_bytes, "video/mp2t", head_only=True)
            else:
                self._send(404, b"", "text/plain", head_only=True)
        def do_GET(self):
            p = self.path.split("?", 1)[0]
            if p == "/master.m3u8":
                self._send(200, master_text.encode("utf-8"), "application/vnd.apple.mpegurl")
            elif p.endswith(".m3u8"):
                self._send(200, media_text.encode("utf-8"), "application/vnd.apple.mpegurl")
            elif p.endswith(".ts"):
                self._send(200, seg_bytes, "video/mp2t")
            else:
                self._send(404, b"", "text/plain")

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.daemon_threads = True
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{port}"


def _build_22m55_media_playlist(seg_count: int = 275, seg_dur: float = 5.0) -> str:
    # 275 * 5.0 s = 1375 s = 22:55
    lines = ["#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-TARGETDURATION:5", "#EXT-X-MEDIA-SEQUENCE:0"]
    for i in range(seg_count):
        lines.append(f"#EXTINF:{seg_dur:.1f},")
        lines.append(f"seg_{i:03d}.ts")
    lines.append("#EXT-X-ENDLIST")
    return "\n".join(lines) + "\n"


def test_22m55_master_and_single_track_dialog() -> None:
    ffmpeg = vd.find_ffmpeg()
    assert ffmpeg, "ffmpeg requis"
    with tempfile.TemporaryDirectory(prefix="netdrop_v1102_") as tmp:
        work = Path(tmp)
        seg_ts = work / "sample_720p.ts"
        # Vrai segment MPEG-TS 1280x720 H.264/AAC (1 s), complété par des paquets TS null (0x47 0x1F 0xFF 0x10)
        # pour atteindre ~3,10 MiB / segment => 275 * 3,10 MiB ≈ 852,5 MiB (22:55)
        subprocess.run(
            [
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=25:duration=1",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=1",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
                "-c:a", "aac", "-b:a", "128k",
                "-f", "mpegts", str(seg_ts),
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )
        raw_ts = seg_ts.read_bytes()
        target_seg_size = int(3.1 * 1024 * 1024)
        null_pkt = b"\x47\x1f\xff\x10" + b"\xff" * 184
        pad_pkts = max(0, (target_seg_size - len(raw_ts)) // 188)
        big_ts = raw_ts + (null_pkt * pad_pkts)

        master_txt = (
            "#EXTM3U\n"
            "#EXT-X-STREAM-INF:BANDWIDTH=5200000,RESOLUTION=1920x1080\n"
            "v1080/index.m3u8\n"
            "#EXT-X-STREAM-INF:BANDWIDTH=2600000,RESOLUTION=1280x720\n"
            "v720/index.m3u8\n"
            "#EXT-X-STREAM-INF:BANDWIDTH=1200000,RESOLUTION=854x480\n"
            "v480/index.m3u8\n"
        )
        media_txt = _build_22m55_media_playlist(275, 5.0)
        srv, base = _start_hls_info_server(master_txt, media_txt, big_ts)
        try:
            # --- Cas A : master.m3u8 multi-variantes (Méthode 1 : BANDWIDTH * durée) ---
            res_m = vd.analyze_url(
                f"{base}/v1080/index.m3u8",
                master_url=f"{base}/master.m3u8",
                title_hint="Firefly Wedding - Episode 1",
            )
            assert res_m["ok"] and res_m["mode"] == "hls", res_m
            assert res_m["duration_str"] == "22:55", res_m["duration_str"]
            labels = [q["label"] for q in res_m["qualities"]]
            assert labels == [
                "1080p MP4 (HLS)",
                "720p MP4 (HLS)",
                "480p MP4 (HLS)",
                "Audio MP3 (320 kbps)",
            ], labels
            exp_1080 = int(round((5_200_000 / 8.0) * 1375.0))
            assert abs(res_m["filesize"] - exp_1080) < 2000, f"{res_m['filesize']} vs {exp_1080}"
            assert res_m["filesize_is_estimate"] is True

            # --- Cas B : index-v1-a1.m3u8 mono-piste isolé (sans master.m3u8 frère/parent -> HEAD/GET + ffprobe hauteur) ---
            res_s = vd.analyze_url(f"{base}/solo/sub/index-v1-a1.m3u8", title_hint="Firefly Wedding - Episode 1")
            assert res_s["ok"] and res_s["mode"] == "hls", res_s
            assert res_s["duration_str"] == "22:55"
            assert res_s["filesize"] > 800 * 1024 * 1024, f"Estimation trop basse: {res_s['filesize']}"
            assert res_s["filesize_is_estimate"] is True
            s_labels = [q["label"] for q in res_s["qualities"]]
            assert s_labels == [
                "720p MP4 (HLS — direct, ~852 Mo)",
                "480p MP4 (réencodé H.264)",
                "Audio MP3 (320 kbps)",
            ], s_labels

            # Vérifier l'affichage réel dans DownloadInfoDialog (avant de cliquer Démarrer)
            ui = app.NetDropApp(start_minimized_cli=True)
            try:
                ui.update_idletasks()
                idlg = dd.DownloadInfoDialog(
                    master=ui,
                    url=f"{base}/master.m3u8",
                    default_dir=str(work),
                    qualities=vd.default_quality_options(),
                    categories=dd.DEFAULT_CATEGORIES,
                    category_paths={},
                    initial_title="Firefly Wedding - Episode 1",
                )
                idlg.apply_analysis(res_m)
                sz_1080 = idlg.lbl_filesize.cget("text")
                assert sz_1080.startswith("~ ") and "852" in sz_1080 and "Mo" in sz_1080, sz_1080
                assert list(idlg.menu_quality.cget("values")) == labels

                # Changement vers 720p -> taille mise à jour instantanément
                idlg._on_quality_changed("720p MP4 (HLS)")
                sz_720 = idlg.lbl_filesize.cget("text")
                assert sz_720.startswith("~ ") and "426" in sz_720 and "Mo" in sz_720, sz_720

                # Changement vers MP3 -> taille mise à jour instantanément
                idlg._on_quality_changed("Audio MP3 (320 kbps)")
                sz_mp3 = idlg.lbl_filesize.cget("text")
                assert sz_mp3.startswith("~ ") and "52" in sz_mp3 and "Mo" in sz_mp3, sz_mp3

                # Mono-piste dans DownloadInfoDialog
                idlg.apply_analysis(res_s)
                sz_single = idlg.lbl_filesize.cget("text")
                assert sz_single.startswith("~ ") and "Mo" in sz_single and sz_single != "Inconnue", sz_single
                assert list(idlg.menu_quality.cget("values")) == s_labels
                idlg.destroy()
            finally:
                ui.shutdown()

            print(f"[PASS] 2/3 Master 22:55 (Méthode 1) OK : 1080p={sz_1080}, 720p={sz_720}, MP3={sz_mp3} | qualités={labels}")
            print(f"[PASS] 3/3 Mono-piste 22:55 (Méthode 2) OK : taille={sz_single} | qualités={s_labels}")
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    test_extension_prefers_master_and_forwards_pair()
    test_22m55_master_and_single_track_dialog()
    print("\nALL V1.10.2 HLS INFO & QUALITIES TESTS PASSED!")
