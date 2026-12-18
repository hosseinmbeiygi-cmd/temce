from __future__ import annotations

from pathlib import Path

from scripts.import_all_intraday_archives import (
    archive_date_from_path,
    choose_candidate,
    source_kind,
)


def test_archive_date_from_path_accepts_gzip_and_raw_archive_names() -> None:
    assert archive_date_from_path(Path("2026-12-09.tsetmc.raw.json")) == "2026-12-09"
    assert archive_date_from_path(Path("2026-12-09/34144395039913458.abcd.json.gz")) == "2026-12-09"
    assert archive_date_from_path(Path("bad-name.raw.json")) is None


def test_source_kind_and_candidate_prefer_official_consolidated_archive() -> None:
    official = Path("artifacts/five_symbols_consolidated_20261209/tsetmc/trades/2026-12-09/1.a.json.gz")
    fallback = Path("artifacts/ayar_1000_gapfill/other_symbols_raw/ayar/2026-12-09.raw.json")
    assert source_kind(official) == "tsetmc"
    assert source_kind(fallback) == "brsapi"
    assert choose_candidate([fallback, official]) == official
