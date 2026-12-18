"""Validated mouse/keyboard actions for Casper desktop interaction."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Final

logger = logging.getLogger(__name__)

MAX_TEXT_CHARS: Final[int] = 2000
MAX_ACTIONS: Final[int] = 25
MAX_SCROLL_AMOUNT: Final[int] = 5000
MAX_DRAG_DURATION: Final[float] = 2.0
DEFAULT_MOVE_DURATION: Final[float] = 0.15
DEFAULT_DRAG_DURATION: Final[float] = 0.25
MIN_ACTION_DELAY: Final[float] = 0.05

ALLOWED_KEYS: Final[frozenset[str]] = frozenset(
    {
        "enter",
        "tab",
        "esc",
        "escape",
        "backspace",
        "delete",
        "space",
        "up",
        "down",
        "left",
        "right",
        "home",
        "end",
        "pageup",
        "pagedown",
        "ctrl",
        "shift",
        "alt",
        "win",
        "command",
        "f1",
        "f2",
        "f3",
        "f4",
        "f5",
        "f6",
        "f7",
        "f8",
        "f9",
        "f10",
        "f11",
        "f12",
    }
)

ALLOWED_HOTKEYS: Final[frozenset[tuple[str, ...]]] = frozenset(
    {
        ("ctrl", "a"),
        ("ctrl", "c"),
        ("ctrl", "v"),
        ("ctrl", "x"),
        ("ctrl", "z"),
        ("ctrl", "y"),
        ("ctrl", "s"),
        ("ctrl", "f"),
        ("ctrl", "n"),
        ("ctrl", "w"),
        ("ctrl", "p"),
        ("ctrl", "t"),
        ("ctrl", "shift", "t"),
        ("alt", "tab"),
        ("alt", "shift", "tab"),
        ("alt", "f4"),
        ("shift", "tab"),
        ("win", "a"),
        ("win", "d"),
        ("win", "e"),
        ("win", "r"),
        ("win", "i"),
        ("win", "n"),
        ("win", "t"),
        ("win", "l"),
        ("win", "left"),
        ("win", "right"),
        ("ctrl", "shift", "esc"),
    }
)

MODIFIER_ORDER: Final[dict[str, int]] = {
    "ctrl": 0,
    "alt": 1,
    "shift": 2,
    "win": 3,
}

SENSITIVE_TEXT_MARKERS: Final[tuple[str, ...]] = (
    "password",
    "passcode",
    "pin",
    "api key",
    "apikey",
    "secret",
    "token",
    "credit card",
    "card number",
    "cvv",
    "ssn",
)

SENSITIVE_REQUEST_MARKERS: Final[tuple[str, ...]] = (
    "send message",
    "send this",
    "send it",
    "envoyer",
    "sifet",
    "delete",
    "supprim",
    "mse7",
    "msah",
    "buy",
    "purchase",
    "checkout",
    "payer",
    "achri",
    "submit",
    "confirm payment",
    "security setting",
    "parametre de securite",
    "password",
    "mot de passe",
    "api key",
    "secret",
    "close active window",
    "close window",
    "close tab",
    "alt+f4",
    "win+l",
    "lock computer",
    "lock screen",
    "clear clipboard",
    "effacer le presse-papiers",
)


class DesktopActionError(RuntimeError):
    """Raised when a desktop action is invalid or cannot be completed."""


class DesktopStoppedError(DesktopActionError):
    """Raised when the user stops execution."""


@dataclass(frozen=True, slots=True)
class DesktopAction:
    """A single validated desktop action."""

    type: str
    x: int | None = None
    y: int | None = None
    x2: int | None = None
    y2: int | None = None
    button: str = "left"
    amount: int = 0
    text: str = ""
    key: str = ""
    keys: tuple[str, ...] = ()
    duration: float = 0.0
    target_description: str = ""
    coordinate_space: str = "physical_desktop"
    requires_confirmation: bool = False
    skip_visual_verification: bool = False
    trusted_local: bool = False
    requires_focus: bool = True
    verification: str = ""
    operation: str = ""
    value: str = ""
    skip_history: bool = False

    def summary(self) -> str:
        if self.type == "move":
            return f"Move mouse to ({self.x}, {self.y})"
        if self.type == "click":
            return f"Click {self.button} at ({self.x}, {self.y})"
        if self.type == "double_click":
            return f"Double-click at ({self.x}, {self.y})"
        if self.type == "right_click":
            return f"Right-click at ({self.x}, {self.y})"
        if self.type == "scroll":
            direction = "up" if (self.amount or 0) > 0 else "down"
            return f"Scroll {direction} ({abs(self.amount or 0)})"
        if self.type == "drag":
            return f"Drag from ({self.x}, {self.y}) to ({self.x2}, {self.y2})"
        if self.type == "type_text":
            preview = self.text[:40] + ("..." if len(self.text) > 40 else "")
            return f"Type text: {preview!r}"
        if self.type == "press_key":
            return f"Press key: {self.key}"
        if self.type == "hotkey":
            return f"Press hotkey: {'+'.join(self.keys)}"
        if self.type in {
            "window_action",
            "clipboard_action",
            "volume_action",
            "brightness_action",
            "screenshot_action",
        }:
            return self.operation.replace("_", " ").title()
        if self.type == "wait":
            return f"Wait {int(self.duration * 1000)} ms"
        return f"Unknown action: {self.type}"


@dataclass
class ExecutionReport:
    """Result of a desktop action run."""

    completed_actions: int = 0
    stopped: bool = False
    messages: list[str] = field(default_factory=list)


class EmergencyStop:
    """Thread-safe stop flag checked between actions."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def stop(self) -> None:
        self._event.set()

    def clear(self) -> None:
        self._event.clear()

    def is_set(self) -> bool:
        return self._event.is_set()

    def raise_if_stopped(self) -> None:
        if self._event.is_set():
            raise DesktopStoppedError("Desktop actions stopped by the user.")


