# Changelog

Verified harness changes from the initial prototype through Wave 37 (local release candidate, not pushed). Only entries backed by offline tests, CI, or raw Harbor summaries are listed.

## Wave 37 (Final minimal post-audit corrections, local branch `wave37-final`)
- Replaced post-clip evidence guessing with a per-call pre-clipping `_last_tool_evidence_ok` flag in `harness.py` backed by substantive-line tagging in `tools/sandbox.py` (`extract_readable_file_with_evidence()` + `unicodedata.category != "Cf"` check). Rejects UTF-8 BOM-only/zero-width Markdown, empty DOCX/XLSX/PPTX headings, invalid DOCX missing `word/document.xml`, metadata-only `limit=1` DOCX slices, 4,000-char whitespace clipped at 2,000 chars, large clipped directory listings, and empty/past-EOF slices while preserving real text, numeric `0`, formulas, equations, and valid visual evidence.
- Added explicit uncertainty/non-verification detection (`_UNCERTAIN_RE`) plus `problems?`, `failures?`, and end-of-clause `nothing unacceptable/missing/wrong/...` handling in `classify_pe_verdict()` (`tools/pe_gate.py`). `PASS\nINCONCLUSIVE` and `PASS\nI did not verify the workbook` now return `INCONCLUSIVE`; `PASS\nNo problems resolved` returns `FAIL`; `PASS\nNo failures detected` and `PASS\nNothing unacceptable; no defects` return `PASS`.
- Removed `max(5, timeout_sec)` inflation in `collect_snapshot()`, returning explicit `collection_failed` without calling `session.exec` when remaining budget is `< 1.0s` (`tools/pe_gate.py`).
- Represented failed, timed-out, malformed, and bad-shape snapshot collection explicitly via `collection_failed` so `run_layer1_audit()` emits `[L1_UNCHECKED]` instead of a clean pass (`require_deliverables=False`) or misleading missing-file complaint (`require_deliverables=True`), while preserving independent `hard_constraint FAIL` defects.
- Preserved case-sensitive SI-prefix unit distinctions (e.g., `mW` vs `MW`, `mm` vs `Mm`, `Pa` vs `kPa`, and missing vs present units) in `FactLedger._recompute_conflicts()` (`tools/ledger.py`, `30/30` tests passing).

## Wave 36 (`b41861b`, frozen local branch `wave36-release`)
- Rejected empty files, whitespace-only files, zero-content formatted headers, and offsets beyond EOF from counting as PE evidence across both normal and forced `PASS` verdicts (`harness.py`, exercised via real `read_file` + `extract_readable_file`).
- Evaluated MCP `isError`, `ok: false`, image omission on error, and content availability from the original unclipped structured JSON inside `_extract_mcp_output()`, rejecting malformed and 50,000-character error payloads conservatively.
- Consolidated `classify_pe_verdict()` with shared plural-safe `_ADVERSE_TERM_RE` across first and subsequent lines (catching `ERRORS`/`ISSUES`/`DEFECTS`, embedded `"corrupt workbook"`, `"unresolved safety defects"`, `"No errors were corrected."`, while preserving clean negations and `INCONCLUSIVE`).
- Initialized the single overall L1 deadline before `collect_snapshot()`, respected shorter `session.time_left()`, removed unconditional `idx == 0` retry after deadline expiration, and propagated checker-response `truncated=True` as `[L1_UNCHECKED]` while preserving any defects parsed prior to truncation (`tools/pe_gate.py`).
- Hardened `FactLedger`: blocked duplicate explicit-ID silent replacement, preserved numeric `0` and `evidence_kind`, retained historical revisions separately in `_history`, and rebuilt bidirectional conflict references cleanly on every `record`/`update` (`tools/ledger.py`).
- Fixed forced-verdict `token_budget` skip reason in `_run_layer2_pe_review()` (`28/28` tests passing).

