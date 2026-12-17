import asyncio
import gzip
import json
import shlex
from dataclasses import replace
from types import SimpleNamespace

from agent.bench import cli, replay as replay_module
from agent.bench.check import SUITE_CHECK, SuiteTimeout
from agent.bench.redact import Redactor
from agent.bench.replay import REPLAY_FILE, replay_checks, replay_submissions
from agent.bench.run import load_records
from agent.teams.harnesses.check import CheckResult

from .test_candidates import done, task, write_records
from .test_check import Env


def submission(task_id, team, patch, resolved, **extra):
    return done(task_id, team, patch, resolved, {}, **extra)


def test_latest_hidden_grade_and_one_check_per_task_patch(tmp_path):
    records = [
        submission("t1", "review", "old patch", False),
        submission("t1", "review", "shared patch", True),
        submission("t1", "best", "shared patch", False),
        submission("t2", "best", "shared patch", False),
        {**submission("t1", "review", "not graded", None), "error": "grading failed"},
        submission("t1", "scrubbed", "original", True),
        submission("t1", "scrubbed", "scrubbed", False, patch_redacted=True),
        submission("t1", "empty", "", False),
        submission("missing", "solo", "patch", True),
    ]
    calls = []

    async def check(task, patch):
        calls.append((task.task_id, patch))
        return CheckResult(SUITE_CHECK, True, 0, "", 0.2)

    submissions = replay_submissions(records)
    summary = asyncio.run(
        replay_checks(tmp_path, submissions, [task("t1"), task("t2")], check=check, environment={})
    )
    assert sorted(calls) == [("t1", "shared patch"), ("t2", "shared patch")]
    assert summary.no_task == ["missing"]
    assert summary.attempted == 2
    assert "| passed | 1 | 2 | 33.3% |" in summary.render()
    saved = load_records(tmp_path / REPLAY_FILE)
    assert len(saved) == 2
    assert {r["team"]: r["resolved"] for r in saved[0]["submissions"]} == {"best": False, "review": True}


def test_replay_retries_errors_and_keeps_other_outcomes_separate(tmp_path):
    records = [
        submission("t1", team, team, resolved)
        for team, resolved in [
            ("failed", True), ("timed_out", False), ("baseline_timeout", True), ("error", False)
        ]
    ]
    calls = []

    async def check(task, patch):
        calls.append(patch)
        if patch == "error" and calls.count(patch) == 1:
            raise RuntimeError("sandbox unavailable")
        if patch == "baseline_timeout":
            raise SuiteTimeout("baseline timed out")
        if patch == "timed_out":
            return CheckResult(SUITE_CHECK, False, None, "timed out", 0.2)
        return CheckResult(SUITE_CHECK, False, 1, "failed a test", 0.1)

    def replay(commit, sample=None):
        return asyncio.run(replay_checks(
            tmp_path, replay_submissions(records), [sample or task("t1")],
            check=check, environment={"benchmark_commit": commit},
        ))

    first = replay("old")
    assert (first.attempted, first.reused) == (4, 0)
    assert "| failed | 1 | 0 |" in first.render()
    assert "| timed_out | 1 | 1 |" in first.render()
    assert "| error | 0 | 1 |" in first.render()
    ledger = tmp_path / REPLAY_FILE
    with ledger.open("a") as handle:
        handle.write('{"torn')
    second = replay("old")
    assert calls[4:] == ["error"]
    assert (second.attempted, second.reused) == (1, 3)
    assert "| failed | 1 | 1 |" in second.render()
    assert "| timed_out | 1 | 1 |" in second.render()
    assert "| error | 0 | 0 |" in second.render()
    assert len(load_records(ledger)) == 5

    third = replay("new")
    assert (third.attempted, third.reused) == (4, 0)
    sample = task("t1")
    changed_suite = replace(sample, grading=replace(sample.grading, test_cmds=("pytest",)))
    fourth = replay("new", changed_suite)
    assert (fourth.attempted, fourth.reused) == (4, 0)


