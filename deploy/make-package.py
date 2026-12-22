#!/usr/bin/env python3
"""生成跨平台正确的部署包（media-service-deploy.zip）。

为什么不用 PowerShell 的 Compress-Archive：
  在 Windows PowerShell 5.1 下它写出的 zip 条目名用**反斜杠**（`media-service-deploy\\bootstrap.ps1`），
  Linux/macOS 上 `unzip` 会把它当成一个带反斜杠的文件名，目录层级全丢 —— 这正是
  「Linux 路径问题」的根源。本脚本用 zipfile 显式写 `/` 分隔的条目名，
  并顺手处理行尾与可执行位：
    * `.sh`   -> LF 行尾 + 0755 权限（Linux 可直接执行）
    * `.ps1`  -> UTF-8 with BOM + CRLF 行尾（Windows PowerShell 5.1 必需）
    * 其它文本 -> LF

用法：
    python deploy/make-package.py                  # 默认输出 build/media-service-deploy.zip
    python deploy/make-package.py -o D:/tmp/x.zip
"""
from __future__ import annotations

import argparse
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEPLOY = ROOT / "deploy"
REPLICA = ROOT / "replica"
PKG_NAME = "media-service-deploy"

# (源文件, 包内路径)
FILES = [
    (DEPLOY / "bootstrap.ps1", "bootstrap.ps1"),
    (DEPLOY / "bootstrap.sh", "bootstrap.sh"),
    (DEPLOY / "README.md", "README.md"),
    (REPLICA / ".env.example", "env.example"),
    (DEPLOY / "nginx-upstream-relay.conf", "nginx-upstream-relay.conf"),
    (ROOT / "docs/56_上游代理策略与专属云电脑转发.md", "upstream-relay.md"),
]

BOM = b"\xef\xbb\xbf"


def _read_text(path: Path) -> str:
    """按 UTF-8 读取（容忍 BOM），并统一换行为 LF。"""
    raw = path.read_bytes()
    if raw.startswith(BOM):
        raw = raw[3:]
    text = raw.decode("utf-8")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _payload(path: Path) -> bytes:
    """按目标平台要求产出字节：sh=LF，ps1=BOM+CRLF，其它=LF。"""
    text = _read_text(path)
    if path.suffix == ".ps1":
        return BOM + text.replace("\n", "\r\n").encode("utf-8")
    return text.encode("utf-8")


def build(out: Path) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        # 目录条目（大多数解压工具会据此建目录，显式写上更稳）
        dir_info = zipfile.ZipInfo(f"{PKG_NAME}/")
        dir_info.external_attr = (0o755 << 16) | 0x10
        zf.writestr(dir_info, b"")

        for src, name in FILES:
            if not src.exists():
                raise SystemExit(f"缺少源文件：{src}")
            data = _payload(src)
            info = zipfile.ZipInfo(f"{PKG_NAME}/{name}")
            info.compress_type = zipfile.ZIP_DEFLATED
            # 0755 for .sh（可执行），0644 其它
            mode = 0o755 if name.endswith(".sh") else 0o644
            info.external_attr = mode << 16
            zf.writestr(info, data)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成部署包 media-service-deploy.zip")
    parser.add_argument("-o", "--out", default=str(ROOT / "build" / f"{PKG_NAME}.zip"))
    args = parser.parse_args(argv)

    out = build(Path(args.out))
    with zipfile.ZipFile(out) as zf:
        print(f"已生成：{out}  ({out.stat().st_size / 1024:.1f} KB)")
        for info in zf.infolist():
            if info.is_dir():
                continue
            data = zf.read(info)
            crlf = data.count(b"\r\n")
            mode = (info.external_attr >> 16) & 0o777
            print(f"  {info.filename:<28} {len(data):>6} B  mode={mode:o}  CRLF={crlf}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
