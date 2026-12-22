"""指定档优先、动态阶梯回退、缓存升级与真实测活链接回归（不请求上游）。"""
import json
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

_TMP = tempfile.TemporaryDirectory(prefix="tvk-parse-")
os.environ["TVK_DB"] = os.path.join(_TMP.name, "test.db")
os.environ["TVK_KEEPALIVE"] = "0"
os.environ["TVK_QIMEI_LOCAL"] = "1"
os.environ.pop("TVK_REDIS_URL", None)

from fastapi.testclient import TestClient
from server import access, accounts, cache, config, gateway, pipeline, quality, quality_ladder, vinfo_phone
from server.main import app
from server.routers import gateway as gateway_api, parse, qrlogin
from test_support import has_live_account, requires_live

ACCOUNT = {"id": 36, "guid": "a" * 32, "qimei": "b" * 36,
           "vuserid": "12345", "vusession": "session", "access_token": "session"}
IDENTITY = {"guid": ACCOUNT["guid"], "qimei36": ACCOUNT["qimei"]}


def response(requested, actual=None, *, strings=False):
    actual = actual or requested
    brs = {"sd": 36, "hd": 79, "shd": 127, "fhd": 197}
    ladder = [{"defn": d, "br": br, "cname": d, "lmt": int(d == "fhd"),
               "sb": str(int(d in ("sd", "hd", actual))) if strings else int(d in ("sd", "hd", actual))}
              for d, br in brs.items()]
    item = {"fn": actual + ".mp4", "fvkey": "key-" + actual,
            "playurl": "https://cdn.example/" + actual + ".mp4?vkey=key",
            "td": 2687, "ct": 21600, "br": brs[actual]}
    return {"s": "o", "em": 0, "items": [item], "defn_list": ladder,
            "raw": {"vl": {"vi": [{"ti": "回归视频", "td": 2687}]}}}


VARIANTS = [
    {"defn": d, "cname": label, "br": br, "lmt": int(br >= 180), "sb": 0}
    for d, label, br in [
        ("sd", "流畅 270P", 36), ("hd", "标清 480P", 79),
        ("shd", "高清 720P", 127), ("shd_hq", "高码率 720P", 140),
        ("fhd_low", "超清 1080P", 180), ("fhd", "高清 1080P", 197),
        ("fhd_hq", "蓝光 1080P", 250), ("uhd", "超清 4K", 320),
        ("uhd_hdr", "臻彩 4K", 400),
    ]
]


def variant_response(requested, actual=None, *, failed=False):
    tiers = [dict(t) for t in reversed(VARIANTS)]  # 输入故意不按升序排列
    if failed:
        return {"s": "f", "em": 20, "msg": "档位不可用", "defn_list": tiers}
    actual = actual or requested
    tier = next(t for t in tiers if t["defn"] == actual)
    item = {"defn": actual, "br": tier["br"], "cname": tier["cname"],
            "fn": actual + ".mp4", "playurl": "https://cdn.example/" + actual + ".mp4",
            "fvkey": "key", "td": 2687, "ct": 21600}
    return {"s": "o", "em": 0, "items": [item], "defn_list": tiers}


