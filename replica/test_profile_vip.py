"""会员权益探测回归：用手机端 getvinfo 反推 普通/VIP/SVIP。

`pytest replica/test_profile_vip.py`

关键点（都是实测口径，见 server/profile.py 顶部注释）：
* 登录响应里的 `fvip_info` 只表达家庭会员子账号，普通 VIP 恒为空 → 不能用来判定；
* 判定看播放接口：fhd 实际下发 = VIP，uhd 实际下发 = SVIP；
* 探测失败（网络/登录态）**不能**把 vip_type 写成 0。
"""
import asyncio
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

_TMP = tempfile.TemporaryDirectory(prefix="tvk-vip-")
os.environ["TVK_DB"] = os.path.join(_TMP.name, "test.db")
os.environ["TVK_QIMEI_LOCAL"] = "1"
os.environ["TVK_KEEPALIVE"] = "0"
os.environ.pop("TVK_REDIS_URL", None)

from server import db, profile  # noqa: E402

db.init_db(seed=False)


def _res(ladder, *, playurl: bool = True, em: int = 0) -> dict:
    """ladder: [(defn, br, sb), ...] —— 模拟 fl.fi[]（sb=1 表示上游允许下发）。"""
    defn_list = [{"defn": d, "br": br, "lmt": 1 if d in ("fhd", "uhd") else 0, "sb": sb}
                 for d, br, sb in ladder]
    return {
        "s": "o" if playurl else "f",
        "em": em,
        "items": [{"defn": None, "br": ladder[-1][1], "cname": ladder[-1][0],
                   "playurl": "http://cdn/x" if playurl else ""}],
        "defn_list": defn_list,
    }


LADDER_NORMAL = [("sd", 36, 1), ("hd", 79, 1), ("shd", 127, 1)]
LADDER_VIP = [("sd", 36, 1), ("hd", 79, 1), ("shd", 127, 1), ("fhd", 197, 1)]
LADDER_SVIP = LADDER_VIP + [("uhd", 400, 1)]


ACCOUNT = {"id": 1, "uin": "160134033", "vuserid": "vuserid_synthetic",
           "guid": "a" * 32, "qimei": "b" * 36, "device_model": "Pixel 8"}


class Probe(unittest.TestCase):
    def _run(self, free, fhd, uhd):
        calls = AsyncMock(side_effect=[free, fhd, uhd])

        async def go():
            with patch.object(profile.vinfo_phone, "getvinfo_phone", new=calls):
                return await profile.probe(dict(ACCOUNT))

        return asyncio.run(go()), calls

    def test_svip_when_uhd_allowed(self):
        out, _ = self._run(_res(LADDER_VIP), _res(LADDER_VIP), _res(LADDER_SVIP))
        self.assertEqual(out["vip_type"], 2)
        self.assertEqual(out["is_vip"], 1)
        self.assertEqual(out["vip_label"], "SVIP")

    def test_vip_when_fhd_allowed_but_no_4k(self):
        out, _ = self._run(_res(LADDER_VIP), _res(LADDER_VIP), _res(LADDER_VIP))
        self.assertEqual(out["vip_type"], 1)
        self.assertEqual(out["vip_label"], "VIP")
        self.assertIn("4K", out["note"])

    def test_normal_when_only_720p(self):
        out, _ = self._run(_res(LADDER_NORMAL), _res(LADDER_NORMAL), _res(LADDER_NORMAL))
        self.assertEqual(out["vip_type"], 0)
        self.assertEqual(out["is_vip"], 0)
        self.assertEqual(out["vip_label"], "普通")

    def test_normal_when_upstream_rejects(self):
        out, _ = self._run(_res(LADDER_NORMAL, playurl=False, em=93),
                           _res(LADDER_NORMAL, playurl=False, em=93),
                           _res(LADDER_NORMAL, playurl=False))
        self.assertEqual(out["vip_type"], 0)
        self.assertFalse(out["evidence"]["vip"]["ok"])

    def test_probe_uses_real_vuid_and_phone_platform(self):
        _, calls = self._run(_res(LADDER_VIP), _res(LADDER_VIP), _res(LADDER_SVIP))
        first = calls.call_args_list[0]
        self.assertEqual(first.args[0], profile.PROBE_FREE_VID)
        account_arg = first.kwargs["account"]
        self.assertEqual(account_arg["vuserid"], "160134033", "手机端 Cookie 要用真实 vuid")
        self.assertEqual(first.kwargs["platform"], "10303", "10201 会被判 em=93")

    def test_evidence_keeps_ladder_flags(self):
        out, _ = self._run(_res(LADDER_VIP), _res(LADDER_VIP), _res(LADDER_SVIP))
        self.assertEqual(out["evidence"]["vip"]["granted_defn"], "fhd")
        self.assertEqual(out["evidence"]["svip"]["granted_defn"], "uhd")
        self.assertEqual(out["evidence"]["vip"]["vid"], profile.PROBE_VIP_VID)
        self.assertTrue(any(d["sb"] == 1 and d["defn"] == "fhd"
                            for d in out["evidence"]["vip"]["defn_list"]))


