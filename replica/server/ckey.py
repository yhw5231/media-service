"""cKey generation facade. This Python repository uses pure Python only.

No environment variable selects another backend and no native library,
Unicorn emulator or subprocess is loaded by this module.
"""

from __future__ import annotations

import os
from typing import Any

from .config import CKEY_VERSION, PLATFORM_ANDROID


#: 最近一次实际使用的后端（"python" / "native"），供日志与网关回显
LAST_BACKEND = ""


def impl() -> str:
    """Always pure Python; backend-selection environment variables are ignored."""
    return "python"


def available() -> bool:
    return True


def ck_version() -> str:
    return CKEY_VERSION


def ck_version_phone() -> str:
    return CKEY_VERSION


def _pure():
    from . import ckey_pure

    return ckey_pure




def make_ckey_phone(guid: str, vid: str = "", platform: str = PLATFORM_ANDROID,
                    ts: int | None = None, encrypt_ver: str = "5.1",
                    uin: str = "", **kw: Any) -> str:
    """Generate a phone cKey using pure Python only."""
    global LAST_BACKEND
    try:
        key = _pure().make_ckey_phone(guid, vid, platform, ts=ts,
                                     encrypt_ver=encrypt_ver, **kw)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"cKey 生成失败：python: {exc!r}") from exc
    if key:
        LAST_BACKEND = "python"
        return key
    raise RuntimeError("cKey 生成失败：python: 空结果")


def make_ckey_tv(guid: str, vid: str = "", platform: str = PLATFORM_ANDROID,
                 ts: int | None = None, encrypt_ver: str = "4.2",
                 uin: str = "", **kw: Any) -> str:
    """Generate a TV cKey using pure Python only."""
    global LAST_BACKEND
    try:
        key = _pure().make_ckey_tv(guid, vid, platform, ts=ts,
                                  encrypt_ver=encrypt_ver, **kw)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"TV cKey 生成失败：python: {exc!r}") from exc
    if key:
        LAST_BACKEND = "python"
        return key
    raise RuntimeError("TV cKey 生成失败：python: 空结果")


def info() -> dict[str, Any]:
    return {
        "impl": impl(),
        "last_backend": LAST_BACKEND,
        "version": CKEY_VERSION,
        "env": ENV_KEY,
    }


# ---------------------------------------------------------------------------
# 4.2 腿（`libqimei.so:genCKey`）——默认encryptVer，纯 Python
# ---------------------------------------------------------------------------
#: 与 APK 一致的默认 encryptVer（`TVKMediaPlayerConfig$PlayerConfig.smali:403` = 0x42）
DEFAULT_ENCRYPT_VER = "4.2"

#: 5.1 腿需要"第三种 cKey 变体"，本仓库任何产物都被服务端拒绝（见 docs/40 §5.4）
UNAVAILABLE_VER = {"5.1"}

#: 4.2 生成所需的"环境上下文"（native JNI stub 的观测值，非真机）。
#: `startup_ts` 与 `startup_suffix` 必须成对；默认用已验证可被服务端接受的那一组。
CTX_ENV = "TVK_CKEY42_CONTEXT"


def _ctx42():
    from .ckey_context import EmulatorContext

    raw = os.getenv(CTX_ENV)
    if raw:
        import json

        try:
            return EmulatorContext(**json.loads(raw))
        except Exception:  # noqa: BLE001
            pass
    return EmulatorContext(startup_ts=1795900000, startup_suffix="0000782a")


def _pure42(guid: str, vid: str, platform: str, qimei: str, ts: int | None,
            app_ver: str | None, seed: int | None = None) -> str:
    """纯 Python 生成 encryptVer=4.2 的 cKey（`--01…`）。"""
    import time as _t

    from . import ckey_qimei_pure as pure42, vskey

    props = vskey.get(platform)
    if not props or not props.get("vskey"):
        raise RuntimeError("拿不到 platform=%s 的 vskey（见 server/vskey.py）" % platform)
    effective_app_ver = app_ver or _app_ver()
    inputs = {
        "guid": guid,
        "vid": vid,
        "platform": str(platform),
        "qimei": qimei,
        "ts": int(ts if ts is not None else _t.time()),
        "app_ver": effective_app_ver,
        "appVer": effective_app_ver,
        "cache_c": props["vskey"],
    }
    rng = pure42.NativeRandom(seed) if seed is not None else None
    return pure42.gen_ckey(inputs, context=_ctx42(), rng=rng)


