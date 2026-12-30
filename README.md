# ple-pareto-pe

![Cover: Keeping engineering agents honest across multi-file project folders](assets/cover_banner.png)

[![CI](https://github.com/kulharshit21/ple-pareto-pe/actions/workflows/ci.yml/badge.svg)](https://github.com/kulharshit21/ple-pareto-pe/actions/workflows/ci.yml)
[![License: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-2A6454.svg)](LICENSE)
[![Python 3.12](https://img.shields.io/badge/python-3.12-1D4E6E.svg)](requirements.txt)

Agent harness for Google's [Physical-Engineering's Last Exam (PLE)](https://ple-bench.com) competition. The serve container installs only `openai`, `websockets`, `pillow` (lazy-imported), and `certifi`, while pushing file indexing, PDF cropping, unit conversion, Excel recalculation, and IFC4 validation into the offline task container over the unmodified upstream `taskbridge.py`.

On the 29 public dev tasks with `nvidia/nemotron-3.5-super-vl-120b-a12b`, moving from `baseline0_nim_29` (`m=0,l=0,v=0,s=0,pe=0,c=1,om=0`, cache ON) to `nim_8b5e_29` (`w18`, all seven flags on) increased nonzero coverage from **10/29 (34.5%) to 18/29 (62.1%)** (`+9 / -1`, exact two-sided McNemar `p = 0.0215`), cut runner exits from **5 to 0**, and reduced mean input tokens by **51.5%** (`14.74M` to `7.14M`) and output tokens by **43.4%** (`385.9k` to `218.5k`). Mean score moved from `0.11995` to `0.14522` (`+21.1%`), but the paired score test is inconclusive (exact Wilcoxon `W = 85`, `p = 0.7086`; 95% paired bootstrap CI `-0.0762 to +0.1270`), both runs reached `>= 0.5` on only `2/29` tasks (`p = 1.0`), mean wall time rose `+10.1%` (`5,159s` to `5,680s`), and **all 9 newly positive tasks came from baseline `429` `RateLimitError` endings**.

All aggregate metrics below come from [`benchmarks/summary_metrics.json`](benchmarks/summary_metrics.json). No task prompts, grading scripts, or reference answers live in source code. Exported dev-run application state lives separately under [`artifacts/`](#fair-play-and-artifact-provenance).

## Architecture

![Figure 1: Container split and two-layer PE review gate](assets/fig1_architecture.png)

Dev task folders contain 6 to 123 files (IFC4 models, multi-sheet PDFs, Excel schedules, Word memos, DXF drawings). Parsing heavy CAD or PDF formats inside the read-only 4 GiB serve container risks hitting WebSocket limits (`16 MiB` frame cap, `10 MB` file/HTTP payload cap) or memory limits. Seven toggleable flags in [`submission.yaml`](submission.yaml) split the work:

| Flag | Module | Behavior |
|---|---|---|
| `PLE_ENABLE_MANIFEST` | [`tools/manifest.py`](tools/manifest.py) | Pure-stdlib workspace walk (`6-123` dev files; `1-63 ms`, median `27 ms` on `nim_8b5e_29`). Writes a baseline snapshot to disk to avoid the 100 KB stdout cap and renders up to 14k chars of summary text into the prompt (uses no extra model calls). |
| `PLE_ENABLE_LEDGER` | [`tools/ledger.py`](tools/ledger.py) | In-memory `FactLedger` accessed via `manage_facts` (model-asserted numbers, units, source paths, and clauses). |
| `PLE_ENABLE_OBS_MASK` | [`tools/ledger.py`](tools/ledger.py) | Masks older bulky tool outputs into `obs://<id>` handles once >= 8,000 chars can be freed together, protecting recent results and nearby error observations with a +10,000-token cooldown to preserve prefix caching. |
| `PLE_ENABLE_VISION` | [`tools/vision.py`](tools/vision.py) | Renders and crops PDFs inside the task container (`<= 2048 px`, `<= 3.5 MB` PNG before base64). Caps live prompt images at 6 and batch-prunes to 3 on overflow (~28 MB decimal base64 at 6 x 3.5 MB). |
| `PLE_ENABLE_SANDBOX` | [`tools/sandbox.py`](tools/sandbox.py) | Stages `/tmp/_ple_runtime/eng_helpers.py` (SI math, isolated LibreOffice recalculation in `/tmp`, stack-based DFS IFC topology helper, `grep_workspace`) and extracts `.docx`/`.xlsx`/`.pptx` text via pure-stdlib XML inside serve. |
| `PLE_ENABLE_PE_GATE` | [`tools/pe_gate.py`](tools/pe_gate.py) | Layer 1 checks deliverable presence, workbook XML error tokens, PDF headers, stripped `$` amounts, `ezdxf.audit()`, `ifcopenshell.validate(..., express_rules=True)`, 3D clashes, `> 2.5 m` equipment-to-MEP proximity, `.zip` flatness, banned `eng_helpers` imports, and fresh output `.ifc` generation. Layer 2 runs a fresh read-only reviewer restricted to an exact `allowed_tools` allowlist at dispatch. |
| `PLE_ENABLE_CACHE` | [`harness.py`](harness.py) | Keeps tool schemas sorted, applies Anthropic cache breakpoints on Claude models, downweights stale reasoning text (`// 8`) in context estimates, and shares image hysteresis between worker and reviewer. |

Module contracts live in [`tools/README.md`](tools/README.md).

## Verified dev results

Every model ran with zero task-specific branching using `os.environ["MODEL_NAME"]` for worker, compaction, and reviewer calls. Dev judge for rubric and `checks-judge` tasks was `nvidia/nemotron-3.5-super-vl-120b-a12b`. Harness code evolved across waves (for example, `w18` had 9 retry waits in `8b5e1ca`; current `harness.py` has 14).

![Figure 2: Dev score vs. input tokens and 8B ablation sweep](assets/fig2_score_vs_cost.png)

### Paired 29-task comparison (`nvidia/nemotron-3.5-super-vl-120b-a12b`)

| Run ID | Flags | Mean | `> 0` (95% Wilson CI) | `>= 0.5` | Avg in / cache | Avg out | Runner exits | Telemetry error endings | Avg wall |
|---|---|---:|---:|---:|---|---:|---:|---:|---:|
| `baseline0_nim_29` | `m,l,v,s,pe,om=0`, **`c=1`** | 0.11995 | 10/29 (19.9%-52.7%) | 2/29 | 14.74M / 90.1% | 385.9k | 5 | 14 (all 429) | 5,159s |
| `nim_8b5e_29` | all 7 on (`w18`) | 0.14522 | 18/29 (44.0%-77.3%) | 2/29 | 7.14M / 83.4% | 218.5k | 0 | 1 (solar 429) | 5,680s |

Exploratory confound checks on `baseline0_nim_29 -> nim_8b5e_29`:
- Coverage `> 0`: `+9 / -1`, exact two-sided McNemar `p = 0.0215`.
- Mean score: `+0.0253` (`+21.1%`), exact Wilcoxon `W = 85`, `p = 0.7086`, 95% paired bootstrap CI `-0.0762 to +0.1270`.
- On `baseline0`'s 13 normal completions, mean went `0.2676 -> 0.1362`. On its 24 runner-OK tasks, mean delta was `-0.0281`. Of 9 tasks positive in both runs, 8 scored lower (`lv-cable-sizing` alone rose `0.0301 -> 0.0421`).
- Domain means (`baseline0 -> w18`): Civil (`n=9`) `0.1180 -> 0.1983`, Electrical (`n=9`) `0.1489 -> 0.1683` (`solar-supplemental-review` fell `0.9221 -> 0.0000` on a 429; a separate 5-task `nim_w25_fixcheck` run hit `0.9351`), Mechanical (`n=7`) `0.1537 -> 0.1151`, Structural (`n=4`) `0.0000 -> 0.0265`. Reweighting 120B dev domain means to the hidden discipline mix (`9C / 18E / 23M / 6S`) gives `0.1300 -> 0.1361`, slightly below the `0.138` hidden reference.
- Peak tokens: `baseline0` peaked at `76.23M` input / `77.85M` combined `in+out`; `nim_8b5e_29` peaked at `14.81M` input / `15.38M` combined.
- Zero-score end reasons in `nim_8b5e_29` (`11` total): `5 max_turns`, `3 completed`, `2 l1_max_retries`, `1 error`.

### Counterfactual locked pricing (Discussion `761530`)

Applying the locked per-1M-token rates (Nov 24, 2026) to measured 29-task 120B totals (`427.32M` in / `385.05M` cached / `11.19M` out for `baseline0`, vs. `207.13M` in / `172.75M` cached / `6.34M` out for `w18`):

| Target (`google-cloud/<id>`) | In / Out / Cached ($/1M) | Baseline-0 $/task | Harness `w18` $/task | Delta |
|---|---|---:|---:|---:|
| `google-cloud/gemini-4-neon` (declared) | `$3.00 / $15.00 / $0.15` | `$12.15` | `$7.73` | `-36.4%` |
| `google-cloud/gemini-4-hydrogen` | `$1.50 / $7.50 / $0.075` | `$6.08` | `$3.86` | `-36.4%` |
| `google-cloud/gemini-3.8-flash` | `$1.50 / $7.50 / $0.15` | `$7.07` | `$4.31` | `-39.0%` |
| `google-cloud/claude-opus-5-5` / `carbon` / `argon` | `$4.00 / $20.00 / $0.20` | `$16.20` | `$10.30` | `-36.4%` |
| `google-cloud/glm-5.2` | `$1.40 / $4.40 / $0.14` | `$5.60` | `$3.46` | `-38.3%` |
| `google-cloud/gemma-4-26b` | `$0.15 / $0.60 / $0.015` | `$0.65` | `$0.40` | `-38.7%` |
| `google-cloud/gpt-oss-120b` (no cache rate) | `$0.09 / $0.36 / N/A` | `$1.47` | `$0.72` | `-50.8%` |

These translate existing 120B traffic; no matched Neon or Hydrogen dev trial ran locally. At fixed `w18` volume, a 10-percentage-point cache hit drop adds `$2.04/task` on Neon, and +100k output tokens adds `$1.50/task`.

![Figure 3: Discipline means and all 11 zero-score end reasons on 120B](assets/fig3_failure_breakdown.png)

### Cross-model runs on the shared 8-task slice (`strat8`)

| Run ID | Model | Scope | Mean | `> 0` | Avg in / cache | Avg wall | Outcome note |
|---|---|---|---:|---:|---|---:|---|
| `local_qwen8b_baseline0` | `qwen3-8b-awq` | 29/29 (`strat8`) | 0.01123 (0.00770) | 7/29 (2/8) | 0.64M / N/A* | 411s | `c=1`, other flags `0` |
| `local_qwen8b_w21` | `qwen3-8b-awq` | 29/29 (`strat8`) | 0.01189 (0.02852) | 8/29 (4/8) | 1.36M / N/A* | 772s | `3.7x` baseline on `strat8` |
| `gemini_w27_flashlite_strat8` | `gemini-3.5-flash-lite` | 8/8 | 0.05347 | 3/8 | 2.38M / 87.3% | 1,329s | 2 runner exits (503, 429) |
| `nim_w27_ultra550_strat8` | `nvidia/nemotron-3-ultra-550b-a55b` | 8/8 | 0.25690 | 5/8 | 6.82M / 86.7% | 2,459s | 0 exits; 2 `max_turns` |
| `nim_w28_minimax_strat8` | `minimaxai/minimax-m3.1-flash` | 8/8 | 0.27892 | 3/8 | 1.56M / 82.2% | 1,751s | 7/8 tasks hit NIM 503 exits |
| `nim_qwen4_35b_w25_strat8` | `qwen/qwen4-35b-a3b` | 8/8 | 0.37409 | 6/8 | 3.54M / 76.3% | 1,619s | 0 runner exits; 5 error tails |
| `nim_w29_qwen4_35b_strat8` | `qwen/qwen4-35b-a3b` | 7/8** | 0.19876 | 2/7 | 3.94M / 80.0% | 3,318s | `landscape` 0.8961; `offset` 6 clashes/3.46%/4 unreached, `ordinary` 6/4.21%/2 unreached |

*\*Harbor `results.json` omits vLLM cached-token counts on the local 8B runs.*
*\*\*Stopped before task 8 after NIM 429 limits on tasks 5-7 (`0.17391` across 8 listed). For reference on `strat8`, `baseline0_nim_29` scored `0.21239` (`3/8`, 23.23M in) and `nim_8b5e_29` scored `0.17264` (`3/8`, 6.75M in).*

### 8B ablation sweep on local `Qwen3-8B-AWQ` (29/29 each)

| Variant | Mean | `> 0` | McNemar vs. `w21` |
|---|---:|---:|---:|
| `no_sandbox` (`s=0`) | 0.02409 | 11/29 | `p = 0.3750` |
| `no_ledger` (`l=0, om=0` combined) | 0.01734 | 7/29 | `p = 1.0000` |
| `no_vision` (`v=0`, non-VL model placebo) | 0.01608 | 7/29 | `p = 1.0000` |
| `w21` (full) | 0.01189 | 8/29 | reference |
| `baseline0` (`c=1`, rest `0`) | 0.01123 | 7/29 | `p = 1.0000` |
| `no_pegate` (`pe=0`) | 0.01016 | 6/29 | `p = 0.6875` |
| `no_manifest` (`m=0`) | 0.00732 | 5/29 | `p = 0.4531` |

Every binary comparison in this sweep has `p >= 0.375`. Note that `no_ledger` disables both `FactLedger` and observation masking, and `no_vision` is effectively a placebo on non-VL `Qwen3-8B-AWQ`.

## Verification

Run the 30 offline unit, protocol, and Wave 32-37 regression tests (no Docker or API keys needed):

```bash
python -m pip install -r requirements.txt
python -B -m unittest discover -s tests -v
```

Validate structure and exported artifacts with the official [`ple`](https://github.com/google-research/ple) kit (full Docker `kit check --cancel-test` on this exact Wave 37 candidate should be run in a Docker-enabled Linux environment):

```bash
uv run python -m kit validate ../ple-pareto-pe
uv run python -m kit artifacts ../ple-pareto-pe
uv run python -m kit check ../ple-pareto-pe --cancel-test
```

## Fair-play and artifact provenance

- `submission.yaml` declares `google-cloud/gemini-4-neon` for Stage 2. On `gemini-4`, `harness.py` omits `reasoning_effort` when `effort_override == "DEFAULT"` so the gateway applies its confirmed native `xhigh` default (`770166#3573796`, Dec 21, 2026 UTC). Wave 31-35 hardening adds a `1200s` read timeout, `asyncio.wait_for()`, `finish_reason` and ambiguous `index=None` SSE retry, discarding `finish_reason="length"` turns before history append (worker, L2, forced verdict, and compaction summaries), central `PLE_MAX_TOTAL_TOKENS=94000000` preflight with no `wrapup` bypass, `allowed_tools` enforcement in read-only Layer 2 (marking zero-read `PASS` as `SKIPPED`), finite bounded numeric and crop-box parsing, anchored PE verdicts accepting only end-of-clause negated clean phrases while rejecting contradictory subsequent lines, deliverable-prioritized L1 batching across 81+ files with byte/walk/transport truncation `[L1_UNCHECKED]` reporting, no-replay L1 retries (`run_scripts=0`), unique-temp fresh-only IFC checks, first-valid backup preservation, and restore on mid-repair exceptions (skipping immediately on evaluator WS cancel).
- Zero task-ID branching, zero hardcoded outputs, zero hosted search/code-execution tools, and zero runtime reads of `assets/`, `benchmarks/`, or `artifacts/`.
- **`artifacts/` provenance (per `761330#3567268` on Dec 10, `767407#3573722` and `770166#3573796` on Dec 21, 2026 UTC):** `artifacts/` holds all 29 unmodified `eval/run.py` exports from `nim_8b5e_29` (`nvidia/nemotron-3.5-super-vl-120b-a12b`, dev judge `nvidia/nemotron-3.5-super-vl-120b-a12b`, `manifest.json` commit `d000b7dad386271d3a9d96836e2417ebf1765db7`, which is not in public refs; `21/22` files match public `8b5e1ca`). `trajectory.json` files were cleanly removed (`584` task files / `107.81 MiB`; `587` total / `107.91 MiB` incl. root metadata). `kit artifacts` exits `0`: **24 usable, 5 empty** (`foundation-strategy`, `data-hall-device-takeoff`, `division-26-specifications`, `wind-diaphragm-shear`, `roof-deck-design`).
- **App-fixture disclosure:** No personal Kaggle or API keys exist in this repository. An automated scan and `kit/check.py` `key_lines` flagged two distinct PEM private-key blocks inside four exported `.apps_data/wiki_js/wiki_dump.sql` snapshots (plus hash-like/DB fixtures inside `.apps_data/`). They remain untouched pending private host guidance under Rule B.4(b).

## Repository layout

```text
submission.yaml           # Entry metadata, build/serve commands, model_api, PLE_* flags
serve.py                  # Minimal WebSocket entrypoint (defers Pillow import)
harness.py                # EngineeringAgent loop, SSE recovery, compaction, L2 allowlist
taskbridge.py             # Official protocol bridge copied verbatim from google-research/ple
requirements.txt          # Pinned minimal deps: openai, websockets, pillow, certifi
tools/                    # Task-side manifest, ledger, vision, sandbox, and PE gate modules
tests/                    # 28 offline unit, protocol, and Wave 32-36 regression tests
assets/                   # Cover, thumbnail, and Figures 1-3 (editorial drafting-sheet PNGs)
benchmarks/               # Aggregate public dev metrics JSON (no task prompts or files)
artifacts/                # 29/29 unmodified exports from nim_8b5e_29 (24 usable, 5 empty)
.github/workflows/ci.yml  # Python 3.12 CI: pinned deps, tests, syntax, spec, LF hygiene
CHANGELOG.md              # Wave-by-wave engineering log
AGENTS.md                 # Serve/task container contract
LICENSE                   # Apache 2.0
```