def _coerce_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DesktopActionError(f"{name} must be a number.")
    return int(value)


def _normalize_key(key: Any) -> str:
    if not isinstance(key, str):
        raise DesktopActionError("Key must be text.")
    clean = key.strip().lower()
    aliases = {
        "control": "ctrl",
        "ctl": "ctrl",
        "escape": "esc",
        "return": "enter",
        "del": "delete",
        "windows": "win",
        "meta": "win",
        "cmd": "win",
        "command": "win",
    }
    clean = aliases.get(clean, clean)
    if clean not in ALLOWED_KEYS and not (len(clean) == 1 and clean.isalnum()):
        raise DesktopActionError(f"Key is not allowed: {key!r}")
    return clean


def canonical_hotkey(keys: Any) -> tuple[str, ...]:
    """Normalize an allowlisted key combination without accepting arbitrary sequences."""

    if not isinstance(keys, (list, tuple)) or not keys or len(keys) > 3:
        raise DesktopActionError("Hotkey keys are missing or too long.")
    normalized = tuple(_normalize_key(key) for key in keys)
    modifiers = [key for key in normalized if key in MODIFIER_ORDER]
    non_modifiers = [key for key in normalized if key not in MODIFIER_ORDER]
    if len(modifiers) != len(set(modifiers)) or len(non_modifiers) != 1:
        raise DesktopActionError("Hotkey has duplicate modifiers or no final key.")
    ordered = tuple(sorted(modifiers, key=lambda key: MODIFIER_ORDER[key])) + tuple(
        non_modifiers
    )
    if ordered not in ALLOWED_HOTKEYS:
        raise DesktopActionError(f"Hotkey is not allowed: {'+'.join(ordered)}")
    return ordered


def screen_bounds() -> tuple[int, int, int, int]:
    """Return physical virtual-desktop bounds as (left, top, right, bottom)."""

    try:
        from .screen import physical_screen_bounds

        return physical_screen_bounds()
    except Exception:
        logger.debug("Physical screen bounds lookup failed", exc_info=True)

    try:
        import pyautogui

        width, height = pyautogui.size()
        return (0, 0, int(width), int(height))
    except Exception:
        return (-10000, -10000, 10000, 10000)


def _within_bounds(x: int, y: int) -> bool:
    left, top, right, bottom = screen_bounds()
    return left <= x < right and top <= y < bottom


