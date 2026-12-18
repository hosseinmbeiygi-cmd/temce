from __future__ import annotations

from pathlib import Path


def test_0158_is_additive_and_has_no_drop_operation() -> None:
    source = Path("migrations/versions/0158_all_symbols_market_type.py").read_text(
        encoding="utf-8"
    )
    assert "op.add_column" in source
    assert "op.drop_column" not in source
    assert "down_revision = \"0157\"" in source
