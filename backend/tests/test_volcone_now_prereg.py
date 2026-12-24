"""The pre-registration of the cone's model version 3 (docs/prereg/2026-12-24-volcone-v3-now.*) and its interlock,
backend/app/volcone_now_prereg.py.

The real folder is only read: every frozen state here is made in tmp_path, from copies. The .sha256 file is the owner's
freeze and is never written by a test; until it exists the real state is ``no_prereg``. The figures of the text that
follow from the code, the calendar or a published report are worked out again here; no price is read.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import inspect
import json
import math
import re
import shutil
import time
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest

from backend.app import e1_prereg
from backend.app import volcone_daily_prereg as pr2
from backend.app import volcone_now_prereg as pr
from backend.app.core import sessions
from backend.app.core import volcone as v1
from backend.app.core import volcone_daily as vd
from backend.app.core import volcone_now as vn
from backend.tests.test_volcone_daily import DAY, EPOCH, slow_end, slow_trading, utc
from backend.tests.test_volcone_now import stored

NAME = "2026-12-24-volcone-v3-now"
FOLDER = Path(__file__).resolve().parents[2] / "docs" / "prereg"
MD, JSON, SHA = (FOLDER / f"{NAME}{ext}" for ext in (".md", ".json", ".sha256"))
MODULE, VERSION_2, VERSION_1 = (f"backend/app/core/{name}.py" for name in ("volcone_now", "volcone_daily", "volcone"))
REPORT_2 = FOLDER.parent / "reports" / "2026-12-24-volcone-daily-backtest.md"  # version 2's published counts
LISTED = utc(2025, 12, 11, 8)  # the feed's first candle (docs/reports/2026-12-20-volcone-backtest.md)
FROZEN_LINE = "frozen 2026-12-25 01:02:03 UTC"
FROZEN_AT = 1798160523.0


def lf(path: Path) -> str:
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def as_crlf(source: Path, target: Path) -> Path:
    target.write_bytes(source.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    return target


def as_lf(source: Path, target: Path) -> Path:
    target.write_bytes(source.read_bytes().replace(b"\r\n", b"\n"))
    return target


def freeze(folder: Path, line: str = FROZEN_LINE) -> None:
    """The hash file as the owner writes it, for copies in a test folder only."""
    assert folder.resolve() != FOLDER.resolve()
    names = [f"{NAME}.md", f"{NAME}.json", *sorted(p.name for p in folder.glob(f"{NAME}.addendum*"))]
    lines = ["# SHA-256 per file, LF form", *(f"{lf(folder / n)}  {n}" for n in names), line, ""]
    (folder / f"{NAME}.sha256").write_text("\n".join(lines), encoding="utf-8", newline="\n")


def edit_json(folder: Path, change) -> None:
    path = folder / f"{NAME}.json"
    body = json.loads(path.read_text(encoding="utf-8"))
    change(body)
    path.write_text(json.dumps(body, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


@pytest.fixture()
def draft(tmp_path: Path) -> Path:
    """Copies of the real text and .json without a hash file: the state before the freeze."""
    folder = tmp_path / "prereg"
    folder.mkdir()
    for path in (MD, JSON):
        shutil.copyfile(path, folder / path.name)
    return folder


@pytest.fixture()
def frozen(draft: Path) -> Path:
    freeze(draft)
    return draft


@pytest.fixture(scope="module")
def body() -> dict:
    return json.loads(JSON.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def text() -> str:
    """The .md in one line, so that a phrase may run over a line end."""
    return " ".join(MD.read_text(encoding="utf-8").split())


# --- the documents ----------------------------------------------------------------------------------------------------


def test_the_json_repeats_every_constant_of_the_module(body):
    assert body["name"] == pr.NAME == NAME and pr.FILE == MD.name and body["model_version"] == vn.MODEL_VERSION == 3
    assert set(body["constants"]) == set(pr.CONSTANTS) and body["constants"] == pr.constants()
    # a constant added to the module later cannot be forgotten: only the names of the counts in a row are left out
    names = {n for n, value in vars(vn).items() if n.isupper() and not n.startswith("_") and not callable(value)}
    assert names - set(pr.CONSTANTS) == {"HITS", "PATHS"} and set(pr.CONSTANTS) <= names
    assert body["calendar"] == sessions.CALENDAR_LABEL
    # the file is version 2's, as its frozen .json describes it
    version_2 = json.loads((FOLDER / f"{pr2.NAME}.json").read_text(encoding="utf-8"))
    assert body["registered_file"] == version_2["registered_file"]
    assert body["registered_file"]["sha256"] == vd.REGISTERED_SHA256


def test_the_json_names_the_refusals_and_conditions_of_the_code(body):
    code = inspect.getsource(vn.day_prices) + inspect.getsource(vn.feed_size).split('"""')[2]
    assert body["model"]["no_size"] == list(dict.fromkeys(re.findall(r'"([a-z]+_[a-z_]+)"', code)))
    assert list(body["tests"]["A_registered_walk"]["conditions"]) == list(vn.CONDITIONS)
    stop, forward = vn.STOP_MAX, body["tests"]["B_forward"]
    rule = f"{stop['68']} or fewer inside the 68% band or {stop['95']} or fewer inside the 95% band"
    assert f"blocks of {vn.STOP_BLOCK} scored rows of one feed" in forward["stop_rule"] and rule in forward["stop_rule"]
    assert "({} scored rows, {} weeks)".format(*vd.GATE[vn.HORIZON]) in forward["gate"]
    assert f"written at most {vd.MAX_LATE} s after it, only after an accepted walk that passed" in forward["origins"]
    assert set(body["outcomes"]) == {"PASS", "NOT PASSED", "bad_figures"}


