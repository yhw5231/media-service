"""Version 3 relay channel: PSK-authenticated X25519, HKDF and AES-256-GCM.

Only fresh public handshake material is visible to WebSocket intermediaries.
Credentials, pairing acknowledgements and every application message are sealed.
The persistent credential SHA-256 is the PSK, so existing pairings still work;
that database verifier must consequently be protected like an authentication key.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

VERSION = 3
MAX_PLAINTEXT = 24 * 1024 * 1024
MAX_FRAME = MAX_PLAINTEXT + 28
_MAGIC = b"TVK3"
_DOMAIN = b"TVK private relay v3 X25519 HKDF-SHA256 AES-256-GCM\0"
_AGENT_ID = re.compile(r"[A-Za-z0-9_.-]{1,64}\Z")


class RelayProtocolError(ValueError):
    """Fail closed without including plaintext or credentials in errors."""


def credential_secret(credential):
    return hashlib.sha256(credential.encode("utf-8")).digest()


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def _encode(value):
    return base64.b64encode(value).decode("ascii")


def _decode(value):
    if not isinstance(value, str) or len(value) != 44:
        raise RelayProtocolError("Invalid relay handshake")
    try:
        decoded = base64.b64decode(value, validate=True)
    except ValueError:
        raise RelayProtocolError("Invalid relay handshake") from None
    if len(decoded) != 32 or _encode(decoded) != value:
        raise RelayProtocolError("Invalid relay handshake")
    return decoded


def _hello():
    private = X25519PrivateKey.generate()
    public = private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return private, {"type": "secure_hello", "version": VERSION,
                     "nonce": _encode(os.urandom(32)), "public_key": _encode(public)}


def validate_hello(value, client=False):
    keys = {"type", "version", "nonce", "public_key"}
    if client:
        keys |= {"agent_id", "mode"}
    if (not isinstance(value, dict) or set(value) != keys
            or value.get("type") != "secure_hello"
            or type(value.get("version")) is not int or value["version"] != VERSION):
        raise RelayProtocolError("Encrypted relay protocol v3 required; update both peers")
    if client and (not isinstance(value["agent_id"], str) or not _AGENT_ID.fullmatch(value["agent_id"])
                   or value["mode"] not in ("pair", "auth")):
        raise RelayProtocolError("Invalid relay handshake")
    _decode(value["nonce"])
    _decode(value["public_key"])
    return value


async def read_hello(socket, client=False):
    raw = await asyncio.wait_for(socket.recv(), 10)
    if not isinstance(raw, str) or len(raw) > 1024:
        raise RelayProtocolError("Invalid relay handshake")
    try:
        return validate_hello(json.loads(raw), client=client)
    except (ValueError, TypeError):
        raise RelayProtocolError("Encrypted relay protocol v3 required; update both peers") from None


class SessionCipher:
    """Separate keys and counters for each direction; never reuse a nonce."""
    def __init__(self, material, transcript, client):
        if len(material) != 72:
            raise ValueError("Invalid session material")
        c2s, s2c = material[:32], material[32:64]
        cp, sp = material[64:68], material[68:72]
        self._send = AESGCM(c2s if client else s2c)
        self._recv = AESGCM(s2c if client else c2s)
        self._send_prefix, self._recv_prefix = (cp, sp) if client else (sp, cp)
        self._send_aad = _DOMAIN + transcript + (b"C" if client else b"S")
        self._recv_aad = _DOMAIN + transcript + (b"S" if client else b"C")
        self._sent = self._received = 0
        self._failed = False

    def seal(self, message):
        if self._failed or self._sent >= 2 ** 64:
            raise RelayProtocolError("Relay session unavailable")
        if not isinstance(message, dict):
            raise RelayProtocolError("Invalid relay message")
        data = _json(message)
        if len(data) > MAX_PLAINTEXT:
            raise RelayProtocolError("Relay message too large")
        sequence = self._sent.to_bytes(8, "big")
        header = _MAGIC + sequence
        encrypted = self._send.encrypt(self._send_prefix + sequence, data, self._send_aad + header)
        self._sent += 1
        return header + encrypted

    def open(self, frame):
        try:
            if (self._failed or not isinstance(frame, bytes) or not 28 <= len(frame) <= MAX_FRAME
                    or frame[:4] != _MAGIC or self._received >= 2 ** 64
                    or int.from_bytes(frame[4:12], "big") != self._received):
                raise ValueError
            plaintext = self._recv.decrypt(self._recv_prefix + frame[4:12], frame[12:],
                                           self._recv_aad + frame[:12])
            message = json.loads(plaintext)
            if not isinstance(message, dict):
                raise ValueError
            self._received += 1
            return message
        except (InvalidTag, ValueError, TypeError, UnicodeError):
            self._failed = True
            raise RelayProtocolError("Relay message authentication failed") from None


def _session(private, client_hello, server_hello, secret, client):
    if not isinstance(secret, bytes) or len(secret) != 32:
        raise RelayProtocolError("Invalid relay authentication material")
    transcript = hashlib.sha256(_DOMAIN + _json(client_hello) + b"\0" + _json(server_hello)).digest()
    remote = server_hello if client else client_hello
    try:
        shared = private.exchange(X25519PublicKey.from_public_bytes(_decode(remote["public_key"])))
    except ValueError:
        raise RelayProtocolError("Invalid relay key exchange") from None
    material = HKDF(algorithm=hashes.SHA256(), length=72, salt=transcript,
                    info=_DOMAIN).derive(shared + secret)
    return SessionCipher(material, transcript, client)


class SecureChannel:
    def __init__(self, socket, cipher):
        self.socket, self.cipher = socket, cipher
        self._send_lock = asyncio.Lock()

    async def send(self, message):
        # Keep counter allocation and transport ordering atomic across RPC/tasks.
        async with self._send_lock:
            try:
                await self.socket.send(self.cipher.seal(message))
            except BaseException:
                self.cipher._failed = True
                await self.socket.close(1008, "Encrypted relay send failed")
                raise

    async def recv(self):
        try:
            return self.cipher.open(await self.socket.recv())
        except RelayProtocolError:
            await self.socket.close(1008, "Encrypted relay authentication failed")
            raise

    async def close(self, code=1000, reason=""):
        await self.socket.close(code, reason)

    def __aiter__(self):
        return self

    async def __anext__(self):
        # Match WebSocket async iteration for a clean, normal disconnect.
        from websockets.exceptions import ConnectionClosedOK
        try:
            return await self.recv()
        except ConnectionClosedOK:
            raise StopAsyncIteration from None


async def client_handshake(socket, agent_id, secret, mode):
    private, hello = _hello()
    hello.update(agent_id=agent_id, mode=mode)
    validate_hello(hello, client=True)
    await socket.send(_json(hello).decode("ascii"))
    remote = await read_hello(socket)
    channel = SecureChannel(socket, _session(private, hello, remote, secret, True))
    proof = await asyncio.wait_for(channel.recv(), 10)
    if proof != {"type": "server_proof", "version": VERSION}:
        raise RelayProtocolError("Relay server authentication failed")
    await channel.send({"type": "client_proof", "version": VERSION})
    return channel


async def server_handshake(socket, hello, secret):
    validate_hello(hello, client=True)
    private, response = _hello()
    channel = SecureChannel(socket, _session(private, hello, response, secret, False))
    await socket.send(_json(response).decode("ascii"))
    await channel.send({"type": "server_proof", "version": VERSION})
    proof = await asyncio.wait_for(channel.recv(), 10)
    if proof != {"type": "client_proof", "version": VERSION}:
        raise RelayProtocolError("Relay client authentication failed")
    return channel
