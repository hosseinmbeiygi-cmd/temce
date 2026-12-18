"""Add missing non-destructive indexes declared by current ORM models.

The index list was derived from the current metadata against the isolated
0155 schema.  ``IF NOT EXISTS`` makes the migration safe when an equivalent
index was provisioned manually.  No existing index is dropped or rewritten.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0156"
down_revision = "0155"
branch_labels = None
depends_on = None


_INDEXES: tuple[tuple[str, str, tuple[str, ...], bool], ...] = (
    ("ix_account_mappings_source_label", "account_mappings", ("source_label",), False),
    ("ix_analysis_reports_company_id", "analysis_reports", ("company_id",), False),
    ("ix_api_keys_created_by", "api_keys", ("created_by",), False),
    ("ix_api_keys_revoked_at", "api_keys", ("revoked_at",), False),
    ("ix_api_keys_tenant_id", "api_keys", ("tenant_id",), False),
    ("ix_audit_trail_user_id", "audit_trail", ("user_id",), False),
    ("ix_codal_financial_statements_import_batch", "codal_financial_statements", ("import_batch",), False),
    ("ix_codal_financial_statements_report_date", "codal_financial_statements", ("report_date",), False),
    ("ix_codal_financial_statements_report_type", "codal_financial_statements", ("report_type",), False),
    ("ix_codal_financial_statements_symbol", "codal_financial_statements", ("symbol",), False),
    ("ix_commodity_funds_symbol", "commodity_funds", ("symbol",), False),
    ("ix_commodity_futures_symbol", "commodity_futures", ("symbol",), False),
    ("ix_commodity_options_symbol", "commodity_options", ("symbol",), False),
    ("ix_commodity_trades_symbol", "commodity_trades", ("symbol",), False),
    ("ix_data_lineage_fact_id", "data_lineage", ("fact_id",), False),
    ("ix_dim_account_canonical_code", "dim_account", ("canonical_code",), True),
    ("ix_dim_company_symbol", "dim_company", ("symbol",), True),
    ("ix_dim_document_company_id", "dim_document", ("company_id",), False),
    ("ix_economic_calendar_subscriptions_enabled", "economic_calendar_subscriptions", ("enabled",), False),
    ("ix_economic_calendar_subscriptions_tenant_id", "economic_calendar_subscriptions", ("tenant_id",), False),
    ("ix_economic_calendar_subscriptions_user_id", "economic_calendar_subscriptions", ("user_id",), False),
    ("ix_entitlement_grants_capability", "entitlement_grants", ("capability",), False),
    ("ix_entitlement_grants_subscription_id", "entitlement_grants", ("subscription_id",), False),
    ("ix_entitlement_grants_tenant_id", "entitlement_grants", ("tenant_id",), False),
    ("ix_entitlement_operations_operator_id", "entitlement_operations", ("operator_id",), False),
    ("ix_entitlement_operations_tenant_id", "entitlement_operations", ("tenant_id",), False),
    ("ix_fact_financials_account_id", "fact_financials", ("account_id",), False),
    ("ix_fact_financials_company_id", "fact_financials", ("company_id",), False),
    ("ix_fact_financials_date_id", "fact_financials", ("date_id",), False),
    ("ix_fact_financials_document_id", "fact_financials", ("document_id",), False),
    ("ix_fact_growth_company_id", "fact_growth", ("company_id",), False),
    ("ix_fact_growth_date_id", "fact_growth", ("date_id",), False),
    ("ix_fact_growth_metric_code", "fact_growth", ("metric_code",), False),
    ("ix_fact_quality_signals_company_id", "fact_quality_signals", ("company_id",), False),
    ("ix_fact_quality_signals_date_id", "fact_quality_signals", ("date_id",), False),
    ("ix_fact_quality_signals_signal_code", "fact_quality_signals", ("signal_code",), False),
    ("ix_fact_ratios_company_id", "fact_ratios", ("company_id",), False),
    ("ix_fact_ratios_date_id", "fact_ratios", ("date_id",), False),
    ("ix_fact_ratios_ratio_code", "fact_ratios", ("ratio_code",), False),
    ("ix_fact_text_analytics_company_id", "fact_text_analytics", ("company_id",), False),
    ("ix_fund_capabilities_fund_id", "fund_capabilities", ("fund_id",), False),
    ("ix_fund_class_alloc_fund", "fund_class_allocations", ("fund_id", "valuation_date"), False),
    ("ix_fund_fof_fund", "fund_fof_valuations", ("fund_id", "valuation_date"), False),
    ("ix_fund_holdings_fund", "fund_holdings", ("fund_id", "period_end_date"), False),
    ("ix_fund_holdings_fund_id", "fund_holdings", ("fund_id",), False),
    ("ix_fund_ingestion_quarantine_fund_id", "fund_ingestion_quarantine", ("fund_id",), False),
    ("ix_fund_ingestion_quarantine_record_fingerprint", "fund_ingestion_quarantine", ("record_fingerprint",), False),
    ("ix_fund_runs_type_started", "fund_ingestion_runs", ("run_type", "started_at"), False),
    ("ix_fund_lifecycle_fund", "fund_lifecycle_events", ("fund_id", "event_date"), False),
    ("ix_fund_market_quotes_cache_fund_id", "fund_market_quotes_cache", ("fund_id",), False),
    ("ix_fund_market_quotes_cache_symbol", "fund_market_quotes_cache", ("symbol",), False),
    ("ix_fund_nav_fund_date", "fund_nav_history", ("fund_id", "nav_date"), False),
    ("ix_fund_nav_history_fund_id", "fund_nav_history", ("fund_id",), False),
    ("ix_fund_recon_fund_date", "fund_nav_reconciliation_runs", ("fund_id", "valuation_date"), False),
    ("ix_fund_ref_reports_fund", "fund_nav_reference_reports", ("fund_id", "nav_date"), False),
    ("ix_fund_nav_results_fund", "fund_nav_results", ("fund_id", "valuation_date"), False),
    ("ix_fund_nav_runs_fund_date", "fund_nav_runs", ("fund_id", "valuation_date"), False),
    ("ix_fund_nav_runs_quality", "fund_nav_runs", ("quality_status", "valuation_date"), False),
    ("ix_fund_nav_runs_fund_id", "fund_nav_runs", ("fund_id",), False),
    ("ix_fund_portfolio_diffs_fund_id", "fund_portfolio_diffs", ("fund_id",), False),
    ("ix_fund_portfolio_reports_fund_id", "fund_portfolio_reports", ("fund_id",), False),
    ("ix_fund_regulator_logs_fund", "fund_regulator_access_logs", ("fund_id", "created_at"), False),
    ("ix_fund_rpt_fund", "fund_related_party_transactions", ("fund_id", "transaction_date"), False),
    ("ix_fund_scores_rank", "fund_scores_history", ("score_date", "rank_overall"), False),
    ("ix_fund_scores_history_fund_id", "fund_scores_history", ("fund_id",), False),
    ("ix_fund_unit_moves_fund", "fund_unit_movements", ("fund_id", "movement_date"), False),
    ("ix_funds_gregorian_date", "funds", ("gregorian_date",), False),
    ("ix_gold_feed_health_attempts_check_id", "gold_feed_health_attempts", ("check_id",), False),
    ("ix_gold_feed_health_attempts_provider", "gold_feed_health_attempts", ("provider",), False),
    ("ix_journal_entries_fund", "journal_entries", ("fund_id", "effective_at"), False),
    ("ix_ml_engineered_features_calculated_at", "ml_engineered_features", ("calculated_at",), False),
    ("ix_ml_engineered_features_target_direction_5d", "ml_engineered_features", ("target_direction_5d",), False),
    ("ix_ml_model_lifecycle_events_actor_id", "ml_model_lifecycle_events", ("actor_id",), False),
    ("ix_ml_model_lifecycle_events_model_id", "ml_model_lifecycle_events", ("model_id",), False),
    ("idx_news_published", "news_items", ("published_at",), False),
    ("ix_news_tags_news_id", "news_tags", ("news_id",), False),
    ("ix_options_symbol", "options", ("symbol",), False),
    ("ix_paper_equity_history_date", "paper_equity_history", ("date",), False),
    ("ix_paper_equity_history_user_id", "paper_equity_history", ("user_id",), False),
    ("ix_paper_signal_snapshots_batch_id", "paper_signal_snapshots", ("batch_id",), False),
    ("ix_paper_signal_snapshots_direction", "paper_signal_snapshots", ("direction",), False),
    ("ix_paper_signal_snapshots_generated_at", "paper_signal_snapshots", ("generated_at",), False),
    ("ix_paper_signal_snapshots_market", "paper_signal_snapshots", ("market",), False),
    ("ix_paper_signal_snapshots_symbol", "paper_signal_snapshots", ("symbol",), False),
    ("ix_paper_signal_snapshots_timeframe", "paper_signal_snapshots", ("timeframe",), False),
    ("ix_paper_trades_closed_at", "paper_trades", ("closed_at",), False),
    ("ix_paper_trades_opened_at", "paper_trades", ("opened_at",), False),
    ("ix_paper_trades_signal_snapshot_id", "paper_trades", ("signal_snapshot_id",), False),
    ("ix_paper_trades_timeframe", "paper_trades", ("timeframe",), False),
    ("ix_plan_entitlements_capability", "plan_entitlements", ("capability",), False),
    ("ix_plan_entitlements_plan_id", "plan_entitlements", ("plan_id",), False),
    ("ix_plans_is_active", "plans", ("is_active",), False),
    ("ix_pre_buy_reviews_sheet_id", "pre_buy_reviews", ("sheet_id",), False),
    ("ix_pre_buy_reviews_symbol", "pre_buy_reviews", ("symbol",), False),
    ("ix_pre_buy_reviews_user_id", "pre_buy_reviews", ("user_id",), False),
    ("ix_pre_buy_sheets_instrument_type", "pre_buy_sheets", ("instrument_type",), False),
    ("ix_pre_buy_sheets_symbol", "pre_buy_sheets", ("symbol",), False),
    ("ix_pre_buy_sheets_user_id", "pre_buy_sheets", ("user_id",), False),
    ("ix_quotes_symbol_date", "quotes", ("symbol", "date"), False),
    ("ix_stockind_date", "stock_indicators_snapshot", ("trade_date",), False),
    ("ix_msales_symbol", "stock_monthly_sales_production", ("symbol", "jalali_year", "jalali_month"), False),
    ("ix_news_symbol_pub", "stock_news_sentiment", ("symbol", "published_at"), False),
    ("ix_obl_symbol_captured", "stock_order_book_l2", ("symbol", "captured_at"), False),
    ("ix_sig_symbol_date", "stock_quant_signals", ("symbol", "signal_date"), False),
    ("ix_subscription_items_plan_id", "subscription_items", ("plan_id",), False),
    ("ix_subscription_items_status", "subscription_items", ("status",), False),
    ("ix_subscription_items_subscription_id", "subscription_items", ("subscription_id",), False),
    ("ix_subscriptions_status", "subscriptions", ("status",), False),
    ("ix_subscriptions_tenant_id", "subscriptions", ("tenant_id",), False),
    ("ix_tenant_memberships_status", "tenant_memberships", ("status",), False),
    ("ix_tenant_memberships_tenant_id", "tenant_memberships", ("tenant_id",), False),
    ("ix_tenant_memberships_user_id", "tenant_memberships", ("user_id",), False),
    ("ix_tenants_slug", "tenants", ("slug",), True),
    ("ix_tenants_status", "tenants", ("status",), False),
    ("ix_trades_symbol_date", "trades", ("symbol", "date"), False),
    ("ix_usage_counters_capability", "usage_counters", ("capability",), False),
    ("ix_usage_counters_tenant_id", "usage_counters", ("tenant_id",), False),
)


def _create_index_if_missing(name: str, table: str, columns: tuple[str, ...], unique: bool) -> None:
    keyword = "UNIQUE " if unique else ""
    quoted_columns = ", ".join(f'"{column}"' for column in columns)
    op.execute(
        sa.text(
            f'CREATE {keyword}INDEX IF NOT EXISTS "{name}" '
            f'ON "{table}" ({quoted_columns})'
        )
    )


def upgrade() -> None:
    for name, table, columns, unique in _INDEXES:
        _create_index_if_missing(name, table, columns, unique)


def downgrade() -> None:
    raise RuntimeError(
        "No automatic downgrade: existing indexes are never removed without "
        "explicit operator review."
    )
