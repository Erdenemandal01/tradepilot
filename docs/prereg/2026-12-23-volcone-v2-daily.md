# Pre-registration: «Хэлбэлзлийн хүрээ», «Урт хугацаа (spot өдрийн)», model version 2 (2026-12-23)

Written 2026-12-23, before any quantile, volatility, coverage or outcome figure of the daily file was computed; section 7
lists everything that was seen. The constants are repeated in `2026-12-23-volcone-v2-daily.json` beside this file. That
file also pins the SHA-256 (LF form) of `backend/app/core/volcone_daily.py` and `backend/app/core/volcone.py` and a
fingerprint of the calendar in `backend/app/core/sessions.py`.

**The freeze** is the owner's act: after he approves this text, `2026-12-23-volcone-v2-daily.sha256` is written (the
LF-form SHA-256 lines of this file and of the .json, which `python -m backend.scripts.evaluate_volcone_daily --hashes`
prints, and a `frozen <UTC time>` line). Until then, and whenever this file, the .json, the pinned code or the calendar is
not what was frozen, the back-test script computes nothing, the server writes no forward row, and the page shows no band
of this model: a band is a percentile of the file, so nobody may see one before the freeze. The programs check this
themselves every time (`backend/app/volcone_daily_prereg.py`); a test checks it too.

The cone is a view only. It is not a signal, not a target and not advice; it never feeds the live rule C0, S1, E1, the
journal, e-mails, notifications or the chart. On the page the term for signal is «дохио».

Model version 1 (`2026-12-20-volcone-v1.*`, `core/volcone.py`) is frozen and is not changed by this text: its code, its
forward log, its back-test record and its reading rule go on as they are. Its text says that any change to it "needs
`MODEL_VERSION` 2 and a new pre-registration". This is a new pre-registration, and number 2 belongs to this model, which
stands beside version 1 and does not replace it. A later change of either model takes the next free number, 3. Rows of
the two models are kept in two files and never counted together.

## 1. What is claimed

For each horizon (1 and 5 trading days) and each lookback (all, 10 years):

- A, on the daily file: walking forward through the rows, the close k rows later lies inside the 68% band in about 68% of
  cases and inside the 95% band in about 95%, over the whole walk.
- B, on the server's own feed (Binance XAUUSDT today): the feed's last close at or before the horizon end lies inside
  the band anchored at the feed's price, at about the same rates, at the origins that were logged. B tests two things
  at once: the model, and whether spot returns describe the feed's returns.

No claim about direction, the median, the price staying inside, a single year, a single market phase, 4 hours, weekends,
or that one lookback is better than the other or than version 1.

## 2. The data

One file, exported by hand by the owner from Investing.com (XAU/USD, spot, daily): 873,230 bytes, SHA-256
`e82f02f15accdea4fcd01b35a75b47b1117146487cf4a810d1bf594d8edcd0eb`, 14,631 rows, 1970-01-05 to 2026-12-23. It is the
registered file: claim A is tested on exactly these bytes. Neither the file nor any row of it is published.

**First close used: 1974-12-31.** Fixed on principle: the first close at which no official price governs the quote (the
US ended official convertibility on 1971-08-15), private persons in the United States may lawfully hold and trade gold,
and an organised dollar market trades it. The last two hold together from 1974-12-31, when the US ban on private
ownership ended and COMEX gold futures began. The first return is the one from that close to the close of 1975-01-02, so
every return used ends in 1975 or later. The 1,243 earlier rows are not used in any way.

**Structure** (13,388 rows from 1974-12-31 on): no parsing problem, no duplicate, no weekend row, newest first; 174
missing weekdays, no calendar gap above 5 days; 187 closes equal to the one before (0.00% rows); no close outside its
row's high and low; every row before 1975-01-02 has one price for open, high, low and close, and 18 later rows too; the
stated change column agrees with the closes in every row; one-row log returns above 0.10 in size on 1980-03-28,
2008-09-17 and 2026-01-30 (all kept), none above 0.25.

**A row is not exactly a trading day of the page's calendar** (section 3, point 8). From 1974-12-31 to 2026-12-22 the
vendor has rows on 56 of the calendar's 148 full-closure weekdays, and 82 of its trading days have no row (37 in the
1970s, 39 in the 1980s, 6 in the 1990s, none since). So one row is exactly one trading day in 99.0% of the steps, and
five rows are exactly five in 94.9% (last ten years: 99.8% and 99.2%); the others are off by one or two.

