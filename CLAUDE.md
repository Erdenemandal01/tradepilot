# TradePilot AI

24/7 XAUUSD signal service: price feed -> signal engine -> email + web dashboard.
Signals only. Full plan: docs/PLAN.md.

## Hard rules
- Never place, modify or close orders. No broker accounts, no trading API keys.
- core/ is pure Python (pandas, NumPy): no I/O, no network.
- Every external service sits behind an interface (datasource/, news/, notify.py)
  and has a fake for tests.
- Never fabricate prices. If the feed is stale or down: no signal, send a system alert.
- The news filter checks a decision only against calendar revisions observed by then; a replay
  never re-decides old candles with a later calendar (core/newswindow.py, the audit log).
- Signals use closed candles only.
- The AI digest never creates or flips a signal; it only grades it.
- Secrets live in .env on the server. Nothing secret in code or git.
- All pages and API routes except /api/health require login.

## Workflow
- One phase from docs/PLAN.md at a time. Do not start the next phase unasked.
- Tests first for core/. Run `pytest -q` before reporting done.
- End each phase by showing the acceptance checks and their output.
- Stop after Phase 4 and report the backtest results.
- Web tests: the `site` fixture (backend/tests/test_web.py) runs the live feed's and the chart's stopwatch on `s.stopwatch`, moved only by hand; no web test may depend on how much real time passes (audit K7). Deliberate time budgets (`time.monotonic()` or `time.perf_counter()` minus a start, below N seconds) are the exception.
- Pull requests (2026-12-23, audit 2026-12-16 engineering 0): every PR and every push to main runs the tests job
  (.github/workflows/tests.yml; the check "pytest", shown as "tests / pytest"); merge only when it is green, and answer
  .github/pull_request_template.md (the five yes / no questions, the tests run, pre-registered files touched). The page
  tests run app.js in node: TRADEPILOT_REQUIRE_NODE=1 (CI sets it) makes a missing node fail them instead of skipping
  them (test_page_text.find_node); pytest -rs lists what skipped. CI skips the checks on real M15 history (12 on
  2026-12-23; data/binance_XAUUSDT_M15_history.csv is not in git), so a PR that changes backend/app/core/ also needs a
  run on a PC that has the file, 0 skipped: pytest -q -rs backend/tests/test_quality.py backend/tests/test_smc.py
  backend/tests/test_volcone.py backend/tests/test_retdist.py backend/tests/test_structure.py
  backend/tests/test_ledger_core.py. A developer without the file asks the other one to run it. Requiring the check on
  main is the owner's GitHub setting (it can be picked only after the workflow has run once).

## Commands
- Windows dev PC: `python` is the Store stub; use `py -m venv .venv`, then `.venv\Scripts\python`.
- Install: pip install -r requirements.txt -c requirements-lock.txt (the lock pins the exact versions the suite passed
  with, Python 3.11 on Windows; refresh it only in its own PR, from pip freeze of a venv where the full suite passes; a
  package added to requirements.txt goes into it with everything it pulls in, or CI fails; its name must end in .txt,
  or Dependabot does not read it)
- Test: pytest -q -n auto (pytest-xdist on every CPU: the full suite, about 4,330 tests, took 3-8 min on 6 workers on
  2026-12-23; plain pytest -q still works; use it for a single file or when debugging). The page tests need node
  (Node.js; CI uses 24); without it they skip, or fail with TRADEPILOT_REQUIRE_NODE=1.
- CI: .github/workflows/tests.yml (windows-latest, Python 3.11, Node 24, 30 min limit) installs with the lock, checks
  that pip freeze equals the lock, and runs python -m pytest -q -n auto -rs with TRADEPILOT_REQUIRE_NODE=1 and
  PYTHONUTF8=1 (the server PC reads text as UTF-8); no secrets, no .env. Only the tests that need
  data/binance_XAUUSDT_M15_history.csv (not in git) skip there (see "Pull requests" above).
- Collect candles: python -m backend.scripts.collect_candles --hours 24
- Gap check: python -m backend.scripts.check_candles data/collect_binance_M15.csv
- Price comparison: python -m backend.scripts.compare_prices (then --report)
- Login password: python -m backend.scripts.set_password (writes the hash to .env)
- New session secret only (the owner runs it, e.g. after the .env was shared):
  python -m backend.scripts.rotate_session_secret [--env PATH]; never run it on the real .env unasked
- Web app: python -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
  It runs the live feed loop itself (backend/app/live.py). API shapes: docs/WEB.md.
- Forecast model: python -m backend.scripts.train_forecast (writes data/forecast_model.json
  with its measured record; restart the web app afterwards)
- Backtest (Phase 4; public Binance data, downloaded only when missing in data/):
  python -m backend.scripts.backtest_data --download-m1   (M1 history, paced, stops on 418/429)
  python -m backend.scripts.backtest_data --measure-delay --boundaries 10
  python -m backend.scripts.compare_rules                  (current rule vs F1/F2, zone-fill simulation)
  python -m backend.scripts.backtest                       (PLAN 6 engine; writes data/backtest_summary.json,
  data/backtest_trades.csv and docs/reports/2026-11-24-phase4-backtest.md)
