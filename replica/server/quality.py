"""清晰度（defn）解析：基础档位、动态片源阶梯、别名、设备默认档与上限。

背景（见 docs/39）：

* 客户端切换清晰度 = 用新的 `defn` 重新请求 `getvinfo`，不是修改已发出的直链；
* 网关自己也可能有"设备默认清晰度"：客户端没带 `defn`（或传 `auto`）时用它；
* 设备还可以有 `max_defn` 上限（带宽策略）：请求超过上限时截断，并在响应里标记。

这里只做"请求侧"的规范化，不做任何账号/内容权限判断：
真正能播哪一档仍由上游 `fl.fi` 的 `lmt/sb` 决定，响应里的 `served_defn` 才是事实。

像素别名按**真实上游阶梯**（docs/23 §8.4 实测 + docs/50 官方枚举）：
    sd≈270/360P  hd≈480P  shd=720P  fhd=1080P  hdr10=1080P HDR  uhd=4K  suhd=4K HDR

官方枚举（手机 APK 字符串 dump，`temp/dumps/tools/phone_strings.txt`）：

    流畅 180P=msd，流畅 270P=sd，标清 480P=hd，准高清 720P=shd，
    高清SDR 1080P=fhd，高清SDR 1080P 高码率=fhd10m，高清SDR 1080P 高帧率=fhd_hfps，
    HDR=hdr，HDR臻彩视界=hdr10，杜比视界=dolby，超清SDR 4K=uhd，臻彩MAX 4K=suhd

**常规阶梯（7 档）** = sd / hd / shd / fhd / hdr10 / uhd / suhd；
其中 `uhd`（超清SDR 4K）与 `suhd`（臻彩MAX 4K）是两档 SVIP 4K，`hdr10` 是 HDR 档。
其余枚举（msd/fhd10m/fhd_hfps/hdr/dolby/8k）不是每部片都有，按"动态档位"处理：
调用方显式传了就原样使用（`allow_dynamic=True`），但不进默认阶梯。
展示时优先用上游 `cname` / `served_defn`，片源分辨率以实际返回为准。
"""
from __future__ import annotations

import re
from typing import Any, Iterable

#: 由低到高。索引只用于比较"档位高低"，不代表码率。
#:
#: 7 档 = 官方网页播放器 `hevcDefinitionSettings` 的档位表
#: （`["sd","hd","shd","fhd","hdr10","uhd","suhd"]`，见 docs/50 §1）。
#: `hdr10` 排在 `fhd` 与 `uhd` 之间：它是 HDR 的 1080P 档，不是 4K。
DEFN_ORDER: tuple[str, ...] = ("sd", "hd", "shd", "fhd", "hdr10", "uhd", "suhd")
_INDEX = {d: i for i, d in enumerate(DEFN_ORDER)}

#: 两档 SVIP 4K（docs/50 §1）：`uhd`=超清SDR 4K、`suhd`=臻彩MAX 4K。
FOUR_K_DEFNS: tuple[str, ...] = ("uhd", "suhd")

#: 每档需要的会员等级：0=免费 1=VIP 2=SVIP（账号池按这个选号）。
#: 4K 两档要 SVIP；`hdr10` 走 VIP（HDR 1080P，官方口径为会员档）。
DEFN_LEVEL: dict[str, int] = {
    "sd": 0, "hd": 0, "shd": 0,
    "fhd": 1, "hdr10": 1,
    "uhd": 2, "suhd": 2,
}

#: 客户端/后台可能传来的别名（大小写不敏感）。
#: `msd` 是手机端历史档位名（见 vinfo_phone 的参数说明），按最低档处理。
ALIASES: dict[str, str] = {
    "msd": "sd",
    "270p": "sd",
    "360p": "sd",
    "480p": "hd",
    "540p": "hd",
    "720p": "shd",
    "1080p": "fhd",
    "蓝光": "fhd",
    "hdr": "hdr10",
    "hdr10": "hdr10",
    "臻彩": "hdr10",
    "臻彩视界": "hdr10",
    "臻彩视听": "hdr10",
    "4k": "uhd",
    "2160p": "uhd",
    "超清4k": "uhd",
    "臻彩max": "suhd",
    "臻彩max4k": "suhd",
    "臻彩max 4k": "suhd",
    "suhd": "suhd",
}


#: 表示"不指定，用默认值"的写法。
_AUTO_VALUES = {"", "auto", "default", "none", "null", "跟随客户端"}


class DefnError(ValueError):
    """清晰度取值非法（不是白名单里的档位）。"""


