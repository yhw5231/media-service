"""4K 档位：官方 VOD 能力上报、真实档位归属、降级说明与官方 fl.fi 的回归测试。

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
    """上游原始 getvinfo JSON（vl.vi + fl.fi），供 getvinfo_phone 解析。

    真实手机的 vl.vi[] **不带 defn/cname**（见 docs/61 的在线原始响应），
    档位要靠 br 到 fl.fi[] 里关联。这里按同样形态构造，避免假夹具掩盖归属问题。
    """
    tiers = ladder(seven=seven)
    if actual not in {t["defn"] for t in tiers}:
        row = next(t for t in SEVEN if t[0] == actual)
        tiers = tiers + [{"defn": row[0], "name": row[0], "br": row[2], "cname": row[1],
                          "lmt": int(actual in ("fhd", "hdr10", "uhd", "suhd")), "sb": 1,
                          "resolution": row[1].split(";")[-1].strip("()")}]
    br = next((t["br"] for t in tiers if t["defn"] == actual), None)
    return {
        "s": "o", "em": 0, "exem": 0,
        "vl": {"vi": [{
            "br": br, "fn": actual + ".mp4", "fvkey": "key-" + actual,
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


class OfficialVodCapabilities(unittest.IsolatedAsyncioTestCase):
    def test_viptype_reported_from_account(self):
        params = vinfo_phone.build_params(
            "n4103er4ig4", "uhd", extra={"viptype": "3"}
        )
        self.assertEqual(params["viptype"], "3")

    def test_defaults_include_official_paid_definition_capabilities(self):
        # 官方完整 VOD feature profile：与请求档位无关，所有档位使用同一组能力值。
        for defn in ("sd", "shd", "fhd", "hdr10", "uhd", "suhd"):
            with self.subTest(defn=defn):
                params = vinfo_phone.build_params("n4103er4ig4", defn)
                self.assertEqual(params["defnpayver"], "5")
                self.assertEqual(params["playctrl"], "146")
                self.assertEqual(params["sphls"], "14")
                self.assertEqual(params["spaudio"], "15")
                self.assertEqual(params["dolbydecode"], "42")
                self.assertEqual(params["spvvpay"], "0")
                self.assertEqual(params["spvideo"], "5188")
                self.assertEqual(params["sphevcfps"], "52776562327551")
                self.assertEqual(params["spvvcfps"], "96303")
                self.assertEqual(params["drm"], "1192")
                self.assertEqual(params["multidrm"], "160")
                self.assertEqual(params["hevclv"], "33")
                self.assertEqual(params["spsfrhdr"], "100")
                self.assertEqual(params["spvfps"], "120")
                self.assertEqual(params["spuhdsfrhdr"], "200")
                self.assertEqual(params["reportparams"],
                                 "abtestid=&devicespvvcfps=96303&orispvvcfps=96303&spvvcfpsreasonnew=0")
                self.assertNotIn("abtestid", params)
                self.assertEqual(params["mediascene"], "ctime=0&pluginadctrl=1&fwtype=1&fwexpid=")
                self.assertEqual(params["spau"], "284")
                self.assertEqual(params["spmasterm3u8"], "19")
                self.assertEqual(params["spm3u8tag"], "19027")
                self.assertEqual(params["spwm"], "2")
                self.assertEqual(params["spadseg"], "3")
                self.assertEqual(params["spsrt"], "3")
                self.assertEqual(params["sppreviewtype"], "1")
                self.assertEqual(params["atime"], "0")
                # HDR enhance 默认关闭，5188 不含 128；sphevcfps 不是裸帧率 120。
                self.assertFalse(int(params["spvideo"]) & 128)
                self.assertNotEqual(params["sphevcfps"], "120")
                self.assertEqual(params["dtype"], "3")
                self.assertEqual(params["defnswitch"], "0")
                self.assertEqual(params["encryptVer"], "4.2")
                self.assertIn("dsextinfo", params)
                self.assertEqual(params["abuserid"], "")
        # 不再发送上一版猜测的参数。
        params = vinfo_phone.build_params("n4103er4ig4", "uhd")
        self.assertNotIn("hdr10enh", params)
        self.assertNotIn("4k_flag", params)

    def test_capability_profile_is_identical_across_definitions(self):
        def without_defn(defn):
            p = vinfo_phone.build_params("n4103er4ig4", defn)
            p.pop("defn")
            return p

        self.assertEqual(without_defn("sd"), without_defn("fhd"))
        self.assertEqual(without_defn("fhd"), without_defn("uhd"))
        self.assertEqual(without_defn("uhd"), without_defn("suhd"))

    async def test_svip_4k_is_requested_with_official_profile_on_first_call(self):
        calls: list[dict] = []

        def handler(data):
            calls.append(data)
            if data.get("defnpayver") == "5" and data.get("hevclv") == "33":
                return raw_upstream("uhd", seven=True)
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
        self.assertEqual(out["items"][0]["cname"], "超清SDR 4K;(4K)")
        self.assertTrue(vinfo_phone._exact_defn(out, "uhd"))
        # 官方能力一次带齐，不靠多次试探。
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].get("viptype"), "3")
        for key in ("defnpayver", "playctrl", "sphls", "spaudio", "dolbydecode",
                    "spvvpay", "spvideo", "sphevcfps", "spvvcfps", "drm",
                    "multidrm", "spsfrhdr", "spvfps", "spuhdsfrhdr",
                    "reportparams", "mediascene", "spau", "spwm", "spsrt"):
            self.assertIn(key, calls[0])
        self.assertEqual(calls[0]["defn"], "uhd")
        self.assertNotIn("hdr10enh", calls[0])
        self.assertEqual(out["request"]["params"]["defnpayver"], "5")
        # 真实 vl.vi[] 不带 defn，但归一化后仍必须报告实际上线的 uhd。
        self.assertNotIn("defn", out["raw"]["vl"]["vi"][0])

    async def test_svip_downgrade_is_not_retried_with_invented_flags(self):
        """账号确实无 4K 权益时，一次官方请求后如实保留 fhd，不伪装、不重复试探。"""
        client = FakeClient(lambda data: raw_upstream("fhd"))
        with patch.object(vinfo_phone.upstream, "async_client", return_value=client):
            out = await vinfo_phone.getvinfo_phone(
                "n4103er4ig4", "suhd",
                account={"guid": "a" * 32, "vusession": "s", "vuserid": "1",
                         "vip_type": 2, "is_vip": 1},
                platform="10303", sdtfrom="v5000",
            )
        self.assertEqual(out["items"][0]["defn"], "fhd")
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(client.calls[0]["defnpayver"], "5")
        self.assertEqual(client.calls[0]["spvideo"], "5188")
        self.assertFalse(vinfo_phone._exact_defn(out, "suhd"))
        self.assertNotIn("four_k_upgrade", out)
        self.assertNotIn("four_k_attempted", out)

    async def test_capability_kill_switch_restores_legacy_request_shape(self):
        client = FakeClient(lambda data: raw_upstream("uhd", seven=True))
        with patch.object(vinfo_phone.upstream, "async_client", return_value=client), \
                patch.dict(os.environ, {"TVK_VOD_CAPABILITIES": "0"}):
            out = await vinfo_phone.getvinfo_phone(
                "n4103er4ig4", "uhd",
                account={"guid": "a" * 32, "vusession": "s", "vuserid": "1",
                         "vip_type": 2, "is_vip": 1},
                platform="10303", sdtfrom="v5000",
            )
        self.assertEqual(len(client.calls), 1)
        for key in ("defnpayver", "playctrl", "sphls", "hevclv", "spvideo",
                    "sphevcfps", "spvvpay", "spaudio", "dolbydecode", "drm",
                    "multidrm", "mediascene"):
            self.assertNotIn(key, client.calls[0])
        # reportparams 是官方基础参数，关闭 feature 开关时回到空值而不是伪造 profile。
        self.assertEqual(client.calls[0]["reportparams"], "")
        self.assertEqual(out["items"][0]["defn"], "uhd")


class ParseFourKWithOfficialProfile(unittest.IsolatedAsyncioTestCase):
    """走真实 getvinfo_phone（只 mock HTTP）：解析链路必须把官方能力带到上游。"""

    ACCOUNT = {"id": 88, "guid": "a" * 32, "qimei": "b" * 36,
               "vuserid": "160134033", "vusession": "session", "access_token": "session",
               "is_vip": 1, "vip_type": 2, "device_model": "Pixel 8"}

    async def test_parse_svip_uhd_end_to_end(self):
        from server import accounts, pipeline
        from server.routers import parse

        def handler(data):
            if (data.get("defn") == "uhd" and data.get("defnpayver") == "5"
                    and data.get("hevclv") == "33"):
                return raw_upstream("uhd", seven=True)
            return raw_upstream("sd", seven=False)

        client = FakeClient(handler)
        with patch.object(vinfo_phone.upstream, "async_client", return_value=client), \
                patch.object(accounts, "select", return_value=self.ACCOUNT), \
                patch.object(accounts, "ensure_token", return_value=(self.ACCOUNT, "ok")), \
                patch.object(pipeline, "pick_identity",
                             return_value={"guid": self.ACCOUNT["guid"],
                                           "qimei36": self.ACCOUNT["qimei"]}):
            result = await parse._live_parse("n4103er4ig4", "mzc002001w361jz", "uhd")
        self.assertEqual(result["served_defn"], "uhd")
        self.assertEqual(result["available_4k"], ["uhd"])
        self.assertEqual(result["media"]["defn"], "uhd")
        q = {t["defn"]: t for t in result["qualities"]}
        self.assertTrue(q["uhd"]["available"])
        self.assertIn("uhd.mp4", q["uhd"]["url"])
        self.assertFalse(q["fhd"]["available"])
        # 只请求了 uhd 一次（没有跨平台降级重试），且请求带官方能力与 SVIP viptype。
        self.assertEqual(len(client.calls), 1)
        sent = client.calls[0]
        self.assertEqual((sent["defn"], sent["platform"], sent["sdtfrom"]), ("uhd", "10303", "v5000"))
        self.assertEqual(sent["viptype"], "3")
        self.assertEqual(sent["defnpayver"], "5")
        self.assertEqual(sent["playctrl"], "146")
        self.assertEqual(sent["spvideo"], "5188")
        self.assertEqual(sent["hevclv"], "33")
        self.assertEqual(sent["sphevcfps"], "52776562327551")
        self.assertEqual(sent["spvvpay"], "0")
        self.assertEqual(sent["reportparams"],
                         "abtestid=&devicespvvcfps=96303&orispvvcfps=96303&spvvcfpsreasonnew=0")


class GatewayFourKWithOfficialProfile(unittest.IsolatedAsyncioTestCase):
    """网关主链路：仅 mock HTTP，SVIP 成功响应必须被如实标成可用的 4K。"""

    ACCOUNT = {"id": 91, "guid": "a" * 32, "qimei": "b" * 36, "uin": "160134033",
               "vuserid": "160134033", "vusession": "session", "access_token": "session",
               "is_vip": 1, "vip_type": 2, "device_model": "Pixel 8",
               "platform": "10303", "sdtfrom": "v5000"}

    async def test_gateway_svip_uhd_marks_served_4k_available(self):
        from server import accounts, cache, pipeline

        def handler(data):
            if (data.get("defn") == "uhd" and data.get("defnpayver") == "5"
                    and data.get("hevclv") == "33"):
                return raw_upstream("uhd", seven=True)
            return raw_upstream("sd", seven=True)

        client = FakeClient(handler)
        with patch.object(vinfo_phone.upstream, "async_client", return_value=client), \
                patch.object(gateway, "server_ts", AsyncMock(return_value=1797916062)), \
                patch.object(gateway.accounts, "select", return_value=self.ACCOUNT), \
                patch.object(gateway.accounts, "ensure_token", return_value=(self.ACCOUNT, "ok")), \
                patch.object(gateway.accounts, "mark_success"), \
                patch.object(gateway.accounts, "mark_fail"), \
                patch.object(gateway, "_log"), \
                patch.object(gateway, "_upstream_params", return_value={}), \
                patch.object(pipeline, "pick_identity",
                             return_value={"guid": self.ACCOUNT["guid"],
                                           "qimei36": self.ACCOUNT["qimei"]}), \
                patch.object(cache, "get", return_value=None), \
                patch.object(cache, "put"):
            gateway._META_CACHE.clear()
            res = await gateway.call_vinfo("k4testvid01", "uhd", force=True)
        self.assertEqual(res["code"], 0, res)
        data = res["data"]
        self.assertEqual(data["served_defn"], "uhd")
        self.assertEqual(data["defn"], "uhd")
        self.assertIn("uhd.mp4", data["playurl"])
        # 主循环与 probe_all 之外，普通成功响应也必须如实落账，不能仍报无可用的 4K。
        self.assertEqual(data["available_4k"], ["uhd"])
        self.assertTrue(data["has_4k"])
        self.assertNotIn("uhd", data["svip_required"])
        by_defn = {t["defn"]: t for t in data["all_defns"]}
        self.assertTrue(by_defn["uhd"]["available"])
        self.assertTrue(by_defn["uhd"]["url"].startswith("https://cdn.example/"))
        sent = [c for c in client.calls if c.get("defn") == "uhd"]
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["defnpayver"], "5")
        self.assertEqual(sent[0]["playctrl"], "146")
        self.assertEqual(sent[0]["spvideo"], "5188")
        self.assertEqual(sent[0]["viptype"], "3")
        self.assertEqual(sent[0]["hevclv"], "33")
        self.assertEqual(sent[0]["sphevcfps"], "52776562327551")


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
