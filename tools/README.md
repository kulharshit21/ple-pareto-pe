# `my-ple-harness/tools`

## Contracts & Exports
- `__init__.py`: Shared `taskbridge.Session.exec()` helpers (`exec_succeeded`, `exec_output`, `parse_last_json`) enforcing the exact `{"exit_code", "output", "truncated", "timed_out"}` wire schema.
- `manifest.py`: Exports `TASK_PROBE_SCRIPT`, `build_workspace_manifest(session, timeout_sec)`, `format_manifest_summary(...)`, and `diff_snapshot(before, after)`. Pure-stdlib task scan scoped strictly to `os.getcwd()` (`<= 14,000` chars), excluding OS roots.
- `ledger.py`: Exports `MANAGE_FACTS_SCHEMA`, `MANAGE_FACTS_LIST_SCHEMA`, `FactLedger` (pinned provenance `value`, `unit`, `source_file`, `code_clause`), `ObservationStore`, and `mask_observations_batch(...)` (`>= 8,000`-char two-pass gate + 3-turn debug shield + `obs://<id>` retrieval).
- `vision.py`: Exports `VIEW_IMAGE_SCHEMA`, `VIEW_PDF_SCHEMA`, `NON_VISION_HINTS`, `is_vision_capable(...)`, `inspect_image_tool(...)`, `inspect_pdf_tool(...)`, `normalize_image_bytes(...)`, `prune_old_images(...)`, and `strip_all_images(...)`. Enforces `<= 3.5 MiB` PNG / `<= 2048 px` bounds and `MAX_IMAGE_PIXELS` limits.
- `sandbox.py`: Exports `ENG_HELPERS_SOURCE`, `SANDBOX_PROMPT_NOTE`, `extract_readable_file(...)` (pure-stdlib `.docx`/`.xlsx`/`.xlsm`/`.pptx` XML reader), and `stage_eng_helpers(session)` deploying `/tmp/_ple_runtime/eng_helpers.py` (`to_si`, `convert`, `audit_xlsx` with isolated LibreOffice copy mode, `audit_docx`, `audit_ifc_summary`, `audit_ifc_topology` BFS, `grep_workspace`).
- `pe_gate.py`: Exports `PE_SYSTEM_PROMPT`, `parse_pe_verdict` (handles Markdown `**PASS**`/`**FAIL:**`), `filter_readonly_mcp_tools`, `collect_snapshot`, `backup_deliverables`, `restore_zero_byte_deliverables`, and `run_layer1_audit` (`.xlsx` recalc, PDF headers, `,234,567` USD check, `ezdxf.audit()`, `ifcopenshell.validate(..., express_rules=True)` + `IFC4` schema check + `IfcApplication.UR2`/`IfcDotProduct` tips + 3D rack/cross-MEP AABB clash + `>2.5m` equipment proximity, `.zip` flatness/completeness, and `eng_helpers` deliverable-import ban).

## Invariants
- All task-side scripts degrade cleanly to Python stdlib when optional binaries (`pdftoppm`, `soffice`, `pint`, `openpyxl`, `fitz`, `ifcopenshell`) are absent.
- `vision.py` imports `PIL.Image` lazily inside `asyncio.Semaphore(1)` so startup never blocks or spikes serve RAM.
