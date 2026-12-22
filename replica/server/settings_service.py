"""系统设置：写进 service_settings 的运行时默认值。

设计原则（与窗口 46 的三层账号模型一致）：

* **写库优先、环境变量兜底**：后台改过的值存 `service_settings`，没改过就沿用
  `TVK_*` 环境变量/代码默认。这样容器重建（环境变量不变）也不会丢管理员在页面上调过的值；
* **一处读取**：所有"默认值"都必须经这里取，禁止在业务代码里再写死 3 / 300 / 8；
* **可读可写可重置**：`snapshot()` 给页面展示"当前值 + 来源 + 环境变量默认"，
  `update()` 只接受白名单键，`reset()` 删掉覆盖值回到兜底。

键名一览（与 `DEFAULTS` 一一对应）：

| 分组 | 键 | 含义 |
|---|---|---|
| 应用版本 | `app_version` / `app_version_code` | 模拟客户端的版本名 / 构建号，用于 cKey、取流与登录 |
| 服务用户 | `app_default_max_devices` | 新用户默认设备授权数（0=不限） |
| 服务用户 | `app_default_parse_limit` | 每周期解析次数（0=禁止解析） |
| 服务用户 | `app_default_quota_reset` | 额度重置规则 daily/weekly/monthly |
| 服务用户 | `app_default_expire_days` | 新用户有效期（天，0=永久） |
| 用户配额上限 | `app_user_max_devices_limit` | 增量兑换可提升到的设备数上限 |
| 用户配额上限 | `app_user_max_parse_limit` | 增量兑换可提升到的解析次数上限 |
| 后台账号 | `admin_min_password` | 后台账号最小口令长度 |
| 后台账号 | `admin_allow_delete_last` | 是否允许删除最后一个后台账号 |
| 账号池 | `keepalive_enabled` / `keepalive_interval` / `keepalive_lead` | 保活开关与节奏 |
| 服务开关 | `gateway_mode` | 网关路由模式（生效范围见 `RESTART_KEYS`） |
| 上游代理 | `upstream_proxy` | 后台请求上游使用的出站代理，留空直连 |
"""
from __future__ import annotations

import sqlite3
import os
import re
from typing import Any

from . import db
from .config import (
    APP_DEFAULT_MAX_DEVICES,
    APP_VERSION_CODE,
    APP_VERSION_NAME,
    KEEPALIVE_ENABLED,
    KEEPALIVE_INTERVAL,
    KEEPALIVE_LEAD,
    PARSE_RECORD_RETENTION_DAYS,
    UPSTREAM_PROXY,
)

#: 每周期解析次数的兜底值（此前在 appusers.register 里写死成 300，这里收编）
DEFAULT_PARSE_LIMIT = 300
#: 后台账号最小口令长度的兜底值（此前写死在 admin.py）
DEFAULT_ADMIN_MIN_PASSWORD = 8
#: 新服务用户默认有效期天数（0 = 永久）
DEFAULT_EXPIRE_DAYS = 0
#: 兑换码提升用户配额的兜底上限，与此前账号字段的绝对边界一致。
DEFAULT_USER_MAX_DEVICES_LIMIT = 10000
DEFAULT_USER_MAX_PARSE_LIMIT = 1_000_000

QUOTA_RESETS = ("daily", "weekly", "monthly")
GATEWAY_MODES = ("vip_only", "all")

#: `gateway_mode` 的选项说明。`vip_only` 的两个直连条件是**与**关系：
#: 内容免费 **且** 清晰度不需要会员（见 `config.DEFINITIONS[*]["level"]`，当前 sd/hd/shd）
#: → 客户端直连上游；其余全部走后台。免费片的 1080P/4K 同样要会员，那种情况走后台。
GATEWAY_MODE_CHOICES: dict[str, str] = {
    "vip_only": (
        "vip_only = 免费内容 + 不需要会员的清晰度由客户端直接请求上游，不经过后台；"
        "会员内容与会员清晰度（1080P/4K）走后台"
    ),
    "all": "all = 全部经后台（免费内容也代取，后台连不上就什么都看不了）",
}

