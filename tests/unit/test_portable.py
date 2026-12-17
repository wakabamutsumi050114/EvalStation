import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]
from scripts import starter as ui, build_portable as bundle
from exam_console import quick


def checks(*missing):
    names = ["folder","port","paper","policy","wsl","wsl2","mount","docker","linuxpy","sdk","images"]
    return dict(distro="Ubuntu-24.04" if "wsl" not in missing else None,
                checks=[dict(code=k,ok=k not in missing) for k in names])


class Portable(unittest.TestCase):
    def test_reject_untrusted_archive_before_extraction(self):
        with self.assertRaises(ValueError):
            bundle.runtime_files(b"sample")

    def test_lite_has_no_setup(self):
        with patch.object(ui.guide,"detect") as formal, patch.object(ui.guide,"probe") as wsl, \
                patch.object(ui, "execute") as execute:
            data = ui.agent("lite")
            self.assertIsNone(data["plan"])
            self.assertEqual(data["model_calls"],0)
            self.assertTrue(next(x["ok"] for x in data["checks"] if x["code"]=="grader"))
            self.assertFalse(ui.agent("lite","ubuntu","anything")["passed"])
            formal.assert_not_called()
            execute.assert_not_called()
            wsl.assert_not_called()

    def test_approval_and_recheck(self):
        plan=dict(action="sandbox",fingerprint="1234567890123456")
        initial=dict(passed=False,plan=plan)
        with patch.object(ui,"assess",return_value=initial) as inspect, patch.object(ui,"execute") as run:
            for args in [(), ("sandbox",None),("docker",plan["fingerprint"]),("sandbox","old")]:
                self.assertFalse(ui.agent("sandbox",*args)["passed"])
            run.assert_not_called()
            inspect.side_effect=[initial,dict(passed=True,plan=None)]
            result=ui.agent("sandbox","sandbox",plan["fingerprint"])
            self.assertTrue(result["passed"] and result["attempt"]["rechecked"])
            run.assert_called_once_with(initial)
            inspect.side_effect=[initial,dict(passed=False,plan=plan)]
            self.assertFalse(ui.agent("sandbox","sandbox",plan["fingerprint"])["passed"])

    def test_action_boundaries(self):
        self.assertIsNone(ui.action(checks()))
        self.assertIsNone(ui.action(checks("port","sdk")))
        self.assertIsNone(ui.action(checks("wsl2","images")))
        self.assertEqual(ui.action(checks("sdk"))[0],"sandbox")
        with patch.dict(ui.os.environ,{"EXAM_WSL_DISTRO":""}):
            self.assertIsNone(ui.action(checks("wsl")))
            self.assertIsNone(ui.action(dict(checks("wsl"),wsl_list_ok=False)))
            self.assertEqual(ui.action(dict(checks("wsl"),wsl_list_ok=True))[0],"ubuntu")
        with patch.object(ui.guide,"probe",return_value=(True,b"")):
            self.assertEqual(ui.action(checks("linuxpy"))[0],"venv")
        with patch.object(ui.guide,"probe",return_value=(False,b"")),patch.object(Path,"exists",return_value=False):
            self.assertEqual(ui.action(checks("docker"))[0],"docker")

    def test_installer_cannot_reformat_storage(self):
        script = (ROOT/"scripts/setup-wsl.sh").read_text(encoding="utf8")
        for command in ("mkfs.", "/etc/fstab", "sudo truncate", "sudo mount"):
            self.assertNotIn(command, script)
        line = next(x for x in script.splitlines() if "--xfs-dataroot)" in x)
        self.assertIn("exit 2", line)
        self.assertLess(script.index(line), script.index("mkdir "))

    def test_wsl_version(self):
        with patch.object(ui.guide,"probe",return_value=(True,"* Ubuntu Running 2\r\nDebian Stopped 1".encode("utf-16-le"))):
            self.assertTrue(ui.wsl2("Ubuntu"))
            self.assertFalse(ui.wsl2("Debian"))

    def test_desk_fixture(self):
        import re
        for seed in ("260415","100001","999999"):
            prompt,key=quick.make_desk(seed)
            self.assertEqual(quick.make_desk(seed),(prompt,key))
            self.assertEqual(quick.grade_desk(key,json.dumps(key))["total"],100)
            fields=["room","time","count","host"]
            for i,team in enumerate("甲乙丙丁"):
                first,change,cancel=sorted(line for line in prompt.splitlines() if line.startswith("08:") and team+"组" in line)
                values=re.fullmatch(r"08:00 .组在(..)，(\d\d):(\d\d)开始，备(\d+)份，(.)负责。",first)
                update=re.fullmatch(r"08:10 .组改到(..)，推迟15分钟，追加(\d+)份，由(.)接手。",change)
                minute=int(values[2])*60+int(values[3])+(0 if "时间" in cancel else 15)
                actual=[values[1] if "场地" in cancel else update[1],
                        "%02d:%02d"%divmod(minute,60),
                        int(values[4])+(0 if "份数" in cancel else int(update[2])),
                        values[5] if "负责人" in cancel else update[3]]
                self.assertEqual(actual,[key[k][i] for k in fields])
            self.assertEqual(quick.grade_desk(key,json.dumps(dict(key,host=["错"]*4)))["total"],75)
            with self.assertRaises(quick.Halt):
                quick.grade_desk(key,json.dumps(dict(key,count=[True]*4)))
            with self.assertRaises(quick.Halt):
                quick.grade_desk(key,json.dumps(dict(key,paper="wrong")))
