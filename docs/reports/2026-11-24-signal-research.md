# Signal-quality research: pre-registered search for a better rule (Simulation)

Date: 2026-11-24. Workspace: a detached copy of the verified Phase 4 workspace (a research copy outside this repository),
engine = Phase 4 (`core/backtest.py`: entry at the next M15 open, one position at a time, SL first,
assumed broker hours, costs as a round trip in USD/oz). Not the owner's trades, not broker fills, not
financial advice. Past results do not prove future profit.

## Plain-words reading

- The owner asked for fewer, better signals for a $30-100 account. We tried 15 new rules and 2
  combinations of them (17 new configurations; 18 with the current rule), chose finalists on the first
  70% of the data only, and checked the finalists ONCE on the last 30% (2026-08-11 09:00 to
  2026-11-23 13:00 UTC, 14.9 weeks).
- **No rule passed** the pre-registered test (at cost 0.30: at least 100 trades, average net R above 0,
  AND the lower end of its 95% day-block interval above 0). All three finalists and the current rule
  have a positive average but an interval that includes 0: the result could be luck.
- E1 (target moved further: TP 3.0 x ATR, SL 1.5 x ATR) had the highest out-of-sample average of the
  three finalists (+0.1005 R per trade at 0.30). This is a post-hoc observation, not a pre-registered
  test: under the pre-registered in-sample objective COMBO1 ranked first and E1 third. It still FAILS.
  (Note added 2026-12-21: E1 has been observed in shadow since 2026-11-25. Its decision rule was
  pre-registered and frozen on 2026-12-21, after the data were seen, in docs/prereg/2026-12-21-e1-decision.*:
  one offline evaluation at 101 closed on-time E1 trades; on the on-time sample then, 86 closed pairs,
  E1 -0.047 R and E1 - C0 0.000 R at 0.30, and a pass was out of reach.)
- Repeat control (no re-entry after a stop until the swing changes, cooldowns, one entry per leg),
  H1 structure agreement (F1/F2), London/New York hours only, volatility filters, a pullback limit
  entry, tighter exits and an H1 version of the rule did not improve the in-sample result.
- Small account: at 0.01 lot (assumed 1 oz; check the contract size in MT5) one stop-loss costs about
  $12 (median) to $17.5 (90th percentile). Over 100 trades at a fixed 0.01 lot, the simulated chance
  that the account falls below $5 is about 74-81% for $30, 60-71% for $50 and 36-47% for $100, for
  every rule here. The account size, not the signal rule, decides this.
- Recommendation from the numbers: keep the current live rule labelled experimental; do not switch to
  any finalist on this evidence. If the owner wants E1 tried, the honest way is to log it in shadow
  (side by side, no announcements) during Phase 10 observation and decide after new data.
  (Note added 2026-12-21: done as described; the decision follows the frozen rule
  docs/prereg/2026-12-21-e1-decision.md, run once by backend/scripts/evaluate_e1.py. NOT PASSED there means
  "no edge shown", not "E1 is worse".)

## Method (pre-registered)

- `preregistration.md` / `preregistration.json` written before any new run; SHA-256 in `prereg.sha256`
  (md e914d27b8deede21979770d8564451721572975a8830b6137c1c2389ce266340, json
  6d2a23fc1d485bd14216247ef02dd8fc63bc803f93f28cb0667b1b4d9f8a9152). No amendment to the rules; one
  addendum on caveats written after the out-of-sample run (see Caveats).
- In-sample = signals decided before the Phase 4 cut (2026-08-11 09:00 UTC, 34.7 weeks). Objective:
  the highest day-block 95% LOWER bound of average net R at cost 0.30, among configurations with at
  least 150 in-sample trades. Combinations: the best members of the top two families, then adding the
  third. At most 3 finalists. `selection.json` frozen before the out-of-sample step (SHA-256
  e4b153b96798a6f5c9dddec3de57e517dfd5b2c5fbc2c10e9c21a62e7461ed09; an in-sample-only rerun is
  byte-identical).
- Out-of-sample run once (`confirm.json`); the confirm script refuses a second run.
- Baseline reproduced exactly: 756 published Phase 4 fields, 0 mismatches (`reproduce_phase4.json`).
- Every filter is causal (tests change future candles and see no change).

## Candidates (all through the Phase 4 engine)

