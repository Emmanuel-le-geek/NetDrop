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
            assert summary["max_connections_per_torrent"] == 200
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


def main() -> None:
    test_1_helpers_and_parsing()
    test_2_engine_lifecycle_pause_resume_cancel()
    test_3_webview2_magnet_and_torrent_interception()
    test_4_ui_wiring_and_no_internal_leaks()
    print("\nALL BITTORRENT & MAGNET ENGINE TESTS PASSED!")


if __name__ == "__main__":
    main()
