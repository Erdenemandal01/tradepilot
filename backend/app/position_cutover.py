"""Carry an existing chart position into the shared multi-timeframe paper account at upgrade."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from typing import Any

import pandas as pd

from backend.app import journal as jr
from backend.app.core import serial_positions
from backend.app.core import simulate as sim


def legacy_position(journal: jr.Journal, now: float, cost_usd: float) -> tuple[int, dict[str, Any]] | None:
    """Read the slot as it stood at the last observed M15 close, before live ingestion starts."""
    if not journal.path.is_file() or journal.feed is None or journal.feed.timeframe != "M15":
        return None
    # Reading the old installation must not create or migrate a database on a fresh install.
    with closing(sqlite3.connect(journal.path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='position_candles'").fetchone():
            return None
        opened, = db.execute(
            f"SELECT MAX(time) FROM position_candles WHERE {jr.FEED_KEY} AND time <= ?",
            (*journal.feed.key(), int(now) - sim.BAR_SECONDS),
        ).fetchone()
        if opened is None:
            return None
        observed_at = int(opened) + sim.BAR_SECONDS
        rows = journal.positions(observed_at, cost_usd)["rows"]
        if not rows:
            return None
        row = rows[0]
        state = row["outcome"]["state"]
        if state in (sim.OPEN, sim.PENDING_ENTRY):
            return observed_at, row
        if state == sim.UNCERTAIN:
            # The exit side may be unknown even when a later candle proves the slot is free.
            # Apply the outgoing chart's own occupancy rule at exactly the handoff close.
            bars = pd.read_sql_query(
                f"SELECT time,high,low,close FROM position_candles WHERE {jr.FEED_KEY} AND time BETWEEN ? AND ? ORDER BY time",
                db, params=(*journal.feed.key(), row["signal_time"], opened),
            )
            result = jr.sim_result({**row, **row["outcome"]})
            if serial_positions.uncertain_release(jr._sim_signal(row), result, bars) is None:
                return observed_at, row
        return None
