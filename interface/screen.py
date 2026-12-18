"""On-demand screen capture helpers for Casper."""

from __future__ import annotations

import ctypes
import logging
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QBuffer, QIODevice, QRect
from PySide6.QtGui import QGuiApplication, QImage

logger = logging.getLogger(__name__)

MAX_CAPTURE_DIMENSION = 4096


class ScreenCaptureError(RuntimeError):
    """Raised when a screenshot cannot be captured safely."""


@dataclass(frozen=True, slots=True)
class ScreenInfo:
    """Metadata about an available screen."""

    index: int
    name: str
    x: int
    y: int
    width: int
    height: int
    dpr: float

    @property
    def geometry(self) -> QRect:
        return QRect(self.x, self.y, self.width, self.height)


@dataclass(frozen=True, slots=True)
class Screenshot:
    """In-memory screenshot data. Never written to disk by default."""

    png_bytes: bytes
    width: int
    height: int
    monitor_index: int
    monitor_name: str
    left: int
    top: int
    physical_left: int
    physical_top: int
    physical_width: int
    physical_height: int
    dpr: float

    @property
    def size_label(self) -> str:
        return f"{self.width}x{self.height}"

    @property
    def coordinate_space(self) -> str:
        return "image_pixels_origin_top_left"

    def to_physical_point(self, x: int, y: int) -> tuple[int, int]:
        """Map image-pixel coordinates to physical desktop coordinates."""

        if self.width <= 0 or self.height <= 0:
            raise ScreenCaptureError("Screenshot dimensions are invalid.")
        if not (0 <= x < self.width and 0 <= y < self.height):
            raise ScreenCaptureError(
                f"Coordinates ({x}, {y}) are outside the screenshot ({self.width}x{self.height})."
            )

        scale_x = self.physical_width / self.width
        scale_y = self.physical_height / self.height
        physical_x = self.physical_left + int((x + 0.5) * scale_x)
        physical_y = self.physical_top + int((y + 0.5) * scale_y)

        max_x = self.physical_left + self.physical_width - 1
        max_y = self.physical_top + self.physical_height - 1
        physical_x = min(max(self.physical_left, physical_x), max_x)
        physical_y = min(max(self.physical_top, physical_y), max_y)

        logger.info(
            "Mapped screenshot point (%s,%s) in %sx%s -> desktop (%s,%s) "
            "monitor=%s origin=(%s,%s) phys=%sx%s scale=(%.3f,%.3f)",
            x,
            y,
            self.width,
            self.height,
            physical_x,
            physical_y,
            self.monitor_name,
            self.physical_left,
            self.physical_top,
            self.physical_width,
            self.physical_height,
            scale_x,
            scale_y,
        )
        return physical_x, physical_y

    def from_physical_point(self, x: int, y: int) -> tuple[int, int]:
        """Map a physical desktop point into this screenshot's image pixels."""

        if self.physical_width <= 0 or self.physical_height <= 0:
            raise ScreenCaptureError("Screenshot physical dimensions are invalid.")
        if not (
            self.physical_left <= x < self.physical_left + self.physical_width
            and self.physical_top <= y < self.physical_top + self.physical_height
        ):
            raise ScreenCaptureError(
                f"Desktop point ({x}, {y}) is outside this screenshot's monitor bounds."
            )

        scale_x = self.width / self.physical_width
        scale_y = self.height / self.physical_height
        image_x = min(max(0, int((x - self.physical_left) * scale_x)), self.width - 1)
        image_y = min(max(0, int((y - self.physical_top) * scale_y)), self.height - 1)
        logger.info(
            "Mapped desktop point (%s,%s) -> screenshot point (%s,%s) in %sx%s "
            "monitor=%s origin=(%s,%s) phys=%sx%s scale=(%.3f,%.3f)",
            x,
            y,
            image_x,
            image_y,
            self.width,
            self.height,
            self.monitor_name,
            self.physical_left,
            self.physical_top,
            self.physical_width,
            self.physical_height,
            scale_x,
            scale_y,
        )
        return image_x, image_y


def _ensure_app() -> None:
    if QGuiApplication.instance() is None:
        raise ScreenCaptureError("Screen capture is unavailable before the app starts.")


