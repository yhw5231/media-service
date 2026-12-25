"""真实 QIMEI 注册（向腾讯 ola/v2 注册，解出服务端签发的 qimei36）。

全部依赖都在仓库内，**重新部署即可用**：
    replica/server/native/libqimei.so          （随镜像发布）
    replica/server/native/_qimei_registry.json （native 回调注册表）

实现要点（每一条都是实测结论，见 docs/30）：
  1. 信封由 native `uin/U.r(Z=1, sdkInt, cmd=1, body, maxBody=0x12, String[15], "")`
     **现场生成**。`Z` 必须为 1；`Z=0` 只会得到失败信封
     `{"error":0,"msg":"","nct":0,"type":"net"}`。
  2. 传输：`POST https://snowflake.qq.com/ola/v2`，`Content-Type: application/json`，
     body 原样发送（Java 层零加密、零签名头）。
  3. 响应：`{"code":0,"data":"<base64 80B>"}`。
  4. 解密：native `U.a(mode=2, key, iv=key, data)` @0xd0a20；key = 全零 16 字节。
  5. 明文：protobuf，field 1 / field 2 各是一个 36 位十六进制串（= qimei36）。

为什么用子进程：`ckey_qimei` 导入时会覆盖 `ckey_native` 的**全局** JNI handler，
在服务器进程里跑 Unicorn 有污染风险；放到子进程里彻底隔离。
"""
from __future__ import annotations

import base64
import json
import os
import sys

APP_KEY = os.environ.get("QIMEI_APP_KEY", "00000VAFHI3U915P")
SDK_INT = int(os.environ.get("QIMEI_SDK_INT", "33"))
CMD_REGISTER = 1
MAX_BODY = 0x12
ZERO_KEY = b"\x00" * 16
OLA_URL = "https://snowflake.qq.com/ola/v2"

_HERE = os.path.dirname(os.path.abspath(__file__))

REG_TIMEOUT = float(os.environ.get("TVK_QIMEI_TIMEOUT", "90"))


#: 最近一次各环节实际用的后端（"python" / "native"），供 /admin/api/overview 回显
_LAST_BACKEND: dict[str, str] = {"envelope": "", "decrypt": ""}


# ---------------------------------------------------------------------------
# 一、信封生成（必须在独立进程里跑 Unicorn）
# ---------------------------------------------------------------------------


def _pure_envelope(dev: dict | None = None) -> str:
    """用**纯 Python** 生成注册信封（`qimei_pure`，不碰 .so / unicorn）。

    `frozen_parts()` 提供已还原的 `ky/pms/V/K16/tm`；服务端实测 `{"code":0}`。
    """
    from . import qimei_pure

    dev = dict(dev or {})
    dev.setdefault("app_key", APP_KEY)
    dev.setdefault("sdk_int", SDK_INT)
    dev.setdefault("cmd", CMD_REGISTER)
    dev.setdefault("model", os.environ.get("QIMEI_MODEL", "Pixel"))
    dev.setdefault("platform", "1")
    dev.setdefault("ver", "8.1.3.171")
    body, _url = qimei_pure.build_register_body(
        dev, plain='{"1":"","2":"33"}', parts=qimei_pure.frozen_parts())
    return body.decode("utf-8") if isinstance(body, bytes) else str(body)


def build_envelope(dev: dict | None = None) -> str:
    """Generate the registration envelope using pure Python only."""
    try:
        body = _pure_envelope(dev)
        if body.startswith("{") and '"cpt"' in body:
            _LAST_BACKEND["envelope"] = "python"
            return body
    except Exception as exc:  # noqa: BLE001
        _LAST_BACKEND["envelope"] = f"python-failed: {exc!r}"[:120]
        raise
    raise RuntimeError("纯 Python 信封格式无效")


def backends() -> dict[str, str]:
    """最近一次注册/解密各环节用的后端；`envelope` 与 `decrypt` 均为纯 Python。"""
    out = dict(_LAST_BACKEND)
    try:
        from . import qimei_pure

        out.setdefault("pure_module", "qimei_pure")
        out["ky_pms_sn_pure"] = "yes" if getattr(qimei_pure, "RSA_MODULUS_OK", False) else "no"
    except Exception:  # noqa: BLE001
        pass
    return out


# ---------------------------------------------------------------------------
# 二、解密（也在子进程里做，避免污染）
# ---------------------------------------------------------------------------


