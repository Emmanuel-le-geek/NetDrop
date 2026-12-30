"""NetDrop — Moteur réseau P2P 100% WebRTC (aiortc DataChannels).

Fonctionnalités :
- Traversée NAT via serveurs STUN publics (ex: stun:stun.l.google.com:19302) ;
- Transfert simultané 1 vers N (une RTCPeerConnection indépendante par PC) ;
- Découpage en blocs de 64 Ko avec contrôle de flux (backpressure bufferedAmount) ;
- Calcul et vérification d'empreinte SHA-256 à la fin de chaque fichier ;
- Annulation, reprise automatique en cas de coupure réseau (fichiers .part + state.json) ;
- Réception silencieuse dans un dossier configurable sans path traversal.
"""

from __future__ import annotations

import asyncio
import ctypes
import hashlib
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import posixpath
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from aiortc import (
    RTCConfiguration,
    RTCDataChannel,
    RTCIceCandidate,
    RTCIceServer,
    RTCPeerConnection,
    RTCSessionDescription,
)
from aiortc.sdp import candidate_from_sdp, candidate_to_sdp
from websockets.asyncio.client import ClientConnection, connect

from lan_discovery import (
    NEARBY_UDP_PORT,
    NearbyDiscoveryService,
)
from lan_transfer import (
    LAN_DISCOVERY_PORT,
    LAN_HTTP_PORT,
    LanPeer,
    LanService,
)

logger = logging.getLogger("netdrop.p2p")

CHUNK_SIZE = 64 * 1024  # 64 Ko pour PC <-> PC (respecte le maxMessageSize SCTP négocié)
MOBILE_DEFAULT_CHUNK_SIZE = 32 * 1024  # 32 Ko si maxMessageSize < 64 Ko
SAFE_FALLBACK_CHUNK_SIZE = 16 * 1024  # 16 Ko en repli automatique si erreur SCTP
HIGH_WATER_MARK = 2 * 1024 * 1024  # 2 Mo (pipelining continu)
LOW_WATER_MARK = 512 * 1024  # 512 Ko (seuil bufferedamountlow)
UDP_SOCKET_BUFFER_SIZE = 4 * 1024 * 1024  # 4 Mo (évite pertes UDP et timeouts SCTP T3)
FILE_IO_BUFFER_SIZE = 1024 * 1024  # 1 Mo (lecture/écriture disque & SHA-256 par gros blocs)
RECEIVE_BATCH_SIZE = 512 * 1024  # 512 Ko (regroupement des écritures/hash en réception)
PROGRESS_EMIT_INTERVAL = 0.2  # 200 ms (throttling UI)
MAX_RECONNECT_ATTEMPTS = 5


def get_negotiated_max_message_size(sctp: Any) -> int:
    """Retourne le maxMessageSize SCTP négocié avec le pair (0 si inconnu)."""
    if sctp is None:
        return 0
    raw_max = getattr(sctp, "maxMessageSize", None)
    if not raw_max:
        raw_max = getattr(sctp, "_remote_max_message_size", None)
    if not raw_max:
        return 0
    try:
        return max(0, int(raw_max))
    except (TypeError, ValueError):
        return 0


def resolve_chunk_size(sctp: Any, peer_is_mobile: bool = False, fallback_safe: bool = False) -> int:
    """Détermine la taille optimale des chunks (64 Ko par défaut, repli 32 Ko / 16 Ko si maxMessageSize inférieur)."""
    if fallback_safe:
        return SAFE_FALLBACK_CHUNK_SIZE

    negotiated = get_negotiated_max_message_size(sctp)
    if negotiated > 0:
        if negotiated >= CHUNK_SIZE:
            return CHUNK_SIZE
        if negotiated >= MOBILE_DEFAULT_CHUNK_SIZE:
            return MOBILE_DEFAULT_CHUNK_SIZE
        if negotiated < SAFE_FALLBACK_CHUNK_SIZE:
            return negotiated
        return SAFE_FALLBACK_CHUNK_SIZE

    return CHUNK_SIZE


def _get_ice_transport(pc: Optional[RTCPeerConnection]) -> Any:
    if pc is None:
        return None
    sctp = getattr(pc, "sctp", None)
    if sctp is not None:
        dtls = getattr(sctp, "transport", None)
        if dtls is not None:
            ice = getattr(dtls, "transport", None)
            if ice is not None:
                return ice
    return None


def tune_ice_socket_buffers(pc: Optional[RTCPeerConnection], buf_bytes: int = UDP_SOCKET_BUFFER_SIZE) -> None:
    """Agrandit SO_RCVBUF / SO_SNDBUF sur les sockets UDP ICE pour éviter les pertes en rafale et timeouts T3."""
    ice = _get_ice_transport(pc)
    conn = getattr(ice, "_connection", None) if ice is not None else None
    protocols = getattr(conn, "_protocols", None) if conn is not None else None
    if not protocols:
        return
    for proto in list(protocols):
        transport = getattr(proto, "transport", None)
        if transport is None:
            continue
        try:
            sock = transport.get_extra_info("socket")
        except Exception:
            sock = None
        if sock is None:
            continue
        for opt in (socket.SO_RCVBUF, socket.SO_SNDBUF):
            try:
                sock.setsockopt(socket.SOL_SOCKET, opt, buf_bytes)
            except OSError:
                pass


def inspect_ice_candidate_pair(pc: Optional[RTCPeerConnection]) -> dict[str, Any]:
    """Inspecte la paire de candidats ICE activement utilisée (host vs srflx vs relay)."""
    empty: dict[str, Any] = {
        "pair_type": "unknown",
        "local_type": "unknown",
        "remote_type": "unknown",
        "local_addr": "",
        "remote_addr": "",
        "rtt_ms": None,
    }
    ice = _get_ice_transport(pc)
    conn = getattr(ice, "_connection", None) if ice is not None else None
    if conn is None or not hasattr(conn, "get_statistics"):
        return empty
    try:
        pairs = list(conn.get_statistics() or [])
    except Exception:
        return empty
    selected = next((p for p in pairs if getattr(p, "selected", False)), None)
    if selected is None:
        selected = next((p for p in pairs if getattr(p, "nominated", False)), None)
    if selected is None and pairs:
        selected = pairs[0]
    if selected is None:
        return empty
    lc = getattr(selected, "local_candidate", None)
    rc = getattr(selected, "remote_candidate", None)
    lt = str(getattr(lc, "type", "unknown") or "unknown")
    rt = str(getattr(rc, "type", "unknown") or "unknown")
    la = f"{getattr(lc, 'host', '')}:{getattr(lc, 'port', '')}" if lc is not None else ""
    ra = f"{getattr(rc, 'host', '')}:{getattr(rc, 'port', '')}" if rc is not None else ""
    rtt = getattr(selected, "current_round_trip_time", None)
    return {
        "pair_type": f"{lt} <-> {rt}",
        "local_type": lt,
        "remote_type": rt,
        "local_addr": la,
        "remote_addr": ra,
        "rtt_ms": round(float(rtt) * 1000.0, 1) if rtt is not None else None,
    }
SIGNALING_PING_INTERVAL = 25.0  # Keepalive applicatif léger (secondes)
SIGNALING_PONG_TIMEOUT = 20.0
PARTIAL_DIR_NAME = ".netdrop_partial"

DEFAULT_STUN_SERVERS = [
    "stun:stun.l.google.com:19302",
    "stun:stun1.l.google.com:19302",
    "stun:stun.cloudflare.com:3478",
]

EventCallback = Callable[[dict[str, Any]], None]

_SUBPROCESS_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_VPN_EXCLUDE_KEYWORDS = (
    "bluetooth",
    "teredo",
    "isatap",
    "loopback",
    "hyper-v",
    "wsl",
    "vmware",
    "virtualbox",
    "npcap",
    "wi-fi direct",
    "kernel debug",
)

_VPN_KEYWORDS = (
    "vpn",
    "wireguard",
    "wintun",
    "openvpn",
    "nordlynx",
    "nordvpn",
    "planetvpn",
    "planet vpn",
    "kaspersky",
    "proton",
    "expressvpn",
    "mullvad",
    "surfshark",
    "cyberghost",
    "windscribe",
    "tailscale",
    "zerotier",
    "hamachi",
    "radmin",
    "softether",
    "anyconnect",
    "fortinet",
    "fortissl",
    "pulse secure",
    "globalprotect",
    "ivanti",
    "cloudflare warp",
    "adguard",
    "pritunl",
)

_VPN_REGEXES = (
    re.compile(r"\btap\b", re.IGNORECASE),
    re.compile(r"\btap-", re.IGNORECASE),
    re.compile(r"\btun\d*\b", re.IGNORECASE),
)

_FW_RULE_IN = "NetDrop P2P (Entrant)"
_FW_RULE_OUT = "NetDrop P2P (Sortant)"
_FW_RULE_UDP_IN = "NetDrop Découverte (UDP 47892 Entrant)"
_FW_RULE_UDP_OUT = "NetDrop Découverte (UDP 47892 Sortant)"
_FW_RULE_TCP_IN = "NetDrop P2P (TCP Entrant)"
_FW_RULE_TCP_OUT = "NetDrop P2P (TCP Sortant)"
_FW_RULE_UDP_P2P_IN = "NetDrop P2P (UDP Entrant)"
_FW_RULE_UDP_P2P_OUT = "NetDrop P2P (UDP Sortant)"
_FW_RULE_LAN_TCP_IN = "NetDrop LAN (TCP 47891 Entrant)"
_FW_RULE_LAN_UDP_IN = "NetDrop LAN (UDP 47890 Entrant)"

_SDP_CANDIDATE_RE = re.compile(r"^a=candidate:(.+)$", re.IGNORECASE)
_P2P_FILE_HANDLER_MARKER = "_netdrop_p2p_log_handler"


def get_p2p_log_path() -> Path:
    """Retourne le chemin persistant du fichier de log P2P selon l'OS."""
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming")) / "NetDrop"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "NetDrop"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")) / "netdrop"
    return base / "logs" / "p2p.log"


def configure_p2p_file_logging(log_path: Optional[Path] = None) -> Optional[Path]:
    """Attache un RotatingFileHandler UTF-8 persistant sur netdrop.p2p (sans doublon)."""
    target = Path(log_path) if log_path is not None else get_p2p_log_path()
    try:
        for h in logger.handlers:
            if getattr(h, _P2P_FILE_HANDLER_MARKER, False):
                return target
        target.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            str(target),
            maxBytes=1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        handler.setLevel(logging.INFO)
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
        setattr(handler, _P2P_FILE_HANDLER_MARKER, True)
        logger.addHandler(handler)
        if logger.level == logging.NOTSET or logger.level > logging.INFO:
            logger.setLevel(logging.INFO)
        return target
    except Exception:
        return None


def classify_candidate_type(candidate_str: str) -> str:
    """Retourne le type de candidat ICE (host, srflx, relay, prflx, mDNS, unknown)."""
    s = str(candidate_str or "")
    if not s:
        return "empty"
    if re.search(r"\.local\b", s, re.IGNORECASE):
        return "mDNS"
    m = re.search(r"\btyp\s+([a-z]+)", s, re.IGNORECASE)
    return m.group(1).lower() if m else "unknown"


def extract_sdp_candidates(sdp: str) -> list[dict[str, str]]:
    """Extrait tous les candidats ICE embarqués dans une description SDP (a=candidate:...)."""
    result: list[dict[str, str]] = []
    if not sdp:
        return result
    for raw_line in str(sdp).splitlines():
        line = raw_line.strip()
        m = _SDP_CANDIDATE_RE.match(line)
        if not m:
            continue
        body = m.group(1).strip()
        full_cand = f"candidate:{body}"
        result.append({"candidate": full_cand, "type": classify_candidate_type(full_cand)})
    return result


def summarize_candidate_types(types: list[str]) -> str:
    """Formate un résumé lisible des types de candidats ICE (ex: 'host,srflx (2)' ou 'aucun')."""
    clean = [str(t) for t in (types or []) if t and t != "empty"]
    if not clean:
        return "aucun"
    uniq: list[str] = []
    for t in clean:
        if t not in uniq:
            uniq.append(t)
    return f"{','.join(uniq)} ({len(clean)})"


def is_vpn_adapter(name: str, description: str = "") -> bool:
    """Retourne True si l'interface réseau correspond à un adaptateur VPN."""
    combined = f"{name} {description}".lower()
    if any(excl in combined for excl in _VPN_EXCLUDE_KEYWORDS):
        return False
    if any(kw in combined for kw in _VPN_KEYWORDS):
        return True
    return any(rx.search(combined) for rx in _VPN_REGEXES)


def is_windows_admin() -> bool:
    """Vérifie si le processus courant dispose des privilèges administrateur Windows."""
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _format_vpn_adapter_entry(name: str, description: str) -> dict[str, str]:
    clean_name = name.strip()
    clean_desc = description.strip()
    if clean_desc and clean_desc.lower() not in clean_name.lower():
        display = f"{clean_name} ({clean_desc})"
    else:
        display = clean_name or clean_desc
    return {
        "name": clean_name,
        "description": clean_desc,
        "display_name": display,
    }


def detect_active_vpn_adapters() -> list[dict[str, str]]:
    """Détecte les adaptateurs VPN actuellement actifs (Status == 'Up') sous Windows."""
    if sys.platform != "win32":
        return []

    ps_cmd = (
        "Get-NetAdapter | Where-Object { $_.Status -eq 'Up' } | "
        "Select-Object Name, InterfaceDescription, Status, Virtual | "
        "ConvertTo-Json -Compress"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            timeout=6,
            creationflags=_SUBPROCESS_FLAGS,
        )
        if proc.returncode == 0:
            raw = proc.stdout.strip()
            if not raw:
                return []
            parsed = json.loads(raw)
            items = parsed if isinstance(parsed, list) else [parsed]
            detected: list[dict[str, str]] = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("Name") or "")
                desc = str(item.get("InterfaceDescription") or "")
                if is_vpn_adapter(name, desc):
                    detected.append(_format_vpn_adapter_entry(name, desc))
            return detected
    except Exception as exc:
        logger.debug("Détection VPN via PowerShell impossible: %s", exc)

    # Repli optionnel sur psutil si installé et si PowerShell échoue
    try:
        import psutil  # type: ignore[import-not-found]

        detected_fallback: list[dict[str, str]] = []
        for iface_name, stats in psutil.net_if_stats().items():
            if getattr(stats, "isup", False) and is_vpn_adapter(iface_name, ""):
                detected_fallback.append(_format_vpn_adapter_entry(iface_name, ""))
        return detected_fallback
    except Exception:
        return []


def check_windows_firewall_rules(exe_path: Optional[str] = None) -> dict[str, Any]:
    """Vérifie si des règles pare-feu Windows autorisent NetDrop (entrant TCP+UDP, Privé & Public)."""
    target = str(Path(exe_path or sys.executable).resolve())
    if sys.platform != "win32":
        return {
            "checked": False,
            "ok": True,
            "private_ok": True,
            "public_ok": True,
            "exe_path": target,
            "message": "Vérification pare-feu non requise sur cet OS.",
        }

    ps_target = target.replace("'", "''")
    ps_script = (
        f"$target = '{ps_target}'; "
        "$items = @(); "
        "Get-NetFirewallApplicationFilter -ErrorAction SilentlyContinue | "
        "Where-Object { $_.Program -and ($_.Program.ToLower() -eq $target.ToLower()) } | "
        "ForEach-Object { "
        "$r = $_ | Get-NetFirewallRule -ErrorAction SilentlyContinue; "
        "$p = $r | Get-NetFirewallPortFilter -ErrorAction SilentlyContinue; "
        "if ($r -and $r.Enabled -eq 'True' -and $r.Action -eq 'Allow' -and $r.Direction -eq 'Inbound') { "
        "$items += [PSCustomObject]@{ Profile = [string]$r.Profile; Proto = [string]$p.Protocol } "
        "} "
        "}; "
        "$items | ConvertTo-Json -Compress"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=_SUBPROCESS_FLAGS,
        )
        raw = (proc.stdout or "").strip()
        entries: list[dict[str, Any]] = []
        if raw:
            parsed = json.loads(raw)
            entries = parsed if isinstance(parsed, list) else [parsed]

        priv_tcp = priv_udp = pub_tcp = pub_udp = False
        for e in entries:
            if not isinstance(e, dict):
                continue
            prof = str(e.get("Profile") or "").lower()
            proto = str(e.get("Proto") or "").lower()
            is_priv = ("private" in prof) or ("any" in prof)
            is_pub = ("public" in prof) or ("any" in prof)
            is_tcp = proto in ("tcp", "any")
            is_udp = proto in ("udp", "any")
            if is_priv and is_tcp:
                priv_tcp = True
            if is_priv and is_udp:
                priv_udp = True
            if is_pub and is_tcp:
                pub_tcp = True
            if is_pub and is_udp:
                pub_udp = True

        private_ok = priv_tcp and priv_udp
        public_ok = pub_tcp and pub_udp
        ok = private_ok and public_ok
        if ok:
            msg = "Pare-feu Windows : NetDrop est autorisé (Privé & Public, TCP/UDP)."
        else:
            missing: list[str] = []
            if not private_ok:
                missing.append("Privé")
            if not public_ok:
                missing.append("Public")
            msg = (
                f"Pare-feu Windows : règle entrante manquante ({', '.join(missing)}) "
                "pour NetDrop — les transferts P2P risquent d'être bloqués."
            )
        return {
            "checked": True,
            "ok": ok,
            "private_ok": private_ok,
            "public_ok": public_ok,
            "exe_path": target,
            "message": msg,
        }
    except Exception as exc:
        logger.debug("Vérification pare-feu impossible: %s", exc)
        return {
            "checked": False,
            "ok": True,
            "private_ok": True,
            "public_ok": True,
            "exe_path": target,
            "message": f"Vérification pare-feu indisponible : {exc}",
        }


