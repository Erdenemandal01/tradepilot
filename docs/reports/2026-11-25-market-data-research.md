# Test 2: market-data filters and patterns for the XAUUSD signals (Simulation, not trading advice)

Sources (every number below comes from these runs; these files stay in the research workspace outside this repository, only this report and its Mongolian summary docs/reports/2026-11-25-market-data-research-mn.md were copied in on 2026-11-25): out\preregistration.md (SHA-256 cca007d98f11...d750), selection.json (8134d965...a5a7), confirm.json, tables.md, md_research_*.log; mdarchive\features\data_quality.md, of_check.json, metrics_alignment.json, rest_summary.json; mdarchive\logs\download_summary.json, rest.log; correction checks in verify\check_findings.log and check_taker_pct.log.

## Answer in plain words
Nothing passed. The more detailed market data did not produce a rule that holds up on unseen data:
- Order flow (taker buy/sell volume from every Binance trade).
- Open interest, the taker long/short ratio and funding.
- Silver.
The two filters that looked best in-sample made small average profits out-of-sample:
- OF2_e1: +0.067 R per trade.
- OI1_e1: +0.070 R per trade.
In both cases the 95% interval includes 0, so they FAIL the pre-registered rule. The unfiltered E1 did better (+0.1005 R) but also FAILS: day-block interval [-0.0478, +0.2434]. The filters did not improve on E1. Almost all of the positive out-of-sample result comes from November 2026, a partial month (see below).

## What was built (data step)
- Downloads, only the approved files, from data.binance.vision:
  - aggTrades: 348 of 348 days checked against .CHECKSUM, 1,455,389,853 bytes.
  - metrics: 348 of 348 days checked, 3,950,175 bytes.
  - Failed files: 0. Every file needed only one try (download_summary.json).
- Order flow:
  - 111,475,892 aggregate trades became 489,069 minute rows. Trade-id gaps: 0.
  - The kline volume of the 33,306 bars with flow is 94,262,898.826; the flow volume of the same bars is 94,256,222.348.
  - The total kline volume of all 33,332 bars is 94,265,428.636. The 2,529.810 difference is one bar, 2026-10-27 00:15 UTC, which has kline volume but no archive trades.
  - The archive is thin around 2026-10-27 00:00-00:30 UTC. The 00:00 bar is the largest mismatch (kline 5,581.147 vs flow 1,184.683), and the 00:30 bar differs too (3,969.809 vs 3,950.785).
  - 33 bars differ by more than 0.002 + 1% of the kline volume. These bars, and kline bars with volume but no trades, count as holes for the order-flow features.
- Metrics: 99,759 five-minute rows; 367 missing rows in 236 holes.
  - The timing was measured from the trades. create_time is the period START until 2026-11-15 and the period END from 2026-11-16.
  - Own-window match: the archive taker ratio is within 0.001 of the trades' ratio in [period_start, period_end) for 66.8% of 99,210 rows (median error 0.00014).
  - Neighbour windows, each measured on its own valid rows: 0.2% for the window before (98,618 rows, median 0.48353) and 0.2% for the window after (98,619 rows, median 0.48342).
  - On the 98,173 rows where all three windows are valid: own 66.8% / 0.00014, before 0.2% / 0.48235, after 0.2% / 0.4821.
  - Feb and Mar 2026 match less closely (14% and 7% of rows within 0.001), but each month still matches its own window best.
- Funding: 2,090 rates (REST fundingRate). A rate stamped at a boundary is not used at that boundary.
- Cross-market M15 candles (REST klines):
  - Downloaded and quality-checked: XAGUSDT, XPTUSDT, COPPERUSDT, CLUSDT, GDXUSDT, SPYUSDT, QQQUSDT.
  - Only XAGUSDT feeds a tested candidate (XS1). The other six were not used in any pre-registered candidate.
