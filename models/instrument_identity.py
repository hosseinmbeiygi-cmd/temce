"""Auditable links between legacy instrument records and the canonical master."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, DateTime, ForeignKey, Index, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from models.base import Base


class InstrumentIdentityLinkModel(Base):
    """A reviewed identity link; it never overwrites the source table."""

    __tablename__ = "instrument_identity_links"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    legacy_table: Mapped[str] = mapped_column(String(100), nullable=False)
    legacy_key: Mapped[str] = mapped_column(String(100), nullable=False)
    instrument_id: Mapped[str] = mapped_column(
        String(50),
        ForeignKey("instrument_master.id"),
        nullable=False,
    )
    match_method: Mapped[str] = mapped_column(String(30), nullable=False)
    evidence: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("legacy_table", "legacy_key", name="uq_identity_link_legacy_key"),
        Index("ix_identity_link_instrument_id", "instrument_id"),
        Index("ix_identity_link_status", "status"),
    )

