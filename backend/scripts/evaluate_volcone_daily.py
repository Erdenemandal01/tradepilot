"""The registered back-test of the long cone «Урт хугацаа (spot өдрийн)» (model version 2, core/volcone_daily.py).

    python -m backend.scripts.evaluate_volcone_daily [--file data/xauusd_daily_spot.csv]
           [--store data/volcone_candles.db | --csv FILE [FILE ...] | --no-transfer] [--source binance --symbol XAUUSDT]
           [--out data/volcone_daily_record.json] [--report docs/reports/<today>-volcone-daily-backtest.md]
    python -m backend.scripts.evaluate_volcone_daily --hashes       (the lines of the owner's .sha256)
    python -m backend.scripts.evaluate_volcone_daily --structure    (dates and counts of the file, nothing from a price)

Two parts (docs/prereg/2026-12-23-volcone-v2-daily.md, section 5):

- A, the walk: the daily rows themselves, calendar-year blocks, eight verdicts. One fixed calculation on the registered
  bytes; there is no second walk on a later export.
- A2, the transfer test: the same bands on the stored M15 candles of the server's feed, only for windows that ended
  before the freeze (what comes later belongs to the forward log). Exploratory, week blocks, never a verdict.

Refusals (exit code 2, nothing is written) come before any figure is computed: the pre-registration is not frozen, or
the text, the .json, the pinned code or the calendar is not the frozen one (backend/app/volcone_daily_prereg.py); the
file is not the registered one; the candles cannot be read, or hold no window that ended before the freeze (the transfer
test is left out only with ``--no-transfer``); the dates give another number of origins than registered; ``--out`` holds
anything but a record of this back-test, or one of the same key with another time of the freeze.

This PC has given random faults, so the calculation runs in two separate processes, each of which checks and reads
everything itself. The record is written only when both agree in every single forecast. A process that crashes, or two
that differ, is a refusal; run it again. A stored record is replaced only by the same walk: a different one is refused.

``--hashes`` and ``--structure`` work before the freeze. The record is written whole or not at all; the server re-reads
it without a restart. Exit code 1: the record is in place, but the report could not be written. The prices never leave
the file: the record and the report hold counts, shares, dates and hashes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import subprocess
import sys
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import numpy as np
import pandas as pd

from backend.app import e1_prereg
from backend.app import volcone_daily_file as vf
from backend.app import volcone_daily_prereg as pr
from backend.app.core import sessions
from backend.app.core import volcone as v1
from backend.app.core import volcone_daily as vd
from backend.scripts.evaluate_e1 import shown_db as shown_path
from backend.scripts.evaluate_volcone import DEFAULT_STORE, candles_sha256, read_csv, read_store, write_record

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_FILE = ROOT / "data" / vf.FILE_NAME
DEFAULT_OUT = ROOT / "data" / "volcone_daily_record.json"
REPORT_DIR = ROOT / "docs" / "reports"
REPORT_NAME = "volcone-daily-backtest"
ONE_WALK = "--one-walk"  # how this script calls itself for each of the two calculations
WORKER = [sys.executable, "-m", "backend.scripts.evaluate_volcone_daily"]
WALK_TIMEOUT = 3600  # seconds; one calculation takes well under a minute
# Every file the figures rest on; the pre-registration pins the first two and the calendar, the record names them all.
CODE_FILES = (
    "backend/app/core/volcone_daily.py", "backend/app/core/volcone.py", "backend/app/core/sessions.py",
    "backend/app/volcone_daily_file.py", "backend/app/volcone_daily_prereg.py", "backend/scripts/evaluate_volcone.py",
    "backend/scripts/evaluate_volcone_daily.py",
)  # fmt: skip


class Refused(Exception):
    """The run stops here and nothing is written; ``code`` says why, ``message`` in words."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


# --- what must hold before anything is computed ------------------------------------------------------------------------


def frozen_key(now: float) -> tuple[str, float]:
    """(the key, the freeze in UTC seconds) of the frozen pre-registration, else Refused with the interlock's reason."""
    key, reason = pr.state(now=now)
    at = pr.frozen_at()
    if key is not None and at is not None:
        return key, at
    if reason == "frozen_later":  # local time written as UTC, for instance
        raise Refused(reason, f"the time of the freeze in {pr.NAME}.sha256"
                              + (f" ({_moment(at)} UTC)" if at is not None else "") + " lies in the future")  # fmt: skip
    found = e1_prereg.check(pr.FOLDER, pr.NAME)
    if reason == "code_changed":
        words = "; ".join(pr.code_problems(found["json"]))
    else:
        words = found["message"] or f"{pr.NAME}.sha256 has no 'frozen <UTC time>' line that can be read"
    raise Refused(reason or "prereg_changed", words or "the interlock is closed")


