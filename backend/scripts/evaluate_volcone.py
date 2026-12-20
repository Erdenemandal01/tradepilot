"""Walk-forward back-test of the volatility cone «Хэлбэлзлийн хүрээ» (model version 1, core/volcone.py).

    python -m backend.scripts.evaluate_volcone --source binance --symbol XAUUSDT
           [--store data/volcone_candles.db | --csv FILE [FILE ...]]
           [--out data/volcone_record.json] [--report docs/reports/<today>-volcone-backtest.md]
    python -m backend.scripts.evaluate_volcone --hashes

For each horizon and lookback, at every grid origin (``core.volcone.is_origin``) that has a candle closing there,
the cone is made from the candles closed by that origin only, and settled with the same rule as the forward log. The
tallies are kept per market state of the origin and never pooled; origins inside the explored period (the part that
was scored while the model was being chosen) are counted apart. Every back-test figure before the pre-registration's
freeze is exploratory, not confirmation.

Input: the server's candle store opened read-only (the verified range that holds the newest candle), or candle-frame
CSV files whose whole span counts as verified. The script never writes a database. The record file is written whole
or not at all (a temporary file, then a replace); the server re-reads it without a restart. ``--hashes`` prints the
LF-form SHA-256 lines of the pre-registration's .md and .json for the .sha256 file (written by hand at the freeze).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Sequence
from urllib.request import pathname2url

import pandas as pd

from backend.app import volcone_log
from backend.app.core import candles as cd
from backend.app.core import sessions
from backend.app.core import volcone as vc

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_STORE = ROOT / "data" / "volcone_candles.db"
DEFAULT_OUT = ROOT / "data" / "volcone_record.json"
REPORT_DIR = ROOT / "docs" / "reports"
# The explored period: the design run scored 2026-06-01 to 2026-11-23, and the two older reports scored 2026-09-01
# to 2026-12-12 with the old method.
EXPLORED_FROM = 1780272000  # 2026-06-01 00:00 UTC
EXPLORED_TO = 1797120000  # 2026-12-13 00:00 UTC
EXPLORED_NOTE = "scored while the model was being chosen, before the pre-registration was frozen"
LABEL = "back-test"
VERDICT_FIELDS = ("inside68", "inside95", "path_complete", "stayed68", "stayed95")


# --- input -----------------------------------------------------------------------------------------------------------


def read_store(path: str | Path, feed: tuple[str, str], timeframe: str = vc.BASE_TF) -> tuple[pd.DataFrame, int]:
    """(candles, stop) of the verified range that holds the feed's newest stored candle. Opened read-only."""
    where = Path(path)
    if not where.exists():
        raise FileNotFoundError(f"{where}: no candle store")
    uri = "file:" + pathname2url(str(where.resolve())) + "?mode=ro"
    db = sqlite3.connect(uri, uri=True)
    try:
        key = (str(feed[0]), str(feed[1]), timeframe)
        feed_sql = "source = ? AND source_symbol = ? AND timeframe = ?"
        newest = db.execute(f"SELECT MAX(time) FROM candles WHERE {feed_sql}", key).fetchone()[0]
        if newest is None:
            raise ValueError(f"{where.name} holds no candle of {feed[0]} {feed[1]} {timeframe}")
        found = db.execute(f"SELECT start, stop FROM verified WHERE {feed_sql} AND start <= ? AND stop > ?",
                           (*key, int(newest), int(newest))).fetchone()
        if found is None:
            raise ValueError(f"{where.name}: the newest candle lies in no verified range")
        start, stop = int(found[0]), int(found[1])
        rows = db.execute(
            f"SELECT time, open, high, low, close, volume FROM candles WHERE {feed_sql} AND time >= ? AND time < ? "
            "ORDER BY time",
            (*key, start, stop),
        ).fetchall()
    finally:
        db.close()
    frame = pd.DataFrame(rows, columns=["time", "open", "high", "low", "close", "volume"])
    frame["volume"] = pd.to_numeric(frame["volume"]).astype(float)
    frame["closed"] = True
    return cd.validate(frame, timeframe), stop


