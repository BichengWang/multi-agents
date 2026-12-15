"""The task's own test suite as a benchmark team's ``check`` reviewer or judge.

A team spec with ``reviewer=check`` or ``judge=check`` gets, per task, a check that runs the task's
rebuild and test commands (``rebuild_cmds`` / ``test_cmds`` / ``print_cmds``: whole-suite commands
that name no hidden test) on the visible repository, **without** the hidden test patch, in a clean
sandbox of the instance image (no secrets, as in grading), and parses the log with the task's own
parser. Exit codes are not used: many ``test_cmds`` pipe through ``tee``.

A patch passes iff it applies and introduces no failure against the base commit: every test that
passed there still passes (a test that no longer runs, e.g. because the build broke, counts as
failing) and no new test fails. Tests that failed or were skipped at the base commit are ignored,
even if they now fail. The base commit's results are computed once per task and shared by every
team in the run; the first check runs them alongside the candidate.

Tests are matched by name, and the names left unmatched on either side by a *stable key*: many
suites put values in test names that change on every run (nunit's random arguments, per-run GUIDs,
cargo build hashes, doctest line numbers). ``stable_key`` replaces GUIDs and hashes and drops what
is inside parentheses that hold arguments, so a renamed case finds its counterpart; unmatched names
are compared by their counts per key, so a removed case or a renamed case that now fails is still
caught. A case whose arguments changed, with the count unchanged and nothing newly failing, is not.
The base commit runs twice (``baseline_runs``): a name whose status differs between the runs, or
that only some runs report, is unstable and left out, and so is a key whose renamed cases differ in
count between the runs. Every check records the full per-test results (``CheckResult.tests``).

Agents see the check's summary and the tail of its log: the same output running the project's tests
themselves would give. They never see the hidden tests, ``FAIL_TO_PASS`` / ``PASS_TO_PASS`` or the
grader's output.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Collection
from collections import defaultdict
from dataclasses import dataclass, field, replace
from functools import lru_cache
from typing import Optional

from agent.teams.harnesses.check import TAIL_CHARS, Check, CheckResult, tail
from agent.teams.types import Workspace

from .dataset import BenchTask
from .evaluate import GradingError, _apply_results, build_eval_script, run_log_parser, run_script, split_log
from .sandbox import SandboxBackend

SUITE_CHECK = "the project's test suite (no new failures against the base commit)"
CHECK_TIMEOUT_S = 3600.0
MAX_NAMES = 20
logger = logging.getLogger(__name__)
BASELINE_RUNS = 2
PATCH_PATH = "/tmp/bench-pred.diff"


class SuiteTimeout(GradingError):
    """The baseline suite exceeded its time limit."""


@dataclass
class SuiteRun:
    status: dict[str, str]
    log: str
    applied: bool
    duration_s: float
    timed_out: bool = False
    # Base commit only: the other runs' results; the names and the keys that differed between the
    # runs (see ``unstable``); how many runs were attempted (fewer reruns than ``runs - 1`` means
    # some failed).
    reruns: tuple[dict[str, str], ...] = ()
    unstable_names: frozenset[str] = field(default_factory=frozenset)
    unstable_keys: frozenset[str] = field(default_factory=frozenset)
    runs: int = 1


_GUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
# 16+ lowercase hex characters with at least one digit and one letter, standing alone: cargo's
# 16-character metadata hashes (`unroll-9aac0c5bc11da85b`), the only kind found in the stored runs.
# Shorter hex runs are left alone: `test_decode_cafe1234` is a name, not a build artifact.
_HASH = re.compile(r"(?<![0-9A-Za-z])(?=[0-9a-f]*[0-9])(?=[0-9a-f]*[a-f])[0-9a-f]{16,}(?![0-9A-Za-z])")
# Innermost parentheses. They are dropped when they hold arguments (a digit, a quote or a comma:
# parameter lists, doctest `(line N)`), and kept when they hold a name, as JUnit 4's
# `test(com.pkg.Class)` and unittest's `test_x (app.tests.A)` do.
_PARENS = re.compile(r"\(([^()]*)\)")
_ARGUMENTS = re.compile(r"[0-9\"',\x00]")
_HOLE, _OPEN, _CLOSE = "\x00", "\x01", "\x02"


@lru_cache(maxsize=1 << 17)
def stable_key(name: str) -> str:
    """``name`` with what changes between runs replaced: GUIDs, hex hashes, and argument lists in
    parentheses. Argument lists go whole, not just their numbers: nunit draws random enum
    arguments too (``RandomTest(171,0.10d,Field)``), so even the count of cases per enum value
    changes from run to run; doctest ``(line N)`` moves when a patch edits the file."""

    def one(match: re.Match[str]) -> str:
        inner = match.group(1)
        return _HOLE if _ARGUMENTS.search(inner) else _OPEN + inner + _CLOSE

    key = _GUID.sub("<guid>", name)
    while True:  # innermost first; a dropped inner list makes its outer pair an argument list
        replaced = _PARENS.sub(one, key)
        if replaced == key:
            break
        key = replaced
    key = _HASH.sub("<hash>", key)
    return key.replace(_HOLE, "(…)").replace(_OPEN, "(").replace(_CLOSE, ")")


def _tally(status: dict[str, str]) -> dict[str, tuple[int, int, int]]:
    """Per stable key: (cases, passed, failed)."""
    out: dict[str, tuple[int, int, int]] = {}
    for name, s in status.items():
        key = stable_key(name)
        cases, passed, failed = out.get(key, (0, 0, 0))
        out[key] = (cases + 1, passed + _passed(s), failed + _failed(s))
    return out


def unstable(*runs: dict[str, str]) -> tuple[frozenset[str], frozenset[str]]:
    """(names, keys) that differ between runs of the same commit. A key differs if the names under
    it that not every run reports (renamed cases) have different counts or statuses; a name differs
    if every run reports it with different statuses, or if it is a renamed case under such a key.
    A renamed case whose key holds steady is not unstable: count matching in ``compare`` handles it,
    so deleting it is still caught. A flaky case among names every run reports leaves the rest of
    its key in the comparison."""
    if len(runs) < 2:
        return frozenset(), frozenset()
    common = set(runs[0]).intersection(*runs[1:])
    tallies = [_tally({n: s for n, s in r.items() if n not in common}) for r in runs]
    keys = {k for k in set().union(*tallies) if len({t.get(k) for t in tallies}) > 1}
    names = {n for n in common if len({r[n] for r in runs}) > 1}
    names |= {n for r in runs for n in r if n not in common and stable_key(n) in keys}
    return frozenset(names), frozenset(keys)


def _passed(status: str) -> bool:
    return "pass" in status.lower()


def _failed(status: str) -> bool:
    return "fail" in status.lower()


def compare(
    base: dict[str, str],
    now: dict[str, str],
    ignore: Collection[str] = (),
    ignore_keys: Collection[str] = (),
) -> tuple[list[str], list[str], list[str]]:
    """Names of (tests that passed at the base commit and now fail, ... that no longer run, new
    tests that fail). A name on both sides is compared directly. The names left over on either side
    are grouped by stable key, so a test renamed by a volatile token meets its counterpart; per key,
    fewer passes than at the base commit is a regression if more cases ran without passing than did
    there (failed or skipped), else the missing passes no longer run, and with no passes lost,
    failures beyond the base commit's non-passing cases are new failures (a skipped case renamed
    into a failing one counts as the same case). Names in ``ignore`` and leftover names under keys
    in ``ignore_keys`` (unstable at the base commit) are skipped. When no leftover names share a
    key, this is exact-name matching."""
    regressed: list[str] = []
    vanished: list[str] = []
    new_failures: list[str] = []
    left_base: dict[str, list[str]] = defaultdict(list)
    left_now: dict[str, list[str]] = defaultdict(list)
    for name, status in base.items():
        if name in ignore:
            continue
        if name not in now:
            key = stable_key(name)
            if key not in ignore_keys:
                left_base[key].append(name)
        elif _passed(status) and not _passed(now[name]):
            regressed.append(name)
    for name in now.keys() - base.keys():
        key = stable_key(name)
        if name not in ignore and key not in ignore_keys:
            left_now[key].append(name)
    for key in left_base.keys() | left_now.keys():
        b, n = left_base.get(key, []), left_now.get(key, [])
        b_passed = sorted(x for x in b if _passed(base[x]))
        b_not_passed = len(b) - len(b_passed)
        n_passed = sum(_passed(now[x]) for x in n)
        n_not_passed = sorted(x for x in n if not _passed(now[x]))
        if n_passed < len(b_passed):
            newly_not_passed = len(n_not_passed) - b_not_passed
            if newly_not_passed > 0:
                # The renamed cases that ran without passing; failures first, as they say most.
                failing = [x for x in n_not_passed if _failed(now[x])]
                regressed += failing or n_not_passed
                # Passes lost beyond those cases no longer ran.
                vanished += b_passed[: len(b_passed) - n_passed - newly_not_passed]
            else:
                vanished += b_passed[: len(b_passed) - n_passed]
        else:
            failing = [x for x in n_not_passed if _failed(now[x])]
            if len(failing) > b_not_passed:
                new_failures += failing
    return sorted(regressed), sorted(vanished), sorted(new_failures)


def _names(label: str, tests: list[str]) -> str:
    shown = ", ".join(tests[:MAX_NAMES])
    more = f" (and {len(tests) - MAX_NAMES} more)" if len(tests) > MAX_NAMES else ""
    return f"{label}: {shown}{more}\n"


def summarize(base: SuiteRun, now: SuiteRun) -> tuple[bool, str]:
    """The verdict and the summary shown to the agents."""
    if not now.applied:
        return False, "The patch did not apply to a clean checkout of the base commit.\n"
    regressed, vanished, new_failures = compare(
        base.status, now.status, base.unstable_names, base.unstable_keys
    )
    counts: dict[str, int] = {}
    for s in now.status.values():
        key = "passed" if _passed(s) else "failed" if _failed(s) else "skipped"
        counts[key] = counts.get(key, 0) + 1
    text = (
        f"{len(now.status)} tests ran: {counts.get('passed', 0)} passed, {counts.get('failed', 0)} "
        f"failed, {counts.get('skipped', 0)} skipped. Against the base commit: {len(regressed)} "
        f"newly failing, {len(vanished)} no longer run, {len(new_failures)} new tests failing.\n"
    )
    attempted = base.runs
    finished = 1 + len(base.reruns)
    if base.unstable_names or base.unstable_keys:
        flaky = sum(1 for n in base.unstable_names if n in base.status)  # as named in the first run
        groups = f" and {len(base.unstable_keys)} groups of renamed cases" if base.unstable_keys else ""
        text += (
            f"{flaky} tests{groups} gave different results across {finished} runs of the base "
            "commit and are ignored.\n"
        )
    if finished < attempted:
        text += (
            f"Only {finished} of {attempted} runs of the base commit finished, so tests that change "
            "from run to run may be reported below.\n"
        )
    if regressed:
        text += _names("Passed at the base commit, now fail", regressed)
    if vanished:
        text += _names("Passed at the base commit, no longer run (does it still build?)", vanished)
    if new_failures:
        text += _names("New tests that fail", new_failures)
    return not (regressed or vanished or new_failures), text


class SuiteChecks:
    """Builds the per-task suite check and caches each task's base-commit results."""

    def __init__(
        self, backend: SandboxBackend, *, timeout_s: float = CHECK_TIMEOUT_S, baseline_runs: int = BASELINE_RUNS
    ) -> None:
        self.backend = backend
        self.timeout_s = timeout_s
        self.baseline_runs = max(1, baseline_runs)
        self._baselines: dict[str, asyncio.Future[SuiteRun]] = {}

    def for_task(self, task: BenchTask) -> Check:
        async def evaluate(workspace: Workspace, patch: str) -> CheckResult:
            return await self.check(task, patch)

        return Check(SUITE_CHECK, self.timeout_s, evaluate=evaluate)

    async def check(self, task: BenchTask, patch: str) -> CheckResult:
        loop = asyncio.get_running_loop()
        started = loop.time()
        base, now = await asyncio.gather(
            self.baseline(task), self.run(task, patch), return_exceptions=True
        )
        if isinstance(base, BaseException):
            raise base
        if isinstance(now, BaseException):
            raise now
        duration = loop.time() - started
        if base.timed_out:
            raise SuiteTimeout(f"the base commit's test suite timed out after {self.timeout_s:g}s")
        if not base.status:
            raise GradingError("the base commit's test suite reported no test results")
        if now.timed_out:
            text = f"[the test suite timed out after {self.timeout_s:g}s]"
            return CheckResult(SUITE_CHECK, False, None, text, duration, tests=_tests(base, now))
        passed, summary = await asyncio.to_thread(summarize, base, now)
        room = max(TAIL_CHARS - len(summary), 1000)
        output = summary + "\nLog (tail):\n" + tail(now.log, room)
        return CheckResult(SUITE_CHECK, passed, 0 if passed else 1, output, duration, tests=_tests(base, now))

    async def baseline(self, task: BenchTask) -> SuiteRun:
        """The base commit's results, computed once per task (``baseline_runs`` runs); a failed
        computation is retried by the next call."""
        job = self._baselines.get(task.task_id)
        if job is None or (job.done() and (job.cancelled() or job.exception() is not None)):
            job = asyncio.ensure_future(self._run_baseline(task))
            self._baselines[task.task_id] = job
        # Shielded: one team's cancellation must not cancel the run other teams wait for.
        return await asyncio.shield(job)

    async def _run_baseline(self, task: BenchTask) -> SuiteRun:
        """The base commit ``baseline_runs`` times at once. The first run that finished with results
        is the reference; the others that did are reruns, and keys whose counts differ between them
        are unstable. A run that failed, timed out or reported nothing is dropped; if none is left,
        the first failure is raised, else the first run is returned as it is (timed out or empty)."""
        results = await asyncio.gather(
            *(self.run(task, "") for _ in range(self.baseline_runs)), return_exceptions=True
        )
        good = [r for r in results if isinstance(r, SuiteRun) and not r.timed_out and r.status]
        errors = [r for r in results if isinstance(r, BaseException)]
        if not good:
            # A timeout is cached as before (every check then reports it); only errors are retried.
            timed_out = [r for r in results if isinstance(r, SuiteRun) and r.timed_out]
            if timed_out or not errors:
                return timed_out[0] if timed_out else results[0]  # type: ignore[return-value]
            raise errors[0]
        for exc in errors:
            logger.warning("%s: a base-commit run failed and was dropped: %r", task.task_id, exc)
        first, others = good[0], good[1:]
        reruns = tuple(r.status for r in others)
        names, keys = await asyncio.to_thread(unstable, first.status, *reruns)
        return replace(
            first, reruns=reruns, unstable_names=names, unstable_keys=keys, runs=self.baseline_runs
        )

    async def run(self, task: BenchTask, patch: str) -> SuiteRun:
        """The visible test suite with ``patch`` applied (none for the base commit)."""
        loop = asyncio.get_running_loop()
        started = loop.time()
        files = {PATCH_PATH: patch} if patch.strip() else {}
        script = build_eval_script(
            task.grading, test_patch_path=None, patch_path=PATCH_PATH if files else None,
            expected_commit=task.base_commit if self.backend.config.check_base_commit else "",
        )
        result = await run_script(task, files, script, backend=self.backend, timeout_s=self.timeout_s)
        if result is None:
            return SuiteRun({}, "", True, loop.time() - started, timed_out=True)
        head, log = split_log(result)
        applied = _apply_results(head).get("patch", False) if files else True
        status = await asyncio.to_thread(run_log_parser, task.grading.log_parser, log)
        return SuiteRun(status, log, applied, loop.time() - started)


