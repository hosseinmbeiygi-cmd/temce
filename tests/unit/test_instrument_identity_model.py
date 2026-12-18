from __future__ import annotations

from sqlalchemy import UniqueConstraint

from models.instrument_identity import InstrumentIdentityLinkModel


def test_identity_link_model_has_auditable_unique_source_key() -> None:
    table = InstrumentIdentityLinkModel.__table__
    assert table.c.instrument_id.nullable is False
    assert table.c.match_method.nullable is False
    assert any(
        {column.name for column in constraint.columns}
        == {"legacy_table", "legacy_key"}
        and isinstance(constraint, UniqueConstraint)
        for constraint in table.constraints
        if hasattr(constraint, "columns")
    )

