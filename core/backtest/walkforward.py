"""Walk-forward split utilities with optional purge gaps."""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Sequence

import pandas as pd


@dataclass(frozen=True)
class WalkForwardSplit:
    train_positions: range
    test_positions: range


def walk_forward_splits(
    index: Sequence,
    train_periods: int,
    test_periods: int,
    *,
    step_periods: int | None = None,
    purge_periods: int = 0,
    expanding: bool = True,
) -> List[WalkForwardSplit]:
    """Generate chronological in-sample/out-of-sample splits.

    ``purge_periods`` observations are dropped between the end of the training
    window and the start of the test window to reduce leakage for overlapping
    prediction horizons.
    """
    if train_periods < 1 or test_periods < 1:
        raise ValueError("train_periods and test_periods must be positive")
    if purge_periods < 0:
        raise ValueError("purge_periods must be non-negative")
    step = step_periods if step_periods is not None else test_periods
    if step < 1:
        raise ValueError("step_periods must be positive")

    total = len(index)
    splits: List[WalkForwardSplit] = []
    test_start = train_periods + purge_periods
    while test_start + test_periods <= total:
        if expanding:
            train_start = 0
        else:
            train_start = max(0, test_start - purge_periods - train_periods)
        train_end = test_start - purge_periods
        if train_end - train_start < 1:
            break
        splits.append(
            WalkForwardSplit(
                train_positions=range(train_start, train_end),
                test_positions=range(test_start, test_start + test_periods),
            )
        )
        test_start += step
    return splits
