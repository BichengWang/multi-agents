# Grader audit, December 2026

The [December check](check-2026-12.md) gave teams the task's visible test suite as reviewer and
judge, and it approved most of the patches that the hidden tests reject. That count rested on one
patch per task, judged by a version of the check that has since been fixed (#141). This audit
replays the current check on 186 patches that no check shaped, and grades every stored candidate
with the hidden tests. It follows the [protocol](grader-audit-protocol.md) and its correction of
2026-12-19, and called no model.

**The current check approved 69 of the 82 patches that the hidden tests reject: a false-accept
rate of 84.1% (95% CI 67.2% to 98.6%).** It rejected 11 of the 104 patches they accept (10.6%,
2.0% to 21.2%). An approved patch resolved its task 57.4% of the time; any patch did 55.9% of the
time.

| Sample | Patches | Tasks | Approved | Approved, of unresolved | False-accept rate | Rejected, of resolved | False-reject rate | Precision |
|---|---|---|---|---|---|---|---|---|
| October submissions, all three teams | 139 | 48 | 120 | 50 of 60 | 83.3% [66.2, 98.1] | 9 of 79 | 11.4% [2.6, 22.0] | 58.3% [43.9, 72.9] |
| December solo | 47 | 47 | 42 | 19 of 22 | 86.4% [70.0, 100.0] | 2 of 25 | 8.0% [0.0, 20.0] | 54.8% [39.5, 69.8] |
| Both (primary sample) | 186 | 49 | 162 | 69 of 82 | 84.1% [67.2, 98.6] | 11 of 104 | 10.6% [2.0, 21.2] | 57.4% [43.3, 71.5] |

A patch is one distinct nonempty patch on one task from one run. None of the agents that wrote
these patches saw a verdict from the check. Intervals are 95% percentile bootstrap intervals over
tasks, 10,000 resamples, with all patches of a task kept together. No check timed out or failed
for infrastructure reasons, and no patch was left out.

Under the rule first published, which also requires every hunk to apply, the same patches give
100 of 119 unresolved patches approved (84.0%, 71.0% to 95.1%), 5 of 67 resolved ones rejected
(7.5%, 0.0% to 17.8%) and precision 38.3% (26.2% to 50.9%).

## What the check missed

The class of each false accept comes from the grading record. No log was read and nothing was
labelled by hand.

| What the hidden tests found | Approved, unresolved patches |
|---|---|
| Target tests ran and did not all pass | 33 |
| Target tests produced no result | 27 |
| A designated regression test failed | 9 |

- **60 of the 69 are target tests.** They fail at the base commit or exist only in the hidden test
  patch. The check's rule never asks them to pass, so rerunning the existing suite cannot catch
  these patches.
- **The 9 regressions were not visible either** (exploratory; see below). The protocol read a
  failed regression test as a miss the check could in principle have seen. On lookup, none of the
  14 failing tests was failing in the visible run of the same patch.

## Exploratory, not in the protocol

Both analyses were added after the results above were seen. They use the primary sample only.

**Where each failed regression test stood in the visible run.** Every replayed check stores its
per-test results, so each hidden regression test that failed on an approved patch can be looked
up in the visible run of that patch.

| In the visible check of the same patch | Tests, counted once per patch | Tasks |
|---|---|---|
| Not in the run: the hidden test patch adds the test | 5 | `agentscope-ai__agentscope-java-2257`, `langchain4j__langchain4j-5806` |
| Passed, and passed in both base-commit runs | 5 | `nunit__nunit-5351` |
| Passed, and changed status between the two base-commit runs | 4 | `btraceio__btrace-897` |
| Failed | 0 | |

For the first row the two tests were confirmed in the dataset: both are added by the task's
hidden test patch and listed as `PASS_TO_PASS`.

**Does approval carry any signal?** The check rejected 24 patches, and 11 of them are resolved
(45.8%). The resolved share among approved patches minus the share among rejected ones is +11.6
points (95% CI −33.7 to +47.9). The 24 rejections fall on 9 tasks, and on only 5 of the 49 tasks
did the check approve some patches and reject others, so the verdict is close to a property of
the task and the interval is wide.

## The December check, as it was

The December records hold verdicts from the check before #141, on patches it judged as reviewer
and judge. They are not pooled with the table above.

| Sample | Patches | Tasks | Approved | Approved, of unresolved | False-accept rate | Rejected, of resolved | False-reject rate |
|---|---|---|---|---|---|---|---|
| Best-of-3 candidates | 136 | 47 | 107 | 43 of 60 | 71.7% [51.2, 89.8] | 12 of 76 | 15.8% [3.9, 30.0] |
| Review, first-round patches | 46 | 46 | 37 | 17 of 21 | 81.0% [62.5, 95.7] | 5 of 25 | 20.0% [4.8, 37.5] |
| Review, submitted and later-round patches | 46 | 46 | 40 | 18 of 21 | 85.7% [68.4, 100.0] | 3 of 25 | 12.0% [0.0, 26.1] |

The last row is the count the December page published: 18 of 21. The earlier check's false-reject
rates, 12.0% to 20.0%, are at or above the current check's 10.6%, which is the direction #141
aimed at; the samples differ and the intervals overlap. Its false-accept rates, 71.7% to 85.7%,
overlap the current check's too.

## Best of 3: was there a better candidate?

All 141 candidates on the 47 tasks now have a hidden grade. The submitted candidate resolved 25
tasks. Some candidate resolved 31. On 6 tasks the team submitted an unresolved candidate while
another one resolved the task: that is the most a perfect judge could have added. The benchmark's
own report gives the same three numbers.

## How this is read

- **Passing the existing suite says a patch broke nothing the suite covers.** In this sample it
  said almost nothing about whether the issue was fixed.
- **The published 18 of 21 was not an artifact of selection or of the old rule.** The current
  check on patches it never shaped gives 84.1%, and the interval contains the published rate.
- **A stricter regression check would not have helped.** Every false accept is either a target
  test or a regression test that the visible run did not show failing. A grader that catches them
  needs tests of the new behavior.
- **The two graders are still not ranked.** The October LLM reviewer has one verdict per task and
  got no more here.

## Runs and cost

| Step | What ran | Sandbox runs | Elapsed, summed |
|---|---|---|---|
| A | Hidden grades for stored candidates and round patches | 93 | 12.3 h |
| B | Current check on October's submissions | 139 | 16.6 h |
| C | Current check on December's solo patches | 47 | 5.6 h |

That is 34.5 hours of elapsed sandbox time, about $23 at the $0.668 per sandbox-hour the reports
use, against the protocol's estimate of $19. A check also runs the base commit twice for the first
patch of each task, which the elapsed times may not count in full, and the client machine
restarted once mid-run and lost the checks in flight. So the bill is above $23; it was not read.
The median check took 5.4 minutes.

## Limits

- One model and harness (Claude Haiku 5.5 in Claude Code), one benchmark, one rollout per pair,
  49 tasks.
- Hidden tests are the reference, not ground truth. Some approved, unresolved patches may be
  correct, and the regression rows above show hidden tests that fail for reasons the visible run
  does not share.
- October's patches were checked against suites built weeks later. None failed to run.
- The exploratory analyses were chosen after the results were seen.

## Reproduce

```bash
uv run --locked python -B submissions/iclr2027-rle/grader_audit.py          # every table above
uv run --locked python -B submissions/iclr2027-rle/grader_audit.py --json   # the same numbers
python -m agent.bench report runs/grader-audit/2026-12-haiku-check \
    --baseline solo:worker=claude@claude-haiku-5-5                          # the report's oracle pass@3
```

The script reads `results/2026-10-haiku-pilot/` and `results/2026-12-haiku-check/`, which now hold
`replay-checks.jsonl.gz` and `candidates.jsonl.gz` beside the results they extend. The `report`
command needs the run directory laid out as in the protocol. The
[workshop draft](https://github.com/BichengWang/multi-agents/tree/main/submissions/iclr2027-rle)
takes its numbers from the same script.
