"""Spec validation, packaging bounds, lazy imports, LF endings, and secret hygiene tests."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

HARNESS_ROOT = Path(__file__).resolve().parent.parent
PLE_ROOT = HARNESS_ROOT.parent / "ple"

SECRET_PATTERNS = [
    re.compile(r"AIza[0-9A-Za-z_-]{35}"),
    re.compile(r"sk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"sk-ant-[A-Za-z0-9_-]{20,}"),
    re.compile(r"KGAT_[0-9a-fA-F]{16,}"),
    re.compile(r"hf_[A-Za-z0-9]{20,}"),
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"nvapi-[A-Za-z0-9_-]{20,}"),
    re.compile(r"AQ\.[A-Za-z0-9_-]{20,}"),
]


class TestSpecAndSecrets(unittest.TestCase):
    def test_required_root_files_present(self) -> None:
        for rel in (
            "submission.yaml",
            "serve.py",
            "harness.py",
            "taskbridge.py",
            "requirements.txt",
            "LICENSE",
            ".gitignore",
            ".gitattributes",
        ):
            self.assertTrue((HARNESS_ROOT / rel).is_file(), f"Missing {rel}")

    def test_submission_yaml_matches_kit_spec(self) -> None:
        if (PLE_ROOT / "kit" / "spec.py").is_file():
            sys.path.insert(0, str(PLE_ROOT))
            from kit import models as kit_models  # type: ignore
            from kit import spec as kit_spec  # type: ignore

            loaded = kit_spec.load(HARNESS_ROOT)
            self.assertEqual(loaded.name, "ple-pareto-pe")
            self.assertEqual(loaded.model.provider, "google-cloud")
            self.assertIn(loaded.model.name, kit_models.GOOGLE_CLOUD)
            self.assertIn("/opt/harness/venv", loaded.serve)
            self.assertNotIn("MODEL_API_KEY", loaded.env)
            self.assertNotIn("PORT", loaded.env)
        else:
            import yaml

            data = yaml.safe_load((HARNESS_ROOT / "submission.yaml").read_text(encoding="utf-8"))
            self.assertTrue(str(data["model_api"]).startswith("google-cloud/"))

    def test_minimal_serve_requirements(self) -> None:
        lines = [
            ln.strip()
            for ln in (HARNESS_ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        ]
        names = {ln.split("==")[0].lower() for ln in lines}
        self.assertEqual(names, {"openai", "websockets", "pillow", "certifi"})

    def test_serve_lazy_imports_no_pil_on_startup(self) -> None:
        code = (
            f"import sys; sys.path.insert(0, {str(HARNESS_ROOT)!r}); "
            "import serve; print('PIL_LOADED=' + str('PIL' in sys.modules))"
        )
        out = subprocess.check_output([sys.executable, "-c", code], text=True).strip()
        self.assertEqual(out, "PIL_LOADED=False")

    def test_zero_secrets_and_no_symlinks_in_repo(self) -> None:
        for path in HARNESS_ROOT.rglob("*"):
            if "__pycache__" in path.parts or ".git" in path.parts:
                continue
            self.assertFalse(path.is_symlink(), f"Symlink forbidden: {path}")
            if path.is_file() and path.suffix in (".py", ".yaml", ".yml", ".md", ".txt", ".json", ".toml"):
                txt = path.read_text(encoding="utf-8", errors="replace")
                for pat in SECRET_PATTERNS:
                    m = pat.search(txt)
                    if m and path.name == "test_spec_and_secrets.py":
                        continue
                    self.assertIsNone(m, f"Secret-like match {m} in {path}")
                if path.suffix in (".py", ".yaml", ".yml", ".txt") and "artifacts" not in path.relative_to(HARNESS_ROOT).parts:
                    raw = path.read_bytes()
                    self.assertNotIn(b"\r\n", raw, f"CRLF detected in {path}")


if __name__ == "__main__":
    unittest.main()
