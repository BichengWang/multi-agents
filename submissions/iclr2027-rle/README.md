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

## Venue, as read on 2026-12-19

[RLE](https://rle-workshop.github.io/) at ICLR 2027 asks for "false-accept and false-reject rates of graders, measured against an independent check".

- **Deadline:** January 24, 2027, 23:59 AoE. OpenReview was not open yet.
- **Format:** short track 4 pages, tiny track 2, excluding references and appendices; ICLR 2027 template; double-blind; non-archival.
- **Limits:** at most two submissions per author. Work under review elsewhere is accepted.
- **Authorship:** papers must be primarily human-authored, and any AI assistance must be disclosed under the ICLR 2027 policy.

## Left to the authors

- **Rewrite the text.** This draft fixes the analysis, the numbers and the structure. The venue requires the submitted text to be primarily the authors' own, with a disclosure statement in the uploaded PDF.
- **Decide the author list** and tell every co-author of the October pilot before submitting: the audit reuses that run's patches.
- **Choose the track.** The draft fits the 4-page short track. The 2-page tiny track would keep Table 1, the failure classes and the regression lookup.
- **Check anonymity.** The PDF names no author or repository. The results page and this folder are public and are not anonymous.
- **Decide whether to run the remaining replay.** Putting December's stored candidates and first-round patches under the current check takes about 190 more sandbox runs. The draft reports their verdicts from the earlier check separately.
