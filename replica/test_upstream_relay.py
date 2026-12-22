"""Real local relay round trips, fallback policy, auth and package regressions."""
from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import gzip
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

_TMP = tempfile.TemporaryDirectory(prefix="tvk-relay-test-")
os.environ["TVK_DB"] = os.path.join(_TMP.name, "test.db")
os.environ["TVK_KEEPALIVE"] = "0"
for _key in ("TVK_UPSTREAM_PROXY", "TVK_UPSTREAM_PROXY_TYPE", "TVK_UPSTREAM_PROXY_MODE", "TVK_REDIS_URL", "TVK_UPSTREAM_RELAY_TOKEN"):
    os.environ.pop(_key, None)

import httpx
from fastapi.testclient import TestClient
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from relay_agent.agent import Agent, AgentFleet, load_config, normalize_config, server_url, save_config, configure_console
from relay_agent.secure import VERSION, RelayProtocolError, client_handshake, credential_secret
from server import db, settings_service as settings, upstream
from server.main import app, _log_preview
from server.relay import hub

TOKEN = "test-secret-" + "a" * 48
REGION_FAILURE = {"s": "f", "em": 80, "exem": 1, "code": "80.1",
                  "msg": "您所在区域暂无此内容版权（如设置VPN请关闭后重试）"}


class Origin(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, status, body, headers=()):
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        for key, value in headers:
            self.send_header(key, value)
        self.end_headers()
        with contextlib.suppress(OSError):
            self.wfile.write(body)

    def do_GET(self):
        self.server.seen.append((self.command, self.path, self.headers.get("Cookie", "")))
        if self.path == "/redirect":
            self.reply(302, b"", [("Location", "/cookie"), ("Set-Cookie", "one=1; Path=/"), ("Set-Cookie", "two=2; Path=/")])
        elif self.path == "/cookie":
            self.reply(200, self.headers.get("Cookie", "").encode())
        elif self.path == "/gzip":
            self.reply(200, gzip.compress(b"binary-body-" + bytes(range(256))), [("Content-Encoding", "gzip")])
        elif self.path == "/slow":
            time.sleep(1)
            self.reply(200, b"slow")
        elif self.path == "/forbidden":
            self.reply(403, b"denied")
        elif self.path == "/error":
            self.reply(503, b"busy")
        else:
            self.reply(200, self.path.encode())

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.server.seen.append((self.command, self.path, body))
        self.reply(200, body, [("Content-Type", "application/octet-stream")])


