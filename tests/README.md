# `my-ple-harness/tests`

## Contracts & Scope
- `test_spec_and_secrets.py`: Verifies required root contract, `kit.spec.load()` parity (`submission.yaml`), minimal `requirements.txt`, lazy `PIL` startup import, LF line endings, zero symlinks, and zero leaked secret tokens.
- `test_protocol_and_cancel.py`: Launches real `serve.py` subprocess over `websockets` + local streaming SSE mock server, verifying full task execution and `cancel` `done` flush within grace window.
- `test_llm_and_compaction.py`: Tests Gemini 4 / Claude Opus 5.5 parameter matrices, SSE `extra_content` + `thinking_blocks` accumulation, boundary-safe compaction, `400` `remedy()` image/context fallbacks, and Responses API streaming.
- `test_tools_and_gates.py`: Verifies stdlib workspace probing + snapshot diffing, `FactLedger` constraints, image cropping + rolling `MAX_IMAGES` eviction, `eng_helpers.py` SI/IP fallbacks + `#DIV/0!`/`#REF!` Excel checks, and Layer 1 / read-only Layer 2 PE enforcement.
