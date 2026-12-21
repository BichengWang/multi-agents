"""Grader audit: recompute every number of the audit from the committed records.

From the repository root:
    uv run --locked python -B submissions/iclr2027-rle/grader_audit.py          # tables, as Markdown
    uv run --locked python -B submissions/iclr2027-rle/grader_audit.py --json   # the same numbers
    uv run --locked python -B submissions/iclr2027-rle/grader_audit.py --tex    # the paper's numbers.tex
    uv run --locked python -B submissions/iclr2027-rle/grader_audit.py --check submissions/iclr2027-rle/numbers.tex

Follows docs/grader-audit-protocol.md, including its correction of 2026-12-19: the primary sample
is the patches judged by the current visible check (the replays, S1 and S2); the verdicts stored in
the December records were made by the check as it was before #141 and are reported separately.

It reads results.jsonl(.gz), replay-checks.jsonl(.gz) and candidates.jsonl(.gz) of the two runs. The
selection of submissions, the patch hash, the stored-patch labels and the failure classes are the
benchmark's own functions, so this needs the repository's environment, not only the standard library.
"""

from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from agent.bench.candidates import patch_sha256  # noqa: E402
from agent.bench.check import stored_runs  # noqa: E402
from agent.bench.replay import replay_submissions  # noqa: E402
from agent.bench.report import failure_class  # noqa: E402
from agent.bench.run import extra_patches, load_records  # noqa: E402

OCTOBER, DECEMBER = ROOT / "results/2026-10-haiku-pilot", ROOT / "results/2026-12-haiku-check"
SOLO = "solo:worker=claude@claude-haiku-5-5"
RESAMPLES, SEED = 10_000, 7
RULES = ("resolved", "resolved and applied cleanly")


def load(folder: Path, name: str) -> list[dict[str, Any]]:
    plain = folder / name
    return load_records(plain if plain.exists() else plain.with_suffix(".jsonl.gz"))


def clean(record: dict[str, Any]) -> bool:
    """The rule first published: resolved, and the patch applied without a rejected hunk."""
    return bool(record["resolved"]) and (record.get("eval") or {}).get("patch_applied") is True


def regressions(record: dict[str, Any]) -> list[str]:
    """The tests that passed before the patch and fail with it, by the hidden grading."""
    return list((((record.get("eval") or {}).get("report") or {}).get("PASS_TO_PASS") or {}).get("failure") or [])


def where_seen(row: dict[str, Any], test: str) -> str:
    """Where a hidden regression test that failed stood in the visible check of the same patch."""
    if not row.get("tests"):
        return "visible results not stored"
    patched, base_runs = stored_runs(row["tests"])
    if test not in patched:
        return "not in the visible run"
    if patched[test] != "pass":
        return "did not pass in the visible run"
    stable = all(run.get(test) == "pass" for run in base_runs)
    return "passed in the visible run" if stable else "passed in the visible run, unstable at the base commit"


def replay_units(folder: Path, teams: tuple[str, ...] = ()) -> tuple[list[dict[str, Any]], Counter]:
    """One unit per distinct patch of a task that the current check judged, with its hidden grade."""
    records = load(folder, "results.jsonl")
    submissions = replay_submissions(records, teams=teams)
    rows = {(r["task_id"], r["patch_sha256"]): r for r in load(folder, "replay-checks.jsonl")}  # the latest row wins
    units, left_out = [], Counter()
    latest = {(r["task_id"], r["team"]): r for r in records
              if isinstance(r.get("resolved"), bool) and not r.get("error") and (not teams or r["team"] in teams)}
    for record in latest.values():  # replay_submissions drops these; the protocol asks for them to be listed
        if record.get("patch_redacted"):
            left_out["submission changed by the credential scrub"] += 1
        elif not (record.get("patch") or "").strip():
            left_out["empty submission"] += 1
    for (task, digest), records in sorted(submissions.items()):
        row = rows.get((task, digest))
        if row is None:
            left_out["not replayed"] += 1
        elif row["status"] not in ("passed", "failed"):
            left_out[f"check {row['status']}"] += 1
        elif len({bool(r["resolved"]) for r in records}) > 1:
            left_out["hidden grades of the same patch disagree"] += 1
        else:
            units.append({
                "task": task, "approved": row["status"] == "passed", "resolved": bool(records[0]["resolved"]),
                "resolved and applied cleanly": all(clean(r) for r in records), "failure": failure_class(records[0]),
                "regressions": regressions(records[0]), "check_seconds": row.get("duration_s"),
                "regressions_seen": [where_seen(row, test) for test in regressions(records[0])],
            })
    return units, left_out


