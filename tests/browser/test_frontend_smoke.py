"""Read-only browser smoke for the locally built Next.js application."""

from __future__ import annotations

import json
import os
from pathlib import Path

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

BASE_URL = os.environ.get("FRONTEND_BASE_URL", "http://127.0.0.1:3000")
ROUTES = ("/auth/login", "/health")
REPORT_PATH = Path(__file__).parents[2] / "artifacts" / "browser" / "frontend_smoke_results.json"


def is_expected_console_error(route_name: str, message_text: str) -> bool:
    """Identify only the no-session refresh rejection on public smoke routes.

    The API may answer an absent refresh cookie with either 401 or 403
    depending on whether the request reaches authentication or CSRF
    protection first. Both are expected for an anonymous read-only smoke.
    """

    return (
        route_name in {"/auth/login", "/health"}
        and message_text.startswith("Failed to load resource: the server responded with a status of ")
        and ("401 (Unauthorized)" in message_text or "403 (Forbidden)" in message_text)
    )


def browser_launch_options() -> dict[str, object]:
    """Return launch options, allowing an already-installed browser binary."""

    options: dict[str, object] = {"headless": True}
    executable_path = os.environ.get("PLAYWRIGHT_EXECUTABLE_PATH", "").strip()
    if executable_path:
        options["executable_path"] = executable_path
    return options


def main() -> None:
    results: list[dict[str, object]] = []

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(**browser_launch_options())
        console_errors: list[str] = []
        expected_console_errors: list[str] = []
        page_errors: list[str] = []
        http_errors: list[str] = []

        for route in ROUTES:
            page = browser.new_page()
            route_name = route
            page.on(
                "console",
                lambda message, route_name=route_name: (
                    expected_console_errors.append(f"{route_name}: {message.text}")
                    if is_expected_console_error(route_name, message.text)
                    else console_errors.append(f"{route_name}: {message.text}")
                )
                if message.type == "error"
                else None,
            )
            page.on(
                "pageerror",
                lambda error, route_name=route_name: page_errors.append(
                    f"{route_name}: {error}"
                ),
            )
            page.on(
                "response",
                lambda response, route_name=route_name: http_errors.append(
                    f"{route_name}: {response.status} {response.url}"
                )
                if response.status >= 500
                else None,
            )
            try:
                response = page.goto(
                    f"{BASE_URL}{route}",
                    wait_until="domcontentloaded",
                    timeout=15_000,
                )
                networkidle_error = None
                try:
                    page.wait_for_load_state("networkidle", timeout=15_000)
                except PlaywrightTimeoutError:
                    networkidle_error = "networkidle timeout"
                results.append(
                    {
                        "route": route,
                        "status": response.status if response else None,
                        "title": page.title(),
                        "buttons": page.get_by_role("button").count(),
                        "links": page.get_by_role("link").count(),
                        "networkidle_error": networkidle_error,
                    }
                )
            except PlaywrightTimeoutError:
                results.append({"route": route, "error": "navigation timeout"})
            finally:
                page.close()

        browser.close()

    report = {
        "base_url": BASE_URL,
        "routes": results,
        "console_errors": console_errors,
        "expected_console_errors": expected_console_errors,
        "page_errors": page_errors,
        "http_errors": http_errors,
    }
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))

    if page_errors or console_errors or any("error" in result for result in results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
