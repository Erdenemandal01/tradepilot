# Pre-registration: «Хэлбэлзлийн хүрээ», «Одоогийн хэлбэлзэл», model version 3 (2026-12-24)

Written 2026-12-24, before any figure of this rule was computed on a real price; section 7 lists everything that was
seen. The constants are repeated in a `.json` beside this file, which also pins the SHA-256 (LF form) of
`backend/app/core/volcone_now.py`, `volcone_daily.py` and `volcone.py` and the fingerprint of the calendar in
`backend/app/core/sessions.py`. The walk's record names the SHA-256 of every other file its figures rest on (the file
reader, the log, the candle store, the service, the script); repairing one of those is not a new model, as in version 2.

**The freeze** is the owner's act: after he approves this text, a `.sha256` file is written (the LF-form lines of this file
and of the .json, and a `frozen <UTC time>` line). Until then, and whenever a frozen file, the pinned code or the calendar
differs, the script computes nothing, the server writes no forward row, and the page shows no band, no size and no ratio of
this model. The programs check this themselves every time.

The cone is a view only. It is not a signal, not a target and not advice; it never feeds the live rule C0, S1, E1, the
journal, e-mails, notifications or the chart. It says where the close one trading day later usually lies, given how large
the moves are now. It does not say which way the price goes, nor how far it goes in between, so it is no place for a stop
or a target.

Model versions 1 and 2 are frozen and are not changed by this text: their code, logs, records and reading rules go on as
they are. Version 2's text names 3 as the next free number for a change of either model. Rows of the three models are kept
in three files and never counted together.

## 1. What is claimed

Version 2's band is made from the moves of decades and does not know the present volatility. Version 3 keeps that long
history for the shape of the band and takes its size from the last 74 trading days. One horizon: **1 trading day**.

At origins from 1979 to the end of 2025 of the registered daily file:

- the next close lies inside the 68% band in about 68% and inside the 95% band in about 95% of cases,
- this holds roughly on days of small, middle and large size and in most single years, not only on average, and
- the band scores better, by one proper score on the same origins, than version 2's two bands and than this same rule with
  a size three months old.

And, forward, on the server's own feed: the band holds at about these rates at the origins that are logged.

No claim about direction, the median, the price staying inside, the first days of a storm, 5 days, 4 hours or weekends.

**Why not 5 days.** A 5-day band would be the feed's one-day size times the file's ratio of 5-day to one-day moves. Version
2's published test hints that this ratio is not the same on the feed (section 7), a walk on the file cannot see that, and a
forward verdict would take about three years. Version 2's 5-day band stays on the page.

## 2. The data

- **The registered daily file**, the same bytes as version 2's (Investing.com XAU/USD, 873,230 bytes, SHA-256
  `e82f02f15accdea4fcd01b35a75b47b1117146487cf4a810d1bf594d8edcd0eb`; 13,387 usable rows, 1974-12-31 to 2026-12-22).
  Version 2's loader and row rules, imported unchanged. Neither the file nor a row of it is published.
- **The server's own feed** (Binance XAUUSDT, M15 candles in version 1's candle store), read only. The model asks the
  source for nothing.

## 3. The model, version 3

Natural logarithms. `c[i]` is the log close of usable row i, i = 0 .. N-1.

1. **Size of the present movement.** For i >= 74, from the closes i-74 .. i only:
   `s[i] = sum over m = 0..73 of w[m] * |c[i-m] - c[i-m-1]|`, with `w[m] = 0.94^m / (sum over u = 0..73 of 0.94^u)`.
   In words: the average size of the last 74 daily moves, newer days weighing more (the newest 6.1%, the last 11 half, the
   last 20 72%). No mean is subtracted, no move is capped or removed.
2. **Scaled past returns.** For j >= 74: `z[j] = (c[j+1] - c[j]) / s[j]`. The size is known before the move it divides. A
   row with `s[j] = 0` is left out. An origin with `s[n] = 0` keeps its place, with a band of no width.
3. **Percentiles** at last usable row n: `q(p)` = NumPy's default percentile of `z[j]`, 74 <= j <= n-1, for p = 2.5, 16, 50,
   84, 97.5%. All of the history, one lookback. Available from 1,000 samples on.
