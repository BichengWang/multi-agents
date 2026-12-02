"""Reconstruct paired grading transitions and bound the effect of returning a later patch.

From the repository root, run:
    python3 -B submissions/iclr2027/paired_reanalysis.py

The pilot analysis selects the last record per issue and arm. Its 'first'
rule requires both eval.patch_applied and eval.report.resolved. Its 'current'
rule uses the recorded resolution, which we check against eval.report.resolved
for every final patch before calling it the test-only rule below.
"""

from collections import Counter, defaultdict
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from docs.paper import analysis  # noqa: E402


def grading_transitions(pilot):
    outcomes = analysis.derive(pilot, analysis.load_labels())["res"]
    clean, tests = outcomes["first"], outcomes["current"]
    tasks = pilot["tasks"]

    upgrades = Counter()
    for task in tasks:
        changed_arms = 0
        for arm in analysis.ARMS:
            report = pilot["final"][arm][task]["eval"]["report"]
            assert tests[arm][task] == report["resolved"], (task, arm)
            assert not clean[arm][task] or tests[arm][task], (task, arm)
            changed_arms += tests[arm][task] - clean[arm][task]
        upgrades[changed_arms] += 1

    print("Arms upgraded on an issue | Issues")
    for count in range(len(analysis.ARMS) + 1):
        print(f"{count} | {upgrades[count]}")

    names = {-1: "loss", 0: "tie", 1: "win"}
    for arm in analysis.TEAMS:
        transitions = defaultdict(list)
        for task in tasks:
            before = clean[arm][task] - clean["solo"][task]
            after = tests[arm][task] - tests["solo"][task]
            transitions[before, after].append(task)

        print(f"\n{analysis.ARM_LABEL[arm]} against solo")
        print("Clean apply / test only | Loss | Tie | Win")
        for before, label in names.items():
            counts = [str(len(transitions[before, after])) for after in names]
            print(" | ".join([label, *counts]))

        print("Changed comparisons")
        for (before, after), issues in sorted(transitions.items()):
            if before != after and issues:
                print(f"{names[before]} -> {names[after]}: {', '.join(issues)}")


def first_patch_bounds(pilot):
    """Bound resolutions gained by the selected patch over the same arm's first patch."""
    print("\nReturned patch versus always returning the first patch (test only)")
    print("Arm | First returned | Later passed | Later failed | Net gain bounds (issues)")
    for arm, field in (("review", "best_round"), ("best", "chosen")):
        first_returned = later_passed = later_failed = 0
        for record in pilot["final"][arm].values():
            if record["meta"][field] == 1:
                first_returned += 1
            elif record["eval"]["report"]["resolved"]:
                later_passed += 1
            else:
                later_failed += 1

        # Where a later patch was returned, assigning all missing first outcomes
        # to pass gives the minimum gain, and assigning all to fail the maximum.
        n = first_returned + later_passed + later_failed
        print(f"{analysis.ARM_LABEL[arm]} | {first_returned} | {later_passed} | "
              f"{later_failed} | [{-later_failed:+d}, {later_passed:+d}] / {n}")


if __name__ == "__main__":
    pilot = analysis.load_pilot()
    grading_transitions(pilot)
    first_patch_bounds(pilot)
