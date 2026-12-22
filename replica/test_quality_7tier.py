"""7 档清晰度（sd/hd/shd/fhd/hdr10/uhd/suhd）与 SVIP 4K 的回归测试。

口径来源（docs/50）：
* 官方手机 APK 字符串 dump：`流畅270P=sd … HDR臻彩视界=hdr10 … 超清SDR 4K=uhd，臻彩MAX 4K=suhd`；
* 官方网页播放器 `hevcDefinitionSettings`：`sd/hd/shd/fhd/hdr10/uhd/suhd` 七档；
* 其中 `uhd`、`suhd` 是两档 SVIP 4K。

本文件全部离线：上游 `getvinfo_phone` 用假响应，不请求腾讯。
"""
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

_TMP = tempfile.TemporaryDirectory(prefix="tvk-7tier-")
os.environ["TVK_DB"] = os.path.join(_TMP.name, "test.db")
os.environ["TVK_KEEPALIVE"] = "0"
os.environ["TVK_QIMEI_LOCAL"] = "1"
os.environ.pop("TVK_REDIS_URL", None)

from fastapi.testclient import TestClient  # noqa: E402
from server import access, accounts, cache, gateway, pipeline, quality, quality_ladder, vinfo_phone  # noqa: E402
from server.main import app  # noqa: E402
from server.routers import parse  # noqa: E402
from test_support import has_live_account, requires_live

ACCOUNT = {"id": 36, "guid": "a" * 32, "qimei": "b" * 36,
           "vuserid": "12345", "vusession": "session", "access_token": "session",
           "is_vip": 1, "vip_type": 2}
IDENTITY = {"guid": ACCOUNT["guid"], "qimei36": ACCOUNT["qimei"]}

#: 官方 7 档（docs/50 §1）
SEVEN = [
    ("sd", "流畅;(270P)", 36),
    ("hd", "标清;(480P)", 54),
    ("shd", "准高清;(720P)", 89),
    ("fhd", "高清SDR;(1080P)", 182),
    ("hdr10", "HDR臻彩视界;(1080P HDR)", 210),
    ("uhd", "超清SDR 4K;(4K)", 320),
    ("suhd", "臻彩MAX 4K;(4K HDR)", 400),
]


def ladder(seven=True):
    rows = SEVEN if seven else SEVEN[:4]
    return [{"defn": d, "name": d, "br": br, "cname": cname,
             "lmt": int(d in ("fhd", "hdr10", "uhd", "suhd")),
             "sb": 1, "resolution": cname.split(";")[-1].strip("()")}
            for d, cname, br in rows]


def upstream(requested, actual=None, seven=True):
    """模拟一次 getvinfo：只签发一档直链，档位表给全 7 档。"""
    tiers = ladder(seven)
    actual = actual or requested
    br = next((t["br"] for t in tiers if t["defn"] == actual), None)
    item = {"defn": actual, "br": br, "fn": actual + ".mp4",
            "fvkey": "key-" + actual, "ct": 21600,
            "playurl": f"https://cdn.example/{actual}.mp4?vkey=key-{actual}"}
    return {"s": "o", "em": 0, "items": [item], "defn_list": tiers,
            "raw": {"vl": {"vi": [{"ti": "尚公主 EP1", "td": 2687}]}}}


class SevenTierModel(unittest.TestCase):
    def test_defn_order_is_the_official_seven(self):
        self.assertEqual(quality.DEFN_ORDER,
                         ("sd", "hd", "shd", "fhd", "hdr10", "uhd", "suhd"))

    def test_two_four_k_tiers_require_svip(self):
        self.assertEqual(quality.FOUR_K_DEFNS, ("uhd", "suhd"))
        self.assertEqual(quality.defn_level("uhd"), 2)
        self.assertEqual(quality.defn_level("suhd"), 2)
        self.assertEqual(quality.defn_level("hdr10"), 1)
        self.assertEqual(quality.defn_level("fhd"), 1)

    def test_client_aliases(self):
        self.assertEqual(quality.clean("4K"), "uhd")
        self.assertEqual(quality.clean("2160p"), "uhd")
        self.assertEqual(quality.clean("臻彩MAX 4K"), "suhd")
        self.assertEqual(quality.clean("1080p"), "fhd")

    def test_declared_seven_keeps_every_tier(self):
        tiers = quality_ladder.normalize_declared(ladder())
        self.assertEqual([t["defn"] for t in tiers],
                         ["sd", "hd", "shd", "fhd", "hdr10", "uhd", "suhd"])
        by = {t["defn"]: t for t in tiers}
        self.assertTrue(by["uhd"]["is_4k"])
        self.assertTrue(by["suhd"]["is_4k"])
        self.assertEqual(by["uhd"]["requires"], "svip")
        self.assertEqual(by["hdr10"]["requires"], "vip")

    def test_summarize_always_reports_full_seven(self):
        facts = quality_ladder.summarize(ladder(), requested="uhd", served="fhd")
        self.assertEqual([t["defn"] for t in facts["all_defns"]],
                         ["sd", "hd", "shd", "fhd", "hdr10", "uhd", "suhd"])
        self.assertEqual(facts["four_k_defns"], ["uhd", "suhd"])
        # 未实测时 available 为 None，不会把"声明了"当成"能播"
        self.assertFalse(facts["has_4k"])


