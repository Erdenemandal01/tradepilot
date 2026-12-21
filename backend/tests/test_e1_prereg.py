"""backend/app/e1_prereg.py: the E1 decision rule's pre-registration check and its page state.

Copies of the real documents in tmp_path only; the real folder is only read.
"""

from __future__ import annotations

import codecs
import hashlib
import json
import shutil
from pathlib import Path

import pytest

from backend.app import e1_prereg as ep
from backend.app.core import e1rule as er
from backend.app.core import shadow as shd

ROOT = Path(__file__).resolve().parents[2]
PREREG = ROOT / "docs" / "prereg"
NAME = ep.PREREG_NAME


def lf(path: Path) -> str:
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def hash_text(folder: Path, frozen: str = "frozen 2026-12-21 12:00:00 UTC") -> str:
    lines = ["# SHA-256 per file, LF form (evaluate_e1 --hashes); frozen on the owner's approval."]
    names = [f"{NAME}.md", f"{NAME}.json", *sorted(p.name for p in folder.glob(f"{NAME}.addendum*"))]
    lines += [f"{lf(folder / n)}  {n}" for n in names]
    return "\n".join([*lines, frozen, ""])


@pytest.fixture()
def draft(tmp_path: Path) -> Path:
    """A copy of the real .md and .json without a hash file (the state before the owner's freeze)."""
    folder = tmp_path / "prereg"
    folder.mkdir()
    for suffix in (".md", ".json"):
        shutil.copyfile(PREREG / f"{NAME}{suffix}", folder / f"{NAME}{suffix}")
    return folder


@pytest.fixture()
def frozen(draft: Path) -> Path:
    (draft / f"{NAME}.sha256").write_text(hash_text(draft), encoding="utf-8")
    return draft


def test_the_documents_name_the_rule_and_pin_the_current_e1rule() -> None:
    data = json.loads((PREREG / f"{NAME}.json").read_text(encoding="utf-8"))
    assert data["name"] == NAME
    assert ep.code_problems(data) == []
    sha = data["code"]["e1rule_py_sha256"]
    assert sha == lf(ep.E1RULE_PATH)
    text = (PREREG / f"{NAME}.md").read_text(encoding="utf-8")
    assert f"`{sha}`" in text
    for needed in (
        "fixed AFTER most of its data was seen", "101st closed one", "default_rng(20261221)", "On on-time rows",
        "not evidence that E1 is worse", "a PASS is out of reach", "not a blind test", "never announced",
    ):  # fmt: skip
        assert needed in " ".join(text.split()), needed
    assert "сигнал" not in text


def test_a_folder_without_the_hash_file_is_draft(draft: Path) -> None:
    found = ep.check(draft)
    assert not found["ok"] and found["reason"] == "prereg_hash_missing"
    assert ep.status(draft) == {"state": "draft", "evaluated": None}


def test_a_correct_copy_is_frozen(frozen: Path) -> None:
    found = ep.check(frozen)
    assert found["ok"] and found["reason"] is None
    assert found["sha256"] == lf(frozen / f"{NAME}.md") and found["json_sha256"] == lf(frozen / f"{NAME}.json")
    assert found["frozen"] == "2026-12-21 12:00:00 UTC" and found["frozen_at"] == 1797854400.0
    assert found["json"]["name"] == NAME and found["addenda"] == []
    assert ep.status(frozen) == {"state": "frozen", "evaluated": None}


@pytest.mark.parametrize("form", ["lf", "crlf"])
def test_line_endings_are_not_part_of_a_hash(frozen: Path, form: str) -> None:
    for suffix in (".md", ".json"):
        path = frozen / f"{NAME}{suffix}"
        data = path.read_bytes().replace(b"\r\n", b"\n")
        path.write_bytes(data if form == "lf" else data.replace(b"\n", b"\r\n"))
    assert ep.check(frozen)["ok"]


def test_an_edited_md_is_changed(frozen: Path) -> None:
    md = frozen / f"{NAME}.md"
    md.write_bytes(md.read_bytes().replace(b"101st closed one", b"100th closed one"))
    found = ep.check(frozen)
    assert found["reason"] == "prereg_changed" and f"{NAME}.md" in found["message"]
    assert ep.status(frozen)["state"] == "changed"


