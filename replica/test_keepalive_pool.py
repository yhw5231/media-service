"""账号池保活语义 + 迁移（导出/导入）回归：`pytest replica/test_keepalive_pool.py`。

覆盖的是本轮真正翻车过的几个点：

1. **续期失败不能伪装成"令牌仍有效"**：网络失败 → `refresh_failed`（保留原票、不扣健康度）；
   上游明确拒绝 → `failed` + `status=-1`（需重新扫码）；
2. **真实续期必须落库**：`Account/Refresh` 轮换 vsession，成功后新票要立刻写回账号行；
3. **导出/导入要保住设备身份**：guid/devid/qimei36/qimei16/vusession/vurefresh 原样搬迁，
   换机后无需重新登录；重复导入默认跳过，`overwrite` 模式覆盖。
"""
import os
import tempfile
import time
import unittest
from unittest.mock import patch

_TMP = tempfile.TemporaryDirectory(prefix="tvk-keepalive-")
os.environ["TVK_DB"] = os.path.join(_TMP.name, "test.db")
os.environ["TVK_QIMEI_LOCAL"] = "1"
os.environ["TVK_KEEPALIVE"] = "0"          # 单元测试里不要真的起定时续期
os.environ.pop("TVK_REDIS_URL", None)

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from server import accounts, db  # noqa: E402
from server.main import app  # noqa: E402
from test_support import has_live_account, requires_live

GUID = "0123456789abcdef0123456789abcdef"
QIMEI36 = "a" * 36
REAL_SESSION = "BdK44LOFvh9XYm" + "x" * 100      # 118B，形态与真实 vsession 一致
REAL_REFRESH = "BGAVYLT2JqHd8bJrjd78" + "y" * 44  # 66B，形态与真实 vurefresh 一致


def _varint(value: int) -> bytes:
    out = bytearray()
    while True:
        part = value & 0x7F
        value >>= 7
        out.append(part | (0x80 if value else 0))
        if not value:
            return bytes(out)


def _field(number: int, value) -> bytes:
    if isinstance(value, int):
        return _varint(number << 3) + _varint(value)
    raw = value if isinstance(value, bytes) else str(value).encode()
    return _varint((number << 3) | 2) + _varint(len(raw)) + raw


def _refresh_response(vuid: int, session: str, expire: int, refresh: str) -> bytes:
    """构造 Account/Refresh 的成功响应（字段含义见 docs/25 §2）。"""
    return b"".join([
        _field(1, vuid),
        _field(2, session),
        _field(3, expire),
        _field(4, refresh),
        _field(5, "appid=101795054, openid=6D25376B9CCF5B84BA6251A258A6A1D7"),
        _field(6, "https://tvpic.gtimg.cn/head/2520f6b58421f256e03b9a1664fef185.jpg"),
        _field(9, 7200),
    ])


class _FakeResponse:
    def __init__(self, status_code=200, content=b"", headers=None):
        self.status_code = status_code
        self.content = content
        self.headers = headers or {}


class _FakeClient:
    def __init__(self, response):
        self._response = response

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def post(self, *args, **kwargs):
        if isinstance(self._response, Exception):
            raise self._response
        return self._response


def _new_account(**overrides):
    """往池子里塞一个"真实凭证形态"的账号，返回落库后的行。"""
    now = db.now()
    values = {
        "source": "test",
        "login_type": 1,
        "uin": "160000001",
        "openid": "",
        "nick": "测试号",
        "avatar": "",
        "vuserid": "160000001",
        "access_token": REAL_SESSION,
        "refresh_token": REAL_REFRESH,
        "vusession": REAL_SESSION,
        "vurefresh": REAL_REFRESH,
        "expire_at": now - 10,              # 已过期：ensure_token 会去续期
        "refresh_expire_at": now + 86400 * 30,
        "guid": GUID,
        "devid": "dev_" + GUID[:12],
        "device_model": "Pixel 8",
        "platform": "10201",
        "sdtfrom": "v1010",
        "qimei": QIMEI36,
        "qimei16": QIMEI36[:16],
        "status": 1,
        "health": 100,
        "created_at": now,
        "remark": "test",
    }
    values.update(overrides)
    columns = ", ".join(values)
    marks = ",".join("?" * len(values))
    new_id = db.execute(f"INSERT INTO accounts({columns}) VALUES({marks})", tuple(values.values()))
    return accounts.get(new_id)


