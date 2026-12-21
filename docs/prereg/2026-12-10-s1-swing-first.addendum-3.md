# Addendum 3 to the S1 pre-registration (2026-12-10-s1-swing-first.md)

Written 2026-12-21, during the forward sample (meta `selection.S1.started_at` exists), before the S1 evaluation gate
(100 closed S1 trades) was reached: the forward sample held 23 closed S1 trades, and the page had shown their numbers.
It records a change of C0's filters that reached the server on 2026-12-13 without an addendum; the outside audit of
2026-12-16 found the gap. Addendum 2, B5 named this addendum. Nothing in it depends on an outcome, and it changes no
selection, threshold, statistic or pass rule.

## C1. What changed

Commit `3fe75da` ("Guard signals against incomplete hourly data and closed markets", 2026-12-13 11:58 UTC) changed
`core/filters.replay`, which section 2 names as part of C0:

- (a) The H1 filter. Before: a decision at candle close `at` used the score of the H1 candles closed by `at`, the last
  known one whatever its age. After: it uses the H1 candle that closes at floor(at / 3600) x 3600; when that candle
  is missing from the closed H1 candles built from the frame, the H1 score is unknown and the proposal is blocked as
  INSUFFICIENT_BARS.
- (b) The market-hours filter at dispatch. Before: checked at the candle close only. After: a candle that the live
  feed dispatches now is also checked at the dispatch moment and blocked as MARKET_CLOSED when the market is closed
  then. Candles replayed at a start (no dispatch) keep the close test only. Addendum 2, B1 already describes the
  filter in this form.

The signal rule (core/signal.py) did not change, so rules_version stays 1. core/quality.py and core/structure.py did
not change (their LF SHA-256 values at the S1 freeze and today are the same).

It reached the server with PR #2 (`d79d654`): the release checkout moved from `238049d` (the S1 freeze build) to
`d79d654` at 2026-12-13 13:38:47 UTC, the server started at 2026-12-13 13:39:01 UTC (data/logs/tradepilot-20261213.log),
and the journal's schema 5 to 6 migration at that start wrote signals.db.v5-backup-20261213-133907. Every row decided
at or after 2026-12-13 13:39:01 UTC (1797169141) was decided under the new filters, every earlier row under the old
ones. No row of any origin was decided between 2026-12-12 10:14:34 UTC and 2026-12-14 05:30:54 UTC. No meta key marks
the change.

## C2. The no-effect check (read-only, 2026-12-21; last journal decision 2026-12-21 07:30 UTC)

At 2026-12-21 12:57:58 UTC (read-only; last journal decision 2026-12-21 12:48:23 UTC, the last forward-sample row
decided at 07:30:04 UTC) the forward sample held 54 C0 rows (54 closed) and 23 S1 rows (23 closed): 14 C0 rows
(14 closed) and 5 S1 rows (5 closed) decided before 2026-12-13 13:39:01 UTC, 40 C0 rows (40 closed) and 18 S1 rows
(18 closed) after it.

1. The stored M15 candles (data/volcone_candles.db, binance XAUUSDT, 2025-12-11 08:00 to 2026-12-21 07:15 UTC, no
   gap) were replayed with `filters.replay` of `238049d` and of today over the 1,076 candles closing from
   2026-12-10 02:45 UTC (the last close before S1's start) to 2026-12-21 07:30 UTC, with the market-hours rule in
   force at each moment (addendum 2). 0 of 1,076 decisions differ; 204 proposals are sent under each. A replay has
   no dispatch moment, so this tests (a).
2. Each of the 203 journal rows decided since S1's start (54 live, 6 late, 143 replay) has the side, score, entry and
   stored h1_score that the new rule gives on those candles.
3. The journal holds 203 of the 204 proposals the new rule sends there and none it does not send. The missing one
   (SELL, candle closing 2026-12-18 06:30 UTC) closed after the server had stopped at 06:24:57 UTC
   (data/server_runs.db) and more than 48 hours before the next start. A proposal blocked live would be missing or
   would appear only as a replay row. From 2026-12-16 13:45:59 UTC, when data/server_runs.db begins, no replay row
   is on a candle that closed while the server ran. Before that no run log exists: the 68 replay rows decided after
   the change belong to four starts, and each start's candles closed after the last journal write before it, which
   fits a server that was down; it is not proof. For the 12 rows decided at 2026-12-14 05:30:54 UTC (candles from
   2026-12-13 23:00 UTC) no open trade existed to show it; the previous run's log ends with the price source
   unreachable.
4. (b) can change a decision only when a candle is dispatched inside a closure although it closed before it; a
   candle is dispatched at most 2 candles (30 minutes) after its close, so only a close in the 30 minutes before a
   closure can be touched. No row decided after the change, and not the missing proposal, closed that near a
   closure, and no live or late row since S1's start was decided inside a closure. The rows on such candles
   (2026-12-10 and 2026-12-11, 21:45 UTC) are replay rows, which (b) never checks.

As far as the stored data can show, the change altered no decision that S1 counts. Limits: the stored candles are not
each live answer of the source (items 2 and 3 use the journal's own stored values), and before 2026-12-16 13:45 UTC
whether the server was running is known only from the journal's writes.

## C3. How the evaluation treats it

- The primary test is unchanged. The forward sample pools the rows decided before and after 2026-12-13 13:39:01 UTC,
  with the same gate, statistics and pass rule.
- The report also gives, apart and descriptive only, the evaluated C0 and S1 row counts decided before and after that
  moment (backend/scripts/evaluate_s1.py, `filters_split`, `FILTERS_SINCE = 1797169141`). The two parts are never
  tested apart.

## C4. From now on

(b) blocks a candle dispatched inside a closure even when it closed before it, for example a late dispatch after the
early close of 2026-12-24 18:45 UTC. Such a proposal never becomes a live C0 row or the duplicate filter's `previous`
in that run, as in addendum 2, B3.
