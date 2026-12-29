"""Answer three questions the workshop reviews asked, from the archived pilot only.

From the repository root, run:
    python3 -B submissions/iclr2027/review_followup.py          # tables
    python3 -B submissions/iclr2027/review_followup.py --json   # the same numbers

1. Would a blocking gate, or a reviewer that sees test output, have helped? The gates are applied to the
   returned patches: the pilot's own final review verdict, and the visible-suite check replayed on the same
   patches in December (replay-checks.jsonl.gz, the current rule). The check was replayed after the pilot, so
   this is what each gate would have stopped, not what a coder would have done with its feedback.
2. What does the reviewer have to gain to pay for itself? Extra model and sandbox cost per issue over solo.
   Sandbox time is the recorded solve time, a lower bound.
3. Where did each differing issue diverge: the first attempt, a later step of the team, or the grading?

All three are exploratory: they were chosen after the results. Standard library only; no model is called.
"""

import argparse
from collections import Counter
import gzip
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from docs.paper import analysis  # noqa: E402


def gates(pilot, resolved):
    checks = {}
    with gzip.open(analysis.DATA / "replay-checks.jsonl.gz", "rt", encoding="utf-8") as lines:
        for row in map(json.loads, lines):
            for submission in row["submissions"]:
                checks[submission["team"], row["task_id"]] = row["status"]

    def count(arm, passes):
        cells = Counter((bool(passes(record)), resolved[arm][task]) for task, record in pilot["final"][arm].items())
        return {"passed_resolved": cells[True, True], "passed_unresolved": cells[True, False],
                "stopped_resolved": cells[False, True], "stopped_unresolved": cells[False, False]}

    def suite(record):
        status = checks[record["team"], record["task_id"]]
        if status not in ("passed", "failed"):
            raise ValueError(f"no visible-suite verdict for {record['team']} on {record['task_id']}: {status}")
        return status == "passed"

    out = {f"{arm}.visible_suite": count(arm, suite) for arm in analysis.ARMS}
    out["review.reviewer"] = count("review", lambda record: record["meta"]["accepted"])
    out["review.both"] = count("review", lambda record: record["meta"]["accepted"] and suite(record))
    return out


def break_even(pilot, numbers):
    n = len(pilot["tasks"])
    hours = {arm: sum(r["duration_s"] for r in pilot["final"][arm].values()) / 3600 for arm in ("solo", "review")}
    sandbox = (hours["review"] - hours["solo"]) * analysis.SANDBOX_USD_PER_HOUR / n
    model = {price: (numbers[f"cost.{price}.total.review"] - numbers[f"cost.{price}.total.solo"]) / n
             for price in ("base", "billed")}
    return {"extra_model_usd_per_issue": model, "extra_sandbox_usd_per_issue": sandbox,
            "extra_usd_per_issue": {price: usd + sandbox for price, usd in model.items()},
            "extra_minutes_per_issue": (hours["review"] - hours["solo"]) * 60 / n,
            # Matching solo's model cost per resolved issue would take more resolutions than there are issues.
            "resolutions_for_solo_cost_per_resolution": numbers["ratio.base.review"] * numbers["rule.current.all48.resolved"][0]}


def divergence(pilot, outcomes):
    """Every issue on which a team differs from solo under either rule."""
    rows = []
    for task in pilot["tasks"]:
        clean, tests = ([outcomes[rule][arm][task] for arm in analysis.ARMS] for rule in ("first", "current"))
        if len(set(clean)) == len(set(tests)) == 1:
            continue
        final = {arm: pilot["final"][arm][task] for arm in analysis.ARMS}
        rows.append({"task": task, "clean_apply": clean, "test_only": tests,
                     "returned_round": final["review"]["meta"]["best_round"], "rounds": len(final["review"]["meta"]["scores"]),
                     "chosen": final["best"]["meta"]["chosen"], "judge_scores": final["best"]["meta"]["scores"],
                     "rejected_files": [len(final[arm]["eval"].get("patch_rejected_files") or []) for arm in analysis.ARMS]})
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    pilot = analysis.load_pilot()
    outcomes = analysis.derive(pilot, analysis.load_labels())["res"]
    numbers = json.loads((analysis.HERE / "numbers.json").read_text(encoding="utf-8"))
    result = {"gates": gates(pilot, outcomes["current"]), "break_even": break_even(pilot, numbers),
              "divergence": divergence(pilot, outcomes)}
    if args.json:
        print(json.dumps(result, indent=1))
        return

    print("Gate on returned patches (test only) | Resolved passed | Unresolved passed | Resolved stopped | Unresolved stopped | Right")
    for name, c in result["gates"].items():
        print(f"{name} | {' | '.join(map(str, c.values()))} | {c['passed_resolved'] + c['stopped_unresolved']} of {sum(c.values())}")
    even = result["break_even"]
    print(f"\nReview over solo, per issue: model ${even['extra_model_usd_per_issue']['base']:.4f} at base prices, "
          f"${even['extra_model_usd_per_issue']['billed']:.4f} as billed; sandbox ${even['extra_sandbox_usd_per_issue']:.4f}; "
          f"together ${even['extra_usd_per_issue']['base']:.4f} to ${even['extra_usd_per_issue']['billed']:.4f}; "
          f"{even['extra_minutes_per_issue']:.1f} minutes of solve time")
    print(f"Resolutions needed to match solo's model cost per resolution: {even['resolutions_for_solo_cost_per_resolution']:.1f} "
          f"of {len(pilot['tasks'])} issues")
    print("\nIssue | Clean apply s/r/b | Test only s/r/b | Review round returned | Candidate chosen (scores) | Files with rejected edits s/r/b")
    for r in result["divergence"]:
        marks = ["/".join(str(int(v)) for v in r[key]) for key in ("clean_apply", "test_only", "rejected_files")]
        print(f"{r['task']} | {marks[0]} | {marks[1]} | {r['returned_round']} of {r['rounds']} | "
              f"{r['chosen']} ({', '.join(f'{s:g}' for s in r['judge_scores'])}) | {marks[2]}")


if __name__ == "__main__":
    main()