class KeepaliveSemantics(unittest.TestCase):
    def setUp(self):
        db.execute("DELETE FROM accounts")

    def test_network_failure_keeps_credential_and_health(self):
        row = _new_account()
        with patch.object(accounts, "refresh_real",
                          return_value={"ok": False, "kind": "network",
                                        "error": "ConnectTimeout: timed out"}):
            _, state = accounts.ensure_token(row)
        self.assertEqual(state, "refresh_failed")
        fresh = accounts.get(row["id"])
        self.assertEqual(fresh["status"], 1, "临时失败不能停用账号")
        self.assertEqual(fresh["health"], 100, "临时失败不能扣健康度")
        self.assertEqual(fresh["access_token"], REAL_SESSION, "临时失败必须保留原票")
        self.assertIn("重试", fresh["last_error"])

    def test_upstream_rejection_marks_account_invalid(self):
        row = _new_account()
        with patch.object(accounts, "refresh_real",
                          return_value={"ok": False, "kind": "upstream",
                                        "error": "HTTP 200 · trpc 1110002 登录态异常"}):
            _, state = accounts.ensure_token(row)
        self.assertEqual(state, "failed")
        fresh = accounts.get(row["id"])
        self.assertEqual(fresh["status"], -1)
        self.assertIn("重新扫码", fresh["last_error"])

    def test_valid_token_is_untouched(self):
        row = _new_account(expire_at=db.now() + 3600)
        with patch.object(accounts, "refresh_real") as fake:
            _, state = accounts.ensure_token(row)
        self.assertEqual(state, "ok")
        fake.assert_not_called()

    def test_refresh_real_persists_rotated_session(self):
        row = _new_account()
        new_session = "C" * 118
        new_expire = db.now() + 7200
        response = _FakeResponse(content=_refresh_response(int(row["vuserid"]), new_session,
                                                          new_expire, REAL_REFRESH))
        with patch.object(httpx, "Client", lambda *a, **k: _FakeClient(response)):
            got = accounts.refresh_real(row)
        self.assertTrue(got.get("ok"), got)
        fresh = accounts.get(row["id"])
        # 轮换后的票必须落库，否则旧票已被上游作废、账号会静默变砖
        self.assertEqual(fresh["access_token"], new_session)
        self.assertEqual(fresh["vusession"], new_session)
        self.assertEqual(fresh["vurefresh"], REAL_REFRESH)
        self.assertEqual(fresh["expire_at"], new_expire)
        self.assertEqual(fresh["last_error"], "")
        self.assertGreaterEqual(fresh["health"], 100)

    def test_refresh_network_exception_is_transient(self):
        row = _new_account()
        with patch.object(httpx, "Client",
                          lambda *a, **k: _FakeClient(httpx.ConnectTimeout("boom"))):
            got = accounts.refresh_real(row)
        self.assertFalse(got.get("ok"))
        self.assertEqual(got.get("kind"), "network")

    def test_lead_triggers_refresh_before_expiry(self):
        """真实 vsession 只有 2 小时：剩余 10 分钟时就要续，不能等到过期。"""
        row = _new_account(uin="160000006", expire_at=db.now() + 600)
        with patch.object(accounts, "refresh_real",
                          return_value={"ok": True, "vusession": "Z", "vurefresh": "R",
                                        "expire": db.now() + 7200}) as fake:
            _, state = accounts.ensure_token(row, refresh_before=1800)
        self.assertEqual(state, "refreshed")
        fake.assert_called_once()

    def test_keepalive_tick_only_touches_due_accounts(self):
        due = _new_account(uin="160000002", expire_at=db.now() + 60)          # 快过期
        fresh = _new_account(uin="160000003", expire_at=db.now() + 7200)      # 还新鲜
        with patch.object(accounts, "refresh_real",
                          return_value={"ok": True, "vusession": "Z", "vurefresh": "R",
                                        "expire": db.now() + 7200}) as fake:
            result = accounts.keepalive_tick()
        self.assertEqual(result["due"], 1, result)
        self.assertEqual(result["batch"], 1)
        self.assertEqual([item["id"] for item in result["items"]], [due["id"]])
        self.assertEqual(fake.call_count, 1, "新鲜账号不该被反复轮换")
        self.assertIsNotNone(accounts.get(fresh["id"]))

    def test_force_tick_refreshes_even_fresh_accounts(self):
        _new_account(uin="160000005", expire_at=db.now() + 7200)
        with patch.object(accounts, "refresh_real",
                          return_value={"ok": True, "vusession": "Z", "vurefresh": "R",
                                        "expire": db.now() + 7200}) as fake:
            result = accounts.keepalive_tick(force=True)
        self.assertEqual(result["batch"], 1, result)
        self.assertEqual(fake.call_count, 1, "force=true 必须真的续期，而不是返回'仍有效'")

    def test_batch_isolates_single_account_crash(self):
        _new_account(uin="160000004")

        def boom(_row, **_kwargs):
            raise RuntimeError("上游解析炸了")

        with patch.object(accounts, "ensure_token", side_effect=boom):
            result = accounts.refresh_all()
        self.assertEqual(result["checked"], 1)
        self.assertEqual(result["failed"], 1)
        self.assertIn("上游解析炸了", result["items"][0]["error"])



