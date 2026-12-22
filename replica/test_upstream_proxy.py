"""Proxy settings and real local HTTP / SOCKS5 outbound routing regressions."""
import asyncio
import base64
import json
import os
import socket
import socketserver
import sqlite3
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import unquote, urlsplit

_TMP = tempfile.TemporaryDirectory(prefix="tvk-proxy-")
os.environ["TVK_DB"] = os.path.join(_TMP.name, "test.db")
os.environ["TVK_KEEPALIVE"] = "0"
os.environ.pop("TVK_REDIS_URL", None)
os.environ.pop("TVK_UPSTREAM_PROXY", None)

import httpx
from fastapi.testclient import TestClient
from server import catalog_live, db, gateway, ilink_qr, settings_service as settings, tvqr, upstream
from server.main import app, _log_preview


class _HTTPHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_CONNECT(self):
        self.server.seen.append(("CONNECT", self.path, dict(self.headers)))
        self.send_error(502, "Test proxy rejects tunnels")

    def do_GET(self):
        self.server.seen.append(("GET", self.path, dict(self.headers)))
        if self.path.endswith("/redirect"):
            self.send_response(302)
            self.send_header("Location", "http://redirected.invalid/final")
            self.end_headers()
            return
        body = json.dumps({"path": self.path, "proxied": self.path.startswith("http://")}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class _SOCKSHandler(socketserver.StreamRequestHandler):
    def handle(self):
        version, count = self.rfile.read(2)
        methods = self.rfile.read(count)
        assert version == 5
        method = 2 if 2 in methods else 0
        self.wfile.write(bytes((5, method)))
        credentials = None
        if method == 2:
            version, size = self.rfile.read(2)
            username = self.rfile.read(size)
            password = self.rfile.read(self.rfile.read(1)[0])
            credentials = (username, password)
            self.wfile.write(b"\x01\x00")
        version, command, _, kind = self.rfile.read(4)
        assert (version, command, kind) == (5, 1, 3)
        host = self.rfile.read(self.rfile.read(1)[0]).decode()
        port = int.from_bytes(self.rfile.read(2), "big")
        self.server.seen.append((host, port, credentials))
        self.wfile.write(b"\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x00")
        while self.rfile.readline() not in (b"\r\n", b""):
            pass
        self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Length: 6\r\nConnection: close\r\n\r\nsocks5")


class UpstreamProxy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.http = ThreadingHTTPServer(("127.0.0.1", 0), _HTTPHandler)
        cls.socks = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _SOCKSHandler)
        cls.socks.daemon_threads = True
        for server in (cls.http, cls.socks):
            server.seen = []
            threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.proxy = f"http://127.0.0.1:{cls.http.server_port}"
        cls.socks_proxy = f"socks5://127.0.0.1:{cls.socks.server_address[1]}"
        cls.api = TestClient(app)
        token = cls.api.post("/admin/api/login", json={"username": "admin", "password": "admin888"}).json()["token"]
        cls.headers = {"Authorization": "Bearer " + token}

    @classmethod
    def tearDownClass(cls):
        cls.api.close()
        for server in (cls.http, cls.socks):
            server.shutdown()
            server.server_close()

    def setUp(self):
        db.execute("DELETE FROM service_settings")
        self.http.seen.clear()
        self.socks.seen.clear()

    def tearDown(self):
        db.execute("DELETE FROM service_settings")

    def save(self, value):
        return self.api.patch("/admin/api/system-settings", headers=self.headers,
                              json={"values": {"upstream_proxy": value}})

    def test_setting_requires_admin_and_shows_proxy_as_visible_text(self):
        self.assertEqual(self.api.patch("/admin/api/system-settings",
            json={"upstream_proxy": self.proxy}).status_code, 401)
        self.assertEqual(self.api.get("/admin/api/system-settings").status_code, 401)
        value = self.proxy.replace("http://", "http://name:private-password@")
        response = self.save(value)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["restart"], [])
        self.assertIn("private-password", response.text)
        self.assertEqual(upstream.proxy_url(), value)
        self.assertEqual(self.save(settings.SECRET_MASK).status_code, 200)
        self.assertEqual(upstream.proxy_url(), value)
        snapshot = self.api.get("/admin/api/system-settings", headers=self.headers).json()
        item = next(i for g in snapshot["groups"] for i in g["items"] if i["key"] == "upstream_proxy")
        self.assertEqual((item["value"], item["source"], item["type"]), (value, "override", "text"))
        self.assertNotIn("private-password", _log_preview(json.dumps(snapshot).encode(), 50000))
        self.assertNotIn("private-password", _log_preview(json.dumps({"upstream_proxy": value}).encode(), 50000))

    def test_clear_overrides_environment_and_reset_restores_it(self):
        with patch.dict(settings._TEXT_SPEC, {"upstream_proxy": (self.proxy, 2048)}):
            self.assertEqual(upstream.proxy_url(), self.proxy)
            item = next(i for g in settings.snapshot()["groups"] for i in g["items"] if i["key"] == "upstream_proxy")
            self.assertEqual(item["value"], self.proxy)
            self.assertEqual(item["default"], self.proxy)
            self.assertEqual(self.save("").status_code, 200)
            self.assertIsNone(upstream.proxy_url())
            self.assertEqual(settings.source_of("upstream_proxy"), "override")
            response = self.api.post("/admin/api/system-settings/reset", headers=self.headers,
                json={"keys": ["upstream_proxy"]})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(upstream.proxy_url(), self.proxy)
            self.assertEqual(settings.source_of("upstream_proxy"), "env")

    def test_socks_share_base64_variants_preserve_special_characters(self):
        credentials = [("name", "private-password"), ("user@team", "p:a/ss?+#% 中"),
                       ("\u083f", "password"), ("\u083e", "password")]
        for username, password in credentials:
            raw = f"{username}:{password}".encode()
            for encoder in (base64.b64encode, base64.urlsafe_b64encode):
                encoded = encoder(raw).decode()
                for token in (encoded, encoded.rstrip("=")):
                    for scheme in ("socks://", "socks\\://"):
                        with self.subTest(username=username, scheme=scheme, encoder=encoder.__name__):
                            result = upstream.validate_proxy(f"{scheme}{token}@proxy.example:1080")
                            parsed = urlsplit(result)
                            self.assertEqual((parsed.scheme, parsed.hostname, parsed.port),
                                             ("socks5", "proxy.example", 1080))
                            self.assertEqual((unquote(parsed.username), unquote(parsed.password)),
                                             (username, password))
        self.assertEqual(upstream.validate_proxy("socks://[::1]:1080"), "socks5://[::1]:1080")
        self.assertEqual(upstream.validate_proxy("SOCKS://name:pass@proxy.example:1080"),
                         "socks5://name:pass@proxy.example:1080")

    def test_socks_share_settings_and_environment_are_normalized_and_visible(self):
        encoded = base64.b64encode(b"name:private-password").decode()
        shared = f"socks\\://{encoded}@proxy.example:1080"
        canonical = "socks5://name:private-password@proxy.example:1080"
        response = self.save(shared)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(db.setting("upstream_proxy"), canonical)
        self.assertEqual(upstream.proxy_url(), canonical)
        self.assertNotIn(encoded, response.text)
        self.assertIn(canonical, response.text)
        self.assertEqual(self.save(settings.SECRET_MASK).status_code, 200)
        self.assertEqual(upstream.proxy_url(), canonical)
        db.execute("DELETE FROM service_settings WHERE key='upstream_proxy'")
        with patch.dict(settings._TEXT_SPEC, {"upstream_proxy": (shared, 2048)}):
            self.assertEqual(upstream.proxy_url(), canonical)
            item = next(i for g in settings.snapshot()["groups"] for i in g["items"] if i["key"] == "upstream_proxy")
            self.assertEqual(item["default"], shared)
            self.assertIn(canonical, json.dumps(settings.snapshot()))
            self.assertEqual(self.save("").status_code, 200)
            self.assertIsNone(upstream.proxy_url())
            settings.reset(["upstream_proxy"])
            self.assertEqual(upstream.proxy_url(), canonical)

    def test_proxy_probe_requires_admin_and_valid_address(self):
        path = "/admin/api/system-settings/test-proxy"
        expanded = base64.b64encode(("name:" + "中" * 300).encode()).decode()
        with patch.object(upstream, "async_client") as client:
            self.assertEqual(self.api.post(path, json={"upstream_proxy": self.proxy}).status_code, 401)
            for value in (None, 12, False, [], "", "  ", settings.SECRET_MASK, "ftp://proxy:21", "x" * 2049,
                          f"socks://{expanded}@proxy.example:1080"):
                response = self.api.post(path, headers=self.headers, json={"upstream_proxy": value})
                self.assertEqual(response.status_code, 400, response.text)
            response = self.api.post(path, headers=self.headers, content="not-json")
            self.assertEqual(response.status_code, 400)
            client.assert_not_called()
        self.assertIsNone(upstream.proxy_url())

    def test_proxy_probe_routes_unsaved_draft_without_changing_saved_setting(self):
        self.save("http://127.0.0.1:1")
        value = self.proxy.replace("http://", "http://name:private-password@")
        with patch.object(upstream, "PROXY_TEST_URL", "http://probe.invalid/checktime"), \
             patch.dict(os.environ, {"NO_PROXY": "*", "HTTP_PROXY": "http://127.0.0.1:1"}):
            response = self.api.post("/admin/api/system-settings/test-proxy", headers=self.headers,
                                     json={"upstream_proxy": value, "url": "http://ignored.invalid"})
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertTrue(result["ok"])
        self.assertEqual(result["status_code"], 200)
        self.assertGreaterEqual(result["latency_ms"], 0)
        self.assertEqual(upstream.proxy_url(), "http://127.0.0.1:1")
        self.assertEqual(self.http.seen[0][1], "http://probe.invalid/checktime?otype=json")
        self.assertEqual(self.http.seen[0][2]["Proxy-Authorization"],
                         "Basic " + base64.b64encode(b"name:private-password").decode())
        self.assertNotIn("private-password", response.text)
        logs = db.rows("SELECT req,resp FROM request_logs WHERE path='/admin/api/system-settings/test-proxy'")
        self.assertNotIn("private-password", json.dumps(logs))

    def test_proxy_probe_supports_unsaved_socks_share_authentication(self):
        credentials = base64.b64encode(b"name:private-password").decode()
        endpoint = self.socks_proxy.split("://", 1)[1]
        with patch.object(upstream, "PROXY_TEST_URL", "http://probe.invalid/checktime"):
            response = self.api.post("/admin/api/system-settings/test-proxy", headers=self.headers,
                                     json={"upstream_proxy": f"socks://{credentials}@{endpoint}"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.socks.seen, [("probe.invalid", 80, (b"name", b"private-password"))])
        self.assertIsNone(upstream.proxy_url())

    def test_proxy_probe_reports_https_tunnel_failure(self):
        response = self.api.post("/admin/api/system-settings/test-proxy", headers=self.headers,
                                 json={"upstream_proxy": self.proxy})
        self.assertEqual(response.status_code, 502, response.text)
        self.assertFalse(response.json()["ok"])
        self.assertEqual([(method, path) for method, path, _ in self.http.seen],
                         [("CONNECT", "vv.video.qq.com:443")])

    def test_failed_proxy_probe_never_falls_back_to_direct(self):
        with socket.socket() as unused:
            unused.bind(("127.0.0.1", 0))
            value = f"http://name:private-password@127.0.0.1:{unused.getsockname()[1]}"
            with patch.object(upstream, "PROXY_TEST_URL", self.proxy + "/must-not-arrive"):
                response = self.api.post("/admin/api/system-settings/test-proxy", headers=self.headers,
                                         json={"upstream_proxy": value})
        self.assertEqual(response.status_code, 502, response.text)
        self.assertEqual(self.http.seen, [])
        self.assertNotIn("private-password", response.text)

    def test_proxy_probe_reports_http_errors_timeouts_and_sanitizes_errors(self):
        for outcome in (httpx.Response(403), httpx.Response(302, headers={"Location": "http://other.invalid"}),
                        httpx.ConnectTimeout("private-password"), httpx.ProxyError("private-password")):
            def respond(request):
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome
            client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
            with patch.object(upstream, "async_client", return_value=client) as factory:
                response = self.api.post("/admin/api/system-settings/test-proxy", headers=self.headers,
                                         json={"upstream_proxy": self.proxy})
            self.assertEqual(response.status_code, 502, response.text)
            self.assertFalse(response.json()["ok"])
            self.assertNotIn("private-password", response.text)
            factory.assert_called_once_with(proxy=self.proxy, timeout=8, follow_redirects=False)

    def test_invalid_socks_share_rejects_entire_batch_without_leaking_credentials(self):
        no_separator = base64.b64encode(b"private-password").decode()
        invalid_utf8 = base64.b64encode(b"name:\xff").decode()
        expanded = base64.b64encode(("name:" + "中" * 300).encode()).decode()
        for auth, endpoint in (("***", "proxy.example:1080"), ("a", "proxy.example:1080"),
                               (no_separator, "proxy.example:1080"), (invalid_utf8, "proxy.example:1080"),
                               ("", "proxy.example:1080"), ("bmFtZTpwYXNz", "proxy.example:65536"),
                               ("bmFtZTpwYXNz", "proxy.example:1080/path"),
                               (expanded, "proxy.example:1080")):
            with self.subTest(auth_length=len(auth), endpoint=endpoint):
                response = self.api.patch("/admin/api/system-settings", headers=self.headers, json={"values": {
                    "upstream_proxy": f"socks://{auth}@{endpoint}", "app_default_max_devices": 8}})
                self.assertEqual(response.status_code, 400, response.text)
                self.assertNotIn("private-password", response.text)
                self.assertNotIn(no_separator, response.text)
                self.assertEqual(settings.app_default_max_devices(), 3)
                self.assertIsNone(upstream.proxy_url())

    def test_invalid_proxy_rejects_entire_batch(self):
        for value in (None, 0, False, [], "proxy:7890", "ftp://proxy:21", "http://",
                      "http://proxy:0", "http://proxy:65536", "http://proxy:bad", "http://proxy/path",
                      "http://proxy?q=x", "http://proxy#fragment", "http://bad host:80", "x" * 2049):
            with self.subTest(value=value):
                response = self.api.patch("/admin/api/system-settings", headers=self.headers, json={"values": {
                    "upstream_proxy": value, "app_default_max_devices": 8}})
                self.assertEqual(response.status_code, 400, response.text)
                self.assertEqual(settings.app_default_max_devices(), 3)
                self.assertIsNone(upstream.proxy_url())
        for value in (self.proxy, "https://name:pass@proxy.example:8443",
                      "socks5://[::1]:1080", "socks5h://proxy.example:1080"):
            self.assertEqual(self.save("  " + value + "  ").status_code, 200)
            self.assertEqual(upstream.proxy_url(), value)

    def test_protocol_tools_can_read_defaults_before_database_initialization(self):
        with patch.dict(settings._TEXT_SPEC, {"upstream_proxy": (self.proxy, 2048)}), \
             patch.object(db, "row", side_effect=sqlite3.OperationalError("no such table: service_settings")):
            self.assertEqual(upstream.proxy_url(), self.proxy)
        with patch.object(db, "row", side_effect=sqlite3.OperationalError("database is locked")):
            with self.assertRaises(sqlite3.OperationalError):
                upstream.proxy_url()

    def test_oauth_does_not_require_proxy(self):
        response = self.api.patch("/admin/api/system-settings", headers=self.headers, json={"values": {
            "app_oauth_enabled": 1, "app_oauth_client_id": "client", "app_oauth_client_secret": "secret",
            "app_oauth_redirect_uri": "https://service.test/api/v1/app/oauth/yaohuo/callback"}})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.save(self.proxy).status_code, 200)
        self.assertEqual(self.save("").status_code, 200)

    def test_sync_async_and_redirects_use_authenticated_proxy_despite_no_proxy(self):
        value = self.proxy.replace("http://", "http://name:p%40ss@")
        self.save(value)
        with patch.dict(os.environ, {"NO_PROXY": "*", "HTTP_PROXY": "http://127.0.0.1:1"}):
            with upstream.client(timeout=2, follow_redirects=True) as client:
                response = client.get("http://upstream.invalid/redirect")
            async def fetch():
                async with upstream.async_client(timeout=2) as client:
                    return await client.get("http://upstream.invalid/async")
            asynchronous = asyncio.run(fetch())
        self.assertEqual(response.json()["path"], "http://redirected.invalid/final")
        self.assertTrue(asynchronous.json()["proxied"])
        auth = "Basic " + base64.b64encode(b"name:p@ss").decode()
        self.assertEqual(len(self.http.seen), 3)
        self.assertTrue(all(headers["Proxy-Authorization"] == auth for _, _, headers in self.http.seen))

    def test_gateway_and_catalog_requests_use_proxy(self):
        self.save(self.proxy)
        with patch.object(gateway, "LIVE_BASE", "http://upstream.invalid"):
            status, text, _ = asyncio.run(gateway._request_upstream("/getvinfo", {"vid": "test"}, {}))
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(text)["proxied"])
        status, text = catalog_live._http("http://catalog.invalid/search")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(text)["proxied"])

    def test_https_uses_connect_tunnel_without_direct_fallback(self):
        self.save(self.proxy)
        with upstream.client(timeout=2) as client:
            with self.assertRaises(httpx.ProxyError):
                client.get("https://upstream.invalid/secure")
        async def fetch():
            async with upstream.async_client(timeout=2) as client:
                with self.assertRaises(httpx.ProxyError):
                    await client.get("https://async.invalid/secure")
        asyncio.run(fetch())
        self.assertEqual([(method, path) for method, path, _ in self.http.seen],
                         [("CONNECT", "upstream.invalid:443"), ("CONNECT", "async.invalid:443")])

    def test_runtime_change_and_clear_restore_direct_requests(self):
        self.save(self.proxy)
        with upstream.client(timeout=2) as client:
            self.assertTrue(client.get(self.proxy + "/first").json()["proxied"])
        self.save("")
        with patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:1", "ALL_PROXY": "http://127.0.0.1:1"}):
            with upstream.client(timeout=2) as client:
                self.assertFalse(client.get(self.proxy + "/direct").json()["proxied"])
        self.assertEqual(self.http.seen[-1][1], "/direct")

    def test_failed_proxy_does_not_contact_reachable_upstream_directly(self):
        with socket.socket() as unused:
            unused.bind(("127.0.0.1", 0))
            self.save(f"http://127.0.0.1:{unused.getsockname()[1]}")
            with upstream.client(timeout=0.5) as client:
                with self.assertRaises((httpx.ConnectError, httpx.ConnectTimeout)):
                    client.get(self.proxy + "/must-not-arrive")
        self.assertEqual(self.http.seen, [])

    def test_socks5_authentication_and_remote_dns_sync_and_async(self):
        self.save(self.socks_proxy.replace("socks5://", "socks5://name:pass@"))
        with upstream.client(timeout=2) as client:
            self.assertEqual(client.get("http://upstream.invalid:8080/socks").text, "socks5")
        self.save(self.socks_proxy.replace("socks5://", "socks5h://"))
        async def fetch():
            async with upstream.async_client(timeout=2) as client:
                return await client.get("http://async.invalid/socks")
        self.assertEqual(asyncio.run(fetch()).text, "socks5")
        self.assertEqual(self.socks.seen, [("upstream.invalid", 8080, (b"name", b"pass")),
                                           ("async.invalid", 80, None)])

    def test_socks_share_links_authenticate_sync_and_async_requests(self):
        username, password = "\u083f", "p@:ss% +中"
        credentials = f"{username}:{password}".encode()
        endpoint = self.socks_proxy.split("://", 1)[1]
        encoded = base64.b64encode(credentials).decode()
        self.assertIn("/", encoded)
        response = self.save(f"socks\\://{encoded}@{endpoint}")
        self.assertEqual(response.status_code, 200, response.text)
        with upstream.client(timeout=2) as client:
            self.assertEqual(client.get("http://share.invalid:8080/sync").text, "socks5")
        encoded = base64.urlsafe_b64encode(credentials).decode().rstrip("=")
        self.assertEqual(self.save(f"socks://{encoded}@{endpoint}").status_code, 200)
        async def fetch():
            async with upstream.async_client(timeout=2) as client:
                return await client.get("http://share-async.invalid/async")
        self.assertEqual(asyncio.run(fetch()).text, "socks5")
        auth = (username.encode(), password.encode())
        self.assertEqual(self.socks.seen, [("share.invalid", 8080, auth), ("share-async.invalid", 80, auth)])

    def test_websocket_uses_current_proxy_and_disables_environment_fallback(self):
        async def connect():
            session = tvqr.TvLoginSession(device_guid="test-proxy-guid")
            with patch("websockets.connect", new=AsyncMock(return_value=MagicMock(close=AsyncMock()))) as mocked, \
                 patch.object(session, "_send_heartbeat", new=AsyncMock()), \
                 patch.object(session, "_send_bind", new=AsyncMock()), \
                 patch.object(session, "_recv_loop", new=AsyncMock()), \
                 patch.object(session, "_heartbeat_loop", new=AsyncMock()):
                await session._connect()
                used_proxy = mocked.call_args.kwargs["proxy"]
                await session.close()
                return used_proxy
        self.save(self.proxy)
        self.assertEqual(asyncio.run(connect()), self.proxy)
        self.save("")
        self.assertIsNone(asyncio.run(connect()))

    def test_probe_uses_proxy_dns_when_local_resolution_fails(self):
        self.save(self.proxy)
        fake = AsyncMock()
        fake.get.return_value = httpx.Response(200, text="{}")
        manager = MagicMock()
        manager.__aenter__.return_value = fake
        with patch.object(ilink_qr, "PROBE_HOSTS", ["probe.invalid"]), \
             patch.object(ilink_qr, "PROBE_CONTROLS", []), \
             patch.object(ilink_qr.socket, "getaddrinfo", side_effect=socket.gaierror("local DNS failed")), \
             patch.object(upstream, "async_client", return_value=manager):
            results = asyncio.run(ilink_qr.probe_candidates())
        self.assertEqual(results[0]["dns"], "由上游代理解析")
        self.assertEqual(fake.get.await_count, len(ilink_qr.PROBE_PATHS))


if __name__ == "__main__":
    unittest.main()
