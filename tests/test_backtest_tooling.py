import math

import numpy as np
import pandas as pd
import pytest

from core.backtest import (
    ExecutionConfig,
    bootstrap_mean_ci,
    downside_deviation,
    max_drawdown_pct,
    performance_metrics,
    run_deep_analysis,
    run_signal_backtest,
    walk_forward_splits,
    wilson_interval,
)
from core.ai_analyzer import AIAnalyzer
from core.momentum_strategy import MomentumConfig, backtest
from core.momentum_strategy import _execution_series


def make_frame(growth, days=420, volume=2_000_000, include_open=True):
    index = pd.bdate_range("2023-01-02", periods=days)
    close = 100 * (1 + growth) ** np.arange(days)
    data = {
        "High": close * 1.01,
        "Low": close * 0.99,
        "Close": close,
        "Adj Close": close,
        "Volume": volume,
    }
    if include_open:
        data["Open"] = close * 0.999
    return pd.DataFrame(data, index=index)


def test_metrics_use_actual_years_rf_and_full_downside_deviation():
    index = pd.date_range("2024-01-31", periods=12, freq="ME")
    returns = pd.Series([0.01] * 12, index=index)
    one_year = performance_metrics(returns, periods_per_year=12)
    assert one_year["cagr_pct"] == pytest.approx((1.01**12 - 1) * 100)

    two_years = performance_metrics(returns, periods_per_year=12, period_years=2.0)
    assert two_years["cagr_pct"] == pytest.approx(((1.01**12) ** 0.5 - 1) * 100)

    risky = pd.Series([0.1, -0.02, 0.05, -0.01])
    assert downside_deviation(risky) == pytest.approx(
        math.sqrt((0.02**2 + 0.01**2) / 4)
    )
    zero_rf = performance_metrics(risky, periods_per_year=12, risk_free_rate=0.0)
    high_rf = performance_metrics(risky, periods_per_year=12, risk_free_rate=0.2)
    assert high_rf["sharpe"] < zero_rf["sharpe"]
    sortino_expected = risky.mean() / downside_deviation(risky) * math.sqrt(12)
    assert zero_rf["sortino"] == pytest.approx(sortino_expected)

    drawdown_returns = pd.Series([0.1, -0.2, 0.05])
    assert max_drawdown_pct(drawdown_returns) == pytest.approx(-20.0)


def test_statistical_helpers():
    low, high = wilson_interval(60, 100)
    assert 0.0 <= low < 0.6 < high <= 1.0
    assert wilson_interval(0, 0) == (0.0, 1.0)
    a = bootstrap_mean_ci([0.01, 0.02, 0.03, 0.04], seed=7)
    b = bootstrap_mean_ci([0.01, 0.02, 0.03, 0.04], seed=7)
    assert a == b
    assert a[0] <= 0.025 <= a[1]


def test_walk_forward_splits_are_chronological_and_purged():
    splits = walk_forward_splits(
        range(20), train_periods=5, test_periods=3, purge_periods=2
    )
    assert splits
    for split in splits:
        assert split.train_positions.start == 0
        assert split.train_positions.stop + 2 == split.test_positions.start
        assert len(split.test_positions) == 3
    rolling = walk_forward_splits(
        range(20),
        train_periods=5,
        test_periods=3,
        purge_periods=1,
        expanding=False,
    )
    assert all(len(split.train_positions) == 5 for split in rolling)


def test_signal_backtest_executes_next_open_and_charges_costs():
    index = pd.bdate_range("2024-01-02", periods=5)
    prices = pd.DataFrame(
        {
            "Open": [100, 100, 110, 120, 130],
            "Close": [100, 101, 111, 121, 131],
        },
        index=index,
    )
    signal = pd.Series([1, 1, 1, 1, 1], index=index)
    free = run_signal_backtest(
        prices,
        signal,
        ExecutionConfig(commission_bps=0, slippage_bps=0),
    )
    assert free.trades == 1
    assert free.trade_log[0].entry_date == str(index[1].date())
    assert free.trade_log[0].entry_price == pytest.approx(100.0)
    assert free.strategy_return_pct == pytest.approx(31.0)
    assert free.win_rate_pct == 100.0
    assert free.trade_log[0].exit_reason == "end_of_data"

    costly = run_signal_backtest(
        prices,
        signal,
        ExecutionConfig(commission_bps=50, slippage_bps=25),
    )
    assert costly.strategy_return_pct < free.strategy_return_pct

    # A signal emitted only at the final close must not create a round trip.
    late = pd.Series([0, 0, 0, 0, 1], index=index)
    no_trade = run_signal_backtest(
        prices, late, ExecutionConfig(commission_bps=0, slippage_bps=0)
    )
    assert no_trade.trades == 0
    assert no_trade.strategy_return_pct == 0.0