Unknown and stated as such: the hour of the daily close (section 7); whether the early closes are fixings or market
closes; the vendor's treatment of holidays. The model uses returns between rows, so an unknown but steady close hour
does not matter to it; a change of that hour inside the history would.

## 3. The model, version 2

Constants: see the .json. The maths is `core/volcone_daily.py`; in words:

1. **Rows.** Rows from 1974-12-31 on. The newest row of a file is never used (it may be an unfinished day: the export of
   2026-12-23 was on this PC by 03:25 UTC of that same day and holds a row for it). A row dated D is used from D + 2 days
   00:00 UTC on, which is after its close whatever its hour. A Sunday row less than 7 days older than the newest row is
   left out: the source shows the Sunday evening session as a row of its own for a day or two and then merges it into
   Monday (seen in an export of 2026-12-21; the registered file has none). Any other weekend row refuses the file. For
   the rest, rows are taken as the vendor gives them: a missing weekday is not filled, a 0.00% row is kept, and no return
   is removed for being large. A file with a one-row log return above 0.25 in size, or with more than 7 calendar days
   between two used rows, is refused whole (the registered file has neither).
2. **Returns.** For k = 1 to 5: the log return from each close to the close k rows later. No price level of the file is
   used anywhere.
3. **Lookbacks.** `all`: every row from 1974-12-31 to the last usable one. `10y`: the rows dated within 3,652 days before
   the last usable one.
