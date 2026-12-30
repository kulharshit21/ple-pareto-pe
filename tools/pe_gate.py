"""Pillar 5: Layer 1 snapshot-diff deliverable auditor & Layer 2 read-only PE reviewer."""

from __future__ import annotations

import json
import re
import shlex
import time
from typing import Any

import taskbridge

from tools import exec_output, exec_succeeded, parse_last_json
from tools.ledger import FactLedger
from tools.manifest import diff_snapshot

_SNAPSHOT_ONLY_SCRIPT = r"""
import json, os, time
t0 = time.monotonic()
skip_dirs = {".git", "__pycache__", "node_modules", ".venv", "venv", ".pytest_cache", "_ple_runtime", "_ple_backup"}
os_roots = {"/", "/bin", "/boot", "/dev", "/etc", "/home", "/lib", "/lib64", "/opt", "/proc", "/root", "/run", "/sbin", "/srv", "/sys", "/tmp", "/usr", "/var"}
roots = []
seen_inodes = set()
seen_dirs = set()
cwd_real = os.path.realpath(os.getcwd())
cand_roots = [os.getcwd()]
if os.path.basename(cwd_real) in ("project", "workspace"):
    parent_dir = os.path.dirname(cwd_real)
    if os.path.isdir(os.path.join(parent_dir, "output")):
        cand_roots.append(parent_dir)
if cwd_real in os_roots and os.path.isdir("/filesystem"):
    cand_roots.append("/filesystem")
for r in cand_roots:
    if os.path.isdir(r):
        rp = os.path.realpath(r)
        if rp in os_roots:
            continue
        try:
            st_r = os.stat(r)
            k = (st_r.st_dev, st_r.st_ino) if st_r.st_ino else rp
        except OSError:
            k = rp
        if k not in seen_inodes:
            seen_inodes.add(k)
            roots.append(r)
snap = {}
walk_truncated = False
for root in roots:
    if walk_truncated:
        break
    for dp, dns, fns in os.walk(root):
        try:
            st_d = os.stat(dp)
            dk = (st_d.st_dev, st_d.st_ino) if st_d.st_ino else os.path.realpath(dp)
            if dk in seen_dirs:
                dns[:] = []
                continue
            seen_dirs.add(dk)
        except OSError:
            pass
        dns[:] = [d for d in dns if d not in skip_dirs and not d.startswith(".")]
        if time.monotonic() - t0 > 10.0 or len(snap) >= 3000:
            walk_truncated = True
            break
        for fn in fns:
            if len(snap) >= 3000:
                walk_truncated = True
                break
            if fn.startswith("."):
                continue
            p = os.path.join(dp, fn)
            try:
                st = os.lstat(p)
                snap[p] = {"size": int(st.st_size), "mtime_ns": int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))}
            except OSError:
                pass
        if walk_truncated:
            break

base_path = "/tmp/_ple_runtime/baseline_snapshot.json"
if os.path.isfile(base_path):
    try:
        base = json.load(open(base_path, "r", encoding="utf-8"))
        changed = []
        for p, meta in sorted(snap.items()):
            if "/_ple_" in p or "/.apps_data/" in p or "/__pycache__/" in p:
                continue
            prev = base.get(p)
            if prev is None or prev.get("size") != meta.get("size") or prev.get("mtime_ns") != meta.get("mtime_ns"):
                changed.append(p)
        deliv_exts = (".pdf", ".docx", ".xlsx", ".xlsm", ".pptx", ".ifc", ".dxf", ".zip", ".json", ".md", ".csv", ".txt")
        changed.sort(
            key=lambda p: (
                0 if ("/output/" in p.replace("\\", "/") or "/submission/" in p.replace("\\", "/") or p.lower().endswith(deliv_exts)) else 1,
                p,
            )
        )
        out_changed = []
        est_bytes = 256
        for cp in changed:
            if len(out_changed) >= 400:
                break
            cp_bytes = len(json.dumps(cp)) + 2
            if out_changed and est_bytes + cp_bytes > 70000:
                break
            out_changed.append(cp)
            est_bytes += cp_bytes
        trunc = max(0, len(changed) - len(out_changed))
        print(json.dumps({"diff_mode": True, "changed": out_changed, "truncated_count": trunc, "walk_truncated": walk_truncated}, separators=(",", ":")))
        raise SystemExit(0)
    except SystemExit:
        raise
    except Exception:
        pass
print(json.dumps({"diff_mode": False, "snap": snap, "walk_truncated": walk_truncated}, separators=(",", ":")))
"""