- REST request weight:
  - Each run's limiter held 250 per 60 s (rest_summary.json: peak 250, ceiling 250).
  - Busiest calendar minute (Binance's own counter): 254.
  - The second run started 29 s after the first ended, and the limiter does not carry over between runs. In a rolling 60 s window across the two runs, the weight reached about 364, which is above the "under 300/min" rule. This was measured from the logged request times; those are taken before the limiter's wait, so the same method shows 260 within a single run.
  - Every request returned 200; there was no 418 or 429.
  - md_rest.py now waits until the last logged request is 60 s old before a new run starts.
- Causality: unit tests change every row after t and see no change in the feature at t. On real data, at all 23,331 pre-cut decisions, the features recomputed from truncated tables equal both the full-data run and features_M15.csv (causality_check.json).

## Discipline
- The pre-registration was written and hashed before any backtest number of its configurations existed. The selection was hashed before any out-of-sample run. The confirm stage ran once, and a second call was refused (md_research_confirm.log). The out-of-sample data was looked at once.
- Not blind:
  - BASE and E1 already had published out-of-sample results on this split.
  - The filter tests also reuse the exit (TP 3.0 x ATR) and the E1 signal stream, which looked best out-of-sample in the first search. Even a pass would therefore have been weaker evidence than a fully blind test.
- Multiple testing, a correction to the pre-registration (that file is hashed and left unchanged):
  - The prereg says "36 configurations over two searches" (line 179) and "at most 18 more" (lines 25-26).
  - The runs show 18 + 17 = 35 in-sample rows, which are 33 distinct configurations because BASE and E1 appear in both searches.
  - Out-of-sample evaluations: 4 in the first search (BASE, E1, COMBO1, COMBO2) and 4 here (BASE, E1, OF2_e1, OI1_e1). That is 8 rows and 6 distinct configurations.
- Definition note for taker_ls (also a correction to the prereg text):
  - Metrics rows with an empty taker ratio are skipped. "As of t" means the latest row with a non-empty ratio, and that row must be at most 15 minutes old.
  - This is causal, because the skipped row is never later than t. It is the code that produced the frozen selection, so the code is unchanged.
  - Under a strict latest-row reading, taker_ls would be missing at 226 decisions instead of 34, and taker_ls_pct30d at 833 instead of 700.
  - TK1 was not useful in-sample and is not a finalist. Open interest has no empty rows, so it is unaffected.

## In-sample (decisions before 2026-08-11 09:00 UTC; objective = day-block 95% lower bound of avg net R at cost 0.30)
- References: BASE +0.0241 R (1,291 trades, objective -0.0415); E1 +0.0756 R (960 trades, objective -0.0228). The finalist bar is -0.0228.
- Families:
  - OF: best OF2_e1 (+0.0915 R, 860 trades, objective -0.0087). Useful.
  - OI: best OI1_e1 (+0.1019 R, 729 trades, -0.0139). Useful.
  - Not useful: TK1_e1 (-0.0252), FR1_e1 (-0.0287), XS1_e1 (-0.0432).
- COMBO1 (OF2 + OI1 on the e1 exit): +0.0677 R, objective -0.0500.
- P1: 87 trades, below the 150-trade minimum, so not eligible. P2: +0.0044 R.
- Finalists: OF2_e1 and OI1_e1. All in-sample objectives are below 0.

## Out-of-sample (2026-08-11 09:00 to 2026-11-23 13:00 UTC, 14.88 weeks; cost 0.30)
| id | trades | avg net R | day-block 95% | result |
|---|---|---|---|---|
| BASE | 615 | +0.0389 | [-0.0622, +0.1349] | FAIL (reference) |
| E1 | 431 | +0.1005 | [-0.0478, +0.2434] | FAIL (reference) |
| OF2_e1 | 376 | +0.0666 | [-0.0857, +0.2220] | FAIL |
| OI1_e1 | 328 | +0.0699 | [-0.0813, +0.2203] | FAIL |

Monthly total R at 0.30 (trades), Aug / Sep / Oct / Nov:
- OF2_e1: +5.3 (71) / +1.1 (110) / -4.3 (106) / +22.9 (89).
- OI1_e1: -6.6 (65) / +7.2 (101) / +6.0 (93) / +16.3 (69).
- E1: +2.1 / +12.6 / +3.8 / +24.8.
- BASE: +12.7 / +6.7 / -21.8 / +26.3.

November 2026 is a partial month (it ends 11-23). Without it:
- OF2_e1: about +2.2 R over 287 trades.
- OI1_e1: +6.7 R over 259.
- E1: +18.5 R over 338.
- BASE: -2.4 R over 479.

This supports the "could be luck" reading.

## Small-account view (facts, not advice; assumes 1 oz per 0.01 lot, so check the contract size in MT5; fixed 0.01 lot; ruin = equity below $5 within 100 trades; floating loss, margin and swap not modelled)
| id | stop distance USD/oz (median / p90) | USD lost per stop at 0.30 (median / p90) | $30 P(ruin) at 0.30 | $50 | $100 |
|---|---|---|---|---|---|
| BASE | $11.45 / $17.17 | $11.75 / $17.50 | 76.9% | 64.4% | 41.0% |
| E1 | $11.73 / $17.23 | $12.19 / $17.63 | 77.9% | 66.9% | 42.8% |
| OF2_e1 | $11.84 / $17.33 | $12.18 / $17.57 | 80.6% | 68.2% | 44.2% |
| OI1_e1 | $11.12 / $17.16 | $11.64 / $17.50 | 82.2% | 69.5% | 43.8% |

## Limitations
- The data covers 11.5 months in one market regime, and only about 3.5 months are out-of-sample. Evidence would be weak even on a pass.
- Binance futures order flow, open interest and funding are not the broker's market (MOT Capital).
- Metrics timing in Feb/Mar 2026 matches the trades only loosely.
- Open-interest timing was not measured. Its availability at period_end is assumed from the taker-ratio alignment of the same row, and Binance's publication lag is unknown. A live OI1 filter may therefore see the value later than the backtest does.
- Silver is a 24/7 perpetual and is thin at weekends.
- The order-flow archive has holes: 33 bars with large mismatches, plus the thin stretch around 2026-10-27 00:00-00:30.
- This history has been tested repeatedly: 35 in-sample rows over two searches.

## What next
This result gives no evidence for OF2_e1 or OI1_e1, and neither will be shadow-logged on the strength of it. A shadow test of any new configuration needs a new, dated pre-registration and fresh data that has not been looked at. E1 stays shadow-only, as decided before; it also failed, so shadow logging is a way to collect new evidence, not a sign that it works.

## Corrections after verification (2026-11-25)
- Kline total relabelled; full total and the 2026-10-27 gap named.
- The row set for the neighbour medians is now stated.
- Small-account columns renamed, and the stop distance added.
- taker_ls skip-empty reading stated.
- E1's FAIL added to the summary.
- Multiple-testing count corrected: 35 rows, 33 distinct; 8 out-of-sample rows, 6 distinct.
- Note that the e1 variants were not fully blind.
- Only XAG used.
- REST cross-run weight stated, and the wait between runs added.
- November note added.
- OF2_e1 removed from the shadow suggestion.
- OI timing added to the limitations.

None of these changes a feature, a finalist or the in-sample ranking.
