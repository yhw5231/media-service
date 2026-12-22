"""每小时帐号成功率回归：独立临时库、固定时间、模拟上游，不访问外网。"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

# 其他回归模块会在导入时初始化数据库；先设置临时路径，避免组合运行触及本机数据。
_TMP = tempfile.TemporaryDirectory(prefix="tvk-hourly-suite-")
os.environ["TVK_DB"] = str(Path(_TMP.name) / "suite.db")
os.environ["TVK_KEEPALIVE"] = "0"
os.environ["TVK_QIMEI_LOCAL"] = "1"
os.environ.pop("TVK_REDIS_URL", None)

from server import accounts, db, gateway, pipeline, playback_stats


class TemporaryDatabase:
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="tvk-hourly-")
        self.addCleanup(self.tmp.cleanup)
        self.database = Path(self.tmp.name) / "test.db"
        self.enterContext(patch.object(db, "DB_PATH", self.database))
        self.hour = 1796000000 // 3600 * 3600
        self.clock = self.enterContext(patch.object(db, "now", return_value=self.hour + 123))
        db.init_db(seed=False)
        self.account = self.new_account()

    def new_account(self, **overrides):
        values = {"source": "test", "login_type": 1, "nick": "测试帐号",
                  "status": 1, "health": 100, "is_vip": 1, "vip_type": 1,
                  "guid": "a" * 32, "created_at": self.hour,
                  "expire_at": self.hour + 3600, "refresh_expire_at": self.hour + 30 * 86400}
        values.update(overrides)
        account_id = db.execute(
            f"INSERT INTO accounts({','.join(values)}) VALUES({','.join('?' for _ in values)})",
            tuple(values.values()),
        )
        return accounts.get(account_id)

    def metrics(self, account=None):
        account_id = (account or self.account)["id"]
        return playback_stats.read([account_id])[account_id]

    def set_stats(self, account, success, failed, *, used_at=None):
        """写入当前小时的成功/帐号失败样本，用于验证选号门槛与顺序。"""
        db.execute("DELETE FROM account_playback_hours WHERE account_id=?", (account["id"],))
        if success or failed:
            db.execute(
                "INSERT INTO account_playback_hours(account_id,hour_start,success_count,fail_count)"
                " VALUES(?,?,?,?)", (account["id"], self.hour, success, failed),
            )
        if used_at is not None:
            db.execute("UPDATE accounts SET last_used_at=? WHERE id=?", (used_at, account["id"]))


class HourlySuccess(TemporaryDatabase, unittest.TestCase):
    def test_empty_hours_are_unknown_and_time_window_is_ordered(self):
        p = self.metrics()
        self.assertEqual(len(p["hours"]), 24)
        self.assertEqual([h["hour_start"] for h in p["hours"]],
                         list(range(self.hour - 23 * 3600, self.hour + 1, 3600)))
        self.assertIsNone(p["success_rate"])
        self.assertTrue(all(h["tone"] == "muted" for h in p["hours"]))
        self.assertIsNone(accounts.public(self.account)["health"])

    def test_excluded_failures_do_not_change_denominator_or_disable_account(self):
        accounts.mark_success(self.account["id"])
        for _ in range(15):
            accounts.mark_fail(self.account["id"], "IP 限制，无法播放")
        p = self.metrics()
        self.assertEqual((p["success_count"], p["fail_count"], p["excluded_count"]), (1, 0, 15))
        self.assertEqual(p["success_rate"], 100)
        fresh = accounts.get(self.account["id"])
        self.assertEqual((fresh["health"], fresh["fail_count"], fresh["status"]), (100, 0, 1))
        self.assertIn("IP 限制", fresh["last_error"])

    def test_only_excluded_samples_have_no_success_rate(self):
        accounts.mark_fail(self.account["id"], "上游返回未知错误")
        p = self.metrics()
        self.assertIsNone(p["success_rate"])
        self.assertEqual(p["hours"][-1]["tone"], "muted")
        self.assertEqual(p["excluded_count"], 1)

    def test_account_failures_are_counted_without_score_based_disabling(self):
        for _ in range(15):
            accounts.mark_fail(self.account["id"], "登录态已失效")
        self.assertEqual(self.metrics()["success_rate"], 0)
        self.assertEqual(self.metrics()["hours"][-1]["tone"], "bad")
        self.assertEqual(accounts.get(self.account["id"])["status"], 1)

    def test_hour_boundaries_and_weighted_total_survive_reopening(self):
        self.clock.return_value = self.hour - 1
        accounts.mark_fail(self.account["id"], "登录态已失效")
        self.clock.return_value = self.hour
        for _ in range(3):
            accounts.mark_success(self.account["id"])
        db.init_db(seed=False)
        p = self.metrics()
        self.assertEqual(p["hours"][-2]["success_rate"], 0)
        self.assertEqual(p["hours"][-1]["success_rate"], 100)
        self.assertEqual(p["success_rate"], 75, "按样本数加权，不能平均每小时百分比")
        self.clock.return_value = self.hour + 24 * 3600
        self.assertIsNone(self.metrics()["success_rate"], "窗口外的数据不影响今天")

    def test_exact_color_boundaries_use_unrounded_rate(self):
        cases = [(91, 9, "ok"), (9, 1, "warn"), (1, 1, "warn"),
                 (49, 51, "bad"), (0, 1, "bad"), (2251, 249, "ok")]
        for index, (success, failed, tone) in enumerate(cases):
            hour = self.hour - index * 3600
            db.execute("INSERT INTO account_playback_hours(account_id,hour_start,success_count,fail_count)"
                       " VALUES(?,?,?,?)", (self.account["id"], hour, success, failed))
            actual = next(h for h in self.metrics()["hours"] if h["hour_start"] == hour)
            self.assertEqual(actual["tone"], tone, (success, failed))

    def test_account_selection_uses_current_window_and_ignores_legacy_score(self):
        better = self.account
        worse = self.new_account(health=100)
        db.execute("UPDATE accounts SET health=0, fail_count=999 WHERE id=?", (better["id"],))
        accounts.mark_success(better["id"])
        accounts.mark_fail(worse["id"], "登录态失效")
        for strategy in ("vip_first", "least_fail"):
            self.assertEqual(accounts.select(strategy=strategy)["id"], better["id"])
        self.clock.return_value = self.hour + 24 * 3600
        self.assertEqual(accounts.select(strategy="least_fail")["id"], better["id"])

    def test_old_automatic_disabling_is_migrated_once(self):
        db.execute("DELETE FROM service_settings WHERE key='account_hourly_health_migrated'")
        automatic = self.new_account(status=0, health=28,
                                     last_error="健康度过低自动停用；最后一次错误：IP 限制")
        manual = self.new_account(status=0, last_error="管理员手动停用")
        invalid = self.new_account(status=-1, last_error="登录态失效")
        db.init_db(seed=False)
        self.assertEqual(accounts.get(automatic["id"])["status"], 1)
        self.assertEqual(accounts.get(manual["id"])["status"], 0)
        self.assertEqual(accounts.get(invalid["id"])["status"], -1)
        accounts.set_status(automatic["id"], 0)
        db.init_db(seed=False)
        self.assertEqual(accounts.get(automatic["id"])["status"], 0)

    def test_concurrent_samples_and_deleted_account_cleanup(self):
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(accounts.mark_success, [self.account["id"]] * 30))
        self.assertEqual(self.metrics()["success_count"], 30)
        accounts.delete(self.account["id"])
        accounts.mark_success(self.account["id"])
        self.assertEqual(db.rows("SELECT * FROM account_playback_hours"), [])

    def test_retention_cleanup_does_not_touch_current_samples(self):
        db.execute("INSERT INTO account_playback_hours(account_id,hour_start,fail_count) VALUES(?,?,1)",
                   (self.account["id"], self.hour - 7 * 24 * 3600))
        accounts.mark_success(self.account["id"])
        self.assertEqual(len(db.rows("SELECT * FROM account_playback_hours")), 1)
        self.assertEqual(self.metrics()["success_rate"], 100)


class AccountSelectionPolicy(TemporaryDatabase, unittest.TestCase):
    def test_level_comes_before_success_rate_for_all_strategies(self):
        svip = self.new_account(vip_type=2, is_vip=1)
        self.set_stats(svip, 50, 50)  # 50%，仍高于门槛
        self.set_stats(self.account, 80, 20)  # VIP 80%
        ordinary = self.new_account(vip_type=0, is_vip=0)
        self.set_stats(ordinary, 100, 0)  # 普通号 100%
        for strategy in accounts.STRATEGIES:
            with self.subTest(strategy=strategy):
                self.assertEqual(accounts.select(strategy=strategy)["id"], svip["id"])

        # 去掉通过门槛的 SVIP 后，VIP 的 80% 仍优先于普通号的 100%。
        self.set_stats(svip, 29, 71)
        for strategy in accounts.STRATEGIES:
            with self.subTest(strategy=strategy, tier="VIP"):
                self.assertEqual(accounts.select(strategy=strategy)["id"], self.account["id"])

    def test_same_level_prefers_higher_success_rate(self):
        better = self.new_account(vip_type=2, is_vip=1)
        self.set_stats(better, 90, 10)
        worse = self.new_account(vip_type=2, is_vip=1)
        self.set_stats(worse, 60, 40)
        for strategy in accounts.STRATEGIES:
            with self.subTest(strategy=strategy):
                self.assertEqual(accounts.select(strategy=strategy)["id"], better["id"])

    def test_unused_account_compares_as_100_without_changing_display(self):
        self.set_stats(self.account, 9, 1, used_at=self.hour + 100)  # 曾用，90%
        unused = self.new_account(vip_type=1, is_vip=1)  # 从未使用，ID 更大
        for strategy in accounts.STRATEGIES:
            with self.subTest(strategy=strategy, case="unused beats used"):
                self.assertEqual(accounts.select(strategy=strategy)["id"], unused["id"])

        public = accounts.public(accounts.get(unused["id"]))
        self.assertIsNone(public["health"])
        self.assertIsNone(public["playback"]["success_rate"])
        self.assertEqual(public["playback"]["tone"], "muted")
        self.assertEqual(public["playback"]["total"], 0)
        listed = next(a for a in accounts.list_accounts() if a["id"] == unused["id"])
        self.assertIsNone(listed["playback"]["success_rate"])

        # 已用号也是 100% 时，从未使用的号仍因 last_used_at 为空、等级相同而排在前面。
        self.set_stats(self.account, 10, 0, used_at=self.hour + 100)
        self.assertEqual(accounts.select()["id"], unused["id"])

    def test_excluded_only_samples_are_still_unknown_and_selectable(self):
        self.set_stats(self.account, 8, 2, used_at=self.hour + 100)  # 80%
        excluded_only = self.new_account(vip_type=1, is_vip=1)
        accounts.mark_fail(excluded_only["id"], "IP 限制，无法播放")
        p = self.metrics(excluded_only)
        self.assertEqual((p["total"], p["excluded_count"], p["success_rate"]), (0, 1, None))
        self.assertEqual(accounts.select()["id"], excluded_only["id"])

    def test_exactly_30_percent_remains_eligible(self):
        self.set_stats(self.account, 3, 7, used_at=self.hour + 100)
        self.assertEqual(self.metrics()["success_rate"], 30)
        for strategy in accounts.STRATEGIES:
            with self.subTest(strategy=strategy):
                self.assertEqual(accounts.select(strategy=strategy)["id"], self.account["id"])

    def test_below_30_percent_is_not_selected_but_remains_enabled_and_shown(self):
        # 实际 29.995%，展示值会四舍五入为 30.0；门槛按未四舍五入的原始比例判断。
        self.set_stats(self.account, 5999, 14001, used_at=self.hour + 100)
        self.assertEqual(self.metrics()["success_rate"], 30.0)
        for strategy in accounts.STRATEGIES:
            with self.subTest(strategy=strategy):
                self.assertIsNone(accounts.select(strategy=strategy))
        public = accounts.public(accounts.get(self.account["id"]))
        self.assertEqual((public["status"], public["state"]), (1, "ready"))
        self.assertEqual(public["health"], 30.0)
        self.assertEqual(public["playback"]["success_rate"], 30.0)
        self.assertEqual(public["playback"]["fail_count"], 14001)
        # 24 小时滚动窗口移出旧样本后恢复为「无有效样本」，按 100% 重新获得选号资格。
        self.clock.return_value = self.hour + 24 * 3600
        self.assertIsNone(self.metrics()["success_rate"])
        self.assertEqual(accounts.select()["id"], self.account["id"])

    def test_low_rate_higher_tier_is_skipped_in_favor_of_eligible_lower_tier(self):
        svip = self.new_account(vip_type=2, is_vip=1)
        self.set_stats(svip, 29, 71, used_at=self.hour + 100)
        self.set_stats(self.account, 7, 3, used_at=self.hour + 100)
        for strategy in accounts.STRATEGIES:
            with self.subTest(strategy=strategy):
                self.assertEqual(accounts.select(strategy=strategy)["id"], self.account["id"])

    def test_strategy_names_only_break_ties_after_level_and_rate(self):
        self.set_stats(self.account, 1, 9)  # 默认帐号低于门槛，不参与本用例比较
        fewer_failures_newer = self.new_account(vip_type=1, is_vip=1)
        self.set_stats(fewer_failures_newer, 9, 1, used_at=self.hour + 200)   # 90%，失败 1 次
        more_failures_older = self.new_account(vip_type=1, is_vip=1)
        self.set_stats(more_failures_older, 81, 9, used_at=self.hour + 100)  # 90%，失败 9 次
        self.assertEqual(accounts.select(strategy="vip_first")["id"], more_failures_older["id"])
        self.assertEqual(accounts.select(strategy="round_robin")["id"], more_failures_older["id"])
        self.assertEqual(accounts.select(strategy="least_fail")["id"], fewer_failures_newer["id"])


class FailureClassification(unittest.TestCase):
    def test_definite_account_errors(self):
        for message in ("登录态已失效，请重新登录", "帐号已封禁", "账号令牌不可用",
                        "session expired", "invalid access_token", "account is suspended"):
            with self.subTest(message=message):
                self.assertTrue(playback_stats.account_failure(message))

    def test_external_and_unknown_errors_are_excluded(self):
        for message in ("IP 限制导致账号异常", "ip限制", "地域版权限制", "网络异常",
                        "ConnectTimeout: timed out", "HTTP 403 Forbidden", "无播放地址",
                        "cKey 校验失败", "服务暂不可用", "清晰度不支持"):
            with self.subTest(message=message):
                self.assertFalse(playback_stats.account_failure(message))
        for em in (80, "80.1", 85, 93):
            self.assertFalse(playback_stats.account_failure("账号异常", em=em))
        self.assertFalse(playback_stats.account_failure("session expired", http_status=503))


SUCCESS_BODY = json.dumps({"s": "o", "em": 0, "vl": {"vi": [{
    "vid": "i0032qxbi2v", "fn": "video.mp4", "fvkey": "key",
    "url": "https://cdn.example/", "defn": "hd", "td": 60,
}]}})


class GatewaySuccess(TemporaryDatabase, unittest.IsolatedAsyncioTestCase):
    def upstream(self, response):
        stack = self.enterContext(ExitStack())
        stack.enter_context(patch.dict("os.environ", {"TVK_UPSTREAM": "phone"}))
        stack.enter_context(patch.object(gateway, "_upstream_params", return_value={}))
        stack.enter_context(patch.object(gateway, "server_ts", AsyncMock(return_value=0)))
        stack.enter_context(patch.object(gateway, "_live_meta", AsyncMock(return_value={"vip_only": True})))
        stack.enter_context(patch.object(accounts, "ensure_token", side_effect=lambda a: (a, "ok")))
        stack.enter_context(patch.object(pipeline, "pick_identity", return_value={"guid": "a" * 32}))
        stack.enter_context(patch.object(gateway.cache, "put"))
        stack.enter_context(patch.object(gateway.cache, "get", return_value=None))
        mock = AsyncMock(side_effect=response) if isinstance(response, (Exception, list)) else AsyncMock(return_value=response)
        return stack.enter_context(patch.object(gateway, "_live_getinfo", mock))

    async def call(self, single):
        if single:
            return await gateway.call_with_account(self.account, "i0032qxbi2v", "hd")
        return await gateway._call_vinfo_once("i0032qxbi2v", "hd", force=True)

    async def test_ip_failures_excluded_in_gateway_and_manual_test_for_all_formats(self):
        for single in (False, True):
            for body in ('{"s":"f","em":80,"exem":1,"code":"80.1"}',
                         'QZOutputJson={"s":"f","em":80,"msg":"账号异常"};',
                         '<root><s>f</s><em>80</em><exem>1</exem><msg>账号异常</msg></root>'):
                with self.subTest(single=single, body=body):
                    live = self.upstream((200, body, 2))
                    result = await self.call(single)
                    self.assertNotEqual(result["code"], 0)
                    self.assertEqual(self.metrics()["fail_count"], 0)
                    self.assertIsNone(self.metrics()["success_rate"])
                    live.assert_awaited_once()
        self.assertEqual(self.metrics()["excluded_count"], 6)
        self.assertEqual(accounts.get(self.account["id"])["status"], 1)

    async def test_network_errors_and_empty_success_are_excluded(self):
        for single in (False, True):
            for response in (httpx.ConnectTimeout("timed out"), (200, '{"s":"o","vl":{"vi":[]}}', 2)):
                with self.subTest(single=single, response=response):
                    self.upstream(response)
                    result = await self.call(single)
                    self.assertNotEqual(result["code"], 0)
        p = self.metrics()
        self.assertEqual((p["success_count"], p["fail_count"], p["excluded_count"]), (0, 0, 4))

    async def test_definite_account_error_and_real_success_count_in_both_paths(self):
        # 预置一个成功样本：新策略下若帐号跌到 30% 以下会被选号排除，无法继续验证后续成功计数。
        # 1 成功 / 1 失败 = 50%，仍在参与解析的范围内；手动测活则始终直接使用指定帐号。
        accounts.mark_success(self.account["id"])
        for single in (False, True):
            self.upstream((200, '{"s":"f","msg":"登录态已失效，请重新登录"}', 2))
            self.assertNotEqual((await self.call(single))["code"], 0)
            self.upstream((200, SUCCESS_BODY, 2))
            result = await self.call(single)
            self.assertEqual(result["code"], 0, result)
            self.assertTrue(result["data"]["playurl"])
        p = self.metrics()
        self.assertEqual((p["success_count"], p["fail_count"], p["success_rate"]), (3, 2, 60))

    async def test_encoded_account_error_is_classified_after_json_decoding(self):
        self.upstream((200, json.dumps({"s": "f", "msg": "登录态失效"}), 2))
        self.assertNotEqual((await self.call(True))["code"], 0)
        self.assertEqual(self.metrics()["fail_count"], 1)

    async def test_phone_http_status_is_preserved_and_server_errors_are_excluded(self):
        from server import vinfo_phone

        with (patch.dict(os.environ, {"TVK_UPSTREAM": "phone"}),
              patch.object(vinfo_phone, "getvinfo_phone", AsyncMock(return_value={
                  "http_status": 503, "raw": {"s": "f", "msg": "session expired"}}))):
            response = await gateway._live_getinfo(self.account, "i0032qxbi2v", "hd")
        self.assertEqual(response[0], 503)
        for single in (False, True):
            self.upstream(response)
            self.assertNotEqual((await self.call(single))["code"], 0)
        self.assertEqual(self.metrics()["excluded_count"], 2)
        self.assertEqual(self.metrics()["fail_count"], 0)

    async def test_retries_preserve_each_accounts_attempt(self):
        second = self.new_account()
        self.upstream([(200, '{"s":"f","msg":"登录态已失效"}', 2), (200, SUCCESS_BODY, 3)])
        result = await self.call(False)
        self.assertEqual(result["code"], 0)
        self.assertEqual(result["trace"]["account_id"], second["id"])
        self.assertEqual(self.metrics()["fail_count"], 1)
        self.assertEqual(self.metrics(second)["success_count"], 1)
        self.assertEqual(len(result["trace"]["attempts"]), 2)

    async def test_gateway_parsing_skips_higher_tier_below_30_percent(self):
        svip = self.new_account(vip_type=2, is_vip=1)
        self.set_stats(svip, 2, 8, used_at=self.hour + 100)  # SVIP 只有 20%，不参与解析
        live = self.upstream((200, SUCCESS_BODY, 2))
        result = await self.call(False)
        self.assertEqual(result["code"], 0, result)
        self.assertEqual(result["trace"]["account_id"], self.account["id"])
        live.assert_awaited_once()
        self.assertEqual(self.metrics(svip)["total"], 10, "被门槛排除的号不应收到本次上游请求")
        self.assertEqual(self.metrics(svip)["success_rate"], 20)
        self.assertEqual(accounts.public(accounts.get(svip["id"]))["health"], 20)

    async def test_gateway_parsing_with_only_low_rate_accounts_does_not_call_upstream(self):
        self.set_stats(self.account, 1, 3, used_at=self.hour + 100)  # VIP 只有 25%
        live = self.upstream((200, SUCCESS_BODY, 2))
        result = await self.call(False)
        self.assertEqual(result["code"], 5002)
        self.assertEqual(result["trace"]["attempts"], [])
        live.assert_not_awaited()
        self.assertEqual(accounts.get(self.account["id"])["status"], 1)

    async def test_cache_hits_do_not_inflate_account_success_rate(self):
        live = self.upstream((200, SUCCESS_BODY, 2))
        hit = {"data": {"playurl": "https://cdn.example/cached.mp4",
                        "defn": "hd", "account": {"id": self.account["id"]}},
               "meta": {"expires_in": 120}}
        with patch.object(gateway.cache, "get", return_value=hit):
            result = await gateway._call_vinfo_once("i0032qxbi2v", "hd")
        self.assertEqual(result["code"], 0)
        self.assertTrue(result["cached"])
        live.assert_not_awaited()
        self.assertEqual(self.metrics()["total"], 0)
        self.assertIsNone(self.metrics()["success_rate"])

    async def test_refresh_failure_distinguishes_transient_and_invalid(self):
        self.upstream((200, SUCCESS_BODY, 2))
        for single in (False, True):
            for token_state in ("refresh_failed", "failed"):
                with patch.object(accounts, "ensure_token", return_value=(self.account, token_state)):
                    self.assertNotEqual((await self.call(single))["code"], 0)
        p = self.metrics()
        self.assertEqual((p["fail_count"], p["excluded_count"]), (2, 2))


if __name__ == "__main__":
    unittest.main(verbosity=2)
