"""Deterministic local mappings for Windows shortcuts and system controls."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

from .desktop import canonical_hotkey

_EXPLICIT_SHORTCUT_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<![\w+])(?:press\s+|hit\s+|send\s+|hotkey\s+)?"
    r"(?P<combo>[a-z0-9]+(?:\s*\+\s*[a-z0-9]+){1,2})"
    r"(?![\w+])",
    re.IGNORECASE,
)

_ALIASES: Final[dict[str, str]] = {
    "control": "ctrl",
    "ctl": "ctrl",
    "windows": "win",
    "win": "win",
    "meta": "win",
    "cmd": "win",
    "command": "win",
    "escape": "esc",
}


@dataclass(frozen=True, slots=True)
class WindowsIntent:
    """A local, validated Windows control intent."""

    id: str
    summary: str
    keys: tuple[str, ...] = ()
    operation: str = ""
    value: str = ""
    requires_focus: bool = False
    verification: str = ""
    confirmation_reason: str = ""
    skip_history: bool = False


def _hotkey_intent(
    intent_id: str,
    summary: str,
    keys: tuple[str, ...],
    *,
    requires_focus: bool = False,
    verification: str = "",
    confirmation_reason: str = "",
) -> WindowsIntent:
    return WindowsIntent(
        id=intent_id,
        summary=summary,
        keys=canonical_hotkey(keys),
        requires_focus=requires_focus,
        verification=verification,
        confirmation_reason=confirmation_reason,
    )


def _operation_intent(
    intent_id: str,
    summary: str,
    operation: str,
    *,
    value: str = "",
    verification: str = "",
    confirmation_reason: str = "",
    skip_history: bool = False,
    requires_focus: bool = False,
) -> WindowsIntent:
    return WindowsIntent(
        id=intent_id,
        summary=summary,
        operation=operation,
        value=value,
        verification=verification,
        confirmation_reason=confirmation_reason,
        skip_history=skip_history,
        requires_focus=requires_focus,
    )


_HOTKEY_INTENTS: Final[dict[tuple[str, ...], WindowsIntent]] = {
    ("ctrl", "a"): _hotkey_intent(
        "select_all", "Selected all text in the focused window.", ("ctrl", "a"), requires_focus=True
    ),
    ("ctrl", "c"): _hotkey_intent(
        "copy", "Copied the selection.", ("ctrl", "c"), requires_focus=True
    ),
    ("ctrl", "v"): _hotkey_intent(
        "paste", "Pasted from the clipboard.", ("ctrl", "v"), requires_focus=True
    ),
    ("ctrl", "x"): _hotkey_intent(
        "cut", "Cut the selection.", ("ctrl", "x"), requires_focus=True
    ),
    ("ctrl", "z"): _hotkey_intent(
        "undo", "Undid the last action.", ("ctrl", "z"), requires_focus=True
    ),
    ("ctrl", "y"): _hotkey_intent(
        "redo", "Redid the last action.", ("ctrl", "y"), requires_focus=True
    ),
    ("ctrl", "s"): _hotkey_intent(
        "save", "Sent the save shortcut.", ("ctrl", "s"), requires_focus=True
    ),
    ("ctrl", "f"): _hotkey_intent(
        "find", "Opened Find in the focused window.", ("ctrl", "f"), requires_focus=True
    ),
    ("ctrl", "n"): _hotkey_intent(
        "new", "Sent the New shortcut.", ("ctrl", "n"), requires_focus=True
    ),
    ("ctrl", "w"): _hotkey_intent(
        "close_tab",
        "Sent the close tab shortcut.",
        ("ctrl", "w"),
        requires_focus=True,
        confirmation_reason="This may close a tab or window and lose unsaved work.",
    ),
    ("ctrl", "p"): _hotkey_intent(
        "print", "Sent the print shortcut.", ("ctrl", "p"), requires_focus=True
    ),
    ("ctrl", "t"): _hotkey_intent(
        "new_browser_tab", "Opened a new browser tab.", ("ctrl", "t"), requires_focus=True
    ),
    ("ctrl", "shift", "t"): _hotkey_intent(
        "reopen_tab", "Reopened the last closed browser tab.", ("ctrl", "shift", "t"), requires_focus=True
    ),
    ("alt", "tab"): _hotkey_intent(
        "switch_window", "Switched to the next open window.", ("alt", "tab"), verification="window_switch"
    ),
    ("alt", "shift", "tab"): _hotkey_intent(
        "previous_window", "Switched to the previous open window.", ("alt", "shift", "tab"), verification="window_switch"
    ),
    ("alt", "f4"): _hotkey_intent(
        "close_active_window",
        "Closed the active window.",
        ("alt", "f4"),
        requires_focus=True,
        confirmation_reason="Closing the active window may discard unsaved work.",
    ),
    ("win", "a"): _hotkey_intent(
        "quick_settings", "Opened Quick Settings.", ("win", "a"), verification="quick_settings"
    ),
    ("win", "d"): _hotkey_intent(
        "show_desktop", "Showed the desktop.", ("win", "d"), verification="show_desktop"
    ),
    ("win", "e"): _hotkey_intent(
        "file_explorer", "Opened File Explorer.", ("win", "e"), verification="file_explorer"
    ),
    ("win", "r"): _hotkey_intent(
        "run_dialog", "Opened the Run dialog.", ("win", "r"), verification="run_dialog"
    ),
    ("win", "i"): _hotkey_intent(
        "settings", "Opened Windows Settings.", ("win", "i"), verification="settings"
    ),
    ("win", "n"): _hotkey_intent(
        "notification_center", "Opened Notification Center.", ("win", "n"), verification="notification_center"
    ),
    ("win", "t"): _hotkey_intent(
        "task_view", "Opened Task View.", ("win", "t"), verification="task_view"
    ),
    ("win", "l"): _hotkey_intent(
        "lock_computer",
        "Locked the computer.",
        ("win", "l"),
        confirmation_reason="Locking the computer will end this interactive session.",
    ),
    ("win", "left"): _hotkey_intent(
        "snap_left", "Snapped the active window left.", ("win", "left"), verification="snap_left"
    ),
    ("win", "right"): _hotkey_intent(
        "snap_right", "Snapped the active window right.", ("win", "right"), verification="snap_right"
    ),
}


def _explicit_shortcut(message: str) -> WindowsIntent | None:
    match = _EXPLICIT_SHORTCUT_RE.search(message)
    if match is None:
        return None
    parts = [part.strip().lower() for part in match.group("combo").split("+")]
    normalized = tuple(_ALIASES.get(part, part) for part in parts if part)
    if not any(part in {"ctrl", "alt", "shift", "win"} for part in normalized):
        return None
    try:
        keys = canonical_hotkey(normalized)
    except Exception:
        return None
    return _HOTKEY_INTENTS.get(keys)


def _natural_language_intent(message: str) -> WindowsIntent | None:
    lowered = message.lower().strip()

    patterns: tuple[tuple[str, WindowsIntent], ...] = (
        (r"\b(?:select all|select everything)\b", _HOTKEY_INTENTS[("ctrl", "a")]),
        (r"\bcopy(?: selected text| the selection| selection)?\b", _HOTKEY_INTENTS[("ctrl", "c")]),
        (r"\bpaste\b", _HOTKEY_INTENTS[("ctrl", "v")]),
        (r"\bcut(?: the selection| selection)?\b", _HOTKEY_INTENTS[("ctrl", "x")]),
        (r"\bundo\b", _HOTKEY_INTENTS[("ctrl", "z")]),
        (r"\bredo\b", _HOTKEY_INTENTS[("ctrl", "y")]),
        (r"\bsave\b", _HOTKEY_INTENTS[("ctrl", "s")]),
        (r"\bfind\b", _HOTKEY_INTENTS[("ctrl", "f")]),
        (r"\bnew (?:document|window|file)\b", _HOTKEY_INTENTS[("ctrl", "n")]),
        (r"\bprint\b", _HOTKEY_INTENTS[("ctrl", "p")]),
        (r"\bnew browser tab\b", _HOTKEY_INTENTS[("ctrl", "t")]),
        (r"\breopen (?:closed|last closed) (?:browser )?tab\b", _HOTKEY_INTENTS[("ctrl", "shift", "t")]),
        (r"\bclose (?:the )?(?:browser )?tab\b", _HOTKEY_INTENTS[("ctrl", "w")]),
        (r"\balt\s*\+\s*f4\b", _HOTKEY_INTENTS[("alt", "f4")]),
        (r"\bclose (?:the )?active window\b", _HOTKEY_INTENTS[("alt", "f4")]),
        (r"\bprevious window\b|\bswitch to the previous window\b", _HOTKEY_INTENTS[("alt", "shift", "tab")]),
        (r"\balternate tab\b|\balt tab\b|\bswitch (?:between )?(?:open )?windows?\b|\bnext window\b", _HOTKEY_INTENTS[("alt", "tab")]),
        (r"\bquick settings\b", _HOTKEY_INTENTS[("win", "a")]),
        (r"\bshow (?:the )?desktop\b", _HOTKEY_INTENTS[("win", "d")]),
        (r"\bfile explorer\b|\bopen explorer\b", _HOTKEY_INTENTS[("win", "e")]),
        (r"\b(?:open )?run dialog\b|\bopen run\b", _HOTKEY_INTENTS[("win", "r")]),
        (r"\bwindows settings\b|\bopen settings\b", _HOTKEY_INTENTS[("win", "i")]),
        (r"\bnotification center\b|\bshow notifications\b", _HOTKEY_INTENTS[("win", "n")]),
        (r"\btask view\b|\bshow open windows\b", _HOTKEY_INTENTS[("win", "t")]),
        (r"\block (?:the )?(?:computer|screen|device)\b", _HOTKEY_INTENTS[("win", "l")]),
        (r"\bsnap (?:the )?(?:active )?window (?:to the )?left\b", _HOTKEY_INTENTS[("win", "left")]),
        (r"\bsnap (?:the )?(?:active )?window (?:to the )?right\b", _HOTKEY_INTENTS[("win", "right")]),
        (r"\bopen (?:the )?start menu\b", _operation_intent("start_menu", "Opened the Start menu.", "start_menu", verification="start_menu")),
        (r"\bminimize (?:the )?(?:active )?window\b", _operation_intent("minimize_window", "Minimized the active window.", "minimize_window", verification="minimize_window")),
        (r"\bmaximize (?:the )?(?:active )?window\b", _operation_intent("maximize_window", "Maximized the active window.", "maximize_window", verification="maximize_window")),
        (r"\brestore (?:the )?(?:active )?window\b", _operation_intent("restore_window", "Restored the active window.", "restore_window", verification="restore_window")),
        (r"\bclear (?:the )?clipboard\b|\beffacer le presse-papiers\b", _operation_intent("clear_clipboard", "Cleared the clipboard.", "clear_clipboard", confirmation_reason="Clearing the clipboard cannot be undone.")),
        (r"\bread (?:the )?clipboard\b|\bwhat(?:'s| is) (?:on|in) (?:the )?clipboard\b|\bshow clipboard text\b", _operation_intent("read_clipboard", "Read the clipboard text.", "read_clipboard", skip_history=True)),
        (r"\bvolume up\b|\bincrease volume\b", _operation_intent("volume_up", "Increased the volume.", "volume_up")),
        (r"\bvolume down\b|\bdecrease volume\b", _operation_intent("volume_down", "Decreased the volume.", "volume_down")),
        (r"\bmute\b", _operation_intent("mute", "Muted the volume.", "mute")),
        (r"\bunmute\b", _operation_intent("unmute", "Unmuted the volume.", "unmute")),
        (r"\bincrease brightness\b|\bbrightness up\b", _operation_intent("brightness_up", "Increased the brightness.", "brightness_up")),
        (r"\bdecrease brightness\b|\bbrightness down\b", _operation_intent("brightness_down", "Decreased the brightness.", "brightness_down")),
    )

    for pattern, intent in patterns:
        if re.search(pattern, lowered):
            return intent

    percent_match = re.search(
        r"\b(?:set|change)\s+(?:the\s+)?(?:volume|brightness)\s+(?:to\s+)?(\d{1,3})\s*%?",
        lowered,
    )
    if percent_match:
        value = percent_match.group(1)
        if "brightness" in lowered:
            return _operation_intent("set_brightness", f"Requested {value}% brightness.", "set_brightness", value=value)
        return _operation_intent("set_volume", f"Requested {value}% volume.", "set_volume", value=value)

    region_match = re.search(
        r"\b(?:capture|screenshot|take screenshot of)\s+(?:region|area)?\s*"
        r"\(?(-?\d+)\s*,\s*(-?\d+)\s*,\s*(-?\d+)\s*,\s*(-?\d+)\)?",
        lowered,
    )
    if region_match:
        left, top, width, height = (int(part) for part in region_match.groups())
        return _operation_intent(
            "capture_region",
            f"Captured region ({left}, {top}, {width}x{height}).",
            "capture_region",
            value=f"{left},{top},{width},{height}",
        )

    if re.search(r"\b(?:take|capture)\s+(?:a\s+)?screenshot\b|\bscreenshot now\b", lowered):
        return _operation_intent("screenshot", "Captured a screenshot in memory.", "screenshot")

    return None


def parse_windows_intent(message: str) -> WindowsIntent | None:
    """Parse a deterministic Windows control command without using Gemini."""

    if not message or not message.strip():
        return None
    explicit = _explicit_shortcut(message)
    if explicit is not None:
        return explicit
    return _natural_language_intent(message)
