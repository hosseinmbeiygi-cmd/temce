from __future__ import annotations

from brsapi.models.codal import CodalAttachmentModel


def test_codal_attachment_has_nullable_instrument_scope() -> None:
    column = CodalAttachmentModel.__table__.c.instrument_id

    assert column.nullable is True
    assert column.type.length == 50
    assert any(
        column.name == "instrument_id" and index.unique is False
        for index in CodalAttachmentModel.__table__.indexes
        for column in index.columns
    )

