"""Native Windows actions and post-action verification for Casper."""

from __future__ import annotations

import ctypes
import logging
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any, Final

from .desktop import DesktopAction, DesktopActionError

logger = logging.getLogger(__name__)

SW_MINIMIZE = 6
SW_MAXIMIZE = 3
SW_RESTORE = 9
WM_CLOSE = 0x0010
CF_UNICODETEXT = 13
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
DWMWA_CLOAKED = 14
COINIT_APARTMENTTHREADED = 0x2
CLSCTX_LOCAL_SERVER = 4


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


_CLSID_MM_DEVICE_ENUMERATOR = _GUID(
    0xBCDE0395,
    0xE52F,
    0x467C,
    (0x8E, 0x3D, 0xC4, 0x57, 0x92, 0x91, 0x69, 0x2E),
)
_IID_IMM_DEVICE_ENUMERATOR = _GUID(
    0xA95664D2,
    0x9614,
    0x4F35,
    (0xA7, 0x46, 0xDE, 0x8D, 0xB6, 0x36, 0x17, 0xE6),
)
_IID_AUDIO_ENDPOINT_VOLUME = _GUID(
    0x5CDF2C82,
    0x841E,
    0x4546,
    (0x97, 0x22, 0x0C, 0xF7, 0x40, 0x78, 0x22, 0x9A),
)


@dataclass(frozen=True, slots=True)
class WindowSnapshot:
    """One top-level window observed during verification."""

    handle: int
    title: str
    class_name: str
    process: str
    rect: tuple[int, int, int, int]
    visible: bool
    iconic: bool
    maximized: bool
    cloaked: bool
    foreground: bool


def _user32() -> Any | None:
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return None
    return windll.user32


def _kernel32() -> Any | None:
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return None
    return windll.kernel32


def _process_name(handle: int) -> str:
    user32 = _user32()
    kernel32 = _kernel32()
    if user32 is None or kernel32 is None or not handle:
        return ""
    try:
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(handle, ctypes.byref(pid))
        if not pid.value:
            return ""
        process = kernel32.OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value
        )
        if not process:
            return ""
        try:
            buffer = ctypes.create_unicode_buffer(260)
            size = wintypes.DWORD(260)
            kernel32.QueryFullProcessImageNameW(process, 0, buffer, ctypes.byref(size))
            return buffer.value.rsplit("\\", 1)[-1].lower()
        finally:
            kernel32.CloseHandle(process)
    except Exception:
        return ""


def window_snapshot() -> tuple[WindowSnapshot, ...]:
    """Capture top-level window state for conservative post-action verification."""

    user32 = _user32()
    if user32 is None:
        return ()
    windows: list[WindowSnapshot] = []

    class RECT(ctypes.Structure):
        _fields_ = [
            ("left", wintypes.LONG),
            ("top", wintypes.LONG),
            ("right", wintypes.LONG),
            ("bottom", wintypes.LONG),
        ]

    try:
        foreground = int(user32.GetForegroundWindow() or 0)
        callback_type = ctypes.WINFUNCTYPE(
            wintypes.BOOL, wintypes.HWND, wintypes.LPARAM
        )

        def collect(handle: int, _param: int) -> int:
            handle = int(handle)
            title_buffer = ctypes.create_unicode_buffer(512)
            class_buffer = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(handle, title_buffer, len(title_buffer))
            user32.GetClassNameW(handle, class_buffer, len(class_buffer))
            rect = RECT()
            user32.GetWindowRect(handle, ctypes.byref(rect))
            cloaked = 0
            try:
                value = ctypes.c_int(0)
                result = ctypes.windll.dwmapi.DwmGetWindowAttribute(
                    handle,
                    DWMWA_CLOAKED,
                    ctypes.byref(value),
                    ctypes.sizeof(value),
                )
                if result == 0:
                    cloaked = value.value
            except Exception:
                pass
            windows.append(
                WindowSnapshot(
                    handle=handle,
                    title=title_buffer.value,
                    class_name=class_buffer.value,
                    process=_process_name(handle),
                    rect=(rect.left, rect.top, rect.right, rect.bottom),
                    visible=bool(user32.IsWindowVisible(handle)),
                    iconic=bool(user32.IsIconic(handle)),
                    maximized=bool(user32.IsZoomed(handle)),
                    cloaked=bool(cloaked),
                    foreground=handle == foreground,
                )
            )
            return 1

        user32.EnumWindows(callback_type(collect), 0)
    except Exception:
        logger.debug("Window snapshot failed", exc_info=True)
        return ()
    return tuple(windows)


def _new_windows(
    before: tuple[WindowSnapshot, ...], after: tuple[WindowSnapshot, ...]
) -> list[WindowSnapshot]:
    known = {item.handle for item in before}
    return [item for item in after if item.handle not in known]


