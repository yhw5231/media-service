"""腾讯视频手机版 · App 域登录链路（QQ 扫码 / 微信扫码 / 账号 RPC）。

只读分析 + 匿名请求；不登录任何账号、不使用任何真实票据。
所有结论都带 smali 出处；跑不通的地方返回 `blocked_at` + `excluded[]` + `closest_response`。

证据来源（反汇编目录）
--------------------------------------------------------------------
smali7     classes7.dex   App 登录业务层（QQOpenLogin / WXQRCodeActivity / LoginPBRequest / LoginRequestHandler）
smali5new  classes5.dex   KMM 网络层 vbpbservice + `com.tencent.spp_rpc.bazel.*`（RPC 的 protobuf 定义）
smali18    classes18.dex  KMM 登录协议 `com.tencent.video.login.kmm.*`（LoginRequest/ThirdLoginRequest/…）
smali27    classes27.dex  QQ 互联 SDK（com.tencent.connect.*）+ ilink（死路，见 ilink_qr.py）
smali29    classes29.dex  微信 OpenSDK（com.tencent.mm.opensdk.*，含 diffdev 扫码登录）

核心实测结论（见 docs/14 §19、docs/21 §9 §10）
--------------------------------------------------------------------
1. `trpc.anywhere_door.account.Account/Login` 在 pbaccess 上**可以明文 protobuf 直达**，
   但 `Content-Type` 必须是 `application/pb`（或 x-protobuf / protobuf / trpc），
   `application/octet-stream` 会被 codec 拒：`service codec Unmarshal: body type invalid`。
2. ~~直达后业务层报 `trpc-func-ret: 1100006 / unknown platform: 0`~~ **已解**（docs/21 §9 §10）：
   platform 不是 HTTP header、也不是 body 字段，而在客户端 **RequestHead** pb 的
   `version_info.platform` 里；RequestHead 以 base64 塞进 HTTP 头 `trpc-trans-info`
   的 `qqlive_head` 键（透明网关会把它转发成 TRPC 的 `trans_info`）。
   补上后 `unknown platform` 消失，错误变成 `[1][100005] param code is wrong or lost`
   （假 code），或 `[1][100068] invalid code, decode fail`（真 access_token 不能当 code）。
3. `com.tencent.spp_rpc.bazel.RpcLogin/GetTicket` 不在 pbaccess 上（`ret:10401` 未知 cgi）；
   真实网关是 `page-acc.video.qq.com` / `live-acc.video.qq.com` / `acc.rec.qq.com`，
   它们讲 **TRPC 二进制协议（magic 0x0930）**，明文 pb 会被拒（实测原文见 excluded）。
"""
from __future__ import annotations

import asyncio
import base64
import json
import time
from typing import Any
from urllib.parse import urlencode

import httpx

from . import settings_service, upstream

try:
    from .proto import decode as pb_decode
    from .proto import encode as pb_encode
    from . import trpc_frame
except Exception:  # pragma: no cover - 允许单文件运行
    import os
    import sys

    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from proto import decode as pb_decode  # type: ignore
    from proto import encode as pb_encode  # type: ignore
    import trpc_frame  # type: ignore

NOT_IMPLEMENTED = "NOT_IMPLEMENTED"

# ===========================================================================
# 1. 常量（每条带 smali 出处）
# ===========================================================================

# --- 微信开放平台 appid -----------------------------------------------------
# smali8/com/tencent/qqlive/nowlive/LiveSDKInfoProviderImpl.smali:1901
#     const-string/jumbo v0, "wxca942bbff22e0e51"
# 该 appid 在 10 个 dex 的字符串池里都出现（classes 6/8/9/10/13/15/16/30/31/32），是全 App 唯一的微信 appid。
WX_APPID = "wxca942bbff22e0e51"

# --- QQ 互联 appid ---------------------------------------------------------
# 取值链（全在 smali7/smali8）：
#   QQOpenLogin.b()/h()  ->  IVBQQLoginConfig->getLoginAppID()
#     loginbusiness/o$d.smali:50        IVBLoginBusinessConfigService->getQQAppId():J
#     loginbusiness/VBLoginBusinessService.smali:2333  -> VBLogin.I() -> loginservice/v2.f(String):J
#     vblogin/VBLogin.smali:2218        I() -> vblogin/d$a.F() -> loginservice/d1.a().b().getLoginAppID()
# 已确证（docs/16：fe4/b.smali:59 `const-wide/32 0x61144ee`）：
QQ_CONNECT_APPID = "101795054"
#: 这是 `KMM_THIRD_OAUTH.app_id` 该填的值；填别的 → `1100004 not support appid`。
#: 早期未确认的猜测（= 1104466820）保留仅为标注，**不要用**。
QQ_APPID_CANDIDATE = "1104466820"

# --- RPC 路径（smali7/.../loginservice/LoginPBRequest.smali）---------------
#   :37   service = "com.tencent.spp_rpc.bazel.RpcLogin"
#   :69   path    = "/com.tencent.spp_rpc.bazel.RpcLogin/GetTicket"
#   :91   path    = "/trpc.anywhere_door.account.Account/Login"
#   :100  path    = "/trpc.anywhere_door.account.Account/Refresh"
#   :109  path    = "/trpc.anywhere_door.account.Account/Logout"
SVC_LOGIN = "com.tencent.spp_rpc.bazel.RpcLogin"
PATH_GET_TICKET = "/com.tencent.spp_rpc.bazel.RpcLogin/GetTicket"
PATH_ACCOUNT_LOGIN = "/trpc.anywhere_door.account.Account/Login"
PATH_ACCOUNT_REFRESH = "/trpc.anywhere_door.account.Account/Refresh"
PATH_ACCOUNT_LOGOUT = "/trpc.anywhere_door.account.Account/Logout"
# GetJsSignature 同属 RpcLogin 服务：smali5new/com/tencent/spp_rpc/bazel/GetJsSignature{Req,Response}.smali
PATH_GET_JS_SIGNATURE = "/com/tencent.spp_rpc.bazel.RpcLogin/GetJsSignature"

