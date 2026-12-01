"""Verify the audit-tests input commitment after the rollout action authenticates the DSSE row."""

import base64
import hashlib
import json
import sys
from pathlib import Path

GATE = "audit-tests"
SOURCE = "83885385e4adb6eeec568f8ff7e009112201210d"
SKILL_SNAPSHOT = "sha256:b09919af9b28efa153e2a3cb2fd81b1fb0d819b8860654e789646805f200f4fa"
GRADER = "sha256:71af6fceebdf49d3889dadbdf2bc0c1d490da4d33cad098acd8858ebe0ae4d98"
SPEC = "sha256:903555ec7e0e7d80db9f18076b50b8b9184a2f0a2b438859d15c9f8757428220"
PROFILE = {"id": "text-only-v1", "sha256": "sha256:d3e6e3e8a9ca463c6108025dfe75f49ca240d899a3e8f17b4259f339b1ee205f"}
# Ground-truth GitHub-hosted calibration run 46749666429, attempt 1. Hash the unmodified prior.statements.json.
BASELINE = "sha256:d7e663a7b8bdc39be72bcb74a985b8ec40aad6adc5cf9a2e94e9bbe29b4ce9a3"


def sha(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def input_hash(source, gate, spec, profile, baseline, statement_hash):
    fields = [
        "jrig-nightly-profiled-input/v1",
        source,
        gate,
        spec,
        profile["id"],
        profile["sha256"],
        baseline,
        statement_hash,
    ]
    return sha(json.dumps(fields, separators=(",", ":")).encode("utf-8"))


def verify(envelope, rich_bytes):
    (signed_row,) = envelope["rows"]
    signed = json.loads(base64.b64decode(signed_row["dsseEnvelope"]["payload"], validate=True))
    (raw,) = json.loads(rich_bytes)
    expected_gate = "jrig:ci:" + GATE
    predicate = signed["predicate"]
    metadata = raw["predicate"]["metadata"]
    if not (
        signed["predicateType"] == raw["predicateType"] == "https://evals.intentsolutions.io/gate-result/v1"
        and predicate["gate_id"] == expected_gate
        and raw["predicate"]["gate_id"] == "j-rig:local:audit-tests.MiniMax-M3"
        and predicate["gate_decision"] == raw["predicate"]["gate_decision"] == "pass"
        and predicate["commit_sha"] == raw["predicate"]["commit_sha"] == SOURCE
        and metadata["skill"]["name"] == GATE
        and metadata["skill"]["snapshot_sha256"] == SKILL_SNAPSHOT
        and metadata["selected_grader"]["grader_snapshot_sha256"] == GRADER
        and predicate["policy_hash"] == SPEC
        and metadata["provider"] == "minimax"
        and metadata["model"] == "MiniMax-M3"
        and metadata["execution_capability_profile"] == PROFILE
        and metadata["promotion_eligible"] is True
        and metadata["regression"]["enabled"] is True
        and metadata["regression"]["result"] == "no-regressions"
        and metadata["regression"]["baseline_sha256"] == BASELINE
    ):
        raise ValueError("Audit evidence does not match the reviewed rollout policy")

    commitment = input_hash(SOURCE, GATE, SPEC, PROFILE, BASELINE, sha(rich_bytes))
    subject = [{"name": expected_gate, "digest": {"sha256": commitment.removeprefix("sha256:")}}]
    if predicate["input_hash"] != commitment or signed["subject"] != subject:
        raise ValueError("Signed input or subject does not bind the exact profiled audit evidence")


if __name__ == "__main__":
    verify(json.loads(Path(sys.argv[1]).read_bytes()), Path(sys.argv[2]).read_bytes())
    print("Authenticated rollout row binds the reviewed audit-tests profile, baseline and rich statement.")
