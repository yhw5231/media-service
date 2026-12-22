"""TRPC 二进制协议（unary）最小实现 —— 从 smali 逐字节还原。

帧结构（全部 smali 依据）
--------------------------------------------------------------------
pack/unpack 都在 Java 层：`com/tencent/qqlive/kmm/vbpbservice/impl/internal/l0.smali`
（类名常量 `NXNetwork_PBFramePackage`，日志 `package/unpackage pb frame`）

  a(S p1, I p2)[B   l0.smali:94-198   -> 生成 16 字节头
      writeShort(Short.parseShort("930", 16))   :147  magic 0x0930
      writeByte(0)                              :155
      writeByte(0)                              :160
      writeInt(p2)                              :165  totalLen = payloadLen + 16  (见 b(I) :310)
      writeShort(p1)                            :170  payloadLen
      writeShort(0)                             :175
      writeInt(0)                               :180
  b(I)I             l0.smali:306-314  totalLen = payloadLen + 0x10
  f([B,[B,I)[B      l0.smali:507-617  frame = header(16) ++ payload
  g(S,[B)[B         l0.smali:619-687  g = f(a(p1, b(len(p2))), p2)
  j([B)Lq1;         l0.smali:875+     unpack：magic==2352 → totalLen → readShort(payloadLen)
                                      → payload = bytes[16 : 16+payloadLen]

  头 16 字节（大端）：
    +0  u16 magic   = 0x0930 (2352)
    +2  u8  ver     = 0
    +3  u8  type    = 0
    +4  u32 totalLen
    +8  u16 payloadLen
    +10 u16 reserved = 0
    +12 u32 reserved = 0

payload 结构（wire 生成的 pb，类在 classes18.dex）
--------------------------------------------------------------------
  RequestProtocol  (com.tencent.trpc.proto.standard.common.vbpb.RequestProtocol)
    1 version int32 / 2 call_type int32 / 3 request_id uint32 / 4 timeout uint32
    5 caller bytes / 6 callee bytes / 7 func bytes / 8 message_type int32
    9 trans_info map<string,bytes> / 10 content_type int32 / 11 content_encoding int32
  ResponseProtocol
    1 version / 2 call_type / 3 request_id / 4 ret / 5 func_ret / 6 error_msg(bytes)
    7 message_type / 8 trans_info map / 9 content_type / 10 content_encoding

  payload = RequestProtocol ++ body ，[8:10] 里的 payloadLen = **RequestProtocol 的长度**
  （`r0.smali:2226-2271`：`iput v2, r0->g:I` 存的是 RequestProtocol.encode() 的长度，
   `n0.j(header, body)` 把两段拼起来）

  枚举（classes18 `.../standard/common/*.smali`）：
    TrpcProtoVersion{TRPC_PROTO_V1=0}
    TrpcCallType{UNARY=0, ONEWAY=1, CLIENT_STREAM=2, SERVER_STREAM=3, BIDI=4}
    TrpcMessageType{DEFAULT=0, DYEING=1, TRACE=2, MULTI_ENV=4}
    TrpcContentEncodeType{PROTO=0, JCE=1, JSON=2, FLATBUFFER=3, NOOP=4}
    TrpcRetCode{SUCCESS=0, SERVER_DECODE_ERR=1, SERVER_ENCODE_ERR=2,
                SERVER_NOSERVICE_ERR=3, SERVER_NOFUNC_ERR=4, ...}
"""
from __future__ import annotations

import random
import struct
from typing import Any

MAGIC = 0x0930            # l0.smali:147 const-string "930" + parseShort(,16)
HEADER_LEN = 16           # l0.smali:102 const/16 v1, 0x10
PROTO_V1 = 0
CALL_UNARY = 0
MSG_DEFAULT = 0
ENCODE_PROTO = 0
ENCODE_JSON = 2

