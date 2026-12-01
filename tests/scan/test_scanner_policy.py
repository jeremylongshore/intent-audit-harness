"""Policy binding is a byte witness, not a guessed scanner configuration."""
import importlib.util
import json
import subprocess
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location(
    "scanner_policy", Path(__file__).resolve().parents[2] / "scripts/scanner_policy.py")
POLICY = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(POLICY)


class PolicyBinding(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.executable = self.root / "scanner"
        self.executable.write_bytes(b"synthetic scanner")
        self.repo = self.root / "repo"
        self.repo.mkdir()
        (self.repo / ".semgrepignore").write_text("")

    def bind(self, tool="gitleaks", env=None):
        return POLICY.capture_policy(tool, self.repo, self.executable, env or {})

    def test_default_and_ignore_absence_are_bound(self):
        initial = self.bind()
        self.assertEqual(initial["status"], "resolved")
        (self.repo / ".gitleaksignore").write_text("fingerprint\n")
        self.assertNotEqual(initial, self.bind())
        self.executable.write_bytes(b"changed scanner defaults")
        self.assertNotEqual(initial, self.bind())

    def test_effective_precedence_and_transitive_cwd_extension(self):
        (self.repo / "extended.toml").write_text('title="base"\n')
        config = self.root / "outside.toml"
        config.write_text('[extend]\npath="extended.toml"\n')
        env = {"GITLEAKS_CONFIG": str(config), "GITLEAKS_CONFIG_TOML": "SECRET-CANARY"}
        first = self.bind(env=env)
        self.assertEqual(first["status"], "resolved")
        (self.repo / "extended.toml").write_text('title="changed"\n')
        self.assertNotEqual(first, self.bind(env=env))
        output = json.dumps(first)
        self.assertNotIn("SECRET-CANARY", output)
        self.assertNotIn(str(self.root), output)
        config.unlink()
        self.assertIn("missing-dependency", self.bind(env=env)["reasons"])

    def test_deep_toml_is_unresolved_instead_of_crashing_below_byte_cap(self):
        content = 'x=' + '[' * 1500 + '0' + ']' * 1500
        self.assertLess(len(content), POLICY.LIMIT)
        (self.repo / ".gitleaks.toml").write_text(content)
        result = self.bind()
        self.assertEqual(result["status"], "unresolved")
        self.assertIn("unsupported-config", result["reasons"])

    def test_alternate_extension_key_grammar_is_explicitly_unresolved(self):
        for content in ('[Extend]\npath="external.toml"', '[extend]\nPATH="external.toml"',
                        '\"extend.path\"="external.toml"'):
            (self.repo / ".gitleaks.toml").write_text(content)
            result = self.bind()
            self.assertEqual(result["status"], "unresolved")
            self.assertIn("unsupported-config", result["reasons"])

    def test_inline_toml_bytes_and_environment_change_identity(self):
        a = self.bind(env={"GITLEAKS_CONFIG_TOML": 'title="a"'})
        b = self.bind(env={"GITLEAKS_CONFIG_TOML": 'title="b"'})
        self.assertEqual(a["status"], "resolved")
        self.assertNotEqual(a, b)
        self.assertNotEqual(a, self.bind(env={"GITLEAKS_CONFIG_TOML": 'title="a"', "OTHER": "1"}))

    def test_missing_malformed_cycle_and_oversized_configs_unresolved(self):
        for content in ('[', '[extend]\npath=".gitleaks.toml"\n', 'x' * (POLICY.LIMIT + 1)):
            with self.subTest(size=len(content)):
                (self.repo / ".gitleaks.toml").write_text(content)
                self.assertEqual(self.bind()["status"], "unresolved")

    def test_semgrep_remote_default_and_missing_are_unresolved(self):
        for value in ("", "auto", "p/python", "https://example.invalid/rules", "absent.yaml"):
            with self.subTest(value=value):
                self.assertEqual(self.bind("semgrep", {"SEMGREP_RULES": value})["status"], "unresolved")

    def test_local_rules_bytes_and_directory_membership_are_bound(self):
        rules = self.root / "rules"
        rules.mkdir()
        file = rules / "a.yaml"
        file.write_text("rules: []")
        env = {"SEMGREP_RULES": str(rules)}
        first = self.bind("semgrep", env)
        self.assertEqual(first["status"], "resolved")
        file.write_text("rules: [changed]")
        self.assertNotEqual(first, self.bind("semgrep", env))
        file.unlink()
        self.assertEqual(self.bind("semgrep", env)["status"], "unresolved")

    def test_complex_ignore_and_git_targeting_not_silently_complete(self):
        rules = self.root / "rules.yaml"
        rules.write_text("rules: []")
        env = {"SEMGREP_RULES": str(rules)}
        (self.repo / ".semgrepignore").write_text(":include external.ignore\n")
        self.assertIn("complex-ignore-unresolved", self.bind("semgrep", env)["reasons"])
        (self.repo / ".semgrepignore").unlink()
        (self.repo / ".git").mkdir()
        self.assertIn("git-targeting-unresolved", self.bind("semgrep", env)["reasons"])

    def test_product_selector_cannot_be_bound_to_same_named_local_file(self):
        for value in ("policy", "code", "secrets", "supply-chain", "r2c", "code,secrets"):
            (self.repo / value).write_text("rules: []")
            self.assertIn("rules-selection-unresolved",
                          self.bind("semgrep", {"SEMGREP_RULES": value})["reasons"])
        (self.repo / "rules.yaml").write_text("rules: []")
        self.assertEqual(self.bind("semgrep", {"SEMGREP_RULES": "./rules.yaml"})["status"], "resolved")

    def test_unreadable_rules_directory_is_not_a_complete_empty_tree(self):
        rules = self.root / "rules"
        rules.mkdir()
        original = POLICY.os.scandir
        def fail_selected(path):
            if Path(path) == rules:
                raise PermissionError("private diagnostic must not escape")
            return original(path)
        with patch.object(POLICY.os, "scandir", side_effect=fail_selected):
            result = self.bind("semgrep", {"SEMGREP_RULES": str(rules)})
        self.assertEqual(result["status"], "unresolved")
        self.assertIn("unreadable-directory", result["reasons"])
        self.assertNotIn("private diagnostic", json.dumps(result))

    def test_subject_directory_aliases_are_explicitly_unresolved(self):
        rules = self.root / "rules.yaml"
        rules.write_text("rules: []")
        for git in (False, True):
            checkout = self.root / ("git-checkout" if git else "plain-directory")
            checkout.mkdir()
            if git:
                subprocess.run(["git", "init", "-q", str(checkout)], check=True)
            for ancestor in (False, True):
                with self.subTest(git=git, ancestor=ancestor):
                    target = checkout / ("ancestor-target" if ancestor else "direct-target")
                    target.mkdir()
                    physical = target / "nested" if ancestor else target
                    physical.mkdir(exist_ok=True)
                    (physical / ".semgrepignore").write_text("")
                    alias = self.root / f"alias-{git}-{ancestor}"
                    alias.symlink_to(target, target_is_directory=True)
                    subject = alias / "nested" if ancestor else alias
                    result = POLICY.capture_policy("semgrep", subject, self.executable,
                                                   {"SEMGREP_RULES": str(rules)})
                    self.assertEqual(result["status"], "unresolved")
                    self.assertIn("subject-alias-unresolved", result["reasons"])

    def test_ancestor_git_and_external_git_environment_are_unresolved(self):
        rules = self.root / "rules.yaml"
        rules.write_text("rules: []")
        env = {"SEMGREP_RULES": str(rules)}
        (self.root / ".git").mkdir()
        self.assertIn("git-targeting-unresolved", self.bind("semgrep", env)["reasons"])
        (self.root / ".git").rmdir()
        for key in ("GIT_DIR", "GIT_CONFIG_GLOBAL", "SEMGREP_BASELINE_COMMIT"):
            self.assertIn("environment-targeting-unresolved",
                          self.bind("semgrep", dict(env, **{key: "private-value"}))["reasons"])

    def test_semgrep_implicit_ignore_defaults_are_unresolved(self):
        rules = self.root / "rules.yaml"
        rules.write_text("rules: []")
        (self.repo / ".semgrepignore").unlink()
        self.assertIn("default-ignore-unresolved",
                      self.bind("semgrep", {"SEMGREP_RULES": str(rules)})["reasons"])

    def test_symlink_and_fifo_policy_inputs_never_read_as_regular(self):
        config = self.repo / ".gitleaks.toml"
        config.symlink_to(self.executable)
        self.assertEqual(self.bind()["status"], "unresolved")
        config.unlink()
        import os
        os.mkfifo(config)
        self.assertEqual(self.bind()["status"], "unresolved")


if __name__ == "__main__":
    unittest.main()
