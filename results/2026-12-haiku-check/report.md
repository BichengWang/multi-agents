# Benchmark report

dataset `multilang`, tasks created since 2026-07-01, seed 7, modal sandboxes

47 of 47 tasks have a valid result for every team. Resolve rate shows the Wilson 95% confidence interval. Wall time is the median team solve time per task. *Timed out* counts tasks where the team hit the solve timeout and was graded on what it had produced (cost unknown).

| Team | Resolved | Rate (95% CI) | Mean cost/task | Median cost/task | Cost/resolved | Median wall time | Timed out | Excluded |
|---|---|---|---|---|---|---|---|---|
| `solo:worker=claude@claude-haiku-5-5` | 25/47 | 53.2% (39.2%–66.7%) | $0.049 | $0.015 | $0.093 | 87 s | 0 | 0 |
| `review:coder=claude@claude-haiku-5-5,reviewer=check,rounds=3` | 25/47 | 53.2% (39.2%–66.7%) | ≥$0.089 (1 unpriced) | $0.015 (priced runs only; 1 unpriced) | ≥$0.168 (1 unpriced) | 7.2 min | 1 | 0 |
| `best:workers=claude@claude-haiku-5-5+claude@claude-haiku-5-5+claude@claude-haiku-5-5,judge=check` | 25/47 | 53.2% (39.2%–66.7%) | $0.146 | $0.037 | $0.275 | 7.9 min | 0 | 0 |

## Paired comparison vs `solo:worker=claude@claude-haiku-5-5`

Same tasks for both teams. Wins: the team resolved a task the baseline did not; losses: the reverse. p is the exact two-sided McNemar test on those discordant tasks (no multiplicity correction across teams). The 95% CI of Δ is Newcombe's (1998) method 10 for paired proportions. Extra cost per extra resolved task: the team's total model cost minus the baseline's, divided by wins minus losses.

| Team | Tasks | Wins | Losses | Δ resolve rate | 95% CI of Δ | p (McNemar exact) | Extra model cost per extra resolved |
|---|---|---|---|---|---|---|---|
| `review:coder=claude@claude-haiku-5-5,reviewer=check,rounds=3` | 47 | 2 | 2 | +0.0 pts | -9.0 to +9.0 pts | 1.0000 | n/a (no net gain) |
| `best:workers=claude@claude-haiku-5-5+claude@claude-haiku-5-5+claude@claude-haiku-5-5,judge=check` | 47 | 2 | 2 | +0.0 pts | -9.0 to +9.0 pts | 1.0000 | n/a (no net gain) |

## Compute

Sandbox-hours sum timed spans, so they bound billed time from below (sandbox start-up and fork setup are not timed): the team's own sandbox for the whole solve, plus every run in a fork of it (`review`: the reviewer; `best`: each worker and the judge; other team kinds: none counted), plus the grading sandbox. Priced at $0.668 per sandbox-hour, Modal's list price for the runner's sandbox (2 cores, 16 GiB; see the benchmark guide's cost estimate); `--sandbox-usd-per-hour` sets another rate.

| Team | Solve sandbox-hours | vs baseline | Grading sandbox-hours | Solve sandbox cost/task | Model + solve sandbox cost/task | vs baseline |
|---|---|---|---|---|---|---|
| `solo:worker=claude@claude-haiku-5-5` | 3.7 h | 1.0× | 4.8 h | $0.053 | $0.103 | 1.0× |
| `review:coder=claude@claude-haiku-5-5,reviewer=check,rounds=3` | 17.1 h | 4.6× | 4.6 h | $0.244 | unpriced | n/a |
| `best:workers=claude@claude-haiku-5-5+claude@claude-haiku-5-5+claude@claude-haiku-5-5,judge=check` | 32.9 h | 8.8× | 5.0 h | $0.468 | $0.614 | 6.0× |

## Unresolved tasks by failure class

From each unresolved record's grading report, without reading logs. *No F2P result*: none of the hidden FAIL_TO_PASS tests produced a result (for example, the hidden tests do not compile against the patch). *F2P ran, not all pass*: some did, and at least one failed or produced none, while no PASS_TO_PASS test fails. *P2P regression*: a PASS_TO_PASS test fails. *Other*: an empty patch, a grading timeout, a patch rejected outside the hidden test patch's files, or an errored pair counted as unresolved.

| Team | Unresolved | No F2P result | F2P ran, not all pass | P2P regression | Other |
|---|---|---|---|---|---|
| `solo:worker=claude@claude-haiku-5-5` | 22 | 7 | 12 | 3 | 0 |
| `review:coder=claude@claude-haiku-5-5,reviewer=check,rounds=3` | 22 | 8 | 12 | 2 | 0 |
| `best:workers=claude@claude-haiku-5-5+claude@claude-haiku-5-5+claude@claude-haiku-5-5,judge=check` | 22 | 6 | 10 | 6 | 0 |

## Reviewer and judge

The reviewer's verdict on each final patch (`meta.accepted`) against resolution. Precision: resolved among approved; specificity: rejected among unresolved.

| Team | Tasks | Approved, resolved | Approved, unresolved | Rejected, resolved | Rejected, unresolved | Precision | Specificity |
|---|---|---|---|---|---|---|---|
| `review:coder=claude@claude-haiku-5-5,reviewer=check,rounds=3` | 46 | 22 | 18 | 3 | 3 | 22/40 (55%) | 3/21 (14%) |

Tasks where two or more candidates share the judge's top score (ties go to the earliest candidate).

| Team | Tasks judged | Top score tied |
|---|---|---|
| `best:workers=claude@claude-haiku-5-5+claude@claude-haiku-5-5+claude@claude-haiku-5-5,judge=check` | 47 | 46/47 (98%) |

## Excluded and errored pairs

None.

## Not run

None.
