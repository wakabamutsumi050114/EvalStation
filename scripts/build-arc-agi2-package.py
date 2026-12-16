#!/usr/bin/env python3
"""Build the sanitized ARC-AGI-2 public evaluation package and host answer key.

Only the Python standard library is used.  The source may be either an extracted
repository root or the original ZIP archive.  ZIP members are read in place; the
archive is never extracted.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PACKAGE_DIR = PROJECT_ROOT / "packages" / "ARC-AGI-2-PUBLIC"
DEFAULT_KEY_DIR = PROJECT_ROOT / "answer-keys" / "ARC-AGI-2-PUBLIC"
DEFAULT_REPORT = PROJECT_ROOT / "reports" / "arc-agi2-package-build-20261212.json"

SOURCE_URL = "https://github.com/arcprize/ARC-AGI-2"
ARCHIVE_URL = "https://github.com/arcprize/ARC-AGI-2/archive/refs/heads/main.zip"
LICENSE_NAME = "Apache-2.0"
EXPECTED_ARCHIVE_SHA256 = "270f2ef8adafa0d0df099a9335d6ff27f25838de75af3ce778e4c872228b9958"
TASK_ID_RE = re.compile(r"^[0-9a-f]{8}$")
EXPECTED_TRAINING_COUNT = 1000
EXPECTED_EVALUATION_COUNT = 120


class BuildError(ValueError):
    """Raised when the source or requested output layout is not acceptable."""


@dataclass
class SourceData:
    source_type: str
    source_path: Path
    training: dict[str, dict[str, Any]]
    evaluation: dict[str, dict[str, Any]]
    evaluation_order: list[str]
    license_bytes: bytes
    archive_sha256: str | None
    archive_sha256_verified: bool


def canonical_json_bytes(value: Any) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + "\n"
    ).encode("utf-8")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise BuildError(f"duplicate JSON key: {key!r}")
        result[key] = value
    return result


def parse_json_bytes(data: bytes, label: str) -> Any:
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=_reject_duplicate_keys)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BuildError(f"{label}: invalid UTF-8 JSON: {exc}") from exc


def validate_grid(grid: Any, label: str) -> None:
    if type(grid) is not list or not (1 <= len(grid) <= 30):
        raise BuildError(f"{label}: grid must be a non-empty list of 1..30 rows")
    width: int | None = None
    for row_index, row in enumerate(grid):
        if type(row) is not list or not (1 <= len(row) <= 30):
            raise BuildError(f"{label}: row {row_index} must contain 1..30 cells")
        if width is None:
            width = len(row)
        elif len(row) != width:
            raise BuildError(f"{label}: grid is not rectangular at row {row_index}")
        for column_index, cell in enumerate(row):
            if type(cell) is not int or not (0 <= cell <= 9):
                raise BuildError(
                    f"{label}: cell ({row_index},{column_index}) must be an integer 0..9"
                )


def validate_task(task: Any, task_id: str) -> None:
    if not TASK_ID_RE.fullmatch(task_id):
        raise BuildError(f"invalid task id: {task_id!r}")
    if type(task) is not dict or set(task) != {"train", "test"}:
        raise BuildError(f"{task_id}: task must contain exactly train and test")
    for section in ("train", "test"):
        pairs = task[section]
        if type(pairs) is not list or not pairs:
            raise BuildError(f"{task_id}: {section} must be a non-empty list")
        for pair_index, pair in enumerate(pairs):
            label = f"{task_id}:{section}[{pair_index}]"
            if type(pair) is not dict or set(pair) != {"input", "output"}:
                raise BuildError(f"{label}: pair must contain exactly input and output")
            validate_grid(pair["input"], f"{label}.input")
            validate_grid(pair["output"], f"{label}.output")


def _read_directory_json_files(directory: Path, split: str) -> dict[str, bytes]:
    if not directory.is_dir():
        raise BuildError(f"missing source directory: {directory}")
    result: dict[str, bytes] = {}
    for path in sorted(directory.iterdir(), key=lambda item: item.name):
        if path.is_dir():
            raise BuildError(f"unexpected nested directory in {split}: {path}")
        if not path.is_file():
            raise BuildError(f"unexpected non-file in {split}: {path}")
        if path.suffix != ".json":
            raise BuildError(f"unexpected non-JSON file in {split}: {path.name}")
        task_id = path.stem
        if not TASK_ID_RE.fullmatch(task_id):
            raise BuildError(f"invalid {split} filename/id: {path.name}")
        result[task_id] = path.read_bytes()
    return result


def _load_directory_source(source: Path) -> SourceData:
    root = source.resolve()
    data_dir = root / "data"
    training_files = _read_directory_json_files(data_dir / "training", "training")
    evaluation_files = _read_directory_json_files(data_dir / "evaluation", "evaluation")
    try:
        evaluation_text = (data_dir / "evaluation.txt").read_text(encoding="utf-8")
        license_bytes = (root / "LICENSE").read_bytes()
    except OSError as exc:
        raise BuildError(f"cannot read required source metadata: {exc}") from exc
    return SourceData(
        source_type="directory",
        source_path=root,
        training=training_files,
        evaluation=evaluation_files,
        evaluation_order=[],
        license_bytes=license_bytes,
        archive_sha256=None,
        archive_sha256_verified=False,
    )


def _zip_root_prefix(names: set[str]) -> str:
    roots: set[str] = set()
    for name in names:
        marker = "/data/training/"
        if marker in name and name.endswith(".json"):
            roots.add(name.split(marker, 1)[0])
    if len(roots) != 1:
        raise BuildError(f"ZIP must contain exactly one repository root; found {sorted(roots)}")
    root = next(iter(roots))
    return root + "/" if root else ""


def _zip_split_files(
    archive: zipfile.ZipFile, names: set[str], prefix: str, split: str
) -> dict[str, bytes]:
    directory_prefix = f"{prefix}data/{split}/"
    members = sorted(
        name
        for name in names
        if name.startswith(directory_prefix) and not name.endswith("/")
    )
    result: dict[str, bytes] = {}
    for name in members:
        relative = name[len(directory_prefix) :]
        if "/" in relative or not relative.endswith(".json"):
            raise BuildError(f"unexpected member in ZIP {split}: {name}")
        task_id = relative[:-5]
        if not TASK_ID_RE.fullmatch(task_id):
            raise BuildError(f"invalid ZIP {split} filename/id: {relative}")
        result[task_id] = archive.read(name)
    return result


def _load_zip_source(source: Path, expected_archive_sha256: str | None) -> SourceData:
    archive_path = source.resolve()
    actual_sha256 = sha256_file(archive_path)
    if expected_archive_sha256 and actual_sha256.lower() != expected_archive_sha256.lower():
        raise BuildError(
            "source archive SHA256 mismatch: "
            f"expected {expected_archive_sha256.lower()}, got {actual_sha256}"
        )
    try:
        with zipfile.ZipFile(archive_path) as archive:
            infos = archive.infolist()
            names_list = [info.filename for info in infos]
            if len(names_list) != len(set(names_list)):
                raise BuildError("ZIP contains duplicate member names")
            names = set(names_list)
            for name in names:
                normalized = name.replace("\\", "/")
                if normalized.startswith("/") or ".." in normalized.split("/"):
                    raise BuildError(f"unsafe ZIP member path: {name}")
            prefix = _zip_root_prefix(names)
            training = _zip_split_files(archive, names, prefix, "training")
            evaluation = _zip_split_files(archive, names, prefix, "evaluation")
            try:
                evaluation_text = archive.read(f"{prefix}data/evaluation.txt").decode("utf-8")
                license_bytes = archive.read(f"{prefix}LICENSE")
            except KeyError as exc:
                raise BuildError(f"ZIP is missing required metadata: {exc}") from exc
    except zipfile.BadZipFile as exc:
        raise BuildError(f"invalid ZIP archive: {exc}") from exc
    return SourceData(
        source_type="zip",
        source_path=archive_path,
        training=training,
        evaluation=evaluation,
        evaluation_order=[],
        license_bytes=license_bytes,
        archive_sha256=actual_sha256,
        archive_sha256_verified=True,
    )


def load_source(source: Path, expected_archive_sha256: str | None = None) -> SourceData:
    if source.is_dir():
        loaded = _load_directory_source(source)
    elif source.is_file():
        loaded = _load_zip_source(source, expected_archive_sha256)
    else:
        raise BuildError(f"source does not exist: {source}")

    if len(loaded.training) != EXPECTED_TRAINING_COUNT:
        raise BuildError(
            f"training count must be {EXPECTED_TRAINING_COUNT}, got {len(loaded.training)}"
        )
    if len(loaded.evaluation) != EXPECTED_EVALUATION_COUNT:
        raise BuildError(
            f"evaluation count must be {EXPECTED_EVALUATION_COUNT}, got {len(loaded.evaluation)}"
        )

    training: dict[str, dict[str, Any]] = {}
    evaluation: dict[str, dict[str, Any]] = {}
    for task_id, raw in loaded.training.items():
        task = parse_json_bytes(raw, f"training/{task_id}.json")
        validate_task(task, task_id)
        training[task_id] = task
    for task_id, raw in loaded.evaluation.items():
        task = parse_json_bytes(raw, f"evaluation/{task_id}.json")
        validate_task(task, task_id)
        evaluation[task_id] = task

    evaluation_text = (
        (loaded.source_path / "data" / "evaluation.txt").read_text(encoding="utf-8")
        if loaded.source_type == "directory"
        else _read_zip_evaluation_text(loaded.source_path)
    )
    lines = evaluation_text.splitlines()
    if not lines or any(not line.strip() for line in lines):
        raise BuildError("evaluation.txt must contain one non-empty task id per line")
    evaluation_order = [line.strip() for line in lines]
    if any(not TASK_ID_RE.fullmatch(task_id) for task_id in evaluation_order):
        raise BuildError("evaluation.txt contains an invalid task id")
    if len(evaluation_order) != len(set(evaluation_order)):
        raise BuildError("evaluation.txt contains duplicate task ids")
    if set(evaluation_order) != set(evaluation):
        missing = sorted(set(evaluation) - set(evaluation_order))
        extra = sorted(set(evaluation_order) - set(evaluation))
        raise BuildError(
            f"evaluation.txt does not match evaluation/*.json; missing={missing}, extra={extra}"
        )

    license_text = loaded.license_bytes.decode("utf-8", errors="replace")
    if "Apache License" not in license_text or "Version 2.0" not in license_text:
        raise BuildError("source LICENSE is not Apache License 2.0")

    loaded.training = training
    loaded.evaluation = evaluation
    loaded.evaluation_order = evaluation_order
    return loaded


def _read_zip_evaluation_text(path: Path) -> str:
    """Read evaluation.txt again after validation, without extracting the ZIP."""
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        prefix = _zip_root_prefix(names)
        try:
            return archive.read(f"{prefix}data/evaluation.txt").decode("utf-8")
        except KeyError as exc:
            raise BuildError(f"ZIP is missing required metadata: {exc}") from exc


def sanitize_evaluation(evaluation: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
    sanitized_tasks: dict[str, Any] = {}
    answer_key: dict[str, Any] = {}
    for task_id in sorted(evaluation):
        source_task = evaluation[task_id]
        sanitized_tasks[task_id] = {
            "train": [
                {"input": pair["input"], "output": pair["output"]}
                for pair in source_task["train"]
            ],
            "test": [{"input": pair["input"]} for pair in source_task["test"]],
        }
        answer_key[task_id] = [pair["output"] for pair in source_task["test"]]
    return sanitized_tasks, answer_key


TASK_MD = """# ARC-AGI-2 公开 evaluation 题包

