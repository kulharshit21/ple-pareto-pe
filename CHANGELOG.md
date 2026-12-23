# Changelog

Short record of verified harness changes from the initial prototype through Wave 29. Only entries backed by offline tests or Harbor dev runs are listed.

## Wave 31 (Pre-submit red-team fixes)
- Raised httpx read timeout from `300s` to `1200s` and clamped `_stream_chat_once()` with `asyncio.wait_for()` so silent `gemini-4-neon` `xhigh` thinking turns are not killed prematurely (`docs/models.md`).
- Rejected/retried SSE streams that end without `finish_reason`, restoring `session.final_message` so partial turns are never passed to Layer 1 or appended to history.
- Hardened numeric tool-argument parsing (`exec_timeout`, `read_file`, `view_image`, `view_pdf`) against non-numeric strings (`"300s"`, `""`).
- Enforced `PLE_MAX_TOTAL_TOKENS` (`94M`) inside Layer 2 PE review (before entry, each PE turn, and before the forced verdict).
- Blocked `use_responses_api` fallback on `gemini` and `claude` models, removed synthetic `extra_fields` injection on tool calls, prevented duplicate streamed function-name concatenation (`"bashbash"`), added `reasoning_content` strip fallback in `remedy()`, and merged consecutive `user` messages before API calls.
- Removed forbidden `bash` mention from the PE rejection prompt, softened L1 IFC script checking to validate sibling `.ifc` files instead of strictly requiring `sys.argv[1]`, and generalized prompt wording (`row N` / boundary physics).
- Added `test_wave31_finish_reason_safe_args_merge_and_gemini_no_responses` (`19/19` tests).

## Wave 30 (Stage-2 host confirmation)
- Following Kaggle Staff confirmation (Dec 23, 2026) that Stage 2 defaults `gemini-4-neon` and `gemini-4-hydrogen` to `xhigh` automatically, updated `build_chat_kwargs()` in `harness.py` to omit `reasoning_effort` when `effort_override == "DEFAULT"` on `gemini-4` models (while keeping explicit overrides like `"medium"` after repeated length cutoffs and keeping `gemini-3` at `"high"`).
- Following confirmation of the 100M total token cap per task (input + output combined) plus 6-hour wall-clock limit, added `PLE_MAX_TOTAL_TOKENS=94000000` tracking across worker, compaction, and reviewer calls (85% save warning, 100% clean `token_budget` wrap-up with zero-byte restore). On our 29-task runs, `baseline0_nim_29` peaked at 77.85M tokens while `nim_8b5e_29` peaked at 15.38M (6.5x below the cap).
- Added `test_token_budget_accumulation_and_stop` and updated `test_model_parameter_constraints` (18/18 tests).

## Wave 29 (`5a5fb1f`)
- Added persistent HTTP 500/502/503 content-safety fallback in `harness.py`: after one transient retry on `"content safety"` / `"safety screening"` errors, strips live images and continues in text mode (`vision_runtime_disabled=True`) instead of aborting the task.
- Verified on `nim_w29_qwen4_35b_strat8` (7/8 tasks before NIM per-model 429 limit): 0 image/422/503 crashes, 47 `obs_mask` events, 0 compactions, `landscape-sheet-revision` 0.8961 (up from 0.7792 in Wave 25), and 0 EXPRESS errors with 6 clashes each on both `data-hall` tasks.

## Wave 28 (`877f9cb`)
- Lowered `_append_images_hysteresis` cap from 9 (worker) / 14 (PE) down to 6 live images (`2x` hysteresis down to 3) so providers enforcing an 8-image prompt limit do not reject calls.
- Added `_parse_image_limit_from_error` and streamed image-error backoff in `remedy()` so vision stays enabled when more than one image is live.

## Wave 27 (`37968f9`)
- Added world-meter equipment-to-MEP proximity check (`> 2.5 m`) to `tools/pe_gate.py` Layer 1 after a `data-hall-mep-routing` run passed clash checks with 0 clashes but failed `ERR_CONNECTIVITY`.
- Added `IfcApplication.UR2` / `IfcDotProduct` schema hints and a 0.94 turn-budget save alert.
- Evaluated `nemotron-3-ultra-550b-a55b` (`0.2569` on `strat8`, 0 crashes) and `gemini-3.5-flash-lite` (`0.0535` on `strat8`; L1 caught 2 and 4 unreached CRAH units).

## Wave 26 (`091497b`)
- Added HTTP 422 content-safety image stripping in `remedy()` and non-ASCII tool argument sanitization for providers that reject CAD PNGs.

## Wave 22 to Wave 25
- Added `certifi` to `requirements.txt` for clean TLS verification inside the minimal serve container.
- Added `ifcopenshell.validate(..., express_rules=True)` checks in Layer 1, cutting `data-hall-mep-routing-offset` from 543 turns and 2,181 EXPRESS errors to 141 turns and 0 EXPRESS errors (8.07M input tokens at 88.2% cache).
- Fixed deliverable `.py` scripts importing `/tmp/_ple_runtime/eng_helpers.py` by banning that import in Layer 1.
- Added pure-stdlib XML extraction for `.docx`, `.xlsx`, and `.pptx` files in `tools/sandbox.py` so the read-only reviewer reads text instead of raw zip bytes.
- Re-running `solar-supplemental-review` on Nemotron 120B (`nim_w25_fixcheck`) reached 0.9351 (vs. 0.9221 baseline, after an earlier pre-w25 crash gave 0.0 in `nim_8b5e_29`).

## Wave 18 to Wave 21
- Full 29-task paired evaluation on `nvidia/nemotron-3.5-super-vl-120b-a12b`: `nim_8b5e_29` reached 0.14522 mean (+21.1% vs. 0.11995 `baseline0_nim_29`), 18/29 tasks > 0 (vs. 10/29, exact two-sided McNemar `p = 0.0215`), 0 error exits (vs. 5), and 51.5% fewer input tokens (7.14M vs. 14.74M).
- Completed 7-stage single-flag ablation sweep on local `Qwen3-8B-AWQ` across all 29 tasks (`w21` vs. `baseline0`, `-manifest`, `-pegate`, `-vision`, `-ledger`, `-sandbox`).

## Early fixes (Waves 1 to 17)
- Keyed OpenAI-compatible SSE `_DeltaAccumulator` by `call_id` to stop parallel tool-call collisions when Gemini 3/4 emits `"index": null`.
- Replaced assumed `Session.exec()` `"ok"` field with `exec_succeeded()`, `exec_output()`, and reverse-line `parse_last_json()` matching `taskbridge.py`.
- Scoped `tools/manifest.py` strictly to `os.getcwd()` so deliverables do not drift into `/app/output/`.
- Replaced greedy 1,200-char observation masking (54% cache, 76 resets) with 8,000-char batched masking, a 3-turn debug shield, and a +10,000-token cooldown.
- Added bounded Round-2 PE confirmation (`PLE_MAX_PE_REVIEWS=2`, `PLE_MAX_L1_RETRIES=3`), turn-budget nudges, and loop breaking (3/5/8).
