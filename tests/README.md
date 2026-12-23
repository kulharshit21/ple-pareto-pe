# `my-ple-harness/tests`

Offline unit and local WebSocket/SSE integration suite (`python -m unittest discover -s tests -v`, `18` tests). Runtime deps stay pinned to `requirements.txt`; tests additionally use `pyyaml` and `openpyxl` to validate `submission.yaml` and synthesize `.xlsx` fixtures.

## Test Modules
- `test_spec_and_secrets.py`: Required root files, `kit.spec.load()` parity (`submission.yaml`), minimal `requirements.txt`, lazy `PIL` startup import, LF line endings, zero symlinks, and zero leaked secret tokens.
- `test_protocol_and_cancel.py`: Launches real `serve.py` subprocess over `websockets` + local streaming SSE mock server, verifying full task execution and `cancel` `done` flush within grace window.
- `test_llm_and_compaction.py`: Gemini 3/4 (including `gemini-4` `xhigh` omission on default) & Claude Opus 5.5 parameter matrices, `PLE_MAX_TOTAL_TOKENS` budget accumulation, `call_id`-keyed SSE accumulation (`index=None` + `extra_content` + `thinking_blocks`), boundary-safe compaction, `ObservationStore` `8k` batch masking, `400`/`422`/streamed `APIError` `remedy()`, `<= 6` image-cap hysteresis & backoff, persistent `503` safety-screening text fallback, `429` `Retry-After` backoff, and Responses API streaming.
- `test_tools_and_gates.py`: Real `taskbridge` exec schema mocks, workdir probing + snapshot diffing, `FactLedger` constraints, image cropping + rolling `MAX_IMAGES` eviction, `eng_helpers.py` SI/IP fallbacks + `#DIV/0!`/`#REF!` checks, and L1 (`.xlsx`/`.ifc`/`.zip`/USD/`eng_helpers` ban/`>2.5m` MEP/`IfcApplication.UR2`) + read-only L2 PE enforcement (`turn_final_warned`, `loop_break`, `max_turns`).
