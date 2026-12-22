"""网关路由口径回归：`vip_only` = 「内容免费」且「清晰度不需要会员」才直连。

用法：
    cd replica && python test_route_vip_only.py

判定式（docs/46 §8.1）：

    direct  ⟺  not content_vip  AND  DEFINITIONS[defn]["level"] == 0
    proxy   其他一切（会员内容；或免费内容但请求会员清晰度；force=true；mode=all）

清晰度分级读 `config.DEFINITIONS`，不写死档位名（当前 sd/hd/shd 免费，fhd=VIP，uhd=SVIP）。

本测试锁住：
1. 免费片 + 免费清晰度   → direct（后台完全不参与）
2. 免费片 + 会员清晰度   → proxy（要有号）
3. 会员内容 + 任何档位   → proxy
4. direct 分支不向账号池借号；账号池整池不可用时免费片仍能出流
5. 系统设置文案与本口径一致

使用独立的临时 SQLite，provider=mock，不访问外网。
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

_TMP_DB = os.path.join(tempfile.gettempdir(), "tvk_route_vip_only_test.db")
try:
    os.remove(_TMP_DB)
except OSError:
    pass
os.environ["TVK_DB"] = _TMP_DB
os.environ["TVK_SEED_DEMO"] = "1"      # 需要内置片库里的 vip_only = 0 / 1 样例
os.environ.pop("TVK_REDIS_URL", None)
os.environ.pop("TVK_GATEWAY_MODE", None)

from server import config, db, gateway, settings_service  # noqa: E402
from test_support import has_live_account, requires_live

db.init_db()

OK = 0
FAIL = 0
ALL_DEFNS = tuple(config.DEFINITIONS)
FREE_DEFNS = tuple(d for d in ALL_DEFNS if config.DEFINITIONS[d]["level"] == 0)
VIP_DEFNS = tuple(d for d in ALL_DEFNS if config.DEFINITIONS[d]["level"] > 0)


def check(name: str, cond: bool, detail: str = "") -> None:
    global OK, FAIL
    if cond:
        OK += 1
        print(f"  [OK] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name}  {detail}")


def main() -> int:
    if not has_live_account():
        print("SKIP: 需要真实账号池（mock provider 已移除）；先在管理端扫码登录或导入账号。")
        return 0
    # 内置片库：r4102i95xzo / v0034grsdx1 免费，mzc00200x9k2q7f 会员
    FREE, VIP = "r4102i95xzo", "mzc00200x9k2q7f"

    print(f"\n[0] 清晰度分级（读 config.DEFINITIONS）"
          f"\n    免费档={FREE_DEFNS}  会员档={VIP_DEFNS}")
    check("免费档非空", bool(FREE_DEFNS), str(FREE_DEFNS))
    check("会员档非空", bool(VIP_DEFNS), str(VIP_DEFNS))

    print("\n[1] 免费内容 + 免费清晰度 → direct")
    for d in FREE_DEFNS:
        dec = gateway.decide(FREE, d)
        check(f"免费片 {d} → direct", dec["route"] == "direct",
              f"route={dec['route']} reason={dec['reason']}")
        check(f"免费片 {d} backend_free=True", dec["backend_free"] is True, str(dec))
        check(f"免费片 {d} defn_requires_vip=False", dec["defn_requires_vip"] is False, str(dec))

    print("\n[2] 免费内容 + 会员清晰度 → proxy")
    for d in VIP_DEFNS:
        dec = gateway.decide(FREE, d)
        check(f"免费片 {d} → proxy", dec["route"] == "proxy",
              f"route={dec['route']} reason={dec['reason']}")
        check(f"免费片 {d} backend_free=False", dec["backend_free"] is False, str(dec))
        check(f"免费片 {d} 回显清晰度需要会员", dec["defn_requires_vip"] is True, str(dec))
        check(f"免费片 {d} reason 说明是清晰度原因", "清晰度" in dec["reason"], dec["reason"])

    print("\n[3] 会员内容 → proxy（任何档位）")
    for d in ALL_DEFNS:
        dec = gateway.decide(VIP, d)
        check(f"会员片 {d} → proxy", dec["route"] == "proxy",
              f"route={dec['route']} reason={dec['reason']}")
        check(f"会员片 {d} content_vip_only=True", dec["content_vip_only"] is True, str(dec))

    print("\n[4] force / all 模式")
    check("force=true 强制 proxy", gateway.decide(FREE, FREE_DEFNS[0], force=True)["route"] == "proxy")
    old = gateway.GATEWAY_MODE
    try:
        gateway.GATEWAY_MODE = "all"
        check("all 模式全部 proxy",
              all(gateway.decide(v, d)["route"] == "proxy"
                  for v in (FREE, VIP) for d in ALL_DEFNS))
    finally:
        gateway.GATEWAY_MODE = old

    print("\n[5] call_vinfo：direct 分支不借号，账号池整池不可用也能出流")
    calls = {"select": 0, "ensure": 0}
    orig_select = gateway.accounts.select
    orig_ensure = gateway.accounts.ensure_token
    orig_get = gateway.accounts.get

    def spy_select(*a, **kw):
        calls["select"] += 1
        return None      # 模拟"后台账号池整个不可用"

    def spy_ensure(*a, **kw):
        calls["ensure"] += 1
        raise RuntimeError("模拟后台不可用")

    def spy_get(*a, **kw):
        calls["ensure"] += 1
        raise RuntimeError("模拟后台不可用")

    import asyncio

    try:
        gateway.accounts.select = spy_select
        gateway.accounts.ensure_token = spy_ensure
        gateway.accounts.get = spy_get
        for d in FREE_DEFNS:
            res = asyncio.run(gateway.call_vinfo(FREE, d))
            ok = (res.get("code") == 0
                  and (res.get("route") or {}).get("route") == "direct"
                  and (res.get("direct") or {}).get("owner") == "client"
                  and bool((res.get("data") or {}).get("playurl")))
            check(f"免费片 {d} 在后台不可用时仍直连出流", ok, str(res)[:300])
    finally:
        gateway.accounts.select = orig_select
        gateway.accounts.ensure_token = orig_ensure
        gateway.accounts.get = orig_get
    check("direct 分支没有触碰账号池", calls["ensure"] == 0, str(calls))

    print("\n[6] 系统设置文案与口径一致")
    snap = settings_service.snapshot()
    item = next(i for g in snap["groups"] for i in g["items"] if i["key"] == "gateway_mode")
    check("默认仍为 vip_only", item["default"] == "vip_only" and item["value"] == "vip_only", str(item))
    labels = item.get("choice_labels") or {}
    check("下拉项给了 choice_labels", bool(labels.get("vip_only")), str(item))
    hint = item["hint"] + labels.get("vip_only", "")
    check("文案写明直连要看清晰度是否免费",
          "清晰度不需要会员" in hint and "两个条件" in hint, hint)
    check("文案写明会员内容与会员清晰度走后台",
          "会员内容" in hint and "会员清晰度" in hint and "走后台" in hint, hint)

    print(f"\n通过 {OK} 项，失败 {FAIL} 项")
    if FAIL == 0:
        print("ALL PASSED")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