def registered_file(path: Path, now: float) -> vf.DailyFile:
    """The daily file, only when it is byte for byte the registered one."""
    try:
        raw = vf.read_bytes(path)
    except OSError as error:
        raise Refused("no_file", f"the daily file cannot be read ({type(error).__name__}): {path}") from error
    if hashlib.sha256(raw).hexdigest() != vd.REGISTERED_SHA256:
        raise Refused("other_file", f"{path} is not the registered file: the walk runs on exactly those bytes, never on "
                                    "another export")  # fmt: skip
    return _parsed(raw, now)


def _parsed(raw: bytes, now: float) -> vf.DailyFile:
    try:
        return vf.parse(raw, today=int(now) // vd.DAY)
    except vd.DailyError as error:
        raise Refused(error.code, f"the loader refuses the daily file{f' ({error.detail})' if error.detail else ''}") from error


@dataclass(frozen=True)
class Candles:
    """The feed's stored M15 candles that closed before the freeze; ``stop``: how far they are known in full."""

    source: str
    symbol: str
    frame: pd.DataFrame
    stop: int


def candles_of(args: argparse.Namespace, frozen_at: float) -> Candles | None:
    """The candles of the transfer test, cut at the freeze; None with ``--no-transfer``."""
    if args.no_transfer:
        return None
    try:
        if args.csv:
            frame, stop = read_csv(args.csv)
        else:
            frame, stop = read_store(args.store or DEFAULT_STORE, (args.source, args.symbol))
    except (OSError, ValueError, sqlite3.Error) as error:
        raise Refused("no_candles", f"the candles of the transfer test cannot be read ({error}); --no-transfer leaves "
                                    "that test out") from error  # fmt: skip
    stop = min(int(stop), int(frozen_at))
    frame = frame[frame["time"] + v1.BASE_SECONDS <= stop].reset_index(drop=True)
    candles = Candles(source=args.source, symbol=args.symbol, frame=frame, stop=stop)
    first = first_origin(candles)
    if first is None or not _ended(vd.end_time(first, 1), candles, frozen_at):  # the shortest and earliest window
        raise Refused("no_windows", "the candles of the transfer test hold no window that ended before the freeze; "
                                    "--no-transfer leaves that test out")  # fmt: skip
    return candles


def first_origin(candles: Candles) -> int | None:
    """The first origin whose anchor candle is not older than the first candle; every 5d origin is a 1d origin too."""
    frame = candles.frame
    return vd.next_origin("1d", int(frame["time"].iloc[0]) + v1.BASE_SECONDS - 1) if len(frame) else None


def _ended(end: int, candles: Candles, frozen_at: float) -> bool:
    """Whether a window ended before the freeze, with candles known up to its end."""
    return end < frozen_at and end <= candles.stop


def origins_by_dates(daily: vd.Daily) -> dict[str, dict[str, int]]:
    """How many origins each series of the walk has. The model's own rule, asked with every price taken out: only the
    dates decide, and no figure of the prices is worked out."""
    ones, zeros = np.ones(len(daily)), np.zeros(len(daily))
    blank = vd.Daily(day=daily.day, high=ones, low=ones, close=ones, logc=zeros)
    return {horizon: {lookback: len(vd.walk(blank, horizon=horizon, lookback=lookback)) for lookback in vd.LOOKBACK_DAYS}
            for horizon in vd.HORIZONS}  # fmt: skip


def stored_record(path: Path) -> dict[str, Any] | None:
    """The record that lies at ``path``, or None without one. Anything else there is never overwritten."""
    if not path.exists():
        return None
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
        key = body.get("prereg_sha256") if isinstance(body, dict) else None
        problem = vd.check_record(body, prereg=key) if isinstance(key, str) else "invalid_record"
    except (OSError, ValueError) as error:
        problem = type(error).__name__
    if problem is not None:
        raise Refused("not_this_record", f"{path} holds no record of this back-test ({problem}), and it is not overwritten: "
                                         "check --out, or move that file away yourself")  # fmt: skip
    return body


# --- the calculation (each of the two processes does all of it) ----------------------------------------------------------


def transfer_rows(daily: vd.Daily, candles: Candles, frozen_at: float) -> dict[str, dict[str, list[dict[str, Any]]]]:
    """The bands at the forward log's origins, anchored and settled on the feed's candles by the forward log's rule.
    Only windows that ended before the freeze. A missing anchor candle is an unscorable row; an origin before the first
    candle or a window that runs past the known candles is not a row."""
    rows: dict[str, dict[str, list[dict[str, Any]]]] = {h: {lb: [] for lb in vd.LOOKBACK_DAYS} for h in vd.HORIZONS}
    frame, t = candles.frame, first_origin(candles)
    if t is None:
        return rows
    opened, close = frame["time"].to_numpy(dtype=np.int64), frame["close"].to_numpy(dtype=np.float64)
    while t < frozen_at:
        a = int(np.searchsorted(opened, t - v1.BASE_SECONDS))
        anchored = a < len(opened) and int(opened[a]) == t - v1.BASE_SECONDS
        cones = vd.cones(daily, as_of=t, anchor=float(close[a]))["horizons"] if anchored else {}
        for horizon, k in vd.HORIZONS.items():
            end = vd.end_time(t, k)
            if not vd.is_origin(horizon, t) or not _ended(end, candles, frozen_at):
                continue
            if not anchored:
                for lookback in vd.LOOKBACK_DAYS:
                    rows[horizon][lookback].append({"as_of": t, "status": "unscorable", "reason": "no_candles"})
                continue
            path = v1.prepare(frame.iloc[a : int(np.searchsorted(opened, end))], until=end)
            for lookback, model in cones.get(horizon, {}).get("models", {}).items():
                if model["available"]:
                    verdict = vd.settle(path, as_of=t, end=end, edges=model["end"], verified_until=candles.stop)
                    rows[horizon][lookback].append({"as_of": t, "edges": model["end"], **verdict})
        t = vd.next_origin("1d", t)
    return rows


def _digest(rows: Any) -> str:
    return hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()


def data_part(file: vf.DailyFile) -> dict[str, Any]:
    return {**vd.DATA_LABEL, **file.facts()}


def work_out(key: str, frozen_at: float, file: vf.DailyFile, candles: Candles | None) -> dict[str, Any]:
    """Both parts for every series. ``rows_sha256`` is over every single forecast (its edges and its outcome), so two
    runs that agree in it agree in more than the counts."""
    walks = {h: {lb: vd.walk(file.daily, horizon=h, lookback=lb) for lb in vd.LOOKBACK_DAYS} for h in vd.HORIZONS}
    moved = None if candles is None else transfer_rows(file.daily, candles, frozen_at)
    starts = [] if moved is None else [r["as_of"] for by_lookback in moved.values() for rows in by_lookback.values() for r in rows]
    label = None
    if candles is not None and moved is not None and starts:
        label = {"source": candles.source, "symbol": candles.symbol, "timeframe": v1.BASE_TF, "from": min(starts),
                 "until": candles.stop, "candles": len(candles.frame), "candles_sha256": candles_sha256(candles.frame)}
    series: dict[str, Any] = {}
    for horizon in vd.HORIZONS:
        series[horizon] = {}
        for lookback in vd.LOOKBACK_DAYS:
            part = moved[horizon][lookback] if moved is not None else []
            series[horizon][lookback] = {"walk": vd.tally(walks[horizon][lookback], block="year"),
                                         "transfer": vd.tally(part, block="week") if part else None}
    return {"prereg_sha256": key, "frozen_at": int(frozen_at), "data": data_part(file), "transfer": label, "series": series,
            "rows_sha256": {"walk": _digest(walks), "transfer": _digest(moved)}}


# --- twice, in two processes ----------------------------------------------------------------------------------------------


def _exit_words(code: int) -> str:
    return f"exit code {code}" + ("" if 0 <= code < 256 else f" (0x{code & 0xFFFFFFFF:08X})")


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
    names = [key for key in ("prereg_sha256", "frozen_at", "data", "transfer", "rows_sha256") if one.get(key) != two.get(key)]
    for horizon in vd.HORIZONS:
        for lookback in vd.LOOKBACK_DAYS:
            for part in ("walk", "transfer"):
                if one["series"][horizon][lookback][part] != two["series"][horizon][lookback][part]:
                    names.append(f"{part} {horizon} {lookback}")
    return names


def same_walk(stored: Mapping[str, Any], record: Mapping[str, Any]) -> bool:
    return all(stored["series"][horizon][lookback]["walk"] == record["series"][horizon][lookback]["walk"]
               for horizon in vd.HORIZONS for lookback in vd.LOOKBACK_DAYS)  # fmt: skip


def build_record(answer: Mapping[str, Any], generated_at: int) -> dict[str, Any]:
    return {
        "kind": vd.RECORD_KIND, "version": vd.RECORD_VERSION, "model": vd.MODEL_NAME, "model_version": vd.MODEL_VERSION,
        "prereg_sha256": answer["prereg_sha256"], "frozen_at": answer["frozen_at"], "generated_at": int(generated_at),
        "code": {name: e1_prereg.lf_sha256(ROOT / name) for name in CODE_FILES},
        "data": answer["data"], "transfer": answer["transfer"], "series": answer["series"],
    }  # fmt: skip


# --- the report ------------------------------------------------------------------------------------------------------------

HORIZON_WORDS = {"1d": "1 арилжааны өдөр", "5d": "5 арилжааны өдөр"}
LOOKBACK_WORDS = {"all": "Бүх түүх", "10y": "Сүүлийн 10 жил"}
VERDICT_WORDS = {"ok": "нэрлэсэн хувиас ялгаа илрээгүй", "narrow": "хүрээ нарийн гарсан", "wide": "хүрээ өргөн гарсан"}
AT_LEAST_ONE = "21–39%"  # of simulated histories in which every band is right (the pre-registration, sections 6 and 7)
RATE_FROM = 20  # below this many windows a share says nothing: the count only


def _stamp(seconds: float) -> str:
    return datetime.fromtimestamp(int(seconds), tz=timezone.utc).strftime("%Y-%m-%d %H:%M")


def _moment(seconds: float) -> str:
    """With its seconds: for the refusals that hold two moments side by side."""
    return datetime.fromtimestamp(int(seconds), tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _share(hit: int, n: int) -> str:
    return f"{hit:,}" + (f" ({100.0 * hit / n:.1f}%)" if n >= RATE_FROM else "")


def _interval(pair: Sequence[float] | None, n: int, band: str) -> str:
    """One decimal, and more where an end would be rounded onto the band's nominal share that it does not reach (94.98%,
    not 95.0%): the interval would contradict its verdict. As on the page (app.js, dayConeInterval)."""
    if pair is None or n < RATE_FROM:
        return "—"
    nominal, digits = vd.NOMINAL[band], 1
    while digits < 4 and any(end != nominal and f"{100 * end:.{digits}f}" == f"{100 * nominal:.{digits}f}" for end in pair):
        digits += 1
    return f"{100 * pair[0]:.{digits}f}–{100 * pair[1]:.{digits}f}%"


def _each(record: Mapping[str, Any], part: str) -> list[tuple[str, str, Mapping[str, Any] | None]]:
    """(horizon, lookback, tally) of the four series, in the order of every table."""
    return [(horizon, lookback, record["series"][horizon][lookback][part])
            for horizon in vd.HORIZONS for lookback in vd.LOOKBACK_DAYS]  # fmt: skip


def _table(head: Sequence[str], rows: Sequence[Sequence[str]]) -> list[str]:
    return ["| " + " | ".join(head) + " |", "|" + "---|" * len(head), *("| " + " | ".join(row) + " |" for row in rows), ""]


def _verdicts(record: Mapping[str, Any]) -> list[str]:
    rows, found = [], Counter()
    for horizon, lookback, t in _each(record, "walk"):
        for band in vd.BANDS:
            found[t["verdict" + band]] += 1
            rows.append([HORIZON_WORDS[horizon], LOOKBACK_WORDS[lookback], f"{band}%", f"{t['n']:,} ({t['blocks']} жил)",
                         f"{vf.iso(t['since'] // vd.DAY)} – {vf.iso(t['last'] // vd.DAY)}", _share(t["inside" + band], t["n"]),
                         _interval(t["interval" + band], t["n"], band), VERDICT_WORDS[t["verdict" + band]]])
    summary = ", ".join(f"{found[verdict]} нь «{words}»" for verdict, words in VERDICT_WORDS.items())
    return [
        f"Найман дүгнэлтээс {summary}.",
        "",
        *_table(("Хугацаа", "Түүх", "Хүрээ", "Шалгасан үе", "Эхэлсэн өдрүүд", "Хаалт дотор", "95% завсар", "Дүгнэлт"), rows),
        "Дүгнэлтийг ингэж уншина:",
        "",
        f"- «{VERDICT_WORDS['ok']}»: нэрлэсэн хувь (68% эсвэл 95%) завсар дотор байна. Хүрээ зөв гэдгийг баталсан хэрэг биш: "
        "бага зөрүүг энэ шалгалт олж харахгүй байж болно.",
        f"- «{VERDICT_WORDS['narrow']}»: завсар бүхэлдээ нэрлэсэн хувиас доогуур. Хаалт хүрээнээс нэрлэснээс олон удаа гарсан.",
        f"- «{VERDICT_WORDS['wide']}»: завсар бүхэлдээ нэрлэсэн хувиас дээгүүр. Хаалт хүрээнд нэрлэснээс олон удаа багтсан.",
        f"- «95% завсар»: жилүүдийг бүхэлд нь санамсаргүй дахин сугалж ({vd.BOOT_DRAWS:,} удаа) гаргасан хязгаар. Хувийг хэр "
        "итгэлтэй мэдэж байгааг харуулна: завсар өргөн бол мэдлэг бага.",
        "",
    ]  # fmt: skip


def _limits() -> list[str]:
    return [
        "## Энэ дүгнэлтийн хязгаар",
        "",
        "- Дөрвөн цуваа нэг л үнийн түүхээс гарсан тул бие биеэ батлахгүй: найман дүгнэлт бол найман тусдаа баталгаа биш.",
        f"- Бүх хүрээ зөв байсан ч найман дүгнэлтийн ядаж нэг нь нарийн эсвэл өргөн гарах нь зохиомол өгөгдөл дээр {AT_LEAST_ONE} "
        "байв.",
        "- Жил цөөн, хэлбэлзлийн их, бага үе нэг жилээс ч урт үргэлжилж болно. Тиймээс завсар, ялангуяа «Бүх түүх»-ийнх, байх "
        "ёстойгоосоо арай нарийн байж болно.",
        "- Алтны ханшийн түүхийг олон хүн ерөнхийд нь мэддэг. Тиймээс энэ шалгалтыг урьдчилан бүртгэсэн ч түүхийг огт "
        "мэдэхгүйгээр хийсэн шалгалт биш. Урьд нь байгаагүй өгөгдөл дээрх шалгалт нь зөвхөн шууд бүртгэл.",
        "- Шууд бүртгэл хожим өөрийн дүгнэлттэй болно. Тэр дүгнэлт зөвхөн бүртгэлийн хугацаанд хамаарна: хэлбэлзэл их, бага үе "
        "удаан үргэлжилдэг тул урт хугацаанд зөв хүрээ ч нэгээс гурван жилийн бүртгэлд нарийн эсвэл өргөн гарах нь элбэг.",
        "- Энэ хүрээ одоогийн хэлбэлзлийг мэддэггүй, өргөн нь түүнийг дагаж өөрчлөгддөггүй: хөдөлгөөн ихтэй үед хэтэрхий "
        "нарийн, тайван үед хэтэрхий өргөн байна.",
        "- Дүгнэлт юуг ч асаахгүй, унтраахгүй. Дүнг харсны дараа загварын тоог өөрчлөхгүй: шинэ санаа шинэ хувилбар, шинэ "
        "урьдчилсан бүртгэл шаардана.",
        "",
    ]


def _years(record: Mapping[str, Any]) -> list[str]:
    lines = [
        "## Жил бүрээр",
        "",
        "Нэг жилийн тоо бол дүгнэлт биш, зөвхөн тайлбар: ганц жилийн хувь нэрлэсэн хувиас хол байх нь энгийн үзэгдэл. Жилийг үе "
        f"эхэлсэн өдрөөр тоолов. {RATE_FROM}-оос цөөн үетэй жилд хувь бичээгүй.",
        "",
    ]
    for horizon in vd.HORIZONS:
        parts = [record["series"][horizon][lookback]["walk"]["by_year"] for lookback in vd.LOOKBACK_DAYS]
        head = ["Жил"]
        for lookback in vd.LOOKBACK_DAYS:
            head += [f"{LOOKBACK_WORDS[lookback]}: үе", "68% дотор", "95% дотор"]
        rows = []
        for year in sorted(set().union(*parts), key=int):
            row = [year]
            for years in parts:
                cell = years.get(year)
                row += ["—"] * 3 if cell is None else [f"{cell['n']:,}", *(_share(cell[key], cell["n"]) for key in ("inside68", "inside95"))]
            rows.append(row)
        lines += [f"### {HORIZON_WORDS[horizon]}", "", *_table(head, rows)]
    return lines


def _stayed(record: Mapping[str, Any]) -> list[str]:
    rows = [[HORIZON_WORDS[horizon], LOOKBACK_WORDS[lookback], f"{t['n_path']:,}",
             *(_share(t[key], t["n_path"]) for key in ("stayed68", "stayed95"))]
            for horizon, lookback, t in _each(record, "walk")]  # fmt: skip
    return [
        "## Ханш бүх хугацаанд дотор байсан уу?",
        "",
        "Дээрх дүгнэлт зөвхөн хугацааны төгсгөлийн хаалтыг хардаг. Энд ханш хугацааны туршид хүрээний хоёр захаас нэг ч удаа "
        "гараагүй үеийг тоолов. Ханш дундуур нь гараад буцаж орж болдог тул энэ тоо үргэлж цөөн буюу тэнцүү. Үүнд нэрлэсэн хувь, "
        "дүгнэлт байхгүй. Дээд, доод үнэ нь ижил (ганц үнэтэй) өдөр орсон үеийг энд тоолоогүй.",
        "",
        *_table(("Хугацаа", "Түүх", "Тоолсон үе", "Бүх хугацаанд 68% дотор", "Бүх хугацаанд 95% дотор"), rows),
    ]


def _transfer(record: Mapping[str, Any]) -> list[str]:
    label = record["transfer"]
    if label is None:
        return ["## Серверийн эх үүсвэр дээр шалгасан нь (туршилтын, дүгнэлтгүй)", "", "Энэ удаа хийгээгүй.", ""]
    rows = []
    for horizon, lookback, t in _each(record, "transfer"):
        words = [HORIZON_WORDS[horizon], LOOKBACK_WORDS[lookback]]
        rows.append([*words, "хэмжээгүй", *["—"] * 5] if t is None else
                    [*words, f"{t['n']:,}", _share(t["inside68"], t["n"]), _interval(t["interval68"], t["n"], "68"),
                     _share(t["inside95"], t["n"]), _interval(t["interval95"], t["n"], "95"), f"{t['unscorable']:,}"])  # fmt: skip
    return [
        f"## {label['source']} {label['symbol']} дээр шалгасан нь (туршилтын, дүгнэлтгүй)",
        "",
        f"Ижил хүрээг серверийн эх үүсвэрийн {label['timeframe']} лааны үнэд тавьж, мөн л {label['timeframe']} лаагаар шалгав: "
        f"{_stamp(label['from'])} – {_stamp(label['until'])} UTC. Зөвхөн урьдчилсан бүртгэл батлагдахаас өмнө дууссан үе орсон: "
        "түүнээс хойших нь шууд бүртгэлийнх.",
        "",
        "Дүгнэлт өгөөгүй шалтгаан: загварыг зохиохдоо загвар 1 эдгээр лаан дээр ямар гарсныг урьд нь харсан, мөн нэг жил бол зах "
        "зээлийн нэг л үе.",
        "",
        *_table(("Хугацаа", "Түүх", "Шалгасан үе", "68% дотор", "95% завсар", "95% дотор", "95% завсар", "Үнэлэх боломжгүй"), rows),
        f"Энд завсрыг долоо хоногоор бүлэглэж гаргасан; 12-оос цөөн долоо хоногтой эсвэл {RATE_FROM}-оос цөөн үетэй бол бичээгүй "
        "(«—»). Бүх үе багтсан бол завсар «100.0–100.0%» болно: энэ нь эргэлзээ байхгүй гэсэн үг биш. «Үнэлэх боломжгүй»: эхлэл "
        "эсвэл төгсгөлийн лаа дутуу.",
        "",
    ]


def report(record: Mapping[str, Any], command: str) -> str:
    """The report in plain Mongolian words. Counts, shares, dates and hashes only: never a price of the file."""
    data, moved = record["data"], record["transfer"]
    lines = [
        f"# Хэлбэлзлийн хүрээ · Урт хугацаа (spot өдрийн): түүхэн шалгалт (загвар {record['model_version']})",
        "",
        f"Тооцсон: {_stamp(record['generated_at'])} UTC. Урьдчилсан бүртгэл: `docs/prereg/{pr.FILE}`, баталсан "
        f"{_stamp(record['frozen_at'])} UTC.",
        f"Түүх: Investing.com, XAU/USD spot, өдрийн хаалт, {data['first_date']} – {data['last_date']}, {data['used_rows']:,} өдөр.",
        "",
        "## Энэ юу вэ?",
        "",
        "Хэлбэлзлийн хүрээ нь алтны ханш 1 эсвэл 5 арилжааны өдрийн дараа ихэвчлэн хаана хаагддагийг өнгөрсөн түүхээс харуулна. "
        "Хүрээ зөв бол 68%-ийн хүрээнд 100 хаалтын 68 орчим нь, 95%-ийн хүрээнд 95 орчим нь багтах ёстой. Энэ тайлан үүнийг түүх "
        "дээр тоолж шалгав:",
        "",
        "1. Өнгөрсөн өдөр бүр дээр (5 өдрийн хугацаанд тав дахь өдөр бүр дээр) зогсоод, зөвхөн тэр өдөр хүртэлх хаалтаас хүрээг "
        f"тооцсон. «Бүх түүх» нь {data['first_date']}-ний өдрөөс хойших бүх өдрийг, «Сүүлийн 10 жил» нь тухайн өдрийн өмнөх 10 "
        "жилийг ашигласан.",
        "2. 1 эсвэл 5 өдрийн дараах хаалт хүрээнд багтсан эсэхийг тоолсон.",
        "3. Бүх тооцоог хоёр тусдаа процессоор хоёр удаа хийж, хоёулаа яг ижил гарсан тул бичсэн.",
        "",
        "Хүрээ нь зорилт биш, дохио биш, зөвлөгөө биш. Өнгөрсөнд ямар байсныг хэлнэ, ирээдүйд мөн тийм байна гэсэн амлалт биш.",
        "",
        "## Найман дүгнэлт",
        "",
        *_verdicts(record),
        *_limits(),
        *_years(record),
        *_stayed(record),
        *_transfer(record),
        "## Шалгах, давтах",
        "",
        "Энэ бол нэг л удаагийн тогтсон тооцоо: ижил файл, ижил код ижил дүн өгнө. Өөр дүн гарвал програм хуучин бүртгэлийг дарж "
        "бичихгүй. Шинэ татсан файл дээр дахин хийхгүй.",
        "",
        f"- Файлын SHA-256: `{data['sha256']}`",
        f"- Урьдчилсан бүртгэлийн түлхүүр: `{record['prereg_sha256']}`",
        *([f"- Лааны SHA-256 ({moved['candles']:,} лаа): `{moved['candles_sha256']}`"] if moved else []),
        *(f"- `{name}` (LF): `{found}`" for name, found in record["code"].items()),
        "",
        f"    {command}",
        "",
    ]  # fmt: skip
    return "\n".join(lines)


def shown_command(args: argparse.Namespace, out: Path, report_path: Path) -> str:
    """The command for the report. The repository is public, so an absolute path is shown relative to it or as its name."""
    given: list[Any] = ["--file", args.file]
    if args.no_transfer:
        given += ["--no-transfer"]
    else:
        given += ["--csv", *args.csv] if args.csv else ["--store", args.store or DEFAULT_STORE]
        given += ["--source", args.source, "--symbol", args.symbol]
    given += ["--out", out, "--report", report_path]
    words = [shown_path(str(item)) if isinstance(item, Path) else item for item in given]
    return " ".join(["python -m backend.scripts.evaluate_volcone_daily", *(f'"{w}"' if " " in w else w for w in words)])


# --- before the freeze: the hash lines and the dates ----------------------------------------------------------------------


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
    print("# SHA-256 per file, LF form (evaluate_volcone_daily --hashes); frozen on the owner's approval.")
    print("\n".join(lines))
    print("# The owner's freeze is one more line without the '#', with the UTC time of his approval. Now it would be:")
    print(f"# frozen {datetime.fromtimestamp(int(now), tz=timezone.utc):%Y-%m-%d %H:%M:%S} UTC")


def print_structure(path: Path, now: float) -> None:
    """What the dates of a daily file say (the pre-registration, sections 2 and 5). Nothing from a price is printed."""
    try:
        raw = vf.read_bytes(path)
    except OSError as error:
        raise Refused("no_file", f"the daily file cannot be read ({type(error).__name__}): {path}") from error
    file = _parsed(raw, now)
    facts, used = file.facts(), file.daily.day
    registered = file.sha256 == vd.REGISTERED_SHA256
    weekdays = np.arange(int(used[0]), int(used[-1]) + 1)
    weekdays = weekdays[(weekdays + 3) % 7 < 5]
    has_row = np.isin(weekdays, used)
    trading = np.array([vd.is_trading_day(int(day)) for day in weekdays])
    decades = Counter(sessions.civil_from_days(int(day))[0] // 10 * 10 for day in weekdays[trading & ~has_row])
    names = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
    print(f"sha256: {file.sha256} ({'the registered file' if registered else 'NOT the registered file'}), {len(raw):,} bytes")
    print(f"rows: {facts['rows']:,}, {vf.iso(file.day[0])} to {vf.iso(file.day[-1])}; Sunday rows left out: {facts['sunday_rows']}")
    print("rows per weekday: " + ", ".join(f"{name} {int(((file.day + 3) % 7 == n).sum()):,}" for n, name in enumerate(names)))
    print(f"used: {facts['used_rows']:,}, {facts['first_date']} to {facts['last_date']}; weekdays without a row: "
          f"{int((~has_row).sum())}; longest gap: {int(np.diff(used).max())} days")  # fmt: skip
    print(f"the page's calendar over the used dates: rows on {int((~trading & has_row).sum())} of {int((~trading).sum())} "
          f"full-closure weekdays; trading days without a row: {sum(decades.values())}"
          + "".join(f", {decade}s {count}" for decade, count in sorted(decades.items())))  # fmt: skip
    counted = origins_by_dates(file.daily)
    for horizon, by_lookback in counted.items():
        for lookback, count in by_lookback.items():
            expected = f" (registered: {vd.EXPECTED_ORIGINS[horizon][lookback]:,})" if registered else ""
            print(f"origins of the walk, from the dates alone, {horizon} {lookback}: {count:,}{expected}")
    if registered and counted != vd.EXPECTED_ORIGINS:
        raise Refused("other_origins", "the registered file does not give the registered numbers of origins")


# --- main -------------------------------------------------------------------------------------------------------------------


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
    report_path = args.report or REPORT_DIR / f"{datetime.fromtimestamp(now, tz=timezone.utc):%Y-%m-%d}-{REPORT_NAME}.md"
    for path in (out, report_path):
        if not path.resolve().parent.is_dir():
            raise Refused("no_folder", f"there is no folder {path.resolve().parent}")
    if report_path.suffix != ".md":  # it is written over whatever is there, so never over a data file
        raise Refused("not_a_report_name", f"{report_path} does not end in .md")
    file = registered_file(args.file, now)
    stored = stored_record(out)
    if stored is not None and stored["prereg_sha256"] == key and stored.get("frozen_at") != int(frozen_at):
        # The key is over the text and the .json only, so an edited line would move the end of the transfer test unseen.
        was = stored.get("frozen_at")
        raise Refused("other_freeze", f"{out} was made with the freeze at {_moment(was) + ' UTC' if isinstance(was, int) else was}"
                                      f", {pr.NAME}.sha256 now says {_moment(frozen_at)} UTC: put the line back, or move that "
                                      "record away yourself")  # fmt: skip
    candles = candles_of(args, frozen_at)
    counted = origins_by_dates(file.daily)
    if counted != vd.EXPECTED_ORIGINS:
        raise Refused("other_origins", f"the dates give the origins {counted}, registered are {vd.EXPECTED_ORIGINS}")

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
        raise Refused("changed_meanwhile", "the pre-registration or the file is not what it was at the start: run it again")
    record = build_record(answer, int(now))
    problem = vd.check_record(record, prereg=key)
    if problem is not None:
        raise Refused(problem, "the server would not take this record")
    if stored is not None and not same_walk(stored, record):
        raise Refused("another_walk", f"{out} holds another result of the same fixed calculation, and it is not overwritten: "
                                      "run it again, and if it stays different something has changed")  # fmt: skip
    try:
        write_record(record, out)
    except OSError as error:
        raise Refused("write_failed", f"the record could not be written ({error.strerror or error}): {out}") from error
    print(f"record: {out}")
    if stored is not None and any(a != b for a, b in zip(_each(stored, "transfer"), _each(record, "transfer"))):
        print("  (the walk is the stored one; the exploratory transfer part was another one and is replaced)")
    try:
        report_path.write_text(report(record, shown_command(args, out, report_path)), encoding="utf-8", newline="\n")
    except OSError as error:
        print(f"The record is in place, but the report could not be written ({error.strerror or error}): {report_path}\n"
              "Run it again: the walk will be the same.")  # fmt: skip
        return 1
    print(f"report: {report_path}")
    return 0


def main(argv: list[str] | None = None, *, now: Callable[[], float] = time.time) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--file", type=Path, default=DEFAULT_FILE, help="the registered daily file (default: %(default)s)")
    given = parser.add_mutually_exclusive_group()
    given.add_argument("--store", type=Path, help=f"the server's candle store, opened read-only (default: {DEFAULT_STORE})")
    given.add_argument("--csv", type=Path, nargs="+", help="candle-frame CSV files instead of the store")
    given.add_argument("--no-transfer", action="store_true", help="leave the exploratory transfer test out")
    parser.add_argument("--source", default="binance", help="whose candles they are (default: %(default)s)")
    parser.add_argument("--symbol", default="XAUUSDT", help="(default: %(default)s)")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="the record the server reads (default: %(default)s)")
    parser.add_argument("--report", type=Path, help=f"the report (default: docs/reports/<today>-{REPORT_NAME}.md)")
    other = parser.add_mutually_exclusive_group()
    other.add_argument("--hashes", action="store_true", help="print the LF-form lines for the owner's .sha256")
    other.add_argument("--structure", action="store_true", help="print the dates and counts of the file, no return figure")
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
        if args.structure:
            print_structure(args.file, now())
            return 0
        return run(args, now())
    except Refused as refused:
        print(f"REFUSED ({refused.code}): {refused.message}\nNothing was written.")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
