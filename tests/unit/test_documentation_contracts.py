"""Guardrails for the small set of active operator-facing documents.

Historical audit material is intentionally not asserted here.  These checks
only prevent the current runbook and architecture pages from drifting back to
removed endpoints or obsolete quota/migration claims.
"""

from pathlib import Path

from brsapi.rate_limiter import DEFAULT_GLOBAL_5MIN_LIMIT, DEFAULT_GLOBAL_DAILY_LIMIT


ROOT = Path(__file__).resolve().parents[2]


def _read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def test_architecture_document_matches_repository_inventory() -> None:
    text = _read("docs/ARCHITECTURE.md")
    assert "0195_alert_null_scope_uniqueness" in text
    assert "166 migration files" in text
    assert "87 endpoint files" in text
    assert "38 job modules" in text


def test_brsapi_test_guide_uses_real_entrypoints_and_tables() -> None:
    text = _read("docs/BRSAPI_TEST_GUIDE.md")
    assert "python tests/test_brsapi_manual.py --list" in text
    assert "brsapi_commodity_prices" in text
    assert "brsapi_crypto_prices" in text
    assert "Gold24h.php" in text  # retained only in the deprecation warning
    assert "python test_brsapi_manual.py" not in text


def test_active_documents_match_hard_budget_limits() -> None:
    assert DEFAULT_GLOBAL_DAILY_LIMIT == 5_000
    assert DEFAULT_GLOBAL_5MIN_LIMIT == 1_000
    readme = _read("brsapi/README.md")
    report = _read("docs/API_RATE_LIMIT_REPORT.md")
    assert "۵,۰۰۰ درخواست/روز" in readme
    assert "۱,۰۰۰ درخواست" in readme
    assert "۵۰۰۰/day" in report
