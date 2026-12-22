"""多 CDN 线路归一化回归（离线，不访问腾讯上游）。

同一清晰度下 `ul.ui[]` 有 3~5 条等价入口；后端必须全部返回给客户端，
由客户端测速、并行预取与失败切换。只取 `ui[0]` 会让手机只能赌一条线路。
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

os.environ["TVK_DB"] = os.path.join(tempfile.mkdtemp(prefix="tvk_media_lines_"), "test.db")

from server import accounts, cache, catalog, gateway, pipeline, vinfo_live, vinfo_phone  # noqa: E402

catalog.get_catalog_item = lambda vid: {}

ACCOUNT = {"id": 36, "guid": "a" * 32, "qimei": "b" * 36,
           "vuserid": "12345", "vusession": "session", "access_token": "session"}
IDENTITY = {"guid": ACCOUNT["guid"], "qimei36": ACCOUNT["qimei"]}


def raw_phone():
    return {
        "s": "o",
        "em": 0,
        "vl": {
            "vi": [
                {
                    "defn": "fhd",
                    "fn": "gzc_demo.f10218.mp4",
                    "fvkey": "key-1",
                    "br": 197,
                    "td": 100,
                    "ct": 21600,
                    "ul": {
                        "ui": [
                            {"url": "http://omex.example/", "vt": 503},
                            {"url": "http://119.1.2.3/vlive.example/", "vt": 203},
                            {"url": "http://video.dispatch.example/", "vt": 0},
                        ]
                    },
                }
            ]
        },
        "fl": {
            "fi": [
                {"name": "shd", "cname": "准高清;(720P)", "br": 127, "sb": 1},
                {"name": "fhd", "cname": "高清SDR;(1080P)", "br": 197, "sb": 1, "lmt": 1},
            ]
        },
    }


class MediaLines(unittest.TestCase):
    def test_phone_items_keep_all_ui_lines(self):
        item = vinfo_phone._items(raw_phone())[0]
        self.assertEqual(item["url"], "http://omex.example/")
        self.assertEqual(
            item["playurl"],
            "http://omex.example/gzc_demo.f10218.mp4?vkey=key-1",
        )
        self.assertEqual(
            [line["playurl"] for line in item["lines"]],
            [
                "http://omex.example/gzc_demo.f10218.mp4?vkey=key-1",
                "http://119.1.2.3/vlive.example/gzc_demo.f10218.mp4?vkey=key-1",
                "http://video.dispatch.example/gzc_demo.f10218.mp4?vkey=key-1",
            ],
        )
        self.assertEqual([line["vt"] for line in item["lines"]], [503, 203, 0])

    def test_live_normalize_keep_all_ui_lines(self):
        item = vinfo_live.normalize(raw_phone())["items"][0]
        self.assertEqual(len(item["lines"]), 3)
        self.assertEqual(item["playurl"], item["lines"][0]["playurl"])

    def test_gateway_normalize_expands_same_tier_lines(self):
        phone = vinfo_phone._items(raw_phone())[0]
        parsed = {
            "s": "o",
            "em": 0,
            "defn_list": raw_phone()["fl"]["fi"],
            "vl": {
                "vi": [
                    {
                        "defn": "fhd",
                        "fn": phone["fn"],
                        "fvkey": phone["fvkey"],
                        "br": phone["br"],
                        "td": phone["td"],
                        "ct": phone["ct"],
                        "url": phone["url"],
                        "playurl": phone["playurl"],
                        "lines": phone["lines"],
                    }
                ]
            },
        }
        data = gateway.normalize(parsed, {"id": 1}, "v1", "fhd")
        self.assertEqual(data["playurl"], phone["lines"][0]["playurl"])
        self.assertEqual(
            [u["url"] for u in data["urls"]],
            [line["playurl"] for line in phone["lines"]],
        )
        self.assertEqual({u["defn"] for u in data["urls"]}, {"fhd"})

    def test_downgrade_relabels_every_line_of_served_tier(self):
        phone = vinfo_phone._items(raw_phone())[0]
        parsed = {
            "s": "o",
            "em": 0,
            "defn_list": raw_phone()["fl"]["fi"],
            "vl": {
                "vi": [
                    {
                        "defn": "fhd",
                        "fn": phone["fn"],
                        "fvkey": phone["fvkey"],
                        "br": phone["br"],
                        "td": phone["td"],
                        "ct": phone["ct"],
                        "url": phone["url"],
                        "playurl": phone["playurl"],
                        "lines": phone["lines"],
                    }
                ]
            },
        }
        data = gateway.normalize(parsed, {"id": 1}, "v1", "fhd")
        # 请求 fhd 但上游实际下发 shd（实际文件码率/档位是 shd）时，全部线路
        # 都必须标成 shd；只改 chosen_url 会让客户端按 served_defn 过滤后只剩一条。
        parsed["defn_list"] = [
            {"name": "shd", "cname": "准高清;(720P)", "br": 127, "sb": 1},
            {"name": "fhd", "cname": "高清SDR;(1080P)", "br": 197, "sb": 0, "lmt": 1},
        ]
        parsed["vl"]["vi"][0]["br"] = 127
        data = gateway.normalize(parsed, {"id": 1}, "v1", "fhd")
        self.assertEqual(data["served_defn"], "shd")
        self.assertEqual([u["defn"] for u in data["urls"]], ["shd", "shd", "shd"])


class GatewayPhonePath(unittest.IsolatedAsyncioTestCase):
    async def test_call_vinfo_returns_all_phone_lines_to_client(self):
        raw = raw_phone()

        async def live(account, vid, defn):
            return 200, json.dumps(raw), 5

        with (
            patch.object(gateway, "server_ts", AsyncMock(return_value=0)),
            patch.object(
                gateway,
                "_live_meta",
                AsyncMock(return_value={"vip_only": True, "defn_list": raw["fl"]["fi"]}),
            ),
            patch.object(gateway, "_live_getinfo", side_effect=live),
            patch.object(gateway, "_upstream_params", return_value={}),
            patch.object(
                accounts,
                "select",
                side_effect=lambda **kw: None
                if ACCOUNT["id"] in kw.get("exclude", ())
                else ACCOUNT,
            ),
            patch.object(accounts, "ensure_token", return_value=(ACCOUNT, "ok")),
            patch.object(accounts, "mark_success"),
            patch.object(accounts, "mark_fail"),
            patch.object(pipeline, "pick_identity", return_value=IDENTITY),
            patch.object(cache, "get", return_value=None),
            patch.object(cache, "put"),
            patch.object(gateway, "_log"),
        ):
            result = await gateway.call_vinfo("v1", "fhd")
        self.assertEqual(result["code"], 0, result)
        self.assertEqual(result["data"]["served_defn"], "fhd")
        expected = [line["playurl"] for line in vinfo_phone._items(raw)[0]["lines"]]
        self.assertEqual([u["url"] for u in result["data"]["urls"]], expected)


if __name__ == "__main__":
    unittest.main()
