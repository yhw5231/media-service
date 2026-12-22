"""cKey 生成的**唯一对外入口**：默认走纯 Python 算法，native(.so) 仅作对照。

设计（本轮改造，见 docs/40 §5）：

    TVK_CKEY_IMPL = python    # 默认：纯 Python（无 unicorn / 无 .so）
                  = native    # 仅作对照：Unicorn 指令级模拟 libckeygenerator/libqimei

对外只暴露 intent 级接口，调用方不需要知道底下是哪条腿：

    make_ckey(guid, vid, platform, *, ts=None, encrypt_ver, qimei) -> str
    make_ckey_phone(...) / make_ckey_tv(...)    # 同 ckey_native 的信号
    info()   -> {"impl": ..., "mode": "python|native", "backend": ...}

为什么要有这层：
  * `ckey_native` / `ckey_qimei` 导入较重（Unicorn、几 MB .so），默认路径不该碰；
  * 纯 Python 实现与 native 实现**同名同签名**，这一层负责挑选与降级；
  * 验收脚本（`tools/verify_ckey_pure.py`）会断言默认路径**没有**加载 unicorn/.so。
"""
from __future__ import annotations

import os
from typing import Any

from .config import CKEY_VERSION, PLATFORM_ANDROID

ENV_KEY = "TVK_CKEY_IMPL"
#: 兼容旧开关：`TVK_CKEY_MODE=auto|native`（新值 `python` 也认）
ENV_KEY_LEGACY = "TVK_CKEY_MODE"

#: 最近一次实际使用的后端（"python" / "native"），供日志与网关回显
LAST_BACKEND = ""


def impl() -> str:
    raw = (os.getenv(ENV_KEY) or os.getenv(ENV_KEY_LEGACY) or "python").strip().lower()
    if raw in ("py", "pure", "python", ""):
        return "python"
    if raw in ("native", "so", "unicorn"):
        return "native"
    if raw == "auto":
        return "auto"
    return "python"


def available() -> bool:
    """有任一可用实现即为 True（默认纯 Python 恒可用）。"""
    return True


def ck_version() -> str:
    return CKEY_VERSION


def ck_version_phone() -> str:
    return CKEY_VERSION


def _pure():
    from . import ckey_pure

    return ckey_pure


def _native():
    from . import ckey_native

    return ckey_native


def make_ckey_phone(guid: str, vid: str = "", platform: str = PLATFORM_ANDROID,
                    ts: int | None = None, encrypt_ver: str = "5.1",
                    uin: str = "", **kw: Any) -> str:
    """手机端 cKey（`cKey` 参数）。默认纯 Python。"""
    global LAST_BACKEND
    want = impl()
    errs: list[str] = []
    order = ["python"] if want == "python" else (
        ["native"] if want == "native" else ["python", "native"])
    for backend in order:
        try:
            if backend == "python":
                key = _pure().make_ckey_phone(guid, vid, platform, ts=ts,
                                              encrypt_ver=encrypt_ver, **kw)
            elif backend == "native":
                nat = _native()
                fn = getattr(nat, "make_ckey_phone", None) or getattr(nat, "make_ckey")
                try:
                    key = fn(guid, vid, platform, ts)
                except TypeError:
                    key = fn(guid, vid, platform)
        except Exception as e:  # noqa: BLE001
            errs.append(f"{backend}: {e!r}")
            continue
        if key:
            LAST_BACKEND = backend
            return key
        errs.append(f"{backend}: 空结果")
    raise RuntimeError("cKey 生成失败：" + "；".join(errs))


def make_ckey_tv(guid: str, vid: str = "", platform: str = PLATFORM_ANDROID,
                 ts: int | None = None, encrypt_ver: str = "4.2",
                 uin: str = "", **kw: Any) -> str:
    """TV 端 cKey。注意：native(arm32) 引擎在本环境实测崩溃，纯 Python 是唯一可用路径。"""
    global LAST_BACKEND
    want = impl()
    errs: list[str] = []
    order = ["python"] if want in ("python", "auto") else (
        ["native"] if want == "native" else ["python", "native"])
    for backend in order:
        try:
            if backend == "python":
                key = _pure().make_ckey_tv(guid, vid, platform, ts=ts,
                                           encrypt_ver=encrypt_ver, **kw)
            elif backend == "native":
                nat = _native()
                try:
                    key = nat.make_ckey_tv(guid, vid, platform, ts=ts,
                                           encrypt_ver=encrypt_ver)
                except TypeError:
                    key = nat.make_ckey_tv(guid, vid, platform)
        except Exception as e:  # noqa: BLE001
            errs.append(f"{backend}: {e!r}")
            continue
        if key:
            LAST_BACKEND = backend
            return key
        errs.append(f"{backend}: 空结果")
    raise RuntimeError("TV cKey 生成失败：" + "；".join(errs))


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
    """**按 `encryptVer` 选腿**的统一入口（后端默认走这里）。

    | encryptVer | 需要的 cKey | 本仓库实现 |
    |---|---|---|
    | `2.0` / `1.0` | `libckeygenerator` 族 | `ckey_pure.make_ckey_phone`（纯 Python） |
    | `4.1` / `4.2` | `libqimei` 族（`--01…`） | `ckey_qimei_pure.gen_ckey`（纯 Python，需 vskey） |
    | `5.1` | **第三种变体（本仓库无）** | 显式报错，不伪造 |
    """
    global LAST_BACKEND
    ver = str(encrypt_ver or DEFAULT_ENCRYPT_VER).strip()
    if ver in UNAVAILABLE_VER:
        raise RuntimeError(
            "encryptVer=%s 需要第三种 cKey 变体：本仓库的两种族都被服务端拒绝"
            "（libqimei→85.-12、libckeygenerator→85.-4）。详见 docs/40 §5.4。" % ver)
    # 4.x 的 ckey_version 与原生腿共用同一个显式版本；未传时跟随系统设置。
    effective_app_ver = app_ver or _app_ver()
    want = impl()
    errs: list[str] = []
    order = (["python"] if want == "python" else
             ["native"] if want == "native" else ["python", "native"])
    for backend in order:
        try:
            if backend == "python":
                if ver in ("4.1", "4.2"):
                    key = _pure42(guid, vid, platform, qimei, ts, effective_app_ver, seed)
                else:
                    key = _pure().make_ckey_phone(guid, vid, platform, ts=ts,
                                                  encrypt_ver=ver, qimei=qimei)
            elif backend == "native":
                nat = _native()
                if ver in ("4.1", "4.2"):
                    from . import vskey

                    props = vskey.get(platform) or {}
                    from . import ckey_qimei as nq

                    key = (nq.gen_ckey_raw(guid=guid, vid=vid, platform=platform,
                                           qimei=qimei, cache_c=props.get("vskey") or "",
                                           encrypt_ver=ver, ckey_version=effective_app_ver,
                                           ts=int(ts or __import__("time").time())
                                           ).get("ckey") or "")
                else:
                    fn = getattr(nat, "make_ckey_phone", None) or getattr(nat, "make_ckey")
                    try:
                        key = fn(guid, vid, platform, ts)
                    except TypeError:
                        key = fn(guid, vid, platform)
        except Exception as e:  # noqa: BLE001
            errs.append(f"{backend}: {e!r}")
            continue
        if key:
            LAST_BACKEND = backend
            return key
        errs.append(f"{backend}: 空结果")
    raise RuntimeError("cKey 生成失败（encryptVer=%s）：%s" % (ver, "；".join(errs)))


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