#: TransInfo 常用 key（App 侧取证）
#: z0.smali:629 常量 "platform"（监控/trans 上报里出现）
#: smali7/.../loginservice/y3.smali:655-790 —— App 把登录元信息拼成
#:   "captcha_ticket=..;captcha_code=..;vdevice_qimei36=..;video_platform=..;app_ver=..;video_appid=.."
#: 说明 trans-info 里平台相关 key 是 video_platform / platform
TRANSINFO_KEYS = {
    "platform": "平台号（服务端报 unknown platform: 0 就是指它缺省）",
    "video_platform": "smali7/.../loginservice/y3.smali:725",
    "video_appid": "smali7/.../loginservice/y3.smali:763",
    "app_ver": "smali7/.../loginservice/y3.smali:744",
    "vdevice_qimei36": "smali7/.../loginservice/y3.smali:706",
    "captcha_ticket": "smali7/.../loginservice/y3.smali:668",
    "captcha_code": "smali7/.../loginservice/y3.smali:687",
    "trpc-canary": "smali5new/.../internal/r0.smali:3702 'transInfo trpc-canary: '",
    "qqlive_rsp_head": "响应侧 key：smali5new/.../internal/r0.smali:121",
    "user_area_code": "响应侧 key：smali5new/.../internal/VBPBTask.smali:10538",
}

RESP_RET = {
    0: "TRPC_INVOKE_SUCCESS", 1: "TRPC_SERVER_DECODE_ERR", 2: "TRPC_SERVER_ENCODE_ERR",
    3: "TRPC_SERVER_NOSERVICE_ERR", 4: "TRPC_SERVER_NOFUNC_ERR",
}


# ---------------------------------------------------------------------------
# protobuf 小工具（只够本协议用）
# ---------------------------------------------------------------------------
def _varint(n: int) -> bytes:
    if n < 0:
        n += 1 << 64
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    r = 0
    shift = 0
    while True:
        b = buf[pos]
        pos += 1
        r |= (b & 0x7F) << shift
        if not b & 0x80:
            return r, pos
        shift += 7


def _f_varint(tag: int, v: int) -> bytes:
    return _varint(tag << 3) + _varint(v)


def _f_bytes(tag: int, v: bytes) -> bytes:
    return _varint(tag << 3 | 2) + _varint(len(v)) + v


# ---------------------------------------------------------------------------
# 打包
# ---------------------------------------------------------------------------
def pack_request(callee: str, func: str, body: bytes = b"", *,
                 caller: str = "trpc.qqlive.video_app",
                 timeout_ms: int = 3000,
                 request_id: int | None = None,
                 trans_info: dict[str, str] | None = None,
                 call_type: int = CALL_UNARY,
                 version: int = PROTO_V1,
                 content_type: int = ENCODE_PROTO) -> bytes:
    """拼 RequestProtocol + body，再套 16 字节头。"""
    proto = bytearray()
    proto += _f_varint(1, version)
    proto += _f_varint(2, call_type)
    proto += _f_varint(3, request_id if request_id is not None
                       else random.randint(1, 0x7FFFFFFF))
    proto += _f_varint(4, timeout_ms)
    proto += _f_bytes(5, caller.encode())
    proto += _f_bytes(6, callee.encode())
    proto += _f_bytes(7, func.encode())
    proto += _f_varint(8, MSG_DEFAULT)
    for k, v in (trans_info or {}).items():
        # trans_info 是 map<string,bytes>：值可以是原始字节（如 qqlive_head = RequestHead pb）
        raw = bytes(v) if isinstance(v, (bytes, bytearray)) else str(v).encode()
        entry = _f_bytes(1, k.encode()) + _f_bytes(2, raw)
        proto += _f_bytes(9, entry)
    proto += _f_varint(10, content_type)
    header_len = len(proto)
    payload = bytes(proto) + body
    total = len(payload) + HEADER_LEN
    header = struct.pack(">HBBiHHi", MAGIC, 0, 0, total, header_len, 0, 0)
    assert len(header) == HEADER_LEN, len(header)
    return header + payload


def pack_response(ret: int, func_ret: int = 0, error_msg: str = "",
                  request_id: int = 1, trans_info: dict[str, str] | None = None,
                  body: bytes = b"") -> bytes:
    """拼 ResponseProtocol 帧（自测用）。"""
    proto = bytearray()
    proto += _f_varint(1, PROTO_V1) + _f_varint(2, CALL_UNARY) + _f_varint(3, request_id)
    proto += _f_varint(4, ret) + _f_varint(5, func_ret)
    if error_msg:
        proto += _f_bytes(6, error_msg.encode())
    proto += _f_varint(7, MSG_DEFAULT)
    for k, v in (trans_info or {}).items():
        proto += _f_bytes(8, _f_bytes(1, k.encode()) + _f_bytes(2, str(v).encode()))
    proto += _f_varint(9, ENCODE_PROTO)
    payload = bytes(proto) + body
    total = len(payload) + HEADER_LEN
    return struct.pack(">HBBiHHi", MAGIC, 0, 0, total, len(proto), 0, 0) + payload


