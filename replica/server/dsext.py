"""`dsextinfo` 生成器（`TPDataTransportMgr.getGlobalAccessibleNativeInfo(11)`）。

**默认关闭。** 这是刻意设计：`dsextinfo` 的真实取值是 App 进程内的
P2P / 下载策略运行时状态（见 `docs/28_dsextinfo还原.md`），我们拿不到真值，
而实测它对 `getvinfo` 的 `s/em/br/fl.fi` 没有任何影响
（`tools/dsext_baseline.py`：不带 / 空串 / 随机值 结果完全一致）。

所以本模块只提供两件事：
1. 把逆向出来的**结构**写成可读的生成函数（协议完整性，将来遇风控时知道该填什么）；
2. 一个**显式开关**，默认不往请求里塞任何东西。

开关（环境变量 `REPLICA_DSEXTINFO`）：

    未设置 / "off" / "0"    → resolve_dsextinfo() 返回 None，不注入（默认）
    "empty"                 → 返回 ""，模拟「native 未 init」时 Java 层的行为
    "model" / "1" / "on"    → 返回按静态默认值拼出来的近似串

逆向依据（地址均在 `libDownloadProxy.so`）：

    JNI_OnLoad @0x403784 → RegisterNatives @0x4036cc（表 0x725820，36 项）
    方法表项 0x725b20 {name=0xd3b25, sig=0xa13d9 "(I)[B", fn=0x404ac0}
    0x404ac0 → 0x3bc4f4  TVKDLProxy_GetGlobalAccessibleNativeInfo(int)  (GlobalInfo.cpp:488)
    0x3bc4f4 → 跳转表 @0xf2f9b[11-8] = 0x1d → 0x3bc5b8
    0x3bc5b8 → 0x3fd150  GetDownloadStrategyExtinfo()                  (GlobalInfo.cpp:4249)
"""

from __future__ import annotations

import os
from typing import Any

__all__ = [
    "INDEX_TABLE",
    "DEFAULT_FIELDS",
    "build_dsextinfo",
    "build_p2p_part",
    "resolve_dsextinfo",
    "flag_state",
]

#: index → 语义（App 侧参数名 + native 分支），证据见 docs/28 §4
INDEX_TABLE: dict[int, dict[str, str]] = {
    0: {"app": "getSuggestedBitrate() 建议码率", "native": "GetAdaptiveInfo(0) → bps 数字"},
    1: {"app": "—", "native": "GetAdaptiveInfo(1) → bps 数字"},
    2: {"app": "—", "native": "*(0x718268)+0x28 + +0x48 → \"%d\""},
    3: {"app": "—", "native": "*(0x718268)+0x20/+0x30/+0x40 → \"%d\""},
    4: {"app": "—", "native": "GetAdaptiveInfo(4)"},
    5: {"app": "—", "native": "*(0x7180e8) → \"%d\""},
    6: {"app": "—", "native": "GetAdaptiveInfo(6)（并写 *(int*)0x71b058=1）"},
    7: {"app": "—", "native": "GetAdaptiveInfo(7)（并写 *(int*)0x71b058=0）"},
    8: {"app": "vinfo JSON 键 sdrp", "native": "常量 \"1\""},
    9: {"app": "DRM Map 键 ssv（位掩码 1/5/9/13）", "native": "to_string(0x227bf4())"},
    10: {"app": "vinfo JSON 键 ssk（字符串）", "native": "0x227ba8() → 配置字符串"},
    11: {"app": "dsextinfo", "native": "GetDownloadStrategyExtinfo() @0x3fd150"},
    12: {"app": "\"1\".equals(...) 布尔开关", "native": "\"%d\" of bool（0/1）"},
    13: {"app": "vinfo JSON 键 spenclv（int）", "native": "to_string(2*flag)"},
    14: {"app": "—", "native": "0x252640() + 0x3b4fa0()"},
}

#: `.data` 里的静态初值（`tools/so_bytes.py libDownloadProxy.so <addr>`）
#:   sourcetype : *(u8*)*(0x71ae98) → 0x76052f（.bss，初值 0）
#:   abtest     : *(i32*)0x721074   → 0xffffffff (-1)
#:   seed_num   : *(i32*)0x72018c   → 0x14 (20)
#:   nat_type   : *(u8*)0x724fbc    → 0x05 (5)
#:   gate       : *(u8*)*(0x71ae90) → 0x72343d（.data，初值 0x01 = 打开）
DEFAULT_FIELDS: dict[str, Any] = {
    "sourcetype": 0,
    "abtest": -1,
    "seed_num": 20,
    "nat_type": 5,
    "ip_type": 1,
    "uin": 0,
    "punch_ability": 0,
}


