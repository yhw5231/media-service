"""长期换票（Account/Refresh）形状与顺序的回归。

App 的 `protocol.vb.pb.kmm.RefreshRequest` 只有两个字段：`req`(bytes) + `version`(int)，
真正的刷新内容（`RefreshTokenRequest`，`login_token_list[].refresh_value` = 长期票）序列化后
塞进 `req`。复刻端历史上发的是平铺的 vuid/vusession/vurefresh，能"趁热"续上，但会话变旧就
被拒（1110001）。所以现在先试 App 形状，再退回平铺结构。

`pytest replica/test_longterm_refresh.py`
"""
import os
import tempfile
import unittest
from unittest.mock import patch

_TMP = tempfile.TemporaryDirectory(prefix="tvk-lt-")
os.environ["TVK_DB"] = os.path.join(_TMP.name, "test.db")
os.environ["TVK_QIMEI_LOCAL"] = "1"
os.environ["TVK_KEEPALIVE"] = "0"
os.environ.pop("TVK_REDIS_URL", None)

from server import accounts, applogin, db, proto  # noqa: E402

db.init_db(seed=False)

ROW = {
    "id": 1, "uin": "160134033", "vuserid": "160134033",
    "guid": "d3fa514acc6d13aa03729fedeca5a3e4", "devid": "dev_d3fa514acc6d",
    "device_model": "Pixel 8", "qimei": "924413198024891bc914c48d10001951ab1c",
    "vusession": "S" * 164, "vurefresh": "R" * 66,
}


def _first(value):
    """proto.decode 对 repeated 字段只返回单个 dict（解码器限制），测试里兼容两种形态。"""
    return value[0] if isinstance(value, list) else value


def _refresh_resp() -> bytes:
    return applogin.pb_encode(applogin.KMM_LOGIN_RESP, {
        "vuid": 160134033, "vusession": "NEW" + "S" * 161, "vurefresh": "R" * 66,
        "vusession_expire_timestamp": db.now() + 7200,
    })


