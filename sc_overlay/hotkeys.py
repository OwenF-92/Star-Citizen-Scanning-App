"""Passive global hotkeys.

pynput only observes keys here: nothing is blocked, changed or sent, so the
game receives every key press as usual.
"""
from __future__ import annotations

import ctypes
import logging
import sys
from typing import Callable

from pynput import keyboard

log = logging.getLogger(__name__)

_MODIFIERS = {
    keyboard.Key.alt: "alt", keyboard.Key.alt_l: "alt",
    keyboard.Key.alt_r: "alt", keyboard.Key.alt_gr: "alt",
    keyboard.Key.ctrl: "ctrl", keyboard.Key.ctrl_l: "ctrl",
    keyboard.Key.ctrl_r: "ctrl",
    keyboard.Key.shift: "shift", keyboard.Key.shift_l: "shift",
    keyboard.Key.shift_r: "shift",
}


def foreground_window_title() -> str:
    """Title of the active window (asks Windows only, not the game process)."""
    if sys.platform != "win32":
        return ""
    user32 = ctypes.windll.user32
    user32.GetForegroundWindow.restype = ctypes.c_void_p
    hwnd = ctypes.c_void_p(user32.GetForegroundWindow())
    buffer = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(hwnd, buffer, len(buffer))
    return buffer.value


class HotkeyListener:
    """Calls back on: toggle key released, Alt + toggle key, Ctrl+Shift+C.

    Callbacks run on pynput's thread and must return quickly.
    """

    def __init__(self, toggle_key: str, on_toggle: Callable[[], None],
                 on_force_off: Callable[[], None], on_calibrate: Callable[[], None],
                 toggle_allowed: Callable[[], bool] = lambda: True) -> None:
        self._toggle_vk = ord(toggle_key.upper())
        self._on_toggle = on_toggle
        self._on_force_off = on_force_off
        self._on_calibrate = on_calibrate
        self._toggle_allowed = toggle_allowed
        self._held: set = set()                 # modifier keys currently down
        self._pending: Callable | None = None   # action for the next key-up
        self._c_down = False
        self._listener: keyboard.Listener | None = None

    def start(self) -> None:
        self._listener = keyboard.Listener(on_press=self._press, on_release=self._release)
        self._listener.daemon = True
        self._listener.start()

    def stop(self) -> None:
        if self._listener:
            self._listener.stop()

    # -- internals ---------------------------------------------------------
    @staticmethod
    def _vk(key) -> int | None:
        """Virtual-key code. Reliable even when Ctrl or Alt changes the character."""
        char = getattr(key, "char", None)
        if sys.platform != "win32" and char and char.isalnum():
            return ord(char.upper())
        return getattr(key, "vk", None)

    def _modifiers(self) -> set[str]:
        return {_MODIFIERS[k] for k in self._held}

    def _press(self, key) -> None:
        if key in _MODIFIERS:
            self._held.add(key)
            return
        vk, mods = self._vk(key), self._modifiers()
        if vk == self._toggle_vk:
            # Decide on the first key-down, so letting go of Alt before V still
            # counts as Alt+V. Auto-repeat while holding the key is ignored.
            if self._pending is None:
                self._pending = self._on_force_off if "alt" in mods else self._on_toggle
        elif vk == ord("C") and not self._c_down:
            self._c_down = True
            if {"ctrl", "shift"} <= mods and "alt" not in mods:
                self._on_calibrate()

    def _release(self, key) -> None:
        if key in _MODIFIERS:
            self._held.discard(key)
            return
        vk = self._vk(key)
        if vk == ord("C"):
            self._c_down = False
        if vk == self._toggle_vk:
            action, self._pending = self._pending, None
            if action == self._on_force_off:
                action()
            elif action is not None and self._toggle_allowed():
                action()
