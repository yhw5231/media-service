"""未授权设备闸门回归：识别 → 激活码 → 同局域网列表 → 授权 → 放行。

对应 docs/52 §14（官方客户端只改域名、不带任何凭据的授权流程）。

    cd replica && python test_device_activation.py
"""
from __future__ import annotations

import os
import re
import tempfile
import time
import unittest
from unittest.mock import patch

_TMP = tempfile.TemporaryDirectory(prefix="tvk-device-")
os.environ["TVK_DB"] = os.path.join(_TMP.name, "test.db")
os.environ["TVK_KEEPALIVE"] = "0"
os.environ["TVK_QIMEI_LOCAL"] = "1"
os.environ.pop("TVK_OFFICIAL_OPEN", None)
os.environ.pop("TVK_REDIS_URL", None)

from fastapi.responses import Response  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from starlette.requests import Request  # noqa: E402

from server import access, db, pending  # noqa: E402
from server.main import app  # noqa: E402
from server.routers import official  # noqa: E402

VID = "i0032qxbi2v"
GUID_A = "a" * 32
GUID_B = "b" * 32
GUID_C = "c" * 32
CONSOLE_IP = ("192.168.1.20", 41000)
TV_IP = ("192.168.1.50", 41001)
FAR_IP = ("10.0.0.9", 41002)

CODE_RE = re.compile(r"<activation_code>([A-Z0-9]+)</activation_code>")


async def _fake_vinfo(request, p=None):
    return Response(
        '<?xml version="1.0" encoding="utf-8"?><root><s>o</s><em>0</em><vl><cnt>1</cnt></vl></root>',
        media_type="application/xml",
    )


def _request(path="/getvinfo", client=TV_IP, headers=None):
    scope = {
        "type": "http",
        "method": "POST",
        "path": path,
        "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()],
        "query_string": b"",
        "client": client,
        "server": ("test", 80),
        "scheme": "http",
    }
    return Request(scope)


class Identify(unittest.TestCase):
    """设备号只从官方请求的既有字段里取，不要求客户端改任何东西。"""

    def test_guid_in_form_body(self):
        self.assertEqual(pending.identify(_request(), {"guid": GUID_A}), ("guid", GUID_A))

    def test_install_id_in_path(self):
        req = _request("/qyvide/client/install_abc/getvinfo")
        self.assertEqual(pending.identify(req, {}), ("install", "install_abc"))

    def test_pc_query_in_path_is_not_device(self):
        req = _request("/qyvide/client/otype=xml&vid=1")
        self.assertEqual(pending.identify(req, {}), ("ip", "ip:192.168.1.50"))

    def test_pc_query_guid_in_path(self):
        req = _request(f"/qyvide/client/otype=xml&vid={VID}&guid={GUID_A}")
        self.assertEqual(pending.identify(req, {}), ("guid", GUID_A))

    def test_header_wins_over_body(self):
        req = _request(headers={"X-Device-Id": "dev-1"})
        self.assertEqual(pending.identify(req, {"guid": GUID_A}), ("xdevice", "dev-1"))

    def test_ckey_guid_when_body_has_none(self):
        """没有 body.guid 时，从 cKey 里解出 guid（可解形态）。"""
        from server import ckey_pure

        ckey = ckey_pure.make_ckey_phone(guid=GUID_A, vid=VID, platform="10201", ts=int(time.time()))
        self.assertEqual(pending.identify(_request(), {"cKey": ckey}), ("ckey", GUID_A))

    def test_body_guid_wins_over_ckey(self):
        """body.guid 与 cKey.guid 不一致时以 body 为准（官方服务端也不绑定这两者）。"""
        from server import ckey_pure

        ckey = ckey_pure.make_ckey_phone(guid=GUID_B, vid=VID, platform="10201", ts=int(time.time()))
        self.assertEqual(pending.identify(_request(), {"guid": GUID_A, "cKey": ckey}), ("guid", GUID_A))

    def test_ip_fallback(self):
        self.assertEqual(pending.identify(_request(client=FAR_IP), {}), ("ip", "ip:10.0.0.9"))