def _foreground(
    windows: tuple[WindowSnapshot, ...],
) -> WindowSnapshot | None:
    for item in windows:
        if item.foreground:
            return item
    return None


def _matches(item: WindowSnapshot, tokens: tuple[str, ...]) -> bool:
    text = f"{item.title} {item.class_name} {item.process}".lower()
    return any(token in text for token in tokens)


_VERIFICATION_TOKENS: Final = {
    "quick_settings": (
        "quick setting",
        "quicksettings",
        "actioncenter",
        "notification",
        "shell experience",
        "systemsettings",
        "windows.ui.core",
    ),
    "notification_center": (
        "notification",
        "actioncenter",
        "shell experience",
        "windows.ui.core",
    ),
    "task_view": (
        "taskview",
        "virtualdesktop",
        "shell experience",
        "windows.ui.core",
        "explorer",
    ),
    "start_menu": (
        "start",
        "shell experience",
        "windows.ui.core",
        "explorer",
    ),
    "file_explorer": ("cabinetwclass", "explorer"),
    "run_dialog": ("#32770", "run"),
    "settings": ("systemsettings", "settings"),
}


def _verify_new_window(
    action: DesktopAction,
    before: tuple[WindowSnapshot, ...],
    after: tuple[WindowSnapshot, ...],
    tokens: tuple[str, ...],
    success_text: str,
) -> tuple[bool, str]:
    current_foreground = _foreground(after)
    previous_foreground = _foreground(before)
    candidates = [item for item in _new_windows(before, after) if item.visible or item.cloaked]
    if current_foreground is not None and (
        previous_foreground is None
        or current_foreground.handle != previous_foreground.handle
    ):
        candidates.append(current_foreground)
    if any(_matches(item, tokens) for item in candidates):
        return True, success_text
    return False, "Windows did not expose a verifiable window change for this action."


def verify_action_effect(
    action: DesktopAction, before: tuple[WindowSnapshot, ...]
) -> tuple[bool, str]:
    """Check a deterministic action's real effect after execution."""

    if not action.verification:
        return True, ""
    after = window_snapshot()
    if not after and not before:
        return True, "Action sent; native window verification was unavailable."

    verification = action.verification
    previous_fg = _foreground(before)
    current_fg = _foreground(after)

    if verification == "window_switch":
        if previous_fg and current_fg and previous_fg.handle != current_fg.handle:
            return True, "Switched to the next open window."
        return False, "The foreground window did not change."

    if verification in _VERIFICATION_TOKENS:
        return _verify_new_window(
            action,
            before,
            after,
            _VERIFICATION_TOKENS[verification],
            action.summary,
        )

    if verification == "show_desktop":
        if current_fg and current_fg.class_name in {"Progman", "WorkerW"}:
            return True, action.summary
        if previous_fg:
            after_previous = next(
                (item for item in after if item.handle == previous_fg.handle), None
            )
            if after_previous is not None and after_previous.iconic:
                return True, action.summary
        return False, "Windows did not confirm that the desktop was shown."

    if verification in {"snap_left", "snap_right", "minimize_window", "maximize_window", "restore_window"}:
        if not previous_fg:
            return False, "No active window was available to verify."
        changed = next(
            (item for item in after if item.handle == previous_fg.handle), None
        )
        if changed is None:
            return False, "The active window disappeared before verification."
        if verification in {"snap_left", "snap_right"} and changed.rect != previous_fg.rect:
            return True, action.summary
        if verification == "minimize_window" and changed.iconic:
            return True, action.summary
        if verification == "maximize_window" and changed.maximized:
            return True, action.summary
        if verification == "restore_window" and not changed.iconic and not changed.maximized:
            return True, action.summary
        return False, "The active window state did not change as expected."

    return True, ""


def _release(com_interface: ctypes.c_void_p) -> None:
    if not com_interface:
        return
    try:
        vtable = ctypes.cast(com_interface, ctypes.POINTER(ctypes.c_void_p)).contents
        release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtable[2])
        release(com_interface)
    except Exception:
        pass


