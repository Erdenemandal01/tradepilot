# TradePilot AI: plan v0.3

English working copy of the plan for coding sessions. The Mongolian original
lives in the owner's Claude Docs artifact "TradePilot AI — 24/7 сигналын вэбийн
төлөвлөгөө v0.3". If the two disagree, ask the owner.

## 1. What this is

A website that runs 24/7 on a server, reads the XAUUSD price and the news,
and tells a small private group when to enter, at what price, and where to
put the stop loss and take profit, with the reasons. Signals go out by email
and are shown on a password-protected dashboard.

The owner trades by hand on MT5. The system never places orders and has no
broker connection.

Signal quality is not promised. It is measured, by backtest and by the live
signal log.

## 2. Scope of v1

In:
- Collect the price 24/7 and build M15 and H1 candles.
- Scoring rule, H1 confirmation, news window.
- Signals with entry zone, SL, TP and a validity period.
- Economic calendar and an hourly AI digest of headlines.
- Email notifications, password-protected dashboard.
- Backtest report and a live signal log with outcomes.

Out:
- Sending orders, automated trading, any MT5 or broker connection.
- Position sizing or money-management advice.
- Analysing every headline within seconds.
- A public signal service.
- Machine-learning price prediction, multiple symbols.

## 3. Budget: start at $0

Every external source sits behind an interface. A free source is replaced
only when measurement shows it is the bottleneck.

