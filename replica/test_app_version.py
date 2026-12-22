"""代码版本与应用版本分离的回归测试。

* 后台“版本”/健康检查/OpenAPI 显示的是 GitHub 仓库提交，不是模拟 App 版本；
* 系统设置可修改并恢复模拟 App 版本（versionName / versionCode）；
* cKey、getvinfo、登录、UsKey 等实际参数随设置即时变化。
"""
import asyncio
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_TMP = tempfile.TemporaryDirectory(prefix="tvk-app-version-")
os.environ["TVK_DB"] = os.path.join(_TMP.name, "test.db")
os.environ["TVK_KEEPALIVE"] = "0"
os.environ["TVK_QIMEI_LOCAL"] = "1"
os.environ.pop("TVK_SEED_DEMO", None)
os.environ.pop("TVK_REDIS_URL", None)
for _key in ("TVK_CODE_VERSION", "TVK_APP_VERSION", "TVK_APP_VERSION_CODE",
             "TVK_CKEY_APP_VER", "TVK_PHONE_APP_VER"):
    os.environ.pop(_key, None)

from fastapi.testclient import TestClient  # noqa: E402

from server import (  # noqa: E402
    accounts, applogin, ckey, db, gateway, phone_login, settings_service,
    tvlogin, uskey, vinfo_live, vinfo_phone,
)
from server.code_version import (  # noqa: E402
    PROJECT_ROOT, code_version, code_version_info, read_git_revision,
)
from server.main import app  # noqa: E402

DEFAULT_VERSION = "9.04.90.32548"
DEFAULT_CODE = "32548"
CUSTOM_VERSION = "9.99.88.77777"
CUSTOM_CODE = "77777"
GUID = "0123456789abcdef0123456789abcdef"
VID = "i0032qxbi2v"


class _Resp:
    status_code = 200
    text = '{"s":"f"}'
    content = b'{"s":"f"}'
    headers = {"content-type": "application/json"}


class _CaptureClient:
    def __init__(self, capture):
        self.capture = capture

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, data=None, headers=None, **kwargs):
        self.capture.update(url=url, data=dict(data or {}), headers=dict(headers or {}))
        return _Resp()

    async def get(self, url, params=None, headers=None, **kwargs):
        self.capture.update(url=url, params=dict(params or {}), headers=dict(headers or {}))
        return _Resp()


class VersionDisplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)
        login = cls.client.post("/admin/api/login",
                                json={"username": "admin", "password": "admin888"}).json()
        cls.h = {"Authorization": "Bearer " + login["token"]}

    def setUp(self):
        db.execute("DELETE FROM service_settings WHERE key NOT IN ('initialized','audit_legacy_imported')")

    def tearDown(self):
        db.execute("DELETE FROM service_settings WHERE key NOT IN ('initialized','audit_legacy_imported')")

    def _git_head(self):
        return subprocess.check_output(
            ["git", "-C", str(PROJECT_ROOT), "rev-parse", "HEAD"], text=True).strip()

    def test_health_and_overview_show_git_code_version_not_app_version(self):
        expected = self._git_head()
        health = self.client.get("/api/health").json()
        self.assertEqual(health["code_version"], expected[:7])
        self.assertEqual(health["version"], expected[:7])
        self.assertEqual(health["code_version_full"], expected)
        self.assertEqual(health["code_version_source"], "git")
        self.assertTrue(health["code_version_url"].endswith("/commit/" + expected))
        self.assertEqual(health["app_version"], DEFAULT_VERSION)
        self.assertEqual(health["app_version_code"], DEFAULT_CODE)
        self.assertNotEqual(health["version"], health["app_version"])
        self.assertEqual(app.openapi()["info"]["version"], expected[:7])

        overview = self.client.get("/admin/api/overview", headers=self.h).json()
        cfg = overview["config"]
        self.assertEqual(cfg["code_version"], expected[:7])
        self.assertEqual(cfg["code_version_full"], expected)
        self.assertEqual(cfg["app_version"], DEFAULT_VERSION)
        self.assertEqual(cfg["app_version_code"], DEFAULT_CODE)

        settings_service.update({"app_version": CUSTOM_VERSION, "app_version_code": CUSTOM_CODE})
        health = self.client.get("/api/health").json()
        self.assertEqual(health["code_version"], expected[:7])
        self.assertEqual(health["app_version"], CUSTOM_VERSION)
        overview = self.client.get("/admin/api/overview", headers=self.h).json()
        self.assertEqual(overview["config"]["code_version"], expected[:7])
        self.assertEqual(overview["config"]["app_version"], CUSTOM_VERSION)

    def test_frontend_version_badge_reads_code_version(self):
        js = self.client.get("/static/assets/app.js").text
        self.assertIn("d.code_version || d.version", js)
        self.assertIn("GitHub 代码版本", js)
        self.assertIn("模拟 App 版本", js)
        start = js.index("function refreshVersion()")
        end = js.index("function submitLogin", start)
        block = js[start:end]
        self.assertIn("d.code_version", block)
        self.assertNotIn("d.app_version", block)
        page = self.client.get("/").text
        self.assertIn('title="GitHub 代码版本"', page)

    def test_code_version_resolver_fallbacks_and_override(self):
        expected = self._git_head()
        self.assertEqual(read_git_revision(), expected)
        self.assertEqual(code_version(), expected[:7])
        with tempfile.TemporaryDirectory(prefix="no-git-") as tmp:
            self.assertEqual(code_version_info(tmp)["version"], "unknown")
        with patch.dict(os.environ, {"TVK_CODE_VERSION": "v1.2.3-test"}):
            info = code_version_info()
            self.assertEqual(info["version"], "v1.2.3-test")
            self.assertEqual(info["source"], "env")
        with patch.dict(os.environ, {"TVK_CODE_VERSION": expected}):
            self.assertEqual(code_version(), expected[:7])