4. **Band.** The percentiles 2.5, 16, 50, 84 and 97.5 of those returns (NumPy's default linear interpolation); a price is
   `anchor * exp(q)`. 68%: p16 to p84. 95%: p025 to p975. No normal distribution, no scaling by recent volatility, no
   weighting, no conditioning on weekday, news or season.
5. **Overlap and independence.** 1-day returns share no day. 5-day returns start at every row, so neighbours share up to
   four days; all of them are used for the percentiles, and the number of windows that share no day is counted beside
   them (on the registered file, live: `all` 13,386 one-day and 2,677 separate five-day windows; `10y` 2,583 and 516).
   **Separate is not independent**: large moves come in clusters. In the simulations of section 7 the `10y` five-day band
   was as precise as one from about 1,000 independent windows when returns were independent, about 150 with GARCH and
   about 37 with a slow volatility; the `all` band 5,500, 750 and 180.
6. **Availability.** At least 200 separate windows and 1,000 returns at the horizon, a 10-year span for `10y`; otherwise
   unavailable with the reason, never a shorter window. 200 is version 1's own limit below which it calls a 95% band
   weak; it is a count of separate windows, not a promise of 200 independent ones.
7. **Anchor.** The last closed M15 candle of the server's feed, as in version 1.
8. **Horizon end.** The same UTC time k trading days later; a trading day is a New York date (turning at 18:00) from
   Monday to Friday without a full holiday closure in `core.sessions`. The horizons are named in trading days, `1d` and
   `5d`, not in hours: a `1d` window that starts on a Friday lasts 72 hours. Any such stretch holds about 23 open-market
   hours per trading day (half-hourly origins, 2025-12-12 to 2028-01-10: 1 day 19 to 24 h, exactly 23 h in 96%; 5 days
   110.25 to 116 h, exactly 115 h in 81%; the rest are US early closes and the clock changes), which is what a
   close-to-close return holds. This is why a daily close history can serve an intraday anchor, and why it cannot serve
   4 hours.
9. **When.** Only while this text is frozen and the market is open. The file has no weekend price, so there is no cone on
   weekends and holidays. The one-hour daily break counts as open, as in version 1; the last hour before the market opens
   again after a weekend or a full holiday closure does not. After the early halt of a US holiday the market opens again
   the same evening: that last hour (17:00 to 18:00 New York) counts as open, like the daily break.
10. **Old file.** The newest used row may be at most 100 days older than the origin; above 45 days the page asks for a new
    export. A re-export replaces the file; its checks are in `backend/app/volcone_daily_file.py`.

## 4. The two lookbacks

`all` is what the owner asked for: the longest freely traded history, several monetary regimes and crises. `10y` answers
the obvious question about it, how much the band depends on markets that no longer exist. Ten years is a round number
chosen before any result; it leaves 516 separate five-day windows, above the limit of 200. There is no third lookback, and
neither is a recommendation.

## 5. The tests

**A. The registered walk on the daily file (after the freeze, on the registered bytes).** Origins: every k-th row from
1974-12-31, so windows never overlap; at each, the band is made from the rows up to and including it and settled at the
close k rows later. An origin counts when the model is available there. Expected from the dates alone: 1d `all` 12,386
origins from 1978-12-28, 1d `10y` 10,871 from 1984-12-31, 5d `all` 2,476 from 1979-01-05, 5d `10y` 2,174 from 1984-12-31.
It is one fixed calculation: bytes, code, constants and seed are pinned, so a repeat gives the same counts. The script
works it out twice, in two separate processes, writes it only when both agree, and refuses to replace a stored result by a
different one. There is no second walk on a later export. (The live band leaves out the newest days by point 1 of section
3; the walk does not. That is a few returns among thousands.)

**A2. The transfer test (exploratory).** The same bands, by the rules of section 3 (the registered file cut at each
origin), anchored on the stored M15 candles of the server's feed (Binance XAUUSDT) at the forward grid's origins from
2025-12-15 04:00 UTC (more than 24 hours after the listing), as far as their windows ended before the freeze; what comes
later belongs to B. Settled by the forward log's rule. Exploratory: the designers had seen how version 1 did on the same
candles, and one year is one market phase. No verdict is given.

**B. The forward log.** Origins: 04:00 UTC (12:00 in Ulaanbaatar) of every trading day (1d), and of every fifth trading
day counted from Monday 2025-12-15 (5d). A row is written only by the running server, at most 60 s after the origin,
with the feed ok, this text frozen, the market open and an accepted file, once per (feed, model version, key of this
pre-registration, horizon, lookback, origin). The key is one SHA-256 over the hashes of this file and the .json, so it
changes when either changes. A row stores the anchor, the five prices, the end time, the counts, the daily file's SHA-256
and its last used date. Rows are never written later, edited or deleted (`data/volcone_daily.db` refuses it).

**Settlement of A2 and B**: version 1's rule with this model's end time. Wait until the verified range of the server's
candle store that holds the anchor candle reaches the end; take the last close at or before the end; edges count as
inside. `unscorable` with `no_candles` when the anchor candle or the quarter hour that ends at the horizon end is missing
in a verified range (a hole earlier in the window only makes the path incomplete); with `not_verified` when the range is
still not verified 30 days after the end, and never before one run of the server has looked at the row 17,280 times (24
hours of its 5-second checks: after a long stop the candle store first has to fill the gap). Unscorable rows are reported
and excluded.

**Measures.** Primary: closed inside 68% and 95%. Descriptive: stayed inside (highs and lows of the path against the
terminal edges), the counts by calendar year. Stayed inside needs a whole path: in A a window that holds a row with one
price (its high equal to its low), and in A2 and B a window with a hole, is left out of those counts and kept in the
primary ones.

## 6. Reading rules

- **A**: per series, the share inside with a calendar-year block bootstrap (years of the origins, sorted;
  `default_rng(20261223).integers(0, w, (2000, w))`; 95% percentile interval). `ok` when the nominal rate is inside the
  interval (no difference detected; not a confirmation), `narrow` when the interval lies below it, `wide` when above. The
  four series and two bands give eight verdicts, all reported. They come from one price path, so they are not eight
  confirmations; and if every band is right, at least one of the eight still reads `narrow` or `wide` in 21 to 39% of
  simulated histories (section 7).
- **B**: per series, one frozen evaluation the first time it has 300 scored rows (1d) or 150 (5d) from at least 52 UTC
  weeks, on every row scored by then: week-block bootstrap, same draws and seed, same three words, with the pending and
  unscorable rows named beside it. Before that, counts only. These four series share one price path too.
- **What a verdict of B means.** It says whether the band fitted the volatility of the logged period, not whether the
  model is right in the long run. Volatility comes in long phases and this band does not follow them, so a band that is
  right over decades will often look narrow or wide over one to three years. On simulated returns with such phases a band
  with exactly the nominal long-run rate got `narrow` or `wide` in 49 to 70% of samples of 300 one-day rows and in 25 to
  57% of samples of 150 five-day rows. The page says this beside the verdict.

## 7. What was seen before freezing

**Of the daily series**

- 2026-12-21 and 2026-12-23: two short exports (22 and 23 rows, 2026-11-23 to 2026-12-23) were read with their prices.
  Their closes, highs and lows were compared in level with the Binance feed, the closes at each possible closing hour. The
  feed stood about 6 USD above the file's highs and lows, 2 USD above its closes at 00:00 UTC and 6 to 7 USD at 22:00 and
  23:00 UTC (medians of 21 and 22 days). Taken alone, 00:00 UTC fits best; allowing for the 6 USD level difference, 22:00
  to 23:00 UTC (the New York close) does. The hour stays open, and nothing here uses it.
- 2026-12-23: an export from 2000 on and the registered file were looked at for first and last rows, gaps, weekdays, rows
  per decade, rows with one price, and nine mid-December closes between 1980 and 2026. The designer read the header and
  the ten newest rows with their prices.
- 2026-12-23 04:45:10 UTC: the first date, the two lookbacks and the rules for the newest row and for large returns were
  written down. The task had already named 1974-12-31 as the end of the US ban and 1975 as the first year with a real
  daily range, so the file's agreement with the date is not independent evidence for it.
- After that: the structure in section 2; the sizes of the three largest one-row log returns (0.1257, 0.1031 and -0.1035)
  and of one jump that was undone the next day (1979-10-10, 0.0607 then -0.0695); how often an open equals the close
  before; the one-price rows and some holiday rows. A reviewer compared the dates with the calendar and added the Sunday
  rule.
- Apart from the counts and sizes named here and in section 2, no figure of the returns was computed: no quantile, no
  standard deviation, no share inside a band. The work logs of the sessions and agents that touched the file were checked
  for this.

**Of other data**

- Version 1's results on Binance XAUUSDT for 2025-12 to 2026-12 (its pre-registration and
  `docs/reports/2026-12-20-volcone-backtest.md`). They suggested keeping plain percentiles, the five percentiles and the
  settlement rule.