# --- host 列表（smali5new/.../vbpbservice/impl/internal/VBDnsManager.smali:54-89）---
#   "a.video.qq.com", "acc.qq.com", "i.video.qq.com", "iacc.qq.com",
#   "acc.rec.qq.com", "page-acc.video.qq.com", "live-acc.video.qq.com", "film.video.qq.com"
# 默认 host：VBPBTask.smali:1373 = "a.video.qq.com"
DNS_HOSTS = ["a.video.qq.com", "acc.qq.com", "i.video.qq.com", "iacc.qq.com",
             "acc.rec.qq.com", "page-acc.video.qq.com", "live-acc.video.qq.com",
             "film.video.qq.com"]
DEFAULT_HOST = "a.video.qq.com"
# 实测可用的两个面：
HOST_TRANSPARENT = "pbaccess.video.qq.com"       # 明文 pb 直通（anywhere_door 在这里）
HOST_TRPC_FRAMED = ["page-acc.video.qq.com", "live-acc.video.qq.com", "acc.rec.qq.com"]  # TRPC 二进制

# --- 协议常量 --------------------------------------------------------------
# 实测：只有 application/octet-stream 会被 codec 拒（"body type invalid"），其余 protobuf 类型都通过。
CONTENT_TYPE_PB = "application/pb"
CONTENT_TYPE_BAD = "application/octet-stream"
# TRPC 二进制封包 magic（实测来自网关报错原文："expected ... magic 2352" = 0x0930）
TRPC_MAGIC = 0x0930
# 必需头（缺了返回 {"ret":20607}，实测复现）
REQUIRED_HEADERS = {"Origin": "https://v.qq.com", "Referer": "https://v.qq.com/"}

# --- 微信扫码（WeChat OpenSDK diffdev）--------------------------------------
# smali29/com/tencent/mm/opensdk/diffdev/a/b.smali:  'https://open.weixin.qq.com/connect/sdk/qrconnect?appid=%s&noncestr=%s&timestamp=%s&scope=%s&signature=%s'
# smali29/com/tencent/mm/opensdk/diffdev/a/c.smali:  'https://long.open.weixin.qq.com/connect/l/qrconnect?f=json&uuid=%s'（+ "&last="）
WX_QRCODE_URL = ("https://open.weixin.qq.com/connect/sdk/qrconnect"
                 "?appid=%s&noncestr=%s&timestamp=%s&scope=%s&signature=%s")
WX_QRCODE_POLL_URL = "https://long.open.weixin.qq.com/connect/l/qrconnect?f=json&uuid=%s"
# 实测：`snsapi_login` 被拒（errcode -2 invalid scope）；`snsapi_userinfo` 才进入签名校验
# （errcode -11 signature mismatch）。见 docs/14 §18。
WX_QRCODE_SCOPE = "snsapi_userinfo"
# 轮询响应字段：c.smali 里的 "wx_errcode" / "wx_code"
# 映射来自 c.smali:993-999 的 packed-switch（基址 0x192）：
#   0x192(402)->Timeout  0x193(403)->Cancel  0x194(404)->OK(继续轮询)
#   0x195(405)->OK+读 wx_code  0x198(408)->OK(继续轮询)  0x1f4(500)->NormalErr
WX_ERRCODE_MAP = {
    408: "pending",    # 未扫，SDK 视为 OK，继续轮询
    404: "scanned",    # 已扫待确认，继续轮询
    405: "confirmed",  # 已确认，wx_code 有值
    402: "expired",    # Timeout
    403: "canceled",   # 用户取消
    500: "error",      # NormalErr
}

# --- QQ 扫码（QQ 互联 open SDK，AuthAgent 的 style=qr 分支）------------------
# smali27/com/tencent/connect/auth/AuthAgent.smali
#   :1390  "https://openmobile.qq.com/oauth2.0/m_authorize?"
#   :1152  client_id = appid
#   :1205  pf      = "openmobile_android"
#   :1243  sign    = n.b(context, time)   （签名！）
#   :1248  time    = 秒级时间戳
#   :1253  display = "mobile"
#   :1267  response_type = "token"        ← 直接要 token，不要 code
#   :1274  redirect_uri  = "auth://tauth.qq.com/"
#   :1298  style   = "qr"                 ← 扫码样式（needForceQrLogin = true 时）
#   :2884  needForceQrLogin = intent.getBooleanExtra("KEY_FORCE_QR_LOGIN", false)
#   :2927  toWebLogin = C_LoginWeb 开关
QQ_AUTHORIZE_URL = "https://openmobile.qq.com/oauth2.0/m_authorize?"
QQ_REDIRECT_URI = "auth://tauth.qq.com/"
QQ_PF = "openmobile_android"

# ===========================================================================
# 2. protobuf schema
# ===========================================================================
# smali5new/com/tencent/spp_rpc/bazel/GetTicket{Request,Response}.smali（wire ProtoAdapter dump）
GET_TICKET_REQ = {"user_type": (1, "int32"), "appId": (2, "string")}
GET_TICKET_RESP = {"err_code": (1, "int32"), "err_msg": (2, "string"),
                   "ticket": (3, "string"), "ticket_expire_time": (4, "int32")}
# smali5new/com/tencent/spp_rpc/bazel/{LoginRequest,LoginResponse,CurLoginToken,TokenInfo,VideoToken,UserInfo,SignInfo}.smali
RPC_LOGIN_REQ = {
    "is_user_initiative": (1, "bool"),
    "login_token": (2, "bytes"),        # repeated CurLoginToken
    "use_video_server_token": (3, "bool"),
    "user_quick_login": (4, "bool"),
    "sign_info": (5, "bytes"),          # SignInfo{q36,h38,original_data,sign}
}
RPC_LOGIN_RESP = {
    "err_code": (1, "int32"), "err_msg": (2, "string"),
    "user_info": (3, "bytes"), "token_info": (4, "bytes"),
    "video_token": (5, "bytes"), "extend_data": (6, "bytes"),
    "vu_server_token": (7, "bytes"),
}
CUR_LOGIN_TOKEN = {"token_key_type": (1, "int32"), "token_appid": (2, "string"),
                   "token_uin": (3, "int64"), "tokenid": (4, "string"),
                   "token_value": (5, "string"), "token_code": (6, "string"),
                   "refresh_value": (7, "string")}