def test_a_changed_e1rule_is_changed(frozen: Path, tmp_path: Path) -> None:
    edited = tmp_path / "e1rule.py"
    edited.write_bytes(ep.E1RULE_PATH.read_bytes().replace(b"GATE = 101", b"GATE = 100"))
    problems = ep.code_problems(ep.check(frozen)["json"], edited)
    assert len(problems) == 1 and "core/e1rule.py has SHA-256" in problems[0]
    assert ep.status(frozen, e1rule_path=edited)["state"] == "changed"
    assert ep.status(frozen)["state"] == "frozen"
    for name, data in (("lf.py", ep.E1RULE_PATH.read_bytes().replace(b"\r\n", b"\n")),
                       ("crlf.py", ep.E1RULE_PATH.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))):  # fmt: skip
        (tmp_path / name).write_bytes(data)
        assert ep.code_problems(ep.check(frozen)["json"], tmp_path / name) == []
    assert ep.code_problems(ep.check(frozen)["json"], tmp_path / "missing.py") == ["core/e1rule.py is missing"]


def test_the_json_numbers_must_equal_the_code(frozen: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = ep.check(frozen)["json"]
    for path, value in (("gate.min_closed_e1", 100), ("statistics.seed", 20261210), ("variant.tp_atr", 2.0),
                        ("sample.tolerance_relative", 1e-9), ("outcomes.costs_usd_round_trip.stress", 0.5)):  # fmt: skip
        edited = json.loads(json.dumps(data))
        parent = edited
        *head, last = path.split(".")
        for key in head:
            parent = parent[key]
        parent[last] = value
        problems = ep.code_problems(edited)
        assert len(problems) == 1 and problems[0].startswith(path), (path, problems)
    edited = json.loads(json.dumps(data))
    edited["sample"]["excluded_in_order"] = ["late_decided"]
    assert any("excluded_in_order" in p for p in ep.code_problems(edited))
    monkeypatch.setattr(shd, "E1", shd.ShadowVariant("E1", 2.5, 1.5))
    assert any("core/shadow.py E1" in p for p in ep.code_problems(data))


def test_the_code_check_names_the_on_time_bound(frozen: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ep.qa, "LATE_FILL_TOLERANCE", 90)
    assert any("LATE_FILL_TOLERANCE" in p for p in ep.code_problems(ep.check(frozen)["json"]))


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16"])
def test_bom_and_utf16_hash_files_are_read(frozen: Path, encoding: str) -> None:
    sums = frozen / f"{NAME}.sha256"
    sums.write_bytes(sums.read_text(encoding="utf-8").replace("\n", "\r\n").encode(encoding))
    assert sums.read_bytes().startswith((codecs.BOM_UTF8, codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE))
    found = ep.check(frozen)
    assert found["ok"] and found["frozen_at"] == 1797854400.0


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (b"\x80\x81\n", "prereg_hash_unreadable"),
        (b"this is not a hash line\n", "prereg_hash_unreadable"),
        (b"frozen 2026-12-21\n", "prereg_hash_incomplete"),
    ],
)
def test_broken_hash_files_are_refused_by_name(frozen: Path, content: bytes, reason: str) -> None:
    (frozen / f"{NAME}.sha256").write_bytes(content)
    assert ep.check(frozen)["reason"] == reason
    assert ep.status(frozen)["state"] == "changed"


def test_an_addendum_must_be_named_and_a_named_file_must_exist(frozen: Path) -> None:
    extra = frozen / f"{NAME}.addendum-1.md"
    extra.write_text("an addendum nobody froze\n", encoding="utf-8")
    found = ep.check(frozen)
    assert found["reason"] == "prereg_hash_incomplete" and extra.name in found["message"]
    (frozen / f"{NAME}.sha256").write_text(hash_text(frozen), encoding="utf-8")
    assert ep.check(frozen)["ok"] and ep.check(frozen)["addenda"] == [extra.name]
    extra.unlink()
    assert ep.check(frozen)["reason"] == "prereg_file_missing"


