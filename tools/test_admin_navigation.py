"""Browser regression for the shared admin shell and parse-record navigation.

Run: python tools/test_admin_navigation.py
Requires Playwright and either Microsoft Edge or Playwright Chromium.
The service runs against a temporary SQLite database (no demo data).
"""
from __future__ import annotations

import os
import re
import json
import hashlib
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

import httpx
from playwright.sync_api import expect, sync_playwright


class AdminNavigation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="tvk-admin-navigation-")
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.database = Path(cls.tmp.name) / "test.db"
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        cls.base = f"http://127.0.0.1:{port}"
        env = dict(os.environ, TVK_DB=str(cls.database), 
                   TVK_KEEPALIVE="0", TVK_QIMEI_LOCAL="1",
                   TVK_ADMIN_USER="admin", TVK_ADMIN_PASS="admin888")
        env.pop("TVK_REDIS_URL", None)
        cls.log = open(Path(cls.tmp.name) / "server.log", "w", encoding="utf-8")
        cls.addClassCleanup(cls.log.close)
        cls.server = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "server.main:app", "--host", "127.0.0.1",
             "--port", str(port), "--log-level", "warning"],
            cwd=Path(__file__).resolve().parents[1] / "replica", env=env,
            stdout=cls.log, stderr=subprocess.STDOUT,
        )
        def stop_server():
            if os.name == 'nt':
                # The Windows venv launcher may spawn another Python process.
                subprocess.run(['taskkill', '/PID', str(cls.server.pid), '/T', '/F'],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            else:
                cls.server.terminate()
            cls.server.wait(timeout=10)
        cls.addClassCleanup(stop_server)
        cls.api = httpx.Client(base_url=cls.base, timeout=10)
        cls.addClassCleanup(cls.api.close)
        for _ in range(100):
            try:
                if cls.api.get("/api/health").status_code == 200:
                    break
            except httpx.TransportError:
                pass
            if cls.server.poll() is not None:
                raise RuntimeError("Test server failed to start")
            time.sleep(0.1)
        else:
            raise RuntimeError("Test server startup timed out")
        login = cls.api.post("/admin/api/login", json={"username": "admin", "password": "admin888"}).json()
        cls.admin_token = login["token"]
        cls.headers = {"Authorization": "Bearer " + cls.admin_token}
        created = cls.api.post("/admin/api/app-users", headers=cls.headers,
                               json={"username": "nav_user", "password": "password123", "parse_limit": 300}).json()
        cls.user_id = created["user"]["id"]
        now = int(time.time())
        with closing(sqlite3.connect(cls.database)) as db, db:
            db.executemany(
                "INSERT INTO parse_records(user_id,username,device_id,vid,title,cache_hit,status,error,charged,cost_ms,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                [(cls.user_id, "nav_user", "living-room", f"video{i:06d}",
                  "节目 " + str(i) + (" <script>alert(1)</script>" if i == 44 else ""),
                  i % 2, "failed" if i % 3 == 0 else "pending" if i % 3 == 1 else "success",
                  "上游失败 <img src=x onerror=alert(1)>" if i % 3 == 0 else "", 1, i * 10, now + i)
                 for i in range(45)],
            )
        cls.playwright = sync_playwright().start()
        cls.addClassCleanup(cls.playwright.stop)
        edge = Path(os.environ.get("PROGRAMFILES(X86)", "C:/Program Files (x86)")) / "Microsoft/Edge/Application/msedge.exe"
        cls.browser = cls.playwright.chromium.launch(
            headless=True, **({"executable_path": str(edge)} if edge.exists() else {})
        )
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.context = self.browser.new_context(viewport={"width": 1440, "height": 900})
        self.addCleanup(self.context.close)
        self.context.add_init_script(
            "localStorage.setItem('tvk_admin_token', " + repr(self.admin_token) + ");"
            "localStorage.setItem('tvk_admin_user', 'admin');"
        )
        self.page = self.context.new_page()
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))

    def assert_shell(self, route, title):
        expect(self.page.locator("#sidebar")).to_be_visible()
        expect(self.page.locator("#crumb-current")).to_have_text(title)
        expect(self.page.locator("#nav .active")).to_have_attribute("data-route", route)
        expect(self.page.locator("#nav .active")).to_have_attribute("aria-current", "page")

    def test_records_filters_pagination_refresh_and_history(self):
        self.page.goto(self.base + "/#/parse-records")
        self.assert_shell("parse-records", "解析记录")
        rows = self.page.locator(".records-table tbody tr")
        expect(rows).to_have_count(20)
        expect(rows.first).to_contain_text("节目 44 <script>alert(1)</script>")
        expect(self.page.locator(".records-table script, .records-table img")).to_have_count(0)
        self.page.get_by_role("button", name="下一页", exact=True).click()
        expect(self.page.locator(".pager-info")).to_contain_text("2/3")
        self.page.locator(".pager-size select").select_option("50")
        expect(rows).to_have_count(45)
        self.page.locator("#records-status").select_option("failed")
        expect(rows).to_have_count(15)
        self.page.locator("#records-cached").select_option("1")
        expect(rows).to_have_count(7)
        self.page.locator("#records-keyword").fill("missing_program")
        self.page.get_by_role("button", name="查询记录").click()
        expect(self.page.locator("#records-host")).to_contain_text("没有解析记录")
        self.page.locator("#records-reset").click()
        expect(rows).to_have_count(45)
        self.page.locator("#records-refresh").click()
        expect(rows).to_have_count(45)
        self.page.locator('[data-route="setup"]').click()
        self.assert_shell("setup", "初始化与配额")
        self.page.go_back()
        self.assert_shell("parse-records", "解析记录")
        expect(rows).to_have_count(45)
        self.page.reload()
        self.assert_shell("parse-records", "解析记录")
        expect(rows).to_have_count(20)
        self.assertEqual(self.errors, [])

    def test_records_show_episode_title_and_parsed_links(self):
        title = "庆余年第二季 · 第12集"
        url_one = "https://cdn.example/show/ep12.m3u8?vkey=ABC123&br=2000"
        url_two = "https://cdn2.example/show/ep12-1080.m3u8?vkey=XYZ789"
        links = [{"defn": "shd", "label": "准高清 720P", "url": url_one},
                 {"defn": "fhd", "label": "高清 1080P", "url": url_two}]
        with closing(sqlite3.connect(self.database)) as db, db:
            cur = db.execute(
                "INSERT INTO parse_records(user_id,username,device_id,vid,title,links_json,cache_hit,status,error,charged,cost_ms,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (self.user_id, "nav_user", "living-room", "episode12", title, json.dumps(links, ensure_ascii=False),
                 0, "success", "", 1, 321, int(time.time()) + 2000),
            )
            inserted = cur.lastrowid
        self.addCleanup(self._delete_record, inserted)
        self.page.goto(self.base + "/#/parse-records")
        self.assert_shell("parse-records", "解析记录")
        rows = self.page.locator(".records-table tbody tr")
        expect(self.page.locator("#records-retention")).to_contain_text("30 天")
        expect(self.page.locator(".records-table thead")).to_contain_text("剧集名称")
        expect(self.page.locator(".records-table thead")).to_contain_text("解析出的地址链接")
        row = rows.first
        expect(row).to_contain_text(title)
        expect(row).to_contain_text(url_one)
        expect(row).to_contain_text(url_two)
        anchors = row.locator("a.record-url")
        expect(anchors).to_have_count(2)
        expect(anchors.nth(0)).to_have_attribute("href", url_one)
        expect(anchors.nth(1)).to_have_attribute("href", url_two)
        expect(anchors.nth(0)).to_have_attribute("target", "_blank")
        expect(anchors.nth(0)).to_have_attribute("rel", "noopener noreferrer")
        expect(row.locator(".record-link-tag")).to_have_text(["shd", "fhd"])
        expect(row.locator("button[data-copy-url]")).to_have_count(2)
        expect(row.locator("button[data-copy-url]").nth(0)).to_have_attribute("data-copy-url", url_one)
        # 搜索剧集名称或解析链接都能找到这条记录。
        self.page.locator("#records-keyword").fill("第12集")
        self.page.get_by_role("button", name="查询记录").click()
        expect(rows).to_have_count(1)
        expect(rows.first).to_contain_text(url_one)
        self.page.locator("#records-keyword").fill("XYZ789")
        self.page.get_by_role("button", name="查询记录").click()
        expect(rows).to_have_count(1)
        expect(rows.first).to_contain_text(title)
        self.assertEqual(self.errors, [])

    def _delete_record(self, record_id):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("DELETE FROM parse_records WHERE id=?", (record_id,))

    def test_setup_legacy_link_and_quota_save(self):
        response = self.api.get("/setup")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["location"], "/#/setup")
        self.page.goto(self.base + "/setup")
        self.assert_shell("setup", "初始化与配额")
        expect(self.page.locator("#setup-storage-save")).to_be_enabled()
        expect(self.page.locator("#setup-quota-save")).to_be_enabled()
        self.page.locator('#setup-user').select_option(str(self.user_id))
        self.page.locator("#setup-limit").fill("321")
        self.page.locator("#setup-reset").select_option("weekly")
        self.page.locator("#setup-quota-save").click()
        expect(self.page.locator("#setup-quota-status")).to_contain_text("321")
        expect(self.page.locator("#setup-quota-save")).to_be_enabled()
        user = self.api.get("/admin/api/app-users?keyword=nav_user", headers=self.headers).json()["items"][0]
        self.assertEqual((user["parse_limit"], user["quota_reset"]), (321, "weekly"))
        self.page.locator("#setup-storage-save").click()
        expect(self.page.locator(".toast-msg").last).to_contain_text("缓存配置已保存")
        self.page.locator("#setup-reset-now").click()
        self.page.locator("[data-yes]").click()
        expect(self.page.locator(".toast-msg").last).to_contain_text("本期用量已重置")
        self.page.goto(self.base + "/static/setup.html")
        self.assert_shell("setup", "初始化与配额")
        self.assertEqual(self.errors, [])

    def test_all_menu_pages_keep_shell_at_multiple_sizes(self):
        self.page.goto(self.base + "/#/dashboard")
        menus = self.page.locator("#nav .nav-item").evaluate_all(
            "items => items.map(a => ({route: a.dataset.route, title: a.textContent}))"
        )
        for viewport in ({"width": 1440, "height": 900}, {"width": 1000, "height": 600}, {"width": 390, "height": 700}):
            self.page.set_viewport_size(viewport)
            for menu in menus:
                self.page.locator('[data-route="' + menu["route"] + '"]').click()
                self.assert_shell(menu["route"], menu["title"])
                self.assertEqual(self.page.url.split("/#/", 1)[0], self.base)
            dimensions = self.page.locator("#nav").evaluate(
                "e => ({height: e.clientHeight, full: e.scrollHeight, bottom: e.getBoundingClientRect().bottom, "
                "foot: document.querySelector('.sidebar-foot').getBoundingClientRect().top})"
            )
            self.assertLessEqual(dimensions["bottom"], dimensions["foot"])
            self.assertGreater(dimensions["height"], 0)
            if viewport["height"] == 600:
                self.assertGreater(dimensions["full"], dimensions["height"])
        self.assertEqual(self.errors, [])

    def test_binding_retains_admin_session_and_public_page_works(self):
        match = self.api.post("/api/v1/parse/link", json={"vid": "r4102i95xzo", "device_id": "nav-device"}).json()["match"]
        self.page.goto(self.base + "/#/bind")
        self.page.locator('[data-bind="username"]').fill("nav_user")
        self.page.locator('[data-bind="password"]').fill("password123")
        self.page.locator('[data-bind="login-submit"]').click()
        expect(self.page.locator('[data-bind="account"]')).to_be_visible()
        self.page.locator('[data-bind="code"]').fill(match["code"])
        self.page.locator('[data-bind="device-name"]').fill("导航测试电视")
        self.page.locator('[data-bind="submit"]').click()
        expect(self.page.locator('[data-bind="notice"]')).to_contain_text("设备绑定成功")
        expect(self.page.locator('[data-bind="devices"]')).to_contain_text("导航测试电视")
        self.assert_shell("bind", "用户设备绑定")
        self.page.locator('[data-route="parse-records"]').click()
        self.page.locator('[data-route="bind"]').click()
        expect(self.page.locator('[data-bind="account"]')).to_be_visible()
        self.page.locator('[data-bind="logout"]').click()
        expect(self.page.locator('[data-bind="login"]')).to_be_visible()
        self.assert_shell("bind", "用户设备绑定")
        self.assertEqual(self.page.evaluate("localStorage.getItem('tvk_admin_token')"), self.admin_token)
        self.page.goto(self.base + "/bind")
        expect(self.page.get_by_role("heading", name="绑定客户端设备")).to_be_visible()
        expect(self.page.locator('[data-bind="login"]')).to_be_visible()
        self.assertEqual(self.errors, [])

    def test_member_entitlement_edit_and_points_adjustment(self):
        made = self.api.post('/admin/api/app-users', headers=self.headers,
                            json={'username':'edit_member','password':'password123'}).json()['user']
        self.page.goto(self.base + '/#/members')
        self.page.locator('#members-keyword').fill('edit_member')
        self.page.locator('#members-search').click()
        expect(self.page.locator('#members-host tbody tr.row-click')).to_have_count(1)
        self.page.get_by_role('button', name='套餐', exact=True).click()
        expect(self.page.locator('.toast-msg').last).to_contain_text('请先在')
        expect(self.page.get_by_role('button', name='套餐', exact=True)).to_be_enabled()
        self.page.get_by_role('button', name='编辑', exact=True).click()
        dialog = self.page.get_by_role('dialog')
        dialog.locator('[name=max_devices]').fill('7')
        dialog.locator('[name=parse_limit]').fill('555')
        dialog.locator('[name=quota_reset]').select_option('monthly')
        dialog.locator('[name=expire_days]').fill('15')
        dialog.get_by_role('button', name='保存', exact=True).click()
        expect(dialog).to_have_count(0)
        expect(self.page.locator('#members-host')).to_contain_text('555')
        user = self.api.get('/admin/api/app-users?keyword=edit_member', headers=self.headers).json()['items'][0]
        self.assertEqual((user['max_devices'],user['parse_limit'],user['quota_reset']), (7,555,'monthly'))
        self.assertAlmostEqual(user['expire_at'], int(time.time())+15*86400, delta=5)
        self.page.get_by_role('button', name='积分', exact=True).click()
        dialog = self.page.get_by_role('dialog')
        dialog.locator('[name=amount]').fill('0')
        dialog.locator('[name=remark]').fill('运营充值')
        dialog.get_by_role('button', name='保存', exact=True).click()
        expect(dialog.locator('[role=alert]')).to_contain_text('不能为 0')
        dialog.locator('[name=amount]').fill('200')
        dialog.get_by_role('button', name='保存', exact=True).click()
        expect(dialog).to_have_count(0)
        expect(self.page.locator('#members-host')).to_contain_text('200 积分')
        self.assertEqual(self.errors, [])

    def test_membership_plan_codes_and_user_purchase(self):
        made = self.api.post('/admin/api/app-users', headers=self.headers,
            json={'username':'shop_member','password':'password123','expire_at':int(time.time())-60}).json()['user']
        self.page.goto(self.base + '/#/membership')
        self.assert_shell('membership', '积分与套餐')
        expect(self.page.locator('#membership-ledger table')).to_be_visible()
        self.page.locator('#plan-create').click()
        dialog = self.page.get_by_role('dialog')
        dialog.locator('[name=name]').fill('浏览器测试月卡')
        dialog.locator('[name=description]').fill('包含 5 台设备和每周 800 次解析')
        dialog.locator('[name=price_points]').fill('100')
        dialog.locator('[name=max_devices]').fill('5')
        dialog.locator('[name=parse_limit]').fill('800')
        dialog.locator('[name=quota_reset]').select_option('weekly')
        dialog.get_by_role('button', name='保存', exact=True).click()
        expect(dialog).to_have_count(0)
        expect(self.page.locator('#membership-plans')).to_contain_text('浏览器测试月卡')
        self.page.locator('#code-create').click()
        dialog = self.page.get_by_role('dialog')
        dialog.locator('[name=points]').fill('300')
        dialog.locator('[name=count]').fill('2')
        dialog.get_by_role('button', name='保存', exact=True).click()
        expect(dialog).to_have_count(0)
        expect(self.page.locator('#code-output')).to_be_visible()
        codes = self.page.locator('#code-values').input_value().splitlines()
        self.assertEqual(len(codes), 2)
        expect(self.page.locator('#membership-codes tbody tr')).to_have_count(2)
        self.page.locator('#membership-codes [data-code-id]').first.click()
        expect(self.page.locator('#membership-codes')).to_contain_text('已停用')
        self.page.locator('#membership-codes [data-status="1"]').click()
        self.page.goto(self.base + '/bind')
        self.page.locator('[data-bind=username]').fill('shop_member')
        self.page.locator('[data-bind=password]').fill('password123')
        self.page.locator('[data-bind=login-submit]').click()
        expect(self.page.locator('[data-bind=summary]')).to_contain_text('已到期')
        expect(self.page.locator('[data-bind=submit]')).to_be_disabled()
        self.page.locator('[data-bind=redeem-code]').fill(codes[0])
        self.page.locator('[data-bind=redeem-submit]').click()
        expect(self.page.locator('[data-bind=summary]')).to_contain_text('积分余额：300')
        self.page.locator('[data-bind=purchase-submit]').click()
        expect(self.page.locator('[data-bind=notice]')).to_contain_text('套餐购买 / 续期成功')
        expect(self.page.locator('[data-bind=summary]')).to_contain_text('积分余额：200')
        expect(self.page.locator('[data-bind=summary]')).to_contain_text('浏览器测试月卡')
        expect(self.page.locator('[data-bind=summary]')).not_to_contain_text('已到期')
        expect(self.page.locator('[data-bind=submit]')).to_be_enabled()
        expect(self.page.locator('[data-bind=subscriptions]')).to_contain_text('积分购买')
        self.page.set_viewport_size({'width':390,'height':800})
        self.assertLessEqual(self.page.evaluate('document.documentElement.scrollWidth'), 390)
        screenshots = Path(__file__).resolve().parents[1] / 'temp' / '_shots'
        screenshots.mkdir(parents=True, exist_ok=True)
        self.page.screenshot(path=str(screenshots / 'membership-user-mobile.png'), full_page=True)
        self.page.set_viewport_size({'width':1440,'height':1000})
        self.page.goto(self.base + '/#/membership')
        expect(self.page.locator('#membership-ledger')).to_contain_text('购买套餐')
        self.page.locator('#membership-user').fill(str(made['id']))
        self.page.locator('#membership-filter button').click()
        expect(self.page.locator('#membership-subscriptions')).to_contain_text('shop_member')
        self.page.screenshot(path=str(screenshots / 'membership-admin.png'), full_page=True)
        self.assertEqual(self.errors, [])

    def test_membership_quota_redemption_and_batch_import_restore(self):
        created = self.api.post('/admin/api/app-users', headers=self.headers, json={
            'username': 'quota_ui_user', 'password': 'password123', 'max_devices': 1,
            'parse_limit': 1, 'quota_reset': 'daily', 'expire_days': 0}).json()
        self.assertIn('user', created, created)
        uid = created['user']['id']
        plan = self.api.post('/admin/api/subscription-plans', headers=self.headers, json={
            'name': '恢复快照测试套餐', 'price_points': 10, 'duration_days': 15, 'max_devices': 4,
            'parse_limit': 444, 'quota_reset': 'monthly'}).json()['plan']
        screenshots = Path(__file__).resolve().parents[1] / 'temp' / '_shots'
        screenshots.mkdir(parents=True, exist_ok=True)
        self.page.goto(self.base + '/#/membership')
        self.assert_shell('membership', '积分与套餐')
        expect(self.page.locator('#code-import')).to_be_visible()

        # Generate a new additive device / parse quota code through the admin dialog.
        self.page.locator('#code-create').click()
        dialog = self.page.get_by_role('dialog')
        dialog.locator('[name=kind]').select_option('quota')
        expect(dialog.locator('[name=add_devices]')).to_be_visible()
        expect(dialog.locator('[name=add_parse_limit]')).to_be_visible()
        expect(dialog.locator('[name=parse_period]')).to_be_visible()
        expect(dialog.locator('[name=points]')).to_be_hidden()
        expect(dialog.locator('[name=plan_id]')).to_be_hidden()
        dialog.locator('[name=add_devices]').fill('1')
        dialog.locator('[name=add_parse_limit]').fill('5')
        dialog.locator('[name=parse_period]').select_option('weekly')
        dialog.locator('[name=count]').fill('2')
        dialog.locator('[name=max_uses]').fill('1')
        dialog.locator('[name=expire_days]').fill('0')
        with self.page.expect_request(lambda r: r.url.endswith('/admin/api/redemption-codes') and r.method == 'POST') as submitted:
            dialog.locator('button[type=submit]').click()
        body = submitted.value.post_data_json
        self.assertEqual((body['kind'], body['add_devices'], body['add_parse_limit'], body['parse_period'], body['count']),
                         ('quota', '1', '5', 'weekly', '2'))
        self.assertNotIn('points', body)
        self.assertNotIn('plan_id', body)
        expect(dialog).to_have_count(0)
        expect(self.page.locator('#code-output')).to_be_visible()
        codes = self.page.locator('#code-values').input_value().splitlines()
        self.assertEqual(len(codes), 2)
        expect(self.page.locator('#membership-codes tbody tr').first).to_contain_text('设备 / 解析增量 · 设备 +1 台 · 解析 +5 次/周')

        # Simulate loss of the newly issued code rows, then restore them through batch import.
        hashes = [hashlib.sha256(code.replace('-', '').encode()).hexdigest() for code in codes]
        with closing(sqlite3.connect(self.database)) as conn, conn:
            conn.executemany('DELETE FROM redemption_codes WHERE code_hash=?', [(value,) for value in hashes])
        self.page.locator('#membership-refresh').click()
        expect(self.page.locator('#membership-codes')).not_to_contain_text('设备 / 解析增量')

        self.page.locator('#code-import').click()
        dialog = self.page.get_by_role('dialog')
        expect(dialog.locator('h3')).to_have_text('批量导入兑换码')
        expect(dialog.locator('[name=kind]')).to_have_value('points')
        expect(dialog.locator('[name=points]')).to_be_visible()
        expect(dialog.locator('[name=add_devices]')).to_be_hidden()
        dialog.locator('[name=kind]').select_option('plan')
        expect(dialog.locator('[name=plan_id]')).to_be_visible()
        expect(dialog.locator('[name=plan_id]')).to_be_enabled()
        expect(dialog.locator('[name=points]')).to_be_hidden()
        dialog.locator('[name=kind]').select_option('registration')
        expect(dialog.locator('[name=plan_id]')).to_be_hidden()
        expect(dialog.locator('[name=add_devices]')).to_be_hidden()
        expect(dialog.locator('[name=points]')).to_be_hidden()
        dialog.locator('[name=kind]').select_option('quota')
        expect(dialog.locator('[name=add_devices]')).to_be_enabled()
        expect(dialog.locator('[name=add_parse_limit]')).to_be_enabled()
        dialog.locator('[name=add_devices]').fill('1')
        dialog.locator('[name=add_parse_limit]').fill('5')
        dialog.locator('[name=parse_period]').select_option('weekly')
        dialog.locator('[name=max_uses]').fill('1')
        dialog.locator('[name=expire_days]').fill('0')
        payload = '\n'.join([codes[0], codes[1].lower().replace('-', ''), codes[0].replace('-', ' ').lower()])
        dialog.locator('[name=codes]').fill(payload)
        self.page.screenshot(path=str(screenshots / 'membership-code-import-dialog.png'), full_page=True)
        with self.page.expect_request(lambda r: '/admin/api/redemption-codes/import' in r.url and r.method == 'POST') as submitted:
            dialog.locator('button[type=submit]').click()
        body = submitted.value.post_data_json
        self.assertEqual((body['kind'], body['add_devices'], body['add_parse_limit'], body['parse_period'], body['codes']),
                         ('quota', '1', '5', 'weekly', payload))
        self.assertNotIn('count', body)
        expect(dialog).to_have_count(0)
        notice = self.page.locator('#code-import-result')
        expect(notice).to_be_visible()
        expect(notice).to_contain_text('新增 2 个')
        expect(notice).to_contain_text('本次重复跳过 1 个')
        expect(notice).to_contain_text('恢复批次')
        expect(self.page.locator('#membership-codes tbody tr').first).to_contain_text('设备 / 解析增量 · 设备 +1 台 · 解析 +5 次/周')
        with closing(sqlite3.connect(self.database)) as conn:
            restored = conn.execute('SELECT kind,add_devices,add_parse_limit,parse_period,max_uses,used_count FROM redemption_codes WHERE code_hash IN (?,?)',
                                    hashes).fetchall()
        self.assertEqual(len(restored), 2)
        self.assertTrue(all(tuple(row) == ('quota', 1, 5, 'weekly', 1, 0) for row in restored))

        # The same dialog restores points, plan and registration codes with their type-specific payloads.
        restored_inputs = [
            ('points', '0123456789ABCDEF01234567', {'points': '137'}, '137 积分'),
            ('plan', 'FEDCBA9876543210FEDCBA98', {'plan_id': str(plan['id'])}, '恢复快照测试套餐 · 15 天'),
            ('registration', '89ABCDEF0123456789ABCDEF', {'max_uses': '3'}, '注册码'),
        ]
        for kind, raw, extra, shown in restored_inputs:
            self.page.locator('#code-import').click()
            dialog = self.page.get_by_role('dialog')
            dialog.locator('[name=kind]').select_option(kind)
            for name, value in {**extra, 'codes': raw.lower()}.items():
                if name == 'plan_id':
                    dialog.locator('[name=plan_id]').select_option(value)
                else:
                    dialog.locator('[name=' + name + ']').fill(value)
            with self.page.expect_request(lambda r: '/admin/api/redemption-codes/import' in r.url and r.method == 'POST') as submitted:
                dialog.locator('button[type=submit]').click()
            self.assertEqual(submitted.value.post_data_json['kind'], kind)
            expect(dialog).to_have_count(0)
            expect(notice).to_contain_text('新增 1 个')
            expect(self.page.locator('#membership-codes tbody tr').first).to_contain_text(shown)
        expect(self.page.locator('#membership-codes tbody tr').first).to_contain_text('0 / 3')
        self.page.screenshot(path=str(screenshots / 'membership-redemption-codes-admin.png'), full_page=True)

        # A user redeems the restored quota code and immediately sees both quotas increase.
        self.page.goto(self.base + '/bind')
        self.page.locator('[data-bind=username]').fill('quota_ui_user')
        self.page.locator('[data-bind=password]').fill('password123')
        self.page.locator('[data-bind=login-submit]').click()
        summary = self.page.locator('[data-bind=summary]')
        expect(summary).to_contain_text('设备授权：0 / 1 台')
        expect(summary).to_contain_text('解析总额度：1 次')
        expect(summary).to_contain_text('日解析：1 次（基础 1 + 兑换增量 0')
        self.page.locator('[data-bind=redeem-code]').fill(codes[0].lower())
        self.page.locator('[data-bind=redeem-submit]').click()
        expect(self.page.locator('[data-bind=notice]')).to_contain_text('兑换成功，账号设备数和解析次数已增加')
        expect(summary).to_contain_text('设备授权：0 / 2 台')
        expect(summary).to_contain_text('解析总额度：6 次')
        expect(summary).to_contain_text('日解析：1 次（基础 1 + 兑换增量 0')
        expect(summary).to_contain_text('周解析：5 次（基础 0 + 兑换增量 5')
        expect(self.page.locator('[data-bind=quota]')).to_contain_text('设备授权 0 / 2 台')
        token = self.page.evaluate("sessionStorage.getItem('tvk_user_token')")
        me = self.api.get('/api/v1/app/me', headers={'Authorization': 'Bearer ' + token}).json()['user']
        self.assertEqual((me['id'], me['max_devices'], me['parse_limit'], me['parse_used']), (uid, 2, 6, 0))
        self.assertEqual((me['parse_quota']['remaining'], me['quota']['max_devices']), (6, 2))
        buckets = {bucket['period']: bucket for bucket in me['parse_quota']['buckets']}
        self.assertEqual((buckets['daily']['limit'], buckets['weekly']['limit'], buckets['weekly']['bonus_limit']),
                         (1, 5, 5))
        with closing(sqlite3.connect(self.database)) as conn:
            uses = conn.execute('SELECT used_count FROM redemption_codes WHERE code_hash=?', (hashes[0],)).fetchone()[0]
        self.assertEqual(uses, 1)
        self.page.set_viewport_size({'width': 390, 'height': 800})
        self.assertLessEqual(self.page.evaluate('document.documentElement.scrollWidth'), 390)
        self.page.screenshot(path=str(screenshots / 'quota-redemption-user-mobile.png'), full_page=True)
        self.assertEqual(self.errors, [])

    def test_quota_redemption_caps_settings_and_user_prompts(self):
        cap_keys = ['app_user_max_devices_limit', 'app_user_max_parse_limit']
        self.addCleanup(lambda: self.api.post('/admin/api/system-settings/reset', headers=self.headers,
                                              json={'keys': cap_keys}))
        created = self.api.post('/admin/api/app-users', headers=self.headers, json={
            'username': 'quota_cap_ui_user', 'password': 'password123', 'max_devices': 2,
            'parse_limit': 10, 'quota_reset': 'daily', 'expire_days': 0}).json()
        self.assertIn('user', created, created)
        screenshots = Path(__file__).resolve().parents[1] / 'temp' / '_shots'
        screenshots.mkdir(parents=True, exist_ok=True)

        # The new caps live in the admin system settings page with validation bounds.
        self.page.goto(self.base + '/#/settings')
        tabs = self.page.get_by_role('tablist', name='系统设置分类')
        cap_tab = tabs.get_by_role('tab', name='配额上限', exact=True)
        expect(cap_tab).to_be_visible()
        cap_tab.click()
        expect(cap_tab).to_have_attribute('aria-selected', 'true')
        devices = self.page.locator('#set-app_user_max_devices_limit')
        parses = self.page.locator('#set-app_user_max_parse_limit')
        expect(devices).to_be_visible()
        expect(parses).to_be_visible()
        expect(devices).to_have_value('10000')
        expect(parses).to_have_value('1000000')
        expect(devices).to_have_attribute('type', 'number')
        expect(devices).to_have_attribute('min', '1')
        expect(devices).to_have_attribute('max', '10000')
        expect(parses).to_have_attribute('min', '1')
        expect(parses).to_have_attribute('max', '1000000')
        devices.fill('3')
        parses.fill('15')
        with self.page.expect_response(lambda r: r.url.endswith('/admin/api/system-settings') and r.request.method == 'PATCH') as saved:
            self.page.locator('#set-save').click()
        self.assertEqual(saved.value.status, 200, saved.value.text())
        expect(self.page.locator('#set-save')).to_be_enabled()
        expect(devices).to_have_value('3')
        expect(parses).to_have_value('15')
        self.page.screenshot(path=str(screenshots / 'quota-caps-settings-admin.png'), full_page=True)
        snapshot = self.api.get('/admin/api/system-settings', headers=self.headers).json()
        values = {item['key']: item for group in snapshot['groups'] for item in group['items']}
        self.assertEqual((values['app_user_max_devices_limit']['value'], values['app_user_max_devices_limit']['source']), (3, 'override'))
        self.assertEqual((values['app_user_max_parse_limit']['value'], values['app_user_max_parse_limit']['source']), (15, 'override'))

        first = self.api.post('/admin/api/redemption-codes', headers=self.headers, json={
            'kind': 'quota', 'add_devices': 2, 'add_parse_limit': 10, 'count': 1, 'max_uses': 1, 'expire_days': 0}).json()
        self.assertEqual(first['code'], 0, first)
        over_code = first['batch']['codes'][0]
        blocked = self.api.post('/admin/api/redemption-codes', headers=self.headers, json={
            'kind': 'quota', 'add_devices': 1, 'add_parse_limit': 0, 'count': 1, 'max_uses': 1, 'expire_days': 0}).json()
        self.assertEqual(blocked['code'], 0, blocked)
        blocked_code = blocked['batch']['codes'][0]

        # Redemption below the caps but exceeding them is clamped and the user sees exactly why.
        self.page.goto(self.base + '/bind')
        self.page.locator('[data-bind=username]').fill('quota_cap_ui_user')
        self.page.locator('[data-bind=password]').fill('password123')
        self.page.locator('[data-bind=login-submit]').click()
        summary = self.page.locator('[data-bind=summary]')
        expect(summary).to_contain_text('设备授权：0 / 2 台')
        expect(summary).to_contain_text('解析总额度：10 次')
        expect(summary).to_contain_text('日解析：10 次（基础 10 + 兑换增量 0')
        self.page.locator('[data-bind=redeem-code]').fill(over_code)
        self.page.locator('[data-bind=redeem-submit]').click()
        notice = self.page.locator('[data-bind=notice]')
        expect(notice).to_contain_text('兑换成功')
        expect(notice).to_contain_text('设备数最高只能提升到上限 3 台，本次实际增加 1 台')
        expect(notice).to_contain_text('解析次数最高只能提升到上限 15 次，本次实际增加 5 次')
        expect(summary).to_contain_text('设备授权：0 / 3 台')
        expect(summary).to_contain_text('解析总额度：15 次')
        expect(summary).to_contain_text('日解析：15 次（基础 10 + 兑换增量 5')
        expect(self.page.locator('[data-bind=quota]')).to_contain_text('设备授权 0 / 3 台')
        token = self.page.evaluate("sessionStorage.getItem('tvk_user_token')")
        me = self.api.get('/api/v1/app/me', headers={'Authorization': 'Bearer ' + token}).json()['user']
        self.assertEqual((me['max_devices'], me['parse_limit'], me['parse_used']), (3, 15, 0))
        self.page.set_viewport_size({'width': 390, 'height': 800})
        self.assertLessEqual(self.page.evaluate('document.documentElement.scrollWidth'), 390)
        self.page.screenshot(path=str(screenshots / 'quota-caps-clamped-warning-user.png'), full_page=True)

        # Once the device cap is reached, another device code is rejected without being consumed.
        self.page.locator('[data-bind=redeem-code]').fill(blocked_code)
        self.page.locator('[data-bind=redeem-submit]').click()
        expect(notice).to_contain_text('账号设备数已达上限（3 台），不支持继续兑换此兑换码')
        expect(summary).to_contain_text('设备授权：0 / 3 台')
        expect(summary).to_contain_text('解析总额度：15 次')
        me = self.api.get('/api/v1/app/me', headers={'Authorization': 'Bearer ' + token}).json()['user']
        self.assertEqual((me['max_devices'], me['parse_limit']), (3, 15))
        hashes = [hashlib.sha256(code.replace('-', '').encode()).hexdigest() for code in (over_code, blocked_code)]
        with closing(sqlite3.connect(self.database)) as conn:
            counts = [conn.execute('SELECT used_count FROM redemption_codes WHERE code_hash=?', (digest,)).fetchone()[0]
                      for digest in hashes]
        self.assertEqual(counts, [1, 0])
        self.page.screenshot(path=str(screenshots / 'quota-caps-reached-user.png'), full_page=True)
        self.assertEqual(self.errors, [])


    def test_client_update_configuration_and_detection(self):
        self.addCleanup(lambda: self.api.delete('/admin/api/client-updates/android', headers=self.headers))
        self.page.goto(self.base + '/#/client-updates')
        self.assert_shell('client-updates', '客户端更新')
        self.page.locator('#updates-create').click()
        dialog = self.page.get_by_role('dialog')
        dialog.locator('[name=client_type]').fill('android')
        dialog.locator('[name=latest_version]').fill('0.3.2')
        dialog.locator('[name=latest_version_code]').fill('18')
        dialog.locator('[name=update_url]').fill('https://example.test/client-0.3.2.apk')
        dialog.locator('[name=release_notes]').fill('新增注册限制与更新检测')
        dialog.locator('button[type=submit]').click()
        expect(dialog).to_have_count(0)
        expect(self.page.locator('#updates-host')).to_contain_text('0.3.2')
        expect(self.page.locator('#updates-host')).to_contain_text('已开启')
        result = self.api.get('/api/v1/app/update/check', params={'client_type':'android','version':'0.3.1','version_code':17}).json()
        self.assertTrue(result['update_available'])
        self.assertEqual(result['update_url'], 'https://example.test/client-0.3.2.apk')
        self.page.locator('[data-update-edit=android]').click()
        dialog = self.page.get_by_role('dialog')
        expect(dialog.locator('[name=client_type]')).to_be_disabled()
        dialog.locator('[name=latest_version]').fill('0.3.3+19')
        dialog.locator('[name=latest_version_code]').fill('19')
        dialog.locator('button[type=submit]').click()
        expect(dialog).to_have_count(0)
        expect(self.page.locator('#updates-host')).to_contain_text('0.3.3+19')
        self.page.locator('[data-update-toggle=android]').click()
        expect(self.page.locator('#updates-host')).to_contain_text('已关闭')
        result = self.api.get('/api/v1/app/update/check', params={'client_type':'android','version':'0.3.1'}).json()
        self.assertFalse(result['update_available'])
        self.page.set_viewport_size({'width':390,'height':844})
        self.assertLessEqual(self.page.evaluate('document.documentElement.scrollWidth'), 390)
        screenshots = Path(__file__).resolve().parents[1] / 'temp' / '_shots'
        screenshots.mkdir(parents=True, exist_ok=True)
        self.page.screenshot(path=str(screenshots / 'client-updates-mobile.png'), full_page=True)
        self.page.set_viewport_size({'width':1440,'height':900})
        self.page.locator('[data-update-delete=android]').click()
        self.page.locator('[data-yes]').click()
        expect(self.page.locator('#updates-host')).to_contain_text('暂无配置')
        self.assertEqual(self.errors, [])

    def test_registration_settings_and_type_specific_code_dialog(self):
        keys = ['app_oauth_enabled', 'app_oauth_client_id', 'app_oauth_client_secret', 'app_oauth_redirect_uri']
        self.addCleanup(lambda: self.api.post('/admin/api/system-settings/reset', headers=self.headers, json={'keys':keys}))
        plan = self.api.post('/admin/api/subscription-plans', headers=self.headers, json={
            'name':'类型切换测试套餐', 'price_points':10, 'duration_days':7, 'max_devices':3,
            'parse_limit':100, 'quota_reset':'daily'}).json()['plan']
        self.page.goto(self.base + '/#/membership')
        expect(self.page.locator('#membership-plans')).to_contain_text('类型切换测试套餐')
        self.page.locator('#code-create').click()
        dialog = self.page.get_by_role('dialog')
        expect(dialog.locator('[name=points]')).to_be_visible()
        expect(dialog.locator('[name=plan_id]')).to_be_hidden()
        expect(dialog.locator('[name=plan_id]')).to_be_disabled()
        dialog.locator('[name=kind]').select_option('plan')
        expect(dialog.locator('[name=points]')).to_be_hidden()
        expect(dialog.locator('[name=points]')).to_be_disabled()
        expect(dialog.locator('[name=plan_id]')).to_be_visible()
        dialog.locator('[name=plan_id]').select_option(str(plan['id']))
        dialog.locator('[name=kind]').select_option('registration')
        expect(dialog.locator('[name=points]')).to_be_hidden()
        expect(dialog.locator('[name=plan_id]')).to_be_hidden()
        dialog.locator('[name=max_uses]').fill('3')
        with self.page.expect_request(lambda r: '/admin/api/redemption-codes' in r.url and r.method == 'POST') as submitted:
            dialog.locator('button[type=submit]').click()
        self.assertEqual(submitted.value.post_data_json['kind'], 'registration')
        self.assertNotIn('points', submitted.value.post_data_json)
        self.assertNotIn('plan_id', submitted.value.post_data_json)
        expect(self.page.locator('#membership-codes')).to_contain_text('注册码')
        expect(self.page.locator('#membership-codes')).to_contain_text('0 / 3')
        self.page.goto(self.base + '/#/settings')
        expect(self.page.locator('#set-app_register_enabled')).to_have_value('1')
        self.page.get_by_role('tab', name='第三方授权', exact=True).click()
        self.page.locator('#set-app_oauth_enabled').select_option('1')
        expect(self.page.locator('#set-app_oauth_client_secret')).to_have_attribute('type', 'password')
        self.page.locator('#set-app_oauth_client_id').fill('browser-test-client')
        self.page.locator('#set-app_oauth_client_secret').fill('browser-secret-value')
        self.page.locator('#set-app_oauth_redirect_uri').fill('https://example.test/api/v1/app/oauth/yaohuo/callback')
        self.page.locator('#set-save').click()
        expect(self.page.locator('#set-app_oauth_client_secret')).to_have_value('********')
        self.page.locator('#set-save').click()
        expect(self.page.locator('#set-save')).to_be_enabled()
        with closing(sqlite3.connect(self.database)) as conn, conn:
            secret = conn.execute("SELECT value FROM service_settings WHERE key='app_oauth_client_secret'").fetchone()[0]
        self.assertEqual(secret, 'browser-secret-value')
        self.assertEqual(self.errors, [])

    def test_settings_tabs_save_independently_and_keep_unsaved_drafts(self):
        keys = ['app_register_ip_limit', 'app_default_parse_limit', 'app_default_max_devices',
                'app_oauth_enabled', 'app_oauth_client_id', 'app_oauth_client_secret', 'app_oauth_redirect_uri']
        self.addCleanup(lambda: self.api.post('/admin/api/system-settings/reset', headers=self.headers, json={'keys':keys}))
        self.page.goto(self.base + '/#/settings')
        tabs = self.page.get_by_role('tablist', name='系统设置分类')
        expect(tabs.get_by_role('tab')).to_have_count(10)
        expect(self.page.get_by_role('tabpanel')).to_have_count(1)
        expect(tabs.get_by_role('tab', name='应用版本', exact=True)).to_have_attribute('aria-selected', 'true')
        tabs.get_by_role('tab', name='注册限制', exact=True).click()
        expect(tabs.get_by_role('tab', name='注册限制', exact=True)).to_have_attribute('aria-selected', 'true')
        self.page.locator('#set-app_register_ip_limit').fill('3')
        tabs.get_by_role('tab', name='用户默认配额', exact=True).click()
        self.page.locator('#set-app_default_parse_limit').fill('42')
        with self.page.expect_request(lambda r: '/admin/api/system-settings' in r.url and r.method == 'PATCH') as submitted:
            self.page.locator('#set-save').click()
        self.assertEqual(set(submitted.value.post_data_json['values']), {
            'app_default_max_devices', 'app_default_parse_limit', 'app_default_quota_reset', 'app_default_expire_days'})
        expect(self.page.locator('#set-save')).to_be_enabled()
        expect(tabs.get_by_role('tab', name='用户默认配额', exact=True)).to_have_attribute('aria-selected', 'true')
        with closing(sqlite3.connect(self.database)) as conn:
            self.assertIsNone(conn.execute("SELECT value FROM service_settings WHERE key='app_register_ip_limit'").fetchone())
            self.assertEqual(conn.execute("SELECT value FROM service_settings WHERE key='app_default_parse_limit'").fetchone()[0], '42')
        tabs.get_by_role('tab', name='注册限制', exact=True).click()
        expect(self.page.locator('#set-app_register_ip_limit')).to_have_value('3')
        tabs.get_by_role('tab', name='第三方授权', exact=True).click()
        expect(self.page.locator('[data-oauth-options]')).to_be_hidden()
        expect(self.page.locator('#set-app_oauth_client_id')).to_be_disabled()
        with self.page.expect_request(lambda r: '/admin/api/system-settings' in r.url and r.method == 'PATCH') as submitted:
            self.page.locator('#set-save').click()
        self.assertEqual(submitted.value.post_data_json['values'], {'app_oauth_enabled':'0'})
        expect(self.page.locator('#set-save')).to_be_enabled()
        self.page.locator('#set-app_oauth_enabled').select_option('1')
        expect(self.page.locator('[data-oauth-options]')).to_be_visible()
        self.page.locator('#set-save').click()
        expect(self.page.locator('#set-app_oauth_client_id')).to_be_focused()
        self.page.locator('#set-app_oauth_client_id').fill('12345')
        self.page.locator('#set-app_oauth_client_secret').fill('67890')
        self.page.locator('#set-app_oauth_redirect_uri').fill('https://example.test/api/v1/app/oauth/yaohuo/callback')
        with self.page.expect_request(lambda r: '/admin/api/system-settings' in r.url and r.method == 'PATCH') as submitted:
            self.page.locator('#set-save').click()
        values = submitted.value.post_data_json['values']
        self.assertEqual(values['app_oauth_client_id'], '12345')
        self.assertEqual(values['app_oauth_client_secret'], '67890')
        expect(self.page.locator('#set-app_oauth_client_secret')).to_have_value('********')
        screenshots = Path(__file__).resolve().parents[1] / 'temp' / '_shots'
        screenshots.mkdir(parents=True, exist_ok=True)
        def screenshot(name):
            self.page.locator('#toasts .toast-close').evaluate_all('buttons => buttons.forEach(button => button.click())')
            expect(self.page.locator('#toasts .toast')).to_have_count(0)
            self.page.evaluate('window.scrollTo(0, 0)')
            self.page.screenshot(path=str(screenshots / name), full_page=True)
        screenshot('settings-tabs-desktop.png')
        self.page.set_viewport_size({'width':390,'height':844})
        self.assertLessEqual(self.page.evaluate('document.documentElement.scrollWidth'), 390)
        screenshot('settings-oauth-mobile.png')
        self.page.locator('#set-app_oauth_enabled').select_option('0')
        self.page.locator('#set-save').click()
        expect(self.page.locator('#set-save')).to_be_enabled()
        with closing(sqlite3.connect(self.database)) as conn:
            self.assertEqual(conn.execute("SELECT value FROM service_settings WHERE key='app_oauth_client_secret'").fetchone()[0], '67890')
        tabs.get_by_role('tab', name='用户默认配额', exact=True).click()
        self.page.locator('#set-app_default_max_devices').fill('6')
        tabs.get_by_role('tab', name='注册限制', exact=True).click()
        self.page.locator('[role=tabpanel]:not([hidden]) [data-group-reset]').click()
        self.page.locator('[data-yes]').click()
        expect(self.page.locator('#set-app_register_ip_limit')).to_have_value('0')
        tabs.get_by_role('tab', name='用户默认配额', exact=True).click()
        expect(self.page.locator('#set-app_default_max_devices')).to_have_value('6')
        selected = tabs.locator('[aria-selected=true]')
        selected.press('End')
        expect(tabs.get_by_role('tab', name='网关服务', exact=True)).to_have_attribute('aria-selected', 'true')
        tabs.locator('[aria-selected=true]').press('Home')
        expect(tabs.get_by_role('tab', name='应用版本', exact=True)).to_have_attribute('aria-selected', 'true')
        expect(self.page.get_by_role('tabpanel')).to_have_count(1)
        self.assertLessEqual(self.page.evaluate('document.documentElement.scrollWidth'), 390)
        screenshot('settings-tabs-mobile.png')
        self.assertEqual(self.errors, [])

    def test_upstream_proxy_visible_draft_test_and_save(self):
        self.addCleanup(lambda: self.api.post('/admin/api/system-settings/reset', headers=self.headers,
                                             json={'keys':['upstream_proxy']}))
        saved = 'http://saved-user:saved-pass@proxy.example:8080'
        self.api.patch('/admin/api/system-settings', headers=self.headers, json={'values':{'upstream_proxy':saved}})
        self.page.goto(self.base + '/#/settings')
        self.page.get_by_role('tab', name='上游代理', exact=True).click()
        proxy = self.page.locator('#set-upstream_proxy')
        button = self.page.locator('#set-proxy-test')
        result = self.page.locator('#set-proxy-result')
        expect(proxy).to_have_attribute('type', 'text')
        expect(proxy).to_have_attribute('autocomplete', 'off')
        expect(proxy).to_have_value(saved)
        draft = 'socks://bmFtZTpwYXNz@proxy.example:1080'
        proxy.fill(draft)
        submitted = []
        def success(route):
            submitted.append(route.request.post_data_json)
            route.fulfill(json={'code':0,'ok':True,'msg':'代理测试成功：上游返回 HTTP 200','latency_ms':42})
        self.page.route('**/admin/api/system-settings/test-proxy', success)
        button.click()
        expect(result).to_contain_text('代理测试成功')
        expect(result).to_contain_text('42 ms')
        expect(button).to_be_enabled()
        self.assertEqual(submitted, [{'upstream_proxy_type':'ordinary', 'upstream_proxy':draft}])
        with closing(sqlite3.connect(self.database)) as conn:
            self.assertEqual(conn.execute("SELECT value FROM service_settings WHERE key='upstream_proxy'").fetchone()[0], saved)
        self.page.unroute('**/admin/api/system-settings/test-proxy', success)
        self.page.route('**/admin/api/system-settings/test-proxy', lambda route: route.fulfill(
            status=502, json={'code':502,'ok':False,'msg':'代理测试失败：连接超时','latency_ms':10000}))
        button.click()
        expect(result).to_contain_text('连接超时')
        expect(result).to_contain_text('10000 ms')
        expect(button).to_be_enabled()
        proxy.fill('')
        expect(result).to_have_text('')
        button.click()
        expect(result).to_contain_text('请先填写代理地址')
        proxy.fill(draft)
        self.page.locator('#set-save').click()
        expect(self.page.locator('#set-upstream_proxy')).to_have_value('socks5://name:pass@proxy.example:1080')
        self.page.reload()
        self.page.get_by_role('tab', name='上游代理', exact=True).click()
        expect(self.page.locator('#set-upstream_proxy')).to_have_value('socks5://name:pass@proxy.example:1080')
        screenshots = Path(__file__).resolve().parents[1] / 'temp' / '_shots'
        screenshots.mkdir(parents=True, exist_ok=True)
        self.page.screenshot(path=str(screenshots / 'upstream-proxy-desktop.png'), full_page=True)
        self.page.set_viewport_size({'width':390,'height':844})
        self.assertLessEqual(self.page.evaluate('document.documentElement.scrollWidth'), 390)
        self.page.screenshot(path=str(screenshots / 'upstream-proxy-mobile.png'), full_page=True)
        self.assertEqual(self.errors, [])

    def test_admin_management_forms_and_dynamic_dialogs_disable_autofill(self):
        for route, prefix in [('users','a'), ('members','m')]:
            self.page.goto(self.base + '/#/' + route)
            form = self.page.locator('#' + prefix + '-create-form')
            expect(form).to_have_attribute('autocomplete', 'off')
            expect(form.locator('#' + prefix + '-username')).to_have_attribute('autocomplete', 'off')
            expect(form.locator('#' + prefix + '-username')).to_have_attribute('data-form-type', 'other')
            password_input = form.locator('#' + prefix + '-password')
            expect(password_input).to_have_attribute('type', 'text')
            expect(password_input).to_have_attribute('autocomplete', 'new-password')
            expect(password_input).to_have_attribute('data-secret-field', 'true')
            expect(password_input).to_have_class(re.compile(r'\bsecret-masked\b'))
            self.assertEqual(password_input.evaluate("el => getComputedStyle(el).webkitTextSecurity"), 'disc')
            expect(form.locator('input[type=password]')).to_have_count(0)
            expect(form.locator('#' + prefix + '-username')).to_have_value('')
            expect(password_input).to_have_value('')
            self.assertTrue(form.locator('input').evaluate_all(
                "fields => fields.every(field => ['off','new-password'].includes(field.autocomplete) && field.dataset.lpignore === 'true' && field.dataset.formType === 'other')"))
            username = 'autofill_admin' if route == 'users' else 'autofill_member'
            form.locator('#' + prefix + '-username').fill(username)
            form.locator('#' + prefix + '-password').fill('password123')
            if route == 'users':
                form.locator('#a-password').press('Enter')
            else:
                form.locator('#m-create').click()
            host = '#users-host' if route == 'users' else '#members-host'
            expect(self.page.locator(host)).to_contain_text(username)
            endpoint = '/admin/api/admin-users' if route == 'users' else '/admin/api/app-users'
            created = self.api.get(endpoint, headers=self.headers, params={'keyword':username}).json()['items'][0]
            self.addCleanup(lambda path=endpoint + '/' + str(created['id']): self.api.delete(path, headers=self.headers))
            expect(form.locator('#' + prefix + '-username')).to_have_value('')
            expect(form.locator('#' + prefix + '-password')).to_have_value('')
            self.page.locator('#' + ('users' if route == 'users' else 'members') + '-host [data-act=password]').first.click()
            dialog = self.page.get_by_role('dialog')
            expect(dialog.locator('input')).to_have_attribute('type', 'text')
            expect(dialog.locator('input')).to_have_attribute('autocomplete', 'new-password')
            expect(dialog.locator('input')).to_have_attribute('data-1p-ignore', 'true')
            expect(dialog.locator('input')).to_have_class(re.compile(r'\bsecret-masked\b'))
            self.assertEqual(dialog.locator('input').evaluate("el => getComputedStyle(el).webkitTextSecurity"), 'disc')
            dialog.get_by_role('button', name='取消', exact=True).click()
        self.page.locator('#members-host [data-act=quota]').first.click()
        dialog = self.page.get_by_role('dialog')
        expect(dialog).to_have_attribute('autocomplete', 'off')
        self.assertTrue(dialog.locator('input,select').evaluate_all(
            "fields => fields.every(field => field.autocomplete === 'off')"))
        dialog.get_by_role('button', name='取消', exact=True).click()
        self.page.goto(self.base + '/#/setup')
        expect(self.page.locator('#setup-storage')).to_have_attribute('autocomplete', 'off')
        expect(self.page.locator('#setup-redis-url')).to_have_attribute('autocomplete', 'new-password')
        self.page.goto(self.base + '/#/parse-records')
        expect(self.page.locator('#records-keyword')).to_have_attribute('autocomplete', 'off')
        self.page.reload()
        expect(self.page.locator('#records-keyword')).to_have_attribute('autocomplete', 'off')
        self.assertEqual(self.errors, [])

    def test_user_registration_reuses_device_and_respects_registration_switch(self):
        keys = ['app_register_enabled', 'app_register_device_limit', 'app_register_code_required']
        self.addCleanup(lambda: self.api.post('/admin/api/system-settings/reset', headers=self.headers, json={'keys':keys}))
        self.api.patch('/admin/api/system-settings', headers=self.headers, json={'values':{
            'app_register_enabled':1, 'app_register_device_limit':1, 'app_register_code_required':1}})
        code = self.api.post('/admin/api/redemption-codes', headers=self.headers,
            json={'kind':'registration','max_uses':2}).json()['batch']['codes'][0]
        self.page.goto(self.base + '/bind')
        expect(self.page.locator('[data-bind=registration]')).to_be_visible()
        self.page.locator('[data-bind=registration] summary').click()
        expect(self.page.locator('[data-bind=register-code]')).to_have_attribute('required', '')
        self.page.locator('[data-bind=register-username]').fill('browser_signup')
        self.page.locator('[data-bind=register-password]').fill('password123')
        self.page.locator('[data-bind=register-code]').fill(code)
        self.page.locator('[data-bind=register-submit]').click()
        expect(self.page.locator('[data-bind=name]')).to_have_text('browser_signup')
        expect(self.page.locator('[data-bind=auth]')).to_be_hidden()
        self.page.locator('[data-bind=logout]').click()
        expect(self.page.locator('[data-bind=auth]')).to_be_visible()
        self.page.reload()
        self.page.locator('[data-bind=registration] summary').click()
        self.page.locator('[data-bind=register-username]').fill('browser_second')
        self.page.locator('[data-bind=register-password]').fill('password123')
        self.page.locator('[data-bind=register-code]').fill(code)
        self.page.locator('[data-bind=register-submit]').click()
        expect(self.page.locator('[data-bind=notice]')).to_contain_text('此设备注册账号数已达上限')
        self.page.set_viewport_size({'width':390,'height':844})
        self.assertLessEqual(self.page.evaluate('document.documentElement.scrollWidth'), 390)
        screenshots = Path(__file__).resolve().parents[1] / 'temp' / '_shots'
        screenshots.mkdir(parents=True, exist_ok=True)
        self.page.screenshot(path=str(screenshots / 'registration-mobile.png'), full_page=True)
        self.api.patch('/admin/api/system-settings', headers=self.headers, json={'values':{'app_register_enabled':0}})
        self.page.reload()
        expect(self.page.locator('[data-bind=registration]')).to_be_hidden()
        expect(self.page.locator('[data-bind=login]')).to_be_visible()
        self.assertEqual(self.errors, [])

    def test_gateway_vip_expiry_display_edit_and_clear(self):
        now = int(time.time())
        beijing = timezone(timedelta(hours=8))
        year = datetime.now(beijing).year
        future = datetime(year + 1, 3, 12, 23, 45, 6, tzinfo=beijing)
        past = datetime(year - 1, 4, 21, 0, 5, tzinfo=beijing)
        items = [('普通账号', 0, None), ('视频会员', 1, int(future.timestamp())),
                 ('曾经的会员', 2, int(past.timestamp())), ('长期会员', 1, 1)]
        with closing(sqlite3.connect(self.database)) as connection, connection:
            for nick, level, expiry in items:
                account_id = connection.execute(
                    "INSERT INTO accounts(source,login_type,nick,vip_type,vip_expire_at,expire_at,refresh_expire_at,created_at) "
                    "VALUES('browser-test',1,?,?,?,?,?,?)", (nick, level, expiry, now + 3600, now + 86400, now),
                ).lastrowid
                self.addCleanup(self.api.delete, '/admin/api/accounts/' + str(account_id), headers=self.headers)
        self.page.goto(self.base + '/#/gateway')
        rows = self.page.locator('#gw-pool tbody tr')
        regular = rows.filter(has_text='普通账号')
        expired = rows.filter(has_text='曾经的会员')
        edit = regular.locator('.gw-vip-expiry')
        expect(edit).to_have_text('到期未知 · 补录')
        expect(rows.filter(has_text='视频会员').locator('.gw-vip-expiry')).to_have_text(str(future)[:19])
        expect(expired).to_contain_text('SVIP')
        expect(expired).to_contain_text('已到期')
        expect(expired.locator('.gw-vip-expiry.expired')).to_have_text(str(past)[:19])
        expect(rows.filter(has_text='长期会员').locator('.gw-vip-expiry')).to_have_text('长期有效')
        screenshots = Path(__file__).resolve().parents[1] / 'temp' / '_shots'
        screenshots.mkdir(parents=True, exist_ok=True)
        self.page.locator('#gw-pool').screenshot(path=str(screenshots / 'gateway-vip-expiry.png'))

        url = '/admin/api/accounts/' + edit.get_attribute('data-id')
        self.assertEqual(self.api.patch(url, headers=self.headers, json={'vip_expire_at': 'bad'}).status_code, 400)
        dialog = self.page.get_by_role('dialog')
        field = dialog.locator('input[type=datetime-local]')
        permanent = dialog.get_by_role('checkbox', name='长期有效')
        save = dialog.get_by_role('button', name='保存')
        edit.click()
        field.fill(f'{year + 1}-03-12T00:15')
        save.click()
        expect(edit).to_have_text(f'{year + 1}-03-12 00:15:00')
        with closing(sqlite3.connect(self.database)) as connection:
            row = connection.execute('SELECT vip_expire_at,vip_type,expire_at,refresh_expire_at FROM accounts WHERE id=?',
                                     (edit.get_attribute('data-id'),)).fetchone()
        self.assertEqual(row, (int(datetime(year + 1, 3, 12, 0, 15, tzinfo=beijing).timestamp()), 0, now + 3600, now + 86400))
        edit.click()
        expect(field).to_have_value(f'{year + 1}-03-12T00:15')
        permanent.check()
        expect(field).to_be_disabled()
        save.click()
        expect(edit).to_have_text('长期有效')
        self.page.set_viewport_size({'width': 390, 'height': 844})
        edit.click()
        expect(permanent).to_be_checked()
        permanent.uncheck()
        expect(field).to_have_value('')
        save.click()
        expect(edit).to_have_text('到期未知 · 补录')
        self.page.reload()
        expect(edit).to_have_text('到期未知 · 补录')
        self.assertLessEqual(self.page.evaluate('document.documentElement.scrollWidth'), 390)
        self.assertEqual(self.errors, [])

    def test_gateway_hourly_success_colors_counts_and_responsive_layout(self):
        now = int(time.time())
        hour = now // 3600 * 3600
        with closing(sqlite3.connect(self.database)) as connection, connection:
            account_id = connection.execute(
                "INSERT INTO accounts(source,login_type,nick,status,expire_at,refresh_expire_at,created_at) "
                "VALUES('browser-test',1,'小时成功率测试',1,?,?,?)", (now + 3600, now + 86400, now),
            ).lastrowid
            connection.executemany(
                "INSERT INTO account_playback_hours(account_id,hour_start,success_count,fail_count,excluded_count) "
                "VALUES(?,?,?,?,?)",
                [(account_id, hour - (5 - i) * 3600, success, failed, excluded)
                 for i, (success, failed, excluded) in enumerate(
                     [(0, 0, 3), (1, 9, 0), (1, 1, 0), (9, 1, 0), (91, 9, 2), (2251, 249, 0)])],
            )
        self.addCleanup(lambda: self.api.delete('/admin/api/accounts/' + str(account_id), headers=self.headers))
        data = self.api.get('/admin/api/accounts', headers=self.headers).json()
        account = next(a for a in data['items'] if a['id'] == account_id)
        self.assertEqual(len(account['playback']['hours']), 24)
        self.assertEqual(account['playback']['excluded_count'], 5)
        self.assertNotIn('access_token', account)
        self.page.goto(self.base + '/#/gateway')
        self.assert_shell('gateway', '网关与账号池')
        row = self.page.locator('#gw-pool tbody tr').filter(has_text='小时成功率测试')
        bars = row.locator('.gw-hourly .gw-hour')
        expect(bars).to_have_count(24)
        expect(row.locator('.gw-hour.muted')).to_have_count(19)
        expect(row.locator('.gw-hour.ok')).to_have_count(2)
        expect(row.locator('.gw-hour.warn')).to_have_count(2)
        expect(row.locator('.gw-hour.bad')).to_have_count(1)
        expect(bars.nth(18)).to_have_attribute('title', re.compile('无有效样本.*已排除 3'))
        expect(bars.last).to_have_attribute('title', re.compile('当前小时.*成功率 90.*成功 2251'))
        bars.nth(22).focus()
        expect(bars.nth(22)).to_be_focused()
        self.assertEqual(bars.nth(22).evaluate('element => getComputedStyle(element).backgroundColor'), 'rgb(34, 197, 94)')
        expect(self.page.locator('.gw-rate-legend')).to_contain_text('每条 1 小时')
        screenshots = Path(__file__).resolve().parents[1] / 'temp' / '_shots'
        screenshots.mkdir(parents=True, exist_ok=True)
        self.page.screenshot(path=str(screenshots / 'gateway-hourly-desktop.png'), full_page=True)
        self.page.set_viewport_size({'width':390,'height':844})
        self.assertLessEqual(self.page.evaluate('document.documentElement.scrollWidth'), 390)
        expect(bars).to_have_count(24)
        row.locator('.gw-hourly').scroll_into_view_if_needed()
        expect(bars.first).to_be_in_viewport()
        expect(bars.last).to_be_in_viewport()
        self.page.screenshot(path=str(screenshots / 'gateway-hourly-mobile.png'), full_page=True)
        self.assertEqual(self.errors, [])

    def test_oauth_callback_fragment_exchanges_ticket_and_restores_session(self):
        login = self.api.post('/api/v1/app/login', json={'username':'nav_user','password':'password123'}).json()
        def exchange(route):
            self.assertEqual(route.request.post_data_json, {'ticket':'browser-one-time-ticket'})
            route.fulfill(json=login)
        self.page.route('**/api/v1/app/oauth/yaohuo/exchange', exchange)
        self.page.goto(self.base + '/bind#oauth_ticket=browser-one-time-ticket')
        expect(self.page.locator('[data-bind=name]')).to_have_text('nav_user')
        expect(self.page.locator('[data-bind=auth]')).to_be_hidden()
        self.assertEqual(self.page.evaluate('location.hash'), '')
        self.assertEqual(self.page.evaluate("sessionStorage.getItem('tvk_user_token')"), login['token'])
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
