"""Offline compatibility and score provenance in the lightweight path."""
import ast
import json
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "scripts/evalstation.py"
GOOD = b'{"paper":"N1-260415","orders":["J","B","A","G"],"finish":[13,10,17,26],"stock":[2,0,2,2],"rule":[5,7,3,5]}'


class QuickOffline(unittest.TestCase):
    def cli(self, *args, raw=b"", code=0):
        r = subprocess.run([sys.executable, "-I", "-B", str(CLI), *args],
                           input=raw, capture_output=True, timeout=10)
        self.assertEqual(r.returncode, code, r.stderr)
        return json.loads(r.stdout)

    def test_prompt_only(self):
        data = self.cli("--paper", "260415", "--json")
        self.assertEqual(set(data), {"paper", "prompt"})
        self.assertIn("N1-260415", data["prompt"])
        self.assertNotIn('["J","B","A","G"]', data["prompt"])

    def test_grade(self):
        result = self.cli("--grade-stdin", "260415", raw=b"\xef\xbb\xbf" + GOOD)
        self.assertEqual(result["mode"], "offline-answer")
        self.assertEqual(result["model_calls"], 0)
        self.assertEqual(result["total"], 100)
        self.assertFalse(result["real_sandbox"])
        self.assertFalse(result["api_key_used"])
        self.assertEqual(self.cli("--grade-stdin", "260415",
                                  raw=GOOD.replace(b"2,0,2,2", b"1,1,1,1"))["total"], 75)

    def test_reject(self):
        for data in (b"\xff", b" " * 65537, b"{}", GOOD.replace(b"415", b"416")):
            r = self.cli("--grade-stdin", "260415", raw=data, code=2)
            self.assertFalse(r["scored"])
            self.assertNotIn("total", r)

    def test_offline_syntax(self):
        for path in [CLI] + [ROOT / "src/exam_console" / (name + ".py")
                             for name in ("__init__", "quick", "gateway", "vault", "try_offline")]:
            ast.parse(path.read_text(encoding="utf8"), feature_version=(3, 8))
