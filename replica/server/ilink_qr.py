"""腾讯视频手机版 · ilink 统一登录 SDK 的扫码登录协议还原（只读分析 + 匿名探测）。

结论先行（详见 docs/14_手机端扫码登录_ilink.md）
------------------------------------------------------------------
ilink 是腾讯「ilink2」统一登录 SDK（`com.tencent.ilink.*`，ZIDL/JNI 生成），
它的**协议层全部在 native `libilink2.so` 里**，而该 .so **不在这三个安装包里**：

  * `腾讯视频-手机.apk` 的 53 个 .so 中没有任何 ilink 库（lib/arm64-v8a/* 已全量列举）；
  * APK 的 `classes1..33.dex` 中，`com/tencent/ilink/*` 只出现在 classes27.dex，
    且**没有任何其它 dex 引用它**（→ 本包里是死代码，没有业务调用点）；
  * `AndroidManifest.xml` 里虽然声明了 `com.tencent.ilinkservice.IlinkService` 等，
    但 `com/tencent/ilinkservice/*` 类**不存在**（manifest 合并残留）。

因此：**ilink 的 host / URL / 签名 / 封包格式无法从这些 APK 里还原**，
它不是 HTTP/trpc 接口，而是 mars 长连接（见下方 ILINK_ERROR_* 常量）。

本模块能做到的部分（都有 smali 证据、且可单测）：
  1. 完整还原 ilink 扫码登录链路上**所有 protobuf 消息的字段号 + 类型**
     （mmpb = `com.tencent.mm.protobuf` + net.jarlehansen 手写 protobuf，
     与 Google protobuf wire format 兼容）；
  2. 完整还原 **二维码状态机**（IlinkLoginQrCodeStatus 5 个取值）与回调语义；
  3. 还原 **一次扫码会回传的全部字段清单**（见 scan_result_manifest()）；
  4. `start()` / `poll()` 保持任务要求的签名；在被 native 挡住的位置返回
     `NOT_IMPLEMENTED` + 已排除的组合 + 最接近成功的响应（真实实测）。

硬性边界：本模块不发任何带账号信息的请求，只做匿名 GET 探测。
"""
from __future__ import annotations

import asyncio
import json
import os
import socket
import time
from typing import Any

try:  # 复用复刻端已有的 protobuf 编解码
    from .proto import decode as pb_decode
    from .proto import encode as pb_encode
except Exception:  # pragma: no cover - 允许单文件运行
    import sys

    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from proto import decode as pb_decode  # type: ignore
    from proto import encode as pb_encode  # type: ignore

NOT_IMPLEMENTED = "NOT_IMPLEMENTED"

# ===========================================================================
# 0. 元信息 / 证据基线
# ===========================================================================

APK = r"F:\浏览器下载\APK\腾讯视频-手机.apk"
PKG = "com.tencent.qqlive"
VER = "9.04.80.32490"

#: ilink Java 层所在 dex（唯一一个）
DEX_ILINK = "classes27.dex"
#: 业务登录层所在 dex（对照组，非 ilink）
DEX_APP_LOGIN = "classes7.dex"

SMALI = r"D:\NET\ai\media-service\temp\reverse\smali\smali27"

