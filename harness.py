"""Core autonomous PE agent harness for Physical-Engineering's Last Exam (PLE).

Extends the proven streaming, retry, remedy(), MCP catalog discovery, boundary-safe
compaction, thinking-signature preservation, and timeout mechanics from
`ple/sample_submissions/custom-openai/serve.py` with modular, env-flagged pillars:
  - PLE_ENABLE_MANIFEST: pure-stdlib workspace pre-indexer + snapshot baseline
  - PLE_ENABLE_LEDGER:   in-memory evidence ledger (`manage_facts`)
  - PLE_ENABLE_VISION:   task-side cropped `view_image` & `view_pdf` inspection
  - PLE_ENABLE_SANDBOX:  task-side `eng_helpers.py` (`pint`/LibreOffice/XLSX/DOCX/IFC audit)
  - PLE_ENABLE_PE_GATE:  Layer 1 snapshot-diff gate + read-only Layer 2 PE audit
  - PLE_ENABLE_CACHE:    explicit Claude cache breakpoints + cache-safe turn ordering
"""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import json
import os
import random
import re
import shlex
import sys
import time
from typing import Any

import openai
import taskbridge

if any("httpx2" in getattr(b, "__module__", "") for b in openai.DefaultAsyncHttpxClient.__mro__):
    import httpx2 as _httpx  # type: ignore
else:
    import httpx as _httpx  # type: ignore

from tools import exec_output, exec_succeeded, safe_bounded_int
from tools.ledger import (
    MANAGE_FACTS_LIST_SCHEMA,
    MANAGE_FACTS_SCHEMA,
    FactLedger,
    ObservationStore,
    mask_observations_batch,
)
from tools.manifest import build_workspace_manifest
from tools.pe_gate import (
    PE_SYSTEM_PROMPT,
    backup_deliverables,
    classify_pe_verdict,
    collect_snapshot,
    filter_readonly_mcp_tools,
    parse_pe_verdict,
    restore_zero_byte_deliverables,
    run_layer1_audit,
)
from tools.sandbox import (
    SANDBOX_PROMPT_NOTE,
    extract_readable_file,
    extract_readable_file_with_evidence,
    has_substantive_text,
    stage_eng_helpers,
)
from tools.vision import (
    VIEW_IMAGE_SCHEMA,
    VIEW_PDF_SCHEMA,
    PendingImage,
    inspect_image_tool,
    inspect_pdf_tool,
    is_vision_capable,
    prune_old_images,
    strip_all_images,
)

RETRY_WAITS = (3, 7, 15, 30, 45, 60, 90, 90, 90, 120, 120, 120, 180, 180)
DEFAULT_TOOL_RESULT_CHARS = 30_000
DEFAULT_KEEP_RECENT_RESULTS = 12
DEFAULT_MAX_IMAGES = 3
DEFAULT_FINISH_MARGIN_SEC = 180
DEFAULT_PE_CUTOFF_SEC = 600
DEFAULT_PE_MAX_TURNS = 10
DEFAULT_MAX_WORKER_TURNS = 240
DIRECT_MCP_CHARS = 40_000
MAX_TOOLS = 128

CONTEXT_LIMITS = (
    ("gpt-oss-120b", 128_000),
    ("claude-opus-5-5", 200_000),
    ("claude-", 200_000),
    ("gemini-4", 1_000_000),
    ("gemini-3", 1_000_000),
    ("glm-5", 200_000),
    ("gemma-4", 128_000),
    ("llama-4", 200_000),
    ("qwen3-8b", 40_960),
)

COMPACT_AT_DEFAULTS = (
    ("gpt-oss-120b", 85_000),
    ("claude-opus-5-5", 120_000),
    ("claude-", 120_000),
    ("deepseek", 90_000),
    ("qwen3-8b", 28_000),
    ("qwen", 85_000),
    ("nemotron", 95_000),
    ("kimi", 110_000),
    ("glm-", 100_000),
    ("gemma-4", 85_000),
    ("llama-4", 110_000),
    ("gemini-4", 150_000),
    ("gemini-3", 150_000),
)

SYSTEM_PROMPT = (
    "You are an autonomous Principal Physical Engineer executing complex real-world engineering tasks "
    "(Structural, Civil, Electrical, Mechanical).\n"
    "Workflow discipline:\n"
    "1. Inspect the workspace index and verify authoritative revisions/addenda before relying on drawings. "
    "On large multi-PDF folders, use `eh.grep_workspace(...)` to search ALL PDFs, emails, Word docs, and Excel tabs "
    "quickly for clauses, condition numbers, approvals, or item IDs — never stop after opening only a narrow subset. "
    "When `[MCP WORKSPACE APPS]` are attached, inspect emails, tickets/work-packages, wiki pages, and Nextcloud/OwnCloud "
    "files first AND persist any requested uploads, comments, ticket updates, or email replies directly via MCP tools. "
    "Always write deliverables inside the authoritative task `workdir` (or the exact path stated in the prompt), "
    "never a parent folder above `workdir`.\n"
    "2. Read specs, schedules, emails, and drawings systematically. On PDF sheets or drawings, use your available "
    "visual inspection tools (`view_pdf`/`view_image` when enabled) or `pdftotext`/`pypdf` via `bash` — avoid "
    "custom `/tmp/crop.py` loops or zooming into the same sheet repeatedly; record governing values and hard "
    "constraints immediately via `manage_facts`.\n"
    "3. Perform ALL numerical calculations, code checks, unit conversions, and verification assertions inside "
    "Python via `bash` (never guess arithmetic or convert IP/SI units mentally). Verify 1-based Excel/CSV row "
    "numbers vs 0-based time/step indices (e.g., row N when t=0 starts on row 2 equals t=N-2; verify exact offset), exact threshold "
    "crossings, and exact checklist item closure/open/held status.\n"
    "4. Work iteratively toward concrete deliverables: generate/update required files cleanly once requirements "
    "are mapped (within your first ~50–60 turns on long tasks) via `write_file` scripts (never unquoted `bash` "
    "double-quoted strings where `$1`/`$5` currency amounts get stripped!). On sizing/routing/cost design tasks, "
    "first satisfy 100% of hard constraints (`G=1`), then sweep/optimize the engineering objective (cost, weight, "
    "length, life-cycle NPV) in Python instead of stopping at an oversized default. Audit generated spreadsheets "
    "(`.xlsx`/`.xlsm`), documents (`.docx`), or CAD/BIM outputs (`.ifc`: check `eh.audit_ifc_topology()` for "
    "EXPRESS validity, zero hard clashes, AND full physical connectivity) (zero `#REF!`/`#DIV/0!`), then refine.\n"
    "5. Only cite verified files, identifiers, and numbers observed on disk; explicitly separate output-only "
    "results files from absent governing validation/QA run records (never claim absent source records exist). "
    "When multiple paths/regimes diverge (e.g., field-mean vs local hotspot), trace shared bulk/boundary/material "
    "physics explicitly alongside local features, and state both which prior ratings remain unaffected and which "
    "downstream phases or regimes are restricted/non-conservative. Do not leave detached `env -i` processes running."
)

SUMMARY_PROMPT = (
    "Summarize the engineering trajectory so far concisely and faithfully for task continuation.\n"
    "Preserve EVERY verified physical quantity, dimension, material grade, code clause, calculation result, "
    "file path written or modified, remaining requirements, and unresolved defects.\n"
    "Never invent values not directly observed in tool outputs."
)

BASE_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "bash",
            "description": "Run a shell command inside the offline task container (`workdir`).",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Shell command to run via bash -c."},
                    "timeout_sec": {"type": "integer", "description": "Optional timeout (capped to 600s and deadline)."},
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a UTF-8 text file, Office deliverable (.docx/.xlsx/.xlsm/.pptx), directory listing, or masked `obs://<id>` output inside the task container.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path."},
                    "offset": {"type": "integer", "description": "1-based start line (default 1)."},
                    "limit": {"type": "integer", "description": "Max lines to read (default 250)."},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Create or overwrite a UTF-8 text file inside the task container.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path."},
                    "content": {"type": "string", "description": "Complete UTF-8 text content."},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "edit_file",
            "description": "Replace exact text inside a UTF-8 text file (or create/edit cleanly).",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path."},
                    "old_text": {"type": "string", "description": "Exact existing substring to replace."},
                    "new_text": {"type": "string", "description": "Replacement substring."},
                },
                "required": ["path", "old_text", "new_text"],
            },
        },
    },
]


def _instruction_expects_files(instruction: str) -> bool:
    """Return True if task instruction requests file creation or output artifacts."""
    low = (instruction or "").lower()
    if any(
        tok in low
        for tok in (
            "output/", "/output", "submission/", "/submission",
            ".pdf", ".docx", ".xlsx", ".xlsm", ".pptx", ".ifc", ".dxf",
            ".zip", ".json", ".md", ".csv", ".txt", ".png", ".py",
        )
    ):
        return True
    return bool(re.search(
        r"\b(write|create|generate|produce|prepare|draft|save|deliver|deliverable|export|"
        r"revise|revision|memorandum|memo|report|package|workbook|spreadsheet|schedule|"
        r"drawing|sheet|table|plan|model|calculations)\b",
        low,
    ))


def _instruction_requires_ifc4(instruction: str) -> bool:
    """Return True if task prompt asks for IFC4 (and not IFC4X3)."""
    txt = instruction or ""
    return bool(re.search(r"\bifc4\b", txt, re.I) and not re.search(r"\bifc4x3\b", txt, re.I))


def _extract_expected_zip_members(instruction: str) -> list[str]:
    """Extract unambiguous required root deliverable filenames when instruction specifies submission.zip."""
    text = instruction or ""
    if "submission.zip" not in text.lower():
        return []
    m_sec = re.search(
        r"(?im)^#{1,3}\s*(?:Deliverable(?:s)?|Part\s*2\b).*$",
        text,
    )
    scope = text[m_sec.start():] if m_sec else text
    members: list[str] = []
    seen: set[str] = set()
    for line in scope.splitlines():
        s = line.strip()
        if not re.match(r"^(?:\d+\.|\*|-|\||#{2,4}\s*(?:\d+\.)?)\s*", s):
            continue
        for fn in re.findall(r"`([A-Za-z0-9_.-]+\.(?:csv|json|xlsx|xlsm|md|dxf|pdf|docx|txt))`", s):
            fn_low = fn.lower()
            if fn_low == "submission.zip" or fn_low.endswith("_template.xlsx") or fn_low.endswith(".schema.json"):
                continue
            if "/" in fn:
                continue
            if re.match(r"^(?:[*_`]*\d+\.\s*[*_`]*|[-*]\s*[*_`]*|\|\s*[*_`]*|#{2,4}\s*(?:\d+\.\s*)?[*_`]*)" + re.escape(fn), s):
                if fn_low not in seen:
                    seen.add(fn_low)
                    members.append(fn)
    return members


MCP_FIND_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "mcp_find",
        "description": "Search local MCP server tool schemas by keyword or server name.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Case-insensitive keyword filter."},
                "server": {"type": "string", "description": "Optional MCP server name filter."},
            },
            "required": ["query"],
        },
    },
}

MCP_CALL_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "mcp_call",
        "description": "Invoke an MCP tool discovered via `mcp_find`.",
        "parameters": {
            "type": "object",
            "properties": {
                "server": {"type": "string", "description": "MCP server name."},
                "tool": {"type": "string", "description": "Exact MCP tool name (without mcp_ prefix)."},
                "arguments": {"type": "object", "description": "Tool arguments object."},
            },
            "required": ["server", "tool", "arguments"],
        },
    },
}


def _env_flag(name: str, default: str = "1") -> str:
    return (os.environ.get(name, default) or default).strip().lower()


def _env_int(name: str, default: int, lo: int = 0) -> int:
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        return max(lo, int(raw))
    except ValueError:
        return default


