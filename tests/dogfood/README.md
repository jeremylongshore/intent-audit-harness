# Rollout Gate dogfood

The ordinary Audit Harness CI job runs the released Rollout Gate v1.0.0 over three signed statements. It runs escape-scan on an empty diff and emits that invocation’s canonical statement with `emit-evidence --append-to`. This measures the clean-diff case. It replaces the representative escape-scan row in `bundle.json` with the live statement. The other two rows, crap-score and arch-check, are committed fixtures. The release policy in `policy.json` requires all three gates to pass. A block or an authentication failure fails the job.

A separate fixture job exercises the original three representative rows. Signed passing rows must allow. A signed failing escape-scan row must block and name its gate ID. The unsigned statement array must fail authentication and block.

Both jobs use the signer from the immutable [Gate v1.0.0 commit](https://github.com/jeremylongshore/intent-rollout-gate/tree/cd711f9096781655166f9867dc83784063758ca5). The signer generates a fresh in-memory private key in each job. The verifier takes the corresponding public key policy from the signer step output. This authorizes only the CI dogfood inputs. External J-Rig verification uses a separate consumer with a pinned GitHub Actions workflow identity and transparency-log checks.