# ===========================================================================
# 1. 传输层：为什么不是 HTTP
# ===========================================================================
# AuthManager 的构造里直接加载 native 库：
#   smali27/com/tencent/ilink/AuthManager.smali:72-77
#       const-string/jumbo p2, "ilink2"
#       ZidlLibraryLoader->loadLibrary("ilink2","ilink2")
# 之后所有认证调用都变成 JNI：
#   smali27/com/tencent/ilink/ZIDL_AbazQF26K.smali:1241-1289（17 个 native 方法）
#   AuthManager.getLoginQrCodeAsync  -> ZIDL_LV(nativeHandle, callback, request.toByteArrayOrNull())  L750-808
#   AuthManager.checkLoginQrCodeAsync-> ZIDL_MV(nativeHandle, callback)                               L477-508
#   AuthManager.deviceLoginAsync     -> ZIDL_FV(nativeHandle, callback, request.toByteArrayOrNull())  L510-568
#   AuthManager.getOAuthCodeAsync    -> ZIDL_NV(...)                                                 L810-868
#   AuthManager.loginAsync           -> ZIDL_GV(nativeHandle, cb, loginType, requestBytes)           L940-1058
#   AuthManager.getSession           -> ZIDL_D(nativeHandle) -> byte[]                               L870-901
#   AuthManager.userInfo             -> ZIDL_E(nativeHandle) -> mmpbUnSerialize(IlinkUserInfo)       L1250-1291
#
# 整个 smali27/com/tencent/ilink/** 里**没有任何** "http" / "https" / 域名 / 路径常量
# （已用 rg 全目录确认），域名只以枚举形式存在：
#   smali27/com/tencent/ilink/base/IlinkDomainType.smali
#       0 ILINK_DOMAIN_WEIXIN_COM / 1 ILINK_DOMAIN_IOT_TENCENT_COM / 2 ILINK_DOMAIN_WECHATPAY_CN
#
# 错误码枚举证明它是 mars 长连接栈，而不是 HTTP：
#   smali27/com/tencent/ilink/base/IlinkErrorCode.smali
#       ILINK_ERROR_MARS / ILINK_ERROR_LONGPOLLING_TIMEOUT / ILINK_ERROR_SOCKET_READ
#       ILINK_ERROR_SOCKET_RECV / ILINK_ERROR_SOCKET_SHUTDOWN / ILINK_ERROR_UNPACK_MXPKG
#       ILINK_ERROR_APP_ECDH_DECRYPT / ILINK_ERROR_APP_TOO_MANY_IDC_REDIRECT
# 运行模式：IlinkRunningMode = kIlinkLonglink / kIlinkShortlink
#   （classes27.dex 字符串池 kIlinkLonglink / kIlinkShortlink）

NATIVE_LIB = "libilink2.so"
#: 手机版 APK 里 lib/** 的全部 .so（共 53 个，全量列举，见 docs/14）
APK_SO_COUNT = 53
NATIVE_LIB_PRESENT = False  # 实测：False（手机版/TV 版都没有 libilink2.so）

# ===========================================================================
# 2. 消息 schema（字段号全部来自 smali 里的 OutputWriter->writeXXX(字段号, ...)）
# ===========================================================================
# IlinkGetLoginQrCodeRequest —— 出码请求，只有 2 个字段
#   smali27/com/tencent/ilink/auth/IlinkGetLoginQrCodeRequest.smali
#     L579  writeInteger(1, qrcode_verify_scene)        -> 字段1 int32 qrcode_verify_scene
#     L605  writeByteString(2, confirm_business_info)   -> 字段2 bytes confirm_business_info
QRCODE_REQ = {
    "qrcode_verify_scene": (1, "int32"),      # 扫码验证场景（0=默认；App 层传 0，见 WXQRCodeActivity 同类调用）
    "confirm_business_info": (2, "bytes"),    # 业务透传（App 层不填则不上链）
}

# IlinkGetLoginQrCodeResponse —— 出码响应
#   smali27/com/tencent/ilink/auth/IlinkGetLoginQrCodeResponse.smali
#     L499  writeString(1, path)
# 注意：**只有一个 string 字段 path**，没有 png bytes / 没有 uuid 字段。
QRCODE_RESP = {
    "path": (1, "string"),                    # 二维码内容（URL/路径串），需客户端自己渲染成二维码
}

# IlinkCheckLoginQrCodeResponse —— 轮询响应 / 状态机
#   smali27/com/tencent/ilink/auth/IlinkCheckLoginQrCodeResponse.smali
#     L963  writeInteger(1, status)                     status 是 IlinkLoginQrCodeStatus 枚举
#     L985  writeLong(2, uin)
#     L1011 writeString(3, nickname)
#     L1037 writeString(4, avatar_url)
#     L1063 writeByteString(5, business_confirm_resp_buffer)
CHECK_RESP = {
    "status": (1, "int32"),
    "uin": (2, "int64"),
    "nickname": (3, "string"),
    "avatar_url": (4, "string"),
    "business_confirm_resp_buffer": (5, "bytes"),
}

# IlinkDeviceLoginRequest —— 设备（无账号）登录，拿 ilink_sn/id/token
#   smali27/com/tencent/ilink/auth/IlinkDeviceLoginRequest.smali
#     L1031 writeInteger(1, product_id)
#     L1057 writeString(2, device_id)
#     L1083 writeString(3, device_signature)
#     L1105 writeInteger(4, device_auth_type)
#     L1127 writeInteger(5, device_signature_version)
#     L1149 writeInteger(6, device_signature_timestamp)
DEVICE_LOGIN_REQ = {
    "product_id": (1, "int32"),
    "device_id": (2, "string"),
    "device_signature": (3, "string"),
    "device_auth_type": (4, "int32"),
    "device_signature_version": (5, "int32"),
    "device_signature_timestamp": (6, "int32"),
}

