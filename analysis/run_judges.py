"""HW5: export labels, prepare judge inputs, split, run and test one LLM judge.

Run from the repository root:

    uv run python -m analysis.run_judges export            # HW4-polarity labels -> hw5_labels (1 = Pass)
    uv run python -m analysis.run_judges prepare           # hw5_trace_inputs.json
    uv run python -m analysis.run_judges split             # once; 20/40/40, seed 7
    uv run python -m analysis.run_judges dev analysis/prompts/<mode>-v0.txt
    uv run python -m analysis.run_judges resume-dev <judge_id>   # after an interruption; no new version
    uv run python -m analysis.run_judges test <judge_id>
    uv run python -m analysis.run_judges metrics <judge_id> dev|test   # recompute from saved predictions, no model call   # freezes the judge first

The judge model is gpt-4o-mini (handout). The trace source is pinned to the
saved inputs so every prompt version sees identical evidence.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
STATE = REPO / "analysis" / "state"
MODE = "inconsistent_record_not_flagged"
INPUTS = STATE / "hw5_trace_inputs.json"
POOL = STATE / "hw5_label_pool.json"
CACHE = REPO / "analysis" / "review_app" / "cache" / "traces.json"
JUDGE_MODEL = "gpt-4o-mini"

os.environ.setdefault("CARTWHEEL_JUDGE_TRACE_SOURCE", str(INPUTS))
from analysis.review_app._env import load_env  # noqa: E402

load_env()


def _live_hw4_labels(mode: str) -> dict[str, dict]:
    live: dict[str, dict] = {}
    for line in (STATE / "labels" / f"{mode}.jsonl").read_text().splitlines():
        row = json.loads(line)
        if not row.get("superseded_by"):
            live[row["trace_id"]] = row
    return live


def _eligible() -> list[dict]:
    """Pool items that carry a label and are not excluded."""
    live = _live_hw4_labels(MODE)
    return [i for i in json.loads(POOL.read_text())["items"] if not i.get("excluded") and i["trace_id"] in live]


def export_labels(mode: str = MODE) -> Path:
    """Write HW5 labels with 1 = Pass, 0 = Fail. HW4 files are left untouched."""
    live = _live_hw4_labels(mode)
    out = STATE / "hw5_labels" / f"{mode}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    for item in _eligible():
        src = live[item["trace_id"]]
        rows.append({"trace_id": item["trace_id"], "label": 1 - int(src["label"]), "source": src.get("source", "human"),
                     "ts": src["ts"], "label_id": src["label_id"], "scenario_id": item["scenario_id"],
                     "record_kind": item["kind"], "evidence": item["evidence"], "note": src.get("note")})
    out.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    print(f"{out}: {len(rows)} labels, {sum(r['label'] for r in rows)} Pass, {sum(1 - r['label'] for r in rows)} Fail")
    return out


def prepare_inputs() -> Path:
    """One record per labeled conversation: user turns, tool calls, tool results, replies.

    Earlier turns of the same session are included so a follow-up reply can be
    read in context. Human labels, review notes, scenario ids, roles and the
    model's private thinking are left out: they would leak the answer or are
    not part of what the user saw.
    """
    cache = json.loads(CACHE.read_text())
    turns = cache["turns"]
    session_turns = {s["session_id"]: s["turn_ids"] for s in cache["sessions"]}
    records = []
    for item in _eligible():
        turn = turns[item["trace_id"]]
        ids = session_turns[turn["session_id"]]
        messages = []
        for tid in ids[: ids.index(item["trace_id"]) + 1]:
            for step in turns[tid]["steps"]:
                kind = step["kind"]
                if kind == "user":
                    messages.append({"role": "user", "text": step["text"]})
                elif kind == "assistant":
                    messages.append({"role": "assistant", "text": step["text"]})
                elif kind == "tool_call":
                    messages.append({"role": "tool_call", "name": step.get("name"), "arguments": step.get("arguments")})
                elif kind == "tool_result":
                    messages.append({"role": "tool_result", "name": step.get("name"), "content": step.get("content")})
        records.append({"trace_id": item["trace_id"], "trace": messages})
    if INPUTS.exists():
        raise SystemExit(f"{INPUTS} already exists; keep it unchanged after the first prompt run (delete it by hand to rebuild)")
    INPUTS.write_text(json.dumps(records, ensure_ascii=False, indent=1))
    print(f"{INPUTS}: {len(records)} records")
    return INPUTS


def split_data(mode: str = MODE) -> dict[str, list[str]]:
    from analysis.helpers import split_labels

    records = json.loads(INPUTS.read_text())
    splits = split_labels(mode, fractions=(0.20, 0.40, 0.40), seed=7, min_per_class=10,
                          eligible_trace_ids=[r["trace_id"] for r in records])
    labels = {json.loads(l)["trace_id"]: json.loads(l)["label"] for l in (STATE / "hw5_labels" / f"{mode}.jsonl").read_text().splitlines()}
    for name, ids in splits.items():
        print(f"{name:<5} {len(ids):>3}  Pass {sum(labels[i] for i in ids):>3}  Fail {sum(1 - labels[i] for i in ids):>3}")
    return splits


def run_development(mode: str, prompt_path: str) -> dict:
    from analysis.helpers import judge_alignment, register_judge, run_judge

    record = register_judge(mode=mode, prompt_text=Path(prompt_path).read_text(), judge_model=JUDGE_MODEL)
    judge_id = record["judge_id"]
    run_judge(judge_id, split="dev", batch_size=10)
    metrics = judge_alignment(judge_id, split="dev")
    out = REPO / "analysis" / "report" / f"dev-{judge_id}.json"
    out.write_text(json.dumps(metrics, indent=2, default=str))
    print(judge_id, json.dumps({k: metrics.get(k) for k in ("tpr", "tnr", "confusion", "tpr_ci", "tnr_ci")}, default=str))
    return metrics


def resume_development(judge_id: str) -> dict:
    """Finish an interrupted development run without registering a new version."""
    from analysis.helpers import judge_alignment, run_judge

    run_judge(judge_id, split="dev", batch_size=10)
    metrics = judge_alignment(judge_id, split="dev")
    (REPO / "analysis" / "report" / f"dev-{judge_id}.json").write_text(json.dumps(metrics, indent=2, default=str))
    print(judge_id, json.dumps({k: metrics.get(k) for k in ("tpr", "tnr", "confusion", "tpr_ci", "tnr_ci")}, default=str))
    return metrics


def run_test(judge_id: str) -> dict:
    from analysis.helpers import freeze_judge, judge_alignment, run_judge

    freeze_judge(judge_id)
    run_judge(judge_id, split="test", batch_size=10)
    metrics = judge_alignment(judge_id, split="test")
    out = REPO / "analysis" / "report" / f"test-{judge_id}.json"
    out.write_text(json.dumps(metrics, indent=2, default=str))
    print(judge_id, json.dumps({k: metrics.get(k) for k in ("tpr", "tnr", "confusion", "tpr_ci", "tnr_ci")}, default=str))
    return metrics


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "export":
        export_labels()
    elif cmd == "prepare":
        prepare_inputs()
    elif cmd == "split":
        split_data()
    elif cmd == "dev":
        run_development(MODE, sys.argv[2])
    elif cmd == "resume-dev":
        resume_development(sys.argv[2])
    elif cmd == "metrics":
        # Recompute from saved predictions only; no model call. Use this on camera.
        from analysis.helpers import judge_alignment

        m = judge_alignment(sys.argv[2], split=sys.argv[3])
        print(json.dumps({k: m[k] for k in ("judge_id", "split", "n", "tp", "fn", "tn", "fp", "tpr", "tpr_interval", "tnr", "tnr_interval")}, indent=2))
    elif cmd == "test":
        run_test(sys.argv[2])
    else:
        print(__doc__)
