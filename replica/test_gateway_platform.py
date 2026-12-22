"""网关平台号回归：live 取流必须用手机端 10303/v5000，不能用旧式 10201/v1010。

背景（docs/47）：账号池里的票是**手机扫码**来的，落库早期却用了旧式
`platform=10201 / sdtfrom=v1010`。实测对 `vv.video.qq.com`：

    platform=10303 + sdtfrom=v5000 + encryptVer=2.0 + libckeygenerator cKey  → s=o em=0
    platform=10201                                                          → em=93（账号限制）
    10201 + 旧式 cKey 形态                                                   → em=85.-12（cKey 解不开）

本测试锁住三件事：
1. 配置里的手机端常量与 `gateway.PHONE_PLATFORM` 一致，且不是 10201；
2. `call_with_account`（单号测活）在 live 下走 `_live_getinfo`，而不是发旧参数；
3. 新账号落库默认就是手机端身份，历史数据由 `init_db` 迁移。
"""
import os
import tempfile
import unittest
from unittest.mock import patch

_TMP = tempfile.TemporaryDirectory(prefix="tvk-platform-")
os.environ["TVK_DB"] = os.path.join(_TMP.name, "test.db")
os.environ["TVK_KEEPALIVE"] = "0"
os.environ.pop("TVK_SEED_DEMO", None)
os.environ.pop("TVK_REDIS_URL", None)

from server import accounts, config, db, gateway, identity  # noqa: E402
from test_support import has_live_account, requires_live

# 本模块不依赖 server.main，自行建表，避免与其它测试的初始化顺序耦合
db.init_db(seed=False)


class PhonePlatformConstants(unittest.TestCase):
    def test_config_exposes_phone_values(self):
        self.assertEqual(config.PLATFORM_PHONE, "10303")
        self.assertEqual(config.SDTFROM_PHONE, "v5000")

    def test_gateway_reads_from_config(self):
        self.assertEqual(gateway.PHONE_PLATFORM, config.PLATFORM_PHONE)
        self.assertEqual(gateway.PHONE_SDTFROM, config.SDTFROM_PHONE)

    def test_legacy_values_are_not_used_as_phone_defaults(self):
        self.assertNotEqual(gateway.PHONE_PLATFORM, "10201")
        self.assertNotEqual(gateway.PHONE_SDTFROM, "v1010")
        self.assertEqual(accounts.DEFAULT_PLATFORM, config.PLATFORM_PHONE)
        self.assertEqual(accounts.DEFAULT_SDTFROM, config.SDTFROM_PHONE)
        self.assertEqual(identity.DEFAULT_PLATFORM, config.PLATFORM_PHONE)
        self.assertEqual(identity.DEFAULT_SDTFROM, config.SDTFROM_PHONE)


@requires_live
class LivePathUsesPhoneUpstream(unittest.IsolatedAsyncioTestCase):
    """live 下测活必须走 _live_getinfo（手机端），不能走 _upstream_params。"""

    async def test_call_with_account_routes_through_live_getinfo(self):
        calls = []

        async def fake_live_getinfo(account, vid, defn):
            calls.append((vid, defn))
            body = '{"s":"o","em":0,"vl":{"vi":[{"vid":"%s","fn":"%s.p4.pdl.m3u8",' \
                   '"fvkey":"K","url":"http://cdn.example/%s.p4.pdl.m3u8","br":"1200",' \
                   '"defn":"hd","cname":"高清"}]}}' % (vid, vid, vid)
            return 200, body, 12

        acc = {"id": 1, "guid": "g1", "vusession": "S" * 120, "access_token": "S" * 120,
               "vurefresh": "R" * 80, "refresh_token": "R" * 80,
               "expire_at": db.now() + 3600, "refresh_expire_at": db.now() + 86400,
               "status": 1, "health": 100, "platform": config.PLATFORM_PHONE,
               "sdtfrom": config.SDTFROM_PHONE}

        with \
             patch.object(gateway, "_live_getinfo", side_effect=fake_live_getinfo), \
             patch.object(accounts, "ensure_token", return_value=(acc, "ok")), \
             patch.object(accounts, "mark_success", lambda _id: None), \
             patch.object(gateway, "_request_upstream", side_effect=AssertionError(
                 "live 模式不该走 _request_upstream（旧式 getvinfo 参数）")):
            res = await gateway.call_with_account(acc, "i0032qxbi2v", "hd")

        self.assertEqual(calls, [("i0032qxbi2v", "hd")], "应当调用手机端上游 _live_getinfo")
        self.assertEqual(res["code"], 0, res.get("msg"))
        self.assertTrue((res.get("data") or {}).get("playurl"))

    async def test_upstream_params_still_honour_account_platform(self):
        """`_upstream_params` 留给自建上游用，应保持账号原样平台号。"""
        acc = {"guid": "g1", "uin": "1", "platform": "10201", "sdtfrom": "v1010"}
        params = gateway._upstream_params(acc, "vid1", "hd")
        self.assertEqual(params["platform"], "10201")
        self.assertEqual(params["sdtfrom"], "v1010")


class LegacyMigration(unittest.TestCase):
    def test_init_db_migrates_legacy_platform(self):
        db.execute("DELETE FROM accounts")
        db.execute(
            "INSERT INTO accounts(source,login_type,uin,nick,vuserid,access_token,refresh_token,"
            "expire_at,refresh_expire_at,guid,devid,platform,sdtfrom,status,health,created_at)"
            " VALUES('t',1,'1','老号','1','A','B',?,?,  'g_old','d_old','10201','v1010',1,100,?)",
            (db.now() + 600, db.now() + 86400, db.now()),
        )
        db.execute("DELETE FROM service_settings WHERE key='audit_legacy_imported'")
        db.init_db(seed=False)
        row = db.row("SELECT platform, sdtfrom FROM accounts WHERE guid='g_old'")
        self.assertEqual(row["platform"], config.PLATFORM_PHONE)
        self.assertEqual(row["sdtfrom"], config.SDTFROM_PHONE)
        db.execute("DELETE FROM accounts")


if __name__ == "__main__":
    unittest.main(verbosity=2)
