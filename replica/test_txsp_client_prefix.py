"""客户端统一 `/txsp/` 前缀：所有根路由在 /txsp 下等价可用（根路径保留）。

离线回归：不请求上游，只验证中间件重写、鉴权分类与查询参数保留。
"""
from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

_TMP = tempfile.TemporaryDirectory(prefix="tvk-client-prefix-")
os.environ["TVK_DB"] = os.path.join(_TMP.name, "test.db")
os.environ["TVK_KEEPALIVE"] = "0"
os.environ["TVK_QIMEI_LOCAL"] = "1"
os.environ["TVK_OFFICIAL_OPEN"] = "0"
os.environ["TVK_DEVICE_PENDING"] = "1"
os.environ.pop("TVK_REDIS_URL", None)

from fastapi.testclient import TestClient  # noqa: E402

from server import access  # noqa: E402
from server.main import CLIENT_API_PREFIX, app  # noqa: E402


class ClientTxspPrefix(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        # 默认按生产闸门（未开启 OFFICIAL_OPEN）验证；不受其他测试模块导入顺序影响。
        self.gate = patch.object(access, "OFFICIAL_OPEN", False)
        self.gate.start()
        self.addCleanup(self.gate.stop)

    def test_prefix_constant(self):
        self.assertEqual(CLIENT_API_PREFIX, "/txsp")

    def test_health_under_prefix_and_root(self):
        for path in ("/api/health", "/txsp/api/health"):
            r = self.client.get(path)
            self.assertEqual(r.status_code, 200, f"{path}: {r.text[:120]}")
            body = r.json()
            self.assertEqual(body.get("code"), 0, body)
            self.assertEqual(body.get("app"), "qqlive-replica", body)
            self.assertEqual(body.get("msg"), "ok", body)

    def test_history_sync_route_is_rewritten(self):
        # 不带凭据时两者都应到达业务处理器并得到相同的未登录响应，而不是 404。
        root = self.client.get("/api/v1/app/history")
        prefixed = self.client.get("/txsp/api/v1/app/history")
        self.assertEqual(prefixed.status_code, root.status_code)
        self.assertNotEqual(prefixed.status_code, 404)
        self.assertEqual(prefixed.json().get("code"), root.json().get("code"))

    def test_public_client_api_under_prefix(self):
        for path in (
            "/api/v1/app/auth-config",
            "/txsp/api/v1/app/auth-config",
            "/api/v1/app/update/check?client_type=android&version=0.0.0&version_code=0",
            "/txsp/api/v1/app/update/check?client_type=android&version=0.0.0&version_code=0",
        ):
            r = self.client.get(path)
            self.assertIn(r.status_code, (200, 400), f"{path}: {r.text[:160]}")
            self.assertNotEqual(r.status_code, 404, path)

    def test_bind_and_setup_pages_under_prefix(self):
        for path in ("/bind", "/txsp/bind", "/setup", "/txsp/setup"):
            r = self.client.get(path)
            self.assertEqual(r.status_code, 200, f"{path}: {r.status_code}")
            self.assertIn("text/html", r.headers.get("content-type", ""), path)

    def test_gated_gateway_and_history_rules_stay_effective(self):
        # 后端网关仍要求服务用户/设备授权：前缀路径不能绕过守卫。
        for path in ("/api/v1/gateway/vinfo", "/txsp/api/v1/gateway/vinfo"):
            r = self.client.post(path, json={"vid": "i0032qxbi2v", "defn": "fhd"})
            self.assertEqual(r.status_code, 401, f"{path}: {r.status_code} {r.text[:160]}")
            self.assertIn(r.json().get("code"), (401, 40102), r.text[:160])
        # 根路径与前缀路径的官方取流入口都走同一设备授权闸门：
        # 未授权时 XML 形态为 HTTP 200 + em=40102（JSON 形态为 HTTP 401 + 40102）。
        for path in ("/getvinfo", "/txsp/getvinfo", "/txsp/gv", "/gv"):
            r = self.client.post(path, data={"vid": "i0032qxbi2v", "guid": "a" * 32, "otype": "xml"})
            self.assertIn(r.status_code, (200, 401), f"{path}: {r.status_code} {r.text[:160]}")
            self.assertIn("40102", r.text, f"{path}: {r.text[:160]}")

    def test_unknown_path_still_404(self):
        r = self.client.get("/txsp/api/v1/not-a-route")
        self.assertEqual(r.status_code, 404)

    def test_definitionauth_keeps_501_handler(self):
        r = self.client.post("/txsp/definitionauth?platform=10503", content=b"\x00")
        # OFFICIAL_OPEN=0 时先过设备授权（401）；放行时才到 501。
        self.assertEqual(r.status_code, 401)
        old = access.OFFICIAL_OPEN
        access.OFFICIAL_OPEN = True
        try:
            r = self.client.post("/txsp/definitionauth?platform=10503", content=b"\x00")
        finally:
            access.OFFICIAL_OPEN = old
        self.assertEqual(r.status_code, 501, r.text)
        self.assertEqual(r.json().get("code"), 501)


if __name__ == "__main__":
    unittest.main()
