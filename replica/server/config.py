"""
全局配置。

本文件中的协议常量来自对腾讯视频 Android 客户端（样本 9.04.80.32490 /
9.04.90.32548，详见 docs/ 目录）的逆向分析结果，在"复刻"场景下用于让复刻服务与原接口保持同构：

    * APP_ID / SDTFROM / PLATFORM_*  —— 原客户端 getvinfo 请求中的固定业务标识
    * APP_VERSION_NAME/CODE         —— 模拟 App 版本的默认值（后台可改，非项目代码版本）
    * CKEY_VERSION                  —— libckeygenerator.so 内置的 ckey 协议版本号
    * TOKEN_TTL / REFRESH_TTL        —— 原客户端 vqq_access_token 的生命周期策略

注意：本工程为**协议复刻/教学用途**，取流请求全部转发真实上游（需自备账号票据）。
"""
from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

# ----------------------------------------------------------------------------
# 服务
# ----------------------------------------------------------------------------
HOST = os.getenv("TVK_HOST", "0.0.0.0")
PORT = int(os.getenv("TVK_PORT", "18710"))
DB_PATH = Path(os.getenv("TVK_DB", str(DATA_DIR / "replica.db")))

# 手机扫码时要访问的对外地址：
#   * 留空则自动判断（非 localhost 的请求 Host 优先，其次本机局域网 IP）
#   * 容器部署建议显式指定，例如 http://192.168.31.234:18710
PUBLIC_BASE = os.getenv("TVK_PUBLIC_BASE", "").strip().rstrip("/")

# ----------------------------------------------------------------------------
# 反向代理 / 真实客户端 IP（容器部署时通常要配）
#   TVK_TRUSTED_PROXIES  逗号分隔的 IP 或 CIDR。只有**来自这些地址**的请求才会解析代理头；
#                        留空 = 一律不信任（默认，等价于直连，防止伪造 X-Forwarded-For）；
#                        `*` = 信任任意来源，仅当外部无法直连本服务（如 k8s ingress 固定前置）时用。
#                        例：172.30.0.0/24（docker compose 反代网段）、127.0.0.1/32（宿主机 nginx）
#   TVK_PROXY_HEADER     取哪个头：x-forwarded-for（默认）/ x-real-ip / forwarded（RFC 7239）
# 详见 server/clientip.py 与 docs/53。
# ----------------------------------------------------------------------------
TRUSTED_PROXIES = os.getenv("TVK_TRUSTED_PROXIES", "").strip()
PROXY_HEADER = os.getenv("TVK_PROXY_HEADER", "x-forwarded-for").strip().lower()

# 复刻端自身签发的令牌密钥（与原服务无关，仅用于本地复刻环境）
JWT_SECRET = os.getenv("TVK_SECRET", "tvk-replica-9.04.80.32490")
ADMIN_USER = os.getenv("TVK_ADMIN_USER", "admin")
ADMIN_PASS = os.getenv("TVK_ADMIN_PASS", "admin888")

def lan_ip() -> str:
    """尽力探测本机对外可达的局域网 IPv4（探测失败回退 127.0.0.1）。"""
    import socket

    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.settimeout(0.6)
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        try:
            s.close()
        except Exception:
            pass


def public_base(request_host: str = "") -> str:
    """扫码地址的基准：显式配置 > 请求 Host（非本机时）> 局域网 IP。"""
    if PUBLIC_BASE:
        return PUBLIC_BASE
    host = (request_host or "").split(":")[0]
    if host and host not in ("127.0.0.1", "localhost", "testserver", "0.0.0.0"):
        return f"http://{request_host}"
    ip = lan_ip()
    if ip in ("", "127.0.0.1"):
        return f"http://127.0.0.1:{PORT}"
    return f"http://{ip}:{PORT}"


# ----------------------------------------------------------------------------
# 原客户端固定业务标识（来自 getvinfo / checktime 请求参数）
# ----------------------------------------------------------------------------
APP_PACKAGE = "com.tencent.qqlive"

#: 模拟的腾讯视频 Android 客户端版本（versionName / versionCode）默认值。
#: 这些**不是本项目的版本**：后台显示的代码版本见 server/code_version.py。
#: 运行时统一由系统设置 app_version / app_version_code 决定，可用
#: TVK_APP_VERSION / TVK_APP_VERSION_CODE 改默认值；旧的 TVK_CKEY_APP_VER、
#: TVK_PHONE_APP_VER 仍作为默认值的兼容别名。
DEFAULT_APP_VERSION = "9.04.90.32548"
DEFAULT_APP_VERSION_CODE = "32548"
APP_VERSION_NAME = (
    os.getenv("TVK_APP_VERSION", "").strip()
    or os.getenv("TVK_CKEY_APP_VER", "").strip()
    or os.getenv("TVK_PHONE_APP_VER", "").strip()
    or DEFAULT_APP_VERSION
)
APP_VERSION_CODE = (
    os.getenv("TVK_APP_VERSION_CODE", "").strip()
    or (APP_VERSION_NAME.rsplit(".", 1)[-1] if "." in APP_VERSION_NAME else "")
    or DEFAULT_APP_VERSION_CODE
)

