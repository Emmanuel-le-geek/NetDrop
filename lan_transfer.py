"""NetDrop — Découverte LAN (UDP broadcast) et transfert direct TCP/HTTP (100% hors ligne).

Fonctionnalités :
- Découverte automatique sur le réseau local (et point d'accès mobile) via UDP broadcast port 47890 ;
- Mini serveur HTTP local multi-threadé port 47891 avec `/ping` et `/upload` en streaming direct ;
- Contrôle d'intégrité SHA-256 bout en bout (rejet HTTP 422 et suppression du .part si invalide) ;
- Protection stricte contre le path traversal et respect du bac à sable Explorateur (`target_dir`) ;
- Throttling des événements de progression à 200 ms ;
- Zéro dépendance externe (stdlib Python uniquement, compatible Windows & macOS).
"""

from __future__ import annotations

import hashlib
import http.client
import ipaddress
import json
import logging
import os
import posixpath
import shutil
import socket
import sys
import threading
import time
import urllib.parse
import uuid
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger("netdrop.lan")

LAN_PROTO = "netdrop-lan-v1"
LAN_DISCOVERY_PORT = 47890
LAN_HTTP_PORT = 47891
LAN_STREAM_CHUNK = 1024 * 1024  # 1 Mo
LAN_ANNOUNCE_INTERVAL = 3.0
LAN_PEER_TTL = 12.0
LAN_PROGRESS_INTERVAL = 0.2  # 200 ms
LAN_SOCKET_BUFFER = 4 * 1024 * 1024  # 4 Mo

_CORS_HEADERS = (
    ("Access-Control-Allow-Origin", "*"),
    ("Access-Control-Allow-Methods", "GET, POST, OPTIONS"),
    (
        "Access-Control-Allow-Headers",
        "Content-Type, X-NetDrop-Filename, X-NetDrop-RelPath, X-NetDrop-Sha256, "
        "X-NetDrop-Size, X-NetDrop-Sender-Id, X-NetDrop-Sender-Name, "
        "X-NetDrop-Target-Dir, X-NetDrop-Transfer-Id, X-NetDrop-Root-Name, "
        "X-NetDrop-Is-Folder, X-NetDrop-Total-Bytes, X-NetDrop-Offset",
    ),
    ("Access-Control-Allow-Private-Network", "true"),
)

EventCallback = Callable[[dict[str, Any]], None]
PeersChangedCallback = Callable[[dict[str, dict[str, Any]]], None]
AuthorizeTargetCallback = Callable[[str, str], tuple[bool, str, Optional[Path]]]


def is_private_lan_ip(ip_str: str) -> bool:
    """Retourne True si l'adresse IPv4 appartient à un réseau privé RFC1918 ou loopback."""
    try:
        addr = ipaddress.ip_address(str(ip_str).strip())
    except ValueError:
        return False
    if addr.version != 4:
        return False
    return bool(addr.is_private or addr.is_loopback)


def get_local_ipv4_addresses() -> list[str]:
    """Retourne les adresses IPv4 locales actives (fonctionne même sans accès Internet)."""
    found: list[str] = []

    def _add(ip: str) -> None:
        ip = (ip or "").strip()
        if not ip or ip.startswith("127.") or ip.startswith("169.254.") or ip == "0.0.0.0":
            return
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            return
        if addr.version == 4 and ip not in found:
            found.append(ip)

    # Méthode 1 : table de routage UDP (aucun paquet envoyé)
    for target in ("10.255.255.255", "192.168.1.1", "8.8.8.8"):
        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.connect((target, 80))
            _add(sock.getsockname()[0])
        except OSError:
            pass
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass

    # Méthode 2 : résolution du nom d'hôte local (couvre aussi hotspot / LAN isolé)
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            if info and info[4]:
                _add(str(info[4][0]))
    except OSError:
        pass

    return found


def get_primary_lan_ip() -> str:
    """Retourne l'adresse IPv4 LAN principale (ou 127.0.0.1 si aucune interface active)."""
    ips = get_local_ipv4_addresses()
    for ip in ips:
        if ip.startswith("192.168."):
            return ip
    for ip in ips:
        if ip.startswith("10.") or ip.startswith("172."):
            return ip
    return ips[0] if ips else "127.0.0.1"


def _get_broadcast_targets() -> list[str]:
    targets = ["255.255.255.255"]
    for ip in get_local_ipv4_addresses():
        parts = ip.split(".")
        if len(parts) == 4:
            bcast = f"{parts[0]}.{parts[1]}.{parts[2]}.255"
            if bcast not in targets:
                targets.append(bcast)
    return targets


def _sanitize_rel_path(rel_path: str) -> str:
    normalized = (rel_path or "fichier").replace("\\", "/").strip()
    while normalized.startswith("/"):
        normalized = normalized[1:]
    if not normalized:
        raise ValueError("Nom de fichier vide.")
    parts = [p for p in normalized.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise ValueError("Chemin relatif non autorisé.")
    clean = posixpath.normpath("/".join(parts))
    if clean.startswith("../") or clean == "..":
        raise ValueError("Chemin relatif non autorisé.")
    return clean


def _make_unique_path(base_dir: Path, name: str) -> Path:
    candidate = base_dir / name
    if not candidate.exists():
        return candidate
    p = Path(name)
    stem = p.stem if p.suffix else name
    suffix = p.suffix
    counter = 1
    while True:
        candidate = base_dir / f"{stem} ({counter}){suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def _decode_header(value: Optional[str], default: str = "") -> str:
    if not value:
        return default
    try:
        return urllib.parse.unquote(value)
    except Exception:
        return value


def _encode_header(value: str) -> str:
    return urllib.parse.quote(str(value), safe="")


@dataclass
class LanPeer:
    device_id: str
    device_name: str
    device_type: str
    ip: str
    http_port: int = LAN_HTTP_PORT
    last_seen: float = field(default_factory=time.monotonic)
    manual: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "device_id": self.device_id,
            "device_name": self.device_name,
            "device_type": self.device_type,
            "ip": self.ip,
            "http_port": self.http_port,
            "transport": "lan_http",
            "manual": self.manual,
        }


class _LanProgressTracker:
    def __init__(self, total_bytes: int, interval: float = LAN_PROGRESS_INTERVAL) -> None:
        self.total_bytes = max(0, total_bytes)
        self.interval = interval
        self.last_time = time.monotonic()
        self.last_bytes = 0
        self.last_emit = 0.0
        self.ema_bps = 0.0

    def update(self, current_bytes: int, force: bool = False) -> Optional[tuple[float, Optional[float]]]:
        now = time.monotonic()
        if not force and (now - self.last_emit) < self.interval:
            return None
        dt = now - self.last_time
        if dt >= 0.05:
            delta = max(0, current_bytes - self.last_bytes)
            inst_bps = delta / dt
            self.ema_bps = inst_bps if self.ema_bps <= 0 else (0.35 * inst_bps + 0.65 * self.ema_bps)
            self.last_time = now
            self.last_bytes = current_bytes
        self.last_emit = now
        speed_mbps = self.ema_bps / (1024 * 1024)
        remaining = max(0, self.total_bytes - current_bytes)
        eta = (remaining / self.ema_bps) if self.ema_bps > 1024 else None
        return speed_mbps, eta


def _emit_progress(
    on_event: Optional[EventCallback],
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
    cancelled_by: str = "",
    paused_by: str = "",
) -> None:
    if on_event is None:
        return
    progress = (
        1.0
        if total_bytes == 0 and status == "completed"
        else (min(1.0, transferred_bytes / total_bytes) if total_bytes > 0 else 0.0)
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
        "transport": "lan_http",
    }
    if duration_seconds is not None:
        payload["duration_seconds"] = duration_seconds
    if avg_speed_mbps is not None:
        payload["avg_speed_mbps"] = avg_speed_mbps
    if cancelled_by:
        payload["cancelled_by"] = cancelled_by
    if paused_by:
        payload["paused_by"] = paused_by
    try:
        on_event(payload)
    except Exception:
        pass


