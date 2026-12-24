"""Email wording and delivery. No test opens a connection: SMTP is a fake object."""

from __future__ import annotations

import email
import email.policy
import os
import smtplib
import socket
import ssl
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from backend.app import notify
from backend.app.config import Settings
from backend.app.core import filters as fl
from backend.app.core.signal import BUY, HOLD, SELL
from backend.tests.test_filters import M15, START, proposal

MINUS = "−"  # the minus sign the emails use, not a hyphen


def sent(side: str, *, run_after: fl.Decision | None = None, at: int = START) -> fl.Decision:
    """A sent signal at 4000.00: zone 3999 to 4001, stop 6 away, target 8 away, valid for 30 minutes."""
    result = replace(proposal(side, at, entry=4000.0), indicators={"rsi": 61.3, "atr": 4.0})
    decision = fl.decide(result, h1_score=2 if side == BUY else -2, previous=run_after)
    assert decision.sent
    return decision


def message(decision: fl.Decision, offset_hours: int = 8) -> tuple[str, list[str]]:
    subject, body = notify.signal_message(decision, "XAUUSD", "M15", "binance", offset_hours)
    return subject, body.split("\n")


def line(lines: list[str], start: str) -> str:
    found = [text for text in lines if text.startswith(start)]
    assert len(found) == 1, f"expected one line starting with {start!r}, got {found}"
    return found[0]


def local_clock(utc_seconds: float, offset_hours: int) -> str:
    """HH:MM in a fixed-offset zone, worked out with datetime instead of notify.py."""
    return datetime.fromtimestamp(utc_seconds, timezone(timedelta(hours=offset_hours))).strftime("%H:%M")


# --- signal email -----------------------------------------------------------------


def test_a_buy_email_puts_the_stop_below_and_the_target_above_the_fill_price():
    subject, lines = message(sent(BUY))
    assert "XAUUSD" in subject and "BUY" in subject and "4000.00" in subject and "SELL" not in subject
    assert f"{MINUS}6.00" in line(lines, "SL:") and "3994.00" in line(lines, "SL:")
    assert "+8.00" in line(lines, "TP:") and "4008.00" in line(lines, "TP:")


def test_a_sell_email_puts_the_stop_above_and_the_target_below_the_fill_price():
    subject, lines = message(sent(SELL))
    assert "XAUUSD" in subject and "SELL" in subject and "4000.00" in subject and "BUY" not in subject
    assert "+6.00" in line(lines, "SL:") and "4006.00" in line(lines, "SL:")
    assert f"{MINUS}8.00" in line(lines, "TP:") and "3992.00" in line(lines, "TP:")


def test_the_email_names_symbol_timeframe_side_grade_zone_and_source():
    # The grade is the one the live feed fixed for the signal (Phase 8), never one made up here.
    graded = {"grade": "A", "reason": "agrees", "digest_id": "dg-20261203T09Z"}
    subject, body = notify.signal_message(sent(BUY), "XAUUSD", "M15", "binance", 8, grade=graded)
    lines = body.splitlines()
    assert all(part in lines[0] for part in ("XAUUSD", "M15", "BUY", " A "))
    assert " A " in subject
    assert "Зэрэглэл A: AI мэдээний чиглэл дохиотой нийцсэн." in lines
    zone = lines[1]
    assert "3999.00" in zone and "4001.00" in zone and "4000.00" in zone and "binance" in zone


@pytest.mark.parametrize(
    ("grade", "reason", "words"),
    [
        ("C", "against", "дохионы эсрэг"),
        ("B", "neutral", "саармаг"),
        ("B", "expired", "хугацаа дууссан"),
        ("B", "bad_sources", "эх сурвалж"),
        ("B", "no_evidence", "мэдээ байгаагүй"),
        ("B", "error", "алдаатай"),
        ("B", "no_digest", "гараагүй"),
        ("B", "disabled", "унтраалттай"),
    ],
)
def test_the_email_says_the_stored_grade_and_its_reason(grade, reason, words):
    subject, body = notify.signal_message(sent(SELL), "XAUUSD", "M15", "binance", 8, grade={"grade": grade, "reason": reason})
    assert f" {grade} зэрэглэл" in subject and f"Зэрэглэл {grade}: " in body and words in body


