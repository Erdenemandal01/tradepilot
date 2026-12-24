# Web app: how it works and what the API returns

Built ahead of the plan's order at the owner's request (2026-11-22). The web
process runs its own live loop for now; the separate worker (Phase 6) still
comes in its phase. The economic calendar and the news window (Phase 5) are
built, and the hourly AI digest with the A / B / C grade (Phase 8, off by
default; OpenAI or Gemini, tested with fakes only, no real digest yet): see "News".

## Flow

```
price source --every 2 s--> LiveFeed (backend/app/live.py, one thread)
   newest 3 candles + quote, asked for in parallel
   -> laid over the 1500 M15 candles kept in memory (core/candles.merge)
   -> when a candle has closed: rule (core/signal) + filters (core/filters), once
   -> new signal: alert in the page, browser notification, email if SMTP is set
   -> every cycle: one `tick` pushed to every open page (server-sent events)
```

The chart has its own live path beside this one (see "The chart's live
stream" below): a WebSocket kline stream from the source. Signals never
depend on it: the feed above polls closed M15 candles over REST, and nothing
the chart stream does can create, change, delay or block a decision.

A cycle costs two small public requests. Indicators are recomputed only when
a candle closes; a tick only moves the price, the forming candle and the
state of the current signal. A signal reaches the page about 2 to 4 seconds
after the exchange lists the next candle.

Feed status: `starting`, `ok`, `late`, `down` (no fresh data for 60 s,
`TRADEPILOT_STALE_AFTER_SECONDS`). `late` starts after 10 s, or after 2.5
poll intervals when that is longer (fresh data comes once per poll), but
never later than three quarters of the stale limit: with the usual 60 s that
is 45 s at the latest, so a feed always reads late before it reads down,
however slow the poll. The age that decides it is the largest of
three: the time since anything in the answers changed, the age of the price
by its own time stamp, and how long the forming candle has been overdue. So
the feed is down when either half stands still: a live price over candles
that stopped coming, or candles that keep closing under a price that is
repeated unchanged. While down the page shows the feed-down card; a candle
that closes then is decided but stopped as `STALE_FEED`, and is not sent
later. After 5 minutes (`TRADEPILOT_ALERT_AFTER_SECONDS`) an email alert goes
out, and one more when the feed is back.

A candle is decided once. If candles were missed the whole history is
reloaded, but only the candles that were not decided before are decided
then, with the last sent signal carried over as on any other cycle. A
decision made before the reload is never rewritten by it: not when one
answer lacks a candle, not when a copy of the source is behind and catches
up, not when the feed is down in between. The log, the outcomes and the
card stay those of the decisions as they were made. Of the newly decided
candles a signal is announced when it can still be valid: it comes from one
of the newest two closed candles (a signal lives for two candles) and has
not expired by the clock.

After a start nothing that closed before the first answer is announced. The
line is drawn by the clock as well as by the candles, so a first answer from
a copy that is behind does not let an older candle through. Such a candle is
decided and shown, like the rest of the replayed history.

Holes in the stored history are known by their place (the two candles around
each). One that was not there before is said, as the `history_gaps` alert
with the number of holes now stored; one that heals is forgotten. A hole the
source already had is no reason to load the history again: only a hole that
was not there before is. What is left of a hole after the source filled a
part of it is not a new hole: no candle the feed had is gone, so it is
neither said again nor a reason to reload. For the same hole the history is
reloaded, and `reloaded` raised, at most once a minute; a hole that comes
and goes with the source's answers is said once.

While the stored history has a hole younger than a day, each time a candle
closes one longer request is made, from the candle before the oldest such
hole on (at most 99 candles on M15), so a candle the source lists late is
picked up without a reload. What that request brings is used only when it
fits the stored candles and opens no new hole. It fills the history the
rule runs on; a candle that turns up this way is not decided afterwards.
When the longer request fails, the cycle goes on with what the usual one
gave and tries again at the next closed candle. When the source refuses it
(418, 429), the cycle's own answers are still used and the next cycle waits
as after any refusal. The chart's own timeframes do the same for a hole
among their newest 100 candles; there a refusal costs that chart request.

Between cycles (a slow source, a pause after the source refused requests) a
tick still goes out every poll interval. It carries no new data, only the
feed's age judged at that moment, so a page can tell a silent source from a
lost server.

The clock (`now`) runs on from a time the source reported plus the time
passed since. A quote dated ahead of it moves it forward. An older quote
does not set it back: when the source repeats an old answer, or the first
quote after an outage is minutes old (a copy that lags), the clock keeps
running and that quote shows its age, so the feed reads late or down and an
expired signal never reads valid again. The clock goes back only to the
freshest quote of a whole hour in which no quote was ahead of it (a quote
once dated ahead, or a PC stopwatch that runs a little fast). That hour
starts with the first quote behind the clock since it was last set (a
quote repeated unchanged does not count twice). So one quote dated ahead,
by 90 seconds or by two hours, takes the feed down for about an hour, not
for the jump and an hour.

An answer without a single candle, and one whose candles end before the
stored ones (a copy of the source that is a candle behind), bring nothing
new: the cycle counts as failed, the stored candles and the last quote stay,
and the feed's age runs on from the last answer that was right. Answers that
alternate between a right copy and one that is behind therefore load
nothing again and raise no `reloaded`. Only after a whole minute of nothing
but answers that end before the stored candles is the source believed: the
history is loaded once as it is then, with `reloaded`.

Filters applied now: stale feed, market hours (gold's hours with US summer
time and CME's holiday schedule since 2026-12-17, see "Market hours" below;
`core/sessions.calendar_closed`), H1
trend, duplicate, and the news window in the mode set by
`TRADEPILOT_NEWS_FILTER_MODE` (default `shadow`: recorded, not blocked; see
"News"). Every signal carries the status "experimental" and the grade fixed when it was decided
(Phase 8, see "The grade" under "News"; B with the reason `disabled` while the digest is off).

After a restart the last 192 closed candles are judged again for the log and
the chart markers; nothing from that replay is announced or emailed, and since
2026-12-23 an open page is silent for it too ("What the card says about the
signal itself"). So a signal that closes during a short restart is silent. The
replay checks each candle against the news windows known at its own close
and keeps what the live news filter recorded for it (the audit log), so it
never turns a blocked or held signal into a sent one.

Before the feed's first cycle its thread runs the chart paper account's
cutover (`tracker.prepare_entry_cutoff`, `timeframe_positions.capture_legacy`).
An `OSError` or `sqlite3.Error` (a locked or damaged journal) is retried every
5 s, 12 tries (`main.CUTOVER_RETRY_SECONDS`, `CUTOVER_TRIES`), before either
starts: about 1 minute for a damaged file, 2 to 3 for a locked one, where each
try itself waits a few seconds. After that, as at once on any other error, the
failure is logged with its traceback, the paper account's worker stays off for
that run (`/api/timeframe-positions` says `unavailable`; the next start tries
the cutover again), the system alert `paper_cutover_failed` is listed (no
e-mail), and the feed starts all the same (audit K1, 2026-12-23;
backend/tests/test_k1_feed_start.py). In selective mode nothing is announced
for that run: only the paper account's worker announces there. While the
journal cannot be read, or has a newer schema (a release rolled back), the
feed runs and announces, but no signal is written to it. The log says so, and
the journal's routes fail (503 for an unreadable file, where only `/api/stats`
answers, with `journal_unavailable`; 500 for a newer schema), so the page's
history panels show an error line.

## Login

`python -m backend.scripts.set_password` writes the scrypt hash and a session
secret to `.env`. Session: signed cookie `tp_session`, HttpOnly,
SameSite=Strict, 12 hours, and `Secure` when `TRADEPILOT_COOKIE_SECURE=true`
(on behind Tailscale Funnel, docs/DEPLOY.md). Five wrong passwords from one
client address start a growing pause for that address.
Public: `GET /api/health`, `GET /login`, `POST /api/login`, `POST /api/logout`,
and `/static/styles.css`, `/static/login.js`, `/static/favicon.svg`. Everything
else answers 401 (API, static files) or redirects to `/login` (the page).

How the login behaves:

- One password is checked at a time, so tries sent together cannot pass the
  pause before they are counted.
- The pause is per client address (`auth.Throttle`): 5 free wrong tries, then
  30 s, 60 s, ... up to 900 s for that address only; a right password clears
  that address only. IPv6 addresses count per /64. A global net: more than 30
  wrong tries in 15 minutes from all addresses together make every check wait
  3 seconds after the last wrong one (slows mass guessing to one try per 3 s).
  One address alone cannot switch the net on (its own pauses allow at most 9
  wrong tries in 15 minutes). The net is one shared slot, so a guesser with
  many addresses who fills it every 3 seconds keeps everyone else's checks
  inside the spacing (429) while that goes on. Therefore a browser that has
  logged in before is not held by the net: a right password sets the cookie
  `tp_device` (HttpOnly, SameSite=Strict, `Secure` as the session cookie, path
  `/api/login` only, 90 days, signed with the session secret for another
  purpose than a session, so it opens nothing). A login carrying a valid one
  skips the net and waits only for its own address's pause. A new password or
  session secret drops every such mark.
- The client address is the direct peer. With
  `TRADEPILOT_TRUST_PROXY_HEADERS=true` and a loopback peer (the proxy on this
  PC: Tailscale Funnel, which makes every request come from 127.0.0.1) it is
  the LAST `X-Forwarded-For` entry, the one the proxy added; earlier entries
  are the client's own claim and are ignored. A last entry that is not an IP
  address is counted under one shared name. `Tailscale-User-*` headers are
  never used. Note: uvicorn's default (`--proxy-headers`, trusting 127.0.0.1)
  already replaces a loopback peer by that same entry; the deploy script
  starts uvicorn with `--no-proxy-headers` so that only this setting decides.
- A refused request (422) says which field is wrong and never repeats what
  was sent. An error nothing handled is a plain 500; every answer, that one
  included, carries the security headers.
- `POST /api/logout` ends the session only for a request that carries it. A
  form on another site is sent without the cookie and changes nothing.
- An open `/api/stream` ends when its session runs out; the page then
  reconnects and gets 401. Before it leaves it says so with a notification
  and the alert sound, then goes to `/login?expired=1`, whose title and
  message say that the session ended. Nothing renews a session: an open
  dashboard stops announcing signals after `TRADEPILOT_SESSION_HOURS`.
- Static paths are checked as text first: a backslash, a colon, a NUL or a
  `..` part is a 404 before any file call. Since 2026-12-04 no request reads
  a file at all: pages and files come from the start-up snapshot ("One build").
- On Ctrl-C the open streams are ended first, so the server stops although a
  dashboard is open. A chart stream thread that is still opening its
  connection (a connect or handshake that hangs) is waited for at most half a
  second; it is a daemon thread and ends by itself.
- Logging out removes the cookie from that browser and ends that session on
  the server as well: a copy of the token gets 401, and streams opened with
  it end (a chart stream within a second; the tick stream at its next tick or
  keep-alive, without sending that tick). A token has one spelling only
  (2026-12-17 audit): its expiry must be plain ASCII digits with no leading
  zero, sign, underscore, space or other script's digits, so a copy written
  another way (which `int()` would read as the same second) is no token at all.
- Request bodies (2026-12-17 audit): at most 64 KiB (`MAX_BODY_BYTES`). A
  larger Content-Length is answered 413 before any route runs; a body sent in
  chunks is cut with 413 as soon as more than that has been read. A Content-Length
  that is not a number is a 400.
- Writes from another site (2026-12-17 audit): a POST, PUT, PATCH or DELETE whose
  `Sec-Fetch-Site` is anything but `same-origin` or `none` (another site, or
  another port of this host: `same-site`) is answered 403 before the route
  runs. Browsers send the header with every request; a request without it (a
  script on this PC, an old browser) goes on to the routes' own checks.
- The log (2026-12-17 audit): a wrong password logs «wrong password from
  <address>», a refused try «login refused for <address>: too many wrong tries,
  N s to wait», a right one «login from <address>», each with the line's UTC
  time. The password is never logged.
- `POST /api/notify/test` sends at most one test e-mail a minute (429 with
  `Retry-After` before that).
- With `TRADEPILOT_COOKIE_SECURE=true` (the site is HTTPS) every answer also
  carries `Strict-Transport-Security: max-age=31536000`.
- New password hashes cost scrypt N = 2^14, r = 8, p = 5 (p = 1 before
  2026-12-17): more work in the same 16 MiB, so a server still running older
  code can check a password set now. A stored hash keeps the cost it was made
  with; one asking for more than N = 2^17, r = 16 or p = 8 is refused without
  being computed. `set_password` asks for at least 16 characters.
- A forwarded address that is a scoped IPv6 address («fe80::1%text») counts as
  `forwarded:invalid`: its text never reaches the log.

Known limits, accepted for a one-owner site:

- The pause counts are kept in memory: a restart forgets them. Someone with
  many addresses can keep the global net busy for as long as they go on; a
  browser that never logged in (a new phone, cleared cookies) is then refused
  most of the time (simulated: 0 of 360 tries let in over an hour against 256
  /64 networks), while a browser with a valid `tp_device` is not held at all.
- With secure cookies, logging in at `http://localhost:<port>` was checked in
  a Chromium browser and works; `http://127.0.0.1:8000` was not checked (see
  docs/DEPLOY.md). Other browsers may refuse a `Secure` cookie over plain HTTP.
- The sessions ended by logging out are kept in the server's memory only. A
  restart of the server forgets them: a copy of a logged-out token works
  again until its 12 hours are over. Setting a new password (a new session
  secret) ends every session at once.
- `set_password` writes `.env` with mode 0600 on Linux and macOS. On Windows
  the folder's access list decides who can read it; other accounts on the
  same PC may be able to.

## One build (pages and static files, 2026-12-04)

The server reads the served frontend into memory ONCE, when the app is made (`main.read_frontend`
in `create_app`): `frontend/index.html`, `frontend/login.html` and every file under
`frontend/static/` whose path is plain text (no backslash, colon, NUL, `.` or `..` part), whose
suffix is one the static route serves (`.css`, `.js`, `.svg`, `.txt`) and that really lies inside
the folder. Nothing is read from the disk after that: a `git checkout` or an edit under a running
server changes neither what it serves nor its build id; only a restart does. So a page and its
files always come from one build. A file that exists but cannot be read stops the start (better
no server than a half-read build); a missing page answers 404.

- Build id: sha256 over the sorted pairs (name, sha256 of the file's bytes), the first 12 hex
  characters. Content only, never a file time: the same files give the same id on every PC and
  start, one changed byte gives another.
- The two pages are served stamped: every `src="/static/<path>"` / `href="/static/<path>"`
  (either quote) gets `?v=<build>`, and the page carries one `<meta name="tp-build"
  content="<build>">` (a placeholder meta already in the page is replaced; otherwise it goes
  right after `<meta charset>`). No script is added: the content security policy is unchanged.
  A /static reference with a query or a fragment of its own is not stamped, so the pages must
  have none (tested on the real pages). References from inside CSS or JavaScript (the
  notification icon `/static/favicon.svg`) go without `v`.
- `GET /static/<path>`: the login check first (401 for a private file without a session, whatever
  `v`), then the path checks (404), then the snapshot (404 for a file not in it). Without `v`, or
  with `v` equal to the build: the file. With any other `v` (a page of another build, loaded
  before a restart, asking for its files): 404 `{"detail": {"code": "other_build"}}`, so that page
  fails visibly instead of running with another build's files; a reload fixes it. Decided
  2026-12-04 over serving the current file (that would be exactly the mix this prevents).
- Cache headers are unchanged: every page and file still gets `Cache-Control: no-store` (the
  security headers). Nothing is cached, so nothing old can come back from a browser cache.
- `/api/state` has `build`. The page compares it with its own meta (on load and when its stream
  comes back) and, when they differ, shows «Шинэ хувилбар гарсан · хуудсыг дахин ачаална уу» with a
  reload button; it never reloads by itself (the page's part: frontend/static/app.js).
- Releasing: the running server keeps serving its own build whatever happens on the disk, so the
  order stop, checkout, start is still the safe one (a server started in the middle of a checkout
  would snapshot a half-written tree).

## Routes behind login

| Route | Returns |
| --- | --- |
| `GET /` | the dashboard page, from the start-up snapshot (see "One build") |
| `GET /api/state` | the snapshot below |
| `GET /api/stream` | server-sent events, event name `tick`, data = the tick below |
| `GET /api/candles?timeframe=<chart timeframe>&limit=1..1500` | the candles answer below, of gold's market hours only ("Market hours only"); 422 for a timeframe the source cannot show, 503 with `Retry-After` when there is nothing to show right now (no or an empty answer from the source, the signal timeframe before the feed's first answer, or not one candle in market hours) |
| `GET /api/candles/stream?timeframe=<chart timeframe>` | server-sent events, event name `candles`, see "The chart's live stream"; 422 as above, 503 with `Retry-After: 10` beyond 8 open chart streams |
| `GET /api/quote`, `/api/signal/latest`, `/api/signals?limit=` | parts of the snapshot |
| `GET /api/news` | the economic calendar's snapshot, the news filter's recent decisions and the AI digest (Phase 8), see "News" |
| `GET /api/stats` | the live rule's backtest rows and the live simulated outcomes of the announced signals and the same by grade (Phase 8), see "Statistics" |
| `POST /api/notify/test` | sends a test email; 409 when SMTP is not configured |
| `GET /api/outcomes?period=today\|7d\|30d\|all&side=BUY\|SELL\|all&origin=announced\|all&limit=1..200&before=<signal_time>:<id>` | the signal journal's simulated outcomes, see "Signal outcomes" (since 2026-12-21 also the extra measures `realistic`, see "More realistic conditions"; `&realistic=false` leaves them out); 422 for another period, side, origin, limit or `realistic` value (`origin` defaults to `all`; no `limit`: every row, as before 2026-12-04); 400 `{"detail": {"code": "bad_cursor"}}` for a `before` that is not `<signal_time>:<id>` (see "Pages of rows") |
| `GET /api/outcomes/record?period=today\|7d\|30d\|all&side=BUY\|SELL\|all` | «Нэмэлт хэмжүүр» (2026-12-21): for the period and side filter of `/api/outcomes`, each origin apart (never blended), the break-even win rate, mean net R with an approximate UTC-day block-bootstrap 95% interval (only from 10 UTC days), the runs and the one-position-at-a-time result, see "The extra measures"; `period` defaults to `7d`, `side` to `all`, 422 for another value; 503 `{"detail": {"code": "journal_unavailable"}}` with `Retry-After: 10` when the journal file cannot be read |
| `GET /api/positions` | Long / Short paper positions for the current feed. Only BUY with score +5 or SELL with score −5 can reserve the single slot. The five checks are close vs EMA 200, EMA 20 vs EMA 50, MACD vs its signal line, MACD vs zero, and RSI (14) in the directional zone. An unfilled entry expires. A filled position reserves the slot until a TP or SL touch is confirmed from closed candles. Signals received while occupied are skipped. |
| `GET /api/timeframe-positions?tf=<interval>` | Six-timeframe chart simulation. `overview` contains the six closed-candle studies. `analysis` contains the selected interval's five votes, direction and EMA points. `observed_at` is the processed M1 close. `current` identifies the shared occupied slot. `signals` contains the selected interval's most recent confirmations, newest first. `latest_signals` maps each of the six intervals to its latest event or null. M1/M5/M15/M30 can return paper position `rows`. H1/H4 return direction signals and empty position rows. |
| `GET /api/quality?period=all\|30d\|7d\|today&side=all\|BUY\|SELL` | «Дохионы чанар» (2026-12-10): the shadow variant S1 beside the live rule C0, a simulation that is never announced, see "Signal quality"; both default to `all`, 422 for another value; 503 `{"detail": {"code": "journal_unavailable"}}` with `Retry-After: 10` when the journal file cannot be read |
| `GET /api/swing` | the next-swing view, see "Next swing" |
| `GET /api/backtest` | the Phase 4 backtest summary, see "Backtest" |
| `GET /api/analysis?window=30m\|1h\|4h` | the «Зах зээлийн шинжилгээ» panel: structure per timeframe, zones, the SMC layers (`smc`, `kill_zones`; view only), the M15 targets with their hit probabilities, see "Market analysis"; `window` defaults to `1h`, 422 for another; 503 `{"detail": {"code": "analysis_unavailable"}}` with `Retry-After: 10` while no analysis has succeeded yet |
| `GET /api/vol-cone?horizon=4h\|24h\|7d` | «Хэлбэлзлийн хүрээ» (2026-12-20): the volatility cone of every lookback for one horizon, with its back-test and forward records per market state, see "The volatility cone"; `horizon` defaults to `4h`, 422 for another; otherwise always 200 (a missing cone or lookback says why); a view only |
| `GET /api/vol-cone-daily` | «Урт хугацаа (spot өдрийн)» (2026-12-23): the cone's model version 2, bands for 1 and 5 trading days from the owner's daily spot file with their walk, transfer and forward records, see "The long-lookback cone"; no parameter, both horizons in one answer, always 200 (a missing band says why; none before its pre-registration is frozen); a view only |
| `GET /api/vol-cone-now` | «Одоогийн хэлбэлзэл» (2026-12-24): the cone's model version 3, one band for the next trading day's close whose width follows the feed's last 74 trading days, with its records, see "The cone that follows the present"; no parameter, always 200 (a missing band says why; nothing before its pre-registration is frozen and its one walk has been run); a view only |
| `GET /api/ledger/latest` | «Таамаг» (2026-12-20): what each model wrote at the newest M15 close for 15 min, 1 h, 4 h and 24 h, beside its measured record, see "The prediction ledger"; 200 in every state the ledger knows (no file included); 503 `{"detail": {"code": "ledger_unavailable"}}` with `Retry-After: 10` only on an unexpected error |
| `GET /api/ledger` | «Таамгийн бүртгэл» (2026-12-20): every model's scored record per horizon beside the climatology baseline, under the frozen reading rule, see "The prediction ledger"; 200 / 503 as for `/api/ledger/latest` |
| `POST /api/mt5-check` | compares MT5 prices typed by hand with the source's bid / ask, see "MT5 price check" |
| `GET /api/mt5-checks` | the recent readings and the progress toward 20 readings in 6 hours |

All times are UTC Unix seconds. Prices are the feed's (Binance XAUUSDT), not the broker's.

### Tick (pushed every cycle, also the first part of the snapshot)

```
v              int    grows whenever the snapshot changed: fetch /api/state again
now            float  current time by the source's clock
feed           "starting" | "ok" | "late" | "down"
age            float  seconds since fresh data (see "Feed status" above)
price, bid, ask       float or null (the last real values while the feed is down). The source's own:
               it trades on while gold's market is closed
market_closed  bool   gold's market is closed now (core.sessions.calendar_closed: the hours
               with US summer time and CME's holiday schedule; MOT Capital's own
               calendar is not confirmed)
market_holiday {code, kind, date, reopens_at} | null  the holiday the market is closed
               for: code christmas | christmas_eve | new_year | good_friday | mlk_day |
               presidents_day | memorial_day | juneteenth | independence_day | labor_day |
               thanksgiving | thanksgiving_friday; kind "closed" | "early_close"; date its
               New York date "YYYY-MM-DD"; reopens_at UTC seconds or null
market         {open, closes_at, reopens_at, kind, previous, last_price, last_time} (2026-12-23),
               added as the tick leaves for a page (marketchart.market_tick; the feed's own tick
               has no such key). open: gold's market is open now. closes_at, reopens_at: UTC
               seconds of the next closure, or of the present one while it is closed. kind
               "break" (the daily hour) | "weekend" | "holiday" (a holiday adds closed time to
               it); closures that touch are one. previous {closes_at, reopens_at}: the closure
               before that one, for a page loaded just after an opening. last_price, last_time:
               the close and the end of the feed's newest candle in market hours, sent while the
               tick's own price is from before the last opening (while closed, and after it until
               the source has a newer price), else null
bars           {"M15": [bar, bar], "H1": [bar, bar]}  the two newest candles of the signal
               timeframe and of H1, those that open in market hours only (a list can be
               shorter or empty); {} while the feed is down or the market is closed
               bar: {time, open, high, low, close, volume, closed}; closed false = still forming;
               volume null: the source gave none (H1: summed over its quarters)
               The H1 entry is the rule's filter view: built by the feed from its own M15
               candles. The chart's H1 comes from the source's 1h candles (its own origin),
               so the page does not draw this entry. The page may draw the M15 entry on
               the M15 chart: those are the feed's own candles, as is M15's history. They
               never carry `joined` (see "Candles").
poll_seconds   2.0   how often ticks come; the page calls the server lost after
               max(10 s, 3 x this) without one. It is in every tick, so a page whose
               /api/state fails still has it.
card           the signal card, one of:
  {kind: "starting"}
  {kind: "feed_down", last_price, last_time, age, emailed}
     last_time: the last price's own time; emailed: the feed-down email has gone out
  {kind: "signal", state: "valid" | "outside_zone", ...signal row}
  {kind: "hold" | "expired", candle_close, next_check, score, side, h1_score}
  {kind: "blocked", code, candle_close, next_check, score, side, h1_score, news}
     code: HTF_CONFLICT | MARKET_CLOSED | INSUFFICIENT_BARS | STALE_FEED
           | NEWS_WINDOW (enforce mode, inside a window) | NEWS_UNAVAILABLE (enforce, calendar
           unavailable, policy hold); news: the news filter's record (below) or null
```

Signal row: `time` (the candle's close), `side` (BUY / SELL), `entry`,
`zone_low`, `zone_high`, `sl`, `tp`, `sl_distance`, `tp_distance` (positive
amounts), `expires_at`, `valid_seconds`, `grade` ("A" | "B" | "C"), `grade_reason`,
`digest_id` (the grade fixed when the signal was decided; see "The grade" under "News"),
`run` (1 = first of a run of back-to-back signals of one side), `score`, `h1_score`, `email`, `news`.

`news` is null unless the news filter touched the signal: `{mode, action, code,
checked, event_id, event_name, revision, event_ids, window_start, window_end,
decided_at, dispatched_at}`. On a sent signal `action` is `"would_block"`
(shadow mode, inside a window) or `"unavailable_allowed"` (enforce mode, the
calendar unavailable, policy allow); on a blocked card `"blocked"` or `"held"`.

`email` is `null` for a signal this server run did not announce (history
replay, late): the page then makes no notice, sound or title flag ("What the
card says about the signal itself"). It never turns from `null` into an object
for the same signal. Else it is `{status, reason, at}`: `status` `"pending"` while the
message is on its way to the mail server, `"sent"` only after the SMTP send
returned without an error (`at` = that moment by the source's clock),
`"failed"` with `reason` = the kind of failure (an exception's class name such
as `TimeoutError` or `SMTPAuthenticationError`; never an address, a password
or the server's reply), `"not_configured"` without SMTP. The same status is
kept in the journal (`email_status`, `email_reason`, `email_at`) and shown on
the signal card («И-мэйл илгээгдсэн / илгээж байна / илгээгдсэнгүй /
тохируулаагүй»).

### Snapshot (`GET /api/state`): the tick plus

```
symbol "XAUUSD", timeframe "M15", source {name: "binance", symbol: "XAUUSDT"}
reasons   null or {candle_close, score, side, blocked, conditions: [{id, value}], h1_score, rsi, atr}
          condition ids: trend_ema200, trend_ema20_50, macd_vs_signal, macd_vs_zero, rsi_zone
log       sent signals, newest first (up to 60): signal row + outcome
          outcome: {kind: "valid"} | {kind: "tp" | "sl", time} | {kind: "none"}
          (first level the feed's price reached, measured from the reference entry)
today     {total, buy, sell}   signals since midnight of the display zone
alerts    newest first: {id, time, level: "ok" | "warn" | "down", code, text}
          codes: started, feed_down, feed_back, reloaded, history_gaps, email_failed,
          email_test, signal (no SMTP), signal_pending (email on its way), signal_emailed
          (the mail server took it), signal_email_failed, selected_signal (a verified paper plan
          accepted on an entry timeframe), news_blocked (enforce: blocked in a
          window, names the event), news_held (enforce, calendar unavailable, policy hold),
          news_unavailable (enforce, calendar unavailable, policy allow: sent with a warning),
          news_shadow (shadow: inside a window, sent, recorded), backup_failed (no whole data
          backup; names the cause; e-mailed; once per run of failures), backup_back (a whole backup
          again after backup_failed), server_gap (at start-up: no server ran from the latest heartbeat
          of any earlier run to now, «Сервер 12.15 17:21–12.16 08:00 хооронд (14 цаг 39 мин)
          ажиллаагүй ...»: signals of that time were not announced, the last 48 hours were decided again,
          «дахин»), server_asleep (the process was frozen, the laptop slept, from the heartbeat thread's
          last wake-up to now: signals of that time were decided late after the wake; one still valid
          then was announced, the rest are «дахин»), paper_cutover_failed (at start-up the chart
          paper account's cutover failed, after 12 tries on a locked or damaged journal, at once on any
          other error; names the error's class; not e-mailed; the feed runs, the paper account stays off
          for the run; see "Flow"). A signal
          has ONE alert: its code and
          text change from signal_pending to signal_emailed or signal_email_failed when the
          send returns (same id). email_failed names the kind of failure. `text` is Mongolian,
          ready to show.
email     bool   whether SMTP is configured
utc_offset_hours  8
alert_after_seconds  300   how long the feed is down before the email alert
news      {mode: "off" | "shadow" | "enforce", unavailable_policy: "allow" | "hold",
           calendar: "disabled" | "loading" | "ready" | "stale" | "error", provider,
           unavailable: bool, active_window: null | {start, end, events: [...]},
           next_event: null | {id, name, currency, impact, scheduled_at, revision, in_seconds, window}}
          the same snapshot as GET /api/news, small; `v` grows when a window opens or closes,
          the next event changes or the calendar changes state
digest    {status: "disabled" | "ready" | "stale" | "error" | "no_evidence", slot, gold_bias,
           generated_at, expires_at, error_reason, id}   the AI digest now (Phase 8), small; the
          same state as GET /api/news "digest", judged by the server's wall clock
rules     {status: "experimental",
           filters_off: ["NEWS_WINDOW"],  # filters that block nothing now: the news window except in enforce mode ([] then)
           market_hours: "approximate",
           news_filter: "shadow",         # TRADEPILOT_NEWS_FILTER_MODE: off | shadow | enforce
           news_unavailable_policy: "allow",
           calendar: "disabled",          # the calendar's status, as in `news`
           digest: "disabled",            # the AI digest's status, as in `digest` (it only grades)
           backtest: null | {state: "done" | "missing", variant: "current", rule_status,
                             costs: [0.13, 0.3, 0.6], gate_met: "all" | "some" | "none",
                             intervals_include_zero: "all" | "some" | "none", generated_at}}
          backtest: what Phase 4 found for the live rule (panels.backtest_status), read from
          data/backtest_summary.json; "missing" = the file cannot be read now (it never means
          "not done"). The signal email and the browser notification state these four facts.
chart     {timeframes: [...], signal_timeframe: "M15", filter_timeframe: "H1",
           missing: {...}, shortest: "M1", stream: {available, timeframes}}
          timeframes: the chart timeframes this source can show, shortest first
          missing: each of the 18 menu timeframes this source cannot show, with a reason code:
            "no_shorter_candles"  the source's shortest candle (`shortest`) is longer than this one
                                  (CSV and other M15-only sources: M1, M2, M3, M5, M10)
            "cannot_build"        no candle of the source fills this one exactly
          shortest: the source's shortest candle, its own or the signal timeframe
          stream.available: whether the chart has a live candle stream with this source and
            setting (Binance with TRADEPILOT_CHART_STREAM=true); false: the chart stream route
            still works, from polling ("mode": "poll")
          stream.timeframes: the chart timeframes the live stream moves (their origin streams)
prediction  the forecast of the next 4 M15 closes (60 minutes); see "The forecast" below
backup    {enabled, folder, every_hours, last_ok, last_attempt, error, kept} (2026-12-16): the data
          backups (backend/app/backup.py, docs/DEPLOY.md "Backups of the data"). enabled false and
          folder null: TRADEPILOT_BACKUP_DIR is empty, no copy is made. last_ok: UTC time of the newest
          whole backup (also one found in the folder at start-up), or null. error: null or the cause
          of the last attempt's failure: disk_full | folder | copy_failed | check_failed |
          invalid_json | unexpected. kept: the backups in the folder. The «Тохиргоо» screen's
          «Өгөгдлийн төлөв» card shows it in the row «Нөөц хуулбар».
uptime    null (the live feed does not run here), {error: "not_kept"} (it runs, but the record
          file could not be opened), or (2026-12-16, backend/app/runlog.py) {since, started_at,
          updated_at, week: {from, seconds, ran_seconds, share, partial}, today: {...the same},
          gaps: [{start, end, kind: "down" | "asleep"}, ...]}: when the server ran. Kept in its own
          file beside the journal (server_runs.db: one row per start of the live feed, a heartbeat
          every 60 s, one row per gap longer than 3 minutes). week: the last 7 days; today: since
          midnight of the display zone; both start at the record's first start at the earliest, and
          then partial is true. ran_seconds: the runs merged (two feeds on one data folder count once)
          minus sleep; a run whose heartbeat thread has not woken for 3 minutes ends at its last
          wake-up until the gap is written. gaps: the last 5 within the week, newest first. The page:
          under «Өнөөдрийн дохио» «Сервер өнөөдрийн N%-д ажилласан: бусад үеийн дохио зарлагдаагүй»
          (N rounded down, «<1» above none), «Сервер HH:MM-аас хойш N%-д ажилласан (өмнөх нь
          бүртгэлгүй)» when partial, «Сервер өнөөдөр тасралтгүй ажилласан» only for 99.9% or more
          with no gap today, nothing while /api/state fails; and the row «Ажилласан хугацаа» on
          «Тохиргоо» → «Өгөгдлийн төлөв».
build     "3f9c0a1b2d4e"   the build id of the pages and files this server serves (12 lower-case hex
          characters, see "One build"); the page compares it with its <meta name="tp-build">
```

### Candles (`GET /api/candles`)

Candles of gold's market hours only: see "Market hours only" below.

```
timeframe      the chart timeframe asked for
source, symbol the price source and its instrument, e.g. "binance", "XAUUSDT"
built_from     null, or the shorter candles the server combined (M45 from "M15")
history        "full" | "short"; short: the first bar is the oldest candle the source has
partial_first  true when the first bar was built from a bucket whose beginning does not exist
gaps           places where market time is missing between two bars (nothing is drawn there);
               closed hours are not missing
rev            the history counter of this timeframe's origin (see "The chart's live stream")
mixed          how many of the bars may still hold trades of closed hours: an M15 candle to
               rebuild them from is missing
bars           oldest first: {time, open, high, low, close, volume, closed}, and joined: true
               on a bar with only closed hours between it and the one before (else no such key)
               closed false marks the forming candle (the last one), and for a few
               seconds the one before it when the live stream closed it without the
               exchange's own flag (by starting the next one): its final values are not
               confirmed yet (see "The chart's live stream"). Every other bar is final.
               volume null: the source gave none (draw no volume bar); never negative
               or infinite (a source answer with such a volume is refused)
```

Three answers the page words differently: 422 (this source cannot show the
timeframe at all: see `chart.missing` for why), 503 with `Retry-After`
(nothing right now: try again after that many seconds), and `history:
"short"` (the candles are real but the source's history begins at the first
one).

## Chart timeframes

The chart's timeframe is a way of looking at prices and nothing else. The
rule runs on M15 with H1 as its filter whatever the chart shows; signal
markers are placed on the candle of the chosen timeframe they fall in (one from
closed hours: on the last candle before them).

Menu: M1, M2, M3, M5, M10, M15, M30, M45, H1, H2, H3, H4, D1, W1, MN1, MN3,
MN6, MN12. Boundaries are UTC: fixed lengths count from midnight, weeks from
Monday, MN3 / MN6 / MN12 are calendar quarters, half-years and years
(`core/candles.opens`).

Where a timeframe's 24/7 candles come from (`backend/app/chart.py`; what the
page gets of them: "Market hours only" below):

- M15 (the signal timeframe): the live feed's memory, the very candles the
  rule ran on. The M15 stream may add three things to them: its newer state
  of the feed's newest candle while that one forms (not when the feed's own
  state has more volume traded: then the feed's is the newer one), that
  candle's final values once the exchange closed it with its own flag, and
  the candle after it, but only once the one before is closed, in the feed
  or by that flag. The next candle never closes a candle the feed still has
  as forming, and nothing further than one candle past the feed's own is
  laid. A candle the feed has closed is never changed, and the feed's memory
  itself is never touched. The event's freshness (`mode` "stream", `at`,
  `age`) comes from the stream only while the stream's newest candle is the
  newest one shown; otherwise it is the feed's own, so a feed that is stuck
  reads late and then down on the chart too, however long the stream runs.
  The final values the exchange gave for the feed's newest candle and the one
  after it are kept until the feed's own REST poll has passed them, however
  far the stream runs ahead meanwhile: a candle once shown closed never falls
  back to the feed's older forming state.
- A length the source has itself (Binance: M1, M3, M5, M30, H1, H2, H4, D1,
  W1, MN1): asked from the source, kept in memory, and refreshed with a
  3-candle request at most once per poll interval however many pages ask
  (months too, by calendar steps: one load of 240 months, then 3-month
  tails), unless the live stream keeps it current.
- Anything else is built from the longest shorter candles that fill it
  exactly: M2 from M1, M10 from M5, M45 from M15, H3 from H1, MN3 / MN6 /
  MN12 from MN1. A source without intervals of its own (Twelve Data, CSV)
  gets M15 and whatever M15 can build.

Building (`core/candles.resample`): first open, highest high, lowest low,
last close, summed volume. A candle is never built over a hole: that bucket
is left out and counted in `gaps`. The newest bucket is kept as forming; the
oldest one is kept, and flagged `partial_first`, only when the source has
nothing older. A built candle is closed only when its bucket is complete and
its last part is closed; a newest bucket that lacks a part is never shown,
let alone as closed.

An empty answer from the source is never data: it is not kept in place of
the candles, and the route answers 503.

When the source fails, the chart request answers 503, the source is left
alone for 5 seconds (or as long as it asked after a refusal), and no kept
candle is passed off as current (while the chart stands still in closed hours
nothing newer is due, so it answers all the same). None of this touches the
signal path.

### Market hours only (2026-12-23)

The source trades around the clock, gold does not. At the owner's request the chart shows no trading from hours in
which gold's market is closed, and it stands still during them; there is no switch for the old view. "Closed" is
`core.sessions.calendar_closed` ("Market hours" below). `backend/app/core/markethours.py` (pure) turns that calendar
into merged closures and cuts candles down to them; `backend/app/marketchart.py` (`MarketChart`) stands between
`ChartCandles` and the page's two candle routes, and every tick for a page passes its `market_tick`.

- A candle without a second of market time is left out; one wholly in market hours is sent as the source gave it.
- One that spans the start or the end of a closure (every D1 and longer, an H2 or H4 over the daily break, an M30
  or longer at an early close) is rebuilt from the M15 candles inside it that open in market hours: the chart's own,
  and for older ones the volatility cone's local store (`data/volcone_candles.db`, read only, nothing is downloaded
  for it).
  While it forms, its own newest price is its close, as long as that is a price of market hours. With an M15 candle
  missing (the newest quarter hour may be a moment late) it stays as the source gave it and is counted in `mixed`:
  0 is expected once the store is filled, not measured on the server yet (2026-12-23). M1 to M15 are never mixed.
- Built lengths (M2, M10, M45, H3, MN3, ...) are built from these candles by the rules above, applied to market time:
  closed hours inside a bucket are not a hole.
- The first candle after a closure says `joined: true`: it is the next candle, not a gap.
- Depth: after a weekend most of the newest 1,500 M1 candles lie in closed hours. For M1, M3 and M5 (and M2, M10
  from them) older market candles are kept, up to 1,500 in all, and with fewer than 1,000 one request asks the
  source for the stretch before them (at most 1,499 candles, and at most one request a minute whatever the answer was;
  after a refusal the source's own wait, at most an hour). A second empty answer in a row is taken to mean that there
  are none. The kept candles go only when nobody looked for so long that market time is missing between them and the
  newest ones; a hole of the source's own stays an ordinary gap. M15 and longer show what is left of their candles:
  about 1,000 M15 candles in an ordinary week.
- Standing still: while the market is closed and the newest candle has its final values, both routes answer from
  memory (`mode` "closed" on the stream). The source is asked for no candle, its being down changes nothing, and no
  live candle stream is kept; all of it goes on by itself at the opening. One exception: while too few M1, M3 or M5
  candles are there, the request for older ones is repeated as above. A `mixed` candle is still rebuilt when its
  missing M15 candles come in, also one that the source lists late: after a PC that slept over the close, or a server
  started in the closure, the page can ask before the feed's first poll, and the last candle is right as soon as the
  feed has polled. The feed polls on as always.
- No candle in market hours at all: 503 (on the stream `error` "unavailable") with a wait of at most 60 s, or as long
  as the pause after a failed request lasts.

What keeps the 24/7 candles and is unchanged: the signal rule C0 and its filters, the feed, the journal, the
outcomes, E1, S1, the prediction ledger, the cones (`/api/range-cone`, `/api/vol-cone`, `/api/vol-cone-daily`,
`/api/vol-cone-now`), the market-analysis panel,
the 5/5 study and the paper account, e-mails and notifications. So a value of theirs can rest on a price that the
chart does not show: a signal decided on the last candle of a closure is sent at the opening (the filter goes by the
moment it is sent), and its arrow stands on the first candle after it. The panel's table also lists support and
resistance zones from closed hours; the chart («Бүс» and the SMC layers) leaves those out. The answer holds the newest
zones only, so after a long closure those from before it can be missing on short intervals.

Known limits: the calendar is CME's, not confirmed for MOT Capital. The UTC day starts at 00:00, so Sunday's D1 is
the one hour from 23:00 UTC (the two from 22:00 in US summer time), and W1 stays forming over the weekend because
that hour belongs to it. A forecast made shortly before a closure still reaches into it. Tests:
backend/tests/test_markethours.py, test_marketchart.py, test_page_market.py.

## The chart's live stream (`GET /api/candles/stream?timeframe=TF`)

Signals never depend on the chart stream: the feed polls closed M15 candles
over REST, does not read any stream, and decides the same with or without one.

One timeframe, one origin, history and live alike: the live bars of a
timeframe come from the same candles as its `/api/candles` history (M2 from
M1, H1 from the source's 1h candles, M15 from the feed); only a candle that
spans a closure of the market is rebuilt from M15 candles, in both alike
("Market hours only" above). The page draws nothing from the tick for any
timeframe but M15.

How it works (`backend/app/chart.py`, `backend/app/candlestream.py`,
`backend/app/datasource/ws.py`):

- One thread per origin timeframe somebody is watching, started by the first
  open chart stream that needs it and stopped when nobody has watched it for
  30 s (while the chart stands still in closed hours an open page does not
  count as watching). Binance:
  `wss://fstream.binance.com/market/ws/xauusdt@kline_<interval>`
  (public market data, no key; the client sends nothing but pongs). The
  exchange pushes the forming candle about every 250 ms while trades happen,
  and once more with its own `closed` flag at the end.
- Each update is laid over the kept candles (`core/candles.lay_stream`): the
  same open time replaces the newest candle, the next one is appended, an
  older one is ignored, and a jump over a missing candle is never built
  over: the candles are refilled over REST instead.
- After every (re)connect the origin is refilled over REST (tail, or the whole
  history when the tail does not reach), so candles missed while
  disconnected are there, once and in order. A dropped stream is opened again
  after 1, 2, 5, 10, then 30 s; a refusal (418, 429) is waited out. The
  pauses start again at 1 s only after a connection that delivered and stayed
  up for a minute: a stream that is cut right after its first update, again
  and again, waits longer each time (and its refills with it), like one that
  never opens. A message that cannot be read (not JSON, a number that is not
  finite such as `Infinity` or `1e400`, a negative volume) breaks the
  connection like any other failure and counts for the pauses.
- While the stream delivered within the poll interval (2 s), the origin's REST
  tail refresh is skipped. When it has been silent longer, or is down, REST
  refreshes as it did before. So the stream only makes things faster.
- A candle the exchange closed with its own flag keeps those values: a REST
  answer from a copy that lags and still lists it as the forming newest one,
  with its values from before the close, does not reopen it.
- A candle the stream closed only by starting the next one (no closed flag
  seen, for instance after a reconnect) may lack its last trades. It is sent
  with `closed: false` until a REST answer lists a newer candle (asked about
  2 s later, again while a lagging copy still lists it as the newest, at most
  5 times); then it is sent closed with REST's final values. A built candle
  that holds it is not closed before that either.
- `TRADEPILOT_CHART_STREAM=false` switches the stream off: everything works
  from polling, `mode` is always "poll".

Events: name `candles`, data:

```
timeframe    the chart timeframe asked for
bars         the newest 3 bars, oldest first, in the shape of /api/candles bars, joined
             included ([] when error is set: nothing is passed off as current)
mode         "stream": the origin's live stream is connected and delivered within 10 s
             "poll":   the bars come from the REST-refreshed candles (no stream for this
                       source or timeframe, the setting is off, or the stream is down or quiet)
             "closed": gold's market is closed and the bars have their final values: they stand
                       still until the opening
at           the source's time of the newest confirmation of these candles, UTC seconds:
             the exchange's event time of the last stream update (a message whose event
             time lies more than a day before its candle's open or after its close is
             refused as broken), or, from polling, the
             server's clock when the last REST answer (or the feed's last good cycle, for
             M15 and what is built from it) arrived; null before any. With mode "closed":
             when the market closed
age          seconds since the server received that confirmation (its own stopwatch;
             no clock difference in it). Rises while nothing new arrives; 0 with mode "closed".
rev          history counter of the origin's market candles: moves whenever ones older than the
             newest three changed (a refill after a reconnect, a reload, a hole that healed),
             older ones came in front, or the kept ones were replaced. What the source trades in
             closed hours does not move it. /api/candles carries the same number.
gaps         breaks in the whole kept history of this timeframe (market time missing between
             two candles; /api/candles counts only within its limit)
error        null, or "unavailable": the source gives nothing right now
retry_after  with error: seconds before the source is asked again; else null
```

Example (real, Binance XAUUSDT, M1, 2026-11-23):

```
event: candles
data: {"timeframe": "M1", "bars": [{"time": 1795439220, "open": 3624.38, "high": 3625.64,
"low": 3623.02, "close": 3625.4, "volume": 445.315, "closed": true}, {"time": 1795439280,
"open": 3625.46, "high": 3627.88, "low": 3625.46, "close": 3626.85, "volume": 460.308,
"closed": true}, {"time": 1795439340, "open": 3626.77, "high": 3626.77, "low": 3626.48,
"close": 3626.48, "volume": 10.699, "closed": false}], "mode": "stream", "at": 1795439341.101,
"age": 0.0, "rev": 1, "gaps": 0, "error": null, "retry_after": null}
```

Timing: the first event is sent at once. Then an event whenever the bars,
`mode`, `rev`, `gaps` or `error` changed, at most one every 0.2 s per page
(what changed meanwhile is coalesced: the newest state wins, there is never
a backlog), and at least one every 5 s as a heartbeat (same bars, newer
`age`; the only events while the chart stands still in closed hours). A page
can call the chart late when `age` grows past a few seconds
and the stream silent when no event came for well over 5 s. An update of
one origin wakes only the chart streams whose timeframe comes from it (each
stream also looks at its candles every 0.5 s, which is how M15 and M45 see a
new feed cycle). The events are strict JSON: a number that is not finite is
never sent (such an event is left out and logged).

What the page does with it: see "The page and the chart" below. At most 8
chart streams are open at once; the slot is taken when the request is
accepted, so streams asked for at the same moment cannot pass the limit
together, and it is given back however the response ends, also when it never
starts. The stream ends when the session ends (logging out included) and
when the server stops (Ctrl-C with a page open still stops the server at
once).

Browsers allow about six connections to one server over HTTP/1.1, which
uvicorn serves. Every open dashboard keeps its tick stream (signals are
announced from hidden tabs too), and the tab on screen also its chart
stream; a tab hidden for more than 10 s gives its chart stream back and
asks for no tail requests. So up to four dashboard tabs leave a connection free for the
other requests (before the chart stream: five); with more, requests wait in
the browser's queue until a tab is closed. HTTP/2 behind the proxy of the
deployment (Phase 9) removes this limit.

In the page the chosen timeframe and the starred ones (quick buttons, M15 and
H1 by default) are kept in the browser's local storage. Choosing quickly is
safe: every load carries a number and only the newest one may fill the chart,
and only the newest choice's chart stream is drawn.

## Selective BUY/SELL direction

On the six analysis intervals, `GET /api/timeframe-positions?tf=<interval>` includes `selective_only` and `selection`. The latter reports the confidence cutoff and the held-out counts for this timeframe. `assessed` counts original five-vote episodes, `selected` counts those retained by the filter, `scored` counts retained episodes with a resolved label, and `correct` counts correct directions among those scored. With no scored episodes the hit rate is undefined.

`unavailable` covers a missing or mismatched model or unavailable inputs. `unverified` means the historical evidence gate is closed. `waiting` means no fresh episode has qualified. Only `selected` carries a fresh `selected_signal`. In selective mode the interval strip describes the latest closed bar with unanimous votes as rising or falling. Historical trade arrows require a matching qualified paper plan. H1 and H4 are direction studies. M1, M5, M15 and M30 also use the shared paper slot.

Version 2 adds the same timing check to live and historical selection. The candle body and both one-bar and four-bar changes must point in the proposed direction. The close must be on that side of EMA20, at most one ATR away. Re-evaluate older model files with the updated evaluator to measure this combined rule.

Set `TRADEPILOT_SELECTIVE_ONLY=true` and point `TRADEPILOT_SELECTIVE_MODEL_PATH` to the evaluation artifact. Restart the app to load it. In this mode the shared simulator admits fresh qualified episodes only. Browser and email signal announcements follow an admitted paper plan, including its entry zone, SL and TP. An already filled position continues through settlement. [Evaluation and reproduction](reports/2026-12-14-selective-direction.md)

While `TRADEPILOT_SELECTIVE_ONLY=true` every screen shows the banner «Сонгомол горим асаалттай: M15 дохио
зарлагдахгүй» (`#selective-banner`, under the news window banner; fixed words in index.html; app.js
`renderSelectiveBanner` follows the tick's or the snapshot's `selective_only`, which the server sends only in this
mode; it runs on every tick and with every snapshot, so the ticks alone show the banner while `/api/state` fails).
`.env.example` sets the switch to `false`, the code's default (audit K4, 2026-12-23). In this mode the
feed-down e-mail and the other system alert e-mails (a failed backup, say) are not sent either, and the browser
shows no feed-down or feed-back notice; the alerts are still listed on the page. The banner and the comment in
`.env.example` say so; if system alerts are one day e-mailed in every mode, both lose those words. Tests:
backend/tests/test_k4_selective_default.py, backend/tests/test_selective_delivery.py.

## The announced signals come first on the chart (2026-12-16)

The owner's choice after the system audit of 2026-12-16: the signals of the server's log (`/api/state` "log": the
latest sent decisions it keeps, at most 60, from its start) are drawn on the M15 chart whatever the layers say, and the
card's entry zone, TP and SL with them; the card's zone, TP and SL also on every other interval (the owner's
request, 2026-12-16: the levels are prices), as long as the chart shows the feed's own instrument. A log row this run announced (`email` is an object, `not_configured`
included) is a plain green / red «BUY» / «SELL»; a row it did not announce (`email` null: decided again from history at
start-up, or late after a pause) is grey and smaller, the worded ones say «BUY (дахин)», with a legend line. The card
of such a row (the newest one after a restart) draws grey lines «TP (дахин)» / «SL (дахин)», and says in words whether
an earlier run announced it (next section). Every other interval says
«Дохионы интервал M15». A log signal from closed market hours sits on the last candle before them (2026-12-23).
No 5/5 study arrow, of either side, is drawn on a log signal's candle (nor for the same
decision). Full screen stays the clean view: the arrows, no lines or boxes. Signals older than the log are not drawn
(focusing them from «Дохионы түүх» does, with «5/5 ба симуляц» off).

The experimental layers are off until the reader turns them on (the choice is kept in this browser; a stored '1'
from before is kept):

- «5/5 ба симуляц» (formerly «Long / Short», `tradepilot.chart.positions`): the 5/5 study confirmations, drawn as
  «5/5 BUY» / «5/5 SELL», and the paper account's boxes, labelled «Симуляц BUY» / «Симуляц SELL». Never announced;
  the mean net result of the rules behind them was negative after cost (docs/reports/2026-12-13-timeframe-stops.md).
  With it on, the card's lines say «Дохио TP» / «Дохио SL». The study status lines under the chart word the same
  results as «5/5 BUY (дохио биш)» and «Шүүсэн 5/5 (дохио биш)».
- «Эргэлт» (`tradepilot.chart.turns`), below.
- «Дараагийн үнийн хүрээ», the range cone (`tradepilot.chart.rangeCone`). Since 2026-12-20 no coverage figure is
  typed into the page (`CONE_COVERED` is gone): its button title and the fixed sentence under the chart
  (`#range-cone-check`) give the scope of the old check (Binance XAUUSDT, 2026-09-01 to 12-12, daily at 00:00 UTC,
  103 closes, M1–H4: the 50 / 80 / 95% bands held fewer closes than their names;
  docs/reports/2026-12-14-chart-ranges.md), say that other intervals were not measured, and point to the
  «Хэлбэлзлийн хүрээ» panel for a range with a measured record ("The volatility cone"). The overlay itself is
  unchanged.

Selective mode (`TRADEPILOT_SELECTIVE_ONLY=true`): the admitted plans are the announced signals. Their arrows and
boxes are drawn whatever the toggle says, in plain words («BUY · Орох бүс …»), and the interval note names M1, M5,
M15 and M30. Tests: backend/tests/test_page_announced_first.py.

## What the card says about the signal itself (2026-12-23)

From the outside review of 2026-12-23: did this run of the server announce the signal, how old is it, does it repeat a
position that is still open. Words and display only: not one signal more or fewer is decided, announced, mailed,
journalled or graded because of them. Selective mode is outside this. Two sources: the signal's own `email` key (the
log of `/api/state` and the tick's card), and the journal's rows the page already loads for the marker groups
(`/api/outcomes?period=7d&side=all&origin=all&realistic=false`), by feed, side and `signal_time`: their `origin`,
`decided_at` and `outcome.state`. The page asks for those rows every 120 s and 5 s after each M15 close, but not while
it is hidden (a background tab, a minimized window): there they stay as old as they were. A position lives at most 24
hours, so 7 days hold every open one.

**A signal this run did not announce (`email` null).** The page is silent for it: it only counts as seen (in memory and
in `tradepilot.lastSignal`), without a browser notice, a sound or a title flag, from the log and from the tick's card
alike. Before 2026-12-23 an open page announced such a row as a new signal when it was newer than the last one the page
had seen. Only an explicit null is silent; a row without the key (an older server) counts as announced. A signal is never
served with null first and with its object a moment later: the decision and its email status are written in one hold of
the feed's lock (`live.py`, `_apply`), and every tick and snapshot is made under the same lock, so the first answer that
shows an announced signal has the object. The consequence: a signal that closes while the server is down is silent, also
when the server is back three seconds after the close (nothing that closed before the first answer is announced, "Flow").
It is in the log, on the card while it is valid, and grey on the chart. The card then says which of four it is, by the
signal's journal row:

- `live`: «Энэ дохиог {HH:MM}-д зарласан. Сервер дараа нь дахин ассан.» ({HH:MM} = its `decided_at`; a restart
  changes neither its origin nor that time);
- `replay`: «Энэ дохиог зарласан тухай бүртгэл алга: түүхээс дахин тооцсон.» Not "it was not announced": an earlier
  run that announced it but could not write its journal leaves the same row, and so does one in selective mode, which
  had a server and a price;
- `late`: «Энэ дохиог зарлаагүй: шийдэх үед хугацаа нь дууссан байсан.»;
- no row, or the rows are not loaded: «Сервер дахин ассаны дараа түүхээс тооцсон дохио. Өмнө зарласан эсэх нь
  тодорхойгүй.» There can really be no row: a replay that begins in the middle of a run of signals can decide one that
  was a duplicate when it closed, and the journal does not write it ("Signal outcomes").

**Its age.** The card's line under the side ends with it: «… 21:15-д хаагдсан лаа · 14 минутын өмнө», under a minute
«саяхан». An announced signal whose journal row was decided more than 60 s after its candle closed (the PC slept, the
source was silent) says «Хоцорч зарласан: лаа хаагдсанаас {n} минутын дараа.» It is an announced signal, so its origin in
«Дохионы түүх» is «Зарласан»; «Хоцорсон» there is one that had already expired when it was decided and was not announced
(the help says both). A browser notice shown more than 60 s after
the close begins with «Хоцорсон дохио: лаа {n} минутын өмнө хаагдсан, {left} минут үлдсэн.», and with «Ханш орох бүсээс
гарсан. Хөөж орохгүй.» when the card of the same signal says `outside_zone`. The e-mail (`notify.signal_message`, `now` =
the feed's time as it announces; the limit is `notify.LATE_SECONDS`) has the same «Хоцорсон дохио» line right after its
first line, and its «Хүчинтэй» line names the minutes left as it went out in place of the full length («…, илгээх үед 14
минут үлдсэн», on time «…, 30 минут»); on time the mail is byte for byte what it was before. All minutes are rounded
down; under one minute left it is «1 минут хүрэхгүй хугацаа үлдсэн». A mail can be read later than it was sent: the end
of the validity, a clock time, still holds then.

**A repeat.** Measured on 2026-12-23: 76 of 120 announced signals came while an earlier announced one of the same side was
still open in the simulation, at most 9 at once (the new one included), never an opposite one. Counted are the rows with
`origin` `live`, of the card's feed and side, with an earlier `signal_time` and `outcome.state` `open`; not
`pending_entry`, `uncertain`, late or replay rows. One function counts for the card and the notice. With k of them (side
SELL or BUY, m = k + 1) the card has a box of its own right under the validity bar, in both zone states, not in the red
of a loss: «Ижил чиглэлийн давталт: өмнөх {k} {side} симуляцаар нээлттэй хэвээр.» and «Ижил хэмжээгээр бүгдийг авбал
нийт эрсдэл нэг арилжааныхаас ойролцоогоор {m} дахин их болно.» (about: the SL distances differ). It does not say that
the signals belong to one movement: by the chart's own swings (`leg_id`) 49 of 79 repeats did not. It is worked out again on every tick, so it follows an exit without a new card. It
adds «(сүүлийн тооцоогоор)» while the rows cannot be called fresh: they came before the card's candle closed (the first
seconds) or do not hold the signal's own row yet, the newest request failed, or the page has lost the server. Without
rows a card with `run` > 1 says «Өмнөх {side} симуляцаар нээлттэй эсэхийг шалгаж байна.» while the first answer is on
its way, and «Өмнөх {side} симуляцаар нээлттэй эсэхийг шалгаж чадсангүй.» when the last request failed and there are no
rows or only ones older than that candle: a failed request never reads as "none open". An opposite open position, which
should not happen, gets «Эсрэг чиглэлийн өмнөх {n} {side} симуляцаар нээлттэй хэвээр.».

The notice adds one line (its title does not change): «Давталт: өмнөх {k} {side} нээлттэй (симуляц)», with rows that are
not fresh «Давталт: өмнөх {k} {side} нээлттэй (симуляц, {HH:MM}-д тооцсон)». A hidden page asks for no rows, so there
they can be hours old; when they are not fresh and show none open, or there are none, a signal with `run` > 1 says
«Дараалсан {run} дахь {side}. Өмнөх {side} симуляцаар нээлттэй эсэх нь тодорхойгүй.»: the server's own number, as in the
e-mail, and never a silence that reads as a first signal. The hidden live region says the repeat once per signal, not on
every tick, also when the rows show it only after the card came. The chip «Дараалсан N дахь» (`run`) shows in both zone
states. The e-mail carries no such count, because the server does not know
it when it writes the mail; it keeps its «Дараалсан N дахь» line. Repeats are not hidden, muted or graded: that would be
a change of the rule.

Tests: backend/tests/test_signal_words_web.py (the server's answers, a restart under an open page),
backend/tests/test_page_signal_words.py (the sentences), backend/tests/test_notify.py (the mail).

## Chart reversals (Эргэлт)

The browser computes **◇ BUY** and **◇ SELL** from the selected interval's own closed candles. This display layer is off by default since 2026-12-16 (no measured record of its direction exists), including in full screen. The toggle persists in this browser. Hover a marked candle to see the extreme price, the pivot's opening time and the time the confirmation candle closed. On a compressed chart some arrows keep only their shape. Trade markers take priority on the same candle. These observations never enter the strategy, journal, simulator or alert pipeline.

The pivot must set a strict low or high relative to the previous 12 bars and hold through confirmation. Equal prices to the right are allowed. Ambiguous outside bars are skipped. The distance from the opposite extreme of those 12 earlier bars must reach three times the mean true range of the 14 bars immediately before the pivot. On bars two through four after the pivot, a close at least one such range away must also clear all intervening highs with a rising body for BUY or all intervening lows with a falling body for SELL. The arrow belongs to the first bar satisfying both conditions. Missing or malformed candles reset the window; a candle joined over closed market hours (`joined`) continues it. A partial first candle is excluded.

An intervening opposite pivot allows a new arrow of the same side. Without one, the new extreme must form after 12 intervening candles since the last confirmation and exceed the old extreme by at least three average ranges. This lets the study recognize a new low after a prolonged decline or a new high after a prolonged rise.

## Chart price ranges (`GET /api/range-cone?tf=M1`)

The chart sends `horizon=4h` on M1 through M45. This option projects four hours
from the latest confirmed chart close, rounded up to six bars on M45. Omitting
the parameter preserves the original API horizons and the signal evaluation.
The chart reserves actual future time slots for the full projection. No
projected candle enters the OHLC history. A separate M1 history cache
(`*.projection.sqlite3`) can supply older, complete windows of the same feed.

For the four-hour chart requests on M1, M2, M3, M5, M10 and M30 each
point also carries `estimate` (the anchor plus 25% of the move to `p50`),
`up` and `down` (counts of historical closes above and below each window's
own base). Ties count in neither direction. The empirical quantiles and
touch counts stay unchanged. The legacy estimate remains for comparison.

The chart now uses one pink path for «Туршилтын таамаг». Its optional
`projection.points` start at the anchor, include up to five turns, and end
at the horizon. The model fits consecutive pairs of closed windows using
price changes, recent momentum, range and the position of the close.
It requires the latest complete window and at least 20 adjacent pairs.
Each selectable price lies on the same line. The 80% band and the counts
describe past windows. [M1 evaluation](reports/2026-12-14-forward-path.md)

The active chart supplies the anchor. Cold requests can return `warming_up`
while a background reader loads up to ten days plus alignment history.

This authenticated endpoint uses the chart interval supplied in `tf` (default `H1`). Each response identifies the source, symbol and interval. On success, `as_of` and `anchor` give the UTC time and price of the latest confirmed close. `samples` counts complete historical paths, `horizon_steps` counts projected candles, and `horizon_seconds` measures the actual time to the endpoint. The points start at step zero and carry their UTC times and closing-price quantiles `p025, p10, p25, p50, p75, p90, p975`. The H1 response retains its original 24-hour fields. Weeks use Monday UTC and calendar projections follow actual month boundaries.

The enabled overlay follows chart interval changes. While gold's market is closed the page neither draws it nor asks for it (2026-12-23); the endpoint itself still answers, from 24/7 candles. Its terminal 80% interval supplies the upper and lower targets. Each target reports the number and fraction of paths whose highs or lows reached the corresponding relative level before the horizon elapsed. An unavailable response supplies a reason, including insufficient history or stale data. The forecast draws from historical candles on the active feed and is independent of paper entries. [Horizons and empirical evaluation](reports/2026-12-14-chart-ranges.md)

## The volatility cone (`GET /api/vol-cone`, 2026-12-20)

«Хэлбэлзлийн хүрээ»: a volatility cone made from the feed's own closed M15 candles, always shown beside how often the
price really closed inside it. A view only: it never feeds the live rule C0, S1, E1, the journal, e-mails,
notifications or the chart, and it is not a target. Code: `backend/app/core/volcone.py` (the maths, pure),
`backend/app/volcone_store.py` (candle store), `backend/app/volcone_log.py` (forward log),
`backend/app/volcone_service.py` (thread and answer), `backend/scripts/evaluate_volcone.py` (back-test). Model
version 1 is pre-registered in `docs/prereg/2026-12-20-volcone-v1.md` and `.json` (a test compares the `.json` with
the code's constants). It is frozen when the owner writes `2026-12-20-volcone-v1.sha256` (docs/DEPLOY.md); until then
the server writes no forward row. The chart's range cone (`GET /api/range-cone`, above) is another method and stays as
it is until it is moved to this model (not decided).

The model (version 1; every constant is in the pre-registration, and any change needs a new version: the next free
number, 4, since 2 and 3 are the two cones' below):

- One distribution per horizon, lookback and market state: the percentiles 2.5, 16, 50, 84 and 97.5 (NumPy's linear
  interpolation) of overlapping log returns of closes, each turned into a price as `anchor * exp(q)`. Bands 68%
  (p16 to p84) and 95% (p025 to p975), plus the median. No normal distribution is assumed, and nothing is
  conditioned on the hour, the weekday, news or the level of volatility.
- Horizons in calendar time: 4 h (16 steps of 15 min), 24 h (24 steps of 1 h), 7 d (28 steps of 6 h).
- Lookbacks: «3 сар» 91 days, «1 жил» 364 days, «Урт хугацаа» all the history the feed has, served only from 728
  days (Binance XAUUSDT starts on 2025-12-11, so not before 2027-12-09 there).
- Market state at a time t: "closed" when `core.sessions.calendar_closed` has the market closed at t and still one
  hour later (so the one-hour daily break counts as open), else "open". A cone's samples are the windows of its
  lookback whose origin is in the same state as the cone's own origin and whose whole path ends by `as_of`. Why: a
  24/7 feed mixes quiet weekend windows with weekday ones; pooled, the "68%" band held only 57.6% of open-market
  closes in the explored period.
- The value at a time T is the last close at or before T. A missing candle is expected when the calendar has that
  quarter hour closed, and a hole when it has it open; a sample that ends in a hole is dropped; nothing is stitched
  or interpolated.
- No look-ahead: a cone at `as_of` reads only the candles closed by then (their prices, times and count, the
  `history` fields too). Tests compare the full history, the history cut at `as_of` and the history with every later
  candle scrambled, on synthetic candles and on a slice of the real archive.
- Too little history is unavailable with its reason, never a shorter window; the first failing check wins:

  | Check | `reason` | Extra fields |
  | --- | --- | --- |
  | the lookback lies inside the history (long: at least 728 days of it) | `history_too_short` | `have_days` (rounded down to 0.1), `need_days` |
  | at least 40 windows that do not overlap (greedy count from the earliest origin) | `too_few_independent` | `independent`, `need` |
  | at most 2% of the lookback's open-market quarter hours without a candle | `history_holes` | `missing_open_share` |
  | at least 1,000 valid samples at every step | `too_few_samples` | `samples`, `need` |

  So 3 months never serves the 7-day cone (13 windows). Below 200 non-overlapping windows a model is served with
  `tail_weak` and the page says that the 95% edge is weak (on Binance today: 3m / 24 h, 1y / 7 d and the 3m / 4 h
  closed state). On a feed with closed-market gaps (no candle while the calendar has the market closed) almost every
  candle closes in the open state, so its closed-state cone is unavailable: with 3m by `too_few_independent` (the
  check comes first; about 13 Friday closes), with 1y by `too_few_samples`. This case is checked on synthetic candles
  with such gaps (backend/tests/test_volcone.py).
- `touches_closed`: the horizon holds calendar-closed time (always at 24 h and 7 d). A sentence on the page only.

Two records, kept per market state of the origin and never pooled. A series is (feed, model version,
pre-registration hash, horizon, lookback, market state); lookbacks, horizons, feeds and states are never added
together.

- **The back-test** (exploratory). `python -m backend.scripts.evaluate_volcone` walks the fixed origins below through
  the stored candles (`--store`, the server's candle store opened read-only: the verified range that holds the newest
  candle; or `--csv` candle files, whose whole span counts as verified). Each cone is made from the candles closed by
  its origin and settled by the forward log's rule. It writes `data/volcone_record.json` whole or not at all (a
  temporary file, then a replace) and a Mongolian report `docs/reports/<date>-volcone-backtest.md`; `--hashes` prints
  the pre-registration's hash lines. Origins from 2026-06-01 to 2026-12-13 UTC (the explored period: scored while the
  model was being chosen) are also counted apart. Every back-test figure from before the freeze is exploratory, not
  confirmation. The server re-reads the file when its size or time changes (no restart) and uses it only when
  `core.volcone.check_record` accepts it (kind, version, model version, feed and calendar label match, and every count
  is consistent); otherwise the reason is `invalid_record`, `other_feed` or `other_model`.
- **The forward log** (`data/cone_forecasts.db`). Origins are fixed and never overlap inside a series: 4 h at 00, 04,
  08, 12, 16 and 20 UTC; 24 h at 04:00 UTC (12:00 in Ulaanbaatar); 7 d on Monday 04:00 UTC. The running server writes
  one row per available lookback at most 60 s after the origin's close (`made_at`, checked by the table), and only
  while the live feed runs, its status is `ok` and the pre-registration is frozen with its `.md` and `.json` still
  matching their LF-form hash lines (checked again whenever one of the three files changes; a row carries the `.md`'s
  hash). A row keeps the origin's market state, the anchor, the five terminal prices, `samples` and `independent`. A
  row not written in that minute is never written, so rows exist only for origins at which the server ran. After its
  horizon a row is settled once from the same feed's verified candles (`core.volcone.settle`): **closed inside** 68 /
  95 (the last close at or before the end lies in the band; the edges count as inside) and, apart from it, **stayed
  inside** (no candle's high or low left the terminal band's edges during the horizon: lower by construction; null
  with reason `path_hole` when an open-market candle of the path is missing). Unscorable rows are counted and shown,
  never dropped: `no_candles` (an open-market candle before the end is missing inside a verified range),
  `no_history_call` (the source has no history call and the live frame no longer reaches the row), `source_silent`
  (at least 3 failed history calls for the row and 7 days since the first of them; a burst of failures after a long
  stop gives nothing up). Write once, settle once, never delete: the table enforces it (the unique key, the CHECK on
  `made_at`, triggers), not only the caller.
- **Reading rule**, per series: one frozen evaluation the first time the series has at least 300 scored rows from at
  least 12 UTC weeks. Week-block bootstrap (2,000 draws, seed 20261221), the 95% percentile interval of the share
  inside; `ok` when the nominal share lies inside the interval (no difference detected, not a confirmation), `narrow`
  when the interval lies below it, `wide` when above. It is stored with the origin hours it rests on and never
  changed (the table refuses it). Before the gate: counts only, no verdict. The running counts stay visible after it.
- The server sends counts and bootstrap intervals, never a coverage rate; the page works out the percentage.

What was seen before the freeze (exploratory: 91-day lookback, the M15 archive, origins 2026-06-01 to 2026-11-23, the
design review's run): same-state samples, 4 h open market 505 of 747 closes in the 68% band (67.6%) and 717 of 747 in
the 95% band (96.0%); 4 h closed market 197 / 303 (65.0%) and 277 / 303 (91.4%); 24 h open market 85 / 125 (68.0%)
and 119 / 125 (95.2%). The build's re-run on the archive gave the same closed-market and 24 h counts, and 750
four-hour open-market origins instead of 747 (three origins of 2026-11-23 included). By origin hour the 4 h "68%" band held 50.4% of
closes for 12:00 UTC origins and 86.1% for 20:00 UTC ones: the cone does not know the hour, and the page shows the
table by origin hour. Full list: the pre-registration's section 3.

The candle store (`data/volcone_candles.db`): every closed M15 candle the feed listed, from the live frame or from the
source's history call, per (source, symbol, timeframe). A stored candle is never overwritten (a later, different
value is counted in its `conflicts` and logged once). Verified ranges `[start, stop)` are where the source was read
in full: a missing candle inside one is definitive, outside one it is unknown and asks for a history call. The fill
makes at most one history call per check and none within 2 s of the last, 14 days (1,344 quarter hours, one request
on Binance) per call: first the ranges that due forward rows need, then gaps between verified ranges, then older
chunks, back 10 years at most or until an empty older chunk marks the source exhausted (looked at again after 7
days). At most 120 calls per feed and UTC day; after a 418 or 429 no call for 15 minutes (the source's `Retry-After`
when longer, at most an hour), after any other failure 60 s. The count and the waits are kept in the file, so a
restart neither resets the cap nor repeats a refused call early. A source without a history call (Twelve Data) is
`unsupported` for the life of the process: the store then holds only what the live frame brings. On Binance XAUUSDT
the first fill is about 27 or 28 calls (a few minutes). The calls use the live feed's address at the source and stop
at the first refusal.

The three files sit beside the journal (`Path(settings.journal_path).parent`, `data\` by default), as
`server_runs.db` does; there is no new setting. Building the service touches no file and reading never creates one:
the store is created only while the live feed runs, the forward log with its first row, the record file only by the
script. The daily backups copy all three (docs/DEPLOY.md). Two feeds in one file never mix: another feed starts its
own records, and its old pending rows settle only when the server runs on that feed again.

The thread (`volcone`, started with the live feed; every 5 s):

1. stores the live frame's closed candles;
2. makes at most one history call for the fill;
3. works out the cones of the three horizons when the newest closed candle changed (or older candles arrived, at
   most every 60 s), from the stored verified run that holds the newest candle; without the live feed from the
   frame's closed candles alone, the store not opened;
4. writes the forward rows of an origin that is due;
5. settles the due rows (at most 200 a check) or gives them up;
6. freezes the evaluations whose gate is met, and reads the log's summary and the record file.

A failure is logged at most every 300 s and stays in the service: the last good state is served. A request answers
from memory and never calls the source; without the thread (tests, the feed off) a request makes a read-only check at
most every 5 s (the first request waits for it).

Answer (`horizon` `4h` (default) | `24h` | `7d`; 422 for another; otherwise always 200; prices are the feed's own):

```
feed             {source, symbol, timeframe: "M15"}: the server's one feed; the page refuses another
model_version    1
status           "ready": the feed is ok and the cone is of a close less than 900 + 180 s old, or every
                 quarter hour since that close is calendar-closed
                 "stale": a cone exists but that rule fails; the last cone is still served
                 "warming_up": no cone yet and the feed is starting
                 "unavailable": no cone and the feed is not starting
reason           null; with "stale": "feed_late" | "feed_down" | "feed_not_running" (also while the
                 feed is starting) | "old_candle"; with "unavailable": "no_candles" | "feed_down" | "failed"
horizon, horizon_seconds, step_seconds, steps
                 "4h" 14400 900 16 | "24h" 86400 3600 24 | "7d" 604800 21600 28
as_of            close time of the anchor candle; null without a cone
anchor           that candle's close; null without a cone
end_time         as_of + horizon_seconds; null without a cone
state            "open" | "closed": the market state at as_of; null without a cone
touches_closed   bool; null without a cone
calendar         core.sessions.CALENDAR_LABEL
history          {first_time, last_time, candles, span_days, missing_open}: the candles the cone was made
                 from (closed by as_of only); nulls and 0 without a cone
  fill           the store's {state: "idle" | "filling" | "capped" | "paused" | "unsupported", supported,
                 calls_today, cap_per_day: 120, exhausted, wait_until}; "paused" while wait_until lies ahead,
                 after a refused call and after a failed one alike, so the page's words name neither
record_file      {available, reason, generated_at, data_last_time, explored: {from, to}}
prereg           {file: "2026-12-20-volcone-v1.md", sha256 (null until frozen), reason: null |
                 "no_prereg" | "prereg_changed"}
gate             {min_scored: 300, min_weeks: 12}
next_origin      the next forward-log origin of this horizon
models           "3m", "1y", "long", each:
  lookback, lookback_days     91.0, 364.0, the span for long (null for an unavailable long)
  state, available, reason    reason null, one of the four checks, or "no_candles" when there is no cone at all
  window_start, origins, samples (valid at the last step), independent, tail_weak, missing_open_share
  have_days, need_days, need  the extra fields of an unavailable model's reason
  points         steps + 1 points {step, time, p025, p16, p50, p84, p975}, every price at step 0 equal to
                 the anchor; [] when unavailable
  end            the last point's five prices, or null
  record         {open: {backtest, forward}, closed: {backtest, forward}}, also for an unavailable model:
    backtest     {available: true, reason: null, from, to, rows, n, pending, unscorable, inside68, inside95,
                 n_path, stayed68, stayed95, since, last, weeks, interval68, interval95 ([lo, hi] from 12
                 weeks on, else null), explored: {n, inside68, inside95}, by_origin_hour: {"04": {n,
                 inside68, inside95}, ...}}, or {available: false, reason: "no_record" |
                 "invalid_record" | "other_feed" | "other_model" | "not_measured"}
    forward      the same counts from the forward log (without from, to and explored) plus gate_met,
                 evaluation, other_versions, other_prereg (rows of another model version or
                 pre-registration, counted only there), or {available: false, reason: "no_prereg" |
                 "prereg_changed" | "log_unavailable"}
      evaluation null until frozen, then {evaluated_at, last_as_of, n, weeks, inside68, inside95,
                 interval68: [lo, hi], interval95: [lo, hi], verdict68, verdict95: "ok" | "narrow" |
                 "wide", hours: {"04": 210, "08": 95}}
```

### The panel on the page («Хэлбэлзлийн хүрээ», `section#volcone`)

In `.live-lower`, full width under «Сүүлийн дохио» on «Шууд самбар» (the long-lookback cone's card comes after it, and
between the two the card of the cone that follows the present, once there is one), with the «Туршилтын» badge
(«Түүхэн хэлбэлзлээс тооцсон статистик хүрээ: дохио биш, зорилт биш»).

- Two switches, both kept in this browser: «Хугацаа» (4 цаг / 24 цаг / 7 хоног, `tradepilot.volcone.horizon`; asks
  for that horizon at once) and «Түүхийн загвар» (3 сар / 1 жил / Урт хугацаа, `tradepilot.volcone.lookback`; every
  lookback comes in the one answer, so it redraws and asks nothing).
- The meta line («Эх үүсвэр: … · M15 хаалт {as_of} → {end} … · суурь үнэ …») with the market state («Зах зээлийн
  төлөв: нээлттэй.» / «… хаалттай (амралтын өдөр, баяр).»), the samples line («… түүхэн жишээ · давхцахгүй … үе ·
  …-ээс») and, when `touches_closed`, «Энэ хугацаанд алтны зах зээлийн хаалттай цаг (амралтын өдөр, завсарлага)
  орно.»
- The plot: one SVG (`role="img"`, its label the two ranges and the median): one distribution in two halves, the
  upper half (p50 to p84, p84 to p975) in the up colour and the lower half in the down colour, the median dashed, the
  anchor a dot; the right edge says «95% ↑ …», «68% ↑ …», «Төв …», «68% ↓ …», «95% ↓ …» and the halves «↑ өсөх тал» /
  «↓ буурах тал», so colour never carries the meaning alone.
- The table: «Хүрээ», «Доод хязгаар», «Дээд хязгаар», «Түүхэн шалгалт: хаалт дотор», «Шууд бүртгэл: хаалт дотор»,
  «Шууд бүртгэл: бүх хугацаанд дотор», rows 68% and 95%; the record columns are the served cone's market state's (the
  caption says which). A count reads «{hit} / {n} ({pct}%)», under 20 rows «{hit} / {n} · цөөн тул хувь тооцоогүй», at
  0 rows «0 үнэлэгдсэн», with the server's interval («бутстрап завсар …») or «завсар тооцоогүй · n = …»; the forward
  cells add the pending and unscorable counts. A record that is not there is its reason in words, never 0.
- Lines: «Төв (медиан) …: өмнөх хаалтуудын дунд утга, таамаг биш.»; «95%-ийн зах сул: давхцахгүй … үе л бий.» when
  `tail_weak`; the back-test period with its explored part (the 68% and the 95% counts); the forward log's start and
  next origin (the next origin only for a lookback with a cone, since no forward row is written without one); before
  the gate «Дүгнэлт хийхэд эрт: … / 300 үнэлэгдсэн, … / 12 долоо хоног.», a line of its own when
  the gate is met but nothing is frozen yet, and the frozen evaluation only with its n, weeks, origin hours and
  intervals («нэрлэсэн хувиас ялгаа илрээгүй» / «хүрээ нарийн гарсан» / «хүрээ өргөн гарсан»); the other market
  state's record on a line apart; rows of other versions or pre-registrations, not counted; for 4 h the table by
  origin hour («Эхэлсэн цагаар (4 цагийн хүрээ)», in the display zone).
- The fixed notes: «Хүрээ нь зорилт биш.» with what 68% means; the halves are two sides of one distribution («Аль тал
  руу явахыг таамагладаггүй: дохио биш.»); the back-test against the forward log («батлах эсвэл няцаах нотолгоо
  зөвхөн эндээс хуримтлагдана»); the method.
- States: «Ачаалж байна» before the first answer; the shared error line, or «Хуучирсан» over the old cone, with
  «Дахин оролдох» (a stale cone's shapes are dimmed, its words and prices never; the time of the last good answer gets
  its date once the day has turned); an answer held of another feed or horizon is not drawn; `warming_up` «Лааны түүхийг ачаалж
  байна.» with the fill line; `unavailable` «Эх үүсвэрийн M15 лаа одоогоор алга.» and the reason in words; `stale`
  «Ханшийн мэдээлэл хоцорсон: …» with the reason, dimmed; an unavailable model «Түүх хүрэлцэхгүй: …» with the stored
  history span and the fill state, no plot and no prices, the record columns kept.
- Checks (`readVolCone`): the feed, the horizon, the status, the three lookbacks and the gate; for a cone `as_of` on
  a quarter hour, `end_time`, the steps, the points (times, the five prices in order, step 0 at the anchor, `end`
  equal to the last point); every record's counts (0 <= inside68 <= inside95 <= n, stayed68 <= stayed95 <= n_path
  <= n, stayed <= inside) and intervals; a frozen evaluation without hours, or whose verdict disagrees with its own
  interval, is refused. A failed check is a failed request.
- Requests: every 60 s and 5 s after each M15 close while «Шууд самбар» shows and the feed is known; at once for
  another horizon.

Tests: backend/tests/test_volcone.py, test_volcone_store.py, test_volcone_log.py, test_volcone_service.py,
test_evaluate_volcone.py, test_volcone_prereg.py, test_volcone_web.py, test_page_volcone.py (no coverage figure is
typed into the page).

## The long-lookback cone (`GET /api/vol-cone-daily`, 2026-12-23)

«Урт хугацаа (spot өдрийн)»: the volatility cone's model version 2. Bands for 1 and 5 trading days, made from the
owner's own file of daily spot XAU/USD closes since 1974-12-31 and laid around the feed's last M15 close, beside how
often a close really lay inside such a band. It stands beside version 1 (above) and changes nothing of it: other
history, other horizons, own files, own records, never counted together. A view only: it never feeds C0, S1, E1, the
journal, e-mails, notifications or the chart, and it is not a target. Code: `backend/app/core/volcone_daily.py` (the
maths and the scoring, pure), `backend/app/volcone_daily_file.py` (the daily file), `backend/app/volcone_daily_log.py`
(forward log), `backend/app/volcone_daily_prereg.py` (the interlock), `backend/app/volcone_daily_service.py` (thread
and answer), `backend/scripts/import_xauusd_daily.py` and `backend/scripts/evaluate_volcone_daily.py` (the owner's two
commands, docs/DEPLOY.md "The long-lookback cone").

**The pre-registration and its interlock.** `docs/prereg/2026-12-23-volcone-v2-daily.md` and `.json` fix the claims,
the data, the model and the reading rules. The freeze is the owner's: he writes `2026-12-23-volcone-v2-daily.sha256`
(two hash lines and a `frozen <UTC time>` line; done on 2026-12-24, 07:58:06 UTC). A band is a percentile of the file,
so before the freeze nobody may see one: without a key the server works out no band, reads no record and writes no row
(the answer holds the reason and the daily file's dates and counts), and the back-test script computes nothing.
`volcone_daily_prereg.state()` gives the key (one SHA-256 over the hashes of the `.md` and the `.json`; every forward row and the record carry it)
only while everything holds, else the first of these reasons:

| Reason | When |
| --- | --- |
| `no_prereg` | there is no `.sha256` |
| `prereg_changed` | the `.md`, the `.json` or an addendum is not what the `.sha256` says, or the `.sha256` has no `frozen` line with a time that can be read |
| `code_changed` | a constant differs from the `.json`, or `core/volcone_daily.py`, `core/volcone.py` or the calendar of `core/sessions.py` is not the pinned one (the file on disk, and the one this process loaded: a checkout under a running server closes it until the restart) |
| `frozen_later` | the time of the `frozen` line has not come yet by the server's clock (local time written as UTC, for instance); it opens by itself at that time |

It is asked at every check of the thread and again before an answer serves a band or a record. It pins the maths,
version 1's module and the calendar (a fingerprint of December 2025 to the end of 2030), not the loader, the log, the
service or the scripts. Any change of a constant, the maths, the first date or the calendar needs a new version, the
next free number 4 (3 is the cone's below), and a new pre-registration.

**The model** (version 2; every constant is in the pre-registration):

- The percentiles 2.5, 16, 50, 84 and 97.5 (NumPy's linear interpolation) of the log returns from each daily close to
  the close k rows later (k = 1 to 5), each turned into a price as `anchor * exp(q)`: 68% (p16 to p84), 95% (p025 to
  p975) and the median. Returns only: no price level of the file is used. No scaling by recent volatility, so the band
  is too narrow in a stormy phase and too wide in a quiet one.
- Lookbacks `all` (every row from 1974-12-31 on) and `10y` (the rows of the last 3,652 days). Neither is recommended.
- Horizons in trading days, `1d` and `5d`: they end at the same UTC time 1 or 5 trading days later. A trading day is a
  New York date (it turns at 18:00) from Monday to Friday without a full holiday closure, so a `1d` band made on a
  Friday lasts 72 hours. No 4-hour band: a daily close cannot say anything about it.
- The anchor is the feed's last closed M15 candle, and only while the market is open on a trading day (the one-hour
  daily break counts as open, the last hour before a weekend or holiday ends does not). After the early halt of a US
  holiday there is no band until 17:00 New York; from then on there is one when the evening session opens at 18:00, and
  none when a weekend or a full closure follows. No band on weekends and holidays: the file has no price of them.
- No look-ahead: a row dated D is used from D + 2 days 00:00 UTC on, and the file's newest row never (it may be an
  unfinished day).
- A lookback is unavailable with its reason, never made from a shorter window: `history_too_short` (the file does not
  span the 3,652 days), `too_few_separate` (fewer than 200 windows that share no day) or `too_few_samples` (fewer than
  1,000 returns). `separate` counts windows that share no day; it is not a number of independent samples, because large
  moves come in clusters.

**The daily file** (`data/xauusd_daily_spot.csv`). The owner exports it by hand from Investing.com (XAU/USD, daily,
the English CSV) and installs it with the import script; the server only reads it. It is a vendor's data and this
repository is public: the file is never committed (`.gitignore` covers `data/*`, `XAU_USD*.csv` and
`*xauusd_daily*.csv`; the import script refuses a place that git tracks or would offer to commit), and no row and no
price of it leaves the server: the answer, the record and the report hold dates, counts, shares and hashes of it. The
server reads it again when its size or time changes, no restart; a refused file never falls back to the one before it.
The loader takes it whole or refuses it with a code (docs/DEPLOY.md lists them); a missing weekday is not filled and
no return is removed for being large. Its age is counted from the last row a band uses: above 45 days `data.old` is
true and the page asks for a new export, above 100 days there is no band and no forward row (`file_expired`).

**Three records**, one of each per series (horizon and lookback), never pooled and never added to version 1's:

- **walk**: the registered walk on the daily rows themselves. At every k-th row the band is made from the rows up to it
  and settled at the close k rows later. One fixed calculation on exactly the registered file (its SHA-256 is a constant),
  worked out by `python -m backend.scripts.evaluate_volcone_daily` after the freeze, twice in two processes, and never
  repeated on a later export. Calendar-year block bootstrap (2,000 draws, seed 20261223); per band a verdict `ok` (the
  nominal share lies inside the 95% interval: no difference detected, not a confirmation), `narrow` (the interval lies
  below it) or `wide` (above it). The eight verdicts come from one price path, so they do not confirm each other.
- **transfer**: the same bands at the forward log's origins on the stored M15 candles of the server's feed, only windows
  that ended before the freeze. Exploratory, week blocks, never a verdict. It may be absent (`--no-transfer`).
- **forward**: the forward log (`data/volcone_daily.db`). Origins at 04:00 UTC (12:00 in Ulaanbaatar) of every trading
  day (`1d`) and of every fifth trading day counted from Monday 2025-12-15 (`5d`). One row per available lookback, at most
  60 s after the origin, once per feed, model version, key, horizon, lookback and origin; it keeps the anchor, the five
  prices, the counts and the daily file's SHA-256. Settled once by version 1's rule from version 1's candle store
  (`data/volcone_candles.db`, read only; its own fill closes the gaps, this service asks the source for nothing).
  Unscorable, counted and shown: `no_candles` (the anchor candle or the last quarter hour before the end is missing in a
  verified range) and `not_verified` (still not verified 30 days after the end, and only after 17,280 looks of one run of
  the server, a day of 5-second checks). The table refuses a late row, a change, a second settlement and a delete. One
  frozen evaluation per series at 300 scored rows (`1d`) or 150 (`5d`) from at least 52 UTC weeks (week blocks, same draws
  and words); before it counts only. Its verdict speaks about the logged period only: volatility comes in long phases, so
  a band that is right over decades often reads narrow or wide over one to three years.

The three files sit beside the journal, as version 1's do: `data/xauusd_daily_spot.csv` (the owner's),
`data/volcone_daily.db` (the only one the service writes, created with its first row) and
`data/volcone_daily_record.json` (the back-test script's; used only when `core.volcone_daily.check_record` accepts it for
the present key). There is no new setting. The daily backups copy the last two, not the CSV (docs/DEPLOY.md).

The thread (`volcone-daily`, started with the live feed; every 5 s):

1. asks the interlock for the key;
2. reads the daily file when it changed, and the newest closed candle of the feed's M15 frame;
3. only with a key: works out the bands when that candle, the file or the key changed;
4. only with a key, while the live feed runs and is `ok`: writes the rows of an origin that is due, reading the clock
   again just before the write;
5. only with a key, while the live feed runs: settles this key's due rows (at most 200 a check), and freezes an
   evaluation whose gate is met;
6. only with a key: reads the log's summary (after a change, else every 300 s) and the record file (when it changed).

A failure is logged at most every 300 s for each step (so a forward row that could not be written is never hidden behind
another step's failure) and stays in the service; the last good state is served, but a band never outlives its key or its
file. Without the thread (tests, the feed off) a request makes a check at most every 5 s and never writes. On shutdown the
stop is set first, each of the cones' threads gets 2 s, and the service is closed before version 1's, whose store it
reads. A thread that has not ended by then (its database held by another program) is left to end with the process, and
what it uses is not closed under it.

Answer (no parameter, both horizons in one; always 200, an error in the service included; every field is always there;
prices are the feed's own; dates "YYYY-MM-DD", hashes SHA-256 in hex; `VolConeDailyService.block` has the same list):

```
feed             {source, symbol, timeframe: "M15"}: the server's one feed
model_version    2
model            "volcone-daily"
calendar         core.sessions.CALENDAR_LABEL
status           "ready" | "stale": a band is served with these two only
                 "market_closed" | "warming_up" | "unavailable": no band
reason           null, or why it is stale or unavailable (the table below)
data             the daily file: {source: "investing.com", symbol: "XAU/USD", timeframe: "D1", reason, detail, sha256,
                 rows, used_rows, sunday_rows, first_date, last_date, first_year, age_days, old}
  reason, detail null with an accepted file; else no_file, unreadable (it is there but could never be opened) or
                 the loader's code; detail then names the line, never a price
  sha256 to first_year, age_days, old
                 null without an accepted file; first_year is the year of the first return; age_days null, and old
                 true, also when no row is old enough to be used
as_of, anchor    the band's start (the close time of the feed's M15 candle) and that close; null without a band
opens_at         when the market opens again; null unless status is "market_closed"
record_file      {available, reason, generated_at, data_sha256, data_last_date}: the file of walk and transfer; the
                 last three null without an accepted record
prereg           {file: "2026-12-23-volcone-v2-daily.md", sha256: the key or null, reason: null or one of the
                 interlock's four}
horizons         "1d", "5d", each:
  sessions       1 | 5 trading days
  end_time       null without a band
  next_origin    the next forward-log origin; null only with reason "failed" when the answer itself could not be made
  gate           {min_scored: 300 | 150, min_weeks: 52}
  models         "all", "10y", each:
    available, reason
    first_date, last_date, samples, separate
                 the rows used and what they hold, also when that is too few; null and 0 when the answer has no band
    points       sessions + 1 points {step, time, p025, p16, p50, p84, p975}, every price at step 0 equal to the
                 anchor; [] without a band
    end          the last point's five prices, or null
    record       {walk, transfer, forward}, served without a band too (on a weekend, say), never without a key; each
                 {available: false, reason} or {available: true, reason: null, block: "year" (walk) | "week", blocks,
                 rows, n, inside68, inside95, pending, unscorable, n_path, stayed68, stayed95, since, last,
                 by_year: {"2026": {n, inside68, inside95}, ...}, interval68, interval95 ([low, high] or null),
                 verdict68, verdict95 ("ok" | "narrow" | "wide" or null)}
      walk       always with its intervals and verdicts
      transfer   intervals only from 12 weeks on; verdicts always null
      forward    intervals and verdicts always null (counts only), and also {gate_met, evaluation, other_versions,
                 other_prereg} (rows of another model version or key, counted only there)
        evaluation  null until frozen, then {evaluated_at, last_as_of, n, weeks, inside68, inside95, pending,
                 unscorable, interval68, interval95, verdict68, verdict95, by_year}
```

The status and its reason, the first line that applies:

| `status` | `reason` | When |
| --- | --- | --- |
| `warming_up` | null | the first check has not ended |
| `unavailable` | `no_prereg`, `prereg_changed`, `code_changed`, `frozen_later` | the interlock gives no key |
| `unavailable` | `no_file` | there is no daily file |
| `unavailable` | `invalid_file` | the loader refuses it or it cannot be opened (`data.reason` says which) |
| `warming_up` / `unavailable` | null / `feed_down`, `no_candles` | the feed has never given a closed candle: it is starting / it is down, or runs without one |
| `market_closed` | null | the market is closed (a weekend or a full holiday closure, its last hour included; the early halt of a US holiday) |
| `unavailable` | `file_expired` | the last used row is more than 100 days old |
| `warming_up` / `unavailable` | null / `feed_late`, `feed_down`, `feed_not_running` | the market has opened and its first candle has not closed yet: the feed is `ok` or starting / it is not |
| `warming_up` | null | the bands are not worked out yet |
| `unavailable` | `invalid_file` | the file is accepted, but too short for any band (`data.reason` is null) |
| `stale` | `feed_late`, `feed_down`, `feed_not_running` | a band exists and the feed is not `ok` (`feed_not_running` also while it is starting); the last band is served |
| `stale` | `old_candle` | the feed is `ok`, but the band's candle closed 900 + 180 s ago or more, and not every quarter hour since is calendar-closed |
| `ready` | null | otherwise |

`failed` (with `unavailable`) stands for an error in this service, which is in the server's log.

The other reasons: a model without a band says `history_too_short`, `too_few_separate` or `too_few_samples` when the
other one has a band, else the answer's `reason`, or its `status` when that is null. `record_file` and `walk`: the
interlock's four, `no_record`, `invalid_record`, `other_model`, `other_file` (not made from the registered file) or
`other_prereg` (made under another key). `invalid_record` also stands for a file whose walk lacks a count or a time that
the page needs (`pending`, `unscorable`, `since`, `last` and the like): the page refuses an answer with a hole in it, and
a damaged record must not take the band away. `transfer`: the same, or `not_measured` and `other_feed`; a reason of its
own, `invalid_record` included, costs the walk nothing. `forward`: the interlock's four or `log_unavailable`. Before the first check has ended these reasons are null.

The server sends counts and intervals, never a coverage rate; the page works out the percentage.

### The card on the page («Хэлбэлзлийн хүрээ · Урт хугацаа», `section#volcone-daily`)

The last card of `.live-lower`: full width under version 1's panel on «Шууд самбар» (with version 3's card between them,
once there is one, and version 3's line at its end: below), with the «Туршилтын» badge. Its
subtitle comes from the answer: «Урт хугацаа (spot өдрийн, {first_year} оноос)», or «Урт хугацаа (spot өдрийн, сүүлийн 10
жил)» for the other history. Version 1's switch has an «Урт хугацаа» of its own (the feed's whole history), so this one
says «Бүх түүх».

- Two switches, both kept in this browser: «Хугацаа» (1 арилжааны өдөр / 5 арилжааны өдөр,
  `tradepilot.volconeDaily.horizon`) and «Түүх» (Бүх түүх / Сүүлийн 10 жил, `tradepilot.volconeDaily.lookback`). One
  answer holds all four, so a switch redraws and asks nothing. Without a key there is nothing to choose: they are hidden
  and the subtitle claims no choice. On both cards a switch's name and its buttons go to the next line together.
- The plot (`role="img"`, its label every day's ranges in words, the bars' own tooltips hidden from a screen reader so
  that nothing is said twice): one upright bar per trading day end, the 95% band faint with a line round it and the 68%
  band strong in one colour, the median a tick across, the anchor a dot at the start; the last bar has its five prices in
  words beside it («95% ↑ …», «68% ↑ …», «Төв …», «68% ↓ …», «95% ↓ …»). Nothing joins the bars: what the price does in
  between is not known. All four choices share one height scale (the widest band of the answer fills it), so a switch
  shows how much wider or narrower one band is than another.
- The table of edges: «Хүрээ», «Доод хязгаар», «Дээд хязгаар», rows 68% and 95%, each price with its distance from the
  anchor in percent. MT5's price may differ from the feed's, so the sentence under it says to compare in percent, from
  MT5's price at the anchor's time, never in dollars, and that the band was not tested on MT5's prices. Then «Төв
  (медиан) …: түүхэн өөрчлөлтүүдийн дунд утга, таамаг биш.», the source line (Investing.com, the first and last day used,
  the anchor with the feed's name and its time, the end) and «… түүхэн өөрчлөлт · давхцахгүй … үе (бие даасан гэсэн үг
  биш).»
- The record table: «Бүртгэл», «68% хүрээ», «95% хүрээ», one row per record: «Түүхэн шалгалт (spot өдрийн)» (walk), «{feed}
  дээр шалгасан (туршилтын, дүгнэлтгүй)» (transfer), «Шууд бүртгэл: хаалт дотор» and «Шууд бүртгэл: бүх хугацаанд дотор»
  (forward), and once it is frozen «Шууд бүртгэлийн дүгнэлт (…)». The walk, the transfer test and the frozen evaluation
  show «{hit} / {n} ({pct}%)»; under 20 rows «{hit} / {n} · цөөн тул хувь тооцоогүй» without interval or verdict. The
  running forward log shows counts only, never a rate. Where every row (or none) lies inside, words stand in place of an
  interval that would read 100% or 0% («бүх мөр дотор хаагдсан тул завсар гараагүй: баталгаа биш»). An end of an interval
  has one digit, and more (up to four) where one would round it onto the nominal share that it misses: «94.10–94.98%»
  beside «нарийн», never «94.1–95.0%»; the back-test's report does the same. A record that is not there is its reason in
  words, never 0, and a series whose scored rows all lack a candle says «бүх лаа нь бүтэн мөр алга», not that nothing was
  scored.
- Verdicts. Walk: «нэрлэсэн хувиас ялгаа илрээгүй» / «хүрээ нарийн гарсан» / «хүрээ өргөн гарсан», with «Дөрвөн цуваа нэг
  л үнийн түүхээс гарсан тул бие биеэ батлахгүй.» Frozen evaluation: the same three about the logged period only
  («бүртгэлийн хугацаанд …»), always with the sentences that a right band often reads narrow or wide over one to three
  years and that the forward log's four series come from one price path too. The transfer test has none.
- Lines under it: the walk's period and years; the transfer test's period; the forward log's start, its waiting and
  unscorable rows and the next origin (only for a history with a band); how many scored rows lack a candle and so are not
  in the count «бүх хугацаанд дотор»; before the gate «Шууд бүртгэлээс дүгнэлт хийхэд
  эрт: … / 300 үнэлэгдсэн, … / 52 долоо хоног.» (150 for 5 days; the server's numbers), or that the gate is met and the
  evaluation is on its way; rows of another version or pre-registration, not counted. The walk's counts by year sit in
  the fold «Түүхэн шалгалт жил бүрээр», newest first, under the sentence that one year's share is no conclusion.
- The fixed notes: «Хүрээ нь зорилт биш, дохио биш, зөвлөгөө биш.» with what 68% means (the changes in percent that lay
  inside, never old closes) and that the card's own record shows how many really did; that the
  band does not follow the present volatility (too narrow in a stormy phase, too wide in a quiet one) and is another model
  than the panel above it, with another record; «Энэ юу гэсэн үг вэ?» explains the terms, from the pre-registration and
  spot on, gives the day on which a band made on a Friday or a Saturday morning ends, and says that at least one of the
  eight verdicts reads narrow or wide in 21–39% of simulated histories in which every band is right.
- States, in words: the first check or the first candle after an opening («Хүрээг бэлдэж байна: …»); `market_closed` with
  «Нээгдэх: …»; the interlock's reasons (one sentence for `prereg_changed` and `code_changed`; with any of the four no
  number of the model is on the page, neither band nor record); no file, a file that is locked, refused or too short;
  `file_expired`; a feed without an anchor; `stale` («Ханшийн мэдээлэл хоцорсон: …», the last band's shapes dimmed, its
  words and prices never). An old file (`data.old`) adds «Өдрийн түүхийн файл …
  өдөр хуучин: дахин татаж оруулах цаг болсон.» On a weekend the record stays without a band. An unknown reason gets
  neutral words, not a failure. A failed request: the shared error line, or «Хуучирсан» over the last answer, dimmed in
  the same way, with «Дахин оролдох»; the time of the last good answer gets its date once the day has turned. A drawing
  that broke off is made again at the next look.
- Checks (`readDayCone`): the feed, the model and its version, the status with the fields that belong to it (a band with
  `ready` and `stale` only, never without the key), the daily file's facts, both horizons and both histories, the points
  (whole days apart, the five prices in order, step 0 at the anchor, `end` equal to the last point), every record's counts
  (in order, the years adding up) and block; a walk or a frozen evaluation whose verdict disagrees with its own interval,
  a transfer test whose interval is left out (it is a pair or null), a running forward log with an interval, or an
  evaluation below the gate is refused. A failed check is a failed request.
- Requests (`pollDayCone`): every 60 s and 5 s after each M15 close while «Шууд самбар» shows and the feed is known; at
  once when the feed is another one.

Tests: backend/tests/test_volcone_daily.py, test_volcone_daily_file.py, test_import_xauusd_daily.py,
test_volcone_daily_log.py, test_volcone_daily_prereg.py, test_volcone_daily_service.py, test_evaluate_volcone_daily.py,
test_volcone_daily_web.py, test_page_volcone_daily.py. Every price in them is invented.

## The cone that follows the present (`GET /api/vol-cone-now`, 2026-12-24)

«Одоогийн хэлбэлзэл»: the volatility cone's model version 3, one band for the close 1 trading day later. Version 2's
band is made from the moves of decades and does not know the present volatility (in 2026 its 1-day 68% band held 40.3%
of closes). Version 3 takes the shape of the band from the same daily file and its width from the feed's last 74 trading
days. It stands beside versions 1 and 2 and changes nothing of them: own thread, own files, own records, never counted
together. A view only: it never feeds C0, S1, E1, the journal, e-mails, notifications or the chart, it is not a target
and no place for a stop, and it says nothing about direction or about the way until then. Code:
`backend/app/core/volcone_now.py` (the maths, the conditions, the stop rule and the record check, pure),
`backend/app/volcone_now_prereg.py` (the interlock), `backend/app/volcone_now_service.py` (thread and answer),
`backend/scripts/evaluate_volcone_now.py` (the owner's one run, docs/DEPLOY.md "The cone that follows the present").

**The pre-registration.** `docs/prereg/2026-12-24-volcone-v3-now.md` and `.json` fix the claims, the model, the tests and
the reading rules. The freeze is the owner's (`2026-12-24-volcone-v3-now.sha256`; done on 2026-12-24, 16:56:16 UTC,
before any figure of the rule on a real price existed). Where that file is missing nothing of this model is computed or
shown: the script refuses, the server works out no size, no band and no row and opens no record, the answer says
`no_prereg`, and the page looks as it did before. With it the one registered walk decides whether the band is ever shown;
until its record is there the answer says `no_record` and the page still looks as before.

**The interlock** is version 2's ("The long-lookback cone" above: the same four reasons, the same key over the `.md` and
the `.json`), for this text and three pinned files: `core/volcone_now.py`, `core/volcone_daily.py` and
`core/volcone.py`, with the calendar of `core/sessions.py`. So an edit of version 2's module closes versions 2 and 3, an
edit of version 1's module or of the calendar too. Any change of a constant, the maths, a pinned file or the calendar
needs a new version, the next free number 4, and a new pre-registration.

**The model** (version 3; every constant is in the pre-registration):

- The size `s` of a day: the average absolute log move of the last 74 days, each older day weighing 0.94 of the next
  newer one (the newest 6.1%, the last 11 half). One function (`size`) for the file and for the feed.
- The shape: the percentiles 2.5, 16, 50, 84 and 97.5 of every daily move of the file divided by the size before it,
  from 1974-12-31 on; at least 1,000 of them. One lookback.
- The band: `price * exp(percentile * s)`, 68% (p16 to p84) and 95% (p025 to p975), from the feed's last closed M15
  candle to the same UTC time one trading day later. Trading days, market hours, the use of a row two days after its
  date and the 45 and 100 day limits of an old file are version 2's, imported.
- **T0** is the latest 04:00 UTC (12:00 in Ulaanbaatar) of a trading day at or before the band's start. Shape and size
  belong to T0 and hold until the next one; in between only the price the band starts from moves on. After a restart or
  a new export they are worked out again for the same T0 and come out the same size.
- Live, the size comes only from the feed: the average over its last 75 day prices at 04:00 UTC, out of version 1's
  candle store (read only). T0's own price is the close of the candle that closed at T0 and nothing else; an earlier
  trading day's is its last close after 03:00 up to 04:00 UTC, and a day without one is left out. The daily file's own
  size is never used live and never fills a hole.
- It follows, it does not foresee: a storm widens the band only afterwards, and after it the band stays too wide for
  some weeks.
- **R**, for one sentence on the page: the feed's size over the usual one of the file since 1975 (the median), brought
  to the feed's scale by the measured conversion `t`. One word: `small` below 2/3, `large` above 3/2, else `usual`. It
  is never part of the band.

There is no size, and so no band, with one of these reasons:

| `size.reason` | When |
| --- | --- |
| `not_verified` | the store's verified range does not hold the quarter hour before T0 yet; it is asked again |
| `no_candle` | the range holds it, and the source has no candle that closed at T0: no size until the next T0 |
| `too_few_days` | fewer than 75 day prices (`have` says how many) |
| `days_missing` | more than 3 trading days without a price between the oldest one and T0 |
| `implausible_move` | a log move above 0.25 between two day prices, or a price that is none |
| `no_movement` | all 75 prices are equal |

**The one run** (`python -m backend.scripts.evaluate_volcone_now`, after the freeze, on the registered bytes, worked out
twice in two processes; `data/volcone_now_record.json`):

- **walk** (test A): the rule at every row of the file, settled at the next row's close; 12,059 origins to the end of
  2025 are judged. PASS needs all four conditions, limits included:
  1. `average`: the 95% interval (calendar-year bootstrap, 2,000 draws, seed 20261224) of the share inside lies wholly
     in 64 to 72% for the 68% band and in 93 to 97% for the 95% band;
  2. `sizes`: in each third of the origins by size the 68% band held 58 to 78% and the 95% band at least 90%;
  3. `years`: in at least 75% of the years the 68% band held 58 to 78%;
  4. `rivals`: the band scores better, with the whole interval of the ratio below 1, than version 2's two bands and than
     itself with a size 60 days old.

  Else it is NOT PASSED, with the failed conditions named, and there is no second attempt with other numbers.
- **recent**: the 253 origins of 2026, printed beside the walk. They count for nothing, because that year had been seen.
- **transfer** (test A2): the live rule at the forward log's origins on the stored candles before the freeze (from
  2026-03-30 on). Exploratory, no verdict.
- **conversion** (test T): the median of the feed's size at 04:00 UTC of a trading day over the file's size at the
  row of the trading day before, from 100 pairs on.

The verdict of a record must be the one its own figures give (`core.volcone_now.check_record`), and version 2's
published counts must come out again inside the run; else nothing is written. A stored walk is never replaced by another
one, and the transfer test and the conversion, once measured under a key, do not change either.

**The forward log** (`data/volcone_now.db`) is version 2's `ForecastLog` in a file of its own: one row at 04:00 UTC of
every trading day, at most 60 s late, settled once from version 1's candle store. Rows are written only with an accepted
record that passed. Two rules take the band off the page for good, for this version and key and on every feed (version 2
has none: a band that claims to follow the present must go when it does not):

- the **stop rule**: each full block of 60 scored rows of one feed, in the order of their origins; 30 or fewer inside
  the 68% band, or 51 or fewer inside the 95% band;
- the **gate**: version 2's one evaluation per feed at 300 scored rows from at least 52 weeks, when it says `narrow` for
  either band. `wide` is printed only.

The rows go on after that. The state is worked out from the stored rows of every feed at each check, so nothing can be
switched on again; a log that is there but cannot be read gives no band (`log_unavailable`).

The service (`VolConeNowService`, thread `volcone-now`, every 5 s, started and stopped like version 2's) follows version
2's order and adds:

- without a key it works out nothing, not even the size; with a key but without an accepted record also nothing;
- shape and size are held per T0. A size that was refused is tried again only when the store's answer can have changed;
  one that is held is never worked out to another value;
- files beside the journal, no new setting: the daily file is version 2's (read by a reader of its own),
  `volcone_now.db` is the only one it writes, `volcone_now_record.json` is the script's. The daily backups copy the last
  two. It asks the source for nothing.

Answer (no parameter; always 200, an error in the service included; every field is always there; prices are the feed's
own; dates "YYYY-MM-DD"; `VolConeNowService.block` has the same list):

```
feed             {source, symbol, timeframe: "M15"}
model_version    3
model            "volcone-now"
calendar         core.sessions.CALENDAR_LABEL
status           "ready" | "stale": a band is served with these two only
                 "market_closed" | "warming_up" | "unavailable" | "not_passed" | "taken_off": no band
reason           null, or why (the table below)
data             the daily file, as in version 2's answer
as_of, anchor    the band's start (the close time of the feed's newest closed M15 candle) and that close
end_time         the same UTC time one trading day later; the three are null without a band
points           [] or two points {step: 0 | 1, time, p025, p16, p50, p84, p975}; at step 0 every price is the anchor
end              the last point's five prices, or null
samples          scaled moves behind the percentiles, 0 without a band
first_date, last_date
                 of the rows used; null without a band
broke            true when a feed's M15 close since T0 lies outside the 95% band drawn from T0's own price; null without
                 a band
opens_at         when the market opens again; null unless status is "market_closed"
next_origin      the next 04:00 UTC of a trading day; null before the first check
gate             {min_scored: 300, min_weeks: 52}
size             {available, reason, t0, next_t0, value (0.0123 is 1.23% a day), have, need: 75, ratio, word: "small" |
                 "usual" | "large"}, also with not_passed and taken_off; null without an accepted record, before the
                 first candle and when the candle store failed. ratio and word are null without a size, or when the
                 record has no conversion for this feed
verdict          null, or {passed, failed: [average | sizes | years | rivals]} of the accepted record
off              null, or why the band is gone for good (the earliest): {by: "stop" | "gate", at, n, inside68, inside95,
                 source, symbol}
warnings         {recent, transfer}: null | "narrow" | "wide". "narrow" when less than 58% lay inside the 68% band or
                 less than 90% inside the 95% band, "wide" when more than 78% lay inside the 68% band; both null without
                 an accepted record and once this feed's forward log has its evaluation
record_file      {available, reason, generated_at, data_sha256, data_last_date}
prereg           {file: "2026-12-24-volcone-v3-now.md", sha256: the key or null, reason: null or one of the interlock's
                 four}
record           {walk, recent, transfer, forward}, each {available: false, reason} or {available: true, reason: null,
                 ...}
  walk           n, inside68, inside95, n_path, stayed68, stayed95, since, last, interval68, interval95, blocks,
                 years {held, judged}, by_year {"1979": {n, inside68, inside95}, ...},
                 sizes {small | middle | large: {n, inside68, inside95}}, rivals {all | 10y | late: {n, ratio, interval}}
  recent         n, inside68, inside95, n_path, stayed68, stayed95, since, last
  transfer       as in version 2's answer (one series)
  forward        as in version 2's answer (one series)
```

The status and its reason, the first line that applies:

| `status` | `reason` | When |
| --- | --- | --- |
| `warming_up` | null | the first check has not ended |
| `unavailable` | `no_prereg`, `prereg_changed`, `code_changed`, `frozen_later` | the interlock gives no key |
| `unavailable` | `no_record`, `invalid_record`, `other_model`, `other_file`, `other_prereg` | there is no record of the one run, or it is not acceptable for this key |
| `not_passed` | null | the walk did not pass (`verdict.failed` names the conditions) |
| `unavailable` | `log_unavailable` | the forward log is there and cannot be read, so nobody knows whether the band was taken off |
| `taken_off` | null | the stop rule or a gate has taken the band off (`off`) |
| as version 2 | as version 2 | no or a refused daily file, a feed without a candle, a closed market, an expired file, the first candle after an opening |
| `unavailable` | `history_too_short`, or a reason of the size (above) | the file has fewer than 1,000 scaled moves; there is no size for T0 |
| `stale`, `ready` | as version 2 | a band exists |

`failed` (with `unavailable`) stands for an error in this service, which is in the server's log.

### The card and the line on the page («Хэлбэлзлийн хүрээ · Одоогийн хэлбэлзэл», `section#volcone-now`, `#volcone-now-line`)

The card stands directly before version 2's on «Шууд самбар», the line inside version 2's card, at its end. Version 2's
card keeps its place, its words and its 5-day band. Both are hidden while there is no answer yet, while the answer says
`no_prereg` or `no_record`, and while it is `warming_up` without a key: before the freeze and the one run the page shows
nothing new.

- `ready`, `stale`: the card. The size in words («Сүүлийн 74 арилжааны өдөрт … алт өдөрт дунджаар X% хөдөлсөн …») and,
  with a conversion, how it compares with the usual one since 1975; the picture with the two bands and version 2's 1-day
  95% band of the whole history as a thin dashed line (from the answer the page already holds for version 2, and only
  when it starts at the same time); the table of edges; how the band is made, when, and that it follows only afterwards.
- `broke`: a sentence that the price has left the 95% band of 12:00 since then, that the move is not in the width yet,
  and when the next size comes. That time is printed (here, under the band and for `no_candle`) only while it is still
  ahead: not for a feed that has been away since before it (`size.next_t0` is then not `next_origin`).
- `warnings`: one sentence above the band for 2026 and one for the feed, with the shares inside and the number of days,
  until the forward log is evaluated. A daily file older than 45 days gets its sentence there too.
- The record table: «Түүхэн шалгалт (1979–2025 он)», «2026 он (дүгнэлтэд ороогүй)», «{feed} дээр шалгасан (туршилтын,
  дүгнэлтгүй)» and the forward log, each with the closes inside, the windows that stayed inside all the way and the
  number of cases; a percentage only from 20 cases on, and for the running log none before its evaluation, which then
  gets a row of its own. Two folds: the walk by size and by year, and the help «Энэ юу гэсэн үг вэ?».
- Other reasons without a band: the card with words only, no number of the band. A size that is missing says why;
  when only the candle of T0 is missing (`no_candle`), also when the next one is worked out.
- `not_passed`, `taken_off`: the card is hidden and the line speaks: that the band was tried and which condition failed,
  or on which day it was taken off and with which counts; and the present size with R when it is known, a statement
  about past days and no band.
- A failed request without data shows the card with the page's error line and «Дахин оролдох», with data the usual
  «Хуучирсан» line (none while that data keeps both hidden). Every answer is shape-checked before anything is drawn.
- The fixed notes: «Зорилт биш, дохио биш, зөвлөгөө биш. SL, TP тавих түвшин ч биш.» Never red or green, no arrow, not
  on the chart, never in an e-mail.
- Requests: as version 2's card, every 60 s and 5 s after each M15 close while «Шууд самбар» shows and the feed is
  known.

Tests: backend/tests/test_volcone_now.py, test_volcone_now_prereg.py, test_volcone_now_service.py,
test_volcone_now_web.py, test_evaluate_volcone_now.py, test_page_volcone_now.py. Every price in them is invented.

## The forecast (`prediction` in `GET /api/state`)

A research forecast of the next four M15 closes, evaluated separately from the chart projection. It never
creates, changes, blocks or grades a signal, and it is not a signal itself.

```
available        bool   false: no model file, too few candles, or the feed is down
reason           null | "no_model" | "not_enough_candles" | "feed_down"
                 "no_model" also for a file that is broken, whose record cannot be true, or
                 that was fitted on another source or instrument than the feed's
                 null with available false: the forecast code itself failed, or the forecast
                 was out of range or contradicted itself (see the server log)
timeframe        "M15"  always: the forecast exists on the signal timeframe only
horizon_candles  4
made_at          close time of the candle the forecast was made on, or null
base_price       that candle's close, or null
points           one per future candle, oldest first; [] when not available
                 {time, close, low, high}
                 time: OPEN time of the future candle (the first one is the candle now forming)
                 close: the expected close
                 low, high: the band, the model's 10% and 90% quantile of that close
up_probability   the model's probability that the 4th close is above base_price, or null
direction        "up" | "down" | "flat" | null; "flat": the probability is within 0.03 of 0.5,
                 too close to a coin toss to call, or the line's 4th close is on the other
                 side of base_price than the probability says. So "up" always comes with a
                 line that ends above base_price, "down" with one that ends below.
skill            null without a model, else the measured record (also sent while not available):
  scope          "open_market": only forecasts made while the broker's market is probably
                 open (core/pricecheck.probably_closed) are in this record
  train_rows     the smallest number of rows a scored forecast's model was fitted on; never
                 less than half of what the shown model is fitted on
  samples        forecasts scored (> 0)
  from, to       the evaluated period (times the first and last scored forecast were made)
  hit_rate       share of non-flat calls whose direction was right at the 4th close; 0 when
                 there were no calls
  calls          how many non-flat calls that is (can be 0: then nothing was measured about
                 the direction word, see "When the record holds no call" below)
  calls_up, calls_down   the calls per side; they add up to calls
  hit_rate_baseline      what the best constant call would have scored on the same calls;
                 0 when there were no calls
  hit_rate_baseline_call "up" | "down": which constant call that is ("always up" / "always down");
                 means nothing when there were no calls
  mae            mean absolute error of the 4th close, price units
  baseline_mae   the same for "the price stays where it is"
  coverage       share of 4th closes inside the band (built to be near 0.8)
  better_than_baseline   bool, decided by the rule in core/forecast.judge
trained_at       when the model was fitted, or null
```

The tick does not carry the forecast. The feed increments its version when
a new forecast is made. The live chart uses the range-cone projection for
all supported intervals. The separate M15 research output is not converted and not drawn.

What the model is (`backend/app/core/forecast.py`, pure, numpy only):

- 28 features from closed M15 candles: the rule's score and its five
  conditions, the H1 score the filter uses, RSI, MACD histogram, distance of
  the close from EMA20 / 50 / 200 in ATR units, ATR as a share of price,
  returns over 1, 4, 16 and 96 candles, the candle's body and wicks, volume
  against its own last day, the H4 and D1 trend built from the same candles,
  hour of day and day of week, and whether the broker's market is probably
  closed. There is no news data in the project, so none is used.
- Ridge regression on standardised features for the move to each of the four
  closes, in ATR units. A logistic model on the same features for
  `up_probability`. The band is the 10% and 90% quantile of the errors on
  rows held back from the fit. All of it is stored as plain numbers.
- The ridge strength is chosen from 0.01, 0.1, 1, 10, 100, 1000 by the error
  on the held-back rows.
- `direction` comes from `up_probability`; the line comes from the
  regression. The two are fitted separately and can disagree. When they do,
  no call is made: the word is "flat" (`core/forecast.call`). The record
  counts calls the same way.

What it is not: advice, a signal, or a promise. The record is measured
walk-forward: fit on the past, forecast the next 1000 candles, fit again,
with a gap of four candles so that no training target reaches into what is
scored.

The record that is shown is as near to the record of the shown model as a
test on unseen candles can be, in the hours the owner can trade. Two kinds
of forecasts are left out of `skill`:

- those made while the broker's market is probably closed. The source trades
  through the weekend, when moves are small; counted in, they made the error
  look about a fifth smaller than it is in trading hours.
- those made by an early fit that saw less than half of the rows the final
  model is fitted on (`COMPARABLE_TRAIN`). Such a fit behaves unlike the
  final model (it called a direction far more often), so its hit rate is not
  the shown model's. One half was fixed before the run: the scored fits are
  within a factor of two of the shown one, and the newer half of the history
  is left to score them on.

Both left-out parts are still measured and written to the file's
`evaluation` (`closed_market`: the same fits in closed hours;
`all_forecasts`: every fit, every hour, as the record was counted before).
They are for the record and are not sent to the page.

It is still the record of other fits, not of the shown weights. Every fit
chooses its own ridge strength, the final one too. Two fits of a comparable
size with different strengths can differ in how often they leave the flat
zone. So the record cannot say how often the shown model says "up" or
"down". The training script counts that on the final model itself, on the
candles it was fitted on (`core/forecast.own_calls`), and prints it. That
is a count, not a record: the model has seen those candles.

When the record holds no call (`calls` 0): the scored fits never said "up"
or "down" in the scored hours. There is then no hit rate (`hit_rate` and
`hit_rate_baseline` are 0 and mean nothing), and `better_than_baseline` is
false. If the shown model still says "up" or "down" on some candle, that
word has no measured record at all, good or bad.

`better_than_baseline` is judged on the shown record and is true only when
all of this holds: at least
300 calls, an error at the 4th close below the baseline's with the lower 95%
bound of the gain above zero, and a hit rate whose lower 95% bound is above
0.5. Overlapping forecasts are counted as a quarter as many tries. When it is
false the page must say in plain words that the forecast has no measured edge.

Training (`python -m backend.scripts.train_forecast`): downloads the
source's whole M15 history in pages (public `GET /fapi/v1/klines`, 0.5 s
between pages; a 418 or 429 stops it and nothing is written), runs the
evaluation, fits on everything and writes `data/forecast_model.json`
(`TRADEPILOT_FORECAST_MODEL_PATH`). The web app reads the file at start-up
only: restart it after training. The model does not retrain itself; train
again from time to time.

A file is not used ("no_model", with a warning in the server log, and the
app starts all the same) when:

- it cannot be read as UTF-8 JSON, or is broken in any other way;
- it is of another model version, has other features, has a band whose low
  side lies above its high side, has no real time of training, or lacks its
  `skill` record or any key of it (a file written before the keys above were
  added must be trained again);
- its record cannot be true: a share outside 0..1, `calls` above `samples`
  or not the sum of the two sides, no samples, a negative error, `from`
  after `to` or outside real time, another `scope`; or it contradicts
  itself: `better_than_baseline` true with an error not below the
  baseline's, fewer than 300 calls, a hit rate not above 0.5 or one whose
  lower 95% bound (`core/forecast.hit_rate_floor` of the calls and the hits
  they imply) is not above 0.5, or a hit rate given although `calls` is 0;
- its record cannot be this model's: the model does not say how many rows
  it was fitted on (`model.rows`), more forecasts were scored than that, or
  `train_rows` is under half of it or above it;
- it does not name the source and instrument it was fitted on, or they are
  not the feed's (`source.name`, `source.symbol`): after a change of
  `TRADEPILOT_PRICE_SOURCE` the model must be trained again.

A forecast itself is dropped (nothing is drawn for that candle) when a
number is not finite, the probability is outside 0..1, a point is outside
its own band or more than 20 ATR from the base price, the points are not on
the next four candles, or the direction contradicts the line.

Result of the run on 2026-11-22 (Binance XAUUSDT, 33,255 candles from
2025-12-11, no holes). Shown record: 10,212 open-market forecasts from
2026-06-18 to 2026-11-20. 16 of the 29 fits saw at least 16,996 rows; the
newest of them had only weekend candles left to forecast, so 15 made the
scored forecasts. Error at 60 minutes 8.055 against 8.051 for the baseline
(lower bound of the gain -0.009), band coverage 80.6%, and not one
direction call. `better_than_baseline` is false: the expected close is no
closer to the real one than "the price stays where it is", and there is no
hit rate at all.

Why no call, checked on 2026-11-23 by a second count that does not use the
scoring code (fit by fit, word by word with `core/forecast.call`): in these
10,212 forecasts the probability stayed between 0.494 and 0.517. It never
left the flat zone (0.47 to 0.53), so the count is right and it is not the
rule "flat when the word and the line disagree" that removed the calls: no
forecast got that far. The cause is the ridge strength. With the wider grid
15 of the 16 fits chose 10, 100 or 1000, and such a strength shrinks the
probability model to nearly one constant number. The 16th chose 1.0 and
made the 3 calls of the closed hours below.

The shown model chose otherwise: its strength came out as 1.0. The choice
jumps between 1 and 1000 from fit to fit because it decides almost nothing:
in each of these fits, and in the final one, the held-back error of the
strengths from 1 to 1000 differs by less than 0.3%, and the best of them is
within 0.1% of the error of forecasting no move at all. With 1.0 the shown
model does say "up" or "down" now and then: on 545 of the 32,052 candles it
was fitted on (131 up, 414 down; 304 of them in open-market hours), and on
16 of the newest 1,500. No such call was scored, because the fits that were
scored made none. So the direction word of the shown model has no measured
record, and the page must not let it look tested.

For the record: the same fits in closed hours, 4,840 forecasts, error 2.108
against 2.106, 3 calls ("down", all three wrong); all 29 fits in all hours,
28,052 forecasts, error 7.464 against 7.453, 52.2% right on 3,556 calls
(3,549 of them "up"), where "always up" on the same calls scores 52.2% too.
The final model is fitted on 32,052 rows with strength 1.0.

Limits: the features are computed on the whole history in the evaluation and
on the feed's 1500 candles live (measured difference at the 4th close: 0.001
on average); the prices are the source's, not the broker's; the open-market
hours are the rule of thumb of `probably_closed`, not the broker's calendar;
the band is one width for all hours; a model needs
about 1210 closed candles before it can forecast; weekend candles of the
source are forecast like any other.

### Archived M15 chart design

The following notes describe the earlier M15 overlay. The current live
chart uses the path documented under Chart price ranges above.

- A purple dashed line joins the last confirmed close to the next four expected
  closes. Two faint lines mark the interval bounds. A preview below the chart
  lists the four closing times and prices. The label «Таамаг» appears where
  it fits inside the plot and clears the price labels. Other intervals offer
  a shortcut to the M15 forecast.
- The forecast takes no part in the price scale (`autoscaleInfoProvider`
  answers null for every forecast series). The candles alone decide what
  price range is in view, so no forecast can squeeze them. A band that
  reaches beyond the visible range is cut off there.
- The M15 time scale reserves the last confirmed close and four future
  closing times. API points identify candles by their opens. The plotted
  closes and the preview both use the open plus 15 minutes, aligning the
  final point with the one-hour cone.
- Drawn only when all of this holds: the chart shows M15, `available` is
  true, the block has its `skill` record and the contract's shape, the feed is
  not down, the server is not lost, no candle on screen has missed its close,
  and `made_at` is the close of the newest closed candle on screen. One
  function decides this on every tick, every snapshot, every candle load and
  every change of timeframe; when the answer is no, the line is removed at
  once. So when a candle closes the old line goes with that tick and the new
  one comes with the next snapshot. "A candle missed its close" stays true
  until a reload of the candles has succeeded, not merely started, so the
  line does not come and go while a reload is slow or failing.
- The contract's shape, checked by the page as well as by the server:
  `horizon_candles` 4 and exactly four points on the next four candles; each
  band around its close; no point further from `base_price` than 20% of it;
  `up_probability` between 0 and 1; "up" only with a probability above 0.5
  and a line that ends above `base_price`, "down" the other way round. The
  record: counts that are whole and not negative, `calls` not above
  `samples` and the sum of its two sides, shares between 0 and 1, errors not
  negative, `from` <= `to` in real time, `scope` "open_market", and no
  `better_than_baseline` that its own numbers do not carry (the page asks
  for the same as the server: at least 300 calls, an error below the
  baseline's, and a hit rate whose lower 95% bound is above 0.5). Anything else is
  "could not be computed": no line, and nothing of that record is printed.
- The words are under the chart and in the chart's legend entry: direction
  (өсөх / буурах / тодорхойгүй), the probability, the expected close in 60
  minutes with its band, then the measured record. The record says which
  hours it was measured in (the hours the broker's market is taken to be
  open, a rule of thumb), how many calls there were per side, the hit rate,
  and beside it what the best constant call ("always up" or "always down")
  would have scored on the same calls. That, not 50%, is what the hit rate
  is to be compared with. Then the error against "the price stays where it
  is", shown with enough decimals to tell the two apart, and the band
  coverage. When the record holds no call the page says that nothing was
  measured about the direction word; and when the shown model then says
  "up" or "down" all the same, a warning says that this word was never
  tested. When `better_than_baseline` is false the line is drawn dimmer and
  a warning note says that in testing the forecast was no better than
  assuming the price stays where it is. When nothing is drawn the reason is
  stated in the panel. Other intervals use the separate chart estimates.
  The forecast returns when the feed recovers (the
  server brings the same forecast back if the candle has not closed).
  Always: that it is an experimental estimate, not a signal and not advice.
- Nothing of the forecast goes into the signal card, the browser
  notification, the sound or the tab title.

## Signal outcomes (`GET /api/outcomes`)

One journal file, one feed at a time: every signal row, every kept M1 candle,
every M1 window and every query belongs to the feed the server runs (source +
source symbol + signal timeframe, `journal.Feed`). A change of source never
scores an old signal with another source's candles, and the same id may exist
once per feed. Schema 2 (2026-11-24) put the feed into the keys. A schema-1
file (`data/signals.db` before that day) is migrated the first time the
server opens it: a backup copy first (`signals.db.v1-backup-<UTC time>`,
SQLite's backup API, beside the file), then ONE transaction that rebuilds the
three tables with the feed in their keys; signal rows keep the source, symbol
and timeframe they already named and get the current feed where they had
none; a kept M1 candle of another source keeps that source with an unknown
symbol, so it is never used for this feed; M1 windows get the current feed.
A failure rolls everything back. Opening the file again changes nothing (no
second backup); a file of a newer schema is refused. Schema 4 (Phase 8,
2026-12-03) adds `grade`, `grade_reason`, `digest_id`, `graded_at` the same
way: a backup first (`signals.db.v3-backup-<UTC time>`), one transaction
(columns added, the rows already there set to grade B `before_phase8`,
`grades.started_at` written once into `meta`), idempotent.

Feed separation is tested (2026-12-04) for every part of the key (source, symbol, timeframe,
and all at once): two feeds that keep M1 candles with the SAME timestamps and different prices
both keep theirs, and each settles only its own signal (and its own E1 outcome) with them, also
when worked out again from the file alone; a failed M1 window of one feed neither delays the
other feed's request nor is cleared by its success. The signal timeframe itself is M15 only
(`TRADEPILOT_SIGNAL_TIMEFRAME`, refused at start-up otherwise): the simulator works on 900-second
candles; the chart's timeframe is a separate view.

Every SENT signal (past the H1, duplicate, stale-feed and market-hours
filters) gets one row in the signal journal, `data/signals.db`
(`TRADEPILOT_JOURNAL_PATH`, SQLite from the standard library, written by
`backend/app/journal.py` on its own thread). The id is
`r<rules_version>-<side>-<signal_time>` (the same as
`compare_rules.signal_id`); a row is inserted once and never rewritten by the
startup replay or a later cycle, so the history survives a restart without
duplicates. The replay after a start begins without the signal sent before its
first candle, so it can call "sent" a candle the running feed had blocked as
`DUPLICATE`; a `replay` row is therefore written only when no recorded row of
the same rules version and side was still valid at its time (the same test
as the duplicate filter, on what was really recorded). `origin`: `live` (decided while the server ran and announced),
`late` (decided while the server ran, already expired, not announced) or
`replay` (found by the history replay after a start; it may or may not have
been announced by an earlier run: one that was keeps that run's `live` row,
unless that run could not write its journal).

`origin=announced` keeps the `live` rows only: the signals this server
announced on the page, by browser notification and by email, that is the
signals the owner really received. `late` is NOT announced late: the feed
decided it after its validity had run out and announced nothing
(`live.py`, `_apply`). `origin=all` (the API's default) counts every row. The
body says which: `"origin": "announced" | "all"` and `"origins": ["live"]` or
`["live", "late", "replay"]`. The page's «Дохионы үр дүн» starts on «Зөвхөн
зарласан» (announced) and can switch to «Бүх гарал»; each row shows its origin as a
small badge («Зарласан», «Хоцорсон», «Дахин тооцсон»), and the note under the
counts names the origins they include. The chart's marker groups (leg ids)
still read `origin=all`: every sent signal is drawn.

`stats_by_origin` (2026-12-04) counts the rows of each origin apart: `live`, `late` and `replay`,
each over the period + side rows of that origin and in the same shape as `stats`, WHATEVER
`origin` says (the same three blocks for `announced` and `all`). So «Зарласан» (`live`) and
«Дахин тооцсон» (`replay`) are shown side by side and never as one blended win rate.
`stats_by_origin.live` equals `stats` of `origin=announced`; with `origin=all` the three blocks
add up to `stats`, count by count (a row with no origin at all, which no current code writes,
would be in `stats` and in no block).

`stats_by_origin_side` (2026-12-16, the owner's request: how many BUY and how many SELL won and
lost) splits each of those three blocks by side: `{"live": {"BUY": {...}, "SELL": {...}}, ...}`,
each in the shape of `stats`; BUY + SELL add up to the origin's block, count by count. With a side
filter the other side counts 0. Each card of «Дохионы түүх» shows its origin's lines «BUY 55
дохио: ашигтай 20 · алдагдалтай 32 · бусад 3 (нээлттэй 2, орохыг хүлээж буй 1) · win rate 38.5%
(n = 52)» and the same for SELL: the parts add up to the total, the rate carries its n (the filter's
sides only; «тэнцсэн N» when there are any; «SELL: дохио алга» for a side with no rows). Still never
one blended win rate across origins. An answer without the field (an older server): no side lines; a
field of another shape, or one whose BUY + SELL do not add up to the origin's counts: «BUY / SELL
задаргааг серверийн хариунаас уншиж чадсангүй ...» under the cards.

The outcome is a simulation on the feed's M15 candles (`core/simulate.py`,
label "simulation" / «Симуляц»), worked out again on each newly closed M15
candle while it can still change:

- entry only when the price touched the entry zone while the signal was
  valid (candles opening in `[signal_time, expires_at)`); a zone that was
  not touched in time is `no_entry`, even when the price reaches TP later;
- SL / TP are the signal's distances applied to the fill price;
- when one M15 candle holds two competing events (the fill and a level, or
  SL and TP), its M1 candles are read: only that 15-minute window, one small
  request (weight 1), at most 3 per closed candle, 1 s apart, kept in the
  database; a failed window waits 5 minutes before the next try (doubling,
  up to 6 h); after HTTP 418 / 429 no M1 request for the time asked (15 min
  when none is named). Without M1 candles the outcome is `uncertain`
  («Тодорхойгүй») with `uncertain_reason` `no_fine_data`, tried again later.
  Never "SL first";
- a time exit after 96 candles (24 h) at that candle's close;
- net R = (move from fill to exit - cost) / SL distance, cost =
  `TRADEPILOT_OUTCOME_COST_USD` (default 0.30 USD round trip, an estimate,
  «тооцоолсон зардал», until MOT Capital's real spread and commission are
  known); |net R| <= 0.05 is `breakeven`. When the setting is changed, every
  number in the answer is at the new cost: a row worked out at another cost is
  re-priced from its gross R (net R, and so win / loss / breakeven, and
  `costs`; the fill and the exit do not depend on the cost), at once in the
  answer and in the file on the journal's next update, also for rows older
  than the candles in memory.

503 `{"detail": {"code": "journal_unavailable"}}` with `Retry-After: 10` when
the journal file cannot be read (for example held by another program:
"database is locked").

States: `pending_entry`, `no_entry`, `open`, `win`, `loss`, `breakeven`,
`uncertain`. A row older than the candles in memory (about 15 days) is not
worked out again.

Separately, each row keeps the OLD reference touch (`core/filters.outcome`:
which of the feed's SL / TP levels, measured from the reference entry, the
price touched first, SL first when one candle touched both). The page shows it
as «Жишиг түвшний хүрэлт»; it is never counted in the statistics or any P&L.

```
{
  "label": "simulation",
  "cost": {"usd": 0.30, "label": "тооцоолсон зардал"},
  "period": {"name": "today" | "7d" | "30d" | "all", "start": int | null, "end": int | null,
             "utc_offset_hours": 8},          # today = the display day (UTC + offset); [start, end)
  "side": "BUY" | "SELL" | "all",
  "origin": "announced" | "all", "origins": ["live"] | ["live", "late", "replay"],
  "feed": {"source": "binance", "symbol": "XAUUSDT", "timeframe": "M15"},
  "stats": {"total", "pending_entry", "no_entry", "open", "win", "loss", "breakeven", "uncertain",
            "n_closed",                        # win + loss + breakeven: the measured closed trades
            "win_rate": float | null,          # win / n_closed
            "avg_net_r": float | null,         # over the same n_closed trades
            "no_entry_share": float | null},   # no_entry / (total - pending_entry)
  "stats_by_origin": {"live": {...as "stats"...}, "late": {...}, "replay": {...}},
                                               # period + side rows of each origin, whatever "origin" says
  "stats_by_origin_side": {"live": {"BUY": {...as "stats"...}, "SELL": {...}}, "late": {...}, "replay": {...}},
                                               # each origin's block split by side (2026-12-16)
  "rows_total": int,                           # every row of the filter (= stats.total), whatever the page
  "next_before": "<signal_time>:<id>" | null,  # the cursor for the next (older) page; null: no more rows
  "rows": [                                    # newest first (signal_time, then id, descending); all of them,
                                               # or the `limit` rows just older than `before`
    {"id": "r1-BUY-1795521600", "rules_version": 1, "side": "BUY", "signal_time": int,
     "candle_time": int, "decided_at": float, "origin": "live" | "late" | "replay", "source": "binance",
     "source_symbol": "XAUUSDT",               # the row's instrument (added 2026-12-04; = feed.symbol)
     "entry", "zone_low", "zone_high", "expires_at", "sl", "tp", "sl_distance", "tp_distance",
     "atr", "score", "h1_score",
     "leg_id": "1795515300-" | null,           # swing.leg_ids_as_sent at the signal time: group markers by it
     "swing": {"f1": bool | null, "f2": bool | null, "experimental": true},
     "outcome": {"state", "fill_price", "fill_time", "stop_loss", "take_profit", "exit_price",
                 "exit_time", "exit_reason": "tp" | "sl" | "time" | null, "gross_r", "net_r",
                 "costs", "resolved_by": "M15" | "M1" | null, "uncertain_reason", "uncertain_time",
                 "updated_at"},
     "email": {"status": "sent" | "failed" | "pending" | "not_configured" | null, "reason", "at"},
     "grade": "A" | "B" | "C", "grade_reason": str, "digest_id": str | null,
     "graded_at": float | null,                # the grade fixed at the decision (Phase 8); never changed
     "reference": {"label": "reference", "kind": "tp" | "sl" | null, "time": int | null,
                   "counted_in_pnl": false},
     "realistic": null | {"react120" | "hours" | "react120_hours": null | {...12 fields...}}}
                                               # the row's extra measures (2026-12-21), see "More realistic conditions"
  ],
  "reference_label": "Жишиг түвшний хүрэлт",
  "shadow": {"e1": {                           # observed only, never announced (see "Shadow E1" below)
    "label": "E1", "announced": false, "note": str,
    "started_at": float | null,                # the observation start, written once; null before the tracker ran
    "tp_atr": 3.0, "sl_atr": 1.5,
    "stats": {...the same fields as "stats"...},                   # E1's simulated outcomes
    "main_stats_same_signals": {...the same fields as "stats"...}, # the live rule on exactly those signals
    "prereg": {"name": "2026-12-21-e1-decision", "gate": 101,   # the E1 decision rule (2026-12-21): all time,
      "closed": int,       # or null for a feed other than the rule's (binance XAUUSDT M15)    # both sides, counts only
      "excluded": {"other_rules", "sl_mismatch", "tp_mismatch", "entry_cut", "late_decided": int},  # or null (another feed)
      "state": "draft" | "frozen" | "changed",
      "evaluated": null | {"state": "evaluated", "passed": bool, "cut": float} | {"state": "running", "passed": null, "cut": null}}
  }},
  "realistic": {...}                           # the extra measures (2026-12-21), see "More realistic conditions"
}
```

The counts add up per filter: BUY + SELL = all, and today within 7d within
30d within all, and `stats_by_origin` adds up to `stats` of `origin=all`; a walk over every page
covers each row once with the same counts on every page (tested). The page shows the win rate
always with `n_closed` next to it.

### Pages of rows (`limit`, `before`; 2026-12-04)

The rows can be read a page at a time; the counts never depend on the page.

- `limit` (1 to 200): at most that many rows. Without `limit` every row comes, as before (the
  existing callers are unchanged).
- Order: newest first, `signal_time` descending, then `id` descending (a BUY and a SELL can share
  a signal time).
- `before=<signal_time>:<id>`: a keyset cursor, the `next_before` of the previous page; the page
  holds the rows strictly older than that row in this order. A row written between two requests
  never makes a duplicate or a gap (a newer row only appears on a new first page). A cursor
  naming no existing row still works (it is a position, not a lookup). 400 `{"detail": {"code":
  "bad_cursor"}}` for anything that is not digits, a colon and an id of letters, digits, `_`,
  `.`, `-` (the value is never repeated in the answer).
- `next_before`: the cursor of the page's last row when older rows remain, else null (always null
  without `limit`).
- `rows_total`: every row of the filter (period, side, origin), whatever the page; equal to
  `stats.total`. `stats`, `stats_by_origin`, `shadow` and `realistic` always cover every row of the filter, so
  each page carries the same numbers. The page shows «1–50 / нийт N» and «Цааш».

### Shadow E1 (observed, never announced)

After the two pre-registered rule searches of 2026-11-24 / 25 (33 distinct
configurations, none passed; docs/reports/2026-11-24-signal-research.md,
docs/reports/2026-11-25-market-data-research.md) the owner approved
watching the best candidate, E1, on NEW data only: the same signals with
TP 3.0 x ATR instead of 2.0 x ATR, the same SL (1.5 x ATR). `core/shadow.py`
makes E1's input from a sent signal (only the TP distance changes); the
journal simulates it with `core/simulate.py` exactly like the main outcome
(the same entry zone and validity, the same stop, the same cost, the same M1
settlement of a candle that holds two events, `uncertain` instead of "SL
first") and keeps it in the table `shadow_outcomes` (schema 3; a schema-2
file is backed up to `<name>.v2-backup-<time>` and migrated in one
transaction, idempotent).

- Counted: only announced signals (`origin` `live`) with `decided_at` at or
  after `started_at`. `late` and `replay` rows never count. `started_at` is
  written into the journal's `meta` table the first time the tracker runs
  and is never moved (a restart keeps it), so no earlier signal is
  back-filled. The `meta` key carries no feed: a second feed in the same
  file reads the first feed's start (display only; counting stays per feed,
  and a feed's live rows are always decided after its own tracker started;
  tested 2026-12-04). The E1 outcomes themselves are kept per feed (two feeds
  with the same id and the same M1 timestamps each get their own, tested).
- The block follows the request's `period` and `side`, but always counts
  announced signals only, whatever `origin` says. A counted signal whose E1
  outcome is not worked out yet is `pending_entry` in `stats`.
- `main_stats_same_signals` is the live rule's outcome on exactly the same
  signals. From schema 5 on, a `live` row decided more than 60 s after its
  close fills only from its decision in the main outcome ("Late fill" under
  "Signal quality"), while its E1 outcome keeps the next-open fill (E1 is
  tracked exactly as before). For those signals the two outcomes follow
  different fill rules, so the block also carries `late_fill_rows` (how many
  of its signals have such a late fill: diagnostics `entry_from` set) and
  `same_fill` `{rows, stats, main_stats_same_signals}`: E1 and the live rule
  on the other signals only, like for like. `stats` and
  `main_stats_same_signals` still count every signal E1 counts (E1's sample
  is unchanged). `/api/stats` has no shadow block.
- E1 never creates, changes or blocks a signal: no card, no notification,
  no email, no chart marker (tested). The page shows it as a small block
  «Ажиглалт: E1 (TP 3.0 ATR) · зарлагдахгүй» on «Судалгаа» (2026-12-04), from its own
  request (`period=all&side=all&origin=announced&limit=1&realistic=false`; the scope is said on the
  card: «Бүх хугацаа · зөвхөн зарласан дохио»), with «интервал тооцоогүй · n = X» and
  the note that nothing is concluded before more than 100 closed trades.
- The decision rule (2026-12-21; docs/prereg/2026-12-21-e1-decision.md, .json, and the
  owner's .sha256, frozen 2026-12-21 13:00:02 UTC; `core/e1rule.py`, pinned by its LF SHA-256).
  E1's block carries `prereg` (`journal.e1_block`): over all of E1's counted rows, all time and
  both sides whatever `period` and `side` say, the kept-out rows by reason (`other_rules`,
  `sl_mismatch`, `tp_mismatch`, `entry_cut` = a selective-mode entry deadline for C0
  (`Journal.entry_cut_ids`), `late_decided` = decided more than 60 s after the close; counted
  apart, never pooled), `closed` = the closed E1 trades of the remaining on-time sample against
  `gate` 101, and `state` / `evaluated` from `backend/app/e1_prereg.status` (`draft` without a
  .sha256, `frozen` when the hashes and the code match, `changed` otherwise; `evaluated` from the
  one-run guard `2026-12-21-e1-decision.evaluated`; cached on the files' stat, never raises).
  Only the rule's feed is counted (`e1_prereg.RULE_FEED`, binance XAUUSDT M15; pre-registration
  section 3: rows of another feed never enter): for a journal bound to another feed `closed` and
  `excluded` are null and the page shows no rule line. A counted row the rule cannot read
  (`core.e1rule.BadRow`, e.g. a closed E1 outcome whose exit reason is not tp, sl or time) leaves
  `prereg` out of the block with a warning in the log; the rest of the answer is unchanged.
  Counts only: the server never evaluates, freezes or writes anything for E1. The one
  evaluation is `backend/scripts/evaluate_e1.py`, run once offline by the owner after the gate
  (UTC-day bootstrap, seed 20261221; PASS only if the lower bounds of E1's mean net R and of
  E1 − C0 on the same signals are above 0 at $0.30). The rule was fixed after the data were seen
  (its section 11: on-time sample 86 closed pairs, E1 −0.047, E1 − C0 0.000 [−0.323, +0.306],
  14 UTC days; a PASS is out of reach on the data seen), so it is a stopping rule, not a blind
  test, and NOT PASSED means "no edge shown", never "E1 is worse". The page adds one line after
  «Одоогоор … / 100 хаагдсан …» (app.js `shadowPreregLine`, `shadow-note`): draft «Шалгах дүрэм:
  эзэмшигч хараахан баталгаажуулаагүй (төсөл).»; frozen «Урьдчилан бүртгэсэн шалгалт: X / 101
  хаагдсан (зөвхөн цагтаа шийдсэн дохио; …)», with a title on why late rows are left out, or
  «… — хэмжээнд хүрсэн. …» from 101; both frozen lines end with the frozen document's own caveat
  in fixed words (no count typed in), in the text and not only in the title: «Дүрмийг өгөгдлийн
  ихэнхийг харсны дараа тогтоосон: сохор шалгалт биш, харсан өгөгдлөөр ТЭНЦЭХ боломжгүй
  (docs/prereg/2026-12-21-e1-decision.md, 11-р хэсэг).»; evaluated leads with «Урьдчилан бүртгэсэн
  шалгалт хийгдсэн (нэг удаа; өгөгдлийн ихэнхийг харсны дараа тогтоосон дүрмээр): » then ТЭНЦСЭН /
  ТЭНЦЭЭГҮЙ, pointing to the «e1-decision» report; changed and running each in words; a wrong
  shape or `closed` null (another feed) gives no line. The old counter
  (all counted rows, `SHADOW_ENOUGH = 100`) and its strings stay, so two labelled counters show.
  The server reads the release's docs/prereg, so the page shows a new state only after that
  commit is deployed and the server restarted.

### The extra measures (`GET /api/outcomes/record`, 2026-12-21)

The cards' win rate and mean net R had nothing to judge them by (audit research/3, signals/5, research/10).
This companion route gives four measures beside the cards' own counts, for the same `period` and `side` filter as
`/api/outcomes`, at the same cost (`TRADEPILOT_OUTCOME_COST_USD`) and display day, for each origin apart (`live`,
`late`, `replay`: always all three, whatever the page's origin filter) and inside each origin for BUY and SELL apart;
never one blended figure. It is a route of its own, not new fields of `/api/outcomes`: that answer is polled by five
jobs, and the bootstraps would run on each poll. `/api/outcomes` and `/api/stats` carry none of its keys
(`break_even`, `mean_net_r`, `runs`, `one_at_a_time`, `method`; tested), and nothing stored changes meaning: no old
number is replaced. The maths is pure, `backend/app/core/outcome_record.py`; the body is `journal.record_body`.

- Closed row: state `win`, `loss` or `breakeven` and a finite `net_r` (priced at the answer's cost, as the cards).
  A closed-state row without a finite net R is left out of these measures; its block's `n_closed` then differs from
  `stats.n_closed`, and the page refuses that block (an error, never a number).
- Break-even win rate (`break_even`, rule `net_r_v1`): with n closed rows, w wins, l losses and e breakevens (as
  graded: |net R| <= 0.05), W the mean net R of the wins, L the mean of -net R of the losses (`avg_loss_r`, positive),
  B the mean net R of the breakevens (0 without any) and b = e / n: p* = ((1 - b) L - b B) / (W + L), which is
  L / (W + L) without breakevens. Since mean net R = (W + L)(w / n - p*), the win rate is above p* exactly when the
  mean net R is above 0. `position` is `above` or `below` beyond 1e-12, else `equal`. No p* (null, with `reason`)
  when nothing closed (`no_closed`), without a win (`no_win`) or without a loss (`no_loss`). Sums with `math.fsum`.
- Mean net R with a 95% interval (`mean_net_r`, method `utc_day_block_bootstrap`): the closed rows grouped by the
  UTC day of their `signal_time`; 10,000 resamples of whole days (one draw `default_rng(20261210).integers(0, days,
  (10000, days))`), percentiles at (1 - 0.95) / 2 x 100 and its complement. This is the C0 path of S1's frozen
  evaluation (`quality.day_cluster_bootstrap`, "Signal quality" below), bit for bit on the same points (tested; the
  journal's priced net R agrees with `quality.net_r_at` to about 1e-15), with constants of its own. `lo` and `hi`
  come only from `MIN_DAYS` = 10 distinct UTC days with a closed row: below that `reason` is `too_few_days` (the
  mean, n and days are still given), without a closed row `no_closed`. Approximate: with 10 to 20 days a percentile
  bootstrap tends to be too narrow, and days are not independent (regimes, runs across midnight). Not a
  pre-registered test: many intervals are shown (origins x sides x periods), so one of them can exclude 0 by chance.
- Runs (`runs`, rule `known_at_decision_v1`): a run key per row, worked out over the feed's whole journal (every
  origin, time and rules version) from the rows known when the row was decided (`decided_at`, else `signal_time`).
  Its predecessor is the row of the same rules version with the largest (`signal_time`, `id`) below its own among
  those; it continues that run when the side is the same and its signal time is at most the predecessor's
  `expires_at` plus one more validity (the duplicate filter's run test, `filters._decide`; a same-side row before
  the expiry continues it too), else it starts a run of its own. Rows sharing one `decided_at` (a replay batch) see
  each other. A row's key never changes later (the journal is insert-only), so it never depends on the filter. The
  stored `run` column is the filter's process-local counter (the card chip and the e-mail's «Дараалсан N дахь»),
  not used here; it can differ after a restart. `runs` counts the distinct keys among the block's closed rows,
  `largest` the most closed rows sharing one (null without runs). A run can span origins (22 of 66 did on
  2026-12-21); each origin's block counts its own rows only.
- One position at a time (`one_at_a_time`, rule `journal_outcomes_v1`): the block's rows (one origin, the period,
  the side filter) in (`signal_time`, `id`) order with the journal's own outcomes (the cards' trades, the late-fill
  rule included; no reaction time, and not the chart's 5/5 positions). A row is taken when the slot is free at its
  signal time (a row exactly at the release is taken, as in `serial_positions`), else `skipped`; while a taken row
  still holds the slot every later row is `not_judged`, so taken + skipped + not_judged = the block's total. The
  slot is free from: for a tp / sl exit, the close of the exit's M15 candle; for a time exit, its exit time (already
  a close); for any other exit reason with an exit time, the close of its M15 candle; for `no_entry`, `expires_at`;
  for `uncertain`, `serial_positions.uncertain_release` on the archived M15 candles (`position_candles`, read only
  when the filter holds an uncertain row; never earlier than the truth under the 24 h stop). It is held
  (`held_by`) by an open or pending row, an uncertain one the candles do not yet prove free, a closed row without its
  exit time, and any other state. Only exits before a row's signal time decide whether it is taken; a position
  opened before the period's start is not considered. The taken rows get their own `stats` and interval.

```
{
  "label": "simulation",
  "cost": {"usd": 0.30, "label": "тооцоолсон зардал"},
  "period": {"name": "today" | "7d" | "30d" | "all", "start": int | null, "end": int | null,
             "utc_offset_hours": 8},           # as in /api/outcomes
  "side": "BUY" | "SELL" | "all",
  "feed": {"source": "binance", "symbol": "XAUUSDT", "timeframe": "M15"},
  "computed_at": int,                          # the feed's clock
  "method": {"interval": "utc_day_block_bootstrap", "confidence": 0.95, "resamples": 10000, "seed": 20261210,
             "min_days": 10, "run_rule": "known_at_decision_v1", "one_at_a_time_rule": "journal_outcomes_v1",
             "break_even_rule": "net_r_v1"},
  "by_origin": {"live" | "late" | "replay": {  # always all three; a row without an origin is in none
    "stats": {...as "stats"...},               # = stats_by_origin[origin] of /api/outcomes with the same filter
    "break_even": {"n_closed", "win", "loss", "breakeven", "avg_win_r", "avg_loss_r", "avg_breakeven_r",
                   "win_rate", "break_even_win_rate": float | null,
                   "position": "above" | "below" | "equal" | null,
                   "reason": null | "no_closed" | "no_win" | "no_loss"},
    "mean_net_r": Interval,
    "runs": {"runs": int, "closed": int, "largest": int | null},
    "one_at_a_time": {"taken": int, "skipped": int, "not_judged": int,
                      "held_by": {"id": str, "state": str, "signal_time": int} | null,
                      "stats": {...as "stats"...},   # the taken rows
                      "mean_net_r": Interval},       # over the taken closed rows
    "by_side": {"BUY" | "SELL": {"stats", "break_even", "mean_net_r", "runs"}}
                                               # stats = stats_by_origin_side[origin][side]; with a side filter
                                               # the other side has no rows
  }}
}
Interval = {"mean": float | null, "lo": float | null, "hi": float | null, "n": int, "days": int,
            "reason": null | "no_closed" | "too_few_days"}
```

`stats` and `by_side[side].stats` equal the cards' counts of `/api/outcomes` with the same filter, bit for bit
(tested for every period and side). Strict JSON: no NaN, a missing number is null. Example (the journal as of
2026-12-21 07:30 UTC, period `all`, cost 0.30; rounded here, full floats on the wire): `live` 100 closed, 45 wins and
55 losses (W +1.3085 R, L 1.0223 R), p* 0.4386 against a win rate of 0.45, `above`; mean net R +0.0266, 95% interval
-0.3649 … +0.4520 over 14 UTC days; 27 runs, the longest 10; one at a time 37 taken, 64 skipped, 1 not judged (the
pending row after the open SELL `r1-SELL-1797836400` that holds the slot), 36 of them closed, mean +0.0148 (-0.357 …
+0.437). Its BUY side: p* 0.4392, `below`, mean -0.0423 over 8 days (`too_few_days`); SELL: p* 0.4382, `above`, mean
+0.0688 (-0.452 … +0.673, 11 days). `replay`: 391 closed, p* 0.4411 `above`, mean +0.0329 (-0.183 … +0.240, 21 days),
57 runs (longest 37). Every live interval given holds 0.

Cost: each request reads the feed's whole journal and runs up to 12 bootstraps (3 origins with their sides and the
taken rows); the page asks only while «Дохионы түүх» shows, once a minute and at once for another period or side. The
page shows it as «Нэмэлт хэмжүүр» right under the cards, and since 2026-12-23 its `by_origin.live.one_at_a_time` as
the first figure of the panel «Дохионы үр дүн», «Нэг удаад нэг позиц авбал» ("The page's layout and panels").

### More realistic conditions (`realistic` in `GET /api/outcomes`, 2026-12-21)

Every stored outcome assumes that the limit order works from the second its signal candle closed (from the decision
for a row decided more than 60 s late, "Late fill" under "Signal quality") and that a trade can fill, exit and count
toward the 24 h time exit on the feed's candles while gold is closed at the broker. Two extra measures, and both
together, drop those assumptions on the same signals and the same candles (`backend/app/core/realistic.py`, pure;
audit signals/4 and signals/2). They are additional and labelled, shown beside the stored outcome and never in its
place: the stored outcomes, E1, S1, the chart positions and every existing figure keep their meaning and their timing.
Never announced; E1 gets no measure.

- `react120` («2 минутын дараа захиалсан бол»): the order works only from ceil(A + 120 s), A = `decided_at` for a
  `live` or `late` row (when finite and above 0), else `signal_time` (a replay row: as if announced at the close),
  never before `signal_time`; in effect from the first whole M1 minute at or after it. Everything else is `simulate`
  with that `entry_from` (the entry window, the fill, the levels from the fill, the M1 settlement, the 96-candle time
  exit, deadline = min(`entry_until`, `expires_at`); a start at or after the deadline is `no_entry`). Without the M1
  candles of the candle the order starts in the result is `uncertain`, never a guessed fill. With the live decision
  latency (median about 5 s) the start is about the close + 3 min; a replay row's is the close + 2 min. 120 s is owner
  question 1's default, fixed before any measured result was seen; any change of a rule or constant bumps
  `MEASURE_VERSION` (1), and the stored measures are worked out again.
- `hours` («Брокерын цагаар тооцвол»): broker-hours settlement on `core.sessions.calendar_closed` ("Market hours"
  below; for every row, also those before `market_hours.calendar_since`), the order starting where the stored
  outcome's does (`late_fill_from`), so the hours are the only difference. A closed M15 candle neither fills nor
  exits the trade and does not count toward the 96 candles (`closed_candles_held` counts it while a trade is open); a
  missing closed candle is skipped, a missing open one makes the result `uncertain` `missing_candles`. A candle that
  opens beyond the stop or the target exits at its open (a loss can exceed 1 R, a gain the target); a touch exits at
  the level; one candle with two events is settled on M1 or left `uncertain`, never "SL first". The time exit is at
  the close of the 96th open candle counted from the entry candle. The validity is never extended: closed window
  candles are lost to the order, a window whose remaining candles are all closed is `no_entry`, and a window over by
  now with an open candle missing is `uncertain` `missing_candles` at that candle. On a calendar that is never closed
  the result equals `simulate` (tested on 400 seeded cases).
- `react120_hours` («Хоёуланг нь тооцвол»): both together.
- Net R, win / loss / breakeven and re-pricing at another cost as for the stored outcome (`simulate.reprice` from
  gross R).

Stored once, by the tracker: the 120 s measure needs M1 candles a request cannot fetch, and working all of them out on
each request would cost about 1 s of CPU on every `/api/outcomes` poll. Two tables, created in `Journal._conn()` after
the migration only when `sqlite_master` lacks them (a file that has them gets no write): no schema bump,
`user_version` stays 6, and an older build ignores them.

- `realistic_outcomes`, one row per feed, signal id and measure: `version`, `entry_from` (the order start used; null
  for `hours` from the close), the outcome columns of the main outcome, `closed_candles_held` (null for `react120`),
  `cost_usd` and `outcome_at`.
- `realistic_fine_candles`: the measures' own M1 candles.

The tracker works them out only when switched on (`Tracker(realistic=True)`, which `main.create_app` passes; off by
default), last in each update, after main, E1 and the S1 freeze, on the archived M15 candles (`position_candles`)
closed by then: every live, late and replay row from the first archived candle on, live first, then late, then
replay, each newest first (they get the M1 budget first). A measure is worked out again while none of the current
version is stored, while it is pending or open, and while it is uncertain for a reason more data can settle (as the
main outcome); it is written only when it is new or differs, all writes of one update in one transaction. A failing
measure is logged and never costs the update. Its M1 candles: main's `fine_candles` (read only) when they hold the
whole window, else the measures' own, else one request of their own, at most 3 per update
(`REALISTIC_FINE_PER_UPDATE`), never while main's or their own M1 requests are paused or unsupported, spaced 1 s
after the latest request of either; a failed window waits 5 minutes before the next try (doubling, up to 6 h; kept in
memory, at most 10,000 windows), and a refusal (HTTP 418 / 429) also pauses every request of the measures (never
main's) for the time asked (15 min when none is named, at most 1 h). They never
write `fine_candles`, `fine_windows` or main's M1 state, so no main or E1 outcome, no `outcome_at` (which S1's
freeze reads, addendum 1 A3) and no chart position moves because of them (tested with twin journals, request by
request). Main's own spacing does not count the measures' requests (its code is unchanged), so a main request can
follow one of theirs by less than 1 s, only across updates. The back-fill of the 120 s measures needs one M1 window
for nearly every row (about 408 requests on 2026-12-21, about 34 h of server uptime at 3 per update); until then most
of their rows are unpaired, and the page says so. S1, E1, the chart positions, `/api/stats` and `/api/state` never
read these tables (`/api/stats` asks `outcomes()` without the block).

The block (`realistic`, after `shadow`) counts every row of the period and side filter, whatever `origin` and the
page say, each origin apart, never pooled, with no interval:

- A row older than the first archived candle (`candles_from`) is `no_candles`; else a row decided late but worked out
  before the late-fill fix is `pre_fix_late_fill` (9 rows on 2026-12-21; they stay in every existing figure); every
  other row is kept (`rows`).
- `main`: the kept rows' stored outcomes at the answer's cost. Per measure its `stats` (a measure not worked out yet,
  or of another version, counts as `pending_entry`) and `paired`: the rows where both the stored outcome and the
  measure are settled (win, loss, breakeven or no_entry), with both sides' counts over exactly those rows (so their
  `n_closed` can differ), and every other row under the first reason that fits: `main_uncertain`, `main_unsettled`
  (pending or open), `measure_uncertain`, `measure_unsettled` (missing, another version, pending or open).
- Per origin: `rows` = `main.total` = each measure's `stats.total`; `paired.rows` + the unpaired counts = `rows`;
  `paired.main.total` = `paired.measure.total` = `paired.rows`; `rows` + `no_candles` + `pre_fix_late_fill` =
  `stats_by_origin[origin].total`.
- `available` is false without archived candles (`candles_from` null); `by_origin` is still complete.

```
"realistic": {
  "label": "simulation", "announced": false, "measure_version": 1,
  "note": "additional measures beside the stored outcome (fill from the close); never replace it, never announced; each origin apart; descriptive, not a test",
  "available": bool, "reaction_seconds": 120,
  "calendar": str,                             # sessions.CALENDAR_LABEL
  "candles_from": int | null,                  # the first archived M15 candle (position_candles)
  "measures": ["react120", "hours", "react120_hours"],
  "by_origin": {"live" | "late" | "replay": {
    "rows": int, "excluded": {"no_candles": int, "pre_fix_late_fill": int},
    "main": {...as "stats"...},                # the kept rows' stored outcomes
    "react120" | "hours" | "react120_hours": {
      "stats": {...as "stats"...},             # the measure on the kept rows
      "paired": {"rows": int, "main": {...as "stats"...}, "measure": {...as "stats"...},
                 "unpaired": {"main_uncertain": int, "main_unsettled": int, "measure_uncertain": int,
                              "measure_unsettled": int}}}}}
}
```

Per row, `rows[i].realistic` is null when no measure of the current version is stored, else `{measure: null |
{...}}` (null: that measure not worked out yet, or of another version), each with 12 fields priced at the answer's
cost: `state`, `entry_from`, `fill_price`, `fill_time`, `exit_price`, `exit_time`, `exit_reason`, `net_r`,
`resolved_by`, `uncertain_reason`, `uncertain_time`, `closed_candles_held`. They add about 0.85 KB per row (no
compression; the whole journal without `limit` is about 1 MB). `realistic=false` (default `true`) leaves out both the
top-level block and every row's own, and changes no other figure: only «Дохионы түүх» (its first page and «Цааш») asks
with them; the page's other jobs on this route (the markers' 7-day legs, which ask without a limit, «Сүүлийн дохио»,
«Өнөөдөр» and «Ажиглалт: E1») pass `realistic=false` (app.js `NO_REALISTIC`). An older server ignores the parameter.

On a copy of the journal (2026-12-21, cost 0.30): `hours` leaves the 89 paired live rows unchanged; on 318 paired
replay rows mean net R goes from +0.025 to +0.032 R (two replay time exits, held through 196 closed candles, end at
the TP on Monday 2026-12-14 00:00 UTC instead). `react120` on its first day: 3 paired live rows (+0.53 to -0.25 R) and 86 `measure_uncertain`
waiting for their M1 candles.

On the page: the block «Илүү бодит нөхцөлөөр тооцвол» with the tag «Симуляц · нэмэлт хэмжүүр» on «Дохионы түүх», under
the help of the cards and above the rows (`section#out-real-box`, cards in `#out-real`, help `#out-real-help`), drawn
from the same answer as the cards, so its loading, error and stale states are theirs; hidden for a server without the
key. «Зөвхөн зарласан» shows `live` only; «Бүх гарал» shows live and replay, and late when it has a row (kept or
excluded). Each card (`data-real-origin`) names its origin and «{rows} дохио», then per measure one line
(`data-measure`, the measure's name in words) «{name}: ижил {n} дохион дээр дундаж цэвэр R {stored} → {measured} · win
rate {p} → {p} (n = {a} → {b} хаагдсан) · оролтгүй дууссан {x} → {y}» («{name}: харьцуулах дохио хараахан алга» with no
paired row), under it «Харьцуулалтад ороогүй {u}: …» with the
non-zero reasons («тодорхойгүй», «хараахан тооцоогүй», «хаалтын мөчийн тооцоо тодорхойгүй», «хаалтын мөчийн тооцоо
дуусаагүй»), and «Тооцоонд ороогүй: лаа хадгалагдаагүй {a} · хоцорсон дүүргэлтийн засвараас өмнөх {b} · хадгалсан лаа
эхэлсэн: {time}» (a count only when it is not 0, the archive's start only with rows before it); an origin without rows «Энэ шүүлтүүрт тооцох дохио алга.». Without
archived candles «Нэмэлт хэмжүүрийн тооцоо хараахан алга: журналд хадгалсан 15 минутын лаа алга.»; a block that does
not add up (any invariant above, a missing measure, a reaction other than 120 s) «Нэмэлт хэмжүүрийн тооцоог
серверийн хариунаас уншиж чадсангүй: хэлбэр нь таарахгүй байна.». The row dialog, after «Эх үүсвэр» and only when the
answer sends `realistic`, lists «Нэмэлт хэмжүүр: {name}» with its state, fill or exit, net R, why it is uncertain
(at the order-start candle «Захиалга ажиллаж эхэлсэн минутаас хойших 1 минутын лаа хараахан алга. Дараа дахин
шалгана.» or «1 минутын лаа 15 минутыг бүрэн хамраагүй. Дараа дахин шалгана.»), «зах зээл хаалттай үед {h} цаг {m}
минут хүлээсэн» (a part that is 0 left out) and «захиалга ажиллаж эхэлсэн минут {time}» (the minute the order really starts:
ceil(`entry_from` / 60) x 60); a measure not worked out «Хараахан тооцоогүй.», and a row with none «Тооцоогүй: энэ
дохионы 15 минутын лаа хадгалагдаагүй эсвэл хараахан тооцоогүй.». Six help items say what each condition means, that
the prices are the source's (it trades at weekends too) and the calendar CME's (MOT Capital's own not confirmed), and
that the block changes nothing above, no signal, notification, «Дохионы чанар» (S1) or «Ажиглалт: E1»; no 95%
interval.

Offline check: `python -m backend.scripts.measure_realistic --db data/signals.db [--cost 0.30] [--feed SRC:SYM:TF]
[--out FILE.md]` copies the journal through a read-only connection into a temporary folder
(`evaluate_s1.copy_journal`; nothing is written into data/), works the stored rule out again at the close and the
three measures from the archived candles and the stored M1 candles only (no network), at the close of the last
archived candle, and prints per origin how many kept rows' recomputed outcome equals the stored one, how many settled
stored measures differ from the recompute, and the paired table (`journal.realistic_body` over the recompute, all
time, both sides: the block above when the stored measures are the ones worked out here). `--out` is written whole
or not at all. Exit 2 for a missing file, several feeds without `--feed` or no row of the feed; 1 when `--out` cannot
be written. On the 2026-12-21 copy: 0 at-close differences on the 413 kept, settled rows, and 0 differing settled
measures.

## Signal quality (`GET /api/quality`, S1 observed, never announced; 2026-12-10)

An owner-approved experiment: the shadow variant S1 «Swing-ийн эхний дохио» beside the live rule
C0, point-in-time diagnostics for every C0 signal, a frozen pre-registration
(`docs/prereg/2026-12-10-s1-swing-first.md`, the same as data in `.json`, its hashes in `.sha256`)
and one forward evaluation. Code: `backend/app/core/quality.py` (pure), `backend/app/journal.py`
(schema 5, `quality_body`), the route in `backend/app/main.py`, the news context in
`backend/app/live.py`. Nothing here changes how C0 signals are generated, filtered, announced or
journaled, and E1 ("Shadow E1" above) is tracked exactly as before.

S1 (definition A, frozen; the full rule text is the pre-registration's section 3):

- The anchor of a C0 row with signal time t (the close of its signal candle): for a BUY the last
  M15 swing low, for a SELL the last M15 swing high (`core/structure.find_swings`, k = 2, on the
  closed candles of the frame handed to the journal that closed by t). A swing counts from its
  `confirmed_at` (the pivot candle's open + 3 x 900); one confirmed by the signal candle itself
  (`confirmed_at = t`) counts. `since` = the anchor's `confirmed_at`.
- `rep_index` = 1 + the journal rows of the same feed, rules version and side, of any origin
  (live, late, replay), with `since <= signal_time < t`, counted inside the SQLite transaction
  that inserts the row, and only when the row is newly inserted (a replay row dropped by the
  duplicate test is never written and never counted; earlier rows of the same batch count).
- `s1` = 1 for `rep_index` 1, 0 for 2 or more, and NULL when the row cannot be judged, with the
  first reason that applies: `no_anchor`; `hole` (a candle missing between two candles before
  the pivot and the signal candle); `no_decided_at`; `span` (`decided_at - since >= 86,400 s`,
  strict: the journal may not hold every row since the anchor, e.g. a replay row written long
  after its time); `journal_gap` (a batch of this feed with a signal time inside the span was
  lost in this process: `record()` raised, or a step of the same tracker update failed before
  the batch was written, such as the first update's start keys or the migration it runs on a
  fresh process). The journal also stores `error` when the frame's swings cannot be read at
  all (not one of the pre-registered five; s1 is NULL there too). An ineligible row is never
  0, so «Алгассан» holds only judged rows.
- S1 = "the first signal after the swing is confirmed". Signals between the pivot candle and its
  confirmation belong to the previous anchor. The chart's "same swing" marker groups use
  `leg_id` (definition C), which is not the same thing.
- S1 has no levels of its own: an S1 trade is the C0 row's own simulated trade (the same entry
  zone, TP, SL, validity, M1 settlement and cost). S1 only selects rows.
- Descriptive only, never used to choose rows: definition B (the last confirmed pivot of either
  kind, `any_pivot_since` and its rep index) and definition C (the rep index of the existing
  `leg_id`).

Never announced: S1 makes no card, no browser notification, no email, no chart marker and no tab
title. `/api/state`, `/api/stats`, `/api/outcomes` and the alerts never carry an S1 mark (tested);
only this route reads it.

Diagnostics (journal schema 5, table `signal_diagnostics`, one row per signal row, written once
in the same transaction as the signal row and never rewritten; `diagnostics.started_at` and
`selection.S1.started_at` (with `selection.S1.feed`) are written once into `meta` by the tracker
at the server's first run with schema 5, never by the migration). The values come from closed candles that closed by the
signal's own close: the swing anchor and its rep indices, whether the swing's candles touch the
broker's assumed closed hours (`core.sessions`), the M15 structure, the nearest bullish and
bearish zones (distance in ATR, untouched / tested, `known_at`), the New York hour and session
of the signal candle's open (asia 18-02, london 02-07, ny_am 07-12, ny_pm 12-17, break 17-18),
the ATR regime against the median ATR14 of the last 960 closed candles (low < 0.8 <= normal <=
1.25 < high), the H1 structure (the journal's existing swing view) and the news context below.
`context_complete` is false with a reason (`frame_too_short` with fewer than 1,300 closed candles
before the signal, `no_atr`, `context_error`); that never changes S1's eligibility. Once per
server run, the journal rows of this feed inside the frame that have no diagnostics row get a
back-filled one (`backfilled` = 1, the rep indices counted the same way): they were decided
before the start and never enter the forward sample.

The news context is handed over by the live feed with each sent row (`live.py`
`_news_context`), from the calendar windows known at the decision, never later:

- `news_window`: `in_window`, `clear` or `unknown`; `news_event_ids`: the events of the windows
  hit (a list), `[]` when clear, null when unknown; `news_mode`: `off`, `shadow` or `enforce`
  (null when not known); `news_calendar`: `ok`, `unavailable`, `off` or null.
- A `live` or `late` row is checked as the news filter checks it: its candle's close against
  the windows known at that close, and a `live` row also the moment it was decided (a late
  dispatch) against the windows known then. `news_calendar` is the calendar's state at the
  decision: `ok` when it was ready and covered the close, `unavailable` otherwise, `off` without
  a calendar (`TRADEPILOT_CALENDAR_PROVIDER=off`, or no news filter). Without a window the row
  is `clear` only when the calendar was `ok`, else `unknown`. The news filter's mode does not
  matter for the window: in mode `off` a ready calendar still describes it.
- A `replay` row is `unknown` unless a window recorded by its close contains it: the news
  filter's audit log, or a calendar revision observed by then. Its mode and calendar state are
  known only from the audit log (else null). A revision observed after a decision never counts.
- The context is descriptive only: an error in it gives `unknown` and costs no signal (tested).

Late fill (an accounting fix of the main outcome, from schema 5 on): a `live` or `late` row
decided more than 60 s after its close (`LATE_FILL_TOLERANCE`) is simulated with `entry_from` =
its `decided_at`: entry-window candles must also open at or after it (the M1 minutes before it
are skipped), and `entry_from` at or after `expires_at` gives `no_entry`. Its value is kept in
the diagnostics row. Rows written before keep their stored outcome (counted in
`excluded.pre_fix_late_fill`); the E1 shadow outcomes are computed exactly as before.

Samples (never blended):

- The experiment covers one feed and C0 rules version 1 (the pre-registration's section 5). The
  feed is written once into `meta` `selection.S1.feed` (JSON: source, source_symbol, timeframe,
  rules_version) together with `selection.S1.started_at`. Rows of another rules version are
  never in a sample (`excluded.other_rules`). When the journal's feed is not the stored one (a
  source switch), none of its rows is in a sample (`excluded.other_feed`), nothing is ever
  frozen for it, and `experiment.feed_matches` is false; the stored evaluation, if any, is the
  experiment's own.
- `forward` (primary, the only one tested): origin `live` AND `decided_at >=
  selection.S1.started_at` AND `s1` not null AND not back-filled AND not filled before the
  late-fill fix (and of the experiment's feed and rules version). C0 = the sample, S1 = its rows
  with `s1 = 1`, «Алгассан» (`skipped`) = its rows with `s1 = 0`.
- `pre_start` (descriptive, «Эхлэхээс өмнөх амьд дохио (тайлбар, баталгаа биш)»): the other
  `live` rows that have a diagnostics row, a known `s1` and no pre-fix late fill: decided before
  the start, or back-filled (a back-filled row is never forward, whatever its `decided_at`).
  While `started_at` is null (the tracker never ran with schema 5) every such live row is here.
  null when there are none.
- `late` and `replay` rows never enter either. Each row lands in one place only, checked in
  this order: `other_feed`, `other_rules`, `late`, `replay`, live rows without a diagnostics row
  (`no_diag`), the ineligible live rows (`index_incomplete`, s1 NULL; also counted by reason in
  `ineligible_by_reason`, where a NULL reason is `unknown`), the live rows whose outcome
  predates the late-fill fix (`pre_fix_late_fill`), then `forward` or `pre_start`. A legacy row
  without an origin is counted nowhere.

Accounting (the stored columns stay as they are): outcome classes `tp` (exit_reason tp), `sl`
(exit_reason sl), `expired` (exit_reason time), `no_entry`, `open` (open or pending_entry) and
`ambiguous` (state uncertain, «Дараалал тодорхойгүй»). closed = tp + sl + expired; the win rate
is tp / closed and always comes as `num` / `den`; net R at cost c = gross R - c / sl_distance with
sl_distance = |fill price - stop loss| (the formula of `simulate.reprice`), at $0.30 (primary) and
$0.60 (stress) whatever `TRADEPILOT_OUTCOME_COST_USD` says. ambiguous, open and no_entry never
enter R or the win rate. `max_drawdown_r` is the largest fall of the cumulative net R in exit-time
order. Two "per opportunity" figures with different denominators:

- Stats `r_per_opportunity` (descriptive, per C0 signal): the sum of the variant's closed net R
  divided by `opportunities`, the number of every C0 row of the sample (no_entry, open and
  ambiguous rows included).
- Evaluation `s1_per_opportunity` (pre-registered, per closed C0 trade): the sum of S1 net R
  divided by the number of closed C0 rows (section 9 of the pre-registration).

They agree when nearly every C0 row closes, and drift apart as no_entry rows grow (the late fill
makes more of them), so they are never compared with each other.

Days: `days` is the window's elapsed length in whole days (from the start, or the period's
start if later, to now or the period's end; for `pre_start`, from its first row to the start),
and `per_day` divides the row counts by the exact elapsed length, like the history study's
"per calendar day" figure. It is null for a window shorter than one day (always for `today`):
no daily rate from less than a day. Downtime counts as elapsed time.

The evaluation (`forward.evaluation`) is null until the forward sample first holds 100 closed S1
trades. Then the server computes it once (`core.quality.evaluate`, cost $0.30, UTC-day cluster
bootstrap of signal_time, 10,000 resamples, seed 20261210, percentile 95% intervals for C0, S1,
S1 per C0 opportunity and the paired difference S1 - C0, plus the same at $0.60), writes it into
`meta` `selection.S1.evaluation` and never recomputes it (no optional stopping); the answer
returns that frozen JSON. `passed` = the lower bound of S1 > 0 AND the lower bound of S1 - C0 > 0
at $0.30. A pass is evidence in this sample only: S1 stays shadow until the owner decides.
`tp_first.rate` (tp / (tp + sl) of forward S1) is null until tp + sl reaches 100. `prereg.sha256`
is the hash on the line naming the `.md` file in `docs/prereg/2026-12-10-s1-swing-first.sha256`,
read once per server process at start-up (null when the file or the line is missing, or the file
is not text; UTF-8 with or without a BOM and UTF-16 with a BOM are read; a bad file never stops
the server). Write that file as UTF-8 without a BOM (Python or an editor, not Windows PowerShell
5.1 `>`), then restart. The frozen evaluation also carries `single_run` (the same evaluation on
the single-run rows, or null).

`period` (`today` = the display day, `7d`, `30d`, `all`) and `side` filter the rows by signal
time and side as in `/api/outcomes` (the route passes `TRADEPILOT_DISPLAY_UTC_OFFSET_HOURS`). The
gate (`progress`, `tp_first`), the frozen evaluation, `started_at` and `prereg` count the whole
forward sample whatever they say. Additive keys beside the fixed ones:
`ineligible_by_reason` (the live rows with s1 NULL, by reason), `single_run` (the
pre-registered single-run sensitivity: forward rows whose anchor was confirmed after the newest
close of the first answer of the process that wrote them, `{c0, s1, skipped, rows}`),
`experiment` (the stored feed, the rules version 1 and `feed_matches`) and, inside `excluded`,
`other_feed` and `other_rules`. 422
for another value; 503 `{"detail": {"code": "journal_unavailable"}}` with `Retry-After: 10` when
the journal file cannot be read. Strict JSON: no NaN, a missing number is null.

```
{
  "label": "simulation", "announced": false,
  "period": "all" | "30d" | "7d" | "today", "side": "all" | "BUY" | "SELL",
  "started_at": float | null,                  # meta selection.S1.started_at; null before the tracker ran
  "definition": {"name": "S1", "swing": "A", "k": 2,
                 "reset": {"BUY": "new confirmed M15 swing low", "SELL": "new confirmed M15 swing high"},
                 "levels": "identical to C0 (entry zone, TP, SL, validity, cost)"},
  "prereg": {"file": "2026-12-10-s1-swing-first.md", "sha256": str | null, "min_closed_s1": 100},
  "costs": [0.3, 0.6],
  "forward": {"c0": Stats, "s1": Stats, "skipped": Stats,
              "days": int,                     # whole days elapsed from the start (or the period's start) to now
              "per_day": {"c0": float | null, "s1": float | null},   # signals per elapsed day; null under 1 day
              "progress": {"n_closed_s1": int, "needed": 100},   # the whole forward sample
              "tp_first": {"n": int, "needed": 100, "rate": float | null},
              "evaluation": null | Evaluation},
  "pre_start": null | {"c0": Stats, "s1": Stats, "skipped": Stats, "days": int,
                       "per_day": {"c0": float | null, "s1": float | null}, "rows": int},
  "excluded": {"late": int, "replay": int, "no_diag": int, "index_incomplete": int, "pre_fix_late_fill": int,
               "other_feed": int, "other_rules": int},   # the last two additive
  "breakdown": {"rep_index": {"1": int, "2": int, "3+": int}, "ny_session": {"<bucket>": int},
                "atr_regime": {"<regime>": int}, "news_window": {"<value>": int}, "grade": {"<grade>": int},
                "h1_structure": {"<state>": int}, "swing_formed_closed": {"0": int, "1": int}},
                                               # counts of the forward C0 rows; a missing value is "unknown"
  "ineligible_by_reason": {"<s1_reason>": int},  # additive; a NULL reason is "unknown"
  "single_run": {"c0": Stats, "s1": Stats, "skipped": Stats, "rows": int},   # additive
  "experiment": {"feed": {"source": str, "source_symbol": str, "timeframe": str} | null,   # additive
                 "rules_version": 1, "feed_matches": bool | null}   # null while no start is stored
}
Stats = {"opportunities": int, "selected": int, "entered": int, "tp": int, "sl": int, "expired": int,
         "no_entry": int, "open": int, "ambiguous": int, "closed": int,      # closed = tp + sl + expired
         "win": {"num": int, "den": int, "rate": float | null},           # tp / closed
         "avg_net_r": {"0.30": float | null, "0.60": float | null},
         "r_per_opportunity": {"0.30": float | null, "0.60": float | null},   # / every C0 row (per C0 signal)
         "max_drawdown_r": {"0.30": float | null, "0.60": float | null}}
Evaluation = {"computed_at": float, "prereg_sha256": str | null, "cost": 0.3, "days": int,   # days: UTC-day clusters
              "n_closed": {"c0": int, "s1": int},
              "c0": {"mean", "lo", "hi"}, "s1": {...}, "s1_per_opportunity": {...}, "diff": {...},
                                               # s1_per_opportunity: / closed C0 rows (per closed C0 trade)
              "stress_0.60": {"c0": {...}, "s1": {...}, "diff": {...}},
              "passed": bool, "rule": str, "single_run": Evaluation | null}
```

The page shows it on «Судалгаа» as «Дохионы чанар» (see "The page's layout and panels").

## Statistics (`GET /api/stats`)

PLAN 7 lists it as backtest and live metrics by grade.

```
{
  "available": true,
  "backtest": {"available": false}
            | {"available": true, "label", "generated_at", "rules_version", "variant": "current",
               "status": "experimental", "costs": [...], "periods": {...}, "gate_rule",
               "gate": {"0.00" | "0.13" | "0.30" | "0.60": {...}},          # the live rule's rows only
               "results": {"<cost>": {"whole" | "first_70" | "last_30": {...}}},
               "summary": {...the rules.backtest block of the snapshot...}},
  "live": {"available": true, "label": "simulation", "cost": {"usd", "label"}, "origins": ["live"],
           "feed": {...}, "stats": {...as in /api/outcomes...},
           "by_side": {"BUY": {...}, "SELL": {...}}}                         # all time, announced only
        | {"available": false, "reason": "journal_unavailable"},
  "by_grade": {"available": true, "label": "simulation", "cost": {...}, "origins": ["live"],
               "grades_started_at": float | null,   # when this journal file started keeping grades
               "note": str,                         # grades are measured only on signals after Phase 8 started
               "graded_signals": int,               # announced rows with a Phase 8 grade
               "legacy_signals": int,               # announced rows before it (B "before_phase8"): not counted
               "grades": {"A" | "B" | "C": {"stats": {...as in /api/outcomes...},
                                            "reasons": {"<grade_reason>": count}}}}
            | {"available": false, "reason": "journal_unavailable"}
}
```

The backtest part is the dashboard block of `GET /api/backtest` cut to the
live rule (F1 / F2 stay on `/api/backtest`). The live part is the simulated
outcomes of the announced signals (`origin=announced`, all time). `by_grade`
splits the same announced signals by the grade fixed at their decision
(Phase 8). Grades are only measured on signals decided after grading started:
rows journaled before are legacy B `before_phase8` and left out (counted in
`legacy_signals`). A grade is a label, not a probability: whether grades
relate to outcomes is only known once enough graded signals have closed.

## News (`GET /api/news`)

Phase 5 (built 2026-11-24): the economic calendar and the news window filter.
Code: `backend/app/news/` (providers, the calendar service, the filter, the
audit log) and `core/newswindow.py` with `core/filters.py` (pure).

The window: [T - 30 min, T + 15 min) around an event that is high impact, in
USD, whose time is exact (`time_precision` `exact`) and whose status is not
tentative, postponed, cancelled or removed. Overlapping or touching windows
are shown as one span; for a decision each window counts with its own bounds.

What a hit does (`TRADEPILOT_NEWS_FILTER_MODE`): `off` nothing; `shadow`
(default) the signal is sent exactly as before and the would-be block is
recorded with the event id and revision; `enforce` the signal is blocked as
`NEWS_WINDOW` (no card, no browser notification, no email, no journal row as
sent). In enforce mode, while the calendar is unavailable (status other than
`ready`, or the moment outside its coverage), `TRADEPILOT_NEWS_UNAVAILABLE_POLICY`
decides: `allow` sends with a warning (alert `news_unavailable`, a line in the
email), `hold` holds the new announcement as `NEWS_UNAVAILABLE` and records it.
Only a proposal that every other filter let through is checked: for that one
decision the news filter never changes a side, a level or another filter's
code. Across later candles it can, in enforce mode only: a blocked or held
signal is not sent, so it is not the previous signal, and a later same-side
proposal that would have been a `DUPLICATE` of it can be sent; later
`DUPLICATE` codes and run counts then differ from `off`. `off` and `shadow`
give the same decisions (shadow only adds the record).

When: each newly closed M15 candle is checked against the windows known at its
close (`decided_at`) and, because the feed may decide it late (after an
outage, a slow source), against the windows known at the moment the feed
decides it (`dispatched_at`, `checked: "dispatch"`). That second check, and
the `hold` policy, apply only to a candle announced at that moment (newer than
the last announced one and still valid). An older candle decided in the same
catch-up is never announced: it is judged at its own close only and journaled
as `late`. A revision counts from its
`observed_at` (when this system first saw it) until the event's next revision
was observed: a restart's replay never uses what was learnt later, and the
history before the calendar was first observed has no windows.

```
{
  "calendar": {
    "status": "disabled" | "loading" | "ready" | "stale" | "error",
    "empty": bool,                     # ready, but no event in the coverage
    "provider": "off" | "csv" | "tradingeconomics" | "official",
    "filter_mode": "off" | "shadow" | "enforce", "unavailable_policy": "allow" | "hold",
    "unavailable": bool,               # what enforce mode would treat as unavailable right now
    "fetched_at", "last_success_at",   # UTC seconds or null: the last attempt, the last good answer
    "age_seconds",                     # since the last good answer, or null
    "coverage": null | {"start", "end"},   # yesterday 00:00 UTC to 00:00 UTC 15 days after today
    "error": null | {"kind", "message"},   # the last failure, short, never a key or a server's reply
    "refresh_seconds", "next_refresh_at",
    "requests_today", "max_requests_per_day",   # network providers only (null for CSV); a request never sent
                                       # (no key: error.kind "no_key") is not counted
    "bad_rows": [{"line", "reason"}],  # rows the provider could not read (left out, never guessed)
    "sources": null | [{name, ok, published, events, error_kind, message}],   # official only (below); null for
                                       # Trading Economics and CSV
    "next_event": null | {id, name, currency, impact, scheduled_at, revision, in_seconds, window: {start, end}},
    "active_window": null | {start, end, events: [{id, name, scheduled_at, revision}]},
    "events": [{id, provider, name, currency, impact, scheduled_at, time_precision, status,
                actual, forecast, previous, source_url, observed_at, revision, revisions,
                provider_revision,              # the provider's change stamp, or null (official: the sources
                                                # that agree on the time, e.g. "NY Fed, Forex Factory")
                previous_scheduled_at,          # the time it had before it last moved, or null
                opens_window, window: null | {start, end}}]   # newest revision of each event, from yesterday on
  },
  "decisions": [ ...audit rows, newest first, up to 30... ] | null (the audit file cannot be read now),
  "digest": { ...the AI digest, see "The AI digest" below... }
}
```

Status: `disabled` no provider (TRADEPILOT_CALENDAR_PROVIDER=off, the
default); `loading` no snapshot yet and nothing failed; `ready` a snapshot
younger than twice the refresh interval (plus 5 minutes) whose coverage
includes now; `stale` an older snapshot, or now past its coverage; `error` no
snapshot and the last attempt failed. The last error shows beside any status.

`impact`: high | medium | low. `time_precision`: exact | estimated | date.
`status`: scheduled | confirmed | released | tentative | postponed | cancelled
| removed (the event dropped out of the provider's answer for its day; never
for a kind or day the official provider marks unsure, below).
`actual`, `forecast`, `previous`: numbers or null. `source_url`: https or null
(the page links only to an allow-list of domains). `revision` grows when the
event's time, status, impact, currency or precision changed; the id stays.

Audit rows (`data/news_decisions.db`, `TRADEPILOT_NEWS_AUDIT_PATH`; one per
candle and feed, written once): `signal_time`, `side`, `mode`, `action`
(`blocked` | `would_block` | `held` | `unavailable_allowed`), `code`,
`event_id`, `event_name`, `revision`, `event_ids`, `window_start`,
`window_end`, `checked` (`decision` | `dispatch` | null), `decided_at`,
`dispatched_at`, `origin` (`live` | `late` | `replay`), `announced`,
`recorded_at`.

Refresh (a thread of its own, started by the app's lifespan; never the
2-second price loop): every `TRADEPILOT_CALENDAR_REFRESH_HOURS` (default 6
for Trading Economics, at least 1; 3 for official, at least 1; 1 for CSV, whose
file is also read again within a minute of a change). At most `TRADEPILOT_CALENDAR_MAX_REQUESTS_PER_DAY`
requests per UTC day (default 12), counted before each request and kept in the
cache file across restarts. After a failure the wait grows from 15 minutes
(1 minute for CSV) up to the refresh interval; after 401 (key refused) or no
key 6 hours; after 403 (download limit) or the cap until 00:00 UTC; after 409
/ 429 the service's own wait (at least a minute). The last good snapshot
with every revision is kept in `data/calendar_cache.json`
(`TRADEPILOT_CALENDAR_CACHE_PATH`) and loaded at start-up; a snapshot younger
than the interval means no request until it is due.

Official (`backend/app/news/official/`, 2026-12-03; free, no key): four public
sources read by small parsers and combined by `provider.py`. BEA's release
schedule (ICS: GDP, Personal Income and Outlays), the Federal Reserve Board's
`calendar.json` (FOMC statement, press conference, minutes; New York times),
the New York Fed's monthly Economic Indicators Calendar (`i-<mon><yy>.html`, one
page for the current New York month and the next one when the coverage reaches
it; a month that has ended is never asked for, since the site keeps only the
current month) and Forex Factory's weekly export (this week only; its data is
used only inside TradePilot and is never copied into the repo or passed on, the
AI digest included). One refresh reads up to five small files from four hosts
and counts as ONE request against the daily cap; Forex Factory is asked at most
once an hour and, after a 429, not before its Retry-After (a sooner refresh
reuses its last good answer, or goes without: `skipped`). Event kinds come from one table (`official/common.py` `KINDS`): high
(opens a window) NFP, CPI, PPI, FOMC decision, FOMC press conference, GDP, PCE,
retail sales; medium (shown, no window) jobless claims, ISM manufacturing, ISM
services, JOLTS, FOMC minutes; everything else is ignored. Events are grouped by
(kind, New York date): id `<KIND>:<YYYY-MM-DD>`, its time from the first source
in the kind's order that lists it (GDP / PCE: BEA, NY Fed, Forex Factory;
FOMC: Fed, Forex Factory; the rest: NY Fed, Forex Factory); every other time
a source gives for it (60 s or more apart) becomes an extra event
`<KIND>:<YYYY-MM-DD>:alt:<HHMM UTC>` named «… (өөр эх сурвалжийн цаг)» with the
same impact, so a window opens at both times. Name: Mongolian; currency USD;
precision exact; status scheduled; forecast / previous from Forex Factory's
headline row when it lists the release (null for values with units, e.g. "K");
`source_url` the agency's page; `provider_revision` names the sources that agree.
Partial failure never gives a false `removed`: when a source fails, or answers
with a row it cannot read, every kind it can report is unsure for that refresh
(no `removed` revision for those ids). A New York Fed month not published yet
(the next month: its HTTP 200 "Page Not Found" page, or 404) is normal, and the
NY Fed kinds are unsure on that month's days only, as on the days of a month
that was not asked for (one that has ended, or past the two pages); BEA and the
Fed likewise on days of a year their files do not list. The current month not
published is a failure (`not_published`, or `http_404` for a 404), and so is a
published month page that lists none of the NY Fed kinds (`bad_payload`: a
changed layout). A kind a source lists nowhere in a period it covers (a NY Fed
month page, a BEA or Fed year of the coverage) is unsure in that period: each
of these releases comes at least once a month or a year, so a renamed title is
never read as a cancellation. The main time never moves because its source said
nothing for sure: for BEA, the Fed and each NY Fed month page the provider keeps,
per kind, the events of the latest answer that was sure about that kind (at most
3 days); while a later answer is unsure about a kind, those events stand in for
the days it does not list (their sources read «(earlier answer)», e.g.
`provider_revision` "NY Fed (earlier answer), Forex Factory"), so another
source's different time becomes an alt event and both windows stay. The source
still shows as failed. If every source fails, the refresh fails (most common
error kind, back-off as usual) and the snapshot is kept.
`sources` lists each source after the last attempt: `name` (`bea`, `fed`,
`nyfed`, `ff`), `ok`, `published` (false: a month not published yet), `events`
(rows it gave inside the coverage), `error_kind` (`network`, `timeout`,
`throttled`, `blocked`, `http_404`, `http_<code>`, `bad_payload`, `too_large`,
`redirected`, `not_published`, `skipped`, `internal`) and a short `message`
written by the server (only the host is named). It is kept in the cache file
(an older cache without it still loads). Known limit: the kept answers live in
memory, so in the first refreshes after a restart, while an agency fails, the
next source gives its main times; where they disagree the main event moves for
those refreshes (a revision, never a removal) until the agency answers again.

Trading Economics (`backend/app/news/tradingeconomics.py`; its calendar API
turned out to need the Enterprise plan): one request per
refresh, `GET https://api.tradingeconomics.com/calendar/country/united%20states/{from}/{to}?c=<key>&importance=3&values=true&f=json`.
`CalendarId` -> id, `Date` (UTC) -> scheduled_at, `Importance` 3/2/1 -> high /
medium / low, `DateSpan` "0" -> exact (else estimated), `Country` United States
-> USD, `ActualValue` / `ForecastValue` / `PreviousValue` (or plain-number text)
-> numbers, `LastUpdate` -> the provider's change stamp, `SourceURL` (https).
The key comes only from `.env` (`TRADEPILOT_CALENDAR_API_KEY`, a SecretStr);
no page, answer, log line or exception carries it, and nothing is sent without
it (a keyless request was answered 401 on 2026-11-24). Its answers in the tests
are a hand-written fixture in the documented shape, not a recording.

CSV (`backend/app/news/csv_provider.py`): header
`id,name,currency,impact,scheduled_at,status,source_url` plus optional
`time_precision,actual,forecast,previous`; `scheduled_at` ISO 8601 with `Z` or an
offset (New York: `-05:00` in winter, `-04:00` in summer). A test event 20
minutes ahead: `python -m backend.scripts.calendar_test_event --minutes 20
--path data/calendar_fixture.csv` (with `TRADEPILOT_CALENDAR_PROVIDER=csv`).
A copy for the tests: `backend/tests/fixtures/calendar_fixture.csv`.

On the page (2026-11-25; `frontend/static/app.js`, "news"): one answer of
`GET /api/news` per refresh (every 60 s from the page's one-second watchdog,
5 s after an M15 close, and at once when the snapshot's `news` summary changes:
calendar state, active window, next event; nothing while the page is hidden)
feeds four parts; between answers only the clock moves (the server's, from the
ticks, or the answer's own `last_success_at + age_seconds`). Ages and times are
the server's `last_success_at` / `fetched_at`, never the browser's request time.

- «Дараагийн мэдээ» tile: the countdown to the next event that opens a window,
  its name, currency and impact, its time in the display zone with the offset
  ("00:23 (UTC+8)"), and «Мэдээний цонх эхэлтэл mm:ss» or «Мэдээний цонх
  идэвхтэй (HH:MM хүртэл)». Disabled, loading and error say so instead. Its
  «Дэлгэрэнгүй» opens that event's dialog (the same as on «Календарь») over
  «Шууд самбар»; the dialog sits outside every screen and closes with any change
  of screen.
- The window banner (global, under the top bar, on every screen; apart from the
  signal card, which can show an older valid signal): while a window is active by
  the clock, with the mode: shadow «Ажиглалтын горим: дохиог хаахгүй, зөвхөн
  тэмдэглэнэ», enforce «Шинэ дохио түр хаагдсан», off «… унтраалттай (off):
  дохиог хаахгүй, тэмдэглэхгүй»; the events of the span and up to 3 decisions of the audit log
  inside it. In enforce mode with the calendar unavailable it says what the
  policy does (allow / hold). Hidden otherwise, and in full screen. While
  `GET /api/news` has not answered (it failed, or is still on its way) the
  banner follows the snapshot's `news` summary (mode, policy, calendar state,
  `active_window`), without each event's own window; the answer redraws it.
- «Эдийн засгийн календарь»: the provider («Trading Economics»; «CSV туршилтын
  өгөгдөл» with the tag «Туршилтын өгөгдөл»; «Албан ёсны хуваарь (BEA, Fed, NY Fed)
  + Forex Factory» for the official provider), for the official provider one line
  beside it built from `sources` with textContent only, e.g. «BEA ✓ · Fed ✓ · NY Fed ✓ ·
  Forex Factory ✗ (холбогдсонгүй)» (a plain phrase per error kind; «(нэг сарын хуваарь
  хараахан гараагүй)» for `published: false`, i.e. the next month; the rows per source
  in its tooltip; hidden without a list), the mode and
  policy, the status in words (disabled, loading, ready with the update time and
  age, ready but empty with the coverage, stale with its age, error with a short
  Mongolian reason by `error.kind`; the last failure beside any status; unread
  CSV rows by line number; requests today / cap for a network provider); the
  events from today on grouped by day (display zone), USD only by default with
  «Бүх валют» (remembered in local storage). Since 2026-12-04 (the «Календарь»
  screen) one table whose columns keep apart what used to share a row: «Мэдээний
  цаг» (the release time, with «Цаг ойролцоо» / «Зөвхөн өдөр» under it),
  «Үйл явдал» (the name as a button, status tag, actual / forecast / previous when
  known, «Цаг өөрчлөгдсөн: old → new (засвар n)» from `previous_scheduled_at`),
  «Нөлөө» (impact dot and currency) and «Ажиглах цонх» (start–end, «идэвхтэй» while
  open, else «Цонх нээхгүй»). The mode is a badge of its own in the card's head,
  from `filter_mode`: «Ажиглалтын горим · дохиог хаахгүй» (shadow), «Хэрэгжүүлэх
  горим · цонхонд шинэ дохио гарахгүй» (enforce), «Мэдээний шүүлтүүр унтраалттай»
  (off). A click on an event opens a native dialog (textContent only, Esc / «Хаах» /
  a click beside it closes it, the focus goes back to the event; it shows the
  newest revision of its id after a refresh and closes when another screen shows)
  with: the release time and its precision, the watch window (or «Цонх нээхгүй» and
  why by the documented rule: not high impact, not USD, time not exact, the status),
  what the mode does, impact, currency, status, the revision with the moved time
  and when this revision was first observed, actual / forecast / previous as the
  server gives them («Сервер өгөөгүй» otherwise), the sources that agree on the time
  (official provider, `provider_revision`) and the source link, only for https on an
  allow-list (tradingeconomics.com, bls.gov, bea.gov, census.gov, dol.gov,
  federalreserve.gov, newyorkfed.org, treasury.gov, eia.gov, ismworld.org,
  conference-board.org, umich.edu, ecb.europa.eu; `rel="noopener noreferrer"`),
  else «Холбоос алга». «Хоосон: өнөөдрөөс хойш … үйл явдал алга» only after a
  successful answer without events; a failed request is never "no news" (below).
  Below it the last 10 audit rows («Мэдээний шүүлтүүрийн бүртгэл»).
- «AI мэдээний нэгтгэл»: the server's `digest` (below): its state in words
  («AI нэгтгэл бэлэн», «Өмнөх цагийн AI нэгтгэл», «AI нэгтгэлийн хугацаа дууссан»,
  «AI нэгтгэл алдаатай» with the reason, «Уншиж дүгнэх мэдээ алга», «AI нэгтгэл
  унтраалттай (түлхүүр тохируулаагүй)» / «(тохиргоонд асаагаагүй)»); for `ready` /
  `stale` with a digest the gold bias as a coloured tag («Алтанд эерэг / сөрөг /
  саармаг», its tooltip says which side gets A or C), the Mongolian summary,
  reasons, risks and the cited sources (links only for https on federalreserve.gov,
  bls.gov, bea.gov, tradingeconomics.com, `rel="noopener noreferrer"`; any other
  link is plain text), the times in the display zone (generated, valid until, input
  cutoff) and the model; without a digest the reason in Mongolian (`error_reason`
  codes are never shown raw), when the slot was tried and that new signals get B.
  Always the note «AI зөвхөн зэрэглэл өгнө: дохионы чиглэл, түвшинг өөрчлөхгүй.»
  Since 2026-12-04 the card is a fold on «Календарь» (`<details id="digest-fold">`,
  closed by default, remembered in local storage) whose summary says the state in a
  few words (e.g. «AI нэгтгэл бэлэн · Алтанд эерэг»). A failed refresh keeps the last
  answer under «Хуучирсан · сүүлд амжилттай HH:MM» with «Дахин оролдох».
- Grades on the page: the signal card's chip (also when the price left the zone),
  the signal log and the outcomes table show the stored letter (A green, C red, B
  plain) with the stored reason as the tooltip, «<letter>: <reason in words>»
  (e.g. «B: AI нэгтгэл байхгүй», «B: хугацаа нь дууссан», «A: мэдээ дохиотой нэг
  чиглэлтэй», «C: мэдээ дохионы эсрэг»); a legacy row adds «зэрэглэл эхлэхээс өмнөх».
  The browser notification's title carries the letter and its body the line
  «Зэрэглэл <letter>: <reason>». The page never makes a grade.
- «Зэрэглэлээр» on «Судалгаа» (2026-12-04; under the outcomes table before):
  `/api/outcomes` has no grade filter, so the panel shows `/api/stats` `by_grade`
  (announced signals, all time, the history's period / side / origin buttons do not
  apply): per grade the count, closed, win rate, mean net R and the reasons counted,
  «Интервал тооцоогүй · хаагдсан A n = …, B n = …, C n = …» (the API gives no
  interval), the note that grades are measured only from `grades_started_at` on and
  how many legacy rows are left out, and that a grade is not a probability. Asked
  every 2 minutes while «Судалгаа» shows. `/api/stats` answers 200 with `by_grade`
  `{available: false, reason: "journal_unavailable"}` when the journal cannot be
  read: the page takes that as a failed request (code `journal_unavailable`), so the
  last good table stays under «Хуучирсан · сүүлд амжилттай HH:MM» with «Дахин
  оролдох», and without one the error line shows; never "no grades".

### The AI digest (Phase 8, `digest` in `GET /api/news`)

Built 2026-12-03 with a fake provider; a second provider, OpenAI, was added
2026-12-04 (owner-approved) after Google refused the owner's Gemini key with HTTP
403 "free tier is not available for this project" (one owner-approved test
request; that Google project needs billing). Both adapters follow their
service's documentation (Gemini read 2026-12-03, OpenAI 2026-12-04) and are
tested against answers written in that documented shape only; **no request has
ever been sent to OpenAI** by this project. Off by default.

Provider: `TRADEPILOT_DIGEST_PROVIDER` = `auto` (default: OpenAI when
`TRADEPILOT_OPENAI_API_KEY` is set, else Gemini) | `openai` | `gemini`. A provider
named outright without its own key stays `disabled` (`no_key`); the other
service's key is never used instead. `make_digest` builds the chosen one; the
start-up log names it (`digest: provider openai, model gpt-6-luna`), the store's
`model` column and the page show its model. `digest.provider` names the service
that made the slot shown, told from that slot's stored `model` (the service in use
when it is its model, else the service whose default model it is, else null);
`digest.error_provider` names the one that made the slot whose `error_reason` is
shown. A slot is never retried, so after a switch the slot made by the other
service stays under that service's name (or «AI загвар») until the next slot.

Code: `backend/app/news/headlines.py` (RSS / Atom headlines),
`backend/app/news/digest.py` (input, providers, checks, store, schedule, grade
lookup), `core/grade.py` (the grade, pure).

Headlines: an allow-list of official feeds (`TRADEPILOT_HEADLINE_SOURCES`,
default `fed,bls_empsit,bls_cpi`): the Fed's monetary-policy press releases
(`https://www.federalreserve.gov/feeds/press_monetary.xml`, RSS 2.0; `fed_all`
= all press releases) and BLS news releases (`https://www.bls.gov/feed/empsit.rss`,
`cpi.rss`, `ppi.rss`, `jolts.rss`: Atom; BLS has no "all releases" feed).
Parsed with the standard library: the answer capped at 1 MB, a 15 s timeout,
any DTD or entity declaration refused before the tree is built (a byte search,
then a first expat pass that stops at the `<!DOCTYPE` in any encoding expat
reads, UTF-16 included, so no entity is declared or expanded), an item kept only with
an id (guid / Atom id / link), a title and a time with a zone; a link kept
only when https on the feed's own domain. Kept in `data/news_headlines.db`
(`TRADEPILOT_HEADLINES_PATH`), de-duplicated by (source, item id), refreshed
by its own thread every `TRADEPILOT_HEADLINE_REFRESH_MINUTES` (30) per feed,
at most `TRADEPILOT_HEADLINE_MAX_REQUESTS_PER_DAY` (150) per UTC day across
restarts, 15 minutes doubling after a failure, an hour after 403 / 429. Only
while the digest is active (switched on and a key set): off or without a key,
no headline thread runs and the file is never opened.

The slot: one per UTC hour. About 2 minutes after the hour, the digest thread
(never the price loop) claims the slot in `data/news_digests.db`
(`TRADEPILOT_DIGEST_PATH`; the slot is the primary key, so a second runner or a
restart finds it taken and sends nothing; a claim left by a crash is closed as
`error` / `interrupted` after 10 minutes; a slot is never retried). Input as of
the slot's cutoff (its start): headlines published in the 72 h before it
(newest 30), calendar events released in those 72 h with their actual value
(high / medium impact; from `CalendarService.events_between`, not the page's
calendar list, which starts 24 h back; the calendar keeps events 3 days, and
its fetch covers from yesterday 00:00 UTC, so the oldest ones are those an
earlier fetch saw), and the next 24 h of high-impact USD events as risks
only (no actual value). From the official calendar the digest takes only main
events whose time an agency gave (`provider_revision` led by BEA, Fed or NY Fed;
no alt event, no time only Forex Factory gave), and never their forecast or
previous (Forex Factory's numbers): Forex Factory's data never leaves
TradePilot. Nothing but upcoming events: `no_evidence`, no request.
The request asks for JSON in a schema: `gold_bias` (bullish | bearish |
neutral), `summary_mn` (Mongolian), `reasons`, `risks` (at most 5 each),
`source_ids`. The server checks it all again: exactly those keys, types, the
enum, lengths (summary 500, lines 240), a Cyrillic summary, every source id
from the input (else `bad_sources`), a bias other than neutral citing at least
one headline or released number. The server sets `generated_at`,
`input_cutoff`, `expires_at` (the hour's end + `TRADEPILOT_DIGEST_EXPIRY_EXTRA_MINUTES`,
60), `model` and `prompt_version`. Any failure is stored with its reason and no
digest: `malformed`, `bad_enum`, `bad_type`, `too_long`, `bad_language`,
`bad_sources`, `http_<code>` (Gemini: 429, 5xx, 400, 403 ...; OpenAI: 5xx and
others), `timeout`, `network`, Gemini's `blocked` and `finish_<reason>`, OpenAI's
`unauthorized`, `forbidden`, `quota`, `throttled`, `bad_request`, `refusal`,
`incomplete_<reason>`, `failed_<code>`, `not_completed` and `bad_schema`,
`daily_cap` (`TRADEPILOT_DIGEST_MAX_REQUESTS_PER_DAY`, 30, the same cap for
either provider), `interrupted`, `input_unavailable`. The page says each in
Mongolian and names the service from `digest.error_provider` («OpenAI хугацаандаа
хариулаагүй.»; an unknown provider is «AI загвар»); a stop by the service's filter
(OpenAI's `incomplete_content_filter`, Gemini's `finish_safety`) reads «... хариуг
агуулгын шүүлтүүрээр зогсоосон.», not a cut-off; `no_key` reads «AI загварын
API түлхүүр тохируулаагүй тул хүсэлт илгээхгүй.» The model line «Загвар:
gpt-6-luna (OpenAI)» names `digest.provider` (no brackets when it is null).

Gemini (`GeminiDigestProvider`): `POST https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent`,
the key in the `x-goog-api-key` header (never in the URL), body
`{"contents": [{"role": "user", "parts": [{"text": ...}]}], "generationConfig":
{"responseFormat": {"text": {"mimeType": "APPLICATION_JSON", "schema": {...}}},
"temperature": 0.2}}` as in the generateContent API reference
(`GenerationConfig.responseFormat`: a `TextResponseFormat` with `mimeType`
`APPLICATION_JSON` / `TEXT_PLAIN` and `schema`; read 2026-12-03 at
https://ai.google.dev/api/generate-content, now served from
aistudio.google.com/api-reference/generate-content). The structured-output guide
(https://ai.google.dev/gemini-api/docs/structured-output, now
aistudio.google.com/docs/structured-output) shows only the newer Interactions
API (`POST /v1beta/interactions`, a top-level `response_format`), not this
body. The answer's JSON from
`candidates[0].content.parts[].text`, `finishReason` other than `STOP` and
`promptFeedback.blockReason` refused, `modelVersion` kept. Model:
`TRADEPILOT_GEMINI_MODEL`, empty = `gemini-3.5-flash-lite` (a stable Flash-Lite
model on Google's model list on 2026-12-03). The key: `TRADEPILOT_GEMINI_API_KEY`,
a SecretStr from `.env` only; no page, answer, log line, exception or stored row
carries it (tested with a sentinel key). Disabled or without a key: status
`disabled`, no request, no file opened.

OpenAI (`OpenAIDigestProvider`, standard library `urllib`, no SDK): `POST
https://api.openai.com/v1/responses`, headers `Authorization: Bearer <key>`,
`Content-Type: application/json`, a generic `User-Agent`; body

```
{"model": "gpt-6-luna",
 "input": [{"role": "user", "content": "<the prompt>"}],
 "text": {"format": {"type": "json_schema", "name": "gold_digest", "schema": {...}, "strict": true}},
 "max_output_tokens": 25000,
 "store": false,
 "reasoning": {"effort": "low"}}
```

as documented on 2026-12-04: the Structured Outputs guide
(https://developers.openai.com/api/docs/guides/structured-outputs: `text.format`
with a JSON Schema and `strict: true`; the strict subset: the root an object,
not `anyOf`; every object `additionalProperties: false` with every property in
`required`; at most 5000 properties and 10 levels; no `allOf`, `not`, `if` /
`then` / `else`, `dependentRequired`, `dependentSchemas`), the Responses API
reference (https://developers.openai.com/api/reference/resources/responses/methods/create:
`store` defaults to true when omitted, so `false` is sent; `max_output_tokens`
at least 16), the model page (https://developers.openai.com/api/docs/models/gpt-6-luna:
a reasoning model with Structured Outputs on the Responses API, effort none |
low | medium | high | xhigh | max, default medium), the GPT-6 guide
(https://developers.openai.com/api/docs/guides/latest-model/gpt-6-astra: when the
effort is not `none`, no `temperature`, `top_p` or `top_logprobs`: none is sent)
and the reasoning guide (https://developers.openai.com/api/docs/guides/reasoning:
`max_output_tokens` counts reasoning tokens; reserve at least 25,000). The
`reasoning` field goes only with a model whose page was read (`gpt-6-luna`);
another `TRADEPILOT_OPENAI_MODEL` gets the model's defaults. No `user`,
`safety_identifier`, `metadata` or prompt-cache field. The schema is
`strict_schema(RESPONSE_SCHEMA)`, a pure copy that makes every object strict (an
optional property becomes a union with null) and refuses, before any request
(`bad_schema`), what the guide does not allow: a keyword outside those it lists or
shows (`type`, `properties`, `required`, `additionalProperties`, `items`, `enum`,
`anyOf`, `$defs`, `$ref`, `description`, `pattern`, `format` with its listed
formats, `multipleOf`, `maximum`, `exclusiveMaximum`, `minimum`,
`exclusiveMinimum`, `minItems`, `maxItems`), more than 5000 properties or 10
levels, more than 1000 enum values, a string enum of more than 250 values over
15,000 characters, more than 120,000 characters of property names, definition
names and enum values. The current schema already meets the rules, so the copy equals it, and
Gemini still gets `RESPONSE_SCHEMA` itself. The server's `validate()` checks every
answer exactly as for Gemini.

The answer, read from the raw JSON: only `status` `completed` is parsed; the text
is the `output_text` parts of the `output[]` items of `type` `message` whose
`phase` is null (or absent) or `final_answer`, as the guide's examples read them (a
`commentary` message is never read); a `refusal` part ->
`refusal`; `status` `incomplete` -> `incomplete_<reason>` (`incomplete_details.reason`,
e.g. `max_output_tokens`, `content_filter`); `failed` or an `error` object ->
`failed_<code>`; `in_progress` / `queued` / `cancelled` / none -> `not_completed`;
no text or text that is not JSON -> `malformed`; larger than 1 MB -> `too_large`.
`model` is kept as `model_version`. HTTP errors (the error codes guide,
https://developers.openai.com/api/docs/guides/error-codes): 401 `unauthorized`,
403 `forbidden`, 429 `quota` when `error.code` (or `error.type`) is
`insufficient_quota`, `credit_balance_exhausted`, `organization_spend_limit_exceeded`,
`project_spend_limit_exceeded`, `api_key_spend_limit_exceeded` or
`organization_usage_limit_exceeded` (retrying does not help), any other 429
`throttled`, 400 `bad_request`, others `http_<code>` (500, 503 ...); timeouts and
network failures as for Gemini. A code or reason that is not a plain lower-case
word is dropped (`failed`, `incomplete`), never kept. No message carries the
key, the reply text or a URL query. Model: `TRADEPILOT_OPENAI_MODEL`, empty =
`gpt-6-luna` (the owner's choice: $0.10 / 1M input and $0.50 / 1M output tokens
on https://developers.openai.com/api/docs/pricing on 2026-12-04; `gpt-5-nano` was
listed lower, $0.05 / $0.40). The key: `TRADEPILOT_OPENAI_API_KEY`, a SecretStr
from `.env` only, never in any page, answer, log line, exception or stored row
(tested with a sentinel key); timeout `TRADEPILOT_OPENAI_TIMEOUT_SECONDS` (30).
OpenAI's data controls page (https://developers.openai.com/api/docs/guides/your-data)
says API data is not used for training by default and abuse-monitoring logs are
kept up to 30 days whatever `store` says.

```
"digest": {
  "status": "disabled" | "ready" | "stale" | "error" | "no_evidence",
  "id": "dg-20261203T09Z" | null, "slot": int | null,     # the slot's start (UTC seconds)
  "generated_at", "input_cutoff", "expires_at",            # set by the server; null when there is none
  "provider": "openai" | "gemini" | null,                  # the service that made the slot shown (its model);
                                                           # the service in use when no slot is shown; null: unknown
  "error_provider": "openai" | "gemini" | null,            # the service that made the slot whose error_reason is shown
  "model": "gpt-6-luna" | "gemini-3.5-flash-lite" | null, "model_version": str | null, "prompt_version": "p8-1",
  "gold_bias": "bullish" | "bearish" | "neutral" | null,   # only for ready / stale
  "summary_mn": str | null, "reasons": [str], "risks": [str],
  "sources": [{"id": "H12" | "E:<event id>" | "U:<event id>", "source": "fed" | "bls_cpi" | "calendar" | ...,
               "title", "link": https | null, "published_at": int}],
  "error_reason": str | null,       # disabled: off | no_key; stale: the current slot's failure, expired,
                                    # not_generated_yet; error / no_evidence: the slot's reason
  "enabled": bool, "requests_today": int | null, "max_requests_per_day": 30,
  "next_slot_at": float | null,
  "headlines": {"sources": [{"name", "label", "last_success_at", "error": {"kind", "message"} | null,
                             "bad_items": [str]}],
                "items_kept", "refresh_seconds", "requests_today", "max_requests_per_day"}   # only when active (on, with a key)
}
```

Status: `ready` the current slot's digest is valid now; `stale` an earlier
slot's digest is still valid (the current one failed or is not made yet), or
none is valid and nothing failed (`not_generated_yet`, `expired`); `error` /
`no_evidence` the newest slot failed / had nothing to read and no digest is
valid.

### The grade

`core/grade.py`, pure: A = BUY + bullish or SELL + bearish; C = BUY + bearish
or SELL + bullish; B otherwise with the reason `neutral`, `no_digest`,
`disabled`, `expired`, `no_evidence`, `error` or `bad_sources` (A: `agrees`, C:
`against`). The digest used is the newest `ready` one valid at the decision
(`generated_at <= decision < expires_at`); without one, the newest slot made
before the decision, however old, says why the grade is B (so a digest that
ran out hours ago gives `expired`, never `no_digest`; `no_digest` only when no
slot at all was made before the decision). The page's `stale` /
`expired` reads the same way. The live feed grades a sent
signal when it decides it (announced and late signals at that moment; a
replayed one from the journal when it is there, else at its candle's close),
keeps the grade by signal id and hands it to the journal with the row
(`grade`, `grade_reason`, `digest_id`, `graded_at`; written once, never
updated). The card, the signal log, `/api/state`, `/api/outcomes`, the
browser notification, the alert text and the email all show that one value; a
later digest never changes it, and a restart shows the stored one. The grade
never changes a side, a level, the validity, a filter or the news window
(tested: decisions with and without a digest are identical).

A failed request shows the panels' usual error line with «Дахин оролдох» and the
previous answer under it; it is asked again after the server's Retry-After or 30 s.

## Next swing (`GET /api/swing`)

`core/swing.py`'s state for the last closed M15 candle of the feed, cached
until the next candle closes. It never creates, changes or blocks a signal.

```
{
  "available": true,
  "state": "up" | "down" | "wait",
  "analysed_at": int,                # close time of the analysed M15 candle
  "candle_time": int,                # its open time
  "timeframe": "M15", "higher_timeframe": "H1",
  "h1": {"state": "up" | "down" | "range", "highs": [pivot], "lows": [pivot]},
  "last_close", "atr",
  "support": pivot | null, "resistance": pivot | null,
  "breaks": [{"direction", "level": pivot, "time", "at", "atr", "retest_time", "retest_at"}],
  "confirm_levels": [pivot],         # up: resistance; down: support; wait: both (draw on the chart)
  "invalidate_level": pivot | null,  # up: last H1 higher low; down: last H1 lower high
  "reasons": [{"code": "h1_structure" | "m15_break" | "m15_retest" | "m15_resistance" | "m15_support",
               "data": {...}}],
  "agreement": null | {"side", "signal_time", "f1": bool, "f2": bool, "experimental": true},
  "experimental_filters": true, "decides_signals": false
}
pivot = {"kind": "high" | "low", "time": int, "price": float, "confirmed_at": int}
```

`agreement` is there while the card shows a valid signal: whether the
experimental filters F1 (swing state agrees with the side) and F2 (F1 and a
recent retested break in that direction) would have kept it, judged on the
candles closed by its signal time. `{"available": false, "reason":
"no_candles" | "not_enough_candles", ...}` before the feed has candles.

## Backtest (`GET /api/backtest`)

The dashboard part of `data/backtest_summary.json`
(`TRADEPILOT_BACKTEST_SUMMARY_PATH`, written by `python -m
backend.scripts.backtest`), re-read when the file changes; `{"available":
false}` without a readable file.

```
{
  "available": true, "label", "generated_at", "rules_version", "engine",
  "status": {"current": "experimental", "F1": "experimental", "F2": "experimental"},
  "experimental": ["F1", "F2"],
  "data": {"source", "first", "end", "candles", "holes", "sent_signals"},
  "cut": {"time": "2026-08-11 09:00", "index": 23332},     # first 70% / last 30%
  "hours_model": str,                                       # assumed broker hours (label)
  "costs": [{"usd_per_oz": 0.13, "label": ...}, ...],       # each with its label (measured / estimated)
  "periods": {"whole", "first_70", "last_30"},
  "results": {"current" | "F1" | "F2": {"0.00" | "0.13" | "0.30" | "0.60": {"whole" | "first_70" | "last_30":
              {"trades", "n_closed", "wins", "losses", "win_rate", "win_rate_ci", "avg_net_r",
               "avg_net_r_ci", "avg_net_r_ci_days", "profit_factor", "total_net_r", "max_drawdown_r",
               "longest_losing_streak", "hold_hours_median", ...}}}},
  "gate_rule": str,
  "gate": {"<variant>": {"<cost>": {"closed_last_30", "avg_net_r", "met", "interval": "includes 0" | ...,
            "enough_trades", "positive", "reference_only"}}},
  "sensitivity": {"cost": 0.3, "variant": "current",
                  "delay_last_30": {"<rule label>": {"trades", "n_closed", "win_rate", "win_rate_ci",
                                     "avg_net_r", "avg_net_r_ci", "avg_net_r_ci_days", "max_drawdown_r"}},
                  "m1_ties": {"current|0.30|whole" | "current|0.30|last_30": {... , "both_touched",
                              "changed_sl_to_tp"}},
                  "measured_delay": {"median_s", ...}}
}
```

## Market analysis (`GET /api/analysis?window=30m|1h|4h`, 2026-12-07)

The «Зах зээлийн шинжилгээ» panel beside the chart (backend/app/analysis.py over core/structure.py
and core/levelprob.py). It never creates, flips, blocks or grades a signal.

- Candles: the server's own candle stores (the chart's, "Chart timeframes"): M1, M5, M15, M30, H1,
  H4, D1 as far as the source gives or builds them. Closed candles only (the forming candle and a
  candle whose final values are not confirmed yet are left out), and only those after the newest
  hole (never across one; the same window `train_levelprob` builds its levels from). A timeframe
  with fewer than 100 of them, or one the source cannot give, is listed with `supported: false` and
  the reason.
- Structure from confirmed swings (k = 2): a swing counts from the close of the k-th candle after
  it (`confirmed_at`), a zone from its `known_at`; nothing is used before it was knowable.
- Worked out on a thread of its own while the live feed runs (a check every 5 s; a timeframe is
  asked again only when its next candle is due, worked out again only when its closed candles
  changed); a request only reads the last answer. A candle that is due by the clock but not listed
  as closed yet (the feed polls every 2 s; a stream-closed bar waits for REST) is asked for on every
  check for 60 s (`GRACE_SECONDS`), only then less often (a quarter of the timeframe, 5 s to 300 s);
  a timeframe whose next candle is still missing 60 s after it closed is marked `stale`. Never inside
  the feed's loop: /api/candles, /api/state and the streams never wait for it, and its failure never
  reaches them.
- Targets: the nearest untaken confirmed swing high or non-broken bearish-zone low strictly above
  the price (`up`) and the nearest untaken swing low or non-broken bullish-zone high strictly below it
  (`down`), from M15 swings and zones (a swing that a closed candle reached after its confirmation is
  no target). A set is made once per closed M15 candle, only while the feed is `ok` and at most 60 s
  after the candle closed (`TARGET_MAX_AGE`); later, the candle gets no set of its own and the last
  one stays, with its own `computed_at`. A set is the one a training example has for that close
  (review 2026-12-07, round 2): levels known at the close (`levels_as_of`), the price is that M15
  candle's close (`price_at_computation`, which also gives the distances and x; the feed's price when
  the set was made is `price_live`, for display only), and the window is `[levels_as_of,
  levels_as_of + window)` with the market-hours test on that window: the same minutes, price and
  population as `train_levelprob`'s example at t = levels_as_of. The set is made a few seconds after
  the close, so its first seconds may have traded already, exactly as in training. Until this fix the
  window started at the first whole minute after the computation (a review measured on history: the
  model's Brier 3.2% / 1.7% / 1.0% worse for 30 min / 1 h / 4 h against those labels, and about 245
  trained decisions, some 480 examples, per window length marked market-closed live). A set's levels,
  price and window are never changed afterwards; the next M15 close makes the next set (so the set on
  show is replaced every 15 minutes, for every window). A side whose outcome is decided shows no
  percentage (review round 3): on every check, the one that makes the set included, a side is
  `reached` once a closed M1 candle that opened in `[window_start, now)` traded at or beyond it
  (`levelprob.first_reach`: the rule of the settlement and of `levelprob.hit`, on the minutes so far),
  or once the feed's fresh price (`ok`; its time is the check's less the tick's `age`, and only inside
  the window) was at or beyond it; such a touch is kept for the set when the price comes back. Then
  `prob` is null, `shown` false, `reason` / `why` "reached", `reached_at` the open time of that M1
  candle (or the price's time), `reason_mn` «Үнэ энэ түвшинд хүрсэн: үр дүн тодорхой болсон тул
  магадлал харуулахгүй»; every other side has `reached_at` null. The logged prediction rows stay exactly
  as made at the close (they are scored from the close). A review measured on the history that about
  23% of the targets shown were reached within the 15 minutes a set is on show, and their percentage had
  stayed up for two thirds of that time. Once its window has ended, a set still on show is `expired` and
  every side not reached has no percentage (`reason` "window_ended", «Цонх дууссан: энэ магадлал
  хуучирсан»): its outcome is decided. Under status "error" or "insufficient" no set is shown (`targets`
  null). While
  the live feed runs every set is kept as shown (table `target_sets`, 7 days), market-closed windows
  too, so after a restart within the same M15 candle the kept set of every window is shown again,
  never a new one.
- Probabilities: only from the fitted model file `data/levelprob_model.json`
  (`TRADEPILOT_LEVELPROB_MODEL_PATH`, written by `python -m backend.scripts.train_levelprob --lookback
  1500`, re-read when it changes; a file that fails `levelprob.check_model` (model version 2), or was
  fitted under another level rule (`level_rule` must be `levelprob.LEVEL_RULE`: untaken swings, windows
  the market is open through), under other market hours (`hours` must be `core.sessions.HOURS_LABEL`: the
  examples are the windows open under those assumed hours, and the server marks `market_open`, hides
  percentages and logs live rows by its own; a change of core/sessions.py changes that label and needs a
  retraining), on levels of another timeframe, another k, another window of candles or another feed, is
  not used). The window is the one the server builds its levels from:
  `min(1500, TRADEPILOT_HISTORY_CANDLES)` (the feed keeps that many M15 candles; `model.lookback`). The
  trainer's `--lookback` defaults to 1500 and never reads .env; with fewer history candles, train with
  `--lookback` equal to them, else the file is refused (`invalid_model`). A probability is shown only where its distance
  bin (x = distance / ATR14(M15)) had at least 200 training examples AND the window's walk-forward
  Brier skill is at least 0; otherwise `prob` is null, `reason` "insufficient" and `reason_mn`
  «Магадлал тооцоход өгөгдөл хүрэлцээгүй» (`why` says which part failed: no_model, no_skill,
  few_examples, side_required, ...; `reason` and `why` are "market_closed" for a window the market is
  closed in, "window_ended" for an expired set). `up` and `down` are separate probabilities: they need
  not add up to 100%. No AI confidence is used anywhere.
- Live record: while the live feed runs, each set whose window the market is open through is written
  once per M15 candle and window to `data/level_predictions.db` (`TRADEPILOT_LEVEL_PREDICTIONS_PATH`,
  its own SQLite file, table `predictions`: one row per side with computed_at, window, target, the
  probability shown or NULL, x, model_trained_at, then hit / miss). A row is
  settled after its window from the M1 candles of the same feed that open in
  `[window_start, window_end)` (`window_start` = `levels_as_of`, the trainer's t, and `price` = the
  M15 close: the same label as a training example). A window with a missing minute is `excluded` (gap), one whose M1
  candles are no longer kept, or never came within a day, `excluded` (no_m1): nothing is guessed. The
  live record is reported apart from the model's backtest record, counts this feed's rows only, and
  only the rows made under the current model file (`model_trained_at`): a retrained model starts a
  record of its own; `other_models` says how many settled rows of other models are not counted.
  Beside the raw Brier score it gives the live skill against the current model's own base rate
  (`brier_reference`: that window's `climatology` given to every scored row, as the walk-forward
  record's reference; `skill` = 1 - brier / brier_reference) with a 95% interval from resampling whole
  UTC weeks (Monday-based, by window start; 2000 draws, seed 0), because neighbouring rows overlap (a
  4 h window spans 16 sets, two sides each) and the counts overstate the evidence. The interval
  (`skill_lo`, `skill_hi`) is given only from 8 weeks on (null before: with 2 to 7 week blocks a
  percentile bootstrap is no 95% interval; with 2 it only spans the two weekly skills) and is
  approximate even then (a block bootstrap tends to be too narrow with few blocks). Reading rule, fixed
  on 2026-12-07 before any live row existed (`levelprob.LIVE_MIN_WEEKS` 8, `LIVE_MIN_SCORED` 2000): a
  window's live record is read only once it has scored rows in at least 8 different weeks and at least
  2000 scored rows; then `verdict` is "confirmed" when the interval's lower end is above 0, else
  "not_confirmed". Before that `verdict` is null: no conclusion.
  Calibration beside it (2026-12-21, descriptive only, with or without a base rate; `analysis.live_calibration`): over
  the same scored rows, `mean_prob` (the mean probability shown), `reached_share` (the share of those targets reached,
  `scored_hits` / `scored`) and `calibration_gap` = reached - shown, each rounded to 6 places (null without a scored
  row); `closes` is how many distinct M15 closes the scored rows come from (two sides of one set overlap). The gap's
  95% interval (`gap_lo`, `gap_hi`) resamples whole weeks with the very draws of the live skill (2000 draws, seed 0)
  and is given only from 8 weeks on (`LIVE_MIN_WEEKS`; null before), approximate as the skill's. No verdict: the
  reading rule above is unchanged. On 2026-12-21 (one model, 2 to 3 weeks): 30 min shown 31.0%, reached 28.7% (n = 442,
  221 closes); 1 h 40.8% / 36.4% (434, 217); 4 h 63.1% / 57.7% (404, 202).
- Smart Money Concepts layers (2026-12-08, the owner's request; view only, core/smc.py): every supported
  timeframe row has `smc`, the newest few objects of each kind knowable by the row's `as_of`: `breaks`
  (BOS / CHoCH, newest 10), `order_blocks` (the newest 10 holding ones plus at most 10 broken ones met before
  the 10th holding one, as core.smc's `max_items`; up to 20), `fvgs` (fair value gaps: the same rule with not
  filled / filled; up to 20), `liquidity` (pools: equal highs / lows, the previous New York day's high / low,
  the Asian range high / low; up to 20, see below) and `sweeps` (stop-loss hunts / false breakouts; newest
  10), each list oldest first by `known_at`. They are worked out with the structure: on the same closed
  candles after the newest hole, with the same confirmed swings (k = 2) and ATR14 and the same `as_of`, only
  when the closed candles changed, never with the forming candle; nothing with a `known_at` after `as_of` is
  ever shown (core.smc never makes one; the service drops it as a last guard), and a later state (`state_at`,
  `swept_at`) is never after `as_of`.
  The view's own rules (analysis.smc_block; core.smc's definitions stay as research/2026-12-08-smc measured
  them, its extra options are off by default):
  - Broker hours. The feed trades 24/7, the MT5 broker does not (core.sessions: the weekend and the 17:00-18:00
    New York break). An object is left out when a candle that decides it opened while the broker is closed: a
    break by its breaking candle, an order block by its break's candle and its own candle, a gap by its three
    candles, a sweep by its sweeping candle and the one that closed back, an equal highs / lows pool by its
    confirming candle and its first pivot. This happens before the newest few are picked. Such candles also
    neither make a day / Asian range nor sweep a level (core.smc `broker_hours`), so a Friday PDH is not
    "swept" by weekend trading. BOS / CHoCH names still follow core's sequence of every break.
  - PDH / PDL only of the newest New York day ended by `as_of` (the previous day); older days' are left out.
    M1 takes them from the M5 row's candles (1,500 M1 candles cover only 25 h) and H4 from H1's (UTC-aligned
    H4 candles straddle the day's 17:00 New York bounds and make no day levels; core.smc `day_candles`); their
    `swept_at` comes from the row's own candles, and from the other row's for the time the row's candles do
    not cover. The source row is worked out first in a check; without it (not supported) the row's own candles.
  - One pool per level: pools of the same side, price and `swept_at` are listed once, the PDH / PDL before an
    Asian level before equal highs / lows, the others' kinds in `also_kinds` (e.g. a day's high made in its
    Asian session: `pdh` with `also_kinds` `["asian_high"]`); one sweep per side, level and candle.
  - The liquidity list: the previous day's PDH / PDL (swept or not), the nearest holding (not swept) pool on
    each side (the lowest buy-side, the highest sell-side one: a holding pool lies beyond every price since it
    was known), then the newest holding pools up to 12 in all and the newest swept ones up to 8 in all; pools
    known at one moment (a day's PDH and PDL, an Asian high and low) go in together or not at all.
  - Fields the page never reads are not sent: `reason_mn`, `label`, `label_mn` and `tf` (the row has `tf`; the
    page names kinds itself).
  The answer's `kill_zones` are the ICT kill zones in New York time with US daylight saving time
  (core.sessions): Asian 20:00-00:00, London 02:00-05:00, New York 07:00-10:00, in UTC seconds, each
  {name, start, end}, from 63 UTC days before today's start (the H1 chart's 1,500 candles) to two days after
  it (the next 24 h), made once per UTC day; a schedule, not data, so future zones are no look-ahead. None of
  it creates, flips, blocks or grades a signal or touches the targets; SMC is popular but unproven (the
  measured rules: docs/reports/2026-12-08-smc-research.md, from research/2026-12-08-smc). An SMC failure costs these layers only: the row's `smc` is null
  (all or nothing per timeframe) or `kill_zones` is null, logged, and the structure, zones, targets, status
  and the chart are unchanged; without core/smc.py at all both are null. `smc` is also null on a row that is
  not supported. Null is never "none found": an empty list is.
  Size (measured 2026-12-08 on 1,500 real Binance candles per timeframe): about 127 KB in all instead of
  55 KB without the layers: about 6-11 KB per supported row (65 KB for the seven rows) plus about 8 KB of
  kill zones (141); with the tests' synthetic candles 97 KB instead of 54 KB. There is no compression. The
  page asks for it every 60 s and after candle closes; working the layers out takes about 2-11 ms per
  timeframe.

```
{
  "status": "ready" | "stale" | "insufficient" | "error",
  "window": "30m" | "1h" | "4h",
  "updated_at": int,                       # when the answer was made (the feed's clock; moves on every check)
  "last_fresh_at": int | null,             # the last check with the feed ok and the newest M15 candle in time
  "source": {"source", "symbol"},
  "price": float | null,                   # the feed's price at updated_at (null while the feed is down)
  "feed": "ok" | "late" | "down" | "starting",
  "level_timeframe": "M15", "k": 2,
  "timeframes": [{
    "tf": "M1" | "M5" | "M15" | "M30" | "H1" | "H4" | "D1",
    "supported": bool,
    "reason": null | "not_available" | "unavailable" | "too_few_candles" | "hole" | "error",
    "reason_mn": str | null,
    "candles": int,                        # closed candles used: those after the newest hole
    "as_of": int | null,                   # close time of the newest closed candle
    "gaps": int,                           # breaks among all closed candles the store gave
    "stale": bool,                         # the newest request failed, or the newest candle is overdue (60 s)
    "structure": {"state": "up" | "down" | "sideways" | "insufficient", "reason", "reason_mn",
                  "last_highs": [swing], "last_lows": [swing]},
    "support": zone | null, "resistance": zone | null,   # core.structure.nearest at "price"
    "zones": [zone],                       # up to 24: the newest 12 holding (untouched / tested) and 12 broken
    "smc": null | {                        # view only; null: not supported, the SMC layers failed, or no core/smc.py
      "as_of": int,                        # = the row's as_of: everything below was knowable by then
      "breaks": [break], "order_blocks": [order_block], "fvgs": [fvg], "liquidity": [pool], "sweeps": [sweep]
    }
  }],
  "higher": {"H1": state | null, "H4": state | null, "D1": state | null},
  "conflict_mn": str | null,               # e.g. «H1 өсөх бүтэцтэй, M5 дээр богино хугацааны бууралт үргэлжилж байна»
  "kill_zones": null | [kill_zone],        # 63 UTC days back to two ahead, oldest first; null when they failed
  "targets": null | {                      # null under "error" / "insufficient"
    "window", "computed_at", "candle_time", "levels_as_of",
    "price_at_computation",                # the M15 close at levels_as_of (the trainer's price)
    "price_live": float | null,            # the feed's price at computed_at, display only
    "atr", "window_start", "window_end",   # window_start = levels_as_of
    "model_trained_at", "logged": bool, "market_open": bool,
    "expired": bool,                       # the window has ended: no percentage on either side
    "up": target | null, "down": target | null
  },
  "model": {"available": bool, "reason": null | "no_model" | "invalid_model", "trained_at", "data_range",
            "tf_for_levels": "M15", "k": 2, "level_rule": str, "hours": str, "lookback": int,
            "display_rule": {"min_bin_n": 200, "min_skill": 0.0},
            "metrics": {"30m" | "1h" | "4h": {"n_test", "n_folds", "folds_with_skill", "purge_s", "brier",
                        "brier_climatology", "skill", "base_rate_test", "eligible", "climatology",
                        "sides": "pooled" | "split", "bins_shown"}},
            "reliability": {"30m" | "1h" | "4h": [{"lo", "hi", "mean_predicted", "observed", "count"}]}},
  "live_record": {"30m" | "1h" | "4h": {"settled", "hits", "brier", "scored", "pending", "excluded", "since",
                                        "model_trained_at", "other_models", "brier_reference", "skill",
                                        "skill_lo", "skill_hi", "weeks", "min_weeks", "min_scored",
                                        "verdict": null | "confirmed" | "not_confirmed",
                                        "scored_hits", "closes", "mean_prob", "reached_share",   # calibration
                                        "calibration_gap", "gap_lo", "gap_hi"}}                  # (2026-12-21)
}
swing  = {"kind": "high" | "low", "time", "price", "confirmed_at"}
zone   = {"side": "bullish" | "bearish", "tf", "low", "high", "swing_time", "known_at", "reason_mn",
          "invalidation", "state": "untouched" | "tested" | "broken", "state_at"}
target = {"price", "kind": "swing_high" | "swing_low" | "zone", "label_mn", "known_at", "distance_usd",
          "distance_pct", "x", "prob": float | null, "n_examples", "shown": bool,
          "reason": null | "insufficient" | "market_closed" | "window_ended" | "reached", "why", "reason_mn",
          "reached_at": int | null}       # when the price reached it inside the window (reason "reached")
# The SMC objects (core/smc.py to_dict without reason_mn, label, label_mn and tf; its module text has the exact
# rules; times UTC seconds, known_at = the close of the candle that made it knowable):
break       = {"kind": "bos" | "choch", "direction": "bullish" | "bearish", "level",   # the swing price broken by a CLOSE
               "swing_time", "time", "known_at"}                                    # time: the breaking candle
order_block = {"direction": "bullish" | "bearish", "low", "high", "candle_time",       # the last opposite candle before the leg
               "known_at", "state": "untouched" | "tested" | "broken", "state_at"}   # known_at = its break's
fvg         = {"direction": "bullish" | "bearish", "low", "high", "time",              # time: the middle candle
               "known_at", "state": "open" | "partly_filled" | "filled", "state_at"} # known_at: the third candle's close
pool        = {"side": "buy" | "sell", "price", "known_at", "swept_at": int | null,    # swept_at: close of the first wick through
               "kind": "equal_highs" | "equal_lows" | "pdh" | "pdl" | "asian_high" | "asian_low",
               "start_time": int | null, "count",                  # start_time: the (first) candle that made the level
               "also_kinds": [kind]}                               # other pools at the same level, merged into this one
sweep       = {"side": "buy" | "sell", "pool_kind", "level", "extreme", "time",        # time: the candle whose wick passed
               "known_at", "direction": "bearish" | "bullish"}                      # known_at: the close back inside
kill_zone   = {"name": "asian" | "london" | "new_york", "start", "end"}                # only when the assumed hours have
                                                                                    # the market open at its start
```

`status`: "error" while there are no M15 candles to work on; "insufficient" with fewer than 100
closed M15 candles after the newest hole (no targets); "stale" when the feed is not `ok`, the newest request for M15
candles or the last check failed (the last good answer is shown), the next M15 candle is still not
listed 60 s after it closed, or the last check is older than 60 s; else "ready". `market_open` false:
the window touches hours spot gold is closed under the assumed hours (`core.sessions`), so its sides
show no probability (`reason` "market_closed", «Энэ цонх зах зээл хаалттай байж болох цагтай давхцаж
байгаа тул (ойролцоо цагийн хуваарь) магадлал харуулахгүй»: "may be closed", as the hours are an estimate
and one closed minute is enough) and the set is not logged (`logged` false). `targets` may belong to an earlier M15 candle while the feed was not `ok` at the
newest close (see its `computed_at`); once its window is over it is `expired`. `live_record.brier`
covers the settled rows whose probability was shown (`scored`); null without any. Bytes are made
once per check, window and status.

### The panel on the page (`frontend/static/app.js` "«Зах зээлийн шинжилгээ»", 2026-12-07)

One card «Зах зээлийн шинжилгээ» («Туршилтын») on «Шууд самбар»: in the right column under the signal card on a
desktop, with «Дараагийн мэдээ» and «Сүүлийн дохио» (`.live-lower`) in the left column right under the chart. The
signal card and this card share one grid item (`.live-right`) spanning both rows (the workspace grid: "chart right"
/ "lower right", rows auto 1fr), so the chart's row is the chart's height and the lower cards start right under it
however tall the right column grows (review round 2: the earlier three-row grid opened 313 px under the chart at
1920x1080 and 502 px with a stale box). Up to 1100 px, phones included, one column in the page order: chart, signal card, this card, the lower cards
(the visual order is the DOM order, so keyboard and screen-reader order match the screen; the signal card stays
right under the chart). No nested menus. The page works out no structure, zone or probability of its own: everything
comes from the answer, checked first (`status`, `window` = the one asked for, `updated_at`, `timeframes` rows
with `tf` and `supported`, `targets` null or an object); another shape is a failure, never empty.

- Under the title: «Шинэчилсэн HH:MM · үнэ 4203.10 · Binance XAUUSDT» (`updated_at`, `price`, `source`); for a
  "stale" answer «Сүүлд амжилттай HH:MM» instead (`last_fresh_at`, else the M15 row's `as_of`), never the time of
  a check that found the feed down.
- Top: «Том зураг» with H1 / H4 / D1 (`higher`: «Өсөх», «Буурах», «Хажуу», «—» when not worked out) and «Ойрын
  бүс (M15)»: the nearer of the row's support and resistance to the price, its range, state and distance («үнэ
  бүсийн дотор», «үнээс 9.30 доор / дээр») and the zone's `reason_mn`. The timeframe is the chart's interval
  when the server analyses it, else M15. Without a current price (the feed down: `price` null, every support and
  resistance null) it says «одоогийн ханш алга тул тооцоогүй», the cells «ханш алга» and a row click «…: одоогийн
  ханш алга тул ойрын бүсийг тооцоогүй.»; «алга» only when there is a price and no holding zone on that side.
- Middle: «Интервал бүрийн бүтэц», one row per timeframe M1 … D1: «Интервал | Бүтэц | Ойрын дэмжлэг | Ойрын
  эсэргүүцэл | Товч үндэслэл» (the chart's interval; «Хугацааны цонх» below is the targets' window). A support shows its top edge, a resistance its bottom edge (the price where it
  begins), each with its state («Хүрээгүй», «Шалгасан», «Эвдэрсэн», class `analysis-zone-state`, never the signal
  card's `zone-state`; the full range in the cell's title). «Бүтэц»
  is «Тооцоогүй» for `supported: false` and «Хүрэлцээгүй» for too few swings; both rows are dimmed. «Товч
  үндэслэл» is short so the table fits the 380 px column: the structure codes in words («оргил ↑, ёроол ↑»,
  `eh` / `el` as «=»), the swings confirmed against the two needed («оргил 1/2, ёроол 2/2»), or why there is
  none («лаа 42/100», «тасалдал · лаа 60/100», «эх сурвалжид алга», «лаа ирээгүй», «тооцоолох алдаа»); the
  server's full sentence is the cell's title, and the line under the table gives it for the chart's interval
  («M15: Өсөх бүтэц: …»). The chart's interval is marked «графикт», a row whose newest candle request failed
  «хуучирсан». Then `conflict_mn` in a warning box.
- A row (its interval is a real button with `aria-pressed`; the row takes clicks too) switches the chart to that
  interval and highlights the row's nearest support and resistance on it (drawn stronger, and kept inside the
  price range), saying so in a status line («График H1 руу шилжлээ: ойрын дэмжлэг, эсэргүүцлийг тодруулав.»).
  The same row again, on its interval, takes the highlight off. An interval the chart cannot show for this
  source is refused in words. The highlight follows the row's nearest zones in each new answer, and so does
  the row's message (`analysisRowMessage`): when the feed goes down and the row has no nearest zones it says
  «График M15 дээр: одоогийн ханш алга тул ойрын бүсийг тооцоогүй.», and again «…ойрын дэмжлэг, эсэргүүцлийг
  тодруулав.» when they come back. Another interval
  from any other control (the interval menu, a signal) takes the highlight and the row's message away
  (`analysisIntervalChanged`), so a row is pressed only while the chart shows its interval. The table's scroll
  region (role region, tabindex 0) keeps the keyboard focus and its sideways scroll when the card is drawn again.
- Bottom: «Зорилт ба хүрэх магадлал» with the window «30 мин / 1 цаг / 4 цаг» (apart from the chart's interval;
  remembered in this browser as `tradepilot.analysis.window`, 1 цаг by default), «Тооцсон 16:30:05 · M15
  хаалтын үнэ … (тэр үеийн ханш …) · цонх 16:30–17:30», and the targets «Зорилтот үнэ | Хүрэх магадлал | Үнэ хүртэлх зай | Түүхэн
  жишээний тоо», one row up («Дээд») and one down («Доод»). A probability only where `shown` is true and `prob`
  is a number from 0 to 1, in whole percent and never «0%» or «100%» («<1%», «>99%»); else «Магадлал тооцоход
  өгөгдөл хүрэлцээгүй» (with «(энэ цонхонд загвар энгийн давтамжаас сайн биш)» when `why` is no_skill), the
  market-closed words, «Хүрсэн HH:MM» for a side the price reached inside its window (`reason` "reached",
  `reached_at`; its distance column shows «—», the server's `reason_mn` is the cell's title; also once the
  window is over), or «Цонх дууссан» for the other sides of a set whose window is over (`expired`, or the
  page's clock past `window_end`; a line says so and the table is dimmed). Under "insufficient" or "error" no
  table is shown even when a set comes along. Up and down are separate numbers. The distance («12.40 USD»,
  «үнийн 0.29%») is a column of its own, small and muted with a rule before it, never in the probability's
  style. A side without a level: «Үнээс дээр (доор) батлагдсан түвшин алга». A level 5 ATR or more away (`x`
  ≥ 5, always in the open-ended 3+ ATR bin) gets «маш хол түвшин: ийм зайд түүхэнд үүнээс ч цөөн удаа хүрсэн»
  under its percentage: on the walk-forward test rows such levels were reached less often than the bin's
  average in every window (docs/reports/2026-12-07-level-probability.md). The probability's column title
  says the number is the whole day's average (New York 08–10 and 18–21 more often, 12–17 less often) and the
  count's title that it is the whole bin's count.
- A target row (its price is a button with `aria-pressed`) draws a dashed price line at the target («Зорилт ↑» /
  «Зорилт ↓», width 1, the candles' teal / rose, its price on the axis, kept inside the price range); the same row
  again removes it. The line follows that side to the next M15 set, and so does the click's message (the new
  price, or «Дээд зорилт: энэ удаагийн багцад түвшин алга.»); a side without a level has none. While
  another window loads or has failed (no target row to click) no line is drawn; it comes back with that window's
  answer, still picked.
- Two record lines, never blended (illustrative numbers): «Загварын түүхэн шалгалт (1 цаг, сар бүрийг өмнөх
  саруудаар сургаж шалгасан): давуу байдал +0.36 (алдаа энгийн давтамжийнхаас 36%-иар бага) · шалгасан жишээ … ·
  сургасан …» from `model.metrics` (a negative skill: «(энгийн давтамжаас муу): хувь харуулахгүй»; or «Магадлалын
  загвар хараахан сургаагүй: хувь харуулахгүй.» / the invalid-file words) and «Шууд бүртгэл (энэ сервер, одоогийн
  загвар, 1 цаг; түүхэн шалгалтаас тусдаа): 12 шийдэгдсэн · 7 хүрсэн · алдаа (Brier, бага нь сайн) 0.180 (12
  магадлалтай) · давуу байдал +0.12 (…), 3 долоо хоног · хүлээгдэж буй 3 · хассан 1 · өмнөх загварын 5
  зорилтыг энд тооцоогүй» from `live_record` (the current model's rows only; «одоогийн загвар» when
  `model_trained_at` is set, the last part when `other_models` > 0). The week-block interval is shown only
  from `min_weeks` weeks on, as «…, 95% (ойролцоо): +0.04…+0.21, 9 долоо хоног» (the server gives none before;
  a stray one sent along with fewer weeks is not shown). Under it the reading rule in words, with how far the
  record is: «Дүгнэлт хараахан хийхгүй: үүнд 8 долоо хоног, 2,000 магадлалтай зорилт хэрэгтэй; одоогоор 3
  долоо хоног, 1,840 зорилт.» (`weeks`, `scored`; never «… зорилт хүрээгүй», which reads as "targets not hit"
  right under «7 хүрсэн») until `verdict` is set, then «Дүгнэлт: … батлагдлаа» / «… батлагдсангүй», always with
  «Дараалсан зорилтын цонх давхцдаг тул тоо нь бодит нотолгооноос их мэт харагдана.»
- The calibration line «Нийцэл» (2026-12-21; `p.analysis-calibration`), between «Шууд бүртгэл …» and the reading rule,
  for the window on show, on this card only («Судалгаа» is unchanged): «Нийцэл: дунджаар {mean_prob} гэж харуулсан,
  үүнээс {reached_share} нь хүрсэн ({gap}; n = {scored} магадлалтай зорилт, {closes} M15 хаалт) · {interval}.». The gap,
  g = round(`calibration_gap` x 1000) / 10: «4.4 нэгж хувиар бага», «… нэгж хувиар их» or
  «зөрүүгүй» (the gap in percentage points); the interval «зөрүүгийн 95% (ойролцоо, долоо хоногоор): {lo}…{hi} нэгж хувь» (signed, one decimal) when
  the server gives both bounds, else «зөрүүгийн интервал тооцоогүй: 8 долоо хоногоос өмнө өгөхгүй» (`min_weeks`; without
  it the number is left out). Today, 1 h: «Нийцэл: дунджаар 40.8% гэж харуулсан, үүнээс 36.4% нь хүрсэн (4.4 нэгж
  хувиар бага; n = 434 магадлалтай зорилт, 217 M15 хаалт) · зөрүүгийн интервал тооцоогүй: 8 долоо хоногоос өмнө
  өгөхгүй.». Shown only when the three numbers are there and `scored` > 0 (an older server sends none: no line); the
  closes part only when `closes` > 0. No verdict.
- Visible notes (not in a tooltip): the probability is a walk-forward-checked frequency, not an AI confidence;
  up and down need not add up to 100%; it is the whole day's average (New York 08–10 and 18–21 more often,
  12–17 less often: the reports' "By time of day"); closed candles and confirmed swings only; a new set at every
  M15 close, and a set once shown is never changed; a level reached inside its window shows «Хүрсэн HH:MM»
  instead of a percentage; not a signal, not advice. The chart legend's target line: «Зорилт ↑ / ↓:
  шинжилгээний зорилтын мөр дээр дарахад тасархай шугам» with a teal and a rose swatch (a timeframe row draws
  no line).
- States: «Ачаалж байна» before the first answer; never answered and a failure: an error line with «Дахин
  оролдох» (503 `analysis_unavailable`: «Сервер шинжилгээг хараахан гаргаж амжаагүй байна (503).»); an earlier
  answer and a failure: it stays, dimmed, under «Хуучирсан · сүүлд амжилттай HH:MM» (the page's last success);
  `status` "stale": «Хуучирсан · сүүлд амжилттай HH:MM» with `last_fresh_at` (else the M15 `as_of`) and why (the
  feed late / down / starting, else «Сервер шинжилгээг шинэчилж амжаагүй.»), dimmed; "error": «Шинжилгээ бэлэн
  биш (M15): <the M15 row's reason_mn>. Зорилт, магадлал тооцоогүй.»; "insufficient": «M15 дээр (тасалдлаас хойш)
  хаагдсан лаа 100-аас цөөн (19/100) тул зорилт, магадлал тооцоогүй.» by the M15 row's reason (hole or too few);
  each with «Дахин оролдох».
- On the chart, the zones of the interval on screen (M1, M5, M15, M30, H1, H4, D1; none on another interval, and
  none while an interval loads) as translucent ranges under the candles, drawn by a series primitive on the
  candle series (zOrder "bottom", canvas only: no element, no inline style): filled from `known_at`, the moment
  the zone could be known, with a thin dotted outline back to its pivot candle (`swing_time`); to the right edge
  while it holds, to the close that broke it (`state_at`) once broken, fainter. Untouched zones have solid edges,
  tested and broken ones dashed; the state is written on each holding zone («Өсөх бүс · Шалгасан»), never on a
  broken one (up to 12 of them a frame would write over the holding zones' words). Broken zones are drawn
  first, the highlighted on top; an older answer draws them at half strength. The drawing runs under try / catch,
  so a failure costs that frame's zones and never the candles. The chart legend names the zones and the target
  line.
- Requests: GET `/api/analysis?window=…` through `runPanelJob` while «Шууд самбар» shows: every 60 s, 5 s after
  each M15 close, again every 10 s (6 times at most per close) while the answer's M15 `as_of` does not hold the
  close the ticks showed, and at once for another window (also while an older request is on its way; only the
  newest request's answer is taken, so a late answer never wins). The last answer of each window is kept:
  choosing a window again shows its targets at once when it holds the same target set (`computed_at`,
  `candle_time`) while the new one comes: the whole kept answer when it is not older than the one on show, else
  only its targets inside the newer answer (timeframes, price, meta and the last-success time never go back).
  The card's two parts are each drawn again only when what they show changes (`analysisViewKeys`): the status
  line, the top and the timeframe table (`#analysis-body`) by the answer without `updated_at` (and without
  `last_fresh_at` unless "stale"), the page's last success only while the latest request failed; the targets
  and the records (`#analysis-targets`) by the set, the window, the status, the records and whether the set's
  window is over by the page's clock (so «Цонх дууссан» comes in time also while the requests fail or the
  server's thread serves one cached body). A poll that changes only the check's time redraws nothing, so a
  reader's selection of a target price, a tooltip or a screen reader's place stays; a new price redraws the
  body (the nearest zone's distance), never the target rows (their distances are from the M15 close). The meta
  line and the status message are set on their own. The zones' list is made once per answer or interval
  and the primitive maps up to 24 boxes per frame (12 holding, 12 broken). A failure is this panel's only:
  the chart, the candles and the streams never wait for it.

## The prediction ledger (`GET /api/ledger`, `GET /api/ledger/latest`, 2026-12-20)

«Таамаг» on «Шууд самбар» and «Таамгийн бүртгэл» on «Судалгаа». At every closed M15 candle the server writes, once,
what each model says about the price 15 min, 1 h, 4 h and 24 h ahead; after each horizon it records, once, what the
same feed's closed candle really did; it scores each model beside a climatology baseline under a reading rule frozen
before the first row. The ledger measures; it is not a new model. Its first job is to say in numbers what the models
are worth live (the ridge forecast's own walk-forward record does not beat "the price stays", "The forecast" above)
and to be the bar a future model must clear. Measurement only: nothing it computes reaches a signal, a card, an
e-mail, a notification or a chart marker, and C0, S1, E1, the level-hit record, `/api/state`, `/api/stats`,
`/api/backtest` and `/api/analysis` are unchanged by it.

Code: `backend/app/core/retdist.py` (return samples, quantiles, dead zone, class shares; pure),
`backend/app/core/ledger.py` (the rule; pure), `backend/app/ledger.py` (store and service). Rule `ledger-1`,
pre-registered in `docs/prereg/2026-12-20-prediction-ledger.md` and `.json` (the `.json`'s `frozen` block equals
`core.ledger.FROZEN` key for key and carries the calendar's fingerprint). File `data/prediction_ledger.db`
(`TRADEPILOT_PREDICTION_LEDGER_PATH`), in the daily backups.

Writing:

- The origin T is the close time of the newest closed M15 candle of the feed's own frame. Rows are written only
  when the live feed runs, its status (`feed.health()["feed"]`) is `ok`, the pre-registration check passes (below),
  the 90-day history is loaded, no candle of the frame opens after T, and 0 <= stamp − T <= 60 s, where the stamp is
  the feed's clock read again just before the write transaction. A row not written in that minute is never written:
  no back-fill. `written_at` is the stamp (checked by the table); `written_wall`, the PC's clock beside it, is for
  audit only. The service reads the feed through its frame, its forecast block, `health()` and its clock only; it
  never calls `feed.tick()`, so it cannot change the feed's status, alerts or version.
- Horizons are calendar time: 900, 3,600, 14,400 and 86,400 s after T.
- Closed market: a candle `[a, a + 900)` is a market candle when `core.sessions.calendar_open(a)`. A case (T, h)
  exists only when the origin candle, the candle after it (so one could act) and the outcome candle are all market
  candles; otherwise no row (`origin_closed`, `end_closed`). A horizon may span the daily break or a holiday halt; no
  row spans a weekend; Friday origins have no 24 h row. Binance's weekend candles exist but get no rows. The calendar
  is the assumed CME one, not MOT Capital's.
- Prices: `ref_price` is the origin candle's close as the feed listed it; the outcome is the close of the same feed's
  closed M15 candle that closes exactly at T + h (no interpolation, no neighbouring candle, no other feed).
- Neutral («Саармаг»): `dead_zone` is the 1/3 quantile of |log return| in the baseline's own 90-day sample for that
  horizon; up when r > dead_zone, down when r < −dead_zone, neutral otherwise (the edge is neutral). On recent Binance
  data about ±2 USD at 15 min, ±4 at 1 h, ±9 at 4 h and ±26 at 24 h.

Models:

- `climatology` («Энгийн давтамж (сүүлийн 90 хоног)»), version "1", the baseline, not a forecast: the empirical
  distribution of log returns over h from every eligible pair (s, s + h) with T − 90 d <= s <= T − h, from candles
  closed by T. It gives `p_up`, `p_neutral` (1/3 by construction), `p_down`, the prices q025, q16, q50, q84 and q975
  (`ref_price * exp(quantile)`: the 68% range q16 to q84, the 95% range q025 to q975), `n_samples`, `sample_from` and
  `sample_slots` (non-overlapping horizon slots in the sample). No row of any model at a case without at least 3,000
  samples and candles that cover the lookback (they start no later than T − 90 d + 4 d and no two neighbours are
  more than 4 d apart): `insufficient_history`; `degenerate_sample` when the dead zone is 0. Below 400 slots
  (`thin_tail`) the 95% range rests on few independent pieces (about 9 to 10 per tail at 4 h, 1 to 2 at 24 h) and the
  page calls it «ойролцоо» with the slot count. The baseline row of a case is computed once and stored; every other
  model of that case maps against the stored row.
- `ridge_m15` («M15 таамаг (60 минутын загвар)»), version "1.<trained_at>" (a retrained model starts its own record):
  exactly the forecast block the page was shown (`feed.prediction()`), used only when it was made on this origin and
  price. 1 h: the central value is the line's 4th close, the native band its 10% to 90% band (nominal 0.80), and the
  probabilities a frozen mapping `binary_up_with_baseline_neutral`: neutral is the stored baseline row's, up = (1 −
  neutral) × u and down = (1 − neutral) × (1 − u), with u = `up_probability` (the chance that the close is above the
  base at all). 15 min: the first point's central value and band, no probabilities. No 4 h or 24 h row. u and the
  forecast's own word are kept raw (`detail`). The mapped vector's largest class is a computed figure, not the
  forecast's word.
- References that are not rows, computed at scoring time: "price stays" (central value = `ref_price`) and "thirds"
  (1/3 each). Thirds is there because at 24 h the drift-carrying baseline scored slightly worse than thirds on
  history.
- A future model is one more producer with its own id, plus a dated addendum to the pre-registration before its
  first row.

Settlement: the service keeps a candle memory of 92 days, loaded through the source's history call at start (about 6
requests of 1,500 candles on Binance; retried after 60 s doubling to 900 s, after a 418 / 429 after `Retry-After`
or 900 s) and merged with the feed's frame; it is loaded again when the frame no longer joins it. The load runs
whenever the live feed runs, also before the freeze. A due case is scored when its outcome candle is in the memory
(`via` "feed" or "history"); otherwise one `fetch_range` asks for the outcome candle and the seven after it (at most 5
asks a check, once an hour per case). A case becomes unscorable only on a positive finding: `no_candle` (the same
answer lists a later candle but not this one), `out_of_reach` (the source has no history call and the candle is
older than the memory), `inconsistent_case` (the case's rows disagree on `ref_price` or `dead_zone`). A failed
request, an empty answer or a candle not yet closed leaves the case pending; nothing is given up by time, but cases
still pending 7 days after their end are counted as `overdue`. A source without a history call (Twelve Data) is
`history_unsupported`: no baseline, so no rows.

Write-once: the tables `predictions`, `outcomes`, `evaluations` and `meta` refuse every UPDATE and DELETE by trigger;
inserts use `ON CONFLICT … DO NOTHING` (a row that breaks a CHECK raises and writes nothing of its batch); the
connection runs with recursive triggers on, so a replacing insert would fire the delete trigger; the probability
triple and the native band are all or none (with explicit NOT NULL checks, since SQLite lets a CHECK that is NULL
pass). That is "write-once by triggers and a single writer", not tamper-proof: a dropped trigger or a replaced file is
not stopped. A file of a newer schema is refused (`newer_schema`). Every table carries (source, source_symbol,
timeframe) and every query filters on it: another feed's rows are kept, counted as `other_feeds` and never scored or
settled with this feed's candles; a new feed starts from zero, and a feed that returns continues its own record.

Pre-registration interlock: no row unless `docs/prereg/2026-12-20-prediction-ledger.sha256` exists and names the
`.md`, the `.json` and every addendum with hashes they have (in any line-ending form), the `.json`'s `frozen` equals
`core.ledger.FROZEN`, its `calendar_sha256` equals the fingerprint of `sessions.calendar_open` over 2026 to 2028
worked out at start (so a change of the calendar's code stops the writing even when its label stays), and the `.md`'s
hash line equals the one stored with the first row under the rule (`meta` `prereg.ledger-1`; else `prereg_changed`:
a changed rule needs a new rule id). Reading and scoring existing rows work without it.

Scores, per (feed, rule, model, model version, horizon), on paired rows (scored cases with this model's row and the
stored baseline row):

- Brier over three classes (0 to 2; thirds score exactly 2/3); skill = 1 − ΣBrier / ΣBrier of the reference, against
  climatology and against thirds (the baseline only against thirds).
- The largest class (the strictly largest probability; none when it is shared), its hit rate per class and overall,
  beside `base_rates`: what "always up" or "always down" would have scored on the same rows.
- Coverage of the 68% and 95% ranges, and of a native band at its own level; the central error `mae` beside
  `mae_stay` ("price stays") and `mae_gain` = `mae_stay` − `mae`.
- Reliability: per class, 20 bins of the predicted probability. The live "measured beside" figure is the observed
  frequency of the row's largest class in its bin from the model's own live record, shown from 100 rows of that bin
  (rows overlap).
- Disagreement: the total variation distance between probability vectors (0 = the same, 1 = opposite), a description
  only.
- Week blocks start on Monday 00:00 UTC; `slots` are the distinct `origin_time // horizon`. Intervals come from a
  week-block bootstrap (10,000 draws, seed 20261220, the same picks for every statistic of one record) and only from
  8 weeks on; else null. The evaluation records the NumPy version.

Reading rule: per (model, version, horizon) the gate is at least 8 distinct weeks AND 2,000 scored paired rows AND 100
distinct slots. Before it there is no verdict and the page says «давуу тал батлагдаагүй» with n. At the first check
after the gate holds, one evaluation is computed on the rows settled by then and frozen in `evaluations`; it is never
recomputed (it can be redone offline from the same rows). A model with probabilities passes when the lower ends of
the 95% intervals of its skill against climatology AND against thirds are both above 0; a model with a central value
only (ridge at 15 min) when the lower end of `mae_gain`'s interval is above 0. The baseline gets no evaluation. The
words are `passed` / `not_passed`, on the page «шалгуур давсан» / «шалгуурыг даваагүй», never "confirmed": with few
weeks the interval is too narrow (in the design's simulation a model without skill passed in about 6% of cases at 8
weeks and 3 to 4% at 30, not 2.5%), and each (model, version, horizon) is a test of its own (today two: ridge at 1 h
and at 15 min; every retrained version adds two). At the minimum gate mostly a large edge can pass. A pass changes no
rule and nothing announced: it is a reason for a fresh pre-registered confirmation. Expected time to the gate: about 8
weeks at 24/7 uptime (24 h about 20 weeks for its 100 slots); at the 17.6% uptime of mid-December 2026, 27 to 33
weeks. Rows exist only for the hours the server ran: the record is a sample of its uptime, not of the market.

The thread (`ledger`, started with the live feed; every 5 s): merge the frame into the memory, load the history when
due, write the current origin's rows while its minute lasts (again on every check until every expected model has
written), settle due cases (paging past stuck ones, so one never hides a later case), freeze the evaluations whose
gate is met (only in a check that wrote outcomes, or the first one), and rebuild the records (at most every 30 s)
and the latest state. A request answers from the last check's state as strict JSON and never writes, settles, loads
history or asks the source; without the thread (tests, the feed off) it makes a read-only check at most every 5 s.
A failure is logged by the error's type only and costs only these panels.

Both answers start with:

```
updated_at       the service's last check (the feed's clock); null while its first check runs
feed             {source, symbol, timeframe}: the page refuses another feed's answer
rule             "ledger-1"
prereg           {file: "2026-12-20-prediction-ledger.md", sha256 (null until frozen), ok}
writer           {state, reason, history: {loaded, candles, from}, skipped}
  state          "writing" | "waiting" | "off" ("off" for not_running, the three pre-registration
                 reasons, history_unsupported and newer_schema)
  reason         null | "not_running" | "no_prereg" | "prereg_mismatch" | "prereg_changed" |
                 "history_loading" | "history_failed" | "history_unsupported" | "feed_not_ok" |
                 "no_candles" (also a feed whose timeframe is not M15) | "newer_schema"
  skipped        market-open origins left unwritten while the feed was live, by their waiting reason
                 or "late" (in memory only; the off reasons are not counted)
```

`GET /api/ledger/latest` («Таамаг») adds:

```
status           "ready": the newest rows belong to the feed's newest closed candle; "stale": the last
                 check is more than 60 s old or failed; "unavailable"
reason           with "unavailable": the writer's reason, or "market_closed" | "late" |
                 "insufficient_history" | "degenerate_sample" | "waiting_first_close" | "no_candles"
origin_time, last_close, written_at
horizons         the four, each {horizon, horizon_s, target_time, eligible, skip_reason, ref_price,
                 dead_zone, neutral_low, neutral_high (the neutral band in prices), disagreement, models}
  skip_reason    "origin_closed" | "end_closed"; for an eligible horizon without a baseline row its
                 reason ("insufficient_history" | "degenerate_sample")
  models         every model with a record at this horizon, listed also when it has no row now (its
                 prediction fields are then null; so an ineligible horizon still lists its models), and a
                 model whose first row is newer than the records; a model that never had a row there is
                 not listed. Each {model, model_version, baseline, p: {up, neutral, down}, largest, native:
                 {up_probability, direction, mapping}, range: {q025, q16, q50, q84, q975}, band: {low,
                 high, level}, n_samples, sample_from, sample_slots, thin_tail, measured: {class, lo, hi,
                 observed, count, enough} (null without a largest class), record}
  record         {scored, pending, unscorable, weeks, slots, brier, brier_reference, reference
                 ("climatology", or "thirds" for the baseline), skill, skill_lo, skill_hi, coverage:
                 [{level, n, inside, share}], gate_met, verdict, verdict_at}
```

While the service's first check is still running the answer is short: `updated_at` null, `status` "unavailable",
`reason` "history_loading" (the thread runs) or "not_running", no horizons.

`GET /api/ledger` («Таамгийн бүртгэл») adds:

```
status           "ready" | "empty" (no row of this feed and rule yet)
reading_rule     {min_weeks: 8, min_scored: 2000, min_slots: 100, draws: 10000, seed: 20261220,
                 bins: 20, min_bin_n: 100}
counts           {written, cases, scored, pending, overdue, unscorable, unscorable_by_reason, via: {feed,
                 history}, other_feeds, other_rules, other_versions}; null in an empty record
since, until     the first and the last origin of this feed and rule
horizons         the four, each {horizon, horizon_s, records}; one record per current model and version:
  {model, model_version, baseline, mapping, rows: {scored, pending, unscorable}, since, until, weeks, slots,
   probability    {n, brier, brier_baseline, brier_thirds, skill, skill_lo, skill_hi, skill_thirds,
                 skill_thirds_lo, skill_thirds_hi, calls: {up | neutral | down: {n, hits}, none}, hit_rate,
                 base_rates, reliability: {up | neutral | down: [{lo, hi, mean_predicted, observed,
                 count}]}}, null without probabilities (brier_baseline and the skill against it null for
                 the baseline),
   range          {n, mae, mae_stay, mae_gain, mae_gain_lo, mae_gain_hi, coverage: [{level, n, inside,
                 share, lo, hi}]}, null without a central value,
   disagreement   {n, mean, max, against: "climatology"}, null for the baseline,
   gate_met, verdict ("passed" | "not_passed" | null), evaluation}
  evaluation     null until frozen (always for the baseline), then {rule, computed_at, prereg_sha256, test:
                 "brier_skill" | "mae_gain", numpy, n, weeks, slots, from, to, skill, skill_lo, skill_hi,
                 skill_thirds, skill_thirds_lo, skill_thirds_hi, mae_gain, mae_gain_lo, mae_gain_hi,
                 verdict}
```

Rounding: probabilities, shares, Brier and skill to 6 places, prices to 2, `dead_zone` to 9, the central errors
(`mae`, `mae_stay`, `mae_gain` and its bounds) to 4 (at 2 a gain of 0.001 would read 0). The database keeps the
unrounded values. Nothing is filled in: a number that cannot be computed is null.

### The panels on the page

«Таамаг» (`section#predict`, the first card of `.live-lower`: across the chart's column above «Дараагийн мэдээ»;
the «Туршилтын» badge; a chip «давуу тал батлагдаагүй», or «шалгуур давсан · баталгаа биш» only when a current model's
frozen verdict is `passed`). The meta line («M15 хаалт … · эх үүсвэр … · жишиг үнэ … · бичсэн …»), then one cell per
horizon (they wrap on a narrow column): the heading («1 цаг · 15:45-д дуусна»), the neutral band («Саармаг: … – …
дотор хаагдвал»), and per model its name (the baseline with «харьцуулах суурь, таамаг биш»); three lines «▲ Өсөх», «■
Саармаг», «▼ Буурах», each with its percentage and a bar (an SVG `rect`: the glyph, the word and the number carry the
meaning, never the colour); for the mapped model its own number and word («Энэ загвар өөрөө ганц тоо өгдөг: …»); the
range line, with «ойролцоо: 90 хоногт давхцаагүй … үе л бий» on the 95% range when `thin_tail`; the native band
(«80% зурвас (нэрлэсэн) …»); the measured-beside line («Ийм магадлалыг урьд хэлэхэд бодитоор биелсэн нь: …% (n = …)»
from 100 rows, else «Ийм магадлалын хэмжилт хүрэлцэхгүй: n = …»); and the record line with n and the verdict words.
No percentage is drawn without its measured record: when `measured` is null (the two largest classes tie) the
percentages give way to words saying that no measured frequency came. Under the cells the disagreement line
(«Загваруудын зөрүү … (0 = ижил, 1 = эсрэг) · тайлбар төдий, дохио биш», or that one model is not enough). A horizon
that is not eligible shows its skip words; an eligible one without a baseline row its reason; a model listed without
a row at this close says so. The fixed note: written once within 60 s of the close, scored once; only while the
server ran; what «Саармаг» is; a range is not a target; «Энгийн давтамж» is a comparison, not a forecast; no rows in
closed hours; «Дохио биш, зөвлөгөө биш.» The link «Таамгийн бүртгэл →» opens «Судалгаа».

«Таамгийн бүртгэл» (`section#research-ledger`, last on «Судалгаа», full width after «Дохионы чанар»; the badge
«Шууд бүртгэл · түүхэн шалгалт биш»):

- «Таамгийн хугацаа»: 15 минут / 1 цаг (default) / 4 цаг / 24 цаг, kept in this browser
  (`tradepilot.ledger.horizon`); the answer holds all four, so a switch redraws and asks nothing.
- The reading-rule line («Дүгнэлт хийхэд: 8 долоо хоног, 2,000 оноосон таамаг, 100 давхцаагүй үе хэрэгтэй. Одоогоор:
  …»).
- One table row per model (sticky first column, as `.quality-table`): «Загвар», «Оноосон (n)», «Brier (бага нь
  сайн)», «Суурийн Brier», «Давуу байдал» (the skill to 4 decimals with its interval, or «интервал тооцоогүй · n = …»,
  and the comparison against thirds), «Хамгийн их хувьтай ангилал таарсан», «Өсөх хамгийн их байхад таарсан»,
  «Буурах хамгийн их байхад таарсан» (each beside the constant call's rate, «бүгдэд «өсөх» гэвэл …»), «68% хүрээнд»,
  «95% хүрээнд» («өгдөггүй» for a model without that range), «Төвийн алдаа», «Ханш байрандаа гэвэл», «Зөрүү»,
  «Дүгнэлт» (before the gate «давуу тал батлагдаагүй · n = …»; once frozen «шалгуурыг даваагүй (нэг удаа, …-нд
  тогтоосон)» or «урьдчилан тогтоосон шалгуурыг давсан (…) · нотолгоо биш: шинэ бүртгэлээр дахин шалгана»; the
  baseline «харьцуулах суурь»). A record with nothing scored shows dashes. The native 80% band's coverage is a line
  under the table.
- The counts line («Бичсэн … · оноосон … · хүлээгдэж буй … · оноох боломжгүй … (лаа байхгүй … · …) · өмнөх
  хувилбарын … · өөр эх үүсвэрийн …», with the overdue cases when there are any) and the pre-registration line (the
  file, the first 12 hex characters of its hash, the rule).
- The reliability plot of one model (the first model other than the baseline with probabilities at this horizon,
  else the baseline): an SVG with axes 0 to 100% and the diagonal, one point per bin (a triangle up, a square or a
  triangle down by class, its size by the square root of the count, a `<title>` each, `role="img"`), and the same
  bins as a table in the fold «Хүснэгтээр харах».
- «Түвшинд хүрэх магадлалын бүртгэл»: the level-hit model's own live record (`live_record` of
  `GET /api/analysis?window=1h`, all three windows), drawn as served, one row per window («Цонх», «Шийдэгдсэн» with
  the pending and excluded counts, «Магадлалтай (n)», «Brier», «Суурийн Brier», «Давуу байдал», «Долоо хоног»,
  «Дүгнэлт» in that record's own words «батлагдсан» / «батлагдаагүй»). A different question under a different rule:
  never summed or averaged with the ledger, and the note says why.
- The fixed note: only this server's live rows (no back-test or walk-forward figure: those are in «Түүхэн шалгалт
  (backtest)» and «Таамгийн үнэлгээ»); one record per feed; the rule was fixed before the first row; overlapping rows
  make the count look larger than the evidence; the largest class is computed, not the forecast's word; one pass is
  no proof.

The page computes no statistic: it formats what the server sent. It refuses an answer of another feed and one that
contradicts itself: a probability triple that does not sum to 1 within 0.001, hits above n, a share other than
inside / n (beyond 0.000001), percentiles out of order, or a pass without its numbers (in the latest answer a
`passed` without `gate_met` and `verdict_at`; in the record a negative lower bound with `passed`, or `not_passed`
with every bound above 0; a bound of exactly 0 is taken, since the server rounds after deciding). It takes the
server's starting answers (`updated_at` null, `counts` null). States: «Ачаалж байна» before the first answer; the
shared error line or «Хуучирсан» with «Дахин оролдох» (503 `ledger_unavailable`: «Сервер таамгийн бүртгэлийг одоогоор
уншиж чадахгүй байна (503).»); a stale latest answer dimmed under «Сервер таамгийг шинэчлээгүй байна (сүүлд …).»;
`unavailable`: the reason's words, no probabilities, the records still shown; whether a case is current is read from
`origin_time` (a number), not from the status word, so a stale answer over an unavailable one (`origin_time` null,
`eligible` null) is taken and shows the stale line and the reason's words; a `ready` answer without `origin_time` is
refused; «Хоосон: оноосон таамаг хараахан алга.»
only after a successful empty answer. Requests: «Таамаг» every 60 s and 5 s after each M15 close while «Шууд самбар»
shows; «Таамгийн бүртгэл» every 120 s and the level-hit record every 300 s while «Судалгаа» shows; all of them once
the feed is known. Back-test and live numbers are never blended: this card holds live rows only.

Tests: backend/tests/test_retdist.py, test_ledger_core.py, test_ledger_store.py, test_ledger_service.py,
test_ledger_prereg.py, test_ledger_web.py, test_page_ledger.py.

## MT5 price check (`POST /api/mt5-check`, `GET /api/mt5-checks`)

The owner reads XAUUSD's bid and ask in the MOT Capital MT5 terminal and
types them on the page («Гараар оруулсан MT5 ханш»). There is no connection
to MT5 or to any broker. On «Тулгах» the server asks the price source for its
bid and ask at that moment (Binance bookTicker, one request) and compares.

Request (JSON): `{"bid": 4062.08 | "4062,08", "ask": 4062.21 | "4062,21",
"confirm": false}`. A number or text with a decimal point or comma; true /
false or a list is refused. Validated like `compare_prices.parse_broker`
(positive, finite, bid not above ask; at most 1,000,000): 422 with the reason.
The `Origin` header must name the host the request was sent to (scheme http
or https): 403 otherwise. At most one check every 2 seconds (429 with
`Retry-After`). 503 with a code the page words in Mongolian: `{"detail":
{"code": "no_quote", "source"}}` (the source gave no quote), `{"code":
"no_bid_ask", "source"}` (the source gives one price and no bid / ask:
Twelve Data's `/price`, for one; nothing to compare with, nothing saved) or
`{"code": "quote_too_old", "source", "age"}` (older than
`TRADEPILOT_STALE_AFTER_SECONDS`). After the source refuses (HTTP 418
/ 429) no check asks it again until the wait it named is over (15 minutes when
it named none, at most 1 hour): 503 `{"detail": {"code": "source_refused",
"retry_after": int}}` with `Retry-After`, as the feed and the journal also stay
away. The readings file is read before the source is asked: when it cannot be
read or written (on Windows: open in Excel) the answer is 503 `{"detail":
{"code": "readings_unavailable"}}` with `Retry-After: 10` and nothing is saved;
`GET /api/mt5-checks` answers the same.

A reading that needs a confirmation is answered 409 first, and nothing is
saved:

```
{"detail": {"code": "confirm_needed",
            "reasons": [{"code": "implausible" | "market_closed" | "frozen", "text": "..."}],
            "reading": {...the comparison below without flags...}}}
```

`implausible`: `core/pricecheck.implausible` (spread over 0.1% of the price,
or the mid more than 0.5% from the source's); `market_closed`:
`pricecheck.probably_closed` or `core.sessions.calendar_closed` (either says
closed; 2026-12-17); `frozen`: the same bid and ask as the last
reading, more than 60 s ago. Sent again with `"confirm": true` it is saved and
flagged.

Answer 200:

```
{
  "mt5": {"bid", "ask", "mid", "spread", "typed_by_hand": true},
  "source": {"name": "binance", "symbol": "XAUUSDT", "bid", "ask", "mid", "spread",
             "time": float | null, "age": float | null},    # the quote's own time and its age at the check
  "bid_diff": float,     # MT5 bid - source bid
  "ask_diff": float,     # MT5 ask - source ask
  "mid_diff": float,     # MT5 mid - source mid
  "checked_at": float,   # the server's time of the check
  "zone_half_width": float | null,   # 0.25 x ATR14 on the feed's closed M15 candles in memory
  "flags": [code], "flag": "" | "confirmed_unusual" | "market_closed", "confirmed": bool, "saved": true
}
```

Numbers are rounded to 5 decimals. Each accepted reading is added to
`data/price_compare.csv` (`TRADEPILOT_PRICE_COMPARE_PATH`) in the format of
`backend/scripts/compare_prices.py`, whose `--report` counts it: `time` = the
quote's own time, `difference` = source mid - MT5 mid (the script's meaning,
the opposite sign of `mid_diff`), `zone_half_width` as above, `flag` as the
script sets it (a reading taken while the market is probably closed or with a
frozen-looking MT5 counts as `market_closed` and is left out of the verdict).
`seconds` is filled differently from the script: the script measures the
time between pressing Enter and typing the numbers (its two feed readings);
on the page there is one source reading, and `seconds` is how long that
bookTicker request took. The owner's own delay between reading MT5 and
pressing «Тулгах» is not measured. Extra columns: `source_bid`,
`source_ask`, `bid_diff`, `ask_diff` (MT5 minus source), `origin` (`web` from
the page, `cli` from the script), `checked_at`.

The typed numbers never reach the candles, the quotes, the signals, the
journal or the forecast: the chart and the signals keep using the source's
data only (tested).

`GET /api/mt5-checks`:

```
{"readings": [{"time", "mt5_bid", "mt5_ask", "source_bid", "source_ask", "source_mid", "bid_diff",
               "ask_diff", "mid_diff", "zone_half_width", "flag", "origin": "web" | "cli"}],  # newest 20
 "progress": {"readings": int,      # this feed's readings not flagged market_closed
              "left_out": int, "target": 20, "hours": int, "min_hours": 6, "done": bool}}
```

Which readings count (2026-12-04): those of this server's source AND source symbol (`source`,
`source_symbol` in the file). A reading of another symbol of the same source (say PAXGUSDT after
a change of `TRADEPILOT_BINANCE_SYMBOL`), or one that names no symbol, is of another or an
unknown instrument: it is neither listed, nor counted in `progress`, nor looked at for the
"frozen" check. `compare_prices --report` reads the file the same way for the configured symbol
of its `--source`, and its `u` (undo) removes only the last reading of that source and symbol.

## The page's own safeguards

- A request that gets no answer within 15 seconds is given up and retried, so
  one stalled request cannot block the snapshots (and with them the signal
  notification) or the candle loads after it.
- A failed `/api/state` is asked again 5 seconds later by a timer, whether or
  not a tick comes. After three failures in a row, while ticks still arrive,
  a note at the signal card says that the full data cannot be had (the log,
  the reasons and the alerts may be old); it goes with the first snapshot
  that works. Since 2026-12-04 every part drawn from the snapshot says so
  itself too (the reference log, the alerts, «Үндэслэл», the rules tile, the
  e-mail note, the forecast's record on «Судалгаа», «Өгөгдлийн төлөв»): with a
  snapshot on screen, after three failures in a row, «Хуучирсан · сүүлд
  амжилттай HH:MM» and what failed; before any snapshot, from the first failure
  on, an error line instead of «Ачаалж байна» (which would stay for good); both
  with «Дахин оролдох» (one more `/api/state` now). A 200 that is not a
  snapshot (no numeric `v`, no `log` or `alerts` list) counts as a failure: nothing
  is drawn from it. The panels (outcomes, swing, news, …) do not wait for a first
  snapshot that failed: they are asked for on their own. While snapshots fail, a new signal is announced from the
  tick's own card (notification, sound, tab title), once; the snapshot that
  comes later does not announce it again. Nothing is announced that way
  before the page has had its first snapshot, nor when the card's `email` is null
  (this run of the server did not announce it; 2026-12-23).
- The tab title's flags have an end. A new signal's flag ("BUY XAUUSD · ...")
  is shown while the card is that signal and is dropped when the signal has
  expired by the clock, which runs without ticks too: a lost server cannot
  leave it there. While the card is something else for a moment (feed down)
  it is hidden, and it is back when the same signal is on the card again. A
  feed alert never takes its place. "Зогссон" (feed down) stays while the
  ticks say the feed is down; "Хэвийн" (feed back) goes after one minute.
  Looking at the page clears them all.
- A browser that grants notifications and then cannot show one (phones allow
  them from a service worker only) gets the button "cannot show
  notifications" instead of "on". The browser remembers this
  (`tradepilot.notifyBroken` in local storage), so the button does not say
  "on" again at the next visit; it is forgotten as soon as a notification
  can be made. Phones are not served yet.
- The login page's pause after too many wrong passwords runs to a moment in
  time, so a PC that slept is released when the pause is really over. Two
  clocks measure it, the time of day and the browser's running clock: the
  pause ends when either says so and never lasts or shows more than the
  seconds first asked for, also when the time of day is set back. When it
  ends, the "try again in N seconds" message is replaced.
- When the session has ended the page leaves for the login page after 1.5
  seconds. "Log out" pressed in that time cancels this: one navigation.
- The chart library's attribution (its licence asks for it) is the page's own
  plain link under the chart («График: TradingView Lightweight Charts™» to
  https://www.tradingview.com/, `rel="noopener noreferrer"`). The library's
  logo is off (`attributionLogo: false`): its link put this page's host name
  and path into the query string.

## The page and the chart

(`frontend/static/app.js`, "the chart's own candle stream".) Signals never
depend on any of this: the chart is a view.

Where the candles come from. The history is `/api/candles` (at most 1500
candles, of gold's market hours only).
The newest candles come from one writer at a time:

- the chart stream (`/api/candles/stream`), one EventSource for the timeframe
  on screen, opened after the tick stream and replaced when the timeframe
  changes. While it delivers (an event without `error` in the last 8 s) it
  alone moves the chart: the tick's bars and the tail requests are not used
  for drawing then. A tab hidden for more than 10 s closes it (and makes no
  tail requests); when the tab shows again, the history is loaded again and
  the stream reopened. A shorter hide changes nothing.
- while it is silent for longer than that, or broken: on M15 the tick's M15
  bars (the feed's own candles, as is the M15 history), on any other
  timeframe a request for its newest 3 candles about every 1.5 s, as before
  the chart stream existed. The tick's H1 bars are never drawn: they are the
  filter's view, built from the feed's M15 candles, while the H1 history comes
  from the source's 1h candles. One timeframe, one origin. While the market is
  closed a tick has no bars, and no tail request is made but for the last
  candle's final values (below).

A chart stream that the browser gave up (an error answer: 401, 422, 503) is
opened again after 2, 5, 10, then 30 s, each time after asking `/api/state`
(which leads to the login page when the session has ended). One that stays
open but silent for 20 s is opened again. An event of a timeframe that is not
on screen any more, or bars that are not candles of the named timeframe, are
not drawn.

Drawing. The candle on screen and the next one go through the library's
`update()`: the forming candle moves in place, a candle that closes keeps
its final values and the next one is added once. An older candle of an event
may only get final values (a closed candle confirmed after its close, drawn
with the library's historical update); it never becomes a forming one again.
An event or a tick whose candles start after the candle on screen, or jump
over a candle, means a missed close: the history is loaded again, and asked
for on every update until a load succeeds. A `joined` candle jumps over closed
hours only: it is the next candle, and nothing is loaded again. When an
event's `rev` differs from
the `rev` of the history on screen, or its `gaps` from the previous event's,
the history is loaded again too. A reload keeps the view: following the
newest candle it keeps following it, scrolled into the history it keeps the
same candles in view at the same zoom. A 503 is waited out for its
`Retry-After`.

Measured on 2026-11-23 with the real source on M1 (the newest candle's
O/H/L/C in the page's legend, 80 s): 215 changes, a median 0.31 s apart, 90%
within 0.57 s, the longest gap 1.34 s. Before the chart stream: 14 changes,
4.0 s, 8.1 s and 12.1 s.

On the chart:

- Volume bars under the candles, on a scale of their own in the lowest fifth,
  in the candle's colour and dimmer than the candles (dimmer still while the
  candle forms). A candle without volume data (`volume` null) gets no bar,
  and the legend shows a dash. A row without a `volume` field at all (a tick
  of an older server) keeps the volume the page already has for that candle.
- The legend above the chart shows O, H, L, C and V of the candle under the
  crosshair, and of the newest candle when the pointer leaves the chart.
- On the right price axis the newest candle's label shows its close and the
  time left until it closes, for example `3626.03 · 00:22`: mm:ss up to H1,
  h:mm:ss up to D1, days for W1 and the month timeframes (h:mm:ss in their
  last day), zeros once the time is up. The close time is the open time plus
  the candle's length, calendar months included, or the market's close when
  the closure takes the rest of the candle (a Friday D1); the clock is the
  server's,
  as the page estimates it from the ticks. One width per timeframe, so the
  axis does not change width while it counts. The label is coloured like the
  candle while the chart's candles are current and grey while they are late
  or down, or the market is closed (then «3626.03 · хаалттай», without a time).
  It is the candle's close (the source's last trade), not Bid or Ask;
  the legend under the chart says so. On a chart narrower than 480 px (a
  phone) the label shows the close only, so the axis stays narrow, and the
  time left is written in the O H L C row ("хаагдах хүртэл 00:22").
- The chip beside the title names the real source and symbol ("Binance
  XAUUSDT") and the state of the chart's own candles, apart from the feed's
  status in the header: "шууд урсгал" (the stream delivers), "асуулгаар
  шинэчилж байна" (the server or the page polls), "хоцорч байна" (the newest
  confirmation is over 10 s old), "тасарсан" (an error, over 60 s, or the
  server lost), with the time of the last update when it is not live, and
  "зах зээл хаалттай" (muted, a hollow mark). «Өгөгдлийн төлөв» on «Тохиргоо»
  uses the same words.
- Dragging moves the chart, the plain mouse wheel zooms it (as on
  TradingView; the owner asked for it), a sideways wheel moves it, a pinch
  zooms it on a phone, and a vertical swipe on a phone scrolls the page.
  While the newest candle is in view a zoom keeps the right edge where it is
  (the library's `rightBarStaysOnScroll`), so zooming in never pushes the
  newest candle out of view; scrolled into the history, a zoom centres on
  the pointer.
  Live updates never change the visible range or the zoom; a user who
  scrolled into the history stays there while candles arrive. The button
  «Шууд ханш руу» shows while the newest candle is out of view; it goes back
  to the newest candle at the same zoom, and from there the chart follows new
  candles again.
- Signal markers sit on the candle that holds the signal's time, on every
  timeframe (from closed hours: on the last candle before them). The pink
  projection and the historical bands can be enabled
  independently. On M15 the projection covers four hours, as on M1.
- «7 хоног» uses the daily range-cone response and a separate seven-day axis
  on all 18 intervals. It starts at the last confirmed D1 close and expires
  at the next daily close. W1 and monthly charts route both projection
  controls to this panel so the horizon stays within one week. The panel
  shares neither the M15 model's evaluation nor the signal admission rules.
- «Зах зээлийн шинжилгээ» (2026-12-07): the zones of the interval on screen as
  translucent ranges under the candles (a series primitive), filled from the
  moment each became knowable, with its state in words, and the dashed line of a
  target picked in the panel ("Market analysis", "The panel on the page").
- «EMA 50 / 100» (2026-12-07, the owner's idea from his MT5 chart, XAUUSD
  M10): a toggle beside «Туршилтын таамаг», off by default and remembered in
  this browser (`tradepilot.chart.ema`). On, it draws two exponential moving
  averages of the close over the candles of whatever interval is on screen:
  EMA 50 in red #e53935 and EMA 100 in blue #4d7cff, solid, width 2 (the red
  is deeper and more saturated than the down candles' rose #f47787: contrast
  1.58:1 against it, 4.63:1 against the warm background; blue is apart from the
  purple forecast). A view only: computed in the page from the candles
  already loaded (no request); it never creates, flips, blocks or grades a
  signal, and the live rule (M15 with the H1 filter, which already scores
  close vs EMA200 and EMA20 vs EMA50) is unchanged. Whether a fast / slow EMA
  rule helps is measured apart, and only the owner decides about the rule.
  - The formula is the engine's (`backend/app/core/indicators.ema`): alpha
    = 2 / (period + 1), seeded with the first close (not an SMA of the
    first N), no value for the first period - 1 candles, so EMA 50 starts at
    the 50th loaded candle and EMA 100 at the 100th. The seed is the oldest
    loaded candle (the history is at most 1500 candles), so the oldest part of a line
    depends on where the loaded history starts; the difference fades (after
    300 candles EMA 100 keeps under 0.3% of it). The node tests compare the
    page's sum with a plain reference loop and with `indicators.ema`.
  - The newest point includes the forming candle, as MT5 draws it, and moves
    with it until that candle closes. While only the newest candle moves, or
    the next one opens, just the newest one or two points go through the
    library's `update()`; a reload, an older candle's final values or another
    display zone redraw the lines. An interval switch clears them at once and
    the new interval's candles bring their own.
  - With fewer than 101 candles loaded (`chart.bars`, not the candles in
    view; W1 or the month intervals on a short history) neither line is drawn
    and the note says so: «EMA 50 / 100 зурагдаагүй: W1 дээр <n> лаа байна,
    дор хаяж 101 хэрэгтэй». 101 so that EMA 100 has at least two points (one
    point alone draws nothing).
  - No price label, no price line, no crosshair dot and no part in the price
    scale: the candles alone decide the range in view, so turning the lines on
    or off never moves the candles. In a strong trend or on a short «Харах
    хүрээ» part of a line (most often EMA 100) can sit outside the range in
    view; zooming out shows it. Letting the lines take part in the price scale,
    as TradingView does, is a one-line change left to the owner. The volume
    bars are added before the lines, so a line that reaches down into the
    volume strip draws over the bars. EMA 100 is added first and EMA 50 over
    it; the forecast's series come after, so the purple forecast draws over
    both.
  - The note beside the toggle («EMA 50 / 100 нуугдсан», «EMA 50 / 100 · H1
    лааны хаалтаар», or why there is no line) and, while the lines are drawn,
    a legend line for a beginner: the two colour keys and «Улаан EMA 50 цэнхэр
    EMA 100-гаас дээгүүр байвал өсөх хандлага, доогуур байвал буурах хандлага.
    Хоёр шугам хоёулаа хаалтын ханшийн экспоненциал дундаж (EMA): худалдан
    авагч, худалдагчийг тусад нь хэмждэггүй. Огтлолцол ханшаас хоцорч гардаг:
    ханш эргэсний дараа л харагдана. Зөвхөн харах зориулалттай: дохионы дүрэмд
    нөлөөлөхгүй.» The words «Өсөх» / «Буурах» are the swing panel's. The
    buyers / sellers clause is visible (not only in the toggle's tooltip, which
    a phone never shows), because the owner reads red as buyers and blue as
    sellers. Full screen keeps the toggle and the enabled lines visible.

- Chart layers (2026-12-08, the owner's request from a "9 Smart Money Concepts" roadmap): one row of on / off
  buttons, `#chart-layers` in «Туршилтын давхарга»: «Бүс» (the analysis zones),
  «Захиалгын блок (OB)», «Үнийн цоорхой (FVG)», «Бүтэц (BOS / CHoCH)», «Хөрвөх чадвар (Liquidity)» and «Идэвхтэй
  цаг (Kill zone)». Each layer starts off and remembers the user's selection. Each button has `aria-pressed` and its choice is kept in this browser as
  '1' / '0' under `tradepilot.chart.layer.<zones|ob|fvg|structure|liquidity|killzones>`; on a phone the buttons
  sit two to a row. A view only: nothing here touches the signal card, the rule, SL / TP, a notification, the
  journal or the tab title; SMC is popular but unproven (docs/reports/2026-12-08-smc-research.md: no SMC rule
  passed).
  - The layers draw only from the GET /api/analysis answer the panel already takes (no request of their own):
    the row of the interval on screen (its `smc`) and the answer's `kill_zones`. Only items with `known_at` <=
    the row's `as_of` and of that interval are drawn; the page works out no structure of its own. Kill zones are
    drawn on intervals up to H1 only (on longer candles a 3 or 4 hour window is less than a candle), the whole
    timetable the answer sends (63 days back to 2 days ahead).
  - With «Бүс» off the analysis zones and a row click's highlight are not drawn, and a row click says the layer
    is off. The target lines of the panel stay.
  - One series primitive draws the layers on the canvas (no element, no inline style): kill zones, gaps and order
    blocks under the candles, BOS / CHoCH lines, liquidity lines and sweep marks over them. Order blocks are
    hatched and outlined (bullish #33ccff, bearish #f040d0; broken ones faint), gaps thin grey boxes, BOS a solid
    and CHoCH a dashed short line at the broken level, liquidity a dotted sand line (#e2c07d) with its short code
    (BSL / SSL / PDH / PDL, the Asian range in words) and ✕ where swept, a sweep a small triangle at the wick, a
    kill zone a faint band with «Ази» / «Лондон» / «Нью-Йорк». A merged level (`also_kinds`) is labelled by its
    first kind.
  - The note `#layer-note` says what is drawn per layer that is on («Давхарга (M15): Бүс 3 · Захиалгын блок (OB)
    2 …»), or why not: «серверээс ирээгүй» (the answer has no such list or it is null), «шинжилгээг авч чадсангүй»
    (no answer yet and the request failed), «зах зээл хаалттай цагт үүссэн тул зурахгүй» (all it has comes from closed
    hours), «хуучирсан хариу» (an older answer, drawn dimmer); 0 only after a successful answer with none. The legend `#layer-legend` has one plain line per layer that is on and, while any SMC
    layer is on, the line that SMC is unproven and makes no signal. Full screen expands the controls, keeps the
    selected layers drawn and hides long explanations. Exiting restores the previous fold state.

The timeframe menu keeps its 18 timeframes, groups, stars and quick buttons.
A timeframe this source cannot show stays in the menu, disabled, and says why
in its row (from `chart.missing`): for an M15-only source (CSV, a test
source) "Энэ эх үүсвэрт M15-аас богино лаа байхгүй". On the chart a 503 is
worded as a temporary failure of the source, and `history: "short"` as a
short history; they are not the same message.

The signal log's footnote says that "TP-д хүрсэн" / "SL-д хүрсэн" means the
source's price touched that reference level, not the owner's trade.

While gold's market is closed (2026-12-23). The source's instrument trades on
(Binance XAUUSDT trades through the weekend); those trades are not drawn, and
no signal is sent in those hours.

- The page goes by the tick's `market` and its own running clock
  (`marketState()` in app.js): closed from `closes_at`, open from `reopens_at`,
  without waiting for a tick. No block, or a broken one, is an open market.
- It says so: the chip, the axis label, the note «Зах зээл хаалттай (амралтын
  өдөр). График …-д зогссон, …-д нээгдэхэд үргэлжилнэ. …» (or «өдөр тутмын
  завсарлага», «баяр»), and, where the header or the O H L C row has the time
  left, «07:00-д нээгдэнэ» (with the date on another day). Full screen hides the
  header, that row and the note: a line over the chart says it there
  (`#chart-closed`). `mixed` above 0 adds «N лаанд хаалттай цагийн арилжаа орсон
  байж болно: түүх дутуу.».
- The price tile, the header (both greyed) and the card show `market.last_price`,
  the tile with «Зах зээл хаалттай · сүүлийн ханш …»; Bid / Ask are hidden
  (`shownPrice()`). A lost server or a feed that is down keeps its own words first. That price stays until a tick with
  a price from after the opening is here, also when the server or its source is away over the opening. The card
  «Ханш тасарсан» names the same price then, not the source's own of closed hours.
- The status pill and the header's feed chip say «Зах зээл хаалттай» (muted) instead of «Хэвийн · ханш N сек өмнө»:
  those seconds are the source's own price, which the page does not show then. «Өгөгдлийн төлөв» keeps the feed's
  state («Хэвийн · зах зээл хаалттай»). A feed that is down and a lost server are said as always.
- «Туршилтын таамаг», «Дараагийн үнийн хүрээ» and «7 хоног» are neither drawn nor
  asked for («Зах зээл хаалттай. Нээгдсэний дараах эхний лаа хаагдахад
  шинэчилнэ.») and come back by themselves; «7 хоног» after a weekend only with
  the next daily close. The box over the chart that explains the forecast
  (`#zigzag-guide`) is hidden meanwhile.
- Closed time takes no room on the time axis: a moment in it lies between the two
  candles around it, and at the last candle's right edge while it lasts. New page
  code that places or ends something by the clock uses `slotsTo`, `candlePlace`
  and `candleEnd`, not `nextOpen` arithmetic.
- A zone of the analysis panel whose pivot candle, or the candle that confirmed
  it, was left off the chart because the market was closed is not drawn with
  «Бүс» (`zoneClosed()`), and a row click on it says «ойрын бүс зах зээл хаалттай
  цагт үүссэн тул графикт зурагдаагүй.». The SMC layers go by the same rule (`smcClosed()`: the server leaves out what a
  weekend's candle made or confirmed, but not a holiday's, nor the break of a swing made in closed hours); a day's or
  session's high and low go by the candle that made them, and the mark of a sweep goes with its level. On M30 and
  longer, where a candle can span a closure, a zone or layer whose price that candle has only in the 24/7 data (none
  of its market hours reached it) is left out too (`offPrice()`).
- A signal, fill or exit from closed hours is marked on the last candle before
  them, and an old signal's focus bar says «Энэ үед зах зээл хаалттай байсан».
  A 5/5 arrow whose own candle is not on the chart is not drawn.
- With a dead chart stream the last candle's final values are asked for every
  15 s until they are here. M15 then loads the history once more at the opening
  (a tick's bars carry no `joined`).

## The page's layout and panels (2026-12-04: five screens; gold glass «Алтан шил» since 2026-12-17)

The owner's UI map of 2026-12-04 (a clickable demo, never copied: its fake data,
scenario selector and SVG chart are not on the page) put the page on five
hash-routed screens. Since 2026-12-17 (the owner's choice «Алтан шил» from the
design canvas; navy and blue from 2026-12-14, dark green and lime from
2026-12-04 before) the look is warm brown-black with a pale gold accent
(`--gold` #f0d4a4, at least 15 CIEDE2000 from the warnings' amber #FBBF24) and
glass, as on the design board: the whole page sits in one translucent,
blurred window (`.page::before`, z-index -1) over a fixed field of warm light
(`body::before`, never purple) and six gold coins (`.gold-coins`: decorative
elements behind the window, gradients with a lit rim, no pictures; the far
ones blurred themselves), and every card is frosted glass of its own: a warm
tint over a dark wash (`--tile-tint`, `--tile`) over a backdrop blur
(`--tile-blur`), a lit top edge and a soft drop. The chart card blurs through
a layer of its own (`.chart-card::before`, the card isolated): a filter on
the card would become the containing block of its phone menu sheet; the
chart card sits over the cards after it (z-index 1), so its timeframe menu is
never under them. Over a near coin (its bright stop, as the window's and the
card's blur spread the highlight) words on a card read: white 7.6:1, the grey
4.7:1, the dimmest grey 3.6:1, the warnings' amber 5.1:1, the candles' teal
4.1:1; over the warm light alone 4.5:1 or more. The top bar's status pill,
clock and «Системээс гарах» sit in one capsule of dark glass (a coin lies
behind them); the brand, the screen titles and leads and the footer, which
lie on the window itself, get a soft dark edge. The moving particles lie under the cards, so the cards' blur
works while they move; switching «Хөдөлгөөнт дэвсгэр» off stops that. The
window's blur is a layer of its own, never a filter on `.page` or on any
ancestor of a card: a filter there would become the containing block of the
chart in window full screen and of the timeframe menu's bottom sheet. The rail
is the five screens as icons in a column of glass (a row on a phone); each
word stays in its link, read by screen readers and shown as its tooltip; on a
phone (a row under 860 px) the words show under the icons. The top bar and the
footer are flat in the window. The screen on show, a pressed segment and a
chosen tab take the gold fill (`--chosen`, dark words `--accent-ink`, as on
the design; the system's highlight in Windows high contrast); the chosen
interval chip and the open «Давхарга» fold keep a light fill (`--selected`);
a picked row in the analysis and targets tables takes the gold tint
(`--accent-fill`). Labels and numbers use the page's own letters with
even-width figures, the chart's words sans letters whose figures are even by
default (no monospace face since 2026-12-17). The old signals' focus
lines stay blue (`--blue`, `--history`), apart from the gold. Tiles, lines and controls are plain
tints (`--inset`, `--raised`, `--border`); neutral chips are solid (`--chip`);
menus, dialogs and the button over the candles take the dense fill
(`--glass-dense`); sticky table cells and the full-screen chart stay solid
(`--card`). The chart's canvas has no fill of its own and shows `.chart-box`,
a dark, even well (`--glass-plot`). Where the browser cannot blur, or the
visitor asked for less transparency (`prefers-reduced-transparency`), the
window and the cards take the dense fill. The login page has no window: its
card carries the glass itself, over the same light and coins. On «Шууд самбар» the three key numbers (price, «Өнөөдрийн
дохио», rule status) stand above the chart (on a phone too), and the
chart's layer toggles («5/5 ба симуляц», the experimental layers, EMA, the six
analysis layers) sit in one fold «Давхарга», closed by default and remembered
in this browser (`tradepilot.chart.layersFold`); its summary counts the toggles
that are on, and the note of each one that is on stays in view outside the
fold. «Хөдөлгөөнт дэвсгэр» (2026-12-14, from a reference video the owner
sent; gold since 2026-12-17): gold points drift over the window and nearby
ones are joined by thin lines; the mouse joins the points near it; about one
point in five glows, every point twinkles slowly, and a fine gold dust rises
behind them and comes back from below; after a resize the field is spread
evenly again. One canvas (`#bg-net`, after
`.page`, z-index -1) over the window and under the cards, whose glass blurs
it; about 30 frames a second, nothing drawn
while the chart is in full screen, one still frame for reduced motion, and a
switch on «Тохиргоо» (`tradepilot.page.bgNet`, on by default). It never shows
data. Everything below is drawn from the real API.

Shell. The top bar keeps the brand, the status pill (feed state and price age),
the clock and «Системээс гарах»; under it the global banners: the build banner
(«Шинэ хувилбар гарсан · хуудсыг дахин ачаална уу» with a reload button when
`/api/state` `build` differs from the page's `<meta name="tp-build">`; the page
never reloads by itself), the news window banner, and in selective mode only
the selective-mode banner (2026-12-23, "Selective BUY/SELL direction"). A left rail (icons in a
column of glass, each word kept for screen readers and as its tooltip; a row
with the words under the icons under 860 px) links the screens:

| Hash | Screen | What it holds |
| --- | --- | --- |
| `#live` (default) | «Шууд самбар» | chart, signal card / swing tabs, «Зах зээлийн шинжилгээ», «Таамаг» (2026-12-20), «Дараагийн мэдээ», «Сүүлийн дохио», «Хэлбэлзлийн хүрээ» (2026-12-20), «Хэлбэлзлийн хүрээ · Урт хугацаа» (2026-12-23), tiles |
| `#history` | «Дохионы түүх» | «Нэг удаад нэг позиц авбал» (2026-12-23), the journal's simulated outcomes, «Нэмэлт хэмжүүр» and «Илүү бодит нөхцөлөөр тооцвол» (2026-12-21), the row dialog, the reference log fold |
| `#research` | «Судалгаа» | backtest, E1, grades, the forecast's record, «Дохионы чанар» (S1, 2026-12-10), «Таамгийн бүртгэл» (2026-12-20) |
| `#calendar` | «Календарь» | the economic calendar, the event dialog, the AI digest fold |
| `#settings` | «Тохиргоо» | notifications and sound, MT5 Bid/Ask check, data status, alerts, test e-mail |

Each screen is a `section[data-screen]` whose id is `screen-<name>` (never the
hash itself, so the browser does not jump), with one h1 (`tabindex="-1"`) that
takes the focus on a change of screen; the rail link of the screen on show has
`aria-current="page"`. Old addresses (`#chart`, `#outcomes`, …) and unknown ones
open «Шууд самбар» (replaced in the address bar); the skip link's `#main` keeps
the screen. The streams and the panel polling run on every screen; which panels
are asked for follows the screen (the outcomes and «Нэмэлт хэмжүүр» while «Дохионы түүх» shows, «Таамаг» and
both «Хэлбэлзлийн хүрээ» cards while «Шууд самбар» shows, the grades, E1, «Дохионы чанар» and «Таамгийн бүртгэл» while
«Судалгаа» shows, the MT5 list when «Тохиргоо» opens; the
swing view, the news, the marker groups, «Сүүлийн дохио», today's count, the
backtest and both streams always). There is one chart: leaving «Шууд самбар»
captures its view (and leaves full screen), coming back puts it back once the
chart has its size again (an autoSize chart is 0 px wide while hidden).

«Шууд самбар». The chart's control row: «Интервал (лааны хэмжээ)» (the quick
buttons and the 18-timeframe menu, with the rapid-switch guards) and, apart from
it, «Өмнөх лаанууд» (30 мин / 1 цаг / 6 цаг / 1 өдөр / 2 өдөр / 5 өдөр / Бүгд;
since 2026-12-23 candles times the interval's length, not clock time: «1 өдөр» on
a Monday morning is 24 hours of trading, 96 candles on M15).
The page shows supported spans over the existing bars, the visible time window,
and the projection end time. A narrow full-screen chart uses a compact history
selector. The note «График H1 · дохио M15 дүрмээр» appears while the
interval is not the signal's, «Шууд ханш руу», full screen (Esc, the window
fallback) and «Туршилтын таамаг» (off by default, remembered, one pink
projection from the most recent completed candle), with «EMA 50 / 100»
beside it (off by default, remembered: two lines over the candles of any
interval, a view only; "The page and the chart" below). The right column: «Одоогийн дохио»
(what, why in one line, when it is checked again; since 2026-12-23 how old the
signal is, whether this run of the server announced it and whether it repeats an
open position, "What the card says about the signal itself" above; the score, five conditions, H1
score, RSI / ATR and the filter only in the closed «Үндэслэл» fold, remembered)
and «Дараагийн swing», and under them «Зах зээлийн шинжилгээ» ("Market analysis" above, "The panel on the
page"). Under the chart (in one column: after the analysis card) «Таамаг» across the chart's column
(2026-12-20; `/api/ledger/latest`, every 60 s and 5 s after each M15 close while «Шууд самбар» shows; "The
prediction ledger" above, with «Таамгийн бүртгэл →»), «Дараагийн мэдээ» (with «Дэлгэрэнгүй», the
event's dialog, and «Календарь нээх →»), «Сүүлийн дохио»
(`/api/outcomes?origin=announced&limit=3&realistic=false`, «Симуляц», «Бүх дохионы түүх →»; a
row, or its time button, moves the chart to that signal unless its feed differs,
said in words), and last, full width, «Хэлбэлзлийн хүрээ» (2026-12-20; `/api/vol-cone?horizon=…`, every 60 s and
5 s after each M15 close while «Шууд самбар» shows, at once for another horizon; "The volatility cone" above) and
under it «Хэлбэлзлийн хүрээ · Урт хугацаа» (2026-12-23; `/api/vol-cone-daily`, every 60 s and 5 s after each M15
close; "The long-lookback cone" above). Between the two, only once its one walk is recorded, «Хэлбэлзлийн хүрээ ·
Одоогийн хэлбэлзэл» (2026-12-24; `/api/vol-cone-now`; "The cone that follows the present" above). The tiles
(price, «Өнөөдрийн дохио» from the journal: today
and announced only, rule status) stand above the chart. Chart colours (the canvas cannot read the CSS
variables, so app.js repeats them): up candles #32c8ac, down #f47787, the
forecast pink #ffa0dd, an old signal's focus lines blue #8fb0ff (never purple, never the gold), the
current entry zone warm white #f7f0e4, «EMA 50 / 100» red #e53935 (EMA 50) and blue #4d7cff
(EMA 100), both solid (app.js `EMA_COLOR`, styles.css `--ema-fast` / `--ema-slow`); the chart layers (app.js `SMC_COLOR`, styles.css `--smc-*`): order
blocks / BOS / CHoCH bullish #33ccff and bearish #f040d0, gaps #90a4ae / #bcaaa4, liquidity #e2c07d, kill zones
rgba(207, 216, 220, 0.06).

«Дохионы түүх». Filters with visible names «Хугацаа», «Чиглэл», «Дохионы гарал»
(«Зөвхөн зарласан» by default). «Хугацаа» starts on «Бүх хугацаа» since 2026-12-23
(«7 хоног» before: a 95% interval needs 10 days with a closed trade, which 7 days
never have); a period the reader pressed stays (`tradepilot.outcomes.periodChosen`;
each press stores its own filter only). The page before stored its default «7 хоног»
with any press of a side or an origin, so a `7d` under its old key
(`tradepilot.outcomes.period`) does not count; any other period there does.
The panel «Дохионы үр дүн», under «Ботын симуляц», has
«Нэг удаад нэг позиц авбал» (below) first; under it, headed «Бүх дохиог
авбал (давхацсан позиц орсон)», the cards that count every signal, overlapping
ones included, with the same numbers as before. Their counts always come from the server's `stats`
and `stats_by_origin` over every row of the filter, never from the rows on
screen, each origin apart, never one blended win rate: with «Зөвхөн зарласан»
one card «Зарласан» (the filter's own counts) and a line «Энд тоологдоогүй:
дахин тооцсон X, хоцорсон Y»; with «Бүх гарал» the cards «Зарласан» and «Дахин
тооцсон», plus «Хоцорсон» only when it has rows (each: win rate with n, average
net R with n, no-entry share, and since 2026-12-16 a BUY and a SELL line «ашигтай · алдагдалтай ·
бусад · win rate (n)» from stats_by_origin_side; the note under them ends, since 2026-12-21, «эдгээр картад 95%
интервал тооцоогүй (дундаж цэвэр R-ийнхийг доорх «Нэмэлт хэмжүүр»-ээс харна): n цөөн бол хувь азаар их хэлбэлзэнэ»).
Right under the cards «Нэмэлт хэмжүүр», under their help «Илүү бодит нөхцөлөөр тооцвол» (both below). Rows come 50 at a time (`limit=50`, «Цааш» with
`before=next_before`), «1–N / нийт M»; a refresh asks for page 1 only and keeps
the rows loaded with «Цааш» under it, joined at the (signal_time, id) keyset (each
row once, rows that left the period dropped, a divider saying they are not
refreshed); when the total grew by more than page 1 shows, or a row went missing
after the end was reached, the list starts again from page 1 and says so. «Хоосон»
only after a successful 0-row answer, with «Шүүлтүүр цэвэрлэх». A row (its time
is a button) opens a native dialog (textContent only, focus back to the row) with
the time, origin badge, entry zone and reference entry, TP / SL from the fill
with distances and the reference TP / SL, fill, exit reason / price / time, net
and gross R with the cost, M1 settlement or the uncertain reason, «Жишиг түвшний
хүрэлт» apart (never counted), the grade, the feed and «Симуляц · бодит арилжаа
биш». «График дээр харах» first checks the feed (the row's source, the answer's
feed, the signal timeframe against `/api/state`) and refuses in words if it
differs; otherwise «Шууд самбар» opens and the chart draws the fill, TP / SL and
exit (lines and points), switching to M15 or the shortest longer interval whose
loaded candles hold the time. The in-memory reference log («Жишиг түвшний
бүртгэл (P&L биш)», its origin mix stated; the touches «TP-д хүрсэн» / «SL-д
хүрсэн» neutral, never green or red) is a closed fold under it, its heading
outside the fold. A click on a reference-log row (or its time button), like one
on «Сүүлийн дохио», goes to «Шууд самбар» and focuses that signal WITHOUT
switching the interval: when the interval on screen does not reach its time, the
focus bar says so and offers the shortest of M15 / H1 / H4 / D1 that does (a time
in closed market hours is reached when the last candle before them is). Only
the dialog's «График дээр харах» switches the interval by itself. A row whose
`source` or `source_symbol` differs from the answer's feed is never drawn; a
refresh that comes from another feed (the server restarted with another source
or symbol) drops the rows loaded with «Цааш» and starts again from page 1,
saying so.

«Нэг удаад нэг позиц авбал» (2026-12-23; `#out-one`, above `#out-stats`, with the tag «Симуляц»): the announced
signals, each taken only when the one before it has let the slot go, so positions that overlap are not counted as if
they were apart. It is `by_origin.live.one_at_a_time` of the `/api/outcomes/record` answer that «Нэмэлт хэмжүүр» draws
(one request, the same check `recordAnswer`), for the period and side on show; the page computes no statistic. In
plain sight: the mean net R (large), its 95% interval or the reason there is none, n, where 0 stands in the interval in
the words of «Нэмэлт хэмжүүр» («0-ийг агуулж байна, ашигтай эсэх нь тодорхойгүй»), the win rate with its n, and taken /
skipped / not judged. With «Бүх гарал» it still shows the announced ones only and says so. Loading, a failure,
«Хуучирсан» with «Дахин оролдох», no closed trade and a held slot are each said in words, as in «Нэмэлт хэмжүүр».

«Нэмэлт хэмжүүр» (2026-12-21; `div#out-record.out-stats.out-record` right after `#out-stats`;
`/api/outcomes/record`, "The extra measures" above). Its own request for the period and side on show (every origin
in one answer, so «Дохионы гарал» only redraws it); the heading «Нэмэлт хэмжүүр», then one card per origin
(`.origin-card` with `data-record-origin`, never `data-origin`, in the cards' grid and order: «Зөвхөн зарласан» shows
live only; «Бүх гарал» live, replay, and late when it has rows), each headed by its origin and «N дохио», then the
method note. Every line carries its own n; words carry every meaning (never a colour alone). The announced signals'
figures with the journal as of 2026-12-21 07:30 UTC («Бүх хугацаа», cost 0.30):

- «Тэнцэх win rate 43.9% (ашигтай арилжаа дунджаар +1.31 R, алдагдалтай нь −1.02 R; n = 100 хаагдсан) · бодит win
  rate 45.0% нь үүнээс дээш» («…, тэнцсэн {e} нь дунджаар {B}» when there are breakevens; «… нь үүнтэй тэнцүү»;
  «Тэнцэх win rate: хаагдсан арилжаа алга»; «Тэнцэх win rate: тооцох боломжгүй, ашигтай арилжаа алга (n = {n}
  хаагдсан)», likewise «алдагдалтай арилжаа алга»);
- «Дундаж цэвэр R +0.03 (n = 100), 95% интервал −0.36 … +0.45 R (UTC өдрөөр бүлэглэсэн bootstrap, 14 өдөр): 0-ийг
  агуулж байна, ашигтай эсэх нь тодорхойгүй» (lo above 0: «бүхэлдээ 0-ээс дээш, гэхдээ урьдчилан бүртгэсэн шалгалт
  биш тул ашигтай нь нотлогдоогүй»; hi below 0: «бүхэлдээ 0-ээс доош»; under 10 days «Дундаж цэвэр R {mean} (n = {n}),
  95% интервал тооцоогүй: {D} өдөр, 10 хэрэгтэй»; «Дундаж цэвэр R: хаагдсан арилжаа алга»);
- «Цуврал: 100 хаагдсан дохио 27 цувралд (цувралд дунджаар 3.7 дохио, хамгийн урт нь 10)» («Цуврал: хаагдсан дохио
  алга»);
- «Нэг удаад нэг позиц: авсан 37 · алгассан 64 · шүүгээгүй 1 · хаагдсан 36 (ашигтай 16 · алдагдалтай 20) · win rate
  44.4% · дундаж цэвэр R +0.01 (n = 36), 95% интервал −0.36 … +0.44 R (14 өдөр) · сүүлд авсан дохио нээлттэй: түүнээс
  хойших дохиог хараахан шүүгээгүй»: since 2026-12-23 this line is on the cards of the other origins only, the announced
  signals' result is the headline above («· шүүгээгүй N» only when not 0; «· хаагдсан арилжаа алга» without a closed
  trade; the held row «нээлттэй», «орохыг хүлээж буй», «тодорхойгүй», «гарсан цаг нь журналд алга» or «төлөв нь
  тодорхойгүй»);
- per side of the filter (`origin-card-line record-side`, `data-side`), n first: «BUY (38 хаагдсан): тэнцэх win rate
  43.9%, бодит 42.1% (доош) · дундаж цэвэр R −0.04, 95% интервал тооцоогүй: 8 өдөр, 10 хэрэгтэй · 11 цуврал», «SELL
  (62 хаагдсан): тэнцэх win rate 43.8%, бодит 46.8% (дээш) · дундаж цэвэр R +0.07, 95% интервал −0.45 … +0.67 R (11
  өдөр) · 16 цуврал» («тэнцэх win rate тооцох боломжгүй (ашигтай арилжаа алга)», «SELL: хаагдсан арилжаа алга»,
  «SELL: дохио алга»);
- the method note: «Гарал бүрийг тусад нь, дээрх шүүлтүүрээр (хугацаа, чиглэл) тооцсон; нэг нийлбэр гаргахгүй. 95%
  интервал: хаагдсан арилжааг UTC өдрөөр бүлэглэж 10,000 удаа дахин сонгосон bootstrap (seed 20261210, S1-ийн
  үнэлгээтэй ижил арга); өдрийн тоо 10 хүрэхгүй бол өгөхгүй. Интервал ойролцоо (өдөр цөөн үед нарийн гарах
  хандлагатай) бөгөөд урьдчилан бүртгэсэн шалгалт биш: олон шүүлтүүр, гарал, чиглэлийн аль нэгэнд 0-ээс дээш гарах нь
  санамсаргүй тохиолдож болно. Цуврал, нэг удаад нэг позицын дүрмийг «Энэ юу гэсэн үг вэ?»-оос үзнэ үү.» (the numbers
  from `method`).

The cards' «Энэ юу гэсэн үг вэ?» gains four items after «Хаагдсан»: «Тэнцэх win rate», «95% интервал» (approximate, not
a pre-registered test, 0 inside: not known to be profitable), «Цуврал» (the rule in words; a run can be split across
origins; the card chip «Дараалсан N дахь» is the server's own counter and can differ) and «Нэг удаад нэг позиц»
(pending, open or not yet proved rows hold the slot; a position opened before the filter's start is not counted).
Since 2026-12-23 the items follow the new order: «Нэг удаад нэг позиц» comes before «Win rate», with «Бүх дохиог
авбал» after it (every signal taken, so a movement with several signals counts several times). The
answer is checked before it is drawn (`recordAnswer`): the label, the period and side asked for, this feed's source and
symbol (another feed's answer is refused; the job waits for the first snapshot's feed), whole-number `resamples`, `seed` and `min_days` and `confidence` 0.95, and every origin's
blocks adding up with their own n (the break-even counts and the reason they imply, the interval's n, days and bounds,
the runs, taken + skipped + not judged = the total, a held row whenever one is not judged, BUY + SELL = the origin, the
other side 0 under a side filter); anything else is a failure. States: «Ачаалж байна»; an error line «Нэмэлт
хэмжүүрийг авч чадсангүй.» with «Дахин оролдох»; with an earlier answer «Хуучирсан · сүүлд амжилттай HH:MM» and
«Нэмэлт хэмжүүрийг шинэчилж чадсангүй; доорх нь өмнөх хариу.» over it, dimmed (`is-stale`); an answer of another period
or side shows as loading. `.outcomes.is-stale` dims it with the cards.

«Илүү бодит нөхцөлөөр тооцвол» (2026-12-21; `section#out-real-box` after `#out-help` and before the rows): the extra
measures `realistic` of the same `/api/outcomes` answer, its cards in `#out-real` (`.origin-cards`), its own help
`#out-real-help`; hidden for an older server; "More realistic conditions" above has its lines and states.

«Судалгаа». The lead line «Давуу тал батлагдаагүй · симуляц, бодит арилжаа
биш»; then «Түүхэн шалгалт (backtest)» (the last-30% rows of current /
F1 / F2 per cost with closed trades and the server's 95% intervals, the gate as
written, «Энэ юу гэсэн үг вэ?», the assumed hours and the report), «Ажиглалт:
E1» (its own request, all time, announced only, «интервал тооцоогүй · n = X»),
«Зэрэглэлийн хэмжилт» (`/api/stats` `by_grade`, n per grade, no interval) and
«Таамгийн үнэлгээ» (the forecast's measured record from `prediction.skill`,
checked as for the chart: the period, n scored, n calls with the split, the hit
rate beside the constant call's, the error beside "the price stays", the band's
coverage, «интервал тооцоогүй · n = X», the verdict in words, the method in a
closed fold, and whether «Туршилтын таамаг» is on). Numbers appear only where the
API gives them; no interval is shown that the API does not give (the page's only
own bound, the Wilson floor in `hitRateFloor`, checks the forecast's claimed edge
and is never shown).

«Дохионы чанар» (2026-12-10; `section#research-quality`, full width after `.research-grid`;
`/api/quality`, "Signal quality" above). Head «Ажиглалт: S1 — Swing-ийн эхний дохио ·
зарлагдахгүй» with the «Симуляц» badge; a plain definition line (the first signal after a new
M15 swing of its own side is confirmed; the same levels as the live rule); the start line from
`started_at`; a table in a horizontal scroll wrapper (readable at 375 px) with two rows,
«Одоогийн дүрэм (C0)» and «Swing-ийн эхний дохио (S1)», and the columns Нийт боломж, Сонгосон
дохио, Оролт үүссэн, TP, SL, Бусад төлөв (оролтгүй / нээлттэй / хугацаа дууссан / дараалал
тодорхойгүй), Win rate as «12/20 (60.0%)», Дундаж цэвэр R ($0.30), Дундаж цэвэр R ($0.60) and
Хамгийн их уналт; the callouts «Нэг өдөрт хэдэн дохио үлдэв?» (C0 x / өдөр, S1 y / өдөр) and
«Алгассан дохионоос хэд нь TP, хэд нь SL хүрэв?»; two separate probabilities: «Бүсэд хүрэх
магадлал» points to the level-touch model of «Зах зээлийн шинжилгээ» (no number here) and
«Оролт үүссэний дараа TP түрүүлж хүрэх магадлал» says «Өгөгдөл цуглуулж байна (n / 100)» until the
API gives `tp_first.rate`; the progress «X / 100 хаагдсан S1»; the block «Эхлэхээс өмнөх амьд дохио
(тайлбар, баталгаа биш)» only when `pre_start` is not null; the evaluation only as the server
gives it; the pre-registration line with the first 12 hex characters of `prereg.sha256`; and the
closing line (not a guarantee, no conclusion before 100 closed S1, the live rule is unchanged).
The answer is shape-checked and drawn only when `announced` is false; the failure states are the
shared ones below.

«Таамгийн бүртгэл» (2026-12-20; `section#research-ledger`, last on the screen, full width after «Дохионы чанар»;
`/api/ledger` every 120 s and the level-hit record from `/api/analysis?window=1h` every 300 s while «Судалгаа» shows;
"The prediction ledger" above): the horizon switch, the reading rule, the table per model with n, Brier, skill
against the baseline and against thirds, hit rates beside the constant call's, range coverage, the central error
beside "the price stays", disagreement and the verdict («давуу тал батлагдаагүй» before the gate), the counts and the
pre-registration lines, the reliability plot with its table, and the level-hit model's own live record beside it,
never added to it. Live rows only: no back-test figure is blended in.

«Календарь». The calendar card (above, "News": the provider and the sources
line, the mode badge, the status, the table with the window column, the event
dialog, the audit rows) and the AI digest as a fold.

«Тохиргоо». «Мэдэгдэл ба дуу» (the same buttons and code as before, kept in this
browser), «MT5 ханш тулгах» (the same form and `mt5-*` ids; the list of the last
readings loads when the screen opens; no MT5 or broker connection),
«Өгөгдлийн төлөв» (from `/api/state` and `/api/news` only: the source and symbol
with the signal and filter timeframes, the feed's state, the chart's candle
stream, whether e-mail is configured, the calendar's provider, state and
sources, the news filter's mode, the AI digest's state, provider and model, and
the build of the page and of the server; drawn while the screen shows),
«Системийн мэдэгдэл» and «Бодит туршилтын и-мэйл илгээх» (visible only with SMTP
configured; its label, title and a line under it say it sends a REAL e-mail;
checks and tests never press it).

Requests. The panels ask the server themselves, from the page's one-second
watchdog (no timer of their own, nothing while the page is hidden), each with a
sequence number so that a late answer to an earlier choice never overwrites the
newest: the history's page 1 (every 60 s and 5 s after each M15 close, while it
shows), «Нэмэлт хэмжүүр» (`/api/outcomes/record?period=…&side=…`; while «Дохионы түүх» shows and once the feed is
known: every 60 s and at once for another period or side), the marker groups, whose rows also give the card and the notice their words
(`/api/outcomes?period=7d&side=all&origin=all&realistic=false`, every
120 s and 5 s after each M15 close), «Сүүлийн дохио» and today's count (every 60 s), `/api/swing` (every 120 s,
after each M15 close and when the card's signal changes), `/api/news` (every 60 s
and when the snapshot's news summary changes), `/api/stats`, E1 and «Дохионы чанар» (`/api/quality`;
every 120 s while «Судалгаа» shows), `/api/backtest` (once, then every 30 min), `/api/analysis` (while «Шууд
самбар» shows: every 60 s, after each M15 close, at once for another window), «Таамаг» (`/api/ledger/latest`; while
«Шууд самбар» shows: every 60 s and 5 s after each M15 close), «Хэлбэлзлийн хүрээ» (`/api/vol-cone?horizon=…`; while
«Шууд самбар» shows: every 60 s and 5 s after each M15 close, at once for another horizon; a lookback switch asks
nothing), «Хэлбэлзлийн хүрээ · Урт хугацаа» (`/api/vol-cone-daily`; as often, and neither of its switches asks),
«Хэлбэлзлийн хүрээ · Одоогийн хэлбэлзэл» (`/api/vol-cone-now`; as often, also while its card is hidden),
«Таамгийн бүртгэл» (`/api/ledger`, every 120 s) and the level-hit record beside it
(`/api/analysis?window=1h`, every 300 s) while «Судалгаа» shows (these six only once the feed is known, since an
answer of another feed is refused). The MT5
readings list (`/api/mt5-checks`) is numbered too: «Тохиргоо» opening asks at
most every 10 s, and a check that was saved (or perhaps saved, or answered with a
body the page cannot read) asks again at once even while an older request is on
its way; only the newest answer is drawn, so the saved reading always appears.

Failure states (every panel, 2026-12-04). A failed request (an error status, no
answer in 15 s, no connection, or an answer of the wrong shape) is never shown
as empty or 0:

- with an earlier answer on screen: it stays, dimmed, under «Хуучирсан · сүүлд
  амжилттай HH:MM» (the server's time of the last successful answer), what
  failed and «Дахин оролдох»;
- without one: an error line saying what failed, with «Дахин оролдох»;
- «Хоосон» only after a successful answer with 0 rows;
- «Ачаалж байна» only while the first answer for this choice is on its way.

Every answer is checked before anything is drawn from it (the snapshot, the
candles, each outcomes page, «Нэмэлт хэмжүүр», the swing view, the backtest, the stats, the news, the marker groups,
the MT5 list, both cones, both ledger answers); one of another shape is a failure (an outcomes page whose `realistic`
block does not add up says so in that block only). The failed
request is asked again after the server's `Retry-After` (5 s to 5 min) or 30 s.
The test e-mail goes through the shared POST helper with the same 15 s limit; a
200 whose body cannot be read, a time-out or a lost connection say that it is
not known whether the e-mail went out. When the display zone changes, the chart
reloads (a load that was to start the view afresh and is still on its way is
replaced by one that also starts afresh) and every panel with times is drawn
again at once.

- «Дараагийн swing» (plain words since 2026-11-25): «Том зураг (1 цагийн
  график): өгсөж байна / уруудаж байна / тодорхой чиглэлгүй» from `state`;
  «Ойрын хөдөлгөөн (15 минутын график): …» from the latest M15 break or retest
  only (`reasons`, by `at`); «⚠ Хоёр нь зөрж байна: итгэл бага» when the two point
  different ways, «Хоёр нь нэг чиглэлтэй» when they agree; the levels as sentences
  with what each level is; a closed «Дэлгэрэнгүй» with the analysed candle, the
  H1 structure and at most the last 3 M15 events; the experimental F1 / F2
  agreement of the card's signal, and that it never changes a signal. It is
  marked «Хуучирсан» while the feed is late or down, while the server is lost, or
  when the analysed candle closed more than two M15 candles ago by the page's
  clock. The switch «Эдгээр түвшнийг график дээр зурах» draws the levels as price
  lines and removes them.
- The two tabs follow the ARIA tabs pattern: Left / Right move to the previous /
  next tab (wrapping), Home to the first, End to the last; the chosen tab is
  selected and focused, the other is out of the Tab order.
- The six timeframe buttons show the latest confirmed signal in each interval: the last time the five checks agreed,
  not the market now. Since 2026-12-17 (the owner asked why all six said SELL) each says its age, «5/5 SELL · 9 цаг»
  (the line under the chart «… (9 цагийн өмнө)»), and is faded once older than 4 candles of its interval. An arrow marks its qualifying candle (`candle_time`, UTC open). The selected signal text uses the decision time (`signal_time`, UTC close). On entry intervals a new qualifying episode produces a signal even when another position occupies the shared slot. The switch «5/5 ба симуляц» (off by default since 2026-12-16) controls these arrows («5/5 BUY» / «5/5 SELL») and the position boxes; see "The announced signals come first on the chart". The client identifies imported signals from the previous M15 strategy by `origin: "legacy_m15"`. Hourly and four-hour direction signals carry `origin: "trend"` and use the five checks on their own closed candles.
- When inspecting the announced journal, signal markers of one swing (the same `leg_id`) are one marker «BUY ×3 ▸»; a
  click on it opens it into «BUY 1/3 ▾», «2/3», «3/3», and a click on one of those
  closes it. A signal without a known leg is its own marker.
- «Дэлгэц дүүргэх»: the Fullscreen API on the chart block; refused, absent
  (iPhone) or unanswered for 1.5 s, the block fills the browser window instead.
  The same chart and streams go on; the timeframe, the zoom and the scroll are
  kept. Full screen expands «Давхарга» and restores its previous state on exit.
  «Дэлгэц дүүргэхээс гарах» or Esc leaves. A late answer to a full-screen
  request changes nothing.
- «MT5 ханш тулгах»: Bid and Ask typed by hand (a decimal comma is fine),
  checked on the page as the server does, then POSTed as typed. 409 shows the
  reasons in Mongolian and «Тийм, хадгалах» sends them again with
  `confirm: true`; at most one send every 2 s. The answer shows «Гараар
  оруулсан MT5 ханш», the source's bid / ask of that moment, the signed
  differences MT5 − source, both spreads, the check time in the display zone
  and UTC, and the last 20 readings of this feed with the progress toward 20
  readings in 6 hours. These numbers are never drawn or used by the chart or
  the signals.

## Market hours (2026-12-17)

The live filter (`LiveFeed`'s default `closed_hours`, and the 5/5 study's paper and selective entries in
`core/multiframe`) asks `core.sessions.calendar_closed`: gold's hours in New York time (the daily break 17:00-18:00,
closed Friday 17:00 to Sunday 18:00), with US summer time by date (from 2027-03-14 the break and the Friday close move
to 21:00 UTC, the Sunday open to 22:00 UTC), plus CME's holiday schedule for gold, which retail XAUUSD brokers copy
(some stop a few minutes earlier):

- closed all day, on the observed weekday: New Year's Day (a Saturday one is not observed, a Sunday one moves to
  Monday), Good Friday, Christmas (a Saturday one moves to Friday, a Sunday one to Monday): no trading from 18:00 New
  York the evening before to 18:00 that day (Sunday 18:00 after a Friday);
- Christmas Eve when Christmas falls Tuesday to Friday: trading stops at 13:45 New York;
- Martin Luther King Jr. Day, Presidents Day, Memorial Day, Juneteenth (from 2022), Independence Day (observed),
  Labor Day, Thanksgiving: a halt from 14:30 New York (13:00 on a Friday) to 18:00;
- the Friday after Thanksgiving: trading stops at 14:45 New York (CME's metals close since 2024; 13:45 before);
  New Year's Eve is a normal day.

Researched 2026-12-17 from CME's holiday calendar (as quoted by futures brokers and calendars; cmegroup.com refuses
automated reading) and XAUUSD notices of retail brokers. MOT Capital publishes none: its XAUUSD sessions are in MT5
(Symbol specification) and its own notices. While the market is closed a proposal is blocked (`MARKET_CLOSED`, not
journaled or announced), and the card says so; on a holiday the tick's `market_holiday` names it and the card says
«Баяр: …, … -д нээгдэх төлөвтэй» («байж магадгүй»: the broker's calendar is not confirmed), and the market-analysis
panel's line adds «Баярын хуваарь: брокер хаалттай байж магадгүй (магадлал баярыг тооцоогүй)».

Since 2026-12-23 the chart goes by the same calendar: no candle of closed hours is sent to the page, and the chart
stands still while the market is closed ("Market hours only" above).

The 5/5 study's H1 / H4 history is worked out again from the stored candles at every refresh, under the current
rule: episodes in the daily break, the US summer hour or a holiday halt may differ from what the page showed before
2026-12-17. The 5/5 research scripts built on `core/multiframe` (compare_timeframe_stops, signal_direction_data and
its users) follow `calendar_closed` too; their reports from before 2026-12-17 used `probably_closed`.

The S1 experiment (docs/prereg/2026-12-10-s1-swing-first.*): the filter is part of C0, so the change is recorded in
addendum 2. The journal's meta `market_hours.calendar_since` holds the moment of the change (written once at the
first start with this build), and backend/scripts/evaluate_s1.py reports the rows before and after it apart
(descriptive). The rows decided from S1's start (2026-12-10) to 2026-12-24 18:45 UTC are the same under either
rule (addendum 2, B2). The earlier C0 filter change, commit 3fe75da (the H1 score from the H1 candle closing at
floor(at / 3600) x 3600, else INSUFFICIENT_BARS; the market-hours test also at the dispatch moment, MARKET_CLOSED),
reached the server at 2026-12-13 13:39:01 UTC without an addendum; addendum 3 (frozen 2026-12-21) records it with a
read-only no-effect check (0 of 1,076 replayed decisions differ; its limits are stated there). The rows before and
after it are pooled; evaluate_s1.py reports the split (`FILTERS_SINCE = 1797169141`) descriptively, never tested apart.

What stays on the old rules: `core.sessions.is_open` and `HOURS_LABEL` (the level-hit model was fitted under them;
the panel hides percentages for windows not wholly open under them, holidays not known there), and
`pricecheck.probably_closed` (fixed UTC hours, US winter time all year) for the forecast's `market_closed` feature and
the scripts that call it directly (backtest.py, compare_rules.py). An MT5 reading is flagged `market_closed` when either
rule says closed (mt5check, compare_prices.py), so earlier readings keep their flags and holiday readings are flagged
too. The simulated outcomes still settle on the source's candles at any hour (weekends and holidays included): a
separate decision. Since 2026-12-21 the extra measure `hours` («Брокерын цагаар тооцвол», "More realistic conditions"
above) settles the same signals on `calendar_closed` beside them, never in their place.
