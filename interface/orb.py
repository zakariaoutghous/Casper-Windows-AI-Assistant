"""Custom-painted orb widget and top-level Casper window."""

from __future__ import annotations

import logging
from math import cos, pi, sin

from PySide6.QtCore import (
    Property,
    QEasingCurve,
    QParallelAnimationGroup,
    QPropertyAnimation,
    QRectF,
    Qt,
    QThread,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QGuiApplication,
    QIcon,
    QLinearGradient,
    QPainter,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QApplication,
    QGraphicsOpacityEffect,
    QMenu,
    QPushButton,
    QSystemTrayIcon,
    QWidget,
)

from .animations import (
    STATE_LABELS,
    STATE_THEMES,
    OrbAnimator,
    OrbState,
    OrbTheme,
    parse_orb_state,
    with_alpha,
)
from .automation import AutomationController, AutomationWorker
from .dashboard import DashboardPanel
from .desktop import DesktopActionError, DesktopStoppedError, EmergencyStop, request_needs_confirmation
from .desktop_worker import DesktopPlanExecutionError, DesktopTaskWorker
from .focus import foreground_window, focus_window, previous_external_window
from .gemini import (
    GeminiConfig,
    GeminiConfigurationError,
    GeminiSession,
    GeminiWorker,
)
from .planner import (
    DesktopPlan,
    DesktopPlanError,
    DesktopPlanner,
    should_capture_screen,
    wants_desktop_task,
)
from .screen import (
    ScreenCaptureError,
    Screenshot,
    capture_all_screens,
    capture_region,
    capture_screen,
)
from .windows_intents import parse_windows_intent

logger = logging.getLogger(__name__)

WINDOW_WIDTH: int = 360
ORB_SIZE: int = 112
ORB_TOP: int = 6
MIC_TOGGLE_WIDTH: int = 112
MIC_TOGGLE_HEIGHT: int = 28
MIC_TOP: int = ORB_TOP + ORB_SIZE - 2
PANEL_GAP: int = 8
COLLAPSED_HEIGHT: int = ORB_TOP + ORB_SIZE + 8
PANEL_TOP: int = MIC_TOP + MIC_TOGGLE_HEIGHT + PANEL_GAP
MAX_EXPANDED_HEIGHT: int = COLLAPSED_HEIGHT + 480
SPEAKING_MS: int = 1400


