"""Features from confirmed chart closes at a directional episode's decision time."""
from __future__ import annotations

import numpy as np
import pandas as pd

from backend.app.core import multiframe, signal

FEATURE_COLUMNS = ("return_1_atr", "return_4_atr", "ema20_distance_atr", "atr_fraction",
                   "body_atr", "h1_score", "h4_score", "hour_sin", "hour_cos")


def measure_features(tf: str, part: pd.DataFrame, frames: dict[str, multiframe.ScoredFrame]) -> pd.DataFrame:
    """Return the inputs available at each supplied signal's close; broken history yields missing values."""
    frame = frames[tf]
    table = frame.table
    rows = part.set_index("signal_time").copy()
    at = rows.index
    bars = table.loc[at]
    sign = rows["side"].map({signal.BUY: 1, signal.SELL: -1})
    anchor = bars["close"]
    atr = bars["atr"].where(bars["atr"] > 0)
    rows["anchor"] = anchor
    for lag in (1, 4):
        earlier = at - lag * frame.step
        prior = table["close"].reindex(earlier).to_numpy()
        same_run = bars["run_start"].to_numpy() == table["run_start"].reindex(earlier).to_numpy()
        rows[f"return_{lag}_atr"] = ((anchor - prior) * sign / atr).where(same_run)
    rows["ema20_distance_atr"] = (anchor - bars["ema20"]) * sign / atr
    rows["atr_fraction"] = atr / anchor
    rows["body_atr"] = (anchor - bars["open"]) * sign / atr
    for context_tf in ("H1", "H4"):
        context = frames[context_tf]
        scores = context.table.get("score", pd.Series(dtype=float))
        most_recent_close = at // context.step * context.step
        rows[context_tf.lower() + "_score"] = scores.reindex(most_recent_close).to_numpy() * sign
    utc_phase = (at % 86400) * (2 * np.pi / 86400)
    rows["hour_sin"], rows["hour_cos"] = np.sin(utc_phase), np.cos(utc_phase)
    return rows
