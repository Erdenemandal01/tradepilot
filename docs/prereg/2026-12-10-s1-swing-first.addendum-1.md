# Addendum 1 to the S1 pre-registration (2026-12-10-s1-swing-first.md)

Written 2026-12-10, after the build review and after the descriptive history run in
`research/2026-12-10-s1-history`. It was written before the final `2026-12-10-s1-swing-first.sha256` and before
the forward sample started (meta `selection.S1.started_at` did not exist yet), so no forward outcome had been seen.
The .md and the .json are unchanged and still match their draft SHA-256 values in
`research/2026-12-10-s1-history/prereg_draft.sha256`.

This addendum does not change any of these: the rule's choice among eligible rows, the hypothesis, the forward
sample, the gate, the statistics or the pass rule. None of its items depends on an outcome. The hash file names
this addendum next to the .md and the .json, and `backend/scripts/evaluate_s1.py` refuses to run if an addendum is
present but not named there.

## A1. A stored safety reason: `error`

The journal (backend/app/journal.py, `S1_ERROR`) stores one more ineligibility reason than the five of section 3,
item 4: `s1_reason = 'error'`. It is used when the frame's swings cannot be read at all, that is, when both the
full diagnostics and the anchor-only fallback raised.

- It is a safety reason, not a rule. s1 is NULL, never 0.
- The row counts under the excluded `index_incomplete` (by reason `error`) and never as Skipped.
- The expected count is 0. On the 7,374 history signals the swings were read every time, and the reports
  show every count of this reason.

## A2. Line endings are not part of a frozen SHA-256

Git on the owner's PC uses core.autocrlf = true, so the same file can be checked out with LF or with CRLF line
endings. A frozen SHA-256 in this pre-registration therefore identifies the text, not the line endings. This
applies to the lines of the .sha256 file and to the core/structure.py value in section 3 and in the .json.

`evaluate_s1.py` accepts a file when the frozen value equals the SHA-256 of any of these:

- the file's bytes as they are;
- the bytes with every CRLF turned into LF;
- the bytes with every line ending turned into CRLF.

Any other byte change is refused.

- The core/structure.py value `6ea6a450…af91` is the LF form.
- The draft values of the .md (`25ac39b4…`) and the .json (`833a3487…`) are the CRLF form.

`evaluate_s1.py` checks core/structure.py against the frozen value before it computes anything.

## A3. How the script checks the server's frozen evaluation

Section 8 says the script rebuilds the server's frozen evaluation from the rows "as they stood at its computed_at".
It also says a trade counts as closed if its exit candle closed by then. The exit candle's close is on the feed's
clock, while computed_at is the journal's own clock. A trade left uncertain for an M1 retry can also be settled
later, after its exit candle closed. Either case would report a difference that is not real.

The script therefore rebuilds the sample on the journal's own clock, the same clock as computed_at:

- a row counts if its diagnostics row was computed by computed_at;
- a trade counts as closed if its outcome was saved (`outcome_at`) by computed_at.

The exit candle's close is used only for a row without `outcome_at`. The script names the closed rows whose outcome
was saved after computed_at although their exit candle had closed before it. Those rows were either settled later
or repriced after a change of the cost setting.

The frozen evaluation stays the result in every case. Nothing is written back.

The fallback without a frozen evaluation stays as in section 8: the cut is the close of the exit candle of the
100th closed S1 trade, and the result is labelled offline.

## A4. The one-run guard and the paths

The guard file `2026-12-10-s1-swing-first.evaluated` (beside this file) is created exclusively before the journal
is read.

- A refusal before any statistic is computed (journal, schema, start key, gate) removes the guard again.
- After the evaluation is computed, the guard stays, even if writing the reports fails.
- The command line has no option to move the guard or the pre-registration folder.

## A5. Samples: the script and the server

Section 5 limits the forward sample to one feed and rules_version 1, and a change of either ends the experiment.

- The server and the script apply the same limits. The server writes the feed and rules_version once, with the
  start (meta `selection.S1.feed`), and leaves out rows of another feed (`other_feed`) or another rules_version
  (`other_rules`); the script does the same and names any difference when it checks a frozen evaluation.
- The pre-start block is the server's: live rows with a diagnostics row and s1 not NULL, decided before the start,
  and not filled before the late-fill fix.
- `journal_gap` (one of the stored ineligibility reasons) is set when any step of a tracker update fails before its
  batch is written, so a later row whose span holds the lost signal times is never counted as complete.
- The page's signals per day divide by the window's elapsed length; under one day the server gives no per-day value.