class UpstreamRelay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.release_dir = Path(_TMP.name) / "releases"
        cls.release_dir.mkdir()
        from relay_agent.packages import write_release
        windows = cls.release_dir / "fixture-windows.exe"
        windows.write_bytes(PlatformReleases.windows_gui_fixture())
        linux = cls.release_dir / "fixture-linux"
        linux_data = bytearray(64)
        linux_data[:6] = b"\x7fELF\x02\x01"
        linux_data[18:20] = (62).to_bytes(2, "little")
        linux.write_bytes(linux_data)
        write_release("windows-x64", windows, cls.release_dir)
        write_release("linux-x64", linux, cls.release_dir)
        override = os.getenv("TVK_RELAY_STANDALONE_BINARY")
        if override:
            platform = "windows-x64" if sys.platform == "win32" else "linux-x64"
            write_release(platform, override, cls.release_dir)
        cls.release_patch = patch("relay_agent.packages.RELEASES", cls.release_dir)
        cls.release_patch.start()
        cls.origin = ThreadingHTTPServer(("127.0.0.1", 0), Origin)
        cls.origin.daemon_threads = True
        cls.origin.seen = []
        threading.Thread(target=cls.origin.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.origin.server_port}"
        hub.start("127.0.0.1", 0)
        cls.relay_url = f"ws://127.0.0.1:{hub.port}/upstream-relay"
        cls.api = TestClient(app)
        token = cls.api.post("/admin/api/login", json={"username": "admin", "password": "admin888"}).json()["token"]
        cls.headers = {"Authorization": "Bearer " + token}

        async def echo(socket):
            async for data in socket:
                await socket.send(data)

        async def start_echo():
            return await serve(echo, "127.0.0.1", 0)
        cls.echo = hub.submit(start_echo()).result(3)
        cls.ws_url = f"ws://127.0.0.1:{cls.echo.sockets[0].getsockname()[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.release_patch.stop()
        cls.api.close()
        cls.echo.close()
        hub.stop()
        cls.origin.shutdown()
        cls.origin.server_close()

    def setUp(self):
        db.execute("DELETE FROM service_settings")
        db.execute("DELETE FROM relay_clients")
        self.origin.seen.clear()
        settings.update({"upstream_proxy_type": "relay", "upstream_relay_token": TOKEN,
                         "upstream_relay_agent": "cloud-1", "upstream_relay_url": self.relay_url})
        self.agent_futures = []
        self.config_dir = tempfile.TemporaryDirectory(prefix="tvk-pairing-")

    def tearDown(self):
        for future in self.agent_futures:
            future.cancel()
        self.wait_for(lambda: not hub.status()["agents"])
        db.execute("DELETE FROM service_settings")
        db.execute("DELETE FROM relay_clients")
        self.config_dir.cleanup()

    def wait_for(self, predicate, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.02)
        self.fail("Timed out waiting for local relay state")

    def start_agent(self, **overrides):
        config = dict(server_url=self.relay_url, agent_id="cloud-1", token=TOKEN, concurrency=16)
        config.update(overrides)
        fast_heartbeat = config.pop("heartbeat_interval", None)
        agent = Agent(config, config_path=Path(self.config_dir.name) / (config["agent_id"] + ".json"))
        if fast_heartbeat is not None:
            agent.config["heartbeat_interval"] = fast_heartbeat
        future = hub.submit(agent.run_once())
        self.agent_futures.append(future)
        self.wait_for(lambda: hasattr(agent, "last_ack") and
                      any(a["agent_id"] == agent.config["agent_id"] for a in hub.status()["agents"]))
        return agent, future

    def test_sync_and_async_preserve_binary_headers_cookies_and_compression(self):
        self.start_agent()
        with patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:1", "ALL_PROXY": "http://127.0.0.1:1"}):
            with upstream.client(timeout=2, follow_redirects=True) as client:
                response = client.get(self.base + "/redirect")
                self.assertIn("one=1", response.text)
                self.assertIn("two=2", response.text)
                self.assertEqual(client.get(self.base + "/gzip").content, b"binary-body-" + bytes(range(256)))
                self.assertEqual(len(response.history[0].headers.get_list("set-cookie")), 2)
            async def requests():
                # A synchronous upstream call inside an async route must not deadlock the relay.
                with upstream.client(timeout=2) as synchronous:
                    self.assertEqual(synchronous.get(self.base + "/sync-in-async").text, "/sync-in-async")
                async with upstream.async_client(timeout=2) as client:
                    body = bytes(range(256)) + b"\x00\xff"
                    response = await client.post(self.base + "/binary?x=%2F", content=body)
                    self.assertEqual(response.content, body)
                    self.assertEqual(response.extensions["upstream_route"], "relay")
                    results = await asyncio.gather(*(client.get(self.base + f"/request-{index}") for index in range(12)))
                    self.assertEqual([r.text for r in results], [f"/request-{index}" for index in range(12)])
                    self.assertEqual((await client.get(self.base + "/cookie")).text, "")
                    self.assertEqual((await client.get(self.base + "/gzip")).content, b"binary-body-" + bytes(range(256)))
            asyncio.run(requests())

    def test_websocket_text_binary_and_close_round_trip(self):
        self.start_agent()
        async def session():
            socket = await upstream.websocket_connect(self.ws_url, open_timeout=2,
                additional_headers={"Cookie": "test=1"}, ping_interval=None, max_size=2 ** 22)
            await socket.send("hello")
            self.assertEqual(await asyncio.wait_for(socket.recv(), 2), "hello")
            await socket.send(b"\x00\xff")
            self.assertEqual(await asyncio.wait_for(socket.recv(), 2), b"\x00\xff")
            await socket.close()
        asyncio.run(session())
        self.wait_for(lambda: not hub.status()["agents"][0]["websockets"])

    def test_intermediary_sees_only_encrypted_pairing_http_websocket_and_heartbeats(self):
        captured = []
        async def reverse_proxy(socket):
            async with connect(self.relay_url, proxy=None) as origin:
                async def forward(source, destination):
                    async for data in source:
                        captured.append(data)
                        await destination.send(data)
                tasks = [asyncio.create_task(forward(socket, origin)), asyncio.create_task(forward(origin, socket))]
                try:
                    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
        async def serve_proxy():
            return await serve(reverse_proxy, "127.0.0.1", 0)
        proxy = hub.submit(serve_proxy()).result(3)
        try:
            proxy_url = f"ws://127.0.0.1:{proxy.sockets[0].getsockname()[1]}/upstream-relay"
            agent, future = self.start_agent(server_url=proxy_url, heartbeat_interval=1)
            payload = b"private-account-ticket-and-content-123456"
            with upstream.client(timeout=2) as client:
                self.assertEqual(client.post(self.base + "/secret-http", content=payload,
                    headers={"Cookie": "private-cookie-987654"}).content, payload)
            async def exchange():
                socket = await upstream.websocket_connect(self.ws_url, open_timeout=2)
                await socket.send("private-websocket-56789")
                self.assertEqual(await socket.recv(), "private-websocket-56789")
                await socket.close()
            asyncio.run(exchange())
            before = agent.last_ack
            self.wait_for(lambda: agent.last_ack > before)
            public = [json.loads(frame) for frame in captured if isinstance(frame, str)]
            self.assertEqual(len(public), 2)
            self.assertTrue(all(message["type"] == "secure_hello" and message["version"] == VERSION for message in public))
            wire = b"\n".join(frame.encode() if isinstance(frame, str) else frame for frame in captured)
            import base64
            for secret in (TOKEN.encode(), agent.config["auth_key"].encode(), payload, base64.b64encode(payload),
                           b"private-cookie-987654", b"private-websocket-56789", b'"auth_key"', b'"pair_ack"'):
                self.assertNotIn(secret, wire)
            self.assertTrue(all(frame.startswith(b"TVK3") for frame in captured if isinstance(frame, bytes)))
            status = hub.status()["agents"][0]
            self.assertEqual((status["protocol"], status["encryption"]), (VERSION, "AES-256-GCM"))
            future.cancel()
            self.wait_for(lambda: not hub.peers)
        finally:
            async def close_proxy():
                proxy.close()
                await proxy.wait_closed()
            hub.submit(close_proxy()).result(4)

    def test_authenticated_connection_rejects_plaintext_and_replayed_frames(self):
        for replay in (False, True):
            with self.subTest(replay=replay):
                agent, future = self.start_agent(agent_id="replay-test-" + str(replay))
                async def attack():
                    if replay:
                        frame = agent.control.cipher.seal({"type": "heartbeat"})
                        await agent.control.socket.send(frame)
                        await agent.control.socket.send(frame)
                    else:
                        await agent.control.socket.send('{"type":"heartbeat"}')
                hub.submit(attack()).result(3)
                self.wait_for(lambda: not hub.peers)
                with self.assertRaises((ConnectionClosed, RelayProtocolError)):
                    future.result(4)
                self.assertEqual(self.origin.seen, [])

    def test_wss_validates_certificate_and_does_not_fall_back_to_ws(self):
        import datetime
        import ipaddress
        import ssl
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from server.relay import RelayHub
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "relay test")])
        now = datetime.datetime.now(datetime.timezone.utc)
        certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=1))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
            .sign(key, hashes.SHA256()))
        folder = Path(self.config_dir.name)
        cert_path, key_path = folder / "cert.pem", folder / "key.pem"
        cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
        key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        listener = RelayHub()
        running = None
        try:
            with patch.dict(os.environ, TVK_RELAY_TLS_CERT=str(cert_path), TVK_RELAY_TLS_KEY=str(key_path)):
                listener.start("127.0.0.1", 0)
            url = f"wss://127.0.0.1:{listener.port}/upstream-relay"
            invalid = Agent(dict(server=url, pairing_key=TOKEN), config_path=folder / "untrusted.json")
            with self.assertRaises(ssl.SSLCertVerificationError):
                listener.submit(invalid.run_once()).result(5)
            with patch.dict(os.environ, SSL_CERT_FILE=str(cert_path)):
                mismatch = Agent(dict(server=url.replace("127.0.0.1", "localhost"), pairing_key=TOKEN), config_path=folder / "mismatch.json")
                with self.assertRaises(ssl.SSLCertVerificationError):
                    listener.submit(mismatch.run_once()).result(5)
                agent = Agent(dict(server=url, pairing_key=TOKEN), config_path=folder / "tls.json")
                running = listener.submit(agent.run_once())
                self.wait_for(lambda: bool(listener.status()["agents"]))
                self.assertEqual(listener.status()["agents"][0]["encryption"], "AES-256-GCM")
                self.assertEqual(agent.config["server_url"], url)
                self.assertEqual(len(db.rows("SELECT * FROM relay_clients")), 1)
        finally:
            if running:
                running.cancel()
            listener.stop()

    def test_offline_relay_falls_back_only_when_policy_allows(self):
        with upstream.client(timeout=0.2) as client:
            with self.assertRaises(httpx.ConnectError):
                client.get(self.base + "/must-not-arrive")
        self.assertEqual(self.origin.seen, [])
        settings.update({"upstream_proxy_mode": "proxy_first"})
        with upstream.client(timeout=1) as client:
            response = client.get(self.base + "/fallback")
        self.assertEqual(response.text, "/fallback")
        self.assertEqual(response.extensions["upstream_route"], "direct")

    def test_business_failure_switches_between_direct_and_real_relay(self):
        self.start_agent()
        # Only the local direct transport is simulated; relay requests reach
        # the real agent and HTTP origin with the identical POST payload.
        body = b"vid=q4100dpkd26&defn=hd"
        for mode in ("direct_first", "proxy_first", "proxy_only"):
            settings.update({"upstream_proxy_mode": mode})
            for asynchronous in (False, True):
                with self.subTest(mode=mode, asynchronous=asynchronous):
                    self.origin.seen.clear()
                    direct = []
                    def handle(request):
                        direct.append(request.content)
                        if mode == "direct_first":
                            return httpx.Response(200, json=REGION_FAILURE)
                        return httpx.Response(200, content=b"direct-success")
                    with patch("httpx.HTTPTransport", return_value=httpx.MockTransport(handle)), patch("httpx.AsyncHTTPTransport", return_value=httpx.MockTransport(handle)):
                        payload = body if mode == "direct_first" else json.dumps(REGION_FAILURE).encode()
                        def fetch():
                            with upstream.client(timeout=2) as client:
                                return client.post(self.base + "/video", content=payload)
                        async def afetch():
                            async with upstream.async_client(timeout=2) as client:
                                return await client.post(self.base + "/video", content=payload)
                        response = asyncio.run(afetch()) if asynchronous else fetch()
                    self.assertEqual(self.origin.seen, [("POST", "/video", payload)])
                    self.assertEqual(direct, [] if mode == "proxy_only" else [payload])
                    if mode == "proxy_first":
                        self.assertEqual(response.content, b"direct-success")
                        self.assertEqual(response.extensions["upstream_route"], "direct")
                    else:
                        self.assertEqual(response.content, payload)
                        self.assertEqual(response.extensions["upstream_route"], "relay")

    def test_network_timeouts_cancel_remote_tasks(self):
        agent, _ = self.start_agent()
        async def fetch():
            async with upstream.async_client(timeout=0.1) as client:
                with self.assertRaises(httpx.ReadTimeout):
                    await client.get(self.base + "/slow")
        asyncio.run(fetch())
        self.wait_for(lambda: not agent.tasks and hub.status()["agents"][0]["pending"] == 0)

    def test_caller_cancellation_cleans_pending_and_agent_tasks(self):
        agent, _ = self.start_agent()
        async def cancel():
            async with upstream.async_client(timeout=5) as client:
                task = asyncio.create_task(client.get(self.base + "/slow"))
                for _ in range(100):
                    if self.origin.seen:
                        break
                    await asyncio.sleep(0.02)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
        asyncio.run(cancel())
        self.wait_for(lambda: not agent.tasks and hub.status()["agents"][0]["pending"] == 0)

    def test_disconnect_fails_pending_request_without_replaying(self):
        self.start_agent()
        async def fetch():
            async with upstream.async_client(timeout=5) as client:
                task = asyncio.create_task(client.get(self.base + "/slow"))
                for _ in range(100):
                    if self.origin.seen:
                        break
                    await asyncio.sleep(0.02)
                async def drop():
                    await hub.peers["cloud-1"].socket.close()
                await asyncio.wrap_future(hub.submit(drop()))
                with self.assertRaises(httpx.ConnectError):
                    await asyncio.wait_for(task, 2)
        asyncio.run(fetch())
        self.assertEqual(len(self.origin.seen), 1)

    def test_application_heartbeat_keeps_idle_reverse_proxy_connection_alive(self):
        async def reverse_proxy(socket):
            async with connect(self.relay_url, proxy=None) as origin:
                async def forward(source, destination):
                    while True:
                        data = await asyncio.wait_for(source.recv(), 1.8)
                        await destination.send(data)
                tasks = [asyncio.create_task(forward(socket, origin)), asyncio.create_task(forward(origin, socket))]
                try:
                    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
        async def serve_proxy():
            return await serve(reverse_proxy, "127.0.0.1", 0, ping_interval=None)
        proxy = hub.submit(serve_proxy()).result(3)
        try:
            proxy_url = f"ws://127.0.0.1:{proxy.sockets[0].getsockname()[1]}/upstream-relay"
            # Internal fixture shortens heartbeat; public config enforces >=5s.
            agent, future = self.start_agent(server_url=proxy_url, heartbeat_interval=1)
            before = agent.last_ack
            self.wait_for(lambda: agent.last_ack > before + 2, timeout=4)
            self.assertFalse(future.done())
            with upstream.client(timeout=2) as client:
                self.assertEqual(client.get(self.base + "/after-idle").text, "/after-idle")
        finally:
            async def close_proxy():
                proxy.close()
                await proxy.wait_closed()
            hub.submit(close_proxy()).result(4)

    def test_agent_automatically_reconnects_after_connection_is_closed(self):
        agent = Agent(dict(server_url=self.relay_url, agent_id="cloud-1", token=TOKEN),
                      config_path=Path(self.config_dir.name) / "reconnect.json")
        future = hub.submit(agent.run())
        self.agent_futures.append(future)
        self.wait_for(lambda: bool(hub.status()["agents"]))
        original = hub.peers["cloud-1"]
        issued = agent.config["auth_key"]
        settings.update({"upstream_relay_token": "b" * 64})
        async def close():
            await original.socket.close(1012, "Simulated edge restart")
        hub.submit(close()).result(3)
        self.wait_for(lambda: bool(hub.status()["agents"]) and hub.peers["cloud-1"] is not original, timeout=5)
        self.assertEqual(agent.config["auth_key"], issued)
        with upstream.client(timeout=2) as client:
            self.assertEqual(client.get(self.base + "/after-reconnect").text, "/after-reconnect")

    def test_idle_connection_age_rotates_without_replaying(self):
        agent, future = self.start_agent(heartbeat_interval=1, max_connection_age=1)
        future.result(4)
        self.assertFalse(agent.tasks)
        self.wait_for(lambda: not hub.status()["agents"])

    def test_websocket_direct_first_falls_back_to_relay_and_proxy_only_stays_closed(self):
        from unittest.mock import AsyncMock
        self.start_agent()
        settings.update({"upstream_proxy_mode": "direct_first"})
        async def open_session():
            with patch("websockets.connect", new=AsyncMock(side_effect=OSError("direct failed"))) as direct:
                socket = await upstream.websocket_connect(self.ws_url, open_timeout=2)
                await socket.send("fallback")
                self.assertEqual(await asyncio.wait_for(socket.recv(), 2), "fallback")
                await socket.close()
                direct.assert_awaited_once()
            settings.update({"upstream_proxy_mode": "proxy_only", "upstream_relay_token": "x" * 64})
            hub.revoke("cloud-1")
            with patch("websockets.connect", new=AsyncMock()) as direct:
                with self.assertRaises(httpx.ConnectError):
                    await upstream.websocket_connect(self.ws_url, open_timeout=2)
                direct.assert_not_called()
        asyncio.run(open_session())

    def test_upstream_websocket_403_is_not_retried_directly(self):
        from unittest.mock import AsyncMock
        self.start_agent()
        settings.update({"upstream_proxy_mode": "proxy_first"})
        async def reject(socket, request):
            return socket.respond(403, "Denied")
        async def start_server():
            return await serve(lambda socket: socket.close(), "127.0.0.1", 0, process_request=reject)
        forbidden = hub.submit(start_server()).result(3)
        try:
            url = f"ws://127.0.0.1:{forbidden.sockets[0].getsockname()[1]}"
            async def open_session():
                with patch("websockets.connect", new=AsyncMock()) as direct:
                    with self.assertRaises(httpx.ConnectError) as caught:
                        await upstream.websocket_connect(url, open_timeout=2)
                    self.assertEqual(caught.exception.response.status_code, 403)
                    direct.assert_not_called()
            asyncio.run(open_session())
        finally:
            async def close_server():
                forbidden.close()
                await forbidden.wait_closed()
            hub.submit(close_server()).result(3)

    def test_pairing_rotation_preserves_online_reconnecting_and_persistent_clients(self):
        async def rejected(key, ident="cloud-1", field="pairing_key", version=VERSION):
            async with connect(self.relay_url, proxy=None) as socket:
                with self.assertRaises((ConnectionClosed, RelayProtocolError)):
                    if version == VERSION:
                        channel = await client_handshake(socket, ident, credential_secret(key),
                            "pair" if field == "pairing_key" else "auth")
                        await channel.recv()
                    else:
                        await socket.send(json.dumps({"type": "auth", "version": version, "agent_id": ident, field: key}))
                        await socket.recv()
        asyncio.run(rejected("wrong"))
        asyncio.run(rejected(TOKEN, field="token", version=1))
        self.assertEqual(hub.status()["agents"], [])
        agent, future = self.start_agent()
        path = agent.config_path
        stored = load_config(path)
        issued = stored["auth_key"]
        self.assertNotEqual(issued, TOKEN)
        self.assertEqual(stored["pairing_key"], "")
        self.assertNotIn("token", stored)
        self.assertEqual(stored["auth_server"], self.relay_url)
        record = db.row("SELECT * FROM relay_clients WHERE agent_id='cloud-1'")
        import hashlib
        self.assertEqual(record["key_hash"], hashlib.sha256(issued.encode()).hexdigest())
        self.assertNotIn(issued, json.dumps(record))
        asyncio.run(rejected(TOKEN))
        peer = hub.peers["cloud-1"]
        settings.update({"upstream_relay_token": "b" * 64})
        self.assertIs(hub.peers["cloud-1"], peer)
        self.assertEqual(len(hub.status()["agents"]), 1)
        with upstream.client(timeout=2) as client:
            self.assertEqual(client.get(self.base + "/after-rotation").text, "/after-rotation")
        asyncio.run(rejected(TOKEN, "new-client"))
        other, _ = self.start_agent(agent_id="new-client", pairing_key="b" * 64)
        self.assertNotEqual(other.config["auth_key"], issued)
        future.cancel()
        self.wait_for(lambda: "cloud-1" not in hub.peers)
        # Re-initializing schema leaves credentials intact, just as server restart does.
        db.init_db(seed=False)
        settings.update({"upstream_relay_token": "", "upstream_proxy_type": "relay"})
        resumed, _ = self.start_agent(**stored)
        self.assertEqual(resumed.config["auth_key"], issued)
        self.assertEqual(db.row("SELECT paired_at FROM relay_clients WHERE agent_id='cloud-1'")["paired_at"], record["paired_at"])

    def test_revoke_client_requires_admin_and_invalidates_only_its_credential(self):
        agent, future = self.start_agent()
        other, _ = self.start_agent(agent_id="cloud-2")
        url = "/admin/api/upstream-relay/clients/cloud-1"
        self.assertEqual(self.api.delete(url).status_code, 401)
        self.assertEqual(self.api.delete(url, headers=self.headers).status_code, 200)
        self.wait_for(lambda: "cloud-1" not in hub.peers)
        self.assertIn("cloud-2", hub.peers)
        self.assertEqual(self.api.delete(url + "-missing", headers=self.headers).status_code, 404)
        async def rejected(fields):
            async with connect(self.relay_url, proxy=None) as socket:
                with self.assertRaises((ConnectionClosed, RelayProtocolError)):
                    field, key = next(iter(fields.items()))
                    channel = await client_handshake(socket, "cloud-1", credential_secret(key),
                        "auth" if field == "auth_key" else "pair")
                    await channel.recv()
        asyncio.run(rejected({"auth_key": agent.config["auth_key"]}))
        asyncio.run(rejected({"pairing_key": TOKEN}))
        status = self.api.get("/admin/api/upstream-relay/status", headers=self.headers).json()
        self.assertTrue(next(c for c in status["clients"] if c["agent_id"] == "cloud-1")["revoked_at"])
        for secret in (TOKEN, agent.config["auth_key"], other.config["auth_key"]):
            self.assertNotIn(secret, json.dumps(status))

    def test_delete_revoked_client_requires_admin_and_keeps_old_credential_invalid(self):
        agent, _ = self.start_agent()
        other, _ = self.start_agent(agent_id="cloud-2")
        other_record = db.row("SELECT * FROM relay_clients WHERE agent_id='cloud-2'")
        url = "/admin/api/upstream-relay/clients/cloud-1"
        self.assertEqual(self.api.delete(url, headers=self.headers).status_code, 200)
        self.wait_for(lambda: "cloud-1" not in hub.peers)
        self.assertEqual(self.api.delete(url + "/record").status_code, 401)
        self.assertIsNotNone(db.row("SELECT * FROM relay_clients WHERE agent_id='cloud-1'"))
        response = self.api.delete(url + "/record", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["code"], 0)
        self.assertIsNone(db.row("SELECT * FROM relay_clients WHERE agent_id='cloud-1'"))
        status = self.api.get("/admin/api/upstream-relay/status", headers=self.headers).json()
        self.assertEqual([client["agent_id"] for client in status["clients"]], ["cloud-2"])
        self.assertEqual([client["agent_id"] for client in status["agents"]], ["cloud-2"])
        self.assertEqual(db.row("SELECT * FROM relay_clients WHERE agent_id='cloud-2'"), other_record)
        self.assertEqual(self.api.delete(url + "/record", headers=self.headers).status_code, 404)

        async def rejected():
            async with connect(self.relay_url, proxy=None) as socket:
                with self.assertRaises((ConnectionClosed, RelayProtocolError)):
                    channel = await client_handshake(socket, "cloud-1", credential_secret(agent.config["auth_key"]), "auth")
                    await channel.recv()
        asyncio.run(rejected())
        with upstream.client(timeout=2) as client:
            self.assertEqual(client.get(self.base + "/after-delete").text, "/after-delete")
        self.assertEqual(hub.peers["cloud-2"].key_hash, credential_secret(other.config["auth_key"]).hex())

    def test_delete_client_record_requires_revocation_even_when_offline(self):
        _, future = self.start_agent()
        url = "/admin/api/upstream-relay/clients/cloud-1/record"
        original = db.row("SELECT * FROM relay_clients WHERE agent_id='cloud-1'")
        response = self.api.delete(url, headers=self.headers)
        self.assertEqual(response.status_code, 409)
        self.assertIn("请先撤销", response.json()["msg"])
        self.assertIn("cloud-1", hub.peers)
        self.assertEqual(db.row("SELECT * FROM relay_clients WHERE agent_id='cloud-1'"), original)
        future.cancel()
        self.wait_for(lambda: "cloud-1" not in hub.peers)
        self.assertEqual(self.api.delete(url, headers=self.headers).status_code, 409)
        self.assertEqual(db.row("SELECT * FROM relay_clients WHERE agent_id='cloud-1'"), original)
        db.execute("INSERT INTO relay_clients(agent_id,key_hash,created_at) VALUES(?,?,?)", ("pending", "00" * 32, 1))
        for agent_id in ("missing", "pending"):
            with self.subTest(agent_id=agent_id):
                response = self.api.delete("/admin/api/upstream-relay/clients/" + agent_id + "/record", headers=self.headers)
                self.assertEqual(response.status_code, 404)
        self.assertIsNotNone(db.row("SELECT * FROM relay_clients WHERE agent_id='pending'"))

    def test_pairing_requires_saved_credential_and_recovers_lost_ack(self):
        async def interrupted():
            async with connect(self.relay_url, proxy=None) as socket:
                channel = await client_handshake(socket, "cloud-1", credential_secret(TOKEN), "pair")
                response = await channel.recv()
                self.assertEqual(response["type"], "paired")
                self.assertEqual(hub.status()["agents"], [])
                return response["auth_key"]
        issued = asyncio.run(interrupted())
        self.wait_for(lambda: not hub.authenticating)
        self.assertFalse(db.row("SELECT paired_at FROM relay_clients WHERE agent_id='cloud-1'")["paired_at"])
        settings.update({"upstream_relay_token": "b" * 64})
        agent, _ = self.start_agent(auth_key=issued, auth_server=self.relay_url)
        self.assertEqual(agent.config["auth_key"], issued)
        self.assertTrue(db.row("SELECT paired_at FROM relay_clients WHERE agent_id='cloud-1'")["paired_at"])

    def test_failed_credential_save_does_not_activate_client(self):
        path = Path(self.config_dir.name) / "save-failure.json"
        config = dict(server_url=self.relay_url, agent_id="cloud-1", pairing_key=TOKEN)
        agent = Agent(config, config_path=path)
        original = save_config
        def saving(path, values):
            if values.get("auth_key"):
                raise PermissionError("read-only configuration")
            original(path, values)
        with patch("relay_agent.agent.save_config", side_effect=saving):
            with self.assertRaises(PermissionError):
                hub.submit(agent.run_once()).result(5)
        self.assertEqual(hub.status()["agents"], [])
        self.assertNotIn("auth_key", load_config(path))
        self.assertFalse(db.row("SELECT paired_at FROM relay_clients WHERE agent_id='cloud-1'")["paired_at"])
        # Same saved identity may retry after the storage issue is fixed.
        self.start_agent(**load_config(path))

    def test_pairing_key_cannot_replace_an_existing_offline_client(self):
        agent, future = self.start_agent()
        issued = agent.config["auth_key"]
        future.cancel()
        self.wait_for(lambda: not hub.peers)
        async def rejected(fields):
            async with connect(self.relay_url, proxy=None) as socket:
                with self.assertRaises((ConnectionClosed, RelayProtocolError)):
                    if len(fields) == 1:
                        field, key = next(iter(fields.items()))
                        channel = await client_handshake(socket, "cloud-1", credential_secret(key),
                            "auth" if field == "auth_key" else "pair")
                        await channel.recv()
                    else:
                        await socket.send(json.dumps(dict(type="auth", version=2, agent_id="cloud-1", **fields)))
                        await socket.recv()
        for fields in ({"pairing_key": TOKEN}, {"auth_key": "x" * 64},
                       {"pairing_key": TOKEN, "auth_key": issued}, {}):
            asyncio.run(rejected(fields))
        self.start_agent(**load_config(agent.config_path))

    def test_credential_authentication_survives_listener_restart(self):
        from server.relay import RelayHub
        listener = RelayHub()
        listener.start("127.0.0.1", 0)
        port = listener.port
        path = Path(self.config_dir.name) / "restart.json"
        config = dict(server=f"ws://127.0.0.1:{port}", pairing_key=TOKEN)
        running = None
        try:
            agent = Agent(config, config_path=path)
            running = listener.submit(agent.run_once())
            self.wait_for(lambda: bool(listener.status()["agents"]))
            issued = load_config(path)["auth_key"]
            listener.stop()
            settings.update({"upstream_relay_token": "b" * 64})
            listener = RelayHub()
            listener.start("127.0.0.1", port)
            agent = Agent(load_config(path), config_path=path)
            running = listener.submit(agent.run_once())
            self.wait_for(lambda: bool(listener.status()["agents"]))
            self.assertEqual(agent.config["auth_key"], issued)
        finally:
            if running:
                running.cancel()
            listener.stop()

    def test_agent_host_allowlist_does_not_contact_disallowed_destination(self):
        self.start_agent(allowed_hosts=["allowed.invalid"])
        with upstream.client(timeout=1) as client:
            with self.assertRaises(httpx.ConnectError):
                client.get(self.base + "/must-not-arrive")
        self.assertEqual(self.origin.seen, [])

    def test_status_package_auth_and_visible_pairing_key(self):
        self.assertEqual(self.api.get("/admin/api/upstream-relay/status").status_code, 401)
        self.assertEqual(self.api.post("/admin/api/upstream-relay/package").status_code, 401)
        self.start_agent()
        db.execute("DELETE FROM service_settings WHERE key IN ('upstream_relay_url', 'upstream_relay_agent')")
        status = self.api.get("/admin/api/upstream-relay/status", headers=self.headers).json()
        self.assertEqual(status["agents"][0]["agent_id"], "cloud-1")
        self.assertEqual(status["selected_agent"], "cloud-1")
        snapshot = self.api.get("/admin/api/system-settings", headers=self.headers).json()
        item = next(item for group in snapshot["groups"] for item in group["items"] if item["key"] == "upstream_relay_token")
        self.assertEqual(item["type"], "text")
        self.assertEqual(item["value"], TOKEN)
        self.assertNotIn(TOKEN, _log_preview(json.dumps(snapshot).encode(), 100000))
        proxy_group = next(group for group in snapshot["groups"] if group["name"] == "上游代理")
        self.assertEqual([item["key"] for item in proxy_group["items"] if item["key"].startswith("upstream_relay_")], ["upstream_relay_token"])
        self.assertNotIn(TOKEN, _log_preview(json.dumps({"upstream_relay_token": TOKEN}).encode(), 2000))
        from relay_agent.packages import verify_executable
        for platform in ("windows-x64", "linux-x64"):
            with self.subTest(platform=platform):
                params = {} if platform == "windows-x64" else {"platform": platform}
                package = self.api.post("/admin/api/upstream-relay/package", headers=self.headers, params=params)
                self.assertEqual(package.status_code, 200, package.text[:100] if package.status_code != 200 else "")
                self.assertEqual(package.headers["cache-control"], "no-store")
                self.assertIn(f"tvk-relay-{platform}.zip", package.headers["content-disposition"])
                with zipfile.ZipFile(io.BytesIO(package.content)) as archive:
                    config = json.loads(archive.read("config.json"))
                    self.assertEqual(config["pairing_key"], TOKEN)
                    self.assertNotIn("auth_key", config)
                    self.assertNotIn("token", config)
                    self.assertEqual(config["server"], "wss://testserver/upstream-relay")
                    self.assertNotIn("agent_id", config)
                    self.assertTrue(config["auto_connect"])
                    self.assertEqual(config["autostart"], platform == "windows-x64")
                    name = "tvk-relay.exe" if platform == "windows-x64" else "tvk-relay"
                    verify_executable(archive.read(name), platform)
                    expected = {name, "config.json", "README.md"}
                    if platform == "linux-x64":
                        expected.update({"start.sh", "tvk-relay.service"})
                        self.assertEqual((archive.getinfo(name).external_attr >> 16) & 0o777, 0o755)
                        self.assertEqual((archive.getinfo("start.sh").external_attr >> 16) & 0o777, 0o755)
                        self.assertNotIn(b"\r", archive.read("start.sh"))
                    self.assertEqual(set(archive.namelist()), expected)
        response = self.api.patch("/admin/api/system-settings", headers=self.headers,
                                  json={"upstream_relay_token": settings.SECRET_MASK})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(settings.get("upstream_relay_token"), TOKEN)

    def test_download_includes_browser_origin_port_and_explicit_relay_override(self):
        db.execute("DELETE FROM service_settings WHERE key='upstream_relay_url'")
        for origin, endpoint in (("https://tv.example.com", "wss://tv.example.com/upstream-relay"),
                                 ("https://tv.example.com:8443", "wss://tv.example.com:8443/upstream-relay"),
                                 ("http://127.0.0.1:18710", "wss://127.0.0.1:18710/upstream-relay"),
                                 ("ws://tv.example.com", "wss://tv.example.com/upstream-relay")):
            response = self.api.post("/admin/api/upstream-relay/package", headers=self.headers, json={"server": origin})
            self.assertEqual(response.status_code, 200)
            with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
                self.assertEqual(json.loads(archive.read("config.json"))["server"], endpoint)
        for body in ({"server": "https://user:secret@host"}, {"server": "https://host/other"}, {"server": 123}, []):
            response = self.api.post("/admin/api/upstream-relay/package", headers=self.headers, json=body)
            self.assertEqual(response.status_code, 400)
        response = self.api.post("/admin/api/upstream-relay/package", headers=self.headers, content="{")
        self.assertEqual(response.status_code, 400)
        settings.update({"upstream_relay_url": "wss://relay.example.com:8443/upstream-relay"})
        response = self.api.post("/admin/api/upstream-relay/package", headers=self.headers, json={"server": "https://tv.example.com"})
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            self.assertEqual(json.loads(archive.read("config.json"))["server"], "wss://relay.example.com:8443/upstream-relay")
        settings.update({"upstream_relay_url": "ws://relay.example.com:18711/upstream-relay"})
        response = self.api.post("/admin/api/upstream-relay/package", headers=self.headers, json={"server": "https://tv.example.com"})
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            self.assertEqual(json.loads(archive.read("config.json"))["server"], "ws://relay.example.com:18711/upstream-relay")

    def test_download_validation_and_missing_binary_never_returns_sources(self):
        response = self.api.post("/admin/api/upstream-relay/package?platform=../other", headers=self.headers)
        self.assertEqual(response.status_code, 400)
        with tempfile.TemporaryDirectory() as directory, patch("relay_agent.packages.RELEASES", Path(directory)):
            for platform in ("windows-x64", "linux-x64"):
                response = self.api.post("/admin/api/upstream-relay/package", headers=self.headers, params={"platform": platform})
                self.assertEqual(response.status_code, 503)
                self.assertIn("程序包缺失或损坏", response.json()["msg"])
                self.assertNotIn(TOKEN, response.text)
        settings.update({"upstream_relay_token": ""})
        response = self.api.post("/admin/api/upstream-relay/package", headers=self.headers)
        self.assertEqual(response.status_code, 400)

    @unittest.skipUnless(sys.platform in ("win32", "linux")
                         and os.getenv("TVK_RELAY_STANDALONE_BINARY"),
                         "Set TVK_RELAY_STANDALONE_BINARY to run standalone executable test")
    def test_downloaded_executable_runs_without_system_python(self):
        platform = "windows-x64" if sys.platform == "win32" else "linux-x64"
        package = self.api.post("/admin/api/upstream-relay/package", headers=self.headers, params={"platform": platform})
        self.assertEqual(package.status_code, 200)
        with tempfile.TemporaryDirectory(prefix="tvk download ") as directory:
            folder = Path(directory) / "云电脑 独立程序"
            folder.mkdir()
            with zipfile.ZipFile(io.BytesIO(package.content)) as archive:
                archive.extractall(folder)
            config = json.loads((folder / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(config["pairing_key"], TOKEN)
            config.update(server=self.relay_url, heartbeat_interval=5)
            save_config(folder / "config.json", config)
            binary = folder / ("tvk-relay.exe" if platform == "windows-x64" else "tvk-relay")
            binary.chmod(0o755)
            child_env = dict(os.environ)
            child_env["PATH"] = str(Path(os.environ["SystemRoot"]) / "System32") if os.name == "nt" else "/no-python"
            for key in ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV"):
                child_env.pop(key, None)
            options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
            process = subprocess.Popen([str(binary), "--no-gui"], cwd=directory, env=child_env,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **options)
            try:
                self.wait_for(lambda: bool(hub.status()["agents"]), timeout=30)
                self.assertIsNone(process.poll())
                paired = load_config(folder / "config.json")
                self.assertTrue(paired.get("auth_key"))
                self.assertEqual(paired["pairing_key"], "")
                settings.update({"upstream_relay_token": "b" * 64})
                old_peer = next(iter(hub.peers.values()))
                async def close_edge():
                    await old_peer.socket.close(1012, "Simulated edge restart")
                hub.submit(close_edge()).result(4)
                self.wait_for(lambda: bool(hub.status()["agents"]) and next(iter(hub.peers.values())) is not old_peer, timeout=15)
                self.assertEqual(load_config(folder / "config.json")["auth_key"], paired["auth_key"])
                with upstream.client(timeout=5) as client:
                    body = bytes(range(256)) + b"\x00\xff"
                    self.assertEqual(client.post(self.base + "/downloaded-exe", content=body).content, body)
                    self.assertEqual(client.get(self.base + "/gzip").content, b"binary-body-" + bytes(range(256)))
                async def exchange():
                    socket = await upstream.websocket_connect(self.ws_url, open_timeout=5)
                    try:
                        for data in ("downloaded executable websocket", b"\x00\xff"):
                            await socket.send(data)
                            self.assertEqual(await asyncio.wait_for(socket.recv(), 5), data)
                    finally:
                        await socket.close()
                asyncio.run(exchange())
            finally:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                                   capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
                else:
                    process.terminate()
                process.wait(timeout=10)
                self.wait_for(lambda: not hub.status()["agents"])
                if os.name == "nt":
                    # Windows can retain the executable mapping briefly after
                    # taskkill has returned and the process handle is signaled.
                    def release_binary():
                        try:
                            binary.unlink()
                            return True
                        except PermissionError:
                            return False
                    self.wait_for(release_binary, timeout=10)

    def test_only_address_and_key_automatically_select_online_agent(self):
        settings.update({"upstream_relay_agent": "old-node-no-longer-selected"})
        config = normalize_config({"server": self.relay_url.replace("/upstream-relay", ""), "token": TOKEN})
        self.start_agent(**config)
        with upstream.client(timeout=2) as client:
            response = client.get(self.base + "/auto-selected")
        self.assertEqual(response.text, "/auto-selected")
        self.assertEqual(response.extensions["upstream_route"], "relay")
        self.assertIsNone(upstream.routing_config()["agent"])

    def test_one_program_connects_to_two_independent_backends(self):
        from server.relay import RelayHub
        second_hub = RelayHub()
        second_hub.start("127.0.0.1", 0)
        second_url = f"ws://127.0.0.1:{second_hub.port}/upstream-relay"
        config = normalize_config({"backends": [
            {"name": "主后台", "server_url": self.relay_url, "pairing_key": TOKEN},
            {"name": "备用后台", "server_url": second_url, "pairing_key": TOKEN},
        ], "concurrency": 8})
        path = Path(self.config_dir.name) / "fleet.json"
        fleet = AgentFleet(config, path)
        future = hub.submit(fleet.run())
        try:
            self.wait_for(lambda: len(hub.status()["agents"]) == 1
                          and len(second_hub.status()["agents"]) == 1)
            self.assertNotEqual(fleet.agents[0].config["agent_id"], fleet.agents[1].config["agent_id"])
            from server.upstream_transport import decode_response, encode_request
            def request(target, suffix):
                request = httpx.Request("GET", self.base + suffix)
                message, timeout = encode_request(request, b"", {"timeout": 10}, True)
                agent_id = next(agent.config["agent_id"] for agent in fleet.agents
                                if agent.config["server_url"] == (self.relay_url if target is hub else second_url))
                response = decode_response(target.request(agent_id, message, timeout))
                response.read()
                return response.text
            self.assertEqual(request(hub, "/from-primary"), "/from-primary")
            self.assertEqual(request(second_hub, "/from-secondary"), "/from-secondary")
            second_hub.stop()
            self.assertEqual(request(hub, "/primary-survives"), "/primary-survives")
        finally:
            future.cancel()
            self.wait_for(lambda: not hub.status()["agents"])
            second_hub.stop()


    @unittest.skipUnless(os.name == "nt", "Windows graphical client")
    def test_gui_saved_settings_auto_connect_and_disconnect(self):
        import tkinter as tk
        from relay_agent.gui import RelayWindow
        config = dict(server=self.relay_url.replace("/upstream-relay", ""), token=TOKEN,
                      auto_connect=True, autostart=True)
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "config.json")
            save_config(path, config)
            root = tk.Tk()
            root.withdraw()
            with patch("relay_agent.gui.set_autostart") as startup, patch("relay_agent.gui.messagebox.showerror", side_effect=AssertionError("GUI error dialog")):
                window = RelayWindow(root, path)
                try:
                    def connected():
                        root.update()
                        return window.status.get() == "已连接"
                    self.wait_for(connected)
                    self.wait_for(lambda: (root.update() or True) and window.tray_ready)
                    self.assertEqual(root.state(), "withdrawn")
                    self.assertTrue(window.tray.icon.visible)
                    startup.assert_called_once_with(True, window.path)
                    self.assertTrue(window.auto_connect.get())
                    window.event("show", None)
                    root.update()
                    self.wait_for(lambda: (root.update() or True) and root.state() == "normal")
                    root.iconify()
                    self.wait_for(lambda: (root.update() or True) and root.state() == "withdrawn")
                    self.assertTrue(window.worker.is_alive())
                    window.show_window()
                    root.update()
                    root.tk.eval(root.protocol("WM_DELETE_WINDOW"))
                    self.assertEqual(root.state(), "withdrawn")
                    self.assertTrue(window.worker.is_alive())
                    with upstream.client(timeout=2) as client:
                        self.assertEqual(client.get(self.base + "/gui").text, "/gui")
                    window.disconnect()
                    def stopped():
                        root.update()
                        return window.status.get() == "已停止"
                    self.wait_for(stopped)
                    saved = load_config(path)
                    self.assertTrue(saved.get("auth_key"))
                    self.assertEqual(saved["pairing_key"], "")
                    self.assertEqual(saved["server_url"], self.relay_url)
                    issued = saved["auth_key"]
                    self.assertEqual(window.saved["auth_key"], issued)
                    self.assertEqual(window.token.get(), "")
                    settings.update({"upstream_relay_token": "b" * 64})
                    window.save()
                    self.assertEqual(load_config(path)["auth_key"], issued)
                    window.connect()
                    self.wait_for(connected)
                    self.assertEqual(load_config(path)["auth_key"], issued)
                finally:
                    # Exercise the actual tray menu callback, marshalled to Tk.
                    tuple(window.tray.icon.menu)[-1](window.tray.icon)
                    window.drain()
                    self.wait_for(lambda: not window.worker.is_alive())
                    with contextlib.suppress(tk.TclError):
                        root.update()
                    # Collect Tk's callback cycles on the owning thread before
                    # other integration tests resume asynchronous I/O.
                    import gc
                    del window, root, connected, stopped
                    gc.collect()

    def test_invalid_settings_reject_whole_batch(self):
        for key, value in (("upstream_proxy_type", "invalid"), ("upstream_proxy_mode", "invalid"),
                           ("upstream_relay_token", "short"), ("upstream_relay_agent", "invalid name"),
                           ("upstream_relay_timeout", 0), ("upstream_relay_url", "https://host/path"),
                           ("upstream_relay_url", "ws://host:65536/upstream-relay"),
                           ("upstream_relay_url", "ws://host/upstream-relay?token=secret")):
            with self.subTest(key=key, value=value):
                response = self.api.patch("/admin/api/system-settings", headers=self.headers,
                    json={key: value, "app_default_max_devices": 8})
                self.assertEqual(response.status_code, 400, response.text)
                self.assertEqual(settings.app_default_max_devices(), 3)

    def test_probe_uses_selected_route_without_fallback_or_saving(self):
        self.start_agent()
        with patch.object(upstream, "PROXY_TEST_URL", self.base + "/probe"):
            result = self.api.post("/admin/api/system-settings/test-proxy", headers=self.headers,
                json={"upstream_proxy_type": "relay", "upstream_relay_agent": "cloud-1"})
            self.assertEqual(result.status_code, 200, result.text)
            result = self.api.post("/admin/api/system-settings/test-proxy", headers=self.headers,
                json={"upstream_proxy_type": "relay", "upstream_relay_agent": "missing", "upstream_proxy_mode": "proxy_first"})
            self.assertEqual(result.status_code, 502, result.text)
        self.assertEqual(len(self.origin.seen), 1)
        self.assertEqual(settings.get("upstream_proxy_mode"), "proxy_only")


class RoutePolicy(unittest.TestCase):
    def setUp(self):
        db.execute("DELETE FROM service_settings")
        settings.update({"upstream_proxy_type": "ordinary", "upstream_proxy": "http://proxy.invalid:7890"})

    def tearDown(self):
        db.execute("DELETE FROM service_settings")

    def test_both_priority_orders_network_5xx_and_no_4xx_retry_sync_async(self):
        for mode, order in (("proxy_first", ["ordinary", "direct"]), ("direct_first", ["direct", "ordinary"]), ("proxy_only", ["ordinary"])):
            settings.update({"upstream_proxy_mode": mode})
            for asynchronous in (False, True):
                for failure in ("network", 503, 403, 200):
                    seen = []
                    def factory(**options):
                        route = "ordinary" if options.get("proxy") else "direct"
                        def handle(request):
                            seen.append((route, request.content))
                            if len(seen) == 1:
                                if failure == "network":
                                    raise httpx.ConnectError("failed")
                                return httpx.Response(failure, content=b"first")
                            return httpx.Response(200, content=b"second")
                        return httpx.MockTransport(handle)
                    with self.subTest(mode=mode, asynchronous=asynchronous, failure=failure):
                        with patch("httpx.HTTPTransport", side_effect=factory), patch("httpx.AsyncHTTPTransport", side_effect=factory), patch("httpx._client.HTTPTransport", side_effect=factory), patch("httpx._client.AsyncHTTPTransport", side_effect=factory):
                            def fetch():
                                with upstream.client(timeout=1) as client:
                                    return client.post("https://target.invalid/api", content=b"original-payload")
                            async def afetch():
                                async with upstream.async_client(timeout=1) as client:
                                    return await client.post("https://target.invalid/api", content=b"original-payload")
                            if failure == "network" and mode == "proxy_only":
                                with self.assertRaises(httpx.ConnectError):
                                    asyncio.run(afetch()) if asynchronous else fetch()
                            else:
                                response = asyncio.run(afetch()) if asynchronous else fetch()
                                self.assertEqual(response.status_code, 200 if failure == "network" or failure == 503 and mode != "proxy_only" else failure)
                        expected = order if failure in ("network", 503) else order[:1]
                        self.assertEqual([route for route, _ in seen], expected)
                        self.assertTrue(all(body == b"original-payload" for _, body in seen))

    def test_legacy_proxy_and_explicit_direct_selection(self):
        db.execute("DELETE FROM service_settings WHERE key='upstream_proxy_type'")
        self.assertEqual(upstream.routing_config()["type"], "ordinary")
        settings.update({"upstream_proxy_type": "direct"})
        self.assertEqual(upstream.routing_config()["routes"], ["direct"])

    def test_business_failures_follow_priority_and_return_last_response_sync_async(self):
        failure = json.dumps(REGION_FAILURE, ensure_ascii=False).encode()
        xml = ("<?xml version='1.0'?><root><s>f</s><em>80</em><exem>1</exem>"
               "<msg><![CDATA[区域版权限制]]></msg><code>80.1</code></root>").encode()
        cases = [(failure, []), (b"QZOutputJson = " + failure + b";", []), (xml, []),
                 (gzip.compress(failure), [("Content-Encoding", "gzip")]),
                 (b'{"s":"f","em":85,"exem":-4,"msg":"failed"}', [])]
        for mode, order in (("direct_first", ["direct", "ordinary"]),
                            ("proxy_first", ["ordinary", "direct"]),
                            ("proxy_only", ["ordinary"])):
            settings.update({"upstream_proxy_mode": mode})
            for asynchronous in (False, True):
                for first_body, headers in cases:
                    for last_failed in (False, True):
                        with self.subTest(mode=mode, asynchronous=asynchronous, headers=headers,
                                          first_body=first_body[:80], last_failed=last_failed):
                            seen, responses = [], []
                            last = dict(REGION_FAILURE, msg="second path failed") if last_failed else {"s": "o", "em": 0}
                            def factory(**options):
                                route = "ordinary" if options.get("proxy") else "direct"
                                def handle(request):
                                    seen.append((route, request.content, request.headers.get("Cookie")))
                                    response = (httpx.Response(200, headers=headers, stream=httpx.ByteStream(first_body))
                                                if len(seen) == 1 else httpx.Response(200, json=last))
                                    responses.append(response)
                                    return response
                                return httpx.MockTransport(handle)
                            with patch("httpx.HTTPTransport", side_effect=factory), patch("httpx.AsyncHTTPTransport", side_effect=factory), patch("httpx._client.HTTPTransport", side_effect=factory), patch("httpx._client.AsyncHTTPTransport", side_effect=factory):
                                response = self.fetch_video(asynchronous)
                            self.assertEqual([entry[0] for entry in seen], order)
                            self.assertTrue(all(entry[1:] == (b"vid=q4100dpkd26", "session=original") for entry in seen))
                            self.assertTrue(all(response.is_closed for response in responses))
                            if mode == "proxy_only":
                                expected = gzip.decompress(first_body) if headers else first_body
                                self.assertEqual(response.content, expected)
                            else:
                                self.assertEqual(response.json(), last)
                                self.assertEqual(response.extensions["upstream_route"], order[-1])

    def fetch_video(self, asynchronous):
        async def afetch():
            async with upstream.async_client(timeout=1) as client:
                return await client.post("https://target.invalid/getvinfo", content=b"vid=q4100dpkd26",
                                         headers={"Cookie": "session=original"})
        if asynchronous:
            return asyncio.run(afetch())
        with upstream.client(timeout=1) as client:
            return client.post("https://target.invalid/getvinfo", content=b"vid=q4100dpkd26",
                               headers={"Cookie": "session=original"})

    def test_success_4xx_and_unrecognized_bodies_are_not_retried(self):
        cases = [(200, b'{"s":"o","em":0}'), (200, b'{"code":80,"msg":"failure"}'),
                 (200, b'{"s":"f"}'), (200, b'{"em":80}'), (200, b'[{"s":"f","em":80}]'),
                 (200, b'{"data":{"s":"f","em":80}}'), (200, b'not-json'),
                 (200, b'<root><s>f</s><em>80'), (200, b'\x00\xff'),
                 (403, json.dumps(REGION_FAILURE).encode())]
        for mode in ("direct_first", "proxy_first"):
            settings.update({"upstream_proxy_mode": mode})
            for asynchronous in (False, True):
                for status, body in cases:
                    with self.subTest(mode=mode, asynchronous=asynchronous, status=status, body=body):
                        seen = []
                        def factory(**options):
                            def handle(request):
                                seen.append(options.get("proxy"))
                                return httpx.Response(status, stream=httpx.ByteStream(body))
                            return httpx.MockTransport(handle)
                        with patch("httpx.HTTPTransport", side_effect=factory), patch("httpx.AsyncHTTPTransport", side_effect=factory):
                            response = self.fetch_video(asynchronous)
                        self.assertEqual(len(seen), 1)
                        self.assertEqual(response.content, body)
                        self.assertEqual(response.status_code, status)

    def test_gateway_keeps_business_failure_error_details(self):
        from server.gateway import _parse_vinfo
        self.assertEqual(_parse_vinfo(json.dumps(REGION_FAILURE)), REGION_FAILURE)
        parsed = _parse_vinfo("<root><s>f</s><em>80</em><exem>1</exem><msg>区域版权限制</msg><code>80.1</code></root>")
        self.assertEqual(parsed, {"s": "f", "em": "80", "exem": "1", "msg": "区域版权限制", "code": "80.1"})


class PlatformReleases(unittest.TestCase):
    @staticmethod
    def windows_gui_fixture():
        binary = bytearray(256)
        binary[:2] = b"MZ"
        binary[60:64] = (64).to_bytes(4, "little")
        binary[64:68] = b"PE\0\0"
        binary[68:70] = (0x8664).to_bytes(2, "little")
        binary[88:90] = (0x20B).to_bytes(2, "little")
        binary[156:158] = (2).to_bytes(2, "little")
        return bytes(binary)

    def test_windows_console_executable_cannot_be_published_as_gui(self):
        from relay_agent.packages import verify_executable
        binary = bytearray(self.windows_gui_fixture())
        offset = int.from_bytes(binary[60:64], "little")
        binary[offset + 92:offset + 94] = (3).to_bytes(2, "little")
        with self.assertRaisesRegex(ValueError, "GUI executable"):
            verify_executable(binary, "windows-x64")
        with self.assertRaises(ValueError):
            verify_executable(binary, "linux-x64")

    def test_default_release_directory_is_outside_source_checkout(self):
        from relay_agent.packages import default_release_dir
        source_release_dir = Path(__file__).parent / "relay_agent" / "prebuilt"
        self.assertNotEqual(default_release_dir().resolve(), source_release_dir.resolve())

    def test_stale_or_corrupt_release_is_rejected(self):
        from relay_agent.packages import PackageUnavailable, load_release, release_path, write_release
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            binary_path = directory / "tvk-relay.exe"
            binary_path.write_bytes(self.windows_gui_fixture())
            with patch("relay_agent.packages.RELEASES", directory):
                write_release("windows-x64", binary_path)
                with patch("relay_agent.packages.source_digest", return_value="outdated-source"):
                    with self.assertRaises(PackageUnavailable):
                        load_release("windows-x64")
                with zipfile.ZipFile(release_path("windows-x64")) as original:
                    manifest = json.loads(original.read("manifest.json"))
                    binary = original.read("tvk-relay.exe")
                manifest["binary_sha256"] = "incorrect-checksum"
                with zipfile.ZipFile(release_path("windows-x64"), "w") as archive:
                    archive.writestr("manifest.json", json.dumps(manifest))
                    archive.writestr("tvk-relay.exe", binary)
                with self.assertRaises(PackageUnavailable):
                    load_release("windows-x64")


class SimpleAgentConfig(unittest.TestCase):
    def test_fleet_promotes_legacy_single_backend_to_profile_model(self):
        config = normalize_config({"server": "one.example", "token": TOKEN})
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            save_config(path, config)
            fleet = AgentFleet(config, path)
            self.assertEqual(len(fleet.agents), 1)
            profile = fleet.config["backends"][0]
            self.assertEqual(profile["server_url"], config["server_url"])
            self.assertTrue(profile["enabled"])
            self.assertTrue(profile["profile_id"])

    def test_fleet_serializes_concurrent_backend_toggles(self):
        async def fake_run(agent):
            try:
                await asyncio.Event().wait()
            finally:
                agent.on_status("disconnected")

        async def scenario():
            config = normalize_config({"name": "one", "server": "one.example", "token": TOKEN,
                                       "profile_id": "only", "enabled": False})
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "config.json"
                save_config(path, config)
                with patch("relay_agent.agent.Agent.run", fake_run):
                    fleet = AgentFleet(config, path)
                    runner = asyncio.create_task(fleet.run())
                    await asyncio.sleep(0)
                    results = await asyncio.gather(fleet.toggle_backend("only"),
                                                   fleet.toggle_backend("only"))
                    self.assertEqual(results, [True, True])
                    self.assertIsNone(fleet._entries["only"]["task"])
                    self.assertFalse(fleet._entries["only"]["config"]["enabled"])
                    runner.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await runner

        asyncio.run(scenario())

    def test_fleet_finishes_persisted_profile_update_when_caller_is_cancelled(self):
        async def fake_run(agent):
            try:
                await asyncio.Event().wait()
            finally:
                agent.on_status("disconnected")

        async def scenario():
            original = normalize_config({"name": "one", "server": "one.example", "token": TOKEN,
                                         "profile_id": "only", "enabled": True})
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "config.json"
                save_config(path, original)
                with patch("relay_agent.agent.Agent.run", fake_run):
                    fleet = AgentFleet(original, path)
                    runner = asyncio.create_task(fleet.run())
                    await asyncio.sleep(0)
                    stopping = asyncio.Event()
                    release = asyncio.Event()
                    stop_entry = fleet._stop_entry
                    entered = False

                    async def blocked_stop(entry):
                        nonlocal entered
                        await stop_entry(entry)
                        if entry["config"]["profile_id"] == "only" and not entered:
                            entered = True
                            stopping.set()
                            await release.wait()

                    fleet._stop_entry = blocked_stop
                    changed = dict(fleet.config["backends"][0], name="edited")
                    update = asyncio.create_task(fleet.update_profiles([changed]))
                    await asyncio.wait_for(stopping.wait(), 1)
                    update.cancel()
                    await asyncio.sleep(0)
                    release.set()
                    with self.assertRaises(asyncio.CancelledError):
                        await update
                    self.assertEqual(fleet.config["backends"][0]["name"], "edited")
                    self.assertEqual(load_config(path)["backends"][0]["name"], "edited")
                    self.assertFalse(fleet._entries["only"]["task"].done())
                    runner.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await runner

        asyncio.run(scenario())

    def test_fleet_preserves_pairing_result_against_stale_manager_snapshot(self):
        async def fake_run(agent):
            try:
                await asyncio.Event().wait()
            finally:
                agent.on_status("disconnected")

        async def scenario():
            original = normalize_config({"name": "one", "server": "one.example", "token": TOKEN,
                                         "agent_id": "cloud-one", "profile_id": "only"})
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "config.json"
                config = normalize_config({"backends": [original]})
                save_config(path, config)
                with patch("relay_agent.agent.Agent.run", fake_run):
                    fleet = AgentFleet(config, path)
                    runner = asyncio.create_task(fleet.run())
                    await asyncio.sleep(0)
                    paired = dict(fleet._entries["only"]["config"],
                                  auth_key="a" * 64, auth_server=original["server_url"],
                                  pairing_key="")
                    self.assertTrue(fleet._save_backend("only", 0, paired))

                    # A manager opened before pairing submits the previous
                    # pairing key and agent_id when saving a name edit.
                    stale = dict(original, name="one-edited")
                    await fleet.update_profiles([stale])
                    live = fleet.config["backends"][0]
                    self.assertEqual(live["name"], "one-edited")
                    self.assertEqual(live["auth_key"], "a" * 64)
                    self.assertEqual(live["pairing_key"], "")

                    # An explicit re-pair clears agent_id in the editor and
                    # must not inherit the old issued credential.
                    re_pair = dict(live, pairing_key="b" * 64)
                    re_pair.pop("agent_id", None)
                    re_pair.pop("auth_key", None)
                    re_pair.pop("auth_server", None)
                    await fleet.update_profiles([re_pair])
                    current = fleet.config["backends"][0]
                    self.assertEqual(current["pairing_key"], "b" * 64)
                    self.assertFalse(current.get("auth_key"))
                    runner.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await runner

        asyncio.run(scenario())

    def test_fleet_hot_updates_preserve_peers_and_fence_old_callbacks(self):
        async def fake_run(agent):
            agent.on_status("connecting")
            try:
                await asyncio.Event().wait()
            finally:
                agent.on_status("disconnected")

        async def scenario():
            first = normalize_config({"name": "one", "server": "one.example", "token": TOKEN,
                                      "profile_id": "profile-one", "enabled": False})
            second = normalize_config({"name": "two", "server": "two.example", "token": TOKEN,
                                       "profile_id": "profile-two", "enabled": True})
            config = normalize_config({"backends": [first, second], "auto_connect": True})
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "config.json"
                save_config(path, config)
                events = []
                with patch("relay_agent.agent.Agent.run", fake_run):
                    fleet = AgentFleet(config, path,
                                       on_status=lambda *event: events.append(event))
                    runner = asyncio.create_task(fleet.run())
                    await asyncio.sleep(0)
                    first_id, second_id = (item["profile_id"] for item in config["backends"])
                    self.assertIsNone(fleet._entries[first_id]["task"])
                    self.assertFalse(fleet._entries[second_id]["task"].done())

                    old_agent = fleet._entries[first_id]["agent"]
                    await fleet.toggle_backend(first_id)
                    self.assertFalse(fleet._entries[first_id]["task"].done())
                    await fleet.disconnect_backend(second_id)
                    self.assertIsNone(fleet._entries[second_id]["task"])
                    self.assertFalse(fleet._entries[first_id]["task"].done())
                    self.assertIs(fleet._entries[second_id]["config"]["enabled"], False)

                    changed = dict(fleet._entries[first_id]["config"], name="one-edited")
                    added = normalize_config({"name": "three", "server": "three.example",
                                              "token": TOKEN, "profile_id": "profile-three",
                                              "enabled": False})
                    await fleet.update_profiles([changed, added])
                    self.assertNotEqual(old_agent, fleet._entries[first_id]["agent"])
                    self.assertFalse(fleet._entries[first_id]["task"].done())
                    self.assertNotIn(second_id, fleet._entries)
                    self.assertIsNone(fleet._entries["profile-three"]["task"])
                    old_agent.on_status("connected")
                    self.assertFalse(any(event[1] == "one" and event[3] == "connected"
                                         for event in events))
                    saved = load_config(path)
                    self.assertEqual({item["profile_id"] for item in saved["backends"]},
                                     {first_id, "profile-three"})
                    self.assertIs(saved["backends"][0]["enabled"], True)
                    runner.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await runner
        asyncio.run(scenario())

    def test_linux_first_run_reuses_key_from_downloaded_package(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "config.json")
            save_config(path, {"server": "", "token": TOKEN})
            with patch("builtins.input", return_value="tv.example.com"), patch("getpass.getpass", return_value=""), patch("builtins.print"):
                config = configure_console(path)
            self.assertEqual(config["pairing_key"], TOKEN)
            self.assertEqual(load_config(path)["server_url"], "wss://tv.example.com/upstream-relay")

    def test_domain_ip_port_schemes_and_fixed_path(self):
        for address, expected in (("tv.example.com", "wss://tv.example.com/upstream-relay"),
                                  ("tv.example.com:8443", "wss://tv.example.com:8443/upstream-relay"),
                                  ("203.0.113.2:443", "wss://203.0.113.2:443/upstream-relay"),
                                  ("https://tv.example.com/", "wss://tv.example.com/upstream-relay"),
                                  ("http://127.0.0.1:18711", "ws://127.0.0.1:18711/upstream-relay"),
                                  ("ws://127.0.0.1:18711/upstream-relay", "ws://127.0.0.1:18711/upstream-relay"),
                                  ("[::1]:443", "wss://[::1]:443/upstream-relay")):
            with self.subTest(address=address):
                self.assertEqual(server_url(address), expected)
        for address in ("", "https://host/other", "host:65536", "host:0", "host:bad",
                        "host?token=secret", "user:password@host", "ftp://host", "host with space"):
            with self.subTest(address=address), self.assertRaises(ValueError):
                server_url(address)

    def test_two_values_generate_identity_and_preserve_legacy_configuration(self):
        config = normalize_config({"server": "example.com", "token": TOKEN})
        self.assertRegex(config["agent_id"], r"^cloud-[0-9a-f]{32}$")
        self.assertNotEqual(normalize_config({"server": "example.com", "token": TOKEN})["agent_id"], config["agent_id"])
        self.assertEqual(normalize_config(config)["agent_id"], config["agent_id"])
        self.assertNotIn("token", config)
        legacy = normalize_config({"server_url": "wss://example.com/upstream-relay", "agent_id": "old-name", "token": TOKEN})
        self.assertEqual(legacy["agent_id"], "old-name")
        with self.assertRaises(ValueError):
            normalize_config(dict(legacy, server=""))

    def test_paired_configuration_preserves_auth_and_binds_it_to_server(self):
        config = normalize_config(dict(server="example.com", auth_server="wss://example.com/upstream-relay",
                                       auth_key="a" * 64, pairing_key=TOKEN, agent_id="old-client"))
        self.assertEqual(config["pairing_key"], "")
        self.assertEqual(config["auth_key"], "a" * 64)
        with self.assertRaises(ValueError):
            normalize_config(dict(config, server="another.example.com"))
        other = normalize_config(dict(config, server="another.example.com", pairing_key=TOKEN))
        self.assertNotIn("auth_key", other)
        self.assertNotIn("auth_server", other)
        self.assertNotEqual(other["agent_id"], config["agent_id"])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            save_config(path, config)
            with patch("builtins.input", return_value=""), patch("getpass.getpass", return_value=""), patch("builtins.print"):
                self.assertEqual(configure_console(path)["auth_key"], config["auth_key"])
            with patch("builtins.input", return_value=""), patch("getpass.getpass", return_value=TOKEN), patch("builtins.print"):
                reset = configure_console(path)
                self.assertNotIn("auth_key", reset)
                self.assertNotEqual(reset["agent_id"], config["agent_id"])

    def test_multiple_backend_config_preserves_independent_identity_and_legacy_alias(self):
        config = normalize_config({"backends": [
            # Older package configs may carry the former single-backend
            # credential key inside each backend entry.
            {"name": "one", "server": "one.example", "token": TOKEN},
            {"name": "two", "server": "two.example", "pairing_key": TOKEN},
        ], "auto_connect": True})
        self.assertEqual(len(config["backends"]), 2)
        self.assertEqual(config["server_url"], config["backends"][0]["server_url"])
        self.assertNotEqual(config["backends"][0]["agent_id"], config["backends"][1]["agent_id"])
        self.assertEqual([item["name"] for item in config["backends"]], ["one", "two"])
        self.assertEqual(config["backends"][0]["pairing_key"], TOKEN)
        self.assertNotIn("token", config["backends"][0])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            fleet = AgentFleet(config, path)
            fleet._save_backend(1, dict(config["backends"][1], auth_key="b" * 64,
                                        auth_server=config["backends"][1]["server_url"], pairing_key=""))
            loaded = load_config(path)
            self.assertEqual(loaded["backends"][1]["auth_key"], "b" * 64)
            self.assertEqual(loaded["backends"][0]["pairing_key"], TOKEN)

    def test_new_authentication_fields_are_redacted_in_request_logs(self):
        raw = json.dumps({"pairing_key": TOKEN, "nested": {"auth_key": "a" * 64}}).encode()
        preview = _log_preview(raw, 2000)
        self.assertNotIn(TOKEN, preview)
        self.assertNotIn("a" * 64, preview)

    @unittest.skipUnless(os.name == "nt", "Windows startup registration")
    def test_windows_startup_quotes_exe_and_config_and_can_be_disabled(self):
        from relay_agent.gui import set_autostart
        import winreg
        with patch("winreg.CreateKey") as create, patch("winreg.SetValueEx") as write, patch("winreg.DeleteValue") as delete, patch.object(__import__("sys"), "frozen", True, create=True), patch("sys.executable", "C:/Cloud Computer/tvk-relay.exe"):
            set_autostart(True, "C:/Cloud Computer/config.json")
            self.assertEqual(write.call_args.args[1:4], ("TVKRelay", 0, winreg.REG_SZ))
            command = write.call_args.args[4]
            self.assertTrue(command.startswith('"C:/Cloud Computer/tvk-relay.exe"'))
            self.assertIn("--gui --minimized --config", command)
            self.assertIn('config.json"', command)
            set_autostart(False, "C:/Cloud Computer/config.json")
            self.assertEqual(delete.call_args.args[1], "TVKRelay")


if __name__ == "__main__":
    unittest.main()
