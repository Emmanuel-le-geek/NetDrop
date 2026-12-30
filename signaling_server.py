"""NetDrop — Serveur de signalisation WebSocket léger (0 stockage de fichiers).

Rôle exclusif :
- Enregistrer les PC connectés via leur ID unique et leur nom ;
- Notifier le statut en ligne / hors ligne des PC appairés ;
- Relayer les messages de négociation WebRTC (offer, answer, ICE candidates, cancel).
"""

from __future__ import annotations

import argparse
import asyncio
import http
import json
import logging
import os
import signal
from dataclasses import dataclass, field
from typing import Any, Optional

from websockets.asyncio.server import Server, ServerConnection, serve
from websockets.datastructures import Headers
from websockets.http11 import Request, Response

logger = logging.getLogger("netdrop.signaling")

RELAY_TYPES = frozenset({"offer", "answer", "ice_candidate", "ice-candidate", "candidate", "cancel", "transfer_cancel", "transfer_pause", "transfer_resume"})


@dataclass
class ClientSession:
    """Session mémoire d'un appareil actuellement connecté."""

    peer_id: str
    name: str
    websocket: ServerConnection
    device_type: str = "pc"
    public_ip: str = ""
    version: str = ""
    http_port: int = 0
    watched_peers: set[str] = field(default_factory=set)


