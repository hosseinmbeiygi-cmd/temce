from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from apps.api.app import app
from apps.api.dependencies import get_db_session, get_tenant_context
from core.config import settings
from core.security.tokens import create_access_token
from product_platform.tenancy.context import TenantContext
from services.market_signal_product import sign_snapshot, verify_snapshot_signature


def _client() -> TestClient:
    token = create_access_token({"sub": "options-product-test", "roles": ["user"], "type": "access"})
    return TestClient(app, headers={"Authorization": f"Bearer {token}"})


@pytest.fixture(autouse=True)
def _isolated_database_dependency(monkeypatch: pytest.MonkeyPatch):
    class EmptyResult:
        def scalars(self):
            return self

        def all(self):
            return []

    class IsolatedSession:
        async def execute(self, statement):
            if "entitlement_grants" in str(statement):
                return EmptyResult()
            raise RuntimeError("isolated test database has no evidence")

    monkeypatch.setattr(settings, "private_mode", True, raising=False)
    app.dependency_overrides[get_db_session] = lambda: IsolatedSession()
    app.dependency_overrides[get_tenant_context] = lambda: TenantContext(
        "tenant-options-product-test", "options-product-test"
    )
    yield
    app.dependency_overrides.pop(get_db_session, None)
    app.dependency_overrides.pop(get_tenant_context, None)


def _snapshot(**overrides):
    value = {
        "asset_class": "option",
        "symbol": "اختیار-تست",
        "source": "test",
        "observed_at": datetime.now(UTC).isoformat(),
        "status": "confirmed",
        "last_price": 100.0,
        "trend_strength": 0.8,
        "risk_reward": 2.0,
        "liquidity_score": 0.9,
        "entry_price": 101.0,
        "stop_loss_price": 90.0,
        "target1_price": 120.0,
        "option_type": "call",
        "strike": 100.0,
        "underlying_price": 102.0,
        "expiry": "2099-12-31",
        "bid": 99.0,
        "ask": 101.0,
        "implied_volatility": 0.35,
        "risk_free_rate": 0.30,
        "risk_free_source": "market_macro_indicators.akhzar_ytm",
    }
    value.update(overrides)
    return value


def test_product_signal_returns_buy_only_after_all_gates_pass(monkeypatch):
    async def measured_evidence(_session, _snapshot):
        return 22, 30

    async def persisted_signal(_session, _snapshot, _verdict):
        return "msp-test-signal"

    monkeypatch.setattr(
        "apps.api.endpoints.options_strategy.load_server_accuracy_evidence",
        measured_evidence,
    )
    monkeypatch.setattr(
        "apps.api.endpoints.options_strategy.record_product_signal_pending",
        persisted_signal,
    )
    snapshot = _snapshot()
    response = _client().post(
        "/api/v1/options/strategy/product-signal",
        json={
            "snapshot": snapshot,
            "snapshot_signature": sign_snapshot(snapshot),
            "historical_wins": 22,
            "historical_trades": 30,
        },
    )

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["entry_allowed"] is True
    assert data["signal"] == "buy"
    assert data["signal_id"] == "msp-test-signal"


def test_product_signal_cannot_lower_server_accuracy_floor(monkeypatch):
    async def measured_evidence(_session, _snapshot):
        return 0, 1

    monkeypatch.setattr(
        "apps.api.endpoints.options_strategy.load_server_accuracy_evidence",
        measured_evidence,
    )
    snapshot = _snapshot()
    response = _client().post(
        "/api/v1/options/strategy/product-signal",
        json={
            "snapshot": snapshot,
            "snapshot_signature": sign_snapshot(snapshot),
            "target_accuracy": 0.0,
            "minimum_accuracy_sample": 1,
        },
    )

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["entry_allowed"] is False
    assert data["signal"] == "no_entry"
    assert data["validation"]["accuracy_target"] == 0.70
    assert data["validation"]["sample_size"] == 1
    assert "accuracy_sample_insufficient" in data["blocked_reasons"]


