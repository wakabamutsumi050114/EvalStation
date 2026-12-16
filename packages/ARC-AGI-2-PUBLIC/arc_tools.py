#!/usr/bin/env python3
"""Standard-library helpers for the sanitized ARC-AGI-2 candidate package."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

PACKAGE_DIR = Path(__file__).resolve().parent
TASK_ID_RE = re.compile(r"^[0-9a-f]{8}$")


def _read_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(data)
    temporary.replace(path)


def _manifest() -> dict[str, Any]:
    return _read_json(PACKAGE_DIR / "manifest.json")


def list_tasks() -> list[dict[str, Any]]:
    """Return task ids and test-input counts in deterministic order."""
    manifest = _manifest()
    return [
        {"task_id": item["task_id"], "test_inputs": item["test_inputs"]}
        for item in manifest["tasks"]
    ]


def load_task(task_id: str) -> dict[str, Any]:
    """Load one sanitized task by id; path traversal is rejected."""
    if not TASK_ID_RE.fullmatch(task_id):
        raise ValueError(f"invalid task id: {task_id!r}")
    known = {item["task_id"] for item in _manifest()["tasks"]}
    if task_id not in known:
        raise ValueError(f"unknown task id: {task_id}")
    return _read_json(PACKAGE_DIR / "tasks" / f"{task_id}.json")


def validate_grid(grid: Any) -> None:
    if type(grid) is not list or not (1 <= len(grid) <= 30):
        raise ValueError("grid must contain 1..30 rows")
    width = None
    for row in grid:
        if type(row) is not list or not (1 <= len(row) <= 30):
            raise ValueError("each row must contain 1..30 cells")
        if width is None:
            width = len(row)
        elif len(row) != width:
            raise ValueError("grid must be rectangular")
        for cell in row:
            if type(cell) is not int or not (0 <= cell <= 9):
                raise ValueError("cells must be integers 0..9")


def render_grid(grid: Any) -> str:
    """Render a grid as plain text, one row per line."""
    validate_grid(grid)
    return "\n".join(" ".join(str(cell) for cell in row) for row in grid)


def init_predictions() -> dict[str, Any]:
    """Create a scaffold with one null placeholder per expected test output."""
    return {item["task_id"]: [None] * item["test_inputs"] for item in list_tasks()}


def write_predictions(predictions: Any, output: str | Path) -> None:
    """Write a predictions object as UTF-8 JSON."""
    if type(predictions) is not dict:
        raise ValueError("predictions must be a JSON object")
    _write_json(Path(output), predictions)


def _show_task(task_id: str) -> None:
    task = load_task(task_id)
    print(f"task {task_id}")
    for index, pair in enumerate(task["train"]):
        print(f"\ntrain[{index}] input ({len(pair['input'])}x{len(pair['input'][0])})")
        print(render_grid(pair["input"]))
        print(f"train[{index}] output ({len(pair['output'])}x{len(pair['output'][0])})")
        print(render_grid(pair["output"]))
    for index, pair in enumerate(task["test"]):
        print(f"\ntest[{index}] input ({len(pair['input'])}x{len(pair['input'][0])})")
        print(render_grid(pair["input"]))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    list_parser = subparsers.add_parser("list", help="list task ids and test counts")
    list_parser.add_argument("--json", action="store_true", help="emit JSON")

    show_parser = subparsers.add_parser("show", help="render one task as text")
    show_parser.add_argument("task_id")

    init_parser = subparsers.add_parser("init-predictions", help="create a null-placeholder scaffold")
    init_parser.add_argument("--output", default="/workspace/predictions.json")

    set_parser = subparsers.add_parser("set-grid", help="set one test output grid")
    set_parser.add_argument("task_id")
    set_parser.add_argument("test_index", type=int)
    set_parser.add_argument("grid_json", help="grid encoded as JSON, e.g. [[0,1],[2,3]]")
    set_parser.add_argument("--predictions", default="/workspace/predictions.json")

    write_parser = subparsers.add_parser("write-predictions", help="copy a JSON object to the predictions path")
    write_parser.add_argument("input")
    write_parser.add_argument("--output", default="/workspace/predictions.json")

    args = parser.parse_args(argv)
    try:
        if args.command == "list":
            tasks = list_tasks()
            if args.json:
                print(json.dumps(tasks, ensure_ascii=False, indent=2))
            else:
                for item in tasks:
                    print(f"{item['task_id']}\t{item['test_inputs']} test input(s)")
        elif args.command == "show":
            _show_task(args.task_id)
        elif args.command == "init-predictions":
            write_predictions(init_predictions(), args.output)
            print(f"wrote scaffold: {args.output}")
        elif args.command == "set-grid":
            task = load_task(args.task_id)
            if not (0 <= args.test_index < len(task["test"])):
                raise ValueError(f"test_index must be in 0..{len(task['test']) - 1}")
            grid = json.loads(args.grid_json)
            validate_grid(grid)
            path = Path(args.predictions)
            predictions = _read_json(path) if path.exists() else init_predictions()
            if type(predictions) is not dict:
                raise ValueError("existing predictions file must contain a JSON object")
            predictions[args.task_id][args.test_index] = grid
            write_predictions(predictions, path)
            print(f"wrote {args.task_id} test[{args.test_index}] to {path}")
        elif args.command == "write-predictions":
            write_predictions(_read_json(Path(args.input)), args.output)
            print(f"wrote predictions: {args.output}")
    except (OSError, ValueError, KeyError, IndexError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