@dataclasses.dataclass
class HarnessConfig:
    model: str
    base_url: str
    api_key: str
    enable_manifest: bool
    enable_ledger: bool
    enable_vision: bool
    enable_sandbox: bool
    enable_pe_mode: str  # "1", "l1", or "0"
    enable_cache: bool
    max_pe_reviews: int
    max_l1_retries: int
    pe_max_turns: int
    tool_result_chars: int
    keep_recent_results: int
    max_images: int
    finish_margin_sec: int
    pe_cutoff_sec: int
    enable_obs_mask: bool = True
    max_worker_turns: int = DEFAULT_MAX_WORKER_TURNS

    @classmethod
    def from_env(cls) -> HarnessConfig:
        model = os.environ.get("MODEL_NAME", "").strip()
        base_url = (os.environ.get("MODEL_BASE_URL") or os.environ.get("OPENAI_BASE_URL") or "").strip()
        api_key = (os.environ.get("MODEL_API_KEY") or os.environ.get("OPENAI_API_KEY") or "no-key").strip()
        pe_raw = _env_flag("PLE_ENABLE_PE_GATE", "1")
        if pe_raw in ("0", "false", "no", "off"):
            pe_mode = "0"
        elif pe_raw in ("l1", "layer1"):
            pe_mode = "l1"
        else:
            pe_mode = "1"
        return cls(
            model=model,
            base_url=base_url,
            api_key=api_key,
            enable_manifest=_env_flag("PLE_ENABLE_MANIFEST", "1") not in ("0", "false", "off", "no"),
            enable_ledger=_env_flag("PLE_ENABLE_LEDGER", "1") not in ("0", "false", "off", "no"),
            enable_vision=_env_flag("PLE_ENABLE_VISION", "1") not in ("0", "false", "off", "no"),
            enable_sandbox=_env_flag("PLE_ENABLE_SANDBOX", "1") not in ("0", "false", "off", "no"),
            enable_pe_mode=pe_mode,
            enable_cache=_env_flag("PLE_ENABLE_CACHE", "1") not in ("0", "false", "off", "no"),
            max_pe_reviews=_env_int("PLE_MAX_PE_REVIEWS", 2, lo=0),
            max_l1_retries=_env_int("PLE_MAX_L1_RETRIES", 3, lo=0),
            pe_max_turns=_env_int("PLE_PE_MAX_TURNS", DEFAULT_PE_MAX_TURNS, lo=1),
            tool_result_chars=_env_int("PLE_TOOL_RESULT_CHARS", DEFAULT_TOOL_RESULT_CHARS, lo=2000),
            keep_recent_results=_env_int("PLE_KEEP_RECENT_RESULTS", DEFAULT_KEEP_RECENT_RESULTS, lo=2),
            max_images=_env_int("PLE_MAX_IMAGES", DEFAULT_MAX_IMAGES, lo=0),
            finish_margin_sec=_env_int("PLE_FINISH_MARGIN_SEC", DEFAULT_FINISH_MARGIN_SEC, lo=5),
            pe_cutoff_sec=_env_int("PLE_PE_CUTOFF_SEC", DEFAULT_PE_CUTOFF_SEC, lo=30),
            enable_obs_mask=_env_flag("PLE_ENABLE_OBS_MASK", "1") not in ("0", "false", "off", "no"),
            max_worker_turns=_env_int("PLE_MAX_WORKER_TURNS", DEFAULT_MAX_WORKER_TURNS, lo=1),
        )

    def flags_slug(self) -> str:
        return (
            f"m={int(self.enable_manifest)},l={int(self.enable_ledger)},"
            f"v={int(self.enable_vision)},s={int(self.enable_sandbox)},"
            f"pe={self.enable_pe_mode},c={int(self.enable_cache)},om={int(self.enable_obs_mask)}"
        )


def model_kind(model_name: str) -> str:
    low = (model_name or "").lower()
    if "claude" in low or "opus" in low or "sonnet" in low or "haiku" in low:
        return "claude"
    if "gemini" in low or "gemma" in low:
        return "gemini"
    return "openai"


def default_compact_at(model_name: str) -> int:
    override = _env_int("PLE_COMPACT_AT_TOKENS", 0, lo=0)
    if override >= 8000:
        return override
    low = (model_name or "").lower()
    for prefix, val in COMPACT_AT_DEFAULTS:
        if prefix in low:
            return val
    return 95_000


def clip(text: str, max_chars: int = DEFAULT_TOOL_RESULT_CHARS) -> str:
    """Clip large text using 2/3 head + 1/3 tail preservation."""
    if len(text) <= max_chars:
        return text
    head = (max_chars * 2) // 3
    tail = max_chars - head
    dropped = len(text) - head - tail
    return f"{text[:head]}\n\n... [{dropped} chars omitted] ...\n\n{text[-tail:]}"


def _clean_token(val: Any) -> str:
    s = re.sub(r"\s+", "_", str(val).strip())
    return s or "-"


async def emit_telem(session: taskbridge.Session, event: str, **fields: Any) -> None:
    """Emit structured [TELEM] event to both session.log (relay) and stderr (serve.log)."""
    kv = " ".join(f"{k}={_clean_token(v)}" for k, v in fields.items())
    line = f"[TELEM] {event} {kv}".strip()
    sys.stderr.write(line + "\n")
    sys.stderr.flush()
    await session.log(line)