#: 改了需要重启才完全生效的键（页面会给出提示）
RESTART_KEYS: set[str] = set()

#: 键 -> (默认值, 最小值, 最大值)；None 表示不设上下限
_INT_SPEC: dict[str, tuple[int, int | None, int | None]] = {
    "app_register_enabled": (1, 0, 1),
    "app_register_code_required": (0, 0, 1),
    "app_register_ip_limit": (0, 0, 1000000),
    "app_register_ip_window_hours": (24, 1, 87600),
    "app_register_device_limit": (0, 0, 10000),
    "app_oauth_enabled": (0, 0, 1),
    "app_oauth_register_enabled": (1, 0, 1),
    "app_oauth_default_max_devices": (APP_DEFAULT_MAX_DEVICES, 0, 100),
    "app_oauth_default_parse_limit": (DEFAULT_PARSE_LIMIT, 0, 1000000),
    "app_oauth_default_expire_days": (DEFAULT_EXPIRE_DAYS, 0, 3650),
    "app_default_max_devices": (APP_DEFAULT_MAX_DEVICES, 0, 100),
    "app_default_parse_limit": (DEFAULT_PARSE_LIMIT, 0, 1000000),
    "app_default_expire_days": (DEFAULT_EXPIRE_DAYS, 0, 3650),
    "app_user_max_devices_limit": (DEFAULT_USER_MAX_DEVICES_LIMIT, 1, DEFAULT_USER_MAX_DEVICES_LIMIT),
    "app_user_max_parse_limit": (DEFAULT_USER_MAX_PARSE_LIMIT, 1, DEFAULT_USER_MAX_PARSE_LIMIT),
    "app_history_limit": (50, 1, 1000),
    "parse_record_retention_days": (PARSE_RECORD_RETENTION_DAYS, 1, 3650),
    "admin_min_password": (DEFAULT_ADMIN_MIN_PASSWORD, 6, 128),
    "admin_allow_delete_last": (0, 0, 1),
    "keepalive_enabled": (1 if KEEPALIVE_ENABLED else 0, 0, 1),
    "keepalive_interval": (KEEPALIVE_INTERVAL, 30, 86400),
    "keepalive_lead": (KEEPALIVE_LEAD, 60, 7 * 86400),
}
_SELECT_SPEC: dict[str, tuple[str, tuple[str, ...]]] = {
    "upstream_proxy_type": (os.getenv("TVK_UPSTREAM_PROXY_TYPE", "direct"), ("direct", "ordinary", "relay")),
    "upstream_proxy_mode": (os.getenv("TVK_UPSTREAM_PROXY_MODE", "proxy_only"), ("proxy_first", "direct_first", "proxy_only")),
    "app_oauth_default_quota_reset": ("daily", QUOTA_RESETS),
    "app_default_quota_reset": ("daily", QUOTA_RESETS),
    "gateway_mode": ("vip_only", GATEWAY_MODES),
}
_TEXT_SPEC = {
    # 模拟客户端版本，而不是本项目代码版本（后者见 code_version.py）。
    "app_version": (APP_VERSION_NAME, 64),
    "app_version_code": (APP_VERSION_CODE, 20),
    "upstream_relay_agent": (os.getenv("TVK_UPSTREAM_RELAY_AGENT", "cloud-1"), 64),
    "upstream_relay_token": (os.getenv("TVK_UPSTREAM_RELAY_TOKEN", ""), 256),
    "upstream_relay_url": (os.getenv("TVK_UPSTREAM_RELAY_URL", ""), 2048),
    "app_oauth_client_id": ("", 200),
    "app_oauth_client_secret": ("", 500),
    "app_oauth_redirect_uri": ("", 1000),
    "upstream_proxy": (UPSTREAM_PROXY, 2048),
}
SECRET_MASK = "********"
SECRET_KEYS = {"app_oauth_client_secret"}
_INT_SPEC["upstream_relay_timeout"] = (int(os.getenv("TVK_UPSTREAM_RELAY_TIMEOUT", "60")), 3, 300)
_INT_SPEC["upstream_relay_heartbeat"] = (15, 5, 60)
_INT_SPEC["upstream_relay_max_age"] = (0, 0, 86400)
OAUTH_CREDENTIAL_KEYS = {"app_oauth_client_id", "app_oauth_client_secret", "app_oauth_redirect_uri"}

