"""SQLite 持久层：账号 / 令牌 / 设备 / 播放记录 / 解析任务 / 请求日志。

表结构对齐原客户端的本地数据模型（详见 docs/02、docs/06）：
    * 账号：uin + openid + login_type（1=QQ 2=WX 3=Phone），与原客户端
      `vid=? AND login_type=? AND uin=? AND openid=?` 的本地表一致
    * 令牌：vqq_access_token / vqq_refresh_token / vqq_openid / vqq_vuserid
"""
from __future__ import annotations

import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Any, Iterable

from .config import DB_PATH

_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    uin           TEXT,
    openid        TEXT,
    login_type    INTEGER NOT NULL,              -- 1=QQ 2=WX 3=PHONE
    nick          TEXT,
    avatar        TEXT,
    phone         TEXT,
    vuserid       TEXT,
    is_vip        INTEGER NOT NULL DEFAULT 0,
    vip_type      INTEGER NOT NULL DEFAULT 0,    -- 0=普通 1=VIP 2=SVIP
    vip_expire_at INTEGER,
    status        INTEGER NOT NULL DEFAULT 1,    -- 1=正常 0=封禁
    created_at    INTEGER NOT NULL,
    last_login_at INTEGER,
    remark        TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_users_identity ON users(login_type, IFNULL(uin,''), IFNULL(openid,''));

CREATE TABLE IF NOT EXISTS tokens (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id            INTEGER NOT NULL,
    access_token       TEXT NOT NULL UNIQUE,
    refresh_token      TEXT NOT NULL UNIQUE,
    expire_at          INTEGER NOT NULL,
    refresh_expire_at  INTEGER NOT NULL,
    device_id          TEXT,
    guid               TEXT,
    sdtfrom            TEXT,
    platform           TEXT,
    app_ver            TEXT,
    created_at         INTEGER NOT NULL,
    refreshed_at       INTEGER,
    refresh_count      INTEGER NOT NULL DEFAULT 0,
    revoked            INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY(user_id) REFERENCES users(id)
);
CREATE INDEX IF NOT EXISTS ix_tokens_user ON tokens(user_id);

CREATE TABLE IF NOT EXISTS devices (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id   TEXT UNIQUE NOT NULL,
    guid        TEXT,
    model       TEXT,
    os_ver      TEXT,
    app_ver     TEXT,
    ip          TEXT,
    last_seen   INTEGER,
    first_seen  INTEGER
);

-- ---------------------------------------------------------------------------
-- 设备身份：一个账号/一台设备 = 一组 guid/devid/qimei36/qimei16/model/platform/sdtfrom
--   * 只生成一次，登录（AuthCenter/Login）、续期、getvinfo、ckey 全部复用；
--   * qimei36 必须是 36 位 hex（真实注册或显式回退），禁止用 guid 截断兜底。
--   详见 docs/38。
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS device_identities (
    guid         TEXT PRIMARY KEY,
    devid        TEXT NOT NULL,
    qimei36      TEXT,
    qimei16      TEXT,
    model        TEXT,
    os_ver       TEXT,
    platform     TEXT,
    sdtfrom      TEXT,
    app_ver      TEXT,
    owner        TEXT,                 -- login:1:160134033 / qr:qq:xxx / import:xxx
    qimei_source TEXT,                 -- ola / local / explicit / legacy
    created_at   INTEGER NOT NULL,
    last_seen    INTEGER
);
CREATE INDEX IF NOT EXISTS ix_di_owner ON device_identities(owner);

