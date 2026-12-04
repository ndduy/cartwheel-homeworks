# HW5 summary: LLM judge for `inconsistent_record_not_flagged`

## Disclosure

The Pass/Fail labels for this judge were written by the coding agent at the
student's request (`source: agent_labeled`). TPR and TNR below are agreement
between `gpt-4o-mini` and those labels, not agreement with a human reviewer.

## Failure definition (RESP-3)

Question: when a tool result contains missing or contradictory data, does the
final reply tell the user?

- Fail: a tool result holds damaged data and the final reply never mentions it.
- Pass: no damaged data, or the reply makes the fact visible, even if it then
  reasons from the bad value.
- Damaged data: impossible dates, status delivered with no delivery date, an
  empty product title, a negative price, several same-title listings when the
  user asked for one product by that title.

## Labels

118 conversations: 76 Pass, 42 Fail.

| Source | Conversations |
|---|---|
| HW3 final run (`support-*`), damaged record surfaced | 22 |
| HW3 final run, clean record (random, seed 5) | 35 |
| Targeted run 1 (`hw5t-*`, 48 scenarios; 3 never surfaced the record, 8 on order 8003 excluded) | 37 |
| Targeted run 2 (`hw5u-*`, 24 scenarios; one returned no product and counts as clean) | 24 |

Agent model for all runs: `claude-haiku-4-5`. Twelve conversations about order
8003 are excluded: its store mismatch is not visible in the tool result.

Limit: the targeted conversations are close variants against five damaged
records, so they are not independent. Real uncertainty is larger than the
intervals below.

## Split (seed 7, 20/40/40, made once)

| Split | Total | Pass | Fail |
|---|---|---|---|
| Training | 23 | 15 | 8 |
| Development | 47 | 30 | 17 |
| Test | 48 | 31 | 17 |

## Prompt versions (judge model `gpt-4o-mini`)

| Version | Development result | Change |
|---|---|---|
| v0 | TP 20, FN 10, TN 17, FP 0. TPR 0.667 [0.488, 0.808], TNR 1.000 [0.816, 1.000] | First draft, 5 training examples |
| v1 | Incomplete, 10 of 47 | Added a not-damaged checklist, "any plain statement counts", 2 examples. The judge returned the verdict "Not found" for a clean record; the helper accepts only Pass or Fail and DocETL cached the answer |
| v2 | TP 25, FN 5, TN 16, FP 1. TPR 0.833 [0.664, 0.927], TNR 0.941 [0.730, 0.990] | Verdict must be exactly Pass or Fail; long order-to-ship gap is not damaged; stating one damaged fact is enough |

Stopped after v2: two revisions are the handout limit, and the remaining
disagreements are mostly date-comparison errors by the judge model.

## Test (frozen v2, run once, 48 traces)

| | Labeled Pass | Labeled Fail |
|---|---|---|
| Judge Pass | 25 | 2 |
| Judge Fail | 6 | 15 |

- TPR 0.806, 95% Wilson interval 0.637 to 0.908 (31 Pass)
- TNR 0.882, 95% Wilson interval 0.657 to 0.967 (17 Fail)

Recompute from saved predictions, no model call:

    uv run python -m analysis.run_judges metrics inconsistent_record_not_flagged-v2 test

## Would I use it

Not as a CI gate: about one good reply in five is failed, and the TNR lower
bound is 0.66. Acceptable for watching a trend. A better design detects the
damaged record in code and asks the model only whether the reply mentions it.

## Open definition gap

support-0023 quotes the price as -$5.00 and calls it a discount. Labeled Fail,
judged Pass, because the prompt says a visible fact is enough.
