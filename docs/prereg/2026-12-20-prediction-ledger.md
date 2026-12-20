# Pre-registration: the prediction ledger («Таамаг» / «Таамгийн бүртгэл»), rule ledger-1 (2026-12-20)

Written 2026-12-20, before any ledger row existed anywhere. The machine-readable twin of this text is
`2026-12-20-prediction-ledger.json` beside it; its `frozen` block equals `backend/app/core/ledger.py`
`FROZEN` key for key. The freeze is one act: the owner approves this text and the file
`2026-12-20-prediction-ledger.sha256` is written (S1 format: `#` comments, `<sha256>  <file>` lines,
`frozen <UTC time>`; a file matches in any line-ending form). Until that file exists the server writes no
row. If the owner changes this text, it is edited before the `.sha256` exists. No code changes on the freeze
day.

## 1. Status

Measurement only. Nothing here creates, flips, blocks, grades or announces a signal. Nothing the ledger
computes reaches a signal, a card, an e-mail, a push or a chart marker. The live rule C0 (core/signal.py,
core/filters.py), S1, E1, the level-hit record and the forecast panel are unchanged by it. Not financial
advice.

## 2. Scope

- One record per feed: (source, source_symbol, timeframe M15). Records of different feeds are never pooled,
  scored together or settled with each other's candles. A new feed starts from zero; a feed that returns
  continues its own record, with the gap visible in its dates and week count.
- Rule id `ledger-1`. Every row carries it.
- Rows exist only for the hours the server ran. The record is a sample of the server's uptime, not of the
  market.

## 3. Horizons

Calendar time after the origin: 15 min = 900 s, 1 h = 3,600 s, 4 h = 14,400 s, 24 h = 86,400 s
(`HORIZONS`). A new horizon is a schema change and a new rule.

## 4. Origin and writing

- The origin `T` is the close time of the newest closed M15 candle of the live feed's own frame (never of a
  history call). A candle is known closed only when the source lists the next one, so a row cannot exist at
  the close itself.
- Rows are written only when all of this holds: the live feed runs; the feed's status word is `ok`; the
  pre-registration check passes (section 14); the 90-day history is loaded; no candle of the feed's frame
  opens after `T` (the frame ends with the candle closing at `T` or with the forming candle opening at `T`);
  and `0 <= stamp - T <= 60` (`MAX_WRITE_DELAY_S`), where `stamp` is the feed's clock read again immediately
  before the write transaction (a slow history load cannot stamp a row inside the window and write it
  outside).
- A row not written in that window is never written. There is no back-fill.
- `written_at` is `stamp`, the feed's clock (the source's time plus a stopwatch). The PC's own clock is
  stored beside it as `written_wall`, for audit only; no rule reads it. The database check on `written_at`
  proves consistency, not real time.
- Rows are written once: the tables refuse every UPDATE and DELETE statement by trigger, the connection runs
  with recursive triggers on, inserts never replace, and there is one writer. This is "write-once by
  triggers and a single writer", not tamper-proof.
- Every row of a case is computed only from candles closed at or before `T`.

## 5. Closed market

A candle `[a, a + 900)` is a market candle when `sessions.calendar_open(a)`; every calendar change falls on a
quarter hour, so the open instant decides the whole candle. A case `(T, h)` is eligible only when three
candles are market candles: the origin candle (opens `T - 900`), the candle after it (opens `T`, so one
could act), and the outcome candle (opens `T + h - 900`). Otherwise no row: `origin_closed` or `end_closed`.

In words:
- an origin inside closed hours gets no row;
- an origin whose horizon ends inside closed hours gets no row for that horizon;
- a horizon may span a daily break or a holiday halt when both ends are open; that gap is real risk and is
  scored;
- no row spans a weekend (49 h > 24 h); Friday origins have no 24 h row; around Christmas, New Year and
  Good Friday no 24 h origin is eligible for up to 124.5 h.

