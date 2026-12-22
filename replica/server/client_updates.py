"""Client-specific release configuration and numeric version comparison."""
from __future__ import annotations

import re
from urllib.parse import urlsplit

from . import db, membership

CLIENT_TYPES = {"android": "Android 手机", "tv": "Android TV", "ios": "iOS",
                "windows": "Windows", "macos": "macOS", "linux": "Linux", "web": "Web"}
ALIASES = {"android_tv": "tv", "androidtv": "tv", "pc": "windows", "win": "windows",
           "win32": "windows", "mac": "macos", "osx": "macos"}
VERSION = re.compile(r"[vV]?([0-9]+(?:[.][0-9]+){0,3})(?:-([0-9A-Za-z-]+(?:[.][0-9A-Za-z-]+)*))?(?:[+]([0-9]+))?")
FIELDS = {"latest_version", "latest_version_code", "update_url", "release_notes", "enabled"}


def client_type(value) -> str:
    value = membership.text(value, "客户端类型", 32, True).lower()
    value = ALIASES.get(value, value)
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", value):
        raise ValueError("客户端类型须为小写字母开头的字母、数字、下划线或短横线")
    return value


def parse_version(value):
    value = membership.text(value, "版本号", 80, True)
    match = VERSION.fullmatch(value)
    if not match:
        raise ValueError("版本号格式无效，例如 1.2.3、1.2.3+18 或 1.2.3-rc.1")
    release, prerelease, build = match.groups()
    parts = tuple(int(part) for part in release.split("."))
    # Stable versions sort after prereleases; numeric prerelease IDs sort before text.
    pre = (1,) if prerelease is None else (0, tuple(
        (0, int(part)) if part.isdigit() else (1, part) for part in prerelease.split(".")))
    return (parts + (0,) * (4 - len(parts)), pre), int(build) if build else None


def _public(row):
    result = dict(row)
    result["enabled"] = bool(result["enabled"])
    result["client_name"] = CLIENT_TYPES.get(result["client_type"], result["client_type"])
    return result


def list_updates() -> list[dict]:
    return [_public(row) for row in db.rows("SELECT * FROM client_updates ORDER BY client_type")]


def save(kind, fields: dict) -> dict:
    kind = client_type(kind)
    if set(fields) - FIELDS:
        raise ValueError("未知客户端更新设置项：" + "、".join(sorted(set(fields) - FIELDS)))
    with db.cursor() as cur:
        cur.execute("BEGIN IMMEDIATE")
        old = cur.execute("SELECT * FROM client_updates WHERE client_type=?", (kind,)).fetchone()
        values = {**(dict(old) if old else {"latest_version": "", "latest_version_code": 0,
                  "update_url": "", "release_notes": "", "enabled": 1}), **fields}
        values["latest_version"] = membership.text(values["latest_version"], "最新版本", 80)
        embedded_build = None
        if values["latest_version"]:
            _, embedded_build = parse_version(values["latest_version"])
            if embedded_build is not None and "latest_version_code" not in fields:
                values["latest_version_code"] = embedded_build
        values["latest_version_code"] = membership.integer(values["latest_version_code"], "最新构建号", 0, 2147483647)
        values["enabled"] = membership.integer(int(values["enabled"]) if isinstance(values["enabled"], bool) else values["enabled"], "更新检测开关", 0, 1)
        values["release_notes"] = membership.text(values["release_notes"], "更新说明", 5000)
        values["update_url"] = membership.text(values["update_url"], "更新地址", 2000)
        if values["update_url"]:
            parsed = urlsplit(values["update_url"])
            if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password
                    or any(char.isspace() or ord(char) < 32 for char in values["update_url"])):
                raise ValueError("更新地址须为有效的 HTTP(S) 下载地址或商店页面")
            _ = parsed.port  # Validate malformed ports as well.
        if values["enabled"] and (not values["latest_version"] or not values["update_url"]):
            raise ValueError("开启更新检测时必须填写最新版本和更新地址")
        if embedded_build is not None:
            if values["latest_version_code"] not in (0, embedded_build):
                raise ValueError("最新构建号须与版本号中 + 后的构建号一致")
            values["latest_version_code"] = embedded_build
        cur.execute("INSERT INTO client_updates(client_type,latest_version,latest_version_code,update_url,release_notes,enabled,updated_at) "
                    "VALUES(?,?,?,?,?,?,?) ON CONFLICT(client_type) DO UPDATE SET latest_version=excluded.latest_version,"
                    "latest_version_code=excluded.latest_version_code,update_url=excluded.update_url,"
                    "release_notes=excluded.release_notes,enabled=excluded.enabled,updated_at=excluded.updated_at",
                    (kind, values["latest_version"], values["latest_version_code"], values["update_url"],
                     values["release_notes"], values["enabled"], db.now()))
        return _public(cur.execute("SELECT * FROM client_updates WHERE client_type=?", (kind,)).fetchone())


def delete(kind) -> None:
    db.execute("DELETE FROM client_updates WHERE client_type=?", (client_type(kind),))


def check(kind, version, version_code=None) -> dict:
    kind = client_type(kind)
    current, embedded_build = parse_version(version)
    build = membership.integer(version_code, "当前构建号", 0, 2147483647) if version_code not in (None, "") else embedded_build
    if build is not None and embedded_build is not None and build != embedded_build:
        raise ValueError("当前构建号须与版本号中 + 后的构建号一致")
    row = db.row("SELECT * FROM client_updates WHERE client_type=?", (kind,))
    result = {"client_type": kind, "current_version": version.strip(), "current_version_code": build,
              "enabled": bool(row and row["enabled"]), "update_available": False,
              "latest_version": "", "latest_version_code": 0, "update_url": "", "release_notes": "",
              "updated_at": None}
    if not result["enabled"]:
        return result
    latest, embedded_latest = parse_version(row["latest_version"])
    latest_build = row["latest_version_code"] or embedded_latest or 0
    result.update({key: row[key] for key in ("latest_version", "update_url", "release_notes", "updated_at")})
    result["latest_version_code"] = latest_build
    result["update_available"] = current < latest or (current == latest and build is not None and latest_build > build)
    return result
