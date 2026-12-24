"""The registered back-test of the cone «Одоогийн хэлбэлзэл» (model version 3, core/volcone_now.py).

    python -m backend.scripts.evaluate_volcone_now [--file data/xauusd_daily_spot.csv]
           [--store data/volcone_candles.db | --csv FILE [FILE ...] | --no-transfer] [--source binance --symbol XAUUSDT]
           [--out data/volcone_now_record.json] [--report docs/reports/<today>-volcone-now-backtest.md]
    python -m backend.scripts.evaluate_volcone_now --hashes       (the lines of the owner's .sha256)
    python -m backend.scripts.evaluate_volcone_now --counts       (the origins by row numbers and dates, no price)

Three parts (docs/prereg/2026-12-24-volcone-v3-now.md, section 5):

- A, the walk on the registered daily file: four conditions, PASS or NOT PASSED. Once: there is no second walk.
- A2, the transfer test: the live rule at the forward log's origins on the feed's stored M15 candles, only for windows
  that ended before the freeze. Exploratory, never a verdict.
- T, the conversion between the feed's size and the file's: one number for one sentence of the page, never the band.

Refusals (exit code 2, nothing is written) come before any figure is computed: the pre-registration is not frozen, or
the text, the .json, the pinned code or the calendar is not the frozen one (backend/app/volcone_now_prereg.py); the file
is not the registered one; the candles cannot be read, end before the freeze, lie behind a part of the store that is not
filled yet, or hold no window that ended before the freeze (A2 and T are left out only with ``--no-transfer``); the row numbers and dates give another number of origins than registered; ``--out``
holds anything but a record of this back-test, or one of the same key with another time of the freeze.

The calculation runs in two separate processes (this PC has given random faults). The record is written only when both
agree in every single forecast and find version 2's published counts again. A stored walk is never replaced by another
one, and a repeat keeps the time at which it was worked out; under the same key A2 and T may be added once to a record
made without them, and never change afterwards.

``--hashes`` and ``--counts`` work before the freeze. The record is written whole or not at all; the server re-reads it
without a restart. Exit code 1: the record is in place, but the report could not be written. The prices never leave the
file: the record and the report hold counts, shares, dates and hashes.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import numpy as np

from backend.app import e1_prereg
from backend.app import volcone_daily_file as vf
from backend.app import volcone_now_prereg as pr
from backend.app.core import volcone as v1
from backend.app.core import volcone_daily as vd
from backend.app.core import volcone_now as vn
from backend.app.volcone_store import TARGET_DAYS
from backend.scripts import evaluate_volcone_daily as ev2
from backend.scripts.evaluate_volcone import DEFAULT_STORE, candles_sha256, write_record
from backend.scripts.evaluate_volcone_daily import (
    DEFAULT_FILE, RATE_FROM, REPORT_DIR, ROOT, Candles, Refused, _digest, _ended, _exit_words, _moment, _parsed, _stamp,
    _table, candles_of, data_part, registered_file,
)  # fmt: skip

DEFAULT_OUT = ROOT / "data" / "volcone_now_record.json"
REPORT_NAME = "volcone-now-backtest"
ONE_WALK = "--one-walk"  # how this script calls itself for each of the two calculations
WORKER = [sys.executable, "-m", "backend.scripts.evaluate_volcone_now"]
WALK_TIMEOUT = 3600  # seconds; one calculation takes about a minute
# Every file the figures rest on; the pre-registration pins the first three and the calendar, the record names them all.
CODE_FILES = (
    "backend/app/core/volcone_now.py", "backend/app/core/volcone_daily.py", "backend/app/core/volcone.py",
    "backend/app/core/sessions.py", "backend/app/core/candles.py", "backend/app/volcone_daily_file.py",
    "backend/app/volcone_daily_log.py", "backend/app/volcone_store.py", "backend/app/volcone_daily_service.py",
    "backend/app/volcone_now_service.py", "backend/app/volcone_daily_prereg.py", "backend/app/volcone_now_prereg.py",
    "backend/app/e1_prereg.py",
    "backend/scripts/evaluate_volcone.py", "backend/scripts/evaluate_volcone_daily.py",
    "backend/scripts/evaluate_volcone_now.py",
)  # fmt: skip
WALK_PARTS = ("walk", "recent", "verdict", "usual")  # what a repeat must find again
FEED_PARTS = ("candles", "transfer", "without_size", "conversion")  # what may be added once


# --- what must hold before anything is computed -----------------------------------------------------------------------


def frozen_key(now: float) -> tuple[str, float]:
    """(the key, the freeze in UTC seconds) of the frozen pre-registration, else Refused with the interlock's reason."""
    key, reason = pr.state(now=now)
    at = pr.frozen_at()
    if key is not None and at is not None:
        return key, at
    if reason == "frozen_later":  # local time written as UTC, for instance
        when = f" ({_moment(at)} UTC)" if at is not None else ""
        raise Refused(reason, f"the time of the freeze in {pr.NAME}.sha256{when} lies in the future")
    found = e1_prereg.check(pr.FOLDER, pr.NAME)
    if reason == "code_changed":
        words = "; ".join(pr.code_problems(found["json"]))
    elif found["ok"] and found["frozen_at"] is not None:  # it is whole now: another program held a file for a moment
        words = "a file of the pre-registration could not be read just then: run it again"
    else:
        words = found["message"] or f"{pr.NAME}.sha256 has no 'frozen <UTC time>' line that can be read"
    raise Refused(reason or "prereg_changed", words or "the interlock is closed")