class SameLan(unittest.TestCase):
    def test_same_slash24(self):
        self.assertTrue(pending._same_lan("192.168.1.20", "192.168.1.99"))

    def test_different_lan(self):
        self.assertFalse(pending._same_lan("192.168.1.20", "10.0.0.9"))

    def test_loopback_console_means_private_device(self):
        self.assertTrue(pending._same_lan("127.0.0.1", "192.168.1.50"))
        self.assertFalse(pending._same_lan("127.0.0.1", "8.8.8.8"))

    def test_garbage(self):
        self.assertFalse(pending._same_lan("testclient", "192.168.1.5"))


class ActivationFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.console = TestClient(app, client=CONSOLE_IP)
        cls.tv = TestClient(app, client=TV_IP)
        cls.far = TestClient(app, client=FAR_IP)

    def setUp(self):
        for table in ("pending_devices", "parse_records", "app_devices", "app_sessions", "app_users"):
            db.execute(f"DELETE FROM {table}")

    def _auth(self):
        r = self.console.post("/api/v1/app/register", json={"username": "u_test", "password": "pass1234"})
        self.assertEqual(r.status_code, 200, r.text)
        token = r.json()["token"]
        db.execute("UPDATE app_users SET parse_limit=100, parse_used=0 WHERE username='u_test'")
        return {"Authorization": f"Bearer {token}"}

    def _deny_xml(self, guid):
        r = self.tv.post("/getvinfo", data={"vid": VID, "otype": "xml", "guid": guid, "platform": "10303"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("<s>f</s>", r.text)
        self.assertIn("<em>40102</em>", r.text)
        match = CODE_RE.search(r.text)
        self.assertIsNotNone(match, r.text)
        self.assertEqual(len(match.group(1)), 8)
        return match.group(1)

    def test_unauthorized_xml_carries_activation_code(self):
        self._deny_xml(GUID_A)

    def test_unauthorized_json_and_ios_wrapper(self):
        r = self.tv.get("/getvinfo", params={"vid": VID, "otype": "json", "guid": GUID_A})
        self.assertEqual(r.status_code, 401, r.text)
        self.assertEqual(len(r.json()["activation_code"]), 8)

        ios = self.tv.get("/getinfo", params={"vid": VID, "otype": "json", "guid": GUID_A})
        self.assertEqual(ios.status_code, 401, ios.text)
        self.assertTrue(ios.text.startswith("QZOutputJson="), ios.text[:60])
        self.assertIn("activation_code", ios.text)

    def test_same_lan_list_then_authorize_then_play(self):
        auth = self._auth()
        code = self._deny_xml(GUID_A)

        listing = self.console.get("/api/v1/app/pending-devices", headers=auth)
        self.assertEqual(listing.status_code, 200, listing.text)
        items = listing.json()["items"]
        self.assertEqual(len(items), 1, listing.text)
        self.assertTrue(items[0]["same_lan"])
        self.assertEqual(items[0]["code"], code)
        self.assertEqual(items[0]["ip"], "192.168.1.50")
        self.assertEqual(items[0]["source"], "guid")

        bound = self.console.post(f"/api/v1/app/pending-devices/{items[0]['id']}/bind", headers=auth, json={})
        self.assertEqual(bound.status_code, 200, bound.text)

        with patch.object(official, "official_vinfo", _fake_vinfo):
            played = self.tv.post("/getvinfo", data={"vid": VID, "otype": "xml", "guid": GUID_A, "platform": "10303"})
        self.assertEqual(played.status_code, 200, played.text)
        self.assertIn("<s>o</s>", played.text)
        self.assertEqual(db.row("SELECT parse_used FROM app_users WHERE username='u_test'")["parse_used"], 1)

        # 绑定后不再出现在待授权列表
        again = self.console.get("/api/v1/app/pending-devices", headers=auth)
        self.assertEqual(again.json()["items"], [])

    def test_far_client_must_use_code(self):
        auth = self._auth()
        code = self._deny_xml(GUID_B)
        pid = db.row("SELECT id FROM pending_devices WHERE device_id=?", (GUID_B,))["id"]

        # 跨网络：列表看不到，按 id 授权被拒
        self.assertEqual(self.far.get("/api/v1/app/pending-devices", headers=auth).json()["items"], [])
        denied = self.far.post(f"/api/v1/app/pending-devices/{pid}/bind", headers=auth, json={})
        self.assertEqual(denied.status_code, 403, denied.text)
        self.assertIn("局域网", denied.json()["msg"])

        # 激活码可以跨网络
        ok = self.far.post("/api/v1/app/bind", headers=auth, json={"code": code})
        self.assertEqual(ok.status_code, 200, ok.text)

        with patch.object(official, "official_vinfo", _fake_vinfo):
            played = self.tv.post("/getvinfo", data={"vid": VID, "otype": "xml", "guid": GUID_B})
        self.assertEqual(played.status_code, 200, played.text)

    def test_ip_only_device_can_be_authorized(self):
        auth = self._auth()
        r = self.far.post("/getvinfo", data={"vid": VID, "otype": "xml"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("<em>40102</em>", r.text)
        listing = self.far.get("/api/v1/app/pending-devices", headers=auth).json()["items"]
        self.assertEqual(len(listing), 1)
        self.assertEqual(listing[0]["source"], "ip")
        ok = self.far.post(f"/api/v1/app/pending-devices/{listing[0]['id']}/bind", headers=auth, json={})
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertEqual(
            db.row("SELECT device_id FROM app_devices WHERE user_id=(SELECT id FROM app_users WHERE username='u_test')")["device_id"],
            "ip:10.0.0.9",
        )
        with patch.object(official, "official_vinfo", _fake_vinfo):
            played = self.far.post("/getvinfo", data={"vid": VID, "otype": "xml"})
        self.assertEqual(played.status_code, 200, played.text)

    def test_qimei_matches_after_reinstall(self):
        """重装换了 guid，但 QIMEI36 不变 → 仍算同一台设备，直接放行。"""
        auth = self._auth()
        qimei = "f" * 36
        r = self.tv.post("/getvinfo", data={"vid": VID, "otype": "xml", "guid": GUID_A, "qimei": qimei})
        code = CODE_RE.search(r.text).group(1)
        ok = self.console.post("/api/v1/app/bind", headers=auth, json={"code": code})
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertEqual(db.row("SELECT qimei FROM app_devices")["qimei"], qimei)

        with patch.object(official, "official_vinfo", _fake_vinfo):
            played = self.tv.post("/getvinfo", data={"vid": VID, "otype": "xml", "guid": GUID_B, "qimei": qimei})
        self.assertEqual(played.status_code, 200, played.text)
        self.assertIn("<s>o</s>", played.text)

    def test_revoked_device_asks_again(self):
        auth = self._auth()
        code = self._deny_xml(GUID_C)
        ok = self.console.post("/api/v1/app/bind", headers=auth, json={"code": code})
        self.assertEqual(ok.status_code, 200, ok.text)
        db.execute("UPDATE app_devices SET status=0")

        r = self.tv.post("/getvinfo", data={"vid": VID, "otype": "xml", "guid": GUID_C})
        self.assertIn("<em>40102</em>", r.text)
        self.assertIsNotNone(CODE_RE.search(r.text))

    def test_quota_exhausted_is_reported(self):
        auth = self._auth()
        code = self._deny_xml(GUID_A)
        db.execute("UPDATE app_users SET parse_used=parse_limit")
        r = self.console.post("/api/v1/app/bind", headers=auth, json={"code": code})
        self.assertEqual(r.status_code, 403, r.text)
        self.assertIn("配额", r.json()["msg"])

    def test_official_open_still_bypasses(self):
        with patch.object(access, "OFFICIAL_OPEN", True), patch.object(official, "official_vinfo", _fake_vinfo):
            r = self.tv.post("/getvinfo", data={"vid": VID, "otype": "xml", "guid": "d" * 32})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("<s>o</s>", r.text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