def list_screens() -> list[ScreenInfo]:
    """Return available monitors without capturing pixels."""

    _ensure_app()
    screens = QGuiApplication.screens() or []
    if not screens:
        raise ScreenCaptureError("No screen was detected.")

    infos: list[ScreenInfo] = []
    for index, screen in enumerate(screens):
        geometry = screen.geometry()
        infos.append(
            ScreenInfo(
                index=index,
                name=str(screen.name() or f"Screen {index + 1}"),
                x=int(geometry.x()),
                y=int(geometry.y()),
                width=int(geometry.width()),
                height=int(geometry.height()),
                dpr=float(screen.devicePixelRatio() or 1.0),
            )
        )
    return infos


def virtual_geometry() -> QRect:
    """Return the combined desktop geometry across monitors."""

    screens = list_screens()
    rect = screens[0].geometry
    for info in screens[1:]:
        rect = rect.united(info.geometry)
    if rect.width() <= 0 or rect.height() <= 0:
        raise ScreenCaptureError("The desktop geometry is invalid.")
    return rect


def _limit_image(image: QImage) -> QImage:
    if image.isNull():
        raise ScreenCaptureError("The captured screenshot was empty.")

    if image.width() > MAX_CAPTURE_DIMENSION or image.height() > MAX_CAPTURE_DIMENSION:
        return image.scaled(
            MAX_CAPTURE_DIMENSION,
            MAX_CAPTURE_DIMENSION,
            aspectRatioMode=1,
            transformMode=1,
        )
    return image


def _encode_png(image: QImage) -> bytes:
    image = _limit_image(image)

    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    try:
        ok = image.save(buffer, "PNG")
    finally:
        buffer.close()
    if not ok:
        raise ScreenCaptureError("Could not encode the screenshot.")

    data = bytes(buffer.data())
    if not data:
        raise ScreenCaptureError("The screenshot did not contain image data.")
    return data


def _win32_to_pyautogui_scale() -> tuple[float, float]:
    try:
        import pyautogui

        user32 = ctypes.windll.user32
        sm_width = int(user32.GetSystemMetrics(78))
        sm_height = int(user32.GetSystemMetrics(79))
        gui_width, gui_height = pyautogui.size()
        gui_width = int(gui_width)
        gui_height = int(gui_height)
        if sm_width > 0 and sm_height > 0 and gui_width > 0 and gui_height > 0:
            return gui_width / sm_width, gui_height / sm_height
    except Exception:
        logger.debug("Could not derive physical coordinate scale", exc_info=True)
    return 1.0, 1.0


def _physical_monitors() -> list[dict[str, int | str]]:
    """Best-effort physical monitor bounds in Windows virtual-desktop coordinates."""

    try:
        user32 = ctypes.windll.user32
        scale_x, scale_y = _win32_to_pyautogui_scale()

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", wintypes.LONG),
                ("top", wintypes.LONG),
                ("right", wintypes.LONG),
                ("bottom", wintypes.LONG),
            ]

        class MONITORINFOEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", RECT),
                ("rcWork", RECT),
                ("dwFlags", wintypes.DWORD),
                ("szDevice", wintypes.WCHAR * 32),
            ]

        monitors: list[dict[str, int | str]] = []

        def _callback(hmonitor, _hdc, _lprect, _lparam):
            info = MONITORINFOEXW()
            info.cbSize = ctypes.sizeof(MONITORINFOEXW)
            if not user32.GetMonitorInfoW(hmonitor, ctypes.byref(info)):
                return 1
            rect = info.rcMonitor
            left = int(rect.left * scale_x)
            top = int(rect.top * scale_y)
            right = int(rect.right * scale_x)
            bottom = int(rect.bottom * scale_y)
            monitors.append(
                {
                    "name": str(info.szDevice),
                    "left": left,
                    "top": top,
                    "right": right,
                    "bottom": bottom,
                    "width": right - left,
                    "height": bottom - top,
                }
            )
            return 1

        enum_proc = ctypes.WINFUNCTYPE(
            wintypes.BOOL,
            wintypes.HMONITOR,
            wintypes.HDC,
            ctypes.POINTER(RECT),
            wintypes.LPARAM,
        )(_callback)
        user32.EnumDisplayMonitors(0, 0, enum_proc, 0)
        return monitors
    except Exception:
        logger.debug("Could not query physical monitor bounds", exc_info=True)
        return []