class OrbWidget(QWidget):
    """Small glass-like orb with subtle state-driven motion."""

    clicked = Signal()
    stateChanged = Signal(str)

    def __init__(self, diameter: int = ORB_SIZE, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._diameter = diameter
        self.setFixedSize(diameter, diameter)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Click to open or close the interface")

        self._state = OrbState.IDLE
        self._glow = STATE_THEMES[self._state].glow
        self._core_scale = STATE_THEMES[self._state].core_scale
        self._ring_rotation = 0.0

        self._animator = OrbAnimator(self)
        self._animator.phaseChanged.connect(self.update)

        self._transition_group = QParallelAnimationGroup(self)
        self._glow_animation = self._make_transition(b"glow")
        self._scale_animation = self._make_transition(b"coreScale")
        self._transition_group.addAnimation(self._glow_animation)
        self._transition_group.addAnimation(self._scale_animation)

        self._spin_animation = QPropertyAnimation(self, b"ringRotation", self)
        self._spin_animation.setStartValue(0.0)
        self._spin_animation.setEndValue(360.0)
        self._spin_animation.setDuration(STATE_THEMES[self._state].spin_duration_ms)
        self._spin_animation.setEasingCurve(QEasingCurve.Type.Linear)
        self._spin_animation.setLoopCount(-1)
        self._spin_animation.start()

        self.set_state(OrbState.IDLE, animate=False)

    def _get_glow(self) -> float:
        return self._glow

    def _set_glow(self, value: float) -> None:
        self._glow = float(value)
        self.update()

    def _get_core_scale(self) -> float:
        return self._core_scale

    def _set_core_scale(self, value: float) -> None:
        self._core_scale = float(value)
        self.update()

    def _get_ring_rotation(self) -> float:
        return self._ring_rotation

    def _set_ring_rotation(self, value: float) -> None:
        self._ring_rotation = float(value) % 360.0
        self.update()

    glow = Property(float, _get_glow, _set_glow)
    coreScale = Property(float, _get_core_scale, _set_core_scale)
    ringRotation = Property(float, _get_ring_rotation, _set_ring_rotation)

    @property
    def state(self) -> OrbState:
        """Currently displayed internal visual state."""

        return self._state

    def _make_transition(self, name: bytes) -> QPropertyAnimation:
        animation = QPropertyAnimation(self, name)
        animation.setDuration(420)
        animation.setEasingCurve(QEasingCurve.Type.InOutCubic)
        return animation

    def set_state(self, state: OrbState | str, animate: bool = True) -> None:
        """Switch the orb's internal visual state with a smooth transition."""

        try:
            next_state = parse_orb_state(state)
        except (TypeError, ValueError) as error:
            logger.warning("Falling back to idle for invalid orb state %r: %s", state, error)
            next_state = OrbState.IDLE

        theme = STATE_THEMES[next_state]
        self._state = next_state
        duration = self._transition_duration(next_state)

        if animate:
            self._transition_group.stop()
            self._retarget(self._glow_animation, self._glow, theme.glow, duration)
            self._retarget(
                self._scale_animation,
                self._core_scale,
                theme.core_scale,
                duration,
            )
            self._transition_group.start()

            self._spin_animation.stop()
            current = self._ring_rotation
            self._spin_animation.setStartValue(current)
            self._spin_animation.setEndValue(current + 360.0)
            self._spin_animation.setDuration(theme.spin_duration_ms)
            self._spin_animation.start()
        else:
            self._transition_group.stop()
            self._glow = theme.glow
            self._core_scale = theme.core_scale
            self._spin_animation.setDuration(theme.spin_duration_ms)

        self.stateChanged.emit(next_state.value)
        self.update()

    @staticmethod
    def _transition_duration(state: OrbState) -> int:
        return {
            OrbState.IDLE: 420,
            OrbState.LISTENING: 320,
            OrbState.THINKING: 520,
            OrbState.EXECUTING: 300,
            OrbState.SPEAKING: 440,
        }[state]

    @staticmethod
    def _retarget(
        animation: QPropertyAnimation, start: float, end: float, duration: int
    ) -> None:
        animation.setStartValue(start)
        animation.setEndValue(end)
        animation.setDuration(duration)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def paintEvent(self, event) -> None:
        del event
        theme = STATE_THEMES[self._state]
        phase = self._animator.phase
        cx = self.width() / 2.0
        cy = self.height() / 2.0
        shell_radius = self._diameter * 0.41

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)

        self._draw_halo(painter, theme, cx, cy, phase)
        self._draw_shell(painter, theme, cx, cy, shell_radius)
        self._draw_orbit(painter, theme, cx, cy, shell_radius)
        self._draw_core(painter, theme, cx, cy, phase)
        self._draw_state_details(painter, theme, cx, cy, phase)
        painter.end()

    def _draw_halo(
        self,
        painter: QPainter,
        theme: OrbTheme,
        cx: float,
        cy: float,
        phase: float,
    ) -> None:
        intensity = self._glow
        pulse = sin(phase * theme.pulse_speed) * theme.pulse_amplitude
        radius = self._diameter * (0.50 + pulse)
        gradient = QRadialGradient(cx, cy, radius)
        gradient.setColorAt(0.0, with_alpha(theme.mid, int(52 * intensity)))
        gradient.setColorAt(0.48, with_alpha(theme.outer, int(30 * intensity)))
        gradient.setColorAt(0.78, with_alpha(theme.accent, int(14 * intensity)))
        gradient.setColorAt(1.0, QColor(0, 0, 0, 0))
        painter.fillRect(self.rect(), gradient)

    def _draw_shell(
        self,
        painter: QPainter,
        theme: OrbTheme,
        cx: float,
        cy: float,
        radius: float,
    ) -> None:
        glass = QLinearGradient(
            cx - radius * 0.8,
            cy - radius,
            cx + radius * 0.9,
            cy + radius,
        )
        glass.setColorAt(0.0, QColor(24, 40, 66, 184))
        glass.setColorAt(0.48, QColor(10, 19, 39, 168))
        glass.setColorAt(1.0, QColor(4, 9, 22, 156))

        painter.setBrush(glass)
        border = QPen(with_alpha(theme.ring, 78))
        border.setWidthF(1.0)
        painter.setPen(border)
        painter.drawEllipse(QRectF(cx - radius, cy - radius, radius * 2, radius * 2))

        shadow = QRadialGradient(cx, cy, radius)
        shadow.setColorAt(0.56, QColor(0, 0, 0, 0))
        shadow.setColorAt(1.0, QColor(2, 6, 23, 92))
        painter.setBrush(shadow)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QRectF(cx - radius, cy - radius, radius * 2, radius * 2))

        highlight = QPen(QColor(255, 255, 255, 42))
        highlight.setWidthF(1.0)
        painter.setPen(highlight)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawArc(
            QRectF(cx - radius, cy - radius, radius * 2, radius * 2),
            int(202 * 16),
            int(104 * 16),
        )

    def _draw_orbit(
        self,
        painter: QPainter,
        theme: OrbTheme,
        cx: float,
        cy: float,
        shell_radius: float,
    ) -> None:
        radius = shell_radius * 0.90
        painter.save()
        painter.translate(cx, cy)
        painter.rotate(self._ring_rotation)
        pen = QPen(with_alpha(theme.ring, int(42 + 38 * self._glow)))
        pen.setWidthF(1.1)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawArc(
            QRectF(-radius, -radius, radius * 2, radius * 2),
            int(215 * 16),
            int(285 * 16),
        )
        painter.restore()

    def _draw_core(
        self,
        painter: QPainter,
        theme: OrbTheme,
        cx: float,
        cy: float,
        phase: float,
    ) -> None:
        breathing = 1.0 + sin(phase * theme.pulse_speed) * theme.pulse_amplitude
        radius = self._diameter * 0.19 * self._core_scale * breathing
        gradient = QRadialGradient(
            cx - radius * 0.32,
            cy - radius * 0.38,
            radius * 1.42,
        )
        gradient.setColorAt(0.0, with_alpha(theme.inner, 244))
        gradient.setColorAt(0.32, with_alpha(theme.mid, 224))
        gradient.setColorAt(0.72, with_alpha(theme.outer, 198))
        gradient.setColorAt(1.0, with_alpha(theme.accent, 150))

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(gradient)
        painter.drawEllipse(QRectF(cx - radius, cy - radius, radius * 2, radius * 2))

        highlight = QRadialGradient(
            cx - radius * 0.30,
            cy - radius * 0.34,
            radius * 0.50,
        )
        highlight.setColorAt(0.0, QColor(255, 255, 255, 112))
        highlight.setColorAt(1.0, QColor(255, 255, 255, 0))
        painter.setBrush(highlight)
        painter.drawEllipse(
            QRectF(
                cx - radius * 0.78,
                cy - radius * 0.82,
                radius * 0.96,
                radius * 0.96,
            )
        )

    def _draw_state_details(
        self,
        painter: QPainter,
        theme: OrbTheme,
        cx: float,
        cy: float,
        phase: float,
    ) -> None:
        detail_drawers = {
            OrbState.LISTENING: self._draw_listening_ripple,
            OrbState.THINKING: self._draw_thinking_motion,
            OrbState.EXECUTING: self._draw_executing_motion,
            OrbState.SPEAKING: self._draw_speaking_motion,
        }
        drawer = detail_drawers.get(self._state)
        if drawer is not None:
            drawer(painter, theme, cx, cy, phase)

    def _draw_listening_ripple(
        self,
        painter: QPainter,
        theme: OrbTheme,
        cx: float,
        cy: float,
        phase: float,
    ) -> None:
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for index in range(2):
            progress = (phase / (2 * pi) + index / 2.0) % 1.0
            radius = self._diameter * (0.25 + progress * 0.09)
            pen = QPen(with_alpha(theme.ring, int(48 * (1.0 - progress) * self._glow)))
            pen.setWidthF(1.0)
            painter.setPen(pen)
            painter.drawEllipse(
                QRectF(cx - radius, cy - radius, radius * 2, radius * 2)
            )

    def _draw_thinking_motion(
        self,
        painter: QPainter,
        theme: OrbTheme,
        cx: float,
        cy: float,
        phase: float,
    ) -> None:
        painter.save()
        painter.translate(cx, cy)
        painter.rotate(-self._ring_rotation * 0.55)
        radius = self._diameter * 0.27
        pen = QPen(with_alpha(theme.ring, int(74 * self._glow)))
        pen.setWidthF(1.2)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        start = (phase * 34.0) % 360.0
        painter.drawArc(
            QRectF(-radius, -radius, radius * 2, radius * 2),
            int(start * 16),
            int(56 * 16),
        )
        angle = phase * 0.9
        dot_radius = 1.7
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(with_alpha(theme.inner, 190))
        painter.drawEllipse(
            QRectF(
                cos(angle) * radius - dot_radius,
                sin(angle) * radius - dot_radius,
                dot_radius * 2,
                dot_radius * 2,
            )
        )
        painter.restore()

    def _draw_executing_motion(
        self,
        painter: QPainter,
        theme: OrbTheme,
        cx: float,
        cy: float,
        phase: float,
    ) -> None:
        painter.save()
        painter.translate(cx, cy)
        painter.rotate(-self._ring_rotation * 1.25)
        radius = self._diameter * 0.28
        offset = (phase * 24.0) % 90.0
        pen = QPen(with_alpha(theme.ring, int(72 * self._glow)))
        pen.setWidthF(1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for index in range(4):
            start = index * 90.0 + offset
            painter.drawArc(
                QRectF(-radius, -radius, radius * 2, radius * 2),
                int(start * 16),
                int(32 * 16),
            )
        painter.restore()

    def _draw_speaking_motion(
        self,
        painter: QPainter,
        theme: OrbTheme,
        cx: float,
        cy: float,
        phase: float,
    ) -> None:
        painter.save()
        painter.translate(cx, cy)
        inner_radius = self._diameter * 0.255
        pen = QPen(with_alpha(theme.ring, int(66 * self._glow)))
        pen.setWidthF(1.3)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        for index in range(12):
            angle = 2 * pi * index / 12.0
            amplitude = 0.5 + 0.5 * sin(phase * 2.6 + index * 0.55)
            length = self._diameter * (0.014 + amplitude * 0.030)
            x1 = cos(angle) * inner_radius
            y1 = sin(angle) * inner_radius
            x2 = cos(angle) * (inner_radius + length)
            y2 = sin(angle) * (inner_radius + length)
            painter.drawLine(x1, y1, x2, y2)
        painter.restore()

    def status_text(self) -> str:
        """Human-readable label for the current internal state."""

        return STATE_LABELS[self._state]


class CasperWindow(QWidget):
    """Frameless always-on-top window hosting the orb and local chat panel."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Casper")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(WINDOW_WIDTH)
        self.setMinimumHeight(COLLAPSED_HEIGHT)
        self.setMaximumHeight(MAX_EXPANDED_HEIGHT)

        self._panel_open = False
        self._positioned = False
        self._microphone_enabled = False
        self._tray: QSystemTrayIcon | None = None
        self._pending_timers: list[QTimer] = []
        self._gemini_config: GeminiConfig | None = None
        self._gemini_session: GeminiSession | None = None
        self._gemini_thread: QThread | None = None
        self._gemini_worker: GeminiWorker | None = None
        self._automation_controller: AutomationController | None = None
        self._automation_thread: QThread | None = None
        self._automation_worker: AutomationWorker | None = None
        self._desktop_planner: DesktopPlanner | None = None
        self._desktop_thread: QThread | None = None
        self._desktop_worker: DesktopTaskWorker | None = None
        self._desktop_stop = EmergencyStop()
        self._pending_confirmation: (
            tuple[str, DesktopPlan, Screenshot | None, int | None] | None
        ) = None
        self._gemini_busy = False

        self._build_interface()
        self._expanded_height = min(
            self.maximumHeight(),
            PANEL_TOP + self.panel.sizeHint().height() + 16,
        )
        self.setMaximumHeight(self._expanded_height)
        self._setup_animations()
        self._setup_tray()
        self.resize(WINDOW_WIDTH, COLLAPSED_HEIGHT)
        self._update_microphone_ui()

    def _build_interface(self) -> None:
        self.orb = OrbWidget(ORB_SIZE, self)
        self.orb.move((WINDOW_WIDTH - ORB_SIZE) // 2, ORB_TOP)
        self.orb.clicked.connect(self.toggle_panel)

        self.mic_toggle = QPushButton("⊘  MIC OFF", self)
        self.mic_toggle.setObjectName("MicToggle")
        self.mic_toggle.setCheckable(True)
        self.mic_toggle.setChecked(False)
        self.mic_toggle.setFixedSize(MIC_TOGGLE_WIDTH, MIC_TOGGLE_HEIGHT)
        self.mic_toggle.move((WINDOW_WIDTH - MIC_TOGGLE_WIDTH) // 2, MIC_TOP)
        self.mic_toggle.clicked.connect(self._on_microphone_toggled)
        self.mic_toggle.hide()

        self.hide_button = QPushButton("−", self)
        self.hide_button.setObjectName("WindowControl")
        self.hide_button.setFixedSize(20, 20)
        self.hide_button.setToolTip("Hide Casper (restore from tray)")
        self.hide_button.clicked.connect(self.hide_to_tray)

        self.close_button = QPushButton("×", self)
        self.close_button.setObjectName("WindowControl")
        self.close_button.setFixedSize(20, 20)
        self.close_button.setToolTip("Quit Casper")
        self.close_button.clicked.connect(self.quit_application)

        self.hide_button.move(WINDOW_WIDTH - 50, ORB_TOP + 4)
        self.close_button.move(WINDOW_WIDTH - 26, ORB_TOP + 4)
        self.hide_button.hide()
        self.close_button.hide()

        self.setStyleSheet(
            """
            QPushButton#MicToggle {
                color: #8FA6C8;
                background: rgba(10, 18, 36, 208);
                border: 1px solid rgba(148, 163, 184, 54);
                border-radius: 14px;
                font-family: 'Segoe UI';
                font-size: 10px;
                font-weight: 700;
                letter-spacing: 1px;
            }
            QPushButton#MicToggle:checked {
                color: #EAFBFF;
                background: rgba(14, 116, 144, 118);
                border: 1px solid rgba(125, 211, 252, 150);
            }
            QPushButton#WindowControl {
                color: #7890AE;
                background: rgba(7, 12, 26, 170);
                border: 1px solid rgba(148, 163, 184, 32);
                border-radius: 10px;
                font-family: 'Segoe UI';
                font-size: 12px;
                font-weight: 600;
            }
            """
        )

        self.panel = DashboardPanel(self)
        self.panel.move((WINDOW_WIDTH - self.panel.width()) // 2, PANEL_TOP)
        self.panel.hide()

        self.panel.messageSubmitted.connect(self._handle_gemini_message)
        self.panel.confirm_button.clicked.connect(self._confirm_pending_plan)
        self.panel.cancel_button.clicked.connect(self._cancel_pending_plan)
        self.panel.stop_button.clicked.connect(self._stop_desktop_actions)
        self.mic_toggle.raise_()
        self.hide_button.raise_()
        self.close_button.raise_()
        self.panel.raise_()

    def _setup_animations(self) -> None:
        self._panel_effect = QGraphicsOpacityEffect(self.panel)
        self.panel.setGraphicsEffect(self._panel_effect)
        self._panel_effect.setOpacity(0.0)

        self._height_animation = QPropertyAnimation(self, b"windowHeight", self)
        self._height_animation.setDuration(280)
        self._height_animation.setEasingCurve(QEasingCurve.Type.OutCubic)

        self._panel_fade = QPropertyAnimation(self._panel_effect, b"opacity", self)
        self._panel_fade.setDuration(190)
        self._panel_fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._panel_fade.finished.connect(self._on_panel_fade_finished)

    def _setup_tray(self) -> None:
        try:
            if not QSystemTrayIcon.isSystemTrayAvailable():
                logger.warning("System tray unavailable; hide will minimize the window")
                return

            icon = self._make_tray_icon()
            self._tray = QSystemTrayIcon(icon, self)
            self._tray.setToolTip("Casper")

            menu = QMenu()
            menu.addAction("Show Casper").triggered.connect(self.show_from_tray)
            menu.addAction("Hide Casper").triggered.connect(self.hide_to_tray)
            menu.addSeparator()
            menu.addAction("Quit").triggered.connect(self.quit_application)
            self._tray.setContextMenu(menu)
            self._tray.activated.connect(self._on_tray_activated)
            self._tray.show()
        except Exception:
            logger.exception("System tray setup failed; hide will minimize the window")
            self._tray = None

    @staticmethod
    def _make_tray_icon() -> QIcon:
        pixmap = QPixmap(64, 64)
        pixmap.fill(Qt.GlobalColor.transparent)

        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        gradient = QRadialGradient(28, 26, 30)
        gradient.setColorAt(0.0, QColor("#EAFBFF"))
        gradient.setColorAt(0.36, QColor("#67E8F9"))
        gradient.setColorAt(0.76, QColor("#2563EB"))
        gradient.setColorAt(1.0, QColor(99, 102, 241, 205))
        painter.fillRect(pixmap.rect(), gradient)
        painter.end()
        return QIcon(pixmap)

    def _get_window_height(self) -> int:
        return self.height()

    def _set_window_height(self, value: int) -> None:
        self.resize(self.width(), int(value))

    windowHeight = Property(int, _get_window_height, _set_window_height)

    @property
    def microphone_enabled(self) -> bool:
        """Whether the UI-only microphone toggle is switched on."""

        return self._microphone_enabled

    def center_at_top(self) -> None:
        """Place the window at the horizontal center of the active screen."""

        screen = QGuiApplication.screenAt(self.pos()) or QGuiApplication.primaryScreen()
        if screen is None:
            return
        geometry = screen.availableGeometry()
        x = geometry.x() + (geometry.width() - self.width()) // 2
        y = geometry.y() + 8
        self.move(x, y)

    def show_from_tray(self) -> None:
        """Restore the window from the system tray."""

        self.show()
        self.raise_()
        self.activateWindow()
        self.center_at_top()

    def hide_to_tray(self) -> None:
        """Hide to tray, or minimize when no tray icon is available."""

        if self._tray is None:
            self.showMinimized()
            return

        self.hide()
        try:
            self._tray.showMessage(
                "Casper",
                "Casper is hidden. Use the tray icon to restore it.",
                QSystemTrayIcon.MessageIcon.Information,
                2200,
            )
        except Exception:
            logger.exception("Could not display tray notification")

    def quit_application(self) -> None:
        """Quit the application from the close button or tray menu."""

        app = QApplication.instance()
        if app is not None:
            app.quit()

    def toggle_panel(self) -> None:
        """Toggle the microphone toggle and chat panel with orb clicks only."""

        if self._panel_open:
            self._close_panel()
        else:
            self._open_panel()

    def _open_panel(self) -> None:
        self._panel_open = True
        self.mic_toggle.show()
        self.mic_toggle.raise_()
        self.hide_button.show()
        self.close_button.show()
        self.panel.show()
        self.panel.raise_()
        self._fade_panel_to(1.0)
        self._animate_height(self._expanded_height)

    def _close_panel(self) -> None:
        self._panel_open = False
        self._clear_pending_timers()
        self.mic_toggle.setChecked(False)
        self._update_microphone_ui()
        self.orb.set_state(OrbState.IDLE)
        self.mic_toggle.hide()
        self.hide_button.hide()
        self.close_button.hide()
        self._fade_panel_to(0.0)
        self._animate_height(COLLAPSED_HEIGHT)

    def _fade_panel_to(self, target: float) -> None:
        self._panel_fade.stop()
        self._panel_fade.setStartValue(float(self._panel_effect.opacity()))
        self._panel_fade.setEndValue(target)
        self._panel_fade.start()

    def _animate_height(self, target: int) -> None:
        self._height_animation.stop()
        self._height_animation.setStartValue(self.height())
        self._height_animation.setEndValue(int(target))
        self._height_animation.start()

    def _on_panel_fade_finished(self) -> None:
        if not self._panel_open:
            self.panel.hide()

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.show_from_tray()
        elif reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            if self.isVisible():
                self.hide_to_tray()
            else:
                self.show_from_tray()

    def _rest_state(self) -> OrbState:
        return OrbState.LISTENING if self._microphone_enabled else OrbState.IDLE

    def _update_microphone_ui(self) -> None:
        self._microphone_enabled = self.mic_toggle.isChecked()
        if self._microphone_enabled:
            self.mic_toggle.setText("●  MIC ON")
            self.mic_toggle.setToolTip(
                "Listening preview ON. No microphone is opened and no voice commands run."
            )
        else:
            self.mic_toggle.setText("⊘  MIC OFF")
            self.mic_toggle.setToolTip(
                "Microphone OFF. Click to enable the UI-only listening preview."
            )
        self.panel.set_microphone_enabled(self._microphone_enabled)

    def _on_microphone_toggled(self, checked: bool) -> None:
        """Change the visible microphone state without opening any device."""

        try:
            self._update_microphone_ui()
            if not self._pending_timers:
                self.orb.set_state(self._rest_state())
        except Exception:
            logger.exception("Could not update the microphone toggle")
            self.mic_toggle.setChecked(False)
            self._microphone_enabled = False
            self.orb.set_state(OrbState.IDLE)
            self.panel.set_microphone_enabled(False)

    def _ensure_services(self) -> None:
        if self._gemini_config is None:
            self._gemini_config = GeminiConfig.from_environment()
        if self._gemini_session is None:
            self._gemini_session = GeminiSession(self._gemini_config)
        if self._automation_controller is None:
            self._automation_controller = AutomationController(self._gemini_config)
        if self._desktop_planner is None:
            self._desktop_planner = DesktopPlanner(self._gemini_config)

    def _handle_gemini_message(self, text: str) -> None:
        """Route a request to desktop automation, allowlisted launch, or Gemini chat."""

        message = text.strip()
        if not message or self._gemini_busy or self._pending_confirmation is not None:
            return

        try:
            self._clear_pending_timers()
            self.panel.append_user_message(message)
            self.panel.set_waiting(True)
            self.panel.set_action_status("")
            self.panel.set_confirmation_pending(False)
            self.orb.set_state(OrbState.THINKING)
            self._gemini_busy = True
            self._ensure_services()

            if wants_desktop_task(message):
                self._route_desktop_task(message)
            else:
                self._start_automation_worker(message)
        except GeminiConfigurationError as error:
            self.panel.append_error_message(str(error))
            self._finish_gemini_request(success=False)
        except Exception:
            logger.exception("Could not start the request")
            self.panel.append_error_message("The request could not be started.")
            self._finish_gemini_request(success=False)

    @staticmethod
    def _is_keyboard_request(message: str) -> bool:
        lowered = message.lower()
        markers = (
            "type ",
            "type:",
            "typing ",
            "write into",
            "write in the",
            "enter text",
            "press ",
            "hotkey",
            "ctrl+",
            "alt+",
            "win+",
            "ktab ",
            "écris ",
            "ecris ",
            "wrek ",
        )
        return any(marker in lowered for marker in markers)

    def _find_typing_focus(self) -> int | None:
        try:
            casper_hwnd = int(self.winId())
            foreground = foreground_window()
            if foreground and foreground != casper_hwnd:
                return foreground
            return previous_external_window(casper_hwnd)
        except Exception:
            logger.debug("Could not identify a typing focus target", exc_info=True)
            return None

    def _route_desktop_task(self, message: str) -> None:
        focus_hwnd = self._find_typing_focus()
        if focus_hwnd is None and self._is_keyboard_request(message):
            intent = parse_windows_intent(message)
            if intent is None or intent.requires_focus:
                self.panel.append_casper_response(
                    "Click the intended text field first, then send the typing request again."
                )
                self._finish_gemini_request(success=False)
                return
        self._start_desktop_task(
            message,
            capture=should_capture_screen(message),
            focus_hwnd=focus_hwnd,
        )

    def _start_automation_worker(self, message: str) -> None:
        if self._automation_controller is None:
            raise GeminiConfigurationError("Gemini is not configured.")

        thread = QThread(self)
        worker = AutomationWorker(self._automation_controller, message)
        worker.moveToThread(thread)
        worker.intent_detected.connect(self._on_automation_intent_detected)
        worker.no_intent.connect(self._on_automation_no_intent)
        worker.action_completed.connect(self._on_automation_completed)
        worker.error_ready.connect(self._on_automation_error)
        thread.started.connect(worker.run, Qt.ConnectionType.QueuedConnection)
        worker.finished.connect(thread.quit, Qt.ConnectionType.QueuedConnection)
        thread.finished.connect(self._on_automation_thread_finished)

        self._automation_thread = thread
        self._automation_worker = worker
        thread.start()

    def _on_automation_intent_detected(self, label: str) -> None:
        logger.info("Automation intent detected: %s", label)
        self.orb.set_state(OrbState.EXECUTING)

    def _on_automation_no_intent(self, message: str) -> None:
        try:
            if wants_desktop_task(message):
                self._route_desktop_task(message)
                return
            self.orb.set_state(OrbState.THINKING)
            self._start_gemini_worker(message)
        except Exception:
            logger.exception("Could not start the Gemini chat fallback")
            self.panel.append_error_message("The Gemini request could not be started.")
            self._finish_gemini_request(success=False)

    def _on_automation_completed(self, confirmation: str) -> None:
        try:
            self.panel.append_casper_response(confirmation)
            self.orb.set_state(OrbState.SPEAKING)
        except Exception:
            logger.exception("Could not display the automation confirmation")
            self.panel.append_error_message("The action completed but its confirmation failed.")
            self._finish_gemini_request(success=False)
            return

        self._finish_gemini_request(success=True)
        self._schedule_timer(SPEAKING_MS, self._return_to_rest_state)

    def _on_automation_error(self, message: str) -> None:
        self.panel.append_error_message(message)
        self._finish_gemini_request(success=False)

    def _on_automation_thread_finished(self) -> None:
        worker = self._automation_worker
        if worker is not None:
            worker.deleteLater()
        self._automation_worker = None

        thread = self.sender()
        if isinstance(thread, QThread) and thread is self._automation_thread:
            self._automation_thread = None
            thread.deleteLater()

    def _capture_screen_for_task(
        self,
        monitor_index: int | None = None,
        all_screens: bool = False,
    ) -> Screenshot:
        self.panel.set_action_status("Capturing screenshot (on request)...")
        if all_screens:
            return capture_all_screens()
        return capture_screen(monitor_index)

    def _start_desktop_task(
        self,
        message: str,
        *,
        approved_plan: DesktopPlan | None = None,
        screenshot: Screenshot | None = None,
        capture: bool = True,
        focus_hwnd: int | None = None,
    ) -> None:
        if self._desktop_planner is None or self._gemini_session is None:
            raise GeminiConfigurationError("Gemini is not configured.")

        if screenshot is None and approved_plan is None and capture:
            screenshot = self._capture_screen_for_task()

        self._desktop_stop.clear()
        thread = QThread(self)
        worker = DesktopTaskWorker(
            planner=self._desktop_planner,
            session=self._gemini_session,
            message=message,
            screenshot=screenshot,
            stop=self._desktop_stop,
            confirm_sensitive=approved_plan is not None,
            approved_plan=approved_plan,
            focus_hwnd=focus_hwnd,
        )
        worker.moveToThread(thread)
        worker.status.connect(self._on_desktop_status)
        worker.capture_requested.connect(self._on_desktop_capture_requested, Qt.ConnectionType.BlockingQueuedConnection)
        worker.region_capture_requested.connect(
            self._on_desktop_region_capture_requested,
            Qt.ConnectionType.BlockingQueuedConnection,
        )
        worker.focus_requested.connect(
            self._on_desktop_focus_requested,
            Qt.ConnectionType.BlockingQueuedConnection,
        )
        worker.plan_needs_confirmation.connect(
            lambda plan, msg=message, shot=screenshot, hwnd=focus_hwnd: self._on_desktop_confirmation(
                plan, msg, shot, hwnd
            )
        )
        worker.result_ready.connect(self._on_desktop_result)
        worker.error_ready.connect(self._on_desktop_error)
        thread.started.connect(worker.run, Qt.ConnectionType.QueuedConnection)
        worker.finished.connect(thread.quit, Qt.ConnectionType.QueuedConnection)
        thread.finished.connect(self._on_desktop_thread_finished)

        self._desktop_thread = thread
        self._desktop_worker = worker
        thread.start()

    def _on_desktop_capture_requested(self) -> None:
        worker = self._desktop_worker
        if worker is None:
            return
        try:
            initial = worker.screenshot
            if initial is None or initial.monitor_index == -1:
                screenshot = self._capture_screen_for_task(all_screens=True)
            else:
                screenshot = self._capture_screen_for_task(
                    monitor_index=initial.monitor_index
                )
        except Exception as error:
            logger.exception("Fresh screenshot capture failed")
            worker.provide_capture(None, str(error) or "Could not capture the screen.")
        else:
            worker.provide_capture(screenshot, "")

    def _on_desktop_region_capture_requested(self, region: object) -> None:
        worker = self._desktop_worker
        if worker is None:
            return
        try:
            if not isinstance(region, (tuple, list)) or len(region) != 4:
                raise ScreenCaptureError("Screenshot region is invalid.")
            left, top, width, height = (int(part) for part in region)
            screenshot = capture_region(left, top, width, height)
        except Exception as error:
            logger.exception("Region screenshot capture failed")
            worker.provide_capture(None, str(error) or "Could not capture the region.")
        else:
            worker.provide_capture(screenshot, "")

    def _on_desktop_focus_requested(self, handle: int) -> None:
        worker = self._desktop_worker
        if worker is None:
            return
        try:
            worker.provide_focus(focus_window(handle))
        except Exception:
            logger.exception("Target focus restore failed")
            worker.provide_focus(False)

    def _on_desktop_status(self, message: str) -> None:
        self.panel.set_action_status(message, show_stop=True)
        self.orb.set_state(OrbState.EXECUTING)

    def _on_desktop_confirmation(
        self,
        plan: DesktopPlan,
        message: str,
        screenshot: Screenshot | None,
        focus_hwnd: int | None,
    ) -> None:
        self._pending_confirmation = (message, plan, screenshot, focus_hwnd)
        self._gemini_busy = False
        self.panel.set_waiting(False)
        self.panel.set_confirmation_pending(True, plan.summary)
        if plan.sensitive_reason:
            self.panel.append_error_message(plan.sensitive_reason)
        self.orb.set_state(self._rest_state())

    def _confirm_pending_plan(self) -> None:
        if self._pending_confirmation is None or self._gemini_busy:
            return
        message, plan, screenshot, focus_hwnd = self._pending_confirmation
        self._pending_confirmation = None
        self.panel.set_confirmation_pending(False)
        self.panel.set_waiting(True)
        self.panel.set_action_status("Confirmation received. Starting actions...", show_stop=True)
        self._gemini_busy = True
        self.orb.set_state(OrbState.EXECUTING)
        try:
            self._start_desktop_task(
                message,
                approved_plan=plan,
                screenshot=screenshot,
                focus_hwnd=focus_hwnd,
            )
        except Exception:
            logger.exception("Could not start confirmed desktop actions")
            self.panel.append_error_message("The confirmed action could not be started.")
            self._finish_gemini_request(success=False)

    def _cancel_pending_plan(self) -> None:
        if self._pending_confirmation is None:
            return
        self._pending_confirmation = None
        self.panel.set_confirmation_pending(False)
        self.panel.set_action_status("Action cancelled.")
        self.panel.append_casper_response("Cancelled. No desktop actions were performed.")
        self.orb.set_state(self._rest_state())

    def _stop_desktop_actions(self) -> None:
        self._desktop_stop.stop()
        if self._desktop_worker is not None:
            self._desktop_worker.cancel_wait()
        self.panel.set_action_status("Stop requested...", show_stop=True)
        logger.info("Desktop stop requested by user")

    def _on_desktop_result(self, text: str) -> None:
        try:
            self.panel.append_casper_response(text)
            self.panel.set_action_status("Done.")
            self.orb.set_state(OrbState.SPEAKING)
        except Exception:
            logger.exception("Could not display desktop result")
            self.panel.append_error_message("The desktop result could not be displayed.")
            self._finish_gemini_request(success=False)
            return
        self._finish_gemini_request(success=True)
        self._schedule_timer(SPEAKING_MS, self._return_to_rest_state)

    def _on_desktop_error(self, message: str) -> None:
        self.panel.append_error_message(message)
        self.panel.set_action_status("")
        self.panel.set_confirmation_pending(False)
        self._finish_gemini_request(success=False)

    def _on_desktop_thread_finished(self) -> None:
        worker = self._desktop_worker
        if worker is not None:
            worker.deleteLater()
        self._desktop_worker = None
        thread = self.sender()
        if isinstance(thread, QThread) and thread is self._desktop_thread:
            self._desktop_thread = None
            thread.deleteLater()

    def _start_gemini_worker(self, message: str) -> None:
        if self._gemini_session is None:
            raise GeminiConfigurationError("Gemini is not configured.")

        thread = QThread(self)
        worker = GeminiWorker(self._gemini_session, message)
        worker.moveToThread(thread)
        worker.response_ready.connect(self._on_gemini_response)
        worker.error_ready.connect(self._on_gemini_error)
        thread.started.connect(worker.run, Qt.ConnectionType.QueuedConnection)
        worker.finished.connect(thread.quit, Qt.ConnectionType.QueuedConnection)
        thread.finished.connect(self._on_gemini_thread_finished)

        self._gemini_thread = thread
        self._gemini_worker = worker
        thread.start()

    def _on_gemini_response(self, text: str) -> None:
        try:
            self.panel.append_casper_response(text)
            self.orb.set_state(OrbState.SPEAKING)
        except Exception:
            logger.exception("Could not display the Gemini response")
            self.panel.append_error_message("The Gemini response could not be displayed.")
            self._finish_gemini_request(success=False)
            return

        self._finish_gemini_request(success=True)
        self._schedule_timer(SPEAKING_MS, self._return_to_rest_state)

    def _on_gemini_error(self, message: str) -> None:
        self.panel.append_error_message(message)
        self._finish_gemini_request(success=False)

    def _finish_gemini_request(self, success: bool) -> None:
        self._gemini_busy = False
        self.panel.set_waiting(False)
        if not self._desktop_worker:
            self.panel.stop_button.hide()
        if not success:
            self.orb.set_state(self._rest_state())

    def _on_gemini_thread_finished(self) -> None:
        worker = self._gemini_worker
        if worker is not None:
            worker.deleteLater()
        self._gemini_worker = None

        thread = self.sender()
        if isinstance(thread, QThread) and thread is self._gemini_thread:
            self._gemini_thread = None
            thread.deleteLater()

    def _return_to_rest_state(self) -> None:
        try:
            self.orb.set_state(self._rest_state())
        except Exception:
            logger.exception("Could not restore the orb state")

    def _schedule_timer(self, interval_ms: int, callback) -> None:
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(callback)
        timer.start(interval_ms)
        self._pending_timers.append(timer)

    def _clear_pending_timers(self) -> None:
        for timer in self._pending_timers:
            timer.stop()
            timer.deleteLater()
        self._pending_timers.clear()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._positioned:
            self.center_at_top()
            self._positioned = True

    def closeEvent(self, event) -> None:
        self._clear_pending_timers()
        self._desktop_stop.stop()
        for thread in (self._desktop_thread, self._automation_thread, self._gemini_thread):
            if thread is not None and thread.isRunning():
                thread.quit()
                thread.wait(2000)
        event.accept()
        self.quit_application()
