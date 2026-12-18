"""Tests for safety guardrails, confirmation rules, unauthorized command rejections, and mock Gemini integration."""

from __future__ import annotations

import pytest
from unittest.mock import patch, MagicMock
from interface.desktop import validate_action, request_needs_confirmation, DesktopActionError
from interface.windows_intents import parse_windows_intent
from interface.planner import DesktopPlanner, GeminiConfig


def test_sensitive_request_confirmation():
    assert request_needs_confirmation("lock computer") is True
    assert request_needs_confirmation("clear clipboard") is True
    assert request_needs_confirmation("open file explorer") is False


def test_unauthorized_action_rejected():
    with pytest.raises(DesktopActionError):
        validate_action({"type": "shell_exec", "command": "rmdir /s /q C:\\"})


def test_unauthorized_hotkey_rejected():
    with pytest.raises(DesktopActionError):
        validate_action({"type": "hotkey", "keys": ["ctrl", "alt", "delete"]})


@patch("google.genai.Client")
def test_mock_gemini_integration(mock_client_cls):
    client = MagicMock()
    mock_client_cls.return_value = client
    response = MagicMock()
    response.text = '{"kind": "actions", "actions": [{"type": "press_key", "key": "enter"}]}'
    client.models.generate_content.return_value = response

    config = GeminiConfig(api_key="fake_key", model="gemini-2.5-flash")
    planner = DesktopPlanner(config)
    plan = planner.plan("unknown custom action xyz")
    assert len(plan.actions) == 1
    assert plan.actions[0].type == "press_key"
    assert plan.actions[0].key == "enter"