def test_the_json_pins_the_three_modules_and_the_calendar(body):
    paths = {MODULE: vn.__file__, VERSION_2: vd.__file__, VERSION_1: v1.__file__}
    hashes = {name: lf(Path(path)) for name, path in paths.items()}
    assert body["code"] == {**hashes, "calendar_sha256": pr.calendar_sha256(), "calendar_years": list(pr.CALENDAR_YEARS)}
    assert set(pr.CODE) == set(paths) and pr.LOADED == hashes
    assert pr.code_problems(body) == []


def test_versions_1_and_2_are_the_frozen_and_published_ones(body):
    """Condition 4 rests on version 2's bands: the module pinned here is the one its published counts came from."""
    pinned = body["code"]
    version_2 = json.loads((FOLDER / f"{pr2.NAME}.json").read_text(encoding="utf-8"))["code"]
    assert {name: value for name, value in pinned.items() if name != MODULE} == version_2
    report = REPORT_2.read_text(encoding="utf-8")
    assert all(f"`{name}` (LF): `{pinned[name]}`" in report for name in (VERSION_1, VERSION_2))
    assert pr2.state()[1] is None  # and version 2 itself is open: nothing of it was touched


def test_the_text_states_the_numbers_of_the_code(text):
    w, need, found = vn.WINDOW, vn.WINDOW + 1, vn.EXPECTED
    average, part = vn.AVERAGE_LIMITS, vn.PART_LIMITS
    judged_until = EPOCH + dt.timedelta(days=vn.JUDGED_UNTIL)
    year = found["origins"] - found["judged"]
    scored, weeks = vd.GATE[vn.HORIZON]
    hour = (vd.ORIGIN_SECOND - vn.DAY_PRICE_SECONDS) // 3600
    small, large = (Fraction(limit).limit_denominator(9) for limit in vn.RATIO_LIMITS)
    for phrase in (
        f"model version {vn.MODEL_VERSION} (", vd.REGISTERED_SHA256, "One horizon: **1 trading day**",
        # the size, the shape and the band
        f"For i >= {w}, from the closes i-{w} .. i only",
        f"sum over m = 0..{w - 1} of w[m] * |c[i-m] - c[i-m-1]|",
        f"`w[m] = {vn.DECAY}^m / (sum over u = 0..{w - 1} of {vn.DECAY}^u)`",
        f"the average size of the last {w} daily moves",
        "`z[j] = (c[j+1] - c[j]) / s[j]`", "A row with `s[j] = 0` is left out", "for p = 2.5, 16, 50, 84, 97.5%",
        f"Available from {vn.MIN_SAMPLES:,} samples on", "`price * exp(q(p) * s)`", "68%: p16 to p84. 95%: p2.5 to p97.5.",
        # the feed's size
        "T0 is the latest 04:00 UTC of a trading day at or before the band's start",
        "(`CandleStore.run(T0 - 900)` gives a range)",
        f"the last stored candle that closed in (0{hour}:00, 04:00] UTC of that day",
        f"newest {need} day prices, T0's included", f"when fewer than {need} exist",
        f"when more than {vn.MAX_MISSING_DAYS} trading days are missing between the oldest and T0",
        f"when one move is above {vn.MAX_ABS_MOVE}, or when s = 0", "The daily file's own size is never used live",
        f"the {vd.FILE_OLD_DAYS} and {vd.FILE_MAX_AGE_DAYS} day limits for an old file",
        f"use of a row from its date + {vd.USE_LAG_DAYS} days",
        "`R = s / (t * M)`", f"small (R < {small}), about usual, large (R > {large})",
        f"With fewer than {vn.MIN_PAIRS} pairs",
        # the walk
        f"the first origin is row {found['first_row']:,}, {found['origins']:,} in all",
        f"**Judged: origins dated up to {judged_until}**, {found['judged']:,}",
        f"its {year} origins are printed beside the result",
        f"{vn.BOOT_DRAWS:,} draws, seed {vn.BOOT_SEED} for every interval of test A", f"with its seed {vd.BOOT_SEED}",
        f"`default_rng({vn.BOOT_SEED}).integers(0, w, ({vn.BOOT_DRAWS}, w))` anew for each interval",
        # the conditions
        "**A: four conditions on the judged origins.** All limits are included",
        "lies wholly in {:.0f} to {:.0f}%, that of the 95% band in {:.0f} to {:.0f}%".format(
            *(100 * x for band in ("68", "95") for x in average[band])),
        "In each third the 68% band held {:.0f} to {:.0f}% and the 95% band at least {:.0f}%".format(
            *(100 * x for x in part["68"]), 100 * part["95"][0]),
        f"A third with fewer than {vn.MIN_THIRD} origins is named and not judged",
        "in at least {:.0%} of the years with {} or more origins the 68% band held {:.0f} to {:.0f}%".format(
            vn.YEARS_SHARE, vn.MIN_YEAR, *(100 * x for x in part["68"])),
        f"version 2 `all` ({found['all']:,} origins), version 2 `10y` ({found['10y']:,}), and this same rule with "
        f"every size taken {vn.LATE_ROWS} rows earlier (`s[j-{vn.LATE_ROWS}]` in points 2 to 5; {found['late']:,})",
        "**PASS** = all four. Anything else is **NOT PASSED**",
        "when the 68% band held less than {:.0f} or more than {:.0f}%, or the 95% band less than {:.0f}%".format(
            *(100 * x for x in part["68"]), 100 * part["95"][0]),
        # the forward log
        f"Version 2's origins (04:00 UTC of every trading day), its {vd.MAX_LATE}-second rule",
        f"are cut into blocks of {vn.STOP_BLOCK}, each feed for itself",
        f"With {vn.STOP_MAX['68']} or fewer of {vn.STOP_BLOCK} inside the 68% band, or {vn.STOP_MAX['95']} or fewer",
        f"at {scored} scored rows from at least {weeks} weeks",
        "Rows are written only after the walk's record is accepted and only when it passed",
    ):  # fmt: skip
        assert phrase in text, phrase


