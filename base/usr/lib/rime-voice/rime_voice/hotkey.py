"""X11 global hold-to-talk helper (ctypes + libX11, no extra dependencies)."""

from __future__ import annotations

import ctypes
import ctypes.util
import logging
import os
import queue
import select
import signal
import sys
import threading
import time

from .config import Config, load_config
from .controller import notify, start_voice, stop_voice
from .keys import keysym_from_name, parse_shortcut
from .runtime import runtime_dir

logger = logging.getLogger("rime_voice.hotkey")

KEY_PRESS = 2
KEY_RELEASE = 3
KEY_PRESS_MASK = 1 << 0
KEY_RELEASE_MASK = 1 << 1
GRAB_MODE_ASYNC = 1
LOCK_MASK = 1 << 1
MOD2_MASK = 1 << 4
MODIFIER_MASKS = {
    "shift": 1 << 0,
    "control": 1 << 2,
    "alt": 1 << 3,
    "super": 1 << 6,
    "mod1": 1 << 3,
    "mod2": 1 << 4,
    "mod3": 1 << 5,
    "mod5": 1 << 7,
}

_x11 = None
_last_error = 0
_error_handler = None


class XKeyEvent(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("serial", ctypes.c_ulong),
        ("send_event", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("window", ctypes.c_ulong),
        ("root", ctypes.c_ulong),
        ("subwindow", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("x", ctypes.c_int),
        ("y", ctypes.c_int),
        ("x_root", ctypes.c_int),
        ("y_root", ctypes.c_int),
        ("state", ctypes.c_uint),
        ("keycode", ctypes.c_uint),
        ("same_screen", ctypes.c_int),
    ]


class XEvent(ctypes.Union):
    _fields_ = [("type", ctypes.c_int), ("xkey", XKeyEvent), ("pad", ctypes.c_long * 24)]


class XModifierKeymap(ctypes.Structure):
    _fields_ = [
        ("max_keypermod", ctypes.c_int),
        ("modifiermap", ctypes.POINTER(ctypes.c_ubyte)),
    ]


def _load_x11():
    global _x11, _error_handler
    if _x11 is not None:
        return _x11
    name = ctypes.util.find_library("X11") or "libX11.so.6"
    lib = ctypes.CDLL(name)

    lib.XOpenDisplay.argtypes = [ctypes.c_char_p]
    lib.XOpenDisplay.restype = ctypes.c_void_p
    lib.XCloseDisplay.argtypes = [ctypes.c_void_p]
    lib.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
    lib.XDefaultRootWindow.restype = ctypes.c_ulong
    lib.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    lib.XKeysymToKeycode.restype = ctypes.c_ubyte
    lib.XGrabKey.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_uint,
        ctypes.c_ulong,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
    ]
    lib.XUngrabKey.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_uint, ctypes.c_ulong]
    lib.XSelectInput.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_long]
    lib.XNextEvent.argtypes = [ctypes.c_void_p, ctypes.POINTER(XEvent)]
    lib.XPeekEvent.argtypes = [ctypes.c_void_p, ctypes.POINTER(XEvent)]
    lib.XPending.argtypes = [ctypes.c_void_p]
    lib.XPending.restype = ctypes.c_int
    lib.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.XConnectionNumber.argtypes = [ctypes.c_void_p]
    lib.XConnectionNumber.restype = ctypes.c_int
    lib.XGetModifierMapping.argtypes = [ctypes.c_void_p]
    lib.XGetModifierMapping.restype = ctypes.POINTER(XModifierKeymap)
    lib.XFreeModifiermap.argtypes = [ctypes.POINTER(XModifierKeymap)]
    lib.XSetErrorHandler.restype = ctypes.c_void_p
    lib.XSetErrorHandler.argtypes = [ctypes.c_void_p]
    lib.XkbSetDetectableAutoRepeat.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_int),
    ]
    lib.XkbSetDetectableAutoRepeat.restype = ctypes.c_int

    def _handler(_display, _event):
        global _last_error
        _last_error = 1
        return 0

    error_cb = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)(_handler)
    lib.XSetErrorHandler(ctypes.cast(error_cb, ctypes.c_void_p))
    _error_handler = error_cb
    _x11 = lib
    return lib


def _modifier_mask(lib, display, root, modifier: str) -> int:
    if modifier.startswith("mod") and modifier[3:].isdigit():
        index = int(modifier[3:])
        if 1 <= index <= 5:
            return 1 << (index + 2)
    key_names = {
        "shift": ("Shift_L", "Shift_R"),
        "control": ("Control_L", "Control_R"),
        "alt": ("Alt_L", "Alt_R"),
        "super": ("Super_L", "Super_R"),
    }.get(modifier)
    if key_names:
        keycodes = {
            lib.XKeysymToKeycode(display, keysym_from_name(name)) for name in key_names
        }
        keycodes.discard(0)
        mods = lib.XGetModifierMapping(display)
        if mods:
            try:
                per = mods.contents.max_keypermod
                arr = mods.contents.modifiermap
                for index in range(8):
                    for slot in range(per):
                        if arr[index * per + slot] in keycodes:
                            return 1 << index
            finally:
                lib.XFreeModifiermap(mods)
    return MODIFIER_MASKS.get(modifier, 0)


