"""Layered quota model: free base, plan override, period bonuses, device overage."""
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

_TMP = tempfile.TemporaryDirectory(prefix="tvk-layered-quota-")
os.environ["TVK_DB"] = os.path.join(_TMP.name, "test.db")
os.environ["TVK_KEEPALIVE"] = "0"
os.environ.pop("TVK_REDIS_URL", None)

from fastapi.testclient import TestClient
from server.main import app
from server import appusers, db, membership, settings_service
from server.authorization import _period, consume_quota


class LayeredQuotas(unittest.TestCase):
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
        self.user, _ = appusers.register("layered_user", "password123")
        self.other, _ = appusers.register("layered_other", "password123")
        self.headers = {"Authorization": "Bearer " + appusers.issue_session(self.user["id"])["token"]}

    def effective(self, user_id):
        return appusers.public(appusers.get(user_id))

    def quota_code(self, **fields):
        values = {"kind": "quota", "add_devices": 0, "add_parse_limit": 0, **fields}
        return membership.create_codes(values, "admin")["codes"][0]

    def plan(self, **fields):
        values = {"name": "分层测试套餐", "price_points": 0, "duration_days": 30, "max_devices": 4,
                  "parse_limit": 50, "quota_reset": "monthly", **fields}
        return membership.save_plan(values)

    def consume(self, uid, amount):
        return consume_quota(appusers.get(uid), amount)

    def test_free_base_and_bonus_buckets_reset_independently(self):
        user = appusers.get(self.user["id"])
        self.assertEqual((user["max_devices"], user["parse_limit"], user["quota_reset"],
                          user["free_max_devices"], user["free_parse_limit"], user["free_quota_reset"],
                          user["bonus_devices"]), (3, 300, "daily", 3, 300, "daily", 0))
        status = self.effective(self.user["id"])
        self.assertEqual((status["base_source"], status["max_devices"], status["parse_limit"]), ("free", 3, 300))
        buckets = {bucket["period"]: bucket for bucket in status["quota"]["buckets"]}
        self.assertEqual((buckets["daily"]["limit"], buckets["daily"]["base_limit"], buckets["daily"]["bonus_limit"]),
                         (300, 300, 0))
        self.assertEqual((buckets["weekly"]["limit"], buckets["monthly"]["limit"]), (0, 0))

        code = self.quota_code(add_devices=2, add_parse_limit=40, parse_period="weekly")
        membership.redeem(self.user["id"], code)
        raw = appusers.get(self.user["id"])
        self.assertEqual((raw["max_devices"], raw["parse_limit"], raw["bonus_devices"], raw["bonus_weekly_limit"]),
                         (3, 300, 2, 40))
        self.assertEqual((raw["free_max_devices"], raw["free_parse_limit"]), (3, 300))
        status = self.effective(self.user["id"])
        self.assertEqual((status["max_devices"], status["parse_limit"]), (5, 340))
        buckets = {bucket["period"]: bucket for bucket in status["quota"]["buckets"]}
        self.assertEqual((buckets["daily"]["limit"], buckets["weekly"]["limit"]), (300, 40))
        self.assertEqual((buckets["weekly"]["base_limit"], buckets["weekly"]["bonus_limit"]), (0, 40))

        ok, quota = self.consume(self.user["id"], 300)
        self.assertTrue(ok)
        raw = appusers.get(self.user["id"])
        self.assertEqual((raw["parse_used"], raw["bonus_daily_used"], raw["bonus_weekly_used"]), (300, 0, 0))
        ok, quota = self.consume(self.user["id"], 1)
        self.assertTrue(ok)
        raw = appusers.get(self.user["id"])
        self.assertEqual((raw["parse_used"], raw["bonus_weekly_used"]), (300, 1))
        self.assertEqual((quota["remaining"], quota["buckets"][1]["remaining"]), (39, 39))

        # New day: base daily and daily bonus usage reset, weekly usage/limit keep running.
        db.execute("UPDATE app_users SET quota_period='old',bonus_daily_period='old',bonus_weekly_used=1 WHERE id=?",
                   (self.user["id"],))
        status = self.effective(self.user["id"])
        buckets = {bucket["period"]: bucket for bucket in status["quota"]["buckets"]}
        self.assertEqual((buckets["daily"]["used"], buckets["daily"]["remaining"]), (0, 300))
        self.assertEqual((buckets["weekly"]["used"], buckets["weekly"]["remaining"]), (1, 39))

        # New week: only the weekly bonus usage resets; its recurring limit remains.
        db.execute("UPDATE app_users SET bonus_weekly_period='old' WHERE id=?", (self.user["id"],))
        status = self.effective(self.user["id"])
        buckets = {bucket["period"]: bucket for bucket in status["quota"]["buckets"]}
        self.assertEqual((buckets["weekly"]["limit"], buckets["weekly"]["used"], buckets["weekly"]["remaining"]),
                         (40, 0, 40))
        self.assertEqual(buckets["daily"]["used"], 0)

    def test_parse_usage_priority_is_daily_then_weekly_then_monthly(self):
        appusers.update(self.user["id"], {"parse_limit": 10, "quota_reset": "daily"})
        weekly = self.quota_code(add_parse_limit=20, parse_period="weekly")
        monthly = self.quota_code(add_parse_limit=30, parse_period="monthly")
        membership.redeem(self.user["id"], weekly)
        membership.redeem(self.user["id"], monthly)
        status = self.effective(self.user["id"])
        self.assertEqual((status["parse_limit"], status["quota"]["remaining"]), (60, 60))
        ok, quota = self.consume(self.user["id"], 11)
        self.assertTrue(ok)
        buckets = {bucket["period"]: bucket for bucket in quota["buckets"]}
        self.assertEqual((buckets["daily"]["used"], buckets["weekly"]["used"], buckets["monthly"]["used"]), (10, 1, 0))
        ok, quota = self.consume(self.user["id"], 20)
        self.assertTrue(ok)
        buckets = {bucket["period"]: bucket for bucket in quota["buckets"]}
        self.assertEqual((buckets["weekly"]["used"], buckets["monthly"]["used"]), (20, 1))
        ok, quota = self.consume(self.user["id"], 29)
        self.assertTrue(ok)
        self.assertEqual((quota["remaining"], [bucket["remaining"] for bucket in quota["buckets"]]), (0, [0, 0, 0]))
        ok, quota = self.consume(self.user["id"], 1)
        self.assertFalse(ok)
        self.assertEqual(quota["remaining"], 0)

    def test_plan_replaces_free_base_but_bonus_quota_remains_independent(self):
        bonus_device = self.quota_code(add_devices=2, add_parse_limit=100, parse_period="weekly")
        membership.redeem(self.user["id"], bonus_device)
        self.assertTrue(self.consume(self.user["id"], 310)[0])
        free_before = appusers.get(self.user["id"])
        self.assertEqual((free_before["free_max_devices"], free_before["free_parse_limit"],
                          free_before["free_quota_reset"], free_before["bonus_weekly_used"]),
                         (3, 300, "daily", 10))

        plan = self.plan(max_devices=4, parse_limit=50, quota_reset="monthly")
        membership.subscribe(self.user["id"], {"plan_id": plan["id"], "request_id": "layered-plan-1"}, "admin", grant=True)
        raw = appusers.get(self.user["id"])
        self.assertEqual((raw["max_devices"], raw["parse_limit"], raw["quota_reset"], raw["free_max_devices"],
                          raw["free_parse_limit"], raw["free_quota_reset"], raw["bonus_devices"],
                          raw["bonus_weekly_limit"], raw["bonus_weekly_used"]),
                         (4, 50, "monthly", 3, 300, "daily", 2, 100, 10))
        status = self.effective(self.user["id"])
        self.assertEqual((status["base_source"], status["max_devices"], status["parse_limit"], status["parse_used"]),
                         ("plan", 6, 150, 10))
        buckets = {bucket["period"]: bucket for bucket in status["quota"]["buckets"]}
        self.assertEqual((buckets["daily"]["limit"], buckets["daily"]["base_limit"]), (0, 0))
        self.assertEqual((buckets["weekly"]["limit"], buckets["weekly"]["base_limit"],
                          buckets["weekly"]["bonus_limit"], buckets["weekly"]["used"]), (100, 0, 100, 10))
        self.assertEqual((buckets["monthly"]["limit"], buckets["monthly"]["base_limit"],
                          buckets["monthly"]["bonus_limit"]), (50, 50, 0))

        daily = self.quota_code(add_parse_limit=10, parse_period="daily")
        membership.redeem(self.user["id"], daily)
        status = self.effective(self.user["id"])
        buckets = {bucket["period"]: bucket for bucket in status["quota"]["buckets"]}
        self.assertEqual((status["parse_limit"], buckets["daily"]["limit"], buckets["weekly"]["used"],
                          buckets["monthly"]["limit"]), (160, 10, 10, 50))

        # A second plan replaces only the plan base; redeemed buckets and their usage survive.
        next_plan = self.plan(name="降级套餐", max_devices=1, parse_limit=5, quota_reset="daily")
        membership.subscribe(self.user["id"], {"plan_id": next_plan["id"], "request_id": "layered-plan-2"}, "admin", grant=True)
        status = self.effective(self.user["id"])
        buckets = {bucket["period"]: bucket for bucket in status["quota"]["buckets"]}
        self.assertEqual((status["max_devices"], status["parse_limit"]), (3, 115))
        self.assertEqual((buckets["daily"]["base_limit"], buckets["daily"]["bonus_limit"],
                          buckets["weekly"]["used"]), (5, 10, 10))
        self.assertEqual((appusers.get(self.user["id"])["free_max_devices"],
                          appusers.get(self.user["id"])["free_parse_limit"]), (3, 300))

    def test_plan_device_downgrade_keeps_existing_devices_and_only_blocks_new_slots(self):
        appusers.update(self.user["id"], {"max_devices": 2, "parse_limit": 100})
        user = appusers.get(self.user["id"])
        first, state = appusers.ensure_device(user, "tv-one")
        self.assertEqual(state, "created")
        second, state = appusers.ensure_device(appusers.get(self.user["id"]), "tv-two")
        self.assertEqual(state, "created")
        plan = self.plan(max_devices=1, parse_limit=50, quota_reset="weekly")
        membership.subscribe(self.user["id"], {"plan_id": plan["id"], "request_id": "layered-device-plan"}, "admin", grant=True)
        user = appusers.get(self.user["id"])
        self.assertEqual(appusers.device_count(self.user["id"]), 2)
        self.assertTrue(appusers.is_device_authorized(self.user["id"], "tv-one"))
        self.assertTrue(appusers.is_device_authorized(self.user["id"], "tv-two"))
        self.assertEqual(appusers.ensure_device(user, "tv-one")[1], "ok")
        existing = self.client.post("/api/v1/app/devices", headers={
            **self.headers, "X-Device-Id": "tv-one"}, json={})
        self.assertEqual(existing.status_code, 200, existing.text)
        self.assertEqual(existing.json()["msg"], "设备状态已更新")
        blocked = self.client.post("/api/v1/app/devices", headers={
            **self.headers, "X-Device-Id": "tv-three"}, json={})
        self.assertEqual(blocked.status_code, 403, blocked.text)
        self.assertIn("设备数已达上限（1 台）", blocked.json()["msg"])
        third, state = appusers.ensure_device(user, "tv-three")
        self.assertIsNone(third)
        self.assertEqual(state, "limit")
        public = self.effective(self.user["id"])
        self.assertEqual(public["max_devices"], 1)
        me = self.client.get("/api/v1/app/me", headers=self.headers).json()["user"]
        self.assertEqual((me["quota"]["max_devices"], me["quota"]["remaining_slots"]), (1, 0))

        one_more = self.quota_code(add_devices=1, add_parse_limit=0)
        membership.redeem(self.user["id"], one_more)
        self.assertEqual(appusers.ensure_device(appusers.get(self.user["id"]), "tv-three")[1], "limit")
        two_more = self.quota_code(add_devices=1, add_parse_limit=0)
        membership.redeem(self.user["id"], two_more)
        third, state = appusers.ensure_device(appusers.get(self.user["id"]), "tv-three")
        self.assertEqual((state, third["device_id"]), ("created", "tv-three"))
        self.assertEqual(appusers.device_count(self.user["id"]), 3)
        self.assertEqual(appusers.ensure_device(appusers.get(self.user["id"]), "tv-four")[1], "limit")

    def test_admin_base_edits_keep_free_snapshot_and_bonus(self):
        membership.redeem(self.user["id"], self.quota_code(add_devices=2, add_parse_limit=20, parse_period="weekly"))
        appusers.update(self.user["id"], {"max_devices": 5, "parse_limit": 50, "quota_reset": "monthly"})
        raw = appusers.get(self.user["id"])
        self.assertEqual((raw["max_devices"], raw["parse_limit"], raw["quota_reset"],
                          raw["free_max_devices"], raw["free_parse_limit"], raw["free_quota_reset"]),
                         (5, 50, "monthly", 5, 50, "monthly"))
        status = self.effective(self.user["id"])
        self.assertEqual((status["max_devices"], status["parse_limit"]), (7, 70))

        plan = self.plan(max_devices=4, parse_limit=40, quota_reset="daily")
        membership.subscribe(self.user["id"], {"plan_id": plan["id"], "request_id": "layered-admin-plan"}, "admin", grant=True)
        appusers.update(self.user["id"], {"max_devices": 6, "parse_limit": 60, "quota_reset": "monthly"})
        raw = appusers.get(self.user["id"])
        self.assertEqual((raw["max_devices"], raw["parse_limit"], raw["bonus_devices"], raw["bonus_weekly_limit"]),
                         (6, 60, 2, 20))
        self.assertEqual((raw["free_max_devices"], raw["free_parse_limit"], raw["free_quota_reset"]),
                         (5, 50, "monthly"))
        status = self.effective(self.user["id"])
        self.assertEqual((status["base_source"], status["max_devices"], status["parse_limit"]), ("plan", 8, 80))

    def test_admin_quota_reset_clears_base_and_all_bonus_usage_but_keeps_limits(self):
        weekly = self.quota_code(add_parse_limit=20, parse_period="weekly")
        monthly = self.quota_code(add_parse_limit=30, parse_period="monthly")
        membership.redeem(self.user["id"], weekly)
        membership.redeem(self.user["id"], monthly)
        self.assertTrue(self.consume(self.user["id"], 120)[0])
        response = self.client.post(f"/admin/api/app-users/{self.user['id']}/quota-reset", headers=self.admin)
        self.assertEqual(response.status_code, 200, response.text)
        raw = appusers.get(self.user["id"])
        self.assertEqual((raw["parse_used"], raw["bonus_weekly_used"], raw["bonus_monthly_used"]), (0, 0, 0))
        self.assertEqual((raw["bonus_weekly_limit"], raw["bonus_monthly_limit"]), (20, 30))
        self.assertEqual(response.json()["quota"]["remaining"], 350)

    def test_quota_codes_carry_period_and_caps_apply_per_period(self):
        settings_service.update({"app_user_max_devices_limit": 4, "app_user_max_parse_limit": 50})
        code = self.quota_code(add_devices=3, add_parse_limit=80, parse_period="weekly")
        row = db.row("SELECT * FROM redemption_codes WHERE code_hash=?", (membership.code_hash(code),))
        self.assertEqual(row["parse_period"], "weekly")
        result = membership.redeem(self.user["id"], code)
        self.assertEqual(result["parse_period"], "weekly")
        self.assertEqual(result["quota"]["parse_limit"], 350)
        self.assertEqual(result["applied"], {"add_devices": 1, "add_parse_limit": 50})
        buckets = {bucket["period"]: bucket for bucket in result["quota"]["parse_buckets"]}
        self.assertEqual((buckets["daily"]["limit"], buckets["weekly"]["limit"]), (300, 50))
        self.assertIn("设备数最高只能提升到上限 4 台", "；".join(result["warnings"]))
        self.assertIn("周解析次数最高只能提升到上限 50 次", "；".join(result["warnings"]))
        blocked = self.quota_code(add_parse_limit=1, parse_period="weekly")
        with self.assertRaisesRegex(ValueError, "周解析次数已达上限（50 次）"):
            membership.redeem(self.user["id"], blocked)
        # A different period has its own cap and is still redeemable.
        monthly = self.quota_code(add_parse_limit=10, parse_period="monthly")
        self.assertEqual(membership.redeem(self.user["id"], monthly)["applied"]["add_parse_limit"], 10)

    def test_legacy_users_and_codes_migrate_to_layered_defaults(self):
        with tempfile.TemporaryDirectory(prefix="tvk-layered-legacy-") as directory:
            legacy_path = Path(directory) / "legacy.db"
            legacy_schema = db.SCHEMA.replace(
                "    add_parse_limit INTEGER NOT NULL DEFAULT 0 CHECK(add_parse_limit>=0),\n"
                "    parse_period TEXT NOT NULL DEFAULT 'daily' CHECK(parse_period IN ('daily','weekly','monthly')),\n",
                "    add_parse_limit INTEGER NOT NULL DEFAULT 0 CHECK(add_parse_limit>=0),\n")
            with closing(sqlite3.connect(legacy_path)) as conn:
                conn.executescript(legacy_schema)
                for name, coltype in db.TABLE_EXTRA_COLUMNS["app_users"]:
                    if name not in {"free_max_devices", "free_parse_limit", "free_quota_reset", "bonus_devices",
                                    "bonus_daily_limit", "bonus_weekly_limit", "bonus_monthly_limit",
                                    "bonus_daily_used", "bonus_weekly_used", "bonus_monthly_used",
                                    "bonus_daily_period", "bonus_weekly_period", "bonus_monthly_period"}:
                        conn.execute(f"ALTER TABLE app_users ADD COLUMN {name} {coltype}")
                conn.execute("INSERT INTO app_users(id,username,password,salt,max_devices,parse_limit,parse_used,"
                             "quota_reset,quota_period,created_at) VALUES(90,'legacy_layer','x','x',7,123,9,'weekly','2026-W01',1)")
                conn.execute("INSERT INTO redemption_codes(code_hash,code_hint,kind,add_devices,add_parse_limit,batch,"
                             "actor,created_at) VALUES('legacyhash','AAAA','quota',2,30,'b','admin',1)")
                conn.commit()
            with patch.object(db, "DB_PATH", legacy_path):
                # init_db only adds missing columns; the legacy code row predates parse_period.
                db.init_db(seed=False)
                db.init_db(seed=False)
                user = dict(db.row("SELECT * FROM app_users WHERE id=90"))
                self.assertEqual((user["free_max_devices"], user["free_parse_limit"], user["free_quota_reset"]),
                                 (7, 123, "weekly"))
                self.assertEqual((user["bonus_devices"], user["bonus_daily_limit"], user["bonus_weekly_limit"]),
                                 (0, 0, 0))
                code = db.row("SELECT * FROM redemption_codes WHERE code_hash='legacyhash'")
                self.assertEqual(code["parse_period"], "daily")


if __name__ == "__main__":
    unittest.main(verbosity=2)
