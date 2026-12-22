"""极简 protobuf（wire 格式）编解码。

原客户端的登录/保活接口使用 gRPC-Web 风格的 trpc 协议，消息体是 protobuf
（由 Square Wire 生成，字段编号见 docs/02、docs/03）。

本模块用 JSON 表达同样的结构，并可在需要时编解码为真实 protobuf 字节，
让复刻端既能给人看（JSON），也能给机器用（pb）：

    schema = {"code": (1, "int32"), "msg": (2, "string"), ...}
    encode(schema, {"code": 0, "msg": "ok"})        -> bytes
    decode(schema, b"...")                          -> dict

字段类型：int32 / int64 / bool / string / bytes / message(子 schema) / repeated_message
"""
from __future__ import annotations

import struct
from typing import Any

# ---------------------------------------------------------------------------
# 低层编码
# ---------------------------------------------------------------------------
WT_VARINT = 0
WT_64BIT = 1
WT_LEN = 2
WT_32BIT = 5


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
    result = 0
    shift = 0
    while True:
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, pos
        shift += 7


# ---------------------------------------------------------------------------
# 编码
# ---------------------------------------------------------------------------
def _encode_value(field_type: str, value: Any) -> tuple[int, bytes]:
    if field_type in ("int32", "int64", "uint32", "uint64", "bool"):
        return WT_VARINT, _varint(int(value))
    if field_type == "string":
        raw = str(value).encode()
        return WT_LEN, _varint(len(raw)) + raw
    if field_type == "bytes":
        raw = value if isinstance(value, bytes) else str(value).encode()
        return WT_LEN, _varint(len(raw)) + raw
    if isinstance(field_type, dict):
        raw = encode(field_type, value)
        return WT_LEN, _varint(len(raw)) + raw
    raise ValueError(f"unknown field type {field_type}")


def encode(schema: dict[str, tuple[int, Any]], data: dict[str, Any]) -> bytes:
    out = bytearray()
    for name, (tag, ftype) in schema.items():
        if name not in data or data[name] is None:
            continue
        value = data[name]
        if name.startswith("*") or (isinstance(ftype, dict) and isinstance(value, list)):
            # repeated
            for item in value or []:
                wt, payload = _encode_value(ftype, item)
                out += _varint(tag << 3 | wt) + payload
            continue
        if isinstance(ftype, dict) and isinstance(value, list):
            for item in value:
                wt, payload = _encode_value(ftype, item)
                out += _varint(tag << 3 | wt) + payload
            continue
        wt, payload = _encode_value(ftype, value)
        out += _varint(tag << 3 | wt) + payload
    return bytes(out)


# ---------------------------------------------------------------------------
# 解码
# ---------------------------------------------------------------------------
def decode(schema: dict[str, tuple[int, Any]], buf: bytes) -> dict[str, Any]:
    by_tag = {tag: (name, ftype) for name, (tag, ftype) in schema.items()}
    out: dict[str, Any] = {}
    pos = 0
    while pos < len(buf):
        key, pos = _read_varint(buf, pos)
        tag, wt = key >> 3, key & 7
        name_ftype = by_tag.get(tag)
        if name_ftype is None:
            # 未知字段：跳过
            if wt == WT_VARINT:
                _, pos = _read_varint(buf, pos)
            elif wt == WT_LEN:
                ln, pos = _read_varint(buf, pos)
                pos += ln
            elif wt == WT_64BIT:
                pos += 8
            elif wt == WT_32BIT:
                pos += 4
            else:
                break
            continue
        name, ftype = name_ftype
        if wt == WT_VARINT:
            raw, pos = _read_varint(buf, pos)
            val: Any = bool(raw) if ftype == "bool" else raw
        elif wt == WT_LEN:
            ln, pos = _read_varint(buf, pos)
            chunk = buf[pos:pos + ln]
            pos += ln
            if isinstance(ftype, dict):
                val = decode(ftype, chunk)
            elif ftype == "bytes":
                val = chunk
            else:
                val = chunk.decode("utf-8", "replace")
        elif wt == WT_64BIT:
            val = struct.unpack_from("<q", buf, pos)[0]
            pos += 8
        elif wt == WT_32BIT:
            val = struct.unpack_from("<i", buf, pos)[0]
            pos += 4
        else:
            break
        if isinstance(ftype, dict) and isinstance(val, dict) and name in out:
            # repeated message
            if not isinstance(out[name], list):
                out[name] = [out[name]]
            out[name].append(val)
        else:
            out[name] = val
    return out


# ---------------------------------------------------------------------------
# 复刻端使用的消息 schema（字段号与原客户端 protobuf 一致）
# ---------------------------------------------------------------------------
DEV_INFO = {
    "plat_type": (1, "int32"),
    "push_token": (2, "string"),
    "guid": (3, "string"),
    "devid": (4, "string"),
    "from_info": (5, "string"),
    "qimei36": (6, "string"),
}

