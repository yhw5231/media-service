"""解析记录：剧集名称、解析链接留档、默认 30 天保留期（无需真实上游账号）。"""
from __future__ import annotations

import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from unittest.mock import AsyncMock, patch

_TMP = tempfile.TemporaryDirectory(prefix="tvk-records-")
os.environ["TVK_DB"] = os.path.join(_TMP.name, "test.db")
os.environ["TVK_KEEPALIVE"] = "0"
os.environ.pop("TVK_REDIS_URL", None)

from fastapi.testclient import TestClient  # noqa: E402

from server import appusers, db, parse_records, settings_service  # noqa: E402
from server.main import app  # noqa: E402
from server.routers import official as official_router  # noqa: E402
from server.routers import parse as parse_router  # noqa: E402

DAY = 86400


def parse_payload(title: str, url: str) -> dict:
    return {
        "code": 0,
        "msg": "ok",
        "media": {"vid": "v0034grsdx1", "cid": "c1", "title": title, "duration": 2687},
        "playurls": [
            {"defn": "shd", "label": "准高清 720P", "url": url, "available": True},
            {"defn": "fhd", "label": "高清 1080P", "url": "", "available": False},
        ],
        "qualities": [
            {"defn": "shd", "label": "准高清 720P", "url": url, "available": True},
            {"defn": "fhd", "label": "高清 1080P", "url": "", "available": False},
        ],
        "trace": {"upstream": "phone/getvinfo"},
    }


def gateway_payload(title: str) -> dict:
    primary = "https://cdn.example/live/one.m3u8?vkey=AAA"
    return {
        "code": 0,
        "msg": "ok",
        "data": {
            "vid": "v0034grsdx1",
            "cid": "c1",
            "title": title,
            "defn": "shd",
            "served_defn": "shd",
            "defn_label": "准高清 720P",
            "playurl": primary,
            "urls": [
                {"defn": "shd", "label": "准高清 720P", "url": primary, "fn": "one.m3u8", "vkey": "AAA"},
                {"defn": "shd", "label": "准高清 720P", "url": "https://cdn2.example/live/two.m3u8?vkey=BBB", "fn": "two.m3u8", "vkey": "BBB"},
            ],
            "all_defns": [
                {"defn": "shd", "label": "准高清 720P", "url": primary, "available": True},
                {"defn": "fhd", "label": "高清 1080P", "url": "https://cdn.example/live/fhd.m3u8?vkey=CCC", "available": True},
                {"defn": "uhd", "label": "4K", "url": "", "available": False},
            ],
        },
        "trace": {"upstream": "live", "account_id": 1, "attempts": []},
    }


