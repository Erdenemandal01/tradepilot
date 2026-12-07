# Level-hit probabilities for the «Зах зээлийн шинжилгээ» panel (research record, not trading advice)

Written by backend/scripts/train_levelprob.py at 2026-12-07 16:19 UTC. Model file: data/levelprob_model.json (not in git). Model version 2, level rule `untaken-swings+open-market-windows/1`.

**Every number here rests on assumed hours**: assumed spot-gold hours (not MOT Capital's real calendar): closed Friday 17:00 to Sunday 18:00 New York and daily 17:00-18:00 New York, US daylight saving time by date arithmetic; holidays unknown. Only windows the market is open through under these hours are examples; a window that touches the weekend or the daily break is left out.

## Товч дүгнэлт
- 30m: түвшинд хүрэх магадлалыг 8 бүлэгт харуулна (walk-forward Brier skill 0.382).
- 1h: түвшинд хүрэх магадлалыг 8 бүлэгт харуулна (walk-forward Brier skill 0.359).
- 4h: түвшинд хүрэх магадлалыг 8 бүлэгт харуулна (walk-forward Brier skill 0.292).

## Data
- M15 candles: 33332 closed, 2025-12-11 08:00 UTC to 2026-11-23 13:00 UTC, holes 0 (0 candles).
- M1 candles: 499975 closed, 2025-12-11 08:05 UTC to 2026-11-23 13:00 UTC, holes 0 (0 minutes).
- Decision times (M15 closes with at least 100 candles without a hole behind them): 33233, 2025-12-12 09:00 UTC to 2026-11-23 13:00 UTC.
- Levels: core.structure.levels_at on M15 swings (k = 2) and zones from the last 1500 candles (the server's window), price = the M15 close at t: the nearest untaken confirmed swing or non-broken zone edge above and below the price. A swing that a closed candle reached after its confirmation is no level (structure.untaken).
- Examples: only windows spot gold is open through under the assumed hours above (levelprob.window_open); the others are counted under "market closed".
- Source: Binance XAUUSDT perpetual (not the broker's XAUUSD quote).

Examples per window and side. Every decision is counted once: decisions = no level + no ATR + M1 window incomplete + market closed + examples.

| window | side | decisions | no level | no ATR | M1 window incomplete | market closed | examples | hit rate |
|---|---|---|---|---|---|---|---|---|
| 30m | up | 33233 | 394 | 0 | 2 | 10780 | 22057 | 30.9% |
| 30m | down | 33233 | 383 | 0 | 2 | 10806 | 22042 | 31.8% |
| 1h | up | 33233 | 394 | 0 | 4 | 11260 | 21575 | 40.3% |
| 1h | down | 33233 | 383 | 0 | 4 | 11289 | 21557 | 41.5% |
| 4h | up | 33233 | 394 | 0 | 16 | 14170 | 18653 | 60.6% |
| 4h | down | 33233 | 383 | 0 | 16 | 14193 | 18641 | 62.0% |

## Method and the display rule (frozen before any test result)
- Label: an M1 candle that opened in [t, t + window) traded at or beyond the level (high >= upper, low <= lower). The upper and the lower level are judged apart; both or neither can be reached.
- Model: per window and distance bin (x = distance / ATR14(M15)), (hits + 1) / (n + 2). Sides are pooled unless, in a bin where each side has at least 200 examples, the two hit rates differ by at least 4.0 standard errors clustered by UTC day (|z| >= 4.0; neighbouring examples share most of their window, so a plain two-proportion z, shown as "z naive", overstates the evidence). Every walk-forward fold makes the same choice on its own training set.
- Walk-forward: expanding training set, monthly test folds from 45 days after the first decision, purge gap of at least the window between the training set's last window and the test month.
- Shown only when the bin has at least 200 training examples AND the window's walk-forward Brier skill is at least 0.0; otherwise «Магадлал тооцоход өгөгдөл хүрэлцээгүй».
- History of the rule: the untaken-swing levels and the market-hours population (this level rule) were chosen on 2026-12-07 after the walk-forward results of the earlier rule (every swing a level, all 24/7 windows) on the same test months had been seen. The skill below is therefore not a pre-registered out-of-sample estimate for this rule; the live record (data/level_predictions.db) is its first clean out-of-sample test. It settles each set on the same minutes as a training example ([t, t + window), t = the M15 close, price = that close) and is read only by the rule fixed before any live row existed: per window settled rows with a shown probability in at least 8 different UTC weeks and at least 2000 such rows; it confirms the model in that window only when the lower end of the live skill's 95% interval (skill against this model's base rate, whole weeks resampled) is above 0. No conclusion before.
- Caveat: consecutive decisions overlap (a 4 h window spans 16 M15 closes), so examples are not independent and the counts overstate how much information there is. A past record is not a promise.
- For the record only (the display rule never reads them): the skill's 95% interval from resampling whole UTC weeks of test rows (2000 draws, seed 0), and the test rows split by the assumed hours, in New York time (summer and winter alike): the first hour after the weekly open (the window starts within 60 minutes after Sunday 18:00 New York), the last hour before the weekly close (it ends within 60 minutes before Friday 17:00 New York) and the rest of the week; by the New York hour the window starts in and in hour groups; and inside the nearest and the farthest bin. Each slice shows the mean probability given beside the observed hit rate: a skill above 0 says the distance still ranks the levels, not that the probabilities are right (calibrated) there.
- The model is one number per distance bin, pooled over every hour of the day and over every distance inside the bin; the tables below show how far that average is from the hit rate by hour and inside a bin.

## Window 30m
- Sides: pooled (walk-forward folds that split: 0 of 10). Training examples: 44099, base rate 31.4%. Bins shown: 8.
- Walk-forward: 10 folds, 37795 test examples, purge 1800 s.
- Brier model 0.1318, climatology 0.2133, skill 0.3821; folds with skill >= 0.0: 10 of 10.
- Only test rows whose bin had >= 200 training examples: 37795 rows, skill 0.3821 (for the record; the rule uses the window's skill).
- Skill 95% interval (whole UTC weeks resampled, 44 weeks): 0.3731 to 0.3911.
- Rest of the week: 37125 test rows, mean predicted 30.1%, observed 30.7% (+0.6 points); Brier 0.1310, climatology 0.2133, skill 0.3856.
- First hour after the weekly open (window starts by Sunday 19:00 New York): 343 test rows, mean predicted 19.0%, observed 37.3% (+18.4 points); Brier 0.2093, climatology 0.2361, skill 0.1132.
- Last hour before the weekly close (window ends after Friday 16:00 New York): 327 test rows, mean predicted 35.5%, observed 26.3% (-9.2 points); Brier 0.1402, climatology 0.1974, skill 0.2898.

| fold | sides | train | test | base rate (train) | Brier | Brier clim. | skill |
|---|---|---|---|---|---|---|---|
| 2026-02 | pooled | 6304 | 3602 | 34.9% | 0.1335 | 0.2176 | 0.3865 |
| 2026-03 | pooled | 9906 | 3964 | 33.7% | 0.1312 | 0.2135 | 0.3857 |
| 2026-04 | pooled | 13866 | 3968 | 32.9% | 0.1342 | 0.2108 | 0.3635 |
| 2026-05 | pooled | 17834 | 3792 | 32.2% | 0.1381 | 0.2178 | 0.3659 |
| 2026-06 | pooled | 21626 | 3923 | 32.2% | 0.1263 | 0.2153 | 0.4132 |
| 2026-07 | pooled | 25549 | 4166 | 32.1% | 0.1296 | 0.2114 | 0.3871 |
| 2026-08 | pooled | 29719 | 3713 | 31.8% | 0.1354 | 0.2133 | 0.3652 |
| 2026-09 | pooled | 33428 | 3951 | 31.7% | 0.1264 | 0.2091 | 0.3954 |
| 2026-10 | pooled | 37379 | 3931 | 31.5% | 0.1332 | 0.2175 | 0.3877 |
| 2026-11 | pooled | 41314 | 2785 | 31.5% | 0.1308 | 0.2055 | 0.3635 |

Bins (pooled):

| x (ATR) | n | hits | probability | shown |
|---|---|---|---|---|
| 0-0.25 ATR | 5511 | 4652 | 84.4% | yes |
| 0.25-0.5 ATR | 6179 | 3808 | 61.6% | yes |
| 0.5-0.75 ATR | 5024 | 2225 | 44.3% | yes |
| 0.75-1 ATR | 4286 | 1260 | 29.4% | yes |
| 1-1.5 ATR | 7020 | 1223 | 17.4% | yes |
| 1.5-2 ATR | 4825 | 382 | 7.9% | yes |
| 2-3 ATR | 5696 | 217 | 3.8% | yes |
| 3+ ATR | 5558 | 61 | 1.1% | yes |

Reliability (walk-forward test rows):

| predicted | mean predicted | observed | count |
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
| 0.9-1.0 | n/a | n/a | 0 |

Rest of the week vs the hour after the weekly open and the hour before the weekly close, per bin (walk-forward test rows; predicted = mean probability given):

| x (ATR) | rest n | predicted | observed | open n | predicted | observed | close n | predicted | observed |
|---|---|---|---|---|---|---|---|---|---|
| 0-0.25 ATR | 4458 | 82.8% | 85.6% | 31 | 83.0% | 80.6% | 49 | 83.2% | 73.5% |
| 0.25-0.5 ATR | 5084 | 61.0% | 62.2% | 25 | 61.1% | 80.0% | 55 | 61.1% | 41.8% |
| 0.5-0.75 ATR | 4150 | 43.8% | 44.5% | 22 | 43.8% | 68.2% | 42 | 43.7% | 42.9% |
| 0.75-1 ATR | 3519 | 29.9% | 28.9% | 12 | 29.7% | 75.0% | 40 | 29.7% | 12.5% |
| 1-1.5 ATR | 5957 | 16.8% | 17.2% | 30 | 16.9% | 53.3% | 46 | 16.8% | 4.3% |
| 1.5-2 ATR | 4099 | 7.4% | 7.9% | 35 | 7.2% | 45.7% | 29 | 7.5% | 6.9% |
| 2-3 ATR | 4974 | 3.3% | 3.7% | 48 | 3.3% | 25.0% | 34 | 3.2% | 0.0% |
| 3+ ATR | 4884 | 1.2% | 0.9% | 140 | 1.2% | 10.7% | 32 | 1.1% | 0.0% |

By the New York hour the window starts in (walk-forward test rows; the model gives one number per distance bin for every hour):

| hour (New York) | test rows | mean predicted | observed | observed − predicted (points) | folds observed above |
|---|---|---|---|---|---|
| 00:00 | 1676 | 32.1% | 29.9% | -2.2 | 3 of 10 |
| 01:00 | 1675 | 30.2% | 34.7% | +4.5 | 8 of 10 |
| 02:00 | 1661 | 27.0% | 26.5% | -0.5 | 5 of 10 |
| 03:00 | 1668 | 29.9% | 29.2% | -0.7 | 3 of 10 |
| 04:00 | 1671 | 31.4% | 32.1% | +0.8 | 8 of 10 |
| 05:00 | 1674 | 32.8% | 31.3% | -1.5 | 3 of 10 |
| 06:00 | 1677 | 34.3% | 33.4% | -0.9 | 4 of 10 |
| 07:00 | 1663 | 31.5% | 34.6% | +3.1 | 9 of 10 |
| 08:00 | 1644 | 29.0% | 40.7% | +11.7 | 10 of 10 |
| 09:00 | 1637 | 27.1% | 38.5% | +11.4 | 10 of 10 |
| 10:00 | 1646 | 25.9% | 29.3% | +3.4 | 8 of 10 |
| 11:00 | 1649 | 28.1% | 26.6% | -1.5 | 1 of 10 |
| 12:00 | 1657 | 31.6% | 25.5% | -6.1 | 0 of 10 |
| 13:00 | 1665 | 33.9% | 27.7% | -6.1 | 1 of 10 |
| 14:00 | 1662 | 33.5% | 27.1% | -6.4 | 0 of 10 |
| 15:00 | 1647 | 34.4% | 26.9% | -7.5 | 0 of 10 |
| 16:00 | 1237 | 34.6% | 23.3% | -11.3 | 0 of 10 |
| 18:00 | 1677 | 32.2% | 37.2% | +5.0 | 8 of 10 |
| 19:00 | 1669 | 29.5% | 34.9% | +5.4 | 9 of 10 |
| 20:00 | 1651 | 25.8% | 37.1% | +11.3 | 10 of 10 |
| 21:00 | 1652 | 22.8% | 30.2% | +7.4 | 9 of 10 |
| 22:00 | 1660 | 25.0% | 24.6% | -0.5 | 6 of 10 |
| 23:00 | 1677 | 30.1% | 24.4% | -5.6 | 0 of 10 |

- 08:00-10:00 New York (the US morning): 3281 test rows, mean predicted 28.1%, observed 39.6% (+11.5 points, observed above predicted in 10 of 10 folds); Brier 0.1649, climatology 0.2440, skill 0.3244.
- 12:00-17:00 New York (the US afternoon, up to the daily break): 7868 test rows, mean predicted 33.5%, observed 26.3% (-7.3 points, observed above predicted in 0 of 10 folds); Brier 0.1250, climatology 0.1975, skill 0.3668.
- 18:00-21:00 New York (the first hours after the daily break): 4997 test rows, mean predicted 29.2%, observed 36.4% (+7.2 points, observed above predicted in 10 of 10 folds); Brier 0.1599, climatology 0.2334, skill 0.3147.
- Every other hour: 21649 test rows, mean predicted 29.3%, observed 29.8% (+0.4 points, observed above predicted in 6 of 10 folds); Brier 0.1228, climatology 0.2098, skill 0.4148.

Per bin by hour group (predicted = mean probability given):

| x (ATR) | ny_08_10 n | predicted | observed | ny_12_17 n | predicted | observed | ny_18_21 n | predicted | observed | other_hours n | predicted | observed |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 0-0.25 ATR | 383 | 82.7% | 90.1% | 1029 | 82.9% | 80.1% | 587 | 82.9% | 87.9% | 2539 | 82.8% | 86.4% |
| 0.25-0.5 ATR | 407 | 60.9% | 76.9% | 1267 | 61.0% | 52.6% | 628 | 61.0% | 64.3% | 2862 | 61.0% | 63.6% |
| 0.5-0.75 ATR | 282 | 43.7% | 63.5% | 1030 | 43.8% | 31.9% | 588 | 43.8% | 58.3% | 2314 | 43.8% | 44.4% |
| 0.75-1 ATR | 303 | 30.0% | 48.8% | 835 | 29.9% | 15.2% | 461 | 29.9% | 37.1% | 1972 | 29.9% | 29.7% |
| 1-1.5 ATR | 541 | 16.8% | 32.5% | 1288 | 16.8% | 7.0% | 733 | 16.8% | 27.8% | 3471 | 16.8% | 16.5% |
| 1.5-2 ATR | 404 | 7.3% | 19.6% | 811 | 7.3% | 2.2% | 547 | 7.3% | 14.3% | 2401 | 7.4% | 6.9% |
| 2-3 ATR | 503 | 3.3% | 8.9% | 868 | 3.3% | 1.3% | 634 | 3.3% | 10.4% | 3051 | 3.3% | 2.4% |
| 3+ ATR | 458 | 1.2% | 3.3% | 740 | 1.2% | 0.3% | 819 | 1.2% | 4.5% | 3039 | 1.2% | 0.1% |

Inside the nearest and the farthest bin (walk-forward test rows; the panel shows the bin's number for all):

| x (ATR) | test rows | mean predicted | observed |
|---|---|---|---|
| 0-0.05 | 864 | 82.8% | 96.4% |
| 0.05-0.1 | 900 | 82.8% | 90.7% |
| 0.1-0.15 | 883 | 82.9% | 86.2% |
| 0.15-0.2 | 926 | 82.9% | 81.1% |
| 0.2-0.25 | 965 | 82.8% | 74.3% |
| 3-4 | 2503 | 1.2% | 1.7% |
| 4-5 | 1235 | 1.2% | 1.0% |
| 5-7 | 906 | 1.2% | 0.3% |
| 7-10 | 301 | 1.2% | 0.3% |
| 10+ | 111 | 1.2% | 0.0% |

Side test (hit rate up / down; z clustered by UTC day decides, z naive for comparison):

| x (ATR) | n up | n down | up | down | z | z naive | days |
|---|---|---|---|---|---|---|---|
| 0-0.25 ATR | 2765 | 2746 | 83.8% | 85.0% | -1.23 | -1.26 | 274 |
| 0.25-0.5 ATR | 3136 | 3043 | 59.8% | 63.6% | -2.58 | -3.07 | 274 |
| 0.5-0.75 ATR | 2564 | 2460 | 44.2% | 44.3% | -0.08 | -0.09 | 274 |
| 0.75-1 ATR | 2110 | 2176 | 28.4% | 30.3% | -1.24 | -1.36 | 268 |
| 1-1.5 ATR | 3578 | 3442 | 15.6% | 19.3% | -3.36 | -4.05 | 280 |
| 1.5-2 ATR | 2472 | 2353 | 7.8% | 8.1% | -0.37 | -0.40 | 285 |
| 2-3 ATR | 2871 | 2825 | 3.7% | 4.0% | -0.58 | -0.61 | 288 |
| 3+ ATR | 2561 | 2997 | 1.2% | 1.0% | 0.42 | 0.49 | 286 |

## Window 1h
- Sides: pooled (walk-forward folds that split: 0 of 10). Training examples: 43132, base rate 40.9%. Bins shown: 8.
- Walk-forward: 10 folds, 36966 test examples, purge 3600 s.
- Brier model 0.1546, climatology 0.2410, skill 0.3585; folds with skill >= 0.0: 10 of 10.
- Only test rows whose bin had >= 200 training examples: 36966 rows, skill 0.3585 (for the record; the rule uses the window's skill).
- Skill 95% interval (whole UTC weeks resampled, 44 weeks): 0.3480 to 0.3683.
- Rest of the week: 36295 test rows, mean predicted 39.4%, observed 40.3% (+0.9 points); Brier 0.1537, climatology 0.2410, skill 0.3620.
- First hour after the weekly open (window starts by Sunday 19:00 New York): 343 test rows, mean predicted 25.3%, observed 47.8% (+22.5 points); Brier 0.2392, climatology 0.2519, skill 0.0503.
- Last hour before the weekly close (window ends after Friday 16:00 New York): 328 test rows, mean predicted 45.1%, observed 33.2% (-11.9 points); Brier 0.1588, climatology 0.2295, skill 0.3077.

| fold | sides | train | test | base rate (train) | Brier | Brier clim. | skill |
|---|---|---|---|---|---|---|---|
| 2026-02 | pooled | 6166 | 3525 | 44.5% | 0.1583 | 0.2441 | 0.3516 |
| 2026-03 | pooled | 9691 | 3878 | 43.5% | 0.1519 | 0.2407 | 0.3690 |
| 2026-04 | pooled | 13561 | 3880 | 42.4% | 0.1559 | 0.2401 | 0.3506 |
| 2026-05 | pooled | 17441 | 3708 | 41.8% | 0.1596 | 0.2443 | 0.3466 |
| 2026-06 | pooled | 21149 | 3839 | 41.9% | 0.1504 | 0.2418 | 0.3781 |
| 2026-07 | pooled | 24988 | 4074 | 41.7% | 0.1550 | 0.2395 | 0.3528 |
| 2026-08 | pooled | 29070 | 3632 | 41.4% | 0.1602 | 0.2408 | 0.3347 |
| 2026-09 | pooled | 32694 | 3863 | 41.3% | 0.1543 | 0.2393 | 0.3551 |
| 2026-10 | pooled | 36557 | 3844 | 41.1% | 0.1513 | 0.2428 | 0.3767 |
| 2026-11 | pooled | 40409 | 2723 | 41.2% | 0.1475 | 0.2350 | 0.3723 |

Bins (pooled):

| x (ATR) | n | hits | probability | shown |
|---|---|---|---|---|
| 0-0.25 ATR | 5367 | 4775 | 89.0% | yes |
| 0.25-0.5 ATR | 6005 | 4404 | 73.3% | yes |
| 0.5-0.75 ATR | 4888 | 2862 | 58.5% | yes |
| 0.75-1 ATR | 4195 | 1894 | 45.2% | yes |
| 1-1.5 ATR | 6870 | 2141 | 31.2% | yes |
| 1.5-2 ATR | 4743 | 866 | 18.3% | yes |
| 2-3 ATR | 5590 | 544 | 9.7% | yes |
| 3+ ATR | 5474 | 159 | 2.9% | yes |

Reliability (walk-forward test rows):

| predicted | mean predicted | observed | count |
|---|---|---|---|
| 0.0-0.1 | 5.7% | 6.5% | 9942 |
| 0.1-0.2 | 17.5% | 18.5% | 4095 |
| 0.2-0.3 | 29.6% | 30.4% | 3668 |
| 0.3-0.4 | 30.5% | 32.7% | 2236 |
| 0.4-0.5 | 45.9% | 44.5% | 3492 |
| 0.5-0.6 | 58.0% | 59.1% | 4097 |
| 0.6-0.7 | n/a | n/a | 0 |
| 0.7-0.8 | 72.6% | 73.8% | 5016 |
| 0.8-0.9 | 87.5% | 89.9% | 4420 |
| 0.9-1.0 | n/a | n/a | 0 |

Rest of the week vs the hour after the weekly open and the hour before the weekly close, per bin (walk-forward test rows; predicted = mean probability given):

| x (ATR) | rest n | predicted | observed | open n | predicted | observed | close n | predicted | observed |
|---|---|---|---|---|---|---|---|---|---|
| 0-0.25 ATR | 4348 | 87.5% | 89.9% | 31 | 87.6% | 93.5% | 41 | 88.0% | 90.2% |
| 0.25-0.5 ATR | 4934 | 72.6% | 74.0% | 25 | 72.7% | 80.0% | 57 | 72.6% | 54.4% |
| 0.5-0.75 ATR | 4025 | 58.0% | 59.2% | 22 | 58.0% | 77.3% | 50 | 57.9% | 46.0% |
| 0.75-1 ATR | 3446 | 45.9% | 44.5% | 12 | 45.6% | 91.7% | 34 | 46.0% | 23.5% |
| 1-1.5 ATR | 5814 | 29.9% | 31.4% | 30 | 30.0% | 56.7% | 60 | 30.0% | 11.7% |
| 1.5-2 ATR | 4033 | 17.5% | 18.2% | 35 | 17.2% | 68.6% | 27 | 17.6% | 7.4% |
| 2-3 ATR | 4883 | 8.6% | 9.7% | 48 | 8.5% | 45.8% | 29 | 8.1% | 3.4% |
| 3+ ATR | 4812 | 2.9% | 2.6% | 140 | 2.9% | 17.1% | 30 | 2.9% | 0.0% |

By the New York hour the window starts in (walk-forward test rows; the model gives one number per distance bin for every hour):

| hour (New York) | test rows | mean predicted | observed | observed − predicted (points) | folds observed above |
|---|---|---|---|---|---|
| 00:00 | 1676 | 41.7% | 40.7% | -1.0 | 6 of 10 |
| 01:00 | 1675 | 39.7% | 43.4% | +3.7 | 7 of 10 |
| 02:00 | 1661 | 36.1% | 35.1% | -1.0 | 4 of 10 |
| 03:00 | 1668 | 39.1% | 39.7% | +0.6 | 6 of 10 |
| 04:00 | 1671 | 40.8% | 39.9% | -0.9 | 5 of 10 |
| 05:00 | 1674 | 42.4% | 40.6% | -1.8 | 3 of 10 |
| 06:00 | 1677 | 44.1% | 45.2% | +1.1 | 6 of 10 |
| 07:00 | 1659 | 41.5% | 47.1% | +5.7 | 10 of 10 |
| 08:00 | 1644 | 38.4% | 52.3% | +13.9 | 10 of 10 |
| 09:00 | 1637 | 36.1% | 48.4% | +12.3 | 10 of 10 |
| 10:00 | 1646 | 34.5% | 38.4% | +3.9 | 9 of 10 |
| 11:00 | 1649 | 37.4% | 33.7% | -3.7 | 1 of 10 |
| 12:00 | 1657 | 41.2% | 34.2% | -7.0 | 0 of 10 |
| 13:00 | 1665 | 44.1% | 35.5% | -8.6 | 0 of 10 |
| 14:00 | 1662 | 43.6% | 35.4% | -8.2 | 0 of 10 |
| 15:00 | 1647 | 44.4% | 33.2% | -11.2 | 0 of 10 |
| 16:00 | 412 | 42.8% | 31.1% | -11.7 | 0 of 10 |
| 18:00 | 1677 | 41.8% | 47.9% | +6.2 | 8 of 10 |
| 19:00 | 1669 | 38.7% | 48.7% | +9.9 | 10 of 10 |
| 20:00 | 1651 | 34.5% | 48.2% | +13.7 | 10 of 10 |
| 21:00 | 1652 | 31.1% | 36.3% | +5.1 | 8 of 10 |
| 22:00 | 1660 | 33.8% | 32.2% | -1.6 | 4 of 10 |
| 23:00 | 1677 | 39.3% | 33.2% | -6.1 | 2 of 10 |

- 08:00-10:00 New York (the US morning): 3281 test rows, mean predicted 37.2%, observed 50.3% (+13.1 points, observed above predicted in 10 of 10 folds); Brier 0.1819, climatology 0.2565, skill 0.2907.
- 12:00-17:00 New York (the US afternoon, up to the daily break): 7043 test rows, mean predicted 43.3%, observed 34.4% (-8.9 points, observed above predicted in 0 of 10 folds); Brier 0.1478, climatology 0.2315, skill 0.3615.
- 18:00-21:00 New York (the first hours after the daily break): 4997 test rows, mean predicted 38.3%, observed 48.3% (+9.9 points, observed above predicted in 10 of 10 folds); Brier 0.1898, climatology 0.2539, skill 0.2523.
- Every other hour: 21645 test rows, mean predicted 38.6%, observed 38.9% (+0.3 points, observed above predicted in 5 of 10 folds); Brier 0.1445, climatology 0.2387, skill 0.3947.

Per bin by hour group (predicted = mean probability given):

| x (ATR) | ny_08_10 n | predicted | observed | ny_12_17 n | predicted | observed | ny_18_21 n | predicted | observed | other_hours n | predicted | observed |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 0-0.25 ATR | 383 | 87.4% | 93.5% | 911 | 87.5% | 85.5% | 587 | 87.5% | 91.7% | 2539 | 87.5% | 90.5% |
| 0.25-0.5 ATR | 407 | 72.6% | 86.0% | 1119 | 72.6% | 67.1% | 628 | 72.7% | 75.6% | 2862 | 72.6% | 74.2% |
| 0.5-0.75 ATR | 282 | 58.0% | 74.1% | 913 | 58.1% | 46.3% | 588 | 58.1% | 70.6% | 2314 | 58.0% | 59.5% |
| 0.75-1 ATR | 303 | 46.0% | 64.4% | 756 | 45.9% | 27.5% | 461 | 45.8% | 52.9% | 1972 | 45.9% | 45.9% |
| 1-1.5 ATR | 541 | 29.9% | 49.7% | 1163 | 29.9% | 16.4% | 733 | 30.0% | 45.3% | 3467 | 29.9% | 30.5% |
| 1.5-2 ATR | 404 | 17.4% | 34.9% | 743 | 17.4% | 5.7% | 547 | 17.4% | 32.0% | 2401 | 17.5% | 16.7% |
| 2-3 ATR | 503 | 8.6% | 20.3% | 772 | 8.6% | 3.0% | 634 | 8.5% | 23.8% | 3051 | 8.6% | 7.2% |
| 3+ ATR | 458 | 2.9% | 5.9% | 666 | 2.9% | 0.8% | 819 | 2.9% | 10.0% | 3039 | 2.9% | 1.2% |

Inside the nearest and the farthest bin (walk-forward test rows; the panel shows the bin's number for all):

| x (ATR) | test rows | mean predicted | observed |
|---|---|---|---|
| 0-0.05 | 849 | 87.4% | 97.5% |
| 0.05-0.1 | 878 | 87.4% | 93.7% |
| 0.1-0.15 | 848 | 87.5% | 91.0% |
| 0.15-0.2 | 903 | 87.6% | 87.0% |
| 0.2-0.25 | 942 | 87.4% | 81.2% |
| 3-4 | 2460 | 2.9% | 4.4% |
| 4-5 | 1215 | 2.9% | 2.4% |
| 5-7 | 899 | 2.9% | 1.2% |
| 7-10 | 297 | 3.0% | 0.3% |
| 10+ | 111 | 3.0% | 0.9% |

Side test (hit rate up / down; z clustered by UTC day decides, z naive for comparison):

| x (ATR) | n up | n down | up | down | z | z naive | days |
|---|---|---|---|---|---|---|---|
| 0-0.25 ATR | 2688 | 2679 | 88.4% | 89.6% | -1.41 | -1.44 | 274 |
| 0.25-0.5 ATR | 3059 | 2946 | 71.3% | 75.4% | -3.06 | -3.59 | 274 |
| 0.5-0.75 ATR | 2501 | 2387 | 57.8% | 59.3% | -0.87 | -1.07 | 274 |
| 0.75-1 ATR | 2064 | 2131 | 44.2% | 46.0% | -0.92 | -1.17 | 268 |
| 1-1.5 ATR | 3496 | 3374 | 28.7% | 33.7% | -3.03 | -4.40 | 280 |
| 1.5-2 ATR | 2432 | 2311 | 17.8% | 18.7% | -0.68 | -0.83 | 285 |
| 2-3 ATR | 2807 | 2783 | 9.4% | 10.1% | -0.70 | -0.92 | 288 |
| 3+ ATR | 2528 | 2946 | 3.1% | 2.7% | 0.62 | 0.90 | 286 |

## Window 4h
- Sides: pooled (walk-forward folds that split: 0 of 10). Training examples: 37294, base rate 61.3%. Bins shown: 8.
- Walk-forward: 10 folds, 31971 test examples, purge 14400 s.
- Brier model 0.1687, climatology 0.2384, skill 0.2923; folds with skill >= 0.0: 10 of 10.
- Only test rows whose bin had >= 200 training examples: 31971 rows, skill 0.2923 (for the record; the rule uses the window's skill).
- Skill 95% interval (whole UTC weeks resampled, 44 weeks): 0.2751 to 0.3073.
- Rest of the week: 31300 test rows, mean predicted 59.6%, observed 60.9% (+1.3 points); Brier 0.1678, climatology 0.2383, skill 0.2958.
- First hour after the weekly open (window starts by Sunday 19:00 New York): 343 test rows, mean predicted 42.8%, observed 68.5% (+25.7 points); Brier 0.2407, climatology 0.2189, skill -0.0997.
- Last hour before the weekly close (window ends after Friday 16:00 New York): 328 test rows, mean predicted 64.5%, observed 49.1% (-15.4 points); Brier 0.1778, climatology 0.2666, skill 0.3331.

| fold | sides | train | test | base rate (train) | Brier | Brier clim. | skill |
|---|---|---|---|---|---|---|---|
| 2026-02 | pooled | 5323 | 3052 | 63.9% | 0.1718 | 0.2333 | 0.2634 |
| 2026-03 | pooled | 8375 | 3352 | 63.6% | 0.1670 | 0.2398 | 0.3033 |
| 2026-04 | pooled | 11711 | 3352 | 62.7% | 0.1776 | 0.2371 | 0.2512 |
| 2026-05 | pooled | 15063 | 3204 | 62.4% | 0.1628 | 0.2357 | 0.3094 |
| 2026-06 | pooled | 18267 | 3324 | 62.3% | 0.1705 | 0.2389 | 0.2866 |
| 2026-07 | pooled | 21591 | 3522 | 62.1% | 0.1679 | 0.2397 | 0.2993 |
| 2026-08 | pooled | 25129 | 3141 | 61.8% | 0.1666 | 0.2414 | 0.3098 |
| 2026-09 | pooled | 28254 | 3339 | 61.6% | 0.1700 | 0.2349 | 0.2764 |
| 2026-10 | pooled | 31593 | 3332 | 61.6% | 0.1643 | 0.2343 | 0.2989 |
| 2026-11 | pooled | 34941 | 2353 | 61.7% | 0.1683 | 0.2525 | 0.3332 |

Bins (pooled):

| x (ATR) | n | hits | probability | shown |
|---|---|---|---|---|
| 0-0.25 ATR | 4572 | 4355 | 95.2% | yes |
| 0.25-0.5 ATR | 5045 | 4451 | 88.2% | yes |
| 0.5-0.75 ATR | 4099 | 3311 | 80.8% | yes |
| 0.75-1 ATR | 3533 | 2579 | 73.0% | yes |
| 1-1.5 ATR | 5896 | 3689 | 62.6% | yes |
| 1.5-2 ATR | 4149 | 1982 | 47.8% | yes |
| 2-3 ATR | 5024 | 1764 | 35.1% | yes |
| 3+ ATR | 4976 | 735 | 14.8% | yes |

Reliability (walk-forward test rows):

| predicted | mean predicted | observed | count |
|---|---|---|---|
| 0.0-0.1 | 7.4% | 19.6% | 306 |
| 0.1-0.2 | 14.0% | 15.2% | 4227 |
| 0.2-0.3 | n/a | n/a | 0 |
| 0.3-0.4 | 32.8% | 35.8% | 4457 |
| 0.4-0.5 | 46.7% | 48.3% | 3573 |
| 0.5-0.6 | n/a | n/a | 0 |
| 0.6-0.7 | 61.7% | 62.6% | 5057 |
| 0.7-0.8 | 74.7% | 75.6% | 4005 |
| 0.8-0.9 | 84.9% | 85.8% | 6587 |
| 0.9-1.0 | 94.8% | 95.5% | 3759 |

Rest of the week vs the hour after the weekly open and the hour before the weekly close, per bin (walk-forward test rows; predicted = mean probability given):

| x (ATR) | rest n | predicted | observed | open n | predicted | observed | close n | predicted | observed |
|---|---|---|---|---|---|---|---|---|---|
| 0-0.25 ATR | 3686 | 94.8% | 95.6% | 31 | 94.8% | 96.8% | 42 | 94.7% | 88.1% |
| 0.25-0.5 ATR | 4137 | 87.2% | 88.7% | 25 | 87.3% | 96.0% | 61 | 87.3% | 82.0% |
| 0.5-0.75 ATR | 3374 | 80.1% | 81.6% | 22 | 80.1% | 95.5% | 39 | 80.3% | 61.5% |
| 0.75-1 ATR | 2882 | 73.2% | 73.1% | 12 | 73.2% | 100.0% | 40 | 73.2% | 52.5% |
| 1-1.5 ATR | 4980 | 61.7% | 62.6% | 30 | 61.8% | 80.0% | 47 | 61.6% | 55.3% |
| 1.5-2 ATR | 3514 | 46.7% | 48.1% | 35 | 46.3% | 91.4% | 24 | 46.3% | 12.5% |
| 2-3 ATR | 4371 | 32.8% | 35.7% | 48 | 32.5% | 72.9% | 38 | 33.6% | 0.0% |
| 3+ ATR | 4356 | 13.6% | 14.8% | 140 | 13.6% | 40.7% | 37 | 13.6% | 0.0% |

By the New York hour the window starts in (walk-forward test rows; the model gives one number per distance bin for every hour):

| hour (New York) | test rows | mean predicted | observed | observed − predicted (points) | folds observed above |
|---|---|---|---|---|---|
| 00:00 | 1676 | 62.3% | 62.8% | +0.4 | 5 of 10 |
| 01:00 | 1675 | 60.8% | 60.5% | -0.3 | 6 of 10 |
| 02:00 | 1661 | 57.4% | 54.4% | -3.0 | 4 of 10 |
| 03:00 | 1668 | 60.0% | 55.5% | -4.4 | 2 of 10 |
| 04:00 | 1665 | 61.5% | 62.9% | +1.3 | 5 of 10 |
| 05:00 | 1666 | 63.0% | 68.5% | +5.5 | 8 of 10 |
| 06:00 | 1669 | 64.7% | 74.3% | +9.6 | 10 of 10 |
| 07:00 | 1657 | 63.0% | 72.7% | +9.7 | 10 of 10 |
| 08:00 | 1644 | 59.6% | 70.7% | +11.1 | 10 of 10 |
| 09:00 | 1637 | 57.2% | 62.7% | +5.6 | 10 of 10 |
| 10:00 | 1646 | 55.5% | 51.0% | -4.5 | 1 of 10 |
| 11:00 | 1649 | 58.5% | 47.9% | -10.6 | 0 of 10 |
| 12:00 | 1657 | 62.0% | 50.8% | -11.3 | 0 of 10 |
| 13:00 | 415 | 65.4% | 50.8% | -14.5 | 0 of 10 |
| 18:00 | 1677 | 61.9% | 74.1% | +12.1 | 10 of 10 |
| 19:00 | 1669 | 59.3% | 71.6% | +12.3 | 10 of 10 |
| 20:00 | 1651 | 55.1% | 62.0% | +6.9 | 7 of 10 |
| 21:00 | 1652 | 52.0% | 51.5% | -0.6 | 4 of 10 |
| 22:00 | 1660 | 54.7% | 49.9% | -4.7 | 2 of 10 |
| 23:00 | 1677 | 59.6% | 55.0% | -4.5 | 3 of 10 |

- 08:00-10:00 New York (the US morning): 3281 test rows, mean predicted 58.4%, observed 66.7% (+8.3 points, observed above predicted in 10 of 10 folds); Brier 0.1674, climatology 0.2235, skill 0.2511.
- 12:00-17:00 New York (the US afternoon, up to the daily break): 2072 test rows, mean predicted 62.7%, observed 50.8% (-11.9 points, observed above predicted in 0 of 10 folds); Brier 0.1816, climatology 0.2632, skill 0.3100.
- 18:00-21:00 New York (the first hours after the daily break): 4997 test rows, mean predicted 58.8%, observed 69.2% (+10.5 points, observed above predicted in 10 of 10 folds); Brier 0.1810, climatology 0.2184, skill 0.1714.
- Every other hour: 21621 test rows, mean predicted 59.5%, observed 59.0% (-0.5 points, observed above predicted in 5 of 10 folds); Brier 0.1648, climatology 0.2429, skill 0.3214.

Per bin by hour group (predicted = mean probability given):

| x (ATR) | ny_08_10 n | predicted | observed | ny_12_17 n | predicted | observed | ny_18_21 n | predicted | observed | other_hours n | predicted | observed |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 0-0.25 ATR | 383 | 94.7% | 96.6% | 255 | 94.8% | 90.6% | 587 | 94.8% | 95.7% | 2534 | 94.8% | 95.7% |
| 0.25-0.5 ATR | 407 | 87.2% | 92.1% | 329 | 87.1% | 84.5% | 628 | 87.3% | 90.1% | 2859 | 87.2% | 88.3% |
| 0.5-0.75 ATR | 282 | 80.0% | 86.2% | 251 | 80.3% | 72.9% | 588 | 80.2% | 86.2% | 2314 | 80.1% | 80.6% |
| 0.75-1 ATR | 303 | 73.2% | 80.9% | 201 | 73.2% | 57.2% | 461 | 73.2% | 79.6% | 1969 | 73.2% | 71.8% |
| 1-1.5 ATR | 541 | 61.7% | 72.6% | 321 | 61.7% | 40.8% | 733 | 61.7% | 73.0% | 3462 | 61.7% | 60.9% |
| 1.5-2 ATR | 404 | 46.6% | 61.6% | 227 | 46.6% | 23.8% | 547 | 46.6% | 60.5% | 2395 | 46.7% | 45.6% |
| 2-3 ATR | 503 | 33.0% | 45.7% | 271 | 32.9% | 16.2% | 634 | 32.7% | 55.2% | 3049 | 32.8% | 31.8% |
| 3+ ATR | 458 | 13.7% | 18.6% | 217 | 13.5% | 7.4% | 819 | 13.4% | 29.5% | 3039 | 13.6% | 11.8% |

Inside the nearest and the farthest bin (walk-forward test rows; the panel shows the bin's number for all):

| x (ATR) | test rows | mean predicted | observed |
|---|---|---|---|
| 0-0.05 | 726 | 94.7% | 98.9% |
| 0.05-0.1 | 753 | 94.8% | 97.2% |
| 0.1-0.15 | 721 | 94.8% | 95.8% |
| 0.15-0.2 | 762 | 94.8% | 95.0% |
| 0.2-0.25 | 797 | 94.8% | 90.8% |
| 3-4 | 2203 | 13.6% | 22.8% |
| 4-5 | 1110 | 13.4% | 10.9% |
| 5-7 | 851 | 13.6% | 7.5% |
| 7-10 | 269 | 14.0% | 5.6% |
| 10+ | 100 | 14.5% | 1.0% |

Side test (hit rate up / down; z clustered by UTC day decides, z naive for comparison):

| x (ATR) | n up | n down | up | down | z | z naive | days |
|---|---|---|---|---|---|---|---|
| 0-0.25 ATR | 2290 | 2282 | 95.3% | 95.2% | 0.20 | 0.24 | 274 |
| 0.25-0.5 ATR | 2543 | 2502 | 86.9% | 89.5% | -2.10 | -2.85 | 274 |
| 0.5-0.75 ATR | 2102 | 1997 | 80.0% | 81.6% | -0.89 | -1.26 | 274 |
| 0.75-1 ATR | 1750 | 1783 | 71.9% | 74.0% | -0.88 | -1.40 | 268 |
| 1-1.5 ATR | 3006 | 2890 | 60.2% | 65.0% | -1.98 | -3.81 | 280 |
| 1.5-2 ATR | 2125 | 2024 | 47.3% | 48.2% | -0.32 | -0.57 | 285 |
| 2-3 ATR | 2502 | 2522 | 32.7% | 37.5% | -1.68 | -3.58 | 288 |
| 3+ ATR | 2335 | 2641 | 14.4% | 15.1% | -0.31 | -0.71 | 285 |
