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
import os
import posixpath
import re
import shutil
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
from aiortc.sdp import candidate_from_sdp
from websockets.asyncio.client import ClientConnection, connect

logger = logging.getLogger("netdrop.p2p")

CHUNK_SIZE = 64 * 1024  # 64 Ko
HIGH_WATER_MARK = 1024 * 1024  # 1 Mo
LOW_WATER_MARK = 256 * 1024  # 256 Ko
MAX_RECONNECT_ATTEMPTS = 5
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


def add_windows_firewall_rules(exe_path: Optional[str] = None) -> tuple[bool, str]:
    """Ajoute les règles entrante/sortante du pare-feu Windows pour NetDrop (Privé et Public)."""
    if sys.platform != "win32":
        return False, "La configuration du pare-feu Windows n'est disponible que sous Windows."

    target = str(Path(exe_path or sys.executable).resolve())
    if not Path(target).exists():
        return False, f"Exécutable introuvable : {target}"

    ps_target = target.replace("'", "''")
    ps_script = (
        f"netsh advfirewall firewall delete rule name='{_FW_RULE_IN}' | Out-Null; "
        f"netsh advfirewall firewall delete rule name='{_FW_RULE_OUT}' | Out-Null; "
        f"netsh advfirewall firewall add rule name='{_FW_RULE_IN}' dir=in action=allow "
        f"program='{ps_target}' enable=yes profile=private,public | Out-Null; "
        "$c1 = $LASTEXITCODE; "
        f"netsh advfirewall firewall add rule name='{_FW_RULE_OUT}' dir=out action=allow "
        f"program='{ps_target}' enable=yes profile=private,public | Out-Null; "
        "$c2 = $LASTEXITCODE; "
        "if ($c1 -ne 0 -or $c2 -ne 0) { exit 1 } else { exit 0 }"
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
            chunk = fh.read(min(CHUNK_SIZE, remaining))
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
        if not force and (now - self.last_emit) < 0.1:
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
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    pc: Optional[RTCPeerConnection] = None
    channel: Optional[RTCDataChannel] = None
    answer_queue: asyncio.Queue[dict[str, Any]] = field(default_factory=asyncio.Queue)
    ice_queue: asyncio.Queue[dict[str, Any]] = field(default_factory=asyncio.Queue)
    control_queue: asyncio.Queue[dict[str, Any]] = field(default_factory=asyncio.Queue)
    task: Optional[asyncio.Task[None]] = None
    status: str = "connecting"
    error: str = ""
    tracker: _SpeedTracker = field(init=False)
    bytes_transferred: int = 0
    attempt: int = 0

    def __post_init__(self) -> None:
        self.tracker = _SpeedTracker(total_bytes=int(self.manifest["total_bytes"]))


@dataclass
class _IncomingTransfer:
    transfer_id: str
    peer_id: str
    peer_name: str
    partial_dir: Path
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
    tracker: Optional[_SpeedTracker] = None

    def close_current_file(self) -> None:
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
        on_event: Optional[EventCallback] = None,
    ) -> None:
        self.device_id = device_id
        self.device_name = device_name
        self.signaling_url = signaling_url
        self.receive_dir = Path(receive_dir).expanduser().resolve()
        self._watched_peers: set[str] = {p for p in (peers or []) if p and p != device_id}
        self._stun_servers: list[str] = list(stun_servers or DEFAULT_STUN_SERVERS)
        self.auto_disable_vpn = bool(auto_disable_vpn)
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
        self._outgoing: dict[str, _OutgoingTransfer] = {}
        self._incoming: dict[str, _IncomingTransfer] = {}
        self._peer_send_queues: dict[str, asyncio.Queue[_OutgoingTransfer]] = {}
        self._peer_send_workers: dict[str, asyncio.Task[None]] = {}
        self._signaling_task: Optional[asyncio.Task[None]] = None

    # ------------------------------------------------------------------
    # API synchrone thread-safe (appelée depuis l'UI CustomTkinter)
    # ------------------------------------------------------------------

    def start(self) -> None:
        """Démarre la boucle asyncio dans un thread daemon."""
        if self._thread is not None and self._thread.is_alive():
            return
        self.receive_dir.mkdir(parents=True, exist_ok=True)
        self._started_event.clear()
        self._thread = threading.Thread(target=self._run_loop, name="NetDropP2PEngine", daemon=True)
        self._thread.start()
        self._started_event.wait(timeout=5.0)

    def stop(self) -> None:
        """Arrête proprement tous les transferts et la connexion au serveur de signalisation."""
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
    ) -> None:
        """Met à jour dynamiquement la configuration du moteur."""
        if receive_dir is not None:
            self.receive_dir = Path(receive_dir).expanduser().resolve()
            self.receive_dir.mkdir(parents=True, exist_ok=True)
        if stun_servers is not None:
            self._stun_servers = list(stun_servers) or list(DEFAULT_STUN_SERVERS)
        if auto_disable_vpn is not None:
            self.auto_disable_vpn = bool(auto_disable_vpn)

        url_changed = signaling_url is not None and signaling_url.strip() != self.signaling_url
        name_changed = device_name is not None and device_name.strip() != self.device_name

        if signaling_url is not None:
            self.signaling_url = signaling_url.strip()
        if device_name is not None:
            self.device_name = device_name.strip()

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
        for pid in unique_peers:
            display_name = (peer_names or {}).get(pid) or self._peer_names.get(pid) or pid
            for manifest in manifests:
                tid = uuid.uuid4().hex
                tx = _OutgoingTransfer(
                    transfer_id=tid,
                    peer_id=pid,
                    peer_name=display_name,
                    manifest=manifest,
                )
                transfer_ids.append(tid)
                self._loop.call_soon_threadsafe(self._enqueue_outgoing_transfer, tx)
        return transfer_ids

    def has_active_transfers(self) -> bool:
        """Retourne True si au moins un transfert sortant ou entrant est en cours ou en attente."""
        return bool(self._outgoing or self._incoming)

    def cancel_transfer(self, transfer_id: str) -> None:
        """Annule un transfert sortant ou entrant."""
        if self._loop and not self._loop.is_closed():
            asyncio.run_coroutine_threadsafe(self._cancel_transfer_async(transfer_id), self._loop)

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
        loop = asyncio.new_event_loop()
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
            "candidate": candidate.to_sdp(),
            "sdpMid": candidate.sdpMid,
            "sdpMLineIndex": candidate.sdpMLineIndex,
        }

    @staticmethod
    def _deserialize_candidate(payload: dict[str, Any]) -> Optional[RTCIceCandidate]:
        sdp_cand = payload.get("candidate")
        if not sdp_cand:
            return None
        try:
            cand = candidate_from_sdp(sdp_cand)
            cand.sdpMid = payload.get("sdpMid")
            cand.sdpMLineIndex = payload.get("sdpMLineIndex")
            return cand
        except Exception as exc:
            logger.debug("Candidat ICE ignoré (%s): %s", sdp_cand, exc)
            return None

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
            self._emit({"type": "signaling_status", "status": status, "url": self.signaling_url})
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

                    await self._send_signaling(
                        {
                            "type": "register",
                            "peer_id": self.device_id,
                            "name": self.device_name,
                            "peers": sorted(self._watched_peers),
                        }
                    )
                    self._emit({"type": "signaling_status", "status": "connected", "url": self.signaling_url})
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
                logger.warning("Signalisation déconnectée (%s): %s", self.signaling_url, exc)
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
                self._emit({"type": "signaling_status", "status": "disconnected", "url": self.signaling_url})
                self._emit({"type": "presence_reset"})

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

        if mtype == "presence_snapshot":
            statuses = msg.get("statuses") or {}
            normalized: dict[str, dict[str, Any]] = {}
            for pid, info in statuses.items():
                online = bool(info.get("online", False))
                name = str(info.get("name") or "")
                self._peer_online[pid] = online
                if name:
                    self._peer_names[pid] = name
                normalized[pid] = {"online": online, "name": name}
            self._emit({"type": "presence_snapshot", "statuses": normalized})
            return

        if mtype == "presence":
            pid = str(msg.get("peer_id") or "")
            online = bool(msg.get("online", False))
            name = str(msg.get("name") or "")
            if pid:
                self._peer_online[pid] = online
                if name:
                    self._peer_names[pid] = name
                self._emit({"type": "presence", "peer_id": pid, "name": name, "online": online})
            return

        if mtype == "offer":
            asyncio.create_task(self._handle_incoming_offer(msg))
            return

        if mtype == "answer":
            tid = str(msg.get("transfer_id") or "")
            tx = self._outgoing.get(tid)
            if tx is not None:
                await tx.answer_queue.put(msg)
            return

        if mtype == "ice_candidate":
            tid = str(msg.get("transfer_id") or "")
            payload = msg.get("payload") or {}
            tx = self._outgoing.get(tid)
            if tx is not None:
                await tx.ice_queue.put(payload)
                return
            inc = self._incoming.get(tid)
            if inc is not None and inc.pc is not None:
                cand = self._deserialize_candidate(payload)
                if cand is not None:
                    try:
                        await inc.pc.addIceCandidate(cand)
                    except Exception:
                        pass
            return

        if mtype == "cancel":
            tid = str(msg.get("transfer_id") or "")
            await self._handle_remote_cancel(tid)
            return

        if mtype == "error":
            code = msg.get("code")
            tid = str(msg.get("transfer_id") or "")
            if code == "peer_offline" and tid in self._outgoing:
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
                    self._emit_transfer_progress(
                        transfer_id=tx.transfer_id,
                        direction="send",
                        peer_id=tx.peer_id,
                        peer_name=tx.peer_name,
                        item_name=tx.manifest["root_name"],
                        is_folder=tx.manifest["is_folder"],
                        total_bytes=total_bytes,
                        transferred_bytes=total_bytes,
                        speed_mbps=0.0,
                        eta_seconds=0.0,
                        status="completed",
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
            )
        finally:
            await self._close_pc(tx.pc)
            tx.pc = None
            tx.channel = None
            self._outgoing.pop(tx.transfer_id, None)
            await self._release_vpn_pause(tx.transfer_id)

    async def _execute_outgoing_attempt(self, tx: _OutgoingTransfer) -> None:
        # Vider les files de la tentative précédente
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
                    tx.control_queue.put_nowait(data)
                except Exception:
                    pass

        @pc.on("iceconnectionstatechange")
        def on_ice_state() -> None:
            if pc.iceConnectionState in ("failed", "closed"):
                closed_event.set()
                buffer_low_event.set()

        @pc.on("icecandidate")
        def on_ice_candidate(candidate: Optional[RTCIceCandidate]) -> None:
            if candidate is not None:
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

        # Attente de la réponse SDP
        answer_msg = await self._wait_with_cancel(tx.answer_queue.get(), tx.cancel_event, timeout=20.0)
        if tx.cancel_event.is_set():
            return
        if "error" in answer_msg:
            raise ConnectionError(str(answer_msg["error"]))

        ans_payload = answer_msg.get("payload") or {}
        await pc.setRemoteDescription(
            RTCSessionDescription(sdp=ans_payload["sdp"], type=ans_payload["type"])
        )

        # Appliquer les candidats ICE reçus en parallèle
        async def _consume_ice() -> None:
            while not closed_event.is_set() and not tx.cancel_event.is_set():
                try:
                    payload = await asyncio.wait_for(tx.ice_queue.get(), timeout=0.5)
                except asyncio.TimeoutError:
                    continue
                cand = self._deserialize_candidate(payload)
                if cand is not None:
                    try:
                        await pc.addIceCandidate(cand)
                    except Exception:
                        pass

        ice_task = asyncio.create_task(_consume_ice())

        try:
            # Attente d'ouverture du DataChannel
            deadline = time.monotonic() + 25.0
            while not open_event.is_set():
                if tx.cancel_event.is_set():
                    return
                if closed_event.is_set():
                    raise ConnectionError("Connexion WebRTC fermée avant l'ouverture du canal.")
                if time.monotonic() > deadline:
                    raise TimeoutError("Délai dépassé lors de la négociation P2P (vérifiez le réseau/NAT).")
                await asyncio.sleep(0.05)

            # Étape 1 : envoyer l'en-tête du transfert (manifeste sans chemins absolus)
            init_msg = {
                "type": "transfer_init",
                "transfer_id": tx.transfer_id,
                "sender_id": self.device_id,
                "sender_name": self.device_name,
                "manifest": _strip_abs_paths(tx.manifest),
            }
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

            # Respecter l'éventuelle limite SCTP maxMessageSize négociée
            sctp = pc.sctp
            max_msg_size = CHUNK_SIZE
            if sctp is not None and getattr(sctp, "maxMessageSize", None):
                negotiated = int(sctp.maxMessageSize)
                if negotiated > 0:
                    max_msg_size = min(CHUNK_SIZE, negotiated)

            # Étape 3 : envoi séquentiel des fichiers en blocs de 64 Ko avec backpressure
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
                        {"type": "file_start", "index": idx, "offset": offset},
                        ensure_ascii=False,
                    )
                )

                sent_in_file = offset
                with abs_path.open("rb") as fh:
                    if offset > 0:
                        fh.seek(offset)
                    while True:
                        if tx.cancel_event.is_set():
                            return
                        if closed_event.is_set() or channel.readyState != "open":
                            raise ConnectionError("Canal DataChannel coupé pendant l'envoi.")

                        chunk = fh.read(max_msg_size)
                        if not chunk:
                            break

                        # Contrôle de flux pour ne pas saturer la RAM
                        while channel.bufferedAmount > HIGH_WATER_MARK:
                            if tx.cancel_event.is_set():
                                return
                            if closed_event.is_set() or channel.readyState != "open":
                                raise ConnectionError("Canal fermé pendant l'attente de vidange mémoire.")
                            buffer_low_event.clear()
                            if channel.bufferedAmount <= LOW_WATER_MARK:
                                break
                            try:
                                await asyncio.wait_for(buffer_low_event.wait(), timeout=0.05)
                            except asyncio.TimeoutError:
                                pass

                        channel.send(chunk)
                        hasher.update(chunk)
                        sent_in_file += len(chunk)
                        tx.bytes_transferred = completed_bytes + sent_in_file

                        # Céder la main à la boucle asyncio pour garder 1->N, annulation et signalisation réactifs
                        if sent_in_file % (CHUNK_SIZE * 2) == 0 or channel.bufferedAmount > LOW_WATER_MARK:
                            await asyncio.sleep(0)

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

                digest = hasher.hexdigest()
                channel.send(
                    json.dumps(
                        {"type": "file_end", "index": idx, "sha256": digest},
                        ensure_ascii=False,
                    )
                )

                ack = await self._wait_control(tx, "file_ack", closed_event, timeout=30.0)
                if ack is None:
                    return
                if int(ack.get("index", -1)) != idx or not ack.get("ok"):
                    raise _FatalTransferError(
                        ack.get("error") or f"Échec de vérification SHA-256 sur {file_info['rel_path']}."
                    )

                completed_bytes += file_size
                tx.bytes_transferred = completed_bytes
                resume_offset = 0

            # Étape 4 : attendre la confirmation finale du destinataire
            done_msg = await self._wait_control(tx, "transfer_done", closed_event, timeout=30.0)
            if done_msg is None:
                return
            if not done_msg.get("ok"):
                raise _FatalTransferError(done_msg.get("error") or "Échec de finalisation côté destinataire.")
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
            if mtype == "cancel":
                tx.cancel_event.set()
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

        @pc.on("datachannel")
        def on_datachannel(channel: RTCDataChannel) -> None:
            inc.channel = channel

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
            await pc.setRemoteDescription(
                RTCSessionDescription(sdp=payload["sdp"], type=payload["type"])
            )
            answer = await pc.createAnswer()
            await pc.setLocalDescription(answer)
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

        if mtype == "cancel":
            asyncio.create_task(self._handle_remote_cancel(inc.transfer_id))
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
            files = inc.manifest["files"]
            file_info = next((f for f in files if int(f["index"]) == idx), None)
            if file_info is None:
                return

            inc.close_current_file()
            inc.partial_dir.mkdir(parents=True, exist_ok=True)
            part_path = inc.partial_dir / f"{idx}.part"

            if offset > 0 and part_path.exists():
                hasher, actual_offset = _hash_prefix(part_path, offset)
                fh = part_path.open("r+b")
                fh.seek(actual_offset)
                fh.truncate(actual_offset)
            else:
                hasher = hashlib.sha256()
                actual_offset = 0
                fh = part_path.open("wb")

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
        fh = inc.current_file_handle
        hasher = inc.current_file_hasher
        if fh is None or hasher is None or inc.manifest is None:
            return
        fh.write(chunk)
        hasher.update(chunk)
        inc.current_file_written += len(chunk)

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
        if inc.manifest is None:
            return
        try:
            self.receive_dir.mkdir(parents=True, exist_ok=True)
            files = inc.manifest["files"]
            is_folder = bool(inc.manifest.get("is_folder", False))

            if not is_folder and len(files) == 1:
                f = files[0]
                dest_path = make_unique_path(self.receive_dir, Path(f["rel_path"]).name)
                src_path = inc.partial_dir / f"{int(f['index'])}.part"
                shutil.move(str(src_path), str(dest_path))
                saved_path = str(dest_path)
            else:
                orig_root = sanitize_rel_path(str(inc.manifest["root_name"])).split("/", 1)[0]
                dest_root = make_unique_path(self.receive_dir, orig_root)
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
                speed_mbps=0.0,
                eta_seconds=0.0,
                status="completed",
                saved_path=saved_path,
            )
            self._emit(
                {
                    "type": "transfer_completed",
                    "transfer_id": inc.transfer_id,
                    "direction": "receive",
                    "peer_id": inc.peer_id,
                    "peer_name": inc.peer_name,
                    "item_name": inc.manifest["root_name"],
                    "total_bytes": total_bytes,
                    "saved_path": saved_path,
                }
            )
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
    # Annulation (locale ou distante)
    # ------------------------------------------------------------------

    async def _cancel_transfer_async(self, transfer_id: str, notify_peer: bool = True) -> None:
        tx = self._outgoing.get(transfer_id)
        if tx is not None:
            tx.cancel_event.set()
            if tx.task is None:
                # Encore en file d'attente : annulation immédiate sans perturber les autres fichiers.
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
                )
                return
            if notify_peer:
                if tx.channel is not None:
                    self._safe_dc_send(tx.channel, {"type": "cancel", "transfer_id": transfer_id})
                await self._send_signaling(
                    {"type": "cancel", "to": tx.peer_id, "transfer_id": transfer_id}
                )
            tx.task.cancel()
            await self._close_pc(tx.pc)
            return

        inc = self._incoming.get(transfer_id)
        if inc is not None:
            inc.cancel_event.set()
            inc.close_current_file()
            if notify_peer:
                if inc.channel is not None:
                    self._safe_dc_send(inc.channel, {"type": "cancel", "transfer_id": transfer_id})
                await self._send_signaling(
                    {"type": "cancel", "to": inc.peer_id, "transfer_id": transfer_id}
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
                )

    async def _handle_remote_cancel(self, transfer_id: str) -> None:
        tx = self._outgoing.get(transfer_id)
        if tx is not None:
            tx.cancel_event.set()
            await self._close_pc(tx.pc)
            return

        inc = self._incoming.get(transfer_id)
        if inc is not None:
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
                )
        else:
            # Si le transfert était en attente de reprise côté disque, supprimer aussi le dossier .part
            orphan = self.receive_dir / PARTIAL_DIR_NAME / transfer_id
            if orphan.exists():
                shutil.rmtree(orphan, ignore_errors=True)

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
    ) -> None:
        progress = 1.0 if total_bytes == 0 and status == "completed" else (
            min(1.0, transferred_bytes / total_bytes) if total_bytes > 0 else 0.0
        )
        self._emit(
            {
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
        )


class _FatalTransferError(Exception):
    """Erreur non récupérable (ex: empreinte SHA-256 invalide)."""