class _NetDropHTTPServer(ThreadingHTTPServer):
    # Sur Windows, SO_REUSEADDR permet à 2 sockets de binder le même port TCP 47891 !
    allow_reuse_address = sys.platform != "win32"
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], handler_cls: type[BaseHTTPRequestHandler], owner: LanHttpServer):
        self.owner = owner
        super().__init__(server_address, handler_cls)


class _LanRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        logger.debug("LAN HTTP %s - %s", self.address_string(), format % args)

    def _send_cors_headers(self) -> None:
        for k, v in _CORS_HEADERS:
            self.send_header(k, v)

    def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._send_cors_headers()
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self._send_cors_headers()
        self.end_headers()

    def do_GET(self) -> None:
        path = urllib.parse.urlsplit(self.path).path
        if path == "/ping":
            owner: LanHttpServer = self.server.owner  # type: ignore[attr-defined]
            self._send_json(
                200,
                {
                    "ok": True,
                    "app": "NetDrop",
                    "proto": LAN_PROTO,
                    "device_id": owner.device_id,
                    "device_name": owner.device_name,
                    "device_type": owner.device_type,
                    "http_port": owner.bound_port,
                    "lan_ip": get_primary_lan_ip(),
                },
            )
            return
        self._send_json(404, {"ok": False, "error": "Endpoint inconnu."})

    def do_POST(self) -> None:
        path = urllib.parse.urlsplit(self.path).path
        if path == "/upload/init":
            self._handle_upload_init()
            return
        if path == "/upload/chunk":
            self._handle_upload_chunk()
            return
        if path == "/upload/pause":
            self._handle_upload_pause()
            return
        if path == "/upload/resume":
            self._handle_upload_resume()
            return
        if path == "/upload/finish":
            self._handle_upload_finish()
            return
        if path == "/upload/cancel":
            self._handle_upload_cancel()
            return
        if path != "/upload":
            self._send_json(404, {"ok": False, "error": "Endpoint inconnu."})
            return

        owner: LanHttpServer = self.server.owner  # type: ignore[attr-defined]
        raw_filename = _decode_header(self.headers.get("X-NetDrop-Filename"), "fichier")
        raw_rel_path = _decode_header(self.headers.get("X-NetDrop-RelPath"), raw_filename)
        expected_sha = _decode_header(self.headers.get("X-NetDrop-Sha256"), "").strip().lower()
        sender_id = _decode_header(self.headers.get("X-NetDrop-Sender-Id"), self.client_address[0])
        sender_name = _decode_header(self.headers.get("X-NetDrop-Sender-Name"), sender_id)
        transfer_id = _decode_header(self.headers.get("X-NetDrop-Transfer-Id"), uuid.uuid4().hex)
        target_dir_raw = _decode_header(self.headers.get("X-NetDrop-Target-Dir"), "").strip()
        root_name_raw = _decode_header(self.headers.get("X-NetDrop-Root-Name"), "").strip()
        is_folder = _decode_header(self.headers.get("X-NetDrop-Is-Folder"), "0") in ("1", "true", "yes")

        try:
            content_length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            self._send_json(400, {"ok": False, "error": "Content-Length invalide."})
            return
        if content_length < 0:
            self._send_json(400, {"ok": False, "error": "Content-Length négatif."})
            return

        try:
            safe_rel = _sanitize_rel_path(raw_rel_path)
            safe_name = Path(safe_rel).name or "fichier"
            if not safe_name or safe_name in (".", ".."):
                raise ValueError("Nom de fichier invalide.")
        except ValueError as exc:
            self._send_json(400, {"ok": False, "error": str(exc)})
            return

        # Vérification des permissions Explorateur si un dossier cible précis est demandé
        dest_base = owner.receive_dir
        if target_dir_raw:
            if owner.authorize_target_dir is None:
                self._send_json(403, {"ok": False, "error": "Dépôt ciblé non autorisé."})
                return
            allowed, err_msg, resolved_dir = owner.authorize_target_dir(sender_id, target_dir_raw)
            if not allowed or resolved_dir is None:
                self._send_json(403, {"ok": False, "error": err_msg or "Accès refusé."})
                return
            dest_base = resolved_dir

        dest_base.mkdir(parents=True, exist_ok=True)
        partial_dir = owner.receive_dir / ".netdrop_partial" / f"lan_{transfer_id}"
        partial_dir.mkdir(parents=True, exist_ok=True)
        part_path = partial_dir / f"{uuid.uuid4().hex}.part"

        item_label = root_name_raw or safe_name
        tracker = _LanProgressTracker(content_length)
        started_at = time.monotonic()
        received = 0
        hasher = hashlib.sha256()

        _emit_progress(
            owner.on_event,
            transfer_id=transfer_id,
            direction="receive",
            peer_id=sender_id,
            peer_name=sender_name,
            item_name=item_label,
            is_folder=is_folder,
            total_bytes=content_length,
            transferred_bytes=0,
            speed_mbps=0.0,
            eta_seconds=None,
            status="transferring",
        )

        # Agrandir le tampon TCP entrant
        try:
            self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, LAN_SOCKET_BUFFER)
        except OSError:
            pass

        try:
            with part_path.open("wb", buffering=LAN_STREAM_CHUNK) as fh:
                remaining = content_length
                while remaining > 0:
                    chunk = self.rfile.read(min(LAN_STREAM_CHUNK, remaining))
                    if not chunk:
                        break
                    fh.write(chunk)
                    hasher.update(chunk)
                    received += len(chunk)
                    remaining -= len(chunk)

                    metrics = tracker.update(received)
                    if metrics is not None:
                        spd, eta = metrics
                        _emit_progress(
                            owner.on_event,
                            transfer_id=transfer_id,
                            direction="receive",
                            peer_id=sender_id,
                            peer_name=sender_name,
                            item_name=item_label,
                            is_folder=is_folder,
                            total_bytes=content_length,
                            transferred_bytes=received,
                            speed_mbps=spd,
                            eta_seconds=eta,
                            status="transferring",
                        )

            if received != content_length:
                part_path.unlink(missing_ok=True)
                shutil.rmtree(partial_dir, ignore_errors=True)
                err = f"Réception incomplète ({received}/{content_length} octets)."
                _emit_progress(
                    owner.on_event,
                    transfer_id=transfer_id,
                    direction="receive",
                    peer_id=sender_id,
                    peer_name=sender_name,
                    item_name=item_label,
                    is_folder=is_folder,
                    total_bytes=content_length,
                    transferred_bytes=received,
                    speed_mbps=0.0,
                    eta_seconds=None,
                    status="failed",
                    error=err,
                )
                self._send_json(422, {"ok": False, "error": err})
                return

            computed_sha = hasher.hexdigest().lower()
            if expected_sha and computed_sha != expected_sha:
                part_path.unlink(missing_ok=True)
                shutil.rmtree(partial_dir, ignore_errors=True)
                err = f"Empreinte SHA-256 invalide (attendu {expected_sha[:10]}..., reçu {computed_sha[:10]}...)."
                _emit_progress(
                    owner.on_event,
                    transfer_id=transfer_id,
                    direction="receive",
                    peer_id=sender_id,
                    peer_name=sender_name,
                    item_name=item_label,
                    is_folder=is_folder,
                    total_bytes=content_length,
                    transferred_bytes=received,
                    speed_mbps=0.0,
                    eta_seconds=None,
                    status="failed",
                    error=err,
                )
                self._send_json(422, {"ok": False, "error": err, "sha256": computed_sha})
                return

            if is_folder and "/" in safe_rel:
                target_path = (dest_base / Path(safe_rel)).resolve()
                if not str(target_path).startswith(str(dest_base.resolve())):
                    raise ValueError("Tentative de sortie du dossier de réception.")
                target_path.parent.mkdir(parents=True, exist_ok=True)
                dest_path = _make_unique_path(target_path.parent, target_path.name)
            else:
                dest_path = _make_unique_path(dest_base, safe_name)

            shutil.move(str(part_path), str(dest_path))
            shutil.rmtree(partial_dir, ignore_errors=True)

            duration_s = max(0.001, time.monotonic() - started_at)
            avg_speed = (received / (1024 * 1024)) / duration_s
            saved_str = str(dest_path)
            logger.info(
                "Transfert LAN terminé (receive <- %s [%s]): %s (%.2f Mo) en %.2fs — débit moyen %.2f Mo/s (SHA-256 OK)",
                sender_name,
                self.client_address[0],
                dest_path.name,
                received / (1024 * 1024),
                duration_s,
                avg_speed,
            )

            _emit_progress(
                owner.on_event,
                transfer_id=transfer_id,
                direction="receive",
                peer_id=sender_id,
                peer_name=sender_name,
                item_name=item_label,
                is_folder=is_folder,
                total_bytes=content_length,
                transferred_bytes=received,
                speed_mbps=avg_speed,
                eta_seconds=0.0,
                status="completed",
                saved_path=saved_str,
                duration_seconds=round(duration_s, 3),
                avg_speed_mbps=round(avg_speed, 2),
            )
            if owner.on_event is not None:
                if target_dir_raw:
                    owner.on_event(
                        {
                            "type": "remote_fs_activity",
                            "peer_id": sender_id,
                            "peer_name": sender_name,
                            "action": "fs_upload_here",
                            "path": saved_str,
                        }
                    )
                owner.on_event(
                    {
                        "type": "transfer_completed",
                        "transfer_id": transfer_id,
                        "direction": "receive",
                        "peer_id": sender_id,
                        "peer_name": sender_name,
                        "item_name": item_label,
                        "total_bytes": received,
                        "saved_path": saved_str,
                        "sha256": computed_sha,
                        "duration_seconds": round(duration_s, 3),
                        "avg_speed_mbps": round(avg_speed, 2),
                        "transport": "lan_http",
                    }
                )
            self._send_json(
                200,
                {
                    "ok": True,
                    "saved_path": saved_str,
                    "file_name": dest_path.name,
                    "sha256": computed_sha,
                    "size": received,
                    "duration_seconds": round(duration_s, 3),
                    "avg_speed_mbps": round(avg_speed, 2),
                },
            )
        except Exception as exc:
            part_path.unlink(missing_ok=True)
            shutil.rmtree(partial_dir, ignore_errors=True)
            logger.warning("Erreur /upload LAN: %s", exc)
            _emit_progress(
                owner.on_event,
                transfer_id=transfer_id,
                direction="receive",
                peer_id=sender_id,
                peer_name=sender_name,
                item_name=item_label,
                is_folder=is_folder,
                total_bytes=content_length,
                transferred_bytes=received,
                speed_mbps=0.0,
                eta_seconds=None,
                status="failed",
                error=str(exc),
            )
            try:
                self._send_json(500, {"ok": False, "error": str(exc)})
            except Exception:
                pass

    def _drain_request_body(self) -> None:
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = 0
        remaining = max(0, length)
        while remaining > 0:
            data = self.rfile.read(min(65536, remaining))
            if not data:
                break
            remaining -= len(data)

    def _handle_upload_init(self) -> None:
        self._drain_request_body()
        owner: LanHttpServer = self.server.owner  # type: ignore[attr-defined]
        raw_filename = _decode_header(self.headers.get("X-NetDrop-Filename"), "fichier")
        raw_rel_path = _decode_header(self.headers.get("X-NetDrop-RelPath"), raw_filename)
        sender_id = _decode_header(self.headers.get("X-NetDrop-Sender-Id"), self.client_address[0])
        sender_name = _decode_header(self.headers.get("X-NetDrop-Sender-Name"), sender_id)
        transfer_id = _decode_header(self.headers.get("X-NetDrop-Transfer-Id"), uuid.uuid4().hex)
        target_dir_raw = _decode_header(self.headers.get("X-NetDrop-Target-Dir"), "").strip()
        root_name_raw = _decode_header(self.headers.get("X-NetDrop-Root-Name"), "").strip()
        is_folder = _decode_header(self.headers.get("X-NetDrop-Is-Folder"), "0") in ("1", "true", "yes")
        raw_total = self.headers.get("X-NetDrop-Total-Bytes") or self.headers.get("X-NetDrop-Size") or "0"
        try:
            total_bytes = int(raw_total)
        except ValueError:
            self._send_json(400, {"ok": False, "error": "Taille totale invalide."})
            return
        if total_bytes < 0:
            self._send_json(400, {"ok": False, "error": "Taille totale négative."})
            return
        try:
            safe_rel = _sanitize_rel_path(raw_rel_path)
            safe_name = Path(safe_rel).name or "fichier"
            if not safe_name or safe_name in (".", ".."):
                raise ValueError("Nom de fichier invalide.")
        except ValueError as exc:
            self._send_json(400, {"ok": False, "error": str(exc)})
            return

        dest_base = owner.receive_dir
        if target_dir_raw:
            if owner.authorize_target_dir is None:
                self._send_json(403, {"ok": False, "error": "Dépôt ciblé non autorisé."})
                return
            allowed, err_msg, resolved_dir = owner.authorize_target_dir(sender_id, target_dir_raw)
            if not allowed or resolved_dir is None:
                self._send_json(403, {"ok": False, "error": err_msg or "Accès refusé."})
                return
            dest_base = resolved_dir

        dest_base.mkdir(parents=True, exist_ok=True)
        partial_dir = owner.receive_dir / ".netdrop_partial" / f"lan_{transfer_id}"
        partial_dir.mkdir(parents=True, exist_ok=True)
        part_path = partial_dir / f"{uuid.uuid4().hex}.part"
        fh = part_path.open("wb", buffering=LAN_STREAM_CHUNK)
        item_label = root_name_raw or safe_name

        sess: dict[str, Any] = {
            "transfer_id": transfer_id,
            "sender_id": sender_id,
            "sender_name": sender_name,
            "safe_rel": safe_rel,
            "safe_name": safe_name,
            "item_label": item_label,
            "is_folder": is_folder,
            "target_dir_raw": target_dir_raw,
            "dest_base": dest_base,
            "partial_dir": partial_dir,
            "part_path": part_path,
            "fh": fh,
            "hasher": hashlib.sha256(),
            "tracker": _LanProgressTracker(total_bytes),
            "total_bytes": total_bytes,
            "received": 0,
            "started_at": time.monotonic(),
            "lock": threading.Lock(),
            "cancelled": False,
            "paused": False,
        }
        with owner._chunked_lock:
            old = owner._chunked_sessions.pop(transfer_id, None)
            owner._chunked_sessions[transfer_id] = sess
        if old is not None:
            try:
                old["fh"].close()
            except Exception:
                pass
            shutil.rmtree(old["partial_dir"], ignore_errors=True)

        _emit_progress(
            owner.on_event,
            transfer_id=transfer_id,
            direction="receive",
            peer_id=sender_id,
            peer_name=sender_name,
            item_name=item_label,
            is_folder=is_folder,
            total_bytes=total_bytes,
            transferred_bytes=0,
            speed_mbps=0.0,
            eta_seconds=None,
            status="transferring",
        )
        self._send_json(200, {"ok": True, "transfer_id": transfer_id})

    def _handle_upload_chunk(self) -> None:
        owner: LanHttpServer = self.server.owner  # type: ignore[attr-defined]
        transfer_id = _decode_header(self.headers.get("X-NetDrop-Transfer-Id"), "").strip()
        try:
            content_length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            self._send_json(400, {"ok": False, "error": "Content-Length invalide."})
            return
        with owner._chunked_lock:
            sess = owner._chunked_sessions.get(transfer_id)
        if sess is None or sess.get("cancelled"):
            self._drain_request_body()
            self._send_json(404, {"ok": False, "error": "Session de transfert introuvable ou annulée."})
            return

        raw_offset = self.headers.get("X-NetDrop-Offset")
        req_offset: Optional[int] = None
        if raw_offset is not None and str(raw_offset).strip() != "":
            try:
                req_offset = int(raw_offset)
            except ValueError:
                req_offset = None

        remaining = max(0, content_length)
        written_here = 0
        with sess["lock"]:
            if sess.get("cancelled"):
                self._drain_request_body()
                self._send_json(409, {"ok": False, "error": "Transfert annulé."})
                return
            if sess.get("paused"):
                self._drain_request_body()
                self._send_json(409, {"ok": False, "paused": True, "bytes_received": int(sess["received"])})
                return
            if req_offset is not None:
                cur_rec = int(sess["received"])
                if req_offset < cur_rec:
                    self._drain_request_body()
                    self._send_json(200, {"ok": True, "received": cur_rec, "bytes_received": cur_rec, "skipped": True})
                    return
                if req_offset > cur_rec:
                    self._drain_request_body()
                    self._send_json(409, {"ok": False, "error": "Offset invalide", "bytes_received": cur_rec})
                    return
            fh = sess["fh"]
            hasher = sess["hasher"]
            while remaining > 0:
                data = self.rfile.read(min(LAN_STREAM_CHUNK, remaining))
                if not data:
                    break
                fh.write(data)
                hasher.update(data)
                written_here += len(data)
                remaining -= len(data)
            sess["received"] += written_here
            received = int(sess["received"])
            metrics = sess["tracker"].update(received)

        if metrics is not None:
            spd, eta = metrics
            _emit_progress(
                owner.on_event,
                transfer_id=transfer_id,
                direction="receive",
                peer_id=sess["sender_id"],
                peer_name=sess["sender_name"],
                item_name=sess["item_label"],
                is_folder=sess["is_folder"],
                total_bytes=int(sess["total_bytes"]),
                transferred_bytes=received,
                speed_mbps=spd,
                eta_seconds=eta,
                status="transferring",
            )
        self._send_json(200, {"ok": True, "received": received, "chunk_bytes": written_here})

    def _handle_upload_finish(self) -> None:
        self._drain_request_body()
        owner: LanHttpServer = self.server.owner  # type: ignore[attr-defined]
        transfer_id = _decode_header(self.headers.get("X-NetDrop-Transfer-Id"), "").strip()
        expected_sha = _decode_header(self.headers.get("X-NetDrop-Sha256"), "").strip().lower()
        with owner._chunked_lock:
            sess = owner._chunked_sessions.pop(transfer_id, None)
        if sess is None or sess.get("cancelled"):
            self._send_json(404, {"ok": False, "error": "Session introuvable ou annulée."})
            return

        with sess["lock"]:
            try:
                sess["fh"].flush()
                sess["fh"].close()
            except Exception:
                pass
            received = int(sess["received"])
            total_bytes = int(sess["total_bytes"])
            computed_sha = sess["hasher"].hexdigest().lower()

        part_path: Path = sess["part_path"]
        partial_dir: Path = sess["partial_dir"]
        if received != total_bytes:
            part_path.unlink(missing_ok=True)
            shutil.rmtree(partial_dir, ignore_errors=True)
            err = f"Réception incomplète ({received}/{total_bytes} octets)."
            _emit_progress(
                owner.on_event,
                transfer_id=transfer_id,
                direction="receive",
                peer_id=sess["sender_id"],
                peer_name=sess["sender_name"],
                item_name=sess["item_label"],
                is_folder=sess["is_folder"],
                total_bytes=total_bytes,
                transferred_bytes=received,
                speed_mbps=0.0,
                eta_seconds=None,
                status="failed",
                error=err,
            )
            self._send_json(422, {"ok": False, "error": err})
            return

        if expected_sha and computed_sha != expected_sha:
            part_path.unlink(missing_ok=True)
            shutil.rmtree(partial_dir, ignore_errors=True)
            err = f"Empreinte SHA-256 invalide (attendu {expected_sha[:10]}..., reçu {computed_sha[:10]}...)."
            _emit_progress(
                owner.on_event,
                transfer_id=transfer_id,
                direction="receive",
                peer_id=sess["sender_id"],
                peer_name=sess["sender_name"],
                item_name=sess["item_label"],
                is_folder=sess["is_folder"],
                total_bytes=total_bytes,
                transferred_bytes=received,
                speed_mbps=0.0,
                eta_seconds=None,
                status="failed",
                error=err,
            )
            self._send_json(422, {"ok": False, "error": err, "sha256": computed_sha})
            return

        dest_base: Path = sess["dest_base"]
        safe_rel: str = sess["safe_rel"]
        safe_name: str = sess["safe_name"]
        if sess["is_folder"] and "/" in safe_rel:
            target_path = (dest_base / Path(safe_rel)).resolve()
            if not str(target_path).startswith(str(dest_base.resolve())):
                part_path.unlink(missing_ok=True)
                shutil.rmtree(partial_dir, ignore_errors=True)
                self._send_json(400, {"ok": False, "error": "Tentative de sortie du dossier de réception."})
                return
            target_path.parent.mkdir(parents=True, exist_ok=True)
            dest_path = _make_unique_path(target_path.parent, target_path.name)
        else:
            dest_path = _make_unique_path(dest_base, safe_name)

        shutil.move(str(part_path), str(dest_path))
        shutil.rmtree(partial_dir, ignore_errors=True)

        duration_s = max(0.001, time.monotonic() - float(sess["started_at"]))
        avg_speed = (received / (1024 * 1024)) / duration_s
        saved_str = str(dest_path)
        _emit_progress(
            owner.on_event,
            transfer_id=transfer_id,
            direction="receive",
            peer_id=sess["sender_id"],
            peer_name=sess["sender_name"],
            item_name=sess["item_label"],
            is_folder=sess["is_folder"],
            total_bytes=total_bytes,
            transferred_bytes=received,
            speed_mbps=avg_speed,
            eta_seconds=0.0,
            status="completed",
            saved_path=saved_str,
            duration_seconds=round(duration_s, 3),
            avg_speed_mbps=round(avg_speed, 2),
        )
        if owner.on_event is not None:
            owner.on_event(
                {
                    "type": "transfer_completed",
                    "transfer_id": transfer_id,
                    "direction": "receive",
                    "peer_id": sess["sender_id"],
                    "peer_name": sess["sender_name"],
                    "item_name": sess["item_label"],
                    "total_bytes": received,
                    "saved_path": saved_str,
                    "sha256": computed_sha,
                    "duration_seconds": round(duration_s, 3),
                    "avg_speed_mbps": round(avg_speed, 2),
                    "transport": "lan_http",
                }
            )
        self._send_json(
            200,
            {
                "ok": True,
                "saved_path": saved_str,
                "file_name": dest_path.name,
                "sha256": computed_sha,
                "size": received,
                "duration_seconds": round(duration_s, 3),
                "avg_speed_mbps": round(avg_speed, 2),
            },
        )

    def _handle_upload_pause(self) -> None:
        self._drain_request_body()
        owner: LanHttpServer = self.server.owner  # type: ignore[attr-defined]
        transfer_id = _decode_header(self.headers.get("X-NetDrop-Transfer-Id"), "").strip()
        with owner._chunked_lock:
            sess = owner._chunked_sessions.get(transfer_id)
        if sess is None or sess.get("cancelled"):
            self._send_json(404, {"ok": False, "error": "Session introuvable ou annulée."})
            return
        with sess["lock"]:
            sess["paused"] = True
            try:
                sess["fh"].flush()
            except Exception:
                pass
            received = int(sess["received"])
        _emit_progress(
            owner.on_event,
            transfer_id=transfer_id,
            direction="receive",
            peer_id=sess["sender_id"],
            peer_name=sess["sender_name"],
            item_name=sess["item_label"],
            is_folder=sess["is_folder"],
            total_bytes=int(sess["total_bytes"]),
            transferred_bytes=received,
            speed_mbps=0.0,
            eta_seconds=None,
            status="paused",
            paused_by="remote",
        )
        self._send_json(200, {"ok": True, "paused": True, "bytes_received": received})

    def _handle_upload_resume(self) -> None:
        self._drain_request_body()
        owner: LanHttpServer = self.server.owner  # type: ignore[attr-defined]
        transfer_id = _decode_header(self.headers.get("X-NetDrop-Transfer-Id"), "").strip()
        with owner._chunked_lock:
            sess = owner._chunked_sessions.get(transfer_id)
        if sess is None or sess.get("cancelled"):
            self._send_json(404, {"ok": False, "error": "Session introuvable ou annulée."})
            return
        with sess["lock"]:
            sess["paused"] = False
            received = int(sess["received"])
            tracker = _LanProgressTracker(int(sess["total_bytes"]))
            tracker.last_bytes = received
            sess["tracker"] = tracker
        _emit_progress(
            owner.on_event,
            transfer_id=transfer_id,
            direction="receive",
            peer_id=sess["sender_id"],
            peer_name=sess["sender_name"],
            item_name=sess["item_label"],
            is_folder=sess["is_folder"],
            total_bytes=int(sess["total_bytes"]),
            transferred_bytes=received,
            speed_mbps=0.0,
            eta_seconds=None,
            status="transferring",
        )
        self._send_json(200, {"ok": True, "resumed": True, "bytes_received": received})

    def _handle_upload_cancel(self) -> None:
        self._drain_request_body()
        owner: LanHttpServer = self.server.owner  # type: ignore[attr-defined]
        transfer_id = _decode_header(self.headers.get("X-NetDrop-Transfer-Id"), "").strip()
        with owner._chunked_lock:
            sess = owner._chunked_sessions.pop(transfer_id, None)
        if sess is not None:
            with sess["lock"]:
                sess["cancelled"] = True
                try:
                    sess["fh"].close()
                except Exception:
                    pass
            shutil.rmtree(sess["partial_dir"], ignore_errors=True)
            _emit_progress(
                owner.on_event,
                transfer_id=transfer_id,
                direction="receive",
                peer_id=sess["sender_id"],
                peer_name=sess["sender_name"],
                item_name=sess["item_label"],
                is_folder=sess["is_folder"],
                total_bytes=int(sess["total_bytes"]),
                transferred_bytes=int(sess["received"]),
                speed_mbps=0.0,
                eta_seconds=None,
                status="cancelled",
                cancelled_by="remote",
            )
        elif transfer_id:
            orphan = owner.receive_dir / ".netdrop_partial" / f"lan_{transfer_id}"
            shutil.rmtree(orphan, ignore_errors=True)
        self._send_json(200, {"ok": True, "cancelled": True})