#: 页面分组顺序：(分组, 说明, [键...])
GROUPS: list[tuple[str, str, list[str]]] = [
    ("应用版本", "模拟客户端时上报的版本参数；用于生成 cKey、取流、登录与签名，保存后新请求立即生效", [
        "app_version",
        "app_version_code",
    ]),
    ("观看记录同步", "所有服务用户的云端观看记录保留上限，修改后下次同步生效", [
        "app_history_limit",
    ]),
    ("注册方式与防重复注册", "限制适用于普通注册与第三方首次注册；管理员手动建号不受影响", [
        "app_register_enabled", "app_oauth_register_enabled", "app_register_code_required",
        "app_register_ip_limit", "app_register_ip_window_hours", "app_register_device_limit",
    ]),
    ("妖火第三方授权登录", "使用妖火 OAuth 2.0；保存后立即生效，关闭授权注册后已有关联账号仍可登录", [
        "app_oauth_enabled", "app_oauth_client_id", "app_oauth_client_secret", "app_oauth_redirect_uri",
        "app_oauth_default_max_devices", "app_oauth_default_parse_limit",
        "app_oauth_default_quota_reset", "app_oauth_default_expire_days",
    ]),
    ("服务用户默认值", "新建服务用户时表单的默认值；客户端注册不传参数时也用它", [
        "app_default_max_devices",
        "app_default_parse_limit",
        "app_default_quota_reset",
        "app_default_expire_days",
    ]),
    ("用户配额上限", "设备 / 解析增量兑换码可把账号提升到的最高配额；超出时只提升到上限并提示，已达上限不可继续兑换", [
        "app_user_max_devices_limit",
        "app_user_max_parse_limit",
    ]),
    ("后台账号策略", "只影响「账号管理」页里创建/删除管理员账号", [
        "admin_min_password",
        "admin_allow_delete_last",
    ]),
    ("账号池保活", "定时续期节奏；真实扫码票只有 2 小时有效期，建议保持开启", [
        "keepalive_enabled",
        "keepalive_interval",
        "keepalive_lead",
    ]),
    ("上游代理", "后台请求上游时使用的出站代理；保存后新请求立即生效", [
        "upstream_proxy_type", "upstream_proxy_mode",
        "upstream_proxy",
        "upstream_relay_token",
    ]),
    ("服务开关", "网关模式与解析记录保留天数；改完立即生效", [
        "gateway_mode",
        "parse_record_retention_days",
    ]),
]

LABELS: dict[str, str] = {
    "app_version": "应用版本号（versionName）",
    "app_version_code": "应用构建号（versionCode）",
    "upstream_proxy_type": "代理方式",
    "upstream_proxy_mode": "连接策略",
    "upstream_relay_agent": "转发节点名称",
    "upstream_relay_token": "配对密钥",
    "upstream_relay_url": "程序连接服务器地址",
    "upstream_relay_timeout": "转发任务超时（秒）",
    "upstream_relay_heartbeat": "长连接心跳间隔（秒）",
    "upstream_relay_max_age": "空闲连接定期重连（秒）",
    "upstream_proxy": "上游代理地址",
    "app_register_enabled": "普通注册开关",
    "app_register_code_required": "注册必须提供注册码",
    "app_register_ip_limit": "同一 IP 最多注册账号数",
    "app_register_ip_window_hours": "IP 注册统计周期（小时）",
    "app_register_device_limit": "同一设备累计最多注册账号数",
    "app_oauth_enabled": "妖火授权登录开关",
    "app_oauth_register_enabled": "第三方授权注册开关",
    "app_oauth_client_id": "妖火 Client ID",
    "app_oauth_client_secret": "妖火 Client Secret",
    "app_oauth_redirect_uri": "妖火授权回调地址",
    "app_oauth_default_max_devices": "授权新用户默认设备数",
    "app_oauth_default_parse_limit": "授权新用户默认解析次数",
    "app_oauth_default_quota_reset": "授权新用户额度重置规则",
    "app_oauth_default_expire_days": "授权新用户有效天数",
    "app_default_max_devices": "默认设备授权数",
    "app_default_parse_limit": "默认每周期解析次数",
    "app_default_quota_reset": "默认额度重置规则",
    "app_default_expire_days": "默认账号有效期（天）",
    "app_user_max_devices_limit": "用户设备数上限",
    "app_user_max_parse_limit": "用户解析次数上限",
    "app_history_limit": "每用户最多保留观看记录数",
    "parse_record_retention_days": "解析记录保留天数",
    "admin_min_password": "后台账号最小密码长度",
    "admin_allow_delete_last": "允许删除最后一个后台账号",
    "keepalive_enabled": "自动保活开关",
    "keepalive_interval": "保活间隔（秒）",
    "keepalive_lead": "提前续期时长（秒）",
    "gateway_mode": "网关模式",
}