def _grab_shortcut(lib, display, shortcut: str) -> tuple[int, int, int]:
    modifiers, key_name = parse_shortcut(shortcut)
    keysym = keysym_from_name(key_name)
    keycode = int(lib.XKeysymToKeycode(display, keysym))
    if keycode == 0:
        raise ValueError(f"无法把按键 {key_name} 映射为键盘码（可能当前键盘布局不支持）")
    root = lib.XDefaultRootWindow(display)
    mask = 0
    for modifier in modifiers:
        part = _modifier_mask(lib, display, root, modifier)
        if not part:
            raise ValueError(f"无法识别修饰键 {modifier}")
        mask |= part
    lib.XSelectInput(display, root, KEY_PRESS_MASK | KEY_RELEASE_MASK)
    for extra in (0, LOCK_MASK, MOD2_MASK, LOCK_MASK | MOD2_MASK):
        lib.XGrabKey(display, keycode, mask | extra, root, 0, GRAB_MODE_ASYNC, GRAB_MODE_ASYNC)
    lib.XSync(display, 0)
    return keycode, mask, root


class _HotkeyWorker(threading.Thread):
    def __init__(self, cfg: Config):
        super().__init__(daemon=True, name="rime-voice-hotkey-worker")
        self.cfg = cfg
        self.commands: queue.Queue[str] = queue.Queue()
        self._stop = threading.Event()

    def submit(self, command: str) -> None:
        self.commands.put(command)

    def run(self) -> None:
        while not self._stop.is_set():
            try:
                command = self.commands.get(timeout=0.5)
            except queue.Empty:
                continue
            if command == "start":
                ok, message = start_voice(self.cfg)
                if not ok:
                    logger.error("start voice failed: %s", message)
                    notify(message, urgency="critical")
            elif command == "stop":
                stop_voice()
        self._stop.set()


def _pid_file():
    return runtime_dir() / "hotkey.pid"


def _running_pid() -> int | None:
    try:
        pid = int(_pid_file().read_text().strip())
    except (OSError, ValueError):
        return None
    if pid <= 0:
        return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return None
    except PermissionError:
        return None
    return pid


def running_hotkey_pid() -> int | None:
    return _running_pid()


def stop_hotkey_daemon() -> None:
    pid = _running_pid()
    if pid is None:
        try:
            _pid_file().unlink()
        except OSError:
            pass
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return
    for _ in range(30):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    try:
        _pid_file().unlink()
    except OSError:
        pass


def run_hotkey_daemon(cfg: Config | None = None) -> int:
    try:
        from .engine import setup_logging

        setup_logging()
    except Exception:
        pass
    if os.environ.get("XDG_SESSION_TYPE", "").lower() != "x11" and not os.environ.get("DISPLAY"):
        logger.info("not an X11 session; hold-to-talk helper not started")
        return 0
    if not os.environ.get("DISPLAY"):
        logger.info("DISPLAY is not set; hold-to-talk helper not started")
        return 0

    existing = _running_pid()
    if existing is not None and existing != os.getpid():
        print(f"rime-voice hotkey daemon 已在运行 (pid {existing})")
        return 0

    cfg = cfg or load_config(strict=True)
    shortcut = (cfg.shortcut_hold or "").strip()
    if not shortcut:
        print("未配置按住快捷键，退出。")
        return 0

    lib = _load_x11()
    display = lib.XOpenDisplay(None)
    if not display:
        print("无法连接 X11 显示。", file=sys.stderr)
        return 1

    detect_supported = ctypes.c_int(0)
    try:
        lib.XkbSetDetectableAutoRepeat(display, 1, ctypes.byref(detect_supported))
    except Exception:
        detect_supported = ctypes.c_int(0)

    global _last_error
    try:
        keycode, mask, root = _grab_shortcut(lib, display, shortcut)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        lib.XCloseDisplay(display)
        return 1
    _last_error = 0
    lib.XSync(display, 0)
    if _last_error:
        message = f"全局快捷键 {shortcut} 被其他程序占用，请更换按住快捷键。"
        notify(message, urgency="critical")
        logger.error(message)
        lib.XCloseDisplay(display)
        return 1

    try:
        _pid_file().write_text(f"{os.getpid()}\n", encoding="utf-8")
    except OSError:
        pass

    stop_event = threading.Event()

    def _terminate(_signum, _frame):
        stop_event.set()

    signal.signal(signal.SIGTERM, _terminate)
    signal.signal(signal.SIGINT, _terminate)

    worker = _HotkeyWorker(cfg)
    worker.start()
    logger.info("hotkey helper listening on %s", shortcut)

    fd = lib.XConnectionNumber(display)
    pressed = False
    event = XEvent()
    try:
        while not stop_event.is_set():
            if lib.XPending(display) == 0:
                try:
                    readable, _, _ = select.select([fd], [], [], 0.5)
                except (OSError, ValueError):
                    break
                if not readable:
                    continue
            while lib.XPending(display) > 0 and not stop_event.is_set():
                lib.XNextEvent(display, ctypes.byref(event))
                if event.type not in (KEY_PRESS, KEY_RELEASE):
                    continue
                if int(event.xkey.keycode) != keycode:
                    continue
                if event.type == KEY_PRESS:
                    if not pressed:
                        pressed = True
                        worker.submit("start")
                else:
                    if not detect_supported.value:
                        peek = XEvent()
                        if lib.XPending(display) > 0:
                            lib.XPeekEvent(display, ctypes.byref(peek))
                            if (
                                peek.type == KEY_PRESS
                                and int(peek.xkey.time) == int(event.xkey.time)
                                and int(peek.xkey.keycode) == keycode
                            ):
                                # auto-repeat: keep the key logically pressed
                                continue
                    if pressed:
                        pressed = False
                        worker.submit("stop")
    finally:
        worker.submit("stop")
        try:
            for extra in (0, LOCK_MASK, MOD2_MASK, LOCK_MASK | MOD2_MASK):
                lib.XUngrabKey(display, keycode, mask | extra, root)
            lib.XSync(display, 0)
        except Exception:
            pass
        lib.XCloseDisplay(display)
        try:
            _pid_file().unlink()
        except OSError:
            pass
        logger.info("hotkey helper stopped")
    return 0
