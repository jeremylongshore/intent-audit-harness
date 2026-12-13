"""Contract tests for scripts/signing-pins.py (stdlib only, offline)."""
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "signing-pins.py"
SCHEMA = ROOT / "tests" / "fixtures" / "gate-envelope.schema.json"
SHA = "a" * 40

spec = importlib.util.spec_from_file_location("signing_pins", SCRIPT)
pins = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pins)


def workflow(*step_lines):
    return "\n".join(["name: sign", "on: push", "jobs:", "  sign:", "    runs-on: ubuntu-latest",
                      "    steps:", *step_lines, ""])


def check(*step_lines):
    return pins.check_workflow(workflow(*step_lines), "w.yml")


class Rules(unittest.TestCase):
    def test_pinned_installer_with_exact_release_passes(self):
        self.assertEqual(check(f"      - uses: sigstore/cosign-installer@{SHA} # v4.1.4",
                               "        with:", "          cosign-release: v2.5.2"), [])

    def test_with_before_uses_in_the_same_step_is_found(self):
        self.assertEqual(check("      - name: install cosign", "        with:",
                               "          cosign-release: 'v2.5.2'",
                               f"        uses: sigstore/cosign-installer@{SHA}"), [])

    def test_movable_tag_is_refused(self):
        findings = check("      - uses: sigstore/cosign-installer@v3", "        with:",
                         "          cosign-release: v2.5.2")
        self.assertEqual(len(findings), 1)
        self.assertIn("pinned to 'v3', not a commit SHA", findings[0])
        self.assertTrue(findings[0].startswith("w.yml:7:"))

    def test_installer_without_release_is_refused(self):
        findings = check(f"      - uses: sigstore/cosign-installer@{SHA}")
        self.assertEqual(len(findings), 1)
        self.assertIn("no exact cosign-release", findings[0])

    def test_release_in_the_next_step_does_not_count(self):
        findings = check(f"      - uses: sigstore/cosign-installer@{SHA}",
                         "      - name: other", "        with:", "          cosign-release: v2.5.2")
        self.assertEqual(len(findings), 1)
        self.assertIn("no exact cosign-release", findings[0])

    def test_release_outside_with_does_not_count(self):
        findings = check(f"      - uses: sigstore/cosign-installer@{SHA}", "        env:",
                         "          cosign-release: v2.5.2")
        self.assertEqual(len(findings), 1)

    def test_inexact_release_is_refused(self):
        for release in ("v2", "v2.5", "2.5.2", "latest", "${{ env.COSIGN }}", '""'):
            with self.subTest(release=release):
                findings = check(f"      - uses: sigstore/cosign-installer@{SHA}", "        with:",
                                 f"          cosign-release: {release}")
                self.assertEqual(len(findings), 1)
                self.assertIn("no exact cosign-release", findings[0])

    def test_other_signing_actions_need_a_sha(self):
        for action in ("sigstore/gh-action-sigstore-python@v3", "actions/attest-build-provenance@v2",
                       "actions/attest@v1", "slsa-framework/slsa-verifier/actions/installer@v2.6.0"):
            with self.subTest(action=action):
                self.assertEqual(len(check(f"      - uses: {action}")), 1)
                self.assertEqual(check(f"      - uses: {action.split('@')[0]}@{SHA}"), [])

    def test_mixed_case_names_and_quotes_are_still_checked(self):
        self.assertEqual(len(check("      - uses: Sigstore/Cosign-Installer@v3")), 2)
        self.assertEqual(len(check('      - "uses": "sigstore/cosign-installer@v3"')), 2)
        findings = check(f"      - uses: sigstore/COSIGN-INSTALLER@{SHA}")
        self.assertEqual(len(findings), 1)
        self.assertIn("no exact cosign-release", findings[0])

    def test_reusable_workflow_job_is_checked(self):
        text = ("on: push\njobs:\n  provenance:\n"
                "    uses: slsa-framework/slsa-github-generator/.github/workflows/g.yml@v2.1.0\n")
        self.assertEqual(len(pins.check_workflow(text, "w.yml")), 1)

    def test_non_signing_local_and_docker_actions_are_ignored(self):
        self.assertEqual(check("      - uses: actions/checkout@v7", "      - uses: ./.github/actions/local",
                               "      - uses: docker://alpine:3"), [])

    def test_uses_inside_a_run_script_is_not_a_step(self):
        self.assertEqual(check("      - run: |", "          echo 'uses: sigstore/cosign-installer@v3'",
                               "          uses: sigstore/cosign-installer@v1"), [])

    def test_unreadable_constructs_fail_closed(self):
        cases = [("      - {uses: sigstore/cosign-installer@v3}", "flow-style"),
                 ("      - uses: *installer", "cannot be read"),
                 ("      - uses:", "no inline value")]
        for line, message in cases:
            with self.subTest(line=line):
                findings = check(line)
                self.assertEqual(len(findings), 1)
                self.assertIn(message, findings[0])
        findings = check(f"      - uses: sigstore/cosign-installer@{SHA}", "        with: {cosign-release: v2.5.2}")
        self.assertEqual(len(findings), 1)
        self.assertIn("not a block mapping", findings[0])