# IlinkDeviceLoginResponse
#   smali27/com/tencent/ilink/auth/IlinkDeviceLoginResponse.smali
#     L769 writeString(1, ilink_sn) / L795 (2, ilink_id) / L821 (3, ilink_token) / L847 (4, session)
DEVICE_LOGIN_RESP = {
    "ilink_sn": (1, "string"),
    "ilink_id": (2, "string"),
    "ilink_token": (3, "string"),
    "session": (4, "bytes"),
}

# IlinkLoginRequest —— 扫码 confirmed 之后走的“登录”请求
#   smali27/com/tencent/ilink/auth/IlinkLoginRequest.smali
#     L1305 (1) timeout_ms  L1327 (2) retry_count  L1337 (3) auth_code  L1363 (4) vendorid
#     L1389 (5) lkid        L1415 (6) security_info L1441 (7) client_info L1467 (8) business_req_buffer
#     L1505 (9) custom_auth_scene
LOGIN_REQ = {
    "timeout_ms": (1, "int32"),
    "retry_count": (2, "int32"),
    "auth_code": (3, "bytes"),
    "vendorid": (4, "bytes"),
    "lkid": (5, "bytes"),
    "security_info": (6, "bytes"),
    "client_info": (7, "string"),
    "business_req_buffer": (8, "bytes"),
    "custom_auth_scene": (9, "int32"),
}

# IlinkLoginResponse
#   smali27/com/tencent/ilink/auth/IlinkLoginResponse.smali
#     L663 (1) login_type / L689 (2) verify_buffer / L711 (3) detail_ret
LOGIN_RESP = {
    "login_type": (1, "int32"),
    "verify_buffer": (2, "bytes"),
    "detail_ret": (3, "int32"),
}

# IlinkUserInfo —— AuthManager.userInfo() 返回（ZIDL_E -> mmpbUnSerialize）
#   smali27/com/tencent/ilink/auth/IlinkUserInfo.smali
#     L957 (1) login_status / L979 (2) login_type / L1001 (3) uin / L1027 (4) username / L1053 (5) login_scene
USER_INFO = {
    "login_status": (1, "int32"),
    "login_type": (2, "int32"),
    "uin": (3, "int64"),
    "username": (4, "string"),
    "login_scene": (5, "int32"),
}

# IlinkGetOAuthCodeRequest/Response —— 拿 oauth_code（后面到业务侧换票据）
#   smali27/com/tencent/ilink/auth/IlinkGetOAuthCodeRequest.smali  L479 writeString(1, ilink_appid)
#   smali27/com/tencent/ilink/auth/IlinkGetOAuthCodeResponse.smali L479 writeByteString(1, oauth_code)
OAUTH_CODE_REQ = {"ilink_appid": (1, "string")}
OAUTH_CODE_RESP = {"oauth_code": (1, "bytes")}

# IlinkAuthConfig —— AuthManager.init() 的入参（会话注入，不是出码入参）
#   smali27/com/tencent/ilink/base/IlinkAuthConfig.smali
#     L1047 (1) ilink_sn  L1073 (2) ilink_id  L1099 (3) ilink_token
#     L1121 (4) session_type  L1143 (5) session_module_type  L1169 (6) ios_idfa
AUTH_CONFIG = {
    "ilink_sn": (1, "string"),
    "ilink_id": (2, "string"),
    "ilink_token": (3, "string"),
    "session_type": (4, "int32"),
    "session_module_type": (5, "int32"),
    "ios_idfa": (6, "string"),
}

