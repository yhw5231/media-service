"""用 CDP 驱动无头 Edge 验证管理后台：登录、逐页截图、收集控制台错误。

用法: python tools/cdp_check.py [--port 18710] [--out D:\\NET\\ai\\TV\\_shots]
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import time
import urllib.request

import websocket

EDGE_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
]
CDP_PORT = 9333
ROUTES = ["dashboard", "users", "tokens", "qrlogin", "gateway", "parse", "play", "endpoints", "debug", "logs"]


def free_port_guard():
    try:
        for c in subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             f"(Get-NetTCPConnection -LocalPort {CDP_PORT} -State Listen -ErrorAction SilentlyContinue).OwningProcess"],
            capture_output=True, text=True,
        ).stdout.split():
            subprocess.run(["taskkill", "/PID", c.strip(), "/F"], capture_output=True)
    except Exception:
        pass


class CDP:
    def __init__(self, ws_url: str):
        self.ws = websocket.create_connection(ws_url, timeout=25)
        self.msg_id = 0

    def send(self, method: str, params: dict | None = None) -> dict:
        self.msg_id += 1
        self.ws.send(json.dumps({"id": self.msg_id, "method": method, "params": params or {}}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == self.msg_id:
                return msg

    def eval(self, expr: str, await_promise: bool = False):
        r = self.send("Runtime.evaluate", {
            "expression": expr,
            "awaitPromise": await_promise,
            "returnByValue": True,
            "userGesture": True,
        })
        res = r.get("result", {})
        if res.get("exceptionDetails"):
            return {"error": res["exceptionDetails"].get("text"), "detail": str(res["exceptionDetails"])[:300]}
        return res.get("result", {}).get("value")


def main() -> int:
    port = 18710
    out = r"D:\NET\ai\media-service\_shots"
    args = sys.argv[1:]
    if "--port" in args:
        port = int(args[args.index("--port") + 1])
    if "--out" in args:
        out = args[args.index("--out") + 1]
    os.makedirs(out, exist_ok=True)
    url = f"http://127.0.0.1:{port}/"

    browser = next((p for p in EDGE_CANDIDATES if os.path.exists(p)), None)
    if not browser:
        print("no browser found")
        return 2
    free_port_guard()
    proc = subprocess.Popen([
        browser, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
        f"--remote-debugging-port={CDP_PORT}", "--window-size=1680,1050", url,
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    # 等调试端口就绪
    for _ in range(40):
        try:
            info = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{CDP_PORT}/json/list", timeout=2).read())
            pages = [t for t in info if t.get("type") == "page"]
            if pages:
                break
        except Exception:
            time.sleep(0.4)
    else:
        proc.kill()
        print("CDP not ready")
        return 2

    cdp = CDP(pages[0]["webSocketDebuggerUrl"])
    errors: list[str] = []
    cdp.send("Page.enable")
    cdp.send("Runtime.enable")
    cdp.send("Log.enable")

    # 登录并写入本地令牌
    token = cdp.eval(
        "fetch('/admin/api/login',{method:'POST',headers:{'Content-Type':'application/json'},"
        "body:JSON.stringify({username:'admin',password:'admin888'})})"
        ".then(r=>r.json()).then(d=>{localStorage.setItem('tvk_admin_token', d.token);"
        "localStorage.setItem('tvk_admin_user', d.username); return d.token;})",
        await_promise=True,
    )
    print("login token:", (token or "")[:24], "…" if token else token)
    if not token or not isinstance(token, str):
        print("LOGIN FAILED", token)
        proc.kill()
        return 1

    # 关键：刷新页面，让 app.js 读取 localStorage 中的令牌后进入控制台
    cdp.send("Page.reload", {})
    time.sleep(2.5)
    boot = cdp.eval("({loginHidden: (document.querySelector('#login')||{}).hidden,"
                    " appHidden: (document.querySelector('#app')||{}).hidden,"
                    " title: document.title})")
    print("boot:", boot)

    results = {}
    for route in ROUTES:
        cdp.eval(f"location.hash = '#/{route}'")
        time.sleep(2.2)
        if route == "qrlogin":
            # 让截图里出现真实二维码（生成一个会话）
            cdp.eval("(function(){var b=document.querySelector('#qr-gen'); if(b){b.click(); return 1} return 0})()")
            time.sleep(2.0)
        # 收集此页的控制台错误
        try:
            while True:
                cdp.ws.settimeout(0.05)
                msg = json.loads(cdp.ws.recv())
                if msg.get("method") == "Runtime.exceptionThrown":
                    errors.append(str(msg["params"].get("exceptionDetails", {}).get("text"))[:200])
                elif msg.get("method") == "Runtime.consoleAPICalled" and msg["params"].get("type") in ("error", "assert"):
                    args_ = [a.get("value") or a.get("description") for a in msg["params"].get("args", [])]
                    errors.append(str(args_)[:200])
        except Exception:
            cdp.ws.settimeout(None)

        text = cdp.eval("(document.querySelector('#page-content')||document.body).innerText.slice(0,1600)") or ""
        counts = cdp.eval(
            "({rows: document.querySelectorAll('tbody tr').length,"
            " cards: document.querySelectorAll('.stat-card,.kpi,.card').length,"
            " canvas: document.querySelectorAll('canvas').length,"
            " navActive: (document.querySelector('.nav-item.active, .nav-link.active')||{}).innerText||''})"
        )
        shot = cdp.send("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": False})
        data = shot.get("result", {}).get("data")
        path = os.path.join(out, f"{route}.png")
        if data:
            open(path, "wb").write(base64.b64decode(data))
        results[route] = {"chars": len(text), "stats": counts, "shot": path, "head": text[:120].replace("\n", " | ")}

    cdp.eval("location.hash = '#/dashboard'")
    print("\n=== 页面渲染结果 ===")
    for r, v in results.items():
        print(f"{r:10s} chars={v['chars']:5d} stats={v['stats']}  {v['head']}")
    print("\n=== 控制台错误 ===")
    print("\n".join(errors[:20]) if errors else "（无）")

    proc.kill()
    ok = all(v["chars"] > 40 for v in results.values()) and not errors
    print("\nRESULT:", "PASS" if ok else "CHECK")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

