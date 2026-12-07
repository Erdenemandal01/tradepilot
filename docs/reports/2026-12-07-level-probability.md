# Level-hit probabilities (30 min / 1 h / 4 h): training and walk-forward evaluation

Date: 2026-12-07. Status: research record for the «Зах зээлийн шинжилгээ» panel, not trading advice.
Model file: data/levelprob_model.json (not in git), trained 2026-12-07 16:19 UTC by
`backend/scripts/train_levelprob.py`: model version 2, level rule `untaken-swings+open-market-windows/1`.
The generated full record (every fold, the side test, every table) is
docs/reports/2026-12-07-levelprob-research.md. A plain Mongolian version of this report is
docs/reports/2026-12-07-level-probability-mn.md. The numbers of the two earlier models of the same day are
kept at the end, under "History", and are not current.

Revised the same day after a second review: the week slices are now built in New York time (the earlier fixed
UTC span missed the winter Sunday open and wrongly said far levels were under-predicted before the Friday
close); the server now makes each live set
exactly as a training example (the close's price and a window from the close); and the live record gets a skill
against the model's base rate, a week-block interval and a reading rule fixed before any live row. The model's
bins and every walk-forward number are unchanged; only `trained_at` and the slices in the file changed.

Revised again the same day after a third review. That review found that this report called the model "well
calibrated" where it is not: it read a Brier skill above 0 as calibration. The skill only says that the
distance still ranks the levels; whether the probabilities are right is "mean predicted vs observed". By that
measure the model is off by the hour of the day (about +13 points in the US morning and −9 in the US
afternoon at 1 h, in every test month; "By time of day" below), over-predicts the last hour before the
Friday close (it is not "fine"), and inside its nearest and its open-ended farthest bin the panel's single
number hides a wide spread ("Inside the nearest and the farthest bin"). The trainer now stores these
slices (`time_of_day_record`, `inside_bins_record`, a mean probability for every week slice) and the full
record prints mean predicted beside observed for each. Retrained at 16:19 UTC for that: the bins and every
walk-forward number are again unchanged. Nothing here changes the model or its probabilities; the panel's
notes now say that the number is averaged over all hours of the day, a level 5 ATR or more away gets a short
note, and a target the price has reached inside its window shows «Хүрсэн HH:MM» instead of a percentage.

## Summary

- **The question.** At the close of an M15 candle the panel names the nearest level above the price and
  the nearest level below it. How often did the price reach a level that far away within the next
  30 minutes, 1 hour or 4 hours? The upper and lower levels are judged apart, so the two numbers are not
  forced to add up to 100%.
- **What a level and an example are now (the level rule).**
  1. A level is the nearest confirmed M15 swing (k = 2) or non-broken zone edge, but only an **untaken**
     swing: a swing that a closed candle has reached since it was confirmed is no longer a level.
  2. An example counts only when spot gold is **open for the whole window**. Binance trades around the
     clock; the broker does not. Windows that touch the weekend or the daily one-hour break are left out,
     and the panel shows no percentage for them («Энэ цонх зах зээл хаалттай байж болох цагтай давхцаж
     байгаа тул (ойролцоо цагийн хуваарь) магадлал харуулахгүй»).
- **These hours are assumed, not the broker's.** Every number here rests on this model of the hours
  (core/sessions.py): closed Friday 17:00 to Sunday 18:00 New York and daily 17:00–18:00 New York, US
  daylight saving time by date arithmetic, holidays unknown. It is not MOT Capital's real calendar.
- **How the rule was chosen.** Both parts were adopted on 2026-12-07 by the code-review workflow, after the
  walk-forward results of the earlier rule (every swing a level, all 24/7 windows) on the same February to
  November 2026 test months had been seen. The owner has not approved them yet (see "For the owner to
  decide"). The skill below is therefore not a pre-registered out-of-sample estimate for this rule. The
  first clean out-of-sample test is the live record the server keeps in data/level_predictions.db. It is
  read only by a rule fixed now, before any live row exists: per window at least 2,000 settled rows with a
  shown probability, spread over at least 8 different weeks; it confirms the model in a window only when
  the lower end of the live skill's 95% interval (against this model's base rate, whole weeks resampled)
  is above 0. No conclusion before that. The interval is computed only from 8 weeks on (with fewer week
  blocks a percentile bootstrap is no 95% interval) and is approximate even then.
- **Display rule** (frozen before any test result): a (window, distance bin) probability is shown only
  when the bin has at least 200 training examples AND the window's walk-forward Brier skill is at
  least 0. Otherwise the panel says «Магадлал тооцоход өгөгдөл хүрэлцээгүй».
- **Result: all three windows pass, and all 8 bins in each are shown (24 of 24).** Up and down share one
  number per distance bin in every window (the sides are pooled; see "Up and down"). Walk-forward over 10
  monthly test folds (February to November 2026), market hours only:

| window | examples (final fit) | test rows | base rate (test) | Brier model | Brier climatology | skill | 95% interval | folds with skill >= 0 | fold skill min .. max | bins shown |
|---|---|---|---|---|---|---|---|---|---|---|
| 30m | 44099 | 37795 | 30.8% | 0.1318 | 0.2133 | 0.382 | 0.373 to 0.391 | 10 of 10 | 0.363 .. 0.413 | 8 of 8 |
| 1h | 43132 | 36966 | 40.3% | 0.1546 | 0.2410 | 0.359 | 0.348 to 0.368 | 10 of 10 | 0.335 .. 0.378 | 8 of 8 |
| 4h | 37294 | 31971 | 60.9% | 0.1687 | 0.2384 | 0.292 | 0.275 to 0.307 | 10 of 10 | 0.251 .. 0.333 | 8 of 8 |

- **What the skill means.** The model is just "how far away is the level, in ATRs". Nearly all of its
  skill over the base rate comes from that: a near level is reached more often than a far one. It
  says nothing about direction, and it is not a trading edge. A skill above 0 is not calibration: it
  says the distance ranks the levels, not that a "40%" happens 40% of the time in every situation.
- **What to know before trusting a percentage** (details under Caveats):
  1. The hours are assumed (above), and the rule was chosen after seeing these test months.
  2. **The number is one per distance bin, averaged over every hour of the day.** Calibration is good only
     when pooled over the whole day; by the New York hour the window starts in it is off by up to about
     12 to 15 points on average and about 20 in single bins, always in the same direction in every test
     month (up to 23 points in a single bin). In the US morning (08–10 New York) and in the first hours after the daily break (18–21 New
     York) levels were reached more often than shown (1 h: +13.1 and +9.9 points), from noon to the
     daily break (12–17 New York) less often (1 h: −8.9 points). About half of all test rows (47% / 55% /
     53% for 30 m / 1 h / 4 h) fall in hours whose average error is 5 points or more.
  3. Both edges of the trading week are cases of the same effect: in the first hour after the weekly open
     far levels were reached much more often than shown (3+ ATR: 1.2% / 2.9% / 13.6% predicted, 10.7% /
     17.1% / 40.7% observed); in the last hour before the Friday close every window over-predicted (mean
     35.5% / 45.1% / 64.5% predicted, 26.3% / 33.2% / 49.1% observed).
  4. Inside a bin the number is an average: a level 0.02 ATR away and one 0.24 ATR away get the same
     84% at 30 m (96% and 74% observed); at 4 h a level 7–10 ATR away gets the 3+ ATR bin's 14% (6%
     observed).
  5. This is Binance XAUUSDT perpetual data, not the broker's fills. A past frequency is not a promise.

