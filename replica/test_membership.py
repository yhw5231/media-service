"""Isolated regression: editable entitlements, points, subscriptions and redemption."""
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

_TMP = tempfile.TemporaryDirectory(prefix="tvk-membership-")
os.environ["TVK_DB"] = os.path.join(_TMP.name, "test.db")
os.environ["TVK_KEEPALIVE"] = "0"
os.environ.pop("TVK_REDIS_URL", None)
from fastapi.testclient import TestClient
from server.main import app
from server import appusers, db, membership, security


class Membership(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)
        login = cls.client.post("/admin/api/login", json={"username": "admin", "password": "admin888"}).json()
        cls.admin = {"Authorization": "Bearer " + login["token"]}

    def setUp(self):
        for table in ["redemption_codes", "point_ledger", "user_subscriptions", "subscription_plans", "service_settings"]:
            db.execute("DELETE FROM " + table)
        for user in db.rows("SELECT id FROM app_users"):
            appusers.delete(user["id"])
        self.user, _ = appusers.register("member_one", "password123")
        self.other, _ = appusers.register("member_two", "password123")
        self.headers = {"Authorization": "Bearer " + appusers.issue_session(self.user["id"])["token"]}
        self.plan = membership.save_plan({"name": "月度套餐", "price_points": 100, "duration_days": 30,
            "max_devices": 5, "parse_limit": 900, "quota_reset": "weekly"})

    def adjust(self, amount=100, key="adjust-test-1"):
        return membership.adjust_points(self.user["id"], {"amount": amount, "remark": "测试充值", "request_id": key}, "admin")

    def purchase(self, key="purchase-test-1", user_id=None):
        return membership.subscribe(user_id or self.user["id"], {"plan_id": self.plan["id"], "request_id": key}, "member")

    def codes(self, **fields):
        return membership.create_codes({"kind": "points", "points": 50, **fields}, "admin")["codes"]

    def test_admin_edits_all_entitlements_and_preserves_expiry_when_omitted(self):
        before = db.now()
        response = self.client.patch(f"/admin/api/app-users/{self.user['id']}", headers=self.admin,
            json={"max_devices": 8, "parse_limit": 500, "quota_reset": "monthly", "expire_days": 7})
        self.assertEqual(response.status_code, 200, response.text)
        user = response.json()["user"]
        self.assertEqual((user["max_devices"], user["parse_limit"], user["quota_reset"]), (8, 500, "monthly"))
        self.assertAlmostEqual(user["expire_at"], before + 7*86400, delta=3)
        appusers.update(user["id"], {"parse_limit": 100})
        self.assertEqual(appusers.get(user["id"])["expire_at"], user["expire_at"])
        appusers.update(user["id"], {"expire_days": 0})
        self.assertIsNone(appusers.get(user["id"])["expire_at"])

    def test_invalid_edits_are_atomic_and_points_cannot_be_overwritten(self):
        for fields in [{"parse_limit": -1}, {"max_devices": 1.5}, {"parse_limit": True},
                       {"quota_reset": "hourly"}, {"expire_days": -1}, {"expire_days": 1, "expire_at": 0}, {"status": 2}]:
            r = self.client.patch(f"/admin/api/app-users/{self.user['id']}", headers=self.admin, json={"max_devices": 9, **fields})
            self.assertEqual(r.status_code, 400, r.text)
            self.assertEqual(appusers.get(self.user["id"])["max_devices"], 3)
        appusers.update(self.user["id"], {"points": 999})
        self.assertEqual(appusers.get(self.user["id"])["points"], 0)

    def test_new_user_explicit_zero_days_overrides_system_default(self):
        db.set_setting("app_default_expire_days", 7)
        r = self.client.post("/admin/api/app-users", headers=self.admin, json={"username": "forever_user",
            "password": "password123", "expire_days": 0, "parse_limit": 0, "max_devices": 0, "status": 0})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIsNone(r.json()["user"]["expire_at"])
        self.assertEqual(r.json()["user"]["status"], 0)

    def test_points_ledger_idempotency_and_nonnegative_balance(self):
        first = self.adjust()
        self.assertEqual(self.adjust()["id"], first["id"])
        with self.assertRaises(ValueError):
            self.adjust(200)
        with self.assertRaises(ValueError):
            self.adjust(-101, "negative-test")
        self.assertEqual(appusers.get(self.user["id"])["points"], 100)
        self.assertEqual(membership.history("point_ledger", self.user["id"])["total"], 1)

    def test_purchase_applies_entitlements_and_retries_do_not_charge_twice(self):
        self.adjust(300)
        db.execute("UPDATE app_users SET parse_used=50,expire_at=? WHERE id=?", (db.now()+86400, self.user["id"]))
        first = self.purchase()
        self.assertEqual(self.purchase()["id"], first["id"])
        user = appusers.get(self.user["id"])
        self.assertEqual((user["points"], user["max_devices"], user["parse_limit"], user["parse_used"], user["quota_reset"]),
                         (200, 5, 900, 0, "weekly"))
        self.assertAlmostEqual(user["expire_at"], db.now()+31*86400, delta=3)
        second = self.purchase("purchase-test-2")
        self.assertEqual(second["expire_at"] - first["expire_at"], 30*86400)
        membership.save_plan({"status": 0}, self.plan["id"])
        self.assertEqual(self.purchase()["id"], first["id"])

    def test_insufficient_balance_and_delisted_plan_have_no_side_effects(self):
        with self.assertRaises(ValueError): self.purchase()
        self.assertEqual(db.row("SELECT COUNT(*) c FROM user_subscriptions")["c"], 0)
        self.assertEqual(db.row("SELECT COUNT(*) c FROM point_ledger")["c"], 0)
        self.adjust(200)
        membership.save_plan({"status": 0}, self.plan["id"])
        with self.assertRaises(ValueError): self.purchase()
        self.assertEqual(appusers.get(self.user["id"])["points"], 200)

    def test_admin_grant_does_not_charge_and_snapshot_is_immutable(self):
        r = self.client.post(f"/admin/api/app-users/{self.user['id']}/subscriptions", headers=self.admin,
                             json={"plan_id": self.plan["id"], "request_id": "grant-test-1"})
        self.assertEqual(r.status_code, 200, r.text)
        membership.save_plan({"name": "新名称", "parse_limit": 12}, self.plan["id"])
        user = appusers.public(appusers.get(self.user["id"]))
        self.assertEqual(user["points"], 0)
        self.assertEqual(user["subscription"]["plan"]["name"], "月度套餐")
        self.assertEqual(user["parse_limit"], 900)

    def test_parallel_purchases_cannot_overspend(self):
        self.adjust()
        def buy(i):
            try: return self.purchase("parallel-buy-" + str(i))
            except ValueError: return None
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(buy, range(6)))
        self.assertEqual(sum(r is not None for r in results), 1)
        self.assertEqual(appusers.get(self.user["id"])["points"], 0)

    def test_codes_hash_only_listing_and_one_time_redemption(self):
        code = self.codes()[0]
        result = self.client.post("/api/v1/app/redeem", headers=self.headers, json={"code": code.lower()})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(appusers.get(self.user["id"])["points"], 50)
        with self.assertRaises(ValueError): membership.redeem(self.other["id"], code)
        listed = self.client.get("/admin/api/redemption-codes", headers=self.admin).json()
        self.assertEqual(listed["items"][0]["state"], "redeemed")
        self.assertNotIn("code_hash", listed["items"][0])
        self.assertNotIn(code, json.dumps(db.row("SELECT * FROM redemption_codes")))

    def test_expired_and_disabled_codes_do_not_credit(self):
        code = self.codes()[0]
        row = db.row("SELECT * FROM redemption_codes")
        membership.set_code_status(row["id"], 0)
        with self.assertRaises(ValueError): membership.redeem(self.user["id"], code)
        membership.set_code_status(row["id"], 1)
        db.execute("UPDATE redemption_codes SET expires_at=?", (db.now()-1,))
        with self.assertRaises(ValueError): membership.redeem(self.user["id"], code)
        self.assertEqual(appusers.get(self.user["id"])["points"], 0)

    def test_parallel_redemptions_credit_only_one_user(self):
        code = self.codes()[0]
        def use(uid):
            try: return membership.redeem(uid, code)
            except ValueError: return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(use, [self.user["id"], self.other["id"]]))
        self.assertEqual(sum(r is not None for r in results), 1)
        self.assertEqual(sum(u["points"] for u in db.rows("SELECT points FROM app_users")), 50)

    def test_plan_code_honors_issued_snapshot_even_after_plan_is_delisted(self):
        code = self.codes(kind="plan", plan_id=self.plan["id"])[0]
        membership.save_plan({"name": "改价", "duration_days": 1, "parse_limit": 5, "status": 0}, self.plan["id"])
        result = membership.redeem(self.user["id"], code)
        self.assertEqual(result["subscription"]["plan"]["duration_days"], 30)
        self.assertEqual(appusers.get(self.user["id"])["parse_limit"], 900)

    def test_failed_redemption_rolls_back_balance_ledger_and_code(self):
        code = self.codes()[0]
        original = membership._points
        def fail(*args, **kwargs):
            original(*args, **kwargs)
            raise ValueError("模拟事务失败")
        with patch.object(membership, "_points", side_effect=fail):
            with self.assertRaises(ValueError): membership.redeem(self.user["id"], code)
        self.assertEqual(appusers.get(self.user["id"])["points"], 0)
        self.assertEqual(db.row("SELECT COUNT(*) c FROM point_ledger")["c"], 0)
        self.assertIsNone(db.row("SELECT redeemed_at FROM redemption_codes")["redeemed_at"])
        membership.redeem(self.user["id"], code)

    def test_expired_user_can_login_redeem_and_renew_but_cannot_parse(self):
        appusers.update(self.user["id"], {"expire_at": db.now()-10})
        login = self.client.post("/api/v1/app/login", json={"username": "member_one", "password": "password123"})
        self.assertEqual(login.status_code, 200, login.text)
        self.assertEqual(login.json()["user"]["state"], "expired")
        self.assertEqual(self.client.get("/api/v1/app/me", headers=self.headers).status_code, 200)
        self.assertEqual(self.client.post("/api/v1/parse/link", headers=self.headers, json={"vid": "r4102i95xzo"}).status_code, 401)
        code = self.codes(kind="plan", plan_id=self.plan["id"])[0]
        r = self.client.post("/api/v1/app/redeem", headers=self.headers, json={"code": code})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(appusers.user_state(appusers.get(self.user["id"])), "active")

    def test_permissions_and_user_data_isolation(self):
        self.adjust()
        for path in ["/admin/api/subscription-plans", "/admin/api/redemption-codes", "/admin/api/point-ledger", "/admin/api/subscriptions"]:
            self.assertEqual(self.client.get(path, headers=self.headers).status_code, 401)
        r = self.client.post(f"/admin/api/app-users/{self.user['id']}/points", headers=self.headers,
                             json={"amount": 999, "remark": "hack", "request_id": "hack-test-1"})
        self.assertEqual(r.status_code, 401)
        other_headers = {"Authorization": "Bearer " + appusers.issue_session(self.other["id"])["token"]}
        wallet = self.client.get("/api/v1/app/wallet?user_id=" + str(self.user["id"]), headers=other_headers).json()
        self.assertEqual((wallet["points"], wallet["total"]), (0, 0))
        appusers.update(self.user["id"], {"status": 0})
        self.assertEqual(self.client.get("/api/v1/app/wallet", headers=self.headers).status_code, 401)

    def test_validation_batch_limits_pagination_and_code_logs_redacted(self):
        for body in [{"count": 101}, {"count": 1.1}, {"points": 0}, {"expire_days": -1}, {"kind": "invalid"}]:
            with self.assertRaises(ValueError): self.codes(**body)
        result = self.client.post("/admin/api/redemption-codes", headers=self.admin,
                                 json={"kind": "points", "points": 5, "count": 12})
        self.assertEqual(result.status_code, 200, result.text)
        code = result.json()["batch"]["codes"][0]
        page = membership.list_codes(page=2, size=10)
        self.assertEqual((page["total"], len(page["items"])), (12, 2))
        self.client.post("/api/v1/app/redeem", headers=self.headers, json={"code": code})
        for log in db.rows("SELECT req,resp FROM request_logs WHERE path LIKE '%redemption-codes%' OR path='/api/v1/app/redeem'"):
            self.assertNotIn(code, json.dumps(log))

    def test_migration_preserves_existing_user_and_history_survives_delete(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(db, "DB_PATH", os.path.join(directory, "legacy.db")):
                legacy = [item for item in db.TABLE_EXTRA_COLUMNS["app_users"] if item[0] not in ("points", "subscription_id")]
                with patch.dict(db.TABLE_EXTRA_COLUMNS, {"app_users": legacy}): db.init_db(seed=False)
                pwd, salt = security.hash_password("password123")
                db.execute("INSERT INTO app_users(username,password,salt,max_devices,parse_limit,quota_reset,created_at) VALUES(?,?,?,?,?,?,?)",
                           ("legacy_user", pwd, salt, 8, 50, "monthly", db.now()))
                db.init_db(seed=False)
                db.init_db(seed=False)
                user = appusers.get_by_username("legacy_user")
                self.assertEqual((user["max_devices"], user["parse_limit"], user["quota_reset"], user["points"]), (8, 50, "monthly", 0))
        self.adjust()
        self.purchase()
        membership.redeem(self.user["id"], self.codes()[0])
        appusers.delete(self.user["id"])
        self.assertEqual(membership.history("point_ledger", None)["total"], 3)
        self.assertIsNone(membership.history("point_ledger", None)["items"][0]["user_id"])
        self.assertEqual(membership.list_codes()["items"][0]["state"], "redeemed")


if __name__ == "__main__":
    unittest.main(verbosity=2)
