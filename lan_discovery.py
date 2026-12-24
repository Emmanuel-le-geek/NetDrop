"""NetDrop — Découverte automatique des appareils à proximité (UDP 47892 + secours même IP publique).

Fonctionnalités :
- Diffuse périodiquement (toutes les 2,5 s) un paquet JSON sur UDP broadcast port 47892 :
  {"app": "netdrop", "action": "announce", "id": ..., "name": ..., "type": ..., "version": ..., "http_port": ...}
- Écoute en arrière-plan les annonces des autres appareils NetDrop (PC & Android) sur le même réseau ;
- Retire automatiquement tout appareil UDP silencieux depuis plus de 10 secondes ;
- Fusionne de manière transparente les appareils découverts via le serveur de signalisation (même IP publique)
  lorsque le broadcast UDP est bloqué (ex. isolement client AP sur certains Wi-Fi) ;
- Zéro dépendance externe (stdlib Python uniquement, Windows & macOS).
"""

from __future__ import annotations

import json
import logging
import socket
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from lan_transfer import get_local_ipv4_addresses

logger = logging.getLogger("netdrop.nearby")

NEARBY_APP_TAG = "netdrop"
NEARBY_UDP_PORT = 47892
NEARBY_ANNOUNCE_INTERVAL = 2.5
NEARBY_DEVICE_TTL = 10.0

NearbyChangedCallback = Callable[[dict[str, dict[str, Any]]], None]
UdpPeerFoundCallback = Callable[[str, str, str, str, int], None]


@dataclass
class NearbyDevice:
    id: str
    name: str
    type: str = "pc"
    version: str = ""
    ip: str = ""
    http_port: int = 0
    source: str = "udp"  # "udp" | "same_ip"
    last_seen: float = field(default_factory=time.monotonic)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "type": self.type,
            "version": self.version,
            "ip": self.ip,
            "http_port": self.http_port,
            "source": self.source,
        }


def _broadcast_targets() -> list[str]:
    targets = ["255.255.255.255"]
    for ip in get_local_ipv4_addresses():
        parts = ip.split(".")
        if len(parts) == 4:
            bcast = f"{parts[0]}.{parts[1]}.{parts[2]}.255"
            if bcast not in targets:
                targets.append(bcast)
    return targets