## Data and date range

- Source: Binance USD-M XAUUSDT perpetual, public klines, stored in data/ (read only):
  - M15: 33,332 closed candles, 2025-12-11 08:00 to 2026-11-23 13:00 UTC, no holes.
  - M1: 499,975 closed candles, 2025-12-11 08:05 to 2026-11-23 13:00 UTC, no holes.
- Decision times: every M15 close with at least 100 hole-free candles behind it, 33,233 of them,
  2025-12-12 09:00 to 2026-11-23 13:00 UTC.
- Walk-forward test period: 2026-02-01 to 2026-11-23 (10 monthly folds; the first starts at least 45
  days after the first decision).
- Levels per decision: the last 1500 closed M15 candles up to t (the server's window), ATR(14),
  `core.structure.find_swings` (k = 2), `find_zones` (max 12 zones) as of t, then `levels_at` at the
  M15 close with the candles passed in, so only untaken swings count. Of the upper levels 27,017 were zone
  edges, 5,822 swing highs and 394 missing (nothing above the price); of the lower levels 27,514 zone
  edges, 5,336 swing lows and 383 missing.
- Distances: 13% of all levels lie within 0.25 ATR of the price; the median distance is $5.64 (1 h
  examples: $9.09). ATR(14) on M15: median $7.06 (mean $7.76); 5% of decisions below $0.79 (quiet weekend
  hours), 5% above $17.48.

Examples per window and side. Every decision is counted once: decisions = no level + M1 window incomplete
+ market closed + examples (no decision lacked an ATR). Incomplete windows are excluded, never guessed:

| window | side | decisions | no level | M1 window incomplete | market closed | examples | hit rate |
|---|---|---|---|---|---|---|---|
| 30m | up | 33233 | 394 | 2 | 10780 | 22057 | 30.9% |
| 30m | down | 33233 | 383 | 2 | 10806 | 22042 | 31.8% |
| 1h | up | 33233 | 394 | 4 | 11260 | 21575 | 40.3% |
| 1h | down | 33233 | 383 | 4 | 11289 | 21557 | 41.5% |
| 4h | up | 33233 | 394 | 16 | 14170 | 18653 | 60.6% |
| 4h | down | 33233 | 383 | 16 | 14193 | 18641 | 62.0% |

The only incomplete windows are the last decisions, whose windows run past the end of the M1 file. About a
third of the decisions fall in windows the market is closed for (more at 4 h, whose window more often
reaches the daily break).

## Method

- **Label.** The M1 candles that opened in [t, t + window). The upper level counts as hit when any high
  is at or above it, the lower level when any low is at or below it. A missing or still-forming minute
  excludes the example.
- **Distance.** x = |level − M15 close| / ATR14(M15) of the candle that closed at t. Bins:
  0, 0.25, 0.5, 0.75, 1, 1.5, 2, 3, ∞ (a bin holds lo ≤ x < hi).
- **Model.** Per window and bin, the Laplace-smoothed frequency (hits + 1) / (n + 2), with its count n.
- **Sides.** Pooled unless, in a bin where each side has at least 200 examples, the up and down hit
  rates differ by at least 4 standard errors, where the standard error is clustered by UTC day (overlapping
  windows make neighbouring examples alike, so counting them as independent would overstate the evidence).
  Every walk-forward fold makes the same choice on its own training set.
- **Walk-forward.** Expanding training set, UTC calendar-month test folds in time order. Purge = the
  window: the last training window ends before the test month starts. Climatology = the training set's
  base rate (one number per fold). Brier skill = 1 − Brier(model) / Brier(climatology).
- **For the record only** (the display rule does not read these; they are stored in the model file as
  `skill_interval` and `session_record`):
  - a 95% interval of the skill, from resampling whole UTC weeks of test rows (2000 draws, seed 0);
  - the same test rows split by the assumed hours, in New York time so that summer and winter fall alike:
    the first hour after the weekly open (the window starts within 60 minutes after Sunday 18:00 New York),
    the last hour before the weekly close (it ends within 60 minutes before Friday 17:00 New York) and the
    rest of the week;
  - the same rows by the New York hour the window starts in, and in three hour groups (`time_of_day_record`);
  - the rows inside the nearest bin (0–0.25 ATR) and the open-ended farthest bin (3+ ATR) by narrower
    distance ranges (`inside_bins_record`).
  Every slice gives the mean probability given beside the observed hit rate.

## Examples and probability per distance bin (final fit, all data)

Training examples n and the probability the panel shows for that bin (every bin passes the rule; the
smallest has 3,533 examples). The median distance in dollars is that of the 1 h examples in the bin (both
sides); the examples are now spread fairly evenly over the bins (9.5 to 16% of them in each). The panel's
number is the bin's average over every distance inside it and every hour of the day (see "By time of day"
and "Inside the nearest and the farthest bin"); its «Түүхэн жишээний тоо» is the whole bin's count:

