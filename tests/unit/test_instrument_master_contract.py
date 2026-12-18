from __future__ import annotations

from models.instrument_master import InstrumentMasterModel

REQUIRED_BRSAPI_FIELDS = {
    "l18",
    "l30",
    "l30_en",
    "isin",
    "code_12",
    "code_5",
    "code_4",
    "brsapi_id",
    "market",
    "m_board",
    "m_board_id",
    "m_board_code",
    "cs",
    "cs_id",
    "cs_sub",
    "cs_sub_id",
}


def test_instrument_master_carries_the_complete_brsapi_identity_contract() -> None:
    assert REQUIRED_BRSAPI_FIELDS.issubset(
        set(InstrumentMasterModel.__table__.columns.keys())
    )
    assert InstrumentMasterModel.__tablename__ == "instrument_master"


def test_instrument_master_tracks_completeness_and_provenance() -> None:
    columns = InstrumentMasterModel.__table__.columns

    assert "completeness_status" in columns
    assert "source" in columns
    assert "source_updated_at" in columns
    assert "raw_payload_hash" in columns
