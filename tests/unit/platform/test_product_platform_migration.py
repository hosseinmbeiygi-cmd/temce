from pathlib import Path


def test_product_platform_migration_follows_current_head_and_declares_all_tables() -> None:
    migration = Path("migrations/versions/0134_product_platform.py")
    assert migration.exists()
    source = migration.read_text(encoding="utf-8")

    assert 'revision = "0134"' in source
    assert 'down_revision = "0133"' in source
    for table in (
        "tenants",
        "tenant_memberships",
        "plans",
        "plan_entitlements",
        "subscriptions",
        "subscription_items",
        "entitlement_grants",
        "usage_counters",
        "api_keys",
        "billing_events",
        "economic_calendar_subscriptions",
    ):
        assert f'CREATE TABLE IF NOT EXISTS "{table}"' in source


def test_product_platform_migration_uses_sqlalchemy_safe_literals() -> None:
    source = Path("migrations/versions/0134_product_platform.py").read_text(encoding="utf-8")

    # SQLAlchemy text() treats ``:name`` as a bind parameter even inside a
    # PostgreSQL string literal. These seed ids must not use colon-prefixed
    # literals or the live upgrade fails before creating the platform tables.
    assert "':free'" not in source
    assert "':base'" not in source
