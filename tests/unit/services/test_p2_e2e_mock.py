"""P2-2 E2E (mocked DB): symbol -> history lengths -> decision -> disclaimer, no NaN/inf.

Gate 9 reads the portfolio risk from the paper-trading ledger (audit D-03) and
fails CLOSED when that ledger is unreadable. This test pins an approved, empty
portfolio so the decision pipeline — not the ledger — is what is under test;
the ledger read itself is covered by ``test_portfolio_risk_gate.py``.
"""
import asyncio
import math
from contextlib import contextmanager
from unittest.mock import AsyncMock, patch

from services.portfolio_risk import PortfolioRiskState
from services.quant_signal_orchestrator import EnrichedSignal, QuantSignalOrchestrator


@contextmanager
def _approved_empty_portfolio():
    with patch(
        "services.portfolio_risk.load_portfolio_risk",
        AsyncMock(return_value=PortfolioRiskState(approved=True)),
    ):
        yield


def _sig():
    return EnrichedSignal(
        symbol="E2E", name="e2e", market="stock", direction="buy", timeframe="daily",
        entry_zone="z", stop_loss="95", targets="110", risk_reward="2",
        position_sizing="s", confirmation_condition="c", reason="r",
        invalidation="i", trailing_stop="t", price=100.0, change_pct=7.0,
        rule_score=70.0, ml_score=0.6, boosted_score=70.0, ml_influence_pct=10.0,
        confidence=0.7, calibration_level="medium",
        vote_direction_scores={"buy": 0.7, "sell": 0.2},
        source="test", created_at="now",
        # A releasable stock signal must carry explicit server-side evidence
        # that the bar is closed and the instrument is currently tradable.
        bar_confirmed=True,
        bar_close_at="2026-12-06T09:15:00+03:30",
        execution_status="tradable",
    )


def test_e2e_decision_with_real_history_lengths():
    orch = QuantSignalOrchestrator(session=None)
    # Provide volume history so the liquidity gate scores >= 0.50 (minimum_score).
    # Without volumes the score degrades to 0.30 and the gate blocks the signal.
    volumes = [1_000_000.0] * 60
    history_map = {"E2E": {"volumes": volumes}}
    with _approved_empty_portfolio():
        released, rejected = asyncio.run(
            orch._apply_signal_decision(
                [_sig()], history_lengths={"E2E": 60}, history_map=history_map
            )
        )
    assert len(released) > 0, "valid sample data must release at least one signal"
    assert len(released) + len(rejected) == 1
    for s in released + rejected:
        d = s.to_dict()
        assert "legal_disclaimer" in d and len(d["legal_disclaimer"]) > 10
        for v in (s.price, s.confidence, s.calibrated_probability, s.net_expectancy_r):
            assert math.isfinite(float(v)), f"non-finite {v}"
