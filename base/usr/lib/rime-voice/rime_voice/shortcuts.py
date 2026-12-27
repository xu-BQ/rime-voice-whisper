"""Install / remove GNOME shortcuts and the X11 hold-to-talk autostart helper."""

from __future__ import annotations

import ast
import json
import logging
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

from .config import Config, config_path
from .keys import normalize_shortcut, parse_shortcut
from .hotkey import running_hotkey_pid, stop_hotkey_daemon
from .runtime import send_control

logger = logging.getLogger("rime_voice.shortcuts")

MEDIA_SCHEMA = "org.gnome.settings-daemon.plugins.media-keys"
CUSTOM_SCHEMA = "org.gnome.settings-daemon.plugins.media-keys.custom-keybinding"
CUSTOM_PATH = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/rime-voice/"
AUTOSTART_NAME = "rime-voice-hotkey.desktop"
OVERRIDABLE_CONFLICTS = {
    # GNOME uses Alt+Space for the window menu; the user explicitly asked
    # for it as the default toggle shortcut, so temporarily free it.
    "<Alt>space": ("org.gnome.desktop.wm.keybindings", "activate-window-menu"),
}


class ShortcutError(Exception):
    pass


def launcher_path() -> str:
    argv0 = Path(sys.argv[0])
    try:
        if argv0.exists() and os.access(argv0, os.X_OK) and argv0.name == "rime-voice":
            return str(argv0.resolve())
    except OSError:
        pass
    found = shutil.which("rime-voice")
    if found:
        return found
    return "/usr/bin/rime-voice"


def _run(args: list[str], *, check: bool = True) -> subprocess.CompletedProcess:
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=8.0)
    except (OSError, subprocess.TimeoutExpired) as exc:
        if check:
            raise ShortcutError(f"执行 {' '.join(args)} 失败: {exc}") from exc
        return subprocess.CompletedProcess(args, 1, "", str(exc))
    if check and result.returncode != 0:
        raise ShortcutError((result.stderr or result.stdout or "gsettings 执行失败").strip())
    return result


def gnome_available() -> bool:
    if not shutil.which("gsettings"):
        return False
    result = _run(["gsettings", "list-schemas"], check=False)
    return result.returncode == 0 and MEDIA_SCHEMA in result.stdout


def _gnome_binding_conflict(binding: str) -> str | None:
    """Return a human-readable owner if a GNOME keybinding already uses `binding`."""
    if not gnome_available():
        return None
    result = _run(["gsettings", "list-recursively"], check=False)
    if result.returncode != 0:
        return None
    token = f"'{binding}'"
    for line in result.stdout.splitlines():
        if "custom-keybinding" in line:
            continue
        if token in line:
            parts = line.split(" ", 2)
            if len(parts) >= 2:
                return f"{parts[0]} {parts[1]}"
            return line[:80]
    return None


def _overrides_file() -> Path:
    return config_path().parent / "gnome-overrides.json"


