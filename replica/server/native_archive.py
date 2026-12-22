"""原生库（.so）归档定位。

仓库的**默认实现是纯 Python**（`TVK_CKEY_IMPL=python` / `TVK_QIMEI_IMPL=python`），
不再需要任何 `.so`。`.so` 属于逆向产物，已移出仓库根目录、归档到
`temp/native/`（见 `temp/README.md`），并由根目录 `.gitignore` 排除。

只有在以下场景才会用到 `.so`：

* 显式切 native：`TVK_CKEY_IMPL=native` / `TVK_QIMEI_IMPL=native`
* native 对拍验收：`tools/qimei_pure_verify.py`、`tools/verify_ckey_pure.py --oracle`

这些场景统一走本模块给出的候选路径，命中归档副本即可；归档被清掉时，
调用方会给出一条"设置 TV_CKEY_SO_PHONE / TV_QIMEI_SO"的明确报错。
"""
from __future__ import annotations

import os

_HERE = os.path.dirname(os.path.abspath(__file__))

#: 仓库根目录（replica/server -> 上两级）
PROJECT_ROOT = os.path.abspath(os.path.join(_HERE, "..", ".."))

#: 随镜像发布的历史副本的归档位置（保持原相对结构）
ARCHIVE = os.path.join(PROJECT_ROOT, "temp", "native", "replica-bundled")

#: APK 解包出来的原生库归档位置
LEGACY = os.path.join(PROJECT_ROOT, "temp", "native")

#: APK 解包目录（`_tv` 已归档）
TV_APK = os.path.join(PROJECT_ROOT, "temp", "apk", "_tv")


def archive(*parts: str) -> str:
    """`temp/native/replica-bundled/<parts>`。"""
    return os.path.join(ARCHIVE, *parts)


def legacy(*parts: str) -> str:
    """`temp/native/<parts>`（解包出来的原始 .so）。"""
    return os.path.join(LEGACY, *parts)


def first_existing(paths) -> str:
    """返回第一个真实存在的文件路径；都不存在时返回空串。"""
    for p in paths:
        if p and os.path.isfile(p):
            return p
    return ""