class Cli(unittest.TestCase):
    def run_gate(self, repo, *args):
        return subprocess.run([sys.executable, str(SCRIPT), str(repo), *args],
                              capture_output=True, text=True, timeout=30)

    def repo_with(self, text):
        temp = tempfile.TemporaryDirectory(prefix="signing-pins-")
        self.addCleanup(temp.cleanup)
        folder = Path(temp.name) / ".github" / "workflows"
        folder.mkdir(parents=True)
        if text is not None:
            (folder / "sign.yml").write_text(text)
        return Path(temp.name)

    def test_exit_codes_and_strict(self):
        bad = self.repo_with(workflow("      - uses: sigstore/cosign-installer@v3"))
        advisory = self.run_gate(bad)
        self.assertEqual(advisory.returncode, 0, advisory.stderr)
        self.assertIn("ADVISORY", advisory.stdout)
        strict = self.run_gate(bad, "--strict")
        self.assertEqual(strict.returncode, 1)
        self.assertIn("::error::.github/workflows/sign.yml:7:", strict.stdout)
        good = self.repo_with(workflow(f"      - uses: sigstore/cosign-installer@{SHA}", "        with:",
                                       "          cosign-release: v2.5.2"))
        clean = self.run_gate(good, "--strict")
        self.assertEqual(clean.returncode, 0, clean.stdout)
        self.assertIn("PASS — 1 workflow(s) scanned, 0 finding(s)", clean.stdout)

    def test_missing_directory_is_a_usage_error(self):
        self.assertEqual(self.run_gate(Path(tempfile.gettempdir()) / "no-such-signing-pins-repo").returncode, 2)

    def test_repository_without_workflows_passes(self):
        observed = self.run_gate(self.repo_with(None), "--strict")
        self.assertEqual(observed.returncode, 0)
        self.assertIn("0 workflow(s) scanned", observed.stdout)

    def test_undecodable_workflow_is_a_finding(self):
        repo = self.repo_with(None)
        (repo / ".github" / "workflows" / "bad.yml").write_bytes(b"\xff\xfe\x00")
        self.assertEqual(self.run_gate(repo, "--strict").returncode, 1)

    def test_json_row_matches_the_gate_result_schema_shape(self):
        repo = self.repo_with(workflow("      - uses: actions/attest@v1"))
        row = json.loads(self.run_gate(repo, "--json", "--strict").stdout)
        schema = json.loads(SCHEMA.read_text())
        for field in schema.get("required", []):
            self.assertIn(field, row)
        self.assertEqual(row["result"], "FAIL")
        self.assertEqual(row["gate_id"], "audit-harness:ci:signing-pins")
        self.assertEqual(row["metadata"]["finding_count"], 1)
        self.assertRegex(row["input_hash"], r"^sha256:[0-9a-f]{64}$")

    def test_dispatcher_output_pipes_through_emit_evidence(self):
        repo = self.repo_with(workflow("      - uses: actions/attest@v1"))
        cli = subprocess.run(["node", str(ROOT / "bin" / "audit-harness.js"), "signing-pins", str(repo), "--json"],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(cli.returncode, 0, cli.stderr)
        emitted = subprocess.run(["bash", str(ROOT / "scripts" / "emit-evidence.sh")], input=cli.stdout,
                                 capture_output=True, text=True, timeout=30)
        self.assertEqual(emitted.returncode, 0, emitted.stderr)
        statement = json.loads(emitted.stdout)
        self.assertTrue(statement["predicateType"].endswith("/gate-result/v1"))
        self.assertEqual(statement["predicate"]["gate_id"], "audit-harness:ci:signing-pins")

    def test_this_repository_is_clean(self):
        observed = self.run_gate(ROOT, "--strict")
        self.assertEqual(observed.returncode, 0, observed.stdout)


if __name__ == "__main__":
    unittest.main()
