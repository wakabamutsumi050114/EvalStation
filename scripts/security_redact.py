#!/usr/bin/env python3
"""Create a redacted review copy of a text file without printing its contents."""

from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys

from security_scan import ASSIGNMENT, RULES, scan_bytes


def redact(data: bytes) -> bytes:
    replacements: list[tuple[int, int, bytes]] = []
    for name, pattern, filter_pattern in RULES:
        for match in pattern.finditer(data):
            if name == "secret_assignment":
                assignment = ASSIGNMENT.search(data, match.start(), match.end())
                if assignment is None:
                    continue
                replacements.append((assignment.start("value"), assignment.end("value"), b"[REDACTED:secret_assignment]"))
            else:
                replacements.append((match.start(), match.end(), f"[REDACTED:{name}]".encode("ascii")))
    # Redact conservative entropy candidates too, but keep ordinary hashes/ids.
    for match in re.finditer(rb"(?<![A-Za-z0-9_-])[A-Za-z0-9_+/=-]{40,}(?![A-Za-z0-9_-])", data):
        token = match.group(0)
        if re.fullmatch(rb"[0-9a-fA-F]{40,}", token):
            continue
        # Reuse the scanner's classification for this token.
        counts, _lines, _length = scan_bytes(token)
        if counts.get("high_entropy_candidate"):
            replacements.append((match.start(), match.end(), b"[REDACTED:high_entropy_candidate]"))
    # Apply right-to-left so offsets remain valid. Remove nested duplicates.
    unique: dict[tuple[int, int], bytes] = {}
    for start, end, replacement in replacements:
        unique[(start, end)] = replacement
    output = data
    for (start, end), replacement in sorted(unique.items(), reverse=True):
        output = output[:start] + replacement + output[end:]
    return output


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write a redacted copy; never print source contents")
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args(argv)
    try:
        data = args.source.read_bytes()
    except OSError as exc:
        print(f"ERROR: cannot read source: {type(exc).__name__}", file=sys.stderr)
        return 2
    try:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_bytes(redact(data))
    except OSError as exc:
        print(f"ERROR: cannot write redacted copy: {type(exc).__name__}", file=sys.stderr)
        return 2
    print(f"Wrote redacted review copy: {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