def _resolve_physical_bounds(screen: Any, geometry: QRect) -> tuple[int, int, int, int]:
    """Resolve physical monitor bounds for a captured Qt screen."""

    dpr = float(screen.devicePixelRatio() or 1.0)
    expected_w = int(round(geometry.width() * dpr))
    expected_h = int(round(geometry.height() * dpr))
    name = str(screen.name() or "")
    monitors = _physical_monitors()

    for monitor in monitors:
        if str(monitor.get("name")) == name:
            return (
                int(monitor["left"]),
                int(monitor["top"]),
                int(monitor["width"]),
                int(monitor["height"]),
            )

    for monitor in monitors:
        if int(monitor["width"]) == expected_w and int(monitor["height"]) == expected_h:
            return (
                int(monitor["left"]),
                int(monitor["top"]),
                int(monitor["width"]),
                int(monitor["height"]),
            )

    return (
        int(round(geometry.x() * dpr)),
        int(round(geometry.y() * dpr)),
        expected_w,
        expected_h,
    )


def primary_physical_bounds() -> tuple[int, int, int, int]:
    """Return physical primary-screen bounds as (left, top, right, bottom)."""

    screens = QGuiApplication.screens() or []
    if screens:
        primary = QGuiApplication.primaryScreen() or screens[0]
        left, top, width, height = _resolve_physical_bounds(primary, primary.geometry())
        if width > 0 and height > 0:
            return left, top, left + width, top + height

    monitors = _physical_monitors()
    if len(monitors) == 1:
        monitor = monitors[0]
        left = int(monitor["left"])
        top = int(monitor["top"])
        right = int(monitor["right"])
        bottom = int(monitor["bottom"])
        if right > left and bottom > top:
            return left, top, right, bottom

    return physical_screen_bounds()


def physical_screen_bounds() -> tuple[int, int, int, int]:
    """Return physical virtual-desktop bounds as (left, top, right, bottom)."""

    monitors = _physical_monitors()
    if monitors:
        left = min(int(item["left"]) for item in monitors)
        top = min(int(item["top"]) for item in monitors)
        right = max(int(item["right"]) for item in monitors)
        bottom = max(int(item["bottom"]) for item in monitors)
        if right > left and bottom > top:
            return left, top, right, bottom

    try:
        import pyautogui

        width, height = pyautogui.size()
        width = int(width)
        height = int(height)
        if width > 0 and height > 0:
            return 0, 0, width, height
    except Exception:
        logger.debug("Could not query PyAutoGUI screen bounds", exc_info=True)
    return -10000, -10000, 10000, 10000


def capture_screen(monitor_index: int | None = None) -> Screenshot:
    """Capture one monitor on demand. No files are written."""

    screens = QGuiApplication.screens() or []
    if not screens:
        raise ScreenCaptureError("No screen was detected.")

    if monitor_index is None:
        primary = QGuiApplication.primaryScreen() or screens[0]
        monitor_index = screens.index(primary)
    if monitor_index < 0 or monitor_index >= len(screens):
        raise ScreenCaptureError("The selected monitor is not available.")

    screen = screens[monitor_index]
    geometry = screen.geometry()
    pixmap = screen.grabWindow(0)
    image = _limit_image(pixmap.toImage())
    png_bytes = _encode_png(image)
    physical_left, physical_top, physical_width, physical_height = _resolve_physical_bounds(
        screen, geometry
    )

    logger.info(
        "Captured screenshot monitor=%s name=%s logical=(%s,%s %sx%s) image=%sx%s physical=(%s,%s %sx%s) dpr=%.2f",
        monitor_index,
        screen.name(),
        geometry.x(),
        geometry.y(),
        geometry.width(),
        geometry.height(),
        image.width(),
        image.height(),
        physical_left,
        physical_top,
        physical_width,
        physical_height,
        float(screen.devicePixelRatio() or 1.0),
    )
    return Screenshot(
        png_bytes=png_bytes,
        width=int(image.width()),
        height=int(image.height()),
        monitor_index=monitor_index,
        monitor_name=str(screen.name() or f"Screen {monitor_index + 1}"),
        left=int(geometry.x()),
        top=int(geometry.y()),
        physical_left=physical_left,
        physical_top=physical_top,
        physical_width=physical_width,
        physical_height=physical_height,
        dpr=float(screen.devicePixelRatio() or 1.0),
    )


