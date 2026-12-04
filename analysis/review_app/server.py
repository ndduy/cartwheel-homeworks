"""HW4 review server: serves the review UI and a JSON API over ``analysis/state``.

Run from the repository root:

    uv run python -m analysis.review_app.server            # http://127.0.0.1:8030/
    uv run python -m analysis.review_app.server --port 8031

Build the trace cache first (``analysis.review_app.build_traces``).

Design, adapted from the reference ``analysis/server.py``:

* Standard-library HTTP server, no dependencies, one JSON file per resource.
* Langfuse is the canonical store for *accepted binary judgments*: ``POST
  /api/label`` writes a 0/1 score named after the mode to the trace, then
  mirrors the record to ``analysis/state/labels/<mode>.jsonl`` (append-only,
  flips mark the earlier record ``superseded_by``, matching the helper
  ``_load_labels`` in ``analysis/helpers/tools.py``).
* Open codes (free-text annotations), the taxonomy, the sample manifest and
  agent suggestions live only in ``analysis/state``; they are workflow state,
  not labels.

API
    GET  /                      the review app
    GET  /api/status            langfuse configured?, cache info
    GET  /api/traces            {sessions:[...], turns:{trace_id: turn}}
    GET  /api/spec              SPEC.md text
    GET/POST /api/manifest      analysis/state/sample_manifest.json
    GET/POST /api/annotations   analysis/state/annotations.json  {"annotations":[...]}
    GET/POST /api/patterns      analysis/state/patterns.json     {"modes":[...], ...}
    GET/POST /api/suggestions   analysis/state/suggestions.json  [...]
    GET  /api/labels            {mode: {trace_id: live record}}
    POST /api/label             {trace_id, mode, label, note?} -> score + mirror
    GET  /api/progress          computed review / label completeness summary
"""

from __future__ import annotations

import argparse
import json
import os
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from analysis.review_app._env import load_env

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
STATE_DIR = REPO / "analysis" / "state"
LABELS_DIR = STATE_DIR / "labels"
UI_DIR = HERE / "ui"
CACHE_PATH = HERE / "cache" / "traces.json"
SPEC_PATH = REPO / "SPEC.md"

API_FILES: dict[str, Path] = {
    "/api/manifest": STATE_DIR / "sample_manifest.json",
    "/api/annotations": STATE_DIR / "annotations.json",
    "/api/patterns": STATE_DIR / "patterns.json",
    "/api/suggestions": STATE_DIR / "suggestions.json",
    "/api/hw5pool": STATE_DIR / "hw5_label_pool.json",
}
API_DEFAULTS: dict[str, Any] = {
    "/api/manifest": {"population": {}, "batches": []},
    "/api/annotations": {"annotations": []},
    "/api/patterns": {"modes": [], "revisions": []},
    "/api/suggestions": [],
    "/api/hw5pool": {"mode": None, "items": []},
}

_LOCK = threading.Lock()
_CACHE: dict[str, Any] = {}


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        return default


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False))
    tmp.replace(path)


def _traces() -> dict[str, Any]:
    """Load the trace cache once; reload when the file changes."""
    try:
        mtime = CACHE_PATH.stat().st_mtime
    except FileNotFoundError:
        return {"sessions": [], "turns": {}, "error": f"missing cache {CACHE_PATH}"}
    if _CACHE.get("mtime") != mtime:
        _CACHE["data"] = _read_json(CACHE_PATH, {"sessions": [], "turns": {}})
        _CACHE["mtime"] = mtime
    return _CACHE["data"]


# ---------------------------------------------------------------------------
# labels
# ---------------------------------------------------------------------------


def _labels_path(mode: str) -> Path:
    safe = "".join(ch for ch in mode if ch.isalnum() or ch == "_")
    return LABELS_DIR / f"{safe}.jsonl"


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if line:
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows


def _live_labels(mode: str) -> dict[str, dict[str, Any]]:
    live: dict[str, dict[str, Any]] = {}
    for row in _read_jsonl(_labels_path(mode)):
        if row.get("superseded_by"):
            continue
        live[row["trace_id"]] = row
    return live


def _all_labels() -> dict[str, dict[str, dict[str, Any]]]:
    out = {}
    if LABELS_DIR.exists():
        for p in sorted(LABELS_DIR.glob("*.jsonl")):
            out[p.stem] = _live_labels(p.stem)
    return out