def test_a_json_of_another_name_is_unreadable(frozen: Path) -> None:
    js = frozen / f"{NAME}.json"
    js.write_text(js.read_text(encoding="utf-8").replace(f'"name": "{NAME}"', '"name": "other"'), encoding="utf-8")
    (frozen / f"{NAME}.sha256").write_text(hash_text(frozen), encoding="utf-8")
    assert ep.check(frozen)["reason"] == "prereg_unreadable"
    js.write_text("{not json", encoding="utf-8")
    (frozen / f"{NAME}.sha256").write_text(hash_text(frozen), encoding="utf-8")
    assert ep.check(frozen)["reason"] == "prereg_unreadable"


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("2026-12-21 12:00:00 UTC", 1797854400.0), ("2026-12-21 12:00 UTC", 1797854400.0),
        ("2026-12-21", 1797811200.0), ("YYYY-MM-DD HH:MM:SS UTC", None), ("", None), (None, None),
    ],
)  # fmt: skip
def test_frozen_times(line: str | None, expected: float | None) -> None:
    assert ep.frozen_time(line) == expected


def test_guard_states(frozen: Path) -> None:
    guard = frozen / f"{NAME}.evaluated"
    assert ep.guard_state(frozen) is None
    guard.write_text(json.dumps({"state": "evaluated", "passed": False, "cut": 1797900000.5}), encoding="utf-8")
    assert ep.guard_state(frozen) == {"state": "evaluated", "passed": False, "cut": 1797900000.5}
    guard.write_text(json.dumps({"state": "running", "started": "2027-01-01 00:00 UTC"}), encoding="utf-8")
    assert ep.guard_state(frozen) == {"state": "running", "passed": None, "cut": None}
    for broken in ({"state": "evaluated", "passed": "no", "cut": 1.0}, {"state": "evaluated", "passed": True},
                   {"state": "evaluated", "passed": True, "cut": True}, [1, 2]):  # fmt: skip
        guard.write_text(json.dumps(broken), encoding="utf-8")
        assert ep.guard_state(frozen)["state"] == "running", broken


def test_status_never_raises_on_an_unreadable_guard(frozen: Path) -> None:
    (frozen / f"{NAME}.evaluated").mkdir()  # exists, cannot be read as a file
    assert ep.status(frozen) == {"state": "frozen", "evaluated": {"state": "running", "passed": None, "cut": None}}
    assert ep.status(frozen / "nowhere") == {"state": "draft", "evaluated": None}


def test_status_never_raises_when_the_check_breaks(frozen: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_args: object, **_kwargs: object) -> dict:
        raise RuntimeError("unexpected")

    monkeypatch.setattr(ep, "check", broken)
    (frozen / f"{NAME}.md").touch()  # a new stamp: no cached answer
    assert ep.status(frozen)["state"] == "changed"


def test_the_cache_sees_a_new_guard_and_a_new_hash_file(draft: Path) -> None:
    assert ep.status(draft) == {"state": "draft", "evaluated": None}
    (draft / f"{NAME}.sha256").write_text(hash_text(draft), encoding="utf-8")
    assert ep.status(draft)["state"] == "frozen"
    first = ep.status(draft)
    first["state"] = "edited by a caller"
    assert ep.status(draft)["state"] == "frozen"  # the cached answer is never shared
    (draft / f"{NAME}.evaluated").write_text(json.dumps({"state": "evaluated", "passed": True, "cut": 5.0}), encoding="utf-8")
    assert ep.status(draft) == {"state": "frozen", "evaluated": {"state": "evaluated", "passed": True, "cut": 5.0}}


def test_the_real_folder_has_a_state() -> None:
    found = ep.status()
    assert found["state"] in ep.STATES
    if found["state"] == "draft":
        assert ep.check()["reason"] == "prereg_hash_missing"
        assert not (PREREG / f"{NAME}.evaluated").exists()


def test_the_real_hash_file_names_the_code_at_the_freeze() -> None:
    """Frozen 2026-12-21 (the owner's approval): from then on the real folder must stay frozen."""
    sums = PREREG / f"{NAME}.sha256"
    assert ep.status()["state"] == "frozen"
    found = ep.check()
    assert found["ok"], found["message"]
    assert ep.code_problems(found["json"]) == []
    text = ep.read_hash_file(sums)
    assert f"backend/app/core/e1rule.py {lf(ep.E1RULE_PATH)}" in text
    assert "backend/app/core/simulate.py" in text and "backend/app/core/shadow.py" in text
    assert found["frozen_at"] is not None


def test_the_module_constants_follow_e1rule() -> None:
    assert ep.PREREG_NAME == er.PREREG_NAME == "2026-12-21-e1-decision"
    assert ep.PREREG_DIR == PREREG and ep.E1RULE_PATH.name == "e1rule.py" and ep.E1RULE_PATH.parent.name == "core"
    assert ep.guard_path() == PREREG / f"{NAME}.evaluated"
