"""Algorithm self-check for a pure-Python-only repository.

No native libraries, Unicorn emulator or backend-selection environment variable
is supported. cKey/QIMEI algorithms are always the pure Python modules.
"""
from __future__ import annotations

import os
from typing import Any

ENV_STRICT = "TVK_QIMEI_STRICT"


def algorithm_mode() -> str:
    return "python"


def strict_mode() -> bool:
    return bool(os.getenv(ENV_STRICT) or "")


def check_native() -> dict[str, Any]:
    """Return the pure-Python status shape used by health diagnostics."""
    return {
        "ok": True,
        "mode": "python",
        "missing": [],
        "absent_native": [],
        "paths": {},
        "deps": {},
        "hint": "纯 Python 内置实现，无需原生库",
    }


def require_native() -> dict[str, Any]:
    return check_native()


def startup_report_lines(status: dict[str, Any], archived: bool = False) -> list[str]:
    return ["[selfcheck] OK  algorithm=python (pure Python)"]


def log_startup_report() -> dict[str, Any]:
    status = check_native()
    for line in startup_report_lines(status, False):
        print(line)
    return status
