# Pre-registration: S1 «Swing-ийн эхний дохио», the first signal after a confirmed M15 swing (2026-12-10)

Written 2026-12-10, before any S1 outcome was computed on any data. The design scout and the look-ahead
critic of this experiment computed counts and set memberships only (no fill, no exit, no R). The
descriptive history run in `research/2026-12-10-s1-history` starts only after this text has a draft
SHA-256 there. The final hashes are in `2026-12-10-s1-swing-first.sha256` beside this file.

Simulation on the price feed's candles ("Симуляц"): not the owner's trades, not broker fills, not financial
advice. S1 is a shadow variant. It is never announced: no card, no push or browser notification, no email,
no chart marker, no tab title. The live rule (C0) does not change because of this experiment. Any change
is the owner's decision after the evaluation below. S1 stays in shadow until the owner approves otherwise.

## 1. Hypothesis

C0 often sends several signals of the same side inside one swing. The idea: the first C0 signal after a
new swing of its own side is confirmed (S1) is better than an average C0 signal.

- H1 (tested): in the forward sample, the average net R per closed trade of S1 is above that of C0, and
  above 0, at the primary cost of $0.30.
- H0: S1 minus C0 is at or below 0, or S1 is at or below 0.

S1 never has its own levels. An S1 trade is the C0 row's own trade: the same entry zone, TP, SL, validity,
M1 settlement and cost. S1 only selects rows.

## 2. The rules compared

- C0: the live rule as it is (core/signal.py rules_version 1 with the core/filters.py H1, duplicate,
  stale-feed and market-hours filters). Every C0 row is what the journal (data/signals.db, table `signals`)
  holds.
- S1: the C0 rows with `s1 = 1` under the frozen rule of section 3.
- Skipped: the C0 rows with `s1 = 0` (eligible, but not the first of their swing).

## 3. Frozen rule text: S1 RULE, VERSION 1 (definition A, side-anchored swing, k = 2)

Frozen together with core/structure.py at SHA-256
`6ea6a450d727007759cf2e0ac1afd26ae19ff4fda50328f6e27c23a014f2af91`.

0. Scope. The rule applies to every C0 row R that `Journal.record` newly inserts. R has:
   - feed F = (source, source_symbol, timeframe M15);
   - rules_version v and side s (BUY or SELL);
   - signal_time t: the close time of R's signal candle, UTC seconds;
   - decided_at W: `signals.decided_at`, the feed clock of the cycle that decided R. For a row replayed at a
     start, W is that start.
1. Candles. C = the candles of the frame handed to the tracker with R that have `closed = true` and
   open time + 900 <= t.
   - Nothing else is read: no forming candle, no candle that closed after t, no H1 candle, no zone, no
     analysis-panel or digest state, no clock.
   - Every feed candle counts, including hours when the broker's market is closed. The closed-hours flag
     is descriptive only.
2. Swings. P = `structure.find_swings(C, k=2, tf_seconds=900)`:
   - a swing high's high is strictly above the 2 highs before it and at or above the 2 highs after it; a
     swing low mirrors this;
   - an outside bar is both a high and a low;
   - the 5 candles must be consecutive;
   - `confirmed_at` = the pivot candle's open time + 3 x 900.
3. Anchor.
   - BUY: the swing LOW in P with the largest `confirmed_at` such that `confirmed_at <= t`.
   - SELL: the swing HIGH in P with the largest `confirmed_at` such that `confirmed_at <= t`.
   - A swing confirmed by the signal candle itself (`confirmed_at = t`) is the anchor.
   - since = anchor.confirmed_at.
   - Signals that fired between the pivot candle and its confirmation belong to the previous anchor. In
     words for the page: "the first signal after the swing is confirmed".
4. Eligibility. R is ineligible, with the first reason that applies, if:
   - (a) `no_anchor`: there is no such swing;
   - (b) `hole`: C lacks a candle with an open time in [anchor.time - 1800, t - 900], i.e. the first or the
     last of those opens is missing, or two consecutive opens in that range are not exactly 900 s apart;
   - (c) `no_decided_at`: W is missing;
   - (d) `span`: W - since >= 86,400 s (strict: 86,399.999 s is eligible, 86,400.0 s is not; W is a float,
     since an integer; they are compared as floats);
   - (e) `journal_gap`: in this process, a `record()` call raised for a batch that held a row of feed F
     with signal_time in [since, t).
5. Index. Computed inside the same SQLite transaction that inserts R, and only when R was newly inserted
   (not an existing id and not dropped by the replay DUPLICATE test).
   - n = the number of rows in `signals` with the same feed, rules_version v and side s, of any origin
     (live, late, replay), with since <= signal_time < t.
   - Rows of the same `record()` batch with a smaller signal_time count (the batch is written in
     signal_time order in one transaction).
   - A row the journal skipped as DUPLICATE never counts. Legacy rows without a diagnostics row count.
   - rep_index = n + 1.
