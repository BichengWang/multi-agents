import asyncio
import json
from dataclasses import replace

from agent.bench.check import SUITE_CHECK, SuiteChecks, SuiteRun, _tests, compare, stable_key, stored_runs, unstable_keys
from agent.bench.dataset import BenchTask, GradingSpec
from agent.bench.sandbox import ModalBackend, SandboxConfig
from agent.teams import CodingTask, SoloTeam
from agent.teams.harnesses.check import CheckRunner
from agent.teams.types import TeamResult

from .fakes import FakeModal
from .repos import FIXED, make_patch, make_template

# The repository's visible suite (pytest-style lines): one test always passes, one follows
# notes.txt, one already fails at the base commit, a test the agent adds fails when present,
# nothing runs at all if calc.py "does not build", and a test only the hidden test patch adds.
SUITE = (
    "grep -q BROKEN calc.py && exit 0; "
    'echo "PASSED calc::test_keep"; '
    'if grep -q "keep me" notes.txt; then echo "PASSED notes::test_notes"; '
    'else echo "FAILED notes::test_notes"; fi; '
    'echo "FAILED old::test_already_broken"; '
    '[ -f added_test.txt ] && echo "FAILED new::test_added"; '
    '[ -f hidden.txt ] && echo "FAILED hidden::test_leak"; true'
)


class Env:
    def __init__(self, tmp_path, suite=SUITE):
        self.template, base, _ = make_template(tmp_path)
        (tmp_path / "work").mkdir()
        self.modal = FakeModal(self.template, tmp_path / "work")
        self.backend = ModalBackend(SandboxConfig(), modal=self.modal)
        self.task = BenchTask(
            task_id="owner__repo-1", instruction="fix it", repo="owner/repo", base_commit=base,
            image="starryzhang/sweb.eval.x86_64.owner_1776_repo-1", language="python", dataset="test",
            grading=GradingSpec(
                test_patch=make_patch(self.template, {"hidden.txt": "hidden test\n"}),
                fail_to_pass=("calc::test_add",),
                pass_to_pass=("calc::test_keep",),
                test_cmds=(suite,),
                log_parser="pytest",
            ),
        )
        self.checks = SuiteChecks(self.backend)

    def patch(self, files):
        return make_patch(self.template, files)

    def check(self, *patches):
        runner = CheckRunner(self.checks.for_task(self.task), workspace=None)

        async def go():
            return [await runner(p) for p in patches]

        return asyncio.run(go())


def test_compare_ignores_tests_that_already_failed_and_counts_vanished_ones():
    base = {"a": "pass", "b": "fail", "c": "pass", "d": "skip"}
    now = {"a": "fail", "b": "fail", "e": "fail", "f": "pass", "d": "fail"}
    assert compare(base, now) == (["a"], ["c"], ["e"])


def test_a_fix_that_breaks_nothing_passes_and_the_base_commit_runs_once_per_task(tmp_path):
    env = Env(tmp_path)
    good, other = env.check(env.patch({"calc.py": FIXED}), env.patch({"calc.py": FIXED, "x.txt": "x\n"}))

    assert good.passed and good.exit_code == 0 and good.command == SUITE_CHECK
    assert "3 tests ran: 2 passed, 1 failed, 0 skipped" in good.output_tail
    assert "0 newly failing, 0 no longer run, 0 new tests failing" in good.output_tail
    assert other.passed
    # Base commit twice (to find unstable tests) plus one sandbox per patch; all clean grading
    # sandboxes, all terminated.
    assert len(env.modal.sandboxes) == 4 and all(sb.terminated for sb in env.modal.sandboxes)
    assert all(c["image"].commands == [] and not c.get("secrets") for c in env.modal.created)


def test_the_hidden_tests_are_never_applied(tmp_path):
    env = Env(tmp_path)
    (result,) = env.check(env.patch({"calc.py": FIXED}))
    assert result.passed and "hidden" not in result.output_tail


def test_a_test_that_passed_at_the_base_commit_and_now_fails_is_named(tmp_path):
    env = Env(tmp_path)
    (result,) = env.check(env.patch({"notes.txt": "changed\n"}))
    assert not result.passed and result.exit_code == 1
    assert "Passed at the base commit, now fail: notes::test_notes" in result.output_tail
    assert "old::test_already_broken" not in result.output_tail.split("Log (tail):")[0]