def _delta(old: dict[str, str], new: dict[str, str]) -> dict[str, Optional[str]]:
    """What changes ``old`` into ``new``: changed or added names with their status, removed ones
    with ``None``."""
    return {k: new.get(k) for k in sorted(old.keys() | new.keys()) if old.get(k) != new.get(k)}


def _apply(old: dict[str, str], delta: dict[str, Optional[str]]) -> dict[str, str]:
    out = dict(old)
    for name, status in delta.items():
        if status is None:
            out.pop(name, None)
        else:
            out[name] = status
    return out


def _tests(base: SuiteRun, now: SuiteRun) -> dict:
    """``CheckResult.tests``: the patched run in full; each base-commit run as its difference from
    the run before it (the first from the patched run), since the runs mostly agree and a large
    suite has tens of thousands of tests. ``stored_runs`` restores them."""
    runs = [now.status, base.status, *base.reruns]
    return {
        "patched": now.status,
        "base_deltas": [_delta(a, b) for a, b in zip(runs, runs[1:])],
        "unstable_names": sorted(base.unstable_names),
        "unstable_keys": sorted(base.unstable_keys),
    }


def stored_runs(tests: dict) -> tuple[dict[str, str], list[dict[str, str]]]:
    """(patched run, base-commit runs) from a record's ``check.tests``."""
    runs = [tests["patched"]]
    for delta in tests["base_deltas"]:
        runs.append(_apply(runs[-1], delta))
    return runs[0], runs[1:]
