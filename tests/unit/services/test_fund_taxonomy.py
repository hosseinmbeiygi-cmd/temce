"""Canonical fund classification must live below the HTTP layer."""

import ast
from pathlib import Path

from services.fund_taxonomy import infer_fund_type

ROOT = Path(__file__).resolve().parents[3]


def test_infer_fund_type_preserves_specific_market_categories() -> None:
    assert infer_fund_type("صندوق طلای لوتوس") == "طلا"
    assert infer_fund_type("صندوق نقره") == "نقره"
    assert infer_fund_type("صندوق درآمد ثابت") == "درآمد ثابت"
    assert infer_fund_type("صندوق سهامی") == "سهامی عادی"


def test_fund_taxonomy_has_no_http_endpoint_import() -> None:
    source = (ROOT / "services" / "fund_taxonomy.py").read_text(encoding="utf-8")
    tree = ast.parse(source)

    imported_modules = {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module
    }
    imported_names = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }

    assert not any(module.startswith("apps.api.endpoints") for module in imported_modules)
    assert not any(name.startswith("apps.api.endpoints") for name in imported_names)


def test_seed_uses_the_structured_logging_boundary() -> None:
    source = (ROOT / "core" / "seed.py").read_text(encoding="utf-8")

    assert "import logging" not in source
    assert "from core.logging import get_logger" in source


def test_signal_product_uses_the_sanctioned_database_boundary() -> None:
    source = (ROOT / "services" / "market_signal_product.py").read_text(encoding="utf-8")

    assert "from sqlalchemy import" not in source
    assert "from core.database import select, text" in source


def test_flagged_service_modules_use_the_sanctioned_database_boundary() -> None:
    modules = (
        "services/alert_engine/data.py",
        "services/alert_engine/engine.py",
        "services/alert_engine/notifier.py",
        "services/alert_engine/refresh.py",
        "services/codal_reports_bridge.py",
        "services/fund_sync_service.py",
        "services/inference_service.py",
        "services/ml_registry_lifecycle.py",
        "services/product_signal_outcomes.py",
    )

    for relative_path in modules:
        source = (ROOT / relative_path).read_text(encoding="utf-8")
        assert "from sqlalchemy import" not in source, relative_path
        assert "from sqlalchemy." not in source, relative_path