class LanHttpServer:
    """Mini serveur HTTP local de réception directe (/ping et /upload)."""

    def __init__(
        self,
        *,
        device_id: str,
        device_name: str,
        device_type: str,
        receive_dir: str | Path,
        port: int = LAN_HTTP_PORT,
        on_event: Optional[EventCallback] = None,
        authorize_target_dir: Optional[AuthorizeTargetCallback] = None,
    ) -> None:
        self.device_id = device_id
        self.device_name = device_name
        self.device_type = device_type
        self.receive_dir = Path(receive_dir).expanduser()
        self.requested_port = port
        self.bound_port = 0
        self.on_event = on_event
        self.authorize_target_dir = authorize_target_dir
        self._httpd: Optional[_NetDropHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._chunked_lock = threading.Lock()
        self._chunked_sessions: dict[str, dict[str, Any]] = {}

    def start(self) -> int:
        if self._httpd is not None:
            return self.bound_port
        try:
            self._httpd = _NetDropHTTPServer(("0.0.0.0", self.requested_port), _LanRequestHandler, self)
        except OSError as exc:
            if self.requested_port != 0:
                logger.warning("Port LAN HTTP %d occupé (%s), bascule sur un port libre.", self.requested_port, exc)
                self._httpd = _NetDropHTTPServer(("0.0.0.0", 0), _LanRequestHandler, self)
            else:
                raise
        self.bound_port = int(self._httpd.server_address[1])
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            name=f"NetDropLanHTTP-{self.bound_port}",
            daemon=True,
        )
        self._thread.start()
        logger.info("Serveur LAN HTTP actif sur http://0.0.0.0:%d (IP: %s)", self.bound_port, get_primary_lan_ip())
        return self.bound_port

    def stop(self) -> None:
        with self._chunked_lock:
            sessions = list(self._chunked_sessions.values())
            self._chunked_sessions.clear()
        for sess in sessions:
            fh = sess.get("fh")
            if fh is not None:
                try:
                    fh.close()
                except Exception:
                    pass
            pdir = sess.get("partial_dir")
            if pdir is not None:
                shutil.rmtree(pdir, ignore_errors=True)
        httpd = self._httpd
        self._httpd = None
        if httpd is not None:
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None


