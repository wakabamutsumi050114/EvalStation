"""Prepare both host answer files. Never rewrite a candidate package."""
import argparse
import hashlib
import importlib
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
from exam_console.race import PAPERS, pack_ok

arc = importlib.import_module("build-arc-agi2-package")
PAPERS_ARC = ("ARC-AGI-2-SMOKE-5", "ARC-AGI-2-PUBLIC")


def inspect_path(path, directory):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected(info.st_mode) or getattr(info, "st_file_attributes", 0) & 1024:
        raise ValueError("请使用真实的本地文件和目录，避免符号链接或重解析点。")
    return True


def check(root):
    base = root / "answer-keys"
    inspect_path(base, True)
    found = {}
    for paper in PAPERS_ARC:
        if not pack_ok(root, paper):
            raise ValueError(f"{paper} 试卷校验失败。请在新目录解压原版，勿重建或覆盖试卷。")
        folder = base / paper
        inspect_path(folder, True)
        target = folder / "answer-key.json"
        found[paper] = inspect_path(target, False)
        if found[paper] and arc.sha256_file(target) != PAPERS[paper][3]:
            raise ValueError(f"{paper} 已有资料不匹配，已保留。请在全新目录准备。")
    return found


def prepare(root, source):
    found = check(root)
    if all(found.values()):
        return found
    if not source.is_dir() and (not source.is_file() or arc.sha256_file(source) != arc.EXPECTED_ARCHIVE_SHA256):
        raise ValueError("ZIP 不匹配。请核对来源，或选择已解压的官方仓库根目录以逐题校验。")
    loaded = arc.load_source(source, arc.EXPECTED_ARCHIVE_SHA256)
    tasks, keys = arc.sanitize_evaluation(loaded.evaluation)
    pending = {}
    for paper in PAPERS_ARC:
        files = sorted((root / "packages" / paper / "tasks").glob("*.json"))
        ids = [f.stem for f in files]
        if len(ids) != PAPERS[paper][0] or any(
            f.stem not in tasks or arc.canonical_json_bytes(tasks[f.stem]) != f.read_bytes() for f in files
        ):
            raise ValueError(f"{paper} 题面不匹配。请使用配套版本。")
        payload = arc.canonical_json_bytes({name: keys[name] for name in ids})
        if hashlib.sha256(payload).hexdigest() != PAPERS[paper][3]:
            raise ValueError(f"{paper} 答案摘要不匹配。未导入。")
        if not found[paper]:
            pending[paper] = payload
    # Validate both papers first. Publish only complete files without replacing existing data.
    for paper, payload in pending.items():
        folder = root / "answer-keys" / paper
        for entry in (folder.parent, folder):
            entry.mkdir(mode=0o700, exist_ok=True)
            if not inspect_path(entry, True):
                raise OSError("missing directory")
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as handle:
            stage = Path(handle.name)
        try:
            stage.write_bytes(payload)
            target = folder / "answer-key.json"
            if os.name == "nt":
                os.rename(stage, target)  # Windows refuses existing destinations.
            else:
                os.link(stage, target)
        finally:
            stage.unlink(missing_ok=True)
    return check(root)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--source", type=Path, help="ARC-AGI-2 repository folder or matching ZIP")
    group.add_argument("--check", action="store_true", help="read-only check")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        current = check(ROOT)
        if not all(current.values()) and not args.check:
            source = args.source
            if source is None and not args.json:
                print("请先下载官方 ARC-AGI-2 数据。只读取本机文件，不联网、不改试卷。")
                print(arc.ARCHIVE_URL)
                value = input("粘贴 ZIP 或已解压仓库的路径，直接回车退出 > ").strip().strip('"')
                if value:
                    source = Path(value)
            if source is not None:
                current = prepare(ROOT, source)
        result = dict(ok=all(current.values()), papers=current, model_calls=0,
                      message="两套 ARC 评分资料已就绪。" if all(current.values()) else "尚未就绪。请运行 Prepare-ARC.cmd 或使用 --source 指定数据。")
    except (arc.BuildError, OSError, ValueError, EOFError, zipfile.BadZipFile, KeyError, RuntimeError) as exc:
        safe = str(exc) if type(exc) is ValueError and str(exc).startswith(("ZIP 不匹配","ARC-AGI-2-", "请使用真实")) else "无法读取或校验资料，请检查来源、目录权限和文件完整性。"
        result = dict(ok=False, model_calls=0, message=safe)
    print(json.dumps(result, ensure_ascii=False) if args.json else result["message"])
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