def test_without_a_stored_grade_the_email_invents_no_letter():
    subject, body = notify.signal_message(sent(BUY), "XAUUSD", "M15", "binance", 8)
    assert " ? зэрэглэл" in subject and "Зэрэглэл" not in body


def test_the_status_lines_name_the_digest_state():
    assert notify.digest_line(None) == "AI нэгтгэл: унтраалттай. AI зөвхөн зэрэглэл тогтооно."
    assert "буурах" in notify.digest_line({"status": "ready", "gold_bias": "bearish"})
    assert "өмнөх цагийнх" in notify.digest_line({"status": "stale", "gold_bias": "neutral"})
    assert "алдаатай" in notify.digest_line({"status": "error"})


def test_the_validity_is_a_clock_time_in_the_display_zone_with_its_length():
    decision = sent(BUY)
    expires = START + 2 * M15
    for offset in (8, 0, -5):
        _, lines = message(decision, offset)
        validity = [text for text in lines if f"(UTC{offset:+d})" in text]
        assert len(validity) == 1
        assert f"{local_clock(expires, offset)} " in validity[0] and "30 минут" in validity[0]
    assert local_clock(expires, 8) != local_clock(expires, 0)  # the zone really changes the text


def test_the_email_shows_both_scores_and_the_indicators():
    _, buy = message(sent(BUY))
    scores = line(buy, "Оноо:")
    assert "+4/5" in scores and "+2" in scores and "RSI 61.3" in scores and "ATR 4.00" in scores
    _, sell = message(sent(SELL))
    assert "-4/5" in line(sell, "Оноо:") and "-2" in line(sell, "Оноо:")


def test_the_run_line_appears_only_from_the_second_signal_of_a_run():
    first = sent(BUY)
    second = sent(BUY, run_after=first, at=START + 2 * M15)
    third = sent(BUY, run_after=second, at=START + 4 * M15)
    assert (first.run, second.run, third.run) == (1, 2, 3)
    _, lines = message(first)
    assert not any("Дараалсан" in text for text in lines)
    assert "Дараалсан 2 дахь BUY" in message(second)[1]
    assert "Дараалсан 3 дахь BUY" in message(third)[1]


def test_every_signal_email_says_it_is_experimental_and_not_advice():
    for side in (BUY, SELL):
        _, lines = message(sent(side))
        text = "\n".join(lines)
        assert "туршилтын" in text  # status: experimental
        assert "Санхүүгийн зөвлөгөө биш" in text  # not financial advice
        assert "Систем захиалга илгээдэггүй" in text  # the system sends no orders
        assert "MT5" in text and "зайгаар" in text  # set SL and TP by distance from the real fill


@pytest.mark.parametrize(
    "decision",
    [
        fl.decide(proposal(HOLD, START), h1_score=3, previous=None),
        fl.decide(proposal(BUY, START), h1_score=0, previous=None),  # HTF_CONFLICT
        fl.decide(proposal(SELL, START), h1_score=-2, previous=None, market_closed=True),
        fl.decide(proposal(BUY, START + M15), h1_score=2, previous=sent(BUY)),  # DUPLICATE
        fl.decide(proposal(None, START, reason="INSUFFICIENT_BARS"), h1_score=None, previous=None),
    ],
)
def test_a_decision_that_was_not_sent_has_no_email(decision):
    assert not decision.sent
    with pytest.raises(ValueError):
        notify.signal_message(decision, "XAUUSD", "M15", "binance", 8)


# --- a signal announced late (2026-12-23) -----------------------------------------------
#
# The two mails below were printed by the code before ``now`` existed: they are fixed text, not built by a helper.

