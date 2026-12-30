"""Pillar 2: In-memory engineering evidence ledger (`manage_facts`)."""

from __future__ import annotations

import json
import re
from typing import Any

VALID_KINDS = ("input", "hard_constraint", "objective")
VALID_STATUSES = ("PASS", "FAIL", "UNVERIFIED")
VALID_EVIDENCE_KINDS = ("asserted", "file_observed", "tool_calculated", "verified", "unknown")

MANAGE_FACTS_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "manage_facts",
        "description": (
            "Record, update, or list verified engineering values, governing code clauses, "
            "and hard constraints in session memory so numbers and pass/fail gates stay "
            "grounded across long trajectories and context compactions."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["record", "update", "list"],
                    "description": "Operation to perform.",
                },
                "id": {
                    "type": "string",
                    "description": "Fact ID (e.g. F-001). Optional on record; required on update.",
                },
                "parameter": {"type": "string", "description": "Parameter or requirement name."},
                "value": {"type": "string", "description": "Numeric or qualitative value with context."},
                "unit": {"type": "string", "description": "Engineering unit (e.g. 'kips', 'GPM', 'V', '%')."},
                "kind": {
                    "type": "string",
                    "enum": list(VALID_KINDS),
                    "description": "Category: input, hard_constraint, or objective.",
                },
                "status": {
                    "type": "string",
                    "enum": list(VALID_STATUSES),
                    "description": "Verification status: PASS, FAIL, or UNVERIFIED.",
                },
                "source_file": {"type": "string", "description": "Source filename or model entity."},
                "location": {"type": "string", "description": "Page, sheet, grid line, or section."},
                "code_clause": {"type": "string", "description": "Governing standard or code clause."},
                "evidence_kind": {
                    "type": "string",
                    "enum": list(VALID_EVIDENCE_KINDS),
                    "description": "Provenance: asserted, file_observed, tool_calculated, verified, or unknown.",
                },
                "tolerance": {"type": "string", "description": "Allowed tolerance or bound if applicable."},
                "unresolved_discrepancy": {"type": "string", "description": "Open conflict or gap if any."},
                "notes": {"type": "string", "description": "Rationale or check details."},
            },
            "required": ["action"],
        },
    },
}

MANAGE_FACTS_LIST_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "manage_facts",
        "description": "Read-only listing of all recorded facts, code clauses, and constraint statuses in this session.",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list"],
                    "description": "List all recorded facts.",
                },
            },
            "required": ["action"],
        },
    },
}


