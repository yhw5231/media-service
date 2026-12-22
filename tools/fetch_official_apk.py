"""用无头浏览器过掉应用宝的 JS 挑战，把官方 APK 下下来。

用途：官方 APK 里带的是**腾讯正式签名证书**，我们要它来算 QQ 的
`sign = md5(pkgName + "_" + md5(certDER) + "_" + time)`（docs/15 §19）。
"""
from __future__ import annotations

import base64
import glob
import json
import os
import subprocess
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cdp_check import CDP, EDGE_CANDIDATES  # noqa: E402

CDP_PORT = 9555
OUT_DIR = r"D:\NET\ai\media-service\temp\apk\_apk"
TARGET = "https://sj.qq.com/appdetail/com.tencent.qqlive"


def main() -> int:
    os.makedirs(OUT_DIR, exist_ok=True)
    for f in glob.glob(os.path.join(OUT_DIR, "*")):
        try:
            os.remove(f)
        except Exception:
            pass

    browser = next((p for p in EDGE_CANDIDATES if os.path.exists(p)), None)
    if not browser:
        raise SystemExit("未找到浏览器")
    proc = subprocess.Popen([
        browser, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
        f"--remote-debugging-port={CDP_PORT}", "--window-size=1400,1000", TARGET,
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    pages = []
    for _ in range(50):
        try:
            pages = [t for t in json.loads(urllib.request.urlopen(
                f"http://127.0.0.1:{CDP_PORT}/json/list", timeout=2).read()) if t.get("type") == "page"]
            if pages:
                break
        except Exception:
            time.sleep(0.4)
    if not pages:
        proc.kill()
        print("CDP 未就绪")
        return 2

    cdp = CDP(pages[0]["webSocketDebuggerUrl"])
    cdp.send("Page.enable")
    cdp.send("Runtime.enable")
    # 允许下载到指定目录
    cdp.send("Page.setDownloadBehavior", {"behavior": "allow", "downloadPath": OUT_DIR})
    time.sleep(8)

    # 抓页面里所有 apk 链接
    urls = cdp.eval(
        "(function(){var s=new Set();document.querySelectorAll('a[href]').forEach(function(a){"
        "if(/\\.apk/.test(a.href))s.add(a.href)});"
        "var h=document.documentElement.innerHTML;var m=h.match(/https?:[^\"'\\\\s]+?\\.apk/g)||[];"
        "m.forEach(function(x){s.add(x)});return [...s].slice(0,8)})()") or []
    print("页面里的 apk 链接:", json.dumps(urls, ensure_ascii=False)[:400])

    # 直接让浏览器去下（同一会话，JS 挑战已过）
    for u in urls[:4]:
        print("下载:", u[:120])
        cdp.eval("(function(){var a=document.createElement('a');a.href=arguments[0];"
                 "a.download='';document.body.appendChild(a);a.click();return 1})(%s)" % json.dumps(u))
        time.sleep(20)
        got = [f for f in glob.glob(os.path.join(OUT_DIR, "*")) if os.path.getsize(f) > 1024 * 1024]
        if got:
            break

    time.sleep(25)
    files = [(f, os.path.getsize(f)) for f in glob.glob(os.path.join(OUT_DIR, "*"))]
    print("\n下载目录:")
    for f, sz in files:
        print(f"  {os.path.basename(f)}  {sz/1024/1024:.1f} MB")
    proc.kill()
    big = [f for f, sz in files if sz > 10 * 1024 * 1024]
    if not big:
        print("\n没有拿到 APK —— 应用宝的 JS 挑战/CDN 防盗链需要人工点一次")
        return 3
    print("\nAPK:", big[0])
    return 0


if __name__ == "__main__":
    sys.exit(main())