PLAIN_SUBJECT = "[TradePilot] XAUUSD BUY · ? зэрэглэл · 4000.00"
PLAIN_MAIL = """\
XAUUSD · M15 · BUY · ? зэрэглэл
Орох бүс (binance ханшаар): 3999.00 – 4001.00 (жишиг 4000.00)
SL: орсон үнээс −6.00 (binance 3994.00)
TP: орсон үнээс +8.00 (binance 4008.00)
Хүчинтэй: 05:30 хүртэл (UTC+8), 30 минут
Оноо: +4/5 · H1 оноо: +2 · RSI 61.3 · ATR 4.00
Төлөв: туршилтын дүрэм. Phase 4 backtest-ийн хураангуй одоо уншигдсангүй (data/backtest_summary.json); дүнг самбараас шалгана уу.
Мэдээний шүүлтүүр: унтраалттай (off).
AI нэгтгэл: унтраалттай. AI зөвхөн зэрэглэл тогтооно.
Түвшнүүд binance-ийн ханшаар. SL, TP-г MT5 дээр орсон үнээсээ зайгаар нь тавина.
Санхүүгийн зөвлөгөө биш. Систем захиалга илгээдэггүй."""
FULL_SUBJECT = "[TradePilot] XAUUSD SELL · A зэрэглэл · 4000.00"
FULL_MAIL = """\
XAUUSD · M15 · SELL · A зэрэглэл
Орох бүс (binance ханшаар): 3999.00 – 4001.00 (жишиг 4000.00)
SL: орсон үнээс +6.00 (binance 4006.00)
TP: орсон үнээс −8.00 (binance 3992.00)
Хүчинтэй: 06:00 хүртэл (UTC+8), 30 минут
Оноо: -4/5 · H1 оноо: -2 · RSI 61.3 · ATR 4.00
Дараалсан 2 дахь SELL
Зэрэглэл A: AI мэдээний чиглэл дохиотой нийцсэн.
Төлөв: туршилтын дүрэм. Phase 4 backtest хийгдсэн: шалгуур бичигдсэнээрээ туршсан зардлуудад (0.13 / 0.30 / 0.60 USD) хангагдсан, гэвч 95%-ийн интервал бүр 0-ийг агуулна: давуу тал батлагдаагүй.
Мэдээний шүүлтүүр: shadow горим (бүртгэдэг, хаадаггүй). Календарь: бэлэн.
AI нэгтгэл: бэлэн; алтны чиглэл буурах тал руу. AI зөвхөн зэрэглэл тогтооно.
Түвшнүүд binance-ийн ханшаар. SL, TP-г MT5 дээр орсон үнээсээ зайгаар нь тавина.
Санхүүгийн зөвлөгөө биш. Систем захиалга илгээдэггүй."""


def plain_mail(**now: float | None) -> tuple[str, str]:
    """A BUY whose candle closed at START, with nothing optional."""
    return notify.signal_message(sent(BUY), "XAUUSD", "M15", "binance", 8, **now)


def full_mail(**now: float | None) -> tuple[str, str]:
    """The second SELL of a run (its candle closed at START + 2 * M15), with every optional line but the news note."""
    second = sent(SELL, run_after=sent(SELL), at=START + 2 * M15)
    return notify.signal_message(
        second, "XAUUSD", "M15", "binance", 8,
        {"state": "done", "costs": [0.13, 0.3, 0.6], "gate_met": "all", "intervals_include_zero": "all"},
        {"mode": "shadow", "calendar": "ready"},
        grade={"grade": "A", "reason": "agrees"}, digest={"status": "ready", "gold_bias": "bearish"}, **now,
    )  # fmt: skip


def test_without_now_every_byte_of_the_mail_is_as_before():
    assert plain_mail() == plain_mail(now=None) == (PLAIN_SUBJECT, PLAIN_MAIL)
    assert full_mail() == full_mail(now=None) == (FULL_SUBJECT, FULL_MAIL)


