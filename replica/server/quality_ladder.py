"""清晰度阶梯：判定「这个视频到底有哪几档、最高是哪一档」。

背景（docs/49）：

* `getvinfo` 每次只签发**一档**直链，档位表在 `fl.fi`；
* `fl.fi` 是「**当前登录态可见**」的档位表，不是「全网档位表」——匿名或登录态不全时，
  受限档位会直接从表里消失（docs/23 §8.5 实测），于是看起来像「这个视频只有两档」；
* 上游「降档」不报错：请求 `fhd` 但没权限时 `s=o`，实际给 `hd`。所以「某档能不能播」
  不能只看 `sb` 标记，要看实际下发的流（`br`/`fn`）与低档是否**同一份文件**。

所以「最高只有 480P」这种结论必须两个来源交叉验证：

    声明侧：`fl.fi` 里列了哪些档           → normalize_declared() / summarize()
    请求侧：逐档真的请求一次，看拿到什么流  → probe()

本模块只做事实整理：不选账号、不写缓存、不做权限判断。
"""
from __future__ import annotations

import asyncio
import re
from typing import Any, Awaitable, Callable, Iterable

from .config import DEFINITIONS
from . import quality
from .quality import DEFN_ORDER

#: 上游 `cname` 缺失时的像素别名（真实阶梯见 docs/23 §8.4、docs/50 §1）。
DEFN_PIXELS = {"sd": "270P", "hd": "480P", "shd": "720P", "fhd": "1080P",
               "hdr10": "1080P HDR", "uhd": "4K", "suhd": "4K HDR"}

_INDEX = {d: i for i, d in enumerate(DEFN_ORDER)}
_SHORT_NAME = {"sd": "流畅", "hd": "标清", "shd": "准高清", "fhd": "高清SDR",
               "hdr10": "HDR臻彩视界", "uhd": "超清SDR 4K", "suhd": "臻彩MAX 4K"}


# ---------------------------------------------------------------------------
# 展示标签
# ---------------------------------------------------------------------------
def clean_defn(raw: Any) -> str:
    """保留基础档和上游实际声明的变体档位。"""
    return quality.declared_name(raw)


def label_of(defn: str, cname: str = "") -> str:
    """展示标签：上游 `cname`（带真实分辨率）优先，其次本地配置。"""
    d = clean_defn(defn)
    c = str(cname or "").strip()
    if c:
        return c
    if not d:
        return str(defn or "")
    local = (DEFINITIONS.get(d) or {}).get("label") or ""
    return str(local) if local else f"{d} {DEFN_PIXELS.get(d, '')}".strip()


_PIXEL_ONLY = re.compile(r"^[0-9]+\s*[pPkK]?(\s*[/、,，]\s*[0-9]+\s*[pPkK]?)*$")


def short_label(defn: str, cname: str = "") -> str:
    """一句话里的档位叫法，如 `流畅(270P)` / `标清(480P)`。

    上游 `cname` 形如「标清;(480P)」，本地配置形如「流畅 270P/360P」，
    都只取前面的名字，像素统一用真实阶梯的写法（sd=270P、hd=480P…），
    这样「240P/480P」这类客户端口径差异不至于把档位本身搞混。
    """
    d = clean_defn(defn)
    if not d:
        return str(defn or "")
    if d not in DEFN_PIXELS:
        return str(cname or defn)
    pixel = DEFN_PIXELS.get(d) or d
    name = ""
    c = str(cname or "").strip()
    if c:
        for sep in (";", "(", "（", " ", "\t", "/"):
            if sep in c:
                c = c.split(sep)[0]
        name = c.strip().strip("()（）").strip()
    if not name or name == d or _PIXEL_ONLY.match(name):
        name = _SHORT_NAME.get(d, d)
    return f"{name}({pixel})" if pixel else name


