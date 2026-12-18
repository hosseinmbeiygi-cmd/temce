"""The API must not run heavy scheduler jobs in its development event loop."""

from __future__ import annotations


def test_embedded_scheduler_is_off_by_default_in_development():
    from core.config import should_start_embedded_scheduler

    assert should_start_embedded_scheduler("development", None, None) is False


def test_embedded_scheduler_can_be_enabled_explicitly():
    from core.config import should_start_embedded_scheduler

    assert should_start_embedded_scheduler("development", None, "1") is True


def test_disable_flag_wins_over_enable_flag():
    from core.config import should_start_embedded_scheduler

    assert should_start_embedded_scheduler("production", "true", "1") is False


def test_embedded_scheduler_remains_on_by_default_in_production():
    from core.config import should_start_embedded_scheduler

    assert should_start_embedded_scheduler("production", None, None) is True
