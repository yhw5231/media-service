"""缓存档位隔离与 force=false 的 1080P 网关回归，使用临时数据库和模拟上游。"""
import asyncio
import json
import os
import tempfile
import unittest
from contextlib import contextmanager
from unittest.mock import AsyncMock, patch

_TMP = tempfile.TemporaryDirectory(prefix="tvk-cache-quality-")
os.environ["TVK_DB"] = os.path.join(_TMP.name, "test.db")
os.environ["TVK_KEEPALIVE"] = "0"
os.environ["TVK_QIMEI_LOCAL"] = "1"
os.environ.pop("TVK_REDIS_URL", None)

import fakeredis
from fastapi.testclient import TestClient
from server import access, accounts, cache, db, gateway, pipeline, redis_cache
from server.main import app
from server.routers import gateway as gateway_api
from test_support import has_live_account, requires_live

VID = "n4103er4ig4"
FHD = {"defn": "fhd", "served_defn": "fhd",
       "playurl": "https://cdn.example/fhd.mp4?vkey=fhd"}
DOWNGRADED = {"defn": "fhd", "served_defn": "shd",
              "playurl": "https://cdn.example/shd.mp4?vkey=shd"}
ACCOUNT = {"id": 36, "guid": "a" * 32, "qimei": "b" * 36,
           "is_vip": 1, "vip_type": 1, "vuserid": "12345", "vusession": "session"}
TIERS = [{"name": d, "br": br, "sb": int(d == "fhd")}
         for d, br in [("sd", 36), ("hd", 79), ("shd", 127), ("fhd", 197)]]


