"""Moteur BitTorrent natif haute performance pour NetDrop PC (fichiers .torrent et liens magnet:?).

Utilise le moteur C++ natif (DHT, PEX, LSD, UPnP/NAT-PMP, uTP+TCP, chiffrement de protocole),
avec sauvegarde persistante de l'état de reprise entre deux redémarrages de NetDrop.
Aucun nom technique interne n'est exposé dans les textes visibles par l'utilisateur.
"""
from __future__ import annotations

import json
import logging
import os
import random
import re
import sys
import threading
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger("netdrop.torrent")

DHT_BOOTSTRAP_NODES = (
    "router.bittorrent.com:6881",
    "router.utorrent.com:6881",
    "dht.transmissionbt.com:6881",
    "dht.libtorrent.org:25401",
    "dht.aelitis.com:6881",
)
PUBLIC_TRACKERS: tuple[str, ...] = (
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://open.stealth.si:80/announce",
    "udp://tracker.torrent.eu.org:451/announce",
    "udp://exodus.desync.com:6969/announce",
    "udp://tracker.openbittorrent.com:6969/announce",
    "udp://open.demonii.com:1337/announce",
    "udp://tracker.tiny-vps.com:6969/announce",
    "udp://tracker.moeking.me:6969/announce",
    "udp://explodie.org:6969/announce",
    "udp://tracker.dler.org:6969/announce",
    "udp://bt1.archive.org:6969/announce",
    "udp://bt2.archive.org:6969/announce",
    "udp://tracker.internetwarriors.net:1337/announce",
    "udp://tracker.bittor.pw:1337/announce",
    "https://tracker.tamersunion.org:443/announce",
    "http://tracker.opentrackr.org:1337/announce",
    "https://tracker.gbitt.info:443/announce",
    "http://tracker.openbittorrent.com:80/announce",
    "https://tracker.renfei.net:443/announce",
    "https://tracker.lilithraws.org:443/announce",
)
DEFAULT_MAX_CONNECTIONS_PER_TORRENT = 300
DEFAULT_MAX_UPLOADS_PER_TORRENT = 12
DEFAULT_SESSION_CONNECTIONS_LIMIT = 500
DEFAULT_CONNECTION_SPEED = 80
DEFAULT_MAX_OUT_REQUEST_QUEUE = 1500
DEFAULT_MAX_ALLOWED_IN_REQUEST_QUEUE = 2000
DEFAULT_RECV_SOCKET_BUFFER_SIZE = 2 * 1024 * 1024
DEFAULT_SEND_BUFFER_WATERMARK = 2 * 1024 * 1024
DEFAULT_CACHE_SIZE_BLOCKS = 4096  # 64 Mo en blocs de 16 Ko
DEFAULT_DOWNLOADING_UPLOAD_LIMIT_BPS = 300 * 1024  # 300 Ko/s (tit-for-tat optimal sans saturer les ACK)
MIN_LISTEN_PORT = 49152
MAX_LISTEN_PORT = 65535
BLOCKED_LISTEN_PORT_RANGE = range(6881, 6890)
POLL_INTERVAL_SECONDS = 0.5
RESUME_SAVE_INTERVAL_SECONDS = 10.0
STAGNATION_SPEED_BPS = 15 * 1024
STAGNATION_THRESHOLD_SECONDS = 15.0
STAGNATION_REANNOUNCE_COOLDOWN_SECONDS = 20.0
_LOG_HANDLER_ATTACHED = False


def is_valid_torrent_listen_port(port: Any) -> bool:
    """Vérifie qu'un port d'écoute est valide et hors de la plage 6881-6889 souvent bridée/rejetée."""
    try:
        p = int(port)
    except (TypeError, ValueError):
        return False
    return (1024 <= p <= 65535) and (p not in BLOCKED_LISTEN_PORT_RANGE)


def generate_high_random_port() -> int:
    """Génère un port d'écoute aléatoire élevé entre 49152 et 65535."""
    return random.randint(MIN_LISTEN_PORT, MAX_LISTEN_PORT)


def _extract_short_client_name(raw_client: Any) -> str:
    """Extrait un nom court lisible de client BitTorrent (ex. qBittorrent, Transmission)."""
    if not raw_client:
        return ""
    try:
        txt = raw_client.decode("utf-8", errors="ignore") if isinstance(raw_client, (bytes, bytearray)) else str(raw_client)
    except Exception:
        return ""
    txt = re.sub(r"[\x00-\x1f\x7f]+", "", txt).strip()
    if not txt:
        return ""
    known = ("qBittorrent", "uTorrent", "µTorrent", "Transmission", "Deluge", "BiglyBT", "Vuze", "BitTorrent", "Aria2", "NetDrop", "libtorrent")
    low = txt.lower()
    for name in known:
        if name.lower() in low:
            return name.replace("libtorrent", "").strip()
    # Couper au premier séparateur de version
    base = re.split(r"[\s/_-]+\d", txt, maxsplit=1)[0].strip()
    return base[:18] if base and not re.match(r"^[0-9.]+$", base) else ""


def get_torrent_log_path() -> Path:
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "NetDrop" / "logs"
    elif sys.platform == "win32":
        appdata = os.environ.get("APPDATA", "")
        base = (Path(appdata) / "NetDrop" / "logs") if appdata else (Path.home() / ".netdrop" / "logs")
    else:
        base = Path.home() / ".netdrop" / "logs"
    base.mkdir(parents=True, exist_ok=True)
    return base / "torrent.log"


