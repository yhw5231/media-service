"""启动脚本：python run.py [--port 18710] [--no-browser]"""
from __future__ import annotations

import argparse
import os
import sys
import threading
import time
import webbrowser

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from server.config import HOST, PORT  # noqa: E402


def open_browser(url: str, delay: float = 1.5) -> None:
    def _open():
        time.sleep(delay)
        try:
            webbrowser.open(url)
        except Exception:
            pass

    threading.Thread(target=_open, daemon=True).start()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default=HOST)
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

    import uvicorn

    url = f"http://{args.host}:{args.port}"
    print(f"\n  腾讯视频接口复刻服务已启动")
    print(f"  管理后台 : {url}/")
    print(f"  接口文档 : {url}/docs")
    print(f"  健康检查 : {url}/api/health")
    print(f"  客户端IP : {url}/api/client-ip")
    from server import clientip

    print(f"  反代真实IP: {clientip.describe()}\n")
    if not args.no_browser:
        open_browser(url)
    # proxy_headers=False：真实 IP 统一由 server/clientip.py 处理（支持 CIDR 白名单与多个头部），
    # 避免 uvicorn 自己只认 127.0.0.1 且只处理 X-Forwarded-For 造成两套规则打架。
    uvicorn.run("server.main:app", host=args.host, port=args.port, reload=False,
                log_level="info", proxy_headers=False)


if __name__ == "__main__":
    main()
