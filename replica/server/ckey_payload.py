"""Verified cKey payload primitives. Standard library only; no native execution.

Evidence: libqimei.so 0x124c54..0x1252f0 (TEA/whitening),
0x125444..0x125690 (alphabet), 0x1132a4 (length-prefixed strings).
"""
from __future__ import annotations

import base64
import struct

DELTA = 0x9E3779B9
MASK = 0xFFFFFFFF
VSKEY_KEY = bytes.fromhex("1f51d36b8cc8dc9f0842880c7486bab5")
WHITENING = bytes.fromhex("842eed08f066e6ea48b4caa991ed6ff3")
LEGACY_WHITENING = WHITENING + bytes(18)


class PayloadError(ValueError):
    pass


def xor(a: bytes, b: bytes) -> bytes:
    if len(a) != len(b):
        raise ValueError("XOR operands must have equal lengths")
    return bytes(x ^ y for x, y in zip(a, b))


def tea_block(block: bytes, key: bytes, *, decrypt: bool = False) -> bytes:
    if len(block) != 8 or len(key) != 16:
        raise ValueError("TEA requires an 8-byte block and a 16-byte key")
    a, b = struct.unpack(">2I", block)
    k0, k1, k2, k3 = struct.unpack(">4I", key)
    total = (DELTA * 16) & MASK if decrypt else 0
    for _ in range(16):
        if decrypt:
            b = (b - (((a << 4) + k2) ^ (a + total) ^ ((a >> 5) + k3))) & MASK
            a = (a - (((b << 4) + k0) ^ (b + total) ^ ((b >> 5) + k1))) & MASK
            total = (total - DELTA) & MASK
        else:
            total = (total + DELTA) & MASK
            a = (a + (((b << 4) + k0) ^ (b + total) ^ ((b >> 5) + k1))) & MASK
            b = (b + (((a << 4) + k2) ^ (a + total) ^ ((a >> 5) + k3))) & MASK
    return struct.pack(">2I", a, b)


def hash131(data: bytes) -> int:
    result = 0
    for b in data:
        result = (result * 131 + b) & MASK
    return result & 0x7FFFFFFF


def qqtea_decrypt(cipher: bytes, key: bytes) -> tuple[bytes, bytes]:
    """Return (message, random header); validate seven trailing zero bytes."""
    if len(cipher) < 16 or len(cipher) % 8:
        raise PayloadError("Invalid TEA ciphertext length")
    previous_cipher = previous_mixed = bytes(8)
    blocks = []
    for pos in range(0, len(cipher), 8):
        block = cipher[pos:pos + 8]
        mixed = tea_block(xor(block, previous_mixed), key, decrypt=True)
        blocks.append(xor(mixed, previous_cipher))
        previous_cipher, previous_mixed = block, mixed
    padded = b"".join(blocks)
    start = (padded[0] & 7) + 3
    if start + 7 > len(padded) or padded[-7:] != bytes(7):
        raise PayloadError("TEA padding check failed (wrong key, encoding or damaged data)")
    return padded[start:-7], padded[:start]


def qqtea_encrypt(message: bytes, key: bytes, header: bytes) -> bytes:
    pad = (-(len(message) + 10)) & 7
    if len(header) != pad + 3 or (header[0] & 7) != pad:
        raise PayloadError("Random header does not match message padding")
    padded = header + message + bytes(7)
    previous_cipher = previous_mixed = bytes(8)
    blocks = []
    for pos in range(0, len(padded), 8):
        mixed = xor(padded[pos:pos + 8], previous_cipher)
        block = xor(tea_block(mixed, key), previous_mixed)
        blocks.append(block)
        previous_cipher, previous_mixed = block, mixed
    return b"".join(blocks)


def decode64(text: str) -> bytes:
    """Native alphabet ends in '_-': underscore=62, hyphen=63."""
    translated = text.translate(str.maketrans("_-", "+/"))
    try:
        return base64.b64decode(translated + "=" * (-len(text) % 4), validate=True)
    except (ValueError, TypeError) as exc:
        raise PayloadError("Invalid native base64") from exc


def encode64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii").rstrip("=").translate(str.maketrans("+/", "_-"))


def whiten(data: bytes, mask: bytes = WHITENING) -> bytes:
    if not mask:
        raise PayloadError("Whitening mask cannot be empty")
    return bytes(b ^ mask[i % len(mask)] for i, b in enumerate(data))


def decrypt_container(blob: bytes, key: bytes) -> dict:
    if len(blob) < 20 or (len(blob) - 4) % 8:
        raise PayloadError("Invalid container length")
    message, header = qqtea_decrypt(blob[:-4], key)
    tag = hash131(message)
    if blob[-4:] not in (struct.pack(">I", tag), struct.pack("<I", tag)):
        raise PayloadError("Container hash131 check failed")
    return {"plaintext": message, "random_header": header,
            "hash131": tag, "tag_bytes": blob[-4:]}


def encrypt_container(message: bytes, key: bytes, header: bytes, *, tag_order="big") -> bytes:
    return qqtea_encrypt(message, key, header) + hash131(message).to_bytes(4, tag_order)


def length_records(plain: bytes, *, offset=2) -> list[bytes]:
    records = []
    while offset < len(plain):
        if offset + 2 > len(plain):
            raise PayloadError("Truncated record length")
        size = int.from_bytes(plain[offset:offset + 2], "big")
        offset += 2
        if offset + size > len(plain):
            raise PayloadError("Record exceeds plaintext boundary")
        records.append(plain[offset:offset + size])
        offset += size
    return records


