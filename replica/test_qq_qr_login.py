"""手机 QQ 扫码登录（ptlogin2 直连）回归：协议解析 + 入池去重。

`pytest replica/test_qq_qr_login.py`

单位测试不访问腾讯：出码/轮询用假 httpx 响应，只验证协议解析与落库语义；
真实扫码请用后台「扫码登录 → 手机 QQ 扫码」页（会打到腾讯 ptlogin2）。
"""
import os
import tempfile
import unittest
from unittest.mock import patch

_TMP = tempfile.TemporaryDirectory(prefix="tvk-qqqr-")
os.environ["TVK_DB"] = os.path.join(_TMP.name, "test.db")
os.environ["TVK_QIMEI_LOCAL"] = "1"
os.environ["TVK_KEEPALIVE"] = "0"
os.environ.pop("TVK_REDIS_URL", None)

from server import accounts, db, identity, qq_qr_login  # noqa: E402

db.init_db(seed=False)

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


class _Cookies(dict):
    pass


class _FakeResp:
    def __init__(self, status_code=200, content=b"", text=None, headers=None,
                 cookies=None, url=""):
        self.status_code = status_code
        self.content = content
        self.text = text if text is not None else content.decode("utf-8", "replace")
        self.headers = headers or {}
        self.url = url


class _FakeClient:
    def __init__(self, resp, cookies=None):
        self._resp = resp
        self.cookies = _Cookies(cookies or {})

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def close(self):
        return None

    def get(self, *args, **kwargs):
        return self._resp


def _client(resp, cookies=None):
    return lambda *a, **k: _FakeClient(resp, cookies)


class _SeqClient(_FakeClient):
    """按顺序返回不同响应（poll 一次、后面是取码跳转）。"""

    def __init__(self, responses, cookies=None):
        super().__init__(responses[0], cookies)
        self._responses = list(responses)

    def get(self, *args, **kwargs):
        if len(self._responses) > 1:
            return self._responses.pop(0)
        return self._responses[0]


M_AUTHORIZE_HTML = (
    '<script>var src = "https://xui.ptlogin2.qq.com/cgi-bin/xlogin?appid=716027609'
    '&pt_3rd_aid=101795054&daid=381&s_url=http%3A%2F%2Fconnect.qq.com'
    '&redirect_uri=auth%3A%2F%2Ftauth.qq.com%2F&client_id=101795054'
    '&response_type=code&sign=abc&time=1&loginty=6";</script>'
)


def _start_client(show_resp=None, cookies=None):
    """m_authorize → xlogin → ptqrshow 三次请求（每次 new Client 都复用同一组响应）。"""
    def factory(*_a, **_k):
        return _SeqClient([
            _FakeResp(text=M_AUTHORIZE_HTML),
            _FakeResp(text="<html>xlogin</html>"),
            show_resp or _FakeResp(content=PNG),
        ], cookies if cookies is not None else {"qrsig": "s" * 64})
    return factory


