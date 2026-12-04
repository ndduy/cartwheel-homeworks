"""Pull Cartwheel traces and build the conversation cache for the review app.

Usage (from the repository root):

    uv run python -m analysis.review_app.build_traces                 # live Langfuse
    uv run python -m analysis.review_app.build_traces --from-export traces/support_traces.json

Output: ``analysis/review_app/cache/traces.json`` (not committed; rebuildable).

Why a separate builder. Cartwheel records one Langfuse trace per user turn.
The final GENERATION observation of each trace carries the complete message
history sent to the model: the system prompt, every earlier user turn, the
assistant's reasoning sentence before each tool call, the tool calls, and the
raw tool responses. The trace ``output`` carries the final reply. This module
reconstructs each turn as an ordered list of *steps* from those two sources,
so the reviewer sees the agent's stated reasoning next to the tool call it
produced and the result it received. The stable Langfuse trace id is kept on
every turn so a label can be written back as a score.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

from analysis.helpers.normalization import _data, normalize_trace
from analysis.review_app._env import load_env

HERE = Path(__file__).resolve().parent
CACHE_PATH = HERE / "cache" / "traces.json"


# ---------------------------------------------------------------------------
# step reconstruction
# ---------------------------------------------------------------------------


def _parse_tool_response(raw: Any) -> Any:
    """Tool responses arrive as a Python repr string; return a structure when possible."""
    if not isinstance(raw, str):
        return raw
    text = raw.strip()
    for loader in (json.loads, ast.literal_eval):
        try:
            return loader(text)
        except Exception:
            continue
    return raw


def _steps_from_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Flatten a generation input (list of role/parts messages) into steps."""
    steps: list[dict[str, Any]] = []
    for msg in messages:
        role = msg.get("role")
        for part in msg.get("parts") or []:
            ptype = part.get("type")
            if role == "system":
                continue
            if role == "user" and ptype == "text":
                steps.append({"kind": "user", "text": part.get("content", "")})
            elif role == "assistant" and ptype == "thinking":
                text = part.get("content") or part.get("thinking") or ""
                steps.append({"kind": "thinking", "text": text, "redacted": not bool(text)})
            elif role == "assistant" and ptype == "text":
                if (part.get("content") or "").strip():
                    steps.append({"kind": "assistant", "text": part["content"], "intermediate": True})
            elif role == "assistant" and ptype == "tool_call":
                steps.append(
                    {
                        "kind": "tool_call",
                        "call_id": part.get("id"),
                        "name": part.get("name"),
                        "arguments": part.get("arguments"),
                    }
                )
            elif role == "tool" and ptype == "tool_call_response":
                steps.append(
                    {
                        "kind": "tool_result",
                        "call_id": part.get("id"),
                        "name": None,  # filled from the matching call below
                        "content": _parse_tool_response(part.get("response")),
                    }
                )
    # name tool results after their call
    names = {s.get("call_id"): s.get("name") for s in steps if s["kind"] == "tool_call"}
    for s in steps:
        if s["kind"] == "tool_result" and s.get("call_id") in names:
            s["name"] = names[s["call_id"]]
    return steps


def _system_prompt(messages: list[dict[str, Any]]) -> str:
    for msg in messages:
        if msg.get("role") == "system":
            for part in msg.get("parts") or []:
                if part.get("type") == "text":
                    return part.get("content", "")
    return ""


_CTX_RE = {
    "role": re.compile(r"^- User role:\s*(.+)$", re.M),
    "user_id": re.compile(r"^- User id:\s*(.+)$", re.M),
    "store_id": re.compile(r"^- Store id:\s*(.+)$", re.M),
}


def _session_context(system_prompt: str) -> dict[str, str]:
    out = {}
    for key, rx in _CTX_RE.items():
        m = rx.search(system_prompt)
        if m:
            out[key] = m.group(1).strip()
    return out


