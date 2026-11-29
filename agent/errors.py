"""Every reason a run can end early. The orchestrator turns these into a stop note."""


class AgentStop(Exception):
    """Base class: the agent stops the run on purpose and says why."""

    kind = "stopped"

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class StopRequested(AgentStop):
    """The kill switch was pressed."""

    kind = "killed"


class BudgetExceeded(AgentStop):
    """Out of time, LLM requests or free-model calls for the day."""

    kind = "budget"


class GuardRefused(AgentStop):
    """A guard refused a git or shell command."""

    kind = "guard"


class GitError(AgentStop):
    """An allowed git command failed."""

    kind = "git"


class CommandTimeout(AgentStop):
    """A command ran past its timeout and was killed."""

    kind = "timeout"


class LLMUnavailable(AgentStop):
    """Every configured model failed."""

    kind = "llm_unavailable"


class NeedsHuman(AgentStop):
    """The fix touches something only a human may approve, such as tests."""

    kind = "needs_human"


class DiagnosisInvalid(Exception):
    """The model's answer didn't match the schema. Counts as a failed try, not a stop."""
