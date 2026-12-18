"""Windows foreground-window helpers for keyboard desktop actions."""

from __future__ import annotations

import ctypes
import logging
import time
from typing import Any

logger = logging.getLogger(__name__)

GW_HWNDNEXT = 2
SW_RESTORE = 9
DWMWA_CLOAKED = 14


def _user32() -> Any | None:
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return None
    return windll.user32


def _is_usable_window(handle: int) -> bool:
    user32 = _user32()
    if user32 is None or not handle:
        return False
    if not user32.IsWindowVisible(handle):
        return False
    try:
        if user32.GetWindowTextLengthW(handle) <= 0:
            return False
    except Exception:
        return False
    try:
        cloaked = ctypes.c_int(0)
        result = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            handle,
            DWMWA_CLOAKED,
            ctypes.byref(cloaked),
            ctypes.sizeof(cloaked),
        )
        if result == 0 and cloaked.value:
            return False
    except Exception:
        pass
    return True


def foreground_window() -> int | None:
    """Return the current foreground top-level window handle."""

    user32 = _user32()
    if user32 is None:
        return None
    try:
        handle = int(user32.GetForegroundWindow() or 0)
    except Exception:
        return None
    return handle or None


def previous_external_window(current_hwnd: int | None) -> int | None:
    """Return a plausible recently active top-level window below Casper."""

    user32 = _user32()
    if user32 is None or not current_hwnd:
        return None
    try:
        candidate = int(user32.GetWindow(current_hwnd, GW_HWNDNEXT) or 0)
        for _ in range(64):
            if not candidate:
                break
            if candidate != int(current_hwnd) and _is_usable_window(candidate):
                return candidate
            candidate = int(user32.GetWindow(candidate, GW_HWNDNEXT) or 0)
    except Exception:
        logger.debug("Could not find a previous external window", exc_info=True)
    return None


def focus_window(handle: int | None) -> bool:
    """Bring a known window to the foreground immediately before typing."""

    user32 = _user32()
    if user32 is None or not handle or not user32.IsWindow(handle):
        return False
    try:
        user32.ShowWindow(handle, SW_RESTORE)
        requested = bool(user32.SetForegroundWindow(handle))
        time.sleep(0.08)
        active = int(user32.GetForegroundWindow() or 0)
        return requested and active == int(handle)
    except Exception:
        logger.debug("Could not focus the target window", exc_info=True)
        return False
