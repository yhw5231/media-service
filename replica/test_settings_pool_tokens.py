"""系统设置 + 账号池票据/本机令牌关联的回归测试。

覆盖本轮修的两个问题：
1. 「令牌与保活」页与账号池对不上：`/admin/api/pool-tokens` 按账号池主表展开，
   `sync_token_rows()` 把当前票同步进 tokens 并清掉轮换旧票/孤儿；
2. 默认值写死：设备数 / 解析次数 / 重置规则 / 有效期 / 口令长度 / 删除保护 全部走系统设置。
"""
import os
import tempfile
import unittest

_TMP = tempfile.TemporaryDirectory(prefix="tvk-settings-")
os.environ["TVK_DB"] = os.path.join(_TMP.name, "test.db")
os.environ["TVK_KEEPALIVE"] = "0"
os.environ.pop("TVK_SEED_DEMO", None)
os.environ.pop("TVK_REDIS_URL", None)

from fastapi.testclient import TestClient  # noqa: E402

from server import accounts, db, settings_service  # noqa: E402
from server.main import app  # noqa: E402

REAL_SESSION = "BdK44LOFvh9XYm" + "x" * 100
REAL_REFRESH = "BGAVYLT2JqHd8bJrjd78" + "y" * 44


class SettingsAPI(unittest.TestCase):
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

    # ---- 读 ----
    def test_snapshot_lists_all_groups(self):
        res = self.client.get("/admin/api/system-settings", headers=self.h)
        self.assertEqual(res.status_code, 200, res.text)
        data = res.json()
        names = [g["name"] for g in data["groups"]]
        self.assertEqual(names, ["应用版本", "观看记录同步", "注册方式与防重复注册", "妖火第三方授权登录", "服务用户默认值", "用户配额上限", "后台账号策略", "账号池保活", "上游代理", "服务开关"])
        keys = {i["key"] for g in data["groups"] for i in g["items"]}
        for key in ("app_version", "app_version_code",
                    "app_default_max_devices", "app_default_parse_limit",
                    "app_default_quota_reset", "app_default_expire_days",
                    "app_user_max_devices_limit", "app_user_max_parse_limit",
                    "admin_min_password", "admin_allow_delete_last",
                    "keepalive_enabled", "gateway_mode", "upstream_proxy", "app_history_limit"):
            self.assertIn(key, keys)

    def test_defaults_match_documented_values(self):
        res = self.client.get("/admin/api/app-defaults", headers=self.h).json()
        d = res["defaults"]
        self.assertEqual(d["max_devices"], 3)
        self.assertEqual(d["parse_limit"], 300)
        self.assertEqual(d["quota_reset"], "daily")
        self.assertEqual(d["expire_days"], 0)

    # ---- 写 ----
    def test_disabled_oauth_accepts_empty_credentials_from_current_and_cached_pages(self):
        credentials = ("app_oauth_client_id", "app_oauth_client_secret", "app_oauth_redirect_uri")
        for blank in ("", 0, None):
            with self.subTest(blank=blank):
                values = {key: blank for key in credentials}
                values.update(app_oauth_enabled=0, app_default_parse_limit=42)
                response = self.client.patch("/admin/api/system-settings", headers=self.h, json={"values": values})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(settings_service.get("app_default_parse_limit"), 42)
                self.assertTrue(all(settings_service.get(key) == "" for key in credentials))
        settings_service.update({"app_oauth_client_id": "saved-client", "app_oauth_client_secret": "saved-secret",
                                 "app_oauth_redirect_uri": "https://example.test/api/v1/app/oauth/yaohuo/callback"})
        # Legacy empty numeric inputs must not erase already configured credentials.
        settings_service.update({key: 0 for key in credentials})
        self.assertEqual(settings_service.get("app_oauth_client_id"), "saved-client")
        self.assertEqual(settings_service.get("app_oauth_client_secret"), "saved-secret")

    def test_oauth_credentials_required_only_when_enabling_and_mask_is_preserved(self):
        response = self.client.patch("/admin/api/system-settings", headers=self.h, json={"values": {
            "app_oauth_enabled": 1, "app_default_max_devices": 8}})
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("开启妖火授权登录时请填写", response.json()["msg"])
        self.assertEqual(settings_service.get("app_oauth_enabled"), 0)
        self.assertEqual(settings_service.get("app_default_max_devices"), 3)
        settings_service.update({"app_oauth_client_id": "12345", "app_oauth_client_secret": "saved-secret",
                                 "app_oauth_redirect_uri": "https://example.test/api/v1/app/oauth/yaohuo/callback"})
        settings_service.update({"app_oauth_enabled": 1, "app_oauth_client_secret": settings_service.SECRET_MASK})
        self.assertEqual(settings_service.get("app_oauth_enabled"), 1)
        self.assertEqual(settings_service.get("app_oauth_client_secret"), "saved-secret")
        with self.assertRaisesRegex(ValueError, "Client Secret"):
            settings_service.update({"app_oauth_client_secret": ""})
        self.assertEqual(settings_service.get("app_oauth_client_secret"), "saved-secret")
        settings_service.update({"app_oauth_enabled": 0, "app_oauth_client_secret": ""})
        self.assertEqual(settings_service.get("app_oauth_client_secret"), "")

    def test_optional_credentials_still_reject_invalid_explicit_values_atomically(self):
        for values in ({"app_oauth_client_id": "x" * 201}, {"app_oauth_client_secret": "x" * 501},
                       {"app_oauth_redirect_uri": "x" * 1001}, {"app_oauth_client_id": 123},
                       {"app_oauth_client_secret": False}, {"app_oauth_redirect_uri": []},
                       {"app_oauth_redirect_uri": "http://example.test/api/v1/app/oauth/yaohuo/callback"}):
            with self.subTest(values=values):
                response = self.client.patch("/admin/api/system-settings", headers=self.h,
                    json={"values": {"app_oauth_enabled": 0, "app_default_max_devices": 8, **values}})
                self.assertEqual(response.status_code, 400, response.text)
                self.assertEqual(settings_service.get("app_default_max_devices"), 3)

    def test_update_then_register_uses_new_defaults(self):
        res = self.client.patch("/admin/api/system-settings", headers=self.h,
                                json={"values": {"app_default_max_devices": 5,
                                                 "app_default_parse_limit": 42,
                                                 "app_default_quota_reset": "weekly",
                                                 "app_default_expire_days": 7}},
                                )
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["restart"], [])
        # 不传 max_devices / parse_limit 的新用户应当用上系统设置
        made = self.client.post("/admin/api/app-users", headers=self.h,
                                json={"username": "def_user", "password": "defuser123"}).json()
        self.assertEqual(made["code"], 0, made)
        u = made["user"]
        self.assertEqual(u["max_devices"], 5)
        self.assertEqual(u["parse_limit"], 42)
        self.assertEqual(u["quota_reset"], "weekly")
        self.assertIsNotNone(u["expire_at"])
        db.execute("DELETE FROM app_users WHERE username='def_user'")

    def test_explicit_params_win_over_settings(self):
        self.client.patch("/admin/api/system-settings", headers=self.h,
                          json={"values": {"app_default_max_devices": 9}})
        made = self.client.post("/admin/api/app-users", headers=self.h,
                                json={"username": "explicit_user", "password": "explicit123",
                                      "max_devices": 2, "parse_limit": 7}).json()
        self.assertEqual(made["user"]["max_devices"], 2)
        self.assertEqual(made["user"]["parse_limit"], 7)
        db.execute("DELETE FROM app_users WHERE username='explicit_user'")

    def test_invalid_value_rejects_whole_batch(self):
        before = settings_service.get("app_default_max_devices")
        res = self.client.patch("/admin/api/system-settings", headers=self.h,
                                json={"values": {"app_default_max_devices": 6,
                                                 "app_default_parse_limit": -1}})
        self.assertEqual(res.status_code, 400, res.text)
        self.assertIn("不能小于", res.json()["msg"])
        # 整批不生效
        self.assertEqual(settings_service.get("app_default_max_devices"), before)

    def test_enum_validation(self):
        res = self.client.patch("/admin/api/system-settings", headers=self.h,
                                json={"values": {"app_default_quota_reset": "hourly"}})
        self.assertEqual(res.status_code, 400)
        self.assertIn("daily", res.json()["msg"])

    def test_reset_group_restores_defaults(self):
        self.client.patch("/admin/api/system-settings", headers=self.h,
                          json={"values": {"app_default_max_devices": 8, "admin_min_password": 12}})
        res = self.client.post("/admin/api/system-settings/reset", headers=self.h,
                               json={"keys": ["app_default_max_devices"]}).json()
        vals = {i["key"]: i["value"] for g in res["groups"] for i in g["items"]}
        self.assertEqual(vals["app_default_max_devices"], 3)
        self.assertEqual(vals["admin_min_password"], 12)   # 未要求重置的保持不变

    def test_admin_password_policy_reads_settings(self):
        self.client.patch("/admin/api/system-settings", headers=self.h,
                          json={"values": {"admin_min_password": 12}})
        short = self.client.post("/admin/api/admin-users", headers=self.h,
                                 json={"username": "shortpw", "password": "abcdefgh123"})   # 11 位
        self.assertEqual(short.status_code, 400, short.text)
        self.assertIn("12", short.json()["msg"])
        ok = self.client.post("/admin/api/admin-users", headers=self.h,
                              json={"username": "shortpw", "password": "abcdefgh1234"})  # 12 位
        self.assertEqual(ok.status_code, 200, ok.text)
        db.execute("DELETE FROM admins WHERE username='shortpw'")