def december_units(folder: Path) -> tuple[dict[str, list[dict[str, Any]]], Counter, dict[str, int]]:
    """Units judged by the check as it was in December: S3 candidates, S4 first rounds, S5 the rest."""
    latest: dict[tuple[str, str], dict[str, Any]] = {}
    for record in load(folder, "results.jsonl"):
        if isinstance(record.get("resolved"), bool) and not record.get("error"):
            latest[record["task_id"], record["team"]] = record
    grades = {(r["task_id"], r["team"], r["patch_sha256"]): r for r in load(folder, "candidates.jsonl") if r.get("error") is None}
    sources: dict[str, list[dict[str, Any]]] = {"S3 best-of-3 candidates": [], "S4 review, first round": [], "S5 review, submitted and later rounds": []}
    left_out: Counter = Counter()
    oracle = {"tasks": 0, "pick resolved": 0, "some candidate resolved": 0, "pick missed a resolving candidate": 0}

    def graded(record: dict[str, Any], patch: str) -> Optional[dict[str, Any]]:
        """The hidden grade of a stored patch: the record's own if it was submitted, else the regrade."""
        digest = patch_sha256(patch)
        if digest == patch_sha256(record.get("patch") or ""):
            return record
        return grades.get((record["task_id"], record["team"], digest))

    def unit(record: dict[str, Any], patch: str, approved: Optional[bool]) -> Optional[dict[str, Any]]:
        if not patch.strip():
            left_out["empty patch"] += 1
        elif approved is None:
            left_out["no verdict stored"] += 1
        elif (grade := graded(record, patch)) is None:
            left_out["no hidden grade"] += 1
        else:
            return {"task": record["task_id"], "approved": approved, "resolved": bool(grade["resolved"]),
                    "resolved and applied cleanly": clean(grade), "failure": failure_class(grade), "regressions": regressions(grade)}
        return None

    for (task, team), record in sorted(latest.items()):
        seen: set[str] = set()
        entries = extra_patches(record.get("meta"))
        if team.startswith("best:"):
            outcomes = []
            for label, entry in entries:
                if not label.startswith("candidate-") or (digest := patch_sha256(entry["patch"])) in seen:
                    continue
                seen.add(digest)
                made = unit(record, entry["patch"], (entry.get("check") or {}).get("passed"))
                if made:
                    sources["S3 best-of-3 candidates"].append(made)
            for label, entry in entries:  # oracle: every candidate, copies included, needs a hidden grade
                if label.startswith("candidate-"):
                    grade = graded(record, entry["patch"]) if entry["patch"].strip() else None
                    outcomes.append(None if grade is None else bool(grade["resolved"]))
            if outcomes and None not in outcomes:
                oracle["tasks"] += 1
                oracle["pick resolved"] += bool(record["resolved"])
                oracle["some candidate resolved"] += any(outcomes)
                oracle["pick missed a resolving candidate"] += any(outcomes) and not record["resolved"]
        elif team.startswith("review:"):
            for label, entry in entries:
                if not label.startswith("round-") or not entry.get("reviewed"):
                    continue
                digest = patch_sha256(entry["patch"])
                first = label == "round-1"
                if digest in seen and not first:
                    continue
                made = unit(record, entry["patch"], entry.get("passed"))
                if made and first:
                    sources["S4 review, first round"].append(made)
                if made and digest not in seen:
                    submitted = digest == patch_sha256(record.get("patch") or "")
                    if submitted or not first:
                        sources["S5 review, submitted and later rounds"].append(made)
                seen.add(digest)
    return sources, left_out, oracle


