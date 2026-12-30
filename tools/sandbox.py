"""Pillar 4: Task-side engineering helpers (`eng_helpers.py`) with stdlib fallbacks."""

from __future__ import annotations

import io
import json
import os
import re
import unicodedata
import zipfile
from xml.etree import ElementTree as ET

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

_XLSX_ERR_TOKENS = ("#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#N/A", "#NUM!", "#NULL!", "#ERROR!", "#SPILL!", "#CALC!")

_TEMP_ALIASES = {
    "c": "c", "degc": "c", "°c": "c", "celsius": "c",
    "f": "f", "degf": "f", "°f": "f", "fahrenheit": "f",
    "k": "k", "kelvin": "k",
    "r": "r", "degr": "r", "rankine": "r",
}


def _to_kelvin(val: float, tkey: str) -> float:
    if tkey == "k":
        return float(val)
    if tkey == "c":
        return float(val) + 273.15
    if tkey == "f":
        return (float(val) - 32.0) * (5.0 / 9.0) + 273.15
    if tkey == "r":
        return float(val) * (5.0 / 9.0)
    raise ValueError(f"Unknown temperature unit: {tkey}")


def _from_kelvin(kval: float, tkey: str) -> float:
    if tkey == "k":
        return float(kval)
    if tkey == "c":
        return float(kval) - 273.15
    if tkey == "f":
        return (float(kval) - 273.15) * (9.0 / 5.0) + 32.0
    if tkey == "r":
        return float(kval) * (9.0 / 5.0)
    raise ValueError(f"Unknown temperature unit: {tkey}")


def ureg():
    """Return pint.UnitRegistry() if installed in task container, else None."""
    try:
        import pint  # type: ignore

        return pint.UnitRegistry()
    except ImportError:
        return None


def convert(value: float, src_unit: str, dst_unit: str) -> float:
    """Convert value between units using pint when available, else built-in factors & temperatures."""
    s_key = src_unit.strip().lower().replace(" ", "")
    d_key = dst_unit.strip().lower().replace(" ", "")
    if s_key in _TEMP_ALIASES and d_key in _TEMP_ALIASES:
        return _from_kelvin(_to_kelvin(value, _TEMP_ALIASES[s_key]), _TEMP_ALIASES[d_key])
    reg = ureg()
    if reg is not None:
        return float(reg.Quantity(value, src_unit).to(dst_unit).magnitude)
    if s_key in _UNIT_SCALE_SI and d_key in _UNIT_SCALE_SI:
        s_dim, s_mul = _UNIT_SCALE_SI[s_key]
        d_dim, d_mul = _UNIT_SCALE_SI[d_key]
        if s_dim != d_dim:
            raise ValueError(f"Dimension mismatch: {src_unit} ({s_dim}) vs {dst_unit} ({d_dim})")
        return float(value) * s_mul / d_mul
    raise ImportError(f"pint unavailable and fallback missing unit pair {src_unit} -> {dst_unit}")


def to_si(value: float, unit: str) -> tuple[float, str]:
    """Convert value to coherent base SI unit using pint when available, else built-in factors."""
    key = unit.strip().lower().replace(" ", "")
    if key in _TEMP_ALIASES:
        return _to_kelvin(value, _TEMP_ALIASES[key]), "K"
    reg = ureg()
    if reg is not None:
        q = reg.Quantity(value, unit).to_base_units()
        return float(q.magnitude), str(q.units)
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


def _collect_ifc_boxes(model, types, max_sec: float = 8.0, limit: int = 600):
    """Extract deduplicated world-coordinate AABB triples for requested IFC types."""
    import time as _time
    import ifcopenshell.geom as _ig  # type: ignore

    g_set = _ig.settings()
    try:
        g_set.set("use-world-coords", True)
    except Exception:
        g_set.set(g_set.USE_WORLD_COORDS, True)
    t0 = _time.monotonic()
    boxes = []
    seen = set()
    for tp in types:
        for el in model.by_type(tp):
            eid = el.id()
            if eid in seen:
                continue
            seen.add(eid)
            if _time.monotonic() - t0 > max_sec or len(boxes) >= limit:
                return boxes
            try:
                sh = _ig.create_shape(g_set, el)
                vs = sh.geometry.verts
                if not vs or len(vs) < 3:
                    continue
                vx, vy, vz = vs[0::3], vs[1::3], vs[2::3]
                nm = getattr(el, "Name", None) or el.is_a()
                boxes.append((eid, nm, el.is_a(), (min(vx), max(vx), min(vy), max(vy), min(vz), max(vz))))
            except Exception:
                pass
    return boxes


