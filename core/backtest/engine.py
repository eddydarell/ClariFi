"""Single-asset signal backtest engine with explicit execution costs."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from .metrics import performance_metrics


@dataclass(frozen=True)
class ExecutionConfig:
    commission_bps: float = 10.0
    slippage_bps: float = 5.0
    minimum_commission: float = 0.0
    initial_capital: float = 10_000.0
    execution_price: str = "next_open"  # "next_open" or "next_close"
    risk_free_rate: float = 0.0

    def __post_init__(self) -> None:
        if self.commission_bps < 0 or self.slippage_bps < 0:
            raise ValueError("commission_bps and slippage_bps must be non-negative")
        if self.minimum_commission < 0:
            raise ValueError("minimum_commission must be non-negative")
        if not np.isfinite(self.initial_capital) or self.initial_capital <= 0:
            raise ValueError("initial_capital must be positive")
        if self.execution_price not in {"next_open", "next_close"}:
            raise ValueError("execution_price must be 'next_open' or 'next_close'")
        if not np.isfinite(self.risk_free_rate) or self.risk_free_rate <= -1:
            raise ValueError("risk_free_rate must be finite and greater than -1")


@dataclass
class Trade:
    entry_date: str
    exit_date: str
    entry_price: float
    exit_price: float
    shares: float
    pnl: float
    return_pct: float
    bars_held: int
    commissions: float
    exit_reason: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class BacktestReport:
    strategy_return_pct: float
    buy_hold_return_pct: float
    excess_return_pct: float
    trades: int
    win_rate_pct: float
    daily_hit_rate_pct: float
    max_drawdown_pct: float
    cagr_pct: float
    volatility_pct: float
    sharpe: Optional[float]
    sortino: Optional[float]
    commission_bps: float
    slippage_bps: float
    execution_price: str
    warnings: List[str] = field(default_factory=list)
    trade_log: List[Trade] = field(default_factory=list)
    equity_curve: pd.Series = field(default_factory=pd.Series, repr=False)

    def to_dict(self, include_curve: bool = False) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "strategy_return_pct": self.strategy_return_pct,
            "buy_hold_return_pct": self.buy_hold_return_pct,
            "excess_return_pct": self.excess_return_pct,
            "trades": self.trades,
            "win_rate_pct": self.win_rate_pct,
            "daily_hit_rate_pct": self.daily_hit_rate_pct,
            "max_drawdown_pct": self.max_drawdown_pct,
            "cagr_pct": self.cagr_pct,
            "volatility_pct": self.volatility_pct,
            "sharpe": self.sharpe,
            "sortino": self.sortino,
            "commission_bps": self.commission_bps,
            "slippage_bps": self.slippage_bps,
            "execution_price": self.execution_price,
            "warnings": list(self.warnings),
            "trade_log": [trade.to_dict() for trade in self.trade_log],
        }
        if include_curve:
            payload["equity_curve"] = [
                {"date": str(date.date()), "equity": float(value)}
                for date, value in self.equity_curve.items()
            ]
        return payload


def _normalise_prices(prices: pd.DataFrame) -> tuple[pd.DataFrame, List[str]]:
    if prices is None or not isinstance(prices, pd.DataFrame) or prices.empty:
        raise ValueError("prices must be a non-empty DataFrame")
    frame = prices.copy()
    frame.index = pd.to_datetime(frame.index)
    frame = frame.sort_index().loc[~frame.index.duplicated(keep="last")]

    warnings: List[str] = []
    if "Adj Close" in frame.columns and "Close" in frame.columns:
        close = pd.to_numeric(frame["Adj Close"], errors="coerce")
        raw_close = pd.to_numeric(frame["Close"], errors="coerce")
    else:
        close_col = "Adj Close" if "Adj Close" in frame.columns else "Close"
        if close_col not in frame.columns:
            raise ValueError("price frame requires Close or Adj Close")
        close = pd.to_numeric(frame[close_col], errors="coerce")
        raw_close = close

    open_series: Optional[pd.Series] = None
    if "Open" in frame.columns:
        raw_open = pd.to_numeric(frame["Open"], errors="coerce")
        if "Adj Close" in frame.columns and "Close" in frame.columns:
            factor = (close / raw_close).replace([np.inf, -np.inf], np.nan)
            open_series = raw_open * factor
        else:
            open_series = raw_open
    else:
        warnings.append("Open column missing; falling back to Close for execution")

    normalized = pd.DataFrame({"close": close})
    if open_series is not None:
        normalized["open"] = open_series
    else:
        normalized["open"] = close
    normalized = normalized.loc[normalized["close"].notna()]
    if normalized.empty:
        raise ValueError("price frame has no valid close prices")
    normalized["open"] = normalized["open"].fillna(normalized["close"])
    return normalized, warnings


def _buy_order(
    cash: float, raw_price: float, config: ExecutionConfig
) -> Optional[tuple[float, float, float]]:
    """Return (shares, fill_price, commission) or None if unaffordable."""
    if cash <= 0 or not np.isfinite(raw_price) or raw_price <= 0:
        return None
    fill_price = raw_price * (1.0 + config.slippage_bps / 10_000.0)
    rate = config.commission_bps / 10_000.0
    if config.minimum_commission >= cash:
        return None

    shares = cash / (fill_price * (1.0 + rate))
    commission = shares * fill_price * rate
    if commission < config.minimum_commission:
        commission = config.minimum_commission
        shares = max(0.0, (cash - commission) / fill_price)
        commission = max(config.minimum_commission, shares * fill_price * rate)

    # Guard against floating point overspend or minimum commission binding after
    # the affordability calculation.
    while shares > 0 and shares * fill_price + commission > cash + 1e-9:
        if commission <= config.minimum_commission:
            shares = max(0.0, (cash - config.minimum_commission) / fill_price)
            if shares <= 0:
                return None
            commission = max(config.minimum_commission, shares * fill_price * rate)
        else:
            shares = max(
                0.0, (cash - config.minimum_commission) / (fill_price * (1.0 + rate))
            )
            new_commission = max(config.minimum_commission, shares * fill_price * rate)
            if new_commission >= commission:
                return None
            commission = new_commission
    if shares <= 0:
        return None
    return shares, fill_price, commission


def _sell_order(
    shares: float, raw_price: float, config: ExecutionConfig
) -> tuple[float, float]:
    """Return (fill_price, commission) for a full exit."""
    fill_price = raw_price * (1.0 - config.slippage_bps / 10_000.0)
    gross = shares * fill_price
    commission = max(
        config.minimum_commission, gross * config.commission_bps / 10_000.0
    )
    return fill_price, commission


def run_signal_backtest(
    prices: pd.DataFrame,
    signal: pd.Series,
    config: ExecutionConfig = ExecutionConfig(),
) -> BacktestReport:
    """Backtest a long/flat signal.

    ``signal`` is evaluated at each close and orders are executed on the next
    configured price (next open by default). Costs are charged on every entry
    and exit. The returned trade statistics are based on completed round trips.
    """
    normalized, warnings = _normalise_prices(prices)
    index = normalized.index
    close = normalized["close"].astype(float)
    open_price = normalized["open"].astype(float)

    aligned_signal = (
        pd.to_numeric(signal, errors="coerce").reindex(index).ffill().fillna(0.0)
    )
    target = aligned_signal > 0

    cash = float(config.initial_capital)
    shares = 0.0
    entry_cost = 0.0
    entry_fill = 0.0
    entry_date: Optional[pd.Timestamp] = None
    entry_index = -1
    entry_commission = 0.0
    trades: List[Trade] = []
    equity_values: List[float] = []
    pending_target: Optional[bool] = None

    def execute_sell(i: int, raw_price: float, reason: str) -> None:
        nonlocal cash, shares, entry_cost, entry_fill, entry_date, entry_index
        nonlocal entry_commission
        if shares <= 0:
            return
        fill_price, commission = _sell_order(shares, raw_price, config)
        gross = shares * fill_price
        proceeds = gross - commission
        cash += proceeds
        pnl = proceeds - entry_cost
        return_pct = (pnl / entry_cost * 100.0) if entry_cost > 0 else 0.0
        trades.append(
            Trade(
                entry_date=str(entry_date.date()) if entry_date is not None else "",
                exit_date=str(index[i].date()),
                entry_price=float(entry_fill),
                exit_price=float(fill_price),
                shares=float(shares),
                pnl=float(pnl),
                return_pct=float(return_pct),
                bars_held=int(i - entry_index),
                commissions=float(entry_commission + commission),
                exit_reason=reason,
            )
        )
        shares = 0.0
        entry_cost = 0.0
        entry_fill = 0.0
        entry_date = None
        entry_index = -1
        entry_commission = 0.0

    def execute_buy(i: int, raw_price: float) -> None:
        nonlocal cash, shares, entry_cost, entry_fill, entry_date, entry_index
        nonlocal entry_commission
        if shares > 0:
            return
        order = _buy_order(cash, raw_price, config)
        if order is None:
            warnings.append(f"Insufficient cash to fill buy on {index[i].date()}")
            return
        bought, fill_price, commission = order
        cost = bought * fill_price + commission
        cash -= cost
        shares = bought
        entry_cost = cost
        entry_fill = fill_price
        entry_date = index[i]
        entry_index = i
        entry_commission = commission

    for i, date in enumerate(index):
        raw_exec_price: Optional[float] = None
        if pending_target is not None:
            if config.execution_price == "next_open":
                raw_exec_price = float(open_price.iloc[i])
            else:
                raw_exec_price = float(close.iloc[i])
            if pending_target and shares <= 0 and raw_exec_price > 0:
                # Do not open a brand-new position on the final bar; it would
                # be marked and immediately liquidated at the same timestamp.
                if i < len(index) - 1:
                    execute_buy(i, raw_exec_price)
            elif not pending_target and shares > 0:
                execute_sell(i, raw_exec_price, "signal")
            pending_target = None

        # Signals at today's close take effect on the next bar.
        desired = bool(target.iloc[i])
        if i < len(index) - 1:
            pending_target = desired

        equity_values.append(cash + shares * float(close.iloc[i]))

    # Close any position still held at the end of the sample.
    if shares > 0:
        execute_sell(len(index) - 1, float(close.iloc[-1]), "end_of_data")
        equity_values[-1] = cash

    equity = pd.Series(equity_values, index=index, dtype=float, name="equity")
    returns = equity.pct_change().dropna()
    metrics = performance_metrics(
        returns,
        close.pct_change().reindex(returns.index),
        periods_per_year=252,
        risk_free_rate=config.risk_free_rate,
        period_years=(
            max((index[-1] - index[0]).days / 365.25, 1.0 / 252.0)
            if len(index) > 1
            else None
        ),
        hit_rate_key="daily_hit_rate_pct",
    )
    strategy_return_pct = float(
        (equity.iloc[-1] / config.initial_capital - 1.0) * 100.0
    )
    buy_hold_return_pct = float((close.iloc[-1] / close.iloc[0] - 1.0) * 100.0)
    winning = sum(1 for trade in trades if trade.pnl > 0)
    trade_win_rate = (winning / len(trades) * 100.0) if trades else 0.0

    return BacktestReport(
        strategy_return_pct=strategy_return_pct,
        buy_hold_return_pct=buy_hold_return_pct,
        excess_return_pct=strategy_return_pct - buy_hold_return_pct,
        trades=len(trades),
        win_rate_pct=float(trade_win_rate),
        daily_hit_rate_pct=float(metrics.get("daily_hit_rate_pct") or 0.0),
        max_drawdown_pct=float(metrics.get("max_drawdown_pct") or 0.0),
        cagr_pct=float(metrics.get("cagr_pct") or 0.0),
        volatility_pct=float(metrics.get("volatility_pct") or 0.0),
        sharpe=metrics.get("sharpe"),
        sortino=metrics.get("sortino"),
        commission_bps=config.commission_bps,
        slippage_bps=config.slippage_bps,
        execution_price=config.execution_price,
        warnings=warnings,
        trade_log=trades,
        equity_curve=equity,
    )
