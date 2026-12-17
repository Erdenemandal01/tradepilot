# Phase 4 backtest: current rule, F1 and F2 (Симуляц)

Generated 2026-11-24 11:07 UTC by `backend/scripts/backtest.py` (engine `backend/app/core/backtest.py`). Simulated trades on the Binance XAUUSDT perpetual M15 feed: not the owner's trades, not broker fills, not financial advice. Past results do not prove future profit. Costs other than the one spread reading are ESTIMATES (тооцоолсон зардал), and the broker hours are an ASSUMPTION.

## Reading in plain words

- current: last 30% 615 closed trades one position at a time, win rate 45.7% (break-even at these sizes 44.0%). Avg net R by cost: 0.13: +0.054 R (gate met, interval includes 0); 0.30: +0.039 R (gate met, interval includes 0); 0.60: +0.012 R (gate met, interval includes 0). Whole period at 0.30: 1906 closed, +0.029 R [-0.024, +0.082].
- F1: last 30% 289 closed trades one position at a time, win rate 45.7% (break-even at these sizes 44.0%). Avg net R by cost: 0.13: +0.054 R (gate met, interval includes 0); 0.30: +0.038 R (gate met, interval includes 0); 0.60: +0.011 R (gate met, interval includes 0). Whole period at 0.30: 953 closed, +0.005 R [-0.068, +0.079].
- F2: last 30% 222 closed trades one position at a time, win rate 45.9% (break-even at these sizes 44.0%). Avg net R by cost: 0.13: +0.060 R (gate met, interval includes 0); 0.30: +0.045 R (gate met, interval includes 0); 0.60: +0.018 R (gate met, interval includes 0). Whole period at 0.30: 757 closed, +0.025 R [-0.058, +0.105].
- Sensitivity (separate from the main result), current at 0.30, last 30%: main +0.039 (n 615); +1 candle, anyway -0.013 (n 643); +1 candle, zone only +0.092 (n 317); +1 candle, anyway, slot checked at decision +0.026 (n 538); +1 candle, zone only, slot checked at decision +0.087 (n 312); +1 min (measured, rounded up), anyway +0.032 (n 610); +1 min (measured, rounded up), zone only +0.007 (n 517); +2 min, anyway +0.036 (n 601); +2 min, zone only -0.044 (n 456); +5 min, anyway +0.051 (n 571); +5 min, zone only +0.009 (n 392). Every one of these intervals is listed in the sensitivity tables; read single rows with care, many rows were computed. '+1 candle' checks the one-position slot at the delayed fill (as the main rule, where the decision time is the fill time); the 'slot checked at decision' rows skip a signal decided while a position was open even when that position has closed by the delayed fill, and they move the result a lot, so neither +1 candle row is the only answer. Same-candle order: over the whole period 6 current-rule trades exited on a candle touching both levels; M1 candles turned 3 of them from SL into TP and left 1 not settled (SL first: -1.029 R, left out of the M1 average). Avg net R at 0.30, whole: SL first +0.029 vs M1 +0.033 on the same 1905 closed trades; last 30%: SL first +0.041 vs M1 +0.044 on the same 614 closed trades.
- The PLAN 6 gate as written (>= 100 closed trades in the last 30% and avg net R > 0 after costs) is a point-estimate test. Read it together with the interval column: a gate 'met' with an interval that includes 0 does not show an edge.
- F1 and F2 stay experimental. No label in the live app is changed by this report: whether signals become 'backtest passed' is the owner's decision after Phase 4 (PLAN 8).

## Setup

