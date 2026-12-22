"""运行中的服务端代码版本（GitHub 仓库提交），与模拟的 App 版本无关。

后台页面和 ``/api/health`` 以前把 ``APP_VERSION_NAME``（腾讯视频客户端的版本）
当作本项目的版本展示。这里改为读取当前代码所在的 Git 提交：

* 本地源码运行：直接解析仓库的 ``.git/HEAD``（不依赖系统是否安装 git）；
* 容器/打包运行：可通过 ``TVK_CODE_VERSION`` 注入构建时的提交号；
* 两者都没有时返回 ``unknown``，绝不回落到腾讯 App 版本。

应用版本（cKey / getvinfo / 登录参数）是另一项运行时设置，见
``settings_service.app_version()``。
"""
from __future__ import annotations

import os
import re
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import Any

#: 本项目所在的 GitHub 仓库（用于生成提交链接，不参与任何上游请求）。
GITHUB_REPOSITORY = "https://github.com/yhw5231/media-service"

#: 显式覆盖代码版本。部署脚本在构建容器前写入 ``git rev-parse HEAD``。
ENV_CODE_VERSION = "TVK_CODE_VERSION"

UNKNOWN = "unknown"
_HEX_REVISION = re.compile(r"^[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?$")
_REF_RE = re.compile(r"^refs/[A-Za-z0-9._/-]+$")


def _project_root() -> Path:
    """源码布局是 ``仓库/replica/server``，容器内是 ``/app/server`` + 只读 ``/app/.git``。"""
    server_dir = Path(__file__).resolve().parent
    for candidate in (server_dir.parent, *server_dir.parents):
        if (candidate / ".git").exists():
            return candidate
    return Path(__file__).resolve().parents[2]


PROJECT_ROOT = _project_root()


def _git_dir(root: Path) -> Path | None:
    """定位工作树的 git 目录，兼容 ``.git`` 文件（worktree/submodule）。"""
    dotgit = Path(root) / ".git"
    try:
        if dotgit.is_dir():
            return dotgit
        if dotgit.is_file():
            first = dotgit.read_text(encoding="utf-8", errors="replace").splitlines()[0]
            if first.lower().startswith("gitdir:"):
                target = Path(first.split(":", 1)[1].strip())
                if not target.is_absolute():
                    target = dotgit.parent / target
                return target.resolve()
    except (OSError, IndexError):
        return None
    return None


def _common_git_dir(git_dir: Path) -> Path:
    """worktree 的 refs 通常位于 common dir；普通仓库就是 git_dir 本身。"""
    try:
        raw = (git_dir / "commondir").read_text(encoding="utf-8").strip()
        if raw:
            path = Path(raw)
            return path if path.is_absolute() else (git_dir / path).resolve()
    except OSError:
        pass
    return git_dir


def _packed_ref(git_dir: Path, ref: str) -> str:
    for base in (git_dir, _common_git_dir(git_dir)):
        try:
            lines = (base / "packed-refs").read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            if not line or line.startswith(("#", "^")):
                continue
            parts = line.split(" ", 1)
            if len(parts) == 2 and parts[1].strip() == ref and _HEX_REVISION.fullmatch(parts[0]):
                return parts[0].lower()
    return ""


def _resolve_ref(git_dir: Path, ref: str, depth: int = 0) -> str:
    if depth > 8 or not _REF_RE.fullmatch(ref) or ".." in ref.split("/"):
        return ""
    for base in (git_dir, _common_git_dir(git_dir)):
        try:
            raw = (base / ref).read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if raw.startswith("ref: "):
            return _resolve_ref(git_dir, raw[5:].strip(), depth + 1)
        if _HEX_REVISION.fullmatch(raw):
            return raw.lower()
    return _packed_ref(git_dir, ref)


def read_git_revision(root: str | os.PathLike[str] = PROJECT_ROOT) -> str:
    """从工作树的 Git 元数据读取 HEAD 的完整提交号；读不到返回空串。"""
    git_dir = _git_dir(Path(root))
    if git_dir is None:
        return ""
    try:
        head = (git_dir / "HEAD").read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""
    if head.startswith("ref: "):
        return _resolve_ref(git_dir, head[5:].strip())
    return head.lower() if _HEX_REVISION.fullmatch(head) else ""


@lru_cache(maxsize=4)
def _git_metadata(root: str) -> tuple[str, str]:
    """可选补充提交日期与标题；没有 git 命令或对象库时为空，不影响版本号。"""
    try:
        proc = subprocess.run(
            ["git", "-C", root, "log", "-1", "--format=%cI%n%s", "HEAD"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=2, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return "", ""
    if proc.returncode != 0:
        return "", ""
    lines = proc.stdout.strip().splitlines()
    return (lines[0] if lines else "", lines[1] if len(lines) > 1 else "")


def code_version_info(root: str | os.PathLike[str] = PROJECT_ROOT) -> dict[str, Any]:
    """返回后台展示与健康检查共用的代码版本信息。

    ``version`` 是短提交号（UI 显示），``full`` 是完整 SHA（可核对/跳转）。
    ``TVK_CODE_VERSION`` 优先级最高，供无 ``.git`` 的容器镜像注入。
    """
    override = os.getenv(ENV_CODE_VERSION, "").strip()
    if override:
        # 环境变量可写完整 SHA、短 SHA 或发布标签；过滤控制字符。
        override = "".join(ch for ch in override if 32 <= ord(ch) < 127)[:100]
        full = override.lower() if _HEX_REVISION.fullmatch(override) else ""
        short = full[:7] if full else override
        return {
            "version": short or UNKNOWN,
            "full": full or override,
            "source": "env",
            "date": "",
            "subject": "",
            "url": f"{GITHUB_REPOSITORY}/commit/{full or override}",
            "repository": GITHUB_REPOSITORY,
        }

    root_text = str(Path(root).resolve())
    full = read_git_revision(root_text)
    if full:
        date, subject = _git_metadata(root_text)
        short = full[:7]
        return {
            "version": short,
            "full": full,
            "source": "git",
            "date": date,
            "subject": subject,
            "url": f"{GITHUB_REPOSITORY}/commit/{full}",
            "repository": GITHUB_REPOSITORY,
        }
    return {
        "version": UNKNOWN,
        "full": "",
        "source": "unknown",
        "date": "",
        "subject": "",
        "url": GITHUB_REPOSITORY,
        "repository": GITHUB_REPOSITORY,
    }


def code_version() -> str:
    """当前运行代码的 GitHub 短提交号（或环境变量覆盖值）。"""
    return str(code_version_info()["version"])
