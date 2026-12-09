# Smart Money Concepts: a pre-registered measurement of three SMC entry rules (Simulation)

Date: 2026-12-08. Workspace: C:\Users\msi\Desktop\tradepilot-phase0-2\research\2026-12-08-smc (outside the repository; the
repository's core modules were imported read-only; nothing in the repository's code or data was changed by this study).
Engine: Phase 4 (core/backtest.py), with a limit-order extension in this folder for K2 / K3. These are simulated trades on
Binance XAUUSDT perpetual candles: not the owner's trades, not broker fills, not financial advice. Past results do not prove
future profit. **This study does not change the live signal rule; any change is the owner's decision.**

## Plain-words reading
- **The request.** The owner sent a "9 Smart Money Concepts" roadmap (order blocks, fair value gaps, supply and demand zones,
  change of character, break of structure, liquidity pools, stop-loss hunting, false breakouts, kill zones, plus a kill-zone
  recipe: trend, Asian range, false breakout at the London open, trade with the trend) and asked for the signals to be as
  accurate as possible. SMC is popular but unproven, so the concepts go on the chart as view-only layers (other roles) and
  three SMC entry rules were measured here with the same pre-registered method, costs and gate as the earlier studies.
- **What was tested.** C0 = the current live rule (reference). K1 = the image's kill-zone false breakout. K2 = CHoCH + order
  block. K3 = BOS + fair value gap. Concepts 1, 2, 4 and 5 (order blocks, gaps, CHoCH, BOS) are inside K2 and K3; 8 and 9 (false
  breakouts, kill zones) inside K1. Liquidity pools (6) and stop-loss hunting (7) were tested only in one form: K1's sweep of
  the Asian-range high / low, which gave 5 in-sample trades. Equal highs / lows (BSL / SSL) and the previous day's high / low
  (PDH / PDL) are drawn on the chart but were not tested as rules, and neither were supply and demand zones (3) (the panel's
  existing zones show them on the chart). Everything was written down and frozen with SHA-256 at 2026-12-08 07:30:24 UTC,
  before any run on real candles.
- **Result: no SMC rule passed; none even reached the out-of-sample check.** In the first 70% (in-sample) all three lost
  money per trade at every cost (with the pre-registered M15 resolution of the fill candle). At cost 0.30: K1 -0.457 R on 5 trades, K2
  -0.140 R on 109, K3 -0.173 R on 36; C0
  +0.024 R on 1291. The pre-registered selection needed an in-sample day-block 95% lower
  bound above C0's (-0.042); K1 -1.041, K2 -0.393, K3 -0.579. So there were no
  finalists and the out-of-sample window was not opened for any SMC rule. Verdict: **K1, K2, K3: no pass (eliminated
  in-sample)**. C0's out-of-sample row (the Phase 4 reproduction): +0.039 R on 615 trades, 95%
  day-block [-0.060, +0.135]: **FAIL**, as before.
- **K1 and K2 lose before costs too, so the costs are not their problem; K3 is inconclusive.** With the pre-registered M15
  resolution of the fill candle (stop whenever that candle reaches it, target only on a close beyond it) the average gross R
  in-sample (cost 0) was K1 -0.40, K2 -0.09, K3 -0.08 (C0 +0.05); a 2R target needs more than one
  win in three (33.3%) before costs, and K2 won 30.3%, K3 30.6%, K1 1 of 5. The pre-registered M1 check
  (the fill candle replayed on one-minute candles; descriptive) keeps K1 and K2 negative (-0.457 and
  -0.162 R at cost 0.30) but turns K3 slightly positive: +0.030 R on 35 trades (13 won,
  37.1%, above its 36.1% breakeven), against C0's +0.028. K3's sign therefore rests on how a
  couple of its 36 trades are resolved; its interval ([-0.58, +0.26] on M15, [-0.44, +0.49] on M1) is wide
  either way and its lower bound far below the selection bar.
