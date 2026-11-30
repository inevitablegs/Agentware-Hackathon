"""Docker guard: the only docker commands the agent may run, for the repo-link sandbox.

The sandbox is one throwaway container per run. It never gets a host folder
mounted, extra privileges or the host's environment: code goes in with
`docker cp`, and only test results come back out, as text.
"""

from __future__ import annotations

import re
from pathlib import Path

from agent.errors import GuardRefused

NAME_RE = re.compile(r"^agentware-\d{8}-\d{6}-[0-9a-f]{4}$")
IMAGE_RE = re.compile(r"^[a-z0-9][a-z0-9._/-]{0,120}(:[A-Za-z0-9._-]{1,60})?$")
ROOT = "/src"  # where the project lives inside the container
OUT = "/tmp/agentware-out"  # where pytest writes its JUnit report inside the container
JUNIT_RE = re.compile(r"^--junitxml=" + re.escape(OUT) + r"/junit-\d{1,3}\.xml$")
CAT_RE = re.compile(r"^" + re.escape(OUT) + r"/junit-\d{1,3}\.xml$")

# `docker run` options the sandbox may use, and the values each may take.
RUN_OPTIONS = {
    "--cap-drop": {"ALL"},
    "--security-opt": {"no-new-privileges"},
    "--network": {"bridge"},
    "--pids-limit": None,  # checked as a number below
    "--memory": None,
    "--cpus": None,
    "-w": {ROOT},
}
ENV_ALLOWED = {
    "PYTHONDONTWRITEBYTECODE", "PIP_DISABLE_PIP_VERSION_CHECK", "PIP_NO_INPUT", "PIP_ROOT_USER_ACTION",
    "SETUPTOOLS_SCM_PRETEND_VERSION",  # the sandbox has no git history, which setuptools-scm/hatch-vcs read the version from
}
PYTEST_ARGS = {"-q", "--tb=short", "-p", "no:cacheprovider"}
PIP_FLAGS = {"--no-input", "-q", "-r", "-e", "pytest"}


def _inside(path: str | Path, root: Path) -> bool:
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except ValueError:
        return False


def _check_run(rest: list[str], name: str, image: str) -> None:
    # docker run -d --name NAME [options] IMAGE sleep infinity
    if rest[:3] != ["-d", "--name", name] or rest[-3:] != [image, "sleep", "infinity"]:
        raise GuardRefused("docker run must start the agent's own named container with the configured image")
    opts = rest[3:-3]
    if len(opts) % 2:
        raise GuardRefused("docker run options must each have one value")
    for flag, value in zip(opts[::2], opts[1::2]):
        if flag == "-e":
            key, sep, _ = value.partition("=")
            # `-e KEY` without a value would copy the host's value, e.g. an API key
            if not sep or key not in ENV_ALLOWED:
                raise GuardRefused(f"environment variable '{key}' may not be passed into the sandbox")
        elif flag not in RUN_OPTIONS:
            raise GuardRefused(f"docker run option '{flag}' is not allowed (no mounts, ports, devices or privileges)")
        elif RUN_OPTIONS[flag] is None:
            if not re.fullmatch(r"\d{1,5}(\.\d{1,2})?[mg]?", value):
                raise GuardRefused(f"docker run {flag} needs a plain limit, not '{value}'")
        elif value not in RUN_OPTIONS[flag]:
            raise GuardRefused(f"docker run {flag} {value} is not allowed")


def _check_exec(rest: list[str], name: str) -> None:
    if len(rest) < 2 or rest[0] != name:
        raise GuardRefused("docker exec may only target the agent's own container")
    cmd = rest[1:]
    if cmd[:3] == ["python", "-m", "pytest"]:
        args = cmd[3:]
        junit = [a for a in args if a.startswith("--junitxml")]
        if len(junit) != 1 or not JUNIT_RE.match(junit[0]) or any(a not in PYTEST_ARGS for a in args if a not in junit):
            raise GuardRefused("pytest may only run with the agent's fixed options")
        return
    if cmd[:4] == ["python", "-m", "pip", "install"]:
        for a in cmd[4:]:
            if a not in PIP_FLAGS and not (a == ROOT or a.startswith(ROOT + "/") or a.startswith(ROOT + "[")):
                raise GuardRefused(f"pip install argument '{a}' is not allowed")
        if ".." in " ".join(cmd):
            raise GuardRefused("pip install paths must stay inside the project")
        return
    if len(cmd) == 2 and cmd[0] == "cat" and CAT_RE.match(cmd[1]):
        return
    raise GuardRefused(f"docker exec command not on the allowlist: {' '.join(cmd[:3])}")


def check_docker(argv: list[str], *, name: str, image: str, workspace: Path) -> None:
    """Raise GuardRefused unless argv is one of the sandbox's docker commands."""
    if not NAME_RE.match(name or "") or not IMAGE_RE.match(image or ""):
        raise GuardRefused("bad sandbox container name or image")
    if len(argv) < 2 or argv[0] != "docker":
        raise GuardRefused("not a docker command")
    sub, rest = argv[1], argv[2:]
    if sub == "version" and rest == ["--format", "{{.Server.Version}}"]:
        return
    if sub == "run":
        return _check_run(rest, name, image)
    if sub == "exec":
        return _check_exec(rest, name)
    if sub == "cp":
        # host -> container only, from a folder inside the workspace
        if len(rest) == 2 and rest[1] == f"{name}:{ROOT}" and rest[0].endswith(("/.", "\\.")) and _inside(rest[0][:-2], workspace):
            return
        raise GuardRefused("docker cp may only copy a workspace folder into the sandbox, never out of it")
    if sub == "network" and rest == ["disconnect", "bridge", name]:
        return
    if sub == "rm" and rest == ["-f", name]:
        return
    raise GuardRefused(f"docker {sub} is not on the allowlist")
