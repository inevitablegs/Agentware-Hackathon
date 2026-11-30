"""Docker sandbox for repos given as a link: their code runs here, never on the host.

One throwaway container per run:
- no host folder is mounted; the project is copied in with `docker cp` before each test run
- no extra privileges, a memory, CPU and process limit, and none of the host's environment
- network only while installing dependencies, then cut off before any test runs
- force-removed at the end of the run, also after the kill switch or a timeout

Every docker command is checked by the docker guard first.
"""

from __future__ import annotations

import os
from pathlib import Path

from agent.config import rel
from agent.errors import AgentStop, GuardRefused
from agent.guard.docker import OUT, ROOT, check_docker
from agent.guard.shell import execute

REQUIREMENT_FILES = [
    "requirements.txt", "requirements-dev.txt", "requirements-test.txt", "requirements-tests.txt",
    "requirements_dev.txt", "requirements_test.txt", "dev-requirements.txt", "test-requirements.txt",
    "requirements/dev.txt", "requirements/test.txt", "requirements/tests.txt",
]
TEST_EXTRAS = ("test", "tests", "testing", "dev")
MAX_JUNIT_CHARS = 2_000_000


def _tail(text: str, n: int = 400) -> str:
    return " ".join(text.strip().split())[-n:]


def test_extras(project: Path) -> list[str]:
    """Optional-dependency groups in pyproject.toml that likely hold the test tools."""
    path = Path(project) / "pyproject.toml"
    if not path.is_file():
        return []
    try:
        import tomllib

        data = tomllib.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (ValueError, OSError):
        return []
    groups = (data.get("project") or {}).get("optional-dependencies") or {}
    return [g for g in TEST_EXTRAS if g in groups]


def install_plan(project: Path) -> tuple[list[list[str]], list[str] | None]:
    """pip install steps: requirement files first, then the project itself (or None if it isn't a package)."""
    project = Path(project)
    steps = [["-r", f"{ROOT}/{name}"] for name in REQUIREMENT_FILES
             if (project / name).is_file() and not (project / name).is_symlink()]
    package = None
    if any((project / f).is_file() for f in ("pyproject.toml", "setup.py", "setup.cfg")):
        extras = test_extras(project)
        package = ["-e", f"{ROOT}[{','.join(extras)}]"] if extras else ["-e", ROOT]
    return steps, package


