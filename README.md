# `my-ple-harness`

## Context & Scope
Autonomous Physical-Engineering agent harness targeting **Google – Agent Harness on Physical-Engineering's Last Exam (PLE)** (`submission.yaml` default: `google-cloud/gemini-4-neon`). Runs a thin asyncio WebSocket serve loop over `taskbridge` against an isolated engineering task container.

## Contracts & Entrypoints
- `submission.yaml`: Container build (`uv venv --python 3.12 /opt/harness/venv`), entrypoint command, target `google-cloud/<id>` model, and ablation feature flags (`PLE_ENABLE_*`).
- `serve.py`: Lightweight process entrypoint binding `0.0.0.0:$PORT` cleanly under `< 2s` (defers Pillow imports; sets `PYTHONDONTWRITEBYTECODE=1`).
- `harness.py`: Exports `run_session(session)` and `EngineeringAgent` (multi-provider Chat Completions / Responses streaming adapter, `400` `remedy()`, MCP tool catalog discovery, boundary-safe compaction, and PE closing gate loop).
- `taskbridge.py`: Verbatim evaluator WebSocket protocol bridge (`Session`, `MCPClient`, `Cancelled` / `done` owner).
- `tools/`: Domain modules (`manifest.py`, `ledger.py`, `vision.py`, `sandbox.py`, `pe_gate.py`).
- `tests/`: Offline unit & live mock WebSocket/SSE integration suite (`python -m unittest discover -s tests -v`).

## Invariants
- Heavy PDF/CAD/workbook parsing runs inside the **task container**, keeping serve RAM `< 3.2 GiB` and avoiding `Session.read_file`'s 10 MB limit.
- Every LLM call uses `os.environ["MODEL_NAME"]` and reports `session.usage(...)` plus dual `[TELEM]` logs (`session.log` + `stderr`).
- Serve container dependencies remain strictly minimal (`requirements.txt`: `openai`, `websockets`, `pillow`).