## Wave 35-Research (`0809ee7`, local branch `wave35-research`)
- Added `elif changed:` guard on empty truncated snapshots, single overall L1 budget across batches, 3-state `classify_pe_verdict()`, evidence-grounded `pe_read_calls` (rejecting empty/asserted ledger, dir listings, empty output, `isError: true`), accurate `_last_pe_skip_reason`, targeted repair prompt, and optional `evidence_kind` / `tolerance` / `unresolved_discrepancy` on `FactLedger` (`26/26` tests passing).

## Wave 35 (`7c48429`, `origin/main`)
- Propagated snapshot walk-limit (`walk_truncated`), serialized JSON byte-cap (`<= 70 KB` under the `100 KB` protocol `exec` cap), and transport truncation (`res.get("truncated")`) as `[L1_UNCHECKED]` in `tools/pe_gate.py` so oversized workspaces can never silently pass L1.
- Anchored negated clean phrases in `parse_pe_verdict()` to end-of-clause/line punctuation and rejected defect/error/missing statements on subsequent lines (closing `PASS - no issues resolved`, `PASS - no errors were corrected`, and `PASS\nMissing workbook` while preserving `PASS - no issues`).
- Added exact counterexample regression tests (`24/24` passing).

## Wave 34 (Astra 6.3 red-team P1 fixes)
- Prioritized deliverable paths and batched Layer 1 file verification in chunks of `80` (raising snapshot cap `120 -> 400` and reporting `[L1_UNCHECKED]` for any time-budget-skipped or snapshot-truncated paths so an 81st+ empty deliverable is never silently skipped).
- Disabled deliverable `.py` script execution (`run_scripts=0`) during transient Layer 1 retries so generators are never executed twice, emitting `[L1_UNCHECKED]` for skipped script re-checks.
- Prevented Layer 2 PE reviewer from issuing an uninspected `PASS` when `pe_read_calls == 0` on the final turn or forced text-only verdict (now records `verdict=SKIPPED`).
- Discarded `finish_reason="length"` compaction summaries in `compact()` instead of injecting truncated values into `<compacted_context>`.
- Updated `parse_pe_verdict()` to strip negated clean phrases (`no issues`, `zero errors`, `no missing files`, etc.) before adverse-keyword checks while still rejecting real contradictions (`PASS/FAIL`, `PASS with issues`, `PASS - no issues, however ...`, `PASS\nFAIL:`).
- Invoked bounded `restore_zero_byte_deliverables()` on mid-repair `Exception` and reachable `CancelledError` paths in `solve()` while skipping immediately when the evaluator WebSocket `cancelled` event is already set.
- Synced stale `Wave 32` / `19 tests` labels in docs and added regression tests (`23/23` passing).

## Wave 33 (Final Astra audit fixes)
- Fixed truncated-turn history defect (`finish_reason="length"`) in both worker and Layer 2 PE reviewer loops: incomplete assistant turns are now discarded before appending to conversation history (never leaving unanswered `tool_calls` in the next outbound request or promoting cut-off text/summaries or truncated `PASS` verdicts); forced PE verdicts ending on `length` now record `verdict=SKIPPED`.
- Removed dead `role_label != "wrapup"` bypass on the central `94M` preflight inside `complete()`.
- Retried transient Layer 1 checker timeout/error once before emitting `[L1_UNCHECKED]`, and prevented `solve()` from burning `l1_retries` ordering file rewrites when all L1 issues are `[L1_UNCHECKED]` (while still enforcing any real defect and never marking `unchecked` as `PASS`).
- Switched Layer 1 IFC temp target to an initially absent per-invocation filename (`tempfile.gettempdir()/_ple_l1_<pid>_<ns>.ifc`).
- Anchored `parse_pe_verdict()` to reject contradictory `PASS` lines (`PASS/FAIL`, `PASS with issues`, `PASS` followed by `FAIL:`).
- Guarded `tools/vision.py:validate_box()` against `null`, `bool`, non-finite, and overflow box coordinates.
- Corrected Chat Completions SSE key terminology (`id`, not `call_id`), Dec 21 UTC comment date in `harness.py`, and Wave 33 test suite (`21/21` passing).

