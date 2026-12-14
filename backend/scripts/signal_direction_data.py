"""Reconstruct the chart's BUY/SELL episodes from one feed's M1 archive.

Features are measured at the decision close. Labels use the close at the
selected chart's forecast horizon and require every intervening minute.
Historical news and live connection health are not reconstructed from OHLC.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable

import numpy as np
import pandas as pd

from backend.app.core import candles, multiframe, rangecone, signal
from backend.app.core.signal_direction_features import FEATURE_COLUMNS, measure_features


COLUMNS = ("timeframe", "signal_time", "target_time", "side", "anchor", *FEATURE_COLUMNS,
           "signed_return", "outcome")


def read_minutes(paths: Iterable[str | Path]) -> pd.DataFrame:
    """Concatenate the supplied files in archive order; the caller validates the whole series."""
    return pd.concat([pd.read_csv(path) for path in paths], ignore_index=True)


def _measure(events: list[dict], frames: dict[str, multiframe.ScoredFrame]) -> pd.DataFrame:
    if not events:
        return pd.DataFrame(columns=COLUMNS)
    minute = frames["M1"].table["close"]
    minute_times = minute.index.to_series()
    measured = []
    for tf, part in pd.DataFrame(events).groupby("timeframe", sort=False):
        frame = frames[tf]
        rows = measure_features(tf, part, frames)
        at = rows.index
        anchor = rows["anchor"]
        sign = rows["side"].map({signal.BUY: 1, signal.SELL: -1})
        span = frame.step * rangecone.HORIZON_STEPS[tf]
        rows["target_time"] = at + span
        ahead = span // 60
        # Validated M1 timestamps are aligned and strictly increasing. Exactly
        # 'ahead' observations in this span proves the full future window exists.
        complete = minute_times.shift(-ahead).sub(minute_times).eq(span)
        terminal = minute.shift(-ahead).where(complete).reindex(at)
        rows["signed_return"] = (terminal - anchor) * sign / anchor
        rows["outcome"] = np.select(
            [terminal.isna(), rows["signed_return"].gt(0), rows["signed_return"].lt(0)],
            ["unavailable", "correct", "wrong"], default="flat",
        )
        measured.append(rows.reset_index())
    return pd.concat(measured, ignore_index=True).loc[:, list(COLUMNS)].sort_values(
        ["signal_time", "timeframe"], ignore_index=True,
    )


def signal_dataset(minutes: pd.DataFrame) -> pd.DataFrame:
    minute = candles.validate(minutes, "M1")
    minute = minute[minute["closed"]].reset_index(drop=True)
    if minute.empty:
        return pd.DataFrame(columns=COLUMNS)
    end = int(minute["time"].iat[-1]) + 60
    bars = {tf: candles.aggregate(minute, "M1", tf) for tf in multiframe.TIMEFRAMES if tf != "M1"}
    prepared = multiframe.prepare({"M1": minute, **bars}, now=end)
    events = []
    multiframe.replay(prepared, now=end, on_signal=events.append)
    for tf in multiframe.TREND_TIMEFRAMES:
        events.extend(prepared[tf].trend_signals(limit=len(prepared[tf].table)))
    return _measure(events, prepared)