| id | rule |
|---|---|
| A1 | after a stop-loss, no new same-side entry until the swing leg changes |
| A2 | cooldown of 8 candles after a stop-loss |
| A3 | at most one entry per side per swing leg |
| B1 / B2 | swing filters F1 / F2 (H1 structure agrees; plus M15 break and retest) |
| B3 | stricter H1 filter: H1 score at least +2 for BUY, at most -2 for SELL |
| C1 | only decisions 07:00-16:00 UTC |
| C2 | skip decisions 21:00-01:00 UTC |
| D1 | skip when M15 ATR(14) is below the 20th or above the 90th percentile of the previous 30 days |
| E1 / E2 / E3 | TP/SL in ATR: 3.0/1.5, 1.5/1.0, 2.0/1.0 |
| E4 | base 2.0/1.5, stop to break-even after +1R (SL first inside a candle) |
| F1e | limit entry at the zone edge nearer the stop, valid 2 candles |
| G1 | the same scoring rule on H1 with an H4 filter, levels from H1 ATR |

## In-sample (cost 0.30)

| id | closed | win rate | avg net R | 95% day-block | PF | max DD R | loss streak | trades/week |
|---|---|---|---|---|---|---|---|---|
| BASE | 1291 | 44.9% | +0.0241 | [-0.0415, +0.0896] | 1.04 | 36.6 | 13 | 37.2 |
| A1 | 1204 | 44.5% | +0.0143 | [-0.0543, +0.0805] | 1.03 | 29.9 | 14 | 34.7 |
| A2 | 958 | 44.4% | +0.0093 | [-0.0701, +0.0876] | 1.02 | 31.7 | 9 | 27.6 |
| A3 | 1181 | 43.5% | -0.0085 | [-0.0768, +0.0593] | 0.99 | 51.8 | 13 | 34.0 |
| B1 | 664 | 43.5% | -0.0095 | [-0.1039, +0.0827] | 0.98 | 30.8 | 11 | 19.1 |
| B2 | 535 | 44.5% | +0.0166 | [-0.0841, +0.1121] | 1.03 | 28.8 | 9 | 15.4 |
| B3 | 1097 | 45.4% | +0.0340 | [-0.0404, +0.1066] | 1.06 | 25.1 | 11 | 31.6 |
| C1 | 673 | 43.2% | -0.0275 | [-0.1225, +0.0626] | 0.95 | 48.4 | 12 | 19.4 |
| C2 | 1150 | 45.3% | +0.0333 | [-0.0375, +0.1050] | 1.06 | 37.5 | 14 | 33.1 |
| D1 | 1135 | 44.3% | +0.0079 | [-0.0586, +0.0745] | 1.01 | 42.6 | 12 | 32.7 |
| E1 | 960 | 36.7% | +0.0756 | [-0.0228, +0.1738] | 1.12 | 32.6 | 14 | 27.6 |
| E2 | 2106 | 40.7% | -0.0182 | [-0.0759, +0.0398] | 0.97 | 81.9 | 15 | 60.7 |
| E3 | 1734 | 34.1% | -0.0139 | [-0.0849, +0.0548] | 0.98 | 68.9 | 15 | 49.9 |
| E4 | 1426 | 39.3% | +0.0160 | [-0.0427, +0.0725] | 1.03 | 35.7 | 16 | 41.1 |
| F1e | 1172 | 43.1% | -0.0191 | [-0.0868, +0.0488] | 0.97 | 47.9 | 11 | 33.8 |
| G1 | 352 | 46.6% | +0.0735 | [-0.0561, +0.2036] | 1.14 | 14.4 | 7 | 10.1 |
| COMBO1 (E1+C2) | 878 | 36.9% | +0.0830 | [-0.0184, +0.1875] | 1.13 | 35.8 | 13 | 25.3 |
| COMBO2 (E1+C2+B3) | 744 | 37.4% | +0.0934 | [-0.0206, +0.2062] | 1.14 | 24.5 | 17 | 21.4 |

No in-sample lower bound is above 0, the current rule's included. Pre-registered ranking:
COMBO1, COMBO2, E1, C2, B3, E4, A1, G1, D1, A2, E2, A3, B2, E3, F1e, B1, C1. Finalists: COMBO1, COMBO2, E1.

## Out-of-sample, run once

| id | cost | closed | win rate [Wilson] | avg net R | 95% day-block | PF | total R | max DD R | loss streak | trades/week |
|---|---|---|---|---|---|---|---|---|---|---|
| BASE | 0.30 | 615 | 45.7% [41.8, 49.6] | +0.0389 | [-0.0622, +0.1349] | 1.07 | +23.9 | 37.7 | 10 | 41.3 |
| COMBO1 | 0.30 | 402 | 37.3% [32.7, 42.1] | +0.0932 | [-0.0513, +0.2405] | 1.14 | +37.5 | 16.1 | 10 | 27.0 |
| COMBO2 | 0.30 | 333 | 36.6% [31.6, 41.9] | +0.0727 | [-0.0927, +0.2398] | 1.11 | +24.2 | 23.9 | 9 | 22.4 |
| E1 | 0.30 | 431 | 37.6% [33.1, 42.2] | +0.1005 | [-0.0478, +0.2434] | 1.16 | +43.3 | 19.0 | 10 | 29.0 |