def rates(units: list[dict[str, Any]], rule: str) -> dict[str, Any]:
    """Counts and the three rates under one grading rule, with 95% task-bootstrap intervals."""
    def counts(sample: list[dict[str, Any]]) -> tuple[int, int, int, int]:
        approved_wrong = sum(u["approved"] and not u[rule] for u in sample)
        rejected_wrong = sum(not u["approved"] and not u[rule] for u in sample)
        approved_right = sum(u["approved"] and u[rule] for u in sample)
        rejected_right = sum(not u["approved"] and u[rule] for u in sample)
        return approved_wrong, rejected_wrong, approved_right, rejected_right

    def three(c: tuple[int, int, int, int]) -> tuple[Optional[float], Optional[float], Optional[float]]:
        aw, rw, ar, rr = c
        return (aw / (aw + rw) if aw + rw else None, rr / (ar + rr) if ar + rr else None, ar / (ar + aw) if ar + aw else None)

    by_task: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for u in units:
        by_task[u["task"]].append(u)
    tasks = sorted(by_task)
    generator = random.Random(SEED)
    draws: list[list[float]] = [[], [], []]
    for _ in range(RESAMPLES if tasks else 0):
        sample = [u for task in generator.choices(tasks, k=len(tasks)) for u in by_task[task]]
        for store, value in zip(draws, three(counts(sample))):
            if value is not None:
                store.append(value)

    def interval(values: list[float]) -> Optional[list[float]]:
        ordered = sorted(values)
        return [ordered[int(0.025 * (len(ordered) - 1))], ordered[int(0.975 * (len(ordered) - 1))]] if ordered else None

    aw, rw, ar, rr = counts(units)
    point = three((aw, rw, ar, rr))
    names = ("false_accept", "false_reject", "precision")
    return {
        "units": len(units), "tasks": len(tasks), "approved": aw + ar, "unresolved": aw + rw, "resolved": ar + rr,
        "approved_unresolved": aw, "rejected_unresolved": rw, "approved_resolved": ar, "rejected_resolved": rr,
        **{name: {"rate": value, "interval": interval(store)} for name, value, store in zip(names, point, draws)},
    }


def exploratory(primary: list[dict[str, Any]]) -> dict[str, Any]:
    """Two analyses the protocol does not list. Both use only the primary sample."""
    def gap(sample: list[dict[str, Any]]) -> Optional[float]:
        approved = [u["resolved"] for u in sample if u["approved"]]
        rejected = [u["resolved"] for u in sample if not u["approved"]]
        return sum(approved) / len(approved) - sum(rejected) / len(rejected) if approved and rejected else None

    by_task: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for u in primary:
        by_task[u["task"]].append(u)
    tasks = sorted(by_task)
    generator = random.Random(SEED)
    draws = sorted(g for g in (gap([u for task in generator.choices(tasks, k=len(tasks)) for u in by_task[task]]) for _ in range(RESAMPLES if tasks else 0))
                   if g is not None)
    rejected = [u for u in primary if not u["approved"]]
    seen = Counter(place for u in primary if u["approved"] and not u["resolved"] for place in u["regressions_seen"])
    return {
        "rejected": len(rejected), "rejected_resolved": sum(u["resolved"] for u in rejected),
        "tasks_with_a_rejection": len({u["task"] for u in rejected}),
        "tasks_with_both_verdicts": sum(len({u["approved"] for u in units}) > 1 for units in by_task.values()),
        "resolved_share_approved_minus_rejected": {
            "rate": gap(primary), "interval": [draws[int(0.025 * (len(draws) - 1))], draws[int(0.975 * (len(draws) - 1))]] if draws else None},
        "approved_regression_tests": dict(seen.most_common()),
    }


def audit(october: Path, december: Path) -> dict[str, Any]:
    s1, out1 = replay_units(october)
    s2, out2 = replay_units(december, teams=(SOLO,))
    primary = s1 + s2
    old, out_old, oracle = december_units(december)
    false_accepts = [u for u in primary if u["approved"] and not u["resolved"]]
    seconds = [u["check_seconds"] for u in primary if u["check_seconds"] is not None]
    return {
        "primary": {rule: rates(primary, rule) for rule in RULES},
        "primary_repositories": len({u["task"].rsplit("-", 1)[0] for u in primary}),
        "check_time": {"median_minutes": statistics.median(seconds) / 60 if seconds else None, "total_hours": sum(seconds) / 3600},
        "by_source": {
            "S1 October submissions": {rule: rates(s1, rule) for rule in RULES},
            "S2 December solo": {rule: rates(s2, rule) for rule in RULES},
        },
        "left_out": {"S1 October submissions": dict(out1), "S2 December solo": dict(out2)},
        "false_accept_classes": dict(Counter(u["failure"] for u in false_accepts).most_common()),
        "approved_regressions": sorted([u["task"], u["regressions"]] for u in false_accepts if u["regressions"]),
        "december_check": {name: {rule: rates(units, rule) for rule in RULES} for name, units in old.items()},
        "december_check_left_out": dict(out_old),
        "oracle": oracle,
        "exploratory": exploratory(primary),
    }


