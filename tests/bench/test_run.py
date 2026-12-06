import asyncio
import gzip
import json
from datetime import datetime, timezone

import pytest

from agent.bench.cli import _provenance_meta as run_provenance_meta, main
from agent.bench.sandbox import CLAUDE_CODE_VERSION, CODEX_VERSION
from agent.bench.dataset import BenchTask, GradingSpec
from agent.bench.evaluate import EvalResult
from agent.bench.redact import Redactor
from agent.bench.run import (
    BudgetError,
    load_records,
    required_secret_keys,
    run_benchmark,
    validate_gold,
)
from agent.teams.types import CodingTask, HarnessRun, TeamResult, Usage

from .fakes import FakeTeam, MemoryWorkspace, make_run

SECRET_TEST_NAME = "tests/hidden_test.py::test_secret"


def make_tasks(n):
    return [
        BenchTask(
            task_id=f"o__r-{i}",
            instruction=f"issue {i}",
            repo="o/r",
            base_commit="a" * 40,
            image=f"img:{i}",
            created_at=datetime(2026, 5, i + 1, tzinfo=timezone.utc),
            language="go",
            dataset="test",
            grading=GradingSpec(
                test_patch="diff --git a/x b/x\n",
                fail_to_pass=(SECRET_TEST_NAME,),
                pass_to_pass=(),
                gold_patch=f"gold-{i}",
            ),
        )
        for i in range(n)
    ]


class Harness:
    """Fake team factory / workspace factory / evaluator wired to the run orchestration."""

    def __init__(self, *teams, resolve=lambda task_id, patch: True, eval_fail=None):
        self.teams = {t.name: t for t in teams}
        self.workspaces = []
        self.graded = []
        self.eval_fail = eval_fail or set()
        self.workspace_fail = set()
        self.diff_fails = False
        self.resolve = resolve
        self.eval_calls = 0
        MemoryWorkspace.created = self.workspaces

    def team_factory(self, spec):
        return self.teams[spec]

    async def workspace_factory(self, task):
        if task.task_id in self.workspace_fail:
            raise RuntimeError("image pull failed")
        return MemoryWorkspace(diff_fails=self.diff_fails)

    async def evaluator(self, task, patch):
        self.eval_calls += 1
        if task.task_id in self.eval_fail:
            raise RuntimeError("sandbox exploded")
        self.graded.append((task.task_id, patch))
        return EvalResult(resolved=self.resolve(task.task_id, patch), log="test log")

    def run(self, out, tasks, specs=None, **kwargs):
        kwargs.setdefault("unpriced_fn", lambda spec: [])
        kwargs.setdefault("log", lambda message: None)
        kwargs.setdefault("redactor", Redactor(host_env=False))
        return asyncio.run(
            run_benchmark(
                tasks,
                specs or list(self.teams),
                out,
                team_factory=self.team_factory,
                workspace_factory=self.workspace_factory,
                evaluator=self.evaluator,
                **kwargs,
            )
        )


def test_every_pair_gets_a_fresh_workspace_a_team_run_and_a_graded_record(tmp_path):
    solo, review = FakeTeam("solo:worker=claude"), FakeTeam("review:coder=claude,reviewer=claude", cost=1.0)
    h = Harness(solo, review, resolve=lambda task_id, patch: task_id != "o__r-1")
    summary = h.run(tmp_path, make_tasks(3))

    assert (summary.attempted, summary.errored, summary.resolved) == (6, 0, 4)
    assert len(h.workspaces) == 6 and all(w.closed for w in h.workspaces)
    assert len({id(w) for w in h.workspaces}) == 6
    records = load_records(tmp_path / "results.jsonl")
    assert len(records) == 6
    rec = next(r for r in records if r["task_id"] == "o__r-0" and r["team"].startswith("review"))
    assert rec["resolved"] is True and rec["error"] is None and rec["stage"] == "done"
    assert rec["patch"].startswith("diff --git a/o__r-0") and rec["language"] == "go"
    assert rec["usage"] == {"input_tokens": 10, "cached_input_tokens": 2, "output_tokens": 5, "cost_usd": 1.0}
    assert rec["duration_s"] == 2.0 and rec["created_at"].startswith("2026-05-01")
    assert rec["runs"][0]["harness"] == "claude" and rec["runs"][0]["usage"]["cost_usd"] == 1.0
    assert rec["eval"]["resolved"] is True
    assert rec["isolate_history"] is True and rec["image_head"] == "a" * 40
    assert summary.spent_usd == pytest.approx(3 * 0.5 + 3 * 1.0)
    artifacts = tmp_path / "artifacts" / "review_coder=claude,reviewer=claude" / "o__r-0"
    assert (artifacts / "patch.diff").read_text().startswith("diff --git")
    assert json.loads((artifacts / "runs.json").read_text())["runs"][0]["log"] == "LOG"
    assert (artifacts / "eval.log").read_text() == "test log"


class MetaTeam(FakeTeam):
    """Submits ``final`` with the given ``meta`` and a worker and a judge run."""

    def __init__(self, name, meta, final="diff --git a/f b/f\n+final\n", sessions=("s", "s")):
        super().__init__(name)
        self.meta, self.final, self.sessions = meta, final, sessions

    async def solve(self, task, workspace):
        workspace.edits.append(self.final)
        runs = [make_run(0.5, role) for role in ("worker", "judge")]
        for run, session in zip(runs, self.sessions):
            run.session_id = session
        return TeamResult(patch=await workspace.diff(), runs=runs, duration_s=1.0, meta=self.meta)


