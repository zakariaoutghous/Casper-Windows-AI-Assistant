"""Tests for keyboard shortcuts and typing pipeline."""

from __future__ import annotations

import pytest
from interface.desktop import canonical_hotkey, DesktopAction, DesktopActionError, validate_action


def test_allowed_hotkeys_canonicalization():
    assert canonical_hotkey(["ctrl", "a"]) == ("ctrl", "a")
    assert canonical_hotkey(["control", "a"]) == ("ctrl", "a")  # alias tested
    assert canonical_hotkey(["ALT", "TAB"]) == ("alt", "tab")
    assert canonical_hotkey(["WIN", "D"]) == ("win", "d")


def test_invalid_hotkeys_rejected():
    with pytest.raises(DesktopActionError):
        canonical_hotkey(["ctrl", "alt", "shift", "win", "a"])  # too long
    with pytest.raises(DesktopActionError):
        canonical_hotkey(["invalidkey", "a"])
    with pytest.raises(DesktopActionError):
        canonical_hotkey(["ctrl", "ctrl"])  # duplicate modifiers


def test_type_text_validation():
    action = validate_action({"type": "type_text", "text": "Hello world"}, trusted=True)
    assert action.type == "type_text"
    assert action.text == "Hello world"


def test_type_text_sensitive_blocked():
    with pytest.raises(DesktopActionError):
        validate_action({"type": "type_text", "text": "my password123"}, trusted=True)
    with pytest.raises(DesktopActionError):
        validate_action({"type": "type_text", "text": "secret api key abc"}, trusted=True)
