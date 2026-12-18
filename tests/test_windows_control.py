"""Tests for Windows control operations and window management validation."""

from __future__ import annotations

import pytest
from unittest.mock import patch, MagicMock
from interface.desktop import validate_action, DesktopAction, DesktopActionError
from interface.windows_control import execute_windows_action


def test_window_action_requires_trusted():
    payload = {"type": "window_action", "operation": "minimize_window"}
    with pytest.raises(DesktopActionError):
        validate_action(payload, trusted=False)

    action = validate_action(payload, trusted=True)
    assert action.type == "window_action"
    assert action.operation == "minimize_window"


@patch("interface.windows_control._manage_window")
def test_execute_window_action(mock_manage):
    action = DesktopAction(type="window_action", operation="maximize_window", trusted_local=True)
    execute_windows_action(action)
    mock_manage.assert_called_once_with("maximize_window")
