#!/usr/bin/env python3
"""Host-side exact-grid scorer for ARC-AGI-2-PUBLIC.

This script is kept with the host answer key and must never be copied into the
candidate package.  It performs exact grid comparison only.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

KEY_DIR = Path(__file__).resolve().parent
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


def load_answer_key(path: Path) -> dict[str, list[list[list[int]]]]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if type(raw) is not dict:
        raise ValueError("answer key root must be a JSON object")
    for task_id, outputs in raw.items():
        if not TASK_ID_RE.fullmatch(task_id) or type(outputs) is not list or not outputs:
            raise ValueError(f"invalid answer key entry: {task_id!r}")
        for index, grid in enumerate(outputs):
            reason = validate_grid(grid)
            if reason is not None:
                raise ValueError(f"answer key {task_id}[{index}]: {reason}")
    return raw


def score_predictions(predictions: Any, answer_key: dict[str, Any]) -> dict[str, Any]:
    total_tasks = len(answer_key)
    total_test_inputs = sum(len(outputs) for outputs in answer_key.values())
    passed_tasks = 0
    passed_test_inputs = 0
    missing: list[str] = []
    extra: list[str] = []
    invalid: list[dict[str, Any]] = []
    wrong: list[dict[str, Any]] = []
    missing_test_outputs: list[dict[str, Any]] = []
    extra_test_outputs: list[dict[str, Any]] = []
    task_results: list[dict[str, Any]] = []

    if type(predictions) is not dict:
        predictions = {}
        invalid.append(
            {"task_id": None, "test_index": None, "reason": "root must be a JSON object"}
        )

    for task_id in sorted(set(predictions) - set(answer_key)):
        extra.append(task_id)
    for task_id in sorted(set(answer_key) - set(predictions)):
        missing.append(task_id)

    for task_id in sorted(answer_key):
        expected_outputs = answer_key[task_id]
        result: dict[str, Any] = {
            "task_id": task_id,
            "expected_test_inputs": len(expected_outputs),
            "provided_test_outputs": 0,
            "passed_test_inputs": 0,
            "task_pass": False,
            "status": "fail",
        }
        if task_id not in predictions:
            result["status"] = "missing"
            task_results.append(result)
            continue

        outputs = predictions[task_id]
        if type(outputs) is not list:
            invalid.append(
                {"task_id": task_id, "test_index": None, "reason": "task value must be a list"}
            )
            result["status"] = "invalid"
            task_results.append(result)
            continue

        result["provided_test_outputs"] = len(outputs)
        if len(outputs) < len(expected_outputs):
            for index in range(len(outputs), len(expected_outputs)):
                missing_test_outputs.append({"task_id": task_id, "test_index": index})
        elif len(outputs) > len(expected_outputs):
            for index in range(len(expected_outputs), len(outputs)):
                extra_test_outputs.append({"task_id": task_id, "test_index": index})

        task_valid = len(outputs) == len(expected_outputs)
        task_all_correct = True
        for index, expected_grid in enumerate(expected_outputs):
            if index >= len(outputs):
                task_all_correct = False
                continue
            predicted_grid = outputs[index]
            reason = validate_grid(predicted_grid)
            if reason is not None:
                task_valid = False
                task_all_correct = False
                invalid.append({"task_id": task_id, "test_index": index, "reason": reason})
                continue
            if predicted_grid == expected_grid:
                passed_test_inputs += 1
                result["passed_test_inputs"] += 1
            else:
                task_all_correct = False
                wrong.append({"task_id": task_id, "test_index": index})

        result["task_pass"] = bool(task_valid and task_all_correct)
        result["status"] = "pass" if result["task_pass"] else ("invalid" if not task_valid else "wrong")
        if result["task_pass"]:
            passed_tasks += 1
        task_results.append(result)

    exact_match = bool(
        passed_tasks == total_tasks
        and passed_test_inputs == total_test_inputs
        and not missing
        and not extra
        and not invalid
        and not wrong
        and not missing_test_outputs
        and not extra_test_outputs
    )
    return {
        "task_accuracy": passed_tasks / total_tasks if total_tasks else 0.0,
        "test_input_accuracy": passed_test_inputs / total_test_inputs if total_test_inputs else 0.0,
        "exact_match": exact_match,
        "passed_tasks": passed_tasks,
        "total_tasks": total_tasks,
        "passed_test_inputs": passed_test_inputs,
        "total_test_inputs": total_test_inputs,
        "missing": missing,
        "extra": extra,
        "invalid": invalid,
        "wrong": wrong,
        "missing_test_outputs": missing_test_outputs,
        "extra_test_outputs": extra_test_outputs,
        "task_results": task_results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--predictions", help="predictions JSON file")
    source.add_argument("--submission-dir", help="session directory containing frozen/predictions.json")
    parser.add_argument("--paper", required=True)
    parser.add_argument("--json-out", help="optional path for the same JSON report")
    args = parser.parse_args(argv)

    predictions_path = (
        Path(args.submission_dir) / "frozen" / "predictions.json"
        if args.submission_dir
        else Path(args.predictions)
    )
    try:
        sys.path.insert(0, str(KEY_DIR.parent / "src"))
        from exam_console.race import answer_path
        answer_key = load_answer_key(answer_path(KEY_DIR.parent, args.paper))
        predictions = json.loads(predictions_path.read_text(encoding="utf-8"))
        report = score_predictions(predictions, answer_key)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    report["predictions"] = str(predictions_path)
    rendered = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    sys.stdout.write(rendered)
    if args.json_out:
        output = Path(args.json_out)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(rendered, encoding="utf-8")
    return 0 if report["exact_match"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
