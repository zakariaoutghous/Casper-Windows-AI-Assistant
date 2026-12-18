"""Tests for clipboard operations, privacy protections, and confirmation."""

from __future__ import annotations

import pytest
from unittest.mock import patch
from interface.windows_intents import parse_windows_intent
from interface.desktop import validate_action, DesktopAction
from interface.windows_control import execute_windows_action


def test_clipboard_read_intent():
    intent = parse_windows_intent("read the clipboard")
    assert intent is not None
    assert intent.id == "read_clipboard"
    assert intent.skip_history is True


def test_clipboard_clear_intent():
    intent = parse_windows_intent("clear the clipboard")
    assert intent is not None
    assert intent.id == "clear_clipboard"
    assert intent.confirmation_reason != ""


@patch("interface.windows_control._read_clipboard_text", return_value="Secret snippet")
def test_execute_read_clipboard(mock_read):
    action = DesktopAction(type="clipboard_action", operation="read_clipboard", trusted_local=True)
    res = execute_windows_action(action)
    assert res == "Secret snippet"


@patch("interface.windows_control._clear_clipboard")
def test_execute_clear_clipboard(mock_clear):
    action = DesktopAction(type="clipboard_action", operation="clear_clipboard", trusted_local=True)
    execute_windows_action(action)
    mock_clear.assert_called_once()