def test_product_signal_downgrades_when_outcome_tracking_is_unavailable(monkeypatch):
    async def measured_evidence(_session, _snapshot):
        return 22, 30

    async def unavailable_tracking(_session, _snapshot, _verdict):
        return None

    monkeypatch.setattr(
        "apps.api.endpoints.options_strategy.load_server_accuracy_evidence",
        measured_evidence,
    )
    monkeypatch.setattr(
        "apps.api.endpoints.options_strategy.record_product_signal_pending",
        unavailable_tracking,
    )
    snapshot = _snapshot()
    snapshot["snapshot_id"] = "option-snapshot-no-tracking"
    response = _client().post(
        "/api/v1/options/strategy/product-signal",
        json={"snapshot": snapshot, "snapshot_signature": sign_snapshot(snapshot)},
    )

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["entry_allowed"] is False
    assert data["signal"] == "no_entry"
    assert "signal_tracking_unavailable" in data["blocked_reasons"]


def test_product_signal_post_requires_authenticated_user():
    response = TestClient(app).post(
        "/api/v1/options/strategy/product-signal",
        json={"snapshot": _snapshot()},
    )

    assert response.status_code in (401, 403)


def test_from_market_post_requires_authenticated_user():
    response = TestClient(app).post(
        "/api/v1/options/strategy/product-signal/from-market",
        json={"symbol": "اختیار-تست"},
    )

    assert response.status_code in (401, 403)


def test_product_signal_rejects_unattested_snapshot_even_with_accuracy(monkeypatch):
    async def measured_evidence(_session, _snapshot):
        return 22, 30

    monkeypatch.setattr(
        "apps.api.endpoints.options_strategy.load_server_accuracy_evidence",
        measured_evidence,
    )
    response = _client().post(
        "/api/v1/options/strategy/product-signal",
        json={"snapshot": _snapshot(), "historical_wins": 30, "historical_trades": 30},
    )

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["entry_allowed"] is False
    assert data["signal"] == "no_entry"
    assert "snapshot_not_attested" in data["blocked_reasons"]


def test_product_signal_rejects_tampered_snapshot_signature(monkeypatch):
    async def measured_evidence(_session, _snapshot):
        return 22, 30

    monkeypatch.setattr(
        "apps.api.endpoints.options_strategy.load_server_accuracy_evidence",
        measured_evidence,
    )
    snapshot = _snapshot()
    signature = sign_snapshot(snapshot)
    snapshot["underlying_price"] = 999.0
    response = _client().post(
        "/api/v1/options/strategy/product-signal",
        json={"snapshot": snapshot, "snapshot_signature": signature},
    )

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["entry_allowed"] is False
    assert "snapshot_not_attested" in data["blocked_reasons"]


def test_option_snapshot_endpoint_returns_server_attestation(monkeypatch):
    snapshot = _snapshot()

    async def authoritative_snapshot(_session, symbol):
        assert symbol == "اختیار-سرور"
        return snapshot

    monkeypatch.setattr(
        "apps.api.endpoints.options_strategy.load_authoritative_option_snapshot",
        authoritative_snapshot,
    )
    response = _client().get(
        "/api/v1/options/strategy/product-signal/option-snapshot/%D8%A7%D8%AE%D8%AA%DB%8C%D8%A7%D8%B1-%D8%B3%D8%B1%D9%88%D8%B1"
    )

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["snapshot"]["symbol"] == "اختیار-تست"
    assert verify_snapshot_signature(data["snapshot"], data["snapshot_signature"]) is True


def test_from_market_endpoint_loads_and_evaluates_server_snapshot(monkeypatch):
    snapshot = _snapshot(snapshot_id="option-42")

    async def authoritative_snapshot(_session, symbol):
        assert symbol == "اختیار-بازار"
        return snapshot

    async def measured_evidence(_session, _snapshot):
        return 22, 30

    async def persisted_signal(_session, _snapshot, _verdict):
        return "msp-from-market"

    monkeypatch.setattr(
        "apps.api.endpoints.options_strategy.load_authoritative_option_snapshot",
        authoritative_snapshot,
    )
    monkeypatch.setattr(
        "apps.api.endpoints.options_strategy.load_server_accuracy_evidence",
        measured_evidence,
    )
    monkeypatch.setattr(
        "apps.api.endpoints.options_strategy.record_product_signal_pending",
        persisted_signal,
    )

    response = _client().post(
        "/api/v1/options/strategy/product-signal/from-market",
        json={"symbol": "اختیار-بازار"},
    )

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["entry_allowed"] is True
    assert data["signal"] == "buy"
    assert data["signal_id"] == "msp-from-market"