def _looks_sensitive_text(text: str) -> bool:
    lowered = text.lower()
    return any(marker in lowered for marker in SENSITIVE_TEXT_MARKERS)


def request_needs_confirmation(text: str) -> bool:
    lowered = text.lower()
    return any(marker in lowered for marker in SENSITIVE_REQUEST_MARKERS)


def validate_action(payload: dict[str, Any], trusted: bool = False) -> DesktopAction:
    """Validate one action payload from a structured plan."""

    if not isinstance(payload, dict):
        raise DesktopActionError("Each action must be an object.")

    def apply_trust(action: DesktopAction) -> DesktopAction:
        if not trusted:
            return action
        return replace(
            action,
            trusted_local=True,
            requires_focus=bool(payload.get("requires_focus", True)),
            verification=str(payload.get("verification") or "").strip()[:100],
            skip_history=bool(payload.get("skip_history", False)),
            skip_visual_verification=bool(payload.get("skip_visual_verification", False)),
        )

    action_type = payload.get("type")
    if not isinstance(action_type, str):
        raise DesktopActionError("Action type is missing.")

    action_type = action_type.strip().lower()
    target_description = str(payload.get("target_description") or "").strip()[:200]
    coordinate_space = str(payload.get("coordinate_space") or "physical_desktop")
    if coordinate_space not in {"physical_desktop", "image_pixels_origin_top_left"}:
        raise DesktopActionError("Coordinate space is not supported.")
    if coordinate_space != "physical_desktop" and action_type in {
        "move",
        "click",
        "double_click",
        "right_click",
        "drag",
    }:
        raise DesktopActionError("Pointer coordinates must be mapped to the physical desktop.")

    if action_type in {"move", "click", "double_click", "right_click"}:
        x = _coerce_int(payload.get("x"), "x")
        y = _coerce_int(payload.get("y"), "y")
        if not _within_bounds(x, y):
            raise DesktopActionError(f"Coordinates are outside the screen: ({x}, {y}).")
        button = str(payload.get("button") or "left").lower()
        if button not in {"left", "right", "middle"}:
            raise DesktopActionError("Click button is not allowed.")
        return apply_trust(
            DesktopAction(
                type=action_type,
                x=x,
                y=y,
                button=button,
                target_description=target_description,
                coordinate_space=coordinate_space,
            )
        )

    if action_type == "scroll":
        amount = _coerce_int(payload.get("amount"), "amount")
        if amount == 0 or abs(amount) > MAX_SCROLL_AMOUNT:
            raise DesktopActionError("Scroll amount is missing or too large.")
        return apply_trust(DesktopAction(type="scroll", amount=amount))

    if action_type == "drag":
        x = _coerce_int(payload.get("x1", payload.get("x")), "x1")
        y = _coerce_int(payload.get("y1", payload.get("y")), "y1")
        x2 = _coerce_int(payload.get("x2"), "x2")
        y2 = _coerce_int(payload.get("y2"), "y2")
        for px, py, name in ((x, y, "start"), (x2, y2, "end")):
            if not _within_bounds(px, py):
                raise DesktopActionError(f"Drag {name} is outside the screen: ({px}, {py}).")
        duration = float(payload.get("duration") or DEFAULT_DRAG_DURATION)
        if duration < 0 or duration > MAX_DRAG_DURATION:
            raise DesktopActionError("Drag duration is not allowed.")
        return apply_trust(
            DesktopAction(
                type="drag",
                x=x,
                y=y,
                x2=x2,
                y2=y2,
                duration=duration,
                target_description=target_description,
                coordinate_space=coordinate_space,
            )
        )

    if action_type == "type_text":
        text = payload.get("text")
        if not isinstance(text, str) or not text:
            raise DesktopActionError("Text to type is missing.")
        if len(text) > MAX_TEXT_CHARS:
            raise DesktopActionError("Text to type is too long.")
        if _looks_sensitive_text(text):
            raise DesktopActionError("Typing passwords, API keys, or secrets is not allowed.")
        return apply_trust(
            DesktopAction(
                type="type_text",
                text=text,
                target_description=target_description,
                coordinate_space=coordinate_space,
            )
        )

    if action_type == "press_key":
        key = _normalize_key(payload.get("key"))
        return apply_trust(DesktopAction(type="press_key", key=key))

    if action_type == "hotkey":
        normalized = canonical_hotkey(payload.get("keys"))
        return apply_trust(DesktopAction(type="hotkey", keys=normalized))

    if action_type in {
        "window_action",
        "clipboard_action",
        "volume_action",
        "brightness_action",
        "screenshot_action",
    }:
        if not trusted:
            raise DesktopActionError("Advanced Windows actions require a local trusted plan.")
        operation = str(payload.get("operation") or "").strip().lower()
        if not operation or len(operation) > 60:
            raise DesktopActionError("Windows operation is missing or too long.")
        value = str(payload.get("value") or "").strip()[:2000]
        return apply_trust(
            DesktopAction(
                type=action_type,
                operation=operation,
                value=value,
                target_description=target_description,
            )
        )

    if action_type == "wait":
        ms = _coerce_int(payload.get("ms", 250), "ms")
        if ms < 0 or ms > 5000:
            raise DesktopActionError("Wait duration is not allowed.")
        return apply_trust(DesktopAction(type="wait", duration=ms / 1000.0))

    raise DesktopActionError(f"Action type is not allowed: {action_type}")


