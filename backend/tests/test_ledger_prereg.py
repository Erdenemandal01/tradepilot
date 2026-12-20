"""The prediction ledger's pre-registration: docs/prereg/<PREREG_NAME>.{md,json} and, once frozen, .sha256.

Before the owner's freeze there is no .sha256 and the server must write nothing (``no_prereg``); after it every
file must match. These tests pass in both states and never skip.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

from backend.app import ledger as app_ledger
from backend.app.core import ledger as lg
from backend.app.ledger import PREREG_DIR, PREREG_NAME, calendar_sha256, check_prereg

MD = PREREG_DIR / f"{PREREG_NAME}.md"
JSON = PREREG_DIR / f"{PREREG_NAME}.json"
SUMS = PREREG_DIR / f"{PREREG_NAME}.sha256"


def test_the_frozen_json_equals_the_code_constants():
    assert PREREG_NAME == "2026-12-20-prediction-ledger"
    assert PREREG_DIR == Path(app_ledger.__file__).resolve().parents[2] / "docs" / "prereg"
    data = json.loads(JSON.read_text(encoding="utf-8"))
    assert data["name"] == PREREG_NAME and data["rule"] == lg.RULE == "ledger-1"
    assert data["frozen"] == lg.FROZEN
    assert set(data) >= {"name", "rule", "written", "calendar_sha256", "frozen"}


def test_the_calendar_fingerprint_in_the_json_is_the_codes():
    data = json.loads(JSON.read_text(encoding="utf-8"))
    assert data["calendar_sha256"] == calendar_sha256()
    assert calendar_sha256() in MD.read_text(encoding="utf-8")


def _sums(folder: Path, names: list[str], crlf: bool = False) -> None:
    lines = ["# SHA-256 per file; line endings are not part of it"]
    for n in names:
        lf = (folder / n).read_bytes().replace(b"\r\n", b"\n")
        lines.append(f"{hashlib.sha256(lf).hexdigest()}  {n}")
    lines.append("frozen 2026-12-20 12:00:00 UTC")
    text = "\n".join(lines) + "\n"
    (folder / f"{PREREG_NAME}.sha256").write_bytes(text.replace("\n", "\r\n").encode() if crlf else text.encode())


def test_the_hash_file_is_absent_or_names_the_md_and_the_json_in_any_line_ending_form(tmp_path):
    real = check_prereg()
    if SUMS.exists():  # frozen by the owner: everything must match
        assert real["ok"] is True and real["reason"] is None, real
        assert real["sha256"] in {hashlib.sha256(MD.read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
                                  hashlib.sha256(MD.read_bytes()).hexdigest()}  # fmt: skip
    else:  # not frozen yet: the server writes nothing
        assert real == {"ok": False, "reason": "no_prereg", "file": f"{PREREG_NAME}.md", "sha256": None}
    # The rules on a copy of today's files.
    folder = tmp_path / "prereg"
    folder.mkdir()
    for path in (MD, JSON):
        shutil.copy(path, folder / path.name)
    names = [MD.name, JSON.name]
    assert check_prereg(folder)["reason"] == "no_prereg"
    _sums(folder, names)
    ok = check_prereg(folder)
    assert ok["ok"] is True and ok["file"] == MD.name
    lf = (folder / MD.name).read_bytes().replace(b"\r\n", b"\n")
    (folder / MD.name).write_bytes(lf.replace(b"\n", b"\r\n"))  # checked out with CRLF: still the same text
    _sums(folder, names, crlf=True)
    assert check_prereg(folder)["ok"] is True
    (folder / MD.name).write_bytes(lf)
    assert check_prereg(folder)["ok"] is True
    _sums(folder, [MD.name])  # the .json not named
    assert check_prereg(folder)["reason"] == "prereg_mismatch"
    _sums(folder, names)
    (folder / f"{PREREG_NAME}.addendum-1.md").write_text("# Addendum 1\n", encoding="utf-8")
    assert check_prereg(folder)["reason"] == "prereg_mismatch"  # an addendum must be named too
    _sums(folder, [*names, f"{PREREG_NAME}.addendum-1.md"])
    assert check_prereg(folder)["ok"] is True
    (folder / MD.name).write_bytes(lf + b"one more line\n")
    assert check_prereg(folder)["reason"] == "prereg_mismatch"
    (folder / MD.name).write_bytes(lf)
    assert check_prereg(folder, calendar=lambda: "0" * 64)["reason"] == "prereg_mismatch"
    (folder / f"{PREREG_NAME}.sha256").write_text("not a hash line\n", encoding="utf-8")
    assert check_prereg(folder)["reason"] == "prereg_mismatch"


def test_the_hash_file_is_read_in_the_encodings_windows_powershell_writes(tmp_path):
    """As the S1 and cone readers: UTF-8 with a BOM (Out-File / Set-Content -Encoding UTF8 in PowerShell 5.1) and
    UTF-16 with a BOM (its ``>``) give the same answer as plain UTF-8; bytes that are no text are a mismatch."""
    folder = tmp_path / "prereg"
    folder.mkdir()
    for path in (MD, JSON):
        shutil.copy(path, folder / path.name)
    _sums(folder, [MD.name, JSON.name], crlf=True)
    sums = folder / f"{PREREG_NAME}.sha256"
    text = sums.read_bytes().decode("utf-8")
    plain = check_prereg(folder)
    assert plain["ok"] is True and plain["reason"] is None
    for name, data in {
        "utf-8 with a BOM": b"\xef\xbb\xbf" + text.encode("utf-8"),
        "utf-16 le with a BOM": b"\xff\xfe" + text.encode("utf-16-le"),
        "utf-16 be with a BOM": b"\xfe\xff" + text.encode("utf-16-be"),
    }.items():
        sums.write_bytes(data)
        assert check_prereg(folder) == plain, name
    sums.write_bytes(b"\x00\xff\xfe\x80 not text \xc3\x28")
    assert check_prereg(folder)["reason"] == "prereg_mismatch"
    sums.write_bytes(b"\xff\xfe" + b"\x00\xd8")  # a UTF-16 BOM, then a lone surrogate
    assert check_prereg(folder)["reason"] == "prereg_mismatch"


def test_the_md_states_every_frozen_number():
    text = MD.read_text(encoding="utf-8")
    for name, value in lg.FROZEN.items():
        assert f"| `{name}` | `{json.dumps(value, ensure_ascii=False)}` |" in text, name
    for number in ("7,776,000", "3,000", "345,600", "604,800", "20261220", "10000", "2,000", "0.025, 0.16, 0.5, 0.84, 0.975",
                   "60", "1/3", "124.5 h", "105,216", "70,940"):  # fmt: skip
        assert number in text, number
    for section in range(1, 15):
        assert f"\n## {section}. " in text, section
    assert "сигнал" not in text.casefold()
    assert "сигнал" not in JSON.read_text(encoding="utf-8").casefold()