class AppVersionSettings(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)
        login = cls.client.post("/admin/api/login",
                                json={"username": "admin", "password": "admin888"}).json()
        cls.h = {"Authorization": "Bearer " + login["token"]}

    def setUp(self):
        db.execute("DELETE FROM service_settings WHERE key NOT IN ('initialized','audit_legacy_imported')")

    def tearDown(self):
        db.execute("DELETE FROM service_settings WHERE key NOT IN ('initialized','audit_legacy_imported')")

    def _items(self, data):
        return {item["key"]: item for group in data["groups"] for item in group["items"]}

    def test_settings_group_defaults_and_effective_values(self):
        data = self.client.get("/admin/api/system-settings", headers=self.h).json()
        group = next(g for g in data["groups"] if g["name"] == "应用版本")
        self.assertEqual([item["key"] for item in group["items"]], ["app_version", "app_version_code"])
        items = self._items(data)
        self.assertEqual(items["app_version"]["value"], DEFAULT_VERSION)
        self.assertEqual(items["app_version"]["default"], DEFAULT_VERSION)
        self.assertEqual(items["app_version"]["source"], "env")
        self.assertEqual(items["app_version_code"]["value"], DEFAULT_CODE)
        self.assertEqual(items["app_version_code"]["default"], DEFAULT_CODE)
        self.assertEqual(data["effective"]["app_version"], DEFAULT_VERSION)
        self.assertEqual(data["effective"]["app_version_code"], DEFAULT_CODE)
        self.assertEqual(self.client.get("/api/v1/play/definitions").json()["app_ver"], DEFAULT_VERSION)

    def test_update_validation_reset_and_derived_values(self):
        saved = self.client.patch("/admin/api/system-settings", headers=self.h, json={"values": {
            "app_version": CUSTOM_VERSION, "app_version_code": CUSTOM_CODE}})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["restart"], [])
        items = self._items(saved.json())
        self.assertEqual(items["app_version"]["value"], CUSTOM_VERSION)
        self.assertEqual(items["app_version"]["source"], "override")
        self.assertEqual(items["app_version_code"]["value"], CUSTOM_CODE)
        self.assertEqual(settings_service.app_version(), CUSTOM_VERSION)
        self.assertEqual(settings_service.app_version_code(), CUSTOM_CODE)
        self.assertEqual(self.client.get("/api/v1/play/definitions").json()["app_ver"], CUSTOM_VERSION)
        self.assertEqual(self.client.get("/api/v1/play/definitions").json()["app_version_code"], CUSTOM_CODE)
        self.assertEqual(accounts.export_bundle()["app_version"], CUSTOM_CODE)

        # 整批校验：任何非法值都不能留下部分更新。
        for values in (
            {"app_version": "", "app_version_code": CUSTOM_CODE},
            {"app_version": "9.04", "app_version_code": CUSTOM_CODE},
            {"app_version": "9.04.90.32548\r\nX-Test: 1", "app_version_code": CUSTOM_CODE},
            {"app_version": "not-a-version", "app_version_code": CUSTOM_CODE},
            {"app_version": "1.2.3.4.5.6", "app_version_code": CUSTOM_CODE},
            {"app_version": CUSTOM_VERSION, "app_version_code": "abc"},
            {"app_version": CUSTOM_VERSION, "app_version_code": "1234567890123"},
            {"app_version": CUSTOM_VERSION, "app_version_code": "-1"},
            {"app_version": 123, "app_version_code": CUSTOM_CODE},
        ):
            with self.subTest(values=values):
                bad = self.client.patch("/admin/api/system-settings", headers=self.h,
                                        json={"values": values})
                self.assertEqual(bad.status_code, 400, bad.text)
                self.assertEqual(settings_service.app_version(), CUSTOM_VERSION)
                self.assertEqual(settings_service.app_version_code(), CUSTOM_CODE)

        reset = self.client.post("/admin/api/system-settings/reset", headers=self.h,
                                 json={"keys": ["app_version", "app_version_code"]})
        self.assertEqual(reset.status_code, 200, reset.text)
        items = self._items(reset.json())
        self.assertEqual(items["app_version"]["value"], DEFAULT_VERSION)
        self.assertEqual(items["app_version"]["source"], "env")
        self.assertEqual(items["app_version_code"]["value"], DEFAULT_CODE)
        self.assertEqual(items["app_version_code"]["source"], "env")
        self.assertEqual(self.client.get("/api/v1/play/definitions").json()["app_ver"], DEFAULT_VERSION)


