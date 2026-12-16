"""Offline checks for the public entry points. No real answers or credentials."""
from pathlib import Path
import json
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "scripts")]
import build_release as release
from scripts import prepare_arc as prep, first_run
from exam_console import race


class Preparation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="试卷 复验 ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "upstream"
        self.data = self.source / "data"
        for paper in prep.PAPERS_ARC:
            shutil.copytree(ROOT / "packages" / paper, self.root / "packages" / paper)
        for name in ("training", "evaluation"):
            (self.data / name).mkdir(parents=True)
        shutil.copyfile(self.root / "packages" / prep.PAPERS_ARC[1] / "LICENSE", self.source / "LICENSE")
        for i in range(1000):
            (self.data / "training" / f"{i:08x}.json").write_text(
                '{"train":[{"input":[[0]],"output":[[1]]}],"test":[{"input":[[2]],"output":[[3]]}]}',
                encoding="utf8")
        output = {}
        for f in (self.root / "packages" / prep.PAPERS_ARC[1] / "tasks").glob("*.json"):
            task = json.loads(f.read_bytes())
            for item in task["test"]:
                item["output"] = [[0]]
            output[f.stem] = [[[0]] for _ in task["test"]]
            (self.data / "evaluation" / f.name).write_bytes(prep.arc.canonical_json_bytes(task))
        (self.data / "evaluation.txt").write_text("\n".join(sorted(output)), encoding="utf8")
        pins = {}
        for paper in prep.PAPERS_ARC:
            folder = self.root / "packages" / paper / "tasks"
            subset = {f.stem: output[f.stem] for f in folder.glob("*.json")}
            digest = prep.arc.sha256_bytes(prep.arc.canonical_json_bytes(subset))
            pins[paper] = (*race.PAPERS[paper][:3], digest)
        self.enterContext(patch.dict(race.PAPERS, pins))

    def test_both_papers_idempotent(self):
        self.assertFalse(any(prep.check(self.root).values()))
        self.assertTrue(all(prep.prepare(self.root, self.source).values()))
        files = [race.answer_path(self.root, p) for p in prep.PAPERS_ARC]
        times = [f.stat().st_mtime_ns for f in files]
        self.assertTrue(all(prep.prepare(self.root, self.source).values()))
        self.assertEqual(times, [f.stat().st_mtime_ns for f in files])
        for p in prep.PAPERS_ARC:
            self.assertTrue(race.pack_ok(self.root, p))
        self.assertFalse(any("answer-keys" in p.parts for p in release.included_files(self.root)[0]))

    def test_no_overwrite(self):
        target = self.root / "answer-keys" / prep.PAPERS_ARC[1] / "answer-key.json"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"existing")
        with self.assertRaises(ValueError):
            prep.prepare(self.root, self.source)
        self.assertEqual(target.read_bytes(), b"existing")
        self.assertFalse((target.parent.parent / prep.PAPERS_ARC[0]).exists())

    def test_bad_second_digest_writes_nothing(self):
        paper = prep.PAPERS_ARC[1]
        race.PAPERS[paper] = (*race.PAPERS[paper][:3], "0"*64)
        with self.assertRaisesRegex(ValueError, "答案摘要"):
            prep.prepare(self.root, self.source)
        self.assertFalse((self.root / "answer-keys").exists())

    def test_retry_after_interruption(self):
        original = prep.tempfile.NamedTemporaryFile
        def staging(*args, **kwargs):
            if kwargs["dir"].name == prep.PAPERS_ARC[1]:
                raise OSError("interrupted")
            return original(*args, **kwargs)
        with patch.object(prep.tempfile, "NamedTemporaryFile", staging), self.assertRaises(OSError):
            prep.prepare(self.root, self.source)
        self.assertEqual(list(prep.check(self.root).values()), [True, False])
        self.assertTrue(all(prep.prepare(self.root, self.source).values()))

    def test_do_not_rebuild_managed_packages(self):
        folder = self.root / "packages" / prep.PAPERS_ARC[1]
        with patch.object(prep.arc, "PROJECT_ROOT", self.root), self.assertRaises(prep.arc.BuildError):
            prep.arc.build_package(self.source, folder, self.root / "host", self.root / "log")
        self.assertTrue(race.pack_ok(self.root, prep.PAPERS_ARC[1]))

    def test_matching_zip_and_check_only(self):
        path = self.root / "verified.zip"
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for f in self.source.rglob("*"):
                if f.is_file():
                    archive.write(f, "ARC-AGI-2-main/" + f.relative_to(self.source).as_posix())
        self.assertFalse(any(prep.check(self.root).values()))
        self.assertFalse((self.root / "answer-keys").exists())
        with patch.object(prep.arc, "EXPECTED_ARCHIVE_SHA256", prep.arc.sha256_file(path)):
            self.assertTrue(all(prep.prepare(self.root, path).values()))
        self.assertTrue(all(prep.check(self.root).values()))

    def test_wrong_zip(self):
        path = self.root / "other.zip"
        path.write_bytes(b"unrelated")
        with self.assertRaises(ValueError):
            prep.prepare(self.root, path)
        self.assertFalse((self.root / "answer-keys").exists())


class Packaging(unittest.TestCase):
    def test_public_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "dist" / "example.zip"
            (root / "README.md").write_text("demo", encoding="utf8")
            output.parent.mkdir()
            output.write_bytes(b"previous")
            self.assertFalse(release.build(root, output, public=True)["ok"])
            self.assertEqual(output.read_bytes(), b"previous")
            for name in ("LICENSE", "NOTICE"):
                (root / name).write_text("fixture text", encoding="utf8")
            self.assertTrue(release.build(root, output, public=True)["ok"])
            with zipfile.ZipFile(output) as z:
                self.assertEqual(z.read("LICENSE"), b"fixture text")
                self.assertIn("NOTICE", z.namelist())

    def test_public_arc_requires_attribution(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "LICENSE").write_text("fixture", encoding="utf8")
            folder = root / "packages" / "ARC-AGI-2-PUBLIC"
            folder.mkdir(parents=True)
            (folder / "TASK.md").write_text("demo", encoding="utf8")
            output = root / "release.zip"
            result = release.build(root, output, public=True)
            self.assertFalse(result["ok"])
            self.assertFalse(output.exists())
            self.assertEqual([i["rule"] for i in result["blocking"]], ["upstream_notice_missing"] * 2)

    def test_quick_menu_does_not_touch_wsl(self):
        with patch("builtins.input", return_value="3"), patch.object(first_run, "detect_quick", return_value={"passed":True}), patch.object(first_run, "launch", return_value=0) as launch, patch.object(first_run, "probe") as probe:
            self.assertEqual(first_run.welcome(), 0)
            launch.assert_called_once_with("--models")
            probe.assert_not_called()

    def test_sandbox_requires_explicit_selection(self):
        with patch("builtins.input", side_effect=["2","4"]), patch.object(first_run, "launch", return_value=0) as launch:
            self.assertIsNone(first_run.welcome())
            launch.assert_called_once_with("--try-offline")
