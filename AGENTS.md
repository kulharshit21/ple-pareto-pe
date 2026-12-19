# Agent Runtime Contract (`my-ple-harness`)

1. **Container Split:**
   - `/opt/harness/venv` (read-only serve container, `debian:bookworm`, 2 CPUs, 4 GiB RAM, 512 PIDs) runs `serve.py`, `harness.py`, `taskbridge.py`, and `tools/*.py` using strictly `openai`, `websockets`, `pillow`, and `certifi`.
   - All shell probes, cropped PDF rasterization, `eng_helpers.py` unit/XLSX/DOCX/IFC verification, and file mutations execute inside the **offline task container** via `taskbridge.Session.exec` / `read_file` / `write_file`.
2. **Protocol & Deadline Invariants:**
   - `serve.py` delegates exclusively to `taskbridge.run(solve)` — never emit raw `done` frames manually or suppress `taskbridge.Cancelled` / `asyncio.CancelledError`.
   - Update `session.final_message` on streaming progress and every worker milestone.
   - Use `os.environ["MODEL_NAME"]` for every LLM call (worker, compaction summarizer, PE reviewer). Never enable hosted web search or provider code execution.
3. **Secret Hygiene:**
   - Never commit `.env*`, `*kaggle*.json`, `*.key`, API credentials, or manual files under `artifacts/`.
   - Keep LF line endings (`.gitattributes`), zero symlinks, and zero Git LFS.