class LanDiscoveryService:
    """Découverte automatique sur le réseau local via UDP broadcast."""

    def __init__(
        self,
        *,
        device_id: str,
        device_name: str,
        device_type: str,
        http_port: int,
        discovery_port: int = LAN_DISCOVERY_PORT,
        announce_interval: float = LAN_ANNOUNCE_INTERVAL,
        peer_ttl: float = LAN_PEER_TTL,
        on_peers_changed: Optional[PeersChangedCallback] = None,
    ) -> None:
        self.device_id = device_id
        self.device_name = device_name
        self.device_type = device_type
        self.http_port = http_port
        self.discovery_port = discovery_port
        self.announce_interval = announce_interval
        self.peer_ttl = peer_ttl
        self.on_peers_changed = on_peers_changed

        self._lock = threading.Lock()
        self._peers: dict[str, LanPeer] = {}
        self._stop_event = threading.Event()
        self._sock: Optional[socket.socket] = None
        self._listen_thread: Optional[threading.Thread] = None
        self._announce_thread: Optional[threading.Thread] = None
        self.active = False

    def start(self) -> bool:
        if self.active:
            return True
        self._stop_event.clear()
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.bind(("0.0.0.0", self.discovery_port))
            sock.settimeout(0.5)
        except OSError as exc:
            logger.warning("Découverte UDP LAN indisponible sur le port %d: %s", self.discovery_port, exc)
            try:
                sock.close()
            except OSError:
                pass
            return False

        self._sock = sock
        self.active = True
        self._listen_thread = threading.Thread(target=self._listen_loop, name="NetDropLanListen", daemon=True)
        self._announce_thread = threading.Thread(target=self._announce_loop, name="NetDropLanAnnounce", daemon=True)
        self._listen_thread.start()
        self._announce_thread.start()
        self.send_discover_probe()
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

    def _build_announce_bytes(self) -> bytes:
        msg = {
            "proto": LAN_PROTO,
            "type": "announce",
            "device_id": self.device_id,
            "device_name": self.device_name,
            "device_type": self.device_type,
            "http_port": self.http_port,
        }
        return json.dumps(msg, ensure_ascii=False).encode("utf-8")

    def _broadcast_packet(self, payload: bytes) -> None:
        sock = self._sock
        if sock is None:
            return
        for addr in _get_broadcast_targets():
            try:
                sock.sendto(payload, (addr, self.discovery_port))
            except OSError:
                pass

    def send_announce(self) -> None:
        self._broadcast_packet(self._build_announce_bytes())

    def send_discover_probe(self) -> None:
        probe = json.dumps(
            {
                "proto": LAN_PROTO,
                "type": "discover",
                "device_id": self.device_id,
                "device_name": self.device_name,
                "device_type": self.device_type,
                "http_port": self.http_port,
            },
            ensure_ascii=False,
        ).encode("utf-8")
        self._broadcast_packet(probe)

    def register_peer(self, peer: LanPeer) -> None:
        if not peer.device_id or peer.device_id == self.device_id:
            return
        changed = False
        with self._lock:
            prev = self._peers.get(peer.device_id)
            if (
                prev is None
                or prev.ip != peer.ip
                or prev.http_port != peer.http_port
                or prev.device_name != peer.device_name
                or prev.device_type != peer.device_type
            ):
                changed = True
            self._peers[peer.device_id] = peer
        if changed:
            self._notify_changed()

    def get_peers(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {pid: p.to_dict() for pid, p in self._peers.items()}

    def get_peer(self, peer_id: str) -> Optional[LanPeer]:
        with self._lock:
            return self._peers.get(peer_id)

    def _notify_changed(self) -> None:
        if self.on_peers_changed is not None:
            try:
                self.on_peers_changed(self.get_peers())
            except Exception:
                pass

    def _prune_expired(self) -> None:
        now = time.monotonic()
        removed = False
        with self._lock:
            for pid in list(self._peers.keys()):
                p = self._peers[pid]
                if not p.manual and (now - p.last_seen) > self.peer_ttl:
                    del self._peers[pid]
                    removed = True
        if removed:
            self._notify_changed()

    def _announce_loop(self) -> None:
        while not self._stop_event.is_set():
            self.send_announce()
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
            if not isinstance(msg, dict) or msg.get("proto") != LAN_PROTO:
                continue
            pid = str(msg.get("device_id") or "").strip()
            if not pid or pid == self.device_id:
                continue
            sender_ip = addr[0]
            msg_type = msg.get("type")
            if msg_type == "discover":
                try:
                    sock.sendto(self._build_announce_bytes(), addr)
                except OSError:
                    pass
            try:
                http_port = int(msg.get("http_port") or 0)
            except (TypeError, ValueError):
                http_port = 0
            if http_port > 0:
                dtype = str(msg.get("device_type") or "pc").strip().lower()
                if dtype not in ("pc", "mobile"):
                    dtype = "pc"
                self.register_peer(
                    LanPeer(
                        device_id=pid,
                        device_name=str(msg.get("device_name") or pid).strip(),
                        device_type=dtype,
                        ip=sender_ip,
                        http_port=http_port,
                        last_seen=time.monotonic(),
                    )
                )


def ping_lan_peer(ip: str, port: int = LAN_HTTP_PORT, timeout: float = 2.0) -> Optional[LanPeer]:
    """Interroge http://<ip>:<port>/ping et retourne un LanPeer si joignable."""
    clean_ip = str(ip or "").strip()
    if not clean_ip:
        return None
    conn: Optional[http.client.HTTPConnection] = None
    try:
        conn = http.client.HTTPConnection(clean_ip, int(port), timeout=timeout)
        conn.request("GET", "/ping")
        resp = conn.getresponse()
        raw = resp.read()
        if resp.status != 200:
            return None
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict) or not data.get("ok"):
            return None
        pid = str(data.get("device_id") or "").strip()
        if not pid:
            return None
        dtype = str(data.get("device_type") or "pc").strip().lower()
        if dtype not in ("pc", "mobile"):
            dtype = "pc"
        return LanPeer(
            device_id=pid,
            device_name=str(data.get("device_name") or pid).strip(),
            device_type=dtype,
            ip=clean_ip,
            http_port=int(data.get("http_port") or port),
            last_seen=time.monotonic(),
            manual=True,
        )
    except Exception:
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _compute_file_sha256(path: Path) -> str:
    if hasattr(hashlib, "file_digest"):
        with path.open("rb", buffering=LAN_STREAM_CHUNK) as fh:
            return hashlib.file_digest(fh, "sha256").hexdigest()
    h = hashlib.sha256()
    with path.open("rb", buffering=LAN_STREAM_CHUNK) as fh:
        while True:
            blk = fh.read(LAN_STREAM_CHUNK)
            if not blk:
                break
            h.update(blk)
    return h.hexdigest()


