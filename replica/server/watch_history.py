"""Account-scoped, bounded history with delta reads and idempotent writes.

The cursor describes a snapshot, not a wall clock. A retained-ID manifest makes
deletions/evictions exact without downloading unchanged metadata. Small bounded
tombstones prevent delayed offline writes from resurrecting removed records.
"""
from __future__ import annotations

import re

from . import library_store, settings_service

MAX_CHANGES = 32
MAX_BODY_BYTES = 256 * 1024
MAX_TIME = 31 * 86400 * 1000
_ID = re.compile(r"[A-Za-z0-9_.:-]{1,160}\Z")
_CURSOR = re.compile(r"[a-f0-9]{32}:[0-9]{1,19}:[0-9]{1,4}\Z")
_TEXT = {"cid": 160, "title": 300, "episode": 200, "cover": 2048,
         "cover_vertical": 2048, "cover_landscape": 2048, "year": 40,
         "source": 100, "availability": 20}
_FIELDS = set(_TEXT) | {"vid", "clip", "position", "duration", "completed", "schemaVersion", "playDevice"}


def _integer(value, name: str, low: int = 0, high: int = 2**53 - 1) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name} 必须是 {low}–{high} 范围内的整数")
    return value


def validate_changes(raw, *, favorites=False) -> list[dict]:
    id_field = "key" if favorites else "vid"
    allowed = {"op", id_field, "at", "mutation", "record", "through"}
    if not favorites:
        allowed.add("cid")
    if not isinstance(raw, list) or len(raw) > MAX_CHANGES:
        raise ValueError(f"changes 必须是最多 {MAX_CHANGES} 项的数组")
    changes = []
    for item in raw:
        if not isinstance(item, dict) or set(item) - allowed:
            raise ValueError("观看记录变更格式无效")
        op, mutation = item.get("op"), item.get("mutation")
        if op not in ("put", "delete", "clear") or not isinstance(mutation, str) or not _ID.fullmatch(mutation):
            raise ValueError("op / mutation 无效")
        change = {"op": op, "mutation": mutation, "at": _integer(item.get("at"), "at", 1)}
        if "through" in item:
            cursor = item["through"]
            if op == "put" or not isinstance(cursor, str) or not _CURSOR.fullmatch(cursor):
                raise ValueError("through 必须是删除确认时的同步游标")
            change["through"] = cursor
        if op == "clear":
            if set(item) - {"op", "at", "mutation", "through"}:
                raise ValueError("clear 不接受 vid / record")
            changes.append(change)
            continue
        vid = item.get(id_field)
        if not isinstance(vid, str) or not _ID.fullmatch(vid[2:] if favorites else vid):
            raise ValueError(f"{id_field} 无效")
        if favorites and not vid.startswith(("c:", "v:")):
            raise ValueError("key 无效")
        if "cid" in item:
            if op != "delete" or not isinstance(item["cid"], str) or len(item["cid"]) > 160:
                raise ValueError("cid 无效")
            change["cid"] = item["cid"]
        change[id_field] = vid
        if op == "put":
            record = item.get("record")
            fields = (set(_TEXT) - {"episode"}) | {"vid"} if favorites else _FIELDS
            if not isinstance(record, dict) or set(record) - fields:
                raise ValueError("record 包含未知字段")
            if favorites:
                vid = record.get("vid", "")
                if not isinstance(vid, str) or (vid and not _ID.fullmatch(vid)):
                    raise ValueError("收藏 vid 无效")
            clean = {"vid": vid, "schemaVersion": 1 if favorites else 2}
            if "vid" in record and record["vid"] != vid:
                raise ValueError("record.vid 与 vid 不一致")
            for key, length in _TEXT.items():
                value = record.get(key, "")
                if not isinstance(value, str) or len(value) > length:
                    raise ValueError(f"{key} 必须是不超过 {length} 字的文本")
                if value:
                    clean[key] = value
            if not clean.get("title", "").strip():
                raise ValueError("title 不能为空")
            if favorites:
                if library_store.content_key(clean, vid) != change["key"]:
                    raise ValueError("收藏标识与内容不一致")
                change["record"] = clean
                changes.append(change)
                continue
            if "playDevice" in record:
                if record["playDevice"] not in ("phone", "tv", "desktop"):
                    raise ValueError("playDevice 必须为 phone、tv 或 desktop")
                clean["playDevice"] = record["playDevice"]
            for key in ("clip", "completed"):
                if key in record and type(record[key]) is not bool:
                    raise ValueError(f"{key} 必须是布尔值")
            clean["clip"] = record.get("clip", False)
            clean["duration"] = _integer(record.get("duration", 0), "duration", 0, MAX_TIME)
            position = _integer(record.get("position"), "position", 0, MAX_TIME)
            duration = clean["duration"]
            clean["position"] = min(position, duration) if duration else position
            clean["completed"] = duration > 0 and clean["position"] >= duration - min(duration * .05, 5000)
            change["record"] = clean
        elif "record" in item:
            raise ValueError("delete 不接受 record")
        changes.append(change)
    return changes


def sync(user_id: int, since: str = "", changes: list[dict] | None = None, *, favorites=False) -> dict:
    limit = 500 if favorites else int(settings_service.get("app_history_limit"))
    return library_store.sync(user_id, since, changes or [], limit, favorites=favorites)
