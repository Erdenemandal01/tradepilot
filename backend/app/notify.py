"""Notifications by email (SMTP), behind one interface, and their wording.

``SmtpNotifier`` sends real email, ``NullNotifier`` is used when SMTP is not
configured, ``MemoryNotifier`` is the fake for tests. The texts are Mongolian
like the site. SL and TP lead as distances from the fill price because the
feed's price can differ from the broker's by several USD.

The signal texts state the real status (``status_lines``): the rules are
experimental; what the Phase 4 backtest found (read from its summary, never
"not done"); the news filter's mode (off, shadow or enforce) with the
calendar's state, and a note when the signal is inside a news window (shadow)
or the calendar was unavailable (enforce, policy allow); the AI digest's state.
The grade in a signal text is the one the live feed fixed when it decided the
signal (the journal keeps the same value), with its reason in words; it is never
worked out here. A signal announced late says so (``signal_message``, ``now``).
"""

from __future__ import annotations

import smtplib
import ssl
from abc import ABC, abstractmethod
from email.message import EmailMessage
from typing import Any, Callable

from backend.app.config import Settings
from backend.app.core.filters import Decision

# A grade's reason in words (core/grade.py; "before_phase8" for legacy journal rows).
GRADE_REASON_WORDS = {
    "agrees": "AI мэдээний чиглэл дохиотой нийцсэн",
    "against": "AI мэдээний чиглэл дохионы эсрэг",
    "neutral": "AI мэдээний чиглэл саармаг",
    "no_digest": "тухайн үед AI нэгтгэл гараагүй байсан",
    "disabled": "AI нэгтгэл унтраалттай",
    "expired": "AI нэгтгэлийн хугацаа дууссан байсан",
    "no_evidence": "уншиж дүгнэх мэдээ байгаагүй",
    "error": "AI нэгтгэл алдаатай байсан",
    "bad_sources": "AI оролтод байгаагүй эх сурвалж нэрлэсэн тул нэгтгэлийг хүлээж аваагүй",
    "before_phase8": "зэрэглэл хэрэгжихээс өмнөх дохио",
}
DIGEST_WORDS = {
    "disabled": "унтраалттай",
    "ready": "бэлэн",
    "stale": "өмнөх цагийнх (хүчинтэй)",
    "error": "алдаатай",
    "no_evidence": "уншиж дүгнэх мэдээ алга",
}
BIAS_WORDS = {"bullish": "өсөх тал руу", "bearish": "буурах тал руу", "neutral": "саармаг"}

# A signal announced more than this many seconds after its candle closed says so (the page's notice uses the same limit).
LATE_SECONDS = 60

ALERT_TEXTS = {
    "selected_signal": "{timeframe} · Шалгарсан {side} дохио. Симуляцын оролт хүлээгдэж байна.",
    "started": "Систем аслаа. Ханш ирж байна.",
    "feed_down": "Ханш {seconds} секунд ирээгүй. Дохио түр зогслоо.",
    "feed_back": "Ханш ирж эхэллээ. Дохио дахин ажиллаж байна.",
    "reloaded": "Ханшийн түүх тасарсан тул бүхэлд нь дахин ачааллаа.",
    "history_gaps": "Эх үүсвэрийн лааны түүхэнд {count} газар лаа дутуу байна. Тооцоо тэр хэсгийг алгасна.",
    "email_failed": "И-мэйл илгээж чадсангүй ({reason}). SMTP тохиргоог шалгана уу.",
    "email_test": "Туршилтын и-мэйл илгээгдлээ.",
    "signal": "Шинэ дохио: {side}, {grade} зэрэглэл",
    "signal_pending": "Шинэ дохио: {side}, {grade} зэрэглэл. И-мэйл илгээж байна.",
    "signal_emailed": "Шинэ дохио и-мэйлээр илгээгдлээ: {side}, {grade} зэрэглэл",
    "signal_email_failed": "Шинэ дохио: {side}, {grade} зэрэглэл. И-мэйл илгээгдсэнгүй ({reason}).",
    "news_blocked": "{side} дохио мэдээний цонхонд орсон тул хаагдлаа (enforce): {event}. И-мэйл, мэдэгдэл явуулаагүй.",
    "news_held": "{side} дохио түр саатуулагдлаа: мэдээний календарь бэлэн биш (enforce, hold). И-мэйл, мэдэгдэл явуулаагүй.",
    "news_unavailable": "{side} дохио илгээгдлээ, гэвч мэдээний календарь бэлэн биш байна (enforce, allow).",
    "news_shadow": "{side} дохио мэдээний цонхонд орсон: {event}. Shadow горим тул хаагаагүй, бүртгэв.",
    "backup_failed": "Өгөгдлийн нөөц хуулбар хийгдсэнгүй: {reason}. Нэг цагийн дараа дахин оролдоно.",
    "backup_back": "Өгөгдлийн нөөц хуулбар дахин хийгдлээ.",
    # Promises nothing about the signals: in selective mode none is announced then, and a journal that a newer
    # version wrote records none (docs/WEB.md "Flow").
    "paper_cutover_failed": "Графикийн симуляцын данс энэ удаа асаагүй: эхлэх үеийн шилжилт амжилтгүй ({reason}). Ханшийн урсгал үргэлжилнэ; дохионы бүртгэл болон серверийн логийг шалгана уу.",
    "server_gap": "Сервер {start}–{end} хооронд ({length}) ажиллаагүй. Тэр хугацааны дохио зарлагдаагүй: сүүлийн 48 цагийнх «дахин» гэж тооцогдсон.",
    "server_asleep": "Компьютер {start}–{end} хооронд ({length}) унтсан: тэр үеийн дохиог сэрсний дараа хоцорч шийдсэн. Хүчинтэй хэвээр байсныг нь зарласан, бусад нь «дахин».",
}