def pct(entry: dict[str, Any]) -> str:
    if entry["rate"] is None:
        return "n/a"
    low, high = entry["interval"]
    return f"{100 * entry['rate']:.1f}% [{100 * low:.1f}, {100 * high:.1f}]"


def row(name: str, block: dict[str, Any]) -> str:
    return (f"| {name} | {block['units']} | {block['tasks']} | {block['approved']} | {block['approved_unresolved']} of {block['unresolved']} | "
            f"{pct(block['false_accept'])} | {block['rejected_resolved']} of {block['resolved']} | {pct(block['false_reject'])} | {pct(block['precision'])} |")


def markdown(result: dict[str, Any]) -> str:
    head = ["| Sample | Patches | Tasks | Approved | Approved, of unresolved | False-accept rate | Rejected, of resolved | False-reject rate | Precision |",
            "|---|---|---|---|---|---|---|---|---|"]
    lines = ["## Current check (primary sample)", ""]
    for rule in RULES:
        lines += [f"Hidden-test outcome: {rule}.", "", *head, row("S1 and S2", result["primary"][rule]),
                  *(row(name, block[rule]) for name, block in result["by_source"].items()), ""]
    lines += ["Left out of every rate: " + "; ".join(f"{source}: {counts or 'none'}" for source, counts in result["left_out"].items()) + ".", "",
              "## What the hidden tests found on each false accept (primary sample)", "", "| Failure class | Patches |", "|---|---|",
              *(f"| {name} | {count} |" for name, count in result["false_accept_classes"].items()), "",
              "Approved patches that broke a test which passed before them, by task:", "",
              *(f"- `{task}`: {len(tests)} test(s), first `{tests[0]}`" for task, tests in result["approved_regressions"]),
              *([] if result["approved_regressions"] else ["- none"]), "",
              "## December check (the check before #141), not pooled with the primary sample", ""]
    for rule in RULES:
        lines += [f"Hidden-test outcome: {rule}.", "", *head, *(row(name, block[rule]) for name, block in result["december_check"].items()), ""]
    oracle = result["oracle"]
    lines += [f"Left out: {result['december_check_left_out'] or 'none'}.", "", "## Best of 3: the pick against its candidates", "",
              f"On {oracle['tasks']} tasks where every candidate has a hidden grade, the pick resolved {oracle['pick resolved']}, "
              f"some candidate resolved {oracle['some candidate resolved']}, and the pick missed a resolving candidate on "
              f"{oracle['pick missed a resolving candidate']}."]
    extra = result["exploratory"]
    gap = extra["resolved_share_approved_minus_rejected"]
    points = "n/a" if gap["rate"] is None else f"{100 * gap['rate']:+.1f} [{100 * gap['interval'][0]:+.1f}, {100 * gap['interval'][1]:+.1f}]"
    lines += ["", "## Exploratory (not in the protocol), primary sample", "",
              f"The check rejected {extra['rejected']} patches, and {extra['rejected_resolved']} of them are resolved. The resolved share among approved "
              f"patches minus the share among rejected ones is {points} points. The rejections fall on {extra['tasks_with_a_rejection']} tasks, and on "
              f"{extra['tasks_with_both_verdicts']} tasks the check approved some patches and rejected others.", "",
              "Where each hidden regression test that failed on an approved patch stood in the visible check of that patch:", "",
              "| In the visible check | Tests |", "|---|---|", *(f"| {place} | {count} |" for place, count in extra["approved_regression_tests"].items())]
    return "\n".join(lines) + "\n"


BLOCKS = {  # macro prefix -> where the block sits in the result
    "Prim": ("primary",), "SOne": ("by_source", "S1 October submissions"), "STwo": ("by_source", "S2 December solo"),
    "SThree": ("december_check", "S3 best-of-3 candidates"), "SFour": ("december_check", "S4 review, first round"),
    "SFive": ("december_check", "S5 review, submitted and later rounds"),
}
COUNTS = {"units": "Units", "tasks": "Tasks", "approved": "Approved", "unresolved": "Unresolved", "resolved": "Resolved",
          "approved_unresolved": "ApprovedUnresolved", "rejected_unresolved": "RejectedUnresolved",
          "approved_resolved": "ApprovedResolved", "rejected_resolved": "RejectedResolved"}
RATES = {"false_accept": "FalseAccept", "false_reject": "FalseReject", "precision": "Precision"}
CLASSES = {"no F2P result": "NoTarget", "F2P ran, not all pass": "TargetFails", "P2P regression": "Regression"}


