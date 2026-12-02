"""Actual shared skill policy, byte identity and source-tier severity boundaries."""

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import shared_authoring as SH  # noqa: E402
import conform as CF  # noqa: E402


class SharedSkill(unittest.TestCase):
    def copy_policy(self, root):
        for relative in (SH.SKILL_PIN, SH.SKILL_MODULE, SH.SKILL_DESCRIPTOR, SH.LICENSE):
            destination = root / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / relative, destination)

    def test_real_source_outputs_and_invalid_result_shape(self):
        checker, digest, reason = SH.load_skill_checker()
        self.assertIsNone(reason)
        self.assertEqual(digest, "sha256:" + hashlib.sha256((ROOT / SH.SKILL_PIN).read_bytes()).hexdigest())
        errors, warnings, infos, reason = SH.skill_findings(checker, {"allowed-tools": "Bash Write"}, "Write files.")
        self.assertEqual(len(errors), 1)
        self.assertIn("[tier2:tool-safety]", errors[0])
        self.assertEqual(warnings, [])
        self.assertEqual(len(infos), 1)
        self.assertIsNone(reason)
        self.assertIsNotNone(SH.skill_findings(lambda *_: ([], [], [None]), {}, "")[3])

    def test_tampered_descriptor_or_module_never_executes(self):
        for target in (SH.SKILL_MODULE, SH.SKILL_DESCRIPTOR):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                self.copy_policy(root)
                marker = root / "executed"
                if target == SH.SKILL_MODULE:
                    (root / target).write_text(f"from pathlib import Path\nPath({str(marker)!r}).touch()\n")
                else:
                    (root / target).write_text("{}")
                checker, _, reason = SH.load_skill_checker(root)
                self.assertIsNone(checker)
                self.assertIn("hash mismatch", reason)
                self.assertFalse(marker.exists())

    def test_verified_module_and_descriptor_snapshots_are_used(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.copy_policy(root)
            reader = SH.read_bytes_snapshot

            def replace_after_read(base, relative):
                result = reader(base, relative)
                if relative == SH.SKILL_MODULE:
                    (root / relative).write_text("raise RuntimeError('second read')\n")
                if relative == SH.SKILL_DESCRIPTOR:
                    (root / relative).write_text("invalid JSON")
                return result

            with patch.object(SH, "read_bytes_snapshot", side_effect=replace_after_read):
                checker, _, reason = SH.load_skill_checker(root)
            self.assertIsNone(reason)
            self.assertEqual(checker({}, "```\nspawn another skill\n```")[0], [])

    def test_unsupported_verified_descriptor_remains_unmeasured(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.copy_policy(root)
            descriptor = json.loads((root / SH.SKILL_DESCRIPTOR).read_text())
            descriptor["code_fence"]["flags"] = True
            raw = json.dumps(descriptor).encode()
            (root / SH.SKILL_DESCRIPTOR).write_bytes(raw)
            pin = json.loads((root / SH.SKILL_PIN).read_text())
            pin["files"][SH.SKILL_DESCRIPTOR] = "sha256:" + hashlib.sha256(raw).hexdigest()
            (root / SH.SKILL_PIN).write_text(json.dumps(pin))
            checker, _, reason = SH.load_skill_checker(root)
            self.assertIsNone(checker)
            self.assertIn("unsupported skill fence policy", reason)

    def test_unavailable_checker_cannot_hide_schema_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / "SKILL.md"
            path.write_text("---\nname: 42\ndescription: fixture\n---\nBody.")
            gate = {"gate_id": "audit-harness:local:conform-skillmd", "enforcement": "advisory"}
            with patch.object(CF, "load_skill_checker", return_value=(None, SH.EMPTY_SHA, "unavailable")):
                row = CF.run_bundled("skillmd", gate, [str(path)], "0000000", "fixture", str(root),
                                     True, shared_validators=True)[0]
            self.assertEqual(row["result"], "FAIL")
            self.assertTrue(row["metadata"]["indeterminate"])
            self.assertTrue(row["metadata"]["errors"])

    def test_cli_preserves_default_and_source_tier_policy_with_original_bytes(self):
        import jsonschema
        schema = json.loads((ROOT / "tests/fixtures/gate-result.schema.json").read_text())
        fm = {"name": "fixture-skill", "description": "Validate fixture outputs. Use when checking sample artifacts.",
              "allowed-tools": "Bash Write", "version": "1.0.0", "author": "Fixture", "license": "MIT",
              "compatibility": "Local shell", "tags": ["testing"]}
        cases = [("Write files.", "ADVISORY", "FAIL"),
                 ("Write files. curl endpoint", "ADVISORY", "FAIL"),
                 ("Write files. Safety Justification: bounded inputs.", "PASS", "PASS"),
                 ("Write files. curl endpoint. Safety Justification: bounded inputs.", "ADVISORY", "ADVISORY")]
        for body, floor, marketplace in cases:
            with self.subTest(body=body), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                raw = ("---\r\n" + json.dumps(fm) + "\r\n---\r\n" + body).encode()
                (root / "SKILL.md").write_bytes(raw)
                for tier, expected in (("floor", floor), ("marketplace", marketplace)):
                    command = [sys.executable, str(ROOT / "scripts/conform.py"), str(root), "--strict", "--tier", tier]
                    default = subprocess.run(command, capture_output=True, text=True, timeout=30)
                    self.assertEqual(default.returncode, 0, default.stderr)
                    default_row = next(r for r in json.loads(default.stdout) if r["metadata"].get("kind") == "skillmd")
                    result = subprocess.run(command + ["--shared-validators"], capture_output=True,
                                            text=True, timeout=30)
                    self.assertEqual(result.returncode, 1 if expected == "FAIL" else 0, result.stderr)
                    row = next(r for r in json.loads(result.stdout) if r["metadata"].get("kind") == "skillmd")
                    jsonschema.Draft202012Validator(schema).validate(row)
                    self.assertEqual(row["result"], expected)
                    self.assertEqual(row["input_hash"], "sha256:" + hashlib.sha256(raw).hexdigest())
                    self.assertNotEqual(row["policy_hash"], default_row["policy_hash"])
                    self.assertEqual(row["metadata"]["shared_validator"]["source_policy_tier"],
                                     "standard" if tier == "floor" else "marketplace")
                    if expected == "FAIL":
                        self.assertEqual(row["failure_mode"], "conform:shared-validator-violation")


if __name__ == "__main__":
    unittest.main()