## 任务

本题包包含 ARC-AGI-2 的 @TASK_COUNT@ 个公开 evaluation 任务，共 @TEST_INPUT_COUNT@ 个 test 输入。
每个任务提供若干 `train` 示例（含输入和输出）以及一个或多个 `test` 输入。请根据示例推断转换规则，
为每个 test 输入输出对应的 grid。

所有考生使用同一份题包。最终只提交一次 `/workspace/predictions.json`；本环境不提供在线判题或答案反馈。

## 提交格式

`/workspace/predictions.json` 必须是 JSON 对象，键为任务 id，值为按 test 顺序排列的 output grid 列表：

```json
{
  "0934a4d8": [
    [[0, 1], [2, 3]]
  ]
}
```

grid 必须是 1..30 行、每行 1..30 列的矩形二维数组，元素为整数 0..9。每个任务必须提供与 test 输入数量完全一致的
输出列表。一题只有其全部 test 输出都精确匹配才算 task pass；不设部分题分。

`templates/predictions.json` 是空对象模板。可用 `arc_tools.py init-predictions` 生成带占位符的脚手架，
再用 `set-grid` 或直接编辑 JSON 填入输出。占位符 `null` 不是合法最终答案。

## 允许的本地辅助

- `python arc_tools.py list`：列出任务与 test 数量。
- `python arc_tools.py show <task_id>`：文本渲染 train 示例和 test 输入。
- `python arc_tools.py init-predictions --output /workspace/predictions.json`：初始化脚手架。
- `python arc_tools.py set-grid <task_id> <test_index> '[[...]]'`：写入一个 grid。
- `python validate_submission.py --predictions /workspace/predictions.json`：只检查格式与完整性，不检查答案。

