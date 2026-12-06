# Evidence behind the grading-rule comparison

Source checks for the workshop manuscript, December 2, 2026.

## Which grading decision changed?

The pinned SWE-bench-Live evaluator applies the hidden test patch first and the submitted patch second. It rebuilds and runs the tests, then decides resolution from the parsed outcomes. Every required FAIL_TO_PASS test must appear among the passing tests. A listed PASS_TO_PASS test missing from the log contributes no failure. The final predicate contains no clean-apply requirement. The runner used for the first published results added this requirement. Replaying the two predicates on the same records isolates a change in the scoring decision while holding the generated patches and recorded test outcomes fixed. [Upstream application and execution](https://github.com/microsoft/SWE-bench-Live/blob/62d02936a0726fbf4597b05bd07b09fb99eddae6/evaluation/evaluation.py#L105-L129) · [Upstream resolution predicate](https://github.com/microsoft/SWE-bench-Live/blob/62d02936a0726fbf4597b05bd07b09fb99eddae6/evaluation/evaluation.py#L174-L193) · [Pilot grading history, Appendix B](../../docs/paper/index.md#appendix-b-grading-rules-and-outcome-sensitivity)

### Replaying the rejected files

For every recorded rejected path, reconstruct the base file at the task's pinned Git revision and verify its Git blob ID against the candidate diff. In a fresh directory apply the candidate's edits to that path. In a second fresh directory apply the corresponding hidden test edits first, then apply the identical candidate edits. Use the pilot's `git apply --reject --whitespace=nowarn` flags in both conditions. A candidate that fails on its base could already have a bad preimage. A candidate that applies on the base and fails only after the hidden edit demonstrates direct interference on that path. [Replay script](replay_patch_order.py) · [Pinned task rows](https://huggingface.co/datasets/SWE-bench-Live/MultiLang/tree/3638632e8153a10ca422c1022bed79023084b5c9/data)

All 61 submission–file pairs reproduced this pattern, spanning 49 submissions on 21 issues. They involved 26 distinct repository/revision/path combinations, three of which were file creations on paths absent from the base. By arm, 14 solo, 17 review and 18 best-of-three submissions had a rejection. The 49 include all 28 submissions that passed the recorded tests despite rejection. The replay concerns patch application on the affected paths. Behavioral outcomes throughout the paper still come from the pilot's stored test reports. [Pilot records](../../results/2026-10-haiku-pilot/results.jsonl.gz)

Two other results place this mechanism in context.

- Goel, Steenhoek and Hu (November 2026) analyzed resolved trajectories. In their SWE-bench Verified evaluation the harness reset test files, so they treated edits to tests as ungraded. They report that 61% of extra edits in their Verified sample added tests. In MultiLang, the order of application allows overlapping test edits to change the patch-application outcome. The two datasets and trajectory samples differ, so the 61% describes only their study. [Goel et al., abstract and §3.2](https://arxiv.org/html/2611.34875v1)
- UTBoost augmented developer tests in SWE-bench Lite and Verified. Yu et al. identify 345 previously passing patches as erroneous and report 11 ranking changes on Verified. This gives a separate way for grading to move rankings. UTBoost changes the evidence about patch behavior by running more tests. The pilot changes how the same evidence counts toward resolution. Neither grading rule in the pilot establishes that a patch fulfills every issue requirement. [Yu et al., ACL 2025](https://aclanthology.org/2025.acl-long.189/)

## What would identify a reviewer or selector benefit?

**Review.** In SWE-Review, the no-review baseline grades the original patches. Approval retains a patch and a change request returns it to the original generator for one revision. For the same-model GLM-5 condition the resolution rate rose from 72.2% to 75.0%. For the same-model Qwen3-30B-A3B condition it rose from 27.5% to 28.2%. Those measurements follow the same patches through a decision. The present pilot drew a fresh first patch for its review arm, so comparing that arm with solo estimates the workflow difference. A repeat could grade each first patch, fork it before feedback, and give one branch a matched unguided revision to measure the added value of the feedback itself. [Wang et al., §3.1 and Table 2](https://arxiv.org/html/2607.06065v1) · [Pilot arms and grading](../../docs/paper/index.md#3-the-pilot)

**Selection.** In the three-candidate Sonnet 3.7 condition of the Trae study on SWE-bench Verified, the expected success rate of a uniform random choice was 61.33%. The DeiBase pointwise selector achieved 62.33%, and selecting a passing patch whenever one existed would have achieved 70.00%. The selector gained 1.00 percentage point over random choice while leaving 7.67 points of achievable gain unused. To compute those quantities in a repeat, grade all three candidates per issue. Uniform random success is the mean of the three hidden-test outcomes, oracle success is their maximum, and actual success is the selected outcome. Average each quantity over the same issues. A tie count alone cannot determine any missed gain. [Trae Research, §§2 and 5.1, Table 1](https://arxiv.org/html/2507.23370v1) · [Pilot selection records, Appendix F](../../docs/paper/index.md#appendix-f-verifier-detail)

## What changed on individual issues?

We paired the last record for each issue and arm in the first published archive (commit `8d7d046`) with its current counterpart. All 144 pairs had identical submitted patch text, start time and parsed test report. The earlier stored verdict matched the reconstructed clean-apply rule on every pair. The newer stored verdict matched the test-only rule on every pair. [First published records](https://github.com/BichengWang/multi-agents/blob/8d7d046/results/2026-10-haiku-pilot/results.jsonl.gz) · [Current records](../../results/2026-10-haiku-pilot/results.jsonl.gz)

For example, on `duckdb__duckdb-23634` every arm passed the tests, but review alone had hunks rejected in `test/configs/force_storage_restart.json` and `test/configs/stats_dependent_tests.json`. Dropping the clean-apply requirement removed a review loss. [Pilot grading records](../../results/2026-10-haiku-pilot/results.jsonl.gz)

The table counts issues by their team-versus-solo result before and after the rule change. A tie includes both configurations passing or both failing. The replication script also prints the issue identifiers for every change. [Paired reanalysis](paired_reanalysis.py)

| Clean apply → test only | Review | Best of three |
|---|---:|---:|
| Loss → tie | 4 | 5 |
| Win → tie | 1 | 1 |
| Tie → loss | 0 | 1 |
| Tie → win | 0 | 1 |
| Win → win | 2 | 1 |
| Tie → tie | 41 | 39 |
| Total | 48 | 48 |

Review returned a later patch on nine issues. Five passed and four failed. If every unseen first patch had passed, review would have lost four resolutions compared with returning those first patches. If every one had failed, it would have gained five. The corresponding counts for selection were twelve passes and seven failures in nineteen later selections. The bounds use the recorded index of the returned patch, which can differ from the last one generated. Hidden-test replay of saved intermediate states would narrow these bounds to an observed difference. [Reanalysis](paired_reanalysis.py) · [Yang et al., November 2026](https://arxiv.org/abs/2611.22901)

## What this evidence can support in a deployment audit

The 48-issue pilot supports a narrow claim: a scoring policy can reverse the ordering of workflows on the same stored outcomes. It does not establish that a proposed repair is safe to merge, that reviewer feedback caused a repair, or that either team would save maintainers time in use.

For an audited repair, keep the base revision, final patch, test-environment identity, patch-application status and parsed test results as separate records. Report disagreements between scoring rules rather than hiding them behind one pass rate. A supervised pilot must still establish what maintainers catch or correct, how much review time the workflow consumes, and which failures a human must block. Intermediate patches and a matched no-feedback comparison are needed before giving the reviewer credit for a later success.
