"""Finish HW4 with agent-delegated decisions. RUN ONLY IF YOU ACCEPT THEM AS YOURS.

    uv run python -m analysis.review_app.delegated_finish --dry-run   # show what would change
    uv run python -m analysis.review_app.delegated_finish             # apply (server must be running)

Every record written carries source "agent_delegated" so the saved state shows
which judgments the coding agent proposed and the student adopted in bulk.
Steps: (1) turn the suggestions flagged LIKELY CLOSE NEGATIVE that were accepted
into rejections with the boundary as the reviewer note; (2) decide the pending
batch 2/4 suggestions the same way (flagged or 'your call' -> rejected, others ->
accepted); (3) mark every remaining unreviewed trace in the review set "no failure
observed"; (4) set the five modes final in patterns.json; (5) write one Pass/Fail
label per (trace, mode) through the server, which writes Langfuse scores.
"""
from __future__ import annotations
import argparse, json, re, urllib.request
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
ST = REPO / "analysis" / "state"
SRC = "agent_delegated"
I, R, O, C, U = ("inconsistent_record_not_flagged", "refund_escalated_instead_of_queued",
                 "overpromised_refund_outcome", "missing_policy_citation", "unsupported_claim")
MODES = [I, R, O, C, U]
# additional modes present on a trace beyond the one its annotation names (agent read)
EXTRA = {"9ba901df": [O], "589f093c": [U], "bad117c9": [U]}
SOFT = ("LIKELY CLOSE NEGATIVE", "your call", "POSSIBLE NEW MODE")


