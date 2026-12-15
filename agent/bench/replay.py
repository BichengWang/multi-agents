"""Replay visible tests on benchmark submissions with existing hidden grades."""

from __future__ import annotations

import asyncio
import fcntl
import json
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent.teams.harnesses.check import CheckResult
from agent.workflows.concurrency import map_concurrently

from .candidates import patch_sha256
from .check import SUITE_CHECK, SuiteTimeout
from .dataset import BenchTask
from .redact import Redactor
from .run import load_records

REPLAY_FILE = "replay-checks.jsonl"
# Earlier cache rows did not verify the grading sandbox's checkout.
VISIBLE_RULE = "no-new-visible-test-failures-v2"


def replay_submissions(
    records: Sequence[dict[str, Any]],
    *,
    teams: Sequence[str] = (),
    instance_ids: Sequence[str] = (),
) -> dict[tuple[str, str], list[dict[str, Any]]]:
    """Group the latest hidden-graded submissions by task and patch hash."""
    latest = {}
    for record in records:
        if not isinstance(record.get("resolved"), bool) or record.get("error"):
            continue
        task_id, team = record["task_id"], record["team"]
        if (not teams or team in teams) and (not instance_ids or task_id in instance_ids):
            latest[task_id, team] = record
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for (task_id, _), record in sorted(latest.items()):
        patch = record.get("patch") or ""
        if patch.strip() and not record.get("patch_redacted"):
            grouped.setdefault((task_id, patch_sha256(patch)), []).append(record)
    return grouped


@dataclass
class ReplaySummary:
    attempted: int = 0
    reused: int = 0
    no_task: list[str] = field(default_factory=list)
    outcomes: Counter[tuple[str, bool]] = field(default_factory=Counter)
    check_seconds: float = 0.0

    def render(self) -> str:
        lines = [
            f"Unique patches checked: {self.attempted}; reused: {self.reused}; "
            f"summed check time (including reused): {self.check_seconds:.1f}s",
            "",
            "| Visible check | Hidden resolved | Hidden unresolved | Hidden resolve rate |",
            "|---|---:|---:|---:|",
        ]
        for status in ("passed", "failed", "timed_out", "error"):
            resolved = self.outcomes[status, True]
            unresolved = self.outcomes[status, False]
            total = resolved + unresolved
            rate = f"{resolved / total:.1%}" if total else "—"
            lines.append(f"| {status} | {resolved} | {unresolved} | {rate} |")
        return "\n".join(lines)


async def replay_checks(
    out_dir: Path,
    submissions: dict[tuple[str, str], list[dict[str, Any]]],
    tasks: Sequence[BenchTask],
    *,
    check: Callable[[BenchTask, str], Awaitable[CheckResult]],
    environment: dict[str, Any],
    concurrency: int = 4,
    redactor: Redactor | None = None,
) -> ReplaySummary:
    """Append one check per unique patch; reuse verdicts from the same environment on resume."""
    summary = ReplaySummary()
    by_id = {task.task_id: task for task in tasks}
    summary.no_task = sorted({task_id for task_id, _ in submissions if task_id not in by_id})
    redactor = redactor or Redactor()
    path = out_dir / REPLAY_FILE
    with path.open("a", encoding="utf-8") as ledger:
        try:
            fcntl.flock(ledger, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError(f"another replay is writing {path}") from exc
        previous = {
            (row["task_id"], row["patch_sha256"]): row
            for row in load_records(path, repair_tail=True)
            if row.get("environment") == environment and row.get("rule") == VISIBLE_RULE
        }
        jobs = []

        def append(row: dict[str, Any]) -> None:
            ledger.write(json.dumps(redactor.obj(row), ensure_ascii=True) + "\n")
            ledger.flush()

        def count(row: dict[str, Any], records: list[dict[str, Any]]) -> None:
            summary.check_seconds += row["duration_s"]
            for record in records:
                summary.outcomes[row["status"], record["resolved"]] += 1

        for key, records in submissions.items():
            task_id, digest = key
            if task_id not in by_id:
                continue
            task = by_id[task_id]
            if any(r.get("base_commit") and r["base_commit"] != task.base_commit for r in records):
                raise ValueError(f"{task_id}: stored base commit differs from the dataset task")
            spec = task.grading
            suite_hash = patch_sha256(json.dumps(
                [spec.rebuild_cmds, spec.test_cmds, spec.print_cmds, spec.log_parser]
            ))
            row = previous.get(key)
            same_suite = (
                row is not None and row["image"] == task.image
                and row["base_commit"] == task.base_commit
                and row.get("suite_sha256") == suite_hash
            )
            associations = {s["team"]: s for s in row["submissions"]} if same_suite else {}
            for record in records:
                associations[record["team"]] = {
                    "team": record["team"],
                    "resolved": record["resolved"],
                    "regraded": (record.get("eval") or {}).get("regraded"),
                }
            related = [associations[team] for team in sorted(associations)]
            if same_suite and row["status"] != "error":
                if related != row["submissions"]:
                    append({**row, "submissions": related})
                summary.reused += 1
                count(row, records)
            else:
                jobs.append((task, digest, suite_hash, records, related))

        async def replay(
            job: tuple[BenchTask, str, str, list[dict[str, Any]], list[dict[str, Any]]],
        ) -> None:
            task, digest, suite_hash, records, related = job
            loop = asyncio.get_running_loop()
            start = loop.time()
            row: dict[str, Any] = {
                "task_id": task.task_id,
                "patch_sha256": digest,
                "suite_sha256": suite_hash,
                "image": task.image,
                "base_commit": task.base_commit,
                "environment": environment,
                "rule": VISIBLE_RULE,
                "command": SUITE_CHECK,
                "output_tail": "",
                "error": None,
                "submissions": related,
            }
            try:
                result = await check(task, records[0]["patch"])
                row["status"] = (
                    "timed_out" if result.exit_code is None else "passed" if result.passed else "failed"
                )
                row["output_tail"] = result.output_tail
                if result.tests is not None:
                    row["tests"] = result.tests
            except SuiteTimeout as exc:
                row["status"] = "timed_out"
                row["output_tail"] = str(exc)
            except Exception as exc:
                row["status"] = "error"
                row["error"] = f"{type(exc).__name__}: {exc}"[:2000]
            row["duration_s"] = loop.time() - start
            append(row)
            summary.attempted += 1
            count(row, records)

        await map_concurrently(jobs, replay, max_concurrency=concurrency)
    return summary
