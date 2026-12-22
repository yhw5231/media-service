"""4K 档位：请求参数补报、降级说明、网关缓存与官方 fl.fi 的回归测试。

全部离线：上游 getvinfo 用假响应，不请求腾讯。
"""
from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

_TMP = tempfile.TemporaryDirectory(prefix="tvk-4k-")
os.environ["TVK_DB"] = os.path.join(_TMP.name, "test.db")
os.environ["TVK_KEEPALIVE"] = "0"
os.environ["TVK_QIMEI_LOCAL"] = "1"
os.environ.pop("TVK_REDIS_URL", None)

from server import gateway, quality, quality_ladder, vinfo_phone  # noqa: E402
from server.main import app  # noqa: E402,F401  （初始化数据库/设置表）
from server.routers import official  # noqa: E402

SEVEN = [
    ("sd", "流畅;(270P)", 36),
    ("hd", "标清;(480P)", 54),
    ("shd", "准高清;(720P)", 89),
    ("fhd", "高清SDR;(1080P)", 182),
    ("hdr10", "HDR臻彩视界;(1080P HDR)", 210),
    ("uhd", "超清SDR 4K;(4K)", 320),
    ("suhd", "臻彩MAX 4K;(4K HDR)", 400),
]


def ladder(seven=False):
    rows = SEVEN if seven else SEVEN[:3]
    return [{"defn": d, "name": d, "br": br, "cname": cname,
             "lmt": int(d in ("fhd", "hdr10", "uhd", "suhd")), "sb": 1,
             "resolution": cname.split(";")[-1].strip("()")}
            for d, cname, br in rows]


def upstream(defn, actual=None, seven=False):
    actual = actual or defn
    tiers = ladder(seven=seven)
    br = next((t["br"] for t in tiers if t["defn"] == actual), None)
    return {
        "s": "o", "em": 0,
        "items": [{"defn": actual, "br": br, "fn": actual + ".mp4",
                   "fvkey": "key-" + actual,
                   "playurl": f"https://cdn.example/{actual}.mp4?vkey=key-{actual}"}],
        "defn_list": tiers,
        "raw": {"vl": {"vi": [{"ti": "测试视频", "td": 2687}]}},
    }


class FakeResponse:
    def __init__(self, text: str, status_code: int = 200):
        self.text = text
        self.status_code = status_code


def raw_upstream(actual, seven=False):
    """上游原始 getvinfo JSON（vl.vi + fl.fi），供 getvinfo_phone 解析。"""
    tiers = ladder(seven=seven)
    br = next((t["br"] for t in tiers if t["defn"] == actual), None)
    return {
        "s": "o", "em": 0, "exem": 0,
        "vl": {"vi": [{
            "defn": actual, "br": br, "fn": actual + ".mp4", "fvkey": "key-" + actual,
            "ti": "测试视频", "td": 2687,
            "ul": {"ui": [{"url": "https://cdn.example/"}]},
        }]},
        "fl": {"fi": [{"name": t["defn"], "br": t["br"], "cname": t["cname"],
                       "lmt": t["lmt"], "sb": t["sb"], "id": 0, "drm": 0,
                       "vh": 0, "fs": 0} for t in tiers]},
    }


class FakeClient:
    def __init__(self, handler):
        self.handler = handler
        self.calls: list[dict] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, data=None, headers=None):
        import json

        self.calls.append(dict(data or {}))
        payload = self.handler(dict(data or {}))
        return FakeResponse(json.dumps(payload, ensure_ascii=False))


class FourKRequestVariants(unittest.IsolatedAsyncioTestCase):
    def test_viptype_reported_from_account(self):
        params = vinfo_phone.build_params(
            "n4103er4ig4", "uhd", extra={"viptype": "3"}
        )
        self.assertEqual(params["viptype"], "3")

    async def test_4k_upgrade_variant_is_used_only_when_exact(self):
        calls: list[dict] = []

        def handler(data):
            calls.append(data)
            if data.get("screeninfo") == "1440*3200":
                return raw_upstream("uhd")
            return raw_upstream("fhd")

        client = FakeClient(handler)
        with patch.object(vinfo_phone.upstream, "async_client", return_value=client):
            out = await vinfo_phone.getvinfo_phone(
                "n4103er4ig4", "uhd",
                account={"guid": "a" * 32, "qimei": "b" * 36,
                         "vusession": "s", "vuserid": "1",
                         "vip_type": 2, "is_vip": 1},
                platform="10303", sdtfrom="v5000",
            )
        self.assertEqual(out["items"][0]["defn"], "uhd")
        self.assertIn("four_k_upgrade", out)
        self.assertGreaterEqual(len(calls), 2)
        # 第一次是基准参数；后续变体不再固定 1080*1920
        self.assertEqual(calls[0].get("viptype"), "3")
        self.assertIn("1440*3200", [c.get("screeninfo") for c in calls])

    async def test_4k_keeps_first_response_when_no_variant_is_exact(self):
        client = FakeClient(lambda data: raw_upstream("fhd"))
        with patch.object(vinfo_phone.upstream, "async_client", return_value=client):
            out = await vinfo_phone.getvinfo_phone(
                "n4103er4ig4", "suhd",
                account={"guid": "a" * 32, "vusession": "s", "vuserid": "1",
                         "vip_type": 2, "is_vip": 1},
                platform="10303", sdtfrom="v5000",
            )
        self.assertEqual(out["items"][0]["defn"], "fhd")
        self.assertIn("four_k_attempted", out)