class ResultInspection(unittest.TestCase):
    def test_parse_result_keeps_title_and_only_usable_unique_links(self):
        title, links = parse_records.inspect_result(parse_payload("庆余年第二季_01", "https://cdn.example/a.m3u8?vkey=1"))
        self.assertEqual(title, "庆余年第二季_01")
        self.assertEqual(links, [{"defn": "shd", "label": "准高清 720P", "url": "https://cdn.example/a.m3u8?vkey=1"}])

    def test_gateway_result_keeps_episode_title_and_all_cdn_lines(self):
        title, links = parse_records.inspect_result(gateway_payload("庆余年第二季_02"))
        self.assertEqual(title, "庆余年第二季_02")
        self.assertEqual(
            [link["url"] for link in links],
            [
                "https://cdn.example/live/one.m3u8?vkey=AAA",
                "https://cdn2.example/live/two.m3u8?vkey=BBB",
                "https://cdn.example/live/fhd.m3u8?vkey=CCC",
            ],
        )
        self.assertEqual(links[1]["defn"], "shd")
        self.assertEqual(links[2]["label"], "高清 1080P")

    def test_official_json_and_raw_upstream_shapes(self):
        official = {
            "s": "o", "msg": "", "ti": "繁花_01",
            "vl": {"cnt": 1, "vi": [{"vid": "v1", "ti": "繁花_01", "defn": "shd", "cname": "准高清;(720P)",
                                      "fn": "a.p4.pdl.m3u8", "fvkey": "KEY", "url": "https://cdn.example/a.p4.pdl.m3u8"}]},
        }
        title, links = parse_records.inspect_result(official)
        self.assertEqual(title, "繁花_01")
        self.assertEqual(links, [{"defn": "shd", "label": "准高清;(720P)", "url": "https://cdn.example/a.p4.pdl.m3u8?vkey=KEY"}])
        # 复刻端官方 JSON 的 url/playurl 已经是完整地址。
        official["vl"]["vi"][0].update(url="https://cdn.example/full.m3u8?vkey=FULL", playurl="https://cdn.example/full.m3u8?vkey=FULL")
        _, links = parse_records.inspect_result(official)
        self.assertEqual([link["url"] for link in links], ["https://cdn.example/full.m3u8?vkey=FULL"])

    def test_tv_xml_shape_and_raw_response_decoding(self):
        xml = (
            '<?xml version="1.0" encoding="utf-8"?><root><s>o</s><em>0</em><ti>尚公主 EP1</ti>'
            '<vl><cnt>1</cnt><vi><vid>v2</vid><fn>ep1.p4.pdl.m3u8</fn><fvkey>XMLKEY</fvkey>'
            '<defn>shd</defn><cname>准高清 720P</cname><ul><ui><url>https://cdn.example/base/</url></ui></ul>'
            '</vi></vl></root>'
        ).encode("utf-8")
        decoded = parse_records.decode_raw(xml, {})
        title, links = parse_records.inspect_result(decoded)
        self.assertEqual(title, "尚公主 EP1")
        self.assertEqual(links, [{"defn": "shd", "label": "准高清 720P", "url": "https://cdn.example/base/ep1.p4.pdl.m3u8?vkey=XMLKEY"}])

        qz = 'QZOutputJson={"s":"o","vl":{"vi":[{"ti":"剧名_03","defn":"hd","playurl":"https://cdn.example/q.mp4?vkey=Q"}]}};'.encode("utf-8")
        decoded = parse_records.decode_raw(qz, {})
        self.assertEqual(parse_records.inspect_result(decoded), ("剧名_03", [{"defn": "hd", "label": "", "url": "https://cdn.example/q.mp4?vkey=Q"}]))

    def test_invalid_or_unsafe_links_are_ignored(self):
        result = {"code": 0, "title": "剧", "playurl": "javascript:alert(1)", "urls": [
            {"url": "not a url"}, {"url": "https://cdn.example/ok.m3u8?vkey=X"},
        ]}
        _, links = parse_records.inspect_result(result)
        self.assertEqual([link["url"] for link in links], ["https://cdn.example/ok.m3u8?vkey=X"])
        self.assertEqual(parse_records.with_links({"links_json": "{broken"})["links"], [])


class ParseRecordsApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)
        login = cls.client.post("/admin/api/login", json={"username": "admin", "password": "admin888"}).json()
        cls.admin = {"Authorization": "Bearer " + login["token"]}

    def setUp(self):
        db.execute("DELETE FROM parse_records")
        db.execute("DELETE FROM service_settings WHERE key='parse_record_retention_days'")

    def test_parse_link_records_episode_title_and_link(self):
        url = "https://cdn.example/show/ep1.m3u8?vkey=SECRET1"
        with patch.object(parse_router, "finish_parse", new=AsyncMock(return_value=parse_payload("庆余年第二季_01", url))):
            res = self.client.post("/api/v1/parse/link", headers=self.admin, json={"vid": "v0034grsdx1"})
        self.assertEqual(res.status_code, 200, res.text)
        data = self.client.get("/admin/api/parse-records", headers=self.admin).json()
        self.assertEqual(data["total"], 1)
        row = data["items"][0]
        self.assertEqual(row["title"], "庆余年第二季_01")
        self.assertEqual(row["status"], "success")
        self.assertEqual(row["links"], [{"defn": "shd", "label": "准高清 720P", "url": url}])
        self.assertEqual(row["urls"], [url])
        self.assertEqual(data["retention_days"], 30)
        # 支持按剧集名称、解析链接搜索
        for keyword in ("第二季", "SECRET1"):
            found = self.client.get("/admin/api/parse-records", headers=self.admin, params={"keyword": keyword}).json()
            self.assertEqual(found["total"], 1, keyword)
        self.assertEqual(self.client.get("/admin/api/parse-records", headers=self.admin, params={"keyword": "不存在"}).json()["total"], 0)

    def test_gateway_and_official_xml_records_keep_title_and_links(self):
        with patch("server.gateway.call_vinfo", new=AsyncMock(return_value=gateway_payload("庆余年第二季_02"))):
            res = self.client.post("/api/v1/gateway/vinfo", headers=self.admin, json={"vid": "v0034grsdx1", "defn": "shd"})
        self.assertEqual(res.status_code, 200, res.text)
        # TV 端 JSON/XML 渲染后，记录仍能还原标题与完整直链（base + fn + vkey）。
        with patch("server.gateway.call_vinfo", new=AsyncMock(return_value=gateway_payload("庆余年第二季_03"))):
            tv_xml = self.client.post("/api/v1/gateway/vinfo?otype=xml", headers={**self.admin, "X-Client-Type": "tv"}, json={"vid": "v0034grsdx1", "defn": "shd"})
        self.assertEqual(tv_xml.status_code, 200, tv_xml.text[:200])
        self.assertIn("application/xml", tv_xml.headers.get("content-type", ""))
        self.assertIn("one.m3u8", tv_xml.text)
        payload = gateway_payload("繁花_01")
        payload["data"]["urls"] = [{"defn": "shd", "label": "准高清 720P", "url": "https://cdn.example/official.m3u8?vkey=RAW"}]
        payload["data"]["all_defns"] = []
        payload["data"]["playurl"] = "https://cdn.example/official.m3u8?vkey=RAW"
        # 官方 /getvinfo?otype=xml 走 official.call_vinfo，再序列化为 XML；记录要能从原始 XML 还原标题与链接。
        with patch.object(official_router, "call_vinfo", new=AsyncMock(return_value=payload)):
            official = self.client.get("/getvinfo?vid=v0034grsdx1&otype=xml", headers=self.admin)
        self.assertEqual(official.status_code, 200, official.text[:200])
        self.assertIn("official.m3u8", official.text)
        rows = self.client.get("/admin/api/parse-records?size=10", headers=self.admin).json()["items"]
        by_title = {row["title"]: row for row in rows}
        self.assertIn("庆余年第二季_02", by_title)
        self.assertIn("庆余年第二季_03", by_title)
        self.assertIn("繁花_01", by_title)
        self.assertEqual(
            [link["url"] for link in by_title["庆余年第二季_02"]["links"]],
            [
                "https://cdn.example/live/one.m3u8?vkey=AAA",
                "https://cdn2.example/live/two.m3u8?vkey=BBB",
                "https://cdn.example/live/fhd.m3u8?vkey=CCC",
            ],
        )
        self.assertEqual(
            [link["url"] for link in by_title["庆余年第二季_03"]["links"]],
            ["https://cdn.example/live/one.m3u8?vkey=AAA"],
        )
        self.assertEqual([link["url"] for link in by_title["繁花_01"]["links"]], ["https://cdn.example/official.m3u8?vkey=RAW"])
        self.assertTrue(all(row["status"] == "success" for row in rows))

    def test_history_returns_links_only_for_owner(self):
        user, _ = appusers.register("records_owner", "password123")
        other, _ = appusers.register("records_other", "password123")
        token = appusers.issue_session(user["id"])["token"]
        other_token = appusers.issue_session(other["id"])["token"]
        url = "https://cdn.example/private.m3u8?vkey=OWNER"
        db.execute(
            "INSERT INTO parse_records(user_id,username,source,vid,title,links_json,status,created_at) VALUES(?,?,?,?,?,?,?,?)",
            (user["id"], "records_owner", "/api/v1/parse/link", "v1", "私有剧集", parse_records.encode_links([{"defn": "hd", "label": "高清", "url": url}]), "success", db.now()),
        )
        mine = self.client.get("/api/v1/parse/history", headers={"Authorization": "Bearer " + token})
        self.assertEqual(mine.status_code, 200, mine.text)
        self.assertEqual(mine.json()["items"][0]["title"], "私有剧集")
        self.assertEqual(mine.json()["items"][0]["links"][0]["url"], url)
        self.assertEqual(mine.json()["retention_days"], 30)
        self.assertEqual(self.client.get("/api/v1/parse/history", headers={"Authorization": "Bearer " + other_token}).json()["items"], [])
        self.assertEqual(self.client.get("/api/v1/parse/history").status_code, 401)


