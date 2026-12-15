"""Pillar 2: In-memory engineering evidence ledger (`manage_facts`)."""

from __future__ import annotations

import json
from typing import Any

VALID_KINDS = ("input", "hard_constraint", "objective")
VALID_STATUSES = ("PASS", "FAIL", "UNVERIFIED")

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
        self._order: list[str] = []
        self._seq = 0

    def handle(self, args: dict[str, Any]) -> str:
        """Dispatch `manage_facts` tool invocation and return compact JSON string."""
        action = str(args.get("action") or "").strip().lower()
        if action == "list":
            facts = [self._facts[fid] for fid in self._order]
            return json.dumps({"ok": True, "count": len(facts), "facts": facts}, indent=2)

        if action == "record":
            param = str(args.get("parameter") or "").strip()
            val = str(args.get("value") or "").strip()
            if not param:
                return json.dumps({"ok": False, "error": "parameter is required for action='record'"})
            fid = str(args.get("id") or "").strip()
            if not fid:
                self._seq += 1
                fid = f"F-{self._seq:03d}"
            while fid in self._facts and not args.get("id"):
                self._seq += 1
                fid = f"F-{self._seq:03d}"
            kind = str(args.get("kind") or "input").strip().lower()
            if kind not in VALID_KINDS:
                return json.dumps({"ok": False, "error": f"invalid kind={kind!r}; expected {VALID_KINDS}"})
            status = str(args.get("status") or "UNVERIFIED").strip().upper()
            if status not in VALID_STATUSES:
                return json.dumps({"ok": False, "error": f"invalid status={status!r}; expected {VALID_STATUSES}"})

            rec = {
                "id": fid,
                "parameter": param,
                "value": val,
                "unit": str(args.get("unit") or ""),
                "kind": kind,
                "status": status,
                "source_file": str(args.get("source_file") or ""),
                "location": str(args.get("location") or ""),
                "code_clause": str(args.get("code_clause") or ""),
                "notes": str(args.get("notes") or ""),
            }
            if fid not in self._facts:
                self._order.append(fid)
            self._facts[fid] = rec
            return json.dumps({"ok": True, "fact": rec})

        if action == "update":
            fid = str(args.get("id") or "").strip()
            if not fid or fid not in self._facts:
                return json.dumps({"ok": False, "error": f"unknown id={fid!r} for action='update'"})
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
            for field in ("parameter", "value", "unit", "source_file", "location", "code_clause", "notes"):
                if field in args and args[field] is not None:
                    rec[field] = str(args[field])
            self._facts[fid] = rec
            return json.dumps({"ok": True, "fact": rec})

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
            line = f"- {fid} ({f['kind']}|{f['status']}): {f['parameter']} = {f['value']}{unit}{src}{clause}"
            if used + len(line) + 1 > max_chars:
                lines.append("... (ledger truncated)")
                break
            lines.append(line)
            used += len(line) + 1
        return "\n".join(lines)