- **The kill-zone recipe almost never fires on gold with this definition.** In 34.7 weeks there were 173
  New York days with an Asian range. Of their 346 Asian highs and lows, the first pass came before London
  113 times, inside the London kill zone 44 times, after it 182 times and
  never 7 times. 29 London passes
  closed back inside (a false breakout); the H1 trend was sideways for 15 of them, and only 5 were against an
  up- or down-trend as the recipe requires. That is 5 trades (0.14 a week), 1 win.
- **Order blocks and gaps are plentiful, but many limits were never reached and the filled ones lost.** The M15 chart has
  about 64 BOS / CHoCH and 119 fair value gaps a week. K2's limit at the order block was not reached within
  4 hours for 80 of 206 setups (39%), K3's at the gap for 47 of 87 (54%; 43% of both rules' setups); when the
  price did come back, it went on through to the stop more often than to 2R. Drawn afterwards on a chart such zones look convincing; as a rule fixed in advance they showed no
  edge here.
- **The newest two weeks** (2026-11-23 to 2026-12-07; descriptive; K rules there are an addendum): C0 -0.048 R
  on 84 trades, K2 -0.228 R on 7, K3 +0.301 R on
  2, K1 no setup. Far too few trades to mean anything.
- **What it means.** No reason to change the live rule and no reason to log an SMC rule in shadow (a rule eliminated
  in-sample is no candidate). The SMC chart layers stay view only: they explain what traders look at; they are not signals.
  The current rule has not shown an edge either: it failed the gate again and stays experimental. The owner asked for signals
  as accurate as possible. Measured by the average net R per trade (win rates are not comparable across targets: breakeven at
  0.30 is 43.9% for C0 and about 34.9%-36.3% for the 2R rules), on this evidence K1 and K2 would make the
  signals worse, and K3 is unproven either way (negative on the M15 rule, slightly positive on M1, 36 trades). None did
  better than the current rule at the selection step.
- **Small account.** At 0.01 lot (assumed 1 oz) the median stop distance (all closed trades, before costs) is $14.31 for
  C0 in-sample ($11.45 out-of-sample), $7.12 for K1, $7.89 for K2 and $3.58 for K3 (in-sample).
  A different measure: with C0's out-of-sample trades a stop that was hit lost $11.75 at the median including the
  0.30 cost. The chance that $30 / $50 / $100 falls below $5 within 100 of those trades at a fixed 0.01 lot was
  76.3% / 64.5% / 40.3%; rules with a negative average are worse.

## What was pre-registered
`preregistration.md` (SHA-256 62845eeaddaba8cfe38aec8833c0e62dcc7a8f46c296eade605ae9d251889361) and `preregistration.json` (cea1b7a8670c4d7301a02c057e2fd07389d3e166efbb33015878035ea30e988b), frozen 2026-12-08 07:30:24 UTC
(`prereg.sha256`). In short:
- Data: saved Binance XAUUSDT M15 (33,332 candles) and M1 history (read-only, SHA-256 checked at every run); in-sample
  2025-12-11 08:00 to 2026-08-11 09:00 UTC (34.7 weeks); out-of-sample 2026-08-11 09:00 to 2026-11-23 13:00
  (14.9 weeks); fresh holdout 2026-11-23 13:00 to 2026-12-07 12:15 (2.0 weeks), the 2026-12-07
  study's fresh candles.
- Engine: Phase 4 (next-open entry for market setups, one position, SL first, assumed broker hours, costs 0.13 / 0.30 / 0.60
  USD/oz round trip). K2 / K3 use a limit-order extension (valid 16 M15 candles, replaced by a newer setup, cancelled when a
  candle opens at or beyond the stop, TP inside the fill candle only on a close beyond it); with an always-marketable limit it
  reproduces the engine exactly (tested).