HINTS: dict[str, str] = {
    "app_version": "模拟的腾讯视频客户端版本，例如 9.04.90.32548；用于 cKey 载荷、getvinfo 的 appVer、登录请求与签名。不是后台显示的 GitHub 代码版本",
    "app_version_code": "同一客户端的数字构建号，例如 32548；用于登录与设备请求中的 versionCode / app-ver 参数",
    "app_history_limit": "默认 50，范围 1–1000；按最近观看时间保留，调小会删除超出的旧记录",
    "parse_record_retention_days": "默认 30 天，范围 1–3650；解析记录（含剧集名称与解析出的地址链接）按创建时间自动清理，改小后立即删除超期记录，改大只影响之后的保留期限",
    "upstream_proxy_type": "普通代理使用代理地址；专属程序由云电脑主动连接服务器，云电脑无需开放入站端口。仅影响后台上游请求",
    "upstream_proxy_mode": "网络错误、超时、HTTP 5xx 或 HTTP 200 且上游 s=f（带 em 字段，如地域版权限制 80.1）时尝试另一条路径；HTTP 4xx 不切换。每次最多尝试两条路径，失败重试可能重复发送请求",
    "upstream_relay_agent": "与程序 config.json 的 agent_id 一致；同一名称只允许一个在线程序",
    "upstream_relay_token": "仅新客户端首次连接使用。配对成功后自动下发并保存每个客户端独立的认证密钥；修改或清空配对密钥不影响已配对客户端，清空后暂停新配对。后台自动使用在线程序，可单独撤销客户端认证",
    "upstream_relay_url": "默认下载配置使用 WSS；可明确指定 ws://服务器:18711/upstream-relay 用于无 TLS 的部署。所有业务消息始终启用应用层加密，WSS 失败不自动降级",
    "upstream_relay_timeout": "单次转发任务的总超时，3–300 秒；同时受业务请求自身超时限制",
    "upstream_relay_heartbeat": "默认 15 秒；应用心跳与 WebSocket Ping 同时启用。须短于反代/CDN 的空闲超时；改后重新下载程序配置",
    "upstream_relay_max_age": "0 = 关闭；已知 CDN 连接总时长限制时可设为稍短的时间，到期且无在途任务或上游 WebSocket 会话时重连。心跳不能突破 CDN 的硬性时长限制；改后重新下载配置",
    "upstream_proxy": "支持 HTTP、HTTPS、SOCKS5 及 socks://Base64认证@主机:端口 分享链接。普通代理方式需填写地址；测试只检测所选路径，不使用失败回退",
    "app_register_enabled": "关闭后已有普通账号仍可密码登录",
    "app_register_code_required": "普通与第三方新用户均需有效注册码；也可使用积分码或套餐码注册并领取对应权益",
    "app_register_ip_limit": "0 = 不限制；只按服务端识别的访客 IP 统计，不信任客户端提交的 IP",
    "app_register_ip_window_hours": "统计最近多少小时内的成功注册；普通与授权注册合计",
    "app_register_device_limit": "0 = 不限制；1 = 同一设备只能注册一个账号。开启后注册必须提交稳定设备标识；解绑不清除注册记录",
    "app_oauth_enabled": "关闭后停止所有妖火授权登录及注册",
    "app_oauth_register_enabled": "关闭后禁止妖火用户首次建号，已有关联账号仍可授权登录",
    "app_oauth_client_id": "向妖火站点管理员申请",
    "app_oauth_client_secret": "仅保存在服务端；已保存时显示掩码，保留掩码即可沿用原值",
    "app_oauth_redirect_uri": "填写 https://你的域名/api/v1/app/oauth/yaohuo/callback，须与妖火登记值完全一致",
    "app_oauth_default_max_devices": "仅首次授权建号生效；0 = 不限",
    "app_oauth_default_parse_limit": "仅首次授权建号生效；0 = 禁止解析",
    "app_oauth_default_quota_reset": "按北京时间每日、每周一或每月一日 00:00 重置",
    "app_oauth_default_expire_days": "仅首次授权建号生效；0 = 永久",
    "app_default_max_devices": "0 = 不限；单个用户仍可在「服务用户」里单独调整",
    "app_default_parse_limit": "0 = 禁止解析；按周期计，用尽后需等下一周期",
    "app_default_quota_reset": "按北京时间每天/每周一/每月一日 00:00 重置",
    "app_default_expire_days": "0 = 永久有效",
    "app_user_max_devices_limit": "默认 10000 台，范围 1–10000；兑换码增量叠加后的有效设备数（免费/套餐基础 + 兑换增量）最多提升到该值，超出部分不增加并提示，已达上限不可继续兑换；基础设备不限的账号不再累加设备",
    "app_user_max_parse_limit": "默认 1000000 次，范围 1–1000000；指定解析周期（日/周/月）的总额度（免费/套餐基础 + 该周期兑换增量）最多提升到该值，超出部分不增加并提示，该周期已达上限不可继续兑换",
    "admin_min_password": "新建与重置后台账号时的最少位数",
    "admin_allow_delete_last": "关闭后至少保留一个管理员，避免把自己锁在后台外",
    "keepalive_enabled": "关闭后账号池不再自动续期，票过期只能重新扫码",
    "keepalive_interval": "守护线程多久检查一次（30-86400 秒）",
    "keepalive_lead": "剩余有效期低于它就去续期（60 秒 - 7 天）",
    "gateway_mode": GATEWAY_MODE_CHOICES["vip_only"] + "；" + GATEWAY_MODE_CHOICES["all"]
    + "。直连要同时满足「内容免费」与「清晰度不需要会员」两个条件",
}