The calendar is `core.sessions` with the label `CALENDAR_LABEL`:
"New York hours with US summer time and CME's gold holiday schedule (Christmas, New Year and Good Friday
closed; early closes on Christmas Eve and US holidays); MOT Capital's own calendar not confirmed".
It is assumed, not MOT Capital's own calendar. Its behaviour is fingerprinted: the SHA-256 of
`calendar_open` at every quarter hour from 2026-01-01 to 2029-01-01 UTC (`CALENDAR_SPAN`
1,767,225,600 to 1,861,920,000; 105,216 quarter hours, 70,940 open), packed to bits, is
`c1c8ce8e3a836694c786255da732d2f1a453ba4138174ad3bf205b2f64b735e2`. The `.json` carries it; a change of the
calendar's code trips the check even when its label is left alone. A change of the calendar is recorded in
an addendum, and rows are never re-judged. On a 24/7 feed (Binance) weekend candles exist but get no rows; a
feed without closed-hour candles gets the same rows when its hours are the assumed calendar's.

## 6. Prices

`ref_price` is the close of the origin candle as the feed listed it at write time. The outcome price is the
close of the same feed's closed M15 candle that closes exactly at `T + h`. No interpolation, no neighbouring
candle, no other feed.

## 7. Neutral

For each case the dead zone `dz` is the 1/3 quantile (`NEUTRAL_SHARE` 1/3, linear interpolation) of
`|log return|` in the baseline's own 90-day sample for that horizon (section 8). With
`r = ln(outcome_price / ref_price)`: up when `r > dz`, down when `r < -dz`, neutral when `|r| <= dz` (the
edges are neutral). It uses only data known at the origin, means the same at every horizon, and gives the
baseline a neutral share of 1/3 by construction, so the baseline's largest class is a binary call on the
last 90 days' drift. `dz` and `ref_price` are stored with each row; the outcome is classed with the case's
stored values. A row with `dz = 0` is not written (`degenerate_sample`).

## 8. Models

**`climatology`, version `1`** (`BASELINE`, `BASELINE_VERSION`). Not a forecast: the reference.
- Sample for case `(T, h)`: every `s` with `T - 7,776,000 <= s <= T - h` (`LOOKBACK_S`, 90 days) such that
  the candles closing at `s` and at `s + h` are both known and closed at `T` and `(s, h)` is eligible
  (section 5); `r_s = ln(C(s + h) / C(s))`; `n` the count; `sample_from` the first `s`;
  `sample_slots` the number of distinct `s // h` (non-overlapping horizon slots).
- Coverage on candles: no row unless `n >= 3,000` (`MIN_SAMPLES`), the first closed candle known at `T`
  that closes in `[T - 90 d, T]` closes no later than `T - 90 d + 4 d` (`SPAN_SLACK_S` 345,600 s), and no
  two neighbouring candles in that window are more than 4 days apart. Otherwise `insufficient_history` and no
  row of any model for that case. The test is on candles, not on the first sample: 24 h origins are up to
  124.5 h apart around holidays.
- Row: `dz` as section 7; `p_up = mean(r > dz)`, `p_down = mean(r < -dz)`,
  `p_neutral = 1 - p_up - p_down`; `q_tau = ref_price * exp(quantile(r, tau))` for tau in
  0.025, 0.16, 0.5, 0.84, 0.975 (`QUANTILES`); the 68% range is `[q16, q84]`, the 95% range
  `[q025, q975]`; `thin_tail = sample_slots < 400` (`THIN_TAIL_SLOTS`) changes no number and labels the 95%
  range «ойролцоо» with its slot count. The 95% range is stored and scored at every horizon; at 4 h and
  24 h it rests on about 9 to 10 and 1 to 2 independent slots per tail, and nothing calls it a target.

**`ridge_m15`, version `1.<trained_at>`** (`RIDGE`, `RIDGE_VERSION_PREFIX` 1): the forecast exactly as the
page was shown it (`/api/state` "prediction"), mapped against the case's stored baseline row.
- A row only when the block is available, was made at `T`, its base price equals `ref_price` (within
  1e-9 relative), and its four points are the four candles after `T` (`points[k].time = T + k * 900`).