At 0.13 / 0.60: BASE +0.0542 / +0.0120, COMBO1 +0.1078 / +0.0673, COMBO2 +0.0874 / +0.0468,
E1 +0.1157 / +0.0736. Every day-block interval includes 0 at every cost. All rows: `tables.md`.

Verdicts (pre-registered rule at 0.30): BASE FAIL (reference), COMBO1 FAIL, COMBO2 FAIL, E1 FAIL.

Monthly total net R at 0.30 (trades); August starts on the 11th and November ends on the 23rd, and
reading months is post-hoc:

| id | Aug | Sep | Oct | Nov |
|---|---|---|---|---|
| BASE | +12.7 (122) | +6.7 (173) | -21.8 (184) | +26.3 (136) |
| COMBO1 | -2.7 (73) | +14.1 (115) | -0.9 (129) | +27.0 (85) |
| COMBO2 | +2.7 (56) | +7.5 (95) | -8.4 (113) | +22.4 (69) |
| E1 | +2.1 (80) | +12.6 (125) | +3.8 (133) | +24.8 (93) |

## Small-account view (facts from the simulation, not advice)

Assumptions: 0.01 lot = 1 oz (contract size 100 oz per lot; check the symbol specification in MT5);
USD per trade = (price move per oz - cost) x 1 oz; ruin = equity below $5 after any trade; bootstrap
of 10,000 paths of 100 trades built from whole out-of-sample days; fixed 0.01 lot; floating loss,
margin and swap not modelled. Each P(ruin) moves by up to about 1.5 points between seeds
(`ruin_seeds.json`).

| id | cost | USD lost per stop, median / p90 | avg USD per trade | $30 P(ruin) | $50 P(ruin) | $100 P(ruin) |
|---|---|---|---|---|---|---|
| BASE | 0.30 | $11.75 / $17.50 | +$0.54 | 75.9-77.0% | 63.6-64.7% | 40.2-41.3% |
| COMBO1 | 0.30 | $12.47 / $17.69 | +$0.90 | 78.8-80.5% | 68.9-70.5% | 44.3-46.0% |
| COMBO2 | 0.30 | $12.31 / $17.52 | +$0.96 | 79.7-80.3% | 68.5-69.4% | 45.2-46.7% |
| E1 | 0.30 | $12.19 / $17.63 | +$1.07 | 77.9-79.1% | 66.9-68.7% | 42.4-43.7% |

A typical stop at 0.01 lot is about 40% of a $30 account and about 12% of a $100 account.

## Caveats

- Data: 11.5 months of Binance XAUUSDT (listed 2025-12-11), one market regime; the out-of-sample
  part is 14.9 weeks. Even a pass would have been weak evidence.
- Multiple testing: 18 configurations in-sample, 4 out-of-sample; the finalists are the best of 17.
- Not fully blind (addendum, written after the out-of-sample run, changes nothing): Phase 4 had
  already published the out-of-sample results of BASE, F1, F2, the entry-delay rows and the zone-fill
  view, and its per-trade file existed before the pre-registration. A verifier found no sign that
  the C2 hour window was picked from out-of-sample data, but this cannot be proven after the fact.
- Costs (0.13 is one measured MOT Capital spread reading; 0.30 and 0.60 are estimates) and broker
  hours are assumptions; the Binance feed can differ from the broker's price.
- Verification: an independent re-implementation reproduced the out-of-sample table and the ruin
  figures; a snooping and look-ahead review found the frozen files unchanged and the filters causal;
  the research copy's tests: 995 passed.

## Files (kept outside the repository)

Copied into the repository on 2026-11-25 as docs/reports/2026-11-24-signal-research.md (this file) and
docs/reports/2026-11-24-signal-research-mn.md (the Mongolian summary). The artifacts and the research code
named below stay in the research workspace outside the repository (`out\` = its output folder,
`repo\` = its code copy); they are not part of this repository.

`out\preregistration.md`, `out\preregistration.json`, `out\prereg.sha256`, `out\selection.json`,
`out\selection.sha256`, `out\confirm.json`, `out\oos_trades.csv`, `out\tables.md`, `out\ruin_seeds.json`,
`out\addendum-2026-11-24-caveats.md`, logs `out\*.log`; code `repo\backend\app\core\research.py`,
`repo\backend\scripts\research_*.py`, tests `repo\backend\tests\test_research*.py`.
