"""Pillar 1: Pure-stdlib task-container workspace pre-indexer and snapshot diff."""

from __future__ import annotations

import json
import os
import re
from typing import Any

import taskbridge

from tools import exec_output, exec_succeeded, parse_last_json

MAX_MANIFEST_CHARS = 14_000
MAX_SCAN_ENTRIES = 2000
SKIP_DIRS = frozenset({
    ".git",
    "__pycache__",
    "node_modules",
    ".venv",
    "venv",
    ".pytest_cache",
    ".mypy_cache",
    "_ple_runtime",
    "_ple_backup",
})

# Self-contained pure-stdlib probe executed once inside the task container.
TASK_PROBE_SCRIPT = r"""
import json, os, re, shutil, time, zipfile
from xml.etree import ElementTree as ET

t0 = time.monotonic()
max_entries = 2000
max_seconds = 15.0
max_file_parse_bytes = 50 * 1024 * 1024
skip_dirs = {
    ".git", "__pycache__", "node_modules", ".venv", "venv", ".next",
    "dist", ".pytest_cache", ".mypy_cache", ".cache", "_ple_runtime", "_ple_backup",
}
os_roots = {"/", "/bin", "/boot", "/dev", "/etc", "/home", "/lib", "/lib64", "/opt", "/proc", "/root", "/run", "/sbin", "/srv", "/sys", "/tmp", "/usr", "/var"}
cwd_real = os.path.realpath(os.getcwd())
roots_raw = [os.getcwd()]
if os.path.basename(cwd_real) in ("project", "workspace"):
    parent_dir = os.path.dirname(cwd_real)
    if os.path.isdir(os.path.join(parent_dir, "output")):
        roots_raw.append(parent_dir)
if cwd_real in os_roots and os.path.isdir("/filesystem"):
    roots_raw.append("/filesystem")
flag_re = re.compile(
    r"(?i)(?:^|[^a-z0-9])(rev(?:ision)?|addend(?:um|a)?|draft|void|superseded|final|ifc|as[-_]?built)(?:[^a-z0-9]|$)"
)
eng_exts = {".pdf", ".xlsx", ".xlsm", ".csv", ".docx", ".doc", ".ifc", ".dxf", ".dwg", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".eml", ".md", ".txt", ".json"}
roots = []
seen_root_inodes = set()
for r in roots_raw:
    if os.path.isdir(r):
        rp = os.path.realpath(r)
        if rp in os_roots:
            continue
        try:
            st_r = os.stat(r)
            ino_key = (st_r.st_dev, st_r.st_ino) if st_r.st_ino else rp
        except OSError:
            ino_key = rp
        if ino_key not in seen_root_inodes:
            seen_root_inodes.add(ino_key)
            roots.append(r)

entries = []
snapshot = {}
ext_counts = {}
warnings = []
inspected_count = 0
seen_file_inodes = set()
seen_dir_inodes = set()
truncated_walk = False

def inspect_file(path, size, ext):
    info = {}
    if size <= 0 or size > max_file_parse_bytes:
        return info
    try:
        if ext in (".xlsx", ".xlsm"):
            with zipfile.ZipFile(path, "r") as zf:
                if "xl/workbook.xml" in zf.namelist():
                    xml_bytes = zf.read("xl/workbook.xml")[:250000]
                    root = ET.fromstring(xml_bytes)
                    sheets = [el.attrib.get("name", "") for el in root.iter() if el.tag.endswith("sheet")]
                    info["sheets"] = [s for s in sheets if s][:20]
        elif ext == ".docx":
            with zipfile.ZipFile(path, "r") as zf:
                if "word/document.xml" in zf.namelist():
                    xml_bytes = zf.read("word/document.xml")[:300000]
                    root = ET.fromstring(xml_bytes)
                    texts = [t.text.strip() for t in root.iter() if t.tag.endswith("}t") and t.text and t.text.strip()]
                    if texts:
                        info["preview"] = " | ".join(texts[:8])[:200]
        elif ext == ".pdf":
            with open(path, "rb") as f:
                head = f.read(524288)
                if size > 524288:
                    f.seek(max(0, size - 524288))
                    tail = f.read(524288)
                else:
                    tail = b""
            cnt = len(re.findall(rb"/Type\s*/Page\b", head + tail))
            if cnt:
                info["est_pages"] = cnt
        elif ext == ".ifc":
            with open(path, "rb") as f:
                chunk = f.read(65536).decode("utf-8", "ignore")
            m = re.search(r"FILE_SCHEMA\s*\(\s*\('([^']+)'", chunk)
            if m:
                info["schema"] = m.group(1)
        elif ext == ".dxf":
            with open(path, "rb") as f:
                chunk = f.read(131072).decode("utf-8", "ignore")
            m = re.search(r"\$INSUNITS\s+\d+\s+(\d+)", chunk)
            if m:
                info["insunits"] = m.group(1)
        elif ext == ".dwg":
            with open(path, "rb") as f:
                hdr = f.read(16).decode("ascii", "ignore")
            info["hdr"] = hdr[:6]
            conv = shutil.which("dwg2dxf") or shutil.which("ODAFileConverter")
            info["converter"] = os.path.basename(conv) if conv else None
        elif ext in (".eml", ".html", ".htm"):
            with open(path, "rb") as f:
                chunk = f.read(32768).decode("utf-8", "ignore")
            if ext == ".eml":
                m = re.search(r"(?im)^Subject:\s*(.+)$", chunk)
            else:
                m = re.search(r"(?is)<title>\s*(.+?)\s*</title>", chunk)
            if m:
                info["title"] = m.group(1).strip()[:120]
        elif ext == ".zip":
            with zipfile.ZipFile(path, "r") as zf:
                info["members"] = zf.namelist()[:15]
    except Exception as exc:
        info["err"] = type(exc).__name__
    return info

for root in roots:
    for dirpath, dirnames, filenames in os.walk(root):
        try:
            st_d = os.stat(dirpath)
            d_key = (st_d.st_dev, st_d.st_ino) if st_d.st_ino else os.path.realpath(dirpath)
            if d_key in seen_dir_inodes:
                dirnames[:] = []
                continue
            seen_dir_inodes.add(d_key)
        except OSError:
            pass
        dirnames[:] = sorted(d for d in dirnames if d not in skip_dirs and not d.startswith("."))
        if time.monotonic() - t0 > max_seconds or len(entries) >= max_entries:
            truncated_walk = True
            break
        for fn in sorted(filenames):
            if fn.startswith("."):
                continue
            full = os.path.join(dirpath, fn)
            try:
                st = os.lstat(full)
                ino_k = (st.st_dev, st.st_ino) if st.st_ino else full
                if ino_k in seen_file_inodes:
                    continue
                seen_file_inodes.add(ino_k)
                size = int(st.st_size)
                mtime_ns = int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))
            except OSError:
                continue
            ext = os.path.splitext(fn)[1].lower()
            ext_counts[ext or "<none>"] = ext_counts.get(ext or "<none>", 0) + 1
            snapshot[full] = {"size": size, "mtime_ns": mtime_ns}
            flags = sorted({m.group(1).lower() for m in flag_re.finditer(fn)})
            if flags:
                warnings.append({"path": full, "flags": flags})
            rec = {"path": full, "size": size, "ext": ext}
            if flags:
                rec["flags"] = flags
            if (ext in eng_exts or flags) and inspected_count < 250 and (time.monotonic() - t0) < (max_seconds * 0.8):
                meta = inspect_file(full, size, ext)
                if meta:
                    rec["meta"] = meta
                inspected_count += 1
            entries.append(rec)
            if len(entries) >= max_entries:
                truncated_walk = True
                break
    if truncated_walk:
        break

tools_avail = {
    name: bool(shutil.which(name))
    for name in ("python3", "pdftoppm", "pdftotext", "pdfinfo", "soffice", "gs", "dwg2dxf")
}
# Persist full baseline snapshot inside task runtime dir so L1 diff never hits 100 KB exec cap.
try:
    os.makedirs("/tmp/_ple_runtime", exist_ok=True)
    with open("/tmp/_ple_runtime/baseline_snapshot.json", "w", encoding="utf-8") as sf:
        json.dump(snapshot, sf, separators=(",", ":"))
except Exception:
    pass

# Keep stdout strictly under 60 KB (well below 100 KB evaluator exec output cap).
flagged = [e for e in entries if e.get("flags")]
eng_entries = [e for e in entries if not e.get("flags") and e.get("ext") in eng_exts]
other_entries = [e for e in entries if not e.get("flags") and e.get("ext") not in eng_exts]
prioritized = (flagged + eng_entries + other_entries)[:300]

out = {
    "roots": roots,
    "total_files": len(entries),
    "truncated": truncated_walk,
    "ext_counts": ext_counts,
    "tools_avail": tools_avail,
    "warnings": warnings[:80],
    "entries": prioritized,
    "ms": int((time.monotonic() - t0) * 1000),
}
payload = json.dumps(out, separators=(",", ":"))
while len(payload) > 60_000 and len(out["entries"]) > 20:
    out["entries"] = out["entries"][: len(out["entries"]) // 2]
    out["truncated"] = True
    payload = json.dumps(out, separators=(",", ":"))
print(payload)
"""


