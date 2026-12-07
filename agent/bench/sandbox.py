"""Sandbox implementation of the ``Workspace`` contract, on Modal or a local Docker daemon.

Agent workspaces run in the instance's own Docker image (the exact environment the dataset's tests
were validated in) extended with a pinned Node.js and the ``claude`` / ``codex`` CLIs. API keys come
from a Modal Secret (``ModalBackend``) or the host environment (``DockerBackend`` in
``docker_backend.py``). Grading uses the plain instance image with no CLIs and no secrets.

Semantics match ``agent.teams.worktree.LocalWorktree``:

* ``diff`` is everything since the workspace was created (commits, edits, new files; ``.gitignore``
  honoured, untracked ``GENERATED_FILES`` left out), computed with a throwaway git index,
  binary-safe (``--binary --full-index``);
* ``apply`` is ``git apply --binary``;
* ``fork`` is an independent sandbox from the same image, at its pristine state;
* ``close`` first copies the agent CLIs' session transcripts out of an agent sandbox into
  ``transcripts`` (shared with its forks), best effort within ``TRANSCRIPT_TIMEOUT_S``: a failed
  copy only loses the transcripts. ``abandon`` (the pair is being cancelled) skips the copy for the
  workspace and its forks.

The baseline for ``diff`` is a tree object captured right after the sandbox starts, not ``HEAD``:
instance images carry build output and sometimes tracked-file changes from environment setup, and
those must not show up in the agent's patch.

Nothing here is executed against Modal or Docker in the offline test-suite; the tests drive the
same code through a fake Modal client that runs commands in a local temporary git repository.
"""

from __future__ import annotations

import asyncio
import base64
import importlib
import inspect
import logging
import math
import re
import warnings
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Optional, Protocol

from agent.teams.types import GENERATED_FILES, ExecResult

from .redact import Redactor

# Pinned toolchain baked into the derived image. Bump deliberately; the Modal image cache key
# includes these strings, so a bump rebuilds every instance image once.
NODE_VERSION = "24.21.0"
CLAUDE_CODE_VERSION = "2.1.310"
CODEX_VERSION = "0.162.1"

SECRET_HELP = (
    "Create the Modal Secret once with the keys your teams need, e.g.\n"
    "  modal secret create multi-agents-bench ANTHROPIC_API_KEY=... CODEX_API_KEY=... "
    "[OPENROUTER_API_KEY=...]"
)


class SandboxExecTimeout(TimeoutError):
    """``Workspace.exec`` exceeded its timeout; the remote process was killed by Modal."""

    def __init__(self, argv: Sequence[str], timeout: float) -> None:
        super().__init__(f"command timed out after {timeout:g}s: {' '.join(argv[:3])}")
        self.argv = list(argv)
        self.timeout = timeout


class SandboxError(RuntimeError):
    """Sandbox creation, setup or a workspace git operation failed."""


@dataclass(frozen=True)
class SandboxConfig:
    app_name: str = "multi-agents-bench"
    # Modal Secret injected into agent sandboxes (never into grading sandboxes).
    secret_name: str = "multi-agents-bench"
    # Keys that must exist in the secret; Modal fails fast and names the missing ones.
    secret_keys: tuple[str, ...] = ()
    # Optional Modal Secret with REGISTRY_USERNAME / REGISTRY_PASSWORD for Docker Hub pulls.
    registry_secret_name: Optional[str] = None
    # Dataset-recommended resources are 4 CPUs / 16 GB (some C++ repos need more). Modal counts
    # physical cores (2 vCPU each), so 2.0 cores is the 4 CPUs.
    cpu: float = 2.0
    memory_mb: int = 16384
    # Maximum sandbox lifetime (Modal allows up to 24 h).
    lifetime_s: int = 4 * 3600
    # Applied when a caller passes no timeout, so a hung command can never run unbounded.
    default_exec_timeout_s: float = 2 * 3600
    # Only for instance images without Python on PATH, if Modal rejects them as-is.
    add_python: Optional[str] = None
    # Strip refs, remotes, reflogs and unreachable objects so the fix commit cannot be read from
    # git history inside the image.
    isolate_history: bool = True
    # Refuse images whose checked-out commit is not the task's base_commit (a dataset/image
    # mismatch would otherwise be graded silently).
    check_base_commit: bool = True
    node_version: str = NODE_VERSION
    claude_code_version: str = CLAUDE_CODE_VERSION
    codex_version: str = CODEX_VERSION
    # Extra environment for every process in agent sandboxes. IS_SANDBOX=1 lets Claude Code run
    # with permissions bypassed as root.
    env: dict[str, str] = field(default_factory=dict)
    # Copy the agent CLIs' session transcripts out of each agent sandbox before it is terminated.
    keep_transcripts: bool = True