| x = distance / ATR | median distance | 30m n | 30m prob. | 1h n | 1h prob. | 4h n | 4h prob. |
|---|---|---|---|---|---|---|---|
| 0-0.25 ATR | $1.01 | 5511 | 84.4% | 5367 | 89.0% | 4572 | 95.2% |
| 0.25-0.5 ATR | $3.05 | 6179 | 61.6% | 6005 | 73.3% | 5045 | 88.2% |
| 0.5-0.75 ATR | $5.11 | 5024 | 44.3% | 4888 | 58.5% | 4099 | 80.8% |
| 0.75-1 ATR | $7.26 | 4286 | 29.4% | 4195 | 45.2% | 3533 | 73.0% |
| 1-1.5 ATR | $10.35 | 7020 | 17.4% | 6870 | 31.2% | 5896 | 62.6% |
| 1.5-2 ATR | $14.63 | 4825 | 7.9% | 4743 | 18.3% | 4149 | 47.8% |
| 2-3 ATR | $20.55 | 5696 | 3.8% | 5590 | 9.7% | 5024 | 35.1% |
| 3+ ATR | $36.25 | 5558 | 1.1% | 5474 | 2.9% | 4976 | 14.8% |

Each count is the two sides together. Neighbouring decisions overlap (a 4 h window spans 16 M15 closes),
so these counts overstate the independent information.

## Skill per test month

