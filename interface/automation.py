"""Safe, allowlist-only Windows application and website launching."""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import webbrowser
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Final, Iterable
from urllib.parse import urlparse

from google import genai
from google.genai import types
from PySide6.QtCore import QObject, Signal, Slot

from .gemini import (
    REQUEST_TIMEOUT_MS,
    GeminiConfig,
    _extract_text,
    describe_error,
)

logger = logging.getLogger(__name__)

MAX_INPUT_CHARS: Final[int] = 1_000
MAX_OUTPUT_TOKENS: Final[int] = 256


class AutomationTarget(str, Enum):
    """Only targets Casper is permitted to open."""

    VSCODE = "vscode"
    NOTEPAD = "notepad"
    CALCULATOR = "calculator"
    FILE_EXPLORER = "file_explorer"
    DOWNLOADS = "downloads"
    CHROME = "chrome"
    YOUTUBE = "youtube"
    CHATGPT = "chatgpt"
    WHATSAPP_WEB = "whatsapp_web"


TARGET_IDS: Final[list[str]] = [target.value for target in AutomationTarget]

TARGET_LABELS: Final[dict[AutomationTarget, str]] = {
    AutomationTarget.VSCODE: "Visual Studio Code",
    AutomationTarget.NOTEPAD: "Notepad",
    AutomationTarget.CALCULATOR: "Calculator",
    AutomationTarget.FILE_EXPLORER: "File Explorer",
    AutomationTarget.DOWNLOADS: "Downloads folder",
    AutomationTarget.CHROME: "Google Chrome",
    AutomationTarget.YOUTUBE: "YouTube",
    AutomationTarget.CHATGPT: "ChatGPT",
    AutomationTarget.WHATSAPP_WEB: "WhatsApp Web",
}

WEB_TARGETS: Final[frozenset[AutomationTarget]] = frozenset(
    {
        AutomationTarget.YOUTUBE,
        AutomationTarget.CHATGPT,
        AutomationTarget.WHATSAPP_WEB,
    }
)

WEBSITE_URLS: Final[dict[AutomationTarget, str]] = {
    AutomationTarget.YOUTUBE: "https://www.youtube.com/",
    AutomationTarget.CHATGPT: "https://chatgpt.com/",
    AutomationTarget.WHATSAPP_WEB: "https://web.whatsapp.com/",
}

INTENT_PROMPT: Final[str] = (
    "Classify a Windows desktop assistant request. Return structured JSON only. "
    'Use kind="launch" only when the user clearly asks to open, launch, or start '
    "one allowlisted application or website. Otherwise return kind=\"none\". "
    "Understand English, French, and Moroccan Darija written in Latin or Arabizi, "
    "including phrases such as 'open Notepad', 'ouvre la calculatrice', "
    "'ft7 Chrome', 'ft7 YouTube', 'ouvre le dossier Téléchargements', and "
    "'ft7 Downloads'. Targets: vscode, notepad, calculator, file_explorer, "
    "downloads, chrome, youtube, chatgpt, whatsapp_web. For 'none', target must "
    "be 'none'. Return 'none' for questions, messages to people, file deletion, "
    "sending content, unsupported apps, or any request involving another action. "
    "Never return commands, paths, URLs, arguments, or extra fields."
)

INTENT_SCHEMA: Final[types.Schema] = types.Schema(
    type=types.Type.OBJECT,
    properties={
        "kind": types.Schema(
            type=types.Type.STRING,
            enum=["launch", "none"],
        ),
        "target": types.Schema(
            type=types.Type.STRING,
            enum=[*TARGET_IDS, "none"],
        ),
    },
    required=["kind", "target"],
)


class AutomationIntentError(RuntimeError):
    """Raised when Gemini returns an unusable automation decision."""


class AutomationLaunchError(RuntimeError):
    """Raised when an allowlisted target cannot be launched."""


@dataclass(frozen=True, slots=True)
class AutomationIntent:
    """Validated intent returned by the automation classifier."""

    target: AutomationTarget | None


@dataclass(frozen=True, slots=True)
class LaunchSpec:
    """Fully local launch description built from the allowlist."""

    target: AutomationTarget
    label: str
    argv: tuple[str, ...] | None = None
    url: str | None = None


