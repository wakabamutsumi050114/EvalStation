"""RC4 product orchestration layer for the unified examctl command.

This package is the trusted operator control plane. The lower-level
``examctl`` package remains the sandbox-only adapter and keeps its no-host-exec
self-check. Product commands may launch reviewed local scripts, but they never
become a sandbox execution fallback.
"""

__version__ = "0.4.1-rc4"

__all__ = ["__version__"]
