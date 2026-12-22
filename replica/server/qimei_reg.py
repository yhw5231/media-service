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
import struct
import subprocess
import sys

APP_KEY = os.environ.get("QIMEI_APP_KEY", "00000VAFHI3U915P")
SDK_INT = int(os.environ.get("QIMEI_SDK_INT", "33"))
CMD_REGISTER = 1
MAX_BODY = 0x12
ZERO_KEY = b"\x00" * 16
OLA_URL = "https://snowflake.qq.com/ola/v2"

_HERE = os.path.dirname(os.path.abspath(__file__))

try:  # 作为包导入：server.qimei_reg
    from . import native_archive as _na
except ImportError:  # 作为顶层模块导入（python -m server.qimei_reg 之外的用法）
    import native_archive as _na  # type: ignore[no-redef]

#: `.so` 已移出仓库、归档在 temp/native/（纯 Python 是默认实现）
_SO_CANDIDATES = (
    os.path.join(_HERE, "native", "libqimei.so"),
    _na.archive("server", "native", "libqimei.so"),
    _na.legacy("_so", "lib", "arm64-v8a", "libqimei.so"),
)
SO_PATH = (os.environ.get("TV_QIMEI_SO")
           or _na.first_existing(_SO_CANDIDATES)
           or _SO_CANDIDATES[0])
REG_PATH = os.path.join(_HERE, "native", "_qimei_registry.json")

REG_TIMEOUT = float(os.environ.get("TVK_QIMEI_TIMEOUT", "90"))

#: 最近一次各环节实际用的后端（"python" / "native"），供 /admin/api/overview 回显
_LAST_BACKEND: dict[str, str] = {"envelope": "", "decrypt": ""}


# ---------------------------------------------------------------------------
# 一、信封生成（必须在独立进程里跑 Unicorn）
# ---------------------------------------------------------------------------
def _build_envelope_inprocess() -> str:
    """在当前进程里跑 native U.r(Z=1) 拿信封。**仅供子进程入口调用。**"""
    sys.path.insert(0, os.path.dirname(_HERE))
    os.environ.setdefault("TV_QIMEI_SO", SO_PATH)
    os.environ.setdefault("TV_QIMEI_PROPS", "1")   # 让 __system_property_get 生效
    os.environ.setdefault("TV_QIMEI_SDK", str(SDK_INT))

    from server import ckey_native as _cn
    from server import ckey_qimei as q

    captured: list[str] = []

    @_cn._handler("NewStringUTF")
    def _nsu(e, uc):
        s = e.read_cstr(q._x(e, 1))
        if s.startswith("{") and '"cpt"' in s:
            captured.append(s)
        q._ret(e, e.new_jstring(s, maxlen=max(1024, len(s.encode()) + 1)))

    e = q._engine()
    errno = e.tmp(16)
    _cn._HANDLERS["__errno"] = lambda e_, uc: q._ret(e_, errno)
    q._jni_onload(e)
    q._flush_threads(e)

    nat = q.registered_natives()["com/tencent/qimei/uin/U"]
    ctx = e.new_obj("android/content/Context", kind="app")
    registry = (open(REG_PATH, encoding="utf-8").read().strip()
                if os.path.exists(REG_PATH) else "[]")
    e.call(nat["n2"], [e.env, 0, ctx, e.new_jstring(APP_KEY),
                       e.new_jstring(registry), 1])
    q._flush_threads(e)

    # UserInfo：ax/b.b() 返回长度 15 的纯 value 数组（下标 = UserInfoType 序号）
    vals = {0: APP_KEY, 1: "1", 2: "8.1.3.171", 3: "8.1.3.171", 6: "13",
            9: "Pixel", 10: "1", 12: "0", 14: "0"}
    texts = [vals.get(i, "") for i in range(15)]
    n = len(texts)
    arr = e.alloc(8 + 8 * n)
    e.uc.mem_write(arr, struct.pack("<i", n) + b"\x00\x00\x00\x00")
    for i, t in enumerate(texts):
        e.wr64(arr + 8 + 8 * i, e.new_jstring(t))

    e.call(nat["r"], [e.env, 0, 1, SDK_INT, CMD_REGISTER,
                      e.new_jstring('{"1":"","2":"33"}'), MAX_BODY, arr,
                      e.new_jstring("")])
    q._flush_threads(e)

    if captured:
        return captured[-1]
    rv = e.reg(e._R.UC_ARM64_REG_X0)
    body = e.read_cstr(rv) if rv else ""
    if body.startswith("{") and '"cpt"' in body:
        return body
    raise RuntimeError("native 未产出信封（返回 %r）" % (body[:120],))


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
    """生成注册信封。

    默认走**纯 Python**（`qimei_pure` + `frozen_parts()`，实测服务端 `code:0`）；
    失败才回退 native（并记录 backend），`TVK_QIMEI_IMPL=native` 可强制 native。
    """
    impl = (os.environ.get("TVK_QIMEI_IMPL") or "python").strip().lower()
    if impl in ("python", "py", "pure", "auto", ""):
        try:
            body = _pure_envelope(dev)
            if body.startswith("{") and '"cpt"' in body:
                _LAST_BACKEND["envelope"] = "python"
                return body
        except Exception as exc:  # noqa: BLE001
            _LAST_BACKEND["envelope"] = f"python-failed: {exc!r}"[:120]
            if impl not in ("auto", "python", "py", "pure", ""):
                raise
    return _native_envelope()


