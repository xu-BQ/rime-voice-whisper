"""Key name / shortcut parsing helpers."""

from __future__ import annotations

import ctypes
import ctypes.util
import re

_FALLBACK_KEYSYMS = {
    "Escape": 0xFF1B,
    "space": 0x0020,
    "Return": 0xFF0D,
    "Tab": 0xFF09,
    "BackSpace": 0xFF08,
    "Insert": 0xFF63,
    "Delete": 0xFFFF,
    "Home": 0xFF50,
    "End": 0xFF57,
    "Page_Up": 0xFF55,
    "Page_Down": 0xFF56,
    "Pause": 0xFF13,
    "Print": 0xFF61,
    "Menu": 0xFF67,
    "Left": 0xFF51,
    "Up": 0xFF52,
    "Right": 0xFF53,
    "Down": 0xFF54,
    "Super_L": 0xFFEB,
    "Super_R": 0xFFEC,
    "Control_L": 0xFFE3,
    "Control_R": 0xFFE4,
    "Alt_L": 0xFFE9,
    "Alt_R": 0xFFEA,
    "Shift_L": 0xFFE1,
    "Shift_R": 0xFFE2,
}
for _n in range(1, 13):
    _FALLBACK_KEYSYMS[f"F{_n}"] = 0xFFBE + (_n - 1)
for _c in "abcdefghijklmnopqrstuvwxyz":
    _FALLBACK_KEYSYMS[_c] = ord(_c)
for _c in "0123456789":
    _FALLBACK_KEYSYMS[_c] = ord(_c)

_x11 = None
_x11_tried = False


def _load_x11():
    global _x11, _x11_tried
    if _x11_tried:
        return _x11
    _x11_tried = True
    try:
        name = ctypes.util.find_library("X11") or "libX11.so.6"
        lib = ctypes.CDLL(name)
        lib.XStringToKeysym.argtypes = [ctypes.c_char_p]
        lib.XStringToKeysym.restype = ctypes.c_ulong
        lib.XKeysymToString.argtypes = [ctypes.c_ulong]
        lib.XKeysymToString.restype = ctypes.c_char_p
        _x11 = lib
    except OSError:
        _x11 = None
    return _x11


def keysym_from_name(name: str) -> int:
    name = name.strip()
    if not name:
        raise ValueError("按键名为空")
    if name in _FALLBACK_KEYSYMS:
        return _FALLBACK_KEYSYMS[name]
    if len(name) == 1:
        lower = name.lower()
        if lower in _FALLBACK_KEYSYMS:
            return _FALLBACK_KEYSYMS[lower]
    lib = _load_x11()
    if lib is not None:
        value = int(lib.XStringToKeysym(name.encode("utf-8")))
        if value:
            return value
    # Try a case-insensitive match against the fallback table.
    for key, value in _FALLBACK_KEYSYMS.items():
        if key.lower() == name.lower():
            return value
    raise ValueError(f"不认识的按键名: {name}")


_MODIFIER_ALIASES = {
    "shift": "shift",
    "ctrl": "control",
    "control": "control",
    "alt": "alt",
    "super": "super",
    "win": "super",
    "meta": "super",
    "mod4": "super",
    "mod1": "mod1",
    "mod2": "mod2",
    "mod3": "mod3",
    "mod5": "mod5",
}


def parse_shortcut(shortcut: str) -> tuple[list[str], str]:
    """Parse '<Super>v', 'Ctrl+Alt+v', '<Control><Alt>v', etc.

    Returns (modifier names, key name).
    """
    text = shortcut.strip()
    if not text:
        raise ValueError("快捷键为空")
    angle = re.findall(r"<([^>]+)>", text)
    remainder = re.sub(r"<[^>]+>", "", text)
    remainder = remainder.lstrip("+") if angle else remainder
    parts = [p.strip() for p in remainder.split("+") if p.strip()]
    if angle:
        modifiers = angle
        if not parts:
            raise ValueError(f"快捷键缺少主键: {shortcut}")
        key = parts[-1]
    else:
        if not parts:
            raise ValueError(f"快捷键缺少主键: {shortcut}")
        key = parts[-1]
        modifiers = parts[:-1]
    if not key:
        raise ValueError(f"快捷键缺少主键: {shortcut}")
    normalized: list[str] = []
    for mod in modifiers:
        low = mod.strip().lower()
        alias = _MODIFIER_ALIASES.get(low)
        if alias is None:
            raise ValueError(f"不认识的修饰键: {mod}")
        if alias not in normalized:
            normalized.append(alias)
    # validates the key name early
    keysym_from_name(key)
    return normalized, key


_DISPLAY_MODIFIER = {
    "shift": "Shift",
    "control": "Control",
    "alt": "Alt",
    "super": "Super",
    "mod1": "Mod1",
    "mod2": "Mod2",
    "mod3": "Mod3",
    "mod5": "Mod5",
}
_MODIFIER_ORDER = ["shift", "control", "alt", "super", "mod1", "mod2", "mod3", "mod5"]


def normalize_shortcut(shortcut: str) -> str:
    """Normalize to the GNOME/gsettings form, e.g. <Super>v."""
    modifiers, key = parse_shortcut(shortcut)
    if len(key) == 1:
        if key.isalpha():
            key = key.lower()
    ordered = [m for m in _MODIFIER_ORDER if m in modifiers]
    prefix = "".join(f"<{_DISPLAY_MODIFIER[m]}>" for m in ordered)
    return prefix + key
