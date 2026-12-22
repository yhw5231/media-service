"""Build and serve platform-specific, self-contained relay downloads."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parent


def default_release_dir():
    """Return a per-user artifact directory outside the source checkout."""
    # TVK_RELAY_RELEASES is the deployment/container name.  Keep the singular
    # TVK_RELAY_RELEASE_DIR alias for local build scripts and older deployments.
    configured = (os.environ.get("TVK_RELAY_RELEASES")
                  or os.environ.get("TVK_RELAY_RELEASE_DIR"))
    if configured:
        return Path(configured).expanduser()
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        return base / "TVK Relay" / "releases"
    base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return base / "tvk-relay" / "releases"


RELEASES = default_release_dir()
PLATFORMS = {
    "windows-x64": ("tvk-relay.exe", "Windows x64 图形版"),
    "linux-x64": ("tvk-relay", "Linux x64"),
}
RUNTIME_SOURCES = ("agent.py", "gui.py", "secure.py", "requirements.txt")


class PackageUnavailable(Exception):
    pass


def source_digest():
    digest = hashlib.sha256()
    for name in RUNTIME_SOURCES:
        # Git checkouts on Windows may use CRLF; hash the same logical source.
        digest.update(name.encode() + b"\0")
        digest.update((ROOT / name).read_text(encoding="utf-8-sig").encode("utf-8"))
        digest.update(b"\0")
    return digest.hexdigest()


def verify_executable(data, platform):
    if platform == "windows-x64":
        if len(data) < 64 or data[:2] != b"MZ":
            raise ValueError("Windows package must contain a PE executable")
        offset = int.from_bytes(data[60:64], "little")
        if (len(data) < offset + 94 or data[offset:offset + 4] != b"PE\0\0"
                or int.from_bytes(data[offset + 4:offset + 6], "little") != 0x8664
                or int.from_bytes(data[offset + 24:offset + 26], "little") != 0x20B
                or int.from_bytes(data[offset + 92:offset + 94], "little") != 2):
            raise ValueError("Windows package must be an x64 GUI executable (--windowed)")
    elif platform == "linux-x64":
        if (len(data) < 64 or data[:6] != b"\x7fELF\x02\x01"
                or int.from_bytes(data[18:20], "little") != 62):
            raise ValueError("Linux package must contain an x64 ELF executable")
    else:
        raise ValueError("Unsupported relay platform")


def _write(archive, name, data, executable=False):
    info = zipfile.ZipInfo(name)
    info.create_system = 3
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = (0o100755 if executable else 0o100644) << 16
    archive.writestr(info, data)


def release_path(platform, output_dir=None):
    if platform not in PLATFORMS:
        raise ValueError("请选择 Windows x64 或 Linux x64")
    directory = Path(output_dir).expanduser() if output_dir is not None else RELEASES
    return directory / f"tvk-relay-{platform}.zip"


def write_release(platform, binary, output_dir=None):
    target = release_path(platform, output_dir)
    data = Path(binary).read_bytes()
    verify_executable(data, platform)
    manifest = {
        "format": 1, "platform": platform, "source_sha256": source_digest(),
        "binary_sha256": hashlib.sha256(data).hexdigest(),
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".zip.tmp")
    with zipfile.ZipFile(temporary, "w") as archive:
        _write(archive, PLATFORMS[platform][0], data, executable=True)
        _write(archive, "manifest.json", json.dumps(manifest, indent=2).encode())
    temporary.replace(target)
    return target


def load_release(platform):
    path = release_path(platform)
    name = PLATFORMS[platform][0]
    try:
        with zipfile.ZipFile(path) as archive:
            if set(archive.namelist()) != {name, "manifest.json"}:
                raise ValueError("Unexpected release contents")
            manifest = json.loads(archive.read("manifest.json"))
            data = archive.read(name)
        if (manifest.get("format") != 1 or manifest.get("platform") != platform
                or manifest.get("source_sha256") != source_digest()
                or manifest.get("binary_sha256") != hashlib.sha256(data).hexdigest()):
            raise ValueError("Release does not match source or checksum")
        verify_executable(data, platform)
        return data
    except (OSError, ValueError, KeyError, AttributeError, zipfile.BadZipFile) as exc:
        raise PackageUnavailable(f"{PLATFORMS[platform][1]}程序包缺失或损坏，请更新完整服务端程序后重试") from exc


def build_download(platform, pairing_key, server=""):
    binary = load_release(platform)
    windows = platform == "windows-x64"
    config = {"server": server, "pairing_key": pairing_key, "auto_connect": True, "autostart": windows}
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        _write(archive, PLATFORMS[platform][0], binary, executable=True)
        _write(archive, "config.json", json.dumps(config, ensure_ascii=False, indent=2).encode())
        readme = ROOT / ("README.windows.md" if windows else "README.linux.md")
        _write(archive, "README.md", readme.read_text(encoding="utf-8-sig").encode())
        if not windows:
            for name in ("start.sh", "tvk-relay.service"):
                _write(archive, name, (ROOT / name).read_text(encoding="utf-8-sig").encode(), name.endswith(".sh"))
    return output.getvalue()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Record a built relay executable for server downloads")
    parser.add_argument("--platform", required=True, choices=PLATFORMS)
    parser.add_argument("--binary", required=True)
    parser.add_argument("--release-dir", "--output-dir", dest="output_dir", default=str(RELEASES),
                        help="外部发行包目录 (default: %(default)s)")
    args = parser.parse_args()
    print(write_release(args.platform, args.binary, args.output_dir))