def _audio_endpoint() -> ctypes.c_void_p | None:
    ole32 = getattr(ctypes, "windll", None)
    if ole32 is None:
        return None
    try:
        co_initialize = ole32.ole32.CoInitializeEx
        initialized = co_initialize(None, COINIT_APARTMENTTHREADED)
        enumerator = ctypes.c_void_p()
        result = ole32.ole32.CoCreateInstance(
            ctypes.byref(_CLSID_MM_DEVICE_ENUMERATOR),
            None,
            CLSCTX_LOCAL_SERVER,
            ctypes.byref(_IID_IMM_DEVICE_ENUMERATOR),
            ctypes.byref(enumerator),
        )
        if result != 0 or not enumerator.value:
            return None
        enum_vtable = ctypes.cast(
            enumerator, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))
        ).contents
        get_device = ctypes.WINFUNCTYPE(
            ctypes.c_long,
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_void_p),
        )(enum_vtable[4])
        device = ctypes.c_void_p()
        result = get_device(enumerator, 0, 0, ctypes.byref(device))
        _release(enumerator)
        if result != 0 or not device.value:
            return None
        device_vtable = ctypes.cast(
            device, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))
        ).contents
        activate = ctypes.WINFUNCTYPE(
            ctypes.c_long,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        )(device_vtable[3])
        endpoint = ctypes.c_void_p()
        result = activate(
            device,
            ctypes.byref(_IID_AUDIO_ENDPOINT_VOLUME),
            CLSCTX_LOCAL_SERVER,
            None,
            ctypes.byref(endpoint),
        )
        _release(device)
        if result != 0 or not endpoint.value:
            return None
        return endpoint
    except Exception:
        logger.debug("Audio endpoint lookup failed", exc_info=True)
        return None


def _audio_method(endpoint: ctypes.c_void_p, index: int, signature: Any) -> Any:
    vtable = ctypes.cast(endpoint, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return signature(vtable[index])


def _set_volume_percent(percent: int) -> bool:
    endpoint = _audio_endpoint()
    if endpoint is None:
        return False
    try:
        setter = _audio_method(
            endpoint,
            9,
            ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.c_float, ctypes.c_void_p
            ),
        )
        muted_setter = _audio_method(
            endpoint,
            11,
            ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.c_bool, ctypes.c_void_p
            ),
        )
        result = muted_setter(endpoint, False, None)
        if result != 0:
            return False
        result = setter(endpoint, float(percent) / 100.0, None)
        return result == 0
    finally:
        _release(endpoint)


def _set_mute(muted: bool) -> bool:
    endpoint = _audio_endpoint()
    if endpoint is None:
        return False
    try:
        setter = _audio_method(
            endpoint,
            11,
            ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.c_bool, ctypes.c_void_p
            ),
        )
        return setter(endpoint, muted, None) == 0
    finally:
        _release(endpoint)


class _PHYSICAL_MONITOR(ctypes.Structure):
    _fields_ = [
        ("handle", wintypes.HANDLE),
        ("description", wintypes.WCHAR * 128),
    ]


def _physical_monitors() -> list[Any]:
    dxva2 = getattr(getattr(ctypes, "windll", None), "dxva2", None)
    user32 = _user32()
    if dxva2 is None or user32 is None:
        return []
    monitors: list[Any] = []

    class RECT(ctypes.Structure):
        _fields_ = [
            ("left", wintypes.LONG),
            ("top", wintypes.LONG),
            ("right", wintypes.LONG),
            ("bottom", wintypes.LONG),
        ]

    callback_type = ctypes.WINFUNCTYPE(
        wintypes.BOOL,
        wintypes.HMONITOR,
        wintypes.HDC,
        ctypes.POINTER(RECT),
        wintypes.LPARAM,
    )

    def collect(monitor: int, _hdc: int, _rect: Any, _param: int) -> int:
        count = wintypes.DWORD()
        dxva2.GetNumberOfPhysicalMonitorsFromHMONITOR(monitor, ctypes.byref(count))
        if not count.value:
            return 1
        physical = (_PHYSICAL_MONITOR * count.value)()
        if dxva2.GetPhysicalMonitorsFromHMONITOR(
            monitor, count.value, physical
        ):
            monitors.extend(list(physical))
        return 1

    try:
        user32.EnumDisplayMonitors(0, 0, callback_type(collect), 0)
    except Exception:
        logger.debug("Physical monitor enumeration failed", exc_info=True)
    return monitors


def _brightness_state() -> tuple[int, int, int] | None:
    dxva2 = getattr(getattr(ctypes, "windll", None), "dxva2", None)
    if dxva2 is None:
        return None
    for monitor in _physical_monitors():
        minimum = wintypes.DWORD()
        current = wintypes.DWORD()
        maximum = wintypes.DWORD()
        result = dxva2.GetMonitorBrightness(
            monitor.handle,
            ctypes.byref(minimum),
            ctypes.byref(current),
            ctypes.byref(maximum),
        )
        if result and maximum.value > minimum.value:
            return minimum.value, current.value, maximum.value
    return None


def _set_brightness_percent(percent: int) -> bool:
    state = _brightness_state()
    if state is None:
        return False
    minimum, _current, maximum = state
    value = minimum + int((maximum - minimum) * (percent / 100.0))
    dxva2 = getattr(getattr(ctypes, "windll", None), "dxva2", None)
    if dxva2 is None:
        return False
    for monitor in _physical_monitors():
        if dxva2.SetMonitorBrightness(monitor.handle, wintypes.DWORD(value)):
            return True
    return False