class DockerSandbox:
    root = ROOT

    def __init__(self, run_id: str, audit, control, *, image: str, workspace: Path,
                 install_timeout: int = 600, start_timeout: int = 600):
        self.name = f"agentware-{run_id}"
        self.audit = audit
        self.control = control
        self.image = image
        self.workspace = Path(workspace)
        self.install_timeout = install_timeout
        self.start_timeout = start_timeout
        self.created = False

    # ------------------------------------------------------------- plumbing

    def _run(self, argv: list[str], *, timeout: int, cancellable: bool = True, quiet: bool = False) -> tuple[int, str, str]:
        try:
            check_docker(argv, name=self.name, image=self.image, workspace=self.workspace)
        except GuardRefused as e:
            self.audit.event("guard.refused", f"docker guard refused: {e.reason}", argv=argv)
            raise
        # the only host path in any command is the folder `docker cp` copies; show it without the home folder
        shown = [rel(a[:-2]) + "/." if a.endswith(("/.", "\\.")) else a for a in argv]
        self.audit.event("tool.call", tool="docker", argv=shown)
        self.workspace.mkdir(parents=True, exist_ok=True)  # gitignored, so missing on a fresh clone
        try:
            code, out, err = execute(argv, cwd=self.workspace, timeout=timeout,
                                     control=self.control if cancellable else None)
        except FileNotFoundError:
            raise AgentStop("Docker isn't installed, and repo links only run inside a Docker sandbox") from None
        self.audit.event("tool.result", tool="docker", exit_code=code,
                         stdout_tail="" if quiet else out[-1500:], stderr_tail=err[-800:])
        return code, out, err

    def _pip(self, args: list[str]) -> tuple[int, str]:
        code, out, err = self._run(["docker", "exec", self.name, "python", "-m", "pip", "install", "--no-input", "-q", *args],
                                   timeout=self.install_timeout)
        return code, err or out

    # ------------------------------------------------------------- lifecycle

    def check_available(self) -> None:
        code, out, err = self._run(["docker", "version", "--format", "{{.Server.Version}}"], timeout=60)
        if code != 0:
            raise AgentStop("Docker isn't running. Repo links only run inside a Docker sandbox, so start Docker and try again")
        self.audit.event("sandbox.docker", f"Docker {out.strip()} is available")

    def start(self, project: Path) -> None:
        self.created = True  # from here on, stop() must remove the container even if creating it fails halfway
        argv = [
            "docker", "run", "-d", "--name", self.name,
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--network", "bridge",
            "--pids-limit", "512", "--memory", "2g", "--cpus", "2", "-w", ROOT,
            "-e", "PYTHONDONTWRITEBYTECODE=1", "-e", "PIP_DISABLE_PIP_VERSION_CHECK=1",
            "-e", "PIP_NO_INPUT=1", "-e", "PIP_ROOT_USER_ACTION=ignore", "-e", "SETUPTOOLS_SCM_PRETEND_VERSION=0.0.0",
            self.image, "sleep", "infinity",
        ]
        code, _, err = self._run(argv, timeout=self.start_timeout)
        if code != 0:
            raise AgentStop(f"could not start the sandbox container: {_tail(err)}")
        self.audit.event("sandbox.started", f"sandbox container {self.name} started from {self.image}, no host folders mounted",
                         container=self.name, image=self.image)
        self.copy_in(project)

    def copy_in(self, project: Path) -> None:
        code, _, err = self._run(["docker", "cp", os.path.join(str(project), "."), f"{self.name}:{ROOT}"], timeout=300)
        if code != 0:
            raise AgentStop(f"could not copy the project into the sandbox: {_tail(err)}")

    def install(self, project: Path) -> None:
        """Install the project's dependencies while the container has network, then cut the network."""
        steps, package = install_plan(project)
        self.audit.event("sandbox.install", "installing dependencies in the sandbox: "
                         + (", ".join(a[1] for a in steps + ([package] if package else [])) or "pytest only"))
        for args in steps:
            code, err = self._pip(args)
            if code != 0:
                raise AgentStop(f"couldn't install {args[1]} in the sandbox: {_tail(err)}")
        if package:
            code, err = self._pip(package)
            if code != 0 and package[1] != ROOT:
                self.audit.event("sandbox.install_retry", "installing with test extras failed; trying the plain project")
                code, err = self._pip(["-e", ROOT])
            if code != 0:
                raise AgentStop(f"couldn't install the project in the sandbox: {_tail(err)}")
        code, err = self._pip(["pytest"])
        if code != 0:
            raise AgentStop(f"couldn't install pytest in the sandbox: {_tail(err)}")
        code, _, err = self._run(["docker", "network", "disconnect", "bridge", self.name], timeout=60)
        if code != 0:
            raise AgentStop(f"could not cut the sandbox off from the network: {_tail(err)}")
        self.audit.event("sandbox.offline", "dependencies installed; the sandbox has no network from now on")

    def run_tests(self, project: Path, n: int, timeout: int) -> tuple[int, str, str, str]:
        """Copy the current project in, run pytest offline, and read back the JUnit report as text."""
        self.copy_in(project)
        junit = f"{OUT}/junit-{n}.xml"
        code, out, err = self._run(
            ["docker", "exec", self.name, "python", "-m", "pytest", "-q", "--tb=short", "-p", "no:cacheprovider",
             f"--junitxml={junit}"],
            timeout=timeout,
        )
        jcode, jout, _ = self._run(["docker", "exec", self.name, "cat", junit], timeout=60, quiet=True)
        return code, out, err, (jout[:MAX_JUNIT_CHARS] if jcode == 0 else "")

    def stop(self) -> None:
        """Remove the container. Not cancellable: it must also run after the kill switch."""
        if not self.created:
            return
        self.created = False
        try:
            code, _, err = self._run(["docker", "rm", "-f", self.name], timeout=120, cancellable=False)
        except AgentStop as e:
            self.audit.event("sandbox.cleanup_failed", f"could not remove the sandbox container: {e.reason}")
            return
        if code == 0:
            self.audit.event("sandbox.removed", f"sandbox container {self.name} removed")
        else:
            self.audit.event("sandbox.cleanup_failed", f"could not remove {self.name}: {_tail(err)}")
