"""Gemini service objects and Qt worker used by the Casper chat panel."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from google import genai
from google.genai import types
from PySide6.QtCore import QObject, Signal, Slot

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MODEL = "gemini-3.8-flash"
REQUEST_TIMEOUT_MS = 60_000
MAX_HISTORY_MESSAGES = 20
MAX_INPUT_CHARS = 8_000
MAX_OUTPUT_TOKENS = 1_024

SYSTEM_INSTRUCTION = (
    "You are Casper, a concise desktop assistant. Answer in plain text. "
    "You may confirm allowlisted launch actions handled by the local interface, "
    "but never claim that you executed arbitrary commands, opened devices, or "
    "performed sensitive actions. Do not ask the user to paste API keys or other secrets."
)


class GeminiConfigurationError(RuntimeError):
    """Raised when Gemini settings are missing or unusable."""


class GeminiResponseError(RuntimeError):
    """Raised when a Gemini response cannot be used safely."""


@dataclass(frozen=True, slots=True)
class GeminiConfig:
    """Connection settings loaded from the project environment."""

    api_key: str
    model: str

    @classmethod
    def from_environment(cls) -> GeminiConfig:
        """Load Gemini settings without exposing the API key."""

        load_dotenv(dotenv_path=PROJECT_ROOT / ".env", override=False)
        api_key = os.getenv("GEMINI_API_KEY", "").strip()
        model = os.getenv("GEMINI_MODEL", "").strip() or DEFAULT_MODEL
        if not api_key:
            raise GeminiConfigurationError(
                "Gemini is not configured. Add GEMINI_API_KEY to the .env file "
                "and restart Casper."
            )
        return cls(api_key=api_key, model=model)


def describe_error(error: Exception) -> str:
    """Convert an SDK exception into a short, user-safe message."""

    name = type(error).__name__.lower()
    text = str(error).lower()

    if any(token in text for token in ("api key", "api_key", "unauthorized", "401")):
        return "Gemini rejected the API key. Check GEMINI_API_KEY in .env and restart Casper."
    if any(
        token in text
        for token in ("quota", "resource_exhausted", "rate limit", "too many requests", "429")
    ):
        return "Gemini quota or rate limit reached. Wait a moment and try again."
    if any(token in name for token in ("timeout", "timedout")) or "timed out" in text:
        return "Gemini took too long to respond. Check your connection and try again."
    if any(
        token in name
        for token in ("connecterror", "connectionerror", "networkerror", "httperror")
    ) or any(
        token in text
        for token in ("connection", "network", "dns", "offline", "unreachable")
    ):
        return "Gemini is unreachable. Check your internet connection and try again."
    if any(token in text for token in ("404", "not found", "unknown model", "model not")):
        return "The configured GEMINI_MODEL is not available. Check the model name in .env."
    if any(token in text for token in ("safety", "blocked", "finish_reason")):
        return "Gemini blocked the response. Try rephrasing your message."
    return "Gemini could not answer right now. Try again."


def _extract_text(response: Any) -> str:
    """Read plain text from a Gemini response without evaluating content."""

    candidates = getattr(response, "candidates", None) or []
    for candidate in candidates:
        content = getattr(candidate, "content", None)
        parts = getattr(content, "parts", None) or []
        chunks: list[str] = []
        for part in parts:
            text = getattr(part, "text", None)
            if text:
                chunks.append(str(text))
        combined = "".join(chunks).strip()
        if combined:
            return combined

    fallback = getattr(response, "text", None)
    return str(fallback).strip() if fallback else ""


class GeminiSession:
    """Maintain text-only conversation history for one app session."""

    def __init__(self, config: GeminiConfig) -> None:
        self._config = config
        self._client: genai.Client | None = None
        self._contents: list[types.Content] = []

    @property
    def model(self) -> str:
        """Configured Gemini model name."""

        return self._config.model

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

    @property
    def history(self) -> list[types.Content]:
        """Return a copy of the current conversation history."""

        return list(self._contents)

    def build_user_content(
        self, message: str, image_png: bytes | None = None
    ) -> types.Content:
        """Build a user content block, optionally with one screenshot."""

        clean_message = message.strip()
        if not clean_message:
            raise GeminiResponseError("Type a message before sending.")
        if len(clean_message) > MAX_INPUT_CHARS:
            raise GeminiResponseError(
                f"Message is too long. Keep it under {MAX_INPUT_CHARS} characters."
            )

        parts: list[types.Part] = []
        if image_png:
            parts.append(types.Part.from_bytes(data=image_png, mime_type="image/png"))
        parts.append(types.Part.from_text(text=clean_message))
        return types.Content(role="user", parts=parts)

    def record_exchange(self, user_content: types.Content, reply: str) -> None:
        """Store a completed exchange in session history."""

        clean_reply = reply.strip()
        if not clean_reply:
            return
        model_content = types.Content(
            role="model",
            parts=[types.Part.from_text(text=clean_reply)],
        )
        self._contents = [*self._contents, user_content, model_content][
            -MAX_HISTORY_MESSAGES:
        ]

    def send(self, message: str, image_png: bytes | None = None) -> str:
        """Send one message and store the exchange only after a valid reply."""

        user_content = self.build_user_content(message, image_png=image_png)
        request_contents = [*self._contents, user_content]

        try:
            response = self._get_client().models.generate_content(
                model=self._config.model,
                contents=request_contents,
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_INSTRUCTION,
                    max_output_tokens=MAX_OUTPUT_TOKENS,
                    temperature=0.7,
                ),
            )
        except Exception as error:
            logger.error("Gemini request failed: %s", type(error).__name__)
            raise GeminiResponseError(describe_error(error)) from error

        reply = _extract_text(response)
        if not reply:
            raise GeminiResponseError("Gemini returned an empty response. Try again.")

        self.record_exchange(user_content, reply)
        return reply


class GeminiWorker(QObject):
    """Run one Gemini request outside the Qt UI thread."""

    response_ready = Signal(str)
    error_ready = Signal(str)
    finished = Signal()

    def __init__(
        self,
        session: GeminiSession,
        message: str,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._session = session
        self._message = message

    @Slot()
    def run(self) -> None:
        """Emit either a safe reply or a user-safe error."""

        try:
            reply = self._session.send(self._message)
        except GeminiResponseError as error:
            self.error_ready.emit(str(error))
        except Exception as error:
            logger.error("Unexpected Gemini worker failure: %s", type(error).__name__)
            self.error_ready.emit(describe_error(error))
        else:
            self.response_ready.emit(reply)
        finally:
            self.finished.emit()
