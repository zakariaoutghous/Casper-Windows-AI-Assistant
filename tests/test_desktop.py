"""Tests for desktop action validation and execution pipeline with mocks."""

from __future__ import annotations

import pytest
from unittest.mock import patch, MagicMock
from interface.desktop import (
    validate_action,
    validate_plan_actions,
    execute_action,
    DesktopAction,
    DesktopActionError,
    EmergencyStop,
    DesktopStoppedError,
)


def test_validate_click_action():
    payload = {"type": "click", "x": 100, "y": 200, "button": "left"}
    with patch("interface.desktop._within_bounds", return_value=True):
        action = validate_action(payload)
        assert action.type == "click"
        assert action.x == 100
        assert action.y == 200
        assert action.button == "left"


def test_validate_click_out_of_bounds():
    payload = {"type": "click", "x": -9999, "y": 9999}
    with patch("interface.desktop._within_bounds", return_value=False):
        with pytest.raises(DesktopActionError):
            validate_action(payload)


def test_emergency_stop():
    stop = EmergencyStop()
    assert not stop.is_set()
    stop.stop()
    assert stop.is_set()
    with pytest.raises(DesktopStoppedError):
        stop.raise_if_stopped()


def test_execute_action_mocked():
    action = DesktopAction(type="press_key", key="enter")
    with patch("interface.desktop._pyautogui") as mock_pyautogui:
        gui = MagicMock()
        mock_pyautogui.return_value = gui
        execute_action(action)
        gui.press.assert_called_once_with("enter")
