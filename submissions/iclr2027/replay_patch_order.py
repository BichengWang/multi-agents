"""Replay candidate/hidden patch conflicts on the pilot's recorded rejected files.

Run with: uv run --no-project --with pyarrow --with huggingface-hub python \
    submissions/iclr2027/replay_patch_order.py

The pinned MultiLang shards are cached by huggingface_hub. The Git source blobs
are fetched by immutable commit, verified against the candidate diff and kept in
memory. Only patch application is replayed. No project code is executed.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import subprocess
import tempfile
from collections import Counter
from functools import lru_cache
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import urlopen

import pyarrow.parquet as pq
from huggingface_hub import hf_hub_download

RECORDS = Path(__file__).resolve().parents[2] / "results/2026-10-haiku-pilot/results.jsonl.gz"
DATASET = "SWE-bench-Live/MultiLang"
REVISION = "3638632e8153a10ca422c1022bed79023084b5c9"


def hidden_patches(records):
    task_ids = {r["task_id"] for r in records}
    shards = sorted({r["language"] for r in records})
    tasks = {}
    for shard in shards:
        path = hf_hub_download(DATASET, f"data/{shard}-00000-of-00001.parquet",
                               repo_type="dataset", revision=REVISION)
        table = pq.read_table(path, columns=["instance_id", "base_commit", "test_patch"],
                              filters=[("instance_id", "in", task_ids)])
        tasks.update((row["instance_id"], row) for row in table.to_pylist())
    return tasks


@lru_cache(maxsize=None)
def read_blob(repo, commit, path):
    url = f"https://raw.githubusercontent.com/{repo}/{commit}/{quote(path)}"
    try:
        with urlopen(url, timeout=30) as response:
            return response.read()
    except HTTPError as error:
        if error.code == 404:
            return None
        raise


def verify_base(data, path, candidate):
    # The pilot stores full Git object IDs on its diff index lines, including
    # forty zeros for files the candidate creates.
    header = f"diff --git a/{path} b/{path}\n"
    section = candidate.split(header, 1)[1].split("\ndiff --git ", 1)[0]
    before = re.search(r"^index ([0-9a-f]{40})\.\.", section, re.MULTILINE)
    expected = "0" * 40
    if data is not None:
        expected = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
    if before is None or before[1] != expected:
        raise ValueError(f"base blob disagrees with the candidate's preimage for {path}")


def apply_file(directory, path, patch):
    return subprocess.run(
        ["git", "apply", "--reject", "--whitespace=nowarn", f"--include={path}", "-"],
        input=patch.encode(), cwd=directory, capture_output=True, env={**os.environ, "LC_ALL": "C"},
    )


def replay_file(path, base_contents, candidate, hidden):
    if Path(path).is_absolute() or ".." in Path(path).parts or any(c in path for c in "*?[]"):
        raise ValueError(f"expected a literal relative path: {path}")
    if f"diff --git a/{path} b/{path}\n" not in hidden:
        raise ValueError(f"hidden patch has no section for {path}")
    verify_base(base_contents, path, candidate)
    for hidden_first in (False, True):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory, path)
            target.parent.mkdir(parents=True, exist_ok=True)
            if base_contents is not None:
                target.write_bytes(base_contents)
            if hidden_first:
                apply_file(directory, path, hidden).check_returncode()
            applied = apply_file(directory, path, candidate)
            if hidden_first:
                diagnostic = applied.stderr.decode(errors="replace")
                if applied.returncode != 1 or not (
                    re.search(r"with \d+ rejects?\.\.\.", diagnostic)
                    or f"{path}: already exists in working directory" in diagnostic
                ):
                    raise ValueError(f"expected hunk rejection or file collision for {path}: {diagnostic}")
            else:
                applied.check_returncode()


def main():
    with gzip.open(RECORDS) as stream:
        final = [r for r in map(json.loads, stream) if r["error"] is None]
    if len({(r["task_id"], r["team"]) for r in final}) != len(final):
        raise ValueError("duplicate final outcome")
    rejected = [r for r in final if r["eval"]["patch_applied"] is False]
    tasks = hidden_patches(rejected)
    occurrences = 0
    missing = set()
    by_arm = Counter()
    for record in rejected:
        task = tasks[record["task_id"]]
        commit = record["base_commit"]
        if record["patch_redacted"] or commit != record["image_head"] or commit != task["base_commit"]:
            raise ValueError(f"record cannot be replayed: {record['task_id']}")
        paths = record["eval"]["patch_rejected_files"]
        if not paths:
            raise ValueError(f"missing rejection paths: {record['task_id']}")
        for path in paths:
            key = (record["repo"], commit, path)
            data = read_blob(*key)
            if data is None:
                missing.add(key)
            replay_file(path, data, record["patch"], task["test_patch"])
            occurrences += 1
        by_arm[record["team"].split(":")[0]] += 1
    print(f"{len(final)} final submissions, {len(rejected)} rejected submissions, {len(tasks)} tasks")
    print(f"{occurrences} submission-file pairs, {read_blob.cache_info().currsize} distinct base paths "
          f"({len(missing)} absent at base)")
    print("Each candidate file patch applied cleanly to its base and failed after the hidden edit.")
    print("Rejected submissions by arm:", dict(sorted(by_arm.items())))


if __name__ == "__main__":
    main()