TOKEN_INFO = {"openid": (1, "string"), "access_token": (2, "string"),
              "refresh_token": (3, "string"), "access_token_expire_time": (4, "int32")}
VIDEO_TOKEN = {"video_userid": (1, "int64"), "video_sessionkey": (2, "string"),
               "expire_time": (3, "int32")}

# smali18/com/tencent/video/login/kmm/*（KMM 登录协议，wire-kmm 适配器 dump）
KMM_THIRD_OAUTH = {"third_type": (1, "int32"), "app_id": (2, "string"), "code": (3, "string")}
KMM_THIRD_LOGIN = {"third_login_type": (1, "int32"), "oauth_request": (2, KMM_THIRD_OAUTH)}
KMM_SIGN_INFO = {"qimei36": (1, "string"), "h38": (2, "string"),
                 "original_data": (3, "string"), "sign": (4, "string")}
#: PhoneLoginType：1=ONE_CLICK，2=CODE（枚举值来自 docs/17 §12.4）。
#: PhoneCodeLoginInfo / PhoneLoginRequest 的字段号来自
#: `docs/_anywhere_door_fields.txt`（APK 9.04.90.32548 的 wire 适配器 dump）。
KMM_PHONE_CODE_LOGIN_INFO = {
    "phone_number": (1, "string"),
    "verification_code": (2, "string"),
    "area_code": (3, "string"),
}
KMM_PHONE_LOGIN_REQUEST = {
    "phone_login_type": (1, "int32"),
    "code_login_info": (2, KMM_PHONE_CODE_LOGIN_INFO),
}
KMM_LOGIN_REQ = {"login_type": (1, "int32"), "third_login_request": (2, KMM_THIRD_LOGIN),
                 "phone_login_request": (3, KMM_PHONE_LOGIN_REQUEST),
                 "sign_info": (5, KMM_SIGN_INFO)}
KMM_LOGIN_RESP = {"vuid": (1, "int64"), "vusession": (2, "string"),
                  "vusession_expire_timestamp": (3, "int64"), "vurefresh": (4, "string"),
                  "third_info": (5, {"third_type": (1, "int32"), "app_id": (2, "string"),
                                     "open_id": (3, "string"), "access_token": (4, "string"),
                                     "refresh_token": (5, "string")}),
                  "user_info": (6, {"user_nick": (1, "string"), "user_head": (2, "string")}),
                  "fvip_info": (7, {"role": (1, "int32"), "parent_vuid": (2, "int64"),
                                    "granted_vuid": (3, "int64")}),
                  # 9 = 新 vsession 的 TTL（秒，实测 7200）
                  "refresh_ttl": (9, "int64"),
}

#: KMM `RefreshRequest`（`protocol.vb.pb.kmm.RefreshRequest`）——App 的真实续期报文：
#:   1 = req(bytes)  ← `RefreshTokenRequest` 的序列化字节
#:   2 = version(int32)
#: 注意：`req` 里**不能**再塞 `RefreshRequest.sign_info` —— 服务端会把它当成 wire 类型
#: 不匹配，直接回 `ret=1 Unmarshal: cannot parse invalid wire-format data`（实测）。
KMM_REFRESH_ENVELOPE = {"req": (1, "bytes"), "version": (2, "int32")}

# RequestHead / VersionInfo（kmm 版 schema，字段号取自 wire 适配器的 encode）
#   _off13/.../protocol/vb/pb/kmm/RequestHead$Companion$ADAPTER$1.smali  encode()
#     1 request_id / 2 callee / 3 func / 4 safe_info / 5 login_token / 6 device_info /
#     7 version_info / 8 network_info / 9 location_info / 10 flag_info / 11 bucket_info /
#     12 portrait_info / 13 unique_id / 14 user_status_info / 15 extra_request_head /
#     16 cookie / 17 ott_info / 18 env_info / 19 client_report_info /
#     20 refresh_token_request / 21 control_info / 22 refresh_token_request_v2 / 23 refresh_request
#   _off13/.../VersionInfo$Companion$ADAPTER$1.smali:435-574
#     1 version_name / 2 version_code / 3 platform(int32) / 4 platform_version /
#     6 channel_id / 7 app_id
KMM_VERSION_INFO = {"version_name": (1, "string"), "version_code": (2, "string"),
                    "platform": (3, "int32"), "platform_version": (4, "string"),
                    "channel_id": (6, "string"), "app_id": (7, "string")}

#: KMM `DeviceInfo`（Wire schema：字段号来自
#: `classes13/com/tencent/qqlive/protocol/vb/pb/kmm/DeviceInfo$Companion$ADAPTER$1.smali`）。
#: 客户端**每个**请求的 RequestHead 都带它；不带给上游，服务端就认不出"这是一台设备"，
#: 后果之一就是账号的「登录设备管理」里永远不会出现新设备。
KMM_DEVICE_INFO = {
    "screen_width": (1, "int32"),
    "screen_height": (2, "int32"),
    "density_dpi": (3, "int32"),
    "imei": (4, "string"),
    "imsi": (5, "string"),
    "idfa": (6, "string"),
    "omg_id": (7, "string"),
    "device_id": (8, "string"),      # devid
    "device_model": (9, "string"),   # 手机型号
    "device_type": (10, "int32"),    # 1 = 手机
    "guid": (11, "string"),          # 设备 guid（32 hex）
    "manufacturer": (14, "string"),
    "qimei": (15, "string"),         # QIMEI36
    "caid": (17, "string"),
    "oaid": (18, "string"),
}

#: RequestHead.login_token（repeated LoginToken，字段 5）
KMM_LOGIN_TOKEN = {
    "token_key_type": (1, "int32"),
    "token_appid": (2, "string"),
    "token_uin": (3, "int64"),
    "token_value": (5, "string"),
    "token_code": (6, "string"),
    "refresh_value": (7, "string"),
}

KMM_REQUEST_HEAD = {"request_id": (1, "int32"), "callee": (2, "string"),
                    "func": (3, "string"),
                    # 5 = login_token（repeated LoginToken），6 = device_info，7 = version_info
                    "login_token": (5, KMM_LOGIN_TOKEN),
                    "device_info": (6, KMM_DEVICE_INFO),
                    "version_info": (7, KMM_VERSION_INFO)}

