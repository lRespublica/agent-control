#!/usr/bin/env python3
"""Наблюдатель сети и авто-возобновление сессии после обрыва или переключения маршрута.

Следит одновременно за событиями ядра (`ip monitor route link`) и за реальной TCP-связностью до API модели
раз в 30 секунд (ловит обрыв провайдера/роутера без потери Wi-Fi линка и возврат на тот же шлюз).
После восстановления связи при запуске внутри Antigravity опрашивает локальный `ConversationService/GetConversation`
и ждёт двух подряд чтений `RUN_STATE_IDLE` (с интервалом 3 с, потолок `--settle-s 120`), чтобы не сработать,
пока умирающий TCP-стрим ещё висит в `RUN_STATE_RUNNING`.
"""

from __future__ import annotations

import argparse
import json
import os
import selectors
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Final, Literal, TypeAlias

DEFAULT_AGY_API_HOST: Final = "generativelanguage.googleapis.com"
DEFAULT_CLAUDE_API_HOST: Final = "api.anthropic.com"
DEFAULT_API_PORT: Final = 443
DEFAULT_PROBE_INTERVAL_S: Final = 30.0
DEFAULT_SETTLE_S: Final = 45.0
DEFAULT_CHILD_SETTLE_S: Final = 6.0
DEFAULT_STALL_CANCEL_S: Final = 18.0
DEFAULT_POST_CANCEL_SETTLE_S: Final = 12.0
DEFAULT_WAKE_DELAY_S: Final = 2.0
DEFAULT_IDLE_POLL_S: Final = 3.0
DEFAULT_IDLE_STREAK: Final = 2
DEFAULT_DEBOUNCE_S: Final = 5.0
DEFAULT_RECOVERY_POLL_S: Final = 5.0

RunState: TypeAlias = Literal[
    "RUN_STATE_IDLE",
    "RUN_STATE_RUNNING",
    "RUN_STATE_CANCELLING",
    "UNKNOWN",
]
NetTrigger: TypeAlias = Literal[
    "route_or_link",
    "probe_offline",
    "tcp_reset",
]
SettleStatus: TypeAlias = Literal[
    "idle_confirmed",
    "timeout_still_running",
    "api_unavailable",
]
WatchMode: TypeAlias = Literal["once", "stream"]


@dataclass(frozen=True)
class AgyEndpoint:
    ls_address: str
    csrf_token: str
    conversation_id: str


@dataclass(frozen=True)
class WatchConfig:
    mode: WatchMode
    api_host: str
    api_port: int
    product_repo: Path | None
    probe_interval_s: float
    debounce_s: float
    recovery_poll_s: float
    settle_s: float
    idle_poll_s: float
    idle_streak: int
    agy: AgyEndpoint | None
    child_settle_s: float = DEFAULT_CHILD_SETTLE_S
    keepalive_watch: bool = True
    stall_cancel_s: float = DEFAULT_STALL_CANCEL_S
    cancel_stalled: bool = True
    wake_after_cancel: bool = True
    wake_delay_s: float = DEFAULT_WAKE_DELAY_S


@dataclass(frozen=True)
class ConversationSnapshot:
    run_state: RunState
    update_time: str = ""


@dataclass(frozen=True)
class ChildConversation:
    conversation_id: str
    run_state: RunState
    update_time: str = ""


@dataclass(frozen=True)
class SettleOutcome:
    status: SettleStatus
    last_state: RunState
    waited_s: float
    polls: int
    cancelled_parent: bool = False
    cancel_failed: bool = False


@dataclass(frozen=True)
class TriggerEvent:
    trigger: NetTrigger
    line: str = ""


@dataclass(frozen=True)
class RecoveryReport:
    trigger: NetTrigger
    gateway: str
    network_name: str
    api_host: str
    api_ok: bool
    git_status: Literal["ok", "fail", "unchecked"]
    settle: SettleOutcome
    trigger_line: str = ""
    children_settled: tuple[str, ...] = ()
    children_still_running: tuple[str, ...] = ()
    cancelled_stalled: tuple[str, ...] = ()
    cancel_failed: tuple[str, ...] = ()
    wake_status: Literal["none", "scheduled", "sent", "failed"] = "none"


def default_api_host(env: Mapping[str, str]) -> str:
    """Выбирает хост API модели по окружению: Gemini для локального сервера Antigravity, иначе Anthropic."""
    if env.get("ANTIGRAVITY_LS_ADDRESS"):
        return DEFAULT_AGY_API_HOST
    return DEFAULT_CLAUDE_API_HOST


