"""Tests for volume controls and API failure handling."""

from __future__ import annotations

import pytest
from unittest.mock import patch
from interface.desktop import validate_action, DesktopAction, DesktopActionError
from interface.windows_control import execute_windows_action


@patch("interface.windows_control._set_volume_percent", return_value=True)
def test_set_volume_valid(mock_set):
    action = DesktopAction(type="volume_action", operation="set_volume", value="75", trusted_local=True)
    execute_windows_action(action)
    mock_set.assert_called_once_with(75)


def test_set_volume_invalid_percentage():
    action = DesktopAction(type="volume_action", operation="set_volume", value="150", trusted_local=True)
    with pytest.raises(DesktopActionError):
        execute_windows_action(action)


@patch("interface.windows_control._set_volume_percent", return_value=False)
def test_set_volume_device_unsupported(mock_set):
    action = DesktopAction(type="volume_action", operation="set_volume", value="50", trusted_local=True)
    with pytest.raises(DesktopActionError):
        execute_windows_action(action)
