from __future__ import annotations

import contextlib
import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[1]
SCREENSHOT = ROOT / "artifacts" / "browser_news_smoke_20261206.png"


def main() -> int:
    console_errors: list[str] = []
    request_failures: list[str] = []

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.on("console", lambda message: console_errors.append(message.text) if message.type == "error" else None)
        page.on("requestfailed", lambda request: request_failures.append(f"{request.method} {request.url}: {request.failure}"))

        navigation_error: str | None = None
        response = None
        try:
            # Next may keep document-level resources open while the client
            # page and polling requests are bootstrapped. Waiting for
            # ``DOMContentLoaded`` turns a rendered page into a false timeout;
            # commit plus a visible product heading is the real smoke signal.
            response = page.goto("http://127.0.0.1:3000/news", wait_until="commit", timeout=30_000)
            with contextlib.suppress(Exception):
                page.wait_for_load_state("networkidle", timeout=20_000)
                # A live app may keep a polling connection open; DOM inspection is
                # still valid after the initial document and data requests settle.
            page.get_by_role("heading", name="اخبار بازار").wait_for(state="visible", timeout=90_000)
            body_text = page.locator("body").inner_text(timeout=10_000)
        except Exception as exc:  # noqa: BLE001 — smoke test reports runtime failure
            body_text = ""
            navigation_error = f"{type(exc).__name__}: {exc}"

        SCREENSHOT.parent.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SCREENSHOT), full_page=True)
        result = {
            "status": response.status if response else None,
            "url": page.url,
            "title": page.title(),
            "body_has_news_label": "اخبار" in body_text or "News" in body_text,
            "button_count": page.get_by_role("button").count(),
            "link_count": page.get_by_role("link").count(),
            "console_errors": console_errors,
            "request_failures": request_failures,
            "navigation_error": navigation_error,
            "body_excerpt": body_text[:500],
            "screenshot": str(SCREENSHOT),
        }
        browser.close()

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] and result["status"] < 400 and result["body_has_news_label"] and not console_errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