def _aabbs_overlap(b1: tuple, b2: tuple, tol: float = 0.01) -> bool:
    return (
        b1[0] + tol < b2[1]
        and b2[0] + tol < b1[1]
        and b1[2] + tol < b2[3]
        and b2[2] + tol < b1[3]
        and b1[4] + tol < b2[5]
        and b2[4] + tol < b1[5]
    )


def audit_ifc_summary(path: str, max_bytes: int = 4 * 1024 * 1024) -> dict:
    """Audit IFC schema, key entities, and full EXPRESS validation when ifcopenshell is installed."""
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
    out = {"ok": bool(schema_m), "path": path, "schema": schema_m.group(1) if schema_m else None, "sampled_entities": counts}
    try:
        import ifcopenshell  # type: ignore
        import ifcopenshell.validate  # type: ignore
        model = ifcopenshell.open(path)
        jlog = ifcopenshell.validate.json_logger()
        ifcopenshell.validate.validate(model, jlog, express_rules=True)
        stmts = getattr(jlog, "statements", None) or []
        out["express_valid"] = len(stmts) == 0
        out["express_error_count"] = len(stmts)
        if stmts:
            out["ok"] = False
            out["express_sample_errors"] = [
                str(s.get("message") if isinstance(s, dict) else s).replace("\n", " ")[:220]
                for s in stmts[:5]
            ]
        # Extract unit scale, storey elevations, and placement/3D AABB overlap telemetry
        try:
            import ifcopenshell.util.unit as _iu  # type: ignore
            import ifcopenshell.util.placement as _ip  # type: ignore
            unit_m = float(_iu.calculate_unit_scale(model) or 1.0)
            out["unit_scale_to_m"] = unit_m
            out["storeys"] = [
                {"name": getattr(s, "Name", None), "elevation_raw": float(getattr(s, "Elevation", 0.0) or 0.0)}
                for s in model.by_type("IfcBuildingStorey")
            ]
            def _pts_bounds(types):
                xs, ys, zs = [], [], []
                for tp in types:
                    for el in model.by_type(tp):
                        plc = getattr(el, "ObjectPlacement", None)
                        if plc is None:
                            continue
                        try:
                            mat = _ip.get_local_placement(plc)
                            xs.append(float(mat[0][3]) * unit_m)
                            ys.append(float(mat[1][3]) * unit_m)
                            zs.append(float(mat[2][3]) * unit_m)
                        except Exception:
                            pass
                if not xs:
                    return None
                return [round(min(xs), 3), round(max(xs), 3), round(min(ys), 3), round(max(ys), 3), round(min(zs), 3), round(max(zs), 3)]
            s_strict = (
                "IfcColumn", "IfcBeam", "IfcFurniture", "IfcFurnishingElement",
                "IfcBuildingElementProxy", "IfcElectricDistributionBoard",
                "IfcUnitaryEquipment", "IfcEnergyConversionDevice",
                "IfcFlowMovingDevice", "IfcFlowStorageDevice",
            )
            m_segs = ("IfcFlowSegment", "IfcPipeSegment", "IfcCableCarrierSegment", "IfcDuctSegment")
            out["structure_origin_bbox_m"] = _pts_bounds(s_strict + ("IfcSlab", "IfcWall"))
            out["mep_origin_bbox_m"] = _pts_bounds(m_segs)
            try:
                sb = _collect_ifc_boxes(model, s_strict)
                mb = _collect_ifc_boxes(model, m_segs)
                clashes = []
                for _eid, mn, _mt, abox in mb:
                    for _seid, sn, _st, bbox in sb:
                        if _aabbs_overlap(abox, bbox, 0.01):
                            clashes.append(f"{mn} x {sn}")
                            if len(clashes) >= 12:
                                break
                    if len(clashes) >= 12:
                        break
                cross = []
                for i in range(len(mb)):
                    _id1, n1, t1, b1 = mb[i]
                    tag1 = re.split(r"[-_0-9:\s]+", n1.lower())[0]
                    for j in range(i + 1, len(mb)):
                        _id2, n2, t2, b2 = mb[j]
                        tag2 = re.split(r"[-_0-9:\s]+", n2.lower())[0]
                        if t1 == t2 and (not tag1 or not tag2 or len(tag1) <= 2 or len(tag2) <= 2 or tag1 == tag2):
                            continue
                        if _aabbs_overlap(b1, b2, 0.01):
                            cross.append(f"{n1} x {n2}")
                            if len(cross) >= 12:
                                break
                    if len(cross) >= 12:
                        break
                if mb:
                    out["mep_world_bbox_m"] = [
                        round(min(b[3][0] for b in mb), 3), round(max(b[3][1] for b in mb), 3),
                        round(min(b[3][2] for b in mb), 3), round(max(b[3][3] for b in mb), 3),
                        round(min(b[3][4] for b in mb), 3), round(max(b[3][5] for b in mb), 3),
                    ]
                out["aabb_sample_clashes"] = clashes
                out["cross_trade_clashes"] = cross
            except Exception:
                pass
        except Exception:
            pass
    except ImportError:
        out["express_valid"] = None
    except Exception as exc:
        out["ok"] = False
        out["express_valid"] = False
        out["express_error"] = f"{type(exc).__name__}: {exc}"
    return out


