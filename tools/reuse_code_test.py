"""测试：已保存的 code 能否再用一次（在任何 door 上）。

Code 是单次有效，但不同服务端可能各自消费。这一步只需一次请求，验证成本极低。
"""
import asyncio
import json
import sys

sys.path.insert(0, r"D:\NET\ai\media-service\replica")

from server import applogin  # noqa: E402


async def main():
    d = json.load(open(r"D:\NET\ai\media-service\tools\_qq_code_result.json", encoding="utf-8"))
    code = str(d.get("code") or "")
    print("旧 code:", code[:16] + "…", "len", len(code), "| 采集时间:", d.get("result", {}).get("code_len"))

    print("\n=== 用旧 code 试 anywhere_door.Account/Login ===")
    res = await applogin.account_login(third_type=1, code=code)
    print("  func-ret:", res.get("trpc_func_ret"))
    print("  msg:", str(res.get("trpc_error_msg"))[:140])
    lr = res.get("login_response") or {}
    print("  login_response keys:", list(lr.keys())[:8] if lr else "(空)")
    if lr.get("vurefresh"):
        print("  ✓ vurefresh 拿到:", str(lr["vurefresh"])[:24])
        open(r"D:\NET\ai\media-service\tools\_qq_account.json", "w", encoding="utf-8").write(
            json.dumps({"code": code, "result": res}, ensure_ascii=False, indent=2))
    return 0


asyncio.run(main())