"""The alert wording the page lists and turns into browser notifications. Nothing is e-mailed (2026-12-16)."""

from __future__ import annotations

from pathlib import Path

from backend.app import notify


def test_every_documented_alert_code_has_a_mongolian_text():
    # docs/WEB.md lists these codes; live.py formats them with exactly these values.
    values = {"feed_down": {"seconds": 60}, "signal": {"side": "BUY", "grade": "B"}}
    values["selected_signal"] = values["timeframe_signal"] = {"side": "BUY", "timeframe": "M5"}
    values["history_gaps"] = {"count": 2}
    values["news_blocked"] = values["news_shadow"] = {"side": "BUY", "event": "Nonfarm Payrolls"}
    values["news_held"] = values["news_unavailable"] = {"side": "SELL"}
    documented = {"started", "feed_down", "feed_back", "reloaded", "signal", "history_gaps"}
    documented |= {"selected_signal", "timeframe_signal"}
    documented |= {"news_blocked", "news_held", "news_unavailable", "news_shadow"}
    assert set(notify.ALERT_TEXTS) == documented
    for code in documented:
        text = notify.alert_text(code, **values.get(code, {}))
        assert any(0x0400 <= ord(letter) <= 0x04FF for letter in text), f"{code} is not in Cyrillic"
        assert "{" not in text
    assert "60" in notify.alert_text("feed_down", seconds=60)
    assert "SELL" in notify.alert_text("signal", side="SELL", grade="B")
    assert notify.alert_text("timeframe_signal", side="SELL", timeframe="M30").startswith("M30 · Шинэ SELL дохио")


def test_nothing_is_emailed_any_more():
    source = Path(notify.__file__).read_text(encoding="utf-8")
    for gone in ("smtplib", "SmtpNotifier", "make_notifier", "MemoryNotifier", "signal_message", "И-мэйл"):
        assert gone not in source, gone
    assert not any("email" in code for code in notify.ALERT_TEXTS)


def test_the_term_is_dohio_in_every_alert_string():
    # The owner's wording rule (CLAUDE.md): «дохио», never «сигнал». The page's alert list shows these server
    # strings as they are, so the module itself must not hold the other word.
    source = Path(notify.__file__).read_text(encoding="utf-8").lower()
    assert "сигнал" not in source
    assert "шинэ дохио" in source and "дохио түр зогслоо" in source