# ---------------------------------------------------------------------------
# 声明侧：`fl.fi` → 统一档位表
# ---------------------------------------------------------------------------
def normalize_declared(tiers: Iterable[Any] | None) -> list[dict[str, Any]]:
    """把上游档位表整理成统一结构（升序、去重）。

    兼容三种输入形态：

    * 上游原始 `fl.fi`：`{"name": "hd", "br": 58, "cname": "标清;(480P)", "lmt": 0, "sb": 1}`
    * `vinfo_phone._defn_list()` 的输出：`{"defn": "hd", ...}`
    * 已经归一化的 `{"defn": ...}` 列表
    """
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for t in tiers or []:
        if not isinstance(t, dict):
            continue
        d = clean_defn(t.get("defn") or t.get("name"))
        if not d or d in seen:
            continue
        seen.add(d)
        lmt = t.get("lmt")
        # 上游原始字段（id/drm/fs/vh/resolution…）要留着：TV 端 XML 需要 id/fs/drm
        item = {k: t[k] for k in ("id", "drm", "fs", "vh", "wh", "resolution",
                                  "height", "width", "fps", "framerate",
                                  "vfps", "hdr10enh", "super", "cname", "preview") if t.get(k) is not None}
        level = quality.defn_level(d)
        item.update({
            "defn": d,
            "label": label_of(d, t.get("cname") or t.get("label")),
            "br": t.get("br"),
            "vip": (str(lmt) == "1") if lmt is not None else bool(
                (DEFINITIONS.get(d) or {}).get("vip")),
            "sb": t.get("sb"),
            # 这一档要什么会员（0 免费 / 1 VIP / 2 SVIP）；客户端据此显示"SVIP 专享"
            "level": level,
            "requires": ("svip" if level >= 2 else ("vip" if level == 1 else "")),
            "is_4k": d in quality.FOUR_K_DEFNS or d.endswith("_4k"),
        })
        item.setdefault("vh", t.get("vh"))
        out.append(item)
    out.sort(key=lambda x: quality.tier_rank(x["defn"], x))
    return out


def _join_labels(tiers: Iterable[dict[str, Any]]) -> str:
    items = list(tiers)
    return "/".join(short_label(t["defn"], t.get("label")) for t in items) or "无"