SIGN_INFO = {
    "qimei36": (1, "string"),
    "h38": (2, "string"),
    "original_data": (3, "string"),
    "sign": (4, "string"),
}

LOGIN_TOKEN = {
    "token_key_type": (1, "int32"),
    "token_appid": (2, "string"),
    "token_uin": (3, "int64"),
    "tokenid": (4, "string"),
    "token_value": (5, "string"),
    "token_code": (6, "string"),
    "refresh_value": (7, "string"),
    "third_appid": (8, "string"),
}

INNER_TOKEN = {
    "vuser": (1, "int64"),
    "vsession_key": (2, "string"),
    "expire_time": (3, "int64"),
}

QQ_USER_TOKEN_INFO = {
    "qq_nick_name": (1, "string"),
    "qq_faceimage_url": (2, "string"),
    "qq_uin": (3, "string"),
    "qq_openid": (4, "string"),
    "access_token": (5, "string"),
    "refresh_token": (6, "string"),
    "access_token_expiretime": (7, "int64"),
}

WX_USER_TOKEN_INFO = {
    "wx_nick_name": (1, "string"),
    "wx_faceimage_url": (2, "string"),
    "wx_openid": (3, "string"),
    "access_token": (4, "string"),
    "refresh_token": (5, "string"),
    "access_token_expiretime": (6, "int64"),
}

USER_TOKEN_INFO = {
    "nick_name": (1, "string"),
    "faceimage_url": (2, "string"),
    "open_id": (3, "string"),
    "access_token": (4, "string"),
    "user_type": (5, "int32"),
}

TEL_BIND_INFO = {
    "is_bind": (1, "int32"),
    "bind_type": (2, "int32"),
    "bind_vuid": (3, "int64"),
    "nick_name": (4, "string"),
    "face_url": (5, "string"),
    "has_property": (6, "bool"),
    "is_allow_bind": (7, "bool"),
}

FVIP_INFO = {
    "role": (1, "int32"),
    "p_vuid": (2, "int64"),
}

LOGIN_REQUEST = {
    "login_token_list": (1, LOGIN_TOKEN),
    "from": (2, "int32"),
    "dev_info": (3, DEV_INFO),
    "app_type": (4, "int32"),
    "is_user_initiative": (5, "bool"),
    "use_video_server_token": (6, "bool"),
    "user_quick_login": (7, "bool"),
    "sign_info": (9, SIGN_INFO),
}

HW_USER_TOKEN_INFO = {
    "str_info": (1, "string"),
    "str_encryptinfo": (2, "string"),
}

# map<string, bytes> 的条目（LoginResponse.extend_data，官方 tag 7）
EXTEND_DATA_ENTRY = {
    "key": (1, "string"),
    "value": (2, "bytes"),
}

LOGIN_RESPONSE = {
    "inner_token": (1, INNER_TOKEN),
    "wxuser_token_info": (2, WX_USER_TOKEN_INFO),
    "qquser_token_info": (3, QQ_USER_TOKEN_INFO),
    "hwencrypt_info": (4, HW_USER_TOKEN_INFO),
    "bnew_user": (5, "bool"),
    "next_logintype": (6, "string"),
    "extend_data": (7, EXTEND_DATA_ENTRY),
    "vuserver_token": (8, INNER_TOKEN),
    "user_token_info": (9, USER_TOKEN_INFO),
    "tel_bind_info": (10, TEL_BIND_INFO),
    "fvip_info": (11, FVIP_INFO),
    "code": (100, "int32"),
    "msg": (101, "string"),
}

REFRESH_REQUEST = {
    "dev_info": (1, DEV_INFO),
    "login_token_list": (2, LOGIN_TOKEN),
    "refreshtype_mask": (3, "int32"),
    "use_video_server_token": (4, "bool"),
    "user_quick_login": (5, "bool"),
    "source": (6, "int32"),      # 0=NORMAL 1=QUICK_LOGIN 2=CHECK_TOKEN_STATE
    "sign_info": (7, SIGN_INFO),
    "refresh_type": (8, "int32"),
}

REFRESH_RESPONSE = {
    "wxuser_token_info": (1, WX_USER_TOKEN_INFO),
    "qquser_token_info": (2, QQ_USER_TOKEN_INFO),
    "inner_token": (3, INNER_TOKEN),
    "next_logintype": (4, "string"),
    "vuserver_token": (6, INNER_TOKEN),
    "is_openplatform_overdue": (7, "bool"),
    "user_token_info": (8, USER_TOKEN_INFO),
    "fvip_info": (11, FVIP_INFO),
    "code": (100, "int32"),
    "msg": (101, "string"),
}
