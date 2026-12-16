#!/usr/bin/env python3
"""Validate predictions format and completeness only; never compare answers."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

PACKAGE_DIR = Path(__file__).resolve().parent
TASK_ID_RE = re.compile(r"^[0-9a-f]{8}$")


def validate_grid(grid: Any) -> str | None:
    if type(grid) is not list or not (1 <= len(grid) <= 30):
        return "grid must contain 1..30 rows"
    width = None
    for row_index, row in enumerate(grid):
        if type(row) is not list or not (1 <= len(row) <= 30):
            return f"row {row_index} must contain 1..30 cells"
        if width is None:
            width = len(row)
        elif len(row) != width:
            return f"grid is not rectangular at row {row_index}"
        for column_index, cell in enumerate(row):
            if type(cell) is not int or not (0 <= cell <= 9):
                return f"cell ({row_index},{column_index}) must be an integer 0..9"
    return None


def load_expected(package_dir: Path) -> dict[str, int]:
    manifest = json.loads((package_dir / "manifest.json").read_text(encoding="utf-8"))
    return {item["task_id"]: item["test_inputs"] for item in manifest["tasks"]}


def validate_predictions(predictions: Any, expected: dict[str, int]) -> dict[str, Any]:
    missing: list[str] = []
    extra: list[str] = []
    invalid: list[dict[str, Any]] = []
    missing_test_outputs: list[dict[str, Any]] = []
    extra_test_outputs: list[dict[str, Any]] = []

    if type(predictions) is not dict:
        return {
            "valid": False,
            "task_count": len(expected),
            "expected_test_inputs": sum(expected.values()),
            "provided_task_count": 0,
            "missing": sorted(expected),
            "extra": [],
            "invalid": [{"task_id": None, "test_index": None, "reason": "root must be a JSON object"}],
            "missing_test_outputs": [],
            "extra_test_outputs": [],
        }

    for task_id in sorted(set(predictions) - set(expected)):
        extra.append(task_id)
    for task_id in sorted(set(expected) - set(predictions)):
        missing.append(task_id)

    for task_id in sorted(expected):
        if task_id not in predictions:
            continue
        outputs = predictions[task_id]
        if type(outputs) is not list:
            invalid.append(
                {"task_id": task_id, "test_index": None, "reason": "task value must be a list"}
            )
            continue
        expected_count = expected[task_id]
        if len(outputs) < expected_count:
            for index in range(len(outputs), expected_count):
                missing_test_outputs.append({"task_id": task_id, "test_index": index})
        elif len(outputs) > expected_count:
            for index in range(expected_count, len(outputs)):
                extra_test_outputs.append({"task_id": task_id, "test_index": index})
        for index, grid in enumerate(outputs):
            reason = validate_grid(grid)
            if reason is not None:
                invalid.append({"task_id": task_id, "test_index": index, "reason": reason})

    valid = not (missing or extra or invalid or missing_test_outputs or extra_test_outputs)
    return {
        "valid": valid,
        "task_count": len(expected),
        "expected_test_inputs": sum(expected.values()),
        "provided_task_count": len(predictions),
        "missing": missing,
        "extra": extra,
        "invalid": invalid,
        "missing_test_outputs": missing_test_outputs,
        "extra_test_outputs": extra_test_outputs,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--predictions", help="predictions JSON file")
    source.add_argument("--submission-dir", help="session directory containing frozen/predictions.json")
    parser.add_argument("--package-dir", default=str(PACKAGE_DIR))
    parser.add_argument("--json-out", help="optional path for the same JSON report")
    args = parser.parse_args(argv)

    if args.submission_dir:
        predictions_path = Path(args.submission_dir) / "frozen" / "predictions.json"
    else:
        predictions_path = Path(args.predictions or "/workspace/predictions.json")

    try:
        expected = load_expected(Path(args.package_dir))
        predictions = json.loads(predictions_path.read_text(encoding="utf-8"))
        report = validate_predictions(predictions, expected)
    except (OSError, json.JSONDecodeError) as exc:
        report = {
            "valid": False,
            "error": str(exc),
            "predictions": str(predictions_path),
        }

    rendered = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    sys.stdout.write(rendered)
    if args.json_out:
        output = Path(args.json_out)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(rendered, encoding="utf-8")
    return 0 if report.get("valid") else 1


if __name__ == "__main__":
    raise SystemExit(main())