- The public history of the gold price, which anyone designing this knows in outline (the peak of 1980, the quiet 1990s,
  2008, 2013, 2020, the rise of 2024 to 2026). Test A is therefore registered but not blind; only B is on data that did
  not exist.

**Simulations that read no market data** (textbook settings, not fitted): independent normal returns, GARCH(1,1) with
0.05 and 0.94, and a log volatility with a one-year half-life and a standard deviation of 0.35. 1,000 histories each,
intervals by the code's own function.

| A right band is called `narrow` or `wide` | independent | GARCH | slow |
|---|---|---|---|
| A, `all`, year blocks | 6 to 7% | 9 to 11% | 23 to 29% |
| A, `10y`, year blocks | 0 to 3% | below 1% | 1 to 4% |
| A, at least one of the eight verdicts | 26% | 21% | 39% |
| B, 300 one-day rows, week blocks | 4 to 5% | 49 to 53% | 69 to 70% |
| B, 150 five-day rows, week blocks | 5 to 8% | 25 to 31% | 55 to 57% |

Week blocks in A gave 51 to 56% and 79 to 80% in the last two columns (150 histories), which is why A uses years.

What the tests can see: a band 10% too narrow (about 63% instead of 68%, 92 to 93% instead of 95%) got `narrow` in A in
100%, 79 to 99.5% and 58 to 82% of histories. In B, at 300 one-day rows, it got `narrow` in 41 to 43%, 34 to 45% and 33
to 47%, where a right band got it in 1 to 2%, 17 to 24% and 20 to 34%: B misses such a band more often than it finds it,
and while volatility comes in phases it can hardly tell the two apart.

How far a band is off only because it is estimated: 90% of the `10y` five-day 68% bands had a true long-run rate between
65 and 70% (independent), 62 and 74% (GARCH), 55 and 80% (slow); of the `all` bands between 67 and 69%, 65 and 71%, 62
and 73%.

## 8. What is not done

No pooling across horizons, lookbacks, feeds or model versions. No best lookback. No parameter is changed after a result:
if a band fails, the page says so and a new idea takes a new version. No second walk on a later export. No use of the
file's closing hour. No level of the file is ever shown as a price of the feed. No verdict switches anything on or off.

## 9. Changes

Any change to a constant, to the maths, to the first date or to `core.sessions`' calendar needs a new model version and a
new pre-registration; until then the pinned hashes stop this model. A re-export of the same series is not a change: each
row names its file. Another vendor or another instrument is a change. A feed change starts a new forward record.

## 10. Known limits

- The band does not know the current volatility: in a stormy phase it is too narrow, in a quiet one too wide, for months.
- Spot and the Binance perpetual differ (funding, basis, weekend trading); the difference is inside B and is not
  measured apart.
- The daily close hour is undocumented, rows on holidays are the vendor's, and a few rows span no or two trading days.
- Years are few (43 to 49 blocks) and volatility phases can outlast a year, so even A's intervals are somewhat short for
  `all`. A 95% band made from ten years is slightly narrow on average (93.6 to 94.9% in the simulations).
- 5d reaches its gate after about three years of a server that runs at every origin; 1d after about 14 months.
- Rows exist only for origins at which the server ran.
- The calendar is CME's, not MOT Capital's.
