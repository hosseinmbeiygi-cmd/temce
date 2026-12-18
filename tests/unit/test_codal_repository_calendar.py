from datetime import date

import pytest

from models.codal import CodalReportModel
from repositories.codal_repository import _CodalDbRepo


@pytest.mark.parametrize(("raw", "expected"), [
    ("1405-09-16", date(2026, 12, 7)),
    ("1405/09/16", date(2026, 12, 7)),
    ("2026-12-07", date(2026, 12, 7)),
    ("1405-12-30", None),
    (None, None),
])
def test_canonical_codal_domain_date_has_actual_calendar_and_retains_source(raw, expected):
    row = CodalReportModel(id="00017", symbol="TEST", instrument_id="1234", publish_date=raw)
    item = _CodalDbRepo(None)._to_domain(row)
    assert item.publish_date == expected
    assert item.extra["raw_publish_date"] == (raw or "")
    assert (item.id, item.instrument_id) == ("00017", "1234")