def _app_ver() -> str:
    """当前模拟 App 版本：优先读系统设置，独立工具/无库时回落到默认值。"""
    try:
        from . import settings_service

        return settings_service.app_version()
    except Exception:  # noqa: BLE001
        from .config import APP_VERSION_NAME

        return APP_VERSION_NAME


def make_ckey(guid: str, vid: str = "", platform: str = PLATFORM_ANDROID, *,
              encrypt_ver: str = DEFAULT_ENCRYPT_VER, qimei: str = "",
              app_ver: str | None = None, ts: int | None = None,
              uin: str = "", seed: int | None = None) -> str:
    """Unified pure-Python cKey entry selected only by encryptVer."""
    global LAST_BACKEND
    ver = str(encrypt_ver or DEFAULT_ENCRYPT_VER).strip()
    if ver in UNAVAILABLE_VER:
        raise RuntimeError(
            "encryptVer=%s 需要第三种 cKey 变体：本仓库的两种族都被服务端拒绝"
            "（libqimei→85.-12、libckeygenerator→85.-4）。详见 docs/40 §5.4。" % ver
        )
    effective_app_ver = app_ver or _app_ver()
    try:
        if ver in ("4.1", "4.2"):
            key = _pure42(guid, vid, platform, qimei, ts, effective_app_ver, seed)
        else:
            key = _pure().make_ckey_phone(guid, vid, platform, ts=ts,
                                          encrypt_ver=ver, qimei=qimei)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError("cKey 生成失败（encryptVer=%s）：python: %r" % (ver, exc)) from exc
    if not key:
        raise RuntimeError("cKey 生成失败（encryptVer=%s）：python: 空结果" % ver)
    LAST_BACKEND = "python"
    return key


def verify_ckey(text: str, *, ttl: int = 300) -> dict[str, Any] | None:
    """校验 cKey（两种真算法形态都支持，纯 Python）。

    1. **4.x 形态**（`--01…`）：用 `vskey` 解开容器 + `parse_payload` 取字段，
       校验时间窗后返回 `{guid, vid, platform, ts, ckey_version, ...}`；
    2. **2.0 形态**（无前缀）：`ckey_pure.verify_ckey()` 的 9 道关卡。

    都不匹配时返回 None，由 `security.verify_ckey` 回退到 HMAC-JSON 假值形态。
    """
    if not text:
        return None
    # 1) 4.x（--01 容器）
    if text.startswith("--"):
        parsed = _verify42(text, ttl=ttl)
        if parsed:
            return parsed
    # 2) 2.0（libckeygenerator 形态）
    try:
        mod = _pure()
    except Exception:  # noqa: BLE001
        return None
    fn = getattr(mod, "verify_ckey", None) or getattr(mod, "verify", None)
    if fn is None:
        return None
    try:
        return fn(text, ttl=ttl)
    except TypeError:
        try:
            return fn(text)
        except Exception:  # noqa: BLE001
            return None
    except Exception:  # noqa: BLE001
        return None


def _verify42(text: str, *, ttl: int = 300) -> dict[str, Any] | None:
    """解开 `--01…` 形态并校验（用可用平台的 vskey 逐个试）。"""
    import time as _t

    try:
        from . import vskey as _vk
        from .ckey_payload import decrypt_ckey, parse_payload
    except Exception:  # noqa: BLE001
        return None
    for plat in ("10303", "10503"):
        props = _vk.get(plat)
        if not props or not props.get("vskey"):
            continue
        try:
            blob = decrypt_ckey(text, props["vskey"])
            fields = {}
            for f in parse_payload(blob["plaintext"]):
                v = f.get("value")
                if isinstance(v, bytes):
                    try:
                        v = v.decode("utf-8")
                    except Exception:  # noqa: BLE001
                        v = v.hex()
                fields[f.get("name")] = v
        except Exception:  # noqa: BLE001
            continue
        ts = fields.get("ts")
        try:
            ts = int(ts)
        except (TypeError, ValueError):
            ts = 0
        if ttl and ts and abs(_t.time() - ts) > ttl:
            # 结构对但过期：仍返回（带过期标记），由调用方决定
            fields["expired"] = True
            return fields
        fields["vskey_platform"] = plat
        with_vskey = dict(fields, encrypt_ver="4.2", version="4.2")
        return with_vskey
    return None