def read_csv(paths: Sequence[str | Path], timeframe: str = vc.BASE_TF) -> tuple[pd.DataFrame, int]:
    """(closed candles, stop) of candle-frame CSV files; their whole span counts as verified."""
    frames = []
    for path in paths:
        frame = pd.read_csv(path)
        missing = [c for c in ("time", *cd.PRICE_COLUMNS) if c not in frame.columns]
        if missing:
            raise ValueError(f"{path}: missing columns {', '.join(missing)}")
        if "closed" in frame.columns:
            frame["closed"] = frame["closed"].astype(str).str.lower().isin(("true", "1"))
        frames.append(frame)
    joined = pd.concat(frames, ignore_index=True).sort_values("time", kind="stable")
    joined = joined.drop_duplicates("time", keep="first")
    if "closed" in joined.columns:
        joined = joined[joined["closed"]]
    frame = cd.validate(joined.reset_index(drop=True), timeframe)
    if frame.empty:
        raise ValueError("no closed candles in the CSV files")
    return frame, int(frame["time"].iloc[-1]) + vc.BASE_SECONDS


def candles_sha256(frame: pd.DataFrame) -> str:
    """SHA-256 of the int64 open times followed by the float64 open, high, low and close columns."""
    digest = hashlib.sha256(frame["time"].to_numpy(dtype="<i8").tobytes())
    for column in cd.PRICE_COLUMNS:
        digest.update(frame[column].to_numpy(dtype="<f8").tobytes())
    return digest.hexdigest()


# --- the walk ----------------------------------------------------------------------------------------------------------


def walk(series: vc.Series, *, horizon: str, lookback: str, verified_until: int,
         closed: Callable[[float], bool] = sessions.calendar_closed) -> list[dict[str, Any]]:
    """Every grid origin's forecast and verdict. A cone that is not available is skipped; a window that runs past
    the verified data (``wait``) is skipped; an unscorable one is kept with its reason."""
    if not len(series):
        return []
    closes = set((series.time + vc.BASE_SECONDS).tolist())
    period = vc.ORIGINS[horizon][0]
    rows = []
    t = vc.next_origin(horizon, int(series.time[0]))
    while t <= verified_until:
        if t in closes:
            model = vc.cone(series, as_of=t, horizon=horizon, lookback=lookback, closed=closed)
            if model["available"]:
                verdict = vc.settle(series, as_of=t, horizon=horizon, edges=model["end"], verified_until=verified_until)
                if verdict["status"] != "wait":
                    row = {"as_of": t, "state": model["state"], "status": verdict["status"],
                           "edges": dict(model["end"]), "reason": verdict.get("reason")}
                    if verdict["status"] == "scored":
                        row.update({key: verdict[key] for key in VERDICT_FIELDS})
                        row["close_price"] = verdict["close_price"]
                    rows.append(row)
        t += period
    return rows


def series_record(rows: list[dict[str, Any]], *, horizon: str) -> dict[str, Any]:
    """The record of one series (one horizon, lookback and market state)."""
    if not rows:
        return {"available": False, "reason": "not_measured"}
    counts = vc.tally(rows, horizon=horizon)
    explored = [row for row in rows if EXPLORED_FROM <= row["as_of"] < EXPLORED_TO and row["status"] == "scored"]
    return {
        "available": True, "reason": None, "from": counts["since"], "to": counts["last"], **counts,
        "explored": {"n": len(explored), "inside68": sum(bool(r["inside68"]) for r in explored),
                     "inside95": sum(bool(r["inside95"]) for r in explored)},
    }  # fmt: skip


def evaluate(frame: pd.DataFrame, verified_until: int, *,
             closed: Callable[[float], bool] = sessions.calendar_closed) -> tuple[dict[str, Any], vc.Series]:
    """Every series' record, ``[horizon][lookback][state]``, and the prepared series."""
    series = vc.prepare(frame, closed=closed, until=verified_until)
    out: dict[str, Any] = {}
    for horizon in vc.HORIZONS:
        for lookback in vc.LOOKBACK_DAYS:
            rows = walk(series, horizon=horizon, lookback=lookback, verified_until=verified_until, closed=closed)
            out.setdefault(horizon, {})[lookback] = {
                state: series_record([row for row in rows if row["state"] == state], horizon=horizon)
                for state in vc.STATES
            }
    return out, series


