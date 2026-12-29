"""Answer questions the workshop reviews asked, from the stored runs only.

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
4. How sure is the change between the two grading rules? The rules are nested, so an issue moves a team's difference
   from solo by at most one: the change is itself a paired difference, with its own Tango interval. The ranges leave
   out one repository at a time.
5. Of the submissions only the benchmark's rule credits, how many kept edits in a file the hidden tests also change?
6. How often does solo disagree with itself? December reran solo with the same model, CLI version and prompts. Two
   reference fixes also changed validity in between, so grading drift is part of what this counts.
7. Does the grading rule move the December rerun the same way? Its reviewer and judge were the visible test suite, and
   its issues are nearly October's, so it is a second run, not an independent sample. The suite check's name-matching
   flaw, fixed since, changed what the teams were told, not how the hidden tests graded a patch.
8. Does the rule change the same issues in both runs, for solo?
9. What do both runs score under SWE-bench-Live's rule since 2026-11-22, which also fails a missing regression result?

All are exploratory: they were chosen after the results. Standard library only; no model is called.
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


def shifts(pilot, outcomes):
    """The change in each team's difference from solo when the grading rule changes, with its uncertainty."""
    tasks, repo = pilot["tasks"], {t: pilot["final"]["solo"][t]["repo"] for t in pilot["tasks"]}
    out = {}
    for team in analysis.TEAMS:
        diff = {rule: {t: outcomes[rule][team][t] - outcomes[rule]["solo"][t] for t in tasks} for rule in ("first", "current")}
        move = {t: diff["current"][t] - diff["first"][t] for t in tasks}
        assert set(move.values()) <= {-1, 0, 1}
        up, down = (sum(v == sign for v in move.values()) for sign in (1, -1))

        def without(values):
            points = {}
            for left_out in sorted(set(repo.values())):
                kept = [t for t in tasks if repo[t] != left_out]
                points[left_out] = 100 * sum(values[t] for t in kept) / len(kept)
            return points

        shift, first, current = without(move), without(diff["first"]), without(diff["current"])
        out[team] = {"up": up, "down": down, "shift_pts": 100 * (up - down) / len(tasks),
                     "tango95_pts": [100 * x for x in analysis.tango_interval(up, down, len(tasks))],
                     "shift_leave_one_repo_pts": [min(shift.values()), max(shift.values())],
                     "clean_apply_leave_one_repo_pts": [min(first.values()), max(first.values())],
                     "test_only_leave_one_repo_pts": [min(current.values()), max(current.values())],
                     "repos": len(shift), "sign_still_flips": sum(first[r] < 0 < current[r] for r in shift),
                     "sign_lost_without": [r for r in shift if not first[r] < 0 < current[r]]}
    return out


def kept_edits(pilot, outcomes):
    """Submissions credited only by the benchmark's rule, by whether an edit survived in a file with rejected edits
    or in another file the hidden test patch touches."""
    credited = kept = 0
    for arm in analysis.ARMS:
        for task, record in pilot["final"][arm].items():
            if outcomes["current"][arm][task] and not outcomes["first"][arm][task]:
                hidden, files = analysis.apply_log_files(record["eval"]["apply_log"])
                credited += 1
                kept += any(name in hidden and (state["clean"] or state["ok"]) for name, state in files.items())
    return {"credited_only_by_test_only": credited, "kept_an_edit_in_a_hidden_test_file": kept}


def load_december():
    """The December rerun's verdicts by (arm, task) and rule. Its reviewer and judge were the visible test suite."""
    december = {}
    with gzip.open(analysis.ROOT / "results/2026-12-haiku-check/results.jsonl.gz", "rt", encoding="utf-8") as lines:
        for row in map(json.loads, lines):
            if isinstance(row.get("resolved"), bool) and not row.get("error"):
                current, applied = row["resolved"], bool(row["eval"]["patch_applied"])
                complete = not row["eval"]["report"]["PASS_TO_PASS"]["missing"]
                december[row["team"].split(":")[0], row["task_id"]] = {
                    "current": current, "first": current and applied, "missing": current and complete, "both": current and applied and complete}
    return december


