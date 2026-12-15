"""Shared backtesting primitives for ClariFi.

The package intentionally keeps data acquisition out of the backtest layer so
simulations are deterministic and provider provenance stays with callers.
"""

from .deep_analysis import run_deep_analysis
from .engine import (
    BacktestReport,
    ExecutionConfig,
    Trade,
    run_signal_backtest,
)
from .metrics import (
    bootstrap_mean_ci,
    downside_deviation,
    drawdown_series,
    max_drawdown_pct,
    performance_metrics,
    wilson_interval,
)
from .walkforward import walk_forward_splits

__all__ = [
    "BacktestReport",
    "ExecutionConfig",
    "Trade",
    "bootstrap_mean_ci",
    "downside_deviation",
    "drawdown_series",
    "max_drawdown_pct",
    "performance_metrics",
    "run_deep_analysis",
    "run_signal_backtest",
    "walk_forward_splits",
    "wilson_interval",
]
