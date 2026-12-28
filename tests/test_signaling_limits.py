"""Tests des limites d'appareils durcies et règles anti-partage de `netdrop-signaling`.

Couvre :
(a) `starter_monthly` : max_devices=1 (2e refusé 409), 2 calculs trafic/j puis 429, tuiles 403.
(b) `plus_monthly` : max_devices=2, quota partagé 30/j indexé par license_id, verrou exclusif 10 min
    renvoyant HTTP 409 `traffic_active_elsewhere` sur `/api/traffic/route` et `/api/traffic/tile/...`.
(c) `business_monthly` : max_devices=15 (16e refusé 409), `extra_devices=5` -> 20 OK / 21e refusé,
    trafic live désactivé (403).
(d) `device_swap` : max 2 désactivations/changements par 30 j (3e refusé 429), reset admin autorisé.
(e) Compatibilité rétroactive : ancienne licence stockée avec max_devices=5 et 4 appareils reste valide.
(f) `fleet_monthly` : max_devices=1, live_traffic_enabled=True, quota=50/j + config EUR/WhatsApp.
"""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import sys
from pathlib import Path
from typing import Any

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat

ROOT = Path(__file__).resolve().parent.parent
SIGNALING_DIR = ROOT / "netdrop-signaling"
sys.path.insert(0, str(SIGNALING_DIR))

from license_crypto import hash_license_code  # noqa: E402
from license_db import InMemoryLicenseStore  # noqa: E402
from license_service import LicenseService  # noqa: E402
from traffic_db import InMemoryTrafficStore  # noqa: E402
from traffic_service import TrafficService  # noqa: E402


class _FakeClock:
    def __init__(self, start_dt: dt.datetime) -> None:
        self.dt = start_dt

    def mono(self) -> float:
        return self.dt.timestamp()

    def utc(self) -> dt.datetime:
        return self.dt

    def advance(self, **kwargs: Any) -> None:
        self.dt = self.dt + dt.timedelta(**kwargs)


class _MockHttpResp:
    def __init__(self, status: int, json_body: Any = None, raw_body: bytes = b"") -> None:
        self.status = status
        self._json = json_body
        self._raw = raw_body

    async def __aenter__(self) -> "_MockHttpResp":
        return self

    async def __aexit__(self, *_args: Any) -> None:
        return None

    async def json(self) -> Any:
        return self._json

    async def text(self) -> str:
        return ""

    async def read(self) -> bytes:
        return self._raw


class _MockHttpSession:
    closed = False

    def get(self, url: str, params: Any = None) -> _MockHttpResp:
        if "tile" in url:
            return _MockHttpResp(200, raw_body=b"\x89PNG\r\n\x1a\n")
        return _MockHttpResp(
            200,
            json_body={
                "routes": [
                    {
                        "summary": {"lengthInMeters": 1200, "travelTimeInSeconds": 180, "trafficDelayInSeconds": 0},
                        "legs": [{"points": [{"latitude": 0.41, "longitude": 9.46}, {"latitude": 0.42, "longitude": 9.47}]}],
                        "sections": [],
                    }
                ]
            },
        )


def _gen_priv_b64() -> str:
    priv = Ed25519PrivateKey.generate()
    raw = priv.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
    return base64.b64encode(raw).decode("ascii")


