"""Pure equivalents of context transforms identified in the bundled library."""
from __future__ import annotations

import hashlib
import json
import struct
from dataclasses import dataclass, field

try:
    from .ckey_payload import xor
    from .ckey_aes import aes_cbc_encrypt
except ImportError:
    from ckey_payload import xor
    from ckey_aes import aes_cbc_encrypt


def protobuf_bytes(number: int, value: bytes) -> bytes:
    def varint(value):
        result = bytearray()
        while value > 127:
            result.append((value & 127) | 128)
            value >>= 7
        result.append(value)
        return bytes(result)
    return varint((number << 3) | 2) + varint(len(value)) + value


def environment_cipher(fields: dict[int, bytes], *, pid=0) -> bytes:
    """0x58dd8 protobuf -> 0x5aaec AES-CBC, with PKCS#7 padding."""
    # The observed emulator PID is zero on this JNI path (not getpid()).
    if pid != 0:
        raise ValueError("Nonzero JNI PID serialization is not yet verified")
    plain = bytes((8, 0)) + b"".join(protobuf_bytes(i, fields[i]) for i in range(2, 16))
    size = 16 - len(plain) % 16
    return aes_cbc_encrypt(b"0d6730bbf187553d", b"5e8884adb256969a", plain + bytes((size,)) * size)


@dataclass
class EmulatorContext:
    """Explicit environment of the bundled JNI stubs, not a real phone.

    SDK fields are kept as source values; the 80-byte ciphertext is calculated.
    Fingerprint codes and startup suffix remain observed environment constants.
    Their derivation and the data/lrs branch are still under investigation.
    """
    startup_ts: int
    startup_suffix: str
    sdk_version: str = "8.1.3.171"
    package: str = "com.tencent.qqlive"
    fingerprints: dict = field(default_factory=lambda: dict(
        bat="x7kpm9wl3v", cfls=["74zxj6xd79"], cp="74zxj6xd79",
        csal=["m5h0zchrh5", "9x7k6uc7xw", "pplro0qj0r", "k7tslimq88", "o4stei6utn"],
        csfld="74zxj6xd79", cste="8qnchzrchl"))

    @property
    def startup(self) -> str:
        return str(self.startup_ts) + "0" * 19

    def environment_json(self) -> str:
        values = dict(self.fingerprints)
        values.update(dd="0" * 16 + str(self.startup_ts) + self.startup_suffix,
                      lv="v4.0", sd=self.startup)
        return json.dumps(values, sort_keys=True, ensure_ascii=False, separators=(",", ":"))

    def payload_fields(self) -> dict:
        fields = {i: b"" for i in range(2, 16)}
        fields.update({5: b"Android ,level -1", 8: b"0", 9: self.sdk_version.encode(),
                       10: bytes.fromhex("5001"), 11: b"00000000"})
        result = dict(magic=0x4215, format=21, sdk_id=4567,
            reserved_788=b"", sdk_version=self.sdk_version,
            environment_json=self.environment_json(), startup_878=self.startup, env_8a8="0" * 16,
            env_9c8=b"", env_9e0=b"", opaque_9f8=environment_cipher(fields),
            env_a28=b"", env_a40="0.00", env_a60=b"",
            env_a78=-999, env_a58=0, env_a5c=-999, env_a80=b"", env_a98=b"", env_ab0=b"",
            env_ac8=0, env_acc=0, env_ad0="-999", sdk_version_ae8=self.sdk_version,
            env_b00=-1, env_b04=-1, env_8d8=b"")
        for offset, value in zip(range(0x8f0, 0x9b0, 0x18),
                (self.package, "error", "", "null", self.package, "", "null", "")):
            result[f"env_{offset:x}"] = value
        return result


def chacha_block(state: bytes) -> bytes:
    """20-round ChaCha block, including the input-state addition."""
    initial = list(struct.unpack("<16I", state))
    x = initial.copy()

    def rotate(v, n):
        return ((v << n) | (v >> (32 - n))) & 0xffffffff

    def quarter(a, b, c, d):
        x[a] = (x[a] + x[b]) & 0xffffffff
        x[d] = rotate(x[d] ^ x[a], 16)
        x[c] = (x[c] + x[d]) & 0xffffffff
        x[b] = rotate(x[b] ^ x[c], 12)
        x[a] = (x[a] + x[b]) & 0xffffffff
        x[d] = rotate(x[d] ^ x[a], 8)
        x[c] = (x[c] + x[d]) & 0xffffffff
        x[b] = rotate(x[b] ^ x[c], 7)

    for _ in range(10):
        for indices in ((0, 4, 8, 12), (1, 5, 9, 13), (2, 6, 10, 14), (3, 7, 11, 15),
                        (0, 5, 10, 15), (1, 6, 11, 12), (2, 7, 8, 13), (3, 4, 9, 14)):
            quarter(*indices)
    return struct.pack("<16I", *((a + b) & 0xffffffff for a, b in zip(x, initial)))


def rc4(data: bytes, key: bytes) -> bytes:
    if not key:
        raise ValueError("RC4 key cannot be empty")
    s = list(range(256))
    j = 0
    for i in range(256):
        j = (j + s[i] + key[i % len(key)]) & 255
        s[i], s[j] = s[j], s[i]
    i = j = 0
    result = bytearray()
    for b in data:
        i = (i + 1) & 255
        j = (j + s[i]) & 255
        s[i], s[j] = s[j], s[i]
        result.append(b ^ s[(s[i] + s[j]) & 255])
    return bytes(result)


def telemetry26(ts: int, vid: str, qimei: str, *, clock_us: int | None = None) -> bytes:
    """Field at core+0x860, translated from 0x11caac..0x123f28.

    The emulator uses whole-second gettimeofday, so its fractional clock is zero.
    This is an environment assumption, not proof of a real Android clock value.
    """
    clock_us = int(ts) * 1_000_000 if clock_us is None else int(clock_us)
    fraction = clock_us % 1_000_000
    digest = hashlib.md5(f"{int(ts)},{vid},{qimei}".encode("utf-8")).digest()
    # Constant at vaddr 0x180b0, read by 0x11bd54.
    state = b"expand 32-byte k" + bytes(32) + struct.pack("<2I", fraction, 0) + bytes.fromhex("1323fe4a4c725913")
    transformed = xor(digest, chacha_block(state)[:16])
    selected = bytes((digest[0], digest[4], digest[8], digest[15], (fraction >> 24) & 255, 0, 0, 0,
                      transformed[1], transformed[5], transformed[9], transformed[14])) + b"HGFE"
    key = bytes((0x18, transformed[7], 0x47, 0x2b, digest[5], 0x2c, 0x4c, 0x4b))
    encrypted = rc4(bytes.fromhex("ced2cac7cbadced2d4dac4c4"), key)
    mixed = bytes(encrypted[i % len(encrypted)] ^ ((i + key[i % 8]) & 255) for i in range(16))
    original = xor(mixed, selected)

    def swap(b):
        return ((b << 4) | (b >> 4)) & 255

    def reverse(b):
        return int(f"{b:08b}"[::-1], 2)

    feedback = [reverse(swap(a) ^ b ^ 0x58) for a, b in zip(original, original[1:])]
    tail = bytes((feedback[0] ^ 255, *feedback[1:], reverse(swap(original[-1]) ^ feedback[0] ^ 0xa7)))
    return (bytes.fromhex("4c4b8501") + bytes((digest[5], transformed[7]))
            + struct.pack(">I", fraction) + tail)