def _read_clipboard_text() -> str:
    user32 = _user32()
    kernel32 = _kernel32()
    if user32 is None or kernel32 is None:
        raise DesktopActionError("Clipboard access is unavailable.")
    if not user32.OpenClipboard(0):
        raise DesktopActionError("Could not open the clipboard.")
    try:
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            raise DesktopActionError("The clipboard does not contain text.")
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            raise DesktopActionError("Could not read the clipboard.")
        try:
            text = ctypes.wstring_at(pointer)
        finally:
            kernel32.GlobalUnlock(handle)
        return text
    finally:
        user32.CloseClipboard()


def _clear_clipboard() -> None:
    user32 = _user32()
    if user32 is None:
        raise DesktopActionError("Clipboard access is unavailable.")
    if not user32.OpenClipboard(0):
        raise DesktopActionError("Could not open the clipboard.")
    try:
        if not user32.EmptyClipboard():
            raise DesktopActionError("Could not clear the clipboard.")
    finally:
        user32.CloseClipboard()


def _foreground_handle() -> int | None:
    user32 = _user32()
    if user32 is None:
        return None
    handle = int(user32.GetForegroundWindow() or 0)
    return handle or None


def _manage_window(operation: str) -> None:
    handle = _foreground_handle()
    user32 = _user32()
    if handle is None or user32 is None:
        raise DesktopActionError("No active window was available.")
    if operation == "close_window":
        if not user32.PostMessageW(handle, WM_CLOSE, 0, 0):
            raise DesktopActionError("Could not close the active window.")
        return
    actions = {
        "minimize_window": SW_MINIMIZE,
        "maximize_window": SW_MAXIMIZE,
        "restore_window": SW_RESTORE,
    }
    if operation not in actions:
        raise DesktopActionError(f"Window operation is not allowed: {operation}")
    user32.ShowWindow(handle, actions[operation])


def execute_windows_action(action: DesktopAction) -> str | None:
    """Execute one locally trusted Windows operation."""

    operation = action.operation
    if operation == "start_menu":
        import pyautogui

        pyautogui.FAILSAFE = True
        pyautogui.press("win")
        return None

    if operation == "close_window":
        _manage_window(operation)
        return None

    if operation in {"minimize_window", "maximize_window", "restore_window"}:
        _manage_window(operation)
        return None

    if operation == "read_clipboard":
        return _read_clipboard_text()

    if operation == "clear_clipboard":
        _clear_clipboard()
        return None

    if operation in {"volume_up", "volume_down", "volume_mute"}:
        import pyautogui

        pyautogui.FAILSAFE = True
        key = {
            "volume_up": "volumeup",
            "volume_down": "volumedown",
            "volume_mute": "volumemute",
        }[operation]
        pyautogui.press(key)
        return None

    if operation in {"mute", "unmute", "set_volume"}:
        if operation == "set_volume":
            try:
                percent = int(action.value)
            except ValueError:
                raise DesktopActionError("Volume percentage is missing.")
            if not 0 <= percent <= 100:
                raise DesktopActionError("Volume percentage must be between 0 and 100.")
            if not _set_volume_percent(percent):
                raise DesktopActionError("This audio device does not support setting volume.")
            return None
        if not _set_mute(operation == "mute"):
            raise DesktopActionError("This audio device does not support setting mute state.")
        return None

    if operation in {"brightness_up", "brightness_down", "set_brightness"}:
        state = _brightness_state()
        if state is None:
            raise DesktopActionError("This display does not support brightness control.")
        minimum, current, maximum = state
        if operation == "set_brightness":
            try:
                percent = int(action.value)
            except ValueError:
                raise DesktopActionError("Brightness percentage is missing.")
            if not 0 <= percent <= 100:
                raise DesktopActionError("Brightness percentage must be between 0 and 100.")
            target = minimum + int((maximum - minimum) * (percent / 100.0))
        else:
            step = max(1, (maximum - minimum) // 10)
            delta = step if operation == "brightness_up" else -step
            target = min(maximum, max(minimum, current + delta))
        dxva2 = getattr(getattr(ctypes, "windll", None), "dxva2", None)
        if dxva2 is None:
            raise DesktopActionError("Brightness control is unavailable on this device.")
        for monitor in _physical_monitors():
            if dxva2.SetMonitorBrightness(monitor.handle, wintypes.DWORD(target)):
                return None
        raise DesktopActionError("This display did not accept the brightness change.")

    if operation in {"screenshot", "capture_region"}:
        raise DesktopActionError("Screenshots must be captured by the main window thread.")

    raise DesktopActionError(f"Windows operation is not allowed: {operation}")
