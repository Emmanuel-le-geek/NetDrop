"""Tests automatisés pour la détection VPN, pare-feu Windows et pause/reprise VPN sécurisée."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import p2p_engine


def test_is_vpn_adapter() -> None:
    vpn_samples = [
        ("TAP-NordVPN", "TAP-NordVPN Windows Adapter V9"),
        ("NordLynx", "NordLynx Tunnel"),
        ("OpenVPN Data Channel Offload for NordVPN", "OpenVPN Data Channel Offload"),
        ("PlanetVPN", "Wintun Userspace Tunnel"),
        ("Kaspersky VPN", "Kaspersky VPN Secure Connection"),
        ("wg0", "WireGuard Tunnel"),
        ("tun0", "TAP-Windows Adapter V9"),
        ("Connexion au réseau local", "OpenVPN Data Channel Offload for ExpressVPN"),
        ("Tailscale", "Tailscale Tunnel"),
        ("ProtonVPN", "ProtonVPN TUN"),
    ]
    for name, desc in vpn_samples:
        assert p2p_engine.is_vpn_adapter(name, desc), f"Expected VPN for ({name!r}, {desc!r})"

    non_vpn_samples = [
        ("Wi-Fi", "Intel(R) Dual Band Wireless-AC 7265"),
        ("Ethernet", "Realtek PCIe GbE Family Controller"),
        ("Connexion réseau Bluetooth", "Bluetooth Device (Personal Area Network)"),
        ("vEthernet (Default Switch)", "Hyper-V Virtual Ethernet Adapter"),
        ("Teredo Tunneling Pseudo-Interface", ""),
        ("VMware Network Adapter VMnet8", "VMware Virtual Ethernet Adapter"),
    ]
    for name, desc in non_vpn_samples:
        assert not p2p_engine.is_vpn_adapter(name, desc), f"Unexpected VPN for ({name!r}, {desc!r})"
    print("[PASS] is_vpn_adapter classification verified")


def test_detect_active_vpn_mocked_and_live() -> None:
    # Cas JSON PowerShell objet unique
    single_json = json.dumps(
        {
            "Name": "NordLynx",
            "InterfaceDescription": "NordLynx Tunnel",
            "Status": "Up",
            "Virtual": True,
        }
    )
    fake_single = subprocess.CompletedProcess(args=[], returncode=0, stdout=single_json, stderr="")
    with mock.patch("p2p_engine.sys.platform", "win32"), mock.patch("p2p_engine.subprocess.run", return_value=fake_single):
        res = p2p_engine.detect_active_vpn_adapters()
        assert len(res) == 1 and res[0]["name"] == "NordLynx", res

    # Cas JSON PowerShell liste
    list_json = json.dumps(
        [
            {"Name": "Wi-Fi", "InterfaceDescription": "Intel(R) Wi-Fi", "Status": "Up", "Virtual": False},
            {"Name": "PlanetVPN", "InterfaceDescription": "Wintun Tunnel", "Status": "Up", "Virtual": True},
        ]
    )
    fake_list = subprocess.CompletedProcess(args=[], returncode=0, stdout=list_json, stderr="")
    with mock.patch("p2p_engine.sys.platform", "win32"), mock.patch("p2p_engine.subprocess.run", return_value=fake_list):
        res = p2p_engine.detect_active_vpn_adapters()
        assert len(res) == 1 and res[0]["name"] == "PlanetVPN", res

    # Cas erreur PowerShell -> ne plante jamais
    with mock.patch("p2p_engine.sys.platform", "win32"), mock.patch(
        "p2p_engine.subprocess.run", side_effect=RuntimeError("boom")
    ):
        res = p2p_engine.detect_active_vpn_adapters()
        assert isinstance(res, list)

    # Test live Windows
    live = p2p_engine.detect_active_vpn_adapters()
    assert isinstance(live, list)
    print(f"[PASS] detect_active_vpn_adapters mocked & live OK (live active VPNs: {len(live)})")


def test_vpn_pause_restore_try_finally() -> None:
    tmp_dir = tempfile.mkdtemp(prefix="nd_vpn_guard_")
    events: list[dict] = []

    async def _run() -> None:
        eng = p2p_engine.P2PEngine(
            device_id="ND-TEST-01",
            device_name="Test-PC",
            signaling_url="ws://127.0.0.1:8765",
            receive_dir=tmp_dir,
            auto_disable_vpn=True,
            on_event=events.append,
        )
        eng._vpn_lock = asyncio.Lock()

        fake_adapters = [{"name": "NordLynx", "description": "NordLynx Tunnel", "display_name": "NordLynx"}]
        disable_calls: list[list[str]] = []
        enable_calls: list[list[str]] = []

        def fake_disable(names: list[str]) -> tuple[list[str], list[str]]:
            disable_calls.append(list(names))
            return list(names), []

        def fake_enable(names: list[str]) -> tuple[list[str], list[str]]:
            enable_calls.append(list(names))
            return list(names), []

        with mock.patch("p2p_engine.detect_active_vpn_adapters", return_value=fake_adapters), \
             mock.patch("p2p_engine.disable_vpn_adapters", side_effect=fake_disable), \
             mock.patch("p2p_engine.enable_vpn_adapters", side_effect=fake_enable):

            # 1-to-N concurrent transfers: restore ONLY when the last finishes
            await eng._acquire_vpn_pause("tx1")
            await eng._acquire_vpn_pause("tx2")
            assert disable_calls == [["NordLynx"]], disable_calls
            await eng._release_vpn_pause("tx1")
            assert enable_calls == [], enable_calls
            await eng._release_vpn_pause("tx2")
            assert enable_calls == [["NordLynx"]], enable_calls

            # Verify _run_outgoing_transfer restores VPN on fatal error / exception
            disable_calls.clear()
            enable_calls.clear()
            tx = p2p_engine._OutgoingTransfer(
                transfer_id="tx_err",
                peer_id="ND-PEER-02",
                peer_name="Peer",
                manifest={"root_name": "test.bin", "is_folder": False, "total_bytes": 100, "files": []},
            )
            with mock.patch.object(eng, "_execute_outgoing_attempt", side_effect=p2p_engine._FatalTransferError("SHA mismatch")):
                await eng._run_outgoing_transfer(tx)
            assert disable_calls == [["NordLynx"]] and enable_calls == [["NordLynx"]]

            # Verify _run_outgoing_transfer restores VPN on asyncio.CancelledError
            disable_calls.clear()
            enable_calls.clear()
            tx2 = p2p_engine._OutgoingTransfer(
                transfer_id="tx_cancel",
                peer_id="ND-PEER-02",
                peer_name="Peer",
                manifest={"root_name": "test.bin", "is_folder": False, "total_bytes": 100, "files": []},
            )
            with mock.patch.object(eng, "_execute_outgoing_attempt", side_effect=asyncio.CancelledError()):
                await eng._run_outgoing_transfer(tx2)
            assert disable_calls == [["NordLynx"]] and enable_calls == [["NordLynx"]]

        # Verify antivirus/admin block never raises and emits warning notice
        events.clear()
        with mock.patch("p2p_engine.detect_active_vpn_adapters", return_value=fake_adapters), \
             mock.patch("p2p_engine.disable_vpn_adapters", return_value=([], ["NordLynx : Bloqué par l'antivirus"])):
            await eng._acquire_vpn_pause("tx_blocked")
            await eng._release_vpn_pause("tx_blocked")
        assert any(e.get("type") == "vpn_notice" and e.get("level") == "warning" for e in events), events

    asyncio.run(_run())
    print("[PASS] VPN pause/restore ref-counted try/finally & error handling verified")


def test_ui_vpn_banner_and_settings() -> None:
    tmp_appdata = tempfile.mkdtemp(prefix="nd_ui_vpn_")
    os.environ["APPDATA"] = tmp_appdata

    import app

    cfg = app.load_config()
    assert cfg["auto_disable_vpn"] is False, cfg

    ui = app.NetDropApp()
    assert ui.var_auto_disable_vpn.get() is False
    # Simuler la détection d'un VPN actif
    ui._handle_vpn_check_result(
        {
            "type": "vpn_check_result",
            "adapters": [{"name": "PlanetVPN", "description": "Wintun Tunnel", "display_name": "PlanetVPN (Wintun Tunnel)"}],
            "pending_send": None,
        }
    )
    assert ui.vpn_banner.winfo_manager() == "grid"
    assert "PlanetVPN" in ui.lbl_vpn_banner.cget("text")

    # Simuler la disparition du VPN actif
    ui._handle_vpn_check_result({"type": "vpn_check_result", "adapters": [], "pending_send": None})
    assert ui.vpn_banner.winfo_manager() == ""

    # Simuler retour pare-feu et notice antivirus
    ui._handle_firewall_result({"ok": True, "message": "Règles pare-feu Windows ajoutées."})
    assert "pare-feu" in ui.lbl_network_status.cget("text").lower()

    ui._handle_vpn_notice({"level": "warning", "message": "Désactivation VPN bloquée par l'antivirus."})
    assert ui.vpn_banner.winfo_manager() == "grid"

    ui.after(600, ui.shutdown)
    ui.mainloop()
    print("[PASS] UI VPN warning banner, Firewall button, and unchecked toggle verified")


if __name__ == "__main__":
    test_is_vpn_adapter()
    test_detect_active_vpn_mocked_and_live()
    test_vpn_pause_restore_try_finally()
    test_ui_vpn_banner_and_settings()
    print("\nALL NETWORK GUARD TESTS PASSED!")
