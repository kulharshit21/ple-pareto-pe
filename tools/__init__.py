"""Modular PLE harness domain helpers and gates."""

from __future__ import annotations

import json
import math
from typing import Any


def safe_bounded_int(val: Any, default: int, lo: int, hi: int) -> int:
    """Parse a finite integer bounded to [lo, hi], rejecting bools, NaN/Inf, overflow, and junk."""
    if val is None or isinstance(val, bool) or val == "":
        return default
    if not isinstance(val, (int, float, str)):
        return default
    try:
        num = float(val)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(num):
        return default
    try:
        iv = int(num)
    except (TypeError, ValueError, OverflowError):
        return default
    return max(lo, min(hi, iv))


def exec_succeeded(res: dict[str, Any]) -> bool:
    """Return True when a taskbridge `Session.exec` result succeeded with exit code 0."""
    # Real taskbridge.Session.exec returns {'exit_code', 'output', 'truncated', 'timed_out'}
    # without an 'ok' key (TaskError is raised on protocol errors), so default ok=True.
    if not bool(res.get("ok", True)) or bool(res.get("timed_out", False)):
        return False
    exit_code = res.get("exit_code", 1)
    return exit_code is not None and int(exit_code) == 0


def exec_output(res: dict[str, Any]) -> str:
    """Extract output text from real taskbridge (`output`) or mock (`stdout`/`stderr`) dicts."""
    if "output" in res and res["output"] is not None:
        text = str(res["output"])
        return text if text or not res.get("error") else str(res["error"])
    stdout = str(res.get("stdout") or "")
    stderr = str(res.get("stderr") or "")
    if stdout and stderr:
        return f"{stdout}\n{stderr}"
    return stdout or stderr or str(res.get("error") or "")


def parse_last_json(text: str, expected_type: type[dict] | type[list] = dict) -> Any:
    """Scan lines in reverse and return the last valid JSON object/array, ignoring trailing stderr warnings."""
    prefix = "{" if expected_type is dict else "["
    for raw_line in reversed(text.splitlines()):
        ln = raw_line.strip()
        if not ln.startswith(prefix):
            continue
        try:
            parsed = json.loads(ln)
            if isinstance(parsed, expected_type):
                return parsed
        except Exception:
            continue
    stripped = text.strip()
    if stripped:
        parsed = json.loads(stripped)
        if isinstance(parsed, expected_type):
            return parsed
    raise ValueError(f"No valid JSON {expected_type.__name__} found in output")