_SANDBOX_ENV = {
    "IS_SANDBOX": "1",
    "CI": "1",
    "GIT_TERMINAL_PROMPT": "0",
    "TERM": "dumb",
    "NO_COLOR": "1",
    "DEBIAN_FRONTEND": "noninteractive",
    "PAGER": "cat",
    "GIT_PAGER": "cat",
}

_INSTALL_TOOLS = r"""
set -eu
NODE=__NODE__
NODE_DIR=/opt/node-v$NODE-linux-x64
have() { command -v "$1" >/dev/null 2>&1; }
if ! have curl && ! have wget; then
  if have apt-get; then
    apt-get update -qq && apt-get install -y -qq --no-install-recommends curl ca-certificates
  elif have apk; then
    apk add --no-cache curl ca-certificates
  elif have dnf; then
    dnf install -y curl ca-certificates
  elif have yum; then
    yum install -y curl ca-certificates
  else
    echo "no curl/wget and no known package manager" >&2; exit 1
  fi
fi
fetch() { if have curl; then curl -fsSL "$1" -o "$2"; else wget -q -O "$2" "$1"; fi; }
cd /tmp
fetch "https://nodejs.org/dist/v$NODE/node-v$NODE-linux-x64.tar.gz" "node-v$NODE-linux-x64.tar.gz"
fetch "https://nodejs.org/dist/v$NODE/SHASUMS256.txt" SHASUMS256.txt
grep " node-v$NODE-linux-x64.tar.gz\$" SHASUMS256.txt | sha256sum -c -
tar -xzf "node-v$NODE-linux-x64.tar.gz" -C /opt
rm -f "node-v$NODE-linux-x64.tar.gz" SHASUMS256.txt
for b in node npm npx; do ln -sf "$NODE_DIR/bin/$b" /usr/local/bin/$b; done
npm install -g --no-audit --no-fund \
  "@anthropic-ai/claude-code@__CLAUDE__" "@openai/codex@__CODEX__"
npm cache clean --force >/dev/null 2>&1 || true
for b in claude codex; do ln -sf "$NODE_DIR/bin/$b" /usr/local/bin/$b; done
node --version && claude --version && codex --version
"""


def install_script(config: SandboxConfig) -> str:
    return (
        _INSTALL_TOOLS.replace("__NODE__", config.node_version)
        .replace("__CLAUDE__", config.claude_code_version)
        .replace("__CODEX__", config.codex_version)
    )