def test_every_candidate_and_round_patch_is_kept_in_the_record_and_as_a_diff(tmp_path):
    secret = "opaque-sandbox-key-abcdefgh"
    final = "diff --git a/f b/f\n+final\n"
    best = MetaTeam(
        "best:workers=claude+claude+claude,judge=claude",
        {"chosen": 1, "candidates": [
            {"candidate": 1, "score": 9.0, "runs": [0, 1], "patch": final},
            {"candidate": 2, "score": 7.0, "runs": [], "patch": f"+key = '{secret}'\n"},
            {"candidate": 3, "score": None, "runs": [], "patch": ""},
        ]},
    )
    review = MetaTeam(
        "review:coder=claude,reviewer=claude",
        {"round_log": [
            {"round": 1, "changed": True, "patch": "+first try\n", "score": 4.0, "passed": False},
            {"round": 2, "changed": True, "patch": final, "score": 9.0, "passed": True},
        ]},
    )
    redactor = Redactor(host_env=False)
    redactor.add_env_dump(f"ANTHROPIC_API_KEY={secret}")
    Harness(best, review).run(tmp_path, make_tasks(1), redactor=redactor)

    records = {r["team"]: r for r in load_records(tmp_path / "results.jsonl")}
    stored = records[best.name]["meta"]["candidates"]
    assert [c["patch"] for c in stored] == [final, "+key = '[REDACTED]'\n", ""]
    assert [c.get("patch_redacted", False) for c in stored] == [False, True, False]
    assert records[best.name]["patch_redacted"] is False  # the submitted patch was clean
    assert [r["patch"] for r in records[review.name]["meta"]["round_log"]] == ["+first try\n", final]

    best_dir = tmp_path / "artifacts" / "best_workers=claude+claude+claude,judge=claude" / "o__r-0"
    assert (best_dir / "candidate-1.diff").read_text() == final
    assert (best_dir / "candidate-2.diff").read_text() == "+key = '[REDACTED]'\n"
    assert (best_dir / "candidate-3.diff").read_text() == ""
    # runs.json keeps the meta, not a third copy of the patches.
    assert json.loads((best_dir / "runs.json").read_text())["meta"]["candidates"][1] == {
        "candidate": 2, "score": 7.0, "runs": [],
    }
    review_dir = tmp_path / "artifacts" / "review_coder=claude,reviewer=claude" / "o__r-0"
    assert sorted(p.name for p in review_dir.glob("round-*.diff")) == ["round-1.diff", "round-2.diff"]
    assert (review_dir / "round-1.diff").read_text() == "+first try\n"


def test_session_transcripts_from_the_sandboxes_are_stored_scrubbed_and_named_after_their_run(tmp_path):
    secret = "opaque-sandbox-key-abcdefgh"
    session = "0b5e7c1a-1111-2222-3333-444455556666"
    home = "/root/.claude/projects/-testbed"

    class Transcribed(MemoryWorkspace):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.transcripts = {
                f"{home}/{session}.jsonl": f'{{"tool":"Bash","out":"KEY={secret}"}}\n',
                f"{home}/{session}/subagents/agent-a1.jsonl": '{"tool":"WebFetch"}\n',
                f"{home}/9f9f9f9f-unmatched.jsonl": "{}\n",
            }

    async def transcribed(task):
        return Transcribed()

    team = MetaTeam("solo:worker=claude", {}, sessions=(session, None))
    h = Harness(team)
    h.workspace_factory = transcribed
    redactor = Redactor(host_env=False)
    redactor.add_env_dump(f"ANTHROPIC_API_KEY={secret}")
    h.run(tmp_path, make_tasks(1), redactor=redactor)

    directory = tmp_path / "artifacts" / "solo_worker=claude" / "o__r-0"
    names = sorted(p.name for p in directory.glob("transcript-*"))
    assert names == [
        "transcript-9f9f9f9f-unmatched.jsonl.gz",
        "transcript-worker-0-agent-a1.jsonl.gz",
        "transcript-worker-0.jsonl.gz",
    ]
    text = gzip.decompress((directory / "transcript-worker-0.jsonl.gz").read_bytes()).decode()
    assert text == '{"tool":"Bash","out":"KEY=[REDACTED]"}\n'

    # A new solve of the pair replaces the previous solve's files; nothing of it is left over.
    (directory / "candidate-7.diff").write_text("stale")
    (directory / "round-2.eval.log").write_text("stale")
    h.run(tmp_path, make_tasks(1), redactor=redactor, retry_errors=True)  # finished: skipped
    assert (directory / "candidate-7.diff").exists()
    records = (tmp_path / "results.jsonl").read_text().splitlines()
    first = json.loads(records[0])
    first["error"] = "solve: agent command lost to the sandbox"
    (tmp_path / "results.jsonl").write_text(json.dumps(first) + "\n")
    h.run(tmp_path, make_tasks(1), redactor=redactor)
    assert not (directory / "candidate-7.diff").exists() and not (directory / "round-2.eval.log").exists()
    assert len(list(directory.glob("transcript-*.jsonl.gz"))) == 3

    # A solve that ran out of time and left no patch still keeps its transcripts.
    slow = FakeTeam("solo:worker=claude", delay=30)
    timed = Harness(slow)
    timed.workspace_factory = transcribed
    timed.run(tmp_path / "timed", make_tasks(1), solve_timeout_s=0.05, redactor=redactor)
    left = tmp_path / "timed" / "artifacts" / "solo_worker=claude" / "o__r-0"
    assert len(list(left.glob("transcript-*.jsonl.gz"))) == 3