def regrade(verdicts, tasks):
    """What the grading rule changes in one run: verdicts per arm, and each team's difference from solo.

    "missing" is SWE-bench-Live's rule since 2026-11-22 (its commit e61795f): a listed regression test without a result fails.
    "both" adds that condition to "first".
    """
    out = {"issues": len(tasks), "resolved": {}, "verdicts_changed": {}, "teams": {}}
    rules = ("first", "current", "missing", "both")
    for rule in rules:
        out["resolved"][rule] = [sum(verdicts(rule, arm, t) for t in tasks) for arm in analysis.ARMS]
    changed = {arm: [t for t in tasks if verdicts("first", arm, t) != verdicts("current", arm, t)] for arm in analysis.ARMS}
    out["verdicts_changed"] = {arm: len(ids) for arm, ids in changed.items()}
    out["issues_changed"] = len(set().union(*changed.values()))
    for team in analysis.TEAMS:
        diff = {rule: [verdicts(rule, team, t) - verdicts(rule, "solo", t) for t in tasks] for rule in rules}
        move = [after - before for before, after in zip(diff["first"], diff["current"])]
        up, down = move.count(1), move.count(-1)
        assert up + down + move.count(0) == len(tasks)
        out["teams"][team] = {
            "wins_losses": {rule: [d.count(1), d.count(-1)] for rule, d in diff.items()}, "up": up, "down": down,
            "tango95_pts": {rule: [100 * x for x in analysis.tango_interval(d.count(1), d.count(-1), len(tasks))] for rule, d in diff.items()},
            "shift_pts": 100 * (up - down) / len(tasks),
            "shift_tango95_pts": [100 * x for x in analysis.tango_interval(up, down, len(tasks))]}
    return out


def clashes(pilot):
    """October submissions with rejected edits, and those where the submission creates a file the hidden tests create too."""
    rejected = new_file = 0
    for arm in analysis.ARMS:
        for record in pilot["final"][arm].values():
            rejected += bool(record["eval"]["patch_rejected_files"])
            new_file += "already exists in working directory" in record["eval"]["apply_log"]
    return {"with_rejected_edits": rejected, "with_a_new_file_clash": new_file}


def replicate(pilot, outcomes):
    """October solo against December solo on the issues both runs graded."""
    december = {key: value["current"] for key, value in load_december().items()}
    shared = [t for t in pilot["tasks"] if ("solo", t) in december]
    changed = [t for t in shared if december["solo", t] != outcomes["current"]["solo"][t]]
    noise, power = len(changed) / len(shared), analysis.McNemarPower(1000)
    wins = [t for t in shared if outcomes["current"]["review"][t] and not outcomes["current"]["solo"][t]]
    return {"shared": len(shared), "october": sum(outcomes["current"]["solo"][t] for t in shared),
            "december": sum(december["solo", t] for t in shared), "changed": changed,
            "wilson95": list(analysis.wilson(len(changed), len(shared))),
            "n80": {str(gain): power.n_for(noise / 2 + gain / 100, noise / 2) for gain in (5, 10)},
            "october_review_wins_solo_won_in_december": sum(december["solo", t] for t in wins), "october_review_wins": len(wins)}


def recurrence(pilot, outcomes):
    """On the shared issues: does clean apply against test only change the same solo verdicts in both runs?"""
    december = load_december()
    counts, repos = Counter(), {"october": set(), "december": set()}
    for task in pilot["tasks"]:
        if ("solo", task) in december:
            moved = (outcomes["first"]["solo"][task] != outcomes["current"]["solo"][task],
                     december["solo", task]["first"] != december["solo", task]["current"])
            counts[moved] += 1
            for month, changed in zip(repos, moved):
                if changed:
                    repos[month].add(pilot["final"]["solo"][task]["repo"])
    return {"both": counts[True, True], "october_only": counts[True, False], "december_only": counts[False, True],
            "neither": counts[False, False], "repositories": {month: len(names) for month, names in repos.items()}}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    pilot = analysis.load_pilot()
    outcomes = analysis.derive(pilot, analysis.load_labels())["res"]
    numbers = json.loads((analysis.HERE / "numbers.json").read_text(encoding="utf-8"))
    december = load_december()
    regraded = {"october": regrade(lambda rule, arm, t: outcomes[rule][arm][t], pilot["tasks"]),
                "december": regrade(lambda rule, arm, t: december[arm, t][rule], sorted({t for _, t in december}))}
    result = {"gates": gates(pilot, outcomes["current"]), "break_even": break_even(pilot, numbers),
              "divergence": divergence(pilot, outcomes), "shifts": shifts(pilot, outcomes),
              "kept_edits": kept_edits(pilot, outcomes), "clashes": clashes(pilot), "replicate": replicate(pilot, outcomes), "regrade": regraded, "recurrence": recurrence(pilot, outcomes)}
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
    for name in ("shifts", "kept_edits", "clashes", "replicate", "regrade", "recurrence"):
        print(f"\n{name}\n{json.dumps(result[name], indent=1)}")


if __name__ == "__main__":
    main()