def build_record(frame: pd.DataFrame, verified_until: int, *, feed: tuple[str, str], origin: str,
                 generated_at: int, closed: Callable[[float], bool] = sessions.calendar_closed) -> dict[str, Any]:
    series_out, series = evaluate(frame, verified_until, closed=closed)
    return {
        "kind": vc.RECORD_KIND,
        "version": vc.RECORD_VERSION,
        "model_version": vc.MODEL_VERSION,
        "feed": {"source": str(feed[0]), "symbol": str(feed[1]), "timeframe": vc.BASE_TF},
        "calendar": sessions.CALENDAR_LABEL,
        "generated_at": int(generated_at),
        "label": LABEL,
        "data": {
            "from": origin,
            "first_time": int(series.time[0]) if len(series) else None,
            "last_time": int(series.time[-1]) if len(series) else None,
            "candles": len(series),
            "missing_open": int(series.missing.sum()),
            "verified_until": int(verified_until),
            "candles_sha256": candles_sha256(frame),
        },
        "explored": {"from": EXPLORED_FROM, "to": EXPLORED_TO, "note": EXPLORED_NOTE},
        "series": series_out,
    }


def write_record(record: dict[str, Any], out: str | Path) -> Path:
    """Write the record whole or not at all: a temporary file beside it, then ``os.replace``."""
    target = Path(out)
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(record, stream, ensure_ascii=False, allow_nan=False, indent=1)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, target)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise
    return target


# --- the report ----------------------------------------------------------------------------------------------------------

HORIZON_WORDS = {"4h": "4 цаг", "24h": "24 цаг", "7d": "7 хоног"}
LOOKBACK_WORDS = {"3m": "3 сар", "1y": "1 жил", "long": "Урт хугацаа"}
STATE_WORDS = {"open": "зах зээл нээлттэй үед эхэлсэн", "closed": "зах зээл хаалттай үед эхэлсэн"}


def _stamp(seconds: int | None) -> str:
    if seconds is None:
        return "—"
    return datetime.fromtimestamp(int(seconds), tz=timezone.utc).strftime("%Y-%m-%d %H:%M")


def _count(hit: int, n: int, interval: list[float] | None = None) -> str:
    if n == 0:
        return "0 үнэлэгдсэн"
    text = f"{hit} / {n} ({100.0 * hit / n:.1f}%)"
    if interval is not None:
        text += f", завсар {100 * interval[0]:.1f}–{100 * interval[1]:.1f}%"
    return text


def report(record: dict[str, Any], command: str) -> str:
    data = record["data"]
    feed = record["feed"]
    lines = [
        f"# Хэлбэлзлийн хүрээ: түүхэн шалгалт (загвар {record['model_version']})",
        "",
        f"Тооцсон: {_stamp(record['generated_at'])} UTC. Эх үүсвэр: {feed['source']} {feed['symbol']}, "
        f"{feed['timeframe']} лааны хаалт.",
        f"Өгөгдөл ({data['from']}): {_stamp(data['first_time'])} – {_stamp(data['last_time'])} UTC, "
        f"{data['candles']} лаа, зах зээл нээлттэй үеийн дутуу {data['missing_open']} лаа; "
        f"SHA-256 `{data['candles_sha256']}`.",
        f"Календарь: {record['calendar']}.",
        "",
        "Энэ бол түүхэн шалгалт: өнгөрсөн өгөгдөл дээр давтан тооцсон дүн, батлах нотолгоо биш. Загварыг сонгохдоо "
        f"{_stamp(record['explored']['from'])} – {_stamp(record['explored']['to'])} UTC хугацааны дүнг урьдчилан харсан "
        "тул тэр хугацааны тоог тусад нь харуулав. Хүрээ нь зорилт биш, дохио биш. Батлах эсвэл няцаах нотолгоо зөвхөн "
        "шууд бүртгэлээс (урьдчилан бүртгэсний дараа бичсэн мөрүүд) хуримтлагдана.",
        "",
        "«Хаалт дотор»: хугацааны төгсгөлийн хаалт хүрээнд багтсан. «Бүх хугацаанд дотор»: ханш хугацааны туршид "
        "эцсийн хүрээний хоёр хязгаараас нэг ч удаа гараагүй (лаа дутуугүй замаар л тоолно).",
        "",
    ]
    for horizon in vc.HORIZONS:
        for state in vc.STATES:
            lines += [
                f"## {HORIZON_WORDS[horizon]} · {STATE_WORDS[state]}",
                "",
                "| Түүхийн загвар | n | Хаалт 68% дотор | Хаалт 95% дотор | Бүх хугацаанд 68% дотор | "
                "Бүх хугацаанд 95% дотор | Үнэлэх боломжгүй | Урьдчилан харсан хугацаанд (68% / 95%) |",
                "|---|---|---|---|---|---|---|---|",
            ]
            for lookback in vc.LOOKBACK_DAYS:
                item = record["series"][horizon][lookback][state]
                if not item["available"]:
                    lines.append(f"| {LOOKBACK_WORDS[lookback]} | — | хэмжээгүй | | | | | |")
                    continue
                explored = item["explored"]
                lines.append(
                    f"| {LOOKBACK_WORDS[lookback]} | {item['n']} | {_count(item['inside68'], item['n'], item['interval68'])} | "
                    f"{_count(item['inside95'], item['n'], item['interval95'])} | {_count(item['stayed68'], item['n_path'])} | "
                    f"{_count(item['stayed95'], item['n_path'])} | {item['unscorable']} | "
                    f"{_count(explored['inside68'], explored['n'])} / {_count(explored['inside95'], explored['n'])} |"
                )
            lines.append("")
            if horizon == "4h":
                for lookback in vc.LOOKBACK_DAYS:
                    item = record["series"][horizon][lookback][state]
                    if not item["available"] or not item["by_origin_hour"]:
                        continue
                    lines += [f"### Эхэлсэн цагаар (UTC) · {LOOKBACK_WORDS[lookback]}", "",
                              "| Цаг | n | Хаалт 68% дотор | Хаалт 95% дотор |", "|---|---|---|---|"]
                    for hour, cell in item["by_origin_hour"].items():
                        lines.append(f"| {hour}:00 | {cell['n']} | {_count(cell['inside68'], cell['n'])} | "
                                     f"{_count(cell['inside95'], cell['n'])} |")
                    lines.append("")
    lines += [
        "Завсар: долоо хоногоор бүлэглэсэн бутстрап (2,000 давталт, 95%), 12-оос доош долоо хоногт тооцоогүй.",
        "",
        "Давтах:",
        "",
        f"    {command}",
        "",
    ]
    return "\n".join(lines)


