"""Stand-in for `java -jar server.jar` in tests.

Runs a FakeRconServer and behaves like a Minecraft server on 'stop'.
"""
from __future__ import annotations

import argparse
import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fakes import FakeRconServer, default_handler  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--password", default="test-pass")
    ap.add_argument("--ready-after", type=float, default=0.0)
    ap.add_argument("--crash-after", type=float, default=None)
    ap.add_argument("--exit-after", type=float, default=None)
    ap.add_argument("--code", type=int, default=0)
    ap.add_argument("--slow-stop", action="store_true")
    ap.add_argument("--write-crash-report", default=None,
                    help="folder (server dir) in which to write crash-reports/crash.txt before exiting")
    ap.add_argument("--flush-reply", default=None, help="reply to save-all flush")
    ap.add_argument("--fail-save-on", action="store_true", help="drop the connection on save-on")
    a, _unknown = ap.parse_known_args()  # ignore java-style args like -Xmx7G

    def exit_now(code: int) -> None:
        if code == 0:  # like Minecraft: a normal shutdown is written to logs/latest.log
            logs = Path.cwd() / "logs"
            logs.mkdir(exist_ok=True)
            with open(logs / "latest.log", "a", encoding="utf-8") as f:
                f.write("[12:00:00] [Server thread/INFO]: Stopping server\n")
        if a.write_crash_report:
            d = Path(a.write_crash_report) / "crash-reports"
            d.mkdir(parents=True, exist_ok=True)
            (d / "crash-test.txt").write_text("crash")
        os._exit(code)

    def handler(cmd: str):
        if cmd == "stop":
            if not a.slow_stop:
                threading.Timer(0.3, exit_now, args=(0,)).start()
            return "Stopping the server"
        if cmd.startswith("save-all") and a.flush_reply is not None:
            return a.flush_reply
        if cmd == "save-on" and a.fail_save_on:
            from fakes import CLOSE
            return CLOSE
        return default_handler(cmd)

    if a.crash_after is not None:
        threading.Timer(a.crash_after, exit_now, args=(1,)).start()
    if a.exit_after is not None:
        threading.Timer(a.exit_after, exit_now, args=(a.code,)).start()
    time.sleep(a.ready_after)
    srv = FakeRconServer(password=a.password, handler=handler, port=a.port)
    # Record received commands to a file so tests can inspect them.
    log_path = Path.cwd() / "fake_rcon_received.txt"

    orig_handler = srv.handler

    def logging_handler(cmd: str):
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(cmd + "\n")
        return orig_handler(cmd)

    srv.handler = logging_handler
    srv.start()
    while True:
        time.sleep(1)


if __name__ == "__main__":
    main()