def test_the_text_describes_the_interlock_and_its_pins(text):
    for phrase in (
        "`backend/app/core/volcone_now.py`, `volcone_daily.py` and `volcone.py`", "`backend/app/core/sessions.py`",
        "**The freeze** is the owner's act", "It is not a signal, not a target and not advice",
        "the script computes nothing, the server writes no forward row, and the page shows no band, no size and no ratio",
        "Neither the file nor a row of it is published", "never counted together", "A new idea is version 4",
    ):  # fmt: skip
        assert phrase in text, phrase


def test_the_documents_are_fit_for_a_public_repository():
    for path in (MD, JSON):
        words = path.read_text(encoding="utf-8")
        assert "сигнал" not in words.casefold()
        assert not re.search(r"[A-Za-z]:[\\/]|[\\/]Users[\\/]|\S@\S", words), path  # no local path, no address
        assert not re.search(r"\d{2}/\d{2}/\d{4}", words), path  # no row in the vendor's form
        assert not re.search(r"[$€]\s?\d|\bUSD\s?\d|\d\s?USD\b", words), path  # no price


# --- the figures of the text that follow from the code, the calendar or a published report ----------------------------------


def cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip("|").split("|")]


def trading_days(first: int, count: int) -> list[int]:
    return [d for d in range(first, first + count) if slow_trading(EPOCH + dt.timedelta(days=d))]