## Wave 32 (`9f74ecb`, independent audit hardening)
- Added `safe_bounded_int()` in `tools/__init__.py` rejecting booleans, `NaN`/`Inf`, extreme exponents (`OverflowError`), and invalid types across `exec_timeout()`, `read_file`, `view_image`, and `view_pdf`, plus non-string guards on `mcp_find`.
- Flagged ambiguous SSE continuations (`index=None`, no `id`, empty function name across multiple open null-index slots) inside `_DeltaAccumulator` so `_stream_chat_once()` retries cleanly instead of splicing arguments onto the wrong tool call.
- Discarded `finish_reason="length"` tool-call batches before execution in both worker and Layer 2 loops so truncated side effects never run.
- Enforced central `PLE_MAX_TOTAL_TOKENS` (`94M`) preflight inside `complete()` before every API call (including compaction summaries and retries), catching `_TokenBudgetReached` cleanly in `compact()`, PE review, and `solve()`, and emitting `verdict=SKIPPED` when Layer 2 exits on budget/time margin.
- Enforced exact `allowed_tools` allowlist at dispatch inside read-only Layer 2 (`run_tool`), and counted `pe_read_calls` only on successful allowed inspection calls.
- Fixed `tools/pe_gate.py`: `parse_pe_verdict("")` returns `False` instead of silent `PASS`; Layer 1 timeouts/nonzero exit codes report `status: unchecked` instead of returning clean `(True, [])`; archive-member guard checks `"!/"` instead of `"!"` so paths containing `!` still run; IFC entrypoint verification inspects only new/modified `.ifc` files inside the script directory (never stale parent inputs); `backup_deliverables()` keeps the first valid snapshot per path across repeat repair rounds.
- Fixed `SANDBOX_PROMPT_NOTE` keyword typo (`X_km` -> `x_ohm_per_km`) matching `voltage_drop_pct`.
- Updated `benchmarks/summary_metrics.json`, `README.md`, and `assets/*.png` with full statistical and confound disclosures (coverage `p = 0.0215` vs. mean Wilcoxon `p = 0.7086`, 14 baseline 429 error endings, `c=1` baseline flag, `24` usable / `5` empty exports, Dec 21 staff date, locked `761530` rounding). Added regression tests (`20/20` passing).

## Wave 31 (`5df9349`, pre-submit red-team fixes)
- Raised httpx read timeout from `300s` to `1200s` and clamped `_stream_chat_once()` with `asyncio.wait_for()` for long `gemini-4-neon` `xhigh` thinking turns.
- Retried SSE streams ending without `finish_reason`, restoring `session.final_message`.
- Guarded non-numeric strings (`"300s"`, `""`) in numeric tool arguments.
- Checked `PLE_MAX_TOTAL_TOKENS` (`94M`) at Layer 2 entry, each PE turn, and forced verdict.
- Blocked `use_responses_api` fallback on `gemini` and `claude`, dropped synthetic `extra_fields`, stopped duplicate streamed function-name concatenation (`"bashbash"`), added `reasoning_content` strip fallback in `remedy()`, and merged consecutive `user` messages.
- Removed `bash` mention from the PE rejection prompt, allowed sibling `.ifc` checks, and generalized prompt phrasing. (`19/19` tests, CI run `51231646668`.)

## Wave 30 (`c0dfefe`, Stage-2 host confirmation)
- Following Kaggle Staff confirmation (`770166#3573796`, Dec 21, 2026 UTC) that Stage 2 defaults `gemini-4-neon` and `gemini-4-hydrogen` to `xhigh` automatically, updated `build_chat_kwargs()` to omit `reasoning_effort` when `effort_override == "DEFAULT"` on `gemini-4` models (while keeping explicit overrides such as `"medium"` after repeated length cutoffs and keeping `gemini-3` at `"high"`).
- Added `PLE_MAX_TOTAL_TOKENS=94000000` tracking across worker, compaction, and reviewer calls beneath the 100M combined token cap (85% save warning, `token_budget` wrap-up with zero-byte restore). On the 29-task 120B runs, peak combined input+output tokens were `77.85M` (`baseline0_nim_29`, `76.23M` input) vs. `15.38M` (`nim_8b5e_29`, `14.81M` input).

