"""真实客户端 IP 解析自检（离线，对应 server/clientip.py 与 docs/53）。

覆盖：
  1. 默认（TVK_TRUSTED_PROXIES 为空）不采信任何代理头 —— 防伪造；
  2. 受信反代单层：X-Forwarded-For 还原真实 IP；
  3. 不受信来源自带 XFF：一律忽略；
  4. 链式 XFF：从右往左跳过受信代理；
  5. 整链都是受信代理：退化为最左端；
  6. 只发 X-Real-IP 的反代也能识别（回退）；
  7. RFC 7239 `Forwarded: for=…`；
  8. 带端口 / IPv6 方括号 / 非法值；
  9. ASGI 中间件确实改写了 scope["client"]，并留下 proxy_peer / client_ip_source。

用法：
    cd replica && python test_clientip.py
全部通过时最后一行 ALL PASSED（退出码 0）。
"""
from __future__ import annotations

import asyncio
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

from starlette.datastructures import Headers  # noqa: E402

from server import clientip, config  # noqa: E402

TRUSTED = "172.30.0.0/24,127.0.0.1/32"
NGINX = "172.30.0.2"

ok_count = 0
fail_count = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global ok_count, fail_count
    if cond:
        ok_count += 1
        print(f"  OK   {name}")
    else:
        fail_count += 1
        print(f"  FAIL {name}  {detail}")


def headers(**kw) -> Headers:
    return Headers({key.replace("_", "-"): value for key, value in kw.items()})


def trust(value: str, header: str = "x-forwarded-for") -> None:
    """切换信任配置（clientip.trusted_networks 按配置文本缓存，改完自动失效）。"""
    config.TRUSTED_PROXIES = value
    config.PROXY_HEADER = header


def main() -> int:
    print("1) 默认不信任任何代理头")
    trust("")
    check("空配置 -> 忽略 XFF",
          clientip.resolve(NGINX, headers(x_forwarded_for="203.0.113.9")) == (NGINX, "peer"),
          str(clientip.resolve(NGINX, headers(x_forwarded_for="203.0.113.9"))))
    check("空配置 -> 无网段", clientip.trusted_networks() == [])

    print("2) 受信反代单层")
    trust(TRUSTED)
    check("XFF 还原真实 IP",
          clientip.resolve(NGINX, headers(x_forwarded_for="203.0.113.9")) == ("203.0.113.9", "x-forwarded-for"))

    print("3) 不受信来源伪造")
    check("非受信 peer 自带 XFF 被忽略",
          clientip.resolve("203.0.113.50", headers(x_forwarded_for="8.8.8.8", x_real_ip="8.8.8.7"))
          == ("203.0.113.50", "peer"))

    print("4) 链式 XFF")
    check("追加链（右端是受信反代）",
          clientip.resolve(NGINX, headers(x_forwarded_for="203.0.113.9, 172.30.0.2")) == ("203.0.113.9", "x-forwarded-for"))
    check("多层：CDN(未受信) -> nginx(受信)",
          clientip.resolve(NGINX, headers(x_forwarded_for="198.51.100.7, 172.30.0.2")) == ("198.51.100.7", "x-forwarded-for"))
    check("内网代理链（右端受信、左端也受信）-> 跳过受信取最左",
          clientip.resolve(NGINX, headers(x_forwarded_for="172.30.0.5, 172.30.0.2")) == ("172.30.0.5", "x-forwarded-for"))

    print("5) 只发 X-Real-IP")
    check("X-Real-IP 回退",
          clientip.resolve(NGINX, headers(x_real_ip="203.0.113.9")) == ("203.0.113.9", "x-real-ip"))
    check("两者都有时 XFF 优先",
          clientip.resolve(NGINX, headers(x_forwarded_for="203.0.113.9", x_real_ip="198.51.100.7"))
          == ("203.0.113.9", "x-forwarded-for"))

    print("6) RFC 7239 Forwarded")
    check("for= 解析",
          clientip.resolve(NGINX, headers(forwarded="for=203.0.113.9;proto=https")) == ("203.0.113.9", "forwarded"))

    print("7) 边界写法")
    check("IPv4:port",
          clientip.resolve(NGINX, headers(x_forwarded_for="203.0.113.9:5555"))[0] == "203.0.113.9")
    check("IPv6 方括号",
          clientip.resolve(NGINX, headers(x_forwarded_for="[2001:db8::1]:443"))[0] == "2001:db8::1")
    check("垃圾值被跳过",
          clientip.resolve(NGINX, headers(x_forwarded_for="unknown, 203.0.113.9"))[0] == "203.0.113.9")
    check("只有垃圾值 -> 回退 peer",
          clientip.resolve(NGINX, headers(x_forwarded_for="not-an-ip")) == (NGINX, "peer"))
    check("无代理头 -> peer", clientip.resolve(NGINX, headers()) == (NGINX, "peer"))

    print("8) 通配信任（云 LB 场景）")
    trust("*")
    check("* 信任任意来源",
          clientip.resolve("10.9.9.9", headers(x_forwarded_for="203.0.113.9"))[0] == "203.0.113.9")

    print("9) ASGI 中间件")
    trust(TRUSTED)
    seen: dict = {}

    async def app(scope, receive, send):
        seen.update(scope)

    scope = {
        "type": "http",
        "client": (NGINX, 51234),
        "headers": [(b"x-forwarded-for", b"203.0.113.9")],
        "state": {},
    }
    asyncio.run(clientip.ClientIPMiddleware(app)(scope, None, None))
    check("scope['client'] 被改写为真实 IP", seen.get("client") == ("203.0.113.9", 51234), str(seen.get("client")))
    check("proxy_peer 保留反代地址", seen["state"].get("proxy_peer") == NGINX)
    check("client_ip_source 记录来源", seen["state"].get("client_ip_source") == "x-forwarded-for")

    scope2 = {"type": "http", "client": ("203.0.113.50", 1234),
              "headers": [(b"x-forwarded-for", b"8.8.8.8")], "state": {}}
    asyncio.run(clientip.ClientIPMiddleware(app)(scope2, None, None))
    check("非受信来源不改写", scope2.get("client") == ("203.0.113.50", 1234))

    trust("")
    print()
    if fail_count:
        print(f"FAILED: {fail_count} 项失败 / {ok_count} 项通过")
        return 1
    print(f"ALL PASSED ({ok_count} 项)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
