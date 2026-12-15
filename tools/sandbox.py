"""Pillar 4: Task-side engineering helpers (`eng_helpers.py`) with stdlib fallbacks."""

from __future__ import annotations

import taskbridge

from tools import exec_succeeded

ENG_HELPERS_PATH = "/tmp/_ple_runtime/eng_helpers.py"

ENG_HELPERS_SOURCE = r'''"""Task-side engineering calculation, unit conversion, and deliverable audit helpers."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import uuid
import zipfile
from xml.etree import ElementTree as ET

_UNIT_SCALE_SI = {
    # Length -> m
    "m": ("len", 1.0),
    "mm": ("len", 1e-3),
    "cm": ("len", 1e-2),
    "km": ("len", 1e3),
    "in": ("len", 0.0254),
    "ft": ("len", 0.3048),
    "yd": ("len", 0.9144),
    # Area -> m^2
    "m2": ("area", 1.0),
    "m^2": ("area", 1.0),
    "ft2": ("area", 0.09290304),
    "ft^2": ("area", 0.09290304),
    "in2": ("area", 0.00064516),
    # Pressure -> Pa
    "pa": ("press", 1.0),
    "kpa": ("press", 1e3),
    "mpa": ("press", 1e6),
    "bar": ("press", 1e5),
    "psi": ("press", 6894.757293168361),
    "ksi": ("press", 6894757.293168361),
    "psf": ("press", 47.88025898033584),
    "inwc": ("press", 249.08891),
    # Force -> N
    "n": ("force", 1.0),
    "kn": ("force", 1e3),
    "lbf": ("force", 4.4482216152605),
    "kip": ("force", 4448.2216152605),
    # Power -> W
    "w": ("power", 1.0),
    "kw": ("power", 1e3),
    "mw": ("power", 1e6),
    "btu/h": ("power", 0.29307107),
    "btuh": ("power", 0.29307107),
    "ton_ref": ("power", 3516.852842),
    "hp": ("power", 745.699872),
    # Volumetric flow -> m^3/s
    "m3/s": ("flow", 1.0),
    "l/s": ("flow", 1e-3),
    "cfm": ("flow", 0.0004719474432),
    "gpm": ("flow", 6.30901964e-5),
    # Electrical & Energy / Mass / Time
    "v": ("volt", 1.0),
    "mv": ("volt", 1e-3),
    "kv": ("volt", 1e3),
    "a": ("amp", 1.0),
    "ma": ("amp", 1e-3),
    "ka": ("amp", 1e3),
    "va": ("app_power", 1.0),
    "kva": ("app_power", 1e3),
    "mva": ("app_power", 1e6),
    "ohm": ("res", 1.0),
    "mohm": ("res", 1e-3),
    "kohm": ("res", 1e3),
    "j": ("energy", 1.0),
    "kj": ("energy", 1e3),
    "mj": ("energy", 1e6),
    "wh": ("energy", 3600.0),
    "kwh": ("energy", 3.6e6),
    "mwh": ("energy", 3.6e9),
    "btu": ("energy", 1055.05585262),
    "therm": ("energy", 1.05505585262e8),
    "kg": ("mass", 1.0),
    "g": ("mass", 1e-3),
    "lbm": ("mass", 0.45359237),
    "lb": ("mass", 0.45359237),
    "ton": ("mass", 907.18474),
    "tonne": ("mass", 1000.0),
    "s": ("time", 1.0),
    "min": ("time", 60.0),
    "hr": ("time", 3600.0),
    "h": ("time", 3600.0),
}

_XLSX_ERR_TOKENS = ("#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#N/A", "#NUM!", "#NULL!", "#ERROR!")


def ureg():
    """Return pint.UnitRegistry() if installed in task container, else None."""
    try:
        import pint  # type: ignore

        return pint.UnitRegistry()
    except ImportError:
        return None


def convert(value: float, src_unit: str, dst_unit: str) -> float:
    """Convert value between units using pint when available, else built-in factors."""
    reg = ureg()
    if reg is not None:
        return float(reg.Quantity(value, src_unit).to(dst_unit).magnitude)
    s_key = src_unit.strip().lower().replace(" ", "")
    d_key = dst_unit.strip().lower().replace(" ", "")
    if s_key in _UNIT_SCALE_SI and d_key in _UNIT_SCALE_SI:
        s_dim, s_mul = _UNIT_SCALE_SI[s_key]
        d_dim, d_mul = _UNIT_SCALE_SI[d_key]
        if s_dim != d_dim:
            raise ValueError(f"Dimension mismatch: {src_unit} ({s_dim}) vs {dst_unit} ({d_dim})")
        return float(value) * s_mul / d_mul
    raise ImportError(f"pint unavailable and fallback missing unit pair {src_unit} -> {dst_unit}")


def to_si(value: float, unit: str) -> tuple[float, str]:
    """Convert value to coherent base SI unit using pint when available, else built-in factors."""
    reg = ureg()
    if reg is not None:
        q = reg.Quantity(value, unit).to_base_units()
        return float(q.magnitude), str(q.units)
    key = unit.strip().lower().replace(" ", "")
    si_names = {
        "len": "m",
        "area": "m^2",
        "press": "Pa",
        "force": "N",
        "power": "W",
        "flow": "m^3/s",
        "volt": "V",
        "amp": "A",
        "app_power": "VA",
        "res": "ohm",
        "energy": "J",
        "mass": "kg",
        "time": "s",
    }
    if key in _UNIT_SCALE_SI:
        dim, mul = _UNIT_SCALE_SI[key]
        return float(value) * mul, si_names[dim]
    raise ImportError(f"pint unavailable and fallback missing SI base mapping for {unit}")


def _scan_xlsx_openpyxl(path: str) -> dict:
    import openpyxl  # type: ignore

    wb_val = openpyxl.load_workbook(path, data_only=True, read_only=True)
    wb_frm = openpyxl.load_workbook(path, data_only=False, read_only=True)
    errors = []
    uncached_formulas = []
    formula_count = 0
    try:
        for name in wb_frm.sheetnames:
            ws_f = wb_frm[name]
            ws_v = wb_val[name]
            for row_f, row_v in zip(ws_f.iter_rows(values_only=False), ws_v.iter_rows(values_only=True)):
                for cell_f, val_v in zip(row_f, row_v):
                    raw_f = cell_f.value
                    coord = getattr(cell_f, "coordinate", "")
                    if isinstance(raw_f, str) and raw_f.startswith("="):
                        formula_count += 1
                        if val_v is None:
                            uncached_formulas.append(f"{name}!{coord}")
                    if isinstance(val_v, str) and any(tok in val_v for tok in _XLSX_ERR_TOKENS):
                        errors.append({"cell": f"{name}!{coord}", "value": val_v})
                    if isinstance(raw_f, str) and not raw_f.startswith("=") and any(tok in raw_f for tok in _XLSX_ERR_TOKENS):
                        errors.append({"cell": f"{name}!{coord}", "value": raw_f})
        sheets = list(wb_frm.sheetnames)
    finally:
        wb_val.close()
        wb_frm.close()
    return {
        "ok": len(errors) == 0,
        "engine": "openpyxl",
        "sheets": sheets,
        "formula_count": formula_count,
        "errors": errors[:50],
        "uncached_formulas": uncached_formulas[:50],
    }


def _scan_xlsx_stdlib(path: str) -> dict:
    errors = []
    sheets = []
    formula_count = 0
    with zipfile.ZipFile(path, "r") as zf:
        names = zf.namelist()
        if "xl/workbook.xml" in names:
            root = ET.fromstring(zf.read("xl/workbook.xml"))
            sheets = [el.attrib.get("name", "") for el in root.iter() if el.tag.endswith("sheet")]
        for member in names:
            if member.startswith("xl/worksheets/sheet") and member.endswith(".xml"):
                text = zf.read(member).decode("utf-8", "ignore")
                formula_count += text.count("<f>") + text.count("<f ")
                for tok in _XLSX_ERR_TOKENS:
                    if tok in text:
                        errors.append({"cell": member, "value": tok})
    return {
        "ok": len(errors) == 0,
        "engine": "stdlib_xml",
        "sheets": sheets,
        "formula_count": formula_count,
        "errors": errors[:50],
        "uncached_formulas": [],
    }


def audit_xlsx(path: str, recalc: bool = False, timeout_sec: int = 90) -> dict:
    """Audit workbook formulas/errors, optionally recalculating safely in an isolated /tmp copy."""
    if not os.path.isfile(path):
        return {"ok": False, "error": f"file not found: {path}"}
    target = path
    tmp_dir = None
    recalc_used = False
    try:
        if recalc:
            soffice = shutil.which("soffice")
            if soffice:
                tmp_dir = tempfile.mkdtemp(prefix="ple_lo_")
                prof_dir = os.path.join(tmp_dir, "profile")
                out_dir = os.path.join(tmp_dir, "out")
                os.makedirs(prof_dir, exist_ok=True)
                os.makedirs(out_dir, exist_ok=True)
                src_copy = os.path.join(tmp_dir, os.path.basename(path))
                shutil.copy2(path, src_copy)
                env = dict(os.environ)
                env["HOME"] = tmp_dir
                proc = subprocess.run(
                    [
                        soffice,
                        "--headless",
                        "--norestore",
                        "--nolockcheck",
                        f"-env:UserInstallation=file://{prof_dir}",
                        "--convert-to",
                        "xlsx",
                        "--outdir",
                        out_dir,
                        src_copy,
                    ],
                    capture_output=True,
                    text=True,
                    timeout=timeout_sec,
                    env=env,
                )
                converted = os.path.join(out_dir, os.path.splitext(os.path.basename(path))[0] + ".xlsx")
                if proc.returncode == 0 and os.path.isfile(converted):
                    target = converted
                    recalc_used = True
        try:
            res = _scan_xlsx_openpyxl(target)
        except ImportError:
            res = _scan_xlsx_stdlib(target)
        res["recalc_used"] = recalc_used
        res["path"] = path
        return res
    finally:
        if tmp_dir and os.path.isdir(tmp_dir):
            shutil.rmtree(tmp_dir, ignore_errors=True)


def audit_docx(path: str) -> dict:
    """Verify DOCX archive validity and extract non-empty text statistics."""
    if not os.path.isfile(path):
        return {"ok": False, "error": f"file not found: {path}"}
    try:
        with zipfile.ZipFile(path, "r") as zf:
            if "word/document.xml" not in zf.namelist():
                return {"ok": False, "path": path, "error": "missing word/document.xml"}
            root = ET.fromstring(zf.read("word/document.xml"))
            paras = [t.text.strip() for t in root.iter() if t.tag.endswith("}t") and t.text and t.text.strip()]
            words = sum(len(p.split()) for p in paras)
            return {"ok": words > 0, "path": path, "text_nodes": len(paras), "word_count": words}
    except Exception as exc:
        return {"ok": False, "path": path, "error": f"{type(exc).__name__}: {exc}"}


def audit_ifc_summary(path: str, max_bytes: int = 4 * 1024 * 1024) -> dict:
    """Fast regex/line audit for IFC schema and key spatial/MEP entity counts."""
    if not os.path.isfile(path):
        return {"ok": False, "error": f"file not found: {path}"}
    with open(path, "rb") as f:
        text = f.read(max_bytes).decode("utf-8", "ignore")
    schema_m = re.search(r"FILE_SCHEMA\s*\(\s*\('([^']+)'", text)
    counts = {}
    for ent in ("IFCPROJECT", "IFCBUILDINGSTOREY", "IFCWALL", "IFCSLAB", "IFCBEAM", "IFCCOLUMN", "IFCDUCTSEGMENT", "IFCPIPESEGMENT", "IFCCABLESEGMENT"):
        c = len(re.findall(r"=\s*" + ent + r"\b", text, flags=re.I))
        if c:
            counts[ent] = c
    return {"ok": bool(schema_m), "path": path, "schema": schema_m.group(1) if schema_m else None, "sampled_entities": counts}
'''

SANDBOX_PROMPT_NOTE = (
    "\nEngineering Sandbox Helpers (`eng_helpers.py` staged at `/tmp/_ple_runtime/eng_helpers.py`):\n"
    "- Never do mental unit conversions or skip workbook validation. Inside `bash`, run:\n"
    "  `python3 -c \"import sys; sys.path.insert(0, '/tmp/_ple_runtime'); import eng_helpers as eh; ...\"`\n"
    "- Available helpers: `eh.to_si(val, unit)`, `eh.convert(val, src_unit, dst_unit)`, "
    "`eh.audit_xlsx(path, recalc=True)`, `eh.audit_docx(path)`, `eh.audit_ifc_summary(path)`."
)


async def stage_eng_helpers(session: taskbridge.Session) -> bool:
    """Stage eng_helpers.py cleanly in task container scratch."""
    res = await session.exec("mkdir -p /tmp/_ple_runtime", timeout_sec=15)
    if not exec_succeeded(res):
        return False
    await session.write_file(ENG_HELPERS_PATH, ENG_HELPERS_SOURCE)
    return True
