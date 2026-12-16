"""exam-console - local operator web console for the exam sandbox environment.

The HTTP surface is a thin, auditable pass-through to ``examctl.ExamService``:
this package adds no sandbox capability of its own, and it never executes
anything on the host. See docs/07-操作台前端.md for the frozen API contract.
"""

__version__ = "0.1.0"

__all__ = ["__version__"]