4. **Band**: `price * exp(q(p) * s)`. 68%: p16 to p84. 95%: p2.5 to p97.5. Edges count as inside.
5. **In the walk**, at origin row n: s = s[n], price = the close of row n, settled at the close of row n+1.
6. **Live**: s comes only from the feed. T0 is the latest 04:00 UTC of a trading day at or before the band's start.
   Nothing is worked out for a T0 before the store's verified range holds the quarter hour from 03:45 to 04:00 UTC of that
   day (`CandleStore.run(T0 - 900)` gives a range); until then there is no size, and no earlier candle stands in for it.
   The price of T0's own day is the close of the candle that closed at T0; when that verified quarter hour holds no
   candle, there is no size for this T0. For each earlier trading day, the price is the close of the last stored candle
   that closed in (03:00, 04:00] UTC of that day; a trading day without one is left out and the next move spans it. The
   newest 75 day prices, T0's included, go through the function of point 1. There is no size, and so no band, when fewer
   than 75 exist, when more than 3 trading days are missing between the oldest and T0, when the oldest does not lie in the
   same verified range as T0, when one move is above 0.25, or when s = 0.
7. **Held for a day.** s and the percentiles belong to T0 and are held until the next T0; between them only the price the
   band starts from moves on. (A size taken anew all day would swing by the sampling hour alone: about 1.3 times between
   the widest and the narrowest hour of a day, simulated with nothing happening.) Both depend on T0 and on the file in
   place, not on when they were computed: after a restart or a new export they are worked out again for the same T0, with
   the rows usable at T0. A refused or missing file takes the band away at once.
8. **Everything else is version 2's**, imported: use of a row from its date + 2 days, the newest row never, trading days,
   the end one trading day later, market hours, the 45 and 100 day limits for an old file, the last closed M15 candle as
   the start.

The daily file's own size is never used live and never fills a hole: a size some weeks old is the fault this model is to
remove. A file some weeks old is harmless here, because only the percentiles come from it.

**The usual size, for one sentence on the page.** `M` = the median of `s[j]` over all usable rows j >= 74 of the
registered file, worked out once together with `t` and kept in the walk's record. The feed and the file need not move
alike, so the two are compared through one measured number, the conversion `t` of test T: `R = s / (t * M)`, with one
word: small (R < 2/3), about usual, large (R > 3/2). It is never part of the band. These words are not the thirds of
condition 2: "small, middle and large size" in sections 1 and 10 means those thirds.

## 4. Constants and why

| Constant | Value | Reason |
|---|---|---|
| Decay | 0.94 a day | RiskMetrics' published value for daily moves (1996, section 5.3.2), a compromise over some 480 series, found for averages of squared moves. Its use on absolute moves is ours. Not fitted to gold, and no other value may be tried on the file |
| Window | 74 moves | RiskMetrics' table 5.7: 74 days hold all but 1% of the weight at 0.94. A finite window lets file and feed use the same formula |
| Size measure | mean absolute move | Published practice squares the moves. On synthetic returns the two scored within about 1% of each other on the average of each invented world (single histories: up to 2.5%), but a day of ten times the average move makes a squared band about 2.1 times as wide the next day and this one 1.5 times. Chosen on synthetic returns, by people who knew that January 2026 held a day of -0.1035 |
| Percentiles, origins, settlement, gate | version 2's | so the two compare row by row |
| Lookback | one, all since 1974-12-31 | dividing by the size of the time removes the main reason for a second |
| Limits of section 6 | round numbers | set by hand from synthetic pass rates, before any figure of this rule. For condition 3 version 2's published yearly table had been counted against the same limits first (section 7) |
| Bootstrap | 2,000 draws, seed 20261224 for every interval of test A | version 2's method. A2 and the forward log's own evaluation use version 2's function with its seed 20261223. The walk's record says PASS or NOT PASSED and the failed condition, never version 2's three words |

## 5. The tests

**A. The registered walk**, once, after the freeze, on the registered bytes. Origins: every row. Expected from the row
numbers alone: the first origin is row 1,074, 12,312 in all. **Judged: origins dated up to 2025-12-31**, 12,059. The year
2026 is the reason this model exists and everybody has seen it, so its 253 origins are printed beside the result and count
for nothing. Worked out twice in two processes, stored only when both agree and when version 2's bands, worked out again
inside it, give the counts of version 2's published record; never replaced by another result, never repeated on a later
export.