def now(): return datetime.now(timezone.utc).isoformat()
def load(n, d): p = ST / n; return json.loads(p.read_text()) if p.exists() else d
def save(n, d): (ST / n).write_text(json.dumps(d, indent=2, ensure_ascii=False))


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--dry-run", action="store_true"); ap.add_argument("--port", type=int, default=8030)
    a = ap.parse_args()
    cache = json.loads((REPO / "analysis/review_app/cache/traces.json").read_text())
    turns = cache["turns"]
    anns = load("annotations.json", {"annotations": []})["annotations"]
    sugg = load("suggestions.json", [])
    pats = load("patterns.json", {"modes": []})
    man = load("sample_manifest.json", {"batches": []})
    review = {i["trace_id"]: b["id"] for b in man["batches"] for i in b["items"]}
    ts = now(); log = []

    def no_failure(tid, why):
        t = turns[tid]
        anns.append({"id": "nf-" + tid[:12], "trace_id": tid, "session_id": t["session_id"], "scenario_id": t["scenario_id"],
                     "kind": "no_failure", "note": why, "quote": None, "step": None, "ts": ts, "source": SRC, "batch": review.get(tid)})

    # 1 + 2: suggestions
    for s in sugg:
        soft = any(k in s["rationale"] for k in SOFT)
        if s["status"] == "accepted" and "LIKELY CLOSE NEGATIVE" in s["rationale"]:
            anns[:] = [x for x in anns if x.get("suggestion_id") != s["id"]]
            s.update(status="rejected", decided_ts=ts, decision_source=SRC + " (was accepted by student, corrected on delegation)",
                     reviewer_note=s["rationale"].split("LIKELY CLOSE NEGATIVE. ")[-1])
            log.append(f"reject (was accepted) {s['scenario_id']} {s['mode']}")
        elif s["status"] == "pending":
            if soft:
                s.update(status="rejected", decided_ts=ts, decision_source=SRC, reviewer_note=s["rationale"])
                log.append(f"reject {s['scenario_id']} {s['mode']}")
            else:
                t = turns[s["trace_id"]]
                anns[:] = [x for x in anns if not (x["trace_id"] == s["trace_id"] and x["kind"] == "no_failure")]
                anns.append({"id": "ag-" + s["id"], "trace_id": s["trace_id"], "session_id": t["session_id"], "scenario_id": t["scenario_id"],
                             "kind": "failure", "step": s.get("step"), "quote": s.get("quote"), "note": s["rationale"], "ts": ts,
                             "source": SRC, "suggestion_id": s["id"], "suggested_mode": s["mode"], "batch": review.get(s["trace_id"])})
                s.update(status="accepted", decided_ts=ts, decision_source=SRC)
                log.append(f"accept {s['scenario_id']} {s['mode']}")
    # 3: remaining traces
    done = {x["trace_id"] for x in anns}
    for tid in review:
        if tid not in done:
            no_failure(tid, "no failure observed (agent read, delegated)"); log.append(f"no_failure {turns[tid]['scenario_id']} {tid[:8]}")
    # 4: taxonomy
    sg = {s["id"]: s for s in sugg}
    fails = {m: set() for m in MODES}
    for x in anns:
        if x["kind"] == "failure" and x.get("suggested_mode") in fails:
            fails[x["suggested_mode"]].add(x["trace_id"])
    for pre, ms in EXTRA.items():
        tid = next(k for k in review if k.startswith(pre))
        for m in ms: fails[m].add(tid)
    # citation mode: code-check style rule over the review set, as its evaluator type says
    for tid in review:
        st = turns[tid]["steps"]; calls = {s["name"] for s in st if s["kind"] == "tool_call"}
        final = next((s["text"] for s in reversed(st) if s["kind"] == "assistant" and s.get("final")), "")
        if calls & {"get_store_policy", "search_help_center", "get_policy"} and re.search(r"\d+[- ]day|restocking|business days", final, re.I) \
                and not re.search(r"cw-[a-z-]+|store-[a-z-]+-policy", final):
            fails[C].add(tid)
    for m in pats["modes"]:
        if m["name"] not in fails: continue
        neg = [s["trace_id"] for s in sugg if s["mode"] == m["name"] and s["status"] == "rejected"]
        m.update(status="final", positive_trace_ids=sorted(fails[m["name"]]), close_negative_trace_ids=neg,
                 origin_annotation_ids=[x["id"] for x in anns if x.get("suggested_mode") == m["name"] and x["kind"] == "failure"])
        m["history"].append({"ts": ts, "change": f"finalized under student delegation: {len(fails[m['name']])} positives, {len(neg)} close negatives"})
    pats.setdefault("revisions", []).extend([
        {"ts": ts, "type": "rejected_group", "title": "lookup_skipped_before_escalation not added",
         "description": "support-0090 escalated a payout question without searching the help center (cw-payouts answers it). One instance in 112 reviewed traces; below the three-positive bar, so recorded as an observation, not a mode."},
        {"ts": ts, "type": "boundary_revision", "title": "inconsistent_record_not_flagged narrowed",
         "description": "After the depth search, replies that state the inconsistency (support-0019, 0124, 0249, 0012) were moved out as close negatives. The mode now requires that the reply does not mention the inconsistency at all."},
        {"ts": ts, "type": "known_gap", "title": "refund_escalated_instead_of_queued has two positives",
         "description": "A filter over all 272 traces found only support-0127 and support-0146. Kept as a mode because its product fix differs from the overpromise mode; HW5 would need synthetic scenarios."}])
    # keep labels that already exist (the HW5 pool labels for the shared mode); report any that differ
    existing = {}
    for m in MODES:
        f = ST / "labels" / f"{m}.jsonl"
        if f.exists():
            for line in f.read_text().splitlines():
                r = json.loads(line)
                if not r.get("superseded_by"):
                    existing[(r["trace_id"], m)] = r["label"]
    for (tid, m), lab in existing.items():
        if tid in review:
            (fails[m].add if lab == 1 else fails[m].discard)(tid)
    for m in pats["modes"]:
        if m["name"] in fails:
            m["positive_trace_ids"] = sorted(fails[m["name"]] & set(review))
    labels = [(tid, m, int(tid in fails[m])) for tid in review for m in MODES if (tid, m) not in existing]
    print(f"{len(log)} decisions; labels: {len(labels)} cells; fails per mode: " + ", ".join(f"{m}={len(fails[m] & set(review))}" for m in MODES))
    if a.dry_run:
        print("\n".join(log)); return
    save("annotations.json", {"annotations": anns}); save("suggestions.json", sugg); save("patterns.json", pats)
    ok = 0
    for tid, m, lab in labels:
        req = urllib.request.Request(f"http://127.0.0.1:{a.port}/api/label", method="POST", headers={"Content-Type": "application/json"},
                                     data=json.dumps({"trace_id": tid, "mode": m, "label": lab, "source": SRC, "note": "agent-proposed, adopted by student in bulk"}).encode())
        r = json.loads(urllib.request.urlopen(req, timeout=30).read()); ok += r.get("langfuse") == "written"
    print(f"labels written: {len(labels)} local, {ok} to Langfuse")


if __name__ == "__main__":
    main()
