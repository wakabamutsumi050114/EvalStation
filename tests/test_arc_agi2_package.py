"""Offline tests for the ARC-AGI-2 public package builder.

The suite creates a synthetic 1000-training/120-evaluation repository in a
temporary directory, builds both package and host key, and exercises the emitted
validator and scorer.  It does not need Docker, OpenSandbox, DSH, or the downloaded
ARC archive.

Run:
    python -m unittest discover -s tests -p 'test_arc_agi2_package.py' -v
"""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BUILDER_PATH = PROJECT_ROOT / "scripts" / "build-arc-agi2-package.py"


def load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_task(test_count: int) -> dict[str, Any]:
    return {
        "train": [{"input": [[1]], "output": [[2]]}],
        "test": [{"input": [[3]]} for _ in range(test_count)],
    }


def add_test_outputs(task: dict[str, Any]) -> dict[str, Any]:
    task = copy.deepcopy(task)
    for pair in task["test"]:
        # This sentinel never occurs in candidate-visible inputs or train data.
        pair["output"] = [[9, 9, 9, 9]]
    return task


class ArcAgi2PackageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory(prefix="arc-agi2-package-test-")
        cls.tmp = Path(cls._tmp.name)
        cls.source = cls.tmp / "ARC-AGI-2-main"
        cls.package_dir = cls.tmp / "package"
        cls.key_dir = cls.tmp / "key"
        cls.report_path = cls.tmp / "report.json"
        cls.builder = load_module(BUILDER_PATH, "arc_agi2_builder_under_test")

        training_dir = cls.source / "data" / "training"
        evaluation_dir = cls.source / "data" / "evaluation"
        training_dir.mkdir(parents=True)
        evaluation_dir.mkdir(parents=True)
        for index in range(1000):
            write_json(training_dir / f"{index:08x}.json", add_test_outputs(make_task(1)))
        eval_ids = [f"{0x10000000 + index:08x}" for index in range(120)]
        for task_id in eval_ids:
            write_json(evaluation_dir / f"{task_id}.json", make_task(1))
        # Mirror the public evaluation distribution: 75x1, 43x2, 2x3 = 167.
        for task_id in eval_ids[75:118]:
            write_json(evaluation_dir / f"{task_id}.json", make_task(2))
        for task_id in eval_ids[118:120]:
            write_json(evaluation_dir / f"{task_id}.json", make_task(3))
        (cls.source / "data" / "evaluation.txt").write_text(
            "\n".join(reversed(eval_ids)) + "\n", encoding="utf-8"
        )
        (cls.source / "LICENSE").write_text(
            "Apache License\nVersion 2.0\nSynthetic test license notice.\n", encoding="utf-8"
        )

        # The builder validates source test outputs, so the on-disk source must
        # contain them even though the emitted candidate package must not.
        for task_id in eval_ids:
            path = evaluation_dir / f"{task_id}.json"
            write_json(path, add_test_outputs(read_json(path)))

        cls.report = cls.builder.build_package(
            source=cls.source,
            package_dir=cls.package_dir,
            key_dir=cls.key_dir,
            report_path=cls.report_path,
            expected_archive_sha256=None,
            generated_at="2026-12-12T00:00:00Z",
        )
        cls.validator = load_module(
            cls.package_dir / "validate_submission.py", "arc_validator_under_test"
        )
        cls.scorer = load_module(cls.key_dir / "score.py", "arc_scorer_under_test")
        cls.tools = load_module(cls.package_dir / "arc_tools.py", "arc_tools_under_test")
        cls.answer_key = read_json(cls.key_dir / "answer-key.json")

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def test_source_counts_and_evaluation_list(self) -> None:
        loaded = self.builder.load_source(self.source)
        self.assertEqual(len(loaded.training), 1000)
        self.assertEqual(len(loaded.evaluation), 120)
        self.assertEqual(len(loaded.evaluation_order), 120)
        self.assertEqual(len(set(loaded.evaluation_order)), 120)
        self.assertEqual(set(loaded.evaluation_order), set(loaded.evaluation))

    def test_subset_build_uses_requested_task_ids(self) -> None:
        subset_ids = sorted(self.builder.load_source(self.source).evaluation)[:5]
        package_dir = self.tmp / "subset-package"
        key_dir = self.tmp / "subset-key"
        report_path = self.tmp / "subset-report.json"
        report = self.builder.build_package(
            source=self.source,
            package_dir=package_dir,
            key_dir=key_dir,
            report_path=report_path,
            expected_archive_sha256=None,
            generated_at="2026-12-12T00:00:00Z",
            task_ids=subset_ids,
            package_id="ARC-AGI-2-SMOKE-5",
        )
        self.assertEqual(report["counts"]["evaluation_tasks"], 5)
        self.assertTrue(all(report["validation"].values()))
        manifest = read_json(package_dir / "manifest.json")
        self.assertEqual(manifest["package_id"], "ARC-AGI-2-SMOKE-5")
        self.assertEqual([item["task_id"] for item in manifest["tasks"]], subset_ids)
        self.assertEqual(set(read_json(key_dir / "answer-key.json")), set(subset_ids))

    def test_package_has_120_sanitized_tasks(self) -> None:
        task_files = sorted((self.package_dir / "tasks").glob("*.json"))
        self.assertEqual(len(task_files), 120)
        loaded = self.builder.load_source(self.source)
        for task_id, source_task in loaded.evaluation.items():
            with self.subTest(task_id=task_id):
                task = read_json(self.package_dir / "tasks" / f"{task_id}.json")
                self.assertEqual(set(task), {"train", "test"})
                self.assertEqual(
                    task["train"],
                    [{"input": pair["input"], "output": pair["output"]} for pair in source_task["train"]],
                )
                self.assertEqual(task["test"], [{"input": pair["input"]} for pair in source_task["test"]])
                for pair in task["test"]:
                    self.assertEqual(set(pair), {"input"})
                    self.assertNotIn("output", pair)

    def test_answer_key_is_not_in_package(self) -> None:
        self.assertFalse((self.package_dir / "answer-key.json").exists())
        self.assertFalse((self.package_dir / "score.py").exists())
        self.assertFalse((self.package_dir / "answer-keys").exists())
        for path in self.package_dir.rglob("*"):
            if path.is_file():
                self.assertNotIn(b"[9,9,9,9]", path.read_bytes(), str(path))

    def test_manifest_hashes_and_counts(self) -> None:
        manifest = read_json(self.package_dir / "manifest.json")
        self.assertEqual(manifest["task_count"], 120)
        self.assertEqual(manifest["test_input_count"], 167)
        self.assertEqual(len(manifest["tasks"]), 120)
        self.assertEqual(sum(item["test_inputs"] for item in manifest["tasks"]), 167)
        for item in manifest["tasks"]:
            path = self.package_dir / item["path"]
            self.assertEqual(sha256(path), item["sha256"])
            self.assertEqual(path.stat().st_size, item["bytes"])

        key_manifest = read_json(self.key_dir / "manifest.json")
        self.assertEqual(key_manifest["task_count"], 120)
        self.assertEqual(key_manifest["test_input_count"], 167)
        for key in ("answer_key", "scorer"):
            item = key_manifest[key]
            self.assertEqual(sha256(self.key_dir / item["path"]), item["sha256"])
            self.assertEqual((self.key_dir / item["path"]).stat().st_size, item["bytes"])

    def test_report_hashes_and_package_size(self) -> None:
        report = read_json(self.report_path)
        self.assertEqual(report["counts"]["training_tasks"], 1000)
        self.assertEqual(report["counts"]["evaluation_tasks"], 120)
        self.assertEqual(report["counts"]["test_inputs"], 167)
        self.assertTrue(all(report["validation"].values()))
        package_files = [path for path in self.package_dir.rglob("*") if path.is_file()]
        key_files = [path for path in self.key_dir.rglob("*") if path.is_file()]
        self.assertEqual(report["package"]["total_bytes"], sum(path.stat().st_size for path in package_files))
        self.assertEqual(len(report["outputs"]), len(package_files) + len(key_files))
        for item in report["outputs"]:
            path = Path(item["path"])
            if not path.is_absolute():
                path = PROJECT_ROOT / path
            self.assertTrue(path.is_file(), item["path"])
            self.assertEqual(sha256(path), item["sha256"])
            self.assertEqual(path.stat().st_size, item["bytes"])

    def test_validator_accepts_perfect_and_does_not_check_answers(self) -> None:
        expected = self.validator.load_expected(self.package_dir)
        perfect = self.validator.validate_predictions(self.answer_key, expected)
        self.assertTrue(perfect["valid"])
        wrong_but_well_formed = copy.deepcopy(self.answer_key)
        first_task = sorted(wrong_but_well_formed)[0]
        wrong_but_well_formed[first_task][0][0][0] = 0
        report = self.validator.validate_predictions(wrong_but_well_formed, expected)
        self.assertTrue(report["valid"])

    def test_validator_rejects_missing_extra_invalid_and_count_mismatch(self) -> None:
        expected = self.validator.load_expected(self.package_dir)
        first_task = sorted(expected)[0]

        missing = copy.deepcopy(self.answer_key)
        del missing[first_task]
        report = self.validator.validate_predictions(missing, expected)
        self.assertFalse(report["valid"])
        self.assertEqual(report["missing"], [first_task])

        extra = copy.deepcopy(self.answer_key)
        extra["ffffffff"] = [[[1]]]
        report = self.validator.validate_predictions(extra, expected)
        self.assertFalse(report["valid"])
        self.assertEqual(report["extra"], ["ffffffff"])

        short = copy.deepcopy(self.answer_key)
        short[first_task] = []
        report = self.validator.validate_predictions(short, expected)
        self.assertFalse(report["valid"])
        self.assertTrue(report["missing_test_outputs"])

        long = copy.deepcopy(self.answer_key)
        long[first_task].append([[1]])
        report = self.validator.validate_predictions(long, expected)
        self.assertFalse(report["valid"])
        self.assertTrue(report["extra_test_outputs"])

        ragged = copy.deepcopy(self.answer_key)
        ragged[first_task][0] = [[1], [2, 3]]
        report = self.validator.validate_predictions(ragged, expected)
        self.assertFalse(report["valid"])
        self.assertTrue(report["invalid"])

        boolean = copy.deepcopy(self.answer_key)
        boolean[first_task][0] = [[True]]
        report = self.validator.validate_predictions(boolean, expected)
        self.assertFalse(report["valid"])
        self.assertTrue(report["invalid"])

        report = self.validator.validate_predictions([], expected)
        self.assertFalse(report["valid"])
        self.assertIn("root must be a JSON object", report["invalid"][0]["reason"])

    def test_scorer_perfect_missing_wrong_extra_and_invalid(self) -> None:
        perfect = self.scorer.score_predictions(self.answer_key, self.answer_key)
        self.assertEqual(perfect["task_accuracy"], 1.0)
        self.assertEqual(perfect["test_input_accuracy"], 1.0)
        self.assertTrue(perfect["exact_match"])
        self.assertEqual(perfect["passed_tasks"], 120)
        self.assertEqual(perfect["passed_test_inputs"], 167)

        first_task = sorted(self.answer_key)[0]
        missing = copy.deepcopy(self.answer_key)
        del missing[first_task]
        report = self.scorer.score_predictions(missing, self.answer_key)
        self.assertEqual(report["missing"], [first_task])
        self.assertAlmostEqual(report["task_accuracy"], 119 / 120)
        self.assertAlmostEqual(report["test_input_accuracy"], 166 / 167)
        self.assertFalse(report["exact_match"])

        two_test_task = next(task_id for task_id, outputs in self.answer_key.items() if len(outputs) == 2)
        wrong = copy.deepcopy(self.answer_key)
        wrong[two_test_task][0][0][0] = 0
        report = self.scorer.score_predictions(wrong, self.answer_key)
        self.assertEqual(report["wrong"], [{"task_id": two_test_task, "test_index": 0}])
        self.assertAlmostEqual(report["task_accuracy"], 119 / 120)
        self.assertAlmostEqual(report["test_input_accuracy"], 166 / 167)
        self.assertFalse(report["exact_match"])

        extra = copy.deepcopy(self.answer_key)
        extra["ffffffff"] = [[[1]]]
        report = self.scorer.score_predictions(extra, self.answer_key)
        self.assertEqual(report["extra"], ["ffffffff"])
        self.assertEqual(report["task_accuracy"], 1.0)
        self.assertFalse(report["exact_match"])

        invalid = copy.deepcopy(self.answer_key)
        invalid[first_task][0] = [[10]]
        report = self.scorer.score_predictions(invalid, self.answer_key)
        self.assertTrue(report["invalid"])
        self.assertFalse(report["exact_match"])

    def test_scorer_cli_reads_frozen_submission_and_writes_json(self) -> None:
        session_dir = self.tmp / "session"
        frozen = session_dir / "frozen"
        frozen.mkdir(parents=True)
        write_json(frozen / "predictions.json", self.answer_key)
        json_out = self.tmp / "score-report.json"
        command = [
            sys.executable,
            str(self.key_dir / "score.py"),
            "--submission-dir",
            str(session_dir),
            "--json-out",
            str(json_out),
        ]
        completed = subprocess.run(command, capture_output=True, text=True, check=False)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertTrue(json.loads(completed.stdout)["exact_match"])
        self.assertTrue(read_json(json_out)["exact_match"])

        wrong = copy.deepcopy(self.answer_key)
        first_task = sorted(wrong)[0]
        wrong[first_task][0][0][0] = 0
        write_json(frozen / "predictions.json", wrong)
        completed = subprocess.run(command, capture_output=True, text=True, check=False)
        self.assertEqual(completed.returncode, 1, completed.stderr)
        self.assertFalse(json.loads(completed.stdout)["exact_match"])

    def test_arc_tools_list_render_and_write(self) -> None:
        tasks = self.tools.list_tasks()
        self.assertEqual(len(tasks), 120)
        self.assertEqual(sum(item["test_inputs"] for item in tasks), 167)
        self.assertEqual(self.tools.render_grid([[1, 2], [3, 4]]), "1 2\n3 4")
        loaded = self.tools.load_task(tasks[0]["task_id"])
        self.assertEqual(set(loaded), {"train", "test"})
        output = self.tmp / "predictions.json"
        self.tools.write_predictions({"0934a4d8": [[[1, 2]]]}, output)
        self.assertEqual(read_json(output), {"0934a4d8": [[[1, 2]]]})

    def test_zip_source_and_archive_hash(self) -> None:
        archive_path = self.tmp / "ARC-AGI-2-main.zip"
        with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(self.source.rglob("*")):
                if path.is_file():
                    archive.write(path, Path("ARC-AGI-2-main") / path.relative_to(self.source))
        archive_sha = sha256(archive_path)
        zip_package = self.tmp / "zip-package"
        zip_key = self.tmp / "zip-key"
        zip_report = self.tmp / "zip-report.json"
        report = self.builder.build_package(
            source=archive_path,
            package_dir=zip_package,
            key_dir=zip_key,
            report_path=zip_report,
            expected_archive_sha256=archive_sha,
            generated_at="2026-12-12T00:00:00Z",
        )
        self.assertEqual(report["source"]["type"], "zip")
        self.assertEqual(report["source"]["archive_sha256"], archive_sha)
        self.assertTrue(report["source"]["archive_sha256_verified"])
        self.assertEqual(read_json(zip_key / "answer-key.json"), self.answer_key)
        for path in (self.package_dir / "tasks").glob("*.json"):
            self.assertEqual(path.read_bytes(), (zip_package / "tasks" / path.name).read_bytes())

    def test_strict_grid_and_task_validation(self) -> None:
        bad_grids = [
            [],
            [[]],
            [[1], [2, 3]],
            [[10]],
            [[True]],
            [[0] * 31],
            [[0]] * 31,
        ]
        for grid in bad_grids:
            with self.subTest(grid=grid):
                with self.assertRaises(self.builder.BuildError):
                    self.builder.validate_grid(grid, "bad")
        with self.assertRaises(self.builder.BuildError):
            self.builder.validate_task({"train": [], "test": [], "extra": 1}, "0934a4d8")
        with self.assertRaises(self.builder.BuildError):
            self.builder.validate_task(
                {"train": [{"input": [[1]], "output": [[2]], "extra": 3}], "test": [{"input": [[3]], "output": [[4]]}]},
                "0934a4d8",
            )

    def test_duplicate_evaluation_id_is_rejected(self) -> None:
        duplicate_source = self.tmp / "duplicate-source"
        shutil.copytree(self.source, duplicate_source)
        evaluation_file = duplicate_source / "data" / "evaluation.txt"
        lines = evaluation_file.read_text(encoding="utf-8").splitlines()
        lines[1] = lines[0]
        evaluation_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        with self.assertRaises(self.builder.BuildError):
            self.builder.load_source(duplicate_source)

    def test_builder_refuses_unexpected_files_in_output_directory(self) -> None:
        package = self.tmp / "package-with-extra"
        package.mkdir()
        (package / "unowned.txt").write_text("keep me", encoding="utf-8")
        with self.assertRaises(self.builder.BuildError):
            self.builder.build_package(
                source=self.source,
                package_dir=package,
                key_dir=self.tmp / "key-with-extra",
                report_path=self.tmp / "extra-report.json",
                expected_archive_sha256=None,
                generated_at="2026-12-12T00:00:00Z",
            )
        self.assertEqual((package / "unowned.txt").read_text(encoding="utf-8"), "keep me")


if __name__ == "__main__":
    unittest.main()
