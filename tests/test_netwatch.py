"""Тесты наблюдателя сети `tools/netwatch.py`: обрыв маршрута/провайдера, возврат на тот же шлюз, гонка 2× IDLE."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE / "tools"))

import netwatch as nw  # noqa: E402


class _FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, sec: float) -> None:
        self.now += sec


def test_default_api_host_and_agy_endpoint_from_env() -> None:
    assert nw.default_api_host({}) == nw.DEFAULT_CLAUDE_API_HOST
    assert nw.default_api_host({"ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:42000"}) == nw.DEFAULT_AGY_API_HOST

    assert nw.agy_endpoint_from_env({}) is None
    ep = nw.agy_endpoint_from_env(
        {
            "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:42000",
            "ANTIGRAVITY_CSRF_TOKEN": "tok-1",
            "ANTIGRAVITY_CONVERSATION_ID": "conv-abc",
        }
    )
    assert ep == nw.AgyEndpoint(ls_address="127.0.0.1:42000", csrf_token="tok-1", conversation_id="conv-abc")


def test_is_interesting_ip_line_catches_same_gateway_bounce_and_ignores_docker_noise() -> None:
    assert nw.is_interesting_ip_line("Deleted default via 192.168.100.1 dev wlan0 proto dhcp")
    assert nw.is_interesting_ip_line("default via 192.168.100.1 dev wlan0 proto dhcp")
    assert nw.is_interesting_ip_line("3: wlan0: <NO-CARRIER,BROADCAST,MULTICAST,UP> state DOWN")
    assert nw.is_interesting_ip_line("3: wlan0: <BROADCAST,MULTICAST,UP,LOWER_UP> state UP")
    assert not nw.is_interesting_ip_line("1: lo: <LOOPBACK,UP> state UP")
    assert not nw.is_interesting_ip_line("7: docker0: <NO-CARRIER> state DOWN")
    assert not nw.is_interesting_ip_line("12: veth1234@if11: <BROADCAST> state DOWN")
    assert not nw.is_interesting_ip_line("192.168.100.0/24 dev wlan0 proto kernel")


def test_parse_run_state_strictly_maps_known_values_and_rejects_garbage() -> None:
    assert nw.parse_run_state(json.dumps({"state": {"runState": "RUN_STATE_IDLE"}}).encode()) == "RUN_STATE_IDLE"
    assert nw.parse_run_state(json.dumps({"state": {"runState": "RUN_STATE_RUNNING"}}).encode()) == "RUN_STATE_RUNNING"
    assert (
        nw.parse_run_state(json.dumps({"state": {"runState": "RUN_STATE_CANCELLING"}}).encode())
        == "RUN_STATE_CANCELLING"
    )
    assert nw.parse_run_state(json.dumps({"state": {"runState": "OTHER"}}).encode()) == "UNKNOWN"
    assert nw.parse_run_state(b"{bad json") == "UNKNOWN"


def test_wait_for_idle_settle_prevents_dying_stream_race_and_requires_two_consecutive_idles() -> None:
    # Симуляция гонки 16:33:46: сеть вернулась, но стрим ещё висит в RUNNING, затем проскакивает 1 IDLE,
    # снова RUNNING, и только потом окончательно 2× IDLE.
    states: list[nw.RunState] = [
        "RUN_STATE_RUNNING",
        "RUN_STATE_RUNNING",
        "RUN_STATE_IDLE",
        "RUN_STATE_RUNNING",
        "RUN_STATE_IDLE",
        "RUN_STATE_IDLE",
    ]
    it = iter(states)
    clock = _FakeClock()

    outcome = nw.wait_for_idle_settle(
        lambda: next(it),
        settle_s=120.0,
        poll_s=3.0,
        required_streak=2,
        sleep_fn=clock.sleep,
        now_fn=clock.monotonic,
    )
    assert outcome == nw.SettleOutcome(status="idle_confirmed", last_state="RUN_STATE_IDLE", waited_s=15.0, polls=6)


def test_wait_for_idle_settle_respects_timeout_ceiling_when_session_stays_running() -> None:
    clock = _FakeClock()
    outcome = nw.wait_for_idle_settle(
        lambda: "RUN_STATE_RUNNING",
        settle_s=12.0,
        poll_s=3.0,
        required_streak=2,
        sleep_fn=clock.sleep,
        now_fn=clock.monotonic,
    )
    assert outcome == nw.SettleOutcome(
        status="timeout_still_running", last_state="RUN_STATE_RUNNING", waited_s=12.0, polls=5
    )


def test_wait_for_network_event_detects_silent_upstream_outage_via_tcp_probe() -> None:
    # `ip monitor` молчит (роутер Wi-Fi остался тем же), но TCP-проба переходит online -> offline.
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(10)"],
        stdout=subprocess.PIPE,
        text=True,
    )
    probes = iter([True, True, False])
    try:
        trigger = nw.wait_for_network_event(
            proc,
            lambda: next(probes),
            probe_interval_s=0.05,
            debounce_s=0.0,
            sleep_fn=lambda _: None,
        )
    finally:
        proc.terminate()
        proc.wait(timeout=3)
    assert trigger == nw.TriggerEvent(trigger="probe_offline", line="tcp-probe-failed")


def test_wait_for_network_event_detects_same_gateway_route_bounce() -> None:
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys; print('Deleted default via 192.168.100.1 dev wlan0', flush=True); "
            "print('default via 192.168.100.1 dev wlan0', flush=True)",
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        trigger = nw.wait_for_network_event(
            proc,
            lambda: True,
            probe_interval_s=1.0,
            debounce_s=0.0,
            gateway_fn=lambda: "192.168.100.1 wlan0",
            sleep_fn=lambda _: None,
        )
    finally:
        proc.terminate()
        proc.wait(timeout=3)
    assert trigger == nw.TriggerEvent(
        trigger="route_or_link", line="Deleted default via 192.168.100.1 dev wlan0"
    )


def test_wait_for_network_event_ignores_periodic_ipv6_ra_and_dhcp_renewals() -> None:
    # Штатное продление и истечение IPv6 RA (`Deleted default via fe80::... proto ra`) при неизменном
    # IPv4-шлюзе и живой TCP-пробе НЕ должно вызывать ложного пробуждения.
    assert nw.classify_ip_line("Deleted default via fe80::1 dev wlp3s0 proto ra metric 600") == "change"
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys; "
            "print('Deleted default via fe80::1 dev wlp3s0 proto ra metric 600', flush=True); "
            "print('default via fe80::1 dev wlp3s0 proto ra metric 600 expires 1799sec', flush=True); "
            "print('default via 192.168.100.1 dev wlp3s0 proto dhcp', flush=True)",
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        trigger = nw.wait_for_network_event(
            proc,
            lambda: True,
            probe_interval_s=0.2,
            debounce_s=0.0,
            gateway_fn=lambda: "192.168.100.1 wlp3s0",
            sleep_fn=lambda _: None,
        )
    finally:
        proc.terminate()
        proc.wait(timeout=3)
    assert trigger is None


def test_wait_for_network_event_ignores_unrelated_inactive_interface_no_carrier() -> None:
    # Неподключённый порт Ethernet `enp2s0` при активном маршруте через `wlp3s0` не должен будить сторож;
    # а вот `NO-CARRIER` на самом активном `wlp3s0` — реальный обрыв (`down`).
    unrelated = "2: enp2s0: <NO-CARRIER,BROADCAST,MULTICAST,UP> mtu 1500 qdisc fq_codel state DOWN group default"
    active_down = "3: wlp3s0: <NO-CARRIER,BROADCAST,MULTICAST,UP> mtu 1500 qdisc noqueue state DOWN group default"
    assert nw.classify_ip_line(unrelated, active_dev="wlp3s0") == "ignore"
    assert nw.classify_ip_line(active_down, active_dev="wlp3s0") == "down"
    assert nw.classify_ip_line(unrelated, active_dev="") == "down"

    proc = subprocess.Popen(
        [sys.executable, "-c", f"print({unrelated!r}, flush=True)"],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        trigger = nw.wait_for_network_event(
            proc,
            lambda: True,
            probe_interval_s=0.2,
            debounce_s=0.0,
            gateway_fn=lambda: "192.168.100.1 wlp3s0",
            sleep_fn=lambda _: None,
        )
    finally:
        proc.terminate()
        proc.wait(timeout=3)
    assert trigger is None


def test_wait_for_network_event_fires_when_default_gateway_actually_changes() -> None:
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys; print('default via 10.0.0.1 dev wlp3s0 proto dhcp', flush=True)",
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    gws = iter(["192.168.100.1 wlp3s0", "10.0.0.1 wlp3s0"])
    try:
        trigger = nw.wait_for_network_event(
            proc,
            lambda: True,
            probe_interval_s=1.0,
            debounce_s=0.0,
            gateway_fn=lambda: next(gws),
            sleep_fn=lambda _: None,
        )
    finally:
        proc.terminate()
        proc.wait(timeout=3)
    assert trigger == nw.TriggerEvent(
        trigger="route_or_link", line="default via 10.0.0.1 dev wlp3s0 proto dhcp"
    )


def test_handle_network_event_waits_for_recovery_then_two_idles_and_formats_report() -> None:
    clock = _FakeClock()
    probes = iter([False, False, True])
    states: list[nw.RunState] = ["RUN_STATE_RUNNING", "RUN_STATE_IDLE", "RUN_STATE_IDLE"]
    state_it = iter(states)
    cfg = nw.WatchConfig(
        mode="once",
        api_host=nw.DEFAULT_AGY_API_HOST,
        api_port=443,
        product_repo=None,
        probe_interval_s=30.0,
        debounce_s=0.0,
        recovery_poll_s=5.0,
        settle_s=120.0,
        idle_poll_s=3.0,
        idle_streak=2,
        agy=None,
    )
    report = nw.handle_network_event(
        nw.TriggerEvent(trigger="probe_offline", line="tcp-probe-failed"),
        cfg,
        probe_fn=lambda: next(probes),
        read_state=lambda: next(state_it),
        gateway_fn=lambda: "192.168.100.1 wlan0",
        network_fn=lambda: "OfficeWiFi",
        git_fn=lambda _: "ok",
        sleep_fn=clock.sleep,
        now_fn=clock.monotonic,
    )
    assert report.api_ok is True
    assert report.settle.status == "idle_confirmed"
    line = nw.format_recovery_line(report)
    assert "NETWORK RECOVERED (probe_offline): now 'OfficeWiFi' via 192.168.100.1 wlan0;" in line
    assert (
        "git-remote=ok model-api(generativelanguage.googleapis.com)=ok session=IDLE(confirmed in 6.0s) line='tcp-probe-failed'"
        in line
    )


def test_wait_for_network_event_keepalive_eof_triggers_immediately_when_probe_fails() -> None:
    import socket

    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(10)"],
        stdout=subprocess.PIPE,
        text=True,
    )
    a, b = socket.socketpair()
    a.setblocking(False)
    b.close()  # Immediate EOF on `a`
    probes = iter([True, False])
    try:
        trigger = nw.wait_for_network_event(
            proc,
            lambda: next(probes),
            probe_interval_s=30.0,
            debounce_s=0.0,
            watch_socket_fn=lambda: a,
            sleep_fn=lambda _: None,
        )
    finally:
        proc.terminate()
        proc.wait(timeout=3)
    assert trigger == nw.TriggerEvent(trigger="tcp_reset", line="tcp-keepalive-eof-probe-failed")


def test_wait_for_network_event_keepalive_graceful_idle_eof_reconnects_without_false_positive() -> None:
    import socket

    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(0.15)"],
        stdout=subprocess.PIPE,
        text=True,
    )
    a1, b1 = socket.socketpair()
    a1.setblocking(False)
    b1.close()  # Graceful server idle close
    a2, b2 = socket.socketpair()
    a2.setblocking(False)
    socks = iter([a1, a2])
    try:
        trigger = nw.wait_for_network_event(
            proc,
            lambda: True,
            probe_interval_s=5.0,
            debounce_s=0.0,
            watch_socket_fn=lambda: next(socks, None),
            sleep_fn=lambda _: None,
        )
    finally:
        b2.close()
        proc.terminate()
        proc.wait(timeout=3)
    assert trigger is None


def test_parse_child_conversations_and_handle_network_event_waits_for_active_children() -> None:
    payload = json.dumps({
        "conversations": [
            {"conversationId": "child-1111-aaaa", "state": {"runState": "RUN_STATE_RUNNING"}},
            {"conversationId": "child-2222-bbbb", "state": {"runState": "RUN_STATE_IDLE"}},
        ]
    }).encode("utf-8")
    parsed = nw.parse_child_conversations(payload)
    assert parsed == [
        nw.ChildConversation(conversation_id="child-1111-aaaa", run_state="RUN_STATE_RUNNING"),
        nw.ChildConversation(conversation_id="child-2222-bbbb", run_state="RUN_STATE_IDLE"),
    ]
    assert nw.parse_child_conversations(b"{bad json") == []

    clock = _FakeClock()
    # Initial snapshot sees child-1111-aaaa RUNNING; poll 1 still RUNNING; polls 2 & 3 IDLE
    child_snapshots: list[list[nw.ChildConversation]] = [
        [nw.ChildConversation("child-1111-aaaa", "RUN_STATE_RUNNING"), nw.ChildConversation("child-2222-bbbb", "RUN_STATE_IDLE")],
        [nw.ChildConversation("child-1111-aaaa", "RUN_STATE_RUNNING")],
        [nw.ChildConversation("child-1111-aaaa", "RUN_STATE_IDLE")],
        [nw.ChildConversation("child-1111-aaaa", "RUN_STATE_IDLE")],
    ]
    child_it = iter(child_snapshots)
    cfg = nw.WatchConfig(
        mode="once",
        api_host=nw.DEFAULT_AGY_API_HOST,
        api_port=443,
        product_repo=None,
        probe_interval_s=30.0,
        debounce_s=0.0,
        recovery_poll_s=5.0,
        settle_s=120.0,
        idle_poll_s=3.0,
        idle_streak=2,
        agy=None,
    )
    report = nw.handle_network_event(
        nw.TriggerEvent(trigger="tcp_reset", line="tcp-keepalive-eof-probe-failed"),
        cfg,
        probe_fn=lambda: True,
        read_state=lambda: "RUN_STATE_IDLE",
        list_children=lambda: next(child_it, []),
        gateway_fn=lambda: "192.168.100.1 wlp3s0",
        network_fn=lambda: "HomeWiFi",
        git_fn=lambda _: "ok",
        sleep_fn=clock.sleep,
        now_fn=clock.monotonic,
    )
    assert report.settle == nw.SettleOutcome(status="idle_confirmed", last_state="RUN_STATE_IDLE", waited_s=6.0, polls=3)
    assert report.children_settled == ("child-11",)
    assert report.children_still_running == ()
    line = nw.format_recovery_line(report)
    assert "children_settled=1(child-11)" in line
    assert "children_still_running=" not in line


def test_handle_network_event_caps_child_grace_wait_when_local_child_stays_running() -> None:
    clock = _FakeClock()
    # child-1111-aaaa settles to IDLE; child-2222-bbbb stays RUNNING on a local command (e.g. pytest/local vm).
    child_snapshots: list[list[nw.ChildConversation]] = [
        [
            nw.ChildConversation("child-1111-aaaa", "RUN_STATE_RUNNING"),
            nw.ChildConversation("child-2222-bbbb", "RUN_STATE_RUNNING"),
        ],
        [
            nw.ChildConversation("child-1111-aaaa", "RUN_STATE_IDLE"),
            nw.ChildConversation("child-2222-bbbb", "RUN_STATE_RUNNING"),
        ],
        [
            nw.ChildConversation("child-1111-aaaa", "RUN_STATE_IDLE"),
            nw.ChildConversation("child-2222-bbbb", "RUN_STATE_RUNNING"),
        ],
    ]
    child_it = iter(child_snapshots)
    cfg = nw.WatchConfig(
        mode="once",
        api_host=nw.DEFAULT_AGY_API_HOST,
        api_port=443,
        product_repo=None,
        probe_interval_s=30.0,
        debounce_s=0.0,
        recovery_poll_s=5.0,
        settle_s=45.0,
        idle_poll_s=3.0,
        idle_streak=2,
        agy=None,
    )
    report = nw.handle_network_event(
        nw.TriggerEvent(trigger="route_or_link", line="3: wlp3s0: <NO-CARRIER,BROADCAST,MULTICAST,UP> state DOWN"),
        cfg,
        probe_fn=lambda: True,
        read_state=lambda: "RUN_STATE_IDLE",
        list_children=lambda: next(
            child_it,
            [
                nw.ChildConversation("child-1111-aaaa", "RUN_STATE_IDLE"),
                nw.ChildConversation("child-2222-bbbb", "RUN_STATE_RUNNING"),
            ],
        ),
        gateway_fn=lambda: "192.168.100.1 wlp3s0",
        network_fn=lambda: "HomeWiFi",
        git_fn=lambda _: "ok",
        sleep_fn=clock.sleep,
        now_fn=clock.monotonic,
    )
    assert report.settle.status == "idle_confirmed"
    assert report.settle.waited_s <= 6.0
    assert report.children_settled == ("child-11",)
    assert report.children_still_running == ("child-22",)
    line = nw.format_recovery_line(report)
    assert "session=IDLE(confirmed in 6.0s)" in line
    assert "children_settled=1(child-11)" in line
    assert "children_still_running=1(child-22)" in line


def test_parse_conversation_snapshot_and_child_update_time() -> None:
    snap = nw.parse_conversation_snapshot(
        json.dumps({"state": {"runState": "RUN_STATE_RUNNING", "updateTime": "2026-12-29T23:39:00Z"}}).encode()
    )
    assert snap == nw.ConversationSnapshot(run_state="RUN_STATE_RUNNING", update_time="2026-12-29T23:39:00Z")

    children = nw.parse_child_conversations(
        json.dumps({
            "conversations": [
                {
                    "conversationId": "child-aaaa-1111",
                    "state": {"runState": "RUN_STATE_RUNNING", "updateTime": "2026-12-29T23:39:01Z"},
                }
            ]
        }).encode()
    )
    assert children == [
        nw.ChildConversation(
            conversation_id="child-aaaa-1111",
            run_state="RUN_STATE_RUNNING",
            update_time="2026-12-29T23:39:01Z",
        )
    ]


def test_wait_for_idle_settle_cancels_stalled_parent_and_settles_to_idle() -> None:
    clock = _FakeClock()
    cancelled: list[float] = []
    # Зависший updateTime на 18s (6 интервалов по 3s), после вызова cancel_fn переходит в CANCELLING -> 2× IDLE.
    def _read_snapshot() -> nw.ConversationSnapshot:
        if not cancelled:
            return nw.ConversationSnapshot(run_state="RUN_STATE_RUNNING", update_time="2026-12-29T23:39:00Z")
        elapsed_since_cancel = clock.monotonic() - cancelled[0]
        if elapsed_since_cancel < 3.0:
            return nw.ConversationSnapshot(run_state="RUN_STATE_CANCELLING", update_time="2026-12-29T23:39:18Z")
        return nw.ConversationSnapshot(run_state="RUN_STATE_IDLE", update_time="2026-12-29T23:39:19Z")

    def _cancel() -> bool:
        cancelled.append(clock.monotonic())
        return True

    outcome = nw.wait_for_idle_settle(
        read_snapshot=_read_snapshot,
        settle_s=45.0,
        poll_s=3.0,
        required_streak=2,
        stall_cancel_s=18.0,
        cancel_fn=_cancel,
        sleep_fn=clock.sleep,
        now_fn=clock.monotonic,
    )
    assert cancelled == [18.0]
    assert outcome.status == "idle_confirmed"
    assert outcome.cancelled_parent is True
    assert outcome.cancel_failed is False
    assert outcome.waited_s == 24.0


def test_wait_for_idle_settle_does_not_cancel_actively_progressing_parent() -> None:
    clock = _FakeClock()
    cancelled: list[float] = []

    def _read_snapshot() -> nw.ConversationSnapshot:
        t = clock.monotonic()
        if t < 24.0:
            # updateTime меняется каждые 6s -> живой прогресс, НЕ зависший стрим.
            bucket = int(t // 6.0)
            return nw.ConversationSnapshot(run_state="RUN_STATE_RUNNING", update_time=f"2026-12-29T23:39:{bucket:02d}Z")
        return nw.ConversationSnapshot(run_state="RUN_STATE_IDLE", update_time="2026-12-29T23:39:24Z")

    outcome = nw.wait_for_idle_settle(
        read_snapshot=_read_snapshot,
        settle_s=45.0,
        poll_s=3.0,
        required_streak=2,
        stall_cancel_s=18.0,
        cancel_fn=lambda: (cancelled.append(clock.monotonic()) or True),
        sleep_fn=clock.sleep,
        now_fn=clock.monotonic,
    )
    assert cancelled == []
    assert outcome.status == "idle_confirmed"
    assert outcome.cancelled_parent is False


def test_wait_for_idle_settle_records_cancel_failure_without_retrying() -> None:
    clock = _FakeClock()
    attempts = 0

    def _cancel_fail() -> bool:
        nonlocal attempts
        attempts += 1
        return False

    outcome = nw.wait_for_idle_settle(
        read_snapshot=lambda: nw.ConversationSnapshot(run_state="RUN_STATE_RUNNING", update_time="2026-12-29T23:39:00Z"),
        settle_s=30.0,
        poll_s=3.0,
        required_streak=2,
        stall_cancel_s=18.0,
        cancel_fn=_cancel_fail,
        sleep_fn=clock.sleep,
        now_fn=clock.monotonic,
    )
    assert attempts == 1
    assert outcome.status == "timeout_still_running"
    assert outcome.cancelled_parent is False
    assert outcome.cancel_failed is True


def test_handle_network_event_cancels_stalled_parent_and_stalled_child_but_spares_progressing_child() -> None:
    clock = _FakeClock()
    cancelled_ids: list[str] = []

    def _cancel(cid: str) -> bool:
        cancelled_ids.append(cid)
        return True

    def _read_snapshot() -> nw.ConversationSnapshot:
        if "parent-0000" not in cancelled_ids:
            return nw.ConversationSnapshot(run_state="RUN_STATE_RUNNING", update_time="2026-12-29T23:39:00Z")
        return nw.ConversationSnapshot(run_state="RUN_STATE_IDLE", update_time="2026-12-29T23:39:20Z")

    def _list_children() -> list[nw.ChildConversation]:
        t = int(clock.monotonic())
        return [
            nw.ChildConversation("child-dead-1111", "RUN_STATE_RUNNING", update_time="2026-12-29T23:39:00Z"),
            nw.ChildConversation("child-live-2222", "RUN_STATE_RUNNING", update_time=f"2026-12-29T23:39:{t:02d}Z"),
        ]

    cfg = nw.WatchConfig(
        mode="once",
        api_host=nw.DEFAULT_AGY_API_HOST,
        api_port=443,
        product_repo=None,
        probe_interval_s=30.0,
        debounce_s=0.0,
        recovery_poll_s=5.0,
        settle_s=45.0,
        idle_poll_s=3.0,
        idle_streak=2,
        agy=nw.AgyEndpoint(ls_address="127.0.0.1:1", csrf_token="tok", conversation_id="parent-0000"),
        stall_cancel_s=18.0,
        cancel_stalled=True,
    )
    report = nw.handle_network_event(
        nw.TriggerEvent(trigger="route_or_link", line="default via 10.19.48.138 dev wlp3s0"),
        cfg,
        probe_fn=lambda: True,
        read_snapshot=_read_snapshot,
        list_children=_list_children,
        cancel_fn=_cancel,
        gateway_fn=lambda: "10.19.48.138 wlp3s0",
        network_fn=lambda: "Pixel_6971",
        git_fn=lambda _: "ok",
        sleep_fn=clock.sleep,
        now_fn=clock.monotonic,
    )
    assert cancelled_ids == ["parent-0000", "child-dead-1111"]
    assert report.settle.status == "idle_confirmed"
    assert report.settle.cancelled_parent is True
    assert report.cancelled_stalled == ("parent", "child-de")
    assert report.children_still_running == ("child-li",)
    line = nw.format_recovery_line(report)
    assert "cancelled_stalled=2(parent,child-de)" in line
    assert "children_still_running=1(child-li)" in line


def test_handle_network_event_respects_no_cancel_stalled_flag_and_formats_wake_status() -> None:
    clock = _FakeClock()
    cancelled_ids: list[str] = []
    cfg = nw.WatchConfig(
        mode="once",
        api_host=nw.DEFAULT_AGY_API_HOST,
        api_port=443,
        product_repo=None,
        probe_interval_s=30.0,
        debounce_s=0.0,
        recovery_poll_s=5.0,
        settle_s=24.0,
        idle_poll_s=3.0,
        idle_streak=2,
        agy=nw.AgyEndpoint(ls_address="127.0.0.1:1", csrf_token="tok", conversation_id="parent-0000"),
        stall_cancel_s=12.0,
        cancel_stalled=False,
    )
    report = nw.handle_network_event(
        nw.TriggerEvent(trigger="route_or_link", line="default via 10.19.48.138 dev wlp3s0"),
        cfg,
        probe_fn=lambda: True,
        read_snapshot=lambda: nw.ConversationSnapshot(run_state="RUN_STATE_RUNNING", update_time="2026-12-29T23:39:00Z"),
        cancel_fn=lambda cid: (cancelled_ids.append(cid) or True),
        gateway_fn=lambda: "10.19.48.138 wlp3s0",
        network_fn=lambda: "Pixel_6971",
        git_fn=lambda _: "ok",
        sleep_fn=clock.sleep,
        now_fn=clock.monotonic,
    )
    assert cancelled_ids == []
    assert report.settle.status == "timeout_still_running"
    assert "cancelled_stalled=" not in nw.format_recovery_line(report)

    woke_report = nw.RecoveryReport(
        trigger="route_or_link",
        gateway="10.19.48.138 wlp3s0",
        network_name="Pixel_6971",
        api_host=nw.DEFAULT_AGY_API_HOST,
        api_ok=True,
        git_status="ok",
        settle=nw.SettleOutcome(status="idle_confirmed", last_state="RUN_STATE_IDLE", waited_s=21.0, polls=8, cancelled_parent=True),
        cancelled_stalled=("parent",),
        cancel_failed=("child-99",),
        wake_status="scheduled",
    )
    woke_line = nw.format_recovery_line(woke_report)
    assert "cancelled_stalled=1(parent)" in woke_line
    assert "cancel_failed=1(child-99)" in woke_line
    assert "wake=scheduled" in woke_line