class PoolMigration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)
        login = cls.client.post("/admin/api/login",
                                json={"username": "admin", "password": "admin888"}).json()
        cls.admin = {"Authorization": "Bearer " + login["token"]}

    def setUp(self):
        db.execute("DELETE FROM accounts")
        from server import security
        from server.routers.auth import find_or_create_user

        user, _ = find_or_create_user(1, "170000001", nick="迁移测试号")
        security.adopt_tokens(
            user["id"], REAL_SESSION, REAL_REFRESH,
            access_expire_at=db.now() + 3600,
            refresh_expire_at=db.now() + 86400 * 30,
            device={"device_id": "dev_" + GUID[:12], "guid": GUID,
                    "sdtfrom": "v1010", "platform": "10201"},
            source="test")
        self.row = _new_account(uin="170000001", nick="迁移测试号",
                                vuserid="170000001", user_id=user["id"])

    def test_export_contains_credential_and_identity(self):
        res = self.client.post("/admin/api/accounts/export", headers=self.admin, json={})
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual(body["count"], 1)
        item = body["bundle"]["accounts"][0]
        self.assertEqual(item["account"]["access_token"], REAL_SESSION)
        self.assertEqual(item["identity"]["guid"], GUID)
        self.assertEqual(item["identity"]["qimei36"], QIMEI36)
        self.assertEqual(item["identity"]["devid"], "dev_" + GUID[:12])
        self.assertEqual(item["user"]["uin"], "170000001")
        self.assertTrue(item["tokens"], "本地令牌也要导出，换机后才能用同一张票")

    def test_import_restores_account_without_relogin(self):
        bundle = self.client.post("/admin/api/accounts/export",
                                  headers=self.admin, json={}).json()["bundle"]
        db.execute("DELETE FROM accounts")
        self.assertEqual(db.row("SELECT COUNT(*) c FROM accounts")["c"], 0)

        res = self.client.post("/admin/api/accounts/import-bundle", headers=self.admin,
                               json={"bundle": bundle, "mode": "merge"})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["result"]["imported"], 1)
        restored = db.row("SELECT * FROM accounts WHERE uin='170000001'")
        self.assertIsNotNone(restored)
        for field, expected in (("guid", GUID), ("devid", "dev_" + GUID[:12]),
                                ("qimei", QIMEI36), ("access_token", REAL_SESSION),
                                ("vurefresh", REAL_REFRESH), ("status", 1),
                                ("health", 100)):
            self.assertEqual(restored[field], expected, field)
        # 设备身份表也要在，网关取流才会用同一组 guid/qimei
        from server import identity
        ident = identity.get(GUID)
        self.assertIsNotNone(ident)
        self.assertEqual(ident["qimei36"], QIMEI36)
        # 本地令牌表：换机后 /api/v1/auth/* 的 Bearer 依旧可校验
        self.assertIsNotNone(db.row("SELECT id FROM tokens WHERE access_token=?", (REAL_SESSION,)))

    def test_reimport_is_idempotent(self):
        bundle = self.client.post("/admin/api/accounts/export",
                                  headers=self.admin, json={}).json()["bundle"]
        first = self.client.post("/admin/api/accounts/import-bundle", headers=self.admin,
                                 json={"bundle": bundle}).json()["result"]
        self.assertEqual(first["skipped"], 1)
        self.assertEqual(db.row("SELECT COUNT(*) c FROM accounts")["c"], 1)

    def test_overwrite_mode_updates_existing_row(self):
        bundle = self.client.post("/admin/api/accounts/export",
                                  headers=self.admin, json={}).json()["bundle"]
        bundle["accounts"][0]["account"]["health"] = 42
        bundle["accounts"][0]["account"]["remark"] = "覆盖测试"
        result = self.client.post("/admin/api/accounts/import-bundle", headers=self.admin,
                                  json={"bundle": bundle, "mode": "overwrite"}).json()["result"]
        self.assertEqual(result["updated"], 1)
        restored = db.row("SELECT * FROM accounts WHERE uin='170000001'")
        self.assertEqual(restored["health"], 42)
        self.assertEqual(restored["remark"], "覆盖测试")
        self.assertEqual(db.row("SELECT COUNT(*) c FROM accounts")["c"], 1)

    def test_import_rejects_foreign_json(self):
        res = self.client.post("/admin/api/accounts/import-bundle", headers=self.admin,
                               json={"bundle": {"kind": "something-else", "accounts": [{"uin": "1"}]}})
        self.assertEqual(res.status_code, 400)

    def test_keepalive_status_and_config(self):
        # 保活总开关以 service_settings 优先（后台可改），其次才看 KEEPALIVE_ENABLED。
        # 注意：pytest 会保存/还原 `os.environ`，本模块顶部设置的 TVK_KEEPALIVE=0
        # 在同一进程里先 import 过别的测试模块时不一定生效；所以这里直接把模块常量
        # patch 成 False，断言的是"后台展示口径"，不依赖环境变量的时序。
        from unittest.mock import patch as _patch

        from server import keepalive_worker

        was_running = keepalive_worker.running()
        keepalive_worker.stop()
        try:
            db.execute("DELETE FROM service_settings WHERE key='keepalive_enabled'")
            with _patch.object(keepalive_worker, "KEEPALIVE_ENABLED", False):
                res = self.client.get("/admin/api/keepalive", headers=self.admin)
                self.assertEqual(res.status_code, 200, res.text)
                keepalive = res.json()["keepalive"]
                self.assertIn("enabled", keepalive)
                self.assertIn("due", keepalive)
                self.assertFalse(keepalive["enabled"], "关闭 KEEPALIVE_ENABLED 后后台应显示已关闭")

            res = self.client.post("/admin/api/keepalive/config", headers=self.admin,
                                   json={"interval": 120, "lead": 900})
            self.assertEqual(res.status_code, 200, res.text)
            cfg = res.json()["config"]
            self.assertEqual(cfg["interval"], 120)
            self.assertEqual(cfg["lead"], 900)
        finally:
            db.execute("DELETE FROM service_settings WHERE key IN ('keepalive_interval','keepalive_lead')")
            db.execute("DELETE FROM service_settings WHERE key='keepalive_enabled'")
            if was_running:
                keepalive_worker.start()

    def test_keepalive_run_reports_transient_failure(self):
        with patch.object(accounts, "refresh_real",
                          return_value={"ok": False, "kind": "network", "error": "timeout"}):
            res = self.client.post("/admin/api/keepalive/run", headers=self.admin,
                                   json={"force": True})
        self.assertEqual(res.status_code, 200, res.text)
        result = res.json()["result"]
        self.assertEqual(result["transient"], 1)
        self.assertEqual(result["failed"], 0)
        self.assertEqual(accounts.get(self.row["id"])["status"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