def agy_endpoint_from_env(
    env: Mapping[str, str],
    conversation_id_override: str | None = None,
) -> AgyEndpoint | None:
    """Извлекает параметры локального `ConversationService` из окружения (или возвращает `None`)."""
    ls_address = env.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    csrf_token = env.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    conv_id = (
        conversation_id_override
        or env.get("ANTIGRAVITY_CONVERSATION_ID", "").strip()
        or env.get("ANTIGRAVITY_ROOT_CONVERSATION_ID", "").strip()
    )
    if ls_address and csrf_token and conv_id:
        return AgyEndpoint(ls_address=ls_address, csrf_token=csrf_token, conversation_id=conv_id)
    return None


def active_device_from_gateway(gateway: str) -> str:
    """Извлекает имя сетевого интерфейса из строки `\"<ip> <dev>\"` (`current_gateway`)."""
    parts = gateway.split()
    return parts[1] if len(parts) >= 2 else ""


def _link_event_device(text: str) -> str | None:
    """Если строка принадлежит `ip monitor link` (`\"<idx>: <dev>: ...\"`), возвращает `<dev>`, иначе `None`."""
    cleaned = text[len("Deleted "):].lstrip() if text.startswith("Deleted ") else text
    parts = cleaned.split(":", 2)
    if len(parts) < 3 or not parts[0].strip().isdigit():
        return None
    dev = parts[1].strip()
    return dev.split("@", 1)[0] if dev else None


def classify_ip_line(line: str, *, active_dev: str = "") -> Literal["down", "change", "ignore"]:
    """Классифицирует строку `ip monitor route link`: явный обрыв (`down`), смена/продление (`change`), или шум."""
    text = line.strip()
    if not text:
        return "ignore"
    if ": lo:" in text or "docker" in text or "virbr" in text or "veth" in text or "br-" in text:
        return "ignore"
    link_dev = _link_event_device(text)
    if link_dev is not None:
        if active_dev and link_dev != active_dev:
            return "ignore"
        if "NO-CARRIER" in text or "state DOWN" in text:
            return "down"
        if "state UP" in text:
            return "change"
        return "ignore"
    if " proto ra" in text or " via fe80:" in text:
        return "change" if "default" in text else "ignore"
    if text.startswith("Deleted ") and "default" in text:
        return "down"
    if "default" in text:
        return "change"
    return "ignore"


def is_interesting_ip_line(line: str, *, active_dev: str = "") -> bool:
    """Отбирает значимые строки `ip monitor route link`: дефолтный маршрут или смена состояния несущей линка."""
    return classify_ip_line(line, active_dev=active_dev) != "ignore"


def _parse_run_state_value(raw: object) -> RunState:
    if raw == "RUN_STATE_IDLE":
        return "RUN_STATE_IDLE"
    if raw == "RUN_STATE_RUNNING":
        return "RUN_STATE_RUNNING"
    if raw == "RUN_STATE_CANCELLING":
        return "RUN_STATE_CANCELLING"
    return "UNKNOWN"


def parse_conversation_snapshot(payload: bytes) -> ConversationSnapshot:
    """Строго разбирает `state.runState` и `state.updateTime` из JSON-ответа `GetConversation`."""
    try:
        parsed = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return ConversationSnapshot(run_state="UNKNOWN")
    if not isinstance(parsed, dict):
        return ConversationSnapshot(run_state="UNKNOWN")
    state_obj = parsed.get("state")
    if not isinstance(state_obj, dict):
        return ConversationSnapshot(run_state="UNKNOWN")
    raw_ut = state_obj.get("updateTime")
    update_time = raw_ut.strip() if isinstance(raw_ut, str) else ""
    return ConversationSnapshot(run_state=_parse_run_state_value(state_obj.get("runState")), update_time=update_time)


def parse_run_state(payload: bytes) -> RunState:
    """Строго разбирает `state.runState` из JSON-ответа `GetConversation`."""
    return parse_conversation_snapshot(payload).run_state


def parse_child_conversations(payload: bytes) -> list[ChildConversation]:
    """Строго разбирает список дочерних бесед из JSON-ответа `ListConversations`."""
    try:
        parsed = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return []
    if not isinstance(parsed, dict):
        return []
    raw_items = parsed.get("conversations")
    if not isinstance(raw_items, list):
        raw_items = parsed.get("summaries")
    if not isinstance(raw_items, list):
        return []
    out: list[ChildConversation] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        cid = item.get("conversationId") or item.get("id")
        if not isinstance(cid, str) or not cid.strip():
            continue
        state_obj = item.get("state")
        raw_state = state_obj.get("runState") if isinstance(state_obj, dict) else item.get("runState")
        raw_ut = state_obj.get("updateTime") if isinstance(state_obj, dict) else item.get("updateTime")
        update_time = raw_ut.strip() if isinstance(raw_ut, str) else ""
        out.append(
            ChildConversation(
                conversation_id=cid.strip(),
                run_state=_parse_run_state_value(raw_state),
                update_time=update_time,
            )
        )
    return out