class FactLedger:
    """Per-session in-memory ledger; never written to shared /tmp across connections."""

    def __init__(self) -> None:
        self._facts: dict[str, dict[str, Any]] = {}
        self._history: dict[str, list[dict[str, Any]]] = {}
        self._order: list[str] = []
        self._seq = 0

    def _recompute_conflicts(self) -> None:
        """Rebuild bidirectional conflict references consistently across all current facts."""
        for fid in self._order:
            self._facts[fid]["conflicts"] = []
        for i, id_a in enumerate(self._order):
            fa = self._facts[id_a]
            pa = fa["parameter"].strip().lower()
            ua = fa["unit"].strip().lower()
            for id_b in self._order[i + 1 :]:
                fb = self._facts[id_b]
                if fb["parameter"].strip().lower() != pa:
                    continue
                ub = fb["unit"].strip().lower()
                val_diff = fa["value"] != fb["value"]
                unit_diff = bool(ua and ub and ua != ub)
                if val_diff or unit_diff:
                    fa["conflicts"].append({
                        "other_id": id_b,
                        "other_value": fb["value"],
                        "other_unit": fb["unit"],
                        "other_source": fb["source_file"],
                    })
                    fb["conflicts"].append({
                        "other_id": id_a,
                        "other_value": fa["value"],
                        "other_unit": fa["unit"],
                        "other_source": fa["source_file"],
                    })

    def get_history(self, fid: str) -> list[dict[str, Any]]:
        """Return prior revisions saved before updates to `fid`."""
        return [dict(h) for h in self._history.get(fid, [])]

    def handle(self, args: dict[str, Any]) -> str:
        """Dispatch `manage_facts` tool invocation and return compact JSON string."""
        action = str(args.get("action") or "").strip().lower()
        if action == "list":
            facts = [self._facts[fid] for fid in self._order]
            payload: dict[str, Any] = {"ok": True, "count": len(facts), "facts": facts}
            if any(self._history.get(fid) for fid in self._order):
                payload["revisions"] = {fid: self.get_history(fid) for fid in self._order if self._history.get(fid)}
            return json.dumps(payload, indent=2)

        if action == "record":
            param = str(args.get("parameter") or "").strip()
            raw_val = args.get("value")
            val = "" if raw_val is None else str(raw_val).strip()
            if not param:
                return json.dumps({"ok": False, "error": "parameter is required for action='record'"})
            fid = str(args.get("id") or "").strip()
            if fid and fid in self._facts:
                return json.dumps({
                    "ok": False,
                    "error": f"fact id={fid!r} already exists; use action='update' to revise it or omit id to record a separate entry",
                })
            if not fid:
                self._seq += 1
                fid = f"F-{self._seq:03d}"
            while fid in self._facts:
                self._seq += 1
                fid = f"F-{self._seq:03d}"
            kind = str(args.get("kind") or "input").strip().lower()
            if kind not in VALID_KINDS:
                return json.dumps({"ok": False, "error": f"invalid kind={kind!r}; expected {VALID_KINDS}"})
            status = str(args.get("status") or "UNVERIFIED").strip().upper()
            if status not in VALID_STATUSES:
                return json.dumps({"ok": False, "error": f"invalid status={status!r}; expected {VALID_STATUSES}"})
            ev_kind = str(args.get("evidence_kind") or "asserted").strip().lower()
            if ev_kind not in VALID_EVIDENCE_KINDS:
                return json.dumps({"ok": False, "error": f"invalid evidence_kind={ev_kind!r}; expected {VALID_EVIDENCE_KINDS}"})

            rec = {
                "id": fid,
                "revision": 1,
                "parameter": param,
                "value": val,
                "unit": str(args.get("unit") or ""),
                "kind": kind,
                "status": status,
                "evidence_kind": ev_kind,
                "source_file": str(args.get("source_file") or ""),
                "location": str(args.get("location") or ""),
                "code_clause": str(args.get("code_clause") or ""),
                "tolerance": "" if args.get("tolerance") is None else str(args.get("tolerance")),
                "unresolved_discrepancy": "" if args.get("unresolved_discrepancy") is None else str(args.get("unresolved_discrepancy")),
                "notes": str(args.get("notes") or ""),
                "conflicts": [],
            }
            self._order.append(fid)
            self._facts[fid] = rec
            self._history[fid] = []
            self._recompute_conflicts()
            return json.dumps({"ok": True, "fact": self._facts[fid]})

        if action == "update":
            fid = str(args.get("id") or "").strip()
            if not fid or fid not in self._facts:
                return json.dumps({"ok": False, "error": f"unknown id={fid!r} for action='update'"})
            prior = dict(self._facts[fid])
            prior.pop("conflicts", None)
            rec = dict(self._facts[fid])
            if "kind" in args and args["kind"] is not None:
                kind = str(args["kind"]).strip().lower()
                if kind not in VALID_KINDS:
                    return json.dumps({"ok": False, "error": f"invalid kind={kind!r}"})
                rec["kind"] = kind
            if "status" in args and args["status"] is not None:
                status = str(args["status"]).strip().upper()
                if status not in VALID_STATUSES:
                    return json.dumps({"ok": False, "error": f"invalid status={status!r}"})
                rec["status"] = status
            if "evidence_kind" in args and args["evidence_kind"] is not None:
                ev_kind = str(args["evidence_kind"]).strip().lower()
                if ev_kind not in VALID_EVIDENCE_KINDS:
                    return json.dumps({"ok": False, "error": f"invalid evidence_kind={ev_kind!r}"})
                rec["evidence_kind"] = ev_kind
            for field in ("parameter", "value", "unit", "source_file", "location", "code_clause", "tolerance", "unresolved_discrepancy", "notes"):
                if field in args and args[field] is not None:
                    rec[field] = str(args[field]).strip() if field in ("parameter", "value") else str(args[field])
            self._history.setdefault(fid, []).append(prior)
            rec["revision"] = int(prior.get("revision") or 1) + 1
            self._facts[fid] = rec
            self._recompute_conflicts()
            return json.dumps({"ok": True, "fact": self._facts[fid], "history": self.get_history(fid)})

        return json.dumps({"ok": False, "error": f"unknown action={action!r}; use record, update, or list"})

    def unresolved_hard_constraints(self) -> list[dict[str, Any]]:
        """Return all hard constraints currently marked FAIL."""
        return [
            self._facts[fid]
            for fid in self._order
            if self._facts[fid].get("kind") == "hard_constraint"
            and self._facts[fid].get("status") == "FAIL"
        ]

    def count(self) -> int:
        return len(self._order)

    def render_compact(self, max_chars: int = 4000) -> str:
        """Render facts cleanly for post-compaction injection or PE handoff."""
        if not self._order:
            return ""
        lines = ["## Verified Facts Ledger"]
        used = len(lines[0])
        for fid in self._order:
            f = self._facts[fid]
            unit = f" {f['unit']}" if f["unit"] else ""
            src = f" src={f['source_file']}:{f['location']}" if f["source_file"] else ""
            clause = f" [{f['code_clause']}]" if f["code_clause"] else ""
            evk = f.get("evidence_kind") or "asserted"
            conf = f" CONFLICT({len(f.get('conflicts') or [])})" if f.get("conflicts") else ""
            disc = f" DISCREPANCY={f['unresolved_discrepancy']}" if f.get("unresolved_discrepancy") else ""
            line = f"- {fid} ({f['kind']}|{f['status']}|ev={evk}): {f['parameter']} = {f['value']}{unit}{src}{clause}{conf}{disc}"
            if used + len(line) + 1 > max_chars:
                lines.append("... (ledger truncated)")
                break
            lines.append(line)
            used += len(line) + 1
        return "\n".join(lines)


