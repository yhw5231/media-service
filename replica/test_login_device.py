"""登录设备身份回归：RequestHead.device_info + sign_info.qimei36 + Refresh 也带设备。

背景（本轮定位）：只做 `code → Account/Login` 不带设备信息时，上游把这当成"换票"，
**账号的「登录设备管理」里不会新增设备**。真实客户端每个请求的 RequestHead 都带
`device_info{device_id, device_model, guid, qimei, …}`，登录 body 还带 `sign_info.qimei36`。

`pytest replica/test_login_device.py`
"""
import base64
import json
import os
import tempfile
import unittest
from unittest.mock import patch

_TMP = tempfile.TemporaryDirectory(prefix="tvk-devinfo-")
os.environ["TVK_DB"] = os.path.join(_TMP.name, "test.db")
os.environ["TVK_QIMEI_LOCAL"] = "1"
os.environ["TVK_KEEPALIVE"] = "0"
os.environ.pop("TVK_REDIS_URL", None)

from server import accounts, applogin, db, identity  # noqa: E402

db.init_db(seed=False)

DEV = {
    "guid": "d3fa514acc6d13aa03729fedeca5a3e4",
    "devid": "dev_d3fa514acc6d",
    "model": "Pixel 8",
    "qimei36": "924413198024891bc914c48d10001951ab1c",
}


def _head_from_trans_info(value: str) -> dict:
    raw = json.loads(value)[applogin.TRANSINFO_HEAD_KEY]
    return applogin.pb_decode(applogin.KMM_REQUEST_HEAD, base64.b64decode(raw))


class RequestHead(unittest.TestCase):
    def test_device_info_encoded(self):
        head = applogin.build_request_head(platform=4, func="Login", device=DEV)
        decoded = applogin.pb_decode(applogin.KMM_REQUEST_HEAD, head)
        info = decoded.get("device_info") or {}
        self.assertEqual(info.get("guid"), DEV["guid"])
        self.assertEqual(info.get("device_id"), DEV["devid"])
        self.assertEqual(info.get("qimei"), DEV["qimei36"])
        self.assertEqual(info.get("device_model"), "Pixel 8")
        self.assertEqual(info.get("device_type"), 1)
        self.assertTrue(info.get("manufacturer"))

    def test_head_without_device_stays_clean(self):
        decoded = applogin.pb_decode(
            applogin.KMM_REQUEST_HEAD,
            applogin.build_request_head(platform=4, func="Login"))
        self.assertNotIn("device_info", decoded)

    def test_login_body_carries_qimei36(self):
        captured = {}

        class _Resp:
            status_code = 200
            content = b""
            headers = {}

        class _Client:
            def __init__(self, *a, **k):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def post(self, url, headers=None, content=None, **kw):
                captured["headers"] = headers
                captured["body"] = content
                return _Resp()

        import asyncio

        with patch.object(applogin.httpx, "AsyncClient", _Client):
            asyncio.run(applogin.account_login(third_type=1, code="CODE", device=DEV))
        decoded = applogin.pb_decode(applogin.KMM_LOGIN_REQ, captured["body"])
        self.assertEqual((decoded.get("sign_info") or {}).get("qimei36"), DEV["qimei36"])
        head = _head_from_trans_info(captured["headers"]["trpc-trans-info"])
        self.assertEqual((head.get("device_info") or {}).get("guid"), DEV["guid"])


class RefreshCarriesDevice(unittest.TestCase):
    def setUp(self):
        db.execute("DELETE FROM accounts")
        ident = identity.ensure(owner="login:1:160000099", model="Pixel 8")
        self.row_id = db.execute(
            "INSERT INTO accounts(source,login_type,uin,nick,access_token,refresh_token,"
            "vusession,vurefresh,expire_at,refresh_expire_at,guid,devid,device_model,platform,"
            "sdtfrom,qimei,status,health,created_at)"
            " VALUES('test',1,'160000099','t','S','R','S','R',?,?,?,?,?,?,?,?,1,100,?)",
            (db.now() - 10, db.now() + 86400, ident["guid"], ident["devid"], "Pixel 8",
             "10201", "v1010", ident["qimei36"], db.now()))
        self.row = accounts.get(self.row_id)

    def test_refresh_head_has_device(self):
        captured = {}
        original = applogin.build_request_head

        def spy(*args, **kwargs):
            captured.update(kwargs)
            return original(*args, **kwargs)

        class _Resp:
            status_code = 200
            content = applogin.pb_encode(applogin.KMM_LOGIN_RESP, {
                "vuid": 160000099, "vusession": "NEWSESSION", "vurefresh": "R",
                "vusession_expire_timestamp": db.now() + 7200,
            })
            headers = {}

        class _Client:
            def __init__(self, *a, **k):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def post(self, *a, **k):
                return _Resp()

        with patch.object(applogin, "build_request_head", spy), \
                patch("httpx.Client", _Client):
            got = accounts.refresh_real(self.row)
        self.assertTrue(got.get("ok"), got)
        self.assertEqual(captured.get("device", {}).get("guid"), self.row["guid"])
        self.assertEqual(captured.get("device", {}).get("qimei36"), self.row["qimei"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
