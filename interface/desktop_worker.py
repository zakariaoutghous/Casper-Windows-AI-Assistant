"""Background worker for screen understanding and validated desktop actions."""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass

from PySide6.QtCore import QObject, Signal, Slot

from .desktop import (
    DesktopAction,
    DesktopActionError,
    DesktopStoppedError,
    EmergencyStop,
    execute_action,
    request_needs_confirmation,
)
from .gemini import GeminiSession
from .planner import DesktopPlan, DesktopPlanError, DesktopPlanner
from .screen import ScreenCaptureError, Screenshot
from .windows_control import verify_action_effect, window_snapshot

logger = logging.getLogger(__name__)


class DesktopPlanExecutionError(RuntimeError):
    """Raised when a validated plan cannot be executed safely."""


@dataclass
class PendingConfirmation:
    plan: DesktopPlan
    message: str
    screenshot: Screenshot | None


class DesktopTaskWorker(QObject):
    """Plan and optionally execute desktop actions off the UI thread."""

    status = Signal(str)
    capture_requested = Signal()
    region_capture_requested = Signal(object)
    focus_requested = Signal(int)
    plan_needs_confirmation = Signal(object)
    result_ready = Signal(str)
    error_ready = Signal(str)
    finished = Signal()

    def __init__(
        self,
        planner: DesktopPlanner,
        session: GeminiSession,
        message: str,
        screenshot: Screenshot | None,
        stop: EmergencyStop,
        confirm_sensitive: bool = False,
        approved_plan: DesktopPlan | None = None,
        focus_hwnd: int | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._planner = planner
        self._session = session
        self._message = message
        self._screenshot = screenshot
        self._stop = stop
        self._confirm_sensitive = confirm_sensitive
        self._approved_plan = approved_plan
        self._capture_event = threading.Event()
        self._captured_screenshot: Screenshot | None = None
        self._capture_error: str = ""
        self._focus_hwnd = focus_hwnd
        self._focus_event = threading.Event()
        self._focus_ok = False

    @property
    def screenshot(self) -> Screenshot | None:
        return self._screenshot

    def provide_capture(self, screenshot: Screenshot | None, error: str = "") -> None:
        """Called by UI thread after fulfilling a capture request."""

        self._captured_screenshot = screenshot
        self._capture_error = error
        self._capture_event.set()

    def provide_focus(self, ok: bool) -> None:
        """Called by the UI thread after restoring target focus."""

        self._focus_ok = bool(ok)
        self._focus_event.set()

    def cancel_wait(self) -> None:
        """Unblock any pending capture or focus wait."""

        self._capture_error = "Desktop actions stopped by the user."
        self._capture_event.set()
        self._focus_ok = False
        self._focus_event.set()

    def _ensure_focus(self) -> None:
        if not self._focus_hwnd:
            raise DesktopPlanExecutionError(
                "Click the intended text field first, then send the typing request again."
            )
        self._focus_event.clear()
        self._focus_ok = False
        self.focus_requested.emit(int(self._focus_hwnd))
        if not self._focus_event.wait(timeout=3):
            raise DesktopPlanExecutionError("Timed out while focusing the target window.")
        if not self._focus_ok:
            raise DesktopPlanExecutionError(
                "Could not focus the target window. Click the intended text field first."
            )

    def _capture_fresh(
        self, region: tuple[int, int, int, int] | None = None
    ) -> Screenshot:
        self._capture_event.clear()
        self._captured_screenshot = None
        self._capture_error = ""
        if region is None:
            self.capture_requested.emit()
        else:
            self.region_capture_requested.emit(region)
        if not self._capture_event.wait(timeout=10):
            raise DesktopPlanExecutionError("Timed out waiting for a fresh screenshot.")
        if self._capture_error:
            raise DesktopPlanExecutionError(self._capture_error)
        if self._captured_screenshot is None:
            raise DesktopPlanExecutionError("Fresh screenshot capture failed.")
        return self._captured_screenshot

    def _store_text_exchange(self, reply: str, include_image: bool) -> None:
        user = self._session.build_user_content(
            self._message,
            image_png=self._screenshot.png_bytes if include_image and self._screenshot else None,
        )
        self._session.record_exchange(user, reply)

    @Slot()
    def run(self) -> None:
        try:
            if self._approved_plan is not None:
                self._execute_plan(self._approved_plan)
                return

            self.status.emit("Analyzing request...")
            plan = self._planner.plan(
                self._message,
                screenshot=self._screenshot,
                history=self._session.history,
            )

            if plan.kind == "describe":
                self._store_text_exchange(plan.summary, include_image=True)
                self.result_ready.emit(plan.summary)
                return

            if plan.kind == "chat":
                self._store_text_exchange(plan.summary, include_image=False)
                self.result_ready.emit(plan.summary)
                return

            if plan.kind in {"clarify", "refuse"}:
                self.result_ready.emit(plan.summary)
                return

            if plan.kind == "actions":
                needs_confirmation = plan.requires_confirmation or request_needs_confirmation(
                    self._message
                )
                if needs_confirmation and not self._confirm_sensitive:
                    self.plan_needs_confirmation.emit(plan)
                    return
                self._execute_plan(plan)
                return

            raise DesktopPlanError("Unsupported desktop plan.")
        except DesktopStoppedError as error:
            self.error_ready.emit(str(error))
        except (
            DesktopPlanError,
            DesktopActionError,
            ScreenCaptureError,
            DesktopPlanExecutionError,
        ) as error:
            self.error_ready.emit(str(error))
        except Exception:
            logger.exception("Desktop task failed")
            self.error_ready.emit("The desktop task could not be completed.")
        finally:
            self.finished.emit()

    def _execute_plan(self, plan: DesktopPlan) -> None:
        if not plan.actions:
            raise DesktopPlanError("No desktop actions were provided.")

        messages: list[str] = []
        total = len(plan.actions)
        for index, action in enumerate(plan.actions, start=1):
            self._stop.raise_if_stopped()
            self.status.emit(f"Action {index}/{total}: {action.summary()}")

            if (
                action.type in {"click", "double_click", "right_click", "move", "drag"}
                and not action.skip_visual_verification
            ):
                self.status.emit(f"Checking target before action {index}/{total}...")
                fresh = self._capture_fresh()
                ok, reason = self._planner.verify_target(fresh, action, self._message)
                if not ok:
                    raise DesktopPlanExecutionError(
                        f"Stopped before action {index}: target not confirmed. {reason}"
                    )
                self._stop.raise_if_stopped()

            if action.type in {"type_text", "press_key", "hotkey"} and action.requires_focus:
                self.status.emit(f"Focusing target before action {index}/{total}...")
                self._ensure_focus()
                self._stop.raise_if_stopped()

            if action.type == "screenshot_action":
                region: tuple[int, int, int, int] | None = None
                if action.value:
                    try:
                        parts = tuple(int(part) for part in action.value.split(","))
                    except ValueError:
                        raise DesktopPlanExecutionError("Screenshot region is invalid.")
                    if len(parts) != 4:
                        raise DesktopPlanExecutionError("Screenshot region is invalid.")
                    region = parts
                shot = self._capture_fresh(region)
                messages.append(
                    f"Screenshot captured in memory ({shot.width}x{shot.height}). No file was saved."
                )
                continue

            before = window_snapshot() if action.verification else ()
            self.status.emit(f"Executing {index}/{total}: {action.summary()}")
            executed_message = execute_action(action, stop=self._stop)
            if action.verification:
                verified, reason = verify_action_effect(action, before)
                if not verified:
                    raise DesktopPlanExecutionError(
                        f"Stopped after action {index}: {reason}"
                    )
                if reason:
                    messages.append(reason)
                elif executed_message:
                    messages.append(executed_message)
                else:
                    messages.append(action.summary())
            elif executed_message or action.type in {
                "window_action",
                "clipboard_action",
                "volume_action",
                "brightness_action",
            }:
                messages.append(executed_message or action.summary())

        if not messages and any(action.type == "type_text" for action in plan.actions):
            confirmation = "Typed the requested text into the focused field."
        elif messages:
            confirmation = " ".join(dict.fromkeys(messages))
        else:
            confirmation = plan.summary or "Desktop actions completed."

        if any(action.skip_history for action in plan.actions):
            self._store_text_exchange(
                "Requested clipboard text was shown on screen.",
                include_image=False,
            )
        else:
            self._store_text_exchange(confirmation, include_image=False)
        self.result_ready.emit(confirmation)