# Finds the git root (some images keep the repository one level below /testbed), optionally
# removes everything that could reveal the fix, then records the baseline tree for `diff`.
_SETUP = r"""
set -e
git config --global --add safe.directory '*'
git config --global user.email "bench@localhost"
git config --global user.name "bench"
# No background gc/maintenance: it can prune objects while `diff` is staging a throwaway index.
git config --global gc.auto 0
git config --global maintenance.auto false
cd /testbed
if [ ! -d .git ]; then
  g=$(find . -maxdepth 2 -mindepth 2 -type d -name .git -print -quit)
  if [ -n "$g" ]; then cd "${g%/.git}"; fi
fi
git rev-parse --is-inside-work-tree >/dev/null
ROOT=$(pwd -P)
GITDIR=$(git rev-parse --absolute-git-dir)
HEAD_SHA=$(git rev-parse HEAD)
if [ "$1" = 1 ]; then
  git update-ref --no-deref HEAD "$HEAD_SHA"
  git for-each-ref --format='%(refname)' | while read -r ref; do git update-ref -d "$ref"; done
  for r in $(git remote); do git remote remove "$r"; done
  rm -f "$GITDIR/ORIG_HEAD" "$GITDIR/FETCH_HEAD"
  git reflog expire --expire=now --all
  # No `|| true`: if the fix objects cannot be pruned the pair must error, not leak silently.
  git gc --prune=now --quiet
fi
# Files untracked-but-not-ignored in the image (build output, generated reports) are baseline
# state, not the agent's work: they stay out of the baseline tree and out of every diff.
git ls-files --others --exclude-standard -z > "$GITDIR/bench-untracked"
IDX="$GITDIR/bench-base-index"
rm -f "$IDX"
GIT_INDEX_FILE="$IDX" git read-tree HEAD
GIT_INDEX_FILE="$IDX" git add --all
if [ -s "$GITDIR/bench-untracked" ]; then
  GIT_INDEX_FILE="$IDX" git update-index --force-remove -z --stdin < "$GITDIR/bench-untracked"
fi
TREE=$(GIT_INDEX_FILE="$IDX" git write-tree)
rm -f "$IDX"
echo "BENCH_ROOT=$ROOT"
echo "BENCH_HEAD=$HEAD_SHA"
echo "BENCH_TREE=$TREE"
"""

# $1 is the baseline tree; the remaining arguments are `--exclude=<GENERATED_FILES pattern>`.
_DIFF = r"""
set -e
TREE=$1
shift
GITDIR=$(git rev-parse --absolute-git-dir)
IDX="$GITDIR/bench-diff-index"
GEN="$GITDIR/bench-generated"
export GIT_INDEX_FILE="$IDX"
trap 'rm -f "$IDX" "$GEN"' EXIT
git read-tree "$TREE"
git ls-files -z --others --ignored "$@" > "$GEN"
git add --all
for list in "$GITDIR/bench-untracked" "$GEN"; do
  if [ -s "$list" ]; then
    git update-index --force-remove -z --stdin < "$list"
  fi
done
git diff --cached --binary --full-index --no-color --no-ext-diff --no-textconv --no-renames "$TREE"
"""

# Prints every session transcript the agent CLIs wrote (``--resume`` reads them back, so ``-p``
# runs write them too): Claude Code's ``projects/<cwd>/<session>.jsonl`` (and its subagents'
# ``<session>/subagents/*.jsonl``), Codex's ``sessions/YYYY/MM/DD/rollout-*-<thread>.jsonl``.
# Each file follows a "$1 <size> <path>" line; $2 caps the bytes copied per file.
_TRANSCRIPTS = r"""
H=${HOME:-/root}
for d in "${CLAUDE_CONFIG_DIR:-$H/.claude}/projects" "${CODEX_HOME:-$H/.codex}/sessions"; do
  [ -d "$d" ] || continue
  find "$d" -type f -name '*.jsonl' | sort | while IFS= read -r f; do
    printf '\n%s %s %s\n' "$1" "$(wc -c < "$f")" "$f"
    head -c "$2" "$f"
  done
done
"""
TRANSCRIPT_MARK = "<<<BENCH_TRANSCRIPT>>>"
TRANSCRIPT_MAX_BYTES = 64 * 1024 * 1024
TRANSCRIPT_TIMEOUT_S = 120.0
_TRANSCRIPT_HEAD = re.compile(rf"^{re.escape(TRANSCRIPT_MARK)} +(\d+) (.+)$", re.MULTILINE)  # BSD wc pads


def parse_transcripts(output: str) -> dict[str, str]:
    """``{path: content}`` from ``_TRANSCRIPTS`` output; a file cut at the cap gets a last line
    saying so."""
    heads = list(_TRANSCRIPT_HEAD.finditer(output))
    found = {}
    for head, after in zip(heads, [*heads[1:], None]):
        # Drop the newline printf puts before the next header.
        body = output[head.end() + 1 : after.start() - 1 if after else len(output)]
        size = int(head.group(1))
        if size > TRANSCRIPT_MAX_BYTES:
            body += f'\n{{"type": "bench-truncated", "bytes": {size}, "kept": {TRANSCRIPT_MAX_BYTES}}}\n'
        found[head.group(2)] = body
    return found