class Shapes(unittest.TestCase):
    def test_wrapped_body_is_refresh_request_envelope(self):
        body = accounts._wrapped_refresh_body(ROW, 4)
        outer = accounts._pb_parse(body)
        self.assertIn(1, outer)          # req (bytes)
        self.assertIsInstance(outer[1], bytes)
        self.assertEqual(outer.get(2), 1)  # version
        inner = proto.decode(proto.REFRESH_REQUEST, outer[1])
        self.assertEqual(inner["refreshtype_mask"], 3)
        self.assertTrue(inner["user_quick_login"])
        self.assertEqual(inner["source"], 1)          # SOURCE_QUICK_LOGIN
        tok = _first(inner["login_token_list"])
        self.assertEqual(tok["token_key_type"], 4)
        self.assertEqual(tok["refresh_value"], "R" * 66)
        self.assertEqual(tok["token_uin"], 160134033)
        self.assertEqual(inner["dev_info"]["guid"], ROW["guid"])
        # 注意：RefreshRequest 里**不能**放 sign_info（服务端会 Unmarshal 失败，docs/45）
        self.assertNotIn("sign_info", inner)

    def test_raw_body_keeps_legacy_shape(self):
        body, name = accounts._refresh_request_body(ROW)
        self.assertEqual(name, "raw")
        d = accounts._pb_parse(body)
        self.assertEqual(d.get(1), 160134033)
        self.assertEqual(d.get(2), ("S" * 164).encode())
        self.assertEqual(d.get(3), ("R" * 66).encode())

    def test_try_order_prefers_simple_raw(self):
        """实测（docs/45）：活会话下只有"平铺且不带 sign_info"的结构成功 —— 先试它。"""
        calls = []

        def fake_post(head, body):
            calls.append(body)
            if len(calls) == 1:
                return {"status": 200, "content": _refresh_resp(), "ret": "", "err": ""}
            return {"status": 200, "content": b"", "ret": "1110001", "err": "登录态异常"}

        with patch.object(accounts, "_post_refresh", fake_post):
            got = accounts._try_refresh_requests(ROW)
        self.assertTrue(got["ok"])
        self.assertEqual(got["via"], "raw")
        self.assertEqual(len(calls), 1, "第一次成功就不该再试其它形状")
        self.assertNotIn(5, accounts._pb_parse(calls[0]),
                         "raw 结构不能带字段 5（sign_info）——服务端会 Unmarshal 失败")

    def test_raw_with_sign_info_is_rejected(self):
        """带 sign_info(5) 会被服务端判 wire 类型不匹配：ret=1 Unmarshal，绝不能出现在请求里。"""
        body, _ = accounts._refresh_request_body(ROW)
        self.assertEqual(sorted(accounts._pb_parse(body).keys()), [1, 2, 3])

    def test_longterm_only_attempt_can_succeed(self):
        """raw 也失败时，只带 vurefresh 的长期票形状仍有机会成功（远期恢复）。"""
        calls = []

        def fake_post(head, body):
            calls.append(body)
            if len(calls) < 3:
                return {"status": 200, "content": b"", "ret": "1110001", "err": "登录态异常"}
            return {"status": 200, "content": _refresh_resp(), "ret": "", "err": ""}

        with patch.object(accounts, "_post_refresh", fake_post):
            got = accounts._try_refresh_requests(ROW)
        self.assertTrue(got["ok"])
        self.assertEqual(got["via"], "wrapped-rt:4", got)
        inner = proto.decode(proto.REFRESH_REQUEST, accounts._pb_parse(calls[2])[1])
        self.assertNotIn("token_value", _first(inner["login_token_list"]),
                         "长期票形状不该依赖 vsession")

    def test_all_rejected_is_upstream_failure(self):
        with patch.object(accounts, "_post_refresh",
                          lambda h, b: {"status": 200, "content": b"", "ret": "1110001", "err": "x"}):
            got = accounts._try_refresh_requests(ROW)
        self.assertFalse(got["ok"])
        self.assertEqual(got["kind"], "upstream")
        self.assertIn("1110001", got["error"])

    def test_all_network_errors_is_transient(self):
        with patch.object(accounts, "_post_refresh",
                          lambda h, b: {"network": True, "error": "ConnectTimeout"}):
            got = accounts._try_refresh_requests(ROW)
        self.assertFalse(got["ok"])
        self.assertEqual(got["kind"], "network")


class Persist(unittest.TestCase):
    def setUp(self):
        db.execute("DELETE FROM accounts")
        self.aid = db.execute(
            "INSERT INTO accounts(source,login_type,uin,nick,access_token,refresh_token,"
            "vusession,vurefresh,expire_at,refresh_expire_at,guid,devid,device_model,platform,"
            "sdtfrom,qimei,status,health,created_at)"
            " VALUES('test',1,'160134033','t',?,?,?,?,?,?,?,?,?,?,?,?,1,100,?)",
            ("S" * 164, "R" * 66, "S" * 164, "R" * 66, db.now() - 10,
             db.now() + 86400, ROW["guid"], ROW["devid"], "Pixel 8", "10201", "v1010",
             ROW["qimei"], db.now()))

    def test_refresh_writes_via_and_new_session(self):
        with patch.object(accounts, "_post_refresh",
                          lambda h, b: {"status": 200, "content": _refresh_resp(), "ret": "", "err": ""}):
            got = accounts.refresh_real(accounts.get(self.aid))
        self.assertTrue(got["ok"], got)
        self.assertEqual(got["via"], "raw")
        row = accounts.get(self.aid)
        self.assertTrue(row["vusession"].startswith("NEW"))
        self.assertEqual(row["access_token"], row["vusession"])
        self.assertIsNotNone(row["last_refresh_at"])
        self.assertEqual(row["last_error"], "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