def build_p2p_part(
    p2p_mode: int = 1,
    punch: str | None = None,
    ps: str | None = None,
    speed: str | None = None,
) -> str:
    """`0x400e0c` = GetStrategyExtInfo（p2p_mode_info.cpp:128）。

    `&p2p=%d` 后面按 `std::map` 字典序（ps < punch < speed）追加 `&k=v`。
    `p2p_mode` 取 1，或 -1（当 P2P 不可用）。
    """
    out = f"&p2p={int(p2p_mode)}"
    for key, val in (("ps", ps), ("punch", punch), ("speed", speed)):
        if val:
            out += f"&{key}={val}"
    return out


def build_dsextinfo(
    *,
    uin: int = 0,
    sourcetype: int | None = None,
    abtest: int | None = None,
    seed_num: int | None = None,
    nat_type: int | None = None,
    ip_type: int | None = None,
    punch_ability: int | None = None,
    p2p_part: str | None = None,
) -> str:
    """按 `GetDownloadStrategyExtinfo`（`0x3fd150`）的拼接顺序生成 dsextinfo。

    拼接顺序（与反汇编逐条对应，见 docs/28 §5.2）::

        sourcetype=<S>           0x3fd1b0-0x3fd208
        &abtest=<A>              0x3fd22c-0x3fd290
        <P2P 子串>               0x3fd2b4-0x3fd318（首字符非 '&' 时自动补 '&'）
        &seed_num=<N>            0x3fd31c-0x3fd380
        &nat_type=<T>            0x3fd3a4-0x3fd404
        &uin=<U>                 0x3fd428-0x3fd488
        &ip_type=<I>             0x3fd4ac-0x3fd508
        &punch_ability=<P>       0x3fd52c（本版本常量 0）

    注意：这是**结构**，不是真机取值。真机的 p2p/ps/punch/speed 来自实时 P2P 会话。
    """
    s = int(DEFAULT_FIELDS["sourcetype"] if sourcetype is None else sourcetype)
    a = int(DEFAULT_FIELDS["abtest"] if abtest is None else abtest)
    n = int(DEFAULT_FIELDS["seed_num"] if seed_num is None else seed_num)
    t = int(DEFAULT_FIELDS["nat_type"] if nat_type is None else nat_type)
    i = int(DEFAULT_FIELDS["ip_type"] if ip_type is None else ip_type)
    p = int(DEFAULT_FIELDS["punch_ability"] if punch_ability is None else punch_ability)

    out = f"sourcetype={s}&abtest={a}"
    if p2p_part is None:
        p2p_part = build_p2p_part()
    if p2p_part:
        out += p2p_part if p2p_part.startswith("&") else "&" + p2p_part
    out += f"&seed_num={n}&nat_type={t}&uin={int(uin) & 0xFFFFFFFFFFFFFFFF}&ip_type={i}"
    out += f"&punch_ability={p}"
    return out


def flag_state() -> str:
    """返回开关状态：`off` / `empty` / `model`。"""
    raw = (os.environ.get("REPLICA_DSEXTINFO") or "").strip().lower()
    if raw in ("", "off", "0", "no", "false"):
        return "off"
    if raw in ("empty", "blank"):
        return "empty"
    return "model"


def resolve_dsextinfo(account: Any = None) -> str | None:
    """给 `vinfo_phone.getvinfo_phone` 用：返回要注入的 `dsextinfo`，或 `None`（不注入）。

    默认（`REPLICA_DSEXTINFO` 未设置）返回 `None` —— **不改变现有请求**。
    """
    state = flag_state()
    if state == "off":
        return None
    if state == "empty":
        return ""
    uin = 0
    if isinstance(account, dict):
        # 近似：native 读的是 TVK 全局单例 +0xbe8 处的 u64（真实宿主对象没定性，
        # 见 docs/28 §11.2）。这里优先 uin，退回 vuserid，只用于「看起来像真机」。
        for key in ("uin", "vuserid", "qq"):
            try:
                uin = int(str(account.get(key) or 0))
            except (TypeError, ValueError):
                uin = 0
            if uin:
                break
    return build_dsextinfo(uin=uin)


if __name__ == "__main__":  # 自测
    print("switch:", flag_state())
    print("默认模型值:", build_dsextinfo())
    print("带 uin    :", build_dsextinfo(uin=1234567890))
    print("P2P 明细  :", build_dsextinfo(uin=1234567890,
                                        p2p_part=build_p2p_part(1, punch="1", ps="2", speed="1200")))