def format_manifest_summary(raw: dict[str, Any], max_chars: int = MAX_MANIFEST_CHARS) -> str:
    """Format workspace manifest compactly with deterministic truncation."""
    roots = raw.get("roots") or []
    ext_counts = raw.get("ext_counts") or {}
    tools_avail = raw.get("tools_avail") or {}
    warnings = raw.get("warnings") or []
    entries = list(raw.get("entries") or [])

    avail_list = [k for k, v in sorted(tools_avail.items()) if v]
    ext_str = ", ".join(f"{k}:{v}" for k, v in sorted(ext_counts.items(), key=lambda kv: (-kv[1], kv[0])))

    lines = [
        "<workspace_index>",
        f"roots={roots} total_files={raw.get('total_files', len(entries))} truncated={bool(raw.get('truncated'))} scan_ms={raw.get('ms', 0)}",
        f"extensions: {ext_str}",
        f"task_cli_tools: {', '.join(avail_list) or 'none'}",
    ]
    if warnings:
        lines.append("revision_or_status_flags (verify governing issue before relying):")
        for w in warnings[:40]:
            lines.append(f"  ! {w.get('path')} [{','.join(w.get('flags') or [])}]")

    # Prioritize flagged entries and shallow paths first.
    entries_sorted = sorted(
        entries,
        key=lambda e: (0 if e.get("flags") else 1, e.get("path", "").count("/"), e.get("path", "")),
    )

    lines.append("files:")
    header = "\n".join(lines)
    budget = max(512, max_chars - len(header) - 64)
    body: list[str] = []
    used = 0
    omitted = 0
    for rec in entries_sorted:
        meta = rec.get("meta")
        meta_s = f" {json.dumps(meta, separators=(',', ':'))}" if meta else ""
        if len(meta_s) > 220:
            meta_s = meta_s[:217] + "..."
        line = f"  {rec.get('path')} ({rec.get('size', 0)}B){meta_s}"
        if used + len(line) + 1 > budget:
            omitted += 1
            continue
        body.append(line)
        used += len(line) + 1

    if omitted:
        body.append(f"  ... ({omitted} additional files omitted; inspect with bash if needed)")
    body.append("</workspace_index>")
    text = header + "\n" + "\n".join(body)
    if len(text) > max_chars:
        text = text[: max_chars - 24] + "\n</workspace_index>"
    return text


