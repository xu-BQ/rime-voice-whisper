"""CLI-side orchestration: IBus engine switching and control-socket commands."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from typing import Any

from . import ENGINE_NAME
from .config import Config
from .runtime import send_control, write_previous_engine


def _ibus_bus():
    try:
        import gi

        gi.require_version("IBus", "1.0")
        from gi.repository import IBus

        bus = IBus.Bus()
        if not bus.is_connected():
            return None
        return bus
    except Exception:
        return None


def get_current_engine() -> str | None:
    bus = _ibus_bus()
    if bus is not None:
        try:
            desc = bus.get_global_engine()
            if desc is not None:
                return desc.get_name()
        except Exception:
            pass
    try:
        result = subprocess.run(
            ["ibus", "engine"], capture_output=True, text=True, timeout=3.0
        )
        if result.returncode == 0:
            value = result.stdout.strip().splitlines()
            return value[0].strip() if value else None
    except Exception:
        pass
    return None


def set_global_engine(name: str) -> bool:
    bus = _ibus_bus()
    if bus is not None:
        try:
            if bus.set_global_engine(name):
                return True
        except Exception:
            pass
    try:
        result = subprocess.run(
            ["ibus", "engine", name], capture_output=True, text=True, timeout=5.0
        )
        return result.returncode == 0
    except Exception:
        return False


def list_engines() -> list[str]:
    bus = _ibus_bus()
    if bus is None:
        return []
    try:
        return [desc.get_name() for desc in bus.list_engines()]
    except Exception:
        return []


def engine_available(name: str = ENGINE_NAME) -> bool:
    return name in list_engines()


def notify(message: str, *, title: str = "语音输入", urgency: str = "normal") -> None:
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return
    executable = shutil.which("notify-send")
    if not executable:
        return
    try:
        subprocess.Popen(
            [executable, "-a", "语音输入", "-u", urgency, "-i", "audio-input-microphone", title, message],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        pass


def _status() -> dict[str, Any] | None:
    return send_control("status")


def _wait_active(timeout: float = 2.0) -> dict[str, Any] | None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = _status()
        if status and status.get("active"):
            return status
        time.sleep(0.04)
    return None


def start_voice(cfg: Config, *, timeout: float = 2.5) -> tuple[bool, str]:
    """Start recording, switching to the voice engine if needed."""
    del cfg  # config is read by the engine process itself
    status = _status()
    if status and status.get("active") and status.get("recording"):
        return True, ""

    # The engine process may already be running but idle. Ask it directly.
    if status and status.get("active"):
        reply = send_control("start")
        if reply and reply.get("ok"):
            return True, str(reply.get("message") or "")

    current = get_current_engine()
    if current and current != ENGINE_NAME:
        write_previous_engine(current)

    if current != ENGINE_NAME:
        if not set_global_engine(ENGINE_NAME):
            if not engine_available(ENGINE_NAME):
                return False, "未找到语音输入引擎。请确认 rime-voice 已安装，并重启 IBus 或重新登录。"
            return False, "切换到语音输入引擎失败，请稍后重试。"

    status = _wait_active(timeout)
    if status is None:
        return False, "语音输入引擎未启动。请运行 rime-voice doctor 检查安装。"

    if status.get("recording"):
        return True, ""
    reply = send_control("start")
    if reply and reply.get("ok"):
        return True, str(reply.get("message") or "")
    # One more short wait in case activation is still settling.
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        status = _status()
        if status and status.get("active"):
            reply = send_control("start")
            if reply and reply.get("ok"):
                return True, ""
        time.sleep(0.05)
    return False, "无法开始录音，请查看日志（~/.cache/rime-voice/engine.log）。"


def stop_voice() -> bool:
    status = _status()
    if status and status.get("active"):
        reply = send_control("stop")
        return bool(reply and reply.get("ok"))
    return False


def cancel_voice() -> bool:
    status = _status()
    if status and status.get("recording"):
        reply = send_control("cancel")
        return bool(reply and reply.get("ok"))
    return False


def toggle_voice(cfg: Config) -> tuple[bool, str]:
    status = _status()
    if status and status.get("active") and status.get("recording"):
        if stop_voice():
            return True, ""
        return False, "停止录音失败"
    return start_voice(cfg)