def send_manifest_lan_http(
    *,
    manifest: dict[str, Any],
    peer: LanPeer,
    sender_id: str,
    sender_name: str,
    transfer_id: str,
    target_dir: Optional[str] = None,
    cancel_event: Optional[threading.Event] = None,
    pause_event: Optional[threading.Event] = None,
    resume_event: Optional[threading.Event] = None,
    on_event: Optional[EventCallback] = None,
) -> dict[str, Any]:
    """Envoie tous les fichiers d'un manifeste en streaming direct TCP/HTTP avec SHA-256."""
    files = list(manifest.get("files") or [])
    total_bytes = int(manifest.get("total_bytes") or 0)
    root_name = str(manifest.get("root_name") or "Fichier")
    is_folder = bool(manifest.get("is_folder", False))
    completed_bytes = 0
    started_at = time.monotonic()
    tracker = _LanProgressTracker(total_bytes)

    _emit_progress(
        on_event,
        transfer_id=transfer_id,
        direction="send",
        peer_id=peer.device_id,
        peer_name=peer.device_name,
        item_name=root_name,
        is_folder=is_folder,
        total_bytes=total_bytes,
        transferred_bytes=0,
        speed_mbps=0.0,
        eta_seconds=None,
        status="transferring",
    )

    last_resp: dict[str, Any] = {}
    for file_info in files:
        if cancel_event is not None and cancel_event.is_set():
            _emit_progress(
                on_event,
                transfer_id=transfer_id,
                direction="send",
                peer_id=peer.device_id,
                peer_name=peer.device_name,
                item_name=root_name,
                is_folder=is_folder,
                total_bytes=total_bytes,
                transferred_bytes=completed_bytes,
                speed_mbps=0.0,
                eta_seconds=None,
                status="cancelled",
            )
            return {"ok": False, "cancelled": True}

        abs_path = Path(str(file_info["abs_path"]))
        rel_path = str(file_info.get("rel_path") or abs_path.name)
        file_size = int(file_info.get("size") or abs_path.stat().st_size)
        sha_hex = _compute_file_sha256(abs_path)

        headers = {
            "Content-Type": "application/octet-stream",
            "Content-Length": str(file_size),
            "X-NetDrop-Filename": _encode_header(abs_path.name),
            "X-NetDrop-RelPath": _encode_header(rel_path),
            "X-NetDrop-Sha256": sha_hex,
            "X-NetDrop-Size": str(file_size),
            "X-NetDrop-Sender-Id": _encode_header(sender_id),
            "X-NetDrop-Sender-Name": _encode_header(sender_name),
            "X-NetDrop-Transfer-Id": _encode_header(transfer_id),
            "X-NetDrop-Root-Name": _encode_header(root_name),
            "X-NetDrop-Is-Folder": "1" if is_folder else "0",
            "X-NetDrop-Total-Bytes": str(total_bytes),
        }
        if target_dir:
            headers["X-NetDrop-Target-Dir"] = _encode_header(target_dir)

        conn = http.client.HTTPConnection(peer.ip, int(peer.http_port), timeout=60)
        try:
            conn.connect()
            if conn.sock is not None:
                try:
                    conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    conn.sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, LAN_SOCKET_BUFFER)
                except OSError:
                    pass
            conn.putrequest("POST", "/upload")
            for hk, hv in headers.items():
                conn.putheader(hk, hv)
            conn.endheaders()

            sent_in_file = 0
            with abs_path.open("rb", buffering=LAN_STREAM_CHUNK) as fh:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        _emit_progress(
                            on_event,
                            transfer_id=transfer_id,
                            direction="send",
                            peer_id=peer.device_id,
                            peer_name=peer.device_name,
                            item_name=root_name,
                            is_folder=is_folder,
                            total_bytes=total_bytes,
                            transferred_bytes=completed_bytes + sent_in_file,
                            speed_mbps=0.0,
                            eta_seconds=None,
                            status="cancelled",
                        )
                        return {"ok": False, "cancelled": True}
                    if pause_event is not None and pause_event.is_set():
                        _emit_progress(
                            on_event,
                            transfer_id=transfer_id,
                            direction="send",
                            peer_id=peer.device_id,
                            peer_name=peer.device_name,
                            item_name=root_name,
                            is_folder=is_folder,
                            total_bytes=total_bytes,
                            transferred_bytes=completed_bytes + sent_in_file,
                            speed_mbps=0.0,
                            eta_seconds=None,
                            status="paused",
                            paused_by="local",
                        )
                        while pause_event.is_set():
                            if cancel_event is not None and cancel_event.is_set():
                                break
                            if resume_event is not None:
                                resume_event.wait(timeout=0.2)
                            else:
                                time.sleep(0.2)
                        if cancel_event is not None and cancel_event.is_set():
                            _emit_progress(
                                on_event,
                                transfer_id=transfer_id,
                                direction="send",
                                peer_id=peer.device_id,
                                peer_name=peer.device_name,
                                item_name=root_name,
                                is_folder=is_folder,
                                total_bytes=total_bytes,
                                transferred_bytes=completed_bytes + sent_in_file,
                                speed_mbps=0.0,
                                eta_seconds=None,
                                status="cancelled",
                            )
                            return {"ok": False, "cancelled": True}
                        tracker = _LanProgressTracker(total_bytes)
                        tracker.last_bytes = completed_bytes + sent_in_file
                        _emit_progress(
                            on_event,
                            transfer_id=transfer_id,
                            direction="send",
                            peer_id=peer.device_id,
                            peer_name=peer.device_name,
                            item_name=root_name,
                            is_folder=is_folder,
                            total_bytes=total_bytes,
                            transferred_bytes=completed_bytes + sent_in_file,
                            speed_mbps=0.0,
                            eta_seconds=None,
                            status="transferring",
                        )
                    chunk = fh.read(LAN_STREAM_CHUNK)
                    if not chunk:
                        break
                    conn.send(chunk)
                    sent_in_file += len(chunk)
                    metrics = tracker.update(completed_bytes + sent_in_file)
                    if metrics is not None:
                        spd, eta = metrics
                        _emit_progress(
                            on_event,
                            transfer_id=transfer_id,
                            direction="send",
                            peer_id=peer.device_id,
                            peer_name=peer.device_name,
                            item_name=root_name,
                            is_folder=is_folder,
                            total_bytes=total_bytes,
                            transferred_bytes=completed_bytes + sent_in_file,
                            speed_mbps=spd,
                            eta_seconds=eta,
                            status="transferring",
                        )

            resp = conn.getresponse()
            raw_body = resp.read()
            try:
                resp_json = json.loads(raw_body.decode("utf-8")) if raw_body else {}
            except Exception:
                resp_json = {}
            if resp.status != 200 or not resp_json.get("ok"):
                raise RuntimeError(str(resp_json.get("error") or f"Erreur HTTP {resp.status}"))
            remote_sha = str(resp_json.get("sha256") or "").lower()
            if remote_sha and remote_sha != sha_hex.lower():
                raise ValueError(f"SHA-256 différent après envoi LAN ({remote_sha[:10]} != {sha_hex[:10]}).")
            last_resp = resp_json
            completed_bytes += file_size
        finally:
            try:
                conn.close()
            except Exception:
                pass

    duration_s = max(0.001, time.monotonic() - started_at)
    avg_speed = (total_bytes / (1024 * 1024)) / duration_s
    logger.info(
        "Transfert LAN terminé (send -> %s [%s:%d]): %s (%.2f Mo) en %.2fs — débit moyen %.2f Mo/s (TCP/HTTP)",
        peer.device_name,
        peer.ip,
        peer.http_port,
        root_name,
        total_bytes / (1024 * 1024),
        duration_s,
        avg_speed,
    )
    _emit_progress(
        on_event,
        transfer_id=transfer_id,
        direction="send",
        peer_id=peer.device_id,
        peer_name=peer.device_name,
        item_name=root_name,
        is_folder=is_folder,
        total_bytes=total_bytes,
        transferred_bytes=total_bytes,
        speed_mbps=avg_speed,
        eta_seconds=0.0,
        status="completed",
        duration_seconds=round(duration_s, 3),
        avg_speed_mbps=round(avg_speed, 2),
    )
    if on_event is not None:
        on_event(
            {
                "type": "transfer_completed",
                "transfer_id": transfer_id,
                "direction": "send",
                "peer_id": peer.device_id,
                "peer_name": peer.device_name,
                "item_name": root_name,
                "total_bytes": total_bytes,
                "duration_seconds": round(duration_s, 3),
                "avg_speed_mbps": round(avg_speed, 2),
                "transport": "lan_http",
            }
        )
    return {
        "ok": True,
        "duration_seconds": round(duration_s, 3),
        "avg_speed_mbps": round(avg_speed, 2),
        "saved_path": last_resp.get("saved_path", ""),
    }