def _write_label(payload: dict[str, Any]) -> dict[str, Any]:
    trace_id = str(payload.get("trace_id") or "")
    mode = str(payload.get("mode") or "")
    label = payload.get("label")
    note = payload.get("note")
    if not trace_id or not mode or label not in (0, 1, "0", "1"):
        raise ValueError("label needs trace_id, mode and a 0/1 label")
    label = int(label)
    path = _labels_path(mode)
    rows = _read_jsonl(path)
    prior = [r for r in rows if r.get("trace_id") == trace_id and not r.get("superseded_by")]
    n = sum(1 for r in rows if r.get("trace_id") == trace_id)
    label_id = f"{trace_id}#{n}"
    record = {
        "trace_id": trace_id,
        "label": label,
        "source": str(payload.get("source") or "human"),
        "ts": _utcnow(),
        "label_id": label_id,
        "mode": mode,
        "note": note or None,
    }
    # Langfuse first: canonical store. Mirror even when offline so work resumes.
    status = "offline"
    try:
        from analysis.helpers import langfuse_io

        if langfuse_io.is_configured():
            langfuse_io.write_label_score(
                trace_id=trace_id, mode=mode, label=label, comment=note, client=None
            )
            status = "written"
    except Exception as exc:  # pragma: no cover - network path
        status = f"error: {type(exc).__name__}: {str(exc)[:160]}"
    record["langfuse_status"] = status
    for r in prior:
        r["superseded_by"] = label_id
    rows.append(record)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".jsonl.tmp")
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    tmp.replace(path)
    return {"ok": True, "record": record, "langfuse": status}


def _judges() -> dict[str, Any]:
    """Judge verdicts for the review UI. Test-split predictions stay hidden
    until the judge is frozen, so they cannot influence prompt revisions."""
    pool = _read_json(STATE_DIR / "hw5_label_pool.json", {})
    mode = pool.get("mode")
    splits = _read_json(STATE_DIR / "splits.json", {}).get(mode, {})
    out: dict[str, Any] = {"mode": mode, "split_of": {t: n for n in ("train", "dev", "test") for t in splits.get(n, [])}, "judges": {}}
    for path in sorted((STATE_DIR / "judges").glob(f"{mode}-v*.json")) if mode else []:
        j = _read_json(path, {})
        h = j.get("prompt_hash")
        frozen = j.get("status") == "frozen"
        visible = set(splits.get("train", [])) | set(splits.get("dev", [])) | (set(splits.get("test", [])) if frozen else set())
        preds = {t: v for t, v in (j.get("predictions", {}).get(h, {})).items() if t in visible}
        crit = {t: v for t, v in (j.get("critiques", {}).get(h, {})).items() if t in visible}
        out["judges"][j.get("judge_id", path.stem)] = {"status": j.get("status"), "model": j.get("model"), "pred": preds, "critique": crit}
    return out


# ---------------------------------------------------------------------------
# progress
# ---------------------------------------------------------------------------