OBS_MASK_MIN_CHARS = 1200
OBS_MAX_ENTRIES = 300
OBS_MAX_BYTES = 20_000_000
_ERR_OUT_RE = re.compile(
    r'(?i)("ok"\s*:\s*false|"exit_code"\s*:\s*[1-9]\d*|traceback \(most recent call last\)|^error:|modulenotfounderror|permissionerror)',
)


def looks_like_error_output(content: str) -> bool:
    """Return True when a tool result contains execution failure or traceback signals."""
    if not content:
        return False
    return bool(_ERR_OUT_RE.search(content[:2500]))


class ObservationStore:
    """Bounded external store for masked verbose tool outputs supporting `obs://<id>` retrieval."""

    def __init__(self, max_entries: int = OBS_MAX_ENTRIES, max_bytes: int = OBS_MAX_BYTES) -> None:
        self._items: dict[str, str] = {}
        self._order: list[str] = []
        self._total_bytes = 0
        self._seq = 0
        self._max_entries = max(16, max_entries)
        self._max_bytes = max(1_000_000, max_bytes)

    def store(self, content: str) -> str:
        self._seq += 1
        ref_id = f"obs_{self._seq:04d}"
        self._items[ref_id] = content
        self._order.append(ref_id)
        self._total_bytes += len(content)
        while len(self._order) > self._max_entries or self._total_bytes > self._max_bytes:
            if not self._order:
                break
            oldest = self._order.pop(0)
            old_val = self._items.pop(oldest, "")
            self._total_bytes -= len(old_val)
        return ref_id

    def retrieve(self, path_or_id: str) -> str | None:
        key = (path_or_id or "").strip()
        if key.startswith("obs://"):
            key = key[6:].strip()
        return self._items.get(key)

    @staticmethod
    def summarize_key(tool_name: str, content: str) -> str:
        lines = [ln.strip() for ln in content.splitlines() if ln.strip()]
        if not lines:
            return "(empty)"
        first = lines[0][:110]
        last = lines[-1][:90] if len(lines) > 1 else ""
        if last and last != first:
            return f"{first} ... {last}"
        return first