def test_meta_json_keeps_the_first_invocation_and_appends_later_ones_with_the_full_filters(tmp_path):
    team = FakeTeam("solo:worker=claude")
    h = Harness(team)
    filters = {"dataset": "multilang", "since": "2026-07-01", "languages": ["go"], "seed": 7,
               "repos": None, "instance_ids": None, "gold_file": "g.jsonl"}
    provenance = run_provenance_meta()
    h.run(tmp_path, make_tasks(2), run_meta={**filters, **provenance})
    first = json.loads((tmp_path / "meta.json").read_text())
    h.run(tmp_path, make_tasks(3), max_cost_usd=50, run_meta={**filters, **provenance, "seed": 8})
    meta = json.loads((tmp_path / "meta.json").read_text())
    assert meta["created_at"] == first["created_at"] and meta["runs"][0] == first["runs"][0]
    assert len(meta["runs"]) == 2
    one, two = meta["runs"]
    assert one["task_ids"] == ["o__r-0", "o__r-1"] and two["task_ids"][-1] == "o__r-2"
    assert one["teams"] == [team.name] and one["languages"] == ["go"] and one["gold_file"] == "g.jsonl"
    assert two["seed"] == 8 and two["max_cost_usd"] == 50
    assert meta["datasets"]["multilang"]["revision"]
    for entry in (one, two):
        assert entry["benchmark_commit"] == provenance["benchmark_commit"]
        assert entry["git_dirty"] is provenance["git_dirty"]
        assert entry["claude_code_version"] == CLAUDE_CODE_VERSION
        assert entry["codex_version"] == CODEX_VERSION


def test_provenance_meta_records_commit_dirty_flag_and_cli_pins(monkeypatch):
    from agent.bench import cli
    from agent.bench.sandbox import CLAUDE_CODE_VERSION, CODEX_VERSION

    monkeypatch.setattr(cli, "_benchmark_commit", lambda: "abc123")
    monkeypatch.setattr(cli, "_git_dirty", lambda: True)
    meta = cli._provenance_meta()
    assert meta == {
        "benchmark_commit": "abc123",
        "git_dirty": True,
        "claude_code_version": CLAUDE_CODE_VERSION,
        "codex_version": CODEX_VERSION,
    }


def test_provenance_reads_remote_injected_env(monkeypatch):
    """Modal remote has no .git; launch() injects commit/dirty via env."""
    from agent.bench import cli

    monkeypatch.setenv("MULTI_AGENTS_BENCH_COMMIT", "deadbeef")
    monkeypatch.setenv("MULTI_AGENTS_GIT_DIRTY", "1")
    assert cli._benchmark_commit() == "deadbeef"
    assert cli._git_dirty() is True
    monkeypatch.setenv("MULTI_AGENTS_GIT_DIRTY", "0")
    assert cli._git_dirty() is False
    monkeypatch.setenv("MULTI_AGENTS_BENCH_COMMIT", "")
    monkeypatch.setenv("MULTI_AGENTS_GIT_DIRTY", "none")
    assert cli._benchmark_commit() is None
    assert cli._git_dirty() is None


def test_agents_receive_only_the_visible_task_never_hidden_tests(tmp_path):
    team = FakeTeam("solo:worker=claude")
    Harness(team).run(tmp_path, make_tasks(2))
    for seen in team.tasks_seen:
        assert type(seen) is CodingTask
        assert SECRET_TEST_NAME not in repr(seen) and "gold-" not in repr(seen)
        assert not hasattr(seen, "grading")


class _LossyTeam(FakeTeam):
    """A team whose harness commands raised inside the sandbox; the team still returns a result."""

    def __init__(self, name, *, lost=(), timeouts=()):
        super().__init__(name, cost=1.0)
        self.lost, self.timeouts = list(lost), list(timeouts)

    async def solve(self, task, workspace):
        workspace.exec_errors, workspace.exec_timeouts = self.lost, self.timeouts
        return await super().solve(task, workspace)


def test_a_pair_whose_agent_command_was_lost_is_errored_with_unknown_cost(tmp_path):
    team = _LossyTeam("solo:worker=claude", lost=["ConflictError: exec not found"])
    h = Harness(team)
    summary = h.run(tmp_path, make_tasks(1), allow_unpriced=True, max_cost_usd=10)
    (rec,) = load_records(tmp_path / "results.jsonl")
    assert summary.errored == 1 and h.graded == []
    assert rec["error"] == "solve: agent command lost to the sandbox: ConflictError: exec not found"
    assert rec["usage"]["cost_usd"] is None and rec["patch"]  # kept for audit, retried on resume
    team.lost = []
    h.run(tmp_path, make_tasks(1), allow_unpriced=True, max_cost_usd=10)
    assert [r["error"] for r in load_records(tmp_path / "results.jsonl")] == [rec["error"], None]


def test_a_new_solve_leaves_no_artifact_of_the_previous_solve(tmp_path):
    team = _LossyTeam("solo:worker=claude", lost=["ConflictError: exec not found"])
    h = Harness(team)
    h.run(tmp_path, make_tasks(1))
    artifacts = tmp_path / "artifacts" / "solo_worker=claude" / "o__r-0"
    assert (artifacts / "patch.diff").read_text() and (artifacts / "runs.json").exists()

    # The retry crashes before editing anything: no team result, an empty patch, no transcripts.
    team.lost, team.fail_for = [], {"o__r-0"}
    h.run(tmp_path, make_tasks(1))
    final = load_records(tmp_path / "results.jsonl")[-1]
    assert final["error"] is None and final["patch"] == "" and final["runs"] == []
    assert (artifacts / "patch.diff").read_text() == ""
    assert not (artifacts / "runs.json").exists()  # its runs belong to the lost solve


def test_a_pair_with_a_timed_out_agent_command_is_graded_with_unknown_cost(tmp_path):
    h = Harness(_LossyTeam("solo:worker=claude", timeouts=["command timed out after 60s: claude"]))
    summary = h.run(tmp_path, make_tasks(1))
    (rec,) = load_records(tmp_path / "results.jsonl")
    assert summary.errored == 0 and len(h.graded) == 1 and rec["stage"] == "done"
    assert rec["usage"]["cost_usd"] is None
    assert rec["meta"]["lost_execs"] == ["command timed out after 60s: claude"]