def _post_connect_json(
    endpoint: AgyEndpoint,
    path: str,
    payload: Mapping[str, object],
    *,
    timeout_s: float = 4.0,
) -> bytes | None:
    """Выполняет POST-запрос Connect HTTP+JSON к локальному серверу Antigravity."""
    url = f"http://{endpoint.ls_address}{path}"
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": endpoint.csrf_token,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return resp.read()
    except (urllib.error.URLError, TimeoutError, OSError):
        return None


def list_child_conversations(
    endpoint: AgyEndpoint,
    parent_id: str,
    *,
    timeout_s: float = 4.0,
) -> list[ChildConversation]:
    """Читает дочерние беседы (`ListConversations`) через локальный Connect API; при ошибке возвращает `[]`."""
    raw = _post_connect_json(
        endpoint,
        "/product.v1.ConversationService/ListConversations",
        {"parentConversationId": parent_id, "pageSize": 50},
        timeout_s=timeout_s,
    )
    return parse_child_conversations(raw) if raw is not None else []


def query_conversation_snapshot(endpoint: AgyEndpoint, *, timeout_s: float = 4.0) -> ConversationSnapshot:
    """Читает `runState` и `updateTime` заданной беседы через локальный Connect HTTP+JSON API."""
    raw = _post_connect_json(
        endpoint,
        "/product.v1.ConversationService/GetConversation",
        {"conversationId": endpoint.conversation_id},
        timeout_s=timeout_s,
    )
    return parse_conversation_snapshot(raw) if raw is not None else ConversationSnapshot(run_state="UNKNOWN")


def query_run_state(endpoint: AgyEndpoint, *, timeout_s: float = 4.0) -> RunState:
    """Читает `runState` заданной беседы через локальный Connect HTTP+JSON API."""
    return query_conversation_snapshot(endpoint, timeout_s=timeout_s).run_state


def cancel_cascade_invocation(
    endpoint: AgyEndpoint,
    cascade_id: str,
    *,
    kill_background_tasks: bool = False,
    notify_parent: bool = False,
    timeout_s: float = 4.0,
) -> bool:
    """Отменяет зависший ход беседы через `CancelCascadeInvocation` без убийства фоновых задач."""
    raw = _post_connect_json(
        endpoint,
        "/exa.language_server_pb.LanguageServerService/CancelCascadeInvocation",
        {
            "cascadeId": cascade_id,
            "killBackgroundTasks": kill_background_tasks,
            "notifyParent": notify_parent,
        },
        timeout_s=timeout_s,
    )
    return raw is not None


def send_agent_message(
    endpoint: AgyEndpoint,
    recipient: str,
    content: str,
    *,
    sender_id: str = "netwatch",
    display_title: str = "netwatch recovery",
    timeout_s: float = 4.0,
) -> bool:
    """Отправляет системное сообщение агенту (`SendAgentMessage`), чтобы разбудить беседу после отмены."""
    raw = _post_connect_json(
        endpoint,
        "/exa.language_server_pb.LanguageServerService/SendAgentMessage",
        {
            "recipient": recipient,
            "senderId": sender_id,
            "content": content,
            "displayTitle": display_title,
        },
        timeout_s=timeout_s,
    )
    return raw is not None


def schedule_detached_wake(
    endpoint: AgyEndpoint,
    message: str,
    *,
    delay_s: float = DEFAULT_WAKE_DELAY_S,
) -> bool:
    """Запускает отсоединённый процесс, который через `delay_s` отправит `SendAgentMessage` (после выхода `--once`)."""
    if delay_s <= 0.0:
        return send_agent_message(endpoint, endpoint.conversation_id, message)
    env = dict(os.environ)
    env["ANTIGRAVITY_LS_ADDRESS"] = endpoint.ls_address
    env["ANTIGRAVITY_CSRF_TOKEN"] = endpoint.csrf_token
    env["ANTIGRAVITY_CONVERSATION_ID"] = endpoint.conversation_id
    cmd = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--send-wake",
        "--conversation-id",
        endpoint.conversation_id,
        "--wake-delay-s",
        str(delay_s),
        "--wake-message",
        message,
    ]
    try:
        subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            start_new_session=True,
            close_fds=True,
        )
        return True
    except OSError:
        return False