- Data: 33332 closed M15 candles, 2025-12-11 08:00 to 2026-11-23 13:00 UTC, holes 0 (read from file; sidecar: written by hand from the download run's output, not by the script (33332 candles / 1500 per page = 23 pages x weight 10 = 230)).
- Signals: 7374 sent by the current rule v1 (BUY 3568, SELL 3806): `filters.replay` per closed candle on the last 1499 closed candles with the live market-hours rule `pricecheck.probably_closed` (read from the cached replay data/compare_rules/decisions.json, keyed by the candles). This is the signal list of the earlier zone-fill report (7374 sent signals): same count.
- F1 keeps 3197 and F2 keeps 2176 of them (`swing.agrees_f1` / `agrees_f2`, judged on the candles closed by each signal time, as in compare_rules). Each variant then goes through the same engine.
- Split (PLAN 6 rule 5): the first 70% of the candles in-sample, the last 30% from candle 23332 of 33332 = 2026-08-11 09:00 UTC (the earlier report's cut was 2026-08-11 09:00 UTC: same). The last-30% run starts flat at the cut; a position open across the cut belongs to the first part. Nothing is tuned: every parameter is the PLAN value (score thresholds +-3, H1 filter, SL 1.5 x ATR, TP 2.0 x ATR, zone 0.25 x ATR, validity 30 minutes).
- Decision outcomes of the replay: DUPLICATE (BUY): 3184, DUPLICATE (SELL): 3389, HOLD: 9574, HTF_CONFLICT (BUY): 1145, HTF_CONFLICT (SELL): 963, INSUFFICIENT_BARS (BUY): 339, INSUFFICIENT_BARS (SELL): 139, INSUFFICIENT_BARS (none): 299, MARKET_CLOSED (BUY): 3549, MARKET_CLOSED (SELL): 3377, sent BUY: 3568, sent SELL: 3806.

## Rules exactly as run

1. A signal is decided at the close of its signal candle. Nothing before that moment is read for its entry or exit.
2. Entry at the open of the next M15 candle (the one opening at the decision time). SL = fill -+ 1.5 x ATR, TP = fill +- 2.0 x ATR: the signal's distances applied to the fill.
3. One position at a time. A signal decided while a position is open is skipped ('position open'): no reversal, no adding. The slot is free from the close of the exit candle; a signal decided at that close can enter, because its entry candle opens after the exit.
4. If one candle touches both SL and TP, SL counts first, the entry candle included (its whole range comes after the fill at its open).
5. Broker hours (assumed, below): no entry into a candle that is not open for all 15 minutes; such a signal is skipped ('market closed at entry') and not carried to the reopen. While a position is open, candles in closed hours trigger nothing. A candle that opens beyond the stop exits at its open (a gap loss, can be worse than -1R); one that opens beyond the target exits at the target price (conservative).
6. No time exit (PLAN 6 has none). A position open at the data end is 'open at end' and stays out of every closed metric.
7. Costs: net R = ((exit - fill) x direction - cost) / (SL distance). Costs never change which trades are taken (checked by the script for every run).
8. Metrics on closed trades in exit order: win rate = TP exits / closed (Wilson 95%); avg net R with 95% percentile bootstrap intervals over trades and over whole UTC days (signal day), 10000 resamples, seed 20261124; profit factor = sum of positive net R / |sum of negative net R|; max drawdown on the cumulative net R; longest run of negative net R.

## Broker hours: an assumption

Model (`backend/app/core/sessions.py`): assumed spot-gold hours (not MOT Capital's real calendar): closed Friday 17:00 to Sunday 18:00 New York and daily 17:00-18:00 New York, US daylight saving time by date arithmetic; holidays unknown. MOT Capital's real XAUUSD session hours are still an open question (PLAN 10); nothing in the repository gives them. 22744 of 33332 M15 candles are open for all 15 minutes in this model.

The live filter is not changed: it uses `pricecheck.probably_closed` (fixed 22:00-23:00 UTC break and Friday 22:00 to Sunday 23:00 UTC, US winter hours all year). How the two rules differ on this data:

- Sent signals whose decision time the live rule calls open but the model calls closed: 220 of 7374.
- Sent signals whose entry candle is not fully open in the model: 220 (they are skipped as 'market closed at entry' when the slot is free).
- Over all 33332 candle closes: live closed / model open 680, live open / model closed 680 (the summer-time hour in both directions).

Switching the live filter to the model is the owner's decision; it would change which signals are sent and needs a new replay.

## Costs

Searched the repository (code, docs, data) for MOT Capital's spread, commission, swap and trading hours. Found only the single spread reading in PLAN 10 (bid 4062.08 / ask 4062.21 = 0.13 USD at 2026-11-11 07:44 UTC, Asian session, no news). No commission, swap, slippage or session-hours figure exists. So:

| cost USD/oz round trip | label |
|---|---|
| 0.00 | no cost (reference only, not a gate row) |
| 0.13 | one measured spread reading, spread only (MOT Capital, 2026-11-11 07:44 UTC) |
| 0.30 | estimated cost (тооцоолсон зардал) |
| 0.60 | estimated cost (тооцоолсон зардал) |

In R the cost is cost / SL distance; with the ATR of this period it is small next to 1R but it is paid on every trade. Spreads widen at the daily rollover and around news, so 0.13 is likely a lower bound.

## Main results (PLAN 6 rules)

Columns: signals = the variant's sent signals in the period; taken = entered one position at a time; losses (gap) = SL exits, of which at a gap open; win rate over closed trades; avg net R with the 95% interval over trades, then over whole days; hold = hours from the fill to the close of the exit candle.

### Whole period (2025-12-11 08:00 to 2026-11-23 13:00 UTC)

| variant | cost | signals | taken | closed | wins (gap) | losses (gap) | open at end | win rate [95% Wilson] | avg net R [95% trades] [95% days] | profit factor | total R | max DD R | loss streak | hold h median / p90 / max |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| current | 0.00 | 7374 | 1907 | 1906 | 861 (6) | 1045 (5) | 1 | 45.2% [43.0%, 47.4%] | +0.052 [-0.001, +0.105] [-0.002, +0.106] | 1.10 | +99.6 | 33.3 | 13 | 1.2 / 5.0 / 74.2 |
| current | 0.13 | 7374 | 1907 | 1906 | 861 (6) | 1045 (5) | 1 | 45.2% [43.0%, 47.4%] | +0.042 [-0.008, +0.094] [-0.012, +0.096] | 1.08 | +80.3 | 34.6 | 13 | 1.2 / 5.0 / 74.2 |
| current | 0.30 | 7374 | 1907 | 1906 | 861 (6) | 1045 (5) | 1 | 45.2% [43.0%, 47.4%] | +0.029 [-0.024, +0.082] [-0.026, +0.082] | 1.05 | +55.1 | 37.7 | 13 | 1.2 / 5.0 / 74.2 |
| current | 0.60 | 7374 | 1907 | 1906 | 861 (6) | 1045 (5) | 1 | 45.2% [43.0%, 47.4%] | +0.006 [-0.046, +0.057] [-0.051, +0.060] | 1.01 | +10.5 | 50.7 | 13 | 1.2 / 5.0 / 74.2 |
| F1 | 0.00 | 3197 | 954 | 953 | 421 (3) | 532 (5) | 1 | 44.2% [41.1%, 47.3%] | +0.028 [-0.045, +0.099] [-0.051, +0.102] | 1.05 | +26.8 | 25.7 | 11 | 1.2 / 5.0 / 58.5 |
| F1 | 0.13 | 3197 | 954 | 953 | 421 (3) | 532 (5) | 1 | 44.2% [41.1%, 47.3%] | +0.018 [-0.055, +0.090] [-0.060, +0.090] | 1.03 | +17.2 | 27.9 | 11 | 1.2 / 5.0 / 58.5 |
| F1 | 0.30 | 3197 | 954 | 953 | 421 (3) | 532 (5) | 1 | 44.2% [41.1%, 47.3%] | +0.005 [-0.068, +0.079] [-0.074, +0.079] | 1.01 | +4.7 | 33.9 | 11 | 1.2 / 5.0 / 58.5 |
| F1 | 0.60 | 3197 | 954 | 953 | 421 (3) | 532 (5) | 1 | 44.2% [41.1%, 47.3%] | -0.018 [-0.091, +0.054] [-0.097, +0.057] | 0.97 | -17.3 | 51.6 | 11 | 1.2 / 5.0 / 58.5 |
| F2 | 0.00 | 2176 | 757 | 757 | 340 (4) | 417 (2) | 0 | 44.9% [41.4%, 48.5%] | +0.048 [-0.033, +0.131] [-0.034, +0.126] | 1.09 | +36.1 | 27.0 | 9 | 1.2 / 5.2 / 58.5 |
| F2 | 0.13 | 2176 | 757 | 757 | 340 (4) | 417 (2) | 0 | 44.9% [41.4%, 48.5%] | +0.038 [-0.045, +0.121] [-0.044, +0.117] | 1.07 | +28.6 | 28.2 | 9 | 1.2 / 5.2 / 58.5 |
| F2 | 0.30 | 2176 | 757 | 757 | 340 (4) | 417 (2) | 0 | 44.9% [41.4%, 48.5%] | +0.025 [-0.058, +0.105] [-0.058, +0.104] | 1.04 | +18.9 | 29.8 | 9 | 1.2 / 5.2 / 58.5 |
| F2 | 0.60 | 2176 | 757 | 757 | 340 (4) | 417 (2) | 0 | 44.9% [41.4%, 48.5%] | +0.002 [-0.081, +0.086] [-0.080, +0.082] | 1.00 | +1.7 | 35.5 | 9 | 1.2 / 5.2 / 58.5 |

Why signals were not taken (the same at every cost):

| variant | signals | taken | skipped: position open | skipped: market closed at entry | skipped: no entry candle |
|---|---|---|---|---|---|
| current | 7374 | 1907 | 5445 | 22 | 0 |
| F1 | 3197 | 954 | 2229 | 14 | 0 |
| F2 | 2176 | 757 | 1413 | 6 | 0 |

### First 70% (signals before 2026-08-11 09:00 UTC; in-sample, nothing was tuned)

| variant | cost | signals | taken | closed | wins (gap) | losses (gap) | open at end | win rate [95% Wilson] | avg net R [95% trades] [95% days] | profit factor | total R | max DD R | loss streak | hold h median / p90 / max |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| current | 0.00 | 5040 | 1291 | 1291 | 580 (5) | 711 (4) | 0 | 44.9% [42.2%, 47.7%] | +0.046 [-0.018, +0.108] [-0.020, +0.111] | 1.08 | +59.1 | 33.3 | 13 | 1.2 / 5.0 / 74.2 |
| current | 0.13 | 5040 | 1291 | 1291 | 580 (5) | 711 (4) | 0 | 44.9% [42.2%, 47.7%] | +0.036 [-0.027, +0.098] [-0.030, +0.101] | 1.07 | +47.0 | 34.6 | 13 | 1.2 / 5.0 / 74.2 |
| current | 0.30 | 5040 | 1291 | 1291 | 580 (5) | 711 (4) | 0 | 44.9% [42.2%, 47.7%] | +0.024 [-0.039, +0.087] [-0.042, +0.088] | 1.04 | +31.1 | 36.6 | 13 | 1.2 / 5.0 / 74.2 |
| current | 0.60 | 5040 | 1291 | 1291 | 580 (5) | 711 (4) | 0 | 44.9% [42.2%, 47.7%] | +0.002 [-0.061, +0.065] [-0.063, +0.067] | 1.00 | +3.2 | 46.6 | 13 | 1.2 / 5.0 / 74.2 |
| F1 | 0.00 | 2233 | 664 | 664 | 289 (3) | 375 (4) | 0 | 43.5% [39.8%, 47.3%] | +0.012 [-0.076, +0.099] [-0.083, +0.100] | 1.02 | +7.9 | 25.7 | 11 | 1.2 / 5.0 / 57.8 |
| F1 | 0.13 | 2233 | 664 | 664 | 289 (3) | 375 (4) | 0 | 43.5% [39.8%, 47.3%] | +0.003 [-0.086, +0.091] [-0.092, +0.092] | 1.00 | +1.7 | 27.9 | 11 | 1.2 / 5.0 / 57.8 |
| F1 | 0.30 | 2233 | 664 | 664 | 289 (3) | 375 (4) | 0 | 43.5% [39.8%, 47.3%] | -0.010 [-0.101, +0.079] [-0.108, +0.080] | 0.98 | -6.3 | 30.8 | 11 | 1.2 / 5.0 / 57.8 |
| F1 | 0.60 | 2233 | 664 | 664 | 289 (3) | 375 (4) | 0 | 43.5% [39.8%, 47.3%] | -0.031 [-0.120, +0.059] [-0.128, +0.057] | 0.95 | -20.5 | 40.3 | 11 | 1.2 / 5.0 / 57.8 |
| F2 | 0.00 | 1535 | 535 | 535 | 238 (4) | 297 (1) | 0 | 44.5% [40.3%, 48.7%] | +0.038 [-0.059, +0.138] [-0.063, +0.133] | 1.07 | +20.2 | 27.0 | 9 | 1.2 / 5.2 / 57.8 |
| F2 | 0.13 | 1535 | 535 | 535 | 238 (4) | 297 (1) | 0 | 44.5% [40.3%, 48.7%] | +0.029 [-0.071, +0.128] [-0.072, +0.124] | 1.05 | +15.3 | 27.8 | 9 | 1.2 / 5.2 / 57.8 |
| F2 | 0.30 | 1535 | 535 | 535 | 238 (4) | 297 (1) | 0 | 44.5% [40.3%, 48.7%] | +0.017 [-0.080, +0.113] [-0.082, +0.112] | 1.03 | +8.9 | 28.8 | 9 | 1.2 / 5.2 / 57.8 |
| F2 | 0.60 | 1535 | 535 | 535 | 238 (4) | 297 (1) | 0 | 44.5% [40.3%, 48.7%] | -0.005 [-0.101, +0.096] [-0.107, +0.092] | 0.99 | -2.4 | 30.7 | 9 | 1.2 / 5.2 / 57.8 |

Why signals were not taken (the same at every cost):

| variant | signals | taken | skipped: position open | skipped: market closed at entry | skipped: no entry candle |
|---|---|---|---|---|---|
| current | 5040 | 1291 | 3736 | 13 | 0 |
| F1 | 2233 | 664 | 1562 | 7 | 0 |
| F2 | 1535 | 535 | 997 | 3 | 0 |

### Last 30% (signals from 2026-08-11 09:00 UTC, flat start; the gate period)

| variant | cost | signals | taken | closed | wins (gap) | losses (gap) | open at end | win rate [95% Wilson] | avg net R [95% trades] [95% days] | profit factor | total R | max DD R | loss streak | hold h median / p90 / max |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| current | 0.00 | 2334 | 616 | 615 | 281 (1) | 334 (1) | 1 | 45.7% [41.8%, 49.6%] | +0.066 [-0.025, +0.161] [-0.034, +0.164] | 1.12 | +40.5 | 28.5 | 10 | 1.2 / 5.4 / 58.5 |
| current | 0.13 | 2334 | 616 | 615 | 281 (1) | 334 (1) | 1 | 45.7% [41.8%, 49.6%] | +0.054 [-0.037, +0.146] [-0.047, +0.151] | 1.10 | +33.3 | 32.5 | 10 | 1.2 / 5.4 / 58.5 |
| current | 0.30 | 2334 | 616 | 615 | 281 (1) | 334 (1) | 1 | 45.7% [41.8%, 49.6%] | +0.039 [-0.051, +0.130] [-0.061, +0.134] | 1.07 | +23.9 | 37.7 | 10 | 1.2 / 5.4 / 58.5 |
| current | 0.60 | 2334 | 616 | 615 | 281 (1) | 334 (1) | 1 | 45.7% [41.8%, 49.6%] | +0.012 [-0.079, +0.104] [-0.090, +0.106] | 1.02 | +7.3 | 47.0 | 10 | 1.2 / 5.4 / 58.5 |
| F1 | 0.00 | 964 | 290 | 289 | 132 (0) | 157 (1) | 1 | 45.7% [40.0%, 51.4%] | +0.065 [-0.064, +0.203] [-0.078, +0.191] | 1.12 | +18.9 | 12.3 | 8 | 1.2 / 5.0 / 58.5 |
| F1 | 0.13 | 964 | 290 | 289 | 132 (0) | 157 (1) | 1 | 45.7% [40.0%, 51.4%] | +0.054 [-0.077, +0.191] [-0.089, +0.182] | 1.10 | +15.5 | 13.6 | 8 | 1.2 / 5.0 / 58.5 |
| F1 | 0.30 | 964 | 290 | 289 | 132 (0) | 157 (1) | 1 | 45.7% [40.0%, 51.4%] | +0.038 [-0.091, +0.168] [-0.101, +0.166] | 1.07 | +11.1 | 15.8 | 8 | 1.2 / 5.0 / 58.5 |
| F1 | 0.60 | 964 | 290 | 289 | 132 (0) | 157 (1) | 1 | 45.7% [40.0%, 51.4%] | +0.011 [-0.126, +0.142] [-0.134, +0.142] | 1.02 | +3.2 | 19.9 | 8 | 1.2 / 5.0 / 58.5 |
| F2 | 0.00 | 641 | 222 | 222 | 102 (0) | 120 (1) | 0 | 45.9% [39.5%, 52.5%] | +0.071 [-0.076, +0.228] [-0.078, +0.201] | 1.13 | +15.9 | 10.7 | 6 | 1.2 / 5.0 / 58.5 |
| F2 | 0.13 | 641 | 222 | 222 | 102 (0) | 120 (1) | 0 | 45.9% [39.5%, 52.5%] | +0.060 [-0.089, +0.208] [-0.089, +0.189] | 1.11 | +13.3 | 11.5 | 6 | 1.2 / 5.0 / 58.5 |
| F2 | 0.30 | 641 | 222 | 222 | 102 (0) | 120 (1) | 0 | 45.9% [39.5%, 52.5%] | +0.045 [-0.103, +0.201] [-0.103, +0.174] | 1.08 | +10.0 | 12.7 | 6 | 1.2 / 5.0 / 58.5 |
| F2 | 0.60 | 641 | 222 | 222 | 102 (0) | 120 (1) | 0 | 45.9% [39.5%, 52.5%] | +0.018 [-0.130, +0.175] [-0.134, +0.148] | 1.03 | +4.1 | 15.6 | 6 | 1.2 / 5.0 / 58.5 |

Why signals were not taken (the same at every cost):

| variant | signals | taken | skipped: position open | skipped: market closed at entry | skipped: no entry candle |
|---|---|---|---|---|---|
| current | 2334 | 616 | 1709 | 9 | 0 |
| F1 | 964 | 290 | 667 | 7 | 0 |
| F2 | 641 | 222 | 416 | 3 | 0 |

Positions held through closed hours (whole period, closed trades that sat through at least one closed candle): current 180, F1 94, F2 78. Open at the data end (whole period): current 1, F1 1, F2 0.

### Hold time distribution, whole period, closed trades

| variant | closed | <= 1 h | 1-4 h | 4-24 h | > 24 h | median h | p90 h | max h |
|---|---|---|---|---|---|---|---|---|
| current | 1906 | 870 | 762 | 235 | 39 | 1.25 | 5.00 | 74.2 |
| F1 | 953 | 438 | 380 | 114 | 21 | 1.25 | 5.00 | 58.5 |
| F2 | 757 | 351 | 295 | 94 | 17 | 1.25 | 5.25 | 58.5 |

## Gate (PLAN 6), last 30%

Gate as written: at least 100 closed trades in the last 30% and avg net R > 0 after costs. 'Interval' says whether the 95% intervals over trades and over days agree on a side of 0.

- current, cost 0.00 (no cost (reference only, not a gate row)): last 30% 615 closed trades, avg net R +0.066: reference only (no cost): not a gate row; the 95% interval includes 0 (trades [-0.025, +0.161], days [-0.034, +0.164])
- current, cost 0.13 (one measured spread reading, spread only (MOT Capital, 2026-11-11 07:44 UTC)): last 30% 615 closed trades, avg net R +0.054: gate as written MET (>= 100 closed trades and avg net R > 0); the 95% interval includes 0 (trades [-0.037, +0.146], days [-0.047, +0.151])
- current, cost 0.30 (estimated cost (тооцоолсон зардал)): last 30% 615 closed trades, avg net R +0.039: gate as written MET (>= 100 closed trades and avg net R > 0); the 95% interval includes 0 (trades [-0.051, +0.130], days [-0.061, +0.134])
- current, cost 0.60 (estimated cost (тооцоолсон зардал)): last 30% 615 closed trades, avg net R +0.012: gate as written MET (>= 100 closed trades and avg net R > 0); the 95% interval includes 0 (trades [-0.079, +0.104], days [-0.090, +0.106])
- F1, cost 0.00 (no cost (reference only, not a gate row)): last 30% 289 closed trades, avg net R +0.065: reference only (no cost): not a gate row; the 95% interval includes 0 (trades [-0.064, +0.203], days [-0.078, +0.191])
- F1, cost 0.13 (one measured spread reading, spread only (MOT Capital, 2026-11-11 07:44 UTC)): last 30% 289 closed trades, avg net R +0.054: gate as written MET (>= 100 closed trades and avg net R > 0); the 95% interval includes 0 (trades [-0.077, +0.191], days [-0.089, +0.182])
- F1, cost 0.30 (estimated cost (тооцоолсон зардал)): last 30% 289 closed trades, avg net R +0.038: gate as written MET (>= 100 closed trades and avg net R > 0); the 95% interval includes 0 (trades [-0.091, +0.168], days [-0.101, +0.166])
- F1, cost 0.60 (estimated cost (тооцоолсон зардал)): last 30% 289 closed trades, avg net R +0.011: gate as written MET (>= 100 closed trades and avg net R > 0); the 95% interval includes 0 (trades [-0.126, +0.142], days [-0.134, +0.142])
- F2, cost 0.00 (no cost (reference only, not a gate row)): last 30% 222 closed trades, avg net R +0.071: reference only (no cost): not a gate row; the 95% interval includes 0 (trades [-0.076, +0.228], days [-0.078, +0.201])
- F2, cost 0.13 (one measured spread reading, spread only (MOT Capital, 2026-11-11 07:44 UTC)): last 30% 222 closed trades, avg net R +0.060: gate as written MET (>= 100 closed trades and avg net R > 0); the 95% interval includes 0 (trades [-0.089, +0.208], days [-0.089, +0.189])
- F2, cost 0.30 (estimated cost (тооцоолсон зардал)): last 30% 222 closed trades, avg net R +0.045: gate as written MET (>= 100 closed trades and avg net R > 0); the 95% interval includes 0 (trades [-0.103, +0.201], days [-0.103, +0.174])
- F2, cost 0.60 (estimated cost (тооцоолсон зардал)): last 30% 222 closed trades, avg net R +0.018: gate as written MET (>= 100 closed trades and avg net R > 0); the 95% interval includes 0 (trades [-0.130, +0.175], days [-0.134, +0.148])

Status: all three variants stay 'experimental' in the app. PLAN 8: stop after Phase 4 and review the gate with the owner.

## Sensitivity checks (separate from the main result)

### M1 history

`data/binance_XAUUSDT_M1_history.csv`: 499975 M1 candles of 499980 minutes in the span; holes 1 (5 missing minutes): [('2025-12-11 08:00', '2025-12-11 08:04')]. Downloads: 2026-11-23 16:10:06 to 2026-11-23 16:16:28 UTC, 334 requests, weight 3340, peak 500 per minute (ceiling 500), error None. A trade that needs a missing M1 candle is 'not settled', never guessed.

### Same-candle order: SL first (main) vs settled on M1

Where one M15 candle touched both levels, its 15 M1 candles are replayed (they must all be there and add up to the M15 candle). An M1 candle that again touches both is 'not settled'. The exit candle is the same either way, so the same trades are taken; only outcomes can change.

Compare the M1 average with the SL-first average on the same closed trades: a not-settled trade is left out of the M1 run's closed set, and its SL-first result is shown separately.

| variant | cost | period | closed | both-level candles | SL -> TP on M1 | not settled (reasons) | not settled: SL-first net R | win rate | avg net R on M1 [95% trades] [95% days] | SL first, same closed trades | SL first, all main trades |
|---|---|---|---|---|---|---|---|---|---|---|---|
| current | 0.13 | whole | 1905 | 6 | 3 | 1 {'m1_tie': 1} | -1.012 | 45.4% | +0.046 [-0.006, +0.098] [-0.010, +0.100] | +0.043 | +0.042 |
| current | 0.30 | whole | 1905 | 6 | 3 | 1 {'m1_tie': 1} | -1.029 | 45.4% | +0.033 [-0.018, +0.086] [-0.021, +0.089] | +0.029 | +0.029 |
| current | 0.60 | whole | 1905 | 6 | 3 | 1 {'m1_tie': 1} | -1.057 | 45.4% | +0.010 [-0.042, +0.061] [-0.045, +0.064] | +0.006 | +0.006 |
| current | 0.13 | last_30 | 614 | 4 | 1 | 1 {'m1_tie': 1} | -1.012 | 45.9% | +0.060 [-0.035, +0.155] [-0.041, +0.154] | +0.056 | +0.054 |
| current | 0.30 | last_30 | 614 | 4 | 1 | 1 {'m1_tie': 1} | -1.029 | 45.9% | +0.044 [-0.047, +0.136] [-0.054, +0.141] | +0.041 | +0.039 |
| current | 0.60 | last_30 | 614 | 4 | 1 | 1 {'m1_tie': 1} | -1.057 | 45.9% | +0.017 [-0.074, +0.109] [-0.081, +0.115] | +0.014 | +0.012 |
| F1 | 0.13 | whole | 953 | 4 | 3 | 0  | - | 44.5% | +0.025 [-0.047, +0.100] [-0.054, +0.100] | +0.018 | +0.018 |
| F1 | 0.30 | whole | 953 | 4 | 3 | 0  | - | 44.5% | +0.012 [-0.060, +0.086] [-0.065, +0.088] | +0.005 | +0.005 |
| F1 | 0.60 | whole | 953 | 4 | 3 | 0  | - | 44.5% | -0.011 [-0.086, +0.063] [-0.089, +0.065] | -0.018 | -0.018 |
| F1 | 0.13 | last_30 | 289 | 2 | 1 | 0  | - | 46.0% | +0.062 [-0.075, +0.199] [-0.079, +0.188] | +0.054 | +0.054 |
| F1 | 0.30 | last_30 | 289 | 2 | 1 | 0  | - | 46.0% | +0.046 [-0.084, +0.183] [-0.098, +0.172] | +0.038 | +0.038 |
| F1 | 0.60 | last_30 | 289 | 2 | 1 | 0  | - | 46.0% | +0.019 [-0.112, +0.155] [-0.124, +0.147] | +0.011 | +0.011 |
| F2 | 0.13 | whole | 757 | 1 | 1 | 0  | - | 45.0% | +0.041 [-0.042, +0.124] [-0.042, +0.119] | +0.038 | +0.038 |
| F2 | 0.30 | whole | 757 | 1 | 1 | 0  | - | 45.0% | +0.028 [-0.055, +0.112] [-0.057, +0.108] | +0.025 | +0.025 |
| F2 | 0.60 | whole | 757 | 1 | 1 | 0  | - | 45.0% | +0.005 [-0.076, +0.090] [-0.077, +0.083] | +0.002 | +0.002 |
| F2 | 0.13 | last_30 | 222 | 0 | 0 | 0  | - | 45.9% | +0.060 [-0.088, +0.217] [-0.092, +0.191] | +0.060 | +0.060 |
| F2 | 0.30 | last_30 | 222 | 0 | 0 | 0  | - | 45.9% | +0.045 [-0.104, +0.193] [-0.105, +0.172] | +0.045 | +0.045 |
| F2 | 0.60 | last_30 | 222 | 0 | 0 | 0  | - | 45.9% | +0.018 [-0.131, +0.168] [-0.133, +0.149] | +0.018 | +0.018 |

### Measured system delay

Measured 2026-11-23 16:10:09 UTC: BinanceSource.fetch_candles('M1', 3) every 2 s: the live feed's poll interval and tail, but on M1 as a proxy for its M15 boundaries (the live feed asks for settings.signal_timeframe, M15; an M15 boundary is also an M1 boundary at the same instant). Per M1 boundary, seconds from the boundary to the moment the first answer listing the new candle came back, on the exchange's clock (PC clock corrected by /fapi/v1/time). 10 boundaries, 299 polls. Seconds from the M1 boundary to the first answer that listed the new candle: min 1.47, median 4.51, max 7.43 (median round trip 0.31 s; PC clock minus exchange clock +0.025 s before, +0.041 s after; 305 requests, weight 305, peak 32 per minute). Per boundary: 16:11 3.37 s, 16:12 5.46 s, 16:13 1.47 s, 16:14 7.43 s, 16:15 5.48 s, 16:16 1.61 s, 16:17 3.51 s, 16:18 5.51 s, 16:19 3.56 s, 16:20 5.73 s (only 16:15 is also an M15 boundary). Rounded up to whole minutes: 1 minute(s). Computing the decision itself is milliseconds (the earlier replay ran about 11 ms per candle). Not measured: a person's reaction time (reading the notification, opening the terminal, placing the order), which is why the 1, 2 and 5 minute rows exist.

### Entry delay

The main rule enters at the open of the candle that opens at the decision time. Here the entry is later: '+1 candle' enters at the open of the second candle after the signal candle; '+N min' enters at the open of the M1 candle N minutes into the entry candle and follows the rest of that candle on M1 (SL first inside one M1 candle). 'anyway' always enters; 'zone only' enters only when the delayed fill is still inside the entry zone (signal close +- 0.25 ATR, PLAN 5.3: do not chase) and otherwise skips the signal. SL and TP distances apply to the delayed fill. Still one position at a time, same hours and costs.

The one-position slot is checked at the open of the entry candle, the fill time, as in the main rule (where the decision time is the fill time). So with '+1 candle' a signal decided while a position is open still enters when that position's exit candle has closed by the delayed fill (the signal is valid for two candles, PLAN 5.3). The '+1 candle ... slot checked at decision' rows are a comparison that skips such a signal ('position open'). For minute delays both give the same answer, because the slot frees only at M15 closes.

A minute-delay fill needs all 15 M1 candles of the entry candle, and they must add up to it (same open, high, low and close, as for the tie settlement). Otherwise the signal is skipped as not settled; the last column counts these, and in brackets those whose M1 candles are complete but do not add up (the M1 and M15 histories disagree on some candles in 2025-12 and 2026-01).

For reference: the next M15 open lies inside the entry zone for 7332 of 7374 sent signals (the open of the next candle is the signal close plus the tick between two candles).

#### Last 30%

| entry | variant | cost | taken | closed | win rate [95% Wilson] | avg net R [95% trades] [95% days] | max DD R | skipped: outside zone | skipped: closed at entry | not settled (of which M1 does not add up) |
|---|---|---|---|---|---|---|---|---|---|---|
| main: next open | current | 0.13 | 616 | 615 | 45.7% [41.8%, 49.6%] | +0.054 [-0.037, +0.146] [-0.047, +0.151] | 32.5 | 0 | 9 | 0 (0) |
| main: next open | current | 0.30 | 616 | 615 | 45.7% [41.8%, 49.6%] | +0.039 [-0.051, +0.130] [-0.061, +0.134] | 37.7 | 0 | 9 | 0 (0) |
| main: next open | current | 0.60 | 616 | 615 | 45.7% [41.8%, 49.6%] | +0.012 [-0.079, +0.104] [-0.090, +0.106] | 47.0 | 0 | 9 | 0 (0) |
| +1 candle, anyway | current | 0.13 | 644 | 643 | 43.5% [39.8%, 47.4%] | +0.003 [-0.087, +0.090] [-0.106, +0.108] | 36.7 | 0 | 11 | 0 (0) |
| +1 candle, anyway | current | 0.30 | 644 | 643 | 43.5% [39.8%, 47.4%] | -0.013 [-0.103, +0.075] [-0.124, +0.093] | 42.6 | 0 | 11 | 0 (0) |
| +1 candle, anyway | current | 0.60 | 644 | 643 | 43.5% [39.8%, 47.4%] | -0.041 [-0.130, +0.050] [-0.150, +0.064] | 55.3 | 0 | 11 | 0 (0) |
| +1 candle, zone only | current | 0.13 | 318 | 317 | 47.9% [42.5%, 53.4%] | +0.107 [-0.025, +0.233] [-0.024, +0.233] | 20.8 | 854 | 19 | 0 (0) |
| +1 candle, zone only | current | 0.30 | 318 | 317 | 47.9% [42.5%, 53.4%] | +0.092 [-0.040, +0.218] [-0.037, +0.223] | 22.1 | 854 | 19 | 0 (0) |
| +1 candle, zone only | current | 0.60 | 318 | 317 | 47.9% [42.5%, 53.4%] | +0.066 [-0.060, +0.192] [-0.068, +0.196] | 24.3 | 854 | 19 | 0 (0) |
| +1 candle, anyway, slot checked at decision | current | 0.13 | 539 | 538 | 45.2% [41.0%, 49.4%] | +0.042 [-0.058, +0.141] [-0.083, +0.163] | 41.3 | 0 | 12 | 0 (0) |
| +1 candle, anyway, slot checked at decision | current | 0.30 | 539 | 538 | 45.2% [41.0%, 49.4%] | +0.026 [-0.074, +0.122] [-0.098, +0.143] | 44.6 | 0 | 12 | 0 (0) |
| +1 candle, anyway, slot checked at decision | current | 0.60 | 539 | 538 | 45.2% [41.0%, 49.4%] | -0.001 [-0.097, +0.098] [-0.125, +0.116] | 50.7 | 0 | 12 | 0 (0) |
| +1 candle, zone only, slot checked at decision | current | 0.13 | 313 | 312 | 47.8% [42.3%, 53.3%] | +0.102 [-0.026, +0.230] [-0.030, +0.232] | 19.8 | 758 | 18 | 0 (0) |
| +1 candle, zone only, slot checked at decision | current | 0.30 | 313 | 312 | 47.8% [42.3%, 53.3%] | +0.087 [-0.040, +0.215] [-0.045, +0.217] | 21.1 | 758 | 18 | 0 (0) |
| +1 candle, zone only, slot checked at decision | current | 0.60 | 313 | 312 | 47.8% [42.3%, 53.3%] | +0.061 [-0.069, +0.188] [-0.070, +0.192] | 23.2 | 758 | 18 | 0 (0) |
| +1 min (measured, rounded up), anyway | current | 0.13 | 611 | 610 | 45.4% [41.5%, 49.4%] | +0.048 [-0.044, +0.139] [-0.053, +0.145] | 32.3 | 0 | 11 | 0 (0) |
| +1 min (measured, rounded up), anyway | current | 0.30 | 611 | 610 | 45.4% [41.5%, 49.4%] | +0.032 [-0.060, +0.124] [-0.068, +0.130] | 36.7 | 0 | 11 | 0 (0) |
| +1 min (measured, rounded up), anyway | current | 0.60 | 611 | 610 | 45.4% [41.5%, 49.4%] | +0.006 [-0.086, +0.098] [-0.094, +0.104] | 45.4 | 0 | 11 | 0 (0) |
| +1 min (measured, rounded up), zone only | current | 0.13 | 518 | 517 | 44.3% [40.1%, 48.6%] | +0.022 [-0.081, +0.121] [-0.086, +0.129] | 46.7 | 198 | 10 | 0 (0) |
| +1 min (measured, rounded up), zone only | current | 0.30 | 518 | 517 | 44.3% [40.1%, 48.6%] | +0.007 [-0.092, +0.107] [-0.102, +0.115] | 50.9 | 198 | 10 | 0 (0) |
| +1 min (measured, rounded up), zone only | current | 0.60 | 518 | 517 | 44.3% [40.1%, 48.6%] | -0.019 [-0.119, +0.080] [-0.130, +0.089] | 58.3 | 198 | 10 | 0 (0) |
| +2 min, anyway | current | 0.13 | 602 | 601 | 45.6% [41.6%, 49.6%] | +0.052 [-0.038, +0.145] [-0.051, +0.149] | 34.6 | 0 | 9 | 0 (0) |
| +2 min, anyway | current | 0.30 | 602 | 601 | 45.6% [41.6%, 49.6%] | +0.036 [-0.054, +0.129] [-0.065, +0.135] | 38.9 | 0 | 9 | 0 (0) |
| +2 min, anyway | current | 0.60 | 602 | 601 | 45.6% [41.6%, 49.6%] | +0.009 [-0.084, +0.100] [-0.100, +0.107] | 46.6 | 0 | 9 | 0 (0) |
| +2 min, zone only | current | 0.13 | 457 | 456 | 42.1% [37.7%, 46.7%] | -0.029 [-0.136, +0.079] [-0.148, +0.084] | 50.4 | 296 | 6 | 0 (0) |
| +2 min, zone only | current | 0.30 | 457 | 456 | 42.1% [37.7%, 46.7%] | -0.044 [-0.152, +0.063] [-0.165, +0.070] | 54.1 | 296 | 6 | 0 (0) |
| +2 min, zone only | current | 0.60 | 457 | 456 | 42.1% [37.7%, 46.7%] | -0.071 [-0.177, +0.032] [-0.188, +0.045] | 60.8 | 296 | 6 | 0 (0) |
| +5 min, anyway | current | 0.13 | 572 | 571 | 46.2% [42.2%, 50.3%] | +0.067 [-0.028, +0.161] [-0.030, +0.167] | 17.0 | 0 | 8 | 0 (0) |
| +5 min, anyway | current | 0.30 | 572 | 571 | 46.2% [42.2%, 50.3%] | +0.051 [-0.043, +0.150] [-0.051, +0.149] | 18.8 | 0 | 8 | 0 (0) |
| +5 min, anyway | current | 0.60 | 572 | 571 | 46.2% [42.2%, 50.3%] | +0.024 [-0.073, +0.118] [-0.076, +0.124] | 25.4 | 0 | 8 | 0 (0) |
| +5 min, zone only | current | 0.13 | 393 | 392 | 44.4% [39.5%, 49.3%] | +0.024 [-0.090, +0.142] [-0.096, +0.144] | 22.5 | 501 | 11 | 0 (0) |
| +5 min, zone only | current | 0.30 | 393 | 392 | 44.4% [39.5%, 49.3%] | +0.009 [-0.104, +0.123] [-0.110, +0.128] | 25.5 | 501 | 11 | 0 (0) |
| +5 min, zone only | current | 0.60 | 393 | 392 | 44.4% [39.5%, 49.3%] | -0.017 [-0.131, +0.096] [-0.136, +0.102] | 32.4 | 501 | 11 | 0 (0) |
| main: next open | F1 | 0.13 | 290 | 289 | 45.7% [40.0%, 51.4%] | +0.054 [-0.077, +0.191] [-0.089, +0.182] | 13.6 | 0 | 7 | 0 (0) |
| main: next open | F1 | 0.30 | 290 | 289 | 45.7% [40.0%, 51.4%] | +0.038 [-0.091, +0.168] [-0.101, +0.166] | 15.8 | 0 | 7 | 0 (0) |
| main: next open | F1 | 0.60 | 290 | 289 | 45.7% [40.0%, 51.4%] | +0.011 [-0.126, +0.142] [-0.134, +0.142] | 19.9 | 0 | 7 | 0 (0) |
| +1 candle, anyway | F1 | 0.13 | 291 | 290 | 44.5% [38.9%, 50.2%] | +0.025 [-0.105, +0.155] [-0.139, +0.177] | 20.7 | 0 | 7 | 0 (0) |
| +1 candle, anyway | F1 | 0.30 | 291 | 290 | 44.5% [38.9%, 50.2%] | +0.010 [-0.121, +0.139] [-0.155, +0.160] | 23.6 | 0 | 7 | 0 (0) |
| +1 candle, anyway | F1 | 0.60 | 291 | 290 | 44.5% [38.9%, 50.2%] | -0.018 [-0.148, +0.117] [-0.183, +0.129] | 28.6 | 0 | 7 | 0 (0) |
| +1 candle, zone only | F1 | 0.13 | 158 | 157 | 40.8% [33.4%, 48.6%] | -0.061 [-0.240, +0.118] [-0.245, +0.105] | 25.4 | 373 | 16 | 0 (0) |
| +1 candle, zone only | F1 | 0.30 | 158 | 157 | 40.8% [33.4%, 48.6%] | -0.076 [-0.254, +0.104] [-0.267, +0.093] | 26.4 | 373 | 16 | 0 (0) |
| +1 candle, zone only | F1 | 0.60 | 158 | 157 | 40.8% [33.4%, 48.6%] | -0.102 [-0.282, +0.078] [-0.291, +0.070] | 28.5 | 373 | 16 | 0 (0) |
| +1 candle, anyway, slot checked at decision | F1 | 0.13 | 254 | 253 | 44.7% [38.7%, 50.8%] | +0.029 [-0.117, +0.176] [-0.154, +0.195] | 27.0 | 0 | 10 | 0 (0) |
| +1 candle, anyway, slot checked at decision | F1 | 0.30 | 254 | 253 | 44.7% [38.7%, 50.8%] | +0.014 [-0.133, +0.154] [-0.169, +0.178] | 29.4 | 0 | 10 | 0 (0) |
| +1 candle, anyway, slot checked at decision | F1 | 0.60 | 254 | 253 | 44.7% [38.7%, 50.8%] | -0.013 [-0.152, +0.127] [-0.197, +0.155] | 33.6 | 0 | 10 | 0 (0) |
| +1 candle, zone only, slot checked at decision | F1 | 0.13 | 155 | 154 | 40.3% [32.8%, 48.2%] | -0.073 [-0.255, +0.109] [-0.262, +0.096] | 24.3 | 337 | 15 | 0 (0) |
| +1 candle, zone only, slot checked at decision | F1 | 0.30 | 155 | 154 | 40.3% [32.8%, 48.2%] | -0.088 [-0.270, +0.095] [-0.277, +0.083] | 25.4 | 337 | 15 | 0 (0) |
| +1 candle, zone only, slot checked at decision | F1 | 0.60 | 155 | 154 | 40.3% [32.8%, 48.2%] | -0.114 [-0.295, +0.068] [-0.309, +0.055] | 27.4 | 337 | 15 | 0 (0) |
| +1 min (measured, rounded up), anyway | F1 | 0.13 | 282 | 281 | 44.5% [38.8%, 50.3%] | +0.026 [-0.108, +0.165] [-0.116, +0.151] | 19.2 | 0 | 10 | 0 (0) |
| +1 min (measured, rounded up), anyway | F1 | 0.30 | 282 | 281 | 44.5% [38.8%, 50.3%] | +0.010 [-0.124, +0.144] [-0.136, +0.134] | 21.4 | 0 | 10 | 0 (0) |
| +1 min (measured, rounded up), anyway | F1 | 0.60 | 282 | 281 | 44.5% [38.8%, 50.3%] | -0.017 [-0.157, +0.120] [-0.160, +0.109] | 25.2 | 0 | 10 | 0 (0) |
| +1 min (measured, rounded up), zone only | F1 | 0.13 | 238 | 237 | 43.5% [37.3%, 49.8%] | +0.002 [-0.145, +0.151] [-0.159, +0.143] | 31.9 | 85 | 8 | 0 (0) |
| +1 min (measured, rounded up), zone only | F1 | 0.30 | 238 | 237 | 43.5% [37.3%, 49.8%] | -0.012 [-0.159, +0.135] [-0.174, +0.126] | 33.7 | 85 | 8 | 0 (0) |
| +1 min (measured, rounded up), zone only | F1 | 0.60 | 238 | 237 | 43.5% [37.3%, 49.8%] | -0.038 [-0.185, +0.110] [-0.203, +0.105] | 36.9 | 85 | 8 | 0 (0) |
| +2 min, anyway | F1 | 0.13 | 277 | 276 | 45.7% [39.9%, 51.5%] | +0.053 [-0.083, +0.188] [-0.096, +0.189] | 16.2 | 0 | 8 | 0 (0) |
| +2 min, anyway | F1 | 0.30 | 277 | 276 | 45.7% [39.9%, 51.5%] | +0.038 [-0.097, +0.174] [-0.114, +0.174] | 17.4 | 0 | 8 | 0 (0) |
| +2 min, anyway | F1 | 0.60 | 277 | 276 | 45.7% [39.9%, 51.5%] | +0.011 [-0.125, +0.147] [-0.143, +0.145] | 21.0 | 0 | 8 | 0 (0) |
| +2 min, zone only | F1 | 0.13 | 208 | 207 | 41.5% [35.0%, 48.4%] | -0.043 [-0.201, +0.115] [-0.227, +0.123] | 33.5 | 141 | 6 | 0 (0) |
| +2 min, zone only | F1 | 0.30 | 208 | 207 | 41.5% [35.0%, 48.4%] | -0.058 [-0.215, +0.100] [-0.241, +0.103] | 35.1 | 141 | 6 | 0 (0) |
| +2 min, zone only | F1 | 0.60 | 208 | 207 | 41.5% [35.0%, 48.4%] | -0.083 [-0.240, +0.074] [-0.267, +0.083] | 38.0 | 141 | 6 | 0 (0) |
| +5 min, anyway | F1 | 0.13 | 267 | 266 | 45.1% [39.2%, 51.1%] | +0.040 [-0.100, +0.181] [-0.119, +0.183] | 22.3 | 0 | 6 | 0 (0) |
| +5 min, anyway | F1 | 0.30 | 267 | 266 | 45.1% [39.2%, 51.1%] | +0.025 [-0.115, +0.165] [-0.136, +0.173] | 24.3 | 0 | 6 | 0 (0) |
| +5 min, anyway | F1 | 0.60 | 267 | 266 | 45.1% [39.2%, 51.1%] | -0.003 [-0.143, +0.137] [-0.169, +0.149] | 27.7 | 0 | 6 | 0 (0) |
| +5 min, zone only | F1 | 0.13 | 179 | 178 | 43.8% [36.7%, 51.2%] | +0.010 [-0.160, +0.181] [-0.173, +0.181] | 15.0 | 226 | 10 | 0 (0) |
| +5 min, zone only | F1 | 0.30 | 179 | 178 | 43.8% [36.7%, 51.2%] | -0.005 [-0.175, +0.167] [-0.190, +0.165] | 17.0 | 226 | 10 | 0 (0) |
| +5 min, zone only | F1 | 0.60 | 179 | 178 | 43.8% [36.7%, 51.2%] | -0.031 [-0.201, +0.139] [-0.212, +0.140] | 20.4 | 226 | 10 | 0 (0) |
| main: next open | F2 | 0.13 | 222 | 222 | 45.9% [39.5%, 52.5%] | +0.060 [-0.089, +0.208] [-0.089, +0.189] | 11.5 | 0 | 3 | 0 (0) |
| main: next open | F2 | 0.30 | 222 | 222 | 45.9% [39.5%, 52.5%] | +0.045 [-0.103, +0.201] [-0.103, +0.174] | 12.7 | 0 | 3 | 0 (0) |
| main: next open | F2 | 0.60 | 222 | 222 | 45.9% [39.5%, 52.5%] | +0.018 [-0.130, +0.175] [-0.134, +0.148] | 15.6 | 0 | 3 | 0 (0) |
| +1 candle, anyway | F2 | 0.13 | 228 | 228 | 41.2% [35.0%, 47.7%] | -0.051 [-0.204, +0.094] [-0.240, +0.116] | 29.2 | 0 | 3 | 0 (0) |
| +1 candle, anyway | F2 | 0.30 | 228 | 228 | 41.2% [35.0%, 47.7%] | -0.066 [-0.219, +0.086] [-0.254, +0.103] | 32.3 | 0 | 3 | 0 (0) |
| +1 candle, anyway | F2 | 0.60 | 228 | 228 | 41.2% [35.0%, 47.7%] | -0.094 [-0.241, +0.059] [-0.284, +0.074] | 37.7 | 0 | 3 | 0 (0) |
| +1 candle, zone only | F2 | 0.13 | 110 | 110 | 40.0% [31.3%, 49.3%] | -0.079 [-0.290, +0.135] [-0.290, +0.111] | 17.6 | 288 | 12 | 0 (0) |
| +1 candle, zone only | F2 | 0.30 | 110 | 110 | 40.0% [31.3%, 49.3%] | -0.093 [-0.305, +0.121] [-0.303, +0.101] | 18.5 | 288 | 12 | 0 (0) |
| +1 candle, zone only | F2 | 0.60 | 110 | 110 | 40.0% [31.3%, 49.3%] | -0.118 [-0.329, +0.097] [-0.328, +0.077] | 20.2 | 288 | 12 | 0 (0) |
| +1 candle, anyway, slot checked at decision | F2 | 0.13 | 194 | 194 | 42.8% [36.0%, 49.8%] | -0.014 [-0.183, +0.153] [-0.214, +0.168] | 22.0 | 0 | 4 | 0 (0) |
| +1 candle, anyway, slot checked at decision | F2 | 0.30 | 194 | 194 | 42.8% [36.0%, 49.8%] | -0.030 [-0.196, +0.137] [-0.232, +0.156] | 24.0 | 0 | 4 | 0 (0) |
| +1 candle, anyway, slot checked at decision | F2 | 0.60 | 194 | 194 | 42.8% [36.0%, 49.8%] | -0.057 [-0.214, +0.110] [-0.262, +0.132] | 27.4 | 0 | 4 | 0 (0) |
| +1 candle, zone only, slot checked at decision | F2 | 0.13 | 106 | 106 | 40.6% [31.7%, 50.1%] | -0.066 [-0.286, +0.156] [-0.289, +0.141] | 16.9 | 267 | 11 | 0 (0) |
| +1 candle, zone only, slot checked at decision | F2 | 0.30 | 106 | 106 | 40.6% [31.7%, 50.1%] | -0.080 [-0.301, +0.140] [-0.303, +0.123] | 17.8 | 267 | 11 | 0 (0) |
| +1 candle, zone only, slot checked at decision | F2 | 0.60 | 106 | 106 | 40.6% [31.7%, 50.1%] | -0.105 [-0.323, +0.117] [-0.324, +0.098] | 19.4 | 267 | 11 | 0 (0) |
| +1 min (measured, rounded up), anyway | F2 | 0.13 | 217 | 217 | 45.2% [38.7%, 51.8%] | +0.042 [-0.109, +0.202] [-0.114, +0.176] | 15.4 | 0 | 3 | 0 (0) |
| +1 min (measured, rounded up), anyway | F2 | 0.30 | 217 | 217 | 45.2% [38.7%, 51.8%] | +0.027 [-0.125, +0.178] [-0.131, +0.163] | 17.5 | 0 | 3 | 0 (0) |
| +1 min (measured, rounded up), anyway | F2 | 0.60 | 217 | 217 | 45.2% [38.7%, 51.8%] | +0.000 [-0.152, +0.153] [-0.159, +0.138] | 21.2 | 0 | 3 | 0 (0) |
| +1 min (measured, rounded up), zone only | F2 | 0.13 | 185 | 185 | 44.9% [37.9%, 52.1%] | +0.035 [-0.129, +0.200] [-0.138, +0.185] | 20.4 | 63 | 3 | 0 (0) |
| +1 min (measured, rounded up), zone only | F2 | 0.30 | 185 | 185 | 44.9% [37.9%, 52.1%] | +0.021 [-0.143, +0.185] [-0.155, +0.175] | 21.5 | 63 | 3 | 0 (0) |
| +1 min (measured, rounded up), zone only | F2 | 0.60 | 185 | 185 | 44.9% [37.9%, 52.1%] | -0.004 [-0.168, +0.162] [-0.182, +0.148] | 23.6 | 63 | 3 | 0 (0) |
| +2 min, anyway | F2 | 0.13 | 216 | 216 | 47.2% [40.7%, 53.9%] | +0.089 [-0.072, +0.242] [-0.077, +0.231] | 12.9 | 0 | 3 | 0 (0) |
| +2 min, anyway | F2 | 0.30 | 216 | 216 | 47.2% [40.7%, 53.9%] | +0.074 [-0.078, +0.228] [-0.095, +0.215] | 14.1 | 0 | 3 | 0 (0) |
| +2 min, anyway | F2 | 0.60 | 216 | 216 | 47.2% [40.7%, 53.9%] | +0.048 [-0.105, +0.201] [-0.119, +0.189] | 17.0 | 0 | 3 | 0 (0) |
| +2 min, zone only | F2 | 0.13 | 161 | 161 | 43.5% [36.1%, 51.2%] | +0.002 [-0.172, +0.178] [-0.202, +0.184] | 24.0 | 107 | 1 | 0 (0) |
| +2 min, zone only | F2 | 0.30 | 161 | 161 | 43.5% [36.1%, 51.2%] | -0.012 [-0.187, +0.163] [-0.215, +0.169] | 25.1 | 107 | 1 | 0 (0) |
| +2 min, zone only | F2 | 0.60 | 161 | 161 | 43.5% [36.1%, 51.2%] | -0.038 [-0.213, +0.139] [-0.241, +0.142] | 27.7 | 107 | 1 | 0 (0) |
| +5 min, anyway | F2 | 0.13 | 209 | 209 | 46.9% [40.2%, 53.7%] | +0.082 [-0.075, +0.239] [-0.099, +0.249] | 20.6 | 0 | 3 | 0 (0) |
| +5 min, anyway | F2 | 0.30 | 209 | 209 | 46.9% [40.2%, 53.7%] | +0.066 [-0.090, +0.224] [-0.125, +0.232] | 22.2 | 0 | 3 | 0 (0) |
| +5 min, anyway | F2 | 0.60 | 209 | 209 | 46.9% [40.2%, 53.7%] | +0.040 [-0.116, +0.197] [-0.151, +0.210] | 25.0 | 0 | 3 | 0 (0) |
| +5 min, zone only | F2 | 0.13 | 135 | 135 | 45.2% [37.0%, 53.6%] | +0.042 [-0.149, +0.234] [-0.160, +0.216] | 16.7 | 160 | 5 | 0 (0) |
| +5 min, zone only | F2 | 0.30 | 135 | 135 | 45.2% [37.0%, 53.6%] | +0.028 [-0.164, +0.219] [-0.173, +0.205] | 17.7 | 160 | 5 | 0 (0) |
| +5 min, zone only | F2 | 0.60 | 135 | 135 | 45.2% [37.0%, 53.6%] | +0.003 [-0.191, +0.194] [-0.198, +0.176] | 19.5 | 160 | 5 | 0 (0) |

#### Whole period

| entry | variant | cost | taken | closed | win rate [95% Wilson] | avg net R [95% trades] [95% days] | max DD R | skipped: outside zone | skipped: closed at entry | not settled (of which M1 does not add up) |
|---|---|---|---|---|---|---|---|---|---|---|
| main: next open | current | 0.13 | 1907 | 1906 | 45.2% [43.0%, 47.4%] | +0.042 [-0.008, +0.094] [-0.012, +0.096] | 34.6 | 0 | 22 | 0 (0) |
| main: next open | current | 0.30 | 1907 | 1906 | 45.2% [43.0%, 47.4%] | +0.029 [-0.024, +0.082] [-0.026, +0.082] | 37.7 | 0 | 22 | 0 (0) |
| main: next open | current | 0.60 | 1907 | 1906 | 45.2% [43.0%, 47.4%] | +0.006 [-0.046, +0.057] [-0.051, +0.060] | 50.7 | 0 | 22 | 0 (0) |
| +1 candle, anyway | current | 0.13 | 2043 | 2042 | 44.8% [42.7%, 47.0%] | +0.034 [-0.016, +0.084] [-0.023, +0.093] | 49.3 | 0 | 36 | 0 (0) |
| +1 candle, anyway | current | 0.30 | 2043 | 2042 | 44.8% [42.7%, 47.0%] | +0.020 [-0.030, +0.070] [-0.039, +0.079] | 61.2 | 0 | 36 | 0 (0) |
| +1 candle, anyway | current | 0.60 | 2043 | 2042 | 44.8% [42.7%, 47.0%] | -0.004 [-0.054, +0.046] [-0.062, +0.055] | 82.2 | 0 | 36 | 0 (0) |
| +1 candle, zone only | current | 0.13 | 1024 | 1023 | 45.2% [42.1%, 48.2%] | +0.042 [-0.030, +0.113] [-0.031, +0.112] | 23.7 | 2640 | 56 | 0 (0) |
| +1 candle, zone only | current | 0.30 | 1024 | 1023 | 45.2% [42.1%, 48.2%] | +0.029 [-0.044, +0.101] [-0.042, +0.099] | 26.0 | 2640 | 56 | 0 (0) |
| +1 candle, zone only | current | 0.60 | 1024 | 1023 | 45.2% [42.1%, 48.2%] | +0.006 [-0.066, +0.077] [-0.064, +0.077] | 36.9 | 2640 | 56 | 0 (0) |
| +1 candle, anyway, slot checked at decision | current | 0.13 | 1711 | 1710 | 44.9% [42.6%, 47.3%] | +0.037 [-0.018, +0.091] [-0.028, +0.099] | 43.9 | 0 | 36 | 0 (0) |
| +1 candle, anyway, slot checked at decision | current | 0.30 | 1711 | 1710 | 44.9% [42.6%, 47.3%] | +0.023 [-0.032, +0.077] [-0.041, +0.087] | 47.7 | 0 | 36 | 0 (0) |
| +1 candle, anyway, slot checked at decision | current | 0.60 | 1711 | 1710 | 44.9% [42.6%, 47.3%] | -0.001 [-0.056, +0.053] [-0.065, +0.063] | 55.6 | 0 | 36 | 0 (0) |
| +1 candle, zone only, slot checked at decision | current | 0.13 | 1007 | 1006 | 45.1% [42.1%, 48.2%] | +0.041 [-0.030, +0.114] [-0.031, +0.112] | 27.4 | 2311 | 54 | 0 (0) |
| +1 candle, zone only, slot checked at decision | current | 0.30 | 1007 | 1006 | 45.1% [42.1%, 48.2%] | +0.028 [-0.044, +0.099] [-0.046, +0.101] | 30.4 | 2311 | 54 | 0 (0) |
| +1 candle, zone only, slot checked at decision | current | 0.60 | 1007 | 1006 | 45.1% [42.1%, 48.2%] | +0.006 [-0.068, +0.077] [-0.067, +0.077] | 38.1 | 2311 | 54 | 0 (0) |
| +1 min (measured, rounded up), anyway | current | 0.13 | 1915 | 1914 | 44.6% [42.4%, 46.8%] | +0.028 [-0.023, +0.081] [-0.027, +0.081] | 43.0 | 0 | 30 | 2 (2) |
| +1 min (measured, rounded up), anyway | current | 0.30 | 1915 | 1914 | 44.6% [42.4%, 46.8%] | +0.015 [-0.037, +0.067] [-0.040, +0.067] | 46.6 | 0 | 30 | 2 (2) |
| +1 min (measured, rounded up), anyway | current | 0.60 | 1915 | 1914 | 44.6% [42.4%, 46.8%] | -0.009 [-0.062, +0.042] [-0.062, +0.045] | 61.7 | 0 | 30 | 2 (2) |
| +1 min (measured, rounded up), zone only | current | 0.13 | 1622 | 1621 | 44.0% [41.6%, 46.4%] | +0.014 [-0.042, +0.069] [-0.044, +0.072] | 46.7 | 635 | 29 | 3 (3) |
| +1 min (measured, rounded up), zone only | current | 0.30 | 1622 | 1621 | 44.0% [41.6%, 46.4%] | +0.001 [-0.055, +0.058] [-0.057, +0.058] | 51.2 | 635 | 29 | 3 (3) |
| +1 min (measured, rounded up), zone only | current | 0.60 | 1622 | 1621 | 44.0% [41.6%, 46.4%] | -0.022 [-0.078, +0.034] [-0.082, +0.036] | 77.6 | 635 | 29 | 3 (3) |
| +2 min, anyway | current | 0.13 | 1881 | 1880 | 44.6% [42.4%, 46.9%] | +0.030 [-0.023, +0.082] [-0.028, +0.087] | 43.3 | 0 | 24 | 2 (2) |
| +2 min, anyway | current | 0.30 | 1881 | 1880 | 44.6% [42.4%, 46.9%] | +0.016 [-0.037, +0.068] [-0.044, +0.073] | 46.8 | 0 | 24 | 2 (2) |
| +2 min, anyway | current | 0.60 | 1881 | 1880 | 44.6% [42.4%, 46.9%] | -0.007 [-0.060, +0.046] [-0.065, +0.051] | 60.1 | 0 | 24 | 2 (2) |
| +2 min, zone only | current | 0.13 | 1478 | 1477 | 43.3% [40.8%, 45.8%] | -0.003 [-0.063, +0.057] [-0.065, +0.057] | 66.2 | 931 | 20 | 7 (7) |
| +2 min, zone only | current | 0.30 | 1478 | 1477 | 43.3% [40.8%, 45.8%] | -0.016 [-0.075, +0.042] [-0.077, +0.045] | 79.9 | 931 | 20 | 7 (7) |
| +2 min, zone only | current | 0.60 | 1478 | 1477 | 43.3% [40.8%, 45.8%] | -0.039 [-0.098, +0.022] [-0.101, +0.022] | 103.9 | 931 | 20 | 7 (7) |
| +5 min, anyway | current | 0.13 | 1810 | 1809 | 46.0% [43.7%, 48.3%] | +0.061 [+0.007, +0.115] [+0.003, +0.117] | 31.0 | 0 | 23 | 4 (4) |
| +5 min, anyway | current | 0.30 | 1810 | 1809 | 46.0% [43.7%, 48.3%] | +0.048 [-0.004, +0.102] [-0.008, +0.105] | 35.0 | 0 | 23 | 4 (4) |
| +5 min, anyway | current | 0.60 | 1810 | 1809 | 46.0% [43.7%, 48.3%] | +0.024 [-0.029, +0.078] [-0.033, +0.081] | 46.1 | 0 | 23 | 4 (4) |
| +5 min, zone only | current | 0.13 | 1281 | 1280 | 44.8% [42.1%, 47.6%] | +0.034 [-0.031, +0.098] [-0.033, +0.098] | 27.8 | 1504 | 29 | 4 (4) |
| +5 min, zone only | current | 0.30 | 1281 | 1280 | 44.8% [42.1%, 47.6%] | +0.021 [-0.044, +0.084] [-0.043, +0.087] | 35.9 | 1504 | 29 | 4 (4) |
| +5 min, zone only | current | 0.60 | 1281 | 1280 | 44.8% [42.1%, 47.6%] | -0.002 [-0.065, +0.062] [-0.069, +0.064] | 51.2 | 1504 | 29 | 4 (4) |
| main: next open | F1 | 0.13 | 954 | 953 | 44.2% [41.1%, 47.3%] | +0.018 [-0.055, +0.090] [-0.060, +0.090] | 27.9 | 0 | 14 | 0 (0) |
| main: next open | F1 | 0.30 | 954 | 953 | 44.2% [41.1%, 47.3%] | +0.005 [-0.068, +0.079] [-0.074, +0.079] | 33.9 | 0 | 14 | 0 (0) |
| main: next open | F1 | 0.60 | 954 | 953 | 44.2% [41.1%, 47.3%] | -0.018 [-0.091, +0.054] [-0.097, +0.057] | 51.6 | 0 | 14 | 0 (0) |
| +1 candle, anyway | F1 | 0.13 | 985 | 984 | 45.2% [42.1%, 48.3%] | +0.042 [-0.031, +0.114] [-0.039, +0.121] | 37.8 | 0 | 15 | 0 (0) |
| +1 candle, anyway | F1 | 0.30 | 985 | 984 | 45.2% [42.1%, 48.3%] | +0.029 [-0.044, +0.103] [-0.054, +0.108] | 42.3 | 0 | 15 | 0 (0) |
| +1 candle, anyway | F1 | 0.60 | 985 | 984 | 45.2% [42.1%, 48.3%] | +0.005 [-0.068, +0.078] [-0.080, +0.085] | 50.4 | 0 | 15 | 0 (0) |
| +1 candle, zone only | F1 | 0.13 | 506 | 505 | 42.2% [37.9%, 46.5%] | -0.028 [-0.125, +0.072] [-0.129, +0.068] | 43.9 | 1197 | 34 | 0 (0) |
| +1 candle, zone only | F1 | 0.30 | 506 | 505 | 42.2% [37.9%, 46.5%] | -0.040 [-0.140, +0.061] [-0.143, +0.059] | 46.2 | 1197 | 34 | 0 (0) |
| +1 candle, zone only | F1 | 0.60 | 506 | 505 | 42.2% [37.9%, 46.5%] | -0.062 [-0.164, +0.037] [-0.166, +0.036] | 50.3 | 1197 | 34 | 0 (0) |
| +1 candle, anyway, slot checked at decision | F1 | 0.13 | 839 | 838 | 45.6% [42.2%, 49.0%] | +0.050 [-0.028, +0.129] [-0.043, +0.135] | 32.9 | 0 | 16 | 0 (0) |
| +1 candle, anyway, slot checked at decision | F1 | 0.30 | 839 | 838 | 45.6% [42.2%, 49.0%] | +0.037 [-0.040, +0.116] [-0.052, +0.122] | 36.6 | 0 | 16 | 0 (0) |
| +1 candle, anyway, slot checked at decision | F1 | 0.60 | 839 | 838 | 45.6% [42.2%, 49.0%] | +0.014 [-0.066, +0.094] [-0.074, +0.101] | 43.3 | 0 | 16 | 0 (0) |
| +1 candle, zone only, slot checked at decision | F1 | 0.13 | 497 | 496 | 42.5% [38.3%, 46.9%] | -0.019 [-0.121, +0.081] [-0.123, +0.082] | 45.3 | 1061 | 32 | 0 (0) |
| +1 candle, zone only, slot checked at decision | F1 | 0.30 | 497 | 496 | 42.5% [38.3%, 46.9%] | -0.032 [-0.133, +0.072] [-0.137, +0.070] | 47.5 | 1061 | 32 | 0 (0) |
| +1 candle, zone only, slot checked at decision | F1 | 0.60 | 497 | 496 | 42.5% [38.3%, 46.9%] | -0.054 [-0.154, +0.047] [-0.161, +0.049] | 51.6 | 1061 | 32 | 0 (0) |
| +1 min (measured, rounded up), anyway | F1 | 0.13 | 940 | 939 | 44.0% [40.8%, 47.2%] | +0.014 [-0.059, +0.088] [-0.060, +0.083] | 29.1 | 0 | 19 | 4 (4) |
| +1 min (measured, rounded up), anyway | F1 | 0.30 | 940 | 939 | 44.0% [40.8%, 47.2%] | +0.000 [-0.073, +0.075] [-0.074, +0.071] | 34.2 | 0 | 19 | 4 (4) |
| +1 min (measured, rounded up), anyway | F1 | 0.60 | 940 | 939 | 44.0% [40.8%, 47.2%] | -0.023 [-0.097, +0.054] [-0.098, +0.048] | 50.0 | 0 | 19 | 4 (4) |
| +1 min (measured, rounded up), zone only | F1 | 0.13 | 806 | 805 | 43.6% [40.2%, 47.1%] | +0.005 [-0.076, +0.087] [-0.077, +0.084] | 42.6 | 280 | 17 | 3 (3) |
| +1 min (measured, rounded up), zone only | F1 | 0.30 | 806 | 805 | 43.6% [40.2%, 47.1%] | -0.008 [-0.089, +0.072] [-0.090, +0.071] | 46.7 | 280 | 17 | 3 (3) |
| +1 min (measured, rounded up), zone only | F1 | 0.60 | 806 | 805 | 43.6% [40.2%, 47.1%] | -0.030 [-0.110, +0.052] [-0.113, +0.048] | 53.9 | 280 | 17 | 3 (3) |
| +2 min, anyway | F1 | 0.13 | 917 | 916 | 44.9% [41.7%, 48.1%] | +0.034 [-0.042, +0.109] [-0.048, +0.109] | 31.5 | 0 | 17 | 4 (4) |
| +2 min, anyway | F1 | 0.30 | 917 | 916 | 44.9% [41.7%, 48.1%] | +0.021 [-0.055, +0.098] [-0.059, +0.098] | 36.1 | 0 | 17 | 4 (4) |
| +2 min, anyway | F1 | 0.60 | 917 | 916 | 44.9% [41.7%, 48.1%] | -0.002 [-0.078, +0.073] [-0.081, +0.075] | 44.7 | 0 | 17 | 4 (4) |
| +2 min, zone only | F1 | 0.13 | 721 | 720 | 41.7% [38.1%, 45.3%] | -0.041 [-0.125, +0.043] [-0.127, +0.043] | 59.2 | 445 | 15 | 6 (6) |
| +2 min, zone only | F1 | 0.30 | 721 | 720 | 41.7% [38.1%, 45.3%] | -0.054 [-0.138, +0.032] [-0.140, +0.033] | 65.3 | 445 | 15 | 6 (6) |
| +2 min, zone only | F1 | 0.60 | 721 | 720 | 41.7% [38.1%, 45.3%] | -0.076 [-0.160, +0.010] [-0.165, +0.009] | 76.2 | 445 | 15 | 6 (6) |
| +5 min, anyway | F1 | 0.13 | 889 | 888 | 45.9% [42.7%, 49.2%] | +0.059 [-0.017, +0.134] [-0.023, +0.137] | 24.6 | 0 | 11 | 4 (4) |
| +5 min, anyway | F1 | 0.30 | 889 | 888 | 45.9% [42.7%, 49.2%] | +0.046 [-0.032, +0.121] [-0.037, +0.124] | 29.3 | 0 | 11 | 4 (4) |
| +5 min, anyway | F1 | 0.60 | 889 | 888 | 45.9% [42.7%, 49.2%] | +0.023 [-0.054, +0.099] [-0.063, +0.100] | 37.5 | 0 | 11 | 4 (4) |
| +5 min, zone only | F1 | 0.13 | 624 | 623 | 43.5% [39.7%, 47.4%] | +0.002 [-0.091, +0.096] [-0.093, +0.094] | 35.2 | 703 | 19 | 5 (5) |
| +5 min, zone only | F1 | 0.30 | 624 | 623 | 43.5% [39.7%, 47.4%] | -0.011 [-0.101, +0.083] [-0.109, +0.082] | 39.2 | 703 | 19 | 5 (5) |
| +5 min, zone only | F1 | 0.60 | 624 | 623 | 43.5% [39.7%, 47.4%] | -0.033 [-0.125, +0.061] [-0.130, +0.063] | 46.3 | 703 | 19 | 5 (5) |
| main: next open | F2 | 0.13 | 757 | 757 | 44.9% [41.4%, 48.5%] | +0.038 [-0.045, +0.121] [-0.044, +0.117] | 28.2 | 0 | 6 | 0 (0) |
| main: next open | F2 | 0.30 | 757 | 757 | 44.9% [41.4%, 48.5%] | +0.025 [-0.058, +0.105] [-0.058, +0.104] | 29.8 | 0 | 6 | 0 (0) |
| main: next open | F2 | 0.60 | 757 | 757 | 44.9% [41.4%, 48.5%] | +0.002 [-0.081, +0.086] [-0.080, +0.082] | 35.5 | 0 | 6 | 0 (0) |
| +1 candle, anyway | F2 | 0.13 | 779 | 779 | 44.2% [40.7%, 47.7%] | +0.017 [-0.064, +0.100] [-0.075, +0.105] | 54.1 | 0 | 7 | 0 (0) |
| +1 candle, anyway | F2 | 0.30 | 779 | 779 | 44.2% [40.7%, 47.7%] | +0.004 [-0.074, +0.085] [-0.088, +0.090] | 58.7 | 0 | 7 | 0 (0) |
| +1 candle, anyway | F2 | 0.60 | 779 | 779 | 44.2% [40.7%, 47.7%] | -0.019 [-0.100, +0.064] [-0.112, +0.071] | 66.8 | 0 | 7 | 0 (0) |
| +1 candle, zone only | F2 | 0.13 | 385 | 385 | 41.8% [37.0%, 46.8%] | -0.035 [-0.150, +0.081] [-0.150, +0.078] | 36.7 | 949 | 26 | 0 (0) |
| +1 candle, zone only | F2 | 0.30 | 385 | 385 | 41.8% [37.0%, 46.8%] | -0.047 [-0.162, +0.068] [-0.164, +0.062] | 38.6 | 949 | 26 | 0 (0) |
| +1 candle, zone only | F2 | 0.60 | 385 | 385 | 41.8% [37.0%, 46.8%] | -0.068 [-0.184, +0.047] [-0.187, +0.045] | 42.0 | 949 | 26 | 0 (0) |
| +1 candle, anyway, slot checked at decision | F2 | 0.13 | 667 | 667 | 44.7% [40.9%, 48.5%] | +0.029 [-0.058, +0.120] [-0.070, +0.123] | 44.0 | 0 | 7 | 0 (0) |
| +1 candle, anyway, slot checked at decision | F2 | 0.30 | 667 | 667 | 44.7% [40.9%, 48.5%] | +0.016 [-0.073, +0.104] [-0.083, +0.111] | 47.1 | 0 | 7 | 0 (0) |
| +1 candle, anyway, slot checked at decision | F2 | 0.60 | 667 | 667 | 44.7% [40.9%, 48.5%] | -0.007 [-0.095, +0.082] [-0.104, +0.086] | 52.7 | 0 | 7 | 0 (0) |
| +1 candle, zone only, slot checked at decision | F2 | 0.13 | 378 | 378 | 42.6% [37.7%, 47.6%] | -0.017 [-0.133, +0.100] [-0.135, +0.096] | 35.0 | 863 | 24 | 0 (0) |
| +1 candle, zone only, slot checked at decision | F2 | 0.30 | 378 | 378 | 42.6% [37.7%, 47.6%] | -0.029 [-0.145, +0.086] [-0.148, +0.081] | 36.8 | 863 | 24 | 0 (0) |
| +1 candle, zone only, slot checked at decision | F2 | 0.60 | 378 | 378 | 42.6% [37.7%, 47.6%] | -0.050 [-0.168, +0.068] [-0.170, +0.062] | 40.1 | 863 | 24 | 0 (0) |
| +1 min (measured, rounded up), anyway | F2 | 0.13 | 748 | 748 | 44.8% [41.3%, 48.4%] | +0.035 [-0.049, +0.116] [-0.046, +0.113] | 29.0 | 0 | 10 | 1 (1) |
| +1 min (measured, rounded up), anyway | F2 | 0.30 | 748 | 748 | 44.8% [41.3%, 48.4%] | +0.022 [-0.062, +0.104] [-0.061, +0.097] | 33.0 | 0 | 10 | 1 (1) |
| +1 min (measured, rounded up), anyway | F2 | 0.60 | 748 | 748 | 44.8% [41.3%, 48.4%] | -0.001 [-0.086, +0.084] [-0.082, +0.076] | 40.2 | 0 | 10 | 1 (1) |
| +1 min (measured, rounded up), zone only | F2 | 0.13 | 639 | 639 | 44.0% [40.2%, 47.8%] | +0.016 [-0.075, +0.107] [-0.070, +0.098] | 30.3 | 228 | 10 | 2 (2) |
| +1 min (measured, rounded up), zone only | F2 | 0.30 | 639 | 639 | 44.0% [40.2%, 47.8%] | +0.004 [-0.084, +0.093] [-0.085, +0.086] | 33.2 | 228 | 10 | 2 (2) |
| +1 min (measured, rounded up), zone only | F2 | 0.60 | 639 | 639 | 44.0% [40.2%, 47.8%] | -0.018 [-0.109, +0.074] [-0.104, +0.064] | 38.1 | 228 | 10 | 2 (2) |
| +2 min, anyway | F2 | 0.13 | 740 | 740 | 45.8% [42.3%, 49.4%] | +0.056 [-0.029, +0.141] [-0.031, +0.138] | 29.6 | 0 | 7 | 1 (1) |
| +2 min, anyway | F2 | 0.30 | 740 | 740 | 45.8% [42.3%, 49.4%] | +0.043 [-0.041, +0.128] [-0.043, +0.124] | 31.1 | 0 | 7 | 1 (1) |
| +2 min, anyway | F2 | 0.60 | 740 | 740 | 45.8% [42.3%, 49.4%] | +0.021 [-0.063, +0.106] [-0.066, +0.102] | 34.2 | 0 | 7 | 1 (1) |
| +2 min, zone only | F2 | 0.13 | 570 | 570 | 42.8% [38.8%, 46.9%] | -0.014 [-0.108, +0.084] [-0.111, +0.079] | 46.5 | 361 | 5 | 2 (2) |
| +2 min, zone only | F2 | 0.30 | 570 | 570 | 42.8% [38.8%, 46.9%] | -0.027 [-0.124, +0.067] [-0.123, +0.069] | 51.1 | 361 | 5 | 2 (2) |
| +2 min, zone only | F2 | 0.60 | 570 | 570 | 42.8% [38.8%, 46.9%] | -0.049 [-0.146, +0.046] [-0.147, +0.045] | 59.7 | 361 | 5 | 2 (2) |
| +5 min, anyway | F2 | 0.13 | 712 | 712 | 47.1% [43.4%, 50.7%] | +0.088 [+0.005, +0.170] [-0.000, +0.172] | 20.6 | 0 | 6 | 1 (1) |
| +5 min, anyway | F2 | 0.30 | 712 | 712 | 47.1% [43.4%, 50.7%] | +0.075 [-0.008, +0.160] [-0.013, +0.158] | 22.8 | 0 | 6 | 1 (1) |
| +5 min, anyway | F2 | 0.60 | 712 | 712 | 47.1% [43.4%, 50.7%] | +0.052 [-0.034, +0.137] [-0.038, +0.136] | 29.7 | 0 | 6 | 1 (1) |
| +5 min, zone only | F2 | 0.13 | 477 | 477 | 45.3% [40.9%, 49.8%] | +0.047 [-0.056, +0.154] [-0.059, +0.150] | 24.6 | 557 | 10 | 2 (2) |
| +5 min, zone only | F2 | 0.30 | 477 | 477 | 45.3% [40.9%, 49.8%] | +0.034 [-0.069, +0.138] [-0.071, +0.135] | 27.0 | 557 | 10 | 2 (2) |
| +5 min, zone only | F2 | 0.60 | 477 | 477 | 45.3% [40.9%, 49.8%] | +0.013 [-0.090, +0.115] [-0.094, +0.114] | 31.1 | 557 | 10 | 2 (2) |

## How this differs from the earlier zone-fill simulation

The earlier report (compare_rules, 2026-11-23, 'Симуляц') filled a limit order anywhere in the entry zone within the signal's 30 minutes, made a trade 'uncertain' instead of counting SL first, exited every trade after 96 candles, ignored the broker's closed hours inside a trade, and only as an extra view took one position at a time. This backtest enters at the next open, counts SL first, has no time exit, takes one position at a time throughout, and simulates the assumed broker hours.

| current, cost 0.30, one position at a time | closed | win rate | avg net R [95% trades] [95% days] | max DD R |
|---|---|---|---|---|
| earlier zone-fill view, whole | 1953 | 45.3% | +0.029 [-0.022, +0.081] [-0.024, +0.082] | 39.9 |
| earlier zone-fill view, last 30% | 630 | 45.7% | +0.038 [-0.051, +0.127] [-0.063, +0.132] | 39.9 |
| Phase 4 backtest, whole | 1906 | 45.2% | +0.029 [-0.024, +0.082] [-0.026, +0.082] | 37.7 |
| Phase 4 backtest, last 30% | 615 | 45.7% | +0.039 [-0.051, +0.130] [-0.061, +0.134] | 37.7 |

(The earlier rows are read from data/compare_rules/summary.json, the earlier run's own output.)

## Files

- `data/backtest_trades.csv`: 25494 rows, one per variant x period x signal (taken: fill, levels, exit, outcome, net R at every cost; skipped: the reason). `gap` is True when the exit candle opened beyond a level (rule 5), and `gap_side` says which: `stop` (exit at that open) or `target` (exit at the target price). The main tables count them as 'wins (gap)' and 'losses (gap)'.
- `data/backtest_summary.json`: the numbers above for the dashboard (no per-trade rows).
- Phase 4 'done when' (PLAN 8): engine tests pass (`backend/tests/test_backtest.py`: SL first when a candle touches both, no future candles used), and this M15 report exists.

Past results do not prove future profit. Not financial advice.

---

Note (2026-12-17): the live filter now uses `core.sessions.calendar_closed` (US summer time and gold's holidays); this
report describes the rule of 2026-11-24 (`pricecheck.probably_closed`). See docs/WEB.md "Market hours".
