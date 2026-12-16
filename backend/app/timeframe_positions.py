"""Background price studies and one durable paper position shared by the entry timeframes."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator

import pandas as pd

from backend.app import journal as jr
from backend.app import selective
from backend.app.chart import ChartCandles, ChartUnavailable
from backend.app.core import candles, filters, multiframe, rangecone
from backend.app.core import simulate as sim
from backend.app.core.candles import timeframe_seconds
from backend.app.core.signal_direction_features import FEATURE_COLUMNS, measure_features
from backend.app.news.filter import NewsFilter
from backend.app.projection_history import ProjectionHistory

log = logging.getLogger(__name__)
COLUMNS = ["time", "open", "high", "low", "close"]
HISTORY = 1500  # Six bounded indicator windows. Accepted positions and their checkpoint are durable.
DISPLAY_ROWS = 200
ANNOUNCED_TIMEFRAMES = ("M1", "M5", "M30")  # announced beside the live M15 rule (2026-12-16)
PUBLISH_GRACE = 15  # The final flag of some larger exchange candles arrives after the minute candle.
SCHEMA = """
CREATE TABLE IF NOT EXISTS candles (
    source TEXT, symbol TEXT, tf TEXT, time INTEGER, open REAL, high REAL, low REAL, close REAL,
    PRIMARY KEY (source, symbol, tf, time)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS positions (
    source TEXT, symbol TEXT, tf TEXT, signal_time INTEGER, id TEXT, body TEXT NOT NULL,
    PRIMARY KEY (source, symbol, tf, signal_time, id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS checkpoints (
    source TEXT, symbol TEXT, body TEXT NOT NULL, PRIMARY KEY (source, symbol)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS signals (
    source TEXT, symbol TEXT, tf TEXT, signal_time INTEGER, side TEXT NOT NULL, origin TEXT,
    PRIMARY KEY (source, symbol, tf, signal_time)
) WITHOUT ROWID;
"""


def _empty(tf: str, reason: str) -> dict[str, Any]:
    return {"timeframe": tf, "side": None, "score": None, "as_of": None, "ready": False,
            "reason": reason, "conditions": [], "levels": None, "ema": []}


def _paper_fill(row: dict[str, Any], last_closed: int) -> dict[str, Any] | None:
    """A real-time selection that actually filled, using the levels at fill, not the original plan."""
    if (row.get("origin") != "live" or row.get("selective_qualified") is not True
            or row["timeframe"] not in multiframe.ENTRY_TIMEFRAMES):
        return None
    outcome = row["outcome"]
    state = outcome["state"]
    fill = outcome.get("fill_time")
    if (state in (sim.PENDING_ENTRY, sim.NO_ENTRY) or fill is None or outcome.get("fill_price") is None
            or max(fill, outcome.get("exit_time") or 0, outcome.get("uncertain_time") or 0) > last_closed):
        return None

    # A TP touch measures the side of the exit, independent of net R after costs.
    reason = outcome.get("exit_reason")
    if state in (sim.OPEN, sim.UNCERTAIN):
        result = state
    elif (state in sim.CLOSED_STATES and reason in (sim.EXIT_TP, sim.EXIT_SL)
          and outcome.get("exit_time") is not None and outcome["exit_time"] >= fill
          and outcome.get("exit_price") is not None):
        result = reason
    else:
        result = "other"
    return {
        "id": row["id"], "timeframe": row["timeframe"], "side": row["side"],
        "signal_time": row["signal_time"], "result": result,
        **{key: outcome.get(key) for key in (
            "fill_time", "fill_price", "stop_loss", "take_profit", "exit_time", "exit_price",
        )},
    }


class TimeframePositions:
    def __init__(
        self, chart: ChartCandles, now: Callable[[], float], journal_path: str | Path,
        feed: tuple[str, str], *, cost_usd: float, news: NewsFilter,
        feed_status: Callable[[], str], model_path: str | Path | None = None,
        selective_only: bool = False, on_selected: Callable[[dict[str, Any]], None] | None = None,
        on_position: Callable[[dict[str, Any]], None] | None = None,
        fetch_history: Callable[[str, int, int], pd.DataFrame] | None = None,
    ) -> None:
        self.chart, self.now, self.feed = chart, now, feed
        journal = Path(journal_path)
        self.path = journal.with_name(journal.stem + ".timeframes.sqlite3")
        self.projection_history = ProjectionHistory(fetch_history, feed, journal.with_suffix(".projection.sqlite3"))
        self.cost_usd, self.news, self.feed_status = cost_usd, news, feed_status
        self.selective_only, self.on_selected = selective_only, on_selected
        # The usual mode (not selective-only): each new M1/M5/M30 plan of this account is announced through it.
        self.on_position = on_position
        self._model = selective.load_model(model_path, *feed) if model_path is not None else None
        self._worker = threading.Lock()
        self._lock = threading.Lock()
        self._next: dict[str, float] = {}
        self._failed: set[str] = set()
        self._menu = set(chart.timeframes())
        self._last_cone_inputs: dict[str, list[tuple[Any, ...]]] = {}
        # Chart-only calculations do not hold the paper worker lock.
        self._chart_cone_locks = {tf: threading.Lock() for tf in self._menu}
        self._chart_cones: dict[tuple[str, bool], tuple[int, list[tuple], dict[str, Any]]] = {}
        self._state: dict[str, Any] | None = None
        self._last_watermark: int | None = None
        self._next_store_check = 0
        self._started: int | None = None
        self._error = False
        self._initial: dict[str, Any] | None = None

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.executescript(SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            yield db

    def capture_legacy(self, lookup: Callable[[], tuple[int, dict[str, Any]] | None]) -> None:
        """Freeze the input before live ingestion. An unavailable new store can be retried afterwards."""
        if self.path.is_file():
            try:
                with closing(sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                    present = db.execute("SELECT 1 FROM checkpoints WHERE source=? AND symbol=?", self.feed).fetchone()
                if present:
                    return
            except sqlite3.Error:
                pass  # Read the old snapshot now. A committed checkpoint always wins when the store recovers.
        previous = lookup()
        self._initial = multiframe.bootstrap_legacy(previous[1], previous[0]) if previous else None
        try:
            with self._transaction() as db:
                self._checkpoint(db)
        except (sqlite3.Error, OSError):
            log.warning("timeframe positions: frozen initial state will be committed on refresh")

    def _checkpoint(self, db: sqlite3.Connection) -> dict[str, Any] | None:
        prior = db.execute("SELECT body FROM checkpoints WHERE source=? AND symbol=?", self.feed).fetchone()
        if prior:
            return json.loads(prior[0])
        if self._initial is not None:
            self._save_rows(db, [self._initial["active"]])
        self._save_checkpoint(db, self._initial)
        return self._initial

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            pause = 3
            try:
                self.refresh(stop)
            except Exception:
                with self._lock:
                    self._error = True
                self._next.clear()
                pause = 30
                log.exception("timeframe paper positions could not be refreshed")
            stop.wait(pause)

    def _collect(self, now: int, stop: threading.Event | None) -> dict[str, list[tuple[Any, ...]]]:
        batches: dict[str, list[tuple[Any, ...]]] = {}
        for tf in reversed(multiframe.TIMEFRAMES):
            if stop is not None and stop.is_set():
                break
            if tf not in self._menu or now < self._next.get(tf, 0):
                continue
            step = timeframe_seconds(tf)
            try:
                response = self.chart.candles(tf, HISTORY)
                if (response.get("source", self.feed[0]) != self.feed[0] or
                        response.get("symbol", self.feed[1]) != self.feed[1] or response.get("timeframe", tf) != tf):
                    raise ValueError("unexpected chart feed or timeframe")
            except (ChartUnavailable, ValueError) as error:
                self._failed.add(tf)
                self._next[tf] = now + (max(3, error.retry_after) if isinstance(error, ChartUnavailable) else 30)
                continue
            bars = response["bars"][1:] if response.get("partial_first") else response["bars"]
            closed = [tuple(bar[key] for key in COLUMNS) for bar in bars
                      if bar["closed"] and bar["time"] + step <= now]
            self._failed.discard(tf)
            batches[tf] = closed
            latest = closed[-1][0] + step if closed else 0
            # At a new boundary retry promptly until the source marks the candle final.
            self._next[tf] = max(now + 3, latest + step)
        return batches

    def _store_bars(self, db: sqlite3.Connection, batches: dict[str, list[tuple[Any, ...]]]) -> set[str]:
        changed = set()
        for tf, rows in batches.items():
            before = db.total_changes
            db.executemany(
                "INSERT INTO candles VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(source, symbol, tf, time) DO UPDATE SET open=excluded.open, high=excluded.high, "
                "low=excluded.low, close=excluded.close WHERE (open,high,low,close) != "
                "(excluded.open,excluded.high,excluded.low,excluded.close)",
                ((*self.feed, tf, *row) for row in rows),
            )
            if db.total_changes != before:
                changed.add(tf)
        return changed

    def _read_frame(self, db: sqlite3.Connection, tf: str, through: int, *, limit: int = HISTORY) -> pd.DataFrame:
        rows = db.execute(
            "SELECT time,open,high,low,close FROM candles WHERE source=? AND symbol=? AND tf=? AND time<=? "
            "ORDER BY time DESC LIMIT ?", (*self.feed, tf, through-timeframe_seconds(tf), limit),
        ).fetchall()
        return pd.DataFrame.from_records(reversed(rows), columns=COLUMNS)

    def _save_rows(self, db: sqlite3.Connection, rows: list[dict[str, Any]]) -> None:
        db.executemany(
            "INSERT INTO positions VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(source,symbol,tf,signal_time,id) "
            "DO UPDATE SET body=excluded.body",
            ((*self.feed, row["timeframe"], row["signal_time"], row["id"], json.dumps(row, allow_nan=False))
             for row in rows),
        )

    def paper_history(self, limit: int = 20, before: tuple[int, str] | None = None) -> dict[str, Any]:
        """One snapshot of the durable shared account, independent of the chart's per-interval row cap."""
        if not 1 <= limit <= jr.PAGE_LIMIT_MAX:
            raise ValueError("invalid history page size")
        counts = dict.fromkeys(("tp", "sl", "open", "uncertain", "other"), 0)
        page = []
        more = False
        last_closed = int(self.now()) - sim.FINE_SECONDS
        if self.path.exists():
            with closing(sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                rows = db.execute("SELECT body FROM positions WHERE source=? AND symbol=? "
                                  "ORDER BY signal_time DESC, id DESC", self.feed)
                for (body,) in rows:
                    trade = _paper_fill(json.loads(body), last_closed)
                    if trade is None:
                        continue
                    counts[trade["result"]] += 1
                    if before is not None and (trade["signal_time"], trade["id"]) >= before:
                        continue
                    if len(page) < limit:
                        page.append(trade)
                    else:
                        more = True
        scored = counts["tp"] + counts["sl"]
        return {
            "source": self.feed[0], "symbol": self.feed[1], "selective_only": self.selective_only,
            "stats": {**counts, "total": sum(counts.values()), "scored": scored,
                      "accuracy": counts["tp"] / scored if scored else None},
            "rows": page, "next_before": jr.cursor_of(page[-1]) if more else None,
        }

    def public_rows(self, timeframes: tuple[str, ...] = ANNOUNCED_TIMEFRAMES) -> list[dict[str, Any]]:
        """Every stored paper position of this feed on ``timeframes``, read only (the public results page)."""
        if not self.path.exists():
            return []
        marks = ",".join("?" for _ in timeframes)
        with closing(sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            found = db.execute(f"SELECT body FROM positions WHERE source=? AND symbol=? AND tf IN ({marks}) "
                               "ORDER BY signal_time, id", (*self.feed, *timeframes)).fetchall()
        return [json.loads(body) for (body,) in found]

    def _save_checkpoint(self, db: sqlite3.Connection, checkpoint: dict[str, Any] | None) -> None:
        db.execute("INSERT INTO checkpoints VALUES (?,?,?) ON CONFLICT(source,symbol) DO UPDATE SET "
                   "body=excluded.body", (*self.feed, json.dumps(checkpoint, allow_nan=False)))

    def _save_signals(self, db: sqlite3.Connection, signals: list[dict[str, Any]]) -> None:
        db.executemany(
            "INSERT INTO signals VALUES (?,?,?,?,?,?) ON CONFLICT(source,symbol,tf,signal_time) DO NOTHING",
            ((*self.feed, event["timeframe"], event["signal_time"], event["side"], event.get("origin"))
             for event in signals),
        )

    def _seed_position_signals(self, db: sqlite3.Connection) -> None:
        # Prior builds kept admitted trades and the latest episode sides, but no decision
        # timestamp or contemporaneous feed-health record for skipped episodes.
        recorded = db.execute(
            "SELECT p.tf,p.signal_time,p.id,p.body FROM positions p LEFT JOIN signals s "
            "USING (source,symbol,tf,signal_time) WHERE p.source=? AND p.symbol=? AND s.signal_time IS NULL",
            self.feed,
        )
        seeds = []
        for tf, at, key, body in recorded:
            row = json.loads(body)
            side = row.get("side")
            if (tf not in multiframe.ENTRY_TIMEFRAMES or tf != row.get("timeframe") or key != row.get("id")
                    or at != row.get("signal_time")
                    or at % timeframe_seconds(tf) or row.get("candle_time") != at - timeframe_seconds(tf)
                    or side not in ("BUY", "SELL") or row.get("score") != (5 if side == "BUY" else -5)):
                continue
            event = {"timeframe": tf, "side": side, "signal_time": at}
            if key == f"r1-{side}-{at}" and tf == "M15":
                event["origin"] = "legacy_m15"
            elif key != f"mt1-{tf}-{side}-{at}":
                continue
            seeds.append(event)
        self._save_signals(db, seeds)

    def _recent_signals(self, db: sqlite3.Connection, tf: str, through: int) -> list[dict[str, Any]]:
        rows = db.execute(
            "SELECT signal_time,side,origin FROM signals WHERE source=? AND symbol=? AND tf=? AND signal_time<=? "
            "ORDER BY signal_time DESC LIMIT ?", (*self.feed, tf, through, DISPLAY_ROWS),
        )
        step = timeframe_seconds(tf)
        events = []
        for at, side, origin in rows:
            event = {"timeframe": tf, "side": side, "signal_time": at, "candle_time": at - step}
            if origin:
                event["origin"] = origin
            events.append(event)
        return events

    def _entry_gate(self, now: int, since: int) -> Callable[[int], bool]:
        live_ok = self.feed_status() == "ok" and not self._failed
        news = self.news
        recorded = news.recorded(since) if news.enforced else {}

        def allowed(at: int) -> bool:
            recent = now - at < 60
            if recent and not live_ok:
                return False
            if not news.enforced:
                return True
            if at in recorded and recorded[at].blocks:
                return False
            try:
                gate = news.gate(now if recent else at, live=recent)
                hit = filters.news_check(gate, at, now if recent else None)
            except Exception:
                # An unavailable enforced gate blocks this entry; existing positions can still settle.
                return False
            return hit is None or not hit.blocks

        return allowed

    def _watermark(self, db: sqlite3.Connection, now: int) -> tuple[int, int]:
        closes = {}
        for tf in multiframe.TIMEFRAMES:
            row = db.execute("SELECT time FROM candles WHERE source=? AND symbol=? AND tf=? AND time<=? "
                             "ORDER BY time DESC LIMIT 1", (*self.feed, tf, now-timeframe_seconds(tf))).fetchone()
            closes[tf] = row[0] + timeframe_seconds(tf) if row else 0
        minute = min(now, closes["M1"])
        # If streams publish out of order, give the larger bar a chance to arrive. On a
        # prolonged outage advance the position clock: the engine rejects missing context.
        if minute > 0 and now - minute < PUBLISH_GRACE:
            for tf in self._menu.intersection(multiframe.TIMEFRAMES):
                step = timeframe_seconds(tf)
                if minute % step == 0 and closes[tf] < minute:
                    return minute - 60, minute + PUBLISH_GRACE
        return minute, now + 60

    def _assess_episode(
        self, frames: dict[str, multiframe.ScoredFrame], tf: str, at: int, side: str, now: int,
    ) -> str:
        """Only current, fully observed episodes can be selected, including after a restart."""
        if self._model is None:
            return "unavailable"
        if not selective.verified_for(self._model, *self.feed, tf, at):
            return "unverified"
        if (self._started is None or at < self._started or not 0 <= now - at < 60 or self._failed
                or self.feed_status() != "ok" or frames[tf].score_at(at) != (5 if side == "BUY" else -5)):
            return "unavailable"
        try:
            event = pd.DataFrame([{"signal_time": at, "side": side}])
            features = measure_features(tf, event, frames).iloc[0][list(FEATURE_COLUMNS)]
            if features.isna().any():
                return "unavailable"
            verdict = selective.assess(self._model, source=self.feed[0], symbol=self.feed[1], timeframe=tf,
                                        side=side, signal_time=at, features=features)
        except Exception:
            log.exception("selective %s episode assessment failed", tf)
            return "unavailable"
        return {"selected": "selected", "hold": "waiting"}.get(verdict["status"], "unavailable")

    def refresh(self, stop: threading.Event | None = None) -> None:
        with self._worker:
            now = int(self.now())
            if self._started is None:
                self._started = now
            batches = self._collect(now, stop)
            if stop is not None and stop.is_set():
                return
            # Between closes the web app serves the published snapshot without touching the database.
            if not batches and self._state is not None and not self._error and now < self._next_store_check:
                if self._failed != self._state["failed"]:
                    with self._lock:
                        self._state = {**self._state, "failed": set(self._failed)}
                return
            with self._transaction() as db:
                # Serialize a checkpoint and the updates for its trades in the same transaction,
                # including on a brief overlap between an old server and its replacement.
                changed = self._store_bars(db, batches)
                watermark, self._next_store_check = self._watermark(db, now)
                trends_to_refresh = changed.intersection(multiframe.TREND_TIMEFRAMES)
                for tf in multiframe.TREND_TIMEFRAMES:
                    received = batches.get(tf)
                    # Another worker may already have committed the incoming native bar.
                    if self._state is None or (received and received[-1][0] + timeframe_seconds(tf) >
                                               (self._state["studies"][tf]["as_of"] or 0)):
                        trends_to_refresh.add(tf)
                cones = self._state["range_cones"].copy() if self._state else {}
                cone_changes = self._menu.intersection(multiframe.TIMEFRAMES).difference(cones) | changed
                for tf, rows in batches.items():
                    # Another worker may already have saved a correction with the same timestamp.
                    if self._last_cone_inputs.get(tf) != rows:
                        cone_changes.add(tf)
                if (self._state is not None and not changed and not trends_to_refresh and not cone_changes
                        and watermark == self._last_watermark):
                    with self._lock:
                        self._error = False
                        self._state = {**self._state, "failed": set(self._failed)}
                    return
                checkpoint = self._checkpoint(db)
                if self._state is None:
                    self._seed_position_signals(db)
                cursor = checkpoint.get("at") if checkpoint else None
                if self._failed and now < self._started + PUBLISH_GRACE:
                    # Let higher-interval histories arrive before permanently consuming
                    # simultaneous lower-interval episodes in the shared slot.
                    watermark = min(watermark, cursor or 0)
                    self._next_store_check = self._started + PUBLISH_GRACE
                through = now
                if cursor is not None:
                    # Settle *all* locally archived minutes after a restart, with room in
                    # each finite input window for the EMA warmup before the cursor.
                    boundary = db.execute(
                        "SELECT time FROM candles WHERE source=? AND symbol=? AND tf='M1' AND time>=? AND time<? "
                        "ORDER BY time LIMIT 1 OFFSET ?", (*self.feed, cursor, watermark, HISTORY // 2 - 1)
                    ).fetchone()
                    if boundary and boundary[0] + 60 < watermark:
                        through = watermark = boundary[0] + 60
                        self._next_store_check = now
                frames = {tf: self._read_frame(db, tf, through) for tf in multiframe.TIMEFRAMES}
                prepared = multiframe.prepare(frames, now=through)
                signals = []
                decisions = dict(self._state["selections"]) if self._state else {}
                newly_selected = set()

                def qualify(tf: str, at: int, side: str) -> bool:
                    if at < self._started or not 0 <= now - at < 60:
                        return not self.selective_only
                    status = self._assess_episode(prepared, tf, at, side, now)
                    decisions[tf] = (at, side, status)
                    if status == "selected":
                        newly_selected.add((tf, at, side))
                    return not self.selective_only or status == "selected"

                cutover = None
                if self.selective_only:
                    cutover = (checkpoint or {}).get("selective_since", self._started // 60 * 60)
                rows, checkpoint = multiframe.replay(
                    prepared, now=watermark, checkpoint=checkpoint, cost_usd=self.cost_usd,
                    can_enter=self._entry_gate(now, cursor or now - HISTORY * 60), on_signal=signals.append,
                    qualify_entry=qualify if self._model or self.selective_only else None, selective_since=cutover,
                )
                if cutover is not None:
                    checkpoint["selective_since"] = cutover
                self._save_rows(db, rows)
                self._save_signals(db, signals)
                self._save_checkpoint(db, checkpoint)
                history = {
                    tf: [{**json.loads(body), "source": self.feed[0], "source_symbol": self.feed[1]}
                         for (body,) in db.execute(
                             "SELECT body FROM positions WHERE source=? AND symbol=? AND tf=? "
                             "ORDER BY signal_time DESC,id DESC LIMIT ?", (*self.feed, tf, DISPLAY_ROWS))]
                    for tf in multiframe.ENTRY_TIMEFRAMES
                }
                studies = {tf: prepared[tf].summary(now, points=300) for tf in multiframe.ENTRY_TIMEFRAMES}
                histories = {tf: self._recent_signals(db, tf, checkpoint.get("at") or 0)
                             for tf in multiframe.ENTRY_TIMEFRAMES}
                for tf in multiframe.TREND_TIMEFRAMES:
                    if tf in trends_to_refresh:
                        # Calculating from the durable native history keeps episodes stable when the
                        # source's 1500-candle window slides and when M1 is unavailable or catching up.
                        native = self._read_frame(db, tf, now, limit=-1)
                        trend = multiframe.prepare({tf: native}, now=now)[tf]
                        studies[tf] = trend.summary(now, points=300)
                        histories[tf] = trend.trend_signals(limit=DISPLAY_ROWS)
                        if self._model and histories[tf]:
                            event = histories[tf][0]
                            at, side = event["signal_time"], event["side"]
                            if at >= self._started and 0 <= now - at < 60:
                                status = self._assess_episode({**prepared, tf: trend}, tf, at, side, now)
                                decisions[tf] = (at, side, status)
                    else:
                        studies[tf] = self._state["studies"][tf]
                        histories[tf] = self._state["signals"][tf]
                state = {
                    "studies": studies, "signals": histories, "published_at": now,
                    "latest_signals": {tf: events[0] if events else None for tf, events in histories.items()},
                    "rows": history, "observed_at": checkpoint.get("at") or None, "active": checkpoint.get("active"),
                    "failed": set(self._failed), "selections": decisions,
                }
                cone_frames = {}
                for tf in cone_changes:
                    # Minute history can grow beyond the chart's initial 1500 candles.
                    # Always anchor at the live close, even during a paper replay backlog.
                    required = rangecone.HORIZON_STEPS[tf] * rangecone.MAX_SAMPLES + 1
                    cone_frames[tf] = (frames[tf].tail(required) if through == now and required <= HISTORY else
                                       self._read_frame(db, tf, now, limit=required))
            # The account checkpoint is already committed. A failed chart-only calculation
            # cannot withhold trade updates or damage the next minute's replay.
            for tf, bars in cone_frames.items():
                cones[tf] = self._forecast(tf, bars, now)
            state["range_cones"] = cones
            with self._lock:
                self._state = state
                self._error = False
            self._last_cone_inputs.update(batches)
            self._last_watermark = watermark
            if self.selective_only and self.on_selected:
                # The transaction serializes the replay cursor across workers. Only
                # its first writer can admit the episode; publish after that commit.
                for row in rows:
                    key = (row["timeframe"], row["signal_time"], row["side"])
                    if (key in newly_selected and row.get("selective_qualified")
                            and 0 <= self.now() - row["signal_time"] < 60 and self.feed_status() == "ok"):
                        try:
                            self.on_selected({**row, "source": self.feed[0], "source_symbol": self.feed[1]})
                        except Exception:
                            log.exception("could not notify the admitted selective signal")
            elif self.on_position:
                self._announce_new(rows)

    def _announce_new(self, rows: list[dict[str, Any]]) -> None:
        """Hand each plan proposed in this refresh on an announced interval (M1, M5, M30) to ``on_position``.

        Only plans of candles that closed after this process started and less than 60 s ago, while the
        feed is ok; the receiver drops repeats. M15 is announced by the live feed's own rule."""
        now = self.now()
        for row in rows:
            at = row.get("signal_time")
            if (row.get("timeframe") not in ANNOUNCED_TIMEFRAMES or at is None or self._started is None
                    or at < self._started
                    or not 0 <= now - at < 60 or self.feed_status() != "ok"):
                continue
            try:
                self.on_position({**row, "source": self.feed[0], "source_symbol": self.feed[1]})
            except Exception:
                log.exception("could not announce the new paper plan")

    @staticmethod
    def _forecast(tf: str, bars: pd.DataFrame, now: int, *, four_hour: bool = False) -> dict[str, Any]:
        try:
            return rangecone.forecast(bars, now=now, tf=tf, four_hour=four_hour)
        except Exception:
            log.exception("could not calculate %s range cone", tf)
            return rangecone.unavailable("unavailable", tf=tf, four_hour=four_hour)

    def _earlier_closes(self, tf: str, as_of: int, before: int) -> pd.DataFrame:
        """Complete older paths only. The visible chart owns its entire tail, including gaps."""
        start = as_of - (rangecone.FOUR_HOUR_STEPS[tf] * rangecone.MAX_SAMPLES + 1) * timeframe_seconds(tf)
        recent = pd.DataFrame(columns=COLUMNS)
        if self.path.is_file():
            try:
                with closing(sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=.2)) as db:
                    recent = self._read_frame(db, "M1", before, limit=(before - start) // 60)
            except sqlite3.Error:
                log.warning("Recent minute history temporarily unavailable for chart projection")
        if len(recent) < (before - start) // 60 or recent.empty or int(recent.time.iat[0]) != start:
            archive = self.projection_history.minutes(as_of)
            archived = archive.loc[(archive.time >= start) & (archive.time < before), COLUMNS]
            if not archived.empty:
                recent = pd.concat([archived, recent], ignore_index=True) if not recent.empty else archived
                recent = recent.drop_duplicates("time", keep="last").sort_values("time")
        if tf != "M1" and not recent.empty:
            grouped = candles.aggregate(recent, "M1", tf)
            return grouped.loc[grouped.closed, COLUMNS]
        return recent

    def _chart_cone(self, tf: str, *, four_hour: bool = False) -> dict[str, Any]:
        """Use the selected chart's own candle origin, including its calendar and gap rules."""
        with self._chart_cone_locks[tf]:
            # Base close, historical windows and the current forming bar.
            steps = rangecone.FOUR_HOUR_STEPS[tf] if four_hour else rangecone.HORIZON_STEPS[tf]
            required = steps * rangecone.MAX_SAMPLES + 2
            try:
                response = self.chart.candles(tf, min(required, HISTORY))
            except (ChartUnavailable, ValueError):
                return rangecone.unavailable("unavailable", tf=tf, four_hour=four_hour)
            if (response.get("source", self.feed[0]) != self.feed[0] or
                    response.get("symbol", self.feed[1]) != self.feed[1] or response.get("timeframe", tf) != tf):
                return rangecone.unavailable("unavailable", tf=tf, four_hour=four_hour)
            now = int(self.now())
            current_open = int(candles.opens(pd.Series([now]), tf).iat[0])
            bars = response["bars"][1:] if response.get("partial_first") else response["bars"]
            rows = [tuple(bar[key] for key in COLUMNS) for bar in bars if bar["closed"] and bar["time"] < current_open]
            if four_hour and rows and "M1" in self._menu:
                first = rows[0][0]
                if first > current_open - (required - 1) * timeframe_seconds(tf):
                    older = self._earlier_closes(tf, current_open, first)
                    rows = list(older.itertuples(index=False, name=None)) + rows
            key = (tf, four_hour)
            cached = self._chart_cones.get(key)
            if cached and cached[0] == current_open and cached[1] == rows:
                return cached[2]
            result = self._forecast(tf, pd.DataFrame.from_records(rows, columns=COLUMNS), now, four_hour=four_hour)
            if four_hour and result.get("reason") == "insufficient_history" and self.projection_history.loading:
                return rangecone.unavailable("warming_up", tf=tf, four_hour=True, samples=result["samples"])
            self._chart_cones[key] = (current_open, rows, result)
            return result

    def range_cone(self, tf: str = "H1", *, four_hour: bool = False) -> dict[str, Any]:
        """The selected interval's range; the six background studies need no chart request."""
        if tf not in self._menu or tf not in (rangecone.FOUR_HOUR_STEPS if four_hour else rangecone.HORIZON_STEPS):
            raise ValueError("unsupported range timeframe")
        if four_hour or tf not in multiframe.TIMEFRAMES:
            cone = (self._chart_cone(tf, four_hour=four_hour) if self.feed_status() == "ok" else
                    rangecone.unavailable("unavailable", tf=tf, four_hour=four_hour))
        else:
            with self._lock:
                snapshot, error = self._state, self._error
            now = int(self.now())
            if error or (snapshot and (snapshot["published_at"] > now or tf in snapshot["failed"])):
                cone = rangecone.unavailable("unavailable", tf=tf)
            elif snapshot is None:
                cone = rangecone.unavailable("warming_up", tf=tf)
            else:
                cone = snapshot["range_cones"][tf]
                at = cone["as_of"]
                if at is not None and now >= at + timeframe_seconds(tf):
                    cone = rangecone.unavailable("stale", tf=tf, as_of=at)
        if cone["available"] and self.feed_status() != "ok":
            cone = rangecone.unavailable("unavailable", tf=tf, four_hour=four_hour)
        return {**cone, "feed": {"source": self.feed[0], "symbol": self.feed[1], "timeframe": tf}}

    def _selection(self, tf: str, snapshot: dict | None, now: int, available: bool) -> dict[str, Any]:
        assessed, selected, scored, correct = selective.validation_counts(self._model, *self.feed, tf)
        result = {"status": "unavailable", "selected_signal": None, "cutoff": 0.70,
                  "assessed": assessed, "selected": selected, "scored": scored, "correct": correct,
                  "required": self.selective_only}
        if self._model is None:
            return result
        if not selective.verified_for(self._model, *self.feed, tf, now):
            result["status"] = "unverified"
        elif (snapshot and available and not snapshot["failed"] and self.feed_status() == "ok"
              and 0 <= now - snapshot["published_at"] < 60):
            result["status"] = "waiting"
            event = snapshot["selections"].get(tf)
            if event:
                at, side, status = event
                if 0 <= now - at < 60 and snapshot["studies"][tf]["as_of"] == at:
                    result["status"] = status
                    if status == "selected":
                        result["selected_signal"] = {"timeframe": tf, "side": side, "signal_time": at}
        return result

    def block(self, tf: str) -> dict[str, Any]:
        if tf not in multiframe.TIMEFRAMES:
            raise ValueError("unsupported analysis timeframe")
        with self._lock:
            snapshot, error = self._state, self._error
        now = int(self.now())
        if snapshot and max(snapshot["published_at"], snapshot["observed_at"] or 0) > now:
            snapshot, error = None, True
        studies = {}
        for interval in multiframe.TIMEFRAMES:
            study = dict(snapshot["studies"][interval]) if snapshot else _empty(interval, "warming_up")
            if interval not in self._menu or error or (snapshot and interval in snapshot["failed"]):
                study.update(ready=False, reason="unavailable")
            elif study["as_of"] is not None and now >= study["as_of"] + timeframe_seconds(interval):
                study.update(ready=False, reason="stale")
            studies[interval] = study
        selected = studies[tf]
        reason = selected["reason"]
        status = "ready" if selected["ready"] else (reason if reason in ("unavailable", "stale") else "warming_up")
        active = snapshot["active"] if snapshot else None
        return {
            "feed": {"source": self.feed[0], "symbol": self.feed[1], "timeframe": tf},
            "selection": self._selection(tf, snapshot, now, status == "ready"), "selective_only": self.selective_only,
            "observed_at": snapshot["observed_at"] if snapshot else None,
            "entry_timeframes": list(multiframe.ENTRY_TIMEFRAMES), "status": status, "analysis": selected,
            "overview": [{key: value for key, value in item.items() if key != "ema"} for item in studies.values()],
            "current": ({"timeframe": active["timeframe"], "side": active["side"],
                         "state": active["outcome"]["state"]} if active else None),
            "rows": snapshot["rows"].get(tf, []) if snapshot else [],
            "signals": snapshot["signals"].get(tf, []) if snapshot else [],
            "latest_signals": snapshot["latest_signals"] if snapshot else dict.fromkeys(multiframe.TIMEFRAMES),
        }
