"""账号池重新登录 / 指定设备码 / 验证码登录回归（全离线）。

覆盖：
1. QQ 扫码不指定设备码 → 系统生成；指定设备码 → 使用该码（已有身份则复用整组信息）；
2. 过期/失效账号重新扫码 → 换票请求与落库都使用原 guid/devid/qimei/model/platform；
3. 重新扫码却扫成另一个账号 → 会话失败，原账号与账号池均不被修改；
4. 普通重扫已有账号 → 即使开始会话时生成了临时码，也沿用该账号原设备；
5. 验证码登录 → 发码、换票、落库使用同一设备；指定设备码/原账号设备均生效；
6. 验证码登录的手机号 KMM 请求字段正确。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

_TMP = tempfile.TemporaryDirectory(prefix="tvk-relogin-")
os.environ["TVK_DB"] = os.path.join(_TMP.name, "test.db")
os.environ["TVK_QIMEI_LOCAL"] = "1"
os.environ["TVK_KEEPALIVE"] = "0"
os.environ.pop("TVK_REDIS_URL", None)

from fastapi.testclient import TestClient  # noqa: E402

from server import accounts, applogin, db, identity, phone_login, qq_qr_login, qimei_gen, uskey  # noqa: E402
from server.main import app  # noqa: E402
from server.routers import qrlogin  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
M_AUTHORIZE_HTML = (
    '<script>var src = "https://xui.ptlogin2.qq.com/cgi-bin/xlogin?appid=716027609'
    '&pt_3rd_aid=101795054&daid=381&s_url=http%3A%2F%2Fconnect.qq.com'
    '&redirect_uri=auth%3A%2F%2Ftauth.qq.com%2F&client_id=101795054'
    '&response_type=code&sign=abc&time=1&loginty=6";</script>'
)


class _FakeResp:
    def __init__(self, text="", content=b"", status_code=200):
        self.text = text
        self.content = content
        self.status_code = status_code
        self.headers = {}


class _Cookies(dict):
    pass


class _SeqClient:
    def __init__(self, responses, cookies=None):
        self._responses = list(responses)
        self.cookies = _Cookies(cookies or {})

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def close(self):
        return None

    def get(self, *args, **kwargs):
        if len(self._responses) > 1:
            return self._responses.pop(0)
        return self._responses[0]


def _start_client():
    def factory(*args, **kwargs):
        return _SeqClient([
            _FakeResp(text=M_AUTHORIZE_HTML),
            _FakeResp(text="<html>xlogin</html>"),
            _FakeResp(content=PNG),
        ], {"qrsig": "s" * 64})
    return factory


def _kmm_response(vuid, session, refresh, *, nick="恢复昵称"):
    return {
        "ok": True, "http_status": 200, "trpc": {},
        "login_response": {
            "vuid": int(vuid),
            "vusession": session,
            "vurefresh": refresh,
            "vusession_expire_timestamp": db.now() + 7200,
            "third_info": {"open_id": "OPEN-" + str(vuid)},
            "user_info": {"user_nick": nick, "user_head": "https://tvpic.gtimg.cn/new.png"},
            "fvip_info": {"role": 1},
        },
    }


class LoginFlows(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)
        login = cls.client.post("/admin/api/login",
                                json={"username": "admin", "password": "admin888"}).json()
        cls.admin = {"Authorization": "Bearer " + login["token"]}

    def setUp(self):
        for table in ("accounts", "device_identity_owners", "device_identities"):
            db.execute(f"DELETE FROM {table}")
        phone_login.clear_challenges()

    # ---- helpers ---------------------------------------------------------
    def _start(self, payload=None):
        with patch.object(qq_qr_login.httpx, "Client", _start_client()):
            res = self.client.post("/admin/api/qr/qq/start", headers=self.admin, json=payload or {})
        return res

    def _finish(self, sid, uin, response):
        qq_qr_login._SESSIONS[sid].update(state="confirmed", code="ONCE_CODE_123", uin=str(uin))
        fake = AsyncMock(return_value=response)
        with patch.object(applogin, "account_login", new=fake), \
             patch.object(qrlogin, "_refresh_profile_quietly", new=AsyncMock(return_value={"ok": True})):
            snap = asyncio.run(qrlogin._finish_qq_qr(sid))
        return snap, fake

    def _seed_account(self, *, login_type, ident_value, vuid, phone="", guid="",
                      model="Pixel 8", platform="10201", sdtfrom="v1010"):
        from server.routers.auth import find_or_create_user

        lt = {1: 1, 2: 2, 3: 3}[login_type]
        owner = identity.owner_for_ident(lt, ident_value)
        ident = identity.ensure(
            owner=owner, guid=guid or identity.new_guid(), model=model,
            platform=platform, sdtfrom=sdtfrom,
        )
        user, _ = find_or_create_user(lt, ident_value, nick="待恢复账号", phone=phone)
        now = db.now()
        old_sess = "OLD_SESSION_" + str(vuid)
        old_ref = "OLD_REFRESH_" + str(vuid)
        values = {
            "source": "test-seed", "login_type": login_type,
            "uin": str(vuid) if login_type == 1 else None,
            "openid": ident_value if login_type == 2 else None,
            "nick": "待恢复账号", "avatar": "",
            "vuserid": str(vuid), "access_token": old_sess, "refresh_token": old_ref,
            "vusession": old_sess, "vurefresh": old_ref,
            "expire_at": now - 120, "refresh_expire_at": now - 10,
            "is_vip": 0, "vip_type": 0, "guid": ident["guid"], "devid": ident["devid"],
            "device_model": ident["model"], "platform": ident["platform"],
            "sdtfrom": ident["sdtfrom"], "qimei": ident["qimei36"],
            "qimei16": ident["qimei16"], "status": -1, "health": 100,
            "last_error": "登录态已失效，请重新扫码", "created_at": now,
            "remark": "原账号备注", "user_id": user["id"], "credential_domain": "app",
        }
        aid = db.execute(
            f"INSERT INTO accounts({','.join(values)}) VALUES({','.join('?' * len(values))})",
            tuple(values.values()),
        )
        return accounts.get(aid), ident

    # ---- QR device code --------------------------------------------------
    def test_qr_without_device_code_generates_one(self):
        res = self._start({})
        self.assertEqual(res.status_code, 200, res.text)
        sess = res.json()["session"]
        self.assertTrue(identity.valid_guid(sess["device_code"]))
        self.assertEqual(sess["device_source"], "generated")
        self.assertNotIn("identity", sess, "内部冻结身份不应直接暴露")

    def test_qr_with_specified_device_code_reuses_known_identity(self):
        guid = identity.new_guid()
        preset = identity.ensure(owner="preset:qr", guid=guid, model="指定设备模型",
                                 platform="10201", sdtfrom="v1010")
        res = self._start({"device_code": guid.upper()})
        self.assertEqual(res.status_code, 200, res.text)
        sess = res.json()["session"]
        self.assertEqual(sess["device_code"], guid)
        self.assertEqual(sess["device_source"], "specified")
        snap, fake = self._finish(sess["id"], "180000101",
                                  _kmm_response("180000101", "NEW_SESSION_A" * 10, "NEW_REF_A" * 8))
        self.assertEqual(snap["state"], "confirmed", snap)
        captured = fake.await_args.kwargs["device"]
        self.assertEqual(captured["guid"], guid)
        self.assertEqual(captured["qimei36"], preset["qimei36"])
        self.assertEqual(captured["devid"], preset["devid"])
        self.assertEqual(captured["model"], "指定设备模型")
        row = accounts.get(snap["account_id"])
        self.assertEqual(row["guid"], guid)
        self.assertEqual(row["qimei"], preset["qimei36"])

    def test_qr_rejects_invalid_device_code(self):
        res = self._start({"device_code": "not-a-guid"})
        self.assertEqual(res.status_code, 400, res.text)
        self.assertIn("32 位", res.json()["msg"])

    # ---- QR relogin ------------------------------------------------------
    def test_expired_qq_relogin_uses_original_device_for_login_and_persists_new_credentials(self):
        row0, original = self._seed_account(
            login_type=1, ident_value="180000102", vuid="180000102",
            model="HUAWEI Mate 60", platform="10201", sdtfrom="v1010")
        res = self._start({"account_id": row0["id"]})
        self.assertEqual(res.status_code, 200, res.text)
        sess = res.json()["session"]
        self.assertEqual(sess["relogin_account_id"], row0["id"])
        self.assertEqual(sess["target_account"]["id"], row0["id"])
        self.assertEqual(sess["device_code"], original["guid"])
        self.assertEqual(sess["device_source"], "original")
        # 会话内部冻结的是整组原设备信息，而不只是 guid。
        ctx = qq_qr_login.context(sess["id"])
        self.assertEqual(ctx["identity"]["qimei36"], original["qimei36"])
        self.assertEqual(ctx["identity"]["devid"], original["devid"])

        new_sess, new_ref = "NEW_SESSION_B" * 10, "NEW_REF_B" * 8
        snap, fake = self._finish(sess["id"], "180000102",
                                  _kmm_response("180000102", new_sess, new_ref, nick="恢复后的昵称"))
        self.assertEqual(snap["state"], "confirmed", snap)
        self.assertEqual(snap["account_id"], row0["id"])
        self.assertEqual(snap["device_code"], original["guid"])
        self.assertEqual(snap["device_source"], "original")
        captured = fake.await_args.kwargs["device"]
        for field, expected in (("guid", original["guid"]), ("devid", original["devid"]),
                                ("qimei36", original["qimei36"]), ("qimei16", original["qimei16"]),
                                ("model", original["model"]), ("platform", original["platform"]),
                                ("sdtfrom", original["sdtfrom"])):
            self.assertEqual(captured[field], expected, field)

        fresh = accounts.get(row0["id"])
        self.assertEqual(db.row("SELECT COUNT(*) c FROM accounts")["c"], 1)
        self.assertEqual(fresh["status"], 1)
        self.assertEqual(fresh["access_token"], new_sess)
        self.assertEqual(fresh["vusession"], new_sess)
        self.assertEqual(fresh["refresh_token"], new_ref)
        self.assertEqual(fresh["vurefresh"], new_ref)
        self.assertEqual(fresh["last_error"], "")
        self.assertGreater(fresh["expire_at"], db.now())
        self.assertGreater(fresh["refresh_expire_at"], db.now() + 86400)
        self.assertEqual(fresh["nick"], "恢复后的昵称")
        for field, expected in (("guid", original["guid"]), ("devid", original["devid"]),
                                ("qimei", original["qimei36"]), ("qimei16", original["qimei16"]),
                                ("device_model", original["model"]), ("platform", original["platform"]),
                                ("sdtfrom", original["sdtfrom"])):
            self.assertEqual(fresh[field], expected, field)
        stored = identity.get(original["guid"])
        self.assertEqual(stored["qimei36"], original["qimei36"])
        self.assertEqual(stored["model"], original["model"])

    def test_relogin_scanning_another_account_fails_without_touching_pool(self):
        row0, original = self._seed_account(login_type=1, ident_value="180000103", vuid="180000103")
        sess = self._start({"account_id": row0["id"]}).json()["session"]
        snap, fake = self._finish(
            sess["id"], "180000103",
            _kmm_response("999999999", "OTHER_SESSION" * 10, "OTHER_REF" * 8))
        self.assertEqual(snap["state"], "failed")
        self.assertIn("不一致", snap["error"])
        self.assertEqual(fake.await_count, 1)
        self.assertEqual(fake.await_args.kwargs["device"]["guid"], original["guid"])
        self.assertEqual(db.row("SELECT COUNT(*) c FROM accounts")["c"], 1)
        fresh = accounts.get(row0["id"])
        self.assertEqual(fresh["status"], -1)
        self.assertEqual(fresh["access_token"], row0["access_token"])
        self.assertEqual(fresh["refresh_token"], row0["refresh_token"])
        self.assertEqual(fresh["guid"], original["guid"])
        self.assertEqual(fresh["qimei"], original["qimei36"])

    def test_relogin_rejects_different_device_code_and_wrong_account_type(self):
        row0, original = self._seed_account(login_type=1, ident_value="180000104", vuid="180000104")
        other = identity.new_guid()
        res = self._start({"account_id": row0["id"], "device_code": other})
        self.assertEqual(res.status_code, 409, res.text)
        self.assertIn("原设备码", res.json()["msg"])
        phone_row, _ = self._seed_account(login_type=3, ident_value="13800138099",
                                          vuid="180000199", phone="13800138099")
        res2 = self._start({"account_id": phone_row["id"]})
        self.assertEqual(res2.status_code, 409, res2.text)
        self.assertIn("不是QQ账号", res2.json()["msg"])
        self.assertEqual(accounts.get(row0["id"])["guid"], original["guid"])

    def test_normal_rescan_of_existing_account_uses_original_device(self):
        row0, original = self._seed_account(login_type=1, ident_value="180000105", vuid="180000105")
        sess = self._start({}).json()["session"]
        self.assertEqual(sess["device_source"], "generated")
        snap, fake = self._finish(
            sess["id"], "180000105",
            _kmm_response("180000105", "NEW_SESSION_C" * 10, "NEW_REF_C" * 8))
        self.assertEqual(snap["state"], "confirmed", snap)
        self.assertEqual(snap["account_id"], row0["id"])
        self.assertEqual(snap["device_code"], original["guid"])
        self.assertEqual(snap["device_source"], "original")
        captured = fake.await_args.kwargs["device"]
        self.assertEqual(captured["guid"], original["guid"])
        self.assertEqual(captured["qimei36"], original["qimei36"])
        fresh = accounts.get(row0["id"])
        self.assertEqual(fresh["guid"], original["guid"])
        self.assertEqual(fresh["qimei"], original["qimei36"])
        self.assertEqual(fresh["status"], 1)

    def test_normal_rescan_with_conflicting_explicit_device_does_not_call_upstream(self):
        row0, original = self._seed_account(login_type=1, ident_value="180000106", vuid="180000106")
        other = identity.new_guid()
        sess = self._start({"device_code": other}).json()["session"]
        snap, fake = self._finish(
            sess["id"], "180000106",
            _kmm_response("180000106", "NEVER_USED" * 10, "NEVER_REF" * 8))
        self.assertEqual(snap["state"], "failed")
        self.assertIn("原设备码", snap["error"])
        fake.assert_not_awaited()
        fresh = accounts.get(row0["id"])
        self.assertEqual(fresh["status"], -1)
        self.assertEqual(fresh["guid"], original["guid"])

    def test_ready_account_can_also_proactively_relogin_with_original_device(self):
        """重新登录不只在过期时可用：仍可用的账号也应能提前用原设备重新授权。"""
        row0, original = self._seed_account(login_type=1, ident_value="180000107", vuid="180000107")
        now = db.now()
        db.execute("UPDATE accounts SET status=1, expire_at=?, refresh_expire_at=?, last_error='' WHERE id=?",
                   (now + 3600, now + 86400, row0["id"]))
        res = self._start({"account_id": row0["id"]})
        self.assertEqual(res.status_code, 200, res.text)
        sess = res.json()["session"]
        self.assertEqual(sess["device_code"], original["guid"])
        self.assertEqual(sess["device_source"], "original")
        self.assertEqual(sess["target_account"]["state"], "ready")

    # ---- WeChat relogin --------------------------------------------------
    def test_expired_wechat_relogin_uses_original_device_and_same_row(self):
        from server import oauth, tvlogin

        openid = "wx_openid_relogin_001"
        row0, original = self._seed_account(
            login_type=2, ident_value=openid, vuid="180000301",
            model="微信原设备", platform="10201", sdtfrom="v1010")
        states = {}

        def fake_authorize(kind, base_url="", qr_id=""):
            state = "state_" + qr_id
            states[state] = {"kind": kind, "qr_id": qr_id, "created": __import__("time").time()}
            oauth._STATES[state] = states[state]
            return ("https://open.weixin.qq.com/connect/qrconnect?appid=wx_test&state=" + state, state)

        with patch.object(oauth, "available", return_value=True), \
             patch.object(oauth, "authorize_url", side_effect=fake_authorize):
            res = self.client.post("/admin/api/qr/create", headers=self.admin,
                                   json={"kind": "wx", "account_id": row0["id"]})
        self.assertEqual(res.status_code, 200, res.text)
        sess = res.json()["session"]
        self.assertEqual(sess["relogin_account_id"], row0["id"])
        self.assertEqual(sess["device_code"], original["guid"])
        self.assertEqual(sess["device_source"], "original")
        self.assertNotIn("login_context", sess, "微信会话只回摘要，不能泄露内部冻结身份")
        self.assertNotIn(original["qimei36"], res.text)
        state = "state_" + sess["id"]
        login_res = {
            "ok": True, "login_type": 2, "uin": "", "openid": openid,
            "nick": "微信恢复", "avatar": "https://wx.example/new.png",
            "access_token": "WX_NEW_ACCESS", "refresh_token": "WX_NEW_REFRESH",
            "expire_at": db.now() + 7200, "vuser": "180000301",
        }
        fake_login = AsyncMock(return_value=login_res)
        with patch.object(tvlogin, "login", new=fake_login):
            page = self.client.get("/oauth/callback", params={"code": "WX_ONCE_CODE", "state": state})
        self.assertEqual(page.status_code, 200, page.text[:300])
        self.assertIn("重新登录成功", page.text)
        dev = fake_login.await_args.args[1]
        self.assertEqual(dev["guid"], original["guid"])
        self.assertEqual(dev["qimei36"], original["qimei36"])
        self.assertEqual(dev["devid"], original["devid"])
        self.assertEqual(dev["model"], original["model"])
        fresh = accounts.get(row0["id"])
        self.assertEqual(db.row("SELECT COUNT(*) c FROM accounts")["c"], 1)
        self.assertEqual(fresh["status"], 1)
        self.assertEqual(fresh["access_token"], "WX_NEW_ACCESS")
        self.assertEqual(fresh["refresh_token"], "WX_NEW_REFRESH")
        self.assertEqual(fresh["last_error"], "")
        self.assertEqual(fresh["guid"], original["guid"])
        self.assertEqual(fresh["qimei"], original["qimei36"])
        self.assertEqual(fresh["device_model"], original["model"])

    # ---- phone verification login ---------------------------------------
    def _send(self, payload, sent=None):
        payload = dict(payload)
        payload.setdefault("captcha_ticket", "test-captcha-ticket")
        payload.setdefault("captcha_code", "test-randstr")
        fake = AsyncMock(return_value=sent or {"ok": True, "ret": 0, "msg": "ok", "http_status": 200})
        with patch.object(phone_login, "send_code", new=fake):
            res = self.client.post("/admin/api/accounts/login/phone/send-code",
                                   headers=self.admin, json=payload)
        return res, fake

    def _phone_login(self, payload, response, *, refresh=None):
        fake = AsyncMock(return_value=response)
        with patch.object(applogin, "account_phone_login", new=fake), \
             patch.object(qrlogin, "_refresh_profile_quietly",
                          new=AsyncMock(return_value=refresh or {"ok": True})):
            res = self.client.post("/admin/api/accounts/login/phone", headers=self.admin, json=payload)
        return res, fake

    def test_phone_code_login_generates_device_and_uses_it_for_send_and_login(self):
        phone = "13800138001"
        sent, send_fake = self._send({"phone": phone})
        self.assertEqual(sent.status_code, 200, sent.text)
        data = sent.json()
        guid = data["device_code"]
        self.assertTrue(identity.valid_guid(guid))
        self.assertEqual(data["device_source"], "generated")
        self.assertTrue(data["challenge_id"])
        self.assertNotIn("debug_code", data)
        sms_device = send_fake.await_args.kwargs["device"]
        self.assertEqual(sms_device["guid"], guid)
        self.assertTrue(qimei_gen.valid_qimei36(sms_device["qimei36"]))
        self.assertEqual(identity.get(guid)["qimei36"], sms_device["qimei36"])
        self.assertEqual(send_fake.await_args.kwargs["captcha_ticket"], "test-captcha-ticket")
        self.assertEqual(send_fake.await_args.kwargs["captcha_code"], "test-randstr")

        response = _kmm_response("180000201", "PHONE_SESSION_1" * 8, "PHONE_REF_1" * 7)
        logged, login_fake = self._phone_login(
            {"phone": phone, "verify_code": "654321", "challenge_id": data["challenge_id"]}, response)
        self.assertEqual(logged.status_code, 200, logged.text)
        body = logged.json()
        self.assertEqual(body["code"], 0)
        self.assertFalse(body["relogin"])
        self.assertEqual(body["device_code"], guid)
        call = login_fake.await_args
        self.assertEqual(call.args, (phone, "654321"))
        self.assertEqual(call.kwargs["device"]["guid"], guid)
        self.assertEqual(call.kwargs["device"]["qimei36"], sms_device["qimei36"])
        row = accounts.get(body["account_id"])
        self.assertEqual(row["login_type"], 3)
        self.assertEqual(row["vuserid"], "180000201")
        self.assertEqual(row["vusession"], "PHONE_SESSION_1" * 8)
        self.assertEqual(row["guid"], guid)
        self.assertEqual(row["qimei"], sms_device["qimei36"])
        self.assertEqual(row["phone"], phone)
        self.assertIsNone(phone_login.get_challenge(data["challenge_id"]), "成功登录后挑战应销毁")

    def test_phone_code_login_accepts_specified_device_code(self):
        guid = identity.new_guid()
        preset = identity.ensure(owner="preset:phone", guid=guid, model="指定手机设备",
                                 platform="10303", sdtfrom="v5000")
        phone = "13800138002"
        sent, send_fake = self._send({"phone": phone, "device_code": guid.upper()})
        self.assertEqual(sent.status_code, 200, sent.text)
        data = sent.json()
        self.assertEqual(data["device_code"], guid)
        self.assertEqual(data["device_source"], "specified")
        self.assertEqual(send_fake.await_args.kwargs["device"]["guid"], guid)
        self.assertEqual(send_fake.await_args.kwargs["device"]["qimei36"], preset["qimei36"])
        self.assertEqual(send_fake.await_args.kwargs["device"]["model"], "指定手机设备")
        self.assertEqual((identity.get_by_owner("login:3:" + phone) or {}).get("guid"), guid)

    def test_expired_phone_account_relogin_uses_original_device_and_restores_same_row(self):
        phone, vuid = "13800138003", "180000203"
        row0, original = self._seed_account(
            login_type=3, ident_value=phone, vuid=vuid, phone=phone,
            model="原手机设备", platform="10303", sdtfrom="v5000")
        sent, send_fake = self._send({"phone": phone, "account_id": row0["id"]})
        self.assertEqual(sent.status_code, 200, sent.text)
        data = sent.json()
        self.assertEqual(data["relogin_account_id"], row0["id"])
        self.assertEqual(data["device_code"], original["guid"])
        self.assertEqual(data["device_source"], "original")
        for field, expected in (("guid", original["guid"]), ("devid", original["devid"]),
                                ("qimei36", original["qimei36"]), ("model", original["model"]),
                                ("platform", original["platform"]), ("sdtfrom", original["sdtfrom"])):
            self.assertEqual(send_fake.await_args.kwargs["device"][field], expected, field)

        response = _kmm_response(vuid, "PHONE_SESSION_2" * 8, "PHONE_REF_2" * 7, nick="手机号恢复")
        logged, login_fake = self._phone_login(
            {"phone": phone, "verify_code": "123456", "challenge_id": data["challenge_id"]}, response)
        self.assertEqual(logged.status_code, 200, logged.text)
        body = logged.json()
        self.assertTrue(body["relogin"])
        self.assertEqual(body["account_id"], row0["id"])
        self.assertEqual(login_fake.await_args.kwargs["device"]["guid"], original["guid"])
        self.assertEqual(login_fake.await_args.kwargs["device"]["qimei36"], original["qimei36"])
        fresh = accounts.get(row0["id"])
        self.assertEqual(db.row("SELECT COUNT(*) c FROM accounts")["c"], 1)
        self.assertEqual(fresh["status"], 1)
        self.assertEqual(fresh["vusession"], "PHONE_SESSION_2" * 8)
        self.assertEqual(fresh["vurefresh"], "PHONE_REF_2" * 7)
        self.assertEqual(fresh["last_error"], "")
        self.assertEqual(fresh["nick"], "手机号恢复")
        for field, expected in (("guid", original["guid"]), ("devid", original["devid"]),
                                ("qimei", original["qimei36"]), ("qimei16", original["qimei16"]),
                                ("device_model", original["model"]), ("platform", original["platform"]),
                                ("sdtfrom", original["sdtfrom"])):
            self.assertEqual(fresh[field], expected, field)
        self.assertEqual(fresh["phone"], phone)

    def test_phone_relogin_rejects_wrong_phone_and_different_device_code(self):
        phone = "13800138004"
        row0, original = self._seed_account(login_type=3, ident_value=phone, vuid="180000204", phone=phone)
        res, fake = self._send({"phone": "13800138999", "account_id": row0["id"]})
        self.assertEqual(res.status_code, 409, res.text)
        fake.assert_not_awaited()
        res2, fake2 = self._send({"phone": phone, "account_id": row0["id"], "device_code": identity.new_guid()})
        self.assertEqual(res2.status_code, 409, res2.text)
        fake2.assert_not_awaited()
        self.assertEqual(accounts.get(row0["id"])["guid"], original["guid"])

    def test_phone_login_wrong_code_does_not_restore_account(self):
        phone, vuid = "13800138005", "180000205"
        row0, original = self._seed_account(login_type=3, ident_value=phone, vuid=vuid, phone=phone)
        data = self._send({"phone": phone, "account_id": row0["id"]})[0].json()
        bad, fake = self._phone_login(
            {"phone": phone, "verify_code": "000000", "challenge_id": data["challenge_id"]},
            {"ok": False, "http_status": 200, "trpc": {"trpc-func-ret": "1100006"},
             "trpc_error_msg": "验证码错误或已过期", "trpc_func_ret": "1100006"})
        self.assertEqual(bad.status_code, 502, bad.text)
        self.assertIn("验证码登录失败", bad.json()["msg"])
        fresh = accounts.get(row0["id"])
        self.assertEqual(fresh["status"], -1)
        self.assertEqual(fresh["vusession"], row0["vusession"])
        self.assertEqual(fresh["guid"], original["guid"])
        self.assertIsNotNone(phone_login.get_challenge(data["challenge_id"]), "输错验证码应允许重试")

    def test_phone_login_challenge_binds_phone_and_device(self):
        phone = "13800138006"
        data = self._send({"phone": phone})[0].json()
        bad, fake = self._phone_login(
            {"phone": "13800138999", "verify_code": "123456", "challenge_id": data["challenge_id"]},
            _kmm_response("180000206", "X" * 50, "Y" * 50))
        self.assertEqual(bad.status_code, 409, bad.text)
        fake.assert_not_awaited()
        bad2, fake2 = self._phone_login(
            {"phone": phone, "verify_code": "123456", "challenge_id": data["challenge_id"],
             "device_code": identity.new_guid()},
            _kmm_response("180000206", "X" * 50, "Y" * 50))
        self.assertEqual(bad2.status_code, 409, bad2.text)
        fake2.assert_not_awaited()

    def test_phone_login_send_failure_is_reported_without_fake_code(self):
        res, fake = self._send(
            {"phone": "13800138007"},
            sent={"ok": False, "ret": -1004, "msg": "网络异常，请稍后重试。", "http_status": 200})
        self.assertIn(res.status_code, (429, 502), res.text)
        self.assertEqual(res.json()["code"], 5021)
        self.assertNotIn("challenge_id", res.json())
        self.assertEqual(fake.await_count, 1)

    def test_failed_sms_request_logs_complete_request_and_upstream_response(self):
        """失败日志不能截断：请求全文、接口响应及腾讯原始响应都要可追溯。"""
        before = db.row("SELECT COALESCE(MAX(id),0) n FROM request_logs")["n"]
        phone = "13800138011"
        raw = '{"ret":-1004,"msg":"' + ("上游原始错误" * 900) + 'TAIL_UPSTREAM_RAW"}'
        failed = {"ok": False, "ret": -1004, "http_status": 200,
                  "msg": "短信通道拒绝：" + ("详细原因" * 500) + "TAIL_REASON", "raw": raw}
        res, _ = self._send({"phone": phone}, sent=failed)
        self.assertEqual(res.status_code, 502, res.text)
        payload = res.json()
        self.assertEqual(payload["upstream"]["raw"], raw, "接口必须返回完整腾讯原始响应")
        row = db.row("SELECT * FROM request_logs WHERE id>? AND path=? ORDER BY id DESC LIMIT 1",
                     (before, "/admin/api/accounts/login/phone/send-code"))
        self.assertIsNotNone(row)
        self.assertEqual(row["status"], 502)
        logged_req = json.loads(row["req"])
        self.assertEqual(logged_req["phone"], phone)
        self.assertEqual(logged_req["captcha_ticket"], "[redacted]")
        self.assertEqual(logged_req["captcha_code"], "test-randstr")
        logged = json.loads(row["resp"])
        self.assertEqual(logged["upstream"]["raw"], raw)
        self.assertEqual(logged["upstream"]["raw"], payload["upstream"]["raw"])
        self.assertIn("TAIL_UPSTREAM_RAW", row["resp"])
        self.assertIn("TAIL_REASON", row["resp"])
        self.assertGreater(len(row["resp"]), 5000, "失败响应日志不能按 1500 字符截断")
        # 管理端日志接口同样返回完整内容。
        via_api = self.client.get("/admin/api/logs?limit=20", headers=self.admin).json()["items"]
        got = next(item for item in via_api if item["id"] == row["id"])
        self.assertEqual(got["resp"], row["resp"])

    def test_failed_login_request_logs_long_request_body_in_full(self):
        before = db.row("SELECT COALESCE(MAX(id),0) n FROM request_logs")["n"]
        phone = "13800138012"
        long_code = "123456-" + ("请求体不截断" * 700) + "-TAIL_REQUEST_BODY"
        upstream = {"ok": False, "http_status": 200, "trpc": {"trpc-func-ret": "1100006"},
                    "trpc_func_ret": "1100006",
                    "trpc_error_msg": "验证码校验失败：" + ("上游错误详情" * 700) + "TAIL_LOGIN_ERROR"}
        fake = AsyncMock(return_value=upstream)
        with patch.object(applogin, "account_phone_login", new=fake):
            res = self.client.post("/admin/api/accounts/login/phone", headers=self.admin,
                                   json={"phone": phone, "verify_code": long_code})
        self.assertEqual(res.status_code, 502, res.text[:300])
        self.assertIn("TAIL_LOGIN_ERROR", res.json()["msg"])
        row = db.row("SELECT * FROM request_logs WHERE id>? AND path=? ORDER BY id DESC LIMIT 1",
                     (before, "/admin/api/accounts/login/phone"))
        self.assertIsNotNone(row)
        self.assertEqual(row["status"], 502)
        logged_req = json.loads(row["req"])
        self.assertEqual(logged_req["phone"], phone)
        self.assertEqual(logged_req["verify_code"], long_code, "失败请求正文不能截断或丢失")
        self.assertGreater(len(row["req"]), 3000)
        self.assertIn("TAIL_LOGIN_ERROR", row["resp"])
        self.assertGreater(len(row["resp"]), 3000, "失败响应日志不能按 1500 字符截断")

    def test_kmm_phone_login_payload_matches_dumped_schema(self):
        payload = applogin.build_phone_login_payload(
            "13800138008", "246810", area_code="86",
            device={"guid": "a" * 32, "qimei36": "b" * 36})
        raw = applogin.pb_encode(applogin.KMM_LOGIN_REQ, payload)
        decoded = applogin.pb_decode(applogin.KMM_LOGIN_REQ, raw)
        self.assertEqual(decoded["login_type"], 2)
        req = decoded["phone_login_request"]
        self.assertEqual(req["phone_login_type"], 2)
        self.assertEqual(req["code_login_info"]["phone_number"], "13800138008")
        self.assertEqual(req["code_login_info"]["verification_code"], "246810")
        self.assertEqual(req["code_login_info"]["area_code"], "86")
        self.assertEqual(decoded["sign_info"]["qimei36"], "b" * 36)

    def test_account_phone_login_posts_through_shared_transport(self):
        fake = AsyncMock(return_value={"ok": True, "login_response": {"vuid": 1}})
        with patch.object(applogin, "_post_account_login", new=fake):
            got = asyncio.run(applogin.account_phone_login(
                "13800138009", "112233", area_code="86",
                device={"guid": "a" * 32, "qimei36": "b" * 36}))
        self.assertTrue(got["ok"])
        payload = fake.await_args.args[0]
        self.assertEqual(payload["login_type"], 2)
        self.assertEqual(payload["phone_login_request"]["code_login_info"]["verification_code"], "112233")

    def test_phone_sms_response_parser_never_invents_success(self):
        self.assertTrue(phone_login._parse_sms_response(b'{"ret":0,"msg":"ok"}', 200)["ok"])
        self.assertFalse(phone_login._parse_sms_response(b'{"ret":-1004,"msg":"fail"}', 200)["ok"])
        self.assertFalse(phone_login._parse_sms_response(b"<html>oops</html>", 200)["ok"])
        # 实测已下发短信时上游可能回 -1004 网络异常；标记为已受理但送达未确认。
        raw = b'{"ret":-1004,"msg":"\xe7\xbd\x91\xe7\xbb\x9c\xe5\xbc\x82\xe5\xb8\xb8\xef\xbc\x8c\xe8\xaf\xb7\xe7\xa8\x8d\xe5\x90\x8e\xe9\x87\x8d\xe8\xaf\x95\xe3\x80\x82"}'
        amb = phone_login._parse_sms_response(raw, 200)
        self.assertTrue(amb["ok"])
        self.assertTrue(amb["accepted"])
        self.assertFalse(amb["confirmed"])
        self.assertEqual(amb["delivery_status"], "unconfirmed")
        self.assertEqual(amb["ret"], -1004)
        self.assertEqual(amb["raw"], raw.decode("utf-8"))
        self.assertFalse(phone_login._parse_sms_response(raw, 502)["ok"])
        confirmed = phone_login._parse_sms_response(b'{"ret":0,"msg":"OK"}', 200)
        self.assertEqual(confirmed["delivery_status"], "confirmed")
        self.assertTrue(confirmed["confirmed"])

    def test_unconfirmed_sms_is_accepted_and_allows_code_login(self):
        """旧路径短信实际已下发但上游回 -1004 时，不再返回 HTTP 502 阻断登录。"""
        phone = "13800138013"
        raw = '{"ret":-1004,"msg":"网络异常，请稍后重试。"}'
        parsed = phone_login._parse_sms_response(raw.encode(), 200)
        res, fake = self._send({"phone": phone}, sent=parsed)
        self.assertEqual(fake.await_count, 1)
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual(body["code"], 0)
        self.assertEqual(body["delivery_status"], "unconfirmed")
        self.assertFalse(body["delivery_confirmed"])
        self.assertTrue(body["challenge_id"].startswith("phc_"))
        self.assertIn("已受理", body["msg"])
        self.assertIn("也可能返回此通用提示", body["delivery_notice"])
        self.assertEqual(body["upstream"]["ret"], -1004)
        self.assertEqual(body["upstream"]["raw"], raw)
        challenge = phone_login.get_challenge(body["challenge_id"])
        self.assertIsNotNone(challenge)
        response = _kmm_response("180000207", "PHONE_SESSION_3" * 8, "PHONE_REF_3" * 7)
        logged, login_fake = self._phone_login(
            {"phone": phone, "verify_code": "246810", "challenge_id": body["challenge_id"],
             "device_code": body["device_code"]}, response)
        self.assertEqual(logged.status_code, 200, logged.text)
        self.assertEqual(login_fake.await_args.kwargs["device"]["guid"], body["device_code"])

    def test_phone_sms_requires_graphic_captcha_ticket_and_code(self):
        """官方发码前强制图形验证码：缺票据应明确返回 428，不能把空票据送给上游。"""
        for payload in ({"phone": "13800138001"},
                        {"phone": "13800138001", "captcha_ticket": "", "captcha_code": ""},
                        {"phone": "13800138001", "captcha_ticket": "only-ticket"},
                        {"phone": "13800138001", "captcha_code": "only-code"}):
            fake = AsyncMock()
            with patch.object(phone_login, "send_code", new=fake):
                res = self.client.post("/admin/api/accounts/login/phone/send-code",
                                       headers=self.admin, json=payload)
            self.assertEqual(res.status_code, 428, res.text)
            body = res.json()
            self.assertEqual(body["code"], 4281)
            self.assertTrue(body["captcha_required"])
            self.assertEqual(body["captcha_appid"], "2056554487")
            fake.assert_not_awaited()
        # 票据里不能夹带换行/分号注入 Cookie。
        res, fake = self._send({"phone": "13800138001", "captcha_ticket": "bad;ticket"})
        self.assertEqual(res.status_code, 400, res.text)
        fake.assert_not_awaited()

    def test_phone_sms_upstream_payload_and_cookie_follow_official_app(self):
        """回归：腾讯只接受带加号的 area_code、非空 captcha_* 与正确的 Uk/Uniqueid。"""
        captured = {}
        class _Resp:
            status_code = 200
            content = b'{"ret":0,"msg":"OK"}'
        class _Client:
            async def __aenter__(self): return self
            async def __aexit__(self, *exc): return False
            async def post(self, url, **kwargs):
                captured.update(url=url, **kwargs)
                return _Resp()
        phone = "13800138009"
        ticket, code = "t03-test-ticket", "@z07"
        device = {"guid": "1" * 32, "qimei36": "8eeb10daa11ab48fc7ce8cce100011c1ac15"}
        env = {"TVK_PHONE_USKEY": "explicit-test-uk"}
        with patch.dict(os.environ, env, clear=False), \
             patch.object(phone_login.upstream, "async_client", return_value=_Client()):
            sent = asyncio.run(phone_login.send_code(
                phone, area_code="86", device=device,
                captcha_ticket=ticket, captcha_code=code))
        self.assertTrue(sent["ok"], sent)
        self.assertEqual(captured["json"], {"area_code": "+86", "phone": phone,
                                            "from": "direct_phone_login"})
        headers = captured["headers"]
        self.assertEqual(headers["Cookie"],
                         f"captcha_ticket={ticket};captcha_code={code};"
                         f"vdevice_qimei36={device['qimei36']};video_platform=3;"
                         "app_ver=9.04.90.32548;video_appid=1000005")
        self.assertEqual(headers["Uniqueid"], hashlib.md5(
            f"vuid=&device_id=&phone={phone}".encode()).hexdigest())
        self.assertEqual(headers["Uk"], "explicit-test-uk")
        self.assertEqual(headers["Referer"], "https://v.qq.com/")
        self.assertNotIn("Origin", headers)

    def test_phone_sms_headers_include_native_uskey_for_uniqueid(self):
        """短信接口缺 Uk 会被腾讯回 -1004；必须由官方 QIMEI 导出函数生成。"""
        guid, qimei = "1" * 32, "b" * 36
        phone = "13800138010"
        # 官方 c0.a().getGuid() 默认返回空串，Uniqueid 的 device_id 为空。
        expected_unique = __import__("hashlib").md5(
            f"vuid=&device_id=&phone={phone}".encode()).hexdigest()
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TVK_PHONE_USKEY", None)
            headers = phone_login._sms_headers(
                phone, {"guid": guid, "qimei36": qimei},
                captcha_ticket="ticket-abc", captcha_code="@rand")
        self.assertEqual(headers["Uniqueid"], expected_unique)
        self.assertTrue(headers["Uniqueid"] != __import__("hashlib").md5(
            f"vuid=&device_id={guid}&phone={phone}".encode()).hexdigest())
        self.assertEqual(headers["Uk"], headers["Uk"].strip())
        self.assertIn("captcha_ticket=ticket-abc;captcha_code=@rand;", headers["Cookie"])
        self.assertIn("video_platform=3;", headers["Cookie"])
        self.assertIn("video_appid=1000005", headers["Cookie"])
        self.assertIn("app_ver=9.04.90.32548", headers["Cookie"])
        self.assertNotIn("9.04.80.32490", headers["Cookie"])
        self.assertIn("video_appid/1000005", headers["User-Agent"])
        self.assertIn("ua_vversion_name/9.04.90.32548", headers["User-Agent"])
        self.assertTrue(headers["Uk"].startswith(("CCDVD", "CCDV")), headers["Uk"][:16])
        self.assertGreaterEqual(len(headers["Uk"]), 128)
        self.assertTrue(all(c.isalnum() or c in "+/=" for c in headers["Uk"]))
        # 显式覆盖仍然有效（便于抓包对拍）。
        with patch.dict(os.environ, {"TVK_PHONE_USKEY": "explicit-test-uk"}):
            self.assertEqual(phone_login._sms_headers(phone, {"guid": guid, "qimei36": qimei})["Uk"],
                             "explicit-test-uk")
        direct = uskey.make_uskey(device_hex36=qimei, business_info=expected_unique)
        self.assertTrue(direct.startswith("CCDVD"))

    def test_pure_uskey_timestamp_regression_matches_corrected_oracle(self):
        """回归：纯 Python 必须包含真实毫秒时间戳及其派生的 BCD 字段，而非旧损坏值。"""
        expected = (
            "CCDVDCEROOI7u/MWfOCpUbJgfFqjkMGSebDUhbn0JeEPhZv59I+1mDujsPz+JV52Al2DLTOIcbD4BXOma5gwDFvyHGA"
            "W+8TwpmzjNEcTNCqwtDzu05iHcEze7TJNZsA14kUglotWOurJIjTYUVLlY/IbMG6mVbQvgYgj1DCbmU2JR5rpDg"
            "8f3Aptk9BPCvPw9E4RdKvCc27nsaX/pQTyLoEjK4zJ2+oDyMkp8XFAF14sgPIOUIsCo4NYE39L2a4gQOG9wEIZPVYwe"
            "LI3WB7FAC0sJrrRmbke"
        )
        with patch.dict(os.environ, {"USKEY_FIXED_TIME_MS": "1790000000123",
                                     "USKEY_FIXED_RAND": "1234567"}, clear=False):
            token = uskey.make_uskey(device_hex36="b" * 36, business_info="0" * 32)
        self.assertEqual(len(token), 288)
        self.assertEqual(token, expected)
        # 旧错误路径的固定输出（时间戳字段被写成 0）必须不再出现。
        self.assertNotIn("MGSgqLGl", token)

    # ---- frontend delivery / cache-busting ------------------------------
    def test_index_fingerprints_assets_and_static_files_require_revalidation(self):
        """发版后浏览器不能继续使用旧 app.js，否则新登录页面永远不可见。"""
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertIn("no-store", page.headers.get("cache-control", ""))
        build = page.headers.get("x-ui-build", "")
        self.assertRegex(build, r"^[0-9a-f]{12}$")
        self.assertIn(f'/static/assets/app.js?v={build}', page.text)
        self.assertIn(f'/static/assets/style.css?v={build}', page.text)
        self.assertNotIn("20261219-admin-title", page.text)
        self.assertIn('id="login-method"', self.client.get(f"/static/assets/app.js?v={build}").text)
        js = self.client.get(f"/static/assets/app.js?v={build}")
        self.assertEqual(js.status_code, 200)
        self.assertEqual(js.headers.get("cache-control"), "no-cache, max-age=0, must-revalidate")
        self.assertIn("login-method", js.text)
        self.assertIn("relogin-phone", js.text)
        self.assertIn("ph-send", js.text)
        self.assertIn("delivery_status", js.text)
        self.assertIn("delivery_notice", js.text)
        css = self.client.get(f"/static/assets/style.css?v={build}")
        self.assertEqual(css.headers.get("cache-control"), "no-cache, max-age=0, must-revalidate")
        self.assertEqual(self.client.get("/api/health").json()["ui_build"], build)


if __name__ == "__main__":
    unittest.main(verbosity=2)