_L1_CHECK_FILES_SCRIPT = r"""
import json, math, os, re, shutil, sys, tempfile, time, zipfile
from xml.etree import ElementTree as ET

t0 = time.monotonic()
paths = json.loads(sys.argv[1])
expected_zip_members = json.loads(sys.argv[2]) if len(sys.argv) > 2 else []
require_ifc4 = (sys.argv[3] == "1") if len(sys.argv) > 3 else False
run_scripts = (sys.argv[4] == "1") if len(sys.argv) > 4 else True
checked_labels = set()
err_tokens = ("#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#N/A", "#NUM!", "#NULL!", "#ERROR!", "#SPILL!", "#CALC!")
issues = []
skipped_items = []
skipped_scripts = []

def _xlsx_shared_strings(zf):
    shared = []
    if "xl/sharedStrings.xml" not in zf.namelist():
        return shared
    try:
        ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
        for si in ss_root:
            if si.tag.rsplit("}", 1)[-1] == "si":
                shared.append("".join(t.text for t in si.iter() if t.tag.rsplit("}", 1)[-1] == "t" and t.text))
    except Exception:
        pass
    return shared

def _xlsx_sheet_error_token(xml_bytes, shared):
    try:
        root = ET.fromstring(xml_bytes)
        for cell in root.iter():
            if not (cell.tag == "c" or cell.tag.endswith("}c")):
                continue
            ctype = cell.attrib.get("t", "")
            for ch in cell:
                if ch.tag == "f" or ch.tag.endswith("}f"):
                    continue
                for node in ch.iter():
                    if node.tag in ("v", "t") or node.tag.endswith(("}v", "}t")):
                        val = (node.text or "").strip()
                        if not val:
                            continue
                        if ctype == "s" and val.isdigit():
                            idx = int(val)
                            if 0 <= idx < len(shared):
                                val = shared[idx].strip()
                        if ctype == "e" or val in err_tokens:
                            return val
        return None
    except Exception:
        txt = xml_bytes.decode("utf-8", "ignore")
        for tok in err_tokens:
            if tok in txt:
                return tok
        return None

def _check_one(p, label):
    if time.monotonic() - t0 > 22.0:
        if label not in checked_labels and label not in skipped_items:
            skipped_items.append(label)
        return
    if not os.path.isfile(p):
        return
    if label in checked_labels:
        return
    checked_labels.add(label)
    sz = os.path.getsize(p)
    if sz == 0:
        issues.append(f"Empty 0-byte deliverable: {label}")
        return
    ext = os.path.splitext(p)[1].lower()
    if ext in (".xlsx", ".xlsm"):
        try:
            with zipfile.ZipFile(p, "r") as zf:
                shared = _xlsx_shared_strings(zf)
                for m in zf.namelist():
                    if m.startswith("xl/worksheets/sheet") and m.endswith(".xml"):
                        tok = _xlsx_sheet_error_token(zf.read(m), shared)
                        if tok:
                            issues.append(f"Workbook error token {tok} found in {label} ({m})")
                            break
        except Exception as exc:
            issues.append(f"Corrupted workbook {label} (must generate via openpyxl, never write_file text): {type(exc).__name__}: {exc}")
    elif ext == ".docx":
        try:
            with zipfile.ZipFile(p, "r") as zf:
                if "word/document.xml" not in zf.namelist():
                    issues.append(f"Invalid DOCX (missing word/document.xml): {label}")
                else:
                    root = ET.fromstring(zf.read("word/document.xml"))
                    texts = [t.text.strip() for t in root.iter() if t.tag.endswith("}t") and t.text and t.text.strip()]
                    if not texts:
                        issues.append(f"Empty DOCX document body: {label}")
                    else:
                        joined_doc = " ".join(texts)
                        m_usd = re.search(r"(?:^|[\s:(]),[0-9]{3},[0-9]{3}(?:\.[0-9]{2})?\b", joined_doc)
                        if m_usd:
                            issues.append(
                                f"Corrupted currency/number formatting '{m_usd.group(0).strip()}' in {label} "
                                "(likely bash `$1`/`$5` variable stripping — write scripts via write_file or single-quoted heredoc and regenerate)"
                            )
        except Exception as exc:
            issues.append(f"Corrupted DOCX {label} (plain text was written instead of OpenXML ZIP — delete and regenerate via bash + python-docx, never write_file): {type(exc).__name__}: {exc}")
    elif ext == ".py":
        py_ok = True
        src_bytes = b""
        try:
            with open(p, "rb") as f:
                src_bytes = f.read()
                compile(src_bytes, p, "exec")
        except SyntaxError as exc:
            py_ok = False
            issues.append(f"Python SyntaxError in deliverable script {label} line {exc.lineno}: {exc.msg}")
        p_norm = p.replace("\\", "/")
        base_py = os.path.basename(p).lower()
        is_entry = base_py in ("solution.py", "solve.py", "run.py", "main.py") or (
            b"__main__" in src_bytes and not base_py.startswith("test_")
        )
        src_text = src_bytes.decode("utf-8", "replace")
        if (is_entry or "/output/" in p_norm or "/submission/" in p_norm) and re.search(
            r"\beng_helpers\b|/tmp/_ple_runtime", src_text
        ):
            py_ok = False
            issues.append(
                f"Deliverable script {label} references sandbox-only 'eng_helpers' or '/tmp/_ple_runtime' — "
                "graders execute deliverable scripts in an isolated directory without it; inline pure Python / preinstalled package logic instead."
            )
        if (
            py_ok
            and "!/" not in label
            and is_entry
            and ("/output/" in p_norm or "/submission/" in p_norm)
            and not run_scripts
        ):
            skipped_scripts.append(label)
        elif (
            py_ok
            and "!/" not in label
            and is_entry
            and ("/output/" in p_norm or "/submission/" in p_norm)
        ):
            import subprocess
            uses_ifc = (b"ifcopenshell" in src_bytes or b".ifc" in src_bytes)
            tmp_ifc = os.path.join(tempfile.gettempdir(), f"_ple_l1_{os.getpid()}_{time.monotonic_ns()}.ifc") if uses_ifc else None
            if tmp_ifc and os.path.exists(tmp_ifc):
                try:
                    os.remove(tmp_ifc)
                except OSError:
                    pass
            cwd_now = os.path.dirname(p) or "/app"
            pre_ifcs = {}
            if uses_ifc and os.path.isdir(cwd_now):
                for fn in os.listdir(cwd_now):
                    if fn.lower().endswith(".ifc"):
                        fp = os.path.join(cwd_now, fn)
                        if os.path.isfile(fp):
                            try:
                                st_i = os.lstat(fp)
                                pre_ifcs[fp] = (int(st_i.st_size), int(getattr(st_i, "st_mtime_ns", int(st_i.st_mtime * 1e9))))
                            except OSError:
                                pass
            cmd_py = [sys.executable, p, tmp_ifc] if tmp_ifc else [sys.executable, p]
            try:
                proc = subprocess.run(
                    cmd_py,
                    cwd=cwd_now,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                if proc.returncode != 0:
                    err_tail = (proc.stderr or proc.stdout or "").strip()[-400:]
                    err_low = err_tail.lower()
                    if not ("usage:" in err_low or ("sys.argv[" in err_low and "indexerror" in err_low)):
                        issues.append(
                            f"Deliverable script {label} failed on execution (exit {proc.returncode}): {err_tail}"
                        )
                elif uses_ifc:
                    if tmp_ifc and os.path.isfile(tmp_ifc) and os.path.getsize(tmp_ifc) > 0:
                        _check_one(tmp_ifc, f"{label} -> model.ifc")
                    else:
                        found_ifc = []
                        if os.path.isdir(cwd_now):
                            for fn in sorted(os.listdir(cwd_now)):
                                if fn.lower().endswith(".ifc"):
                                    fp = os.path.join(cwd_now, fn)
                                    if os.path.isfile(fp) and os.path.getsize(fp) > 0:
                                        try:
                                            st_i = os.lstat(fp)
                                            cur_sig = (int(st_i.st_size), int(getattr(st_i, "st_mtime_ns", int(st_i.st_mtime * 1e9))))
                                        except OSError:
                                            continue
                                        if pre_ifcs.get(fp) != cur_sig:
                                            found_ifc.append(fp)
                        if found_ifc:
                            for fp in found_ifc[:2]:
                                _check_one(fp, f"{label} -> {os.path.basename(fp)}")
                        else:
                            issues.append(
                                f"Deliverable script {label} exited 0 without writing a fresh/updated IFC to sys.argv[1] or sibling output folder."
                            )
            except subprocess.TimeoutExpired:
                issues.append(
                    f"Deliverable script {label} execution check timed out after 10s (status: unchecked); verify runtime and outputs via bash."
                )
            except Exception as exc:
                issues.append(f"Deliverable script {label} execution check error: {exc}")
            finally:
                if tmp_ifc and os.path.exists(tmp_ifc):
                    try:
                        os.remove(tmp_ifc)
                    except OSError:
                        pass
    elif ext == ".json":
        try:
            with open(p, "r", encoding="utf-8") as f:
                json.load(f)
        except Exception as exc:
            issues.append(f"Invalid JSON deliverable {label}: {type(exc).__name__}: {exc}")
    elif ext == ".pdf":
        with open(p, "rb") as f:
            hdr = f.read(16)
        if sz < 64 or not hdr.startswith(b"%PDF-"):
            issues.append(f"Invalid or corrupt PDF header in {label}")
    elif ext == ".ifc":
        try:
            import ifcopenshell  # type: ignore
            import ifcopenshell.validate  # type: ignore
            model = ifcopenshell.open(p)
            ifc_schema = str(getattr(model, "schema", "") or "").upper()
            if require_ifc4 and ifc_schema and ifc_schema != "IFC4":
                issues.append(
                    f"Wrong IFC schema '{ifc_schema}' in {label} (task requires IFC4 — recreate via ifcopenshell.file(schema='IFC4'))."
                )
            n_proj = len(model.by_type("IfcProject"))
            n_prod = len(model.by_type("IfcProduct"))
            if n_proj == 0 or n_prod == 0:
                issues.append(
                    f"Empty IFC model in {label} ({n_proj} IfcProject, {n_prod} IfcProduct) — "
                    "populate project hierarchy and 3D physical/MEP elements!"
                )
                return
            jlog = ifcopenshell.validate.json_logger()
            ifcopenshell.validate.validate(model, jlog, express_rules=True)
            stmts = getattr(jlog, "statements", None) or []
            if stmts:
                first_msg = str(stmts[0].get("message") if isinstance(stmts[0], dict) else stmts[0]).replace("\n", " ")[:220]
                tip = ""
                if "IfcDotProduct" in first_msg or "IfcAxis2Placement3D" in first_msg:
                    tip = " (Tip: ensure Axis Z and RefDirection X in every IfcAxis2Placement3D are unit vectors perpendicular to each other: abs(dot(axis, ref)) <= 1e-6)"
                elif "IfcApplication" in first_msg or "ApplicationDeveloper" in first_msg:
                    tip = " (Tip: pass a valid IfcOrganization as ApplicationDeveloper in IfcApplication, e.g. IfcApplication(org, '1.0', 'App', 'APP'))"
                issues.append(f"IFC EXPRESS schema validation failed ({len(stmts)} error(s)) in {label}; first: {first_msg}{tip}")
            else:
                try:
                    import ifcopenshell.geom as _ig  # type: ignore
                    import ifcopenshell.util.unit as _iu  # type: ignore
                    unit_m = float(_iu.calculate_unit_scale(model) or 1.0)
                    g_set = _ig.settings()
                    try:
                        g_set.set("use-world-coords", True)
                    except Exception:
                        g_set.set(g_set.USE_WORLD_COORDS, True)
                    s_strict_types = (
                        "IfcColumn", "IfcBeam", "IfcFurniture", "IfcFurnishingElement",
                        "IfcBuildingElementProxy", "IfcElectricDistributionBoard",
                        "IfcUnitaryEquipment", "IfcEnergyConversionDevice",
                        "IfcFlowMovingDevice", "IfcFlowStorageDevice",
                    )
                    s_shell_types = ("IfcSlab", "IfcWall", "IfcWallStandardCase", "IfcRoof", "IfcFooting")
                    m_types = ("IfcFlowSegment", "IfcPipeSegment", "IfcCableCarrierSegment", "IfcDuctSegment")
                    def _geom_aabbs(types):
                        boxes = []
                        seen_ids = set()
                        for tp in types:
                            for el in model.by_type(tp):
                                eid = el.id()
                                if eid in seen_ids:
                                    continue
                                seen_ids.add(eid)
                                if time.monotonic() - t0 > 24.0 or len(boxes) >= 1200:
                                    return boxes
                                try:
                                    sh = _ig.create_shape(g_set, el)
                                    vs = sh.geometry.verts
                                    if vs and len(vs) >= 3:
                                        vx, vy, vz = vs[0::3], vs[1::3], vs[2::3]
                                        nm = getattr(el, "Name", None) or el.is_a()
                                        boxes.append((nm, el.is_a(), (min(vx), max(vx), min(vy), max(vy), min(vz), max(vz))))
                                except Exception:
                                    pass
                        return boxes
                    sb_strict = _geom_aabbs(s_strict_types)
                    sb_shell = _geom_aabbs(s_shell_types)
                    mb = _geom_aabbs(m_types)
                    # Check tessellation completeness on represented solid/routing elements (catches Unexpected topology / no_body)
                    body_types = (
                        "IfcSlab", "IfcColumn", "IfcBeam", "IfcWall", "IfcRoof", "IfcFooting",
                        "IfcBuildingElementProxy", "IfcFurniture", "IfcDistributionElement",
                        "IfcFlowSegment", "IfcFlowFitting", "IfcFlowTerminal",
                    )
                    geom_bad = []
                    geom_checked = 0
                    seen_body_ids = set()
                    for tp in body_types:
                        for el in model.by_type(tp):
                            eid = el.id()
                            if eid in seen_body_ids or getattr(el, "Representation", None) is None:
                                continue
                            seen_body_ids.add(eid)
                            if time.monotonic() - t0 > 24.0 or geom_checked >= 250:
                                break
                            geom_checked += 1
                            try:
                                sh = _ig.create_shape(g_set, el)
                                vs = getattr(sh.geometry, "verts", None) if sh and getattr(sh, "geometry", None) else None
                                if not vs or len(vs) < 9:
                                    geom_bad.append(f"{getattr(el, 'Name', None) or el.is_a()} (empty verts)")
                            except Exception as gexc:
                                geom_bad.append(f"{getattr(el, 'Name', None) or el.is_a()}: {str(gexc)[:90]}")
                        if time.monotonic() - t0 > 24.0 or geom_checked >= 250:
                            break
                    if geom_bad:
                        issues.append(
                            f"IFC geometry tessellation failed on {len(geom_bad)}/{geom_checked} represented product(s) in {label}; "
                            f"first: {geom_bad[0]}"
                        )
                    def _overlap(b1, b2, tol=0.01):
                        return (b1[0] + tol < b2[1] and b2[0] + tol < b1[1] and b1[2] + tol < b2[3] and b2[2] + tol < b1[3] and b1[4] + tol < b2[5] and b2[4] + tol < b1[5])
                    if mb:
                        strict_clashes = []
                        shell_clashes = []
                        for mn, _mt, abox in mb:
                            for sn, _st, bbox in sb_strict:
                                if _overlap(abox, bbox, 0.01):
                                    strict_clashes.append(f"{mn} x {sn}")
                                    break
                            for sn, _st, bbox in sb_shell:
                                if _overlap(abox, bbox, 0.02):
                                    shell_clashes.append(f"{mn} x {sn}")
                                    break
                        cross_clashes = []
                        for i in range(len(mb)):
                            n1, t1, b1 = mb[i]
                            tag1 = re.split(r"[-_0-9:\s]+", n1.lower())[0]
                            for j in range(i + 1, len(mb)):
                                n2, t2, b2 = mb[j]
                                tag2 = re.split(r"[-_0-9:\s]+", n2.lower())[0]
                                if t1 == t2 and (not tag1 or not tag2 or len(tag1) <= 2 or len(tag2) <= 2 or tag1 == tag2):
                                    continue
                                if _overlap(b1, b2, 0.01):
                                    cross_clashes.append(f"{n1} x {n2}")
                                    if len(cross_clashes) >= 12:
                                        break
                            if len(cross_clashes) >= 12:
                                break
                        all_clashes = strict_clashes + cross_clashes + (shell_clashes if len(shell_clashes) > 2 else [])
                        if all_clashes:
                            all_sb = sb_strict + sb_shell
                            s_z = (round(min(b[2][4] for b in all_sb), 2), round(max(b[2][5] for b in all_sb), 2)) if all_sb else ("?", "?")
                            m_z = (round(min(b[2][4] for b in mb), 2), round(max(b[2][5] for b in mb), 2))
                            issues.append(
                                f"IFC 3D clash check failed in {label}: {len(all_clashes)} intersection(s) against "
                                f"racks/equipment/structure/other MEP trades (unit_m={unit_m}, struct_Z={s_z}m, mep_Z={m_z}m; sample: {all_clashes[:5]})"
                            )
                        eq_cands = [
                            (sn, st, bbox)
                            for sn, st, bbox in sb_strict
                            if st in ("IfcEnergyConversionDevice", "IfcUnitaryEquipment", "IfcElectricDistributionBoard", "IfcFlowMovingDevice", "IfcFlowTerminal")
                            or re.search(r"\b(crah|pdu|ups|swbd|switchboard|panel|chiller)\b", sn, re.I)
                        ]
                        unreached = []
                        for en, _et, eb in eq_cands[:80]:
                            best_d = 999.0
                            for _mn, _mt, mbx in mb:
                                dx = max(0.0, max(eb[0] - mbx[1], mbx[0] - eb[1]))
                                dy = max(0.0, max(eb[2] - mbx[3], mbx[2] - eb[3]))
                                dz = max(0.0, max(eb[4] - mbx[5], mbx[4] - eb[5]))
                                dd = math.hypot(dx, dy, dz)
                                if dd < best_d:
                                    best_d = dd
                                    if best_d <= 2.5:
                                        break
                            if best_d > 2.5:
                                cx = round((eb[0] + eb[1]) / 2.0, 2)
                                cy = round((eb[2] + eb[3]) / 2.0, 2)
                                unreached.append(f"{en} (min_dist={best_d:.2f}m near [{cx},{cy}]m)")
                        if unreached:
                            issues.append(
                                f"IFC MEP connectivity gap in {label}: {len(unreached)} consumer(s) >2.5m from any routed pipe/tray/busway "
                                f"(sample: {unreached[:5]}). Route continuous feeders/drops <=2.5m to every equipment node AND the service entry coordinate!"
                            )
                except Exception:
                    pass
        except ImportError:
            with open(p, "rb") as f:
                txt = f.read(65536).decode("utf-8", "ignore")
            if "ISO-10303-21" not in txt or "FILE_SCHEMA" not in txt:
                issues.append(f"Invalid IFC header in {label}")
            else:
                sm = re.search(r"FILE_SCHEMA\s*\(\s*\(\s*['\"]([^'\"]+)['\"]", txt)
                ifc_schema = (sm.group(1) if sm else "").upper()
                if require_ifc4 and ifc_schema and ifc_schema != "IFC4":
                    issues.append(
                        f"Wrong IFC schema '{ifc_schema}' in {label} (task requires IFC4 — recreate via ifcopenshell.file(schema='IFC4'))."
                    )
                n_ents = sum(1 for ln in txt.splitlines() if ln.lstrip().startswith("#") and "=" in ln)
                if n_ents < 3:
                    issues.append(
                        f"Empty IFC model in {label} ({n_ents} STEP entities) — populate project hierarchy and 3D physical/MEP elements!"
                    )
        except Exception as exc:
            issues.append(f"Invalid IFC deliverable {label}: {type(exc).__name__}: {exc}")
    elif ext == ".dxf":
        try:
            import ezdxf  # type: ignore
            doc = ezdxf.readfile(p)
            auditor = doc.audit()
            if getattr(auditor, "errors", None):
                issues.append(f"DXF audit errors ({len(auditor.errors)}) in {label}: {str(auditor.errors[0])[:180]}")
        except ImportError:
            pass
        except Exception as exc:
            issues.append(f"Corrupted DXF {label}: {type(exc).__name__}: {exc}")
    elif ext in (".csv", ".md"):
        with open(p, "rb") as f:
            txt_raw = f.read(1024 * 1024).decode("utf-8", "replace")
        lines_ne = [ln for ln in txt_raw.splitlines() if ln.strip()]
        in_bundle = ("!" in label) or ("/output/" in p.replace("\\", "/")) or ("/submission/" in p.replace("\\", "/"))
        if ext == ".csv" and in_bundle and len(lines_ne) < 2:
            issues.append(f"CSV deliverable {label} has no data rows (found {len(lines_ne)} non-empty line(s))")
        elif ext == ".md" and in_bundle and len(txt_raw.strip()) < 20:
            issues.append(f"Markdown deliverable {label} appears too short/empty ({len(txt_raw.strip())} chars)")
        if ext == ".md":
            m_usd = re.search(r"(?:^|[\s:(]),[0-9]{3},[0-9]{3}(?:\.[0-9]{2})?\b", txt_raw)
            if m_usd:
                issues.append(
                    f"Corrupted currency/number formatting '{m_usd.group(0).strip()}' in {label} "
                    "(check unescaped `$1`/`$5` variable expansion)"
                )
    elif ext == ".zip":
        tmp_z = None
        try:
            with zipfile.ZipFile(p, "r") as zf:
                bad = zf.testzip()
                if bad is not None:
                    issues.append(f"ZIP CRC error on member '{bad}' in {label}")
                    return
                names = [n for n in zf.namelist() if not n.endswith("/")]
                if not names:
                    issues.append(f"Empty ZIP deliverable: {label}")
                    return
                for n in names:
                    n_norm = n.replace("\\", "/")
                    n_low = n_norm.lower()
                    if (
                        n_low.startswith(("filesystem/", "app/", "output/", "/"))
                        or "/output/" in n_low
                    ):
                        zdir = os.path.dirname(p) or "."
                        zbase = os.path.basename(p)
                        issues.append(
                            f"ZIP archive {label} contains workspace/output directory prefix '{n}' — rebuild cleanly from inside {zdir}: "
                            f"`rm -f {zbase} && zip -rq {zbase} . -x '.keep' '*/.keep' '*.zip'`"
                        )
                        break
                    if os.path.basename(n_low) == ".keep" or n_low.startswith("__macosx/"):
                        zdir = os.path.dirname(p) or "."
                        zbase = os.path.basename(p)
                        issues.append(
                            f"ZIP archive {label} contains unwanted placeholder/system file '{n}' — delete and rebuild without '.keep': "
                            f"`cd {zdir} && rm -f {zbase} && zip -rq {zbase} . -x '.keep' '*/.keep' '*.zip'`"
                        )
                        break
                if os.path.basename(p).lower() == "submission.zip" and expected_zip_members:
                    present_low = {os.path.basename(n).lower() for n in names} | {n.lower() for n in names}
                    missing = [m for m in expected_zip_members if m.lower() not in present_low]
                    if missing:
                        issues.append(
                            f"ZIP archive {label} is missing required deliverable(s): {', '.join(missing[:8])} "
                            f"(found: {', '.join(names[:8])})"
                        )
                check_exts = (".xlsx", ".xlsm", ".docx", ".json", ".pdf", ".ifc", ".dxf", ".csv", ".md")
                targets = [n for n in names if os.path.splitext(n)[1].lower() in check_exts][:30]
                if targets:
                    tmp_z = tempfile.mkdtemp(prefix="_ple_l1_zip_")
                    for m in targets:
                        info = zf.getinfo(m)
                        if info.file_size > 25 * 1024 * 1024:
                            continue
                        dst = os.path.join(tmp_z, os.path.basename(m) or "member")
                        with zf.open(info, "r") as src_f, open(dst, "wb") as dst_f:
                            shutil.copyfileobj(src_f, dst_f)
                        n_before = len(issues)
                        _check_one(dst, f"{label}!/{m}")
                        if len(issues) > n_before:
                            issues[-1] += f" (rebuild {os.path.basename(label)} on disk after fixing member '{m}')"
        except Exception as exc:
            issues.append(f"Corrupted ZIP deliverable {label}: {type(exc).__name__}: {exc}")
        finally:
            if tmp_z:
                shutil.rmtree(tmp_z, ignore_errors=True)

for path_item in paths:
    _check_one(path_item, path_item)

print(json.dumps({"ok": len(issues) == 0, "issues": issues, "skipped": skipped_items, "skipped_scripts": skipped_scripts}))
"""

