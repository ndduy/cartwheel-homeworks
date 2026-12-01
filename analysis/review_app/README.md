# HW4 review interface

Student-built review interface for Homework 4 (human trace review and failure
taxonomy). Adapted from the reference `analysis/server.py` and
`analysis/ui/index.html` after inspecting the HW3 traces; see
`analysis/report/interface_comparison.md` for what was kept and changed.

## Run

```bash
# 1. build the trace cache from Langfuse (LANGFUSE_* read from .env)
uv run python -m analysis.review_app.build_traces
#    offline fallback (record the reason in interface_comparison.md):
uv run python -m analysis.review_app.build_traces --from-export traces/support_traces.json

# 2. sample the review set (handout batches; never looks at outcomes)
uv run python -m analysis.review_app.sample uniform  --batch 1 --n 15 --seed 41
uv run python -m analysis.review_app.sample cluster  --batch 1 --n 15 --seed 41 --k 8
uv run python -m analysis.review_app.sample stratify --batch 2 --n 30 --dimension role
uv run python -m analysis.review_app.sample add      --batch 3 --ids <id,...> --reason "depth search: <mode>"
uv run python -m analysis.review_app.sample uniform  --batch 4 --n 15 --seed 44
uv run python -m analysis.review_app.sample show

# 3. serve
uv run python -m analysis.review_app.server        # http://127.0.0.1:8030/
```

## Files

| path | role |
|---|---|
| `build_traces.py` | pulls traces, reconstructs each turn's steps from the final generation input + trace output, groups turns by `cartwheel.session_id`, writes `cache/traces.json` (gitignored) |
| `sample.py` | builds `analysis/state/sample_manifest.json`; one trace never counts toward two batches; sibling turns of a sampled multi-turn session are added as `session_fill` |
| `server.py` | stdlib HTTP server; JSON API over `analysis/state/`; `POST /api/label` writes a Langfuse score then mirrors to `analysis/state/labels/<mode>.jsonl` |
| `ui/index.html` | single-file app: review (conversation + margin notes), taxonomy, labels grid, suggestions queue, progress, SPEC.md drawer |

## State written (committed)

- `analysis/state/sample_manifest.json` — batches, methods, seeds, reasons.
- `analysis/state/annotations.json` — open codes (`kind: failure`) and `no_failure` records, with quote, step, source (`human` / `accepted_suggestion`) and edit history.
- `analysis/state/patterns.json` — modes (`candidate` / `final` / `rejected`) with definition, boundary, requirement source, evaluator type, positives, close negatives, origin annotation ids, history; plus `revisions`.
- `analysis/state/suggestions.json` — agent suggestions with `status` pending / accepted / rejected and the reviewer's note (rejections are kept).
- `analysis/state/labels/<mode>.jsonl` — append-only per-trace labels (1 = failure present), flips mark the prior record `superseded_by`; compatible with `analysis/helpers/tools.py:_load_labels`.

## Conventions

- Review unit is the session; the label unit is the trace (one Langfuse trace per user turn).
- Only accepted binary judgments go to Langfuse (score named after the mode, value 0/1). Open codes stay local.
- The agent edits `patterns.json`, `suggestions.json`, and the manifest; the human edits annotations and labels through the UI. The UI polls every 3 s and shows a toast when the agent pushes something.
