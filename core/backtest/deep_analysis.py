"""Walk-forward calibration of the deep-analysis trend heuristic."""

from __future__ import annotations

from typing import Any, Dict, List

import numpy as np
import pandas as pd

from .metrics import wilson_interval


def run_deep_analysis(
    ticker: str, full_data: pd.DataFrame, chunk_months: int = 3
) -> Dict[str, Any]:
    """Run an expanding-window walk-forward calibration of a simple forecast.

    At each chunk boundary the model uses only prices strictly before the
    boundary to fit a linear trend direction and project average daily drift.
    It is then scored against the next chunk of out-of-sample prices. The
    reported metrics include a majority-direction baseline, forecast error
    (MAE/RMSE vs a naive zero-change forecast), and a Wilson 95% confidence
    interval for the direction hit rate.
    """
    if full_data is None or full_data.empty:
        return {"error": "No data provided for deep analysis"}
    if not isinstance(chunk_months, int) or chunk_months <= 0:
        return {"error": "chunk_months must be a positive integer"}

    data = full_data.sort_index().copy()
    if not isinstance(data.index, pd.DatetimeIndex):
        if "Date" in data.columns:
            data["Date"] = pd.to_datetime(data["Date"])
            data = data.set_index("Date")
        else:
            try:
                data.index = pd.to_datetime(data.index)
            except Exception:
                return {"error": "Data does not have a valid datetime index"}

    price_col = (
        "Adj Close"
        if "Adj Close" in data.columns
        else "Close"
        if "Close" in data.columns
        else data.columns[0]
    )
    prices = pd.to_numeric(data[price_col], errors="coerce").dropna()
    prices = prices.loc[~prices.index.duplicated(keep="last")].sort_index()
    if len(prices) < 2:
        return {"error": "Insufficient price history for deep analysis"}

    start_date = prices.index.min()
    end_date = prices.index.max()
    if pd.isna(start_date) or pd.isna(end_date):
        return {"error": "Invalid date range in data"}

    def add_months(dt: pd.Timestamp, months: int) -> pd.Timestamp:
        year = dt.year + (dt.month - 1 + months) // 12
        month = (dt.month - 1 + months) % 12 + 1
        day = min(
            dt.day,
            [
                31,
                29 if year % 4 == 0 and (year % 100 != 0 or year % 400 == 0) else 28,
                31,
                30,
                31,
                30,
                31,
                31,
                30,
                31,
                30,
                31,
            ][month - 1],
        )
        return pd.Timestamp(year=year, month=month, day=day)

    if add_months(start_date, chunk_months) >= end_date:
        return {"error": "Not enough data for deep analysis with given chunk size"}

    chunk_results: List[Dict[str, Any]] = []
    chunk_index = 1
    while True:
        chunk_end = add_months(start_date, chunk_months * chunk_index)
        chunk_index += 1
        if chunk_end >= end_date:
            break
        evaluation_end = add_months(chunk_end, chunk_months)
        history = prices.loc[prices.index < chunk_end]
        future_window = prices.loc[
            (prices.index >= chunk_end) & (prices.index < evaluation_end)
        ]
        if len(history) < 2:
            continue
        if future_window.empty:
            break

        closes = history
        x = np.arange(len(closes), dtype=float)
        try:
            slope = float(np.polyfit(x, closes.to_numpy(dtype=float), 1)[0])
        except Exception as exc:
            chunk_results.append(
                {
                    "chunk_start": start_date.isoformat(),
                    "chunk_end": chunk_end.isoformat(),
                    "error": f"Indicator calculation failed: {exc}",
                }
            )
            continue

        direction = "BULLISH" if slope > 0 else "BEARISH" if slope < 0 else "FLAT"
        recent_return = (
            float(closes.iloc[-1] / closes.iloc[0] - 1.0)
            if float(closes.iloc[0]) != 0
            else 0.0
        )
        avg_daily_ret = closes.pct_change().dropna().mean()
        if pd.isna(avg_daily_ret) or not np.isfinite(avg_daily_ret):
            avg_daily_ret = 0.0
        sessions = len(future_window)
        growth = 1.0 + float(avg_daily_ret)
        if growth <= 0:
            projected_change = -1.0
        else:
            projected_change = growth**sessions - 1.0

        reference_price = float(closes.iloc[-1])
        actual_future_price = float(future_window.iloc[-1])
        if reference_price <= 0 or not np.isfinite(actual_future_price):
            chunk_results.append(
                {
                    "chunk_start": start_date.isoformat(),
                    "chunk_end": chunk_end.isoformat(),
                    "evaluation_end": evaluation_end.isoformat(),
                    "error": "Invalid reference or future price",
                }
            )
            continue

        actual_change = actual_future_price / reference_price - 1.0
        actual_direction = (
            "BULLISH"
            if actual_change > 0
            else "BEARISH"
            if actual_change < 0
            else "FLAT"
        )
        abs_error = abs(projected_change - actual_change)
        legacy_price_accuracy = max(
            0.0,
            1.0 - abs_error / max(0.0001, abs(actual_change) + 0.02),
        )
        direction_accuracy = 1.0 if direction == actual_direction else 0.0
        chunk_results.append(
            {
                "chunk_start": start_date.isoformat(),
                "chunk_end": chunk_end.isoformat(),
                "evaluation_end": evaluation_end.isoformat(),
                "history_sessions": int(len(history)),
                "future_sessions": int(sessions),
                "predicted_direction": direction,
                "actual_direction": actual_direction,
                "direction_accuracy": direction_accuracy,
                "predicted_change_pct": projected_change * 100.0,
                "actual_change_pct": actual_change * 100.0,
                "abs_error_pct": abs_error * 100.0,
                "price_accuracy": legacy_price_accuracy,
                "slope": slope,
                "recent_return_pct": recent_return * 100.0,
            }
        )

    valid_chunks = [chunk for chunk in chunk_results if "error" not in chunk]
    if not valid_chunks:
        return {"error": "No chunk results produced"}

    df_chunks = pd.DataFrame(valid_chunks)
    chunks_evaluated = int(len(df_chunks))
    hits = int(round(float(df_chunks["direction_accuracy"].sum())))
    direction_hit_rate = float(df_chunks["direction_accuracy"].mean())
    ci_low, ci_high = wilson_interval(hits, chunks_evaluated)
    actual_changes = df_chunks["actual_change_pct"].astype(float)
    bullish_base_rate = float((actual_changes > 0).mean())
    bearish_base_rate = float((actual_changes < 0).mean())
    flat_base_rate = max(0.0, 1.0 - bullish_base_rate - bearish_base_rate)
    best_constant_baseline = max(bullish_base_rate, bearish_base_rate, flat_base_rate)
    errors = df_chunks["abs_error_pct"].astype(float)
    mae_pct = float(errors.mean())
    rmse_pct = float(np.sqrt((errors**2).mean()))
    naive_mae_pct = float(actual_changes.abs().mean())
    forecast_skill_pct = (
        float((1.0 - mae_pct / naive_mae_pct) * 100.0) if naive_mae_pct > 0 else None
    )
    summary: Dict[str, Any] = {
        "chunks_evaluated": chunks_evaluated,
        "direction_hit_rate": direction_hit_rate,
        "direction_accuracy_ci_low": ci_low,
        "direction_accuracy_ci_high": ci_high,
        "baseline_bullish_accuracy": bullish_base_rate,
        "baseline_best_constant_accuracy": best_constant_baseline,
        "edge_over_baseline": direction_hit_rate - best_constant_baseline,
        "avg_direction_accuracy": direction_hit_rate,
        "avg_price_accuracy": float(df_chunks["price_accuracy"].mean()),
        "mae_pct": mae_pct,
        "rmse_pct": rmse_pct,
        "naive_mae_pct": naive_mae_pct,
        "forecast_skill_pct": forecast_skill_pct,
        "coefficient_of_precision": direction_hit_rate,
        "coefficient_of_precision_method": "direction_hit_rate",
        "period_start": start_date.isoformat(),
        "period_end": end_date.isoformat(),
        "chunk_months": chunk_months,
        "evaluation_methodology": "expanding_window_linear_trend_drift_continuation",
        "strategy_replayed": False,
        "decision_support_only": True,
    }
    if chunks_evaluated < 20:
        summary["sample_warning"] = (
            f"Only {chunks_evaluated} walk-forward chunks; treat hit-rate "
            "confidence intervals as wide."
        )

    return {"ticker": ticker, "summary": summary, "chunks": chunk_results}
