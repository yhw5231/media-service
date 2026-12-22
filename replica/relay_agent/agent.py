"""TVK private outbound executor, Python 3.11+ on Windows and Linux.

Only opens outbound connections; does not install or expose a proxy protocol.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import getpass
import json
import logging
import os
from pathlib import Path
import random
import re
import signal
import sys
import threading
import time
import uuid
from urllib.parse import urlsplit

import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

if __package__:
    from .secure import MAX_FRAME, VERSION, client_handshake, credential_secret
else:
    from secure import MAX_FRAME, VERSION, client_handshake, credential_secret

MAX_BODY = 16 * 1024 * 1024
MAX_MESSAGE = MAX_FRAME
log = logging.getLogger("tvk-relay")


class Agent:
    def __init__(self, config, on_status=None, config_path=None, on_config=None,
                 save_config_callback=None):
        self.config = normalize_config(config)
        self.config_path = Path(config_path) if config_path is not None else None
        self.on_config = on_config or (lambda config: None)
        self.save_config_callback = save_config_callback
        self.on_status = on_status or (lambda state: None)
        self.tasks = {}
        self.sockets = {}
        self.readers = {}
        self.limit = asyncio.Semaphore(int(self.config.get("concurrency", 16)))
        self.clients = {}
        self.control = None

    async def send(self, message):
        await self.control.send(message)

    def check_url(self, url, schemes):
        parsed = urlsplit(url)
        if parsed.scheme not in schemes or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("Unsupported upstream URL")
        # Optional host allowlist is independent of the public relay endpoint.
        hosts = self.config.get("allowed_hosts", [])
        if hosts and not any(parsed.hostname == host or
                             (host.startswith("*.") and parsed.hostname.endswith(host[1:])) for host in hosts):
            raise ValueError("Upstream host is not allowed")

    async def http(self, message):
        self.check_url(message["url"], ("http", "https"))
        body = base64.b64decode(message.get("body", ""), validate=True)
        if len(body) > MAX_BODY:
            raise ValueError("Request too large")
        verify = message.get("verify", True)
        if type(verify) is not bool:
            raise ValueError("Unsupported TLS option")
        if verify not in self.clients:
            self.clients[verify] = httpx.AsyncClient(verify=verify, trust_env=False,
                follow_redirects=False, timeout=None, limits=httpx.Limits(max_connections=64))
        client = self.clients[verify]
        headers = [(base64.b64decode(k), base64.b64decode(v)) for k, v in message["headers"]]
        # Client.build_request would merge cookies from unrelated accounts.
        request = httpx.Request(message["method"], message["url"], headers=headers, content=body,
                                extensions={"timeout": message.get("timeouts", {})})
        response = await client.send(request, stream=True)
        try:
            content = bytearray()
            async for chunk in response.aiter_raw():
                content.extend(chunk)
                if len(content) > MAX_BODY:
                    raise ValueError("Response too large")
            # Preserve compression, duplicate Set-Cookie and binary payloads.
            return {"status": response.status_code,
                    "headers": [[base64.b64encode(k).decode(), base64.b64encode(v).decode()]
                                for k, v in response.headers.raw],
                    "body": base64.b64encode(content).decode()}
        finally:
            await response.aclose()
            client.cookies.clear()

    async def read_socket(self, session, socket):
        try:
            async for data in socket:
                binary = isinstance(data, bytes)
                await self.send({"type": "ws_event", "session": session, "event": "message",
                                 "binary": binary,
                                 "data": base64.b64encode(data).decode() if binary else data})
        finally:
            self.sockets.pop(session, None)
            self.readers.pop(session, None)
            with contextlib.suppress(Exception):
                await socket.close()
                await self.send({"type": "ws_event", "session": session, "event": "closed"})

    async def execute(self, message):
        ident = message["id"]
        try:
            async with asyncio.timeout(min(float(message.get("timeout", 30)), 300)):
                async with self.limit:
                    kind = message["type"]
                    result = {}
                    if kind == "http":
                        result = await self.http(message)
                    elif kind == "ws_open":
                        if len(self.sockets) >= 64:
                            raise ValueError("Too many upstream sessions")
                        self.check_url(message["url"], ("ws", "wss"))
                        session = message["session"]
                        socket = await connect(message["url"], proxy=None,
                            additional_headers=message.get("headers", []),
                            open_timeout=message.get("open_timeout", 15),
                            ping_interval=message.get("ping_interval"),
                            max_size=message.get("max_size", 2 ** 22), close_timeout=2)
                        self.sockets[session] = socket
                        self.readers[session] = asyncio.create_task(self.read_socket(session, socket))
                    elif kind == "ws_send":
                        socket = self.sockets[message["session"]]
                        data = message["data"]
                        await socket.send(base64.b64decode(data, validate=True) if message.get("binary") else data)
                    elif kind == "ws_close":
                        socket = self.sockets.get(message["session"])
                        if socket:
                            await socket.close()
                    else:
                        raise ValueError("Unknown operation")
            await self.send(dict(result, type="result", id=ident))
        except asyncio.CancelledError:
            if message.get("type") == "ws_open":
                socket = self.sockets.get(message.get("session"))
                if socket:
                    await socket.close()
            raise
        except Exception as exc:
            log.warning("Task failed: %s", type(exc).__name__)
            with contextlib.suppress(Exception):
                await self.send({"type": "result", "id": ident,
                                 "status": getattr(getattr(exc, "response", None), "status_code", None),
                                 "error": "timeout" if isinstance(exc, (TimeoutError, httpx.TimeoutException)) else "network"})
        finally:
            self.tasks.pop(ident, None)

    async def cleanup(self):
        tasks = list(self.tasks.values()) + list(self.readers.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for socket in list(self.sockets.values()):
            with contextlib.suppress(Exception):
                await socket.close()
        self.tasks.clear()
        self.sockets.clear()
        self.readers.clear()
        for client in self.clients.values():
            await client.aclose()
        self.clients.clear()

    async def run_once(self):
        self.on_status("connecting")
        heartbeat = None
        interval = int(self.config.get("heartbeat_interval", 15))
        max_age = int(self.config.get("max_connection_age", 0))
        try:
            # Save the installation ID before the first handshake. Never become
            # an online relay until its issued credential is safely on disk.
            if not self.config_path and not self.save_config_callback:
                raise ValueError("请指定可写的配置文件以保存配对认证")
            self.persist_config(self.config)
            async with connect(self.config["server_url"], proxy=None, compression=None,
                               max_size=MAX_MESSAGE, ping_interval=interval, ping_timeout=max(interval * 2, 10),
                               open_timeout=15, close_timeout=2) as control:
                key_field = "auth_key" if self.config.get("auth_key") else "pairing_key"
                try:
                    self.control = await client_handshake(control, self.config["agent_id"],
                        credential_secret(self.config[key_field]), "auth" if key_field == "auth_key" else "pair")
                    ready = await asyncio.wait_for(self.control.recv(), 10)
                    if key_field == "pairing_key" and ready.get("type") == "paired" and ready.get("version") == VERSION:
                        issued = ready.get("auth_key")
                        if not isinstance(issued, str) or not re.fullmatch(r"[A-Za-z0-9_-]{64}", issued):
                            raise ValueError("Unexpected authentication credential")
                        paired = dict(self.config, auth_key=issued, auth_server=self.config["server_url"], pairing_key="")
                        self.persist_config(paired)
                        self.config = paired
                        self.on_config(dict(paired))
                        log.info("配对认证已保存，今后自动连接不再使用配对密钥。")
                        await self.send({"type": "pair_ack", "version": VERSION})
                        ready = await asyncio.wait_for(self.control.recv(), 10)
                except ConnectionClosed as exc:
                    if exc.rcvd and exc.rcvd.code == 1008:
                        log.warning("客户端认证被拒绝，请检查配对密钥或在后台查看客户端是否已撤销；重新配对前请先断开。")
                    raise
                if ready.get("type") != "ready" or ready.get("version") != VERSION:
                    raise ValueError("Unexpected server handshake")
                log.info("Connected as %s (AES-256-GCM, protocol v%s)", self.config["agent_id"], VERSION)
                self.on_status("connected")
                connected_at = self.last_ack = time.monotonic()
                async def keepalive():
                    try:
                        while True:
                            await asyncio.sleep(interval)
                            now = time.monotonic()
                            if now - self.last_ack > max(interval * 3, 15):
                                await control.close(1011, "Heartbeat timeout")
                                return
                            if max_age and now - connected_at >= max_age and not self.tasks and not self.sockets:
                                await control.close(1000, "Scheduled reconnect")
                                return
                            await self.send({"type": "heartbeat"})
                    except Exception:
                        await control.close()
                heartbeat = asyncio.create_task(keepalive())
                async for message in self.control:
                    if message.get("type") == "heartbeat_ack":
                        self.last_ack = time.monotonic()
                        continue
                    ident = message.get("id")
                    if message.get("type") == "cancel":
                        task = self.tasks.get(ident)
                        if task:
                            task.cancel()
                    elif isinstance(ident, str) and ident not in self.tasks:
                        if len(self.tasks) >= 64:
                            await self.send({"type": "result", "id": ident, "error": "busy"})
                        else:
                            self.tasks[ident] = asyncio.create_task(self.execute(message))
        finally:
            if heartbeat:
                heartbeat.cancel()
                await asyncio.gather(heartbeat, return_exceptions=True)
            await self.cleanup()
            self.on_status("disconnected")

    async def run(self):
        delay = 1
        while True:
            started = time.monotonic()
            try:
                await self.run_once()
                delay = 1
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("Connection lost (%s); reconnecting", type(exc).__name__)
            if time.monotonic() - started >= 30:
                delay = 1
            self.on_status("reconnecting")
            await asyncio.sleep(delay + random.random())
            delay = min(delay * 2, 30)

    def persist_config(self, config):
        if self.save_config_callback:
            self.save_config_callback(dict(config))
        elif self.config_path:
            save_config(self.config_path, config)


def server_url(address):
    """Accept a host[:port] or HTTP(S)/WS(S) URL; supply the fixed path."""
    if not isinstance(address, str) or not address.strip():
        raise ValueError("请填写服务器域名或 IP，可带端口")
    address = address.strip()
    if any(char.isspace() or ord(char) < 32 for char in address):
        raise ValueError("服务器地址不能包含空白或控制字符")
    if "://" not in address:
        address = "wss://" + address
    parsed = urlsplit(address)
    try:
        port = parsed.port
        valid = (parsed.scheme in ("http", "https", "ws", "wss") and bool(parsed.hostname)
                 and parsed.path in ("", "/", "/upstream-relay") and not parsed.query
                 and not parsed.fragment and not parsed.username and not parsed.password
                 and (port is None or 0 < port <= 65535))
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("服务器地址应为 域名[:端口] 或 http(s)://主机[:端口]")
    scheme = {"http": "ws", "https": "wss"}.get(parsed.scheme, parsed.scheme)
    return f"{scheme}://{parsed.netloc}/upstream-relay"


def normalize_config(value):
    if not isinstance(value, dict):
        raise ValueError("配置必须为 JSON 对象")
    config = dict(value)
    backends = config.pop("backends", None)
    if backends is not None:
        if not isinstance(backends, list) or not 1 <= len(backends) <= 16:
            raise ValueError("后台连接列表须包含 1–16 个后台")
        if not isinstance(backends[0], dict):
            raise ValueError("后台配置须为 JSON 对象")
        global_fields = {key: config[key] for key in
                         ("concurrency", "heartbeat_interval", "max_connection_age", "allowed_hosts",
                          "autostart", "auto_connect") if key in config}
        config = {**backends[0], **global_fields}
    address = config.get("server") if "server" in config else config.get("server_url")
    config["server_url"] = server_url(address)
    config["server"] = address.strip()
    if config.get("auth_key") and config.get("auth_server") != config["server_url"]:
        # An issued credential belongs to one server. Never send it to a newly
        # entered address, even if the user has retained the old pairing key.
        config.pop("auth_key", None)
        config.pop("auth_server", None)
        config.pop("agent_id", None)
    config.setdefault("agent_id", "cloud-" + uuid.uuid4().hex)
    if not isinstance(config.get("agent_id"), str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", config["agent_id"]):
        raise ValueError("agent_id must contain 1-64 letters, digits, dots, dashes or underscores")
    legacy = config.pop("token", "")
    config.setdefault("pairing_key", legacy)
    if config.get("auth_key"):
        if not isinstance(config["auth_key"], str) or not re.fullmatch(r"[A-Za-z0-9_-]{64}", config["auth_key"]):
            raise ValueError("已保存的认证密钥无效，请重新配对")
        config["pairing_key"] = ""
    else:
        pairing = config.get("pairing_key")
        if not isinstance(pairing, str):
            raise ValueError("请填写后台保存的配对密钥")
        config["pairing_key"] = pairing.strip()
        if not 32 <= len(config["pairing_key"]) <= 256 or any(c.isspace() or ord(c) < 32 for c in config["pairing_key"]):
            raise ValueError("配对密钥须为 32–256 个字符，且不含空白；已配对客户端无需填写")
    if not 1 <= int(config.get("concurrency", 16)) <= 64:
        raise ValueError("concurrency must be between 1 and 64")
    if not 5 <= int(config.get("heartbeat_interval", 15)) <= 60:
        raise ValueError("heartbeat_interval must be between 5 and 60 seconds")
    if not 0 <= int(config.get("max_connection_age", 0)) <= 86400:
        raise ValueError("max_connection_age must be between 0 and 86400 seconds")
    if not isinstance(config.get("allowed_hosts", []), list) or not all(isinstance(h, str) and h for h in config.get("allowed_hosts", [])):
        raise ValueError("allowed_hosts must be a list of hostnames")
    config.setdefault("profile_id", uuid.uuid4().hex)
    if not isinstance(config["profile_id"], str) or not re.fullmatch(
            r"[A-Za-z0-9_.-]{1,64}", config["profile_id"]):
        raise ValueError("后台配置 ID 无效")
    if "enabled" in config and type(config["enabled"]) is not bool:
        raise ValueError("后台连接状态必须为布尔值")
    config.setdefault("enabled", True)
    if backends is not None:
        shared = {key: config[key] for key in
                  ("concurrency", "heartbeat_interval", "max_connection_age", "allowed_hosts")
                  if key in config}
        normalized = []
        for index, item in enumerate(backends, 1):
            if not isinstance(item, dict):
                raise ValueError("后台配置须为 JSON 对象")
            backend = normalize_config({**shared, **item})
            backend.setdefault("profile_id", uuid.uuid4().hex)
            if not isinstance(backend["profile_id"], str) or not re.fullmatch(
                    r"[A-Za-z0-9_.-]{1,64}", backend["profile_id"]):
                raise ValueError("后台配置 ID 无效")
            if "enabled" in item and type(item["enabled"]) is not bool:
                raise ValueError("后台连接状态必须为布尔值")
            backend["enabled"] = item.get("enabled", True)
            name = item.get("name") or f"后台 {index}"
            if not isinstance(name, str) or not name.strip() or len(name.strip()) > 64:
                raise ValueError("后台名称须为 1–64 个字符")
            backend["name"] = name.strip()
            normalized.append(backend)
        urls = [item["server_url"] for item in normalized]
        if len(urls) != len(set(urls)):
            raise ValueError("后台连接地址不能重复")
        names = [item["name"].casefold() for item in normalized]
        if len(names) != len(set(names)):
            raise ValueError("后台名称不能重复")
        ids = [item["agent_id"] for item in normalized]
        if len(ids) != len(set(ids)):
            raise ValueError("每个后台必须使用独立的 agent_id")
        profile_ids = [item["profile_id"] for item in normalized]
        if len(profile_ids) != len(set(profile_ids)):
            raise ValueError("后台配置 ID 不能重复")
        # Mirror the first backend at the root for compatibility with existing
        # single-backend UI/config consumers; the list is authoritative.
        root_fields = {key: value for key, value in config.items()
                       if key in ("autostart", "auto_connect")}
        config.update(normalized[0])
        config.update(root_fields)
        config["backends"] = normalized
    return config


class AgentFleet:
    """Run and manage independent relay sessions for multiple backends."""
    def __init__(self, config, config_path, on_status=None, on_config=None):
        self.config = normalize_config(config)
        if not self.config.get("backends"):
            # Promote a legacy single-backend file to the same profile model
            # in memory, so callers can add/remove profiles without replacing
            # the active Agent implementation or interrupting its peers.
            backend = dict(self.config)
            backend.setdefault("name", "后台 1")
            self.config = normalize_config(dict(self.config, backends=[backend]))
        self.config_path = Path(config_path) if config_path is not None else None
        if not self.config_path:
            raise ValueError("请指定可写的配置文件以保存配对认证")
        self.on_status = on_status or (lambda *args: None)
        self.on_config = on_config or (lambda config: None)
        self._persist_lock = threading.RLock()
        self._entries = {}
        self._generation_history = {}
        self._loop = None
        self._closed = None
        self._operation_lock = asyncio.Lock()
        for backend in self.config["backends"]:
            self._entries[backend["profile_id"]] = {
                "config": dict(backend), "agent": None, "task": None, "generation": 0}
            self._generation_history[backend["profile_id"]] = 0
            self._make_agent(backend)

    @property
    def agents(self):
        """Compatibility view of configured agents, in profile order."""
        return [self._entries[item["profile_id"]]["agent"]
                for item in self.config["backends"]]

    def _make_agent(self, backend):
        profile_id = backend["profile_id"]
        entry = self._entries[profile_id]
        generation = entry["generation"]
        def status(state):
            current = self._entries.get(profile_id)
            if current is None or current["generation"] != generation:
                return
            name = current["config"].get("name", "后台")
            self.on_status(profile_id, name, generation, state)
        def paired(value):
            self._paired(profile_id, generation, value)
        def save(value):
            self._save_backend(profile_id, generation, value)
        entry["config"] = dict(backend)
        entry["agent"] = Agent(backend, config_path=self.config_path,
                               on_status=status, on_config=paired,
                               save_config_callback=save)

    def _save_backend(self, profile_id, generation, backend=None):
        if backend is None:
            # Keep the original private index-based helper usable by older
            # callers/tests while runtime callbacks use stable profile IDs.
            backend = generation
            profile_id = self._profile_key(profile_id)
            entry = self._entries.get(profile_id)
            if entry is None:
                return False
            generation = entry["generation"]
        with self._persist_lock:
            entry = self._entries.get(profile_id)
            if entry is None or entry["generation"] != generation:
                return False
            config = dict(self.config)
            backends = [dict(item) for item in config["backends"]]
            index = next((i for i, item in enumerate(backends)
                          if item["profile_id"] == profile_id), None)
            if index is None:
                return False
            backends[index] = dict(backend, profile_id=profile_id,
                                   name=backends[index].get("name", "后台"))
            config["backends"] = backends
            config.pop("name", None)
            normalized = normalize_config(config)
            save_config(self.config_path, normalized)
            self.config = normalized
            entry["config"] = next(item for item in normalized["backends"]
                                   if item["profile_id"] == profile_id)
            # Propagate runtime toggles and issued credentials to the GUI's
            # saved snapshot as well as the on-disk Fleet configuration.
            self.on_config(dict(normalized))
            return True

    def _profile_key(self, value):
        """Resolve a persisted profile id (legacy integer indexes included)."""
        if isinstance(value, int):
            profiles = self.config["backends"]
            if not 0 <= value < len(profiles):
                return None
            return profiles[value]["profile_id"]
        return value

    def _bump_generation(self, profile_id, entry):
        generation = max(entry["generation"], self._generation_history.get(profile_id, -1)) + 1
        entry["generation"] = generation
        self._generation_history[profile_id] = generation
        return generation

    def _paired(self, profile_id, generation, backend):
        entry = self._entries.get(profile_id)
        if entry is None or entry["generation"] != generation:
            return
        self.on_config(dict(self.config))

    def _compat_save_backend(self, profile_id, backend):
        key = self._profile_key(profile_id)
        entry = self._entries.get(key)
        if key is None or entry is None:
            return False
        return self._save_backend(key, entry["generation"], backend)

    async def run(self):
        if self._loop is not None:
            raise RuntimeError("AgentFleet is already running")
        self._loop = asyncio.get_running_loop()
        # Locks can bind to a loop after contention.  Recreate this one for
        # each Fleet run so a stopped instance can be started on a new loop.
        self._operation_lock = asyncio.Lock()
        self._closed = asyncio.Event()
        try:
            for profile in self.config["backends"]:
                if profile.get("enabled", True):
                    self._start_entry(profile["profile_id"])
                else:
                    self.on_status(profile["profile_id"], profile.get("name", "后台"),
                                   self._entries[profile["profile_id"]]["generation"],
                                   "disconnected")
            await self._closed.wait()
        finally:
            async with self._operation_lock:
                for entry in list(self._entries.values()):
                    await self._stop_entry(entry)
                self._loop = None
                self._closed = None

    def _start_entry(self, profile_id):
        entry = self._entries.get(profile_id)
        if entry is None:
            raise ValueError("找不到所选后台")
        task = entry.get("task")
        if task and not task.done():
            return False
        self._make_agent(entry["config"])
        entry["task"] = asyncio.create_task(entry["agent"].run())
        return True

    async def _stop_entry(self, entry):
        task = entry.get("task")
        if task and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        entry["task"] = None

    async def connect_backend(self, profile_id):
        """Connect or reconnect one saved backend without interrupting peers."""
        if self._loop is None:
            raise RuntimeError("后台管理器尚未启动")
        async with self._operation_lock:
            if self._loop is not asyncio.get_running_loop():
                raise RuntimeError("后台管理器尚未启动")
            return self._connect_backend_locked(profile_id)

    def _connect_backend_locked(self, profile_id):
        entry = self._entries.get(profile_id)
        if entry is None:
            raise ValueError("找不到所选后台")
        if entry.get("task") and not entry["task"].done():
            return False
        updated = dict(entry["config"], enabled=True)
        if not self._save_backend(profile_id, entry["generation"], updated):
            raise RuntimeError("后台配置已变化，请重新打开管理窗口")
        self._bump_generation(profile_id, entry)
        entry["config"] = updated
        # The previous Agent's callbacks carry the old generation; bind
        # a fresh Agent before starting so its new states are accepted.
        self._make_agent(updated)
        return self._start_entry(profile_id)

    async def disconnect_backend(self, profile_id):
        """Disconnect one backend and keep all other sessions running."""
        if self._loop is None:
            raise RuntimeError("后台管理器尚未启动")
        async with self._operation_lock:
            if self._loop is not asyncio.get_running_loop():
                raise RuntimeError("后台管理器尚未启动")
            return await self._disconnect_backend_locked(profile_id)

    async def _disconnect_backend_locked(self, profile_id):
        entry = self._entries.get(profile_id)
        if entry is None:
            raise ValueError("找不到所选后台")
        task = entry.get("task")
        was_running = bool(task and not task.done())
        updated = dict(entry["config"], enabled=False)
        if not self._save_backend(profile_id, entry["generation"], updated):
            raise RuntimeError("后台配置已变化，请重新打开管理窗口")
        self._bump_generation(profile_id, entry)
        entry["config"] = updated
        if was_running:
            await self._stop_entry(entry)
        self.on_status(profile_id, updated.get("name", "后台"),
                       entry["generation"], "disconnected")
        return was_running

    async def toggle_backend(self, profile_id):
        """Toggle a profile based on its task, not possibly-lagging UI state."""
        if self._loop is None:
            raise RuntimeError("后台管理器尚未启动")
        async with self._operation_lock:
            if self._loop is not asyncio.get_running_loop():
                raise RuntimeError("后台管理器尚未启动")
            entry = self._entries.get(profile_id)
            if entry is None:
                raise ValueError("找不到所选后台")
            task = entry.get("task")
            if task and not task.done():
                return await self._disconnect_backend_locked(profile_id)
            return self._connect_backend_locked(profile_id)

    async def update_profiles(self, profiles):
        """Apply a complete update even if the caller is cancelled mid-stop."""
        update = asyncio.create_task(self._update_profiles_locked(
            [dict(item) for item in profiles]))
        try:
            return await asyncio.shield(update)
        except asyncio.CancelledError:
            # A cancellation commonly means the GUI is stopping the worker.
            # Finish the already-persisted update before propagating it so
            # Fleet.run's final cleanup sees a consistent entry table.
            with contextlib.suppress(Exception, asyncio.CancelledError):
                await update
            raise

    async def _update_profiles_locked(self, profiles):
        """Apply additions, removals, and edits while preserving unchanged peers."""
        if self._loop is None:
            raise RuntimeError("后台管理器尚未启动")
        async with self._operation_lock:
            if self._loop is not asyncio.get_running_loop():
                raise RuntimeError("后台管理器尚未启动")
            values = dict(self.config, backends=[dict(item) for item in profiles])
            current = {item["profile_id"]: item for item in self.config["backends"]}
            for item in values["backends"]:
                old = current.get(item.get("profile_id"))
                if old:
                    # The manager UI edits backend details, but runtime
                    # enablement is controlled by connect/disconnect actions.
                    # Carry the latest value here so an immediately-following
                    # Save List cannot race a queued toggle and revert it.
                    item["enabled"] = old.get("enabled", True)
                if old and not item.get("auth_key"):
                    try:
                        same_server = server_url(item.get("server", item.get("server_url"))) == old["server_url"]
                    except (TypeError, ValueError):
                        same_server = False
                    # A manager dialog can remain open across pairing. Its
                    # snapshot then has the pre-pair pairing key and the same
                    # agent ID, while the live config already has the issued
                    # auth key. Preserve that newer credential. An explicit
                    # re-pair removes agent_id in the editor, so it will not
                    # take this stale-snapshot path.
                    stale_pre_pair_snapshot = (
                        bool(item.get("pairing_key")) and
                        item.get("agent_id") == old.get("agent_id"))
                    if same_server and old.get("auth_key") and (
                            not item.get("pairing_key") or stale_pre_pair_snapshot):
                        item.update(auth_key=old["auth_key"], auth_server=old["auth_server"],
                                    pairing_key="", agent_id=old["agent_id"])
            normalized = normalize_config(values)
            requested = {item["profile_id"]: item for item in normalized["backends"]}
            old_configs = {profile_id: dict(entry["config"])
                           for profile_id, entry in self._entries.items()}
            save_config(self.config_path, normalized)
            self.config = normalized
            for profile_id, entry in self._entries.items():
                if profile_id not in requested or requested[profile_id] != old_configs[profile_id]:
                    self._bump_generation(profile_id, entry)
            for profile_id in list(self._entries):
                entry = self._entries[profile_id]
                replacement = requested.get(profile_id)
                if replacement is None:
                    await self._stop_entry(entry)
                    self.on_status(profile_id, old_configs[profile_id].get("name", "后台"),
                                   entry["generation"], "disconnected")
                    del self._entries[profile_id]
                    continue
                if replacement != old_configs[profile_id]:
                    was_running = bool(entry.get("task") and not entry["task"].done())
                    await self._stop_entry(entry)
                    entry["config"] = dict(replacement)
                    self._make_agent(replacement)
                    if was_running and replacement.get("enabled", True):
                        self._start_entry(profile_id)
                    elif was_running:
                        self.on_status(profile_id, replacement.get("name", "后台"),
                                       entry["generation"], "disconnected")
                del requested[profile_id]
            for profile_id, backend in requested.items():
                generation = self._generation_history.get(profile_id, -1) + 1
                self._generation_history[profile_id] = generation
                entry = {"config": dict(backend), "agent": None, "task": None,
                         "generation": generation}
                self._entries[profile_id] = entry
                self._make_agent(backend)
                if backend.get("enabled", True):
                    self._start_entry(profile_id)
            self.on_config(dict(normalized))
            return dict(normalized)


def load_config(path):
    return normalize_config(json.loads(Path(path).read_text(encoding="utf-8-sig")))


def save_config(path, config):
    path = Path(path)
    temporary = path.with_name(path.name + ".tmp")
    descriptor = os.open(str(temporary), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as output:
        json.dump(config, output, ensure_ascii=False, indent=2)
        output.flush()
        os.fsync(output.fileno())
    temporary.replace(path)


def configure_console(path):
    saved = {}
    if Path(path).exists():
        with contextlib.suppress(OSError, ValueError):
            saved = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(saved, dict):
        saved = {}
    print("专属上游转发程序：首次填写服务器地址和配对密钥，配对后自动保存独立认证。")
    print("域名默认使用 HTTPS/443；无 TLS 的独立端口请填写 http://IP:端口。")
    while True:
        try:
            if saved.get("backends"):
                configured = []
                for index, profile in enumerate(saved["backends"], 1):
                    profile = dict(profile)
                    label = profile.get("name", f"后台 {index}")
                    default_server = profile.get("server") or profile.get("server_url") or ""
                    prompt = f"{label} 服务器域名/IP" + (f" [{default_server}]" if default_server else "") + "："
                    address = input(prompt).strip() or default_server
                    pairing = getpass.getpass(f"{label} 配对密钥（已配对可直接回车）：")
                    profile["server"] = address
                    if pairing:
                        for key in ("agent_id", "auth_key", "auth_server", "token"):
                            profile.pop(key, None)
                        profile["pairing_key"] = pairing
                    configured.append(profile)
                config = normalize_config(dict(saved, backends=configured))
                save_config(path, config)
                return config
            default_server = saved.get("server") or saved.get("server_url") or ""
            server = input("服务器域名/IP（可带端口）" + (f" [{default_server}]" if default_server else "") + "：").strip() or default_server
            pairing = getpass.getpass("配对密钥（不回显，已配对可直接回车；输入新密钥将重新配对）：")
            values = dict(saved, server=server)
            if pairing:
                for key in ("agent_id", "auth_key", "auth_server", "token"):
                    values.pop(key, None)
                values["pairing_key"] = pairing
            config = normalize_config(values)
            save_config(path, config)
            return config
        except ValueError as exc:
            print(str(exc))


def main():
    parser = argparse.ArgumentParser(description="TVK private upstream relay agent")
    default_dir = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).parent
    parser.add_argument("--config", default=str(default_dir / "config.json"))
    parser.add_argument("--gui", action="store_true", help="显示配置和连接窗口")
    parser.add_argument("--no-gui", action="store_true", help="使用已保存配置运行，适合服务或任务计划")
    parser.add_argument("--minimized", action="store_true", help="启动时最小化窗口")
    parser.add_argument("--configure", action="store_true", help="设置服务器地址和配对密钥；已配对可直接回车保留认证")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.gui or (sys.platform == "win32" and not args.no_gui):
        if __package__:
            from .gui import run_gui
        else:
            from gui import run_gui
        run_gui(args.config, minimized=args.minimized)
        return
    try:
        if args.configure or (not Path(args.config).exists() and sys.stdin and sys.stdin.isatty()):
            config = configure_console(args.config)
        else:
            try:
                config = load_config(args.config)
            except (ValueError, FileNotFoundError):
                if not (sys.stdin and sys.stdin.isatty()):
                    raise
                config = configure_console(args.config)
        async def run():
            runner = (AgentFleet(config, args.config) if config.get("backends")
                      else Agent(config, config_path=args.config))
            task = asyncio.create_task(runner.run())
            loop = asyncio.get_running_loop()
            for signum in (signal.SIGINT, signal.SIGTERM):
                with contextlib.suppress(NotImplementedError):
                    loop.add_signal_handler(signum, task.cancel)
            with contextlib.suppress(asyncio.CancelledError):
                await task
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
    except (ValueError, OSError) as exc:
        log.error("配置读取失败：%s", "配置文件不存在，请先运行 --configure" if isinstance(exc, FileNotFoundError) else type(exc).__name__)
        raise SystemExit(2) from None


if __name__ == "__main__":
    main()