def wait_for_idle_settle(
    read_state: Callable[[], RunState] | None = None,
    *,
    settle_s: float,
    poll_s: float,
    required_streak: int,
    read_snapshot: Callable[[], ConversationSnapshot] | None = None,
    stall_cancel_s: float = 0.0,
    cancel_fn: Callable[[], bool] | None = None,
    post_cancel_settle_s: float = DEFAULT_POST_CANCEL_SETTLE_S,
    list_children: Callable[[], Sequence[ChildConversation]] | None = None,
    active_child_ids: Sequence[str] = (),
    child_settle_s: float = DEFAULT_CHILD_SETTLE_S,
    sleep_fn: Callable[[float], None] = time.sleep,
    now_fn: Callable[[], float] = time.monotonic,
) -> SettleOutcome:
    """Ждёт `required_streak` подряд чтений `RUN_STATE_IDLE` родителя, при зависшем `updateTime` отменяет ход."""
    if read_snapshot is None:
        if read_state is None:
            return SettleOutcome(status="api_unavailable", last_state="UNKNOWN", waited_s=0.0, polls=0)
        _rs = read_state
        read_snapshot = lambda: ConversationSnapshot(run_state=_rs(), update_time="")
    tracked_children = frozenset(active_child_ids)
    started = now_fn()
    deadline = started + max(0.0, settle_s)
    streak = 0
    polls = 0
    last_state: RunState = "UNKNOWN"
    parent_first_idle_at: float | None = None
    stalled_since: float | None = None
    last_update_time: str = ""
    cancelled_parent = False
    cancel_failed = False
    while True:
        snap = read_snapshot()
        last_state = snap.run_state
        polls += 1
        now = now_fn()
        if last_state == "RUN_STATE_IDLE":
            stalled_since = None
            last_update_time = ""
            if parent_first_idle_at is None:
                parent_first_idle_at = now
            streak += 1
            if streak >= max(1, required_streak):
                break
        else:
            streak = 0
            parent_first_idle_at = None
            if last_state == "RUN_STATE_RUNNING":
                if stalled_since is None:
                    stalled_since = now
                    last_update_time = snap.update_time
                elif snap.update_time and snap.update_time != last_update_time:
                    stalled_since = now
                    last_update_time = snap.update_time
                if (
                    not cancelled_parent
                    and not cancel_failed
                    and cancel_fn is not None
                    and stall_cancel_s > 0.0
                    and (now - stalled_since) >= stall_cancel_s
                ):
                    if cancel_fn():
                        cancelled_parent = True
                        deadline = max(deadline, now + max(0.0, post_cancel_settle_s))
                    else:
                        cancel_failed = True
            else:
                stalled_since = None
                last_update_time = ""
        remaining = deadline - now_fn()
        if remaining <= 0.0:
            status: SettleStatus = "api_unavailable" if last_state == "UNKNOWN" else "timeout_still_running"
            return SettleOutcome(
                status=status,
                last_state=last_state,
                waited_s=round(now_fn() - started, 1),
                polls=polls,
                cancelled_parent=cancelled_parent,
                cancel_failed=cancel_failed,
            )
        sleep_fn(min(poll_s, remaining))
    if tracked_children and list_children is not None:
        child_deadline = (parent_first_idle_at if parent_first_idle_at is not None else now_fn()) + max(
            0.0, child_settle_s
        )
        while True:
            states_by_id = {c.conversation_id: c.run_state for c in list_children()}
            children_busy = any(
                states_by_id.get(cid) in ("RUN_STATE_RUNNING", "RUN_STATE_CANCELLING")
                for cid in tracked_children
            )
            if not children_busy:
                break
            child_remaining = child_deadline - now_fn()
            if child_remaining <= 0.0:
                break
            sleep_fn(min(poll_s, child_remaining))
            polls += 1
    return SettleOutcome(
        status="idle_confirmed",
        last_state="RUN_STATE_IDLE",
        waited_s=round(now_fn() - started, 1),
        polls=polls,
        cancelled_parent=cancelled_parent,
        cancel_failed=cancel_failed,
    )


def open_keepalive_socket(
    host: str,
    port: int,
    *,
    timeout_s: float = 4.0,
    keepidle_s: int = 10,
    keepintvl_s: int = 5,
    keepcnt: int = 2,
    user_timeout_ms: int = 20000,
) -> socket.socket | None:
    """Открывает постоянный TCP-сокет с Linux keepalive к API модели для быстрого обнаружения обрыва."""
    try:
        sock = socket.create_connection((host, port), timeout=timeout_s)
    except OSError:
        return None
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        for opt_name, val in (
            ("TCP_KEEPIDLE", keepidle_s),
            ("TCP_KEEPINTVL", keepintvl_s),
            ("TCP_KEEPCNT", keepcnt),
            ("TCP_USER_TIMEOUT", user_timeout_ms),
        ):
            opt = getattr(socket, opt_name, None)
            if opt is not None:
                try:
                    sock.setsockopt(socket.IPPROTO_TCP, opt, val)
                except OSError:
                    pass
        sock.setblocking(False)
        return sock
    except OSError:
        sock.close()
        return None