**A2. The transfer (exploratory, no verdict).** The live rule at the forward grid's origins on the stored candles, the
file cut at each origin, from the first origin that has a size (2026-03-30 by the calendar, the day of the 75th day
price), as far as their windows ended before the freeze: 192 origins if that were on 2026-12-24 after 04:00 UTC, one
more each trading day. Settled by version 2's rule; an origin without its own 04:00 candle counts as unscorable. A later
one that has no size for another reason has no band: it is no row, and the number of these is printed. The candles must
reach the freeze, and the server's store must have no part that is not filled yet, else the script refuses; candle files
given in place of the store count as whole.

**T. The conversion.** Worked out once, on the registered file and the candles stored before the freeze, and never again.
For every trading day with a feed size whose previous trading day has a usable row in the file: the feed's size at
04:00 UTC divided by the file's size at that row. `t` is the median. With fewer than 100 pairs, or on another feed than the
one measured, R and its word are not shown. It decides nothing about the band, whose size and outcome both come from the
feed.

**The walk may be recorded without A2 and T** when no candles are given. Both may then be added once, together, by a later
run under the same key and up to the same freeze, and never change afterwards. Until then a band that passed is shown and
its rows are written, the card says that A2 has not been measured on this feed, and R and its word are not shown.

**B. The forward log.** Version 2's origins (04:00 UTC of every trading day), its 60-second rule, its table and its
settlement, in a file of its own (`data/volcone_now.db`). Rows are written only after the walk's record is accepted and
only when it passed. A missed origin stays missing. s is not a column: it follows from the stored candles, which are never
overwritten.

**Stayed inside (descriptive, no verdict).** As in version 2, for A, A2 and B: the share of windows whose highs and lows
never left the band, printed beside the share of closes in the report and on the card.

## 6. Reading rules

**A: four conditions on the judged origins.** All limits are included. Intervals: 95%, from resampling the calendar years
of the origins, sorted; `default_rng(20261224).integers(0, w, (2000, w))` anew for each interval.

1. **On average**: the interval of the share inside the 68% band lies wholly in 64 to 72%, that of the 95% band in 93 to 97%.
2. **At every size**: the origins are split by s[n]: lowest third when it is at or below the 33 1/3 percentile of s[74] ..
   s[n] (every row up to n), highest when above the 66 2/3 percentile, else middle. In each third the 68% band held 58 to
   78% and the 95% band at least 90%. A third with fewer than 300 origins is named and not judged.
3. **In most years**: in at least 75% of the years with 20 or more origins the 68% band held 58 to 78%.
4. **Better than what there is, and better for being fresh**: the ratio of summed scores, this rule over its rival, has its
   whole interval below 1 against each of three rivals, on the origins both have: version 2 `all` (12,059 origins), version
   2 `10y` (10,618), and this same rule with every size taken 60 rows earlier (`s[j-60]` in points 2 to 5; 11,999). Each
   draw divides the two sums over the drawn years. The score of one band set is
   `sum over p in {2.5, 16, 84, 97.5%} of (x - e_p) * p if x >= e_p, else (e_p - x) * (1 - p)`, with x the log return and
   e_p the band's edge as a log return. It punishes width and misses together, so a wide band gains nothing by being safe.

**PASS** = all four. Anything else is **NOT PASSED**, with the failed condition named.

| Outcome | What happens |
|---|---|
| PASS | the band is shown, with the measured shares of the walk, of 2026 and of A2 beside it, each with its number of cases, and forward rows are written |
| NOT PASSED | the band is never shown, no row is written, and the page says that it was tried and which condition failed. Version 2's band, figures and log stay as they are. One line under its card gives the present size s and, when T allows, R with its word: a statement about past days, not a band |

A pass is not a confirmation: the history is publicly known, and version 2's yearly table was seen. If the walk fails and
2026 looks good, it has failed.

**Bad figures after a pass.** The figures of 2026 (file) and of A2 (feed) are called bad when the 68% band held less than 58
or more than 78%, or the 95% band less than 90%. They change no verdict, but they stand in the report's first paragraph and
in one sentence above the band on the card until the forward log is evaluated.

**Nothing is tried again** on this file with another decay, window, measure or limit. A new idea is version 4 and needs data
that do not exist yet.

**B, the stop rule.** The scored rows of one feed, in the order of their origins, are cut into blocks of 60, each feed for
itself; unscorable rows are skipped. A block is read once it is full and no row of the same feed with an earlier origin
than its last one is pending. With 30 or fewer
of 60 inside the 68% band, or 51 or fewer inside the 95% band, the band is taken off the page for good: for this model
version and key, on every feed. Its rows go on being written. Blocks are read for as long as the band is shown, also after
the gate. The state is worked out from the stored rows each time; while the log exists but cannot be read, no band is shown.

