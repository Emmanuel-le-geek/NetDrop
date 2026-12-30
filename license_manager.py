"""NetDrop — Gestionnaire centralisé des licences, essai gratuit 7 jours et quotas.

- Vérification cryptographique hors ligne via Ed25519 (clé publique uniquement ;
  aucune clé privée n'est jamais embarquée dans le client).
- Essai gratuit de 7 jours avec empreinte d'intégrité HMAC-SHA256 liée à device_id.
- Détection du recul d'horloge système (max_seen_utc) empêchant de prolonger
  l'essai ou la fenêtre de grâce hors ligne de 72 heures.
- Contrôles de quotas exécutés uniquement AVANT le lancement d'une nouvelle action
  (un transfert ou téléchargement déjà démarré n'est jamais interrompu).
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import json
import logging
import math
import os
import re
import sys
import threading
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Optional

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

logger = logging.getLogger("netdrop.license")

# Constantes internes (ne jamais afficher l'URL serveur dans l'interface ni dans les logs utilisateur)
LICENSE_SERVER_URL = "https://netdrop-signaling.onrender.com"
LICENSE_PUBLIC_KEY_B64 = "BF0SFSQMs6QMrYIIaq8A31fAqj6EX2n3ZKRaCx56Exw="

TRIAL_DAYS = 7
OFFLINE_GRACE_HOURS = 72
AUTO_CHECK_INTERVAL_SECONDS = 12 * 3600
HTTP_TIMEOUT_SECONDS = 60
CLOCK_ROLLBACK_TOLERANCE_SECONDS = 600  # 10 minutes

# Sel applicatif interne pour l'empreinte d'intégrité HMAC-SHA256 de la date de premier lancement
_TRIAL_HMAC_SALT = b"NetDrop::TrialIntegrity::v1::8e4f9a2c"

_CODE_PREFIX = "ND-PRO"
_CODE_GROUP_LEN = 4
_CODE_GROUPS = 3

EUR_XAF_RATE = 655.957

DEFAULT_OFFERS: list[dict[str, Any]] = [
    {
        "plan": "starter_monthly",
        "label": "Essentiel",
        "price": 1000,
        "annual_price": 10000,
        "currency": "FCFA",
        "duration_days": 30,
        "max_devices": 1,
        "live_traffic_enabled": False,
        "daily_traffic_route_quota": 2,
        "extra_device_price": 750,
        "extra_device_period": "mois",
        "device_note": "1 appareil (PC ou téléphone)",
        "extra_device_note": "+750 FCFA/mois par appareil supplémentaire",
        "highlighted": False,
        "badge": "",
    },
    {
        "plan": "plus_monthly",
        "label": "Plus",
        "price": 2000,
        "regular_price": 2500,
        "annual_price": 25000,
        "currency": "FCFA",
        "duration_days": 30,
        "max_devices": 2,
        "live_traffic_enabled": True,
        "daily_traffic_route_quota": 30,
        "device_note": "2 appareils (ex. 1 PC + 1 téléphone)",
        "traffic_note": "Trafic GPS en direct actif sur 1 téléphone à la fois",
        "highlighted": True,
        "badge": "Populaire",
    },
    {
        "plan": "business_monthly",
        "label": "Bureau / Cyber",
        "price": 10000,
        "annual_price": 90000,
        "currency": "FCFA",
        "duration_days": 30,
        "max_devices": 15,
        "live_traffic_enabled": False,
        "daily_traffic_route_quota": 0,
        "extra_device_price": 500,
        "extra_device_period": "mois",
        "device_note": "Jusqu'à 15 postes",
        "extra_device_note": "+500 FCFA/mois par poste supplémentaire",
        "highlighted": False,
        "badge": "",
    },
    {
        "plan": "enterprise_annual",
        "label": "Entreprise Annuel",
        "price": 90000,
        "currency": "FCFA",
        "duration_days": 365,
        "max_devices": 15,
        "live_traffic_enabled": False,
        "daily_traffic_route_quota": 0,
        "extra_device_price": 5000,
        "extra_device_period": "an",
        "device_note": "15 postes inclus",
        "extra_device_note": "+5 000 FCFA/an par poste supplémentaire",
        "highlighted": True,
        "badge": "Meilleure valeur",
    },
    {
        "plan": "fleet_monthly",
        "label": "Flotte",
        "price": 1500,
        "currency": "FCFA",
        "duration_days": 30,
        "max_devices": 1,
        "live_traffic_enabled": True,
        "daily_traffic_route_quota": 50,
        "min_vehicles": 5,
        "device_note": "1 appareil par véhicule (dès 5 véhicules)",
        "traffic_note": "Trafic GPS en direct inclus (50 trajets/j)",
        "highlighted": False,
        "badge": "",
    },
]

DEFAULT_FREE_LIMITS: dict[str, Any] = {
    "max_devices": 1,
    "p2p_transfers_per_day": 5,
    "p2p_max_file_mb": 200,
    "p2p_max_concurrent": 1,
    "max_paired_devices": 2,
    "video_downloads_per_day": 3,
    "video_max_height": 720,
    "video_max_concurrent": 1,
    "browser_unlimited": True,
    "live_traffic_enabled": False,
    "daily_traffic_route_quota": 8,
}

PLAN_LABELS_FR: dict[str, str] = {
    "starter_monthly": "Essentiel",
    "starter_annual": "Essentiel Annuel",
    "plus_monthly": "Plus",
    "plus_annual": "Plus Annuel",
    "business_monthly": "Bureau / Cyber",
    "enterprise_annual": "Entreprise Annuel",
    "fleet_monthly": "Flotte",
    "lifetime": "À vie",
    "trial": "Essai gratuit 7 jours",
    "monthly": "Mensuel",
    "quarterly": "Trimestriel",
    "yearly": "Annuel",
}


def format_eur_approx(fcfa: float | int) -> str:
    """Convertit un montant XAF/FCFA en équivalent indicatif EUR (parité fixe 1 € = 655,957 XAF)."""
    val = max(0.0, float(fcfa or 0.0)) / EUR_XAF_RATE
    if val >= 10.0:
        return f"~{int(round(val))} €"
    rounded = round(val * 10.0) / 10.0
    if abs(rounded - round(rounded)) < 0.05:
        return f"~{int(round(rounded))} €"
    return f"~{rounded:.2f}".replace(".", ",") + " €"


def normalize_whatsapp_digits(raw: str) -> str:
    """Normalise un numéro WhatsApp au format international digits-only (`241...`)."""
    digits = re.sub(r"[^0-9]", "", str(raw or ""))
    if digits.startswith("00"):
        digits = digits[2:]
    if len(digits) in (8, 9) and digits.startswith("0"):
        digits = "241" + digits[1:]
    return digits

# Codes d'erreur serveur entraînant la révocation immédiate du jeton local
_TERMINAL_CHECK_ERRORS = frozenset({
    "revoked",
    "license_revoked",
    "expired",
    "license_expired",
    "invalid_token",
    "device_mismatch",
    "not_found",
    "license_not_found",
    "device_not_registered",
})


def _b64url_decode(data: str) -> bytes:
    pad = "=" * ((4 - len(data) % 4) % 4)
    return base64.urlsafe_b64decode((data + pad).encode("ascii"))


def _default_config_dir() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / "NetDrop"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "NetDrop"
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "netdrop"


def _default_platform_name() -> str:
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _to_iso_utc(value: dt.datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.timezone.utc)
    else:
        value = value.astimezone(dt.timezone.utc)
    return value.isoformat().replace("+00:00", "Z")


def _parse_iso_utc(raw: Any) -> Optional[dt.datetime]:
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def normalize_license_code(raw: str) -> str:
    """Normalise une clé saisie (majuscules, espaces retirés, tirets normalisés)."""
    text = str(raw or "").strip().upper()
    text = text.replace("\u2013", "-").replace("\u2014", "-").replace("\u2212", "-")
    text = re.sub(r"\s+", "", text)
    compact = re.sub(r"[^A-Z0-9]", "", text)
    if compact.startswith("NDPRO") and len(compact) == 5 + (_CODE_GROUP_LEN * _CODE_GROUPS):
        body = compact[5:]
        return f"{_CODE_PREFIX}-" + "-".join(
            body[i : i + _CODE_GROUP_LEN] for i in range(0, len(body), _CODE_GROUP_LEN)
        )
    if "-" not in text and len(compact) == _CODE_GROUP_LEN * _CODE_GROUPS:
        return f"{_CODE_PREFIX}-" + "-".join(
            compact[i : i + _CODE_GROUP_LEN] for i in range(0, len(compact), _CODE_GROUP_LEN)
        )
    return re.sub(r"-+", "-", text).strip("-")


def format_license_key_input(raw: str) -> str:
    """Formate progressivement la saisie utilisateur vers `ND-PRO-XXXX-XXXX-XXXX`."""
    text = str(raw or "").upper()
    text = text.replace("\u2013", "-").replace("\u2014", "-").replace("\u2212", "-")
    compact = re.sub(r"[^A-Z0-9]", "", text)
    if not compact:
        return ""
    if compact.startswith("NDPRO"):
        body = compact[5:17]
    elif compact.startswith("NDP") and len(compact) <= 5:
        if len(compact) <= 2:
            return compact
        return "ND-" + compact[2:]
    elif compact == "N":
        return "N"
    elif compact == "ND":
        return "ND"
    else:
        body = compact[:12]
    groups = [body[i : i + 4] for i in range(0, len(body), 4)]
    if not groups:
        return "ND-PRO-"
    return "ND-PRO-" + "-".join(groups)


def mask_license_key(code: str) -> str:
    """Masque une clé de licence en conservant uniquement les 4 derniers caractères."""
    norm = normalize_license_code(code)
    compact = re.sub(r"[^A-Z0-9]", "", norm)
    last4 = compact[-4:] if len(compact) >= 4 else compact
    return f"ND-PRO-****-****-{last4 or '****'}"


def _compute_trial_hmac(device_id: str, first_launch_iso: str) -> str:
    key = _TRIAL_HMAC_SALT + str(device_id or "").strip().encode("utf-8")
    msg = str(first_launch_iso or "").strip().encode("utf-8")
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def _compute_last_seen_hmac(device_id: str, fingerprint_hash: str, last_seen_iso: str) -> str:
    key = _TRIAL_HMAC_SALT + f"last_seen::{device_id}::{fingerprint_hash}".encode("utf-8")
    msg = str(last_seen_iso or "").strip().encode("utf-8")
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def compute_hardware_fingerprint_hash(fallback_id: str = "") -> str:
    """Calcule une empreinte matérielle stable SHA-256 hors dossier d'installation / %APPDATA%."""
    parts: list[str] = []
    if sys.platform == "win32":
        try:
            import winreg  # type: ignore

            access = winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0)
            for root_path, val_name in (
                (r"SOFTWARE\Microsoft\Cryptography", "MachineGuid"),
                (r"SOFTWARE\Microsoft\SQMClient", "MachineId"),
                (r"HARDWARE\DESCRIPTION\System\BIOS", "BaseBoardProduct"),
                (r"HARDWARE\DESCRIPTION\System\BIOS", "SystemProductName"),
            ):
                try:
                    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, root_path, 0, access) as key:
                        val, _ = winreg.QueryValueEx(key, val_name)
                        clean = str(val or "").strip()
                        if clean:
                            parts.append(f"{val_name}={clean}")
                except OSError:
                    continue
        except Exception:
            pass
        try:
            import ctypes

            serial = ctypes.c_uint32(0)
            sys_drive = os.environ.get("SystemDrive", "C:").rstrip("\\/") + "\\"
            ok = ctypes.windll.kernel32.GetVolumeInformationW(
                sys_drive, None, 0, ctypes.byref(serial), None, None, None, 0
            )
            if ok and serial.value:
                parts.append(f"VolSerial={serial.value:08x}")
        except Exception:
            pass
    else:
        for mid_path in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
            try:
                p = Path(mid_path)
                if p.is_file():
                    raw = p.read_text(encoding="utf-8", errors="ignore").strip()
                    if raw:
                        parts.append(f"MachineId={raw}")
                        break
            except OSError:
                continue

    if not parts:
        import platform
        import uuid

        parts.append(f"Node={uuid.getnode():012x}")
        parts.append(f"Plat={platform.system()}|{platform.machine()}")
        if fallback_id:
            parts.append(f"Fallback={str(fallback_id).strip()}")

    raw_fp = "|".join(parts).encode("utf-8")
    return hashlib.sha256(raw_fp).hexdigest()