class LanService:
    """Coordonne la découverte UDP LAN et le serveur HTTP de transfert direct."""

    def __init__(
        self,
        *,
        device_id: str,
        device_name: str,
        device_type: str,
        receive_dir: str | Path,
        discovery_port: int = LAN_DISCOVERY_PORT,
        http_port: int = LAN_HTTP_PORT,
        on_event: Optional[EventCallback] = None,
        on_peers_changed: Optional[PeersChangedCallback] = None,
        authorize_target_dir: Optional[AuthorizeTargetCallback] = None,
    ) -> None:
        self.device_id = device_id
        self.device_name = device_name
        self.device_type = device_type
        self.receive_dir = Path(receive_dir).expanduser()
        self.on_event = on_event
        self.on_peers_changed = on_peers_changed
        self.http_server = LanHttpServer(
            device_id=device_id,
            device_name=device_name,
            device_type=device_type,
            receive_dir=self.receive_dir,
            port=http_port,
            on_event=on_event,
            authorize_target_dir=authorize_target_dir,
        )
        self.discovery: Optional[LanDiscoveryService] = None
        self.discovery_port = discovery_port
        self._active_cancels: dict[str, threading.Event] = {}
        self._active_pauses: dict[str, threading.Event] = {}
        self._active_resumes: dict[str, threading.Event] = {}
        self._cancel_lock = threading.Lock()

    def start(self) -> dict[str, Any]:
        bound_port = self.http_server.start()
        self.discovery = LanDiscoveryService(
            device_id=self.device_id,
            device_name=self.device_name,
            device_type=self.device_type,
            http_port=bound_port,
            discovery_port=self.discovery_port,
            on_peers_changed=self._handle_peers_changed,
        )
        udp_ok = self.discovery.start()
        return {
            "lan_ip": get_primary_lan_ip(),
            "http_port": bound_port,
            "discovery_active": udp_ok,
        }

    def stop(self) -> None:
        with self._cancel_lock:
            for ev in self._active_cancels.values():
                ev.set()
            for ev in self._active_resumes.values():
                ev.set()
            self._active_cancels.clear()
            self._active_pauses.clear()
            self._active_resumes.clear()
        if self.discovery is not None:
            self.discovery.stop()
            self.discovery = None
        self.http_server.stop()

    def update_config(self, *, device_name: Optional[str] = None, receive_dir: Optional[str | Path] = None) -> None:
        if device_name is not None:
            self.device_name = device_name
            self.http_server.device_name = device_name
            if self.discovery is not None:
                self.discovery.device_name = device_name
                self.discovery.send_announce()
        if receive_dir is not None:
            p = Path(receive_dir).expanduser()
            self.receive_dir = p
            self.http_server.receive_dir = p

    def _handle_peers_changed(self, peers: dict[str, dict[str, Any]]) -> None:
        if self.on_peers_changed is not None:
            self.on_peers_changed(peers)
        if self.on_event is not None:
            self.on_event({"type": "lan_peers_updated", "peers": peers})

    def get_peers(self) -> dict[str, dict[str, Any]]:
        return self.discovery.get_peers() if self.discovery is not None else {}

    def get_peer(self, peer_id: str) -> Optional[LanPeer]:
        return self.discovery.get_peer(peer_id) if self.discovery is not None else None

    def register_manual_peer(self, ip: str, port: int = LAN_HTTP_PORT) -> Optional[LanPeer]:
        peer = ping_lan_peer(ip, port=port)
        if peer is not None and self.discovery is not None:
            self.discovery.register_peer(peer)
        return peer

    def get_lan_info(self) -> dict[str, Any]:
        return {
            "lan_ip": get_primary_lan_ip(),
            "ips": get_local_ipv4_addresses(),
            "http_port": self.http_server.bound_port,
            "discovery_port": self.discovery_port,
            "discovery_active": bool(self.discovery and self.discovery.active),
        }

    def track_cancel(self, transfer_id: str) -> threading.Event:
        ev = threading.Event()
        p_ev = threading.Event()
        r_ev = threading.Event()
        r_ev.set()
        with self._cancel_lock:
            self._active_cancels[transfer_id] = ev
            self._active_pauses[transfer_id] = p_ev
            self._active_resumes[transfer_id] = r_ev
        return ev

    def untrack_cancel(self, transfer_id: str) -> None:
        with self._cancel_lock:
            self._active_cancels.pop(transfer_id, None)
            self._active_pauses.pop(transfer_id, None)
            self._active_resumes.pop(transfer_id, None)

    def pause_transfer(self, transfer_id: str) -> bool:
        with self._cancel_lock:
            p_ev = self._active_pauses.get(transfer_id)
            r_ev = self._active_resumes.get(transfer_id)
        if p_ev is not None:
            p_ev.set()
            if r_ev is not None:
                r_ev.clear()
            return True
        with self.http_server._chunked_lock:
            sess = self.http_server._chunked_sessions.get(transfer_id)
        if sess is not None and not sess.get("cancelled"):
            with sess["lock"]:
                sess["paused"] = True
                try:
                    sess["fh"].flush()
                except Exception:
                    pass
                received = int(sess["received"])
            _emit_progress(
                self.on_event,
                transfer_id=transfer_id,
                direction="receive",
                peer_id=sess["sender_id"],
                peer_name=sess["sender_name"],
                item_name=sess["item_label"],
                is_folder=sess["is_folder"],
                total_bytes=int(sess["total_bytes"]),
                transferred_bytes=received,
                speed_mbps=0.0,
                eta_seconds=None,
                status="paused",
                paused_by="local",
            )
            return True
        return False

    def resume_transfer(self, transfer_id: str) -> bool:
        with self._cancel_lock:
            p_ev = self._active_pauses.get(transfer_id)
            r_ev = self._active_resumes.get(transfer_id)
        if p_ev is not None:
            p_ev.clear()
            if r_ev is not None:
                r_ev.set()
            return True
        with self.http_server._chunked_lock:
            sess = self.http_server._chunked_sessions.get(transfer_id)
        if sess is not None and not sess.get("cancelled"):
            with sess["lock"]:
                sess["paused"] = False
                received = int(sess["received"])
                tracker = _LanProgressTracker(int(sess["total_bytes"]))
                tracker.last_bytes = received
                sess["tracker"] = tracker
            _emit_progress(
                self.on_event,
                transfer_id=transfer_id,
                direction="receive",
                peer_id=sess["sender_id"],
                peer_name=sess["sender_name"],
                item_name=sess["item_label"],
                is_folder=sess["is_folder"],
                total_bytes=int(sess["total_bytes"]),
                transferred_bytes=received,
                speed_mbps=0.0,
                eta_seconds=None,
                status="transferring",
            )
            return True
        return False

    def cancel_transfer(self, transfer_id: str) -> bool:
        with self._cancel_lock:
            ev = self._active_cancels.get(transfer_id)
            p_ev = self._active_pauses.get(transfer_id)
            r_ev = self._active_resumes.get(transfer_id)
        if ev is not None:
            if p_ev is not None:
                p_ev.clear()
            if r_ev is not None:
                r_ev.set()
            ev.set()
            return True
        with self.http_server._chunked_lock:
            sess = self.http_server._chunked_sessions.pop(transfer_id, None)
        if sess is not None:
            with sess["lock"]:
                sess["cancelled"] = True
                try:
                    sess["fh"].close()
                except Exception:
                    pass
            shutil.rmtree(sess["partial_dir"], ignore_errors=True)
            _emit_progress(
                self.on_event,
                transfer_id=transfer_id,
                direction="receive",
                peer_id=sess["sender_id"],
                peer_name=sess["sender_name"],
                item_name=sess["item_label"],
                is_folder=sess["is_folder"],
                total_bytes=int(sess["total_bytes"]),
                transferred_bytes=int(sess["received"]),
                speed_mbps=0.0,
                eta_seconds=None,
                status="cancelled",
                cancelled_by="local",
            )
            return True
        return False

    def cancel_all_transfers(self) -> int:
        with self._cancel_lock:
            evs = list(self._active_cancels.values())
            p_evs = list(self._active_pauses.values())
            r_evs = list(self._active_resumes.values())
        for p in p_evs:
            p.clear()
        for r in r_evs:
            r.set()
        for ev in evs:
            ev.set()
        count = len(evs)
        with self.http_server._chunked_lock:
            in_tids = list(self.http_server._chunked_sessions.keys())
        for tid in in_tids:
            if self.cancel_transfer(tid):
                count += 1
        return count

    def has_active_transfers(self) -> bool:
        with self._cancel_lock:
            return bool(self._active_cancels)

    def send_manifest_sync(
        self,
        *,
        manifest: dict[str, Any],
        peer: LanPeer,
        transfer_id: str,
        target_dir: Optional[str] = None,
    ) -> dict[str, Any]:
        cancel_ev = self.track_cancel(transfer_id)
        with self._cancel_lock:
            pause_ev = self._active_pauses.get(transfer_id)
            resume_ev = self._active_resumes.get(transfer_id)
        try:
            return send_manifest_lan_http(
                manifest=manifest,
                peer=peer,
                sender_id=self.device_id,
                sender_name=self.device_name,
                transfer_id=transfer_id,
                target_dir=target_dir,
                cancel_event=cancel_ev,
                pause_event=pause_ev,
                resume_event=resume_ev,
                on_event=self.on_event,
            )
        finally:
            self.untrack_cancel(transfer_id)