def probe_tcp(host: str, port: int, *, timeout_s: float = 4.0) -> bool:
    """Лёгкая проверка TCP-доступности API модели (без расхода токенов и без HTTP-запросов)."""
    try:
        with socket.create_connection((host, port), timeout=timeout_s):
            return True
    except OSError:
        return False


def current_gateway() -> str:
    res = subprocess.run(
        ["ip", "route", "show", "default"],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        return ""
    for line in res.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[0] == "default" and parts[1] == "via":
            return f"{parts[2]} {parts[4]}"
    return ""


def current_network_name() -> str:
    res = subprocess.run(
        ["nmcli", "-t", "-f", "NAME", "connection", "show", "--active"],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        return ""
    lines = [line.strip() for line in res.stdout.splitlines() if line.strip()]
    return lines[0] if lines else ""


def check_git_remote(repo: Path | None) -> Literal["ok", "fail", "unchecked"]:
    if repo is None or not repo.is_dir():
        return "unchecked"
    try:
        res = subprocess.run(
            ["git", "-C", str(repo), "ls-remote", "--heads", "origin"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return "fail"
    return "ok" if res.returncode == 0 else "fail"


def format_recovery_line(report: RecoveryReport) -> str:
    """Форматирует единую читаемую строку уведомления о восстановлении сети."""
    gw = report.gateway or "unknown-gw"
    net = report.network_name or "unknown-net"
    api_str = "ok" if report.api_ok else "fail"
    if report.settle.status == "idle_confirmed":
        settle_str = f"session=IDLE(confirmed in {report.settle.waited_s:.1f}s)"
    elif report.settle.status == "timeout_still_running":
        settle_str = f"session={report.settle.last_state}(settle-timeout {report.settle.waited_s:.1f}s)"
    else:
        settle_str = "session=unchecked"
    children_part = (
        f" children_settled={len(report.children_settled)}({','.join(report.children_settled)})"
        if report.children_settled
        else ""
    )
    children_running_part = (
        f" children_still_running={len(report.children_still_running)}({','.join(report.children_still_running)})"
        if report.children_still_running
        else ""
    )
    cancelled_part = (
        f" cancelled_stalled={len(report.cancelled_stalled)}({','.join(report.cancelled_stalled)})"
        if report.cancelled_stalled
        else ""
    )
    cancel_failed_part = (
        f" cancel_failed={len(report.cancel_failed)}({','.join(report.cancel_failed)})"
        if report.cancel_failed
        else ""
    )
    wake_part = f" wake={report.wake_status}" if report.wake_status != "none" else ""
    line_part = f" line={report.trigger_line[:120]!r}" if report.trigger_line else ""
    return (
        f"NETWORK RECOVERED ({report.trigger}): now '{net}' via {gw}; "
        f"git-remote={report.git_status} model-api({report.api_host})={api_str} "
        f"{settle_str}{children_part}{children_running_part}{cancelled_part}{cancel_failed_part}{wake_part}{line_part}"
    )


def wait_until_online(
    probe_fn: Callable[[], bool],
    *,
    poll_s: float,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> bool:
    """Ждёт с плавным бэкоффом до восстановления реальной TCP-связности с API модели."""
    delay = max(1.0, poll_s)
    while True:
        if probe_fn():
            return True
        sleep_fn(delay)
        delay = min(15.0, delay * 1.5)


def wait_for_network_event(
    monitor_proc: subprocess.Popen[str],
    probe_fn: Callable[[], bool],
    *,
    probe_interval_s: float,
    debounce_s: float,
    gateway_fn: Callable[[], str] = current_gateway,
    watch_socket_fn: Callable[[], socket.socket | None] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> TriggerEvent | None:
    """Ждёт реального обрыва/переключения сети, сброса keepalive-сокета или падения TCP-пробы."""
    stdout = monitor_proc.stdout
    if stdout is None:
        return None
    sel = selectors.DefaultSelector()
    _ = sel.register(stdout, selectors.EVENT_READ, data="ip")
    watch_sock: socket.socket | None = None

    def _open_watch_sock() -> None:
        nonlocal watch_sock
        if watch_socket_fn is None or watch_sock is not None:
            return
        sock = watch_socket_fn()
        if sock is not None:
            try:
                _ = sel.register(sock, selectors.EVENT_READ, data="tcp")
                watch_sock = sock
            except (OSError, ValueError):
                sock.close()

    def _close_watch_sock() -> None:
        nonlocal watch_sock
        if watch_sock is not None:
            try:
                _ = sel.unregister(watch_sock)
            except (KeyError, ValueError):
                pass
            try:
                watch_sock.close()
            except OSError:
                pass
            watch_sock = None

    was_online = probe_fn()
    last_gw = gateway_fn()
    active_dev = active_device_from_gateway(last_gw)
    if was_online:
        _open_watch_sock()
    try:
        while True:
            events = sel.select(timeout=probe_interval_s)
            if events:
                ip_ready = False
                for key, _ in events:
                    if key.data == "tcp" and watch_sock is not None:
                        try:
                            chunk = watch_sock.recv(1)
                        except OSError as exc:
                            _close_watch_sock()
                            if not probe_fn():
                                return TriggerEvent(trigger="tcp_reset", line=f"tcp-keepalive-error:{exc}")
                            _open_watch_sock()
                            continue
                        if chunk == b"":
                            _close_watch_sock()
                            if not probe_fn():
                                return TriggerEvent(trigger="tcp_reset", line="tcp-keepalive-eof-probe-failed")
                            _open_watch_sock()
                            continue
                    elif key.data == "ip":
                        ip_ready = True
                if not ip_ready:
                    continue
                line = stdout.readline()
                if not line:
                    return None
                kind = classify_ip_line(line, active_dev=active_dev)
                if kind == "ignore":
                    continue
                # Сливаем пачку смежных событий маршрута/линка и даём DHCP/DNS стабилизироваться.
                first_line = line.strip()
                saw_down = kind == "down"
                sleep_fn(debounce_s)
                while any(k.data == "ip" for k, _ in sel.select(timeout=0.1)):
                    extra = stdout.readline()
                    if not extra:
                        break
                    if classify_ip_line(extra, active_dev=active_dev) == "down":
                        saw_down = True
                        if kind != "down":
                            first_line = extra.strip()
                if saw_down:
                    return TriggerEvent(trigger="route_or_link", line=first_line)
                now_gw = gateway_fn()
                if now_gw and now_gw == last_gw and probe_fn():
                    continue
                return TriggerEvent(trigger="route_or_link", line=first_line)
            # Таймаут тишины `ip monitor`: проверяем реальный TCP-доступ до API модели.
            is_online = probe_fn()
            if was_online and not is_online:
                return TriggerEvent(trigger="probe_offline", line="tcp-probe-failed")
            if is_online and watch_sock is None:
                _open_watch_sock()
            was_online = is_online
    finally:
        _close_watch_sock()
        sel.close()


def handle_network_event(
    event: TriggerEvent | NetTrigger,
    config: WatchConfig,
    *,
    probe_fn: Callable[[], bool],
    read_state: Callable[[], RunState] | None = None,
    read_snapshot: Callable[[], ConversationSnapshot] | None = None,
    list_children: Callable[[], Sequence[ChildConversation]] | None = None,
    cancel_fn: Callable[[str], bool] | None = None,
    gateway_fn: Callable[[], str] = current_gateway,
    network_fn: Callable[[], str] = current_network_name,
    git_fn: Callable[[Path | None], Literal["ok", "fail", "unchecked"]] = check_git_remote,
    sleep_fn: Callable[[float], None] = time.sleep,
    now_fn: Callable[[], float] = time.monotonic,
) -> RecoveryReport:
    """Обрабатывает зафиксированный сбой/переключение сети: ждёт возврата связи, затем 2× IDLE (+ отмена зависших)."""
    ev = event if isinstance(event, TriggerEvent) else TriggerEvent(trigger=event)
    api_ok = wait_until_online(probe_fn, poll_s=config.recovery_poll_s, sleep_fn=sleep_fn)
    gw = gateway_fn()
    net = network_fn()
    git_status = git_fn(config.product_repo)
    active_child_ids: tuple[str, ...] = ()
    last_child_states: dict[str, RunState] = {}
    child_last_ut: dict[str, str] = {}
    child_unchanged_since: dict[str, float] = {}

    def _tracked_list_children() -> Sequence[ChildConversation]:
        assert list_children is not None
        items = list(list_children())
        now = now_fn()
        last_child_states.clear()
        for item in items:
            last_child_states[item.conversation_id] = item.run_state
            if item.run_state == "RUN_STATE_RUNNING":
                if item.conversation_id not in child_unchanged_since:
                    child_unchanged_since[item.conversation_id] = now
                    child_last_ut[item.conversation_id] = item.update_time
                elif item.update_time and item.update_time != child_last_ut.get(item.conversation_id, ""):
                    child_unchanged_since[item.conversation_id] = now
                    child_last_ut[item.conversation_id] = item.update_time
            else:
                child_unchanged_since.pop(item.conversation_id, None)
        return items

    if list_children is not None:
        initial_children = _tracked_list_children()
        active_child_ids = tuple(
            c.conversation_id
            for c in initial_children
            if c.run_state in ("RUN_STATE_RUNNING", "RUN_STATE_CANCELLING")
        )
    parent_id = config.agy.conversation_id if config.agy is not None else "parent"
    parent_cancel_fn: Callable[[], bool] | None = (
        (lambda: cancel_fn(parent_id)) if (config.cancel_stalled and cancel_fn is not None) else None
    )
    settle = wait_for_idle_settle(
        read_state,
        read_snapshot=read_snapshot,
        settle_s=config.settle_s,
        poll_s=config.idle_poll_s,
        required_streak=config.idle_streak,
        stall_cancel_s=config.stall_cancel_s if parent_cancel_fn is not None else 0.0,
        cancel_fn=parent_cancel_fn,
        list_children=_tracked_list_children if list_children is not None else None,
        active_child_ids=active_child_ids,
        child_settle_s=config.child_settle_s,
        sleep_fn=sleep_fn,
        now_fn=now_fn,
    )
    cancelled_stalled: list[str] = []
    cancel_failed: list[str] = []
    cancelled_child_ids: set[str] = set()
    if settle.cancelled_parent:
        cancelled_stalled.append("parent")
    if settle.cancel_failed:
        cancel_failed.append("parent")
    if (
        list_children is not None
        and active_child_ids
        and config.cancel_stalled
        and cancel_fn is not None
        and config.stall_cancel_s > 0.0
    ):
        _tracked_list_children()
        now = now_fn()
        for cid in active_child_ids:
            if last_child_states.get(cid) == "RUN_STATE_RUNNING":
                since = child_unchanged_since.get(cid)
                if since is not None and (now - since) >= config.stall_cancel_s:
                    if cancel_fn(cid):
                        cancelled_stalled.append(cid[:8])
                        cancelled_child_ids.add(cid)
                    else:
                        cancel_failed.append(cid[:8])
    settled_ids = tuple(
        cid[:8]
        for cid in active_child_ids
        if cid not in cancelled_child_ids
        and last_child_states.get(cid) not in ("RUN_STATE_RUNNING", "RUN_STATE_CANCELLING")
    )
    still_running_ids = tuple(
        cid[:8]
        for cid in active_child_ids
        if cid not in cancelled_child_ids
        and last_child_states.get(cid) in ("RUN_STATE_RUNNING", "RUN_STATE_CANCELLING")
    )
    return RecoveryReport(
        trigger=ev.trigger,
        gateway=gw,
        network_name=net,
        api_host=config.api_host,
        api_ok=api_ok,
        git_status=git_status,
        settle=settle,
        trigger_line=ev.line,
        children_settled=settled_ids,
        children_still_running=still_running_ids,
        cancelled_stalled=tuple(cancelled_stalled),
        cancel_failed=tuple(cancel_failed),
    )


def _read_product_repo_setting() -> Path | None:
    ctl = Path(__file__).resolve().parent.parent / "ctl.py"
    if not ctl.is_file():
        return None
    res = subprocess.run(
        [sys.executable, str(ctl), "setting", "product_repo"],
        capture_output=True,
        text=True,
        check=False,
    )
    raw = res.stdout.strip()
    return Path(raw).expanduser() if res.returncode == 0 and raw else None


def parse_args(argv: Sequence[str] | None, env: Mapping[str, str]) -> WatchConfig:
    ap = argparse.ArgumentParser(description="Наблюдатель сети с защитой от гонки с умирающим TCP-стримом.")
    ap.add_argument("--once", action="store_true", help="выйти после первого восстановленного события сети")
    ap.add_argument("--api-host", default=None, help="хост API модели для TCP-пробы")
    ap.add_argument("--api-port", type=int, default=DEFAULT_API_PORT)
    ap.add_argument("--probe-interval-s", type=float, default=DEFAULT_PROBE_INTERVAL_S)
    ap.add_argument("--debounce-s", type=float, default=DEFAULT_DEBOUNCE_S)
    ap.add_argument("--recovery-poll-s", type=float, default=DEFAULT_RECOVERY_POLL_S)
    ap.add_argument("--settle-s", type=float, default=DEFAULT_SETTLE_S)
    ap.add_argument("--child-settle-s", type=float, default=DEFAULT_CHILD_SETTLE_S)
    ap.add_argument("--stall-cancel-s", type=float, default=DEFAULT_STALL_CANCEL_S)
    ap.add_argument("--no-cancel-stalled", action="store_true", help="не отменять зависшие беседы через RPC")
    ap.add_argument("--no-wake-after-cancel", action="store_true", help="не слать SendAgentMessage после отмены")
    ap.add_argument("--wake-delay-s", type=float, default=DEFAULT_WAKE_DELAY_S)
    ap.add_argument("--idle-poll-s", type=float, default=DEFAULT_IDLE_POLL_S)
    ap.add_argument("--idle-streak", type=int, default=DEFAULT_IDLE_STREAK)
    ap.add_argument("--conversation-id", default=None, help="переопределить ID беседы для GetConversation")
    ap.add_argument("--product-repo", default=None, help="путь к git-репозиторию для проверки ls-remote")
    ap.add_argument("--no-keepalive-watch", action="store_true", help="отключить постоянный TCP keepalive сокет")
    ns = ap.parse_args(argv)
    mode: WatchMode = "once" if ns.once else "stream"
    api_host = str(ns.api_host) if ns.api_host else default_api_host(env)
    repo = Path(ns.product_repo).expanduser() if ns.product_repo else _read_product_repo_setting()
    agy = agy_endpoint_from_env(env, conversation_id_override=ns.conversation_id)
    return WatchConfig(
        mode=mode,
        api_host=api_host,
        api_port=int(ns.api_port),
        product_repo=repo,
        probe_interval_s=float(ns.probe_interval_s),
        debounce_s=float(ns.debounce_s),
        recovery_poll_s=float(ns.recovery_poll_s),
        settle_s=float(ns.settle_s),
        child_settle_s=float(ns.child_settle_s),
        stall_cancel_s=float(ns.stall_cancel_s),
        cancel_stalled=not bool(ns.no_cancel_stalled),
        wake_after_cancel=not bool(ns.no_wake_after_cancel),
        wake_delay_s=float(ns.wake_delay_s),
        idle_poll_s=float(ns.idle_poll_s),
        idle_streak=int(ns.idle_streak),
        agy=agy,
        keepalive_watch=not bool(ns.no_keepalive_watch),
    )


def run_watch(config: WatchConfig) -> int:
    probe_fn = lambda: probe_tcp(config.api_host, config.api_port)
    watch_socket_fn: Callable[[], socket.socket | None] | None = (
        (lambda: open_keepalive_socket(config.api_host, config.api_port)) if config.keepalive_watch else None
    )
    read_snapshot: Callable[[], ConversationSnapshot] | None = (
        (lambda ep=config.agy: query_conversation_snapshot(ep)) if config.agy is not None else None
    )
    list_children: Callable[[], Sequence[ChildConversation]] | None = (
        (lambda ep=config.agy: list_child_conversations(ep, ep.conversation_id)) if config.agy is not None else None
    )
    cancel_fn: Callable[[str], bool] | None = (
        (
            lambda cid, ep=config.agy: cancel_cascade_invocation(
                ep, cid, kill_background_tasks=False, notify_parent=False
            )
        )
        if config.agy is not None
        else None
    )
    proc = subprocess.Popen(
        ["ip", "monitor", "route", "link"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        bufsize=1,
    )
    try:
        while True:
            trigger = wait_for_network_event(
                proc,
                probe_fn,
                probe_interval_s=config.probe_interval_s,
                debounce_s=config.debounce_s,
                watch_socket_fn=watch_socket_fn,
            )
            if trigger is None:
                return 0
            report = handle_network_event(
                trigger,
                config,
                probe_fn=probe_fn,
                read_snapshot=read_snapshot,
                list_children=list_children,
                cancel_fn=cancel_fn,
            )
            if report.settle.cancelled_parent and config.wake_after_cancel and config.agy is not None:
                base_line = format_recovery_line(report)
                wake_msg = (
                    f"{base_line}\n"
                    "[netwatch] Сеть восстановлена; зависший после смены IP ход был автоматически прерван "
                    "(CancelCascadeInvocation), можно продолжать работу."
                )
                if config.mode == "once":
                    ok = schedule_detached_wake(config.agy, wake_msg, delay_s=config.wake_delay_s)
                    report = replace(report, wake_status="scheduled" if ok else "failed")
                else:
                    ok = send_agent_message(config.agy, config.agy.conversation_id, wake_msg)
                    report = replace(report, wake_status="sent" if ok else "failed")
            print(format_recovery_line(report), flush=True)
            if config.mode == "once":
                return 0
    except KeyboardInterrupt:
        return 130
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()


def _run_detached_wake_cli(argv: Sequence[str], env: Mapping[str, str]) -> int:
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("--send-wake", action="store_true")
    ap.add_argument("--conversation-id", default=None)
    ap.add_argument("--wake-delay-s", type=float, default=DEFAULT_WAKE_DELAY_S)
    ap.add_argument("--wake-message", required=True)
    ns = ap.parse_args(argv)
    ep = agy_endpoint_from_env(env, conversation_id_override=ns.conversation_id)
    if ep is None:
        return 2
    if ns.wake_delay_s > 0.0:
        time.sleep(ns.wake_delay_s)
    return 0 if send_agent_message(ep, ep.conversation_id, str(ns.wake_message)) else 1


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if "--send-wake" in args:
        return _run_detached_wake_cli(args, os.environ)
    config = parse_args(args, os.environ)
    return run_watch(config)


if __name__ == "__main__":
    raise SystemExit(main())
