"""backend/app/news/headlines.py: official RSS / Atom headlines for the digest (Phase 8).

The recorded samples in fixtures/headlines/ were fetched once each on 2026-12-03 from the public
feeds (the Fed's monetary-policy press releases: RSS 2.0; BLS Employment Situation and CPI: Atom).
Everything else here is written by hand. No test touches the network.
"""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from backend.app.news import headlines as hl
from backend.tests.waits import PATIENCE

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "headlines"
FED, EMPSIT, CPI = hl.FEEDS["fed"], hl.FEEDS["bls_empsit"], hl.FEEDS["bls_cpi"]


def sample(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def rss(*items: str, extra_head: str = "") -> bytes:
    return (
        f'<?xml version="1.0" encoding="utf-8"?>{extra_head}<rss version="2.0"><channel><title>t</title>'
        + "".join(items)
        + "</channel></rss>"
    ).encode("utf-8")


def item(title="Fed holds rates", link="https://www.federalreserve.gov/x.htm", guid=None, date="Tue, 24 Nov 2026 19:00:00 GMT"):
    parts = [f"<title>{title}</title>", f"<link>{link}</link>"]
    if guid is not None:
        parts.append(f"<guid>{guid}</guid>")
    if date is not None:
        parts.append(f"<pubDate>{date}</pubDate>")
    return "<item>" + "".join(parts) + "</item>"


# --- the recorded samples ----------------------------------------------------------------------


def test_the_recorded_fed_feed_is_read_with_ids_titles_https_links_and_utc_times():
    result = hl.parse_feed(sample("fed_monetary.xml"), FED)
    assert len(result.items) == 15 and result.bad == ()
    newest = max(result.items, key=lambda h: h.published_at)
    assert newest.source == "fed"
    assert newest.title == "Minutes of the Board's discount rate meetings on October 19 and October 28, 2026"
    assert newest.item_id == newest.link == "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261124a.htm"
    assert newest.published_at == 1795546800  # Tue, 24 Nov 2026 19:00:00 GMT
    assert all(h.link is None or h.link.startswith("https://www.federalreserve.gov/") for h in result.items)
    assert [h.published_at for h in result.items] == sorted(h.published_at for h in result.items)


def test_the_recorded_bls_feeds_are_atom_with_their_offsets_turned_into_utc():
    empsit = hl.parse_feed(sample("bls_empsit.xml"), EMPSIT)
    assert empsit.items and empsit.bad == ()
    october = next(h for h in empsit.items if h.item_id == "empsit-2026_11_06__07_50_31")
    assert october.title.startswith("Payroll employment rises by 165,000 in October")
    assert october.link == "https://www.bls.gov/news.release/archives/empsit_11062026.htm"
    assert october.published_at == 1793969431  # 2026-11-06T07:50:31.965-05:00
    assert october.summary and "165,000" in october.summary
    cpi = hl.parse_feed(sample("bls_cpi.xml"), CPI)
    assert cpi.items and all(h.source == "bls_cpi" for h in cpi.items)
    assert any(h.published_at == 1768311000 for h in cpi.items)  # 2026-01-13T08:30:00-05:00 = 13:30 UTC


# --- hostile and broken XML ------------------------------------------------------------------


BILLION_LAUGHS = b"""<?xml version="1.0"?>
<!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">]>
<rss version="2.0"><channel><item><title>&lol2;</title><link>https://www.bls.gov/a</link>
<pubDate>Tue, 24 Nov 2026 19:00:00 GMT</pubDate></item></channel></rss>"""
EXTERNAL = b"""<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x SYSTEM "file:///c:/windows/win.ini">]>
<rss version="2.0"><channel><item><title>&x;</title></item></channel></rss>"""


@pytest.mark.parametrize("body", [BILLION_LAUGHS, EXTERNAL, b'<?xml version="1.0"?><!doctype rss><rss/>', b"<rss><!ENTITY a 'b'></rss>"])
def test_a_dtd_or_an_entity_declaration_is_refused_before_parsing(body):
    with pytest.raises(hl.HeadlineError) as error:
        hl.parse_feed(body, FED)
    assert error.value.kind == "dtd_refused"


INJECTED = (
    '<?xml version="1.0" encoding="{enc}"?><!DOCTYPE rss [<!ENTITY inj "INJECTED-ENTITY-TEXT">]>'
    '<rss version="2.0"><channel><item><title>Fed &inj;</title><link>https://www.federalreserve.gov/a.htm</link>'
    "<guid>g1</guid><pubDate>Tue, 24 Nov 2026 19:00:00 GMT</pubDate></item></channel></rss>"
)


@pytest.mark.parametrize(
    "body",
    [
        INJECTED.format(enc="UTF-16").encode("utf-16"),  # with a BOM
        INJECTED.format(enc="UTF-16").encode("utf-16-le"),  # no BOM
        INJECTED.format(enc="UTF-16").encode("utf-16-be"),  # no BOM
        BILLION_LAUGHS.decode().replace('version="1.0"', 'version="1.0" encoding="UTF-16"', 1).encode("utf-16"),
        EXTERNAL.decode().replace('version="1.0"', 'version="1.0" encoding="UTF-16"', 1).encode("utf-16-le"),
    ],
    ids=["utf16-bom", "utf16le", "utf16be", "billion-laughs-utf16", "external-utf16le"],
)
def test_a_dtd_in_utf16_is_refused_too_and_the_tree_is_never_built(body, monkeypatch):
    assert b"<!doctype" not in body.lower()  # the byte search alone cannot see it
    built = []
    monkeypatch.setattr(hl.ET, "fromstring", lambda *a, **k: built.append(1))
    with pytest.raises(hl.HeadlineError) as error:
        hl.parse_feed(body, FED)
    assert error.value.kind == "dtd_refused" and built == []


def test_a_utf16_feed_without_a_dtd_is_still_read():
    body = rss(item(guid="g1")).decode().replace('encoding="utf-8"', 'encoding="UTF-16"').encode("utf-16")
    result = hl.parse_feed(body, FED)
    assert [h.item_id for h in result.items] == ["g1"]


@pytest.mark.parametrize("body", [b"<rss><channel><item>", b"not xml at all", b'{"json": true}'])
def test_broken_xml_is_a_bad_payload(body):
    with pytest.raises(hl.HeadlineError) as error:
        hl.parse_feed(body, FED)
    assert error.value.kind == "bad_payload"


def test_a_document_that_is_no_feed_is_refused():
    with pytest.raises(hl.HeadlineError) as error:
        hl.parse_feed(b"<html><body>hello</body></html>", FED)
    assert error.value.kind == "bad_payload"


def test_an_answer_over_the_cap_is_refused(monkeypatch):
    monkeypatch.setattr(hl, "MAX_BYTES", 100)
    with pytest.raises(hl.HeadlineError) as error:
        hl.parse_feed(rss(item(), item(guid="2"), item(guid="3")), FED)
    assert error.value.kind == "too_large"


def test_items_without_a_time_a_zone_a_title_or_an_id_are_left_out_never_guessed():
    body = rss(
        item(guid="ok"),
        item(guid="no-time", date=None),
        item(guid="no-zone", date="Tue, 24 Nov 2026 19:00:00 -0000"),
        item(guid="garbled", date="yesterday-ish"),
        item(title="", guid="no-title"),
        "<item><title>no id at all</title><pubDate>Tue, 24 Nov 2026 19:00:00 GMT</pubDate></item>",
    )
    result = hl.parse_feed(body, FED)
    assert [h.item_id for h in result.items] == ["ok"]
    assert len(result.bad) == 5


def test_a_link_is_kept_only_when_https_on_the_sources_own_domain():
    body = rss(
        item(guid="1", link="https://www.federalreserve.gov/a.htm"),
        item(guid="2", link="http://www.federalreserve.gov/a.htm"),
        item(guid="3", link="https://evil.example/federalreserve.gov"),
        item(guid="4", link="https://federalreserve.gov.evil.example/a"),
        item(guid="5", link="javascript:alert(1)"),
    )
    links = {h.item_id: h.link for h in hl.parse_feed(body, FED).items}
    assert links == {"1": "https://www.federalreserve.gov/a.htm", "2": None, "3": None, "4": None, "5": None}


def test_titles_become_one_line_of_plain_text():
    body = rss(item(guid="1", title="<![CDATA[Rates <b>held</b> &amp; minutes]]>"))
    (one,) = hl.parse_feed(body, FED).items
    assert one.title == "Rates held & minutes"


def test_the_same_item_twice_in_one_answer_is_kept_once():
    result = hl.parse_feed(rss(item(guid="same"), item(guid="same", title="again")), FED)
    assert [h.title for h in result.items] == ["Fed holds rates"]


def test_the_source_uses_the_allow_listed_url_only():
    seen = []

    def get(url, domain, timeout):
        seen.append((url, domain, timeout))
        return rss(item(guid="1"))

    source = hl.RssHeadlineSource(FED, get=get, timeout=7.0)
    assert [h.item_id for h in source.fetch().items] == ["1"]
    assert seen == [("https://www.federalreserve.gov/feeds/press_monetary.xml", "federalreserve.gov", 7.0)]
    with pytest.raises(ValueError):
        hl.make_sources("fed,https://example.com/feed.xml")
    assert [s.name for s in hl.make_sources(hl.DEFAULT_SOURCES)] == ["fed", "bls_empsit", "bls_cpi"]


def test_the_user_agent_is_descriptive_and_carries_no_personal_data():
    assert "rss-headline-reader" in hl.USER_AGENT and "@" not in hl.USER_AGENT


# --- the store: de-duplication ------------------------------------------------------------------


def headline(ident: str, at: int, title: str = "t", source: str = "fed") -> hl.Headline:
    return hl.Headline(source, ident, title, None, at)


def test_the_store_keeps_each_source_item_once_and_the_first_copy_wins(tmp_path):
    store = hl.HeadlineStore(tmp_path / "h.db")
    assert store.add([headline("a", 1_800_000_000, "first"), headline("b", 1_800_000_100)], fetched_at=1_800_000_200) == 2
    assert store.add([headline("a", 1_800_000_000, "changed later"), headline("c", 1_800_000_300)], fetched_at=1_800_000_400) == 1
    assert store.add([headline("a", 1_800_000_000, source="bls_cpi")], fetched_at=1_800_000_400) == 1  # another source
    rows = store.published_before(1_800_001_000, 0, 50)
    assert [(r["source"], r["item_id"]) for r in rows] == [("fed", "c"), ("fed", "b"), ("bls_cpi", "a"), ("fed", "a")]
    assert next(r for r in rows if (r["source"], r["item_id"]) == ("fed", "a"))["title"] == "first"
    store.close()
    again = hl.HeadlineStore(tmp_path / "h.db")
    assert again.count() == 4  # a restart keeps them
    again.close()


def test_published_before_respects_the_cutoff_and_what_was_known_by_then(tmp_path):
    store = hl.HeadlineStore(tmp_path / "h.db")
    store.add([headline("old", 100), headline("edge", 200)], fetched_at=150)
    store.add([headline("late", 199)], fetched_at=500)
    assert [r["item_id"] for r in store.published_before(200, 0, 10)] == ["late", "old"]  # 200 itself is not before
    assert [r["item_id"] for r in store.published_before(200, 0, 10, known_by=300)] == ["old"]
    store.close()


# --- the service: schedule, cap, back-off ---------------------------------------------------------


class Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def test_the_service_refreshes_each_source_on_its_own_schedule(tmp_path):
    clock = Clock(1_800_000_000.0)
    fed = hl.FakeHeadlineSource("fed", [headline("a", 1_799_999_000)])
    bls = hl.FakeHeadlineSource("bls_cpi", [headline("b", 1_799_999_500, source="bls_cpi")])
    service = hl.HeadlineService([fed, bls], hl.HeadlineStore(tmp_path / "h.db"), refresh_seconds=1800, clock=clock)
    service.step()
    assert (fed.calls, bls.calls) == (1, 1)
    clock.now += 600
    service.step()
    assert (fed.calls, bls.calls) == (1, 1)  # not due
    clock.now += 1300
    service.step()
    assert (fed.calls, bls.calls) == (2, 2)
    assert service.store.count() == 2  # the same items again: kept once
    block = service.block()
    assert [s["name"] for s in block["sources"]] == ["fed", "bls_cpi"] and block["requests_today"] == 4


def test_a_failure_backs_off_and_a_refusal_waits_an_hour(tmp_path):
    clock = Clock(1_800_000_000.0)
    fed = hl.FakeHeadlineSource("fed")
    fed.failures.extend([hl.HeadlineError("x", kind="timeout"), hl.HeadlineError("x", kind="throttled", retry_after=None)])
    service = hl.HeadlineService([fed], hl.HeadlineStore(tmp_path / "h.db"), refresh_seconds=1800, clock=clock)
    service.step()
    assert service.block()["sources"][0]["error"]["kind"] == "timeout"
    clock.now += hl.RETRY_FIRST - 1
    service.step()
    assert fed.calls == 1
    clock.now += 1
    service.step()
    assert fed.calls == 2 and service.block()["sources"][0]["error"]["kind"] == "throttled"
    clock.now += hl.REFUSED_WAIT - 1
    service.step()
    assert fed.calls == 2
    clock.now += 1
    service.step()
    assert fed.calls == 3 and service.block()["sources"][0]["error"] is None


def test_the_daily_cap_holds_across_a_restart(tmp_path):
    clock = Clock(1_800_000_000.0)
    path = tmp_path / "h.db"
    first = hl.FakeHeadlineSource("fed")
    service = hl.HeadlineService([first], hl.HeadlineStore(path), refresh_seconds=300, max_requests_per_day=2, clock=clock)
    service.step()
    clock.now += 300
    service.step()
    assert first.calls == 2
    service.store.close()
    second = hl.FakeHeadlineSource("fed")
    restarted = hl.HeadlineService([second], hl.HeadlineStore(path), refresh_seconds=300, max_requests_per_day=2, clock=clock)
    clock.now += 300
    restarted.step()
    assert second.calls == 0 and restarted.block()["sources"][0]["error"]["kind"] == "daily_cap"


def test_the_service_never_holds_its_state_lock_during_a_request(tmp_path):
    entered, release = threading.Event(), threading.Event()

    class Slow(hl.FakeHeadlineSource):
        def fetch(self):
            entered.set()
            assert release.wait(2 * PATIENCE)  # longer than the page's read below is given
            return super().fetch()

    service = hl.HeadlineService([Slow("fed")], hl.HeadlineStore(tmp_path / "h.db"), clock=Clock(1_800_000_000.0))
    worker = threading.Thread(target=service.step)
    worker.start()
    assert entered.wait(PATIENCE)
    done = threading.Event()
    threading.Thread(target=lambda: (service.block(), done.set())).start()
    try:
        assert done.wait(PATIENCE), "the page's read waited for a feed request"
    finally:
        release.set()
    worker.join(PATIENCE)