async def _call(fn: Any, *args: Any, **kwargs: Any) -> Any:
    """Call a Modal API through its ``.aio`` variant when present (fakes may be plain async)."""
    aio = getattr(fn, "aio", None)
    result = (aio or fn)(*args, **kwargs)
    if inspect.isawaitable(result):
        result = await result
    return result


def load_modal() -> Any:
    try:
        return importlib.import_module("modal")
    except ImportError as exc:
        raise SandboxError("modal is not installed: uv sync --extra bench") from exc


# modal-client's logger; logging creates it on first use, whether or not modal is imported.
MODAL_LOGGER = "modal-client"


class ExecWaitWarningFilter(logging.Filter):
    """Drops modal-client's false "Cannot retrieve the exit status for exec ..." warning.

    modal-client waits for a command with 60 s ``TaskExecWait`` long-polls. grpclib sends that
    deadline in whole seconds (``59S``), so Modal's router ends each poll on a still-running command
    after about 59 s, with ``CANCELLED: Timeout expired``. modal-client (``exec_wait`` in
    ``modal/sandbox/_task_command_router_client.py``; checked in 1.6.1, 1.7.0 and 1.7.1.dev5)
    excuses only ``DEADLINE_EXCEEDED`` as an expired poll, so it counts each of these as a
    connection failure and warns at the third: every command that runs longer than about 3 minutes
    logs the warning once, on a healthy connection. A command that is really lost still fails its
    exec (``exec_errors``, reported as "agent command lost to the sandbox"). With
    ``MODAL_LOGLEVEL=DEBUG`` the warning is kept, next to the per-poll detail.
    """

    PREFIX = "Cannot retrieve the exit status for exec "

    def filter(self, record: logging.LogRecord) -> bool:
        if not record.getMessage().startswith(self.PREFIX):
            return True
        return logging.getLogger(MODAL_LOGGER).isEnabledFor(logging.DEBUG)


def quiet_exec_wait_warning() -> None:
    """Install ``ExecWaitWarningFilter`` on modal-client's logger, once per process."""
    logger = logging.getLogger(MODAL_LOGGER)
    if not any(isinstance(f, ExecWaitWarningFilter) for f in logger.filters):
        logger.addFilter(ExecWaitWarningFilter())


class SandboxBackend(Protocol):
    """Starts sandboxes from instance images. The sandbox object's ``exec`` returns a process with
    ``stdin.write/write_eof/drain``, ``stdout.read``, ``stderr.read`` and ``wait`` (``-1`` when
    the backend killed it at the deadline), and ``terminate`` stops it: Modal's interface."""

    config: SandboxConfig
    redactor: Redactor

    async def create_sandbox(self, tag: str, *, agent: bool) -> Any: ...


def make_backend(kind: str, config: SandboxConfig) -> SandboxBackend:
    """``modal`` or ``docker``. Construction checks credentials, before any task starts."""
    if kind == "modal":
        return ModalBackend(config)
    if kind == "docker":
        from .docker_backend import DockerBackend

        return DockerBackend(config)
    raise ValueError(f"unknown sandbox backend {kind!r}; use modal or docker")


