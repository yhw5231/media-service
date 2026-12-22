"""qtv.dajingyu.cc.cd 改包客户端前缀路由的离线回归（无需真实账号/网络）。

覆盖手机 `/txsp/*`、iOS `/gv*`、TV 调试 `/tencent_video/*` 的别名路由与访问守卫。
上游 `official.call_vinfo` 用假数据替换，仅验证路由/协议形状/鉴权分类。
"""
from __future__ import annotations

import gzip
import os
import tempfile
import unittest
import xml.etree.ElementTree as ET
from unittest.mock import AsyncMock, patch

_TMP = tempfile.TemporaryDirectory(prefix="tvk-prefix-")
os.environ["TVK_DB"] = os.path.join(_TMP.name, "test.db")
os.environ["TVK_OFFICIAL_OPEN"] = "1"
os.environ["TVK_KEEPALIVE"] = "0"
os.environ["TVK_DEVICE_PENDING"] = "1"
os.environ.pop("TVK_REDIS_URL", None)

from fastapi.testclient import TestClient  # noqa: E402

from server import access, quality_ladder  # noqa: E402
from server.main import app  # noqa: E402
from server.routers import official  # noqa: E402

VID = "i0032qxbi2v"


def _fake_payload(requested: str = "fhd", served: str = "fhd") -> dict:
    tiers = [
        {"defn": "hd", "name": "hd", "br": 54, "cname": "标清;(480P)", "lmt": 0, "sb": 1},
        {"defn": "shd", "name": "shd", "br": 89, "cname": "准高清;(720P)", "lmt": 0, "sb": 1},
        {"defn": "fhd", "name": "fhd", "br": 182, "cname": "高清SDR;(1080P)", "lmt": 1, "sb": 1},
    ]
    facts = quality_ladder.summarize(tiers, requested=requested, served=served)
    url = f"https://cdn.example/{served}.mp4?vkey=k-{served}"
    return {
        "code": 0,
        "msg": "ok",
        "request_id": "rq_test",
        "cached": False,
        "data": {
            "served_defn": served,
            "defn": served,
            "defn_label": f"高清SDR;(1080P)" if served == "fhd" else served,
            "playurl": url,
            "urls": [{"defn": served, "label": "高清SDR;(1080P)", "br": 182,
                      "fn": f"{served}.mp4", "vkey": f"k-{served}", "url": url}],
            "defn_list": facts["defn_list"],
            "all_defns": facts["all_defns"],
            "duration": 2687.0,
            "title": "测试视频",
            "expire_in": 21600,
            "preview": 0,
        },
    }


class PrefixRoutes(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        # 不依赖模块导入顺序/环境变量：本类验证放行时的路由行为。
        self.open_patch = patch.object(access, "OFFICIAL_OPEN", True)
        self.open_patch.start()
        self.addCleanup(self.open_patch.stop)
        self.call = AsyncMock(side_effect=lambda vid, defn, *a, **kw: _fake_payload(defn, "fhd"))
        self.patcher = patch.object(official, "call_vinfo", self.call)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    # ---- 手机 /txsp/* -------------------------------------------------------
    def test_txsp_getvinfo_post_form_returns_xml(self):
        r = self.client.post(
            "/txsp/getvinfo",
            data={"vid": VID, "defn": "uhd", "otype": "xml", "platform": "10303",
                  "cKey": "k", "guid": "a" * 32},
        )
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.text.startswith("<?xml"), r.text[:80])
        root = ET.fromstring(r.text)
        self.assertEqual(root.findtext("s"), "o")
        self.assertEqual(root.findtext("./vl/vi/defn"), "fhd")
        self.assertIn("fl", r.text)
        # 显式 defn=uhd 必须原样传给取流层，而不是默认 shd
        self.assertEqual(self.call.await_args.args[1], "uhd")

    def test_txsp_gv_native_slot_alias(self):
        r = self.client.post("/txsp/gv?vid=%s&defn=fhd&otype=xml" % VID)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("<root>", r.text)
        self.assertEqual(self.call.await_count, 1)

    def test_txsp_batchvinfo(self):
        r = self.client.post(
            "/txsp/batchvinfo",
            data={"vids": f"{VID},i0032qxbi2w", "defn": "fhd", "otype": "xml"},
        )
        self.assertEqual(r.status_code, 200, r.text)
        root = ET.fromstring(r.text)
        self.assertEqual(root.findtext("total"), "2")
        self.assertEqual(self.call.await_count, 2)

    def test_txsp_getvinfo_defaults_to_xml(self):
        r = self.client.post("/txsp/getvinfo?vid=%s" % VID, data={"defn": "fhd"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.text.lstrip().startswith("<?xml"), r.text[:80])

    def test_txsp_definitionauth_is_explicit_501_not_fake_success(self):
        body = gzip.compress(b"\x00\x01\x02protobuf")
        r = self.client.post(
            "/txsp/definitionauth?platform=10503",
            content=body,
            headers={"Content-Type": "application/octet-stream",
                     "Content-Encoding": "gzip",
                     "X-Local-Device-Id": "b" * 32},
        )
        self.assertEqual(r.status_code, 501, r.text)
        self.assertEqual(r.json()["code"], 501)
        self.assertIn("definitionauth", r.json()["msg"])

    def test_txsp_unknown_path_is_404(self):
        r = self.client.post("/txsp/not-a-real-path", data={"vid": VID})
        self.assertEqual(r.status_code, 404, r.text)

    # ---- iOS /gv* -----------------------------------------------------------
    def test_ios_gv_variants(self):
        for path in ("/gv", "/gv/", "/gv/getvinfo", "/gv///", "/gv//////"):
            with self.subTest(path=path):
                r = self.client.post(path + "?vid=%s&defn=fhd&otype=xml" % VID)
                self.assertEqual(r.status_code, 200, f"{path}: {r.status_code} {r.text[:120]}")
                self.assertIn("<root>", r.text)

    # ---- TV 调试端点 ---------------------------------------------------------
    def test_tencent_video_debug_endpoints(self):
        r = self.client.get("/tencent_video/checktime?otype=json")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["s"], "o")
        r = self.client.post("/tencent_video/videos?vid=%s&defn=fhd&otype=xml" % VID)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("<root>", r.text)

    # ---- 访问守卫：前缀路径与根路径同级受保护 ---------------------------------
    def test_prefixes_are_classified_official_and_gated_when_closed(self):
        for prefix in ("/txsp/", "/gv/", "/tencent_video/", "/qyvide/"):
            self.assertIn(prefix, access.OFFICIAL_PREFIXES)
        with patch.object(access, "OFFICIAL_OPEN", False):
            r = self.client.post("/txsp/getvinfo", data={"vid": VID, "guid": "c" * 32})
        self.assertEqual(r.status_code, 401, r.text)
        self.assertEqual(r.json()["code"], 40102)


if __name__ == "__main__":
    unittest.main()
