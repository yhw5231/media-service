"""测试公共设施。

本项目已**删除 mock provider 与全部演示数据**：取流一律走真实上游。
因此凡是要拿到真实直链的用例，都必须在「账号池里有可用账号」时才有意义；
没有账号时统一 skip，而不是拿假地址假装通过。

    from test_support import has_live_account, requires_live

    @requires_live
    class SomeTest(unittest.TestCase): ...
"""
from __future__ import annotations

import unittest

from server import db


def has_live_account() -> bool:
    """账号池里是否有可用账号（status=1 且未过期）。

    注意：`accounts` 表在首次连接时创建；表不存在/查询失败都当作"没有账号"。
    """
    try:
        row = db.row("SELECT COUNT(*) AS c FROM accounts WHERE status=1")
        return bool(row and int(row["c"] or 0) > 0)
    except Exception:  # noqa: BLE001
        return False


requires_live = unittest.skipUnless(
    has_live_account(),
    "需要真实账号池（mock provider 已移除）：先在管理端扫码登录或导入账号",
)
