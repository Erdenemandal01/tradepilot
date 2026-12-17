# Addendum 2 to the S1 pre-registration (2026-12-10-s1-swing-first.md)

Written 2026-12-17, during the forward sample (meta `selection.S1.started_at` exists), before the S1 evaluation
gate (100 closed S1 trades) was reached. It records a change of C0's market-hours filter. The change was decided by
the owner on 2026-12-17 from the system audit of 2026-12-16 (the old rule did not know holidays or US summer time).
No C0 or S1 outcome was looked at to make it, and nothing in it depends on an outcome.

This addendum does not change the rule's choice among eligible rows, the hypothesis, the forward sample's
definition, the gate, the statistics or the pass rule. The hash file names it next to the .md, the .json and
addendum 1.

## B1. What changed

Section 2 defines C0 as the live rule with the core/filters.py H1, duplicate, stale-feed and market-hours filters.
The market-hours filter is the `closed_hours` rule of the live feed (backend/app/live.py), checked at the candle
close and at the dispatch moment. A proposal blocked by it is never journaled, so it never becomes a C0 row.

- Before: `core.pricecheck.probably_closed`: fixed UTC hours, US winter time all year, no holidays.
- From the moment in meta `market_hours.calendar_since`: `core.sessions.calendar_closed`. It uses gold's New York
  hours with US summer time by date (the daily break 17:00-18:00, closed Friday 17:00 to Sunday 18:00 New York), and
  CME's gold holiday schedule. Christmas, New Year and Good Friday are closed on their observed weekdays. Christmas
  Eve closes early when Christmas falls Tuesday to Friday. US holidays have early halts. The rules are in
  docs/WEB.md "Market hours".
- The journal's tracker writes `market_hours.calendar_since` once, at the first start of a server built with this
  change (backend/app/journal.py, `MARKET_HOURS_KEY`). It is never moved.

The signal rule (core/signal.py) did not change, so rules_version stays 1. Section 5 ends the experiment on a change
of rules_version, but that check cannot see a change of filter. This addendum is the record of that change.

## B2. Rows already stored do not change

Between `selection.S1.started_at` (2026-12-10) and 2026-12-24 18:45 UTC, the two rules agree at every quarter hour.
The same holds for every moment outside the holiday closures until the US summer-time switch on 2027-03-14 07:00 UTC.
backend/tests/test_sessions.py checks this
(`test_outside_the_holidays_the_calendar_is_the_hours_model_and_in_winter_the_old_rule`). A row decided between
S1's start and 2026-12-24 18:45 UTC (candle close and dispatch moment both before it) would therefore have been
decided the same way under the new rule. No stored row is rewritten.

## B3. What the change does from then on

- Candles that close inside a holiday closure are blocked. Before, they could become C0 rows. Examples: 2026-12-24
  from 18:45 UTC, 2026-12-25, 2027-01-01, the US-holiday halts.
- From 2027-03-14 (US summer time), closes at 21:00-21:45 UTC on Monday to Thursday are blocked (the real daily
  break), and Friday closes from 21:00 UTC are blocked. Closes at 22:00-22:45 UTC on Sunday to Thursday are no longer
  blocked.
- A blocked proposal never becomes the duplicate filter's `previous`, so the change also changes which later
  same-side proposals pass the duplicate filter: one after a reopening that was a DUPLICATE may now be sent, and the
  reverse at 22:00-22:45 UTC in summer.
- rep_index (section 3) counts the C0 rows already journaled in the swing. Which row of a swing becomes S1 = 1
  follows the same change.

## B4. How the evaluation treats it

- The primary test is unchanged. The forward sample pools the rows decided before and after the change, with the
  same gate, statistics and pass rule.
- The report also gives, apart and descriptive only, the evaluated C0 and S1 row counts decided before and after
  `market_hours.calendar_since` (backend/scripts/evaluate_s1.py, `hours_split`). The two parts are never tested
  apart.

## B5. Not covered here

The change of C0 on 2026-12-13 (commit `3fe75da`, deployed with PR #2) is the subject of its own addendum. That
addendum has not been written yet; writing it is the owner's decision.