class ModalBackend:
    """Owns the Modal app, secret and image definitions shared by all sandboxes of a run."""

    def __init__(self, config: Optional[SandboxConfig] = None, *, modal: Any = None) -> None:
        self.config = config or SandboxConfig()
        self.modal = modal if modal is not None else load_modal()
        quiet_exec_wait_warning()
        self.redactor = Redactor()
        self._app: Any = None
        self._app_lock = asyncio.Lock()

    async def app(self) -> Any:
        async with self._app_lock:
            if self._app is None:
                self._app = await _call(
                    self.modal.App.lookup, self.config.app_name, create_if_missing=True
                )
            return self._app

    def image(self, tag: str, *, agent_tools: bool) -> Any:
        kwargs: dict[str, Any] = {}
        if self.config.add_python:
            kwargs["add_python"] = self.config.add_python
        if self.config.registry_secret_name:
            kwargs["secret"] = self.modal.Secret.from_name(
                self.config.registry_secret_name,
                required_keys=["REGISTRY_USERNAME", "REGISTRY_PASSWORD"],
            )
        image = self.modal.Image.from_registry(tag, **kwargs)
        if agent_tools:
            # Modal turns this into a Dockerfile RUN line, which cannot hold the script's newlines:
            # ship it base64-encoded and run it from a file (stdin stays free for its commands).
            encoded = base64.b64encode(install_script(self.config).encode()).decode()
            image = image.run_commands(
                f"printf %s {encoded} | base64 -d > /tmp/mab-install.sh"
                " && sh /tmp/mab-install.sh && rm -f /tmp/mab-install.sh"
            )
        return image

    async def create_sandbox(self, tag: str, *, agent: bool) -> Any:
        cfg = self.config
        kwargs: dict[str, Any] = {}
        env: dict[str, str] = {}
        if agent:
            kwargs["secrets"] = [
                self.modal.Secret.from_name(
                    cfg.secret_name, required_keys=list(cfg.secret_keys)
                )
            ]
            env = {**_SANDBOX_ENV, **cfg.env}
        else:
            env = {"TERM": "xterm-mono", "DEBIAN_FRONTEND": "noninteractive"}
        return await _call(
            self.modal.Sandbox.create,
            "sleep",
            str(cfg.lifetime_s),
            app=await self.app(),
            image=self.image(tag, agent_tools=agent),
            env=env,
            cpu=cfg.cpu,
            memory=cfg.memory_mb,
            timeout=cfg.lifetime_s,
            **kwargs,
        )


def _is_exec_timeout(exc: BaseException) -> bool:
    return isinstance(exc, asyncio.TimeoutError) or type(exc).__name__ in {
        "ExecTimeoutError",
        "TimeoutError",
    }