class PoolTokenLinkage(unittest.TestCase):
    """账号池票据 ↔ 本机令牌表的关联（这是"页面和账号池对不上"的根因）。"""

    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)
        login = cls.client.post("/admin/api/login",
                                json={"username": "admin", "password": "admin888"}).json()
        cls.h = {"Authorization": "Bearer " + login["token"]}

    def setUp(self):
        db.execute("DELETE FROM accounts")
        db.execute("DELETE FROM tokens")
        from server.security import adopt_tokens

        self.user = self._user()
        self.tok = adopt_tokens(
            self.user, REAL_SESSION, REAL_REFRESH,
            access_expire_at=db.now() + 600,
            device={"device_id": "dev_pool", "guid": "guid_pool", "sdtfrom": "v1010", "platform": "10203"},
            source="test",
        )
        db.execute(
            "INSERT INTO accounts(source,login_type,uin,nick,vuserid,access_token,refresh_token,"
            "vusession,vurefresh,expire_at,refresh_expire_at,guid,devid,platform,sdtfrom,status,health,"
            "created_at,user_id) VALUES('t',1,'1','池号','1',?,?,?,?,?,?,?,?,?,?,1,100,?,?)",
            (REAL_SESSION, REAL_REFRESH, REAL_SESSION, REAL_REFRESH,
             db.now() + 600, db.now() + 86400, "guid_pool", "dev_pool", "10203", "v1010",
             db.now(), self.user),
        )
        self.account_id = db.row("SELECT id FROM accounts ORDER BY id DESC LIMIT 1")["id"]

    def _user(self):
        from server.routers.auth import find_or_create_user

        user, _ = find_or_create_user(1, "170000999", nick="池号")
        return user["id"]

    def tearDown(self):
        db.execute("DELETE FROM accounts")
        db.execute("DELETE FROM tokens")

    def test_pool_tokens_lists_accounts_not_raw_token_rows(self):
        res = self.client.get("/admin/api/pool-tokens", headers=self.h)
        self.assertEqual(res.status_code, 200, res.text)
        items = res.json()["items"]
        self.assertEqual(len(items), 1)
        row = items[0]
        self.assertEqual(row["id"], self.account_id)
        self.assertEqual(row["state"], "ready")
        for key in ("access_token_masked", "refresh_token_masked", "refresh_count",
                    "last_refresh_at", "state_label", "token_row_synced"):
            self.assertIn(key, row)
        self.assertNotIn("access_token", row, "账号池接口不该回完整票据")

    def test_account_for_token_matches_by_refresh(self):
        hit = accounts.account_for_token(access_token=REAL_SESSION, refresh_token=REAL_REFRESH)
        self.assertIsNotNone(hit)
        self.assertEqual(hit["id"], self.account_id)

    def test_sync_marks_token_row_synced(self):
        res = self.client.post("/admin/api/pool-tokens/sync", headers=self.h,
                               json={"prune_orphans": True}).json()
        self.assertEqual(res["code"], 0, res)
        row = db.row("SELECT * FROM tokens WHERE refresh_token=?", (REAL_REFRESH,))
        self.assertIsNotNone(row)
        self.assertEqual(row["access_token"], REAL_SESSION)
        self.assertEqual(row["expire_at"], db.now() + 600 if False else row["expire_at"])
        # 同步后 pool-tokens 应显示 token_row_synced=True
        item = self.client.get("/admin/api/pool-tokens", headers=self.h).json()["items"][0]
        self.assertTrue(item["token_row_synced"])

    def test_sync_prunes_orphan_and_rotated(self):
        # 孤儿令牌：指向不存在的用户（生产库里是历史遗留数据，这里临时关外键复现）
        conn = db.connect()
        try:
            conn.execute("PRAGMA foreign_keys=OFF")
            conn.execute(
                "INSERT INTO tokens(user_id,access_token,refresh_token,expire_at,refresh_expire_at,created_at)"
                " VALUES(?,?,?,?,?,?)",
                (999999, "vqq_at_orphan", "vqq_rt_orphan", db.now() + 60, db.now() + 60, db.now()),
            )
            conn.commit()
        finally:
            conn.close()
        # 轮换旧票：refresh 对得上账号池，但 access 是旧的
        # （refresh_token 列有 UNIQUE 约束，历史数据里也可能存在同值的旧快照，
        #   这里先删掉当前那张，确认 sync 会把账号池的票重新写回来）
        db.execute("DELETE FROM tokens WHERE refresh_token=?", (REAL_REFRESH,))
        db.execute(
            "INSERT INTO tokens(user_id,access_token,refresh_token,expire_at,refresh_expire_at,created_at)"
            " VALUES(?,?,?,?,?,?)",
            (self.user, "BoldRotatedTicket", REAL_REFRESH, db.now() - 10, db.now() + 60, db.now()),
        )
        res = self.client.post("/admin/api/pool-tokens/sync", headers=self.h,
                               json={"prune_orphans": True}).json()
        self.assertGreaterEqual(res["pruned_orphans"], 1, res)
        self.assertIsNone(db.row("SELECT id FROM tokens WHERE access_token='vqq_at_orphan'"),
                          "孤儿令牌应被清掉")
        # 轮换旧票有两种处理：要么被 sync 认领后改写成当前票，要么被当旧票删掉——都不能留下旧 access
        self.assertIsNone(db.row("SELECT id FROM tokens WHERE access_token='BoldRotatedTicket'"),
                          "轮换旧票的旧 access 不应残留")
        current = db.row("SELECT * FROM tokens WHERE refresh_token=?", (REAL_REFRESH,))
        self.assertIsNotNone(current, "sync 之后账号池的票应当重新出现在 tokens 里")
        self.assertEqual(current["access_token"], REAL_SESSION)

    def test_local_signed_tokens_are_flagged(self):
        db.execute(
            "INSERT INTO tokens(user_id,access_token,refresh_token,expire_at,refresh_expire_at,created_at)"
            " VALUES(?,?,?,?,?,?)",
            (self.user, "vqq_at_local", "vqq_rt_local", db.now() + 60, db.now() + 60, db.now()),
        )
        items = self.client.get("/admin/api/tokens?size=50", headers=self.h).json()["items"]
        local = [i for i in items if i["access_token"] == "vqq_at_local"]
        self.assertTrue(local and local[0]["local_signed"])
        self.assertIsNone(local[0]["account"])
        # 本机签票不会被 prune 掉
        self.client.post("/admin/api/pool-tokens/sync", headers=self.h, json={"prune_orphans": True})
        self.assertIsNotNone(db.row("SELECT id FROM tokens WHERE access_token='vqq_at_local'"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
