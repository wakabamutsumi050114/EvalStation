"""RC3 credential-governance regression tests.

Offline and synthetic only. No Docker, DSH profile, network, model, or real
credential is used. Run with:

    python -m unittest discover -s tests/security -v
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from archive_evidence import archive  # noqa: E402
from build_release import allowed_path, build  # noqa: E402
from provision_credentials import ProvisionError, provision, read_ref  # noqa: E402
from security_redact import redact  # noqa: E402
from security_scan import scan_bytes  # noqa: E402


class SecretScanTests(unittest.TestCase):
    def test_history_reads_deleted_blobs_and_fails_on_missing_repo(self):
        import shutil
        from security_scan import scan_path
        if not shutil.which("git"):
            self.skipTest("Git unavailable")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def git(*args):
                subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                                "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false", *args],
                               cwd=root, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            git("init", "-q")
            f = root / "fixture.txt"
            f.write_bytes(b"api_key: sk-test-RC3HISTORY0123456789abcdef\n")
            git("add", "fixture.txt")
            git("commit", "-qm", "fixture")
            f.write_bytes(b"clean\n")
            git("commit", "-qam", "replace")
            report = scan_path(root, git_history=True)
            self.assertEqual(report["summary"]["history_blobs"], 2)
            self.assertEqual(report["summary"]["area_rule_counts"]["git:openai_like"], 1)
            self.assertNotIn("RC3HISTORY", json.dumps(report))
            with patch("security_scan.subprocess.run") as run, self.assertRaises(OSError):
                run.return_value.returncode = 128
                scan_path(root, git_history=True)

    def test_scanner_reports_shape_without_value(self) -> None:
        data = b"api_key: sk-test-RC3SCAN0123456789abcdef\npassword: hunter2\n"
        counts, lines, _length = scan_bytes(data, include_entropy=False)
        self.assertGreaterEqual(counts.get("openai_like", 0), 1)
        self.assertGreaterEqual(counts.get("secret_assignment", 0), 1)
        rendered = json.dumps({"counts": counts, "lines": lines})
        self.assertNotIn("RC3SCAN", rendered)
        self.assertNotIn("hunter2", rendered)

    def test_redactor_removes_synthetic_values(self) -> None:
        data = b"token=abcdef1234567890\napi_key: sk-test-RC3REDACT0123456789abcdef\n"
        safe = redact(data)
        self.assertNotIn(b"RC3REDACT", safe)
        self.assertNotIn(b"abcdef1234567890", safe)
        self.assertIn(b"REDACTED", safe)


class ProvisionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="rc3-provision-test-")
        self.root = Path(self._tmp.name)
        self.source = self.root / "source"
        self.target = self.root / "target"
        self.source.mkdir()
        (self.source / ".credentials.yaml").write_text(
            "version: 1\n"
            "records:\n"
            "  client-connection/browser-session:\n"
            "    kind: grant\n"
            "    payload:\n"
            "      secret: synthetic-browser-secret\n"
            "refs:\n"
            "  STEPFUN_API_KEY: sk-test-RC3STEP0123456789abcdef\n"
            "  QUEN_API_KEY: sk-test-RC3QUEN0123456789abcdef\n"
            "  CODINGPLAN_API_KEY: sk-test-RC3ARK0123456789abcdef\n",
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_provisions_only_selected_ref_and_preserves_source(self) -> None:
        before = (self.source / ".credentials.yaml").read_bytes()
        result = provision(source_home=self.source, target_home=self.target, ref="QUEN_API_KEY")
        self.assertTrue(result["ok"])
        self.assertEqual((self.source / ".credentials.yaml").read_bytes(), before)
        text = (self.target / ".credentials.yaml").read_text(encoding="utf-8")
        self.assertIn("QUEN_API_KEY", text)
        self.assertNotIn("STEPFUN_API_KEY", text)
        self.assertNotIn("CODINGPLAN_API_KEY", text)
        self.assertNotIn("browser-session", text)
        self.assertIn("records: {}", text)

    def test_missing_ref_fails_without_target(self) -> None:
        with self.assertRaises(ProvisionError):
            provision(source_home=self.source, target_home=self.target, ref="MISSING_API_KEY")
        self.assertFalse((self.target / ".credentials.yaml").exists())

    def test_existing_target_requires_explicit_force(self) -> None:
        provision(source_home=self.source, target_home=self.target, ref="QUEN_API_KEY")
        with self.assertRaises(ProvisionError):
            provision(source_home=self.source, target_home=self.target, ref="STEPFUN_API_KEY")
        self.assertIn("QUEN_API_KEY", (self.target / ".credentials.yaml").read_text(encoding="utf-8"))

    def test_quoted_scalar_is_supported(self) -> None:
        document = 'version: 1\nrefs:\n  QUEN_API_KEY: "sk-test-RC3QUOTED0123456789abcdef"\n'
        self.assertTrue(read_ref(document, "QUEN_API_KEY").startswith("sk-test-RC3QUOTED"))


class ArchiveTests(unittest.TestCase):
    def test_whitelist_redacts_and_excludes_home_browser_credentials(self) -> None:
        with tempfile.TemporaryDirectory(prefix="rc3-archive-test-") as tmp:
            root = Path(tmp)
            session = "rc3-test-001"
            answer = b"# answer\n\n42\n"
            files = {
                f"answers/{session}/submission.json": json.dumps(
                    {
                        "session": session,
                        "files": [{"path": "answer.md", "size": len(answer), "sha256": __import__("hashlib").sha256(answer).hexdigest()}],
                    }
                ),
                f"answers/{session}/frozen/answer.md": answer,
                f"state/sessions/{session}.json": json.dumps({"session": session}),
                "state/audit.jsonl": json.dumps({"session": session, "action": "submit", "note": "sk-test-RC3AUDIT0123456789abcdef"})
                + "\n"
                + json.dumps({"session": "other", "action": "x"})
                + "\n",
                f"state/candidates/{session}/dsh-home/.credentials.yaml": "QUEN_API_KEY: sk-test-RC3SECRET0123456789abcdef\n",
                f"state/candidates/{session}/browser-profile/Default/Cookies": "sk-test-RC3COOKIE0123456789abcdef\n",
            }
            for relative, content in files.items():
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                if isinstance(content, bytes):
                    path.write_bytes(content)
                else:
                    path.write_text(content, encoding="utf-8")
            destination = root / "evidence"
            manifest = archive(project=root, session=session, destination=destination)
            self.assertTrue(manifest["ok"], manifest["errors"])
            self.assertFalse(manifest["policy"]["archives_full_dsh_home"])
            self.assertFalse(list(destination.rglob(".credentials.yaml")))
            self.assertFalse(list(destination.rglob("Cookies")))
            archived_answer = destination / session / "answers" / session / "frozen" / "answer.md"
            self.assertEqual(archived_answer.read_bytes(), answer)
            combined = b"\n".join(path.read_bytes() for path in destination.rglob("*") if path.is_file())
            self.assertNotIn(b"RC3AUDIT", combined)
            self.assertNotIn(b"RC3SECRET", combined)
            self.assertNotIn(b"RC3COOKIE", combined)
            self.assertTrue(manifest["policy"]["authoritative_bytes_preserved"])

    def test_authoritative_secret_shape_fails_closed_without_rewriting_answer(self) -> None:
        with tempfile.TemporaryDirectory(prefix="rc3-archive-secret-test-") as tmp:
            root = Path(tmp)
            session = "rc3-test-002"
            answer = b"sk-test-RC3AUTHORITATIVE0123456789abcdef\n"
            files = {
                f"answers/{session}/submission.json": json.dumps(
                    {"session": session, "files": [{"path": "answer.md", "size": len(answer), "sha256": __import__("hashlib").sha256(answer).hexdigest()}]}
                ),
                f"answers/{session}/frozen/answer.md": answer,
            }
            for relative, content in files.items():
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                if isinstance(content, bytes):
                    path.write_bytes(content)
                else:
                    path.write_text(content, encoding="utf-8")
            destination = root / "evidence"
            manifest = archive(project=root, session=session, destination=destination)
            self.assertFalse(manifest["ok"])
            self.assertTrue(any(item["reason"] == "authoritative_secret_shape" for item in manifest["errors"]))
            self.assertEqual((root / "answers" / session / "frozen" / "answer.md").read_bytes(), answer)
            self.assertFalse((destination / session / "answers" / session / "frozen" / "answer.md").exists())


class ProfileHardeningTests(unittest.TestCase):
    def test_profiles_disable_telemetry_settings_and_host_file_remote(self) -> None:
        required = (
            "session-log-deepseek",
            "session-telemetry-otel",
            "settings-controller",
            "workspace-files",
            "terminal-controller",
            "web-fetch-http",
            "ui-deliverables",
        )
        for relative in ("exam-profile/cordis.patch.yml", "proctor-profile/cordis.patch.yml"):
            text = (PROJECT_ROOT / relative).read_text(encoding="utf-8")
            for plugin_id in required:
                self.assertIn(f"- id: {plugin_id}\n  disabled: true", text)

    def test_installer_has_no_whole_credential_copy_or_hardlink(self) -> None:
        text = (PROJECT_ROOT / "scripts/install-exam-profile.ps1").read_text(encoding="utf-8-sig")
        self.assertNotIn("New-Item -ItemType HardLink", text)
        self.assertNotIn("Copy-Item -LiteralPath $srcCred", text)
        self.assertIn("provision_credentials.py", text)

    def test_candidate_launchers_fail_closed_without_single_ref(self) -> None:
        for name in ("start-exam-session.ps1", "start-exam-session-bg.ps1"):
            text = (PROJECT_ROOT / "scripts" / name).read_text(encoding="utf-8-sig")
            self.assertIn("-CredentialRef is required", text)
            self.assertIn("-SharedHome is disabled for RC3", text)
            self.assertIn("unexpected .env in isolated candidate DSH_HOME", text)
            self.assertIn("Start-ExamChildProcess", text)

    def test_proctor_uses_isolated_home_and_dedicated_ref(self) -> None:
        text = (PROJECT_ROOT / "scripts/start-proctor-session.ps1").read_text(encoding="utf-8-sig")
        self.assertIn("state\\proctor\\dsh-home", text)
        self.assertIn("PROCTOR_API_KEY", text)
        self.assertIn("unexpected .env in isolated proctor DSH_HOME", text)
        self.assertIn("Start-ExamChildProcess", text)


class NodeSafeEnvTests(unittest.TestCase):
    def test_gateway_env_allowlist_does_not_forward_provider_or_home(self) -> None:
        script = r"""