class Protocol(unittest.TestCase):
    def test_hash33_stable_and_bounded(self):
        self.assertEqual(qq_qr_login.hash33(""), 0)
        self.assertEqual(qq_qr_login.hash33("a"), ord("a"))
        self.assertEqual(qq_qr_login.hash33("abc"), qq_qr_login.hash33("abc"))
        self.assertLessEqual(qq_qr_login.hash33("x" * 64), 0x7FFFFFFF)

    def test_code_from_url_shapes(self):
        f = qq_qr_login._code_from_url
        self.assertEqual(f("https://graph.qq.com/oauth2.0/authorize?response_type=code"
                           "&client_id=101795054&code=ABC123&state=s"), "ABC123")
        self.assertEqual(f("http://auth//tauth.qq.com/?code=ZZZ&ret=0"), "ZZZ")
        self.assertEqual(f("https://connect.qq.com/#code=HASHVAL"), "HASHVAL")
        self.assertEqual(f("https://connect.qq.com/"), "")
        self.assertEqual(f(""), "")

    def test_start_returns_tencent_qr_and_keeps_qrsig_server_side(self):
        with patch.object(qq_qr_login.httpx, "Client", _start_client()):
            sess = qq_qr_login.start()
        self.assertTrue(sess["qr_image"].startswith("data:image/png;base64,"))
        self.assertEqual(sess["state"], "pending")
        self.assertEqual(sess["expire_in"], 180)
        self.assertEqual(sess["mode"], "qq-real")
        self.assertNotIn("qrsig", sess)

    def test_poll_switches_proxy_and_preserves_session_cookies(self):
        from server import settings_service

        with patch.object(qq_qr_login.httpx, "Client", _start_client()):
            sid = qq_qr_login.start()["id"]
        previous = qq_qr_login._SESSIONS[sid]["client"]
        replacement = _FakeClient(_FakeResp(text="ptuiCB('66','0','','0','等待扫码','')"))
        try:
            settings_service.update({"upstream_proxy": "http://127.0.0.1:7890"})
            with patch.object(qq_qr_login.httpx, "Client", return_value=replacement) as factory, \
                 patch.object(previous, "close") as close:
                result = qq_qr_login.poll(sid)
            self.assertEqual(result["state"], "pending")
            self.assertEqual(factory.call_args.kwargs["proxy"], "http://127.0.0.1:7890")
            self.assertEqual(factory.call_args.kwargs["cookies"], previous.cookies)
            close.assert_called_once()
            self.assertIs(qq_qr_login._SESSIONS[sid]["client"], replacement)
        finally:
            settings_service.reset(["upstream_proxy"])
            qq_qr_login._SESSIONS.pop(sid, None)

    def test_prepare_carries_openlogin_data(self):
        """轮询必须带 `pt_openlogin_data`（xlogin 整串参数）+ `u1=connect.qq.com`。

        少了它，手机 QQ 扫完只会提示「请求的应用不存在」——这是实际踩过的坑。
        """
        with patch.object(qq_qr_login.httpx, "Client", _start_client()):
            sess = qq_qr_login.start()["id"]
        store = qq_qr_login._SESSIONS[sess]
        params = qq_qr_login._poll_params(store)
        self.assertEqual(params["u1"], "http://connect.qq.com")
        self.assertIn("redirect_uri=auth%3A%2F%2Ftauth.qq.com%2F", params["pt_openlogin_data"])
        self.assertIn("response_type=code", params["pt_openlogin_data"])
        self.assertIn("client_id=101795054", params["pt_openlogin_data"])
        self.assertEqual(params["pt_3rd_aid"], "101795054")
        self.assertEqual(params["aid"], "716027609")
        self.assertEqual(int(params["ptqrtoken"]), qq_qr_login.hash33(store["qrsig"]))

    def test_show_params_match_official_page(self):
        info = {"u1": "http://connect.qq.com"}
        p = qq_qr_login._show_params(info)
        self.assertEqual((p["s"], p["e"], p["type"]), ("8", "0", "0"))
        self.assertEqual(p["appid"], "716027609")
        self.assertEqual(p["daid"], "381")
        self.assertEqual(p["pt_3rd_aid"], "101795054")
        self.assertEqual(p["u1"], "http://connect.qq.com")

    def test_prepare_raises_without_src(self):
        with patch.object(qq_qr_login.httpx, "Client", _client(_FakeResp(text="<html>no src</html>"))):
            with self.assertRaises(RuntimeError) as ctx:
                qq_qr_login.start()
        self.assertIn("跳转地址", str(ctx.exception))

    def test_start_raises_when_tencent_rejects(self):
        with patch.object(qq_qr_login.httpx, "Client",
                          _start_client(_FakeResp(status_code=403, content=b""), {"qrsig": ""})):
            with self.assertRaises(RuntimeError) as ctx:
                qq_qr_login.start()
        self.assertIn("403", str(ctx.exception))

    def test_poll_state_machine_and_code_is_not_exposed(self):
        with patch.object(qq_qr_login.httpx, "Client", _start_client()):
            sid = qq_qr_login.start()["id"]

        def _poll(body_text):
            # 轮询复用会话里的 client，这里换成返回指定 ptuiCB 的假 client
            qq_qr_login._SESSIONS[sid]["client"] = _FakeClient(_FakeResp(text=body_text))
            return qq_qr_login.poll(sid)

        st = _poll("ptuiCB('66','0','','0','二维码未失效。', '')")
        self.assertEqual(st["state"], "pending")

        st = _poll("ptuiCB('67','0','','0','已扫描，等待您确认登录。', '')")
        self.assertEqual(st["state"], "scanned")

        url = ("https://openmobile.qq.com/oauth2.0/m_authorize?response_type=code"
               "&client_id=101795054&code=THE_CODE")
        st = _poll(f"ptuiCB('0','0','{url}','0','登录成功！', '测试昵称')")
        self.assertEqual(st["state"], "confirmed")
        self.assertTrue(st["has_code"])
        self.assertEqual(st["nick"], "测试昵称")
        self.assertNotIn("code", st)
        self.assertNotIn("qrsig", st)

        # code 只能取一次
        self.assertEqual(qq_qr_login.take_code(sid), "THE_CODE")
        self.assertEqual(qq_qr_login.take_code(sid), "")

        # 已确认的会话不再回退状态
        st = _poll("ptuiCB('65','0','','0','二维码已失效。', '')")
        self.assertEqual(st["state"], "confirmed")

    def test_expired_qr(self):
        with patch.object(qq_qr_login.httpx, "Client", _start_client(None, {"qrsig": "e" * 64})):
            sid = qq_qr_login.start()["id"]
        qq_qr_login._SESSIONS[sid]["client"] = _FakeClient(
            _FakeResp(text="ptuiCB('65','0','','0','二维码已失效。', '')"))
        st = qq_qr_login.poll(sid)
        self.assertEqual(st["state"], "expired")

    def test_code_resolved_by_following_redirects(self):
        """ptuiCB 给的是 check_sig，要跟一跳 302 才能从 Location 里拿到 code。"""
        with patch.object(qq_qr_login.httpx, "Client", _start_client(None, {"qrsig": "r" * 64})):
            sid = qq_qr_login.start()["id"]

        poll_body = ("ptuiCB('0','0','https://ptlogin2.qq.com/check_sig?uin=1&s_url=x',"
                     "'0','登录成功！', '昵称')")
        qq_qr_login._SESSIONS[sid]["client"] = _FakeClient(_FakeResp(text=poll_body))
        with patch.object(qq_qr_login, "_resolve_code",
                          return_value=("CODE_FROM_REDIRECT", [["hop0", 302]])):
            st = qq_qr_login.poll(sid)
        self.assertEqual(st["state"], "confirmed")
        self.assertEqual(qq_qr_login.take_code(sid), "CODE_FROM_REDIRECT")

    def test_code_not_found_marks_failed_with_trace(self):
        with patch.object(qq_qr_login.httpx, "Client", _start_client(None, {"qrsig": "f" * 64})):
            sid = qq_qr_login.start()["id"]
        poll_body = ("ptuiCB('0','0','https://ptlogin2.qq.com/check_sig?uin=1',"
                     "'0','登录成功！', '昵称')")
        qq_qr_login._SESSIONS[sid]["client"] = _SeqClient([
            _FakeResp(text=poll_body),
            _FakeResp(status_code=200, text="<html>no code</html>"),
        ])
        st = qq_qr_login.poll(sid)
        self.assertEqual(st["state"], "failed")
        self.assertTrue(st["error"])
        self.assertTrue(st.get("trace"))

    def test_resolve_code_walks_http_hops(self):
        """_resolve_code：check_sig → 302(m_authorize) → 302(auth://…?code=) → 取码。"""
        from unittest.mock import MagicMock

        client = MagicMock()
        client.get.side_effect = [
            _FakeResp(status_code=302, headers={"location": "https://openmobile.qq.com/oauth2.0/m_authorize?x=1"}),
            _FakeResp(status_code=302, headers={"location": "auth://tauth.qq.com/?code=ABC123DEF&ret=0"}),
        ]
        code, trace = qq_qr_login._resolve_code({"client": client},
                                               "https://ptlogin2.qq.com/check_sig?uin=1")
        self.assertEqual(code, "ABC123DEF")
        self.assertTrue(any("location" in str(item[0]) for item in trace))
        self.assertNotIn("ABC123DEF", str(trace), "trace 里不能出现完整 code")

    def test_resolve_code_reports_trace_when_not_found(self):
        from unittest.mock import MagicMock

        client = MagicMock()
        client.get.return_value = _FakeResp(status_code=200, text="<html>没有 code</html>")
        code, trace = qq_qr_login._resolve_code({"client": client},
                                               "https://ptlogin2.qq.com/check_sig?uin=1")
        self.assertEqual(code, "")
        self.assertTrue(trace)