- Public access (owner's PC): deploy/windows/start_tradepilot.ps1 behind `tailscale funnel --bg 8000`;
  deploy/windows/install_autostart.ps1 registers it at logon. Read docs/DEPLOY.md; do not run them unasked.
- Calendar (Phase 5): TRADEPILOT_CALENDAR_PROVIDER=off|csv|tradingeconomics|official; a TEST event N minutes ahead
  in a CSV: python -m backend.scripts.calendar_test_event --minutes 20 --path data/calendar_fixture.csv
  The Trading Economics key lives only in .env (the owner adds it); never send a request without it,
  never use another key, keep the daily cap (TRADEPILOT_CALENDAR_MAX_REQUESTS_PER_DAY); its calendar API needs
  the Enterprise plan. official (backend/app/news/official/): free, keyless BEA ICS + Fed calendar.json + NY Fed
  month page + Forex Factory week, refresh 3 h, one refresh = one counted request; tests use synthetic bodies
  and a fake getter only; never copy downloaded calendar data (Forex Factory's above all) into the repo.
- AI digest (Phase 8): TRADEPILOT_DIGEST_ENABLED=false by default. TRADEPILOT_DIGEST_PROVIDER=auto|openai|gemini
  (auto: OpenAI when an OpenAI key is set, else Gemini). The OpenAI and Gemini keys live only in .env (the owner adds
  them); never send a request without the owner's key, never use another key (nor one provider's key for the other),
  keep TRADEPILOT_DIGEST_MAX_REQUESTS_PER_DAY. Tests use FakeDigestProvider or a fake POST with answers in the
  documented shape; never call OpenAI or Google from a test.
- Level-hit model (the «Зах зээлийн шинжилгээ» panel): python -m backend.scripts.train_levelprob --lookback 1500
  --workers 8 (reads the two Binance history CSVs read-only, writes data/levelprob_model.json whole or not at all and
  docs/reports/<date>-levelprob-research.md). The server accepts a model only when its version, level rule, hours
  label, lookback (= min(1500, TRADEPILOT_HISTORY_CANDLES)) and feed match; it re-reads the file, no restart needed.
- EMA 50 / 100 overlay on the chart: view only (page toggle), never part of the signal rule; research
  docs/reports/2026-12-07-ema50-100-research.md (no configuration passed).
- Chart layers «Бүс», OB, FVG, BOS / CHoCH, Liquidity, Kill zone (2026-12-08): view only (page toggles), from the
  "smc" / "kill_zones" fields of GET /api/analysis (core/smc.py, pure; the service drops objects from broker-closed
  hours). Never part of the signal rule; research docs/reports/2026-12-08-smc-research.md (K1 / K2 / K3: none passed).
  core/smc.py's default definitions are the ones the research froze; new options stay off by default.
- Data backups (2026-12-16, backend/app/backup.py): the server copies data/'s databases and JSON files once a day into
  TRADEPILOT_BACKUP_DIR (empty: off; read-only connections, quick_check, 14 days + 8 weeks kept; a failure is a
  system alert). By hand: python -m backend.scripts.backup_data [--dest DIR] [--list]. Restoring: docs/DEPLOY.md.
  Tests never back up or plan from the real data folder: every data path in their settings points into tmp_path.
  test_web.data_paths moves every *_path setting into tmp_path; a new data file setting must be added there (a test
  checks it).
- Volatility cone back-test («Хэлбэлзлийн хүрээ», 2026-12-20): python -m backend.scripts.evaluate_volcone
  [--store data/volcone_candles.db | --csv FILE ...] [--out data/volcone_record.json] (opens the store read-only,
  writes the record whole or not at all and docs/reports/<date>-volcone-backtest.md; the server re-reads the record,
  no restart; exploratory, not confirmation); --hashes prints the pre-registration's LF-form hash lines for its
  .sha256. Run it from the folder whose data/ the server uses. The server's three cone files sit beside the journal:
  data/volcone_candles.db (candle store, filled through the source's history call, at most 120 calls a day),
  data/cone_forecasts.db (forward log), data/volcone_record.json (the script's record).
- Long-lookback cone («Урт хугацаа (spot өдрийн)», 2026-12-23; the owner's steps: docs/DEPLOY.md "The long-lookback
  cone"): python -m backend.scripts.import_xauusd_daily "<export.csv>" [--to data/xauusd_daily_spot.csv] [--check]
  [--accept-changes] (checks the hand-made export, compares it with the file in place, installs it whole), then
  python -m backend.scripts.evaluate_volcone_daily [--file PATH] [--store PATH | --csv FILE ... | --no-transfer]
  [--out data/volcone_daily_record.json] [--report PATH] (the one registered walk: only after the freeze, only on the
  registered bytes, worked out twice; writes the record and docs/reports/<date>-volcone-daily-backtest.md); --hashes
  prints the LF-form lines for its .sha256, --structure a file's dates and counts. Exit 2: refused, nothing changed.
  Both default to the data/ of their own checkout: name the server's. The CSV is a vendor's data: never commit it,
  print a row or price of it or use it in a test (tests invent their prices), and never run these on it unasked.
- Cone that follows the present («Одоогийн хэлбэлзэл», 2026-12-24; the owner's steps: docs/DEPLOY.md "The cone that
  follows the present"): python -m backend.scripts.evaluate_volcone_now [--file PATH] [--store PATH | --csv FILE ... |
  --no-transfer] [--out data/volcone_now_record.json] [--report PATH] (the one registered walk: only after the freeze,
  only on the registered bytes, worked out twice, never again with other numbers; writes the record and
  docs/reports/<date>-volcone-now-backtest.md); --hashes and --counts (origins from row numbers and dates) work before
  the freeze. Exit 2: refused, nothing written. Never run it unasked, and outside that one run work out no figure of this
  rule on a real price, not even to look: tests and trials invent their prices.
- Extra outcome measures offline («Илүү бодит нөхцөлөөр тооцвол», 2026-12-21): python -m backend.scripts.measure_realistic
  --db data/signals.db [--cost 0.30] [--feed SRC:SYM:TF] [--out FILE.md] (works on a copy made through a read-only
  connection, stored M1 candles only, no network, nothing written into data/; --out whole or not at all; exit 2 on a
  refusal): the at-close recompute against the stored outcomes, the stored measures that differ, and the paired table
  GET /api/outcomes shows. After a deploy both counts should be 0.
- S1 evaluation (offline, once, at the gate): python -m backend.scripts.evaluate_s1 --db data/signals.db [--feed
  SRC:SYM:TF]; --hashes prints the LF-form hash lines of the S1 pre-registration and its addenda for its .sha256
  (--db is required unless --hashes).
- E1 decision rule (offline, once; docs/prereg/2026-12-21-e1-decision.*): python -m backend.scripts.evaluate_e1
  --db data/signals.db [--feed SRC:SYM:TF] (refuses before 101 closed on-time E1 trades, while an evaluated row is
  not final, or when the pre-registration or core/e1rule.py differs; exit 2); --status prints the counts and the
  state only (read-only, no guard) and the retry_pending rows (E1 or C0 uncertain for a reason a later M1 retry can
  settle, with their age); before the one run, wait until --status lists no retry_pending row younger than the
  server's candle window (1,500 M15 candles, about 15.6 days; pre-registration section 9), since the run counts such
  rows as ambiguous; --hashes prints the LF-form lines for its .sha256. Run it from the development
  folder with --db naming the server's journal (only a read-only copy of it is read), then commit the guard
  docs/prereg/2026-12-21-e1-decision.evaluated and both reports (docs/reports/<date>-e1-decision.md and -mn.md); the
  page shows the result only after that commit is deployed and the server restarted.
- Worker: python -m backend.app.worker (from Phase 6)

## Conventions
- Python 3.11+, type hints, small pure functions.
- Times are UTC Unix seconds everywhere.
- Lightweight Charts v5 API: chart.addSeries(CandlestickSeries, ...), createSeriesMarkers(...).
- Chart selection (M1 to MN12, backend/app/chart.py) changes the view. Announced signals use M15
  with the H1 filter. The chart paper account evaluates M1/M5/M15/M30 for entries with one slot per feed.
  M30/H1/H4 confirm the faster entries, and H1/H4 confirm M30. Longer candles require real shorter
  candles across the full bucket (on the page's chart: across its market time). A forecast is drawn only for a
  real prediction output.
- Announced signals come first on the chart (2026-12-16, the owner's choice): the log's signals and the card's zone,
  TP and SL are drawn on M15 whatever the layers say (full screen: arrows only); what this run did not announce
  (email null) is grey and says «(дахин)». Anything drawn that was not announced (5/5 study arrows, paper boxes, turns, the cone, a new layer)
  is off by default and says so in words («5/5», «Симуляц», «дохио биш»); in selective mode the admitted plans are
  the announced ones. The card's zone, TP and SL show on every interval (the owner's request).
  docs/WEB.md "The announced signals come first on the chart".
- Signal words (2026-12-23, docs/WEB.md "What the card says about the signal itself"): display only. The page never
  announces a signal whose `email` is null (this run of the server did not announce it; a missing key is loud), and
  the server never serves null first and the object later (one hold of the feed's lock): keep both. The card says
  whether an earlier run announced it, its age, and how many earlier announced signals of its side are still open
  («давталт», from the journal's rows; a failed request is never "none open"). A signal announced more than 60 s
  after its close says so on the card, in the notice and in the e-mail (notify.signal_message, now=; on time the mail
  is byte for byte as before). The panel «Дохионы үр дүн» starts on «Бүх хугацаа» with «Нэг удаад нэг позиц авбал» first;
  the cards that count every signal come second. Tests: backend/tests/test_signal_words_web.py, test_page_signal_words.py.
- Market hours (2026-12-17, the owner's choice): the live filter and the 5/5 paper / selective entries use
  core.sessions.calendar_closed: gold's New York hours with US summer time plus CME's holiday schedule (Christmas, New
  Year, Good Friday closed; early closes on Christmas Eve and US holidays; docs/WEB.md "Market hours"); the tick names
  the holiday (market_holiday). sessions.is_open and HOURS_LABEL stay unchanged (the level-hit model is checked
  against the label); pricecheck.probably_closed stays for the forecast feature and backtest.py / compare_rules.py; MT5
  readings are flagged when either rule says closed. The filter is part of S1's C0: the change is recorded in the S1
  pre-registration's addendum 2 and in the journal's meta market_hours.calendar_since. The earlier C0 filter change
  (commit 3fe75da: the H1 candle closing at floor(at / 3600) x 3600 or INSUFFICIENT_BARS, and the market-hours test
  also at dispatch; on the server from 2026-12-13 13:39:01 UTC) is recorded in addendum 3 (frozen 2026-12-21): rows
  before and after it are pooled, evaluate_s1 reports the split (FILTERS_SINCE) descriptively, never tested apart.
- The chart in closed hours (2026-12-23, the owner's request; core/markethours.py, backend/app/marketchart.py,
  docs/WEB.md "Market hours only"): GET /api/candles and /api/candles/stream send candles of gold's market hours
  only (core.sessions.calendar_closed; no switch) and stand still while it is closed (stream mode "closed", the
  source is not asked). A candle over a closure is rebuilt from M15 candles (older ones from the cone's store, read
  only; `mixed` counts those that could not be); the first one after it says `joined: true` and is no gap. Ticks
  leave for a page through market_tick (`market` block, no bars while closed). Only these page routes changed: C0
  and its filters, the journal, outcomes, E1, S1, the ledger, the cones, the analysis panel and the paper account
  keep the 24/7 candles (ChartCandles, feed.frame); never point them at MarketChart. In app.js ask marketState() and
  place things by the clock with slotsTo / candlePlace / candleEnd, not nextOpen arithmetic. The calendar is CME's,
  not confirmed for MOT Capital.
- When the server ran (2026-12-16, backend/app/runlog.py): data/server_runs.db beside the journal, written only while
  the live feed runs (a heartbeat a minute); gaps (down / asleep) are system alerts and GET /api/state "uptime". The
  server's log lines carry their UTC time (main.configure_logging).
- The forecast (core/forecast.py, backend/app/forecast.py) is shown beside the signals and never
  creates, flips, blocks or grades one. It is shown only from a fitted model file and always with
  its measured walk-forward record; when that record is no better than the baseline, say so.
- The volatility cone «Хэлбэлзлийн хүрээ» (2026-12-20; core/volcone.py, backend/app/volcone_*.py, GET /api/vol-cone,
  docs/WEB.md "The volatility cone") is a view only: never part of C0, S1, E1, the journal, e-mails, notifications or
  the chart, and never a target. It is shown only with its served records per market state of the origin (the
  exploratory back-test; the forward log, written within 60 s of a fixed origin and settled once), never pooled
  across states, lookbacks, horizons or feeds; counts are never typed into the page (CONE_COVERED is gone) and a rate
  shows only from 20 rows. Forward rows need the frozen pre-registration docs/prereg/2026-12-20-volcone-v1.* (its
  .sha256 is the owner's freeze). Any change of a constant, the maths or the calendar needs the next free model
  version, 4 (2 and 3 are the cones below), and a new pre-registration. The chart's old cone (/api/range-cone) stays
  until it is moved over.
- The long-lookback cone «Урт хугацаа (spot өдрийн)» (2026-12-23; model version 2 beside version 1, which it never
  changes; core/volcone_daily.py, backend/app/volcone_daily_*.py, GET /api/vol-cone-daily, docs/WEB.md "The
  long-lookback cone"): bands for 1 and 5 trading days from the owner's daily file data/xauusd_daily_spot.csv, laid
  around the feed's last M15 close. A view only, under version 1's rules; own log data/volcone_daily.db and record
  data/volcone_daily_record.json, never pooled with version 1's. No band, record or row exists anywhere without the key
  of the frozen docs/prereg/2026-12-23-volcone-v2-daily.* (volcone_daily_prereg.state): its .json pins the files
  core/volcone_daily.py and core/volcone.py (an edited comment is enough) and what the calendar of core/sessions.py
  says; a change of either switches it off (code_changed). No row or price of the CSV leaves the server. It asks the
  source for nothing: its rows are settled from version 1's candle store.
- The cone that follows the present «Одоогийн хэлбэлзэл» (2026-12-24; model version 3 beside versions 1 and 2, which it
  never changes; core/volcone_now.py, backend/app/volcone_now_*.py, GET /api/vol-cone-now, docs/WEB.md "The cone that
  follows the present"): one band for the next trading day's close, its shape from the daily file, its width from the
  feed's last 75 prices at 04:00 UTC (version 1's candle store, read only), held from one 04:00 UTC to the next and
  never taken from the file. A view only, under version 1's rules; own log data/volcone_now.db and record
  data/volcone_now_record.json, never pooled. Without the key of the frozen docs/prereg/2026-12-24-volcone-v3-now.*
  (volcone_now_prereg.state; its .json pins core/volcone_now.py, core/volcone_daily.py, core/volcone.py and the
  calendar) nothing of it is worked out; without a record that passed there is no band and no row; the stop rule or a
  gate that reads `narrow`, on any feed, takes the band off for good. Every rule is in the core: the service and the
  script hold none of their own.
- The prediction ledger «Таамаг» / «Таамгийн бүртгэл» (2026-12-20; core/retdist.py, core/ledger.py,
  backend/app/ledger.py, GET /api/ledger/latest and /api/ledger, data/prediction_ledger.db, docs/WEB.md "The
  prediction ledger") measures; it is not a model. At each closed M15 candle, within 60 s, it writes once what each
  model (climatology baseline; the ridge forecast at 15 min and 1 h) says for 15 min / 1 h / 4 h / 24 h and settles
  each case once from the same feed's closed candle; write-once by triggers and a single writer; records per feed,
  never pooled. No row without the frozen pre-registration docs/prereg/2026-12-20-prediction-ledger.* (.sha256).
  Nothing is concluded before the gate (8 weeks, 2,000 scored rows, 100 slots per model, version and horizon); the
  one frozen evaluation is "passed" / "not passed", never "confirmed", and a pass changes nothing announced. It never
  feeds a signal, card, e-mail or chart marker, and it reads the feed through frame / prediction / health / now only,
  never feed.tick().
- Web UI text is Mongolian (Cyrillic); the term is «дохио», never «сигнал» on the page or in the server's alert and e-mail texts (backend/app/notify.py). Look and layout:
  docs/PLAN.md section 11 «Five screens» (the owner's UI map, 2026-12-04; gold glass «Алтан шил» since 2026-12-17) and docs/WEB.md
  «The page's layout and panels». Screens: #live «Шууд самбар» (default), #history «Дохионы түүх», #research
  «Судалгаа», #calendar «Календарь», #settings «Тохиргоо»; a section id is never its hash name. One chart, whose
  view is kept across screens; streams and polling run on every screen. Palette (gold glass «Алтан шил», 2026-12-17,
  the owner's choice from the design canvas; navy and blue before): --bg #100b06, --panel #1c140b, --gold #f0d4a4
  accent (pale on purpose: at least 15 CIEDE2000 from the warnings' amber #FBBF24), --blue #8fb0ff for an old
  signal's focus lines only, --purple #a68aff for the experimental forecast only; a chosen screen, segment or tab
  takes the gold fill --chosen with dark words; app.js COLOR repeats the palette for the canvas (up #32c8ac, down
  #f47787, history focus lines blue, never purple, never gold). Surfaces are glass, as on the design board: one
  blurred window `.page::before` (z-index -1) over the fixed light field `body::before` (warm light, never purple)
  and the gold coins `.gold-coins` (decorative elements, gradients, no pictures); every card is frosted glass of its
  own (--tile over a backdrop blur; the chart card through its own `::before`, since a filter on it would contain
  its phone menu sheet; the chart card is lifted over the cards after it, z-index 1, for its timeframe menu); the top
  bar's status, clock and button sit in a capsule of dark glass, other words on the window get a soft dark edge. The
  rail is icons in a column of glass (each word stays in its link, also as its tooltip; shown under the icons on a
  phone); the page's own letters everywhere (--font-mono is the text font with even-width figures). Never put backdrop-filter, filter,
  transform or opacity on `.page` or on an ancestor of a card, and no fill on html; --bg, --panel, --page and
  --card stay solid (sticky cells, the full-screen chart); the chart canvas has no fill and shows `.chart-box`
  (docs/WEB.md). The moving gold particles «Хөдөлгөөнт дэвсгэр» (`#bg-net`, app.js BG_NET: joined points, some
  glowing, all twinkling, and a rising dust) lie over the window and under the cards; decoration only, a switch on
  «Тохиргоо», still for reduced motion.
- Web security (2026-12-17, from the 2026-12-16 audit): a session token has one spelling (plain ASCII expiry digits),
  so a logged-out cookie written another way never works; request bodies over 64 KiB get 413 (main.RequestGuard, by
  Content-Length or while chunks are read); writes whose Sec-Fetch-Site is not same-origin / none get 403; logins are
  logged (address, never the password); one test e-mail a minute; HSTS with TRADEPILOT_COOKIE_SECURE=true; new password
  hashes scrypt N=2^14 r=8 p=5 (older code can still check them), set_password asks for 16+ characters; .gitignore keeps every .env copy out (.env.example in).
  Before Funnel is public again: docs/DEPLOY.md "Before Funnel is turned on again" (owner's steps).
- One build: the server reads frontend/ once at start-up (main.read_frontend) and serves it from memory with
  ?v=<build> links, <meta name="tp-build"> and /api/state "build"; another build's ?v gets 404 other_build;
  Cache-Control no-store everywhere. Restart after any page change in the order stop, check out, start. A /static
  link in a page must be a plain src or href="/static/<path>". The page shows a reload banner, never reloads itself.
- TRADEPILOT_SIGNAL_TIMEFRAME sets the M15 announced-signal feed. GET /api/timeframe-positions
  exposes each of the six chart studies and the selected interval's simulated entries.
- GET /api/outcomes: limit (1-200) and before ("<signal_time>:<id>", newest first) page only the rows; stats,
  stats_by_origin {live, late, replay}, stats_by_origin_side (each origin by BUY / SELL, 2026-12-16), rows_total,
  shadow and realistic (the extra measures, 2026-12-21; each row of the page also carries its own; realistic=false
  leaves both out, as the page's legs, recent, today and E1 jobs ask) cover every filtered row. The page shows each origin
  apart (never one blended win rate) and never draws a row of another feed. MT5 readings count per
  (source, source_symbol). Its companion GET /api/outcomes/record («Нэмэлт хэмжүүр», 2026-12-21,
  core/outcome_record.py) gives for the same period and side, each origin and side apart and never blended: the
  break-even win rate, mean net R with a UTC-day block-bootstrap 95% interval (approximate, not a pre-registered test;
  only from 10 UTC days with a closed trade), the runs known at each decision and the one-position-at-a-time result
  on the cards' own trades; /api/outcomes and /api/stats carry none of its keys.
- A failed request is never shown as empty or 0: with earlier data «Хуучирсан · сүүлд амжилттай HH:MM» plus
  «Дахин оролдох»; without data an error line plus «Дахин оролдох»; «Хоосон» only after a successful 0-row answer;
  answers are shape-checked; no interval is shown that the API does not give.
- Tests and checks never press #email-test and never call /api/notify/test (it sends a real e-mail).
- Tests run cut off from this PC (backend/tests/conftest.py, audit 2026-12-16 engineering 3): an autouse fixture removes
  every TRADEPILOT_* variable, runs each test from an empty working folder of its own (no .env, no data/; relative
  data/... defaults land there) and empties get_settings()'s cache before and after. A test that needs a setting sets
  it itself (monkeypatch.setenv or Settings(...)); committed files are read from conftest.ROOT, never by a relative
  path. backend.app.main builds its module-level app when it is imported: conftest.py imports it once, from an empty
  folder and without those variables, before any test file is collected; no test uses that app (test_health builds its
  own with Settings(_env_file=None)).
- A failed paper-account cutover never keeps the price feed from starting (audit K1, 2026-12-23; main.create_app's
  "live-feed" thread runs tracker.prepare_entry_cutoff and timeframe_positions.capture_legacy before feed.run). An
  OSError or sqlite3.Error (a locked or damaged journal) is retried every 5 s, 12 tries (main.CUTOVER_TRIES; about 1
  minute for a damaged file, 2-3 for a locked one); after that, as at once on any other error, the failure is logged
  with its traceback, the chart paper account's worker stays off for that run (timeframe_positions.fail();
  /api/timeframe-positions says "unavailable"), the system alert paper_cutover_failed is listed (page only, no e-mail)
  and the feed starts. In selective mode nothing is announced for that run (only the paper account's worker announces
  there). While the journal cannot be read, or has a newer schema (a release rolled back), the feed announces the M15
  signals but writes none to it: the log and the history panels' error lines say so. Tests:
  backend/tests/test_k1_feed_start.py.
- Selective mode (TRADEPILOT_SELECTIVE_ONLY; audit K4, 2026-12-23) is off by default, in config.py and in .env.example,
  whose comment explains it. When true, the M15 signals are not announced, e-mailed or journalled; only plans the
  verified model (TRADEPILOT_SELECTIVE_MODEL_PATH) admits are announced, none without that file. The system alert
  e-mails (feed down, backups) stop too and the browser shows no feed-down notice; the alerts are still listed
  (live.py, app.js checkNotifications, pinned by test_selective_delivery.py; against the hard rule's "send a system
  alert"; the audit's fix, e-mailing system alerts in every mode, waits for the owner; the example's comment and the
  banner then lose their words about it). Every screen then shows
  #selective-banner «Сонгомол горим асаалттай: M15 дохио зарлагдахгүй» (fixed words; app.js renderSelectiveBanner,
  on every tick and snapshot, from their selective_only). Tests: backend/tests/test_k4_selective_default.py.
- The pages load nothing from other hosts (strict content security policy). Third-party
  browser code is kept in frontend/static/vendor with its licence. No inline scripts.
- Server strings never go into innerHTML.
- Simulated outcomes never use "SL first": a same-candle order is settled with M1 candles or the
  outcome is "uncertain". The old reference touch (filters.outcome) is shown apart and never
  counted in P&L. MT5 prices typed on the page never reach candles, quotes, signals or the forecast.
  Two extra measures and both together (2026-12-21, core/realistic.py, «Илүү бодит нөхцөлөөр тооцвол»: the order
  working from 120 s after the decision; broker-hours settlement on core.sessions.calendar_closed) are stored apart
  (realistic_outcomes, own M1 cache realistic_fine_candles; created when missing, no schema bump), paired with the
  stored outcome on the same rows, each origin apart, never replacing it; they never write fine_candles, fine_windows
  or main's M1 state, so no main or E1 outcome_at and no chart position moves. A rule change bumps MEASURE_VERSION.

## Status
- Phase 0 (repo and environment): done.
- Phase 1 (indicators): done.
- Phase 2 (scoring rule, levels, entry zone): done.
- Phase 3 (price feed): code done; waiting on the owner's 24 h collection run
  and 20 MT5 price readings (now also typed on the page: «MT5 ханш тулгах»), then choose the source.
- Phase 4 (backtest): done 2026-11-24. The gate as written is met at the tested costs (0.13 measured spread only; 0.30 / 0.60 estimated), but every
  95% interval includes 0 (no edge shown). F1/F2 (core/swing.py) are experimental only, never live.
  Waiting for the owner's review (docs/reports/2026-11-24-phase4-backtest.md).
- Rule research (2026-11-24 / 25, docs/reports/2026-11-24-signal-research.md, 2026-11-25-market-data-research.md):
  two pre-registered searches, 33 distinct configurations, none passed; the live rule is unchanged.
  E1 (TP 3.0 x ATR, SL 1.5 x ATR) is observed in shadow only (core/shadow.py, journal schema 3
  `shadow_outcomes`, /api/outcomes "shadow", the page's «Ажиглалт: E1» block): announced signals decided
  after the start stored in data/signals.db on the server's first run with this code; never announced
  (no card, push, email or marker); no conclusion before more than 100 closed trades.
  Decision rule pre-registered 2026-12-21 (docs/prereg/2026-12-21-e1-decision.*, frozen by the owner's .sha256 at
  2026-12-21 13:00:02 UTC; core/e1rule.py pinned by its LF SHA-256): one run of backend/scripts/evaluate_e1.py on the
  on-time live rows (decided <= 60 s after the close; other_rules, sl_mismatch, tp_mismatch, entry_cut and
  late_decided kept out, counted apart) in decision order up to the 101st closed E1 trade, every evaluated row final;
  PASS only if the UTC-day bootstrap lower bounds of E1's mean net R and of E1 - C0 on the same signals are > 0 at
  0.30, else E1's question is closed (no edge shown, not evidence that E1 is worse). Fixed after the data were seen
  (its section 11, 2026-12-21 12:57:58 UTC): all 95 counted rows, E1 94 closed at -0.066 (C0 on the same signals
  -0.017); on-time sample 86 pairs, E1 -0.047, E1 - C0 0.000 [-0.323, +0.306], 14 UTC days; a PASS is out of reach
  on the data seen (a stopping rule, not a blind test). /api/outcomes shadow.e1.prereg and one labelled page line
  count the on-time closed trades against 101 (counts only; only the rule's feed e1_prereg.RULE_FEED, binance
  XAUUSDT M15: another feed gets closed null and no line; the line says the rule was fixed after the data were seen,
  not a blind test); the server never evaluates or freezes anything for E1.
- Page wording (2026-11-25, the owner's request): the swing tab and the outcomes / backtest panels in plain
  words for a beginner («Том зураг», «Ойрын хөдөлгөөн», conflict warning, «Дэлгэрэнгүй», «Энэ юу гэсэн үг вэ?»).
- Phase 5 (calendar and news window): built on the server side 2026-11-24 at the owner's request.
  backend/app/news/ (CSV, Trading Economics, fake; background refresh, cache, revisions with observed_at,
  audit log data/news_decisions.db), core/newswindow.py + core/filters.py (pure, windows as input),
  GET /api/news. Mode shadow by default; provider off by default (Trading Economics' calendar needs its
  Enterprise plan, so the owner's choice is the free "official" provider below).
  The page's news panels (2026-11-25): next-event tile, calendar card, window banner, digest status,
  all from GET /api/news (docs/WEB.md "News").
  Official provider (2026-12-03, owner-approved after Trading Economics' calendar turned out Enterprise-only):
  TRADEPILOT_CALENDAR_PROVIDER=official, free and keyless (BEA, Fed, NY Fed, Forex Factory combined; a failed
  source never causes a "removed" revision; alt events where sources disagree); still shadow by default.
  On the owner's server since 2026-12-04 (provider official in .env): first real refresh had all four sources ok.
  Not done: the H1 with/without backtest.
- Phase 8 (AI digest and grades): built 2026-12-03 at the owner's request (step 3 of the outside news audit),
  tested with a fake; OFF by default (TRADEPILOT_DIGEST_ENABLED=false). The owner added his Gemini key and turned
  the digest on in .env on 2026-12-04; its first slot was no_evidence (no Fed/BLS headline in 72 h). One test request
  (owner-approved, counted in the cap) got HTTP 403 "free tier is not available for this project": the key is
  recognised, but that Google project needs billing (paid tier); the request body shape is still untested.
  2026-12-04 (owner-approved): second provider OpenAI (Responses API, strict Structured Outputs, default gpt-6-luna,
  store false, reasoning effort low, no temperature), built from OpenAI's docs read that day; auto picks it when
  TRADEPILOT_OPENAI_API_KEY is set (the owner added his key). The page names the service that made each stored slot
  (digest.provider / error_provider). backend/app/news/headlines.py
  (Fed / BLS RSS, data/news_headlines.db), backend/app/news/digest.py (hourly slot, Gemini adapter from the docs,
  server-side checks, data/news_digests.db), core/grade.py (pure). Grades are fixed at the decision and stored in
  the journal (schema 4; older rows B "before_phase8"); grades are measured only from now on (/api/stats by_grade).
  First real digests with the owner's OpenAI key: 2026-12-07, 5 slots ready (05, 06, 07, 11, 12 UTC; gpt-6-luna; all
  neutral, each from one BLS headline); the other slots logged to 2026-12-09 were no_evidence (no request sent), no
  errors. Not done: Phase 8's acceptance (an hourly digest while the server runs without gaps) and any measure of
  whether grades relate to outcomes. Do not start Phase 6 unasked.
- Market-analysis panel (2026-12-07, owner's request, experimental; backend/app/analysis.py, core/structure.py,
  core/levelprob.py, GET /api/analysis, docs/WEB.md "Market analysis"): per-timeframe structure from confirmed swings
  (HH/HL, LH/LL), bullish/bearish zones (untouched / tested / broken), and level-hit probabilities for 30 min / 1 h /
  4 h. It never creates, flips, blocks or grades a signal. Rules: closed candles and confirmed swings only (a swing
  counts from confirmed_at, a zone from known_at); targets = the nearest untaken M15 swing (k = 2) or non-broken zone
  edge, one set per M15 close, never replaced, equal to the trainer's example at that close (price = the M15 close,
  window [close, close + window)); windows touching closed market hours (core.sessions) get no percentage; a reached
  target shows «Хүрсэн HH:MM»; an ended window shows as expired. The model is one number per distance bin pooled over
  all hours: its skill over the base rate (0.38 / 0.36 / 0.29) comes from the distance alone, and its calibration
  depends on the New York hour (1 h window: about +13 points at 08-10, -9 at 12-17, +10 at 18-21). The level rule was
  chosen after seeing the test months and is not owner-approved. A richer model (v2, research/2026-12-07-levelprob-v2)
  passed its pre-registered rule with a 1-2% Brier gain but was not adopted (fresh 2 weeks inconclusive). Nothing is
  concluded from data/level_predictions.db before 8 weeks and 2,000 scored rows per window.
- Signal quality experiment (2026-12-10, owner-approved two-stage brief): S1 «Swing-ийн эхний дохио» in shadow only
  (core/quality.py; never announced): the first C0 signal per direction since the last confirmed M15 swing low (BUY) /
  high (SELL), find_swings k=2 from confirmed_at, rep index counted in the journal's insert transaction, eligible only
  when decided_at - since < 86,400 s. Journal schema 5 (signal_diagnostics: rep index, H1/M15 structure, zones, NY
  session, ATR regime, news context; grade joined). GET /api/quality, the «Дохионы чанар» card on «Судалгаа».
  Pre-registration frozen in docs/prereg/2026-12-10-s1-swing-first.* (.sha256): forward live sample from
  selection.S1.started_at, one frozen evaluation at >= 100 closed S1 (UTC-day bootstrap; pass = S1 and S1 - C0 lower
  bounds > 0 at 0.30); backend/scripts/evaluate_s1.py checks it offline. S1 changed neither C0 nor E1 (C0's own
  filter changes during the sample: addenda 2 and 3; addendum 3, frozen 2026-12-21, records commit 3fe75da of
  2026-12-13, pooled, with a descriptive before / after split in the report); late live
  fills now start at decided_at for the C0 outcome only (> 60 s late). On reused history S1 did worse than C0
  (research/2026-12-10-s1-history, descriptive only).
- Volatility cone «Хэлбэлзлийн хүрээ» (built 2026-12-20 from the reviewed spec; every owner question took its default):
  the panel under «Сүүлийн дохио» on «Шууд самбар», GET /api/vol-cone, its own thread and three files beside the
  journal. Model version 1: percentiles of same-market-state overlapping M15 log returns, lookbacks 3m / 1y / long
  (long unavailable on Binance before 2027-12-09), 4 h / 24 h / 7 d; one frozen evaluation per series at 300 scored
  rows from 12 weeks. On the explored window (exploratory) the open-market 4 h bands held 67.6% / 96.0%, the 68% band
  50% to 86% by origin hour. CONE_COVERED was removed from the chart cone. Frozen by the
  owner's .sha256 at 2026-12-20 15:20:44 UTC, so forward rows are written; core/volcone.py must not be edited (the
  .json files of the two cones below pin it). Waiting for the owner: run evaluate_volcone once on the server's store.
  Tested on Binance candles and on synthetic candles with closed-market gaps only; the Mongolian wording needs his
  reading.
- Long-lookback cone «Урт хугацаа (spot өдрийн)» (built 2026-12-23 from the reviewed spec): the card «Хэлбэлзлийн
  хүрээ · Урт хугацаа», last on «Шууд самбар», GET /api/vol-cone-daily, its own thread. Model version 2: percentiles of
  the log returns of daily spot closes since 1974-12-31 (or of the last 10 years), no band on weekends and holidays;
  one frozen evaluation per series at 300 (1d) or 150 (5d) scored rows from 52 weeks. Frozen by the owner's .sha256 at
  2026-12-24 07:58:06 UTC: core/volcone_daily.py and core/volcone.py must not be edited, nor the text or its .json. On
  the owner's server since 2026-12-24 08:56 UTC: registered export imported, the one back-test run
  (docs/reports/2026-12-24-volcone-daily-backtest.md): of eight verdicts five "ok", three "wide" (all three with the
  whole history), none "narrow"; but in 2026 alone the 1-day 68% band held 40% / 38% of closes (all / 10y) and the 95%
  band 84% / 76%: too narrow for the present volatility, and by the text no constant changes for it. First forward
  origins 2026-12-28 04:00 UTC (1d) and 2027-01-04 04:00 UTC (5d). The owner exports the file again about once a month
  (the page asks after 45 days, no band and no forward row after 100).
  Its tests use invented prices only; the Mongolian wording needs his reading.
- Cone that follows the present «Одоогийн хэлбэлзэл» (built 2026-12-24 from the reviewed text): model version 3, the
  card «Хэлбэлзлийн хүрээ · Одоогийн хэлбэлзэл» before the long-lookback cone's on «Шууд самбар», GET /api/vol-cone-now,
  its own thread. Frozen by the owner's .sha256 at 2026-12-24 16:56:16 UTC: core/volcone_now.py, core/volcone_daily.py
  and core/volcone.py must not be edited, nor the text or its .json. NOT run yet: until the one walk nothing of it is
  computed or shown, and no figure of it on a real price exists. Still to do (docs/DEPLOY.md, steps 4 to 7, each on the
  owner's word): merge, deploy, the one run. Then the text decides: PASS shows the band and starts the forward rows, NOT
  PASSED leaves one line under the long-lookback cone's card and ends version 3. Its tests use invented prices only; the
  Mongolian wording needs his reading.
- Brought into the web app on 2026-11-24 at the owner's request: the signal journal
  (data/signals.db, backend/app/journal.py) with simulated outcomes («Симуляц», estimated cost
  TRADEPILOT_OUTCOME_COST_USD) and the old reference touch kept apart; /api/outcomes, /api/swing,
  /api/backtest, /api/mt5-check(s); a per-address login brake; Tailscale Funnel deployment files.
- Web (Phase 7) was brought forward at the owner's request on 2026-11-22: login, live
  dashboard, in-memory live feed with the H1 / duplicate / market-hours filters, browser
  and email notifications. Still to come in their phases: the separate worker (6),
  the rest of deployment (9: backups, 72 h run).
- Prediction ledger «Таамаг» / «Таамгийн бүртгэл» (built 2026-12-20 from the reviewed spec; every owner question took
  its default): «Таамаг» first under the chart, «Таамгийн бүртгэл» last on «Судалгаа», GET /api/ledger/latest and
  /api/ledger, setting TRADEPILOT_PREDICTION_LEDGER_PATH (data/prediction_ledger.db, in the backups). Rule ledger-1:
  climatology baseline (90 days, neutral = the smallest third of moves) and the ridge forecast (15 min, 1 h),
  three-class Brier skill against the baseline and against thirds, one frozen evaluation per model, version and
  horizon at the gate. Frozen by the owner's .sha256 at 2026-12-20 15:20:44 UTC, so rows are written (without it
  writer.reason is no_prereg and no row exists); core/retdist.py and core/ledger.py are the frozen rule, a change needs
  a new rule id. The 90-day history is loaded whenever the feed runs: about 6 Binance requests per start. At the server's
  mid-December uptime the first evaluation is 27 to 33 weeks away.
- Honest live record «Нэмэлт хэмжүүр» (built 2026-12-21 from the reviewed spec; every owner question took its default):
  GET /api/outcomes/record and its block right under the «Дохионы түүх» cards, plus the analysis card's calibration
  line «Нийцэл» (live_record mean_prob / reached_share / calibration_gap; the gap's interval only from 8 weeks;
  descriptive, the level-hit reading rule unchanged). Intervals: 10,000 resamples of UTC days, seed 20261210, only from
  10 days; runs from the rows known at each decision (the stored run column is process-local and unused); one
  position at a time on the cards' own trades. Journal as of 2026-12-21 07:30 UTC, live, all time: win rate 45.0%
  against a break-even 43.9% (n = 100), mean net R +0.03 with 95% -0.36 … +0.45 over 14 UTC days (0 inside: no edge
  shown), 27 runs (longest 10), one at a time 37 taken / 64 skipped / 1 not judged. Level hits were shown above what
  was reached (1 h: 40.8% shown, 36.4% reached, n = 434, 3 weeks). The terms («Тэнцэх win rate», «Цуврал», «Нийцэл»,
  «нэгж хувь», «шүүгээгүй», «seed», and «нэмэлт хэмжүүр» on both new blocks) need the owner's reading.
- Extra outcome measures «Илүү бодит нөхцөлөөр тооцвол» (built 2026-12-21 from the reviewed spec; every owner question
  took its default: 120 s, replay rows assumed announced at the close, the 9 pre-fix rows kept in the old figures, this
  title): react120, hours and react120_hours (MEASURE_VERSION 1), worked out by the tracker last in each update
  (main.create_app passes realistic=True), in GET /api/outcomes "realistic" and the block under the cards' help, each
  origin apart, paired with the stored outcome, no interval. On a journal copy of 2026-12-21: hours left live
  unchanged (89 paired) and moved replay from +0.025 to +0.032 R (318 paired); the 120 s measure needs about 408 M1
  requests (about 34 h of server uptime at 3 per update) before it is mostly paired. The calendar is CME's; MOT
  Capital's own is not confirmed. Waiting for the owner: merge and deploy, then measure_realistic on the server's
  journal (0 at-close differences on the copy).