ALL_KEYS = set(_INT_SPEC) | set(_SELECT_SPEC) | set(_TEXT_SPEC)


# ---------------------------------------------------------------------------
# 读取
# ---------------------------------------------------------------------------
def _coerce(key: str, raw: Any) -> Any:
    """把外部输入收敛成合法值；非法输入抛 ValueError（调用方转 400）。"""
    if key in _TEXT_SPEC:
        if not isinstance(raw, str) or len(raw) > _TEXT_SPEC[key][1]:
            raise ValueError(f"{LABELS[key]}须为文本且不超过 {_TEXT_SPEC[key][1]} 字")
        value = raw.strip()
        if key == "upstream_relay_agent" and not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", value):
            raise ValueError("转发节点名称须为 1–64 位字母、数字、点、下划线或短横线")
        if key == "upstream_relay_token" and value and (len(value) < 32 or any(c.isspace() or ord(c) < 32 for c in value)):
            raise ValueError("专属转发密钥须至少 32 字符，且不含空白或控制字符")
        if key == "upstream_relay_url" and value:
            from urllib.parse import urlsplit
            try:
                parsed = urlsplit(value)
                valid = (parsed.scheme in ("ws", "wss") and bool(parsed.hostname)
                         and parsed.path == "/upstream-relay" and not parsed.query and not parsed.fragment
                         and not parsed.username and not parsed.password
                         and (parsed.port is None or 0 < parsed.port <= 65535))
            except ValueError:
                valid = False
            if not valid or any(c.isspace() or ord(c) < 32 for c in value):
                raise ValueError("程序连接地址须为 ws(s)://服务器[:端口]/upstream-relay")
        if key == "upstream_proxy":
            from .upstream import validate_proxy
            value = validate_proxy(value)
            if len(value) > _TEXT_SPEC[key][1]:
                raise ValueError(f"上游代理地址转换后不能超过 {_TEXT_SPEC[key][1]} 字")
            return value
        if key == "app_version":
            if not re.fullmatch(r"[0-9]+(?:\.[0-9]+){2,4}", value):
                raise ValueError("应用版本号格式无效，应为 3–5 段数字，例如 9.04.90.32548")
        if key == "app_version_code":
            if not re.fullmatch(r"[0-9]{1,12}", value):
                raise ValueError("应用构建号须为 1–12 位数字，例如 32548")
        if key == "app_oauth_redirect_uri" and value:
            from urllib.parse import urlsplit
            parsed = urlsplit(value)
            if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                    or parsed.query or parsed.fragment or parsed.path != "/api/v1/app/oauth/yaohuo/callback"):
                raise ValueError("授权回调地址须为 HTTPS，路径为 /api/v1/app/oauth/yaohuo/callback，且不带查询参数")
        return value
    if key in _SELECT_SPEC:
        default, choices = _SELECT_SPEC[key]
        value = str(raw if raw is not None else default).strip().lower()
        if value not in choices:
            raise ValueError(f"{LABELS[key]}只能是 {' / '.join(choices)}")
        return value
    default, low, high = _INT_SPEC[key]
    if isinstance(raw, bool):
        value = 1 if raw else 0
    else:
        try:
            value = int(str(raw).strip())
        except (TypeError, ValueError):
            raise ValueError(f"{LABELS[key]}必须是整数") from None
    if low is not None and value < low:
        raise ValueError(f"{LABELS[key]}不能小于 {low}")
    if high is not None and value > high:
        raise ValueError(f"{LABELS[key]}不能大于 {high}")
    return value