# ---------------------------------------------------------------------------
# 解包
# ---------------------------------------------------------------------------
def _parse_proto(buf: bytes, trans_tag: int) -> dict[str, Any]:
    out: dict[str, Any] = {"trans_info": {}}
    pos = 0
    n = len(buf)
    while pos < n:
        key, pos = _read_varint(buf, pos)
        tag, wt = key >> 3, key & 7
        if wt == 0:
            val, pos = _read_varint(buf, pos)
            out[tag] = val
        elif wt == 2:
            ln, pos = _read_varint(buf, pos)
            chunk = buf[pos:pos + ln]
            pos += ln
            if tag == trans_tag:
                k = v = b""
                p = 0
                while p < len(chunk):
                    kk, p = _read_varint(chunk, p)
                    t2, w2 = kk >> 3, kk & 7
                    l2, p = _read_varint(chunk, p)
                    c2 = chunk[p:p + l2]
                    p += l2
                    if t2 == 1:
                        k = c2
                    elif t2 == 2:
                        v = c2
                out["trans_info"][k.decode("utf-8", "replace")] = v
            else:
                out.setdefault(tag, b"")
                out[tag] = chunk
        elif wt == 5:
            out[tag] = struct.unpack_from("<i", buf, pos)[0]
            pos += 4
        elif wt == 1:
            out[tag] = struct.unpack_from("<q", buf, pos)[0]
            pos += 8
        else:
            raise ValueError(f"bad wire type {wt} at {pos}")
    return out


def unpack(frame: bytes) -> dict[str, Any]:
    """拆 TRPC 帧：返回 header / ResponseProtocol 字段 / trans_info / body。"""
    if len(frame) < HEADER_LEN:
        raise ValueError(f"frame too short: {len(frame)}")
    magic, ver, typ, total, payload_len, r1, r2 = struct.unpack_from(">HBBiHHi", frame, 0)
    if magic != MAGIC:
        raise ValueError(f"bad magic {magic:#x} != {MAGIC:#x}")
    payload = frame[HEADER_LEN:HEADER_LEN + payload_len]
    # 响应侧 = ResponseProtocol（trans_info 在 tag 8），请求侧 = RequestProtocol（tag 9）。
    # 以"有没有 ret(4)/caller(5)/callee(6)"区分，解析失败时保留已解出的部分。
    try:
        fields = _parse_proto(payload, trans_tag=8)
    except Exception:  # noqa: BLE001 - 响应体后可能跟业务 body，截断即可
        fields = {"trans_info": {}}
    if not fields.get("trans_info") and 9 not in fields:
        try:
            alt = _parse_proto(payload, trans_tag=9)
            if alt.get("trans_info"):
                fields = alt
        except Exception:  # noqa: BLE001
            pass
    return {
        "header": {"magic": hex(magic), "version": ver, "type": typ, "total_len": total,
                   "payload_len": payload_len, "r1": r1, "r2": r2},
        "ret": fields.get(4), "func_ret": fields.get(5),
        "ret_name": RESP_RET.get(fields.get(4), "?"),
        "error_msg": (fields.get(6) or b"").decode("utf-8", "replace")
        if isinstance(fields.get(6), (bytes, bytearray)) else None,
        "trans_info": {k: v.hex() if isinstance(v, (bytes, bytearray)) else v
                       for k, v in (fields.get("trans_info") or {}).items()},
        "trans_info_raw": {k: (v.decode("utf-8", "replace") if isinstance(v, (bytes, bytearray))
                               else v)
                           for k, v in (fields.get("trans_info") or {}).items()},
        "fields": {k: (v.hex() if isinstance(v, (bytes, bytearray)) else v)
                   for k, v in fields.items() if k != "trans_info"},
        "body_hex": payload.hex()[:400],
    }