- Objects: swings k = 2 (`core/structure.find_swings`, usable from `confirmed_at`), ATR(14) M15, breaks (BOS / CHoCH), order
  blocks, FVGs (min 0.1 ATR), Asian range (New York 20:00-00:00), sweeps (close back within 2 candles), kill zones (New York
  time, US summer time from `core/sessions.py`), H1 trend = `structure_at` on H1 swings. Every object carries known_at and a
  rule uses it only when known_at <= the decision.
- Rules (no parameter tuned): K1 kill-zone false breakout (London sweep of the Asian low in an H1 up-trend -> BUY, of the
  Asian high in a down-trend -> SELL; market entry at the next M15 open; SL beyond the sweep extreme + 0.1 ATR; TP 2R; at most
  one per New York day). K2 M15 CHoCH in the H1 trend direction with an order block; limit at the block's near edge; SL beyond
  its far side + 0.1 ATR; TP 2R. K3 M15 BOS with the H1 trend; limit at the near edge of the newest open FVG inside the break's
  leg; SL beyond the gap + 0.1 ATR; TP 2R.
- Selection: candidates whose in-sample day-block 95% lower bound of average net R at cost 0.30 is strictly above C0's; at
  most 3. Gate (out-of-sample, cost 0.30): at least 100 closed trades, average net R > 0 and day-block lower bound > 0. Fresh
  holdout descriptive only. K1 was declared unable to pass by construction (at most one trade a day: below 100 trades in 14.9
  weeks).

## In-sample (all rules, all costs)
| id | cost | setups | closed trades | win rate [Wilson 95%] | avg net R | 95% day-block | max DD (R) | trades/week | PF | total R |
|---|---|---|---|---|---|---|---|---|---|---|
| C0 | 0.13 | 5040 | 1291 | 44.9% [42.2, 47.6] | +0.0364 | [-0.0291, +0.1019] | 34.6 | 37.2 | 1.07 | +47.0 |
| C0 | 0.30 | 5040 | 1291 | 44.9% [42.2, 47.6] | +0.0241 | [-0.0420, +0.0902] | 36.6 | 37.2 | 1.04 | +31.1 |
| C0 | 0.60 | 5040 | 1291 | 44.9% [42.2, 47.6] | +0.0025 | [-0.0638, +0.0686] | 46.6 | 37.2 | 1.00 | +3.2 |
| K1 | 0.13 | 5 | 5 | 20.0% [3.6, 62.5] | -0.4246 | [-1.0178, +0.7560] | 4.1 | 0.1 | 0.48 | -2.1 |
| K1 | 0.30 | 5 | 5 | 20.0% [3.6, 62.5] | -0.4567 | [-1.0410, +0.6985] | 4.1 | 0.1 | 0.45 | -2.3 |
| K1 | 0.60 | 5 | 5 | 20.0% [3.6, 62.5] | -0.5134 | [-1.0820, +0.5969] | 4.3 | 0.1 | 0.40 | -2.6 |
| K2 | 0.13 | 206 | 109 | 30.3% [22.4, 39.5] | -0.1125 | [-0.3637, +0.1538] | 17.0 | 3.1 | 0.84 | -12.3 |
| K2 | 0.30 | 206 | 109 | 30.3% [22.4, 39.5] | -0.1397 | [-0.3934, +0.1215] | 19.6 | 3.1 | 0.81 | -15.2 |
| K2 | 0.60 | 206 | 109 | 30.3% [22.4, 39.5] | -0.1877 | [-0.4403, +0.0846] | 24.2 | 3.1 | 0.76 | -20.5 |
| K3 | 0.13 | 87 | 36 | 30.6% [18.0, 46.9] | -0.1220 | [-0.5389, +0.3024] | 7.4 | 1.0 | 0.83 | -4.4 |
| K3 | 0.30 | 87 | 36 | 30.6% [18.0, 46.9] | -0.1726 | [-0.5790, +0.2597] | 8.0 | 1.0 | 0.77 | -6.2 |
| K3 | 0.60 | 87 | 36 | 30.6% [18.0, 46.9] | -0.2619 | [-0.6729, +0.1659] | 10.0 | 1.0 | 0.68 | -9.4 |