# ---------------------------------------------------------------------------
# 汇总：声明 + 本次实际下发（+ 可选逐档实测）→ 客户端/后台要的事实字段
# ---------------------------------------------------------------------------
def summarize(
    declared: Iterable[Any] | None,
    *,
    requested: str = "",
    served: str = "",
    probed: Iterable[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """整理成「这个视频有哪几档 / 最高哪一档 / 为什么没给到你要的那一档」。

    参数
    ----
    declared ：上游 `fl.fi`（声明侧）。可能是账号视角，也可能是匿名视角。
    probed   ：逐档实测结果（请求侧），每项至少含 `defn` 与 `available`；
               有它就以实测为准，没有就只报「上游声明了哪些档」，不下"能不能播"的结论。
    requested/`served`：本次请求的档与上游实际下发的档。

    返回
    ----
    {
      "defn_list": [...],        # 升序档位表，带 label/vip/declared/available/reason
      "declared_defns": [...],   # 声明侧列出的档
      "available_defns": [...],  # 确认可播的档（未实测时=声明侧）
      "max_defn": "hd",          # 最高可播（未实测时=最高声明）档
      "max_label": "标清;(480P)",
      "defn_summary": "流畅(270P)/标清(480P)，最高 标清(480P)",
      "quality_note": "",        # 拿不到请求档时的可读原因
      "quality_verified": False, # 是否逐档实测过
      "declared_count": 2,
    }
    """
    tiers = normalize_declared(declared)
    by_defn = {t["defn"]: t for t in tiers}
    declared_defns = [t["defn"] for t in tiers]
    probed_list = [p for p in (probed or [])
                   if isinstance(p, dict) and clean_defn(p.get("defn"))]
    verified = bool(probed_list)

    # 实测到、但声明侧没有的档（登录态裁剪时常见）也要列出来
    for p in probed_list:
        d = clean_defn(p.get("defn"))
        if d in by_defn:
            continue
        level = quality.defn_level(d)
        item = {
            "defn": d,
            "label": label_of(d, p.get("label") or p.get("cname")),
            "br": p.get("br"),
            "vip": bool(p.get("vip")),
            "sb": None,
            "vh": p.get("vh"),
            "level": level,
            "requires": ("svip" if level >= 2 else ("vip" if level == 1 else "")),
            "is_4k": d in quality.FOUR_K_DEFNS or d.endswith("_4k"),
        }
        by_defn[d] = item
        tiers.append(item)

    for item in tiers:
        item["declared"] = item["defn"] in declared_defns
        item["available"] = None
        item.pop("reason", None)
        item.pop("reason_code", None)

    if verified:
        for p in probed_list:
            item = by_defn[clean_defn(p.get("defn"))]
            item["available"] = bool(p.get("available"))
            if p.get("url"):
                item["url"] = p.get("url")
            if p.get("reason"):
                item["reason"] = p["reason"]
            if p.get("reason_code"):
                item["reason_code"] = p["reason_code"]
            if p.get("label"):
                item["label"] = label_of(item["defn"], p["label"])

    tiers.sort(key=lambda x: quality.tier_rank(x["defn"], x))
    available = ([t["defn"] for t in tiers if t.get("available") is True] if verified
                 else list(declared_defns))
    available.sort(key=lambda d: quality.tier_rank(d, by_defn.get(d)))

    max_defn = available[-1] if available else (clean_defn(served) or "")
    max_item = by_defn.get(max_defn) or {}
    summary_defns = available or declared_defns
    summary_tiers = [by_defn[d] for d in summary_defns if d in by_defn]
    defn_summary = _join_labels(summary_tiers)
    if max_defn:
        defn_summary += f"，最高 {short_label(max_defn, max_item.get('label'))}"

    note = ""
    req = clean_defn(requested)
    srv = clean_defn(served)
    if verified:
        missing = [t for t in tiers if t not in summary_tiers]
        if req and req not in by_defn and max_defn:
            note = (f"上游该片源没有 {short_label(req)} 这一档："
                    f"实测只提供 {_join_labels(summary_tiers)}，"
                    f"最高 {short_label(max_defn, max_item.get('label'))}")
        elif req and srv and srv != req:
            note = (f"请求 {short_label(req)}，当前登录态没有该档权限，"
                    f"上游实际下发 {short_label(srv, (by_defn.get(srv) or {}).get('label'))}")
        elif missing:
            note = (f"上游该片源实测只提供 {_join_labels(summary_tiers)}；"
                    f"{_join_labels(missing)} 没有对应片源，请求会被降级")
    else:
        if req and req not in by_defn and max_defn:
            note = (f"上游该片源未提供 {short_label(req)} 这一档："
                    f"档位表里只有 {_join_labels(summary_tiers)}，"
                    f"最高 {short_label(max_defn, max_item.get('label'))}")
        elif req and srv and srv != req:
            note = (f"请求 {short_label(req)}，当前登录态未获该档授权，"
                    f"上游实际下发 {short_label(srv, (by_defn.get(srv) or {}).get('label'))}")

    # ------------------------------------------------------------------
    # 完整阶梯（7 档）：声明侧 + 实测侧 + 官方枚举里"这部片/这个账号看不到"的档。
    # 客户端要"把 7 种清晰度都列出来"时看 `all_defns`；只想显示能点的用 `defn_list`。
    # ------------------------------------------------------------------
    full: list[dict[str, Any]] = []
    for d in DEFN_ORDER:
        if d in by_defn:
            full.append(dict(by_defn[d]))
            continue
        level = quality.defn_level(d)
        full.append({
            "defn": d,
            "label": label_of(d),
            "br": None,
            "vip": level > 0,
            "sb": None,
            "level": level,
            "requires": ("svip" if level >= 2 else ("vip" if level == 1 else "")),
            "is_4k": d in quality.FOUR_K_DEFNS,
            "declared": False,
            "available": False,
            "reason_code": "not_declared",
            "reason": (f"上游档位表未提供 {short_label(d)}："
                       f"该账号登录态看不到这一档（{ 'SVIP 专享' if level >= 2 else 'VIP 专享' if level == 1 else '免费档' }），"
                       f"或该片源没有这一档"),
        })
    # 声明侧/实测侧里不在 7 档内的变体档（msd/fhd10m/fhd_hfps/hdr/dolby/8k）附在最后
    for t in tiers:
        if t["defn"] not in DEFN_ORDER:
            full.append(dict(t))
    full.sort(key=lambda x: (quality.tier_rank(x["defn"], x)[0], _INDEX.get(x["defn"], 50)))
    four_k = [t["defn"] for t in full if t.get("is_4k")]
    available_4k = [d for d in four_k if (by_defn.get(d) or {}).get("available") is True]

    return {
        # 给客户端看的阶梯：上游声明过的档 + 实测确认存在的档。
        # 「实测不存在」的档不进 defn_list，否则 TV 端会多出一个点不动的选项。
        "defn_list": [t for t in tiers if t["declared"] or t.get("available") is True],
        # 完整 7 档（含看不到的 SVIP 4K），每档带 declared/available/requires/reason
        "all_defns": full,
        "tiers_detail": tiers,
        "declared_defns": declared_defns,
        "available_defns": available,
        "max_defn": max_defn,
        "max_label": label_of(max_defn, str(max_item.get("label") or "")),
        "defn_summary": defn_summary,
        "quality_note": note,
        "quality_verified": verified,
        "declared_count": len(declared_defns),
        # 4K 事实：官方 7 档里有两档 4K（uhd/suhd），都要 SVIP
        "four_k_defns": four_k,
        "available_4k": available_4k,
        "has_4k": bool(available_4k),
        "svip_required": [d for d in four_k if d not in available_4k],
    }


# ---------------------------------------------------------------------------
# 请求侧：逐档实测
# ---------------------------------------------------------------------------
def _stream_of(resp: dict[str, Any] | None) -> dict[str, Any]:
    """从一次 getvinfo 响应里取出「实际拿到的那条流」。"""
    resp = resp or {}
    item = (resp.get("items") or [{}])[0] or {}
    ok = str(resp.get("s") or "") == "o"
    return {
        "ok": ok,
        "error": "" if ok else str(
            resp.get("msg") or resp.get("hint") or f"上游返回失败（em={resp.get('em')}）"),
        "url": str(item.get("playurl") or ""),
        "fn": str(item.get("fn") or ""),
        "vkey": str(item.get("fvkey") or ""),
        "br": item.get("br"),
        "vh": item.get("vh"),
        "defn": clean_defn(item.get("defn")),
        "td": item.get("td"),
        "expire_in": item.get("expire_in") or item.get("ct"),
    }


async def probe(
    vid: str,
    *,
    defns: Iterable[str] | None = None,
    account: Any = None,
    platform: str | None = None,
    sdtfrom: str | None = None,
    guid: str | None = None,
    fetch: Callable[[str], Awaitable[dict[str, Any]]] | None = None,
    concurrency: int = 3,
) -> dict[str, Any]:
    """逐档请求上游，回答「这个视频到底有几档、每档是不是独立流」。

    `fetch(defn)` 可注入（测试/换上游用），默认走 `vinfo_phone.getvinfo_phone`。
    `defns` 缺省 = 规范阶梯（sd→uhd）；声明侧多出来的档会自动补测。

    返回 `summarize()` 的全部字段，另加：

        "probed":  [{defn, available, reason, br, url, fn, vh}, ...]
        "streams": {defn: {url, fn, vkey, br, vh}}    # 每档真实播放地址
    """
    order = [clean_defn(d) for d in (defns or DEFN_ORDER)]
    targets = [d for d in dict.fromkeys(order) if d]
    if not targets:
        targets = list(DEFN_ORDER)

    if fetch is None:
        from .vinfo_phone import getvinfo_phone

        async def fetch(d: str) -> dict[str, Any]:  # type: ignore[misc]
            return await getvinfo_phone(vid, d, account=account, platform=platform,
                                        sdtfrom=sdtfrom, guid=guid)

    responses: dict[str, dict[str, Any]] = {}
    sem = asyncio.Semaphore(max(1, int(concurrency)))

    async def run(d: str) -> None:
        async with sem:
            try:
                responses[d] = await fetch(d) or {"s": "f", "msg": "上游无响应"}
            except Exception as exc:  # noqa: BLE001
                responses[d] = {"s": "f", "msg": f"上游请求异常：{type(exc).__name__}"}

    await asyncio.gather(*(run(d) for d in targets))

    def collect_declared() -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for d in sorted(responses, key=lambda x: _INDEX.get(x, 99)):
            for t in (responses.get(d) or {}).get("defn_list") or []:
                name = clean_defn(t.get("defn") or t.get("name"))
                if name and name not in seen:
                    seen.add(name)
                    out.append(t)
        return out

    declared = collect_declared()
    # 声明侧多出来的档也补测（sb=0 只代表本次没选它，不代表不存在，见 docs/48）
    extra = [d for d in (clean_defn(t.get("defn") or t.get("name")) for t in declared)
             if d and d not in responses]
    if extra:
        await asyncio.gather(*(run(d) for d in dict.fromkeys(extra)))
        declared = collect_declared()

    streams = {d: _stream_of(responses.get(d))
               for d in sorted(responses, key=lambda x: _INDEX.get(x, 99))}

    # 档位归属：先按声明侧 `br` 认（同一 br = 同一档），认不出来再按「同一条流的第一档」
    declared_tiers = {t["defn"]: t for t in normalize_declared(declared)}
    rank = lambda d: quality.tier_rank(d, declared_tiers.get(d))
    declared_br = {d: t.get("br") for d, t in declared_tiers.items()}
    br_owner: dict[Any, str] = {}
    for d in sorted(declared_br, key=rank):
        if declared_br[d] is not None:
            br_owner.setdefault(str(declared_br[d]), d)
    stream_owner: dict[tuple[Any, str], str] = {}

    probed: list[dict[str, Any]] = []
    for d in sorted(streams, key=rank):
        st = streams[d]
        if not st["ok"] or not st["url"]:
            probed.append({"defn": d, "available": False, "br": st.get("br"),
                           "reason": st.get("error") or "上游未返回直链",
                           "reason_code": "upstream_error"})
            continue
        owner = br_owner.get(str(st["br"])) if st.get("br") is not None else None
        actual = st.get("defn")
        if actual in declared_br and str(declared_br[actual]) == str(st.get("br")):
            owner = actual
        if not owner:
            ident = (st.get("br"), st.get("fn") or "")
            owner = stream_owner.setdefault(ident, d)
        if owner == d:
            probed.append({"defn": d, "available": True, "br": st.get("br"),
                           "url": st["url"], "fn": st["fn"], "vh": st.get("vh")})
        else:
            probed.append({
                "defn": d, "available": False, "br": st.get("br"),
                "reason": f"上游实际下发 {short_label(owner)}（同一份文件），本档不存在",
                "reason_code": "downgraded",
            })

    out = dict(summarize(declared, probed=probed))
    out["probed"] = probed
    # 只保留「确实属于这一档」的流：降档请求虽然也拿到了地址，但那是别的档的文件，
    # 挂到本档上就是 docs/48 说的「把低档地址标成高档」。
    out["streams"] = {
        p["defn"]: {"url": (streams.get(p["defn"]) or {}).get("url"),
                    "fn": (streams.get(p["defn"]) or {}).get("fn"),
                    "vkey": (streams.get(p["defn"]) or {}).get("vkey"),
                    "br": (streams.get(p["defn"]) or {}).get("br"),
                    "vh": (streams.get(p["defn"]) or {}).get("vh"),
                    "expire_in": (streams.get(p["defn"]) or {}).get("expire_in")}
        for p in probed if p.get("available")
    }
    return out