READ_ONLY_MCP_NAME_RE = re.compile(
    r"(?i)^mcp_[a-z0-9_-]+__(?:get|list|read|search|find|query|inspect|describe|fetch|show|check|view|extract|lookup|preview|stat|summarize|count)[_-]"
)

PE_SYSTEM_PROMPT = (
    "You are a licensed Principal Engineer (PE) performing a strict, independent, READ-ONLY closing audit "
    "before final task submission.\n"
    "Verify the task deliverables against every prompt requirement, governing code clause, unit consistency, "
    "boundary condition, and hard constraint.\n"
    "Rules:\n"
    "- Use ONLY your read-only inspection tools (`read_file`, `view_image`/`view_pdf` if available, "
    "`manage_facts` action='list', and read-only MCP query tools).\n"
    "- `read_file` works on directories (lists entries) AND automatically extracts structured text/tables from "
    "`.docx` and sheets/formulas/cached values from `.xlsx`/`.xlsm`/`.pptx` — never ask the worker to invent "
    "unrequested `.txt`/`.pdf` twins.\n"
    "- Spot-check authoritative source input documents (approval letters, permit conditions, correspondence/emails, "
    "addenda, key PDFs, schedules, and criteria across ALL folders in Workspace Index) against deliverables on disk "
    "inside the authoritative task workdir.\n"
    "- When `[MCP WORKSPACE APPS]` are connected, spot-check live application state with read-only MCP tools "
    "(Nextcloud/OwnCloud uploaded files & comments, OpenProject/Plane work packages, Wiki pages, email drafts/replies) "
    "to confirm requested live app actions were saved, not left only on local disk.\n"
    "- On sizing/routing/cost optimization tasks, verify ALL hard constraints pass (`G=1`) AND confirm cost/weight/"
    "cable-gauge/routing length was optimized quantitatively rather than left at an oversized naive baseline.\n"
    "- For BIM/IFC routing deliverables (`*.ifc`), verify both 3D clearance/zero hard clashes (racks, equipment, "
    "structure, and cross-trade MEP) AND continuous physical connectivity from source/service entry to every served consumer.\n"
    "- Look specifically for unverified numbers, omitted governing condition numbers/approving agencies/filing deadlines, "
    "fabricated or unverified file/run-ID citations (distinguish "
    "results-output CSVs on disk vs absent governing validation/QA run records and require explicit disclosure), "
    "off-by-one/row-vs-step index errors (e.g., 1-based row N vs 0-based time t=N-1), sign/unit flips, checklist "
    "item CLOSED/OPEN/HELD contradictions, incomplete shared vs local causal mechanisms (distinguish "
    "governing boundary/bulk physics from local features), missing statements on which prior ratings remain "
    "unaffected vs which downstream phases are restricted, empty placeholders, stale revisions, "
    "skipped PDFs/criteria, or unaddressed safety/code hard constraints.\n"
    "- Respond starting with `PASS` on the first line ONLY if all requirements and constraints verify cleanly. "
    "Otherwise start with `FAIL:` followed by a concise numbered list of concrete, actionable discrepancies to fix."
)