@pytest.mark.parametrize("age", [-2.0, 0, 3, 59, 59.999, 60, 60.0])
def test_on_time_every_byte_of_the_mail_is_as_before(age):
    # Up to 60 seconds after the close, that moment included (a clock a little behind the close as well).
    assert plain_mail(now=START + age) == (PLAIN_SUBJECT, PLAIN_MAIL)
    assert full_mail(now=START + 2 * M15 + age) == (FULL_SUBJECT, FULL_MAIL)


@pytest.mark.parametrize(
    ("age", "ago", "left"),
    [
        (60.001, 1, "28 минут үлдсэн"),
        (61, 1, "28 минут үлдсэн"),
        (119.9, 1, "28 минут үлдсэн"),
        (120, 2, "28 минут үлдсэн"),
        (121, 2, "27 минут үлдсэн"),
        (14 * 60 + 30, 14, "15 минут үлдсэн"),
        (15 * 60, 15, "15 минут үлдсэн"),
        (29 * 60, 29, "1 минут үлдсэн"),
        (29 * 60 + 0.5, 29, "1 минут хүрэхгүй хугацаа үлдсэн"),
        (29 * 60 + 59.9, 29, "1 минут хүрэхгүй хугацаа үлдсэн"),
    ],
)
def test_a_late_mail_says_how_old_the_candle_is_and_how_long_is_left(age, ago, left):
    # Both rounded down: never younger words than the candle's whole minutes, never more time than there is.
    for (subject, body), old_subject, old, until in (
        (plain_mail(now=START + age), PLAIN_SUBJECT, PLAIN_MAIL, "05:30"),
        (full_mail(now=START + 2 * M15 + age), FULL_SUBJECT, FULL_MAIL, "06:00"),
    ):
        first, *rest = old.split("\n")
        fixed = f"Хүчинтэй: {until} хүртэл (UTC+8), 30 минут"
        assert rest.count(fixed) == 1
        expected = [first, f"Хоцорсон дохио: лаа {ago} минутын өмнө хаагдсан, {left}."]
        # The minutes left hold as the mail goes out, and it is read later: the validity line says so.
        expected += [f"Хүчинтэй: {until} хүртэл (UTC+8), илгээх үед {left}" if text == fixed else text for text in rest]
        # The one new line right after the first, the validity's length replaced; everything else byte for byte.
        assert body.split("\n") == expected
        assert subject == old_subject


def test_a_mail_made_as_the_signal_runs_out_never_counts_below_zero():
    # The feed announces only a signal that is still valid; the clock can pass its end while the mail is written.
    for age in (2 * M15, 2 * M15 + 5):
        body = plain_mail(now=START + age)[1]
        assert "Хоцорсон дохио: лаа 30 минутын өмнө хаагдсан, 1 минут хүрэхгүй хугацаа үлдсэн." in body.split("\n")
        assert "-" not in line(body.split("\n"), "Хүчинтэй:")


# --- alerts ---------------------------------------------------------------------------