def counted_origins(daily: vd.Daily) -> dict[str, int]:
    """What ``vn.EXPECTED`` names, from the row numbers and dates alone: no size is worked out. The origins of version
    2's two bands come from its own rule, asked with every price taken out."""
    first = vn.WINDOW + vn.MIN_SAMPLES
    rows = np.arange(first, len(daily) - 1)
    judged = rows[daily.day[rows] <= vn.JUDGED_UNTIL]
    ones, zeros = np.ones(len(daily)), np.zeros(len(daily))
    blank = vd.Daily(day=daily.day, high=ones, low=ones, close=ones, logc=zeros)
    older = {lookback: [r["as_of"] // vd.DAY for r in vd.walk(blank, horizon=vn.HORIZON, lookback=lookback)]
             for lookback in vd.LOOKBACK_DAYS}  # fmt: skip
    return {"first_row": first, "origins": len(rows), "judged": len(judged),
            **{lookback: int(np.isin(daily.day[judged], days).sum()) for lookback, days in older.items()},
            "late": int((judged >= first + vn.LATE_ROWS).sum())}  # fmt: skip


def stored_record(path: Path) -> dict[str, Any] | None:
    """The record that lies at ``path``, or None without one. Anything else there is never overwritten."""
    if not path.exists():
        return None
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
        key = body.get("prereg_sha256") if isinstance(body, dict) else None
        problem = vn.check_record(body, prereg=key) if isinstance(key, str) else "invalid_record"
    except (OSError, ValueError) as error:
        problem = type(error).__name__
    if problem is not None:
        raise Refused("not_this_record", f"{path} holds no record of this back-test ({problem}), and it is not "
                                         "overwritten: check --out, or move that file away yourself")  # fmt: skip
    return body


def refuse_short_candles(args: argparse.Namespace, candles: Candles, frozen_at: float, now: float) -> None:
    """A2 and T are worked out once. So never on candles that end before the freeze, nor on a store the server is still
    filling: with a part missing between two others, or backwards from its oldest day, before the source has said that
    it holds nothing older. The windows left out could not be added. Files given by ``--csv`` count as whole."""
    if candles.stop < int(frozen_at):
        raise Refused("candles_end_early", f"the candles end at {_moment(candles.stop)} UTC, before the freeze at "
                                           f"{_moment(frozen_at)} UTC: let the server run until its store has passed "
                                           "the freeze, or leave A2 and T out with --no-transfer")  # fmt: skip
    if args.csv:
        return
    of_feed, key = "source = ? AND source_symbol = ? AND timeframe = ?", (candles.source, candles.symbol, v1.BASE_TF)
    try:
        with closing(sqlite3.connect((args.store or DEFAULT_STORE).resolve().as_uri() + "?mode=ro", uri=True)) as db:
            older, start = db.execute(f"SELECT MAX(stop) FILTER (WHERE stop <= ?), MIN(start) FROM verified WHERE {of_feed}",
                                      (int(candles.frame["time"].iloc[0]), *key)).fetchone()  # fmt: skip
            whole = db.execute(f"SELECT 1 FROM meta WHERE {of_feed} AND key = 'exhausted_before'", key).fetchone()
    except (OSError, sqlite3.Error) as error:
        raise Refused("no_candles", f"the candle store cannot be read ({error}): run it again") from error
    if older is not None:
        raise Refused("candles_hole", f"the store has a part that is not filled yet, from {_moment(older)} UTC on: let "
                                      "the server fill it, or leave A2 and T out with --no-transfer")  # fmt: skip
    if whole is None and start >= now - TARGET_DAYS * vd.DAY:
        raise Refused("candles_hole", f"the store is still being filled backwards, it begins at {_moment(start)} UTC: let "
                                      "the server fill it, or leave A2 and T out with --no-transfer")  # fmt: skip


# --- the calculation (each of the two processes does all of it) -------------------------------------------------------


def feed_sizes(candles: Candles, frozen_at: float) -> dict[int, dict[str, Any]]:
    """T0 -> the feed's size at 04:00 UTC of every trading day from the first candle to the freeze, or why there is
    none. The first candle stands for the start of the verified range: before it there is no price to find."""
    start = int(candles.frame["time"].iloc[0])
    days = (day for day in range(start // vd.DAY, int(frozen_at) // vd.DAY + 1) if vd.is_trading_day(day))
    times = (day * vd.DAY + vd.ORIGIN_SECOND for day in days)
    return {t: vn.feed_size(candles.frame, start, candles.stop, t)
            for t in times if start + v1.BASE_SECONDS <= t <= candles.stop and t < frozen_at}  # fmt: skip


def transfer_rows(
    daily: vd.Daily, candles: Candles, sizes: Mapping[int, Mapping[str, Any]], frozen_at: float
) -> tuple[list[dict[str, Any]], int]:
    """(test A2's rows, the origins among them that had no size and so are no row). The live rule at the forward log's
    origins from the first one with a size on, settled as version 2's transfer test does: only windows that ended before
    the freeze, and a missing anchor candle is an unscorable row."""
    frame = candles.frame
    opened = frame["time"].to_numpy(dtype=np.int64)
    rows: list[dict[str, Any]] = []
    started, without = False, 0
    for t, sized in sizes.items():
        end = vd.end_time(t, 1)
        started = started or (sized["available"] and vd.is_origin(vn.HORIZON, t))
        if not started or not _ended(end, candles, frozen_at):
            continue
        if sized["reason"] == "no_candle":
            rows.append({"as_of": t, "status": "unscorable", "reason": "no_candles"})
            continue
        if not sized["available"]:
            without += 1
            continue
        model = vn.cone(daily, as_of=t, anchor=sized["price"], shaped=vn.shape(daily, t), sized=sized)
        if model["available"]:
            a, b = np.searchsorted(opened, [t - v1.BASE_SECONDS, end])
            path = v1.prepare(frame.iloc[a:b], until=end)
            verdict = vd.settle(path, as_of=t, end=end, edges=model["end"], verified_until=candles.stop)
            rows.append({"as_of": t, "edges": model["end"], **verdict})
    return rows, without


def work_out(key: str, frozen_at: float, file: vf.DailyFile, candles: Candles | None) -> dict[str, Any]:
    """The three parts. ``rows_sha256`` is over every single forecast (its edges and its outcome) and every size of the
    feed, so two runs that agree in it agree in more than the counts."""
    label = transfer = conversion = None
    sizes: dict[int, dict[str, Any]] = {}
    rows, without = [], 0
    if candles is not None:
        sizes = feed_sizes(candles, frozen_at)
        rows, without = transfer_rows(file.daily, candles, sizes, frozen_at)
        if not rows:  # asked for and empty: before the walk, and never a record that says A2 and T are done
            raise Refused("no_windows", f"the candles hold no window with {vn.WINDOW + 1} day prices before it that "
                                        "ended before the freeze; --no-transfer leaves A2 and T out")  # fmt: skip
        label = {"source": candles.source, "symbol": candles.symbol, "timeframe": v1.BASE_TF,
                 "from": int(candles.frame["time"].iloc[0]), "until": candles.stop, "candles": len(candles.frame),
                 "candles_sha256": candles_sha256(candles.frame)}  # fmt: skip
        transfer = vd.tally(rows, block="week")
        conversion = vn.conversion(file.daily, {t: s["value"] for t, s in sizes.items() if s["available"]})
    figures, detail = vn.evaluate(file.daily)
    return {"prereg_sha256": key, "frozen_at": int(frozen_at), "data": data_part(file), **figures, "candles": label,
            "transfer": transfer, "without_size": without, "conversion": conversion,
            "rows_sha256": {"walk": _digest(detail), "transfer": _digest(rows), "sizes": _digest(sizes)}}  # fmt: skip


# --- twice, in two processes ------------------------------------------------------------------------------------------


def run_walk(given: Sequence[str]) -> dict[str, Any]:
    """One calculation in a process of its own. A refusal of that process is passed on; a crash is a refusal too."""
    try:
        done = subprocess.run([*WORKER, ONE_WALK, *given], cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=WALK_TIMEOUT)  # fmt: skip
    except subprocess.TimeoutExpired as error:
        raise Refused("walk_crashed", f"one of the two calculations gave no answer in {WALK_TIMEOUT} s") from error
    try:
        answer = json.loads(done.stdout)
    except ValueError:
        answer = None
    if isinstance(answer, dict) and done.returncode == 2 and "refused" in answer:
        raise Refused(*answer["refused"])
    if isinstance(answer, dict) and done.returncode == 0:
        return answer
    said = done.stderr.decode("utf-8", errors="replace").strip().splitlines()
    raise Refused("walk_crashed", f"one of the two calculations ended with {_exit_words(done.returncode)} and no result"
                                  + (f" ({said[-1]})" if said else "") + "; run it again")  # fmt: skip


def differing(one: Mapping[str, Any], two: Mapping[str, Any]) -> list[str]:
    """The names of the parts in which two answers differ (never a figure)."""
    return sorted(name for name in {*one, *two} if one.get(name) != two.get(name))


def build_record(answer: Mapping[str, Any], generated_at: int) -> dict[str, Any]:
    return {
        "kind": vn.RECORD_KIND, "version": vn.RECORD_VERSION, "model": vn.MODEL_NAME, "model_version": vn.MODEL_VERSION,
        "prereg_sha256": answer["prereg_sha256"], "frozen_at": answer["frozen_at"], "generated_at": int(generated_at),
        "code": {name: e1_prereg.lf_sha256(ROOT / name) for name in CODE_FILES},
        **{part: answer[part] for part in ("data", *WALK_PARTS, "older", *FEED_PARTS)},
    }  # fmt: skip


def measured(record: Mapping[str, Any]) -> bool:
    """Whether A2 and T were worked out for a record."""
    return any(record.get(part) is not None for part in ("candles", "transfer", "conversion"))


def refuse_another(stored: Mapping[str, Any], record: Mapping[str, Any], out: Path) -> None:
    """Refused when a stored record would be changed. The walk is one fixed calculation, whatever key the record
    carries; A2 and T end at the freeze, so they are held to the stored ones under the same key only."""
    if differing({part: stored.get(part) for part in WALK_PARTS}, {part: record[part] for part in WALK_PARTS}):
        raise Refused("another_walk", f"{out} holds another result of the same fixed calculation, and it is not "
                                      "overwritten: run it again, and if it stays different something has "
                                      "changed")  # fmt: skip
    if stored["prereg_sha256"] == record["prereg_sha256"] and measured(stored):
        names = differing({part: stored.get(part) for part in FEED_PARTS}, {part: record[part] for part in FEED_PARTS})
        if names:
            raise Refused("another_transfer", f"{out} holds another transfer test or conversion ({', '.join(names)}); "
                                              "they are worked out once and not overwritten: give the same candles "
                                              "again")  # fmt: skip


# --- the report -------------------------------------------------------------------------------------------------------

FAILED_WORDS = {  # the words of the page
    "average": "бүх өдрийн дундаж хувь тогтоосон хязгаарт байгаа нь батлагдаагүй",
    "sizes": "хөдөлгөөн бага, дунд, их үеийн аль нэгд хувь нь хязгаараас гарсан",
    "years": "хангалттай олон жилд хувь нь хязгаарт байгаагүй",
    "rivals": "өмнөх хүрээнүүдээс, эсвэл хуучирсан хэмжээтэй өөрөөсөө илүү нь батлагдаагүй",
}
SIZE_WORDS = {"small": "Бага", "middle": "Дунд", "large": "Их"}
RIVAL_WORDS = {"all": "Загвар 2, бүх түүх", "10y": "Загвар 2, сүүлийн 10 жил",
               "late": f"Энэ хүрээ өөрөө, {vn.LATE_ROWS} өдрийн өмнөх хэмжээтэй"}  # fmt: skip
SIDE_WORDS = {"narrow": "хэт нарийн", "wide": "хэт өргөн"}
YES = {True: "тийм", False: "үгүй"}


def _exact(value: float, limits: Sequence[float] = (), *, scale: int = 100, digits: int = 1) -> str:
    """Rounded, with more digits where it would be rounded onto a limit that it does not equal (57.98, not 58.0): the
    figure would contradict the verdict beside it."""

    def shown(x: float) -> str:
        return f"{scale * x:.{digits}f}"

    while digits < 6 and any(value != limit and shown(value) == shown(limit) for limit in limits):
        digits += 1
    return shown(value)


def _hit(count: int, n: int, limits: Sequence[float] = ()) -> str:
    """A count and its share; below RATE_FROM cases a share says nothing."""
    return f"{count:,}" + (f" ({_exact(count / n, limits)}%)" if n >= RATE_FROM else "")


def _both(part: Mapping[str, Any], stem: str = "inside", n: str = "n") -> list[str]:
    return [_hit(part[stem + band], part[n], vn.PART_LIMITS[band] if stem == "inside" else ()) for band in vd.BANDS]


def _span(limits: Sequence[float]) -> str:
    return f"{100 * limits[0]:g}–{100 * limits[1]:g}%"


def _days(part: Mapping[str, Any]) -> str:
    return f"{vf.iso(part['since'] // vd.DAY)} – {vf.iso(part['last'] // vd.DAY)}"


def _summary(record: Mapping[str, Any]) -> str:
    """The first paragraph: the verdict, what failed, and the bad figures of 2026 and of the feed (no part of it)."""
    failed = record["verdict"]["failed"]
    if failed:
        words = ["**Шаардлага хангаагүй: одоогийн хэлбэлзлийг дагадаг хүрээний түүхэн шалгалтын дөрвөн нөхцөлийн "
                 f"{len(failed)} нь "
                 "биелсэнгүй.**", f"Биелээгүй нь: {'; '.join(FAILED_WORDS[name] for name in failed)}.",
                 "Тиймээс энэ хүрээг харуулахгүй, тоог нь өөрчилж дахин шалгахгүй."]  # fmt: skip
    else:
        words = ["**Шаардлага хангасан: одоогийн хэлбэлзлийг дагадаг хүрээний түүхэн шалгалтын дөрвөн нөхцөл бүгд "
                 "биелсэн.**"]
    for where, part in (("2026 онд", record["recent"]), ("серверийн эх үүсвэрийн үнээр шалгахад", record["transfer"])):
        side = vn.off_side(part) if part is not None else None
        if side is not None:
            inside68, inside95 = _both(part)
            words.append(f"Анхаар: {where} {part['n']:,} хаалтаас 68%-ийн хүрээнд {inside68}, 95%-ийн хүрээнд "
                         f"{inside95} нь багтсан: хүрээ {SIDE_WORDS[side]} байсан.")  # fmt: skip
    return " ".join(words)


def _average(walk: Mapping[str, Any]) -> list[str]:
    rows = []
    for band, limits in vn.AVERAGE_LIMITS.items():
        lo, hi = walk["interval" + band]
        rows.append([f"{band}%", f"{walk['n']:,}", _hit(walk["inside" + band], walk["n"]),
                     f"{_exact(lo, limits)}–{_exact(hi, limits)}%", _span(limits),
                     YES[limits[0] <= lo and hi <= limits[1]]])  # fmt: skip
    return [
        "Хязгаар: багтсан хувийн 95% завсар бүхэлдээ тогтоосон хязгаарт байх. «95% завсар» нь хувийг хэр итгэлтэй "
        f"мэдэж байгааг харуулна: жилүүдийг бүхэлд нь санамсаргүй дахин сугалж ({vn.BOOT_DRAWS:,} удаа) гаргасан.",
        "",
        *_table(("Хүрээ", "Өдөр", "Хаалт дотор", "95% завсар", "Хязгаар", "Хязгаарт байсан уу"), rows),
    ]  # fmt: skip


def _sizes(walk: Mapping[str, Any]) -> list[str]:
    rows = []
    for name, part in walk["sizes"].items():
        judged = "шүүгээгүй"
        if part["n"] >= vn.MIN_THIRD:
            judged = YES[all(vn._within(part["inside" + b], part["n"], vn.PART_LIMITS[b]) for b in vd.BANDS)]
        rows.append([SIZE_WORDS[name], f"{part['n']:,}", *_both(part), judged])
    return [
        "Өдөр бүрийг тэр үеийн хөдөлгөөн нь өмнөх бүх өдрийнхтэй харьцуулахад бага, дунд, их байснаар нь гурав "
        f"хуваасан. Хязгаар: хэсэг бүрт 68%-ийн хүрээнд хаалтын {_span(vn.PART_LIMITS['68'])}, 95%-ийн хүрээнд дор "
        f"хаяж {100 * vn.PART_LIMITS['95'][0]:g}% нь багтах. {vn.MIN_THIRD}-аас цөөн өдөртэй хэсгийг шүүхгүй.",
        "",
        *_table(("Хөдөлгөөн", "Өдөр", "68% дотор", "95% дотор", "Хязгаарт байсан уу"), rows),
    ]


def _years(walk: Mapping[str, Any]) -> list[str]:
    held, enough = vn.years_held(walk["by_year"])
    share = f" ({_exact(held / enough, (vn.YEARS_SHARE,))}%)" if enough else ""
    return [
        f"Хязгаар: {vn.MIN_YEAR} ба түүнээс олон өдөртэй жилүүдийн дор хаяж {100 * vn.YEARS_SHARE:g}%-д 68%-ийн "
        f"хүрээнд хаалтын {_span(vn.PART_LIMITS['68'])} нь багтах. Ийм {enough} жилийн {held} нь{share} хязгаарт "
        "байсан. Жил бүрийн тоо доор бий.",
        "",
    ]


def _rivals(walk: Mapping[str, Any]) -> list[str]:
    rows = []
    for name, rival in walk["rivals"].items():
        ratio, lo, hi = (_exact(x, (1.0,), scale=1, digits=3) for x in (rival["ratio"], *rival["interval"]))
        rows.append([RIVAL_WORDS[name], f"{rival['n']:,}", ratio, f"{lo}–{hi}", YES[rival["interval"][1] < 1]])
    return [
        "Хоёр хүрээг ижил өдрүүд дээр нэг оноогоор харьцуулсан. Оноо нь хүрээний өргөн, гадуур гарсан хаалт хоёрыг "
        "хамт тоолдог тул зүгээр л өргөн хүрээ хожихгүй. Оноо бага байх тусам сайн: харьцаа 1-ээс бага бол энэ хүрээ "
        "илүү гарсан. Хязгаар: гурван харьцаа бүрийн 95% завсар бүхэлдээ 1-ээс доогуур байх.",
        "",
        *_table(("Юутай харьцуулсан", "Өдөр", "Онооны харьцаа", "95% завсар", "Завсар 1-ээс доогуур уу"), rows),
    ]


def _conditions(record: Mapping[str, Any]) -> list[str]:
    walk = record["walk"]
    parts = {"average": ("Бүх өдрийн дунджаар", _average), "sizes": ("Хөдөлгөөн бага, дунд, их үед", _sizes),
             "years": ("Жил жилээр", _years), "rivals": ("Өөр хүрээтэй харьцуулахад", _rivals)}  # fmt: skip
    lines = [
        "## Дөрвөн нөхцөл",
        "",
        f"Дүгнэлт {walk['n']:,} өдрөөс ({walk['blocks']} жил, {_days(walk)}) гарсан. Хязгааруудыг шалгалтаас өмнө "
        "бүртгэсэн. Дөрвүүлээ биелж байж шаардлага хангана.",
        "",
    ]  # fmt: skip
    for number, name in enumerate(vn.CONDITIONS, start=1):
        title, part = parts[name]
        held = "биелээгүй" if name in record["verdict"]["failed"] else "биелсэн"
        lines += [f"### {number}. {title}: {held}", "", *part(walk)]
    return lines


def _by_year(walk: Mapping[str, Any]) -> list[str]:
    rows = []
    for year, part in walk["by_year"].items():
        judged = "шүүгээгүй"
        if part["n"] >= vn.MIN_YEAR:
            judged = YES[vn._within(part["inside68"], part["n"], vn.PART_LIMITS["68"])]
        rows.append([year, f"{part['n']:,}", *_both(part), judged])
    return [
        "## Жил бүрээр",
        "",
        "Ганц жилийн тоо дүгнэлт биш. Жилийг хүрээ эхэлсэн өдрөөр тоолов.",
        "",
        *_table(("Жил", "Өдөр", "68% дотор", "95% дотор", "68% нь хязгаарт байсан уу"), rows),
    ]


def _recent(recent: Mapping[str, Any]) -> list[str]:
    return [
        "## 2026 он (дүгнэлтэд ороогүй)",
        "",
        "Энэ хүрээг 2026 оны үнийг харсны дараа зохиосон. Тиймээс 2026 оны тоо сайн ч, муу ч байсан дүгнэлтийг "
        "өөрчлөхгүй.",
        "",
        *_table(("Эхэлсэн өдрүүд", "Өдөр", "68% дотор", "95% дотор"),
                [[_days(recent), f"{recent['n']:,}", *_both(recent)]]),
    ]


def _feed(record: Mapping[str, Any]) -> list[str]:
    label, moved, t = record["candles"], record["transfer"], record["conversion"]
    if not measured(record):
        return ["## Серверийн эх үүсвэр дээр шалгасан нь (туршилтын, дүгнэлтгүй)", "", "Энэ удаа хийгээгүй.", ""]
    intervals = ["—" if pair is None or moved["n"] < RATE_FROM else f"{_exact(pair[0])}–{_exact(pair[1])}%"
                 for pair in (moved["interval68"], moved["interval95"])]  # fmt: skip
    inside68, inside95 = _both(moved)
    if t["value"] is None:
        words = (f"Харьцуулах өдөр {t['pairs']:,} буюу {vn.MIN_PAIRS}-аас цөөн тул тоо гаргаагүй. Тиймээс хуудсанд "
                 "одоогийн хөдөлгөөнийг ердийнхтэй харьцуулсан өгүүлбэр гарахгүй.")  # fmt: skip
    else:
        words = (f"{t['pairs']:,} өдөр бүрд эх үүсвэрийн дундаж хөдөлгөөнийг файлынхад хуваасан: яг дунд нь гарсан "
                 f"тоо (медиан) {t['value']:.3f}. Энэ тоогоор хуудсанд одоогийн хөдөлгөөнийг ердийнхтэй "
                 "харьцуулна.")  # fmt: skip
    return [
        f"## {label['source']} {label['symbol']} дээр шалгасан нь (туршилтын, дүгнэлтгүй)",
        "",
        f"Картын дүрмээр шалгав: харьцааг өдрийн файлаас, дундаж хөдөлгөөнийг эх үүсвэрийн сүүлийн {vn.WINDOW + 1} "
        "өдрийн 04:00 UTC-ийн үнээс авч, дараагийн арилжааны өдрийн 04:00 UTC-ийн хаалтаар тоолсон. "
        f"{label['timeframe']} лаа, {_stamp(label['from'])} – {_stamp(label['until'])} UTC. Зөвхөн урьдчилсан бүртгэл "
        "батлагдахаас өмнө дууссан үе орсон.",
        "",
        *_table(("Шалгасан өдөр", "68% дотор", "95% завсар", "95% дотор", "95% завсар", "Үнэлэх боломжгүй",
                 "Өргөнийг тооцоогүй"),
                [[f"{moved['n']:,}", inside68, intervals[0], inside95, intervals[1], f"{moved['unscorable']:,}",
                  f"{record['without_size']:,}"]]),
        "Энд завсрыг долоо хоногоор бүлэглэж гаргасан. «Үнэлэх боломжгүй»: эхлэл эсвэл төгсгөлийн лаа дутуу. "
        "«Өргөнийг тооцоогүй»: өмнөх өдрүүдийн үнэ дутуу эсвэл буруу байж магадгүй тул хүрээ гараагүй өдөр. Эдгээр "
        "тоо дүгнэлтийг өөрчлөхгүй.",
        "",
        "## Эх үүсвэрийн хөдөлгөөнийг файлынхтай харьцуулсан тоо (дүгнэлтгүй)",
        "",
        f"{words} Хүрээ энэ тоог хэрэглэдэггүй.",
        "",
    ]  # fmt: skip


def _stayed(record: Mapping[str, Any]) -> list[str]:
    walk, years = record["walk"], list(record["walk"]["by_year"])
    parts = [(f"Түүхэн шалгалт ({years[0]}–{years[-1]} он)", walk), ("2026 он", record["recent"])]
    if record["transfer"] is not None:
        parts.append(("Серверийн эх үүсвэр", record["transfer"]))
    rows = []
    for name, part in parts:
        closed, stayed = _both(part), _both(part, "stayed", "n_path")
        rows.append([name, closed[0], stayed[0], closed[1], stayed[1], f"{part['n_path']:,}"])
    return [
        "## Ханш бүх хугацаанд дотор байсан уу?",
        "",
        "Дүгнэлт зөвхөн дараагийн өдрийн хаалтыг хардаг. Энд ханш тэр хооронд хүрээний хоёр захаас нэг ч удаа "
        "гараагүй өдрийг хажууд нь тоолов. Ханш дундуур нь гараад буцаж орж болдог тул энэ тоо үргэлж цөөн буюу "
        "тэнцүү. Дээд, доод үнэ нь дутуу эсвэл ижил өдрийг энд тоолоогүй.",
        "",
        *_table(("Хаана", "Хаалт 68% дотор", "Бүх хугацаанд 68% дотор", "Хаалт 95% дотор", "Бүх хугацаанд 95% дотор",
                 "Бүх хугацаанд нь тоолсон өдөр"), rows),
    ]  # fmt: skip


def _unseen() -> list[str]:
    """What a PASS does not show (the pre-registration, section 7) and the known limits (section 10)."""
    return [
        "## Шаардлага хангасан ч юуг харуулахгүй вэ?",
        "",
        "- Шаардлага хангах нь гурван сарын өмнөх хэмжээг хэрэглэсэн хүрээнээс илүү гэсэн үг. Одоогийн хөдөлгөөнийг "
        "хангалттай хурдан, бүрэн дагадаг гэсэн үг биш.",
        "- Өргөн нь 5%-иар зөрсөн хүрээг энэ шалгалт бараг ялгахгүй. 20 өдөр хоцордог, эсвэл өөрчлөлтийн зөвхөн талыг "
        "дагадаг хүрээ ч зохиомол өгөгдөл дээр олонтаа тэнцсэн.",
        "- Алтны ханшийн түүх олон нийтэд мэдэгдсэн, загвар 2-ын жил бүрийн дүнг ч урьд нь харсан. Тиймээс энэ нь "
        "түүхийг огт мэдэхгүйгээр хийсэн шалгалт биш. Урьд нь байгаагүй өгөгдөл дээр зөвхөн шууд бүртгэл шалгана, тэр "
        "нь шаардлага хангасан үед л бичигдэнэ.",
        "",
        "## Мэдэгдэж байгаа хязгаар",
        "",
        "- Хүрээ хөдөлгөөнийг дагадаг, урьдчилж мэддэггүй. Зохиомол өгөгдөл дээр хөдөлгөөн нэг шөнийн дотор "
        "хоёр дахин ихсээд тэр хэвээр үлдэхэд 68%-ийн хүрээнд эхний өдөр хаалтын 40%, арван өдрийн дараа 54%, хорин өдрийн дараа 61% нь багтсан; "
        "95%-ийн хүрээнд 75%, 88%, 92% нь.",
        "- Хөдөлгөөн хоёр дахин багасахад хүрээ удаан хугацаанд хэтэрхий өргөн хэвээр байна.",
        "- Ердийнхөөс арав дахин том ганц өдөр хүрээг маргааш нь 1.5 дахин, арван өдрийн дараа ч 1.3 дахин өргөн "
        "болгоно, үргэлжлэл нь гараагүй байсан ч.",
        "- Хөдөлгөөн бага үед хүрээ арай нарийн, их үед арай өргөн байх хандлагатай.",
        "- Өргөнийг өдөрт нэг удаа тооцдог тул нэг арилжааны өдөр хүртэл, ням гарагийн орой баасан гарагийнх хүртэл "
        "хуучирсан байна.",
        "- Харьцаа нь spot алтны түүхээс, одоогийн дундаж хөдөлгөөн нь серверийн эх үүсвэрээс гардаг. Хоёр зах зээл "
        "яг адилхан хөдөлдөггүй: таарч байгаа эсэхийг түүхэн шалгалт хэлж чадахгүй.",
        "- Өдрийн файлын хаалтын цагийг эх сурвалж нь бичдэггүй. Арилжааны өдрийн хуваарь CME-ийнх, MOT "
        "Capital-ынхаар шалгаагүй.",
        "",
    ]


def report(record: Mapping[str, Any], command: str) -> str:
    """The report in plain Mongolian words. Counts, shares, dates and hashes only: never a price of the file."""
    data, label = record["data"], record["candles"]
    lines = [
        f"# Хэлбэлзлийн хүрээ · Одоогийн хэлбэлзэл: түүхэн шалгалт (загвар {record['model_version']})",
        "",
        _summary(record),
        "",
        f"Түүхэн шалгалтыг тооцсон: {_stamp(record['generated_at'])} UTC. Урьдчилсан бүртгэл: `docs/prereg/{pr.FILE}`, баталсан "
        f"{_stamp(record['frozen_at'])} UTC.",
        f"Түүх: Investing.com, XAU/USD spot, өдрийн хаалт, {data['first_date']} – {data['last_date']}, "
        f"{data['used_rows']:,} өдөр.",
        "",
        "## Энэ юу вэ?",
        "",
        "Энэ хүрээ алтны ханш 1 арилжааны өдрийн дараа ихэвчлэн хаана хаагддагийг, ойрын өдрүүдийн хөдөлгөөн хэр том "
        "байгааг тооцож харуулна. Хүрээ зөв бол 68%-ийн хүрээнд 100 хаалтын 68 орчим нь, 95%-ийн хүрээнд 95 орчим нь "
        "багтах ёстой. Үүнийг түүх дээр ингэж шалгав:",
        "",
        "1. Өнгөрсөн өдөр бүр дээр зогсоод, зөвхөн тэр өдөр хүртэлх хаалтаас хүрээг тооцсон. Тэр өдрийг хүртэл алт "
        "дараагийн өдөр нь тухайн үеийнхээ дундаж хөдөлгөөнөөс хэд дахин хол хаагдаж байсныг тоолж, тэр харьцааг "
        f"сүүлийн {vn.WINDOW} өдрийн дундаж хөдөлгөөнөөр үржүүлсэн.",
        "2. Дараагийн өдрийн хаалт хүрээнд багтсан эсэхийг тоолсон.",
        "3. Бүх тооцоог хоёр тусдаа процессоор хоёр удаа хийж, хоёулаа яг ижил гарсан, загвар 2-ын өмнө нийтэлсэн тоо "
        "ч дахин яг гарсан тул бичсэн.",
        "",
        "Хүрээ нь зорилт биш, дохио биш, зөвлөгөө биш, SL, TP тавих түвшин ч биш. Аль тал руу явахыг хэлэхгүй. "
        "Өнгөрсөнд ямар байсныг хэлнэ, ирээдүйд мөн тийм байна гэсэн амлалт биш.",
        "",
        *_conditions(record),
        *_by_year(record["walk"]),
        *_recent(record["recent"]),
        *_feed(record),
        *_stayed(record),
        *_unseen(),
        "## Шалгах, давтах",
        "",
        "Энэ бол нэг л удаагийн тогтсон тооцоо: ижил файл, ижил код ижил дүн өгнө. Өөр дүн гарвал програм хуучин "
        "бүртгэлийг дарж бичихгүй. Шинэ татсан файл дээр, өөр тоогоор дахин хийхгүй.",
        "",
        f"- Файлын SHA-256: `{data['sha256']}`",
        f"- Урьдчилсан бүртгэлийн түлхүүр: `{record['prereg_sha256']}`",
        *([f"- Лааны SHA-256 ({label['candles']:,} лаа): `{label['candles_sha256']}`"] if label else []),
        *(f"- `{name}` (LF): `{found}`" for name, found in record["code"].items()),
        "",
        f"    {command}",
        "",
    ]  # fmt: skip
    return "\n".join(lines)


def shown_command(args: argparse.Namespace, out: Path, report_path: Path) -> str:
    """The command for the report, by version 2's rule for paths (no folder of this PC), under this script's name."""
    return ev2.shown_command(args, out, report_path).replace("evaluate_volcone_daily", "evaluate_volcone_now", 1)


# --- before the freeze: the hash lines and the counts -----------------------------------------------------------------


def print_hashes(now: float) -> None:
    """The lines of the .sha256 the owner writes. Refused when the .json does not describe the code: that freeze would
    never open the interlock. The time of the freeze stays a comment: without it the interlock is closed."""
    folder = pr.FOLDER
    names = [pr.FILE, pr.NAME + ".json", *sorted(p.name for p in folder.glob(pr.NAME + ".addendum*") if p.is_file())]
    try:
        lines = [f"{e1_prereg.lf_sha256(folder / name)}  {name}" for name in names]
        problems = pr.code_problems(json.loads((folder / (pr.NAME + ".json")).read_text(encoding="utf-8-sig")))
    except (OSError, ValueError) as error:
        raise Refused("prereg_unreadable", f"the pre-registration cannot be read ({type(error).__name__})") from error
    if problems:
        raise Refused("code_changed", "the .json does not describe this code, so a freeze now would open nothing: "
                                      + "; ".join(problems))  # fmt: skip
    print("# SHA-256 per file, LF form (evaluate_volcone_now --hashes); frozen on the owner's approval.")
    print("\n".join(lines))
    print("# The owner's freeze is one more line without the '#', with the UTC time of his approval. Now it would be:")
    print(f"# frozen {_moment(now)} UTC")


def print_counts(path: Path, now: float) -> None:
    """How many origins the walk has on a daily file (the pre-registration, section 5). No price is printed."""
    try:
        file = _parsed(vf.read_bytes(path), now)
    except OSError as error:
        raise Refused("no_file", f"the daily file cannot be read ({type(error).__name__}): {path}") from error
    facts, counted, registered = file.facts(), counted_origins(file.daily), file.sha256 == vd.REGISTERED_SHA256
    print(f"sha256: {file.sha256} ({'the registered file' if registered else 'NOT the registered file'})")
    print(f"used: {facts['used_rows']:,}, {facts['first_date']} to {facts['last_date']}")
    for name, count in counted.items():
        print(f"{name}: {count:,}" + (f" (registered: {vn.EXPECTED[name]:,})" if registered else ""))
    if registered and counted != vn.EXPECTED:
        raise Refused("other_origins", "the registered file does not give the registered numbers of origins")


# --- main -------------------------------------------------------------------------------------------------------------


def one_walk(args: argparse.Namespace, now: float) -> int:
    """One of the two processes: checks everything itself, prints its answer as JSON and writes nothing."""
    try:
        key, frozen_at = frozen_key(now)
        file = registered_file(args.file, now)
        candles = candles_of(args, frozen_at)
        print(json.dumps(work_out(key, frozen_at, file, candles), allow_nan=False))
        return 0
    except Refused as refused:
        print(json.dumps({"refused": [refused.code, refused.message]}))
        return 2


def run(args: argparse.Namespace, now: float) -> int:
    """The whole back-test; Refused when nothing was written."""
    key, frozen_at = frozen_key(now)
    out = args.out
    today = datetime.fromtimestamp(now, tz=timezone.utc)
    report_path = args.report or REPORT_DIR / f"{today:%Y-%m-%d}-{REPORT_NAME}.md"
    for path in (out, report_path):
        if not path.resolve().parent.is_dir():
            raise Refused("no_folder", f"there is no folder {path.resolve().parent}")
    if report_path.suffix != ".md":  # it is written over whatever is there, so never over a data file
        raise Refused("not_a_report_name", f"{report_path} does not end in .md")
    file = registered_file(args.file, now)
    stored = stored_record(out)
    if stored is not None and stored["prereg_sha256"] == key and stored.get("frozen_at") != int(frozen_at):
        # The key is over the text and the .json only, so an edited line would move the end of A2 and T unseen.
        was = stored.get("frozen_at")
        was = f"{_moment(was)} UTC" if isinstance(was, int) else was
        raise Refused("other_freeze", f"{out} was made with the freeze at {was}, {pr.NAME}.sha256 now says "
                                      f"{_moment(frozen_at)} UTC: put the line back, or move that record away "
                                      "yourself")  # fmt: skip
    candles = candles_of(args, frozen_at)
    if candles is not None:
        refuse_short_candles(args, candles, frozen_at, now)
    counted = counted_origins(file.daily)
    if counted != vn.EXPECTED:
        raise Refused("other_origins", f"the row numbers and dates give the origins {counted}, registered are "
                                       f"{vn.EXPECTED}")  # fmt: skip

    given = ["--file", str(args.file.resolve()), "--source", args.source, "--symbol", args.symbol]
    if candles is None:
        given += ["--no-transfer"]
    elif args.csv:
        given += ["--csv", *(str(path.resolve()) for path in args.csv)]
    else:
        given += ["--store", str((args.store or DEFAULT_STORE).resolve())]
    answers = []
    for number in (1, 2):
        print(f"calculation {number} of 2, in a process of its own", flush=True)
        answers.append(run_walk(given))
    names = differing(*answers)
    if names:
        raise Refused("walks_differ", f"the two calculations do not agree ({', '.join(names)}): run it again")
    answer = answers[0]
    checked = (answer["prereg_sha256"], answer["frozen_at"], answer["data"])
    if checked != (key, int(frozen_at), data_part(file)) or frozen_key(now) != (key, frozen_at):
        raise Refused("changed_meanwhile", "the pre-registration or the file is not what it was at the start: run it "
                                           "again")  # fmt: skip
    if answer["older"] != vn.OLDER_COUNTS:
        raise Refused("older_differs", "version 2's bands, worked out again on this file, do not give its published "
                                       "counts, so this walk is not to be trusted either: something has "
                                       "changed")  # fmt: skip
    made = stored.get("generated_at") if stored is not None and stored["prereg_sha256"] == key else None
    if type(made) is not int or not int(frozen_at) <= made <= now:
        made = now  # else the same walk again: it keeps the time it was worked out at
    record = build_record(answer, made)
    problem = vn.check_record(record, prereg=key)
    if problem is not None:
        raise Refused(problem, "the server would not take this record")
    if stored is not None:
        refuse_another(stored, record, out)
    try:
        write_record(record, out)
    except OSError as error:
        raise Refused("write_failed", f"the record could not be written ({error.strerror or error}): {out}") from error
    print(f"record: {out}")
    try:
        report_path.write_text(report(record, shown_command(args, out, report_path)), encoding="utf-8", newline="\n")
    except OSError as error:
        print(f"The record is in place, but the report could not be written ({error.strerror or error}): "
              f"{report_path}\nRun it again: the walk will be the same.")  # fmt: skip
        return 1
    print(f"report: {report_path}")
    return 0


def main(argv: list[str] | None = None, *, now: Callable[[], float] = time.time) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--file", type=Path, default=DEFAULT_FILE,
                        help="the registered daily file (default: %(default)s)")  # fmt: skip
    given = parser.add_mutually_exclusive_group()
    given.add_argument("--store", type=Path,
                       help=f"the server's candle store, opened read-only (default: {DEFAULT_STORE})")  # fmt: skip
    given.add_argument("--csv", type=Path, nargs="+", help="candle-frame CSV files instead of the store")
    given.add_argument("--no-transfer", action="store_true", help="leave the transfer test A2 and the conversion T out")
    parser.add_argument("--source", default="binance", help="whose candles they are (default: %(default)s)")
    parser.add_argument("--symbol", default="XAUUSDT", help="(default: %(default)s)")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT,
                        help="the record the server reads (default: %(default)s)")  # fmt: skip
    parser.add_argument("--report", type=Path, help=f"the report (default: docs/reports/<today>-{REPORT_NAME}.md)")
    other = parser.add_mutually_exclusive_group()
    other.add_argument("--hashes", action="store_true", help="print the LF-form lines for the owner's .sha256")
    other.add_argument("--counts", action="store_true", help="print the origins by row numbers and dates, no price")
    other.add_argument(ONE_WALK, action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.one_walk:
        return one_walk(args, now())
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")  # an odd character of a path must not stop the run
    try:
        if args.hashes:
            print_hashes(now())
            return 0
        if args.counts:
            print_counts(args.file, now())
            return 0
        return run(args, now())
    except Refused as refused:
        print(f"REFUSED ({refused.code}): {refused.message}\nNothing was written.")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
