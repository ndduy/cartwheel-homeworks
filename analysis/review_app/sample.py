"""Build and extend ``analysis/state/sample_manifest.json`` for the HW4 review set.

The handout's four batches, one subcommand each (run from the repository root):

    uv run python -m analysis.review_app.sample uniform  --batch 1 --n 15 --seed 41
    uv run python -m analysis.review_app.sample cluster  --batch 1 --n 15 --seed 41 --k 8
    uv run python -m analysis.review_app.sample stratify --batch 2 --n 30 --dimension role --seed 42
    uv run python -m analysis.review_app.sample add      --batch 3 --ids <id,id,...> --reason "depth search: <mode>"
    uv run python -m analysis.review_app.sample uniform  --batch 4 --n 15 --seed 44
    uv run python -m analysis.review_app.sample show

Rules enforced here:
* The population is the ``support`` set (HW3 final run) unless ``--set`` says otherwise.
* A trace already in the manifest is never picked again, so no trace counts
  toward two batches.
* When a picked trace belongs to a multi-turn session, the session's other
  turns are added to the same batch with reason ``same session as <id>`` so a
  conversation is always reviewed whole. Counts reported by ``show`` separate
  the two.
* Selection never looks at outcomes, model predictions or heuristics; a
  depth-search batch (``add``) records the human-readable reason the agent gave.
"""

from __future__ import annotations

import argparse
import json
import random
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from analysis.helpers.selection import _feature_vector, _kmeans, _standardize

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
CACHE = HERE / "cache" / "traces.json"
MANIFEST = REPO / "analysis" / "state" / "sample_manifest.json"


def _load() -> tuple[dict[str, Any], dict[str, Any]]:
    cache = json.loads(CACHE.read_text())
    manifest = (
        json.loads(MANIFEST.read_text())
        if MANIFEST.exists()
        else {"population": {}, "batches": []}
    )
    return cache, manifest


def _save(manifest: dict[str, Any]) -> None:
    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST.write_text(json.dumps(manifest, indent=2, ensure_ascii=False))


def _population(cache: dict[str, Any], set_name: str) -> list[dict[str, Any]]:
    turns = [t for t in cache["turns"].values() if t.get("set") == set_name]
    turns.sort(key=lambda t: (t.get("scenario_id") or "", t.get("timestamp") or ""))
    return turns


def _in_manifest(manifest: dict[str, Any]) -> set[str]:
    return {i["trace_id"] for b in manifest["batches"] for i in b["items"]}


def _expand_sessions(
    picks: list[dict[str, Any]], cache: dict[str, Any], taken: set[str]
) -> list[dict[str, Any]]:
    """Add the sibling turns of each picked trace's session."""
    by_session: dict[str, list[str]] = {s["session_id"]: s["turn_ids"] for s in cache["sessions"]}
    out = list(picks)
    have = {p["trace_id"] for p in picks} | taken
    for p in picks:
        turn = cache["turns"][p["trace_id"]]
        for sib in by_session.get(turn.get("session_id"), []):
            if sib not in have:
                out.append(
                    {
                        "trace_id": sib,
                        "scenario_id": turn.get("scenario_id"),
                        "reason": f"same session as {p['trace_id'][:8]}",
                        "session_fill": True,
                    }
                )
                have.add(sib)
    return out


def _item(t: dict[str, Any], reason: str) -> dict[str, Any]:
    return {"trace_id": t["trace_id"], "scenario_id": t.get("scenario_id"), "reason": reason}


def _add_batch(manifest, cache, batch, method, description, items, params):
    taken = _in_manifest(manifest)
    items = [i for i in items if i["trace_id"] not in taken]
    items = _expand_sessions(items, cache, taken)
    bid = f"b{batch}-{method}"
    existing = next((b for b in manifest["batches"] if b["id"] == bid), None)
    if existing:
        existing["items"].extend(items)
        existing.setdefault("history", []).append({"ts": _now(), "added": len(items), **params})
    else:
        manifest["batches"].append(
            {
                "id": bid,
                "batch": batch,
                "method": method,
                "description": description,
                "created": _now(),
                "params": params,
                "items": items,
            }
        )
    return items


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------


def cmd_uniform(args, cache, manifest):
    pool = [t for t in _population(cache, args.set) if t["trace_id"] not in _in_manifest(manifest)]
    rng = random.Random(args.seed)
    picks = [_item(t, f"uniform random (seed {args.seed})") for t in rng.sample(pool, min(args.n, len(pool)))]
    return _add_batch(manifest, cache, args.batch, "uniform", "uniformly sampled traces", picks,
                      {"seed": args.seed, "n": args.n, "pool": len(pool)})


def cmd_cluster(args, cache, manifest):
    pop = _population(cache, args.set)
    taken = _in_manifest(manifest)
    vectors = _standardize([_feature_vector(t) for t in pop])
    assign = _kmeans(vectors, k=args.k, seed=args.seed)
    # centroid per cluster
    cent: dict[int, list[float]] = {}
    members: dict[int, list[int]] = defaultdict(list)
    for i, c in enumerate(assign):
        members[c].append(i)
    for c, idx in members.items():
        cent[c] = [sum(vectors[i][d] for i in idx) / len(idx) for d in range(len(vectors[0]))]
    ranked: dict[int, list[int]] = {}
    for c, idx in members.items():
        ranked[c] = sorted(
            (i for i in idx if pop[i]["trace_id"] not in taken),
            key=lambda i: sum((a - b) ** 2 for a, b in zip(vectors[i], cent[c])),
        )
    picks: list[dict[str, Any]] = []
    order = sorted(members, key=lambda c: -len(members[c]))
    while len(picks) < args.n and any(ranked[c] for c in order):
        for c in order:
            if ranked[c] and len(picks) < args.n:
                i = ranked[c].pop(0)
                picks.append(_item(pop[i], f"cluster {c} representative (size {len(members[c])})"))
    sizes = {int(c): len(v) for c, v in sorted(members.items())}
    return _add_batch(manifest, cache, args.batch, "cluster", "k-means cluster representatives on trace features",
                      picks, {"seed": args.seed, "k": args.k, "n": args.n, "cluster_sizes": sizes,
                              "features": ["turn_count", "tool_call_count", "distinct_tools", "has_retrieval", "tokens"]})


