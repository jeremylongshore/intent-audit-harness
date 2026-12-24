#!/usr/bin/env python3
"""Behaviour tests for the producer-run resolver in verify-jrig-nightly.yml.

The resolver is the shell step that decides WHICH J-Rig nightly run the weekly
check verifies. Its two rules are easy to break silently, because a wrong
choice still ends in a green check:

  1. Freshness: only runs inside the discovery window are considered.
  2. No fallback: the newest run that tried to publish signed rows must be the
     one verified; an older run is never accepted in its place.

The step's script is read straight from the workflow file, so these tests
exercise the shipped text. `gh` is replaced by a test double serving fixtures.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "verify-jrig-nightly.yml"
PRODUCER = "jeremylongshore/j-rig-skill-binary-eval"
NEW_SHA = "a" * 40
OLD_SHA = "b" * 40

FAKE_GH = """#!/usr/bin/env bash
case "$2" in
  *"/workflows/nightly-skill-evals.yml/runs"*) cat "$FIXTURES/runs.json" ;;
  *"/runs/"*"/artifacts"*)
    id=$(printf '%s' "$2" | sed -E 's#.*/runs/([0-9]+)/artifacts.*#\\1#')
    cat "$FIXTURES/artifacts-$id.json" ;;
  *) echo "unexpected gh call: $*" >&2; exit 9 ;;