def mask_observations_batch(
    messages: list[dict[str, Any]],
    store: ObservationStore,
    keep_recent_results: int = 12,
    min_chars: int = OBS_MASK_MIN_CHARS,
    min_batch_freed_chars: int = 8000,
) -> dict[str, Any]:
    """Batch-mask older verbose tool outputs only when total reclaimable chars justify one KV reset."""
    if len(messages) <= 4:
        return {"masked": 0, "freed_chars": 0, "freed_est_tok": 0, "debug_shield": False, "eligible_chars": 0}

    # Map tool_call_id -> tool name for selective exemption (e.g. manage_facts).
    id_to_tool: dict[str, str] = {}
    tool_indices: list[int] = []
    for idx, m in enumerate(messages):
        role = m.get("role")
        if role == "assistant":
            for tc in m.get("tool_calls") or []:
                tid = str(tc.get("id") or "")
                fn = str((tc.get("function") or {}).get("name") or "")
                if tid:
                    id_to_tool[tid] = fn
        elif role == "tool":
            tool_indices.append(idx)

    # Gotcha #4: suspend masking error outputs if any error appeared in the last 3 tool turns.
    debug_shield = any(
        looks_like_error_output(str(messages[i].get("content") or ""))
        for i in tool_indices[-3:]
    )

    protected_start = max(2, len(messages) - max(4, keep_recent_results))
    candidates: list[tuple[int, str, str, str]] = []
    total_eligible_freed = 0
    for i in range(2, protected_start):
        msg = messages[i]
        if msg.get("role") != "tool":
            continue
        content = msg.get("content")
        if not isinstance(content, str) or len(content) < min_chars:
            continue
        if content.startswith("[Obs:"):
            continue
        tname = id_to_tool.get(str(msg.get("tool_call_id") or ""), "tool")
        if tname == "manage_facts":
            continue
        if debug_shield and looks_like_error_output(content):
            continue

        key = store.summarize_key(tname, content)
        est_id = f"obs_{store._seq + len(candidates) + 1:04d}"
        est_stub = (
            f"[Obs:{est_id} elided ({len(content)} chars, tool={tname}). "
            f"Key: {key} | Retrieve full output via read_file(path='obs://{est_id}')]"
        )
        gain = len(content) - len(est_stub)
        if gain > 0:
            candidates.append((i, tname, content, key))
            total_eligible_freed += gain

    # Amortize KV-cache invalidation: skip micro-masks (<8k chars by default) and wait for a real batch.
    if not candidates or total_eligible_freed < min_batch_freed_chars:
        return {
            "masked": 0,
            "freed_chars": 0,
            "freed_est_tok": 0,
            "debug_shield": debug_shield,
            "eligible_chars": total_eligible_freed,
        }

    masked = 0
    freed_chars = 0
    for i, tname, content, key in candidates:
        ref_id = store.store(content)
        stub = (
            f"[Obs:{ref_id} elided ({len(content)} chars, tool={tname}). "
            f"Key: {key} | Retrieve full output via read_file(path='obs://{ref_id}')]"
        )
        if len(stub) < len(content):
            freed_chars += len(content) - len(stub)
            messages[i]["content"] = stub
            masked += 1

    return {
        "masked": masked,
        "freed_chars": freed_chars,
        "freed_est_tok": freed_chars // 4,
        "debug_shield": debug_shield,
        "eligible_chars": total_eligible_freed,
    }