class AppVersionParameters(unittest.TestCase):
    def setUp(self):
        db.execute("DELETE FROM service_settings WHERE key NOT IN ('initialized','audit_legacy_imported')")

    def tearDown(self):
        db.execute("DELETE FROM service_settings WHERE key NOT IN ('initialized','audit_legacy_imported')")

    def test_ckey42_embeds_runtime_app_version_and_reset_restores_default(self):
        ts = 1790000000
        seed = 123
        default_key = ckey.make_ckey(GUID, VID, "10303", encrypt_ver="4.2", ts=ts, seed=seed)
        self.assertEqual(ckey._verify42(default_key, ttl=0)["ckey_version"], DEFAULT_VERSION)
        settings_service.update({"app_version": CUSTOM_VERSION})
        custom_key = ckey.make_ckey(GUID, VID, "10303", encrypt_ver="4.2", ts=ts, seed=seed)
        self.assertEqual(ckey._verify42(custom_key, ttl=0)["ckey_version"], CUSTOM_VERSION)
        self.assertNotEqual(custom_key, default_key)
        settings_service.reset(["app_version"])
        restored = ckey.make_ckey(GUID, VID, "10303", encrypt_ver="4.2", ts=ts, seed=seed)
        self.assertEqual(restored, default_key)
        self.assertEqual(ckey._verify42(restored, ttl=0)["ckey_version"], DEFAULT_VERSION)

    def test_vinfo_phone_uses_same_version_for_request_and_ckey(self):
        settings_service.update({"app_version": CUSTOM_VERSION, "app_version_code": CUSTOM_CODE})
        params = vinfo_phone.build_params(VID)
        self.assertEqual(params["appVer"], CUSTOM_VERSION)
        captured = {}
        with patch.object(vinfo_phone.upstream, "async_client", return_value=_CaptureClient(captured)):
            asyncio.run(vinfo_phone.getvinfo_phone(
                VID, "sd", platform="10303", sdtfrom="v5000", encrypt_ver="4.2", guid=GUID))
        self.assertEqual(captured["data"]["appVer"], CUSTOM_VERSION)
        self.assertTrue(captured["data"]["cKey"].startswith("--01"))
        self.assertEqual(ckey._verify42(captured["data"]["cKey"], ttl=0)["ckey_version"], CUSTOM_VERSION)

    def test_gateway_ckey_passes_runtime_version(self):
        settings_service.update({"app_version": CUSTOM_VERSION})
        captured = {}
        original = ckey.make_ckey

        def spy(*args, **kwargs):
            captured.update(kwargs)
            return original(*args, **kwargs)

        with patch.object(ckey, "make_ckey", side_effect=spy):
            key = gateway._ckey_for({"guid": GUID, "uin": "10001"}, VID,
                                    {"guid": GUID, "platform": "10303"})
        self.assertEqual(captured["app_ver"], CUSTOM_VERSION)
        self.assertEqual(ckey._verify42(key, ttl=0)["ckey_version"], CUSTOM_VERSION)

    def test_admin_ckey_endpoint_uses_runtime_version_for_42(self):
        client = TestClient(app)
        login = client.post("/admin/api/login",
                            json={"username": "admin", "password": "admin888"}).json()
        headers = {"Authorization": "Bearer " + login["token"]}
        settings_service.update({"app_version": CUSTOM_VERSION})
        res = client.post("/admin/api/ckey", headers=headers,
                          json={"guid": GUID, "vid": VID, "platform": "10303", "encrypt_ver": "4.2"})
        self.assertEqual(res.status_code, 200, res.text)
        data = res.json()
        self.assertEqual(data["app_version"], CUSTOM_VERSION)
        self.assertTrue(data["ckey"].startswith("--01"))
        self.assertEqual(ckey._verify42(data["ckey"], ttl=0)["ckey_version"], CUSTOM_VERSION)

    def test_login_headers_and_signed_uskey_follow_runtime_version(self):
        settings_service.update({"app_version": CUSTOM_VERSION, "app_version_code": CUSTOM_CODE})
        qimei = "b" * 36
        dev = {"guid": GUID, "devid": "dev_" + GUID[:12], "qimei36": qimei}
        self.assertEqual(tvlogin.build_headers(dev)["app-ver"], CUSTOM_VERSION)
        head = applogin.pb_decode(applogin.KMM_REQUEST_HEAD,
                                  applogin.build_request_head(platform=4, func="Login", device=dev))
        info = head["version_info"]
        self.assertEqual(info["version_name"], CUSTOM_VERSION)
        self.assertEqual(info["version_code"], CUSTOM_CODE)
        self.assertEqual(info["channel_id"], CUSTOM_CODE)

        env = {"USKEY_FIXED_TIME_MS": "1790000000123", "USKEY_FIXED_RAND": "1234567"}
        with patch.dict(os.environ, env, clear=False):
            os.environ.pop("TVK_PHONE_USKEY", None)
            custom = phone_login._sms_headers("13800138010", dev)
            expected_custom_uk = uskey.make_uskey(
                device_hex36=qimei, business_info=custom["Uniqueid"], app_version=CUSTOM_VERSION)
        self.assertIn(f"app_ver={CUSTOM_VERSION};", custom["Cookie"])
        self.assertIn(f"ua_vversion_name/{CUSTOM_VERSION} ", custom["User-Agent"])
        settings_service.reset(["app_version"])
        with patch.dict(os.environ, env, clear=False):
            os.environ.pop("TVK_PHONE_USKEY", None)
            default = phone_login._sms_headers("13800138010", dev)
        self.assertIn(f"app_ver={DEFAULT_VERSION};", default["Cookie"])
        self.assertNotEqual(custom["Uk"], default["Uk"])
        self.assertEqual(custom["Uk"], expected_custom_uk)

    def test_vinfo_live_and_tvlogin_use_runtime_version(self):
        settings_service.update({"app_version": CUSTOM_VERSION, "app_version_code": CUSTOM_CODE})
        captured = {}
        with patch.object(vinfo_live.upstream, "async_client", return_value=_CaptureClient(captured)):
            asyncio.run(vinfo_live.getinfo(VID))
        self.assertEqual(captured["params"]["appVer"], CUSTOM_VERSION)
        captured = {}
        with patch.object(tvlogin.upstream, "async_client", return_value=_CaptureClient(captured)):
            asyncio.run(tvlogin.getvinfo_live(VID, "hd", "TOKEN", GUID))
        self.assertEqual(captured["params"]["appVer"], CUSTOM_VERSION)
        self.assertEqual(captured["headers"]["app-ver"], CUSTOM_CODE)


if __name__ == "__main__":
    unittest.main(verbosity=2)