def test_every_documented_alert_code_has_a_mongolian_text():
    # docs/WEB.md lists these codes; live.py formats them with exactly these values.
    values = {"feed_down": {"seconds": 60}, "signal": {"side": "BUY", "grade": "B"}}
    values["signal_emailed"] = values["signal_pending"] = values["signal"]
    values["signal_email_failed"] = {**values["signal"], "reason": "TimeoutError"}
    values["selected_signal"] = {"side": "BUY", "timeframe": "M5"}
    values["email_failed"] = {"reason": "TimeoutError"}
    values["history_gaps"] = {"count": 2}
    values["news_blocked"] = values["news_shadow"] = {"side": "BUY", "event": "Nonfarm Payrolls"}
    values["news_held"] = values["news_unavailable"] = {"side": "SELL"}
    values["backup_failed"] = {"reason": "дискэнд зай хүрэлцэхгүй байна"}
    values["paper_cutover_failed"] = {"reason": "ValueError"}
    values["server_gap"] = values["server_asleep"] = {"start": "12.16 20:00", "end": "12.16 22:05", "length": "2 цаг 5 мин"}
    documented = {"started", "feed_down", "feed_back", "reloaded", "email_failed", "email_test"}
    documented |= {"signal", "signal_pending", "signal_emailed", "signal_email_failed", "history_gaps"}
    documented.add("selected_signal")
    documented |= {"news_blocked", "news_held", "news_unavailable", "news_shadow"}
    documented |= {"backup_failed", "backup_back"}  # 2026-12-16: the data backups (backend/app/backup.py)
    documented |= {"server_gap", "server_asleep"}  # 2026-12-16: the run record (backend/app/runlog.py)
    documented.add("paper_cutover_failed")  # 2026-12-23: the chart paper account at start-up (main.py, audit K1)
    assert set(notify.ALERT_TEXTS) == documented
    for code in documented:
        text = notify.alert_text(code, **values.get(code, {}))
        assert any(0x0400 <= ord(letter) <= 0x04FF for letter in text), f"{code} is not in Cyrillic"
        assert "{" not in text
    assert "60" in notify.alert_text("feed_down", seconds=60)
    assert "SELL" in notify.alert_text("signal", side="SELL", grade="B")


def test_an_alert_email_carries_the_text_the_symbol_and_the_local_time():
    at = START + 5 * 3600 + 47 * 60
    text = notify.alert_text("feed_down", seconds=300)
    subject, body = notify.alert_message(text, "XAUUSD", at, 8)
    assert subject.startswith("[TradePilot]") and subject.endswith(text)
    assert text in body and "XAUUSD" in body and "TradePilot AI" in body
    assert f"{local_clock(at, 8)} (UTC+8)" in body
    assert f"{local_clock(at, -5)} (UTC-5)" in notify.alert_message(text, "XAUUSD", at, -5)[1]
    assert "(UTC+0)" in notify.alert_message(text, "XAUUSD", at, 0)[1]


DAY = 86400 * 20_000  # a UTC midnight


@pytest.mark.parametrize(
    ("utc_seconds", "offset", "expected"),
    [
        (DAY, 0, "00:00"),
        (DAY + 59, 0, "00:00"),  # seconds are cut off, not rounded
        (DAY + 23 * 3600 + 59 * 60 + 59.9, 0, "23:59"),
        (DAY + 15 * 3600 + 59 * 60, 8, "23:59"),
        (DAY + 16 * 3600, 8, "00:00"),  # midnight in Ulaanbaatar is 16:00 UTC
        (DAY + 23 * 3600 + 30 * 60, 8, "07:30"),  # already tomorrow there
        (DAY + 30 * 60, -5, "19:30"),  # still yesterday there
        (DAY + 4 * 3600 + 59 * 60, -5, "23:59"),
        (DAY + 5 * 3600, -5, "00:00"),
    ],
)
def test_clock_text_crosses_midnight_in_both_directions(utc_seconds, offset, expected):
    assert notify.clock_text(utc_seconds, offset) == expected
    assert notify.clock_text(utc_seconds, offset) == local_clock(utc_seconds, offset)


# --- choosing the notifier ---------------------------------------------------------------


@pytest.fixture(autouse=True)
def no_exported_settings(monkeypatch):
    # SMTP variables exported in the shell that runs the tests must not turn email on here.
    for name in [name for name in os.environ if name.upper().startswith("TRADEPILOT_")]:
        monkeypatch.delenv(name)


def settings(**values) -> Settings:
    return Settings(_env_file=None, **values)


@pytest.mark.parametrize(
    "values",
    [
        {},
        {"email_to": "owner@example.com"},  # no host
        {"smtp_host": "smtp.example.com"},  # nobody to send to
        {"smtp_host": "smtp.example.com", "email_to": " , ,"},
    ],
)
def test_without_a_host_or_a_recipient_nothing_is_sent_and_the_site_can_tell(values):
    notifier = notify.make_notifier(settings(**values))
    assert isinstance(notifier, notify.NullNotifier) and notifier.enabled is False
    assert notifier.send("subject", "body") is None


