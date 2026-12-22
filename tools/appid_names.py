"""逐个候选 appid 抓授权页，看页面里出现的应用名（中文），确认哪个是腾讯视频。"""
import hashlib
import re
import time
import urllib.parse
import urllib.request

PKG = "com.tencent.qqlive"
CERT = "106409a8f91a970d58beb2263ce7550f"
UA = ("Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Version/4.0 Chrome/120.0.6099.230 Mobile Safari/537.36")
APPIDS = ["1106035504", "1107597597", "1104466820", "1108291530",
          "1100111892", "1100000026", "1103201619"]


def url_for(appid: str, ts: int) -> str:
    sign = hashlib.md5(f"{PKG}_{CERT}_{ts}".encode()).hexdigest()
    q = {"client_id": appid, "pf": "openmobile_android", "sign": sign, "time": str(ts),
         "display": "mobile", "response_type": "token", "redirect_uri": "auth://tauth.qq.com/",
         "cancel_display": "1", "switch": "1", "compat_v": "1", "style": "qr"}
    return "https://openmobile.qq.com/oauth2.0/m_authorize?" + urllib.parse.urlencode(q)


def fetch(u: str) -> tuple[int, str]:
    try:
        r = urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": UA}), timeout=20)
        return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:  # type: ignore[attr-defined]
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        return 0, str(e)[:100]


ts = int(time.time())
for aid in APPIDS:
    u = url_for(aid, ts)
    st, html = fetch(u)
    names = [n for n in dict.fromkeys(re.findall(r"[\u4e00-\u9fa5]{2,12}", html))]
    keep = [n for n in names if any(k in n for k in ("视频", "王者", "荣耀", "腾讯", "授权", "登录", "下载", "扫"))]
    qr = re.search(r'ptqrshow[^"\']{0,120}', html)
    print(f"\n=== {aid} HTTP {st} len={len(html)}")
    print("  中文串:", keep[:10])
    if qr:
        print("  二维码:", qr.group(0)[:140])
    time.sleep(0.6)
