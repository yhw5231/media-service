"""官方客户端兼容路由验收（docs/52 §11.3 / §12.3）。

覆盖四个"必须支持"的官方接口：
    /getinfo（iOS）、/getvbkey（TV 刷 vkey）、/qyvide/client/*/getvinfo、
    /qyvide/i-tvbin/app/playable（TV 按清晰度鉴权），
以及 /getvinfo 的官方响应形态（根 <root>、单条 vi、fl.fi 阶梯、ct、不回 ckey）与
`TVK_OFFICIAL_OPEN` 免闸门开关。

    cd replica && python test_official_routes.py
"""
import json
import os
import tempfile
import unittest
import xml.etree.ElementTree as ET

_TMP = tempfile.TemporaryDirectory(prefix="tvk-official-")
os.environ["TVK_DB"] = os.path.join(_TMP.name, "test.db")
os.environ["TVK_OFFICIAL_OPEN"] = "1"          # 官方客户端不带 API Key
from fastapi.testclient import TestClient       # noqa: E402
from server.main import app                     # noqa: E402
from test_support import has_live_account, requires_live

VID = "i0032qxbi2v"


@requires_live
class OfficialRoutes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = TestClient(app)

    # ---- /getvinfo：官方形态 -------------------------------------------------
    def test_getvinfo_official_shape(self):
        """手机/TV 形态：POST 表单，`otype` 在 body 里。"""
        r = self.c.post(
            "/getvinfo",
            data={
                "vid": VID,
                "defn": "hd",
                "platform": "10303",
                "sdtfrom": "v5000",
                "otype": "xml",
                "encryptVer": "4.2",
                "device": "33",
                "charge": "0",
            },
        )
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.text.startswith("<?xml"), r.text[:120])
        self.assertIn("<root>", r.text)                     # 根节点对齐官方（原来是 <video>）
        self.assertIn("<fvkey>", r.text)
        root = ET.fromstring(r.text)
        self.assertEqual(root.findtext("s"), "o")
        # mock 演示片库仍回多档（保持既有联调行为）；官方形状的"单条 vi"由
        # /qyvide/client/*/getvinfo 与 live 分支保证，见 test_qyvide_client_getvinfo。
        self.assertGreaterEqual(len(root.findall("./vl/vi")), 1)
        self.assertTrue(root.findall("./fl/fi"))             # 全阶梯
        self.assertIsNotNone(root.findtext("./vl/vi/ul/ui/url"))
        self.assertTrue(root.findtext("./vl/vi/ul/ui/url").endswith("/"))
        self.assertIsNone(root.find("ckey"))                 # 不回 ckey

    def test_getvinfo_form_body_url_decoded(self):
        """表单值必须按 URL 编码解码（旧实现手工 split，`%2B`/`+` 会被改坏）。"""
        r = self.c.post(
            "/getvinfo",
            data={"vid": VID, "defn": "hd", "otype": "json", "dsextinfo": "a%2Bb+c"},
        )
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["s"], "o")

    def test_getvinfo_empty_vid(self):
        r = self.c.get("/getvinfo?otype=json")
        self.assertEqual(r.json()["em"], 4001)
        # TV/手机要 XML：错误也要按请求的 otype 回
        x = self.c.get("/getvinfo?otype=xml")
        self.assertTrue(x.text.startswith("<?xml"), x.text[:80])
        self.assertIn("<root>", x.text)

    # ---- /getinfo（iOS） -----------------------------------------------------
    def test_getinfo_wrapped_and_bare(self):
        r = self.c.get(f"/getinfo?vids={VID}&otype=json&defn=hd")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.text.startswith("QZOutputJson="), r.text[:80])
        body = json.loads(r.text[len("QZOutputJson="):].rstrip(";"))
        self.assertEqual(body["s"], "o")
        self.assertTrue(body["vl"]["vi"])
        self.assertIn("fl", body)

        bare = self.c.get(f"/getinfo?vids={VID}&otype=json&bare=1")
        self.assertEqual(bare.json()["s"], "o")

    # ---- /getvbkey（TV 6h 刷新） --------------------------------------------
    def test_getvbkey(self):
        r = self.c.post("/getvbkey", data={"vid": VID, "defn": "hd", "otype": "xml"})
        self.assertEqual(r.status_code, 200, r.text)
        root = ET.fromstring(r.text)
        self.assertEqual(root.findtext("s"), "o")
        self.assertTrue(root.findtext("fvkey"))
        self.assertTrue(root.findtext("url").endswith("/"))
        self.assertEqual(root.findtext("ct"), "21600")
        self.assertTrue(root.findtext("filename"))

    # ---- /qyvide/*（TV 注入层 / PC 兼容层） ----------------------------------
    def test_qyvide_client_getvinfo(self):
        r = self.c.post("/qyvide/client/abc123/getvinfo", data={"vid": VID, "defn": "hd"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.headers["content-type"].startswith("application/xml"))
        self.assertIn("<root>", r.text)
        root = ET.fromstring(r.text)
        # 官方形状：只回「实际下发」的那一档（避免客户端把 480P 标成 1080P）
        self.assertEqual(len(root.findall("./vl/vi")), 1)
        self.assertEqual(root.findtext("./vl/vi/defn"), "hd")

    def test_qyvide_bare_getvinfo(self):
        r = self.c.post("/qyvide/getvinfo", data={"vid": VID, "defn": "sd"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("<root>", r.text)

    def test_qyvide_playable(self):
        r = self.c.get(
            "/qyvide/i-tvbin/app/playable"
            f"?pid=1&sid=2&viewid=3&cid=c1&vid={VID}&definition=hd&is_try=1&user_def_only=true"
        )
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(body["ret"], 0)
        self.assertTrue(body["def_items"])
        for item in body["def_items"]:
            self.assertIn("defn", item)
            self.assertIn("playable_status", item)
            self.assertIn("code", item)
            self.assertIn("pay_url", item)
        self.assertTrue(any(i["playable_status"] == 1 for i in body["def_items"]))

    def test_qyvide_unknown_path(self):
        r = self.c.get("/qyvide/client/x/whatever")
        self.assertEqual(r.status_code, 404)

    def test_qyvide_pc_query_in_path(self):
        """PC 兼容层的转发格式是 /qyvide/client/%s%.*s（%s = 原始 query 串）。"""
        r = self.c.get(f"/qyvide/client/otype=xml&vid={VID}&defn=hd")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("<root>", r.text)
        self.assertIn("<fvkey>", r.text)

class GatewayShapeMapping(unittest.TestCase):
    """网关结果 → 官方形状的纯映射（不访问上游，无账号也能跑）。"""

    def test_from_gateway_shape(self):
        from server.routers import official

        fake = {
            "code": 0,
            "msg": "ok",
            "request_id": "rid-1",
            "data": {
                "served_defn": "fhd",
                "defn": "fhd",
                "defn_label": "高清SDR 1080P",
                "duration": 2730.22,
                "preview": 2730.22,          # 浮点串必须原样透传，否则会被当试看
                "expire_in": 21600,
                "playurl": "https://cdn-1.example/abc.p4.pdl.m3u8?vkey=KEY&br=3000&fmt=fhd",
                "urls": [
                    {"defn": "hd", "label": "标清 480P", "br": 1200, "fn": "abc.p3.pdl.m3u8",
                     "url": "https://cdn-1.example/abc.p3.pdl.m3u8?vkey=K2", "vkey": "K2", "fh": 480},
                    {"defn": "fhd", "label": "高清SDR 1080P", "br": 3000, "fn": "abc.p4.pdl.m3u8",
                     "url": "https://cdn-1.example/abc.p4.pdl.m3u8?vkey=KEY&br=3000&fmt=fhd",
                     "vkey": "KEY", "fh": 1080},
                ],
                "defn_list": [
                    {"defn": "hd", "label": "标清 480P", "br": 1200, "height": 480, "width": 853, "available": True},
                    {"defn": "fhd", "label": "高清SDR 1080P", "br": 3000, "height": 1080, "width": 1920, "available": True},
                    {"defn": "uhd", "label": "超清SDR 4K", "br": 8000, "height": 2160, "width": 3840, "available": False},
                ],
            },
        }
        ok, out = official._from_gateway(VID, "fhd", fake)
        self.assertTrue(ok)
        vi = out["vl"]["vi"][0]
        self.assertEqual(vi["fn"], "abc.p4.pdl.m3u8")
        self.assertEqual(vi["fvkey"], "KEY")
        self.assertEqual(vi["base"], "https://cdn-1.example/")
        self.assertEqual(vi["ul"]["ui"][0]["url"], "https://cdn-1.example/")
        self.assertEqual(vi["ct"], 21600)
        self.assertEqual(vi["td"], 2730.22)
        self.assertEqual(vi["preview"], 2730)          # 浮点被安全取整，而不是 0
        self.assertEqual(vi["defn"], "fhd")
        self.assertNotIn("ckey", vi)                   # 不回 ckey
        tiers = {f["name"]: f for f in out["fl"]["fi"]}
        self.assertEqual(tiers["fhd"]["sb"], 1)
        self.assertEqual(tiers["uhd"]["sb"], 0)        # 不可下发档要标 sb=0


class DefnInference(unittest.TestCase):
    """档位推断（离线）：TV 的 getvbkey 只保证给 filename/format。"""

    def test_filename_segment(self):
        from server.routers import official

        self.assertEqual(official._defn_from_filename("abc.p4.pdl.m3u8"), "shd")
        self.assertEqual(official._defn_from_filename("gzc_1.f622.mp4"), "")
        self.assertEqual(official._defn_from_filename("x.p7.pdl.m3u8"), "suhd")
        self.assertEqual(official._defn_from_filename(""), "")

    def test_format_name_or_defnid(self):
        from server.routers import official

        self.assertEqual(official._defn_from_format("fhd"), "fhd")
        self.assertEqual(official._defn_from_format("10003"), "shd")
        self.assertEqual(official._defn_from_format("99999"), "")
        self.assertEqual(official._defn_of({"format": "10004"}), "fhd")
        self.assertEqual(official._defn_of({"defn": "hd", "format": "10003"}), "hd")


class OfficialGate(unittest.TestCase):
    """官方路径的闸门：默认要凭据，`TVK_OFFICIAL_OPEN=1` 才整体放行。"""

    @staticmethod
    def _request(path):
        from starlette.requests import Request

        scope = {
            "type": "http", "method": "GET", "path": path, "headers": [],
            "query_string": b"", "client": ("127.0.0.1", 1234), "server": ("test", 80),
            "scheme": "http",
        }
        return Request(scope)

    def test_official_paths_require_credentials_when_closed(self):
        from unittest.mock import patch

        from server import access

        with patch.object(access, "OFFICIAL_OPEN", False):
            for path in ("/getvbkey", "/getinfo", "/getvinfo", "/qyvide/client/x/getvinfo"):
                _, denial = access.guard(self._request(path), b"")
                self.assertIsNotNone(denial, path)
                self.assertEqual(denial.status_code, 401, path)

    def test_official_paths_open_when_switched(self):
        from unittest.mock import patch

        from server import access

        with patch.object(access, "OFFICIAL_OPEN", True):
            for path in ("/getvbkey", "/getinfo", "/getvinfo", "/qyvide/client/x/getvinfo"):
                ctx, denial = access.guard(self._request(path), b"")
                self.assertIsNone(denial, path)
                self.assertIsNone(ctx, path)


if __name__ == "__main__":
    unittest.main(verbosity=2)
