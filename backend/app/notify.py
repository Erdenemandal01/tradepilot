"""The wording of the alerts the live feed lists on the page and turns into browser notifications.

Nothing is sent by email: the SMTP notifier was removed on 2026-12-16 at the owner's request. Every
signal and system alert reaches the owner on the page and as a browser notification. The texts are
Mongolian like the site; the term is «дохио».
"""

from __future__ import annotations

ALERT_TEXTS = {
    "selected_signal": "{timeframe} · Шалгарсан {side} дохио. Симуляцын оролт хүлээгдэж байна.",
    "timeframe_signal": "{timeframe} · Шинэ {side} дохио. Симуляцын оролт хүлээгдэж байна.",
    "started": "Систем аслаа. Ханш ирж байна.",
    "feed_down": "Ханш {seconds} секунд ирээгүй. Дохио түр зогслоо.",
    "feed_back": "Ханш ирж эхэллээ. Дохио дахин ажиллаж байна.",
    "reloaded": "Ханшийн түүх тасарсан тул бүхэлд нь дахин ачааллаа.",
    "history_gaps": "Эх үүсвэрийн лааны түүхэнд {count} газар лаа дутуу байна. Тооцоо тэр хэсгийг алгасна.",
    "signal": "Шинэ дохио: {side}, {grade} зэрэглэл",
    "news_blocked": "{side} дохио мэдээний цонхонд орсон тул хаагдлаа (enforce): {event}. Мэдэгдэл явуулаагүй.",
    "news_held": "{side} дохио түр саатуулагдлаа: мэдээний календарь бэлэн биш (enforce, hold). Мэдэгдэл явуулаагүй.",
    "news_unavailable": "{side} дохио илгээгдлээ, гэвч мэдээний календарь бэлэн биш байна (enforce, allow).",
    "news_shadow": "{side} дохио мэдээний цонхонд орсон: {event}. Shadow горим тул хаагаагүй, бүртгэв.",
}


def alert_text(code: str, **values: object) -> str:
    return ALERT_TEXTS[code].format(**values)
