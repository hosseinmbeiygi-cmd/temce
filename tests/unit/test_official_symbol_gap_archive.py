from __future__ import annotations

from scripts.download_official_symbol_gap_archive import archive_date_from_name, traded_days


def test_traded_days_excludes_zero_trade_sessions_and_normalizes_dates() -> None:
    payload = {
        "closingPriceDaily": [
            {"dEven": 20261209, "zTotTran": 10, "qTotTran5J": 100},
            {"dEven": 20261208, "zTotTran": 0, "qTotTran5J": 100},
            {"dEven": 20261207, "zTotTran": 10, "qTotTran5J": 0},
        ]
    }

    assert traded_days(payload) == {"2026-12-09"}


def test_archive_date_from_name_rejects_non_archive_names() -> None:
    assert archive_date_from_name("2026-12-09.tsetmc.raw.json") == "2026-12-09"
    assert archive_date_from_name("not-a-session.raw.json") is None