def _final_reply(raw: dict[str, Any]) -> str:
    out = raw.get("output")
    if isinstance(out, list):
        parts = []
        for item in out:
            for p in (item or {}).get("parts") or []:
                if p.get("type") == "text" and p.get("content"):
                    parts.append(p["content"])
        return "\n".join(parts)
    if isinstance(out, str):
        return out
    return json.dumps(out, ensure_ascii=False) if out is not None else ""


def _generation_inputs(raw: dict[str, Any]) -> list[list[dict[str, Any]]]:
    gens = [
        o
        for o in raw.get("observations") or []
        if (o.get("type") == "GENERATION") and isinstance(o.get("input"), list)
    ]
    gens.sort(key=lambda o: o.get("startTime") or o.get("start_time") or "")
    return [o["input"] for o in gens]


def _set_of(scenario_id: str | None) -> str:
    if not scenario_id:
        return "other"
    if scenario_id.startswith("support-"):
        return "support"
    if scenario_id.startswith("pilot-"):
        return "pilot"
    if scenario_id.startswith(("hw5t-", "hw5u-")):
        return "hw5_targeted"
    return "other"


def build_turn(raw: dict[str, Any], langfuse_host: str | None) -> dict[str, Any]:
    """Return one turn record (one Langfuse trace) with reconstructed steps."""
    norm = normalize_trace(raw)
    inputs = _generation_inputs(raw)
    full_history = inputs[-1] if inputs else []
    system_prompt = _system_prompt(full_history) if full_history else ""
    steps = _steps_from_messages(full_history) if full_history else []
    if not steps:
        # Fallback to the normalized flat messages.
        for m in norm["trace"]:
            r = m.get("role")
            if r == "user":
                steps.append({"kind": "user", "text": m.get("text", "")})
            elif r == "tool_call":
                steps.append({"kind": "tool_call", "name": m.get("name"), "arguments": m.get("arguments")})
            elif r == "tool_result":
                steps.append({"kind": "tool_result", "name": m.get("name"), "content": m.get("content")})
    final = _final_reply(raw)
    if final:
        steps.append({"kind": "assistant", "text": final, "final": True})
    attrs = norm["metadata"]
    scenario_id = norm["meta"].get("scenario_id")
    html_path = raw.get("htmlPath") or raw.get("html_path")
    project = raw.get("projectId") or raw.get("project_id")
    url = None
    if langfuse_host:
        host = langfuse_host.rstrip("/")
        if html_path:
            url = host + html_path
        elif project:
            url = f"{host}/project/{project}/traces/{norm['id']}"
    tools = [s["name"] for s in steps if s["kind"] == "tool_call" and s.get("name")]
    return {
        "trace_id": norm["id"],
        "scenario_id": scenario_id,
        "set": _set_of(scenario_id),
        "session_id": norm["meta"].get("session_id"),
        "role": norm["meta"].get("role"),
        "user_id": attrs.get("cartwheel.user_id"),
        "prompt_version": norm["meta"].get("prompt_version"),
        "timestamp": norm["timestamp"],
        "models": norm["models"],
        "langfuse_url": url,
        "system_context": _session_context(system_prompt),
        "system_prompt": system_prompt,
        "history_message_count": len(full_history),
        "steps": steps,
        "tools": tools,
        "features": norm["features"],
        "text": norm["text"],
    }


def slice_turns(turns: list[dict[str, Any]]) -> None:
    """Within a session, drop the steps a later turn repeats from earlier turns.

    The generation input of turn N contains the entire history of turns 1..N-1.
    Steps are compared by position: turn N keeps the steps after the count of
    history steps reproduced from the previous turn. The final reply of the
    previous turn appears in the history as an assistant text step, so it is
    counted too.
    """
    turns.sort(key=lambda t: t.get("timestamp") or "")
    carried = 0
    for i, turn in enumerate(turns):
        steps = turn["steps"]
        if i == 0:
            carried = len(steps)  # includes its final reply
            continue
        own = steps[carried:] if len(steps) >= carried else steps
        # Safety: a turn must begin with its own user message.
        first_user = next((k for k, s in enumerate(own) if s["kind"] == "user"), None)
        if first_user is not None and first_user > 0:
            own = own[first_user:]
        turn["steps"] = own
        turn["tools"] = [s["name"] for s in own if s["kind"] == "tool_call" and s.get("name")]
        carried = len(steps)
        turn["system_prompt"] = ""  # shown once per session


