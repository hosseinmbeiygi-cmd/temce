"""Add runtime tables that were present in ORM metadata but absent from the chain.

This is an additive migration for the private-product surfaces.  It intentionally
does not remove legacy tables or rewrite existing columns; those differences are
reported separately by ``alembic check`` and require an independent review.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0154"
down_revision = "0153"
branch_labels = None
depends_on = None


def _relation_kind(name: str) -> str | None:
    """Return the PostgreSQL relation kind without replacing existing objects."""

    if getattr(op.get_context(), "as_sql", False):
        return None
    return op.get_bind().execute(
        sa.text(
            "SELECT c.relkind::text "
            "FROM pg_catalog.pg_class AS c "
            "JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND c.relname = :name"
        ),
        {"name": name},
    ).scalar_one_or_none()


def upgrade() -> None:
    op.create_table(
        "generation_batches",
        sa.Column("id", sa.String(50), primary_key=True),
        sa.Column("symbols", sa.Text()),
        sa.Column("total_configs", sa.Integer()),
        sa.Column("pre_filtered", sa.Integer()),
        sa.Column("tested", sa.Integer()),
        sa.Column("passed_filter", sa.Integer()),
        sa.Column("saved_to_db", sa.Integer()),
        sa.Column("status", sa.String(20), server_default=sa.text("'queued'")),
        sa.Column("started_at", sa.DateTime()),
        sa.Column("completed_at", sa.DateTime()),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("now()")),
    )

    op.create_table(
        "option_contracts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("symbol", sa.String(50), nullable=False),
        sa.Column("underlying_symbol", sa.String(50), nullable=False),
        sa.Column("underlying_isin", sa.String(20)),
        sa.Column("option_type", sa.String(10), nullable=False),
        sa.Column("strike_price", sa.Float(), nullable=False),
        sa.Column("expiry_date", sa.Date(), nullable=False),
        sa.Column("contract_size", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(10), nullable=False),
        sa.Column("style", sa.String(20), nullable=False),
        sa.Column("settlement_mode", sa.String(20), nullable=False),
        sa.Column("asset_class", sa.String(30), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("isin", sa.String(20)),
        sa.Column("market", sa.String(10), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_option_contracts_underlying_symbol", "option_contracts", ["underlying_symbol"])
    op.create_index("idx_option_underlying_expiry", "option_contracts", ["underlying_symbol", "expiry_date"])
    op.create_index("idx_option_type_expiry", "option_contracts", ["option_type", "expiry_date"])
    op.create_index("ix_option_contracts_symbol", "option_contracts", ["symbol"], unique=True)

    op.create_table(
        "option_snapshots",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("contract_id", sa.Integer(), sa.ForeignKey("option_contracts.id"), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("open_price", sa.Float(), nullable=False),
        sa.Column("high_price", sa.Float(), nullable=False),
        sa.Column("low_price", sa.Float(), nullable=False),
        sa.Column("close_price", sa.Float(), nullable=False),
        sa.Column("settlement_price", sa.Float()),
        sa.Column("last_price", sa.Float(), nullable=False),
        sa.Column("volume", sa.Integer(), nullable=False),
        sa.Column("open_interest", sa.Integer(), nullable=False),
        sa.Column("bid_price", sa.Float()),
        sa.Column("ask_price", sa.Float()),
        sa.Column("bid_volume", sa.Integer()),
        sa.Column("ask_volume", sa.Integer()),
        sa.Column("implied_volatility", sa.Float()),
        sa.Column("delta", sa.Float()),
        sa.Column("gamma", sa.Float()),
        sa.Column("theta", sa.Float()),
        sa.Column("vega", sa.Float()),
        sa.Column("rho", sa.Float()),
        sa.Column("underlying_price", sa.Float()),
        sa.Column("block_volume", sa.Integer(), nullable=False),
        sa.Column("meta", postgresql.JSONB()),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("contract_id", "date", name="uq_snapshot_contract_date"),
    )
    op.create_index("ix_option_snapshots_contract_id", "option_snapshots", ["contract_id"])
    op.create_index("ix_option_snapshots_date", "option_snapshots", ["date"])
    op.create_index("idx_snapshot_date", "option_snapshots", ["date"])

    op.create_table(
        "option_trades",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("contract_id", sa.Integer(), sa.ForeignKey("option_contracts.id"), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("time", sa.String(10)),
        sa.Column("side", sa.String(10), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("price", sa.Float(), nullable=False),
        sa.Column("value", sa.Float(), nullable=False),
        sa.Column("is_block_trade", sa.Boolean(), nullable=False),
        sa.Column("meta", postgresql.JSONB()),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_option_trades_contract_id", "option_trades", ["contract_id"])
    op.create_index("ix_option_trades_date", "option_trades", ["date"])

    op.create_table(
        "open_interest_history",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("contract_id", sa.Integer(), sa.ForeignKey("option_contracts.id"), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("open_interest", sa.Integer(), nullable=False),
        sa.Column("change_oi", sa.Integer(), nullable=False),
        sa.Column("change_pct", sa.Float()),
        sa.UniqueConstraint("contract_id", "date", name="uq_oi_contract_date"),
    )
    op.create_index("ix_open_interest_history_contract_id", "open_interest_history", ["contract_id"])
    op.create_index("ix_open_interest_history_date", "open_interest_history", ["date"])

    op.create_table(
        "volatility_surface",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("underlying_symbol", sa.String(50), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("strike", sa.Float(), nullable=False),
        sa.Column("expiry_date", sa.Date(), nullable=False),
        sa.Column("days_to_expiry", sa.Integer(), nullable=False),
        sa.Column("moneyness", sa.Float()),
        sa.Column("implied_volatility", sa.Float(), nullable=False),
        sa.Column("option_type", sa.String(10), nullable=False),
        sa.UniqueConstraint(
            "underlying_symbol", "date", "strike", "expiry_date", name="uq_surface_point"
        ),
    )
    op.create_index("ix_volatility_surface_underlying_symbol", "volatility_surface", ["underlying_symbol"])
    op.create_index("ix_volatility_surface_date", "volatility_surface", ["date"])

    op.create_table(
        "corporate_actions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("symbol", sa.String(50), nullable=False),
        sa.Column("action_type", sa.String(30), nullable=False),
        sa.Column("ex_date", sa.Date(), nullable=False),
        sa.Column("record_date", sa.Date()),
        sa.Column("params", postgresql.JSONB(), nullable=False),
        sa.Column("applied", sa.Boolean(), nullable=False),
        sa.Column("source", sa.String(30), nullable=False),
        sa.Column("raw_text", sa.Text()),
    )
    op.create_index("ix_corporate_actions_ex_date", "corporate_actions", ["ex_date"])
    op.create_index("ix_corporate_actions_symbol", "corporate_actions", ["symbol"])

    op.create_table(
        "symbol_alerts",
        sa.Column("id", sa.String(50), primary_key=True),
        sa.Column("user_id", sa.String(50), nullable=False),
        sa.Column("symbol", sa.String(50), nullable=False),
        sa.Column("market", sa.String(20)),
        sa.Column("base_price", sa.Float(), nullable=False, server_default=sa.text("'0'")),
        sa.Column("trigger_rules", sa.Text()),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_symbol_alerts_user_id", "symbol_alerts", ["user_id"])
    op.create_index("ix_symbol_alerts_symbol", "symbol_alerts", ["symbol"])
    op.create_index("ix_symbol_alerts_is_active", "symbol_alerts", ["is_active"])

    op.create_table(
        "symbol_assessment_snapshots",
        sa.Column("id", sa.String(50), primary_key=True),
        sa.Column("user_id", sa.String(50), nullable=False),
        sa.Column("symbol", sa.String(50), nullable=False),
        sa.Column("market", sa.String(20)),
        sa.Column("market_metrics", sa.Text()),
        sa.Column("ml_prediction", sa.Text()),
        sa.Column("backtest_summary", sa.Text()),
        sa.Column("codal_signals", sa.Text()),
        sa.Column("decision_summary", sa.Text()),
        sa.Column("last_evaluated_at", sa.DateTime()),
    )
    op.create_index("ix_symbol_assessment_snapshots_user_id", "symbol_assessment_snapshots", ["user_id"])
    op.create_index("ix_symbol_assessment_snapshots_symbol", "symbol_assessment_snapshots", ["symbol"])

    if _relation_kind("daily_history") is None:
        op.create_table(
            "daily_history",
            sa.Column("symbol_id", sa.BigInteger(), primary_key=True),
            sa.Column("trade_date", sa.Date(), primary_key=True),
            sa.Column("trade_count", sa.Integer()),
            sa.Column("trade_volume", sa.BigInteger()),
            sa.Column("trade_value", sa.Numeric()),
            sa.Column("price_min", sa.Numeric()),
            sa.Column("price_max", sa.Numeric()),
            sa.Column("price_yesterday", sa.Numeric()),
            sa.Column("price_first", sa.Numeric()),
            sa.Column("price_last", sa.Numeric()),
            sa.Column("price_last_change", sa.Numeric()),
            sa.Column("price_last_change_pct", sa.Numeric()),
            sa.Column("price_close", sa.Numeric()),
            sa.Column("price_close_change", sa.Numeric()),
            sa.Column("price_close_change_pct", sa.Numeric()),
        )

    if _relation_kind("intraday_trades") is None:
        op.create_table(
            "intraday_trades",
            sa.Column("symbol_id", sa.BigInteger(), primary_key=True),
            sa.Column("trade_date", sa.Date(), primary_key=True),
            sa.Column("seq_no", sa.Integer(), primary_key=True),
            sa.Column("time", sa.Time(), nullable=False),
            sa.Column("volume", sa.Integer(), nullable=False),
            sa.Column("price", sa.Numeric(), nullable=False),
            sa.Column("is_canceled", sa.Boolean(), server_default=sa.text("false")),
        )

    for table in (
        "daily_adjust_factors",
        "decision_results",
        "fund_ingestion_runs",
        "fund_market_quotes_cache",
        "fund_portfolio_diffs",
        "fund_symbol_aliases",
    ):
        op.add_column(
            table,
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("now()")),
        )


def downgrade() -> None:
    raise RuntimeError(
        "No automatic downgrade: 0154 owns product data tables and requires "
        "explicit operator review before any destructive rollback."
    )