def test_a_pair_whose_agent_never_reached_the_model_is_errored_not_graded(tmp_path):
    class RefusedTeam(FakeTeam):
        async def solve(self, task, workspace):
            refused = HarnessRun(
                harness="claude", model="m", role="worker", exit_code=1, usage=Usage(cost_usd=0.0),
                final_message="API Error: 400 You have reached your specified API usage limits.",
                duration_s=2.0,
            )
            return TeamResult(patch="", runs=[refused], duration_s=2.0)

    h = Harness(RefusedTeam("solo:worker=claude"))
    summary = h.run(tmp_path, make_tasks(1))
    (rec,) = load_records(tmp_path / "results.jsonl")
    assert summary.errored == 1 and h.graded == [] and rec["resolved"] is None
    assert rec["error"] == (
        "solve: claude never reached the model (exit 1): "
        "API Error: 400 You have reached your specified API usage limits."
    )


def test_resume_skips_finished_pairs_and_retries_only_infrastructure_errors(tmp_path):
    team = FakeTeam("solo:worker=claude")
    h = Harness(team)
    h.workspace_fail = {"o__r-1"}
    first = h.run(tmp_path, make_tasks(3))
    assert (first.attempted, first.errored) == (3, 1)
    records = load_records(tmp_path / "results.jsonl")
    errored = next(r for r in records if r["error"])
    assert errored["task_id"] == "o__r-1" and errored["stage"] == "workspace"
    assert errored["resolved"] is None and errored["usage"] is None  # no agent ever ran

    h.workspace_fail = set()
    team.solved.clear()
    second = h.run(tmp_path, make_tasks(3))
    assert (second.attempted, second.skipped_finished, second.errored) == (1, 2, 0)
    assert team.solved == ["o__r-1"]

    third = h.run(tmp_path, make_tasks(3))
    assert (third.attempted, third.skipped_finished) == (0, 3)
    assert len(load_records(tmp_path / "results.jsonl")) == 4  # append-only; retry superseded the error

    opted_out = Harness(FakeTeam("solo:worker=claude"))
    opted_out.workspace_fail = {"o__r-1"}
    out2 = tmp_path / "second"
    opted_out.run(out2, make_tasks(3))
    opted_out.workspace_fail = set()
    again = opted_out.run(out2, make_tasks(3), retry_errors=False)
    assert again.attempted == 0


@pytest.mark.parametrize("tail", ['{"task_id": "unfinished', '{"usage": {"cost_usd": 1.', '{', ""])
def test_resume_repairs_results_tail_without_losing_finished_pairs(tmp_path, tail):
    team = FakeTeam("solo:worker=claude")
    h = Harness(team)
    h.run(tmp_path, make_tasks(2))
    path = tmp_path / "results.jsonl"
    original = load_records(path)
    contents = path.read_text()
    path.write_text(contents + tail if tail else contents.rstrip("\n"))
    damaged = path.read_bytes()
    assert load_records(path) == original
    assert path.read_bytes() == damaged  # read-only consumers do not repair the file
    team.solved.clear()

    resumed = h.run(tmp_path, make_tasks(3))
    again = h.run(tmp_path, make_tasks(3))

    assert (resumed.attempted, resumed.skipped_finished) == (1, 2)
    assert (again.attempted, again.skipped_finished) == (0, 3)
    assert team.solved == ["o__r-2"]
    records = [json.loads(line) for line in path.read_text().splitlines()]
    assert records[:2] == original
    assert [r["task_id"] for r in records] == [t.task_id for t in make_tasks(3)]


@pytest.mark.parametrize("filename", ["results.jsonl", "gold.jsonl"])
@pytest.mark.parametrize("suffix", ['{"task_id":\n', '{"task_id":\n{"task_id": "later"}\n'])
def test_resume_rejects_malformed_records_before_starting_work(tmp_path, filename, suffix):
    path = tmp_path / filename
    contents = '{"task_id": "o__r-0", "team": "solo:worker=claude", "error": null}\n' + suffix
    path.write_text(contents)
    h = Harness(FakeTeam("solo:worker=claude"))

    with pytest.raises(ValueError):
        load_records(path)
    with pytest.raises(ValueError):
        if filename == "results.jsonl":
            h.run(tmp_path, make_tasks(3))
        else:
            asyncio.run(validate_gold(make_tasks(3), tmp_path, evaluator=h.evaluator))

    assert h.workspaces == [] and h.eval_calls == 0
    assert path.read_text() == contents


def test_a_crashing_team_is_graded_on_what_it_left_instead_of_dropping_the_task(tmp_path):
    team = FakeTeam("solo:worker=claude", fail_for={"o__r-1"}, partial="diff --git a/partial b/partial\n")
    h = Harness(team)
    summary = h.run(tmp_path, make_tasks(3))
    assert (summary.attempted, summary.errored) == (3, 0)
    record = next(r for r in load_records(tmp_path / "results.jsonl") if r["task_id"] == "o__r-1")
    assert record["error"] is None and record["stage"] == "done"
    assert record["meta"]["solve_error"].startswith("RuntimeError")
    assert record["patch"] == "diff --git a/partial b/partial\n"
    assert ("o__r-1", record["patch"]) in h.graded
    assert record["usage"]["cost_usd"] is None  # what the agents spent is unknown
    assert all(w.closed for w in h.workspaces)