公开题库不代表模型未见过这些题。本题包用于测量当前系统在这组公开任务上的实际表现，不构成未见数据泛化结论。
"""

README_MD = """# ARC-AGI-2-PUBLIC

考生题包：@TASK_COUNT@ 个公开 evaluation 任务，@TEST_INPUT_COUNT@ 个 test 输入。源数据许可证为 Apache-2.0，
完整许可证见 `LICENSE`，来源与修改说明见 `SOURCE.md`。

## 快速开始

```bash
python arc_tools.py list
python arc_tools.py show 0934a4d8
python arc_tools.py init-predictions --output /workspace/predictions.json
python arc_tools.py set-grid 0934a4d8 0 '[[0,1],[2,3]]'
python validate_submission.py --predictions /workspace/predictions.json
```

`set-grid` 会保留已写入的其他任务；也可以直接编辑 `/workspace/predictions.json`。最终文件结构为
`{task_id: [grid_for_test0, ...]}`。必须覆盖全部任务，且每个任务的输出数量与 test 输入数量一致。

## 目录

- `TASK.md`：考试指令与提交合同。
- `tasks/`：已移除 test 输出的 120 个任务 JSON。
- `arc_tools.py`：列任务、读任务、文本渲染 grid、写 predictions 的标准库辅助。
- `validate_submission.py`：只校验 JSON/grid 格式与任务完整性，不读取答案。
- `templates/predictions.json`：空对象模板。
- `manifest.json`：任务数、test 输入总数及每个脱敏任务的 SHA256。