def test_a_patch_that_breaks_the_build_fails_because_its_tests_no_longer_run(tmp_path):
    env = Env(tmp_path)
    (result,) = env.check(env.patch({"calc.py": "BROKEN\n"}))
    assert not result.passed
    assert "no longer run (does it still build?): calc::test_keep, notes::test_notes" in result.output_tail


def test_a_new_test_that_fails_fails_the_check(tmp_path):
    env = Env(tmp_path)
    (result,) = env.check(env.patch({"added_test.txt": "x\n"}))
    assert not result.passed and "New tests that fail: new::test_added" in result.output_tail


def test_a_patch_that_does_not_apply_fails(tmp_path):
    env = Env(tmp_path)
    garbage = "diff --git a/calc.py b/calc.py\n--- a/calc.py\n+++ b/calc.py\n@@ -1,2 +1,2 @@\n-nope\n+x\n"
    (result,) = env.check(garbage)
    assert not result.passed and "did not apply" in result.output_tail


def test_a_suite_with_no_results_at_the_base_commit_cannot_judge(tmp_path):
    env = Env(tmp_path, suite="echo nothing here")
    (result,) = env.check(env.patch({"calc.py": FIXED}))
    assert not result.passed and result.exit_code is None
    assert "could not run" in result.output_tail and "no test results" in result.output_tail


def test_a_timed_out_suite_is_a_failed_check(tmp_path):
    env = Env(tmp_path, suite=SUITE)
    env.checks.timeout_s = 0.5
    slow_when_fixed = 'grep -q "a + b" calc.py && sleep 5; ' + SUITE
    env.task = replace(env.task, grading=replace(env.task.grading, test_cmds=(slow_when_fixed,)))
    (result,) = env.check(env.patch({"calc.py": FIXED}))
    assert not result.passed and result.exit_code is None and "timed out" in result.output_tail


def test_teams_sharing_a_task_share_its_base_commit_run(tmp_path):
    env = Env(tmp_path)
    fix = env.patch({"calc.py": FIXED})

    async def go():
        a = CheckRunner(env.checks.for_task(env.task), workspace=None)
        b = CheckRunner(env.checks.for_task(env.task), workspace=None)
        return await asyncio.gather(a(fix), b(fix))

    first, second = asyncio.run(go())
    assert first.passed and second.passed
    assert len(env.modal.sandboxes) == 4  # two base-commit runs, one per team's patch


def test_the_solo_team_records_the_suite_check(tmp_path):
    env = Env(tmp_path)
    fix = env.patch({"calc.py": FIXED})

    class Workspace:
        async def diff(self):
            return fix

    class Worker:
        name, model, supports_output_schema = "fake", None, False

        async def run(self, workspace, prompt, **kwargs):
            from agent.teams.types import HarnessRun, Usage

            return HarnessRun("fake", None, "worker", "done", 0, Usage(cost_usd=0.0), 0.1)

    team = SoloTeam(Worker(), check=env.checks.for_task(env.task))
    result = asyncio.run(team.solve(CodingTask("t", "fix it"), Workspace()))
    assert isinstance(result, TeamResult) and result.meta["check"]["passed"] is True


# Stable test keys. Names below are from the December 2026 check rerun
# (results/2026-12-haiku-check), where exact matching failed patches whose tests had only been renamed.
NUNIT = "nunit.framework.tests-net10.0.xml::NUnit.Framework.Tests.Attributes.CombinatorialTests."
ORCHARD = (
    'OrchardCore.Tests.OrchardCore.Queries.SqlParserTests.Parse_JoinClause_Succeeds(sql: "select a '
    'from b inner join c on b.b1 = c.c1 and b."···, expectedSql: "SELECT [a] FROM [tp_b]"···) '
    "[OrchardCore.Tests#{}]"
)
CUDA = "root-workspace::tests/unroll.rs@target/debug/deps/unroll-{}::nested_outer_full_unroll_clones_the_inner_loop"
DOCTEST = "Doc-tests bindgen::bindgen/lib.rs - CargoCallbacks (line {})"