def decrypt_vskey(vskey: str) -> dict:
    try:
        blob = bytes.fromhex(vskey)
    except ValueError as exc:
        raise PayloadError("vskey must be hexadecimal") from exc
    result = decrypt_container(blob, VSKEY_KEY)
    plain = result["plaintext"]
    if len(plain) < 2 or int.from_bytes(plain[:2], "big") != len(plain) - 2:
        raise PayloadError("Invalid vskey plaintext length")
    records = length_records(plain)
    if len(records) != 4 or len(records[2]) != 16:
        raise PayloadError("Expected four vskey records and a 16-byte payload key")
    return {**result, "records": records, "key": records[2], "prefix": records[3]}


def decrypt_ckey(ckey: str, vskey: str, *, legacy=False) -> dict:
    context = decrypt_vskey(vskey)
    prefix = context["prefix"].decode("ascii")
    if not ckey.startswith(prefix):
        raise PayloadError(f"Expected cKey prefix {prefix!r}")
    encoded = decode64(ckey[len(prefix):])
    result = decrypt_container(whiten(encoded, LEGACY_WHITENING if legacy else WHITENING), context["key"])
    return {**result, "prefix": prefix, "raw": encoded, "key": context["key"]}


def encrypt_ckey(plaintext: bytes, vskey: str, random_header: bytes, *, legacy=False) -> str:
    context = decrypt_vskey(vskey)
    blob = encrypt_container(plaintext, context["key"], random_header)
    return context["prefix"].decode("ascii") + encode64(whiten(blob, LEGACY_WHITENING if legacy else WHITENING))


# Field names with an offset suffix deliberately leave their semantics open.
# Addresses are relative to x19 at 0x1247e0, not wire offsets or TLV tags.
HEAD = ("magic", "format", "sdk_id", "platform", "int_arg", "ts")
FIRST_STRINGS = ("drm_blob", "reserved_788", "ckey_version", "vid", "guid")
MODE0_STRINGS = tuple(f"env_{off:x}" for off in range(0x8f0, 0x9b0, 0x18))
MAIN_STRINGS = ("sdk_version", "json_str", "environment_json", "inner_q36",
                "qimei", "opaque_860", "startup_878", "env_8a8",
                "env_9c8", "env_9e0", "opaque_9f8", "env_a28",
                "env_a40", "env_a60")


def payload_schema(mode: int, int_mask: int):
    """Wire order verified at 0x1247e0..0x124c50; lengths are unsigned BE."""
    yield from ((name, "u32") for name in HEAD)
    yield from ((name, "bytes") for name in FIRST_STRINGS)
    yield "int_mask", "u32"
    yield from ((f"int_{i}", "u32") for i in range(32) if int_mask & (1 << i))
    if mode == 0:
        yield from ((name, "bytes") for name in MODE0_STRINGS)
    elif mode in (1, 2):
        yield "env_8d8", "bytes"
    yield from ((name, "bytes") for name in MAIN_STRINGS)
    yield from ((name, "u32") for name in ("env_a78", "env_a58", "env_a5c"))
    yield from ((name, "bytes") for name in ("env_a80", "env_a98", "env_ab0"))
    yield from ((name, "u32") for name in ("env_ac8", "env_acc"))
    yield from ((name, "bytes") for name in ("env_ad0", "sdk_version_ae8"))
    yield from ((name, "u32") for name in ("env_b00", "env_b04"))


def parse_payload(plain: bytes) -> list[dict]:
    """Parse all fields, retaining binary data and each exact wire offset."""
    if len(plain) < 26 or int.from_bytes(plain[:2], "big") != len(plain) - 2:
        raise PayloadError("Payload body length does not match its u16 prefix")
    offset = 2
    fields = []

    def read(name, kind):
        nonlocal offset
        start = offset
        size = 4 if kind == "u32" else 2
        if offset + size > len(plain):
            raise PayloadError(f"Truncated {name} at offset {offset}")
        value = int.from_bytes(plain[offset:offset + size], "big")
        offset += size
        if kind == "bytes":
            size = value
            if offset + size > len(plain):
                raise PayloadError(f"{name} exceeds payload boundary")
            value = plain[offset:offset + size]
            offset += size
        fields.append(dict(name=name, kind=kind, offset=start, length=size, value=value))
        return value

    header = {name: read(name, "u32") for name in HEAD}
    for name in FIRST_STRINGS:
        read(name, "bytes")
    mask = read("int_mask", "u32")
    schema = list(payload_schema(header["int_arg"], mask))
    for name, kind in schema[len(HEAD) + len(FIRST_STRINGS) + 1:]:
        read(name, kind)
    if offset != len(plain):
        raise PayloadError(f"Unexpected trailing payload bytes: {len(plain) - offset}")
    return fields


def serialize_payload(values: dict) -> bytes:
    """Serialize a complete field map. Missing environment fields are errors."""
    result = bytearray()
    for name, kind in payload_schema(int(values["int_arg"]), int(values["int_mask"])):
        value = values[name]
        if kind == "u32":
            result.extend(struct.pack(">I", int(value) & MASK))
        else:
            value = value.encode("utf-8", "surrogateescape") if isinstance(value, str) else bytes(value)
            if len(value) > 65535:
                raise PayloadError(f"{name} exceeds u16 length limit")
            result.extend(struct.pack(">H", len(value)))
            result.extend(value)
    if len(result) > 65535:
        raise PayloadError("Payload body exceeds u16 length limit")
    return struct.pack(">H", len(result)) + result


def fields_for_json(fields: list[dict]) -> list[dict]:
    result = []
    for field in fields:
        item = {k: v for k, v in field.items() if k != "value"}
        value = field["value"]
        if isinstance(value, bytes):
            item["hex"] = value.hex()
            try:
                item["text"] = value.decode("utf-8")
            except UnicodeDecodeError:
                item["text"] = None
        else:
            item["value"] = value
            item["signed"] = value - 2**32 if value >= 2**31 else value
        result.append(item)
    return result