_NEGATED_CLEAN_RE = re.compile(
    r"\b(?:(?:no|zero|without|0)\s+"
    r"(?:(?:open|remaining|critical|blocking|major|minor|unresolved|concrete|actionable|material|known|further)\s+)*"
    r"(?:issues?|defects?|discrepanc(?:y|ies)|errors?|failures?|problems?|gaps?|violations?|mismatches?|"
    r"unverified(?:\s+(?:items?|files?|numbers?|values?|claims?|statements?))?|"
    r"missing(?:\s+(?:items?|files?|deliverables?|statements?|sections?|data|records?|requirements?|values?))?)"
    r"(?:\s+(?:found|detected|observed|identified|noted|remain(?:ing)?|present))?"
    r"|nothing\s+(?:unacceptable|missing|wrong|broken|incomplete|invalid|unresolved|non[- ]?compliant))"
    r"(?=\s*(?:$|[,;.)\]\u2013\u2014-]))",
    flags=re.IGNORECASE,
)

_ADVERSE_TERM_RE = re.compile(
    r"\b(?:fail(?:s|ed|ure|ures|ing)?|issues?|defects?|discrepanc(?:y|ies)|errors?|problems?|"
    r"missing|not\s+pass(?:ed|ing)?|incomplete|unresolved|unfixed|unaddressed|"
    r"corrupt(?:ed)?|broken|wrong|mismatch(?:es|ed)?|violat(?:e|es|ed|ion|ions)|"
    r"invalid|unacceptable|non[- ]?compliant|except|however)\b",
    flags=re.IGNORECASE,
)

