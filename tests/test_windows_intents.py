"""Tests for deterministic Windows intent parsing."""

from __future__ import annotations

import pytest
from interface.windows_intents import parse_windows_intent


@pytest.mark.parametrize(
    "message,expected_id",
    [
        ("ctrl+a", "select_all"),
        ("select all text", "select_all"),
        ("ctrl+c", "copy"),
        ("copy the selection", "copy"),
        ("ctrl+v", "paste"),
        ("paste", "paste"),
        ("ctrl+x", "cut"),
        ("cut selection", "cut"),
        ("ctrl+z", "undo"),
        ("undo", "undo"),
        ("ctrl+y", "redo"),
        ("redo", "redo"),
        ("ctrl+s", "save"),
        ("save", "save"),
        ("ctrl+f", "find"),
        ("find", "find"),
        ("alt+tab", "switch_window"),
        ("switch between open windows", "switch_window"),
        ("win+d", "show_desktop"),
        ("show the desktop", "show_desktop"),
        ("win+e", "file_explorer"),
        ("open explorer", "file_explorer"),
        ("win+r", "run_dialog"),
        ("open run dialog", "run_dialog"),
        ("win+i", "settings"),
        ("windows settings", "settings"),
        ("win+t", "task_view"),
        ("task view", "task_view"),
        ("win+a", "quick_settings"),
        ("quick settings", "quick_settings"),
        ("win+n", "notification_center"),
        ("notification center", "notification_center"),
    ],
)
def test_deterministic_intent_mapping(message: str, expected_id: str):
    intent = parse_windows_intent(message)
    assert intent is not None
    assert intent.id == expected_id