def estimate_message_tokens(msg: dict[str, Any]) -> int:
    """Rough char//4 token estimate, excluding base64 image payloads (1,200 fixed per image)."""
    chars = 16
    content = msg.get("content")
    image_tokens = 0
    if isinstance(content, str):
        chars += len(content)
    elif isinstance(content, list):
        for part in content:
            if not isinstance(part, dict):
                continue
            ptype = part.get("type")
            if ptype == "image_url":
                image_tokens += 1200
            elif ptype == "text":
                chars += len(part.get("text") or "")
            else:
                chars += len(json.dumps(part))
    if "tool_calls" in msg:
        chars += len(json.dumps(msg["tool_calls"]))
    if "reasoning_content" in msg and msg["reasoning_content"]:
        # Prior-turn reasoning_content is not retained/billed in OpenAI/Nemotron/DeepSeek prompts across turns.
        chars += len(str(msg["reasoning_content"])) // 8
    if "thinking_blocks" in msg and msg["thinking_blocks"]:
        chars += len(json.dumps(msg["thinking_blocks"]))
    return (chars // 4) + image_tokens


def estimate_tokens(messages: list[dict[str, Any]]) -> int:
    return sum(estimate_message_tokens(m) for m in messages)


def signed_thinking_blocks(blocks: Any) -> list[dict[str, Any]]:
    """Keep only thinking blocks carrying cryptographic signature (Anthropic rule)."""
    if not isinstance(blocks, list):
        return []
    out: list[dict[str, Any]] = []
    for b in blocks:
        if isinstance(b, dict) and b.get("signature"):
            out.append(b)
    return out


def mark_claude_cache(messages: list[dict[str, Any]], enable_cache: bool) -> list[dict[str, Any]]:
    """Apply explicit `cache_control: ephemeral` markers safely (<= 4 breakpoints)."""
    copied = copy.deepcopy(messages)
    if not enable_cache or not copied:
        return copied

    def _mark_msg(m: dict[str, Any]) -> None:
        c = m.get("content")
        if isinstance(c, str):
            m["content"] = [{"type": "text", "text": c, "cache_control": {"type": "ephemeral"}}]
        elif isinstance(c, list) and c:
            for idx in range(len(c) - 1, -1, -1):
                if isinstance(c[idx], dict) and c[idx].get("type") == "text":
                    c[idx]["cache_control"] = {"type": "ephemeral"}
                    break

    _mark_msg(copied[0])  # System prompt breakpoint
    if len(copied) >= 2:
        _mark_msg(copied[-1])  # Latest turn boundary breakpoint
    return copied


def build_chat_kwargs(
    model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    *,
    enable_cache: bool,
    max_tokens_cap: int | None = None,
    effort_override: str | None = "DEFAULT",
    use_legacy_max_tokens: bool = False,
) -> dict[str, Any]:
    """Build Chat Completions kwargs respecting `ple/docs/models.md` constraints."""
    kind = model_kind(model)
    merged: list[dict[str, Any]] = []
    for m in messages:
        if (
            merged
            and m.get("role") == "user"
            and merged[-1].get("role") == "user"
        ):
            prev_c = merged[-1].get("content")
            cur_c = m.get("content")
            prev_parts = list(prev_c) if isinstance(prev_c, list) else ([{"type": "text", "text": str(prev_c)}] if prev_c else [])
            cur_parts = list(cur_c) if isinstance(cur_c, list) else ([{"type": "text", "text": str(cur_c)}] if cur_c else [])
            merged[-1] = {**merged[-1], "content": prev_parts + cur_parts}
        else:
            merged.append(m)
    msgs = mark_claude_cache(merged, enable_cache) if kind == "claude" else merged

    kwargs: dict[str, Any] = {
        "model": model,
        "messages": msgs,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if tools:
        kwargs["tools"] = tools
        kwargs["tool_choice"] = "auto"

    if kind == "claude":
        mt = min(max_tokens_cap or 32_000, 32_000)
        kwargs["max_tokens"] = mt
        # Never send temperature/top_p/top_k/budget_tokens on Claude Opus 5.5
        if effort_override != "NONE":
            eff = "max" if effort_override == "DEFAULT" else effort_override
            if eff in ("low", "medium", "high", "max"):
                kwargs["reasoning_effort"] = eff
    elif kind == "gemini":
        mt = min(max_tokens_cap or 65_536, 65_536)
        kwargs["max_completion_tokens" if not use_legacy_max_tokens else "max_tokens"] = mt
        # Host confirmed (770166#3573796, Dec 21, 2026 UTC) Stage 2 defaults Gemini 4 Neon/Hydrogen to xhigh when omitted.
        # Omit reasoning_effort on DEFAULT for gemini-4 (never send MAX or thinkingBudget); honor explicit overrides.
        if effort_override == "DEFAULT" and "gemini-4" in model.lower():
            pass
        elif effort_override != "NONE":
            eff = "high" if effort_override in ("DEFAULT", "max") else effort_override
            if eff in ("low", "medium", "high"):
                kwargs["reasoning_effort"] = eff
    else:
        mt = min(max_tokens_cap or 32_768, 32_768)
        kwargs["max_completion_tokens" if not use_legacy_max_tokens else "max_tokens"] = mt
        if effort_override != "NONE":
            eff = "high" if effort_override in ("DEFAULT", "max") else effort_override
            if eff in ("low", "medium", "high"):
                kwargs["reasoning_effort"] = eff
    return kwargs


def to_responses_input(messages: list[dict[str, Any]]) -> tuple[str | None, list[dict[str, Any]]]:
    """Translate Chat Completions history to OpenAI Responses API `(instructions, input)`."""
    instructions: str | None = None
    items: list[dict[str, Any]] = []
    for m in messages:
        role = m.get("role")
        content = m.get("content")
        if role == "system" and instructions is None and isinstance(content, str):
            instructions = content
            continue
        if role == "assistant":
            if content:
                txt = content if isinstance(content, str) else json.dumps(content)
                items.append({"role": "assistant", "content": [{"type": "output_text", "text": txt}]})
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") or {}
                items.append({
                    "type": "function_call",
                    "call_id": tc.get("id") or "",
                    "name": fn.get("name") or "",
                    "arguments": fn.get("arguments") or "{}",
                })
        elif role == "tool":
            out_txt = content if isinstance(content, str) else json.dumps(content)
            items.append({
                "type": "function_call_output",
                "call_id": m.get("tool_call_id") or "",
                "output": out_txt,
            })
        else:
            if isinstance(content, list):
                parts: list[dict[str, Any]] = []
                for p in content:
                    if not isinstance(p, dict):
                        continue
                    if p.get("type") == "text":
                        parts.append({"type": "input_text", "text": p.get("text") or ""})
                    elif p.get("type") == "image_url":
                        url = ((p.get("image_url") or {}).get("url") or "")
                        if url:
                            parts.append({"type": "input_image", "image_url": url})
                items.append({"role": "user", "content": parts})
            else:
                items.append({"role": "user", "content": str(content or "")})
    return instructions, items


@dataclasses.dataclass
class LLMReply:
    content: str = ""
    reasoning_content: str = ""
    thinking_blocks: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    tool_calls: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    extra_content: dict[str, Any] | None = None
    finish_reason: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0

    def to_assistant_message(self) -> dict[str, Any]:
        msg: dict[str, Any] = {"role": "assistant", "content": self.content or None}
        if self.tool_calls:
            msg["tool_calls"] = self.tool_calls
        if self.reasoning_content:
            msg["reasoning_content"] = self.reasoning_content
        signed = signed_thinking_blocks(self.thinking_blocks)
        if signed:
            msg["thinking_blocks"] = signed
        if self.extra_content:
            msg["extra_content"] = self.extra_content
        return msg


class _TokenBudgetReached(RuntimeError):
    """Raised before dispatching an LLM call once cumulative tokens hit max_total_tokens."""


class _DeltaAccumulator:
    """Merge OpenAI / Gemini / Claude Chat Completions SSE chunks faithfully."""

    def __init__(self) -> None:
        self.content_parts: list[str] = []
        self.reasoning_parts: list[str] = []
        self.thinking_blocks: dict[int, dict[str, Any]] = {}
        self.tool_calls_list: list[dict[str, Any]] = []
        self._slot_by_idx: dict[int, int] = {}
        self._slot_by_id: dict[str, int] = {}
        self._open_null_idx_slots = 0
        self.ambiguous_tool_calls = False
        self.extra_content: dict[str, Any] | None = None
        self.finish_reason: str | None = None
        self.input_tokens = 0
        self.output_tokens = 0
        self.cache_read_tokens = 0

    def feed(self, chunk: Any) -> str:
        usage = getattr(chunk, "usage", None)
        if usage is not None:
            self.input_tokens = int(getattr(usage, "prompt_tokens", 0) or self.input_tokens)
            self.output_tokens = int(getattr(usage, "completion_tokens", 0) or self.output_tokens)
            details = getattr(usage, "prompt_tokens_details", None)
            if details is not None:
                self.cache_read_tokens = int(getattr(details, "cached_tokens", 0) or self.cache_read_tokens)
            c_read = getattr(usage, "cache_read_input_tokens", None)
            if c_read is not None:
                self.cache_read_tokens = int(c_read or self.cache_read_tokens)

        choices = getattr(chunk, "choices", None) or []
        if not choices:
            return ""
        c0 = choices[0]
        fr = getattr(c0, "finish_reason", None)
        if fr:
            self.finish_reason = fr
        delta = getattr(c0, "delta", None)
        if delta is None:
            return ""

        d_extra = getattr(delta, "model_extra", None) or {}
        if isinstance(d_extra, dict) and d_extra.get("extra_content"):
            self.extra_content = d_extra["extra_content"]

        text_added = ""
        content = getattr(delta, "content", None)
        if content:
            self.content_parts.append(content)
            text_added = content

        rc = (
            getattr(delta, "reasoning_content", None)
            or d_extra.get("reasoning_content")
            or getattr(delta, "reasoning", None)
            or d_extra.get("reasoning")
        )
        if rc:
            self.reasoning_parts.append(str(rc))

        tb = getattr(delta, "thinking_blocks", None) or d_extra.get("thinking_blocks")
        if isinstance(tb, list):
            for idx, blk in enumerate(tb):
                if not isinstance(blk, dict):
                    continue
                bidx = int(blk.get("index", idx))
                cur = self.thinking_blocks.setdefault(bidx, {"type": blk.get("type", "thinking"), "thinking": ""})
                if blk.get("thinking"):
                    cur["thinking"] = cur.get("thinking", "") + str(blk["thinking"])
                if blk.get("signature"):
                    cur["signature"] = blk["signature"]

        tcs = getattr(delta, "tool_calls", None) or []
        seen_idx_in_chunk: set[int] = set()
        for pos, tc in enumerate(tcs):
            raw_idx = getattr(tc, "index", None)
            tc_id = str(getattr(tc, "id", None) or "")
            fn = getattr(tc, "function", None)
            fn_name = str(getattr(fn, "name", None) or "") if fn is not None else ""
            slot: int | None = None

            if tc_id and tc_id in self._slot_by_id:
                slot = self._slot_by_id[tc_id]
            elif raw_idx is not None:
                tidx = int(raw_idx)
                cand = self._slot_by_idx.get(tidx)
                if cand is not None and tidx not in seen_idx_in_chunk:
                    existing_id = self.tool_calls_list[cand]["id"]
                    # New call_id or new function name after arguments already started means a distinct call sharing index 0
                    if not (tc_id and existing_id and tc_id != existing_id) and not (
                        fn_name and self.tool_calls_list[cand]["function"]["arguments"].strip() and tc_id
                    ):
                        slot = cand
                seen_idx_in_chunk.add(tidx)
            elif not tc_id and pos == 0 and self.tool_calls_list:
                if self._open_null_idx_slots > 1 and not fn_name:
                    self.ambiguous_tool_calls = True
                    return ""
                cand = len(self.tool_calls_list) - 1
                if not (fn_name and self.tool_calls_list[cand]["function"]["arguments"].strip()):
                    slot = cand

            if slot is None:
                slot = len(self.tool_calls_list)
                self.tool_calls_list.append(
                    {"id": "", "type": "function", "function": {"name": "", "arguments": ""}}
                )
                if raw_idx is None:
                    self._open_null_idx_slots += 1
            if tc_id:
                self._slot_by_id[tc_id] = slot
                self.tool_calls_list[slot]["id"] = tc_id
            if raw_idx is not None:
                self._slot_by_idx[int(raw_idx)] = slot

            entry = self.tool_calls_list[slot]
            tc_extra = getattr(tc, "model_extra", None) or {}
            if isinstance(tc_extra, dict) and tc_extra.get("extra_content"):
                entry["extra_content"] = tc_extra["extra_content"]
            if fn is not None:
                if fn_name:
                    cur_fn = entry["function"]["name"]
                    if not cur_fn:
                        entry["function"]["name"] = fn_name
                    elif cur_fn != fn_name:
                        entry["function"]["name"] = cur_fn + fn_name
                fn_args = getattr(fn, "arguments", None)
                if fn_args:
                    entry["function"]["arguments"] += fn_args
        return text_added

    def build(self) -> LLMReply:
        tcs = list(self.tool_calls_list)
        tbs = [self.thinking_blocks[i] for i in sorted(self.thinking_blocks)]
        return LLMReply(
            content="".join(self.content_parts),
            reasoning_content="".join(self.reasoning_parts),
            thinking_blocks=tbs,
            tool_calls=tcs,
            extra_content=self.extra_content,
            finish_reason=self.finish_reason,
            input_tokens=self.input_tokens,
            output_tokens=self.output_tokens,
            cache_read_tokens=self.cache_read_tokens,
        )


def _error_status_and_msg(exc: Exception) -> tuple[int | None, str]:
    status = getattr(exc, "status_code", None)
    return status, str(exc).lower()


def _is_retryable_llm_error(exc: Exception, status: int | None) -> bool:
    if status in (408, 409, 429) or (status is not None and status >= 500):
        return True
    if status is not None:
        return False
    return isinstance(
        exc,
        (
            openai.APIConnectionError,
            openai.APITimeoutError,
            openai.RateLimitError,
            openai.InternalServerError,
            _httpx.HTTPError,
            asyncio.TimeoutError,
            ConnectionError,
            OSError,
        ),
    )


def _parse_context_limit_from_error(msg: str) -> int | None:
    m = re.search(r"maximum context length is (\d+)|context window[^\d]*(\d+)|exceeds? limit[^\d]*(\d+)", msg)
    if not m:
        return None
    for g in m.groups():
        if g and int(g) >= 8000:
            return int(g)
    return None


def _parse_image_limit_from_error(msg: str) -> int | None:
    m = re.search(
        r"at most\s+(\d+)\s*image|max(?:imum)?(?:\s+of)?\s+(\d+)\s*image|"
        r"more than\s+(\d+)\s*image|exceeds?\s+(\d+)\s*image|"
        r"(\d+)\s*images?\s*(?:max|maximum|limit|allowed|per\s+prompt)",
        msg,
    )
    if not m:
        return None
    for g in m.groups():
        if g and int(g) >= 1:
            return int(g)
    return None


def find_safe_compact_cut(messages: list[dict[str, Any]], keep_recent: int = DEFAULT_KEEP_RECENT_RESULTS) -> int:
    """Find largest cut index >= 2 so `messages[cut:]` keeps >= keep_recent items without splitting tool batches."""
    if len(messages) <= 4:
        return len(messages)
    target = max(2, len(messages) - max(4, keep_recent))
    # Walk forward/backward to land strictly on a non-tool message (not tool role, nor orphan tool reply).
    while target > 2 and target < len(messages) and messages[target].get("role") == "tool":
        target -= 1
    if target <= 2:
        return 2
    # Never cut right after an assistant message containing tool_calls without keeping its tool replies.
    prev = messages[target - 1]
    if prev.get("role") == "assistant" and prev.get("tool_calls"):
        target -= 1
    return max(2, target)


def format_dropped_for_summary(dropped: list[dict[str, Any]], max_chars: int = 48_000) -> str:
    """Render dropped messages densely without JSON syntax, base64 URLs, or stale thinking dumps."""
    lines: list[str] = []
    for m in dropped:
        role = str(m.get("role") or "unknown").upper()
        content = m.get("content")
        body_parts: list[str] = []
        if isinstance(content, str):
            body_parts.append(content)
        elif isinstance(content, list):
            for p in content:
                if not isinstance(p, dict):
                    continue
                if p.get("type") == "text":
                    body_parts.append(str(p.get("text") or ""))
                elif p.get("type") == "image_url":
                    body_parts.append("[image]")
        tcs = m.get("tool_calls") or []
        if tcs:
            calls_s = ", ".join(
                f"{(tc.get('function') or {}).get('name', '?')}({str((tc.get('function') or {}).get('arguments', ''))[:160]})"
                for tc in tcs
            )
            body_parts.append(f"CALLS: {calls_s}")
        joined = " ".join(s.strip() for s in body_parts if s and s.strip())
        if joined:
            lines.append(f"[{role}] {clip(joined, 3000)}")
    return clip("\n".join(lines), max_chars)


class MCPHub:
    """Connects to task MCP servers and serves direct tools or `mcp_find`/`mcp_call`."""

    def __init__(self, session: taskbridge.Session) -> None:
        self.session = session
        self.clients: dict[str, taskbridge.MCPClient] = {}
        self.schemas_by_server: dict[str, list[dict[str, Any]]] = {}
        self.direct_tools: list[dict[str, Any]] = []
        self.direct_mode = True

    async def connect_all(self) -> int:
        servers = getattr(self.session, "mcp_servers", None) or []
        all_prefixed: list[dict[str, Any]] = []
        for srv in servers:
            name = str(srv.get("name") or "mcp").strip()
            url = str(srv.get("url") or "").strip()
            if not url:
                continue
            client = taskbridge.MCPClient(self.session, url)
            try:
                await client.initialize()
                tools = await client.list_tools()
            except Exception as exc:
                await self.session.log(f"MCP init failed for {name}: {type(exc).__name__}: {exc}")
                continue
            self.clients[name] = client
            srv_list: list[dict[str, Any]] = []
            for t in tools:
                tname = t.get("name") or ""
                if not tname:
                    continue
                schema = {
                    "type": "function",
                    "function": {
                        "name": f"mcp_{name}__{tname}",
                        "description": (t.get("description") or "")[:400],
                        "parameters": t.get("inputSchema") or {"type": "object", "properties": {}},
                    },
                }
                srv_list.append({"name": tname, "description": t.get("description") or "", "schema": schema})
                all_prefixed.append(schema)
            self.schemas_by_server[name] = srv_list

        all_prefixed.sort(key=lambda t: str((t.get("function") or {}).get("name") or ""))
        serialized_len = len(json.dumps(all_prefixed)) if all_prefixed else 0
        if all_prefixed and (len(all_prefixed) + 12 > MAX_TOOLS or serialized_len > DIRECT_MCP_CHARS):
            self.direct_mode = False
            self.direct_tools = [MCP_FIND_SCHEMA, MCP_CALL_SCHEMA]
        else:
            self.direct_mode = True
            self.direct_tools = all_prefixed
        return len(self.clients)

    def all_prefixed_tools(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for items in self.schemas_by_server.values():
            for it in items:
                out.append(it["schema"])
        return out

    def prompt_summary(self, max_chars: int = 1800) -> str:
        """Render concise overview of connected MCP apps & tools for worker/PE awareness."""
        if not self.schemas_by_server:
            return ""
        lines = [f"[MCP WORKSPACE APPS] {len(self.clients)} server(s) connected (`mode={'direct' if self.direct_mode else 'mcp_find/mcp_call'}`):"]
        for sname in sorted(self.schemas_by_server):
            items = self.schemas_by_server[sname]
            tnames = sorted(it["name"] for it in items)
            reads = [t for t in tnames if re.match(r"^(?:get|list|read|search|find|query|inspect|fetch|show|view)[_-]", t, re.I)]
            writes = [t for t in tnames if t not in reads]
            r_str = ", ".join(reads[:10]) + (f" (+{len(reads)-10})" if len(reads) > 10 else "")
            w_str = ", ".join(writes[:10]) + (f" (+{len(writes)-10})" if len(writes) > 10 else "")
            lines.append(f"  - server={sname} ({len(tnames)} tools) | read=[{r_str or 'none'}] | action/write=[{w_str or 'none'}]")
        lines.append("  Action rule: inspect relevant emails/tickets/files/wiki first; if prompt updates app state/comments/uploads/tickets, execute write tools too.")
        txt = "\n".join(lines)
        return txt if len(txt) <= max_chars else (txt[: max_chars - 16] + "\n  ...[truncated]")

    def find_tools(self, query: str, server: str | None = None) -> str:
        """Search loaded MCP tool schemas by case-insensitive keyword or server."""
        q = (query or "").strip().lower()
        hits: list[dict[str, Any]] = []
        for sname, items in self.schemas_by_server.items():
            if server and sname != server:
                continue
            for it in items:
                blob = f"{sname} {it['name']} {it['description']}".lower()
                if not q or q in blob:
                    hits.append({
                        "server": sname,
                        "tool": it["name"],
                        "description": it["description"][:250],
                        "parameters": it["schema"]["function"]["parameters"],
                    })
                    if len(hits) >= 25:
                        break
        return json.dumps({"ok": True, "matches": hits})

    async def call_mcp(self, full_or_server: str, tool: str | None, args: dict[str, Any]) -> str:
        if tool is None:
            server_name = ""
            tool_name = ""
            for sname in sorted(self.clients, key=len, reverse=True):
                prefix = f"mcp_{sname}__"
                if full_or_server.startswith(prefix):
                    server_name = sname
                    tool_name = full_or_server[len(prefix) :]
                    break
            if not server_name or not tool_name:
                return json.dumps({"ok": False, "error": f"invalid direct MCP tool name: {full_or_server}"})
        else:
            server_name, tool_name = full_or_server, tool
        client = self.clients.get(server_name)
        if client is None:
            return json.dumps({"ok": False, "error": f"unknown MCP server: {server_name}"})
        try:
            res = await client.call_tool(tool_name, args or {})
            return json.dumps(res)
        except Exception as exc:
            return json.dumps({"ok": False, "error": f"MCP error: {type(exc).__name__}: {exc}"})


class EngineeringAgent:
    """Orchestrates worker loop, modular tools, compaction, PE gate, and LLM resilience."""

    def __init__(
        self,
        session: taskbridge.Session,
        cfg: HarnessConfig,
        client: openai.AsyncOpenAI | None = None,
    ) -> None:
        self.session = session
        self.cfg = cfg
        if client is not None:
            self.client = client
            self._owns_client = False
        else:
            ssl_verify: str | bool = True
            if not os.environ.get("SSL_CERT_FILE") and not os.path.exists("/etc/ssl/certs/ca-certificates.crt"):
                try:
                    import certifi

                    ssl_verify = certifi.where()
                except ImportError:
                    pass
            http_client = openai.DefaultAsyncHttpxClient(
                trust_env=True,
                verify=ssl_verify,
                timeout=_httpx.Timeout(connect=30.0, read=1200.0, write=60.0, pool=30.0),
                limits=_httpx.Limits(max_connections=8, max_keepalive_connections=2, keepalive_expiry=300.0),
            )
            self.client = openai.AsyncOpenAI(
                base_url=cfg.base_url or None,
                api_key=cfg.api_key or "no-key",
                http_client=http_client,
                max_retries=0,
            )
            self._owns_client = True

        self.ledger = FactLedger() if cfg.enable_ledger else None
        self.obs_store = ObservationStore()
        self.mcp = MCPHub(session)
        self.baseline_snapshot: dict[str, dict[str, int]] = {}
        self.manifest_text = ""
        self.compact_at_tokens = default_compact_at(cfg.model)
        self.tool_char_limit = (
            min(cfg.tool_result_chars, 16_000)
            if self.compact_at_tokens <= 40_000
            else cfg.tool_result_chars
        )
        self.mask_at_tokens = max(20_000, int(self.compact_at_tokens * 0.70))
        self.next_mask_est = self.mask_at_tokens
        out_cap = _env_int("PLE_MAX_OUTPUT_TOKENS", 0, lo=0)
        self.max_tokens_cap: int | None = out_cap if out_cap >= 1024 else None
        self.effort_override: str | None = "DEFAULT"
        self.use_legacy_max_tokens = False
        self.use_responses_api = False
        self.cache_runtime_enabled = cfg.enable_cache
        self.vision_runtime_disabled = not is_vision_capable(cfg.model)
        self.provider_image_cap: int | None = None
        self.total_budget_sec = session.time_left()
        self.turns = 0
        self.t_start = time.monotonic()
        self.max_total_tokens = _env_int("PLE_MAX_TOTAL_TOKENS", 94_000_000, lo=1_000)
        self.cum_total_tokens = 0
        self.tok_budget_warned = False
        self.last_real_tokens = 0
        self.last_real_msg_idx = 0
        self.wrapup_warned = False
        self.turn_wrapup_warned = False
        self.turn_final_warned = False
        self.milestone_stage = 0
        self.vision_calls_by_path: dict[str, int] = {}
        self.bash_calls_done = 0
        self.last_bash_turn = -1
        self.last_script_write_turn = -1
        self._last_pe_skipped = False
        self._last_pe_skip_reason = ""
        self._last_pe_inconclusive = False
        self._last_mcp_evidence_ok: bool | None = None
        self._last_tool_evidence_ok: bool | None = None

    async def close(self) -> None:
        if self._owns_client:
            try:
                await self.client.close()
            except Exception:
                pass

    def _effective_margin(self) -> float:
        if self.total_budget_sec is None:
            return float(self.cfg.finish_margin_sec)
        return float(min(self.cfg.finish_margin_sec, max(5.0, self.total_budget_sec / 4.0)))

    def usable_time_left(self) -> float | None:
        rem = self.session.time_left()
        if rem is None:
            return None
        return max(0.0, rem - self._effective_margin())

    def exec_timeout(self, requested: Any = None) -> int:
        capped = safe_bounded_int(requested, 120, 1, 600)
        usable = self.usable_time_left()
        if usable is not None:
            return max(1, min(capped, int(usable)))
        return capped

    def worker_tools(self) -> list[dict[str, Any]]:
        tools = list(BASE_TOOLS)
        if self.cfg.enable_vision and not self.vision_runtime_disabled:
            tools.extend([VIEW_IMAGE_SCHEMA, VIEW_PDF_SCHEMA])
        if self.cfg.enable_ledger:
            tools.append(MANAGE_FACTS_SCHEMA)
        tools.extend(self.mcp.direct_tools)
        return tools

    def pe_tools(self) -> list[dict[str, Any]]:
        read_schema = next(t for t in BASE_TOOLS if t["function"]["name"] == "read_file")
        tools: list[dict[str, Any]] = [read_schema]
        if self.cfg.enable_vision and not self.vision_runtime_disabled:
            tools.extend([VIEW_IMAGE_SCHEMA, VIEW_PDF_SCHEMA])
        if self.cfg.enable_ledger:
            tools.append(MANAGE_FACTS_LIST_SCHEMA)
        ro_mcp = filter_readonly_mcp_tools(self.mcp.all_prefixed_tools())
        tools.extend(ro_mcp[:40])
        return tools

    async def _stream_chat_once(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        update_final: bool = True,
    ) -> LLMReply:
        kwargs = build_chat_kwargs(
            self.cfg.model,
            messages,
            tools,
            enable_cache=self.cache_runtime_enabled,
            max_tokens_cap=self.max_tokens_cap,
            effort_override=self.effort_override,
            use_legacy_max_tokens=self.use_legacy_max_tokens,
        )
        acc = _DeltaAccumulator()
        prev_final = self.session.final_message
        usable = self.usable_time_left()
        req_tmo = max(5.0, min(1200.0, usable)) if usable is not None else 1200.0

        async def _consume() -> LLMReply:
            stream = await self.client.chat.completions.create(**kwargs)
            async for chunk in stream:
                added = acc.feed(chunk)
                if update_final and added:
                    cur = "".join(acc.content_parts).strip()
                    if cur:
                        self.session.final_message = cur[-4000:]
            return acc.build()

        try:
            reply = await asyncio.wait_for(_consume(), timeout=req_tmo)
        except Exception:
            if update_final:
                self.session.final_message = prev_final
            raise
        if acc.ambiguous_tool_calls:
            if update_final:
                self.session.final_message = prev_final
            raise ConnectionError(
                "Ambiguous SSE tool_calls continuation without id or index; discarding partial turn and retrying"
            )
        if not reply.finish_reason:
            if update_final:
                self.session.final_message = prev_final
            raise ConnectionError("SSE stream ended without finish_reason; discarding partial turn and retrying")
        return reply

    async def _stream_responses_once(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        update_final: bool = True,
    ) -> LLMReply:
        instructions, items = to_responses_input(messages)
        kwargs: dict[str, Any] = {
            "model": self.cfg.model,
            "input": items,
            "stream": True,
        }
        if instructions:
            kwargs["instructions"] = instructions
        if tools:
            kwargs["tools"] = [
                {
                    "type": "function",
                    "name": t["function"]["name"],
                    "description": t["function"].get("description", ""),
                    "parameters": t["function"].get("parameters", {"type": "object", "properties": {}}),
                }
                for t in tools
            ]
        reply = LLMReply()
        calls_by_item_id: dict[str, dict[str, Any]] = {}
        stream = await self.client.responses.create(**kwargs)
        async for ev in stream:
            etype = getattr(ev, "type", "")
            if etype == "response.output_text.delta":
                delta = getattr(ev, "delta", "") or ""
                reply.content += delta
                if update_final and delta:
                    self.session.final_message = reply.content.strip()[-4000:]
            elif etype == "response.output_item.added":
                item = getattr(ev, "item", None)
                if item and getattr(item, "type", "") == "function_call":
                    item_id = getattr(item, "id", "") or ""
                    call_id = getattr(item, "call_id", None) or item_id
                    key = item_id or call_id
                    calls_by_item_id[key] = {
                        "id": call_id,
                        "type": "function",
                        "function": {"name": getattr(item, "name", "") or "", "arguments": ""},
                    }
            elif etype == "response.function_call_arguments.delta":
                key = getattr(ev, "item_id", "") or getattr(ev, "call_id", "") or ""
                if key in calls_by_item_id:
                    calls_by_item_id[key]["function"]["arguments"] += getattr(ev, "delta", "") or ""
            elif etype == "response.completed":
                resp = getattr(ev, "response", None)
                usage = getattr(resp, "usage", None) if resp else None
                if usage:
                    reply.input_tokens = int(getattr(usage, "input_tokens", 0) or 0)
                    reply.output_tokens = int(getattr(usage, "output_tokens", 0) or 0)
                reply.finish_reason = "stop"
        reply.tool_calls = list(calls_by_item_id.values())
        return reply

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        *,
        role_label: str = "worker",
        update_final: bool = True,
    ) -> LLMReply:
        """Execute LLM request with retry waits, 400 `remedy()`, and Responses fallback."""
        last_exc: Exception | None = None
        transient_retries = 0
        shrink_attempts = 0
        sanitized_tool_text = False
        for _ in range(len(RETRY_WAITS) + 6):
            usable = self.usable_time_left()
            if usable is not None and usable <= 1.0 and role_label != "wrapup":
                raise TimeoutError("Deadline margin reached before LLM call")
            if self.cum_total_tokens >= self.max_total_tokens:
                raise _TokenBudgetReached(
                    f"Combined token budget reached ({self.cum_total_tokens}/{self.max_total_tokens})"
                )

            try:
                if self.use_responses_api:
                    reply = await self._stream_responses_once(messages, tools, update_final=update_final)
                else:
                    reply = await self._stream_chat_once(messages, tools, update_final=update_final)

                self.cum_total_tokens += max(0, reply.input_tokens) + max(0, reply.output_tokens)
                await self.session.usage(
                    self.cfg.model,
                    input_tokens=reply.input_tokens,
                    output_tokens=reply.output_tokens,
                    cache_read_tokens=reply.cache_read_tokens,
                )
                return reply
            except (taskbridge.Cancelled, asyncio.CancelledError, _TokenBudgetReached):
                raise
            except Exception as exc:
                last_exc = exc
                status, msg = _error_status_and_msg(exc)
                # Reactive 400 / streamed APIError recovery (`remedy()`)
                is_safety_5xx_persist = (
                    status in (500, 502, 503)
                    and transient_retries >= 1
                    and any(k in msg for k in ("content safety", "safety screening"))
                )
                if is_safety_5xx_persist and strip_all_images(messages) > 0:
                    self.vision_runtime_disabled = True
                    await self.session.log(
                        f"Disabled vision images after persistent endpoint {status} safety screening outage"
                    )
                    continue
                is_remediable_stream_err = status is None and isinstance(exc, openai.APIError) and any(
                    k in msg
                    for k in (
                        "multimodal",
                        "image_url",
                        "image",
                        "vision",
                        "content safety",
                        "safety screening",
                        "rejected",
                        "context",
                        "token",
                        "too long",
                        "maximum",
                        "max_completion_tokens",
                        "reasoning_effort",
                        "cache_control",
                        "responses",
                    )
                )
                if status in (400, 404, 422) or is_remediable_stream_err:
                    if (
                        (("responses" in msg and "chat" in msg) or (status == 404 and not self.use_responses_api))
                        and model_kind(self.cfg.model) not in ("gemini", "claude")
                    ):
                        self.use_responses_api = True
                        continue
                    img_lim = _parse_image_limit_from_error(msg)
                    is_img_count_err = img_lim is not None or (
                        "image" in msg
                        and any(k in msg for k in ("at most", "too many", "limit", "exceed", "more than"))
                    )
                    if is_img_count_err:
                        live_now = sum(
                            1
                            for m in messages
                            if isinstance(m.get("content"), list)
                            for p in m["content"]
                            if isinstance(p, dict) and p.get("type") == "image_url"
                        )
                        if live_now > 1:
                            new_cap = min(img_lim, live_now - 1) if img_lim else max(1, live_now // 2)
                            new_cap = max(1, new_cap)
                            keep_imgs = min(new_cap, max(1, new_cap // 2))
                            if prune_old_images(messages, max_images=keep_imgs) > 0:
                                self.provider_image_cap = (
                                    new_cap
                                    if self.provider_image_cap is None
                                    else min(self.provider_image_cap, new_cap)
                                )
                                self.cfg.max_images = min(self.cfg.max_images, keep_imgs)
                                await self.session.log(
                                    f"Pruned old images after endpoint limit ({img_lim or '?'}); keeping {keep_imgs} (cap={new_cap})"
                                )
                                continue
                    is_img_or_safety = any(
                        k in msg
                        for k in ("image_url", "image", "multimodal", "vision", "content safety", "safety screening", "rejected")
                    )
                    if is_img_or_safety and strip_all_images(messages) > 0:
                        self.vision_runtime_disabled = True
                        await self.session.log(f"Disabled vision images after endpoint {status or 'stream'} rejection")
                        continue
                    if status == 422 and not sanitized_tool_text:
                        sanitized_tool_text = True
                        changed_txt = False
                        for m in messages[2:]:
                            if m.get("role") == "tool" and isinstance(m.get("content"), str):
                                cleaned = "".join(
                                    ch if (ch in ("\n", "\t") or 32 <= ord(ch) < 127) else " "
                                    for ch in m["content"]
                                )
                                if cleaned != m["content"]:
                                    m["content"] = cleaned
                                    changed_txt = True
                        if changed_txt:
                            await self.session.log("Sanitized non-ASCII tool outputs after endpoint 422 rejection")
                            continue
                    if "cache_control" in msg and self.cache_runtime_enabled:
                        self.cache_runtime_enabled = False
                        continue
                    if "max_completion_tokens" in msg and not self.use_legacy_max_tokens:
                        self.use_legacy_max_tokens = True
                        continue
                    if "reasoning_effort" in msg and self.effort_override != "NONE":
                        self.effort_override = "high" if self.effort_override == "DEFAULT" else "NONE"
                        continue
                    if "reasoning_content" in msg:
                        stripped_rc = False
                        for m in messages:
                            if m.get("role") == "assistant" and "reasoning_content" in m:
                                m.pop("reasoning_content", None)
                                stripped_rc = True
                        if stripped_rc:
                            await self.session.log("Stripped reasoning_content from history after endpoint rejection")
                            continue
                    if any(k in msg for k in ("context", "token", "too long", "maximum")):
                        parsed_lim = _parse_context_limit_from_error(msg)
                        if parsed_lim:
                            self.compact_at_tokens = min(self.compact_at_tokens, int(parsed_lim * 0.72))
                        need_prompt_shrink = any(
                            k in msg for k in ("input_token", "even without any output", "prompt contains")
                        )
                        if (self.max_tokens_cap is None or self.max_tokens_cap > 8192) and not need_prompt_shrink:
                            self.max_tokens_cap = 8192
                        else:
                            if self.max_tokens_cap is None or self.max_tokens_cap > 8192:
                                self.max_tokens_cap = 8192
                            shrink_attempts += 1
                            await self.compact(messages, force=True)
                            if shrink_attempts >= 2:
                                for m in messages[2:]:
                                    if m.get("role") == "tool" and isinstance(m.get("content"), str) and len(m["content"]) > 2500:
                                        m["content"] = clip(m["content"], 2500)
                                self.last_real_tokens = 0
                                self.last_real_msg_idx = 0
                        continue
                    raise

                # Transient retry (408, 409, 429, 5xx, network/stream drops)
                if _is_retryable_llm_error(exc, status) and transient_retries < len(RETRY_WAITS):
                    wait = float(RETRY_WAITS[transient_retries]) + random.uniform(0.5, 4.5)
                    transient_retries += 1
                    if status == 429:
                        resp = getattr(exc, "response", None)
                        hdrs = getattr(resp, "headers", None) or {}
                        ra = hdrs.get("retry-after") or hdrs.get("Retry-After")
                        if ra is not None:
                            try:
                                wait = max(wait, min(95.0, float(ra) + 1.0))
                            except Exception:
                                pass
                        elif transient_retries >= 2:
                            wait = max(wait, 15.0 + random.uniform(1.0, 6.0))
                    rem = self.usable_time_left()
                    if rem is not None:
                        if rem <= 2.0:
                            break
                        wait = min(wait, max(0.5, rem - 1.0))
                    await self.session.log(f"LLM transient error ({type(exc).__name__}); retrying in {wait:.1f}s")
                    await asyncio.sleep(wait)
                    continue
                raise

        assert last_exc is not None
        raise last_exc

    def current_context_tokens(self, messages: list[dict[str, Any]]) -> int:
        """Return live context tokens: authoritative API prompt_tokens + new delta when calibrated."""
        if self.last_real_tokens > 0 and self.last_real_msg_idx <= len(messages):
            delta = estimate_tokens(messages[self.last_real_msg_idx :])
            return self.last_real_tokens + delta
        return estimate_tokens(messages)

    async def compact(self, messages: list[dict[str, Any]], force: bool = False) -> bool:
        """Compact older turn history at safe tool boundaries while injecting ledger summary."""
        est = self.current_context_tokens(messages)
        if not force and est < self.compact_at_tokens:
            return False

        # First evict excess live image_url payloads cleanly.
        prune_old_images(messages, max_images=min(2, self.cfg.max_images))
        cut = find_safe_compact_cut(messages, keep_recent=self.cfg.keep_recent_results)
        if cut <= 2 and force:
            cut = find_safe_compact_cut(messages, keep_recent=2)
        if cut <= 2:
            # Emergency unread tool truncation if single block dominates.
            lim_chars = 2000 if force else 4000
            for m in messages[2:]:
                if m.get("role") == "tool" and isinstance(m.get("content"), str) and len(m["content"]) > lim_chars:
                    m["content"] = clip(m["content"], lim_chars)
            self.last_real_tokens = 0
            self.last_real_msg_idx = 0
            return True

        head = messages[:2]
        dropped = messages[2:cut]
        tail = messages[cut:]
        if force or self.compact_at_tokens <= 40_000:
            cap_tail = 5_000 if force else 8_000
            for m in tail:
                if m.get("role") == "tool" and isinstance(m.get("content"), str) and len(m["content"]) > cap_tail:
                    m["content"] = clip(m["content"], cap_tail)

        summary_text = ""
        try:
            usable = self.usable_time_left()
            if self.cum_total_tokens < self.max_total_tokens and (usable is None or usable > 20.0):
                sum_cap = min(48_000, max(16_000, self.compact_at_tokens))
                sum_msgs = [
                    {"role": "system", "content": SUMMARY_PROMPT},
                    {"role": "user", "content": format_dropped_for_summary(dropped, max_chars=sum_cap)},
                ]
                sum_reply = await self.complete(sum_msgs, tools=None, role_label="compact", update_final=False)
                if sum_reply.finish_reason == "length":
                    summary_text = (
                        f"[Compacted {len(dropped)} earlier messages; summary hit token length ceiling and was discarded. "
                        "Verify exact values and constraints from the ledger and files on disk.]"
                    )
                else:
                    summary_text = (sum_reply.content or "").strip()
        except (taskbridge.Cancelled, asyncio.CancelledError):
            raise
        except _TokenBudgetReached:
            return False
        except Exception:
            summary_text = f"[Compacted {len(dropped)} earlier messages to fit context window.]"

        ledger_block = self.ledger.render_compact(max_chars=4000) if self.ledger is not None else ""
        parts = ["<compacted_context>", summary_text or "[Prior turns compacted]"]
        if ledger_block:
            parts.append(ledger_block)
        rem_s = self.usable_time_left()
        rem_note = f", ~{int(rem_s // 60)}m left" if rem_s is not None else ""
        parts.append(
            f"[Active State: Turn {self.turns}{rem_note}] Re-verify actual files in `workdir` (`output/`) "
            "and governing constraints on disk before relying on summarized claims."
        )
        parts.append("</compacted_context>")
        bridge_msg = {"role": "user", "content": "\n\n".join(parts)}
        messages[:] = [*head, bridge_msg, *tail]
        self.last_real_tokens = 0
        self.last_real_msg_idx = 0
        self.next_mask_est = self.mask_at_tokens
        return True

    async def run_tool(
        self,
        name: str,
        raw_args: str,
        *,
        readonly_mode: bool = False,
        allowed_tools: set[str] | None = None,
    ) -> tuple[str, PendingImage | None]:
        """Dispatch tool call cleanly and safely clip large outputs."""
        self._last_tool_evidence_ok = False
        try:
            args = json.loads(raw_args) if raw_args else {}
            if not isinstance(args, dict):
                args = {}
        except Exception as exc:
            return json.dumps({"ok": False, "error": f"invalid tool JSON arguments: {exc}"}), None

        if readonly_mode:
            if allowed_tools is not None and name not in allowed_tools:
                return json.dumps({"ok": False, "error": f"tool {name!r} not in read-only allowlist"}), None
            if name in ("bash", "write_file", "edit_file", "mcp_call"):
                return json.dumps({"ok": False, "error": f"tool {name!r} forbidden in read-only PE review mode"}), None

        if name == "bash":
            raw_cmd = args.get("command")
            if not isinstance(raw_cmd, str) or not raw_cmd.strip():
                return json.dumps({"ok": False, "error": "bash `command` must be a non-empty shell string."}), None
            cmd = raw_cmd
            tmo = self.exec_timeout(args.get("timeout_sec"))
            res = await self.session.exec(cmd, timeout_sec=tmo)
            self.bash_calls_done += 1
            self.last_bash_turn = self.turns
            if (
                not exec_succeeded(res)
                and ("python3 -c" in cmd or "python -c" in cmd)
                and isinstance(res, dict)
            ):
                out_low = exec_output(res).lower()
                if any(tok in out_low for tok in ("syntaxerror", "unterminated", "command not found")):
                    res = dict(res)
                    res["hint"] = (
                        "Multiline python3 -c shell quoting failed. Write a clean .py script using `write_file` "
                        "(e.g. /tmp/gen.py) and execute `python3 /tmp/gen.py` via bash instead."
                    )
            return clip(json.dumps(res), self.tool_char_limit), None

        if name == "read_file":
            path = str(args.get("path") or "").strip()
            offset = safe_bounded_int(args.get("offset"), 1, 1, 10_000_000)
            limit = safe_bounded_int(args.get("limit"), 250, 1, 1000)
            if path.startswith("obs://"):
                stored = self.obs_store.retrieve(path)
                if stored is None:
                    return json.dumps({"ok": False, "error": f"masked observation not found or evicted: {path}"}), None
                obs_lines = stored.splitlines()
                sliced_obs = obs_lines[offset - 1 : offset - 1 + limit]
                self._last_tool_evidence_ok = any(has_substantive_text(ln) for ln in sliced_obs)
                end_obs = offset + len(sliced_obs) - 1 if sliced_obs else offset - 1
                numbered_obs = "\n".join(f"{offset + i}: {ln}" for i, ln in enumerate(sliced_obs))
                return clip(
                    f"[{path}] Showing lines {offset}-{end_obs} of {len(obs_lines)}:\n{numbered_obs}",
                    self.tool_char_limit,
                ), None
            ext = os.path.splitext(path)[1].lower()
            if ext in (".png", ".jpg", ".jpeg", ".gif", ".webp"):
                return json.dumps({"ok": False, "error": "Binary image: use `view_image` instead of `read_file`."}), None
            if ext == ".pdf":
                return json.dumps({"ok": False, "error": "Binary PDF: use `view_pdf` or task-side python/pdftotext."}), None
            if path in (".", "./", "..") or path.endswith("/"):
                self._last_tool_evidence_ok = False
                return await self._list_dir_readonly(path), None
            try:
                raw = await self.session.read_file(path)
                ok_read, formatted, has_ev = extract_readable_file_with_evidence(raw, path, offset=offset, limit=limit)
                self._last_tool_evidence_ok = bool(ok_read and has_ev)
                if not ok_read:
                    return formatted, None
                return clip(formatted, self.tool_char_limit), None
            except Exception as exc:
                msg_low = str(exc).lower()
                if isinstance(exc, IsADirectoryError) or ("is a directory" in msg_low and not isinstance(exc, FileNotFoundError)):
                    self._last_tool_evidence_ok = False
                    return await self._list_dir_readonly(path), None
                self._last_tool_evidence_ok = False
                return json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}), None

        if name == "write_file":
            path = str(args.get("path") or "").strip()
            ext = os.path.splitext(path)[1].lower()
            if ext in (".docx", ".xlsx", ".xlsm", ".pptx", ".pdf", ".zip", ".png", ".jpg", ".jpeg"):
                return json.dumps({
                    "ok": False,
                    "error": (
                        f"Cannot use text write_file on binary Office/PDF/ZIP/image file ({path}) — writing plain "
                        "text creates a corrupt BadZipFile! Generate binary deliverables via bash + python3 "
                        "(e.g., python-docx / openpyxl / reportlab / zipfile)."
                    ),
                }), None
            content = str(args.get("content") or "")
            try:
                n = await self.session.write_file(path, content)
                if ext == ".py":
                    self.last_script_write_turn = self.turns
                return json.dumps({"ok": True, "path": path, "bytes_written": n}), None
            except Exception as exc:
                return json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}), None

        if name == "edit_file":
            path = str(args.get("path") or "").strip()
            ext = os.path.splitext(path)[1].lower()
            if ext in (".docx", ".xlsx", ".xlsm", ".pptx", ".pdf", ".zip", ".png", ".jpg", ".jpeg"):
                return json.dumps({
                    "ok": False,
                    "error": (
                        f"Cannot use text edit_file on binary Office/PDF/ZIP/image file ({path}); regenerate via bash + python3."
                    ),
                }), None
            old_t = str(args.get("old_text") or "")
            new_t = str(args.get("new_text") or "")
            try:
                raw = await self.session.read_file(path)
                txt = raw.decode("utf-8", "replace")
                cnt = txt.count(old_t)
                if cnt == 0:
                    return json.dumps({"ok": False, "error": "old_text not found in file"}), None
                if cnt > 1:
                    return json.dumps({"ok": False, "error": f"old_text matched {cnt} times; include context"}), None
                updated = txt.replace(old_t, new_t, 1)
                n = await self.session.write_file(path, updated)
                if ext == ".py":
                    self.last_script_write_turn = self.turns
                return json.dumps({"ok": True, "path": path, "bytes_written": n}), None
            except Exception as exc:
                return json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}), None

        if name == "view_image":
            if self.vision_runtime_disabled or not self.cfg.enable_vision:
                return json.dumps({"ok": False, "error": "vision disabled or unsupported by current model"}), None
            out_txt, img = await inspect_image_tool(self.session, args, timeout_sec=min(45, self.exec_timeout(45)))
            vpath = os.path.basename(str(args.get("path") or "").strip())
            if vpath and img is not None:
                cnt = self.vision_calls_by_path.get(vpath, 0) + 1
                self.vision_calls_by_path[vpath] = cnt
                if cnt > 4:
                    out_txt += (
                        f"\n[HARNESS NOTE] Inspected '{vpath}' {cnt} times. Record extracted dimensions in "
                        "`manage_facts` now and move to calculations/deliverable creation rather than re-cropping."
                    )
            self._last_tool_evidence_ok = img is not None
            return out_txt, img

        if name == "view_pdf":
            if self.vision_runtime_disabled or not self.cfg.enable_vision:
                return json.dumps({"ok": False, "error": "vision disabled or unsupported by current model"}), None
            pdf_txt, pdf_img = await inspect_pdf_tool(self.session, args, timeout_sec=min(60, self.exec_timeout(60)))
            if pdf_img is not None:
                self._last_tool_evidence_ok = True
            else:
                try:
                    pdf_obj = json.loads(pdf_txt)
                    self._last_tool_evidence_ok = bool(
                        isinstance(pdf_obj, dict)
                        and pdf_obj.get("ok") is True
                        and (has_substantive_text(str(pdf_obj.get("text_excerpt") or "")) or bool(pdf_obj.get("matches")))
                    )
                except Exception:
                    self._last_tool_evidence_ok = False
            return pdf_txt, pdf_img

        if name == "manage_facts":
            if self.ledger is None:
                return json.dumps({"ok": False, "error": "facts ledger disabled"}), None
            if readonly_mode and str(args.get("action") or "").lower() != "list":
                return json.dumps({"ok": False, "error": "read-only PE mode allows manage_facts(action='list') only"}), None
            ledger_out = self.ledger.handle(args)
            try:
                lobj = json.loads(ledger_out)
                facts = (lobj.get("facts") or []) if isinstance(lobj, dict) and lobj.get("ok") is True else []
                self._last_tool_evidence_ok = any(
                    isinstance(f, dict)
                    and (
                        bool(str(f.get("source_file") or "").strip())
                        or str(f.get("evidence_kind") or "asserted") in ("file_observed", "tool_calculated", "verified")
                    )
                    for f in facts
                )
            except Exception:
                self._last_tool_evidence_ok = False
            return ledger_out, None

        if name == "mcp_find":
            raw_q = args.get("query")
            raw_srv = args.get("server")
            q_str = raw_q if isinstance(raw_q, str) else ""
            srv_str = raw_srv if isinstance(raw_srv, str) and raw_srv else None
            return clip(self.mcp.find_tools(q_str, srv_str), self.cfg.tool_result_chars), None

        if name == "mcp_call":
            out = await self.mcp.call_mcp(str(args.get("server") or ""), str(args.get("tool") or ""), args.get("arguments") or {})
            return await self._extract_mcp_output(out)

        if name.startswith("mcp_"):
            out = await self.mcp.call_mcp(name, None, args)
            return await self._extract_mcp_output(out)

        return json.dumps({"ok": False, "error": f"unknown tool: {name}"}), None

    async def _extract_mcp_output(self, raw_json: str) -> tuple[str, PendingImage | None]:
        """Inspect original structured MCP JSON BEFORE clipping; reject errors/images on error conservatively."""
        self._last_mcp_evidence_ok = False
        self._last_tool_evidence_ok = False
        try:
            data = json.loads(raw_json)
        except Exception:
            return clip(raw_json, self.cfg.tool_result_chars), None
        if not isinstance(data, dict):
            return clip(raw_json, self.cfg.tool_result_chars), None
        if data.get("isError") is True or data.get("ok") is False:
            # Never attach images or count evidence from an MCP error response (even before clipping).
            if isinstance(data.get("content"), list):
                cleaned_parts = [
                    {"type": "text", "text": "[MCP image omitted on error]"}
                    if (isinstance(part, dict) and part.get("type") == "image" and part.get("data"))
                    else part
                    for part in data["content"]
                ]
                data["content"] = cleaned_parts
                return clip(json.dumps(data), self.cfg.tool_result_chars), None
            return clip(raw_json, self.cfg.tool_result_chars), None

        content = data.get("content")
        pending: PendingImage | None = None
        has_text = False
        has_img = False
        if isinstance(content, list):
            new_content = []
            for part in content:
                if isinstance(part, dict) and part.get("type") == "image" and part.get("data"):
                    b64_in = str(part["data"])
                    if pending is None and self.cfg.enable_vision and not self.vision_runtime_disabled:
                        try:
                            import base64 as _b64
                            from tools.vision import normalize_image_bytes

                            norm, mime, _, sent_sz = await normalize_image_bytes(_b64.b64decode(b64_in))
                            pending = PendingImage(
                                label=f"[Attached MCP image ({sent_sz[0]}x{sent_sz[1]})]",
                                mime=mime,
                                b64=_b64.b64encode(norm).decode("ascii"),
                                width=sent_sz[0],
                                height=sent_sz[1],
                                raw_bytes=len(norm),
                            )
                            has_img = True
                        except Exception:
                            pass
                    new_content.append({"type": "text", "text": "[MCP image payload extracted]"})
                else:
                    if isinstance(part, dict) and part.get("type") == "text" and has_substantive_text(str(part.get("text") or "")):
                        has_text = True
                    new_content.append(part)
            data["content"] = new_content
            self._last_mcp_evidence_ok = bool(has_text or has_img)
            self._last_tool_evidence_ok = self._last_mcp_evidence_ok
            return clip(json.dumps(data), self.cfg.tool_result_chars), pending

        if isinstance(content, str) and has_substantive_text(content):
            self._last_mcp_evidence_ok = True
        elif data.get("structuredContent"):
            self._last_mcp_evidence_ok = True
        else:
            # Conservative: malformed or missing content wrapper does not count as evidence.
            self._last_mcp_evidence_ok = False
        self._last_tool_evidence_ok = self._last_mcp_evidence_ok
        return clip(raw_json, self.cfg.tool_result_chars), None

    async def _list_dir_readonly(self, path: str) -> str:
        """Return compact JSON directory listing safely (usable in read-only PE audit too)."""
        script = (
            "import json, os, sys\n"
            "p = sys.argv[1]\n"
            "if not os.path.isdir(p):\n"
            "    print(json.dumps({'ok': False, 'error': f'not a directory: {p}'}))\n"
            "    sys.exit(0)\n"
            "entries = []\n"
            "for nm in sorted(os.listdir(p))[:200]:\n"
            "    fp = os.path.join(p, nm)\n"
            "    if os.path.isdir(fp): entries.append(nm + '/')\n"
            "    else:\n"
            "        try: entries.append(f'{nm} ({os.path.getsize(fp)} B)')\n"
            "        except OSError: entries.append(nm)\n"
            "print(json.dumps({'ok': True, 'dir': p, 'count': len(entries), 'entries': entries}))\n"
        )
        res = await self.session.exec(
            f"python3 -c {shlex.quote(script)} {shlex.quote(path or '.')}",
            timeout_sec=min(15, self.exec_timeout(15)),
        )
        if not exec_succeeded(res):
            return json.dumps({"ok": False, "error": (exec_output(res) or f"ls failed: {path}")[:300]})
        return clip(exec_output(res).strip(), self.cfg.tool_result_chars)

    def _append_images_hysteresis(
        self,
        target_msgs: list[dict[str, Any]],
        pending_imgs: list[PendingImage],
        *,
        hysteresis_cap: int | None = None,
    ) -> None:
        """Append attached images and batch-prune within provider image caps while preserving KV prefix cache."""
        content_arr: list[dict[str, Any]] = []
        for im in pending_imgs:
            content_arr.append({"type": "text", "text": im.label})
            content_arr.append({"type": "image_url", "image_url": {"url": f"data:{im.mime};base64,{im.b64}", "detail": "high"}})
        target_msgs.append({"role": "user", "content": content_arr})
        if self.cfg.max_images > 0:
            live_imgs = sum(
                1
                for m in target_msgs
                if isinstance(m.get("content"), list)
                for p in m["content"]
                if isinstance(p, dict) and p.get("type") == "image_url"
            )
            default_cap = 6 if self.cfg.max_images <= 3 else max(6, self.cfg.max_images * 2)
            hard_cap = self.provider_image_cap if self.provider_image_cap is not None else default_cap
            wanted = hysteresis_cap if hysteresis_cap is not None else (self.cfg.max_images * 2)
            limit = min(hard_cap, max(self.cfg.max_images, wanted))
            if live_imgs > limit:
                prune_old_images(target_msgs, max_images=min(self.cfg.max_images, limit))
        else:
            prune_old_images(target_msgs, max_images=0)

    async def _run_layer2_pe_review(
        self,
        task_instruction: str,
        changed_paths: list[str],
        worker_summary: str,
        *,
        prior_issues: list[str] | None = None,
    ) -> tuple[bool, list[str]]:
        """Execute bounded, fresh-context, read-only Layer 2 PE Audit."""
        ledger_dump = self.ledger.render_compact(max_chars=3500) if self.ledger else "(none)"
        max_idx_chars = 10_000 if self.compact_at_tokens >= 60_000 else 4_000
        manifest_excerpt = (
            self.manifest_text[:max_idx_chars] + "\n...[truncated]"
            if len(self.manifest_text) > max_idx_chars
            else (self.manifest_text or "(none)")
        )
        prior_block = ""
        turn_cap = self.cfg.pe_max_turns
        if prior_issues:
            turn_cap = min(self.cfg.pe_max_turns, 5)
            prior_block = (
                "## Prior PE Audit Defects (Verify EVERY item is fixed cleanly without regression)\n"
                + "\n".join(f"- {it}" for it in prior_issues[:15])
                + "\n\n"
            )
        mcp_note = self.mcp.prompt_summary(900)
        mcp_block = f"## Connected MCP Apps (Verify requested live app updates via read-only tools)\n{mcp_note}\n\n" if mcp_note else ""
        brief = (
            f"## Original Engineering Task\n{task_instruction}\n\n"
            f"## Workspace Index (Verify key source PDFs/specs were not skipped)\n{manifest_excerpt}\n\n"
            f"{mcp_block}"
            f"## Newly Created / Modified Files\n{json.dumps(changed_paths, indent=2)}\n\n"
            f"{prior_block}"
            f"{ledger_dump}\n\n"
            f"## Worker Claimed Final Summary\n{worker_summary}\n\n"
            "Spot-check source inputs vs actual deliverables on disk (`read_file` works on directories too), "
            "and return `PASS` or `FAIL:` with concrete actionable fixes."
        )
        pe_msgs: list[dict[str, Any]] = [
            {"role": "system", "content": PE_SYSTEM_PROMPT},
            {"role": "user", "content": brief},
        ]
        pe_tool_schemas = self.pe_tools()
        allowed_pe_names = {str((t.get("function") or {}).get("name") or "") for t in pe_tool_schemas}
        pe_read_calls = 0
        self._last_pe_skipped = False
        self._last_pe_skip_reason = ""
        self._last_pe_inconclusive = False

        def _has_real_line_content(text_block: str) -> bool:
            m_hdr = re.match(
                r"^(?:\[[^\]]+\]\s*)?Showing lines\s+(\d+)-(\d+)\s+of\s+(\d+):\s*(.*)$",
                text_block.strip(),
                flags=re.DOTALL,
            )
            if not m_hdr:
                return has_substantive_text(text_block)
            s_ln, e_ln, tot = int(m_hdr.group(1)), int(m_hdr.group(2)), int(m_hdr.group(3))
            if tot <= 0 or e_ln < s_ln or s_ln > tot:
                return False
            body = m_hdr.group(4)
            for raw_ln in body.splitlines():
                stripped_ln = re.sub(r"^\d+:\s?", "", raw_ln)
                if has_substantive_text(stripped_ln):
                    return True
            return False

        def _is_meaningful_pe_evidence(fn_name: str, txt: str, img: PendingImage | None, mcp_ok: bool | None = None) -> bool:
            if fn_name.startswith("mcp_") or fn_name == "mcp_call":
                # Prefer pre-clipping structured MCP evaluation when dispatched through run_tool.
                if mcp_ok is not None:
                    return bool(mcp_ok)
                if not txt or not txt.strip():
                    return False
                try:
                    obj = json.loads(txt.strip())
                except Exception:
                    return False
                if not isinstance(obj, dict) or obj.get("isError") is True or obj.get("ok") is False:
                    return False
                parts = obj.get("content")
                if isinstance(parts, list):
                    return any(
                        isinstance(p, dict)
                        and (
                            (p.get("type") == "text" and str(p.get("text") or "").strip())
                            or (p.get("type") == "image" and img is not None)
                        )
                        for p in parts
                    )
                if isinstance(parts, str):
                    return bool(parts.strip())
                return bool(obj.get("structuredContent"))
            if img is not None:
                return True
            if not txt or not txt.strip():
                return False
            stripped = txt.strip()
            if fn_name == "manage_facts":
                try:
                    obj = json.loads(stripped)
                    if not isinstance(obj, dict) or obj.get("ok") is not True:
                        return False
                    facts = obj.get("facts") or []
                    if not facts:
                        return False
                    # Asserted-only ledger facts without source file or tool verification do not certify review.
                    return any(
                        isinstance(f, dict)
                        and (
                            bool(str(f.get("source_file") or "").strip())
                            or str(f.get("evidence_kind") or "asserted") in ("file_observed", "tool_calculated", "verified")
                        )
                        for f in facts
                    )
                except Exception:
                    return False
            try:
                obj = json.loads(stripped)
                if isinstance(obj, dict):
                    if obj.get("ok") is False or obj.get("isError") is True:
                        return False
                    if fn_name == "read_file" and "dir" in obj and isinstance(obj.get("entries"), list):
                        return False
            except Exception:
                if fn_name == "read_file" and re.match(r'^\{\s*"ok"\s*:\s*true\s*,\s*"dir"\s*:', stripped):
                    return False
            if fn_name == "read_file":
                return _has_real_line_content(stripped)
            return True

        for pe_turn in range(turn_cap):
            usable = self.usable_time_left()
            if usable is not None and usable <= 30.0:
                self._last_pe_skipped = True
                self._last_pe_skip_reason = "time_budget"
                return True, []
            if self.cum_total_tokens >= self.max_total_tokens:
                self._last_pe_skipped = True
                self._last_pe_skip_reason = "token_budget"
                return True, []
            try:
                reply = await self.complete(pe_msgs, pe_tool_schemas, role_label="pe", update_final=False)
            except _TokenBudgetReached:
                self._last_pe_skipped = True
                self._last_pe_skip_reason = "token_budget"
                return True, []
            self.turns += 1
            await emit_telem(
                self.session,
                "turn",
                idx=self.turns,
                role="pe",
                prompt_tok=reply.input_tokens,
                comp_tok=reply.output_tokens,
                cached_tok=reply.cache_read_tokens,
                tools=",".join((t.get("function") or {}).get("name", "") for t in reply.tool_calls) or "none",
            )
            if reply.finish_reason == "length":
                # Discard truncated assistant turn (never append unanswered tool_calls or parse cut-off PASS).
                pe_msgs.append({
                    "role": "user",
                    "content": (
                        "Previous reviewer output hit the token length ceiling and was discarded. "
                        "Reissue a concise inspection call or your final `PASS`/`FAIL:` verdict."
                    ),
                })
                continue
            pe_msgs.append(reply.to_assistant_message())
            if not reply.tool_calls:
                verdict_cls, verdict_issues = classify_pe_verdict(reply.content)
                verdict_pass = verdict_cls == "PASS"
                usable_now = self.usable_time_left()
                if verdict_pass and pe_read_calls == 0:
                    if (
                        pe_turn < turn_cap - 1
                        and turn_cap >= 3
                        and (usable_now is None or usable_now > 45.0)
                    ):
                        pe_msgs.append({
                            "role": "user",
                            "content": (
                                "VERDICT REJECTED (NO INSPECTION PERFORMED): You output PASS without "
                                "completing meaningful evidence inspection (`read_file` on file contents, `view_pdf`, `view_image`, non-error MCP query, or sourced ledger fact). "
                                "Inspect at least one deliverable/source file on disk before issuing a PASS verdict."
                            ),
                        })
                        continue
                    self._last_pe_skipped = True
                    self._last_pe_skip_reason = "no_evidence"
                    return True, []
                if verdict_cls == "INCONCLUSIVE":
                    self._last_pe_skipped = True
                    self._last_pe_inconclusive = True
                    self._last_pe_skip_reason = "inconclusive"
                    return True, verdict_issues
                return verdict_pass, verdict_issues

            pending_imgs: list[PendingImage] = []
            for tc in reply.tool_calls:
                fn = tc.get("function") or {}
                fn_name = str(fn.get("name", ""))
                self._last_mcp_evidence_ok = None
                self._last_tool_evidence_ok = None
                out_txt, img = await self.run_tool(
                    fn_name,
                    fn.get("arguments", ""),
                    readonly_mode=True,
                    allowed_tools=allowed_pe_names,
                )
                ev_ok = (
                    bool(self._last_tool_evidence_ok)
                    if self._last_tool_evidence_ok is not None
                    else _is_meaningful_pe_evidence(fn_name, out_txt, img, mcp_ok=self._last_mcp_evidence_ok)
                )
                if (
                    fn_name in allowed_pe_names
                    and (fn_name in ("read_file", "view_pdf", "view_image", "manage_facts") or fn_name.startswith("mcp_"))
                    and ev_ok
                ):
                    pe_read_calls += 1
                pe_msgs.append({"role": "tool", "tool_call_id": tc.get("id", ""), "content": out_txt})
                if img is not None:
                    pending_imgs.append(img)
            if pending_imgs:
                self._append_images_hysteresis(
                    pe_msgs,
                    pending_imgs,
                    hysteresis_cap=min(6, max(4, self.cfg.max_images * 2)),
                )

        # Force an explicit text-only verdict if tool budget exhausted mid-tool-loop.
        usable = self.usable_time_left()
        if (usable is None or usable > 30.0) and self.cum_total_tokens < self.max_total_tokens:
            pe_msgs.append({
                "role": "user",
                "content": (
                    "Audit tool budget reached. Based strictly on the evidence already inspected, "
                    "output your final verdict NOW starting with `PASS` or `FAIL:` followed by "
                    "concrete actionable issues."
                ),
            })
            try:
                final_reply = await self.complete(pe_msgs, tools=None, role_label="pe", update_final=False)
            except _TokenBudgetReached:
                self._last_pe_skipped = True
                self._last_pe_skip_reason = "token_budget"
                return True, []
            self.turns += 1
            await emit_telem(
                self.session,
                "turn",
                idx=self.turns,
                role="pe",
                prompt_tok=final_reply.input_tokens,
                comp_tok=final_reply.output_tokens,
                cached_tok=final_reply.cache_read_tokens,
                tools="none",
            )
            if final_reply.finish_reason == "length":
                self._last_pe_skipped = True
                self._last_pe_skip_reason = "length_cutoff"
                return True, []
            final_cls, final_issues = classify_pe_verdict(final_reply.content)
            if final_cls == "PASS" and pe_read_calls == 0:
                self._last_pe_skipped = True
                self._last_pe_skip_reason = "no_evidence"
                return True, []
            if final_cls == "INCONCLUSIVE":
                self._last_pe_skipped = True
                self._last_pe_inconclusive = True
                self._last_pe_skip_reason = "inconclusive"
                return True, final_issues
            return (final_cls == "PASS"), final_issues

        self._last_pe_skipped = True
        if self.cum_total_tokens >= self.max_total_tokens:
            self._last_pe_skip_reason = "token_budget"
        elif usable is not None and usable <= 30.0:
            self._last_pe_skip_reason = "time_budget"
        else:
            self._last_pe_skip_reason = "time_or_token_budget"
        return True, []

    async def solve(self) -> str:
        """Execute full engineering solve lifecycle inside task session."""
        mcp_count = await self.mcp.connect_all()
        await emit_telem(
            self.session,
            "start",
            model=self.cfg.model or "unset",
            flags=self.cfg.flags_slug(),
            mcp_count=mcp_count,
        )

        # Pillar 4: Stage task-side eng_helpers.py
        if self.cfg.enable_sandbox:
            try:
                staged = await stage_eng_helpers(self.session)
                if not staged:
                    await self.session.log("eng_helpers stage returned False")
            except (taskbridge.Cancelled, asyncio.CancelledError):
                raise
            except Exception as exc:
                await self.session.log(f"eng_helpers stage warning: {exc}")

        # Pillar 1: Stdlib manifest pre-indexer (also builds baseline snapshot for L1 diff)
        manifest_text = ""
        if self.cfg.enable_manifest:
            mtmo = self.exec_timeout(90)
            manifest_text, self.baseline_snapshot, mstats = await build_workspace_manifest(self.session, timeout_sec=mtmo)
            self.manifest_text = manifest_text
            if mstats.get("ok"):
                await emit_telem(
                    self.session,
                    "manifest",
                    files=mstats["files"],
                    pdfs=mstats["pdfs"],
                    xlsx=mstats["xlsx"],
                    cad=mstats["cad"],
                    warnings=mstats["warnings"],
                    ms=mstats["ms"],
                )
            else:
                await emit_telem(self.session, "manifest", ok="false", err=mstats.get("error", "failed"))

        sys_text = SYSTEM_PROMPT + (SANDBOX_PROMPT_NOTE if self.cfg.enable_sandbox else "")
        if not self.cfg.enable_vision or self.vision_runtime_disabled:
            sys_text += (
                "\nNote: Vision image tools are disabled for this model/session; inspect PDFs with "
                "`pdftotext`/`pypdf` via `bash` and never invoke `view_image` or `view_pdf`."
            )
        wd = getattr(self.session, "workdir", "") or ""
        user_text = self.session.instruction
        if wd:
            user_text = (
                f"{user_text}\n\n[WORKDIR CONTRACT] Authoritative task workdir: `{wd}`. "
                f"Create `output/` and deliverables inside `{wd}` (unless an explicit absolute path in `{wd}` is stated; "
                "never write to parent `/app/output/`)."
            )
        if manifest_text:
            user_text = f"{user_text}\n\n{manifest_text}"
        mcp_intro = self.mcp.prompt_summary(1800)
        if mcp_intro:
            user_text = f"{user_text}\n\n{mcp_intro}"

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": sys_text},
            {"role": "user", "content": user_text},
        ]

        l1_retries = 0
        pe_reviews_done = 0
        last_pe_issues: list[str] = []
        backed_up = False
        length_cutoffs = 0
        last_tool_sig: tuple[tuple[str, str], ...] | None = None
        same_tool_streak = 0
        end_reason = "completed"
        last_summary = "No verified output generated yet."

        restored_once = False

        async def _restore_if_reachable(timeout_s: int) -> None:
            nonlocal restored_once
            if not backed_up or restored_once:
                return
            cancelled_ev = getattr(self.session, "cancelled", None)
            if cancelled_ev is not None and cancelled_ev.is_set():
                return
            restored_once = True
            try:
                restored = await asyncio.wait_for(
                    restore_zero_byte_deliverables(self.session, timeout_sec=timeout_s),
                    timeout=float(timeout_s + 2),
                )
                if restored:
                    await self.session.log(f"Restored pre-repair deliverables: {restored}")
            except (taskbridge.Cancelled, asyncio.CancelledError, Exception):
                pass

        try:
            while True:
                usable = self.usable_time_left()
                if usable is not None and usable <= 1.0:
                    end_reason = "deadline"
                    break
                if self.turns >= self.cfg.max_worker_turns:
                    end_reason = "max_turns"
                    break

                turn_warn_at = max(1, int(self.cfg.max_worker_turns * 0.75))
                if not self.turn_wrapup_warned and self.cfg.max_worker_turns >= 3 and self.turns >= turn_warn_at:
                    self.turn_wrapup_warned = True
                    rem_turns = max(1, self.cfg.max_worker_turns - self.turns)
                    messages.append({
                        "role": "user",
                        "content": (
                            f"[TURN BUDGET WARNING] Turn {self.turns}/{self.cfg.max_worker_turns} reached "
                            f"({rem_turns} turn(s) remaining). Stop broad exploration immediately: pivot to "
                            "writing/saving EVERY required deliverable file on disk in the exact requested format, "
                            "verify all outputs, and finish cleanly so Layer 1 + PE audit can run."
                        ),
                    })
                turn_final_at = max(1, int(self.cfg.max_worker_turns * 0.94))
                if not self.turn_final_warned and self.cfg.max_worker_turns >= 20 and self.turns >= turn_final_at:
                    self.turn_final_warned = True
                    rem_turns = max(1, self.cfg.max_worker_turns - self.turns)
                    messages.append({
                        "role": "user",
                        "content": (
                            f"[FINAL TURN ALERT] Only {rem_turns} turn(s) remain before hard termination at "
                            f"{self.cfg.max_worker_turns}! Stop refining scripts/narratives now, ensure all "
                            "required deliverables (including submission.zip/IFC/DOCX/XLSX) are saved to disk, "
                            "and immediately output your final summary without tool calls so grading succeeds."
                        ),
                    })

                wrap_warn_sec = (
                    min(900.0, max(120.0, self.total_budget_sec * 0.10))
                    if self.total_budget_sec is not None
                    else 120.0
                )
                if (
                    not self.wrapup_warned
                    and usable is not None
                    and self.total_budget_sec is not None
                    and self.total_budget_sec >= 300
                    and usable <= wrap_warn_sec
                ):
                    self.wrapup_warned = True
                    messages.append({
                        "role": "user",
                        "content": (
                            f"[TIME BUDGET WARNING] Only ~{int(usable)}s remain before wrap-up margin. "
                            "Finalize, write/package all required deliverable files to disk immediately, "
                            "run quick sanity checks, and conclude."
                        ),
                    })

                if self.cum_total_tokens >= self.max_total_tokens:
                    end_reason = "token_budget"
                    break
                if not self.tok_budget_warned and self.cum_total_tokens >= int(self.max_total_tokens * 0.85):
                    self.tok_budget_warned = True
                    messages.append({
                        "role": "user",
                        "content": (
                            f"[TOKEN BUDGET WARNING] Combined usage reached {self.cum_total_tokens / 1e6:.1f}M "
                            f"of the {self.max_total_tokens / 1e6:.0f}M soft ceiling (hard Stage 2 cap is 100M). "
                            "Stop broad exploration now, save/package all required deliverables to disk, run "
                            "quick verification checks, and conclude."
                        ),
                    })

                next_milestone = 100 if self.milestone_stage == 0 else (180 if self.milestone_stage == 1 else 10**9)
                if self.turns >= next_milestone and self.cfg.enable_pe_mode != "0":
                    self.milestone_stage += 1
                    try:
                        snap_now = await collect_snapshot(self.session, timeout_sec=min(12, self.exec_timeout(12)))
                        changed_now = list(snap_now.get("changed") or []) if isinstance(snap_now, dict) and snap_now.get("diff_mode") else []
                        has_out = any(
                            ("/output/" in p.replace("\\", "/") or p.endswith((".zip", ".xlsx", ".xlsm", ".docx", ".pdf", ".ifc", ".dxf", ".pptx")))
                            for p in changed_now
                        )
                        if snap_now.get("diff_mode") and not has_out:
                            urgency = "URGENT " if self.milestone_stage >= 2 else ""
                            messages.append({
                                "role": "user",
                                "content": (
                                    f"[{urgency}MILESTONE CHECK - Turn {self.turns}] No final deliverables found yet in "
                                    "`output/` (`.zip`/`.xlsx`/`.docx`/`.pdf`/`.ifc`/`.dxf`). Write/package an initial "
                                    "complete deliverable on disk now and verify it iteratively before exhausting budget."
                                ),
                            })
                    except Exception:
                        pass

                if self.cfg.enable_obs_mask and self.last_real_tokens > 0:
                    est_tok = self.current_context_tokens(messages)
                    if est_tok >= self.next_mask_est:
                        mres = mask_observations_batch(
                            messages,
                            self.obs_store,
                            keep_recent_results=self.cfg.keep_recent_results,
                        )
                        if mres["masked"] > 0:
                            post_est = max(0, est_tok - int(mres.get("freed_est_tok", 0)))
                            self.last_real_tokens = 0
                            self.last_real_msg_idx = 0
                            self.next_mask_est = max(self.mask_at_tokens, post_est + 10_000)
                            await emit_telem(self.session, "obs_mask", **mres)
                        else:
                            self.next_mask_est = est_tok + 12_000

                await self.compact(messages, force=False)
                tools = self.worker_tools()

                prev_final = self.session.final_message
                try:
                    reply = await self.complete(messages, tools, role_label="worker", update_final=True)
                except _TokenBudgetReached:
                    end_reason = "token_budget"
                    break
                except TimeoutError:
                    end_reason = "deadline"
                    break

                self.turns += 1
                await emit_telem(
                    self.session,
                    "turn",
                    idx=self.turns,
                    role="worker",
                    prompt_tok=reply.input_tokens,
                    comp_tok=reply.output_tokens,
                    cached_tok=reply.cache_read_tokens,
                    tools=",".join((t.get("function") or {}).get("name", "") for t in reply.tool_calls) or "none",
                )
                if reply.finish_reason == "length":
                    # Restore pre-stream summary & discard incomplete assistant turn so next request has valid history.
                    self.session.final_message = prev_final
                    length_cutoffs += 1
                    if length_cutoffs >= 2 and self.effort_override in ("DEFAULT", "high", "max"):
                        self.effort_override = "medium"
                    if reply.tool_calls:
                        await self.session.log("Discarded truncated tool_calls batch (finish_reason=length)")
                        retry_note = (
                            "Previous tool call batch hit the token length ceiling and was discarded without executing. "
                            "Keep reasoning brief and emit complete, smaller tool calls (or write code to a file) before finishing."
                        )
                    else:
                        retry_note = "Previous output hit the token length ceiling and was discarded; keep reasoning brief and call tools or finalize concisely."
                    messages.append({"role": "user", "content": retry_note})
                    continue
                length_cutoffs = 0

                if reply.input_tokens > 0:
                    self.last_real_tokens = reply.input_tokens + reply.output_tokens
                    self.last_real_msg_idx = len(messages) + 1
                messages.append(reply.to_assistant_message())
                if reply.content and reply.content.strip():
                    last_summary = reply.content.strip()
                    self.session.final_message = last_summary[-4000:]

                if reply.tool_calls:
                    cur_sig = tuple(
                        (
                            str((tc.get("function") or {}).get("name") or ""),
                            str((tc.get("function") or {}).get("arguments") or "").strip(),
                        )
                        for tc in reply.tool_calls
                    )
                    if cur_sig == last_tool_sig:
                        same_tool_streak += 1
                    else:
                        last_tool_sig = cur_sig
                        same_tool_streak = 1
                    pending_imgs: list[PendingImage] = []
                    for tc in reply.tool_calls:
                        fn = tc.get("function") or {}
                        out_txt, img = await self.run_tool(fn.get("name", ""), fn.get("arguments", ""), readonly_mode=False)
                        messages.append({"role": "tool", "tool_call_id": tc.get("id", ""), "content": out_txt})
                        if img is not None:
                            pending_imgs.append(img)
                    if pending_imgs:
                        self._append_images_hysteresis(messages, pending_imgs)
                    if same_tool_streak == 3:
                        messages.append({
                            "role": "user",
                            "content": (
                                "[LOOP BREAKER] You called the exact same tool and arguments 3 times in a row. "
                                "Stop repeating identical commands; use targeted Python scripts (`grep`/page slices) "
                                "on data already collected or generate your deliverables NOW."
                            ),
                        })
                    elif same_tool_streak == 5:
                        messages.append({
                            "role": "user",
                            "content": (
                                "[CRITICAL LOOP WARNING] 5 identical tool calls detected; repeating again will abort. "
                                "Switch approach immediately: inspect what deliverables exist inside your task workdir, "
                                "write/fix remaining outputs cleanly, or finish with no tool calls so Layer 1 verification runs."
                            ),
                        })
                    elif same_tool_streak >= 8:
                        end_reason = "loop_break"
                        break
                    continue
                last_tool_sig = None
                same_tool_streak = 0

                # Model ended turn without tool calls. Guard empty reply.
                if not (reply.content or "").strip():
                    messages.append({"role": "user", "content": "Continue completing the task and verify all deliverables."})
                    continue

                # Pillar 5 Closing Gate (L1 + optional L2)
                if self.cfg.enable_pe_mode == "0":
                    end_reason = "completed"
                    break

                usable = self.usable_time_left()
                if usable is not None and usable <= 25.0:
                    end_reason = "deadline"
                    break

                # Layer 1 deterministic audit
                l1_tmo = max(5, min(30, int(usable) - 2)) if usable is not None else 30
                l1_ok, l1_issues, changed_paths = await run_layer1_audit(
                    self.session,
                    self.baseline_snapshot,
                    self.ledger,
                    timeout_sec=l1_tmo,
                    require_deliverables=_instruction_expects_files(self.session.instruction),
                    expected_zip_members=_extract_expected_zip_members(self.session.instruction),
                    workdir=wd,
                    require_ifc4=_instruction_requires_ifc4(self.session.instruction),
                )
                out_scripts = [
                    p for p in changed_paths
                    if p.endswith(".py") and ("/output/" in p.replace("\\", "/") or "/submission/" in p.replace("\\", "/"))
                ]
                if out_scripts and (self.bash_calls_done == 0 or self.last_script_write_turn > self.last_bash_turn):
                    l1_ok = False
                    l1_issues.append(
                        f"Executable deliverable script ({out_scripts[0]}) modified without subsequent bash verification: "
                        "run it via bash to confirm exit_code=0 and audit generated artifacts (e.g. eh.audit_ifc_summary) first."
                    )
                await emit_telem(self.session, "gate_l1", **{"pass": l1_ok, "issues": len(l1_issues)})
                if not l1_ok:
                    await self.session.log("[gate_l1] " + " | ".join(str(x)[:160] for x in l1_issues[:8]))
                    real_issues = [it for it in l1_issues if not str(it).startswith("[L1_UNCHECKED]")]
                    if real_issues:
                        if l1_retries < self.cfg.max_l1_retries:
                            l1_retries += 1
                            messages.append({
                                "role": "user",
                                "content": (
                                    "Layer 1 verification detected issues in your deliverables/constraints:\n"
                                    + "\n".join(f"- {it}" for it in l1_issues)
                                    + "\nExecute real bash/write_file/edit_file tool calls now to fix every issue and "
                                    "finalize deliverables—do not stop with prose describing planned commands."
                                ),
                            })
                            continue
                        end_reason = "l1_max_retries"
                        break
                    await self.session.log("[gate_l1] checker unavailable (unchecked); proceeding without ordering file rewrites")

                # Layer 2 fresh-context read-only PE audit (strictly bounded by budget & max reviews)
                if (
                    self.cfg.enable_pe_mode == "1"
                    and pe_reviews_done < self.cfg.max_pe_reviews
                    and self.cum_total_tokens < self.max_total_tokens
                ):
                    rem = self.session.time_left()
                    if rem is None or rem > self.cfg.pe_cutoff_sec:
                        pe_reviews_done += 1
                        copied = await backup_deliverables(self.session, changed_paths, timeout_sec=min(20, l1_tmo))
                        if copied:
                            backed_up = True
                        pe_ok, pe_issues = await self._run_layer2_pe_review(
                            self.session.instruction,
                            changed_paths,
                            last_summary,
                            prior_issues=last_pe_issues or None,
                        )
                        pe_verdict_lbl = (
                            "INCONCLUSIVE"
                            if getattr(self, "_last_pe_inconclusive", False)
                            else ("SKIPPED" if self._last_pe_skipped else ("PASS" if pe_ok else "FAIL"))
                        )
                        await emit_telem(self.session, "gate_l2", round=pe_reviews_done, verdict=pe_verdict_lbl)
                        if self._last_pe_skipped:
                            skip_rsn = getattr(self, "_last_pe_skip_reason", "") or "time_or_token_budget"
                            await self.session.log(f"[gate_l2] {pe_verdict_lbl.lower()} reason={skip_rsn}")
                            if self.cum_total_tokens >= self.max_total_tokens:
                                end_reason = "token_budget"
                                break
                        elif not pe_ok:
                            last_pe_issues = list(pe_issues)
                            await self.session.log("[gate_l2] " + " | ".join(str(x)[:160] for x in pe_issues[:6]))
                            messages.append({
                                "role": "user",
                                "content": (
                                    "Independent PE Audit identified discrepancies to resolve:\n"
                                    + "\n".join(f"- {it}" for it in pe_issues)
                                    + "\nApply the smallest targeted correction for each discrepancy above "
                                    "(verify exact values, mechanisms, and absent-record disclosures in Python). "
                                    "Preserve already-verified passing deliverables — do NOT regenerate valid outputs wholesale."
                                ),
                            })
                            continue

                end_reason = "completed"
                break
        except (taskbridge.Cancelled, asyncio.CancelledError):
            await _restore_if_reachable(5)
            raise
        except Exception:
            await _restore_if_reachable(10)
            wall = round(time.monotonic() - self.t_start, 2)
            await emit_telem(self.session, "end", reason="error", total_turns=self.turns, wall_sec=wall)
            raise

        # Restore backup if a deadline interrupted mid-repair leaving a 0-byte deliverable.
        await _restore_if_reachable(15)

        wall = round(time.monotonic() - self.t_start, 2)
        await emit_telem(self.session, "end", reason=end_reason, total_turns=self.turns, wall_sec=wall)
        return self.session.final_message or last_summary


async def run_session(session: taskbridge.Session) -> str:
    """Entry coroutine invoked by serve.py / taskbridge.run(solve)."""
    cfg = HarnessConfig.from_env()
    agent = EngineeringAgent(session, cfg)
    try:
        return await agent.solve()
    finally:
        await agent.close()
