"""One build for the pages and their files (backend/app/main.py, docs/WEB.md "One build").

The served frontend is read into memory once, when the app is made, and hashed into a build id.
The pages carry ``?v=<build>`` on their /static links and ``<meta name="tp-build">``; /api/state
says the build; a file asked for with another build's ``v`` is a 404 (no-store), never a mix.

Every app here is built over stand-in frontend files in a temporary folder (test_web's ``site``),
except the one test that checks the real pages' links, which only reads frontend/.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from backend.app import main
from backend.tests.test_web import FILES, site  # noqa: F401 - the fixture

INDEX = """<!doctype html>
<html lang="mn">
<head>
<meta charset="utf-8">
<title>dashboard stand-in</title>
<link rel="icon" href="/static/favicon.svg" type="image/svg+xml">
<link rel="stylesheet" href="/static/styles.css">
<script src="/static/vendor/chart.js" defer></script>
<script src='/static/app.js' defer></script>
</head>
<body><a href="/login">login</a><a href="#main">skip</a></body>
</html>
"""
LOGIN = """<!doctype html>
<html lang="mn">
<head>
<meta charset="utf-8">
<meta name="tp-build" content="">
<title>login stand-in</title>
<link rel="stylesheet" href="/static/styles.css">
<script src="/static/login.js" defer></script>
</head>
<body></body>
</html>
"""
LINK = re.compile(r"""(?:src|href)=["'](/static/[^"']*)["']""")
REAL_FRONTEND = Path(main.__file__).resolve().parents[2] / "frontend"


def with_pages(tmp_path: Path, index: str = INDEX, login: str = LOGIN) -> None:
    (tmp_path / "frontend" / "index.html").write_text(index, encoding="utf-8")
    (tmp_path / "frontend" / "login.html").write_text(login, encoding="utf-8")


def static_links(html: str) -> list[str]:
    return LINK.findall(html)


# --- (a) the pages carry the build ----------------------------------------------------------------------


def test_every_static_link_of_both_pages_carries_the_build_and_the_page_names_it_once(site, tmp_path):
    with_pages(tmp_path)
    s = site()
    build = s.app.state.build
    assert re.fullmatch(r"[0-9a-f]{12}", build)
    member, visitor = s.member(), s.visitor()
    dashboard, login = member.get("/").text, visitor.get("/login").text
    assert static_links(dashboard) == [
        f"/static/favicon.svg?v={build}",
        f"/static/styles.css?v={build}",
        f"/static/vendor/chart.js?v={build}",
        f"/static/app.js?v={build}",
    ]
    assert static_links(login) == [f"/static/styles.css?v={build}", f"/static/login.js?v={build}"]
    for page in (dashboard, login):
        assert page.count('name="tp-build"') == 1 and f'<meta name="tp-build" content="{build}">' in page
        assert "/static/" not in LINK.sub("", page)  # no /static reference left without the build
    assert '<a href="/login">' in dashboard and 'href="#main"' in dashboard  # other links untouched
    # The meta goes right after the charset meta (a page without one: after <head>; see the unit test).
    assert dashboard.index('<meta charset="utf-8">') < dashboard.index("tp-build") < dashboard.index("<title>")
    assert member.get("/api/state").json()["build"] == build


def test_stamping_replaces_a_placeholder_and_finds_a_place_in_any_page():
    build = "0123456789ab"
    assert main.stamp_page('<meta name="tp-build" content="old">x', build) == f'<meta name="tp-build" content="{build}">x'
    assert main.stamp_page("<head><title>t</title></head>", build) == f'<head>\n<meta name="tp-build" content="{build}"><title>t</title></head>'
    assert main.stamp_page("<!doctype html><title>t</title>", build).startswith(f'<!doctype html>\n<meta name="tp-build" content="{build}">')
    assert main.stamp_page("<p>t</p>", build) == f'<meta name="tp-build" content="{build}">\n<p>t</p>'
    page = main.stamp_page("<script src=\"/static/a.js\"></script><img src='/static/b.svg'><a href=\"/static/c.txt#x\">", build)
    assert f'src="/static/a.js?v={build}"' in page and f"src='/static/b.svg?v={build}'" in page
    assert 'href="/static/c.txt#x"' in page  # a link with a fragment or query is left as written (see the real-page test)


# --- (b) the id depends on content only ----------------------------------------------------------------


def test_the_build_id_depends_only_on_the_files_content(site, tmp_path):
    with_pages(tmp_path)
    first = site().app.state.build
    app_js = tmp_path / "frontend" / "static" / "app.js"
    os.utime(app_js, (1_000_000_000, 1_000_000_000))  # another file time, the same bytes
    assert site().app.state.build == first
    app_js.write_text(FILES["static/app.js"] + " ", encoding="utf-8")  # one byte more
    second = site().app.state.build
    assert second != first
    app_js.write_text(FILES["static/app.js"], encoding="utf-8")
    assert site().app.state.build == first  # back to the same bytes: back to the same id
    (tmp_path / "frontend" / "index.html").write_text(INDEX + "<!-- -->", encoding="utf-8")
    assert site().app.state.build not in (first, second)  # a page is part of the build too
    contents = {"a": b"1", "b": b"2"}
    assert main.build_id(contents) == main.build_id(dict(reversed(list(contents.items()))))  # order does not matter
    assert main.build_id({"a": b"12"}) != main.build_id({"a": b"1", "b": b"2"})


# --- (c) the snapshot is never changed by later disk edits --------------------------------------------------


def test_files_changed_or_removed_on_disk_after_the_start_change_nothing_served(site, tmp_path):
    with_pages(tmp_path)
    s = site()
    member = s.member()
    build = s.app.state.build
    page_before = member.get("/").text
    frontend = tmp_path / "frontend"
    (frontend / "index.html").write_text("<p>half-written new page</p>", encoding="utf-8")
    (frontend / "static" / "app.js").write_text("// new app.js of the next release", encoding="utf-8")
    (frontend / "static" / "styles.css").unlink()
    (frontend / "static" / "late.js").write_text("// added after the start", encoding="utf-8")
    assert member.get("/").text == page_before
    assert member.get(f"/static/app.js?v={build}").text == FILES["static/app.js"]
    assert member.get("/static/styles.css").text == FILES["static/styles.css"]
    assert member.get("/static/late.js").status_code == 404  # not part of this build
    assert member.get("/api/state").json()["build"] == build == s.app.state.build


def test_a_missing_page_is_a_404_not_a_server_error(site, tmp_path):
    (tmp_path / "frontend" / "index.html").unlink()
    s = site()
    response = s.member().get("/")
    assert response.status_code == 404 and response.headers["cache-control"] == "no-store"
    assert s.visitor().get("/login").status_code == 200


# --- (d), (e) which v is served, and to whom -------------------------------------------------------------------


def test_the_current_build_or_no_v_is_served_another_build_is_a_404_and_nothing_is_ever_cached(site, tmp_path):
    with_pages(tmp_path)
    s = site()
    build = s.app.state.build
    member = s.member()
    current = member.get(f"/static/app.js?v={build}")
    plain = member.get("/static/app.js")
    assert current.status_code == plain.status_code == 200 and current.text == plain.text == FILES["static/app.js"]
    assert current.headers["content-type"] == "text/javascript; charset=utf-8"
    for other in ("0" * 12, "ABCDEF012345", "", f"{build}x", build[:-1]):  # ids are lower-case hex
        stale = member.get("/static/app.js", params={"v": other})
        assert stale.status_code == 404, other
        assert stale.json() == {"detail": {"code": "other_build"}}
        assert FILES["static/app.js"] not in stale.text
    assert member.get(f"/static/app.js?v={build}&v=old").status_code == 404  # every v must be this build
    responses = [current, plain, stale, member.get("/"), s.visitor().get("/login"), member.get("/static/missing.js?v=" + build)]
    for response in responses:
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["content-security-policy"] == main.SECURITY_HEADERS["content-security-policy"]


def test_a_visitor_gets_401_for_a_private_file_whatever_v_and_the_public_files_before_login(site, tmp_path):
    with_pages(tmp_path)
    s = site()
    build = s.app.state.build
    visitor = s.visitor()
    for query in (f"?v={build}", "?v=old", ""):
        refused = visitor.get(f"/static/app.js{query}")
        assert refused.status_code == 401 and refused.json() == {"detail": "login required"}
        assert refused.headers["cache-control"] == "no-store"
    for name in main.PUBLIC_STATIC:
        assert visitor.get(f"/static/{name}?v={build}").status_code == 200
        assert visitor.get(f"/static/{name}?v=old").status_code == 404


def test_only_plain_paths_of_served_kinds_inside_the_folder_are_in_the_snapshot(tmp_path):
    frontend = tmp_path / "frontend"
    for name, text in FILES.items():
        path = frontend / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    build = main.read_frontend(frontend, frontend / "static")
    assert sorted(build.files) == ["app.js", "favicon.svg", "login.js", "notes.txt", "results.js", "styles.css",
                                   "vendor/chart.js"]
    assert build.files["favicon.svg"][1] == "image/svg+xml" and build.files["app.js"][1] == "text/javascript; charset=utf-8"
    assert sorted(build.pages) == ["index.html", "login.html", "results.html"]
    nothing = main.read_frontend(tmp_path / "none", tmp_path / "none" / "static")
    assert nothing.files == {} and nothing.pages == {} and re.fullmatch(r"[0-9a-f]{12}", nothing.build)


def test_the_content_security_policy_is_exactly_what_it_was_before_the_build_stamp():
    # The stamp adds a query to links and one meta tag: no inline script, no new source, so the policy
    # stays word for word as it was on 2026-12-04 before this change.
    assert main.SECURITY_HEADERS["content-security-policy"] == (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    )
    assert main.SECURITY_HEADERS["cache-control"] == "no-store"


# --- (g) the real pages ------------------------------------------------------------------------------------------


def test_every_asset_reference_of_the_real_pages_is_stamped_and_names_a_served_file():
    """Reads frontend/ only (no server). A /static reference the stamping does not match (a query, a
    fragment, another attribute) would load outside the build check, so there must be none."""
    build = main.read_frontend(REAL_FRONTEND, REAL_FRONTEND / "static")
    for name in main.PAGES:
        raw = (REAL_FRONTEND / name).read_text(encoding="utf-8")
        stamped = build.pages[name].decode("utf-8")
        references = raw.count("/static/")
        assert references > 0, name
        links = static_links(stamped)
        assert len(links) == references, f"{name}: a /static reference the stamping does not match"
        for link in links:
            path, _, version = link[len("/static/") :].partition("?v=")
            assert version == build.build and path in build.files, f"{name}: {link}"
        assert stamped.count('name="tp-build"') == 1
        assert "<script>" not in stamped and not re.search(r"<script(?![^>]*\bsrc=)", stamped)  # no inline script