#: trans_info 的键名（smali5new = classes5.dex 的 KMM 传输层）：
#:   r0.smali:112  const-string "qqlive_head"     ← 请求 RequestHead
#:   r0.smali:121  const-string "qqlive_rsp_head" ← 响应 ResponseHead
#:   n0.smali:1105-1137  `RequestHead.encode()` → PlatformBuffer → ByteString
#:   r0.smali:3400-3550  mutableMapOf("qqlive_head" to bytes)
#:   r0.smali:3730-3798  → RequestProtocol(9 = trans_info)
TRANSINFO_HEAD_KEY = "qqlive_head"
TRANSINFO_RSP_HEAD_KEY = "qqlive_rsp_head"

#: RequestHead.VersionInfo.platform —— 实测白名单 {1,2,3,4,5,6,8,9,16,18}，
#: 其余任何值回 `1100006 unknown platform: N`（tools/acc_login_probe.py --sweep）。
#: App 的真实取值来自 IVBPBConfig.getPlatformId()（smali5new/.../internal/m0.smali:4634
#: → r1.getPlatformId() → Lhs2/l 接口），该配置实现不在已反 dex 里，故取可用值 4。
PLATFORM_DEFAULT = 4
#: RequestHead.VersionInfo.app_id —— 填 101795054 被 `1100003 unsupport callerID` 拒；
#: 留空 = 用平台默认 caller 配置（实测能进 QQ OAuth 分支）。
CALLER_ID_DEFAULT = ""
#: 历史样本的固定观测值（仅供旧工具引用）；线上请求使用系统设置中的应用版本。
APP_VERSION_NAME = "9.04.90.32548"   # APK 文件名
APP_VERSION_CODE = "20563"

# 枚举（值全部来自 smali <clinit>）
THIRD_TYPE = {0: "UNDEFINED", 1: "QQ", 2: "WX"}
THIRD_LOGIN_TYPE = {0: "UNDEFINED", 1: "OAUTH"}
KMM_LOGIN_TYPE = {0: "UNDEFINED", 1: "THIRD", 2: "PHONE", 3: "FVIP"}
USER_TYPE = {0: "UNSPECIFIED", 1: "QQ", 2: "WECHAT"}
REFRESH_SOURCE = {0: "SOURCE_NORMAL", 1: "SOURCE_QUICK_LOGIN", 2: "SOURCE_CHECK_TOKEN_STATE"}
# TokenKeyType（smali5new/.../spp_rpc/bazel/TokenKeyType.smali，<clinit> 逐条解析）
TOKEN_KEY_TYPE = {
    0: "UNSPECIFIED", 1: "QQ_STRONG", 7: "QQ_WEAK", 8: "QQ_VASKEY", 9: "VUID",
    10: "QQ_HULIAN", 11: "QQ_CODE", 12: "QQTINY", 13: "QQ_APPLET",
    21: "QQ_FAKE_STRONG", 27: "QQ_FAKE_WEAK", 34: "PHONE_CODE", 35: "PHONE_NUMBER",
    50: "321KEY", 100: "WX_TOKEN", 101: "WX_CODE", 102: "TV_TOKEN", 103: "OPEN_TOKEN",
    104: "TEL_PHONE", 105: "WX_OTHER_TOKEN", 106: "OM_TOKEN", 107: "BROWSER_TOKEN",
    108: "HUAWEI_TOKEN", 109: "RTX_TOKEN", 110: "VIDEO_PHONE", 111: "VIDEO_SAFE",
    112: "UIN_OPENID", 113: "UIN_WT_OPENID", 114: "WX_CODE_CAR",
    115: "VIDEO_SERVER_TOKEN", 116: "SIG_TOKEN", 117: "PHONE_REFRESH_TOKEN",
    120: "SELF_CHECKING_TOKEN",
}
#: 注意：任务里写的 token_key_type=24 是错的 —— 实测枚举里 **WX_CODE = 101**（QQ_CODE = 11）。
WX_CODE_KEY_TYPE = 101
QQ_CODE_KEY_TYPE = 11


# ===========================================================================
# 3. 账号 RPC：GetTicket / Account/Login
# ===========================================================================
async def get_ticket(app_id: str = WX_APPID, user_type: int = 2) -> dict[str, Any]:
    """`RpcLogin/GetTicket`：用微信/QQ 的 appid 换 ticket。

    实测：pbaccess 上不存在该 cgi；真实网关要 TRPC 二进制封包 → 返回 NOT_IMPLEMENTED，
    但把每个网关的真实回应都带回来。
    """
    body = pb_encode(GET_TICKET_REQ, {"user_type": user_type, "appId": app_id})
    headers = dict(REQUIRED_HEADERS, **{"Content-Type": CONTENT_TYPE_PB, "Accept": "*/*"})
    tried = []
    async with upstream.async_client(timeout=15, verify=False) as c:
        host = HOST_TRANSPARENT
        try:
            r = await c.post(f"https://{host}{PATH_GET_TICKET}", headers=headers, content=body)
            tried.append({"host": host, "http": r.status_code,
                          "trpc": {k: v for k, v in r.headers.items() if k.lower().startswith("trpc")},
                          "body": r.text[:300], "body_hex": r.content[:64].hex()})
        except Exception as e:  # noqa: BLE001
            tried.append({"host": host, "error": type(e).__name__})
        for host in HOST_TRPC_FRAMED:
            try:
                r = await c.post(f"https://{host}{PATH_GET_TICKET}", headers=headers, content=body)
                tried.append({"host": host, "http": r.status_code,
                              "resp_hex": r.content[:160].hex(),
                              "note": "TRPC 二进制响应（magic 0x0930）"})
            except Exception as e:  # noqa: BLE001
                tried.append({"host": host, "error": type(e).__name__})
    closest = next((t for t in tried if t.get("resp_hex", "").startswith("0930")), None)
    return {
        "ok": False,
        "status": NOT_IMPLEMENTED,
        "ticket": None,
        "blocked_at": "transport:TRPC 二进制封包（magic 0x0930 + trans-info）",
        "request": {"url": f"https://{HOST_TRANSPARENT}{PATH_GET_TICKET}",
                    "headers": headers, "body_hex": body.hex(),
                    "schema": GET_TICKET_REQ},
        "tried": tried,
        "excluded": [
            f"pbaccess + 明文 pb → trpc-ret:10401（未知 cgi），"
            f"trpc-trans-info 显示服务名为 trpc.access.video_access_http.http_transparent",
            "page-acc / live-acc / acc.rec + 明文 pb → 网关按 TRPC 二进制解析，"
            "报 'read framer head magic 2050 != 2352'（2050=0x0802 就是 pb 首字节）",
            "Content-Type 换成 octet-stream / x-protobuf / protobuf / trpc / grpc / text-plain 无差别",
        ],
        "closest_response": closest,
        "hint": "网关回包结构已知：09 30 <len> <...> 20 01 42 23 0a 0f 'qqlive_rsp_head' 12 10 ... "
                "42 12 0a 0e 'user_area_code' 12 00 42 19 0a 07 'user_ip' 12 0e <ip>",
    }


