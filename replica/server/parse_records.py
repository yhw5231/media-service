"""解析记录（parse_records）的结果提取、链接留档与保留期清理。

后台「解析记录」页需要展示剧集名称和本次解析出的播放地址，同时记录默认只保留
30 天。这里集中处理三件事，避免各个解析入口各写一份：

* ``inspect_result`` —— 从各入口的响应结构（parse/*、gateway/*、官方 getvinfo /
  getinfo、play/vkey）中提取剧集名称和真实可用的地址链接；
* ``with_links`` —— 把数据库行里的 ``links_json`` 还原成 API 可直接返回的结构；
* ``purge_expired`` —— 按 ``parse_record_retention_days``（默认 30 天）清理超期记录。
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
import xml.etree.ElementTree as ET
from typing import Any

from . import db, settings_service

RETENTION_SETTING = "parse_record_retention_days"
DEFAULT_RETENTION_DAYS = 30
SECONDS_PER_DAY = 86400

#: 单条记录最多留档的链接数（真实响应通常只有 1~20 条，这里只防异常膨胀）。
MAX_LINKS_PER_RECORD = 100
#: 只接受带协议的地址，避免把上游的占位说明当成链接展示。
_URL_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://\S+$")


# ---------------------------------------------------------------------------
# 保留期
# ---------------------------------------------------------------------------
def retention_days() -> int:
    """当前生效的解析记录保留天数（系统设置，默认 30 天）。"""
    try:
        return max(1, int(settings_service.get(RETENTION_SETTING)))
    except (sqlite3.Error, TypeError, ValueError):
        return DEFAULT_RETENTION_DAYS


def purge_expired(*, now: int | None = None, days: int | None = None) -> int:
    """删除超过保留期的解析记录，返回删除条数。

    记录默认保留 30 天；``created_at`` 早于（或正好到）截止时间的记录视为过期。
    清理失败不能影响解析业务，因此数据库异常时返回 0。
    """
    try:
        span = retention_days() if days is None else max(1, int(days))
        cutoff = int(time.time() if now is None else now) - span * SECONDS_PER_DAY
        with db.cursor() as cur:
            cur.execute("DELETE FROM parse_records WHERE created_at <= ?", (cutoff,))
            return max(0, int(cur.rowcount or 0))
    except (sqlite3.Error, TypeError, ValueError):
        return 0


# ---------------------------------------------------------------------------
# 响应解析
# ---------------------------------------------------------------------------
def _text(value: Any, limit: int = 0) -> str:
    if value is None or isinstance(value, (dict, list, tuple, set)):
        return ""
    text = str(value).strip()
    return text[:limit] if limit and len(text) > limit else text


def _items(value: Any) -> list:
    """XML 转出来的单节点可能是 dict/str，多节点才是 list；统一成列表遍历。"""
    if isinstance(value, list):
        return value
    if isinstance(value, (dict, str)):
        return [value]
    return []


def _clean_links(raw: Any) -> list[dict[str, str]]:
    """校验并去重链接列表，返回 ``[{defn, label, url}]``。"""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw) if raw.strip() else []
        except (ValueError, TypeError):
            return []
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[dict[str, str]] = []
    seen: dict[str, dict[str, str]] = {}
    for item in raw:
        if isinstance(item, str):
            item = {"url": item}
        if not isinstance(item, dict):
            continue
        url = _text(item.get("url")).replace("\r", "").replace("\n", "")
        if not url or not _URL_RE.match(url):
            continue
        defn = _text(item.get("defn"), 32)
        label = _text(item.get("label"), 120)
        existing = seen.get(url)
        if existing is not None:
            # 同一地址可能在多个列表中重复出现；补全先出现的条目缺少的档位/标签。
            if not existing["defn"] and defn:
                existing["defn"] = defn
            if not existing["label"] and label:
                existing["label"] = label
            continue
        if len(out) >= MAX_LINKS_PER_RECORD:
            break
        entry = {"defn": defn, "label": label, "url": url}
        seen[url] = entry
        out.append(entry)
    return out


class _Collector:
    def __init__(self) -> None:
        self.raw: list[dict[str, Any]] = []

    def add(self, url: Any, defn: Any = "", label: Any = "") -> None:
        u = _text(url).replace("\r", "").replace("\n", "")
        if not u or not _URL_RE.match(u):
            return
        self.raw.append({"url": u, "defn": _text(defn, 32), "label": _text(label, 120)})

    def tiers(self, rows: Any) -> None:
        """收集档位列表里的可用直链（playurls / qualities / urls / all_defns…）。"""
        for item in _items(rows):
            if not isinstance(item, dict):
                continue
            if item.get("available") is False:
                continue
            url = first_text(item, "url", "playurl", "playUrl", "src")
            if not url:
                continue
            self.add(
                url,
                first_text(item, "defn", "definition", "name", "defnname"),
                first_text(item, "label", "defnname", "cname", "sname", "resolution"),
            )

    def links(self) -> list[dict[str, str]]:
        return _clean_links(self.raw)


def first_text(mapping: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = _text(mapping.get(key))
        if value:
            return value
    return ""


def _join_playurl(base: str, fn: str, fvkey: str) -> str:
    """把上游拆开的 base / fn / fvkey 还原成完整播放地址。"""
    base = _text(base)
    if not base:
        return ""
    if "?" in base:
        return base
    fn = _text(fn)
    fvkey = _text(fvkey)
    if fn and fvkey:
        if base.endswith(fn):
            return f"{base}?vkey={fvkey}"
        return f"{base.rstrip('/')}/{fn}?vkey={fvkey}"
    return base


def _ul_base(vi: dict[str, Any]) -> str:
    """TV XML：``vl.vi.ul.ui[].url`` 是 CDN 基址。"""
    ul = vi.get("ul")
    if isinstance(ul, dict):
        for entry in _items(ul.get("ui")):
            if isinstance(entry, dict):
                base = _text(entry.get("url"))
                if base:
                    return base
    return ""


def _official_links(result: dict[str, Any], collector: _Collector) -> str:
    """官方 getvinfo / getinfo / batchvinfo 结构：``vl.vi[]``。"""
    title = ""
    vl = result.get("vl")
    if not isinstance(vl, dict):
        return title
    for vi in _items(vl.get("vi")):
        if not isinstance(vi, dict):
            continue
        title = title or first_text(vi, "ti", "title")
        defn = first_text(vi, "defn", "definition", "name")
        label = first_text(vi, "cname", "label", "defnname")
        playurl = first_text(vi, "playurl", "playUrl")
        if not playurl:
            raw_url = first_text(vi, "url")
            # 原始上游的 vi.url 通常只是基址，需要 fn + fvkey 才算完整地址；
            # 复刻端官方结构里 url 本身已是完整地址。
            if raw_url and ("?" in raw_url or not (vi.get("fn") or vi.get("fvkey"))):
                playurl = raw_url
            else:
                playurl = _join_playurl(_ul_base(vi) or raw_url, first_text(vi, "fn"), first_text(vi, "fvkey"))
        collector.add(playurl, defn, label)
    return title


def inspect_result(result: Any) -> tuple[str, list[dict[str, str]]]:
    """从一次解析/取流的结果对象中提取 ``(剧集名称, 地址链接)``。

    兼容：
    * ``/api/v1/parse/*``：``media.title`` + ``playurls`` / ``qualities``；
    * ``/api/v1/gateway/*``：``data.title`` + ``data.urls`` / ``playurl`` / ``all_defns``；
    * 官方 ``getvinfo`` / ``getinfo``：``vl.vi[]``（含 XML 还原后的结构）；
    * ``/api/v1/play/vkey``：顶层 ``playurl``。
    """
    if not isinstance(result, dict):
        return "", []
    collector = _Collector()
    title = ""

    media = result.get("media")
    if isinstance(media, dict):
        title = title or first_text(media, "title", "ti")

    data = result.get("data")
    if isinstance(data, dict):
        title = title or first_text(data, "title", "ti")
        for key in ("urls", "playurls", "qualities", "all_defns"):
            collector.tiers(data.get(key))
        collector.add(
            first_text(data, "playurl", "playUrl"),
            first_text(data, "served_defn", "defn", "definition"),
            first_text(data, "defn_label", "defnname", "cname"),
        )
        alternatives = data.get("alternatives")
        if isinstance(alternatives, list):
            collector.tiers(alternatives)

    title = title or first_text(result, "title", "ti")
    for key in ("playurls", "qualities", "all_defns", "urls", "alternatives"):
        collector.tiers(result.get(key))
    collector.add(
        first_text(result, "playurl", "playUrl"),
        first_text(result, "served_defn", "defn", "definition"),
        first_text(result, "defn_label", "defnname", "cname"),
    )
    # 注意不能写成 `title = title or _official_links(...)`：官方结构的链接也在该函数里收集，
    # 顶层已有 ti/title 时短路会让 vl.vi 的地址全部漏掉。
    official_title = _official_links(result, collector)
    title = title or official_title
    return title, collector.links()


def encode_links(links: list[dict[str, str]]) -> str:
    return json.dumps(_clean_links(links), ensure_ascii=False, separators=(",", ":"))


def with_links(row: dict[str, Any]) -> dict[str, Any]:
    """数据库行 → API 行：额外给出结构化 ``links`` 与纯地址 ``urls``。"""
    item = dict(row)
    links = _clean_links(item.get("links_json") or "")
    item["links"] = links
    item["urls"] = [link["url"] for link in links]
    return item


# ---------------------------------------------------------------------------
# 原始响应解码（XML / QZOutputJson）
# ---------------------------------------------------------------------------
def _xml_node(element: ET.Element) -> Any:
    children = list(element)
    if not children:
        return (element.text or "").strip()
    node: dict[str, Any] = {}
    for child in children:
        value = _xml_node(child)
        if child.tag in node:
            current = node[child.tag]
            if isinstance(current, list):
                current.append(value)
            else:
                node[child.tag] = [current, value]
        else:
            node[child.tag] = value
    return node


def decode_raw(raw: bytes | str | None, fallback: Any = None) -> Any:
    """把中间件读到的原始响应还原成可检查的结构；无法识别时原样返回 fallback。"""
    if not raw:
        return fallback
    try:
        text = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
    except Exception:  # noqa: BLE001
        return fallback
    text = text.strip()
    if not text:
        return fallback
    if text.startswith("QZOutputJson"):
        text = text.split("=", 1)[1].strip().rstrip(";").strip()
    if text.startswith("<"):
        try:
            parsed = _xml_node(ET.fromstring(text))
        except ET.ParseError:
            return fallback
        return parsed if isinstance(parsed, dict) else fallback
    if isinstance(raw, (bytes, bytearray)):
        try:
            parsed = json.loads(text)
        except (ValueError, TypeError):
            return fallback
        return parsed if isinstance(parsed, (dict, list)) else fallback
    return fallback
