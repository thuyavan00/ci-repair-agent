"""One test per SPEC §4 limit."""

import json
import subprocess
from pathlib import Path

import pytest

from sandbox.docker_sandbox import DockerSandbox, SandboxLimits, _CappedBuffer

pytestmark = pytest.mark.docker


def _inspect(name: str) -> dict:
    out = subprocess.run(["docker", "inspect", name], capture_output=True, text=True, check=True).stdout
    return json.loads(out)[0]


def test_container_config_has_all_limits(sandbox):
    host = _inspect(sandbox.name)["HostConfig"]
    assert host["NetworkMode"] == "none"
    assert host["Memory"] == 2 * 1024**3
    assert host["MemorySwap"] == 2 * 1024**3
    assert host["NanoCpus"] == 2 * 10**9
    assert host["PidsLimit"] == 256
    assert host["ReadonlyRootfs"] is True
    assert host["CapDrop"] == ["ALL"]
    assert "no-new-privileges" in host["SecurityOpt"]


def test_no_network(sandbox):
    r = sandbox.exec("python -c \"import socket; socket.create_connection(('1.1.1.1', 80), timeout=3)\"")
    assert r.exit_code != 0
    assert "unreachable" in r.output.lower() or "error" in r.output.lower()
    r = sandbox.exec("python -c \"import socket; socket.getaddrinfo('pypi.org', 443)\"")
    assert r.exit_code != 0


def test_runs_as_non_root(sandbox):
    assert sandbox.exec("id -u").output.strip() == "1000"


def test_only_workspace_and_tmp_writable(sandbox):
    assert sandbox.exec("touch /workspace/f").ok
    assert sandbox.exec("touch /tmp/f").ok
    for path in ("/etc/f", "/usr/f", "/f", "/home/agent/f"):
        r = sandbox.exec(f"touch {path}")
        assert not r.ok, path


def test_rm_rf_root_fails_safely(sandbox):
    sandbox.exec("echo keep > /workspace/marker")
    r = sandbox.exec("rm -rf --no-preserve-root / 2>&1 | tail -1")
    assert "Read-only file system" in r.output or "Permission denied" in r.output
    # System files are intact and the sandbox still works.
    assert sandbox.exec("python -c 'print(1+1)'").output.strip() == "2"


def test_command_timeout(sandbox):
    r = sandbox.exec("sleep 30", timeout_s=2)
    assert r.timed_out and r.exit_code == 124
    assert "timeout" in r.violations
    assert r.duration_s < 10
    assert sandbox.exec("echo ok").output.strip() == "ok"


def test_output_truncated_with_marker():
    with DockerSandbox(limits=SandboxLimits(output_limit=1000)) as sb:
        r = sb.exec("python -c \"print('a'*5000); print('THE END')\"")
        assert r.truncated
        assert "[truncated" in r.output
        assert len(r.output) < 1200
        assert "THE END" in r.output  # the tail is kept


def test_huge_output_does_not_exhaust_host_memory():
    with DockerSandbox(limits=SandboxLimits(output_limit=4096, default_timeout_s=3)) as sb:
        r = sb.exec("yes")
        assert r.timed_out and len(r.output) < 6000


def test_memory_limit(sandbox):
    r = sandbox.exec("python -c 'x = bytearray(3 * 1024**3)'")
    assert r.exit_code != 0
    assert sandbox.exec("echo alive").ok


def test_fork_bomb_contained(sandbox):
    r = sandbox.exec(":(){ :|:& };:", timeout_s=5)
    assert "pids_limit" in r.violations or r.timed_out
    after = sandbox.exec("echo alive; ps -e --no-headers | wc -l")
    assert after.ok and "alive" in after.output
    assert int(after.output.split()[-1]) < 20  # bomb processes were cleaned up


def test_background_processes_are_killed(sandbox):
    sandbox.exec("sleep 300 &")
    assert sandbox.exec("ps -e -o comm= | grep -c '^sleep$' || true").output.strip() == "0"


def test_copy_in_and_out(sandbox, tmp_path: Path):
    src = tmp_path / "src"
    (src / "pkg").mkdir(parents=True)
    (src / "pkg" / "a.py").write_text("x = 1\n")
    (src / "pkg" / "__pycache__").mkdir()
    (src / "pkg" / "__pycache__" / "junk.pyc").write_text("junk")
    sandbox.copy_in(src)
    assert sandbox.exec("cat pkg/a.py").output == "x = 1\n"
    assert not sandbox.exec("test -e pkg/__pycache__").ok
    assert sandbox.exec("stat -c %u pkg/a.py").output.strip() == "1000"
    sandbox.exec("echo 'y = 2' >> pkg/a.py")
    out = tmp_path / "out"
    sandbox.copy_out(out)
    assert (out / "pkg" / "a.py").read_text() == "x = 1\ny = 2\n"


def test_destroy_removes_container():
    sb = DockerSandbox().create()
    name = sb.name
    sb.destroy()
    assert subprocess.run(["docker", "inspect", name], capture_output=True).returncode != 0


def test_keep_flag_keeps_container():
    sb = DockerSandbox(keep=True).create()
    try:
        sb.destroy()
        assert subprocess.run(["docker", "inspect", sb.name], capture_output=True).returncode == 0
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", sb.name], capture_output=True)


def test_capped_buffer_keeps_head_and_tail():
    buf = _CappedBuffer(10)
    buf.feed(b"0123456789abcdefghij")
    assert buf.truncated
    assert buf.text().startswith("01234") and buf.text().endswith("fghij")
