# Grader audit: protocol

Fixed 2026-12-19, before any run below. Nothing in it has been run. It spends sandbox time and no
model calls, and it starts only after sign-off, like the paid steps in the [roadmap](ROADMAP.md).

A team of coding agents stops when its grader says the patch is done. In the
[October pilot](pilot-2026-10.md) the grader was an LLM reviewer; in the
[December check](check-2026-12.md) it was the task's visible test suite. Both approved most of the
patches that the hidden tests reject. Those counts cover one patch per task: the one the team
submitted. The stored records hold several times as many patches. This audit gets a verdict from
the visible check and a hidden-test grade for each of them.

## Correction, 2026-12-19

Made after the runs below had started and before any result was computed. The text under it is
left as it was fixed.

**What the protocol got wrong.** It treats every verdict of the visible check as one grader's.
They come from two versions of it. The check was changed on 2026-12-16 (#141), ten days after the
December run: it used to fail a patch whenever a test that passed at the base commit no longer
appeared under the same name, and many suites put run-specific values in test names. Steps B and C
replay the check as it is now. The verdicts stored in the December records, which sources S3, S4
and S5 use, were made by the check as it was then.

**How much that matters.** Of the 35 rejections stored in the December records, 33 failed only
because tests that passed at the base commit no longer appeared (0 newly failing, 0 new tests
failing). #141 reports that 15 of those 33 lost nothing but such names. So most of December's
rejections are not judgments about the patch, and the two December rows of the table under
"Known before this protocol" describe the earlier check.

**What changes.**

- The primary sample is S1 and S2 only: 186 units on 49 tasks, all judged by the current check and
  all written before any verdict from it. Q1's headline and Q2 use this sample.
- S3, S4 and S5 are reported beside it under the name "December check", never pooled with S1 and
  S2, and not used for the headline.
- Q3 is unchanged. It needs hidden grades only.
- The figure of 368 units below is superseded.

**Not done.** Replaying the current check on December's stored candidates and first-round patches
would put every source under one check. That is about 190 more sandbox runs. It has not been run
and waits for sign-off.

## Questions

- **Q1.** How often does the visible check approve a patch that the hidden tests reject (a false
  accept), and reject one that they accept (a false reject)?
- **Q2.** When it approves a wrong patch, what did the hidden tests find: a target test that still
  fails, or a test that passed before the patch and no longer does?
- **Q3.** On how many tasks did one of the three candidates resolve the task when the picked one
  did not?

## Known before this protocol

One patch per task, the one the team submitted:

| Grader | Patches judged | Approved | Approved, unresolved | Unresolved: rejected | Resolved: rejected |
|---|---|---|---|---|---|
| LLM reviewer, October, review's patch | 48 | 47 | 19 | 0 of 19 | 1 of 29 |
| Visible check, December, review's patch | 46 | 40 | 18 | 3 of 21 | 3 of 25 |
| Visible check, December, best of 3's pick | 47 | 38 | 16 | 6 of 22 | 3 of 25 |

The first two rows follow from the results pages. The third was counted from the same December
records for this protocol. Also known: the check gave all three candidates the same
verdict on 46 of 47 tasks, and the one archived replay (BTrace #897, in the roadmap) passed the
check while the hidden tests rejected the patch.

Two things limit these counts. They rest on 46 to 48 patches. And in December the check chose the
patches it is scored on: the review loop stops when the check approves, and best of 3 submits a
candidate the check passed. So they describe what the teams shipped, not how the check treats a
patch as an agent first writes it.

## Data and runs

Every patch a team produced in December is stored with the check's verdict on it. October's
records hold the submitted patches and their hidden grades; the check did not exist yet.

| Step | Command | Sandbox runs | What it adds |
|---|---|---|---|
| A | `grade-candidates` on the December run | 93 | Hidden grades for the 89 candidates and 4 review-round patches that were stored but never submitted |
| B | `replay-checks` on the October run | 139 | The check's verdict on October's 144 submissions (139 distinct), written without it |
| C | `replay-checks` on December's solo patches | 47 | The check's verdict on patches no grader saw |

```bash
for run in 2026-10-haiku-pilot 2026-12-haiku-check; do
  mkdir -p runs/grader-audit/$run
  cp results/$run/meta.json runs/grader-audit/$run/
  gunzip -c results/$run/results.jsonl.gz > runs/grader-audit/$run/results.jsonl
done

python -m agent.bench grade-candidates runs/grader-audit/2026-12-haiku-check --concurrency 8
python -m agent.bench replay-checks runs/grader-audit/2026-10-haiku-pilot --concurrency 8
python -m agent.bench replay-checks runs/grader-audit/2026-12-haiku-check \
    --team solo:worker=claude@claude-haiku-5-5 --concurrency 8
python -m agent.bench report runs/grader-audit/2026-12-haiku-check \
    --baseline solo:worker=claude@claude-haiku-5-5
```

Both commands are described in [the benchmark guide](../agent/bench/README.md). They read the
stored records, run in grading sandboxes only and call no model. About 280 sandbox runs: at the
two runs' mean grading time of six minutes that is about 28 sandbox-hours, about $19 at the
$0.668 per sandbox-hour the reports use.

## Measures

A **unit** is one distinct patch on one task from one source, with a verdict from the check and a
hidden grade. Identical patches on a task count once within a source.

| Source | Units | Written before any verdict from the check? |
|---|---|---|
| S1 October submissions, all three teams | 139 | Yes |
| S2 December solo | 47 | Yes |
| S3 December best-of-3 candidates | 136 | Yes |
| S4 December review, first-round patches | 46 | Yes |
| S5 December review, submitted and later-round patches | 46 and 4 | No |

S1 and S2 get their verdicts from steps B and C. S3 to S5 have the verdict from the run, and step A
supplies the hidden grades the run did not make.

- **Primary sample:** S1 to S4, 368 units on 49 tasks in 24 repositories. S5 overlaps S4 where the
  first patch was submitted; it is reported beside the primary sample, as published, and is not
  pooled with it.
- **Q1.** False-accept rate: approved among unresolved (one minus the report's specificity).
  False-reject rate: rejected among resolved. Precision: resolved among approved. Each is given for
  the primary sample and for each source.
- **Intervals.** 95% percentile bootstrap over tasks, 10,000 resamples, seed 7. All units of a task
  stay together. The audit adds patches, not tasks, so the interval is the honest size of the
  evidence.
- **Two grading rules.** *Resolved* under the current rule is primary. *Resolved and applied
  cleanly*, the rule first published, is given beside it, because the pilot's result changes with
  that rule.
- **Validity.** A patch counts under the gold validation of the run that graded it: 48 tasks in
  October, 47 in December.
- **Not counted in any rate, and listed:** check timeouts and infrastructure errors, empty patches,
  and patches the credential scrub changed.
- **Q2.** Each false accept gets the failure class the report already assigns from the grading
  record: *No F2P result*, *F2P ran, not all pass*, *P2P regression* or *Other*. No log is read and
  nothing is labelled by hand.
- **Q3.** The report's oracle pass@3 beside the pick, on the tasks where all three candidates have
  a hidden grade.

## How the results will be read

- The headline is the primary false-accept rate and its interval, whatever it is. No test decides
  it.
- **The two graders are not ranked.** The LLM reviewer has one verdict per task and gets no more
  here, since more would need model calls. Rejecting 0 of 19 against 3 of 21 unresolved patches
  has a Fisher exact p of 0.23.
- If the primary rate and the published 18 of 21 differ by more than the interval, the published
  count reflected the selection described above, and the write-up says so.
- **Q2 decides what kind of fix could help.** The first two classes are target tests: they fail at
  the base commit or exist only in the hidden test patch, and the check's rule does not ask them
  to pass. Rerunning the existing suite under that rule cannot catch those; a grader would need
  tests of the new behavior. A *P2P regression* is a test that passed before the patch. Each one
  the check approved is listed by task and test, as a miss the check could in principle have seen.
- **Q3 bounds what a better judge could add.** If no passed-over candidate resolves its task, best
  of 3 had nothing to choose between.

Anything not listed here is labelled exploratory in the write-up.

## Limits

- One model and harness (Claude Haiku 5.5 in Claude Code), one benchmark, one rollout per pair.
- Hidden tests are the reference, not ground truth. The pilot found that the grading rule and
  task validity each move the result; both are carried through as stated above.
- Patches for one task from one model resemble each other. The task bootstrap accounts for that;
  the unit count does not.
- Step B runs October's patches against suites built weeks later. Replay verifies the checkout
  against the task's base commit, and a suite that no longer runs shows up as an infrastructure
  error or a timeout.

## Outputs

`candidates.jsonl` and `replay-checks.jsonl` beside the results they extend, a results page like
the pilot's, and a standard-library script that recomputes every number from the committed files.
The write-up is planned as a short paper for the
[RLE workshop](https://rle-workshop.github.io/) at ICLR 2027, which asks for graders' false-accept
and false-reject rates against an independent check (deadline January 24, 2027).
