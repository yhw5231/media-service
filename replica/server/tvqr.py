# -*- coding: utf-8 -*-
"""腾讯视频 TV 版「手机扫码登录电视」协议客户端（只做协议复刻，不做账号操作）。

本文件是从 APK `com.ktcp.csvideo` 17.9.0.2013 的 smali 反汇编里逐行还原出来的，
**每一个常量后面都标了出处（文件 → 方法 → 行区间）**，凡是没有把握的都写「未确认」。

一句话概括协议（详见 docs/10_TV扫码登录协议.md）：

    TV:  wsid = GenerateWSID(设备guid)                     # 长连接会话 id，扫码路由键
         scan_url = scanreport?code=KT_WEB_LOGIN_ALL...&guid=<wsid>&tvid=<设备guid>&...
         qr_png   = GET /i-tvbin/login/qrencode?size=150&url=<urlencode(scan_url)>&time=<ts>

    注意：上面这个 PNG 里编码的**不是** scan_url，而是服务端当场生成的短链
         https://tv.video.qq.com/trpc.key/fwd_pay/login_guide?key=<12位key>&guid=<wsid>
    （实测解图得到的，smali 里看不出来；加 ?normal=1 才会把 scan_url 原文画进二维码。）

    手机:  扫到短链 → 301 直接进 https://ktweb.gtimg.com/ktweb/login-guide.html?...&is_scan_push=1
           → H5 立刻 POST /i-tvbin/multiscreen/open_push
                  dst={type:"tv", id:<wsid>}
                  msgs[0].payload = base64({"msg":{"group":null,
                                                  "info":"{\\"ret\\":0,\\"event\\":1}",
                                                  "vuserid":0},
                                            "type":"scanreport"})
             event=1 → 已扫码；event=2 → 已确认，info 里换成完整账号票据

    TV:  event=1 → 界面提示「已扫码」
         event=2 → yt.a.o(info) 解析 AccountInfo → LoginLogic.onLoginInfo 落库

TV 收货有三条通道（代码里同时开，谁通用谁）：
    1) 云 WSS：wss://connect.play.ott.video.qq.com/tv/web-channel/web-set/connect
       （TvInfo{guid=<wsid>}，category="tv_web"）
    2) HTTP 长轮询：/i-tvbin/multiscreen/polling/pull?category=tv_web&dev_type=tv
                    &dev_id=<wsid>&ack_seq=<上一条 recv_seq + 1>
    3) 局域网 WS：LANMessageBroker（local_ip / local_port / login_key），同网段加速用

本模块实现 (1) 云 WSS（`TvLoginSession`，实测已跑通）与 (2) HTTP 长轮询两条收货路径；
(3) 局域网 WS 只给出抓到的参数，未实现。
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import time
import uuid
from typing import Any

import httpx

from . import upstream

# ---------------------------------------------------------------------------
# 一、主机与路径
# ---------------------------------------------------------------------------

#: 正式环境域名。来源：smalitv5/com/tencent/qqlivetv/utils/LoginQRCodeLoader.smali
#:   -> i()  : isDebugVersion() ? "test.tv.video.qq.com" : "tv.video.qq.com"
#: 测试环境把 HOST 换成 https://test.tv.video.qq.com 即可（同一套参数）。
HOST = "https://tv.video.qq.com"
HOST_DEBUG = "https://test.tv.video.qq.com"

#: 出码。来源：LoginQRCodeLoader.smali -> <clinit> 字段 e
#:   getAPPRequestType() + GlobalCompileConfig.getVideoDomain() + "/i-tvbin/login/qrencode?size=150"
#: getAPPRequestType() = "https://" 或 "http://"（smalitv1/.../HttpHelper.smali -> getAPPRequestType，
#:   读配置项 is_use_https，默认 "1"）；getVideoDomain() 与 i() 的域名一致。
PATH_QRENCODE = "/i-tvbin/login/qrencode"

#: 扫码上报页（这段 URL 就是二维码里真正编码的内容）。
#: 来源：LoginQRCodeLoader.smali -> <clinit> 字段 d = getAPPRequestType() + i()
#:        + "/i-tvbin/login/scanreport?code=KT_WEB_LOGIN_ALL&msgtype=3&logintype=1&protocol=https&rootdomain="
PATH_SCANREPORT = "/i-tvbin/login/scanreport"
SCANREPORT_QUERY = (
    "code=KT_WEB_LOGIN_ALL&msgtype=3&logintype=1&protocol=https&rootdomain="
)

#: 生成 wsid（长连接会话 id）。来源：smalitv1/nb/a.smali -> <clinit> 字段 U1 =
#:   getCGIPrefix() + "/trpc.kt_st_multiscreen.uuid.UUID/GenerateWSID?"
#: 调用方：smalitv2/com/ktcp/video/activity/login/h.smali -> makeRequestUrl()
#:   ".../GenerateWSID?" + "guid=" + DeviceHelper.getGUID() + "batch_size=3"
#: 响应：{"result":{"code":0,"msg":"ok"},"wsids":["<uuid4>",...]}
#:   字段名来自 h$a.smali / h$b.smali 的 @SerializedName("result"/"wsids", "code"/"msg")
PATH_GENERATE_WSID = "/trpc.kt_st_multiscreen.uuid.UUID/GenerateWSID"

#: 登录结果长轮询。来源：smalitv2/com/ktcp/video/activity/login/y.smali -> makeRequestUrl()
#:   getCGIPrefix() + "/i-tvbin/multiscreen/polling/pull?"
#:   + "category=tv_web&dev_type=tv" + "&dev_id=" + <wsid> + "&ack_seq=" + <seq+1>
PATH_POLL = "/i-tvbin/multiscreen/polling/pull"

#: 手机端把消息推给电视。来源不是 smali，而是电视端所连 H5 的线上 JS
#:   https://ktweb.gtimg.com/ktweb/publish/login-guide/v10031_31/assets/index-legacy-COR7hvWu.js
#: 函数体：n = "//"+host+"/i-tvbin/multiscreen/open_push?_t="+Date.now()
#: 对应 smali 的 DTO：smalitv5/.../pushmsg/PushContent.smali{msg,type} + PushMessage.smali{group,info,vuserid}
#:   + ScanInfo.smali{errmsg,ret,event}
PATH_OPEN_PUSH = "/i-tvbin/multiscreen/open_push"

#: 云 WSS（TV 收消息的主通道）。来源：smalitv2/com/ktcp/video/projection/x.smali -> j()
#:   配置项 PROJECTION_LONGPOLL 默认 "connect.play.ott.video.qq.com"
#: 连接路径：smalitv2/com/ktcp/video/activity/login/f0.smali -> a(...) 内
#:   ConnectParam.Builder.wssCgiPath("/tv/web-channel/web-set/connect")、category("tv_web")
WSS_HOST = "connect.play.ott.video.qq.com"
WSS_PATH = "/tv/web-channel/web-set/connect"

#: 局域网 WS 的登录结果推送（同网段加速）。来源：smalitv2/.../login/d0.smali
#:   a() -> LANMessageBroker.getServerLocalPort()      => local_port
#:   d() -> LANMessageBroker.getServerLocalHost()      => local_ip
#:   b() -> 上一次 openSession("session_refresh") 的会话 id => login_key
PATH_LAN_SESSION = "session_refresh"

#: 票据续期/上报（与扫码流程无强耦合，仅记录）。来源：smalitv4/qt/b.smali -> makeRequestUrl()
PATH_AUTHREFRESH = "/i-tvbin/login/authrefresh"

#: 短链跳转。**实测发现，不是从 smali 读出来的**：
#:   /i-tvbin/login/qrencode?size=150&url=<scanreport...>&time=<ts> 并不会把 url 直接画成二维码，
#:   它先在服务端把 url 换成 tiny key，然后二维码里编码的是：
#:       https://tv.video.qq.com/trpc.key/fwd_pay/login_guide?key=<12位key>&guid=<wsid>
#:   解析该短链：301 → https://ktweb.gtimg.com/ktweb/login-guide.html?...&is_scan_push=1
#:   （比 raw 模式少跳一次 /ktweb/pay/phone/scan，并且带 is_scan_push=1 告诉 H5「立刻上报扫码」）
PATH_TRPC_KEY = "/trpc.key/fwd_pay/login_guide"

#: tiny_key 兜底出码链路。来源：LoginQRCodeLoader.smali <clinit> 字段 f =
#:   getAPPRequestType() + getVideoDomain() + "/i-tvbin/tiny_key/forward/"
#: 另有 smalitv4/.../model/cloud/c.smali 里的 get_tiny_key、qrcode/{id}
TINY_KEY_GET = "/i-tvbin/tiny_key/get_tiny_key"
TINY_KEY_QRCODE = "/i-tvbin/tiny_key/qrcode/"      # + key  → 直接返回 256x256 PNG
TINY_KEY_FORWARD = "/i-tvbin/tiny_key/forward/"    # + key  → 301 跳转，用于本地生成二维码

# ---------------------------------------------------------------------------
# 二、固定参数
# ---------------------------------------------------------------------------

#: 业务号。硬编码在 LoginQRCodeLoader.smali -> o() 第 9 行："&bid=41002"
BID = "41002"

#: 客户端版本。来源：LoginQRCodeLoader.smali -> o() 第 8 行 AppUtils.getAppVersion()
#: （= getAppVersionName()，见 smalitv1/.../util/AppUtils.smali:422）
APP_VER = "17.9.0.2013"

#: 渠道号。来自 APK 内 assets/channel.ini 的 "CHANNEL=16185"，
#: 对应 QUA 里的 CHID（smalitv4/.../devtype/k.smali -> i(Z) 第 13 行 "&CHID="）。
CHID = "16185"

#: 二维码尺寸参数。LoginQRCodeLoader.smali <clinit>：qrencode?size=150
#: 注意：服务端实际返回的是 256x256 的 PNG，size 只影响服务端渲染选择（未确认其语义）。
QR_SIZE = 150

#: LoginQRCodeLoader.smali -> o() 第 18 行：字符串常量 "&defright=1&iot_sn=&iot_pid=&iot_token="
DEFRIGHT = "1"

#: 两个服务端下发的配置项默认值。LoginQRCodeLoader.smali -> o() 第 1、2 行：
#:   MmkvUtils.getString("web_cfg_kt_boss_channel", "tx_snm")
#:   MmkvUtils.getString("web_cfg_kt_login_support", "qq,wx,ph")
KT_BOSS_CHANNEL = "tx_snm"
KT_LOGIN_SUPPORT = "qq,wx,ph"

#: 登录会话类型。d0.c() 里 event==2 走 v0.c(json, from, false) → d(...,false,false,false) → "0"
#: （"1"/"5"/"4" 是其它登录场景的 from 标记，见 v0.smali -> d() 第 2~3 行）
LOGIN_FROM_QR = "0"

#: 长轮询里 msgs[].msg.type 必须是这个值，否则 TV 直接丢弃。
#: 来源：y.smali -> parse() 第 20 行 equals("scanreport")；d0$d.smali -> businessTypes() 返回 ["scanreport"]
PUSH_TYPE_SCANREPORT = "scanreport"

#: 推送事件码。来源：d0.smali -> c(String,int,String) 第 3~6 行：
#:   event==1 → 置 p=true（k() 即 isScanQrcode=true）+ post(ah/b3)
#:   event==2 → 停轮询定时器 + v0.c(json, mFrom, false)（真正解析账号）+ post(ah/c2)
EVENT_SCANNED = 1
EVENT_CONFIRMED = 2

#: 客户端侧二维码展示时长。**未确认**：TV 端没有硬编码，改为由配置下发；
#: 屏上倒计时通常是 180s，这里只用于本地判定 expired，不影响服务端行为。
DEFAULT_QR_TTL = 180.0

# ---------------------------------------------------------------------------
# 三、请求头
# ---------------------------------------------------------------------------

#: TV 端的 UA。**未确认精确值**：Glide/OkHttp 用的是系统 WebView UA，
#: 客户端真实机型各不相同；服务端对 /i-tvbin/login/qrencode 不校验 UA（实测换 UA 仍返回 PNG）。
#: 下面这串是 Android TV WebView 的典型形态，保持「像电视」即可。
UA_TV = (
    "Mozilla/5.0 (Linux; Android 9; BRAVIA 4K GB Build/PTT1.190515.001.S52) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/62.0.3202.94 TV Safari/537.36"
)

#: 注意：qrencode / scanreport 这两个请求在 smali 里走的是 Glide 的 RequestManager.load(url)
#: （LoginQRCodeLoader.smali -> g() 第 3 行），**没有任何自定义 header**，也没有 q-guid。
#: 下面只是体积最小、最稳的一组。
HEADERS_QR = {
    "User-Agent": UA_TV,
    "Accept": "image/png,image/*,*/*",
}

#: 长轮询 header（未确认，TV 走 ITVNetworkService，会补 Q-UA/Q-GUID 等；实测不加也能拿到 200）
HEADERS_POLL = {
    "User-Agent": UA_TV,
    "Accept": "application/json",
}

#: open_push 的鉴权头 —— 这三个是「固定值」，不是用户凭据，
#: 直接抄自线上 H5：r={"OTT-Identity":"tv_web_login","OTT-Password":"tv_web_login",
#:                    "OTT-Asset":"multiscreen:tv_web.push"}
HEADERS_PUSH = {
    "User-Agent": UA_TV,
    "Content-Type": "application/json",
    "OTT-Identity": "tv_web_login",
    "OTT-Password": "tv_web_login",
    "OTT-Asset": "multiscreen:tv_web.push",
}

# ---------------------------------------------------------------------------
# 四、小工具
# ---------------------------------------------------------------------------

#: Java URLEncoder.encode(s, "UTF-8") 的保留字符集合。
#: 来源：LoginQRCodeLoader.smali 里所有拼接都用 l2.i0(s, "")，
#: 而 smalitv1/com/tencent/qqlivetv/utils/l2.smali:9717 的 i0() 就是 URLEncoder.encode(s,"UTF-8")。
#: 与 urllib.parse.quote_plus 的差别：Java 不转义 '*'，且会转义 '~'。
_JAVA_SAFE = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.*")


def urlencode_java(text: str) -> str:
    """等价于 Java ``URLEncoder.encode(text, "UTF-8")``（空格→'+'）。"""
    out = []
    for ch in text:
        if ch in _JAVA_SAFE:
            out.append(ch)
        elif ch == " ":
            out.append("+")
        else:
            out.extend("%%%02X" % b for b in ch.encode("utf-8"))
    return "".join(out)


def new_device_guid() -> str:
    """设备 guid：32 位小写 hex（UUID 去掉减号）。

    来源：smalitv1/com/ktcp/local/DeviceIdentity.smali 第 42~54 行 ——
    UUID.randomUUID().toString().replace("-", "")。
    真实 TV 上这个值持久化在 SharedPreferences("guid")，见 DeviceHelper.getGUID()。
    """
    return uuid.uuid4().hex


def build_qua(device_guid: str, *, pt: str = "10") -> str:
    """拼 QUA 串（未编码）。

    模板来源：smalitv4/com/tencent/qqlivetv/modules/ott/devtype/k.smali -> i(Z)，
    按出现顺序逐段抄下来：
        QV=1 &PR= &PT= &CHID= &RL= &VN= &VN_CODE= &VN_BUILD=
        &SV= &SI= &MD= &DV= &BD= &DE= &MF= [&TVKPlatform=]
        &HOST_VN= &HOST_VC= &HOST_VB= &HOST_API=
    其中 PR 恒为 "VIDEO"（同文件 i() 第 12 行、以及 TvTicketTool.smali:733 都是字面量 "VIDEO"）；
    PT/CHID 来自服务端配置项 "PT"/"PR"（DeviceHelper.getPr()/getPt()）—— **PT 的真实取值未确认**，
    这里给 "10"；CHID 取 assets/channel.ini 的 16185。

    调用点：LoginQRCodeLoader.smali -> o() 第 6 行 qua_info = getTvAppQua(true)，
    即 getTvAppQua(Z) → ITVDevTypeService.getQua(true) → 返回 **未编码**串，
    所以拼进 URL 时还要再 URLEncoder 一次（本模块由调用方做）。
    """
    rl = "1920x1080"
    vn_build = "0"                     # k.smali: 版本号第 4 段，没有就填 "0"
    return (
        "QV=1&PR=VIDEO&PT={pt}&CHID={chid}"
        "&RL={rl}&VN={vn}&VN_CODE=2013&VN_BUILD={build}"
        "&SV=Android9&SI=28&MD=bravia&DV=bravia&BD=bravia&DE=bravia&MF=Sony"
        "&TVKPlatform=1"
        "&HOST_VN={vn}&HOST_VC=2013&HOST_VB={build}&HOST_API=1"
    ).format(pt=pt, chid=CHID, rl=urlencode_java(rl), vn=APP_VER,
             build=vn_build)


def _strip_png(raw: bytes) -> bytes:
    """砍掉 PNG 之后的尾巴。

    实测 ``/i-tvbin/login/qrencode`` 的响应是 **PNG 二进制再拼一个 "{}"**，
    Content-Type 还谎报成 application/json（见 docs/10 的实测样例）。
    Glide 的 PNG 解码器读到 IEND 就停，所以客户端一直没发现这个尾巴。
    """
    idx = raw.find(b"IEND")
    if idx >= 0 and idx + 8 <= len(raw):
        return raw[: idx + 8]
    return raw


def _looks_like_png(raw: bytes) -> bool:
    return raw[:8] == b"\x89PNG\r\n\x1a\n"


# ---------------------------------------------------------------------------
# 五、客户端
# ---------------------------------------------------------------------------

#: tv_qr_id → {scan_url, created_at, ttl, ack_seq, state, last}
_SESSIONS: dict[str, dict[str, Any]] = {}


def _device_state_path() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(os.path.dirname(here), "data", "tvqr_device.json")


def load_device_guid() -> str:
    """读（或造一个并落盘）本机的设备 guid，保证多次出码用同一个身份。"""
    override = os.environ.get("TVQR_GUID", "").strip()
    if override:
        return override
    path = _device_state_path()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            guid = (json.load(fh) or {}).get("guid") or ""
        if guid:
            return guid
    except Exception:  # noqa: BLE001 - 没有状态文件是正常情况
        pass
    guid = new_device_guid()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"guid": guid, "created_at": int(time.time())}, fh)
    except Exception:  # noqa: BLE001 - 只读环境不落盘也能用
        pass
    return guid


async def _server_time_ms(client: httpx.AsyncClient) -> int:
    """服务端校准时间（毫秒）。

    来源：LoginQRCodeLoader.smali -> b() → TimeAlignManager.getCurrentTimeSync()。
    TV 端不用本机时钟，而用时间对齐服务校准后的时间，`ftime` / `time` 都取它。
    这里退化成「用响应头 Date 校正本地时钟」，够用（实测服务端不看这两个值）。
    """
    try:
        r = await client.head(HOST + "/", headers=HEADERS_QR)
        date = r.headers.get("date", "")
        if date:
            from email.utils import parsedate_to_datetime

            server = parsedate_to_datetime(date).timestamp()
            return int(server * 1000)
    except Exception:  # noqa: BLE001
        pass
    return int(time.time() * 1000)


async def generate_wsid(client: httpx.AsyncClient, device_guid: str) -> str:
    """取一个 wsid（= 扫码路由键 / 长轮询的 dev_id）。

    真实 TV 会预取 3 个（batch_size=3，见 h.smali），用光了再取；
    列表空时 WebSocketIdProvider.a() 退化成 ``guid + "_" + 当前毫秒``
    （smalitv5/.../pay/WebSocketIdProvider.smali -> c()）。
    """
    try:
        r = await client.get(
            HOST + PATH_GENERATE_WSID,
            params={"guid": device_guid, "batch_size": 3},
            headers=HEADERS_POLL,
        )
        data = r.json()
        wsids = data.get("wsids") or []
        if wsids:
            return str(wsids[0])
    except Exception:  # noqa: BLE001
        pass
    return "%s_%d" % (device_guid, int(time.time() * 1000))


def build_scan_url(
    wsid: str,
    *,
    device_guid: str,
    now_ms: int,
    from_="",
    source1: str = "",
    source2: str = "",
    ptag: str = "",
    ab_ext_str: str = "",
    cid: str = "",
    appid: str = "",
    local_ip: str = "",
    local_port: int = 0,
    login_key: str = "",
    tvskey: str = "",
    last_login: dict | None = None,
) -> str:
    """拼出「二维码里真正编码的那个 URL」。

    逐行复刻 LoginQRCodeLoader.smali -> o(String guid, QrCodeViewInfo info)
    （行 714~1041），参数顺序与原实现完全一致：

        d = https:// + tv.video.qq.com + /i-tvbin/login/scanreport?code=KT_WEB_LOGIN_ALL
            &msgtype=3&logintype=1&protocol=https&rootdomain=
        + <host>                     (行 743~747  再拼一次域名)
        &guid=     <wsid>            (行 749~754  ← 调用方 cf/a3.smali:96 传来的是 wsid!)
        &qua_info= <urlencode(QUA)>  (行 756~767  getTvAppQua(true))
        &tvid=     <device guid>     (行 769~778  DeviceHelper.getGUID())
        &appver=   <versionName>     (行 780~789)
        &bid=41002                   (行 791~794  字面量)
        &from= &source1= &source2= &ptag= &ab_ext_str=   (行 796~839  QrCodeViewInfo)
        &appid=    <已登录 appid>     (行 841~858  UserAccountInfoServer.getAppId())
        &cid=                        (行 860~867)
        &ftime=    <校准毫秒>         (行 869~878)
        &defright=1&iot_sn=&iot_pid=&iot_token=          (行 880~883 字面量)
        &kt_boss_channel=tx_snm      (行 885~889)
        &kt_login_support=qq,wx,ph   (行 891~896)
        &client_ip=                  (行 898~915  zd/x.a(false) → cfg/get_cfg 下发)
        [&local_ip= &local_port= &login_key= &tvskey=]   (行 917~1001，仅当有 LAN 会话)
        [&last_kt_login= ... &last_nba_end_time=]        (行 1005 → h()，行 324~522)

    关键点（容易踩坑）：``&guid=`` 里放的是 **wsid**，不是设备 guid；
    设备 guid 放在 ``&tvid=``。证据：smalitv1/cf/a3.smali -> C0() 第 96 行取
    ``e0.d(uniqueKey)``（= d0.i() = wsid）并打印 "loadQrCode wsid="，第 173 行把它
    当作第一个实参传给 D0 → LoginQRCodeLoader.p() → o(p0=...)。
    这也正好解释了手机端 open_push 的 ``dst.id = t.guid`` 为什么能路由到 TV 的 wsid。
    """
    parts = [
        HOST + PATH_SCANREPORT + "?" + SCANREPORT_QUERY + HOST.split("://", 1)[1],
        "&guid=" + wsid,
        "&qua_info=" + urlencode_java(build_qua(device_guid)),
        "&tvid=" + device_guid,
        "&appver=" + APP_VER,
        "&bid=" + BID,
        "&from=" + from_,
        "&source1=" + source1,
        "&source2=" + source2,
        "&ptag=" + ptag,
        "&ab_ext_str=" + ab_ext_str,
        "&appid=" + appid,
        "&cid=" + cid,
        "&ftime=%d" % now_ms,
        "&defright=" + DEFRIGHT + "&iot_sn=&iot_pid=&iot_token=",
        "&kt_boss_channel=" + KT_BOSS_CHANNEL,
        "&kt_login_support=" + KT_LOGIN_SUPPORT,
        "&client_ip=",
    ]
    if local_ip and local_port > 0 and login_key:
        # 行 917~1001：只有 e0.c(uniqueKey) 拿到 LAN 会话时才追加这四段
        parts.append("&local_ip=" + urlencode_java(local_ip))
        parts.append("&local_port=%d" % local_port)
        parts.append("&login_key=" + urlencode_java(urlencode_java(login_key)))
        parts.append("&tvskey=" + tvskey)
    if last_login:
        # 行 1005 / h()：把上一次登录的票据也带上（服务端用来做「同账号免确认」等）
        for key, field in (
            ("last_kt_login", "kt_login"),
            ("last_kt_nick_name", "nick_name"),
            ("last_appid", "appid"),
            ("last_openid", "openid"),
            ("last_access_token", "access_token"),
            ("last_vuserid", "vuserid"),
            ("last_vusession", "vusession"),
        ):
            val = str(last_login.get(field) or "")
            if key == "last_kt_nick_name":
                val = urlencode_java(urlencode_java(val))   # h() 里 encode 了两次
            parts.append("&%s=%s" % (key, val))
        for key in ("last_svip_end_time", "last_snba_end_time", "last_nba_end_time"):
            parts.append("&%s=%d" % (key, int(last_login.get(key) or 0)))
    return "".join(parts)


def build_qrencode_url(scan_url: str, *, now_ms: int, size: int = QR_SIZE) -> str:
    """拼出向服务端要 PNG 的 URL（短链模式）。

    复刻 LoginQRCodeLoader.smali -> c(String url)（行 158~218）：
        e + "&url=" + URLEncoder(url) + "&time=" + b()

    也就是说：**出码接口只是「把这段 URL 画成二维码」的渲染服务**，
    真正的登录参数全在 ``url=`` 里；``time=`` 是时间对齐后的毫秒时间戳。

    实测补充（重要，smali 里看不出来）：这个模式返回的 PNG 里编码的**不是** scan_url，
    而是服务端生成的短链 ``/trpc.key/fwd_pay/login_guide?key=<key>&guid=<wsid>``。
    见 :func:`create_qr` 的 ``qr_content`` 字段与 docs/10 §4.3。
    """
    return "%s%s?size=%d&url=%s&time=%d" % (
        HOST, PATH_QRENCODE, size, urlencode_java(scan_url), now_ms)


def build_qrencode_url_raw(scan_url: str) -> str:
    """``?normal=1`` 模式：二维码里直接编码 scan_url 原文（不做短链）。

    来源：smalitv5/com/tencent/qqlivetv/utils/v0.smali -> a(String)（行 45~93），
    常量 ``a`` = "/i-tvbin/login/qrencode?normal=1"，只拼 ``&url=``，**没有 time**。
    注意 smali 里 v0.a() 的调用名叫 createFollowQrCodeUrl（"关注二维码"），
    但实测它对任意 url 都只是原文渲染，可以用来拿到「扫出来就是原文」的码。
    """
    return "%s%s?normal=1&url=%s" % (HOST, PATH_QRENCODE, urlencode_java(scan_url))


def build_follow_qr_url(target_url: str) -> str:
    """兼容旧名，等价于 :func:`build_qrencode_url_raw`。"""
    return build_qrencode_url_raw(target_url)


def decode_qr_png(png_bytes: bytes) -> str:
    """把 PNG 解回二维码内容（尽力而为）。

    为什么需要它：``size=150`` 模式的二维码内容是服务端现生成的短链，
    客户端拿不到（响应里只有 PNG），只能解图。
    依赖 OpenCV（可选）；没装就返回 "" —— 不影响出码，只是少一个字段。
    """
    try:
        import cv2  # type: ignore
        import numpy as np  # type: ignore
    except Exception:  # noqa: BLE001
        return ""
    try:
        arr = np.frombuffer(png_bytes, np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_GRAYSCALE)
        if img is None:
            return ""
        det = cv2.QRCodeDetector()
        for scale in (1, 2, 3, 4, 6, 8):
            big = cv2.resize(img, None, fx=scale, fy=scale,
                             interpolation=cv2.INTER_NEAREST)
            big = cv2.copyMakeBorder(big, 40, 40, 40, 40,
                                     cv2.BORDER_CONSTANT, value=255)
            val, _, _ = det.detectAndDecode(big)
            if val:
                return val
    except Exception:  # noqa: BLE001
        pass
    return ""


def parse_short_url(short_url: str) -> dict[str, str]:
    """从短链里取出 key 与 guid（= wsid）。"""
    from urllib.parse import parse_qs, urlparse

    q = parse_qs(urlparse(short_url).query)
    return {"key": (q.get("key") or [""])[0], "guid": (q.get("guid") or [""])[0]}



async def create_qr(
    *,
    device_guid: str | None = None,
    timeout: float = 20.0,
    last_login: dict | None = None,
    ttl: float = DEFAULT_QR_TTL,
    mode: str = "short",
    decode: bool = True,
    wsid: str | None = None,
) -> dict[str, Any]:
    """出码：向腾讯要一张真实的登录二维码 PNG。

    ``mode``:
      * ``"short"``（默认，= LoginQRCodeLoader.c() 的 ``?size=150&url=&time=``）
        服务端会把 scan_url 折成短链 ``/trpc.key/fwd_pay/login_guide?key=..&guid=..``
        再画进二维码；手机扫到后 301 直接进 H5，少一跳，且带 ``is_scan_push=1``。
      * ``"raw"``（= v0.a() 的 ``?normal=1&url=``）
        二维码内容就是 scan_url 原文，手机扫到后走
        ``/ktweb/pay/phone/scan`` → ``login_guide`` → ktweb H5。

    ``wsid``: 复用已有的长连接会话 id（:class:`TvLoginSession` 用）。
    不传则内部调 GenerateWSID 现取一个。**出码与 WSS 必须用同一个 wsid**，
    因为手机 ``open_push`` 的 ``dst.id`` 就是二维码 URL 里 ``&guid=`` 那个值。

    返回::

        {
          "ok": bool,
          "http_status": int,
          "mode": "short" | "raw",
          "qr_png_bytes": bytes,        # 可直接落盘成 .png（已切掉尾部的 "{}"）
          "qr_url": str,               # 出码接口 URL（Glide 加载的那个）
          "qr_content": str,           # 二维码里真正编码的内容（解图得到，可能为 ""）
          "short_key": str,            # 短链里的 key（仅 short 模式且解图成功）
          "scan_url": str,             # 我们提交给渲染服务的长 URL
          "tv_qr_id": str,             # = wsid，轮询用的 dev_id / 手机 push 的 dst.id
          "login_key": str,            # LAN 会话 id，本实现不建 LAN 会话，恒为 ""
          "expire_at": float,          # 本地推算的过期时刻（epoch 秒）
          "raw": {"generate_wsid": ..., "qrencode": {...}},
        }
    """
    guid = device_guid or load_device_guid()
    async with upstream.async_client(timeout=timeout, follow_redirects=True) as client:
        now_ms = await _server_time_ms(client)
        wsid = wsid or await generate_wsid(client, guid)
        scan_url = build_scan_url(wsid, device_guid=guid, now_ms=now_ms,
                                  last_login=last_login)
        if mode == "raw":
            qr_url = build_qrencode_url_raw(scan_url)
        else:
            mode = "short"
            qr_url = build_qrencode_url(scan_url, now_ms=now_ms)

        out: dict[str, Any] = {
            "ok": False,
            "http_status": 0,
            "mode": mode,
            "qr_png_bytes": b"",
            "qr_url": qr_url,
            "qr_content": "",
            "short_key": "",
            "scan_url": scan_url,
            "tv_qr_id": wsid,
            "login_key": "",
            "expire_at": time.time() + ttl,
            "raw": {"generate_wsid": wsid, "qrencode": {}},
        }
        try:
            r = await client.get(qr_url, headers=HEADERS_QR)
        except Exception as exc:  # noqa: BLE001
            out["error"] = "qrencode 请求失败: %r" % (exc,)
            return out

        png = _strip_png(r.content)
        out["http_status"] = r.status_code
        out["raw"]["qrencode"] = {
            "content_type": r.headers.get("content-type", ""),
            "content_length": len(r.content),
            "png_length": len(png),
            "is_png": _looks_like_png(png),
            "q_ret": r.headers.get("q-ret", ""),
            "tail": r.content[-4:].decode("latin-1"),
        }
        if r.status_code == 200 and _looks_like_png(png):
            out["ok"] = True
            out["qr_png_bytes"] = png
            if decode:
                content = decode_qr_png(png)
                out["qr_content"] = content
                if content:
                    parsed = parse_short_url(content)
                    out["short_key"] = parsed["key"]
                    out["raw"]["qrencode"]["qr_content"] = content
        else:
            # 出错时服务端会直接吐 JSON/HTML
            out["error"] = (r.text or "")[:300] or ("HTTP %d" % r.status_code)

    _SESSIONS[wsid] = {
        "scan_url": scan_url,
        "created_at": time.time(),
        "ttl": ttl,
        "ack_seq": 0,
        "state": "pending",
        "device_guid": guid,
    }
    return out


# ---------------------------------------------------------------------------
# 六、登录结果轮询
# ---------------------------------------------------------------------------

def _vip_expires(vip_infos: Any) -> dict[str, int]:
    """从 ``vip_infos`` 里挑出视频与体育会员各自的到期时间（epoch 秒）。

    字段来源：smalitv4/yt/b.smali -> e(JSONObject)（行 513~639），
    每个元素形如 ``{"isVip":true,"vip_bid":<int>,"start":<int>,"end":<int>,
    "isOpended":..,"start_s":..,"end_s":..,"isBasic":..,"bidtype":<int>,
    "isRenewal":..,"highlight":..,"show_end_s":..,"privilege_text":..}``。

    匹配规则来源：LoginQRCodeLoader.smali -> k(VipInfo, VipType)（行 607~673）+
    LoginQRCodeLoader$VipType.smali（b=SVIP, c=SNBA, d=NBA）：
        SVIP ← bidtype == 0x378 (888)
        SNBA ← vip_bid == 0xbbb (3003)
        NBA  ← vip_bid == 0xbba (3002)
    对应 h() 里的 last_svip_end_time / last_snba_end_time / last_nba_end_time。
    """
    out = {"vip": 0, "svip": 0, "snba": 0, "nba": 0}
    rows = vip_infos
    if isinstance(rows, str):
        try:
            rows = json.loads(rows)
        except Exception:  # noqa: BLE001
            rows = []
    if not isinstance(rows, list):
        return out
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            bid = int(row.get("vip_bid") or 0)
            bidtype = int(row.get("bidtype") or 0)
            end = int(row.get("end") or 0)
        except (TypeError, ValueError, OverflowError):
            continue
        if bidtype == 0x378:
            key = "svip"
        elif bid == 0xBBB:
            key = "snba"
        elif bid == 0xBBA:
            key = "nba"
        elif row.get("isBasic") in (True, "1", "true"):
            key = "vip"
        else:
            continue
        if end == 1 or (out[key] != 1 and end > out[key]):
            out[key] = end
    return out


def parse_account_info(info: Any) -> dict[str, Any]:
    """把推送里的 ``info`` 解析成统一票据字段。

    字段映射逐条对应 smalitv4/yt/a.smali -> o(JSONObject)（行 1610~2009）：
        nick          → AccountInfo.nick        （URLDecoder 一次）
        kt_nick_name  → AccountInfo.kt_nick_name（URLDecoder 一次）
        face          → AccountInfo.logo        （头像）
        kt_login      → AccountInfo.kt_login    （登录方式：qq/wx/ph）
        main_login    → AccountInfo.main_login
        vuserid       → AccountInfo.vuserid     （腾讯视频会员体系用户 id）
        vusession     → AccountInfo.vusession   （会话密钥，播放鉴权用）
        openid        → AccountInfo.open_id
        access_token  → AccountInfo.access_token（同时算 md5 存 AccountInfo.md5）
        kt_userid     → AccountInfo.kt_userid
        appid         → AccountInfo.appid
        vip_infos     → AccountInfo.vip_infos   （JSON 数组字符串）
        video_token_type / caller_id / role / p_vuserid / role_name / extend_field
    另有 ``is_acc_switch``（v0.smali -> d() 第 2~3 行）表示是否走账号切换。

    注意：refresh_token **不在** 这个 JSON 里；TV 端从不落 refresh_token，
    续期走 /i-tvbin/login/authrefresh（见模块顶部说明），所以这里恒为 ""。
    uin 也未在 o() 中出现，这里用 kt_userid 兜底并标注未确认。
    """
    from urllib.parse import unquote_plus

    if isinstance(info, str):
        try:
            info = json.loads(info)
        except Exception:  # noqa: BLE001
            return {}
    if not isinstance(info, dict):
        return {}

    def _dec(key: str) -> str:
        val = info.get(key)
        if not isinstance(val, str):
            return "" if val in (None, "") else str(val)
        try:
            return unquote_plus(val)
        except Exception:  # noqa: BLE001
            return val

    vip = _vip_expires(info.get("vip_infos"))
    return {
        "access_token": info.get("access_token") or "",
        "refresh_token": "",                       # 未确认：TV 端不承载 refresh_token
        "vuserid": str(info.get("vuserid") or ""),
        "vusession": info.get("vusession") or "",
        "openid": info.get("openid") or "",
        "appid": info.get("appid") or "",
        "uin": str(info.get("kt_userid") or info.get("vuserid") or ""),  # 未确认
        "nick": _dec("nick") or _dec("kt_nick_name"),
        "kt_nick_name": _dec("kt_nick_name"),
        "kt_login": info.get("kt_login") or "",
        "main_login": info.get("main_login") or "",
        "kt_userid": str(info.get("kt_userid") or ""),
        "avatar": info.get("face") or "",
        "vip_expire": vip,
        "vip_infos": info.get("vip_infos") or "",
        "video_token_type": info.get("video_token_type") or "",
        "caller_id": info.get("caller_id") or "",
        "role": info.get("role") or "",
        "role_name": info.get("role_name") or "",
        "p_vuserid": info.get("p_vuserid") or "",
        "extend_field": info.get("extend_field") or "",
        "is_acc_switch": bool(info.get("is_acc_switch") or False),
    }


def parse_poll_payload(data: dict[str, Any]) -> dict[str, Any]:
    """解析长轮询响应。

    响应结构来源：smalitv2/com/ktcp/video/activity/login/y.smali -> parse(String)
    （行 148~482），逐层读取：

        {
          "result": {"code": 0},          # 行 204~250：没有 result 或没有 code 直接丢弃
          "delay": 10000,                 # 行 264~271 → k.e(delay)，下一次轮询间隔(ms)
          "msgs": [                       # 行 274~281：空数组 => 什么都没发生
            {
              "category": "tv_web",       # 行 310~325：必须等于 "tv_web"
              "type": "msg",              # 行 329~339：必须等于 "msg"
              "recv_seq": 123,            # 行 389~399 → 供下次 ack_seq 用
              "msg": {
                "type": "scanreport",     # 行 347~358：必须等于 "scanreport"
                "msg": {"info": "<JSON 字符串>"}   # 行 367~383
              }
            }
          ]
        }

    然后 ``info`` 被 new JSONObject(info) 再解析一次、塞进 ``recv_seq``，
    并要求 ``ret == 0``（行 409~421）才算有效事件。
    """
    result = (data or {}).get("result") or {}
    code = result.get("code")
    out: dict[str, Any] = {
        "ok": code == 0,
        "code": code,
        "msg": result.get("msg", ""),
        "delay_ms": int(data.get("delay") or 0) if isinstance(data, dict) else 0,
        "events": [],
    }
    if code != 0:
        return out

    for item in (data.get("msgs") or []):
        if not isinstance(item, dict):
            continue
        if item.get("category") != "tv_web":        # y.smali 行 310~325
            continue
        if item.get("type") != "msg":               # y.smali 行 329~339
            continue
        inner = item.get("msg") or {}
        if not isinstance(inner, dict):
            continue
        if inner.get("type") != PUSH_TYPE_SCANREPORT:   # y.smali 行 347~358
            continue
        body = inner.get("msg") or {}
        info_raw = body.get("info") if isinstance(body, dict) else None
        if not info_raw:
            continue
        try:
            info = json.loads(info_raw)
        except Exception:  # noqa: BLE001
            continue
        if int(info.get("ret") or 0) != 0:           # y.smali 行 409~421
            continue
        recv_seq = item.get("recv_seq")
        if recv_seq is not None:
            info["recv_seq"] = recv_seq
        out["events"].append(info)
    return out


async def poll(
    login_key: str = "",
    *,
    tv_qr_id: str = "",
    ack_seq: int | None = None,
    timeout: float = 35.0,
) -> dict[str, Any]:
    """轮询登录结果（一次），把推送事件映射成状态。

    ``login_key`` / ``tv_qr_id`` 二选一：这两个名字在 TV 端是**两个不同的东西**，
    传哪个都能用是因为本实现只走云长轮询（dev_id = wsid = tv_qr_id）；
    ``login_key`` 是局域网会话 id，只有在建了 LAN WS 会话时才有意义（未实现）。
    为了调用方便，``login_key`` 位置参数也接受 wsid。

    返回::

        {
          "ok": bool,
          "state": "pending" | "scanned" | "confirmed" | "expired" | "error",
          "tokens": {...},          # 仅 confirmed 时有内容，见 parse_account_info()
          "seq": int,               # 下次传给 ack_seq（= 本次 recv_seq + 1）
          "delay_ms": int,          # 服务端建议的下次间隔
          "raw": {...},             # 原始响应
        }
    """
    key = tv_qr_id or login_key
    session = _SESSIONS.get(key)
    out: dict[str, Any] = {
        "ok": False,
        "state": "pending",
        "tokens": {},
        "seq": 0,
        "delay_ms": 10000,
        "raw": None,
    }
    if not key:
        out["state"] = "error"
        out["error"] = "必须提供 login_key 或 tv_qr_id"
        return out

    # 本地过期判定（服务端在轮询里不回报「已过期」，见 DEFAULT_QR_TTL 注释）
    if session:
        age = time.time() - float(session.get("created_at") or 0)
        if age > float(session.get("ttl") or DEFAULT_QR_TTL) and session.get("state") == "pending":
            session["state"] = "expired"
        if ack_seq is None:
            ack_seq = int(session.get("ack_seq") or 0)
        if session.get("state") == "expired":
            out["state"] = "expired"
            out["ok"] = True
            return out
        if session.get("state") == "confirmed":
            out["state"] = "confirmed"
            out["tokens"] = (session.get("last") or {}).get("tokens", {})
            out["ok"] = True
            return out

    # y.smali 行 104~122：ack_seq = 上次 recv_seq + 1
    params = {
        "category": "tv_web",
        "dev_type": "tv",
        "dev_id": key,
        "ack_seq": int(ack_seq or 0),
    }
    try:
        async with upstream.async_client(timeout=timeout, follow_redirects=True) as client:
            r = await client.get(HOST + PATH_POLL, params=params, headers=HEADERS_POLL)
    except Exception as exc:  # noqa: BLE001
        out["state"] = "error"
        out["error"] = "长轮询失败: %r" % (exc,)
        return out

    out["http_status"] = r.status_code
    try:
        data = r.json()
    except Exception:  # noqa: BLE001
        out["state"] = "error"
        out["error"] = (r.text or "")[:300]
        return out

    parsed = parse_poll_payload(data)
    out["raw"] = data
    out["ok"] = parsed["ok"]
    out["delay_ms"] = parsed["delay_ms"] or out["delay_ms"]
    if not parsed["ok"]:
        out["state"] = "error"
        out["error"] = "result.code=%r msg=%r" % (parsed["code"], parsed["msg"])
        return out

    for info in parsed["events"]:
        event = int(info.get("event") or 0)
        seq = int(info.get("recv_seq") or 0)
        if seq:
            out["seq"] = seq + 1
            if session:
                session["ack_seq"] = seq + 1
        if event == EVENT_SCANNED:
            out["state"] = "scanned"
            if session:
                session["state"] = "scanned"
        elif event == EVENT_CONFIRMED:
            tokens = parse_account_info(info)
            out["state"] = "confirmed"
            out["tokens"] = tokens
            if session:
                session["state"] = "confirmed"
                session["last"] = {"tokens": tokens, "info": info}
            break
        # 其它 event 码：d0.c() 里只处理 1/2，其余直接忽略

    return out


async def poll_until(
    login_key: str = "",
    *,
    tv_qr_id: str = "",
    max_seconds: float = 120.0,
    on_event=None,
) -> dict[str, Any]:
    """循环轮询到 confirmed / expired / 超时（TV 端的 startLoginPoll 就是死循环）。"""
    deadline = time.time() + max_seconds
    last: dict[str, Any] = {"state": "pending", "tokens": {}}
    ack = 0
    while time.time() < deadline:
        last = await poll(login_key, tv_qr_id=tv_qr_id, ack_seq=ack)
        if last.get("seq"):
            ack = int(last["seq"])
        if on_event and last.get("state") in ("scanned", "confirmed"):
            on_event(last["state"], last)
        if last.get("state") in ("confirmed", "expired", "error"):
            return last
        # 服务端用 delay 控制节奏（y.smali 行 264~271 → k.e(delay) → Handler.postDelayed）
        await asyncio.sleep(min(max(last.get("delay_ms", 10000) / 1000.0, 1.0), 10.0))
    last["state"] = last.get("state") if last.get("state") != "pending" else "pending"
    last["timed_out"] = True
    return last


# ---------------------------------------------------------------------------
# 七、手机侧动作（仅用于协议自测，不会登录任何账号）
# ---------------------------------------------------------------------------

def build_push_body(wsid: str, event: int = EVENT_SCANNED, info: dict | None = None) -> dict:
    """构造手机端 open_push 的 body。

    逐字段抄自线上 H5（login-guide 的 index-legacy-*.js，函数体见模块顶部说明）：
        a = {"msg":{"group":null,
                    "info":'{"errmsg":"","ret":0,"event":1}',
                    "vuserid":0},
             "type":"scanreport"}
        s = {"business":"tv_web",
             "dst":{"type":"tv","id":<wsid>},
             "msgs":[{"encode_type":2,"payload":btoa(JSON.stringify(a))}]}

    与 smali 的对应关系：PushContent{msg,type} / PushMessage{group,info,vuserid} / ScanInfo{errmsg,ret,event}
    （smalitv5/.../pay/pushmsg/*.smali 的 @SerializedName）。
    ``encode_type:2`` 表示 payload 是 base64(JSON)。
    """
    inner_info = info if info is not None else {"errmsg": "", "ret": 0, "event": event}
    content = {
        "msg": {"group": None,
                "info": json.dumps(inner_info, separators=(",", ":")),
                "vuserid": 0},
        "type": PUSH_TYPE_SCANREPORT,
    }
    payload = base64.b64encode(
        json.dumps(content, separators=(",", ":")).encode("utf-8")).decode("ascii")
    return {
        "business": "tv_web",
        "dst": {"type": "tv", "id": wsid},
        "msgs": [{"encode_type": 2, "payload": payload}],
    }


async def open_push(wsid: str, body: dict | None = None, *, timeout: float = 20.0) -> dict[str, Any]:
    """把消息推给指定 wsid（**手机侧**行为，这里只做协议自测用）。

    真机上是手机 H5 调这个接口；TV 自己不会调。
    返回里的 ``trpc-func-ret`` 是关键：``-3003 / "peer is offline"``
    表示该 wsid 当前没有活的长连接（TV 没连 WSS），推不进去 ——
    所以「连上 WSS」是扫码登录的硬前提，光有 wsid 不够。
    """
    body = body or build_push_body(wsid)
    async with upstream.async_client(timeout=timeout, follow_redirects=True) as client:
        r = await client.post(HOST + PATH_OPEN_PUSH,
                              params={"_t": int(time.time() * 1000)},
                              headers=HEADERS_PUSH,
                              content=json.dumps(body, separators=(",", ":")))
    return {
        "ok": r.status_code == 200 and not int(r.headers.get("trpc-func-ret") or 0),
        "http_status": r.status_code,
        "trpc_ret": r.headers.get("trpc-ret", ""),
        "trpc_func_ret": r.headers.get("trpc-func-ret", ""),
        "trpc_error_msg": r.headers.get("trpc-error-msg", ""),
        "raw": (r.text or "")[:400],
    }


# ---------------------------------------------------------------------------
# 八、WSS 长连接（主通道；实测这是让 open_push 不再 -3003 的唯一办法）
# ---------------------------------------------------------------------------
#
# 帧格式：**不是 protobuf**，是 Gson 序列化出来的 **纯文本 JSON**（一行一帧）。
#   证据：com.ktcp.transmissionsdk 整个包里 **没有任何 ProtoAdapter**
#   （`Get-ChildItem -Recurse -Filter *ProtoAdapter*` 命中 0 个文件），
#   所有 Req/Res 类的 `toString()` 都是 `JSON.GSON().toJson(this)`
#   （如 request/MsgReq.smali:82-94、entity/Device.smali:87-99、request/AckReq.smali:91-103）。
#   字段名取 Gson 默认规则（Java 字段名），有 @SerializedName 的用 snake_case。
#   → 所以「ConnectParam 的 protobuf 字段号」这个问题不成立：ConnectParam 根本不是
#     线路上的消息，它只是客户端本地的配置对象（request/ConnectParam.smali 只有
#     mWssHost/mWssCgiPath/mTvInfo/mUserInfo/mCategory/... 这些私有字段 + getter）。
#     真正上线的报文是下面这 5 种，全部 JSON。
#
# 帧类型（type 字段）：connect 之外有 bind / heartbeat / ack / msg / setting / feedback / join_group / quit_group
#   出现位置：WssChannelClient.smali 的常量集合（40 余个 const-string）
#     "setting"(sendDeviceRequest 行 2073)、"join_group"(行 2099)、"bind"/"heartbeat"/"ack"/"msg"
#     分别来自各 Req 的构造函数（见下）。
#
# 建连：wss://{host}{path}，path 来自 ConnectParam.mWssCgiPath，
#   缺省 "/tv/web-channel/connect"（WssLinkClient.smali -> connect() 行 341）
#   登录场景用 "/tv/web-channel/web-set/connect"（smalitv2/.../login/f0.smali:122）
# 握手头：只有一条 Cookie（WssLinkClient.smali -> getHeader() 行 627-726）：
#   Cookie: enable_adaptive_heartbeat=true;heartbeat_period=<n>[;heartbeat_state=<s>]
#   —— 没有任何 token / sign / 鉴权头。**置信度：高（实测握手 101 成功）**
#
# 连接后的动作序列（WssLinkClient.clientOnOpen 行 1629-1770 + WssChannelClient.onConnected 行 2899-2923）：
#   1) sendHeartbeatMsg()                     ← 先发心跳（行 1748）
#   2) postDelayed(mHeartbeatRunnable, period) ← 之后每 period 一次（行 1751-1763）
#   3) WssChannelClient.onConnected() → sendAllBindMsg() → BindReq 绑定 category
#   4) sendAllUUIDBindMsg()（仅当 uuid 非空）
#   5) sendAllGroupsJoinMessages()
#
# 服务端在连接建立后主动下发（实测）：
#   {"type":"heartbeat","state":"detect-1"}                 心跳探测
#   {"type":"config","config":{...},"category":"tv_web",...} 下发心跳/ack 参数
#     config.heartbeat = {"period":60,"timeout":5,"fail_num":3}
#     config.ack       = {"window":20,"period":120}
#     → period 单位是**秒**（实测按 60s 发心跳，连接稳定 125s+ 不断；
#       若按 smali 里 postDelayed 直接把这个 int 当毫秒用会是 60ms，与实测不符，
#       故客户端内部按「秒」处理。**置信度：高（行为验证），smali 单位：存疑**）
#
# recv_seq / ack_seq 语义：
#   * 服务端推送的 msg 帧带 recv_seq（第 1 条为 0 时字段被省略），逐条 +1
#   * 帧里 requires_ack == true 时客户端必须回 ack（WssLinkClient.clientOnMessage 行 1543-1598）：
#       recv_seq  ← **原样**填收到的那条 recv_seq（不是 +1）
#       is_cumulative ← 恒 true（AckReq 构造函数行 50 硬编码）
#       timestamp.server_send  ← msg.server_send_timestamp
#       timestamp.client_recv  ← 收帧时刻
#       timestamp.client_send  ← 发 ack 时刻
#     （AckTimestamp 构造参数顺序 (serverSend, clientRecv, clientSend)：
#       entity/AckTimestamp.smali:32-48）
#   * 长轮询那条链路的 ack_seq 才是 recv_seq+1（y.smali 行 104-122、
#     WssChannelClient.getAckSeqFromLastSeq 行 473-484），两条链路规则不同，别混。
#
# 与长轮询的取舍：
#   WSS 是**实时推送 + 在线态**（open_push 只有在 WSS 在线时才返回成功）；
#   长轮询只是 fetch 队列，且**不会**把节点标记 online（实测 open_push 仍 -3003）。
#   实测 open_push 在离线时虽返回 -3003，消息仍会进 7 天队列（帧里 timeout:"604800"），
#   下次连上 WSS 时补投 —— 所以「先出码、后连 WSS」也能收到，但延迟不可控。

WSS_FRAME_TYPES = ("bind", "heartbeat", "ack", "msg", "setting", "feedback",
                   "join_group", "quit_group", "config")

#: 服务端 config 下发的默认值（实测值；客户端在收到 config 帧后覆盖）
WSS_DEFAULT_HEARTBEAT_PERIOD = 60      # 秒
WSS_DEFAULT_HEARTBEAT_FAIL_NUM = 3
WSS_DEFAULT_ACK_WINDOW = 20
WSS_DEFAULT_ACK_PERIOD = 120           # 秒

#: 重连退避（TV 用 WssLinkClient.restart(judgeTheDelay(), reason)，指数+抖动；
#: 这里用简单的 1/2/4/8/15 秒封顶）
WSS_RECONNECT_BACKOFF = (1, 2, 4, 8, 15)


def wss_endpoint(host: str = WSS_HOST, path: str = WSS_PATH) -> str:
    """WSS 地址。host/path 分别来自 ConnectParam.mWssHost / mWssCgiPath。"""
    return "wss://%s%s" % (host, path)


def wss_cookie_header(period: int = WSS_DEFAULT_HEARTBEAT_PERIOD,
                      state: str = "") -> str:
    """握手 Cookie。复刻 WssLinkClient.getHeader()（行 627-726）。"""
    val = "enable_adaptive_heartbeat=true;heartbeat_period=%d" % period
    if state:
        val += ";heartbeat_state=%s" % state
    return val


def build_wss_device(wsid: str, qua: str | None = None,
                     name: str | None = None,
                     foreground: int = 1) -> dict:
    """Device / HeartbeatDevice 对象。

    来源：entity/Device.smali + entity/BaseDevice.smali
      BaseDevice: id / name / type / states / extra   （无 SerializedName → 原名）
      Device:     + qua / uuid / tags / user / enable_global_queue / global_last_seq
                  （后两个 @SerializedName("enable_global_queue")/("global_last_seq")）
      BaseDevice 构造里 type 恒为 "tv"（BaseDevice.smali:62-65）
      BaseDevice.id = TvInfo.guid（行 70-72）→ 登录场景就是 **wsid**
    """
    return {
        "id": wsid,
        "name": name or wsid[:8],
        "type": "tv",
        "states": None,
        "extra": {"foreground": foreground},
        "qua": qua if qua is not None else build_qua(load_device_guid()),
        "uuid": None,
        "tags": [],
        "user": {"id": "", "type": ""},
        "enable_global_queue": False,
        "global_last_seq": 0,
    }


def build_wss_heartbeat(wsid: str, *, qua: str | None = None) -> dict:
    """HeartbeatReq。来源：request/HeartbeatReq.smali（fields: devices, type; type="heartbeat"）。"""
    return {"devices": [build_wss_device(wsid, qua)], "type": "heartbeat"}


def build_wss_bind(wsid: str, *, category: str = "tv_web",
                   qua: str | None = None, retry_count: int = 0) -> dict:
    """BindReq。来源：request/BindReq.smali

    字段：device(Device) / type="bind" / category / retry_count(@SerializedName "retry_count")
    type 字面量 "bind" 在构造函数行 81；category 取自 ConnectParam.getCategory()（行 102-106）；
    retry_count = 重连次数（sendBindMsg 把 mReconnectTime 传进去，行 2321）。
    """
    return {"device": build_wss_device(wsid, qua), "type": "bind",
            "category": category, "retry_count": retry_count}


def build_wss_ack(frame: dict, *, device_id: str,
                  client_recv_ms: int | None = None) -> dict:
    """构造 ack 帧。来源：request/AckReq.smali + entity/AckTimestamp.smali
    + WssLinkClient.clientOnMessage 行 1543-1598。

    recv_seq 原样回填（**不是** +1），is_cumulative 恒 true。
    """
    now = int(time.time() * 1000)
    return {
        "type": "ack",
        "category": frame.get("category") or "tv_web",
        "device": {"id": device_id, "type": "tv"},
        "recv_seq": int(frame.get("recv_seq") or 0),
        "is_cumulative": True,
        "timestamp": {
            "server_send": int(frame.get("server_send_timestamp") or 0),
            "client_recv": client_recv_ms if client_recv_ms is not None else now,
            "client_send": now,
        },
    }


def parse_wss_push(frame: dict) -> dict[str, Any] | None:
    """从 WSS 的 msg 帧里取出 scanreport 事件。

    帧结构（实测，与 smalitv5/.../pay/pushmsg/PushContent.smali 完全一致）：

        {"type":"msg","category":"tv_web",
         "source":{"device":{}},
         "dest":{"device":{"type":"tv","id":"<wsid>"}},
         "timeout":"604800","timestamp":"1795772897296","recv_seq":1,
         "msg":{"msg":{"group":null,"info":"{\\"ret\\":0,\\"event\\":2}","vuserid":0},
                "type":"scanreport"},
         "enable_sample":true,"requires_ack":true,"server_send_timestamp":1795772897310}

    注意 ``msg`` 这一层就是 PushContent{msg,type}，``msg.msg.info`` 再是一层 JSON 字符串，
    里面是 ScanInfo{errmsg,ret,event} —— 跟长轮询链路是同一套载荷。
    TV 侧真正解析它的地方：d0$d.onMessage（smalitv2/.../login/d0$d.smali:101-225）。
    """
    if not isinstance(frame, dict) or frame.get("type") != "msg":
        return None
    content = frame.get("msg") or {}
    if not isinstance(content, dict) or content.get("type") != PUSH_TYPE_SCANREPORT:
        return None
    body = content.get("msg") or {}
    info_raw = body.get("info") if isinstance(body, dict) else None
    if not info_raw:
        return None
    try:
        info = json.loads(info_raw)
    except Exception:  # noqa: BLE001
        return None
    if int(info.get("ret") or 0) != 0:
        return None
    return {
        "event": int(info.get("event") or 0),
        "info": info,
        "tokens": parse_account_info(info) if int(info.get("event") or 0) == EVENT_CONFIRMED else {},
        "recv_seq": frame.get("recv_seq"),
        "requires_ack": bool(frame.get("requires_ack")),
        "server_send_timestamp": frame.get("server_send_timestamp"),
        "raw": frame,
    }


class TvLoginSession:
    """一条完整的「TV 扫码登录」会话：WSS 长连接 + 出码 + 等票据。

    生命周期::

        s = TvLoginSession()
        qr = await s.start()          # GenerateWSID → 连 WSS → bind → 出码
        qr["qr_png_bytes"]            # 屏上显示的二维码
        res = await s.wait_login(180) # 阻塞到 event=2
        res["tokens"]                 # access_token / vuserid / vusession / ...
        await s.close()

    ``sid`` 就是 wsid，既是长轮询的 dev_id，也是手机 open_push 的 dst.id。
    """

    def __init__(self, *, device_guid: str | None = None,
                 category: str = "tv_web",
                 ttl: float = DEFAULT_QR_TTL,
                 mode: str = "short",
                 name: str | None = None,
                 decode_qr: bool = True,
                 auto_ack: bool = True,
                 auto_reconnect: bool = True) -> None:
        self.device_guid = device_guid or load_device_guid()
        self.category = category
        self.ttl = ttl
        self.mode = mode
        self.name = name
        self.decode_qr = decode_qr
        self.auto_ack = auto_ack
        self.auto_reconnect = auto_reconnect

        self.wsid: str = ""
        self.state: str = "init"          # init → connecting → pending → scanned → confirmed / expired / closed
        self.qr: dict[str, Any] = {}
        self.tokens: dict[str, Any] = {}
        self.last_frame: dict[str, Any] | None = None
        self.frames: list[dict[str, Any]] = []      # 诊断用：{(t, dir, text)}

        self.heartbeat_period: int = WSS_DEFAULT_HEARTBEAT_PERIOD
        self.heartbeat_state: str = ""
        self.ack_window: int = WSS_DEFAULT_ACK_WINDOW
        self.ack_period: int = WSS_DEFAULT_ACK_PERIOD
        self.heartbeat_fail: int = 0
        self.server_config: dict[str, Any] = {}

        self._ws = None
        self._recv_task: asyncio.Task | None = None
        self._hb_task: asyncio.Task | None = None
        self._done: asyncio.Event = asyncio.Event()
        self._closed: bool = False
        self._reconnects: int = 0
        self._t0: float = 0.0
        self._last_recv_at: float = 0.0
        self._connected: asyncio.Event = asyncio.Event()

    # -- 内部日志 -------------------------------------------------------
    def _log(self, direction: str, text: str) -> None:
        self.frames.append({"t": round(time.time() - self._t0, 2),
                            "dir": direction, "text": text})
        if len(self.frames) > 400:
            del self.frames[:200]

    @property
    def sid(self) -> str:
        return self.wsid

    # -- start ----------------------------------------------------------
    async def start(self) -> dict[str, Any]:
        """GenerateWSID → 建 WSS → 发 heartbeat/bind → 出码。返回 create_qr 的结果。"""
        self._t0 = time.time()
        self.state = "connecting"

        async with upstream.async_client(timeout=20.0) as client:
            self.wsid = await generate_wsid(client, self.device_guid)

        await self._connect(initial=True)

        # 出码时必须用**同一个 wsid**，否则手机推送会打到别的会话上
        self.qr = await create_qr(device_guid=self.device_guid, ttl=self.ttl,
                                  mode=self.mode, decode=self.decode_qr,
                                  wsid=self.wsid)
        self.qr["sid"] = self.wsid
        self.qr["wss"] = {"endpoint": wss_endpoint(),
                          "connected": bool(self._ws is not None),
                          "heartbeat_period": self.heartbeat_period,
                          "frames": list(self.frames)}
        if self.state == "connecting":
            self.state = "pending"
        if self.qr.get("ok"):
            _register_session(self)
        else:
            self.state = "error"
        return self.qr

    # -- 连接管理 -------------------------------------------------------
    async def _connect(self, initial: bool = False) -> None:
        import websockets  # 延迟导入：没装 websockets 时模块其余功能仍可用

        url = wss_endpoint()
        cookie = wss_cookie_header(self.heartbeat_period, self.heartbeat_state)
        ws = await upstream.websocket_connect(
            url,
            additional_headers={"Cookie": cookie},
            open_timeout=15,
            ping_interval=None,     # 用应用层心跳，不用 WS ping（java_websocket 也是这样）
            max_size=2 ** 22,
        )
        self._ws = ws
        self._last_recv_at = time.time()
        self._log("SYS", "connected %s (Cookie: %s)" % (url, cookie))

        # clientOnOpen: 先发心跳，再 bind（WssLinkClient.smali:1748 / WssChannelClient:2909）
        await self._send_heartbeat()
        await self._send_bind(retry_count=self._reconnects)
        self._connected.set()

        if self._recv_task:
            self._recv_task.cancel()
        self._recv_task = asyncio.create_task(self._recv_loop(ws))
        if self._hb_task:
            self._hb_task.cancel()
        self._hb_task = asyncio.create_task(self._heartbeat_loop(ws))

    async def _send(self, obj: dict) -> None:
        if not self._ws:
            return
        text = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
        self._log(">>>", text)
        await self._ws.send(text)

    async def _send_heartbeat(self) -> None:
        await self._send(build_wss_heartbeat(self.wsid,
                                            qua=build_qua(self.device_guid)))

    async def _send_bind(self, retry_count: int = 0) -> None:
        await self._send(build_wss_bind(self.wsid, category=self.category,
                                        qua=build_qua(self.device_guid),
                                        retry_count=retry_count))

    async def _heartbeat_loop(self, ws) -> None:
        """每 heartbeat_period 秒发一次心跳；连续 fail_num 次没回应就重连。

        period 初值 60s（服务端 config 下发），客户端默认 15s
        （WssLinkClient.smali:196-204 period=0xf, fail_num=3）。
        """
        try:
            while not self._closed and self._ws is ws:
                await asyncio.sleep(max(5, int(self.heartbeat_period)))
                if self._closed or self._ws is not ws:
                    return
                try:
                    await self._send_heartbeat()
                except Exception:  # noqa: BLE001
                    return
                # 心跳探测超时判定：server 会回 {"type":"heartbeat","state":"detect-N"}
                idle = time.time() - self._last_recv_at
                if idle > self.heartbeat_period * WSS_DEFAULT_HEARTBEAT_FAIL_NUM:
                    self.heartbeat_fail += 1
                    self._log("SYS", "heartbeat timeout x%d (idle %.0fs)"
                              % (self.heartbeat_fail, idle))
                    if self.heartbeat_fail >= WSS_DEFAULT_HEARTBEAT_FAIL_NUM:
                        await self._on_socket_lost(ws)
                        return
        except asyncio.CancelledError:
            pass

    async def _recv_loop(self, ws) -> None:
        try:
            while not self._closed and self._ws is ws:
                try:
                    msg = await ws.recv()
                except asyncio.CancelledError:
                    return
                except Exception as exc:  # noqa: BLE001
                    self._log("SYS", "socket closed: %r" % (exc,))
                    await self._on_socket_lost(ws)
                    return
                if isinstance(msg, bytes):
                    msg = msg.decode("utf-8", "replace")
                self._last_recv_at = time.time()
                self._log("<<<", msg)
                try:
                    frame = json.loads(msg)
                except Exception:  # noqa: BLE001
                    continue
                self.last_frame = frame
                await self._handle_frame(frame)
        except asyncio.CancelledError:
            pass

    async def _handle_frame(self, frame: dict) -> None:
        ftype = frame.get("type")

        if ftype == "config":
            # 服务端下发运行参数（WssLinkClient.processConfigsRes 行 ~900-1013）
            self.server_config = frame.get("config") or {}
            hb = (self.server_config.get("heartbeat") or {})
            if int(hb.get("period") or 0) > 0:
                self.heartbeat_period = int(hb["period"])
                # 客户端 token 过期时也需要把新 period 带给服务端（下次重连的 Cookie）
            ack = (self.server_config.get("ack") or {})
            if int(ack.get("window") or 0) > 0:
                self.ack_window = int(ack["window"])
            if int(ack.get("period") or 0) > 0:
                self.ack_period = int(ack["period"])
            return

        if ftype == "heartbeat":
            # 服务端心跳应答，字段 = response/HeartbeatRes.smali {period, state, type}
            # 实测两种形态：
            #   {"type":"heartbeat","state":"detect-1"}                    ← 只回状态
            #   {"type":"heartbeat","period":120,"state":"detect-0"}       ← 还会改周期
            # smali：WssLinkClient.processHeartbeatRes（行 1016-1074）
            #   failCount=0；period>0 则覆盖 Heartbeat.period（行 1053-1063）；state 存下（行 1067-1069）
            self.heartbeat_fail = 0
            new_period = int(frame.get("period") or 0)
            if new_period > 0:
                self.heartbeat_period = new_period
                self._log("SYS", "heartbeat period -> %ds (server)" % new_period)
            state = frame.get("state")
            if state:
                self.heartbeat_state = str(state)
            return

        if ftype == "feedback":
            # 对我们发出的 msg/bind 的确认（response/FeedbackRes.smali）
            return

        push = parse_wss_push(frame)
        if push is None:
            return

        if push["requires_ack"] and self.auto_ack:
            try:
                await self._send(build_wss_ack(frame, device_id=self.wsid))
            except Exception:  # noqa: BLE001
                pass

        event = push["event"]
        if event == EVENT_SCANNED:
            self.state = "scanned"
        elif event == EVENT_CONFIRMED:
            self.tokens = push["tokens"]
            self.state = "confirmed"
            self._done.set()

    async def _on_socket_lost(self, ws) -> None:
        if self._closed or not self.auto_reconnect:
            return
        if self._ws is not ws:
            return
        self._ws = None
        attempt = 0
        while not self._closed:
            delay = WSS_RECONNECT_BACKOFF[min(attempt, len(WSS_RECONNECT_BACKOFF) - 1)]
            self._log("SYS", "reconnect in %ds (attempt %d)" % (delay, attempt + 1))
            await asyncio.sleep(delay)
            if self._closed:
                return
            self._reconnects += 1
            try:
                await self._connect()
                self._log("SYS", "reconnected")
                return
            except Exception as exc:  # noqa: BLE001
                self._log("SYS", "reconnect failed: %r" % (exc,))
                attempt += 1

    # -- 对外 -----------------------------------------------------------
    @property
    def online(self) -> bool:
        return self._ws is not None

    async def wait_login(self, timeout: float = 180.0) -> dict[str, Any]:
        """等到 event=2。返回 {"state","tokens","raw","frames"}；超时返回 state=expired。"""
        deadline = time.time() + timeout
        while True:
            if self.state == "confirmed":
                return {"ok": True, "state": "confirmed", "tokens": self.tokens,
                        "sid": self.wsid, "raw": self.last_frame,
                        "frames": len(self.frames)}
            if self._closed or self.state == "closed":
                return {"ok": False, "state": "closed", "tokens": {},
                        "sid": self.wsid, "error": "session closed"}
            remain = deadline - time.time()
            if remain <= 0:
                return {"ok": False, "state": "expired", "tokens": {},
                        "sid": self.wsid, "frames": len(self.frames),
                        "last_state": self.state}
            try:
                await asyncio.wait_for(self._done.wait(), timeout=min(remain, 2.0))
            except asyncio.TimeoutError:
                pass

    async def close(self) -> None:
        self._closed = True
        self.state = "closed"
        _unregister_session(self)
        for task in (self._recv_task, self._hb_task):
            if task:
                task.cancel()
        ws = self._ws
        self._ws = None
        if ws is not None:
            try:
                await ws.close()
            except Exception:  # noqa: BLE001
                pass


#: sid → 会话（供 FastAPI 等接入）
_WSS_SESSIONS: dict[str, TvLoginSession] = {}


def _register_session(sess: TvLoginSession) -> None:
    if sess.wsid:
        _WSS_SESSIONS[sess.wsid] = sess


def _unregister_session(sess: TvLoginSession) -> None:
    if sess.wsid and _WSS_SESSIONS.get(sess.wsid) is sess:
        _WSS_SESSIONS.pop(sess.wsid, None)


async def start_session(**kwargs: Any) -> TvLoginSession:
    """建一条会话并完成出码（FastAPI 里 ``sess = await start_session()``）。

    用法::

        sess = await start_session()
        sess.qr["qr_png_bytes"]      # 直接当 image/png 返回前端
        sess.sid                     # 前端拿它来 wait
    """
    sess = TvLoginSession(**kwargs)
    await sess.start()
    return sess


def get_session(sid: str) -> TvLoginSession | None:
    """按 sid（= wsid）取会话。"""
    return _WSS_SESSIONS.get(sid)


def list_sessions() -> dict[str, dict[str, Any]]:
    """列出当前所有会话的状态（管理后台用）。"""
    return {sid: {"state": s.state, "online": s.online,
                  "scanned": s.state in ("scanned", "confirmed"),
                  "confirmed": s.state == "confirmed",
                  "heartbeat_period": s.heartbeat_period,
                  "frames": len(s.frames)}
            for sid, s in _WSS_SESSIONS.items()}


async def close_all_sessions() -> None:
    for sess in list(_WSS_SESSIONS.values()):
        await sess.close()


__all__ = [
    "HOST", "HOST_DEBUG", "PATH_QRENCODE", "PATH_SCANREPORT", "PATH_GENERATE_WSID",
    "PATH_POLL", "PATH_OPEN_PUSH", "PATH_TRPC_KEY", "WSS_HOST", "WSS_PATH",
    "PATH_AUTHREFRESH", "TINY_KEY_GET", "TINY_KEY_QRCODE", "TINY_KEY_FORWARD",
    "urlencode_java", "build_qua", "build_scan_url", "build_qrencode_url",
    "build_qrencode_url_raw", "build_follow_qr_url", "decode_qr_png",
    "parse_short_url", "generate_wsid", "create_qr", "poll", "poll_until",
    "parse_account_info", "parse_poll_payload", "build_push_body", "open_push",
    "load_device_guid",
    # WSS
    "wss_endpoint", "wss_cookie_header", "build_wss_device", "build_wss_heartbeat",
    "build_wss_bind", "build_wss_ack", "parse_wss_push", "TvLoginSession",
    "start_session", "get_session", "list_sessions", "close_all_sessions",
]