Breakeven win rate including costs at 0.30: C0 43.9%, K1 35.8%,
K2 34.9%, K3 36.3%. 95% intervals: 10,000 day-block bootstrap
resamples, seeds as pre-registered.

## Selection (frozen 2026-12-08 07:38:40 UTC, SHA-256 71b4df2e721c6c69a5cafa317a45767bbbcbf31f5ca97ed01c29cae7194ecfd0)
| id | in-sample day-block 95% lower bound at 0.30 | result |
|---|---|---|
| C0 | -0.0420 | reference |
| K1 | -1.0410 | not a finalist (below C0) |
| K2 | -0.3934 | not a finalist (below C0) |
| K3 | -0.5790 | not a finalist (below C0) |

No candidate beat C0, so there were no finalists and the out-of-sample window was not opened for K1, K2 or K3.

## Out-of-sample (run once, C0 only)
| id | cost | setups | closed trades | win rate [Wilson 95%] | avg net R | 95% day-block | max DD (R) | trades/week | PF | total R |
|---|---|---|---|---|---|---|---|---|---|---|
| C0 | 0.13 | 2334 | 615 | 45.7% [41.8, 49.6] | +0.0542 | [-0.0453, +0.1487] | 32.5 | 41.3 | 1.10 | +33.3 |
| C0 | 0.30 | 2334 | 615 | 45.7% [41.8, 49.6] | +0.0389 | [-0.0601, +0.1351] | 37.7 | 41.3 | 1.07 | +23.9 |
| C0 | 0.60 | 2334 | 615 | 45.7% [41.8, 49.6] | +0.0120 | [-0.0931, +0.1066] | 47.0 | 41.3 | 1.02 | +7.3 |

C0 reproduces Phase 4's published out-of-sample rows exactly (616 trades, 615 closed, 281 wins; +0.0542 / +0.0389 /
+0.0120 R). Gate at 0.30: at least 100 trades yes, average > 0
yes, day-block lower bound > 0 no: **C0 FAIL**
(reference only, as in every earlier study).

| rule | gate verdict |
|---|---|
| C0 | FAIL (reference) |
| K1 | no pass: eliminated in-sample (and could not reach 100 trades) |
| K2 | no pass: eliminated in-sample |
| K3 | no pass: eliminated in-sample |

## Fresh holdout (descriptive; K rules are an addendum, see A3)
| id | cost | setups | closed trades | win rate [Wilson 95%] | avg net R | 95% day-block | max DD (R) | trades/week | PF | total R |
|---|---|---|---|---|---|---|---|---|---|---|
| C0 | 0.13 | 302 | 84 | 41.7% [31.7, 52.3] | -0.0367 | [-0.2484, +0.1571] | 10.3 | 42.1 | 0.94 | -3.1 |
| C0 | 0.30 | 302 | 84 | 41.7% [31.7, 52.3] | -0.0484 | [-0.2547, +0.1454] | 10.6 | 42.1 | 0.92 | -4.1 |
| C0 | 0.60 | 302 | 84 | 41.7% [31.7, 52.3] | -0.0691 | [-0.2737, +0.1227] | 11.2 | 42.1 | 0.89 | -5.8 |
| K1 | 0.13 | 0 | 0 | - | - | - | 0.0 | 0.0 | - | +0.0 |
| K1 | 0.30 | 0 | 0 | - | - | - | 0.0 | 0.0 | - | +0.0 |
| K1 | 0.60 | 0 | 0 | - | - | - | 0.0 | 0.0 | - | +0.0 |
| K2 | 0.13 | 10 | 7 | 28.6% [8.2, 64.1] | -0.1799 | [-1.0496, +0.9810] | 3.1 | 3.5 | 0.76 | -1.3 |
| K2 | 0.30 | 10 | 7 | 28.6% [8.2, 64.1] | -0.2284 | [-1.1164, +0.9561] | 3.3 | 3.5 | 0.71 | -1.6 |
| K2 | 0.60 | 10 | 7 | 28.6% [8.2, 64.1] | -0.3140 | [-1.2290, +0.9366] | 3.6 | 3.5 | 0.64 | -2.2 |
| K3 | 0.13 | 3 | 2 | 50.0% [9.4, 90.5] | +0.4137 | [-1.0278, +1.8552] | 1.0 | 1.0 | 1.81 | +0.8 |
| K3 | 0.30 | 3 | 2 | 50.0% [9.4, 90.5] | +0.3009 | [-1.0641, +1.6659] | 1.1 | 1.0 | 1.57 | +0.6 |
| K3 | 0.60 | 3 | 2 | 50.0% [9.4, 90.5] | +0.1018 | [-1.1282, +1.3317] | 1.1 | 1.0 | 1.18 | +0.2 |

