"""把网关的归一化结构渲染成 TV 端 `getvinfo` 的 XML 格式。

TV 客户端（`TVKCGIVideoInfoBuilder`）与手机端不同：
  * 请求带 `otype=xml`（`smalitv3/.../vinfo/vod/b.smali:1784`）；
  * 响应用 XML 解析，节点为 `vl/vi/ul/ui/url/fn/fvkey/...`、`fl/fi`；
  * 播放地址由 `ul.ui.url + fn + "?vkey=" + fvkey` 拼出（`wd/i.smali`）。

网关内部统一用 JSON 归一化结构；本模块负责转成 TV 可解析的 XML。
"""
from __future__ import annotations

import time
from typing import Any
from urllib.parse import urlsplit, urlunsplit
from xml.sax.saxutils import escape

from .config import STREAM_URL_TTL


def _esc(v: Any) -> str:
    return escape("" if v is None else str(v))


def _base(url: str, fn: str) -> str:
    """从完整直链/基址里取出 `ul.ui.url`（去掉 fn 与 query）。"""
    sp = urlsplit(str(url or ""))
    path = sp.path or ""
    if fn and path.endswith("/" + fn):
        path = path[: -(len(fn) + 1)]
    if path and not path.endswith("/"):
        path += "/"
    if not path:
        path = "/"
    return urlunsplit((sp.scheme, sp.netloc, path, "", ""))


def _defn_rows(data: dict) -> list[dict[str, Any]]:
    urls = data.get("urls") or []
    dl = data.get("defn_list") or []
    if dl:
        return [dict(x) for x in dl if isinstance(x, dict)]
    return [
        {
            "defn": u.get("defn"),
            "name": u.get("defn"),
            "label": u.get("label"),
            "cname": u.get("label"),
            "br": u.get("br"),
            "vh": u.get("fh") or u.get("vh"),
            "resolution": "",
            "lmt": 0,
            "sb": 1,
            "drm": 0,
            "fs": 0,
        }
        for u in urls
        if isinstance(u, dict)
    ]


def build(data: dict[str, Any]) -> str:
    """归一化 data → TV 可解析的 XML 字符串。"""
    urls = [u for u in (data.get("urls") or []) if isinstance(u, dict)]
    expire = int(data.get("expire_in") or STREAM_URL_TTL)
    vid = data.get("vid") or ""
    cid = data.get("cid") or ""
    title = data.get("title") or ""
    duration = data.get("duration") or 0
    td = duration if duration else (urls[0].get("td") if urls else 0) or 0

    out: list[str] = []
    out.append('<?xml version="1.0" encoding="utf-8" standalone="no" ?>')
    out.append("<root>")
    out.append(f"<s>o</s><em>0</em><exem>0</exem>")
    out.append(f"<preview>{_esc(data.get('preview') or 0)}</preview>")
    out.append(f"<tm>{int(time.time())}</tm>")
    out.append(f"<vid>{_esc(vid)}</vid><cid>{_esc(cid)}</cid><ti>{_esc(title)}</ti><td>{_esc(td)}</td>")

    # 清晰度阶梯
    rows = _defn_rows(data)
    out.append(f"<fl><cnt>{len(rows)}</cnt>")
    for i, row in enumerate(rows):
        defn = row.get("defn") or row.get("name") or ""
        out.append(
            "<fi>"
            f"<id>{_esc(row.get('id') if row.get('id') is not None else i + 1)}</id>"
            f"<name>{_esc(defn)}</name>"
            f"<formatdefn>{_esc(defn)}</formatdefn>"
            f"<cname>{_esc(row.get('cname') or row.get('label') or defn)}</cname>"
            f"<sname>{_esc(row.get('cname') or row.get('label') or defn)}</sname>"
            f"<resolution>{_esc(row.get('resolution') or '')}</resolution>"
            f"<br>{_esc(row.get('br') or 0)}</br>"
            f"<lmt>{_esc(row.get('lmt') or 0)}</lmt>"
            f"<sb>{_esc(row.get('sb') if row.get('sb') is not None else 1)}</sb>"
            f"<drm>{_esc(row.get('drm') or 0)}</drm>"
            f"<vh>{_esc(row.get('vh') or 0)}</vh>"
            f"<width>{_esc((row.get('vh') or 0) and int(int(row.get('vh')) * 16 / 9))}</width>"
            f"<height>{_esc(row.get('vh') or 0)}</height>"
            f"<fs>{_esc(row.get('fs') or 0)}</fs>"
            "</fi>"
        )
    out.append("</fl>")

    # 单档 vi：电视端会按 defn 选择；我们给出当前实际档位
    chosen_defn = data.get("defn") or (urls[0].get("defn") if urls else "")
    chosen = next((u for u in urls if u.get("defn") == chosen_defn), urls[0] if urls else {})
    fn = str(chosen.get("fn") or "")
    fvkey = str(chosen.get("vkey") or "")
    base = _base(chosen.get("url") or "", fn)
    vh = chosen.get("fh") or chosen.get("vh") or 0
    vw = int(int(vh) * 16 / 9) if vh else 0
    out.append("<vl><cnt>1</cnt><vi>")
    out.append(f"<enc>0</enc><drm>0</drm><sig></sig><ch>0</ch><lnk>{_esc(vid)}</lnk>")
    out.append(f"<ct>{expire}</ct><fvkey>{_esc(fvkey)}</fvkey><keyid></keyid><st>2</st>")
    out.append("<cl><fc>0</fc><keyid></keyid><c>0</c></cl>")
    out.append(f"<td>{_esc(chosen.get('td') or td)}</td><type>92</type><vid>{_esc(vid)}</vid>")
    out.append(f"<fn>{_esc(fn)}</fn><fps>25.0</fps><fs>0</fs><vr>0</vr><vst>2</vst>")
    out.append(f"<vh>{_esc(vh)}</vh><vw>{_esc(vw)}</vw><cached>1</cached><cid>{_esc(cid)}</cid>")
    out.append(f"<ti>{_esc(title)}</ti><br>{_esc(chosen.get('br') or 0)}</br>")
    out.append(f"<defn>{_esc(chosen.get('defn') or chosen_defn)}</defn>")
    out.append(f"<cname>{_esc(chosen.get('label') or '')}</cname>")
    out.append(f"<ul><ui><url>{_esc(base)}</url></ui></ul>")
    out.append("</vi></vl>")
    out.append("<sfl><cnt>0</cnt></sfl>")
    out.append("</root>")
    return "".join(out)