def passing(*names):
    return {n: "PASSED" for n in names}


def test_nunit_random_arguments_map_to_one_key_and_a_rerun_with_new_values_passes():
    base = passing(NUNIT + "RandomTest(171,0.1047391295920774d,GenericParameter)",
                   NUNIT + "RandomArgsAreIndependent(0.5541716080876866d,0.6559182166382289d)")
    now = passing(NUNIT + "RandomTest(57,0.563189945911611d,GenericParameter)",
                  NUNIT + "RandomArgsAreIndependent(0.15949745111144d,0.497329373609894d)")
    assert stable_key(NUNIT + "RandomTest(171,0.1047391295920774d,GenericParameter)") == (
        NUNIT + "RandomTest(…)"
    )
    assert compare(base, now) == ([], [], [])


def test_random_enum_arguments_may_regroup_cases_as_long_as_the_count_holds():
    # Real nunit-5351 runs drew RandomTest's enum argument at random: Field appeared 3, 1, 0 and 2
    # times in four runs of the same suite.
    base = passing(NUNIT + "RandomTest(1,0.5d,Field)", NUNIT + "RandomTest(2,0.7d,Field)", NUNIT + "RandomTest(3,0.1d,Event)")
    now = passing(NUNIT + "RandomTest(4,0.2d,Event)", NUNIT + "RandomTest(5,0.3d,Property)", NUNIT + "RandomTest(6,0.4d,Event)")
    assert compare(base, now) == ([], [], [])


def test_nested_parentheses_collapse_into_one_key():
    assert stable_key('Parse(sql: "f(1)", n: 2)') == stable_key('Parse(sql: "g(x, y)", n: 3)') == "Parse(…)"
    assert stable_key("Suite.Name (unclosed") == "Suite.Name (unclosed"


def test_a_removed_parametrized_case_is_still_caught():
    base = passing(NUNIT + "RandomTest(1,0.5d,Event)", NUNIT + "RandomTest(2,0.7d,Event)")
    now = passing(NUNIT + "RandomTest(3,0.1d,Event)")
    assert compare(base, now) == ([], [NUNIT + "RandomTest(…)"], [])


def test_one_of_several_cases_under_a_key_now_failing_is_a_regression():
    base = passing(NUNIT + "RandomTest(1,0.5d,Event)", NUNIT + "RandomTest(2,0.7d,Event)")
    now = {NUNIT + "RandomTest(8,0.2d,Event)": "PASSED", NUNIT + "RandomTest(9,0.3d,Event)": "FAILED"}
    assert compare(base, now) == ([NUNIT + "RandomTest(…)"], [], [])


def test_a_new_failing_case_under_an_existing_key_is_a_new_failure():
    base = passing(NUNIT + "RandomTest(1,0.5d,Event)")
    now = {NUNIT + "RandomTest(2,0.5d,Event)": "PASSED", NUNIT + "RandomTest(3,0.5d,Event)": "FAILED"}
    assert compare(base, now) == ([], [], [NUNIT + "RandomTest(…)"])


def test_per_run_guids_are_ignored():
    base = passing(ORCHARD.format("2948b89a-4f0d-4fdd-b959-e8c3768f2a8c"))
    now = passing(ORCHARD.format("d5b3e943-b29a-4ce8-b747-86dd302d834b"))
    assert compare(base, now) == ([], [], [])


def test_cargo_build_hashes_are_ignored_but_words_are_not():
    assert compare(passing(CUDA.format("9aac0c5bc11da85b")), passing(CUDA.format("0f31c2e7a9d84b16"))) == ([], [], [])
    assert stable_key("tests::test_feedback_added") == "tests::test_feedback_added"
    assert stable_key("issue_12345678") == "issue_12345678"


def test_a_doctest_that_moved_passes_but_a_removed_doctest_is_caught():
    assert compare(passing(DOCTEST.format(1247)), passing(DOCTEST.format(1252))) == ([], [], [])
    other = "Doc-tests bindgen::bindgen/lib.rs - Builder (line 40)"
    assert compare(passing(DOCTEST.format(1247), other), passing(other)) == (
        [], ["Doc-tests bindgen::bindgen/lib.rs - CargoCallbacks (…)"], []
    )


