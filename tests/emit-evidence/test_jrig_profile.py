"""Offline tests of the post-authentication proof binding; envelopes here are fixtures."""

import base64
import hashlib
import json
import runpy
import unittest
from pathlib import Path

PROOF = runpy.run_path(str(Path(__file__).resolve().parents[2] / "ci/verify-jrig-profile.py"))
ROW_TYPE = "https://evals.intentsolutions.io/gate-result/v1"


def encoded(value):
    return json.dumps(value, separators=(",", ":")).encode()


def hash_bytes(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def pack(signed):
    return {"rows": [{"dsseEnvelope": {"payload": base64.b64encode(encoded(signed)).decode()}}]}


class ProfileBinding(unittest.TestCase):
    def setUp(self):
        self.metadata = {
            "skill": {"name": "audit-tests", "snapshot_sha256": PROOF["SKILL_SNAPSHOT"]},
            "selected_grader": {"grader_snapshot_sha256": PROOF["GRADER"]},
            "provider": "minimax",
            "model": "MiniMax-M3",
            "promotion_eligible": True,
            "execution_capability_profile": dict(PROOF["PROFILE"]),
            "regression": {"enabled": True, "result": "no-regressions", "baseline_sha256": PROOF["BASELINE"]},
        }
        self.raw = [
            {
                "predicateType": ROW_TYPE,
                "predicate": {
                    "gate_id": "j-rig:local:audit-tests.MiniMax-M3",
                    "gate_decision": "pass",
                    "commit_sha": PROOF["SOURCE"],
                    "metadata": self.metadata,
                },
            }
        ]

    def signed(self, data):
        fields = [
            "jrig-nightly-profiled-input/v1",
            PROOF["SOURCE"],
            "audit-tests",
            PROOF["SPEC"],
            "text-only-v1",
            PROOF["PROFILE"]["sha256"],
            PROOF["BASELINE"],
            hash_bytes(data),
        ]
        commitment = hash_bytes(encoded(fields))
        return {
            "predicateType": ROW_TYPE,
            "predicate": {
                "gate_id": "jrig:ci:audit-tests",
                "gate_decision": "pass",
                "commit_sha": PROOF["SOURCE"],
                "policy_hash": PROOF["SPEC"],
                "input_hash": commitment,
            },
            "subject": [{"name": "jrig:ci:audit-tests", "digest": {"sha256": commitment[7:]}}],
        }

    def test_independent_producer_vector(self):
        result = PROOF["input_hash"](
            "d" * 40,
            "synthetic",
            "sha256:" + "c" * 64,
            PROOF["PROFILE"],
            "sha256:7e1a195bd0df5a9d79b7c3340d89d522f44fe48b39d863b322d8558b2842c683",
            "sha256:9a30973c64a1e4cc71830cb1a5f7a06ccf7079b1da20ba2c48b22f130c313104",
        )
        self.assertEqual(result, "sha256:873b6c1f047af265f3cd27d1b0b3888bd667f42527476a09f5bc8b316788d80f")

    def test_exact_raw_bytes_and_signed_subject_are_both_required(self):
        data = encoded(self.raw)
        signed = self.signed(data)
        PROOF["verify"](pack(signed), data)
        with self.assertRaises(ValueError):
            PROOF["verify"](pack(signed), data + b"\n")
        signed["subject"][0]["digest"]["sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            PROOF["verify"](pack(signed), data)

    def test_integrity_does_not_substitute_for_reviewed_semantics(self):
        for field, value in [
            ("promotion_eligible", False),
            ("model", "another-model"),
            ("selected_grader", {"grader_snapshot_sha256": "sha256:" + "0" * 64}),
            ("skill", {"name": "audit-tests", "snapshot_sha256": "sha256:" + "0" * 64}),
            ("execution_capability_profile", {"id": "text-only-v1", "sha256": "0" * 64}),
            ("regression", {"enabled": True, "result": "no-regressions", "baseline_sha256": "sha256:" + "0" * 64}),
        ]:
            with self.subTest(field=field):
                original = self.metadata[field]
                self.metadata[field] = value
                data = encoded(self.raw)
                with self.assertRaises(ValueError):
                    PROOF["verify"](pack(self.signed(data)), data)
                self.metadata[field] = original


if __name__ == "__main__":
    unittest.main()
