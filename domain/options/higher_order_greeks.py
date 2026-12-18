"""Higher-order Greeks computation for options.

Extends the basic Greeks (delta, gamma, theta, vega, rho) with:
- Speed: dGamma/dS (sensitivity of gamma to spot price changes)
- Charm: dDelta/dT (delta decay over time, also called delta bleed)
- Vanna: dDelta/dSigma (sensitivity of delta to volatility changes)
- Vomma: dVega/dSigma (sensitivity of vega to volatility, also called volga)
- Ultima: dVomma/dSigma
- Color: dGamma/dT (gamma decay over time)

Used for dynamic hedging and risk management of options portfolios.
"""
from __future__ import annotations

import math

from scipy import stats

from core.trading_constants import CALENDAR_DAYS_PER_YEAR as _CDAYS


def _bs_d1(S: float, K: float, T: float, r: float, sigma: float) -> float:  # noqa: N803
    if T <= 0 or sigma <= 0 or S <= 0 or K <= 0:
        return 0.0
    denominator = sigma * math.sqrt(T)
    # A positive T and sigma can still underflow here (for example
    # 1e-300 * sqrt(1e-300) == 0.0).  At that scale a higher-order Greek
    # is not numerically resolvable; returning the neutral value keeps the
    # domain contract finite and lets the caller report a valid snapshot.
    if not math.isfinite(denominator) or denominator <= 0:
        return 0.0
    numerator = math.log(S / K) + (r + 0.5 * sigma**2) * T
    if not math.isfinite(numerator):
        return 0.0
    value = numerator / denominator
    return value if math.isfinite(value) else 0.0


def _bs_d2(d1: float, sigma: float, T: float) -> float:  # noqa: N803
    return d1 - sigma * math.sqrt(T)


def speed(S: float, K: float, T: float, r: float, sigma: float, option_type: str = "call") -> float:  # noqa: N803
    """Speed: third-order Greek. dGamma/dS = -gamma / S * (d1/(sigma*sqrt(T)) + 1).

    Measures the rate of change of gamma with respect to changes in the underlying price.
    Important for delta-hedging in volatile markets.
    """
    if T <= 0 or sigma <= 0 or S <= 0:
        return 0.0
    import math as _m

    _vol_time = sigma * _m.sqrt(T)
    if not _m.isfinite(_vol_time) or _vol_time <= 0:
        return 0.0
    d1 = _bs_d1(S, K, T, r, sigma)
    _den = S * _vol_time
    if not _m.isfinite(_den) or _den < 1e-12:
        return 0.0
    gamma_val = stats.norm.pdf(d1) / _den
    out = float(-gamma_val / S * (d1 / _vol_time + 1))
    return out if _m.isfinite(out) else 0.0


def charm(S: float, K: float, T: float, r: float, sigma: float, option_type: str = "call") -> float:  # noqa: N803
    """Charm: dDelta/dT (delta decay per unit time).

    Also called "delta bleed" or "delta decay". Implemented for the
    zero-dividend-yield case (q = 0), which matches the TSE options market
    where the underlying has no dividend yield:
    For call: charm = -N'(d1) * (r/(sigma*sqrt(T)) - d2/(2*T))
    For put:  charm = +N'(d1) * (r/(sigma*sqrt(T)) - d2/(2*T))
    """
    if T <= 0 or sigma <= 0 or S <= 0:
        return 0.0
    sqrt_T = math.sqrt(T)
    vol_time = sigma * sqrt_T
    if not math.isfinite(vol_time) or vol_time <= 0 or not math.isfinite(1 / (2 * T)):
        return 0.0
    d1 = _bs_d1(S, K, T, r, sigma)
    d2 = d1 - vol_time
    npdf_d1 = stats.norm.pdf(d1)
    sqrt_T = math.sqrt(T)  # noqa: N806

    # Result is dDelta/dT per year → divide by _CDAYS for per calendar day
    # (consistent with theta convention in pricing.py)
    value = (-(npdf_d1 * (r / vol_time - d2 / (2 * T))) if option_type == "call"
             else npdf_d1 * (r / vol_time - d2 / (2 * T))) / _CDAYS
    return float(value) if math.isfinite(value) else 0.0