class SandboxWorkspace:
    """A ``Workspace`` backed by one sandbox started from an instance image."""

    def __init__(
        self,
        sandbox: Any,
        *,
        backend: SandboxBackend,
        image_tag: str,
        agent: bool,
        root: str,
        head: str,
        base_tree: str,
        isolate_history: bool,
        expected_commit: Optional[str] = None,
    ) -> None:
        self._sandbox = sandbox
        self._backend = backend
        self.image_tag = image_tag
        self.agent = agent
        self.root = root
        self.head = head  # the commit the image was checked out at
        self.base_tree = base_tree
        self.isolate_history = isolate_history
        self.expected_commit = expected_commit
        self._closed = False
        # Agent commands that raised instead of returning, shared with every fork. A harness run
        # lost this way may have spent money the team cannot report; `run` uses these to mark the
        # pair's cost unknown, and errors a pair whose run was lost to the sandbox (not a timeout).
        self.exec_errors: list[str] = []
        self.exec_timeouts: list[str] = []
        # Session transcripts ({path in the sandbox: content}) copied out on close, shared with
        # every fork; session ids are unique, so forks never collide.
        self.transcripts: dict[str, str] = {}
        self._transcripts_copied = False
        # Set by ``abandon``, shared with every fork: close without copying transcripts.
        self._abandoned = asyncio.Event()

    @classmethod
    async def create(
        cls,
        image_tag: str,
        *,
        backend: SandboxBackend,
        agent: bool = True,
        expected_commit: Optional[str] = None,
    ) -> SandboxWorkspace:
        """Start a sandbox from ``image_tag``.

        ``agent=True`` adds the pinned CLIs and the API keys, finds the git root, strips git
        history (per config), verifies the checkout is ``expected_commit`` and records the
        baseline for ``diff``. ``agent=False`` is the grader: the unmodified instance image, no
        secrets, no setup; ``exec`` runs in ``/testbed`` and the evaluation script locates the
        repository itself, as upstream does.
        """
        sandbox = await backend.create_sandbox(image_tag, agent=agent)
        if not agent:
            return cls(
                sandbox, backend=backend, image_tag=image_tag, agent=False,
                root="/testbed", head="", base_tree="", isolate_history=False,
            )
        cfg = backend.config
        try:
            isolate = cfg.isolate_history
            code, stdout, stderr = await cls._raw_exec(
                sandbox,
                cfg,
                ["sh", "-c", _SETUP, "sh", "1" if isolate else "0"],
                workdir="/",
                timeout=cfg.default_exec_timeout_s,
            )
            facts = dict(
                line.split("=", 1) for line in stdout.decode().splitlines() if line.startswith("BENCH_")
            )
            if code != 0 or "BENCH_TREE" not in facts:
                raise SandboxError(
                    f"workspace setup failed in {image_tag} (exit {code}): "
                    f"{stderr.decode('utf-8', 'replace').strip()[-2000:]}"
                )
            head = facts["BENCH_HEAD"]
            if cfg.check_base_commit and expected_commit and not (
                head.startswith(expected_commit) or expected_commit.startswith(head)
            ):
                raise SandboxError(
                    f"image {image_tag} is checked out at {head}, but the task's base_commit is "
                    f"{expected_commit}"
                )
            # Learn the secret values this sandbox holds so stored artifacts can be scrubbed.
            _, env_dump, _ = await cls._raw_exec(sandbox, cfg, ["env"], workdir="/", timeout=60)
            backend.redactor.add_env_dump(
                env_dump.decode("utf-8", "replace"),
                ignore=[*_SANDBOX_ENV.values(), *cfg.env.values()],
            )
        except BaseException:
            await _terminate(sandbox)
            raise
        return cls(
            sandbox,
            backend=backend,
            image_tag=image_tag,
            agent=True,
            root=facts["BENCH_ROOT"],
            head=head,
            base_tree=facts["BENCH_TREE"],
            isolate_history=isolate,
            expected_commit=expected_commit,
        )

    @staticmethod
    async def _raw_exec(
        sandbox: Any,
        config: SandboxConfig,
        argv: Sequence[str],
        *,
        workdir: str,
        env: Optional[dict[str, str]] = None,
        timeout: Optional[float] = None,
        stdin: Optional[bytes] = None,
    ) -> tuple[int, bytes, bytes]:
        limit = timeout if timeout is not None else config.default_exec_timeout_s
        loop = asyncio.get_running_loop()
        started = loop.time()
        try:
            proc = await _call(
                sandbox.exec,
                *argv,
                workdir=workdir,
                env=env or None,
                timeout=max(1, math.ceil(limit)),
                text=False,
            )
            if stdin is not None:
                proc.stdin.write(stdin)
            # No input means EOF, as in a local worktree: a CLI that reads stdin must not hang.
            proc.stdin.write_eof()
            await _call(proc.stdin.drain)
            # Modal enforces `timeout` remotely; the client-side bound only covers a stuck stream.
            out, err, code = await asyncio.wait_for(
                asyncio.gather(
                    _call(proc.stdout.read), _call(proc.stderr.read), _call(proc.wait)
                ),
                timeout=limit + 60,
            )
        except SandboxExecTimeout:
            raise
        except Exception as exc:
            if _is_exec_timeout(exc):
                raise SandboxExecTimeout(argv, limit) from exc
            raise
        code = int(code)
        # modal-client (py/v1.6.0, container_process.py) swallows its ExecTimeoutError: the
        # streams just end and ``wait()`` returns -1. Treat that, or a SIGKILL right at the
        # deadline, as the timeout it is, never as an ordinary failing command.
        if code == -1 or (code == 137 and loop.time() - started >= limit):
            raise SandboxExecTimeout(argv, limit)
        return code, _as_bytes(out), _as_bytes(err)

    async def exec(
        self,
        argv: list[str],
        *,
        env: Optional[dict[str, str]] = None,
        timeout: Optional[float] = None,
        stdin: Optional[str] = None,
    ) -> ExecResult:
        try:
            code, out, err = await self._raw_exec(
                self._sandbox,
                self._backend.config,
                argv,
                workdir=self.root,
                env=env,
                timeout=timeout,
                stdin=stdin.encode("utf-8", "surrogateescape") if stdin is not None else None,
            )
        except SandboxExecTimeout as exc:
            self.exec_timeouts.append(str(exc))
            raise
        except Exception as exc:
            self.exec_errors.append(f"{type(exc).__name__}: {exc}"[:500])
            raise
        return ExecResult(code, out.decode("utf-8", "replace"), err.decode("utf-8", "replace"))

    async def _git_script(
        self, script: str, *args: str, stdin: Optional[bytes] = None
    ) -> tuple[int, bytes, bytes]:
        return await self._raw_exec(
            self._sandbox,
            self._backend.config,
            ["sh", "-c", script, "sh", *args],
            workdir=self.root,
            stdin=stdin,
        )

    async def diff(self) -> str:
        if not self.base_tree:
            raise SandboxError("grading sandboxes have no baseline to diff against")
        code, out, err = await self._git_script(
            _DIFF, self.base_tree, *(f"--exclude={pattern}" for pattern in GENERATED_FILES)
        )
        if code != 0:
            raise SandboxError(f"git diff failed ({code}): {err.decode('utf-8', 'replace').strip()}")
        return out.decode("utf-8", "surrogateescape")

    async def apply(self, patch: str) -> None:
        if not patch.strip():
            return
        code, _, err = await self._raw_exec(
            self._sandbox,
            self._backend.config,
            ["git", "apply", "--binary", "--whitespace=nowarn", "-"],
            workdir=self.root,
            stdin=patch.encode("utf-8", "surrogateescape"),
        )
        if code != 0:
            raise SandboxError(f"git apply failed ({code}): {err.decode('utf-8', 'replace').strip()}")

    async def fork(self) -> SandboxWorkspace:
        try:
            forked = await self.create(
                self.image_tag,
                backend=self._backend,
                agent=self.agent,
                expected_commit=self.expected_commit,
            )
        except Exception as exc:
            self.exec_errors.append(f"fork: {type(exc).__name__}: {exc}"[:500])
            raise
        forked.exec_errors, forked.exec_timeouts = self.exec_errors, self.exec_timeouts
        forked.transcripts, forked._abandoned = self.transcripts, self._abandoned
        return forked

    def abandon(self) -> None:
        """The pair is being cancelled and stores nothing: this workspace and its forks close
        without copying transcripts out first."""
        self._abandoned.set()

    async def _copy_transcripts(self) -> None:
        """Best effort, at most ``TRANSCRIPT_TIMEOUT_S`` in all, bypassing ``exec`` so that a
        failure never marks the pair's agent work as lost. Files printed before a non-zero exit
        are kept."""
        self._transcripts_copied = True
        try:
            _, out, _ = await asyncio.wait_for(
                self._raw_exec(
                    self._sandbox,
                    self._backend.config,
                    ["sh", "-c", _TRANSCRIPTS, "sh", TRANSCRIPT_MARK, str(TRANSCRIPT_MAX_BYTES)],
                    workdir="/",
                    timeout=TRANSCRIPT_TIMEOUT_S,
                ),
                TRANSCRIPT_TIMEOUT_S,
            )
        except Exception:
            return
        self.transcripts.update(parse_transcripts(out.decode("utf-8", "replace")))

    async def close(self) -> None:
        """Terminate the sandbox. ``_closed`` is set only once termination succeeded, so a failed
        attempt (leaving a billed sandbox running) can be retried by a later ``close``."""
        if self._closed:
            return
        try:
            if (
                self.agent
                and self._backend.config.keep_transcripts
                and not self._transcripts_copied
                and not self._abandoned.is_set()
            ):
                await self._copy_transcripts()
        finally:
            await self._terminate_with_retries()

    async def _terminate_with_retries(self) -> None:
        for attempt in range(3):
            if await _terminate(self._sandbox):
                self._closed = True
                return
            if attempt < 2:
                await asyncio.sleep(0.5 * (attempt + 1))
        warnings.warn(
            f"could not terminate sandbox for {self.image_tag}; it keeps running until its "
            f"{self._backend.config.lifetime_s}s lifetime ends",
            RuntimeWarning,
            stacklevel=3,
        )

    async def __aenter__(self) -> SandboxWorkspace:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()


def _as_bytes(value: Any) -> bytes:
    return value.encode("utf-8", "surrogateescape") if isinstance(value, str) else bytes(value)


async def _terminate(sandbox: Any) -> bool:
    """Terminate even when the caller is being cancelled. True on success; never raises."""
    task = asyncio.ensure_future(_call(sandbox.terminate))
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        raise
    except Exception:
        return False
    return True