| test month | 30m rows | 30m skill | 1h rows | 1h skill | 4h rows | 4h skill |
|---|---|---|---|---|---|---|
| 2026-02 | 3602 | 0.386 | 3525 | 0.352 | 3052 | 0.263 |
| 2026-03 | 3964 | 0.386 | 3878 | 0.369 | 3352 | 0.303 |
| 2026-04 | 3968 | 0.364 | 3880 | 0.351 | 3352 | 0.251 |
| 2026-05 | 3792 | 0.366 | 3708 | 0.347 | 3204 | 0.309 |
| 2026-06 | 3923 | 0.413 | 3839 | 0.378 | 3324 | 0.287 |
| 2026-07 | 4166 | 0.387 | 4074 | 0.353 | 3522 | 0.299 |
| 2026-08 | 3713 | 0.365 | 3632 | 0.335 | 3141 | 0.310 |
| 2026-09 | 3951 | 0.395 | 3863 | 0.355 | 3339 | 0.276 |
| 2026-10 | 3931 | 0.388 | 3844 | 0.377 | 3332 | 0.299 |
| 2026-11 | 2785 | 0.363 | 2723 | 0.372 | 2353 | 0.333 |

Every month beats the base rate in every window, and the months are steadier than under the earlier
rule. The 4 h window is the weakest (0.251 in April 2026).

## Reliability (walk-forward test rows: predicted vs observed)

Test rows are grouped by the probability the model gave them at the time. A well-calibrated model has
"observed" close to "mean predicted". Because there are only 8 bins, some ranges are empty.

30 minutes:

| predicted | mean predicted | observed | test rows |
|---|---|---|---|
| 0.0-0.1 | 3.7% | 4.2% | 14275 |
| 0.1-0.2 | 16.8% | 17.3% | 6033 |
| 0.2-0.3 | 29.5% | 29.4% | 2846 |
| 0.3-0.4 | 31.3% | 26.6% | 725 |
| 0.4-0.5 | 43.8% | 44.6% | 4214 |
| 0.5-0.6 | 59.5% | 62.6% | 546 |
| 0.6-0.7 | 61.1% | 62.0% | 4618 |
| 0.7-0.8 | 79.5% | 84.6% | 461 |
| 0.8-0.9 | 83.2% | 85.6% | 4077 |
| 0.9-1.0 | – | – | 0 |

1 hour:

| predicted | mean predicted | observed | test rows |
|---|---|---|---|
| 0.0-0.1 | 5.7% | 6.5% | 9942 |
| 0.1-0.2 | 17.5% | 18.5% | 4095 |
| 0.2-0.3 | 29.6% | 30.4% | 3668 |
| 0.3-0.4 | 30.5% | 32.7% | 2236 |
| 0.4-0.5 | 45.9% | 44.5% | 3492 |
| 0.5-0.6 | 58.0% | 59.1% | 4097 |
| 0.6-0.7 | – | – | 0 |
| 0.7-0.8 | 72.6% | 73.8% | 5016 |
| 0.8-0.9 | 87.5% | 89.9% | 4420 |
| 0.9-1.0 | – | – | 0 |

4 hours:

| predicted | mean predicted | observed | test rows |
|---|---|---|---|
| 0.0-0.1 | 7.4% | 19.6% | 306 |
| 0.1-0.2 | 14.0% | 15.2% | 4227 |
| 0.2-0.3 | – | – | 0 |
| 0.3-0.4 | 32.8% | 35.8% | 4457 |
| 0.4-0.5 | 46.7% | 48.3% | 3573 |
| 0.5-0.6 | – | – | 0 |
| 0.6-0.7 | 61.7% | 62.6% | 5057 |
| 0.7-0.8 | 74.7% | 75.6% | 4005 |
| 0.8-0.9 | 84.9% | 85.8% | 6587 |
| 0.9-1.0 | 94.8% | 95.5% | 3759 |

Calibration is good **when pooled over the whole day**: in most bins the hit rate was 1 to 3 points higher
than predicted (the model is biased slightly low; for a far target, too low a hit chance is not the safe
side). These tables cannot show more, because they group the rows by the probability given, which is the
bin's own number: the errors by hour of the day ("By time of day": up to about 12 to 15 points by hour,
about 20 in single bins) and by distance inside a bin ("Inside the nearest and the farthest bin") cancel
out in them. Two weak spots show even here: the 4 h rows predicted below 10% (306 rows: 7.4% predicted,
19.6% observed) are all the 3+ ATR bin in the February 2026 fold, when that bin had 443 training examples
(enough for the rule, so the panel would have shown 7%); and the 30 m rows predicted 70–80% (461 rows:
79.5% vs 84.6%).

## By time of day (for the record; not used by the display rule)

