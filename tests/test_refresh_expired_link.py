"""Tests automatisés — Fonction « Rafraîchir le lien » (reprise sur lien expiré façon IDM).

Vérifie :
1. Sauvegarde complète du contexte dans `.ndpart.json` (`url`, `referer`, `filename`, `total_size`,
   `user_agent`, `cookies`).
2. Détection d'un lien expiré (`HTTP 403` et réponse `Content-Type: text/html` inattendue) lors
   d'une reprise à ~50 % -> statut `link_expired` + message `"Lien expiré — cliquez sur Rafraîchir le lien"`,
   sans supprimer `.ndpart` / `.ndpart.json`.
3. Garde-fou anti-corruption : `refresh_link` vers un fichier de taille différente renvoie
   `size_mismatch=True` et laisse `.ndpart` intact.
4. `refresh_link` vers un nouveau lien valide de même taille (+ nouveaux cookies/en-têtes) :
   reprend exactement depuis les octets déjà reçus (~50 % à 100 %), sans redémarrer à 0,
   avec SHA-256 final intact et nettoyage de `.ndpart` / `.ndpart.json`.
5. `force_restart_on_mismatch=True` permet de repartir proprement de 0 si l'utilisateur confirme.
"""

from __future__ import annotations

import hashlib
import http.server
import json
import os
import re
import socketserver
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import video_downloader as vd  # noqa: E402