CALENDAR_WORDS = {
    "disabled": "унтраалттай",
    "loading": "ачаалж байна",
    "ready": "бэлэн",
    "stale": "хуучирсан",
    "error": "алдаатай",
}


class NotifyError(RuntimeError):
    """The message could not be handed to the mail server.

    ``kind`` is the kind of failure (an exception's class name): safe to keep and show, it never
    holds an address, a password or the server's reply.
    """

    def __init__(self, message: str, kind: str = "NotifyError") -> None:
        super().__init__(message)
        self.kind = kind


def failure_kind(error: BaseException) -> str:
    """A short name for why a send failed, free of addresses and passwords."""
    return error.kind if isinstance(error, NotifyError) else type(error).__name__


class Notifier(ABC):
    enabled: bool = True

    @abstractmethod
    def send(self, subject: str, body: str) -> None:
        """Deliver one message or raise ``NotifyError``."""


class NullNotifier(Notifier):
    """Email is not configured: nothing is sent, and the site says so."""

    enabled = False

    def send(self, subject: str, body: str) -> None:
        return None


class MemoryNotifier(Notifier):
    """Test fake: remembers what would have been sent."""

    def __init__(self, fail: bool = False) -> None:
        self.sent: list[tuple[str, str]] = []
        self.fail = fail

    def send(self, subject: str, body: str) -> None:
        if self.fail:
            raise NotifyError("mail server refused the message")
        self.sent.append((subject, body))


class SmtpNotifier(Notifier):
    def __init__(
        self,
        host: str,
        port: int,
        user: str,
        password: str,
        sender: str,
        recipients: list[str],
        timeout: float = 20.0,
        connect: Callable[..., smtplib.SMTP] | None = None,
    ) -> None:
        self._host, self._port, self._user, self._password = host, port, user, password
        self._sender, self._recipients, self._timeout = sender, recipients, timeout
        self._connect = connect

    def _open(self) -> smtplib.SMTP:
        if self._connect is not None:
            return self._connect(self._host, self._port, timeout=self._timeout)
        context = ssl.create_default_context()
        if self._port == 465:
            return smtplib.SMTP_SSL(self._host, self._port, timeout=self._timeout, context=context)
        server = smtplib.SMTP(self._host, self._port, timeout=self._timeout)
        server.starttls(context=context)  # never send the password or a signal in clear text
        return server

    def send(self, subject: str, body: str) -> None:
        message = EmailMessage()
        message["Subject"] = subject
        message["From"] = self._sender
        message["To"] = ", ".join(self._recipients)
        message.set_content(body)
        try:
            with self._open() as server:
                if self._user:
                    server.login(self._user, self._password)
                server.send_message(message)
        except Exception as exc:
            # Any failure, also one raised before the server is reached (a password
            # that cannot be encoded). The server's reply can quote addresses; keep
            # only the kind of failure.
            raise NotifyError(f"email not sent: {type(exc).__name__}", kind=type(exc).__name__) from None


def make_notifier(settings: Settings) -> Notifier:
    recipients = [address.strip() for address in settings.email_to.split(",") if address.strip()]
    if not settings.smtp_host or not recipients:
        return NullNotifier()
    return SmtpNotifier(
        host=settings.smtp_host,
        port=settings.smtp_port,
        user=settings.smtp_user,
        password=settings.smtp_password.get_secret_value(),
        sender=settings.email_from or settings.smtp_user,
        recipients=recipients,
    )


