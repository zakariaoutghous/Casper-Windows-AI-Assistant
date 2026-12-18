"""Tests for brightness controls and unsupported device failure handling."""

from __future__ import annotations

import pytest
from unittest.mock import patch
from interface.desktop import DesktopAction, DesktopActionError
from interface.windows_control import execute_windows_action


@patch("interface.windows_control._brightness_state", return_value=None)
def test_brightness_unsupported_device(mock_state):
    action = DesktopAction(type="brightness_action", operation="brightness_up", trusted_local=True)
    with pytest.raises(DesktopActionError):
        execute_windows_action(action)


def test_brightness_invalid_percentage():
    action = DesktopAction(type="brightness_action", operation="set_brightness", value="200", trusted_local=True)
    with patch("interface.windows_control._brightness_state", return_value=(0, 50, 100)):
        with pytest.raises(DesktopActionError):
            execute_windows_action(action)