#: KMM `DeviceInfo`（Wire schema：字段号来自
#: `classes13/com/tencent/qqlive/protocol/vb/pb/kmm/DeviceInfo$Companion$ADAPTER$1.smali`）。
#: 客户端**每个**请求的 RequestHead 都带它；不带给上游，服务端就认不出"这是一台设备"，
#: 后果之一就是账号的「登录设备管理」里永远不会出现新设备。
KMM_DEVICE_INFO = {
    "screen_width": (1, "int32"),
    "screen_height": (2, "int32"),
    "density_dpi": (3, "int32"),
    "imei": (4, "string"),
    "imsi": (5, "string"),
    "idfa": (6, "string"),
    "omg_id": (7, "string"),
    "device_id": (8, "string"),      # devid
    "device_model": (9, "string"),   # 手机型号
    "device_type": (10, "int32"),    # 1 = 手机
    "guid": (11, "string"),          # 设备 guid（32 hex）
    "manufacturer": (14, "string"),
    "qimei": (15, "string"),         # QIMEI36
    "caid": (17, "string"),
    "oaid": (18, "string"),
}

#: RequestHead.login_token（repeated LoginToken，字段 5）——刷新等带登录态的请求用它
KMM_LOGIN_TOKEN = {
    "token_key_type": (1, "int32"),
    "token_appid": (2, "string"),
    "token_uin": (3, "int64"),
    "token_value": (5, "string"),
    "token_code": (6, "string"),
    "refresh_value": (7, "string"),
}


def device_info(device: dict | None) -> dict[str, Any] | None:
    """把账号/设备身份转成 KMM `DeviceInfo`。"""
    if not device:
        return None
    model = str(device.get("model") or device.get("device_model") or "Pixel 8")
    return {
        "screen_width": int(device.get("screen_width") or 1080),
        "screen_height": int(device.get("screen_height") or 2340),
        "density_dpi": int(device.get("density_dpi") or 480),
        "device_id": str(device.get("device_id") or device.get("devid") or ""),
        "device_model": model,
        "device_type": int(device.get("device_type") or 1),
        "guid": str(device.get("guid") or ""),
        "manufacturer": str(device.get("manufacturer") or model.split(" ")[0]),
        "qimei": str(device.get("qimei36") or device.get("qimei") or ""),
    }


def build_request_head(platform: int = PLATFORM_DEFAULT, app_id: str = CALLER_ID_DEFAULT,
                       callee: str = "trpc.anywhere_door.account.Account",
                       func: str = "Login",
                       device: dict | None = None) -> bytes:
    """客户端 RequestHead（kmm）pb —— 即 trans_info["qqlive_head"] 的值。

    `device` 给定时会写入 `device_info`（字段 6）：guid / devid / 型号 / QIMEI36。
    真实客户端的每个请求都带这一段；缺了它，上游看不到"设备"，**不会**把这次登录
    记进账号的登录设备列表。
    """
    version_name = settings_service.app_version()
    version_code = settings_service.app_version_code()
    head: dict[str, Any] = {
        "request_id": 1,
        "callee": callee,
        "func": func,
        "version_info": {"version_name": version_name, "version_code": version_code,
                         "platform": platform, "platform_version": "13",
                         "channel_id": version_code, "app_id": app_id},
    }
    info = device_info(device)
    if info:
        head["device_info"] = info
    return pb_encode(KMM_REQUEST_HEAD, head)


def head_trans_info(head: bytes) -> str:
    """`trpc-trans-info` 头的值：map<string,bytes> 的 JSON，值按 TRPC-HTTP 约定 base64。"""
    return json.dumps({TRANSINFO_HEAD_KEY: base64.b64encode(head).decode()})


async def _post_account_login(payload: dict[str, Any], *,
                              platform: int = PLATFORM_DEFAULT,
                              app_id: str = CALLER_ID_DEFAULT,
                              device: dict | None = None) -> dict[str, Any]:
    """向 anywhere_door.Account/Login 发送一条 KMM 登录请求。"""
    body = pb_encode(KMM_LOGIN_REQ, payload)
    head = build_request_head(platform, app_id, device=device)
    headers = dict(REQUIRED_HEADERS, **{"Content-Type": CONTENT_TYPE_PB, "Accept": "*/*",
                                        "trpc-trans-info": head_trans_info(head)})
    url = f"https://{HOST_TRANSPARENT}{PATH_ACCOUNT_LOGIN}"
    async with upstream.async_client(timeout=20, verify=False) as c:
        r = await c.post(url, headers=headers, content=body)
    trpc = {k: v for k, v in r.headers.items() if k.lower().startswith("trpc")}
    resp: dict[str, Any] = {
        "ok": False,
        "http_status": r.status_code,
        "trpc_func_ret": trpc.get("trpc-func-ret") or trpc.get("trpc-ret"),
        "trpc_error_msg": trpc.get("trpc-error-msg"),
        "trpc": trpc,
        "request": {"url": url, "body_hex": body.hex(), "head_hex": head.hex(),
                    "platform": platform, "app_id": app_id, "schema": KMM_LOGIN_REQ},
    }
    if r.content:
        try:
            d = pb_decode(KMM_LOGIN_RESP, r.content)
        except Exception:  # noqa: BLE001
            resp["body_hex"] = r.content[:64].hex()
        else:
            resp["login_response"] = d
            resp["ok"] = bool(d.get("vuid") or d.get("vusession"))
    if not resp["ok"]:
        msg = resp["trpc_error_msg"] or ""
        if "unknown platform" in msg:
            resp["blocked_at"] = "RequestHead 没到（检查 trpc-trans-info 的 qqlive_head）"
        elif "unsupport callerID" in msg:
            resp["blocked_at"] = "RequestHead.VersionInfo.app_id 不在白名单 → 传空用平台默认"
        elif "not support appid" in msg:
            resp["blocked_at"] = "oauth_request.app_id 错 → 用 QQ_CONNECT_APPID=101795054"
        elif "accesstoken failed" in msg:
            resp["blocked_at"] = "封装已对，只差一个未被消费的真 code"
            resp["excluded"] = [
                "真 access_token 不能当 code：实测回 1107027 "
                "'[1][100068] invalid code, decode fail'（服务端是拿 code 换 token）",
                "假 code 回 1107025 '[1][100005] param code is wrong or lost'",
            ]
    return resp


