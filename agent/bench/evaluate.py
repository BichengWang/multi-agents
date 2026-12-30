"""Hidden-test grading with SWE-bench-Live's official logic.

Ported (not re-invented) from ``evaluation/evaluation.py`` in microsoft/SWE-bench-Live at commit
``f04ca5c17493fea076b3ae0eee7d21916c074bda`` (2026-11-24) and the ``apply_patch`` / ``run_parser`` helpers of
microsoft/RepoLaunch at ``099857f37e87e7bf09a2baa1c78809518c485c53`` (both MIT). The official script
drives a Docker daemon through RepoLaunch; here the container steps run through the sandbox backend
(a Modal sandbox or a local Docker container started from the same instance image), and the logic
that grades test results is the same, with patch application checked separately:

1. apply ``test_patch``, then the candidate patch, with ``git apply --reject --whitespace=nowarn``
   (a failed apply does not stop the diagnostic run, as upstream);
2. run ``rebuild_cmds`` (if any), then ``test_cmds``, joined with `` ; `` in one shell session;
3. take the output of ``print_cmds`` as the test log (for the Python dataset, which has none, the
   tests run as ``bash run_test.sh > testlog.out 2>&1`` and the log is ``cat testlog.out``);
4. parse the log into ``{test: pass|fail|skip}`` with the instance's ``log_parser`` script (or the
   built-in pytest parser for ``pytest``);
5. resolved iff every ``PASS_TO_PASS`` test has a result and none failed, no ``FAIL_TO_PASS`` test
   failed, every ``FAIL_TO_PASS`` test passed, and the candidate patch applied, except for hunks rejected in
   files the hidden test patch changes (those files belong to the hidden tests). Hidden-test-patch
   failure or missing apply status is a grading error; any other rejected hunk is unresolved even
   if the tests pass.

Hidden fields (``test_patch``, ``FAIL_TO_PASS``, ``PASS_TO_PASS``, commands) exist only in the
grading sandbox and in this process; an agent never sees them. Dataset parser scripts are executed
in an isolated Python subprocess with an empty environment, not in the grading sandbox (not every
instance image has Python) and never with API keys in reach.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional

from agent.teams.types import ExecResult

from .dataset import BenchTask, GradingSpec
from .sandbox import SandboxBackend, SandboxExecTimeout, SandboxWorkspace

# The upstream commit whose verdict `grade` ports. Every record carries it, because upstream changes
# its rule: records without the field were graded at 62d0293, where a missing PASS_TO_PASS test
# did not fail the instance.
UPSTREAM_COMMIT = "f04ca5c17493fea076b3ae0eee7d21916c074bda"

# Upstream per-command timeout is 150 minutes.
TEST_TIMEOUT_S = 150 * 60

LOG_BEGIN = "<<<BENCH_TEST_LOG_BEGIN>>>"
APPLY_MARK = "[bench-apply]"

PARSER_TIMEOUT_S = 120

# ``python -I``: isolated mode; parser scripts see only the standard library.
_PARSER_RUNNER = r"""
import io, json, sys
payload = json.load(sys.stdin)
namespace = {}
real_stdout, real_stderr = sys.stdout, sys.stderr
sys.stdout = sys.stderr = io.StringIO()
try:
    exec(payload["script"], namespace)
    if "parser" not in namespace:
        raise NotImplementedError("Script must define 'parser' function")
    result = namespace["parser"](payload["log"]) or {}
finally:
    sys.stdout, sys.stderr = real_stdout, real_stderr
