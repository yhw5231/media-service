"""Shared outbound clients with direct, ordinary proxy and private relay routing."""
from __future__ import annotations

import asyncio
import base64
import time
from typing import Any
from urllib.parse import quote, unquote, urlsplit

import httpx

PROXY_TEST_URL = "https://vv.video.qq.com/checktime"


def _normalize_socks_share(value: str) -> str:
    scheme, separator, address = value.partition("://")
    if not separator or scheme.lower() not in ("socks", "socks\\"):
        return value
    auth, has_auth, endpoint = address.rpartition("@")
    if has_auth and ":" not in auth:
        # Split before URL parsing: standard Base64 may itself contain '/'.
        encoded = unquote(auth, errors="strict")
        padded = encoded + "=" * (-len(encoded) % 4)
        credentials = base64.b64decode(padded, altchars=b"-_", validate=True).decode("utf-8")
        username, delimiter, password = credentials.partition(":")
        if not delimiter:
            raise ValueError("SOCKS 分享链接的认证信息须编码用户名:密码")
        address = f"{quote(username, safe='')}:{quote(password, safe='')}@{endpoint}"
    return "socks5://" + address


def validate_proxy(value: str) -> str:
    """Validate proxy URLs and normalize SOCKS share links to SOCKS5 URLs."""
    value = value.strip()
    if not value:
        return ""
    try:
        if any(char.isspace() or ord(char) < 32 for char in value):
            raise ValueError("代理地址不能包含未转义的空白或控制字符")
        value = _normalize_socks_share(value)
        parsed = urlsplit(value)
        valid = (parsed.scheme in ("http", "https", "socks5", "socks5h")
                 and bool(parsed.hostname) and parsed.path in ("", "/")
                 and not parsed.query and not parsed.fragment
                 and (parsed.port is None or 0 < parsed.port <= 65535)
                 and not any(char.isspace() or ord(char) < 32 for char in value))
        if valid:
            httpx.URL(value)
    except (ValueError, httpx.InvalidURL):
        valid = False
    if not valid:
        raise ValueError("上游代理地址须为 http://、https://、socks5:// 或 socks5h:// 地址，也支持 socks://Base64(用户名:密码)@主机:端口 分享链接；不带路径或查询参数")
    return value


def proxy_url() -> str | None:
    # Lazy import avoids a cycle with settings validation. Invalid environment
    # configuration must fail rather than silently send traffic directly.
    from . import settings_service

    return settings_service.get("upstream_proxy") or None


def routing_config(overrides=None):
    from . import settings_service as settings
    overrides = overrides or {}
    def get(key):
        return overrides[key] if key in overrides else settings.get(key)
    kind = get("upstream_proxy_type")
    mode = get("upstream_proxy_mode")
    proxy = get("upstream_proxy") or None
    if kind == "direct":
        routes = ["direct"]
    elif mode == "proxy_first":
        routes = [kind, "direct"]
    elif mode == "direct_first":
        routes = ["direct", kind]
    else:
        routes = [kind]
    return {"type": kind, "mode": mode, "proxy": proxy, "routes": routes,
            "agent": overrides.get("upstream_relay_agent"), "timeout": get("upstream_relay_timeout")}


def routing_key():
    return tuple(routing_config().items())


def _configure(kwargs, asynchronous):
    kwargs.setdefault("trust_env", False)
    if "proxy" in kwargs or "transport" in kwargs:
        return
    config = routing_config()
    if config["routes"] == ["direct"]:
        kwargs["proxy"] = None
    elif config["routes"] == ["ordinary"]:
        if not config["proxy"]:
            raise httpx.ProxyError("请先配置普通代理地址")
        kwargs["proxy"] = config["proxy"]
    else:
        if "ordinary" in config["routes"] and not config["proxy"]:
            raise httpx.ProxyError("请先配置普通代理地址")
        from .upstream_transport import RoutedTransport, AsyncRoutedTransport
        options = {key: kwargs[key] for key in ("verify", "cert", "http1", "http2", "limits") if key in kwargs}
        kwargs["transport"] = (AsyncRoutedTransport if asynchronous else RoutedTransport)(config, options)


def client(**kwargs: Any) -> httpx.Client:
    _configure(kwargs, False)
    try:
        return httpx.Client(**kwargs)
    except TypeError as exc:
        # httpx < 0.26 用 proxies=，新版本用 proxy=。requirements 要求 >=0.28，
        # 但旧容器/宿主机环境可能仍装着 0.25；短信等任何上游请求都不应因此 502。
        if "proxy" not in str(exc) or "proxy" not in kwargs:
            raise
        compat = dict(kwargs)
        proxy = compat.pop("proxy", None)
        if proxy is not None:
            compat["proxies"] = proxy
        return httpx.Client(**compat)


