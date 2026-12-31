"""Tests for Pillar 1 manifest, Pillar 2 ledger, Pillar 3 vision/PDF, Pillar 4 sandbox, Pillar 5 gates, and MCPHub."""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

HARNESS_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HARNESS_ROOT))

import harness  # noqa: E402
from tools import exec_output, exec_succeeded, ledger, manifest, parse_last_json, pe_gate, sandbox, vision  # noqa: E402


class _MockSession:
    def __init__(self, tmp_dir: Path, time_sec: float | None = 3600.0) -> None:
        self.tmp_dir = tmp_dir
        self.workdir = str(tmp_dir)
        self.instruction = "Design and output report."
        self.limits = {"agent_timeout_sec": time_sec, "exec_timeout_sec": 600, "max_output_bytes": 100000, "max_write_bytes": 10000000}
        self.mcp_servers = []
        self.final_message = ""
        self._rem = time_sec
        self.exec_calls: list[str] = []

    def time_left(self) -> float | None:
        return self._rem

    def _resolve(self, p: str) -> Path:
        pp = Path(p)
        if pp.is_absolute() and pp.exists():
            return pp
        if p.startswith("/tmp/"):
            return self.tmp_dir / ("_tmp_" + Path(p).name)
        return self.tmp_dir / p

    async def exec(self, command: str, timeout_sec: int = 120) -> dict:
        import shlex

        self.exec_calls.append(command)
        adapted = command.replace("/tmp/_ple_view_img.png", str(self.tmp_dir / "_tmp__ple_view_img.png"))
        adapted = adapted.replace("/tmp/_ple_view_pdf.png", str(self.tmp_dir / "_tmp__ple_view_pdf.png"))
        if "mkdir -p /tmp/_ple_runtime" in adapted:
            (self.tmp_dir / "_runtime").mkdir(exist_ok=True)
            return {"exit_code": 0, "output": "", "truncated": False, "timed_out": False}
        if adapted.lstrip().startswith("rm -f "):
            for tok in shlex.split(adapted)[2:]:
                p = self._resolve(tok)
                if p.exists():
                    p.unlink()
            return {"exit_code": 0, "output": "", "truncated": False, "timed_out": False}
        if "<<" in adapted:
            first, rest = adapted.split("\n", 1)
            marker = first.split("<<")[1].strip().strip("'\"")
            body, _ = rest.rsplit(marker, 1)
            tokens = shlex.split(first.split("<<")[0])
            script_args = tokens[2:] if len(tokens) > 2 else []
            proc = subprocess.run([sys.executable, "-c", body, *script_args], cwd=str(self.tmp_dir), capture_output=True, text=True, timeout=timeout_sec)
            combined = proc.stdout + (("\n" + proc.stderr) if proc.stderr else "")
            return {"exit_code": proc.returncode, "output": combined, "truncated": False, "timed_out": False}
        tokens = shlex.split(adapted)
        if tokens and tokens[0] in ("python", "python3"):
            tokens[0] = sys.executable
            proc = subprocess.run(tokens, cwd=str(self.tmp_dir), capture_output=True, text=True, timeout=timeout_sec)
            combined = proc.stdout + (("\n" + proc.stderr) if proc.stderr else "")
            return {"exit_code": proc.returncode, "output": combined, "truncated": False, "timed_out": False}
        proc = subprocess.run(adapted, shell=True, cwd=str(self.tmp_dir), capture_output=True, text=True, timeout=timeout_sec)
        combined = proc.stdout + (("\n" + proc.stderr) if proc.stderr else "")
        return {"exit_code": proc.returncode, "output": combined, "truncated": False, "timed_out": False}

    async def read_file(self, path: str) -> bytes:
        target = self._resolve(path)
        if target.is_dir():
            raise IsADirectoryError(f"could not read {path}: is a directory")
        return target.read_bytes()

    async def write_file(self, path: str, data: bytes | str, append: bool = False) -> int:
        target = self._resolve(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        raw = data.encode("utf-8") if isinstance(data, str) else data
        mode = "ab" if append else "wb"
        with open(target, mode) as f:
            f.write(raw)
        return len(raw)

    async def log(self, text: str) -> None:
        return None

    async def usage(self, model: str, input_tokens: int = 0, output_tokens: int = 0, cache_read_tokens: int = 0) -> None:
        return None


class TestToolsAndGates(unittest.TestCase):
    def test_manifest_probe_and_truncation_cascade(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            import openpyxl

            wb = openpyxl.Workbook()
            wb.active.title = "FeederSchedule"
            wb.create_sheet("Summary")
            wb.save(root / "E-101_ADDENDUM_REV_2.xlsx")
            (root / "spec.pdf").write_bytes(b"%PDF-1.4\n1 0 obj << /Type /Page >> endobj\n2 0 obj << /Type /Page >> endobj\n")
            (root / "note.eml").write_text("Subject: RFI #42 Clarification\n\nBody text.", encoding="utf-8")
            app_tools = root / "ui_noise"
            app_tools.mkdir()
            for i in range(260):
                (app_tools / f"Comp{i}.tsx").write_text("export const x = 1;", encoding="utf-8")

            proc = subprocess.run(
                [sys.executable, "-c", manifest.TASK_PROBE_SCRIPT],
                cwd=str(root),
                capture_output=True,
                text=True,
                check=True,
            )
            parsed = json.loads(proc.stdout.strip().splitlines()[-1])
            self.assertGreaterEqual(parsed["total_files"], 263)
            self.assertTrue(any("addendum" in (w.get("flags") or []) or "rev" in (w.get("flags") or []) for w in parsed["warnings"]))
            # Engineering files inspected even when 260+ .tsx files exist.
            xlsx_rec = next((e for e in parsed["entries"] if e["path"].endswith("E-101_ADDENDUM_REV_2.xlsx")), None)
            self.assertIsNotNone(xlsx_rec)
            self.assertEqual(xlsx_rec.get("meta", {}).get("sheets"), ["FeederSchedule", "Summary"])

            summary = manifest.format_manifest_summary(parsed, max_chars=900)
            self.assertLessEqual(len(summary), 900)
            self.assertIn("E-101_ADDENDUM_REV_2.xlsx", summary)
            self.assertIn("</workspace_index>", summary)

            before = {"/app/in.xlsx": {"size": 100, "mtime_ns": 1}}
            after = {
                "/app/in.xlsx": {"size": 100, "mtime_ns": 1},
                "/app/out.xlsx": {"size": 200, "mtime_ns": 2},
                "/app/tools/.apps_data/state.json": {"size": 50, "mtime_ns": 2},
            }
            self.assertEqual(manifest.diff_snapshot(before, after), ["/app/out.xlsx"])

    def test_ledger_schema_validation_and_hard_constraints(self) -> None:
        fl = ledger.FactLedger()
        r1 = json.loads(fl.handle({
            "action": "record",
            "parameter": "Voltage Drop",
            "value": "4.2",
            "unit": "%",
            "kind": "hard_constraint",
            "status": "FAIL",
            "code_clause": "NEC 215.2(A)(4)",
        }))
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["fact"]["id"], "F-001")
        self.assertEqual(len(fl.unresolved_hard_constraints()), 1)

        r_bad = json.loads(fl.handle({"action": "record", "parameter": "X", "value": "1", "status": "BOGUS"}))
        self.assertFalse(r_bad["ok"])

        fl.handle({"action": "update", "id": "F-001", "status": "PASS", "value": "2.4"})
        self.assertEqual(len(fl.unresolved_hard_constraints()), 0)
        self.assertIn("NEC 215.2(A)(4)", fl.render_compact())

    def test_vision_image_resize_crop_and_rolling_eviction(self) -> None:
        async def _run() -> None:
            buf = io.BytesIO()
            Image.new("RGB", (3200, 1600), color=(30, 90, 180)).save(buf, format="PNG")
            norm, mime, orig_sz, sent_sz = await vision.normalize_image_bytes(buf.getvalue(), crop_box=(0.25, 0.25, 0.75, 0.75), max_dim=1024)
            self.assertEqual(orig_sz, (3200, 1600))
            self.assertLessEqual(max(sent_sz), 1024)
            self.assertLessEqual(len(norm), vision.MAX_IMAGE_BYTES)
            self.assertIn(mime, ("image/png", "image/jpeg"))

            with tempfile.TemporaryDirectory() as td:
                sess = _MockSession(Path(td))
                img_path = Path(td) / "sheet.png"
                img_path.write_bytes(buf.getvalue())
                out_txt, pending = await vision.inspect_image_tool(sess, {"path": str(img_path), "crop_box": [0.0, 0.0, 0.5, 0.5]})
                meta = json.loads(out_txt)
                self.assertTrue(meta["ok"])
                self.assertIsNotNone(pending)

                # Invalid box validation
                bad_txt, bad_p = await vision.inspect_image_tool(sess, {"path": str(img_path), "crop_box": [0.8, 0.0, 0.2, 1.0]})
                self.assertFalse(json.loads(bad_txt)["ok"])
                self.assertIsNone(bad_p)

                # PDF fallback when text-only / no rasterizer
                pdf_p = Path(td) / "blank.pdf"
                pdf_p.write_bytes(b"%PDF-1.4\n1 0 obj << /Type /Page >> endobj\n")
                pdf_txt, _ = await vision.inspect_pdf_tool(sess, {"path": str(pdf_p), "page": 1})
                self.assertTrue(json.loads(pdf_txt)["ok"])

            msgs = [
                {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "u1"}}]},
                {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "u2"}}]},
                {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "u3"}}]},
                {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "u4"}}]},
            ]
            dropped = vision.prune_old_images(msgs, max_images=3)
            self.assertEqual(dropped, 1)
            self.assertEqual(msgs[0]["content"][0]["type"], "text")
            self.assertEqual(msgs[1]["content"][0]["type"], "image_url")

        asyncio.run(_run())

    def test_sandbox_eng_helpers_units_and_xlsx_audit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            helper_file = Path(td) / "eng_helpers.py"
            helper_file.write_text(sandbox.ENG_HELPERS_SOURCE, encoding="utf-8")
            spec = importlib.util.spec_from_file_location("ple_eng_helpers_test", helper_file)
            mod = importlib.util.module_from_spec(spec)
            assert spec and spec.loader
            spec.loader.exec_module(mod)

            # Fallback unit conversion check (kW -> BTU/h, to_si, kVA/V)
            btuh = mod.convert(10.0, "kW", "btu/h")
            self.assertAlmostEqual(btuh, 34121.4, delta=15.0)
            si_val, si_unit = mod.to_si(10.0, "kW")
            self.assertAlmostEqual(si_val, 10000.0)
            self.assertEqual(si_unit, "W")
            self.assertEqual(mod.to_si(250.0, "kVA"), (250000.0, "VA"))
            self.assertAlmostEqual(mod.convert(100.0, "kWh", "btu"), 341214.16, delta=5.0)
            self.assertAlmostEqual(mod.convert(212.0, "degF", "degC"), 100.0, places=4)
            self.assertEqual(mod.to_si(25.0, "degC"), (298.15, "K"))
            self.assertAlmostEqual(mod.npv(0.10, [-100.0, 55.0, 60.5]), 0.0, places=6)
            self.assertAlmostEqual(mod.crf(0.05, 25), 0.070952, places=5)
            vd = mod.voltage_drop_pct(100.0, 50.0, 0.387, 480.0, phase=3, x_ohm_per_km=0.148, pf=0.85)
            self.assertGreater(vd, 0.5)
            self.assertLess(vd, 1.5)
            with self.assertRaises(ValueError):
                mod.convert(5.0, "m", "psi")

            import openpyxl

            bad_wb = openpyxl.Workbook()
            ws = bad_wb.active
            ws["A1"] = "=1/0"
            ws["B1"] = "#REF!"
            bad_path = Path(td) / "bad.xlsx"
            bad_wb.save(bad_path)
            res = mod.audit_xlsx(str(bad_path), recalc=False)
            self.assertFalse(res["ok"])
            self.assertGreaterEqual(len(res["errors"]), 1)
            self.assertIn("Sheet!A1", res["uncached_formulas"])

            good_wb = openpyxl.Workbook()
            good_wb.active["A1"] = 42.5
            good_path = Path(td) / "good.xlsx"
            good_wb.save(good_path)
            self.assertTrue(mod.audit_xlsx(str(good_path), recalc=False)["ok"])

            ifc_path = Path(td) / "stub.ifc"
            ifc_path.write_text("ISO-10303-21;\nHEADER;\nFILE_SCHEMA(('IFC4'));\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n", encoding="utf-8")
            ifc_res = mod.audit_ifc_summary(str(ifc_path))
            self.assertEqual(ifc_res["schema"], "IFC4")
            self.assertIn("ok", ifc_res)
            topo_res = mod.audit_ifc_topology(str(ifc_path))
            self.assertIn("ok", topo_res)

            ws_sub = Path(td) / "search_tree" / "letters"
            ws_sub.mkdir(parents=True, exist_ok=True)
            (ws_sub / "approval.md").write_text("Approval letter TM-22-500041 Condition 14 governs common areas.\n", encoding="utf-8")
            import zipfile as _zfw
            docx_f = ws_sub / "memo.docx"
            with _zfw.ZipFile(docx_f, "w") as zf:
                zf.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Item 2.36 equals 10 EA</w:t></w:r></w:p></w:body></w:document>')
            gres = mod.grep_workspace(r"Condition 14|Item 2\.36", root=str(Path(td) / "search_tree"))
            self.assertTrue(gres["ok"])
            self.assertGreaterEqual(len(gres["hits"]), 2)

    def test_pe_gate_verdicts_readonly_and_mcp_budget(self) -> None:
        self.assertEqual(pe_gate.parse_pe_verdict("PASS\nEverything checks out."), (True, []))
        self.assertEqual(pe_gate.parse_pe_verdict("**PASS**\nVerified."), (True, []))
        self.assertEqual(pe_gate.parse_pe_verdict("### Verdict: PASS — clean"), (True, []))
        ok, issues = pe_gate.parse_pe_verdict("FAIL:\n1. Wrong voltage drop\n2. Missing cover sheet")
        self.assertFalse(ok)
        self.assertEqual(len(issues), 2)

        mcp_tools = [
            {"type": "function", "function": {"name": "mcp_apps__get_project_info", "parameters": {}}},
            {"type": "function", "function": {"name": "mcp_apps__update_pipe_size", "parameters": {}}},
            {"type": "function", "function": {"name": "mcp_apps__list_panels", "parameters": {}}},
        ]
        ro = pe_gate.filter_readonly_mcp_tools(mcp_tools)
        ro_names = [t["function"]["name"] for t in ro]
        self.assertEqual(ro_names, ["mcp_apps__get_project_info", "mcp_apps__list_panels"])

        # Layer 1 file error & readonly tool rejection check
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as td:
                sess = _MockSession(Path(td))
                cfg = harness.HarnessConfig(
                    model="google-cloud/gpt-oss-120b",
                    base_url="http://mock/v1",
                    api_key="k",
                    enable_manifest=True,
                    enable_ledger=True,
                    enable_vision=True,
                    enable_sandbox=False,
                    enable_pe_mode="1",
                    enable_cache=True,
                    max_pe_reviews=1,
                    max_l1_retries=2,
                    pe_max_turns=4,
                    tool_result_chars=30000,
                    keep_recent_results=12,
                    max_images=3,
                    finish_margin_sec=180,
                    pe_cutoff_sec=600,
                )
                agent = harness.EngineeringAgent(sess, cfg, client=object())  # type: ignore[arg-type]
                # gpt-oss-120b suppresses vision tools cleanly
                wtools = [t["function"]["name"] for t in agent.worker_tools()]
                self.assertNotIn("view_image", wtools)
                self.assertNotIn("view_pdf", wtools)
                self.assertFalse(vision.is_vision_capable("deepseek-v4-pro"))
                self.assertTrue(vision.is_vision_capable("deepseek-flash"))

                ro_res, _ = await agent.run_tool("bash", '{"command": "rm -rf /"}', readonly_mode=True)
                self.assertIn("forbidden", ro_res)
                rw_fact, _ = await agent.run_tool("manage_facts", '{"action":"record","parameter":"X","value":"1"}', readonly_mode=True)
                self.assertIn("only", rw_fact)

                # Test L1 catching corrupted xlsx created after baseline
                bad_xlsx = Path(td) / "deliverable.xlsx"
                import openpyxl

                wb = openpyxl.Workbook()
                wb.active["A1"] = "#DIV/0!"
                wb.save(bad_xlsx)
                l1_ok, l1_issues, _ = await pe_gate.run_layer1_audit(sess, {}, agent.ledger)
                self.assertFalse(l1_ok)
                self.assertTrue(any("#DIV/0!" in i for i in l1_issues))

                # Test MCPHub server-name prefix with underscores & image block extraction
                img_buf = io.BytesIO()
                Image.new("RGB", (64, 64), (10, 20, 30)).save(img_buf, format="PNG")
                class _FakeMCP:
                    async def call_tool(self, n, a):
                        return {
                            "content": [
                                {"type": "text", "text": f"called:{n}"},
                                {"type": "image", "data": base64.b64encode(img_buf.getvalue()).decode()},
                            ],
                            "isError": False,
                        }
                agent.mcp.clients["eng_app_v2"] = _FakeMCP()  # type: ignore[assignment]
                cfg2 = harness.HarnessConfig(
                    model="google-cloud/gemini-4-neon",
                    base_url="http://mock/v1", api_key="k",
                    enable_manifest=True, enable_ledger=True, enable_vision=True,
                    enable_sandbox=False, enable_pe_mode="1", enable_cache=True,
                    max_pe_reviews=1, max_l1_retries=2, pe_max_turns=4,
                    tool_result_chars=30000, keep_recent_results=12, max_images=3,
                    finish_margin_sec=180, pe_cutoff_sec=600,
                )
                agent2 = harness.EngineeringAgent(sess, cfg2, client=object())  # type: ignore[arg-type]
                agent2.mcp.clients = agent.mcp.clients
                txt_mcp, img_mcp = await agent2.run_tool("mcp_eng_app_v2__get__drawing_info", "{}")
                self.assertIn("called:get__drawing_info", txt_mcp)
                self.assertIsNotNone(img_mcp)

                # Test build_workspace_manifest and stage_eng_helpers under real taskbridge exec schema
                staged = await sandbox.stage_eng_helpers(sess)
                self.assertTrue(staged)
                self.assertTrue((Path(td) / "_tmp_eng_helpers.py").exists())
                summary, _snap, mstats = await manifest.build_workspace_manifest(sess)
                self.assertTrue(mstats["ok"], mstats)
                self.assertGreaterEqual(mstats["files"], 1)
                self.assertIn("deliverable.xlsx", summary)
                self.assertTrue(exec_succeeded({"exit_code": 0, "output": "ok", "truncated": False, "timed_out": False}))
                self.assertFalse(exec_succeeded({"exit_code": 0, "output": "", "truncated": True, "timed_out": True}))
                self.assertEqual(
                    parse_last_json("warn 1\n{\"ok\": true, \"n\": 7}\nEOF marker not found\n", dict)["n"],
                    7,
                )

                # Test Layer 2 PE audit forces explicit verdict when pe_max_turns exhausts on tool calls
                calls: list[list[dict] | None] = []

                class _ExhaustingPEAgent(harness.EngineeringAgent):
                    async def complete(self, messages, tools, *, role_label="worker", update_final=True):  # type: ignore[override]
                        calls.append(tools)
                        if tools is not None:
                            return harness.LLMReply(
                                content="",
                                tool_calls=[{
                                    "id": f"tc_{len(calls)}",
                                    "type": "function",
                                    "function": {"name": "read_file", "arguments": '{"path":"deliverable.xlsx"}'},
                                }],
                            )
                        return harness.LLMReply(content="FAIL:\n1. Deliverable workbook contains #DIV/0! error.")

                pe_cfg = harness.HarnessConfig(
                    model="google-cloud/gemini-4-neon",
                    base_url="http://mock/v1", api_key="k",
                    enable_manifest=True, enable_ledger=True, enable_vision=True,
                    enable_sandbox=False, enable_pe_mode="1", enable_cache=True,
                    max_pe_reviews=1, max_l1_retries=2, pe_max_turns=2,
                    tool_result_chars=30000, keep_recent_results=12, max_images=3,
                    finish_margin_sec=180, pe_cutoff_sec=600,
                )
                pe_agent = _ExhaustingPEAgent(sess, pe_cfg, client=object())  # type: ignore[arg-type]
                pe_ok, pe_issues = await pe_agent._run_layer2_pe_review("Check workbook", [str(bad_xlsx)], "Done.")
                self.assertEqual(len(calls), 3)
                self.assertIsNotNone(calls[0])
                self.assertIsNotNone(calls[1])
                self.assertIsNone(calls[2])
                self.assertFalse(pe_ok)
                self.assertTrue(any("#DIV/0!" in it for it in pe_issues))

                # Test Office XML extraction (.docx & .xlsx) in readonly read_file and binary guard
                import zipfile as _zf

                docx_p = Path(td) / "memo.docx"
                doc_xml = (
                    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                    '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
                    "<w:p><w:r><w:t>Certified D=118 min</w:t></w:r></w:p>"
                    "<w:tbl><w:tr><w:tc><w:p><w:r><w:t>S</w:t></w:r></w:p></w:tc>"
                    "<w:tc><w:p><w:r><w:t>131 min</w:t></w:r></w:p></w:tc></w:tr></w:tbl>"
                    "</w:body></w:document>"
                )
                with _zf.ZipFile(docx_p, "w") as z:
                    z.writestr("word/document.xml", doc_xml)
                ro_docx, _ = await agent2.run_tool("read_file", json.dumps({"path": str(docx_p)}), readonly_mode=True)
                self.assertIn("Certified D=118 min", ro_docx)
                self.assertIn("| S | 131 min |", ro_docx)

                ro_xlsx, _ = await agent2.run_tool("read_file", json.dumps({"path": str(bad_xlsx)}), readonly_mode=True)
                self.assertIn("[EXCEL_ERROR]", ro_xlsx)
                self.assertIn("#DIV/0!", ro_xlsx)

                raw_zip = Path(td) / "archive.bin"
                raw_zip.write_bytes(b"PK\x03\x04abcdefg")
                ro_bin, _ = await agent2.run_tool("read_file", json.dumps({"path": str(raw_zip)}), readonly_mode=True)
                self.assertFalse(json.loads(ro_bin)["ok"])

                # Test read_file directory listing inside read-only PE mode
                ro_dir, _ = await agent2.run_tool("read_file", json.dumps({"path": str(td)}), readonly_mode=True)
                dir_info = json.loads(ro_dir)
                self.assertTrue(dir_info["ok"], dir_info)
                self.assertTrue(any("memo.docx" in e for e in dir_info["entries"]))

                # Test _run_layer2_pe_review includes Workspace Index excerpt
                captured_pe_prompts: list[str] = []

                class _PromptCapturePE(harness.EngineeringAgent):
                    async def complete(self, messages, tools, *, role_label="worker", update_final=True):  # type: ignore[override]
                        captured_pe_prompts.append(str(messages[-1]["content"]))
                        return harness.LLMReply(content="PASS\nChecked all inputs.")

                cap_agent = _PromptCapturePE(sess, pe_cfg, client=object())  # type: ignore[arg-type]
                cap_agent.manifest_text = "<workspace_index>\n  project/spec.pdf\n</workspace_index>"
                cap_ok, _ = await cap_agent._run_layer2_pe_review(
                    "Check spec",
                    [str(docx_p)],
                    "Done.",
                    prior_issues=["Fix time crossing to 176 min"],
                )
                self.assertTrue(cap_ok)
                self.assertIn("project/spec.pdf", captured_pe_prompts[0])
                self.assertIn("Prior PE Audit Defects", captured_pe_prompts[0])
                self.assertIn("176 min", captured_pe_prompts[0])

                env_cfg = harness.HarnessConfig.from_env()
                self.assertEqual(env_cfg.max_pe_reviews, 2)
                self.assertEqual(env_cfg.max_l1_retries, 3)

                # Test valid IFERROR formula referencing "#N/A" inside <f> does not false-positive L1
                with tempfile.TemporaryDirectory() as td2:
                    sess2 = _MockSession(Path(td2))
                    iferr_xlsx = Path(td2) / "safe_formula.xlsx"
                    sheet_xml = (
                        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
                        '<row r="1"><c r="A1" t="s"><f>IFERROR(1/0,"#N/A")</f><v>OK</v></c></row>'
                        "</sheetData></worksheet>"
                    )
                    with _zf.ZipFile(iferr_xlsx, "w") as zx:
                        zx.writestr("xl/worksheets/sheet1.xml", sheet_xml)
                    ok_iferr, issues_iferr, _ = await pe_gate.run_layer1_audit(sess2, {}, agent2.ledger)
                    self.assertTrue(ok_iferr, issues_iferr)

                    spill_xlsx = Path(td2) / "spill_err.xlsx"
                    spill_xml = (
                        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
                        '<row r="1"><c r="A1" t="e"><v>#SPILL!</v></c></row>'
                        "</sheetData></worksheet>"
                    )
                    with _zf.ZipFile(spill_xlsx, "w") as zx:
                        zx.writestr("xl/worksheets/sheet1.xml", spill_xml)
                    ok_spill, issues_spill, _ = await pe_gate.run_layer1_audit(sess2, {}, agent2.ledger)
                    self.assertFalse(ok_spill)
                    self.assertTrue(any("#SPILL!" in i for i in issues_spill))

                    bad_py = Path(td2) / "solution.py"
                    bad_py.write_text("def broken(:\n  pass\n", encoding="utf-8")
                    ok_py, issues_py, _ = await pe_gate.run_layer1_audit(sess2, {}, agent2.ledger)
                    self.assertFalse(ok_py)
                    self.assertTrue(any("SyntaxError" in i for i in issues_py))

                # Assert worker gets full MANAGE_FACTS_SCHEMA while PE remains read-only list schema
                w_mf = next(t for t in agent2.worker_tools() if t["function"]["name"] == "manage_facts")
                p_mf = next(t for t in agent2.pe_tools() if t["function"]["name"] == "manage_facts")
                self.assertIn("record", w_mf["function"]["parameters"]["properties"]["action"]["enum"])
                self.assertEqual(p_mf["function"]["parameters"]["properties"]["action"]["enum"], ["list"])

                # Assert write_file & edit_file refuse binary Office/PDF/ZIP extensions (prevents BadZipFile)
                wf_docx, _ = await agent2.run_tool("write_file", '{"path":"/tmp/out.docx","content":"plain text"}')
                ef_xlsx, _ = await agent2.run_tool("edit_file", '{"path":"/tmp/out.xlsx","old_text":"a","new_text":"b"}')
                self.assertFalse(json.loads(wf_docx)["ok"])
                self.assertFalse(json.loads(ef_xlsx)["ok"])
                self.assertFalse(vision.is_vision_capable("qwen3-8b-awq"))

                # Test MCPHub.find_tools directly via mcp_find
                agent2.mcp.schemas_by_server["eng_app_v2"] = [{
                    "name": "get_pipe_sizing",
                    "description": "Query pipe diameter",
                    "schema": {"type": "function", "function": {"name": "mcp_eng_app_v2__get_pipe_sizing", "parameters": {"type": "object", "properties": {}}}},
                }]
                found_txt, _ = await agent2.run_tool("mcp_find", '{"query":"pipe"}')
                self.assertIn("get_pipe_sizing", found_txt)

                # Test view_pdf rejects .png and view_image nudges on >4 repeats of same sheet
                png_sheet = Path(td) / "plan.png"
                Image.new("RGB", (64, 64), (100, 120, 140)).save(png_sheet, format="PNG")
                pdf_on_png, _ = await agent2.run_tool("view_pdf", json.dumps({"path": str(png_sheet)}))
                self.assertFalse(json.loads(pdf_on_png)["ok"])
                for i in range(5):
                    vtxt, _ = await agent2.run_tool("view_image", json.dumps({"path": str(png_sheet)}))
                self.assertIn("Inspected 'plan.png' 5 times", vtxt)

                # Test Layer 1 catching nested #DIV/0! xlsx inside .zip + bad IFC/PDF deliverables
                zip_bad = Path(td) / "submission.zip"
                with _zf.ZipFile(zip_bad, "w") as zf:
                    zf.write(bad_xlsx, arcname="nested/deliverable.xlsx")
                bad_ifc = Path(td) / "model.ifc"
                bad_ifc.write_text("NOT_A_VALID_IFC_STEP_HEADER", encoding="utf-8")
                bad_pdf = Path(td) / "drawing.pdf"
                bad_pdf.write_bytes(b"NOTPDF")
                l1_zip_ok, l1_zip_issues, _ = await pe_gate.run_layer1_audit(sess, {}, agent2.ledger)
                self.assertFalse(l1_zip_ok)
                joined = "\n".join(l1_zip_issues)
                self.assertIn("#DIV/0!", joined)
                self.assertIn("submission.zip!/nested/deliverable.xlsx", joined)
                self.assertIn("IFC", joined)
                self.assertIn("PDF", joined)

                # Test L1 rejecting empty workspace, script-only changes, and crashing output/solution.py
                with tempfile.TemporaryDirectory() as td_empty:
                    sess_empty = _MockSession(Path(td_empty))
                    ok_empty, issues_empty, ch_empty = await pe_gate.run_layer1_audit(sess_empty, {}, agent2.ledger)
                    self.assertFalse(ok_empty)
                    self.assertEqual(ch_empty, [])
                    self.assertIn("No modified or newly created deliverable", "\n".join(issues_empty))

                    scratch_py = Path(td_empty) / "scratch.py"
                    scratch_py.write_text("x = 1\n", encoding="utf-8")
                    ok_py, issues_py, _ = await pe_gate.run_layer1_audit(sess_empty, {}, agent2.ledger)
                    self.assertFalse(ok_py)
                    self.assertIn("no deliverable outputs", "\n".join(issues_py))

                    out_dir = Path(td_empty) / "output"
                    out_dir.mkdir(parents=True, exist_ok=True)
                    bad_sol = out_dir / "solution.py"
                    bad_sol.write_text("raise ZeroDivisionError('boom')\n", encoding="utf-8")
                    ok_sol, issues_sol, _ = await pe_gate.run_layer1_audit(sess_empty, {}, agent2.ledger)
                    self.assertFalse(ok_sol)
                    self.assertIn("ZeroDivisionError", "\n".join(issues_sol))
                self.assertFalse(harness._instruction_expects_files("Verify output OK."))
                self.assertTrue(harness._instruction_expects_files("Generate /app/output/memo.docx"))
                self.assertTrue(harness._instruction_expects_files("Please write hello.txt"))

                # Test PE layer rejecting blind PASS emitted with 0 read/inspection tool calls
                class _BlindThenInspectPE(harness.EngineeringAgent):
                    def __init__(self, *args, **kwargs):
                        super().__init__(*args, **kwargs)
                        self.call_idx = 0
                        self.saw_rejection = False

                    async def complete(self, messages, tools, *, role_label="worker", update_final=True):  # type: ignore[override]
                        self.call_idx += 1
                        if self.call_idx == 1:
                            return harness.LLMReply(content="PASS\nLooks fine without reading.")
                        if self.call_idx == 2:
                            self.saw_rejection = "VERDICT REJECTED" in str(messages[-1]["content"])
                            return harness.LLMReply(
                                content="Inspecting deliverable",
                                tool_calls=[{
                                    "id": "pe_read_1",
                                    "type": "function",
                                    "function": {"name": "read_file", "arguments": json.dumps({"path": str(docx_p)})},
                                }],
                            )
                        return harness.LLMReply(content="FAIL:\n1. Verified calculation defect after inspection")

                blind_cfg = harness.HarnessConfig(**{**pe_cfg.__dict__, "pe_max_turns": 4})
                blind_agent = _BlindThenInspectPE(sess, blind_cfg, client=object())  # type: ignore[arg-type]
                blind_ok, blind_issues = await blind_agent._run_layer2_pe_review("Check spec", [str(docx_p)], "Done.")
                self.assertTrue(blind_agent.saw_rejection)
                self.assertFalse(blind_ok)
                self.assertEqual(len(blind_issues), 1)
                self.assertIn("Verified calculation defect", blind_issues[0])

                # Test empty bash guard (never calls session.exec), ZIP member rebuild hint, & worker turn cap
                prev_exec = len(sess.exec_calls)
                empty_bash, _ = await agent2.run_tool("bash", '{"command": "   "}')
                self.assertFalse(json.loads(empty_bash)["ok"])
                self.assertEqual(len(sess.exec_calls), prev_exec)

                with tempfile.TemporaryDirectory() as td_zip:
                    sess_z = _MockSession(Path(td_zip))
                    bad_z = Path(td_zip) / "submission_json.zip"
                    with _zf.ZipFile(bad_z, "w") as zf:
                        zf.writestr("temporary_works.json", "{bad json")
                    ok_zj, issues_zj, _ = await pe_gate.run_layer1_audit(sess_z, {}, agent2.ledger)
                    self.assertFalse(ok_zj)
                    self.assertIn("rebuild submission_json.zip", "\n".join(issues_zj))

                    # Test submission.zip path-prefix, .keep junk, empty CSV, and missing extracted archive deliverables
                    sub_zip = Path(td_zip) / "submission.zip"
                    with _zf.ZipFile(sub_zip, "w") as zf:
                        zf.writestr("filesystem/task/output/disposition_register.csv", "a,b\n")
                        zf.writestr(".keep", "")
                    zip_prompt = (
                        "# Deliverable\nWrite `output/submission.zip` containing at its root:\n"
                        "1. `disposition_register.csv`\n"
                        "**2. `foundation_geometry.json`**\n"
                    )
                    exp_zip = harness._extract_expected_zip_members(zip_prompt)
                    self.assertEqual(exp_zip, ["disposition_register.csv", "foundation_geometry.json"])
                    ok_sz, issues_sz, _ = await pe_gate.run_layer1_audit(
                        sess_z, {}, agent2.ledger, expected_zip_members=exp_zip,
                    )
                    self.assertFalse(ok_sz)
                    joined_sz = "\n".join(issues_sz)
                    self.assertIn("workspace/output directory prefix", joined_sz)
                    self.assertIn("foundation_geometry.json", joined_sz)
                    self.assertIn("no data rows", joined_sz)
                    self.assertIn("rm -f", joined_sz)

                    with _zf.ZipFile(sub_zip, "w") as zf:
                        zf.writestr("disposition_register.csv", "a,b\n1,2\n")
                        zf.writestr("foundation_geometry.json", '{"pads": []}')
                    bad_z.unlink()
                    ok_sz_good, issues_sz_good, _ = await pe_gate.run_layer1_audit(
                        sess_z, {}, agent2.ledger, expected_zip_members=exp_zip,
                    )
                    self.assertTrue(ok_sz_good, msg=f"unexpected issues: {issues_sz_good}")

                # Test multiline python3 -c SyntaxError emits clean write_file hint
                class _SyntaxBashSession(_MockSession):
                    async def exec(self, cmd: str, timeout_sec: int = 30) -> dict:
                        self.exec_calls.append(cmd)
                        return {"exit_code": 2, "stdout": "", "stderr": '  File "<string>", line 2\nSyntaxError: unterminated string literal'}

                syn_sess = _SyntaxBashSession(Path(td))
                syn_agent = harness.EngineeringAgent(syn_sess, cfg, client=object())  # type: ignore[arg-type]
                syn_out, _ = await syn_agent.run_tool("bash", json.dumps({"command": 'python3 -c "print("""hi)"'}))
                self.assertIn("write_file", json.loads(syn_out).get("hint", ""))

                # Test L1 rejecting IFC solution.py ignoring sys.argv[1] and empty IFC stub files
                with tempfile.TemporaryDirectory() as td_ifc:
                    sess_ifc = _MockSession(Path(td_ifc))
                    out_ifc_dir = Path(td_ifc) / "output"
                    out_ifc_dir.mkdir(parents=True, exist_ok=True)
                    sol_ignore = out_ifc_dir / "solution.py"
                    sol_ignore.write_text("# uses model.ifc\nopen('model.ifc','w').write('x')\n", encoding="utf-8")
                    ok_ig, issues_ig, _ = await pe_gate.run_layer1_audit(sess_ifc, {}, agent2.ledger)
                    self.assertFalse(ok_ig)
                    self.assertIn("model.ifc", "\n".join(issues_ig))

                    sol_ignore.write_text(
                        "import sys\n"
                        "import eng_helpers as eh\n"
                        "out = sys.argv[1] if len(sys.argv) > 1 else 'output/model.ifc'\n",
                        encoding="utf-8",
                    )
                    ok_eh, issues_eh, _ = await pe_gate.run_layer1_audit(sess_ifc, {}, agent2.ledger)
                    self.assertFalse(ok_eh)
                    self.assertTrue(any("eng_helpers" in it for it in issues_eh))

                    sol_ignore.write_text(
                        "import sys\n"
                        "out = sys.argv[1] if len(sys.argv) > 1 else 'output/model.ifc'\n"
                        "open(out, 'w').write(\"ISO-10303-21;\\nHEADER;\\nFILE_SCHEMA(('IFC4X3'));\\nENDSEC;\\nDATA;\\n#1=IFCPROJECT();\\n#2=IFCWALL();\\n#3=IFCSLAB();\\nENDSEC;\\nEND-ISO-10303-21;\\n\")\n",
                        encoding="utf-8",
                    )
                    ok_x3, issues_x3, _ = await pe_gate.run_layer1_audit(sess_ifc, {}, agent2.ledger, require_ifc4=True)
                    self.assertFalse(ok_x3)
                    self.assertTrue(any("Wrong IFC schema 'IFC4X3'" in it for it in issues_x3))

                    sol_ignore.write_text(
                        "import sys\n"
                        "out = sys.argv[1] if len(sys.argv) > 1 else 'output/model.ifc'\n"
                        "open(out, 'w').write('ISO-10303-21;\\nHEADER;\\nFILE_SCHEMA((\"IFC4\"));\\nENDSEC;\\nDATA;\\nENDSEC;\\nEND-ISO-10303-21;\\n')\n",
                        encoding="utf-8",
                    )
                    ok_stub, issues_stub, _ = await pe_gate.run_layer1_audit(sess_ifc, {}, agent2.ledger, require_ifc4=True)
                    self.assertFalse(ok_stub)
                    self.assertIn("Empty IFC model", "\n".join(issues_stub))

                class _InfiniteBashAgent(harness.EngineeringAgent):
                    async def complete(self, messages, tools, *, role_label="worker", update_final=True):  # type: ignore[override]
                        return harness.LLMReply(
                            content="",
                            tool_calls=[{
                                "id": f"b_{self.turns}",
                                "type": "function",
                                "function": {"name": "bash", "arguments": json.dumps({"command": "echo loop"})},
                            }],
                        )

                with tempfile.TemporaryDirectory() as td_loop:
                    sess_loop = _MockSession(Path(td_loop))
                    loop_cfg = harness.HarnessConfig(**{**cfg.__dict__, "enable_manifest": False, "enable_sandbox": False, "max_worker_turns": 10})
                    loop_agent = _InfiniteBashAgent(sess_loop, loop_cfg, client=object())  # type: ignore[arg-type]
                    await loop_agent.solve()
                    self.assertEqual(loop_agent.turns, 8)

                class _TwoTurnCapAgent(harness.EngineeringAgent):
                    async def complete(self, messages, tools, *, role_label="worker", update_final=True):  # type: ignore[override]
                        return harness.LLMReply(
                            content="",
                            tool_calls=[{
                                "id": f"c_{self.turns}",
                                "type": "function",
                                "function": {"name": "bash", "arguments": json.dumps({"command": f"echo step_{self.turns}"})},
                            }],
                        )

                with tempfile.TemporaryDirectory() as td_cap:
                    sess_cap = _MockSession(Path(td_cap))
                    cap_cfg = harness.HarnessConfig(**{**cfg.__dict__, "enable_manifest": False, "enable_sandbox": False, "max_worker_turns": 3})
                    cap_agent = _TwoTurnCapAgent(sess_cap, cap_cfg, client=object())  # type: ignore[arg-type]
                    await cap_agent.solve()
                    self.assertEqual(cap_agent.turns, 3)
                    self.assertTrue(cap_agent.turn_wrapup_warned)
                    self.assertFalse(cap_agent.turn_final_warned)

                    cap20_cfg = harness.HarnessConfig(**{**cfg.__dict__, "enable_manifest": False, "enable_sandbox": False, "max_worker_turns": 20})
                    cap20_agent = _TwoTurnCapAgent(sess_cap, cap20_cfg, client=object())  # type: ignore[arg-type]
                    await cap20_agent.solve()
                    self.assertEqual(cap20_agent.turns, 20)
                    self.assertTrue(cap20_agent.turn_final_warned)
                    self.assertIn("IFC MEP connectivity gap", pe_gate._L1_CHECK_FILES_SCRIPT)
                    self.assertIn("ApplicationDeveloper", pe_gate._L1_CHECK_FILES_SCRIPT)

                # Test qwen3-8b context budget, 16k compact tool cap, + force=True emergency compaction
                self.assertEqual(dict(harness.CONTEXT_LIMITS)["qwen3-8b"], 40_960)
                self.assertEqual(harness.default_compact_at("qwen3-8b-awq"), 28_000)
                self.assertLessEqual(agent2.tool_char_limit, cfg.tool_result_chars)
                qwen_cfg = harness.HarnessConfig(**{**cfg.__dict__, "model": "qwen3-8b-awq", "tool_result_chars": 30_000})
                qwen_agent = harness.EngineeringAgent(sess, qwen_cfg, client=object())  # type: ignore[arg-type]
                self.assertEqual(qwen_agent.tool_char_limit, 16_000)
                msgs_short = [
                    {"role": "system", "content": "sys"},
                    {"role": "user", "content": "task"},
                ]
                for idx in range(5):
                    tc_id = f"tc_{idx}"
                    msgs_short.append({
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [{"id": tc_id, "type": "function", "function": {"name": "bash", "arguments": "{}"}}],
                    })
                    msgs_short.append({"role": "tool", "tool_call_id": tc_id, "content": f"out_{idx} " + ("x" * 200)})
                compacted = await agent2.compact(msgs_short, force=True)
                self.assertTrue(compacted)
                self.assertLess(len(msgs_short), 12)

                # Verify workdir-aware missing-deliverables L1 hint (never /app/output/ when workdir=/filesystem/task)
                with tempfile.TemporaryDirectory() as empty_tmp:
                    empty_sess = _MockSession(Path(empty_tmp))
                    empty_sess.workdir = "/filesystem/dc_structural__shoring__blind"
                    ok_empty, issues_empty, _ = await pe_gate.run_layer1_audit(
                        empty_sess,
                        {},
                        None,
                        require_deliverables=True,
                        workdir=empty_sess.workdir,
                    )
                    self.assertFalse(ok_empty)
                    self.assertTrue(any("/filesystem/dc_structural__shoring__blind/output/" in it for it in issues_empty))
                    self.assertEqual(len(harness.RETRY_WAITS), 14)

                    # Corrupted USD currency stripping (,234,567.89 from unescaped bash $1) vs clean $1,234,567.89
                    usd_dir = empty_sess.tmp_dir / "output"
                    usd_dir.mkdir(parents=True, exist_ok=True)
                    bad_md = usd_dir / "memo.md"
                    bad_md.write_text("Corrected subtotal: ,234,567.89 USD with enough prose chars to inspect.\n", encoding="utf-8")
                    ok_usd, issues_usd, _ = await pe_gate.run_layer1_audit(empty_sess, {}, None, workdir=str(empty_sess.tmp_dir))
                    self.assertFalse(ok_usd)
                    self.assertTrue(any("Corrupted currency" in it for it in issues_usd))
                    bad_md.write_text("Corrected subtotal: $1,234,567.89 USD with clean formatting verified.\n", encoding="utf-8")
                    ok_usd2, issues_usd2, _ = await pe_gate.run_layer1_audit(empty_sess, {}, None, workdir=str(empty_sess.tmp_dir))
                    self.assertTrue(ok_usd2, msg=f"unexpected issues: {issues_usd2}")

                    # MCPHub.prompt_summary separates read vs action/write tools cleanly
                    hub = harness.MCPHub(empty_sess)
                    hub.clients = {"apps": object()}  # type: ignore[assignment]
                    hub.schemas_by_server = {
                        "apps": [
                            {"name": "openproject_list_work_packages", "description": "", "schema": {"function": {"name": "mcp_apps__openproject_list_work_packages", "parameters": {}}}},
                            {"name": "nextcloud_upload_file", "description": "", "schema": {"function": {"name": "mcp_apps__nextcloud_upload_file", "parameters": {}}}},
                        ]
                    }
                    psum = hub.prompt_summary()
                    self.assertIn("[MCP WORKSPACE APPS]", psum)
                    self.assertIn("openproject_list_work_packages", psum)
                    self.assertIn("nextcloud_upload_file", psum)

                    # Wave 32: empty PE verdict is FAIL (never silent PASS)
                    ok_emp_v, emp_v_issues = pe_gate.parse_pe_verdict("   \n  ")
                    self.assertFalse(ok_emp_v)
                    self.assertTrue(emp_v_issues)

                    # Wave 32: SANDBOX_PROMPT_NOTE matches voltage_drop_pct kwarg name (x_ohm_per_km)
                    self.assertIn("x_ohm_per_km=", sandbox.SANDBOX_PROMPT_NOTE)
                    self.assertNotIn("X_km=", sandbox.SANDBOX_PROMPT_NOTE)

                    # Wave 32: L1 timeout (exit 137) returns False/unchecked instead of silent pass
                    class _TimeoutExecSess:
                        def __init__(self, d: Path) -> None:
                            self.d = d

                        async def exec(self, cmd: str, timeout_sec: int = 30) -> dict:
                            if "_ple_l1" in cmd or "_L1_CHECK" in cmd or "err_tokens" in cmd:
                                return {"exit_code": 137, "output": "", "timed_out": True}
                            return {"exit_code": 0, "output": json.dumps({"diff_mode": True, "changed": [str(self.d / "output" / "memo.md")]})}

                    tmo_ok, tmo_issues, _ = await pe_gate.run_layer1_audit(_TimeoutExecSess(empty_sess.tmp_dir), {}, None, workdir=str(empty_sess.tmp_dir))  # type: ignore[arg-type]
                    self.assertFalse(tmo_ok)
                    self.assertTrue(any("unchecked" in it.lower() for it in tmo_issues))

                    # Wave 32: '!' inside a real directory name must still execute output/solution.py
                    with tempfile.TemporaryDirectory() as td_bang:
                        bang_dir = Path(td_bang) / "dir!bang"
                        bang_out = bang_dir / "output"
                        bang_out.mkdir(parents=True, exist_ok=True)
                        (bang_out / "solution.py").write_text("raise RuntimeError('bang_executed')\n", encoding="utf-8")
                        bang_sess = _MockSession(bang_dir)
                        ok_b, issues_b, _ = await pe_gate.run_layer1_audit(bang_sess, {}, None, workdir=str(bang_dir))
                        self.assertFalse(ok_b)
                        self.assertTrue(any("bang_executed" in it for it in issues_b), msg=str(issues_b))

                    # Wave 32: stale parent-dir IFC must NOT be inspected when output/solution.py writes nothing
                    import shutil as _shutil
                    with tempfile.TemporaryDirectory() as td_ifc:
                        base_tmp = Path(td_ifc).anchor + "tmp"
                        b_snap_p = Path(base_tmp) / "_ple_runtime" / "baseline_snapshot.json"
                        if b_snap_p.is_file():
                            b_snap_p.unlink()
                        parent_ifc = Path(td_ifc) / "stale_input.ifc"
                        parent_ifc.write_text("BAD_STALE_INPUT_IFC", encoding="utf-8")
                        pst = parent_ifc.lstat()
                        base_ifc_snap = {str(parent_ifc): {"size": int(pst.st_size), "mtime_ns": int(pst.st_mtime_ns)}}
                        out_ifc_dir = Path(td_ifc) / "output"
                        out_ifc_dir.mkdir(parents=True, exist_ok=True)
                        (out_ifc_dir / "solution.py").write_text("# targets model.ifc but writes nothing\n", encoding="utf-8")
                        ifc_sess = _MockSession(Path(td_ifc))
                        ok_i, issues_i, _ = await pe_gate.run_layer1_audit(ifc_sess, base_ifc_snap, None, workdir=str(td_ifc))
                        self.assertFalse(ok_i)
                        joined_i = "\n".join(issues_i)
                        self.assertNotIn("stale_input.ifc", joined_i)
                        self.assertIn("fresh/updated IFC", joined_i)

                    # Wave 32: backup_deliverables preserves first valid backup across repeat calls
                    with tempfile.TemporaryDirectory() as td_bak:
                        bak_dir = Path(td_bak).anchor + "tmp/_ple_backup"
                        _shutil.rmtree(bak_dir, ignore_errors=True)
                        try:
                            bak_sess = _MockSession(Path(td_bak))
                            target_f = Path(td_bak) / "output" / "r.txt"
                            target_f.parent.mkdir(parents=True, exist_ok=True)
                            target_f.write_text("GOOD_V1", encoding="utf-8")
                            c1 = await pe_gate.backup_deliverables(bak_sess, [str(target_f)])
                            target_f.write_text("BROKEN_V2", encoding="utf-8")
                            c2 = await pe_gate.backup_deliverables(bak_sess, [str(target_f)])
                            self.assertEqual(len(c1), 1)
                            self.assertEqual(len(c2), 0)
                            target_f.write_text("", encoding="utf-8")
                            rest = await pe_gate.restore_zero_byte_deliverables(bak_sess)
                            self.assertEqual(rest, [str(target_f)])
                            self.assertEqual(target_f.read_text(encoding="utf-8"), "GOOD_V1")
                        finally:
                            _shutil.rmtree(bak_dir, ignore_errors=True)

                    # Wave 33: strict first-line verdict anchoring
                    for bad_pass in ("PASS/FAIL", "PASS with issues", "PASS\nFAIL: missing load table"):
                        self.assertFalse(pe_gate.parse_pe_verdict(bad_pass)[0], msg=bad_pass)
                    for good_pass in ("PASS", "**PASS**", "Verdict: **PASS**", "pass."):
                        self.assertTrue(pe_gate.parse_pe_verdict(good_pass)[0], msg=good_pass)

                    # Wave 33: validate_box rejects null / bool / non-finite / overflow coordinates
                    for bad_box in ([None, 0, 1, 1], [True, 0, 1, 1], ["1e400", 0, 1, 1], [10**400, 0, 1, 1], [float("nan"), 0, 1, 1]):
                        with self.assertRaises(ValueError):
                            vision.validate_box(bad_box)

                    # Wave 33: L1 timeout retries once, marks [L1_UNCHECKED], and does NOT burn worker l1_retries
                    class _RetryCountTimeoutSess:
                        def __init__(self, d: Path) -> None:
                            self.d = d
                            self.l1_calls = 0
                            self.instruction = "Write output/memo.md"
                            self.mcp_servers: list[dict] = []
                            self.workdir = str(d)
                            self.final_message = ""

                        def time_left(self) -> float:
                            return 600.0

                        async def log(self, msg: str) -> None:
                            return None

                        async def exec(self, cmd: str, timeout_sec: int = 30) -> dict:
                            if "err_tokens" in cmd:
                                self.l1_calls += 1
                                return {"exit_code": 137, "output": "", "timed_out": True}
                            return {"exit_code": 0, "output": json.dumps({"diff_mode": True, "changed": [str(self.d / "output" / "memo.md")]})}

                    rs = _RetryCountTimeoutSess(empty_sess.tmp_dir)
                    r_ok, r_issues, _ = await pe_gate.run_layer1_audit(rs, {}, None, workdir=str(empty_sess.tmp_dir))  # type: ignore[arg-type]
                    self.assertFalse(r_ok)
                    self.assertEqual(rs.l1_calls, 2)
                    self.assertTrue(all(it.startswith("[L1_UNCHECKED]") for it in r_issues))

                    # Verify solve() does NOT order file rewrites when all L1 issues are [L1_UNCHECKED]
                    unch_cfg = harness.HarnessConfig(**{**pe_cfg.__dict__, "enable_pe_mode": "2", "max_l1_retries": 3, "max_worker_turns": 6})
                    ag_unch = harness.EngineeringAgent(rs, unch_cfg, client=object())  # type: ignore[arg-type]
                    ag_unch_turns = {"n": 0}

                    async def _unch_complete(messages, tools, *, role_label="worker", update_final=True):
                        ag_unch_turns["n"] += 1
                        return harness.LLMReply(content="Finished report.", finish_reason="stop")

                    ag_unch.complete = _unch_complete  # type: ignore[method-assign]
                    await ag_unch.solve()
                    self.assertEqual(ag_unch_turns["n"], 1)

        asyncio.run(_run())

    def test_wave34_l1_batching_no_replay_and_negated_pass(self) -> None:
        # 1) Negated clean PASS phrasing accepted; genuine contradictions still rejected
        for ok_pass in (
            "PASS - no issues",
            "PASS (zero errors, no missing files)",
            "PASS - no remaining defects.",
            "Verdict: PASS — without issues",
        ):
            self.assertEqual(pe_gate.parse_pe_verdict(ok_pass), (True, []), msg=ok_pass)
        for bad_pass in (
            "PASS/FAIL",
            "PASS with issues",
            "PASS - missing calibration table",
            "PASS - no issues, however unit error",
            "PASS - not passing",
            "PASS\nFAIL: bad bolt size",
        ):
            self.assertFalse(pe_gate.parse_pe_verdict(bad_pass)[0], msg=bad_pass)

        # 2) L1 checks ALL 81+ files (no silent drop of 81st empty deliverable)
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                out_dir = root / "output"
                out_dir.mkdir(parents=True, exist_ok=True)
                files: list[str] = []
                for i in range(80):
                    fp = out_dir / f"doc_{i:03d}.txt"
                    fp.write_text("ok content\n", encoding="utf-8")
                    files.append(str(fp))
                empty_81 = out_dir / "zzz_empty_81.txt"
                empty_81.write_text("", encoding="utf-8")
                files.append(str(empty_81))

                class _BatchSess:
                    def __init__(self) -> None:
                        self.batch_calls = 0

                    async def exec(self, cmd: str, timeout_sec: int = 30) -> dict:
                        if "err_tokens" not in cmd:
                            return {"exit_code": 0, "output": json.dumps({"diff_mode": True, "changed": files})}
                        self.batch_calls += 1
                        import shlex
                        header = cmd.splitlines()[0]
                        toks = shlex.split(header)
                        script = cmd.split("\n", 1)[1].rsplit("\n__PLE_L1_EOF__", 1)[0]
                        proc = subprocess.run(
                            [sys.executable, "-", toks[2], toks[3], toks[4], toks[5]],
                            input=script,
                            capture_output=True,
                            text=True,
                            timeout=30,
                        )
                        return {"exit_code": proc.returncode, "output": proc.stdout + proc.stderr, "timed_out": False}

                bs = _BatchSess()
                ok_b, issues_b, _ = await pe_gate.run_layer1_audit(bs, {}, None, workdir=str(root))  # type: ignore[arg-type]
                self.assertEqual(bs.batch_calls, 2)
                self.assertFalse(ok_b)
                self.assertTrue(any("zzz_empty_81.txt" in it and "0-byte" in it for it in issues_b), msg=issues_b)

                # 3) Transient L1 failure retry disables script execution so generators never run twice
                counter_file = root / "runs.txt"
                counter_file.write_text("", encoding="utf-8")
                gen_py = out_dir / "solution.py"
                gen_py.write_text(
                    f"with open({str(counter_file)!r}, 'a', encoding='utf-8') as f: f.write('x')\n",
                    encoding="utf-8",
                )

                class _NoReplaySess:
                    def __init__(self) -> None:
                        self.l1_calls = 0

                    async def exec(self, cmd: str, timeout_sec: int = 30) -> dict:
                        if "err_tokens" not in cmd:
                            return {"exit_code": 0, "output": json.dumps({"diff_mode": True, "changed": [str(gen_py)]})}
                        self.l1_calls += 1
                        import shlex
                        header = cmd.splitlines()[0]
                        toks = shlex.split(header)
                        script = cmd.split("\n", 1)[1].rsplit("\n__PLE_L1_EOF__", 1)[0]
                        proc = subprocess.run(
                            [sys.executable, "-", toks[2], toks[3], toks[4], toks[5]],
                            input=script,
                            capture_output=True,
                            text=True,
                            timeout=30,
                        )
                        if self.l1_calls == 1:
                            # Simulate transient runner timeout after script already ran once
                            return {"exit_code": 137, "output": "", "timed_out": True}
                        return {"exit_code": proc.returncode, "output": proc.stdout + proc.stderr, "timed_out": False}

                nrs = _NoReplaySess()
                ok_nr, issues_nr, _ = await pe_gate.run_layer1_audit(nrs, {}, None, workdir=str(root))  # type: ignore[arg-type]
                self.assertEqual(nrs.l1_calls, 2)
                self.assertEqual(counter_file.read_text(encoding="utf-8"), "x")
                self.assertFalse(ok_nr)
                self.assertTrue(any(it.startswith("[L1_UNCHECKED]") and "re-executing" in it for it in issues_nr), msg=issues_nr)

                # 4) Snapshot truncation emits [L1_UNCHECKED]
                class _TruncSess:
                    async def exec(self, cmd: str, timeout_sec: int = 30) -> dict:
                        if "err_tokens" not in cmd:
                            return {"exit_code": 0, "output": json.dumps({"diff_mode": True, "changed": [str(empty_81)], "truncated_count": 7})}
                        return {"exit_code": 0, "output": json.dumps({"ok": True, "issues": [], "skipped": [], "skipped_scripts": []})}

                ok_tr, issues_tr, _ = await pe_gate.run_layer1_audit(_TruncSess(), {}, None, workdir=str(root))  # type: ignore[arg-type]
                self.assertFalse(ok_tr)
                self.assertTrue(any("[L1_UNCHECKED]" in it and "7 omitted" in it for it in issues_tr), msg=issues_tr)

        asyncio.run(_run())

    def test_wave35_snapshot_truncation_and_strict_negated_pass(self) -> None:
        # 1) Exact Wave 34 counterexamples for parse_pe_verdict
        for ok_pass in (
            "PASS - no issues",
            "PASS - zero errors",
            "PASS - no missing files",
            "PASS - no issues found.",
            "PASS (zero errors, no missing files)",
            "PASS\nNo issues found.",
            "PASS\nEverything checks out.",
        ):
            self.assertEqual(pe_gate.parse_pe_verdict(ok_pass), (True, []), msg=ok_pass)
        for bad_pass in (
            "PASS/FAIL",
            "PASS - no issues, however unit error",
            "PASS - no issues resolved",
            "PASS - no errors were corrected",
            "PASS\nMissing workbook",
            "PASS\n1. Missing workbook",
            "PASS\nNo errors were corrected.",
        ):
            self.assertFalse(pe_gate.parse_pe_verdict(bad_pass)[0], msg=bad_pass)

        # 2) Transport truncation & walk_truncated emit [L1_UNCHECKED] (never false PASS)
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                good = root / "output" / "ok.txt"
                good.parent.mkdir(parents=True, exist_ok=True)
                good.write_text("ok content\n", encoding="utf-8")

                class _TransportTruncSess:
                    async def exec(self, cmd: str, timeout_sec: int = 30) -> dict:
                        if "err_tokens" not in cmd:
                            return {
                                "exit_code": 0,
                                "output": json.dumps({"diff_mode": True, "changed": [str(good)]}),
                                "truncated": True,
                            }
                        return {"exit_code": 0, "output": json.dumps({"ok": True, "issues": [], "skipped": [], "skipped_scripts": []})}

                ok_t, issues_t, _ = await pe_gate.run_layer1_audit(_TransportTruncSess(), {}, None, workdir=str(root))  # type: ignore[arg-type]
                self.assertFalse(ok_t)
                self.assertTrue(any("[L1_UNCHECKED]" in it and "transport" in it.lower() for it in issues_t), msg=issues_t)

                class _WalkTruncSess:
                    async def exec(self, cmd: str, timeout_sec: int = 30) -> dict:
                        if "err_tokens" not in cmd:
                            return {
                                "exit_code": 0,
                                "output": json.dumps({"diff_mode": True, "changed": [str(good)], "walk_truncated": True}),
                                "truncated": False,
                            }
                        return {"exit_code": 0, "output": json.dumps({"ok": True, "issues": [], "skipped": [], "skipped_scripts": []})}

                ok_w, issues_w, _ = await pe_gate.run_layer1_audit(_WalkTruncSess(), {}, None, workdir=str(root))  # type: ignore[arg-type]
                self.assertFalse(ok_w)
                self.assertTrue(any("[L1_UNCHECKED]" in it and "scan limit" in it.lower() for it in issues_w), msg=issues_w)

                # 3) Byte-size cap inside _SNAPSHOT_ONLY_SCRIPT prevents >70KB JSON output (stays under 100KB protocol cap)
                long_dir = root / ("nested_" * 8 + "dir")
                long_dir.mkdir(parents=True, exist_ok=True)
                for i in range(400):
                    (long_dir / f"{'f' * 115}_{i:04d}.txt").write_text("x", encoding="utf-8")
                snap_res = pe_gate._SNAPSHOT_ONLY_SCRIPT
                base_file = root / "base.json"
                base_file.write_text("{}", encoding="utf-8")
                adapted = snap_res.replace('"/tmp/_ple_runtime/baseline_snapshot.json"', repr(str(base_file)))
                proc = subprocess.run(
                    [sys.executable, "-c", adapted],
                    cwd=str(root),
                    capture_output=True,
                    text=True,
                    timeout=20,
                )
                self.assertEqual(proc.returncode, 0, msg=proc.stderr)
                self.assertLess(len(proc.stdout.encode("utf-8")), 90_000)
                parsed = json.loads(proc.stdout.strip().splitlines()[-1])
                self.assertGreater(parsed["truncated_count"], 0)

        asyncio.run(_run())

    def test_wave35_research_ledger_evidence_and_l1_overall_budget(self) -> None:
        # 1) FactLedger numeric zero, evidence_kind, tolerance, conflict retention
        fl = ledger.FactLedger()
        r0 = json.loads(fl.handle({
            "action": "record",
            "parameter": "Net Offset",
            "value": 0,
            "unit": "mm",
            "kind": "hard_constraint",
            "status": "PASS",
            "evidence_kind": "asserted",
            "tolerance": "+/- 2 mm",
        }))
        self.assertTrue(r0["ok"])
        self.assertEqual(r0["fact"]["value"], "0")
        self.assertEqual(r0["fact"]["evidence_kind"], "asserted")
        self.assertEqual(r0["fact"]["tolerance"], "+/- 2 mm")
        # Conflicting revision with different value retains conflict on BOTH records
        r1 = json.loads(fl.handle({
            "action": "record",
            "parameter": "Net Offset",
            "value": "4.5",
            "unit": "mm",
            "source_file": "lab_rev2.xlsx",
            "evidence_kind": "file_observed",
            "unresolved_discrepancy": "conflicts with narrative rev1",
        }))
        self.assertTrue(r1["ok"])
        self.assertEqual(len(r1["fact"]["conflicts"]), 1)
        rendered = fl.render_compact()
        self.assertIn("ev=asserted", rendered)
        self.assertIn("ev=file_observed", rendered)
        self.assertIn("CONFLICT(1)", rendered)
        self.assertIn("DISCREPANCY=conflicts with narrative rev1", rendered)

        # 2) 3-state classify_pe_verdict (PASS / FAIL / INCONCLUSIVE)
        self.assertEqual(pe_gate.classify_pe_verdict("PASS - zero errors")[0], "PASS")
        self.assertEqual(pe_gate.classify_pe_verdict("FAIL:\n1. Bad unit")[0], "FAIL")
        self.assertEqual(pe_gate.classify_pe_verdict("INCONCLUSIVE: PDF unreadable")[0], "INCONCLUSIVE")
        self.assertEqual(pe_gate.classify_pe_verdict("Looks mostly okay, double check sheet 2.")[0], "INCONCLUSIVE")
        self.assertEqual(pe_gate.classify_pe_verdict("")[0], "INCONCLUSIVE")
        self.assertFalse(pe_gate.parse_pe_verdict("INCONCLUSIVE: PDF unreadable")[0])

        # 3) Truncated empty snapshot does NOT emit bogus 'Modified files (0)' defect
        async def _run() -> None:
            class _EmptyTruncSess:
                async def exec(self, cmd: str, timeout_sec: int = 30) -> dict:
                    return {"exit_code": 0, "output": "", "truncated": True}

            ok_e, issues_e, _ = await pe_gate.run_layer1_audit(_EmptyTruncSess(), {}, None, workdir="/app")  # type: ignore[arg-type]
            self.assertFalse(ok_e)
            self.assertTrue(all(it.startswith("[L1_UNCHECKED]") for it in issues_e), msg=issues_e)

            # 4) Single overall L1 budget stops later batch when deadline exhausted
            import time as _t
            files = [f"/app/output/f_{i:03d}.txt" for i in range(160)]

            class _SlowBatchSess:
                def __init__(self) -> None:
                    self.batches = 0

                async def exec(self, cmd: str, timeout_sec: int = 30) -> dict:
                    if "err_tokens" not in cmd:
                        return {"exit_code": 0, "output": json.dumps({"diff_mode": True, "changed": files})}
                    self.batches += 1
                    return {"exit_code": 0, "output": json.dumps({"ok": True, "issues": [], "skipped": [], "skipped_scripts": []})}

            orig_mono = _t.monotonic
            ticks = iter([100.0, 100.0, 101.0, 126.0, 126.0])
            # Fake monotonic advancing past deadline after batch 1
            pe_gate.time.monotonic = lambda: next(ticks, 200.0)  # type: ignore[assignment]
            try:
                sb = _SlowBatchSess()
                ok_sb, issues_sb, _ = await pe_gate.run_layer1_audit(sb, {}, None, timeout_sec=25, workdir="/app")  # type: ignore[arg-type]
            finally:
                pe_gate.time.monotonic = orig_mono  # type: ignore[assignment]
            self.assertEqual(sb.batches, 1)
            self.assertFalse(ok_sb)
            self.assertTrue(any("Overall Layer 1 time budget exhausted" in it for it in issues_sb), msg=issues_sb)

        asyncio.run(_run())

    def test_wave36_verdict_deadline_truncation_and_ledger_revisions(self) -> None:
        # 1) Consolidated verdict detection: plurals, embedded adverse clauses, clean negations, INCONCLUSIVE
        for ok_txt in (
            "PASS",
            "**PASS**",
            "Verdict: PASS",
            "PASS - no issues",
            "PASS - zero errors",
            "PASS - no remaining discrepancies",
            "PASS - no missing files",
            "PASS\nNo issues found.",
            "PASS\nAll sheets verified; zero errors.",
        ):
            self.assertEqual(pe_gate.classify_pe_verdict(ok_txt)[0], "PASS", msg=ok_txt)
        for fail_txt in (
            "PASS/FAIL",
            "PASS - no issues resolved",
            "PASS - no errors were corrected",
            "PASS - no issues, however unit conversion is wrong",
            "PASS - missing calibration table",
            "PASS\nThe deliverable contains a corrupt workbook.",
            "PASS\nFound unresolved safety defects in section 4.",
            "PASS\nNo errors were corrected.",
            "PASS\nMissing workbook",
            "Note: two ERRORS remain.",
            "Note: one ISSUE open.",
            "Note: DEFECTS detected.",
        ):
            self.assertEqual(pe_gate.classify_pe_verdict(fail_txt)[0], "FAIL", msg=fail_txt)
        for inc_txt in (
            "",
            "INCONCLUSIVE: encrypted PDF",
            "Looks mostly fine, please check page 2 later.",
        ):
            self.assertEqual(pe_gate.classify_pe_verdict(inc_txt)[0], "INCONCLUSIVE", msg=inc_txt)

        # 2) FactLedger duplicate explicit ID blocked, numeric 0 retained, bidirectional conflicts & history
        fl = ledger.FactLedger()
        r1 = json.loads(fl.handle({"action": "record", "id": "F-010", "parameter": "Offset", "value": 0, "unit": "mm", "evidence_kind": "file_observed"}))
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["fact"]["value"], "0")
        r_dup = json.loads(fl.handle({"action": "record", "id": "F-010", "parameter": "Offset", "value": "9", "unit": "mm"}))
        self.assertFalse(r_dup["ok"])
        self.assertEqual(json.loads(fl.handle({"action": "list"}))["facts"][0]["value"], "0")
        r2 = json.loads(fl.handle({"action": "record", "id": "F-011", "parameter": "Offset", "value": "5", "unit": "mm", "source_file": "rev2.xlsx"}))
        self.assertTrue(r2["ok"])
        self.assertEqual(len(r2["fact"]["conflicts"]), 1)
        self.assertEqual(len(fl._facts["F-010"]["conflicts"]), 1)
        # Update F-011 to match F-010 -> both conflicts clear & history retained!
        u1 = json.loads(fl.handle({"action": "update", "id": "F-011", "value": "0", "status": "PASS", "evidence_kind": "verified"}))
        self.assertTrue(u1["ok"])
        self.assertEqual(u1["fact"]["revision"], 2)
        self.assertEqual(u1["fact"]["conflicts"], [])
        self.assertEqual(fl._facts["F-010"]["conflicts"], [])
        self.assertEqual(len(u1["history"]), 1)
        self.assertEqual(u1["history"][0]["value"], "5")

        # 3) L1 deadline before snapshot, no unconditional idx==0 retry, checker truncated=True preserves defects
        async def _run() -> None:
            class _ExpiredSess:
                def __init__(self) -> None:
                    self.calls = 0

                def time_left(self) -> float:
                    return 0.2

                async def exec(self, cmd: str, timeout_sec: int = 30) -> dict:
                    self.calls += 1
                    return {"exit_code": 0, "output": "{}"}

            es = _ExpiredSess()
            ok_exp, iss_exp, _ = await pe_gate.run_layer1_audit(es, {}, None, timeout_sec=30, workdir="/app")  # type: ignore[arg-type]
            self.assertEqual(es.calls, 0)
            self.assertFalse(ok_exp)
            self.assertTrue(all(it.startswith("[L1_UNCHECKED]") for it in iss_exp))

            class _NoUncondRetrySess:
                def __init__(self) -> None:
                    self.l1_calls = 0

                async def exec(self, cmd: str, timeout_sec: int = 30) -> dict:
                    if "err_tokens" not in cmd:
                        return {"exit_code": 0, "output": json.dumps({"diff_mode": True, "changed": ["/app/output/a.txt"]})}
                    self.l1_calls += 1
                    return {"exit_code": 137, "output": "", "timed_out": True}

            import time as _t
            orig = _t.monotonic
            seq = iter([10.0, 10.0, 10.5, 19.5])
            pe_gate.time.monotonic = lambda: next(seq, 25.0)  # type: ignore[assignment]
            try:
                ns = _NoUncondRetrySess()
                ok_nr, iss_nr, _ = await pe_gate.run_layer1_audit(ns, {}, None, timeout_sec=10, workdir="/app")  # type: ignore[arg-type]
            finally:
                pe_gate.time.monotonic = orig  # type: ignore[assignment]
            self.assertEqual(ns.l1_calls, 1)
            self.assertFalse(ok_nr)
            self.assertTrue(any("[L1_UNCHECKED]" in it for it in iss_nr))

            class _TruncCheckerSess:
                async def exec(self, cmd: str, timeout_sec: int = 30) -> dict:
                    if "err_tokens" not in cmd:
                        return {"exit_code": 0, "output": json.dumps({"diff_mode": True, "changed": ["/app/output/a.xlsx"]})}
                    return {
                        "exit_code": 0,
                        "output": json.dumps({"ok": False, "issues": ["Workbook error token #REF! found in a.xlsx"]}),
                        "truncated": True,
                    }

            ok_tc, iss_tc, _ = await pe_gate.run_layer1_audit(_TruncCheckerSess(), {}, None, timeout_sec=10, workdir="/app")  # type: ignore[arg-type]
            self.assertFalse(ok_tc)
            self.assertTrue(any("[L1_UNCHECKED]" in it and "truncated" in it.lower() for it in iss_tc), msg=iss_tc)
            self.assertTrue(any("#REF!" in it for it in iss_tc), msg=iss_tc)

        asyncio.run(_run())

    def test_wave37_verdict_uncertainty_snapshot_deadline_failure_and_si_units(self) -> None:
        # 1) Contradictory verdict classification regression examples
        self.assertEqual(pe_gate.classify_pe_verdict("PASS\nINCONCLUSIVE")[0], "INCONCLUSIVE")
        self.assertEqual(pe_gate.classify_pe_verdict("PASS\nI did not verify the workbook")[0], "INCONCLUSIVE")
        self.assertNotEqual(pe_gate.classify_pe_verdict("PASS\nNo problems resolved")[0], "PASS")
        self.assertEqual(pe_gate.classify_pe_verdict("PASS\nNo failures detected")[0], "PASS")
        self.assertEqual(pe_gate.classify_pe_verdict("PASS\nNothing unacceptable; no defects")[0], "PASS")
        # Genuine defects still outrank uncertainty
        self.assertEqual(pe_gate.classify_pe_verdict("PASS\nMissing workbook\nI did not verify the PDF")[0], "FAIL")
        # Clean negation still does not mask unresolved statements
        self.assertEqual(pe_gate.classify_pe_verdict("PASS\nNothing unacceptable was fixed.")[0], "FAIL")

        # 2) Snapshot deadline respects remaining session time 0, 1, 2, 3, 4 seconds (never inflates to 5s)
        async def _run() -> None:
            for rem in (0, 1, 2, 3, 4):
                seen_tmos: list[int | float] = []

                class _RemSess:
                    def time_left(self) -> float:
                        return float(rem)

                    async def exec(self, cmd: str, timeout_sec: int = 30) -> dict:
                        seen_tmos.append(timeout_sec)
                        return {"exit_code": 0, "output": json.dumps({"diff_mode": True, "changed": []}), "truncated": False}

                rs = _RemSess()
                res_s = await pe_gate.collect_snapshot(rs, timeout_sec=rem)  # type: ignore[arg-type]
                if rem == 0:
                    self.assertEqual(seen_tmos, [])
                    self.assertTrue(res_s.get("collection_failed"))
                else:
                    self.assertEqual(seen_tmos, [rem])

                # Also verify run_layer1_audit respects remaining session time
                seen_tmos.clear()
                # Control only the gate clock. Leave asyncio's own monotonic clock running.
                from unittest.mock import patch
                with patch.object(pe_gate, "time") as clock:
                    clock.monotonic.return_value = 100.0
                    ok_r, iss_r, _ = await pe_gate.run_layer1_audit(
                        rs, {}, None, timeout_sec=25, require_deliverables=False
                    )
                if rem == 0:
                    self.assertEqual(seen_tmos, [])
                    self.assertFalse(ok_r)
                    self.assertTrue(any(it.startswith("[L1_UNCHECKED]") for it in iss_r), msg=iss_r)
                else:
                    self.assertEqual(seen_tmos, [rem])

                # A fractional second elapsed. The gate must round down or skip.
                seen_tmos.clear()
                with patch.object(pe_gate, "time") as clock:
                    clock.monotonic.side_effect = [100.0, 100.25]
                    delayed_ok, delayed_issues, _ = await pe_gate.run_layer1_audit(
                        rs, {}, None, timeout_sec=25, require_deliverables=False
                    )
                self.assertEqual(seen_tmos, [rem - 1] if rem >= 2 else [])
                if rem < 2:
                    self.assertFalse(delayed_ok)
                    self.assertTrue(any(it.startswith("[L1_UNCHECKED]") for it in delayed_issues))

            # 3) Snapshot collection failure (exec error, timeout, malformed JSON) emits [L1_UNCHECKED],
            #    never certifies clean pass (require_deliverables=False), never emits wrong missing-file
            #    complaint (require_deliverables=True), and preserves independent hard_constraint FAILs.
            fl_hc = ledger.FactLedger()
            fl_hc.handle({"action": "record", "id": "H-1", "parameter": "Clearance", "value": "1", "unit": "mm", "kind": "hard_constraint", "status": "FAIL"})
            for mode, fake_resp in (
                ("exec_fail", {"exit_code": 1, "output": "boom", "truncated": False, "timed_out": False}),
                ("timeout", {"exit_code": 137, "output": "", "truncated": False, "timed_out": True}),
                ("malformed", {"exit_code": 0, "output": "not valid json {{{", "truncated": False, "timed_out": False}),
                ("bad_shape", {"exit_code": 0, "output": json.dumps({"diff_mode": False, "snap": ["bad"]}), "truncated": False, "timed_out": False}),
            ):
                class _FailSnapSess:
                    async def exec(self, cmd: str, timeout_sec: int = 30) -> dict:
                        return dict(fake_resp)

                for req_d in (False, True):
                    ok_f, iss_f, ch_f = await pe_gate.run_layer1_audit(
                        _FailSnapSess(), {}, fl_hc, timeout_sec=10, require_deliverables=req_d, workdir="/app"  # type: ignore[arg-type]
                    )
                    self.assertFalse(ok_f, msg=f"{mode} req={req_d}")
                    self.assertEqual(ch_f, [], msg=f"{mode} req={req_d}")
                    self.assertTrue(any(it.startswith("[L1_UNCHECKED]") and "Snapshot collection failed" in it for it in iss_f), msg=f"{mode} req={req_d}: {iss_f}")
                    self.assertFalse(any("No modified or newly created deliverable files" in it for it in iss_f), msg=f"{mode} req={req_d}: {iss_f}")
                    self.assertTrue(any("H-1" in it and "hard_constraint FAIL" in it for it in iss_f), msg=f"{mode} req={req_d}: {iss_f}")

        asyncio.run(_run())

        # 4) Case-sensitive SI prefix unit conflicts & revision reconciliation
        for param, u1, u2 in (("Power", "mW", "MW"), ("Span", "mm", "Mm"), ("Pressure", "Pa", "kPa"), ("Power", "kW", "")):
            fl = ledger.FactLedger()
            a = json.loads(fl.handle({"action": "record", "id": "U-1", "parameter": param, "value": "5", "unit": u1}))
            b = json.loads(fl.handle({"action": "record", "id": "U-2", "parameter": param, "value": "5", "unit": u2}))
            self.assertTrue(a["ok"] and b["ok"])
            self.assertEqual(len(fl._facts["U-1"]["conflicts"]), 1, msg=f"{param} {u1!r} vs {u2!r}")
            self.assertEqual(len(fl._facts["U-2"]["conflicts"]), 1, msg=f"{param} {u1!r} vs {u2!r}")
            # Reconcile U-2 unit to match U-1 -> clears both conflicts and keeps prior unit in history
            upd = json.loads(fl.handle({"action": "update", "id": "U-2", "unit": u1}))
            self.assertTrue(upd["ok"])
            self.assertEqual(fl._facts["U-1"]["conflicts"], [], msg=f"reconcile {param}")
            self.assertEqual(fl._facts["U-2"]["conflicts"], [], msg=f"reconcile {param}")
            self.assertEqual(upd["history"][0]["unit"], u2, msg=f"history {param}")

        # Identical quantities & numeric zero do NOT falsely conflict
        fl_ok = ledger.FactLedger()
        fl_ok.handle({"action": "record", "id": "Z-1", "parameter": "Offset", "value": 0, "unit": "mm"})
        fl_ok.handle({"action": "record", "id": "Z-2", "parameter": "Offset", "value": "0", "unit": " mm "})
        self.assertEqual(fl_ok._facts["Z-1"]["conflicts"], [])
        self.assertEqual(fl_ok._facts["Z-2"]["conflicts"], [])


if __name__ == "__main__":
    unittest.main()