class _ReusableTCPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def test_refresh_expired_link_full_flow() -> None:
    print("[Test 1] Reprise sur lien expiré (403, HTML, size_mismatch, refresh_link -> SHA-256 exact)...")
    payload = os.urandom(8 * 1024 * 1024)  # 8 MiB (8 connexions × 1 MiB -> pause propre à ~50 %)
    wrong_payload = os.urandom(2 * 1024 * 1024)  # 2 MiB (taille différente)
    sha_ok = hashlib.sha256(payload).hexdigest()
    sha_wrong = hashlib.sha256(wrong_payload).hexdigest()

    state: dict[str, Any] = {
        "v1_expired_403": False,
        "chunk_delay": 0.08,
        "v2_bytes_served": 0,
        "v2_cookies_seen": [],
        "v2_range_starts": [],
    }
    state_lock = threading.Lock()

    class _Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, _fmt: str, *_args: Any) -> None:
            return

        def _serve(self, data: bytes, filename: str, *, is_head: bool = False, is_v2: bool = False) -> None:
            total = len(data)
            rng = self.headers.get("Range")
            if is_v2:
                ck = str(self.headers.get("Cookie") or "")
                with state_lock:
                    state["v2_cookies_seen"].append(ck)
            if rng and rng.startswith("bytes="):
                m = re.match(r"bytes=(\d+)-(\d*)", rng)
                if m:
                    s = int(m.group(1))
                    e = int(m.group(2)) if m.group(2) else (total - 1)
                    e = min(e, total - 1)
                    sliced = data[s:e + 1]
                    if is_v2 and not is_head:
                        with state_lock:
                            state["v2_range_starts"].append(s)
                            state["v2_bytes_served"] += len(sliced)
                    self.send_response(206)
                    self.send_header("Content-Type", "application/x-rar-compressed")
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
                            if state["chunk_delay"] > 0:
                                time.sleep(state["chunk_delay"])
                    return
            self.send_response(200)
            self.send_header("Content-Type", "application/x-rar-compressed")
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(total))
            self.end_headers()
            if not is_head:
                self.wfile.write(data)

        def do_HEAD(self) -> None:  # noqa: N802
            p = self.path.split("?", 1)[0]
            if p == "/dl/v1/archive.part1.rar":
                if state["v1_expired_403"]:
                    self.send_response(403)
                    self.end_headers()
                    return
                self._serve(payload, "archive.part1.rar", is_head=True)
            elif p == "/dl/v2/archive.part1.rar":
                self._serve(payload, "archive.part1.rar", is_head=True, is_v2=True)
            elif p == "/dl/wrong/archive.part1.rar":
                self._serve(wrong_payload, "archive.part1.rar", is_head=True)
            elif p == "/dl/html/archive.part1.rar":
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", "18")
                self.end_headers()
            else:
                self.send_response(404)
                self.end_headers()

        def do_GET(self) -> None:  # noqa: N802
            p = self.path.split("?", 1)[0]
            if p == "/dl/v1/archive.part1.rar":
                if state["v1_expired_403"]:
                    self.send_response(403)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self._serve(payload, "archive.part1.rar")
            elif p == "/dl/v2/archive.part1.rar":
                self._serve(payload, "archive.part1.rar", is_v2=True)
            elif p == "/dl/wrong/archive.part1.rar":
                self._serve(wrong_payload, "archive.part1.rar")
            elif p == "/dl/html/archive.part1.rar":
                body = b"<html>expired</html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

    srv = _ReusableTCPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"

    try:
        with tempfile.TemporaryDirectory(prefix="nd_refresh_") as td:
            dest = Path(td)
            paused_ev = threading.Event()
            expired_ev = threading.Event()
            done_ev = threading.Event()
            last_events: list[dict[str, Any]] = []

            def _on_ev(e: dict[str, Any]) -> None:
                last_events.append(e)
                st = e.get("status")
                if st == "paused":
                    paused_ev.set()
                elif st == "link_expired":
                    expired_ev.set()
                elif e.get("type") == "download_completed":
                    done_ev.set()

            dm = vd.DownloadManager(on_event=_on_ev)
            v1_url = f"{base}/dl/v1/archive.part1.rar"
            v2_url = f"{base}/dl/v2/archive.part1.rar"
            wrong_url = f"{base}/dl/wrong/archive.part1.rar"
            html_url = f"{base}/dl/html/archive.part1.rar"
            ref_url = f"{base}/mediafire-page"

            # 1) Démarrer et mettre en pause vers ~50 %
            did = dm.start_download(
                url=v1_url,
                quality={"id": "direct", "label": "Fichier direct", "format_spec": "direct", "ext": "rar"},
                dest_dir=str(dest),
                title="archive.part1.rar",
                mode="direct",
                direct_info={
                    "ok": True,
                    "url": v1_url,
                    "filename": "archive.part1.rar",
                    "total_bytes": len(payload),
                    "supports_range": True,
                },
                http_headers={
                    "Referer": ref_url,
                    "User-Agent": "Mozilla/5.0 Chrome/134.0.0.0",
                    "Cookie": "mf_old=123",
                },
                page_url=ref_url,
            )
            time.sleep(0.18)
            dm.pause_download(did)
            assert paused_ev.wait(timeout=8.0), "Pause non atteinte"

            meta_path = dest / "archive.part1.rar.ndpart.json"
            ndpart_path = dest / "archive.part1.rar.ndpart"
            assert ndpart_path.is_file() and meta_path.is_file()
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            assert meta["url"] == v1_url
            assert meta["referer"] == ref_url
            assert meta["filename"] == "archive.part1.rar"
            assert int(meta["total_size"]) == len(payload)
            assert "Chrome/134" in meta["user_agent"]
            assert meta["cookies"] == "mf_old=123"
            already_done = sum(int(s.get("done") or 0) for s in meta["segments"])
            assert already_done > 0 and already_done < len(payload), f"Progression partielle attendue, reçu {already_done}"
            print(f"  OK Contexte .ndpart.json complet ({already_done}/{len(payload)} o sauvegardés)")

            # 2) Simuler expiration HTTP 403 lors de la reprise
            state["v1_expired_403"] = True
            state["chunk_delay"] = 0.0
            dm.resume_download(did)
            assert expired_ev.wait(timeout=10.0), f"Événement link_expired non reçu : {last_events[-5:]}"
            exp_ev = next(e for e in reversed(last_events) if e.get("status") == "link_expired")
            assert "Lien expiré — cliquez sur Rafraîchir le lien" in exp_ev["error"]
            assert ndpart_path.is_file() and meta_path.is_file(), ".ndpart ne doit PAS être supprimé sur 403"
            ctx = dm.get_download_context(did)
            assert ctx is not None and ctx["referer"] == ref_url and ctx["total_size"] == len(payload)
            print("  OK HTTP 403 détecté -> link_expired + .ndpart conservé")

            # 3) Garde-fou anti-corruption : taille différente -> size_mismatch=True
            res_mismatch = dm.refresh_link(did, wrong_url)
            assert res_mismatch.get("ok") is False and res_mismatch.get("size_mismatch") is True
            assert res_mismatch.get("expected_size") == len(payload)
            assert res_mismatch.get("new_size") == len(wrong_payload)
            assert ndpart_path.is_file() and meta_path.is_file()
            print("  OK Garde-fou anti-corruption size_mismatch=True")

            # 4) Refresh avec nouveau lien valide + nouveaux cookies -> reprend uniquement le reste !
            done_ev.clear()
            res_ok = dm.refresh_link(did, v2_url, http_headers={"Cookie": "mf_fresh=999"})
            assert res_ok.get("ok") is True and res_ok.get("resumed") is True
            assert done_ev.wait(timeout=15.0), "Reprise après refresh_link non terminée"
            out_file = dest / "archive.part1.rar"
            assert out_file.is_file()
            assert hashlib.sha256(out_file.read_bytes()).hexdigest() == sha_ok, "SHA-256 final invalide !"
            assert not ndpart_path.exists() and not meta_path.exists()
            expected_remaining = len(payload) - already_done
            assert state["v2_bytes_served"] == expected_remaining, (
                f"Devait ne télécharger que les {expected_remaining} o restants, reçu {state['v2_bytes_served']}"
            )
            assert any("mf_fresh=999" in c for c in state["v2_cookies_seen"])
            print(f"  OK Reprise exacte ({already_done} o conservés, {state['v2_bytes_served']} o téléchargés sur v2) + SHA-256 exact")

            # 5) Détection réponse text/html inattendue sur un fichier direct (.rar)
            expired_ev.clear()
            did_html = dm.start_download(
                url=html_url,
                quality={"id": "direct", "label": "Fichier direct", "format_spec": "direct", "ext": "rar"},
                dest_dir=str(dest),
                title="html_expired.part1.rar",
                mode="direct",
                direct_info={
                    "ok": True,
                    "url": html_url,
                    "filename": "html_expired.part1.rar",
                    "total_bytes": len(payload),
                    "supports_range": True,
                },
            )
            assert expired_ev.wait(timeout=8.0), "text/html inattendu n'a pas déclenché link_expired"
            dm.cancel_download(did_html)
            print("  OK Réponse text/html inattendue détectée comme link_expired")

            # 6) force_restart_on_mismatch=True redémarre proprement à 0
            done_ev.clear()
            did_r = dm.start_download(
                url=v1_url,
                quality={"id": "direct", "label": "Fichier direct", "format_spec": "direct", "ext": "rar"},
                dest_dir=str(dest),
                title="restart_test.part1.rar",
                mode="direct",
                direct_info={
                    "ok": True,
                    "url": v1_url,
                    "filename": "restart_test.part1.rar",
                    "total_bytes": len(payload),
                    "supports_range": True,
                },
            )
            time.sleep(0.3)
            res_force = dm.refresh_link(did_r, wrong_url, force_restart_on_mismatch=True)
            assert res_force.get("ok") is True and res_force.get("restarted") is True
            assert done_ev.wait(timeout=15.0)
            rf = dest / "restart_test.part1.rar"
            assert rf.is_file() and hashlib.sha256(rf.read_bytes()).hexdigest() == sha_wrong
            print("  OK force_restart_on_mismatch=True redémarre proprement")
    finally:
        srv.shutdown()
        srv.server_close()


if __name__ == "__main__":
    test_refresh_expired_link_full_flow()
    print("\nALL REFRESH EXPIRED LINK TESTS PASSED!")