def test_from_market_endpoint_supports_server_owned_gold_snapshot(monkeypatch):
    snapshot = _snapshot(
        asset_class="gold",
        symbol="XAUUSD",
        source="brsapi_commodity_prices",
        snapshot_id="gold-42",
    )

    async def authoritative_metal_snapshot(_session, asset_class, symbol):
        assert (asset_class, symbol) == ("gold", "XAUUSD")
        return snapshot

    async def measured_evidence(_session, _snapshot):
        return 22, 30

    async def persisted_signal(_session, _snapshot, _verdict):
        return "msp-gold-from-market"

    monkeypatch.setattr(
        "apps.api.endpoints.options_strategy.load_authoritative_metal_snapshot",
        authoritative_metal_snapshot,
    )
    monkeypatch.setattr(
        "apps.api.endpoints.options_strategy.load_server_accuracy_evidence",
        measured_evidence,
    )
    monkeypatch.setattr(
        "apps.api.endpoints.options_strategy.record_product_signal_pending",
        persisted_signal,
    )

    response = _client().post(
        "/api/v1/options/strategy/product-signal/from-market",
        json={"asset_class": "gold", "symbol": "XAUUSD"},
    )

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["asset_class"] == "gold"
    assert data["entry_allowed"] is True
    assert data["signal"] == "buy"
    assert data["signal_id"] == "msp-gold-from-market"


def test_from_market_endpoint_explains_missing_snapshot(monkeypatch):
    async def authoritative_snapshot(_session, _symbol):
        return None

    monkeypatch.setattr(
        "apps.api.endpoints.options_strategy.load_authoritative_option_snapshot",
        authoritative_snapshot,
    )
    response = _client().post(
        "/api/v1/options/strategy/product-signal/from-market",
        json={"symbol": "اختیار-ناموجود"},
    )

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["entry_allowed"] is False
    assert data["signal"] == "no_entry"
    assert data["blocked_reasons"] == ["authoritative_snapshot_unavailable"]


def test_product_signal_explains_no_entry_on_incomplete_quote():
    response = _client().post(
        "/api/v1/options/strategy/product-signal",
        json={"snapshot": _snapshot(bid=None, ask=None), "historical_wins": 22, "historical_trades": 30},
    )

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["entry_allowed"] is False
    assert data["signal"] == "no_entry"
    assert "option_quote_incomplete" in data["blocked_reasons"]


def test_product_signal_does_not_treat_client_accuracy_counts_as_evidence():
    response = _client().post(
        "/api/v1/options/strategy/product-signal",
        json={"snapshot": _snapshot(), "historical_wins": 30, "historical_trades": 30},
    )

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["entry_allowed"] is False
    assert data["signal"] == "no_entry"
    assert data["validation"]["accuracy_source"] == "server_signal_accuracy"
    assert "accuracy_sample_insufficient" in data["blocked_reasons"]


def test_option_strategy_lifecycle_is_scoped_to_tenant_and_user():
    strategy_id = "tenant-scope-options-product-test"
    tenant_a = TenantContext("tenant-a", "user-a")
    tenant_b = TenantContext("tenant-b", "user-b")

    app.dependency_overrides[get_tenant_context] = lambda: tenant_a
    try:
        token_a = create_access_token({"sub": "user-a", "roles": ["user"], "type": "access"})
        created = TestClient(
            app, headers={"Authorization": f"Bearer {token_a}"}
        ).post(f"/api/v1/options/strategy/lifecycle/{strategy_id}/create")
        assert created.status_code == 200, created.text

        app.dependency_overrides[get_tenant_context] = lambda: tenant_b
        token_b = create_access_token({"sub": "user-b", "roles": ["user"], "type": "access"})
        transitioned = TestClient(
            app, headers={"Authorization": f"Bearer {token_b}"}
        ).post(
            f"/api/v1/options/strategy/lifecycle/{strategy_id}/transition",
            json={"to_status": "PENDING_APPROVAL"},
        )
        assert transitioned.status_code == 200, transitioned.text
        assert transitioned.json()["success"] is False
    finally:
        app.dependency_overrides.pop(get_tenant_context, None)
