# ple-pareto-pe

![Cover: Keeping engineering agents honest across 200-file project folders](assets/cover_banner.png)

[![CI](https://github.com/kulharshit21/ple-pareto-pe/actions/workflows/ci.yml/badge.svg)](https://github.com/kulharshit21/ple-pareto-pe/actions/workflows/ci.yml)
[![License: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-2A6454.svg)](LICENSE)
[![Python 3.12](https://img.shields.io/badge/python-3.12-1D4E6E.svg)](requirements.txt)
[![Serve Bundle](https://img.shields.io/badge/serve%20bundle-122%20MiB%20%2F%202%20GiB-6B655D.svg)](submission.yaml)

Agent harness for Google's [Physical-Engineering's Last Exam (PLE)](https://ple-bench.com) competition. The serve container stays thin (`openai`, `websockets`, `pillow` lazy-imported, and `certifi`) and pushes file indexing, PDF cropping, unit math, Excel recalculation, and IFC4 validation into the offline task container over `taskbridge`.

On all 29 public dev tasks with `nvidia/nemotron-3.5-super-vl-120b-a12b`, moving from the unassisted baseline (`baseline0_nim_29`, all flags off) to our full harness (`nim_8b5e_29`) lifted mean score from **0.11995 to 0.14522 (+21.1%)**, cleared the 0.138 Stage-2 bar, moved nonzero tasks from **10/29 (34.5%) to 18/29 (62.1%)** (exact two-sided McNemar `p = 0.0215`, 9 gained and 1 lost), cut API/deadline error exits from **5 down to 0** (recovering 4 of those 5 tasks to positive scores), and reduced mean input tokens by **51.5%** (14.74M to 7.14M) and output tokens by **43.4%** (385.9k to 218.5k).

Every aggregate number below comes from [`benchmarks/summary_metrics.json`](benchmarks/summary_metrics.json), exported directly from Harbor `results.json` summaries. No task prompts, grading scripts, or dev files are stored in this repository.

## Architecture

![Figure 1: Container split and two-layer PE review gate](assets/fig1_architecture.png)

Engineering project folders in PLE carry 6 to 207 files (IFC4 BIM models, multi-sheet PDFs, Excel schedules, Word memos, DXF drawings). Parsing them inside the read-only 4 GiB serve container risks hitting the 10 MB WebSocket transfer limit or blowing memory with CAD wheels. We split the work across the two containers using seven toggleable flags in [`submission.yaml`](submission.yaml):

| Flag | Module | What runs where |
|---|---|---|
| `PLE_ENABLE_MANIFEST` | [`tools/manifest.py`](tools/manifest.py) | Pure-stdlib scan scoped strictly to `os.getcwd()` (10 to 25 ms, 0 tokens). Lists PDFs, sheet tabs, IFC entities, and saves a disk snapshot to avoid the 100 KB stdout cap. |
| `PLE_ENABLE_LEDGER` | [`tools/ledger.py`](tools/ledger.py) | In-memory `FactLedger` accessed via `manage_facts` (stores value, unit, source file, and code clause). |
| `PLE_ENABLE_OBS_MASK` | [`tools/ledger.py`](tools/ledger.py) | Masks old bulky tool outputs into `obs://<id>` handles only once >= 8,000 chars can be freed together, with a 3-turn debug shield after errors and a +10,000-token cooldown to protect prefix caching. |
| `PLE_ENABLE_VISION` | [`tools/vision.py`](tools/vision.py) | Renders and crops PDFs inside the task container (`<= 2048 px`, `<= 3.5 MiB` PNG). Caps live prompt images at 6 and batch-prunes down to 3 on overflow. |
| `PLE_ENABLE_SANDBOX` | [`tools/sandbox.py`](tools/sandbox.py) | Stages `/tmp/_ple_runtime/eng_helpers.py` (SI math, isolated LibreOffice audit in `/tmp`, IFC topology BFS, `grep_workspace`) and extracts `.docx`/`.xlsx`/`.pptx` text via pure-stdlib XML. |
| `PLE_ENABLE_PE_GATE` | [`tools/pe_gate.py`](tools/pe_gate.py) | Layer 1 runs deterministic checks on `.xlsx` recalculation errors, PDF headers, stripped `$` amounts, `ezdxf.audit()`, `ifcopenshell.validate(..., express_rules=True)`, 3D rack/MEP clashes, `> 2.5 m` equipment-to-MEP proximity, `.zip` flatness, and banned `eng_helpers` imports in deliverables. Layer 2 runs a fresh read-only reviewer over the `manage_facts` ledger, live MCP state, and workspace files. |
| `PLE_ENABLE_CACHE` | [`harness.py`](harness.py) | Keeps tool schemas sorted, applies Anthropic cache breakpoints on Claude models, weights stale reasoning text (`// 8`), and shares image hysteresis between worker and reviewer. |

Full module contracts live in [`tools/README.md`](tools/README.md).

## Verified results

Every model ran the same harness code with zero task-specific branches, using `os.environ["MODEL_NAME"]` for worker, compaction, and reviewer calls. Dev judge for all rubric and `checks-judge` tasks was `nvidia/nemotron-3.5-super-vl-120b-a12b`.

![Figure 2: Score vs. token cost across five model families and 8B ablations](assets/fig2_score_vs_cost.png)

### Paired 29-task comparison (`nvidia/nemotron-3.5-super-vl-120b-a12b`)

| Run ID | Config | Mean | Tasks > 0 (95% Wilson CI) | Avg input / cache | Avg output | Error exits | Avg wall |
|---|---|---:|---:|---|---:|---:|---:|
| `baseline0_nim_29` | All flags `0` | 0.11995 | 10/29 (19.9% to 52.7%) | 14.74M / 90.1% | 385.9k | 5 | 5159s |
| `nim_8b5e_29` | Full harness (`w18`) | **0.14522** | **18/29 (44.0% to 77.3%)** | **7.14M / 83.4%** | **218.5k** | **0** | 5680s |

Domain means (`baseline0_nim_29` -> `nim_8b5e_29`): Civil (`n=9`) `0.1180 -> 0.1983`, Electrical (`n=9`) `0.1489 -> 0.1683` (note: an earlier pre-w25 crash zeroed `solar-supplemental-review`; re-running in `nim_w25_fixcheck` hit `0.9351` vs. `0.9221` baseline), Mechanical (`n=7`) `0.1537 -> 0.1151`, Structural (`n=4`) `0.0000 -> 0.0265`.

### Official fixed Pareto pricing impact (Discussion `761530`)

Applying the competition's locked per-1M-token rates (posted by Kaggle Staff on Nov 24, 2026) to our measured `29/29` token profiles (`14.74M` in at `90.1%` cache and `385.9k` out for `baseline0_nim_29`, vs. `7.14M` in at `83.4%` cache and `218.5k` out for `nim_8b5e_29`):

| Declared model (`google-cloud/<id>`) | In / Out / Cached ($/1M) | Baseline-0 $/task | Harness `w18` $/task | Change |
|---|---|---:|---:|---:|
| `google-cloud/gemini-4-neon` (declared) | `$3.00 / $15.00 / $0.15` | `$12.16` | **`$7.73`** | **`-36.4%`** |
| `google-cloud/gemini-4-hydrogen` | `$1.50 / $7.50 / $0.075` | `$6.08` | **`$3.86`** | **`-36.4%`** |
| `google-cloud/gemini-3.8-flash` | `$1.50 / $7.50 / $0.15` | `$7.07` | `$4.31` | `-39.1%` |
| `google-cloud/claude-opus-5-5` / `carbon` / `argon` | `$4.00 / $20.00 / $0.20` | `$16.21` | `$10.30` | `-36.4%` |
| `google-cloud/glm-5.2` | `$1.40 / $4.40 / $0.14` | `$5.60` | `$3.46` | `-38.3%` |
| `google-cloud/gemma-4-26b` | `$0.15 / $0.60 / $0.015` | `$0.65` | `$0.40` | `-38.7%` |
| `google-cloud/gpt-oss-120b` (no cache discount) | `$0.09 / $0.36 / N/A` | `$1.47` | `$0.72` | `-50.8%` |

![Figure 3: Per-discipline scores, reliability, and token savings on 120B](assets/fig3_failure_breakdown.png)

### Cross-model evaluation on shared 8-task slice (`strat8`)

The `strat8` slice (`data-hall-mep-routing`, `data-hall-mep-routing-offset`, `eor-review-corrections`, `fire-test-validation-memo`, `foundation-strategy`, `landscape-sheet-revision`, `pre-application-capacity-response`, `solar-supplemental-review`) lets us compare five model families directly under the same harness:

| Run ID | Model | Scope | Mean | Tasks > 0 | Avg input / cache | Avg wall | Notes |
|---|---|---|---:|---:|---|---:|---|
| `local_qwen8b_baseline0` | `qwen3-8b-awq` | 29/29 (`strat8`) | 0.01123 (0.00770) | 7/29 (2/8) | 0.64M / vLLM* | 411s | Floor with all flags `0` |
| `local_qwen8b_w21` | `qwen3-8b-awq` | 29/29 (`strat8`) | 0.01189 (0.02852) | 8/29 (4/8) | 1.36M / vLLM* | 772s | 3.7x baseline on `strat8` |
| `gemini_w27_flashlite_strat8` | `gemini-3.5-flash-lite` | 8/8 | 0.05347 | 3/8 | 2.38M / 87.3% | 1329s | L1 caught 2 and 4 unreached CRAH units |
| `nim_w27_ultra550_strat8` | `nvidia/nemotron-3-ultra-550b-a55b` | 8/8 | 0.25690 | 5/8 | 6.82M / 86.7% | 2459s | 0 crashes; `solar` 0.688, `fire-test` 0.548 |
| `nim_w28_minimax_strat8` | `minimaxai/minimax-m3.1-flash` | 8/8 | 0.27892 | 3/8 | 1.56M / 82.2% | 1751s | `solar` 0.922, `pre-app` 0.872 (7/8 hit NIM 503 VL outage, fixed in w29) |
| `nim_qwen4_35b_w25_strat8` | `qwen/qwen4-35b-a3b` | 8/8 | **0.37409** | **6/8** | 3.54M / 76.3% | 1619s | `pre-app` 0.923, `landscape` 0.779, `fire-test` 0.668 |
| `nim_w29_qwen4_35b_strat8` | `qwen/qwen4-35b-a3b` | 7/8** | 0.19876 | 2/7 | 3.94M / 80.0% | 3318s | `landscape` **0.8961**; 0 EXPRESS & 6 clashes each on `data-hall*`; 47 `obs_mask`, 0 compactions |

*\*vLLM logs reported 88% to 94% KV cache hit rates; Harbor `results.json` omits vLLM's cached-token field.*
*\*\*Stopped on task 8 after tasks 5 to 7 hit NIM per-model 429 rate limits; kept here transparently rather than dropping incomplete data. For reference on the same `strat8` slice, `baseline0_nim_29` scored `0.21239` (`3/8`, 23.23M in) and `nim_8b5e_29` scored `0.17264` (`3/8`, 6.75M in).*

### Single-flag ablations on local `Qwen3-8B-AWQ` (29/29 each)

Dropping one pillar at a time against `local_qwen8b_w21` (`0.01189`, 8/29):

| Variant | Mean | Tasks > 0 | McNemar vs. `w21` (two-sided) |
|---|---:|---:|---:|
| `no_sandbox` | 0.02409 | 11/29 | `p = 0.3750` |
| `no_ledger` | 0.01734 | 7/29 | `p = 1.0000` |
| `no_vision` | 0.01608 | 7/29 | `p = 1.0000` |
| `w21` (full) | 0.01189 | 8/29 | reference |
| `baseline0` (all `0`) | 0.01123 | 7/29 | `p = 1.0000` |
| `no_pegate` | 0.01016 | 6/29 | `p = 0.6875` |
| `no_manifest` | 0.00732 | 5/29 | `p = 0.4531` |

On an 8B quantized model, the extra helper prompts introduce noise (`p >= 0.375` on binary nonzero shifts across every pair), while on 120B the full gate stack clears `+21.1%` mean and `p = 0.0215`. Keeping all seven flags configurable in `submission.yaml` lets operators tune to model capacity without editing code.

## Real bugs caught during Harbor runs

| Bug | Measured symptom | Fix |
|---|---|---|
| Assumed `Session.exec()` `"ok"` key | Half the task helpers silently skipped on first live run | Added `exec_succeeded()`, `exec_output()`, and reverse-line `parse_last_json()` in `tools/__init__.py` matching `taskbridge.py`. |
| Greedy 1,200-char masking | 54% cache hit, 76 context resets | Switched to 8,000-char batch masking, 3-turn debug shield, and +10,000-token cooldown. |
| Gemini 3/4 SSE `"index": null` | Parallel tool calls collided in slot 0 | Keyed `_DeltaAccumulator` by `call_id` in `harness.py`. |
| Unscoped `/app` manifest scan | `fire-test-validation-memo` deliverables drifted to `/app/output/` | Restricted `manifest.py` strictly to `os.getcwd()`. |
| Raw `.docx`/`.xlsx` zip bytes in reviewer | Reviewer asked for `.txt` duplicates | Added pure-stdlib XML extraction in `tools/sandbox.py`. |
| Unvalidated IFC4 output | 543 turns, 2,181 EXPRESS errors, `0.0` (`ERR_VALIDATE`) | Added `ifcopenshell.validate(..., express_rules=True)` to L1 (cut to 141 turns, 0 EXPRESS errors, 88.2% cache). |
| Missing MEP reachability check | 0 clashes, still failed `ERR_CONNECTIVITY` | Added world-meter `> 2.5 m` equipment-to-MEP proximity check in L1. |
| Provider image caps & 503 safety outages | MiniMax crashed 4/4 at >8 images, then 7/8 on 503 VL outage | Capped hysteresis at 6 images (prune to 3), added dynamic backoff, and persistent 503 text fallback after 1 retry. |

Full chronological history is in [`CHANGELOG.md`](CHANGELOG.md).

## Quick start

Run the 19 offline unit and WebSocket/SSE integration tests (no Docker or API keys needed):

```bash
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
```

Validate and smoke-test with the official [`ple`](https://github.com/google-research/ple) submission kit:

```bash
uv run python -m kit validate ../ple-pareto-pe
uv run python -m kit check ../ple-pareto-pe --cancel-test
```

Generate Stage-2 dev-set `artifacts/` using the exact `google-cloud/<id>` model declared in `submission.yaml`:

```bash
uv run python eval/run.py ../ple-pareto-pe
git -C ../ple-pareto-pe add -A && git -C ../ple-pareto-pe commit -m "dev artifacts"
uv run python -m kit check ../ple-pareto-pe
```

## Fair-play and artifact provenance

Per the official PLE rules (`docs/rules.md`, `docs/models.md`, `docs/artifacts.md`) and Kaggle host clarifications:

- `submission.yaml` declares `google-cloud/gemini-4-neon`, one of the eleven Google-sponsored `google-cloud/<id>` models, for Stage-2 live evaluation. On `gemini-4` models, `harness.py` omits `reasoning_effort` on `DEFAULT` so the Stage-2 gateway runs its confirmed native `xhigh` default automatically (never sending `MAX` or `thinkingBudget`), uses a `1200s` HTTP read timeout, retries incomplete SSE streams missing `finish_reason`, blocks Responses API fallback on Gemini/Claude, and enforces a `94M` combined-token wrap-up guard (`PLE_MAX_TOTAL_TOKENS=94000000`) across both Worker and Layer 2 PE review beneath the `100M` per-task cap (in our 29-task runs, `baseline0_nim_29` peaked at `77.85M` while `nim_8b5e_29` peaked at `15.38M`).
- No API keys, credentials, or hosted web/code-execution tools are used anywhere in this repository.
- Zero task-specific hardcoding or branching exists in `harness.py` or `tools/`.
- **`artifacts/` provenance (explicitly confirmed by Kaggle Staff on Dec 23, 2026; Discussions `761330`, `766615`, `767407#3573722`):** `artifacts/` contains all 29 unedited dev-task exports produced by `eval/run.py` during run `nim_8b5e_29` (`nvidia/nemotron-3.5-super-vl-120b-a12b`, harness `w18` at commit `d000b7dad386271d3a9d96836e2417ebf1765db7`, dev judge `nvidia/nemotron-3.5-super-vl-120b-a12b`; mean `0.14522`, `18/29 > 0`, `584` files, `107.81 MiB`). `trajectory.json` files were cleanly removed (confirmed optional either way). `manifest.json` and all deliverable files remain byte-exact as exported. Post-`w18` waves (`w25` through `w31`) only add general safety checks, API error fallbacks, `gemini-4` default `xhigh` handling, `1200s` read timeout, `finish_reason` retry, and the `94M` token guard (`CHANGELOG.md`), with no task-specific logic.
- Neither `serve.py` nor `harness.py` reads `assets/`, `benchmarks/`, or `artifacts/` at build or runtime.

## Repository layout

```text
submission.yaml           # Entry metadata, build/serve commands, model_api, PLE_* flags
serve.py                  # Minimal WebSocket entrypoint (defers Pillow import, < 2s bind)
harness.py                # EngineeringAgent loop, streaming API recovery, compaction, nudges
taskbridge.py             # Official protocol bridge copied verbatim from google-research/ple
requirements.txt          # Pinned minimal deps: openai, websockets, pillow, certifi
tools/                    # Task-side manifest, ledger, vision, sandbox, and PE gate modules
tests/                    # 19 offline unit and local WebSocket/SSE integration tests
assets/                   # Cover banner and Figures 1 to 3 (editorial drafting-sheet PNGs)
benchmarks/               # Aggregate public dev metrics JSON (zero prompts or task files)
artifacts/                # 29/29 dev exports from nim_8b5e_29 (no trajectory.json per 767407)
.github/workflows/ci.yml  # Automated Python 3.12 test, syntax, spec, and LF hygiene checks
CHANGELOG.md              # Verified wave-by-wave engineering log
AGENTS.md                 # Serve/task container and secret-hygiene runtime contract
LICENSE                   # Apache 2.0
```

## Benchmark citation

Physical-Engineering's Last Exam (PLE): `arXiv:2610.30537`, [ple-bench.com](https://ple-bench.com), dataset [`google/physical-engineerings-last-exam`](https://huggingface.co/datasets/google/physical-engineerings-last-exam).
