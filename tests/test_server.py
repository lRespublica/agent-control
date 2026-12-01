import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

import server
from state_model import ParseError


def test_code_changed_after_start() -> None:
    assert server.code_changed(100.0, [90.0, 101.0])
    assert not server.code_changed(100.0, [90.0, 100.0])


def test_error_with_russian_text_reaches_the_client(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> object:
        raise ParseError("state: неизвестные поля ['reconciled']")
    monkeypatch.setattr(server, "owner_json", broken)
    monkeypatch.setattr(server, "code_changed", lambda *_: False)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(f"http://127.0.0.1:{srv.server_port}/api/owner", timeout=5)
        assert e.value.code == 503
        assert "неизвестные поля" in e.value.read().decode()
    finally:
        srv.shutdown()