# IlinkStartConfig —— SDK 启动配置（域名/调试 IP/运行模式都在这里，但都是“选择项”不是地址）
#   smali27/com/tencent/ilink/network/IlinkStartConfig.smali
#     L2032 (1) file_dir   L2054 (2) debug_net   L2080 (3) debug_ip  L2102 (4) select_domain
#     L2128 (5) running_mode L2150 (6) app_version L2176 (7) wechat_devicetype(bytes)
#     L2198 (8) <bool，字段名与 7 同名，混淆导致，未确认>   L2220 (9) group_key
#     L2246 (10) short_debug_ip  L2268 (11) short_debug_ip_port
START_CONFIG = {
    "file_dir": (1, "string"),
    "debug_net": (2, "int32"),
    "debug_ip": (3, "string"),
    "select_domain": (4, "int32"),
    "running_mode": (5, "int32"),
    "app_version": (6, "int32"),
    "wechat_devicetype": (7, "bytes"),
    "field8_bool_unknown": (8, "bool"),
    "group_key": (9, "int32"),
    "short_debug_ip": (10, "string"),
    "short_debug_ip_port": (11, "int32"),
}

# IlinkAppGetSessionInfo —— session（byte[]）解开后的字段（NetworkManager 侧）
#   smali27/com/tencent/ilink/network/IlinkAppGetSessionInfo.smali
#     L1131 (1) real_uin / L1153 (2) show_uin / L1163 (3) client_session_key
#     L1189 (4) server_session_key / L1215 (5) serverid / L1241 (6) cookie
#     L1267 (7) h5_transfer_route_info (message)
APP_SESSION_INFO = {
    "real_uin": (1, "int64"),
    "show_uin": (2, "int64"),
    "client_session_key": (3, "bytes"),
    "server_session_key": (4, "bytes"),
    "serverid": (5, "bytes"),
    "cookie": (6, "bytes"),
    "h5_transfer_route_info": (7, "bytes"),  # 嵌套 message，本文按 bytes 保留
}

# IlinkAppLoginInfo —— App 会话登录用
#   smali27/com/tencent/ilink/network/IlinkAppLoginInfo.smali
#     L847 (1) auth_code / L885 (2) session_type / L907 (3) session_module_type / L917 (4) client_info
APP_LOGIN_INFO = {
    "auth_code": (1, "bytes"),
    "session_type": (2, "int32"),
    "session_module_type": (3, "int32"),
    "client_info": (4, "string"),
}

# ===========================================================================
# 3. 枚举（全部来自 smali <clinit> 的 const/4 值）
# ===========================================================================
# smali27/com/tencent/ilink/auth/IlinkLoginQrCodeStatus.smali:143-248
QR_STATUS = {
    0: "NoScan",      # 待扫
    1: "Scanned",     # 已扫，待确认
    2: "Confirmed",   # 已确认（uin/nickname/avatar_url 有值）
    3: "Canceled",    # 用户在手机上取消
    4: "Expired",     # 二维码过期
}
QR_STATUS_TO_STATE = {
    0: "pending",
    1: "scanned",
    2: "confirmed",
    3: "canceled",
    4: "expired",
}

# smali27/com/tencent/ilink/auth/IlinkLoginType.smali
LOGIN_TYPE = {
    0: "kIlinkLoginTypeNone", 1: "kIlinkLoginTypeAuto", 2: "kIlinkLoginTypeFace",
    3: "kIlinkLoginTypeQrCode", 4: "kIlinkLoginTypeOAuth", 5: "kIlinkLoginTypeThirdApp",
    6: "kIlinkLoginTypeVisitor", 7: "kIlinkLoginTypeIEGGOAuth",
}
# smali27/com/tencent/ilink/auth/IlinkLoginScene.smali
LOGIN_SCENE = {
    0: "kIlinkLoginSceneNone", 1: "kIlinkLoginSceneFace", 2: "kIlinkLoginSceneQrCode",
    5: "kIlinkLoginSceneThirdApp", 6: "kIlinkLoginSceneOAuth", 7: "kIlinkLoginSceneVisitor",
}
# smali27/com/tencent/ilink/auth/IlinkLoginStatus.smali
LOGIN_STATUS = {
    0: "kIlinkLoginUnknown", 1: "kIlinkLoginSuccess",
    2: "kIlinkRequireManualLogin", 3: "kIlinkRequireAutoLogin",
}
# smali27/com/tencent/ilink/auth/IlinkCancelType.smali
CANCEL_TYPE = {
    0: "kIlinkCancelUnknown", 1: "kIlinkCancelAll", 6: "kIlinkCancelGetLoginQrCode",
    7: "kIlinkCancelCheckLoginQrCode",
}
# smali27/com/tencent/ilink/base/IlinkDomainType.smali
DOMAIN_TYPE = {
    0: "ILINK_DOMAIN_WEIXIN_COM",
    1: "ILINK_DOMAIN_IOT_TENCENT_COM",
    2: "ILINK_DOMAIN_WECHATPAY_CN",
}
# smali27/com/tencent/ilink/network/IlinkContentType.smali（字符串池同名常量）
CONTENT_TYPE = {0: "kIlinkContentTypeDefault", 1: "kIlinkContentTypeJson", 2: "kIlinkContentTypeProtobuf"}