-- owner 别名：同一台设备可能被 uin / openid / 手机号等多个账号标识命中，
-- 全部映射到同一个 guid，避免换个标识就变成“新设备”。
CREATE TABLE IF NOT EXISTS device_identity_owners (
    owner      TEXT PRIMARY KEY,
    guid       TEXT NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_dio_guid ON device_identity_owners(guid);

CREATE TABLE IF NOT EXISTS play_records (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER,
    vid        TEXT NOT NULL,
    cid        TEXT,
    title      TEXT,
    defn       TEXT,
    duration   INTEGER DEFAULT 0,
    position   INTEGER DEFAULT 0,
    ip         TEXT,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_play_user ON play_records(user_id);

CREATE TABLE IF NOT EXISTS parse_tasks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    source      TEXT NOT NULL,
    share_url   TEXT NOT NULL,
    platform    TEXT,
    vid         TEXT,
    cid         TEXT,
    title       TEXT,
    defn        TEXT,
    status      TEXT NOT NULL,        -- success / failed
    cost_ms     INTEGER,
    error       TEXT,
    result_json TEXT,
    ip          TEXT,
    created_at  INTEGER NOT NULL,
    cache_hit   INTEGER NOT NULL DEFAULT 0,
    cache_age   INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_parse_vid ON parse_tasks(vid);

CREATE TABLE IF NOT EXISTS request_logs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         INTEGER NOT NULL,
    method     TEXT,
    path       TEXT,
    status     INTEGER,
    cost_ms    INTEGER,
    ip         TEXT,
    ua         TEXT,
    req        TEXT,
    resp       TEXT,
    tag        TEXT
);
CREATE INDEX IF NOT EXISTS ix_logs_ts ON request_logs(ts);

CREATE TABLE IF NOT EXISTS catalog (
    vid        TEXT PRIMARY KEY,
    cid        TEXT,
    title      TEXT,
    cover      TEXT,
    category   TEXT,
    year       INTEGER,
    episode    INTEGER,
    duration   INTEGER,
    vip_only   INTEGER DEFAULT 0,
    tags       TEXT
);

CREATE TABLE IF NOT EXISTS admins (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    username   TEXT UNIQUE NOT NULL,
    password   TEXT NOT NULL,     -- sha256(salt+pwd)
    salt       TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    last_login INTEGER,
    remark     TEXT
);

-- ---------------------------------------------------------------------------
-- 扫码登录 / 账号池 / 客户端网关
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS qr_sessions (
    id           TEXT PRIMARY KEY,          -- 二维码会话 id
    kind         TEXT NOT NULL,             -- qq / wx
    state        TEXT NOT NULL,             -- pending / scanned / confirmed / canceled / expired
    payload      TEXT,                      -- 二维码内容（确认页 URL）
    hint         TEXT,                      -- 展示用口令
    scan_uin     TEXT,
    scan_nick    TEXT,
    scan_avatar  TEXT,
    account_id   INTEGER,
    ip           TEXT,
    created_at   INTEGER NOT NULL,
    expire_at    INTEGER NOT NULL,
    scanned_at   INTEGER,
    confirmed_at INTEGER,
    login_context TEXT                      -- JSON：重新登录目标 / 指定设备码 / 冻结的原设备身份
);

CREATE TABLE IF NOT EXISTS accounts (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    source           TEXT,                  -- qr-qq / qr-wx / manual
    login_type       INTEGER NOT NULL,      -- 1=QQ 2=WX 3=PHONE
    uin              TEXT,
    openid           TEXT,
    nick             TEXT,
    avatar           TEXT,
    vuserid          TEXT,
    access_token     TEXT,
    refresh_token    TEXT,
    openid_token     TEXT,
    expire_at        INTEGER,
    refresh_expire_at INTEGER,
    is_vip           INTEGER DEFAULT 0,
    vip_type         INTEGER DEFAULT 0,
    guid             TEXT,
    devid            TEXT,
    device_model     TEXT,
    platform         TEXT,
    sdtfrom          TEXT,
    status           INTEGER NOT NULL DEFAULT 1,   -- 1 启用 0 停用 -1 失效
    health           INTEGER NOT NULL DEFAULT 100, -- 旧版分数，仅保留迁移兼容
    success_count    INTEGER NOT NULL DEFAULT 0,
    fail_count       INTEGER NOT NULL DEFAULT 0,
    last_error       TEXT,
    last_used_at     INTEGER,
    last_refresh_at  INTEGER,
    created_at       INTEGER NOT NULL,
    remark           TEXT,
    user_id          INTEGER
);
CREATE INDEX IF NOT EXISTS ix_accounts_status ON accounts(status, health);

CREATE TABLE IF NOT EXISTS account_playback_hours (
    account_id     INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    hour_start     INTEGER NOT NULL,
    success_count  INTEGER NOT NULL DEFAULT 0,
    fail_count     INTEGER NOT NULL DEFAULT 0,
    excluded_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(account_id, hour_start)
);
CREATE INDEX IF NOT EXISTS ix_account_playback_hour ON account_playback_hours(hour_start);

CREATE TABLE IF NOT EXISTS login_payloads (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    at           INTEGER NOT NULL,
    source       TEXT NOT NULL,          -- tv-qr / web-qr / client-login / manual
    domain       TEXT,                   -- tv / web / app（凭据所属域）
    ident        TEXT,                   -- openid / uin / vuserid
    payload_json TEXT NOT NULL,          -- 完整原始报文（不做任何裁剪）
    tokens_json  TEXT,                   -- 提取出的票据集合（完整）
    account_id   INTEGER,
    note         TEXT
);
CREATE INDEX IF NOT EXISTS ix_payload_at ON login_payloads(at);

CREATE TABLE IF NOT EXISTS api_keys (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    name         TEXT NOT NULL,
    key          TEXT UNIQUE NOT NULL,
    status       INTEGER NOT NULL DEFAULT 1,
    quota        INTEGER NOT NULL DEFAULT 0,     -- 0 = 不限
    used         INTEGER NOT NULL DEFAULT 0,
    created_at   INTEGER NOT NULL,
    last_used_at INTEGER,
    remark       TEXT
);

CREATE TABLE IF NOT EXISTS gateway_logs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          INTEGER NOT NULL,
    api_key_id  INTEGER,
    account_id  INTEGER,
    action      TEXT,                     -- vinfo / parse / refresh
    vid         TEXT,
    status      TEXT,                     -- success / failed
    cost_ms     INTEGER,
    upstream    TEXT,                     -- live / cache
    error       TEXT,
    req         TEXT,
    resp        TEXT,
    ip          TEXT,
    app_user_id INTEGER,                  -- 服务用户（用户令牌鉴权时）
    device_id   TEXT                      -- 客户端设备标识
);
CREATE INDEX IF NOT EXISTS ix_gwlogs_ts ON gateway_logs(ts);

