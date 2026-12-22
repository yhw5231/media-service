"""账号昵称/头像提取自检（纯本地，不访问上游、不写数据库）。

运行：python verify_profile.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("TVK_DB", os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                             "data", "verify_only.db"))

from server import accounts  # noqa: E402
from server.routers.qrlogin import _profile_from_login  # noqa: E402


def main() -> int:
    # 1) QQ 侧票据（AuthCenter/QQ_CODE、QQ_HULIAN 走这条）
    assert _profile_from_login({
        "qquser_token_info": {"qq_nick_name": "深蓝的鱼",
                              "qq_faceimage_url": "https://tvpic.gtimg.cn/head/x/160"},
    }) == ("深蓝的鱼", "https://tvpic.gtimg.cn/head/x/160")

    # 2) anywhere_door / KMM 的 user_info
    assert _profile_from_login({
        "user_info": {"user_nick": "。", "user_head": "https://tvpic.gtimg.cn/head/y/160"},
    }) == ("。", "https://tvpic.gtimg.cn/head/y/160")

    # 3) 什么都没有时返回空串，由调用方决定默认值
    assert _profile_from_login({}) == ("", "")

    # 4) 续期响应字段 6 = user_info{1:user_nick,2:user_head} 的 PB 解析
    nick = "。".encode()
    url = b"https://tvpic.gtimg.cn/head/z/160"
    inner = b"\x0a" + bytes([len(nick)]) + nick + b"\x12" + bytes([len(url)]) + url
    raw = b"\x32" + bytes([len(inner)]) + inner          # field 6, wire type 2
    top = accounts._pb_parse(raw)
    info = accounts._pb_parse(top[6])
    assert info[1].decode() == "。"
    assert info[2].decode() == url.decode()

    print("profile checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
