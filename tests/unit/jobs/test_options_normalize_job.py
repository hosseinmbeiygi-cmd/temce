from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

from jobs.definitions.options_normalize_job import _normalize, resolve_option_expiry


def test_resolve_option_expiry_converts_jalali_date_without_approximation() -> None:
    assert resolve_option_expiry("1406-01-01", None, reference_date=date(2026, 12, 5)) == date(2027, 3, 21)


def test_resolve_option_expiry_preserves_gregorian_date() -> None:
    assert resolve_option_expiry("2027-03-21", None, reference_date=date(2026, 12, 5)) == date(2027, 3, 21)


def test_resolve_option_expiry_uses_explicit_days_remaining_only_when_date_missing() -> None:
    assert resolve_option_expiry(None, 12, reference_date=date(2026, 12, 5)) == date(2026, 12, 17)


def test_resolve_option_expiry_fails_closed_when_source_has_no_expiry() -> None:
    assert resolve_option_expiry(None, None, reference_date=date(2026, 12, 5)) is None


@pytest.mark.asyncio
async def test_normalize_upserts_only_contracts_with_resolved_expiry(monkeypatch) -> None:
    monkeypatch.setattr(
        "jobs.definitions.options_normalize_job.today_tehran",
        lambda: date(2026, 12, 5),
    )

    class Result:
        def __init__(self, rows=None, scalar=0):
            self._rows = rows or []
            self._scalar = scalar
            self.params = None
            self.rowcount = 0

        def mappings(self):
            return SimpleNamespace(all=lambda: self._rows)

        def scalar_one_or_none(self):
            return self._scalar

    class Session:
        def __init__(self):
            self.contract_params = None

        async def execute(self, statement, params=None):
            sql = str(statement)
            if "SELECT DISTINCT ON (symbol)" in sql and "date_end" in sql:
                return Result(
                    [
                        {
                            "symbol": "اختیار-شمسی",
                            "underlying_symbol": "فولاد",
                            "option_type": "call",
                            "strike_price": 100.0,
                            "date_end": "1406-01-01",
                            "days_remaining": None,
                            "isin": "IR-1",
                            "contract_size": 1000,
                        },
                        {
                            "symbol": "اختیار-بدون-سررسید",
                            "underlying_symbol": "فولاد",
                            "option_type": "put",
                            "strike_price": 90.0,
                            "date_end": None,
                            "days_remaining": None,
                            "isin": "IR-2",
                            "contract_size": 1000,
                        },
                    ]
                )
            if "INSERT INTO option_contracts" in sql:
                self.contract_params = params
                return Result()
            if "INSERT INTO option_snapshots" in sql:
                return Result()
            if "SELECT COUNT(*) AS n" in sql:
                return Result(scalar=0)
            raise AssertionError(f"unexpected SQL: {sql[:120]}")

        async def commit(self):
            return None

    session = Session()
    result = await _normalize(session)

    assert result.success is True
    assert result.data["contracts_upserted"] == 1
    assert session.contract_params[0]["symbol"] == "اختیار-شمسی"
    assert session.contract_params[0]["expiry_date"] == date(2027, 3, 21)
