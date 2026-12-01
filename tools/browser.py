#!/usr/bin/env python3
"""Drive headless Firefox through its built-in Marionette protocol (stdlib only): navigate, run JS, screenshot."""

from __future__ import annotations

import base64
import json
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path


class Browser:
    def __init__(self, width: int = 1280, height: int = 1000, port: int = 2829) -> None:
        self.profile = tempfile.mkdtemp(prefix="ffm-", dir="/tmp/control")
        Path(self.profile, "user.js").write_text(f'user_pref("marionette.port", {port});\n')
        self.proc = subprocess.Popen(["firefox", "--headless", "--marionette", "--no-remote", "--profile", self.profile],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                self.sock = socket.create_connection(("127.0.0.1", port), timeout=30)
                break
            except OSError:
                time.sleep(0.2)
        else:
            self.close()
            raise RuntimeError("Firefox Marionette did not start")
        self.buf = b""
        self._read()  # handshake
        self.msg = 0
        self.cmd("WebDriver:NewSession", {"capabilities": {}})
        self.cmd("WebDriver:SetWindowRect", {"width": width, "height": height})

    def _read(self) -> object:
        while b":" not in self.buf:
            self.buf += self.sock.recv(65536)
        n, rest = self.buf.split(b":", 1)
        while len(rest) < int(n):
            rest += self.sock.recv(65536)
        body, self.buf = rest[:int(n)], rest[int(n):]
        return json.loads(body)

    def cmd(self, name: str, params: dict | None = None) -> object:
        self.msg += 1
        data = json.dumps([0, self.msg, name, params or {}]).encode()
        self.sock.sendall(str(len(data)).encode() + b":" + data)
        while True:
            r = self._read()
            if isinstance(r, list) and r[1] == self.msg:
                if r[2]:
                    raise RuntimeError(f"{name}: {r[2]}")
                return r[3]

    def go(self, url: str) -> None:
        self.cmd("WebDriver:Navigate", {"url": "about:blank"})  # a hash-only change would keep the page's state
        self.cmd("WebDriver:Navigate", {"url": url})
        time.sleep(0.8)  # fonts and the first render

    def js(self, script: str, *args: object) -> object:
        return (self.cmd("WebDriver:ExecuteScript", {"script": script, "args": list(args)}) or {}).get("value")

    def shot(self, path: str, full: bool = True) -> None:
        png = self.cmd("WebDriver:TakeScreenshot", {"full": full})["value"]
        Path(path).write_bytes(base64.b64decode(png))

    def close(self) -> None:
        try:
            self.cmd("Marionette:Quit", {"flags": ["eForceQuit"]})
        except Exception:  # shutting down: any failure here only means it is already gone
            pass
        self.proc.terminate()
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        shutil.rmtree(self.profile, ignore_errors=True)

    def __enter__(self) -> "Browser":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