def build_sessions(turns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_session: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for t in turns:
        by_session[t.get("session_id") or t["trace_id"]].append(t)
    sessions = []
    for sid, ts in by_session.items():
        slice_turns(ts)
        head = ts[0]
        sessions.append(
            {
                "session_id": sid,
                "scenario_id": head.get("scenario_id"),
                "set": head.get("set"),
                "role": head.get("role"),
                "user_id": head.get("user_id"),
                "store_id": head.get("system_context", {}).get("store_id"),
                "system_prompt": head.get("system_prompt", ""),
                "timestamp": head.get("timestamp"),
                "turn_ids": [t["trace_id"] for t in ts],
                "tools": sorted({n for t in ts for n in t["tools"]}),
            }
        )
    sessions.sort(key=lambda s: (s.get("scenario_id") or "", s.get("timestamp") or ""))
    return sessions


# ---------------------------------------------------------------------------
# sources
# ---------------------------------------------------------------------------


def _raw_from_export(path: Path) -> list[dict[str, Any]]:
    data = json.loads(path.read_text())
    if isinstance(data, dict) and "traces" in data:
        data = data["traces"]
    return list(data)


def _raw_from_langfuse(limit: int) -> list[dict[str, Any]]:
    from analysis.helpers import langfuse_io

    lf = langfuse_io._client()
    collected: list[Any] = []
    page = 1
    while len(collected) < limit:
        resp = lf.api.trace.list(page=page, limit=min(100, limit - len(collected)))
        batch = list(resp.data or [])
        collected.extend(batch)
        if len(batch) < 100:
            break
        page += 1
    raws = []
    for i, summary in enumerate(collected, 1):
        full = lf.api.trace.get(summary.id)
        raws.append(json.loads(json.dumps(_data(full), default=str)))
        if i % 25 == 0:
            print(f"  fetched {i}/{len(collected)}", file=sys.stderr)
    return raws


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--from-export", metavar="PATH", help="offline source (Module 1 trace export)")
    ap.add_argument("--limit", type=int, default=2000)
    ap.add_argument("--out", default=str(CACHE_PATH))
    args = ap.parse_args()

    load_env()
    import os

    host = os.environ.get("LANGFUSE_HOST")
    if args.from_export:
        source = f"export:{args.from_export}"
        raws = _raw_from_export(Path(args.from_export))
    else:
        from analysis.helpers import langfuse_io

        if not langfuse_io.is_configured():
            sys.exit("Langfuse is not configured; pass --from-export")
        source = "langfuse"
        raws = _raw_from_langfuse(args.limit)

    turns = []
    skipped = 0
    for raw in raws:
        try:
            turn = build_turn(raw, host)
        except ValueError:
            skipped += 1
            continue
        if not turn.get("scenario_id"):
            skipped += 1
            continue
        turns.append(turn)
    sessions = build_sessions(turns)
    by_id = {t["trace_id"]: t for t in turns}
    from datetime import datetime, timezone

    payload = {
        "built_at": datetime.now(timezone.utc).isoformat(),
        "source": source,
        "turn_count": len(turns),
        "session_count": len(sessions),
        "skipped": skipped,
        "sessions": sessions,
        "turns": by_id,
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False))
    sets = defaultdict(int)
    for t in turns:
        sets[t["set"]] += 1
    print(f"wrote {out}: {len(turns)} turns, {len(sessions)} sessions, skipped {skipped}, sets {dict(sets)}")


if __name__ == "__main__":
    main()
