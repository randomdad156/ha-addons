"""Starts the Atelier print relay again when it is not running.

Windows Task Scheduler runs this every few minutes (install.ps1 adds the task "Atelier print
relay watchdog"). If nothing answers on the relay's port, it starts atelier_print_relay.py
without a window and notes it in relay.log. Settings come from config.json next to it.
"""
import json
import os
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))


def listening(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=3):
            return True
    except OSError:
        return False


def main():
    try:
        with open(os.path.join(HERE, "config.json"), encoding="utf-8-sig") as f:
            port = int(json.load(f).get("listen") or 8732)
    except (OSError, ValueError):
        port = 8732
    if listening(port):
        return
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.Popen([sys.executable, os.path.join(HERE, "atelier_print_relay.py")], cwd=HERE,
                     creationflags=flags, close_fds=True)
    try:
        with open(os.path.join(HERE, "relay.log"), "a", encoding="utf-8") as f:
            f.write("%s watchdog: relay was not running, started it\n" % time.strftime("%Y-%m-%d %H:%M:%S"))
    except OSError:
        pass


if __name__ == "__main__":
    main()