def _environment_path(name: str) -> Path | None:
    value = os.getenv(name, "").strip()
    return Path(value) if value else None


def _existing_file(candidate: str | Path | None) -> Path | None:
    if not candidate:
        return None
    path = Path(candidate)
    return path if path.is_file() else None


def _resolve_executable(target: AutomationTarget) -> Path | None:
    system_root = _environment_path("WINDIR") or Path(r"C:\Windows")
    system32 = system_root / "System32"
    program_files = _environment_path("ProgramFiles")
    program_files_x86 = _environment_path("ProgramFiles(x86)")
    local_appdata = _environment_path("LOCALAPPDATA")

    candidates: list[str | Path | None]
    if target is AutomationTarget.VSCODE:
        candidates = [
            local_appdata / "Programs" / "Microsoft VS Code" / "Code.exe"
            if local_appdata
            else None,
            program_files / "Microsoft VS Code" / "Code.exe" if program_files else None,
            program_files_x86 / "Microsoft VS Code" / "Code.exe"
            if program_files_x86
            else None,
            shutil.which("Code.exe"),
        ]
    elif target is AutomationTarget.CHROME:
        candidates = [
            program_files / "Google" / "Chrome" / "Application" / "chrome.exe"
            if program_files
            else None,
            program_files_x86 / "Google" / "Chrome" / "Application" / "chrome.exe"
            if program_files_x86
            else None,
            local_appdata / "Google" / "Chrome" / "Application" / "chrome.exe"
            if local_appdata
            else None,
            shutil.which("chrome.exe"),
        ]
    elif target is AutomationTarget.NOTEPAD:
        candidates = [system32 / "notepad.exe", shutil.which("notepad.exe")]
    elif target is AutomationTarget.CALCULATOR:
        candidates = [system32 / "calc.exe", shutil.which("calc.exe")]
    elif target is AutomationTarget.FILE_EXPLORER:
        candidates = [system32 / "explorer.exe", shutil.which("explorer.exe")]
    else:
        return None

    for candidate in candidates:
        found = _existing_file(candidate)
        if found is not None:
            return found
    return None