def audit_ifc_topology(path: str, connect_tol_m: float = 0.5) -> dict:
    """Audit IFC4 EXPRESS validity, hard clashes, connected MEP components, and unreached equipment."""
    base = audit_ifc_summary(path)
    if not base.get("express_valid"):
        return base
    try:
        import ifcopenshell  # type: ignore
        model = ifcopenshell.open(path)
        net_types = ("IfcFlowSegment", "IfcPipeSegment", "IfcCableCarrierSegment", "IfcDuctSegment", "IfcFlowFitting", "IfcFlowTerminal")
        eq_types = ("IfcUnitaryEquipment", "IfcElectricDistributionBoard", "IfcBuildingElementProxy", "IfcFurnishingElement", "IfcEnergyConversionDevice", "IfcFlowMovingDevice", "IfcFlowStorageDevice")
        nodes = _collect_ifc_boxes(model, net_types, max_sec=10.0, limit=900)
        equip = _collect_ifc_boxes(model, eq_types, max_sec=8.0, limit=500)
        n = len(nodes)
        adj = [[] for _ in range(n)]
        pad = float(max(0.01, connect_tol_m))
        for i in range(n):
            b1 = nodes[i][3]
            for j in range(i + 1, n):
                b2 = nodes[j][3]
                if (
                    b1[0] - pad <= b2[1] and b2[0] - pad <= b1[1]
                    and b1[2] - pad <= b2[3] and b2[2] - pad <= b1[3]
                    and b1[4] - pad <= b2[5] and b2[4] - pad <= b1[5]
                ):
                    adj[i].append(j)
                    adj[j].append(i)
        seen = [False] * n
        comps = []
        for i in range(n):
            if seen[i]:
                continue
            q = [i]
            seen[i] = True
            cur = []
            while q:
                u = q.pop()
                cur.append(u)
                for v in adj[u]:
                    if not seen[v]:
                        seen[v] = True
                        q.append(v)
            comps.append(cur)
        comps.sort(key=len, reverse=True)
        isolated = []
        for c in comps[1:8]:
            rep = nodes[c[0]]
            bx = rep[3]
            center = [round((bx[0] + bx[1]) / 2, 2), round((bx[2] + bx[3]) / 2, 2), round((bx[4] + bx[5]) / 2, 2)]
            isolated.append({"size": len(c), "sample_name": rep[1], "center_m": center})
        unreached = []
        for _eid, enm, etp, eb in equip:
            hit = False
            for _nid, _nnm, _ntp, nb in nodes:
                if (
                    nb[0] - pad <= eb[1] and eb[0] - pad <= nb[1]
                    and nb[2] - pad <= eb[3] and eb[2] - pad <= nb[3]
                    and nb[4] - pad <= eb[5] and eb[4] - pad <= nb[5]
                ):
                    hit = True
                    break
            if not hit:
                center = [round((eb[0] + eb[1]) / 2, 2), round((eb[2] + eb[3]) / 2, 2), round((eb[4] + eb[5]) / 2, 2)]
                unreached.append({"name": enm, "type": etp, "center_m": center})
        base["mep_node_count"] = n
        base["connected_component_count"] = len(comps)
        base["component_sizes"] = [len(c) for c in comps[:12]]
        base["isolated_components_sample"] = isolated
        base["equipment_checked"] = len(equip)
        base["unreached_equipment_count"] = len(unreached)
        base["unreached_equipment_sample"] = unreached[:12]
    except Exception as exc:
        base["topology_error"] = f"{type(exc).__name__}: {exc}"
    return base