def get(key: str, fallback: Any = None) -> Any:
    """读一个设置：库里有就用库里的，否则用兜底值。"""
    if key not in ALL_KEYS:
        return fallback
    default = env_default(key)
    if key.startswith("upstream_"):
        try:
            saved = db.row("SELECT value FROM service_settings WHERE key=?", (key,))
        except sqlite3.OperationalError as exc:
            # Protocol tools can create an outbound client before app startup.
            if "no such table: service_settings" not in str(exc):
                raise
            saved = None
        if key == "upstream_proxy_type" and saved is None and not os.getenv("TVK_UPSTREAM_PROXY_TYPE"):
            return "ordinary" if get("upstream_proxy") else "direct"
        raw = saved["value"] if saved else default
        return _coerce(key, raw)
    raw = db.setting(key, "")
    if str(raw).strip() == "":
        return default if fallback is None else fallback
    try:
        return _coerce(key, raw)
    except ValueError:
        # 库里存了脏值（手工改库/旧版本）：回落到兜底，不抛错
        return default


def source_of(key: str) -> str:
    """这个键的当前值来自哪里：override（后台设置）/ env（环境变量默认）。"""
    if key.startswith("upstream_"):
        return "override" if db.row("SELECT 1 FROM service_settings WHERE key=?", (key,)) else "env"
    return "override" if str(db.setting(key, "")).strip() != "" else "env"


def env_default(key: str) -> Any:
    """环境变量/代码给出的兜底值（页面上显示为"默认"）。"""
    if key in _SELECT_SPEC:
        return _SELECT_SPEC[key][0]
    if key in _TEXT_SPEC:
        return _TEXT_SPEC[key][0]
    return _INT_SPEC[key][0]


# ---------------------------------------------------------------------------
# 业务默认值（各处统一从这里取，禁止再写死）
# ---------------------------------------------------------------------------
def app_version() -> str:
    """当前模拟客户端 versionName；cKey / getvinfo / 登录等统一从这里取。"""
    return str(get("app_version"))


