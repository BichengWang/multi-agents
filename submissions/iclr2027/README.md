# ICLR 2027 workshop manuscript

[Anonymous PDF](paper.pdf), four pages plus references · [Editable manuscript](paper.tex)

The paper reanalyzes the October pilot. The [long version](../../docs/paper/index.md) documents the full analysis and data provenance. The PDF is the reviewer-facing file. Its two figures (the workflow and grader diagram, and the patch-order replay with the outcome transitions) are drawn in TikZ inside `paper.tex`, with counts copied from `paired_reanalysis.py` and `docs/paper/numbers.json`.

## Build

Run `tectonic paper.tex` in this directory. The conference style and bibliography style come from the [official ICLR 2027 template](https://media.iclr.cc/Conferences/ICLR2027/iclr-2027-style-files.zip). The manuscript uses anonymous review formatting and labels itself as a workshop draft. To recompute the pilot statistics from the stored records, run `python3 -B docs/paper/analysis.py --check` at the repository root.

Run `python3 -B submissions/iclr2027/paired_reanalysis.py` from the repository root for issue-level grading transitions and bounds on the effect of returning a later patch. The [research notes](research.md) include the source comparisons and the historical record check.

To replay the conflicts on the rejected file paths, run the following command from the repository root. It reads the pinned dataset and retrieves base file contents by commit from GitHub. The replay applies patches in temporary directories.

```sh
uv run --no-project --with pyarrow --with huggingface-hub python submissions/iclr2027/replay_patch_order.py
```

## Venue status on December 2, 2026

The first choice is the proposed **A³ (Auditing AI Agents)** short-paper track. The organizers invite benchmark reanalyses and negative results, and their program asks what evidence supports a coding agent's claimed repair. Its contribution portal, deadline and final formatting instructions are pending workshop acceptance. [Organizers' proposal and planned tracks](https://auditcommons.org/workshops/a3-iclr-2027/)

ICLR schedules workshop proposal decisions for **December 7, 2026**. Its suggested contribution deadline is **February 1, 2027**. After acceptance, confirm the workshop's author instructions and page limit, apply its template and use its paper submission link. Submission is pending. [ICLR workshop guidance](https://iclr.cc/Conferences/2027/WorkshopGuidelines)