_UNCERTAIN_RE = re.compile(
    r"\b(?:inconclusive|ambiguous|unverified|"
    r"(?:cannot|unable\s+to)\s+(?:verify|check|inspect|review|confirm|validate)|"
    r"(?:did|could|have|has|was|were)\s+not\s+(?:yet\s+)?(?:verify|verified|check|checked|inspect|inspected|review|reviewed|confirm|confirmed|validate|validated|test|tested|read)|"
    r"(?:didn't|couldn't|haven't|hasn't|wasn't|weren't)\s+(?:yet\s+)?(?:verify|check|inspect|review|confirm|validate|test|read))\b",
    flags=re.IGNORECASE,
)

_INCONCLUSIVE_RE = re.compile(
    r"^(?:[*#_`>\s-]*)(?:verdict\s*:\s*)?[*_`]*\b(?:INCONCLUSIVE|SKIPPED|UNABLE\s+TO\s+VERIFY|CANNOT\s+VERIFY|AMBIGUOUS)\b",
    flags=re.IGNORECASE,
)


def classify_pe_verdict(text: str) -> tuple[str, list[str]]:
    """Classify PE reviewer text into ('PASS' | 'FAIL' | 'INCONCLUSIVE', issue_lines)."""
    clean = (text or "").strip()
    if not clean:
        return "INCONCLUSIVE", ["PE reviewer returned an empty verdict; verify deliverables explicitly."]
    first_line = clean.splitlines()[0].strip()
    if _INCONCLUSIVE_RE.match(first_line):
        return "INCONCLUSIVE", [first_line[:600]]
    if re.match(r"^(?:[*#_`>\s-]*)(?:verdict\s*:\s*)?[*_`]*PASS[*_`]*\b", first_line, flags=re.IGNORECASE):
        bad_lines: list[str] = []
        uncertain_lines: list[str] = []
        first_line_check = _NEGATED_CLEAN_RE.sub("", first_line)
        if _ADVERSE_TERM_RE.search(first_line_check) or re.search(r"\bbut\b", first_line_check, flags=re.IGNORECASE):
            bad_lines.append(first_line)
        elif _UNCERTAIN_RE.search(first_line_check):
            uncertain_lines.append(first_line)
        for rln in clean.splitlines()[1:]:
            rln_s = rln.strip()
            if not rln_s:
                continue
            rln_clean = _NEGATED_CLEAN_RE.sub("", rln_s)
            if _ADVERSE_TERM_RE.search(rln_clean):
                bad_lines.append(rln_s)
            elif _UNCERTAIN_RE.search(rln_clean):
                uncertain_lines.append(rln_s)
        if bad_lines:
            return "FAIL", bad_lines[:15]
        if uncertain_lines:
            return "INCONCLUSIVE", uncertain_lines[:15]
        return "PASS", []
    lines = [ln.strip() for ln in clean.splitlines() if ln.strip()]
    issues = [
        ln for ln in lines
        if not re.match(r"^(?:[*#_`>\s-]*)(?:verdict\s*:\s*)?FAIL\s*:?[*_`]*$", ln, flags=re.IGNORECASE)
    ]
    if not re.match(r"^(?:[*#_`>\s-]*)(?:verdict\s*:\s*)?[*_`]*FAIL\b", first_line, flags=re.IGNORECASE):
        if not any(_ADVERSE_TERM_RE.search(_NEGATED_CLEAN_RE.sub("", ln)) for ln in lines):
            return "INCONCLUSIVE", (issues[:15] if issues else [clean[:600]])
    return "FAIL", (issues[:15] if issues else [clean[:600]])


