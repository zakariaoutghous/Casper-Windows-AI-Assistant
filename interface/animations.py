"""Animation helpers and visual state definitions for the Casper orb."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from math import pi
from typing import Final

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QColor


class OrbState(str, Enum):
    """Internal visual states used by the local interface."""

    IDLE = "idle"
    LISTENING = "listening"
    THINKING = "thinking"
    EXECUTING = "executing"
    SPEAKING = "speaking"


def parse_orb_state(value: OrbState | str) -> OrbState:
    """Convert a value into an ``OrbState`` or raise ``ValueError``."""

    if isinstance(value, OrbState):
        return value
    text = str(value).strip().lower()
    for state in OrbState:
        if text in {state.value, state.name.lower()}:
            return state
    raise ValueError(f"Unknown orb state: {value!r}")


@dataclass(frozen=True, slots=True)
class OrbTheme:
    """Colors and motion values used to paint one orb state."""

    inner: QColor
    mid: QColor
    outer: QColor
    accent: QColor
    ring: QColor
    glow: float
    core_scale: float
    spin_duration_ms: int
    pulse_speed: float
    pulse_amplitude: float


STATE_THEMES: Final[dict[OrbState, OrbTheme]] = {
    OrbState.IDLE: OrbTheme(
        inner=QColor("#EAFBFF"),
        mid=QColor("#67E8F9"),
        outer=QColor("#2563EB"),
        accent=QColor("#6366F1"),
        ring=QColor("#7DD3FC"),
        glow=0.42,
        core_scale=0.96,
        spin_duration_ms=18000,
        pulse_speed=0.8,
        pulse_amplitude=0.010,
    ),
    OrbState.LISTENING: OrbTheme(
        inner=QColor("#F2FDFF"),
        mid=QColor("#67E8F9"),
        outer=QColor("#0284C7"),
        accent=QColor("#3B82F6"),
        ring=QColor("#A5F3FC"),
        glow=0.64,
        core_scale=1.0,
        spin_duration_ms=9000,
        pulse_speed=1.8,
        pulse_amplitude=0.018,
    ),
    OrbState.THINKING: OrbTheme(
        inner=QColor("#F5F3FF"),
        mid=QColor("#C4B5FD"),
        outer=QColor("#4F46E5"),
        accent=QColor("#22D3EE"),
        ring=QColor("#DDD6FE"),
        glow=0.50,
        core_scale=0.93,
        spin_duration_ms=6500,
        pulse_speed=1.2,
        pulse_amplitude=0.012,
    ),
    OrbState.EXECUTING: OrbTheme(
        inner=QColor("#ECFEFF"),
        mid=QColor("#67E8F9"),
        outer=QColor("#0369A1"),
        accent=QColor("#38BDF8"),
        ring=QColor("#BAE6FD"),
        glow=0.56,
        core_scale=0.98,
        spin_duration_ms=4200,
        pulse_speed=2.4,
        pulse_amplitude=0.014,
    ),
    OrbState.SPEAKING: OrbTheme(
        inner=QColor("#F5F3FF"),
        mid=QColor("#A78BFA"),
        outer=QColor("#4F46E5"),
        accent=QColor("#22D3EE"),
        ring=QColor("#DDD6FE"),
        glow=0.58,
        core_scale=0.99,
        spin_duration_ms=9000,
        pulse_speed=1.7,
        pulse_amplitude=0.022,
    ),
}


STATE_LABELS: Final[dict[OrbState, str]] = {
    OrbState.IDLE: "Idle",
    OrbState.LISTENING: "Listening",
    OrbState.THINKING: "Thinking",
    OrbState.EXECUTING: "Executing",
    OrbState.SPEAKING: "Speaking",
}


def with_alpha(color: QColor, alpha: int) -> QColor:
    """Return a copy of ``color`` with a clamped alpha channel."""

    result = QColor(color)
    result.setAlpha(max(0, min(255, int(alpha))))
    return result


class OrbAnimator(QObject):
    """Drive the orb's cheap frame-by-frame breathing and orbit phase."""

    phaseChanged = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._phase = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._advance)
        self._timer.start()

    @property
    def phase(self) -> float:
        """Current animation phase in radians."""

        return self._phase

    def _advance(self) -> None:
        self._phase = (self._phase + 0.030) % (2 * pi)
        self.phaseChanged.emit()