def app_version_code() -> str:
    """当前模拟客户端 versionCode（数字构建号，以文本返回便于签名/请求头）。"""
    return str(get("app_version_code"))


def app_default_max_devices() -> int:
    return int(get("app_default_max_devices"))


def app_default_parse_limit() -> int:
    return int(get("app_default_parse_limit"))


def app_default_quota_reset() -> str:
    return str(get("app_default_quota_reset"))


def app_default_expire_days() -> int:
    return int(get("app_default_expire_days"))


def user_max_devices_limit() -> int:
    return int(get("app_user_max_devices_limit"))


def user_max_parse_limit() -> int:
    return int(get("app_user_max_parse_limit"))


def user_quota_limits(cur=None) -> tuple[int, int]:
    """Return (max devices, max parse limit) for incremental redemptions.

    When called inside a redemption transaction, read through its cursor so the
    limits come from the same SQLite snapshot without opening another connection.
    """
    if cur is None:
        return user_max_devices_limit(), user_max_parse_limit()
    values = []
    for key in ("app_user_max_devices_limit", "app_user_max_parse_limit"):
        row = cur.execute("SELECT value FROM service_settings WHERE key=?", (key,)).fetchone()
        raw = row["value"] if row is not None else ""
        if str(raw).strip() == "":
            values.append(_INT_SPEC[key][0])
            continue
        try:
            values.append(_coerce(key, raw))
        except ValueError:
            values.append(_INT_SPEC[key][0])
    return int(values[0]), int(values[1])


def admin_min_password() -> int:
    return int(get("admin_min_password"))


def admin_allow_delete_last() -> bool:
    return bool(int(get("admin_allow_delete_last")))


def gateway_mode() -> str:
    """生效中的网关模式：环境变量显式给了就用环境变量（部署声明），否则用设置。"""
    import os

    env = os.getenv("TVK_GATEWAY_MODE", "").strip().lower()
    if env in GATEWAY_MODES:
        return env
    return str(get("gateway_mode"))


