"""启动自检：算法资产是否可用。

设计原则：**缺东西要明确报错，不要静默回退。**

两层含义：
  * 默认实现是**纯 Python**（`TVK_CKEY_IMPL=python` / `TVK_QIMEI_IMPL=python`），
    此时不需要任何 `.so`；`ok=True` 表示"算法可算"。
  * 只有显式要求 native（`TVK_CKEY_IMPL=native` / `TVK_QIMEI_IMPL=native`）时，
    `libckeygenerator.so` / `libqimei.so` / `_qimei_registry.json` / unicorn /
    pyelftools 才变成**必需**资产。

`.so` 属于逆向产物，已归档到 `temp/native/`（见 `native_archive.py`），
不随仓库发布；需要 native 时把 `TV_CKEY_SO_PHONE` / `TV_QIMEI_SO` 指过去即可。

  * `check_native()` 只做文件级检查，快、无副作用
  * `strict` 模式下，缺资产 → `NativeUnavailable`
  * `/api/health` 会带上本模块结果，后台一眼可见
"""
from __future__ import annotations

import os

try:  # 作为包导入：server.selfcheck
    from . import native_archive as _na
except ImportError:  # 作为顶层模块导入
    import native_archive as _na  # type: ignore[no-redef]

_HERE = os.path.dirname(os.path.abspath(__file__))

#: 原生库：ckey（libckeygenerator）与 qimei（libqimei）
NATIVE_DIR = os.path.join(_HERE, "native")

#: 随镜像发布的副本优先；再退到项目内常见位置；最后是 `temp/native/` 归档
CKEY_PHONE_CANDIDATES = (
    os.environ.get("TV_CKEY_SO_PHONE", ""),
    os.path.join(_HERE, "..", "lib", "arm64-v8a", "libckeygenerator.so"),
    os.path.join(NATIVE_DIR, "libckeygenerator.so"),
    os.path.join(_HERE, "..", "..", "replica", "lib", "arm64-v8a",
                 "libckeygenerator.so"),
    _na.archive("lib", "arm64-v8a", "libckeygenerator.so"),
    _na.legacy("_so", "lib", "arm64-v8a", "libckeygenerator.so"),
)

QIMEI_SO_CANDIDATES = (
    os.environ.get("TV_QIMEI_SO", ""),
    os.path.join(NATIVE_DIR, "libqimei.so"),
    _na.archive("server", "native", "libqimei.so"),
    _na.legacy("_so", "lib", "arm64-v8a", "libqimei.so"),
)

REGISTRY_CANDIDATES = (
    os.path.join(NATIVE_DIR, "_qimei_registry.json"),
)



class NativeUnavailable(RuntimeError):
    """缺少原生库或算法资产。**必须显式暴露，不允许静默回退。**"""


def _first_existing(cands: tuple[str, ...]) -> str | None:
    for p in cands:
        if p and os.path.isfile(p):
            return os.path.abspath(p)
    return None


def algorithm_mode() -> str:
    """算法后端：`native`（显式要求 .so）或 `python`（默认，纯 Python）。

    `TVK_CKEY_IMPL=native` 或 `TVK_QIMEI_IMPL=native` 才算 native；
    其它取值（含未设置）都按纯 Python 处理。
    """
    for key in ("TVK_CKEY_IMPL", "TVK_QIMEI_IMPL"):
        if (os.environ.get(key) or "").strip().lower() == "native":
            return "native"
    return "python"


