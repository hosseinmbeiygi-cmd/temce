from pathlib import Path


def test_0159_adds_tracing_number_without_drop() -> None:
    source = Path("migrations/versions/0159_codal_tracing_number.py").read_text(
        encoding="utf-8"
    )
    assert "tracing_no" in source
    assert "op.add_column" in source
    assert "op.drop_column" not in source
