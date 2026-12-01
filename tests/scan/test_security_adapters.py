"""CLI contracts for scanner failures, redacted evidence and SBOM custody."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCAN = Path(__file__).resolve().parents[2] / "scripts" / "scan.py"
CANARY = "SYNTHETIC-SCANNER-SECRET-CANARY"
FAKE = r'''#!/usr/bin/python3
import json, os, pathlib, sys
tool = pathlib.Path(sys.argv[0]).name
mode = os.environ.get("SCANNER_FIXTURE_MODE", "clean")
def emit_report(payload):
    if tool == "gitleaks":
        target = pathlib.Path(sys.argv[sys.argv.index("--report-path") + 1])
        pathlib.Path(os.environ["SCANNER_REPORT_RECORD"]).write_text(str(target))
        if mode == "missing-report":
            print("[]")  # stdout must not substitute for the requested file
            return
        target.write_text(payload)
        print("scanner progress SYNTHETIC-SCANNER-SECRET-CANARY")
    else:
        print(payload)
if "--version" in sys.argv or sys.argv[1:2] == ["version"]:
    version = "[not provided]" if mode == "unversioned" else "1.2.3-fixture"
    if tool == "syft":
        print(json.dumps({"application": "syft", "version": version, "goVersion": "go1.26.5"}))
    else:
        print(tool + " " + version)
    sys.exit(0)
if mode in ("policy-drift", "policy-drift-findings"):
    pathlib.Path(os.environ["SEMGREP_RULES"]).write_text("rules: [changed]")
if mode == "crash":
    print("SYNTHETIC-SCANNER-SECRET-CANARY", file=sys.stderr)
    sys.exit(2)
if mode == "fatal-one":
    print("SYNTHETIC-SCANNER-SECRET-CANARY", file=sys.stderr)
    sys.exit(1)
if mode == "invalid":
    emit_report("not-json SYNTHETIC-SCANNER-SECRET-CANARY")
    sys.exit(0)
if mode == "wrong-shape":
    emit_report("{}")
    sys.exit(0)
if mode == "oversized":
    emit_report(" " * (16 * 1024 * 1024) + "[]")
    sys.exit(0)
if tool == "gitleaks":
    rows = [] if mode in ("clean", "missing-report") else [{"RuleID": "test-rule", "File": "fixture.txt",
                                      "StartLine": 1,
                                      "Secret": "SYNTHETIC-SCANNER-SECRET-CANARY",
                                      "Match": "SYNTHETIC-SCANNER-SECRET-CANARY"}]
    emit_report(json.dumps(rows))
    if mode == "disagreement":
        sys.exit(0)
    sys.exit(0 if not rows else int(sys.argv[sys.argv.index("--exit-code") + 1]) if "--exit-code" in sys.argv else 1)
if tool == "semgrep":
    rows = [{"check_id": "test-rule", "path": "fixture.py", "start": {"line": 1},
             "extra": {"lines": "SYNTHETIC-SCANNER-SECRET-CANARY"}}] if mode in (
                 "findings", "disagreement", "policy-drift-findings") else []
    errors = [{"type": "ParseError", "message": "SYNTHETIC-SCANNER-SECRET-CANARY"}] if mode == "partial" else []
    print(json.dumps({"results": rows, "errors": errors, "version": "1.2.3-fixture"}))
    sys.exit(1 if rows and mode != "disagreement" else 0)
print(json.dumps({"artifacts": [{"id": "synthetic", "name": "fixture-package", "version": "1.0.0", "type": "python"}],
                  "artifactRelationships": [], "source": {"id": "fixture", "type": "directory", "target": "."},
                  "descriptor": {"name": "syft", "version": "1.2.3-fixture"},
                  "schema": {"version": "16.0.0", "url": "https://example.invalid/syft-schema"}}))
'''


class SecurityAdapters(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="harness-scanner-contract-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        (self.repo / ".semgrepignore").write_text("")
        self.rules = self.root / "rules.yaml"
        self.rules.write_text("rules: []\n")
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for tool in ("gitleaks", "semgrep", "syft"):
            executable = self.bin / tool
            executable.write_text(FAKE)
            executable.chmod(0o755)

    def scan(self, tool, mode="clean", flags=(), applicability="required", present=True,
             enforcement="advisory", environment=None):
        profile = self.root / "profile.json"
        profile.write_text(json.dumps({"subject": {"commit_sha": "a" * 40}, "gates": [{
            "gate_id": "audit-harness:ci:" + (tool or "unwired"), "tool": tool, "dimension": "security",
            "enforcement": enforcement, "applicability": applicability,
        }]}))
        inherited = {key: value for key, value in os.environ.items()
                     if not key.startswith(("GIT_", "SEMGREP_", "GITLEAKS_"))}
        env = dict(inherited, PATH=str(self.bin) if present else str(self.root / "missing"),
                   AUDIT_HARNESS_DISABLE="0", SCANNER_FIXTURE_MODE=mode,
                   SCANNER_REPORT_RECORD=str(self.root / "report-path.txt"),
                   SEMGREP_RULES=str(self.rules))
        env.update(environment or {})
        result = subprocess.run([sys.executable, str(SCAN), str(self.repo), "--profile", str(profile), *flags],
                                env=env, capture_output=True, text=True, timeout=15)
        self.assertNotIn(CANARY, result.stdout + result.stderr)
        self.assertIn(result.returncode, (0, 1), result.stderr)
        return result, json.loads(result.stdout)[0]

    def test_unresolved_policy_cannot_claim_clean_required_or_optional(self):
        for flags, expected in ((("--fail-closed",), "FAIL"), ((), "ADVISORY")):
            result, row = self.scan("semgrep", flags=flags, environment={"SEMGREP_RULES": "auto"})
            self.assertEqual(row["result"], expected)
            self.assertTrue(row["metadata"]["indeterminate"])
            self.assertEqual(row["metadata"]["policy_binding"]["status"], "unresolved")
            self.assertEqual(result.returncode, 1 if flags else 0)

    def test_unresolved_policy_preserves_real_findings_severity(self):
        _, row = self.scan("semgrep", "findings", environment={"SEMGREP_RULES": "auto"})
        self.assertEqual(row["result"], "ADVISORY")
        self.assertEqual(row["advisory_severity"], "error")
        self.assertEqual(row["metadata"]["finding_count"], 1)
        self.assertEqual(row["metadata"]["policy_binding"]["status"], "unresolved")
        _, row = self.scan("semgrep", "findings", ("--fail-closed",),
                           environment={"SEMGREP_RULES": "auto"})
        self.assertEqual(row["result"], "FAIL")
        self.assertEqual(row["failure_mode"], "scan:semgrep-findings")

    def test_policy_drift_refuses_clean_report(self):
        _, row = self.scan("semgrep", "policy-drift", ("--fail-closed",))
        self.assertEqual(row["result"], "FAIL")
        self.assertEqual(row["failure_mode"], "scan:semgrep-policy-drift")
        self.assertEqual(row["metadata"]["policy_binding"]["reasons"], ["policy-drift"])

    def test_subject_alias_cannot_make_git_targeting_a_clean_pass(self):
        checkout = self.root / "checkout"
        checkout.mkdir()
        subprocess.run(["git", "init", "-q", str(checkout)], check=True)
        original_repo = self.repo
        for ancestor in (False, True):
            target = checkout / ("ancestor-target" if ancestor else "direct-target")
            target.mkdir()
            physical = target / "nested" if ancestor else target
            physical.mkdir(exist_ok=True)
            (physical / ".semgrepignore").write_text("")
            alias = self.root / f"outside-alias-{ancestor}"
            alias.symlink_to(target, target_is_directory=True)
            self.repo = alias / "nested" if ancestor else alias
            try:
                for flags, expected in ((("--fail-closed",), "FAIL"), ((), "ADVISORY")):
                    with self.subTest(ancestor=ancestor, required=bool(flags)):
                        result, row = self.scan("semgrep", flags=flags)
                        self.assertEqual(row["result"], expected)
                        self.assertEqual(result.returncode, 1 if flags else 0)
                        binding = row["metadata"]["policy_binding"]
                        self.assertEqual(binding["status"], "unresolved")
                        self.assertIn("subject-alias-unresolved", binding["reasons"])
                        self.assertTrue(row["metadata"]["indeterminate"])
            finally:
                self.repo = original_repo

    def test_relative_path_selection_matches_child_cwd_and_bound_executable(self):
        tools = self.repo / "tools"
        tools.mkdir()
        executable = tools / "semgrep"
        executable.write_text(FAKE)
        executable.chmod(0o755)
        result, row = self.scan("semgrep", flags=("--fail-closed",), environment={"PATH": "./tools"})
        self.assertEqual(result.returncode, 0)
        self.assertEqual(row["result"], "PASS")
        sources = row["metadata"]["policy_binding"]["sources"]
        self.assertIn("sha256:" + hashlib.sha256(FAKE.encode()).hexdigest(),
                      [source["bytes_hash"] for source in sources if source["kind"] == "executable"])

    def test_policy_drift_preserves_findings(self):
        _, row = self.scan("semgrep", "policy-drift-findings", ("--fail-closed",))
        self.assertEqual(row["result"], "FAIL")
        self.assertEqual(row["failure_mode"], "scan:semgrep-findings")
        self.assertEqual(row["metadata"]["finding_count"], 1)
        self.assertEqual(row["metadata"]["policy_binding"]["status"], "unresolved")

    def test_required_missing_scanners_fail_closed(self):
        for tool in ("gitleaks", "semgrep", "syft"):
            with self.subTest(tool=tool):
                result, row = self.scan(tool, flags=("--fail-closed",), present=False)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(row["result"], "FAIL")
                self.assertTrue(row["metadata"]["indeterminate"])

    def test_gitleaks_file_report_accepts_clean_and_findings_without_subject_writes(self):
        for mode, verdict in (("clean", "PASS"), ("findings", "FAIL")):
            with self.subTest(mode=mode):
                before = sorted(self.repo.iterdir())
                result, row = self.scan("gitleaks", mode, ("--fail-closed",))
                self.assertEqual(row["result"], verdict)
                self.assertFalse(row["metadata"].get("indeterminate", False))
                self.assertEqual(result.returncode, 0 if mode == "clean" else 1)
                self.assertEqual(sorted(self.repo.iterdir()), before)
                self.assertFalse((self.repo / "-").exists())
                self.assertNotIn(str(self.root), json.dumps(row))
                report = Path((self.root / "report-path.txt").read_text())
                self.assertTrue(report.is_absolute())
                self.assertFalse(report.is_relative_to(self.repo))
                self.assertFalse(report.parent.exists())
                self.assertNotIn(str(report), json.dumps(row))

    def test_gitleaks_file_report_missing_or_invalid_is_not_stdout_fallback(self):
        for mode in ("missing-report", "invalid", "wrong-shape", "oversized", "disagreement", "fatal-one"):
            with self.subTest(mode=mode):
                result, row = self.scan("gitleaks", mode, ("--fail-closed",))
                self.assertEqual(result.returncode, 1)
                self.assertEqual(row["result"], "FAIL")
                self.assertTrue(row["metadata"]["indeterminate"])
                if mode != "fatal-one":
                    report = Path((self.root / "report-path.txt").read_text())
                    self.assertFalse(report.parent.exists())

    def test_missing_default_or_recommended_scanner_stays_advisory(self):
        for flags, applicability in (((), "required"), (("--fail-closed",), "recommended")):
            with self.subTest(flags=flags, applicability=applicability):
                result, row = self.scan("semgrep", flags=flags, applicability=applicability, present=False)
                self.assertEqual(result.returncode, 0)
                self.assertEqual(row["result"], "ADVISORY")
                self.assertTrue(row["metadata"]["indeterminate"])

    def test_unwired_required_security_gates_fail_closed(self):
        for tool in (None, "future-scanner", "markdownlint"):
            with self.subTest(tool=tool):
                result, row = self.scan(tool, flags=("--fail-closed",))
                self.assertEqual(result.returncode, 1)
                self.assertTrue(row["metadata"]["indeterminate"])

    def test_blocking_and_waived_profile_semantics(self):
        result, row = self.scan("semgrep", flags=("--fail-closed",), applicability="recommended",
                                enforcement="blocking", present=False)
        self.assertEqual(result.returncode, 1)
        self.assertTrue(row["metadata"]["indeterminate"])
        for tool in ("semgrep", "syft", "future-scanner"):
            with self.subTest(tool=tool):
                result, row = self.scan(tool, flags=("--fail-closed",), applicability="waived", present=False)
                self.assertEqual(result.returncode, 0)
                self.assertEqual(row["result"], "NOT_APPLICABLE")

    def test_scanner_crashes_are_operational_failures_without_raw_output(self):
        for tool, modes in (("gitleaks", ("fatal-one", "crash")), ("semgrep", ("crash",)), ("syft", ("crash",))):
            for mode in modes:
                with self.subTest(tool=tool, mode=mode):
                    result, row = self.scan(tool, mode, ("--fail-closed",))
                    self.assertEqual(result.returncode, 1)
                    self.assertTrue(row["metadata"]["indeterminate"])
                    self.assertNotIn("findings", row["failure_mode"])

    def test_invalid_or_incomplete_machine_reports_cannot_pass(self):
        for tool in ("gitleaks", "semgrep", "syft"):
            for mode in ("invalid", "wrong-shape"):
                with self.subTest(tool=tool, mode=mode):
                    result, row = self.scan(tool, mode, ("--fail-closed",))
                    self.assertEqual(result.returncode, 1)
                    self.assertTrue(row["metadata"]["indeterminate"])
        result, row = self.scan("semgrep", "partial", ("--fail-closed",))
        self.assertEqual(result.returncode, 1)
        self.assertTrue(row["metadata"]["indeterminate"])

    def test_findings_are_counted_and_never_echo_sensitive_snippets(self):
        for tool in ("gitleaks", "semgrep"):
            for flags, verdict in (((), "ADVISORY"), (("--strict",), "FAIL"), (("--fail-closed",), "FAIL")):
                with self.subTest(tool=tool, flags=flags):
                    _, row = self.scan(tool, "findings", flags)
                    self.assertEqual(row["result"], verdict)
                    self.assertEqual(row["metadata"]["finding_count"], 1)
                    self.assertFalse(row["metadata"].get("indeterminate", False))

    def test_exit_report_disagreement_and_oversized_reports_fail_closed(self):
        for tool in ("gitleaks", "semgrep"):
            for mode in ("disagreement", "oversized"):
                with self.subTest(tool=tool, mode=mode):
                    result, row = self.scan(tool, mode, ("--fail-closed",))
                    self.assertEqual(result.returncode, 1)
                    self.assertTrue(row["metadata"]["indeterminate"])

    def test_clean_reports_preserve_machine_provenance(self):
        for tool in ("gitleaks", "semgrep"):
            with self.subTest(tool=tool):
                result, row = self.scan(tool, flags=("--fail-closed",))
                self.assertEqual(result.returncode, 0)
                self.assertEqual(row["result"], "PASS")
                self.assertEqual(row["metadata"]["finding_count"], 0)
                self.assertEqual(row["metadata"]["scanner_exit_code"], 0)
                self.assertEqual(row["metadata"]["tool_version"], "1.2.3-fixture")

    def test_unversioned_syft_never_reports_its_compiler_version(self):
        artifact = self.root / "sbom.json"
        result, row = self.scan("syft", "unversioned", ("--fail-closed", "--sbom-output", str(artifact)))
        self.assertEqual(result.returncode, 0)
        self.assertEqual(row["metadata"]["tool_version"], "unknown")

    def test_syft_artifact_is_preserved_and_digest_matches_exact_bytes(self):
        artifact = self.root / "sbom.json"
        result, row = self.scan("syft", flags=("--fail-closed", "--sbom-output", str(artifact)))
        self.assertEqual(result.returncode, 0)
        self.assertEqual(row["result"], "PASS")
        self.assertEqual(json.loads(artifact.read_bytes())["artifacts"][0]["name"], "fixture-package")
        self.assertEqual(row["metadata"]["sbom_sha256"], "sha256:" + hashlib.sha256(artifact.read_bytes()).hexdigest())
        self.assertEqual(row["metadata"]["sbom_uri"], artifact.as_uri())

    def test_bad_syft_report_preserves_existing_artifact(self):
        artifact = self.root / "sbom.json"
        artifact.write_bytes(b"previous-evidence\n")
        result, row = self.scan("syft", "invalid", ("--fail-closed", "--sbom-output", str(artifact)))
        self.assertEqual(result.returncode, 1)
        self.assertTrue(row["metadata"]["indeterminate"])
        self.assertEqual(artifact.read_bytes(), b"previous-evidence\n")

    def test_required_syft_without_output_is_unmeasured(self):
        result, row = self.scan("syft", flags=("--fail-closed",))
        self.assertEqual(result.returncode, 1)
        self.assertTrue(row["metadata"]["indeterminate"])

    def test_sbom_output_cannot_mutate_the_audited_repository(self):
        artifact = self.repo / "sbom.json"
        result, row = self.scan("syft", flags=("--fail-closed", "--sbom-output", str(artifact)))
        self.assertEqual(result.returncode, 1)
        self.assertTrue(row["metadata"]["indeterminate"])
        self.assertFalse(artifact.exists())

    def test_sbom_output_refuses_symlinks_and_parent_aliases_into_repo(self):
        artifact = self.root / "existing-sbom.json"
        artifact.write_bytes(b"previous-evidence\n")
        alias = self.root / "sbom-link.json"
        alias.symlink_to(artifact)
        repo_alias = self.root / "repo-alias"
        repo_alias.symlink_to(self.repo, target_is_directory=True)
        for output in (alias, repo_alias / "sbom.json"):
            with self.subTest(output=output):
                result, row = self.scan("syft", flags=("--fail-closed", "--sbom-output", str(output)))
                self.assertEqual(result.returncode, 1)
                self.assertTrue(row["metadata"]["indeterminate"])
        self.assertEqual(artifact.read_bytes(), b"previous-evidence\n")
        self.assertFalse((self.repo / "sbom.json").exists())


if __name__ == "__main__":
    unittest.main()
