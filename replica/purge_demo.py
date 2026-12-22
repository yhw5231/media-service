"""一键清理旧库里的演示数据（默认 dry-run）。

本项目已删除演示数据的**写入**逻辑；这个脚本只负责把老库里已经写进去的行清掉：
演示片库（catalog）、演示登录用户（users）、演示服务用户（app_users + 设备）、
演示账号池账号（accounts）、默认联调 API Key。

用法（在 `replica/` 目录下）：

    python purge_demo.py                          # 预览，不写库
    python purge_demo.py --apply                  # 真删
    python purge_demo.py --apply --parts accounts,api_keys
    python purge_demo.py --db D:\\path\\replica.db  # 指定库文件
"""
from __future__ import annotations

import argparse
import json
import os
import sys


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="清理历史演示数据（默认只预览）")
    ap.add_argument("--apply", action="store_true", help="真正删除（默认只统计）")
    ap.add_argument(
        "--parts",
        default="",
        help="只清某几类，逗号分隔：catalog,users,app_users,accounts,api_keys（默认全部）",
    )
    ap.add_argument("--db", default="", help="指定 SQLite 库文件（默认用 server/config.py 的 TVK_DB）")
    args = ap.parse_args(argv)

    if args.db:
        os.environ["TVK_DB"] = args.db

    from server import purge  # 延迟导入：先让 --db 生效

    parts = [p.strip() for p in args.parts.split(",") if p.strip()] or None
    report = purge.purge_demo_data(apply=args.apply, parts=parts)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if not args.apply:
        print("\n预览模式：确认无误后加 --apply 才会真正删除。")
    else:
        print("\n已删除上面 deleted 里统计的行。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