# ===========================================================================
# 4. 协议骨架（时序 / 调用点）
# ===========================================================================
# 观察点全部在 smali27/com/tencent/ilink/AuthManager.smali：
#   init(IlinkAuthConfig)                    L903-938   注入 ilink_sn/id/token（设备身份）
#   deviceLoginAsync(IlinkDeviceLoginRequest) L510-568  设备侧注册，换 ilink_sn/id/token/session
#   getLoginQrCodeAsync(IlinkGetLoginQrCodeRequest)  L750-808  出码 -> IlinkGetLoginQrCodeResponse.path
#   checkLoginQrCodeAsync()                  L477-508   轮询（**无入参**：二维码在 SDK 内单例保存）
#   loginAsync(IlinkLoginType, IlinkLoginRequest) L940-1058  confirmed 后换取本端会话
#   userInfo()                               L1250-1291 uin/username/login_status/login_scene
#   getSession()/updateSession([B])          L870-901 / L1217-1248  会话字节
#   getOAuthCodeAsync(IlinkGetOAuthCodeRequest) L810-868  -> oauth_code（业务侧换票据用）
#   cancelOAuthAsync / logoutAsync / cancelAllTask  取消与登出

CALLBACKS = {
    # 回调签名：complete(int errCode, T response)  —— 见各 *Callback.smali
    "GetLoginQrCodeCallback": "complete(I errCode, IlinkGetLoginQrCodeResponse resp)",
    "CheckLoginQrCodeCallback": "complete(I errCode, IlinkCheckLoginQrCodeResponse resp)",
    "DeviceLoginCallback": "complete(I errCode, IlinkDeviceLoginResponse resp)",
    "LoginCallback": "complete(I errCode, IlinkLoginType type, IlinkLoginResponse resp)",
    "GetOAuthCodeCallback": "complete(I errCode, IlinkGetOAuthCodeResponse resp)",
    "CancelOAuthCallback": "complete(I errCode)",
}

#: 轮询间隔：DEX 里没有定时器（checkLoginQrCodeAsync 无间隔参数、无 Handler/postDelayed），
#: 节奏完全由业务层决定 → 本文给出“未确认”，建议 2s（与其相邻的 WXQRCode 轮询同一量级）。
POLL_INTERVAL_GUESS = 2.0
POLL_INTERVAL_KNOWN = False

# ===========================================================================
# 5. 编解码（可单测：字段号来自上面的 schema）
# ===========================================================================


def encode_qrcode_request(qrcode_verify_scene: int = 0, confirm_business_info: bytes | None = None) -> bytes:
    """拼 IlinkGetLoginQrCodeRequest 的 protobuf 字节（就是 native 层收到的 [B）。"""
    return pb_encode(QRCODE_REQ, {
        "qrcode_verify_scene": qrcode_verify_scene,
        "confirm_business_info": confirm_business_info,
    })


def decode_qrcode_response(buf: bytes) -> dict[str, Any]:
    """解 IlinkGetLoginQrCodeResponse -> {'path': <二维码内容>}。"""
    return pb_decode(QRCODE_RESP, buf)


def decode_check_response(buf: bytes) -> dict[str, Any]:
    """解 IlinkCheckLoginQrCodeResponse，并把 status 枚举翻成可读状态。"""
    out = pb_decode(CHECK_RESP, buf)
    raw = out.get("status")
    out["status_name"] = QR_STATUS.get(raw, f"unknown({raw})")
    out["state"] = QR_STATUS_TO_STATE.get(raw, "unknown")
    return out


def decode_login_response(buf: bytes) -> dict[str, Any]:
    return pb_decode(LOGIN_RESP, buf)


def decode_user_info(buf: bytes) -> dict[str, Any]:
    out = pb_decode(USER_INFO, buf)
    out["login_status_name"] = LOGIN_STATUS.get(out.get("login_status"), "?")
    out["login_scene_name"] = LOGIN_SCENE.get(out.get("login_scene"), "?")
    out["login_type_name"] = LOGIN_TYPE.get(out.get("login_type"), "?")
    return out


