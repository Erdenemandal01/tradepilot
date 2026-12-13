"""New chart accounts may inherit only the old chart's actual slot for the same feed."""

import sqlite3

import pandas as pd

from backend.app import journal as jr
from backend.app.position_cutover import legacy_position
from backend.tests.test_journal import FEED, STEP, T0, candles, decision, tracker


def test_legacy_lookup_does_not_create_or_migrate_a_database(tmp_path):
    path = tmp_path / "signals.db"
    journal = jr.Journal(path, FEED)
    assert legacy_position(journal, T0, 0.3) is None
    assert not path.exists()
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE old_schema (id INTEGER)")
        db.execute("PRAGMA user_version = 5")
    assert legacy_position(journal, T0, 0.3) is None
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 5


def test_cutover_keeps_the_displayed_fill_instead_of_a_later_suppressed_signal(tmp_path):
    t = tracker(tmp_path)
    end = T0 + 3 * STEP
    decisions = [decision("BUY", T0, score=5), decision("SELL", T0 + STEP, score=-5)]
    t.update(candles([(100, 101, 99, 100)] * 3), [(d, jr.ORIGIN_REPLAY) for d in decisions], end)
    observed, row = legacy_position(t.journal, end + 10 * STEP, 0.30)
    assert (observed, row["id"], row["outcome"]["state"]) == (end, jr.signal_id(1, "BUY", T0), "open")
    assert row["outcome"]["fill_time"] == T0
    assert (row["outcome"]["fill_price"], row["outcome"]["stop_loss"], row["outcome"]["take_profit"]) == (100, 97, 104)
    other = jr.Journal(t.journal.path, jr.Feed(FEED.source, "OTHER", "M15"))
    assert legacy_position(other, end, 0.3) is None
    t.update(candles([(100, 105, 99, 104)], start=end), [], end + STEP)
    assert legacy_position(t.journal, end + STEP, 0.30) is None
    t.journal.close()


def test_pending_slot_is_read_at_last_observation_before_downtime(tmp_path):
    t = tracker(tmp_path)
    end = T0 + STEP
    t.update(candles([(120, 121, 119, 120)]), [(decision("SELL", end, score=-5), jr.ORIGIN_REPLAY)], end)
    observed, row = legacy_position(t.journal, end + 6 * STEP, 0.30)
    assert observed == end and row["outcome"]["state"] == "pending_entry" and row["expires_at"] == end + 2 * STEP
    t.journal.close()


def test_uncertain_slot_survives_only_until_a_later_candle_proves_it_closed(tmp_path):
    t = tracker(tmp_path)
    flat = (100, 101, 99, 100)
    frame = pd.concat([candles([flat]), candles([flat], start=T0 + 2 * STEP)], ignore_index=True)
    end = T0 + 3 * STEP
    t.update(frame, [(decision("BUY", T0, score=5), jr.ORIGIN_REPLAY)], end)
    observed, row = legacy_position(t.journal, end, 0.3)
    assert observed == end and row["outcome"]["state"] == "uncertain"
    t.update(candles([(100, 106, 99, 104)], start=end), [], end + STEP)
    assert legacy_position(t.journal, end + STEP, 0.3) is None
    t.journal.close()