async def account_login(third_type: int = 1, code: str = "",
                        platform: int = PLATFORM_DEFAULT,
                        app_id: str = CALLER_ID_DEFAULT,
                        appid_for_scan: str = QQ_CONNECT_APPID,
                        device: dict | None = None) -> dict[str, Any]:
    """`trpc.anywhere_door.account.Account/Login`：第三方 code → vuid/vusession/vurefresh。

    打通方式（实测见 docs/21 §9 §10）：RequestHead pb **不进 body**，而是 base64 后放进
    HTTP 头 `trpc-trans-info` 的 `qqlive_head` 键；平台号在 RequestHead.version_info.platform。
    body 仍是明文 KMM LoginRequest（透明网关 pbaccess 直达服务）。

    `device`：本次登录使用的设备身份（guid/devid/model/qimei36）。
    真实客户端一定带——`RequestHead.device_info` + body `sign_info.qimei36` 都从这里取。
    缺了它，上游只当"换了一次票"，账号的「登录设备管理」不会新增设备。
    """
    qimei36 = str((device or {}).get("qimei36") or (device or {}).get("qimei") or "")
    return await _post_account_login({
        "login_type": 1,                                  # THIRD
        "third_login_request": {"third_login_type": 1,    # OAUTH
                                "oauth_request": {"third_type": third_type,
                                                  "app_id": appid_for_scan, "code": code}},
        "sign_info": {"qimei36": qimei36, "h38": "", "original_data": "", "sign": ""},
    }, platform=platform, app_id=app_id, device=device)


def build_phone_login_payload(phone: str, verification_code: str, *,
                              area_code: str = "86", device: dict | None = None) -> dict[str, Any]:
    """构造 KMM `LoginRequest{login_type=PHONE(2), phone_login_request=CODE(2)}`。"""
    qimei36 = str((device or {}).get("qimei36") or (device or {}).get("qimei") or "")
    return {
        "login_type": 2,                                  # PHONE
        "phone_login_request": {
            "phone_login_type": 2,                        # CODE
            "code_login_info": {
                "phone_number": str(phone or ""),
                "verification_code": str(verification_code or ""),
                "area_code": str(area_code or "86"),
            },
        },
        "sign_info": {"qimei36": qimei36, "h38": "", "original_data": "", "sign": ""},
    }


async def account_phone_login(phone: str, verification_code: str, *,
                              area_code: str = "86",
                              device: dict | None = None,
                              platform: int = PLATFORM_DEFAULT,
                              app_id: str = CALLER_ID_DEFAULT) -> dict[str, Any]:
    """`anywhere_door.Account/Login`：手机号 + 验证码 → vuid/vusession/vurefresh。

    这是手机版 App 的验证码登录分支（不是 `AuthCenter/Login` 的旧 token 流程），
    返回的 vusession / vurefresh 才能直接进入账号池并用于长期保活。
    """
    return await _post_account_login(
        build_phone_login_payload(phone, verification_code, area_code=area_code, device=device),
        platform=platform, app_id=app_id, device=device,
    )


async def account_login_trpc(third_type: int = 1, code: str = "",
                             platform: int = PLATFORM_DEFAULT,
                             app_id: str = CALLER_ID_DEFAULT,
                             appid_for_scan: str = QQ_CONNECT_APPID) -> dict[str, Any]:
    """`Account/Login` 的**客户端原样**封装：真 TRPC 帧 + RequestProtocol.trans_info。

    帧结构见 trpc_frame.py；这里只多一步把 RequestHead pb 塞进 trans_info 的
    `qqlive_head`（r0.smali:3525 / n0.smali:1121）。
    实测：帧打到 *-acc 网关回 10401/10406（这些网关不服务该接口），打到 pbaccess 被当
    明文 pb 解 → 所以实际可用通路是 account_login() 的「明文 pb + trpc-trans-info 头」。
    本函数保留下来是为了复现「帧封装也是对的」，并打印每次的 trpc 头。
    """
    body = pb_encode(KMM_LOGIN_REQ, {
        "login_type": 1,
        "third_login_request": {"third_login_type": 1,
                                "oauth_request": {"third_type": third_type,
                                                  "app_id": appid_for_scan, "code": code}},
    })
    head = build_request_head(platform, app_id)
    frame = trpc_frame.pack_request("trpc.anywhere_door.account.Account", "Login", body,
                                    trans_info={TRANSINFO_HEAD_KEY: head})
    headers = dict(REQUIRED_HEADERS, **{"Content-Type": "application/octet-stream"})
    out: dict[str, Any] = {"req_len": len(frame), "req_hex": frame.hex()[:200], "hosts": []}
    async with upstream.async_client(timeout=15, verify=False) as c:
        for host in ["page-acc.video.qq.com", "live-acc.video.qq.com", "acc.rec.qq.com",
                     HOST_TRANSPARENT]:
            url = f"https://{host}{PATH_ACCOUNT_LOGIN}"
            rec: dict[str, Any] = {"host": host}
            try:
                r = await c.post(url, headers=headers, content=frame)
                rec["http"] = r.status_code
                rec["trpc"] = {k: v[:80] for k, v in r.headers.items()
                               if k.lower().startswith("trpc")}
                try:
                    d = trpc_frame.unpack(r.content)
                    rec.update({"ret": d.get("ret"), "func_ret": d.get("func_ret"),
                                "error_msg": d.get("error_msg"),
                                "trans_info_keys": list(d["trans_info_raw"])})
                except Exception:  # noqa: BLE001
                    rec["resp_hex"] = r.content[:120].hex()
            except Exception as exc:  # noqa: BLE001
                rec["error"] = f"{type(exc).__name__}: {exc}"
            out["hosts"].append(rec)
    return out


