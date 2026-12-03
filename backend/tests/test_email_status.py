"""A signal counts as emailed only after the SMTP send returned; failures keep a short reason; the texts
state the real status (rules experimental, Phase 4 backtest done, news filter off, no AI digest).

The mail server is a fake SMTP connection handed to the real ``SmtpNotifier`` (its ``connect``
hook): it accepts, refuses with an error that quotes an address, or times out. No network.
"""

from __future__ import annotations

import json
import logging
import smtplib
from typing import Any

import pytest

from backend.app import journal as jr
from backend.app import live, notify
from backend.app.live import LiveFeed
from backend.tests.test_live import (  # noqa: F401 - no_exported_settings is a fixture
    PC_AHEAD,
    UP,
    FakeClock,
    FakeSource,
    World,
    make_settings,
    no_exported_settings,
    opens_at,
)

PASSWORD = "smtp-app-password-123"
ADDRESS = "owner@example.com"
BACKTEST = {
    "state": "done", "variant": "current", "rule_status": "experimental", "costs": [0.13, 0.3, 0.6],
    "gate_met": "all", "intervals_include_zero": "all", "generated_at": "2026-11-24 11:07 UTC",
}  # fmt: skip


class FakeSmtp:
    """One fake SMTP connection: ``mode`` "ok", "refuse" (an error quoting an address) or "timeout"."""

    def __init__(self, mode: str) -> None:
        self.mode = mode
        self.sent: list[Any] = []
        self.logins: list[str] = []

    def __call__(self, host: str, port: int, timeout: float) -> "FakeSmtp":
        if self.mode == "timeout":
            raise TimeoutError("timed out")  # what a socket that waited `timeout` seconds raises
        return self

    def __enter__(self) -> "FakeSmtp":
        return self

    def __exit__(self, *exc: Any) -> None:
        return None

    def login(self, user: str, password: str) -> None:
        self.logins.append(user)
        if self.mode == "refuse":
            raise smtplib.SMTPAuthenticationError(535, f"5.7.8 bad password {password} for {ADDRESS}".encode())

    def send_message(self, message: Any) -> None:
        self.sent.append(message)


def smtp(mode: str) -> tuple[notify.SmtpNotifier, FakeSmtp]:
    server = FakeSmtp(mode)
    notifier = notify.SmtpNotifier(
        "smtp.example.com", 587, ADDRESS, PASSWORD, ADDRESS, [ADDRESS], timeout=1.0, connect=server
    )
    return notifier, server


def world_with_journal(tmp_path, monkeypatch, notifier: notify.Notifier) -> tuple[World, jr.Tracker]:
    monkeypatch.setattr(live, "REPLAY", 60)
    clock = FakeClock(opens_at(1399) + 3)
    pc = FakeClock(clock.now + PC_AHEAD)
    timer = FakeClock(5000.0)
    source = FakeSource(UP, 1400, clock)
    tracker = jr.Tracker(jr.Journal(tmp_path / "signals.db"), source, cost_usd=0.30, sleep=lambda s: None)
    feed = LiveFeed(
        source, make_settings(history_candles=1300), notifier, clock=pc, timer=timer, closed_hours=lambda t: False,
        journal=tracker, backtest_status=lambda: BACKTEST,
    )  # fmt: skip
    return World(feed, source, clock, pc, timer, notifier), tracker


def live_row(tracker: jr.Tracker) -> dict[str, Any]:
    rows = [row for row in tracker.journal.rows() if row["origin"] == jr.ORIGIN_LIVE]
    assert rows, "no announced signal yet"
    return rows[-1]


def test_a_signal_is_marked_sent_only_after_the_smtp_server_took_it(tmp_path, monkeypatch):
    notifier, server = smtp("ok")
    world, tracker = world_with_journal(tmp_path, monkeypatch, notifier)
    world.poll()
    snap = world.until_signal()
    assert snap["card"]["email"] == {"status": "sent", "reason": None, "at": world.clock.now}
    assert snap["alerts"][0]["code"] == "signal_emailed"
    row = live_row(tracker)
    assert (row["email_status"], row["email_reason"]) == ("sent", None)
    signal_mails = [m for m in server.sent if "зэрэглэл" in m["Subject"]]
    assert len(signal_mails) == 1
    world.feed.close()


@pytest.mark.parametrize("mode, reason", [("refuse", "SMTPAuthenticationError"), ("timeout", "TimeoutError")])
def test_a_failed_send_is_recorded_with_a_short_reason_and_shown_as_failed(tmp_path, monkeypatch, caplog, mode, reason):
    notifier, server = smtp(mode)
    world, tracker = world_with_journal(tmp_path, monkeypatch, notifier)
    with caplog.at_level(logging.INFO):
        world.poll()
        snap = world.until_signal()
    assert snap["card"]["email"]["status"] == "failed" and snap["card"]["email"]["reason"] == reason
    assert snap["alerts"][0]["code"] == "email_failed" and reason in snap["alerts"][0]["text"]
    assert snap["alerts"][1]["code"] == "signal_email_failed"  # the signal's own alert: never "emailed"
    assert "signal_emailed" not in [alert["code"] for alert in snap["alerts"]]
    row = live_row(tracker)
    assert (row["email_status"], row["email_reason"]) == ("failed", reason)
    body = jr.outcomes(tracker.journal, "all", "all", world.clock.now, 8, 0.3, origin="announced")
    assert body["rows"][0]["email"]["status"] == "failed"
    # No secret anywhere: not in the state, the journal, the API body or the server log.
    seen = json.dumps(snap, ensure_ascii=False) + json.dumps(body, ensure_ascii=False) + repr(row) + caplog.text
    assert PASSWORD not in seen and ADDRESS not in seen
    assert server.sent == []
    world.feed.close()


