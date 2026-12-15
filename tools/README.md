# `my-ple-harness/tools`

## Contracts & Exports
- `manifest.py`: Exports `TASK_PROBE_SCRIPT`, `build_workspace_manifest(session, timeout_sec)`, `format_manifest_summary(...)`, and `diff_snapshot(before, after)`. Pure-stdlib task scan across `workdir`, `/app`, and `/filesystem` (`<= 14,000` chars).
- `ledger.py`: Exports `MANAGE_FACTS_SCHEMA`, `MANAGE_FACTS_LIST_SCHEMA`, and per-session in-memory `FactLedger` (`record` / `update` / `list` with `kind` & `status` tracking).
- `vision.py`: Exports `VIEW_IMAGE_SCHEMA`, `VIEW_PDF_SCHEMA`, `inspect_image_tool(...)`, `inspect_pdf_tool(...)`, `normalize_image_bytes(...)`, `prune_old_images(...)`, and `strip_all_images(...)`. Enforces `<= 3.5 MB` PNG / `<= 2048 px` bounds and `MAX_IMAGE_PIXELS` limits.
- `sandbox.py`: Exports `ENG_HELPERS_SOURCE`, `SANDBOX_PROMPT_NOTE`, and `stage_eng_helpers(session)` deploying `/tmp/_ple_runtime/eng_helpers.py` (`to_si`, `convert`, `audit_xlsx` with isolated LibreOffice copy mode, `audit_docx`, `audit_ifc_summary`).
- `pe_gate.py`: Exports `PE_SYSTEM_PROMPT`, `parse_pe_verdict`, `filter_readonly_mcp_tools`, `collect_snapshot`, `backup_deliverables`, `restore_zero_byte_deliverables`, and `run_layer1_audit`.

## Invariants
- All task-side scripts degrade cleanly to Python stdlib when optional binaries (`pdftoppm`, `soffice`, `pint`, `openpyxl`, `fitz`) are absent.
- `vision.py` imports `PIL.Image` lazily inside `asyncio.Semaphore(1)` so startup never blocks or spikes serve RAM.