def test_grading_errors_regrade_the_saved_patch_without_paying_for_the_agents_again(tmp_path):
    team = FakeTeam("solo:worker=claude", cost=2.0)
    h = Harness(team, eval_fail={"o__r-0"})
    first = h.run(tmp_path, make_tasks(1))
    assert first.errored == 1 and first.spent_usd == 2.0  # the agent cost is kept on the record
    record = load_records(tmp_path / "results.jsonl")[0]
    assert record["stage"] == "evaluate" and record["error"].startswith("evaluate: RuntimeError")
    assert record["patch"]

    team.solved.clear()
    failed_retry = h.run(tmp_path, make_tasks(1))
    assert failed_retry.errored == 1 and failed_retry.spent_usd == 2.0
    assert team.solved == []

    h.eval_fail.clear()
    team.solved.clear()
    second = h.run(tmp_path, make_tasks(1))
    assert team.solved == []  # not re-solved
    final = load_records(tmp_path / "results.jsonl")[-1]
    assert final["error"] is None and final["resolved"] is True
    assert final["usage"]["cost_usd"] == 2.0 and final["resumed_from_error"].startswith("evaluate:")
    assert final["isolate_history"] is True and final["image_head"] == "a" * 40
    assert second.spent_usd == pytest.approx(2.0)  # counted once, not twice

    restarted = h.run(tmp_path, make_tasks(1))
    assert restarted.attempted == 0 and restarted.spent_usd == pytest.approx(2.0)


def test_budget_guard_stops_launching_pairs_once_priced_spend_reaches_the_cap(tmp_path):
    team = FakeTeam("solo:worker=claude", cost=1.0)
    h = Harness(team)
    summary = h.run(tmp_path, make_tasks(6), concurrency=1, max_cost_usd=2.5)
    assert summary.attempted == 3  # 0, 1, 2 -> 3.0 >= 2.5; nothing more starts
    assert summary.skipped_budget == 3 and summary.spent_usd == 3.0
    assert summary.halted == "budget reached"
    assert team.solved == ["o__r-0", "o__r-1", "o__r-2"]

    # Spend from earlier invocations counts: the resumed run launches nothing new.
    resumed = h.run(tmp_path, make_tasks(6), concurrency=1, max_cost_usd=2.5)
    assert resumed.attempted == 0 and resumed.skipped_budget == 3
    # A larger budget continues from where it stopped.
    more = h.run(tmp_path, make_tasks(6), concurrency=1, max_cost_usd=10)
    assert more.attempted == 3 and more.spent_usd == 6.0


def test_timed_out_solves_are_graded_as_left_and_halt_a_budgeted_run(tmp_path):
    team = FakeTeam("solo:worker=claude", delay=30, partial="diff --git a/half b/half\n")
    h = Harness(team)
    summary = h.run(tmp_path, make_tasks(4), concurrency=1, solve_timeout_s=0.05, max_cost_usd=100)
    # The first timeout leaves an unknown cost: the budget cannot be enforced, nothing else starts.
    assert (summary.attempted, summary.timed_out, summary.errored) == (1, 1, 0)
    assert summary.skipped_budget == 3 and "unknown cost" in summary.halted
    record = load_records(tmp_path / "results.jsonl")[0]
    assert record["error"] is None and record["stage"] == "done"
    assert record["meta"]["timed_out"] is True
    assert record["patch"] == "diff --git a/half b/half\n"
    assert record["usage"]["cost_usd"] is None and record["resolved"] is True
    assert h.graded == [("o__r-0", record["patch"])]
    assert h.workspaces[0].closed

    # Resuming does not forget that: the halt survives a restart, and the pair is not re-run.
    again = h.run(tmp_path, make_tasks(4), concurrency=1, solve_timeout_s=0.05, max_cost_usd=100)
    assert again.attempted == 0 and "unknown cost" in again.halted
    # Without a budget the same timeouts just run, each graded.
    free = Harness(FakeTeam("solo:worker=claude", delay=30, partial="x\n"))
    summary = free.run(tmp_path / "free", make_tasks(3), solve_timeout_s=0.05)
    assert (summary.attempted, summary.timed_out, summary.errored) == (3, 3, 0)


def test_allow_unpriced_budgets_priced_spend_only_and_keeps_running(tmp_path):
    team = FakeTeam("solo:worker=codex", cost=None)
    h = Harness(team)
    summary = h.run(
        tmp_path, make_tasks(4), concurrency=1, max_cost_usd=5, allow_unpriced=True,
        unpriced_fn=lambda spec: ["codex"],
    )
    assert summary.attempted == 4 and summary.halted is None and summary.unpriced_pairs == 4


def test_no_budget_means_no_limit_even_for_unpriced_costs(tmp_path):
    team = FakeTeam("solo:worker=codex", cost=None)
    summary = Harness(team).run(tmp_path, make_tasks(3), unpriced_fn=lambda spec: ["codex"])
    assert summary.attempted == 3 and summary.unpriced_pairs == 3


def test_budgeted_run_refuses_unpriced_harnesses_before_starting_anything(tmp_path):
    team = FakeTeam("solo:worker=codex", cost=None)
    h = Harness(team)
    with pytest.raises(BudgetError):
        h.run(tmp_path, make_tasks(2), max_cost_usd=5, unpriced_fn=lambda spec: ["codex"])
    assert h.workspaces == [] and not (tmp_path / "results.jsonl").exists()


def test_unreadable_workspace_after_a_timeout_is_an_error_with_unknown_cost_that_halts(tmp_path):
    team = FakeTeam("solo:worker=claude", delay=30)
    h = Harness(team)
    h.diff_fails = True
    summary = h.run(tmp_path, make_tasks(3), concurrency=1, solve_timeout_s=0.05, max_cost_usd=100)
    assert (summary.attempted, summary.errored) == (1, 1) and summary.skipped_budget == 2
    record = load_records(tmp_path / "results.jsonl")[0]
    assert record["stage"] == "solve" and "timeout" in record["error"]
    assert record["usage"]["cost_usd"] is None and record["patch"] == ""
    assert h.eval_calls == 0


