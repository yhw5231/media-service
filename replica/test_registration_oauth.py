"""Isolated registration limits, reusable codes and browser-bound Yaohuo OAuth regressions."""
import asyncio
import json
import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest.mock import AsyncMock, patch

import httpx

_TMP = tempfile.TemporaryDirectory(prefix="tvk-registration-")
os.environ["TVK_DB"] = os.path.join(_TMP.name, "test.db")
os.environ["TVK_KEEPALIVE"] = "0"
os.environ.pop("TVK_REDIS_URL", None)
from fastapi.testclient import TestClient
from server.main import app
from server import appusers, config, db, membership, settings_service as settings
from server.routers import appoauth


class RegistrationOAuth(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app, base_url="https://service.test", client=("127.0.0.1", 50000))
        login = cls.client.post("/admin/api/login", json={"username": "admin", "password": "admin888"}).json()
        cls.admin = {"Authorization": "Bearer " + login["token"]}

    def setUp(self):
        config.TRUSTED_PROXIES = ""
        self.client.cookies.clear()
        for table in ("app_oauth_flows", "app_oauth_identities", "redemption_uses", "app_registrations",
                      "redemption_codes", "point_ledger", "user_subscriptions", "subscription_plans",
                      "app_sessions", "app_devices", "app_users", "request_logs", "service_settings"):
            db.execute("DELETE FROM " + table)

    def register(self, username="new_user", device_id="device-one", **fields):
        return self.client.post("/api/v1/app/register", json={
            "username": username, "password": "password123", "device_id": device_id, **fields})

    def code(self, **fields):
        return membership.create_codes({"kind": "registration", **fields}, "admin")["codes"][0]

    def oauth_config(self, **fields):
        settings.update({"app_oauth_enabled": 1, "app_oauth_client_id": "test-client",
            "app_oauth_client_secret": "provider-private-secret",
            "app_oauth_redirect_uri": "https://service.test/api/v1/app/oauth/yaohuo/callback", **fields})

    def start(self, **fields):
        response = self.client.post(appoauth.PREFIX + "/start", json={"device_id": "oauth-device", **fields})
        self.assertEqual(response.status_code, 200, response.text)
        return parse_qs(urlsplit(response.json()["authorization_url"]).query)["state"][0]

    def callback(self, state, subject=12345, **params):
        with patch.object(appoauth, "_fetch_profile", new=AsyncMock(return_value={"userid": subject, "nickname": "妖火昵称"})):
            return self.client.get(appoauth.PREFIX + "/callback",
                params={"state": state, "code": "provider-code", **params}, follow_redirects=False)

    def exchange(self, callback):
        fragment = parse_qs(urlsplit(callback.headers["location"]).fragment)
        self.assertIn("oauth_ticket", fragment, fragment)
        return self.client.post(appoauth.PREFIX + "/exchange", json={"ticket": fragment["oauth_ticket"][0]})

    def test_public_config_and_registration_cannot_override_defaults(self):
        settings.update({"app_default_max_devices": 2, "app_default_parse_limit": 75})
        self.assertFalse(self.client.get("/api/v1/app/auth-config").json()["oauth_enabled"])
        response = self.register(max_devices=9999, parse_limit=999999, source="admin")
        self.assertEqual(response.status_code, 200, response.text)
        user = response.json()["user"]
        self.assertEqual((user["max_devices"], user["parse_limit"]), (2, 75))
        record = db.row("SELECT * FROM app_registrations")
        self.assertEqual((record["source"], record["ip"], record["device_id"]), ("normal", "127.0.0.1", "device-one"))

    def test_normal_registration_toggle_preserves_login_and_admin_creation(self):
        self.register()
        settings.update({"app_register_enabled": 0, "app_register_code_required": 1, "app_register_device_limit": 1})
        self.assertEqual(self.register("closed_user").status_code, 400)
        login = self.client.post("/api/v1/app/login", json={"username": "new_user", "password": "password123"})
        self.assertEqual(login.status_code, 200)
        admin = self.client.post("/admin/api/app-users", headers=self.admin, json={"username": "manual_user", "password": "password123"})
        self.assertEqual(admin.status_code, 200, admin.text)

    def test_device_limit_requires_id_and_survives_unbind_and_delete(self):
        settings.update({"app_register_device_limit": 1})
        self.assertEqual(self.register(device_id="").status_code, 400)
        self.assertEqual(self.register(device_id="x" * 201).status_code, 400)
        first = self.register().json()
        db.execute("DELETE FROM app_devices WHERE user_id=?", (first["user"]["id"],))
        self.assertIn("设备", self.register("second_user").json()["msg"])
        appusers.delete(first["user"]["id"])
        self.assertEqual(self.register("third_user").status_code, 400)
        self.assertEqual(self.register("different_device", "device-two").status_code, 200)

    def test_device_headers_and_nested_ids_cannot_bypass_limit(self):
        settings.update({"app_register_device_limit": 1})
        self.register()
        response = self.client.post("/api/v1/app/register", headers={"X-Device-Id": "device-one"},
            json={"username": "another_user", "password": "password123", "device_id": "fake"})
        self.assertEqual(response.status_code, 400)
        response = self.register("nested_user", "", device={"guid": "device-one"})
        self.assertEqual(response.status_code, 400)

    def test_ip_limit_ignores_forged_ip_and_releases_after_window(self):
        settings.update({"app_register_ip_limit": 1, "app_register_ip_window_hours": 1})
        self.register()
        response = self.client.post("/api/v1/app/register", headers={"X-Forwarded-For": "203.0.113.9"},
            json={"username": "another_user", "password": "password123", "ip": "198.51.100.2"})
        self.assertEqual(response.status_code, 400)
        db.execute("UPDATE app_registrations SET created_at=?", (db.now() - 3601,))
        self.assertEqual(self.register("after_window", "device-two").status_code, 200)

    def test_ip_limit_uses_trusted_proxy_address(self):
        config.TRUSTED_PROXIES = "127.0.0.1/32"
        self.addCleanup(setattr, config, "TRUSTED_PROXIES", "")
        settings.update({"app_register_ip_limit": 1})
        def submit(username, ip):
            return self.client.post("/api/v1/app/register", headers={"X-Forwarded-For": ip}, json={"username": username, "password": "password123"})
        self.assertEqual(submit("proxy_one", "203.0.113.9").status_code, 200)
        self.assertEqual(submit("proxy_two", "203.0.113.10").status_code, 200)
        self.assertEqual(submit("proxy_three", "203.0.113.9").status_code, 400)

    def test_parallel_registrations_cannot_bypass_ip_or_device_limits(self):
        for policy in ({"app_register_device_limit": 1}, {"app_register_device_limit": 0, "app_register_ip_limit": 1}):
            db.execute("DELETE FROM app_registrations")
            settings.update(policy)
            def submit(i):
                return appusers.register("parallel_" + str(i) + str(policy["app_register_device_limit"]),
                    "password123", source="normal", ip="203.0.113.9", device_id="shared-device")[0]
            with ThreadPoolExecutor(max_workers=6) as executor:
                results = list(executor.map(submit, range(6)))
            self.assertEqual(sum(bool(result) for result in results), 1)

    def test_required_code_validation_and_registration_are_atomic(self):
        settings.update({"app_register_code_required": 1})
        self.assertEqual(self.register().status_code, 400)
        self.assertEqual(self.register(registration_code="bad-code").status_code, 400)
        self.assertEqual(db.row("SELECT COUNT(*) n FROM app_users")["n"], 0)
        self.assertEqual(db.row("SELECT COUNT(*) n FROM app_registrations")["n"], 0)
        code = self.code(max_uses=2)
        self.assertEqual(self.register(registration_code=code).status_code, 200)
        self.assertEqual(self.register("new_user_two", "device-two", code=code).status_code, 200)
        self.assertEqual(self.register("new_user_three", "device-three", registration_code=code).status_code, 400)
        self.assertEqual(db.row("SELECT used_count FROM redemption_codes")["used_count"], 2)

    def test_invalid_or_disabled_code_rolls_back_and_duplicate_username_does_not_consume(self):
        code = self.code()
        self.register()
        self.assertEqual(self.register(registration_code=code).status_code, 400)
        self.assertEqual(db.row("SELECT used_count FROM redemption_codes")["used_count"], 0)
        db.execute("UPDATE redemption_codes SET status=0")
        self.assertEqual(self.register("disabled_code", registration_code=code).status_code, 400)
        db.execute("UPDATE redemption_codes SET status=1,expires_at=?", (db.now()-1,))
        self.assertEqual(self.register("expired_code", registration_code=code).status_code, 400)
        self.assertEqual(db.row("SELECT COUNT(*) n FROM app_users")["n"], 1)

    def test_registration_with_points_or_plan_code_grants_benefits_once(self):
        settings.update({"app_register_code_required": 1})
        code = self.code(kind="points", points=80, max_uses=2)
        result = self.register(registration_code=code).json()
        self.assertEqual(result["user"]["points"], 80)
        with self.assertRaises(ValueError):
            membership.redeem(result["user"]["id"], code)
        plan = membership.save_plan({"name": "注册套餐", "price_points": 0, "duration_days": 7,
            "max_devices": 8, "parse_limit": 888, "quota_reset": "weekly"})
        code = self.code(kind="plan", plan_id=plan["id"])
        result = self.register("plan_user", "device-two", registration_code=code).json()
        self.assertEqual((result["user"]["max_devices"], result["user"]["parse_limit"]), (8, 888))
        self.assertEqual(result["user"]["subscription"]["plan"]["id"], plan["id"])

    def test_multiple_use_codes_prevent_repeat_and_support_pause(self):
        code = self.code(kind="points", points=40, max_uses=3)
        user, _ = appusers.register("redeem_user", "password123")
        membership.redeem(user["id"], code)
        listed = membership.list_codes()["items"][0]
        self.assertEqual((listed["state"], listed["remaining_uses"]), ("partial", 2))
        with self.assertRaises(ValueError): membership.redeem(user["id"], code)
        membership.set_code_status(listed["id"], 0)
        other, _ = appusers.register("redeem_other", "password123")
        with self.assertRaises(ValueError): membership.redeem(other["id"], code)
        membership.set_code_status(listed["id"], 1)
        membership.redeem(other["id"], code)
        self.assertEqual(membership.list_codes()["items"][0]["used_count"], 2)
        with self.assertRaises(ValueError): membership.create_codes({"kind": "registration", "max_uses": 0}, "admin")
        with self.assertRaises(ValueError): membership.redeem(other["id"], self.code())

    def test_parallel_multi_use_code_cannot_exceed_count(self):
        code = self.code(kind="points", points=10, max_uses=3)
        users = [appusers.register("concurrent_" + str(i), "password123")[0] for i in range(8)]
        def redeem(user):
            try: return membership.redeem(user["id"], code)
            except ValueError: return None
        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(executor.map(redeem, users))
        self.assertEqual(sum(bool(result) for result in results), 3)
        self.assertEqual(db.row("SELECT SUM(points) n FROM app_users")["n"], 30)

    def test_settings_mask_secret_validate_batch_and_require_admin(self):
        self.oauth_config()
        snapshot = self.client.get("/admin/api/system-settings", headers=self.admin).json()
        self.assertNotIn("provider-private-secret", json.dumps(snapshot))
        settings.update({"app_oauth_client_secret": settings.SECRET_MASK})
        self.assertEqual(settings.get("app_oauth_client_secret"), "provider-private-secret")
        with self.assertRaises(ValueError):
            settings.update({"app_register_enabled": 0, "app_oauth_redirect_uri": "http://unsafe/callback"})
        self.assertEqual(settings.get("app_register_enabled"), 1)
        self.assertEqual(self.client.patch("/admin/api/system-settings", json={"app_register_enabled": 0}).status_code, 401)
        public = self.client.get("/api/v1/app/auth-config").text
        self.assertNotIn("test-client", public)
        self.assertNotIn("provider-private-secret", public)

    def test_oauth_disabled_incomplete_and_exact_authorization_parameters(self):
        self.assertEqual(self.client.post(appoauth.PREFIX + "/start", json={}).status_code, 400)
        with self.assertRaisesRegex(ValueError, "开启妖火授权登录时请填写"):
            settings.update({"app_oauth_enabled": 1})
        # An incomplete configuration left by an older release must still fail safely.
        db.set_setting("app_oauth_enabled", 1)
        self.assertEqual(self.client.post(appoauth.PREFIX + "/start", json={}).status_code, 400)
        self.oauth_config()
        state = self.start()
        self.assertGreaterEqual(len(state), 40)
        response = self.client.post(appoauth.PREFIX + "/start", json={})
        query = parse_qs(urlsplit(response.json()["authorization_url"]).query)
        self.assertEqual((query["scope"], query["response_type"]), (["profile"], ["code"]))
        self.assertNotIn("client_secret", query)
        self.assertIn("HttpOnly", response.headers["set-cookie"])
        self.assertIn("Secure", response.headers["set-cookie"])

    def test_oauth_first_registration_uses_separate_defaults_and_returns_local_session(self):
        self.oauth_config(app_oauth_default_max_devices=7, app_oauth_default_parse_limit=654,
                          app_oauth_default_quota_reset="monthly", app_oauth_default_expire_days=5)
        response = self.exchange(self.callback(self.start()))
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        user = result["user"]
        self.assertEqual((user["max_devices"], user["parse_limit"], user["quota_reset"]), (7, 654, "monthly"))
        self.assertAlmostEqual(user["expire_at"], db.now() + 5 * 86400, delta=5)
        self.assertEqual(user["nick"], "妖火昵称")
        self.assertTrue(result["token"].startswith("app_"))
        self.assertEqual(db.row("SELECT source FROM app_registrations")["source"], "yaohuo")

    def test_existing_oauth_user_keeps_quota_and_logs_in_after_registration_closed(self):
        self.oauth_config()
        first = self.exchange(self.callback(self.start())).json()["user"]
        appusers.update(first["id"], {"parse_limit": 17, "max_devices": 9})
        settings.update({"app_register_enabled": 0, "app_oauth_register_enabled": 0,
            "app_register_code_required": 1, "app_register_device_limit": 1, "app_register_ip_limit": 1,
            "app_oauth_default_parse_limit": 999})
        again = self.exchange(self.callback(self.start())).json()["user"]
        self.assertEqual((again["id"], again["parse_limit"], again["max_devices"]), (first["id"], 17, 9))
        self.assertEqual(db.row("SELECT COUNT(*) n FROM app_users")["n"], 1)
        self.assertEqual(db.row("SELECT COUNT(*) n FROM app_registrations")["n"], 1)
        callback = self.callback(self.start(), subject=9876)
        self.assertIn("oauth_error", callback.headers["location"])

    def test_oauth_new_users_share_ip_device_and_code_policy_with_normal_registration(self):
        self.oauth_config(app_register_enabled=0, app_register_code_required=1, app_register_device_limit=1)
        self.assertIn("oauth_error", self.callback(self.start()).headers["location"])
        code = self.code(max_uses=3)
        response = self.exchange(self.callback(self.start(registration_code=code)))
        self.assertEqual(response.status_code, 200, response.text)
        denied = self.callback(self.start(registration_code=code), subject=12346)
        self.assertIn("设备", parse_qs(urlsplit(denied.headers["location"]).fragment)["oauth_error"][0])
        settings.update({"app_register_enabled": 1, "app_register_ip_limit": 1})
        self.assertEqual(self.register("normal_after_oauth", registration_code=code).status_code, 400)
        self.assertEqual(db.row("SELECT used_count FROM redemption_codes")["used_count"], 1)

    def test_oauth_state_cookie_expiry_replay_and_ticket_binding(self):
        self.oauth_config()
        state = self.start()
        stranger = TestClient(app, base_url="https://service.test")
        self.assertEqual(stranger.get(appoauth.PREFIX + "/callback", params={"state": state, "code": "stolen"}).status_code, 400)
        callback = self.callback(state)
        self.assertEqual(self.callback(state).status_code, 400)
        ticket = parse_qs(urlsplit(callback.headers["location"]).fragment)["oauth_ticket"][0]
        self.assertEqual(stranger.post(appoauth.PREFIX + "/exchange", json={"ticket": ticket}).status_code, 400)
        self.assertEqual(self.exchange(callback).status_code, 200)
        self.assertEqual(self.exchange(callback).status_code, 400)
        state = self.start()
        db.execute("UPDATE app_oauth_flows SET expires_at=?", (db.now()-1,))
        self.assertEqual(self.callback(state).status_code, 400)

    def test_oauth_cancel_bad_profile_and_upstream_failure_create_no_account(self):
        self.oauth_config()
        self.assertIn("oauth_error", self.callback(self.start(), error="access_denied").headers["location"])
        self.assertIn("oauth_error", self.callback(self.start(), subject="bad-id").headers["location"])
        state = self.start()
        with patch.object(appoauth, "_fetch_profile", new=AsyncMock(side_effect=httpx.ConnectError("provider unavailable"))):
            response = self.client.get(appoauth.PREFIX + "/callback", params={"state": state, "code": "code"}, follow_redirects=False)
        self.assertIn("oauth_error", response.headers["location"])
        self.assertEqual(db.row("SELECT COUNT(*) n FROM app_users")["n"], 0)

    def test_oauth_cannot_attach_to_existing_username_or_login_disabled_account(self):
        self.oauth_config()
        local, _ = appusers.register("yh_12345", "password123")
        oauth = self.exchange(self.callback(self.start())).json()["user"]
        self.assertNotEqual(local["id"], oauth["id"])
        appusers.update(oauth["id"], {"status": 0})
        self.assertIn("oauth_error", self.callback(self.start()).headers["location"])

    def test_oauth_rechecks_settings_at_callback_and_exchange(self):
        self.oauth_config()
        state = self.start()
        settings.update({"app_oauth_client_id": "changed-client"})
        self.assertIn("oauth_error", self.callback(state).headers["location"])
        callback = self.callback(self.start())
        settings.update({"app_oauth_enabled": 0})
        self.assertEqual(self.exchange(callback).status_code, 400)

    def test_real_exchange_request_uses_form_secret_and_bearer_profile(self):
        self.oauth_config()
        calls = []
        def handle(request):
            calls.append(request)
            if request.url.path.endswith("Token.aspx"):
                return httpx.Response(200, json={"access_token": "upstream-private-token"})
            return httpx.Response(200, json={"userid": 2468, "nickname": "测试"})
        client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        with patch.object(appoauth.httpx, "AsyncClient", return_value=client):
            profile = asyncio.run(appoauth._fetch_profile(appoauth._config(), "provider-auth-code"))
        self.assertEqual(profile["userid"], 2468)
        self.assertEqual(parse_qs(calls[0].content.decode())["client_secret"], ["provider-private-secret"])
        self.assertEqual(calls[1].headers["authorization"], "Bearer upstream-private-token")

    def test_registration_codes_and_oauth_tickets_are_redacted_from_logs(self):
        self.oauth_config()
        code = self.code()
        self.register(registration_code=code)
        callback = self.callback(self.start())
        self.exchange(callback)
        logs = json.dumps(db.rows("SELECT req,resp FROM request_logs"))
        self.assertNotIn(code, logs)
        self.assertNotIn("provider-private-secret", logs)
        ticket = parse_qs(urlsplit(callback.headers["location"]).fragment)["oauth_ticket"][0]
        self.assertNotIn(ticket, logs)
        self.assertNotIn(code.replace("-", ""), json.dumps(db.rows("SELECT * FROM app_oauth_flows")))

    def test_oauth_registration_clamps_quota_code_and_returns_cap_warning(self):
        self.oauth_config()
        settings.update({"app_user_max_devices_limit": 4, "app_user_max_parse_limit": 320})
        code = self.code(kind="quota", add_devices=2, add_parse_limit=50)
        exchanged = self.exchange(self.callback(self.start(registration_code=code)))
        self.assertEqual(exchanged.status_code, 200, exchanged.text)
        payload = exchanged.json()
        self.assertEqual(payload["msg"], "授权注册成功；设备数最高只能提升到上限 4 台，本次实际增加 1 台；"
                                         "解析次数最高只能提升到上限 320 次，本次实际增加 20 次")
        self.assertEqual((payload["user"]["max_devices"], payload["user"]["parse_limit"]), (4, 320))
        self.assertEqual(db.row("SELECT used_count FROM redemption_codes")["used_count"], 1)
        self.assertEqual(db.row("SELECT COUNT(*) n FROM redemption_uses")["n"], 1)

    def test_legacy_code_migration_preserves_spent_codes_and_is_repeatable(self):
        legacy_path = Path(_TMP.name) / "legacy.db"
        legacy_path.unlink(missing_ok=True)
        legacy_schema = db.SCHEMA.replace("'points','plan','registration'", "'points','plan'")
        with sqlite3.connect(legacy_path) as conn:
            conn.executescript(legacy_schema)
            conn.execute("INSERT INTO redemption_codes(code_hash,code_hint,kind,points,batch,redeemed_username,redeemed_at,actor,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (membership.code_hash("A" * 24), "AAAA", "points", 50, "legacy", "deleted-user", db.now()-100, "admin", db.now()-200))
        with patch.object(db, "DB_PATH", legacy_path):
            db.init_db(seed=False)
            db.init_db(seed=False)
            code = membership.list_codes()["items"][0]
            self.assertEqual((code["max_uses"], code["used_count"], code["state"]), (1, 1, "redeemed"))
            self.assertEqual(db.row("SELECT COUNT(*) n FROM redemption_uses")["n"], 1)
            membership.create_codes({"kind": "registration", "max_uses": 5}, "admin")
            self.assertEqual(db.rows("PRAGMA foreign_key_check"), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
