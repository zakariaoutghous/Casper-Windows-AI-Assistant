"""Tests for screenshot and screen capture capabilities with mocks."""

from __future__ import annotations

import pytest
from unittest.mock import patch, MagicMock
from interface.windows_intents import parse_windows_intent
from interface.screen import capture_screen, physical_screen_bounds


def test_screenshot_intent_parsing():
    intent = parse_windows_intent("take a screenshot")
    assert intent is not None
    assert intent.id == "screenshot"

    region_intent = parse_windows_intent("take screenshot of region (0, 0, 800, 600)")
    assert region_intent is not None
    assert region_intent.id == "capture_region"
    assert region_intent.value == "0,0,800,600"


@patch("PySide6.QtGui.QGuiApplication.screens")
def test_screen_bounds_mocked(mock_screens):
    screen_mock = MagicMock()
    screen_mock.geometry().left.return_value = 0
    screen_mock.geometry().top.return_value = 0
    screen_mock.geometry().right.return_value = 1920
    screen_mock.geometry().bottom.return_value = 1080
    screen_mock.devicePixelRatio.return_value = 1.0
    mock_screens.return_value = [screen_mock]

    bounds = physical_screen_bounds()
    assert len(bounds) == 4