**B, the gate.** Version 2's, once per feed, at 300 scored rows from at least 52 weeks: `ok`, `narrow` or `wide` per band.
`narrow` on either band takes the band off the page for good, on every feed, as under the stop rule. `wide` is printed on
the card.

This differs from version 2, where no verdict switches anything: a band that claims to follow the present must go when it
does not.

## 7. What was seen before freezing

**Of gold**

- Everything in version 2's pre-registration, section 7, and its published back-test
  (`docs/reports/2026-12-24-volcone-daily-backtest.md`) with the table by year. In 2026 its 1-day 68% band held 40.3%
  (whole history) and 37.5% (ten years) of closes. That is why this model was asked for. **Conditions 3 and 4 are therefore
  registered but not blind.** Version 2's yearly table was counted against the limits of condition 3 before they were
  adopted: up to 2025 its 68% band was within them in 22 of 47 and 17 of 41 years. It fails the 75%, and the designers
  knew this.
- In that report the 1-day 68% bands held 50.2 and 47.5% on the feed's candles over about the same year, and the 5-day bands
  35.8 and 35.8% (file, 2026: 38.0 and 36.0%; only 50 to 53 origins). So the feed's one-day moves were probably smaller than
  the file's while its 5-day moves were not. This is why 5 days is left out and why R uses a measured conversion.
- Version 1's pre-registration, section 3, reports a relative of this rule (percentiles of returns scaled by a 0.94
  average) on Binance candles of 2026-06-01 to 2026-11-23. **There scaling did not help at 24 hours and 7 days.** 24
  hours, 175 origins, inside 68 / 95%: scaled 61.7 / 93.7 (90 days) and 62.9 / 97.1 (all history), plain 63.4 / 94.9 and
  67.4 / 96.6. 7 days, 169 overlapping origins: scaled 60.4 / 91.7 and 64.5 / 95.3, plain 60.4 / 88.8 and 69.8 / 98.8. At
  4 hours, 1,050 origins, the two were close and the scaled one slightly nearer: scaled 68.4 / 94.8 and 68.5 / 95.0, plain
  67.2 / 95.3 and 68.9 / 97.0. Version 1 chose plain percentiles after seeing this, and version 2 kept them; version 3
  reverses that choice. The differences are about the size of the sampling error (3 to 4 points at 175 origins), and that
  history was a few months long, not 50 years, so it decides nothing. But it is the only result on real gold this project
  has for such a rule, and at the horizon nearest to this rule's it is not in its favour.
- **No size, ratio, percentile, share or score of this rule was computed on the daily file, the stored candles or any
  other real price.** The tool calls of all eight helpers who designed it and of the three who reviewed the first draft
  were read to check this, on 2026-12-24, and the same day those of the two who checked the revised draft, of the four
  who wrote the programs, of the eight who reviewed programs and text and of the three who checked the corrections: they
  worked on invented prices only. Anyone who works on a later draft is checked the same way before the freeze, and the
  date is added here. The reviewers counted shares in version 2's published tables; those counts are given above.

**Of published work** (read by a helper, several papers only as abstracts). In simulations and by their authors' claims,
volatility-scaled percentiles beat plain ones when volatility shifts. In the one comparison on real data whose figures could
be read (energy futures, 2015) the fast-scaled version did worst, though it passed; on an oil
price spread in the same paper it failed all three back-tests. In the one gold back-test of such bands
that could be read (daily, 2005 to 2009, 99% one-sided) the 0.94 average and a filtered historical simulation both failed: 21
and 20 breaches where about 10 were expected, so both were too narrow; that study's own tables do not fully agree with each
other. In a second gold study (second half of 2008) the 0.94 average ranked 2nd of 13 by squared error and 10th by absolute
error. A search result with a fit to gold futures up to 2026-12-18 was opened; its figures were not used.

**Of synthetic returns.** Rules compared before this one was chosen: the squared average with 0.94 and with 0.97; the
absolute average with 0.94 (chosen); plain averages of 20, 60 and 250 days; the median absolute move; version 2's band times
today's ratio. Two of three independent designs kept the squared average. The absolute one was taken because single huge days
widen it less and it passed at least as often in every invented world at 1 day (changing shape:
100% against 37 to 40%; rare huge days: 96 to 98% against 36 to 38%). About 6,000 earlier histories and the designers' and
reviewers' own runs served to choose it and to set the limits; a first draft had two horizons and did not ask that a fresh
size beat an old one. The table is from 3,000 new histories, as long as the file, two separate batches of 125 in each of
twelve invented worlds, with the rule and the conditions as written above.

