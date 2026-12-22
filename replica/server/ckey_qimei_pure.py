"""Standard-library cKey generation from verified wire fields and explicit context.

This replaces the former speculative 844-byte/TLV model. No native library,
Unicorn, cached ciphertext, or template cKey is used by this module.
Environment collection is separate: EmulatorContext describes the local JNI
stubs only; its fingerprint source values and startup suffix are observations.
The supplied APK versionName is required for service acceptance.
Unsupported branches fail explicitly.
"""
from __future__ import annotations

import secrets

try:
    from .ckey_payload import (PayloadError, decrypt_ckey, decrypt_vskey, encode64,
        decode64, encrypt_ckey, parse_payload, serialize_payload)
    from .ckey_context import EmulatorContext, telemetry26
except ImportError:  # Main repository also imports modules from replica/server directly.
    from ckey_payload import (PayloadError, decrypt_ckey, decrypt_vskey, encode64,
        decode64, encrypt_ckey, parse_payload, serialize_payload)
    from ckey_context import EmulatorContext, telemetry26

CKeyError = PayloadError


class NativeRandom:
    """BSD TYPE_3 source used by the local oracle's rand() stub.

    This is for reproducible comparisons. Production defaults use secrets.
    """
    def __init__(self, seed=1):
        if not 1 <= seed < 2**31:
            raise ValueError("Verified seed range is 1..2**31-1")
        self.r = [seed]
        for _ in range(30):
            self.r.append(16807 * self.r[-1] % 2147483647)
        self.f, self.b = 3, 0
        for _ in range(310):
            self.next()

    def next(self):
        self.r[self.f] = (self.r[self.f] + self.r[self.b]) & 0xffffffff
        value = self.r[self.f] >> 1
        self.f, self.b = (self.f + 1) % 31, (self.b + 1) % 31
        return value

    def header(self, plain_length):
        pad = (-(plain_length + 10)) & 7
        first = (self.next() & 0xf8) | pad
        return bytes((first, *(self.next() & 255 for _ in range(pad + 2))))


def _text(value):
    """Match the emulator's UTF-8 JNI-to-C string boundary."""
    if value is None:
        return ""
    return str(value).split(chr(0), 1)[0]


def drm_transform(value):
    data = _text(value).encode("utf-8")
    return bytes((b + 2*i + 0x31) & 255 for i, b in enumerate(data[1:]))


def build_payload_plaintext(inputs: dict, *, context: EmulatorContext | dict) -> bytes:
    """Build actual ordered fields; context must supply all environment fields.

    A dict can describe an externally collected environment, but it must be
    complete. Nonempty data/lrs, nonzero mode and arrays longer than four are
    deliberately rejected until those branches have been verified.
    """
    if inputs.get("data"):
        raise CKeyError("Nonempty data requires the unverified lrs branch")
    if int(inputs.get("int_arg", 0)) != 0:
        raise CKeyError("Nonzero int_arg normalization is not yet verified")
    if not isinstance(context, (EmulatorContext, dict)):
        raise CKeyError("An explicit EmulatorContext or complete environment map is required")
    fields = context.payload_fields() if isinstance(context, EmulatorContext) else dict(context)
    ts = int(inputs["ts"])
    platform = int(inputs.get("platform", 10303))
    if not 0 <= ts < 2**32:
        raise CKeyError("Verified timestamp range is unsigned 32-bit seconds")
    vid, qimei = _text(inputs.get("vid")), _text(inputs.get("qimei"))
    fields.update(platform=platform, int_arg=0, ts=ts,
        drm_blob=drm_transform(inputs.get("drm")),
        ckey_version=_text(inputs.get("app_ver") or inputs.get("ckey_version", "9.04.90.32548")),
        vid=vid, guid=_text(inputs.get("guid")),
        json_str=_text(inputs.get("json_str")),
        inner_q36=_text(inputs.get("inner_q36") or "0"), qimei=qimei,
        opaque_860=telemetry26(ts, vid, qimei), int_mask=0)
    ints = inputs.get("int_arr") or []
    if len(ints) > 4:
        raise CKeyError("Native JNI rejects arrays longer than four (-2)")
    for i, value in enumerate(ints):
        value = int(value) & 0xffffffff
        if value != 0xffffffff:
            fields["int_mask"] |= 1 << i
            fields[f"int_{i}"] = value
    return serialize_payload(fields)


def gen_ckey(inputs: dict, *, context=None, random_header=None, rng=None, strict=True) -> str:
    """Generate from independently supplied request, environment and random source.

    strict is retained for the prior API, but speculative shape mode has been
    removed. A successful return proves local construction, not server acceptance.
    """
    if strict is not True:
        raise CKeyError("Speculative shape/vskey modes were removed; use strict=True")
    if not isinstance(inputs, dict):
        raise CKeyError("inputs must be a dict")
    vskey = inputs.get("vskey") or inputs.get("cache_c")
    if not vskey:
        raise CKeyError("A local vskey is required")
    keys = decrypt_vskey(vskey)
    if keys["records"][0] != str(inputs.get("platform", "10303")).encode("ascii"):
        raise CKeyError("vskey platform does not match request platform")
    context = context if context is not None else inputs.get("context")
    plain = build_payload_plaintext(inputs, context=context)
    if random_header is not None and rng is not None:
        raise CKeyError("Provide random_header or rng, not both")
    if random_header is None:
        if rng is not None:
            random_header = rng.header(len(plain))
        else:
            pad = (-(len(plain) + 10)) & 7
            random_header = bytearray(secrets.token_bytes(pad + 3))
            random_header[0] = (random_header[0] & 0xf8) | pad
    return encrypt_ckey(plain, vskey, bytes(random_header))


def gen_ckey_raw(inputs: dict, **kwargs) -> dict:
    ckey = gen_ckey(inputs, **kwargs)
    cipher = b""  # Nonempty data is rejected by build_payload_plaintext.
    envelope = b"%04x%04x" % (len(cipher), len(ckey)) + cipher + ckey.encode("ascii")
    result = decrypt_ckey(ckey, inputs.get("vskey") or inputs["cache_c"])
    return dict(ckey=ckey, cKey=ckey, raw=envelope, envelope=envelope,
                cipher=cipher, payload=result["raw"], plaintext=result["plaintext"])


def available() -> bool:
    return True


def explain() -> dict:
    return dict(payload="u16 body length, ordered u32 and u16-length byte fields",
        crypto="16-round BE TEA, QQ chaining, hash131, 16-byte whitening",
        encoding="Native base64: underscore=62, hyphen=63; no padding",
        environment="Explicit context required; JNI fingerprints and suffix are observed inputs",
        unsupported=["nonempty data/lrs", "nonzero mode", "arrays longer than four"],
        server_accepted=dict(encrypt_ver="4.2", s="o", em=0, evidence="tv-demo/data/server_app_version_4_2.json"))