def test_the_memory_notifier_remembers_or_fails_on_request():
    memory = notify.MemoryNotifier()
    memory.send("a", "b")
    assert memory.enabled and memory.sent == [("a", "b")]
    failing = notify.MemoryNotifier(fail=True)
    with pytest.raises(notify.NotifyError):
        failing.send("a", "b")
    assert failing.sent == []


class RecordingSmtp:
    """Stands in for smtplib.SMTP and SMTP_SSL: no socket, every step is written down."""

    made: list["RecordingSmtp"] = []

    def __init__(self, host, port, timeout=None, context=None):
        self.opened = (host, port, timeout)
        self.context = context
        self.steps: list[str] = []
        self.credentials = None
        self.messages: list = []
        type(self).made.append(self)

    def starttls(self, context=None):
        self.steps.append("starttls")
        self.context = context

    def login(self, user, password):
        self.steps.append("login")
        self.credentials = (user, password)

    def send_message(self, message):
        self.steps.append("send")
        self.messages.append(message)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.steps.append("quit")
        return False


def forbidden(*args, **kwargs):
    raise AssertionError("this kind of connection must not be opened here")


SMTP_SETTINGS = {
    "smtp_host": "smtp.example.com",
    "smtp_user": "bot@example.com",
    "smtp_password": "app-password",
    "email_to": " owner@example.com , second@example.com ,, ",
}


def test_port_587_upgrades_to_tls_before_the_password_or_the_message_is_sent(monkeypatch):
    class Plain(RecordingSmtp):
        made = []

    monkeypatch.setattr(smtplib, "SMTP", Plain)
    monkeypatch.setattr(smtplib, "SMTP_SSL", forbidden)
    notifier = notify.make_notifier(settings(**SMTP_SETTINGS, smtp_port=587))
    assert notifier.enabled
    notifier.send("subject", "body")

    (server,) = Plain.made
    assert server.opened[:2] == ("smtp.example.com", 587) and server.opened[2] > 0  # never without a timeout
    assert server.steps == ["starttls", "login", "send", "quit"]
    assert server.context.verify_mode == ssl.CERT_REQUIRED and server.context.check_hostname
    assert server.credentials == ("bot@example.com", "app-password")
    (sent_message,) = server.messages
    assert sent_message["To"] == "owner@example.com, second@example.com"
    assert sent_message["From"] == "bot@example.com"  # no sender configured: the login address


def test_port_465_is_tls_from_the_first_byte(monkeypatch):
    class Tls(RecordingSmtp):
        made = []

    monkeypatch.setattr(smtplib, "SMTP", forbidden)
    monkeypatch.setattr(smtplib, "SMTP_SSL", Tls)
    notifier = notify.make_notifier(settings(**SMTP_SETTINGS, smtp_port=465, email_from="signals@example.com"))
    notifier.send("subject", "body")

    (server,) = Tls.made
    assert server.opened[:2] == ("smtp.example.com", 465)
    assert server.steps == ["login", "send", "quit"]
    assert server.context.verify_mode == ssl.CERT_REQUIRED and server.context.check_hostname
    assert server.messages[0]["From"] == "signals@example.com"


# --- SmtpNotifier through an injected connection -------------------------------------------


class FakeConnection:
    """What ``SmtpNotifier(connect=...)`` gets instead of a server; can fail at one step."""

    def __init__(self, fail_at: str | None = None, error: Exception | None = None):
        self.fail_at, self.error = fail_at, error
        self.steps: list[str] = []
        self.opened = None
        self.credentials = None
        self.messages: list = []

    def _step(self, name: str) -> None:
        self.steps.append(name)
        if name == self.fail_at:
            raise self.error

    def connect(self, host, port, timeout):
        self.opened = (host, port, timeout)
        self._step("connect")
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.steps.append("quit")
        return False

    def login(self, user, password):
        self.credentials = (user, password)
        self._step("login")

    def send_message(self, message):
        self._step("send")
        self.messages.append(message)


