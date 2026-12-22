"""真实客户端 IP 解析（反向代理 / 容器部署场景）。

为什么需要它
------------
容器部署时 uvicorn 看到的 `request.client.host` 是**最后一跳**的地址：

    * 直接暴露端口          -> 访客真实 IP
    * 前面挂 nginx / Caddy  -> 反代容器或宿主机内网地址（如 172.18.0.1）
    * 云 LB / Cloudflare    -> 负载均衡节点的内网地址

真实访客 IP 在 `X-Forwarded-For` / `X-Real-IP` / `Forwarded` 里。但这些头**谁都能自己伪造**，
无条件相信会把日志、设备 `last_ip`、以及按 IP 的审计记录全部污染，所以这里用白名单：

    TVK_TRUSTED_PROXIES 为空（默认）     -> 一律不解析，行为与直连完全一致
    TVK_TRUSTED_PROXIES=172.30.0.0/24    -> 只有来自该网段的请求才解析代理头
    TVK_TRUSTED_PROXIES=*                -> 信任任意来源（仅当外部无法直连本服务时使用）

解析结果**直接写回 ASGI `scope["client"]`**（uvicorn 的 ProxyHeadersMiddleware 也是这个做法），
因此 `request.client.host`、uvicorn 访问日志、业务代码里的 IP 全部自动变成真实 IP，无需逐处改动。
原始对端地址保留在 `request.state.proxy_peer`，解析来源在 `request.state.client_ip_source`。
"""
from __future__ import annotations

import ipaddress
from typing import Any

from starlette.datastructures import Headers

from . import config

#: 特殊值：信任任意来源（`TVK_TRUSTED_PROXIES=*`）
_ANY: Any = object()

_cache: tuple[str, Any] = ("\0", None)


def trusted_networks(raw: str | None = None) -> Any:
    """把 `TVK_TRUSTED_PROXIES` 解析成网段列表；`*` 返回哨兵值表示信任全部。"""
    global _cache
    text = (config.TRUSTED_PROXIES if raw is None else raw).strip()
    if _cache[0] == text:
        return _cache[1]
    if text in ("*", "all", "any"):
        value: Any = _ANY
    else:
        value = []
        for part in text.replace(";", ",").split(","):
            part = part.strip()
            if not part:
                continue
            try:
                # strict=False：允许写 10.0.0.5 这类裸地址，也容忍 172.30.0.0/24 之外的掩码写法
                value.append(ipaddress.ip_network(part, strict=False))
            except ValueError:
                continue
    _cache = (text, value)
    return value


def is_trusted(ip: str) -> bool:
    """该地址是否属于受信反代（只有受信来源的代理头才会被采信）。"""
    nets = trusted_networks()
    if nets is _ANY:
        return True
    if not nets:
        return False
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(addr in net for net in nets if net.version == addr.version)


def _clean(value: str) -> str:
    """去掉端口、方括号与引号：`1.2.3.4:5678`、`[::1]:80`、`"1.2.3.4"`。"""
    text = value.strip().strip('"').strip("'")
    if text.startswith("["):                      # [IPv6]:port
        return text[1:].split("]", 1)[0]
    if text.count(":") == 1 and "." in text:      # IPv4:port（IPv6 天然含多个冒号）
        return text.split(":", 1)[0]
    return text


def _valid(ip: str) -> bool:
    try:
        ipaddress.ip_address(ip)
    except ValueError:
        return False
    return True


def _xff_chain(raw: str) -> list[str]:
    """`X-Forwarded-For` / `X-Real-IP`：逗号分隔，左端最早、右端最靠近本服务。"""
    return [ip for ip in (_clean(p) for p in raw.split(",")) if ip]


def _forwarded_chain(raw: str) -> list[str]:
    """RFC 7239 `Forwarded: for=1.2.3.4;proto=https, for=5.6.7.8`。"""
    out: list[str] = []
    for element in raw.split(","):
        for token in element.split(";"):
            key, _, value = token.partition("=")
            if key.strip().lower() == "for":
                out.append(_clean(value))
    return [ip for ip in out if ip]


def _pick(chain: list[str]) -> str:
    """从右往左跳过受信代理，第一个不受信地址就是真实客户端。"""
    for candidate in reversed(chain):
        if not _valid(candidate):
            continue
        if not is_trusted(candidate):
            return candidate
    # 整条链都是受信代理（例如多层内网反代）：退化为最左端，即最原始的那个地址
    for candidate in chain:
        if _valid(candidate):
            return candidate
    return ""


def resolve(peer: str, headers: Headers) -> tuple[str, str]:
    """返回 `(真实 IP, 来源)`；来源取值 `peer` / `x-forwarded-for` / `x-real-ip` / `forwarded`。

    头部优先级：`TVK_PROXY_HEADER` 指定的那个 > `x-forwarded-for` > `x-real-ip` > `forwarded`。
    多一层回退是为了兼容只发 `X-Real-IP` 的反代（nginx 常见配置），
    安全性不变 —— 仍然只采信**受信来源**发来的头。
    """
    if not peer or not is_trusted(peer):
        return peer, "peer"
    order = [name for name in ((config.PROXY_HEADER or "x-forwarded-for").lower(),
                               "x-forwarded-for", "x-real-ip", "forwarded") if name]
    seen: set[str] = set()
    for name in order:
        if name in seen:
            continue
        seen.add(name)
        raw = headers.get(name, "")
        if not raw:
            continue
        chain = _forwarded_chain(raw) if name == "forwarded" else _xff_chain(raw)
        ip = _pick(chain)
        if ip:
            return ip, name
    return peer, "peer"


class ClientIPMiddleware:
    """纯 ASGI 中间件：把真实客户端 IP 写回 `scope["client"]`。

    必须是**最外层**中间件（`add_middleware` 最后调用），否则请求日志中间件先跑，
    记下的还是反代地址。
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") in ("http", "websocket"):
            client = scope.get("client")
            peer = client[0] if client else ""
            ip, source = resolve(peer, Headers(scope=scope))
            if ip and ip != peer:
                scope["client"] = (ip, client[1] if client else 0)
            state = scope.get("state")
            if state is None:
                state = scope["state"] = {}
            state["client_ip"] = ip
            state["client_ip_source"] = source
            state["proxy_peer"] = peer
        await self.app(scope, receive, send)


def describe() -> str:
    """启动日志用的一句话描述。"""
    text = config.TRUSTED_PROXIES
    if not text:
        return "未启用（TVK_TRUSTED_PROXIES 为空，按直连处理）"
    if text in ("*", "all", "any"):
        return f"信任任意来源（头 {config.PROXY_HEADER}）—— 确保外部无法直连本服务"
    return f"信任 {text}（头 {config.PROXY_HEADER}）"
