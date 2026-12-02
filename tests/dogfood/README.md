# Rollout Gate Dogfood fixtures

These fixtures back `.github/workflows/rollout-gate-dogfood.yml`, the M6
first-downstream-adopter demonstration in which **audit-harness self-adopts the
`intent-rollout-gate` GitHub Action**.

| File | What it is |
| --- | --- |
| `bundle.json` | A representative Evidence Bundle in the kernel `gate-result/v1` wire shape (plain in-toto Statement v1 array). Three audit-harness gates (`escape-scan`, `crap-score`, `arch-check`), all `gate_decision: "pass"`. |
| `policy.json` | A rollout policy requiring all three gates to be present and PASS, forbidding `fail`/`error` decisions. |

## Why a committed fixture instead of a live bundle

The dogfood workflow also runs the harness's **live** `escape-scan --json |
emit-evidence` to prove audit-harness emits real Evidence Bundle rows. But the
`intent-rollout-gate@v0.1.0` Action consumes the **kernel `gate-result/v1`
predicate shape** (`gate_decision` / `gate_name` / `coverage` / `policy_ref`…),
which differs from the harness's native row shape. Committing a schema-valid
fixture guarantees the consume → decide step is deterministic and green in CI
regardless of the live row's shape, while still demonstrating the full
produce → consume → decide → surface loop.

## Released consumer

The released dogfood job runs on pull requests and pushes to main. Its Gate step sets `fail-on-block: 'true'`, so a block fails the job.

## Gate IDs are synthetic-but-self-referential

The `audit-harness:ci:*` gate IDs name real harness gates so the fixture reads
as audit-harness self-adopting, but the hashes/timestamps are placeholder
constants — no partner-engagement gate IDs appear here.

## Signed fixture qualification

The signed-fixture job uses the same three committed statements and rollout policy as the released dogfood job. It checks three outcomes with the Gate signer and Action at commit `498c9756a91db2d818d91627f372a06ea2503602`. Signed passing rows must allow, a signed failing escape-scan row must block with its gate ID, and the original unsigned rows must fail authentication.

The reviewed signer generates a new in-memory private key for each job. The Action gets the matching public key policy from the signer step's output, independently of the evidence file. This trust applies only to the representative CI fixtures. The job has read-only repository permissions and writes no transparency log entries. Production signing, issuer admission and external inclusion proofs require separate qualification.

The ordinary consumer stays pinned to v0.3.2 until the enforcing release and producer trust are ready, following steps 3–5 of the [Gate rollout plan](https://github.com/jeremylongshore/intent-rollout-gate/blob/5cf757aac0f33bf69d98fd1906e4d37a06a2296a/000-docs/012-PP-PLAN-incoming-evidence-verification-2026-11-11.md).