@requires_live
class SevenTierParse(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        gateway._META_CACHE.clear()
        for p in (
            patch.object(accounts, "select", return_value=ACCOUNT),
            patch.object(accounts, "ensure_token", return_value=(ACCOUNT, "ok")),
            patch.object(pipeline, "pick_identity", return_value=IDENTITY),
        ):
            p.start()
            self.addCleanup(p.stop)

    async def run_parse(self, requested, fetch=None):
        mock = AsyncMock(side_effect=fetch or (lambda vid, defn, **kw: upstream(defn)))
        with patch.object(vinfo_phone, "getvinfo_phone", mock):
            result = await parse._live_parse("n3371za9efh", "mzc002001w361jz",
                                             requested, probe_all=True)
        return result, mock

    async def test_probe_all_returns_seven_qualities_with_urls(self):
        result, _ = await self.run_parse("shd")
        q = {x["defn"]: x for x in result["qualities"]}
        self.assertEqual(set(q), {"sd", "hd", "shd", "fhd", "hdr10", "uhd", "suhd"})
        for d in ("sd", "hd", "shd", "fhd", "hdr10", "uhd", "suhd"):
            self.assertTrue(q[d]["url"].startswith("https://cdn.example/"), d)
            self.assertTrue(q[d]["available"], d)
        # 两档 SVIP 4K 都被标出来，并且拿到了直链
        self.assertEqual(result["available_4k"], ["uhd", "suhd"])
        self.assertEqual(result["svip_required"], [])

    async def test_requesting_4k_returns_4k_url(self):
        result, _ = await self.run_parse("suhd")
        self.assertEqual(result["served_defn"], "suhd")
        q = {x["defn"]: x for x in result["qualities"]}
        self.assertIn("suhd", q["suhd"]["url"])
        self.assertTrue(q["suhd"]["available"])
        self.assertEqual(result["available_4k"], ["uhd", "suhd"])

    async def test_vip_upstream_without_4k_reports_locked_not_fake_url(self):
        def fetch(vid, defn, **kw):
            # 上游只声明 4 档；请求 4K 时被静默降级到 fhd
            return upstream(defn, actual=("fhd" if defn in ("uhd", "suhd") else defn), seven=False)

        result, _ = await self.run_parse("suhd", fetch)
        q = {x["defn"]: x for x in result["qualities"]}
        self.assertEqual(q["suhd"]["url"], "")
        self.assertFalse(q["suhd"]["available"])
        self.assertEqual(q["suhd"]["requires"], "svip")
        self.assertTrue(q["suhd"]["reason"])
        self.assertEqual(result["available_4k"], [])
        self.assertEqual(result["svip_required"], ["uhd", "suhd"])
        self.assertIn("4K", result["quality_note"] + q["suhd"]["reason"])


@requires_live
class SevenTierRoutes(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        for p in (
            patch.object(access, "guard", return_value=(None, None)),
            patch.object(cache, "get", return_value=None),
            patch.object(cache, "put"),
            patch.object(accounts, "select", return_value=ACCOUNT),
            patch.object(accounts, "ensure_token", return_value=(ACCOUNT, "ok")),
            patch.object(pipeline, "pick_identity", return_value=IDENTITY),
        ):
            p.start()
            self.addCleanup(p.stop)

    def request_parse(self, requested, **extra):
        mock = AsyncMock(side_effect=lambda vid, defn, **kw: upstream(defn))
        with patch.object(vinfo_phone, "getvinfo_phone", mock):
            response = self.client.post(
                "/api/v1/parse/link",
                json={"vid": "n3371za9efh", "defn": requested, **extra},
            )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json(), mock

    def test_default_fetches_only_selected_tier_and_preserves_higher_options(self):
        for requested in ("shd", "fhd", "hdr10", "uhd", "suhd"):
            with self.subTest(requested=requested):
                result, mock = self.request_parse(requested)
                self.assertEqual([c.args[1] for c in mock.call_args_list], [requested])
                self.assertEqual(result["served_defn"], requested)
                self.assertEqual([t["defn"] for t in result["defn_list"]],
                                 [d for d, _, _ in SEVEN])
                qualities = {t["defn"]: t for t in result["qualities"]}
                self.assertEqual(set(qualities), {d for d, _, _ in SEVEN})
                self.assertTrue(qualities[requested]["available"])
                self.assertIn(requested + ".mp4", qualities[requested]["url"])
                for defn, tier in qualities.items():
                    if defn != requested:
                        self.assertTrue(tier["declared"])
                        self.assertIsNone(tier["available"])
                        self.assertEqual(tier["url"], "")

    def test_all_tier_probe_requires_explicit_opt_in(self):
        for enabled in (False, True):
            with self.subTest(probe_all=enabled):
                result, mock = self.request_parse("shd", probe_all=enabled)
                expected = {d for d, _, _ in SEVEN} if enabled else {"shd"}
                self.assertEqual({c.args[1] for c in mock.call_args_list}, expected)
                self.assertEqual({t["defn"] for t in result["playurls"]}, expected)


if __name__ == "__main__":
    unittest.main()
