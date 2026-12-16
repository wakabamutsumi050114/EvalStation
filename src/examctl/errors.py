"""Error taxonomy for the exam adapter.

Design rule: there is NO "fall back to the host" code path. Every failure that
would otherwise tempt a caller to run the work locally is represented as an
exception from this module, and the CLI maps it to a non-zero exit code.
"""

from __future__ import annotations


class ExamError(Exception):
    """Base class for all examctl failures."""

    code = "EXAM_ERROR"
    exit_code = 1

    def __init__(self, message: str, *, detail: dict | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.detail = detail or {}

    def to_json(self) -> dict:
        return {
            "code": self.code,
            "class": type(self).__name__,
            "message": self.message,
            "detail": self.detail,
        }


class PolicyViolation(ExamError):
    """A create/exec request would violate a security invariant."""

    code = "POLICY_VIOLATION"
    exit_code = 2


class SandboxUnavailable(ExamError):
    """The sandbox backend (OpenSandbox server / Docker) is not reachable."""

    code = "SANDBOX_UNAVAILABLE"
    exit_code = 3


class SandboxCallFailed(ExamError):
    """The backend was reachable but the specific operation failed."""

    code = "SANDBOX_CALL_FAILED"
    exit_code = 4


class SessionNotFound(ExamError):
    code = "SESSION_NOT_FOUND"
    exit_code = 5


class BudgetExceeded(ExamError):
    """A per-session budget (exec calls / exec seconds / size) was hit."""

    code = "BUDGET_EXCEEDED"
    exit_code = 6


class InvalidRequest(ExamError):
    code = "INVALID_REQUEST"
    exit_code = 7


class ResidueDetected(ExamError):
    """Destroy/verify found leftovers that should not exist."""

    code = "RESIDUE_DETECTED"
    exit_code = 8


class AlreadySubmitted(ExamError):
    """A session already has a sealed submission; never overwrite it silently."""

    code = "ALREADY_SUBMITTED"
    exit_code = 9


class SubmissionTampered(ExamError):
    """A sealed submission no longer matches its recorded hashes."""

    code = "SUBMISSION_TAMPERED"
    exit_code = 10