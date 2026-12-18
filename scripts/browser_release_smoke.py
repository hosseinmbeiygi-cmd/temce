"""Small, read-only browser smoke test for the locally served frontend."""

from __future__ import annotations

import os
from pathlib import Path

from playwright.sync_api import sync_playwright


def main() -> int:
    base_url = os.environ.get("BROWSER_BASE_URL", "http://127.0.0.1:3000").rstrip("/")
    path = os.environ.get("BROWSER_PATH", "/")
    artifact_dir = Path(os.environ.get("BROWSER_ARTIFACT_DIR", "artifacts/browser"))
    artifact_dir.mkdir(parents=True, exist_ok=True)
    console_errors: list[str] = []
    page_errors: list[str] = []
    failed_responses: list[str] = []

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.on("console", lambda message: console_errors.append(message.text) if message.type == "error" else None)
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.on(
            "response",
            lambda response: failed_responses.append(f"{response.status} {response.url}")
            if response.status >= 400
            else None,
        )
        response = page.goto(base_url + path, wait_until="commit", timeout=30_000)
        page.wait_for_timeout(2_000)
        page.screenshot(path=str(artifact_dir / "home.png"), full_page=True)
        title = page.title()
        links = page.locator("a").count()
        buttons = page.locator("button").count()
        status = response.status if response else None
        print({"url": page.url, "status": status, "title": title, "links": links, "buttons": buttons})
        if page_errors or console_errors or failed_responses:
            print({"page_errors": page_errors, "console_errors": console_errors[:20], "failed_responses": failed_responses[:30]})
        browser.close()

    return 1 if page_errors or console_errors or failed_responses or status is None or status >= 500 else 0


if __name__ == "__main__":
    raise SystemExit(main())
