"""Compact chat panel for the Casper interface."""

from __future__ import annotations

import logging
from html import escape

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
)

logger = logging.getLogger(__name__)


class DashboardPanel(QFrame):
    """Glass-styled message history with Gemini text chat."""

    messageSubmitted = Signal(str)

    def __init__(self, parent: QFrame | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("CasperDashboard")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(340)
        self.setStyleSheet(
            """
            #CasperDashboard {
                background: rgba(7, 12, 26, 242);
                border: 1px solid rgba(125, 211, 252, 72);
                border-radius: 18px;
            }
            QLabel {
                color: #D9E8FF;
                font-family: 'Segoe UI';
            }
            #BrandMark {
                color: #7DD3FC;
                font-size: 16px;
            }
            #BrandTitle {
                color: #F3FAFF;
                font-size: 14px;
                font-weight: 700;
                letter-spacing: 1px;
            }
            #BrandSubtitle {
                color: #7186A6;
                font-size: 9px;
                letter-spacing: 1px;
            }
            #MicPill {
                color: #8FA6C8;
                background: rgba(148, 163, 184, 18);
                border: 1px solid rgba(148, 163, 184, 48);
                border-radius: 9px;
                padding: 3px 8px;
                font-size: 9px;
                font-weight: 700;
                letter-spacing: 1px;
            }
            #StatusLabel {
                color: #8FA6C8;
                font-size: 10px;
            }
            #ChatLog {
                color: #D9E8FF;
                background: rgba(2, 6, 23, 150);
                border: 1px solid rgba(125, 211, 252, 24);
                border-radius: 12px;
                padding: 9px 10px;
                font-family: 'Segoe UI';
                font-size: 11px;
            }
            QScrollBar:vertical {
                background: rgba(2, 6, 23, 100);
                width: 5px;
                margin: 6px 2px;
                border-radius: 3px;
            }
            QScrollBar::handle:vertical {
                background: rgba(125, 211, 252, 75);
                border-radius: 3px;
            }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
                height: 0px;
            }
            QLineEdit {
                color: #EAFBFF;
                background: rgba(2, 6, 23, 145);
                border: 1px solid rgba(125, 211, 252, 52);
                border-radius: 10px;
                padding: 8px 10px;
                font-family: 'Segoe UI';
                font-size: 11px;
            }
            QLineEdit:focus {
                border: 1px solid rgba(125, 211, 252, 130);
            }
            QPushButton#SendButton {
                color: #EAFBFF;
                background: rgba(14, 116, 144, 100);
                border: 1px solid rgba(125, 211, 252, 95);
                border-radius: 10px;
                padding: 7px 12px;
                font-family: 'Segoe UI';
                font-size: 10px;
                font-weight: 700;
            }
            QPushButton#SendButton:pressed {
                background: rgba(37, 99, 235, 125);
            }
            #ActionStatus {
                color: #FCD34D;
                font-size: 9px;
                padding: 2px 0;
            }
            QPushButton#ActionButton {
                color: #EAFBFF;
                background: rgba(30, 41, 59, 170);
                border: 1px solid rgba(125, 211, 252, 55);
                border-radius: 8px;
                padding: 4px 8px;
                font-size: 9px;
                font-weight: 700;
            }
            QPushButton#StopButton {
                color: #FEE2E2;
                background: rgba(127, 29, 29, 170);
                border: 1px solid rgba(252, 165, 165, 90);
                border-radius: 8px;
                padding: 4px 8px;
                font-size: 9px;
                font-weight: 700;
            }
            #Notice {
                color: #62748F;
                font-size: 9px;
            }
            """
        )

        self._status_dot = QLabel(self)
        self._status_dot.setFixedSize(6, 6)
        self.mic_status_label = QLabel("Microphone off · text chat ready", self)
        self.mic_status_label.setObjectName("StatusLabel")
        self.mic_pill = QLabel("MIC OFF", self)
        self.mic_pill.setObjectName("MicPill")
        self.action_status = QLabel("", self)
        self.action_status.setObjectName("ActionStatus")
        self.action_status.setWordWrap(True)
        self.action_status.hide()
        self.confirm_button = QPushButton("Confirm", self)
        self.confirm_button.setObjectName("ActionButton")
        self.cancel_button = QPushButton("Cancel", self)
        self.cancel_button.setObjectName("ActionButton")
        self.stop_button = QPushButton("Stop", self)
        self.stop_button.setObjectName("StopButton")
        for button in (self.confirm_button, self.cancel_button, self.stop_button):
            button.hide()
            button.setFixedHeight(26)

        self._build_layout()
        self.set_microphone_enabled(False)

    def _build_layout(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 12)
        layout.setSpacing(8)

        layout.addLayout(self._build_header())
        layout.addLayout(self._build_status_row())
        layout.addWidget(self._build_chat_log())
        layout.addWidget(self.action_status)
        layout.addLayout(self._build_action_row())
        layout.addLayout(self._build_input_row())

        notice = QLabel(
            "Gemini text chat and allowlisted app/site launching are enabled. "
            "Voice recognition and sensitive actions are not enabled.",
            self,
        )
        notice.setObjectName("Notice")
        notice.setWordWrap(True)
        layout.addWidget(notice)

    def _build_header(self) -> QHBoxLayout:
        header = QHBoxLayout()
        header.setSpacing(7)

        mark = QLabel("◇", self)
        mark.setObjectName("BrandMark")
        title = QLabel("CASPER", self)
        title.setObjectName("BrandTitle")
        subtitle = QLabel("DESKTOP ASSISTANT", self)
        subtitle.setObjectName("BrandSubtitle")

        header.addWidget(mark)
        header.addWidget(title)
        header.addWidget(subtitle)
        header.addStretch(1)
        header.addWidget(self.mic_pill)
        return header

    def _build_status_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(self._status_dot)
        row.addWidget(self.mic_status_label)
        row.addStretch(1)
        return row

    def _build_chat_log(self) -> QTextBrowser:
        self.chat_log = QTextBrowser(self)
        self.chat_log.setObjectName("ChatLog")
        self.chat_log.setFixedHeight(150)
        self.chat_log.setReadOnly(True)
        self.chat_log.setOpenExternalLinks(False)
        self.chat_log.document().setMaximumBlockCount(50)
        self.chat_log.setHtml(
            "<div style='color:#7186A6;'>"
            "Gemini session started. Text input works with the microphone off. "
            "Ask Casper to open an allowlisted app, inspect the screen on request, "
            "or perform an approved desktop action."
            "</div>"
        )
        return self.chat_log

    def _build_action_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(self.confirm_button)
        row.addWidget(self.cancel_button)
        row.addStretch(1)
        row.addWidget(self.stop_button)
        return row

    def _build_input_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(7)

        self.input_field = QLineEdit(self)
        self.input_field.setPlaceholderText("Message Casper...")
        self.input_field.setClearButtonEnabled(True)
        self.input_field.returnPressed.connect(self._submit_input)

        self.send_button = QPushButton("Send", self)
        self.send_button.setObjectName("SendButton")
        self.send_button.setFixedWidth(62)
        self.send_button.setToolTip("Send to Gemini")
        self.send_button.clicked.connect(self._submit_input)

        row.addWidget(self.input_field)
        row.addWidget(self.send_button)
        return row

    def _submit_input(self) -> None:
        text = self.input_field.text().strip()
        if not text:
            return
        self.input_field.clear()
        self.messageSubmitted.emit(text)

    def set_action_status(self, text: str = "", *, show_stop: bool = False) -> None:
        self.action_status.setText(text)
        self.action_status.setVisible(bool(text))
        self.stop_button.setVisible(show_stop)

    def set_confirmation_pending(self, pending: bool, summary: str = "") -> None:
        if pending:
            self.set_action_status(f"Confirmation required: {summary}", show_stop=False)
            self.confirm_button.show()
            self.cancel_button.show()
        else:
            self.confirm_button.hide()
            self.cancel_button.hide()

    def append_user_message(self, text: str) -> None:
        """Add the user's submitted message to the chat log."""

        self._append_entry("You", text, "#7DD3FC", "#EAFBFF")

    def append_casper_response(self, text: str) -> None:
        """Add a Gemini response or action confirmation as plain text."""

        self._append_entry("Casper", text, "#C4B5FD", "#D9E8FF")

    def append_error_message(self, text: str) -> None:
        """Add a user-safe error message without exposing tracebacks."""

        self._append_entry("Interface", text, "#FCA5A5", "#FCA5A5")

    def set_waiting(self, waiting: bool) -> None:
        """Prevent duplicate sends while a request is being handled."""

        self.input_field.setDisabled(waiting)
        self.send_button.setDisabled(waiting)
        self.send_button.setText("Wait" if waiting else "Send")
        if not waiting:
            self.input_field.setFocus()

    def _append_entry(
        self, name: str, text: str, name_color: str, text_color: str
    ) -> None:
        safe_name = escape(name)
        safe_text = escape(text).replace("\n", "<br>")
        self.chat_log.append(
            "<div style='margin:2px 0;'>"
            f"<span style='color:{name_color}; font-weight:600;'>{safe_name}:</span> "
            f"<span style='color:{text_color};'>{safe_text}</span>"
            "</div>"
        )
        self.chat_log.moveCursor(QTextCursor.MoveOperation.End)

    def set_microphone_enabled(self, enabled: bool) -> None:
        """Update only the visible microphone indicator; no device is opened."""

        if enabled:
            self.mic_pill.setText("MIC ON")
            self.mic_pill.setStyleSheet(
                "color: #EAFBFF; background: rgba(14, 116, 144, 90); "
                "border: 1px solid rgba(125, 211, 252, 150); border-radius: 9px; "
                "padding: 3px 8px; font-size: 9px; font-weight: 700; letter-spacing: 1px;"
            )
            self.mic_status_label.setText("Listening preview · no microphone opened")
            dot_color = "#7DD3FC"
        else:
            self.mic_pill.setText("MIC OFF")
            self.mic_pill.setStyleSheet(
                "color: #8FA6C8; background: rgba(148, 163, 184, 18); "
                "border: 1px solid rgba(148, 163, 184, 48); border-radius: 9px; "
                "padding: 3px 8px; font-size: 9px; font-weight: 700; letter-spacing: 1px;"
            )
            self.mic_status_label.setText("Microphone off · text chat ready")
            dot_color = "#64748B"

        self._status_dot.setStyleSheet(
            f"background: {dot_color}; border-radius: 3px; "
            f"box-shadow: 0 0 6px {dot_color};"
        )