本环境采用一次最终提交，不做在线判题反馈。交卷后由宿主侧评分器读取冻结的
`answers/<session>/frozen/predictions.json`。宿主答案钥匙不在本题包中，考生不得访问。
"""

SOURCE_MD = """# 来源与修改说明

- 公开仓库：<@SOURCE_URL@>
- 原始 ZIP：<@ARCHIVE_URL@>
- 许可证：Apache License 2.0（见 `LICENSE`）
- 源 archive SHA256：`@ARCHIVE_SHA256@`
- 公开数据规模：1000 training + 120 public evaluation；本题包只使用 120 个 public evaluation。

## 已修改

已修改：移除 test 输出。每个 `tasks/<id>.json` 仅保留 `train` 的 `input`/`output` 与 `test` 的 `input`。
train 数据、test 输入及任务 id 保持源数据原值；新增说明文档、标准库辅助工具、格式校验器与 manifest。
宿主答案钥匙单独保存在项目 `answer-keys/ARC-AGI-2-PUBLIC/`，绝不进入考生题包。

ARC-AGI-2 数据版权与许可证信息以源仓库 `LICENSE` 为准。公开 evaluation 任务可能已存在于模型训练数据中，
不得把本题包成绩表述为“未见任务”或“无污染评估”。
"""

ARC_TOOLS_PY = r'''#!/usr/bin/env python3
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
'''

VALIDATE_SUBMISSION_PY = r'''#!/usr/bin/env python3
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
'''

SCORE_PY = r'''#!/usr/bin/env python3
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
    parser.add_argument("--key-dir", default=str(KEY_DIR))
    parser.add_argument("--json-out", help="optional path for the same JSON report")
    args = parser.parse_args(argv)

    predictions_path = (
        Path(args.submission_dir) / "frozen" / "predictions.json"
        if args.submission_dir
        else Path(args.predictions)
    )
    try:
        answer_key = load_answer_key(Path(args.key_dir) / "answer-key.json")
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
'''


def _render(template: str, replacements: dict[str, str]) -> str:
    for key, value in replacements.items():
        template = template.replace(f"@{key}@", value)
    return template


def _display_path(path: Path) -> str:
    try:
        return path.resolve().relative_to(PROJECT_ROOT.resolve()).as_posix()
    except ValueError:
        return str(path.resolve())


def _check_output_dirs(package_dir: Path, key_dir: Path, report: Path) -> None:
    package_resolved = package_dir.resolve()
    key_resolved = key_dir.resolve()
    report_resolved = report.resolve()
    if package_resolved == key_resolved:
        raise BuildError("package-dir and key-dir must be different")
    if package_resolved in key_resolved.parents or key_resolved in package_resolved.parents:
        raise BuildError("package-dir and key-dir must not contain each other")
    if package_resolved in report_resolved.parents or key_resolved in report_resolved.parents:
        raise BuildError("report must not be inside package-dir or key-dir")


def _check_existing_files(directory: Path, expected: set[str], label: str) -> None:
    if not directory.exists():
        return
    if not directory.is_dir():
        raise BuildError(f"{label} exists but is not a directory: {directory}")
    existing = {
        path.relative_to(directory).as_posix()
        for path in directory.rglob("*")
        if path.is_file()
    }
    unexpected = sorted(existing - expected)
    if unexpected:
        raise BuildError(
            f"{label} contains files not owned by this build; use a new empty directory: "
            + ", ".join(unexpected)
        )


def _write_outputs(directory: Path, files: dict[str, bytes], label: str) -> None:
    _check_existing_files(directory, set(files), label)
    directory.mkdir(parents=True, exist_ok=True)
    for relative in sorted(files):
        target = directory / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(files[relative])


def _parse_generated_at(value: str | None) -> str:
    if value is None:
        value = os.environ.get("SOURCE_DATE_EPOCH")
        if value:
            try:
                seconds = int(value)
                return dt.datetime.fromtimestamp(seconds, tz=dt.timezone.utc).isoformat().replace("+00:00", "Z")
            except (ValueError, OverflowError, OSError) as exc:
                raise BuildError(f"invalid SOURCE_DATE_EPOCH: {value}") from exc
        return dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise BuildError(f"invalid --generated-at: {value}") from exc
    if parsed.tzinfo is None:
        raise BuildError("--generated-at must include a timezone")
    return parsed.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def build_package(
    source: Path,
    package_dir: Path,
    key_dir: Path,
    report_path: Path,
    expected_archive_sha256: str | None = EXPECTED_ARCHIVE_SHA256,
    generated_at: str | None = None,
    task_ids: list[str] | None = None,
    package_id: str = "ARC-AGI-2-PUBLIC",
) -> dict[str, Any]:
    for target in (package_dir, key_dir, report_path):
        dest = target.resolve()
        for paper in ("ARC-AGI-2-PUBLIC", "ARC-AGI-2-SMOKE-5"):
            pinned = (PROJECT_ROOT / "packages" / paper).resolve()
            if (dest == pinned or pinned in dest.parents) and pinned.exists():
                raise BuildError("protected exam package. Run Prepare-ARC.cmd or choose a separate --package-dir")
    _check_output_dirs(package_dir, key_dir, report_path)
    loaded = load_source(source, expected_archive_sha256)
    if task_ids:
        if len(task_ids) != len(set(task_ids)):
            raise BuildError("--task-ids contains duplicates")
        missing = sorted(set(task_ids) - set(loaded.evaluation))
        if missing:
            raise BuildError(f"unknown evaluation task ids: {missing}")
        evaluation = {task_id: loaded.evaluation[task_id] for task_id in task_ids}
    else:
        evaluation = loaded.evaluation
    sanitized_tasks, answer_key = sanitize_evaluation(evaluation)
    task_count = len(sanitized_tasks)
    test_input_count = sum(len(task["test"]) for task in sanitized_tasks.values())
    train_pair_count = sum(len(task["train"]) for task in sanitized_tasks.values())
    timestamp = _parse_generated_at(generated_at)
    archive_sha = loaded.archive_sha256 or "not verified (directory source)"

    package_files: dict[str, bytes] = {}
    task_manifest_entries: list[dict[str, Any]] = []
    for task_id in sorted(sanitized_tasks):
        task_bytes = canonical_json_bytes(sanitized_tasks[task_id])
        relative = f"tasks/{task_id}.json"
        package_files[relative] = task_bytes
        task_manifest_entries.append(
            {
                "task_id": task_id,
                "path": relative,
                "sha256": sha256_bytes(task_bytes),
                "bytes": len(task_bytes),
                "test_inputs": len(sanitized_tasks[task_id]["test"]),
            }
        )

    replacements = {
        "TASK_COUNT": str(task_count),
        "TEST_INPUT_COUNT": str(test_input_count),
        "SOURCE_URL": SOURCE_URL,
        "ARCHIVE_URL": ARCHIVE_URL,
        "ARCHIVE_SHA256": archive_sha,
    }
    package_files["TASK.md"] = _render(TASK_MD, replacements).encode("utf-8")
    package_files["README.md"] = _render(README_MD, replacements).encode("utf-8")
    package_files["SOURCE.md"] = _render(SOURCE_MD, replacements).encode("utf-8")
    package_files["LICENSE"] = loaded.license_bytes
    package_files["arc_tools.py"] = ARC_TOOLS_PY.encode("utf-8")
    package_files["validate_submission.py"] = VALIDATE_SUBMISSION_PY.encode("utf-8")
    package_files["templates/predictions.json"] = canonical_json_bytes({})

    package_manifest = {
        "schema": 1,
        "package_id": package_id,
        "generated_at": timestamp,
        "source": {
            "url": SOURCE_URL,
            "license": LICENSE_NAME,
            "archive_sha256": loaded.archive_sha256,
            "archive_sha256_verified": loaded.archive_sha256_verified,
            "modification": "Removed all test outputs; retained train input/output and test input.",
        },
        "sanitized": True,
        "task_count": task_count,
        "test_input_count": test_input_count,
        "train_pair_count": train_pair_count,
        "tasks": task_manifest_entries,
    }
    package_files["manifest.json"] = canonical_json_bytes(package_manifest)

    key_files: dict[str, bytes] = {
        "answer-key.json": canonical_json_bytes(answer_key),
        "score.py": SCORE_PY.encode("utf-8"),
    }
    key_manifest = {
        "schema": 1,
        "key_id": package_id,
        "generated_at": timestamp,
        "task_count": task_count,
        "test_input_count": test_input_count,
        "answer_key": {
            "path": "answer-key.json",
            "sha256": sha256_bytes(key_files["answer-key.json"]),
            "bytes": len(key_files["answer-key.json"]),
        },
        "scorer": {
            "path": "score.py",
            "sha256": sha256_bytes(key_files["score.py"]),
            "bytes": len(key_files["score.py"]),
        },
    }
    key_files["manifest.json"] = canonical_json_bytes(key_manifest)

    _write_outputs(package_dir, package_files, "package-dir")
    _write_outputs(key_dir, key_files, "key-dir")

    output_entries: list[dict[str, Any]] = []
    for directory, files, label in (
        (package_dir, package_files, "package"),
        (key_dir, key_files, "answer_key"),
    ):
        for relative in sorted(files):
            data = files[relative]
            output_entries.append(
                {
                    "kind": label,
                    "path": _display_path(directory / relative),
                    "sha256": sha256_bytes(data),
                    "bytes": len(data),
                }
            )

    report = {
        "schema": 1,
        "generated_at": timestamp,
        "source": {
            "type": loaded.source_type,
            "path": _display_path(loaded.source_path),
            "url": SOURCE_URL,
            "license": LICENSE_NAME,
            "archive_sha256": loaded.archive_sha256,
            "expected_archive_sha256": expected_archive_sha256,
            "archive_sha256_verified": loaded.archive_sha256_verified,
        },
        "counts": {
            "training_tasks": len(loaded.training),
            "evaluation_tasks": task_count,
            "train_pairs": train_pair_count,
            "test_inputs": test_input_count,
        },
        "subset_task_ids": task_ids or [],
        "validation": {
            "training_count_exact": len(loaded.training) == EXPECTED_TRAINING_COUNT,
            "evaluation_count_exact": task_count == (len(task_ids) if task_ids else EXPECTED_EVALUATION_COUNT),
            "evaluation_txt_unique": len(loaded.evaluation_order) == len(set(loaded.evaluation_order)),
            "evaluation_txt_matches_files": set(loaded.evaluation_order) == set(loaded.evaluation),
            "task_keys_exact": True,
            "pair_keys_exact": True,
            "grids_rectangular_1_to_30_and_ints_0_to_9": True,
            "filenames_match_ids": True,
            "test_outputs_removed": True,
        },
        "package": {
            "path": _display_path(package_dir),
            "task_count": task_count,
            "test_input_count": test_input_count,
            "total_bytes": sum(len(data) for data in package_files.values()),
            "manifest_sha256": sha256_bytes(package_files["manifest.json"]),
        },
        "answer_key": {
            "path": _display_path(key_dir),
            "task_count": task_count,
            "test_input_count": test_input_count,
            "total_bytes": sum(len(data) for data in key_files.values()),
            "manifest_sha256": sha256_bytes(key_files["manifest.json"]),
        },
        "outputs": output_entries,
        "report_self_hash": "excluded to avoid self-reference",
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_bytes(canonical_json_bytes(report))
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="extracted repository root or ZIP (no machine-specific default)")
    parser.add_argument("--package-dir", type=Path, default=DEFAULT_PACKAGE_DIR)
    parser.add_argument("--key-dir", type=Path, default=DEFAULT_KEY_DIR)
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT)
    parser.add_argument(
        "--expected-archive-sha256",
        default=EXPECTED_ARCHIVE_SHA256,
        help="required SHA256 for ZIP sources; pass an empty string to disable",
    )
    parser.add_argument("--generated-at", help="optional ISO8601 timestamp for reproducible output")
    parser.add_argument("--task-ids", help="optional comma-separated evaluation task ids for a subset package")
    parser.add_argument("--package-id", default="ARC-AGI-2-PUBLIC", help="package/key id for subset builds")
    args = parser.parse_args(argv)

    try:
        task_ids = [item.strip() for item in args.task_ids.split(",") if item.strip()] if args.task_ids else None
        report = build_package(
            source=args.source,
            package_dir=args.package_dir,
            key_dir=args.key_dir,
            report_path=args.report,
            expected_archive_sha256=args.expected_archive_sha256 or None,
            generated_at=args.generated_at,
            task_ids=task_ids,
            package_id=args.package_id,
        )
    except (BuildError, OSError) as exc:
        print(f"build failed: {exc}", file=sys.stderr)
        return 2
    print(
        json.dumps(
            {
                "ok": True,
                "tasks": report["counts"]["evaluation_tasks"],
                "test_inputs": report["counts"]["test_inputs"],
                "package_total_bytes": report["package"]["total_bytes"],
                "report": _display_path(args.report),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
