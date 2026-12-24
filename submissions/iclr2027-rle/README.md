# RLE workshop draft: the grader audit

[Anonymous PDF](paper.pdf), four pages with references · [Editable manuscript](paper.tex) · [Results page](../../docs/grader-audit.md) · [Protocol](../../docs/grader-audit-protocol.md)

The draft reports how often the repository's own test suite, used as a pass or fail check, approves a patch that the benchmark's hidden tests reject. Every number in it comes from `numbers.tex`, which `grader_audit.py` writes from the stored records. The [research notes](research.md) list the sources read and where the audit sits among them.

## Build and check

From the repository root:

```sh
uv run --locked python -B submissions/iclr2027-rle/grader_audit.py --check submissions/iclr2027-rle/numbers.tex
uv run --locked python -B submissions/iclr2027-rle/grader_audit.py --tex > submissions/iclr2027-rle/numbers.tex   # after the records change
cd submissions/iclr2027-rle && tectonic paper.tex
```

`--check` fails unless `numbers.tex` is exactly what the records give, so a table cell or a count in the text cannot drift from the data. Run it after any change and before submitting. The style files are from the [official ICLR 2027 template](https://media.iclr.cc/Conferences/ICLR2027/iclr-2027-style-files.zip). `tests/bench/test_grader_audit.py` checks the script's joins and counts on records planted with known answers.

## Venue, as read on 2026-12-24

[RLE](https://rle-workshop.github.io/) at ICLR 2027 asks for "false-accept and false-reject rates of graders, measured against an independent check".

- **Dates:** submissions open on [OpenReview](https://openreview.net/group?id=ICLR.cc/2027/Workshop/RLE) in early January; the deadline is January 24, 2027, 23:59 AoE, for both tracks. Notification February 18, camera-ready February 21.
- **Format:** short track 4 pages, tiny track 2, excluding references and appendices; ICLR 2027 template; double-blind; non-archival.
- **Limits:** at most two submissions per author. Work under review elsewhere and papers from non-archival workshops are welcome.
- **Authorship:** papers must be primarily human-authored; AI-generated papers are not accepted on the tiny track. AI assistance must be disclosed under the [ICLR 2027 AI policy](https://iclr.cc/Conferences/2027/AIPolicyForAuthors), which requires a section in the paper (outside the page limit) and answers in the submission form.

## ICLR statements in the paper

- **AI use statement** (required). It follows the template's form and says what the assistant did for this draft: it drafted the protocol, wrote the analysis code, interpreted the results, found the question and the related work, and drafted the text. Update it after the rewrite below, and add the template's sentence that the authors reviewed all AI-assisted work only once that is true.
- **Reproducibility statement** (recommended). It points to Section 2, the numbers check and the unit tests, and withholds the repository link for review.
- **Ethics statement** (recommended only when the work raises Code of Ethics questions). None is included: the audit reruns stored patches on public repositories and involves no people.

## Submission form

The form is not open yet. ICLR's workshop forms ask for these; paste them when it opens and check them against the uploaded PDF.

- **Title:** How Often Does a Repository's Own Test Suite Approve a Wrong Patch?
- **TL;DR** (184 characters; the limit is usually 250): A repository's own test suite, used as the pass/fail check of a coding-agent team, approved 69 of 82 patches that hidden tests reject: it says a patch broke nothing, not that it works.
- **Keywords:** graders, coding agents, test suites, false accepts, SWE-bench, evaluation
- **Track:** short paper (4 pages), unless the authors choose the tiny track.
- **Abstract** (1,252 characters; generated from `numbers.tex`, so rerun the substitution if the records change):

  > A team of coding agents needs a signal for when to stop revising a patch and which candidate to submit. The cheapest objective signal is the repository's own test suite: approve a patch when no test that passed before it fails after it. We audit that check as a grader. For 186 patches that one model wrote for 49 recent issues in 24 repositories, none of them written with the check's verdict in view, we compare the verdict with the benchmark's hidden tests. The check approved 69 of the 82 patches that the hidden tests reject, a false-accept rate of 84.1% (95% interval [67.2, 98.6]), and rejected 11 of the 104 that they accept (10.6%, [2.0, 21.2]). An approved patch resolved its issue 57.4% of the time, against 55.9% for a patch picked without the check. In 33 of the 69 false accepts the hidden tests for the new behavior ran and did not all pass, in 27 they produced no result, and in 9 a designated regression test failed. The rule cannot see the first two kinds, since it never asks a test of the new behavior to pass, and none of the 14 failing regression tests was failing in the visible run. Approval by the existing suite says that a patch broke nothing the suite covers; in this sample it said little about whether the issue was fixed.

## Left to the authors

- **Rewrite the text.** This draft fixes the analysis, the numbers and the structure, and an AI assistant wrote all of it. The venue requires the submitted text to be primarily the authors' own; as drafted, the AI use statement could not truthfully describe a primarily human-authored paper. Rewrite it, then update the statement.
- **OpenReview profiles.** Every author needs an active profile before submitting. A new profile without an institutional email can take up to two weeks to be approved, so create any missing one by January 10.
- **Header.** Before uploading, replace the "Workshop manuscript" label and the "Workshop draft" header with the review header the workshop expects.
- **Decide the author list** and tell every co-author of the October pilot before submitting: the audit reuses that run's patches.
- **Choose the track.** The draft fits the 4-page short track. The 2-page tiny track would keep Table 1, the failure classes and the regression lookup.
- **Check anonymity.** The PDF names no author or repository. The results page and this folder are public and are not anonymous.
- **Decide whether to run the remaining replay.** Putting December's stored candidates and first-round patches under the current check takes about 190 more sandbox runs. The draft reports their verdicts from the earlier check separately.