def parse_pe_verdict(text: str) -> tuple[bool, list[str]]:
    """Backward-compatible wrapper returning True strictly for explicit PASS verdicts."""
    status, issues = classify_pe_verdict(text)
    return (status == "PASS"), issues


def filter_readonly_mcp_tools(mcp_tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return subset of MCP tools matching read-only inspection verbs."""
    ro: list[dict[str, Any]] = []
    for t in mcp_tools:
        name = ((t.get("function") or {}).get("name") or "")
        if READ_ONLY_MCP_NAME_RE.match(name):
            ro.append(t)
    return ro


async def collect_snapshot(session: taskbridge.Session, timeout_sec: int | float = 25) -> dict[str, Any]:
    """Capture workspace path -> {size, mtime_ns} snapshot in task container."""
    if float(timeout_sec) < 1.0:
        return {
            "diff_mode": False,
            "snap": {},
            "collection_failed": True,
            "collection_error": "time_budget",
            "timed_out": True,
            "transport_truncated": False,
            "walk_truncated": False,
        }
    cmd = "python3 - <<'__PLE_SNAP_EOF__'\n" + _SNAPSHOT_ONLY_SCRIPT + "\n__PLE_SNAP_EOF__\n"
    res = await session.exec(cmd, timeout_sec=max(1, int(timeout_sec)))
    transport_truncated = bool(isinstance(res, dict) and res.get("truncated"))
    if not exec_succeeded(res):
        timed_out = bool(isinstance(res, dict) and res.get("timed_out"))
        exit_code = res.get("exit_code") if isinstance(res, dict) else "unknown"
        return {
            "diff_mode": False,
            "snap": {},
            "collection_failed": True,
            "collection_error": "timeout" if timed_out else f"exec_failed(exit_code={exit_code})",
            "timed_out": timed_out,
            "transport_truncated": transport_truncated,
            "walk_truncated": False,
        }
    try:
        parsed = parse_last_json(exec_output(res), dict)
        if not parsed.get("diff_mode") and "snap" in parsed and not isinstance(parsed.get("snap"), dict):
            raise ValueError("snapshot field is not a dict")
        if transport_truncated:
            parsed["transport_truncated"] = True
        return parsed
    except Exception as exc:
        return {
            "diff_mode": False,
            "snap": {},
            "collection_failed": True,
            "collection_error": f"malformed_snapshot({type(exc).__name__})",
            "timed_out": False,
            "transport_truncated": transport_truncated,
            "walk_truncated": False,
        }


async def backup_deliverables(session: taskbridge.Session, paths: list[str], timeout_sec: int = 20) -> list[str]:
    """Snapshot changed deliverables to `/tmp/_ple_backup`, preserving the first valid backup per path."""
    valid = [p for p in paths if isinstance(p, str) and (p.startswith("/") or (len(p) > 2 and p[1:3] in (":\\", ":/")))][:40]
    if not valid:
        return []
    script = (
        "import json, os, shutil, sys\n"
        "dst = '/tmp/_ple_backup'\n"
        "os.makedirs(dst, exist_ok=True)\n"
        "idx_p = os.path.join(dst, 'index.json')\n"
        "existing = {}\n"
        "if os.path.isfile(idx_p):\n"
        "    try: existing = json.load(open(idx_p, 'r'))\n"
        "    except Exception: existing = {}\n"
        "next_slot = max([int(v) for v in existing.values()] + [-1]) + 1\n"
        "copied = []\n"
        "for p in json.loads(sys.argv[1]):\n"
        "    if not os.path.isfile(p) or os.path.getsize(p) == 0:\n"
        "        continue\n"
        "    if p in existing:\n"
        "        bak_old = os.path.join(dst, f'{existing[p]}.bin')\n"
        "        if os.path.isfile(bak_old) and os.path.getsize(bak_old) > 0:\n"
        "            continue\n"
        "    slot = existing.get(p, next_slot)\n"
        "    if slot == next_slot:\n"
        "        next_slot += 1\n"
        "    meta_p = os.path.join(dst, f'{slot}.path')\n"
        "    data_p = os.path.join(dst, f'{slot}.bin')\n"
        "    shutil.copy2(p, data_p)\n"
        "    with open(meta_p, 'w') as f: f.write(p)\n"
        "    existing[p] = slot\n"
        "    copied.append(p)\n"
        "with open(idx_p, 'w') as f: json.dump(existing, f)\n"
        "print(json.dumps(copied))\n"
    )
    cmd = f"python3 -c {shlex.quote(script)} {shlex.quote(json.dumps(valid))}"
    res = await session.exec(cmd, timeout_sec=timeout_sec)
    if not exec_succeeded(res):
        return []
    try:
        return parse_last_json(exec_output(res), list)
    except Exception:
        return []


async def restore_zero_byte_deliverables(session: taskbridge.Session, timeout_sec: int = 20) -> list[str]:
    """Restore any deliverable left 0-byte or deleted if interrupted during a repair pass."""
    script = (
        "import json, os, shutil\n"
        "dst = '/tmp/_ple_backup'\n"
        "restored = []\n"
        "if os.path.isdir(dst):\n"
        "    for fn in sorted(os.listdir(dst)):\n"
        "        if fn.endswith('.path'):\n"
        "            idx = fn[:-5]\n"
        "            orig = open(os.path.join(dst, fn)).read().strip()\n"
        "            bak = os.path.join(dst, f'{idx}.bin')\n"
        "            if os.path.isfile(bak) and (not os.path.isfile(orig) or os.path.getsize(orig) == 0):\n"
        "                os.makedirs(os.path.dirname(orig) or '.', exist_ok=True)\n"
        "                shutil.copy2(bak, orig)\n"
        "                restored.append(orig)\n"
        "print(json.dumps(restored))\n"
    )
    res = await session.exec(f"python3 -c {shlex.quote(script)}", timeout_sec=timeout_sec)
    if not exec_succeeded(res):
        return []
    try:
        return parse_last_json(exec_output(res), list)
    except Exception:
        return []


async def run_layer1_audit(
    session: taskbridge.Session,
    baseline_snapshot: dict[str, dict[str, int]],
    ledger: FactLedger | None,
    timeout_sec: int = 30,
    require_deliverables: bool = True,
    expected_zip_members: list[str] | None = None,
    workdir: str = "",
    require_ifc4: bool = False,
) -> tuple[bool, list[str], list[str]]:
    """Run deterministic L1 audit over newly created/modified files + unresolved hard constraints.

    Returns: `(passed, issues, changed_paths)`.
    """
    # Initialize one overall L1 deadline before snapshot collection, respecting caller & session remaining time.
    caller_budget = max(0.0, float(timeout_sec))
    sess_left_fn = getattr(session, "time_left", None)
    if callable(sess_left_fn):
        try:
            sess_left = sess_left_fn()
            if isinstance(sess_left, (int, float)) and sess_left >= 0:
                caller_budget = min(caller_budget, float(sess_left))
        except Exception:
            pass
    overall_l1_deadline = time.monotonic() + caller_budget
    issues: list[str] = []
    changed: list[str] = []
    truncated_count = 0
    walk_truncated = False
    transport_truncated = False
    collection_failed = False
    collection_error = ""
    budget_exhausted_before_snap = False

    snap_rem = overall_l1_deadline - time.monotonic()
    if snap_rem < 1.0:
        issues.append(
            "[L1_UNCHECKED] Overall Layer 1 time budget exhausted before snapshot collection (status: unchecked)."
        )
        collection_failed = True
        collection_error = "time_budget"
        budget_exhausted_before_snap = True
    else:
        raw_snap = await collect_snapshot(session, timeout_sec=max(1, min(20, int(snap_rem))))
        if not isinstance(raw_snap, dict):
            collection_failed = True
            collection_error = "invalid_snapshot_response"
        else:
            walk_truncated = bool(raw_snap.get("walk_truncated"))
            transport_truncated = bool(raw_snap.get("transport_truncated"))
            collection_failed = bool(raw_snap.get("collection_failed"))
            collection_error = str(raw_snap.get("collection_error") or "")
        if collection_failed:
            changed = []
        elif isinstance(raw_snap, dict) and raw_snap.get("diff_mode"):
            changed = list(raw_snap.get("changed") or [])
            truncated_count = int(raw_snap.get("truncated_count") or 0)
        else:
            snap_map = raw_snap.get("snap", raw_snap) if isinstance(raw_snap, dict) else {}
            changed = diff_snapshot(baseline_snapshot, snap_map)

    deliverable_exts = (
        ".pdf", ".docx", ".xlsx", ".xlsm", ".pptx", ".ifc", ".dxf", ".zip", ".json", ".md", ".csv", ".txt"
    )
    if changed:
        def _is_deliv(path_obj: Any) -> bool:
            ps = str(path_obj)
            p_norm = ps.replace("\\", "/")
            return (not ps.startswith("!")) and (
                "/output/" in p_norm
                or "/submission/" in p_norm
                or ps.lower().endswith(deliverable_exts)
            )
        changed = sorted(changed, key=lambda p: (0 if _is_deliv(p) else 1, str(p)))
    if collection_failed and not budget_exhausted_before_snap:
        detail = collection_error or "snapshot_failed"
        issues.append(
            f"[L1_UNCHECKED] Snapshot collection failed ({detail}; status: unchecked); "
            "verify deliverables directly via bash before finishing."
        )
    if transport_truncated:
        issues.append(
            "[L1_UNCHECKED] Snapshot exec output was truncated by transport limit (status: unchecked); "
            "verify deliverables directly via bash before finishing."
        )
    if walk_truncated:
        issues.append(
            "[L1_UNCHECKED] Snapshot directory walk hit scan limit (status: unchecked); "
            "some workspace files may not have been scanned."
        )
    if truncated_count > 0:
        issues.append(
            f"[L1_UNCHECKED] Snapshot diff capped by count/byte limit ({truncated_count} omitted; status: unchecked)."
        )
    if require_deliverables:
        if not changed and not (transport_truncated or walk_truncated or collection_failed):
            wd_hint = (workdir.rstrip("/") + "/output/") if workdir else "output/"
            issues.append(
                "No modified or newly created deliverable files were detected inside task workdir. "
                f"Create all required output files under `{wd_hint}` (or the exact target path in the prompt inside `{workdir or '.'}`, NEVER outside workdir) before finishing."
            )
        elif changed:
            has_deliverable = any(
                not str(p).startswith("!")
                and (
                    "/output/" in str(p).replace("\\", "/")
                    or "/submission/" in str(p).replace("\\", "/")
                    or str(p).lower().endswith(deliverable_exts)
                )
                for p in changed
            )
            if not has_deliverable:
                issues.append(
                    f"Modified files ({len(changed)}) contain no deliverable outputs under /output/, /submission/, "
                    "or standard output formats (.pdf/.docx/.xlsx/.ifc/.json/.md/.csv). "
                    "Execute your generator script and verify final deliverable files exist on disk."
                )

    if changed:
        for idx in range(0, len(changed), 80):
            batch = changed[idx : idx + 80]
            rem_l1 = overall_l1_deadline - time.monotonic()
            if rem_l1 < 1.0:
                remaining_files = len(changed) - idx
                issues.append(
                    f"[L1_UNCHECKED] Overall Layer 1 time budget exhausted before batch starting at index {idx} "
                    f"({remaining_files} file(s) unchecked; status: unchecked)."
                )
                break
            batch_tmo = max(1, min(int(timeout_sec), int(rem_l1)))
            cmd = (
                f"python3 - {shlex.quote(json.dumps(batch))} {shlex.quote(json.dumps(expected_zip_members or []))} "
                f"{shlex.quote('1' if require_ifc4 else '0')} 1 <<'__PLE_L1_EOF__'\n"
                + _L1_CHECK_FILES_SCRIPT
                + "\n__PLE_L1_EOF__\n"
            )
            res = await session.exec(cmd, timeout_sec=batch_tmo)
            retried_no_scripts = False
            if not exec_succeeded(res):
                rem_retry = overall_l1_deadline - time.monotonic()
                if rem_retry >= 2.0:
                    # Retry transient L1 checker failure/timeout once with script execution disabled
                    # so deliverable generators are never executed twice.
                    retried_no_scripts = True
                    cmd_retry = (
                        f"python3 - {shlex.quote(json.dumps(batch))} {shlex.quote(json.dumps(expected_zip_members or []))} "
                        f"{shlex.quote('1' if require_ifc4 else '0')} 0 <<'__PLE_L1_EOF__'\n"
                        + _L1_CHECK_FILES_SCRIPT
                        + "\n__PLE_L1_EOF__\n"
                    )
                    res = await session.exec(cmd_retry, timeout_sec=max(1, min(int(timeout_sec), int(rem_retry))))
            resp_truncated = bool(isinstance(res, dict) and res.get("truncated"))
            if resp_truncated:
                issues.append(
                    "[L1_UNCHECKED] Layer 1 checker output truncated by transport limit (status: unchecked); "
                    "verify deliverables directly via bash before finishing."
                )
                # Preserve any genuine defects emitted prior to truncation without suppressing them.
                try:
                    partial_parsed = parse_last_json(exec_output(res), dict)
                    issues.extend(partial_parsed.get("issues") or [])
                except Exception:
                    pass
            elif exec_succeeded(res):
                try:
                    parsed = parse_last_json(exec_output(res), dict)
                    issues.extend(parsed.get("issues") or [])
                    skipped_batch = parsed.get("skipped") or []
                    if skipped_batch:
                        issues.append(
                            f"[L1_UNCHECKED] Layer 1 time budget skipped {len(skipped_batch)} file(s) (status: unchecked): "
                            + ", ".join(str(x) for x in skipped_batch[:5])
                        )
                    skipped_scr = parsed.get("skipped_scripts") or []
                    if retried_no_scripts and skipped_scr:
                        issues.append(
                            f"[L1_UNCHECKED] Layer 1 retry skipped re-executing {len(skipped_scr)} script(s) "
                            "to avoid duplicate side effects (status: unchecked): "
                            + ", ".join(str(x) for x in skipped_scr[:5])
                        )
                except Exception as exc:
                    issues.append(f"[L1_UNCHECKED] L1 audit parse warning (status: unchecked): {exc}")
            elif res.get("timed_out"):
                issues.append(
                    f"[L1_UNCHECKED] Layer 1 deliverable audit timed out after {batch_tmo}s (status: unchecked); "
                    "verify deliverables directly via bash before finishing."
                )
            else:
                issues.append(
                    f"[L1_UNCHECKED] Layer 1 deliverable audit failed to execute (exit_code={res.get('exit_code')}, status: unchecked); "
                    "verify deliverables directly via bash before finishing."
                )

    if ledger is not None:
        for fail_fact in ledger.unresolved_hard_constraints():
            issues.append(
                f"Unresolved hard_constraint FAIL [{fail_fact['id']}]: "
                f"{fail_fact['parameter']}={fail_fact['value']} ({fail_fact.get('notes', '')})"
            )

    return (len(issues) == 0), issues, changed
