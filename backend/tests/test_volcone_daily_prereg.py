"""The pre-registration of the cone's model version 2 (docs/prereg/2026-12-23-volcone-v2-daily.*) and its interlock,
backend/app/volcone_daily_prereg.py.

The real folder is only read: every frozen state here is made in tmp_path, from copies. The .sha256 file is the owner's
freeze and is never written by a test; until it exists the real state is ``no_prereg``.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import time
from pathlib import Path

import pytest

from backend.app import e1_prereg
from backend.app import volcone_daily_prereg as pr
from backend.app.core import sessions
from backend.app.core import volcone as v1
from backend.app.core import volcone_daily as vd

NAME = "2026-12-23-volcone-v2-daily"
FOLDER = Path(__file__).resolve().parents[2] / "docs" / "prereg"
MD, JSON, SHA = (FOLDER / f"{NAME}{ext}" for ext in (".md", ".json", ".sha256"))
MODULE, VERSION_1 = "backend/app/core/volcone_daily.py", "backend/app/core/volcone.py"
VERSION_1_FROZEN = "6e391a38bd2888ecdae8aa8243e508c0bbe860d0e1dd1cdfbe73d9c823e56044"
FROZEN_LINE = "frozen 2026-12-24 01:02:03 UTC"
FROZEN_AT = 1798074123.0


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


# --- the documents ----------------------------------------------------------------------------------------------------


def test_the_json_repeats_every_constant_of_the_module():
    body = json.loads(JSON.read_text(encoding="utf-8"))
    assert body["name"] == pr.NAME == NAME and body["model_version"] == vd.MODEL_VERSION == 2
    assert set(body["constants"]) == set(pr.CONSTANTS) and body["constants"] == pr.constants()
    # a constant added to the module later cannot be forgotten: only names worked out from others are left out
    names = {n for n, value in vars(vd).items() if n.isupper() and not n.startswith("_") and not callable(value)}
    assert names - set(pr.CONSTANTS) == {"PRICE_KEYS", "EDGE_KEYS", "MAX_STEP"} and set(pr.CONSTANTS) <= names
    assert body["calendar"] == sessions.CALENDAR_LABEL
    assert body["registered_file"]["sha256"] == vd.REGISTERED_SHA256
    assert body["settlement"]["unscorable"] == ["no_candles", "not_verified"]
    assert set(body["verdicts"]) == {"ok", "narrow", "wide"}


def test_the_json_pins_this_module_version_1_and_the_calendar():
    pinned = json.loads(JSON.read_text(encoding="utf-8"))["code"]
    assert pinned == {MODULE: lf(Path(vd.__file__)), VERSION_1: lf(Path(v1.__file__)),
                      "calendar_sha256": pr.calendar_sha256(), "calendar_years": list(pr.CALENDAR_YEARS)}
    assert set(pr.CODE) == {MODULE, VERSION_1} and pr.LOADED == {MODULE: pinned[MODULE], VERSION_1: pinned[VERSION_1]}
    assert pr.code_problems(json.loads(JSON.read_text(encoding="utf-8"))) == []


def test_version_1_still_has_its_frozen_hash():
    assert lf(Path(v1.__file__)) == VERSION_1_FROZEN
    assert VERSION_1_FROZEN in (FOLDER / "2026-12-20-volcone-v1.sha256").read_text(encoding="utf-8")
    assert json.loads(JSON.read_text(encoding="utf-8"))["code"][VERSION_1] == VERSION_1_FROZEN


def test_the_text_states_the_numbers_of_the_code():
    text = " ".join(MD.read_text(encoding="utf-8").split())
    ten_years, looks = vd.LOOKBACK_DAYS["10y"], vd.GIVE_UP_LOOKS
    for phrase in (
        vd.REGISTERED_SHA256, "**First close used: 1974-12-31.**", f"within {ten_years:,} days before the last usable one",
        "percentiles 2.5, 16, 50, 84 and 97.5", "`anchor * exp(q)`", "A row dated D is used from D + 2 days 00:00 UTC on",
        f"A Sunday row less than {vd.SUNDAY_ROW_DAYS} days older than the newest row is left out",
        f"a one-row log return above {vd.MAX_ABS_RETURN} in size, or with more than {vd.MAX_GAP_DAYS} calendar days between",
        f"At least {vd.MIN_SEPARATE} separate windows and {vd.MIN_SAMPLES:,} returns at the horizon",
        "a trading day is a New York date (turning at 18:00) from Monday to Friday without a full holiday closure",
        "The one-hour daily break counts as open, as in version 1",
        "that last hour (17:00 to 18:00 New York) counts as open, like the daily break",
        f"at most {vd.FILE_MAX_AGE_DAYS} days older than the origin; above {vd.FILE_OLD_DAYS} days the page asks",
        "04:00 UTC (12:00 in Ulaanbaatar) of every trading day (1d), and of every fifth trading day counted from Monday "
        "2025-12-15",
        f"at most {vd.MAX_LATE} s after the origin", f"{vd.GIVE_UP_DAYS} days after the end", f"{looks:,} times",
        f"`default_rng({vd.BOOT_SEED}).integers(0, w, ({vd.BOOT_DRAWS}, w))`",
        "300 scored rows (1d) or 150 (5d) from at least 52 UTC weeks", "**Separate is not independent**",
        "holds a row with one price (its high equal to its low)", "No level of the file is ever shown as a price of the feed",
        *(f"{vd.EXPECTED_ORIGINS[h][lb]:,}" for h in vd.HORIZONS for lb in vd.LOOKBACK_DAYS),
    ):  # fmt: skip
        assert phrase in text, phrase
    assert "`no_candles`" in text and "`not_verified`" in text and "«дохио»" in text


def test_the_documents_are_fit_for_a_public_repository():
    for path in (MD, JSON):
        text = path.read_text(encoding="utf-8")
        assert "сигнал" not in text.casefold()
        assert not re.search(r"[A-Za-z]:[\\/]|[\\/]Users[\\/]|\S@\S", text), path  # no local path, no address
        assert not re.search(r"\d{2}/\d{2}/\d{4}", text), path  # no row in the vendor's form


# --- the interlock ----------------------------------------------------------------------------------------------------


def test_the_real_folder_is_not_frozen_or_frozen_as_a_whole():
    key, reason = pr.state()
    if not SHA.exists():
        assert (key, reason) == (None, "no_prereg") and pr.frozen_at() is None
        return
    assert reason is None and re.fullmatch(r"[0-9a-f]{64}", key)
    found = e1_prereg.check(FOLDER, NAME)
    assert found["ok"], found["message"]
    assert (found["files"][MD.name], found["files"][JSON.name]) == (lf(MD), lf(JSON)) and pr.frozen_at() == found["frozen_at"]


def test_without_a_hash_file_there_is_no_key(draft: Path):
    assert pr.state(draft) == pr.state(str(draft)) == pr.state(draft / "nowhere") == (None, "no_prereg")
    assert pr.frozen_at(draft) is None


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
    # a hash file that names the CRLF bytes (Get-FileHash in such a checkout) is accepted and gives the same key too
    raw = [f"{hashlib.sha256((other / n).read_bytes()).hexdigest()}  {n}" for n in (f"{NAME}.md", f"{NAME}.json")]
    for folder in (frozen, other):
        (folder / f"{NAME}.sha256").write_text("\n".join([*raw, FROZEN_LINE, ""]), encoding="utf-8")
        assert pr.state(folder) == (key, None)


def test_an_edited_text_json_or_hash_file_closes_the_interlock(frozen: Path):
    md, js, sums = (frozen / f"{NAME}{ext}" for ext in (".md", ".json", ".sha256"))
    good = {path: path.read_bytes() for path in (md, js, sums)}

    def restored() -> bool:
        for path, data in good.items():
            path.write_bytes(data)
        return pr.state(frozen)[1] is None

    md.write_bytes(good[md].replace(b"2.5, 16, 50, 84 and 97.5", b"2.5, 17, 50, 84 and 97.5"))
    assert pr.state(frozen) == (None, "prereg_changed") and restored()
    js.write_bytes(good[js].replace(b'"MIN_SEPARATE": 200', b'"MIN_SEPARATE": 100'))
    assert pr.state(frozen) == (None, "prereg_changed") and restored()
    js.unlink()
    assert pr.state(frozen) == (None, "prereg_changed") and restored()
    for text in ("", "not a hash line\n", f"{lf(md)}  {md.name}\n{FROZEN_LINE}\n", f"{FROZEN_LINE}\n"):
        sums.write_text(text, encoding="utf-8")
        assert pr.state(frozen) == (None, "prereg_changed"), text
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
    for line in ("# no frozen line", "frozen", "frozen soon", "frozen 2026-12-24T01:02:03Z"):
        freeze(draft, line)
        assert pr.state(draft) == (None, "prereg_changed") and pr.frozen_at(draft) is None, line
    freeze(draft)
    assert pr.state(draft)[1] is None and pr.frozen_at(draft) == FROZEN_AT


@pytest.mark.parametrize("change", [
    lambda b: b["constants"].update(MIN_SAMPLES=999), lambda b: b["constants"]["GATE"].update({"5d": [104, 52]}),
    lambda b: b["constants"].pop("GATE"), lambda b: b["constants"].update(EXTRA=1), lambda b: b.pop("constants"),
    lambda b: b["code"].update({MODULE: "0" * 64}), lambda b: b["code"].update({VERSION_1: None}),
    lambda b: b["code"].pop(VERSION_1), lambda b: b["code"].update(calendar_sha256="0" * 64),
    lambda b: b["code"].pop("calendar_sha256"), lambda b: b.pop("code"),
])  # fmt: skip
def test_a_frozen_json_that_does_not_describe_the_code_is_code_changed(draft: Path, change):
    edit_json(draft, change)
    freeze(draft)  # frozen as it is: the text is unchanged, the code is not the frozen code
    assert pr.state(draft) == (None, "code_changed")


@pytest.mark.parametrize("name", [MODULE, VERSION_1])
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
    ("MIN_SEPARATE", 100), ("USE_LAG_DAYS", 1), ("GATE", {"1d": (300, 12), "5d": (150, 52)}),
])  # fmt: skip
def test_a_constant_changed_in_the_running_code_is_code_changed(frozen: Path, monkeypatch, constant: str, value):
    monkeypatch.setattr(vd, constant, value)
    assert pr.state(frozen) == (None, "code_changed")


@pytest.mark.parametrize("loaded", ["0" * 64, None])
def test_a_process_that_loaded_another_module_stays_closed_after_a_checkout(frozen: Path, monkeypatch, loaded):
    """The file on disk is the pinned one again, but this process still runs what it loaded: only a restart helps."""
    monkeypatch.setitem(pr.LOADED, MODULE, loaded)
    assert pr.state(frozen) == (None, "code_changed")
    problems = pr.code_problems(json.loads(JSON.read_text(encoding="utf-8")))
    assert len(problems) == 1 and MODULE in problems[0] and "restart" in problems[0]


def test_a_changed_calendar_is_code_changed(frozen: Path, monkeypatch):
    pinned = pr.calendar_sha256()
    day = sessions.days_from_civil(2027, 6, 1)
    extra = sessions._closed_day(day, "unplanned")
    early = sessions._early_close(day, "unplanned", 13, 0)

    def fingerprint() -> str:
        monkeypatch.setattr(pr, "_calendar", None)  # worked out once per process
        monkeypatch.setattr(pr, "_seen", {})
        return pr.calendar_sha256()

    with monkeypatch.context() as patch:
        patch.setitem(sessions._HOLIDAYS, 2027, (*sessions.holidays(2027), extra))
        assert fingerprint() != pinned
        assert pr.state(frozen) == (None, "code_changed")
    with monkeypatch.context() as patch:
        patch.setitem(sessions._HOLIDAYS, 2027, (*sessions.holidays(2027), early))
        assert fingerprint() != pinned
    assert fingerprint() == pinned and pr.state(frozen)[1] is None


@pytest.mark.parametrize("held", [".sha256", ".md", ".json", MODULE, VERSION_1])
def test_a_file_held_for_a_moment_closes_the_interlock_only_for_that_moment(frozen: Path, tmp_path: Path, monkeypatch, held: str):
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


def test_a_module_held_for_a_moment_at_the_start_is_read_again(monkeypatch):
    fails, waits, real = [1, 1], [], e1_prereg.lf_sha256

    def locked(path: Path) -> str:
        if fails:
            fails.pop()
            raise PermissionError(13, "Permission denied")
        return real(path)

    monkeypatch.setattr(e1_prereg, "lf_sha256", locked)
    monkeypatch.setattr(time, "sleep", waits.append)
    assert pr._loaded(pr.CODE[MODULE]) == lf(pr.CODE[MODULE]) and 0 < sum(waits) < 2
    fails[:] = [1] * 100
    assert pr._loaded(pr.CODE[MODULE]) is None and sum(waits) < 5  # given up: this process stays closed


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