def published(horizon: str, column: int) -> dict[str, dict[str, int]]:
    """Version 2's counts by year from its report: the whole history (column 1) or the last ten years (4)."""
    section = REPORT_2.read_text(encoding="utf-8").split(f"### {horizon} арилжааны өдөр\n")[1].split("\n#")[0]
    rows = [[cell.split(" ")[0] for cell in cells(line)] for line in section.splitlines()]
    return {r[0]: dict(zip(("n", "inside68", "inside95"), map(int, r[column : column + 3])))
            for r in rows if r[0].isdigit() and r[column] != "—"}  # fmt: skip


def test_the_weights_and_the_widening_of_the_text(text):
    total = sum(0.94**u for u in range(74))
    w = [0.94**m / total for m in range(74)]
    # one move of 1, m days before the newest, gives its weight
    assert [vn.size(np.r_[np.zeros(74 - m), np.ones(m + 1)]) for m in range(74)] == pytest.approx(w)
    shares = [sum(w[: count + 1]) for count in range(74)]
    assert shares.index(min(shares, key=lambda share: abs(share - 0.5))) + 1 == 11  # half of the weight: 11 days
    assert f"(the newest {w[0]:.1%}, the last 11 half, the last 20 {shares[19]:.0%})" in text
    assert f"74 days hold all but {0.94**74:.0%} of the weight at 0.94" in text
    # a day of ten average moves after quiet ones: the band of the next day, and ten trading days later
    moves = [1.0] * 74 + [10.0] + [1.0] * 10
    logc = np.cumsum([0.0] + [0.001 * m * (-1) ** k for k, m in enumerate(moves)])
    wide = [vn.size(logc[at - 74 : at + 1]) / vn.size(logc[:75]) for at in (75, 85)]
    soon, later = (f"{x:.1f} times" for x in wide)
    assert f"widens the band {soon} the next day and still {later} ten trading days later" in text
    assert f"and this one {soon}" in text


