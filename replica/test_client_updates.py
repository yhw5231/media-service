"""Isolated release configuration and public update-check API regression tests."""
import os
import tempfile
import unittest

_TMP = tempfile.TemporaryDirectory(prefix="tvk-client-updates-")
os.environ["TVK_DB"] = os.path.join(_TMP.name, "test.db")
os.environ["TVK_KEEPALIVE"] = "0"
os.environ.pop("TVK_REDIS_URL", None)
from fastapi.testclient import TestClient
from server.main import app
from server import appusers, client_updates, db


class ClientUpdates(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)
        token = cls.client.post("/admin/api/login", json={"username":"admin", "password":"admin888"}).json()["token"]
        cls.admin = {"Authorization":"Bearer " + token}

    def setUp(self):
        db.execute("DELETE FROM client_updates")

    def save(self, kind="android", **fields):
        return self.client.put("/admin/api/client-updates/" + kind, headers=self.admin, json={
            "latest_version":"1.10.0", "latest_version_code":20,
            "update_url":"https://example.test/android.apk", **fields})

    def check(self, kind="android", version="1.9.0", **params):
        return self.client.get("/api/v1/app/update/check", params={"client_type":kind, "version":version, **params})

    def test_unconfigured_clients_return_no_update_without_login(self):
        response = self.check()
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertFalse(data["enabled"])
        self.assertFalse(data["update_available"])
        self.assertEqual(data["update_url"], "")
        self.assertEqual(response.headers["cache-control"], "no-store")

    def test_admin_operations_require_admin_and_reject_service_user(self):
        for method, path, body in (("GET", "/admin/api/client-updates", None),
                ("POST", "/admin/api/client-updates", {"client_type":"android"}),
                ("PUT", "/admin/api/client-updates/android", {}),
                ("PATCH", "/admin/api/client-updates/android", {}),
                ("DELETE", "/admin/api/client-updates/android", None)):
            response = self.client.request(method, path, json=body)
            self.assertEqual(response.status_code, 401, response.text)
        user, _ = appusers.register("update_viewer", "password123")
        headers = {"Authorization":"Bearer " + appusers.issue_session(user["id"])["token"]}
        self.assertEqual(self.client.get("/admin/api/client-updates", headers=headers).status_code, 401)

    def test_platforms_are_independent_and_configuration_survives_restart(self):
        self.assertEqual(self.save().status_code, 200)
        self.assertEqual(self.save("ios", latest_version="2.0.0", update_url="https://apps.apple.com/app/id123").status_code, 200)
        db.init_db(seed=False)
        android, ios = self.check().json(), self.check("ios").json()
        self.assertEqual((android["latest_version"], ios["latest_version"]), ("1.10.0", "2.0.0"))
        self.assertNotEqual(android["update_url"], ios["update_url"])
        listed = self.client.get("/admin/api/client-updates", headers=self.admin).json()
        self.assertEqual(len(listed["items"]), 2)
        self.assertIn("tv", listed["client_types"])
        self.assertFalse(self.check("windows").json()["update_available"])

    def test_aliases_and_custom_client_types(self):
        self.save("android_tv")
        self.assertTrue(self.check("tv").json()["update_available"])
        self.assertEqual(self.check("AndroidTV").json()["client_type"], "tv")
        response = self.save("PC")
        self.assertEqual(response.json()["item"]["client_type"], "windows")
        self.assertTrue(self.check("win32").json()["update_available"])
        self.save("android-arm64")
        self.assertTrue(self.check("android-arm64").json()["update_available"])
        self.assertFalse(self.check("android").json()["update_available"])

    def test_post_create_partial_edit_disable_enable_and_delete(self):
        response = self.client.post("/admin/api/client-updates", headers=self.admin, json={
            "client_type":"linux", "latest_version":"1.2.0", "update_url":"https://example.test/linux.tar.gz"})
        self.assertEqual(response.status_code, 200, response.text)
        endpoint = "/admin/api/client-updates/linux"
        self.client.patch(endpoint, headers=self.admin, json={"release_notes":"Linux 更新说明"})
        self.assertEqual(self.check("linux", "1.0").json()["release_notes"], "Linux 更新说明")
        self.client.patch(endpoint, headers=self.admin, json={"enabled":False})
        data = self.check("linux", "1.0").json()
        self.assertFalse(data["update_available"])
        self.assertEqual((data["latest_version"], data["update_url"]), ("", ""))
        self.client.patch(endpoint, headers=self.admin, json={"enabled":True})
        self.assertTrue(self.check("linux", "1.0").json()["update_available"])
        self.assertEqual(self.client.delete(endpoint, headers=self.admin).status_code, 200)
        self.assertFalse(self.check("linux", "1.0").json()["update_available"])

    def test_numeric_versions_do_not_compare_lexicographically_or_downgrade(self):
        self.save()
        for version, expected in (("1.9.99", True), ("1.10", False), ("1.10.0.0", False),
                                  ("1.10.1", False), ("2.0", False), ("v1.8.0", True)):
            with self.subTest(version=version):
                self.assertEqual(self.check(version=version).json()["update_available"], expected)
        self.assertFalse(self.check(version="1.10").json()["update_available"])

    def test_same_version_build_comparison_and_missing_build(self):
        self.save(latest_version="1.2.3", latest_version_code=18)
        for code, expected in ((17, True), (18, False), (19, False), (0, True)):
            self.assertEqual(self.check(version="1.2.3", version_code=code).json()["update_available"], expected)
        self.assertFalse(self.check(version="1.2.3").json()["update_available"])
        self.assertFalse(self.check(version="1.3.0", version_code=1).json()["update_available"])

    def test_flutter_version_build_notation_and_conflicting_builds(self):
        self.assertEqual(self.save(latest_version="0.3.2+18", latest_version_code=0).json()["item"]["latest_version_code"], 18)
        self.assertTrue(self.check(version="0.3.2+17").json()["update_available"])
        self.assertFalse(self.check(version="0.3.2+18").json()["update_available"])
        self.assertFalse(self.check(version="0.3.2+19").json()["update_available"])
        self.assertEqual(self.check(version="0.3.2+18", version_code=19).status_code, 400)
        self.assertEqual(self.save(latest_version="0.3.2+18", latest_version_code=19).status_code, 400)

    def test_prerelease_ordering(self):
        self.save(latest_version="1.2.3", latest_version_code=0)
        self.assertTrue(self.check(version="1.2.3-rc.1").json()["update_available"])
        self.save(latest_version="1.2.3-rc.10", latest_version_code=0)
        for version, expected in (("1.2.3-beta", True), ("1.2.3-rc.2", True),
                                   ("1.2.3-rc.10", False), ("1.2.3", False)):
            self.assertEqual(self.check(version=version).json()["update_available"], expected)

    def test_version_only_release_has_no_fake_build_update(self):
        self.save(latest_version="1.2.3", latest_version_code=0)
        self.assertFalse(self.check(version="1.2.3", version_code=7).json()["update_available"])
        self.assertTrue(self.check(version="1.2.2", version_code=99).json()["update_available"])

    def test_invalid_version_or_url_leaves_previous_configuration_intact(self):
        original = self.save().json()["item"]
        for fields in ({"latest_version":"bad-version"}, {"update_url":"javascript:alert(1)"},
                {"update_url":"https://user:password@example.test/update"}, {"update_url":"https://example.test/a b"},
                {"update_url":"https://example.test:bad/file"}, {"latest_version_code":-1},
                {"enabled":2}, {"release_notes":"x"*5001}, {"unknown":1}):
            with self.subTest(fields=fields):
                response = self.save(**fields)
                self.assertEqual(response.status_code, 400, response.text)
                self.assertEqual(client_updates.list_updates()[0], original)

    def test_disabled_draft_can_be_empty_but_cannot_be_enabled(self):
        response = self.save(latest_version="", latest_version_code=0, update_url="", enabled=0)
        self.assertEqual(response.status_code, 200, response.text)
        response = self.client.patch("/admin/api/client-updates/android", headers=self.admin, json={"enabled":1})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(self.check().json()["enabled"])

    def test_invalid_public_inputs_return_clear_errors(self):
        self.save()
        for params in ({}, {"client_type":"android"}, {"version":"1.0.0"},
                {"client_type":"android", "version":"bad"},
                {"client_type":"../android", "version":"1.0"},
                {"client_type":"android", "version":"1.0", "version_code":"1.5"}):
            response = self.client.get("/api/v1/app/update/check", params=params)
            self.assertEqual(response.status_code, 400, response.text)

    def test_post_and_header_parameters_and_no_quota_consumption(self):
        self.save()
        before = db.row("SELECT COUNT(*) n FROM parse_records")["n"]
        response = self.client.post("/api/v1/app/update/check", json={"platform":"android",
            "current_version":"1.10.0", "build_number":19})
        self.assertTrue(response.json()["update_available"])
        response = self.client.get("/api/v1/app/update/check", headers={"X-Client-Type":"android", "X-App-Version":"1.9.0"})
        self.assertTrue(response.json()["update_available"])
        self.assertEqual(db.row("SELECT COUNT(*) n FROM parse_records")["n"], before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
