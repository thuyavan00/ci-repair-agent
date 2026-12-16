"""Docker sandbox: one fresh container per run, with the SPEC §4 limits.

Limits applied to every container:
  --network none, --memory 2g (no swap), --cpus 2, --pids-limit 256,
  non-root user (uid 1000), read-only root filesystem, all capabilities
  dropped, no-new-privileges. Only /workspace (a per-container volume) and
  a small /tmp tmpfs are writable.

Every exec has a timeout (default 120s) and its output is capped at
`output_limit` bytes (head + tail kept, with a [truncated] marker in between).
"""

from __future__ import annotations

import io
import shlex
import subprocess
import tarfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_IMAGE = "ci-medic/python312:latest"
WORKDIR = "/workspace"
TIMEOUT_EXIT_CODE = 124
OOM_EXIT_CODE = 137

# Files never copied out of the sandbox and never part of a diff.
IGNORED_NAMES = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".git"}


class SandboxError(RuntimeError):
    pass


@dataclass(frozen=True)
class SandboxLimits:
    network: str = "none"
    memory: str = "2g"
    cpus: str = "2"
    pids_limit: int = 256
    user: str = "1000:1000"
    tmp_size: str = "256m"
    default_timeout_s: int = 120
    output_limit: int = 16 * 1024


@dataclass
class ExecResult:
    exit_code: int
    output: str
    timed_out: bool = False
    truncated: bool = False
    duration_s: float = 0.0
    # Names of limits this command ran into (timeout, oom, ...): logged as violations.
    violations: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out