class Refresh(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(profile.vipinfo, "fetch", new=AsyncMock(
            return_value={"ok": False, "msg": "测试播放鉴权回退"})))
        db.execute("DELETE FROM accounts")
        self.aid = db.execute(
            "INSERT INTO accounts(source,login_type,uin,nick,vuserid,access_token,refresh_token,"
            "vusession,vurefresh,expire_at,refresh_expire_at,guid,devid,device_model,platform,"
            "sdtfrom,qimei,status,health,created_at,is_vip,vip_type)"
            " VALUES('test',1,'160134033','测试号','160134033','S','R','S','R',? ,?,?,?,?,?,?,?,1,100,?,0,0)",
            (db.now() + 3600, db.now() + 86400, "a" * 32, "dev_a", "Pixel 8", "10201", "v1010",
             "b" * 36, db.now()))

    def test_refresh_writes_vip_columns(self):
        fake = {"vip_type": 2, "is_vip": 1, "vip_label": "SVIP", "probed_at": db.now(),
                "evidence": {"free": {"ok": True}, "vip": {"ok": True}, "svip": {"ok": True}}}
        with patch.object(profile, "probe", new=AsyncMock(return_value=fake)):
            res = asyncio.run(profile.refresh(self.aid))
        self.assertTrue(res["ok"])
        row = db.row("SELECT is_vip, vip_type, profile_json, last_profile_at FROM accounts WHERE id=?",
                     (self.aid,))
        self.assertEqual((row["is_vip"], row["vip_type"]), (1, 2))
        self.assertIn("SVIP", row["profile_json"])
        self.assertIsNotNone(row["last_profile_at"])
        user = db.row("SELECT is_vip, vip_type FROM users WHERE id=(SELECT user_id FROM accounts WHERE id=?)",
                      (self.aid,))
        if user:
            self.assertEqual(user["vip_type"], 2)

    def test_refresh_does_not_zero_vip_on_failure(self):
        db.execute("UPDATE accounts SET is_vip=1, vip_type=1 WHERE id=?", (self.aid,))
        bad = {"vip_type": 0, "is_vip": 0, "vip_label": "普通", "probed_at": db.now(),
               "evidence": {"free": {"ok": False, "em": 93},
                            "vip": {"ok": False, "em": 93},
                            "svip": {"ok": False, "em": 93}}}
        with patch.object(profile, "probe", new=AsyncMock(return_value=bad)):
            res = asyncio.run(profile.refresh(self.aid))
        self.assertFalse(res["ok"])
        row = db.row("SELECT is_vip, vip_type FROM accounts WHERE id=?", (self.aid,))
        self.assertEqual((row["is_vip"], row["vip_type"]), (1, 1), "探测失败不能把会员写成普通")


if __name__ == "__main__":
    unittest.main(verbosity=2)