import { buildSafeChildEnv as examEnv } from './exam-gateway/safe-env.js';
import { buildSafeChildEnv as proctorEnv } from './proctor-gateway/safe-env.js';
process.env.RC3_SYNTHETIC_API_KEY = 'sk-test-RC3NODE0123456789abcdef';
process.env.DSH_HOME = 'C:/fake/home';
for (const fn of [examEnv, proctorEnv]) {
  const env = fn({ ELECTRON_RUN_AS_NODE: '1' });
  if ('RC3_SYNTHETIC_API_KEY' in env || 'DSH_HOME' in env || 'WSLENV' in env || 'NODE_OPTIONS' in env) process.exit(2);
  if (env.ELECTRON_RUN_AS_NODE !== '1') process.exit(3);
  let refused = false;
  try { fn({ RC3_SYNTHETIC_API_KEY: 'x' }); } catch { refused = true; }
  if (!refused) process.exit(4);
}
console.log('{"ok":true}');
"""
        completed = subprocess.run(
            ["node", "--input-type=module", "-"],
            input=script,
            cwd=PROJECT_ROOT,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        self.assertEqual(completed.returncode, 0)
        self.assertTrue(json.loads(completed.stdout)["ok"])


class ReleaseTests(unittest.TestCase):
    def test_release_boundary_policy(self):
        for value in ("scripts/setup-wsl.sh", "README.zh-CN.md",
                      "packages/MIDNIGHT-01/template.json", ".env.example"):
            self.assertTrue(allowed_path(Path(value)), value)
        for value in ("src/reports/session.json", "docs/state/notes.txt",
                      "packages/unreviewed-exam/README.md", "tests/example.har",
                      "docs/.env.local", "scripts/local.credentials.yaml", "docs/profile.sqlite3"):
            self.assertFalse(allowed_path(Path(value)), value)

    def test_archive_scan_failure_preserves_previous_output(self) -> None:
        with tempfile.TemporaryDirectory(prefix="release-gate-") as tmp:
            root = Path(tmp)
            (root / "README.md").write_text("ordinary content", encoding="utf8")
            output = root / "dist" / "release.zip"
            output.parent.mkdir()
            with zipfile.ZipFile(output, "w") as archive:
                archive.writestr("README.md", "previous package")
            previous = output.read_bytes()
            results = [[], [{"rule": "test_archive_only", "count": 1}]]
            with patch("build_release.scan_for_release", side_effect=results):
                report = build(root, output)
            self.assertFalse(report["ok"])
            self.assertEqual(report["blocking"][0]["rule"], "test_archive_only")
            self.assertNotIn("output_sha256", report)
            self.assertEqual(output.read_bytes(), previous)
            self.assertFalse(list(output.parent.glob(".release-*.zip")))

    def test_release_whitelist_excludes_runtime_secrets(self) -> None:
        with tempfile.TemporaryDirectory(prefix="rc3-release-test-") as tmp:
            root = Path(tmp)
            for name in ("README.md", "MIGRATION.md", "SECURITY.md", ".gitignore", ".env.example"):
                (root / name).write_text("# synthetic release fixture\n", encoding="utf-8")
            (root / "scripts").mkdir()
            (root / "scripts" / "ok.py").write_text("VALUE = 1\n", encoding="utf-8")
            (root / "config").mkdir()
            (root / "config" / "app.toml").write_text('name = "synthetic"\n', encoding="utf-8")
            (root / "tests").mkdir()
            (root / "tests" / "fixture.py").write_text(
                "SYNTHETIC = 'sk-test-RC3RELEASE0123456789abcdef'\n", encoding="utf-8"
            )
            (root / "state").mkdir()
            (root / "state" / "server.env").write_text(
                "OPENSANDBOX_SERVER_API_KEY=sk-test-RC3RELEASESECRET0123456789abcdef\n", encoding="utf-8"
            )
            output = root / "dist" / "release.zip"
            report = build(root, output)
            self.assertTrue(report["ok"], report["blocking"])
            with zipfile.ZipFile(output, "r") as package:
                names = package.namelist()
                self.assertIn("tests/fixture.py", names)
                self.assertFalse(any(name.startswith("state/") for name in names))
                payload = b"\n".join(package.read(name) for name in names)
                self.assertNotIn(b"RC3RELEASESECRET", payload)


if __name__ == "__main__":
    unittest.main()