class NearbyDiscoveryService:
    """Service léger de découverte automatique UDP port 47892 + fusion même IP publique."""

    def __init__(
        self,
        *,
        device_id: str,
        device_name: str,
        device_type: str = "pc",
        app_version: str = "",
        http_port: int = 0,
        udp_port: int = NEARBY_UDP_PORT,
        announce_interval: float = NEARBY_ANNOUNCE_INTERVAL,
        peer_ttl: float = NEARBY_DEVICE_TTL,
        on_nearby_changed: Optional[NearbyChangedCallback] = None,
        on_udp_peer_found: Optional[UdpPeerFoundCallback] = None,
    ) -> None:
        self.device_id = device_id
        self.device_name = device_name
        self.device_type = "mobile" if str(device_type).lower() == "mobile" else "pc"
        self.app_version = app_version
        self.http_port = int(http_port or 0)
        self.udp_port = int(udp_port)
        self.announce_interval = float(announce_interval)
        self.peer_ttl = float(peer_ttl)
        self.on_nearby_changed = on_nearby_changed
        self.on_udp_peer_found = on_udp_peer_found

        self._lock = threading.Lock()
        self._udp_devices: dict[str, NearbyDevice] = {}
        self._signaling_devices: dict[str, NearbyDevice] = {}
        self._last_snapshot_key: str = ""
        self._stop_event = threading.Event()
        self._sock: Optional[socket.socket] = None
        self._listen_thread: Optional[threading.Thread] = None
        self._announce_thread: Optional[threading.Thread] = None
        self.active = False

    @property
    def nearby_devices(self) -> dict[str, dict[str, Any]]:
        return self.get_nearby_devices()

    def start(self) -> bool:
        if self.active:
            return True
        self._stop_event.clear()
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.bind(("0.0.0.0", self.udp_port))
            sock.settimeout(0.5)
        except OSError as exc:
            logger.warning("Découverte à proximité UDP %d indisponible: %s", self.udp_port, exc)
            try:
                sock.close()
            except OSError:
                pass
            return False

        self._sock = sock
        self.active = True
        self._listen_thread = threading.Thread(target=self._listen_loop, name="NetDropNearbyListen", daemon=True)
        self._announce_thread = threading.Thread(target=self._announce_loop, name="NetDropNearbyAnnounce", daemon=True)
        self._listen_thread.start()
        self._announce_thread.start()
        self.scan_now()
        return True

    def stop(self) -> None:
        self._stop_event.set()
        self.active = False
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        if self._listen_thread is not None:
            self._listen_thread.join(timeout=1.5)
            self._listen_thread = None
        if self._announce_thread is not None:
            self._announce_thread.join(timeout=1.5)
            self._announce_thread = None

    def update_identity(
        self,
        *,
        device_name: Optional[str] = None,
        http_port: Optional[int] = None,
        app_version: Optional[str] = None,
    ) -> None:
        if device_name is not None:
            self.device_name = device_name
        if http_port is not None:
            self.http_port = int(http_port or 0)
        if app_version is not None:
            self.app_version = app_version
        if self.active:
            self._broadcast_packet("announce")

    def _build_packet(self, action: str) -> bytes:
        payload = {
            "app": NEARBY_APP_TAG,
            "action": action,
            "id": self.device_id,
            "name": self.device_name,
            "type": self.device_type,
            "version": self.app_version,
            "http_port": self.http_port,
        }
        return json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def _broadcast_packet(self, action: str) -> None:
        sock = self._sock
        if sock is None:
            return
        raw = self._build_packet(action)
        for target in _broadcast_targets():
            try:
                sock.sendto(raw, (target, self.udp_port))
            except OSError:
                pass

    def scan_now(self) -> None:
        """Diffuse immédiatement une sonde 'scan' UDP pour obtenir les réponses instantanément."""
        self._prune_expired()
        self._broadcast_packet("scan")

    def update_signaling_nearby(self, peers: list[dict[str, Any]]) -> None:
        """Met à jour les appareils détectés via la même IP publique (secours signalisation)."""
        now = time.monotonic()
        updated: dict[str, NearbyDevice] = {}
        for item in peers or []:
            if not isinstance(item, dict):
                continue
            pid = str(item.get("id") or item.get("peer_id") or "").strip()
            if not pid or pid == self.device_id:
                continue
            dtype = "mobile" if str(item.get("type") or item.get("device_type") or "pc").lower() == "mobile" else "pc"
            try:
                hport = int(item.get("http_port") or 0)
            except (TypeError, ValueError):
                hport = 0
            updated[pid] = NearbyDevice(
                id=pid,
                name=str(item.get("name") or pid).strip(),
                type=dtype,
                version=str(item.get("version") or ""),
                ip="",
                http_port=hport,
                source="same_ip",
                last_seen=now,
            )
        with self._lock:
            self._signaling_devices = updated
        self._emit_if_changed()

    def clear_signaling_nearby(self) -> None:
        with self._lock:
            had_any = bool(self._signaling_devices)
            self._signaling_devices.clear()
        if had_any:
            self._emit_if_changed()

    def get_nearby_devices(self) -> dict[str, dict[str, Any]]:
        """Fusionne les appareils UDP (prioritaires) et ceux de la même IP publique."""
        with self._lock:
            merged: dict[str, dict[str, Any]] = {}
            for pid, dev in self._signaling_devices.items():
                merged[pid] = dev.to_dict()
            for pid, dev in self._udp_devices.items():
                merged[pid] = dev.to_dict()
            return merged

    def _emit_if_changed(self) -> None:
        snapshot = self.get_nearby_devices()
        key = json.dumps(snapshot, sort_keys=True, ensure_ascii=False)
        with self._lock:
            if key == self._last_snapshot_key:
                return
            self._last_snapshot_key = key
        if self.on_nearby_changed is not None:
            try:
                self.on_nearby_changed(snapshot)
            except Exception:
                pass

    def _prune_expired(self) -> None:
        now = time.monotonic()
        expired = False
        with self._lock:
            for pid in list(self._udp_devices.keys()):
                if (now - self._udp_devices[pid].last_seen) > self.peer_ttl:
                    del self._udp_devices[pid]
                    expired = True
        if expired:
            self._emit_if_changed()

    def _announce_loop(self) -> None:
        while not self._stop_event.is_set():
            self._broadcast_packet("announce")
            self._prune_expired()
            self._stop_event.wait(self.announce_interval)

    def _listen_loop(self) -> None:
        while not self._stop_event.is_set():
            sock = self._sock
            if sock is None:
                break
            try:
                data, addr = sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                msg = json.loads(data.decode("utf-8"))
            except Exception:
                continue
            if not isinstance(msg, dict) or msg.get("app") != NEARBY_APP_TAG:
                continue
            pid = str(msg.get("id") or "").strip()
            if not pid or pid == self.device_id:
                continue

            action = str(msg.get("action") or "announce").lower()
            if action == "scan":
                try:
                    sock.sendto(self._build_packet("announce"), addr)
                except OSError:
                    pass

            dtype = "mobile" if str(msg.get("type") or "pc").lower() == "mobile" else "pc"
            name = str(msg.get("name") or pid).strip()
            version = str(msg.get("version") or "").strip()
            try:
                http_port = int(msg.get("http_port") or 0)
            except (TypeError, ValueError):
                http_port = 0
            sender_ip = addr[0]

            with self._lock:
                self._udp_devices[pid] = NearbyDevice(
                    id=pid,
                    name=name,
                    type=dtype,
                    version=version,
                    ip=sender_ip,
                    http_port=http_port,
                    source="udp",
                    last_seen=time.monotonic(),
                )
            if http_port > 0 and self.on_udp_peer_found is not None:
                try:
                    self.on_udp_peer_found(pid, name, dtype, sender_ip, http_port)
                except Exception:
                    pass
            self._emit_if_changed()
