"""验证 sign 不再为空，且授权页真的渲染出二维码。"""
import sys
import time
import urllib.parse
import urllib.request

sys.path.insert(0, r"D:\NET\ai\media-service\replica")
sys.path.insert(0, r"D:\NET\ai\media-service\tools")

import importlib.util

from server import applogin

spec = importlib.util.spec_from_file_location("qqal", r"D:\NET\ai\media-service\tools\qq_account_login.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

ts = str(int(time.time()))
cert = mod.load_cert_der()
sign = applogin.qq_sign(mod.PKG, cert, ts)
print("cert DER:", len(cert), "bytes")
print("sign:", sign, "len", len(sign))
url = applogin.qq_authorize_url(sign=sign, ts=ts)
import re
url = re.sub(r"response_type=[a-z]+", "response_type=code", url)
print("URL:", url[:170])
print("sign 非空:", "sign=&" not in url)

# 抓页面看是否含二维码线索
UA = ("Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Version/4.0 Chrome/120.0.6099.230 Mobile Safari/537.36")
r = urllib.request.urlopen(urllib.request.Request(
    url, headers={"User-Agent": UA}), timeout=20)
body = r.read().decode("utf-8", "replace")
print(f"\n页面: HTTP {r.status}  len={len(body)}")
for kw in ("ptqrshow", "qrcode", "二维码", "授权", "invalid", "错误", "sign"):
    if kw in body:
        i = body.find(kw)
        print(f"  「{kw}」…{body[max(0, i - 50):i + 90].replace(chr(10), ' ')[:150]}")
        break
has_qr = "ptqrshow" in body or "qrcode" in body
print("含二维码引用:", has_qr)