"""Regression tests for audit finding F9 — Bale has its own retry budget
(ممیزی 2026-11-28).

The Bale delivery loop used to read ``prefs.telegram_max_attempts``; channels are
independent, so is their budget. ``NotificationPrefs.bale_max_attempts`` (default 3,
validated in [1, 5]) now governs it via ``notifier.channel_attempt_ceiling``.
"""

from __future__ import annotations

import pytest

from services.alert_engine import notifier
from services.alert_engine.settings import EngineSettings, NotificationPrefs, SettingsError


def test_default_bale_attempts_is_three():
    assert NotificationPrefs().bale_max_attempts == 3


def test_validate_accepts_in_range_and_rejects_out_of_range():
    ok = EngineSettings().merged({"notifications": {"bale_max_attempts": 4}})
    assert ok.notifications.bale_max_attempts == 4
    with pytest.raises(SettingsError):
        EngineSettings().merged({"notifications": {"bale_max_attempts": 0}})
    with pytest.raises(SettingsError):
        EngineSettings().merged({"notifications": {"bale_max_attempts": 6}})


def test_from_dict_roundtrip_keeps_bale_budget():
    doc = EngineSettings().to_dict()
    doc["notifications"]["bale_max_attempts"] = 5
    restored = EngineSettings.from_dict(doc)
    assert restored.notifications.bale_max_attempts == 5


def test_old_settings_without_the_key_get_the_default():
    """Stored settings snapshots from before the field existed still load."""
    doc = EngineSettings().to_dict()
    del doc["notifications"]["bale_max_attempts"]
    restored = EngineSettings.from_dict(doc)
    assert restored.notifications.bale_max_attempts == 3


def test_channel_attempt_ceiling():
    # batch ceiling caps the user's budget, never the other way around
    assert notifier.channel_attempt_ceiling(5, 3) == 3
    assert notifier.channel_attempt_ceiling(2, 5) == 2
    # a zero/absent budget still allows a first attempt
    assert notifier.channel_attempt_ceiling(5, 0) == 1