class Register(unittest.TestCase):
    def setUp(self):
        db.execute("DELETE FROM accounts")

    def _login_payload(self, **over):
        data = {
            "vuid": 160000001,
            "vusession": "S" * 118,
            "vurefresh": "R" * 64,
            "vusession_expire_timestamp": db.now() + 7200,
            "third_info": {"open_id": "6D25376B9CCF5B84BA6251A258A6A1D7"},
            "user_info": {"user_nick": "扫码昵称", "user_head": "https://tvpic.gtimg.cn/x.png"},
            "fvip_info": {"role": 1},
        }
        data.update(over)
        return data

    def test_register_writes_full_credential_and_identity(self):
        from server.routers.qrlogin import _register_qq_qr_account

        aid, msg = _register_qq_qr_account(self._login_payload())
        self.assertIsNotNone(aid, msg)
        row = accounts.get(aid)
        self.assertEqual(row["vusession"], "S" * 118)
        self.assertEqual(row["vurefresh"], "R" * 64)
        self.assertEqual(row["access_token"], "S" * 118)
        self.assertEqual(row["login_type"], 1)
        self.assertEqual(row["vip_type"], 1)
        self.assertEqual(row["nick"], "扫码昵称")
        self.assertEqual(row["source"], "qr-qq-real")
        self.assertGreater(row["expire_at"], db.now())
        self.assertTrue(identity.get(row["guid"]), "设备身份必须落库（取流/ckey 要用）")
        self.assertTrue(accounts.is_real_credential(row), "vurefresh 形态必须被识别为真实凭证")

    def test_rescan_overwrites_same_account_instead_of_duplicating(self):
        from server.routers.qrlogin import _register_qq_qr_account

        aid, _ = _register_qq_qr_account(self._login_payload())
        aid2, msg2 = _register_qq_qr_account(self._login_payload(
            vusession="T" * 118, vurefresh="U" * 64))
        self.assertEqual(aid2, aid, "同一个 vuid 重扫应覆盖原账号")
        self.assertEqual(db.row("SELECT COUNT(*) c FROM accounts")["c"], 1)
        row = accounts.get(aid)
        self.assertEqual(row["vusession"], "T" * 118)
        self.assertEqual(row["vurefresh"], "U" * 64)
        self.assertIn("更新", msg2)

    def test_missing_vusession_is_rejected(self):
        from server.routers.qrlogin import _register_qq_qr_account

        aid, msg = _register_qq_qr_account(self._login_payload(vusession=""))
        self.assertIsNone(aid)
        self.assertIn("vusession", msg)


if __name__ == "__main__":
    unittest.main(verbosity=2)
