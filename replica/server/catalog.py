"""片库与播放地址构造 —— 复刻 `https://vv.video.qq.com/getvinfo` 的响应结构。

原客户端 getvinfo 响应（otype=json）关键结构（逆向自 TVKVodInfoParser）：

    {
      "s": "o",                       # 状态：o=成功
      "msg": "",
      "em": 0,
      "flowid": "...",
      "vl": {                          # video list
        "vi": [                        # 每个清晰度一项
          {
            "vid":   "mzc00200xxxx",
            "fn":    "mzc00200xxxx.p4.pdl.m3u8",   # 文件名
            "fvkey": "ABCDEF...",                  # 播放票据
            "url":   "https://cdn.../xxx.p4.pdl.m3u8",  # 不含 vkey 的基址
            "br":    2000,                         # 码率 kbps
            "st":    1,                            # 存储类型
            "ti":    ..., "td": ...,               # 分片时长/数量
            "vh":    1080, "wh": 1920,             # 高/宽
            "cl":    {"fc":0,"keyid":...,"c":"0"}, # 加密信息（drm 时非空）
            "drm":   0,
            "cname": "超清 1080P",
            "ct":    2,
            "defn":  "shd"
          }
        ]
      },
      "sfl": {...},                    # 字幕
      "defn": "shd",
      "defnlist": [...],
      "suggest_defn": "shd",
      "svrtick": 1234,
      "preview": 0,
      "spt": {...}
    }

最终播放地址（TVKVodInfoPlayUrlBuilder）：
    url + "?vkey=" + fvkey + "&br=" + br + "&fmt=" + fmt + "&sdtfrom=" + sdtfrom
"""
from __future__ import annotations

from typing import Any

from . import db
from .config import DEFINITIONS

__all__ = ["DEFINITIONS", "get_catalog_item", "media_payload"]


def get_catalog_item(vid: str) -> dict | None:
    """按 vid 读 catalog 表里的元数据（标题/分类/年份/时长/vip_only）。

    未收录返回 None —— 真实取流不依赖片库，片库只用于展示标题与会员属性判定。
    """
    return db.row("SELECT * FROM catalog WHERE vid=?", (vid,))


def media_payload(vid: str, defn: str, cid: str) -> dict[str, Any]:
    """解析接口返回的媒体元信息（不含直链）。"""
    item = get_catalog_item(vid) or {}
    return {
        "vid": vid,
        "cid": cid or item.get("cid", ""),
        "title": item.get("title") or f"视频 {vid}",
        "category": item.get("category", ""),
        "year": item.get("year", 0),
        "episode": item.get("episode", 1),
        "duration": item.get("duration", 0),
        "tags": item.get("tags", ""),
        "cover": item.get("cover", ""),
        "defn": defn,
    }