def test_the_transfer_test_starts_and_counts_as_the_text_says(text):
    """By the calendar typed by hand (test_volcone_daily), with one candle for each 04:00 UTC of a trading day."""
    days = [d for d in trading_days(LISTED // DAY, 400) if d * DAY + 4 * 3600 > LISTED]  # from the first after the listing
    times = [d * DAY + 4 * 3600 for d in days]
    candles = stored({t: 100.0 + k % 5 for k, t in enumerate(times)})
    start = next(k for k, t in enumerate(times) if vn.feed_size(candles, LISTED, t, t)["available"])
    assert vn.feed_size(candles, LISTED, times[start - 1], times[start - 1])["have"] == 74
    first = EPOCH + dt.timedelta(days=days[start])
    assert f"from the first origin that has a size ({first} by the calendar, the day of the 75th day price)" in text

    def ended(moment: int) -> int:
        return sum(slow_end(t, 1) <= moment for t in times[start:])

    count = ended(utc(2026, 12, 24, 4))
    assert f"{count} origins if that were on 2026-12-24 after 04:00 UTC, one more each trading day" in text
    assert ended(utc(2026, 12, 24, 3)) + 1 == ended(utc(2026, 12, 27)) == ended(utc(2026, 12, 28, 4)) - 1


def test_the_origins_of_the_walk_follow_from_row_numbers_and_the_published_years(body, text):
    rows = body["registered_file"]["rows_used"]
    assert f"{rows:,} usable rows" in text and "873,230 bytes" in text and body["registered_file"]["bytes"] == 873230
    everything = {lookback: published("1", column) for lookback, column in (("all", 1), ("10y", 4))}
    of_2026 = everything["all"]["2026"]["n"]
    # a scaled move at every row from 74 on; the band needs 1,000 of them before it and one row after it
    first = 74 + 1000
    judged = rows - 1 - first - of_2026
    assert vn.EXPECTED["first_row"] == first and vn.EXPECTED["origins"] == rows - 1 - first
    assert (vn.EXPECTED["judged"], vn.EXPECTED["late"]) == (judged, judged - 60)
    assert f"its {of_2026} origins are printed" in text
    # both have a band: version 2's whole history starts at row 1,000, its ten years only in 1984
    assert vn.EXPECTED["all"] == judged
    assert vn.EXPECTED["10y"] == sum(c["n"] for year, c in everything["10y"].items() if year < "2026")
    for lookback, years in everything.items():
        assert vn.OLDER_COUNTS[lookback] == {key: sum(c[key] for c in years.values()) for key in vn.HITS}


def test_version_2s_published_figures_are_quoted_as_they_are(text):
    of_all, of_10y = published("1", 1), published("1", 4)
    held = [vn.years_held({year: c for year, c in years.items() if year < "2026"}) for years in (of_all, of_10y)]
    assert "in {} of {} and {} of {} years".format(*held[0], *held[1]) in text
    assert all(k / n < vn.YEARS_SHARE for k, n in held) and "It fails the 75%" in text

    def shares(horizon: str) -> list[str]:
        both = [published(horizon, column)["2026"] for column in (1, 4)]
        return [f"{100 * c['inside68'] / c['n']:.1f}" for c in both]

    # the transfer table: horizon, history, windows, inside 68% with its share in brackets, ...
    table = [cells(line) for line in REPORT_2.read_text(encoding="utf-8").split("## binance XAUUSDT")[1].splitlines()]
    feed = {k: [r for r in table if len(r) == 8 and r[0].startswith(k)] for k in ("1", "5")}
    on_feed = {k: [re.search(r"\((\d+\.\d)%\)", r[3]).group(1) for r in rows] for k, rows in feed.items()}
    assert "held {}% (whole history) and {}% (ten years) of closes".format(*shares("1")) in text
    assert "1-day 68% bands held {} and {}% on the feed's candles".format(*on_feed["1"]) in text
    assert "the 5-day bands {} and {}% (file, 2026: {} and {}%; only {} to {} origins)".format(
        *on_feed["5"], *shares("5"), published("5", 1)["2026"]["n"], feed["5"][0][2]) in text


def test_version_1s_result_against_scaling_is_quoted_as_it_is(text):
    version_1 = (FOLDER / "2026-12-20-volcone-v1.md").read_text(encoding="utf-8")
    quoted = text.split("There scaling did not help")[1].split("Version 1 chose plain percentiles")[0]
    pairs = re.findall(r"\d\d\.\d / \d\d\.\d", quoted)
    assert len(pairs) == len(set(pairs)) == 12 and all(pair in version_1 for pair in pairs)


def test_the_stop_rules_odds_and_times_of_the_text(text):
    def goes(inside68: float, inside95: float) -> float:
        """The chance that one block of independent rows takes the band off."""
        shares, odds = (inside68, inside95 - inside68, 1 - inside95), 0.0
        for a in range(vn.STOP_BLOCK + 1):
            for b in range(vn.STOP_BLOCK + 1 - a):
                if a <= vn.STOP_MAX["68"] or a + b <= vn.STOP_MAX["95"]:
                    ways = math.comb(vn.STOP_BLOCK, a) * math.comb(vn.STOP_BLOCK - a, b)
                    odds += ways * shares[0] ** a * shares[1] ** b * shares[2] ** (vn.STOP_BLOCK - a - b)
        return odds

    at_the_file, at_the_feed, five = goes(0.40, 0.84), goes(0.502, 0.853), 1 - (1 - goes(0.60, 0.93)) ** 5
    assert f"one block of 60 in about {at_the_file:.0%} of cases at the file's rates (40 and 84% inside)" in text
    assert f"in about {at_the_feed:.0%} at the feed's (50.2 and 85.3%)" in text
    assert f"With 60 and 93% inside, five blocks in a row take it off in only about {five:.0%} of cases" in text

    days = trading_days(utc(2026, 12, 28) // DAY, 700)

    def months(rows: int) -> int:
        return round((days[rows] - days[0]) / 30.44)  # until the last of that many rows is settled

    assert (months(vn.STOP_BLOCK), months(2 * vn.STOP_BLOCK)) == (3, 6) and "after about three to six months" in text
    assert f"reaches its gate after about {months(vd.GATE['1d'][0])} months" in text


# --- the interlock ----------------------------------------------------------------------------------------------------


def test_the_real_folder_is_not_frozen_or_frozen_as_a_whole():
    key, reason = pr.state()
    if not SHA.exists():
        assert (key, reason) == (None, "no_prereg") and pr.frozen_at() is None
        return
    assert reason is None and re.fullmatch(r"[0-9a-f]{64}", key)
    assert pr.state(now=time.time()) == (key, None)  # frozen_later here: the owner's line holds local time, not UTC
    found = e1_prereg.check(FOLDER, NAME)
    assert found["ok"], found["message"]
    assert (found["files"][MD.name], found["files"][JSON.name]) == (lf(MD), lf(JSON)) and pr.frozen_at() == found["frozen_at"]


def test_without_a_hash_file_there_is_no_key(draft: Path):
    assert pr.state(draft) == pr.state(str(draft)) == pr.state(draft / "nowhere") == (None, "no_prereg")
    assert pr.state(draft, now=FROZEN_AT + 1e9) == (None, "no_prereg") and pr.frozen_at(draft) is None


def test_version_2s_freeze_opens_nothing_here(draft: Path):
    for path in FOLDER.glob(f"{pr2.NAME}*"):
        shutil.copyfile(path, draft / path.name)
    theirs, reason = pr2.state(draft)
    assert reason is None and pr.state(draft) == (None, "no_prereg")
    freeze(draft)
    assert pr.state(draft)[1] is None and pr.state(draft)[0] != theirs and pr2.state(draft) == (theirs, None)


def test_a_frozen_copy_gives_one_key_over_both_files(frozen: Path):
    both = f"{lf(MD)}\n{lf(JSON)}\n"
    assert pr.state(frozen) == (hashlib.sha256(both.encode()).hexdigest(), None)
    assert pr.frozen_at(frozen) == FROZEN_AT


def test_the_key_changes_with_either_file(frozen: Path):
    keys = {pr.state(frozen)[0]}
    md = frozen / f"{NAME}.md"
    md.write_bytes(md.read_bytes() + b"One more line.\n")
    freeze(frozen)
    keys.add(pr.state(frozen)[0])
    edit_json(frozen, lambda body: body.update(title="another title"))
    freeze(frozen)
    keys.add(pr.state(frozen)[0])
    assert len(keys) == 3 and None not in keys


def test_a_checkout_with_crlf_lines_gives_the_same_key(frozen: Path, tmp_path: Path):
    """Git for Windows (core.autocrlf) turns every text file into CRLF on checkout: the hashes are over the LF form."""
    key, _ = pr.state(frozen)
    code = {name: as_lf(path, tmp_path / f"lf-{path.name}") for name, path in pr.CODE.items()}
    crlf_code = {name: as_crlf(path, tmp_path / f"crlf-{path.name}") for name, path in pr.CODE.items()}
    other = tmp_path / "crlf"
    other.mkdir()
    for ext in (".md", ".json", ".sha256"):
        as_crlf(frozen / f"{NAME}{ext}", other / f"{NAME}{ext}")
    assert hashlib.sha256((other / f"{NAME}.md").read_bytes()).hexdigest() != lf(MD)  # the bytes do differ
    for folder in (frozen, other):
        for given in (code, crlf_code):
            assert pr.state(folder, given) == (key, None)


def test_an_edited_text_json_or_hash_file_closes_the_interlock(frozen: Path):
    md, js, sums = (frozen / f"{NAME}{ext}" for ext in (".md", ".json", ".sha256"))
    good = {path: path.read_bytes() for path in (md, js, sums)}

    def restored() -> bool:
        for path, data in good.items():
            path.write_bytes(data)
        return pr.state(frozen)[1] is None

    for old, new in ((b"0.94^m", b"0.95^m"), (b"64 to 72%", b"60 to 76%")):
        assert old in good[md]
        md.write_bytes(good[md].replace(old, new))
        assert pr.state(frozen) == (None, "prereg_changed") and restored()
    assert b'"LATE_ROWS": 60' in good[js]
    js.write_bytes(good[js].replace(b'"LATE_ROWS": 60', b'"LATE_ROWS": 90'))
    assert pr.state(frozen) == (None, "prereg_changed") and restored()
    js.unlink()
    assert pr.state(frozen) == (None, "prereg_changed") and restored()
    for words in ("", "not a hash line\n", f"{lf(md)}  {md.name}\n{FROZEN_LINE}\n", f"{FROZEN_LINE}\n"):
        sums.write_text(words, encoding="utf-8")
        assert pr.state(frozen) == (None, "prereg_changed"), words
    assert restored()
    sums.unlink()
    assert pr.state(frozen) == (None, "no_prereg") and restored()


def test_an_addendum_must_be_frozen_too(frozen: Path):
    key, _ = pr.state(frozen)
    extra = frozen / f"{NAME}.addendum-1.md"
    extra.write_text("An addendum nobody froze.\n", encoding="utf-8")
    assert pr.state(frozen) == (None, "prereg_changed")
    freeze(frozen)
    assert pr.state(frozen) == (key, None)  # the key is over the text and the .json only
    extra.write_text("Another wording.\n", encoding="utf-8")
    assert pr.state(frozen) == (None, "prereg_changed")


def test_a_hash_file_without_a_readable_freeze_time_is_no_freeze(draft: Path):
    for line in ("# no frozen line", "frozen", "frozen soon", "frozen 2026-12-25T01:02:03Z"):
        freeze(draft, line)
        assert pr.state(draft) == (None, "prereg_changed") and pr.frozen_at(draft) is None, line
    freeze(draft)
    assert pr.state(draft)[1] is None and pr.frozen_at(draft) == FROZEN_AT


@pytest.mark.parametrize("change", [
    lambda b: b["constants"].update(DECAY=0.97), lambda b: b["constants"].update(WINDOW=60),
    lambda b: b["constants"]["STOP_MAX"].update({"68": 20}),
    lambda b: b["constants"]["PART_LIMITS"].update({"68": [0.5, 0.8]}), lambda b: b["constants"].pop("LATE_ROWS"),
    lambda b: b["constants"].update(EXTRA=1), lambda b: b.pop("constants"),
    lambda b: b["code"].update({MODULE: "0" * 64}), lambda b: b["code"].update({VERSION_2: "0" * 64}),
    lambda b: b["code"].update({VERSION_1: None}), lambda b: b["code"].pop(MODULE), lambda b: b["code"].pop(VERSION_2),
    lambda b: b["code"].pop(VERSION_1), lambda b: b["code"].update(calendar_sha256="0" * 64),
    lambda b: b["code"].pop("calendar_sha256"), lambda b: b.pop("code"),
])  # fmt: skip
def test_a_frozen_json_that_does_not_describe_the_code_is_code_changed(draft: Path, change):
    edit_json(draft, change)
    freeze(draft)  # frozen as it is: the text is unchanged, the code is not the frozen code
    assert pr.state(draft) == (None, "code_changed")


@pytest.mark.parametrize("name", [MODULE, VERSION_2, VERSION_1])
def test_a_changed_or_missing_module_is_code_changed(frozen: Path, tmp_path: Path, name: str):
    copy = as_lf(pr.CODE[name], tmp_path / "copy.py")
    code = {**pr.CODE, name: copy}
    assert pr.state(frozen, code)[1] is None
    copy.write_bytes(copy.read_bytes() + b"\n")  # one more empty line
    assert pr.state(frozen, code) == (None, "code_changed")
    copy.unlink()
    assert pr.state(frozen, code) == (None, "code_changed")
    assert pr.state(frozen)[1] is None


@pytest.mark.parametrize("constant, value", [
    ("DECAY", 0.97), ("WINDOW", 60), ("MAX_MISSING_DAYS", 10), ("STOP_MAX", {"68": 20, "95": 45}), ("YEARS_SHARE", 0.5),
    ("JUDGED_UNTIL", 20818), ("RATIO_LIMITS", (0.5, 2.0)),
])  # fmt: skip
def test_a_constant_changed_in_the_running_code_is_code_changed(frozen: Path, monkeypatch, constant: str, value):
    monkeypatch.setattr(vn, constant, value)
    assert pr.state(frozen) == (None, "code_changed")


@pytest.mark.parametrize("name", [MODULE, VERSION_2, VERSION_1])
@pytest.mark.parametrize("loaded", ["0" * 64, None])
def test_a_process_that_loaded_another_module_stays_closed_after_a_checkout(frozen: Path, monkeypatch, body, name, loaded):
    """The file on disk is the pinned one again, but this process still runs what it loaded: only a restart helps."""
    monkeypatch.setitem(pr.LOADED, name, loaded)
    assert pr.state(frozen) == (None, "code_changed")
    problems = pr.code_problems(body)
    assert len(problems) == 1 and name in problems[0] and "restart" in problems[0]


def test_a_changed_calendar_is_code_changed(frozen: Path, monkeypatch):
    pinned = pr.calendar_sha256()
    day = sessions.days_from_civil(2027, 6, 1)
    changes = (sessions._closed_day(day, "unplanned"), sessions._early_close(day, "unplanned", 13, 0))

    def fingerprint() -> str:
        monkeypatch.setattr(pr2, "_calendar", None)  # worked out once per process, by version 2's function
        return pr.calendar_sha256()

    for change in changes:
        with monkeypatch.context() as patch:
            patch.setitem(sessions._HOLIDAYS, 2027, (*sessions.holidays(2027), change))
            assert fingerprint() != pinned
            assert pr.state(frozen) == (None, "code_changed")
    assert fingerprint() == pinned and pr.state(frozen)[1] is None


@pytest.mark.parametrize("held", [".sha256", ".md", ".json", MODULE, VERSION_2, VERSION_1])
def test_a_file_held_for_a_moment_closes_the_interlock_only_for_that_moment(frozen, tmp_path, monkeypatch, held: str):
    """A scanner, a backup or an editor may hold a file for a second. That is no change: the next call reads it again."""
    code = {name: as_lf(path, tmp_path / path.name) for name, path in pr.CODE.items()}
    target = code.get(held, frozen / f"{NAME}{held}")
    real = Path.read_bytes

    def locked(path: Path) -> bytes:
        if path == target:
            raise PermissionError(13, "Permission denied")  # what Windows gives
        return real(path)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", locked)
        for _ in range(2):
            assert pr.state(frozen, code) == (None, "code_changed" if held in code else "prereg_changed")
    key, reason = pr.state(frozen, code)
    assert reason is None and key == pr.state(frozen)[0]


def test_a_freeze_time_that_has_not_come_is_no_freeze_yet(frozen: Path):
    """Local time written as UTC, for instance: rows of the forward log would be older than their own freeze."""
    key = pr.state(frozen)[0]
    for _ in range(2):
        assert pr.state(frozen, now=FROZEN_AT - 1) == (None, "frozen_later")
        assert pr.state(frozen, now=FROZEN_AT) == pr.state(frozen, now=FROZEN_AT + 1e9) == (key, None)
    md = frozen / f"{NAME}.md"
    md.write_bytes(md.read_bytes() + b"One more line.\n")
    assert pr.state(frozen, now=FROZEN_AT - 1) == (None, "prereg_changed")  # the graver reason first


def test_the_answer_is_kept_until_a_file_changes_and_is_never_an_exception(frozen: Path, monkeypatch, tmp_path: Path):
    key, _ = pr.state(frozen)
    calls = []

    def broken(*args, **kwargs):
        calls.append(args)
        raise RuntimeError("cannot be read")

    monkeypatch.setattr(e1_prereg, "check", broken)
    assert pr.state(frozen) == (key, None) and calls == []  # every 5 seconds the server asks: nothing is read again
    md = frozen / f"{NAME}.md"
    md.write_bytes(md.read_bytes() + b"\n")
    assert pr.state(frozen) == (None, "prereg_changed") and len(calls) == 1  # closed, not raised
    assert pr.state(tmp_path / "elsewhere")[0] is None