def test_a_build_that_breaks_still_fails():
    # xroche__httrack-610: 101 tests passed at the base commit; the patched build ran 1.
    base = passing("00_runnable.test", *(f"01_engine-{n}.test" for n in ("cookies", "dns", "header")))
    assert compare(base, passing("00_runnable.test"))[1] == [
        "01_engine-cookies.test", "01_engine-dns.test", "01_engine-header.test"
    ]


def test_real_regressions_in_december_still_fail():
    # nunit-5351 candidate 3 and pixi-6529 candidate 1 broke tests by name, not just renamed them.
    nunit = NUNIT.replace("Attributes.CombinatorialTests.", "Syntax.ThrowsTests.LambdaThrowsExceptionWithMessage")
    pixi = "pixi_core::workspace::environment::tests::test_best_declared_platform_override_env_var"
    assert compare(passing(nunit, pixi), {nunit: "FAILED", pixi: "FAILED"}) == ([nunit, pixi], [], [])


def test_tests_that_differ_between_base_runs_are_ignored():
    first = passing("a::stable", "a::flaky")
    second = {"a::stable": "PASSED", "a::flaky": "FAILED"}
    unstable = unstable_keys(first, second)
    assert unstable == {"a::flaky"}
    assert compare(first, {"a::stable": "PASSED"}, unstable) == ([], [], [])


def test_a_check_records_every_test_result(tmp_path):
    env = Env(tmp_path)
    (result,) = env.check(env.patch({"notes.txt": "changed\n"}))
    tests = result.to_dict()["tests"]
    patched, base = stored_runs(tests)
    assert patched["notes::test_notes"] == "fail" and patched["calc::test_keep"] == "pass"
    assert len(base) == 2 and all(run["notes::test_notes"] == "pass" for run in base)
    assert base[0] == base[1] and tests["base_deltas"][1] == {}  # identical runs cost nothing
    assert tests["unstable"] == []


def test_stored_runs_restore_every_base_run_from_its_differences():
    now = {"a": "pass", "b": "fail", "new": "fail"}
    first = {"a": "pass", "b": "pass", "gone": "pass"}
    second = {"a": "skip", "b": "pass", "gone": "pass", "extra": "pass"}
    base = SuiteRun(first, "", True, 1.0, reruns=(second,), unstable=frozenset({"a"}))
    tests = json.loads(json.dumps(_tests(base, SuiteRun(now, "", True, 1.0))))  # as stored
    assert stored_runs(tests) == (now, [first, second])
    assert tests["unstable"] == ["a"]


def _exact_compare(base, now):
    """The comparison before stable keys: exact names. Kept to check that the two agree on names
    with nothing volatile in them."""
    passed = lambda s: "pass" in s.lower()  # noqa: E731
    failed = lambda s: "fail" in s.lower()  # noqa: E731
    regressed = sorted(t for t, s in base.items() if passed(s) and t in now and not passed(now[t]))
    vanished = sorted(t for t, s in base.items() if passed(s) and t not in now)
    new_failures = sorted(t for t, s in now.items() if t not in base and failed(s))
    return regressed, vanished, new_failures


def test_on_plain_names_compare_agrees_with_exact_matching_and_catches_every_change():
    import random

    rng = random.Random(7)
    statuses = ["PASSED", "FAILED", "SKIPPED"]
    for _ in range(2000):
        names = [f"pkg::mod{rng.randrange(5)}::test_{i}" for i in range(rng.randrange(1, 12))]
        base = {n: rng.choice(statuses) for n in names if rng.random() < 0.8}
        now = {n: rng.choice(statuses) for n in names + ["pkg::new::test_x"] if rng.random() < 0.8}
        assert compare(base, now) == _exact_compare(base, now)
        assert compare(base, base) == ([], [], [])
        for name, status in base.items():
            if "PASS" in status:
                # Any passing test that disappears or fails is caught.
                assert compare(base, {k: v for k, v in base.items() if k != name})[1] == [name]
                assert compare(base, {**base, name: "FAILED"})[0] == [name]