#: 兼容旧代码的只读别名；运行时请通过 settings_service.app_version() 读取。
#: 旧版曾把 cKey 里的版本号与取流 appVer 分开；现在二者都跟随系统设置。
CKEY_APP_VER = APP_VERSION_NAME

#: 向上游请求 `getvinfo` 时用的 `encryptVer`。
#: 默认 4.2 = APK 的静态默认（`TVKMediaPlayerConfig$PlayerConfig.smali:403` = 0x42）；
#: `2.0` 也实测可用（libckeygenerator 族）；**`5.1` 本仓库不可得**（见 docs/40 §5.4）。
CKEY_ENCRYPT_VER = os.getenv("TVK_CKEY_ENCRYPT_VER", "4.2")
APP_BUILD_NO = APP_VERSION_CODE

PLATFORM_PC = "11"          # getvinfo platform 编号（PC/H5 侧常用）
PLATFORM_ANDROID = "10201"  # ⚠️ 旧式 Android 号：对 vv.video.qq.com 会回 em=93/85（勿用于 live 取流）
PLATFORM_ANDROID_TV = "10202"
SDTFROM_ANDROID = "v1010"   # ⚠️ 旧式 sdtfrom，与 PLATFORM_ANDROID 配套；live 取流用 v5000

#: **真实手机端**平台号与 sdtfrom（实测唯一能拿 `s=o em=0` 的组合，见 docs/18 §4、docs/47）。
#: `platform=10303 + sdtfrom=v5000 + encryptVer=2.0 + libckeygenerator cKey` 才通过校验；
#: 换成 10201 会被判"账号限制"(em=93)，换 cKey 形态会被判"cKey 解不开"(em=85.-12)。
PLATFORM_PHONE = os.getenv("TVK_PHONE_PLATFORM", "10303")
SDTFROM_PHONE = os.getenv("TVK_PHONE_SDTFROM", "v5000")

SDTFROM_H5 = "v1011"
CHID = "0"

CKEY_VERSION = "ckey.5104.5.1.002"   # libckeygenerator.so: ckey.5104.5.1.002
CKEY_SALT = "0c0e5f2f28b9c30a"       # 复刻端签名盐（非原服务真实盐值）

# ----------------------------------------------------------------------------
# 令牌生命周期（复刻端策略，与原客户端"静默续期"节奏对齐）
# ----------------------------------------------------------------------------
ACCESS_TOKEN_TTL = 60 * 60 * 24          # 1 天
REFRESH_TOKEN_TTL = 60 * 60 * 24 * 30    # 30 天
HEARTBEAT_TIMEOUT = 60 * 10              # 10 分钟无心跳视为离线

# ----------------------------------------------------------------------------
# 上游：只转发真实接口（mock provider 已移除）
# ----------------------------------------------------------------------------
# 已通过真实 getvinfo 验证的视频，供后台示例与账号测活使用。
FREE_SAMPLE_VID = "l337760t1ka"
VIP_SAMPLE_VID = "i0032qxbi2v"
LIVE_BASE = "https://vv.video.qq.com"
# 后台可选择直连、普通代理或专属程序及失败回退策略；旧配置按地址是否为空推断方式。
UPSTREAM_PROXY = os.getenv("TVK_UPSTREAM_PROXY", "").strip()
LIVE_UA = (
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Version/4.0 Chrome/120.0.0.0 Mobile Safari/537.36"
)

# 清晰度映射：客户端 defn 名称 -> (defn_id, 码率 kbps, 资格等级)
# 7 档口径见 docs/50：sd/hd/shd/fhd/hdr10/uhd/suhd，其中 uhd+suhd 是两档 SVIP 4K。
DEFINITIONS = {
    "sd": {"defnid": 10001, "br": 500, "label": "流畅 270P", "vip": False, "level": 0},
    "hd": {"defnid": 10002, "br": 1200, "label": "标清 480P", "vip": False, "level": 0},
    "shd": {"defnid": 10003, "br": 2000, "label": "准高清 720P", "vip": False, "level": 0},
    "fhd": {"defnid": 10004, "br": 3000, "label": "高清SDR 1080P", "vip": True, "level": 1},
    "hdr10": {"defnid": 10219, "br": 4000, "label": "HDR臻彩视界", "vip": True, "level": 1},
    "uhd": {"defnid": 10220, "br": 8000, "label": "超清SDR 4K", "vip": True, "level": 2},
    "suhd": {"defnid": 10221, "br": 12000, "label": "臻彩MAX 4K", "vip": True, "level": 2},
}

# ----------------------------------------------------------------------------
# 网关路由规则（详见 gateway.decide）
#   vip_only : 免费内容 + 不需要会员的清晰度 -> 客户端直连上游，后台不参与  【默认】
#              会员内容、或免费内容但请求会员清晰度（`level > 0`，当前 fhd/uhd）
#              -> 后台账号池代取
#   all      : 全部走后台（仅调试用）
# 两个直连条件是与关系：免费片的 1080P 同样要会员，所以那种情况走后台。
# 档位名随 DEFINITIONS 走，路由一律看 `level`，不写死 sd/hd。
# ----------------------------------------------------------------------------
GATEWAY_MODE = os.getenv("TVK_GATEWAY_MODE", "vip_only")
VIP_LEVEL_LABEL = {0: "免费", 1: "VIP", 2: "SVIP"}

