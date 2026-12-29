# ICLR 2027 workshop manuscript

[Anonymous PDF](paper.pdf), four pages plus references · [Editable manuscript](paper.tex)

The paper reanalyzes the October pilot. The [long version](../../docs/paper/index.md) documents the full analysis and data provenance. The PDF is the reviewer-facing file. Its two figures (the workflow and grader diagram, and the patch-order replay with the outcome transitions) are drawn in TikZ inside `paper.tex`, with counts copied from `paired_reanalysis.py` and `docs/paper/numbers.json`.

## Build

Run `tectonic paper.tex` in this directory. The conference style and bibliography style come from the [official ICLR 2027 template](https://media.iclr.cc/Conferences/ICLR2027/iclr-2027-style-files.zip). The manuscript uses anonymous review formatting and labels itself as a workshop draft. To recompute the pilot statistics from the stored records, run `python3 -B docs/paper/analysis.py --check` at the repository root.

Run `python3 -B submissions/iclr2027/paired_reanalysis.py` from the repository root for issue-level grading transitions and bounds on the effect of returning a later patch. The [research notes](research.md) include the source comparisons and the historical record check.

Run `python3 -B submissions/iclr2027/review_followup.py` for the questions raised in review: what a blocking gate or the visible test suite would have stopped, what review costs per issue over solo, where each differing issue diverged, how uncertain the shift between the two grading rules is, and whether the December rerun shows the same shift. These analyses are exploratory.

To replay the conflicts on the rejected file paths, run the following command from the repository root. It reads the pinned dataset and retrieves base file contents by commit from GitHub. The replay applies patches in temporary directories.

```sh
uv run --no-project --with pyarrow --with huggingface-hub python submissions/iclr2027/replay_patch_order.py
```

## Venue status on December 24, 2026

The planned venue, the proposed **A³ (Auditing AI Agents)** workshop, is not at ICLR 2027: it is not among the 24 ICLR 2027 workshops on [OpenReview](https://openreview.net/group?id=ICLR.cc/2027/Workshop). This draft is kept as it stood on December 2 and is no longer updated here. The grader audit that reuses the pilot's patches is in [`../iclr2027-rle/`](../iclr2027-rle/README.md).
