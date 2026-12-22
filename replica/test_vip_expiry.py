"""网关会员有效期回归。只使用临时库和模拟的会员资料。"""
import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

_TMP = tempfile.TemporaryDirectory(prefix="tvk-vip-suite-")
os.environ.update(TVK_DB=str(Path(_TMP.name) / "suite.db"), TVK_KEEPALIVE="0", TVK_QIMEI_LOCAL="1")
os.environ.pop("TVK_REDIS_URL", None)

from server import accounts, db, profile, tvqr, vipinfo
from server.routers import qrlogin, tvlogin
from server.routers.tvlogin import _vip_level


class VipExpiry(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory(prefix="tvk-vip-"))
        self.enterContext(patch.object(db, "DB_PATH", Path(tmp) / "test.db"))
        self.enterContext(patch.object(db, "now", return_value=1_800_000_000))
        db.init_db(seed=False)
        self.end = db.now() + 86400

    def test_parse_expiry(self):
        for value in (None, "", 0, "0"):
            self.assertEqual(accounts.parse_vip_expire_at(value), 0)
        self.assertEqual(accounts.parse_vip_expire_at("1"), 1)
        for value, expected in ((self.end, self.end), (str(self.end), self.end),
                                (self.end * 1000 + 999, self.end),
                                (253_402_271_999_000, 253_402_271_999)):
            self.assertEqual(accounts.parse_vip_expire_at(value), expected)
        for invalid in (True, -1, 99, "bad", 10**15, [], {}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                accounts.parse_vip_expire_at(invalid)

    def test_video_expiry_matches_active_grade_without_sports(self):
        sports = {"vip_bid": 3002, "isBasic": True, "end": 1}
        basic = {"isBasic": True, "end": self.end + 500}
        premium = {"bidtype": 888, "end": self.end}
        def level(*items):
            return _vip_level({"vip_expire": tvqr._vip_expires(list(items))})
        self.assertEqual(level(sports), (0, 0, 0))
        self.assertEqual(level(sports, basic, premium), (2, 1, self.end))
        premium["end"] = db.now() - 1
        self.assertEqual(level(sports, basic, premium), (1, 1, self.end + 500))
        self.assertEqual(level(sports, premium), (0, 0, db.now() - 1))
        self.assertEqual(level({"isBasic": True, "end": 1}, basic), (1, 1, 1))
        self.assertEqual(level({"bidtype": "bad"}, None, basic), (1, 1, self.end + 500))

    def test_linked_user_fallback_and_explicit_clear(self):
        user_id = db.execute("INSERT INTO users(login_type,created_at,vip_expire_at) VALUES(1,?,?)",
                             (db.now(), self.end * 1000))
        account_id = db.execute("INSERT INTO accounts(source,login_type,user_id,created_at) VALUES('test',1,?,?)",
                                (user_id, db.now()))
        db.init_db(seed=False)
        self.assertEqual(accounts.list_accounts()[0]["vip_expire_at"], self.end)
        self.assertEqual(accounts.public(accounts.get(account_id))["vip_expire_at"], self.end)
        db.execute("UPDATE accounts SET vip_expire_at=0 WHERE id=?", (account_id,))
        self.assertIsNone(accounts.list_accounts()[0]["vip_expire_at"])
        db.execute("UPDATE accounts SET vip_expire_at=NULL WHERE id=?", (account_id,))
        db.execute("UPDATE users SET vip_expire_at='bad' WHERE id=?", (user_id,))
        self.assertIsNone(accounts.list_accounts()[0]["vip_expire_at"])
        self.assertIsNone(accounts.export_bundle()["accounts"][0]["account"]["vip_expire_at"])

    def test_grade_update_preserves_expiry_and_token_dates(self):
        dates = {"expire_at": db.now() + 60, "refresh_expire_at": db.now() + 120}
        account_id = accounts.register_from_user(
            {"login_type": 1, "uin": "test-vip", "vip_type": 1},
            {"access_token": "test-a", "refresh_token": "test-b", **dates},
            vip_expire_at=self.end)
        profile.save(account_id, {"is_vip": 1, "vip_type": 2})
        row = accounts.list_accounts()[0]
        self.assertEqual(row["vip_label"], "SVIP")
        self.assertEqual(row["vip_expire_at"], self.end)
        self.assertEqual({k: row[k] for k in dates}, dates)

    def test_tv_login_passes_membership_date_separately_from_session_dates(self):
        captured = {}

        def record(**kwargs):
            captured.update(kwargs)
            return 123, "ok"

        tokens = {"access_token": "synthetic", "vip_expire": {"svip": self.end},
                  "expire_at": db.now() + 55, "refresh_expire_at": db.now() + 99}
        with patch.object(tvlogin.accounts, "register_external", side_effect=record):
            self.assertEqual(tvlogin._import_tokens(tokens), (123, "ok"))
        self.assertEqual(captured["vip_expire_at"], self.end)
        self.assertEqual(captured["vip_type"], 2)
        self.assertNotIn("expire_at", captured)
        self.assertNotIn("refresh_expire_at", captured)

    def test_import_and_legacy_bundle_overwrite(self):
        ok, msg = accounts.import_account(access_token="test-manual", uin="12345678",
                                          vip_type=1, vip_expire_at=self.end * 1000)
        self.assertTrue(ok, msg)
        bundle = accounts.export_bundle()
        entry = bundle["accounts"][0]["account"]
        self.assertEqual(entry.pop("vip_expire_at"), self.end)
        result = accounts.import_bundle(bundle, mode="overwrite")
        self.assertEqual(result["updated"], 1, result)
        self.assertEqual(accounts.list_accounts()[0]["vip_expire_at"], self.end)
        entry["vip_expire_at"] = 1
        self.assertEqual(accounts.import_bundle(bundle, mode="overwrite")["updated"], 1)
        self.assertEqual(accounts.list_accounts()[0]["vip_expire_at"], 1)

    def account(self):
        uid = db.execute("INSERT INTO users(login_type,uin,vuserid,vip_type,is_vip,created_at) VALUES(1,'160134033','160134033',1,1,?)",
                         (db.now(),))
        return accounts.register_from_user(
            db.row("SELECT * FROM users WHERE id=?", (uid,)),
            {"access_token": "test-a", "refresh_token": "test-b",
             "expire_at": db.now() + 600, "refresh_expire_at": db.now() + 3600},
            vip_expire_at=self.end)

    def test_h5_dates_follow_video_grade_and_beijing_time(self):
        data = {"result": {"code": 0}, "vip": 1, "endTime": "2027-01-15 20:30:40",
                "svip_info": {"vip": 1, "endTime": "2027-01-05 19:20:30"},
                "sports": {"vip": {"vip": 1, "endTime": "2099-01-01 00:00:00"}}}
        result = vipinfo.parse(data)
        self.assertEqual(result["vip_type"], 2)
        self.assertEqual(result["vip_expire_at"], 1799148030)
        data["svip_info"]["vip"] = 0
        result = vipinfo.parse(data)
        self.assertEqual(result["vip_type"], 1)
        self.assertEqual(result["vip_expire_at"], 1800016240)

    def test_h5_unknown_svip_date_does_not_borrow_basic_or_sports_date(self):
        result = vipinfo.parse({"result": {"code": 0}, "vip": 1, "endTime": self.end,
                               "svip_info": {"vip": 1, "endTime": "bad"},
                               "sports": {"endTime": self.end + 3000}})
        self.assertTrue(result["ok"])
        self.assertFalse(result["expiry_updated"])
        self.assertIsNone(result["vip_expire_at"])

    def test_h5_expired_membership_is_not_active_and_timestamp_units_are_normalized(self):
        result = vipinfo.parse({"result": {"code": 0}, "vip": 0, "endTime": db.now() - 10,
                               "svip_info": {"vip": 0, "endTime": (db.now() - 20) * 1000}})
        self.assertEqual((result["vip_type"], result["vip_expire_at"]), (0, db.now() - 10))
        self.assertEqual(vipinfo._expiry("2027-01-05"), 1799164799)
        self.assertEqual(vipinfo._expiry("2027-01-05T11:20:30Z"), 1799148030)
        self.assertEqual(vipinfo._expiry(1), 1)

    def test_h5_rejects_errors_and_incomplete_membership_state(self):
        for data in (None, [], {}, {"result": {"code": -1}, "vip": 1},
                     {"result": {"code": 0}, "endTime": self.end},
                     {"result": {"code": 0}, "vip": "bad"}):
            with self.subTest(data=data):
                self.assertFalse(vipinfo.parse(data)["ok"])

    def test_h5_request_uses_current_session_and_csrf_without_relogin(self):
        requests = []
        def respond(request):
            requests.append(request)
            return httpx.Response(200, json={"result": {"code": 0}, "vip": 1, "endTime": self.end})
        connection = httpx.AsyncClient(transport=httpx.MockTransport(respond), trust_env=False)
        account = {"login_type": 1, "vuserid": "160134033", "vusession": "current-session",
                   "cookies_json": json.dumps({"vqq_vusession": "old-session",
                                                "vqq_access_token": "old-session"})}
        with patch.object(vipinfo.upstream, "async_client", return_value=connection):
            result = asyncio.run(vipinfo.fetch(account))
        self.assertTrue(result["expiry_updated"])
        request = requests[0]
        self.assertEqual(request.method, "POST")
        self.assertIn("main_login=qq", request.headers["cookie"])
        self.assertIn("vqq_vusession=current-session", request.headers["cookie"])
        self.assertNotIn("old-session", request.headers["cookie"])
        self.assertEqual(request.url.params["g_vstk"], str(vipinfo._hash33("current-session")))
        self.assertEqual(json.loads(request.content)["viptype"], "svip")
        self.assertEqual(request.headers["content-type"], "text/plain;charset=utf-8")

    def test_wx_and_phone_use_unprefixed_video_cookies(self):
        for kind, label in ((2, "wx"), (3, "phone")):
            cookie, _ = vipinfo._login({"login_type": kind, "vuserid": "123456", "access_token": "session"})
            self.assertIn("main_login=" + label, cookie)
            self.assertIn("vusession=session", cookie)
            self.assertNotIn("vqq_", cookie)

    def test_h5_empty_auth_rejection_does_not_look_like_nonmember(self):
        connection = httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, headers={"trpc-ret": "0", "trpc-func-ret": "-301007"})))
        with patch.object(vipinfo.upstream, "async_client", return_value=connection):
            result = asyncio.run(vipinfo.fetch({"vuserid": "160134033", "access_token": "secret-session"}))
        self.assertFalse(result["ok"])
        self.assertIn("-301007", result["msg"])
        self.assertNotIn("secret-session", result["msg"])
        self.assertNotIn("vip_type", result)

    def test_h5_network_errors_do_not_expose_authenticated_urls(self):
        def reject(request):
            raise httpx.ConnectError("sensitive authenticated URL", request=request)
        connection = httpx.AsyncClient(transport=httpx.MockTransport(reject))
        with patch.object(vipinfo.upstream, "async_client", return_value=connection):
            result = asyncio.run(vipinfo.fetch({"vuserid": "160134033", "access_token": "secret-session"}))
        self.assertFalse(result["ok"])
        self.assertNotIn("sensitive", result["msg"])

    def test_renewed_membership_updates_account_and_user_without_changing_token_dates(self):
        aid = self.account()
        before = accounts.get(aid)
        queried = vipinfo.parse({"result": {"code": 0}, "vip": 1, "endTime": self.end + 86400 * 30})
        with patch.object(vipinfo, "fetch", new=AsyncMock(return_value=queried)), \
                patch.object(profile, "probe", new=AsyncMock()) as probe:
            result = asyncio.run(profile.refresh(aid))
        after = accounts.get(aid)
        self.assertTrue(result["expiry_updated"])
        self.assertEqual(after["vip_expire_at"], self.end + 86400 * 30)
        user = db.row("SELECT vip_expire_at FROM users WHERE id=?", (after["user_id"],))
        self.assertEqual(user["vip_expire_at"], after["vip_expire_at"])
        self.assertEqual((after["expire_at"], after["refresh_expire_at"]),
                         (before["expire_at"], before["refresh_expire_at"]))
        probe.assert_not_awaited()

    def test_query_failure_falls_back_to_grade_probe_and_preserves_date(self):
        aid = self.account()
        fallback = {"vip_type": 2, "is_vip": 1, "vip_label": "SVIP",
                    "evidence": {"free": {"ok": True}, "vip": {"ok": True}}}
        with patch.object(vipinfo, "fetch", new=AsyncMock(return_value={"ok": False, "msg": "上游暂不可用"})), \
                patch.object(profile, "probe", new=AsyncMock(return_value=fallback)):
            result = asyncio.run(profile.refresh(aid))
        row = accounts.get(aid)
        self.assertEqual((row["vip_type"], row["vip_expire_at"]), (2, self.end))
        self.assertTrue(result["ok"])
        self.assertFalse(result["expiry_updated"])
        self.assertIn("上游暂不可用", result["expiry_msg"])

    def test_total_failure_preserves_grade_and_date(self):
        aid = self.account()
        with patch.object(vipinfo, "fetch", new=AsyncMock(return_value={"ok": False, "msg": "查询失败"})), \
                patch.object(profile, "probe", new=AsyncMock(return_value={"evidence": {}})):
            result = asyncio.run(profile.refresh(aid))
        row = accounts.get(aid)
        self.assertFalse(result["ok"])
        self.assertEqual((row["vip_type"], row["vip_expire_at"]), (1, self.end))

    def test_free_playback_success_cannot_prove_membership_when_vip_probe_fails(self):
        aid = self.account()
        fallback = {"vip_type": 0, "is_vip": 0, "vip_label": "普通",
                    "evidence": {"free": {"ok": True}, "vip": {"ok": False, "em": 93}}}
        with patch.object(vipinfo, "fetch", new=AsyncMock(return_value={"ok": False, "msg": "查询失败"})), \
                patch.object(profile, "probe", new=AsyncMock(return_value=fallback)):
            result = asyncio.run(profile.refresh(aid))
        self.assertFalse(result["ok"])
        self.assertEqual(accounts.get(aid)["vip_type"], 1)

    def test_expiring_real_session_is_refreshed_before_membership_query(self):
        aid = self.account()
        db.execute("UPDATE accounts SET refresh_token=?,expire_at=? WHERE id=?", ("r" * 60, db.now() - 1, aid))
        current = accounts.get(aid)
        current["access_token"] = "new-session"
        current["expire_at"] = db.now() + 7200
        queried = vipinfo.parse({"result": {"code": 0}, "vip": 1, "endTime": self.end})
        with patch.object(accounts, "ensure_token", return_value=(current, "refreshed")) as ensure, \
                patch.object(vipinfo, "fetch", new=AsyncMock(return_value=queried)) as fetch:
            result = asyncio.run(profile.refresh(aid))
        self.assertTrue(result["ok"])
        ensure.assert_called_once()
        self.assertEqual(fetch.await_args.args[0]["access_token"], "new-session")

    def test_expired_login_preserves_membership_and_reports_renewal_failure(self):
        aid = self.account()
        db.execute("UPDATE accounts SET refresh_token=?,expire_at=? WHERE id=?", ("r" * 60, db.now() - 1, aid))
        with patch.object(accounts, "ensure_token", return_value=(accounts.get(aid), "refresh_failed")), \
                patch.object(vipinfo, "fetch", new=AsyncMock()) as fetch:
            result = asyncio.run(profile.refresh(aid))
        self.assertFalse(result["ok"])
        self.assertIn("凭证", result["msg"])
        self.assertEqual(accounts.get(aid)["vip_expire_at"], self.end)
        fetch.assert_not_awaited()

    def test_admin_profile_response_reports_missing_date_as_partial_result(self):
        aid = self.account()
        queried = vipinfo.parse({"result": {"code": 0}, "vip": 1})
        with patch.object(qrlogin, "require_admin", new=AsyncMock(return_value={"id": 1})), \
                patch.object(vipinfo, "fetch", new=AsyncMock(return_value=queried)):
            result = asyncio.run(qrlogin.refresh_account_profile(aid, "Bearer admin-test"))
        self.assertTrue(result["ok"])
        self.assertFalse(result["result"]["expiry_updated"])
        self.assertIn("保留原记录", result["msg"])
        self.assertEqual(result["account"]["vip_expire_at"], self.end)
        self.assertNotIn("access_token", result["account"])