async def build_workspace_manifest(
    session: taskbridge.Session,
    timeout_sec: int = 90,
) -> tuple[str, dict[str, dict[str, int]], dict[str, Any]]:
    """Run stdlib workspace scan inside the task container and return summary, snapshot, stats."""
    cmd = "python3 - <<'__PLE_MANIFEST_EOF__'\n" + TASK_PROBE_SCRIPT + "\n__PLE_MANIFEST_EOF__\n"
    res = await session.exec(cmd, timeout_sec=max(5, timeout_sec))
    if not exec_succeeded(res):
        err = (exec_output(res) or ("manifest timed out" if res.get("timed_out") else "manifest failed"))[:400]
        return "", {}, {"ok": False, "error": err}
    try:
        parsed = parse_last_json(exec_output(res), dict)
    except Exception as exc:
        return "", {}, {"ok": False, "error": f"json parse error: {exc}"}

    snapshot = parsed.get("snapshot") or {}
    summary = format_manifest_summary(parsed)
    ext_counts = parsed.get("ext_counts") or {}
    pdf_count = sum(v for k, v in ext_counts.items() if k == ".pdf")
    xlsx_count = sum(v for k, v in ext_counts.items() if k in (".xlsx", ".xlsm", ".csv"))
    cad_count = sum(v for k, v in ext_counts.items() if k in (".ifc", ".dxf", ".dwg"))
    stats = {
        "ok": True,
        "files": parsed.get("total_files", 0),
        "pdfs": pdf_count,
        "xlsx": xlsx_count,
        "cad": cad_count,
        "warnings": len(parsed.get("warnings") or []),
        "ms": parsed.get("ms", 0),
    }
    return summary, snapshot, stats


def diff_snapshot(
    before: dict[str, dict[str, int]],
    after: dict[str, dict[str, int]],
) -> list[str]:
    """Return paths added or modified relative to Turn-0 baseline snapshot."""
    if not after:
        return []
    changed: list[str] = []
    for path, meta in sorted(after.items()):
        if "/_ple_" in path or "/.apps_data/" in path or "/__pycache__/" in path:
            continue
        prev = before.get(path)
        if prev is None or prev.get("size") != meta.get("size") or prev.get("mtime_ns") != meta.get("mtime_ns"):
            changed.append(path)
    return changed