def verify_ed25519_token(
    token: str,
    public_key_b64: str = LICENSE_PUBLIC_KEY_B64,
    expected_device_id: Optional[str] = None,
) -> dict[str, Any]:
    """Vérifie strictement la signature Ed25519 d'un jeton `<b64url_json>.<b64url_sig>`.

    Attention : le serveur signe les octets JSON UTF-8 décodés du premier segment,
    et non la chaîne base64url brute.
    """
    parts = str(token or "").strip().split(".")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise ValueError("Format de jeton de licence invalide.")
    try:
        body_bytes = _b64url_decode(parts[0])
        sig_bytes = _b64url_decode(parts[1])
    except Exception as exc:
        raise ValueError("Encodage base64url du jeton invalide.") from exc
    if len(sig_bytes) != 64:
        raise ValueError("Longueur de signature Ed25519 invalide.")
    try:
        pub_raw = base64.b64decode(str(public_key_b64 or "").strip())
        if len(pub_raw) != 32:
            raise ValueError("Clé publique Ed25519 invalide.")
        pub_key = Ed25519PublicKey.from_public_bytes(pub_raw)
        pub_key.verify(sig_bytes, body_bytes)
    except InvalidSignature as exc:
        raise ValueError("Signature Ed25519 invalide.") from exc
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"Erreur de vérification Ed25519 : {exc}") from exc

    try:
        payload = json.loads(body_bytes.decode("utf-8"))
    except Exception as exc:
        raise ValueError("Contenu JSON du jeton invalide.") from exc
    if not isinstance(payload, dict):
        raise ValueError("Contenu du jeton invalide.")
    if expected_device_id is not None:
        if str(payload.get("device_id") or "") != str(expected_device_id):
            raise ValueError("Ce jeton est lié à un autre appareil.")
    return payload