def test_concurrency_is_bounded_and_failed_pairs_do_not_stop_the_run(tmp_path):
    team = FakeTeam("solo:worker=claude", delay=0.02)
    h = Harness(team)
    h.workspace_fail = {"o__r-2"}
    summary = h.run(tmp_path, make_tasks(8), concurrency=3)
    assert team.peak == 3
    assert (summary.attempted, summary.errored) == (8, 1)


def test_cancellation_closes_every_open_workspace(tmp_path):
    team = FakeTeam("solo:worker=claude", delay=30)
    h = Harness(team)

    async def scenario():
        task = asyncio.create_task(
            run_benchmark(
                make_tasks(6), [team.name], tmp_path, concurrency=3,
                team_factory=h.team_factory, workspace_factory=h.workspace_factory,
                evaluator=h.evaluator, unpriced_fn=lambda s: [], log=lambda m: None,
                redactor=Redactor(host_env=False),
            )
        )
        while len(h.workspaces) < 3:
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert len(h.workspaces) == 3 and all(w.closed for w in h.workspaces)
    assert not (tmp_path / "results.jsonl").exists()
    assert team.active == 0  # the in-flight solves were cancelled with their pairs


class Abandonable(MemoryWorkspace):
    abandoned = False

    def abandon(self):
        self.abandoned = True