- 15 min: `q50 = points[0].close`, the band `[points[0].low, points[0].high]` at its nominal level 0.8
  (`RIDGE_BAND_LEVEL`, the forecast's 10% to 90% error band), probabilities NULL.
- 1 h (`RIDGE_PROB_HORIZON`): `q50 = points[3].close` (`RIDGE_POINT` 15m: 0, 1h: 3), band from
  `points[3]` at 0.8, probabilities by the frozen mapping `binary_up_with_baseline_neutral`
  (`RIDGE_MAPPING`): `p_neutral` = the stored baseline row's, `p_up = (1 - p_neutral) * u`,
  `p_down = (1 - p_neutral) * (1 - u)` with `u = up_probability`. The vector equals the baseline's when
  `u = b_up / (b_up + b_down)`.
- 4 h, 24 h: no row. Percentiles other than `q50` are NULL; nothing is filled in.
- `u` is the chance that the 60-minute close is above the base at all, not "up beyond the dead zone". The
  mapped vector's largest class is not the forecast's own word (which is `flat` inside 0.5 +- 0.03); `u` and
  the word are stored raw in `detail`.
- A later model check in the same window maps against the stored baseline row, never a recomputed one.

**References that are not rows**: "price stays" (central value = `ref_price`) and "thirds" (1/3 each),
computed at scoring time on the same rows.

**What starts a new record**: another feed, another model version (a retrained ridge model has another
`trained_at`), another rule id. A future model is one more model id, registered by a dated addendum naming
its id, version rule and mapping before its first row.

## 9. Settlement

Each case is settled once, from the same feed's closed candle that closes at `T + h`: from the feed's own
frame (`via feed`) or from the 92-day history the service loads at start and again when the feed's frame no
longer joins it (`via history`). A case whose candle the memory lacks, when a later candle is known or the
case is older than the memory, is asked for directly: one request for the outcome candle and the seven after
it, at most 5 such requests a check and once an hour per case.
- Scored: the outcome candle is listed and closed.
- Unscorable, only on a positive finding: `no_candle` (the same answer lists a later candle but not this
  one), `out_of_reach` (the source has no history call and the candle is older than the memory),
  `inconsistent_case` (the case's rows disagree on `ref_price` or `dead_zone`).
- A transient failure, a refusal, an empty answer and a listed but unclosed candle never mark a row; the case
  stays pending and is retried. There is no time-based give-up; cases still pending 7 days after their end
  are counted as overdue and shown.

## 10. Scores

Per (feed, rule, model, model_version, horizon), on paired rows: scored cases with this model's row and the
case's stored baseline row.
- Brier, three classes: `BS = sum_k (p_k - o_k)^2`, from 0 to 2. Thirds scores exactly 2/3.
- Skill: `1 - sum(BS_model) / sum(BS_ref)` against climatology and against thirds; the baseline itself only
  against thirds.
- Week blocks: `week = (origin_time - 345,600) // 604,800` (`MONDAY`, `WEEK`: Monday 00:00 UTC).
- Interval: with `W` distinct weeks, `picks = numpy.random.default_rng(20261220).integers(0, W,
  size=(10000, W))` (`SEED`, `DRAWS`); each statistic is recomputed from per-week sums;
  the interval is `numpy.percentile(draws, [2.5, 97.5])`; given only when `W >= 8`, else null. The same
  picks serve every statistic of one record.
- Largest class: the class with the strictly largest probability; none when the largest is shared.
- Hit rates: per largest class `{n, hits}`; overall hits / calls; beside it the realized share of each class
  on the same rows (what "always up" or "always down" would have scored). Descriptive, no interval.
- Coverage: for the 68% and 95% ranges where the percentiles exist, and for a native band at its own
  nominal level: `inside = low <= outcome_price <= high`, share = inside / n, with the week-block interval.
- Central error: mean `|outcome_price - q50|` against mean `|outcome_price - ref_price|`;
  `mae_gain = mae_stay - mae`, with the week-block interval.
- Reliability: per class, 20 equal bins (`RELIABILITY_BINS`) of the predicted probability,
  bin `min(floor(p * 20), 19)`: lo, hi, mean predicted, observed, count; non-empty bins only.
- Disagreement (description only): total variation distance `0.5 * sum_k |p_k - q_k|`. Live: the largest over
  pairs of models with probabilities at that case; in a record: mean and maximum against the baseline.
- Measured beside a live probability: the observed frequency and count of its bin in that model's own live
  reliability table, shown from a count of 100 (`MIN_BIN_N`); the count is of overlapping rows.
- Slots: `slot = origin_time // horizon_s`; `slots` is the number of distinct slots among scored paired rows.

## 11. Reading rule

- Gate per (model, version, horizon): at least 8 distinct weeks (`MIN_WEEKS`) AND 2,000 scored paired rows
  (`MIN_SCORED`) AND 100 distinct slots (`MIN_SLOTS`). Before it: no verdict; the page says «давуу тал
  батлагдаагүй» with n.
- One evaluation: at the first check after the gate holds, the server computes the evaluation on the paired
  rows whose outcome was settled by that moment and stores it. It is never recomputed; it can be recomputed
  offline from the same rows. The evaluation is made at the minimum gate, not at a later fixed size.
- Pass, model with probabilities: the lower end of the 95% interval of the skill against climatology is
  above 0 AND the same against thirds is above 0.
- Pass, model with a central value only (ridge at 15 min): the lower end of the interval of `mae_gain` is
  above 0.
- The baseline gets no evaluation.
- The words: `passed` (`VERDICT_PASSED`) means "passed the pre-set bar", `not_passed`
  (`VERDICT_NOT_PASSED`) "did not pass". Never "confirmed".
- How often a no-skill model passes (simulation in review: independent weeks, even and uneven week sizes,
  normal and heavy-tailed noise, 4,000 trials each): about 6% at 8 weeks, 5% at 12, 4% at 20, 3 to 4% at 30,
  against the nominal 2.5%. With dependence between weeks it can be higher; that was not measured.
- Multiplicity: each (model, version, horizon) is read on its own. With k tests the chance that one passes
  by luck is about k times the figure above. Today k = 2 (ridge at 1 h and at 15 min); every retrained
  version adds two.
- Power (rough, not a simulation of the whole pipeline): on the history a no-information vector's weekly skill
  had a spread of about 0.005 at 1 h, so at 8 full weeks only a skill of about 0.005 or more is likely to
  pass, about calling the side right 56% of the time on non-neutral hours with honest probabilities; a 52%
  model would not pass in any practical time. One evaluation at the minimum gate mostly says "no large edge",
  not "no edge".
- A block bootstrap with few weeks is approximate and tends to be too narrow.
- What a pass is: a reason for a fresh pre-registered confirmation. It changes no rule and nothing announced
  without a new owner decision and its own pre-registration, and the page does not call it confirmed.

## 12. Statistics

Weeks from Monday 00:00 UTC (345,600 s offset, 604,800 s long); 10,000 draws; seed 20261220; the 2.5th
and 97.5th percentiles; an interval only from 8 weeks on; the numpy version is recorded with each evaluation
(2.4.6 in the project's environment on 2026-12-20). The stream of `integers` is stable in practice across
numpy versions but not promised.

## 13. What was looked at before the freeze

Descriptive only, on `data/binance_XAUUSDT_M15_history.csv` (33,332 closed M15 candles, 2025-12-11 to
2026-11-23), walk-forward from 2026-03-11 with the rules above, one period, one feed. No live row reuses this
history. The 90-day lookback and the tercile rule were chosen while looking at it.

| | 15 min | 1 h | 4 h | 24 h |
|---|---|---|---|---|
| Scored origins | 16,524 | 15,972 | 15,339 | 13,014 |
| Sample size n, median (min) | 5,782 (5,609) | 5,587 (5,423) | 5,358 (5,165) | 4,512 (4,155) |
| Dead zone, median USD | 2.03 | 4.10 | 8.88 | 25.63 |
| Baseline mean p (up / neutral / down) | .333 / .333 / .334 | .327 / .333 / .340 | .323 / .333 / .344 | .317 / .333 / .349 |
| Realized (up / neutral / down) | .320 / .343 / .338 | .311 / .345 / .344 | .298 / .343 / .360 | .286 / .340 / .374 |
| Brier, baseline vs thirds | .6667 / .6667 | .6667 / .6667 | .6668 / .6667 | .6696 / .6667 |
| Coverage of the 68% / 95% range | 70.0% / 95.8% | 69.7% / 95.6% | 69.5% / 95.7% | 67.4% / 94.7% |
| The same by month, lowest to highest | 57–79% / 91–99% | 55–79% / 90–99% | 54–81% / 90–99% | 39–83% / 75–100% |
| Non-overlapping slots in a 90-day sample, median | 5,788 | 1,462 | 382 | 63 |

At 24 h the drift-carrying baseline was slightly worse than thirds (skill -0.0044), hence the thirds
reference. Other lookbacks (30, 60, 180 days) were looked at; 90 days is a middle choice made on this
archive. The 95% range rests on few independent slots at 4 h and on 1 to 2 at 24 h. The forecast's own
stored walk-forward record (`data/forecast_model.json`) does not beat "the price stays" (MAE 8.0548 against
8.0508, 0 calls).

## 14. Changes and the interlock

- The server writes no row unless: the `.sha256` names this `.md`, the `.json` and every addendum present
  with hashes they have (any line-ending form); the `.json`'s `frozen` block equals the code's `FROZEN`; its
  `calendar_sha256` equals the code's calendar fingerprint; and this `.md`'s hash equals the one stored in the
  ledger file when its first row under `ledger-1` was written (otherwise `prereg_changed`). Reading and
  scoring existing rows works without it.
- Changes only by dated addenda named in the `.sha256`. A change of any frozen constant, of the neutral rule,
  of eligibility or of a model's mapping starts rule `ledger-2` with records from zero.

## Frozen constants

Exactly the `.json`'s `frozen` block (values as JSON).

| Name | Value |
|---|---|
| `RULE` | `"ledger-1"` |
| `TIMEFRAME` | `"M15"` |
| `STEP` | `900` |
| `HORIZONS` | `{"15m": 900, "1h": 3600, "4h": 14400, "24h": 86400}` |
| `LOOKBACK_S` | `7776000` |
| `MIN_SAMPLES` | `3000` |
| `SPAN_SLACK_S` | `345600` |
| `NEUTRAL_SHARE` | `[1, 3]` |
| `QUANTILES` | `[0.025, 0.16, 0.5, 0.84, 0.975]` |
| `THIN_TAIL_SLOTS` | `400` |
| `MAX_WRITE_DELAY_S` | `60` |
| `BASELINE` | `"climatology"` |
| `BASELINE_VERSION` | `"1"` |
| `RIDGE` | `"ridge_m15"` |
| `RIDGE_VERSION_PREFIX` | `"1"` |
| `RIDGE_POINT` | `{"15m": 0, "1h": 3}` |
| `RIDGE_PROB_HORIZON` | `"1h"` |
| `RIDGE_BAND_LEVEL` | `0.8` |
| `RIDGE_MAPPING` | `"binary_up_with_baseline_neutral"` |
| `MIN_WEEKS` | `8` |
| `MIN_SCORED` | `2000` |
| `MIN_SLOTS` | `100` |
| `DRAWS` | `10000` |
| `SEED` | `20261220` |
| `RELIABILITY_BINS` | `20` |
| `MIN_BIN_N` | `100` |
| `WEEK` | `604800` |
| `MONDAY` | `345600` |
| `VERDICT_PASSED` | `"passed"` |
| `VERDICT_NOT_PASSED` | `"not_passed"` |
| `CALENDAR_LABEL` | `"New York hours with US summer time and CME's gold holiday schedule (Christmas, New Year and Good Friday closed; early closes on Christmas Eve and US holidays); MOT Capital's own calendar not confirmed"` |
| `CALENDAR_SPAN` | `[1767225600, 1861920000]` |

Calendar fingerprint (`calendar_sha256`): `c1c8ce8e3a836694c786255da732d2f1a453ba4138174ad3bf205b2f64b735e2`.
