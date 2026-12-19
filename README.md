# `my-ple-harness`

Verification-first agent harness for **Google – Agent Harness on Physical-Engineering's Last Exam (PLE)** (`submission.yaml` default: `google-cloud/gemini-4-neon`). Runs a lightweight asyncio WebSocket serve loop over `taskbridge` against an offline engineering task container.

## Architecture & Layout
- `submission.yaml`: Container build (`uv venv --python 3.12 /opt/harness/venv`), entrypoint, declared `google-cloud/<id>` model, and ablatable `PLE_ENABLE_*` feature flags (`MANIFEST`, `LEDGER`, `OBS_MASK`, `VISION`, `SANDBOX`, `PE_GATE`, `CACHE`).
- `serve.py`: Lightweight process entrypoint binding `0.0.0.0:$PORT` in `< 2s` (defers Pillow imports; sets `PYTHONDONTWRITEBYTECODE=1`).
- `harness.py`: Exports `run_session(session)` and `EngineeringAgent`:
  - Multi-provider Chat Completions / Responses streaming adapter with `call_id`-keyed SSE tool accumulation (Gemini 3/4 `index=None` safe) and `extra_content` / signed `thinking_blocks` preservation.
  - Reactive `remedy()` across HTTP `400`/`404`/`422`, streamed `APIError (status=None)`, per-prompt image caps (`At most N image(s)` without disabling vision), and persistent `503` content-safety outages (text-mode fallback).
  - Hard `<= 6` image-cap hysteresis (`2x`), `ObservationStore` batched masking (`>= 8k` chars + 3-turn debug shield), calibrated `last_real_tokens + delta` compaction, `3/5/8` loop breaker, and `0.75`/`0.94` turn-budget nudges.
- `taskbridge.py`: Verbatim evaluator WebSocket protocol bridge (`Session`, `MCPClient`, `Cancelled` / `done` owner).
- `tools/`: Domain modules (`manifest.py`, `ledger.py`, `vision.py`, `sandbox.py`, `pe_gate.py`). See [tools/README.md](tools/README.md).
- `tests/`: Offline unit & mock WebSocket/SSE integration suite (`17` tests). See [tests/README.md](tests/README.md).

## Running Tests & Kit Checks
```bash
python -m unittest discover -s tests -v
# From a cloned google-research/ple directory:
uv run python -m kit validate ../my-ple-harness
uv run python -m kit check ../my-ple-harness --cancel-test
```

## Key Invariants
- Heavy PDF/CAD/IFC/workbook parsing runs inside the **offline task container**, keeping the packed serve bundle at **`122 MiB`** (`< 2 GiB` cap), RSS `~53–65 MiB` (`< 4 GiB` RAM), and bypassing `Session.read_file`'s 10 MB transfer limit.
- Every LLM call uses `os.environ["MODEL_NAME"]` and emits `session.usage(...)` plus dual `[TELEM]` logs (`session.log` + `stderr`).
- Serve dependencies remain strictly minimal (`requirements.txt`: `openai`, `websockets`, `pillow`, `certifi`).
- `artifacts/` must only be populated by `eval/run.py` running the exact `model_api` declared in `submission.yaml`.