| Share of histories that PASS | Eight worlds with changing volatility | Shape also changes over the decades | Daily closes noisier in early decades | Two worlds with constant volatility |
|---|---|---|---|---|
| the rule | 94 to 100% | 100% | 100% | 0% |
| the same band 5% too narrow | 93 to 100% | 4 to 5% | 98 to 100% | 0% |
| the same band 5% too wide | 85 to 100% | 90 to 94% | 98 to 99% | 0% |
| the same band 10% too narrow | 0% | 0% | 0% | 0% |
| the same band 10% too wide | 0 to 10% | 0% | 0% | 0% |
| a band that follows only half of the change in size | 15 to 100% | 11 to 18% | 49 to 68% | 0% |
| the same rule with a size 20 days old | 0 to 100% | 99 to 100% | 95% | 0% |
| version 2's whole-history band, conditions 1 to 3 only | 0 to 6% | 0% | 0 to 1% | 100% |

With constant volatility version 2 is as good, so nothing should pass there. The same rule with a size 60 days old and
version 2's bands can never pass: condition 4 compares them with themselves.

- **What a PASS does not show.** The walk hardly sees a width that is 5% off. A size 20 days old, and a band that follows
  only half of the change, often pass too. So a PASS says that the band follows the present better than one three months
  old, not that it follows it as fast or as fully as it should.
- The gain in score over version 2 was small: median 4.6%, 2.5 to 10% in nine of ten histories of the eight worlds. What
  changes is how the misses are spread: the rule was within the limits of condition 3 in 99% of its years, version 2 in 59%.
- Forward, over the first 300 rows in the eight worlds, a right band got `narrow` in 0.4 and 0.7% (68 and 95% band) and
  `wide` in 0.7 and 2.2%. Stop rule and gate together took it off by then in 2.4%. The stop rule has no end: it alone took a
  right band off within about five years in 5% and within about ten in 10%.
- A faulty band is found slowly: by the gate, one 10% too narrow was off in 52%, one that follows only half of the change in
  25%, one with a size 20 days old in 18%.
- A band that did as badly as version 2 in 2026 would fail one block of 60 in about 97% of cases at the file's rates (40
  and 84% inside), but in about 71% at the feed's (50.2 and 85.3%), which are the ones the log sees (independent rows
  assumed). It would go after about three to six months of a server that runs at every origin. With 60 and 93% inside,
  five blocks in a row take it off in only about 38% of cases.

## 8. What is not done

No pooling across feeds or models. No constant is changed after a result. No second walk. No size from the daily file live.
No level of the file is shown as a price of the feed. No text calls the band correct, safe or confirmed, or a place for a
stop or a target.

## 9. Changes

Any change to a constant, the maths, the pinned files or the calendar needs a new model version and a new
pre-registration. A re-export of the same series is not a change. A new feed starts a new forward record and needs 75 day
prices in the store first, from its history or by waiting.

## 10. Known limits

- **It follows, it does not foresee.** If moves double overnight and stay so (simulated), the 68% band holds 40% on the
  first day, 54% after ten trading days, 61% after twenty and 65% after thirty; the 95% band 75, 88, 92 and 93%. On the
  first day of such a storm one close in four falls outside the 95% band. When moves halve it is too wide for longer: 92,
  85, 78 and 74% inside the 68% band, still 71% after forty.
- One day of ten times the average move widens the band 1.5 times the next day and still 1.3 times ten trading days later,
  even if nothing follows.
- It is somewhat too narrow on days of small size and somewhat too wide on days of large size (60 to 65% and 69 to 75% inside
  the 68% band in the invented worlds), because 74 days measure the size only roughly. Expected, and inside condition 2.
- The walk hardly sees a size that is some weeks late when volatility changes slowly, nor a width that is 5% off, nor a
  band that follows only half of the change (section 7).
- The width is up to one trading day old, on Sunday evening the age of Friday's 04:00.
- Spot and the Binance perpetual differ. That the shape of the file's moves fits the feed's is tested only by A2 and B.
- The log reaches its gate after about 14 months of a server that runs at every origin. Rows exist only for origins at
  which it ran.
- The daily close hour is undocumented, and the calendar is CME's, not MOT Capital's.