def _iter_docx_text(path: str) -> str:
    with zipfile.ZipFile(path, "r") as zf:
        if "word/document.xml" not in zf.namelist():
            return ""
        root = ET.fromstring(zf.read("word/document.xml"))
        return "\n".join(t.text for t in root.iter() if t.tag.rsplit("}", 1)[-1] == "t" and t.text)


def _iter_xlsx_text(path: str) -> str:
    parts = []
    with zipfile.ZipFile(path, "r") as zf:
        for nm in sorted(zf.namelist()):
            if nm == "xl/sharedStrings.xml" or (nm.startswith("xl/worksheets/sheet") and nm.endswith(".xml")):
                root = ET.fromstring(zf.read(nm))
                vals = [t.text for t in root.iter() if t.text and t.text.strip()]
                if vals:
                    parts.append(f"[{os.path.basename(nm)}] " + " | ".join(vals[:800]))
    return "\n".join(parts)


def grep_workspace(pattern: str, root: str = ".", max_hits: int = 30, timeout_sec: float = 12.0) -> dict:
    """Fast regex search across PDFs, DOCX, XLSX, CSV, MD, TXT, EML, JSON, IFC, DXF under root."""
    import time as _time

    rx = re.compile(pattern, flags=re.I)
    t0 = _time.monotonic()
    skip = {".git", "__pycache__", "node_modules", ".venv", "venv", "_ple_runtime", "_ple_backup"}
    hits = []
    scanned = 0
    pdftotext_bin = shutil.which("pdftotext")
    max_sz = 20 * 1024 * 1024
    exts = {".pdf", ".docx", ".xlsx", ".xlsm", ".csv", ".md", ".txt", ".eml", ".json", ".ifc", ".dxf"}

    for dp, dns, fns in os.walk(root):
        dns[:] = sorted(d for d in dns if d not in skip and not d.startswith("."))
        if _time.monotonic() - t0 > timeout_sec or len(hits) >= max_hits:
            break
        for fn in sorted(fns):
            if fn.startswith("."):
                continue
            ext = os.path.splitext(fn)[1].lower()
            if ext not in exts:
                continue
            fp = os.path.join(dp, fn)
            try:
                if os.path.getsize(fp) > max_sz:
                    continue
            except OSError:
                continue
            scanned += 1
            text = ""
            try:
                if ext == ".pdf":
                    if pdftotext_bin:
                        proc = subprocess.run([pdftotext_bin, "-q", fp, "-"], capture_output=True, text=True, timeout=6)
                        if proc.returncode == 0:
                            text = proc.stdout
                    if not text:
                        try:
                            import pypdf  # type: ignore
                            reader = pypdf.PdfReader(fp)
                            text = "\f".join((pg.extract_text() or "") for pg in reader.pages[:80])
                        except Exception:
                            pass
                elif ext == ".docx":
                    text = _iter_docx_text(fp)
                elif ext in (".xlsx", ".xlsm"):
                    text = _iter_xlsx_text(fp)
                else:
                    with open(fp, "r", encoding="utf-8", errors="replace") as f:
                        text = f.read(1024 * 1024)
            except Exception:
                continue
            if not text:
                continue
            if ext == ".pdf" and "\f" in text:
                for pno, page_txt in enumerate(text.split("\f"), start=1):
                    for m in rx.finditer(page_txt):
                        s0 = max(0, m.start() - 70)
                        s1 = min(len(page_txt), m.end() + 110)
                        snip = re.sub(r"\s+", " ", page_txt[s0:s1]).strip()
                        hits.append({"file": fp, "loc": f"page {pno}", "snippet": snip[:200]})
                        if len(hits) >= max_hits:
                            break
                    if len(hits) >= max_hits:
                        break
            else:
                for lno, ln in enumerate(text.splitlines(), start=1):
                    if rx.search(ln):
                        hits.append({"file": fp, "loc": f"line {lno}", "snippet": re.sub(r"\s+", " ", ln).strip()[:200]})
                        if len(hits) >= max_hits:
                            break
            if _time.monotonic() - t0 > timeout_sec or len(hits) >= max_hits:
                break
    return {"ok": True, "pattern": pattern, "files_scanned": scanned, "hits": hits}