def vanna(S: float, K: float, T: float, r: float, sigma: float) -> float:  # noqa: N803
    """Vanna: dDelta/dSigma = dVega/dS.

    Measures sensitivity of delta to changes in implied volatility.
    Important for vol-gamma trading.
    Vanna = -N'(d1) * d2 / sigma
    """
    if T <= 0 or sigma <= 0 or S <= 0:
        return 0.0
    vol_time = sigma * math.sqrt(T)
    if not math.isfinite(vol_time) or vol_time <= 0:
        return 0.0
    d1 = _bs_d1(S, K, T, r, sigma)
    d2 = d1 - vol_time
    value = -stats.norm.pdf(d1) * d2 / sigma
    return float(value) if math.isfinite(value) else 0.0


def vomma(S: float, K: float, T: float, r: float, sigma: float) -> float:  # noqa: N803
    """Vomma: dVega/dSigma = d2V/dSigma2.

    Also called "volga" or "volconv". Measures sensitivity of vega to changes in volatility.
    Important for vega-hedging.
    Vomma = Vega * d1 * d2 / sigma
    """
    if T <= 0 or sigma <= 0 or S <= 0:
        return 0.0
    vol_time = sigma * math.sqrt(T)
    if not math.isfinite(vol_time) or vol_time <= 0:
        return 0.0
    d1 = _bs_d1(S, K, T, r, sigma)
    d2 = d1 - vol_time
    # Use unscaled vega in the formula dVega/dSigma; the /100 form would give
    # a value 100× too small (audit OF7: measured 9878% error).
    vega_unscaled = S * stats.norm.pdf(d1) * math.sqrt(T)
    value = vega_unscaled * d1 * d2 / sigma
    return float(value) if math.isfinite(value) else 0.0


def color(S: float, K: float, T: float, r: float, sigma: float) -> float:  # noqa: N803
    """Color: dGamma/dT (gamma decay per unit time).

    Measures how gamma changes as time passes.
    Important for managing gamma risk near expiry.
    """
    if T <= 0 or sigma <= 0 or S <= 0:
        return 0.0
    import math as _m

    _vol_time = sigma * _m.sqrt(T)
    if not _m.isfinite(_vol_time) or _vol_time <= 0 or not _m.isfinite(1 / (2 * T)):
        return 0.0
    d1 = _bs_d1(S, K, T, r, sigma)
    d2 = d1 - _vol_time
    _den = S * _vol_time
    if not _m.isfinite(_den) or _den < 1e-12:
        return 0.0
    gamma_val = stats.norm.pdf(d1) / _den
    out = float(-gamma_val * (
        r + (r - 0.5 * sigma**2) * d1 / _vol_time
        + (1 - d1 * d2) / (2 * T)
    ))
    return out if _m.isfinite(out) else 0.0


def ultima(S: float, K: float, T: float, r: float, sigma: float) -> float:  # noqa: N803
    """Ultima: dVomma/dSigma.

    Third-order sensitivity of vega to volatility.
    Used for advanced vega-hedging strategies.
    """
    if T <= 0 or sigma <= 0 or S <= 0:
        return 0.0
    vol_time = sigma * math.sqrt(T)
    if not math.isfinite(vol_time) or vol_time <= 0:
        return 0.0
    d1 = _bs_d1(S, K, T, r, sigma)
    d2 = d1 - vol_time
    vomma_val = vomma(S, K, T, r, sigma)
    value = vomma_val / sigma * (d1 * d2 / sigma**2 - 1 - 2 * d1 * d2 / sigma**2)
    return float(value) if math.isfinite(value) else 0.0


def compute_all_higher_order_greeks(
    S: float, K: float, T: float, r: float, sigma: float, option_type: str = "call"  # noqa: N803
) -> dict[str, float]:
    """Compute all higher-order Greeks for given parameters.

    Returns dict with speed, charm, vanna, vomma, color, ultima.
    """
    return {
        "speed": speed(S, K, T, r, sigma, option_type),
        "charm": charm(S, K, T, r, sigma, option_type),
        "vanna": vanna(S, K, T, r, sigma),
        "vomma": vomma(S, K, T, r, sigma),
        "color": color(S, K, T, r, sigma),
        "ultima": ultima(S, K, T, r, sigma),
    }