def notifier_over(connection: FakeConnection, user: str = "bot@example.com") -> notify.SmtpNotifier:
    return notify.SmtpNotifier(
        "smtp.example.com", 587, user, "app-password", "signals@example.com",
        ["owner@example.com", "second@example.com"], connect=connection.connect,
    )  # fmt: skip


def test_a_message_goes_out_with_its_headers_and_survives_the_wire_format():
    subject, body = notify.signal_message(sent(SELL), "XAUUSD", "M15", "binance", 8)
    connection = FakeConnection()
    notifier_over(connection).send(subject, body)

    assert connection.opened == ("smtp.example.com", 587, 20.0)
    assert connection.steps == ["connect", "login", "send", "quit"]
    (outgoing,) = connection.messages
    assert outgoing["From"] == "signals@example.com"
    assert outgoing["To"] == "owner@example.com, second@example.com"
    # Through bytes and back, as a mail server would see it: the Mongolian text and the minus sign survive.
    received = email.message_from_bytes(outgoing.as_bytes(), policy=email.policy.default)
    assert received["Subject"] == subject
    assert received.get_content().rstrip("\n") == body


def test_login_happens_only_when_a_user_is_set():
    with_user, without_user = FakeConnection(), FakeConnection()
    notifier_over(with_user).send("subject", "body")
    notifier_over(without_user, user="").send("subject", "body")
    assert with_user.steps == ["connect", "login", "send", "quit"]
    assert with_user.credentials == ("bot@example.com", "app-password")
    assert without_user.steps == ["connect", "send", "quit"] and without_user.credentials is None


SERVER_TEXT = "owner@example.com at mail.internal.example"  # what a server's reply may quote


@pytest.mark.parametrize(
    ("fail_at", "error"),
    [
        ("connect", ConnectionRefusedError(f"refused: {SERVER_TEXT}")),
        ("connect", TimeoutError(f"timed out: {SERVER_TEXT}")),
        ("connect", socket.gaierror(11001, f"getaddrinfo failed: {SERVER_TEXT}")),
        ("connect", ssl.SSLError(f"certificate verify failed: {SERVER_TEXT}")),
        ("login", smtplib.SMTPAuthenticationError(535, f"5.7.8 not accepted: {SERVER_TEXT}".encode())),
        ("send", smtplib.SMTPRecipientsRefused({"owner@example.com": (550, SERVER_TEXT.encode())})),
        ("send", smtplib.SMTPSenderRefused(553, SERVER_TEXT.encode(), "signals@example.com")),
        ("send", smtplib.SMTPServerDisconnected(f"connection closed: {SERVER_TEXT}")),
    ],
)
def test_any_mail_or_network_error_becomes_notify_error_without_the_servers_text(fail_at, error):
    connection = FakeConnection(fail_at, error)
    with pytest.raises(notify.NotifyError) as caught:
        notifier_over(connection).send("subject", "body")

    said = str(caught.value)
    assert type(error).__name__ in said  # the kind of failure is kept for the log
    for secret in (SERVER_TEXT, "owner@example.com", "mail.internal", "app-password"):
        assert secret not in said
    # Raised "from None": a logged traceback does not print the server's reply either.
    assert caught.value.__cause__ is None and caught.value.__suppress_context__
    assert connection.messages == []
    if fail_at != "connect":
        assert connection.steps[-1] == "quit"  # the connection is closed even after a failure


def test_the_term_is_dohio_in_every_alert_and_email_string():
    # The owner's wording rule (CLAUDE.md): «дохио», never «сигнал». The page's alert list and the e-mails show
    # these server strings as they are, so the module itself must not hold the other word.
    source = Path(notify.__file__).read_text(encoding="utf-8").lower()
    assert "сигнал" not in source
    assert "шинэ дохио" in source and "дохио түр зогслоо" in source