def test_signal_backtest_trade_win_rate_is_per_completed_trade():
    index = pd.bdate_range("2024-01-02", periods=8)
    prices = pd.DataFrame(
        {"Close": [100, 100, 110, 110, 100, 100, 105, 105]}, index=index
    )
    prices["Open"] = prices["Close"]
    signal = pd.Series([1, 0, 1, 0, 1, 0, 0, 0], index=index)
    report = run_signal_backtest(
        prices,
        signal,
        ExecutionConfig(commission_bps=0, slippage_bps=0),
    )
    assert report.trades == 3
    assert report.trade_log[0].return_pct > 0
    assert report.trade_log[1].return_pct < 0
    assert report.trade_log[2].return_pct > 0
    assert report.win_rate_pct == pytest.approx(200.0 / 3.0)
    assert report.daily_hit_rate_pct != report.win_rate_pct


def test_signal_backtest_future_prices_do_not_change_past_equity():
    index = pd.bdate_range("2024-01-02", periods=6)
    prices = pd.DataFrame({"Close": [100, 102, 101, 105, 104, 106]}, index=index)
    prices["Open"] = prices["Close"]
    signal = pd.Series([1, 1, 0, 0, 0, 0], index=index)
    base = run_signal_backtest(
        prices, signal, ExecutionConfig(commission_bps=0, slippage_bps=0)
    )
    changed = prices.copy()
    changed.iloc[-2:, changed.columns.get_loc("Close")] *= 10
    changed.iloc[-2:, changed.columns.get_loc("Open")] *= 10
    future = run_signal_backtest(
        changed, signal, ExecutionConfig(commission_bps=0, slippage_bps=0)
    )
    # The exit happens at bar 3, before the altered bars 4-5.
    assert future.trade_log[0].exit_price == pytest.approx(base.trade_log[0].exit_price)
    assert future.trade_log[0].pnl == pytest.approx(base.trade_log[0].pnl)


def test_sma_backtest_reports_trade_stats_and_costs():
    index = pd.bdate_range("2024-01-02", periods=160)
    dates = np.arange(len(index))
    closes = 100 + 10 * np.sin(dates / 8.0) + dates * 0.05
    data = pd.DataFrame({"Close": closes, "Open": closes * 0.999}, index=index)
    analyzer = AIAnalyzer()
    free = analyzer._sma_crossover_backtest(
        data["Close"], data=data, commission_bps=0, slippage_bps=0
    )
    costly = analyzer._sma_crossover_backtest(
        data["Close"], data=data, commission_bps=20, slippage_bps=10
    )
    assert free.trades > 0
    assert len(free.trade_log) == free.trades
    expected_win_rate = (
        sum(1 for trade in free.trade_log if trade["pnl"] > 0)
        / len(free.trade_log)
        * 100
    )
    assert free.win_rate_pct == pytest.approx(expected_win_rate)
    assert costly.strategy_return_pct < free.strategy_return_pct
    assert free.max_drawdown_pct <= 0
    assert free.execution_price == "next_open"


def test_momentum_backtest_warns_on_missing_open_and_reports_warnings():
    frames = {
        "FAST": make_frame(0.003, include_open=False),
        "SLOW": make_frame(0.001, include_open=False),
        "SPY": make_frame(0.0015),
    }
    config = MomentumConfig(minimum_dollar_volume=1_000_000, maximum_positions=1)
    result = backtest(frames, frames["SPY"], config=config)
    assert result.rebalances > 0
    assert any("missing Open" in warning for warning in result.warnings)
    assert result.net_return_pct <= result.gross_return_pct
    assert len(result.period_log) == result.rebalances
    assert all("net_return_pct" in entry for entry in result.period_log)


