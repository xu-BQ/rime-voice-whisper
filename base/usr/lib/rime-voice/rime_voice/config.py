"""Configuration loading / saving for Rime Voice."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

DEFAULT_ENDPOINT = "wss://openspeech.bytedance.com/api/v3/sauc/bigmodel_async"
RESOURCE_DURATION_20 = "volc.seedasr.sauc.duration"
RESOURCE_CONCURRENT_20 = "volc.seedasr.sauc.concurrent"
RESOURCE_DURATION_10 = "volc.bigasr.sauc.duration"
RESOURCE_CONCURRENT_10 = "volc.bigasr.sauc.concurrent"


class ConfigError(Exception):
    pass


@dataclass
class Config:
    # authentication: "api_key" = new console X-Api-Key, "app_key" = old AppID/AccessToken
    auth_mode: str = "api_key"
    api_key: str = field(default="", repr=False)
    app_key: str = field(default="", repr=False)
    access_key: str = field(default="", repr=False)
    resource_id: str = RESOURCE_DURATION_20
    endpoint: str = DEFAULT_ENDPOINT

    # shortcuts / modes
    shortcut_toggle: str = "<Alt>space"
    shortcut_hold: str = "Alt_R"             # global hold-to-talk, X11 only (right Alt)
    engine_hold_key: str = "F9"              # hold key while the voice engine is active
    return_engine: str = "rime"              # used when no previous engine is saved
    auto_switch_back: bool = True

    # ASR request options
    enable_nonstream: bool = True
    enable_itn: bool = True
    enable_punc: bool = True
    enable_ddc: bool = False
    language: str = ""                       # leave empty for auto (zh/en/dialects)
    audio_target: str = ""                   # optional device/target name
    audio_command: str = ""                  # optional custom capture command (use - for stdout)

    connect_timeout: float = 10.0
    final_timeout: float = 12.0

    def has_credentials(self) -> bool:
        if self.auth_mode == "app_key":
            return bool(self.app_key and self.access_key)
        return bool(self.api_key)

    def validate(self) -> None:
        if self.auth_mode not in ("api_key", "app_key"):
            raise ConfigError("auth_mode 必须是 api_key 或 app_key")
        if not self.has_credentials():
            if self.auth_mode == "app_key":
                raise ConfigError("缺少 App ID / Access Token，请先运行 rime-voice setup")
            raise ConfigError("缺少 API Key，请先运行 rime-voice setup")
        if not self.endpoint.startswith(("wss://", "ws://")):
            raise ConfigError("endpoint 必须以 wss:// 或 ws:// 开头")

    def masked(self) -> dict[str, Any]:
        data = asdict(self)
        for key in ("api_key", "app_key", "access_key"):
            data[key] = "已设置" if data.get(key) else "未设置"
        return data


def config_path() -> Path:
    override = os.environ.get("RIME_VOICE_CONFIG")
    if override:
        return Path(override).expanduser()
    base = os.environ.get("XDG_CONFIG_HOME")
    root = Path(base) if base else (Path.home() / ".config")
    return root / "rime-voice" / "config.json"


def _file_values() -> dict[str, Any]:
    path = config_path()
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise ConfigError(f"无法读取配置文件 {path}: {exc}") from exc
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise ConfigError(f"配置文件不是合法 JSON: {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"配置文件内容必须是 JSON 对象: {path}")
    return data


def _env_overrides() -> dict[str, Any]:
    mapping = {
        "VOLC_ASR_API_KEY": "api_key",
        "VOLC_ASR_APP_KEY": "app_key",
        "VOLC_ASR_ACCESS_KEY": "access_key",
        "VOLC_ASR_RESOURCE_ID": "resource_id",
        "VOLC_ASR_ENDPOINT": "endpoint",
        "RIME_VOICE_AUTH_MODE": "auth_mode",
        "RIME_VOICE_TOGGLE_SHORTCUT": "shortcut_toggle",
        "RIME_VOICE_HOLD_SHORTCUT": "shortcut_hold",
        "RIME_VOICE_ENGINE_HOLD_KEY": "engine_hold_key",
    }
    return {
        attr: os.environ[env]
        for env, attr in mapping.items()
        if env in os.environ and os.environ[env] != ""
    }


def load_config(*, strict: bool = False) -> Config:
    """Load config from JSON + environment.

    strict=True raises ConfigError for malformed files (used by the CLI);
    the engine uses strict=False and falls back to defaults so it can report
    the problem through a notification instead of failing to start.
    """
    data: dict[str, Any] = {}
    try:
        data.update(_file_values())
    except ConfigError:
        if strict:
            raise
    data.update(_env_overrides())

    known = {f.name for f in fields(Config)}
    initial = {key: value for key, value in data.items() if key in known}
    cfg = Config(**initial)

    # accept a small set of aliases / string booleans from hand-edited files
    for attr in ("auto_switch_back", "enable_nonstream", "enable_itn", "enable_punc", "enable_ddc"):
        value = getattr(cfg, attr)
        if isinstance(value, str):
            setattr(cfg, attr, value.strip().lower() in ("1", "true", "yes", "on"))
    for attr in ("connect_timeout", "final_timeout"):
        try:
            setattr(cfg, attr, float(getattr(cfg, attr)))
        except (TypeError, ValueError):
            setattr(cfg, attr, getattr(Config(), attr))
    return cfg


def save_config(cfg: Config) -> Path:
    path = config_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp.{os.getpid()}")
    payload = json.dumps(asdict(cfg), ensure_ascii=False, indent=2) + "\n"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    return path


def update_config(**changes: Any) -> Config:
    cfg = load_config(strict=True)
    for key, value in changes.items():
        if key in {f.name for f in fields(Config)}:
            setattr(cfg, key, value)
    save_config(cfg)
    return cfg
