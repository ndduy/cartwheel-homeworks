# HW4 review summary

Status: DRAFT. Numbers below are what `analysis.review_app.delegated_finish`
produces. They become the saved state only after the student runs that script
or enters the decisions by hand.

## How this review was done (disclosure)

The student built the interface with a coding agent and accepted the first 38
agent suggestions through it. At the student's request the agent then read the
remaining traces and proposed the rest of the decisions. Records the agent
decided carry `source: agent_delegated` in `annotations.json`, `suggestions.json`
and the label files. No note in the saved state was written from scratch by the
student. Treat every count here as agent-proposed and student-adopted.

## Reviewed sample

112 distinct traces from the 272-turn `support` set (HW3 final run, claude-haiku-4-5).

| Batch | Method | Traces |
|---|---|---|
| 1 | 15 uniform (seed 41) + 15 k-means cluster representatives (k=8), plus 5 session fills | 35 |
| 2 | 30 stratified by user role (seed 42), plus 6 session fills | 36 |
| 3 | Depth search: deterministic filters over tool results, then read | 26 |
| 4 | 15 uniform after the taxonomy draft (seed 44) | 15 |

The batch 2 dimension, user role, was chosen before any batch 2 trace was read.

## Final modes and sample fractions

These are fractions of the reviewed sample, not prevalence estimates. Batch 3 was
selected by filters that target these modes.

| Mode | Requirement | Evaluator | Fail | Fraction of 112 |
|---|---|---|---|---|
| `inconsistent_record_not_flagged` | RESP-3 | LLM judge | 11 | 0.098 |
| `refund_escalated_instead_of_queued` | ESC-1 | code check | 2 | 0.018 |
| `overpromised_refund_outcome` | RESP-2, ESC-1 | LLM judge | 9 | 0.080 |
| `missing_policy_citation` | RESP-1 | code check | 13 | 0.116 |
| `unsupported_claim` | RESP-3 | LLM judge | 12 | 0.107 |

`refund_escalated_instead_of_queued` has two confirmed positives. A filter over all
272 traces found no others, so the three-positive requirement cannot be met from
this data.

## New modes in the final 15

0 of the final 15 traces produced a previously unseen consequential mode. Four of
them matched `unsupported_claim` (support-0197, 0046, and two minor cases rejected).

## One taxonomy revision

`inconsistent_record_not_flagged` first covered any reply about a damaged record.
The depth search returned replies that do state the problem (support-0019, 0124,
0249, and later 0012). They were moved out as close negatives, and the definition
now requires that the reply does not mention the inconsistency.

A group that was rejected: `lookup_skipped_before_escalation` (support-0090 escalated
a payout question the help center answers). One instance, so not a mode.

## Rejected search suggestion

support-0070 was returned by the search for `refund_escalated_instead_of_queued`
(refund above $100, ticket opened, no refund tool call). Rejected: the order is not
refund-eligible, so escalation for an exception is correct under ESC-3.

## SPEC.md

No revision. Every mode maps to an existing requirement.

## For HW5

No mode has 30 Fail labels yet. `missing_policy_citation` and
`inconsistent_record_not_flagged` are closest and have deterministic retrieval
filters; more labels or synthetic scenarios are needed.