def _get_ca_bundle_path() -> Optional[str]:
    try:
        from video_downloader import ensure_permanent_ca_bundle
        ca = ensure_permanent_ca_bundle()
        if ca and Path(ca).is_file():
            return str(ca)
    except Exception:
        pass
    try:
        import certifi
        ca = certifi.where()
        if ca and Path(ca).is_file():
            return str(ca)
    except Exception:
        pass
    return None


def _enrich_offers(raw_offers: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_offers, list) or not raw_offers:
        return [dict(o) for o in DEFAULT_OFFERS]
    highlight_map = {
        "plus_monthly": (True, "Populaire"),
        "enterprise_annual": (True, "Meilleure valeur"),
    }
    enriched: list[dict[str, Any]] = []
    for item in raw_offers:
        if not isinstance(item, dict):
            continue
        plan = str(item.get("plan") or "").strip()
        if not plan:
            continue
        hl, badge = highlight_map.get(plan, (False, ""))
        merged = dict(item)
        merged.update({
            "plan": plan,
            "label": str(item.get("label") or PLAN_LABELS_FR.get(plan, plan)),
            "price": int(item.get("price") or 0),
            "currency": str(item.get("currency") or "FCFA"),
            "duration_days": None if (plan == "lifetime" or item.get("duration_days") is None) else int(item["duration_days"]),
            "max_devices": int(item.get("max_devices") or 1),
            "highlighted": bool(item.get("highlighted", hl)),
            "badge": str(item.get("badge") if item.get("badge") is not None else badge),
        })
        enriched.append(merged)
    return enriched or [dict(o) for o in DEFAULT_OFFERS]


def _translate_server_error(code: str, server_message: str, payload: Optional[dict[str, Any]] = None) -> str:
    err = str(code or "").strip().lower()
    if err in ("invalid_code", "not_found", "license_not_found"):
        return "Clé introuvable ou invalide. Vérifiez le format ND-PRO-XXXX-XXXX-XXXX."
    if err in ("revoked", "license_revoked"):
        return "Cette licence a été révoquée. Contactez le support pour assistance."
    if err in ("expired", "license_expired"):
        return "Cette licence a expiré. Renouvelez votre abonnement pour continuer en mode Pro."
    if err in ("max_devices_reached", "device_limit_reached"):
        devices = (payload or {}).get("devices") or []
        names: list[str] = []
        if isinstance(devices, list):
            for dev in devices:
                if isinstance(dev, dict):
                    dname = str(dev.get("device_name") or dev.get("device_id") or "").strip()
                    plat = str(dev.get("platform") or "").strip()
                    if dname:
                        names.append(f"{dname} ({plat})" if plat else dname)
        suffix = f" Appareils actifs : {', '.join(names)}." if names else ""
        return (
            "Nombre maximal d'appareils atteint pour cette clé."
            f"{suffix} Désactivez un ancien appareil depuis NetDrop pour libérer une place."
        )
    if err == "device_swap_limit_reached":
        return (
            "Limite de 2 changements d'appareil par période de 30 jours atteinte. "
            "En cas de perte ou de panne, contactez le support WhatsApp."
        )
    if err == "rate_limited":
        retry = (payload or {}).get("retry_after")
        if retry:
            return f"Trop de tentatives. Réessayez dans {retry} s."
        return "Trop de tentatives. Patientez une minute puis réessayez."
    if err == "device_mismatch":
        return "Cette licence est associée à un autre appareil."
    if server_message:
        return str(server_message)
    return "Impossible de vérifier la licence pour le moment."