## Why the SMC rules failed here (descriptive)
- Gross average R in-sample (before costs): C0 +0.0458, K1 -0.4000, K2 -0.0917,
  K3 -0.0833.
- Setup funnel in-sample (same at every cost): K2 {"limit not reached within 16 candles": 80, "position open": 14, "cancelled: a candle opened at or beyond the stop before the fill": 2, "replaced by a newer setup before it filled": 1}; K3 {"limit not reached within 16 candles": 47, "cancelled: a candle opened at or beyond the stop before the fill": 2, "replaced by a newer setup before it filled": 2};
  K1 no setup skipped.
- Per side in-sample at 0.30: K2 BUY 60 trades -0.1503,
  SELL 49 -0.1267; K3 BUY 17
  -0.3757, SELL 19 +0.0091;
  K1 BUY 3 -0.0651, SELL 2
  -1.0442; C0 BUY 620 +0.0009,
  SELL 671 +0.0456. Neither side of any SMC rule is clearly positive.
- M1 sensitivity (fill candle and both-touched candles replayed on M1; pre-registered as descriptive): K2 at 0.30
  -0.1621 on 108 trades [-0.4136, +0.0975]; K3
  +0.0298 on 35 [-0.4392, +0.4924]; C0
  +0.0277 [-0.0390, +0.0947]. K3 turns slightly positive when the fill candle
  is resolved on M1 (13 of 35 won against 11 of 36 on M15), with an interval from about
  -0.44 to +0.49 R; its lower bound stays far below C0's, so the selection would not change, but
  "negative before costs" holds for K3 only on the M15 rule.
- K1's day funnel (in-sample, the snapshot's Asian windows): {"days_with_asian_range": 173, "pools": 346, "first_pass": {"in_london": 44, "before_london": 113, "after_london": 182, "never": 7}, "london_sweeps_by_pool_and_h1_trend": {"asian_low|insufficient": 1, "asian_low|up": 3, "asian_low|sideways": 7, "asian_low|down": 4, "asian_high|sideways": 8, "asian_high|up": 4, "asian_high|down": 2}, "k1_setups": 5}.
- H1 trend share over in-sample M15 closes: up 30.3%, down 25.9%, sideways
  43.3%, insufficient 0.5%. All three rules need an up or down trend, so
  they are idle 43.8% of the time.

## SMC objects on the saved candles (counts only)
- In-sample: 2207 breaks ({"bos_bullish": 585, "choch_bearish": 547, "choch_bullish": 546, "bos_bearish": 529}), 1680 with an
  order block, 4122 FVGs ({"bullish": 2184, "bearish": 1938}), 29 Asian-range
  sweeps inside the London kill zone; about 64 breaks and 119 FVGs per week.
- Out-of-sample (counts only, no outcome): 987 breaks, 721 with an order
  block, 2033 FVGs, 15 London sweeps.

