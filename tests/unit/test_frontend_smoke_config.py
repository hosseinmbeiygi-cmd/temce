"""Policy tests for the read-only frontend smoke harness."""

from tests.browser.test_frontend_smoke import is_expected_console_error


def test_only_unauthenticated_refresh_rejection_is_ignored():
    message = "Failed to load resource: the server responded with a status of 401 (Unauthorized)"
    forbidden_message = "Failed to load resource: the server responded with a status of 403 (Forbidden)"

    assert is_expected_console_error("/auth/login", message) is True
    assert is_expected_console_error("/health", message) is True
    assert is_expected_console_error("/auth/login", forbidden_message) is True
    assert is_expected_console_error("/health", forbidden_message) is True
    assert is_expected_console_error("/health", "Failed to load resource: the server responded with a status of 404 (Not Found)") is False
    assert is_expected_console_error("/health", "401 from /api/v1/admin/users") is False