async def account_refresh(vuid: str = "", vusession: str = "", vurefresh: str = "") -> dict[str, Any]:
    """`Account/Refresh`：续期。空参实测返回 1100006「登录态异常，请重新登录」。"""
    body = pb_encode({"vuid": (1, "int64"), "vusession": (2, "string"),
                      "vurefresh": (3, "string"), "sign_info": (5, "bytes")},
                     {"vuid": int(vuid or 0), "vusession": vusession or None,
                      "vurefresh": vurefresh or None})
    headers = dict(REQUIRED_HEADERS, **{"Content-Type": CONTENT_TYPE_PB})
    url = f"https://{HOST_TRANSPARENT}{PATH_ACCOUNT_REFRESH}"
    async with upstream.async_client(timeout=15, verify=False) as c:
        r = await c.post(url, headers=headers, content=body)
    trpc = {k: v for k, v in r.headers.items() if k.lower().startswith("trpc")}
    return {"ok": False, "http_status": r.status_code, "trpc": trpc,
            "trpc_func_ret": trpc.get("trpc-func-ret"),
            "trpc_error_msg": trpc.get("trpc-error-msg"),
            "request": {"url": url, "body_hex": body.hex(), "headers": headers},
            "note": "空参调用用于确认服务存在；真实续期需要 vuid/vusession/vurefresh"}


# ===========================================================================
# 4. 微信扫码（两种实现都在包里，逐条标注）
# ===========================================================================
def wx_qrcode_url(appid: str = WX_APPID, noncestr: str = "", timestamp: str = "",
                  scope: str = WX_QRCODE_SCOPE, signature: str = "") -> str:
    """微信官方「无微信设备扫码」出码 URL（WeChat OpenSDK diffdev）。

    smali29/com/tencent/mm/opensdk/diffdev/a/b.smali —— 模板与 5 个入参。
    `signature` 必须由**服务端**签名（App 自己拿不到 appsecret）；
    包内确有对应接口：`com.tencent.spp_rpc.bazel.RpcLogin/GetJsSignature`
    （Req{otype,appid,url,callback_func} → Resp{err_code,err_msg,ramdon_str,signature,timestamp}）。
    """
    return WX_QRCODE_URL % (appid, noncestr or "", timestamp or str(int(time.time())),
                            scope, signature)


async def wx_qr_poll(uuid: str, last: str = "") -> dict[str, Any]:
    """微信扫码长轮询（这个接口**不需要签名**，可匿名调用）。

    smali29/com/tencent/mm/opensdk/diffdev/a/c.smali：
      URL 模板 + 解析 "wx_errcode" / "wx_code"。
    返回 {"state": pending|scanned|confirmed|canceled|expired, "code": wx_code 或 None}
    """
    url = WX_QRCODE_POLL_URL % uuid + (f"&last={last}" if last else "")
    async with upstream.async_client(timeout=40, verify=False) as c:
        r = await c.get(url, headers={"User-Agent": "MicroMessenger/8.0.44"})
    txt = r.text.strip()
    out: dict[str, Any] = {"ok": False, "http_status": r.status_code, "url": url,
                           "raw": txt[:512]}
    # 形如  window.wx_errcode=408;window.wx_code='';  或 JSON {"wx_errcode":...}
    errcode = None
    try:
        j = json.loads(txt)
        errcode = j.get("wx_errcode")
        out["code"] = j.get("wx_code")
    except Exception:  # noqa: BLE001
        import re
        m = re.search(r"wx_errcode\s*=\s*(\d+)", txt)
        if m:
            errcode = int(m.group(1))
        m = re.search(r"wx_code\s*=\s*'([^']*)'", txt)
        out["code"] = (m.group(1) if m else None)
    out["wx_errcode"] = errcode
    out["state"] = WX_ERRCODE_MAP.get(errcode, "unknown")
    out["ok"] = errcode is not None
    if not out["ok"]:
        out["blocked_at"] = "响应不是预期的 wx_errcode 结构"
    return out


async def wx_qr_start(appid: str = WX_APPID) -> dict[str, Any]:
    """微信扫码出码。无签名时返回服务端的真实拒绝（用来证明签名是硬要求）。"""
    url = wx_qrcode_url(appid)
    async with upstream.async_client(timeout=20, verify=False) as c:
        r = await c.get(url, headers={"User-Agent": "MicroMessenger/8.0.44"})
    body = r.content
    is_png = body[:8] == b"\x89PNG\r\n\x1a\n"
    out = {
        "ok": is_png,
        "status": "OK" if is_png else NOT_IMPLEMENTED,
        "http_status": r.status_code,
        "url": url,
        "content_type": r.headers.get("content-type"),
        "body_len": len(body),
        "body_hex64": body[:64].hex(),
        "qr_png_bytes": body if is_png else None,
        "appid": appid,
    }
    if not is_png:
        out["blocked_at"] = "open.weixin.qq.com 要求 signature（由服务端 RpcLogin/GetJsSignature 下发）"
        out["excluded"] = [
            "不带 signature 直接 GET → 非 PNG（真实响应见 raw）",
            "本地无法自算 signature：WeChat 的 signature = f(appid, noncestr, timestamp, scope, appsecret)，"
            "appsecret 只在服务端",
        ]
        out["raw"] = body[:512].decode("utf-8", "replace")
        out["closest_response"] = {"http_status": r.status_code, "body_hex64": out["body_hex64"]}
    return out