def test_without_smtp_the_status_is_not_configured(tmp_path, monkeypatch):
    world, tracker = world_with_journal(tmp_path, monkeypatch, notify.NullNotifier())
    world.poll()
    snap = world.until_signal()
    assert snap["card"]["email"] == {"status": "not_configured", "reason": None, "at": None}
    assert snap["alerts"][0]["code"] == "signal" and snap["email"] is False
    assert live_row(tracker)["email_status"] == "not_configured"
    world.feed.close()


def test_replayed_history_has_no_email_status(tmp_path, monkeypatch):
    world, tracker = world_with_journal(tmp_path, monkeypatch, notify.MemoryNotifier())
    world.poll()
    snap = world.feed.snapshot()
    assert snap["log"] and all(row["email"] is None for row in snap["log"])  # never announced by this run
    assert all(row["email_status"] is None for row in tracker.journal.rows())
    world.feed.close()


# --- the texts -----------------------------------------------------------------------------------------


def test_the_signal_email_states_the_real_status(tmp_path, monkeypatch):
    memory = notify.MemoryNotifier()
    world, _ = world_with_journal(tmp_path, monkeypatch, memory)
    world.poll()
    world.until_signal()
    (subject, body), = [m for m in memory.sent if "зэрэглэл" in m[0]]
    assert "туршилтын дүрэм" in body
    assert "Phase 4 backtest хийгдсэн" in body and "0.13 / 0.30 / 0.60 USD" in body and "хангагдсан" in body
    assert "95%-ийн интервал бүр 0-ийг агуулна" in body
    # This feed has no news filter: off, said plainly (Phase 5 is built; the text no longer promises it).
    assert "Мэдээний шүүлтүүр: унтраалттай (off)." in body and "Shadow / enforce" not in body
    # No digest wired to this feed: the grade fixed for the signal is B "disabled", said in words.
    assert "AI нэгтгэл: унтраалттай. AI зөвхөн зэрэглэл тогтооно." in body
    assert "Зэрэглэл B: AI нэгтгэл унтраалттай." in body and " · B зэрэглэл · " in subject
    assert "хийгдээгүй" not in body  # never "the backtest was not done"
    snap = world.feed.snapshot()
    assert snap["rules"]["backtest"] == BACKTEST and snap["rules"]["news_filter"] == "off"
    assert snap["rules"]["digest"] == "disabled" and snap["digest"]["status"] == "disabled"
    row = world.feed.snapshot()["log"][0]
    assert (row["grade"], row["grade_reason"], row["digest_id"]) == ("B", "disabled", None)
    world.feed.close()


@pytest.mark.parametrize(
    "status, expected",
    [
        (None, "хураангуй одоо уншигдсангүй"),
        ({"state": "missing"}, "хураангуй одоо уншигдсангүй"),
        ({**BACKTEST, "gate_met": "some", "intervals_include_zero": "some"}, "зарим зардалд л"),
        ({**BACKTEST, "gate_met": "none", "intervals_include_zero": "none"}, "хангагдаагүй"),
    ],
)
def test_no_status_text_ever_says_the_backtest_was_not_done(status, expected):
    lines = notify.status_lines(status)
    text = "\n".join(lines)
    assert expected in text and "хийгдээгүй" not in text
    assert lines[1].startswith("Мэдээний шүүлтүүр") and lines[2].startswith("AI нэгтгэл")


def test_the_backtest_status_is_read_from_the_dashboard_block():
    from backend.app import panels

    block = {
        "available": True, "generated_at": "x", "status": {"current": "experimental"},
        "gate": {"current": {
            "0.00": {"met": False, "interval": "includes 0", "reference_only": True},
            "0.13": {"met": True, "interval": "includes 0", "reference_only": False},
            "0.30": {"met": True, "interval": "includes 0", "reference_only": False},
        }},
    }  # fmt: skip
    status = panels.backtest_status(block)
    assert status["state"] == "done" and status["costs"] == [0.13, 0.3]  # the reference row is left out
    assert status["gate_met"] == "all" and status["intervals_include_zero"] == "all"
    assert panels.backtest_status({"available": False}) == {"state": "missing"}
    block["gate"]["current"]["0.30"]["met"] = False
    assert panels.backtest_status(block)["gate_met"] == "some"


def test_the_failure_kind_never_carries_the_servers_reply():
    notifier, _ = smtp("refuse")
    with pytest.raises(notify.NotifyError) as caught:
        notifier.send("s", "b")
    assert caught.value.kind == "SMTPAuthenticationError"
    assert PASSWORD not in str(caught.value) and ADDRESS not in str(caught.value)
    assert notify.failure_kind(caught.value) == "SMTPAuthenticationError"
    assert notify.failure_kind(UnicodeEncodeError("ascii", "x", 0, 1, "no")) == "UnicodeEncodeError"
