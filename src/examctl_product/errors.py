"""Structured product-layer errors with actionable remediation."""

from __future__ import annotations


class ProductError(Exception):
    """A user-actionable RC4 failure.

    Exit codes preserve the existing examctl taxonomy and add RC4 values:
      4 operation failed, 5 not found, 7 invalid request/config,
      8 security check failed, 11 lock busy/already running,
      13 precondition/confirmation required, 15 control plane unavailable,
      130 interrupted.
    """

    def __init__(
        self,
        code: str,
        message: str,
        *,
        exit_code: int = 4,
        detail: dict | None = None,
        remedy: list[str] | str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.exit_code = exit_code
        self.detail = detail or {}
        if isinstance(remedy, str):
            remedy = [remedy]
        self.remedy = list(remedy or [])

    def to_json(self) -> dict:
        defaults = {
            "INVALID_CONFIG": ["Run `examctl <command> --help` and correct the reported field."],
            "DEPENDENCY_MISSING": ["Run `examctl doctor --json` and install the missing project dependency."],
            "NOT_FOUND": ["Run `examctl status --json` to list known runs and artifacts."],
            "ALREADY_RUNNING": ["Wait for the active operation, or run `examctl recover --clear-stale-lock` after confirming it is stale."],
            "CONFIRMATION_REQUIRED": ["Repeat the command with the explicit confirmation flag and an audited reason."],
            "SECURITY_CHECK_FAILED": ["Stop and preserve evidence; do not bypass the failed security check."],
        }
        return {
            "code": self.code,
            "message": self.message,
            "detail": self.detail,
            "remedy": self.remedy or defaults.get(self.code, ["Run `examctl doctor --json` and inspect the command help."]),
            "exit_code": self.exit_code,
        }


class InvalidConfig(ProductError):
    def __init__(self, message: str, *, detail: dict | None = None, remedy=None) -> None:
        super().__init__("INVALID_CONFIG", message, exit_code=7, detail=detail, remedy=remedy)


class DependencyMissing(ProductError):
    def __init__(self, message: str, *, detail: dict | None = None, remedy=None) -> None:
        super().__init__("DEPENDENCY_MISSING", message, exit_code=15, detail=detail, remedy=remedy)


class NotFound(ProductError):
    def __init__(self, message: str, *, detail: dict | None = None, remedy=None) -> None:
        super().__init__("NOT_FOUND", message, exit_code=5, detail=detail, remedy=remedy)


class AlreadyRunning(ProductError):
    def __init__(self, message: str, *, detail: dict | None = None, remedy=None) -> None:
        super().__init__("ALREADY_RUNNING", message, exit_code=11, detail=detail, remedy=remedy)


class ConfirmationRequired(ProductError):
    def __init__(self, message: str, *, detail: dict | None = None, remedy=None) -> None:
        super().__init__("CONFIRMATION_REQUIRED", message, exit_code=13, detail=detail, remedy=remedy)


class SecurityCheckFailed(ProductError):
    def __init__(self, message: str, *, detail: dict | None = None, remedy=None) -> None:
        super().__init__("SECURITY_CHECK_FAILED", message, exit_code=8, detail=detail, remedy=remedy)
