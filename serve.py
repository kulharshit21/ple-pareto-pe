"""Minimal WebSocket server entrypoint for PLE Stage 1/2 submission."""

from __future__ import annotations

import os
import sys

# Ensure serve container never tries writing __pycache__ onto read-only /opt/harness.
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
sys.dont_write_bytecode = True

import taskbridge  # noqa: E402
from harness import run_session  # noqa: E402


async def solve(session: taskbridge.Session) -> str:
    """Handle one task session via EngineeringAgent while taskbridge owns cancel/done."""
    return await run_session(session)


if __name__ == "__main__":
    taskbridge.run(solve)