class Retention(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)
        login = cls.client.post("/admin/api/login", json={"username": "admin", "password": "admin888"}).json()
        cls.admin = {"Authorization": "Bearer " + login["token"]}

    def setUp(self):
        db.execute("DELETE FROM parse_records")
        db.execute("DELETE FROM service_settings WHERE key='parse_record_retention_days'")

    def insert(self, title: str, created_at: int, links: str = "[]") -> int:
        return db.execute(
            "INSERT INTO parse_records(username,source,vid,title,links_json,status,created_at) VALUES(?,?,?,?,?,?,?)",
            ("retention_user", "/api/v1/parse/link", title, title, links, "success", created_at),
        )

    def test_default_is_thirty_days_and_purge_uses_creation_time(self):
        self.assertEqual(settings_service.get("parse_record_retention_days"), 30)
        self.assertEqual(settings_service.env_default("parse_record_retention_days"), 30)
        now = int(time.time())
        old = self.insert("31 天前", now - 31 * DAY)
        boundary = self.insert("正好 30 天", now - 30 * DAY)
        recent = self.insert("29 天前", now - 29 * DAY)
        fresh = self.insert("刚刚", now)
        removed = parse_records.purge_expired(now=now)
        self.assertEqual(removed, 2)
        remaining = {row["id"] for row in db.rows("SELECT id FROM parse_records")}
        self.assertEqual(remaining, {recent, fresh})
        self.assertNotIn(old, remaining)
        self.assertNotIn(boundary, remaining)

    def test_admin_list_hides_and_purges_expired_records(self):
        now = int(time.time())
        self.insert("旧记录", now - 31 * DAY)
        self.insert("新记录", now - 1 * DAY)
        data = self.client.get("/admin/api/parse-records", headers=self.admin).json()
        self.assertEqual([item["title"] for item in data["items"]], ["新记录"])
        self.assertEqual(data["total"], 1)
        self.assertEqual(db.row("SELECT COUNT(*) c FROM parse_records")["c"], 1)

    def test_new_parse_write_also_purges_old_records(self):
        now = int(time.time())
        self.insert("过期旧记录", now - 31 * DAY)
        with patch.object(parse_router, "finish_parse", new=AsyncMock(return_value=parse_payload("新解析剧集", "https://cdn.example/new.m3u8?vkey=N"))):
            res = self.client.post("/api/v1/parse/link", headers=self.admin, json={"vid": "v0034grsdx1"})
        self.assertEqual(res.status_code, 200, res.text)
        rows = db.rows("SELECT title FROM parse_records ORDER BY id")
        self.assertEqual([row["title"] for row in rows], ["新解析剧集"])

    def test_retention_is_configurable_and_applied_immediately(self):
        now = int(time.time())
        old = self.insert("8 天前", now - 8 * DAY - 5)
        recent = self.insert("6 天前", now - 6 * DAY)
        res = self.client.patch("/admin/api/system-settings", headers=self.admin, json={"values": {"parse_record_retention_days": 7}})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(settings_service.get("parse_record_retention_days"), 7)
        self.assertEqual({row["id"] for row in db.rows("SELECT id FROM parse_records")}, {recent})
        self.assertNotIn(old, [row["id"] for row in db.rows("SELECT id FROM parse_records")])
        for invalid in (0, -1, 3651, "abc"):
            bad = self.client.patch("/admin/api/system-settings", headers=self.admin, json={"values": {"parse_record_retention_days": invalid}})
            self.assertEqual(bad.status_code, 400, (invalid, bad.text))
        self.assertEqual(settings_service.get("parse_record_retention_days"), 7)
        reset = self.client.post("/admin/api/system-settings/reset", headers=self.admin, json={"keys": ["parse_record_retention_days"]})
        self.assertEqual(reset.status_code, 200, reset.text)
        self.assertEqual(settings_service.get("parse_record_retention_days"), 30)

    def test_old_database_gains_links_column_without_losing_records(self):
        with tempfile.TemporaryDirectory(prefix="tvk-records-legacy-") as directory:
            path = os.path.join(directory, "legacy.db")
            with closing(sqlite3.connect(path)) as conn, conn:
                conn.execute(
                    "CREATE TABLE parse_records (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, username TEXT, device_id TEXT,"
                    " api_key_id INTEGER, source TEXT, vid TEXT, cid TEXT, title TEXT, cache_hit INTEGER NOT NULL DEFAULT 0,"
                    " status TEXT NOT NULL, error TEXT, charged INTEGER NOT NULL DEFAULT 0, cost_ms INTEGER, created_at INTEGER NOT NULL)"
                )
                conn.execute(
                    "INSERT INTO parse_records(username,source,vid,title,status,created_at) VALUES('legacy','/parse','v-old','旧库剧集','success',?)",
                    (int(time.time()),),
                )
            with patch.object(db, "DB_PATH", path):
                db.init_db(seed=False)
                columns = {row["name"] for row in db.rows("PRAGMA table_info(parse_records)")}
                self.assertIn("links_json", columns)
                row = db.row("SELECT * FROM parse_records WHERE title='旧库剧集'")
                self.assertEqual(row["links_json"], "[]")
                self.assertEqual(parse_records.with_links(row)["links"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