class LicenseManager:
    """Gestionnaire thread-safe de l'état de licence, de l'essai 7 j et des quotas."""

    def __init__(
        self,
        device_id: str,
        device_name: str = "",
        platform_name: Optional[str] = None,
        state_path: Optional[Path] = None,
        server_url: str = LICENSE_SERVER_URL,
        public_key_b64: str = LICENSE_PUBLIC_KEY_B64,
        now_fn: Optional[Callable[[], dt.datetime]] = None,
        device_fingerprint_hash: Optional[str] = None,
    ) -> None:
        self._lock = threading.RLock()
        self.device_id = str(device_id or "").strip()
        self.device_name = str(device_name or self.device_id).strip()
        self.platform_name = str(platform_name or _default_platform_name()).strip().lower()
        self.state_path = Path(state_path) if state_path is not None else (_default_config_dir() / "license_state.json")
        self._server_url = str(server_url or LICENSE_SERVER_URL).rstrip("/")
        self._public_key_b64 = str(public_key_b64 or LICENSE_PUBLIC_KEY_B64).strip()
        self._now_fn: Callable[[], dt.datetime] = now_fn or _utc_now
        self.device_fingerprint_hash = str(
            device_fingerprint_hash or compute_hardware_fingerprint_hash(self.device_id)
        ).strip().lower()
        self._last_check_offline = False
        self._state: dict[str, Any] = {}
        self._load_or_init()

    def _effective_now_locked(self, update_max: bool = True) -> tuple[dt.datetime, bool]:
        raw_now = self._now_fn()
        if raw_now.tzinfo is None:
            raw_now = raw_now.replace(tzinfo=dt.timezone.utc)
        else:
            raw_now = raw_now.astimezone(dt.timezone.utc)

        max_seen = _parse_iso_utc(self._state.get("max_seen_utc"))
        last_seen_iso = str(self._state.get("last_seen_utc") or "").strip()
        last_seen_dt = _parse_iso_utc(last_seen_iso)
        last_seen_hmac = str(self._state.get("last_seen_hmac") or "").strip()
        rollback = bool(self._state.get("clock_rollback_detected", False))
        suspended = bool(self._state.get("trial_suspended", False))
        dirty = False

        # Vérifier l'intégrité HMAC de last_seen_utc s'il est présent
        if last_seen_iso and last_seen_hmac:
            expected_lh = _compute_last_seen_hmac(self.device_id, self.device_fingerprint_hash, last_seen_iso)
            if not hmac.compare_digest(last_seen_hmac, expected_lh):
                rollback = True
                suspended = True
                if not self._state.get("clock_rollback_detected") or not self._state.get("trial_suspended"):
                    self._state["clock_rollback_detected"] = True
                    self._state["trial_suspended"] = True
                    dirty = True

        ref_seen = max_seen
        if last_seen_dt is not None and (ref_seen is None or last_seen_dt > ref_seen):
            ref_seen = last_seen_dt

        if ref_seen is not None:
            if raw_now < ref_seen - dt.timedelta(seconds=CLOCK_ROLLBACK_TOLERANCE_SECONDS):
                rollback = True
                suspended = True
                if not self._state.get("clock_rollback_detected") or not self._state.get("trial_suspended"):
                    self._state["clock_rollback_detected"] = True
                    self._state["trial_suspended"] = True
                    dirty = True
                eff_now = ref_seen
            else:
                eff_now = max(raw_now, ref_seen)
                if update_max and (max_seen is None or raw_now > max_seen):
                    iso_now = _to_iso_utc(raw_now)
                    self._state["max_seen_utc"] = iso_now
                    dirty = True
                if update_max and not suspended and (last_seen_dt is None or raw_now > last_seen_dt):
                    iso_now = _to_iso_utc(raw_now)
                    self._state["last_seen_utc"] = iso_now
                    self._state["last_seen_hmac"] = _compute_last_seen_hmac(
                        self.device_id, self.device_fingerprint_hash, iso_now
                    )
                    dirty = True
        else:
            eff_now = raw_now
            if update_max:
                iso_now = _to_iso_utc(raw_now)
                self._state["max_seen_utc"] = iso_now
                self._state["last_seen_utc"] = iso_now
                self._state["last_seen_hmac"] = _compute_last_seen_hmac(
                    self.device_id, self.device_fingerprint_hash, iso_now
                )
                dirty = True

        if dirty:
            self._save_locked()
        return eff_now, rollback

    def _load_or_init(self) -> None:
        with self._lock:
            loaded: dict[str, Any] = {}
            if self.state_path.is_file():
                try:
                    raw = json.loads(self.state_path.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        loaded = raw
                except Exception:
                    loaded = {}

            now = self._now_fn()
            if now.tzinfo is None:
                now = now.replace(tzinfo=dt.timezone.utc)
            else:
                now = now.astimezone(dt.timezone.utc)
            now_iso = _to_iso_utc(now)

            self._state = loaded
            dirty = False

            stored_dev = str(self._state.get("device_id") or "").strip()
            if not stored_dev:
                self._state["device_id"] = self.device_id
                dirty = True
            elif stored_dev != self.device_id:
                first_iso = str(self._state.get("first_launch_utc") or "").strip()
                stored_hmac = str(self._state.get("trial_hmac") or "").strip()
                if first_iso and stored_hmac and hmac.compare_digest(
                    stored_hmac, _compute_trial_hmac(stored_dev, first_iso)
                ):
                    # Réassociation défensive sans modifier first_launch_utc (aucune prolongation d'essai)
                    old_fp = str(self._state.get("device_fingerprint_hash") or self.device_fingerprint_hash).strip().lower()
                    last_iso = str(self._state.get("last_seen_utc") or "").strip()
                    last_lh = str(self._state.get("last_seen_hmac") or "").strip()
                    self._state["device_id"] = self.device_id
                    self._state["trial_hmac"] = _compute_trial_hmac(self.device_id, first_iso)
                    if last_iso and last_lh and hmac.compare_digest(
                        last_lh, _compute_last_seen_hmac(stored_dev, old_fp, last_iso)
                    ):
                        self._state["last_seen_hmac"] = _compute_last_seen_hmac(
                            self.device_id, self.device_fingerprint_hash, last_iso
                        )
                    self._state.pop("token", None)
                    self._state.pop("last_verified_utc", None)
                    dirty = True

            if not self._state.get("first_launch_utc"):
                self._state["first_launch_utc"] = now_iso
                self._state["trial_hmac"] = _compute_trial_hmac(self.device_id, now_iso)
                dirty = True

            if not self._state.get("max_seen_utc"):
                self._state["max_seen_utc"] = now_iso
                dirty = True

            if not self._state.get("last_seen_utc"):
                self._state["last_seen_utc"] = str(self._state.get("max_seen_utc") or now_iso)
                self._state["last_seen_hmac"] = _compute_last_seen_hmac(
                    self.device_id, self.device_fingerprint_hash, self._state["last_seen_utc"]
                )
                dirty = True
            elif not self._state.get("last_seen_hmac"):
                self._state["last_seen_hmac"] = _compute_last_seen_hmac(
                    self.device_id, self.device_fingerprint_hash, str(self._state["last_seen_utc"])
                )
                dirty = True

            if self._state.get("device_fingerprint_hash") != self.device_fingerprint_hash:
                old_fp = str(self._state.get("device_fingerprint_hash") or "").strip()
                self._state["device_fingerprint_hash"] = self.device_fingerprint_hash
                if not old_fp and self._state.get("last_seen_utc"):
                    self._state["last_seen_hmac"] = _compute_last_seen_hmac(
                        self.device_id, self.device_fingerprint_hash, str(self._state["last_seen_utc"])
                    )
                dirty = True

            if not isinstance(self._state.get("daily_counters"), dict):
                self._state["daily_counters"] = {
                    "date": now.strftime("%Y-%m-%d"),
                    "p2p_sent": 0,
                    "video_downloads": 0,
                }
                dirty = True

            if not isinstance(self._state.get("cached_config"), dict):
                self._state["cached_config"] = {}
                dirty = True

            if dirty:
                self._save_locked()

    def _save_locked(self) -> None:
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self.state_path.with_suffix(".tmp")
            tmp_path.write_text(json.dumps(self._state, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp_path, self.state_path)
        except Exception as exc:
            logger.debug("Impossible d'enregistrer license_state.json : %s", exc)

    def _ensure_daily_counters_locked(self, eff_now: dt.datetime) -> dict[str, Any]:
        today = eff_now.strftime("%Y-%m-%d")
        counters = self._state.get("daily_counters")
        if not isinstance(counters, dict) or counters.get("date") != today:
            counters = {"date": today, "p2p_sent": 0, "video_downloads": 0}
            self._state["daily_counters"] = counters
            self._save_locked()
        return counters

    def _get_free_limits_locked(self) -> dict[str, Any]:
        cached = (self._state.get("cached_config") or {}).get("free_limits")
        limits = dict(DEFAULT_FREE_LIMITS)
        if isinstance(cached, dict):
            for key in (
                "p2p_transfers_per_day",
                "p2p_max_file_mb",
                "max_paired_devices",
                "video_downloads_per_day",
                "video_max_height",
                "video_max_concurrent",
            ):
                if key in cached and cached[key] is not None:
                    try:
                        limits[key] = int(cached[key])
                    except (TypeError, ValueError):
                        pass
            if "browser_unlimited" in cached:
                limits["browser_unlimited"] = bool(cached["browser_unlimited"])
        return limits

    def _is_trial_intact_locked(self) -> tuple[bool, Optional[dt.datetime]]:
        first_iso = str(self._state.get("first_launch_utc") or "").strip()
        stored_hmac = str(self._state.get("trial_hmac") or "").strip()
        first_dt = _parse_iso_utc(first_iso)
        if first_dt is None or not stored_hmac:
            return False, None
        expected = _compute_trial_hmac(self.device_id, first_iso)
        if not hmac.compare_digest(stored_hmac, expected):
            return False, first_dt
        return True, first_dt

    def get_status(self) -> dict[str, Any]:
        """Évalue et retourne le statut complet de licence (Ed25519 + essai + grâce 72 h)."""
        with self._lock:
            eff_now, rollback = self._effective_now_locked(update_max=True)
            counters = self._ensure_daily_counters_locked(eff_now)
            free_limits = self._get_free_limits_locked()
            cached_cfg = self._state.get("cached_config") or {}
            offers = _enrich_offers(cached_cfg.get("offers"))
            support_whatsapp = str(cached_cfg.get("support_whatsapp") or "").strip()
            raw_pm = cached_cfg.get("payment_methods")
            payment_methods = {
                "whatsapp": bool(support_whatsapp) if not isinstance(raw_pm, dict) else bool(raw_pm.get("whatsapp", bool(support_whatsapp))),
                "singpay": bool(raw_pm.get("singpay", False)) if isinstance(raw_pm, dict) else False,
                "lemonsqueezy": bool(raw_pm.get("lemonsqueezy", False)) if isinstance(raw_pm, dict) else False,
            }

            trial_intact, first_dt = self._is_trial_intact_locked()
            trial_tampered = not trial_intact
            trial_suspended = bool(self._state.get("trial_suspended", False) or rollback)
            server_trial_status = str(self._state.get("server_trial_status") or "").strip().lower()
            server_trial_exp_dt = _parse_iso_utc(self._state.get("server_trial_expires_at"))
            trial_days_left = 0
            trial_expires_iso: Optional[str] = None
            if server_trial_status == "expired":
                trial_days_left = 0
                trial_expires_iso = _to_iso_utc(server_trial_exp_dt) if server_trial_exp_dt else None
            elif server_trial_exp_dt is not None:
                trial_expires_iso = _to_iso_utc(server_trial_exp_dt)
                remaining_sec = (server_trial_exp_dt - eff_now).total_seconds()
                if remaining_sec > 0 and not trial_suspended:
                    trial_days_left = max(1, int(math.ceil(remaining_sec / 86400.0)))
            elif trial_intact and first_dt is not None:
                trial_end = first_dt + dt.timedelta(days=TRIAL_DAYS)
                trial_expires_iso = _to_iso_utc(trial_end)
                remaining_sec = (trial_end - eff_now).total_seconds()
                if remaining_sec > 0 and not trial_suspended:
                    trial_days_left = max(1, int(math.ceil(remaining_sec / 86400.0)))

            # 1) Vérification du jeton Ed25519 Pro
            token = str(self._state.get("token") or "").strip()
            last_verified_dt = _parse_iso_utc(self._state.get("last_verified_utc"))
            offline_grace_expired = False
            token_expired = False

            if token:
                try:
                    payload = verify_ed25519_token(
                        token,
                        public_key_b64=self._public_key_b64,
                        expected_device_id=self.device_id,
                    )
                    exp_raw = payload.get("expires_at")
                    is_lifetime = exp_raw is None
                    exp_dt = None if is_lifetime else _parse_iso_utc(exp_raw)
                    not_expired = is_lifetime or (exp_dt is not None and exp_dt > eff_now)

                    if not not_expired:
                        token_expired = True
                    elif last_verified_dt is None:
                        offline_grace_expired = True
                    else:
                        age_hours = max(0.0, (eff_now - last_verified_dt).total_seconds() / 3600.0)
                        if age_hours <= OFFLINE_GRACE_HOURS:
                            plan = str(payload.get("plan") or "starter_monthly")
                            plan_label = PLAN_LABELS_FR.get(plan, plan)
                            max_dev = int(payload.get("max_devices") or 2)
                            used_dev = int(payload.get("devices_used") or 1)
                            code_last4 = str(payload.get("code_last4") or "****")
                            masked_key = str(self._state.get("masked_key") or f"ND-PRO-****-****-{code_last4}")
                            offline_grace = bool(self._last_check_offline or age_hours >= 12.5)
                            hours_left = max(0.0, OFFLINE_GRACE_HOURS - age_hours)
                            badge = "Pro (Hors ligne)" if offline_grace else f"Pro • {plan_label}"
                            return {
                                "tier": "pro",
                                "is_pro": True,
                                "offline_grace": offline_grace,
                                "offline_grace_expired": False,
                                "offline_grace_hours_left": round(hours_left, 1),
                                "token_expired": False,
                                "trial_days_left": 0,
                                "trial_tampered": trial_tampered,
                                "clock_rollback_detected": rollback,
                                "plan": plan,
                                "plan_label": plan_label,
                                "expires_at": None if is_lifetime else _to_iso_utc(exp_dt) if exp_dt else None,
                                "is_lifetime": is_lifetime,
                                "max_devices": max_dev,
                                "devices_used": used_dev,
                                "masked_key": masked_key,
                                "device_id": self.device_id,
                                "free_limits": free_limits,
                                "daily_p2p_used": int(counters.get("p2p_sent") or 0),
                                "daily_video_used": int(counters.get("video_downloads") or 0),
                                "offers": offers,
                                "support_whatsapp": support_whatsapp,
                                "payment_methods": payment_methods,
                                "badge_text": badge,
                                "last_verified_utc": _to_iso_utc(last_verified_dt),
                            }
                        else:
                            offline_grace_expired = True
                except ValueError:
                    # Jeton invalide / falsifié -> ignoré (ne donne aucun droit Pro)
                    token_expired = False

            # 2) Essai gratuit 7 jours (si intègre, non suspendu et non expiré)
            if trial_days_left > 0 and not trial_suspended:
                return {
                    "tier": "trial",
                    "is_pro": True,
                    "offline_grace": False,
                    "offline_grace_expired": offline_grace_expired,
                    "offline_grace_hours_left": 0.0,
                    "token_expired": token_expired,
                    "trial_days_left": trial_days_left,
                    "trial_status": "active",
                    "trial_suspended": False,
                    "trial_tampered": trial_tampered,
                    "clock_rollback_detected": rollback,
                    "plan": "trial",
                    "plan_label": "Essai gratuit 7 jours",
                    "expires_at": trial_expires_iso,
                    "is_lifetime": False,
                    "max_devices": int(free_limits.get("max_paired_devices", 2)),
                    "devices_used": 1,
                    "masked_key": "",
                    "device_id": self.device_id,
                    "device_fingerprint_hash": self.device_fingerprint_hash,
                    "free_limits": free_limits,
                    "daily_p2p_used": int(counters.get("p2p_sent") or 0),
                    "daily_video_used": int(counters.get("video_downloads") or 0),
                    "offers": offers,
                    "support_whatsapp": support_whatsapp,
                    "payment_methods": payment_methods,
                    "badge_text": f"Essai Pro • {trial_days_left} j",
                    "last_verified_utc": _to_iso_utc(last_verified_dt) if last_verified_dt else None,
                }

            # 3) Version gratuite (ou essai suspendu en attente de resynchronisation serveur)
            return {
                "tier": "free",
                "is_pro": False,
                "offline_grace": False,
                "offline_grace_expired": offline_grace_expired,
                "offline_grace_hours_left": 0.0,
                "token_expired": token_expired,
                "trial_days_left": 0,
                "trial_status": "suspended" if trial_suspended else "expired",
                "trial_suspended": trial_suspended,
                "trial_tampered": trial_tampered,
                "clock_rollback_detected": rollback,
                "plan": "free",
                "plan_label": "Version gratuite",
                "expires_at": trial_expires_iso,
                "is_lifetime": False,
                "max_devices": int(free_limits.get("max_paired_devices", 2)),
                "devices_used": 1,
                "masked_key": str(self._state.get("masked_key") or ""),
                "device_id": self.device_id,
                "device_fingerprint_hash": self.device_fingerprint_hash,
                "free_limits": free_limits,
                "daily_p2p_used": int(counters.get("p2p_sent") or 0),
                "daily_video_used": int(counters.get("video_downloads") or 0),
                "offers": offers,
                "support_whatsapp": support_whatsapp,
                "payment_methods": payment_methods,
                "badge_text": "Resync requise" if trial_suspended else "Passer à Pro",
                "last_verified_utc": _to_iso_utc(last_verified_dt) if last_verified_dt else None,
            }

    def has_stored_token(self) -> bool:
        with self._lock:
            return bool(str(self._state.get("token") or "").strip())

    def set_device_name(self, device_name: str) -> None:
        with self._lock:
            self.device_name = str(device_name or self.device_id).strip()

    # ------------------------------------------------------------------
    # Contrôles de quotas (lecture avant action, incrément après lancement)
    # ------------------------------------------------------------------

    def can_send_p2p(self, file_sizes_bytes: list[int], active_transfers_count: int = 0) -> tuple[bool, str]:
        status = self.get_status()
        if status["is_pro"]:
            return True, ""
        limits = status["free_limits"]
        max_per_day = int(limits.get("p2p_transfers_per_day", 5))
        max_file_mb = int(limits.get("p2p_max_file_mb", 200))
        max_concurrent = int(limits.get("p2p_max_concurrent", 1))
        if int(active_transfers_count) >= max_concurrent:
            return False, (
                f"Version gratuite limitée à {max_concurrent} transfert P2P à la fois. "
                "Attendez la fin du transfert en cours ou passez à NetDrop Pro."
            )
        if len(file_sizes_bytes) > 1:
            return False, (
                "L'envoi de plusieurs fichiers en lot est réservé à NetDrop Pro. "
                "Envoyez un fichier à la fois (max 200 Mo) ou activez une licence."
            )
        used = int(status["daily_p2p_used"])
        if used >= max_per_day:
            return False, (
                f"Limite gratuite atteinte : {used}/{max_per_day} transferts P2P envoyés aujourd'hui. "
                "Passez à NetDrop Pro pour envoyer en illimité."
            )
        max_bytes = max_file_mb * 1024 * 1024
        largest = max((int(s or 0) for s in file_sizes_bytes), default=0)
        if largest > max_bytes:
            largest_mb = largest / (1024 * 1024)
            return False, (
                f"Fichier trop volumineux pour la version gratuite ({largest_mb:.0f} Mo > {max_file_mb} Mo). "
                "Passez à NetDrop Pro pour transférer des fichiers sans limite de taille."
            )
        return True, ""

    def can_start_download(
        self,
        kind: str = "direct",
        active_downloads_count: int = 0,
        is_queue_or_batch: bool = False,
    ) -> tuple[bool, str]:
        status = self.get_status()
        if status["is_pro"]:
            return True, ""
        norm_kind = str(kind or "direct").strip().lower()
        if norm_kind in ("video", "hls", "torrent"):
            labels = {
                "video": "Le téléchargement vidéo",
                "hls": "Le téléchargement de flux vidéo",
                "torrent": "Le téléchargement Torrent",
            }
            return False, (
                f"{labels[norm_kind]} est réservé à l'essai gratuit et à NetDrop Pro. "
                "En version gratuite, les téléchargements directs simples (1 connexion, avec Pause et Annuler) restent disponibles."
            )
        if is_queue_or_batch:
            return False, (
                "La file d'attente et le téléchargement par lot sont réservés à NetDrop Pro. "
                "Lancez un téléchargement unique ou activez une licence."
            )
        if int(active_downloads_count) >= 1:
            return False, (
                "Version gratuite limitée à 1 téléchargement simultané (1 connexion). "
                "Attendez la fin du téléchargement en cours ou passez à NetDrop Pro."
            )
        return True, ""

    def get_download_constraints(self) -> dict[str, Any]:
        status = self.get_status()
        if status["is_pro"]:
            return {"max_workers": None, "allow_queue": True, "allow_video": True, "allow_torrent": True}
        return {"max_workers": 1, "allow_queue": False, "allow_video": False, "allow_torrent": False}

    def record_p2p_send(self) -> None:
        with self._lock:
            eff_now, _ = self._effective_now_locked(update_max=True)
            counters = self._ensure_daily_counters_locked(eff_now)
            counters["p2p_sent"] = int(counters.get("p2p_sent") or 0) + 1
            self._save_locked()

    def can_add_device(self, current_paired_count: int) -> tuple[bool, str]:
        status = self.get_status()
        max_dev = int(status["max_devices"])
        if int(current_paired_count) >= max_dev:
            if status["tier"] == "pro":
                return False, (
                    f"Limite atteinte pour votre offre {status['plan_label']} ({current_paired_count}/{max_dev} appareils). "
                    "Passez à une offre supérieure pour connecter davantage d'appareils."
                )
            return False, (
                f"Limite atteinte : {current_paired_count}/{max_dev} appareils appairés maximum "
                "en version gratuite/essai. Passez à NetDrop Pro pour en ajouter davantage."
            )
        return True, ""

    def can_start_video_download(
        self,
        requested_height: Optional[int],
        active_downloads_count: int,
        is_queue_or_batch: bool = False,
    ) -> tuple[bool, str]:
        status = self.get_status()
        if status["is_pro"]:
            return True, ""
        limits = status["free_limits"]
        max_per_day = int(limits.get("video_downloads_per_day", 3))
        max_height = int(limits.get("video_max_height", 720))
        max_concurrent = int(limits.get("video_max_concurrent", 1))
        used = int(status["daily_video_used"])

        if is_queue_or_batch:
            return False, (
                "La file d'attente et le téléchargement par lot sont réservés à NetDrop Pro. "
                "Lancez un téléchargement unique ou passez à Pro."
            )
        if int(active_downloads_count) >= max_concurrent:
            return False, (
                f"Limite gratuite atteinte : {max_concurrent} téléchargement vidéo simultané maximum. "
                "Attendez la fin du téléchargement en cours ou passez à NetDrop Pro."
            )
        if used >= max_per_day:
            return False, (
                f"Limite gratuite atteinte : {used}/{max_per_day} téléchargements vidéo effectués aujourd'hui. "
                "Passez à NetDrop Pro pour télécharger sans limite."
            )
        if requested_height is not None and int(requested_height) > max_height:
            return False, (
                f"La résolution {int(requested_height)}p est réservée à NetDrop Pro "
                f"(version gratuite limitée à {max_height}p)."
            )
        return True, ""

    def record_video_download(self) -> None:
        with self._lock:
            eff_now, _ = self._effective_now_locked(update_max=True)
            counters = self._ensure_daily_counters_locked(eff_now)
            counters["video_downloads"] = int(counters.get("video_downloads") or 0) + 1
            self._save_locked()

    def get_video_download_constraints(self) -> dict[str, Any]:
        status = self.get_status()
        if status["is_pro"]:
            return {"max_height": None, "max_workers": None, "allow_queue": True}
        limits = status["free_limits"]
        return {
            "max_height": int(limits.get("video_max_height", 720)),
            "max_workers": int(limits.get("video_max_concurrent", 1)),
            "allow_queue": False,
        }

    # ------------------------------------------------------------------
    # Appels réseau (60 s timeout, bundle CA permanent)
    # ------------------------------------------------------------------

    def _http_request(self, method: str, path: str, json_body: Optional[dict[str, Any]] = None) -> tuple[int, dict[str, Any]]:
        import requests

        url = f"{self._server_url}{path}"
        ca_bundle = _get_ca_bundle_path()
        verify: Any = ca_bundle if ca_bundle else True
        resp = requests.request(
            method=method.upper(),
            url=url,
            json=json_body,
            timeout=HTTP_TIMEOUT_SECONDS,
            verify=verify,
        )
        try:
            data = resp.json()
            if not isinstance(data, dict):
                data = {}
        except Exception:
            data = {}
        return int(resp.status_code), data

    def fetch_config(self) -> dict[str, Any]:
        """Récupère les offres, limites gratuites et moyens de paiement actifs."""
        try:
            status_code, data = self._http_request("GET", "/api/license/config")
            if status_code == 200 and data.get("ok"):
                with self._lock:
                    self._state["cached_config"] = {
                        "offers": data.get("offers"),
                        "free_limits": data.get("free_limits"),
                        "support_whatsapp": str(data.get("support_whatsapp") or "").strip(),
                        "payment_methods": data.get("payment_methods"),
                        "trial_days": data.get("trial_days", TRIAL_DAYS),
                        "currency": data.get("currency", "FCFA"),
                        "updated_at": _to_iso_utc(self._now_fn()),
                    }
                    self._save_locked()
                return {"ok": True, "status": self.get_status()}
            return {"ok": False, "error": "server_error", "message": "Impossible d'actualiser les offres."}
        except Exception:
            return {
                "ok": False,
                "error": "network_error",
                "message": "Serveur temporairement inaccessible (il est peut-être en cours de réveil).",
            }

    def activate(self, code: str, device_name: Optional[str] = None) -> dict[str, Any]:
        """Active une clé `ND-PRO-XXXX-XXXX-XXXX` et vérifie strictement le jeton Ed25519."""
        norm_code = normalize_license_code(code)
        if not norm_code or len(norm_code) < 8:
            return {
                "ok": False,
                "error": "invalid_code",
                "message": "Veuillez saisir une clé valide au format ND-PRO-XXXX-XXXX-XXXX.",
            }
        eff_name = str(device_name or self.device_name or self.device_id).strip()
        try:
            status_code, data = self._http_request(
                "POST",
                "/api/license/activate",
                json_body={
                    "code": norm_code,
                    "device_id": self.device_id,
                    "device_name": eff_name,
                    "platform": self.platform_name,
                },
            )
        except Exception:
            return {
                "ok": False,
                "error": "network_error",
                "message": (
                    "Impossible de joindre le serveur de licences. Vérifiez votre connexion internet "
                    "(le serveur gratuit peut prendre jusqu'à 60 s pour se réveiller)."
                ),
            }

        if status_code == 200 and data.get("ok") and data.get("token"):
            token = str(data["token"]).strip()
            try:
                verify_ed25519_token(
                    token,
                    public_key_b64=self._public_key_b64,
                    expected_device_id=self.device_id,
                )
            except ValueError as exc:
                return {
                    "ok": False,
                    "error": "invalid_token",
                    "message": f"Réponse de licence rejetée : {exc}",
                }
            with self._lock:
                eff_now, _ = self._effective_now_locked(update_max=True)
                self.device_name = eff_name
                self._state["token"] = token
                self._state["masked_key"] = mask_license_key(norm_code)
                self._state["last_verified_utc"] = _to_iso_utc(eff_now)
                self._last_check_offline = False
                self._save_locked()
            return {"ok": True, "status": self.get_status(), "message": "Licence NetDrop Pro activée avec succès !"}

        err_code = str(data.get("error") or f"http_{status_code}")
        msg = _translate_server_error(err_code, str(data.get("message") or ""), data)
        return {"ok": False, "error": err_code, "message": msg, "devices": data.get("devices")}

    def check(self) -> dict[str, Any]:
        """Vérifie et rafraîchit le jeton auprès du serveur (avec tolérance 72 h hors ligne)."""
        with self._lock:
            token = str(self._state.get("token") or "").strip()
        if not token:
            return {"ok": True, "offline": False, "status": self.get_status()}

        try:
            status_code, data = self._http_request(
                "POST",
                "/api/license/check",
                json_body={"token": token, "device_id": self.device_id},
            )
        except Exception:
            with self._lock:
                self._last_check_offline = True
            return {
                "ok": False,
                "offline": True,
                "error": "network_error",
                "message": "Mode hors ligne : votre licence reste active pendant le délai de grâce (72 h).",
                "status": self.get_status(),
            }

        if status_code == 200 and data.get("ok") and data.get("token"):
            new_token = str(data["token"]).strip()
            try:
                verify_ed25519_token(
                    new_token,
                    public_key_b64=self._public_key_b64,
                    expected_device_id=self.device_id,
                )
            except ValueError as exc:
                return {"ok": False, "offline": False, "error": "invalid_token", "message": str(exc), "status": self.get_status()}
            with self._lock:
                eff_now, _ = self._effective_now_locked(update_max=True)
                self._state["token"] = new_token
                self._state["last_verified_utc"] = _to_iso_utc(eff_now)
                self._last_check_offline = False
                self._save_locked()
            return {"ok": True, "offline": False, "status": self.get_status()}

        err_code = str(data.get("error") or "").strip().lower()
        if status_code in (401, 403, 404) or err_code in _TERMINAL_CHECK_ERRORS:
            with self._lock:
                self._state.pop("token", None)
                self._state.pop("last_verified_utc", None)
                self._last_check_offline = False
                self._save_locked()
            msg = _translate_server_error(err_code, str(data.get("message") or ""), data)
            return {"ok": False, "offline": False, "error": err_code or "revoked", "message": msg, "status": self.get_status()}

        # Erreur temporaire serveur (5xx / réveil) -> conserve la grâce hors ligne 72 h
        with self._lock:
            self._last_check_offline = True
        return {
            "ok": False,
            "offline": True,
            "error": err_code or f"http_{status_code}",
            "message": "Serveur temporairement indisponible. Mode hors ligne maintenu (72 h max).",
            "status": self.get_status(),
        }

    def deactivate(self) -> dict[str, Any]:
        """Désactive cet appareil sur le serveur et supprime le jeton local."""
        with self._lock:
            token = str(self._state.get("token") or "").strip()
        if not token:
            return {"ok": True, "status": self.get_status(), "message": "Aucune licence active sur cet appareil."}

        try:
            status_code, data = self._http_request(
                "POST",
                "/api/license/deactivate",
                json_body={"token": token, "device_id": self.device_id},
            )
        except Exception:
            return {
                "ok": False,
                "error": "network_error",
                "message": "Impossible de joindre le serveur pour désactiver cet appareil. Réessayez avec une connexion internet.",
            }

        err_code = str(data.get("error") or "").strip().lower()
        if (status_code == 200 and data.get("ok")) or status_code in (401, 403, 404) or err_code in _TERMINAL_CHECK_ERRORS:
            with self._lock:
                self._state.pop("token", None)
                self._state.pop("last_verified_utc", None)
                self._state.pop("masked_key", None)
                self._last_check_offline = False
                self._save_locked()
            return {"ok": True, "status": self.get_status(), "message": "Appareil désactivé. Cette place est maintenant libre."}

        msg = _translate_server_error(err_code, str(data.get("message") or ""), data)
        return {"ok": False, "error": err_code or f"http_{status_code}", "message": msg}

    def sync_trial_status(self, timeout: float = 10.0) -> dict[str, Any]:
        """Synchronise l'essai 7 jours avec l'horloge UTC serveur et lève une éventuelle suspension d'horloge."""
        del timeout  # utilise HTTP_TIMEOUT_SECONDS interne
        with self._lock:
            token = str(self._state.get("token") or "").strip()
            fp_hash = self.device_fingerprint_hash
        try:
            status_code, data = self._http_request(
                "POST",
                "/api/trial/status",
                json_body={
                    "device_fingerprint_hash": fp_hash,
                    "platform": self.platform_name,
                    "device_id": self.device_id,
                    "token": token,
                },
            )
        except Exception:
            return {
                "ok": False,
                "offline": True,
                "error": "network_error",
                "message": "Impossible de joindre le serveur pour vérifier l'essai.",
                "status": self.get_status(),
            }

        if status_code != 200 or not data.get("ok"):
            err_code = str(data.get("error") or f"http_{status_code}")
            return {
                "ok": False,
                "offline": False,
                "error": err_code,
                "message": str(data.get("message") or "Vérification de l'essai impossible."),
                "status": self.get_status(),
            }

        trial_token = str(data.get("trial_token") or "").strip()
        token_alg = str(data.get("token_alg") or "").strip().lower()
        if trial_token and token_alg == "ed25519":
            try:
                tok_payload = verify_ed25519_token(trial_token, public_key_b64=self._public_key_b64)
                tok_fp = str(tok_payload.get("device_fingerprint_hash") or "").strip().lower()
                if tok_fp and tok_fp != fp_hash:
                    return {
                        "ok": False,
                        "offline": False,
                        "error": "fingerprint_mismatch",
                        "message": "Jeton d'essai refusé (empreinte non concordante).",
                        "status": self.get_status(),
                    }
            except ValueError as exc:
                return {
                    "ok": False,
                    "offline": False,
                    "error": "invalid_trial_token",
                    "message": f"Jeton d'essai invalide : {exc}",
                    "status": self.get_status(),
                }

        server_now_iso = str(data.get("server_now_utc") or "").strip() or _to_iso_utc(self._now_fn())
        with self._lock:
            self._state["server_trial_status"] = str(data.get("status") or "").strip().lower()
            self._state["server_trial_expires_at"] = data.get("trial_expires_at")
            self._state["server_now_utc"] = server_now_iso
            self._state["trial_token"] = trial_token
            self._state["trial_offline_valid_until"] = data.get("offline_valid_until")
            self._state["last_seen_utc"] = server_now_iso
            self._state["max_seen_utc"] = server_now_iso
            self._state["last_seen_hmac"] = _compute_last_seen_hmac(
                self.device_id, self.device_fingerprint_hash, server_now_iso
            )
            self._state["trial_suspended"] = False
            self._state["clock_rollback_detected"] = False
            self._save_locked()
        return {"ok": True, "offline": False, "data": data, "status": self.get_status()}

    def build_whatsapp_purchase_url(self, offer: dict[str, Any]) -> str:
        """Construit un lien WhatsApp pré-rempli pour payer via Airtel Money / Moov Money."""
        status = self.get_status()
        raw_phone = str(status.get("support_whatsapp") or "")
        digits = normalize_whatsapp_digits(raw_phone)
        if not digits:
            return ""
        label = str(offer.get("label") or offer.get("plan") or "NetDrop Pro")
        price = int(offer.get("price") or 0)
        price_str = f"{price:,}".replace(",", " ")
        currency = str(offer.get("currency") or "FCFA")
        eur_str = format_eur_approx(price)
        max_dev = int(offer.get("max_devices") or 1)
        dur = offer.get("duration_days")
        dur_str = "À vie" if dur is None else f"{int(dur)} jours"
        msg = (
            f"Bonjour, je souhaite activer l'offre NetDrop Pro « {label} » "
            f"({price_str} {currency} / {eur_str} — {dur_str} — {max_dev} appareil{'s' if max_dev > 1 else ''}).\n"
            f"Gabon : Airtel Money / Moov Money • Hors Gabon : paiement international.\n"
            f"ID appareil : {self.device_id}"
        )
        return f"https://wa.me/{digits}?text={urllib.parse.quote(msg)}"

    def build_trial_reminder_whatsapp_url(self) -> str:
        """Lien WhatsApp pré-rempli pour les rappels J-2 / J-1 réutilisant dynamiquement les tarifs configurés."""
        status = self.get_status()
        digits = normalize_whatsapp_digits(str(status.get("support_whatsapp") or "")) or "24177764630"
        days = int(status.get("trial_days_left") or 0)
        short_id = self.device_id[:16]
        offers = status.get("offers") or DEFAULT_OFFERS
        summary_lines: list[str] = []
        for off in offers:
            if not isinstance(off, dict):
                continue
            label = str(off.get("label") or off.get("plan") or "").strip()
            price = int(off.get("price") or 0)
            currency = str(off.get("currency") or "FCFA")
            if not label or price <= 0:
                continue
            price_str = f"{price:,}".replace(",", " ")
            dur = off.get("duration_days")
            per = "an" if dur == 365 else ("à vie" if dur is None else "mois")
            summary_lines.append(f"- {label} : {price_str} {currency}/{per}" if per != "à vie" else f"- {label} : {price_str} {currency}")
        offers_block = "\n".join(summary_lines[:5])
        if days > 0:
            header = f"Bonjour NetDrop, mon essai gratuit se termine dans {days} jour{'s' if days > 1 else ''}."
        else:
            header = "Bonjour NetDrop, je souhaite activer une licence NetDrop Pro."
        msg = (
            f"{header}\n"
            f"ID appareil : {short_id}\n\n"
            f"Tarifs affichés :\n{offers_block}\n\n"
            "Je souhaite activer une offre (Airtel Money / Moov Money)."
        )
        return f"https://wa.me/{digits}?text={urllib.parse.quote(msg)}"