class NoticingTeam(FakeTeam):
    """Records whether its workspace was abandoned when the solve was cancelled."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.noticed = []

    async def solve(self, task, workspace):
        try:
            return await super().solve(task, workspace)
        except asyncio.CancelledError:
            self.noticed.append(workspace.abandoned)  # where a team closes its forks
            raise


def test_a_cancelled_pair_abandons_its_workspace_before_the_team_cleans_up(tmp_path):
    team = NoticingTeam("solo:worker=claude", delay=30)
    h = Harness(team)

    async def abandonable(task):
        return Abandonable()

    h.workspace_factory = abandonable

    async def scenario():
        job = asyncio.create_task(
            run_benchmark(
                make_tasks(2), [team.name], tmp_path, concurrency=2,
                team_factory=h.team_factory, workspace_factory=h.workspace_factory,
                evaluator=h.evaluator, unpriced_fn=lambda s: [], log=lambda m: None,
                redactor=Redactor(host_env=False),
            )
        )
        while team.active < 2:
            await asyncio.sleep(0.01)
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job

    asyncio.run(scenario())
    assert team.noticed == [True, True] and all(w.abandoned and w.closed for w in h.workspaces)

    # A solve timeout is not a cancellation of the pair: its transcripts are still wanted.
    slow = NoticingTeam("solo:worker=claude", delay=30)
    timed = Harness(slow)
    timed.workspace_factory = abandonable
    timed.run(tmp_path / "timed", make_tasks(1), solve_timeout_s=0.05)
    assert slow.noticed == [False] and not timed.workspaces[0].abandoned


def test_duplicate_team_specs_are_rejected_after_canonicalisation(tmp_path):
    team = FakeTeam("solo:worker=claude")
    h = Harness(team)
    h.teams["solo:worker=claude@x"] = team
    with pytest.raises(ValueError):
        h.run(tmp_path, make_tasks(1), specs=["solo:worker=claude", "solo:worker=claude@x"])


def test_secrets_are_scrubbed_from_every_file_the_run_writes_but_grading_sees_originals(tmp_path):
    host_secret = "host-secret-value-0123456789"
    sandbox_secret = "opaque-sandbox-key-abcdefgh"
    pattern_secret = "sk-ant-api03-" + "A1b2C3d4" * 6
    leak = f"env dump: KEY={sandbox_secret} other={pattern_secret} sk-" + "x" * 30
    team = FakeTeam(
        "solo:worker=claude",
        log=f"trajectory {leak}",
        patch=lambda task_id: f"+token = '{sandbox_secret}'\n",
    )
    redactor = Redactor([host_secret], host_env=False)
    redactor.add_env_dump(f"PATH=/usr/bin\nANTHROPIC_API_KEY={sandbox_secret}\nHOME=/root")

    class Leaky(Harness):
        async def evaluator(self, task, patch):
            result = await super().evaluator(task, patch)
            result.log = f"grading log {host_secret}"
            return result

    h = Leaky(team)
    original = h.workspace_factory

    async def factory(task):
        if task.task_id == "o__r-1":
            raise RuntimeError(f"pull failed with token {host_secret}")
        return await original(task)

    h.workspace_factory = factory
    summary = h.run(tmp_path, make_tasks(2), redactor=redactor)
    assert summary.attempted == 2
    # Grading received the real patch; only the stored copy is scrubbed.
    assert h.graded[0][1] == f"+token = '{sandbox_secret}'\n"
    blob = "\n".join(
        p.read_text(errors="replace") for p in tmp_path.rglob("*") if p.is_file()
    )
    for secret in (host_secret, sandbox_secret, pattern_secret, "x" * 30):
        assert secret not in blob
    assert "[REDACTED]" in blob
    records = {r["task_id"]: r for r in load_records(tmp_path / "results.jsonl")}
    assert records["o__r-0"]["patch_redacted"] is True and records["o__r-0"]["redacted"] is True
    assert "[REDACTED]" in records["o__r-1"]["error"]
    clean = Harness(FakeTeam("solo:worker=claude")).run(tmp_path / "clean", make_tasks(1))
    assert clean.records[0]["redacted"] is False and clean.records[0]["patch_redacted"] is False


@pytest.mark.parametrize("patch", ["", "+opaque-sandbox-key-abcdefgh\n"])
def test_unusable_saved_patches_require_another_paid_solve(tmp_path, patch):
    secret = "opaque-sandbox-key-abcdefgh"
    team = FakeTeam("solo:worker=claude", cost=2.0, patch=lambda t: patch)
    redactor = Redactor([secret], host_env=False)
    h = Harness(team, eval_fail={"o__r-0"})
    first = h.run(tmp_path, make_tasks(1), redactor=redactor, max_cost_usd=4)
    assert first.spent_usd == 2.0
    h.eval_fail.clear()
    team.solved.clear()
    second = h.run(tmp_path, make_tasks(3), redactor=redactor, max_cost_usd=4, concurrency=1)
    assert team.solved == ["o__r-0"]  # an empty or scrubbed patch cannot be reused
    assert load_records(tmp_path / "results.jsonl")[-1]["resolved"] is True
    assert second.spent_usd == 4.0 and second.skipped_budget == 2

    restarted = h.run(tmp_path, make_tasks(3), redactor=redactor, max_cost_usd=4, concurrency=1)
    assert restarted.spent_usd == 4.0 and restarted.skipped_budget == 2
    assert restarted.attempted == 0 and restarted.skipped_finished == 1


def test_a_workspace_error_on_retry_does_not_erase_previous_solve_spend(tmp_path):
    team = FakeTeam("solo:worker=claude", cost=2.0, patch=lambda t: "")
    h = Harness(team, eval_fail={"o__r-0"})
    h.run(tmp_path, make_tasks(1))
    h.workspace_fail.add("o__r-0")
    failed_retry = h.run(tmp_path, make_tasks(1))
    assert failed_retry.errored == 1 and failed_retry.spent_usd == 2.0

    h.workspace_fail.clear()
    team.solved.clear()
    restarted = h.run(tmp_path, make_tasks(2), max_cost_usd=2, concurrency=1)
    assert restarted.spent_usd == 2.0 and restarted.skipped_budget == 2
    assert team.solved == []


def test_unknown_solve_cost_still_halts_the_budget_after_a_priced_retry(tmp_path):
    team = FakeTeam("solo:worker=claude", cost=None, patch=lambda t: "")
    h = Harness(team, eval_fail={"o__r-0"})
    h.run(tmp_path, make_tasks(1))
    team.cost = 2.0
    h.eval_fail.clear()
    h.run(tmp_path, make_tasks(1))

    team.solved.clear()
    restarted = h.run(tmp_path, make_tasks(2), max_cost_usd=4, concurrency=1)
    assert restarted.spent_usd == 2.0 and restarted.skipped_budget == 1
    assert restarted.halted and team.solved == []


def test_report_command_covers_only_the_latest_run_of_a_reused_output_dir(tmp_path, capsys):
    old = FakeTeam("solo:worker=codex")
    new = FakeTeam("solo:worker=claude")
    Harness(old).run(tmp_path, make_tasks(3))
    Harness(new).run(tmp_path, make_tasks(2))
    assert main(["report", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "solo:worker=claude" in out and "solo:worker=codex" not in out
    assert "2 of 2 tasks" in out
    assert main(["report", str(tmp_path), "--team", "solo:worker=codex"]) == 0
    assert "solo:worker=codex" in capsys.readouterr().out


def test_required_secret_keys_cover_only_the_clis_that_run_inside_the_sandbox():
    table = {
        "solo:worker=claude": ["claude"],
        "best:workers=codex@gpt-x+claude": ["codex@gpt-x", "claude"],
        "review:coder=sdk@litellm/openrouter/foo/bar,reviewer=sdk@gpt-x": [
            "sdk@litellm/openrouter/foo/bar", "sdk@gpt-x",
        ],
        "solo:worker=sdk@litellm/gemini/g-1": ["sdk@litellm/gemini/g-1"],
        "solo:worker=sdk@litellm/other/m": ["sdk@litellm/other/m"],
    }
    keys = lambda specs: required_secret_keys(specs, harnesses=lambda s: table[s])  # noqa: E731
    assert keys(["solo:worker=claude"]) == ("ANTHROPIC_API_KEY",)
    assert keys(["best:workers=codex@gpt-x+claude"]) == ("ANTHROPIC_API_KEY", "CODEX_API_KEY")
    # sdk harnesses call their provider from the host: nothing is required in, or exposed to, the
    # sandbox for them.
    assert keys(["review:coder=sdk@litellm/openrouter/foo/bar,reviewer=sdk@gpt-x"]) == ()
    assert keys(["solo:worker=sdk@litellm/gemini/g-1"]) == ()


def test_gold_validation_lists_instances_whose_reference_patch_resolves(tmp_path):
    seen = []

    async def evaluator(task, patch):
        seen.append(patch)
        return EvalResult(resolved=task.task_id != "o__r-1", log=f"log of {task.task_id}")

    tasks = make_tasks(3)
    valid = asyncio.run(
        validate_gold(tasks, tmp_path, concurrency=2, evaluator=evaluator, log=lambda m: None)
    )
    assert valid == ["o__r-0", "o__r-2"] and sorted(seen) == ["gold-0", "gold-1", "gold-2"]
    again = asyncio.run(
        validate_gold(tasks, tmp_path, evaluator=evaluator, log=lambda m: None)
    )
    assert again == valid and len(seen) == 3  # graded ids are not repeated
    assert len(load_records(tmp_path / "gold.jsonl")) == 3
    assert (tmp_path / "artifacts" / "o__r-1" / "eval.log").read_text() == "log of o__r-1"


def test_gold_reports_a_grading_error_as_error_not_invalid(tmp_path):
    async def evaluator(task, patch):
        if task.task_id == "o__r-1":
            raise RuntimeError("Image build failed.\nView the build logs")
        return EvalResult(resolved=False)

    lines: list[str] = []
    asyncio.run(validate_gold(make_tasks(2), tmp_path, evaluator=evaluator, log=lines.append))
    assert sorted(lines) == [
        "gold o__r-0: INVALID",
        "gold o__r-1: ERROR, retried on the next run: RuntimeError: Image build failed.",
    ]


@pytest.mark.parametrize("tail", ['{"task_id": "unfinished', '{"resolved": tru', '{', ""])
def test_gold_resume_repairs_tail_without_repeating_completed_grades(tmp_path, tail):
    h = Harness()

    def run(tasks):
        return asyncio.run(
            validate_gold(tasks, tmp_path, evaluator=h.evaluator, log=lambda m: None)
        )

    run(make_tasks(2))
    path = tmp_path / "gold.jsonl"
    original = load_records(path)
    contents = path.read_text()
    path.write_text(contents + tail if tail else contents.rstrip("\n"))
    h.graded.clear()

    expected = [t.task_id for t in make_tasks(3)]
    assert run(make_tasks(3)) == expected
    assert run(make_tasks(3)) == expected
    assert h.graded == [("o__r-2", "gold-2")]
    records = [json.loads(line) for line in path.read_text().splitlines()]
    assert records[:2] == original
    assert [r["task_id"] for r in records] == expected


def test_tasks_command_prints_the_seeded_sample_without_credentials(capsys):
    from pathlib import Path

    fixture = str(Path(__file__).parent / "fixtures" / "rows.jsonl")
    args = ["tasks", "--dataset", fixture, "--since", "2025-01-01", "--limit", "2", "--seed", "4", "--json"]
    assert main(args) == 0
    first = capsys.readouterr().out
    assert main(args) == 0
    assert capsys.readouterr().out == first
    rows = [json.loads(line) for line in first.splitlines()]
    assert len(rows) == 2 and all(r["created_at"] >= "2025-01-01" for r in rows)
    assert set(rows[0]) >= {"task_id", "repo", "language", "image", "f2p", "p2p"}


def test_solve_timeout_help_says_the_pair_is_graded_not_errored():
    from agent.bench.cli import build_parser

    run = next(a for a in build_parser()._subparsers._group_actions[0].choices["run"]._actions
               if "--solve-timeout" in a.option_strings)
    assert "errored" not in run.help and "graded" in run.help


@pytest.mark.parametrize("option", ["max_cost_usd", "solve_timeout_s"])
@pytest.mark.parametrize("value", [0, -1.0, float("nan"), float("inf"), -float("inf")])
def test_invalid_limits_fail_before_factories_or_output(tmp_path, option, value):
    def unexpected(*args, **kwargs):
        pytest.fail("invalid limits must not call factories")

    out = tmp_path / "out"
    with pytest.raises(ValueError, match=option):
        asyncio.run(run_benchmark(
            make_tasks(1), ["solo:worker=claude"], out,
            team_factory=unexpected, unpriced_fn=unexpected, **{option: value},
        ))
    assert not out.exists()


@pytest.mark.parametrize("option", ["--max-cost-usd", "--solve-timeout"])
@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf", "-inf"])
def test_cli_rejects_invalid_limits_before_loading_tasks_or_backend(tmp_path, monkeypatch, option, value):
    from agent.bench import cli

    def unexpected(*args, **kwargs):
        pytest.fail("invalid limits must not load tasks or create a backend")

    monkeypatch.setattr(cli, "_select", unexpected)
    monkeypatch.setattr(cli, "_backend", unexpected)
    out = tmp_path / "out"
    assert main(["run", "--team", "solo:worker=claude", "--out", str(out), f"{option}={value}"]) == 2
    assert not out.exists()


@pytest.mark.parametrize(
    "argv",
    [
        ["report", "runs/x"],
        ["run", "--team", "solo:worker=claude", "--out", "/abs/out"],
        ["run", "--team", "solo:worker=claude", "--out", "o", "--gold-file", "/abs/gold.jsonl"],
        ["gold", "--out", "g", "--backend", "docker"],
    ],
)
def test_remote_rejects_commands_it_cannot_run_before_starting_anything(monkeypatch, argv):
    import sys
    import types

    stub = types.ModuleType("agent.bench.remote")
    stub.VOLUME = "v"
    stub.launch = lambda argv: pytest.fail("an invalid remote command must not be launched")
    monkeypatch.setitem(sys.modules, "agent.bench.remote", stub)
    assert main(["remote", *argv]) == 2


@pytest.mark.parametrize("value", [None, 0.25])
def test_optional_positive_fractional_limits_are_accepted(tmp_path, value):
    team = FakeTeam("solo:worker=claude")
    h = Harness(team)
    summary = h.run(tmp_path, make_tasks(1), max_cost_usd=value, solve_timeout_s=value)
    assert summary.attempted == 1 and summary.errored == 0
    assert len(team.solved) == 1 and len(h.graded) == 1


def test_only_teams_with_a_check_reviewer_or_judge_get_the_tasks_suite_check(tmp_path):
    from agent.teams.harnesses.check import Check

    solo = FakeTeam("solo:worker=claude")
    checked = FakeTeam("review:coder=claude,reviewer=check,rounds=3")
    h = Harness(solo, checked)
    built = []

    def team_factory(spec, check=None):
        built.append((spec, check))
        return h.teams[spec]

    h.team_factory = team_factory
    made = []

    def check_factory(task):
        made.append(task.task_id)
        return Check(f"suite for {task.task_id}")

    summary = h.run(tmp_path, make_tasks(2), check_factory=check_factory)

    assert summary.attempted == 4 and summary.errored == 0
    assert sorted(made) == ["o__r-0", "o__r-1"]  # once per task, for the check team only
    solve_time = built[2:]  # the first two calls only read the canonical names
    assert {(spec, c.command if c else None) for spec, c in solve_time} == {
        ("solo:worker=claude", None),
        ("review:coder=claude,reviewer=check,rounds=3", "suite for o__r-0"),
        ("review:coder=claude,reviewer=check,rounds=3", "suite for o__r-1"),
    }