class SignalingServer:
    """Serveur WebSocket de signalisation P2P sans aucun stockage de fichiers."""

    def __init__(self, host: str = "0.0.0.0", port: int = 8765) -> None:
        self.host = host
        self.port = port
        self._clients: dict[str, ClientSession] = {}
        self._server: Optional[Server] = None
        self._bound_port: Optional[int] = None

    @property
    def bound_port(self) -> int:
        """Retourne le port réellement écouté (utile lorsque port=0)."""
        if self._bound_port is not None:
            return self._bound_port
        return self.port

    @property
    def connected_count(self) -> int:
        return len(self._clients)

    async def start(self) -> None:
        """Démarre l'écoute WebSocket."""
        self._server = await serve(
            self._handle_client,
            self.host,
            self.port,
            process_request=self._process_request,
            ping_interval=20,
            ping_timeout=20,
            max_size=2**20,
        )
        for sock in self._server.sockets:
            addr = sock.getsockname()
            if isinstance(addr, tuple) and len(addr) >= 2:
                self._bound_port = int(addr[1])
                break
        logger.info("Serveur de signalisation NetDrop démarré sur %s:%s", self.host, self.bound_port)

    async def stop(self) -> None:
        """Arrête proprement le serveur et ferme les connexions actives."""
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        self._clients.clear()
        logger.info("Serveur de signalisation NetDrop arrêté.")

    async def serve_forever(self) -> None:
        """Démarre et attend indéfiniment jusqu'à annulation."""
        await self.start()
        if self._server is not None:
            await self._server.serve_forever()

    async def _process_request(
        self, connection: ServerConnection, request: Request
    ) -> Optional[Response]:
        """Point de terminaison HTTP /healthz, /health et racine / (hors WebSocket) pour Render."""
        path = request.path.split("?", 1)[0].rstrip("/")
        upgrade = request.headers.get("Upgrade", "").lower()

        if path in ("/healthz", "/health") or (path == "" and upgrade != "websocket"):
            payload = json.dumps(
                {
                    "status": "ok",
                    "service": "netdrop-signaling",
                    "clients": len(self._clients),
                }
            ).encode("utf-8")
            headers = Headers(
                [
                    ("Content-Type", "application/json"),
                    ("Content-Length", str(len(payload))),
                ]
            )
            return Response(http.HTTPStatus.OK.value, "OK", headers, payload)
        return None

    @staticmethod
    async def _safe_send(ws: ServerConnection, message: dict[str, Any]) -> bool:
        """Envoie un message JSON sans faire planter le serveur si la socket est fermée."""
        try:
            await ws.send(json.dumps(message, ensure_ascii=False))
            return True
        except Exception:
            return False

    @staticmethod
    def _extract_client_ip(websocket: ServerConnection) -> str:
        """Extrait l'IP publique du client (supporte X-Forwarded-For derrière le proxy Render)."""
        req = getattr(websocket, "request", None)
        headers = getattr(req, "headers", None) if req is not None else None
        if headers is not None:
            xff = headers.get("X-Forwarded-For") or headers.get("x-forwarded-for")
            if xff:
                first = str(xff).split(",", 1)[0].strip()
                if first:
                    return first
            real_ip = headers.get("X-Real-IP") or headers.get("x-real-ip")
            if real_ip:
                return str(real_ip).strip()
        remote = getattr(websocket, "remote_address", None)
        if isinstance(remote, tuple) and remote:
            return str(remote[0]).strip()
        return ""

    def _build_nearby_peers(self, session: ClientSession) -> list[dict[str, Any]]:
        """Retourne les autres appareils connectés partageant la même IP publique."""
        if not session.public_ip:
            return []
        nearby: list[dict[str, Any]] = []
        for other_id, other in list(self._clients.items()):
            if other_id != session.peer_id and other.public_ip == session.public_ip:
                nearby.append(
                    {
                        "id": other.peer_id,
                        "name": other.name,
                        "type": other.device_type,
                        "version": other.version,
                        "http_port": other.http_port,
                        "source": "same_ip",
                    }
                )
        return nearby

    async def _notify_same_ip_peers(self, public_ip: str) -> None:
        """Met à jour la liste 'à proximité' des clients partageant la même IP publique."""
        if not public_ip:
            return
        targets = [s for s in list(self._clients.values()) if s.public_ip == public_ip]
        if not targets:
            return
        tasks = [
            self._safe_send(
                s.websocket,
                {"type": "nearby_peers", "peers": self._build_nearby_peers(s)},
            )
            for s in targets
        ]
        await asyncio.gather(*tasks, return_exceptions=True)

    def _build_presence_snapshot(self, watched_peers: set[str]) -> dict[str, dict[str, Any]]:
        statuses: dict[str, dict[str, Any]] = {}
        for pid in watched_peers:
            session = self._clients.get(pid)
            if session is not None:
                statuses[pid] = {
                    "online": True,
                    "name": session.name,
                    "device_type": session.device_type,
                }
            else:
                statuses[pid] = {"online": False, "name": "", "device_type": ""}
        return statuses

    async def _notify_watchers(self, peer_id: str, name: str, online: bool, device_type: str = "pc") -> None:
        """Notifie tous les clients qui surveillent `peer_id` de son changement de statut."""
        event = {
            "type": "presence",
            "peer_id": peer_id,
            "name": name,
            "device_type": device_type,
            "online": online,
        }
        tasks = []
        for other_id, session in list(self._clients.items()):
            if other_id != peer_id and peer_id in session.watched_peers:
                tasks.append(self._safe_send(session.websocket, event))
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _handle_client(self, websocket: ServerConnection) -> None:
        session: Optional[ClientSession] = None
        try:
            async for raw in websocket:
                if not isinstance(raw, str):
                    await self._safe_send(
                        websocket,
                        {"type": "error", "code": "invalid_format", "message": "Messages JSON texte requis."},
                    )
                    continue

                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    await self._safe_send(
                        websocket,
                        {"type": "error", "code": "invalid_json", "message": "JSON invalide."},
                    )
                    continue

                if not isinstance(data, dict):
                    continue

                msg_type = data.get("type")

                if msg_type == "ping":
                    await self._safe_send(websocket, {"type": "pong"})
                    continue

                if msg_type == "register":
                    peer_id = str(data.get("peer_id") or "").strip()
                    name = str(data.get("name") or peer_id).strip()[:64]
                    raw_type = str(data.get("device_type") or "pc").strip().lower()
                    device_type = "mobile" if raw_type == "mobile" else "pc"
                    version = str(data.get("version") or "").strip()[:32]
                    try:
                        http_port = int(data.get("http_port") or 0)
                    except (TypeError, ValueError):
                        http_port = 0
                    public_ip = self._extract_client_ip(websocket)
                    raw_peers = data.get("peers") or []
                    watched = {
                        str(p).strip()
                        for p in raw_peers
                        if isinstance(p, str) and str(p).strip() and str(p).strip() != peer_id
                    }

                    if not peer_id:
                        await self._safe_send(
                            websocket,
                            {"type": "error", "code": "missing_peer_id", "message": "peer_id manquant."},
                        )
                        continue

                    # Si une ancienne session existe pour le même ID, on la remplace proprement
                    # sans émettre de faux événement hors-ligne.
                    old_session = self._clients.get(peer_id)
                    new_session = ClientSession(
                        peer_id=peer_id,
                        name=name or peer_id,
                        websocket=websocket,
                        device_type=device_type,
                        public_ip=public_ip,
                        version=version,
                        http_port=http_port,
                        watched_peers=watched,
                    )
                    self._clients[peer_id] = new_session
                    session = new_session

                    if old_session is not None and old_session.websocket is not websocket:
                        try:
                            await old_session.websocket.close(code=4001, reason="Replaced by new connection")
                        except Exception:
                            pass

                    logger.info(
                        "Enregistré: %s (%s, type=%s) — surveille %d pair(s)",
                        peer_id,
                        session.name,
                        session.device_type,
                        len(watched),
                    )

                    await self._safe_send(
                        websocket,
                        {
                            "type": "registered",
                            "peer_id": peer_id,
                            "name": session.name,
                            "device_type": session.device_type,
                        },
                    )
                    await self._safe_send(
                        websocket,
                        {
                            "type": "presence_snapshot",
                            "statuses": self._build_presence_snapshot(watched),
                        },
                    )
                    await self._notify_watchers(peer_id, session.name, True, session.device_type)
                    await self._notify_same_ip_peers(session.public_ip)
                    continue

                # Les commandes suivantes nécessitent d'être enregistré.
                if session is None:
                    await self._safe_send(
                        websocket,
                        {"type": "error", "code": "not_registered", "message": "Envoyez register d'abord."},
                    )
                    continue

                if msg_type == "update_peers":
                    raw_peers = data.get("peers") or []
                    session.watched_peers = {
                        str(p).strip()
                        for p in raw_peers
                        if isinstance(p, str) and str(p).strip() and str(p).strip() != session.peer_id
                    }
                    await self._safe_send(
                        websocket,
                        {
                            "type": "presence_snapshot",
                            "statuses": self._build_presence_snapshot(session.watched_peers),
                        },
                    )
                    continue

                if msg_type == "scan_nearby":
                    await self._safe_send(
                        websocket,
                        {"type": "nearby_peers", "peers": self._build_nearby_peers(session)},
                    )
                    continue

                if msg_type == "update_name":
                    new_name = str(data.get("name") or session.peer_id).strip()[:64]
                    if new_name and new_name != session.name:
                        session.name = new_name
                        await self._notify_watchers(session.peer_id, session.name, True, session.device_type)
                        await self._notify_same_ip_peers(session.public_ip)
                    continue

                if msg_type in RELAY_TYPES:
                    target_id = str(data.get("to") or "").strip()
                    transfer_id = str(data.get("transfer_id") or "")
                    if not target_id:
                        await self._safe_send(
                            websocket,
                            {
                                "type": "error",
                                "code": "missing_target",
                                "transfer_id": transfer_id,
                                "message": "Destinataire 'to' manquant.",
                            },
                        )
                        continue

                    target = self._clients.get(target_id)
                    if target is None:
                        await self._safe_send(
                            websocket,
                            {
                                "type": "error",
                                "code": "peer_offline",
                                "to": target_id,
                                "transfer_id": transfer_id,
                                "message": f"Le PC {target_id} est hors ligne.",
                            },
                        )
                        continue

                    relay_msg = {
                        "type": msg_type,
                        "from": session.peer_id,
                        "from_name": session.name,
                        "to": target_id,
                        "transfer_id": transfer_id,
                        "payload": data.get("payload"),
                    }
                    if "bytes_received" in data:
                        relay_msg["bytes_received"] = data.get("bytes_received")
                    if "file_index" in data:
                        relay_msg["file_index"] = data.get("file_index")
                    if "request_offset" in data:
                        relay_msg["request_offset"] = bool(data.get("request_offset"))
                    sent = await self._safe_send(target.websocket, relay_msg)
                    if not sent:
                        await self._safe_send(
                            websocket,
                            {
                                "type": "error",
                                "code": "peer_offline",
                                "to": target_id,
                                "transfer_id": transfer_id,
                                "message": f"Impossible de joindre {target_id}.",
                            },
                        )
                    continue

        except Exception as exc:
            logger.debug("Connexion terminée avec exception (%s): %s", session.peer_id if session else "anon", exc)
        finally:
            if session is not None:
                active = self._clients.get(session.peer_id)
                # Ne supprimer que si cette socket est toujours la session active.
                if active is session:
                    del self._clients[session.peer_id]
                    logger.info("Déconnecté: %s (%s)", session.peer_id, session.name)
                    await self._notify_watchers(session.peer_id, session.name, False, session.device_type)
                    await self._notify_same_ip_peers(session.public_ip)


def parse_args() -> argparse.Namespace:
    default_host = os.environ.get("NETDROP_HOST") or "0.0.0.0"
    default_port = int(os.environ.get("PORT") or os.environ.get("NETDROP_PORT") or "8765")
    parser = argparse.ArgumentParser(
        description="NetDrop — Serveur de signalisation WebSocket P2P (0 stockage)"
    )
    parser.add_argument("--host", default=default_host, help=f"Adresse d'écoute (défaut: {default_host})")
    parser.add_argument("--port", type=int, default=default_port, help=f"Port d'écoute (défaut: {default_port})")
    parser.add_argument("--debug", action="store_true", help="Active les logs détaillés")
    return parser.parse_args()


async def _run_cli(host: str, port: int) -> None:
    server = SignalingServer(host=host, port=port)
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    await server.start()
    try:
        await stop_event.wait()
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        await server.stop()


def main() -> None:
    args = parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    try:
        asyncio.run(_run_cli(args.host, args.port))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
