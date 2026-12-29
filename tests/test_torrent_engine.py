"""Tests du moteur BitTorrent / magnet:? natif et de son interception WebView2."""
from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import torrent_engine as te


def _make_valid_torrent_bytes(name: str = "sample_netdrop.bin", size: int = 32768) -> bytes:
    """Crée un vrai fichier .torrent bencoded valide (compatible libtorrent)."""
    import libtorrent as lt  # type: ignore

    piece_len = 16384
    data = b"ND" * (size // 2)
    pieces = b"".join(
        hashlib.sha1(data[i : i + piece_len]).digest()
        for i in range(0, len(data), piece_len)
    )
    meta = {
        b"announce": b"http://127.0.0.1:6969/announce",
        b"info": {
            b"name": name.encode("utf-8"),
            b"piece length": piece_len,
            b"pieces": pieces,
            b"length": len(data),
        },
    }
    return bytes(lt.bencode(meta))


def test_1_helpers_and_parsing() -> None:
    print("[Test 1] Helpers magnet: / .torrent & parsing bencode/libtorrent...")
    mag = "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=Ubuntu+24.04+ISO&tr=udp%3A%2F%2Ftracker.opentrackr.org%3A1337%2Fannounce"
    assert te.is_magnet_url(mag)
    assert not te.is_magnet_url("https://example.com/file.mp4")
    meta_m = te.parse_magnet_metadata(mag)
    assert meta_m["ok"] is True
    assert meta_m["name"] == "Ubuntu 24.04 ISO"
    assert meta_m["info_hash"] == "0123456789abcdef0123456789abcdef01234567"
    assert len(meta_m["trackers"]) == 1

    assert te.is_torrent_url("https://filecr.com/dl/app.torrent?tok=1")
    assert te.is_torrent_url("https://filecr.com/dl?id=42", content_type="application/x-bittorrent")
    assert te.is_torrent_url("https://filecr.com/dl?id=42", content_disposition='attachment; filename="App.torrent"')
    assert not te.is_torrent_url("https://example.com/video.mp4", content_type="video/mp4")

    raw_tor = _make_valid_torrent_bytes("TestRelease.iso", 32768)
    parsed = te.parse_torrent_file(raw_tor)
    assert parsed["ok"] is True
    assert parsed["name"] == "TestRelease.iso"
    assert parsed["total_size"] == 32768
    assert parsed["num_files"] == 1
    assert parsed["is_multifile"] is False
    assert len(parsed["info_hash"]) >= 40
    print("  OK")


def test_2_engine_lifecycle_pause_resume_cancel() -> None:
    print("[Test 2] TorrentEngine : session DHT/PEX/LSD/UPnP/uTP, add/pause/resume/cancel & arrêt propre...")
    assert te.is_torrent_engine_available(), "libtorrent doit être installé"
    events: list[dict[str, object]] = []
    with tempfile.TemporaryDirectory() as tmp_res, tempfile.TemporaryDirectory() as tmp_dest:
        eng = te.TorrentEngine(
            on_event=events.append,
            resume_dir=Path(tmp_res),
            default_dest_dir=Path(tmp_dest),
            stop_seeding_on_complete=True,
        )
        try:
            summary = eng.get_settings_summary()
            assert summary["available"] is True
            assert summary["stop_seeding_on_complete"] is True
            assert summary["max_connections_per_torrent"] == 300
            assert summary["connections_limit"] == 500
            assert summary["connection_speed"] == 80
            assert summary["public_trackers_count"] >= 15
            assert "router.bittorrent.com:6881" in summary["bootstrap_nodes"]

            raw_tor = _make_valid_torrent_bytes("NetDropSample.iso", 32768)
            tor_path = Path(tmp_res) / "NetDropSample.torrent"
            tor_path.write_bytes(raw_tor)
            did = eng.start_torrent_file(tor_path, dest_dir=tmp_dest, paused=True)
            assert eng.has_download(did)
            assert (Path(tmp_res) / "torrents_state.json").is_file()

            assert eng.resume(did) is True
            time.sleep(0.2)
            assert eng.pause(did) is True
            time.sleep(0.2)
            assert eng.cancel(did, delete_files=False) is True
            assert not eng.has_download(did)
        finally:
            eng.shutdown()
        assert any(e.get("status") == "cancelled" for e in events)
        assert all(e.get("mode") == "torrent" for e in events)
    print("  OK")


def test_3_webview2_magnet_and_torrent_interception() -> None:
    print("[Test 3] Interception magnet:? et .torrent dans browser_view.py (zéro ConnectionAborted)...")
    bv_src = (ROOT / "browser_view.py").read_text(encoding="utf-8")
    # magnet: intercepté AVANT should_block_popup et AVANT is_blocked_external_scheme
    pos_nw_mag = bv_src.find("if is_magnet_url(target_uri):")
    pos_nw_blk = bv_src.find("if adblocker.should_block_popup(target_uri, page_url):")
    assert 0 < pos_nw_mag < pos_nw_blk, "magnet: doit être intercepté avant should_block_popup"

    pos_ns_mag = bv_src.find("if is_magnet_url(u):")
    pos_ns_blk = bv_src.find("if AdBlocker.is_blocked_external_scheme(u):")
    assert 0 < pos_ns_mag < pos_ns_blk, "magnet: doit être intercepté avant is_blocked_external_scheme"

    assert 'nav_args.Cancel = True' in bv_src[pos_ns_mag : pos_ns_mag + 120]
    assert 'is_torrent_url(dl_url, mime, cd)' in bv_src
    assert '"torrent_file_path"' in bv_src
    assert '"is_torrent": True' in bv_src
    assert '"is_magnet": True' in bv_src

    import browser_view as bv
    mag = "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=NetDrop+Test"
    assert bv.normalize_browser_input(mag) == mag, "normalize_browser_input ne doit pas envoyer magnet:? sur Google Search"
    print("  OK")


def test_4_ui_wiring_and_no_internal_leaks() -> None:
    print("[Test 4] Câblage UI (Ouvrir .torrent, DND, sources/pairs, arrêt partage, zéro libtorrent visible)...")
    app_src = (ROOT / "app.py").read_text(encoding="utf-8")
    assert 'text="Ouvrir .torrent"' in app_src
    assert "self._on_dl_drop_torrent" in app_src
    assert "self.torrent_engine.start_magnet(" in app_src
    assert "self.torrent_engine.start_torrent_file(" in app_src
    assert "self.torrent_engine.pause(" in app_src
    assert "self.torrent_engine.resume(" in app_src
    assert "self.torrent_engine.cancel(" in app_src
    assert "self.torrent_engine.shutdown()" in app_src
    assert "Arrêter le partage BitTorrent une fois terminé" in app_src
    assert "sources • {peers} pairs" in app_src
    assert "btn_pause" in app_src
    # Vérifier qu'aucun nom technique interne brut n'apparaît dans les libellés utilisateur UI
    assert '"libtorrent' not in app_src.lower()
    assert "libtorrent" not in (ROOT / "app.py").read_text(encoding="utf-8").lower()

    spec_src = (ROOT / "NetDrop.spec").read_text(encoding="utf-8")
    assert "'torrent_engine'" in spec_src
    assert "'libtorrent'" in spec_src
    assert "collect_all('libtorrent')" in spec_src
    print("  OK")


def test_5_high_perf_tuning_and_public_trackers() -> None:
    print("[Test 5] Trackers publics (15+), announce_to_all_tiers, tuning haute latence & pare-feu...")
    import libtorrent as lt  # type: ignore

    assert 15 <= len(te.PUBLIC_TRACKERS) <= 25
    assert any(t.startswith("udp://") for t in te.PUBLIC_TRACKERS)
    assert any(t.startswith(("http://", "https://")) for t in te.PUBLIC_TRACKERS)

    events: list[dict[str, object]] = []
    with tempfile.TemporaryDirectory() as tmp_res, tempfile.TemporaryDirectory() as tmp_dest:
        eng = te.TorrentEngine(
            on_event=events.append,
            resume_dir=Path(tmp_res),
            default_dest_dir=Path(tmp_dest),
            stop_seeding_on_complete=True,
        )
        try:
            gs = eng.get_live_session_settings()
            assert gs["announce_to_all_trackers"] is True
            assert gs["announce_to_all_tiers"] is True
            assert gs["enable_dht"] is True
            assert gs["enable_lsd"] is True
            assert gs["enable_upnp"] is True
            assert gs["enable_natpmp"] is True
            assert gs["connections_limit"] == 500
            assert gs["connection_speed"] == 80
            assert gs["max_out_request_queue"] == 1500
            assert gs["max_allowed_in_request_queue"] == 2000
            assert gs["mixed_mode_algorithm"] == 0
            assert gs["recv_socket_buffer_size"] == 2 * 1024 * 1024
            assert gs["send_buffer_watermark"] == 2 * 1024 * 1024
            assert gs["allow_multiple_connections_per_ip"] is True
            assert gs["rate_limit_ip_overhead"] is False
            assert gs["upload_rate_limit"] == 300 * 1024
            assert gs["download_rate_limit"] == 0
            assert gs["enable_outgoing_utp"] is False
            assert gs["enable_incoming_utp"] is True
            assert gs["unchoke_slots_limit"] == 15
            assert gs["active_downloads"] == 5
            assert gs["peer_connect_timeout"] == 7
            assert gs["request_timeout"] == 10
            assert gs["ignore_limits_on_local_network"] is True
            assert gs["in_enc_policy"] == lt.enc_policy.enabled
            assert gs["out_enc_policy"] == lt.enc_policy.enabled
            if "cache_size" in lt.default_settings():
                assert gs["cache_size"] == 4096

            # 1) .torrent public -> trackers publics ajoutés en plus du tracker d'origine
            raw_tor = _make_valid_torrent_bytes("PublicRepack.bin", 32768)
            tor_path = Path(tmp_res) / "PublicRepack.torrent"
            tor_path.write_bytes(raw_tor)
            did_pub = eng.start_torrent_file(tor_path, dest_dir=tmp_dest, paused=True)
            h_pub = eng._items[did_pub]["handle"]
            urls_pub = [t["url"] for t in h_pub.trackers()]
            assert "http://127.0.0.1:6969/announce" in urls_pub
            for tr in te.PUBLIC_TRACKERS:
                assert tr in urls_pub, f"Tracker public manquant dans .torrent: {tr}"
            assert len(urls_pub) == len(set(urls_pub)), "Doublons de trackers détectés"
            eng.cancel(did_pub)

            # 2) magnet:? -> trackers publics + WebSeed (ws=) ajoutés
            mag = (
                "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=FastRepack"
                "&tr=http%3A%2F%2F127.0.0.1%3A7070%2Fannounce"
                "&ws=https%3A%2F%2Fexample.com%2Ffastrepack.bin"
            )
            did_mag = eng.start_magnet(mag, dest_dir=tmp_dest, paused=True)
            h_mag = eng._items[did_mag]["handle"]
            urls_mag = [t["url"] for t in h_mag.trackers()]
            assert "http://127.0.0.1:7070/announce" in urls_mag
            for tr in te.PUBLIC_TRACKERS:
                assert tr in urls_mag, f"Tracker public manquant dans magnet: {tr}"
            assert "https://example.com/fastrepack.bin" in h_mag.url_seeds()
            assert eng.set_download_limit(did_mag, 2 * 1024 * 1024) is True
            assert h_mag.download_limit() == 2 * 1024 * 1024
            assert eng.set_upload_limit(did_mag, 250 * 1024) is True
            assert h_mag.upload_limit() == 250 * 1024
            assert eng.set_download_limit(did_mag, 0) is True
            assert h_mag.download_limit() == 0
            assert eng.set_torrent_stop_seeding(did_mag, False) is True
            eng.cancel(did_mag)

            # 3) .torrent privé -> aucun tracker public injecté
            piece_len = 16384
            data = b"PX" * 16384
            pieces = b"".join(hashlib.sha1(data[i : i + piece_len]).digest() for i in range(0, len(data), piece_len))
            priv_meta = {
                b"announce": b"http://127.0.0.1:6969/announce",
                b"info": {
                    b"name": b"PrivateSample.bin",
                    b"piece length": piece_len,
                    b"pieces": pieces,
                    b"length": len(data),
                    b"private": 1,
                },
            }
            priv_path = Path(tmp_res) / "PrivateSample.torrent"
            priv_path.write_bytes(bytes(lt.bencode(priv_meta)))
            did_priv = eng.start_torrent_file(priv_path, dest_dir=tmp_dest, paused=True)
            urls_priv = [t["url"] for t in eng._items[did_priv]["handle"].trackers()]
            assert urls_priv == ["http://127.0.0.1:6969/announce"], f"Tracker public injecté sur torrent privé: {urls_priv}"
            eng.cancel(did_priv)
        finally:
            eng.shutdown()

    iss_src = (ROOT / "NetDrop.iss").read_text(encoding="utf-8")
    assert "netsh advfirewall firewall add rule name=''NetDrop P2P (TCP Entrant)''" in iss_src
    assert "netsh advfirewall firewall add rule name=''NetDrop P2P (UDP Entrant)''" in iss_src
    assert "profile=domain,private,public" in iss_src
    print("  OK")


def test_6_exact_progress_segments_and_top_peers_popup() -> None:
    print("[Test 6] Pourcentage exact (122,98 Mo / 6,33 Go -> ~1,9%), projection bitfield & top 8 pairs...")
    # (a) Calcul strict du pourcentage
    done_b = int(122.98 * 1024 * 1024)
    total_b = int(6.33 * 1024 * 1024 * 1024)
    frac, pct = te.compute_exact_progress(done_b, total_b)
    assert 0.018 < frac < 0.020, f"Fraction invalide: {frac}"
    assert 1.8 < pct < 2.0, f"Pourcentage invalide (attendu ~1.9%): {pct}"
    assert te.compute_exact_progress(0, 0) == (0.0, 0.0)
    assert te.compute_exact_progress(500, 0) == (0.0, 0.0)
    assert te.compute_exact_progress(1000, 1000, completed=True) == (1.0, 100.0)
    assert te.compute_exact_progress(9999, 1000) == (1.0, 100.0)

    # (b) Projection de status.pieces (liste booléenne) et bitfield hexadécimal
    assert te.project_pieces_to_segments([]) == []
    assert te.project_pieces_to_segments("") == []
    pieces = [True] * 25 + [False] * 50 + [True] * 25
    segs = te.project_pieces_to_segments(pieces, num_blocks=24)
    assert 8 <= len(segs) <= 32
    assert segs[0]["fraction"] == 1.0
    assert segs[12]["fraction"] == 0.0
    assert segs[-1]["fraction"] == 1.0
    segs_hex = te.project_pieces_to_segments("ff00f0", num_blocks=8)
    assert len(segs_hex) == 8
    assert segs_hex[0]["fraction"] == 1.0
    assert segs_hex[3]["fraction"] == 0.0

    # (c) Formatage des top 8 pairs (tri décroissant + WebSeed)
    fake_peers = [
        {"down_speed": i * 25 * 1024, "total_download": i * 2 * 1024 * 1024, "is_webseed": (i == 11)}
        for i in range(12)
    ]
    rows, max_kbps = te.format_top_torrent_peers(fake_peers, max_rows=16, min_rows=8)
    assert len(rows) == 11  # 11 pairs actifs > 0 Ko/s
    assert rows[0]["id"] == 1
    assert rows[0]["down_speed_bps"] == 11 * 25 * 1024
    assert "[WebSeed]" in rows[0]["status"]
    assert "Ko/s" in rows[0]["status"]
    assert max_kbps == 11 * 25
    assert rows[0]["down_speed_bps"] > rows[1]["down_speed_bps"]

    # (d) Câblage pop-up IDM unifiée dans download_dialogs.py et app.py
    dd_src = (ROOT / "download_dialogs.py").read_text(encoding="utf-8")
    assert "on_upload_rate_limit" in dd_src
    assert "on_stop_seeding_change" in dd_src
    assert "bar_segments" in dd_src
    assert "Sources / Pairs :" in dd_src
    assert "Fermer cette fenêtre à la fin" in dd_src
    assert "Éteindre le PC à la fin" in dd_src
    assert "Arrêter le partage une fois terminé" in dd_src
    assert "libtorrent" not in dd_src.lower()

    app_src = (ROOT / "app.py").read_text(encoding="utf-8")
    assert "self._open_progress_dialog(did" in app_src
    assert "self._dl_upload_rate_limit" in app_src
    assert "self._dl_torrent_stop_seeding" in app_src
    assert "self.torrent_engine.set_download_limit" in app_src
    assert "self.torrent_engine.set_upload_limit" in app_src
    assert "shutdown_pc" in app_src
    print("  OK")


def test_7_high_random_port_magnet_boost_and_webseed_label() -> None:
    print("[Test 7] Port aléatoire 49152..65535 (hors 6881-6889), boost magnet & faux [WebSeed] corrigé...")
    assert not te.is_valid_torrent_listen_port(6881)
    assert not te.is_valid_torrent_listen_port(6889)
    assert te.is_valid_torrent_listen_port(52345)
    for _ in range(25):
        p = te.generate_high_random_port()
        assert 49152 <= p <= 65535, f"Port hors plage: {p}"
        assert p not in range(6881, 6890)

    # Un pair BitTorrent standard (connection_type=1, flags=6 -> choked|remote_interested) ne doit JAMAIS être [WebSeed]
    class _FakePeer:
        def __init__(self, conn_type: int, flags: int, down_speed: int, client: bytes = b"") -> None:
            self.connection_type = conn_type
            self.flags = flags
            self.payload_down_speed = down_speed
            self.down_speed = down_speed
            self.total_download = 18 * 1024 * 1024
            self.client = client
            self.web_seed = 2
            self.http_seed = 4
            self.connecting = 128
            self.handshake = 64

    rows, _max_k = te.format_top_torrent_peers([
        _FakePeer(1, 6, 142 * 1024, b"qBittorrent/4.6.5"),
        _FakePeer(2, 0, 90 * 1024, b""),
        _FakePeer(4, 0, 60 * 1024, b""),
    ])
    assert "[WebSeed]" not in rows[0]["status"], f"Faux [WebSeed] sur pair standard: {rows[0]}"
    assert "[qBittorrent]" in rows[0]["status"], f"Nom client attendu: {rows[0]}"
    assert "142 Ko/s" in rows[0]["status"]
    assert "[WebSeed]" in rows[1]["status"]
    assert "[WebSeed]" in rows[2]["status"]

    with tempfile.TemporaryDirectory() as tmp_res, tempfile.TemporaryDirectory() as tmp_dest:
        eng = te.TorrentEngine(on_event=lambda _e: None, resume_dir=Path(tmp_res), default_dest_dir=Path(tmp_dest))
        try:
            assert 49152 <= eng.listen_port <= 65535
            gs = eng.get_live_session_settings()
            assert f":{eng.listen_port}" in gs["listen_interfaces"]
            assert ":6881" not in gs["listen_interfaces"]
        finally:
            eng.shutdown()

    te_src = (ROOT / "torrent_engine.py").read_text(encoding="utf-8")
    assert "post_meta_announced" in te_src
    assert "params.trackers = existing_tr" in te_src
    print("  OK")


def main() -> None:
    test_1_helpers_and_parsing()
    test_2_engine_lifecycle_pause_resume_cancel()
    test_3_webview2_magnet_and_torrent_interception()
    test_4_ui_wiring_and_no_internal_leaks()
    test_5_high_perf_tuning_and_public_trackers()
    test_6_exact_progress_segments_and_top_peers_popup()
    test_7_high_random_port_magnet_boost_and_webseed_label()
    print("\nALL BITTORRENT & MAGNET ENGINE TESTS PASSED!")


if __name__ == "__main__":
    main()