The model gives one number per distance bin for every hour of the day. ATR14 on M15 looks back only 3.5
hours and lags the intraday rhythm: its median was $5.6–5.9 at 18–20h New York ($4.13 in the hour after the
Sunday open), $6.97 at 08h and $9.31 at 12h, against $7.06 overall. So "1 ATR away" is a short real distance
when a busy period starts (the US morning, the first hours after the daily break) and a long one when it
fades (the US afternoon). Test rows by the New York hour the window starts in (summer and winter alike),
observed minus mean predicted, in points, with the number of the 10 monthly folds in which observed was
above predicted:

| window | 08–10 New York (US morning) | 12–17 New York (to the daily break) | 18–21 New York (after the daily break) | every other hour |
|---|---|---|---|---|
| 30m | +11.5 (n = 3,281; 10 of 10) | −7.3 (7,868; 0 of 10) | +7.2 (4,997; 10 of 10) | +0.4 (21,649; 6 of 10) |
| 1h | +13.1 (3,281; 10 of 10) | −8.9 (7,043; 0 of 10) | +9.9 (4,997; 10 of 10) | +0.3 (21,645; 5 of 10) |
| 4h | +8.3 (3,281; 10 of 10) | −11.9 (2,072; 0 of 10) | +10.5 (4,997; 10 of 10) | −0.5 (21,621; 5 of 10) |

The 18–21 group holds the hour after the Sunday open (343 rows); Monday to Thursday alone it is +5.0 / +7.4
/ +8.3 (3,979 rows; 10, 10 and 9 of 10 folds). Single hours reach +11.7 (30 m, 08h), +13.9 (1 h, 08h) and
+12.3 (4 h, 19h) on the high side and −11.3 (30 m, 16h), −11.7 (1 h, 16h) and −14.5 (4 h, 13h) on the low
side; in 11 of 23, 13 of 23 and 11 of 20 hours with rows the average error is 5 points or more, and these
hours hold 47%, 55% and 53% of the test rows. Per bin, 1 h window, predicted → observed:

| x (ATR) | 08–10 New York | 12–17 New York |
|---|---|---|
| 0.25–0.5 | 72.6% → 86.0% (n = 407) | 72.6% → 67.1% (1,119) |
| 0.75–1 | 46.0% → 64.4% (303) | 45.9% → 27.5% (756) |
| 1–1.5 | 29.9% → 49.7% (541) | 29.9% → 16.4% (1,163) |
| 1.5–2 | 17.4% → 34.9% (404) | 17.4% → 5.7% (743) |

The largest single-bin gaps (bins with at least 100 rows) are +19.7 / +19.8 / +22.5 points (30 m 08–10 at
0.5–0.75 ATR, 1 h 08–10 at 1–1.5 ATR, 4 h 18–21 at 2–3 ATR) and −14.7 / −18.4 / −22.8 points (30 m 12–17 at
0.75–1 ATR, 1 h 12–17 at 0.75–1 ATR, 4 h 12–17 at 1.5–2 ATR). The skill stays above 0 in every group (1 h:
0.29 / 0.36 / 0.25 / 0.39): the distance still ranks the levels at every hour, while the level of the
probabilities is off. These groups were drawn after looking at these rows (the same test months), so they
describe the record; they are no rule. The full hour table per window is in the generated record.

## Inside the nearest and the farthest bin (for the record)