# ---------------------------------------------------------------------------
# 写入 / 重置
# ---------------------------------------------------------------------------
def update(values: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """批量写设置。返回 (最新快照, 需要重启的键)。整批先校验，有一条非法就整批拒绝。"""
    values = values or {}
    oauth_enabled = get("app_oauth_enabled")
    if "app_oauth_enabled" in values:
        try:
            oauth_enabled = _coerce("app_oauth_enabled", values["app_oauth_enabled"])
        except ValueError:
            pass  # Report this together with the other validation errors below.
    clean: dict[str, Any] = {}
    errors: list[str] = []
    for key, raw in values.items():
        if key not in ALL_KEYS:
            errors.append(f"未知设置项：{key}")
            continue
        # Keep cached admin pages that submit a masked proxy or pairing key compatible.
        if (key in SECRET_KEYS or key in {"upstream_proxy", "upstream_relay_token"}) and raw == SECRET_MASK:
            continue
        # Older cached admin pages rendered every input as a number, sending 0
        # (or null) for empty OAuth credentials. Ignore these while OAuth is off;
        # an explicit empty string still clears a saved credential.
        if key in OAUTH_CREDENTIAL_KEYS and not oauth_enabled and (raw is None or (type(raw) in (int, float) and raw == 0)):
            continue
        try:
            clean[key] = _coerce(key, raw)
        except ValueError as exc:
            errors.append(str(exc))
    if not errors and oauth_enabled and ({"app_oauth_enabled"} | OAUTH_CREDENTIAL_KEYS) & set(clean):
        missing = [LABELS[key] for key in _TEXT_SPEC if key in OAUTH_CREDENTIAL_KEYS and not clean.get(key, get(key))]
        if missing:
            errors.append("开启妖火授权登录时请填写：" + "、".join(missing))
    if not errors and "upstream_proxy_type" in clean:
        if clean["upstream_proxy_type"] == "ordinary" and not clean.get("upstream_proxy", get("upstream_proxy")):
            errors.append("普通代理方式请填写上游代理地址")
        if (clean["upstream_proxy_type"] == "relay" and not clean.get("upstream_relay_token", get("upstream_relay_token"))
                and not db.row("SELECT 1 FROM relay_clients WHERE paired_at>0 AND revoked_at=0 LIMIT 1")):
            errors.append("专属程序转发请先生成或填写配对密钥")
    if errors:
        raise ValueError("；".join(errors))
    with db.cursor() as cur:
        for key, value in clean.items():
            cur.execute("INSERT INTO service_settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))
    if "parse_record_retention_days" in clean:
        # 缩短保留期后立刻清理已超期记录，页面无需等下一次解析才生效。
        try:
            from . import parse_records

            parse_records.purge_expired()
        except Exception:  # noqa: BLE001
            pass
    return snapshot(), sorted(RESTART_KEYS & set(clean))


def reset(keys: list[str] | None = None) -> dict[str, Any]:
    """清掉覆盖值，回到环境变量/代码默认。不传 keys 就全部重置。"""
    targets = [k for k in (keys or sorted(ALL_KEYS)) if k in ALL_KEYS]
    if targets:
        marks = ",".join("?" * len(targets))
        db.execute(f"DELETE FROM service_settings WHERE key IN ({marks})", targets)
    if "parse_record_retention_days" in targets or not keys:
        try:
            from . import parse_records

            parse_records.purge_expired()
        except Exception:  # noqa: BLE001
            pass
    return snapshot()


# ---------------------------------------------------------------------------
# 页面快照
# ---------------------------------------------------------------------------
#: 页面下拉框每项的中文说明：(键 -> {值: 文案})。值不在这里就原样显示。
CHOICE_LABELS: dict[str, dict[str, str]] = {
    "upstream_proxy_type": {"direct": "直连", "ordinary": "普通代理", "relay": "专属程序转发"},
    "upstream_proxy_mode": {"proxy_first": "优先代理，失败直连", "direct_first": "优先直连，失败代理", "proxy_only": "只通过代理"},
    "gateway_mode": GATEWAY_MODE_CHOICES,
}


def _choice_labels(key: str) -> dict[str, str]:
    return dict(CHOICE_LABELS.get(key) or {})


def _item(key: str) -> dict[str, Any]:
    toggle = key in {"app_register_enabled", "app_register_code_required", "app_oauth_enabled", "app_oauth_register_enabled"}
    return {
        "key": key,
        "label": LABELS.get(key, key),
        "hint": HINTS.get(key, ""),
        "value": SECRET_MASK if key in SECRET_KEYS and get(key) else get(key),
        "default": SECRET_MASK if key in SECRET_KEYS and env_default(key) else env_default(key),
        "source": source_of(key),
        "type": "select" if key in _SELECT_SPEC or toggle else "password" if key in SECRET_KEYS else "text" if key in _TEXT_SPEC else "int",
        "minimum": _INT_SPEC[key][1] if key in _INT_SPEC else None,
        "maximum": _INT_SPEC[key][2] if key in _INT_SPEC else None,
        "choices": [0, 1] if toggle else list(_SELECT_SPEC[key][1]) if key in _SELECT_SPEC else [],
        "choice_labels": {"0": "关闭", "1": "开启"} if toggle else _choice_labels(key),
        "max_length": _TEXT_SPEC[key][1] if key in _TEXT_SPEC else None,
        "restart": key in RESTART_KEYS,
    }


def snapshot() -> dict[str, Any]:
    """给「系统设置」页：分组 + 每项的当前值/默认值/来源 + 生效中的服务开关。"""
    groups = []
    for name, desc, keys in GROUPS:
        groups.append({"name": name, "desc": desc, "items": [_item(k) for k in keys]})
    return {
        "groups": groups,
        "effective": {
            "gateway_mode": gateway_mode(),
            "keepalive_enabled": bool(int(get("keepalive_enabled"))),
            "app_version": app_version(),
            "app_version_code": app_version_code(),
        },
        "restart_keys": sorted(RESTART_KEYS),
    }
