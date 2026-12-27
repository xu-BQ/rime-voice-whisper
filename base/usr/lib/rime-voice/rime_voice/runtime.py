"""Small runtime helpers shared by the engine, CLI and hotkey helper."""

from __future__ import annotations

import json
import os
import socket
import tempfile
from pathlib import Path
from typing import Any


def xdg_config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))


def xdg_cache_home() -> Path:
    return Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache"))


def runtime_dir() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR")
    if base:
        path = Path(base) / "rime-voice"
    else:
        path = Path(tempfile.gettempdir()) / f"rime-voice-{os.getuid()}"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def control_socket_path() -> Path:
    return runtime_dir() / "control.sock"


def previous_engine_path() -> Path:
    return runtime_dir() / "previous-engine"


def log_path() -> Path:
    path = xdg_cache_home() / "rime-voice"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path / "engine.log"


def write_previous_engine(name: str) -> None:
    path = previous_engine_path()
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(name.strip())
    except OSError:
        pass


def read_previous_engine() -> str | None:
    try:
        value = previous_engine_path().read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return value or None


def clear_previous_engine() -> None:
    try:
        previous_engine_path().unlink()
    except OSError:
        pass


def send_control(command: str, timeout: float = 0.6) -> dict[str, Any] | None:
    """Send one line to the engine control socket and read a JSON reply."""
    sock_path = control_socket_path()
    if not sock_path.exists():
        return None
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.settimeout(timeout)
    try:
        client.connect(str(sock_path))
        client.sendall((command.strip() + "\n").encode("utf-8"))
        data = b""
        while not data.endswith(b"\n") and len(data) < 65536:
            chunk = client.recv(4096)
            if not chunk:
                break
            data += chunk
        if not data:
            return None
        value = json.loads(data.decode("utf-8", "replace"))
        return value if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None
    finally:
        try:
            client.close()
        except OSError:
            pass


def control_server_running() -> bool:
    return send_control("status") is not None