def _ensure_torrent_file_logger() -> None:
    global _LOG_HANDLER_ATTACHED
    if _LOG_HANDLER_ATTACHED:
        return
    try:
        fh = logging.FileHandler(str(get_torrent_log_path()), encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        logger.addHandler(fh)
        logger.setLevel(logging.INFO)
        _LOG_HANDLER_ATTACHED = True
    except Exception:
        pass


def compute_exact_progress(
    done_bytes: int,
    total_bytes: int,
    *,
    completed: bool = False,
) -> tuple[float, float]:
    """Calcule strictement la progression (0..1) et le pourcentage (0..100) sur les octets réels."""
    tot = max(0, int(total_bytes or 0))
    done = max(0, int(done_bytes or 0))
    if completed and tot > 0:
        return 1.0, 100.0
    if tot <= 0:
        return 0.0, 0.0
    clamped = min(done, tot)
    frac = max(0.0, min(1.0, clamped / float(tot)))
    return frac, max(0.0, min(100.0, frac * 100.0))


def _format_speed_fr_compact(bps: int) -> str:
    val = max(0.0, float(bps or 0))
    if val >= 1024.0 * 1024.0:
        return f"{val / (1024.0 * 1024.0):.2f} Mo/s".replace(".", ",")
    return f"{val / 1024.0:.0f} Ko/s"


def project_pieces_to_segments(pieces: Any, num_blocks: int = 24) -> list[dict[str, Any]]:
    """Projette status.pieces (liste booléenne) ou un bitfield hexadécimal sur 8 à 32 blocs visuels."""
    bits: list[bool] = []
    if isinstance(pieces, str):
        raw_hex = pieces.strip()
        if not raw_hex:
            return []
        try:
            raw_bytes = bytes.fromhex(raw_hex)
        except ValueError:
            return []
        for b in raw_bytes:
            for shift in range(7, -1, -1):
                bits.append(bool((b >> shift) & 1))
    elif pieces is not None:
        try:
            bits = [bool(x) for x in pieces]
        except Exception:
            return []
    total_pieces = len(bits)
    if total_pieces <= 0:
        return []
    clamped_blocks = max(8, min(32, int(num_blocks or 24)))
    count = min(clamped_blocks, total_pieces)
    out: list[dict[str, Any]] = []
    for idx in range(count):
        start = (idx * total_pieces) // count
        end = ((idx + 1) * total_pieces) // count
        if end <= start:
            end = min(total_pieces, start + 1)
        span = max(1, end - start)
        done = sum(1 for flag in bits[start:end] if flag)
        out.append({
            "id": idx + 1,
            "start": start,
            "end": end - 1,
            "downloaded": done,
            "total": span,
            "fraction": max(0.0, min(1.0, done / float(span))),
        })
    return out


def format_top_torrent_peers(
    peers_info: Any,
    *,
    max_rows: int = 16,
    min_rows: int = 8,
) -> tuple[list[dict[str, Any]], float]:
    """Formate les 8 à 16 pairs actifs les plus rapides pour le tableau pop-up style IDM."""
    if not peers_info:
        return [], 0.0
    normalized: list[dict[str, Any]] = []
    for p in peers_info:
        try:
            if isinstance(p, dict):
                down_bps = int(p.get("down_speed") or p.get("payload_down_speed") or 0)
                total_dl = int(p.get("total_download") or p.get("downloaded") or 0)
                flags = int(p.get("flags") or 0)
                conn_type = int(p.get("connection_type") or 0)
                # Dans libtorrent : standard_bittorrent=1, web_seed=2, http_seed=4 (enum connection_type, jamais masque de flags !)
                is_webseed = bool(p.get("is_webseed")) or (conn_type in (2, 4))
                is_connecting = bool(p.get("connecting") or p.get("handshake") or (flags & 0x40) or (flags & 0x80))
                client_name = "" if is_webseed else _extract_short_client_name(p.get("client"))
            else:
                down_bps = int(getattr(p, "payload_down_speed", 0) or getattr(p, "down_speed", 0) or 0)
                total_dl = int(getattr(p, "total_download", 0) or 0)
                flags = int(getattr(p, "flags", 0) or 0)
                conn_type = int(getattr(p, "connection_type", 0) or 0)
                # web_seed=2 et http_seed=4 sont des valeurs de connection_type (jamais des bits de flags où 2=choked, 4=remote_interested)
                ws_enum = int(getattr(p, "web_seed", 2) or 2)
                hs_enum = int(getattr(p, "http_seed", 4) or 4)
                is_webseed = conn_type in (ws_enum, hs_enum)
                connecting_flag = int(getattr(p, "connecting", 128) or 128)
                handshake_flag = int(getattr(p, "handshake", 64) or 64)
                is_connecting = bool((flags & connecting_flag) or (flags & handshake_flag))
                client_name = "" if is_webseed else _extract_short_client_name(getattr(p, "client", ""))
            normalized.append({
                "down_bps": max(0, down_bps),
                "total_dl": max(0, total_dl),
                "is_webseed": is_webseed,
                "is_connecting": is_connecting,
                "client_name": client_name,
            })
        except Exception:
            continue
    if not normalized:
        return [], 0.0
    normalized.sort(key=lambda item: (item["down_bps"], item["total_dl"]), reverse=True)
    max_peer_kbps = normalized[0]["down_bps"] / 1024.0
    active_count = sum(1 for item in normalized if item["down_bps"] > 0)
    limit = max(min(len(normalized), min_rows), min(active_count, max_rows))
    limit = max(1, min(max_rows, limit))
    rows: list[dict[str, Any]] = []
    for idx, item in enumerate(normalized[:limit], start=1):
        if item["is_webseed"]:
            tag = " [WebSeed]"
        elif item["client_name"]:
            tag = f" [{item['client_name']}]"
        else:
            tag = ""
        if item["down_bps"] > 0:
            info = f"Réception des données… ({_format_speed_fr_compact(item['down_bps'])}){tag}"
        elif item["is_connecting"]:
            info = f"Connexion au pair…{tag}"
        else:
            info = f"En attente de données…{tag}"
        rows.append({
            "id": idx,
            "downloaded": item["total_dl"],
            "total": max(1, item["total_dl"]),
            "down_speed_bps": item["down_bps"],
            "status": info,
        })
    return rows, max_peer_kbps


def build_high_perf_session_settings(
    lt: Any,
    upload_limit_bps: int = DEFAULT_DOWNLOADING_UPLOAD_LIMIT_BPS,
    listen_port: Optional[int] = None,
) -> dict[str, Any]:
    """Construit un profil de session haute latence (Libreville <-> Europe/US) compatible multi-versions."""
    defaults = lt.default_settings()
    eff_port = int(listen_port) if is_valid_torrent_listen_port(listen_port) else generate_high_random_port()
    settings: dict[str, Any] = {
        "user_agent": "NetDrop/2.11",
        "listen_interfaces": f"0.0.0.0:{eff_port},[::]:{eff_port}",
        "enable_dht": True,
        "enable_lsd": True,
        "enable_upnp": True,
        "enable_natpmp": True,
        "announce_to_all_trackers": True,
        "announce_to_all_tiers": True,
        "enable_incoming_utp": True,
        "enable_outgoing_utp": False,  # préfère TCP sortant (évite le bridage uTP sur forte latence)
        "enable_incoming_tcp": True,
        "enable_outgoing_tcp": True,
        "in_enc_policy": lt.enc_policy.enabled,
        "out_enc_policy": lt.enc_policy.enabled,
        "allowed_enc_level": lt.enc_level.both,
        "dht_bootstrap_nodes": ",".join(DHT_BOOTSTRAP_NODES),
        "connections_limit": DEFAULT_SESSION_CONNECTIONS_LIMIT,
        "connection_speed": DEFAULT_CONNECTION_SPEED,
        "unchoke_slots_limit": 15,
        "peer_connect_timeout": 7,
        "request_timeout": 10,
        "ignore_limits_on_local_network": True,
        "peer_turnover": 10,
        "peer_turnover_cutoff": 50,
        "peer_turnover_interval": 30,
        "max_out_request_queue": DEFAULT_MAX_OUT_REQUEST_QUEUE,
        "max_allowed_in_request_queue": DEFAULT_MAX_ALLOWED_IN_REQUEST_QUEUE,
        "mixed_mode_algorithm": 0,  # prefer_tcp : évite l'étranglement uTP face aux pairs TCP
        "recv_socket_buffer_size": DEFAULT_RECV_SOCKET_BUFFER_SIZE,
        "send_buffer_watermark": DEFAULT_SEND_BUFFER_WATERMARK,
        "urlseed_pipeline_size": 5,
        "urlseed_max_request_bytes": 16 * 1024 * 1024,
        "max_http_recv_buffer_size": 4 * 1024 * 1024,
        "allow_multiple_connections_per_ip": True,
        "rate_limit_ip_overhead": False,
        "upload_rate_limit": max(0, int(upload_limit_bps)),
        "download_rate_limit": 0,
        "active_downloads": 5,
        "active_seeds": 4,
        "active_limit": 12,
        "alert_mask": (
            lt.alert.category_t.status_notification
            | lt.alert.category_t.error_notification
            | lt.alert.category_t.storage_notification
        ),
    }
    if "cache_size" in defaults:
        settings["cache_size"] = DEFAULT_CACHE_SIZE_BLOCKS
    return {k: v for k, v in settings.items() if k in defaults}

_MAGNET_RE = re.compile(r"^magnet:\?", re.IGNORECASE)
_TORRENT_EXT_RE = re.compile(r"\.torrent(?:[?#]|$)", re.IGNORECASE)


def _import_lt() -> Any:
    import libtorrent as lt  # type: ignore

    return lt


def is_torrent_engine_available() -> bool:
    try:
        _import_lt()
        return True
    except Exception:
        return False


def is_magnet_url(url: str) -> bool:
    return bool(_MAGNET_RE.match(str(url or "").strip()))


def is_torrent_url(url: str, content_type: str = "", content_disposition: str = "") -> bool:
    u = str(url or "").strip()
    if u and _TORRENT_EXT_RE.search(u):
        return True
    ct = str(content_type or "").split(";", 1)[0].strip().lower()
    if ct in ("application/x-bittorrent", "application/bittorrent"):
        return True
    cd = str(content_disposition or "").lower()
    if ".torrent" in cd:
        return True
    return False


def get_default_torrents_dir() -> Path:
    base = Path.home() / "Downloads" / "NetDrop" / "Torrents"
    base.mkdir(parents=True, exist_ok=True)
    return base


def get_torrent_resume_dir() -> Path:
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "NetDrop" / "torrent_resume"
    elif sys.platform == "win32":
        appdata = os.environ.get("APPDATA", "")
        base = (Path(appdata) / "NetDrop" / "torrent_resume") if appdata else (Path.home() / ".netdrop" / "torrent_resume")
    else:
        base = Path.home() / ".netdrop" / "torrent_resume"
    base.mkdir(parents=True, exist_ok=True)
    return base


def parse_magnet_metadata(magnet_uri: str) -> dict[str, Any]:
    raw = str(magnet_uri or "").strip()
    if not is_magnet_url(raw):
        return {"ok": False, "error": "Lien magnet invalide.", "name": "", "info_hash": "", "trackers": []}
    qs = urllib.parse.parse_qs(raw[8:], keep_blank_values=False)
    dn_vals = qs.get("dn") or []
    name = urllib.parse.unquote_plus(dn_vals[0]).strip() if dn_vals else ""
    info_hash = ""
    for xt in qs.get("xt") or []:
        m = re.match(r"urn:btih:([A-Za-z0-9]+)", xt.strip(), re.IGNORECASE)
        if m:
            info_hash = m.group(1).lower()
            break
    trackers = [urllib.parse.unquote_plus(t) for t in (qs.get("tr") or []) if t.strip()]
    if not name:
        name = f"Torrent ({info_hash[:8]})" if info_hash else "Téléchargement Torrent"
    return {
        "ok": True,
        "url": raw,
        "name": name,
        "info_hash": info_hash,
        "trackers": trackers,
    }


def _bencode_decode(data: bytes) -> Any:
    """Décodeur bencode minimal (repli si le moteur natif est indisponible)."""
    def _parse(pos: int) -> tuple[Any, int]:
        ch = data[pos : pos + 1]
        if ch == b"i":
            end = data.index(b"e", pos + 1)
            return int(data[pos + 1 : end]), end + 1
        if ch == b"l":
            pos += 1
            lst = []
            while data[pos : pos + 1] != b"e":
                val, pos = _parse(pos)
                lst.append(val)
            return lst, pos + 1
        if ch == b"d":
            pos += 1
            d: dict[bytes, Any] = {}
            while data[pos : pos + 1] != b"e":
                k, pos = _parse(pos)
                v, pos = _parse(pos)
                d[k] = v
            return d, pos + 1
        colon = data.index(b":", pos)
        length = int(data[pos:colon])
        start = colon + 1
        return data[start : start + length], start + length

    obj, _ = _parse(0)
    return obj


def parse_torrent_file(source: str | Path | bytes) -> dict[str, Any]:
    """Parse un fichier .torrent (chemin ou bytes) et retourne ses métadonnées."""
    raw = source if isinstance(source, (bytes, bytearray)) else Path(source).read_bytes()
    if not raw:
        raise ValueError("Fichier .torrent vide.")
    try:
        lt = _import_lt()
        ti = lt.torrent_info(bytes(raw))
        fs = ti.files()
        files = []
        for idx in range(ti.num_files()):
            files.append({
                "path": fs.file_path(idx),
                "size": int(fs.file_size(idx)),
            })
        name = str(ti.name() or "Téléchargement Torrent")
        ih = ""
        try:
            ihs = ti.info_hashes()
            if ihs.has_v1():
                ih = str(ihs.v1)
            elif ihs.has_v2():
                ih = str(ihs.v2)
        except Exception:
            ih = str(ti.info_hash())
        return {
            "ok": True,
            "name": name,
            "info_hash": ih.lower(),
            "total_size": int(ti.total_size()),
            "num_files": int(ti.num_files()),
            "files": files,
            "is_multifile": int(ti.num_files()) > 1,
        }
    except Exception as exc_lt:
        # Repli bencode pur Python
        try:
            meta = _bencode_decode(bytes(raw))
            if not isinstance(meta, dict) or b"info" not in meta:
                raise ValueError(f"Structure .torrent invalide ({exc_lt})")
            info = meta[b"info"]
            name = info.get(b"name", b"Torrent").decode("utf-8", errors="replace")
            if b"files" in info:
                files = []
                total = 0
                for fobj in info[b"files"]:
                    sz = int(fobj.get(b"length", 0))
                    parts = [p.decode("utf-8", errors="replace") for p in fobj.get(b"path", [])]
                    files.append({"path": "/".join(parts), "size": sz})
                    total += sz
                return {
                    "ok": True,
                    "name": name,
                    "info_hash": "",
                    "total_size": total,
                    "num_files": len(files),
                    "files": files,
                    "is_multifile": len(files) > 1,
                }
            sz = int(info.get(b"length", 0))
            return {
                "ok": True,
                "name": name,
                "info_hash": "",
                "total_size": sz,
                "num_files": 1,
                "files": [{"path": name, "size": sz}],
                "is_multifile": False,
            }
        except Exception as exc:
            raise ValueError(f"Impossible de lire le fichier .torrent : {exc}") from exc


class TorrentEngine:
    """Gestionnaire BitTorrent persistant haute vitesse pour NetDrop PC."""

    def __init__(
        self,
        on_event: Callable[[dict[str, Any]], None],
        *,
        resume_dir: Optional[Path] = None,
        default_dest_dir: Optional[Path] = None,
        stop_seeding_on_complete: bool = True,
        upload_limit_bps: int = DEFAULT_DOWNLOADING_UPLOAD_LIMIT_BPS,
        listen_port: Optional[int] = None,
    ) -> None:
        self._on_event = on_event
        self._resume_dir = Path(resume_dir) if resume_dir else get_torrent_resume_dir()
        self._resume_dir.mkdir(parents=True, exist_ok=True)
        self._state_file = self._resume_dir / "torrents_state.json"
        self._default_dest_dir = Path(default_dest_dir) if default_dest_dir else get_default_torrents_dir()
        self._stop_seeding_on_complete = bool(stop_seeding_on_complete)
        self._upload_limit_bps = max(0, int(upload_limit_bps))
        self.listen_port = int(listen_port) if is_valid_torrent_listen_port(listen_port) else generate_high_random_port()

        self._lock = threading.RLock()
        self._session: Any = None
        self._items: dict[str, dict[str, Any]] = {}
        self._stop_ev = threading.Event()
        self._poll_thread: Optional[threading.Thread] = None
        self._last_resume_save = 0.0

    def set_listen_port(self, port: int) -> int:
        if not is_valid_torrent_listen_port(port):
            raise ValueError("Port invalide (choisissez un port entre 49152 et 65535, hors 6881-6889).")
        eff = int(port)
        self.listen_port = eff
        with self._lock:
            sess = self._session
        if sess is not None:
            try:
                sess.apply_settings({"listen_interfaces": f"0.0.0.0:{eff},[::]:{eff}"})
            except Exception as exc:
                logger.warning("Application du port d'écoute %s échouée : %s", eff, exc)
        return eff

    def _ensure_session(self) -> Any:
        with self._lock:
            if self._session is not None:
                return self._session
            _ensure_torrent_file_logger()
            lt = _import_lt()
            settings = build_high_perf_session_settings(
                lt,
                self._upload_limit_bps,
                listen_port=self.listen_port,
            )
            self._session = lt.session(settings)
            try:
                logger.info(
                    "Session BitTorrent prête : backend=libtorrent %s, port=%s, dht=%s, enc=enabled(both), "
                    "dl_limit=%s, ul_limit=%s, out_utp=%s, unchoke_slots=%s",
                    getattr(lt, "__version__", "?"),
                    self._session.listen_port(),
                    self._session.is_dht_running(),
                    settings.get("download_rate_limit"),
                    settings.get("upload_rate_limit"),
                    settings.get("enable_outgoing_utp"),
                    settings.get("unchoke_slots_limit"),
                )
            except Exception:
                pass
            self._stop_ev.clear()
            self._poll_thread = threading.Thread(
                target=self._poll_loop,
                name="NetDropTorrentEngine",
                daemon=True,
            )
            self._poll_thread.start()
            return self._session

    def get_live_session_settings(self) -> dict[str, Any]:
        """Retourne les réglages actifs de la session moteur pour vérification."""
        sess = self._ensure_session()
        return dict(sess.get_settings())

    def get_settings_summary(self) -> dict[str, Any]:
        return {
            "available": is_torrent_engine_available(),
            "stop_seeding_on_complete": self._stop_seeding_on_complete,
            "upload_limit_bps": self._upload_limit_bps,
            "bootstrap_nodes": list(DHT_BOOTSTRAP_NODES),
            "public_trackers_count": len(PUBLIC_TRACKERS),
            "connections_limit": DEFAULT_SESSION_CONNECTIONS_LIMIT,
            "connection_speed": DEFAULT_CONNECTION_SPEED,
            "announce_to_all_trackers": True,
            "announce_to_all_tiers": True,
            "mixed_mode_algorithm": 0,
            "recv_socket_buffer_size": DEFAULT_RECV_SOCKET_BUFFER_SIZE,
            "send_buffer_watermark": DEFAULT_SEND_BUFFER_WATERMARK,
            "cache_size": DEFAULT_CACHE_SIZE_BLOCKS,
            "max_connections_per_torrent": DEFAULT_MAX_CONNECTIONS_PER_TORRENT,
            "max_uploads_per_torrent": DEFAULT_MAX_UPLOADS_PER_TORRENT,
        }

    def set_stop_seeding_on_complete(self, enabled: bool) -> None:
        with self._lock:
            self._stop_seeding_on_complete = bool(enabled)

    def has_download(self, download_id: str) -> bool:
        with self._lock:
            return download_id in self._items

    def _emit(self, event: dict[str, Any]) -> None:
        try:
            self._on_event(event)
        except Exception as exc:
            logger.debug("Callback torrent event erreur : %s", exc)

    def _save_state(self) -> None:
        with self._lock:
            records = []
            for did, rec in self._items.items():
                if rec.get("cancelled"):
                    continue
                ih = str(rec.get("info_hash") or "")
                resume_path = self._resume_dir / f"{ih}.fastresume" if ih else None
                records.append({
                    "download_id": did,
                    "title": rec.get("title") or "Torrent",
                    "url": rec.get("url") or "",
                    "dest_dir": rec.get("dest_dir") or str(self._default_dest_dir),
                    "info_hash": ih,
                    "paused": bool(rec.get("paused")),
                    "completed": bool(rec.get("completed")),
                    "saved_path": rec.get("saved_path") or "",
                    "torrent_file": rec.get("torrent_file") or "",
                    "stop_seeding": bool(rec.get("stop_seeding", self._stop_seeding_on_complete)),
                    "resume_file": str(resume_path) if (resume_path and resume_path.is_file()) else "",
                })
        try:
            tmp = self._state_file.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self._state_file)
        except OSError as exc:
            logger.debug("Sauvegarde état torrent ignorée : %s", exc)

    def _request_resume_saves(self) -> None:
        with self._lock:
            handles = [
                (did, rec.get("handle"))
                for did, rec in self._items.items()
                if rec.get("handle") is not None and not rec.get("cancelled")
            ]
        for _did, h in handles:
            try:
                if h.is_valid():
                    h.save_resume_data()
            except Exception:
                pass

    def _resolve_saved_path(self, rec: dict[str, Any], st: Any) -> tuple[str, bool]:
        dest = Path(str(rec.get("dest_dir") or self._default_dest_dir))
        name = str(getattr(st, "name", "") or rec.get("title") or "").strip()
        is_multi = False
        try:
            h = rec.get("handle")
            if h is not None and h.is_valid() and getattr(st, "has_metadata", False):
                ti = h.torrent_file()
                if ti is not None:
                    is_multi = int(ti.num_files()) > 1
        except Exception:
            pass
        if name:
            return str(dest / name), is_multi
        return str(dest), is_multi

    def _inject_public_trackers(self, handle: Any, params: Any = None, *, torrent_info: Any = None) -> int:
        """Ajoute les trackers publics rapides sur les torrents non privés sans dupliquer."""
        is_private = False
        try:
            ti = torrent_info if torrent_info is not None else getattr(params, "ti", None)
            if ti is not None and bool(ti.priv()):
                is_private = True
        except Exception:
            pass
        if is_private:
            return 0
        existing: set[str] = set()
        try:
            for t in handle.trackers():
                u = str(t.get("url") if isinstance(t, dict) else getattr(t, "url", "") or "").strip()
                if u:
                    existing.add(u)
        except Exception:
            pass
        added = 0
        for tr in PUBLIC_TRACKERS:
            if tr in existing:
                continue
            try:
                handle.add_tracker({"url": tr, "tier": 1})
                existing.add(tr)
                added += 1
            except Exception:
                pass
        return added

    @staticmethod
    def _trigger_fast_announce(handle: Any) -> None:
        """Force une annonce immédiate auprès de tous les trackers et du DHT."""
        try:
            if handle is not None and handle.is_valid():
                handle.force_reannounce(0, -1, 1)
        except Exception:
            pass
        try:
            if handle is not None and handle.is_valid():
                handle.force_dht_announce()
        except Exception:
            pass

    def _add_handle(
        self,
        *,
        params: Any,
        download_id: str,
        title: str,
        url: str,
        dest_dir: Path,
        stop_seeding: bool,
        torrent_file: str = "",
        paused: bool = False,
        info_hash: str = "",
    ) -> str:
        lt = _import_lt()
        sess = self._ensure_session()
        dest_dir.mkdir(parents=True, exist_ok=True)
        params.save_path = str(dest_dir)
        params.storage_mode = lt.storage_mode_t.storage_mode_sparse
        if paused:
            params.flags |= lt.torrent_flags.paused
            params.flags &= ~lt.torrent_flags.auto_managed
        else:
            params.flags |= lt.torrent_flags.auto_managed

        h = sess.add_torrent(params)
        self._inject_public_trackers(h, params)
        # Ajouter les WebSeeds (ws=) présents dans les liens magnet:?
        if is_magnet_url(url):
            try:
                qs = urllib.parse.parse_qs(str(url)[8:], keep_blank_values=False)
                existing_ws = set(h.url_seeds()) if hasattr(h, "url_seeds") else set()
                for raw_ws in qs.get("ws") or []:
                    ws_url = urllib.parse.unquote_plus(raw_ws).strip()
                    if ws_url.lower().startswith(("http://", "https://")) and ws_url not in existing_ws:
                        h.add_url_seed(ws_url)
                        existing_ws.add(ws_url)
            except Exception:
                pass
        try:
            h.set_max_connections(DEFAULT_MAX_CONNECTIONS_PER_TORRENT)
            h.set_max_uploads(DEFAULT_MAX_UPLOADS_PER_TORRENT)
            h.set_download_limit(0)
            if self._upload_limit_bps > 0:
                h.set_upload_limit(self._upload_limit_bps)
        except Exception:
            pass
        if not paused:
            self._trigger_fast_announce(h)
        ih = info_hash
        try:
            st0 = h.status()
            if not ih and hasattr(st0, "info_hashes"):
                ih = str(st0.info_hashes.v1 if st0.info_hashes.has_v1() else st0.info_hashes.v2).lower()
        except Exception:
            pass

        rec = {
            "download_id": download_id,
            "handle": h,
            "title": title or "Téléchargement Torrent",
            "url": url,
            "dest_dir": str(dest_dir),
            "info_hash": ih,
            "paused": bool(paused),
            "completed": False,
            "cancelled": False,
            "saved_path": str(dest_dir / title) if title else str(dest_dir),
            "is_multifile": False,
            "torrent_file": torrent_file,
            "stop_seeding": bool(stop_seeding),
        }
        with self._lock:
            self._items[download_id] = rec
        self._save_state()
        self._emit({
            "type": "download_progress",
            "download_id": download_id,
            "title": rec["title"],
            "url": url,
            "status": "paused" if paused else "starting",
            "progress": 0.0,
            "downloaded_bytes": 0,
            "total_bytes": 0,
            "speed_mbps": 0.0,
            "upload_kbps": 0.0,
            "num_seeds": 0,
            "num_peers": 0,
            "eta_seconds": None,
            "can_resume": True,
            "segments": [],
            "saved_path": "",
            "is_multifile": False,
            "error": "",
            "mode": "torrent",
        })
        return download_id

    def start_magnet(
        self,
        magnet_uri: str,
        dest_dir: Optional[str | Path] = None,
        download_id: Optional[str] = None,
        stop_seeding: Optional[bool] = None,
        paused: bool = False,
    ) -> str:
        meta = parse_magnet_metadata(magnet_uri)
        if not meta.get("ok"):
            raise ValueError(str(meta.get("error") or "Lien magnet invalide."))
        lt = _import_lt()
        did = download_id or f"tor_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"
        target_dir = Path(dest_dir) if (dest_dir and str(dest_dir).strip()) else self._default_dest_dir
        params = lt.parse_magnet_uri(str(magnet_uri).strip())
        # Injecter les trackers publics AVANT add_torrent pour accélérer la résolution magnet
        try:
            existing_tr = list(getattr(params, "trackers", []) or [])
            seen_tr = {str(u).strip() for u in existing_tr if str(u).strip()}
            for tr in PUBLIC_TRACKERS:
                if tr not in seen_tr:
                    existing_tr.append(tr)
                    seen_tr.add(tr)
            params.trackers = existing_tr
            params.tracker_tiers = [0 if i == 0 else 1 for i in range(len(existing_tr))]
        except Exception:
            pass
        return self._add_handle(
            params=params,
            download_id=did,
            title=str(meta["name"]),
            url=str(magnet_uri).strip(),
            dest_dir=target_dir,
            stop_seeding=self._stop_seeding_on_complete if stop_seeding is None else bool(stop_seeding),
            paused=paused,
            info_hash=str(meta.get("info_hash") or ""),
        )

    def start_torrent_file(
        self,
        source: str | Path | bytes,
        dest_dir: Optional[str | Path] = None,
        download_id: Optional[str] = None,
        stop_seeding: Optional[bool] = None,
        paused: bool = False,
    ) -> str:
        lt = _import_lt()
        did = download_id or f"tor_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"
        target_dir = Path(dest_dir) if (dest_dir and str(dest_dir).strip()) else self._default_dest_dir
        raw_bytes = source if isinstance(source, (bytes, bytearray)) else Path(source).read_bytes()
        meta = parse_torrent_file(bytes(raw_bytes))
        ti = lt.torrent_info(bytes(raw_bytes))
        params = lt.add_torrent_params()
        params.ti = ti
        # Conserver une copie du .torrent pour la reprise après redémarrage
        stored_path = ""
        if meta.get("info_hash"):
            copy_p = self._resume_dir / f"{meta['info_hash']}.torrent"
            try:
                copy_p.write_bytes(bytes(raw_bytes))
                stored_path = str(copy_p)
            except OSError:
                pass
        elif not isinstance(source, (bytes, bytearray)):
            stored_path = str(source)
        return self._add_handle(
            params=params,
            download_id=did,
            title=str(meta["name"]),
            url=str(source) if not isinstance(source, (bytes, bytearray)) else f"torrent://{meta['name']}",
            dest_dir=target_dir,
            stop_seeding=self._stop_seeding_on_complete if stop_seeding is None else bool(stop_seeding),
            torrent_file=stored_path,
            paused=paused,
            info_hash=str(meta.get("info_hash") or ""),
        )

    def restore_saved_torrents(self) -> int:
        if not self._state_file.is_file():
            return 0
        try:
            records = json.loads(self._state_file.read_text(encoding="utf-8"))
        except Exception:
            return 0
        if not isinstance(records, list):
            return 0
        restored = 0
        for rec in records:
            if not isinstance(rec, dict) or rec.get("completed"):
                continue
            did = str(rec.get("download_id") or "")
            if not did or self.has_download(did):
                continue
            dest = Path(str(rec.get("dest_dir") or self._default_dest_dir))
            resume_file = str(rec.get("resume_file") or "")
            tor_file = str(rec.get("torrent_file") or "")
            url = str(rec.get("url") or "")
            try:
                if resume_file and Path(resume_file).is_file():
                    lt = _import_lt()
                    params = lt.read_resume_data(Path(resume_file).read_bytes())
                    self._add_handle(
                        params=params,
                        download_id=did,
                        title=str(rec.get("title") or "Torrent"),
                        url=url,
                        dest_dir=dest,
                        stop_seeding=bool(rec.get("stop_seeding", self._stop_seeding_on_complete)),
                        torrent_file=tor_file,
                        paused=bool(rec.get("paused", True)),
                        info_hash=str(rec.get("info_hash") or ""),
                    )
                    restored += 1
                elif tor_file and Path(tor_file).is_file():
                    self.start_torrent_file(
                        tor_file, dest_dir=dest, download_id=did,
                        stop_seeding=bool(rec.get("stop_seeding", self._stop_seeding_on_complete)),
                        paused=bool(rec.get("paused", True)),
                    )
                    restored += 1
                elif is_magnet_url(url):
                    self.start_magnet(
                        url, dest_dir=dest, download_id=did,
                        stop_seeding=bool(rec.get("stop_seeding", self._stop_seeding_on_complete)),
                        paused=bool(rec.get("paused", True)),
                    )
                    restored += 1
            except Exception as exc:
                logger.warning("Reprise torrent %s ignorée : %s", did, exc)
        return restored

    def pause(self, download_id: str) -> bool:
        with self._lock:
            rec = self._items.get(download_id)
            if not rec or rec.get("cancelled"):
                return False
            h = rec.get("handle")
            rec["paused"] = True
        try:
            lt = _import_lt()
            if h is not None and h.is_valid():
                h.unset_flags(lt.torrent_flags.auto_managed)
                h.pause()
                h.save_resume_data()
        except Exception:
            pass
        self._save_state()
        self._emit({
            "type": "download_progress",
            "download_id": download_id,
            "title": rec.get("title") or "Torrent",
            "url": rec.get("url") or "",
            "status": "paused",
            "progress": float(rec.get("last_progress") or 0.0),
            "downloaded_bytes": int(rec.get("last_done") or 0),
            "total_bytes": int(rec.get("last_total") or 0),
            "speed_mbps": 0.0,
            "upload_kbps": 0.0,
            "num_seeds": 0,
            "num_peers": 0,
            "eta_seconds": None,
            "can_resume": True,
            "segments": [],
            "saved_path": "",
            "is_multifile": bool(rec.get("is_multifile")),
            "error": "",
            "mode": "torrent",
        })
        return True

    def set_download_limit(self, download_id: str, bytes_per_sec: int) -> bool:
        with self._lock:
            rec = self._items.get(download_id)
            if not rec or rec.get("cancelled"):
                return False
            h = rec.get("handle")
        try:
            if h is not None and h.is_valid():
                h.set_download_limit(max(0, int(bytes_per_sec)))
                return True
        except Exception:
            pass
        return False

    def set_upload_limit(self, download_id: str, bytes_per_sec: int) -> bool:
        with self._lock:
            rec = self._items.get(download_id)
            if not rec or rec.get("cancelled"):
                return False
            h = rec.get("handle")
        try:
            if h is not None and h.is_valid():
                h.set_upload_limit(max(0, int(bytes_per_sec)))
                return True
        except Exception:
            pass
        return False

    def set_torrent_stop_seeding(self, download_id: str, enabled: bool) -> bool:
        with self._lock:
            rec = self._items.get(download_id)
            if not rec:
                return False
            rec["stop_seeding"] = bool(enabled)
        self._save_state()
        return True

    def resume(self, download_id: str) -> bool:
        with self._lock:
            rec = self._items.get(download_id)
            if not rec or rec.get("cancelled"):
                return False
            h = rec.get("handle")
            rec["paused"] = False
        try:
            lt = _import_lt()
            if h is not None and h.is_valid():
                h.set_flags(lt.torrent_flags.auto_managed)
                h.resume()
                self._trigger_fast_announce(h)
        except Exception:
            pass
        self._save_state()
        return True

    def cancel(self, download_id: str, delete_files: bool = False) -> bool:
        with self._lock:
            rec = self._items.get(download_id)
            if not rec:
                return False
            rec["cancelled"] = True
            h = rec.get("handle")
            ih = str(rec.get("info_hash") or "")
            tor_file = str(rec.get("torrent_file") or "")
            sess = self._session
        try:
            if sess is not None and h is not None and h.is_valid():
                lt = _import_lt()
                if delete_files:
                    sess.remove_torrent(h, lt.options_t.delete_files)
                else:
                    sess.remove_torrent(h)
        except Exception:
            pass
        if ih:
            for ext in (".fastresume", ".torrent"):
                p = self._resume_dir / f"{ih}{ext}"
                try:
                    if p.is_file():
                        p.unlink()
                except OSError:
                    pass
        if tor_file and tor_file.startswith(str(self._resume_dir)):
            try:
                Path(tor_file).unlink(missing_ok=True)
            except OSError:
                pass
        with self._lock:
            self._items.pop(download_id, None)
        self._save_state()
        self._emit({
            "type": "download_progress",
            "download_id": download_id,
            "title": rec.get("title") or "Torrent",
            "url": rec.get("url") or "",
            "status": "cancelled",
            "progress": 0.0,
            "downloaded_bytes": 0,
            "total_bytes": int(rec.get("last_total") or 0),
            "speed_mbps": 0.0,
            "upload_kbps": 0.0,
            "num_seeds": 0,
            "num_peers": 0,
            "eta_seconds": None,
            "can_resume": False,
            "segments": [],
            "saved_path": "",
            "error": "",
            "mode": "torrent",
        })
        return True

    def _drain_alerts(self) -> None:
        with self._lock:
            sess = self._session
        if sess is None:
            return
        try:
            lt = _import_lt()
            alerts = sess.pop_alerts()
        except Exception:
            return
        for alert in alerts:
            try:
                if isinstance(alert, lt.save_resume_data_alert):
                    buf = lt.write_resume_data_buf(alert.params)
                    ih = ""
                    try:
                        ihs = alert.handle.info_hashes()
                        ih = str(ihs.v1 if ihs.has_v1() else ihs.v2).lower()
                    except Exception:
                        pass
                    if ih and buf:
                        (self._resume_dir / f"{ih}.fastresume").write_bytes(bytes(buf))
            except Exception:
                pass

    def _poll_loop(self) -> None:
        while not self._stop_ev.wait(POLL_INTERVAL_SECONDS):
            self._drain_alerts()
            with self._lock:
                snapshot = list(self._items.values())
            for rec in snapshot:
                if rec.get("cancelled"):
                    continue
                h = rec.get("handle")
                if h is None:
                    continue
                try:
                    if not h.is_valid():
                        continue
                    st = h.status()
                    did = rec["download_id"]
                    name = str(getattr(st, "name", "") or "").strip()
                    if name:
                        rec["title"] = name
                    ih = ""
                    try:
                        ihs = st.info_hashes
                        ih = str(ihs.v1 if ihs.has_v1() else ihs.v2).lower()
                    except Exception:
                        pass
                    if ih:
                        rec["info_hash"] = ih

                    has_meta = bool(getattr(st, "has_metadata", False))
                    if has_meta and not rec.get("post_meta_announced") and not rec.get("paused"):
                        rec["post_meta_announced"] = True
                        try:
                            ti_meta = h.torrent_file()
                            self._inject_public_trackers(h, torrent_info=ti_meta)
                        except Exception:
                            pass
                        self._trigger_fast_announce(h)
                    total_b = int(getattr(st, "total_wanted", 0) or 0)
                    done_b = int(getattr(st, "total_wanted_done", 0) or 0)
                    if total_b <= 0 and has_meta:
                        total_b = int(getattr(st, "total", 0) or 0)
                        done_b = int(getattr(st, "total_done", 0) or 0)
                    dl_bps = int(getattr(st, "download_rate", 0) or 0)
                    ul_bps = int(getattr(st, "upload_rate", 0) or 0)
                    seeds = int(getattr(st, "num_seeds", 0) or 0)
                    peers = int(getattr(st, "num_peers", 0) or 0)
                    is_finished = bool(
                        has_meta
                        and (
                            getattr(st, "is_finished", False)
                            or getattr(st, "is_seeding", False)
                            or (total_b > 0 and done_b >= total_b)
                        )
                    )
                    prog, pct_val = compute_exact_progress(done_b, total_b, completed=is_finished)
                    rem_b = max(0, total_b - done_b)
                    eta = (rem_b / float(dl_bps)) if (total_b > 0 and dl_bps > 1) else None
                    saved_path, is_multi = self._resolve_saved_path(rec, st)
                    rec["saved_path"] = saved_path
                    rec["is_multifile"] = is_multi
                    rec["last_progress"] = prog
                    rec["last_done"] = done_b
                    rec["last_total"] = total_b

                    # Renouvellement réactif si la vitesse stagne (< 15 Ko/s pendant > 15 s) avec des pairs disponibles
                    now_m = time.monotonic()
                    if (not rec.get("paused")) and (not is_finished) and has_meta and dl_bps < STAGNATION_SPEED_BPS:
                        st_since = float(rec.get("stagnant_since") or now_m)
                        rec["stagnant_since"] = st_since
                        last_ra = float(rec.get("last_stagnant_reannounce") or 0.0)
                        if (now_m - st_since) >= STAGNATION_THRESHOLD_SECONDS and (now_m - last_ra) >= STAGNATION_REANNOUNCE_COOLDOWN_SECONDS:
                            rec["last_stagnant_reannounce"] = now_m
                            self._trigger_fast_announce(h)
                    else:
                        rec["stagnant_since"] = 0.0

                    bar_segments = project_pieces_to_segments(getattr(st, "pieces", ()), num_blocks=24) if has_meta else []
                    peer_rows: list[dict[str, Any]] = []
                    max_peer_kbps = 0.0
                    try:
                        peer_rows, max_peer_kbps = format_top_torrent_peers(h.get_peer_info(), max_rows=16, min_rows=8)
                    except Exception:
                        peer_rows, max_peer_kbps = [], 0.0
                    try:
                        ws_count = len(h.url_seeds()) if hasattr(h, "url_seeds") else 0
                    except Exception:
                        ws_count = 0
                    with self._lock:
                        sess_ref = self._session
                    try:
                        listen_port = int(sess_ref.listen_port()) if sess_ref is not None else 0
                        dht_active = bool(sess_ref.is_dht_running()) if sess_ref is not None else False
                    except Exception:
                        listen_port = 0
                        dht_active = False

                    err_msg = ""
                    try:
                        if st.errc and st.errc.value() != 0:
                            err_msg = str(st.errc.message())
                    except Exception:
                        pass

                    if err_msg:
                        status_s = "error"
                    elif is_finished:
                        status_s = "completed"
                    elif rec.get("paused"):
                        status_s = "paused"
                    elif not has_meta:
                        status_s = "starting"
                    else:
                        status_s = "downloading"

                    status_detail = (
                        "Recherche de sources…"
                        if (status_s == "starting" or (status_s == "downloading" and peers == 0 and dl_bps == 0))
                        else "Réception des données…"
                    )

                    if is_finished and not rec.get("completed"):
                        rec["completed"] = True
                        if rec.get("stop_seeding", self._stop_seeding_on_complete):
                            try:
                                lt = _import_lt()
                                h.unset_flags(lt.torrent_flags.auto_managed)
                                h.pause()
                            except Exception:
                                pass
                        self._save_state()
                        try:
                            from security_shield import apply_mark_of_the_web
                            apply_mark_of_the_web(saved_path, host_url="bittorrent://netdrop")
                        except Exception:
                            pass
                        self._emit({
                            "type": "download_progress",
                            "download_id": did,
                            "title": rec["title"],
                            "url": rec.get("url") or "",
                            "status": "completed",
                            "status_detail": "Terminé",
                            "progress": 1.0,
                            "progress_percent": 100.0,
                            "downloaded_bytes": max(done_b, total_b),
                            "total_bytes": max(total_b, done_b),
                            "speed_mbps": 0.0,
                            "upload_kbps": ul_bps / 1024.0,
                            "num_seeds": seeds,
                            "num_peers": peers,
                            "max_peer_kbps": max_peer_kbps,
                            "webseeds_count": ws_count,
                            "listen_port": listen_port,
                            "dht_active": dht_active,
                            "encryption_status": "Actif (mixte)",
                            "eta_seconds": 0.0,
                            "can_resume": False,
                            "bar_segments": bar_segments,
                            "segments": peer_rows,
                            "saved_path": saved_path,
                            "is_multifile": is_multi,
                            "error": "",
                            "mode": "torrent",
                        })
                        self._emit({
                            "type": "download_completed",
                            "download_id": did,
                            "title": rec["title"],
                            "saved_path": saved_path,
                            "total_bytes": max(total_b, done_b),
                            "is_multifile": is_multi,
                            "mode": "torrent",
                        })
                    elif not rec.get("completed"):
                        self._emit({
                            "type": "download_progress",
                            "download_id": did,
                            "title": rec["title"],
                            "url": rec.get("url") or "",
                            "status": status_s,
                            "status_detail": status_detail,
                            "progress": prog,
                            "progress_percent": pct_val,
                            "downloaded_bytes": done_b,
                            "total_bytes": total_b,
                            "speed_mbps": dl_bps / (1024.0 * 1024.0),
                            "upload_kbps": ul_bps / 1024.0,
                            "num_seeds": seeds,
                            "num_peers": peers,
                            "max_peer_kbps": max_peer_kbps,
                            "webseeds_count": ws_count,
                            "listen_port": listen_port,
                            "dht_active": dht_active,
                            "encryption_status": "Actif (mixte)",
                            "eta_seconds": eta,
                            "can_resume": True,
                            "bar_segments": bar_segments,
                            "segments": peer_rows,
                            "saved_path": saved_path if is_finished else "",
                            "is_multifile": is_multi,
                            "error": err_msg,
                            "mode": "torrent",
                        })
                except Exception as exc:
                    logger.debug("Poll torrent erreur : %s", exc)

            now_m = time.monotonic()
            if (now_m - self._last_resume_save) >= RESUME_SAVE_INTERVAL_SECONDS:
                self._last_resume_save = now_m
                self._request_resume_saves()
                self._save_state()

    def shutdown(self) -> None:
        self._stop_ev.set()
        try:
            self._request_resume_saves()
            self._drain_alerts()
        except Exception:
            pass
        self._save_state()
        if self._poll_thread is not None and self._poll_thread.is_alive():
            self._poll_thread.join(timeout=2.0)
        with self._lock:
            sess = self._session
            self._session = None
        if sess is not None:
            try:
                sess.pause()
            except Exception:
                pass