## No look-ahead: how it was shown
- Every setup is decided at T = the known_at of its object (the close time of the candle that made it knowable): a break's
  breaking-candle close, a sweep's close-back candle close; the H1 trend, ATR and FVG state at T use only candles closed by T.
  Market entries fill at the open of the candle opening at T; limit orders rest from that candle on.
- `scripts/test_research.py`, 22 tests, re-run in this session: **22 passed**. The real-candle checks: for 6 random cut moments
  and the in-sample / out-of-sample cut, the K1 / K2 / K3 setups decided by the cut, every break known by it and every Asian
  sweep known by it are identical when computed from all candles and from only the candles closed by the cut (truncate and
  compare), for both implementations; every setup has known_at <= decision and the trend equal to the H1 trend at the decision;
  K1 has at most one setup per New York day. Synthetic tests cover break kinds, leg and order block, FVG states, Asian range and
  sweep, kill zones in winter and summer time, object functions as of a moment, and the limit extension (stop first, TP on a
  close only, gap cancel, 16-candle expiry, replacement, closed hours, sell mirror, M1 replay, equality with the engine).
- C0 reproduces Phase 4's published in-sample and out-of-sample rows at all three costs, and the full replay's sent signals
  equal the cached replay up to 2026-11-23 13:00 UTC (302 fresh signals after it).