def clock_text(utc_seconds: float, offset_hours: int) -> str:
    """``HH:MM`` in the display zone."""
    minutes = int(utc_seconds + offset_hours * 3600) % 86400 // 60
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def signed(value: float) -> str:
    return f"{'+' if value >= 0 else '−'}{abs(value):.2f}"


def selected_message(symbol: str, plan: dict[str, Any], offset_hours: int) -> tuple[str, str]:
    """A verified chart strategy reserved this paper entry on the named interval."""
    name = f"{symbol} · {plan['timeframe']} · {plan['side']}"
    direction = 1 if plan["side"] == "BUY" else -1
    body = (f"{name}\nСимуляцын орох бүс {plan['zone_low']:.2f}–{plan['zone_high']:.2f}\n"
            f"Орсон үнээс SL {signed(-direction * plan['sl_distance'])} · "
            f"TP {signed(direction * plan['tp_distance'])}\n"
            f"{clock_text(plan['expires_at'], offset_hours)} (UTC{offset_hours:+d}) хүртэл хүчинтэй.")
    return f"[TradePilot] Шалгарсан дохио · {name}", body


def alert_text(code: str, **values: object) -> str:
    return ALERT_TEXTS[code].format(**values)


def alert_message(text: str, symbol: str, at: float, offset_hours: int) -> tuple[str, str]:
    """Subject and body of a system alert email."""
    body = f"{text}\n\n{symbol} · {clock_text(at, offset_hours)} (UTC{offset_hours:+d})\nTradePilot AI"
    return f"[TradePilot] Системийн мэдэгдэл: {text}", body


def _money(value: Any) -> str:
    return f"{float(value):.2f}"


def backtest_line(status: dict[str, Any] | None) -> str:
    """What the Phase 4 backtest found, in one line (``panels.backtest_status``). Never says "not done"."""
    if not status or status.get("state") != "done":
        return "Phase 4 backtest-ийн хураангуй одоо уншигдсангүй (data/backtest_summary.json); дүнг самбараас шалгана уу."
    costs = [c for c in status.get("costs") or [] if isinstance(c, (int, float))]
    cost_text = " / ".join(_money(c) for c in costs) + " USD" if costs else "туршсан"
    gate = status.get("gate_met")
    zero = status.get("intervals_include_zero")
    if gate == "all":
        gate_text = f"шалгуур бичигдсэнээрээ туршсан зардлуудад ({cost_text}) хангагдсан"
    elif gate == "some":
        gate_text = f"шалгуур туршсан зарим зардалд л ({cost_text}) хангагдсан"
    else:
        gate_text = f"шалгуур туршсан зардлуудад ({cost_text}) хангагдаагүй"
    if zero == "all":
        zero_text = "гэвч 95%-ийн интервал бүр 0-ийг агуулна: давуу тал батлагдаагүй"
    elif zero == "some":
        zero_text = "зарим 95%-ийн интервал 0-ийг агуулна"
    else:
        zero_text = "95%-ийн интервал 0-ийг агуулахгүй"
    return f"Phase 4 backtest хийгдсэн: {gate_text}, {zero_text}."


def news_line(news: dict[str, Any] | None) -> str:
    """The news filter's mode and the calendar's state, in one line. ``news``: {mode, calendar}; None = off."""
    mode = (news or {}).get("mode") or "off"
    calendar = CALENDAR_WORDS.get(str((news or {}).get("calendar")), "унтраалттай")
    if mode == "shadow":
        return f"Мэдээний шүүлтүүр: shadow горим (бүртгэдэг, хаадаггүй). Календарь: {calendar}."
    if mode == "enforce":
        return f"Мэдээний шүүлтүүр: enforce горим (мэдээний цонхонд дохио хаагдана). Календарь: {calendar}."
    return "Мэдээний шүүлтүүр: унтраалттай (off)."


def hit_line(hit: Any) -> str | None:
    """A note on a sent signal the news filter touched (shadow window, or calendar unavailable)."""
    if hit is None:
        return None
    if hit.action == "would_block":
        return f"Анхаар: энэ дохио мэдээний цонхонд байна ({hit.event_name or hit.event_id}); shadow горим тул хаагаагүй."
    if hit.action == "unavailable_allowed":
        return "Анхаар: мэдээний календарь бэлэн биш байсан; allow бодлогоор илгээв."
    return None


def grade_words(reason: Any) -> str:
    return GRADE_REASON_WORDS.get(str(reason), "шалтгаан тодорхойгүй")