def capture_all_screens() -> Screenshot:
    """Capture the full virtual desktop as one image."""

    _ensure_app()
    screens = QGuiApplication.screens() or []
    if not screens:
        raise ScreenCaptureError("No screen was detected.")

    captures: list[tuple[dict[str, int | str], QImage]] = []
    for screen in screens:
        geometry = screen.geometry()
        pixmap = screen.grabWindow(0)
        image = pixmap.toImage()
        left, top, width, height = _resolve_physical_bounds(screen, geometry)
        if image.width() != width or image.height() != height:
            image = image.scaled(width, height, aspectRatioMode=1, transformMode=1)
        captures.append(
            (
                {
                    "name": str(screen.name() or ""),
                    "left": left,
                    "top": top,
                    "width": width,
                    "height": height,
                },
                image,
            )
        )

    min_left = min(int(item[0]["left"]) for item in captures)
    min_top = min(int(item[0]["top"]) for item in captures)
    max_right = max(int(item[0]["left"]) + int(item[0]["width"]) for item in captures)
    max_bottom = max(int(item[0]["top"]) + int(item[0]["height"]) for item in captures)
    total_width = max_right - min_left
    total_height = max_bottom - min_top
    if total_width <= 0 or total_height <= 0:
        raise ScreenCaptureError("The desktop geometry is invalid.")

    image = QImage(total_width, total_height, QImage.Format.Format_ARGB32)
    image.fill(0)

    from PySide6.QtGui import QPainter

    painter = QPainter(image)
    try:
        for meta, shot in captures:
            painter.drawImage(int(meta["left"]) - min_left, int(meta["top"]) - min_top, shot)
    finally:
        painter.end()

    image = _limit_image(image)
    png_bytes = _encode_png(image)
    logger.info(
        "Captured virtual desktop screenshot image=%sx%s physical_origin=(%s,%s)",
        image.width(),
        image.height(),
        min_left,
        min_top,
    )
    return Screenshot(
        png_bytes=png_bytes,
        width=int(image.width()),
        height=int(image.height()),
        monitor_index=-1,
        monitor_name="All screens",
        left=min_left,
        top=min_top,
        physical_left=min_left,
        physical_top=min_top,
        physical_width=total_width,
        physical_height=total_height,
        dpr=1.0,
    )


def capture_region(
    left: int, top: int, width: int, height: int
) -> Screenshot:
    """Capture a physical-desktop region in memory. No files are written."""

    if width <= 0 or height <= 0:
        raise ScreenCaptureError("Screenshot region dimensions must be positive.")
    full = capture_all_screens()
    right = min(
        left + width - 1, full.physical_left + full.physical_width - 1
    )
    bottom = min(
        top + height - 1, full.physical_top + full.physical_height - 1
    )
    start_x, start_y = full.from_physical_point(left, top)
    end_x, end_y = full.from_physical_point(right, bottom)
    image = QImage.fromData(full.png_bytes)
    if image.isNull():
        raise ScreenCaptureError("The captured screenshot could not be decoded.")
    cropped = image.copy(start_x, start_y, end_x - start_x + 1, end_y - start_y + 1)
    if cropped.isNull():
        raise ScreenCaptureError("The requested screenshot region is invalid.")
    png_bytes = _encode_png(cropped)
    physical_width = right - left + 1
    physical_height = bottom - top + 1
    logger.info(
        "Captured screenshot region physical=(%s,%s %sx%s) image=%sx%s",
        left,
        top,
        physical_width,
        physical_height,
        cropped.width(),
        cropped.height(),
    )
    return Screenshot(
        png_bytes=png_bytes,
        width=int(cropped.width()),
        height=int(cropped.height()),
        monitor_index=-1,
        monitor_name="Selected region",
        left=left,
        top=top,
        physical_left=left,
        physical_top=top,
        physical_width=physical_width,
        physical_height=physical_height,
        dpr=1.0,
    )


def screenshot_to_part(screenshot: Screenshot) -> Any:
    """Convert a screenshot to a Gemini image part."""

    from google.genai import types

    return types.Part.from_bytes(data=screenshot.png_bytes, mime_type="image/png")
