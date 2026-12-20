"""Returns over a fixed horizon from closed candles, and the plain statistics of such a sample.

Used by the prediction ledger's climatology baseline (core/ledger.py). Pure: no clock, no I/O.

A sample is every pair of candles (i, j) whose close times are exactly ``horizon_s`` apart, both closed
by ``as_of``; its return is ln(close_j / close_i). Nothing that closes after ``as_of`` is ever read, so a
sample computed on the whole history equals the one computed on the history cut at ``as_of``.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class Sample:
    origins: np.ndarray  # int64 close times the returns start at, ascending
    ends: np.ndarray  # int64 close times of the candles they end at
    returns: np.ndarray  # float: ln(close_end / close_origin)

    def __len__(self) -> int:
        return int(self.returns.size)


def _whole(value: object, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)):
        raise ValueError(f"{what} must be a whole number of seconds, got {value!r}")
    return int(value)


def _times(close_times: object) -> np.ndarray:
    raw = np.asarray(close_times)
    if raw.ndim != 1:
        raise ValueError("close_times must be one-dimensional")
    if raw.size == 0:
        return np.zeros(0, dtype=np.int64)
    if raw.dtype == bool or not np.issubdtype(raw.dtype, np.number):
        raise ValueError("close_times must be numbers")
    as_float = raw.astype(float)
    if not np.isfinite(as_float).all() or (as_float != np.floor(as_float)).any():
        raise ValueError("close_times must be whole seconds")
    times = raw.astype(np.int64)
    if (np.diff(times) <= 0).any():
        raise ValueError("close_times must be strictly increasing")
    return times


def _mask(mask: object, size: int, what: str) -> np.ndarray | None:
    if mask is None:
        return None
    values = np.asarray(mask)
    if values.shape != (size,) or values.dtype != bool:
        raise ValueError(f"{what} must hold one bool per candle")
    return values


def horizon_returns(
    close_times: object,
    closes: object,
    horizon_s: int,
    *,
    as_of: int | float,
    lookback_s: int | None = None,
    origin_ok: object = None,
    end_ok: object = None,
) -> Sample:
    """Every return over exactly ``horizon_s`` seconds between closed candles known at ``as_of``.

    - Only candles with ``close_time <= as_of`` are read.
    - A candle ``i`` starts a return when ``close_times[i] >= as_of - lookback_s`` (no bound without a
      lookback) and ``close_times[i] + horizon_s <= as_of``.
    - Its end is the candle ``j`` with ``close_times[j] == close_times[i] + horizon_s``; without one, ``i``
      is dropped (no carrying of an earlier close across a hole).
    - ``i`` is dropped unless ``origin_ok[i]`` and ``end_ok[j]`` (both optional, one bool per candle).

    Raises ValueError for times that are not strictly increasing whole seconds, closes that are not finite
    and positive, unequal lengths, a horizon or lookback that is not a whole positive number of seconds, or
    masks of the wrong shape.
    """
    times = _times(close_times)
    prices = np.asarray(closes, dtype=float)
    if prices.ndim != 1 or prices.size != times.size:
        raise ValueError("closes must have one value per close time")
    if prices.size and (not np.isfinite(prices).all() or (prices <= 0).any()):
        raise ValueError("closes must be finite and positive")
    horizon = _whole(horizon_s, "horizon_s")
    if horizon <= 0:
        raise ValueError("horizon_s must be positive")
    if lookback_s is not None and _whole(lookback_s, "lookback_s") < 0:
        raise ValueError("lookback_s must not be negative")
    if isinstance(as_of, bool) or not np.isfinite(float(as_of)):
        raise ValueError("as_of must be a finite time")
    origin_mask = _mask(origin_ok, times.size, "origin_ok")
    end_mask = _mask(end_ok, times.size, "end_ok")

    known = int(np.searchsorted(times, as_of, side="right"))  # candles closed by as_of
    times, prices = times[:known], prices[:known]
    first = 0 if lookback_s is None else int(np.searchsorted(times, as_of - lookback_s, side="left"))
    last = int(np.searchsorted(times, as_of - horizon, side="right"))  # origins with close + horizon <= as_of
    starts = np.arange(first, max(first, last), dtype=np.int64)
    wanted = times[starts] + horizon
    ends = np.searchsorted(times, wanted, side="left")
    inside = ends < times.size
    good = inside.copy()
    good[inside] = times[ends[inside]] == wanted[inside]
    starts, ends = starts[good], ends[good]
    keep = np.ones(starts.size, dtype=bool)
    if origin_mask is not None:
        keep &= origin_mask[:known][starts]
    if end_mask is not None:
        keep &= end_mask[:known][ends]
    starts, ends = starts[keep], ends[keep]
    return Sample(
        origins=times[starts].astype(np.int64),
        ends=times[ends].astype(np.int64),
        returns=np.log(prices[ends] / prices[starts]),
    )


def _values(values: object) -> np.ndarray:
    data = np.asarray(values, dtype=float).ravel()
    if data.size == 0:
        raise ValueError("no values")
    if not np.isfinite(data).all():
        raise ValueError("values must be finite")
    return data


def quantiles(values: object, probs: object) -> np.ndarray:
    """``numpy.quantile`` with linear interpolation. ValueError on an empty or non-finite sample."""
    levels = np.asarray(probs, dtype=float)
    if not np.isfinite(levels).all() or (levels < 0).any() or (levels > 1).any():
        raise ValueError("probabilities must lie in [0, 1]")
    return np.quantile(_values(values), levels)


def dead_zone(returns: object, share: float) -> float:
    """The ``share`` quantile of |returns|: moves at most this large are "neutral"."""
    return float(quantiles(np.abs(_values(returns)), share))


def class_shares(returns: object, dead_zone: float) -> tuple[float, float, float]:
    """(up, neutral, down): the shares of returns above ``dead_zone``, within it (the boundary included),
    and below ``-dead_zone``. Neutral is 1 - up - down."""
    data = _values(returns)
    zone = float(dead_zone)
    if not np.isfinite(zone) or zone < 0:
        raise ValueError("dead_zone must be finite and not negative")
    up = float(np.mean(data > zone))
    down = float(np.mean(data < -zone))
    return up, 1.0 - up - down, down
