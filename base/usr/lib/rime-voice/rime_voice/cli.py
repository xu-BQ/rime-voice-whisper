"""Command line interface for rime-voice."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import platform
import shutil
import sys
import threading
import time
from pathlib import Path

from . import __version__, ENGINE_LONGNAME, ENGINE_NAME
from .audio import AudioCapture, AudioError
from .config import (
    Config,
    ConfigError,
    DEFAULT_ENDPOINT,
    RESOURCE_CONCURRENT_10,
    RESOURCE_CONCURRENT_20,
    RESOURCE_DURATION_10,
    RESOURCE_DURATION_20,
    config_path,
    load_config,
    save_config,
)
from .keys import keysym_from_name, normalize_shortcut, parse_shortcut

RESOURCE_CHOICES = {
    "1": (RESOURCE_DURATION_20, "豆包流式语音识别 2.0（小时版，推荐）"),
    "2": (RESOURCE_CONCURRENT_20, "豆包流式语音识别 2.0（并发版）"),
    "3": (RESOURCE_DURATION_10, "豆包流式语音识别 1.0（小时版）"),
    "4": (RESOURCE_CONCURRENT_10, "豆包流式语音识别 1.0（并发版）"),
}


def _print_messages(messages: list[str]) -> None:
    for message in messages:
        print(message)


def _error(message: str) -> int:
    print(message, file=sys.stderr)
    return 1


def _prompt(text: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    try:
        value = input(f"{text}{suffix}: ").strip()
    except EOFError:
        return default
    return value or default


def _prompt_yes_no(text: str, default: bool = True) -> bool:
    hint = "Y/n" if default else "y/N"
    while True:
        try:
            value = input(f"{text} [{hint}]: ").strip().lower()
        except EOFError:
            return default
        if not value:
            return default
        if value in ("y", "yes", "是"):
            return True
        if value in ("n", "no", "否"):
            return False
        print("请输入 y 或 n。")


def _normalize_or_error(value: str, label: str) -> str:
    try:
        return normalize_shortcut(value)
    except ValueError as exc:
        raise ConfigError(f"{label}: {exc}") from exc


def _validate_engine_key(value: str) -> str:
    value = value.strip()
    if not value:
        return ""
    try:
        keysym_from_name(value)
    except ValueError as exc:
        raise ConfigError(f"引擎内按住键无效: {exc}") from exc
    return value


def cmd_setup(_args) -> int:
    if not sys.stdin.isatty():
        print("setup 需要在终端中交互运行；也可以使用 rime-voice gui。", file=sys.stderr)
        return 1
    cfg = load_config(strict=False)
    print("Rime Voice 配置向导")
    print(f"配置文件: {config_path()}")
    print()
    auth = _prompt("认证方式 [1] API Key（新版控制台） [2] AppID + AccessToken（旧版）", "1" if cfg.auth_mode == "api_key" else "2")
    cfg.auth_mode = "api_key" if auth.strip() != "2" else "app_key"
    if cfg.auth_mode == "api_key":
        existing = "已设置" if cfg.api_key else "未设置"
        value = getpass.getpass(f"API Key（输入不回显，留空保持当前：{existing}）: ")
        if value.strip():
            cfg.api_key = value.strip()
    else:
        print(f"App ID（留空保持当前：{'已设置' if cfg.app_key else '未设置'}）")
        value = _prompt("App ID", cfg.app_key)
        if value:
            cfg.app_key = value
        token = getpass.getpass(f"Access Token（输入不回显，留空保持当前：{'已设置' if cfg.access_key else '未设置'}）: ")
        if token.strip():
            cfg.access_key = token.strip()

    print()
    print("资源 ID（对应火山控制台开通的服务）：")
    for key, (_rid, label) in RESOURCE_CHOICES.items():
        marker = "（当前）" if load_config(strict=False).resource_id == _rid else ""
        print(f"  {key}. {label}  {_rid}{marker}")
    print("  5. 手动输入")
    choice = _prompt("选择", "1").strip()
    if choice in RESOURCE_CHOICES:
        cfg.resource_id = RESOURCE_CHOICES[choice][0]
    elif choice == "5":
        cfg.resource_id = _prompt("Resource ID", cfg.resource_id)

    print()
    cfg.endpoint = _prompt("WebSocket 接口地址", cfg.endpoint or DEFAULT_ENDPOINT)

    print()
    print("快捷键格式示例：<Alt>space、Alt_R（右 Alt）、<Super>i；留空表示不启用。")
    for attr, label in (
        ("shortcut_toggle", "切换式全局快捷键（按一下开始，再按结束）"),
        ("shortcut_hold", "按住式全局快捷键（仅 X11 全局有效）"),
    ):
        while True:
            value = _prompt(label, getattr(cfg, attr) or "")
            try:
                setattr(cfg, attr, normalize_shortcut(value) if value.strip() else "")
                break
            except ValueError as exc:
                print(f"快捷键无效: {exc}")
    while True:
        value = _prompt("语音引擎激活时的按住键（F9 等，留空禁用）", cfg.engine_hold_key or "")
        try:
            cfg.engine_hold_key = _validate_engine_key(value)
            break
        except ConfigError as exc:
            print(exc)
    if cfg.shortcut_toggle and cfg.shortcut_hold and cfg.shortcut_toggle == cfg.shortcut_hold:
        return _error("切换式和按住式快捷键不能相同。")

    cfg.enable_nonstream = _prompt_yes_no("启用二遍识别（更准确，稍慢）", cfg.enable_nonstream)
    cfg.enable_punc = _prompt_yes_no("启用标点", cfg.enable_punc)
    cfg.enable_itn = _prompt_yes_no("启用数字/日期等文本规范化（ITN）", cfg.enable_itn)
    cfg.auto_switch_back = _prompt_yes_no("识别完成后自动切回原输入法", cfg.auto_switch_back)

    try:
        cfg.validate()
    except ConfigError as exc:
        print(f"配置不完整: {exc}")
        if not _prompt_yes_no("仍然保存当前配置（之后可重新运行 setup）", False):
            return 1
    path = save_config(cfg)
    print(f"\n已保存配置: {path}")

    if _prompt_yes_no("现在安装/更新全局快捷键", True):
        try:
            from .shortcuts import install_shortcuts

            _print_messages(install_shortcuts(cfg))
        except Exception as exc:
            print(f"安装快捷键失败: {exc}", file=sys.stderr)

    from .controller import engine_available, list_engines

    if not engine_available(ENGINE_NAME):
        print("\nIBus 里还没有看到语音输入引擎。")
        if _prompt_yes_no("现在刷新 IBus 缓存并重启 IBus（会短暂中断输入）", True):
            import subprocess

            try:
                if shutil.which("ibus"):
                    subprocess.run(["ibus", "write-cache"], timeout=10, check=False)
                    subprocess.run(["ibus", "restart"], timeout=10, check=False)
                time.sleep(1.2)
            except Exception as exc:
                print(f"重启 IBus 失败: {exc}")
        if not engine_available(ENGINE_NAME):
            print("仍然未检测到引擎。请注销并重新登录，之后运行 rime-voice doctor 检查。")
        else:
            print("引擎已注册。")
    else:
        print("引擎已注册。")
    print("完成。现在可以按快捷键说话，或运行 rime-voice doctor 自检。")
    return 0


def cmd_gui(_args) -> int:
    try:
        from .setup_gui import run_gui
    except Exception as exc:
        return _error(f"无法启动图形配置界面: {exc}")
    return run_gui()


def cmd_config(_args) -> int:
    try:
        cfg = load_config(strict=True)
    except ConfigError as exc:
        return _error(str(exc))
    print(json.dumps(cfg.masked(), ensure_ascii=False, indent=2))
    print(f"# 配置文件: {config_path()}")
    return 0


def cmd_engine(_args) -> int:
    from .engine import run_engine

    return run_engine()


def cmd_hotkey(_args) -> int:
    from .hotkey import run_hotkey_daemon

    try:
        return run_hotkey_daemon()
    except ConfigError as exc:
        return _error(str(exc))


def cmd_toggle(_args) -> int:
    from .controller import notify, toggle_voice

    cfg = load_config(strict=False)
    ok, message = toggle_voice(cfg)
    if not ok:
        print(message, file=sys.stderr)
        notify(message, urgency="critical")
        return 1
    return 0


def cmd_press(_args) -> int:
    from .controller import notify, start_voice

    cfg = load_config(strict=False)
    ok, message = start_voice(cfg)
    if not ok:
        print(message, file=sys.stderr)
        notify(message, urgency="critical")
        return 1
    return 0


def cmd_release(_args) -> int:
    from .controller import stop_voice

    if not stop_voice():
        print("当前没有正在进行的语音识别。", file=sys.stderr)
        return 1
    return 0


def cmd_cancel(_args) -> int:
    from .controller import cancel_voice

    cancel_voice()
    return 0


def cmd_shortcut(args) -> int:
    from .shortcuts import (
        ShortcutError,
        install_shortcuts,
        remove_shortcuts,
        shortcut_status,
        validate_shortcuts,
    )

    try:
        cfg = load_config(strict=True)
    except ConfigError as exc:
        return _error(str(exc))
    if args.action == "install":
        try:
            if args.toggle is not None:
                cfg.shortcut_toggle = normalize_shortcut(args.toggle) if args.toggle.strip() else ""
            if args.hold is not None:
                cfg.shortcut_hold = normalize_shortcut(args.hold) if args.hold.strip() else ""
            if args.engine_key is not None:
                cfg.engine_hold_key = _validate_engine_key(args.engine_key)
            if cfg.shortcut_toggle and cfg.shortcut_hold and cfg.shortcut_toggle == cfg.shortcut_hold:
                return _error("切换式和按住式快捷键不能相同")
            validate_shortcuts(cfg)
            save_config(cfg)
            _print_messages(install_shortcuts(cfg))
        except (ValueError, ConfigError, ShortcutError) as exc:
            return _error(str(exc))
        return 0
    if args.action == "remove":
        _print_messages(remove_shortcuts())
        return 0
    if args.action == "status":
        print(json.dumps(shortcut_status(cfg), ensure_ascii=False, indent=2))
        return 0
    return _error("未知操作")


def cmd_test(args) -> int:
    from .asr import VoiceSession

    try:
        cfg = load_config(strict=True)
        cfg.validate()
    except ConfigError as exc:
        return _error(str(exc))

    done = threading.Event()
    outcome: dict[str, object] = {"ok": False, "text": ""}

    def on_partial(text: str) -> None:
        sys.stderr.write("\r\033[K" + text)
        sys.stderr.flush()

    def on_final(text: str) -> None:
        sys.stderr.write("\r\033[K")
        sys.stderr.flush()
        outcome["ok"] = True
        outcome["text"] = text
        done.set()

    def on_error(message: str) -> None:
        sys.stderr.write("\r\033[K")
        outcome["error"] = message
        done.set()

    def on_cancelled() -> None:
        outcome["cancelled"] = True
        done.set()

    file_path = args.file
    if file_path:
        session = VoiceSession(
            cfg,
            source="file",
            file_path=file_path,
            realtime=not args.fast,
            on_partial=on_partial,
            on_final=on_final,
            on_error=on_error,
            on_cancelled=on_cancelled,
        )
        session.start()
        if not done.wait(timeout=args.timeout):
            session.cancel()
            print("测试超时。", file=sys.stderr)
            return 1
        session.join(3)
    else:
        session = VoiceSession(
            cfg,
            source="mic",
            on_partial=on_partial,
            on_final=on_final,
            on_error=on_error,
            on_cancelled=on_cancelled,
        )
        session.start()
        seconds = args.seconds
        try:
            if seconds and seconds > 0:
                print(f"正在录音 {seconds} 秒，请说话...", file=sys.stderr)
                time.sleep(seconds)
                session.stop()
            else:
                print("正在录音，按 Ctrl+C 结束...", file=sys.stderr)
                while not done.wait(0.2):
                    pass
        except KeyboardInterrupt:
            session.cancel()
        if not done.wait(timeout=args.timeout):
            session.cancel()
            print("测试超时。", file=sys.stderr)
            return 1
        session.join(3)

    if outcome.get("error"):
        print(str(outcome["error"]), file=sys.stderr)
        return 1
    if outcome.get("cancelled"):
        print("已取消。", file=sys.stderr)
        return 1
    print(str(outcome.get("text", "")))
    return 0 if outcome.get("ok") else 1


async def _probe_audio(cfg: Config) -> tuple[bool, str]:
    capture = AudioCapture(cfg)
    try:
        capture.start(asyncio.get_running_loop())
        iterator = capture.chunks()
        data = await asyncio.wait_for(iterator.__anext__(), timeout=2.0)
        return True, f"收到 {len(data)} 字节音频（{capture.backend}）"
    except (AudioError, asyncio.TimeoutError, StopAsyncIteration) as exc:
        return False, str(exc) or "没有收到音频数据"
    finally:
        capture.close()


def cmd_doctor(_args) -> int:
    from .controller import engine_available, get_current_engine, list_engines
    from .hotkey import running_hotkey_pid
    from .runtime import control_socket_path, log_path, send_control
    from .shortcuts import session_is_x11

    ok = True
    print(f"rime-voice {__version__}")
    print(f"系统: {platform.platform()}")
    print(f"会话: {'X11' if session_is_x11() else 'Wayland/未知'}  ({os.environ.get('XDG_SESSION_TYPE', '未知')})")
    try:
        cfg = load_config(strict=True)
    except ConfigError as exc:
        print(f"[FAIL] 配置: {exc}")
        return 1
    print(f"配置文件: {config_path()}")
    if cfg.has_credentials():
        print(f"[OK] 凭据: {'API Key' if cfg.auth_mode == 'api_key' else 'AppID + AccessToken'} 已设置")
    else:
        print("[FAIL] 凭据: 尚未设置。请运行 rime-voice setup 或 rime-voice gui。")
        ok = False
    print(f"资源: {cfg.resource_id}")
    print(f"接口: {cfg.endpoint}")
    print(f"目标输入法引擎: {cfg.return_engine}")

    engines = list_engines()
    if ENGINE_NAME in engines:
        print(f"[OK] IBus 引擎: {ENGINE_NAME} 已注册")
    else:
        print(
            f"[FAIL] IBus 引擎: 未注册。请重启 IBus 或重新登录；"
            f"可运行 ibus restart 后重试。 (看到 {len(engines)} 个引擎)"
        )
        ok = False
    current = get_current_engine()
    print(f"当前 IBus 引擎: {current or '未知'}")
    status = send_control("status")
    if status:
        print(
            f"[OK] 引擎进程: pid={status.get('pid')} active={status.get('active')} "
            f"recording={status.get('recording')}"
        )
    else:
        print(f"[--] 引擎进程尚未运行（控制 socket: {control_socket_path()}）")
    print(f"日志: {log_path()}")

    tools = {name: bool(shutil.which(name)) for name in ("pw-record", "parecord", "arecord", "notify-send")}
    print("录音工具: " + ", ".join(f"{name}={'有' if present else '无'}" for name, present in tools.items()))
    audio_ok, audio_message = asyncio.run(_probe_audio(cfg))
    if audio_ok:
        print(f"[OK] 麦克风: {audio_message}")
    else:
        print(f"[FAIL] 麦克风: {audio_message}")
        ok = False

    print(f"切换式快捷键: {cfg.shortcut_toggle or '未设置'}")
    print(f"按住式快捷键: {cfg.shortcut_hold or '未设置'}")
    if running_hotkey_pid():
        print(f"[OK] 按住快捷键助手: pid={running_hotkey_pid()}")
    elif cfg.shortcut_hold and session_is_x11():
        print("[--] 按住快捷键助手未运行；运行 rime-voice shortcut install 可启动")
    print(f"引擎内按住键: {cfg.engine_hold_key or '未设置'}")
    print("完成。" if ok else "存在需要处理的问题。")
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="rime-voice", description="Ubuntu + Rime 语音输入（火山引擎豆包流式识别 2.0）")
    parser.add_argument("--version", action="version", version=f"rime-voice {__version__}")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("setup", help="终端交互配置")
    sub.add_parser("gui", help="图形配置界面")
    sub.add_parser("config", help="显示配置（密钥打码）")
    sub.add_parser("doctor", help="环境自检")
    sub.add_parser("engine", help="以 IBus 引擎模式运行（由 IBus 调用）")
    sub.add_parser("hotkey-daemon", help="以 X11 全局按住助手模式运行")
    sub.add_parser("toggle", help="切换语音输入（全局快捷键调用）")
    sub.add_parser("press", help="开始语音输入")
    sub.add_parser("release", help="结束语音输入")
    sub.add_parser("cancel", help="取消当前语音输入")

    shortcut = sub.add_parser("shortcut", help="安装/删除全局快捷键")
    shortcut.add_argument("action", choices=("install", "remove", "status"))
    shortcut.add_argument("--toggle", help="切换式快捷键，例如 <Super>v")
    shortcut.add_argument("--hold", help="按住式快捷键（X11），例如 <Super>c")
    shortcut.add_argument("--engine-key", help="语音引擎激活时的按住键，例如 F9")

    test = sub.add_parser("test", help="测试语音识别（麦克风或 WAV 文件）")
    test.add_argument("file", nargs="?", help="16kHz/16bit/单声道 WAV 文件")
    test.add_argument("--seconds", type=float, default=5.0, help="麦克风录音秒数，0 表示按 Ctrl+C 结束")
    test.add_argument("--fast", action="store_true", help="文件测试时不按实时速度发送")
    test.add_argument("--timeout", type=float, default=60.0, help="等待结果的最长时间")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 1
    handlers = {
        "setup": cmd_setup,
        "gui": cmd_gui,
        "config": cmd_config,
        "doctor": cmd_doctor,
        "engine": cmd_engine,
        "hotkey-daemon": cmd_hotkey,
        "toggle": cmd_toggle,
        "press": cmd_press,
        "release": cmd_release,
        "cancel": cmd_cancel,
        "shortcut": cmd_shortcut,
        "test": cmd_test,
    }
    handler = handlers.get(args.command)
    if handler is None:
        parser.print_help()
        return 1
    try:
        return int(handler(args) or 0)
    except ConfigError as exc:
        return _error(str(exc))
    except KeyboardInterrupt:
        print("已中断。", file=sys.stderr)
        return 130