def test_cli_replays_compressed_results_with_the_visible_suite(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    directory = tmp_path / "run"
    directory.mkdir()
    source = directory / "results.jsonl.gz"
    record = submission(
        env.task.task_id, "solo:worker=claude", env.patch({"notes.txt": "changed\n"}), False,
        base_commit=env.task.base_commit,
        eval={"regraded": "pilot regrade"},
    )
    with gzip.open(source, "wt", encoding="utf-8") as handle:
        handle.write(json.dumps(record) + "\n")
    original = source.read_bytes()
    (directory / "meta.json").write_text(json.dumps({"runs": [{"dataset": "fixture", "backend": "modal"}]}))
    loads = []

    def load_tasks(dataset, *, instance_ids):
        loads.append((dataset, instance_ids))
        return [env.task]

    def backend(args):
        assert args.backend == "modal"
        return env.backend

    monkeypatch.setattr(cli, "load_tasks", load_tasks)
    monkeypatch.setattr(cli, "_backend", backend)
    monkeypatch.setattr(cli, "_benchmark_commit", lambda: "fixture-commit")
    args = ["replay-checks", str(directory), "--instance-id", env.task.task_id, "--team", record["team"]]
    assert cli.main(args) == 0
    assert loads == [("fixture", [env.task.task_id])]
    assert "| failed | 0 | 1 |" in capsys.readouterr().out
    assert cli.main(args) == 0
    assert "Unique patches checked: 0; reused: 1" in capsys.readouterr().out
    assert source.read_bytes() == original
    assert len(env.modal.sandboxes) == 3  # the base commit twice, the patch once
    assert all(sb.terminated for sb in env.modal.sandboxes)
    assert all(not created.get("secrets") for created in env.modal.created)
    (result,) = load_records(directory / REPLAY_FILE)
    assert result["image"] == env.task.image
    assert result["environment"]["benchmark_commit"] == "fixture-commit"
    assert result["submissions"][0]["regraded"] == "pilot regrade"
    assert "notes::test_notes" in result["output_tail"]
    assert "test_leak" not in result["output_tail"]
    assert result["tests"]["patched"]["notes::test_notes"] == "fail"  # rescorable offline


def test_cli_exits_nonzero_when_all_checks_error_and_keeps_the_ledger(tmp_path, monkeypatch, capsys):
    tasks = [task("t1"), task("t2")]
    write_records(tmp_path, [submission(t.task_id, "solo:worker=claude", "patch", False) for t in tasks])
    backend = SimpleNamespace(redactor=Redactor(host_env=False))
    recovered = False

    async def check(self, task, patch):
        if recovered and task.task_id == "t1":
            return CheckResult(SUITE_CHECK, False, 1, "visible regression", 0.1)
        raise RuntimeError("Modal authentication failed")

    monkeypatch.setattr(cli, "load_tasks", lambda *args, **kwargs: tasks)
    monkeypatch.setattr(cli, "_backend", lambda args: backend)
    monkeypatch.setattr(cli.SuiteChecks, "check", check)
    args = ["replay-checks", str(tmp_path)]

    assert cli.main(args) == 1
    assert "| error | 0 | 2 |" in capsys.readouterr().out
    path = tmp_path / REPLAY_FILE
    errors = load_records(path)
    assert len(errors) == 2
    assert all(row["status"] == "error" and "Modal authentication failed" in row["error"] for row in errors)

    recovered = True
    assert cli.main(args) == 0
    assert "| failed | 0 | 1 |" in capsys.readouterr().out
    assert load_records(path)[:2] == errors


def test_cli_rejects_image_at_wrong_base_commit_before_running_suite(tmp_path, monkeypatch):
    suite_marker = tmp_path / "suite-ran"
    env = Env(tmp_path, suite=f"touch {shlex.quote(str(suite_marker))}; echo 'PASSED case::test_visible'")
    expected = replace(env.task, base_commit="0" * 40)
    record = submission(
        expected.task_id, "solo:worker=claude", env.patch({"notes.txt": "changed\n"}), False,
        base_commit=expected.base_commit,
    )
    write_records(tmp_path, [record])
    monkeypatch.setattr(cli, "load_tasks", lambda *args, **kwargs: [expected])
    monkeypatch.setattr(cli, "_backend", lambda args: env.backend)

    code = cli.main(["replay-checks", str(tmp_path)])
    assert not suite_marker.exists(), "ran the visible suite with an unexpected base commit"
    assert code == 1
    (row,) = load_records(tmp_path / REPLAY_FILE)
    assert row["status"] == "error"
    assert f"checked out at {env.task.base_commit}" in row["error"]
    assert f"expected {expected.base_commit}" in row["error"]
    assert all(sb.terminated for sb in env.modal.sandboxes)


def test_replay_persists_new_submission_associations_without_running_checks(tmp_path):
    sample = task("t1")
    solo = submission(sample.task_id, "solo", "patch", False)
    review = submission(sample.task_id, "review", "patch", True)
    calls = []

    async def check(task, patch):
        calls.append(patch)
        return CheckResult(SUITE_CHECK, True, 0, "", 0.2)

    def replay(*records):
        return asyncio.run(replay_checks(
            tmp_path, replay_submissions(records), [sample], check=check, environment={},
        ))

    assert replay(solo).attempted == 1
    path = tmp_path / REPLAY_FILE
    original = path.read_bytes()
    summary = replay(solo, review)
    assert (summary.attempted, summary.reused) == (0, 1)
    assert "| passed | 1 | 1 |" in summary.render()
    assert path.read_bytes().startswith(original)
    prior, updated = load_records(path)
    assert {row["team"]: row["resolved"] for row in updated["submissions"]} == {
        "solo": False, "review": True,
    }
    assert updated["duration_s"] == prior["duration_s"]
    assert calls == ["patch"]

    expanded = path.read_bytes()
    assert replay(review).reused == 1
    assert path.read_bytes() == expanded


def test_replay_rechecks_cached_results_from_before_base_verification(tmp_path, monkeypatch):
    sample = task("t1")
    submissions = replay_submissions([submission(sample.task_id, "solo", "patch", False)])

    async def check(task, patch):
        return CheckResult(SUITE_CHECK, True, 0, "", 0.2)

    def replay():
        return asyncio.run(replay_checks(
            tmp_path, submissions, [sample], check=check, environment={},
        ))

    with monkeypatch.context() as legacy:
        legacy.setattr(replay_module, "VISIBLE_RULE", "no-new-visible-test-failures-v1")
        assert replay().attempted == 1

    summary = replay()
    assert (summary.attempted, summary.reused) == (1, 0)
    assert replay().reused == 1