async def _run_all() -> None:
    clock = _FakeClock(dt.datetime(2026, 12, 28, 10, 0, tzinfo=dt.timezone.utc))
    priv_b64 = _gen_priv_b64()
    admin_key = "test-admin-secret-xyz"
    lic_store = InMemoryLicenseStore()
    lic_svc = LicenseService(
        store=lic_store,
        private_key_b64=priv_b64,
        admin_api_key=admin_key,
        support_whatsapp="+241 77 00 00 00",
        rate_limit_per_min=500,
    )
    traf_store = InMemoryTrafficStore(now_fn=clock.utc)
    traf_svc = TrafficService(
        store=traf_store,
        license_service=lic_svc,
        tomtom_api_key="dummy-test-key",
        http_client=_MockHttpSession(),  # type: ignore[arg-type]
        require_pro_token=True,
        now_fn=clock.mono,
    )
    # Élargir les rate limiters de test pour tester le vrai quota journalier (30/j)
    traf_svc._route_limiter_pro.max_requests = 200
    traf_svc._tile_limiter_pro.max_requests = 200

    app = web.Application()
    app.router.add_get("/api/license/config", lic_svc.handle_config)
    app.router.add_post("/api/license/activate", lic_svc.handle_activate)
    app.router.add_post("/api/license/check", lic_svc.handle_check)
    app.router.add_post("/api/license/deactivate", lic_svc.handle_deactivate)
    app.router.add_post("/api/admin/licenses/create", lic_svc.handle_admin_create)
    app.router.add_post(r"/api/admin/licenses/{id:\d+}/reset-devices", lic_svc.handle_admin_reset_devices)
    app.router.add_post("/api/traffic/route", traf_svc.handle_route)
    app.router.add_get(r"/api/traffic/tile/{z:\d+}/{x:\d+}/{y:\d+}.png", traf_svc.handle_tile)

    admin_hdr = {"Authorization": f"Bearer {admin_key}"}
    route_body = {"origin": [0.4162, 9.4673], "destination": [0.45, 9.42]}

    async with TestClient(TestServer(app)) as client:
        # 0) Config publique : EUR/XAF + WhatsApp normalisé
        resp = await client.get("/api/license/config")
        assert resp.status == 200
        cfg = await resp.json()
        assert cfg["eur_xaf_rate"] == 655.957
        assert cfg["support_whatsapp"] == "24177000000"
        assert cfg["free_limits"]["max_devices"] == 1
        assert cfg["free_limits"]["live_traffic_enabled"] is False
        assert cfg["free_limits"]["daily_traffic_route_quota"] == 0
        offer_map = {o["plan"]: o for o in cfg["offers"]}
        assert offer_map["starter_monthly"]["max_devices"] == 1
        assert offer_map["plus_monthly"]["max_devices"] == 2
        assert offer_map["business_monthly"]["max_devices"] == 15
        assert offer_map["enterprise_annual"]["max_devices"] == 15
        assert offer_map["fleet_monthly"]["max_devices"] == 1
        print("[a] Config publique OK")

        # (a) starter_monthly : max 1 appareil, 2 calculs trafic découverte/j, tuiles 403
        r = await client.post("/api/admin/licenses/create", json={"plan": "starter_monthly"}, headers=admin_hdr)
        assert r.status == 201
        starter_code = (await r.json())["created"][0]["code"]
        a1 = await client.post("/api/license/activate", json={"code": starter_code, "device_id": "ST-1", "platform": "android"})
        assert a1.status == 200
        st_token = (await a1.json())["token"]
        a2 = await client.post("/api/license/activate", json={"code": starter_code, "device_id": "ST-2", "platform": "windows"})
        assert a2.status == 409 and (await a2.json())["error"] == "max_devices_reached"

        hdr_st = {"Authorization": f"Bearer {st_token}"}
        assert (await client.post("/api/traffic/route", json=route_body, headers=hdr_st)).status == 200
        assert (await client.post("/api/traffic/route", json=route_body, headers=hdr_st)).status == 200
        r3 = await client.post("/api/traffic/route", json=route_body, headers=hdr_st)
        assert r3.status == 429 and (await r3.json())["error"] == "daily_traffic_quota_exceeded"
        t_st = await client.get("/api/traffic/tile/10/538/510.png", headers=hdr_st)
        assert t_st.status == 403 and (await t_st.json())["error"] == "live_traffic_not_included"
        print("[b] starter_monthly (1 app., 2 découverte/j, tuiles 403) OK")

        # (b) plus_monthly : 2 appareils, verrou exclusif 10 min (409), quota 30/j PARTAGÉ par license_id
        r = await client.post("/api/admin/licenses/create", json={"plan": "plus_monthly"}, headers=admin_hdr)
        assert r.status == 201
        plus_code = (await r.json())["created"][0]["code"]
        p1 = await client.post("/api/license/activate", json={"code": plus_code, "device_id": "PL-1", "platform": "android"})
        p2 = await client.post("/api/license/activate", json={"code": plus_code, "device_id": "PL-2", "platform": "windows"})
        assert p1.status == 200 and p2.status == 200
        p3 = await client.post("/api/license/activate", json={"code": plus_code, "device_id": "PL-3", "platform": "android"})
        assert p3.status == 409
        tok_p1 = (await p1.json())["token"]
        tok_p2 = (await p2.json())["token"]

        # PL-1 fait 10 appels -> verrouille le trafic live
        for _ in range(10):
            rr = await client.post("/api/traffic/route", json=route_body, headers={"Authorization": f"Bearer {tok_p1}"})
            assert rr.status == 200
        # PL-2 essaie en simultané (route + tuile) -> 409 traffic_active_elsewhere
        blk_r = await client.post("/api/traffic/route", json=route_body, headers={"Authorization": f"Bearer {tok_p2}"})
        assert blk_r.status == 409 and (await blk_r.json())["error"] == "traffic_active_elsewhere"
        blk_t = await client.get("/api/traffic/tile/10/538/510.png", headers={"Authorization": f"Bearer {tok_p2}"})
        assert blk_t.status == 409 and (await blk_t.json())["error"] == "traffic_active_elsewhere"

        # Avancer de 11 minutes -> verrou expiré, PL-2 reprend MAIS partage le quota restant (20 appels -> 30 total!)
        clock.advance(minutes=11)
        for _ in range(20):
            rr = await client.post("/api/traffic/route", json=route_body, headers={"Authorization": f"Bearer {tok_p2}"})
            assert rr.status == 200
        over = await client.post("/api/traffic/route", json=route_body, headers={"Authorization": f"Bearer {tok_p2}"})
        assert over.status == 429 and (await over.json())["error"] == "daily_traffic_quota_exceeded"
        print("[c] plus_monthly (2 app., verrou 409 route+tuile, quota 30/j partagé) OK")

        # (c) business_monthly : 15 postes OK / 16e refusé + extra_devices=5 -> 20 OK / 21e refusé
        rb = await client.post("/api/admin/licenses/create", json={"plan": "business_monthly"}, headers=admin_hdr)
        biz_code = (await rb.json())["created"][0]["code"]
        biz_tok = ""
        for i in range(15):
            ar = await client.post("/api/license/activate", json={"code": biz_code, "device_id": f"BIZ-{i}", "platform": "windows"})
            assert ar.status == 200
            if i == 0:
                biz_tok = (await ar.json())["token"]
        assert (await client.post("/api/license/activate", json={"code": biz_code, "device_id": "BIZ-15", "platform": "windows"})).status == 409
        assert (await client.post("/api/traffic/route", json=route_body, headers={"Authorization": f"Bearer {biz_tok}"})).status == 403

        rbe = await client.post("/api/admin/licenses/create", json={"plan": "business_monthly", "extra_devices": 5}, headers=admin_hdr)
        bize_data = (await rbe.json())["created"][0]
        assert bize_data["license"]["max_devices"] == 20 and bize_data["license"]["extra_devices"] == 5
        for i in range(20):
            assert (await client.post("/api/license/activate", json={"code": bize_data["code"], "device_id": f"BIZE-{i}", "platform": "windows"})).status == 200
        assert (await client.post("/api/license/activate", json={"code": bize_data["code"], "device_id": "BIZE-20", "platform": "windows"})).status == 409
        print("[d] business_monthly (15/16e, extra_devices=5 -> 20/21e, trafic 403) OK")

        # (d) max 2 swaps d'appareil par 30 j + reset admin bypass
        rs = await client.post("/api/admin/licenses/create", json={"plan": "starter_monthly"}, headers=admin_hdr)
        sw_item = (await rs.json())["created"][0]
        sw_code = sw_item["code"]
        sw_id = sw_item["license"]["id"]
        # Swap 1
        sw1 = await client.post("/api/license/activate", json={"code": sw_code, "device_id": "SW-1", "platform": "android"})
        assert (await client.post("/api/license/deactivate", json={"token": (await sw1.json())["token"], "device_id": "SW-1"})).status == 200
        # Swap 2
        sw2 = await client.post("/api/license/activate", json={"code": sw_code, "device_id": "SW-2", "platform": "android"})
        assert (await client.post("/api/license/deactivate", json={"token": (await sw2.json())["token"], "device_id": "SW-2"})).status == 200
        # Swap 3 -> refusé 429
        sw3 = await client.post("/api/license/activate", json={"code": sw_code, "device_id": "SW-3", "platform": "android"})
        d3 = await client.post("/api/license/deactivate", json={"token": (await sw3.json())["token"], "device_id": "SW-3"})
        d3j = await d3.json()
        assert d3.status == 429 and d3j["error"] == "device_swap_limit_reached" and "WhatsApp" in d3j["message"]
        # Reset admin contourne la limite
        assert (await client.post(f"/api/admin/licenses/{sw_id}/reset-devices", headers=admin_hdr)).status == 200
        assert (await client.post("/api/license/activate", json={"code": sw_code, "device_id": "SW-4", "platform": "android"})).status == 200
        print("[e] Limite 2 swaps/30j + reset admin OK")

        # (e) Compatibilité rétroactive : ancienne licence plus_monthly avec max_devices=5 et 4 appareils
        legacy_code = "ND-PRO-AAAA-BBBB-CCCC"
        await lic_store.create_licenses([{
            "code_hash": hash_license_code(legacy_code),
            "code_last4": "CCCC",
            "customer_label": "Ancien Client",
            "plan": "plus_monthly",
            "duration_days": 30,
            "max_devices": 5,
            "extra_devices": 0,
        }])
        leg_tokens = []
        for i in range(4):
            lr = await client.post("/api/license/activate", json={"code": legacy_code, "device_id": f"LEG-{i}", "platform": "windows"})
            assert lr.status == 200
            leg_tokens.append((await lr.json())["token"])
        chk = await client.post("/api/license/check", json={"token": leg_tokens[3], "device_id": "LEG-3"})
        assert chk.status == 200 and (await chk.json())["payload"]["max_devices"] == 5

        # (f) fleet_monthly : 1 appareil, live traffic True, quota 50/j
        rf = await client.post("/api/admin/licenses/create", json={"plan": "fleet_monthly"}, headers=admin_hdr)
        fl_data = (await rf.json())["created"][0]
        assert fl_data["license"]["max_devices"] == 1 and fl_data["license"]["daily_traffic_route_quota"] == 50
        fa = await client.post("/api/license/activate", json={"code": fl_data["code"], "device_id": "FL-1", "platform": "android"})
        assert fa.status == 200 and (await fa.json())["payload"]["live_traffic_enabled"] is True
        print("[f] Rétrocompatibilité (max_devices=5 figé) + fleet_monthly (1 app., 50/j) OK")

    print("\nALL NETDROP-SIGNALING LIMIT & ANTI-SHARING TESTS PASSED!")


if __name__ == "__main__":
    asyncio.run(_run_all())
