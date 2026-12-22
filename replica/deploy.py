"""Deploy and discover existing PostgreSQL/Redis containers (Windows/Linux host).
Run: python deploy.py [--dry-run] [--no-build]
No Docker socket is exposed to the application container.
"""
from __future__ import annotations
import argparse
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent

def docker(*args):
    result = subprocess.run(["docker", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode:
        raise RuntimeError("docker "+" ".join(args)+": "+result.stderr.strip())
    return result.stdout.strip()

def inspect(ids):
    return json.loads(docker("inspect", *ids)) if ids else []

def classify(info):
    name = info.get("Name", "").lstrip("/")
    cfg = info.get("Config") or {}
    image = cfg.get("Image", "")
    settings = info.get("NetworkSettings") or {}
    ports = set((cfg.get("ExposedPorts") or {}).keys()) | set((settings.get("Ports") or {}).keys())
    published = set()
    for entries in (settings.get("Ports") or {}).values():
        for entry in entries or []:
            published.add(str(entry.get("HostPort", "")))
    text = (name+" "+image).lower()
    matches = []
    if re.search(r"postgres|postgresql|(^|[_. /-])pg([0-9_. /:-]|$)", text) or "5432/tcp" in ports or "5432" in published: matches.append("postgresql")
    if re.search(r"redis|valkey|keydb", text) or "6379/tcp" in ports or "6379" in published: matches.append("redis")
    return matches

def plan(app, containers):
    networks = (app.get("NetworkSettings") or {}).get("Networks") or {}
    networks = [n for n in networks if n not in ("bridge", "host", "none")]
    if not networks: raise RuntimeError("应用没有可提供容器 DNS 的自定义网络，请使用本项目 docker compose 部署")
    operations = []
    for info in containers:
        if info.get("Id") == app.get("Id"): continue
        kinds = classify(info)
        if not kinds: continue
        name = info["Name"].lstrip("/")
        attached = (info.get("NetworkSettings") or {}).get("Networks") or {}
        for network in networks:
            operations.append({"name": name, "kinds": kinds, "network": network, "connected": network in attached})
    return operations

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="Inspect only; do not build, start, or attach containers")
    parser.add_argument("--no-build", action="store_true")
    args = parser.parse_args()
    docker("version", "--format", "{{.Server.Version}}")
    if not args.dry_run:
        docker("compose", "up", "-d", *([] if args.no_build else ["--build"]))
    ids = docker("compose", "ps", "-q", "tvk-replica").split()
    if not ids:
        if args.dry_run:
            print("Application has not been created. Candidate containers:")
            for info in inspect(docker("ps", "-q").split()):
                kinds=classify(info)
                if kinds: print(info["Name"].lstrip("/"), ", ".join(kinds))
            print("Run without --dry-run to create the application and attach candidates.")
            return
        raise RuntimeError("Cannot find compose service tvk-replica")
    app = inspect(ids)[0]
    operations = plan(app, inspect(docker("ps", "-q").split()))
    for op in operations:
        state = "already connected" if op["connected"] else "would connect" if args.dry_run else "connecting"
        print(f"{op['name']} ({', '.join(op['kinds'])}) -> {op['network']}: {state}")
        if not op["connected"] and not args.dry_run:
            try:
                docker("network", "connect", "--alias", op["name"], op["network"], op["name"])
            except RuntimeError:
                # Another deploy may have attached it between inspect and connect.
                refreshed=inspect([op["name"]])[0]
                if op["network"] not in refreshed["NetworkSettings"]["Networks"]: raise
    print("Open /setup to configure SQLite or Redis. Use container names and INTERNAL ports.")
    print("Discovered PostgreSQL containers are attached for connectivity; this release keeps durable data in SQLite.")
    print("Redis credentials are entered in /setup or TVK_REDIS_URL; they are never discovered from container environments.")

if __name__ == "__main__":
    try: main()
    except (RuntimeError, OSError, ValueError) as exc:
        raise SystemExit(str(exc))