def decode_device_login_response(buf: bytes) -> dict[str, Any]:
    return pb_decode(DEVICE_LOGIN_RESP, buf)


def decode_app_session_info(buf: bytes) -> dict[str, Any]:
    return pb_decode(APP_SESSION_INFO, buf)


def scan_result_manifest() -> dict[str, Any]:
    """一次扫码会拿到的**全部**字段清单（落库参考；已标注哪些 ilink 根本没有）。"""
    return {
        "阶段1_出码": {"message": "IlinkGetLoginQrCodeResponse", "fields": list(QRCODE_RESP)},
        "阶段2_轮询": {"message": "IlinkCheckLoginQrCodeResponse", "fields": list(CHECK_RESP)},
        "阶段3_登录": {"message": "IlinkLoginResponse", "fields": list(LOGIN_RESP)},
        "阶段4_用户": {"message": "IlinkUserInfo(AuthManager.userInfo)", "fields": list(USER_INFO)},
        "阶段5_会话字节": {"message": "IlinkAppGetSessionInfo(getSession 解开)", "fields": list(APP_SESSION_INFO)},
        "阶段6_OAuth": {"message": "IlinkGetOAuthCodeResponse", "fields": list(OAUTH_CODE_RESP)},
        "阶段0_设备": {"message": "IlinkDeviceLoginResponse", "fields": list(DEVICE_LOGIN_RESP)},
        "ilink_中不存在": [
            "access_token", "refresh_token", "openid", "vuserid", "vip/免费标记",
            "任何 ckey/skey", "二维码 png 字节", "二维码 uuid 字段", "appid 字段",
        ],
        "备注": "access_token/openid/vuserid/vip 属于 qqlive 业务域，必须在拿到 oauth_code 后"
                "去业务侧（com.tencent.spp_rpc.bazel.RpcLogin/GetTicket 或 "
                "trpc.anywhere_door.account.Account/Login）再换一次，ilink 本身不产出。",
    }


# ===========================================================================
# 6. 匿名探测（实测；只读，不带任何账号信息）
# ===========================================================================
#: 候选 host：**smali 里查不到 host**，这些是“待排除的猜测”，不是结论。
#: 之所以要试：任务要求给出“已排除哪些组合 + 最接近成功的响应”。
PROBE_HOSTS = [
    "ilink.weixin.qq.com",
    "ilink2.weixin.qq.com",
    "iot.tencent.com",
    "long.weixin.qq.com",
    "short.weixin.qq.com",
]
#: 对照组：已知存在、且对任意路径都返回 JSON 的腾讯网关，
#: 用来给出“最接近成功的响应”（证明我们的请求格式没问题，是 ilink 不在这条路上）。
PROBE_CONTROLS = ["pbaccess.video.qq.com"]
PROBE_PATHS = ["/", "/cgi-bin/ilink/getloginqrcode"]
PROBE_UA = "MicroMessenger/8.0.44 (Windows NT 10.0; WOW64)"
PROBE_TIMEOUT = 8.0


async def probe_candidates(extra: list[str] | None = None) -> list[dict[str, Any]]:
    """对候选 host 做匿名 GET，记录 DNS / status / body 前 1KB。"""
    if __package__:
        from . import upstream
    else:
        import sys
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        from server import upstream

    hosts = [(h, "candidate") for h in PROBE_HOSTS]
    hosts += [(h, "control") for h in PROBE_CONTROLS]
    hosts += [(h, "extra") for h in (extra or [])]
    out: list[dict[str, Any]] = []
    proxy = upstream.routing_config()["type"] != "direct"
    async with upstream.async_client(timeout=PROBE_TIMEOUT, verify=False,
                                     follow_redirects=False) as client:
        for host, role in hosts:
            rec: dict[str, Any] = {"host": host, "role": role}
            if proxy:
                rec["dns"] = "由上游代理解析"
            else:
                try:
                    rec["dns"] = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)[0][4][0]
                except Exception as exc:  # noqa: BLE001
                    rec["dns"] = f"NXDOMAIN: {type(exc).__name__}"
                    out.append(rec)
                    continue
            for path in PROBE_PATHS:
                try:
                    resp = await client.get(f"https://{host}{path}", headers={"User-Agent": PROBE_UA})
                    rec[path] = {
                        "http_status": resp.status_code,
                        "content_type": resp.headers.get("content-type"),
                        "body_1k": resp.text[:1024],
                    }
                except Exception as exc:  # noqa: BLE001
                    rec[path] = {"error": f"{type(exc).__name__}"}
            out.append(rec)
    return out


