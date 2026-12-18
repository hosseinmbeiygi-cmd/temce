"""Add tenant, entitlement, usage and billing foundation tables."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0134"
down_revision = "0133"
branch_labels = None
depends_on = None


TABLES = (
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
)


def _execute(sql: str) -> None:
    op.execute(sa.text(sql))


def upgrade() -> None:
    _execute(
        '''
        CREATE TABLE IF NOT EXISTS "tenants" (
            id VARCHAR(50) PRIMARY KEY,
            slug VARCHAR(80) NOT NULL UNIQUE,
            name VARCHAR(160) NOT NULL,
            status VARCHAR(20) NOT NULL DEFAULT 'active',
            created_at TIMESTAMP NOT NULL DEFAULT now()
        )
        '''
    )
    _execute(
        '''
        CREATE TABLE IF NOT EXISTS "tenant_memberships" (
            id VARCHAR(50) PRIMARY KEY,
            tenant_id VARCHAR(50) NOT NULL REFERENCES "tenants"(id) ON DELETE CASCADE,
            user_id VARCHAR(50) NOT NULL REFERENCES "users"(id) ON DELETE CASCADE,
            role VARCHAR(30) NOT NULL DEFAULT 'member',
            status VARCHAR(20) NOT NULL DEFAULT 'active',
            created_at TIMESTAMP NOT NULL DEFAULT now(),
            CONSTRAINT uq_tenant_memberships_tenant_user UNIQUE (tenant_id, user_id)
        )
        '''
    )
    _execute(
        '''
        CREATE TABLE IF NOT EXISTS "plans" (
            id VARCHAR(50) PRIMARY KEY,
            name VARCHAR(120) NOT NULL,
            is_public BOOLEAN NOT NULL DEFAULT true,
            is_active BOOLEAN NOT NULL DEFAULT true,
            created_at TIMESTAMP NOT NULL DEFAULT now()
        )
        '''
    )
    _execute(
        '''
        CREATE TABLE IF NOT EXISTS "plan_entitlements" (
            id VARCHAR(50) PRIMARY KEY,
            plan_id VARCHAR(50) NOT NULL REFERENCES "plans"(id) ON DELETE CASCADE,
            capability VARCHAR(120) NOT NULL,
            quota_limit INTEGER,
            created_at TIMESTAMP NOT NULL DEFAULT now(),
            CONSTRAINT uq_plan_entitlements_plan_capability UNIQUE (plan_id, capability)
        )
        '''
    )
    _execute(
        '''
        CREATE TABLE IF NOT EXISTS "subscriptions" (
            id VARCHAR(50) PRIMARY KEY,
            tenant_id VARCHAR(50) NOT NULL REFERENCES "tenants"(id) ON DELETE CASCADE,
            provider VARCHAR(40) NOT NULL DEFAULT 'internal',
            provider_subscription_id VARCHAR(160),
            status VARCHAR(30) NOT NULL DEFAULT 'active',
            current_period_start TIMESTAMP,
            current_period_end TIMESTAMP,
            cancelled_at TIMESTAMP,
            created_at TIMESTAMP NOT NULL DEFAULT now(),
            CONSTRAINT uq_subscriptions_provider_external_id UNIQUE (provider, provider_subscription_id)
        )
        '''
    )
    _execute(
        '''
        CREATE TABLE IF NOT EXISTS "subscription_items" (
            id VARCHAR(50) PRIMARY KEY,
            subscription_id VARCHAR(50) NOT NULL REFERENCES "subscriptions"(id) ON DELETE CASCADE,
            plan_id VARCHAR(50) REFERENCES "plans"(id) ON DELETE SET NULL,
            add_on_key VARCHAR(120) NOT NULL,
            status VARCHAR(20) NOT NULL DEFAULT 'active',
            created_at TIMESTAMP NOT NULL DEFAULT now(),
            CONSTRAINT uq_subscription_items_subscription_addon UNIQUE (subscription_id, add_on_key)
        )
        '''
    )
    _execute(
        '''
        CREATE TABLE IF NOT EXISTS "entitlement_grants" (
            id VARCHAR(50) PRIMARY KEY,
            tenant_id VARCHAR(50) NOT NULL REFERENCES "tenants"(id) ON DELETE CASCADE,
            subscription_id VARCHAR(50) REFERENCES "subscriptions"(id) ON DELETE SET NULL,
            capability VARCHAR(120) NOT NULL,
            effect VARCHAR(10) NOT NULL DEFAULT 'allow',
            source VARCHAR(160) NOT NULL,
            starts_at TIMESTAMP,
            ends_at TIMESTAMP,
            created_at TIMESTAMP NOT NULL DEFAULT now(),
            CONSTRAINT uq_entitlement_grants_tenant_capability_source
                UNIQUE (tenant_id, capability, source, starts_at)
        )
        '''
    )
    _execute(
        '''
        CREATE TABLE IF NOT EXISTS "usage_counters" (
            id VARCHAR(50) PRIMARY KEY,
            tenant_id VARCHAR(50) NOT NULL REFERENCES "tenants"(id) ON DELETE CASCADE,
            capability VARCHAR(120) NOT NULL,
            period VARCHAR(40) NOT NULL,
            consumed INTEGER NOT NULL DEFAULT 0,
            created_at TIMESTAMP NOT NULL DEFAULT now(),
            CONSTRAINT uq_usage_counters_tenant_capability_period
                UNIQUE (tenant_id, capability, period)
        )
        '''
    )
    _execute(
        '''
        CREATE TABLE IF NOT EXISTS "api_keys" (
            id VARCHAR(50) PRIMARY KEY,
            tenant_id VARCHAR(50) NOT NULL REFERENCES "tenants"(id) ON DELETE CASCADE,
            created_by VARCHAR(50) REFERENCES "users"(id) ON DELETE SET NULL,
            name VARCHAR(120) NOT NULL,
            token_hash VARCHAR(128) NOT NULL UNIQUE,
            scopes TEXT NOT NULL DEFAULT '[]',
            revoked_at TIMESTAMP,
            last_used_at TIMESTAMP,
            created_at TIMESTAMP NOT NULL DEFAULT now()
        )
        '''
    )
    _execute(
        '''
        CREATE TABLE IF NOT EXISTS "billing_events" (
            id VARCHAR(50) PRIMARY KEY,
            provider VARCHAR(40) NOT NULL,
            provider_event_id VARCHAR(160) NOT NULL,
            event_type VARCHAR(120) NOT NULL,
            payload_json TEXT NOT NULL,
            processed_at TIMESTAMP,
            created_at TIMESTAMP NOT NULL DEFAULT now(),
            CONSTRAINT uq_billing_events_provider_event UNIQUE (provider, provider_event_id)
        )
        '''
    )
    _execute(
        '''
        CREATE TABLE IF NOT EXISTS "economic_calendar_subscriptions" (
            id VARCHAR(50) PRIMARY KEY,
            tenant_id VARCHAR(50) NOT NULL REFERENCES "tenants"(id) ON DELETE CASCADE,
            user_id VARCHAR(50) NOT NULL REFERENCES "users"(id) ON DELETE CASCADE,
            name VARCHAR(160) NOT NULL,
            channel VARCHAR(20) NOT NULL,
            email VARCHAR(255),
            telegram_id VARCHAR(64),
            min_importance INTEGER NOT NULL DEFAULT 3,
            categories TEXT NOT NULL DEFAULT '[]',
            enabled BOOLEAN NOT NULL DEFAULT true,
            created_at TIMESTAMP NOT NULL DEFAULT now(),
            CONSTRAINT uq_economic_calendar_subscriptions_owner_id UNIQUE (tenant_id, user_id, id)
        )
        '''
    )

    _execute(
        """
        INSERT INTO plans (id, name, is_public, is_active)
        VALUES
            ('free', 'Free', true, true),
            ('pro', 'Pro', true, true),
            ('institutional', 'Institutional', false, true)
        ON CONFLICT (id) DO NOTHING
        """
    )
    _execute(
        """
        INSERT INTO plan_entitlements (id, plan_id, capability, quota_limit)
        VALUES
            ('free-market-basic', 'free', 'market.read.basic', 0),
            ('free-signals-basic', 'free', 'signals.basic', 1000),
            ('free-backtest-basic', 'free', 'backtest.basic', 20),
            ('free-alerts-basic', 'free', 'alerts.basic', 10),
            ('free-reports-export', 'free', 'reports.export', 20),
            ('free-api-access', 'free', 'api.access', 1000),
            ('pro-market-realtime', 'pro', 'market.read.realtime', 0),
            ('pro-signals-pro', 'pro', 'signals.pro', 10000),
            ('pro-backtest-pro', 'pro', 'backtest.pro', 500),
            ('pro-alerts-custom', 'pro', 'alerts.custom', 100),
            ('pro-ml-predict', 'pro', 'ml.predict', 1000),
            ('institutional-ml-train', 'institutional', 'ml.train', 100),
            ('institutional-market-realtime', 'institutional', 'market.read.realtime', 0)
        ON CONFLICT (plan_id, capability) DO NOTHING
        """
    )
    # Backfill one private tenant and the free base plan for legacy users. The
    # deterministic ids make this safe to rerun after a partially completed
    # deployment and keep existing accounts inside an explicit tenant boundary.
    _execute(
        """
        INSERT INTO tenants (id, slug, name, status)
        SELECT 'ten-' || md5(u.id), 'user-' || md5(u.id), COALESCE(NULLIF(u.full_name, ''), u.username), 'active'
        FROM users u
        WHERE NOT EXISTS (
            SELECT 1 FROM tenant_memberships m WHERE m.user_id = u.id AND m.status = 'active'
        )
        ON CONFLICT (id) DO NOTHING
        """
    )
    _execute(
        """
        INSERT INTO tenant_memberships (id, tenant_id, user_id, role, status)
        SELECT 'mem-' || md5(u.id), 'ten-' || md5(u.id), u.id, 'owner', 'active'
        FROM users u
        WHERE NOT EXISTS (
            SELECT 1 FROM tenant_memberships m WHERE m.user_id = u.id AND m.status = 'active'
        )
        ON CONFLICT (tenant_id, user_id) DO NOTHING
        """
    )
    _execute(
        """
        INSERT INTO subscriptions (id, tenant_id, provider, status)
        SELECT 'sub-' || md5(t.id || '-free'), t.id, 'internal', 'active'
        FROM tenants t
        WHERE NOT EXISTS (
            SELECT 1 FROM subscriptions s WHERE s.tenant_id = t.id AND s.status = 'active'
        )
        ON CONFLICT (id) DO NOTHING
        """
    )
    _execute(
        """
        INSERT INTO subscription_items (id, subscription_id, plan_id, add_on_key, status)
        SELECT 'sitem-' || md5(s.id || '-base'), s.id, 'free', 'base-plan', 'active'
        FROM subscriptions s
        WHERE s.provider = 'internal' AND s.status = 'active'
          AND NOT EXISTS (
              SELECT 1 FROM subscription_items i
              WHERE i.subscription_id = s.id AND i.add_on_key = 'base-plan'
          )
        ON CONFLICT (subscription_id, add_on_key) DO NOTHING
        """
    )


def downgrade() -> None:
    for table in reversed(TABLES):
        _execute(f'DROP TABLE IF EXISTS "{table}" CASCADE')