def macros(result: dict[str, Any]) -> str:
    """Every number the paper quotes, as TeX macros. Rates are percentages; the clean-apply rule adds `Clean`."""
    lines = ["% Written by grader_audit.py --tex from the committed records. Do not edit: rerun it."]

    def define(name: str, value: object) -> None:
        lines.append(f"\\newcommand{{\\{name}}}{{{value}}}")

    for prefix, path in BLOCKS.items():
        block: Any = result
        for key in path:
            block = block[key]
        for rule, suffix in zip(RULES, ("", "Clean")):
            for key, label in COUNTS.items():
                define(f"{prefix}{suffix}{label}", block[rule][key])
            for key, label in RATES.items():
                entry = block[rule][key]
                define(f"{prefix}{suffix}{label}", "n/a" if entry["rate"] is None else f"{100 * entry['rate']:.1f}")
                define(f"{prefix}{suffix}{label}CI", "n/a" if entry["rate"] is None else f"{100 * entry['interval'][0]:.1f}, {100 * entry['interval'][1]:.1f}")
    classes = result["false_accept_classes"]
    for name, label in CLASSES.items():
        define(f"FalseAccept{label}", classes.get(name, 0))
    define("FalseAcceptOther", sum(count for name, count in classes.items() if name not in CLASSES))
    primary = result["primary"][RULES[0]]
    define("PrimRepos", result["primary_repositories"])
    define("PrimResolvedShare", f"{100 * primary['resolved'] / primary['units']:.1f}" if primary["units"] else "n/a")
    median = result["check_time"]["median_minutes"]
    define("CheckMedianMinutes", "n/a" if median is None else f"{median:.1f}")
    define("CheckTotalHours", f"{result['check_time']['total_hours']:.1f}")
    extra = result["exploratory"]
    gap = extra["resolved_share_approved_minus_rejected"]
    define("PrimRejected", extra["rejected"])
    define("RejectionTasks", extra["tasks_with_a_rejection"])
    define("SplitTasks", extra["tasks_with_both_verdicts"])
    define("PrimRejectedShare", f"{100 * extra['rejected_resolved'] / extra['rejected']:.1f}" if extra["rejected"] else "n/a")
    define("ApprovalGap", "n/a" if gap["rate"] is None else f"{100 * gap['rate']:+.1f}")
    define("ApprovalGapCI", "n/a" if gap["rate"] is None else f"{100 * gap['interval'][0]:+.1f}, {100 * gap['interval'][1]:+.1f}")
    seen = extra["approved_regression_tests"]
    define("RegressionTests", sum(seen.values()))
    define("RegressionTestsAbsent", seen.get("not in the visible run", 0))
    define("RegressionTestsPassed", seen.get("passed in the visible run", 0))
    define("RegressionTestsUnstable", seen.get("passed in the visible run, unstable at the base commit", 0))
    define("RegressionTestsFailed", seen.get("did not pass in the visible run", 0))
    define("SOneLeftOut", sum(result["left_out"]["S1 October submissions"].values()))
    define("STwoLeftOut", sum(result["left_out"]["S2 December solo"].values()))
    define("DecemberLeftOut", sum(result["december_check_left_out"].values()))
    oracle = result["oracle"]
    for key, label in (("tasks", "OracleTasks"), ("pick resolved", "OraclePickResolved"), ("some candidate resolved", "OracleSomeResolved"),
                       ("pick missed a resolving candidate", "OracleMissed")):
        define(label, oracle[key])
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--october", type=Path, default=OCTOBER)
    parser.add_argument("--december", type=Path, default=DECEMBER)
    parser.add_argument("--json", action="store_true", help="print the numbers as JSON")
    parser.add_argument("--tex", action="store_true", help="print the numbers as TeX macros, the paper's numbers.tex")
    parser.add_argument("--check", type=Path, metavar="NUMBERS_TEX", help="exit 1 unless this file holds exactly what --tex prints")
    args = parser.parse_args()
    result = audit(args.october, args.december)
    if args.check:
        if args.check.read_text(encoding="utf-8") != macros(result):
            print(f"{args.check} does not match the records; rewrite it with --tex", file=sys.stderr)
            return 1
        print(f"{args.check} matches the records")
        return 0
    print(json.dumps(result, indent=1) if args.json else macros(result) if args.tex else markdown(result), end="" if args.tex else "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