@requires_live
class ParseQuality(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        gateway._META_CACHE.clear()
        self.patches = [
            patch.object(accounts, "select", return_value=ACCOUNT),
            patch.object(accounts, "ensure_token", return_value=(ACCOUNT, "ok")),
            patch.object(pipeline, "pick_identity", return_value=IDENTITY),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    async def run_parse(self, requested="shd", fetch=None):
        async def normal(vid, defn, **kwargs):
            return response(defn)
        mock = AsyncMock(side_effect=fetch or normal)
        with patch.object(vinfo_phone, "getvinfo_phone", mock):
            result = await parse._live_parse("i0032qxbi2v", "", requested)
        return result, mock

    async def test_supported_requested_quality_stops_without_fetching_other_tiers(self):
        result, mock = await self.run_parse()
        tiers = {p["defn"]: p for p in result["playurls"]}
        self.assertTrue(tiers["shd"]["available"])
        self.assertEqual([c.args[1] for c in mock.call_args_list], ["shd"])
        self.assertEqual(result["served_defn"], "shd")
        self.assertFalse(result["quality_fallback"])

    async def test_fhd_success_does_not_fetch_lower_tiers(self):
        result, mock = await self.run_parse("fhd")
        self.assertTrue(all(p["available"] for p in result["playurls"]))
        self.assertEqual(result["served_defn"], "fhd")
        self.assertEqual([c.args[1] for c in mock.call_args_list], ["fhd"])

    async def test_downgraded_url_is_not_labelled_fhd(self):
        async def fetch(vid, defn, **kwargs):
            return response(defn, "shd" if defn == "fhd" else defn)
        result, _ = await self.run_parse("fhd", fetch)
        tier = next(p for p in result["playurls"] if p["defn"] == "fhd")
        self.assertFalse(tier["available"])
        self.assertEqual(tier["url"], "")
        self.assertEqual(tier["reason_code"], "downgraded")
        self.assertEqual(result["served_defn"], "shd")

    async def test_each_tier_uses_pool_cookie_and_identity(self):
        _, mock = await self.run_parse()
        for call in mock.call_args_list:
            self.assertEqual(call.kwargs["account"]["vusession"], "session")
            self.assertEqual(call.kwargs["account"]["vuserid"], "12345")
            self.assertEqual(call.kwargs["guid"], ACCOUNT["guid"])
            self.assertEqual(call.kwargs["platform"], config.PLATFORM_PHONE)
            self.assertEqual(call.kwargs["sdtfrom"], config.SDTFROM_PHONE)

    async def test_transient_tier_failure_returns_partial_without_caching(self):
        async def fetch(vid, defn, **kwargs):
            if defn == "fhd":
                raise TimeoutError()
            return response(defn)
        with (patch.object(cache, "get", return_value=None),
              patch.object(cache, "put") as put, patch.object(vinfo_phone, "getvinfo_phone", side_effect=fetch)):
            result = await parse.finish_parse("i0032qxbi2v", defn="fhd")
        self.assertEqual(result["code"], 0)
        self.assertTrue(result["partial"])
        self.assertEqual(next(p for p in result["playurls"] if p["defn"] == "fhd")["reason_code"], "upstream_error")
        put.assert_not_called()

    async def test_dynamic_nine_tier_ladder_does_not_skip_same_resolution_variants(self):
        async def fetch(vid, defn, **kwargs):
            return variant_response(defn, failed=defn != "fhd_low")
        result, mock = await self.run_parse("uhd_hdr", fetch)
        self.assertEqual([c.args[1] for c in mock.call_args_list if c.kwargs.get("platform") == config.PLATFORM_PHONE],
                         ["uhd_hdr", "uhd", "fhd_hq", "fhd", "fhd_low"])
        self.assertEqual(result["served_defn"], "fhd_low")
        self.assertEqual(len(result["defn_list"]), 9)
        self.assertTrue(result["quality_fallback"])

    async def test_dynamic_1080p_request_never_fetches_4k(self):
        async def fetch(vid, defn, **kwargs):
            return variant_response(defn, failed=defn != "shd_hq")
        result, mock = await self.run_parse("fhd_hq", fetch)
        self.assertEqual([c.args[1] for c in mock.call_args_list],
                         ["fhd_hq", "fhd", "fhd_low", "shd_hq"])
        self.assertEqual(result["served_defn"], "shd_hq")

    async def test_supported_4k_stops_without_other_platform_or_quality_requests(self):
        async def fetch(vid, defn, **kwargs):
            return variant_response(defn)
        result, mock = await self.run_parse("uhd", fetch)
        self.assertEqual([c.args[1] for c in mock.call_args_list], ["uhd"])
        self.assertEqual(result["served_defn"], "uhd")

    async def test_silent_downgrade_still_tries_intermediate_variants(self):
        async def fetch(vid, defn, **kwargs):
            return variant_response(defn, "shd" if defn in ("fhd_hq", "fhd") else defn)
        result, mock = await self.run_parse("fhd_hq", fetch)
        self.assertEqual([c.args[1] for c in mock.call_args_list], ["fhd_hq", "fhd", "fhd_low"])
        self.assertEqual(result["served_defn"], "fhd_low")
        self.assertFalse(result["partial"])

    async def test_failed_response_without_tiers_discovers_metadata_before_falling_back(self):
        async def fetch(vid, defn, **kwargs):
            if defn == "fhd_hq":
                return {"s": "f", "em": 20}
            return variant_response(defn)
        result, mock = await self.run_parse("fhd_hq", fetch)
        self.assertEqual([c.args[1] for c in mock.call_args_list], ["fhd_hq", "sd", "fhd"])
        self.assertEqual(result["attempted_defns"], ["fhd_hq", "fhd"])

    async def test_empty_url_falls_back(self):
        async def fetch(vid, defn, **kwargs):
            res = response(defn)
            if defn == "fhd":
                res["items"][0]["playurl"] = ""
            return res
        result, mock = await self.run_parse("fhd", fetch)
        self.assertEqual([c.args[1] for c in mock.call_args_list], ["fhd", "shd"])
        self.assertEqual(result["served_defn"], "shd")

    async def test_silent_downgrade_is_cached_only_under_served_tier(self):
        async def fetch(vid, defn, **kwargs):
            return response(defn, "shd" if defn == "fhd" else defn)
        with (patch.object(cache, "get", return_value=None),
              patch.object(cache, "put") as put, patch.object(vinfo_phone, "getvinfo_phone", side_effect=fetch)):
            result = await parse.finish_parse("i0032qxbi2v", defn="1080p")
        self.assertEqual(result["requested_defn"], "1080p")
        self.assertEqual(result["served_defn"], "shd")
        self.assertEqual(put.call_args.kwargs["defn"], "shd")

    async def test_no_account_is_an_error_without_mock_fallback(self):
        with (patch.object(cache, "get", return_value=None),
              patch.object(accounts, "select", return_value=None), patch("server.routers.official.call_vinfo") as mock):
            result = await parse.finish_parse("i0032qxbi2v")
        self.assertEqual(result["code"], 5003)
        self.assertEqual(result["playurls"], [])
        mock.assert_not_called()

    async def test_initial_upstream_failure_is_an_error(self):
        with (patch.object(cache, "get", return_value=None),
              patch.object(vinfo_phone, "getvinfo_phone", AsyncMock(return_value={"s": "f", "em": 61, "exem": 1}))):
            result = await parse.finish_parse("i0032qxbi2v")
        self.assertEqual(result["code"], 5003)
        self.assertIn("em=61", result["msg"])

    async def test_string_flags_are_supported(self):
        async def fetch(vid, defn, **kwargs):
            return response(defn, strings=True)
        result, _ = await self.run_parse("fhd", fetch)
        self.assertEqual(result["served_defn"], "fhd")
        self.assertTrue(all(p["available"] for p in result["playurls"]))

    def test_old_incorrect_quality_cache_is_rejected(self):
        old = {"upstream": "phone/getvinfo", "playurls": [{"defn": "fhd", "available": False, "url": ""}]}
        if True:
            self.assertFalse(parse._is_live_result(old))
            current = {**old, "quality_probe_version": parse.LIVE_PARSE_VERSION,
                       "playurls": [{"defn": "fhd", "available": True, "url": "https://cdn.example/x"}]}
            self.assertTrue(parse._is_live_result(current))
            self.assertFalse(parse._is_live_result({**current, "partial": True}))


class DynamicQualityLadder(unittest.TestCase):
    def test_nine_variants_are_preserved_and_ordered_by_actual_metadata(self):
        normalized = quality_ladder.normalize_declared(reversed(VARIANTS))
        self.assertEqual([t["defn"] for t in normalized], [t["defn"] for t in VARIANTS])
        self.assertEqual(quality.fallback_defns("fhd_hq", list(reversed(VARIANTS))),
                         ("fhd_hq", "fhd", "fhd_low", "shd_hq", "shd", "hd", "sd"))

    def test_upstream_dimensions_and_frame_rate_survive_normalization(self):
        raw = {"fl": {"fi": [
            {"name": "custom_60", "height": 1080, "fps": 60, "br": 200},
            {"name": "custom_30", "height": 1080, "fps": 30, "br": 200},
        ]}}
        tiers = quality_ladder.normalize_declared(vinfo_phone._defn_list(raw))
        self.assertEqual([t["defn"] for t in tiers], ["custom_30", "custom_60"])
        self.assertEqual(quality.fallback_defns("custom_60", tiers), ("custom_60", "custom_30"))

    def test_stream_bitrate_takes_precedence_over_inconsistent_sb(self):
        tiers = [{**t, "sb": 1} for t in VARIANTS]
        served = gateway._served_defn({"defn_list": tiers}, {"defn": "fhd_hq", "br": "180"})
        self.assertEqual(served, "fhd_low")

    def test_numeric_variant_identifiers_are_kept_distinct(self):
        tiers = [{"defn": "4k_hdr", "cname": "4K HDR", "br": 400},
                 {"defn": "1080p_high", "cname": "蓝光 1080P", "br": 250},
                 {"defn": "1080p_low", "cname": "超清 1080P", "br": 180}]
        self.assertEqual(quality.fallback_defns("4k_hdr", tiers),
                         ("4k_hdr", "1080p_high", "1080p_low"))
        self.assertEqual(len(quality_ladder.normalize_declared(tiers)), 3)

    def test_actual_hdr_and_msd_identifiers_are_not_folded_into_other_tiers(self):
        self.assertEqual(quality.resolve("hdr", allow_dynamic=True)["defn"], "hdr")
        self.assertEqual(quality.resolve("msd", allow_dynamic=True)["defn"], "msd")
        self.assertEqual(quality.resolve("msd")["defn"], "sd")


@requires_live
class GatewayQuality(unittest.IsolatedAsyncioTestCase):
    async def test_gateway_uses_dynamic_variants_and_stops_on_success(self):
        async def once(vid, defn, *args, **kwargs):
            if defn != "fhd_low":
                return {"code": 5003, "data": None, "trace": {"defn_list": VARIANTS}}
            return {"code": 0, "data": {"served_defn": defn, "playurl": "https://cdn.example/x",
                                         "defn_list": VARIANTS}, "trace": {}}
        with patch.object(gateway, "_call_vinfo_once", AsyncMock(side_effect=once)) as mock:
            result = await gateway.call_vinfo("i0032qxbi2v", "uhd_hdr")
        self.assertEqual([c.args[1] for c in mock.call_args_list],
                         ["uhd_hdr", "uhd", "fhd_hq", "fhd", "fhd_low"])
        self.assertEqual(result["data"]["served_defn"], "fhd_low")
        self.assertTrue(result["quality_fallback"])

    async def test_gateway_silent_downgrade_does_not_skip_intermediate_tiers(self):
        async def once(vid, defn, *args, **kwargs):
            served = "shd" if defn in ("fhd_hq", "fhd") else defn
            return {"code": 0, "data": {"served_defn": served, "playurl": "https://cdn.example/x",
                                         "defn_list": VARIANTS}, "trace": {}}
        with patch.object(gateway, "_call_vinfo_once", AsyncMock(side_effect=once)) as mock:
            result = await gateway.call_vinfo("i0032qxbi2v", "fhd_hq")
        self.assertEqual([c.args[1] for c in mock.call_args_list], ["fhd_hq", "fhd", "fhd_low"])
        self.assertEqual(result["data"]["served_defn"], "fhd_low")

    async def test_gateway_empty_success_is_not_playable_and_all_tiers_are_tried(self):
        with patch.object(gateway, "_call_vinfo_once", AsyncMock(return_value={"code": 0, "data": None})) as mock:
            result = await gateway.call_vinfo("i0032qxbi2v", "fhd")
        self.assertEqual([c.args[1] for c in mock.call_args_list], ["fhd", "shd", "hd", "sd"])
        self.assertEqual(result["code"], 5003)

    async def test_gateway_reuses_account_on_lower_tier_and_preserves_real_variant_in_urls(self):
        calls = []
        async def live(account, vid, defn):
            calls.append(defn)
            res = variant_response(defn, "shd" if defn == "fhd_hq" else defn)
            raw = {"s": "o", "em": 0, "vl": {"vi": res["items"]},
                   "fl": {"fi": [{**t, "name": t["defn"]} for t in VARIANTS]}}
            for item in raw["vl"]["vi"]:
                item["url"] = item["playurl"]
            return 200, json.dumps(raw), 5
        with (patch.object(gateway, "server_ts", AsyncMock(return_value=0)),
              patch.object(gateway, "_live_meta", AsyncMock(return_value={"vip_only": True, "defn_list": VARIANTS})),
              patch.object(gateway, "_live_getinfo", side_effect=live),
              patch.object(gateway, "_upstream_params", return_value={}),
              patch.object(accounts, "select", side_effect=lambda **kw: None if ACCOUNT["id"] in kw.get("exclude", ()) else ACCOUNT),
              patch.object(accounts, "ensure_token", return_value=(ACCOUNT, "ok")),
              patch.object(accounts, "mark_success"), patch.object(accounts, "mark_fail"),
              patch.object(pipeline, "pick_identity", return_value=IDENTITY),
              patch.object(cache, "get", return_value=None), patch.object(cache, "put"),
              patch.object(gateway, "_log")):
            result = await gateway.call_vinfo("i0032qxbi2v", "fhd_hq")
        self.assertEqual(calls, ["fhd_hq", "fhd"])
        self.assertEqual(result["data"]["served_defn"], "fhd")
        self.assertEqual(len(result["data"]["defn_list"]), 9)
        self.assertEqual(result["data"]["urls"][0]["defn"], "fhd")


@requires_live
class QualityRoutes(unittest.TestCase):
    def test_link_clipboard_and_batch_use_actual_variant_ladder(self):
        async def fetch(vid, defn, **kwargs):
            return variant_response(defn, failed=defn != "fhd_low")
        client = TestClient(app)
        for path, body in [
            ("link", {"vid": "i0032qxbi2v"}),
            ("clipboard", {"clipboard_str": "https://v.qq.com/x/page/i0032qxbi2v.html"}),
            ("batch", {"items": ["i0032qxbi2v"]}),
        ]:
            with (self.subTest(path=path), patch.object(access, "guard", return_value=(None, None)),
                  patch.object(cache, "get", return_value=None),
                  patch.object(cache, "put"), patch.object(accounts, "select", return_value=ACCOUNT),
                  patch.object(accounts, "ensure_token", return_value=(ACCOUNT, "ok")),
                  patch.object(pipeline, "pick_identity", return_value=IDENTITY),
                  patch.object(vinfo_phone, "getvinfo_phone", AsyncMock(side_effect=fetch)) as mock):
                res = client.post("/api/v1/parse/" + path,
                                  json={**body, "defn": "fhd_hq"}).json()
                item = res["items"][0] if path == "batch" else res
                self.assertEqual(item["code"], 0, item)
                self.assertEqual(item["requested_defn"], "fhd_hq")
                self.assertEqual(item["served_defn"], "fhd_low")
                self.assertEqual(len(item["defn_list"]), 9)
                self.assertEqual([c.args[1] for c in mock.call_args_list], ["fhd_hq", "fhd", "fhd_low"])

    def test_gateway_parse_accepts_actual_variant_parameter(self):
        response = {"code": 0, "data": {"served_defn": "fhd_low", "playurl": "https://cdn.example/x"}, "trace": {}}
        with (patch.object(access, "guard", return_value=(None, None)),
              patch.object(gateway_api, "_principal", return_value={"kind": "api_key", "key": {"id": 1}}),
              patch.object(gateway, "call_vinfo", AsyncMock(return_value=response)) as mock):
            result = TestClient(app).post("/api/v1/gateway/parse", json={
                "share_text": "https://v.qq.com/x/page/i0032qxbi2v.html", "defn": "fhd_hq"}).json()
        self.assertEqual(result["code"], 0, result)
        self.assertEqual(mock.call_args.kwargs["defn"], "fhd_hq")
        self.assertEqual(result["requested_defn"], "fhd_hq")


@requires_live
class AccountTestTarget(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.mock = AsyncMock(return_value={"code": 0, "data": {"served_defn": "hd", "playurl": "https://cdn.example/x"}})
        for p in [patch.object(qrlogin, "require_admin", AsyncMock(return_value=None)),
                  patch.object(accounts, "get", return_value=ACCOUNT),
                  patch.object(accounts, "ensure_token", return_value=(ACCOUNT, "ok")),
                  patch.object(gateway, "call_with_account", self.mock)]:
            p.start()
            self.addCleanup(p.stop)

    def test_empty_body_uses_verified_free_video(self):
        result = self.client.post("/admin/api/accounts/36/test", json={}).json()
        self.assertEqual(result["code"], 0)
        self.assertEqual(self.mock.call_args.args[1], config.FREE_SAMPLE_VID)
        self.assertTrue(parse.VID_RE.fullmatch(result["test_target"]["vid"]))

    def test_share_url_is_extracted_and_quality_alias_normalized(self):
        result = self.client.post("/admin/api/accounts/36/test", json={
            "url": "https://v.qq.com/x/page/i0032qxbi2v.html", "defn": "1080p"}).json()
        self.assertEqual(result["code"], 0)
        self.assertEqual(self.mock.call_args.args[1:], ("i0032qxbi2v", "fhd"))

    def test_cid_is_rejected_before_calling_account(self):
        result = self.client.post("/admin/api/accounts/36/test", json={"vid": "mzc00200x9k2q7f"})
        self.assertEqual(result.status_code, 400)
        self.mock.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
