# my-ple-harness

Agent harness for Google's Physical-Engineering's Last Exam (PLE). The serve container stays thin (`openai`, `websockets`, `pillow`, `certifi`, 122 MiB packed) and pushes PDF rendering, Excel recalculation, unit math, and IFC4 checks into the offline task container over `taskbridge`.

## Files
- `submission.yaml`: container build command, entrypoint, declared `google-cloud/<id>` model (`google-cloud/gemini-4-neon` by default), and `PLE_ENABLE_*` ablation flags.
- `serve.py`: WebSocket server wrapper. Binds `0.0.0.0:$PORT` in under 2 s by deferring Pillow imports.
- `harness.py`: `EngineeringAgent` and `run_session(session)`. Handles streaming Chat Completions and Responses APIs, `call_id`-keyed SSE tool assembly (Gemini 3/4 send `index=null`), HTTP 400/422/503 and streamed `APIError` recovery, `<= 6` image hysteresis, `8k` batched observation masking, loop breaking (3/5/8), and turn-budget nudges (0.75 and 0.94).
- `taskbridge.py`: protocol bridge copied verbatim from `ple` (`Session`, `MCPClient`, `Cancelled` handling).
- `tools/`: task-side helpers and review gates (`manifest.py`, `ledger.py`, `vision.py`, `sandbox.py`, `pe_gate.py`). Details in [tools/README.md](tools/README.md).
- `tests/`: 17 offline unit and mock WebSocket/SSE tests. Details in [tests/README.md](tests/README.md).

## Running checks
```bash
python -m unittest discover -s tests -v

# From a cloned google-research/ple checkout:
uv run python -m kit validate ../my-ple-harness
uv run python -m kit check ../my-ple-harness --cancel-test
```

## Notes
- Every LLM call uses `os.environ["MODEL_NAME"]` and logs `[TELEM]` lines to both `session.log` and `stderr`.
- Do not put `artifacts/` into this repo unless `eval/run.py` produced them with the exact `model_api` declared in `submission.yaml`.
