"""手机端 `getvinfo` 复刻：完整参数集 + 正确请求形态（POST + form body）。

现状：默认用纯 Python 生成 encryptVer=4.2 的 `--01…` cKey，配合完整官方 VOD
feature 参数，手机 `getvinfo` 对真实 SVIP 账号已实测返回 3840×2160 的 `uhd/suhd`
直链（docs/64）。原生 Unicorn 4.2 路径在修正 libc 字节长度后也可用。

关键还原结论（全部有 smali 出处，见文档 §1/§2）
------------------------------------------------
* getvinfo 是 **POST**：`vinfo/d/h.smali:2748-2775` 用 `HttpMethod.POST` + 表单体；
  参数**不在 query 上**，而是 `o.b(paramMap,"UTF-8")` 编码成 `k=v&k=v` 放进 body
  （`tools/utils/o.smali:413-441` / `:101-230`）。
* 头部只有 4 个：`User-Agent: qqlive`、`Accept-Encoding: gzip`、
  `Host: <host>`、`Cookie: <登录 cookie>`（`tools/utils/g$a.smali:20-26`、
  `vinfo/d/j.smali:3010-3157`）。
* `em=85` 是"vinfo 无效"的**总码**，真正原因在 `exem`；客户端自己把
  `(em==85 && exem==-3)` 的日志写成 `"ckey error, update clock"`
  （`vinfo/d/h$a.smali:79-113` / `:438-455`）。
* `spwm` / `spsrt` / `spadseg` 等既可能出现在响应里，也确实由官方 VOD feature
  写进请求；早期把请求参数与响应字段混为一谈的注释已按完整反编译更正（docs/64）。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from typing import Any

import httpx

from . import settings_service, upstream

try:  # 包内导入（`from server import vinfo_phone`）；仅 `ckey_oracle()` 用，且是**惰性**的
    from . import ckey_native as _ck
except ImportError:  # 直接当脚本/加入 sys.path 后导入
    import ckey_native as _ck  # type: ignore

# 说明（docs/40 §5.3）：默认路径不再依赖上面的 native 模块——
# `_ckey_for()` 走 `server.ckey` 门面（纯 Python）。这里保留 `_ck` 只是为了
# `ckey_oracle()`（用 native 对拍），调用时才真正触发 .so 加载。

__all__ = [
    "getvinfo_phone",
    "ckey_oracle",
    "build_params",
    "HOST",
    "DEFAULT_GUID",
    "EM_HINT",
]

HOST = "https://vv.video.qq.com/getvinfo"

#: 官方客户端的 UA 就是这一个字符串（`vinfo/d/j.smali:3036`）
UA_APP = "qqlive"

DEFAULT_GUID = "0123456789abcdef0123456789abcdef"

# ---------------------------------------------------------------------------
# 官方 VOD `getvinfo` 的客户端能力上报
# ---------------------------------------------------------------------------
# 官方手机包 tvkplayer 9.04.x 的完整 VOD feature 集合（逐项反编译，docs/64）：
#   Default: sphls|2, spaudio|1, defnpayver|1, playctrl|2|16；HDR10: spvideo|4,
#   spsfrhdr；HDR Vivid: spvideo|1024；DV: defnpayver|4, playctrl|128, spvideo|64；
#   VVC: spvideo|4096, spvvcfps；HEVC: hevclv, sphevcfps；HighFps: spvfps；
#   MultiAudio: sphls|8, spau；Subtitle: sphls|4, spsrt 等；其余见下方常量。
#
# 下面的值模拟一台已初始化 native transport 的 2024–26 安卓旗舰，且**所有档位共用同一
# profile**。官方这些字段由运行环境决定、并非按 defn 或 SVIP 开关；账号权益始终只由
# Cookie/登录态决定。HDR enhance 默认关闭，所以不含猜测的 128；sphevcfps 是按
# capability/a.java 算出的 HEVC 能力位图，不是固定 120；spvvpay 默认 0。
VOD_CAPABILITIES: dict[str, str] = {
    # DefaultFeature + DolbyVision + MultiAudio + Subtitle + HighFps + HEVC + VVC
    "sphls": "14",
    "spaudio": "15",
    "defnpayver": "5",
    "playctrl": "146",
    "hevclv": "33",
    "sphevcfps": "52776562327551",
    # VVC fMP4 4096 + HDR10 4 + HDR Vivid 1024 + Dolby Vision 64
    "spvideo": "5188",
    "spvfps": "120",
    "spsfrhdr": "100",
    "spuhdsfrhdr": "200",
    "spvvcfps": "96303",
    "reportparams": "abtestid=&devicespvvcfps=96303&orispvvcfps=96303&spvvcfpsreasonnew=0",
    "dolbydecode": "42",
    "drm": "1192",
    "multidrm": "160",
    # 以下为官方 VOD feature 在普通在线视频首请求中的默认/环境值
    "spvvpay": "0",
    "spwm": "2",
    "spadseg": "3",
    "spsrt": "3",
    "spcaptiontrack": "1",
    "spcaptiontype": "1",
    "spau": "284",
    "spmasterm3u8": "19",
    "spm3u8tag": "19027",
    "sprichtype": "all",
    "sprichver": "2.1.0",
    "sppreviewtype": "1",
    "atime": "0",
    "mediascene": "ctime=0&pluginadctrl=1&fwtype=1&fwexpid=",
}


def vod_capability_params(defn: str = "") -> dict[str, str]:
    """官方 VOD feature 组装的同一套能力参数；与请求档位无关。"""
    return dict(VOD_CAPABILITIES)


def _vod_capabilities_enabled() -> bool:
    """默认开启；`TVK_VOD_CAPABILITIES=0`（兼容旧的 `TVK_4K_VARIANTS=0`）可停用。"""
    raw = os.getenv("TVK_VOD_CAPABILITIES")
    if raw is None:
        raw = os.getenv("TVK_4K_VARIANTS", "1")
    return raw.strip().lower() not in {"0", "false", "off", "no"}


#: 实测到的 em / exem 语义（差分实验，见文档 §3/§4）
EM_HINT: dict[str, str] = {
    "85.-12": "cKey 无法被服务端解密（乱码/长度不对/缺 cKey 但 encryptVer 又存在时的其它路径）",
    "85.-4":  "cKey 可解密、vid 绑定通过，但最后一层校验不过（本模块当前落点，原因未确认）",
    "85.-5":  "cKey 内某个整型参数越界（实测 GenCKey 的 x6 取 10201 时出现）",
    "85.-16": "cKey 内的 vid 与请求 vid 不一致",
    "85.-100": "请求没带 encryptVer（getvinfo 下 encryptVer 是必需的）",
    "93.2":   "encryptVer 已给但完全没有 cKey（缺参数）",
    "61.0":   "缺 vid",
    "61.1":   "内容不存在（vid 格式合法但查不到）",
    "61.4":   "vid 格式不合法",
    "0.2":    "成功",
}


def _hint(em: Any, exem: Any) -> str:
    try:
        return EM_HINT.get("%s.%s" % (int(em), int(exem)), "")
    except Exception:
        return ""


def _field(account: Any, key: str) -> Any:
    """兼容 dict / sqlite3.Row / ORM 对象 / 普通对象。"""
    if account is None:
        return None
    try:
        return account[key]           # dict、sqlite3.Row
    except Exception:
        pass
    try:
        return account.get(key)       # 别的 mapping
    except Exception:
        pass
    return getattr(account, key, None)


def _guid_for(account: Any) -> str:
    """账号自带 guid 优先；否则按账号标识派生一个稳定的 32 hex guid。"""
    if account is None:
        return DEFAULT_GUID
    g = _field(account, "guid")
    if g:
        return str(g)
    ident = ""
    for k in ("id", "uin", "user_id", "openid"):
        v = _field(account, k)
        if v:
            ident = str(v)
            break
    if not ident:
        return DEFAULT_GUID
    return hashlib.md5(("tv-vinfo:" + ident).encode("utf-8")).hexdigest()


def _cookie_for(account: Any) -> str | None:
    """从账号字典/行/对象里拼 Cookie。只接受我们自己的账号，不做任何登录动作。"""
    if not account:
        return None
    raw = _field(account, "cookies") or _field(account, "cookies_json")
    if raw:
        try:
            obj = json.loads(raw) if isinstance(raw, str) else raw
            if isinstance(obj, dict) and obj:
                return "; ".join("%s=%s" % (k, v) for k, v in obj.items())
        except Exception:
            pass
        if isinstance(raw, str):
            return raw
    # 实测（tools/login_state_matrix.py）：服务端认的登录态是 **Cookie**
    #   `vqq_vusession=<vusession>; vqq_vuserid=<vuid>`
    # 且两个缺一不可：
    #   只 vqq_vusession            → 不认（fhd 拿不到，br 掉回 127）
    #   vqq_vusession + vqq_vuserid → 认（fhd br=197、fl.fi 里 fhd.sb=1）
    # 注意：cookie 名绝不能写成 `access_token=`，那样也不认。
    # 请求参数里的 access_token/openid/pf/oauth_consumer_key（官方 c.smali 会加）
    # 单靠它们**不管用**，必须配合上面的 cookie。
    parts = []
    vs = _field(account, "vusession")
    if not vs:
        # 兼容：库里列名是 access_token，语义上就是 vusession
        vs = _field(account, "access_token")
    if vs:
        parts.append("vqq_vusession=" + str(vs))
    uid = _field(account, "vuserid") or _field(account, "vuid")
    if uid:
        parts.append("vqq_vuserid=" + str(uid))
    return "; ".join(parts) if parts else None


def build_params(
    vid: str,
    defn: str = "sd",
    *,
    platform: str = "10201",
    sdtfrom: str = "v1010",
    app_ver: str | None = None,
    guid: str = DEFAULT_GUID,
    device: int = 33,
    encrypt_ver: str = "4.2",
    ckey: str | None = None,
    charge: str = "0",
    defnswitch: str = "0",
    retry: str = "0",
    extra: dict[str, str] | None = None,
    vod_capabilities: bool = True,
) -> dict[str, str]:
    """按 `vinfo/d/j.smali:2085-2593` 的 `a(Z)` 组装 platform=10201 时的请求参数。

    必需性一栏见文档 §2：`vid/defn/platform/sdtfrom/appVer/device/encryptVer/guid/
    charge/defnswitch/otype` 是实测**影响响应**的；其余是客户端确实会带、但实测
    不改变 em 的"陪跑参数"，为了贴合真机仍然带上。
    """
    if app_ver is None:
        app_ver = settings_service.app_version()
    p: dict[str, str] = {
        # ---- 核心（实测必需）----
        "otype": "json",          # 客户端用 xml，这里用 json 便于解析
        "vid": vid,
        "defn": defn,
        "platform": str(platform),
        "sdtfrom": sdtfrom,
        "appVer": app_ver,
        "device": str(device),
        "encryptVer": str(encrypt_ver),
        "guid": guid,
        "charge": str(charge),
        "defnswitch": str(defnswitch),
        # ---- 客户端必带（j.java:229-270，官方 9.04.x）----
        "retry": str(retry),
        "ipstack": "0",
        "newnettype": "1",
        "flowid": "1",
        "viptype": "0",
        "screeninfo": "1080*1920",
        "abuserid": "",
        "dsextinfo": "",
        # ---- 设备指纹（真机取不到就用占位；实测不改变 em）----
        "qimei": "",
        "devicemodel": "",
        "osver": "",
        "manufacturer": "",
        # ---- vinfo/common/c + j.e()/a()（实测不改变 em）----
        "dtype": "3",
        "clip": "4",
        "spgzip": "1",
        "reportparams": "",
    }
    # 官方播放器完整 VOD feature profile；调用方可通过 extra 覆盖做差分实验。
    if vod_capabilities:
        p.update(vod_capability_params(defn))
    if ckey:
        p["cKey"] = ckey
    if extra:
        p.update({k: "" if v is None else str(v) for k, v in extra.items()})
    return p


def _unwrap(text: str) -> dict:
    t = (text or "").strip()
    m = re.match(r"^QZOutputJson=(.*);?$", t, re.S)
    if m:
        t = m.group(1)
    body = t.rstrip().rstrip(";").strip()
    if body.startswith("<"):
        out: dict[str, Any] = {}
        for key in ("s", "em", "exem", "msg", "code", "ip", "retry", "type"):
            mm = re.search(r"<%s>(.*?)</%s>" % (key, key), body, re.S)
            if mm:
                out[key] = mm.group(1)
        for k in ("em", "exem", "retry", "type"):
            if k in out:
                try:
                    out[k] = int(out[k])
                except Exception:
                    pass
        out["_format"] = "xml"
        return out
    try:
        return json.loads(body)
    except Exception:
        i = body.rfind("}")
        if i > 0:
            try:
                return json.loads(body[: i + 1])
            except Exception:
                pass
        return {"_raw": (text or "")[:400]}


def _defn_list(raw: dict) -> list[dict]:
    """上游 `fl.fi` 里的可选清晰度表（getvinfo 每次只回单档，档位表在这里）。"""
    fi = ((raw.get("fl") or {}).get("fi") or [])
    out = []
    for x in fi:
        out.append({
            "defn": x.get("name"),
            "br": x.get("br"),
            "cname": x.get("cname"),
            "id": x.get("id"),
            "lmt": x.get("lmt"),
            "sb": x.get("sb"),
            "drm": x.get("drm"),
            "vh": x.get("vh"),
            "fs": x.get("fs"),
            "resolution": x.get("resolution"),
            "height": x.get("height"),
            "width": x.get("width"),
            "fps": x.get("fps") or x.get("framerate"),
        })
    return out


def _playurl_for(base: str, fn: str, fvkey: str) -> str:
    """把 CDN 入口 base 拼成完整播放地址；已经带 query 的完整地址原样保留。"""
    if not base:
        return ""
    if "?" in base:
        return base
    if fn and fvkey:
        return f"{base}{fn}?vkey={fvkey}" if not base.endswith(fn) else f"{base}?vkey={fvkey}"
    return base


def _lines_for(x: dict, base: str, fn: str, fvkey: str) -> list[dict]:
    """收集一条清晰度下的全部 CDN 线路（`ul.ui[]`）。

    上游 `getinfo`/`getvinfo` 会给出 3~5 条等价入口（omex / 直连 IP / dispatch 等）。
    只取 `ui[0]` 会让客户端只能赌一条线路；实测不同线路可相差数倍。这里保留全部，
    由客户端测速后选择，并在失败时切换。
    """
    lines: list[dict] = []
    for u in ((x.get("ul") or {}).get("ui") or []):
        if not isinstance(u, dict):
            continue
        entry = str(u.get("url") or "")
        if not entry:
            continue
        lines.append({
            "url": entry,
            "playurl": _playurl_for(entry, fn, fvkey),
            "vt": u.get("vt"),
            "name": u.get("name"),
        })
    if not lines and base:
        lines.append({
            "url": base,
            "playurl": _playurl_for(base, fn, fvkey),
            "vt": x.get("vt"),
            "name": x.get("name"),
        })
    return lines


def _items(raw: dict) -> list[dict]:
    vi = ((raw.get("vl") or {}).get("vi") or [])
    dl = _defn_list(raw)
    # 上游真实响应的 vl.vi[] 通常没有 defn/cname；档位在 fl.fi[] 里，用码率 br 关联。
    # 之前直接读 x.defn 得到 None，调用方只能用「请求档」兜底，既无法确认 4K 是否
    # 真的下发，也可能把降档文件标成请求档。
    by_br = {str(t.get("br")): t for t in dl if t.get("defn") and t.get("br") is not None}
    items = []
    for x in vi:
        tier = by_br.get(str(x.get("br"))) if x.get("br") is not None else None
        actual_defn = x.get("defn") or (tier or {}).get("defn")
        cname = x.get("cname") or (tier or {}).get("cname")
        base = ""
        ui = ((x.get("ul") or {}).get("ui") or [])
        if ui:
            base = str(ui[0].get("url") or "")
        if not base:
            base = str(x.get("url") or "")
        fn = str(x.get("fn") or "")
        fvkey = str(x.get("fvkey") or "")
        lines = _lines_for(x, base, fn, fvkey)
        play = lines[0]["playurl"] if lines else (str(x.get("playurl") or "") or _playurl_for(base, fn, fvkey))
        if not lines and play:
            lines = [{"url": base, "playurl": play, "vt": x.get("vt"), "name": x.get("name")}]
        items.append({
            "vid": x.get("vid"), "fn": fn, "fvkey": fvkey, "url": base,
            "br": x.get("br"), "defn": actual_defn, "cname": cname,
            "vh": x.get("vh"), "wh": x.get("wh"), "td": x.get("td"),
            # 上游 vi.ti 是这一集的实际名称（如「庆余年第二季_01」），逐集解析时用它留档。
            "title": str(x.get("ti") or ""),
            # 上游 vi.ct 是 vkey 有效期（秒）；实测 21600=6h。用于缓存与现实有效期对齐。
            "ct": x.get("ct"), "expire_in": x.get("ct"),
            "playurl": play,
            # 全部等价 CDN 线路；客户端据此测速、并行预取与失败切换。
            "lines": lines,
        })
    # 档位表挂在每一项上（同一份）
    for it in items:
        it["defn_list"] = dl
    return items


def _ckey_for(guid: str, vid: str, platform: str, qimei: str,
              encrypt_ver: str = "4.2", app_ver: str | None = None) -> str:
    """生成 vinfo 用的 cKey（**默认纯 Python**）。

    实测（docs/19、docs/40 §5）：
      * `libckeygenerator.so:GenCKey` 的算法 = TEA 16 轮 + 自定义 base64url，
        已在 `server/ckey_pure.py` 里**纯 Python 重实现**，与 native 逐字节一致
        （`tools/verify_ckey_pure.py`：51 基准向量 + 现场对拍全过）；
        配 `encryptVer=2.0` → 服务端 `em=0` 真出流。
      * `libqimei.so:genCKey`（4.2，`--01` 前缀，约 970 字符）：默认走纯 Python
        `ckey_qimei_pure`，与 `encryptVer=4.2` 配套；原生 Unicorn 路径在修正 libc
        `strlen` 的二进制长度后也能产出被服务端接受的票据（docs/64）。

    `TVK_CKEY_IMPL=native` 可切回 Unicorn；`replica` 用同构假值。
    """
    try:
        from . import ckey as _ck

        return _ck.make_ckey(guid, vid, platform, encrypt_ver=encrypt_ver,
                             qimei=qimei, app_ver=app_ver)
    except Exception:  # noqa: BLE001
        return ""


async def getvinfo_phone(
    vid: str,
    defn: str = "sd",
    *,
    account: Any = None,
    platform: str = "10201",
    sdtfrom: str = "v1010",
    app_ver: str | None = None,
    encrypt_ver: str = "4.2",
    guid: str | None = None,
    ckey: str | None = None,
    extra: dict[str, str] | None = None,
    timeout: float = 25.0,
    raw_response: bool = False,
) -> dict[str, Any]:
    """手机端 getvinfo。返回 `{s, em, exem, items[], raw}`。

    参数
    ----
    vid        : 资源 id（正片 11 位，如 `i0032qxbi2v`）
    defn       : `sd/hd/shd/fhd/msd`（实测对 em 无影响）
    account    : 可选账号字典（`guid` / `vusession` / `vuserid` / `access_token`）；
                 只用于拼 `Cookie` 头和选 guid，不做登录
    guid       : 缺省用 account 的 guid，否则常量
    ckey       : 缺省用 `ckey_native.make_ckey_phone(...)` 现场生成
    extra      : 追加/覆盖参数（做差分实验用）

    返回
    ----
    {
      "s": "o"|"f", "em": int|str, "exem": ..., "msg": ...,
      "items": [ {vid,fn,fvkey,url,playurl,br,...} ],
      "raw": <上游原始 dict>,
      "hint": "em/exem 的实测语义（见 EM_HINT）",
      "request": {"url":..., "method":"POST", "params": {...}, "headers": {...}},
    }
    """
    guid = guid or _guid_for(account)
    if app_ver is None:
        app_ver = settings_service.app_version()
    if ckey is None:
        qimei = str((account or {}).get("qimei") or "")
        try:
            ckey = _ckey_for(guid, vid, str(platform), qimei,
                             encrypt_ver=encrypt_ver, app_ver=app_ver)
        except Exception:
            ckey = None

    # 账号自带的设备指纹必须带上：之前 build_params 的 qimei 恒为空串，
    # 导致账号即使有 qimei 也没被发送（真机不可能为空）。
    merged = dict(extra or {})
    acc_qimei = str((account or {}).get("qimei") or "").strip()
    if acc_qimei:
        merged.setdefault("qimei", acc_qimei)
    if (account or {}).get("device_model"):
        merged.setdefault("devicemodel", str(account["device_model"]))
    # 官方客户端按本机会员状态上报 viptype（NONE=0 / VIP=1 / VVIP=3）。
    # 历史实现写死 0；普通会员取流不受影响，但 SVIP 的 4K 档需要如实上报，
    # 否则上游可能按非会员/普通会员裁剪 fl.fi（docs/50、docs/23）。
    try:
        _vip_type = int(_field(account, "vip_type") or 0)
        _is_vip = int(_field(account, "is_vip") or 0)
    except (TypeError, ValueError):
        _vip_type, _is_vip = 0, 0
    merged.setdefault("viptype", "3" if _vip_type >= 2 else ("1" if _vip_type == 1 or _is_vip == 1 else "0"))
    # dsextinfo（= TPDataTransportMgr.getGlobalAccessibleNativeInfo(11)）：
    # 真实值是播放器进程内的 P2P/下载策略运行时状态，我们拿不到（见 docs/28）。
    # 实测该参数对 s/em/br/fl 无影响，所以**默认不发送**；
    # 只有显式设置 REPLICA_DSEXTINFO 才注入（off/未设置 → None → 什么都不做）。
    try:
        from .dsext import resolve_dsextinfo

        _dsext = resolve_dsextinfo(account)
        if _dsext is not None:
            merged.setdefault("dsextinfo", _dsext)
    except Exception:
        pass
    headers = {
        "User-Agent": UA_APP,
        "Accept-Encoding": "gzip",
        "Accept": "*/*",
        "Host": "vv.video.qq.com",
    }
    cookie = _cookie_for(account)
    if cookie:
        headers["Cookie"] = cookie

    async def send(overrides: dict[str, str] | None = None) -> dict[str, Any]:
        """按给定参数发一次上游 getvinfo，并归一化成 out 结构。"""
        vod_enabled = _vod_capabilities_enabled()
        effective = dict(merged)
        if overrides:
            effective.update(overrides)
        params = build_params(vid, defn, platform=platform, sdtfrom=sdtfrom,
                              app_ver=app_ver, guid=guid, encrypt_ver=encrypt_ver,
                              ckey=ckey, extra=effective or None,
                              vod_capabilities=vod_enabled)
        # 官方就是 POST + form-urlencoded body（不是 query！）
        async with upstream.async_client(timeout=timeout, follow_redirects=True) as client:
            resp = await client.post(HOST, data=params, headers=headers)
        raw = _unwrap(resp.text)
        out = {
            "s": raw.get("s"),
            "em": raw.get("em"),
            "exem": raw.get("exem"),
            "msg": raw.get("msg"),
            "code": raw.get("code"),
            "items": _items(raw),
            "defn_list": _defn_list(raw),
            "hint": _hint(raw.get("em"), raw.get("exem")),
            "raw": raw,
            "request": {
                "url": HOST, "method": "POST",
                "params": {k: v for k, v in params.items() if k != "cKey"},
                "ckey_len": len(ckey or ""),
                "headers": {k: v for k, v in headers.items() if k != "Cookie"},
                "has_cookie": bool(cookie),
            },
            "http_status": resp.status_code,
        }
        if raw_response:
            out["raw_text"] = resp.text
        return out

    # 官方能力参数随首次请求一次带齐，不再对同一档发猜测性的多次重试。
    return await send()


def _exact_defn(res: dict[str, Any], defn: str) -> bool:
    """本次响应是否真的下发了请求档（且带直链）。"""
    if str(res.get("s")) != "o":
        return False
    for item in res.get("items") or []:
        if str(item.get("defn") or "").lower() == defn and item.get("playurl"):
            return True
    return False


async def ckey_oracle(
    vid: str,
    ckey: str | None,
    *,
    platform: str = "10201",
    encrypt_ver: str = "2.0",
    timeout: float = 20.0,
) -> dict[str, Any]:
    """**cKey 判定器**（本轮还原出来的关键工具）。

    `getinfo` 在匿名 + 不带 `encryptVer` 时是 em=0；一旦带上 `encryptVer` 就进入
    "加密请求"分支，于是：

        em=93.exem=2   → 完全没给 cKey（缺参数）
        em=85.exem=-12 → cKey 解不开
        em=85.exem=-16 → cKey 里的 vid 与请求 vid 不一致
        em=85.exem=-4  → 解密/vid 都过，最后一层校验不过

    所以这个接口能把"cKey 到底算对没算对"变成可观测的量，比拿 getvinfo 看 em=85
    敏感得多（getvinfo 下几乎永远是 85）。
    """
    params = {
        "otype": "json", "vids": vid, "defn": "sd", "platform": str(platform),
        "sdtfrom": "v1010", "appVer": settings_service.app_version(), "device": "33",
        "guid": DEFAULT_GUID, "ipstack": "0", "spport": "1", "spgzip": "1",
        "charge": "0", "defnswitch": "1", "encryptVer": str(encrypt_ver),
    }
    if ckey:
        params["cKey"] = ckey
    async with upstream.async_client(timeout=timeout, follow_redirects=True) as client:
        r = await client.post("https://vv.video.qq.com/getinfo", data=params,
                              headers={"User-Agent": UA_APP})
    raw = _unwrap(r.text)
    return {
        "s": raw.get("s"), "em": raw.get("em"), "exem": raw.get("exem"),
        "hint": _hint(raw.get("em"), raw.get("exem")),
        "vi_count": len(_items(raw)),
        "raw": raw,
    }
