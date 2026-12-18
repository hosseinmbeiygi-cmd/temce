"""Create the persisted generated-strategy tables when the legacy chain omitted them."""

from __future__ import annotations

from alembic import op

revision = "0153"
down_revision = "0152"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS generated_strategies (
            id VARCHAR(50) PRIMARY KEY,
            symbol VARCHAR(50) NOT NULL,
            user_id VARCHAR(50) NULL,
            entry_indicator VARCHAR(50) NULL,
            entry_params TEXT NULL,
            entry_condition VARCHAR(50) NULL,
            exit_indicator VARCHAR(50) NULL,
            exit_params TEXT NULL,
            exit_condition VARCHAR(50) NULL,
            filter1_indicator VARCHAR(50) NULL,
            filter1_params TEXT NULL,
            filter1_condition VARCHAR(50) NULL,
            filter2_indicator VARCHAR(50) NULL,
            filter2_params TEXT NULL,
            filter2_condition VARCHAR(50) NULL,
            stop_loss_pct DOUBLE PRECISION NULL,
            take_profit_pct DOUBLE PRECISION NULL,
            trailing_stop VARCHAR(5) NULL,
            sizing_method VARCHAR(20) NULL,
            sizing_value DOUBLE PRECISION NULL,
            total_return_pct DOUBLE PRECISION NULL,
            annualized_return_pct DOUBLE PRECISION NULL,
            sharpe_ratio DOUBLE PRECISION NULL,
            sortino_ratio DOUBLE PRECISION NULL,
            calmar_ratio DOUBLE PRECISION NULL,
            max_drawdown_pct DOUBLE PRECISION NULL,
            win_rate DOUBLE PRECISION NULL,
            profit_factor DOUBLE PRECISION NULL,
            total_trades INTEGER NULL,
            winning_trades INTEGER NULL,
            losing_trades INTEGER NULL,
            score DOUBLE PRECISION NOT NULL,
            strategy_type VARCHAR(50) NULL,
            batch_id VARCHAR(50) NULL,
            status VARCHAR(20) NOT NULL DEFAULT 'active',
            created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT now(),
            updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_generated_strategies_symbol ON generated_strategies (symbol)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_generated_strategies_user_id ON generated_strategies (user_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_generated_strategies_entry_indicator ON generated_strategies (entry_indicator)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_generated_strategies_exit_indicator ON generated_strategies (exit_indicator)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_generated_strategies_sharpe_ratio ON generated_strategies (sharpe_ratio)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_generated_strategies_batch_id ON generated_strategies (batch_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_generated_strategies_status ON generated_strategies (status)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_generated_strategies_score ON generated_strategies (score)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS generated_strategies")