def validate_plan_actions(
    payloads: list[Any], trusted: bool = False
) -> list[DesktopAction]:
    """Validate a list of action payloads."""

    if not isinstance(payloads, list):
        raise DesktopActionError("Actions must be a list.")
    if not payloads:
        raise DesktopActionError("No desktop actions were provided.")
    if len(payloads) > MAX_ACTIONS:
        raise DesktopActionError(f"Too many actions. Maximum is {MAX_ACTIONS}.")

    return [validate_action(item, trusted=trusted) for item in payloads]


def _pyautogui():
    import pyautogui

    pyautogui.FAILSAFE = True
    pyautogui.PAUSE = 0.05
    return pyautogui


def execute_action(
    action: DesktopAction, stop: EmergencyStop | None = None
) -> str | None:
    """Execute one validated action. Never call with unvalidated data."""

    if stop is not None:
        stop.raise_if_stopped()

    gui = _pyautogui()

    if action.type == "move":
        gui.moveTo(action.x, action.y, duration=DEFAULT_MOVE_DURATION)
    elif action.type == "click":
        gui.click(x=action.x, y=action.y, button=action.button)
    elif action.type == "double_click":
        gui.doubleClick(x=action.x, y=action.y)
    elif action.type == "right_click":
        gui.rightClick(x=action.x, y=action.y)
    elif action.type == "scroll":
        gui.scroll(int(action.amount))
    elif action.type == "drag":
        gui.moveTo(action.x, action.y, duration=DEFAULT_MOVE_DURATION)
        gui.dragTo(action.x2, action.y2, duration=action.duration or DEFAULT_DRAG_DURATION)
    elif action.type == "type_text":
        gui.write(action.text, interval=0.01)
    elif action.type == "press_key":
        gui.press(action.key)
    elif action.type == "hotkey":
        gui.hotkey(*action.keys)
    elif action.type in {
        "window_action",
        "clipboard_action",
        "volume_action",
        "brightness_action",
        "screenshot_action",
    }:
        from .windows_control import execute_windows_action

        message = execute_windows_action(action)
        if message:
            return message
    elif action.type == "wait":
        time.sleep(action.duration)
    else:
        raise DesktopActionError(f"Unsupported action: {action.type}")

    if action.type != "wait":
        time.sleep(MIN_ACTION_DELAY)


def execute_actions(
    actions: list[DesktopAction],
    stop: EmergencyStop | None = None,
    observer: Callable[[int, DesktopAction], None] | None = None,
) -> ExecutionReport:
    """Execute validated actions in order with stop checks."""

    report = ExecutionReport()
    for index, action in enumerate(actions, start=1):
        if stop is not None:
            stop.raise_if_stopped()
        if observer is not None:
            observer(index, action)
        execute_action(action, stop=stop)
        report.completed_actions += 1
        report.messages.append(action.summary())
    return report
