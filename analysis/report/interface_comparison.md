# Interface comparison (HW4 Part A)

Status: DRAFT written by the coding agent. The student's own observations of the
standard Langfuse annotation view are still pending and must be added below
before submission.

Trace source: live Langfuse project (308 turns pulled on 2026-11-03; the 272
`support-*` turns match `traces/support_traces.json` exactly). No offline fallback was used.

## Observations of the standard Langfuse annotation view

PENDING (student): review 5 to 10 traces in Langfuse and record what slowed you down.

## One design retained from the reference interface

Inline open coding with margin notes. The reviewer selects the exact span, types a
free-text note, and the note sits beside the highlight. The quote, step index and
trace id are saved with the note, as in `analysis/ui/index.html`. The file-backed
JSON API over `analysis/state/` is also kept.

## One design changed after inspecting the traces

The unit of review is the session, not the trace. Cartwheel writes one Langfuse
trace per user turn, and 18 of 250 sessions have several turns. The reference UI
shows each record alone and builds it from tool observations only. This interface
groups turns by `cartwheel.session_id` and rebuilds each turn from the final
generation input, so the agent's reasoning sentence, the tool call and the tool
result appear in the order they happened, followed by the final reply. Example:
in support-0240 the turn 2 and 3 replies refer to ticket #172, which only turn 1's
tool result explains.

## One limitation remaining

Suggestions are anchored by quoted text. If the same sentence occurs twice in a
step, only the first occurrence is highlighted. The map view from the
error-discovery skill was not built; cluster membership is visible only as the
`reason` text in `sample_manifest.json`.