def wx_qr_states() -> dict[str, Any]:
    """两侧状态机对照表（微信 SDK 的 wx_errcode ↔ App 自己的扫码回调）。"""
    return {
        "wechat_sdk": WX_ERRCODE_MAP,
        "app_callback": {
            "onWXQRCodeLoginStart": "开始出码",
            "onWXQRCodeLoginGetQRCode": "拿到二维码图片/内容",
            "onWXQRCodeLoginScanned": "已扫（≈ wx_errcode 404）",
            "onWXQRCodeLoginFinish": "确认并拿到 code（≈ wx_errcode 405/0）",
            "onWXQRCodeLoginCancel": "取消（≈ 402）",
        },
        "source": "smali7/.../loginservice/WXQRCodeActivity$a$a.smali",
    }


# ===========================================================================
# 5. QQ 扫码（QQ 互联 open SDK）
# ===========================================================================
def qq_authorize_url(appid: str = QQ_CONNECT_APPID, sign: str = "", ts: str | None = None,
                     uin: str = "") -> str:
    """QQ 互联「网页/扫码」授权 URL（`style=qr` 就是扫码分支）。

    参数全部来自 smali27/com/tencent/connect/auth/AuthAgent.smali:1152-1303。
    `sign` = 该 SDK 用 `com.tencent.open.utils.n.b(ctx, time)` 算的签名（native/签名校验），
    没有它服务端会拒；`response_type=token` 表示授权完直接把 access_token 甩回
    `auth://tauth.qq.com/`，**不经过 code→token 换取，因此不需要 appsecret**。
    """
    ts = ts or str(int(time.time()))
    q = {
        "client_id": appid,
        "pf": QQ_PF,
        "sign": sign,
        "time": ts,
        "display": "mobile",
        "response_type": "token",
        "redirect_uri": QQ_REDIRECT_URI,
        "cancel_display": "1",
        "switch": "1",
        "compat_v": "1",
        "style": "qr",
        "show_download_ui": "false",
    }
    if uin:
        q["uin"] = uin
    return QQ_AUTHORIZE_URL + urlencode(q)


async def qq_qr_start(appid: str = QQ_CONNECT_APPID) -> dict[str, Any]:
    """尝试拉 QQ 扫码页（无 sign）。失败时给出真实响应 + 排除项。"""
    url = qq_authorize_url(appid)
    async with upstream.async_client(timeout=20, verify=False, follow_redirects=False) as c:
        r = await c.get(url, headers={"User-Agent": "Mozilla/5.0 (Linux; Android 13)"})
    txt = r.text[:1024]
    ok = r.status_code == 200 and "二维码" in txt or "qrcode" in txt.lower()
    return {
        "ok": ok,
        "status": "OK" if ok else NOT_IMPLEMENTED,
        "http_status": r.status_code,
        "url": url,
        "location": r.headers.get("location"),
        "body_len": len(r.content),
        "body_1k": txt,
        "blocked_at": None if ok else "m_authorize 需要 sign（openSDK 用 n.b(ctx,time) 生成）",
        "excluded": [] if ok else [
            "无 sign 直连 → 见 body_1k（服务端拒绝/跳错误页）",
            "sign 由 com.tencent.open.utils.n.b(Context,String) 计算，依赖 App 签名+包名，本地不可复现",
        ],
        "appid_source": "docs/16：101795054（IVBQQLoginConfig.getLoginAppID）",
    }


def qq_sign(pkg_name: str, cert_der: bytes, ts: str) -> str:
    """QQ 互联 SDK 的 `sign`（`getSignValidString`）——**纯 Java，无 native**。

    算法出处 smali29/com/tencent/open/utils/n.smali:1315-1456：
      :1343 pm.getPackageInfo(pkg, 0x40).signatures[0].toByteArray()  → certDER
      :1353 MessageDigest("MD5").update(certDER) → hex(p.a([B))
      :1398 pkgName + "_" + hexMD5(cert) + "_" + time
      :1423 MessageDigest("MD5").update(utf8(s)) → hex  ⇒ sign
    `AuthAgent.smali:1243` 把它作为 `m_authorize` 的 sign 参数。

    注意：本 APK 的证书是 `META-INF/TESTKEY.RSA`（Android 测试证书），
    算出来的 sign 无法通过 graph.qq.com 对真实 appid 的「包名+证书」白名单校验。
    """
    import hashlib

    inner = hashlib.md5(cert_der).hexdigest()
    return hashlib.md5(f"{pkg_name}_{inner}_{ts}".encode()).hexdigest()


def qq_result_fields() -> dict[str, Any]:
    """QQ 扫码成功后 App 拿到的字段（QQOpenLogin.onComplete 解析）。"""
    return {
        "source": "smali7/.../loginservice/QQOpenLogin.smali（onComplete 里的 json 解析）",
        "fields": ["access_token", "expires_in", "openid"],
        "note": "拿到的是 access_token+openid（response_type=token），不是 skey；"
                "随后进 KMM LoginRequest.third_login_request.oauth_request"
                "(third_type=QQ(1), app_id, code=access_token) 换视频侧票据。"
                "⚠ 实测 access_token 当 code 会被拒（1107027 invalid code, decode fail），"
                "该服务要的是 auth code。",
    }


# ===========================================================================
# 6. CLI
# ===========================================================================
async def _main() -> None:
    print('### 1) GetTicket')
    print(json.dumps(await get_ticket(), ensure_ascii=False, indent=1)[:2200])
    print('\n### 2) Account/Login (WX, 空 code)')
    print(json.dumps(await account_login(third_type=2), ensure_ascii=False, indent=1)[:1800])
    print('\n### 3) Account/Login (QQ, 空 code)')
    print(json.dumps(await account_login(third_type=1), ensure_ascii=False, indent=1)[:1200])
    print('\n### 4) Refresh 空参')
    print(json.dumps(await account_refresh(), ensure_ascii=False, indent=1)[:800])
    print('\n### 5) 微信扫码出码（无签名）')
    print(json.dumps(await wx_qr_start(), ensure_ascii=False, indent=1)[:1200])
    print('\n### 6) 微信扫码轮询（假 uuid，验证接口可用）')
    print(json.dumps(await wx_qr_poll("0123456789abcdef0123456789abcdef"),
                     ensure_ascii=False, indent=1)[:800])
    print('\n### 7) QQ 扫码 URL（无 sign）')
    print(qq_authorize_url())


if __name__ == '__main__':
    asyncio.run(_main())