# ----------------------------------------------------------------------------
# 解析结果缓存 / 服务用户
# ----------------------------------------------------------------------------
def _int_env(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _bool_env(name: str, default: bool = True) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off", "")


#: 缓存开关与上限。用户可配置为 4h；实际到期还会取「链接自身有效期 - 安全余量」的较小值。
PARSE_CACHE_ENABLED = _bool_env("TVK_PARSE_CACHE", True)
PARSE_CACHE_TTL = _int_env("TVK_PARSE_CACHE_TTL", 4 * 3600)
PARSE_CACHE_SAFETY = _int_env("TVK_PARSE_CACHE_SAFETY", 120)
#: 是否尊重链接自身有效期。默认 true：vkey 约 2h，缓存不会硬撑到 4h 而返回死链。
PARSE_CACHE_RESPECT_LINK_TTL = _bool_env("TVK_PARSE_CACHE_RESPECT_LINK_TTL", True)
#: 复刻端 vkey / 直链有效期。
#: 实测真实 getinfo 的 `vi.ct` = 21600（6 小时）：4.25h 的旧 vkey 仍 206，
#: 6.02h 的旧 vkey 已 403。复刻端默认与上游对齐；仍可被 env 覆盖。
STREAM_URL_TTL = _int_env("TVK_STREAM_URL_TTL", 6 * 3600)

#: 解析记录（含剧集名称、解析出的地址链接）默认保留天数，可在系统设置里调整。
PARSE_RECORD_RETENTION_DAYS = _int_env("TVK_PARSE_RECORD_RETENTION_DAYS", 30)

#: 服务用户（终端用户）会话有效期与默认设备配额
APP_SESSION_TTL = _int_env("TVK_APP_SESSION_TTL", 30 * 86400)
APP_DEFAULT_MAX_DEVICES = _int_env("TVK_APP_DEFAULT_MAX_DEVICES", 3)

#: 网关是否接受客户端自己生成的 cKey。
#: 默认 False：一个账号=一台固定设备，网关一律用账号池 guid/qimei 生成 cKey；
#: 打开后仅在 body.device_mode=client 且 identity 来源为 client 时透传客户端 cKey。
ACCEPT_CLIENT_CKEY = _bool_env("TVK_ACCEPT_CLIENT_CKEY", False)

# ----------------------------------------------------------------------------
# 账号池自动保活（docs/03 `LoginDaemonImpl.scheduleRefresh` 的服务端等价物）
#   真实凭证（anywhere_door 签发）的 vsession 只有 2 小时（Refresh 响应字段 9 = 7200），
#   只在取号时懒续期 = 2 小时内没人取号，账号必然过期 → 必须由后台定时续期。
# ----------------------------------------------------------------------------
#: 总开关（TVK_KEEPALIVE=0 关闭；也可在后台 /admin/api/keepalive/config 修改）
KEEPALIVE_ENABLED = _bool_env("TVK_KEEPALIVE", True)
#: 扫描间隔（秒）。默认 5 分钟，对 2 小时有效期的真实凭证足够安全。
KEEPALIVE_INTERVAL = _int_env("TVK_KEEPALIVE_INTERVAL", 300)
#: 提前量（秒）：剩余有效期小于它就去续期。
#: 默认 **60 分钟**（不是 30）：实测 vsession 在"约 1 小时无任何活动"后就会被上游判
#: `1110001 登录态异常`（比名义 TTL 2 小时更早），所以续期间隔要压到 1 小时以内，
#: 让会话始终有活动。等价于 App 里 AlarmManager 的定时续期（docs/03 §1-2）。
KEEPALIVE_LEAD = _int_env("TVK_KEEPALIVE_LEAD", 3600)
#: 单轮最多续期多少个账号（防止一次性打满上游、拖长本轮耗时）。
KEEPALIVE_MAX_PER_ROUND = _int_env("TVK_KEEPALIVE_MAX_PER_ROUND", 20)
#: 单次 Account/Refresh 的 HTTP 超时（秒）。
KEEPALIVE_HTTP_TIMEOUT = _int_env("TVK_KEEPALIVE_HTTP_TIMEOUT", 20)

# 后台真实扫码授权。微信扫码需要开放平台应用凭据；QQ 使用腾讯官方扫码会话。
WX_APPID = os.getenv("TVK_WX_APPID", "")
WX_SECRET = os.getenv("TVK_WX_SECRET", "")
QQ_APPID = os.getenv("TVK_QQ_APPID", "")
QQ_SECRET = os.getenv("TVK_QQ_SECRET", "")
OAUTH_CALLBACK = os.getenv("TVK_OAUTH_CALLBACK", "")  # 例如 http://192.168.31.234:18710/oauth/callback
