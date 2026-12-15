"""Canonical performance, risk, and statistical helpers for backtests."""

from __future__ import annotations

import math
from typing import Any, Dict, Mapping, Optional, Sequence

import numpy as np
import pandas as pd

METRIC_KEYS = (
    "total_return_pct",
    "cagr_pct",
    "volatility_pct",
    "sharpe",
    "sortino",
    "max_drawdown_pct",
    "alpha_pct",
    "beta",
    "tracking_error_pct",
    "information_ratio",
    "hit_rate_pct",
)


def _empty_metrics() -> Dict[str, Optional[float]]:
    return {key: None for key in METRIC_KEYS}


def drawdown_series(returns: pd.Series) -> pd.Series:
    """Return the drawdown path (fractional, <= 0) from periodic returns."""
    series = pd.to_numeric(returns, errors="coerce").dropna()
    if series.empty:
        return pd.Series(dtype=float)
    curve = (1.0 + series).cumprod()
    return curve / curve.cummax() - 1.0


def max_drawdown_pct(returns: pd.Series) -> float:
    drawdown = drawdown_series(returns)
    if drawdown.empty:
        return 0.0
    return float(drawdown.min() * 100.0)


def downside_deviation(returns: pd.Series, target: float = 0.0) -> float:
    """Downside deviation relative to a per-period minimum acceptable return.

    This averages squared shortfalls over *all* observations (not only the
    losing subset), matching the standard Sortino denominator.
    """
    series = pd.to_numeric(returns, errors="coerce").dropna()
    if series.empty:
        return 0.0
    shortfall = np.minimum(series.to_numpy(dtype=float) - target, 0.0)
    return float(np.sqrt(np.mean(shortfall**2)))


def _period_years(
    returns: pd.Series,
    periods_per_year: float,
    period_years: Optional[float] = None,
) -> float:
    if period_years is not None and np.isfinite(period_years) and period_years > 0:
        return float(period_years)
    if len(returns) < 2:
        return 1.0 / periods_per_year
    return max(len(returns) / periods_per_year, 1.0 / periods_per_year)


def performance_metrics(
    returns: pd.Series,
    benchmark_returns: Optional[pd.Series] = None,
    *,
    periods_per_year: float = 12,
    risk_free_rate: float = 0.0,
    period_years: Optional[float] = None,
    hit_rate_key: str = "hit_rate_pct",
) -> Dict[str, Optional[float]]:
    """Compute performance metrics from periodic returns.

    Key contract:
    - ``cagr_pct`` uses actual elapsed period time when supplied, otherwise
      ``len(returns) / periods_per_year``.
    - Sharpe uses excess returns over the risk-free rate.
    - Sortino divides excess mean return by the full-sample downside deviation.
    - Max drawdown is measured on the periodic return curve supplied by caller.
    """
    strategy = pd.to_numeric(returns, errors="coerce").dropna().astype(float)
    if strategy.empty:
        metrics = _empty_metrics()
        metrics["max_drawdown_pct"] = 0.0
        return metrics

    if not np.isfinite(periods_per_year) or periods_per_year <= 0:
        raise ValueError("periods_per_year must be positive")
    if not np.isfinite(risk_free_rate) or risk_free_rate <= -1:
        raise ValueError("risk_free_rate must be finite and greater than -1")

    rf_period = (1.0 + risk_free_rate) ** (1.0 / periods_per_year) - 1.0
    years = _period_years(strategy, periods_per_year, period_years)
    cumulative = float((1.0 + strategy).prod())
    total_return_pct = (cumulative - 1.0) * 100.0
    cagr_pct = (cumulative ** (1.0 / years) - 1.0) * 100.0

    if len(strategy) > 1:
        std = float(strategy.std(ddof=1))
        volatility_pct = std * math.sqrt(periods_per_year) * 100.0
        sharpe = (
            float((strategy.mean() - rf_period) / std * math.sqrt(periods_per_year))
            if std > 0
            else None
        )
    else:
        volatility_pct = 0.0
        sharpe = None

    downside = downside_deviation(strategy, target=rf_period)
    sortino = (
        float((strategy.mean() - rf_period) / downside * math.sqrt(periods_per_year))
        if downside > 0
        else None
    )

    metrics: Dict[str, Optional[float]] = {
        "total_return_pct": float(total_return_pct),
        "cagr_pct": float(cagr_pct),
        "volatility_pct": float(volatility_pct),
        "sharpe": sharpe,
        "sortino": sortino,
        "max_drawdown_pct": max_drawdown_pct(strategy),
        "alpha_pct": None,
        "beta": None,
        "tracking_error_pct": None,
        "information_ratio": None,
        hit_rate_key: float((strategy > 0).mean() * 100.0),
    }

    if benchmark_returns is not None:
        benchmark = pd.to_numeric(benchmark_returns, errors="coerce").reindex(
            strategy.index
        )
        benchmark = benchmark.fillna(0.0).astype(float)
        excess = strategy - benchmark
        variance = float(benchmark.var(ddof=1)) if len(benchmark) > 1 else 0.0
        beta = float(strategy.cov(benchmark) / variance) if variance > 0 else None
        beta_for_alpha = beta or 0.0
        alpha = float(
            (
                (strategy.mean() - rf_period)
                - beta_for_alpha * (benchmark.mean() - rf_period)
            )
            * periods_per_year
            * 100.0
        )
        tracking = (
            float(excess.std(ddof=1) * math.sqrt(periods_per_year))
            if len(excess) > 1
            else 0.0
        )
        information_ratio = (
            float(excess.mean() / excess.std(ddof=1) * math.sqrt(periods_per_year))
            if len(excess) > 1 and excess.std(ddof=1) > 0
            else None
        )
        metrics.update(
            {
                "alpha_pct": alpha,
                "beta": beta,
                "tracking_error_pct": tracking * 100.0,
                "information_ratio": information_ratio,
            }
        )
    return metrics


def wilson_interval(
    successes: int, total: int, z: float = 1.959963984540054
) -> tuple[float, float]:
    """Wilson score confidence interval for a binomial proportion."""
    if total <= 0:
        return (0.0, 1.0)
    if successes < 0 or successes > total:
        raise ValueError("successes must be between 0 and total")
    phat = successes / total
    denominator = 1.0 + z**2 / total
    center = (phat + z**2 / (2.0 * total)) / denominator
    margin = (
        z
        * math.sqrt((phat * (1.0 - phat) + z**2 / (4.0 * total)) / total)
        / denominator
    )
    return (max(0.0, center - margin), min(1.0, center + margin))


def bootstrap_mean_ci(
    values: Sequence[float],
    *,
    confidence: float = 0.95,
    samples: int = 1000,
    seed: int = 0,
) -> tuple[Optional[float], Optional[float]]:
    """Deterministic percentile bootstrap confidence interval for the mean."""
    data = np.asarray(
        [value for value in values if value is not None and np.isfinite(value)],
        dtype=float,
    )
    if data.size == 0:
        return (None, None)
    if not 0.0 < confidence < 1.0:
        raise ValueError("confidence must be between 0 and 1")
    if samples < 1:
        raise ValueError("samples must be positive")
    rng = np.random.default_rng(seed)
    indices = rng.integers(0, data.size, size=(samples, data.size))
    means = data[indices].mean(axis=1)
    alpha = (1.0 - confidence) / 2.0
    low, high = np.quantile(means, [alpha, 1.0 - alpha])
    return (float(low), float(high))