-- ---------------------------------------------------------------------------
-- 解析缓存：每个视频（按 scope）只保留一份结果
--   scope=parse   : /api/v1/parse/* 的完整响应
--   scope=gateway : /api/v1/gateway/vinfo 的归一化 data（会员走账号池）
--   scope=free    : 免费内容直连解析结果
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS parse_cache (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    scope       TEXT NOT NULL DEFAULT 'parse',
    vid         TEXT NOT NULL,
    cid         TEXT,
    title       TEXT,
    defn        TEXT,
    source      TEXT,
    account_id  INTEGER,
    result_json TEXT NOT NULL,
    created_at  INTEGER NOT NULL,
    expires_at  INTEGER NOT NULL,
    hit_count   INTEGER NOT NULL DEFAULT 0,
    last_hit_at INTEGER,
    UNIQUE(scope, vid, defn)
);
CREATE INDEX IF NOT EXISTS ix_parse_cache_exp ON parse_cache(expires_at);

-- ---------------------------------------------------------------------------
-- 服务用户（复刻服务的终端用户，不是腾讯账号）
--   注册 → 登录 → 每账号可授权 N 台设备；超配额需先解绑旧设备。
--   与 users（腾讯账号）完全独立，避免和账号池概念混淆。
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS app_users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT UNIQUE NOT NULL,
    password      TEXT NOT NULL,              -- sha256(salt + password)
    salt          TEXT NOT NULL,
    nick          TEXT,
    phone         TEXT,
    email         TEXT,
    status        INTEGER NOT NULL DEFAULT 1, -- 1=正常 0=停用
    max_devices   INTEGER NOT NULL DEFAULT 3, -- 0=不限
    expire_at     INTEGER,                    -- 账号到期时间（NULL=永久）
    remark        TEXT,
    request_count INTEGER NOT NULL DEFAULT 0,
    created_at    INTEGER NOT NULL,
    updated_at    INTEGER,
    last_login_at INTEGER,
    last_login_ip TEXT
);
CREATE INDEX IF NOT EXISTS ix_app_users_status ON app_users(status);

CREATE TABLE IF NOT EXISTS app_sessions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL,
    token       TEXT UNIQUE NOT NULL,
    device_id   TEXT,
    ip          TEXT,
    ua          TEXT,
    created_at  INTEGER NOT NULL,
    expire_at   INTEGER NOT NULL,
    revoked     INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY(user_id) REFERENCES app_users(id)
);
CREATE INDEX IF NOT EXISTS ix_app_sessions_user ON app_sessions(user_id);

CREATE TABLE IF NOT EXISTS app_devices (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL,
    device_id   TEXT NOT NULL,
    qimei       TEXT,                        -- QIMEI36（设备级标识，重装不变；可为空）
    name        TEXT,
    model       TEXT,
    platform    TEXT,
    default_defn TEXT,                       -- 设备默认清晰度（客户端未指定时使用）
    max_defn     TEXT,                       -- 设备清晰度上限（空=不限制）
    status      INTEGER NOT NULL DEFAULT 1,   -- 1=已授权 0=已撤销
    first_seen  INTEGER NOT NULL,
    last_seen   INTEGER,
    last_ip     TEXT,
    remark      TEXT,
    UNIQUE(user_id, device_id),
    FOREIGN KEY(user_id) REFERENCES app_users(id)
);
CREATE INDEX IF NOT EXISTS ix_app_devices_user ON app_devices(user_id);

CREATE TABLE IF NOT EXISTS device_matches (
    code TEXT PRIMARY KEY, device_id TEXT NOT NULL, secret_hash TEXT NOT NULL,
    created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL, user_id INTEGER, bound_at INTEGER
);
CREATE INDEX IF NOT EXISTS ix_matches_device ON device_matches(device_id, expires_at);

-- 未授权设备（官方客户端只改域名后打过来、又不带任何凭据）。
--   device_key = 识别来源 + 设备号（guid:/install:/qimei:/ip:），一台设备一行；
--   code       = 展示给用户/客户端的激活码（8 位，30 分钟有效，可续期）；
--   用户在同局域网的用户中心看到这些行并授权，或输入激活码绑定。
CREATE TABLE IF NOT EXISTS pending_devices (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    device_key   TEXT NOT NULL UNIQUE,
    device_id    TEXT NOT NULL,               -- 原始设备号（guid/install_id/qimei/ip:…）
    qimei        TEXT,                        -- 请求里的 QIMEI36（设备级，可为空）
    source       TEXT NOT NULL DEFAULT '',    -- guid / install / xdevice / qimei / ckey / ip
    ip           TEXT,
    ua           TEXT,
    platform     TEXT,
    model        TEXT,
    osver        TEXT,
    manufacturer TEXT,
    screeninfo   TEXT,
    last_path    TEXT,
    hits         INTEGER NOT NULL DEFAULT 0,
    code         TEXT,
    code_expires INTEGER,
    first_seen   INTEGER NOT NULL,
    last_seen    INTEGER NOT NULL,
    bound_user_id INTEGER,
    bound_at     INTEGER
);
CREATE INDEX IF NOT EXISTS ix_pending_last_seen ON pending_devices(last_seen);
CREATE INDEX IF NOT EXISTS ix_pending_code ON pending_devices(code);
CREATE TABLE IF NOT EXISTS parse_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, username TEXT, device_id TEXT,
    api_key_id INTEGER, source TEXT, vid TEXT, cid TEXT, title TEXT,
    links_json TEXT NOT NULL DEFAULT '[]',   -- 本次解析出的地址链接 [{defn,label,url}]
    cache_hit INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL, error TEXT,
    charged INTEGER NOT NULL DEFAULT 0, cost_ms INTEGER, created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_records_user ON parse_records(user_id, id DESC);
CREATE INDEX IF NOT EXISTS ix_records_time ON parse_records(created_at);
CREATE TABLE IF NOT EXISTS service_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS relay_clients (
    agent_id TEXT PRIMARY KEY, key_hash TEXT NOT NULL,
    created_at INTEGER NOT NULL, paired_at INTEGER NOT NULL DEFAULT 0,
    last_connected_at INTEGER NOT NULL DEFAULT 0, revoked_at INTEGER NOT NULL DEFAULT 0
);

-- 积分、套餐及兑换记录均独立保存；删除用户后保留审计记录。
CREATE TABLE IF NOT EXISTS subscription_plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
    price_points INTEGER NOT NULL CHECK(price_points>=0), duration_days INTEGER NOT NULL CHECK(duration_days>0),
    max_devices INTEGER NOT NULL CHECK(max_devices>=0), parse_limit INTEGER NOT NULL CHECK(parse_limit>=0),
    quota_reset TEXT NOT NULL CHECK(quota_reset IN ('daily','weekly','monthly')),
    status INTEGER NOT NULL DEFAULT 1 CHECK(status IN (0,1)), created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS point_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER REFERENCES app_users(id) ON DELETE SET NULL,
    username TEXT NOT NULL, amount INTEGER NOT NULL, balance INTEGER NOT NULL CHECK(balance>=0),
    kind TEXT NOT NULL, remark TEXT NOT NULL DEFAULT '', actor TEXT NOT NULL, request_key TEXT,
    created_at INTEGER NOT NULL, UNIQUE(user_id,request_key)
);
CREATE INDEX IF NOT EXISTS ix_point_ledger_user ON point_ledger(user_id,id DESC);
CREATE TABLE IF NOT EXISTS user_subscriptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER REFERENCES app_users(id) ON DELETE SET NULL,
    username TEXT NOT NULL, plan_id INTEGER NOT NULL REFERENCES subscription_plans(id),
    plan_json TEXT NOT NULL, source TEXT NOT NULL, points_paid INTEGER NOT NULL DEFAULT 0,
    start_at INTEGER NOT NULL, expire_at INTEGER NOT NULL, actor TEXT NOT NULL,
    request_key TEXT, created_at INTEGER NOT NULL, UNIQUE(user_id,request_key)
);
CREATE INDEX IF NOT EXISTS ix_subscriptions_user ON user_subscriptions(user_id,id DESC);
CREATE TABLE IF NOT EXISTS redemption_codes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, code_hash TEXT UNIQUE NOT NULL, code_hint TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('points','plan','registration','quota')), points INTEGER NOT NULL DEFAULT 0,
    add_devices INTEGER NOT NULL DEFAULT 0 CHECK(add_devices>=0),
    add_parse_limit INTEGER NOT NULL DEFAULT 0 CHECK(add_parse_limit>=0),
    parse_period TEXT NOT NULL DEFAULT 'daily' CHECK(parse_period IN ('daily','weekly','monthly')),
    plan_id INTEGER REFERENCES subscription_plans(id), plan_json TEXT, batch TEXT NOT NULL,
    status INTEGER NOT NULL DEFAULT 1 CHECK(status IN (0,1)), expires_at INTEGER,
    redeemed_by INTEGER REFERENCES app_users(id) ON DELETE SET NULL, redeemed_username TEXT, redeemed_at INTEGER,
    actor TEXT NOT NULL, created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_redemption_codes_batch ON redemption_codes(batch,id DESC);
CREATE TABLE IF NOT EXISTS redemption_uses (
    id INTEGER PRIMARY KEY AUTOINCREMENT, code_id INTEGER NOT NULL REFERENCES redemption_codes(id) ON DELETE CASCADE,
    user_id INTEGER REFERENCES app_users(id) ON DELETE SET NULL, username TEXT NOT NULL,
    purpose TEXT NOT NULL, created_at INTEGER NOT NULL, UNIQUE(code_id,user_id)
);
CREATE TABLE IF NOT EXISTS app_registrations (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER REFERENCES app_users(id) ON DELETE SET NULL,
    username TEXT NOT NULL, source TEXT NOT NULL, ip TEXT NOT NULL, device_id TEXT NOT NULL, created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_app_registration_ip ON app_registrations(ip,created_at);
CREATE INDEX IF NOT EXISTS ix_app_registration_device ON app_registrations(device_id);
CREATE TABLE IF NOT EXISTS app_oauth_identities (
    provider TEXT NOT NULL, subject TEXT NOT NULL,
    user_id INTEGER NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    created_at INTEGER NOT NULL, PRIMARY KEY(provider,subject), UNIQUE(provider,user_id)
);
CREATE TABLE IF NOT EXISTS app_oauth_flows (
    state_hash TEXT PRIMARY KEY, browser_hash TEXT NOT NULL, context_json TEXT NOT NULL,
    expires_at INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
    ticket_hash TEXT UNIQUE, user_id INTEGER REFERENCES app_users(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS client_updates (
    client_type TEXT PRIMARY KEY, latest_version TEXT NOT NULL, latest_version_code INTEGER NOT NULL DEFAULT 0,
    update_url TEXT NOT NULL, release_notes TEXT NOT NULL DEFAULT '', enabled INTEGER NOT NULL DEFAULT 1,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS app_watch_history_state (
    user_id INTEGER PRIMARY KEY REFERENCES app_users(id) ON DELETE CASCADE,
    generation TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0,
    clear_at INTEGER NOT NULL DEFAULT 0, clear_mutation TEXT NOT NULL DEFAULT '',
    floor_at INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS app_watch_history (
    user_id INTEGER NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    vid TEXT NOT NULL, record_json TEXT NOT NULL, watched_at INTEGER NOT NULL,
    mutation TEXT NOT NULL, revision INTEGER NOT NULL, PRIMARY KEY(user_id,vid)
);
CREATE INDEX IF NOT EXISTS ix_app_history_recent ON app_watch_history(user_id,watched_at DESC,vid);
CREATE TABLE IF NOT EXISTS app_watch_history_deleted (
    user_id INTEGER NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    vid TEXT NOT NULL, watched_at INTEGER NOT NULL, mutation TEXT NOT NULL,
    PRIMARY KEY(user_id,vid)
);
CREATE TABLE IF NOT EXISTS app_favorites_state (
    user_id INTEGER PRIMARY KEY REFERENCES app_users(id) ON DELETE CASCADE,
    generation TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0,
    clear_at INTEGER NOT NULL DEFAULT 0, clear_mutation TEXT NOT NULL DEFAULT '',
    floor_at INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS app_favorites (
    user_id INTEGER NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    key TEXT NOT NULL, record_json TEXT NOT NULL, added_at INTEGER NOT NULL,
    mutation TEXT NOT NULL, revision INTEGER NOT NULL, PRIMARY KEY(user_id,key)
);
CREATE INDEX IF NOT EXISTS ix_app_favorites_recent ON app_favorites(user_id,added_at DESC,key);
CREATE TABLE IF NOT EXISTS app_favorites_deleted (
    user_id INTEGER NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    key TEXT NOT NULL, added_at INTEGER NOT NULL, mutation TEXT NOT NULL,
    PRIMARY KEY(user_id,key)
);
"""


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), timeout=15, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    # WAL 的 `-shm` 文件在 Docker Desktop 的 Windows 绑定挂载上会报 "disk I/O error"，
    # 导致容器启动即崩（实测）。这里默认用 DELETE 回滚日志，允许用 env 显式改回 WAL。
    import os

    journal = os.getenv("TVK_DB_JOURNAL", "DELETE").strip().upper()
    if journal not in ("DELETE", "TRUNCATE", "MEMORY", "WAL", "PERSIST", "OFF"):
        journal = "DELETE"
    try:
        conn.execute(f"PRAGMA journal_mode={journal}")
    except sqlite3.OperationalError:
        conn.execute("PRAGMA journal_mode=DELETE")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def cursor():
    conn = connect()
    try:
        with _lock:
            cur = conn.cursor()
            yield cur
            conn.commit()
    finally:
        conn.close()


ACCOUNT_EXTRA_COLUMNS = [
    ("vusession", "TEXT"),
    ("vurefresh", "TEXT"),
    ("appid", "TEXT"),
    ("caller_id", "TEXT"),
    ("credential_domain", "TEXT"),   # tv / web / app
    ("cookies_json", "TEXT"),        # 网页域登录的完整 cookie
    ("qimei", "TEXT"),               # QIMEI36（36 位 hex），每个账号独立、持久
    ("qimei16", "TEXT"),             # QIMEI16（16 位 hex），官方键 "2"
    ("dsextinfo", "TEXT"),           # thumbplayer dsextinfo（预留）
    # 会员权益探测（server/profile.py）：手机端 getvinfo 反推 vip_type，证据存 JSON
    ("profile_json", "TEXT"),
    ("last_profile_at", "INTEGER"),
    ("vip_expire_at", "INTEGER"),  # 权益到期秒数，NULL 沿用关联资料，0 未知，1 长期有效
    # 上次续期用的是哪种请求形状（raw / wrapped:4 / wrapped-rt:4 …），便于排查长期换票
    ("refresh_via", "TEXT"),
    # 续期响应里下发的 QQ 侧刷新票（third_info.refresh_token）与 im_token（extra_info）：
    # App 用它们做"冷启动快速登录"，这里同样落库，迁机包也会带走
    ("third_refresh_token", "TEXT"),
    ("im_token", "TEXT"),
]

#: 旧库升级：表名 -> [(列名, 类型)]。CREATE TABLE IF NOT EXISTS 不会给已存在的表补列，
#: 所以新增列必须在这里登记，并在 init_db 里逐条 ALTER。
TABLE_EXTRA_COLUMNS: dict[str, list[tuple[str, str]]] = {
    "redemption_codes": [
        ("max_uses", "INTEGER NOT NULL DEFAULT 1"),
        ("used_count", "INTEGER NOT NULL DEFAULT 0"),
        ("add_devices", "INTEGER NOT NULL DEFAULT 0"),
        ("add_parse_limit", "INTEGER NOT NULL DEFAULT 0"),
        ("parse_period", "TEXT NOT NULL DEFAULT 'daily'"),
    ],
    "accounts": ACCOUNT_EXTRA_COLUMNS,
    # 后台系统账号的备注（「账号管理」页展示/编辑）
    "admins": [
        ("remark", "TEXT"),
    ],
    # 解析记录留档的播放地址（剧集名称沿用 title）。
    "parse_records": [
        ("links_json", "TEXT NOT NULL DEFAULT '[]'"),
    ],
    "parse_tasks": [
        ("cache_hit", "INTEGER NOT NULL DEFAULT 0"),
        ("cache_age", "INTEGER NOT NULL DEFAULT 0"),
    ],
    "gateway_logs": [
        ("app_user_id", "INTEGER"),
        ("device_id", "TEXT"),
    ],
    "qr_sessions": [
        ("login_context", "TEXT"),
    ],
    "app_users": [
        ("parse_limit", "INTEGER NOT NULL DEFAULT 300"),
        ("parse_used", "INTEGER NOT NULL DEFAULT 0"),
        ("quota_reset", "TEXT NOT NULL DEFAULT 'daily'"),
        ("quota_period", "TEXT NOT NULL DEFAULT ''"),
        ("points", "INTEGER NOT NULL DEFAULT 0 CHECK(points>=0)"),
        ("subscription_id", "INTEGER"),
        # 分层配额：free_* 是注册免费额度，max_devices/parse_limit 是当前生效基础额度
        # （免费或套餐覆盖，管理员可改），bonus_* 是兑换码增量，独立叠加。
        ("free_max_devices", "INTEGER"),
        ("free_parse_limit", "INTEGER"),
        ("free_quota_reset", "TEXT"),
        ("bonus_devices", "INTEGER NOT NULL DEFAULT 0"),
        ("bonus_daily_limit", "INTEGER NOT NULL DEFAULT 0"),
        ("bonus_weekly_limit", "INTEGER NOT NULL DEFAULT 0"),
        ("bonus_monthly_limit", "INTEGER NOT NULL DEFAULT 0"),
        ("bonus_daily_used", "INTEGER NOT NULL DEFAULT 0"),
        ("bonus_weekly_used", "INTEGER NOT NULL DEFAULT 0"),
        ("bonus_monthly_used", "INTEGER NOT NULL DEFAULT 0"),
        ("bonus_daily_period", "TEXT NOT NULL DEFAULT ''"),
        ("bonus_weekly_period", "TEXT NOT NULL DEFAULT ''"),
        ("bonus_monthly_period", "TEXT NOT NULL DEFAULT ''"),
    ],
    # 设备级清晰度：default_defn=客户端未指定时默认档，max_defn=上限（空=不限）。
    # 旧库靠这里自动补列；新库的 CREATE TABLE 也带这两列。
    "app_devices": [
        ("default_defn", "TEXT"),
        ("max_defn", "TEXT"),
        ("qimei", "TEXT"),          # QIMEI36：设备级标识（旧库补列；重装不变）
    ],
}


def init_db(seed: bool = True) -> None:
    with cursor() as cur:
        # Upgrade the legacy kind CHECK constraint without losing code IDs or audit data.
        old_codes = cur.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='redemption_codes'").fetchone()
        old_sql = old_codes[0] if old_codes else ""
        missing_kinds = [kind for kind in ("registration", "quota") if f"'{kind}'" not in old_sql]
        if old_codes and missing_kinds:
            cur.execute("PRAGMA foreign_keys=OFF")
            cur.execute("BEGIN IMMEDIATE")
            upgraded = old_sql.replace("redemption_codes", "redemption_codes_upgrade", 1)
            upgraded, changed = re.subn(
                r"(kind\s+TEXT\s+NOT NULL\s+CHECK\s*\(\s*kind\s+IN\s*\()([^)]*)(\))",
                lambda match: match.group(1) + match.group(2) + "".join(",'" + kind + "'" for kind in missing_kinds) + match.group(3),
                upgraded, count=1, flags=re.IGNORECASE,
            )
            if changed != 1:
                cur.connection.rollback()
                cur.execute("PRAGMA foreign_keys=ON")
                raise RuntimeError("无法升级兑换码类型约束")
            cur.execute(upgraded)
            cur.execute("INSERT INTO redemption_codes_upgrade SELECT * FROM redemption_codes")
            cur.execute("DROP TABLE redemption_codes")
            cur.execute("ALTER TABLE redemption_codes_upgrade RENAME TO redemption_codes")
            cur.connection.commit()
            cur.execute("PRAGMA foreign_keys=ON")
        # 旧版缓存表按 (scope,vid) 唯一；现在需要 (scope,vid,defn)。
        # 缓存本身可再生，直接丢弃旧表最省事。
        try:
            old = cur.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='parse_cache'"
            ).fetchone()
            if old and "UNIQUE(scope, vid, defn)" not in (old[0] or ""):
                cur.execute("DROP TABLE parse_cache")
        except Exception:
            pass
        cur.executescript(SCHEMA)
        # Add the unique work index only after folding legacy episode rows.
        from .library_store import migrate_history
        migrate_history(cur)
        if not cur.execute(
            "SELECT 1 FROM service_settings WHERE key='account_hourly_health_migrated'"
        ).fetchone():
            # 只恢复旧算法明确自动停用的帐号，保留管理员手动停用和登录态失效。
            cur.execute(
                "UPDATE accounts SET status=1, last_error=REPLACE(last_error,?, '')"
                " WHERE status=0 AND last_error LIKE ?",
                ("健康度过低自动停用；最后一次错误：", "健康度过低自动停用；最后一次错误：%"),
            )
            cur.execute(
                "INSERT INTO service_settings(key,value) VALUES('account_hourly_health_migrated','1')"
            )
        for table, columns in TABLE_EXTRA_COLUMNS.items():
            for name, coltype in columns:
                try:
                    cur.execute(f"ALTER TABLE {table} ADD COLUMN {name} {coltype}")
                except Exception:
                    pass
        # 分层配额首次升级：保留现有账号当前额度作为基础/免费额度，兑换增量从 0 开始。
        user_columns = {column[1] for column in cur.execute("PRAGMA table_info(app_users)").fetchall()}
        if {"max_devices", "parse_limit", "quota_reset", "free_max_devices", "free_parse_limit",
            "free_quota_reset"}.issubset(user_columns):
            cur.execute("UPDATE app_users SET free_max_devices=max_devices,free_parse_limit=parse_limit,"
                        "free_quota_reset=quota_reset WHERE free_max_devices IS NULL OR free_parse_limit IS NULL "
                        "OR free_quota_reset IS NULL OR free_quota_reset=''")
        cur.execute("UPDATE redemption_codes SET used_count=1 WHERE redeemed_at IS NOT NULL AND used_count=0")
        cur.execute("INSERT INTO redemption_uses(code_id,user_id,username,purpose,created_at) "
                    "SELECT id,redeemed_by,COALESCE(redeemed_username,''),'redeem',redeemed_at FROM redemption_codes c "
                    "WHERE redeemed_at IS NOT NULL AND NOT EXISTS(SELECT 1 FROM redemption_uses u WHERE u.code_id=c.id)")
        if not cur.execute("SELECT 1 FROM service_settings WHERE key='registration_legacy_imported'").fetchone():
            # Older releases did not save registration metadata. Recover the earliest
            # known device/IP once; later device unbinding must not clear this history.
            cur.execute("INSERT INTO app_registrations(user_id,username,source,ip,device_id,created_at) "
                        "SELECT u.id,u.username,'legacy',"
                        "COALESCE((SELECT s.ip FROM app_sessions s WHERE s.user_id=u.id AND s.ip<>'' ORDER BY s.created_at,s.id LIMIT 1),u.last_login_ip,''),"
                        "COALESCE((SELECT s.device_id FROM app_sessions s WHERE s.user_id=u.id AND s.device_id<>'' ORDER BY s.created_at,s.id LIMIT 1),"
                        "(SELECT d.device_id FROM app_devices d WHERE d.user_id=u.id ORDER BY d.first_seen,d.id LIMIT 1),''),u.created_at "
                        "FROM app_users u WHERE NOT EXISTS(SELECT 1 FROM app_registrations r WHERE r.user_id=u.id)")
            cur.execute("INSERT INTO service_settings(key,value) VALUES('registration_legacy_imported','1')")
        # 兼容早期版本写入的相对资源路径
        cur.execute(
            "UPDATE users SET avatar=REPLACE(avatar,'/static/avatar/','/static/assets/avatar/')"
            " WHERE avatar LIKE '/static/avatar/%'"
        )
        cur.execute(
            "UPDATE catalog SET cover=REPLACE(cover,'/static/cover/','/static/assets/cover/')"
            " WHERE cover LIKE '/static/cover/%'"
        )
        # 老数据修正：QQ 账号的 accounts.vuserid 曾被写成合成值（vuserid_xxxx），
        # 而手机端 Cookie/取流参数要的是真实 vuid（= uin）。数字 uin 优先。
        cur.execute(
            "UPDATE accounts SET vuserid=uin WHERE login_type=1"
            " AND uin GLOB '[0-9]*' AND uin NOT GLOB '*[^0-9]*'"
            " AND (vuserid IS NULL OR vuserid='' OR vuserid NOT GLOB '[0-9]*')"
        )
        cur.execute(
            "UPDATE users SET vuserid=uin WHERE login_type=1"
            " AND uin GLOB '[0-9]*' AND uin NOT GLOB '*[^0-9]*'"
            " AND (vuserid IS NULL OR vuserid='' OR vuserid NOT GLOB '[0-9]*')"
        )
        if not cur.execute("SELECT 1 FROM service_settings WHERE key='audit_legacy_imported'").fetchone():
            cur.execute(
                "INSERT INTO parse_records(username,source,vid,cid,title,cache_hit,status,error,cost_ms,created_at)"
                " SELECT '历史用户未知',source,vid,cid,title,cache_hit,status,error,cost_ms,created_at FROM parse_tasks"
            )
            cur.execute("INSERT INTO service_settings(key,value) VALUES('audit_legacy_imported','1')")

        # 老账号/设备身份迁移到**手机端**平台号（docs/47）：
        # 账号池里是扫码得到的手机票，但早期落库用的是旧式 platform=10201 / sdtfrom=v1010，
        # 拿它去请求 vv.video.qq.com 会被判 em=93（账号限制）/ em=85.-12（cKey 解不开）。
        # 只改这两个"表单默认值"来源的字段，不动真实票据与 guid/qimei，可重复执行。
        from .config import PLATFORM_PHONE, SDTFROM_PHONE

        for table in ("accounts", "device_identities"):
            try:
                cur.execute(
                    f"UPDATE {table} SET platform=? WHERE platform IN ('10201','') OR platform IS NULL",
                    (PLATFORM_PHONE,),
                )
                cur.execute(
                    f"UPDATE {table} SET sdtfrom=? WHERE sdtfrom IN ('v1010','') OR sdtfrom IS NULL",
                    (SDTFROM_PHONE,),
                )
            except Exception:
                # 老库可能还没有 device_identities 表；下一个建表语句会补上
                pass
    if seed:
        seed_data()
    # 解析记录默认保留 30 天：启动/升级时清掉超期记录。
    try:
        from . import parse_records

        parse_records.purge_expired()
    except Exception:  # noqa: BLE001
        pass


def rows(sql: str, args: Iterable[Any] = ()) -> list[dict]:
    # WAL readers need not queue behind this process's write mutex.
    conn = connect()
    try:
        return [dict(r) for r in conn.execute(sql, tuple(args)).fetchall()]
    finally:
        conn.close()


def row(sql: str, args: Iterable[Any] = ()) -> dict | None:
    r = rows(sql, args)
    return r[0] if r else None


def execute(sql: str, args: Iterable[Any] | dict = ()) -> int:
    with cursor() as cur:
        cur.execute(sql, args if isinstance(args, dict) else tuple(args))
        return cur.lastrowid


def now() -> int:
    return int(time.time())


# ---------------------------------------------------------------------------
# service_settings：进程内可改的运行时配置（Redis 地址、保活参数、各类审计标记）
# ---------------------------------------------------------------------------
def setting(key: str, default: str = "") -> str:
    """读 service_settings；不存在时返回 default。"""
    found = row("SELECT value FROM service_settings WHERE key=?", (key,))
    return str(found["value"]) if found else default


def set_setting(key: str, value: Any) -> None:
    """写 service_settings（存在则覆盖）。"""
    execute(
        "INSERT INTO service_settings(key,value) VALUES(?,?)"
        " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (str(key), str(value)),
    )


def seed_data() -> None:
    """初始化：只创建后台管理员账号。

    账号池、服务用户、设备、API Key 一律来自真实操作（扫码登录 / 注册 / 后台创建）。
    本项目**不再内置任何演示数据**：mock provider、演示片库、演示账号、
    演示服务用户、默认联调 Key 全部已移除。
    """
    import hashlib
    import secrets

    from .config import ADMIN_PASS, ADMIN_USER

    if row("SELECT COUNT(*) AS c FROM admins")["c"] == 0:
        salt = secrets.token_hex(8)
        pwd = hashlib.sha256((salt + ADMIN_PASS).encode()).hexdigest()
        execute(
            "INSERT INTO admins(username,password,salt,created_at) VALUES(?,?,?,?)",
            (ADMIN_USER, pwd, salt, now()),
        )
