import re
import json
import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import server  # noqa: E402
import sources as src  # noqa: E402




def test_failing_source_keeps_last_value_and_marks_error() -> None:
    server.facts.clear()
    server.put("x", lambda: {"v": 1})
    server.put("x", lambda: src.parse_free(""))
    f = server.facts["x"]
    assert f["value"] == {"v": 1} and "error" in f and "value_at" in f
    server.put("y", lambda: 1 / 0)  # any exception, not only SourceError
    assert "error" in server.facts["y"] and "value" not in server.facts["y"]


def test_secret_shaped_error_is_hidden() -> None:
    server.facts.clear()
    fake = "gh" + "p_" + "a" * 30

    def boom() -> object:
        raise RuntimeError(f"auth failed {fake}")

    server.put("z", boom)
    assert fake not in json.dumps(server.facts)


def test_export_page_is_self_contained_and_refuses_personal() -> None:
    import export_artifact as ex
    html = ex.page()
    assert "/fonts/" not in html and "../../../control" not in html and "data:font/woff2;base64," in html
    assert "fetch('owner.json'" in html and "fetch('/api/owner'" not in html
    assert 'format("woff2") format("woff2")' not in html                 # a doubled format drops the whole src
    assert all(x.count("url(") == 1 == x.count("format(") for x in re.findall(r"src:[^}]*", html))
    assert 'id="data">null</script>' in html and "<meta" not in html   # data only in owner.json: the page stays the same
    assert ex.problems("path /home/" + "someone/x") and ex.problems("mail a.b@example.org") and ex.problems("plain words") == []



def test_route_fingerprint_change_empty_and_timeouts() -> None:
    from datetime import datetime, timedelta, timezone
    a = "default via 192.168.100.1 dev wlp3s0 proto dhcp src 192.168.100.11 metric 600\n"
    b = "default via 10.0.0.1 dev wlp3s0 proto dhcp metric 600\n"
    fa, fb = src.parse_route(a), src.parse_route(b)
    assert fa and fb and fa != fb and "192.168" not in fa            # only a hash leaves the parser
    assert src.parse_route("") is None and src.parse_route("garbage\n") is None
    tz = timezone.utc
    t0 = datetime(2026, 11, 25, 17, 39, tzinfo=tz)
    ok_ = [src.Probe("api.github.com", 200, 0.25, None), src.Probe("api.anthropic.com", 404, 0.25, None)]
    s = src.net_step(None, fa, ok_, t0)
    assert s.changes == () and src.outages(s) == []                  # first sample is the reference, not a change
    s = src.net_step(s, fb, ok_, t0 + timedelta(minutes=1))
    assert s.changes == ("2026-11-25T17:40+00:00",)
    s = src.net_step(s, None, ok_, t0 + timedelta(minutes=2))        # route gone: also a change
    assert len(s.changes) == 2
    timeout = [src.Probe("api.github.com", None, 6.0, "TimeoutError"), ok_[1]]
    for i in range(2):
        s = src.net_step(s, fb, timeout, t0 + timedelta(minutes=3 + i))
    assert src.outages(s) == []                                      # two failures: not yet an outage
    s = src.net_step(s, fb, timeout, t0 + timedelta(minutes=5))
    assert src.outages(s) == [("api.github.com", "2026-11-25T17:42+00:00")]  # since the first failure
    s = src.net_step(s, fb, ok_, t0 + timedelta(minutes=6))
    assert src.outages(s) == [] and dict(s.first_fail) == {}


def test_a_home_folder_quoted_in_the_owner_view_is_shortened_and_a_mail_still_refuses() -> None:
    import export_artifact as ex
    owner = {"events": [{"x": "save to /home/" + "someone/pages and /Users/" + "x/y"}], "n": 3,
             "m": ["a.b@example.org"]}
    clean = ex.sanitize(owner)
    assert clean["events"] == [{"x": "save to ~/pages and ~/y"}] and clean["n"] == 3
    assert ex.problems(json.dumps(clean)) == ["a.b@example.…"]