The panel shows the bin's number for every level in it. Walk-forward test rows by narrower distance ranges,
predicted (the bin's number) → observed:

| x (ATR) | 30m | 1h | 4h |
|---|---|---|---|
| 0–0.05 | 82.8% → 96.4% (n = 864) | 87.4% → 97.5% (849) | 94.7% → 98.9% (726) |
| 0.2–0.25 | 82.8% → 74.3% (965) | 87.4% → 81.2% (942) | 94.8% → 90.8% (797) |
| 3–4 | 1.2% → 1.7% (2,503) | 2.9% → 4.4% (2,460) | 13.6% → 22.8% (2,203) |
| 5–7 | 1.2% → 0.3% (906) | 2.9% → 1.2% (899) | 13.6% → 7.5% (851) |
| 7–10 | 1.2% → 0.3% (301) | 3.0% → 0.3% (297) | 14.0% → 5.6% (269) |
| 10+ | 1.2% → 0.0% (111) | 3.0% → 0.9% (111) | 14.5% → 1.0% (100) |

So a level just beside the price is reached more often than its bin says, one near the bin's upper end less
often; a level 3–4 ATR away more often than the 3+ ATR number, and one 5 ATR or more away less often (in
every window; 4 h: 6.6% observed against 13.8% for all 1,220 such rows). The panel now adds a short note
under the percentage of a level 5 ATR or more away («маш хол түвшин: ийм зайд түүхэнд үүнээс ч цөөн удаа
хүрсэн»). The «Түүхэн жишээний тоо» beside it is the whole bin's count (4,976 for the 4 h 3+ ATR bin),
not the few hundred examples that far away.

## The hour after the weekly open, the hour before the weekly close, and the rest of the week (for the record; not used by the display rule)

| window | slice | test rows | mean predicted | observed (hit rate) | Brier | Brier clim. | skill |
|---|---|---|---|---|---|---|---|
| 30m | rest of the week | 37125 | 30.1% | 30.7% | 0.1310 | 0.2133 | 0.386 |
| 30m | first hour after the weekly open | 343 | 19.0% | 37.3% | 0.2093 | 0.2361 | 0.113 |
| 30m | last hour before the weekly close | 327 | 35.5% | 26.3% | 0.1402 | 0.1974 | 0.290 |
| 1h | rest of the week | 36295 | 39.4% | 40.3% | 0.1537 | 0.2410 | 0.362 |
| 1h | first hour after the weekly open | 343 | 25.3% | 47.8% | 0.2392 | 0.2519 | 0.050 |
| 1h | last hour before the weekly close | 328 | 45.1% | 33.2% | 0.1588 | 0.2295 | 0.308 |
| 4h | rest of the week | 31300 | 59.6% | 60.9% | 0.1678 | 0.2383 | 0.296 |
| 4h | first hour after the weekly open | 343 | 42.8% | 68.5% | 0.2407 | 0.2189 | −0.100 |
| 4h | last hour before the weekly close | 328 | 64.5% | 49.1% | 0.1778 | 0.2666 | 0.333 |

Read "mean predicted" against "observed" for calibration; the skill only says whether the distance still
ranks the levels against that slice's own base rate.

**The first hour after the weekly open** (Sunday 18:00 New York: 22:00 UTC in summer, 23:00 UTC in winter):
far levels were reached far more often than predicted, for example 3+ ATR (140 rows per window): 30 m 1.2%
predicted / 10.7% observed, 1 h 2.9% / 17.1%, 4 h 13.6% / 40.7%. It holds in both seasons: summer (272 rows)
skill 0.084 / 0.041 / −0.125, winter (71 rows) 0.217 / 0.086 / −0.005; winter 3+ ATR 1.0% / 11.5% at 30 m and
12.3% / 34.6% at 4 h (26 rows). A likely reason: right after the open the ATR still carries the quiet weekend
candles (median $4.13), so "3 ATR away" is only a few dollars away.

**The last hour before the weekly close is over-predicted**, not "fine" as an earlier version of this section
said: on average 9 to 15 points too high (above), and far more in single bins, predicted → observed:
30 m 0.75–1 ATR 29.7% → 12.5% (40 rows), 1–1.5 ATR 16.8% → 4.3% (46); 1 h 0.25–0.5 ATR 72.6% → 54.4% (57),
0.75–1 ATR 46.0% → 23.5% (34), 1–1.5 ATR 30.0% → 11.7% (60); 4 h 0.5–0.75 ATR 80.3% → 61.5% (39), 1.5–2 ATR
46.3% → 12.5% (24), 2–3 ATR 33.6% → 0% (38), 3+ ATR 13.6% → 0% (37). Its skill (0.29 / 0.31 / 0.33) stays
high only because the distance still ranks those levels and the slice's own base rate is just as far off
(hit rate 26–49% against the training base rates of about 31–61%); the earlier version read that skill as
calibration. The «0 of 32, 30 and 37 rows» at 3+ ATR is itself an over-prediction (at 13.6%, about 5 hits were
expected in the 37 4 h rows). It is the same effect as the US afternoon above (windows starting at 16h New
York, all weekdays together: −11.3 / −11.7 points at 30 m / 1 h), not something special to Fridays. Both week slices are about 1% of
the test rows each, so the window totals barely move.

Correction: an earlier version of this section used a fixed span, Friday 21:00 to Sunday 23:00 UTC. In
summer no market-open Friday window reaches 21:00 UTC, and in winter the Sunday open is 23:00 UTC itself, so
that span held only the summer Sunday open (272 rows) and the winter Friday close (61–64 rows); the winter
Sunday open fell into "rest of the week". It understated the problem at the Sunday open (4 h −0.024 instead of
−0.100) and wrongly said far levels were under-predicted before the Friday close.

## Up and down

All three windows are pooled: in no bin did the day-clustered z reach 4 (largest |z|: 30 m 3.36 at 1–1.5
ATR; 1 h 3.06 at 0.25–0.5 ATR, 71.3% up vs 75.4% down, and 3.03 at 1–1.5 ATR; 4 h 2.10). At 1–1.5 ATR the
down side was hit more often: 30 m 15.6% up vs 19.3% down, 1 h 28.7% vs 33.7%. The plain two-proportion z was 4.05 and 4.40 there, which split 30 m and 1 h in the
13:48 model (see "History"); clustered by whole weeks it is 3.99 and 3.40. No walk-forward fold split in
any window, so the walk-forward record above scored exactly the pooled model the panel shows. The panel
therefore shows one probability per distance for both sides.

## Which (window, bin) pairs pass the display rule

All 24 pairs (3 windows × 8 bins) pass: every bin has at least 3,533 training examples (≥ 200), and every
window's walk-forward skill is positive (0.382 / 0.359 / 0.292 ≥ 0). No pair is hidden by the rule today;
windows the market is closed for show no percentage at all. The rule is applied again on every retraining.

## Checks done for this model

- Full training run on the real history: 33,233 decisions, levels built in 22.4 s with 8 processes,
  about a minute in all. An earlier run with 4 processes gave an identical model apart from `trained_at`,
  and this run's bins, walk-forward metrics, examples, interval and week slices equal the 15:17 run's
  exactly (only `trained_at`, a mean probability per week slice and the two new record slices differ).
  An independent rebuild of the walk-forward rows gave the same skills (0.3821 / 0.3585 / 0.2923) and the
  same hour and bin numbers.
- Labels: 400 random examples re-labelled with the slow, simple `levelprob.hit` gave 0 mismatches.
- Market hours: 2,000 random examples, every one in a window `levelprob.window_open` calls open.
- No look-ahead: at 60 random decision times the levels were rebuilt from candles cut off at t. All 60
  matched the training run. The script also stops if any level has `known_at > t` or is on the wrong
  side of the price (it did not stop).
- The model file passes `levelprob.check_model` (version 2) and the server's own `analysis.parse_model`
  (source binance / XAUUSDT, M15 levels, k = 2, level rule, the assumed hours `hours` equal to
  `core.sessions.HOURS_LABEL`, lookback 1500). The server refuses the earlier files of the day (version 1,
  no level rule) and a model stored under other market hours.
- The listed walk-forward rows used for the week slices are exactly the scored rows (same count and
  the same Brier score to 1e-12; the run stops otherwise). Each test row falls in exactly one slice.
- Live set = training example: a test runs the server on a close, makes the set 5 s later with the price
  moved, and checks that its levels, price, ATR, window, market-hours test and settled hit / miss equal the
  trainer's own `decide` and `build_examples` for that close.
- M15 against M1 from the same exchange (an earlier check on the same files): of 33,331 complete M15
  candles, 104 have a lower high and 116 a higher low than their fifteen M1 candles (up to $4.79 and
  $8.20). Levels come from M15 and hits from M1, as on the live server, so a few short M1 spikes can count
  as hits that the M15 chart does not show.

## Caveats

1. **Assumed hours.** The market-hours rule uses the assumed hours above, not MOT Capital's calendar.
   Holidays and early closes are unknown; on such days windows are counted as open that the broker may
   have had closed.
2. **Chosen after seeing the results.** The level rule was adopted after the earlier rule's results on
   the same test months were seen. The live record is the first clean test of it, read only by the rule
   fixed in advance (Summary): 2,000 scored rows over 8 different weeks per window, and the lower end of the
   live skill's week-block 95% interval above 0 for a confirmation.
3. **Binance XAUUSDT perpetual, not the broker's XAUUSD.** Wicks and spikes differ from the broker's
   bid/ask chart. A hit here is "Binance traded at or beyond the level", not "the broker would have filled
   an order there".
4. **A past frequency is not a promise.** It is how often something happened between December 2025 and
   November 2026, measured out of sample. It is not a forecast of direction or a trading edge.
5. **One number per bin.** 13% of levels lie within 0.25 ATR (a dollar or so); a 90% on such a level says
   little. Inside a bin the hit rate still depends on the distance ("Inside the nearest and the farthest
   bin": 0–0.05 ATR 96% vs 0.2–0.25 ATR 74% at 30 m, both shown as 84%; 4 h 7–10 ATR 6% shown as 14%).
   The panel shows the distance in dollars next to every percentage, and a note for a level 5 ATR or more
   away.
6. **Time of day and the week's edges** (above): the number is averaged over all hours. By the New York
   hour the window starts in it is off by up to about 12 to 15 points on average (US morning and the
   hours after the daily break: too low; noon to the daily break: too high), in every test month. The
   hour after the Sunday open (far levels badly under-predicted, 4 h skill −0.10) and the hour before the
   Friday close (over-predicted by 9 to 15 points) are cases of it. The panel's notes say the number is a
   whole-day average.
7. **Overlap.** Consecutive decisions share most of their window, so the 37,000 test rows are far from
   37,000 independent cases. The week-block intervals allow for this; they stay well above 0.
8. **Live vs training.** The server now makes each set exactly as a training example: levels known at the
   M15 close, the close as the price (also for the distance and x), the window [close, close + window) and
   the market-hours test on that window; the feed's price when the set was made (at most 60 s after the
   close, normally about 5 s) is only shown beside it. Its first seconds may have traded already, as in
   training. Once the price has reached a target inside its window (a closed M1 candle there, or the feed's
   fresh price at or beyond it), that side is decided: the panel shows «Хүрсэн HH:MM» instead of the
   percentage, while the logged row stays as made at the close. A review measured on this history that
   about 23% of the targets shown were reached within the 15 minutes a set is on screen, and that their
   percentage stayed up for two thirds of that time. Before the earlier fix the live window started at the first whole minute after the computation; a
   review measured on this history that this would have made the model's Brier 3.2% / 1.7% / 1.0% worse
   (30 m / 1 h / 4 h) than against training labels (nearest bin at 30 m: 84.5% hit with training labels,
   82.1% with those), every other bin within 1 point, and that about 245 decisions per window (1.1%) open in
   training would have been market-closed live. What remains: the live levels come from the feed's own
   store, which keeps 1,500 M15 rows including the forming one, so from 1,499 closed candles (the same
   review found 7 of 31,833 decisions differing, in float noise only).
9. **Window length.** The server compares the model's lookback with the window it builds its levels from,
   min(1500, TRADEPILOT_HISTORY_CANDLES), and refuses another one. The trainer's `--lookback` defaults to
   1500 and never reads .env; with fewer history candles on the server, train with that number.
10. **One instrument, one year.** Nothing here was checked on another symbol, source or year. Retrain as
    data accumulate; the display rule is re-applied each time.

## For the owner to decide

- **The level rule itself** (untaken swings, market hours only, the assumed hours). It was put in by the
  review workflow after the earlier results were seen; keep it, or go back to the earlier rule (which
  needs a retraining and a code change). Either way, the live record from now on is the honest test.
- **The broker's real hours.** Reading XAUUSD's session hours from the MT5 symbol specification would
  replace the assumption (core/sessions.py) and needs a retraining.
- **Time of day** (found after seeing these results, so it should be decided openly). The probability is
  pooled over all hours, and its calibration depends on the New York hour ("By time of day"). Options:
  leave it as is (the panel now says it is a whole-day average); make the New York session a model input
  (bins × sessions, each cell with at least 200 examples), which needs a retraining and is then judged by
  the live record; or hide or mark percentages in the worst hours. The hour after the Sunday open (far
  levels badly under-predicted, in summer and winter) and the hour before the Friday close (over-predicted
  by 9 to 15 points on average, up to 34 in single bins) belong to this item, not to a separate one.
- **The bins.** Whether to split the nearest and the open-ended farthest bin (for example 0–0.1 / 0.1–0.25
  and 3–4 / 4–6 / 6+ ATR; every cell would still have hundreds of examples, 30 m at 7+ ATR 449). Needs a
  retraining; until then the panel adds a note to a level 5 ATR or more away.
- **The live record's reading rule** (fixed on 2026-12-07 before any live row: 2,000 scored rows over 8
  weeks per window; confirmed when the lower end of the live skill's 95% interval is above 0). It may be
  changed only before the live numbers are read.

## History (not current)

- **13:15 UTC model (version 1, earlier rule: every confirmed swing a level, all 24/7 windows).**
  65,864 / 65,860 / 65,836 examples (30 m / 1 h / 4 h); skill 0.280 / 0.259 / 0.191 (Brier 0.1582 vs
  0.2196, 0.1382 vs 0.1864, 0.0929 vs 0.1149); all 24 bins shown, pooled. 58% of levels lay within 0.25 ATR
  (median $0.46) and 87–88% had already been traded through after they became known; the 4 h, 3+ ATR bin
  showed 23.8%, which happened 12.4% of the time in market hours and 44.7% at weekends. These findings led
  to the current rule.
- **13:48 UTC model (version 1, the current rule, plain z side test).** The same examples and the same
  walk-forward record as today (skill 0.382 / 0.359 / 0.292), but 30 m and 1 h were split into up and down
  (16 per-side bins shown) because the plain two-proportion z reached 4.05 and 4.40 in the 1–1.5 ATR bin,
  while no walk-forward fold split. The panel would have shown per-side numbers that the record never
  scored. Replaced by the day-clustered test above.

## Reproduce

    .venv\Scripts\python.exe -m backend.scripts.train_levelprob --lookback 1500 --report docs/reports/2026-12-07-levelprob-research.md

It reads data/binance_XAUUSDT_M15_history.csv and data/binance_XAUUSDT_M1_history.csv (read only) and
writes data/levelprob_model.json and the full record. It sends nothing anywhere.