# --- main --------------------------------------------------------------------------------------------------------------


def print_hashes(folder: Path = volcone_log.PREREG_DIR, stream=None) -> None:
    stream = stream or sys.stdout
    core_file = Path(vc.__file__)
    stream.write(f"# Code at freeze (informational, LF form): backend/app/core/volcone.py "
                 f"{volcone_log.lf_sha256(core_file)}\n")
    for ext in (".md", ".json"):
        name = volcone_log.PREREG_NAME + ext
        stream.write(f"{volcone_log.lf_sha256(folder / name)}  {name}\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0],
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", default="binance")
    parser.add_argument("--symbol", default="XAUUSDT")
    given = parser.add_mutually_exclusive_group()
    given.add_argument("--store", type=Path, help="the candle store (read-only; default data/volcone_candles.db)")
    given.add_argument("--csv", type=Path, nargs="+", help="candle-frame CSV files instead of the store")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="the record file the server reads")
    parser.add_argument("--report", type=Path, help="the report (default docs/reports/<today>-volcone-backtest.md)")
    parser.add_argument("--hashes", action="store_true", help="print the pre-registration's LF-form SHA-256 lines")
    args = parser.parse_args(argv)
    if args.hashes:
        print_hashes()
        return 0
    feed = (args.source, args.symbol)
    if args.csv:
        frame, stop = read_csv(args.csv)
        origin = "csv"
    else:
        frame, stop = read_store(args.store or DEFAULT_STORE, feed)
        origin = "store"
    now = int(time.time())
    record = build_record(frame, stop, feed=feed, origin=origin, generated_at=now)
    problem = vc.check_record(record, feed=feed, calendar=sessions.CALENDAR_LABEL)
    if problem is not None:
        raise SystemExit(f"the record would be refused ({problem}); nothing written")
    out = write_record(record, args.out)
    report_path = args.report or REPORT_DIR / f"{datetime.fromtimestamp(now, tz=timezone.utc):%Y-%m-%d}-volcone-backtest.md"
    command = "python -m backend.scripts.evaluate_volcone " + " ".join(argv if argv is not None else sys.argv[1:])
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(report(record, command.strip()), encoding="utf-8", newline="\n")
    print(f"record: {out}\nreport: {report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