| Part | Free option | Trade-off | Paid fallback |
| --- | --- | --- | --- |
| Price | Binance XAUUSDT perpetual, public market data | Not spot XAUUSD, so it differs from the broker's price. Keyless access confirmed from the owner's network on 2026-11-11; reachability from the server region is checked in Phase 9. Listed 2025-12-11, so history is short. | none |
| Price, backup | Twelve Data Basic: 8 credits/min, 800 requests/day | Unclear whether XAU/USD is on the free plan; "internal non-display usage only". | Grow, $29/month |
| Server | Oracle Cloud Always Free (Arm, 2 OCPU / 12 GB) | Free terms were halved in June 2026 and can change again. | small VPS |
| Server, backup | Owner's own computer, always on | Signals stop when the PC or its internet is down. | small VPS |
| Calendar | An economic-calendar API with a free tier | Rate limits; pick the provider in Phase 5. | none |
| AI digest | Gemini API free tier; since 2026-12-04 OpenAI API (owner's paid account, `gpt-6-luna`) | Gemini's free tier was refused for the owner's project (HTTP 403, 2026-12-04). Limits vary by model and project and are not guaranteed, so one digest per hour, not one per headline. | pay per token (gpt-6-luna: $0.10 / $0.50 per 1M input / output tokens, 2026-12-04) |
| Email | Gmail SMTP with an app password | 500 emails per 24 hours (plenty). Needs 2-Step Verification on the sending account. Email can be delayed or land in spam. | transactional email service |

Sources checked on 2026-11-11: twelvedata.com/pricing.md, the InfoQ report on
Oracle's free-tier limits, ai.google.dev/gemini-api/docs/rate-limits,
Cointelegraph's report on Binance gold perpetuals, the Nylas guide to Gmail
SMTP settings.

## 4. Architecture

One worker process computes a signal each time a candle closes, stores it and
sends it. The web app only shows stored results.

Interim (since 2026-11-22, until Phase 6): the web process runs the live loop
itself (`backend/app/live.py`) and keeps candles and decisions in memory. See
`docs/WEB.md`.

```
price sources (Binance XAUUSDT, Twelve Data, CSV)     news sources (calendar, RSS)
                |                                                |
                v                                                v
        +---------------------- worker, 24/7 ----------------------+
        |  core/: indicators, score, filters,   <--  news/: calendar window,  |
        |         entry zone, SL, TP, backtest       hourly AI digest (grades only) |
        +-------------------------------------------------------------+
                                   |
                                   v
              signal: side, entry zone, SL, TP, grade, reasons
                   |                                   |
                   v                                   v
        SQLite (candles, signals, outcomes) ---> web dashboard      email
                                                  (login)             |
                                                     |                |
                                                     v                v
                                   the owner decides and trades by hand on MT5
```

| Part | Technology | Role |
| --- | --- | --- |
| Price sources | `binance_source.py`, `twelvedata_source.py`, `csv_source.py` | One `DataSource` interface. Tests and backtests run on CSV. |
| Worker | Python 3.11+, asyncio | Collect candles, compute signals, track outcomes, notify |
| Core | pandas, NumPy | Indicators, score, filters, backtest. No external connections. |
| News | calendar API, RSS, OpenAI or Gemini API | Event window, hourly digest |
| Storage | SQLite | Candles, signals, outcomes, digests |
| Web | FastAPI, HTML / JavaScript, Lightweight Charts v5 | Dashboard, login |
| Notifications | SMTP email | Signals and system alerts |
| Deployment | Docker Compose, HTTPS reverse proxy | Everything on one server, restarts by itself |

Target layout:

```
tradepilot/
├─ CLAUDE.md
├─ docs/PLAN.md
├─ requirements.txt
├─ .env.example
├─ docker-compose.yml          # Phase 9
├─ backend/
│  ├─ app/
│  │  ├─ main.py               # FastAPI: API, login, static files, live stream
│  │  ├─ live.py               # live feed loop (in memory until Phase 6)
│  │  ├─ auth.py               # password hash, session cookie, login throttle
│  │  ├─ worker.py             # 24/7 loop: candle -> signal -> notification
│  │  ├─ config.py             # .env settings
│  │  ├─ store.py              # SQLite
│  │  ├─ notify.py             # email (SMTP)
│  │  ├─ core/
│  │  │  ├─ indicators.py      # EMA, RSI, MACD, ATR
│  │  │  ├─ candles.py         # candle schema, gaps, M15 -> H1 aggregation
│  │  │  ├─ pricecheck.py      # feed vs broker price report
│  │  │  ├─ signal.py          # score, levels, entry zone
│  │  │  ├─ filters.py         # H1 confirmation, news window, grade
│  │  │  └─ backtest.py        # engine, metrics
│  │  ├─ datasource/
│  │  │  ├─ base.py            # DataSource interface
│  │  │  ├─ http.py            # stdlib JSON client
│  │  │  ├─ binance_source.py
│  │  │  ├─ twelvedata_source.py
│  │  │  └─ csv_source.py
│  │  └─ news/
│  │     ├─ calendar.py        # economic calendar
│  │     ├─ headlines.py       # RSS headlines
│  │     └─ digest.py          # AI digest
│  ├─ scripts/                 # candle collector, gap check, price comparison; history download, backtest runner
│  └─ tests/
├─ frontend/                   # index.html, login.html, static/ (CSS, JS, vendored chart library)
└─ data/                       # SQLite, CSV; not in git
```

## 5. Signal logic

Four steps: the M15 scoring rule proposes a side, filters decide whether it
is blocked, levels are computed, and the news digest sets a grade. Only fully
closed candles are used.

### 5.1 Scoring rule (M15)

Five conditions, each +1, 0 or -1; the sum runs from -5 to +5.
Sum >= +3 proposes BUY, sum <= -3 proposes SELL, otherwise HOLD.

| # | Condition | +1 (up) | -1 (down) |
| --- | --- | --- | --- |
| 1 | Long-term trend | Close > EMA200 | Close < EMA200 |
| 2 | Short-term trend | EMA20 > EMA50 | EMA20 < EMA50 |
| 3 | MACD vs signal line | MACD > signal | MACD < signal |
| 4 | MACD vs zero line | MACD > 0 | MACD < 0 |
| 5 | RSI(14) zone | 50 < RSI < 70 | 30 < RSI < 50 |

Equal sides score 0. RSI >= 70 or RSI <= 30 also scores 0.
Signal strength = abs(sum) / 5.

Indicator formulas: EMA is recursive, seeded with the first value. RSI and
ATR use Wilder's smoothing with an SMA seed. The MACD signal line is the
EMA(9) of the MACD line. A platform's own indicators may smooth differently.

### 5.2 Filters

If any of these holds, no signal is sent and the reason code is logged.

| Filter | Blocks when | Code |
| --- | --- | --- |
| H1 trend | BUY while the H1 score is below +1, SELL while it is above -1 | `HTF_CONFLICT` |
| News window | From 30 minutes before to 15 minutes after a high-impact USD event with an exact time (enforce mode; shadow mode records only) | `NEWS_WINDOW` |
| Market hours | XAUUSD is closed at the broker (weekends, for example). Needed because the Binance contract trades 24/7. | `MARKET_CLOSED` |
| Candle count | Fewer than 300 closed candles | `INSUFFICIENT_BARS` |
| Price age | Latest price older than 60 seconds | `STALE_FEED` |
| Duplicate | A signal in the same direction is still valid | `DUPLICATE` |

### 5.3 Levels

- Entry: close of the signal candle, a reference price.
- Entry zone: Entry +- 0.25 x ATR(14). If the price has left the zone, do not chase.
- SL: Entry - 1.5 x ATR for BUY, Entry + 1.5 x ATR for SELL.
- TP: Entry + 2.0 x ATR for BUY, Entry - 2.0 x ATR for SELL.
- Validity: 2 candles, 30 minutes on M15.

SL and TP are written both as prices and as distances from Entry. The feed
can differ from the broker's price, so the distances are applied to the real
fill price. At this SL / TP ratio the break-even win rate before spread is
1.5 / (1.5 + 2.0) = 42.9%.

### 5.4 News digest and grade

Once an hour the AI reads headlines and calendar results and returns a
structured view for gold: `bullish`, `bearish` or `neutral`, the main
reasons, and nearby risks.

| Grade | When |
| --- | --- |
| A | News direction agrees with the signal |
| B | News is neutral, or there is no digest |
| C | News direction is against the signal |

The digest never creates or flips a signal. It only grades. Its weight is
raised only after the log shows that grades relate to outcomes.

Built in Phase 8 (2026-12-03): B always carries its reason (neutral,
no_digest, disabled, expired, no_evidence, error, bad_sources); a digest
counts only while generated_at <= decision < expires_at; the grade is fixed
when the signal is decided and stored with it (core/grade.py, docs/WEB.md
"The grade").

Every number above (thresholds, 0.25, 30 and 15 minutes, 2 candles) is a
proposed starting value, not a validated strategy. Change them only with a
backtest, and bump `rules_version` each time.

### 5.5 Email template (numbers are made up)

```
Subject: [TradePilot] XAUUSD BUY · grade A · 4050.00

XAUUSD · M15 · BUY · grade A
Entry zone: 4048.00 - 4052.00 (reference 4050.00)
SL: 4038.00 (-12.00)    TP: 4066.00 (+16.00)
Valid until 09:30 UTC (30 minutes)
Score: +4/5 · H1 score: +2 · RSI 71.2 · ATR 8.00
News: bullish, <one-sentence reason>
Next event: US CPI, in 3 h 10 min
Status: experimental (backtest gate not passed)
Not financial advice.
```

## 6. Backtesting and measurement

The scoring rule and the H1 filter are tested on historical candles. The
news layer can only be measured on the live log, because the free path has
no archive of past news.

Historical test rules:
1. Download M15 history from the chosen source into `data/` as CSV.
2. Evaluate on every closed candle. On a signal, enter at the next candle's
   open and compute SL and TP from that price.
3. One position at a time. If one candle touches both SL and TP, count SL first.
4. Costs: spread is a parameter, set from the broker's real spread.
5. Tune on the first 70% of the data, evaluate only on the last 30%.

Metrics: number of trades, win rate, expectancy (R), profit factor, max
drawdown (R), longest losing streak. 1R is the distance to the SL.

Gate: at least 100 trades on the last 30% and positive expectancy after
costs marks signals "backtest passed". Otherwise signals carry the status
"experimental" and the rules go back to Phase 2. 100 and 70 / 30 are
proposed starting thresholds.

Gate result (Phase 4, 2026-11-24, docs/reports/2026-11-24-phase4-backtest.md):
the gate as written is met at every tested cost (0.13 USD: one measured MOT
Capital spread reading, spread only, no commission, 2026-11-11 07:44 UTC,
likely a lower bound; 0.30 and 0.60 USD round trip: estimates) for the
current rule and for F1 and F2, but every 95% interval of
the average net R includes 0, so no edge is shown. Current rule at 0.30,
last 30%: 615 closed trades one position at a time, win rate 45.7% [41.8%,
49.6%] (break-even 44.0% at these sizes), average net R +0.039 [-0.051,
+0.130]. F1: 289 closed, +0.038 [-0.091, +0.168]; F2: 222 closed, +0.045
[-0.103, +0.201]. Costs other than the one spread reading are estimates, and
the broker hours are assumed. Signals stay "experimental"; F1 and F2 stay
experimental and are never live. Whether anything becomes "backtest passed"
is the owner's decision.

Rule research (2026-11-24 / 25, docs/reports/2026-11-24-signal-research.md and
docs/reports/2026-11-25-market-data-research.md, Mongolian summaries beside
them): two pre-registered searches for a better rule (first: repeat control,
H1 agreement, hours, volatility, exits, limit entry, an H1 rule; second:
order flow, open interest, taker ratio, funding, silver), 35 in-sample rows =
33 distinct configurations, finalists checked once on the last 30%. None
passed (every 95% day-block interval includes 0). E1 (the same signals with
TP 3.0 x ATR, SL 1.5 x ATR) had the best out-of-sample average (+0.10 R at
0.30) and also failed. The live rule is unchanged. At the owner's approval E1
is observed in shadow only (built 2026-11-25, `core/shadow.py`, the journal's
`shadow_outcomes`, `/api/outcomes` "shadow"): announced signals decided after
the observation start, which is stored once in data/signals.db when the
server first runs this code and shown on the page; never announced; no
conclusion before more than 100 closed trades.
2026-12-21: E1's decision rule is pre-registered and frozen
(docs/prereg/2026-12-21-e1-decision.*, frozen 2026-12-21 13:00:02 UTC; E1's
+0.10 R was the highest out-of-sample average of the three finalists, a
post-hoc observation). One offline run of backend/scripts/evaluate_e1.py
after 101 closed on-time E1 trades: PASS only if the UTC-day bootstrap lower
bounds of E1 and of E1 - C0 are above 0 at 0.30; else the E1 question is
closed (no edge shown). It was fixed after the data were seen (on-time
sample: 86 closed, E1 -0.047, E1 - C0 0.000 [-0.323, +0.306]; a PASS is out
of reach), so it is a stopping rule, not a blind test. CLAUDE.md "Status",
docs/WEB.md "Shadow E1".

Live log: the worker follows the price after each signal and records
whether TP was hit, SL was hit, or the signal expired. Grades A, B and C
are reported separately. Built in the web app (2026-11-24, before Phase 6):
the signal journal `data/signals.db` (SQLite) keeps one row per sent signal
across restarts with its simulated outcome (`core/simulate.py`: entry only in
the zone while the signal is valid, the order inside one candle settled with
M1 candles or left "uncertain", an estimated cost) and, apart from it, the
old reference touch of the feed's SL / TP (never counted in P&L). Shapes in
docs/WEB.md, "Signal outcomes".

Price difference: in Phase 3 record the source price next to the broker's
MT5 price 20 times and report the mean and maximum difference. If the
difference is larger than the entry zone, change the source.

Prediction ledger (built 2026-12-20; `core/retdist.py`, `core/ledger.py`,
`backend/app/ledger.py`, docs/WEB.md "The prediction ledger"): a live,
write-once record of what each model says at every closed M15 candle about
the price 15 min, 1 h, 4 h and 24 h later, written within 60 s of the close
and settled once from the same feed's closed candle. Models: a climatology
baseline (the last 90 days' moves over that horizon; "neutral" is their
smallest third) and the ridge forecast at 15 min and 1 h; "the price stays"
and "one third each" are the references. Scored with the three-class Brier
score and its skill against the baseline and against thirds, the hit rates
beside the constant calls, range coverage and the central error. One record
per feed, model version and horizon, never pooled. The reading rule is
pre-registered (`docs/prereg/2026-12-20-prediction-ledger.*`; no row is
written before the owner's freeze): nothing is concluded before 8 weeks,
2,000 scored rows and 100 non-overlapping slots; then one frozen evaluation,
"passed the pre-set bar" or not, never "confirmed", and a pass changes
nothing that is announced. It measures; it is not a new model, and section 2
stays as it is.

Past results do not prove future profit.

## 7. API and notifications

Everything except `/api/health` requires login. All times are UTC Unix seconds.

| Method | Endpoint | Purpose |
| --- | --- | --- |
| POST | `/api/login` | Log in with the password, receive a session cookie |
| GET | `/api/health` | Worker, source, age of the last candle |
| GET | `/api/quote` | Latest price and the source name |
| GET | `/api/candles?timeframe=M15&limit=500` | Candles |
| GET | `/api/signal/latest` | The valid signal, or the reason code for none |
| GET | `/api/signals?limit=100` | Signal log with outcomes |
| GET | `/api/news` | Upcoming events, latest AI digest |
| GET | `/api/stats` | Backtest and live metrics (announced signals); by grade from Phase 8 |
| GET | `/api/outcomes?period=&side=&origin=` | Simulated outcomes of the sent signals, with counts and win rate (origin: announced or all) |
| GET | `/api/swing` | Next-swing view (H1 structure, M15 levels), beside the signals |
| GET | `/api/backtest` | Phase 4 backtest summary |
| POST | `/api/mt5-check` | Compare MT5 prices typed by hand with the source's bid / ask |
| GET | `/api/mt5-checks` | Recent MT5 readings and progress toward 20 |

The live page also uses `GET /api/state` (one snapshot) and `GET /api/stream`
(server-sent events, one tick per feed cycle); shapes are in `docs/WEB.md`.

Two kinds of email are sent: signals and system alerts. An alert goes out
when no price has arrived for 5 minutes or the worker has restarted. A signal
is valid for only 30 minutes, so the email states the expiry time. No signal
is ever produced from a made-up price.

## 8. Phases

| Phase | Build | Done when | External dependency |
| --- | --- | --- | --- |
| 0. Repo and environment | GitHub repo, layout, `CLAUDE.md`, test setup, empty FastAPI app | `pytest` passes. `GET /api/health` answers. | no |
| 1. Indicators | `core/indicators.py`: EMA, RSI, MACD, ATR | Unit tests on hand-computed data pass. | no |
| 2. Scoring rule | `core/signal.py`: 5 conditions, thresholds, levels, entry zone | Tests for +1 / 0 / -1 of each condition, the thresholds at exactly +-3, and fewer than 300 candles pass. | no |
| 3. Price source | `DataSource` interface, Binance and Twelve Data adapters, CSV, M15 to H1 aggregation | Candles collect for 24 hours without a gap. A report compares 20 readings with the broker's price, and a source is chosen. | price API |
| 4. Backtest | History download script, `core/backtest.py`, report | Engine tests pass: SL first when a candle touches both; no future candles used. The M15 report exists. | history download |
| 5. Filters | `core/filters.py`: H1 confirmation, calendar window, duplicates | Each filter's tests pass. A backtest with and without the H1 filter is compared. | calendar API |
| 6. Worker and email | 24/7 loop, SQLite, notifications, outcome tracking | A test signal arrives by email within 1 minute. Cutting the source produces an alert. | SMTP account |
| 7. Web | API, login, dark dashboard in Mongolian (section 11) | A request without login gets 401. Chart, signal, log and metrics are visible. | no |
| 8. AI digest | RSS headlines, OpenAI or Gemini, grades | A structured digest appears every hour. When the AI fails, signals still go out with grade B. | OpenAI or Gemini API |
| 9. Deployment | Docker Compose, HTTPS, data backup | After a server restart everything comes back by itself. 72 hours without interruption. | server |
| 10. Observation | Log signals for 2 to 4 weeks | A report compares live results with the backtest, and a decision on next steps is made. | no |

Stop after Phase 4 and review the backtest gate together with the owner.

Phase 4 status (2026-11-24): done, stopped for the owner's review. History
download (`backend/scripts/backtest_data.py`), engine (`core/backtest.py`:
next open, one position, SL first, no future candles; tests pass), the
zone-fill simulator (`core/simulate.py`), the swing view and the experimental
filters F1 / F2 (`core/swing.py`), assumed broker hours (`core/sessions.py`),
the runners (`backend/scripts/backtest.py`, `compare_rules.py`) and the
report (docs/reports/2026-11-24-phase4-backtest.md). The gate as written is
met at the tested costs (one measured spread reading and two estimates), but
every 95% interval includes 0 (section 6).
F1 and F2 are experimental only. The results are on the dashboard
(`GET /api/backtest`).
Even without passing the gate, signals may flow from Phase 6 with the status
"experimental" while the rules are improved.

Phase 5 status (2026-11-24, at the owner's request): built, shadow mode by
default. (Trading Economics' calendar API turned out to need its Enterprise
plan; the free `official` provider below replaces it.)
The calendar sits behind one interface (`backend/app/news/`): a CSV file kept
by hand or a test fixture, the Trading Economics adapter (one frugal request
per refresh, a daily cap, back-off, the key only as a SecretStr) and a fake
for tests. A background thread refreshes it (6 h for Trading Economics, 1 h
for CSV), keeps the last good snapshot in memory and in
`data/calendar_cache.json`, and records each event's revisions with the
moment they were first seen. The window rule ([T - 30 min, T + 15 min), high
impact, USD, exact time, not cancelled or postponed) is pure
(`core/newswindow.py`, `core/filters.py`) and takes the windows as input; a
decision is checked against the windows known at its close and, when it is
announced late, at the moment the feed dispatches it (an older candle of a
catch-up after an outage, never announced, only at its close). Modes: off,
shadow (default: send and record), enforce (block as NEWS_WINDOW); in enforce
mode an unavailable calendar follows `TRADEPILOT_NEWS_UNAVAILABLE_POLICY`
(allow / hold). In enforce mode a blocked signal is not the previous signal
for later candles, so later DUPLICATE codes and run counts can differ from
off and shadow (which give the same decisions). Every live
decision the filter touched goes to `data/news_decisions.db`, and the restart
replay keeps those decisions. `GET /api/news` is in docs/WEB.md. The default
provider is `off`, so nothing changes on a running server until the owner
sets `TRADEPILOT_CALENDAR_PROVIDER`. A keyless request to Trading Economics
was refused (401) on 2026-11-24; the adapter is tested against fixtures in
the documented shape only. The page's news panels were added on 2026-11-25
(next-event tile, calendar card, window banner, digest status, all from
`GET /api/news`; docs/WEB.md "News"). Trading Economics' calendar API turned
out to need its Enterprise plan, so on 2026-12-03 the owner approved a free,
keyless provider, `official` (`backend/app/news/official/`): BEA's release
schedule (GDP, PCE), the Federal Reserve Board's calendar (FOMC), the New York
Fed's monthly Economic Indicators Calendar (the main US releases) and Forex
Factory's weekly export (used only inside the filter), combined by kind and New
York date; where sources disagree a window opens at each time, and a source that
fails, or answers with a row it cannot read, never marks an event removed nor
moves the time an agency gave (its last answer stands in, at most 3 days).
Forex Factory's data never leaves TradePilot (the AI digest gets none of it).
Refresh 3 h, one counted request per refresh, still shadow mode. Still open for Phase 5's acceptance: a real run of a calendar
provider on the server, and the backtest with and without the H1 filter.

Phase 8 status (2026-12-03, at the owner's request, step 3 of the outside
news audit's section 6): built with a fake; the Gemini key is pending (the
owner adds it to `.env`), and the digest is OFF by default. Official
headlines (`backend/app/news/headlines.py`: the Fed's monetary-policy press
releases, RSS 2.0, and BLS Employment Situation and CPI releases, Atom; an
allow-list, stdlib parsing with a size cap, DTDs and entities refused,
de-duplicated in `data/news_headlines.db`, refreshed every 30 minutes by its
own thread with a daily cap). One digest per UTC hour
(`backend/app/news/digest.py`): input as of the slot's start (headlines
published before it, calendar events already released with their actual
values, the next 24 h of events as risks only), structured JSON checked again
on the server (enum, types, lengths, Mongolian summary, every source id from
the input or `bad_sources`), times, model and prompt version set by the
server, every failure stored with its reason and no digest invented, one slot
per hour across restarts and runners (the slot is the SQLite primary key).
Grades (`core/grade.py`, pure): A / B / C with distinct B reasons, fixed when
the signal is decided and stored in the journal (schema 4, a backup first,
legacy rows B `before_phase8`); the card, log, API, notification and email
show the same stored value; `/api/stats` "by_grade" counts announced signals
graded after grading started. Grades are measured only from now on. The Gemini
adapter follows Google's documentation (read 2026-12-03: generateContent with
`generationConfig.responseFormat.text`) and was tested only against answers in
that documented shape. 2026-12-04: the owner added his Gemini key; one
owner-approved test request got HTTP 403 "free tier is not available for this
project" (the key is recognised; that Google project needs billing). The same
day, at the owner's request, a second provider was added: OpenAI's Responses
API with strict Structured Outputs (`OpenAIDigestProvider`, default model
`gpt-6-luna`, `store` false, reasoning effort low, no temperature, built from
OpenAI's docs read 2026-12-04; its tests use answers in the documented shape
only, never OpenAI). `TRADEPILOT_DIGEST_PROVIDER=auto`
(default) uses OpenAI when `TRADEPILOT_OPENAI_API_KEY` is set, else Gemini; a
provider never uses the other's key; the daily cap, slots, checks and grades are
unchanged. The owner added his OpenAI key; the first real digests came on
2026-12-07: 5 slots ready (gpt-6-luna, all neutral, each from one BLS headline),
the other slots logged to 2026-12-09 no_evidence (no request sent), no errors.
Still open for Phase 8's acceptance: an hourly digest while the server runs
without gaps (it runs only while the owner's PC is on and he is logged in).

Status: Phases 0, 1, 2 and 4 are done (Phase 4 on 2026-11-24, waiting for the
owner's review of the gate); Phase 5 is built, server and page (above), with a
real run of a calendar provider (official) on the server and the H1 backtest
still open; Phase 8 is built
with fakes (above): Gemini refused the owner's key (403, billing); OpenAI added 2026-12-04 with the owner's key,
first real digests 2026-12-07. Phase 3 code is done (2026-11-11); its
acceptance checks wait on the owner: a 24-hour collection run
(`collect_candles` then `check_candles`) and 20 MT5 readings
(`compare_prices`, then `--report`). Then a source is chosen.

Web brought forward (2026-11-22, the owner's request: "go straight to the web;
get the data without delay, process it well, notify me"). Built: login, the
Mongolian dashboard of section 11, a live feed that asks the source every 2
seconds and pushes to the page, the H1, duplicate, stale-feed and market-hours
filters (`core/filters.py`; market hours by a rule of thumb until the broker's
hours are known), browser notifications and email through SMTP when it is
configured. Not built: the news window, storage, the separate worker, outcome
tracking beyond what the candles in memory show, backtest, AI digest. Signals
are untested and labelled experimental. Phase 3's acceptance checks are still
open (the collector stopped after 5.25 hours on 2026-11-11; no MT5 readings).

Web, five-screen rebuild (2026-12-04, the owner's request: check the data, then rebuild the
page on his five-screen UI map with the real API and data). Server side, additive, no schema
change, the real database untouched: `GET /api/outcomes` pages its rows (`limit`, keyset cursor
`before`, `rows_total`, `next_before`) and counts the origins apart (`stats_by_origin`: live,
late, replay; never one blended win rate), its `stats` still over every filtered row; one build
for the pages and their files (read once at start-up, `?v=<build>` links, `<meta
name="tp-build">`, `build` in `/api/state`, a file of another build is a 404); the signal
timeframe is refused unless M15 (the simulator's candle); MT5 readings count per source AND
symbol; feed-separation tests for every part of the feed key (docs/WEB.md). The page itself
(five hash-routed screens, dark green and lime, failure states on every panel) is built in
frontend/ in the same rebuild; see section 11.

Phase 3 findings so far (2026-11-11):
- Binance XAUUSDT answers keyless from the owner's network (Mongolia):
  klines and bookTicker both work. Binance spread was 0.01.
- The contract (`TRADIFI_PERPETUAL`) was listed on 2025-12-11, so Binance has
  only about 11 months of history. That limits Phase 4: check that the last
  30% still holds 100 trades, or take history from another source.
- Twelve Data needs the owner's free API key; the adapter is tested against
  assumed response shapes only (nothing was ever recorded from the real
  service). Whether XAU/USD is on the free plan is still unknown.
- Feed versus broker, one data point so far: the MT5 reading of 07:44 UTC on
  2026-11-11 (4062.08 / 4062.21) was about 6.6 USD below Binance's
  one-minute bar of that minute (4068.57 to 4069.09), while the entry zone's
  half width that day ran from about 1.3 to 3.5 USD. If the 20 readings
  confirm a steady offset of that size, the feed needs a fixed offset
  correction or a spot source; `compare_prices --report` says which.
- Data terms: Binance and Twelve Data display rights are not yet checked.
- Dev PC: Windows Smart App Control blocks pandas 3.x DLLs, so
  requirements pin pandas below 3.
- Code review of 2026-11-11 (docs/reviews/2026-11-11-phase3-review.md): 25
  findings; each was then checked by hand and 23 are fixed. The main ones: a
  candle counts as closed only when the source lists a newer one (Binance
  can serve a just-closed candle in a pre-close state for a few seconds, and
  the PC clock can be wrong); transport errors, a locked CSV and HTTP 429 no
  longer stop or endanger the collector; `check_candles` compares every
  saved candle with the source; `compare_prices` judges each reading against
  the entry zone of its own moment, drops slow or doubtful readings and
  needs 20 readings in at least 6 different hours for a verdict.
- Still open from that review, for the owner to decide before Phase 4:
  weekend candles of the 24/7 Binance contract reach the indicators as if
  XAUUSD had traded (about 196 quiet M15 candles per weekend). Blocking
  signals during closed hours (Phase 5) does not remove them from the EMA,
  RSI and ATR windows or from the backtest.

Early observation for Phases 4 and 5 (2026-11-11; an ad hoc script on real
Binance candles made while preparing the UI mock-up, not a backtest): with
the H1 filter and the duplicate rule as written, a trend produces a
same-direction signal every 30 minutes (21 signals on 2026-11-11). In that
55-hour window 13 of 60 signals reached TP before SL, against a 42.9%
break-even. The sample is far too small and too correlated to conclude
from, and it ignores spread and the news filter; Phase 4 measures this
properly. The duplicate rule probably needs to be stricter, for example no
new signal while an earlier one in the same direction is still open.

## 9. Safety and limits

The system cannot trade by construction: no order functions, no broker
account, no trading API keys.

- Login: every page and API route is password-protected. Passwords are
  stored hashed, traffic goes over HTTPS. Wrong passwords slow down per
  client address with a global net (docs/WEB.md, "Login"). A browser that has
  logged in before is not held by the global net, so a guesser with many
  addresses cannot keep the owner's own browser out; a browser that never
  logged in can be kept waiting while such an attack runs.
- Secrets: API keys and the SMTP password live only in the server's `.env`.
- No fabricated prices: when the source is down, signals stop and an alert is sent.
- Unvalidated signals are labelled "experimental".
- The AI makes no decisions: the digest only grades, so a misread or
  invented headline cannot change a signal's side or levels.
- Data terms: check each source's terms of use, in particular the right to
  display prices to others, in Phase 3.
- No public distribution: offering trading signals to the public is
  regulated in some countries. Get legal advice before widening the audience.
- Signals are not financial advice. Spread, slippage and the price
  difference change real results. The system gives no lot-size advice.

## 10. Open questions

- ~~Which broker's MT5 does the owner trade on?~~ Answered 2026-11-11: MOT Capital,
  MT5 demo account, leverage 1:500, web terminal at mt5-demo.motcapital.com/terminal.
  Phase 3 compares the feed with this terminal's gold price.
  Gold symbol at MOT Capital: `XAUUSD` ("Contract for Spot Gold"), 2 decimals.
  One spread reading: bid 4062.08 / ask 4062.21 = 0.13 USD, at 2026-11-11
  07:44 UTC (Asian session, no news). Spreads widen around rollover and news,
  so take more readings in Phase 3 and set the backtest spread from them.
- Is M15 still the main timeframe? (Phase 4)
- Which email addresses receive signals, and which Gmail account sends them? (Phase 6)
- ~~Server: Oracle's free server, or the owner's own computer running 24/7?~~
  Answered 2026-11-24: the owner's own PC behind Tailscale Funnel
  (https://desktop-k6v59e8.tailc19013.ts.net); docs/DEPLOY.md.
- What are MOT Capital's real XAUUSD spread and commission? The simulated
  outcomes use an estimated 0.30 USD round trip until then
  (`TRADEPILOT_OUTCOME_COST_USD`).
  Oracle sign-up may require a card. (Phase 9)
- ~~Buy a domain name for the site? Needed for HTTPS. (Phase 9)~~ Not needed
  for now: Tailscale Funnel gives an HTTPS address under ts.net.
- What are MOT Capital's XAUUSD session hours (weekly open and close, the
  daily break)? Read them from the symbol's specification in MT5. Needed for
  the market-hours filter and for the price comparison. (Phases 3 and 5)
- Should candles from hours when the broker's XAUUSD is closed be removed
  before the indicators and the backtest see them? (Phase 4)
- When does a tracked signal end without reaching TP or SL (the "expired"
  outcome of section 6)? Until that is decided the log shows such a signal
  as "no outcome yet". (Phase 6)
  Proposed and built 2026-11-24 for the simulated outcomes (not yet
  confirmed by the owner): no entry when the zone was not touched while the
  signal was valid ("no_entry"); a time exit after 96 M15 candles (24 h).
- Should the signal emails be in Mongolian too, like the site? (Phase 6)
  Built in Mongolian for now; say if English is wanted.
- Show times in Ulaanbaatar time (UTC+8) on the site and in emails? (Phases 6 and 7)
  Built that way for now (`TRADEPILOT_DISPLAY_UTC_OFFSET_HOURS`).
- Should every signal of a run be announced, or only the first? A trend now
  gives a notification every 30 minutes.

## 11. Web UI direction (Phase 7)

The owner's requests of 2026-11-11, and his UI map of 2026-12-04 (below, "Five screens"), which
replaces the 2026-11-11 layout and look. Not yet in the Mongolian original of this plan.

### Five screens (2026-12-04, current; gold glass «Алтан шил» since 2026-12-17)

The owner's request of 2026-12-04: check the data, then rebuild the page on his five-screen UI
map (a clickable demo), wired to the real API and data; never copy the demo's fake data,
scenario selector or fake SVG chart. Built 2026-12-04 (docs/WEB.md "The page's layout and
panels").

- Five hash-routed screens with a left rail (icons in a column of glass, each word kept for screen
  readers and as its tooltip; a row with the words under the icons under 860 px): #live «Шууд самбар» (default), #history «Дохионы түүх», #research «Судалгаа»,
  #calendar «Календарь», #settings «Тохиргоо». One h1 per screen, focused on a change of screen;
  the streams and the polling keep running on every screen; one chart, whose view is kept
  while its screen is hidden; full screen with Esc and the window fallback.
- Palette (2026-12-17, «Алтан шил», the owner's choice from the design canvas; navy and blue from
  2026-12-14, dark green and lime before): warm brown-black with a pale gold accent: --bg #100b06, --panel
  #1c140b, --muted #d2bd9f, --line #3a2d1e, --gold #f0d4a4 (the accent, apart from the warnings' amber),
  --blue #8fb0ff (an old signal's focus lines only), --purple #a68aff (the experimental forecast only),
  --red #ff9b9d, --white #f7f0e4. The screen on show, a pressed segment and a chosen tab take a gold fill
  with dark words. On the chart canvas: up candles #32c8ac, down #f47787, the forecast pink dashed, an old
  signal's focus lines blue (never purple, never gold), the current entry zone warm white.
- Surfaces: glass, as on the design board (2026-12-17). The whole page sits in one translucent, blurred
  window over warm light and six gold coins (gradients, no pictures); every card is frosted glass of its own
  (one window with quiet tiles from 2026-12-14, a blurred panel per card from 2026-12-13). The rail is icons
  in a column of glass; the page's own letters everywhere. The moving background is gold particles. The key
  numbers stand above the chart and the layer toggles sit in one fold «Давхарга» (docs/WEB.md «The
  page's layout and panels»).
- «Шууд самбар»: the key numbers, then the big chart and the signal card; the interval («Интервал (лааны
  хэмжээ)») and the viewing range («Харах хүрээ») as two controls; a note when the chart's
  interval is not the M15 signal rule's; «Туршилтын таамаг» off by default, with «давуу тал
  батлагдаагүй» while the measured record shows no edge; the signal card says what, why and
  when, with the details in one closed «Үндэслэл»; «Дараагийн мэдээ» and «Сүүлийн дохио»
  (announced, «Симуляц») under it. Since 2026-12-20 «Таамаг» comes first under the chart, across
  its column: what each model wrote at the newest M15 close for 15 min, 1 h, 4 h and 24 h, the
  climatology baseline labelled as a comparison and not a forecast, every percentage beside its
  measured record, «давуу тал батлагдаагүй» until the ledger's pre-set bar is passed (docs/WEB.md
  "The prediction ledger").
- «Хэлбэлзлийн хүрээ» (2026-12-20), under the chart, full width: a volatility cone of the
  feed's own closed M15 closes for 4 h, 24 h and 7 days under three lookbacks (3 сар, 1 жил, Урт
  хугацаа), built from windows that started in the same market state, always beside how often
  the price really closed inside it (the exploratory back-test and the pre-registered forward
  log, each per market state, never pooled); «Хүрээ нь зорилт биш», a view only, no coverage
  figure typed into the page (docs/WEB.md "The volatility cone"). The chart's older range cone
  («Дараагийн үнийн хүрээ», `/api/range-cone`) stays as it is until it is moved to this model.
- «Хэлбэлзлийн хүрээ · Одоогийн хэлбэлзэл» (2026-12-24), before the next card: one band for the close 1 trading day
  later whose width follows the last 74 trading days; hidden until its one back-test has run (its pre-registration was
  frozen on 2026-12-24), and only one line under the next card when that fails (docs/WEB.md "The cone that follows the
  present").
- «Хэлбэлзлийн хүрээ · Урт хугацаа» (2026-12-23), last under the chart: bands for 1 and 5 trading days from the
  owner's daily spot file, a separate model and record (its pre-registration was frozen on 2026-12-24), empty until
  the file is imported (docs/WEB.md "The long-lookback cone").
- «Дохионы түүх»: named filters; counts from the server over every filtered row, «Зарласан»
  and «Дахин тооцсон» apart, never one blended win rate; 50 rows a page with «Цааш»; a row
  dialog with «График дээр харах», which refuses another feed in words.
- «Судалгаа»: «Давуу тал батлагдаагүй · симуляц, бодит арилжаа биш»; backtest, E1, grades
  and the forecast's record, with n and 95% intervals only where the API gives them, else
  «интервал тооцоогүй · n = X». Since 2026-12-20 «Таамгийн бүртгэл» comes last: the ledger's live
  record per horizon and model beside the climatology baseline, with the level-hit model's own
  live record beside it and never added to it; no back-test figure is blended in.
- «Календарь»: the release time, the watch window and the filter's mode apart; an event
  dialog with the real fields; the sources line; the AI digest as a fold.
- «Тохиргоо»: notifications and sound, the manual MT5 Bid/Ask check and its readings, a data
  status card (source, feed, chart stream, e-mail, calendar, digest, build), the alerts and
  the test e-mail button, labelled as sending a real e-mail.
- Failure states everywhere: a failed request is never shown as empty or 0; with earlier data
  «Хуучирсан · сүүлд амжилттай HH:MM» and «Дахин оролдох», without it an error line with
  «Дахин оролдох»; «Хоосон» only after a successful answer with 0 rows. One build for the
  page, its script and its stylesheet, with a «Шинэ хувилбар гарсан» banner and a reload
  button (never an automatic reload).
- Not built, on purpose: an automatic MT5 connection, deposits, NFT, an account balance, an
  invented profile or social links.

The constraints below still hold (signals only, our own feed's prices, Lightweight Charts with
its attribution, Mongolian Cyrillic fonts, UTC seconds in storage, colour never the only carrier
of meaning, every page behind login).

### The first direction (2026-11-11, replaced by the five screens)

1. Language: the whole site is in Mongolian (Cyrillic). Market terms that
   traders already use stay as they are: XAUUSD, BUY, SELL, SL, TP, M15, H1,
   ATR, RSI.
2. Easy to use: the current signal and what to do with it must be readable
   in a few seconds, without scrolling or clicking, on a laptop and on a phone.
3. Look: a dark "control room" dashboard built from cards, like the reference
   image the owner shared (a stock "space habitat operations dashboard"
   vector): deep navy background (dark green and lime since 2026-12-04, navy and blue since 2026-12-14, gold glass
   since 2026-12-17), rounded cards with thin borders, a slim top
   bar with a status pill, a row of small KPI tiles, chart cards, list cards
   with coloured status pills and thin progress bars, an alerts card, small
   uppercase card labels. The owner prefers this to a pure TradingView look.
4. Chart: take the chart's conventions from TradingView (tradingview.com):
   candles on a dark grid, the price scale on the right with a last-price
   tag, a legend with O H L C on the top-left, a timeframe switch above it.

Inspiration, not copies: no logos, artwork, icons or page assets from either
source, and our own name on the site.

Layout (2026-11-11, replaced on 2026-12-04 by the five screens above). The owner approved
this direction on 2026-11-11 from a mock-up (the design canvas "TradePilot самбарын загвар" in
the owner's Claude account: the desktop page, the phone layout and the other states of the
signal card):

- Top bar: site name, a status pill for feed and worker with the price age,
  the date and time, log out.
- Left rail: icon links to the sections. On a phone it becomes a row.
- Signal card, first in reading order and first on a phone: side, a
  valid-for countdown with a bar, grade and status chips, the entry zone
  (labelled as feed prices) and whether the current price is inside it, SL
  and TP as distances from the fill price in large figures with the feed's
  levels small beside them, a three-step "if you enter" note, the
  not-advice line. The distances lead because the feed and the broker can
  differ by several USD; if Phase 3 ends with a feed that tracks the broker
  closely, the price levels can lead again.
- KPI tiles: price and its source, signals today, the next high-impact
  event, the rule status ("experimental" until the backtest gate is passed).
- Chart card (M15 / H1 switch): candles, BUY / SELL markers, the entry zone
  as a band over the validity window, SL and TP as dashed lines with price
  tags.
- Reasons strip under the chart: the score, the five conditions with
  +1 / 0 / -1, the H1 score, RSI and ATR.
- Lower cards: signal log with outcomes; economic calendar; AI digest;
  statistics (backtest and live); system alerts.
- Footer: a status legend and the signals-only disclaimer.
- The signal card without a signal: HOLD with the score; blocked, with the
  reason (news window and the other reason codes); feed down.
- Phone: the same page in one column.

Constraints:

- Signals only: no order, buy or sell buttons anywhere (hard rule).
- Prices come only from our stored feed. Do not embed TradingView's own
  widgets: they show TradingView's prices, not the ones a signal was
  computed from.
- The chart library is TradingView's open-source Lightweight Charts v5
  (Apache 2.0). Its licence asks for attribution: keep the chart's
  attribution logo on (`layout.attributionLogo`, on by default) or show the
  notice and a link to tradingview.com on the page. The page does the latter
  (a plain https link under the chart, rel noopener noreferrer): the logo's
  link would send the page's host name to TradingView in its query string.
- Fonts must cover Mongolian Cyrillic (Ө, Ү). Pages are UTF-8 with
  `lang="mn"`. Prices keep the broker's format (4062.08).
- Times stay UTC Unix seconds in storage and in the API. What the site
  displays (Ulaanbaatar time is proposed) is an open question above.
- Colour is never the only carrier of meaning: BUY / SELL and every status
  also carry a word or an icon, not just green or red.
- Every page behind login (hard rule).

Before building, look at tradingview.com again: details change.
