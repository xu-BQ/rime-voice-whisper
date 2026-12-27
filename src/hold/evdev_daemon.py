#!/usr/bin/python3
"""Wayland-friendly hold-to-talk helper for rime-voice using evdev keyboard events."""

from __future__ import annotations

import errno
import glob
import logging
import os
import select
import struct
import sys
import time

sys.path.insert(0, "/usr/lib/rime-voice")

from rime_voice.config import load_config
from rime_voice.controller import cancel_voice, notify, start_voice, stop_voice
from rime_voice.engine import setup_logging

logger = logging.getLogger("rime_voice.hold")

EV_KEY = 1
KEY_LEFTALT = 56
KEY_F9 = 67
KEY_RIGHTALT = 100
KEY_F10 = 68
KEY_F8 = 66
KEY_SPACE = 57

KEY_NAMES = {
    "Alt_R": KEY_RIGHTALT,
    "Alt_L": KEY_LEFTALT,
    "F8": KEY_F8,
    "F9": KEY_F9,
    "F10": KEY_F10,
    "space": KEY_SPACE,
}

EVENT = struct.Struct("llHHi")


def target_keycode(name: str) -> int:
    name = (name or "Alt_R").strip()
    if name in KEY_NAMES:
        return KEY_NAMES[name]
    if len(name) == 1 and name.isalpha():
        # Linux input KEY_A=30 .. KEY_Z=44, KEY_Z=44 wraps; letters map sequentially
        ch = name.upper()
        if "A" <= ch <= "Z":
            return 30 + (ord(ch) - ord("A"))
    logger.warning("unsupported hold key %r, falling back to Alt_R", name)
    return KEY_RIGHTALT


class EvdevHoldDaemon:
    def __init__(self, keycode: int) -> None:
        self.keycode = keycode
        self.devices: dict[int, str] = {}
        self.pressed = False

    def _scan(self) -> None:
        for path in sorted(glob.glob("/dev/input/event*")):
            if path in self.devices.values():
                continue
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.ENOENT, errno.ENODEV, errno.EBUSY):
                    logger.debug("cannot open %s: %s", path, exc)
                continue
            self.devices[fd] = path
            logger.info("listening on %s", path)

    def _close(self, fd: int) -> None:
        path = self.devices.pop(fd, None)
        if path:
            logger.info("stopped listening on %s", path)
        try:
            os.close(fd)
        except OSError:
            pass

    def _handle(self, code: int, value: int) -> None:
        if code != self.keycode:
            return
        if value == 1:
            if not self.pressed:
                self.pressed = True
                logger.info("hold press")
                try:
                    cfg = load_config(strict=False)
                    ok, message = start_voice(cfg)
                    if not ok:
                        logger.warning("hold press failed: %s", message)
                        notify(message, urgency="critical")
                except Exception:
                    logger.exception("hold press error")
        elif value == 0:
            if self.pressed:
                self.pressed = False
                logger.info("hold release")
                try:
                    stop_voice()
                except Exception:
                    logger.exception("hold release error")

    def run(self) -> int:
        logger.info("evdev hold helper started (keycode=%d)", self.keycode)
        self._scan()
        last_scan = time.monotonic()
        while True:
            if time.monotonic() - last_scan > 2.0:
                self._scan()
                last_scan = time.monotonic()
            fds = list(self.devices)
            if not fds:
                time.sleep(0.5)
                continue
            try:
                readable, _, _ = select.select(fds, [], [], 0.5)
            except (OSError, ValueError):
                for fd in list(self.devices):
                    self._close(fd)
                continue
            for fd in readable:
                try:
                    data = os.read(fd, EVENT.size * 32)
                except BlockingIOError:
                    continue
                except OSError:
                    self._close(fd)
                    continue
                if not data:
                    self._close(fd)
                    continue
                for offset in range(0, len(data) - EVENT.size + 1, EVENT.size):
                    _sec, _usec, ev_type, code, value = EVENT.unpack_from(data, offset)
                    if ev_type == EV_KEY:
                        self._handle(code, value)


def main() -> int:
    setup_logging()
    try:
        cfg = load_config(strict=False)
        keycode = target_keycode(cfg.shortcut_hold or "Alt_R")
    except Exception:
        logger.exception("failed to load config")
        keycode = KEY_RIGHTALT
    try:
        return EvdevHoldDaemon(keycode).run()
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
