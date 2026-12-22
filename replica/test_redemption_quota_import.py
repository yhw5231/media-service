"""Quota-boost redemption codes and type-aware batch restore regressions.

All tests use an isolated SQLite database. No real accounts or network calls are used.
"""
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

_TMP = tempfile.TemporaryDirectory(prefix="tvk-redemption-quota-")
os.environ["TVK_DB"] = os.path.join(_TMP.name, "test.db")
os.environ["TVK_KEEPALIVE"] = "0"
os.environ.pop("TVK_REDIS_URL", None)

from fastapi.testclient import TestClient
from server.main import app
from server import appusers, db, membership, settings_service
from server.authorization import _period, consume_quota


class RedemptionQuotaImport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)
        login = cls.client.post("/admin/api/login", json={"username": "admin", "password": "admin888"}).json()
        cls.admin = {"Authorization": "Bearer " + login["token"]}

    def setUp(self):
        for table in ("redemption_uses", "redemption_codes", "point_ledger", "user_subscriptions",
                      "subscription_plans", "request_logs", "service_settings"):
            db.execute("DELETE FROM " + table)
        for user in db.rows("SELECT id FROM app_users"):
            appusers.delete(user["id"])
        self.user, _ = appusers.register("quota_member_one", "password123")
        self.other, _ = appusers.register("quota_member_two", "password123")
        self.headers = {"Authorization": "Bearer " + appusers.issue_session(self.user["id"])["token"]}
        self.other_headers = {"Authorization": "Bearer " + appusers.issue_session(self.other["id"])["token"]}
        self.plan = membership.save_plan({"name": "月度套餐", "price_points": 100, "duration_days": 30,
            "max_devices": 5, "parse_limit": 900, "quota_reset": "weekly"})

    def quota_code(self, **fields):
        values = {"kind": "quota", "add_devices": 1, "add_parse_limit": 100, **fields}
        return membership.create_codes(values, "admin")["codes"][0]

    def effective(self, user_id):
        return appusers.public(appusers.get(user_id))

    def import_http(self, **fields):
        return self.client.post("/admin/api/redemption-codes/import", headers=self.admin, json=fields)

    # ------------------------------------------------------------------ quota codes
    def test_generation_validates_and_hashes_quota_codes(self):
        made = membership.create_codes({"kind": "quota", "add_devices": 2, "add_parse_limit": 150,
            "count": 2, "max_uses": 3, "expire_days": 7}, "admin")
        self.assertEqual((made["kind"], len(made["codes"]), made["max_uses"]), ("quota", 2, 3))
        self.assertEqual(len(set(made["codes"])), 2)
        row = db.row("SELECT * FROM redemption_codes ORDER BY id LIMIT 1")
        raw = made["codes"][0].replace("-", "")
        self.assertEqual((row["kind"], row["add_devices"], row["add_parse_limit"], row["parse_period"], row["points"]),
                         ("quota", 2, 150, "daily", 0))
        self.assertEqual((row["max_uses"], row["used_count"], row["status"], row["plan_id"]), (3, 0, 1, None))
        self.assertEqual(row["code_hash"], membership.code_hash(raw))
        self.assertEqual(row["code_hint"], raw[-4:])
        self.assertEqual(row["expires_at"], made["expires_at"])
        self.assertAlmostEqual(row["expires_at"], db.now() + 7 * 86400, delta=3)
        self.assertNotIn(raw, json.dumps(dict(row)))

        listed = self.client.get("/admin/api/redemption-codes", headers=self.admin).json()
        item = listed["items"][0]
        self.assertEqual((item["kind"], item["add_devices"], item["add_parse_limit"], item["parse_period"], item["state"]),
                         ("quota", 2, 150, "daily", "unused"))
        self.assertNotIn("code_hash", item)
        self.assertNotIn(raw, json.dumps(listed))

        only_devices = self.quota_code(add_devices=3, add_parse_limit=0)
        only_parses = self.quota_code(add_devices=0, add_parse_limit=8)
        self.assertTrue(only_devices and only_parses)

    def test_invalid_quota_benefits_never_insert_rows(self):
        invalid = [
            {"add_devices": 0, "add_parse_limit": 0},
            {"add_devices": -1, "add_parse_limit": 5},
            {"add_devices": 1, "add_parse_limit": -5},
            {"add_devices": True, "add_parse_limit": 5},
            {"add_devices": 1.5, "add_parse_limit": 5},
            {"add_devices": 10001, "add_parse_limit": 5},
            {"add_devices": 1, "add_parse_limit": 1000001},
            {"add_devices": 1, "add_parse_limit": 5, "max_uses": 0},
            {"add_devices": 1, "add_parse_limit": 5, "expire_days": -1},
            {"add_devices": 1, "add_parse_limit": 5, "count": 101},
            {"add_devices": 1, "add_parse_limit": 5, "parse_period": "yearly"},
        ]
        for fields in invalid:
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                membership.create_codes({"kind": "quota", **fields}, "admin")
        self.assertEqual(db.row("SELECT COUNT(*) c FROM redemption_codes")["c"], 0)
        with self.assertRaises(ValueError):
            membership.create_codes({"kind": "unknown"}, "admin")

    def test_redeem_adds_existing_quotas_without_touching_usage_or_expiry(self):
        self.adjust_points = membership.adjust_points(self.user["id"],
            {"amount": 25, "remark": "初始积分", "request_id": "quota-adjust-1"}, "admin")
        appusers.update(self.user["id"], {"max_devices": 2, "parse_limit": 100, "quota_reset": "weekly",
                                          "expire_at": db.now() + 8 * 86400})
        db.execute("UPDATE app_users SET parse_used=60,quota_period=?,request_count=17 WHERE id=?",
                   (_period("weekly"), self.user["id"]))
        before = appusers.get(self.user["id"])
        code = self.quota_code(add_devices=2, add_parse_limit=50, max_uses=2)
        result = membership.redeem(self.user["id"], code.lower())
        self.assertEqual((result["kind"], result["parse_period"]), ("quota", "daily"))
        self.assertEqual((result["quota"]["max_devices"], result["quota"]["parse_limit"], result["quota"]["unlimited"]),
                         (4, 150, False))
        self.assertEqual(result["quota"]["parse_used"], 60)
        self.assertEqual(result["quota"]["remaining"], 90)
        self.assertEqual(sum(bucket["bonus_limit"] for bucket in result["quota"]["parse_buckets"]), 50)
        self.assertEqual({key: result[key] for key in ("requested", "applied", "limits", "capped", "warnings")}, {
            "requested": {"add_devices": 2, "add_parse_limit": 50},
            "applied": {"add_devices": 2, "add_parse_limit": 50},
            "limits": {"max_devices": 10000, "parse_limit": 1000000},
            "capped": {"devices": False, "parse_limit": False}, "warnings": []})
        after = appusers.get(self.user["id"])
        effective = self.effective(self.user["id"])
        self.assertEqual((effective["max_devices"], effective["parse_limit"], after["parse_used"]),
                         (4, 150, 60))
        for key in ("points", "quota_reset", "quota_period", "expire_at", "subscription_id", "request_count"):
            self.assertEqual(after[key], before[key], key)
        self.assertEqual(db.row("SELECT COUNT(*) c FROM point_ledger")["c"], 1)
        self.assertEqual(db.row("SELECT COUNT(*) c FROM user_subscriptions")["c"], 0)
        code_row = db.row("SELECT * FROM redemption_codes")
        self.assertEqual((code_row["used_count"], code_row["redeemed_by"], code_row["redeemed_username"]),
                         (1, self.user["id"], self.user["username"]))
        use = db.row("SELECT * FROM redemption_uses")
        self.assertEqual((use["code_id"], use["user_id"], use["purpose"]), (code_row["id"], self.user["id"], "redeem"))

        me = self.client.get("/api/v1/app/me", headers=self.headers).json()["user"]
        self.assertEqual((me["max_devices"], me["parse_limit"], me["parse_used"]), (4, 150, 60))
        self.assertEqual((me["parse_quota"]["limit"], me["parse_quota"]["remaining"], me["quota"]["max_devices"]),
                         (150, 90, 4))
        with self.assertRaisesRegex(ValueError, "已使用过"):
            membership.redeem(self.user["id"], code)
        effective = self.effective(self.user["id"])
        self.assertEqual((effective["max_devices"], effective["parse_limit"]), (4, 150))

    def test_increments_actually_allow_more_devices_and_parses(self):
        appusers.update(self.user["id"], {"max_devices": 1, "parse_limit": 2, "quota_reset": "daily"})
        db.execute("UPDATE app_users SET parse_used=0,quota_period=? WHERE id=?",
                   (_period("daily"), self.user["id"]))
        first, state = appusers.ensure_device(appusers.get(self.user["id"]), "device-a")
        self.assertEqual((state, first["device_id"]), ("created", "device-a"))
        second, state = appusers.ensure_device(appusers.get(self.user["id"]), "device-b")
        self.assertIsNone(second)
        self.assertEqual(state, "limit")

        code = self.quota_code(add_devices=1, add_parse_limit=3)
        membership.redeem(self.user["id"], code)
        third, state = appusers.ensure_device(appusers.get(self.user["id"]), "device-b")
        self.assertEqual((state, third["device_id"]), ("created", "device-b"))
        self.assertEqual(appusers.device_count(self.user["id"]), 2)
        self.assertEqual(appusers.ensure_device(appusers.get(self.user["id"]), "device-c")[1], "limit")
        results = [consume_quota(appusers.get(self.user["id"]))[0] for _ in range(6)]
        self.assertEqual(results, [True, True, True, True, True, False])
        self.assertEqual(appusers.quota_status(appusers.get(self.user["id"]))["remaining"], 0)

    def test_unlimited_accounts_and_maximum_caps_clamp_then_block(self):
        appusers.update(self.user["id"], {"max_devices": 0, "parse_limit": 100})
        devices_only = self.quota_code(add_devices=2, add_parse_limit=0)
        with self.assertRaisesRegex(ValueError, "设备数已不限"):
            membership.redeem(self.user["id"], devices_only)
        row = db.row("SELECT * FROM redemption_codes")
        self.assertEqual(row["used_count"], 0)
        self.assertEqual(db.row("SELECT COUNT(*) c FROM redemption_uses")["c"], 0)
        mixed = self.quota_code(add_devices=1, add_parse_limit=20)
        result = membership.redeem(self.user["id"], mixed)
        self.assertEqual((result["quota"]["max_devices"], result["quota"]["parse_limit"], result["quota"]["unlimited"]),
                         (0, 120, True))
        self.assertEqual(result["applied"], {"add_devices": 0, "add_parse_limit": 20})
        self.assertEqual((self.effective(self.user["id"])["max_devices"], self.effective(self.user["id"])["parse_limit"]),
                         (0, 120))
        # The pure device code remains available for an account with a finite device quota.
        membership.redeem(self.other["id"], devices_only)
        self.assertEqual(self.effective(self.other["id"])["max_devices"], 5)

        db.execute("UPDATE app_users SET bonus_devices=0 WHERE id=?", (self.other["id"],))
        appusers.update(self.other["id"], {"max_devices": 9999, "parse_limit": 999990})
        over_both = self.quota_code(add_devices=2, add_parse_limit=20)
        result = membership.redeem(self.other["id"], over_both)
        self.assertEqual((result["quota"]["max_devices"], result["quota"]["parse_limit"], result["quota"]["unlimited"]),
                         (10000, 1000000, False))
        self.assertEqual(result["requested"], {"add_devices": 2, "add_parse_limit": 20})
        self.assertEqual(result["applied"], {"add_devices": 1, "add_parse_limit": 10})
        self.assertEqual(result["limits"], {"max_devices": 10000, "parse_limit": 1000000})
        self.assertEqual(result["capped"], {"devices": True, "parse_limit": True})
        self.assertEqual(result["warnings"], [
            "设备数最高只能提升到上限 10000 台，本次实际增加 1 台",
            "解析次数最高只能提升到上限 1000000 次，本次实际增加 10 次"])
        self.assertEqual((self.effective(self.other["id"])["max_devices"], self.effective(self.other["id"])["parse_limit"]),
                         (10000, 1000000))
        self.assertEqual(db.row("SELECT used_count FROM redemption_codes WHERE code_hash=?",
                                (membership.code_hash(over_both),))["used_count"], 1)

        # At the cap the same kind of code is rejected without being consumed or changing the account.
        blocked_cases = [
            (self.quota_code(add_devices=1, add_parse_limit=0), "设备数已达上限（10000 台）"),
            (self.quota_code(add_devices=0, add_parse_limit=1), "解析次数已达上限（1000000 次）"),
            (self.quota_code(add_devices=1, add_parse_limit=1), "设备数已达上限（10000 台）、解析次数已达上限（1000000 次）"),
        ]
        for blocked_code, message in blocked_cases:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message) as raised:
                membership.redeem(self.other["id"], blocked_code)
            self.assertIn("不支持继续兑换", str(raised.exception))
            self.assertEqual(db.row("SELECT used_count FROM redemption_codes WHERE code_hash=?",
                                    (membership.code_hash(blocked_code),))["used_count"], 0)
        self.assertEqual((self.effective(self.other["id"])["max_devices"], self.effective(self.other["id"])["parse_limit"]),
                         (10000, 1000000))
        self.assertEqual(db.row("SELECT COUNT(*) c FROM redemption_uses WHERE user_id=?", (self.other["id"],))["c"], 2)

    def test_parallel_redemptions_apply_each_users_increment_once(self):
        third, _ = appusers.register("quota_member_three", "password123")
        ids = [self.user["id"], self.other["id"], third["id"]]
        for uid in ids:
            appusers.update(uid, {"max_devices": 3, "parse_limit": 100})
        code = self.quota_code(add_devices=1, add_parse_limit=20, max_uses=2)

        def use(uid):
            try:
                return membership.redeem(uid, code)
            except ValueError:
                return None

        with ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(use, ids))
        self.assertEqual(sum(result is not None for result in results), 2)
        users = [self.effective(uid) for uid in ids]
        self.assertEqual(sum(user["max_devices"] for user in users), 3 * 3 + 2)
        self.assertEqual(sum(user["parse_limit"] for user in users), 3 * 100 + 2 * 20)
        row = db.row("SELECT used_count,max_uses FROM redemption_codes")
        self.assertEqual((row["used_count"], row["max_uses"]), (2, 2))
        self.assertEqual(db.row("SELECT COUNT(*) c FROM redemption_uses")["c"], 2)

    def test_quota_code_can_be_redeemed_once_during_registration(self):
        code = self.quota_code(add_devices=2, add_parse_limit=50)
        user, msg = appusers.register("quota_new_member", "password123", source="normal",
            ip="127.0.0.1", device_id="register-device", registration_code=code)
        self.assertEqual(msg, "ok")
        self.assertIsNotNone(user)
        effective = appusers.public(user)
        self.assertEqual((effective["max_devices"], effective["parse_limit"], effective["points"]), (5, 350, 0))
        self.assertEqual(db.row("SELECT used_count FROM redemption_codes")["used_count"], 1)
        with self.assertRaises(ValueError):
            membership.redeem(user["id"], code)
        self.assertEqual((self.effective(user["id"])["max_devices"], self.effective(user["id"])["parse_limit"]),
                         (5, 350))

    # -------------------------------------------------------------- configured caps
    def test_system_settings_define_validate_and_reset_quota_caps(self):
        response = self.client.get("/admin/api/system-settings", headers=self.admin)
        self.assertEqual(response.status_code, 200, response.text)
        groups = {group["name"]: group for group in response.json()["groups"]}
        self.assertIn("用户配额上限", groups)
        items = {item["key"]: item for item in groups["用户配额上限"]["items"]}
        self.assertEqual(set(items), {"app_user_max_devices_limit", "app_user_max_parse_limit"})
        self.assertEqual((items["app_user_max_devices_limit"]["label"], items["app_user_max_devices_limit"]["value"],
                          items["app_user_max_devices_limit"]["minimum"], items["app_user_max_devices_limit"]["maximum"]),
                         ("用户设备数上限", 10000, 1, 10000))
        self.assertEqual((items["app_user_max_parse_limit"]["label"], items["app_user_max_parse_limit"]["value"],
                          items["app_user_max_parse_limit"]["minimum"], items["app_user_max_parse_limit"]["maximum"]),
                         ("用户解析次数上限", 1000000, 1, 1000000))
        self.assertEqual(settings_service.user_quota_limits(), (10000, 1000000))

        response = self.client.patch("/admin/api/system-settings", headers=self.admin,
                                     json={"values": {"app_user_max_devices_limit": 5, "app_user_max_parse_limit": 500}})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["restart"], [])
        values = {item["key"]: item for group in response.json()["groups"] for item in group["items"]}
        self.assertEqual((values["app_user_max_devices_limit"]["value"], values["app_user_max_devices_limit"]["source"],
                          values["app_user_max_parse_limit"]["value"], values["app_user_max_parse_limit"]["source"]),
                         (5, "override", 500, "override"))
        self.assertEqual((settings_service.user_max_devices_limit(), settings_service.user_max_parse_limit()), (5, 500))
        self.assertEqual(settings_service.user_quota_limits(), (5, 500))

        invalid = [
            {"app_user_max_devices_limit": 0},
            {"app_user_max_devices_limit": -1},
            {"app_user_max_devices_limit": 10001},
            {"app_user_max_devices_limit": 1.5},
            {"app_user_max_devices_limit": "abc"},
            {"app_user_max_parse_limit": 0},
            {"app_user_max_parse_limit": 1000001},
            {"app_user_max_parse_limit": "1.2"},
        ]
        for bad in invalid:
            with self.subTest(bad=bad):
                response = self.client.patch("/admin/api/system-settings", headers=self.admin,
                                             json={"values": {"app_user_max_devices_limit": 6, **bad}})
                self.assertEqual(response.status_code, 400, response.text)
                self.assertEqual(settings_service.user_quota_limits(), (5, 500))
        response = self.client.post("/admin/api/system-settings/reset", headers=self.admin,
                                    json={"keys": ["app_user_max_devices_limit", "app_user_max_parse_limit"]})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(settings_service.user_quota_limits(), (10000, 1000000))

    def test_configured_caps_clamp_each_dimension_and_warn_via_api(self):
        settings_service.update({"app_user_max_devices_limit": 5, "app_user_max_parse_limit": 500})
        appusers.update(self.user["id"], {"max_devices": 4, "parse_limit": 100})
        device_code = self.quota_code(add_devices=3, add_parse_limit=0)
        response = self.client.post("/api/v1/app/redeem", headers=self.headers, json={"code": device_code})
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["msg"], "兑换成功；设备数最高只能提升到上限 5 台，本次实际增加 1 台")
        self.assertEqual((payload["data"]["quota"]["max_devices"], payload["data"]["quota"]["parse_limit"],
                          payload["data"]["quota"]["unlimited"]), (5, 100, False))
        self.assertEqual(payload["data"]["requested"], {"add_devices": 3, "add_parse_limit": 0})
        self.assertEqual(payload["data"]["applied"], {"add_devices": 1, "add_parse_limit": 0})
        self.assertEqual(payload["data"]["limits"], {"max_devices": 5, "parse_limit": 500})
        self.assertEqual(payload["data"]["capped"], {"devices": True, "parse_limit": False})
        self.assertEqual(payload["data"]["warnings"], ["设备数最高只能提升到上限 5 台，本次实际增加 1 台"])
        self.assertEqual((self.effective(self.user["id"])["max_devices"], self.effective(self.user["id"])["parse_limit"]),
                         (5, 100))
        self.assertEqual(db.row("SELECT used_count FROM redemption_codes WHERE code_hash=?",
                                (membership.code_hash(device_code),))["used_count"], 1)

        # The device quota is already at its cap, but a parse-only code does not request more devices.
        parse_code = self.quota_code(add_devices=0, add_parse_limit=450)
        response = self.client.post("/api/v1/app/redeem", headers=self.headers, json={"code": parse_code})
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["msg"], "兑换成功；解析次数最高只能提升到上限 500 次，本次实际增加 400 次")
        self.assertEqual((payload["data"]["quota"]["max_devices"], payload["data"]["quota"]["parse_limit"],
                          payload["data"]["quota"]["unlimited"]), (5, 500, False))
        self.assertEqual(payload["data"]["applied"], {"add_devices": 0, "add_parse_limit": 400})
        self.assertEqual(payload["data"]["capped"], {"devices": False, "parse_limit": True})
        self.assertEqual(db.row("SELECT used_count FROM redemption_codes WHERE code_hash=?",
                                (membership.code_hash(parse_code),))["used_count"], 1)

        appusers.update(self.other["id"], {"max_devices": 3, "parse_limit": 450, "quota_reset": "daily"})
        db.execute("UPDATE app_users SET parse_used=300,quota_period=? WHERE id=?",
                   (_period("daily"), self.other["id"]))
        mixed = self.quota_code(add_devices=4, add_parse_limit=100)
        response = self.client.post("/api/v1/app/redeem", headers=self.other_headers, json={"code": mixed})
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["msg"], "兑换成功；设备数最高只能提升到上限 5 台，本次实际增加 2 台；"
                                         "解析次数最高只能提升到上限 500 次，本次实际增加 50 次")
        self.assertEqual((payload["data"]["quota"]["max_devices"], payload["data"]["quota"]["parse_limit"],
                          payload["data"]["quota"]["unlimited"]), (5, 500, False))
        self.assertEqual(payload["data"]["requested"], {"add_devices": 4, "add_parse_limit": 100})
        self.assertEqual(payload["data"]["applied"], {"add_devices": 2, "add_parse_limit": 50})
        self.assertEqual(payload["data"]["capped"], {"devices": True, "parse_limit": True})
        self.assertEqual(len(payload["data"]["warnings"]), 2)
        other = self.effective(self.other["id"])
        self.assertEqual((other["max_devices"], other["parse_limit"], other["parse_used"]), (5, 500, 300))
        me = self.client.get("/api/v1/app/me", headers=self.other_headers).json()["user"]
        self.assertEqual((me["parse_quota"]["limit"], me["parse_quota"]["remaining"]), (500, 200))
        self.assertEqual(db.row("SELECT used_count FROM redemption_codes WHERE code_hash=?",
                                (membership.code_hash(mixed),))["used_count"], 1)

        below, _ = appusers.register("quota_below_caps", "password123")
        appusers.update(below["id"], {"max_devices": 1, "parse_limit": 100})
        below_headers = {"Authorization": "Bearer " + appusers.issue_session(below["id"])["token"]}
        within = self.quota_code(add_devices=1, add_parse_limit=50)
        response = self.client.post("/api/v1/app/redeem", headers=below_headers, json={"code": within})
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["msg"], "兑换成功")
        self.assertEqual(payload["data"]["warnings"], [])
        self.assertEqual(payload["data"]["capped"], {"devices": False, "parse_limit": False})
        self.assertEqual(payload["data"]["applied"], {"add_devices": 1, "add_parse_limit": 50})
        self.assertEqual((self.effective(below["id"])["max_devices"], self.effective(below["id"])["parse_limit"]), (2, 150))

    def test_configured_caps_block_at_limit_without_consuming_and_apply_immediately(self):
        settings_service.update({"app_user_max_devices_limit": 3, "app_user_max_parse_limit": 50})
        appusers.update(self.other["id"], {"max_devices": 3, "parse_limit": 50})
        at_cap_codes = [
            (self.quota_code(add_devices=1, add_parse_limit=0), "设备数已达上限（3 台）"),
            (self.quota_code(add_devices=0, add_parse_limit=1), "解析次数已达上限（50 次）"),
            (self.quota_code(add_devices=1, add_parse_limit=1), "设备数已达上限（3 台）、解析次数已达上限（50 次）"),
        ]
        for code, message in at_cap_codes:
            response = self.client.post("/api/v1/app/redeem", headers=self.other_headers, json={"code": code})
            self.assertEqual(response.status_code, 400, response.text)
            self.assertNotEqual(response.json()["code"], 0)
            self.assertIn(message, response.json()["msg"])
            self.assertIn("不支持继续兑换", response.json()["msg"])
            self.assertEqual(db.row("SELECT used_count FROM redemption_codes WHERE code_hash=?",
                                    (membership.code_hash(code),))["used_count"], 0)
        other = self.effective(self.other["id"])
        self.assertEqual((other["max_devices"], other["parse_limit"]), (3, 50))
        self.assertEqual(db.row("SELECT COUNT(*) c FROM redemption_uses WHERE user_id=?", (self.other["id"],))["c"], 0)

        # Lowering caps below an existing account: it is already beyond the cap and cannot redeem more.
        appusers.update(self.user["id"], {"max_devices": 5, "parse_limit": 80})
        over_existing = self.quota_code(add_devices=1, add_parse_limit=1)
        with self.assertRaisesRegex(ValueError, "设备数已达上限（3 台）、解析次数已达上限（50 次）") as raised:
            membership.redeem(self.user["id"], over_existing)
        self.assertIn("不支持继续兑换", str(raised.exception))
        self.assertEqual((self.effective(self.user["id"])["max_devices"], self.effective(self.user["id"])["parse_limit"]),
                         (5, 80))
        self.assertEqual(db.row("SELECT used_count FROM redemption_codes WHERE code_hash=?",
                                (membership.code_hash(over_existing),))["used_count"], 0)

        # A mixed bundle with one requested component already capped is rejected as a whole.
        appusers.update(self.user["id"], {"max_devices": 3, "parse_limit": 10})
        mixed_blocked = self.quota_code(add_devices=1, add_parse_limit=5)
        with self.assertRaisesRegex(ValueError, "设备数已达上限（3 台）"):
            membership.redeem(self.user["id"], mixed_blocked)
        self.assertEqual((self.effective(self.user["id"])["max_devices"], self.effective(self.user["id"])["parse_limit"]),
                         (3, 10))
        self.assertEqual(db.row("SELECT used_count FROM redemption_codes WHERE code_hash=?",
                                (membership.code_hash(mixed_blocked),))["used_count"], 0)
        parse_only = self.quota_code(add_devices=0, add_parse_limit=5)
        self.assertEqual(membership.redeem(self.user["id"], parse_only)["applied"],
                         {"add_devices": 0, "add_parse_limit": 5})
        self.assertEqual(self.effective(self.user["id"])["parse_limit"], 15)

        # Raising the cap takes effect immediately; the previously rejected code was never consumed.
        settings_service.update({"app_user_max_devices_limit": 4, "app_user_max_parse_limit": 60})
        device_only = at_cap_codes[0][0]
        result = membership.redeem(self.other["id"], device_only)
        self.assertEqual((result["quota"]["max_devices"], result["quota"]["parse_limit"], result["quota"]["unlimited"]),
                         (4, 50, False))
        self.assertEqual(result["applied"], {"add_devices": 1, "add_parse_limit": 0})
        self.assertEqual(result["warnings"], [])
        self.assertEqual(db.row("SELECT used_count FROM redemption_codes WHERE code_hash=?",
                                (membership.code_hash(device_only),))["used_count"], 1)

    def test_registration_clamps_quota_codes_and_reports_capped_warnings(self):
        settings_service.update({"app_user_max_devices_limit": 4, "app_user_max_parse_limit": 320})
        code = self.quota_code(add_devices=2, add_parse_limit=50)
        response = self.client.post("/api/v1/app/register", json={
            "username": "quota_capped_register", "password": "password123", "device_id": "capped-register-device",
            "registration_code": code})
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["msg"], "注册成功；设备数最高只能提升到上限 4 台，本次实际增加 1 台；"
                                         "解析次数最高只能提升到上限 320 次，本次实际增加 20 次")
        self.assertEqual((payload["user"]["max_devices"], payload["user"]["parse_limit"]), (4, 320))
        self.assertEqual(payload["redemption"]["requested"], {"add_devices": 2, "add_parse_limit": 50})
        self.assertEqual(payload["redemption"]["applied"], {"add_devices": 1, "add_parse_limit": 20})
        self.assertEqual(payload["redemption"]["capped"], {"devices": True, "parse_limit": True})
        self.assertEqual(len(payload["redemption"]["warnings"]), 2)
        self.assertEqual(db.row("SELECT used_count FROM redemption_codes WHERE code_hash=?",
                                (membership.code_hash(code),))["used_count"], 1)

        # With defaults already equal to the cap, a registration code that only adds quota is rejected atomically.
        settings_service.update({"app_user_max_devices_limit": 3, "app_user_max_parse_limit": 300})
        blocked = self.quota_code(add_devices=1, add_parse_limit=1)
        response = self.client.post("/api/v1/app/register", json={
            "username": "quota_blocked_register", "password": "password123", "device_id": "blocked-register-device",
            "registration_code": blocked})
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("设备数已达上限（3 台）、解析次数已达上限（300 次）", response.json()["msg"])
        self.assertIn("不支持继续兑换", response.json()["msg"])
        self.assertIsNone(appusers.get_by_username("quota_blocked_register"))
        self.assertEqual(db.row("SELECT used_count FROM redemption_codes WHERE code_hash=?",
                                (membership.code_hash(blocked),))["used_count"], 0)

    # --------------------------------------------------------------- batch import
    def test_import_restores_points_and_registration_codes_as_usable(self):
        made = membership.create_codes({"kind": "points", "points": 75, "max_uses": 2, "expire_days": 30}, "admin")
        points_code = made["codes"][0]
        registration_code = membership.create_codes({"kind": "registration", "max_uses": 3}, "admin")["codes"][0]
        db.execute("DELETE FROM redemption_codes")
        self.assertEqual(db.row("SELECT COUNT(*) c FROM redemption_codes")["c"], 0)
        spaced = points_code.replace("-", " ").lower()
        response = self.import_http(kind="points", codes=spaced, points=75, max_uses=2, expire_days=30)
        self.assertEqual(response.status_code, 200, response.text)
        summary = response.json()["import"]
        self.assertEqual((summary["kind"], summary["imported"], summary["skipped_existing"], summary["skipped_duplicate"]),
                         ("points", 1, 0, 0))
        self.assertTrue(summary["batch"])
        self.assertEqual(summary["max_uses"], 2)
        self.assertAlmostEqual(summary["expires_at"], db.now() + 30 * 86400, delta=3)
        self.assertNotIn(points_code, response.text)
        self.assertNotIn(points_code.replace("-", ""), response.text)
        row = db.row("SELECT * FROM redemption_codes WHERE code_hash=?", (membership.code_hash(points_code),))
        self.assertEqual((row["kind"], row["points"], row["max_uses"], row["actor"], row["batch"]),
                         ("points", 75, 2, "admin", summary["batch"]))
        self.assertNotIn(points_code.replace("-", ""), json.dumps(dict(row)))

        response = self.import_http(kind="registration", codes=[registration_code.lower()], max_uses=3)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["import"]["imported"], 1)
        self.assertEqual(response.json()["import"]["kind"], "registration")
        redeemed = self.client.post("/api/v1/app/redeem", headers=self.headers, json={"code": points_code.lower()})
        self.assertEqual(redeemed.status_code, 200, redeemed.text)
        self.assertEqual(redeemed.json()["data"]["kind"], "points")
        self.assertEqual(appusers.get(self.user["id"])["points"], 75)
        self.assertEqual(self.client.post("/api/v1/app/redeem", headers=self.other_headers,
                                          json={"code": points_code}).status_code, 200)
        self.assertEqual(appusers.get(self.other["id"])["points"], 75)
        new_user, msg = appusers.register("imported_registration_user", "password123", source="normal",
            ip="127.0.0.1", device_id="restored-reg-device", registration_code=registration_code)
        self.assertEqual(msg, "ok")
        self.assertIsNotNone(new_user)
        logs = json.dumps(db.rows("SELECT req,resp FROM request_logs WHERE path LIKE '%redemption-codes/import%'"))
        self.assertNotIn(points_code.replace("-", ""), logs)
        self.assertNotIn(registration_code.replace("-", ""), logs)

    def test_import_restores_quota_codes_with_selected_increments_uses_and_expiry(self):
        raw = self.quota_code(add_devices=1, add_parse_limit=10)
        db.execute("DELETE FROM redemption_codes")
        response = self.import_http(kind="quota", codes=raw.lower().replace("-", ""), add_devices=3,
                                    add_parse_limit=250, parse_period="weekly", max_uses=2, expire_days=10)
        self.assertEqual(response.status_code, 200, response.text)
        summary = response.json()["import"]
        self.assertEqual((summary["kind"], summary["imported"], summary["max_uses"]), ("quota", 1, 2))
        self.assertAlmostEqual(summary["expires_at"], db.now() + 10 * 86400, delta=3)
        row = db.row("SELECT * FROM redemption_codes")
        self.assertEqual((row["kind"], row["add_devices"], row["add_parse_limit"], row["parse_period"],
                          row["max_uses"], row["used_count"], row["code_hint"]),
                         ("quota", 3, 250, "weekly", 2, 0, raw.replace("-", "")[-4:]))
        listed = self.client.get("/admin/api/redemption-codes", headers=self.admin).json()["items"][0]
        self.assertEqual((listed["kind"], listed["add_devices"], listed["add_parse_limit"], listed["parse_period"],
                          listed["state"]), ("quota", 3, 250, "weekly", "unused"))
        result = self.client.post("/api/v1/app/redeem", headers=self.headers, json={"code": raw})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["data"]["applied"], {"add_devices": 3, "add_parse_limit": 250})
        self.assertEqual(result.json()["data"]["parse_period"], "weekly")
        user = appusers.get(self.user["id"])
        self.assertEqual((self.effective(self.user["id"])["max_devices"], self.effective(self.user["id"])["parse_limit"]),
                         (6, 550))
        self.assertEqual(self.client.post("/api/v1/app/redeem", headers=self.other_headers,
                                          json={"code": raw}).status_code, 200)
        other = self.effective(self.other["id"])
        self.assertEqual((other["max_devices"], other["parse_limit"]), (6, 550))
        third, _ = appusers.register("quota_import_third", "password123")
        with self.assertRaisesRegex(ValueError, "次数已用完"):
            membership.redeem(third["id"], raw)

    def test_import_plan_uses_selected_snapshot_even_when_delisted(self):
        raw = membership.create_codes({"kind": "plan", "plan_id": self.plan["id"]}, "admin")["codes"][0]
        membership.save_plan({"name": "恢复时套餐配置", "parse_limit": 777, "status": 0}, self.plan["id"])
        with self.assertRaises(ValueError):
            membership.create_codes({"kind": "plan", "plan_id": self.plan["id"]}, "admin")
        db.execute("DELETE FROM redemption_codes")
        response = self.import_http(kind="plan", codes=raw, plan_id=self.plan["id"], max_uses=1, expire_days=0)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["import"]["imported"], 1)
        result = membership.redeem(self.user["id"], raw)
        self.assertEqual(result["kind"], "plan")
        self.assertEqual(result["subscription"]["plan"]["name"], "恢复时套餐配置")
        self.assertEqual(result["subscription"]["plan"]["parse_limit"], 777)
        user = appusers.get(self.user["id"])
        self.assertEqual((user["max_devices"], user["parse_limit"], user["parse_used"]), (5, 777, 0))
        self.assertEqual(membership.list_codes()["items"][0]["kind"], "plan")

    def test_import_skips_existing_and_duplicate_codes_without_overwriting(self):
        existing = membership.create_codes({"kind": "points", "points": 50}, "admin")["codes"][0]
        membership.redeem(self.user["id"], existing)
        new_raw = "A1B2C3D4E5F60718293A4B5C"
        payload = "\n".join([existing.lower().replace("-", ""), new_raw, new_raw.lower(), existing])
        response = self.import_http(kind="quota", codes=payload, add_devices=9, add_parse_limit=999, max_uses=5)
        self.assertEqual(response.status_code, 200, response.text)
        summary = response.json()["import"]
        self.assertEqual((summary["imported"], summary["skipped_existing"], summary["skipped_duplicate"],
                          summary["total"]), (1, 1, 2, 4))
        self.assertEqual(db.row("SELECT COUNT(*) c FROM redemption_codes")["c"], 2)
        old = db.row("SELECT * FROM redemption_codes WHERE code_hash=?", (membership.code_hash(existing),))
        self.assertEqual((old["kind"], old["points"], old["add_devices"], old["add_parse_limit"],
                          old["max_uses"], old["used_count"], old["batch"]), ("points", 50, 0, 0, 1, 1, old["batch"]))
        self.assertEqual(old["batch"], membership.list_codes()["items"][1]["batch"])
        imported = db.row("SELECT * FROM redemption_codes WHERE code_hash=?", (membership.code_hash(new_raw),))
        self.assertEqual((imported["kind"], imported["add_devices"], imported["add_parse_limit"], imported["max_uses"]),
                         ("quota", 9, 999, 5))
        with self.assertRaises(ValueError):
            membership.redeem(self.other["id"], existing)
        result = membership.redeem(self.other["id"], new_raw)
        self.assertEqual(result["applied"], {"add_devices": 9, "add_parse_limit": 999})
        self.assertEqual(self.effective(self.other["id"])["max_devices"], 12)

        again = self.import_http(kind="quota", codes=[new_raw], add_devices=9, add_parse_limit=999)
        self.assertEqual(again.status_code, 200, again.text)
        self.assertEqual((again.json()["import"]["imported"], again.json()["import"]["skipped_existing"],
                          again.json()["import"]["batch"]), (0, 1, ""))
        self.assertEqual(db.row("SELECT used_count FROM redemption_codes WHERE code_hash=?",
                                (membership.code_hash(new_raw),))["used_count"], 1)

    def test_import_validation_is_atomic_private_and_type_specific(self):
        valid_raw = "ABCDEF0123456789ABCDEF01"
        cases = [
            {"kind": "points", "codes": valid_raw + "\nNOT-A-CODE", "points": 10},
            {"kind": "points", "codes": valid_raw, "points": 0},
            {"kind": "quota", "codes": valid_raw, "add_devices": 0, "add_parse_limit": 0},
            {"kind": "quota", "codes": valid_raw, "add_devices": 1, "add_parse_limit": 1000001},
            {"kind": "plan", "codes": valid_raw, "plan_id": 999999},
            {"kind": "unknown", "codes": valid_raw},
            {"kind": "registration", "codes": ""},
            {"kind": "registration", "codes": ["   ", "\n"]},
            {"kind": "registration", "codes": 123},
            {"kind": "registration", "codes": valid_raw, "max_uses": 0},
            {"kind": "registration", "codes": valid_raw, "expire_days": -1},
        ]
        for fields in cases:
            with self.subTest(fields=fields):
                response = self.import_http(**fields)
                self.assertEqual(response.status_code, 400, response.text)
                self.assertNotEqual(response.json()["code"], 0)
                self.assertNotIn(valid_raw, response.text)
        self.assertEqual(db.row("SELECT COUNT(*) c FROM redemption_codes")["c"], 0)
        logs = json.dumps(db.rows("SELECT req,resp FROM request_logs WHERE path LIKE '%redemption-codes/import%'"))
        self.assertNotIn(valid_raw, logs)
        with self.assertRaisesRegex(ValueError, "格式无效"):
            membership.import_codes({"kind": "points", "codes": valid_raw + "\nbad", "points": 10}, "admin")
        self.assertEqual(db.row("SELECT COUNT(*) c FROM redemption_codes")["c"], 0)
        with patch.object(membership, "MAX_IMPORT_CODES", 2):
            with self.assertRaisesRegex(ValueError, "最多导入 2 个"):
                membership.import_codes({"kind": "registration",
                    "codes": ["A" * 24, "B" * 24, "C" * 24]}, "admin")
        self.assertEqual(db.row("SELECT COUNT(*) c FROM redemption_codes")["c"], 0)
        unauthenticated = self.client.post("/admin/api/redemption-codes/import", headers=self.headers,
                                           json={"kind": "registration", "codes": [valid_raw]})
        self.assertEqual(unauthenticated.status_code, 401)

    def test_import_supports_large_batches_and_keeps_only_digests(self):
        raw_codes = [f"{i:02X}" * 12 for i in range(100)]
        # 100 unique 24-hex-character codes, beyond the 100-code random-generation limit.
        response = self.import_http(kind="quota", codes=",".join(raw_codes), add_devices=1, add_parse_limit=5)
        self.assertEqual(response.status_code, 200, response.text)
        summary = response.json()["import"]
        self.assertEqual((summary["imported"], len(raw_codes)), (100, 100))
        self.assertEqual(db.row("SELECT COUNT(*) c FROM redemption_codes")["c"], 100)
        rows = db.rows("SELECT * FROM redemption_codes")
        serialized = json.dumps(rows)
        for raw in raw_codes:
            self.assertNotIn(raw, serialized)
        self.assertTrue(all(len(row["code_hash"]) == 64 for row in rows))
        self.assertTrue(all(row["batch"] == summary["batch"] for row in rows))
        membership.redeem(self.user["id"], raw_codes[-1].lower())
        self.assertEqual((self.effective(self.user["id"])["max_devices"], self.effective(self.user["id"])["parse_limit"]),
                         (4, 305))

    # -------------------------------------------------------------------- migration
    def test_legacy_schema_upgrade_preserves_codes_and_enables_quota_type(self):
        with tempfile.TemporaryDirectory(prefix="tvk-legacy-quota-") as directory:
            legacy_path = Path(directory) / "legacy.db"
            legacy_schema = db.SCHEMA.replace("'points','plan','registration','quota'", "'points','plan','registration'")
            legacy_schema = legacy_schema.replace(
                "    add_devices INTEGER NOT NULL DEFAULT 0 CHECK(add_devices>=0),\n"
                "    add_parse_limit INTEGER NOT NULL DEFAULT 0 CHECK(add_parse_limit>=0),\n", "")
            with closing(sqlite3.connect(legacy_path)) as conn:
                conn.executescript(legacy_schema)
                conn.execute("INSERT INTO redemption_codes(code_hash,code_hint,kind,points,batch,redeemed_username,"
                    "redeemed_at,actor,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                    (membership.code_hash("A" * 24), "AAAA", "points", 50, "legacy", "deleted-user",
                     db.now() - 100, "admin", db.now() - 200))
                conn.commit()
            with patch.object(db, "DB_PATH", legacy_path):
                db.init_db(seed=False)
                db.init_db(seed=False)
                schema = db.row("SELECT sql FROM sqlite_master WHERE type='table' AND name='redemption_codes'")["sql"]
                self.assertIn("'quota'", schema)
                code = membership.list_codes()["items"][0]
                self.assertEqual((code["kind"], code["points"], code["max_uses"], code["used_count"], code["state"],
                                  code["add_devices"], code["add_parse_limit"]), ("points", 50, 1, 1, "redeemed", 0, 0))
                self.assertEqual(db.row("SELECT COUNT(*) n FROM redemption_uses")["n"], 1)
                made = membership.create_codes({"kind": "quota", "add_devices": 2, "add_parse_limit": 30}, "admin")
                row = db.row("SELECT * FROM redemption_codes WHERE code_hash=?", (membership.code_hash(made["codes"][0]),))
                self.assertEqual((row["kind"], row["add_devices"], row["add_parse_limit"]), ("quota", 2, 30))
                self.assertEqual(db.rows("PRAGMA foreign_key_check"), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