def check_native() -> dict:
    """检查原生库与注册表。返回结构化结果（不抛异常）。"""
    mode = algorithm_mode()
    ckey = _first_existing(CKEY_PHONE_CANDIDATES)
    qimei = _first_existing(QIMEI_SO_CANDIDATES)
    registry = _first_existing(REGISTRY_CANDIDATES)

    def size(p: str | None) -> int:
        try:
            return os.path.getsize(p) if p else 0
        except OSError:
            return 0

    try:
        import unicorn  # noqa: F401
        has_unicorn = True
    except Exception:
        has_unicorn = False
    try:
        from elftools.elf.elffile import ELFFile  # noqa: F401
        has_elftools = True
    except Exception:
        has_elftools = False

    # 纯 Python 模式下这些资产"缺席也没关系"，只做提示；native 模式才是必需
    missing: list[str] = []
    absent_native: list[str] = []
    target = missing if mode == "native" else absent_native
    if not ckey:
        target.append("libckeygenerator.so（ckey 生成必需）")
    if not qimei:
        target.append("libqimei.so（真实 QIMEI 注册 / qimei ckey 必需）")
    if not registry:
        target.append("_qimei_registry.json（QIMEI native 回调注册表必需）")
    if not has_unicorn:
        target.append("python 包 unicorn")
    if not has_elftools:
        target.append("python 包 pyelftools")

    if not missing:
        hint = ("算法后端 python（纯 Python，默认；不需要 .so）"
                if mode == "python" else
                "算法后端 native：原生资产齐全，走真实设备同款实现")
        if mode == "python" and absent_native:
            hint += "；.so 等原生资产已归档到 temp/native/，仅在 native 对拍时需要"
    else:
        hint = ("缺少原生资产 → 无法走 native 实现；"
                "把 TV_CKEY_SO_PHONE / TV_QIMEI_SO 指向 temp/native/ 下的归档副本，"
                "或直接使用默认的纯 Python 实现（去掉 TVK_*_IMPL=native）")

    return {
        "ok": not missing,
        "mode": mode,
        "missing": missing,
        "absent_native": absent_native,
        "paths": {
            "ckey_phone": ckey,
            "qimei_so": qimei,
            "qimei_registry": registry,
        },
        "bytes": {
            "ckey_phone": size(ckey),
            "qimei_so": size(qimei),
            "qimei_registry": size(registry),
        },
        "deps": {"unicorn": has_unicorn, "pyelftools": has_elftools},
        "search_paths": {
            "ckey_phone": [p for p in CKEY_PHONE_CANDIDATES if p],
            "qimei_so": [p for p in QIMEI_SO_CANDIDATES if p],
            "qimei_registry": list(REGISTRY_CANDIDATES),
        },
        "hint": hint,
    }


def require_native() -> dict:
    """严格模式：明确要走 native 却缺资产时抛 NativeUnavailable。"""
    st = check_native()
    if st["mode"] != "native":
        raise NativeUnavailable(
            "当前算法后端是 python（纯 Python），未启用 native；"
            "需要 native 请设置 TVK_CKEY_IMPL=native / TVK_QIMEI_IMPL=native。")
    if not st["ok"]:
        raise NativeUnavailable(
            "缺少原生资产：%s。%s" % ("；".join(st["missing"]), st["hint"]))
    return st


def strict_mode() -> bool:
    """是否严格（默认严格）。`TVK_QIMEI_LOCAL=1` 才允许回退本地伪造。"""
    return os.environ.get("TVK_QIMEI_LOCAL", "") != "1"


def log_startup_report() -> dict:
    """启动时打一条醒目日志，返回自检结果。"""
    st = check_native()
    try:
        if st["ok"]:
            if st["mode"] == "python":
                print("[selfcheck] OK  算法后端=python（纯 Python，无需 .so）")
                if st["absent_native"]:
                    archived = bool(_na.first_existing(
                        tuple(CKEY_PHONE_CANDIDATES) + tuple(QIMEI_SO_CANDIDATES)))
                    if archived:
                        print("[selfcheck] INFO 原生资产已归档到 temp/native/（仅 native 对拍用）：%s"
                              % "；".join(st["absent_native"]))
                    else:
                        print("[selfcheck] INFO 原生资产未随镜像发布（纯 Python 运行不需要；"
                              "要做 native 对拍时挂载 temp/native/ 或设 TV_*_SO）")
            else:
                print("[selfcheck] OK  算法后端=native | ckey=%s | qimei=%s"
                      % (st["paths"]["ckey_phone"], st["paths"]["qimei_so"]))
        else:
            print("[selfcheck] *** ERROR *** 缺少原生资产：%s"
                  % "；".join(st["missing"]))
            print("[selfcheck] 影响：native 模式不可用（纯 Python 模式不受影响）。")
            print("[selfcheck] 修复：把 TV_CKEY_SO_PHONE / TV_QIMEI_SO 指向 "
                  "temp/native/ 下的归档副本；或去掉 TVK_*_IMPL=native 用纯 Python。")
            print("[selfcheck] 若确实只想用本地伪 QIMEI，显式设置 "
                  "TVK_QIMEI_LOCAL=1（不推荐）。")
    except Exception:
        pass
    return st


if __name__ == "__main__":
    import json

    print(json.dumps(check_native(), ensure_ascii=False, indent=2))