EXCLUDED_CHANNELS = [
    "ilink 走 mars 长连接（kIlinkLonglink）→ 没有可 GET 的 HTTP CGI："
    "ILINK_ERROR_MARS / SOCKET_READ / UNPACK_MXPKG 见 base/IlinkErrorCode.smali",
    "long.weixin.qq.com / short.weixin.qq.com：DNS 有记录（WeChat mars 接入点），"
    "但 443 上无 HTTP 服务（实测 ConnectError）",
    "ilink.weixin.qq.com / ilink2.weixin.qq.com / iot.tencent.com：NXDOMAIN",
    "手机版 APK 无 libilink2.so（53 个 .so 全列举），"
    "SDK 会在 AuthManager 构造时 loadLibrary(\"ilink2\") → 本包内该链路不可运行",
    "com.tencent.ilink.* 只存在 classes27.dex，且无任何其它 dex 引用（死代码）",
    "manifest 里的 com.tencent.ilinkservice.* 服务类在 DEX 中不存在（残留声明）",
]


# ===========================================================================
# 7. 对外 API（任务要求的签名）
# ===========================================================================
async def start(probe: bool = True) -> dict[str, Any]:
    """请求出码。

    正常应返回:
        {ok, http_status, qr_png_bytes, qr_content, qr_id, expire_in, raw}

    现实：ilink 的出码请求只能由 libilink2.so 发（mars 长连接 + 设备签名），
    该 .so 不在任何可用安装包里 → 返回 NOT_IMPLEMENTED，并把可复现的证据一起给出。
    """
    t0 = time.time()
    probes = await probe_candidates() if probe else []
    result: dict[str, Any] = {
        "ok": False,
        "status": NOT_IMPLEMENTED,
        "http_status": None,
        "qr_png_bytes": None,
        "qr_content": None,          # 若能拿到，这里会是 IlinkGetLoginQrCodeResponse.path
        "qr_id": None,               # ilink 的响应里**没有** uuid/qr_id 字段（只有 path）
        "expire_in": None,           # 响应里**没有**过期时间字段（过期只体现为 status=4 Expired）
        "blocked_at": "transport:libilink2.so（native mars 长连接）",
        "why": [
            "AuthManager 构造时 loadLibrary(\"ilink2\")（AuthManager.smali:72-77），"
            "本 APK 无 libilink2.so",
            "getLoginQrCodeAsync 只是 ZIDL_LV(nativeHandle, cb, pbBytes)（AuthManager.smali:770），"
            "host/URL/签名全在 native",
            "ilink smali 目录内 0 个 http/https/域名常量",
        ],
        "excluded": EXCLUDED_CHANNELS,
        "probes": probes,
        "closest_response": _closest(probes),
        "codec_selftest": _selftest(),
        "request_pb_hex": encode_qrcode_request().hex(),
        "request_pb_len": len(encode_qrcode_request()),
        "message_schema": {"IlinkGetLoginQrCodeRequest": QRCODE_REQ,
                           "IlinkGetLoginQrCodeResponse": QRCODE_RESP},
        "elapsed_ms": int((time.time() - t0) * 1000),
        "evidence": {
            "apk": APK, "package": PKG, "version": VER,
            "dex": DEX_ILINK, "smali_root": SMALI,
            "native_lib_expected": NATIVE_LIB, "native_lib_present": NATIVE_LIB_PRESENT,
        },
    }
    return result