def test_momentum_backtest_executes_at_open_when_configured():
    from core.momentum_strategy import compute_signals

    base = {
        "FAST": make_frame(0.003),
        "SLOW": make_frame(0.001),
        "SPY": make_frame(0.0015),
    }
    config_base = MomentumConfig(minimum_dollar_volume=1_000_000, maximum_positions=1)
    month_ends = base["SPY"].groupby(base["SPY"].index.to_period("M")).tail(1).index
    first_signal = next(
        signal_date
        for signal_date in month_ends
        if any(
            signal.eligible
            for signal in compute_signals(base, as_of=signal_date, config=config_base)
        )
    )
    first_exec = base["SPY"].index[base["SPY"].index > first_signal][0]
    perturbed = {ticker: frame.copy() for ticker, frame in base.items()}
    # Increase the open on the first execution session with an eligible signal.
    perturbed["FAST"].loc[first_exec, "Open"] *= 1.5
    config = MomentumConfig(
        minimum_dollar_volume=1_000_000,
        maximum_positions=1,
        execution_price="open",
    )
    open_result = backtest(perturbed, perturbed["SPY"], config=config)
    close_result = backtest(
        perturbed,
        perturbed["SPY"],
        config=MomentumConfig(
            minimum_dollar_volume=1_000_000,
            maximum_positions=1,
            execution_price="close",
        ),
    )
    # Buying at a higher open must hurt the open-execution variant but not the
    # close-execution variant.
    assert open_result.net_return_pct < close_result.net_return_pct


def test_execution_series_adjusts_open_for_corporate_actions():
    frame = pd.DataFrame(
        {
            "Open": [100.0, 50.0],
            "Close": [100.0, 50.0],
            "Adj Close": [50.0, 25.0],
        },
        index=pd.bdate_range("2024-01-02", periods=2),
    )
    adjusted, used_open = _execution_series(frame, "open")
    assert used_open
    assert adjusted.tolist() == pytest.approx([50.0, 25.0])


def test_deep_analysis_uses_trading_sessions_and_calibrated_metrics():
    index = pd.bdate_range("2022-01-03", periods=500)
    close = 100 * (1.0008) ** np.arange(len(index))
    data = pd.DataFrame({"Close": close, "Adj Close": close}, index=index)
    result = run_deep_analysis("TEST", data, chunk_months=3)
    summary = result["summary"]
    assert summary["chunks_evaluated"] >= 4
    assert summary["coefficient_of_precision"] == pytest.approx(
        summary["direction_hit_rate"]
    )
    assert 0 <= summary["direction_accuracy_ci_low"] <= summary["direction_hit_rate"]
    assert summary["direction_hit_rate"] <= summary["direction_accuracy_ci_high"] <= 1
    assert summary["baseline_bullish_accuracy"] == pytest.approx(1.0)
    assert "mae_pct" in summary and "rmse_pct" in summary
    assert summary["naive_mae_pct"] >= 0
    assert summary["evaluation_methodology"].startswith("expanding_window")

    chunks = [chunk for chunk in result["chunks"] if "error" not in chunk]
    # With exact constant daily growth, compounding over the future trading
    # sessions should reproduce the realized change (calendar-day compounding
    # would overshoot by roughly 7/5).
    for chunk in chunks:
        assert chunk["predicted_change_pct"] == pytest.approx(
            chunk["actual_change_pct"], rel=1e-6, abs=1e-6
        )
        assert chunk["future_sessions"] > 0
    # Expanding walk-forward history grows over time.
    assert chunks[-1]["history_sessions"] > chunks[0]["history_sessions"]


def test_deep_analysis_does_not_leak_future_data_into_earlier_chunks():
    index = pd.bdate_range("2022-01-03", periods=400)
    close = 100 + 0.05 * np.arange(len(index)) + 5 * np.sin(np.arange(len(index)) / 15)
    data = pd.DataFrame({"Close": close}, index=index)
    full = run_deep_analysis("TEST", data, chunk_months=3)
    first = full["chunks"][0]
    cutoff = pd.Timestamp(first["evaluation_end"])
    truncated = data.loc[data.index < cutoff]
    partial = run_deep_analysis("TEST", truncated, chunk_months=3)
    assert partial["chunks"][0]["predicted_change_pct"] == pytest.approx(
        first["predicted_change_pct"]
    )
    assert partial["chunks"][0]["actual_change_pct"] == pytest.approx(
        first["actual_change_pct"]
    )