def decrypt_response(data: bytes) -> bytes | None:
    """Decrypt an OLA response using pure Python only."""
    try:
        from . import qimei_pure
        plain = qimei_pure.decrypt_response_raw(data)
        if plain:
            _LAST_BACKEND["decrypt"] = "python"
            return plain
    except Exception as exc:  # noqa: BLE001
        _LAST_BACKEND["decrypt"] = f"python-failed: {exc!r}"[:120]
    return None


# ---------------------------------------------------------------------------
# 三、protobuf 解析
# ---------------------------------------------------------------------------
def _pb_fields(buf: bytes) -> dict[int, bytes | int]:
    out: dict[int, bytes | int] = {}
    i = 0

    def rv(b, j):
        shift = val = 0
        while True:
            x = b[j]
            j += 1
            val |= (x & 0x7F) << shift
            if not x & 0x80:
                return val, j
            shift += 7

    while i < len(buf):
        try:
            key, i = rv(buf, i)
        except Exception:
            break
    q36 = hex36[0] if hex36 else ""
    return {"qimei36": q36, "qimei16": (q36[:16] or "").rjust(16, "0") if q36 else "",
            "fields": {str(k): (v.decode("utf-8", "replace")
                                if isinstance(v, bytes) else v)
                       for k, v in f.items()}}


# ---------------------------------------------------------------------------
# 四、对外入口
# ---------------------------------------------------------------------------
def parse_qimei(plain: bytes) -> dict:
    """Parse protobuf QIMEI response using pure Python only."""
    try:
        from . import qimei_pure
        parsed = qimei_pure.parse_qimei(plain)
        if isinstance(parsed, dict):
            return parsed
    except Exception:  # noqa: BLE001
        pass
    fields = _pb_fields(plain)
    hex36 = []
    for value in fields.values():
        if isinstance(value, bytes):
            try:
                text = value.decode("ascii")
            except UnicodeDecodeError:
                continue
            if len(text) == 36 and all(c in "0123456789abcdefABCDEF" for c in text):
                hex36.append(text.lower())
    q36 = hex36[0] if hex36 else ""
    return {"qimei36": q36,
            "qimei16": (q36[:16] or "").rjust(16, "0") if q36 else "",
            "fields": {str(k): (v.decode("utf-8", "replace") if isinstance(v, bytes) else v) for k, v in fields.items()}}


def register(timeout: float = 20.0) -> dict:
    """注册一个新 QIMEI，返回 {ok, qimei36, qimei16, ...}。"""
    if __package__:
        from . import upstream
    else:  # Preserve the standalone CLI entry point.
        sys.path.insert(0, os.path.dirname(_HERE))
        from server import upstream

    try:
        body = build_envelope()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "why": f"信封生成失败: {str(exc)[:180]}"}

    try:
        with upstream.client(timeout=timeout) as c:
            r = c.post(OLA_URL, content=body.encode("utf-8"),
                       headers={"Content-Type": "application/json"})
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "why": f"网络异常: {str(exc)[:120]}"}

    if r.status_code != 200:
        return {"ok": False, "why": f"HTTP {r.status_code}"}
    try:
        j = r.json()
    except Exception:
        return {"ok": False, "why": f"响应非 JSON: {r.text[:100]}"}

    if int(j.get("code", -1)) != 0:
        return {"ok": False, "why": f"code={j.get('code')}"}

    data_b64 = str(j.get("data") or "")
    if not data_b64:
        return {"ok": False, "why": "code=0 但 data 为空"}

    raw = base64.b64decode(data_b64)
    plain = decrypt_response(raw)
    if not plain:
        return {"ok": False, "why": "解密失败", "data_len": len(raw)}

    q = parse_qimei(plain)
    if not q["qimei36"]:
        return {"ok": False, "why": "未找到 36 位 qimei", "plain_hex": plain.hex()}
    q["ok"] = True
    return q


# ---------------------------------------------------------------------------
# 子进程入口
# ---------------------------------------------------------------------------
def _main() -> int:
    args = sys.argv[1:]
    if args and args[0] == "--envelope":
        try:
            # 子进程入口：**必须**走 in-process 的 native 实现（否则会递归调用自己）
            print(_build_envelope_inprocess())
            return 0
        except Exception as exc:  # noqa: BLE001
            print("ERR", str(exc)[:300], file=sys.stderr)
            return 2
    if args and args[0] == "--decrypt":
        data = bytes.fromhex(args[1])
        pt = _decrypt_inprocess(data)
        if pt:
            print("PLAIN " + pt.hex())
            return 0
        print("ERR decrypt failed", file=sys.stderr)
        return 3
    # 默认：完整注册
    print(json.dumps(register(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(_main())