def clean(raw: Any, *, allow_dynamic: bool = False) -> str:
    """规范化基础档位/别名；运行时可接受上游的动态档位标识。

    这是唯一的入口：网关、管理端都调它，避免同一个值在不同地方有不同解释。
    """
    v = str(raw or "").strip().lower()
    if v in _AUTO_VALUES:
        return ""
    # hdr、msd 等既可能是历史别名，也可能是片源的独立协议标识。
    # 运行时保留协议标识，设备基础设置仍兼容历史别名。
    if not (allow_dynamic and re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", v)):
        v = ALIASES.get(v, v)
    if v not in _INDEX:
        if allow_dynamic and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", v):
            return v
        raise DefnError(
            f"清晰度 {raw!r} 不合法，只能是 {'/'.join(DEFN_ORDER)} 或 auto"
        )
    return v


def declared_name(raw: Any) -> str:
    """保留上游的真实标识，不能用像素别名把两种不同片源合并。"""
    value = str(raw or "").strip().lower()
    return value if re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", value) else ""


def defn_level(defn: str) -> int:
    """这一档需要什么会员等级（0 免费 / 1 VIP / 2 SVIP）。"""
    d = str(defn or "").strip().lower()
    if d in DEFN_LEVEL:
        return DEFN_LEVEL[d]
    # 动态档位（msd/fhd10m/fhd_hfps/hdr/dolby/8k）：按名字粗判，未知按免费处理
    if d in ("dolby", "8k"):
        return 2
    if tier_rank(d)[0] >= 2160:
        return 2
    if d.startswith("fhd") or d in ("hdr", "hdr10"):
        return 1
    return 0


def tier_rank(defn: str, tier: dict[str, Any] | None = None) -> tuple[float, float, float]:
    """按实际分辨率、码率和帧率排列档位，同分辨率的变体保持独立。"""
    tier = tier or {}
    text = " ".join(str(tier.get(k) or "") for k in ("cname", "label", "resolution"))
    text = (text + " " + defn).lower()
    pixel = re.search(r"(\d{3,4})\s*p", text)
    kval = re.search(r"(\d+)\s*k", text)
    dimensions = re.search(r"\d{3,4}\s*[x×*]\s*(\d{3,4})", text)
    height = (float(pixel[1]) if pixel else float(kval[1]) * 540 if kval else
              float(dimensions[1]) if dimensions else 0)
    heights = {"sd": 270, "hd": 480, "shd": 720, "fhd": 1080,
               "hdr10": 1080, "uhd": 2160, "suhd": 2160}
    if not height:
        try:
            height = float(tier.get("height") or tier.get("vh") or 0)
        except (TypeError, ValueError):
            pass
    if not height:
        base = next((d for d in reversed(DEFN_ORDER) if defn.startswith(d)), "")
        height = heights.get(base, 0)
    def number(raw: Any) -> float:
        try:
            return float(raw or 0)
        except (TypeError, ValueError):
            return 0
    return height, number(tier.get("br")), number(tier.get("fps") or tier.get("framerate"))


def fallback_defns(requested: Any, declared: Iterable[dict[str, Any]] | None = None) -> tuple[str, ...]:
    """使用上游实际档位从请求档向下排列；无档位表时使用基础阶梯。"""
    defn = clean(requested, allow_dynamic=True)
    if not defn:
        raise DefnError("逐级解析必须先确定请求清晰度")
    tiers = {}
    for tier in declared or []:
        if not isinstance(tier, dict):
            continue
        name = declared_name(tier.get("defn") or tier.get("name"))
        if name:
            tiers.setdefault(name, tier)
    if tiers:
        raw = declared_name(requested)
        if raw in tiers:
            defn = raw
        ordered = sorted(tiers, key=lambda d: tier_rank(d, tiers[d]))
        if defn in tiers:
            return tuple(reversed(ordered[:ordered.index(defn) + 1]))
        # 请求档可能已从当前片源消失；仅尝试能够确定低于它的实际档位。
        lower = [d for d in ordered if tier_rank(d, tiers[d]) < tier_rank(defn)]
        return (defn, *reversed(lower))
    if defn in _INDEX:
        return tuple(reversed(DEFN_ORDER[:_INDEX[defn] + 1]))
    return (defn, *(d for d in reversed(DEFN_ORDER) if tier_rank(d) <= tier_rank(defn)))


def resolve(
    requested: Any,
    *,
    device_default: Any = "",
    max_defn: Any = "",
    fallback: str = "hd",
    allow_dynamic: bool = False,
) -> dict[str, Any]:
    """按优先级算出本次请求实际要向上游请求的档位。

    优先级（docs/39）：
        客户端显式 defn（白名单）
          > 设备 default_defn
          > 调用方 fallback（vinfo=hd / parse=shd）
    最后再套设备 `max_defn` 上限。

    返回：
        {
          "defn": "shd",              # 实际请求上游的档位
          "requested_defn": "1080p",  # 客户端原始值（原样回显，便于排障）
          "defn_source": "request" | "device_default" | "default",
          "defn_capped": bool,        # 是否被 max_defn 截断
          "device_default": "hd",     # 设备默认（规范化后，可能为 ""）
          "max_defn": "fhd",          # 设备上限（规范化后，可能为 ""）
        }

    非法输入抛 `DefnError`；库里的脏值（历史数据）按"没有设置"处理，不能让一个坏字段
    把整条取流链路打死。
    """
    raw = str(requested or "").strip()
    explicit = clean(raw, allow_dynamic=allow_dynamic)

    try:
        default = clean(device_default)
    except DefnError:
        default = ""
    try:
        cap = clean(max_defn)
    except DefnError:
        cap = ""

    if explicit:
        defn, source = explicit, "request"
    elif default:
        defn, source = default, "device_default"
    else:
        defn, source = clean(fallback) or "hd", "default"

    capped = False
    if cap and (not tier_rank(defn)[0] or tier_rank(defn) > tier_rank(cap)):
        defn, capped = cap, True

    return {
        "defn": defn,
        "requested_defn": raw,
        "defn_source": source,
        "defn_capped": capped,
        "device_default": default,
        "max_defn": cap,
    }
