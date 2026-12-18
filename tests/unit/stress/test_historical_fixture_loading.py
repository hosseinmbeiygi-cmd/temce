from __future__ import annotations

from pathlib import Path

import pytest

from tests.stress.historical_fixtures import load_cleaned_daily_templates


def test_cleaned_daily_templates_are_real_and_well_formed() -> None:
    templates = load_cleaned_daily_templates(limit=3, minimum_bars=20)

    assert len(templates) == 3
    for template in templates:
        assert template.source_path.is_relative_to(Path("data/brsapi_cleaned"))
        assert template.symbol
        assert len(template.bars) >= 20
        dates = [bar["date"] for bar in template.bars]
        assert dates == sorted(dates)
        assert all(float(bar["open"]) > 0 for bar in template.bars)
        assert all(float(bar["high"]) >= float(bar["low"]) for bar in template.bars)
        assert all(float(bar["volume"]) >= 0 for bar in template.bars)


def test_missing_cleaned_fixture_fails_closed(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="cleaned BrsApi daily candles"):
        load_cleaned_daily_templates(root=tmp_path, limit=1, minimum_bars=20)


def test_limit_none_loads_the_complete_cleaned_population() -> None:
    templates = load_cleaned_daily_templates(limit=None, minimum_bars=60)

    assert len(templates) >= 200
