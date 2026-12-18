"""Source-owned regulatory fund registry snapshots."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import BigInteger, Date, DateTime, Double, ForeignKey, Index, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from models.base import Base, TimestampMixin


class FundRegistryModel(TimestampMixin, Base):
    """One latest source snapshot per regulatory fund registration number.

    The source does not provide an exchange ticker, so ``symbol`` and
    ``instrument_id`` stay nullable until an exact catalog match is proven.
    """

    __tablename__ = "fund_registry"
    __table_args__ = (
        Index("ix_fund_registry_symbol", "symbol"),
        Index("ix_fund_registry_record_date", "record_date"),
    )

    registration_no: Mapped[str] = mapped_column(String(32), primary_key=True)
    symbol: Mapped[str | None] = mapped_column(String(50), nullable=True)
    instrument_id: Mapped[str | None] = mapped_column(
        String(50), ForeignKey("instrument_master.id"), nullable=True
    )
    fund_name: Mapped[str] = mapped_column(String(300), nullable=False)
    fund_name_en: Mapped[str | None] = mapped_column(String(300))
    fund_type: Mapped[str | None] = mapped_column(String(30))
    nav_redemption: Mapped[float | None] = mapped_column(Double)
    nav_subscription: Mapped[float | None] = mapped_column(Double)
    net_asset: Mapped[float | None] = mapped_column(Double)
    units: Mapped[int | None] = mapped_column(BigInteger)
    record_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    initiation_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    manager: Mapped[str | None] = mapped_column(String(300))
    custodian: Mapped[str | None] = mapped_column(String(300))
    guarantor: Mapped[str | None] = mapped_column(String(300))
    portfolio_stock_pct: Mapped[float | None] = mapped_column(Double)
    portfolio_bond_pct: Mapped[float | None] = mapped_column(Double)
    portfolio_cash_pct: Mapped[float | None] = mapped_column(Double)
    return_30d_pct: Mapped[float | None] = mapped_column(Double)
    return_90d_pct: Mapped[float | None] = mapped_column(Double)
    return_365d_pct: Mapped[float | None] = mapped_column(Double)
    estimated_earning_rate: Mapped[float | None] = mapped_column(Double)
    website: Mapped[str | None] = mapped_column(String(500))
    source: Mapped[str] = mapped_column(String(40), nullable=False, default="fund_registry_csv")
    raw_payload: Mapped[dict[str, Any] | str | None] = mapped_column(JSON, nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