## Wave 29 (`5a5fb1f`)
- Added persistent HTTP 500/502/503 content-safety fallback: after one transient retry on `"content safety"` / `"safety screening"` errors, strips live images and continues in text mode.
- Tested on `nim_w29_qwen4_35b_strat8` (7/8 attempted before NIM per-model 429 limits; `0.1988` mean on 7, `0.1739` across 8 listed): `landscape-sheet-revision` hit `0.8961` (up from `0.7792` in Wave 25), 47 `obs_mask` events, and both `data-hall` tasks advanced to clash scoring (`6` clashes each) but still failed both `gate_1_no_hard_clash` and `gate_2_connectivity` (`2` and `4` unreachable consumers).

## Wave 28 (`877f9cb`)
- Lowered live-image hysteresis cap to 6 images (batch-pruned to 3) and added `_parse_image_limit_from_error` backoff in `remedy()`.

## Wave 27 (`37968f9`)
- Added world-meter equipment-to-MEP proximity check (`> 2.5 m`) in `tools/pe_gate.py` Layer 1, plus `IfcApplication.UR2` / `IfcDotProduct` hints and a 0.94 turn-budget alert.
- Ran `nvidia/nemotron-3-ultra-550b-a55b` (`0.2569` on `strat8`, 0 runner exits) and `gemini-3.5-flash-lite` (`0.0535` on `strat8`, 2 runner exits).

## Wave 26 (`091497b`)
- Added HTTP 422 content-safety image stripping in `remedy()` and non-ASCII tool-text sanitization.

## Wave 22 to Wave 25
- Added `certifi` to `requirements.txt` for TLS verification in the minimal serve container.
- Added `ifcopenshell.validate(..., express_rules=True)` to Layer 1, banned `eng_helpers` imports inside deliverable `.py` scripts, and added pure-stdlib XML extraction for `.docx`, `.xlsx`, and `.pptx`.
- Separate 5-task check (`nim_w25_fixcheck`) hit `0.9351` on `solar-supplemental-review` (`0.1898` mean over 5 vs. `0.0000` in `nim_8b5e_29`), while `data-hall-mep-routing` had 0 clashes yet failed `ERR_CONNECTIVITY`.

## Wave 18 to Wave 21
- Full 29-task paired sweep on `nvidia/nemotron-3.5-super-vl-120b-a12b`: `nim_8b5e_29` (`w18`, 9 retry waits in `8b5e1ca`) reached `0.14522` mean (vs. `0.11995` `baseline0_nim_29`, `c=1`), `18/29 > 0` (vs. `10/29`, exact McNemar `p = 0.0215`, Wilcoxon `p = 0.7086`), `0` runner exits (vs. `5`), `51.5%` fewer input tokens (`7.14M` vs. `14.74M`), and `+10.1%` avg wall time (`5,680s` vs. `5,159s`).
- Completed 7-stage flag sweep on local `Qwen3-8B-AWQ` (`29/29` each; `no_ledger` disabled both ledger and observation masking, `no_vision` ran on non-VL weights).

## Early fixes (Waves 1 to 17)
- Keyed SSE `_DeltaAccumulator` by `id` (Chat Completions `tc.id`) to stop parallel tool-call collisions when Gemini 3/4 emits `"index": null`.
- Matched `taskbridge.Session.exec()` schema (`exec_succeeded()`, `exec_output()`, reverse-line `parse_last_json()`).
- Scoped `tools/manifest.py` to `cwd`, added 8,000-char batched observation masking with a 3-turn debug shield and +10,000-token cooldown, bounded PE review rounds (`PLE_MAX_PE_REVIEWS=2`, `PLE_MAX_L1_RETRIES=3`), turn-budget nudges, and loop breaking (`3/5/8`).