## Implementation of the SMC objects
- Used: **backend/app/core/smc.py**, the app's module written in parallel, frozen as `scripts/core_smc_snapshot.py`
  (SHA-256 6ab350bec08bf004df96527856b35b941f6d882b32aa066acb8401a254d93c6f). When the in-sample step started (2026-12-08 07:38:17 UTC) the file existed and
  `backend/tests/test_smc.py` passed (91 passed in 4.89s), unchanged during the test, so the pre-registered rule chose it.
  After the study the app's core/smc.py was changed for the chart (2026-12-09, SHA-256 09daaaa5ce9753e00a2c86aa0656105bc845b86ee3ccd8c9684d8c3527b9f635):
  new view options, all off by default, and three edge cases (day levels need whole days on the frame's candle bounds; a
  sweep needs the wick of the candle at swept_at). Every number here comes from the frozen snapshot, so none of them
  depends on that change. From
  core/smc.py come the breaks, K2's order block (found with core's own leg, so with its tie rule; see A6), the FVG list (with
  core's ATR for the minimum size) and K1's Asian pools and sweeps (with core's close-back test). This folder's code
  (`rules.py`, `core_adapter.py`) supplies K3's leg, the choice of the gap inside it, the H1 trend and the rules.
- Cross-check against this folder's own `smc_research.py` (all candles, counts): breaks identical (3325 each);
  order block per break the same for 3212 of 3325, core finds
  a block where the folder's code finds none for 113, never a different candle; FVGs
  6372 vs 6356 (6341 common); Asian sweeps 356 vs
  486 (356 of them in windows that start in open broker hours,
  354 common). Setups: K1 9 vs 11, K2
  305 vs 291, K3 134 vs 135.
- In-sample with the folder's own implementation (descriptive): K1 -0.4567 on
  5 trades (identical), K2 -0.1504 on 107
  [-0.4030, +0.1193], K3 -0.1726 on 36
  (identical). The choice of implementation changes no conclusion.

## Small account (out-of-sample, cost 0.30, C0 only: there were no finalists)
At a fixed 0.01 lot (assumed 1 oz), two different measures:
- Loss of a stop that was hit (SL exits only, including the 0.30 cost): median $11.75, 90th percentile
  $17.50; average +$0.54 per trade. Chance of falling below $5 within 100 trades
  (10,000 paths of whole out-of-sample days, seed 20261209): $30 76.3%, $50 64.5%, $100
  40.3%.
- Stop distance (all closed trades, before costs; median [10th, 90th percentile]): C0 out-of-sample $11.45
  [8.10, 17.17], C0 in-sample $14.31 [9.37, 27.70]; the SMC rules
  in-sample: K1 $7.12 [3.80, 14.44], K2 $7.89
  [3.66, 21.62], K3 $3.58 [2.20,
  7.80].
With a negative average a small account loses faster, not slower.

## Limits of this study
- One instrument (Binance XAUUSDT perpetual, not the broker's XAUUSD), under a year of data, one regime. K1 has 5 in-sample
  trades and K3 36: their intervals are wide, and a negative result on so few trades is weak evidence too; but none of the
  three came close to the selection bar, K1 and K2 were negative before costs, and K3 was negative before costs on the M15 rule
  only (slightly positive on M1, so inconclusive).
- Only some forms of the nine concepts were tested: liquidity pools and stop-loss hunting only as K1's Asian-range sweeps
  (5 trades); equal highs / lows, the previous day's high / low and supply and demand zones not at all as rules.
- These are three fixed readings of SMC. Other definitions (other swing sizes, other kill-zone windows, other targets, other
  confirmation rules) were not tried, by design: trying many and keeping the best is how a rule that only fits the past is found.
- The out-of-sample window was not opened for any SMC rule, so it was not reused here.

## Addendum (written 2026-12-08 after the runs; deviations from the pre-registration and their effect)
- **A1. The test file changed between the freeze and the in-sample step.** `scripts/test_research.py` had SHA-256 5521667786c1ab9918a69a69558cb5d05a2f00a09552d4290dd0cc444e0f4aee
  at the freeze (07:30:24 UTC, `out/code_at_freeze.sha256`) and c025c92742f45999f26a69219869d49661e15f4f4d0537ad88ad31d4405a18d1 when the in-sample step ran (07:38 UTC, recorded in
  `out/insample.json`). No copy of the frozen version was kept. As far as can be reconstructed, the two real-candle look-ahead
  tests were parametrised over both implementations (research, and core when core/smc.py exists) so the core snapshot is checked
  too: 20 tests at the freeze (`out/tests.log`), 22 at the in-sample step and now. `common.py`, `rules.py` and `smc_research.py`
  (data split, costs, seeds, gate, rules, objects) are byte-identical to the freeze. Scripts written after the freeze
  (`run_*.py`, `core_adapter.py`, `make_tables.py`, `run_crosscheck.py`, `run_extras.py`, this `write_report.py`) only carry out the
  pre-registered steps or the descriptive extras.
- **A2. core/smc.py builds an Asian range only for windows whose 20:00 New York start is in open broker hours** (Sunday to
  Thursday evenings); section 4 of the pre-registration has no such restriction (Binance trades on weekends). Effect on K1: two
  setups that only the folder's code finds (2025-12-28 and 2026-11-22, both Sundays, decided in closed broker hours, so the
  engine could never have filled them); K1's trades are identical with both implementations. The other differences of the
  objects are listed in A6.
- **A3. Fresh-holdout numbers for K1 / K2 / K3** were computed although none is a finalist (section 7 reserved the fresh part for
  C0 and finalists) because the owner's task asked for per-rule fresh numbers. Descriptive only; they played no role in any
  decision. The out-of-sample window stayed closed for the K rules.
- **A4. Counts, not outcomes, of objects and setups outside the in-sample part** were written by the in-sample step after it
  had frozen the selection (`out/insample.json`: setups over all data K1 9, K2
  305, K3 134; object counts in the out-of-sample part) and by the
  descriptive cross-check and extras (`out/crosscheck.json`, `out/extras.json`: K1 day funnel per part). No trade outcome of a K rule in the out-of-sample part was computed at any point.
- **A5. Resumed session.** The earlier run was cut off at 07:42 UTC after producing every output. This session verified the
  hashes (pre-registration, selection, inputs, frozen code), confirmed the out-of-sample step ran once (`out/oos.started`
  07:38:56 UTC, C0 only), re-ran the research tests (22 passed) and core/smc.py's tests (91 passed), and wrote this report and
  `summary_mn.md` with `scripts/write_report.py`. No pre-registered step was rerun.
- **A6. Three object definitions of core/smc.py differ from the pre-registered ones** (section 4, `preregistration.json`
  objects), and core/smc.py was the implementation used:
  (a) the leg's extreme on a tie: pre-registered the latest of equal lows / highs, core the first. K2's order block comes from
  core's `order_blocks`, so from core's leg (K3's leg is this folder's and follows the pre-registration). All
  113 breaks whose block differs have such a tie (113 of 113; core's leg then starts earlier and reaches a block
  further back; never a different block when both find one).
  (b) the FVG minimum size: pre-registered 0.1 x ATR at the middle candle, core 0.1 x ATR at the third candle. All
  31 gaps only core keeps and all 15 only the folder's code keeps are explained by this
  (31 of 31 and 15 of 15).
  (c) the sweep close-back: pre-registered strict (close < L for a high, > L for a low), core also counts a close exactly at
  the level. In open-hours Asian windows 2 sweeps differ (2 of 2 have a close exactly at the level); each pairs
  with the folder's sweep of the same pool and wick candle (2 of 2), which core knows one candle
  earlier. None of them falls in the London kill zone, so none is a K1 setup.
  Effect (`out/diffcheck.json`, counts; `out/extras.json`, in-sample results): K2 has 9 more in-sample setups with core
  (206 vs 197; 4 more out-of-sample and 1 more fresh, counts only), giving 109 vs 107 in-sample trades
  (-0.140 vs -0.150 R at 0.30). K3 differs by 1 / 2 in-sample setups but its trades are identical; K1's
  trades are identical. No selection, gate or conclusion changes. These differences were filed under "other small
  differences" in the first version of this report, and the sentence saying the object chosen for each setup was this
  folder's code was wrong for K2; both corrected here.
- **A7. Corrections after a review (later on 2026-12-08), wording only; no number, rule, selection or gate changed:**
  K3 is described as inconclusive (its sign depends on the fill-candle resolution: M15 vs M1) and "negative before costs" is
  kept for K1 and K2; "accuracy" is judged by average net R, not win rates; the limits not reached are given as shares (K2
  39%, K3 54%) instead of "mostly"; stop distance and loss per hit stop are labelled as two measures (C0's
  out-of-sample stop distance $11.45 added); concepts 6 and 7 are said to be tested only as K1's Asian-range sweeps.
  New in this step: `scripts/run_diffcheck.py` (descriptive counts, `out/diffcheck.json`) and `scripts/test_report.py`
  (checks that these texts match the generator and the numbers in `out/`). On 2026-12-09 (the paused review fixes resumed)
  `run_diffcheck.py` also paired the differing Asian sweeps (same pool and wick candle, how much earlier core knows them,
  whether any is in the London kill zone); its earlier counts came out unchanged, and A6 (b) / (c) now quote these numbers.
  Durable copies in the repository: `docs/reports/2026-12-08-smc-research.md` (this report) and
  `docs/reports/2026-12-08-smc-research-mn.md` (the Mongolian summary), copied from this folder on 2026-12-09.

## Files
- `preregistration.md`, `preregistration.json`, `prereg.sha256`, `out/code_at_freeze.sha256`
- `out/insample.json` / `.log`, `out/selection.json` / `.sha256`, `out/oos.json` / `.log` / `.started`, `out/fresh.json` / `.log`,
  `out/extras.json` / `.log`, `out/crosscheck.json`, `out/diffcheck.json`, `out/tables.md` (all tables, including M1
  sensitivity), `out/tests.log`
- `scripts/` (common.py, rules.py, smc_research.py, core_adapter.py, core_smc_snapshot.py, run_insample.py, run_oos.py,
  run_fresh.py, run_extras.py, run_crosscheck.py, run_diffcheck.py, make_tables.py, test_research.py, test_report.py,
  write_report.py)