def async_client(**kwargs: Any) -> httpx.AsyncClient:
    _configure(kwargs, True)
    try:
        return httpx.AsyncClient(**kwargs)
    except TypeError as exc:
        if "proxy" not in str(exc) or "proxy" not in kwargs:
            raise
        compat = dict(kwargs)
        proxy = compat.pop("proxy", None)
        if proxy is not None:
            compat["proxies"] = proxy
        return httpx.AsyncClient(**compat)


async def websocket_connect(url, **kwargs):
    import websockets
    from .relay import hub
    config = routing_config()
    for index, route in enumerate(config["routes"]):
        try:
            if route == "relay":
                timeout = min(config["timeout"], kwargs.get("open_timeout", 15) + 2)
                headers = kwargs.get("additional_headers", {})
                message = {"url": url, "headers": list(headers.items()) if isinstance(headers, dict) else list(headers),
                           "open_timeout": kwargs.get("open_timeout", 15),
                           "ping_interval": kwargs.get("ping_interval"),
                           "max_size": kwargs.get("max_size", 2 ** 22), "timeout": timeout}
                return await hub.open_websocket(config["agent"], message, timeout)
            if route == "ordinary" and not config["proxy"]:
                raise httpx.ProxyError("请先配置普通代理地址")
            return await websockets.connect(url, proxy=config["proxy"] if route == "ordinary" else None, **kwargs)
        except (OSError, TimeoutError, httpx.TransportError, websockets.exceptions.WebSocketException) as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if index + 1 == len(config["routes"]) or (status is not None and status < 500):
                raise


async def probe_route(values):
    """Probe the selected draft route strictly, without fallback or saving."""
    from . import settings_service as settings
    clean = {key: settings._coerce(key, value) for key, value in values.items()
             if key in {"upstream_proxy_type", "upstream_proxy", "upstream_relay_agent", "upstream_relay_timeout"}}
    config = routing_config(dict(clean, upstream_proxy_mode="proxy_only"))
    if config["type"] == "ordinary":
        return await probe_proxy(config["proxy"] or "")
    from .upstream_transport import AsyncRoutedTransport
    started = time.perf_counter()
    status = None
    try:
        async with httpx.AsyncClient(transport=AsyncRoutedTransport(config, {}), timeout=8, trust_env=False) as connection:
            response = await asyncio.wait_for(connection.get(PROXY_TEST_URL, params={"otype": "json"}), 10)
            status = response.status_code
        ok = 200 <= status < 300
        message = f"连接测试成功：上游返回 HTTP {status}" if ok else f"连接测试失败：上游返回 HTTP {status}"
    except (TimeoutError, httpx.TimeoutException):
        ok, message = False, "连接测试失败：请求超时"
    except (httpx.HTTPError, OSError, ValueError) as exc:
        ok, message = False, f"连接测试失败（{type(exc).__name__}），请检查转发程序连接及配置"
    return {"ok": ok, "msg": message, "status_code": status, "target": PROXY_TEST_URL,
            "latency_ms": round((time.perf_counter() - started) * 1000)}


async def probe_proxy(value: str) -> dict[str, Any]:
    """Test a draft proxy against a fixed upstream without saving or direct fallback."""
    proxy = validate_proxy(value)
    if not proxy:
        raise ValueError("请先填写代理地址再测试")
    if len(proxy) > 2048:
        raise ValueError("上游代理地址转换后不能超过 2048 字")
    started = time.perf_counter()
    status = None

    async def request() -> int:
        async with async_client(proxy=proxy, timeout=8, follow_redirects=False) as connection:
            async with connection.stream("GET", PROXY_TEST_URL, params={"otype": "json"}) as response:
                return response.status_code

    try:
        status = await asyncio.wait_for(request(), timeout=10)
        ok = 200 <= status < 300
        message = f"代理测试成功：上游返回 HTTP {status}" if ok else f"代理测试失败：上游返回 HTTP {status}"
    except (asyncio.TimeoutError, httpx.TimeoutException):
        ok, message = False, "代理测试失败：连接超时，请检查代理网络"
    except (httpx.HTTPError, OSError, ValueError, ImportError) as exc:
        # Exception strings can contain proxy credentials; expose only the class.
        ok, message = False, f"代理测试失败（{type(exc).__name__}），请检查代理地址、认证及网络"
    return {"ok": ok, "msg": message, "status_code": status,
            "latency_ms": round((time.perf_counter() - started) * 1000), "target": PROXY_TEST_URL}
