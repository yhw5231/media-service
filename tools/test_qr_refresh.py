"""测试：强制换 ptqrshow 的 t 参数是否真能拿到新二维码。"""
import json
import sys
import time
import urllib.request

sys.path.insert(0, r"D:\NET\ai\media-service\tools")
from cdp_check import CDP  # noqa: E402

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 9970

pages = [t for t in json.loads(
    urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/list", timeout=3).read())
    if t.get("type") == "page"]
if not pages:
    print("没有页面")
    raise SystemExit(1)

cdp = CDP(pages[0]["webSocketDebuggerUrl"])
cdp.send("Runtime.enable")

src1 = cdp.eval("(function(){var i=document.querySelector('img[src*=ptqrshow]');return i?i.src:''})()")
print("src1:", str(src1)[:130])

# 强制换 t 并重置 e=0
js = """
(function(){
  var img=document.querySelector('img[src*=ptqrshow]');
  if(!img) return 'NO_IMG';
  var u=img.src.replace(/&t=[0-9.]+/,'&t='+Math.random()).replace(/&e=\\d+/,'&e=0');
  img.src=u;
  return u;
})()
"""
src2 = cdp.eval(js)
print("src2:", str(src2)[:130])
time.sleep(3)

src3 = cdp.eval("(function(){var i=document.querySelector('img[src*=ptqrshow]');"
                "return i?i.src:''})()")
print("当前 src:", str(src3)[:130])
print("t 变了吗:", src1 != src3)

# 下载两张图对比字节
def dl(u):
    try:
        req = urllib.request.Request(u, headers={
            "User-Agent": "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36",
            "Referer": "https://xui.ptlogin2.qq.com/"})
        return urllib.request.urlopen(req, timeout=15).read()
    except Exception as e:
        return b"ERR:" + str(e)[:60].encode()

a, b = dl(src1), dl(src3)
print("图1:", len(a), "字节 | 图2:", len(b), "字节 | 不同:", a != b)
print("图1 头:", a[:16].hex())
print("图2 头:", b[:16].hex())