class _CappedBuffer:
    """Keeps the first and last `limit/2` bytes of a stream, so memory stays bounded."""

    def __init__(self, limit: int):
        self.half = max(limit // 2, 1)
        self.head = bytearray()
        self.tail = bytearray()
        self.total = 0

    def feed(self, chunk: bytes) -> None:
        self.total += len(chunk)
        room = self.half - len(self.head)
        if room > 0:
            self.head += chunk[:room]
            chunk = chunk[room:]
        if chunk:
            self.tail += chunk
            if len(self.tail) > self.half:
                del self.tail[: len(self.tail) - self.half]

    @property
    def truncated(self) -> bool:
        return self.total > len(self.head) + len(self.tail)

    def text(self) -> str:
        head = self.head.decode("utf-8", "replace")
        tail = self.tail.decode("utf-8", "replace")
        if self.truncated:
            dropped = self.total - len(self.head) - len(self.tail)
            return f"{head}\n...[truncated {dropped} bytes]...\n{tail}"
        return head + tail


class DockerSandbox:
    """A single disposable container. Use as a context manager."""

    def __init__(
        self,
        image: str = DEFAULT_IMAGE,
        limits: SandboxLimits | None = None,
        keep: bool = False,
        name: str | None = None,
    ):
        self.image = image
        self.limits = limits or SandboxLimits()
        self.keep = keep
        self.name = name or f"ci-medic-{uuid.uuid4().hex[:12]}"
        self.container_id: str | None = None

    # ---- lifecycle -------------------------------------------------------

    def run_args(self) -> list[str]:
        lim = self.limits
        return [
            "docker", "run", "--detach",
            "--name", self.name,
            "--label", "ci-medic=1",
            f"--network={lim.network}",
            f"--memory={lim.memory}",
            f"--memory-swap={lim.memory}",  # same as --memory: no swap
            f"--cpus={lim.cpus}",
            f"--pids-limit={lim.pids_limit}",
            f"--user={lim.user}",
            "--read-only",
            "--tmpfs", f"/tmp:rw,nosuid,nodev,size={lim.tmp_size}",
            "--volume", WORKDIR,  # anonymous volume, owned by the image's agent user
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--workdir", WORKDIR,
            self.image,
            "python", "-u", "/usr/local/bin/reaper.py",
        ]

    def create(self) -> "DockerSandbox":
        proc = subprocess.run(self.run_args(), capture_output=True, text=True)
        if proc.returncode != 0:
            raise SandboxError(f"docker run failed: {proc.stderr.strip()}")
        self.container_id = proc.stdout.strip()
        return self

    def destroy(self) -> None:
        if self.container_id is None:
            return
        if self.keep:
            return
        # -v removes the anonymous /workspace volume too.
        subprocess.run(["docker", "rm", "-f", "-v", self.name], capture_output=True)
        self.container_id = None

    def __enter__(self) -> "DockerSandbox":
        return self.create()

    def __exit__(self, *exc) -> None:
        self.destroy()

    def _require(self) -> None:
        if self.container_id is None:
            raise SandboxError("sandbox is not running")

    # ---- exec ------------------------------------------------------------

    def exec(self, cmd: str, timeout_s: int | None = None, workdir: str = WORKDIR) -> ExecResult:
        """Run a shell command in the sandbox, with a timeout and capped output."""
        self._require()
        timeout_s = timeout_s or self.limits.default_timeout_s
        # `timeout` inside the container kills the command; the host-side deadline
        # (a little later) is the backstop if docker exec itself hangs.
        inner = f"timeout --signal=KILL {int(timeout_s)} bash -c {shlex.quote(cmd)} 2>&1"
        argv = ["docker", "exec", "--workdir", workdir, self.name, "bash", "-c", inner]

        buf = _CappedBuffer(self.limits.output_limit)
        start = time.monotonic()
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

        def pump() -> None:
            assert proc.stdout is not None
            for chunk in iter(lambda: proc.stdout.read(4096), b""):
                buf.feed(chunk)

        reader = threading.Thread(target=pump, daemon=True)
        reader.start()
        host_timed_out = False
        try:
            proc.wait(timeout=timeout_s + 15)
        except subprocess.TimeoutExpired:
            host_timed_out = True
            proc.kill()
            proc.wait()
        reader.join(timeout=5)
        duration = time.monotonic() - start

        exit_code = proc.returncode
        timed_out = host_timed_out or exit_code == TIMEOUT_EXIT_CODE or (
            exit_code == OOM_EXIT_CODE and duration >= timeout_s
        )
        # Commands may not leave processes behind (background servers, a fork
        # bomb's children): kill everything the sandbox user owns except PID 1.
        self._kill_stray_processes()

        output = buf.text()
        violations: list[str] = []
        if timed_out:
            violations.append("timeout")
            exit_code = TIMEOUT_EXIT_CODE
        elif exit_code == OOM_EXIT_CODE:
            violations.append("killed_oom_or_signal")
        if "fork: retry: Resource temporarily unavailable" in output or "fork: Resource temporarily unavailable" in output:
            violations.append("pids_limit")
        if timed_out:
            output += f"\n[command timed out after {timeout_s}s and was killed]"
        return ExecResult(
            exit_code=exit_code,
            output=output,
            timed_out=timed_out,
            truncated=buf.truncated,
            duration_s=round(duration, 3),
            violations=violations,
        )

    def _kill_stray_processes(self) -> None:
        """`kill -9 -1` as the agent user kills every process it owns except PID 1
        (and itself). Retried because a fork bomb can hold every PID, so the exec
        itself may fail at first, and survivors can fork again between rounds.
        """
        clean_rounds = 0
        for _ in range(40):
            proc = subprocess.run(
                ["docker", "exec", self.name, "bash", "-c", "kill -9 -1 2>/dev/null; exit 0"],
                capture_output=True,
            )
            if proc.returncode == 0:
                clean_rounds += 1
                if clean_rounds >= 2:
                    return
            else:
                time.sleep(0.25)

    # ---- files -----------------------------------------------------------

    def copy_in(self, src: Path, dest: str = WORKDIR) -> None:
        """Copy a host directory's contents into `dest`, owned by the sandbox user."""
        self._require()
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode="w") as tar:
            for path in sorted(Path(src).rglob("*")):
                rel = path.relative_to(src)
                if any(part in IGNORED_NAMES for part in rel.parts):
                    continue
                tar.add(path, arcname=str(rel), recursive=False)
        self._exec_with_stdin(f"mkdir -p {shlex.quote(dest)} && tar -x -C {shlex.quote(dest)}", data.getvalue())

    def write_file(self, path: str, content: str | bytes) -> None:
        self._require()
        raw = content.encode() if isinstance(content, str) else content
        self._exec_with_stdin(f"mkdir -p \"$(dirname {shlex.quote(path)})\" && cat > {shlex.quote(path)}", raw)

    def copy_out(self, dest: Path, src: str = WORKDIR) -> None:
        """Copy the contents of `src` in the sandbox into host directory `dest`."""
        self._require()
        excludes = " ".join(f"--exclude={shlex.quote(n)}" for n in sorted(IGNORED_NAMES))
        proc = subprocess.run(
            ["docker", "exec", self.name, "bash", "-c", f"tar -c {excludes} -C {shlex.quote(src)} ."],
            capture_output=True,
        )
        if proc.returncode != 0:
            raise SandboxError(f"copy_out failed: {proc.stderr.decode(errors='replace')}")
        dest.mkdir(parents=True, exist_ok=True)
        with tarfile.open(fileobj=io.BytesIO(proc.stdout), mode="r") as tar:
            tar.extractall(dest, filter="data")

    def _exec_with_stdin(self, cmd: str, data: bytes) -> None:
        proc = subprocess.run(
            ["docker", "exec", "-i", self.name, "bash", "-c", cmd],
            input=data,
            capture_output=True,
        )
        if proc.returncode != 0:
            raise SandboxError(f"{cmd!r} failed: {proc.stderr.decode(errors='replace')}")


def image_exists(image: str = DEFAULT_IMAGE) -> bool:
    proc = subprocess.run(["docker", "image", "inspect", image], capture_output=True)
    return proc.returncode == 0


def build_image(image: str = DEFAULT_IMAGE) -> None:
    dockerfile = Path(__file__).parent / "images" / "python312.Dockerfile"
    subprocess.run(
        ["docker", "build", "-t", image, "-f", str(dockerfile), str(dockerfile.parent)],
        check=True,
    )
