# Research notes: how often a visible test check approves a wrong patch

Sources opened on 2026-12-19. Figures are from each paper's abstract unless a section is named.

## What the workshop asks for

[RLE @ ICLR 2027](https://rle-workshop.github.io/) lists, as its second question, "False-accept and false-reject rates of graders, measured against an independent check". The short track is 4 pages and the tiny track 2, both excluding references and appendices, double-blind, non-archival, in the ICLR 2027 template. Its reporting checklist asks a paper to name the grader used and any independent check of it. Each author may be on at most two submissions, and papers must be primarily human-authored with AI assistance disclosed.

## Audits of the benchmark's own tests

These measure the final grader, the benchmark's hidden tests, against a stronger oracle.

| Source | What it measured | Result |
|---|---|---|
| Wang, Pradel and Liu, [2503.15223](https://arxiv.org/abs/2503.15223) | Plausible patches of three tools on SWE-bench Verified, against the full developer suite, differential testing and manual inspection | 7.8% of patches count as correct while failing the developer-written suite; 29.6% of plausible patches behave differently from the reference; resolution rates inflated by 6.2 points |
| Yu et al., SWE-ABS, [2603.00520](https://arxiv.org/abs/2603.00520) | Strengthened tests for 50.2% of 500 Verified instances | 19.71% of previously passing patches rejected; the top agent falls from 78.80% to 62.20% |
| Li et al., [2604.01518](https://arxiv.org/abs/2604.01518) | Variants of the reference patch that survive the original tests | 77% of Verified instances admit a surviving variant; the top-10 agents' resolved rates fall by 4.2% to 9.0% under the added tests |
| Yu et al., UTBoost (ACL 2025), already cited in the first manuscript | Added unit tests for instances with insufficient tests | Figures to be re-read from the paper before they are quoted |
| Aggarwal and Hu, [2611.31839](https://arxiv.org/abs/2611.31839) | Tests that enforce details the task never states | 23% of Verified and 35% of Pro tasks flagged; relaxing the tests lets 61% of 2,186 failed patches pass |

The last row matters for this audit's reference: the hidden tests also reject correct patches, so a patch the visible check approves and the hidden tests reject is not always wrong.

## Tests used inside the agent loop

| Source | Relevance |
|---|---|
| Ahmed et al., [2511.16858](https://arxiv.org/abs/2511.16858) | First empirical study of test overfitting when a system resolves issues against tests generated from the issue |
| Chen et al., TestPrune, [2510.18270](https://arxiv.org/abs/2510.18270) | Reuses regression tests to check that a patch does not regress; 8.0% to 12.9% relative gain in resolution in Agentless, SWE-Agent and Trae |
| Jain et al., R2E-Gym, [2504.07164](https://arxiv.org/abs/2504.07164) | "Test-based verifiers suffer from low distinguishability"; pairs them with an execution-free verifier |
| Xia et al., Agentless, [2407.01489](https://arxiv.org/abs/2407.01489) | A fixed three-phase pipeline whose last phase is patch validation |
| Wu et al., [2611.10837](https://arxiv.org/abs/2611.10837) | Audit framework whose "central distinction separates checks visible during repair search from evidence reserved for final assessment" |

## Where this audit sits

The audits in the first table hold the benchmark's tests to a stronger standard. This audit takes the benchmark's hidden tests as the reference and measures the check an agent team can run before submitting: the repository's own suite, with the rule that no test passing at the base commit may fail. It reports both error rates on patches from two runs of one model, and it measures them on patches written before the current check existed, so the check could not have shaped them. R2E-Gym's "low distinguishability" is the nearest earlier statement; it is made for generated tests used to rank candidates, not for a repository's suite used as a pass or fail gate.

## Added 2026-12-20

- UTBoost, Yu et al., [2506.09289](https://arxiv.org/abs/2506.09289), abstract: 36 task instances with insufficient test cases and 345 erroneous patches labeled as passed in the original SWE-bench, affecting 40.9% of SWE-bench Lite and 24.4% of SWE-bench Verified leaderboard entries.
- Rajan, [2606.16062](https://arxiv.org/abs/2606.16062), "Auditing Reward Hackability in Code RL Training Environments": 22.4% of 49 SWE-bench Verified tasks accept a patch that behaves differently from the gold patch; of 873 training trajectories behind an open coding agent, 19.4% answer differently on a case the issue describes. It audits the reward a policy is trained on, which is the role the visible check would play if a team were trained against it.