async def poll(qr_id: str | None = None, raw: bytes | None = None) -> dict[str, Any]:
    """轮询二维码状态。

    正常应返回:
        {state: pending|scanned|confirmed|expired, tokens: {...}, raw}

    * `raw` 传入 IlinkCheckLoginQrCodeResponse 的 protobuf 字节时，可以**真解码**出状态。
    * 否则返回 NOT_IMPLEMENTED（轮询同样只能由 native 发；且 checkLoginQrCodeAsync
      无入参 —— 二维码句柄保存在 SDK 单例里，不存在 qr_id 这种东西）。
    """
    if raw:
        decoded = decode_check_response(raw)
        return {
            "ok": True,
            "state": decoded.get("state"),
            "status_name": decoded.get("status_name"),
            "tokens": _tokens_from_check(decoded),
            "raw": decoded,
            "note": "从调用方提供的 IlinkCheckLoginQrCodeResponse 字节解出",
        }
    return {
        "ok": False,
        "state": "unknown",
        "status": NOT_IMPLEMENTED,
        "qr_id": qr_id,
        "blocked_at": "transport:libilink2.so（native mars 长连接）",
        "why": [
            "checkLoginQrCodeAsync(callback) **无请求参数**（AuthManager.smali:477-508），"
            "二维码句柄在 SDK 内部，没有 qr_id/uuid 可传",
            "状态枚举已知：0 NoScan / 1 Scanned / 2 Confirmed / 3 Canceled / 4 Expired"
            "（IlinkLoginQrCodeStatus.smali:143-248）",
        ],
        "state_map": QR_STATUS_TO_STATE,
        "poll_interval_s": POLL_INTERVAL_GUESS,
        "poll_interval_confirmed": POLL_INTERVAL_KNOWN,
        "tokens": {},
        "raw": None,
    }


# ===========================================================================
# 8. 内部工具
# ===========================================================================
def _tokens_from_check(decoded: dict[str, Any]) -> dict[str, Any]:
    """把 check 响应映射成任务要求的 tokens 结构（ilink 只能给出这几项）。"""
    return {
        "uin": decoded.get("uin"),
        "nick": decoded.get("nickname"),
        "avatar": decoded.get("avatar_url"),
        "business_confirm_resp_buffer_hex": (
            decoded["business_confirm_resp_buffer"].hex()
            if isinstance(decoded.get("business_confirm_resp_buffer"), (bytes, bytearray)) else None
        ),
        # 以下 ilink 不存在，必须业务侧再换：
        "access_token": None, "refresh_token": None, "openid": None,
        "vuserid": None, "vip": None,
    }


def _closest(probes: list[dict[str, Any]]) -> dict[str, Any]:
    """挑出“最接近成功”的响应：JSON 的 > 404/403 的 > 连不上的。"""
    best: dict[str, Any] = {"host": None, "why": "所有候选 host 均无可用 HTTP 响应"}
    for rec in probes:
        for key, val in rec.items():
            if key in ("host", "dns", "role"):
                continue
            if isinstance(val, dict) and str(val.get("content_type", "")).startswith("application/json"):
                return {"host": rec["host"], "role": rec.get("role"), "path": key, **val}
    for rec in probes:
        for key, val in rec.items():
            if isinstance(val, dict) and val.get("http_status") in (200, 404, 403):
                if rec.get("role") != "candidate":
                    best = {"host": rec["host"], "role": rec.get("role"), "path": key, **val}
    return best


def _selftest() -> dict[str, Any]:
    """字段号正确性的自证：编码 3 个典型消息并解回。"""
    try:
        req = encode_qrcode_request(0)
        resp = pb_encode(QRCODE_RESP, {"path": "https://example.invalid/qr?uuid=abc"})
        check = pb_encode(CHECK_RESP, {"status": 2, "uin": 123456789,
                                       "nickname": "nick", "avatar_url": "http://a/b.jpg"})
        decoded_check = decode_check_response(check)
        ok = (
            req == b"\x08\x00"
            and decode_qrcode_response(resp)["path"].startswith("https://")
            and decoded_check["state"] == "confirmed"
            and decoded_check["uin"] == 123456789
            and decoded_check["nickname"] == "nick"
        )
        return {"ok": ok, "req_hex": req.hex(), "check_hex": check.hex(),
                "decoded_check": {k: v for k, v in decoded_check.items()}}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def render_qr_png(content: str) -> bytes:
    """把二维码内容渲染成 PNG（ilink 只给内容串，不给图片）。"""
    import io

    import qrcode  # 本地环境已装

    img = qrcode.make(content)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# ===========================================================================
# 9. CLI（方便人工复核）
# ===========================================================================
async def _main() -> None:
    st = await start(probe=True)
    pb = {k: v for k, v in st.items() if k not in ("probes",)}
    print(json.dumps(pb, ensure_ascii=False, indent=2))
    print("\n---- probes ----")
    print(json.dumps(st["probes"], ensure_ascii=False, indent=1))
    print("\n---- manifest ----")
    print(json.dumps(scan_result_manifest(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(_main())