def add_windows_firewall_rules(exe_path: Optional[str] = None) -> tuple[bool, str]:
    """Ajoute les règles entrante/sortante du pare-feu Windows pour NetDrop (TCP+UDP, Privé et Public)."""
    if sys.platform != "win32":
        return False, "La configuration du pare-feu Windows n'est disponible que sous Windows."

    target = str(Path(exe_path or sys.executable).resolve())
    if not Path(target).exists():
        return False, f"Exécutable introuvable : {target}"

    ps_target = target.replace("'", "''")
    ps_script = (
        f"netsh advfirewall firewall delete rule name='{_FW_RULE_IN}' | Out-Null; "
        f"netsh advfirewall firewall delete rule name='{_FW_RULE_OUT}' | Out-Null; "
        f"netsh advfirewall firewall delete rule name='{_FW_RULE_TCP_IN}' | Out-Null; "
        f"netsh advfirewall firewall delete rule name='{_FW_RULE_TCP_OUT}' | Out-Null; "
        f"netsh advfirewall firewall delete rule name='{_FW_RULE_UDP_P2P_IN}' | Out-Null; "
        f"netsh advfirewall firewall delete rule name='{_FW_RULE_UDP_P2P_OUT}' | Out-Null; "
        f"netsh advfirewall firewall delete rule name='{_FW_RULE_UDP_IN}' | Out-Null; "
        f"netsh advfirewall firewall delete rule name='{_FW_RULE_UDP_OUT}' | Out-Null; "
        f"netsh advfirewall firewall delete rule name='{_FW_RULE_LAN_TCP_IN}' | Out-Null; "
        f"netsh advfirewall firewall delete rule name='{_FW_RULE_LAN_UDP_IN}' | Out-Null; "
        f"netsh advfirewall firewall add rule name='{_FW_RULE_TCP_IN}' dir=in action=allow "
        f"protocol=TCP program='{ps_target}' enable=yes profile=private,public | Out-Null; "
        "$c1 = $LASTEXITCODE; "
        f"netsh advfirewall firewall add rule name='{_FW_RULE_TCP_OUT}' dir=out action=allow "
        f"protocol=TCP program='{ps_target}' enable=yes profile=private,public | Out-Null; "
        "$c2 = $LASTEXITCODE; "
        f"netsh advfirewall firewall add rule name='{_FW_RULE_UDP_P2P_IN}' dir=in action=allow "
        f"protocol=UDP program='{ps_target}' enable=yes profile=private,public | Out-Null; "
        "$c3 = $LASTEXITCODE; "
        f"netsh advfirewall firewall add rule name='{_FW_RULE_UDP_P2P_OUT}' dir=out action=allow "
        f"protocol=UDP program='{ps_target}' enable=yes profile=private,public | Out-Null; "
        "$c4 = $LASTEXITCODE; "
        f"netsh advfirewall firewall add rule name='{_FW_RULE_UDP_IN}' dir=in action=allow "
        f"protocol=UDP localport={NEARBY_UDP_PORT} enable=yes profile=private,public | Out-Null; "
        "$c5 = $LASTEXITCODE; "
        f"netsh advfirewall firewall add rule name='{_FW_RULE_UDP_OUT}' dir=out action=allow "
        f"protocol=UDP localport={NEARBY_UDP_PORT} enable=yes profile=private,public | Out-Null; "
        "$c6 = $LASTEXITCODE; "
        f"netsh advfirewall firewall add rule name='{_FW_RULE_LAN_TCP_IN}' dir=in action=allow "
        f"protocol=TCP localport={LAN_HTTP_PORT} enable=yes profile=private,public | Out-Null; "
        "$c7 = $LASTEXITCODE; "
        f"netsh advfirewall firewall add rule name='{_FW_RULE_LAN_UDP_IN}' dir=in action=allow "
        f"protocol=UDP localport={LAN_DISCOVERY_PORT} enable=yes profile=private,public | Out-Null; "
        "$c8 = $LASTEXITCODE; "
        "if ($c1 -ne 0 -or $c2 -ne 0 -or $c3 -ne 0 -or $c4 -ne 0 -or $c5 -ne 0 -or $c6 -ne 0 -or $c7 -ne 0 -or $c8 -ne 0) { exit 1 } else { exit 0 }"
    )

    try:
        if is_windows_admin():
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
                capture_output=True,
                text=True,
                timeout=20,
                creationflags=_SUBPROCESS_FLAGS,
            )
            if proc.returncode == 0:
                return True, f"Règles pare-feu Windows ajoutées (Privé & Public) pour {Path(target).name}."
            detail = (proc.stderr or proc.stdout).strip()
            return False, f"Échec de l'ajout des règles pare-feu : {detail or f'code {proc.returncode}'}"

        # Élévation UAC sécurisée via PowerShell RunAs
        escaped_inner = ps_script.replace("'", "''")
        elevate_cmd = (
            "try { "
            "$p = Start-Process -FilePath 'powershell.exe' "
            f"-ArgumentList '-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-Command','{escaped_inner}' "
            "-Verb RunAs -Wait -PassThru -WindowStyle Hidden; "
            "exit $p.ExitCode "
            "} catch { "
            "Write-Error $_.Exception.Message; "
            "if ($_.Exception.Message -match 'canceled|annul|1223') { exit 1223 } "
            "exit 1 }"
        )
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", elevate_cmd],
            capture_output=True,
            text=True,
            timeout=60,
            creationflags=_SUBPROCESS_FLAGS,
        )
        if proc.returncode == 0:
            return True, f"Règles pare-feu Windows ajoutées (Privé & Public) pour {Path(target).name}."
        if proc.returncode == 1223:
            return False, "Autorisation administrateur annulée par l'utilisateur."
        detail = (proc.stderr or proc.stdout).strip()
        return False, f"Impossible d'ajouter les règles pare-feu : {detail or f'code {proc.returncode}'}"
    except subprocess.TimeoutExpired:
        return False, "Délai dépassé lors de la configuration du pare-feu Windows."
    except Exception as exc:
        return False, f"Erreur pare-feu Windows : {exc}"


def _set_vpn_adapters_enabled(adapter_names: list[str], enable: bool) -> tuple[list[str], list[str]]:
    """Active ou désactive une liste de cartes réseau virtuelles VPN sans jamais lever d'exception."""
    if not adapter_names:
        return [], []
    if sys.platform != "win32":
        return [], ["Action réservée à Windows."]
    if not is_windows_admin():
        action = "réactiver" if enable else "désactiver temporairement"
        return [], [
            f"Droits administrateur requis pour {action} la carte VPN "
            "(relancez NetDrop en tant qu'administrateur)."
        ]

    cmdlet = "Enable-NetAdapter" if enable else "Disable-NetAdapter"
    changed: list[str] = []
    errors: list[str] = []

    for name in adapter_names:
        safe_name = name.replace("'", "''")
        ps_cmd = f"{cmdlet} -Name '{safe_name}' -Confirm:$false -ErrorAction Stop"
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
                capture_output=True,
                text=True,
                timeout=10,
                creationflags=_SUBPROCESS_FLAGS,
            )
            if proc.returncode == 0:
                changed.append(name)
            else:
                detail = (proc.stderr or proc.stdout).strip() or f"code {proc.returncode}"
                errors.append(f"{name} : {detail}")
        except Exception as exc:
            errors.append(f"{name} : {exc}")

    return changed, errors


def disable_vpn_adapters(adapter_names: list[str]) -> tuple[list[str], list[str]]:
    """Désactive temporairement les cartes VPN indiquées (gère les blocages antivirus)."""
    return _set_vpn_adapters_enabled(adapter_names, enable=False)


def enable_vpn_adapters(adapter_names: list[str]) -> tuple[list[str], list[str]]:
    """Réactive les cartes VPN précédemment désactivées."""
    return _set_vpn_adapters_enabled(adapter_names, enable=True)