def npv(rate: float, cashflows: list[float], t0_included: bool = True) -> float:
    """Compute Net Present Value for periodic cashflows (t=0,1,... if t0_included else t=1,2,...)."""
    start = 0 if t0_included else 1
    return float(sum(float(cf) / ((1.0 + float(rate)) ** (start + i)) for i, cf in enumerate(cashflows)))


def crf(rate: float, years: int) -> float:
    """Compute Capital Recovery Factor A/P = r(1+r)^n / ((1+r)^n - 1)."""
    if years <= 0:
        raise ValueError("years must be > 0")
    r = float(rate)
    if abs(r) < 1e-12:
        return 1.0 / years
    f = (1.0 + r) ** years
    return float((r * f) / (f - 1.0))


def voltage_drop_pct(
    current_a: float,
    one_way_m: float,
    r_ohm_per_km: float,
    voltage_v: float,
    *,
    phase: int = 3,
    x_ohm_per_km: float = 0.0,
    pf: float = 0.85,
    parallel_sets: int = 1,
) -> float:
    """Standard IEC/NEC radial percent voltage drop: 100 * K * I * (L_km/sets) * (R*cos + X*sin) / V."""
    import math

    if voltage_v <= 0 or parallel_sets < 1 or phase not in (1, 3):
        raise ValueError("voltage_v>0, parallel_sets>=1, and phase in {1,3} required")
    cos_t = max(-1.0, min(1.0, float(pf)))
    sin_t = math.sqrt(max(0.0, 1.0 - cos_t * cos_t))
    k = math.sqrt(3.0) if phase == 3 else 2.0
    z_eff = float(r_ohm_per_km) * cos_t + float(x_ohm_per_km) * sin_t
    dv = k * float(current_a) * (float(one_way_m) / 1000.0 / parallel_sets) * z_eff
    return float(100.0 * dv / float(voltage_v))
