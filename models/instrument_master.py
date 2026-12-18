"""Canonical instrument identity for BrsApi/TSETMC-linked market data."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from models.base import Base, TimestampMixin


class InstrumentMasterModel(TimestampMixin, Base):
    """Stable identity and classification for one market instrument.

    Prices, order-book levels, and other changing values belong in snapshot
    tables.  This table is the canonical join point for those records and
    preserves the provider's identifiers without inventing missing values.
    """

    __tablename__ = "instrument_master"

    id: Mapped[str] = mapped_column(String(50), primary_key=True)
    l18: Mapped[str] = mapped_column(String(50), nullable=False)
    l30: Mapped[str | None] = mapped_column(String(200))
    l30_en: Mapped[str | None] = mapped_column(String(200))
    isin: Mapped[str | None] = mapped_column(String(50))
    code_12: Mapped[str | None] = mapped_column(String(20))
    code_5: Mapped[str | None] = mapped_column(String(20))
    code_4: Mapped[str | None] = mapped_column(String(20))
    brsapi_id: Mapped[str | None] = mapped_column(String(50))
    market: Mapped[str | None] = mapped_column(String(50))
    m_board: Mapped[str | None] = mapped_column(String(120))
    m_board_id: Mapped[str | None] = mapped_column(String(20))
    m_board_code: Mapped[str | None] = mapped_column(String(20))
    cs: Mapped[str | None] = mapped_column(String(120))
    cs_id: Mapped[str | None] = mapped_column(String(20))
    cs_sub: Mapped[str | None] = mapped_column(String(160))
    cs_sub_id: Mapped[str | None] = mapped_column(String(20))
    state: Mapped[str | None] = mapped_column(String(30))

    source: Mapped[str] = mapped_column(String(40), nullable=False, default="brsapi")
    source_updated_at: Mapped[datetime | None] = mapped_column(DateTime)
    raw_payload_hash: Mapped[str | None] = mapped_column(String(64))
    completeness_status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="partial", server_default="partial"
    )
    metadata_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)

    __table_args__ = (
        UniqueConstraint("isin", name="uq_instrument_master_isin"),
        UniqueConstraint("brsapi_id", name="uq_instrument_master_brsapi_id"),
        Index("ix_instrument_master_l18", "l18"),
        Index("ix_instrument_master_l18_market", "l18", "market"),
        Index("ix_instrument_master_code_5", "code_5"),
        Index("ix_instrument_master_code_4", "code_4"),
        Index("ix_instrument_master_market", "market"),
        Index("ix_instrument_master_cs", "cs_id", "cs_sub_id"),
    )