json.dump({str(k): str(v) for k, v in result.items()}, sys.stdout)
"""


class GradingError(RuntimeError):
    """Grading setup, parsing or sandbox failure; the pair is errored, not unresolved."""


class _TestStatus(Enum):
    FAILED = "FAILED"
    PASSED = "PASSED"
    SKIPPED = "SKIPPED"
    ERROR = "ERROR"
    XFAIL = "XFAIL"
    XPASS = "XPASS"


def parse_log_pytest(log: str) -> dict[str, str]:
    """Upstream ``parse_log_pytest``: ``{node id: status word}`` from the short test summary."""
    status: dict[str, str] = {}
    for line in log.split("\n"):
        if any(line.startswith(x.value) for x in _TestStatus):
            word, _, rest = line.partition(" ")
            test_id = _pytest_node_id(rest)
            # "SKIPPED [N] path:line: reason" is a summary line; [N] is not a test.
            if not test_id or (word == "SKIPPED" and re.fullmatch(r"\[\d+\]", test_id)):
                continue
            status[test_id] = word
    return status


def _pytest_node_id(rest: str) -> str:
    """The node id at the start of a summary line, after the status word. It ends at the first
    whitespace outside its ``[...]`` parameters, which may contain spaces and `` - ``. If the
    brackets never balance, the first token."""
    rest = rest.strip()
    depth = 0
    for i, ch in enumerate(rest):
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth = max(depth - 1, 0)
        elif ch.isspace() and depth == 0:
            return rest[:i]
    return rest if depth == 0 or not rest else rest.split()[0]


def _resolve_test_case(case: str, status: dict[str, str]) -> Optional[str]:
    """Upstream ``resolve_test_case``: the key in ``status`` for the expected id ``case``. Datasets
    built with the older parser list ids cut at the first space inside ``[...]``; such an id matches
    the full ids it starts if they all have the same status."""
    if case in status:
        return case
    if case.count("[") > case.count("]"):
        matches = [k for k in status if k.split(maxsplit=1)[0] == case]
        if matches and len({status[k] for k in matches}) == 1:
            return matches[0]
    return None


def default_pytest_parser(log: str) -> dict[str, str]:
    """Upstream ``default_pytest_parser``: normalise to ``pass`` / ``skip`` / ``fail``."""
    mapping = parse_log_pytest(log)
    for test, status in list(mapping.items()):
        if status.upper() == "XFAIL":
            mapping[test] = "pass"
        elif "pass" in status.lower():
            mapping[test] = "pass"
        elif "skip" in status.lower():
            mapping[test] = "skip"
        else:
            mapping[test] = "fail"
    return mapping


def run_log_parser(parser: str, log: str, *, timeout: float = PARSER_TIMEOUT_S) -> dict[str, str]:
    if parser.lower().strip() == "pytest":
        return default_pytest_parser(log)
    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-c", _PARSER_RUNNER],
            input=json.dumps({"script": parser, "log": log}).encode("utf-8", "surrogateescape"),
            capture_output=True,
            timeout=timeout,
            env={"PATH": os.defpath, "PYTHONIOENCODING": "utf-8"},
        )
    except subprocess.TimeoutExpired as exc:
        raise GradingError(f"log parser timed out after {timeout:g}s") from exc
    if proc.returncode != 0:
        raise GradingError(
            "log parser failed: " + proc.stderr.decode("utf-8", "replace").strip()[-1500:]
        )
    return json.loads(proc.stdout)


@dataclass
class GradeReport:
    resolved: bool
    fail_to_pass_success: list[str] = field(default_factory=list)
    fail_to_pass_failure: list[str] = field(default_factory=list)
    pass_to_pass_success: list[str] = field(default_factory=list)
    pass_to_pass_failure: list[str] = field(default_factory=list)
    # Expected tests that never appeared in the parsed log. Either kind fails the instance.
    fail_to_pass_missing: list[str] = field(default_factory=list)
    pass_to_pass_missing: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {
            "resolved": self.resolved,
            "FAIL_TO_PASS": {
                "success": self.fail_to_pass_success,
                "failure": self.fail_to_pass_failure,
                "missing": self.fail_to_pass_missing,
            },
            "PASS_TO_PASS": {
                "success": self.pass_to_pass_success,
                "failure": self.pass_to_pass_failure,
                "missing": self.pass_to_pass_missing,
            },
        }


def grade(
    status: dict[str, str], fail_to_pass: tuple[str, ...], pass_to_pass: tuple[str, ...]
) -> GradeReport:
    """Upstream ``run_instance`` verdict over a parsed ``{test: status}`` map."""
    f2p, p2p = set(fail_to_pass), set(pass_to_pass)
    keys = {t: _resolve_test_case(t, status) for t in f2p | p2p}

    def having(tests: set[str], word: str) -> list[str]:
        return sorted(t for t in tests if (k := keys[t]) is not None and word in status[k].lower())

    def missing(tests: set[str]) -> list[str]:
        return sorted(t for t in tests if keys[t] is None)

    report = GradeReport(
        resolved=False,
        fail_to_pass_success=having(f2p, "pass"),
        fail_to_pass_failure=having(f2p, "fail"),
        pass_to_pass_success=having(p2p, "pass"),
        pass_to_pass_failure=having(p2p, "fail"),
        fail_to_pass_missing=missing(f2p),
        pass_to_pass_missing=missing(p2p),
    )
    report.resolved = (
        not report.pass_to_pass_missing
        and not report.pass_to_pass_failure
        and not report.fail_to_pass_failure
        and len(report.fail_to_pass_success) == len(f2p)
    )
    return report


def build_eval_script(
    spec: GradingSpec, *, test_patch_path: Optional[str], patch_path: Optional[str],
    expected_commit: str = "",
) -> str:
    """The upstream command sequence as one interactive-bash script (shell state is shared).

    Without ``test_patch_path`` it runs the visible test suite only (the benchmark's ``check``)."""
    rebuild = " ; ".join(spec.rebuild_cmds)
    test_cmd = " ; ".join(spec.test_cmds)
    print_cmd = " ; ".join(spec.print_cmds)
    lines = [
        "cd /testbed",
        # Some images keep the project one level below /testbed.
        '[ -d .git ] || { g=$(find . -maxdepth 2 -mindepth 2 -type d -name .git -print -quit); '
        '[ -n "$g" ] && cd "${g%/.git}"; } ;',
    ]
    if expected_commit:
        lines.extend([
            f"expected={shlex.quote(expected_commit)}",
            "head=$(git rev-parse --verify HEAD) || exit 1",
            'if [[ "$head" != "$expected"* ]]; then',
            '  printf "sandbox is checked out at %s, expected %s\\n" "$head" "$expected" >&2',
            "  exit 1",
            "fi",
        ])
    if test_patch_path:
        lines.append(
            f"git apply --reject --whitespace=nowarn {test_patch_path}; "
            f'echo "{APPLY_MARK} test_patch exit=$?"'
        )
    if patch_path:
        lines.append(
            f"git apply --reject --whitespace=nowarn {patch_path}; "
            f'echo "{APPLY_MARK} patch exit=$?"'
        )
    lines.append("cd /testbed")
    if rebuild.strip():
        lines.append(rebuild)
    if not print_cmd.strip():
        # Python dataset: no print command; upstream wraps the test command this way.
        lines.append("cat > run_test.sh <<'BENCH_TEST_CMD'")
        lines.append(test_cmd)
        lines.append("BENCH_TEST_CMD")
        test_cmd = "bash run_test.sh > testlog.out 2>&1"
        print_cmd = "cat testlog.out"
    lines.append(test_cmd)
    lines.append(f'echo "{LOG_BEGIN}"')
    lines.append(print_cmd)
    return "\n".join(lines) + "\n"


@dataclass
class EvalResult:
    resolved: bool
    report: Optional[GradeReport] = None
    test_patch_applied: Optional[bool] = None
    patch_applied: Optional[bool] = None
    timed_out: bool = False
    empty_patch: bool = False
    duration_s: float = 0.0
    log: str = ""
    apply_log: str = ""
    patch_rejected_files: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {
            "resolved": self.resolved,
            "grader": UPSTREAM_COMMIT,
            "empty_patch": self.empty_patch,
            "timed_out": self.timed_out,
            "test_patch_applied": self.test_patch_applied,
            "patch_applied": self.patch_applied,
            "patch_rejected_files": self.patch_rejected_files,
            "apply_log": self.apply_log,
            "duration_s": round(self.duration_s, 3),
            "report": self.report.to_json() if self.report else None,
        }


# `git apply --reject` names each file it could not patch fully, or at all.
_REJECTED = re.compile(
    r"^(?:Applying patch (?P<a>\S+) with \d+ rejects?\.\.\."
    r"|error: (?P<b>\S+): (?:already exists in working directory|does not exist in index"
    r"|No such file or directory|patch does not apply))\r?$",
    re.MULTILINE,
)
_DIFF_FILES = re.compile(r"^diff --git a/(\S+) b/(\S+)\r?$", re.MULTILINE)


def rejected_files(apply_log: str) -> set[str]:
    """Files ``git apply --reject`` could not patch fully. The hidden test patch is applied first
    and must apply cleanly before a log is graded, so every rejection in a graded log belongs to
    the candidate patch."""
    return {m.group("a") or m.group("b") for m in _REJECTED.finditer(apply_log)}


def patch_counts(applied: bool, rejected: list[str], test_patch: str) -> bool:
    """Whether the candidate patch's application allows a resolved verdict.

    Hunks rejected in files the hidden test patch changes do not count against it: the hidden
    tests own those files (agents often add their own tests there), and upstream grades such a
    patch on the tests alone. A rejection anywhere else, or a failure that names no file, does.
    """
    if applied:
        return True
    owned = {path for pair in _DIFF_FILES.findall(test_patch) for path in pair}
    return bool(rejected) and set(rejected) <= owned


def _apply_results(output: str) -> dict[str, bool]:
    out: dict[str, bool] = {}
    for line in output.splitlines():
        if line.startswith(APPLY_MARK):
            name, _, code = line[len(APPLY_MARK) :].strip().partition(" exit=")
            out[name] = code.strip() == "0"
    return out


async def run_script(
    task: BenchTask, files: dict[str, str], script: str, *, backend: SandboxBackend, timeout_s: float
) -> Optional[ExecResult]:
    """Write ``files``, then run ``script`` in a fresh grading sandbox of ``task``'s instance image
    (unmodified image, no secrets). None if the script timed out."""
    workspace = await SandboxWorkspace.create(task.image, backend=backend, agent=False)
    try:
        for path, content in files.items():
            written = await workspace.exec(
                ["sh", "-c", f"cat > {path}"], stdin=content if content.endswith("\n") else content + "\n"
            )
            if written.exit_code != 0:
                raise GradingError(f"could not stage {path}: {written.stderr.strip()[-500:]}")
        try:
            return await workspace.exec(
                ["bash", "-ic", script], env={"TERM": "xterm-mono"}, timeout=timeout_s
            )
        except SandboxExecTimeout:
            return None
    finally:
        await workspace.close()


def split_log(run: ExecResult) -> tuple[str, str]:
    """(everything before the test log, the test log) of an evaluation script's output."""
    head, marker, log = run.stdout.partition(LOG_BEGIN)
    if not marker:
        raise GradingError(
            "evaluation script did not reach the test log: " + (run.stderr or run.stdout)[-1500:]
        )
    return head, log.lstrip("\r\n")


async def evaluate_patch(
    task: BenchTask,
    patch: str,
    *,
    backend: SandboxBackend,
    timeout_s: float = TEST_TIMEOUT_S,
) -> EvalResult:
    """Grade ``patch`` against ``task``'s hidden tests in a fresh sandbox of the instance image."""
    if not patch.strip():
        # Upstream counts an empty prediction as "empty patch" and never runs it.
        return EvalResult(resolved=False, empty_patch=True)
    spec = task.grading
    loop = asyncio.get_running_loop()
    started = loop.time()
    script = build_eval_script(
        spec, test_patch_path="/tmp/bench-test.diff", patch_path="/tmp/bench-pred.diff"
    )
    run = await run_script(
        task,
        {"/tmp/bench-test.diff": spec.test_patch, "/tmp/bench-pred.diff": patch},
        script,
        backend=backend,
        timeout_s=timeout_s,
    )
    if run is None:
        return EvalResult(
            resolved=False, timed_out=True, duration_s=loop.time() - started,
            log="evaluation timed out",
        )

    head, log = split_log(run)
    applied = _apply_results(head)
    apply_log = head + run.stderr
    missing = {"test_patch", "patch"} - applied.keys()
    if missing:
        raise GradingError(
            f"missing patch application status for {', '.join(sorted(missing))}: "
            + apply_log[-1500:]
        )
    if not applied["test_patch"]:
        raise GradingError("hidden test patch did not apply: " + apply_log[-1500:])
    status = await asyncio.to_thread(run_log_parser, spec.log_parser, log)
    report = grade(status, spec.fail_to_pass, spec.pass_to_pass)
    rejected = sorted(rejected_files(apply_log))
    return EvalResult(
        resolved=report.resolved and patch_counts(applied["patch"], rejected, spec.test_patch),
        report=report,
        test_patch_applied=applied.get("test_patch"),
        patch_applied=applied.get("patch"),
        patch_rejected_files=rejected,
        duration_s=loop.time() - started,
        log=log,
        apply_log=apply_log,
    )
