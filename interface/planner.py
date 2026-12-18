"""Gemini planning for on-demand screen understanding and desktop actions."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field, replace
from typing import Any, Final

from google import genai
from google.genai import types

from .desktop import DesktopAction, MAX_ACTIONS, request_needs_confirmation, validate_plan_actions
from .gemini import REQUEST_TIMEOUT_MS, GeminiConfig, _extract_text, describe_error
from .screen import (
    ScreenCaptureError,
    Screenshot,
    primary_physical_bounds,
    screenshot_to_part,
)
from .windows_intents import parse_windows_intent

logger = logging.getLogger(__name__)

MAX_PLAN_TOKENS: Final[int] = 1024

PLANNER_PROMPT: Final[str] = (
    "You are Casper's desktop planning brain. Return structured JSON only. "
    "You may be given a Windows screenshot. Never return Python, shell, PowerShell, "
    "or executable code. Never invent hidden UI. If the target is not clearly "
    "visible, return kind='clarify' or kind='refuse'. "
    "Use kind='describe' for screen questions. "
    "Use kind='actions' only for explicit, safe desktop actions the local app can "
    "execute with this allowlist: move, click, double_click, right_click, scroll, "
    "drag, type_text, press_key, hotkey, wait. "
    "Use kind='chat' for normal conversation. "
    "Coordinate convention: x,y are PIXELS in the PROVIDED SCREENSHOT IMAGE, origin "
    "(0,0) is the TOP-LEFT of that screenshot image, x increases right, y increases "
    "down. Use the screenshot's pixel dimensions/metadata exactly; do not use "
    "normalized coordinates and do not use a different screen's coordinate space. "
    "Set coordinate_space='image_pixels_origin_top_left' for pointer coordinates. "
    "When no screenshot is provided and the user explicitly asks to type text or press "
    "keys, return kind='actions' with only type_text/press_key/hotkey/wait actions; "
    "never reply that direct typing is impossible. "
    "For type_text, return a type_text action with the exact user-requested text "
    "when the text is ordinary and non-sensitive; if the intended input target is "
    "ambiguous or not focused, return kind='clarify' asking the user to focus the "
    "target field/window first. "
    "Prefer few actions. Do not include passwords, API keys, or secrets. "
    "Set requires_confirmation=true for sending messages, deleting files, purchases, "
    "submitting forms, security/settings changes, or any sensitive/irreversible step. "
    "For non-action kinds, actions must be empty."
)

ACTION_SCHEMA = types.Schema(
    type=types.Type.OBJECT,
    properties={
        "type": types.Schema(
            type=types.Type.STRING,
            enum=[
                "move",
                "click",
                "double_click",
                "right_click",
                "scroll",
                "drag",
                "type_text",
                "press_key",
                "hotkey",
                "wait",
            ],
        ),
        "x": types.Schema(type=types.Type.INTEGER),
        "y": types.Schema(type=types.Type.INTEGER),
        "x2": types.Schema(type=types.Type.INTEGER),
        "y2": types.Schema(type=types.Type.INTEGER),
        "button": types.Schema(type=types.Type.STRING, enum=["left", "right", "middle"]),
        "amount": types.Schema(type=types.Type.INTEGER),
        "text": types.Schema(type=types.Type.STRING),
        "key": types.Schema(type=types.Type.STRING),
        "keys": types.Schema(type=types.Type.ARRAY, items=types.Schema(type=types.Type.STRING)),
        "ms": types.Schema(type=types.Type.INTEGER),
        "duration": types.Schema(type=types.Type.NUMBER),
        "target_description": types.Schema(type=types.Type.STRING),
        "coordinate_space": types.Schema(
            type=types.Type.STRING,
            enum=["image_pixels_origin_top_left", "physical_desktop"],
        ),
    },
    required=["type"],
)

PLAN_SCHEMA = types.Schema(
    type=types.Type.OBJECT,
    properties={
        "kind": types.Schema(
            type=types.Type.STRING,
            enum=["describe", "actions", "clarify", "refuse", "chat"],
        ),
        "summary": types.Schema(type=types.Type.STRING),
        "requires_confirmation": types.Schema(type=types.Type.BOOLEAN),
        "sensitive_reason": types.Schema(type=types.Type.STRING),
        "actions": types.Schema(type=types.Type.ARRAY, items=ACTION_SCHEMA),
    },
    required=["kind", "summary", "requires_confirmation", "actions"],
)


class DesktopPlanError(RuntimeError):
    """Raised when a desktop plan is missing or unsafe."""


@dataclass(frozen=True, slots=True)
class DesktopPlan:
    """Validated plan returned by Gemini."""

    kind: str
    summary: str
    requires_confirmation: bool
    sensitive_reason: str = ""
    actions: list[DesktopAction] = field(default_factory=list)


def _parse_json(text: str) -> dict[str, Any]:
    clean = text.strip()
    if clean.startswith("```"):
        lines = clean.splitlines()
        if len(lines) >= 3 and lines[-1].strip() == "```":
            clean = "\n".join(lines[1:-1]).strip()
    try:
        payload = json.loads(clean)
    except json.JSONDecodeError as error:
        logger.error("Desktop plan JSON parsing failed: %s", type(error).__name__)
        raise DesktopPlanError("Gemini returned an invalid desktop plan.") from error
    if not isinstance(payload, dict):
        raise DesktopPlanError("Gemini returned an invalid desktop plan.")
    return payload


def _coordinate_number(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DesktopPlanError(f"Gemini returned an invalid {name} coordinate.")
    return int(value)


def _map_coordinate_pair(
    payload: dict[str, Any],
    x_key: str,
    y_key: str,
    screenshot: Screenshot,
) -> None:
    if x_key not in payload and y_key not in payload:
        return
    if x_key not in payload or y_key not in payload:
        raise DesktopPlanError("Gemini returned an incomplete coordinate pair.")
    raw_x = _coordinate_number(payload[x_key], x_key)
    raw_y = _coordinate_number(payload[y_key], y_key)
    physical_x, physical_y = screenshot.to_physical_point(raw_x, raw_y)
    payload[x_key] = physical_x
    payload[y_key] = physical_y


def _map_action_coordinates(
    payload: dict[str, Any],
    screenshot: Screenshot | None,
) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise DesktopPlanError("Gemini returned an invalid desktop action.")

    mapped = dict(payload)
    default_space = (
        "image_pixels_origin_top_left" if screenshot is not None else "physical_desktop"
    )
    coordinate_space = str(mapped.get("coordinate_space") or default_space)
    if coordinate_space not in {"image_pixels_origin_top_left", "physical_desktop"}:
        raise DesktopPlanError("Gemini returned an unsupported coordinate space.")

    has_coordinates = any(
        key in mapped for key in ("x", "y", "x1", "y1", "x2", "y2")
    )
    if has_coordinates and coordinate_space == "image_pixels_origin_top_left":
        if screenshot is None:
            raise DesktopPlanError("Screenshot coordinates were returned without a screenshot.")
        start_x = "x1" if "x1" in mapped else "x"
        start_y = "y1" if "y1" in mapped else "y"
        _map_coordinate_pair(mapped, start_x, start_y, screenshot)
        _map_coordinate_pair(mapped, "x2", "y2", screenshot)

    mapped["coordinate_space"] = "physical_desktop"
    return mapped


def validate_plan(
    payload: dict[str, Any],
    user_message: str = "",
    screenshot: Screenshot | None = None,
    allow_physical_coordinates: bool = False,
    allow_local_actions: bool = False,
) -> DesktopPlan:
    kind = payload.get("kind")
    summary = str(payload.get("summary") or "").strip()
    requires_confirmation = bool(payload.get("requires_confirmation", False))
    sensitive_reason = str(payload.get("sensitive_reason") or "").strip()
    raw_actions = payload.get("actions", [])

    if kind not in {"describe", "actions", "clarify", "refuse", "chat"}:
        raise DesktopPlanError("Gemini returned an unsupported desktop plan.")
    if not summary:
        raise DesktopPlanError("Gemini returned an incomplete desktop plan.")
    if not isinstance(raw_actions, list):
        raise DesktopPlanError("Gemini returned invalid desktop actions.")
    if len(raw_actions) > MAX_ACTIONS:
        raise DesktopPlanError("The desktop plan has too many actions.")

    actions: list[DesktopAction] = []
    if kind == "actions":
        mapped_actions = [_map_action_coordinates(item, screenshot) for item in raw_actions]
        for item in mapped_actions:
            action_type = str(item.get("type") or "").strip().lower()
            if (
                screenshot is None
                and not allow_physical_coordinates
                and action_type in {
                    "move",
                    "click",
                    "double_click",
                    "right_click",
                    "drag",
                }
            ):
                raise DesktopPlanError("Screen analysis is required for pointer actions.")
        actions = validate_plan_actions(mapped_actions, trusted=allow_local_actions)
        if not actions:
            raise DesktopPlanError("No desktop actions were provided.")
    elif raw_actions:
        raise DesktopPlanError("Gemini returned actions for a non-action response.")

    if request_needs_confirmation(user_message) and kind == "actions":
        requires_confirmation = True
        if not sensitive_reason:
            sensitive_reason = "The request may be sensitive or irreversible."

    if kind in {"clarify", "refuse"} and requires_confirmation:
        requires_confirmation = False

    return DesktopPlan(
        kind=kind,
        summary=summary,
        requires_confirmation=requires_confirmation,
        sensitive_reason=sensitive_reason,
        actions=actions,
    )


TYPING_COMMAND_PREFIXES: Final[tuple[str, ...]] = (
    "type the following text",
    "type the following",
    "type this text",
    "type this",
    "type text",
    "type",
    "écris le texte suivant",
    "ecris le texte suivant",
    "écris",
    "ecris",
    "ktab",
    "wrek",
)


def _extract_typing_text(message: str) -> str | None:
    clean = message.strip()
    lowered = clean.lower()
    for prefix in TYPING_COMMAND_PREFIXES:
        if not lowered.startswith(prefix):
            continue
        tail = lowered[len(prefix) :]
        if tail and not tail[0].isspace() and tail[0] not in ":;,\"'“":
            continue
        text = clean[len(prefix) :].strip()
        if text.startswith(":"):
            text = text[1:].strip()
        if (
            len(text) >= 2
            and text[0] in "\"'“"
            and text[-1] in "\"'”"
        ):
            return text[1:-1]
        if text.endswith(".") and not text.endswith(".."):
            text = text[:-1].rstrip()
        return text
    return None


def build_typing_plan(message: str) -> DesktopPlan | None:
    """Build a deterministic plan for ordinary typing into the focused field."""

    text = _extract_typing_text(message)
    if text is None:
        return None
    return validate_plan(
        {
            "kind": "actions",
            "summary": "Type the requested text into the focused field.",
            "requires_confirmation": False,
            "actions": [
                {
                    "type": "type_text",
                    "text": text,
                    "target_description": "currently focused field",
                    "coordinate_space": "physical_desktop",
                }
            ],
        },
        user_message=message,
    )


_CENTER_MOUSE_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?P<action>move|moved|put|place|position|set|send|go|drag|click|double[- ]?click|right[- ]?click)?\s*"
    r"(?:the\s+)?(?:mouse|cursor|pointer)\s+"
    r"(?:to|at|onto|towards?)\s+"
    r"(?:the\s+|my\s+)?(?:exact\s+|dead\s+)?(?:center|centre|middle)\b"
    r"(?:\s+of\s+(?:the\s+|my\s+)?(?:screen|display|desktop))?",
    re.IGNORECASE,
)

_CENTER_MOUSE_DIRECT_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:center|centre|centers|centres)\s+(?:the\s+)?(?:mouse|cursor|pointer)\b",
    re.IGNORECASE,
)

_POINTER_ACTION_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?P<action1>move|moved|put|place|position|set|send|drag)\s+(?:the\s+)?(?:mouse|cursor|pointer)\b"
    r"|\b(?P<action2>mouse|cursor|pointer)\s+(?:to|at)\b"
    r"|\b(?P<action3>move|go)\s+to\b"
    r"|\b(?P<action4>click|double[- ]?click|right[- ]?click)\s+(?:at|on)\b",
    re.IGNORECASE,
)

_COORD_PAIR_RE: Final[re.Pattern[str]] = re.compile(
    r"\bx\s*[:=]?\s*(-?\d+)\s*(?:,|;|\s)\s*y\s*[:=]?\s*(-?\d+)\b"
    r"|\(\s*(-?\d+)\s*,\s*(-?\d+)\s*\)"
    r"|\b(-?\d+)\s*,\s*(-?\d+)\b",
    re.IGNORECASE,
)


def _normalize_pointer_action(raw_action: str | None) -> str:
    action = (raw_action or "").lower()
    if "double" in action:
        return "double_click"
    if "right" in action:
        return "right_click"
    if "click" in action:
        return "click"
    return "move"


def _center_pointer_action(message: str) -> str | None:
    match = _CENTER_MOUSE_RE.search(message)
    if match is not None:
        return _normalize_pointer_action(match.group("action"))
    if _CENTER_MOUSE_DIRECT_RE.search(message) is not None:
        return "move"
    return None


def _explicit_pointer_action(message: str) -> str | None:
    match = _POINTER_ACTION_RE.search(message)
    if match is None:
        return None
    for name in ("action1", "action2", "action3", "action4"):
        if match.group(name):
            return _normalize_pointer_action(match.group(name))
    return "move"


def _explicit_coordinate_request(message: str) -> tuple[int, int] | None:
    if _explicit_pointer_action(message) is None:
        return None
    match = _COORD_PAIR_RE.search(message)
    if match is None:
        return None
    for first, second in ((1, 2), (3, 4), (5, 6)):
        raw_x = match.group(first)
        raw_y = match.group(second)
        if raw_x is not None and raw_y is not None:
            return int(raw_x), int(raw_y)
    return None


def is_deterministic_coordinate_request(message: str) -> bool:
    """Return True for local coordinate requests that need no visual verification."""

    return (
        _center_pointer_action(message) is not None
        or _explicit_coordinate_request(message) is not None
    )


def build_deterministic_plan(message: str) -> DesktopPlan | None:
    """Build a trusted plan for explicit screen-center or coordinate requests."""

    center_action = _center_pointer_action(message)
    coordinates = _explicit_coordinate_request(message)
    if center_action is None and coordinates is None:
        return None

    if center_action is not None:
        left, top, right, bottom = primary_physical_bounds()
        x = left + (right - left) // 2
        y = top + (bottom - top) // 2
        location = f"the center of the screen ({x}, {y})"
        action_type = center_action
    else:
        assert coordinates is not None
        x, y = coordinates
        location = f"({x}, {y})"
        action_type = _explicit_pointer_action(message) or "move"

    verbs = {
        "move": ("Moved", "the mouse"),
        "click": ("Clicked", "the mouse"),
        "double_click": ("Double-clicked", "the mouse"),
        "right_click": ("Right-clicked", "the mouse"),
    }
    past_tense, subject = verbs[action_type]
    plan = validate_plan(
        {
            "kind": "actions",
            "summary": f"{past_tense} {subject} to {location}.",
            "requires_confirmation": False,
            "actions": [
                {
                    "type": action_type,
                    "x": x,
                    "y": y,
                    "button": "right" if action_type == "right_click" else "left",
                    "target_description": location,
                    "coordinate_space": "physical_desktop",
                }
            ],
        },
        user_message=message,
        allow_physical_coordinates=True,
        allow_local_actions=True,
    )
    return replace(
        plan,
        actions=[
            replace(action, skip_visual_verification=True) for action in plan.actions
        ],
    )


def build_system_plan(message: str) -> DesktopPlan | None:
    """Build a trusted local plan for Windows shortcuts and system controls."""

    intent = parse_windows_intent(message)
    if intent is None:
        return None

    action: dict[str, Any]
    if intent.keys:
        action = {
            "type": "hotkey",
            "keys": list(intent.keys),
            "target_description": intent.id,
        }
    else:
        action = {
            "type": f"{intent.id.split('_')[0]}_action" if intent.id.split("_")[0] in {
                "window",
                "clipboard",
                "volume",
                "brightness",
                "screenshot",
            } else "window_action",
            "operation": intent.id,
            "value": intent.value,
            "target_description": intent.id,
        }
        if intent.id in {"read_clipboard", "clear_clipboard"}:
            action["type"] = "clipboard_action"
        if intent.id in {"volume_up", "volume_down", "mute", "unmute", "set_volume"}:
            action["type"] = "volume_action"
        if intent.id in {"brightness_up", "brightness_down", "set_brightness"}:
            action["type"] = "brightness_action"
        if intent.id in {"screenshot", "capture_region"}:
            action["type"] = "screenshot_action"

    action.update(
        {
            "coordinate_space": "physical_desktop",
            "requires_focus": intent.requires_focus,
            "verification": intent.verification,
            "skip_history": intent.skip_history,
            "skip_visual_verification": True,
        }
    )
    plan = validate_plan(
        {
            "kind": "actions",
            "summary": intent.summary,
            "requires_confirmation": bool(intent.confirmation_reason),
            "sensitive_reason": intent.confirmation_reason,
            "actions": [action],
        },
        user_message=message,
        allow_local_actions=True,
    )
    return plan


def should_capture_screen(message: str) -> bool:
    """Conservative local gate: capture only for explicit screen/desktop requests."""

    if is_deterministic_coordinate_request(message):
        return False
    if parse_windows_intent(message) is not None:
        return False

    lowered = message.lower().strip()
    if not lowered:
        return False

    screen_markers = (
        "screen",
        "screenshot",
        "what do you see",
        "what's on my screen",
        "whats on my screen",
        "describe my screen",
        "look at my screen",
        "on my screen",
        "window",
        "dialog",
        "button",
        "ecran",
        "écran",
        "capture",
        "regarde mon ecran",
        "regarde mon écran",
        "chouf l'écran",
        "chouf l'ecran",
        "chno kayn f screen",
    )
    if any(marker in lowered for marker in screen_markers):
        return True

    direct_action_markers = (
        "move mouse",
        "scroll up",
        "scroll down",
        "double click",
        "right click",
        "press ctrl",
        "press alt",
        "press win",
        "hotkey",
        "ctrl+c",
        "ctrl+v",
        "ctrl+x",
        "ctrl+a",
        "copy",
        "paste",
    )
    if any(marker in lowered for marker in direct_action_markers):
        return True

    action_markers = (
        "click",
        "drag",
        "type",
        "press",
        "clique",
        "cliquer",
        "écris",
        "ecris",
        "appuie",
        "ktab",
        "wrek",
        "dir click",
    )
    ui_context = ("button", "window", "dialog", "menu", "field", "box", "icon", "tab", "screen", "here")
    return any(marker in lowered for marker in action_markers) and any(
        marker in lowered for marker in ui_context
    )


def wants_desktop_task(message: str) -> bool:
    """Return True for screen work or explicit keyboard/mouse desktop requests."""

    lowered = message.lower().strip()
    if not lowered:
        return False
    if is_deterministic_coordinate_request(message):
        return True
    if parse_windows_intent(message) is not None:
        return True
    if should_capture_screen(message):
        return True
    typing_markers = (
        "type ",
        "type:",
        "typing ",
        "write into",
        "write in the",
        "enter text",
        "enter this text",
        "ktab ",
        "écris ",
        "ecris ",
        "wrek ",
    )
    return any(marker in lowered for marker in typing_markers)


class DesktopPlanner:
    """Ask Gemini for a structured, local-validated desktop plan."""

    def __init__(self, config: GeminiConfig) -> None:
        self._config = config
        self._client: genai.Client | None = None

    def _get_client(self) -> genai.Client:
        if self._client is None:
            self._client = genai.Client(
                api_key=self._config.api_key,
                http_options=types.HttpOptions(
                    timeout=REQUEST_TIMEOUT_MS,
                    retry_options=types.HttpRetryOptions(
                        attempts=2,
                        initial_delay=0.5,
                        max_delay=2.0,
                        http_status_codes=[408, 429, 500, 502, 503, 504],
                    ),
                ),
            )
        return self._client

    def plan(
        self,
        message: str,
        screenshot: Screenshot | None = None,
        history: list[types.Content] | None = None,
    ) -> DesktopPlan:
        prompt = message.strip()
        if not prompt:
            raise DesktopPlanError("Type a message before sending.")

        local_plan = build_deterministic_plan(prompt)
        if local_plan is not None:
            logger.info("Handled explicit coordinate request with a local validated plan")
            return local_plan

        local_plan = build_system_plan(prompt)
        if local_plan is not None:
            logger.info("Handled Windows control request with a local validated plan")
            return local_plan

        local_plan = build_typing_plan(prompt)
        if local_plan is not None:
            logger.info("Handled explicit typing request with a local validated plan")
            return local_plan

        parts: list[Any] = [types.Part.from_text(text=prompt)]
        if screenshot is not None:
            meta = (
                "Screenshot metadata: "
                f"monitor={screenshot.monitor_name}; "
                f"image_pixels={screenshot.width}x{screenshot.height}; "
                f"desktop_origin_physical=({screenshot.physical_left},{screenshot.physical_top}); "
                f"desktop_size_physical={screenshot.physical_width}x{screenshot.physical_height}; "
                "coordinate_space=image_pixels_origin_top_left."
            )
            parts = [types.Part.from_text(text=meta), screenshot_to_part(screenshot), *parts]

        contents = [*(history or []), types.Content(role="user", parts=parts)]

        try:
            response = self._get_client().models.generate_content(
                model=self._config.model,
                contents=contents,
                config=types.GenerateContentConfig(
                    system_instruction=PLANNER_PROMPT,
                    response_mime_type="application/json",
                    response_schema=PLAN_SCHEMA,
                    max_output_tokens=MAX_PLAN_TOKENS,
                    temperature=0.2,
                ),
            )
        except Exception as error:
            logger.error("Desktop planning failed: %s", type(error).__name__)
            raise DesktopPlanError(describe_error(error)) from error

        return validate_plan(
            _parse_json(_extract_text(response)),
            user_message=prompt,
            screenshot=screenshot,
        )

    def verify_target(
        self,
        screenshot: Screenshot,
        action: DesktopAction,
        original_request: str,
    ) -> tuple[bool, str]:
        """Ask Gemini to confirm a target is still visible before a click."""

        if action.x is None or action.y is None:
            return False, "The action has no screen coordinates to verify."
        try:
            image_x, image_y = screenshot.from_physical_point(action.x, action.y)
        except ScreenCaptureError:
            return False, "The target is outside the fresh screenshot."

        description = action.target_description or action.summary()
        meta = (
            "Screenshot metadata: "
            f"monitor={screenshot.monitor_name}; "
            f"image_pixels={screenshot.width}x{screenshot.height}; "
            f"desktop_origin_physical=({screenshot.physical_left},{screenshot.physical_top}); "
            f"desktop_size_physical={screenshot.physical_width}x{screenshot.physical_height}; "
            "coordinate_space=image_pixels_origin_top_left."
        )
        prompt = (
            "Answer JSON only. Is the requested target clearly visible at/near the "
            "given coordinates in this fresh screenshot? If ambiguous, moved, or not "
            f"visible, answer no. Request: {original_request!r}. "
            f"Target: {description!r}. "
            f"Image coordinates: ({image_x}, {image_y}). "
            f"Physical desktop coordinates: ({action.x}, {action.y})."
        )
        schema = types.Schema(
            type=types.Type.OBJECT,
            properties={
                "visible": types.Schema(type=types.Type.BOOLEAN),
                "reason": types.Schema(type=types.Type.STRING),
            },
            required=["visible", "reason"],
        )
        try:
            response = self._get_client().models.generate_content(
                model=self._config.model,
                contents=[
                    types.Content(
                        role="user",
                        parts=[
                            types.Part.from_text(text=meta),
                            screenshot_to_part(screenshot),
                            types.Part.from_text(text=prompt),
                        ],
                    )
                ],
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=schema,
                    max_output_tokens=128,
                    temperature=0,
                ),
            )
            payload = _parse_json(_extract_text(response))
            visible = bool(payload.get("visible"))
            reason = str(payload.get("reason") or "").strip() or "No reason provided."
            return visible, reason
        except Exception as error:
            logger.error("Target verification failed: %s", type(error).__name__)
            return False, "Could not verify the target on a fresh screenshot."
