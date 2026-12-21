"""The grader audit's joins and counts, on records planted with known answers."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from agent.bench.candidates import patch_sha256

SCRIPT = Path(__file__).resolve().parents[2] / "submissions/iclr2027-rle/grader_audit.py"
spec = importlib.util.spec_from_file_location("grader_audit", SCRIPT)
grader_audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(grader_audit)

SOLO = grader_audit.SOLO
REVIEW = "review:coder=a,reviewer=check,rounds=3"
BEST = "best:workers=a+a+a,judge=check"


def record(task, team, patch, resolved, *, applied=True, p2p_failure=False, meta=None):
    report = {"resolved": resolved, "FAIL_TO_PASS": {"success": ["t"] if resolved else [], "failure": [] if resolved else ["t"]},
              "PASS_TO_PASS": {"failure": ["old"] if p2p_failure else []}}
    return {"task_id": task, "team": team, "patch": patch, "resolved": resolved, "error": None,
            "eval": {"resolved": resolved, "patch_applied": applied, "report": report}, "meta": meta or {}}


def write(folder: Path, name: str, rows: list[dict]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def replay_row(task, patch, status):
    return {"task_id": task, "patch_sha256": patch_sha256(patch), "status": status, "submissions": []}


def test_replay_units_count_each_patch_once_and_list_what_is_left_out(tmp_path):
    write(tmp_path, "results.jsonl", [
        record("t1", SOLO, "shared", False),
        record("t1", REVIEW, "shared", False),            # same patch as solo: one unit
        record("t2", SOLO, "good", True, applied=False),  # resolved, but with a rejected hunk
        record("t3", SOLO, "slow", False),
        record("t4", SOLO, "flaky", True),
        record("t4", REVIEW, "flaky", False),             # same patch, two hidden grades
        record("t5", SOLO, "unchecked", True),
        record("t6", SOLO, "regress", False, p2p_failure=True),
        record("t7", SOLO, "  ", False),
        {**record("t8", SOLO, "scrubbed", False), "patch_redacted": True},
    ])
    write(tmp_path, "replay-checks.jsonl", [
        replay_row("t1", "shared", "error"),
        replay_row("t1", "shared", "passed"),             # the later row replaces the error
        replay_row("t2", "good", "failed"),
        replay_row("t3", "slow", "timed_out"),
        replay_row("t4", "flaky", "passed"),
        replay_row("t6", "regress", "passed"),
    ])
    units, left_out = grader_audit.replay_units(tmp_path)
    assert sorted((u["task"], u["approved"], u["resolved"]) for u in units) == [("t1", True, False), ("t2", False, True), ("t6", True, False)]
    assert left_out == {"check timed_out": 1, "hidden grades of the same patch disagree": 1, "not replayed": 1,
                        "empty submission": 1, "submission changed by the credential scrub": 1}
    assert {u["task"]: u["failure"] for u in units if not u["resolved"]} == {"t1": "F2P ran, not all pass", "t6": "P2P regression"}
    assert {u["task"]: u["regressions"] for u in units if u["regressions"]} == {"t6": ["old"]}

    by_rule = {rule: grader_audit.rates(units, rule) for rule in grader_audit.RULES}
    assert (by_rule["resolved"]["approved_unresolved"], by_rule["resolved"]["unresolved"]) == (2, 2)
    assert (by_rule["resolved"]["rejected_resolved"], by_rule["resolved"]["resolved"]) == (1, 1)
    # Under the clean-apply rule t2 no longer counts as resolved, so its rejection is not a false reject.
    assert by_rule["resolved and applied cleanly"]["resolved"] == 0
    assert (by_rule["resolved and applied cleanly"]["rejected_unresolved"], by_rule["resolved and applied cleanly"]["unresolved"]) == (1, 3)

    only_solo, _ = grader_audit.replay_units(tmp_path, teams=(SOLO,))
    assert sorted(u["task"] for u in only_solo) == ["t1", "t2", "t4", "t6"]  # t4's solo grade stands alone


def test_december_units_take_hidden_grades_from_the_record_or_the_candidate_file(tmp_path):
    candidates = [{"patch": "picked", "check": {"passed": True}}, {"patch": "other", "check": {"passed": True}},
                  {"patch": "ungraded", "check": {"passed": False}}]
    rounds = [{"patch": "first", "passed": False, "reviewed": True}, {"patch": "second", "passed": True, "reviewed": True}]
    write(tmp_path, "results.jsonl", [
        record("t1", BEST, "picked", False, meta={"candidates": candidates}),
        record("t2", BEST, "picked", False, meta={"candidates": candidates[:2]}),
        record("t3", REVIEW, "second", True, meta={"round_log": rounds}),
    ])
    write(tmp_path, "candidates.jsonl", [
        {"task_id": "t1", "team": BEST, "patch_sha256": patch_sha256("other"), "resolved": True, "error": None,
         "eval": {"resolved": True, "patch_applied": True, "report": {"resolved": True}}},
        {"task_id": "t2", "team": BEST, "patch_sha256": patch_sha256("other"), "resolved": True, "error": None,
         "eval": {"resolved": True, "patch_applied": True, "report": {"resolved": True}}},
        {"task_id": "t3", "team": REVIEW, "patch_sha256": patch_sha256("first"), "resolved": False, "error": None,
         "eval": {"resolved": False, "patch_applied": True, "report": {"resolved": False, "FAIL_TO_PASS": {"failure": ["t"]}}}},
    ])
    sources, left_out, oracle = grader_audit.december_units(tmp_path)
    s3 = sorted((u["task"], u["approved"], u["resolved"]) for u in sources["S3 best-of-3 candidates"])
    assert s3 == [("t1", True, False), ("t1", True, True), ("t2", True, False), ("t2", True, True)]
    assert left_out == {"no hidden grade": 1}  # t1's third candidate was never graded, and is counted once
    assert [(u["approved"], u["resolved"]) for u in sources["S4 review, first round"]] == [(False, False)]
    assert [(u["approved"], u["resolved"]) for u in sources["S5 review, submitted and later rounds"]] == [(True, True)]
    # t1 lacks a grade for one candidate, so only t2 enters the oracle; its pick missed a resolving candidate.
    assert oracle == {"tasks": 1, "pick resolved": 0, "some candidate resolved": 1, "pick missed a resolving candidate": 1}


def test_macros_carry_the_counts_and_rates_the_paper_quotes(tmp_path):
    write(tmp_path / "october", "results.jsonl", [record("t1", SOLO, "wrong", False), record("t2", SOLO, "right", True),
                                                  record("t3", SOLO, "breaks", False, p2p_failure=True)])
    write(tmp_path / "october", "replay-checks.jsonl", [replay_row("t1", "wrong", "passed"), replay_row("t2", "right", "passed"),
                                                        replay_row("t3", "breaks", "failed")])
    write(tmp_path / "december", "results.jsonl", [record("t1", SOLO, "empty", False)])
    write(tmp_path / "december", "replay-checks.jsonl", [])
    write(tmp_path / "december", "candidates.jsonl", [])
    tex = grader_audit.macros(grader_audit.audit(tmp_path / "october", tmp_path / "december"))
    for line in (r"\newcommand{\PrimUnits}{3}", r"\newcommand{\PrimApprovedUnresolved}{1}", r"\newcommand{\PrimUnresolved}{2}",
                 r"\newcommand{\PrimFalseAccept}{50.0}", r"\newcommand{\PrimFalseReject}{0.0}", r"\newcommand{\PrimPrecision}{50.0}",
                 r"\newcommand{\FalseAcceptTargetFails}{1}", r"\newcommand{\FalseAcceptRegression}{0}", r"\newcommand{\STwoLeftOut}{1}",
                 r"\newcommand{\SThreeFalseAccept}{n/a}", r"\newcommand{\OracleTasks}{0}", r"\newcommand{\PrimRepos}{3}",
                 r"\newcommand{\PrimResolvedShare}{33.3}", r"\newcommand{\CheckMedianMinutes}{n/a}",
                 r"\newcommand{\PrimRejected}{1}", r"\newcommand{\ApprovalGap}{+50.0}", r"\newcommand{\RegressionTests}{0}",
                 r"\newcommand{\RejectionTasks}{1}", r"\newcommand{\SplitTasks}{0}"):
        assert line in tex.splitlines(), line


def test_where_seen_places_a_failed_regression_test_in_the_visible_check():
    # The stored base runs are chained differences: patched -> first base run -> second base run.
    row = {"tests": {"patched": {"steady": "pass", "flaky": "pass", "red": "fail"}, "base_deltas": [{"flaky": "fail"}, {"flaky": "pass"}]}}
    assert grader_audit.where_seen(row, "steady") == "passed in the visible run"
    assert grader_audit.where_seen(row, "flaky") == "passed in the visible run, unstable at the base commit"
    assert grader_audit.where_seen(row, "red") == "did not pass in the visible run"
    assert grader_audit.where_seen(row, "only in the hidden test patch") == "not in the visible run"
    assert grader_audit.where_seen({}, "steady") == "visible results not stored"