def _dimension_value(t: dict[str, Any], dim: str) -> str:
    if dim == "role":
        return str(t.get("role"))
    if dim == "tools":
        return ",".join(sorted(set(t.get("tools") or []))) or "none"
    if dim == "tool_count":
        return str(len(t.get("tools") or []))
    if dim == "first_tool":
        tools = t.get("tools") or []
        return tools[0] if tools else "none"
    if dim == "multi_turn":
        return "multi" if t.get("history_message_count", 0) > 2 else "single"
    raise SystemExit(f"unknown dimension {dim}")


def cmd_stratify(args, cache, manifest):
    pool = [t for t in _population(cache, args.set) if t["trace_id"] not in _in_manifest(manifest)]
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for t in pool:
        groups[_dimension_value(t, args.dimension)].append(t)
    rng = random.Random(args.seed)
    values = sorted(groups)
    per = {v: 0 for v in values}
    # round-robin allocation, so small strata are represented, capped by stratum size
    remaining = args.n
    while remaining > 0 and any(per[v] < len(groups[v]) for v in values):
        for v in values:
            if remaining and per[v] < len(groups[v]):
                per[v] += 1
                remaining -= 1
    picks = []
    for v in values:
        chosen = rng.sample(groups[v], per[v])
        picks.extend(_item(t, f"{args.dimension}={v}") for t in chosen)
    return _add_batch(manifest, cache, args.batch, f"stratified_{args.dimension}",
                      f"traces distributed across values of {args.dimension}", picks,
                      {"seed": args.seed, "n": args.n, "dimension": args.dimension,
                       "stratum_sizes": {v: len(groups[v]) for v in values}, "allocated": per})


def cmd_add(args, cache, manifest):
    ids = [i.strip() for i in args.ids.split(",") if i.strip()]
    by_prefix = {}
    for tid, t in cache["turns"].items():
        by_prefix[tid] = t
    picks = []
    for i in ids:
        match = [t for tid, t in by_prefix.items() if tid.startswith(i) or t.get("scenario_id") == i]
        if len(match) != 1:
            raise SystemExit(f"id {i!r} matched {len(match)} traces")
        picks.append(_item(match[0], args.reason))
    return _add_batch(manifest, cache, args.batch, args.method, args.description or args.reason, picks,
                      {"reason": args.reason})


def cmd_show(args, cache, manifest):
    taken = _in_manifest(manifest)
    print(f"review set: {len(taken)} distinct traces")
    for b in manifest["batches"]:
        fills = sum(1 for i in b["items"] if i.get("session_fill"))
        roles = Counter(cache["turns"][i["trace_id"]].get("role") for i in b["items"])
        print(f"  {b['id']:<28} {len(b['items']):>3} traces ({fills} session fills)  roles={dict(roles)}")
    return []


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--set", default="support")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("uniform"); p.add_argument("--batch", type=int, required=True); p.add_argument("--n", type=int, default=15); p.add_argument("--seed", type=int, default=41)
    p = sub.add_parser("cluster"); p.add_argument("--batch", type=int, required=True); p.add_argument("--n", type=int, default=15); p.add_argument("--seed", type=int, default=41); p.add_argument("--k", type=int, default=8)
    p = sub.add_parser("stratify"); p.add_argument("--batch", type=int, required=True); p.add_argument("--n", type=int, default=30); p.add_argument("--dimension", required=True); p.add_argument("--seed", type=int, default=42)
    p = sub.add_parser("add"); p.add_argument("--batch", type=int, required=True); p.add_argument("--ids", required=True); p.add_argument("--reason", required=True); p.add_argument("--method", default="depth_search"); p.add_argument("--description", default="")
    sub.add_parser("show")
    args = ap.parse_args()
    cache, manifest = _load()
    if not manifest.get("population"):
        pop = _population(cache, args.set)
        manifest["population"] = {
            "set": args.set,
            "trace_count": len(pop),
            "session_count": len({t.get("session_id") for t in pop}),
            "cache_source": cache.get("source"),
            "cache_built_at": cache.get("built_at"),
        }
    added = {"uniform": cmd_uniform, "cluster": cmd_cluster, "stratify": cmd_stratify, "add": cmd_add, "show": cmd_show}[args.cmd](args, cache, manifest)
    if args.cmd != "show":
        _save(manifest)
        fills = sum(1 for i in added if i.get("session_fill"))
        print(f"batch {args.batch} {args.cmd}: added {len(added)} traces ({len(added)-fills} picks + {fills} session fills); review set now {len(_in_manifest(manifest))}")
        for i in added:
            print(f"  {i['trace_id'][:8]}  {i.get('scenario_id')}  {i['reason']}")


if __name__ == "__main__":
    main()