def _review_set(manifest: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """trace_id -> {batch, method, reason} for every sampled trace."""
    out: dict[str, dict[str, Any]] = {}
    for b in manifest.get("batches", []):
        for item in b.get("items", []):
            tid = item.get("trace_id")
            if tid and tid not in out:
                out[tid] = {
                    "batch": b.get("batch"),
                    "batch_id": b.get("id"),
                    "method": b.get("method"),
                    "reason": item.get("reason"),
                }
    return out


def _progress() -> dict[str, Any]:
    manifest = _read_json(API_FILES["/api/manifest"], API_DEFAULTS["/api/manifest"])
    anns = _read_json(API_FILES["/api/annotations"], API_DEFAULTS["/api/annotations"])
    anns = anns.get("annotations", []) if isinstance(anns, dict) else anns
    patterns = _read_json(API_FILES["/api/patterns"], API_DEFAULTS["/api/patterns"])
    suggestions = _read_json(API_FILES["/api/suggestions"], [])
    review = _review_set(manifest)
    reviewed = {a.get("trace_id") for a in anns if a.get("trace_id")}
    failure_traces = {a.get("trace_id") for a in anns if a.get("kind") != "no_failure"}
    batches = []
    for b in manifest.get("batches", []):
        ids = [i.get("trace_id") for i in b.get("items", [])]
        batches.append(
            {
                "id": b.get("id"),
                "batch": b.get("batch"),
                "method": b.get("method"),
                "size": len(ids),
                "reviewed": sum(1 for t in ids if t in reviewed),
                "with_failure": sum(1 for t in ids if t in failure_traces),
            }
        )
    final_modes = [m for m in patterns.get("modes", []) if m.get("status") == "final"]
    labels = _all_labels()
    per_mode = []
    review_ids = list(review)
    for m in final_modes:
        name = m["name"]
        live = labels.get(name, {})
        fails = sum(1 for t in review_ids if live.get(t, {}).get("label") == 1)
        passes = sum(1 for t in review_ids if live.get(t, {}).get("label") == 0)
        per_mode.append(
            {
                "mode": name,
                "fail": fails,
                "pass": passes,
                "missing": len(review_ids) - fails - passes,
                "fail_fraction": round(fails / len(review_ids), 3) if review_ids else None,
                "discovered_in_batch": m.get("discovered_in_batch"),
            }
        )
    pend = sum(1 for s in suggestions if s.get("status", "pending") == "pending")
    return {
        "review_set_size": len(review),
        "reviewed": sum(1 for t in review if t in reviewed),
        "reviewed_outside_sample": sorted(reviewed - set(review)),
        "annotations": len(anns),
        "batches": batches,
        "final_modes": per_mode,
        "candidate_modes": [m["name"] for m in patterns.get("modes", []) if m.get("status") == "candidate"],
        "suggestions_pending": pend,
        "suggestions_total": len(suggestions),
    }


# ---------------------------------------------------------------------------
# handler
# ---------------------------------------------------------------------------


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A002
        return

    def _json(self, data: Any, status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _file(self, path: Path, ctype: str) -> None:
        if not path.exists():
            self._json({"error": f"not found: {path.name}"}, 404)
            return
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> Any:
        n = int(self.headers.get("Content-Length", 0))
        if not n:
            return None
        try:
            return json.loads(self.rfile.read(n))
        except json.JSONDecodeError:
            return None

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            return self._file(UI_DIR / "index.html", "text/html; charset=utf-8")
        if path == "/api/status":
            try:
                from analysis.helpers import langfuse_io

                configured = langfuse_io.is_configured()
            except Exception:
                configured = False
            tr = _traces()
            return self._json(
                {
                    "langfuse_configured": configured,
                    "langfuse_host": os.environ.get("LANGFUSE_HOST") if configured else None,
                    "cache": {k: tr.get(k) for k in ("built_at", "source", "turn_count", "session_count", "error")},
                }
            )
        if path == "/api/traces":
            tr = _traces()
            return self._json({"sessions": tr.get("sessions", []), "turns": tr.get("turns", {})})
        if path == "/api/spec":
            return self._json({"text": SPEC_PATH.read_text() if SPEC_PATH.exists() else ""})
        if path == "/api/labels":
            return self._json(_all_labels())
        if path == "/api/judges":
            return self._json(_judges())
        if path == "/api/progress":
            return self._json(_progress())
        if path in API_FILES:
            return self._json(_read_json(API_FILES[path], API_DEFAULTS[path]))
        return self._json({"error": f"unknown path {path}"}, 404)

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        data = self._body()
        if data is None:
            return self._json({"error": "expected a JSON body"}, 400)
        with _LOCK:
            if path == "/api/label":
                try:
                    return self._json(_write_label(data))
                except ValueError as exc:
                    return self._json({"error": str(exc)}, 400)
            if path in API_FILES:
                if path == "/api/annotations" and isinstance(data, list):
                    data = {"annotations": data}
                _write_json(API_FILES[path], data)
                return self._json({"ok": True})
        return self._json({"error": f"cannot POST to {path}"}, 404)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, default=8030)
    ap.add_argument("--host", default="127.0.0.1")
    args = ap.parse_args()
    load_env()
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    LABELS_DIR.mkdir(parents=True, exist_ok=True)
    for p, default in API_DEFAULTS.items():
        if not API_FILES[p].exists():
            _write_json(API_FILES[p], default)
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"review app on http://{args.host}:{args.port}/  (state: {STATE_DIR})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        srv.shutdown()


if __name__ == "__main__":
    main()
