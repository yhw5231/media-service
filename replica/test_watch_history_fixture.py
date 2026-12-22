"""Disposable real backend for the Flutter history contract test (not production)."""
import json
import os
import socket
import tempfile
import time


def main():
    with tempfile.TemporaryDirectory(prefix="tvk-history-contract-") as directory:
        os.environ["TVK_DB"] = os.path.join(directory, "test.db")
        os.environ["TVK_KEEPALIVE"] = "0"
        os.environ["TVK_ADMIN_USER"] = "contract_admin"
        os.environ["TVK_ADMIN_PASS"] = "contract_password"
        os.environ.pop("TVK_REDIS_URL", None)
        import uvicorn
        from server.main import app
        from server import appusers, watch_history

        user, _ = appusers.register("history_contract", "contract_password")
        at = time.time_ns() // 1_000_000 - 100000
        changes = [{"op": "put", "vid": f"seed-{i}", "at": at + i, "mutation": f"seed-{i}",
                    "record": {"title": f"Contract movie {i}", "position": 10000, "duration": 100000,
                               "cover": "https://example.test/repeated-cover-for-compression.jpg"}} for i in range(50)]
        for start in range(0, len(changes), 32):
            watch_history.sync(user["id"], changes=watch_history.validate_changes(changes[start:start+32]))
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            print(json.dumps({"url": f"http://127.0.0.1:{listener.getsockname()[1]}",
                              "token_a": appusers.issue_session(user["id"], device_id="a")["token"],
                              "token_b": appusers.issue_session(user["id"], device_id="b")["token"],
                              "user_id": user["id"]}), flush=True)
            uvicorn.Server(uvicorn.Config(app, log_level="warning")).run(sockets=[listener])


if __name__ == "__main__":
    main()