esac
"""


def resolver_script() -> str:
    text = WORKFLOW.read_text()
    start = text.index("- name: Resolve the producer run to verify")
    start = text.index("run: |\n", start) + len("run: |\n")
    end = text.index("      - name: Select audit-tests evidence", start)
    lines = text[start:end].splitlines()
    return "\n".join(line[10:] if line.startswith(" " * 10) else line for line in lines) + "\n"


def stamp(days_ago: float) -> str:
    moment = datetime.now(timezone.utc) - timedelta(days=days_ago)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def run(run_id, sha, *, conclusion="success", attempt=1, days_ago=0.1, status="completed", event="schedule"):
    return {
        "id": run_id,
        "head_sha": sha,
        "run_attempt": attempt,
        "conclusion": conclusion,
        "event": event,
        "created_at": stamp(days_ago),
        "status": status,
        "head_branch": "main",
        "head_repository": {"full_name": PRODUCER},
    }


def signed(sha, run_id, attempt=1):
    return f"rollout-signed-rows-{sha}-{run_id}-{attempt}"


class ResolverTest(unittest.TestCase):
    def resolve(self, runs, artifacts, *, window="7", run_id=""):
        """Run the shipped step. `artifacts` maps run id -> list of (name, expired)."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fixtures = root / "fixtures"
            work = root / "work"
            tools = root / "bin"
            for path in (fixtures, work, tools):
                path.mkdir()
            (fixtures / "runs.json").write_text(json.dumps({"workflow_runs": runs}))
            for ident, names in artifacts.items():
                body = {"artifacts": [{"name": name, "expired": expired} for name, expired in names]}
                (fixtures / f"artifacts-{ident}.json").write_text(json.dumps(body))
            gh = tools / "gh"
            gh.write_text(FAKE_GH)
            gh.chmod(0o755)
            (work / "resolve.sh").write_text(resolver_script())
            env = {
                "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
                "FIXTURES": str(fixtures),
                "GITHUB_OUTPUT": str(work / "output.txt"),
                "GITHUB_STEP_SUMMARY": str(work / "summary.md"),
                "INPUT_RUN_ID": run_id,
                "MAX_AGE_DAYS": window,
                "PRODUCER": PRODUCER,
            }
            (work / "output.txt").touch()
            (work / "summary.md").touch()
            done = subprocess.run(
                ["bash", "resolve.sh"], cwd=work, env=env, capture_output=True, text=True, timeout=60, check=False
            )
            return done, (work / "output.txt").read_text(), (work / "summary.md").read_text()

    # A weekday run (no signed rows) newer than everything, then the run under
    # test, then an older run whose signed rows are valid and in the window.
    def stack(self, middle, middle_artifacts):
        runs = [run(3, OLD_SHA), middle, run(1, OLD_SHA, days_ago=3)]
        artifacts = {
            3: [("roster-outputs", False)],
            2: middle_artifacts,
            1: [(signed(OLD_SHA, 1), False), ("roster-outputs", False)],
        }
        return runs, artifacts

    def test_selects_the_newest_run_that_published_signed_rows(self):
        runs, artifacts = self.stack(run(2, NEW_SHA), [(signed(NEW_SHA, 2), False), ("roster-outputs", False)])
        done, output, summary = self.resolve(runs, artifacts)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(output, "run_id=2\n")
        self.assertIn("Run: 2 (attempt 1), event `schedule`", summary)
        self.assertIn("Discovery window: 7 day(s)", summary)

    def test_refuses_to_fall_back_past_a_failed_signing_attempt(self):
        runs, artifacts = self.stack(
            run(2, NEW_SHA, conclusion="failure"), [(signed(NEW_SHA, 2), False), ("roster-outputs", False)]
        )
        done, output, _ = self.resolve(runs, artifacts)
        self.assertEqual(done.returncode, 1)
        self.assertEqual(output, "")
        self.assertIn("run 2 (schedule,", done.stdout)
        self.assertIn("An older run is not accepted in its place", done.stdout)

    def test_refuses_a_cancelled_attempt_that_left_only_a_receipt(self):
        runs, artifacts = self.stack(run(2, NEW_SHA, conclusion="cancelled"), [(signed(NEW_SHA, 2), False)])
        done, output, _ = self.resolve(runs, artifacts)
        self.assertEqual((done.returncode, output), (1, ""))
        self.assertIn("conclusion cancelled", done.stdout)

    def test_refuses_a_rerun_whose_latest_attempt_published_nothing(self):
        runs, artifacts = self.stack(
            run(2, NEW_SHA, attempt=2), [(signed(NEW_SHA, 2, attempt=1), False), ("roster-outputs", False)]
        )
        done, output, _ = self.resolve(runs, artifacts)
        self.assertEqual((done.returncode, output), (1, ""))
        self.assertIn("attempt 2", done.stdout)

    def test_refuses_expired_signed_rows_on_the_newest_attempt(self):
        runs, artifacts = self.stack(run(2, NEW_SHA), [(signed(NEW_SHA, 2), True), ("roster-outputs", False)])
        done, output, _ = self.resolve(runs, artifacts)
        self.assertEqual((done.returncode, output), (1, ""))

    def test_refuses_signed_rows_without_roster_outputs(self):
        runs, artifacts = self.stack(run(2, NEW_SHA), [(signed(NEW_SHA, 2), False)])
        done, output, _ = self.resolve(runs, artifacts)
        self.assertEqual((done.returncode, output), (1, ""))

    def test_passes_over_runs_that_never_tried_to_publish(self):
        for middle in (run(2, NEW_SHA), run(2, NEW_SHA, conclusion="failure")):
            with self.subTest(conclusion=middle["conclusion"]):
                runs, artifacts = self.stack(middle, [("roster-outputs", False)])
                done, output, _ = self.resolve(runs, artifacts)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(output, "run_id=1\n")

    def test_a_run_still_in_progress_is_not_yet_evidence(self):
        middle = run(2, NEW_SHA, conclusion=None, status="in_progress")
        runs, artifacts = self.stack(middle, [(signed(NEW_SHA, 2), False)])
        done, output, _ = self.resolve(runs, artifacts)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(output, "run_id=1\n")

    def test_signed_rows_older_than_the_window_do_not_count(self):
        runs = [run(3, OLD_SHA), run(1, OLD_SHA, days_ago=8)]
        artifacts = {3: [("roster-outputs", False)], 1: [(signed(OLD_SHA, 1), False), ("roster-outputs", False)]}
        done, output, _ = self.resolve(runs, artifacts, window="7")
        self.assertEqual((done.returncode, output), (1, ""))
        self.assertIn("No J-Rig nightly run has published signed rows since", done.stdout)
        done, output, _ = self.resolve(runs, artifacts, window="14")
        self.assertEqual((done.returncode, output), (0, "run_id=1\n"))

    def test_runs_from_other_branches_repositories_and_events_are_ignored(self):
        good = [(signed(NEW_SHA, 2), False), ("roster-outputs", False)]
        variants = {
            "branch": {"head_branch": "feature"},
            "repository": {"head_repository": {"full_name": "someone/fork"}},
            "event": {"event": "pull_request"},
        }
        for name, change in variants.items():
            with self.subTest(name):
                done, output, _ = self.resolve([{**run(2, NEW_SHA), **change}], {2: good})
                self.assertEqual((done.returncode, output), (1, ""))

    def test_zero_window_forces_the_alarm(self):
        runs, artifacts = self.stack(run(2, NEW_SHA), [(signed(NEW_SHA, 2), False), ("roster-outputs", False)])
        done, output, _ = self.resolve(runs, artifacts, window="0")
        self.assertEqual((done.returncode, output), (1, ""))

    def test_explicit_run_id_skips_discovery_and_is_validated(self):
        done, output, _ = self.resolve([], {}, run_id="12345")
        self.assertEqual((done.returncode, output), (0, "run_id=12345\n"))
        for bad in ("0", "12a", "1 2", "-5"):
            with self.subTest(bad):
                done, output, _ = self.resolve([], {}, run_id=bad)
                self.assertEqual((done.returncode, output), (1, ""))
        done, output, _ = self.resolve([], {}, window="seven")
        self.assertEqual((done.returncode, output), (1, ""))

    def test_the_schedule_default_window_is_seven_days(self):
        self.assertIn("MAX_AGE_DAYS: ${{ inputs.max_age_days || '7' }}", WORKFLOW.read_text())


if __name__ == "__main__":
    unittest.main()