def _is_allowlisted_url(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme == "https" and url in WEBSITE_URLS.values()


def _parse_decision(text: str) -> dict[str, Any]:
    clean = text.strip()
    if clean.startswith("```"):
        lines = clean.splitlines()
        if len(lines) >= 3 and lines[-1].strip() == "```":
            clean = "\n".join(lines[1:-1]).strip()
    if not clean:
        raise AutomationIntentError("Gemini returned no automation decision.")

    try:
        payload = json.loads(clean)
    except json.JSONDecodeError as error:
        logger.error("Automation JSON parsing failed: %s", type(error).__name__)
        raise AutomationIntentError(
            "Gemini could not produce a valid automation decision. Try again."
        ) from error

    if not isinstance(payload, dict):
        raise AutomationIntentError("Gemini could not produce a valid automation decision.")
    return payload


def _validate_decision(payload: dict[str, Any]) -> AutomationIntent:
    kind = payload.get("kind")
    target = payload.get("target")

    if kind == "none":
        return AutomationIntent(target=None)
    if kind != "launch":
        raise AutomationIntentError(
            "Casper only understands open and launch requests in this phase."
        )
    if not isinstance(target, str) or target not in TARGET_IDS:
        raise AutomationIntentError(
            "Casper can only open its allowlisted applications and websites."
        )

    logger.info("Validated automation target: %s", target)
    return AutomationIntent(target=AutomationTarget(target))


def build_launch_spec(target: AutomationTarget) -> LaunchSpec:
    """Build a launch description using only local, fixed values."""

    if not isinstance(target, AutomationTarget):
        raise AutomationLaunchError("That target is not allowed.")

    label = TARGET_LABELS[target]

    if target in WEB_TARGETS:
        url = WEBSITE_URLS[target]
        if not _is_allowlisted_url(url):
            raise AutomationLaunchError("That website is not allowed.")
        return LaunchSpec(target=target, label=label, url=url)

    if target is AutomationTarget.DOWNLOADS:
        explorer = _resolve_executable(AutomationTarget.FILE_EXPLORER)
        if explorer is None:
            raise AutomationLaunchError(
                "File Explorer was not found on this Windows installation."
            )
        downloads = Path.home() / "Downloads"
        if not downloads.is_dir():
            raise AutomationLaunchError(
                "The Downloads folder was not found under your user profile."
            )
        return LaunchSpec(
            target=target,
            label=label,
            argv=(str(explorer), str(downloads)),
        )

    executable = _resolve_executable(target)
    if executable is None:
        raise AutomationLaunchError(
            f"{label} is not installed or not available on PATH. "
            "Install it or add it to PATH, then try again."
        )
    return LaunchSpec(target=target, label=label, argv=(str(executable),))


class AutomationController:
    """Classify launch intent with Gemini and execute only validated actions."""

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

    def classify(self, message: str) -> AutomationIntent:
        """Return a locally validated launch intent, or no intent."""

        clean_message = message.strip()
        if not clean_message:
            return AutomationIntent(target=None)
        if len(clean_message) > MAX_INPUT_CHARS:
            raise AutomationIntentError(
                f"Automation requests must be under {MAX_INPUT_CHARS} characters."
            )

        try:
            response = self._get_client().models.generate_content(
                model=self._config.model,
                contents=clean_message,
                config=types.GenerateContentConfig(
                    system_instruction=INTENT_PROMPT,
                    response_mime_type="application/json",
                    response_schema=INTENT_SCHEMA,
                    max_output_tokens=MAX_OUTPUT_TOKENS,
                    temperature=0,
                ),
            )
        except Exception as error:
            logger.error("Automation classification failed: %s", type(error).__name__)
            raise AutomationIntentError(describe_error(error)) from error

        return _validate_decision(_parse_decision(_extract_text(response)))

    def execute(self, intent: AutomationIntent) -> str:
        """Execute a validated allowlisted launch and return confirmation text."""

        if intent.target is None:
            raise AutomationLaunchError("There is no allowlisted action to perform.")

        spec = build_launch_spec(intent.target)

        if spec.url is not None:
            try:
                opened = webbrowser.open(spec.url, new=2)
            except Exception as error:
                logger.error("Website launch failed: %s", type(error).__name__)
                raise AutomationLaunchError(
                    f"Could not open {spec.label} in the default browser."
                ) from error
            if not opened:
                raise AutomationLaunchError(
                    f"Windows could not open {spec.label} in the default browser."
                )
            logger.info("Opened allowlisted website: %s", spec.target.value)
            return f"Opened {spec.label}."

        argv = spec.argv
        if not argv or any(not isinstance(argument, str) for argument in argv):
            raise AutomationLaunchError("The launch plan failed local validation.")

        try:
            subprocess.Popen(argv, close_fds=True)
        except OSError as error:
            logger.error("Application launch failed: %s", type(error).__name__)
            raise AutomationLaunchError(f"Could not launch {spec.label}.") from error

        logger.info("Launched allowlisted application: %s", spec.target.value)
        return f"Opened {spec.label}."


class AutomationWorker(QObject):
    """Classify and execute one automation request off the UI thread."""

    intent_detected = Signal(str)
    no_intent = Signal(str)
    action_completed = Signal(str)
    error_ready = Signal(str)
    finished = Signal()

    def __init__(
        self,
        controller: AutomationController,
        message: str,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._controller = controller
        self._message = message

    @Slot()
    def run(self) -> None:
        """Emit a confirmation, a chat fallback, or a user-safe error."""

        try:
            intent = self._controller.classify(self._message)
            if intent.target is None:
                self.no_intent.emit(self._message)
                return

            self.intent_detected.emit(TARGET_LABELS[intent.target])
            confirmation = self._controller.execute(intent)
        except (AutomationIntentError, AutomationLaunchError) as error:
            self.error_ready.emit(str(error))
        except Exception as error:
            logger.error("Unexpected automation worker failure: %s", type(error).__name__)
            self.error_ready.emit(describe_error(error))
        else:
            self.action_completed.emit(confirmation)
        finally:
            self.finished.emit()
