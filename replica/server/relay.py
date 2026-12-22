"""Private outbound relay; its own I/O thread also serves synchronous callers.

The cloud computer initiates this connection. No proxy listener runs there.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import hashlib
import hmac
import logging
import os
import secrets
import ssl
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import httpx
from . import db
from relay_agent.secure import MAX_FRAME, VERSION, RelayProtocolError, credential_secret, read_hello, server_handshake

log = logging.getLogger(__name__)
MAX_MESSAGE = MAX_FRAME
MAX_BODY = 16 * 1024 * 1024
MAX_PENDING = 64


class RelayHandshakeError(httpx.ConnectError):
    def __init__(self, status):
        super().__init__(f"上游 WebSocket 握手返回 HTTP {status}")
        self.response = httpx.Response(status)


@dataclass
class Peer:
    socket: Any
    agent_id: str
    key_hash: str
    connected_at: float = field(default_factory=time.time)
    last_seen: float = field(default_factory=time.time)
    pending: dict = field(default_factory=dict)
    streams: dict = field(default_factory=dict)


class RelayHub:
    def __init__(self):
        self.loop = None
        self.thread = None
        self.server = None
        self.peers: dict[str, Peer] = {}
        self.authenticating: set[str] = set()
        self.port = None
        self._lock = threading.Lock()

    def start(self, host=None, port=None):
        with self._lock:
            if self.thread and self.thread.is_alive():
                return
            ready = concurrent.futures.Future()
            host = host if host is not None else os.getenv("TVK_RELAY_HOST", "0.0.0.0")
            port = port if port is not None else int(os.getenv("TVK_RELAY_PORT", "18711"))

            def run():
                async def serve():
                    from websockets.asyncio.server import serve as ws_serve
                    self.loop = asyncio.get_running_loop()
                    tls = None
                    cert = os.getenv("TVK_RELAY_TLS_CERT", "")
                    if cert:
                        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                        tls.load_cert_chain(cert, os.getenv("TVK_RELAY_TLS_KEY", ""))
                    async with ws_serve(self._accept, host, port, ssl=tls,
                                        max_size=MAX_MESSAGE, compression=None,
                                        ping_interval=20, ping_timeout=20, close_timeout=2) as server:
                        self.server = server
                        self.port = server.sockets[0].getsockname()[1]
                        self._stopped = asyncio.Event()
                        ready.set_result(self.port)
                        await self._stopped.wait()
                try:
                    asyncio.run(serve())
                except Exception as exc:
                    if not ready.done():
                        ready.set_exception(exc)
                    else:
                        log.exception("Outbound relay listener stopped")
                finally:
                    self.loop = None
                    self.server = None
                    self.peers.clear()
                    self.authenticating.clear()
            self.thread = threading.Thread(target=run, name="upstream-relay", daemon=True)
            self.thread.start()
            ready.result(timeout=10)

    def stop(self):
        if self.loop and self.loop.is_running():
            self.loop.call_soon_threadsafe(self._stopped.set)
            self.thread.join(timeout=5)

    @staticmethod
    def configured_token():
        from . import settings_service
        return settings_service.get("upstream_relay_token") or ""

    @staticmethod
    def valid_peer(peer):
        record = db.row("SELECT key_hash, paired_at, revoked_at FROM relay_clients WHERE agent_id=?", (peer.agent_id,))
        return bool(record and record["paired_at"] and not record["revoked_at"]
                    and hmac.compare_digest(record["key_hash"], peer.key_hash))

    def clients(self):
        return db.rows("SELECT agent_id, created_at, paired_at, last_connected_at, revoked_at "
                       "FROM relay_clients WHERE paired_at>0 ORDER BY created_at, agent_id")

    def revoke(self, agent):
        with db.cursor() as cur:
            cur.execute("UPDATE relay_clients SET revoked_at=? WHERE agent_id=? AND paired_at>0",
                        (int(time.time()), agent))
            found = bool(cur.rowcount)
        if found and self.loop:
            async def disconnect():
                peer = self.peers.get(agent)
                if peer:
                    await peer.socket.close(1008, "Client revoked")
            self.submit(disconnect()).result(timeout=4)
        return found

    def delete_revoked(self, agent):
        with db.cursor() as cur:
            record = cur.execute(
                "SELECT paired_at, revoked_at FROM relay_clients WHERE agent_id=?", (agent,)
            ).fetchone()
            if not record or not record["paired_at"]:
                return False
            if not record["revoked_at"]:
                raise ValueError("请先撤销客户端认证，再删除配对记录")
            cur.execute("DELETE FROM relay_clients WHERE agent_id=? AND paired_at>0 AND revoked_at>0", (agent,))
            return bool(cur.rowcount)

    async def _accept(self, socket):
        peer = None
        agent = None
        reserved = False
        try:
            if socket.request.path != "/upstream-relay":
                await socket.close(1008, "Invalid endpoint")
                return
            hello = await read_hello(socket, client=True)
            agent = hello["agent_id"]
            if agent in self.peers or agent in self.authenticating or len(self.peers) + len(self.authenticating) >= 16:
                await socket.close(1008, "Agent ID already connected or limit reached")
                return
            self.authenticating.add(agent)
            reserved = True
            record = db.row("SELECT * FROM relay_clients WHERE agent_id=?", (agent,))
            if hello["mode"] == "auth":
                if not record or record["revoked_at"]:
                    await socket.close(1008, "Client authentication failed")
                    return
                key_hash = record["key_hash"]
                secret = bytes.fromhex(key_hash)
            else:
                pairing_key = self.configured_token()
                if not pairing_key or (record and (record["paired_at"] or record["revoked_at"])):
                    await socket.close(1008, "Pairing failed")
                    return
                secret = credential_secret(pairing_key)
            channel = await server_handshake(socket, hello, secret)
            if hello["mode"] == "pair":
                credential = secrets.token_urlsafe(48)
                key_hash = hashlib.sha256(credential.encode()).hexdigest()
                # Persist a pending credential before sending it. A reconnect with
                # that credential completes pairing if the acknowledgement was lost.
                db.execute("INSERT INTO relay_clients(agent_id,key_hash,created_at) VALUES(?,?,?) "
                           "ON CONFLICT(agent_id) DO UPDATE SET key_hash=excluded.key_hash, created_at=excluded.created_at",
                           (agent, key_hash, int(time.time())))
                await channel.send({"type": "paired", "version": VERSION, "auth_key": credential})
                ack = await asyncio.wait_for(channel.recv(), 10)
                if ack != {"type": "pair_ack", "version": VERSION}:
                    await socket.close(1008, "Pairing acknowledgement required")
                    return
            now = int(time.time())
            with db.cursor() as cur:
                cur.execute("UPDATE relay_clients SET paired_at=CASE WHEN paired_at=0 THEN ? ELSE paired_at END, "
                            "last_connected_at=? WHERE agent_id=? AND key_hash=? AND revoked_at=0",
                            (now, now, agent, key_hash))
                accepted = bool(cur.rowcount)
            if not accepted:
                await socket.close(1008, "Client authentication failed")
                return
            peer = self.peers[agent] = Peer(socket=channel, agent_id=agent, key_hash=key_hash)
            self.authenticating.discard(agent)
            reserved = False
            await channel.send({"type": "ready", "version": VERSION})
            async for message in channel:
                if not self.valid_peer(peer):
                    await socket.close(1008, "Client revoked")
                    break
                peer.last_seen = time.time()
                if message.get("type") == "heartbeat":
                    await channel.send({"type": "heartbeat_ack"})
                    continue
                if message.get("type") == "result":
                    future = peer.pending.get(message.get("id"))
                    if future and not future.done():
                        future.set_result(message)
                elif message.get("type") == "ws_event":
                    queue = peer.streams.get(message.get("session"))
                    if queue:
                        queue.put_nowait(message)
        except RelayProtocolError:
            with contextlib.suppress(Exception):
                await socket.close(1008, "Encrypted relay authentication failed; update client if needed")
        except Exception:
            pass  # Includes disconnect and malformed frames; never log credentials.
        finally:
            if reserved:
                self.authenticating.discard(agent)
            if peer:
                if self.peers.get(agent) is peer:
                    del self.peers[agent]
                for future in list(peer.pending.values()):
                    if not future.done():
                        future.set_exception(httpx.ConnectError("专属转发程序已断开"))
                for queue in list(peer.streams.values()):
                    if queue.full():
                        queue.get_nowait()
                    with contextlib.suppress(asyncio.QueueFull):
                        queue.put_nowait({"event": "closed"})
            with contextlib.suppress(Exception):
                await socket.close()

    def _peer(self, agent):
        if not agent:
            peer = next((peer for peer in self.peers.values() if self.valid_peer(peer)), None)
            if peer:
                return peer
        peer = self.peers.get(agent)
        if not peer or not self.valid_peer(peer):
            raise httpx.ConnectError("专属转发程序未连接，请检查云电脑程序的服务器地址、配对状态及网络")
        return peer

    def submit(self, coroutine):
        if not self.loop or not self.loop.is_running():
            coroutine.close()
            raise httpx.ConnectError("专属转发监听未启动")
        return asyncio.run_coroutine_threadsafe(coroutine, self.loop)

    async def rpc(self, agent, message, timeout, expected_peer=None):
        peer = self._peer(agent)
        if expected_peer is not None and peer is not expected_peer:
            raise httpx.ConnectError("专属转发会话已断开")
        if len(peer.pending) >= MAX_PENDING:
            raise httpx.PoolTimeout("专属转发并发任务已满")
        ident = uuid.uuid4().hex
        message = dict(message, id=ident)
        future = asyncio.get_running_loop().create_future()
        peer.pending[ident] = future
        try:
            async with asyncio.timeout(timeout):
                await peer.socket.send(message)
                result = await future
            if result.get("error"):
                if type(result.get("status")) is int and 400 <= result["status"] <= 599:
                    raise RelayHandshakeError(result["status"])
                kind = httpx.ReadTimeout if result.get("error") == "timeout" else httpx.ConnectError
                raise kind("专属转发上游请求超时" if kind is httpx.ReadTimeout else "专属转发上游连接失败")
            return result
        except TimeoutError:
            raise httpx.ReadTimeout("专属转发等待响应超时") from None
        except httpx.TransportError:
            raise
        except Exception:
            raise httpx.ConnectError("专属转发连接已断开") from None
        finally:
            peer.pending.pop(ident, None)
            if not future.done():
                future.cancel()
            if future.cancelled():
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(peer.socket.send({"type": "cancel", "id": ident}), 1)

    def request(self, agent, message, timeout):
        future = self.submit(self.rpc(agent, message, timeout))
        try:
            return future.result(timeout=timeout + 2)
        except concurrent.futures.TimeoutError:
            future.cancel()
            raise httpx.ReadTimeout("专属转发等待响应超时") from None

    async def arequest(self, agent, message, timeout):
        return await asyncio.wrap_future(self.submit(self.rpc(agent, message, timeout)))

    def status(self):
        async def snapshot():
            return [{"agent_id": ident, "connected_at": int(peer.connected_at), "last_seen": int(peer.last_seen),
                     "pending": len(peer.pending), "websockets": len(peer.streams),
                     "protocol": VERSION, "encryption": "AES-256-GCM"}
                    for ident, peer in self.peers.items() if self.valid_peer(peer)]
        if not self.loop:
            return {"listening": False, "port": self.port, "agents": []}
        return {"listening": True, "port": self.port,
                "agents": self.submit(snapshot()).result(timeout=2)}

    async def open_websocket(self, agent, message, timeout):
        async def open_session():
            peer = self._peer(agent)
            if len(peer.streams) >= 64:
                raise httpx.PoolTimeout("专属转发 WebSocket 会话已满")
            session = uuid.uuid4().hex
            queue = peer.streams[session] = asyncio.Queue(maxsize=256)
            try:
                await self.rpc(agent, dict(message, type="ws_open", session=session), timeout, peer)
            except BaseException:
                peer.streams.pop(session, None)
                raise
            return peer, session, queue
        peer, session, queue = await asyncio.wrap_future(self.submit(open_session()))
        return RelayWebSocket(self, agent, peer, session, queue, timeout)


class RelayWebSocket:
    def __init__(self, hub, agent, peer, session, queue, timeout):
        self.hub, self.agent, self.peer = hub, agent, peer
        self.session, self.queue, self.timeout = session, queue, timeout
        self.closed = False

    async def send(self, data):
        import base64
        if self.closed:
            raise httpx.ConnectError("上游 WebSocket 已关闭")
        binary = isinstance(data, bytes)
        message = {"type": "ws_send", "session": self.session, "binary": binary,
                   "data": base64.b64encode(data).decode() if binary else data}
        await asyncio.wrap_future(self.hub.submit(self.hub.rpc(self.agent, message, self.timeout, self.peer)))

    async def recv(self):
        import base64
        if self.closed:
            raise httpx.ConnectError("上游 WebSocket 已关闭")
        message = await asyncio.wrap_future(self.hub.submit(self.queue.get()))
        if message.get("event") != "message":
            self.closed = True
            self.peer.streams.pop(self.session, None)
            raise httpx.ConnectError("上游 WebSocket 已断开")
        return base64.b64decode(message["data"], validate=True) if message.get("binary") else message["data"]

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            return await self.recv()
        except httpx.ConnectError:
            raise StopAsyncIteration from None

    async def close(self, code=1000, reason=""):
        if self.closed:
            return
        self.closed = True
        async def close_session():
            try:
                await self.hub.rpc(self.agent, {"type": "ws_close", "session": self.session},
                                   min(self.timeout, 3), self.peer)
            finally:
                self.peer.streams.pop(self.session, None)
        with contextlib.suppress(Exception):
            await asyncio.wrap_future(self.hub.submit(close_session()))


hub = RelayHub()