def _native_envelope() -> str:
    """在子进程里生成信封（隔离 Unicorn 对全局 handler 的污染）。"""
    env = dict(os.environ)
    env["TV_QIMEI_SO"] = SO_PATH
    env["TV_QIMEI_PROPS"] = "1"
    env["TV_QIMEI_SDK"] = str(SDK_INT)
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run(
        [sys.executable, "-m", "server.qimei_reg", "--envelope"],
        cwd=os.path.dirname(_HERE), env=env,
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=REG_TIMEOUT)
    out = (proc.stdout or "").strip()
    for line in reversed(out.split("\n")):
        line = line.strip()
        if line.startswith("{") and '"cpt"' in line:
            _LAST_BACKEND["envelope"] = "native"
            return line
    raise RuntimeError(
        "生成信封失败: rc=%s stdout=%r stderr=%r"
        % (proc.returncode, out[-300:], (proc.stderr or "")[-300:]))


def backends() -> dict[str, str]:
    """最近一次注册/解密各环节用的后端；`envelope` 目前仍是 native（见 docs/40 §5）。"""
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
def _decrypt_inprocess(data: bytes) -> bytes | None:
    sys.path.insert(0, os.path.dirname(_HERE))
    os.environ.setdefault("TV_QIMEI_SO", SO_PATH)
    from server import ckey_qimei as q

    e = q._engine()
    addr = q.registered_natives()["com/tencent/qimei/uin/U"]["a"]
    cls = e.new_class("com/tencent/qimei/uin/U")
    k = e.new_byte_array(list(ZERO_KEY))
    d = e.new_byte_array(list(data))
    e.call(addr, [e.env, cls, 2, k, k, d])
    ptr = e.reg(e._R.UC_ARM64_REG_X0)
    if not ptr:
        return None
    n = struct.unpack("<i", e.read_bytes(ptr, 4))[0]
    if not (0 < n <= 1 << 20):
        return None
    return bytes(e.read_bytes(ptr + 4, n))


def decrypt_response(data: bytes) -> bytes | None:
    """解密 ola 响应 `data`。

    默认走**纯 Python**（`qimei_pure`，AES-128-CBC + 全零 key，与 native 逐字节一致）；
    `TVK_QIMEI_IMPL=native` 时才走 Unicorn；`auto` 为先纯 Python、失败再 native。
    """
    impl = (os.environ.get("TVK_QIMEI_IMPL") or "python").strip().lower()
    if impl in ("python", "py", "pure", "auto", ""):
        try:
            from . import qimei_pure

            plain = qimei_pure.decrypt_response_raw(data)
            if plain:
                _LAST_BACKEND["decrypt"] = "python"
                return plain
        except Exception as exc:  # noqa: BLE001
            _LAST_BACKEND["decrypt"] = f"python-failed: {exc!r}"[:120]
            if impl != "auto":
                return None
    return _decrypt_native(data)


def _decrypt_native(data: bytes) -> bytes | None:
    env = dict(os.environ)
    env["TV_QIMEI_SO"] = SO_PATH
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run(
        [sys.executable, "-m", "server.qimei_reg", "--decrypt", data.hex()],
        cwd=os.path.dirname(_HERE), env=env,
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=REG_TIMEOUT)
    out = (proc.stdout or "").strip()
    for line in reversed(out.split("\n")):
        line = line.strip()
        if line.startswith("PLAIN "):
            try:
                _LAST_BACKEND["decrypt"] = "native"
                return bytes.fromhex(line[6:])
            except ValueError:
                return None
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
        fno, wt = key >> 3, key & 7
        if wt == 0:
            out[fno], i = rv(buf, i)
        elif wt == 2:
            ln, i = rv(buf, i)
            out[fno] = buf[i:i + ln]
            i += ln
        else:
            break
    return out


def parse_qimei(plain: bytes) -> dict:
    f = _pb_fields(plain)
    hex36 = [v.decode("utf-8", "replace") for v in f.values()
             if isinstance(v, bytes)
             and len(v) == 36
             and all(c in b"0123456789abcdef" for c in v)]
    q36 = hex36[0] if hex36 else ""
    return {"qimei36": q36, "qimei16": (q36[:16] or "").rjust(16, "0") if q36 else "",
            "fields": {str(k): (v.decode("utf-8", "replace")
                                if isinstance(v, bytes) else v)
                       for k, v in f.items()}}


# ---------------------------------------------------------------------------
# 四、对外入口
# ---------------------------------------------------------------------------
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