@requires_live
class CacheQuality(unittest.TestCase):
    def setUp(self):
        db.execute("DELETE FROM parse_cache")

    @contextmanager
    def backend(self, name):
        fake = fakeredis.FakeRedis(decode_responses=True)
        with (patch.object(redis_cache, "configured_url", return_value="redis://test" if name == "redis" else ""),
              patch.object(redis_cache, "client", return_value=fake)):
            yield fake

    def seed_legacy(self, backend, scope, data, defn="fhd"):
        if backend == "redis":
            redis_cache.put(scope, VID, data, 300, defn=defn)
        else:
            now = db.now()
            db.execute(
                "INSERT OR REPLACE INTO parse_cache(scope,vid,defn,result_json,created_at,expires_at)"
                " VALUES(?,?,?,?,?,?)",
                (scope, VID, defn, json.dumps(data), now, now + 300),
            )

    def test_downgrade_cannot_be_written_under_requested_quality(self):
        for backend in ("sqlite", "redis"):
            with self.backend(backend):
                for scope in cache.SCOPES:
                    with self.subTest(backend=backend, scope=scope):
                        self.assertFalse(cache.put(scope, VID, DOWNGRADED, defn="fhd"))
                        self.assertIsNone(cache.get(scope, VID, "fhd"))
                        self.assertTrue(cache.put(scope, VID, DOWNGRADED, defn="shd"))
                        self.assertEqual(cache.get(scope, VID, "shd")["data"]["served_defn"], "shd")

    def test_legacy_wrong_quality_is_evicted_without_deleting_other_tiers(self):
        for backend in ("sqlite", "redis"):
            with self.backend(backend) as fake:
                for scope in cache.SCOPES:
                    with self.subTest(backend=backend, scope=scope):
                        self.seed_legacy(backend, scope, DOWNGRADED)
                        cache.put(scope, VID, DOWNGRADED, defn="shd")
                        self.assertIsNone(cache.get(scope, VID, "fhd"))
                        self.assertIsNotNone(cache.get(scope, VID, "shd"))
                        if backend == "redis":
                            self.assertFalse(fake.exists(redis_cache._key(scope, VID, "fhd")))
                        else:
                            self.assertIsNone(db.row(
                                "SELECT id FROM parse_cache WHERE scope=? AND vid=? AND defn='fhd'",
                                (scope, VID)))

    def test_matching_fhd_remains_cached(self):
        for backend in ("sqlite", "redis"):
            with self.backend(backend):
                for scope in cache.SCOPES:
                    with self.subTest(backend=backend, scope=scope):
                        self.assertTrue(cache.put(scope, VID, FHD, defn="fhd"))
                        hit = cache.get(scope, VID, "fhd")
                        self.assertEqual(hit["data"], FHD)
                        self.assertEqual(hit["meta"]["hit_count"], 1)

    def test_legacy_defn_and_dynamic_variants_must_match_cache_key(self):
        for backend in ("sqlite", "redis"):
            with self.backend(backend):
                for actual in ("shd", "fhd_low"):
                    with self.subTest(backend=backend, actual=actual):
                        data = {"defn": actual, "playurl": "https://cdn.example/video"}
                        self.seed_legacy(backend, "gateway", data)
                        self.assertIsNone(cache.get("gateway", VID, "fhd"))

    def test_force_false_fhd_uses_pool_then_reuses_real_fhd_cache(self):
        raw = {"s": "o", "em": 0, "fl": {"fi": TIERS}, "vl": {"vi": [{
            "vid": VID, "defn": "fhd", "br": 197, "fn": "fhd.mp4",
            "fvkey": "key", "url": "https://cdn.example/", "td": 1000, "ct": 21600}]}}
        for backend in ("sqlite", "redis"):
            with (self.subTest(backend=backend), self.backend(backend),
                  patch.object(access, "guard", return_value=(None, None)),
                  patch.object(gateway_api, "_principal", return_value={"kind": "api_key", "key": {"id": 1}}),
                  patch.object(gateway, "GATEWAY_MODE", "vip_only"),
                  patch.dict(os.environ, {"TVK_UPSTREAM": "phone"}),
                  patch.object(gateway.catalog, "get_catalog_item", return_value={"vip_only": 0}),
                  patch.object(gateway, "server_ts", AsyncMock(return_value=0)),
                  patch.object(gateway, "_live_meta", AsyncMock(return_value={"vip_only": False})),
                  patch.object(gateway, "_live_getinfo", AsyncMock(return_value=(200, json.dumps(raw), 5))) as live,
                  patch.object(gateway, "_resolve_free", AsyncMock()) as free,
                  patch.object(gateway, "_upstream_params", return_value={}),
                  patch.object(accounts, "select", return_value=ACCOUNT) as select,
                  patch.object(accounts, "ensure_token", return_value=(ACCOUNT, "ok")),
                  patch.object(accounts, "mark_success"), patch.object(accounts, "mark_fail"),
                  patch.object(pipeline, "pick_identity", return_value={"guid": ACCOUNT["guid"]}),
                  patch.object(gateway, "_log")):
                db.execute("DELETE FROM parse_cache")
                self.seed_legacy(backend, "free", DOWNGRADED)
                self.seed_legacy(backend, "gateway", DOWNGRADED)
                body = {"vid": VID, "defn": "fhd", "force": False, "client_type": "tv"}
                client = TestClient(app)
                for cached in (False, True):
                    result = client.post("/api/v1/gateway/vinfo", json=body).json()
                    self.assertEqual(result["code"], 0, result)
                    self.assertEqual(result["route"]["route"], "proxy")
                    self.assertEqual(result["data"]["served_defn"], "fhd")
                    self.assertEqual(result["cached"], cached)
                    self.assertFalse(result["quality_fallback"])
                live.assert_awaited_once()
                free.assert_not_awaited()
                selection = next(c for c in select.call_args_list if c.kwargs.get("need_level"))
                self.assertTrue(selection.kwargs["proxy_only"])

    def test_free_stream_keeps_vkey_for_tv_and_cached_phone_responses(self):
        for backend in ("sqlite", "redis"):
            resolved = {"s": "o", "defn": "shd", "br": 127, "fn": "shd.mp4",
                        "playurl": "https://cdn.example/shd.mp4?vkey=free-key"}
            with (self.subTest(backend=backend), self.backend(backend),
                  patch.object(gateway, "GATEWAY_MODE", "vip_only"),
                  patch.object(gateway.catalog, "get_catalog_item", return_value={"vip_only": 0}),
                  patch.object(gateway, "_resolve_free", AsyncMock(return_value=resolved)) as free,
                  patch.object(accounts, "select", side_effect=AssertionError("免费档不应借用账号池"))):
                db.execute("DELETE FROM parse_cache")
                first = asyncio.run(gateway.call_vinfo(VID, "shd", client_type="tv"))
                self.assertEqual(first["route"]["route"], "direct")
                self.assertEqual(first["data"]["vkey"], "free-key")
                second = asyncio.run(gateway.call_vinfo(VID, "shd", client_type="android"))
                self.assertTrue(second["cached"])
                self.assertEqual(second["data"]["vl"]["vi"][0]["fvkey"], "free-key")
                free.assert_awaited_once()


if __name__ == "__main__":
    unittest.main(verbosity=2)