def digest_line(digest: dict[str, Any] | None) -> str:
    """The AI digest's state in one line. ``digest``: {status, gold_bias, ...}; None = disabled."""
    status = str((digest or {}).get("status") or "disabled")
    words = DIGEST_WORDS.get(status, "тодорхойгүй")
    if status in ("ready", "stale") and (digest or {}).get("gold_bias") in BIAS_WORDS:
        return f"AI нэгтгэл: {words}; алтны чиглэл {BIAS_WORDS[digest['gold_bias']]}. AI зөвхөн зэрэглэл тогтооно."
    return f"AI нэгтгэл: {words}. AI зөвхөн зэрэглэл тогтооно."


def status_lines(
    backtest: dict[str, Any] | None, news: dict[str, Any] | None = None, digest: dict[str, Any] | None = None
) -> list[str]:
    """The status block of a signal message: rules, backtest, news filter, AI digest."""
    return [
        "Төлөв: туршилтын дүрэм. " + backtest_line(backtest),
        news_line(news),
        digest_line(digest),
    ]


def left_words(seconds: float) -> str:
    """How long a signal is still valid, in whole minutes rounded down: never more time than there is."""
    minutes = int(seconds // 60)
    return f"{minutes} минут үлдсэн" if minutes >= 1 else "1 минут хүрэхгүй хугацаа үлдсэн"


def signal_message(
    decision: Decision,
    symbol: str,
    timeframe: str,
    source: str,
    offset_hours: int,
    backtest: dict[str, Any] | None = None,
    news: dict[str, Any] | None = None,
    *,
    grade: dict[str, Any] | None = None,
    digest: dict[str, Any] | None = None,
    now: float | None = None,
) -> tuple[str, str]:
    """Subject and body of a signal email (plan section 5.5, in Mongolian).

    ``grade``: the grade the live feed fixed for this signal ({grade, reason, digest_id}); without one
    the email says "?" rather than inventing a letter. ``now``: the feed's time as it announces the signal;
    more than ``LATE_SECONDS`` after the candle's close the second line says how old the candle is, and the
    validity line how long was left as the mail went out («илгээх үед»: it is read later) instead of its full
    length. On time, or without ``now``, neither changes."""
    result = decision.result
    levels = result.levels
    if not decision.sent or levels is None or result.expires_at is None or result.signal_time is None:
        raise ValueError("only a sent BUY or SELL signal has an email")
    side = result.signal
    direction = 1 if side == "BUY" else -1
    length = f"{(result.expires_at - result.signal_time) // 60} минут"
    late: list[str] = []
    if now is not None and now - result.signal_time > LATE_SECONDS:
        left = left_words(result.expires_at - now)
        length = f"илгээх үед {left}"
        late = [f"Хоцорсон дохио: лаа {int((now - result.signal_time) // 60)} минутын өмнө хаагдсан, {left}."]
    letter = str((grade or {}).get("grade") or "?")
    lines = [
        f"{symbol} · {timeframe} · {side} · {letter} зэрэглэл",
        *late,
        f"Орох бүс ({source} ханшаар): {levels.zone_low:.2f} – {levels.zone_high:.2f} (жишиг {levels.entry:.2f})",
        f"SL: орсон үнээс {signed(-direction * levels.sl_distance)} ({source} {levels.stop_loss:.2f})",
        f"TP: орсон үнээс {signed(direction * levels.tp_distance)} ({source} {levels.take_profit:.2f})",
        f"Хүчинтэй: {clock_text(result.expires_at, offset_hours)} хүртэл (UTC{offset_hours:+d}), {length}",
        f"Оноо: {result.score:+d}/5 · H1 оноо: {decision.h1_score:+d} · "
        f"RSI {result.indicators.get('rsi', float('nan')):.1f} · ATR {result.indicators.get('atr', float('nan')):.2f}",
    ]
    if decision.run > 1:
        lines.append(f"Дараалсан {decision.run} дахь {side}")
    if grade:
        lines.append(f"Зэрэглэл {letter}: {grade_words(grade.get('reason'))}.")
    note = hit_line(decision.news)
    if note:
        lines.append(note)
    lines += status_lines(backtest, news, digest)
    lines += [
        f"Түвшнүүд {source}-ийн ханшаар. SL, TP-г MT5 дээр орсон үнээсээ зайгаар нь тавина.",
        "Санхүүгийн зөвлөгөө биш. Систем захиалга илгээдэггүй.",
    ]
    return f"[TradePilot] {symbol} {side} · {letter} зэрэглэл · {levels.entry:.2f}", "\n".join(lines)