def sanitize_rel_path(rel_path: str) -> str:
    """Valide et normalise un chemin relatif POSIX afin d'empêcher tout path traversal."""
    normalized = rel_path.replace("\\", "/").strip()
    if not normalized or normalized.startswith("/"):
        raise ValueError(f"Chemin relatif invalide : {rel_path!r}")
    if ":" in normalized.split("/", 1)[0]:
        raise ValueError(f"Lettre de lecteur interdite dans le chemin : {rel_path!r}")
    parts = [p for p in normalized.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise ValueError(f"Traversée de répertoire interdite : {rel_path!r}")
    return posixpath.join(*parts)


_WIN_FORBIDDEN_NAME_CHARS = frozenset('<>:"/\\|?*')


def validate_single_name(name: str) -> str:
    """Valide un nom de fichier ou de dossier simple (interdit séparateurs, '..' et caractères réservés)."""
    raw = str(name or "")
    if raw.endswith(".") or raw.endswith(" "):
        raise ValueError("Le nom ne doit pas se terminer par un point ou un espace.")
    cleaned = raw.strip()
    if not cleaned or cleaned in (".", ".."):
        raise ValueError("Nom invalide.")
    if "\x00" in cleaned:
        raise ValueError("Caractère nul interdit dans le nom.")
    if any(ch in _WIN_FORBIDDEN_NAME_CHARS for ch in cleaned):
        raise ValueError("Le nom contient des caractères interdits par Windows (< > : \" / \\ | ? *).")
    return cleaned


def _get_existing_roots(shared_roots: list[dict[str, str]]) -> list[tuple[str, Path]]:
    roots: list[tuple[str, Path]] = []
    seen: set[str] = set()
    for entry in shared_roots:
        raw = str(entry.get("path") or "").strip()
        if not raw:
            continue
        try:
            rp = Path(raw).expanduser().resolve(strict=False)
            if not rp.exists() or not rp.is_dir():
                continue
            key = os.path.normcase(str(rp))
            if key in seen:
                continue
            seen.add(key)
            label = str(entry.get("name") or "").strip() or str(rp)
            roots.append((label, rp))
        except Exception:
            continue
    return roots


def resolve_shared_path(raw_path: str, shared_roots: list[dict[str, str]]) -> tuple[Path, Path]:
    """Résout et confine un chemin distant dans l'une des racines partagées autorisées."""
    text = str(raw_path or "").strip()
    if not text or "\x00" in text:
        raise PermissionError("Accès refusé : chemin invalide.")

    # Bloquer explicitement tout segment '..' avant résolution
    normalized_parts = text.replace("\\", "/").split("/")
    if any(part == ".." for part in normalized_parts):
        raise PermissionError("Accès refusé : traversée de répertoire ('..') interdite.")

    roots = _get_existing_roots(shared_roots)
    if not roots:
        raise PermissionError("Aucun dossier partagé n'est configuré sur ce PC.")

    candidate = Path(text).expanduser().resolve(strict=False)
    for _, root_path in roots:
        try:
            # is_relative_to protège contre C:\Share2 vs C:\Share et contre les évasions symlink
            if candidate.is_relative_to(root_path):
                return candidate, root_path
        except ValueError:
            continue

    raise PermissionError("Accès refusé : chemin en dehors des dossiers partagés autorisés.")


def list_local_drives() -> list[dict[str, Any]]:
    """Retourne les lecteurs / volumes locaux disponibles (Windows & macOS) avec leur espace libre/total."""
    drives: list[dict[str, Any]] = []
    if sys.platform == "win32":
        for code in range(ord("A"), ord("Z") + 1):
            drive_path = f"{chr(code)}:\\"
            if os.path.exists(drive_path):
                free_b, total_b = 0, 0
                try:
                    usage = shutil.disk_usage(drive_path)
                    free_b, total_b = int(usage.free), int(usage.total)
                except OSError:
                    pass
                drives.append(
                    {
                        "name": f"Disque ({chr(code)}:)",
                        "path": drive_path,
                        "free_bytes": free_b,
                        "total_bytes": total_b,
                    }
                )
    elif sys.platform == "darwin":
        free_b, total_b = 0, 0
        try:
            usage = shutil.disk_usage("/")
            free_b, total_b = int(usage.free), int(usage.total)
        except OSError:
            pass
        drives.append(
            {
                "name": "Macintosh HD (/)",
                "path": "/",
                "free_bytes": free_b,
                "total_bytes": total_b,
            }
        )
        volumes_dir = Path("/Volumes")
        if volumes_dir.exists() and volumes_dir.is_dir():
            try:
                entries = sorted(volumes_dir.iterdir(), key=lambda p: p.name.lower())
            except OSError:
                entries = []
            for entry in entries:
                try:
                    if not entry.is_dir():
                        continue
                    if os.path.realpath(str(entry)) == "/":
                        continue
                    v_free, v_total = 0, 0
                    try:
                        v_usage = shutil.disk_usage(str(entry))
                        v_free, v_total = int(v_usage.free), int(v_usage.total)
                    except OSError:
                        pass
                    drives.append(
                        {
                            "name": entry.name,
                            "path": str(entry),
                            "free_bytes": v_free,
                            "total_bytes": v_total,
                        }
                    )
                except OSError:
                    continue
    else:
        usage = shutil.disk_usage("/")
        drives.append(
            {
                "name": "Racine (/)",
                "path": "/",
                "free_bytes": int(usage.free),
                "total_bytes": int(usage.total),
            }
        )
    return drives


def make_unique_path(dest_dir: Path, name: str) -> Path:
    """Retourne un chemin disponible dans dest_dir en ajoutant ' (1)', ' (2)', etc. si besoin."""
    candidate = dest_dir / name
    if not candidate.exists():
        return candidate

    p = Path(name)
    stem = p.stem
    suffix = p.suffix
    counter = 1
    while True:
        if suffix and not candidate.is_dir():
            alt = dest_dir / f"{stem} ({counter}){suffix}"
        else:
            alt = dest_dir / f"{name} ({counter})"
        if not alt.exists():
            return alt
        counter += 1


def build_manifest(paths: list[str]) -> dict[str, Any]:
    """Construit le manifeste de transfert pour fichier(s) et/ou dossier(s) sans lire les données en RAM."""
    clean_paths = [Path(p).expanduser().resolve() for p in paths if p]
    if not clean_paths:
        raise ValueError("Aucun fichier ou dossier sélectionné.")

    for p in clean_paths:
        if not p.exists():
            raise FileNotFoundError(f"Chemin introuvable : {p}")

    files: list[dict[str, Any]] = []
    total_bytes = 0
    is_folder = False

    if len(clean_paths) == 1:
        single = clean_paths[0]
        if single.is_file():
            size = single.stat().st_size
            files.append(
                {
                    "index": 0,
                    "rel_path": single.name,
                    "size": size,
                    "abs_path": str(single),
                }
            )
            total_bytes = size
            root_name = single.name
            is_folder = False
        else:
            is_folder = True
            root_name = single.name
            for root, dirs, filenames in os.walk(single):
                dirs.sort()
                filenames.sort()
                for fname in filenames:
                    full = Path(root) / fname
                    if not full.is_file():
                        continue
                    rel = full.relative_to(single).as_posix()
                    size = full.stat().st_size
                    files.append(
                        {
                            "index": len(files),
                            "rel_path": f"{root_name}/{rel}",
                            "size": size,
                            "abs_path": str(full),
                        }
                    )
                    total_bytes += size
            if not files:
                raise ValueError(f"Le dossier '{root_name}' est vide.")
    else:
        is_folder = True
        root_name = f"NetDrop_{len(clean_paths)}_elements"
        for item in clean_paths:
            if item.is_file():
                size = item.stat().st_size
                files.append(
                    {
                        "index": len(files),
                        "rel_path": f"{root_name}/{item.name}",
                        "size": size,
                        "abs_path": str(item),
                    }
                )
                total_bytes += size
            else:
                for root, dirs, filenames in os.walk(item):
                    dirs.sort()
                    filenames.sort()
                    for fname in filenames:
                        full = Path(root) / fname
                        if not full.is_file():
                            continue
                        rel = full.relative_to(item).as_posix()
                        size = full.stat().st_size
                        files.append(
                            {
                                "index": len(files),
                                "rel_path": f"{root_name}/{item.name}/{rel}",
                                "size": size,
                                "abs_path": str(full),
                            }
                        )
                        total_bytes += size
        if not files:
            raise ValueError("Aucun fichier trouvé dans la sélection.")

    return {
        "root_name": root_name,
        "is_folder": is_folder,
        "total_bytes": total_bytes,
        "files": files,
    }


def _strip_abs_paths(manifest: dict[str, Any]) -> dict[str, Any]:
    return {
        "root_name": manifest["root_name"],
        "is_folder": manifest["is_folder"],
        "total_bytes": manifest["total_bytes"],
        "files": [
            {
                "index": f["index"],
                "rel_path": f["rel_path"],
                "size": f["size"],
            }
            for f in manifest["files"]
        ],
    }


def _hash_prefix(path: Path, length: int) -> tuple[hashlib._Hash, int]:
    """Calcule le SHA-256 des `length` premiers octets d'un fichier en streaming."""
    hasher = hashlib.sha256()
    remaining = length
    read_total = 0
    if remaining <= 0 or not path.exists():
        return hasher, 0
    with path.open("rb") as fh:
        while remaining > 0:
            chunk = fh.read(min(FILE_IO_BUFFER_SIZE, remaining))
            if not chunk:
                break
            hasher.update(chunk)
            read_total += len(chunk)
            remaining -= len(chunk)
    return hasher, read_total


@dataclass
class _SpeedTracker:
    """Calcule la vitesse lissée (Mo/s) et le temps restant estimé (ETA)."""

    total_bytes: int
    last_time: float = field(default_factory=time.monotonic)
    last_bytes: int = 0
    ema_bps: float = 0.0
    last_emit: float = 0.0

    def update(self, current_bytes: int, force: bool = False) -> Optional[tuple[float, Optional[float]]]:
        now = time.monotonic()
        dt = now - self.last_time
        if not force and (now - self.last_emit) < PROGRESS_EMIT_INTERVAL:
            return None

        if dt >= 0.05:
            delta_b = max(0, current_bytes - self.last_bytes)
            inst_bps = delta_b / dt
            if self.ema_bps <= 0:
                self.ema_bps = inst_bps
            else:
                self.ema_bps = 0.35 * inst_bps + 0.65 * self.ema_bps
            self.last_time = now
            self.last_bytes = current_bytes

        self.last_emit = now
        speed_mbps = self.ema_bps / (1024 * 1024)
        remaining = max(0, self.total_bytes - current_bytes)
        eta = (remaining / self.ema_bps) if self.ema_bps > 1024 else None
        return speed_mbps, eta


@dataclass
class _OutgoingTransfer:
    transfer_id: str
    peer_id: str
    peer_name: str
    manifest: dict[str, Any]
    target_dir: Optional[str] = None
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    pc: Optional[RTCPeerConnection] = None
    channel: Optional[RTCDataChannel] = None
    answer_queue: asyncio.Queue[dict[str, Any]] = field(default_factory=asyncio.Queue)
    ice_queue: asyncio.Queue[dict[str, Any]] = field(default_factory=asyncio.Queue)
    control_queue: asyncio.Queue[dict[str, Any]] = field(default_factory=asyncio.Queue)
    task: Optional[asyncio.Task[None]] = None
    status: str = "connecting"
    error: str = ""
    cancelled_by: str = ""
    paused: bool = False
    paused_by: str = ""
    resume_event: asyncio.Event = field(default_factory=asyncio.Event)
    pending_resume_offset: Optional[int] = None
    pending_resume_file_index: Optional[int] = None
    pause_started_at: float = 0.0
    total_paused_seconds: float = 0.0
    tracker: _SpeedTracker = field(init=False)
    bytes_transferred: int = 0
    attempt: int = 0
    chunk_size: int = 0
    max_message_size: int = 0
    ice_pair: str = "unknown"
    force_safe_chunk: bool = False
    started_at: float = 0.0
    remote_desc_set: bool = False
    pending_ice: list[Any] = field(default_factory=list)
    local_cand_types: list[str] = field(default_factory=list)
    remote_cand_types: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.tracker = _SpeedTracker(total_bytes=int(self.manifest["total_bytes"]))
        self.resume_event.set()


@dataclass
class _FsSession:
    """Session WebRTC persistante dédiée à l'explorateur de fichiers distant ('netdrop-fs')."""

    transfer_id: str
    peer_id: str
    pc: Optional[RTCPeerConnection] = None
    channel: Optional[RTCDataChannel] = None
    open_event: asyncio.Event = field(default_factory=asyncio.Event)
    closed_event: asyncio.Event = field(default_factory=asyncio.Event)
    answer_queue: asyncio.Queue[dict[str, Any]] = field(default_factory=asyncio.Queue)
    ice_queue: asyncio.Queue[dict[str, Any]] = field(default_factory=asyncio.Queue)
    pending: dict[str, asyncio.Future[dict[str, Any]]] = field(default_factory=dict)
    ice_task: Optional[asyncio.Task[None]] = None

    def is_open(self) -> bool:
        return (
            not self.closed_event.is_set()
            and self.channel is not None
            and self.channel.readyState == "open"
        )

    def fail_all_pending(self, error: Exception) -> None:
        for fut in list(self.pending.values()):
            if not fut.done():
                fut.set_exception(error)
        self.pending.clear()


@dataclass
class _IncomingTransfer:
    transfer_id: str
    peer_id: str
    peer_name: str
    partial_dir: Path
    target_dir: Optional[str] = None
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    pc: Optional[RTCPeerConnection] = None
    channel: Optional[RTCDataChannel] = None
    manifest: Optional[dict[str, Any]] = None
    completed_indices: set[int] = field(default_factory=set)
    completed_bytes: int = 0
    current_file_index: Optional[int] = None
    current_file_handle: Any = None
    current_file_hasher: Any = None
    current_file_written: int = 0
    current_file_expected: int = 0
    done: bool = False
    status: str = "connecting"
    cancelled_by: str = ""
    paused: bool = False
    paused_by: str = ""
    pause_ack_received: bool = False
    awaiting_resume_ack: bool = False
    pause_started_at: float = 0.0
    total_paused_seconds: float = 0.0
    tracker: Optional[_SpeedTracker] = None
    remote_desc_set: bool = False
    pending_ice: list[dict[str, Any]] = field(default_factory=list)
    write_buffer: bytearray = field(default_factory=bytearray)
    started_at: float = 0.0
    chunk_size: int = 0
    max_message_size: int = 0
    ice_pair: str = "unknown"
    local_cand_types: list[str] = field(default_factory=list)
    remote_cand_types: list[str] = field(default_factory=list)

    def flush_write_buffer(self) -> None:
        if not self.write_buffer:
            return
        fh = self.current_file_handle
        hasher = self.current_file_hasher
        if fh is not None and hasher is not None:
            data = bytes(self.write_buffer)
            fh.write(data)
            hasher.update(data)
        self.write_buffer.clear()

    def close_current_file(self) -> None:
        self.flush_write_buffer()
        fh = self.current_file_handle
        if fh is not None:
            try:
                fh.flush()
                fh.close()
            except Exception:
                pass
            self.current_file_handle = None

    def total_received_bytes(self) -> int:
        return self.completed_bytes + self.current_file_written

    def save_state(self) -> None:
        if self.manifest is None:
            return
        self.partial_dir.mkdir(parents=True, exist_ok=True)
        state_path = self.partial_dir / "state.json"
        tmp_path = self.partial_dir / "state.json.tmp"
        state = {
            "transfer_id": self.transfer_id,
            "sender_id": self.peer_id,
            "sender_name": self.peer_name,
            "manifest": self.manifest,
            "completed_indices": sorted(self.completed_indices),
            "target_dir": self.target_dir,
        }
        tmp_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        tmp_path.replace(state_path)

    def load_state(self) -> None:
        state_path = self.partial_dir / "state.json"
        if not state_path.exists():
            return
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
            self.manifest = state.get("manifest")
            self.completed_indices = {int(i) for i in state.get("completed_indices", [])}
            self.target_dir = state.get("target_dir") or None
            self.completed_bytes = 0
            if self.manifest:
                for f in self.manifest.get("files", []):
                    if int(f["index"]) in self.completed_indices:
                        self.completed_bytes += int(f["size"])
        except Exception as exc:
            logger.warning("Impossible de charger state.json pour %s: %s", self.transfer_id, exc)


class P2PEngine:
    """Moteur asynchrone NetDrop fonctionnant dans un thread dédié."""

    def __init__(
        self,
        device_id: str,
        device_name: str,
        signaling_url: str,
        receive_dir: str,
        peers: Optional[list[str]] = None,
        stun_servers: Optional[list[str]] = None,
        auto_disable_vpn: bool = False,
        remote_access_enabled: bool = False,
        remote_allow_delete: bool = False,
        remote_notify_access: bool = True,
        shared_roots: Optional[list[dict[str, str]]] = None,
        remote_allowed_peers: Optional[list[str]] = None,
        enable_lan: bool = True,
        lan_discovery_port: int = LAN_DISCOVERY_PORT,
        lan_http_port: int = LAN_HTTP_PORT,
        nearby_udp_port: int = NEARBY_UDP_PORT,
        app_version: str = "",
        on_event: Optional[EventCallback] = None,
    ) -> None:
        self.device_id = device_id
        self.device_name = device_name
        self.device_type = "pc"
        self.app_version = app_version
        self.signaling_url = signaling_url
        self.receive_dir = Path(receive_dir).expanduser().resolve()
        self.enable_lan = bool(enable_lan)
        self.lan_discovery_port = int(lan_discovery_port)
        self.lan_http_port = int(lan_http_port)
        self.nearby_udp_port = int(nearby_udp_port)
        self._lan: Optional[LanService] = None
        self._nearby: Optional[NearbyDiscoveryService] = None
        self._watched_peers: set[str] = {p for p in (peers or []) if p and p != device_id}
        self._stun_servers: list[str] = list(stun_servers or DEFAULT_STUN_SERVERS)
        self.auto_disable_vpn = bool(auto_disable_vpn)
        self.remote_access_enabled = bool(remote_access_enabled)
        self.remote_allow_delete = bool(remote_allow_delete)
        self.remote_notify_access = bool(remote_notify_access)
        self._shared_roots: list[dict[str, str]] = (
            [dict(r) for r in shared_roots if isinstance(r, dict) and r.get("path")]
            if shared_roots is not None
            else [{"name": "Dossier NetDrop", "path": str(self.receive_dir)}]
        )
        self._remote_allowed_peers: set[str] = {
            p.strip() for p in (remote_allowed_peers or []) if isinstance(p, str) and p.strip()
        }
        self._on_event = on_event

        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._started_event = threading.Event()
        self._stop_event: Optional[asyncio.Event] = None
        self._ws: Optional[ClientConnection] = None
        self._ws_connected = False
        self._ws_reconnect_event: Optional[asyncio.Event] = None
        self._ws_send_lock: Optional[asyncio.Lock] = None
        self._last_pong_event: Optional[asyncio.Event] = None
        self._vpn_lock: Optional[asyncio.Lock] = None
        self._vpn_guard_transfers: set[str] = set()
        self._temporarily_disabled_vpns: list[str] = []

        self._peer_online: dict[str, bool] = {}
        self._peer_names: dict[str, str] = {}
        self._peer_types: dict[str, str] = {}
        self._outgoing: dict[str, _OutgoingTransfer] = {}
        self._incoming: dict[str, _IncomingTransfer] = {}
        self._early_ice: dict[str, list[dict[str, Any]]] = {}
        self._peer_send_queues: dict[str, asyncio.Queue[_OutgoingTransfer]] = {}
        self._peer_send_workers: dict[str, asyncio.Task[None]] = {}
        self._fs_sessions: dict[str, _FsSession] = {}
        self._fs_sessions_by_tid: dict[str, _FsSession] = {}
        self._fs_incoming: dict[str, RTCPeerConnection] = {}
        self._signaling_task: Optional[asyncio.Task[None]] = None

    # ------------------------------------------------------------------
    # API synchrone thread-safe (appelée depuis l'UI CustomTkinter)
    # ------------------------------------------------------------------

    def start(self) -> None:
        """Démarre la boucle asyncio dans un thread daemon."""
        if self._thread is not None and self._thread.is_alive():
            return
        configure_p2p_file_logging()
        self.receive_dir.mkdir(parents=True, exist_ok=True)
        logger.info("Démarrage P2PEngine device_id=%s name=%s stun=%s", self.device_id, self.device_name, self._stun_servers)
        self._started_event.clear()
        self._thread = threading.Thread(target=self._run_loop, name="NetDropP2PEngine", daemon=True)
        self._thread.start()
        self._started_event.wait(timeout=5.0)
        if self.enable_lan and self._lan is None:
            self._lan = LanService(
                device_id=self.device_id,
                device_name=self.device_name,
                device_type=self.device_type,
                receive_dir=self.receive_dir,
                discovery_port=self.lan_discovery_port,
                http_port=self.lan_http_port,
                on_event=self._emit,
                on_peers_changed=self._on_lan_peers_changed,
                authorize_target_dir=self._authorize_lan_target_dir,
            )
            info = self._lan.start()
            self._emit({"type": "lan_info", **info})
            if self._nearby is None:
                self._nearby = NearbyDiscoveryService(
                    device_id=self.device_id,
                    device_name=self.device_name,
                    device_type=self.device_type,
                    app_version=self.app_version,
                    http_port=int(info.get("http_port") or 0),
                    udp_port=self.nearby_udp_port,
                    on_nearby_changed=self._on_nearby_devices_changed,
                    on_udp_peer_found=self._on_nearby_udp_peer_found,
                )
                self._nearby.start()

    def stop(self) -> None:
        """Arrête proprement tous les transferts, le serveur LAN et la signalisation."""
        if self._nearby is not None:
            self._nearby.stop()
            self._nearby = None
        if self._lan is not None:
            self._lan.stop()
            self._lan = None
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        fut = asyncio.run_coroutine_threadsafe(self._shutdown(), loop)
        try:
            fut.result(timeout=6.0)
        except Exception:
            pass
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None

    def update_config(
        self,
        device_name: Optional[str] = None,
        signaling_url: Optional[str] = None,
        receive_dir: Optional[str] = None,
        stun_servers: Optional[list[str]] = None,
        auto_disable_vpn: Optional[bool] = None,
        remote_access_enabled: Optional[bool] = None,
        remote_allow_delete: Optional[bool] = None,
        remote_notify_access: Optional[bool] = None,
        shared_roots: Optional[list[dict[str, str]]] = None,
        remote_allowed_peers: Optional[list[str]] = None,
    ) -> None:
        """Met à jour dynamiquement la configuration du moteur."""
        if receive_dir is not None:
            self.receive_dir = Path(receive_dir).expanduser().resolve()
            self.receive_dir.mkdir(parents=True, exist_ok=True)
        if stun_servers is not None:
            self._stun_servers = list(stun_servers) or list(DEFAULT_STUN_SERVERS)
        if auto_disable_vpn is not None:
            self.auto_disable_vpn = bool(auto_disable_vpn)
        if remote_access_enabled is not None:
            self.remote_access_enabled = bool(remote_access_enabled)
        if remote_allow_delete is not None:
            self.remote_allow_delete = bool(remote_allow_delete)
        if remote_notify_access is not None:
            self.remote_notify_access = bool(remote_notify_access)
        if shared_roots is not None:
            self._shared_roots = [
                dict(r) for r in shared_roots if isinstance(r, dict) and r.get("path")
            ]
        if remote_allowed_peers is not None:
            self._remote_allowed_peers = {
                p.strip() for p in remote_allowed_peers if isinstance(p, str) and p.strip()
            }

        url_changed = signaling_url is not None and signaling_url.strip() != self.signaling_url
        name_changed = device_name is not None and device_name.strip() != self.device_name

        if signaling_url is not None:
            self.signaling_url = signaling_url.strip()
        if device_name is not None:
            self.device_name = device_name.strip()
        if self._lan is not None:
            self._lan.update_config(
                device_name=device_name.strip() if device_name is not None else None,
                receive_dir=self.receive_dir if receive_dir is not None else None,
            )
        if self._nearby is not None and device_name is not None:
            self._nearby.update_identity(device_name=device_name.strip())

        if self._loop and not self._loop.is_closed():
            if url_changed:
                asyncio.run_coroutine_threadsafe(self._force_reconnect_signaling(), self._loop)
            elif name_changed:
                asyncio.run_coroutine_threadsafe(
                    self._send_signaling({"type": "update_name", "name": self.device_name}),
                    self._loop,
                )

    def update_peers(self, peer_ids: list[str], peer_names: Optional[dict[str, str]] = None) -> None:
        """Met à jour la liste des PC appairés surveillés."""
        self._watched_peers = {p.strip() for p in peer_ids if p and p.strip() != self.device_id}
        if peer_names:
            for pid, name in peer_names.items():
                if name:
                    self._peer_names[pid] = name
        if self._loop and not self._loop.is_closed():
            asyncio.run_coroutine_threadsafe(
                self._send_signaling({"type": "update_peers", "peers": sorted(self._watched_peers)}),
                self._loop,
            )

    def send_paths(
        self,
        paths: list[str],
        peer_ids: list[str],
        peer_names: Optional[dict[str, str]] = None,
        target_dir: Optional[str] = None,
    ) -> list[str]:
        """Lance l'envoi simultané (1 vers N) avec file séquentielle par destinataire et ID unique par fichier/dossier."""
        clean_paths: list[str] = []
        seen_paths: set[str] = set()
        for raw in paths:
            if not raw:
                continue
            resolved = str(Path(raw).expanduser().resolve())
            if resolved not in seen_paths:
                seen_paths.add(resolved)
                clean_paths.append(resolved)
        if not clean_paths:
            raise ValueError("Aucun fichier ou dossier sélectionné.")

        manifests = [build_manifest([p]) for p in clean_paths]
        unique_peers = list(dict.fromkeys([p.strip() for p in peer_ids if p and p.strip() != self.device_id]))
        if not unique_peers:
            raise ValueError("Sélectionnez au moins un PC destinataire.")
        if self._loop is None or self._loop.is_closed():
            raise RuntimeError("Le moteur P2P n'est pas démarré.")

        transfer_ids: list[str] = []
        clean_target = target_dir.strip() if isinstance(target_dir, str) and target_dir.strip() else None
        for pid in unique_peers:
            lan_peer = self._lan.get_peer(pid) if self._lan is not None else None
            display_name = (
                (peer_names or {}).get(pid)
                or (lan_peer.device_name if lan_peer is not None else "")
                or self._peer_names.get(pid)
                or pid
            )
            for manifest in manifests:
                tid = uuid.uuid4().hex
                tx = _OutgoingTransfer(
                    transfer_id=tid,
                    peer_id=pid,
                    peer_name=display_name,
                    manifest=manifest,
                    target_dir=clean_target,
                )
                transfer_ids.append(tid)
                if lan_peer is not None:
                    threading.Thread(
                        target=self._run_lan_or_webrtc_transfer,
                        args=(tx, lan_peer),
                        name=f"NetDropLanTX-{tid[:8]}",
                        daemon=True,
                    ).start()
                else:
                    self._loop.call_soon_threadsafe(self._enqueue_outgoing_transfer, tx)
        return transfer_ids

    def _on_lan_peers_changed(self, peers: dict[str, dict[str, Any]]) -> None:
        for pid, info in peers.items():
            name = str(info.get("device_name") or "").strip()
            dtype = str(info.get("device_type") or "").strip().lower()
            if name and pid not in self._peer_names:
                self._peer_names[pid] = name
            if dtype in ("pc", "mobile"):
                self._peer_types[pid] = dtype

    def _authorize_lan_target_dir(self, sender_id: str, raw_target: str) -> tuple[bool, str, Optional[Path]]:
        deny = self._check_fs_authorized(sender_id, require_delete=False)
        if deny:
            return False, deny, None
        try:
            resolved, _ = resolve_shared_path(str(raw_target), self._shared_roots)
            if not resolved.exists() or not resolved.is_dir():
                return False, "Le dossier cible distant n'existe pas.", None
            return True, "", resolved
        except PermissionError as exc:
            return False, str(exc), None

    def _run_lan_or_webrtc_transfer(self, tx: _OutgoingTransfer, lan_peer: LanPeer) -> None:
        assert self._lan is not None
        try:
            res = self._lan.send_manifest_sync(
                manifest=tx.manifest,
                peer=lan_peer,
                transfer_id=tx.transfer_id,
                target_dir=tx.target_dir,
            )
            if res.get("ok") or res.get("cancelled"):
                return
        except Exception as exc:
            logger.warning("Échec transfert LAN direct vers %s (%s:%d): %s", tx.peer_id, lan_peer.ip, lan_peer.http_port, exc)
            if self._ws_connected and self._loop is not None and not self._loop.is_closed() and not tx.cancel_event.is_set():
                logger.info("Bascule automatique vers WebRTC Internet pour %s", tx.peer_id)
                self._loop.call_soon_threadsafe(self._enqueue_outgoing_transfer, tx)
                return
            self._emit(
                {
                    "type": "transfer_progress",
                    "transfer_id": tx.transfer_id,
                    "direction": "send",
                    "peer_id": tx.peer_id,
                    "peer_name": tx.peer_name,
                    "item_name": tx.manifest["root_name"],
                    "is_folder": tx.manifest["is_folder"],
                    "total_bytes": int(tx.manifest["total_bytes"]),
                    "transferred_bytes": 0,
                    "progress": 0.0,
                    "speed_mbps": 0.0,
                    "eta_seconds": None,
                    "status": "failed",
                    "error": f"Échec transfert local : {exc}",
                    "transport": "lan_http",
                }
            )

    def _on_nearby_devices_changed(self, devices: dict[str, dict[str, Any]]) -> None:
        for pid, info in devices.items():
            name = str(info.get("name") or "").strip()
            dtype = str(info.get("type") or "").strip().lower()
            if name and pid not in self._peer_names:
                self._peer_names[pid] = name
            if dtype in ("pc", "mobile"):
                self._peer_types[pid] = dtype
        self._emit({"type": "nearby_devices_updated", "devices": devices})

    def _on_nearby_udp_peer_found(self, pid: str, name: str, dtype: str, ip: str, http_port: int) -> None:
        if self._lan is not None and self._lan.discovery is not None and http_port > 0:
            self._lan.discovery.register_peer(
                LanPeer(
                    device_id=pid,
                    device_name=name,
                    device_type=dtype,
                    ip=ip,
                    http_port=http_port,
                )
            )

    def scan_nearby(self) -> dict[str, dict[str, Any]]:
        """Lance immédiatement un scan UDP 47892 + une demande de pairs sur la même IP publique."""
        if self._nearby is not None:
            self._nearby.scan_now()
        if self._lan is not None and self._lan.discovery is not None:
            self._lan.discovery.send_discover_probe()
        if self._loop is not None and not self._loop.is_closed() and self._ws_connected:
            asyncio.run_coroutine_threadsafe(
                self._send_signaling({"type": "scan_nearby"}),
                self._loop,
            )
        return self.get_nearby_devices()

    def get_nearby_devices(self) -> dict[str, dict[str, Any]]:
        return self._nearby.get_nearby_devices() if self._nearby is not None else {}

    def get_lan_peers(self) -> dict[str, dict[str, Any]]:
        return self._lan.get_peers() if self._lan is not None else {}

    def get_lan_info(self) -> dict[str, Any]:
        if self._lan is not None:
            return self._lan.get_lan_info()
        return {"lan_ip": "", "ips": [], "http_port": 0, "discovery_port": self.lan_discovery_port, "discovery_active": False}

    def is_peer_reachable_lan(self, peer_id: str) -> bool:
        return bool(self._lan is not None and self._lan.get_peer(peer_id) is not None)

    def ping_and_register_lan_peer(self, ip: str, port: int = LAN_HTTP_PORT) -> Optional[dict[str, Any]]:
        if self._lan is None:
            return None
        peer = self._lan.register_manual_peer(ip, port=port)
        return peer.to_dict() if peer is not None else None

    def fs_request(
        self,
        peer_id: str,
        action: str,
        payload: Optional[dict[str, Any]] = None,
        timeout: float = 20.0,
    ) -> dict[str, Any]:
        """Exécute une requête JSON d'exploration distante 100% P2P via le DataChannel 'netdrop-fs'."""
        if self._loop is None or self._loop.is_closed():
            raise RuntimeError("Le moteur P2P n'est pas démarré.")
        clean_peer = peer_id.strip()
        if not clean_peer:
            raise ValueError("Aucun PC distant sélectionné.")
        fut = asyncio.run_coroutine_threadsafe(
            self._fs_request_async(clean_peer, action, payload or {}, timeout),
            self._loop,
        )
        return fut.result(timeout=timeout + 10.0)

    def has_active_transfers(self) -> bool:
        """Retourne True si au moins un transfert sortant ou entrant est en cours ou en attente (WebRTC ou LAN)."""
        lan_active = self._lan.has_active_transfers() if self._lan is not None else False
        return bool(self._outgoing or self._incoming or lan_active)

    def cancel_transfer(self, transfer_id: str) -> None:
        """Annule un transfert sortant ou entrant (LAN HTTP ou WebRTC)."""
        if self._lan is not None and self._lan.cancel_transfer(transfer_id):
            return
        if self._loop and not self._loop.is_closed():
            asyncio.run_coroutine_threadsafe(self._cancel_transfer_async(transfer_id), self._loop)

    def pause_transfer(self, transfer_id: str) -> None:
        """Met en pause un transfert sortant ou entrant (LAN HTTP ou WebRTC) sans couper l'appairage."""
        if self._lan is not None and hasattr(self._lan, "pause_transfer") and self._lan.pause_transfer(transfer_id):
            return
        if self._loop and not self._loop.is_closed():
            asyncio.run_coroutine_threadsafe(self._pause_transfer_async(transfer_id), self._loop)

    def resume_transfer(self, transfer_id: str) -> None:
        """Reprend un transfert mis en pause (LAN HTTP ou WebRTC) exactement à l'offset reçu."""
        if self._lan is not None and hasattr(self._lan, "resume_transfer") and self._lan.resume_transfer(transfer_id):
            return
        if self._loop and not self._loop.is_closed():
            asyncio.run_coroutine_threadsafe(self._resume_transfer_async(transfer_id), self._loop)

    def cancel_all_transfers(self) -> int:
        """Annule tous les transferts actifs ou en file (LAN HTTP et WebRTC) sans couper l'appairage."""
        count = 0
        if self._lan is not None and hasattr(self._lan, "cancel_all_transfers"):
            count += int(self._lan.cancel_all_transfers() or 0)
        tids = list(dict.fromkeys(list(self._outgoing.keys()) + list(self._incoming.keys())))
        count += len(tids)
        if self._loop and not self._loop.is_closed():
            for tid in tids:
                asyncio.run_coroutine_threadsafe(self._cancel_transfer_async(tid), self._loop)
        return count

    def is_peer_online(self, peer_id: str) -> bool:
        return bool(self._peer_online.get(peer_id, False))

    def detect_active_vpn(self) -> list[dict[str, str]]:
        """Inspecte les interfaces réseau actives et retourne les VPN détectés."""
        return detect_active_vpn_adapters()

    # ------------------------------------------------------------------
    # Boucle événementielle & utilitaires internes
    # ------------------------------------------------------------------

    def _emit(self, event: dict[str, Any]) -> None:
        if self._on_event is None:
            return
        try:
            self._on_event(event)
        except Exception as exc:
            logger.debug("Erreur dans callback UI: %s", exc)

    def _run_loop(self) -> None:
        # SelectorEventLoop évite la surcharge IOCP par datagramme UDP (1160 o) sur Windows avec aiortc.
        loop = asyncio.SelectorEventLoop() if sys.platform == "win32" else asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop

        def _exc_handler(current_loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
            exc = context.get("exception")
            # Sur Windows, les sockets UDP STUN/ICE peuvent lever WinError 10054 (bruit sans gravité).
            if sys.platform == "win32" and isinstance(exc, ConnectionResetError):
                if getattr(exc, "winerror", None) == 10054:
                    return
            current_loop.default_exception_handler(context)

        loop.set_exception_handler(_exc_handler)
        self._stop_event = asyncio.Event()
        self._ws_reconnect_event = asyncio.Event()
        self._ws_send_lock = asyncio.Lock()
        self._last_pong_event = asyncio.Event()
        self._vpn_lock = asyncio.Lock()
        self._signaling_task = loop.create_task(self._signaling_loop())
        self._started_event.set()

        try:
            loop.run_until_complete(self._stop_event.wait())
        finally:
            pending = asyncio.all_tasks(loop)
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            loop.run_until_complete(loop.shutdown_asyncgens())
            loop.close()

    async def _shutdown(self) -> None:
        try:
            for tid in list(self._outgoing.keys()):
                await self._cancel_transfer_async(tid, notify_peer=False)
            for worker in list(self._peer_send_workers.values()):
                worker.cancel()
            self._peer_send_workers.clear()
            self._peer_send_queues.clear()
            for tid in list(self._incoming.keys()):
                inc = self._incoming.pop(tid, None)
                if inc is not None:
                    inc.cancel_event.set()
                    inc.close_current_file()
                    await self._close_pc(inc.pc)

            for session in list(self._fs_sessions.values()):
                session.fail_all_pending(ConnectionError("NetDrop fermé."))
                if session.ice_task is not None:
                    session.ice_task.cancel()
                await self._close_pc(session.pc)
            self._fs_sessions.clear()
            self._fs_sessions_by_tid.clear()

            for fs_tid in list(self._fs_incoming.keys()):
                pc = self._fs_incoming.pop(fs_tid, None)
                await self._close_pc(pc)

            if self._signaling_task is not None:
                self._signaling_task.cancel()
                try:
                    await self._signaling_task
                except (asyncio.CancelledError, Exception):
                    pass
            if self._ws is not None:
                try:
                    await self._ws.close()
                except Exception:
                    pass
                self._ws = None
        finally:
            await self._restore_all_paused_vpns()
            if self._stop_event is not None:
                self._stop_event.set()

    async def _acquire_vpn_pause(self, transfer_id: str) -> None:
        """Désactive temporairement les cartes VPN actives si l'option avancée est activée."""
        if not self.auto_disable_vpn:
            return
        if self._vpn_lock is None:
            self._vpn_lock = asyncio.Lock()

        async with self._vpn_lock:
            if transfer_id in self._vpn_guard_transfers:
                return
            self._vpn_guard_transfers.add(transfer_id)
            if self._temporarily_disabled_vpns:
                return

            try:
                adapters = await asyncio.to_thread(detect_active_vpn_adapters)
                names = [a["name"] for a in adapters if a.get("name")]
                if not names:
                    return

                disabled, errors = await asyncio.to_thread(disable_vpn_adapters, names)
                if disabled:
                    for name in disabled:
                        if name not in self._temporarily_disabled_vpns:
                            self._temporarily_disabled_vpns.append(name)
                    self._emit(
                        {
                            "type": "vpn_notice",
                            "level": "info",
                            "message": f"VPN temporairement mis en pause pendant le transfert : {', '.join(disabled)}.",
                        }
                    )
                if errors:
                    logger.warning("Impossible de désactiver le(s) VPN: %s", "; ".join(errors))
                    self._emit(
                        {
                            "type": "vpn_notice",
                            "level": "warning",
                            "message": f"Désactivation VPN impossible (droits/antivirus) : {'; '.join(errors)}",
                        }
                    )
            except Exception as exc:
                logger.warning("Erreur lors de la mise en pause VPN: %s", exc)
                self._emit(
                    {
                        "type": "vpn_notice",
                        "level": "warning",
                        "message": f"Erreur lors de la mise en pause VPN : {exc}",
                    }
                )

    async def _release_vpn_pause(self, transfer_id: str) -> None:
        """Réactive automatiquement les cartes VPN lorsque le dernier transfert protégé se termine."""
        if self._vpn_lock is None:
            return
        async with self._vpn_lock:
            self._vpn_guard_transfers.discard(transfer_id)
            if self._vpn_guard_transfers or not self._temporarily_disabled_vpns:
                return
            to_restore = list(self._temporarily_disabled_vpns)
            self._temporarily_disabled_vpns.clear()

        await self._restore_vpn_list(to_restore)

    async def _restore_all_paused_vpns(self) -> None:
        """Réactive immédiatement toutes les cartes VPN mises en pause (ex: fermeture de l'app)."""
        if self._vpn_lock is None:
            to_restore = list(self._temporarily_disabled_vpns)
            self._temporarily_disabled_vpns.clear()
            self._vpn_guard_transfers.clear()
        else:
            async with self._vpn_lock:
                to_restore = list(self._temporarily_disabled_vpns)
                self._temporarily_disabled_vpns.clear()
                self._vpn_guard_transfers.clear()

        if to_restore:
            await self._restore_vpn_list(to_restore)

    async def _restore_vpn_list(self, adapter_names: list[str]) -> None:
        try:
            restored, errors = await asyncio.to_thread(enable_vpn_adapters, adapter_names)
            if restored:
                self._emit(
                    {
                        "type": "vpn_notice",
                        "level": "success",
                        "message": f"Carte(s) VPN réactivée(s) automatiquement : {', '.join(restored)}.",
                    }
                )
            if errors:
                logger.warning("Impossible de réactiver le(s) VPN: %s", "; ".join(errors))
                self._emit(
                    {
                        "type": "vpn_notice",
                        "level": "error",
                        "message": f"Réactivation VPN impossible : {'; '.join(errors)}. Réactivez-le manuellement.",
                    }
                )
        except Exception as exc:
            logger.warning("Erreur lors de la réactivation VPN: %s", exc)
            self._emit(
                {
                    "type": "vpn_notice",
                    "level": "error",
                    "message": f"Erreur lors de la réactivation VPN : {exc}",
                }
            )

    def _build_rtc_config(self) -> RTCConfiguration:
        ice_servers = [RTCIceServer(urls=url) for url in self._stun_servers if url.strip()]
        if not ice_servers:
            ice_servers = [RTCIceServer(urls=DEFAULT_STUN_SERVERS[0])]
        return RTCConfiguration(iceServers=ice_servers)

    @staticmethod
    async def _close_pc(pc: Optional[RTCPeerConnection]) -> None:
        if pc is not None:
            try:
                await asyncio.wait_for(pc.close(), timeout=2.5)
            except Exception:
                pass

    @staticmethod
    def _serialize_candidate(candidate: RTCIceCandidate) -> dict[str, Any]:
        return {
            "candidate": candidate_to_sdp(candidate),
            "sdpMid": candidate.sdpMid,
            "sdpMLineIndex": candidate.sdpMLineIndex,
        }

    @staticmethod
    def _deserialize_candidate(payload: Any) -> Optional[RTCIceCandidate]:
        """Parse un candidat ICE reçu sous forme de dict JSON ou de chaîne SDP brute."""
        sdp_cand: Any = None
        sdp_mid: Any = None
        sdp_mline_index: Any = None
        if isinstance(payload, str):
            sdp_cand = payload
        elif isinstance(payload, dict):
            sdp_cand = payload.get("candidate")
            sdp_mid = payload.get("sdpMid")
            sdp_mline_index = payload.get("sdpMLineIndex")
        else:
            return None
        if not sdp_cand:
            return None
        cleaned = re.sub(r"^candidate:\s*", "", str(sdp_cand).strip(), flags=re.IGNORECASE)
        if not cleaned:
            return None
        try:
            cand = candidate_from_sdp(cleaned)
            if sdp_mid is None and sdp_mline_index is None:
                cand.sdpMid = "0"
                cand.sdpMLineIndex = 0
            else:
                cand.sdpMid = sdp_mid
                cand.sdpMLineIndex = sdp_mline_index
            return cand
        except Exception as exc:
            logger.debug("Candidat ICE ignoré (%s): %s", sdp_cand, exc)
            return None

    @classmethod
    async def _apply_ice_payload(cls, pc: RTCPeerConnection, payload: Any) -> None:
        # Ignorer proprement les candidats vides (end-of-candidates) pour ne pas faire échouer
        # aioice prématurément avant l'arrivée des paquets STUN/prflx locaux sur Wi-Fi/LAN.
        if isinstance(payload, dict):
            raw_cand = payload.get("candidate")
            if raw_cand == "" or (raw_cand is None and payload.get("endOfCandidates")):
                logger.debug("Signal end-of-candidates ignoré pour préserver les vérifications prflx.")
                return
        elif isinstance(payload, str) and not payload.strip():
            return
        cand = cls._deserialize_candidate(payload)
        if cand is not None:
            try:
                await pc.addIceCandidate(cand)
            except Exception as exc:
                logger.debug("Erreur addIceCandidate: %s", exc)

    # ------------------------------------------------------------------
    # Signalisation WebSocket
    # ------------------------------------------------------------------

    async def _force_reconnect_signaling(self) -> None:
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
        if self._ws_reconnect_event is not None:
            self._ws_reconnect_event.set()

    async def _send_signaling(self, message: dict[str, Any]) -> bool:
        ws = self._ws
        if ws is None or not self._ws_connected or self._ws_send_lock is None:
            return False
        async with self._ws_send_lock:
            try:
                await ws.send(json.dumps(message, ensure_ascii=False))
                return True
            except Exception as exc:
                logger.debug("Échec envoi signalisation: %s", exc)
                return False

    async def _signaling_heartbeat(self, ws: ClientConnection) -> None:
        """Envoie un ping applicatif léger pour maintenir la connexion cloud (ex: Render) active."""
        while self._stop_event is not None and not self._stop_event.is_set() and self._ws is ws:
            await asyncio.sleep(SIGNALING_PING_INTERVAL)
            if self._ws is not ws or not self._ws_connected:
                break
            if self._last_pong_event is not None:
                self._last_pong_event.clear()
            sent = await self._send_signaling({"type": "ping"})
            if not sent:
                break
            if self._last_pong_event is not None:
                try:
                    await asyncio.wait_for(self._last_pong_event.wait(), timeout=SIGNALING_PONG_TIMEOUT)
                except asyncio.TimeoutError:
                    logger.warning("Aucun pong reçu du serveur de signalisation, reconnexion...")
                    try:
                        await ws.close()
                    except Exception:
                        pass
                    break

    async def _signaling_loop(self) -> None:
        backoff = 1.0
        reconnecting = False
        while self._stop_event is not None and not self._stop_event.is_set():
            status = "reconnecting" if reconnecting else "connecting"
            self._emit({"type": "signaling_status", "status": status})
            heartbeat_task: Optional[asyncio.Task[None]] = None
            try:
                async with connect(
                    self.signaling_url,
                    ping_interval=20,
                    ping_timeout=20,
                    max_size=2**20,
                    open_timeout=25,
                ) as ws:
                    self._ws = ws
                    self._ws_connected = True
                    backoff = 1.0
                    reconnecting = False
                    if self._last_pong_event is not None:
                        self._last_pong_event.set()

                    http_port_val = int(self._lan.http_server.bound_port) if self._lan is not None else 0
                    await self._send_signaling(
                        {
                            "type": "register",
                            "peer_id": self.device_id,
                            "name": self.device_name,
                            "device_type": self.device_type,
                            "version": self.app_version,
                            "http_port": http_port_val,
                            "peers": sorted(self._watched_peers),
                        }
                    )
                    self._emit({"type": "signaling_status", "status": "connected"})
                    heartbeat_task = asyncio.create_task(self._signaling_heartbeat(ws))

                    async for raw in ws:
                        if not isinstance(raw, str):
                            continue
                        try:
                            msg = json.loads(raw)
                        except json.JSONDecodeError:
                            continue
                        await self._handle_signaling_message(msg)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning("Connexion au relais interrompue: %s", exc)
            finally:
                if heartbeat_task is not None:
                    heartbeat_task.cancel()
                    try:
                        await heartbeat_task
                    except (asyncio.CancelledError, Exception):
                        pass
                self._ws = None
                self._ws_connected = False
                for pid in list(self._peer_online.keys()):
                    self._peer_online[pid] = False
                self._emit({"type": "signaling_status", "status": "disconnected"})
                self._emit({"type": "presence_reset"})
                if self._nearby is not None:
                    self._nearby.clear_signaling_nearby()

            if self._stop_event.is_set():
                break

            reconnecting = True
            if self._ws_reconnect_event is not None:
                self._ws_reconnect_event.clear()
                try:
                    await asyncio.wait_for(self._ws_reconnect_event.wait(), timeout=backoff)
                    backoff = 1.0
                except asyncio.TimeoutError:
                    backoff = min(backoff * 1.6, 15.0)

    async def _handle_signaling_message(self, msg: dict[str, Any]) -> None:
        mtype = msg.get("type")

        if mtype == "pong":
            if self._last_pong_event is not None:
                self._last_pong_event.set()
            return

        if mtype == "nearby_peers":
            peers_list = msg.get("peers") or []
            if isinstance(peers_list, list):
                if self._nearby is not None:
                    self._nearby.update_signaling_nearby(peers_list)
                else:
                    fallback_map: dict[str, dict[str, Any]] = {}
                    for item in peers_list:
                        if isinstance(item, dict) and item.get("id"):
                            pid_item = str(item["id"]).strip()
                            if pid_item and pid_item != self.device_id:
                                fallback_map[pid_item] = {
                                    "id": pid_item,
                                    "name": str(item.get("name") or pid_item),
                                    "type": "mobile" if str(item.get("type") or "").lower() == "mobile" else "pc",
                                    "version": str(item.get("version") or ""),
                                    "ip": "",
                                    "http_port": int(item.get("http_port") or 0),
                                    "source": "same_ip",
                                }
                    self._emit({"type": "nearby_devices_updated", "devices": fallback_map})
            return

        if mtype == "presence_snapshot":
            statuses = msg.get("statuses") or {}
            normalized: dict[str, dict[str, Any]] = {}
            for pid, info in statuses.items():
                online = bool(info.get("online", False))
                name = str(info.get("name") or "")
                dtype = str(info.get("device_type") or "").strip().lower()
                self._peer_online[pid] = online
                if name:
                    self._peer_names[pid] = name
                if dtype in ("pc", "mobile"):
                    self._peer_types[pid] = dtype
                normalized[pid] = {"online": online, "name": name, "device_type": dtype}
            self._emit({"type": "presence_snapshot", "statuses": normalized})
            return

        if mtype == "presence":
            pid = str(msg.get("peer_id") or "")
            online = bool(msg.get("online", False))
            name = str(msg.get("name") or "")
            dtype = str(msg.get("device_type") or "").strip().lower()
            if pid:
                self._peer_online[pid] = online
                if name:
                    self._peer_names[pid] = name
                if dtype in ("pc", "mobile"):
                    self._peer_types[pid] = dtype
                self._emit(
                    {
                        "type": "presence",
                        "peer_id": pid,
                        "name": name,
                        "device_type": dtype,
                        "online": online,
                    }
                )
            return

        if mtype == "offer":
            asyncio.create_task(self._handle_incoming_offer(msg))
            return

        if mtype == "answer":
            tid = str(msg.get("transfer_id") or "")
            if tid.startswith("fs:"):
                fs_session = self._fs_sessions_by_tid.get(tid)
                if fs_session is not None:
                    await fs_session.answer_queue.put(msg)
                return
            tx = self._outgoing.get(tid)
            if tx is not None:
                await tx.answer_queue.put(msg)
            return

        if mtype in ("ice_candidate", "ice-candidate", "candidate"):
            tid = str(msg.get("transfer_id") or "")
            payload = msg.get("payload")
            if payload is None:
                payload = msg.get("candidate") if "candidate" in msg else {}
            if tid.startswith("fs:"):
                fs_session = self._fs_sessions_by_tid.get(tid)
                if fs_session is not None:
                    await fs_session.ice_queue.put(payload)
                    return
                fs_pc = self._fs_incoming.get(tid)
                if fs_pc is not None and getattr(fs_pc, "remoteDescription", None) is not None:
                    await self._apply_ice_payload(fs_pc, payload)
                else:
                    early = self._early_ice.setdefault(tid, [])
                    if len(early) < 64:
                        early.append(payload)
                return
            tx = self._outgoing.get(tid)
            if tx is not None:
                if tx.pc is not None and tx.remote_desc_set:
                    await tx.ice_queue.put(payload)
                elif len(tx.pending_ice) < 64:
                    tx.pending_ice.append(payload)
                return
            inc = self._incoming.get(tid)
            if inc is not None:
                cand_obj = self._deserialize_candidate(payload)
                if cand_obj is not None:
                    inc.remote_cand_types.append(classify_candidate_type(candidate_to_sdp(cand_obj)))
                if inc.pc is not None and inc.remote_desc_set:
                    await self._apply_ice_payload(inc.pc, payload)
                elif len(inc.pending_ice) < 64:
                    inc.pending_ice.append(payload)
                return
            # Candidat trickle reçu juste avant l'offre SDP -> tampon temporaire
            early = self._early_ice.setdefault(tid, [])
            if len(early) < 64:
                early.append(payload)
            return

        if mtype in ("cancel", "transfer_cancel"):
            tid = str(msg.get("transfer_id") or "")
            await self._handle_remote_cancel(tid)
            return

        if mtype == "transfer_pause":
            tid = str(msg.get("transfer_id") or "")
            await self._handle_remote_pause(tid)
            return

        if mtype == "transfer_resume":
            tid = str(msg.get("transfer_id") or "")
            payload = msg.get("payload") if isinstance(msg.get("payload"), dict) else {}
            raw_bytes = msg.get("bytes_received") if "bytes_received" in msg else payload.get("bytes_received")
            raw_idx = msg.get("file_index") if "file_index" in msg else payload.get("file_index")
            await self._handle_remote_resume(tid, bytes_received=raw_bytes, file_index=raw_idx)
            return

        if mtype == "error":
            code = msg.get("code")
            tid = str(msg.get("transfer_id") or "")
            if code == "peer_offline":
                if tid.startswith("fs:"):
                    fs_session = self._fs_sessions_by_tid.get(tid)
                    if fs_session is not None:
                        await fs_session.answer_queue.put({"error": msg.get("message") or "PC distant hors ligne."})
                    return
                if tid in self._outgoing:
                    tx = self._outgoing[tid]
                    await tx.answer_queue.put({"error": msg.get("message") or "Destinataire hors ligne."})
            return

    # ------------------------------------------------------------------
    # Côté Expéditeur (1 vers N)
    # ------------------------------------------------------------------

    def _enqueue_outgoing_transfer(self, tx: _OutgoingTransfer) -> None:
        self._outgoing[tx.transfer_id] = tx
        queue = self._peer_send_queues.get(tx.peer_id)
        worker = self._peer_send_workers.get(tx.peer_id)
        worker_alive = worker is not None and not worker.done()
        already_busy = worker_alive and (queue is not None and not queue.empty() or any(
            other.peer_id == tx.peer_id and other.transfer_id != tx.transfer_id
            for other in self._outgoing.values()
        ))
        initial_status = "queued" if already_busy else "connecting"
        tx.status = initial_status

        self._emit_transfer_progress(
            transfer_id=tx.transfer_id,
            direction="send",
            peer_id=tx.peer_id,
            peer_name=tx.peer_name,
            item_name=tx.manifest["root_name"],
            is_folder=tx.manifest["is_folder"],
            total_bytes=tx.manifest["total_bytes"],
            transferred_bytes=0,
            speed_mbps=0.0,
            eta_seconds=None,
            status=initial_status,
        )

        if queue is None:
            queue = asyncio.Queue()
            self._peer_send_queues[tx.peer_id] = queue
        queue.put_nowait(tx)

        if not worker_alive:
            self._peer_send_workers[tx.peer_id] = asyncio.create_task(self._peer_send_worker(tx.peer_id))

    async def _peer_send_worker(self, peer_id: str) -> None:
        """Exécute les transferts d'un même destinataire séquentiellement avec isolation des erreurs."""
        queue = self._peer_send_queues.get(peer_id)
        if queue is None:
            return
        try:
            while True:
                try:
                    tx = queue.get_nowait()
                except asyncio.QueueEmpty:
                    break

                if tx.cancel_event.is_set() or tx.transfer_id not in self._outgoing:
                    continue

                tx.status = "connecting"
                self._emit_transfer_progress(
                    transfer_id=tx.transfer_id,
                    direction="send",
                    peer_id=tx.peer_id,
                    peer_name=tx.peer_name,
                    item_name=tx.manifest["root_name"],
                    is_folder=tx.manifest["is_folder"],
                    total_bytes=int(tx.manifest["total_bytes"]),
                    transferred_bytes=0,
                    speed_mbps=0.0,
                    eta_seconds=None,
                    status="connecting",
                )

                task = asyncio.create_task(self._run_outgoing_transfer(tx))
                tx.task = task
                try:
                    await task
                except asyncio.CancelledError:
                    # Si l'arrêt global ferme le worker, propager ; si seul ce transfert est annulé, continuer la file.
                    if self._stop_event is not None and self._stop_event.is_set():
                        raise
                    if not tx.cancel_event.is_set():
                        raise
                except Exception as exc:
                    logger.warning("Transfert %s échoué (la file continue): %s", tx.transfer_id, exc)
                finally:
                    tx.task = None
        finally:
            self._peer_send_workers.pop(peer_id, None)
            if queue.empty():
                self._peer_send_queues.pop(peer_id, None)
            elif self._stop_event is None or not self._stop_event.is_set():
                # Si un élément est arrivé juste à la sortie du worker, relancer immédiatement.
                self._peer_send_workers[peer_id] = asyncio.create_task(self._peer_send_worker(peer_id))

    async def _run_outgoing_transfer(self, tx: _OutgoingTransfer) -> None:
        total_bytes = int(tx.manifest["total_bytes"])
        attempt = 0

        try:
            await self._acquire_vpn_pause(tx.transfer_id)
            while not tx.cancel_event.is_set():
                attempt += 1
                tx.attempt = attempt
                try:
                    await self._execute_outgoing_attempt(tx)
                    # Terminé avec succès !
                    tx.status = "completed"
                    tx.bytes_transferred = total_bytes
                    duration_s = max(0.001, time.monotonic() - (tx.started_at or time.monotonic()))
                    avg_speed_mbps = (total_bytes / (1024 * 1024)) / duration_s
                    logger.info(
                        "Transfert terminé (send -> %s): %s (%.2f Mo) en %.2fs — débit moyen %.2f Mo/s (ICE=%s, chunk_size=%d o, maxMessageSize=%d o)",
                        tx.peer_name,
                        tx.manifest["root_name"],
                        total_bytes / (1024 * 1024),
                        duration_s,
                        avg_speed_mbps,
                        tx.ice_pair,
                        tx.chunk_size,
                        tx.max_message_size,
                    )
                    self._emit_transfer_progress(
                        transfer_id=tx.transfer_id,
                        direction="send",
                        peer_id=tx.peer_id,
                        peer_name=tx.peer_name,
                        item_name=tx.manifest["root_name"],
                        is_folder=tx.manifest["is_folder"],
                        total_bytes=total_bytes,
                        transferred_bytes=total_bytes,
                        speed_mbps=avg_speed_mbps,
                        eta_seconds=0.0,
                        status="completed",
                        duration_seconds=round(duration_s, 3),
                        avg_speed_mbps=round(avg_speed_mbps, 2),
                        chunk_size=tx.chunk_size,
                    )
                    self._emit(
                        {
                            "type": "transfer_completed",
                            "transfer_id": tx.transfer_id,
                            "direction": "send",
                            "peer_id": tx.peer_id,
                            "peer_name": tx.peer_name,
                            "item_name": tx.manifest["root_name"],
                            "total_bytes": total_bytes,
                            "duration_seconds": round(duration_s, 3),
                            "avg_speed_mbps": round(avg_speed_mbps, 2),
                            "chunk_size": tx.chunk_size,
                            "max_message_size": tx.max_message_size,
                            "ice_pair": tx.ice_pair,
                        }
                    )
                    return

                except asyncio.CancelledError:
                    raise
                except _FatalTransferError as exc:
                    if tx.cancel_event.is_set():
                        break
                    tx.status = "failed"
                    tx.error = str(exc)
                    self._emit_transfer_progress(
                        transfer_id=tx.transfer_id,
                        direction="send",
                        peer_id=tx.peer_id,
                        peer_name=tx.peer_name,
                        item_name=tx.manifest["root_name"],
                        is_folder=tx.manifest["is_folder"],
                        total_bytes=total_bytes,
                        transferred_bytes=tx.bytes_transferred,
                        speed_mbps=0.0,
                        eta_seconds=None,
                        status="failed",
                        error=tx.error,
                    )
                    return
                except Exception as exc:
                    if tx.cancel_event.is_set():
                        break
                    logger.warning(
                        "Coupure sur le transfert %s (tentative %d/%d): %r",
                        tx.transfer_id,
                        attempt,
                        MAX_RECONNECT_ATTEMPTS,
                        exc,
                    )
                    err_low = str(exc).lower()
                    if (
                        self._peer_types.get(tx.peer_id) == "mobile"
                        and tx.chunk_size > SAFE_FALLBACK_CHUNK_SIZE
                        and ("sctp" in err_low or "message" in err_low or "datachannel" in err_low)
                    ):
                        tx.force_safe_chunk = True
                        logger.warning(
                            "Repli automatique chunk_size=%d o pour le pair mobile %s",
                            SAFE_FALLBACK_CHUNK_SIZE,
                            tx.peer_id,
                        )
                    await self._close_pc(tx.pc)
                    tx.pc = None
                    tx.channel = None

                    if attempt >= MAX_RECONNECT_ATTEMPTS:
                        tx.status = "failed"
                        tx.error = f"Connexion perdue après {MAX_RECONNECT_ATTEMPTS} tentatives : {exc}"
                        self._emit_transfer_progress(
                            transfer_id=tx.transfer_id,
                            direction="send",
                            peer_id=tx.peer_id,
                            peer_name=tx.peer_name,
                            item_name=tx.manifest["root_name"],
                            is_folder=tx.manifest["is_folder"],
                            total_bytes=total_bytes,
                            transferred_bytes=tx.bytes_transferred,
                            speed_mbps=0.0,
                            eta_seconds=None,
                            status="failed",
                            error=tx.error,
                        )
                        return

                    tx.status = "reconnecting"
                    delay = min(2.0 * attempt, 10.0)
                    self._emit_transfer_progress(
                        transfer_id=tx.transfer_id,
                        direction="send",
                        peer_id=tx.peer_id,
                        peer_name=tx.peer_name,
                        item_name=tx.manifest["root_name"],
                        is_folder=tx.manifest["is_folder"],
                        total_bytes=total_bytes,
                        transferred_bytes=tx.bytes_transferred,
                        speed_mbps=0.0,
                        eta_seconds=None,
                        status="reconnecting",
                        error=f"Reconnexion ({attempt}/{MAX_RECONNECT_ATTEMPTS})...",
                    )
                    try:
                        await asyncio.wait_for(tx.cancel_event.wait(), timeout=delay)
                    except asyncio.TimeoutError:
                        pass

            # Sortie par annulation
            tx.status = "cancelled"
            self._emit_transfer_progress(
                transfer_id=tx.transfer_id,
                direction="send",
                peer_id=tx.peer_id,
                peer_name=tx.peer_name,
                item_name=tx.manifest["root_name"],
                is_folder=tx.manifest["is_folder"],
                total_bytes=total_bytes,
                transferred_bytes=tx.bytes_transferred,
                speed_mbps=0.0,
                eta_seconds=None,
                status="cancelled",
                cancelled_by=tx.cancelled_by or "local",
            )
        except asyncio.CancelledError:
            tx.status = "cancelled"
            self._emit_transfer_progress(
                transfer_id=tx.transfer_id,
                direction="send",
                peer_id=tx.peer_id,
                peer_name=tx.peer_name,
                item_name=tx.manifest["root_name"],
                is_folder=tx.manifest["is_folder"],
                total_bytes=total_bytes,
                transferred_bytes=tx.bytes_transferred,
                speed_mbps=0.0,
                eta_seconds=None,
                status="cancelled",
                cancelled_by=tx.cancelled_by or "local",
            )
        finally:
            await self._close_pc(tx.pc)
            tx.pc = None
            tx.channel = None
            self._outgoing.pop(tx.transfer_id, None)
            await self._release_vpn_pause(tx.transfer_id)

    async def _execute_outgoing_attempt(self, tx: _OutgoingTransfer) -> None:
        # Vider les files de la tentative précédente
        tx.remote_desc_set = False
        tx.pending_ice.clear()
        tx.local_cand_types.clear()
        tx.remote_cand_types.clear()
        for q in (tx.answer_queue, tx.ice_queue, tx.control_queue):
            while not q.empty():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    break

        # Attendre brièvement la connexion de signalisation si nécessaire
        wait_sig_start = time.monotonic()
        while not self._ws_connected:
            if tx.cancel_event.is_set():
                return
            if time.monotonic() - wait_sig_start > 15.0:
                raise ConnectionError("Serveur de signalisation injoignable.")
            await asyncio.sleep(0.25)

        pc = RTCPeerConnection(configuration=self._build_rtc_config())
        tx.pc = pc
        channel = pc.createDataChannel("netdrop", ordered=True)
        channel.bufferedAmountLowThreshold = LOW_WATER_MARK
        tx.channel = channel

        open_event = asyncio.Event()
        closed_event = asyncio.Event()
        buffer_low_event = asyncio.Event()
        buffer_low_event.set()

        @channel.on("open")
        def on_open() -> None:
            ice_info = inspect_ice_candidate_pair(pc)
            logger.info(
                "[TX %s] datachannel_open label=netdrop peer=%s ice_pair=%s max_msg=%d",
                tx.transfer_id[:6],
                tx.peer_id,
                ice_info["pair_type"],
                get_negotiated_max_message_size(pc.sctp),
            )
            open_event.set()

        @channel.on("close")
        def on_close() -> None:
            closed_event.set()
            buffer_low_event.set()

        @channel.on("bufferedamountlow")
        def on_buffered_low() -> None:
            buffer_low_event.set()

        @channel.on("message")
        def on_message(message: Any) -> None:
            if isinstance(message, str):
                try:
                    data = json.loads(message)
                    mtype = data.get("type")
                    if mtype in ("cancel", "transfer_cancel"):
                        tx.cancelled_by = tx.cancelled_by or "remote"
                        tx.cancel_event.set()
                        tx.resume_event.set()
                        return
                    if mtype == "transfer_pause":
                        asyncio.create_task(self._handle_remote_pause(tx.transfer_id))
                        return
                    if mtype == "transfer_resume":
                        payload = data.get("payload") if isinstance(data.get("payload"), dict) else {}
                        raw_bytes = data.get("bytes_received") if "bytes_received" in data else payload.get("bytes_received")
                        raw_idx = data.get("file_index") if "file_index" in data else payload.get("file_index")
                        asyncio.create_task(
                            self._handle_remote_resume(tx.transfer_id, bytes_received=raw_bytes, file_index=raw_idx)
                        )
                        return
                    tx.control_queue.put_nowait(data)
                except Exception:
                    pass

        @pc.on("iceconnectionstatechange")
        def on_ice_state() -> None:
            logger.info("[TX %s] ice_state=%s peer=%s", tx.transfer_id[:6], pc.iceConnectionState, tx.peer_id)
            if pc.iceConnectionState in ("failed", "closed"):
                closed_event.set()
                buffer_low_event.set()

        @pc.on("connectionstatechange")
        def on_conn_state() -> None:
            logger.info("[TX %s] conn_state=%s peer=%s", tx.transfer_id[:6], pc.connectionState, tx.peer_id)
            if pc.connectionState in ("failed", "closed"):
                closed_event.set()
                buffer_low_event.set()

        @pc.on("icecandidate")
        def on_ice_candidate(candidate: Optional[RTCIceCandidate]) -> None:
            if candidate is not None:
                cand_sdp = candidate_to_sdp(candidate)
                tx.local_cand_types.append(classify_candidate_type(cand_sdp))
                asyncio.create_task(
                    self._send_signaling(
                        {
                            "type": "ice_candidate",
                            "to": tx.peer_id,
                            "transfer_id": tx.transfer_id,
                            "payload": self._serialize_candidate(candidate),
                        }
                    )
                )

        # Création & envoi de l'offre WebRTC
        offer = await pc.createOffer()
        await pc.setLocalDescription(offer)
        for item in extract_sdp_candidates(pc.localDescription.sdp):
            tx.local_cand_types.append(item["type"])

        sent = await self._send_signaling(
            {
                "type": "offer",
                "to": tx.peer_id,
                "transfer_id": tx.transfer_id,
                "payload": {
                    "sdp": pc.localDescription.sdp,
                    "type": pc.localDescription.type,
                },
            }
        )
        if not sent:
            raise ConnectionError("Impossible d'envoyer l'offre WebRTC au serveur.")
        logger.info(
            "[TX %s] offer_sent to=%s local=[%s]",
            tx.transfer_id[:6],
            tx.peer_id,
            summarize_candidate_types(tx.local_cand_types),
        )

        # Attente de la réponse SDP
        answer_msg = await self._wait_with_cancel(tx.answer_queue.get(), tx.cancel_event, timeout=20.0)
        if tx.cancel_event.is_set():
            return
        if "error" in answer_msg:
            raise ConnectionError(str(answer_msg["error"]))

        ans_payload = answer_msg.get("payload") or {}
        ans_sdp = str(ans_payload.get("sdp") or "")
        for item in extract_sdp_candidates(ans_sdp):
            tx.remote_cand_types.append(item["type"])
        logger.info(
            "[TX %s] answer_received from=%s remote=[%s]",
            tx.transfer_id[:6],
            tx.peer_id,
            summarize_candidate_types(tx.remote_cand_types),
        )
        await pc.setRemoteDescription(
            RTCSessionDescription(sdp=ans_sdp, type=ans_payload["type"])
        )
        tx.remote_desc_set = True

        # Vider immédiatement les candidats ICE reçus avant setRemoteDescription
        early = self._early_ice.pop(tx.transfer_id, [])
        if early:
            tx.pending_ice.extend(early)
        if tx.pending_ice:
            buffered = list(tx.pending_ice)
            tx.pending_ice.clear()
            for ice_item in buffered:
                cand_obj = self._deserialize_candidate(ice_item)
                if cand_obj is not None:
                    tx.remote_cand_types.append(classify_candidate_type(candidate_to_sdp(cand_obj)))
                await self._apply_ice_payload(pc, ice_item)

        # Appliquer les candidats ICE reçus en parallèle
        async def _consume_ice() -> None:
            while not closed_event.is_set() and not tx.cancel_event.is_set():
                try:
                    payload = await asyncio.wait_for(tx.ice_queue.get(), timeout=0.5)
                except asyncio.TimeoutError:
                    continue
                cand_obj = self._deserialize_candidate(payload)
                if cand_obj is not None:
                    tx.remote_cand_types.append(classify_candidate_type(candidate_to_sdp(cand_obj)))
                await self._apply_ice_payload(pc, payload)

        ice_task = asyncio.create_task(_consume_ice())

        try:
            # Attente d'ouverture du DataChannel (35s pour LAN mDNS/prflx et réseaux mobiles)
            deadline = time.monotonic() + 35.0
            while not open_event.is_set():
                if tx.cancel_event.is_set():
                    return
                if closed_event.is_set():
                    raise ConnectionError(
                        f"Connexion WebRTC fermée avant l'ouverture du canal (ice={pc.iceConnectionState})."
                    )
                if time.monotonic() > deadline:
                    raise TimeoutError(
                        f"Délai dépassé lors de la négociation P2P (ice={pc.iceConnectionState}, vérifiez le réseau/NAT)."
                    )
                await asyncio.sleep(0.05)

            # Étape 1 : envoyer l'en-tête du transfert (manifeste sans chemins absolus)
            init_msg: dict[str, Any] = {
                "type": "transfer_init",
                "transfer_id": tx.transfer_id,
                "sender_id": self.device_id,
                "sender_name": self.device_name,
                "manifest": _strip_abs_paths(tx.manifest),
            }
            if tx.target_dir:
                init_msg["target_dir"] = tx.target_dir
            channel.send(json.dumps(init_msg, ensure_ascii=False))

            # Étape 2 : attendre transfer_ready (avec éventuel offset de reprise)
            ready_msg = await self._wait_control(tx, "transfer_ready", closed_event, timeout=20.0)
            if ready_msg is None:
                return
            resume_file_index = int(ready_msg.get("resume_file_index", 0))
            resume_offset = int(ready_msg.get("resume_offset", 0))

            files = tx.manifest["files"]
            total_bytes = int(tx.manifest["total_bytes"])
            completed_bytes = sum(
                int(f["size"]) for f in files if int(f["index"]) < resume_file_index
            )
            tx.bytes_transferred = completed_bytes + resume_offset
            tx.tracker = _SpeedTracker(total_bytes=total_bytes, last_bytes=tx.bytes_transferred)
            tx.status = "transferring"
            if tx.started_at <= 0.0:
                tx.started_at = time.monotonic()

            self._emit_transfer_progress(
                transfer_id=tx.transfer_id,
                direction="send",
                peer_id=tx.peer_id,
                peer_name=tx.peer_name,
                item_name=tx.manifest["root_name"],
                is_folder=tx.manifest["is_folder"],
                total_bytes=total_bytes,
                transferred_bytes=tx.bytes_transferred,
                speed_mbps=0.0,
                eta_seconds=None,
                status="transferring",
            )

            # Agrandir les tampons UDP ICE et inspecter la paire de candidats sélectionnée
            tune_ice_socket_buffers(pc)
            ice_info = inspect_ice_candidate_pair(pc)
            tx.ice_pair = ice_info["pair_type"]

            # Respecter la taille SCTP maxMessageSize négociée & adapter au type du pair
            peer_is_mobile = self._peer_types.get(tx.peer_id) == "mobile"
            negotiated_max = get_negotiated_max_message_size(pc.sctp)
            max_msg_size = resolve_chunk_size(
                pc.sctp,
                peer_is_mobile=peer_is_mobile,
                fallback_safe=tx.force_safe_chunk,
            )
            tx.max_message_size = negotiated_max
            tx.chunk_size = max_msg_size
            logger.info(
                "Connexion P2P prête (send -> %s): ICE=%s (%s <-> %s, rtt=%s ms), chunk_size=%d o, maxMessageSize=%d o, high_water=%d Ko",
                tx.peer_name,
                ice_info["pair_type"],
                ice_info["local_addr"],
                ice_info["remote_addr"],
                ice_info["rtt_ms"],
                max_msg_size,
                negotiated_max,
                HIGH_WATER_MARK // 1024,
            )

            # Étape 3 : lecture par gros tampons (1 Mo), SHA-256 par bloc et pipelining DataChannel sans sleep inutile
            for file_info in files:
                idx = int(file_info["index"])
                if idx < resume_file_index:
                    continue

                if tx.cancel_event.is_set():
                    return
                if closed_event.is_set() or channel.readyState != "open":
                    raise ConnectionError("Canal DataChannel fermé pendant le transfert.")

                abs_path = Path(file_info["abs_path"])
                file_size = int(file_info["size"])
                offset = resume_offset if idx == resume_file_index else 0
                if offset > file_size:
                    offset = 0

                hasher, actual_offset = _hash_prefix(abs_path, offset)
                offset = actual_offset

                channel.send(
                    json.dumps(
                        {
                            "type": "file_start",
                            "index": idx,
                            "offset": offset,
                            "chunk_size": max_msg_size,
                        },
                        ensure_ascii=False,
                    )
                )

                sent_in_file = offset
                hashed_up_to = offset

                async def _wait_if_paused() -> Optional[int]:
                    if not tx.paused:
                        return None
                    while tx.paused and not tx.cancel_event.is_set() and not closed_event.is_set():
                        try:
                            await asyncio.wait_for(tx.resume_event.wait(), timeout=0.2)
                        except asyncio.TimeoutError:
                            continue
                    if tx.cancel_event.is_set():
                        return None
                    res_off = tx.pending_resume_offset
                    tx.pending_resume_offset = None
                    tx.pending_resume_file_index = None
                    return res_off

                async def _apply_resume_offset(fh_obj: Any, current_hasher: Any, cur_sent: int, cur_hashed: int, requested_off: Optional[int]) -> tuple[Any, int, int]:
                    target_off = cur_sent if requested_off is None else int(requested_off)
                    if target_off < 0 or target_off > file_size:
                        target_off = max(0, min(file_size, target_off))
                    if target_off != cur_hashed:
                        new_hasher, actual_off = _hash_prefix(abs_path, target_off)
                        current_hasher = new_hasher
                        target_off = actual_off
                        cur_hashed = actual_off
                    fh_obj.seek(target_off)
                    tx.bytes_transferred = completed_bytes + target_off
                    tx.tracker = _SpeedTracker(total_bytes=total_bytes, last_bytes=tx.bytes_transferred)
                    self._safe_dc_send(
                        channel,
                        {
                            "type": "file_resume_ack",
                            "transfer_id": tx.transfer_id,
                            "index": idx,
                            "offset": target_off,
                        },
                    )
                    self._emit_transfer_progress(
                        transfer_id=tx.transfer_id,
                        direction="send",
                        peer_id=tx.peer_id,
                        peer_name=tx.peer_name,
                        item_name=tx.manifest["root_name"],
                        is_folder=tx.manifest["is_folder"],
                        total_bytes=total_bytes,
                        transferred_bytes=tx.bytes_transferred,
                        speed_mbps=0.0,
                        eta_seconds=None,
                        status="transferring",
                    )
                    return current_hasher, target_off, cur_hashed

                async def _wait_for_drain() -> bool:
                    while channel.bufferedAmount > HIGH_WATER_MARK:
                        if tx.cancel_event.is_set() or tx.paused:
                            return False
                        if closed_event.is_set() or channel.readyState != "open":
                            raise ConnectionError("Canal fermé pendant l'attente de vidange mémoire.")
                        buffer_low_event.clear()
                        if channel.bufferedAmount <= LOW_WATER_MARK or channel.bufferedAmount <= HIGH_WATER_MARK:
                            break
                        try:
                            await asyncio.wait_for(buffer_low_event.wait(), timeout=0.05)
                        except asyncio.TimeoutError:
                            pass
                    return True

                with abs_path.open("rb", buffering=FILE_IO_BUFFER_SIZE) as fh:
                    if offset > 0:
                        fh.seek(offset)
                    while True:
                        if tx.cancel_event.is_set():
                            return
                        if tx.paused:
                            res_off = await _wait_if_paused()
                            if tx.cancel_event.is_set():
                                return
                            hasher, sent_in_file, hashed_up_to = await _apply_resume_offset(
                                fh, hasher, sent_in_file, hashed_up_to, res_off
                            )
                            continue
                        if closed_event.is_set() or channel.readyState != "open":
                            raise ConnectionError("Canal DataChannel coupé pendant l'envoi.")

                        big_block = fh.read(FILE_IO_BUFFER_SIZE)
                        if not big_block:
                            break

                        block_len = len(big_block)
                        pos = 0
                        paused_mid_block = False

                        while pos < block_len:
                            if tx.cancel_event.is_set():
                                return
                            if tx.paused:
                                paused_mid_block = True
                                break
                            if channel.bufferedAmount > HIGH_WATER_MARK:
                                if not await _wait_for_drain():
                                    if tx.paused:
                                        paused_mid_block = True
                                        break
                                    return

                            chunk = big_block[pos : pos + max_msg_size]
                            try:
                                channel.send(chunk)
                                hasher.update(chunk)
                                pos += len(chunk)
                                sent_in_file += len(chunk)
                                hashed_up_to = sent_in_file
                            except ValueError as sctp_exc:
                                if (
                                    max_msg_size > SAFE_FALLBACK_CHUNK_SIZE
                                    and "message" in str(sctp_exc).lower()
                                ):
                                    logger.warning(
                                        "Limite SCTP atteinte avec chunk_size=%d o (%s) — repli sur %d o",
                                        max_msg_size,
                                        sctp_exc,
                                        SAFE_FALLBACK_CHUNK_SIZE,
                                    )
                                    max_msg_size = SAFE_FALLBACK_CHUNK_SIZE
                                    tx.chunk_size = max_msg_size
                                    tx.force_safe_chunk = True
                                    sub_pos = 0
                                    while sub_pos < len(chunk):
                                        if tx.cancel_event.is_set():
                                            return
                                        if tx.paused:
                                            paused_mid_block = True
                                            break
                                        if channel.bufferedAmount > HIGH_WATER_MARK:
                                            if not await _wait_for_drain():
                                                if tx.paused:
                                                    paused_mid_block = True
                                                    break
                                                return
                                        sub_chunk = chunk[sub_pos : sub_pos + max_msg_size]
                                        channel.send(sub_chunk)
                                        hasher.update(sub_chunk)
                                        sub_pos += len(sub_chunk)
                                        sent_in_file += len(sub_chunk)
                                        hashed_up_to = sent_in_file
                                    pos += sub_pos
                                else:
                                    raise

                            tx.bytes_transferred = completed_bytes + sent_in_file

                            if not tx.paused:
                                metrics = tx.tracker.update(tx.bytes_transferred)
                                if metrics is not None:
                                    speed_mbps, eta = metrics
                                    self._emit_transfer_progress(
                                        transfer_id=tx.transfer_id,
                                        direction="send",
                                        peer_id=tx.peer_id,
                                        peer_name=tx.peer_name,
                                        item_name=tx.manifest["root_name"],
                                        is_folder=tx.manifest["is_folder"],
                                        total_bytes=total_bytes,
                                        transferred_bytes=tx.bytes_transferred,
                                        speed_mbps=speed_mbps,
                                        eta_seconds=eta,
                                        status="transferring",
                                    )
                        if paused_mid_block:
                            res_off = await _wait_if_paused()
                            if tx.cancel_event.is_set():
                                return
                            hasher, sent_in_file, hashed_up_to = await _apply_resume_offset(
                                fh, hasher, sent_in_file, hashed_up_to, res_off
                            )
                            continue

                digest = hasher.hexdigest()
                channel.send(
                    json.dumps(
                        {"type": "file_end", "index": idx, "sha256": digest},
                        ensure_ascii=False,
                    )
                )

                ack = await self._wait_control(tx, "file_ack", closed_event, timeout=90.0)
                if ack is None:
                    return
                if int(ack.get("index", -1)) != idx or not ack.get("ok"):
                    raise _FatalTransferError(
                        ack.get("error") or f"Échec de vérification SHA-256 sur {file_info['rel_path']}."
                    )

                completed_bytes += file_size
                tx.bytes_transferred = completed_bytes
                resume_offset = 0

            # Étape 4 : attendre la confirmation finale du destinataire (timeout généreux pour flush disque mobile)
            done_msg = await self._wait_control(tx, "transfer_done", closed_event, timeout=90.0)
            if done_msg is None:
                return
            if not done_msg.get("ok"):
                raise _FatalTransferError(done_msg.get("error") or "Échec de finalisation côté destinataire.")
            # Petite pause gracieuse pour éviter un User-Initiated Abort côté WebView réceptrice
            await asyncio.sleep(0.5)
        finally:
            ice_task.cancel()
            try:
                await ice_task
            except (asyncio.CancelledError, Exception):
                pass

    async def _wait_with_cancel(self, coro: Any, cancel_event: asyncio.Event, timeout: float) -> Any:
        task = asyncio.create_task(coro)
        cancel_task = asyncio.create_task(cancel_event.wait())
        try:
            done, pending = await asyncio.wait(
                {task, cancel_task}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
            )
            for p in pending:
                p.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            if cancel_task in done and cancel_event.is_set():
                return {}
            if task in done:
                return task.result()
            raise TimeoutError("Délai d'attente dépassé.")
        except BaseException:
            task.cancel()
            cancel_task.cancel()
            await asyncio.gather(task, cancel_task, return_exceptions=True)
            raise

    async def _wait_control(
        self,
        tx: _OutgoingTransfer,
        expected_type: str,
        closed_event: asyncio.Event,
        timeout: float,
    ) -> Optional[dict[str, Any]]:
        deadline = time.monotonic() + timeout
        while True:
            if tx.cancel_event.is_set():
                return None
            if tx.paused:
                await asyncio.sleep(0.2)
                deadline += 0.2
                continue
            if closed_event.is_set() and tx.control_queue.empty():
                raise ConnectionError(f"Canal fermé en attendant {expected_type}.")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Délai dépassé en attendant {expected_type}.")
            try:
                msg = await asyncio.wait_for(tx.control_queue.get(), timeout=min(0.25, remaining))
            except asyncio.TimeoutError:
                continue
            mtype = msg.get("type")
            if mtype in ("cancel", "transfer_cancel"):
                tx.cancelled_by = tx.cancelled_by or "remote"
                tx.cancel_event.set()
                tx.resume_event.set()
                return None
            if mtype == expected_type:
                return msg
            if mtype == "error":
                raise _FatalTransferError(str(msg.get("message") or "Erreur distante."))

    # ------------------------------------------------------------------
    # Côté Destinataire (réception silencieuse + reprise + SHA-256)
    # ------------------------------------------------------------------

    async def _handle_incoming_offer(self, msg: dict[str, Any]) -> None:
        transfer_id = str(msg.get("transfer_id") or "")
        if transfer_id.startswith("fs:"):
            await self._handle_incoming_fs_offer(msg)
            return
        sender_id = str(msg.get("from") or "")
        sender_name = str(msg.get("from_name") or sender_id)
        payload = msg.get("payload") or {}
        if not transfer_id or not sender_id or "sdp" not in payload:
            return

        # Si une ancienne tentative de ce même transfert existe (reprise après coupure), on ferme l'ancienne PC
        old_inc = self._incoming.get(transfer_id)
        if old_inc is not None:
            old_inc.close_current_file()
            await self._close_pc(old_inc.pc)

        partial_dir = self.receive_dir / PARTIAL_DIR_NAME / transfer_id
        inc = _IncomingTransfer(
            transfer_id=transfer_id,
            peer_id=sender_id,
            peer_name=self._peer_names.get(sender_id) or sender_name,
            partial_dir=partial_dir,
        )
        inc.load_state()
        self._incoming[transfer_id] = inc

        pc = RTCPeerConnection(configuration=self._build_rtc_config())
        inc.pc = pc

        @pc.on("icecandidate")
        def on_ice_candidate(candidate: Optional[RTCIceCandidate]) -> None:
            if candidate is not None:
                inc.local_cand_types.append(classify_candidate_type(candidate_to_sdp(candidate)))
                asyncio.create_task(
                    self._send_signaling(
                        {
                            "type": "ice_candidate",
                            "to": sender_id,
                            "transfer_id": transfer_id,
                            "payload": self._serialize_candidate(candidate),
                        }
                    )
                )

        @pc.on("iceconnectionstatechange")
        def on_ice_state() -> None:
            logger.info("[RX %s] ice_state=%s peer=%s", transfer_id[:6], pc.iceConnectionState, sender_id)
            if pc.iceConnectionState in ("failed", "closed"):
                inc.close_current_file()
                if self._incoming.get(transfer_id) is inc and not inc.done and not inc.cancel_event.is_set():
                    inc.status = "reconnecting"
                    if inc.manifest is not None:
                        self._emit_transfer_progress(
                            transfer_id=inc.transfer_id,
                            direction="receive",
                            peer_id=inc.peer_id,
                            peer_name=inc.peer_name,
                            item_name=inc.manifest["root_name"],
                            is_folder=inc.manifest["is_folder"],
                            total_bytes=int(inc.manifest["total_bytes"]),
                            transferred_bytes=inc.total_received_bytes(),
                            speed_mbps=0.0,
                            eta_seconds=None,
                            status="reconnecting",
                            error="Coupure détectée, attente de reprise...",
                        )

        @pc.on("connectionstatechange")
        def on_conn_state() -> None:
            logger.info("[RX %s] conn_state=%s peer=%s", transfer_id[:6], pc.connectionState, sender_id)

        @pc.on("datachannel")
        def on_datachannel(channel: RTCDataChannel) -> None:
            inc.channel = channel
            ice_info = inspect_ice_candidate_pair(pc)
            logger.info(
                "[RX %s] datachannel_open label=%s peer=%s ice_pair=%s",
                transfer_id[:6],
                channel.label,
                sender_id,
                ice_info["pair_type"],
            )

            @channel.on("message")
            def on_message(data: Any) -> None:
                self._handle_incoming_channel_message(inc, channel, data)

            @channel.on("close")
            def on_close() -> None:
                inc.close_current_file()
                if self._incoming.get(transfer_id) is inc and not inc.done and not inc.cancel_event.is_set():
                    inc.status = "reconnecting"
                    if inc.manifest is not None:
                        self._emit_transfer_progress(
                            transfer_id=inc.transfer_id,
                            direction="receive",
                            peer_id=inc.peer_id,
                            peer_name=inc.peer_name,
                            item_name=inc.manifest["root_name"],
                            is_folder=inc.manifest["is_folder"],
                            total_bytes=int(inc.manifest["total_bytes"]),
                            transferred_bytes=inc.total_received_bytes(),
                            speed_mbps=0.0,
                            eta_seconds=None,
                            status="reconnecting",
                            error="Coupure détectée, attente de reprise...",
                        )

        try:
            offer_sdp = str(payload.get("sdp") or "")
            for item in extract_sdp_candidates(offer_sdp):
                inc.remote_cand_types.append(item["type"])
            logger.info(
                "[RX %s] offer_received from=%s remote=[%s]",
                transfer_id[:6],
                sender_id,
                summarize_candidate_types(inc.remote_cand_types),
            )
            early = self._early_ice.pop(transfer_id, [])
            if early:
                inc.pending_ice.extend(early)
            await pc.setRemoteDescription(
                RTCSessionDescription(sdp=offer_sdp, type=payload["type"])
            )
            inc.remote_desc_set = True
            if inc.pending_ice:
                buffered = list(inc.pending_ice)
                inc.pending_ice.clear()
                for ice_item in buffered:
                    cand_obj = self._deserialize_candidate(ice_item)
                    if cand_obj is not None:
                        inc.remote_cand_types.append(classify_candidate_type(candidate_to_sdp(cand_obj)))
                    await self._apply_ice_payload(pc, ice_item)
            answer = await pc.createAnswer()
            await pc.setLocalDescription(answer)
            for item in extract_sdp_candidates(pc.localDescription.sdp):
                inc.local_cand_types.append(item["type"])
            await self._send_signaling(
                {
                    "type": "answer",
                    "to": sender_id,
                    "transfer_id": transfer_id,
                    "payload": {
                        "sdp": pc.localDescription.sdp,
                        "type": pc.localDescription.type,
                    },
                }
            )
            logger.info(
                "[RX %s] answer_sent to=%s local=[%s]",
                transfer_id[:6],
                sender_id,
                summarize_candidate_types(inc.local_cand_types),
            )
        except Exception as exc:
            logger.warning("Erreur lors de la réponse WebRTC à %s: %s", sender_id, exc)
            await self._close_pc(pc)
            if self._incoming.get(transfer_id) is inc:
                self._incoming.pop(transfer_id, None)

    def _handle_incoming_channel_message(
        self, inc: _IncomingTransfer, channel: RTCDataChannel, data: Any
    ) -> None:
        if inc.cancel_event.is_set():
            return

        if isinstance(data, (bytes, bytearray, memoryview)):
            self._handle_incoming_chunk(inc, bytes(data))
            return

        if not isinstance(data, str):
            return

        try:
            msg = json.loads(data)
        except json.JSONDecodeError:
            return

        mtype = msg.get("type")

        if mtype in ("cancel", "transfer_cancel"):
            asyncio.create_task(self._handle_remote_cancel(inc.transfer_id))
            return

        if mtype == "transfer_pause":
            asyncio.create_task(self._handle_remote_pause(inc.transfer_id))
            return

        if mtype == "transfer_pause_ack":
            inc.pause_ack_received = True
            return

        if mtype == "transfer_resume":
            payload = msg.get("payload") if isinstance(msg.get("payload"), dict) else {}
            raw_bytes = msg.get("bytes_received") if "bytes_received" in msg else payload.get("bytes_received")
            raw_idx = msg.get("file_index") if "file_index" in msg else payload.get("file_index")
            asyncio.create_task(
                self._handle_remote_resume(inc.transfer_id, bytes_received=raw_bytes, file_index=raw_idx)
            )
            return

        if mtype == "file_resume_ack":
            inc.awaiting_resume_ack = False
            return

        if mtype == "transfer_init":
            manifest = msg.get("manifest") or {}
            files = manifest.get("files") or []
            # Validation stricte de tous les chemins relatifs
            try:
                for f in files:
                    f["rel_path"] = sanitize_rel_path(str(f["rel_path"]))
            except Exception as exc:
                self._safe_dc_send(channel, {"type": "error", "message": str(exc)})
                return

            # Si dépôt ciblé depuis l'Explorateur distant (fs_upload_here), vérifier droits & confinement
            raw_target = msg.get("target_dir")
            if raw_target:
                deny = self._check_fs_authorized(inc.peer_id, require_delete=False)
                if deny:
                    self._safe_dc_send(channel, {"type": "error", "message": deny})
                    inc.status = "failed"
                    return
                try:
                    resolved_target, _ = resolve_shared_path(str(raw_target), self._shared_roots)
                    if not resolved_target.exists() or not resolved_target.is_dir():
                        self._safe_dc_send(channel, {"type": "error", "message": "Le dossier cible distant n'existe pas."})
                        return
                    inc.target_dir = str(resolved_target)
                except PermissionError as exc:
                    self._safe_dc_send(channel, {"type": "error", "message": str(exc)})
                    return

            if inc.manifest is None:
                inc.manifest = manifest
                inc.save_state()
            else:
                inc.manifest = manifest

            # Déterminer le point de reprise exact
            resume_idx = 0
            resume_offset = 0
            inc.completed_bytes = 0
            inc.partial_dir.mkdir(parents=True, exist_ok=True)
            for f in files:
                idx = int(f["index"])
                size = int(f["size"])
                if idx in inc.completed_indices:
                    inc.completed_bytes += size
                    resume_idx = idx + 1
                    continue
                part_path = inc.partial_dir / f"{idx}.part"
                if part_path.exists():
                    existing = part_path.stat().st_size
                    if 0 <= existing <= size:
                        resume_idx = idx
                        resume_offset = existing
                        break
                    else:
                        part_path.unlink(missing_ok=True)
                resume_idx = idx
                resume_offset = 0
                break

            total_bytes = int(manifest.get("total_bytes", 0))
            inc.current_file_written = resume_offset
            inc.tracker = _SpeedTracker(
                total_bytes=total_bytes, last_bytes=inc.completed_bytes + resume_offset
            )
            inc.status = "transferring"
            if inc.started_at <= 0.0:
                inc.started_at = time.monotonic()
            self._emit_transfer_progress(
                transfer_id=inc.transfer_id,
                direction="receive",
                peer_id=inc.peer_id,
                peer_name=inc.peer_name,
                item_name=manifest["root_name"],
                is_folder=bool(manifest.get("is_folder", False)),
                total_bytes=total_bytes,
                transferred_bytes=inc.completed_bytes + resume_offset,
                speed_mbps=0.0,
                eta_seconds=None,
                status="transferring",
            )
            self._safe_dc_send(
                channel,
                {
                    "type": "transfer_ready",
                    "transfer_id": inc.transfer_id,
                    "resume_file_index": resume_idx,
                    "resume_offset": resume_offset,
                },
            )
            return

        if mtype == "file_start":
            if inc.manifest is None:
                return
            idx = int(msg.get("index", 0))
            offset = int(msg.get("offset", 0))
            if msg.get("chunk_size"):
                try:
                    inc.chunk_size = int(msg["chunk_size"])
                except (TypeError, ValueError):
                    pass
            tune_ice_socket_buffers(inc.pc)
            ice_info = inspect_ice_candidate_pair(inc.pc)
            inc.ice_pair = ice_info["pair_type"]
            inc.max_message_size = get_negotiated_max_message_size(getattr(inc.pc, "sctp", None))
            logger.info(
                "Connexion P2P prête (receive <- %s): ICE=%s (%s <-> %s, rtt=%s ms), chunk_size=%d o, maxMessageSize=%d o",
                inc.peer_name,
                ice_info["pair_type"],
                ice_info["local_addr"],
                ice_info["remote_addr"],
                ice_info["rtt_ms"],
                inc.chunk_size,
                inc.max_message_size,
            )
            files = inc.manifest["files"]
            file_info = next((f for f in files if int(f["index"]) == idx), None)
            if file_info is None:
                return

            inc.close_current_file()
            inc.partial_dir.mkdir(parents=True, exist_ok=True)
            part_path = inc.partial_dir / f"{idx}.part"

            if offset > 0 and part_path.exists():
                hasher, actual_offset = _hash_prefix(part_path, offset)
                fh = part_path.open("r+b", buffering=FILE_IO_BUFFER_SIZE)
                fh.seek(actual_offset)
                fh.truncate(actual_offset)
            else:
                hasher = hashlib.sha256()
                actual_offset = 0
                fh = part_path.open("wb", buffering=FILE_IO_BUFFER_SIZE)

            inc.current_file_index = idx
            inc.current_file_handle = fh
            inc.current_file_hasher = hasher
            inc.current_file_written = actual_offset
            inc.current_file_expected = int(file_info["size"])
            return

        if mtype == "file_end":
            if inc.manifest is None:
                return
            idx = int(msg.get("index", -1))
            expected_sha = str(msg.get("sha256") or "").lower()
            inc.close_current_file()

            if inc.current_file_index != idx or inc.current_file_hasher is None:
                self._safe_dc_send(
                    channel,
                    {"type": "file_ack", "index": idx, "ok": False, "error": "État de fichier incohérent."},
                )
                return

            computed_sha = inc.current_file_hasher.hexdigest().lower()
            if computed_sha != expected_sha:
                # Corrompu : supprimer le fichier partiel pour éviter une reprise polluée
                part_path = inc.partial_dir / f"{idx}.part"
                part_path.unlink(missing_ok=True)
                self._safe_dc_send(
                    channel,
                    {
                        "type": "file_ack",
                        "index": idx,
                        "ok": False,
                        "error": f"Empreinte SHA-256 invalide (attendu {expected_sha[:10]}..., reçu {computed_sha[:10]}...).",
                    },
                )
                inc.status = "failed"
                self._emit_transfer_progress(
                    transfer_id=inc.transfer_id,
                    direction="receive",
                    peer_id=inc.peer_id,
                    peer_name=inc.peer_name,
                    item_name=inc.manifest["root_name"],
                    is_folder=bool(inc.manifest.get("is_folder", False)),
                    total_bytes=int(inc.manifest["total_bytes"]),
                    transferred_bytes=inc.completed_bytes,
                    speed_mbps=0.0,
                    eta_seconds=None,
                    status="failed",
                    error="Vérification SHA-256 échouée.",
                )
                return

            inc.completed_indices.add(idx)
            inc.completed_bytes += inc.current_file_expected
            inc.current_file_written = 0
            inc.current_file_hasher = None
            inc.current_file_index = None
            inc.save_state()

            self._safe_dc_send(channel, {"type": "file_ack", "index": idx, "ok": True})

            # Si tous les fichiers sont vérifiés, finaliser silencieusement dans receive_dir
            all_indices = {int(f["index"]) for f in inc.manifest["files"]}
            if all_indices.issubset(inc.completed_indices):
                asyncio.create_task(self._finalize_incoming(inc, channel))
            return

    def _handle_incoming_chunk(self, inc: _IncomingTransfer, chunk: bytes) -> None:
        if inc.paused or inc.awaiting_resume_ack or inc.cancel_event.is_set():
            return
        fh = inc.current_file_handle
        hasher = inc.current_file_hasher
        if fh is None or hasher is None or inc.manifest is None:
            return
        if inc.chunk_size == 0 and chunk:
            inc.chunk_size = len(chunk)
        inc.write_buffer.extend(chunk)
        inc.current_file_written += len(chunk)
        if len(inc.write_buffer) >= RECEIVE_BATCH_SIZE:
            inc.flush_write_buffer()

        if inc.tracker is not None:
            total_received = inc.total_received_bytes()
            metrics = inc.tracker.update(total_received)
            if metrics is not None:
                speed_mbps, eta = metrics
                self._emit_transfer_progress(
                    transfer_id=inc.transfer_id,
                    direction="receive",
                    peer_id=inc.peer_id,
                    peer_name=inc.peer_name,
                    item_name=inc.manifest["root_name"],
                    is_folder=bool(inc.manifest.get("is_folder", False)),
                    total_bytes=int(inc.manifest["total_bytes"]),
                    transferred_bytes=total_received,
                    speed_mbps=speed_mbps,
                    eta_seconds=eta,
                    status="transferring",
                )

    async def _finalize_incoming(self, inc: _IncomingTransfer, channel: RTCDataChannel) -> None:
        if inc.manifest is None or inc.cancel_event.is_set():
            inc.close_current_file()
            shutil.rmtree(inc.partial_dir, ignore_errors=True)
            return
        try:
            dest_base = self.receive_dir
            if inc.target_dir:
                deny = self._check_fs_authorized(inc.peer_id, require_delete=False)
                if deny:
                    raise PermissionError(deny)
                dest_base, _ = resolve_shared_path(inc.target_dir, self._shared_roots)

            dest_base.mkdir(parents=True, exist_ok=True)
            files = inc.manifest["files"]
            is_folder = bool(inc.manifest.get("is_folder", False))

            if not is_folder and len(files) == 1:
                f = files[0]
                dest_path = make_unique_path(dest_base, Path(f["rel_path"]).name)
                src_path = inc.partial_dir / f"{int(f['index'])}.part"
                shutil.move(str(src_path), str(dest_path))
                saved_path = str(dest_path)
            else:
                orig_root = sanitize_rel_path(str(inc.manifest["root_name"])).split("/", 1)[0]
                dest_root = make_unique_path(dest_base, orig_root)
                dest_root.mkdir(parents=True, exist_ok=True)
                for f in files:
                    rel = sanitize_rel_path(str(f["rel_path"]))
                    parts = rel.split("/", 1)
                    sub_rel = parts[1] if len(parts) > 1 and parts[0] == orig_root else rel
                    target = (dest_root / Path(sub_rel)).resolve()
                    if not str(target).startswith(str(dest_root.resolve())):
                        raise ValueError("Tentative de sortie du dossier de réception.")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    src_path = inc.partial_dir / f"{int(f['index'])}.part"
                    shutil.move(str(src_path), str(target))
                saved_path = str(dest_root)

            # Nettoyage du dossier temporaire
            shutil.rmtree(inc.partial_dir, ignore_errors=True)
            inc.done = True
            inc.status = "completed"
            total_bytes = int(inc.manifest["total_bytes"])
            duration_s = max(0.001, time.monotonic() - (inc.started_at or time.monotonic()))
            avg_speed_mbps = (total_bytes / (1024 * 1024)) / duration_s
            logger.info(
                "Transfert terminé (receive <- %s): %s (%.2f Mo) en %.2fs — débit moyen %.2f Mo/s (ICE=%s, chunk_size=%d o, maxMessageSize=%d o)",
                inc.peer_name,
                inc.manifest["root_name"],
                total_bytes / (1024 * 1024),
                duration_s,
                avg_speed_mbps,
                inc.ice_pair,
                inc.chunk_size,
                inc.max_message_size,
            )

            self._safe_dc_send(
                channel,
                {"type": "transfer_done", "transfer_id": inc.transfer_id, "ok": True, "saved_path": saved_path},
            )
            self._emit_transfer_progress(
                transfer_id=inc.transfer_id,
                direction="receive",
                peer_id=inc.peer_id,
                peer_name=inc.peer_name,
                item_name=inc.manifest["root_name"],
                is_folder=is_folder,
                total_bytes=total_bytes,
                transferred_bytes=total_bytes,
                speed_mbps=avg_speed_mbps,
                eta_seconds=0.0,
                status="completed",
                saved_path=saved_path,
                duration_seconds=round(duration_s, 3),
                avg_speed_mbps=round(avg_speed_mbps, 2),
                chunk_size=inc.chunk_size,
            )
            completed_ev: dict[str, Any] = {
                "type": "transfer_completed",
                "transfer_id": inc.transfer_id,
                "direction": "receive",
                "peer_id": inc.peer_id,
                "peer_name": inc.peer_name,
                "item_name": inc.manifest["root_name"],
                "total_bytes": total_bytes,
                "saved_path": saved_path,
                "duration_seconds": round(duration_s, 3),
                "avg_speed_mbps": round(avg_speed_mbps, 2),
                "chunk_size": inc.chunk_size,
                "max_message_size": inc.max_message_size,
                "ice_pair": inc.ice_pair,
            }
            if inc.target_dir:
                completed_ev["target_dir"] = inc.target_dir
                self._emit(
                    {
                        "type": "remote_fs_activity",
                        "peer_id": inc.peer_id,
                        "peer_name": inc.peer_name,
                        "action": "fs_upload_here",
                        "path": saved_path,
                    }
                )
            self._emit(completed_ev)
        except Exception as exc:
            logger.exception("Erreur de finalisation pour %s", inc.transfer_id)
            inc.status = "failed"
            self._safe_dc_send(
                channel,
                {"type": "transfer_done", "transfer_id": inc.transfer_id, "ok": False, "error": str(exc)},
            )
            self._emit_transfer_progress(
                transfer_id=inc.transfer_id,
                direction="receive",
                peer_id=inc.peer_id,
                peer_name=inc.peer_name,
                item_name=inc.manifest["root_name"],
                is_folder=bool(inc.manifest.get("is_folder", False)),
                total_bytes=int(inc.manifest["total_bytes"]),
                transferred_bytes=inc.completed_bytes,
                speed_mbps=0.0,
                eta_seconds=None,
                status="failed",
                error=str(exc),
            )
        finally:
            await asyncio.sleep(0.2)
            await self._close_pc(inc.pc)
            if self._incoming.get(inc.transfer_id) is inc:
                self._incoming.pop(inc.transfer_id, None)

    @staticmethod
    def _safe_dc_send(channel: RTCDataChannel, payload: dict[str, Any]) -> None:
        try:
            if channel.readyState == "open":
                channel.send(json.dumps(payload, ensure_ascii=False))
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Pause / Reprendre (local ou distant)
    # ------------------------------------------------------------------

    async def _pause_transfer_async(self, transfer_id: str, notify_peer: bool = True, paused_by: str = "local") -> None:
        tx = self._outgoing.get(transfer_id)
        if tx is not None:
            if tx.paused or tx.cancel_event.is_set() or tx.status in ("completed", "cancelled", "failed"):
                return
            tx.paused = True
            tx.paused_by = paused_by
            tx.pause_started_at = time.monotonic()
            tx.resume_event.clear()
            tx.status = "paused"
            if notify_peer:
                if tx.channel is not None:
                    self._safe_dc_send(tx.channel, {"type": "transfer_pause", "transfer_id": transfer_id})
                await self._send_signaling(
                    {"type": "transfer_pause", "to": tx.peer_id, "transfer_id": transfer_id}
                )
            elif tx.channel is not None:
                self._safe_dc_send(tx.channel, {"type": "transfer_pause_ack", "transfer_id": transfer_id})
            self._emit_transfer_progress(
                transfer_id=tx.transfer_id,
                direction="send",
                peer_id=tx.peer_id,
                peer_name=tx.peer_name,
                item_name=tx.manifest["root_name"],
                is_folder=bool(tx.manifest.get("is_folder", False)),
                total_bytes=int(tx.manifest["total_bytes"]),
                transferred_bytes=tx.bytes_transferred,
                speed_mbps=0.0,
                eta_seconds=None,
                status="paused",
                paused_by=tx.paused_by,
            )
            return

        inc = self._incoming.get(transfer_id)
        if inc is not None:
            if inc.paused or inc.done or inc.cancel_event.is_set() or inc.status in ("completed", "cancelled", "failed"):
                return
            inc.paused = True
            inc.paused_by = paused_by
            inc.pause_ack_received = not notify_peer
            inc.pause_started_at = time.monotonic()
            inc.status = "paused"
            inc.flush_write_buffer()
            fh = inc.current_file_handle
            if fh is not None:
                try:
                    fh.flush()
                except Exception:
                    pass
            if notify_peer:
                if inc.channel is not None:
                    self._safe_dc_send(inc.channel, {"type": "transfer_pause", "transfer_id": transfer_id})
                await self._send_signaling(
                    {"type": "transfer_pause", "to": inc.peer_id, "transfer_id": transfer_id}
                )
            if inc.manifest is not None:
                self._emit_transfer_progress(
                    transfer_id=inc.transfer_id,
                    direction="receive",
                    peer_id=inc.peer_id,
                    peer_name=inc.peer_name,
                    item_name=inc.manifest["root_name"],
                    is_folder=bool(inc.manifest.get("is_folder", False)),
                    total_bytes=int(inc.manifest["total_bytes"]),
                    transferred_bytes=inc.total_received_bytes(),
                    speed_mbps=0.0,
                    eta_seconds=None,
                    status="paused",
                    paused_by=inc.paused_by,
                )

    async def _handle_remote_pause(self, transfer_id: str) -> None:
        await self._pause_transfer_async(transfer_id, notify_peer=False, paused_by="remote")

    async def _resume_transfer_async(self, transfer_id: str, notify_peer: bool = True) -> None:
        tx = self._outgoing.get(transfer_id)
        if tx is not None:
            if not tx.paused or tx.cancel_event.is_set():
                return
            if notify_peer:
                req_msg = {
                    "type": "transfer_resume",
                    "transfer_id": transfer_id,
                    "request_offset": True,
                }
                if tx.channel is not None:
                    self._safe_dc_send(tx.channel, req_msg)
                await self._send_signaling(
                    {"type": "transfer_resume", "to": tx.peer_id, "transfer_id": transfer_id, "request_offset": True}
                )
                return
            if tx.pause_started_at > 0:
                tx.total_paused_seconds += max(0.0, time.monotonic() - tx.pause_started_at)
                tx.pause_started_at = 0.0
            tx.paused = False
            tx.paused_by = ""
            tx.status = "transferring"
            tx.tracker = _SpeedTracker(total_bytes=int(tx.manifest["total_bytes"]), last_bytes=tx.bytes_transferred)
            tx.resume_event.set()
            return

        inc = self._incoming.get(transfer_id)
        if inc is not None:
            if inc.done or inc.cancel_event.is_set():
                return
            inc.flush_write_buffer()
            fh = inc.current_file_handle
            if fh is not None:
                try:
                    fh.flush()
                except Exception:
                    pass
            exact_written = int(inc.current_file_written)
            fidx = inc.current_file_index if inc.current_file_index is not None else 0
            if inc.paused:
                if inc.pause_started_at > 0:
                    inc.total_paused_seconds += max(0.0, time.monotonic() - inc.pause_started_at)
                    inc.pause_started_at = 0.0
                inc.paused = False
                inc.paused_by = ""
                inc.awaiting_resume_ack = not inc.pause_ack_received
                inc.pause_ack_received = False
                inc.status = "transferring"
                total_bytes = int((inc.manifest or {}).get("total_bytes") or 0)
                inc.tracker = _SpeedTracker(total_bytes=total_bytes, last_bytes=inc.total_received_bytes())
                if inc.manifest is not None:
                    self._emit_transfer_progress(
                        transfer_id=inc.transfer_id,
                        direction="receive",
                        peer_id=inc.peer_id,
                        peer_name=inc.peer_name,
                        item_name=inc.manifest["root_name"],
                        is_folder=bool(inc.manifest.get("is_folder", False)),
                        total_bytes=total_bytes,
                        transferred_bytes=inc.total_received_bytes(),
                        speed_mbps=0.0,
                        eta_seconds=None,
                        status="transferring",
                    )
            if notify_peer:
                resume_msg: dict[str, Any] = {
                    "type": "transfer_resume",
                    "transfer_id": transfer_id,
                    "file_index": fidx,
                    "bytes_received": exact_written,
                    "payload": {"file_index": fidx, "bytes_received": exact_written},
                }
                if inc.channel is not None:
                    self._safe_dc_send(inc.channel, resume_msg)
                await self._send_signaling(
                    {
                        "type": "transfer_resume",
                        "to": inc.peer_id,
                        "transfer_id": transfer_id,
                        "file_index": fidx,
                        "bytes_received": exact_written,
                        "payload": {"file_index": fidx, "bytes_received": exact_written},
                    }
                )

    async def _handle_remote_resume(
        self,
        transfer_id: str,
        bytes_received: Any = None,
        file_index: Any = None,
    ) -> None:
        tx = self._outgoing.get(transfer_id)
        if tx is not None:
            if tx.cancel_event.is_set():
                return
            if bytes_received is not None:
                try:
                    tx.pending_resume_offset = max(0, int(bytes_received))
                except (TypeError, ValueError):
                    tx.pending_resume_offset = None
            if file_index is not None:
                try:
                    tx.pending_resume_file_index = int(file_index)
                except (TypeError, ValueError):
                    tx.pending_resume_file_index = None
            if tx.paused:
                if tx.pause_started_at > 0:
                    tx.total_paused_seconds += max(0.0, time.monotonic() - tx.pause_started_at)
                    tx.pause_started_at = 0.0
                tx.paused = False
                tx.paused_by = ""
                tx.status = "transferring"
                tx.tracker = _SpeedTracker(
                    total_bytes=int(tx.manifest["total_bytes"]),
                    last_bytes=tx.bytes_transferred,
                )
            tx.resume_event.set()
            return

        inc = self._incoming.get(transfer_id)
        if inc is not None:
            await self._resume_transfer_async(transfer_id, notify_peer=True)

    # ------------------------------------------------------------------
    # Annulation (locale ou distante)
    # ------------------------------------------------------------------

    async def _cancel_transfer_async(self, transfer_id: str, notify_peer: bool = True, cancelled_by: str = "local") -> None:
        tx = self._outgoing.get(transfer_id)
        if tx is not None:
            if tx.status == "cancelled" and tx.cancel_event.is_set():
                return
            tx.cancelled_by = tx.cancelled_by or cancelled_by
            tx.paused = False
            tx.cancel_event.set()
            tx.resume_event.set()
            if tx.task is None:
                # Encore en file d'attente : annulation immédiate sans perturber les autres fichiers.
                tx.status = "cancelled"
                self._outgoing.pop(transfer_id, None)
                if notify_peer:
                    await self._send_signaling(
                        {"type": "transfer_cancel", "to": tx.peer_id, "transfer_id": transfer_id}
                    )
                self._emit_transfer_progress(
                    transfer_id=tx.transfer_id,
                    direction="send",
                    peer_id=tx.peer_id,
                    peer_name=tx.peer_name,
                    item_name=tx.manifest["root_name"],
                    is_folder=tx.manifest["is_folder"],
                    total_bytes=int(tx.manifest["total_bytes"]),
                    transferred_bytes=0,
                    speed_mbps=0.0,
                    eta_seconds=None,
                    status="cancelled",
                    cancelled_by=tx.cancelled_by,
                )
                return
            if notify_peer:
                if tx.channel is not None:
                    self._safe_dc_send(tx.channel, {"type": "transfer_cancel", "transfer_id": transfer_id})
                await self._send_signaling(
                    {"type": "transfer_cancel", "to": tx.peer_id, "transfer_id": transfer_id}
                )
            tx.task.cancel()
            await self._close_pc(tx.pc)
            return

        inc = self._incoming.get(transfer_id)
        if inc is not None:
            if inc.status == "cancelled" and inc.cancel_event.is_set():
                return
            inc.cancelled_by = inc.cancelled_by or cancelled_by
            inc.status = "cancelled"
            inc.cancel_event.set()
            inc.close_current_file()
            if notify_peer:
                if inc.channel is not None:
                    self._safe_dc_send(inc.channel, {"type": "transfer_cancel", "transfer_id": transfer_id})
                await self._send_signaling(
                    {"type": "transfer_cancel", "to": inc.peer_id, "transfer_id": transfer_id}
                )
            await self._close_pc(inc.pc)
            shutil.rmtree(inc.partial_dir, ignore_errors=True)
            self._incoming.pop(transfer_id, None)
            if inc.manifest is not None:
                self._emit_transfer_progress(
                    transfer_id=inc.transfer_id,
                    direction="receive",
                    peer_id=inc.peer_id,
                    peer_name=inc.peer_name,
                    item_name=inc.manifest["root_name"],
                    is_folder=bool(inc.manifest.get("is_folder", False)),
                    total_bytes=int(inc.manifest["total_bytes"]),
                    transferred_bytes=inc.total_received_bytes(),
                    speed_mbps=0.0,
                    eta_seconds=None,
                    status="cancelled",
                    cancelled_by=inc.cancelled_by,
                )

    async def _handle_remote_cancel(self, transfer_id: str) -> None:
        tx = self._outgoing.get(transfer_id)
        if tx is not None:
            if tx.status == "cancelled" and tx.cancel_event.is_set():
                return
            tx.cancelled_by = tx.cancelled_by or "remote"
            tx.paused = False
            tx.cancel_event.set()
            tx.resume_event.set()
            if tx.task is None:
                tx.status = "cancelled"
                self._outgoing.pop(transfer_id, None)
                self._emit_transfer_progress(
                    transfer_id=tx.transfer_id,
                    direction="send",
                    peer_id=tx.peer_id,
                    peer_name=tx.peer_name,
                    item_name=tx.manifest["root_name"],
                    is_folder=tx.manifest["is_folder"],
                    total_bytes=int(tx.manifest["total_bytes"]),
                    transferred_bytes=0,
                    speed_mbps=0.0,
                    eta_seconds=None,
                    status="cancelled",
                    cancelled_by="remote",
                )
                return
            tx.task.cancel()
            await self._close_pc(tx.pc)
            return

        inc = self._incoming.get(transfer_id)
        if inc is not None:
            if inc.status == "cancelled" and inc.cancel_event.is_set():
                return
            inc.cancelled_by = inc.cancelled_by or "remote"
            inc.status = "cancelled"
            inc.cancel_event.set()
            inc.close_current_file()
            await self._close_pc(inc.pc)
            shutil.rmtree(inc.partial_dir, ignore_errors=True)
            self._incoming.pop(transfer_id, None)
            if inc.manifest is not None:
                self._emit_transfer_progress(
                    transfer_id=inc.transfer_id,
                    direction="receive",
                    peer_id=inc.peer_id,
                    peer_name=inc.peer_name,
                    item_name=inc.manifest["root_name"],
                    is_folder=bool(inc.manifest.get("is_folder", False)),
                    total_bytes=int(inc.manifest["total_bytes"]),
                    transferred_bytes=inc.total_received_bytes(),
                    speed_mbps=0.0,
                    eta_seconds=None,
                    status="cancelled",
                    cancelled_by="remote",
                )
        else:
            # Si le transfert était en attente de reprise côté disque, supprimer aussi le dossier .part
            orphan = self.receive_dir / PARTIAL_DIR_NAME / transfer_id
            if orphan.exists():
                shutil.rmtree(orphan, ignore_errors=True)

    # ------------------------------------------------------------------
    # Explorateur de fichiers distant 100% P2P ('netdrop-fs')
    # ------------------------------------------------------------------

    def _check_fs_authorized(self, peer_id: str, require_delete: bool = False) -> Optional[str]:
        if not self.remote_access_enabled:
            return "L'accès distant aux fichiers est désactivé sur ce PC."
        if peer_id not in self._remote_allowed_peers:
            return "Votre PC n'est pas autorisé à explorer les fichiers de cet appareil."
        if require_delete and not self.remote_allow_delete:
            return "La suppression à distance est désactivée sur ce PC."
        return None

    async def _ensure_fs_session(self, peer_id: str) -> _FsSession:
        existing = self._fs_sessions.get(peer_id)
        if existing is not None and existing.is_open():
            return existing

        if existing is not None:
            self._fs_sessions.pop(peer_id, None)
            self._fs_sessions_by_tid.pop(existing.transfer_id, None)
            existing.fail_all_pending(ConnectionError("Session explorateur fermée."))
            if existing.ice_task is not None:
                existing.ice_task.cancel()
            await self._close_pc(existing.pc)

        wait_start = time.monotonic()
        while not self._ws_connected:
            if time.monotonic() - wait_start > 15.0:
                raise ConnectionError("Serveur de signalisation déconnecté.")
            await asyncio.sleep(0.2)

        transfer_id = f"fs:{uuid.uuid4().hex}"
        session = _FsSession(transfer_id=transfer_id, peer_id=peer_id)
        self._fs_sessions[peer_id] = session
        self._fs_sessions_by_tid[transfer_id] = session

        pc = RTCPeerConnection(configuration=self._build_rtc_config())
        session.pc = pc
        channel = pc.createDataChannel("netdrop-fs", ordered=True)
        session.channel = channel

        @channel.on("open")
        def on_open() -> None:
            session.open_event.set()

        @channel.on("close")
        def on_close() -> None:
            session.closed_event.set()
            session.fail_all_pending(ConnectionError("Connexion explorateur fermée."))
            if self._fs_sessions.get(peer_id) is session:
                self._fs_sessions.pop(peer_id, None)
            self._fs_sessions_by_tid.pop(transfer_id, None)

        @channel.on("message")
        def on_message(data: Any) -> None:
            if not isinstance(data, str):
                return
            try:
                msg = json.loads(data)
            except json.JSONDecodeError:
                return
            if msg.get("type") == "fs_response":
                req_id = str(msg.get("req_id") or "")
                fut = session.pending.pop(req_id, None)
                if fut is not None and not fut.done():
                    fut.set_result(msg)

        @pc.on("iceconnectionstatechange")
        def on_ice_state() -> None:
            if pc.iceConnectionState in ("failed", "closed"):
                session.closed_event.set()
                session.fail_all_pending(ConnectionError("Connexion P2P interrompue."))

        @pc.on("icecandidate")
        def on_ice_candidate(candidate: Optional[RTCIceCandidate]) -> None:
            if candidate is not None:
                asyncio.create_task(
                    self._send_signaling(
                        {
                            "type": "ice_candidate",
                            "to": peer_id,
                            "transfer_id": transfer_id,
                            "payload": self._serialize_candidate(candidate),
                        }
                    )
                )

        try:
            offer = await pc.createOffer()
            await pc.setLocalDescription(offer)
            sent = await self._send_signaling(
                {
                    "type": "offer",
                    "to": peer_id,
                    "transfer_id": transfer_id,
                    "payload": {"sdp": pc.localDescription.sdp, "type": pc.localDescription.type},
                }
            )
            if not sent:
                raise ConnectionError("Impossible d'envoyer l'offre WebRTC vers le PC distant.")

            answer_msg = await asyncio.wait_for(session.answer_queue.get(), timeout=20.0)
            if "error" in answer_msg:
                raise ConnectionError(str(answer_msg["error"]))
            ans_payload = answer_msg.get("payload") or {}
            await pc.setRemoteDescription(
                RTCSessionDescription(sdp=ans_payload["sdp"], type=ans_payload["type"])
            )

            async def _consume_ice() -> None:
                while not session.closed_event.is_set():
                    try:
                        payload = await asyncio.wait_for(session.ice_queue.get(), timeout=0.5)
                    except asyncio.TimeoutError:
                        continue
                    await self._apply_ice_payload(pc, payload)

            session.ice_task = asyncio.create_task(_consume_ice())

            deadline = time.monotonic() + 25.0
            while not session.open_event.is_set():
                if session.closed_event.is_set():
                    raise ConnectionError("Connexion P2P explorateur fermée avant ouverture.")
                if time.monotonic() > deadline:
                    raise TimeoutError("Délai dépassé lors de la connexion à l'explorateur distant.")
                await asyncio.sleep(0.05)

            return session
        except Exception:
            if session.ice_task is not None:
                session.ice_task.cancel()
            await self._close_pc(pc)
            if self._fs_sessions.get(peer_id) is session:
                self._fs_sessions.pop(peer_id, None)
            self._fs_sessions_by_tid.pop(transfer_id, None)
            raise

    async def _fs_request_async(
        self, peer_id: str, action: str, payload: dict[str, Any], timeout: float
    ) -> dict[str, Any]:
        session = await self._ensure_fs_session(peer_id)
        if not session.is_open() or session.channel is None:
            raise ConnectionError("Canal explorateur non disponible.")

        req_id = uuid.uuid4().hex
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        session.pending[req_id] = fut

        message = {"type": action, "req_id": req_id, **payload}
        try:
            session.channel.send(json.dumps(message, ensure_ascii=False))
            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            session.pending.pop(req_id, None)

    async def _handle_incoming_fs_offer(self, msg: dict[str, Any]) -> None:
        transfer_id = str(msg.get("transfer_id") or "")
        sender_id = str(msg.get("from") or "")
        sender_name = str(msg.get("from_name") or sender_id)
        payload = msg.get("payload") or {}
        if not transfer_id or not sender_id or "sdp" not in payload:
            return

        pc = RTCPeerConnection(configuration=self._build_rtc_config())
        self._fs_incoming[transfer_id] = pc

        @pc.on("icecandidate")
        def on_ice_candidate(candidate: Optional[RTCIceCandidate]) -> None:
            if candidate is not None:
                asyncio.create_task(
                    self._send_signaling(
                        {
                            "type": "ice_candidate",
                            "to": sender_id,
                            "transfer_id": transfer_id,
                            "payload": self._serialize_candidate(candidate),
                        }
                    )
                )

        @pc.on("iceconnectionstatechange")
        def on_ice_state() -> None:
            if pc.iceConnectionState in ("failed", "closed"):
                if self._fs_incoming.get(transfer_id) is pc:
                    self._fs_incoming.pop(transfer_id, None)

        @pc.on("datachannel")
        def on_datachannel(channel: RTCDataChannel) -> None:
            @channel.on("message")
            def on_message(data: Any) -> None:
                if not isinstance(data, str):
                    return
                asyncio.create_task(
                    self._handle_fs_rpc(sender_id, self._peer_names.get(sender_id) or sender_name, channel, data)
                )

            @channel.on("close")
            def on_close() -> None:
                if self._fs_incoming.get(transfer_id) is pc:
                    self._fs_incoming.pop(transfer_id, None)

        try:
            await pc.setRemoteDescription(
                RTCSessionDescription(sdp=payload["sdp"], type=payload["type"])
            )
            early_fs = self._early_ice.pop(transfer_id, [])
            for ice_item in early_fs:
                await self._apply_ice_payload(pc, ice_item)
            answer = await pc.createAnswer()
            await pc.setLocalDescription(answer)
            await self._send_signaling(
                {
                    "type": "answer",
                    "to": sender_id,
                    "transfer_id": transfer_id,
                    "payload": {"sdp": pc.localDescription.sdp, "type": pc.localDescription.type},
                }
            )
        except Exception as exc:
            logger.warning("Erreur réponse WebRTC explorateur pour %s: %s", sender_id, exc)
            await self._close_pc(pc)
            if self._fs_incoming.get(transfer_id) is pc:
                self._fs_incoming.pop(transfer_id, None)

    async def _handle_fs_rpc(
        self, sender_id: str, sender_name: str, channel: RTCDataChannel, raw: str
    ) -> None:
        try:
            req = json.loads(raw)
        except json.JSONDecodeError:
            return

        req_id = str(req.get("req_id") or "")
        action = str(req.get("type") or "")

        def _reply(body: dict[str, Any]) -> None:
            self._safe_dc_send(channel, {"type": "fs_response", "req_id": req_id, **body})

        if action == "dl_video":
            if sender_id not in self._watched_peers:
                _reply({"ok": False, "error": "Cet appareil n'est pas appairé sur ce PC.", "code": "denied"})
                return
            url = str(req.get("url") or "").strip()
            if not url or not url.lower().startswith(("http://", "https://")):
                _reply({"ok": False, "error": "URL http:// ou https:// invalide.", "code": "invalid"})
                return
            quality = str(req.get("quality") or "best").strip().lower()
            send_back = bool(req.get("send_back", False))
            self._emit(
                {
                    "type": "remote_dl_request",
                    "req_id": req_id,
                    "peer_id": sender_id,
                    "peer_name": self._peer_names.get(sender_id) or sender_name,
                    "url": url,
                    "quality": quality,
                    "send_back": send_back,
                }
            )
            _reply({
                "ok": True,
                "accepted": True,
                "message": "Téléchargement lancé sur le PC.",
            })
            return

        deny = self._check_fs_authorized(sender_id, require_delete=(action == "fs_delete"))
        if deny:
            _reply({"ok": False, "error": deny, "code": "denied"})
            return

        try:
            if action == "fs_list_roots":
                roots_data = await asyncio.to_thread(self._fs_list_roots_sync)
                self._emit(
                    {
                        "type": "remote_fs_activity",
                        "peer_id": sender_id,
                        "peer_name": sender_name,
                        "action": "fs_list_roots",
                        "path": "",
                    }
                )
                _reply({"ok": True, "roots": roots_data, "allow_delete": self.remote_allow_delete})
                return

            if action == "fs_list_dir":
                raw_path = str(req.get("path") or "")
                res = await asyncio.to_thread(self._fs_list_dir_sync, raw_path)
                self._emit(
                    {
                        "type": "remote_fs_activity",
                        "peer_id": sender_id,
                        "peer_name": sender_name,
                        "action": "fs_list_dir",
                        "path": res["path"],
                    }
                )
                _reply({"ok": True, "allow_delete": self.remote_allow_delete, **res})
                return

            if action == "fs_mkdir":
                raw_path = str(req.get("path") or "")
                name = str(req.get("name") or "")
                created = await asyncio.to_thread(self._fs_mkdir_sync, raw_path, name)
                self._emit(
                    {
                        "type": "remote_fs_activity",
                        "peer_id": sender_id,
                        "peer_name": sender_name,
                        "action": "fs_mkdir",
                        "path": created,
                    }
                )
                _reply({"ok": True, "created_path": created})
                return

            if action == "fs_rename":
                raw_path = str(req.get("path") or "")
                new_name = str(req.get("new_name") or "")
                new_path = await asyncio.to_thread(self._fs_rename_sync, raw_path, new_name)
                self._emit(
                    {
                        "type": "remote_fs_activity",
                        "peer_id": sender_id,
                        "peer_name": sender_name,
                        "action": "fs_rename",
                        "path": new_path,
                    }
                )
                _reply({"ok": True, "new_path": new_path})
                return

            if action == "fs_delete":
                raw_path = str(req.get("path") or "")
                deleted = await asyncio.to_thread(self._fs_delete_sync, raw_path)
                self._emit(
                    {
                        "type": "remote_fs_activity",
                        "peer_id": sender_id,
                        "peer_name": sender_name,
                        "action": "fs_delete",
                        "path": deleted,
                    }
                )
                _reply({"ok": True, "deleted_path": deleted})
                return

            if action == "fs_download":
                raw_path = str(req.get("path") or "")
                target, _ = resolve_shared_path(raw_path, self._shared_roots)
                if not target.exists():
                    raise FileNotFoundError("Fichier ou dossier introuvable sur le PC distant.")
                tids = self.send_paths([str(target)], [sender_id], peer_names={sender_id: sender_name})
                self._emit(
                    {
                        "type": "remote_fs_activity",
                        "peer_id": sender_id,
                        "peer_name": sender_name,
                        "action": "fs_download",
                        "path": str(target),
                    }
                )
                _reply({"ok": True, "transfer_ids": tids, "name": target.name})
                return

            _reply({"ok": False, "error": f"Action inconnue : {action}"})
        except PermissionError as exc:
            _reply({"ok": False, "error": str(exc), "code": "denied"})
        except FileNotFoundError as exc:
            _reply({"ok": False, "error": str(exc), "code": "not_found"})
        except FileExistsError as exc:
            _reply({"ok": False, "error": str(exc), "code": "exists"})
        except ValueError as exc:
            _reply({"ok": False, "error": str(exc), "code": "invalid"})
        except OSError as exc:
            _reply({"ok": False, "error": f"Erreur d'accès : {exc.strerror or exc}", "code": "os_error"})
        except Exception as exc:
            _reply({"ok": False, "error": f"Erreur : {exc}", "code": "error"})

    def _fs_list_roots_sync(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for label, rp in _get_existing_roots(self._shared_roots):
            free_b, total_b = 0, 0
            try:
                usage = shutil.disk_usage(rp)
                free_b, total_b = int(usage.free), int(usage.total)
            except OSError:
                pass
            result.append(
                {
                    "name": label,
                    "path": str(rp),
                    "free_bytes": free_b,
                    "total_bytes": total_b,
                }
            )
        return result

    def _fs_list_dir_sync(self, raw_path: str) -> dict[str, Any]:
        target, root_path = resolve_shared_path(raw_path, self._shared_roots)
        if not target.exists() or not target.is_dir():
            raise FileNotFoundError("Ce dossier n'existe pas ou n'est pas accessible.")

        entries: list[dict[str, Any]] = []
        with os.scandir(target) as it:
            for entry in it:
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                    stat = entry.stat(follow_symlinks=False)
                    entries.append(
                        {
                            "name": entry.name,
                            "path": str(Path(entry.path).resolve(strict=False)),
                            "is_dir": is_dir,
                            "size": 0 if is_dir else int(stat.st_size),
                            "mtime": float(stat.st_mtime),
                        }
                    )
                except OSError:
                    continue

        entries.sort(key=lambda e: (not e["is_dir"], e["name"].lower()))
        parent_str = None if target == root_path else str(target.parent)
        return {
            "path": str(target),
            "root": str(root_path),
            "parent": parent_str,
            "entries": entries,
        }

    def _fs_mkdir_sync(self, raw_parent: str, name: str) -> str:
        clean_name = validate_single_name(name)
        parent, _ = resolve_shared_path(raw_parent, self._shared_roots)
        if not parent.exists() or not parent.is_dir():
            raise FileNotFoundError("Le dossier parent n'existe pas.")
        new_dir = (parent / clean_name).resolve(strict=False)
        # Re-vérification stricte après jonction
        resolve_shared_path(str(new_dir), self._shared_roots)
        if new_dir.exists():
            raise FileExistsError(f"« {clean_name} » existe déjà.")
        new_dir.mkdir(parents=False, exist_ok=False)
        return str(new_dir)

    def _fs_rename_sync(self, raw_path: str, new_name: str) -> str:
        clean_name = validate_single_name(new_name)
        target, root_path = resolve_shared_path(raw_path, self._shared_roots)
        if target == root_path:
            raise PermissionError("Impossible de renommer un dossier racine partagé.")
        if not target.exists():
            raise FileNotFoundError("L'élément à renommer n'existe pas.")
        dest = (target.parent / clean_name).resolve(strict=False)
        resolve_shared_path(str(dest), self._shared_roots)
        if dest.exists():
            raise FileExistsError(f"« {clean_name} » existe déjà.")
        target.rename(dest)
        return str(dest)

    def _fs_delete_sync(self, raw_path: str) -> str:
        target, root_path = resolve_shared_path(raw_path, self._shared_roots)
        if target == root_path:
            raise PermissionError("Impossible de supprimer un dossier racine partagé.")
        if not target.exists():
            raise FileNotFoundError("L'élément à supprimer n'existe pas.")
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()
        return str(target)

    def _emit_transfer_progress(
        self,
        *,
        transfer_id: str,
        direction: str,
        peer_id: str,
        peer_name: str,
        item_name: str,
        is_folder: bool,
        total_bytes: int,
        transferred_bytes: int,
        speed_mbps: float,
        eta_seconds: Optional[float],
        status: str,
        error: str = "",
        saved_path: str = "",
        duration_seconds: Optional[float] = None,
        avg_speed_mbps: Optional[float] = None,
        chunk_size: Optional[int] = None,
        cancelled_by: str = "",
        paused_by: str = "",
    ) -> None:
        progress = 1.0 if total_bytes == 0 and status == "completed" else (
            min(1.0, transferred_bytes / total_bytes) if total_bytes > 0 else 0.0
        )
        payload: dict[str, Any] = {
            "type": "transfer_progress",
            "transfer_id": transfer_id,
            "direction": direction,
            "peer_id": peer_id,
            "peer_name": peer_name,
            "item_name": item_name,
            "is_folder": is_folder,
            "total_bytes": total_bytes,
            "transferred_bytes": transferred_bytes,
            "progress": progress,
            "speed_mbps": speed_mbps,
            "eta_seconds": eta_seconds,
            "status": status,
            "error": error,
            "saved_path": saved_path,
        }
        if cancelled_by:
            payload["cancelled_by"] = cancelled_by
        if paused_by:
            payload["paused_by"] = paused_by
        if duration_seconds is not None:
            payload["duration_seconds"] = duration_seconds
        if avg_speed_mbps is not None:
            payload["avg_speed_mbps"] = avg_speed_mbps
        if chunk_size is not None:
            payload["chunk_size"] = chunk_size
        self._emit(payload)


class _FatalTransferError(Exception):
    """Erreur non récupérable (ex: empreinte SHA-256 invalide)."""