class GatewayDowngradeNote(unittest.IsolatedAsyncioTestCase):
    async def test_uhd_request_downgraded_to_fhd_has_explicit_note(self):
        seen: list[str] = []

        async def fake_once(vid, defn, *args, **kwargs):
            seen.append(defn)
            actual = defn if defn in ("fhd", "hd", "shd") else "fhd"
            tiers = ladder(seven=True) if defn in ("uhd", "suhd", "hdr10") else ladder()
            data = {
                "served_defn": actual, "defn": actual,
                "playurl": f"https://cdn.example/{actual}.mp4?vkey=k",
                "defn_list": tiers,
                "all_defns": quality_ladder.summarize(
                    tiers, requested=defn, served=actual)["all_defns"],
                "urls": [{"defn": actual, "url": f"https://cdn.example/{actual}.mp4?vkey=k",
                          "fn": actual + ".mp4", "vkey": "k", "br": 200}],
                "duration": 100, "title": "t", "expire_in": 21600,
            }
            return {"code": 0, "msg": "ok", "data": data, "trace": {}}

        with patch.object(gateway, "_call_vinfo_once", side_effect=fake_once), \
                patch.object(gateway.accounts, "select", return_value=None), \
                patch.object(gateway.accounts, "ensure_token", return_value=({}, "ok")), \
                patch.object(gateway, "decide", return_value={
                    "route": "proxy", "required_level": 2, "content_vip_only": True,
                    "defn": "uhd", "vid": "v", "cid": "", "reason": ""}):
            res = await gateway.call_vinfo("n4103er4ig4", "uhd", force=True)
        data = res.get("data") or {}
        self.assertEqual(data.get("served_defn"), "fhd")
        self.assertEqual(data.get("requested_defn"), "uhd")
        self.assertTrue(data.get("quality_fallback"))
        note = data.get("quality_note") or ""
        self.assertIn("4K", note)
        self.assertIn("SVIP", note)

    async def test_4k_probe_marks_unavailable_tiers_with_reason(self):
        async def fake_once(vid, defn, *args, **kwargs):
            actual = "fhd" if defn in ("uhd", "suhd", "hdr10") else defn
            tiers = ladder()
            data = {
                "served_defn": actual, "defn": actual,
                "playurl": f"https://cdn.example/{actual}.mp4?vkey=k",
                "defn_list": tiers,
                "all_defns": quality_ladder.summarize(
                    tiers, requested=defn, served=actual)["all_defns"],
                "urls": [{"defn": actual, "url": "https://cdn.example/x.mp4", "fn": "x.mp4",
                          "vkey": "k", "br": 1}],
                "expire_in": 21600,
            }
            return {"code": 0, "msg": "ok", "data": data, "trace": {}}

        with patch.object(gateway, "_call_vinfo_once", side_effect=fake_once), \
                patch.object(gateway.accounts, "select", return_value=None), \
                patch.object(gateway.accounts, "ensure_token", return_value=({}, "ok")), \
                patch.object(gateway, "decide", return_value={
                    "route": "proxy", "required_level": 2, "content_vip_only": True,
                    "defn": "uhd", "vid": "v", "cid": "", "reason": ""}):
            res = await gateway.call_vinfo("n4103er4ig4", "uhd", force=True, probe_all=True)
        data = res["data"]
        by = {t["defn"]: t for t in data["all_defns"]}
        self.assertFalse(by["uhd"]["available"])
        self.assertTrue(by["uhd"]["reason"])
        self.assertEqual(data["available_4k"], [])


class OfficialShape(unittest.TestCase):
    def test_defn_aliases_and_numeric_ids(self):
        self.assertEqual(official._defn_of({"defn": "4K"}), "uhd")
        self.assertEqual(official._defn_of({"defn": "2160p"}), "uhd")
        self.assertEqual(official._defn_of({"defn": "1080p"}), "fhd")
        self.assertEqual(official._defn_of({"defn": "10220"}), "uhd")
        self.assertEqual(official._defn_of({"definition": "suhd"}), "suhd")
        self.assertEqual(official._defn_of({"format": "10221"}), "suhd")

    def test_fl_fi_includes_locked_4k_rows(self):
        # 普通会员视角：上游只声明 sd/hd/shd/fhd，4K 两档未声明
        tiers = ladder() + [{"defn": "fhd", "name": "fhd", "br": 182,
                             "cname": "高清SDR;(1080P)", "lmt": 1, "sb": 1,
                             "resolution": "1080P"}]
        facts = quality_ladder.summarize(tiers, requested="uhd", served="fhd")
        payload = {
            "code": 0,
            "data": {
                "served_defn": "fhd", "defn": "fhd",
                "playurl": "https://cdn.example/fhd.mp4?vkey=k",
                "defn_list": facts["defn_list"],
                "all_defns": facts["all_defns"],
                "duration": 100, "title": "t", "expire_in": 21600,
                "urls": [{"defn": "fhd", "url": "https://cdn.example/fhd.mp4?vkey=k",
                          "fn": "fhd.mp4", "vkey": "k", "br": 200}],
            },
        }
        ok, out = official._from_gateway("n4103er4ig4", "uhd", payload)
        self.assertTrue(ok)
        by = {row["name"]: row for row in out["fl"]["fi"]}
        self.assertIn("uhd", by)
        self.assertIn("suhd", by)
        self.assertEqual(by["uhd"]["sb"], 0)
        self.assertEqual(by["uhd"]["lmt"], 1)
        self.assertEqual(by["uhd"]["id"], 10220)
        self.assertEqual(by["fhd"]["sb"], 1)


if __name__ == "__main__":
    unittest.main()