def _load_overrides() -> dict[str, str]:
    try:
        data = json.loads(_overrides_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_overrides(data: dict[str, str]) -> None:
    path = _overrides_file()
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.chmod(path, 0o600)
    except OSError:
        pass


def _restore_gnome_overrides() -> None:
    data = _load_overrides()
    if not data:
        return
    for identifier, old_value in data.items():
        schema, sep, key = identifier.partition("|")
        if not sep or not old_value:
            continue
        current = _run(["gsettings", "get", schema, key], check=False).stdout.strip()
        if current in ("[]", "@as []", ""):
            _run(["gsettings", "set", schema, key, old_value], check=False)
    try:
        _overrides_file().unlink()
    except OSError:
        pass


def _free_overridable_conflict(binding: str) -> str | None:
    target = OVERRIDABLE_CONFLICTS.get(binding)
    if target is None:
        return None
    schema, key = target
    if _gnome_binding_conflict(binding) != f"{schema} {key}":
        return None
    current = _run(["gsettings", "get", schema, key], check=False).stdout.strip()
    identifier = f"{schema}|{key}"
    data = _load_overrides()
    if identifier not in data:
        data[identifier] = current
        _save_overrides(data)
    _run(["gsettings", "set", schema, key, "[]"], check=False)
    return f"{schema} {key}"


def _read_custom_paths() -> list[str]:
    if not gnome_available():
        return []
    result = _run(["gsettings", "get", MEDIA_SCHEMA, "custom-keybindings"], check=False)
    if result.returncode != 0:
        return []
    text = result.stdout.strip()
    if text.startswith("@as"):
        text = text[3:].strip()
    if not text or text == "[]":
        return []
    try:
        value = ast.literal_eval(text)
    except (ValueError, SyntaxError):
        return []
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


def _write_custom_paths(paths: list[str]) -> None:
    escaped = ", ".join("'" + path.replace("\\", "\\\\").replace("'", "\\'") + "'" for path in paths)
    _run(["gsettings", "set", MEDIA_SCHEMA, "custom-keybindings", f"[{escaped}]"])


def _gsettings_keybinding(key: str, value: str | None) -> None:
    schema = f"{CUSTOM_SCHEMA}:{CUSTOM_PATH}"
    if value is None:
        _run(["gsettings", "reset", schema, key], check=False)
    else:
        _run(["gsettings", "set", schema, key, value])


def _remove_gnome_shortcut() -> None:
    if not gnome_available():
        return
    paths = _read_custom_paths()
    if CUSTOM_PATH in paths:
        paths = [p for p in paths if p != CUSTOM_PATH]
        _write_custom_paths(paths)
    for key in ("name", "command", "binding"):
        _gsettings_keybinding(key, None)


def _install_gnome_toggle_shortcut(binding: str, launcher: str) -> None:
    if not gnome_available():
        raise ShortcutError("没有找到 GNOME gsettings，无法自动安装全局快捷键；请手动绑定命令: rime-voice toggle")
    paths = _read_custom_paths()
    if CUSTOM_PATH not in paths:
        paths.append(CUSTOM_PATH)
        _write_custom_paths(paths)
    command = shlex.join([launcher, "toggle"])
    _gsettings_keybinding("name", "语音输入")
    _gsettings_keybinding("command", command)
    _gsettings_keybinding("binding", binding)


def autostart_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME")
    root = Path(base) if base else (Path.home() / ".config")
    return root / "autostart" / AUTOSTART_NAME


def _remove_hotkey_autostart() -> None:
    try:
        autostart_path().unlink()
    except OSError:
        pass


def _install_hotkey_autostart(launcher: str) -> None:
    path = autostart_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    command = shlex.join([launcher, "hotkey-daemon"])
    content = (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=Rime Voice Hold Hotkey\n"
        "Comment=Hold-to-talk global hotkey for Rime Voice (X11)\n"
        f"Exec={command}\n"
        "Terminal=false\n"
        "NoDisplay=true\n"
        "X-GNOME-Autostart-enabled=true\n"
    )
    path.write_text(content, encoding="utf-8")


def _start_hotkey_daemon(launcher: str) -> None:
    stop_hotkey_daemon()
    try:
        subprocess.Popen(
            [launcher, "hotkey-daemon"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as exc:
        raise ShortcutError(f"启动按住快捷键助手失败: {exc}") from exc


def session_is_x11() -> bool:
    if os.environ.get("XDG_SESSION_TYPE", "").lower() == "x11":
        return True
    return bool(os.environ.get("DISPLAY")) and not os.environ.get("WAYLAND_DISPLAY")


def validate_shortcuts(cfg: Config) -> tuple[str, str]:
    toggle = (cfg.shortcut_toggle or "").strip()
    hold = (cfg.shortcut_hold or "").strip()
    normalized_toggle = normalize_shortcut(toggle) if toggle else ""
    normalized_hold = normalize_shortcut(hold) if hold else ""
    if normalized_toggle and normalized_hold and normalized_toggle == normalized_hold:
        raise ShortcutError("切换式快捷键和按住式快捷键不能相同")
    if not normalized_toggle and not normalized_hold:
        raise ShortcutError("至少设置一个快捷键")
    for label, binding in (("切换式", normalized_toggle), ("按住式", normalized_hold)):
        if not binding:
            continue
        conflict = _gnome_binding_conflict(binding)
        if conflict:
            allowed = OVERRIDABLE_CONFLICTS.get(binding)
            if allowed and conflict == f"{allowed[0]} {allowed[1]}":
                continue
            raise ShortcutError(f"{label}快捷键 {binding} 已被 GNOME 占用（{conflict}），请换一个。")
    return normalized_toggle, normalized_hold


def install_shortcuts(cfg: Config, *, launcher: str | None = None) -> list[str]:
    launcher = launcher or launcher_path()
    messages: list[str] = []
    normalized_toggle, normalized_hold = validate_shortcuts(cfg)
    _restore_gnome_overrides()
    for binding in (normalized_toggle, normalized_hold):
        if binding and gnome_available():
            freed = _free_overridable_conflict(binding)
            if freed:
                messages.append(f"已临时停用 GNOME 的 {freed}，为 {binding} 让路；移除 rime-voice 快捷键时会恢复。")

    if gnome_available():
        if normalized_toggle:
            _install_gnome_toggle_shortcut(normalized_toggle, launcher)
            messages.append(f"切换式全局快捷键: {normalized_toggle}（按一下开始，再按结束）")
        else:
            _remove_gnome_shortcut()
            messages.append("未设置切换式快捷键")
    else:
        messages.append(
            f"未检测到 GNOME 自定义快捷键支持；请手动绑定命令: {shlex.join([launcher, 'toggle'])}"
        )

    if normalized_hold:
        if session_is_x11():
            _install_hotkey_autostart(launcher)
            _start_hotkey_daemon(launcher)
            messages.append(f"按住式全局快捷键: {normalized_hold}（X11，按住说话，松开结束）")
        else:
            # GNOME/Wayland cannot observe global key release for normal apps.
            _remove_hotkey_autostart()
            stop_hotkey_daemon()
            messages.append(
                "当前是 Wayland 会话：无法安装全局“按住说话”。"
                "请使用切换式快捷键，或把“语音输入”加入输入法列表后按住引擎内按键（默认 F9）。"
            )
        if "super" in normalized_hold.lower():
            messages.append(
                "提示：按住式快捷键包含 Super，GNOME 可能会弹出活动概览；"
                "建议改用 <Control><Alt>v 这类不含 Super 的组合。"
            )
        if normalized_hold in ("Alt_L", "Alt_R"):
            messages.append(
                "提示：按住式快捷键是单个 Alt 键，按住说话期间该 Alt 键不会再传给其他程序；"
                "默认使用右 Alt（Alt_R），不会影响左 Alt 的常用快捷键。"
            )
    else:
        _remove_hotkey_autostart()
        stop_hotkey_daemon()
        messages.append("未设置按住式快捷键")
    return messages


def remove_shortcuts() -> list[str]:
    _restore_gnome_overrides()
    _remove_gnome_shortcut()
    _remove_hotkey_autostart()
    stop_hotkey_daemon()
    return ["已移除 rime-voice 的全局快捷键和按住助手。"]


def shortcut_status(cfg: Config) -> dict:
    result = {
        "session": "x11" if session_is_x11() else "wayland",
        "gnome": gnome_available(),
        "toggle_binding": "",
        "toggle_command": "",
        "hold_binding": cfg.shortcut_hold,
        "hold_daemon_pid": running_hotkey_pid(),
        "autostart": autostart_path().exists(),
        "engine_active": bool((send_control("status") or {}).get("active")),
    }
    if gnome_available() and CUSTOM_PATH in _read_custom_paths():
        schema = f"{CUSTOM_SCHEMA}:{CUSTOM_PATH}"
        for key in ("binding", "command"):
            proc = _run(["gsettings", "get", schema, key], check=False)
            value = proc.stdout.strip().strip("'")
            if key == "binding":
                result["toggle_binding"] = value
            else:
                result["toggle_command"] = value
    return result