6. Value.
   - s1 = 1 if R is eligible and rep_index = 1;
   - s1 = 0 if R is eligible and rep_index >= 2;
   - s1 = NULL otherwise (never 0 for an ineligible row).
7. Storage. Written once with R (INSERT ... ON CONFLICT DO NOTHING) into `signal_diagnostics`, never updated
   or recomputed: swing_def 'A', the anchor's time and price, since, rep_index, s1, the reason, W, and
   run_first_close (the close time of the newest closed candle in this process's first answer). A later
   restart that inserts older rows changes no stored value.
8. Primary sample: origin = 'live' AND decided_at >= meta 'selection.S1.started_at' AND s1 IS NOT NULL.
   - C0 = the sample. S1 = the sample rows with s1 = 1. Skipped = the sample rows with s1 = 0.
   - S1 outcomes are the C0 rows' own outcomes.
   - Diagnostics completeness (zones, ATR baseline, news, H1 structure) never changes eligibility.
   - Pre-registered sensitivity: the same comparison on rows with since > run_first_close (single run).
   - All-origin numbers are reported apart, never blended.
9. Audit. Re-deriving rep_index from the journal counts only rows with decided_at < W, plus rows with
   decided_at = W and a smaller signal_time. A mismatch is reported and never written back.

### 3.1 Where this differs from the stage-2 shared specification, and why

The shared specification proposed "index_complete = 0 <= decided_at - since < 192 x 900" and
"s1 = rep_index == 1 and index_complete" (so 0 for an incomplete row), and a sample filtered on
"diagnostics complete". On these look-ahead and restart points this pre-registration follows the
look-ahead critic:

- the span bound is strict and frozen at 86,400 s on decided_at (not 192 x 900). Against the continuous
  chain on the history, the residual index differences of replay rows marked complete were 0 at 24 h,
  1,366 at < 192 x 900 and 3,822 with a test on signal_time; the largest decided_at - since among the live
  journal rows so far is 2.0 h, so the bound costs no live row;
- two more ineligibility reasons, `hole` and `journal_gap`;
- s1 is NULL, not 0, for an ineligible row, so the Skipped bucket holds only eligible rows;
- run_first_close is stored and the single-run comparison is pre-registered, because a restart can add
  replay rows inside a live row's swing (9 of the first 34 live rows' spans had a restart inside them;
  none changed an index so far);
- eligibility does not depend on diagnostics completeness.

`swing_index_complete = 1` is stored for every eligible row. A reader that also requires it selects the
same primary sample.

## 4. Data, storage and versions

- Journal schema 5: table `signal_diagnostics` (key: source, source_symbol, timeframe, id), insert-once.
  Diagnostics version `DIAG_VERSION = 1`, swing_def 'A', k = 2 (backend/app/core/quality.py).
- Meta keys written once by the tracker, never by the migration and never moved:
  - `diagnostics.started_at`;
  - `selection.S1.started_at`: the start of the forward sample, written by the tracker at the first
    server run with schema 5;
  - `selection.S1.evaluation`: the one frozen evaluation (section 8).
- No back-fill changes the sample: rows back-filled at a start (`backfilled = 1`) have decided_at before
  the start and never enter the forward sample.

## 5. Samples

- Forward (primary, the only one tested): section 3, item 8. Feed: the server's one feed. Rules version: 1.
  A change of feed or of rules_version ends this experiment; its rows are never pooled with these.
- Excluded from the forward sample and reported apart, never blended:
  - origin `late` and origin `replay` rows;
  - live rows without a diagnostics row;
  - ineligible live rows (s1 NULL), by reason;
  - live rows decided before `selection.S1.started_at` that have a diagnostics row: shown as
    «Эхлэхээс өмнөх амьд дохио (тайлбар, баталгаа биш)», descriptive only;
  - rows whose stored outcome predates the late-fill fix (counted as `pre_fix_late_fill`).

## 6. Outcomes and accounting

- Each row's main simulated outcome (core/simulate.py): fill only when the price touched the entry zone
  while the signal was valid; SL and TP from the fill; the order inside one M15 candle settled with its
  M1 candles or left uncertain; never "SL first".
- Late-fill fix: for origin live or late with decided_at - signal_time > 60 s (`LATE_FILL_TOLERANCE`), the
  entry window starts at decided_at (`entry_from`); M1 minutes before it are skipped; entry_from at or
  after expires_at gives no_entry. Otherwise entry_from is None. Stored rows written before the fix are
  not rewritten. The E1 shadow outcomes are unchanged.
- Outcome classes (stored columns unchanged):
  - `tp`: exit_reason tp;
  - `sl`: exit_reason sl;
  - `expired`: exit_reason time;
  - `no_entry`: state no_entry;
  - `open`: state open or pending_entry (or not worked out yet);
  - `ambiguous`: state uncertain («Дараалал тодорхойгүй»).