'''

SANDBOX_PROMPT_NOTE = (
    "\nEngineering Sandbox Helpers (`eng_helpers.py` staged at `/tmp/_ple_runtime/eng_helpers.py`):\n"
    "- Never do mental unit conversions, skip workbook validation, or manually open 50+ PDFs one by one. Inside ad-hoc `bash`, run:\n"
    "  `python3 -c \"import sys; sys.path.insert(0, '/tmp/_ple_runtime'); import eng_helpers as eh; ...\"`\n"
    "- CRITICAL: NEVER `import eng_helpers` or reference `/tmp/_ple_runtime` inside deliverable `.py` scripts (e.g. `solution.py`) — graders run deliverables in an isolated temp directory without `/tmp/_ple_runtime`; deliverable scripts MUST be 100% self-contained.\n"
    "- Available helpers: `eh.grep_workspace(regex, '.')` (searches ALL PDFs, `.docx`, `.xlsx`, `.eml`, `.md`, `.csv` in <2s for clause numbers, conditions, items, dates), "
    "`eh.to_si(val, unit)`, `eh.convert(val, src_unit, dst_unit)`, "
    "`eh.npv(rate, cfs)`, `eh.crf(rate, yrs)`, `eh.voltage_drop_pct(I, L_m, R_km, V, phase=3, x_ohm_per_km=0.0, pf=0.85)`, "
    "`eh.audit_xlsx(path, recalc=True)`, `eh.audit_docx(path)`, `eh.audit_ifc_summary(path)`, and `eh.audit_ifc_topology(path)` "
    "(for BIM/IFC4 tasks, pass `schema='IFC4'` to `ifcopenshell.file(...)` and run `audit_ifc_topology` to verify EXPRESS rules, zero rack/cross-trade clashes, connected MEP components, and equipment connectivity!)."
)


_XLSX_ERR_TOKENS = ("#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#N/A", "#NUM!", "#NULL!", "#ERROR!", "#SPILL!", "#CALC!")


def _col_sort_key(ref: str) -> tuple[int, str]:
    m = re.match(r"^([A-Za-z]+)(\d+)$", ref or "")
    if not m:
        return (10**9, ref)
    col_str, row_str = m.group(1).upper(), m.group(2)
    col_num = 0
    for ch in col_str:
        col_num = col_num * 26 + (ord(ch) - 64)
    return (int(row_str), f"{col_num:06d}")


def has_substantive_text(text: str) -> bool:
    """Return True when text contains at least one non-whitespace, non-format character (ignores BOM/ZW)."""
    for ch in text or "":
        if not ch.isspace() and unicodedata.category(ch) != "Cf":
            return True
    return False


def _extract_docx_tagged(raw: bytes) -> list[tuple[bool, str]]:
    """Extract DOCX lines tagged as (is_substantive, line_text) using pure stdlib."""
    out: list[tuple[bool, str]] = []
    with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
        names = set(zf.namelist())
        media = [n for n in names if n.startswith("word/media/")]
        if "word/document.xml" not in names:
            return [(False, "[Invalid DOCX: missing word/document.xml]")]
        out.append((False, f"[DOCX Archive: {len(media)} media file(s)]"))
        xml_targets = [n for n in sorted(names) if re.match(r"^word/(?:document|header\d*|footer\d*)\.xml$", n)]
        # Put document.xml first
        if "word/document.xml" in xml_targets:
            xml_targets.remove("word/document.xml")
            xml_targets.insert(0, "word/document.xml")
        for target in xml_targets:
            root = ET.fromstring(zf.read(target))
            if target != "word/document.xml":
                out.append((False, f"--- {target} ---"))
            container = next((e for e in root.iter() if e.tag.rsplit("}", 1)[-1] == "body"), root)
            for child in list(container):
                ctag = child.tag.rsplit("}", 1)[-1]
                if ctag == "p":
                    txt = "".join(t.text for t in child.iter() if t.tag.rsplit("}", 1)[-1] == "t" and t.text).strip()
                    if txt:
                        out.append((has_substantive_text(txt), txt))
                elif ctag == "tbl":
                    for tr in child:
                        if tr.tag.rsplit("}", 1)[-1] != "tr":
                            continue
                        cells = [
                            "".join(t.text for t in tc.iter() if t.tag.rsplit("}", 1)[-1] == "t" and t.text).strip().replace("\n", " ")
                            for tc in tr
                            if tc.tag.rsplit("}", 1)[-1] == "tc"
                        ]
                        if any(cells):
                            out.append((any(has_substantive_text(c) for c in cells), "| " + " | ".join(cells) + " |"))
                elif ctag == "sdt":
                    for p in child.iter():
                        if p.tag.rsplit("}", 1)[-1] == "p":
                            txt = "".join(t.text for t in p.iter() if t.tag.rsplit("}", 1)[-1] == "t" and t.text).strip()
                            if txt:
                                out.append((has_substantive_text(txt), txt))
    return out


def _extract_docx_lines(raw: bytes) -> list[str]:
    """Extract DOCX paragraphs, tables, and media counts using pure stdlib."""
    return [ln for _, ln in _extract_docx_tagged(raw)]


def _extract_xlsx_tagged(raw: bytes) -> list[tuple[bool, str]]:
    """Extract XLSX/XLSM lines tagged as (is_substantive, line_text) using pure stdlib."""
    out: list[tuple[bool, str]] = []
    with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
        names = set(zf.namelist())
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in ss_root:
                if si.tag.rsplit("}", 1)[-1] != "si":
                    continue
                shared.append("".join(t.text for t in si.iter() if t.tag.rsplit("}", 1)[-1] == "t" and t.text))

        sheet_entries: list[tuple[str, str]] = []
        rels_map: dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in names:
            rr = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            for rel in rr:
                rid = rel.attrib.get("Id", "")
                tgt = rel.attrib.get("Target", "").lstrip("/")
                if tgt and not tgt.startswith("xl/"):
                    tgt = f"xl/{tgt}"
                rels_map[rid] = tgt
        if "xl/workbook.xml" in names:
            wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
            for sh in wb_root.iter():
                if sh.tag.rsplit("}", 1)[-1] != "sheet":
                    continue
                sname = sh.attrib.get("name", "Sheet")
                rid = ""
                for k, v in sh.attrib.items():
                    if k.endswith("}id") or k == "id":
                        rid = v
                        break
                sp = rels_map.get(rid, "")
                if sp in names:
                    sheet_entries.append((sname, sp))
        if not sheet_entries:
            sheet_entries = [(os.path.basename(n), n) for n in sorted(names) if re.match(r"^xl/worksheets/sheet\d+\.xml$", n)]

        out.append((False, f"[XLSX Workbook: {len(sheet_entries)} sheet(s)]"))
        for sname, sp in sheet_entries:
            out.append((False, f"=== Sheet: {sname} ({sp}) ==="))
            ws_root = ET.fromstring(zf.read(sp))
            rows_seen = 0
            for c in ws_root.iter():
                if c.tag.rsplit("}", 1)[-1] != "c":
                    continue
                ref = c.attrib.get("r", "")
                ctype = c.attrib.get("t", "")
                formula = ""
                val = ""
                inline_txt = ""
                for ch in c:
                    lt = ch.tag.rsplit("}", 1)[-1]
                    if lt == "f" and ch.text is not None:
                        formula = ch.text
                    elif lt == "v" and ch.text is not None:
                        val = ch.text
                    elif lt == "is":
                        inline_txt = "".join(t.text for t in ch.iter() if t.tag.rsplit("}", 1)[-1] == "t" and t.text)
                if ctype == "s" and val.isdigit():
                    idx = int(val)
                    val_disp = shared[idx] if 0 <= idx < len(shared) else val
                elif ctype == "inlineStr":
                    val_disp = inline_txt
                else:
                    val_disp = val
                if not formula and val_disp == "":
                    continue
                err_flag = " [EXCEL_ERROR]" if (ctype == "e" or any(tok in val_disp for tok in _XLSX_ERR_TOKENS)) else ""
                if formula:
                    cell_txt = f"  {ref}: ={formula} [val={val_disp or 'UNCACHED'}]{err_flag}"
                else:
                    cell_txt = f"  {ref}: {val_disp}{err_flag}"
                is_sub = has_substantive_text(formula) or has_substantive_text(val_disp)
                out.append((is_sub, cell_txt))
                rows_seen += 1
                if rows_seen >= 600:
                    out.append((False, "  ... [sheet preview truncated at 600 non-empty cells] ..."))
                    break
    return out


def _extract_xlsx_lines(raw: bytes) -> list[str]:
    """Extract XLSX/XLSM sheet structure, formulas, cached values, and error flags using stdlib."""
    return [ln for _, ln in _extract_xlsx_tagged(raw)]


def _extract_pptx_tagged(raw: bytes) -> list[tuple[bool, str]]:
    """Extract PPTX lines tagged as (is_substantive, line_text) using pure stdlib."""
    out: list[tuple[bool, str]] = []
    with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
        slides = sorted(
            [n for n in zf.namelist() if re.match(r"^ppt/slides/slide\d+\.xml$", n)],
            key=lambda p: int(re.search(r"slide(\d+)\.xml$", p).group(1)),  # type: ignore[union-attr]
        )
        out.append((False, f"[PPTX Presentation: {len(slides)} slide(s)]"))
        for s in slides:
            out.append((False, f"=== {s} ==="))
            root = ET.fromstring(zf.read(s))
            for p in root.iter():
                if p.tag.rsplit("}", 1)[-1] == "p":
                    txt = "".join(t.text for t in p.iter() if t.tag.rsplit("}", 1)[-1] == "t" and t.text).strip()
                    if txt:
                        out.append((has_substantive_text(txt), f"  {txt}"))
    return out


def _extract_pptx_lines(raw: bytes) -> list[str]:
    """Extract PPTX slide text runs in slide order using stdlib."""
    return [ln for _, ln in _extract_pptx_tagged(raw)]


def extract_readable_file_with_evidence(
    raw: bytes,
    path: str,
    offset: int = 1,
    limit: int = 250,
) -> tuple[bool, str, bool]:
    """Render text or Office XML and report whether the selected slice has substantive content pre-clipping."""
    ext = os.path.splitext(path)[1].lower()
    if ext in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff"):
        return False, json.dumps({"ok": False, "error": "Binary image: use `view_image` instead of `read_file`."}), False
    if ext == ".pdf" or raw.startswith(b"%PDF-"):
        return False, json.dumps({"ok": False, "error": "Binary PDF: use `view_pdf` or task-side python/pdftotext."}), False

    if ext in (".docx", ".xlsx", ".xlsm", ".pptx"):
        if not raw.startswith(b"PK"):
            return False, json.dumps({"ok": False, "error": f"File {path} is not a valid OpenXML ZIP container ({len(raw)} bytes)."}), False
        try:
            if ext == ".docx":
                tagged = _extract_docx_tagged(raw)
            elif ext in (".xlsx", ".xlsm"):
                tagged = _extract_xlsx_tagged(raw)
            else:
                tagged = _extract_pptx_tagged(raw)
        except Exception as exc:
            return False, json.dumps({"ok": False, "error": f"Failed parsing {ext}: {type(exc).__name__}: {exc}"}), False
    else:
        if b"\x00" in raw[:8192] or raw.startswith((b"PK\x03\x04", b"\x89PNG\r\n", b"\xff\xd8\xff", b"\xd0\xcf\x11\xe0")):
            return False, json.dumps({"ok": False, "error": f"Binary file ({len(raw)} bytes, ext={ext or 'none'}); inspect via `bash` python3."}), False
        tagged = [(has_substantive_text(ln), ln) for ln in raw.decode("utf-8", "replace").splitlines()]

    total = len(tagged)
    start = max(1, offset)
    sliced = tagged[start - 1 : start - 1 + max(1, limit)]
    end = start + len(sliced) - 1 if sliced else start - 1
    has_evidence = any(is_sub and has_substantive_text(ln) for is_sub, ln in sliced)
    numbered = "\n".join(f"{start + i}: {ln}" for i, (_, ln) in enumerate(sliced))
    return True, f"Showing lines {start}-{end} of {total}:\n{numbered}", has_evidence


def extract_readable_file(raw: bytes, path: str, offset: int = 1, limit: int = 250) -> tuple[bool, str]:
    """Render UTF-8 text or Office XML (.docx/.xlsx/.xlsm/.pptx) cleanly for Worker and Read-Only PE."""
    ok_read, formatted, _ = extract_readable_file_with_evidence(raw, path, offset=offset, limit=limit)
    return ok_read, formatted


async def stage_eng_helpers(session: taskbridge.Session) -> bool:
    """Stage eng_helpers.py cleanly in task container scratch."""
    res = await session.exec("mkdir -p /tmp/_ple_runtime", timeout_sec=15)
    if not exec_succeeded(res):
        return False
    await session.write_file(ENG_HELPERS_PATH, ENG_HELPERS_SOURCE)
    return True