- closed = tp + sl + expired.
- Win rate = tp / closed, always shown as num/den with the rate.
- Net R at cost c = gross_r - c / sl_distance, with sl_distance = |fill_price - stop_loss| (the formula of
  `simulate.reprice`). The stored net_r, priced at the server's cost setting, is not used.
- Costs: $0.30 round trip (primary) and $0.60 (stress), in price units.
- ambiguous, open and no_entry never enter R or the win rate.

## 7. Gate

At least 100 closed S1 rows (tp + sl + expired, `MIN_CLOSED_S1 = 100`) in the forward sample. Before the
gate there is no evaluation and no conclusion. The page shows "X / 100 хаагдсан S1".

## 8. One frozen evaluation

- When the forward sample first has at least 100 closed S1 rows, the server computes
  `core.quality.evaluate(rows, 0.30)` once and writes its JSON into meta `selection.S1.evaluation`
  (with computed_at, the prereg SHA-256, the cost and the day count). It is never recomputed or
  overwritten, and later rows never change it. This rules out optional stopping.
- `backend/scripts/evaluate_s1.py` reads a copy of the journal read-only, checks the SHA-256 file of this
  pre-registration, refuses before the gate, refuses a second run (a guard file), re-derives the
  evaluation with `core.quality.evaluate` and writes `docs/reports/<date>-s1-forward.md` and
  `-mn.md`.
  - When the server's frozen JSON exists, it is the result. The script re-derives it from the rows as they
    stood at its computed_at (rows decided by then; a trade counts as closed only if its exit candle
    closed by then) and reports any difference; it never writes anything back.
  - When it does not exist, the script evaluates the sample cut at the close of the exit candle of the
    100th closed S1 trade (in exit order) and labels the result as computed offline.

## 9. Statistics

- Clusters: the UTC days of signal_time (floor(signal_time / 86,400)) that hold at least one closed sample row,
  sorted ascending.
- 10,000 resamples of whole days with replacement, in one draw:
  `numpy.random.default_rng(20261210).integers(0, days, size=(10000, days))`. A drawn day brings all its
  closed rows.
- Percentile 95% intervals: the 2.5th and 97.5th percentiles (`numpy.percentile`) of the resample values.
  A resample without a closed S1 row has no S1 mean and is left out of the S1 and diff intervals only.
- Statistics, each on the same resample:
  - C0: mean net R over the closed C0 rows;
  - S1: mean net R over the closed S1 rows;
  - S1 per C0 opportunity: the sum of S1 net R divided by the number of closed C0 rows;
  - diff: S1 mean minus C0 mean (paired on the same resample).
- The point estimates are the full-sample values. The same is reported at $0.60 (stress).

## 10. Pass rule

PASS if, at $0.30, the lower bound of the S1 mean is above 0 AND the lower bound of S1 minus C0 is above 0.
Anything else is NOT PASSED. The $0.60 results are reported and are not part of the rule.

A PASS is evidence for H1 in this forward sample only. It does not change the live rule or announce S1;
that is the owner's decision. NOT PASSED ends the S1 question for this rule text; a new idea needs a new
pre-registration.

## 11. Descriptive only (never part of the pass rule, never used to choose rows)

- definition B (any_pivot_since: the last confirmed pivot of either kind) and its rep index;
- definition C (the existing signals.leg_id) and its rep index;
- the rep_index distribution (1, 2, 3+);
- every diagnostics breakdown: New York session and hour, ATR regime, nearest bullish and bearish zones,
  M15 and H1 structure, news window, grade, the closed-hours flags of the swing;
- the TP-first rate tp / (tp + sl) of forward S1, shown only once tp + sl >= 100;
- signals per day, R per opportunity, maximum drawdown;
- the pre-start live block, all-origin numbers and the excluded counts;
- the single-run sensitivity (since > run_first_close), pre-registered in section 3, item 8;
- the history run in `research/2026-12-10-s1-history`.

## 12. Reused data proves nothing

The saved Binance history (2025-12-11 to 2026-11-23) and its 2026-08-11 holdout have been reused in 10 or
more evaluations (Phase 4, the 2026-11-24 and 2026-11-25 searches, the EMA 50 / 100 and SMC studies and
others). A number from them proves nothing about S1. The history run is descriptive only: S1 counts and
outcomes on that history, computed after this text was frozen, clearly labelled as reused data.

## 13. Expected timeline (information, not a rule)

On the history S1 is about 34% of C0 signals. The live journal held about 2.6 announced rows a day at the
server's uptime so far, so 100 closed S1 trades take roughly 4 to 5 months at that uptime, or a few weeks
with the server always on. Uptime, not the rule, sets the date. The gate does not change if it is slow.
