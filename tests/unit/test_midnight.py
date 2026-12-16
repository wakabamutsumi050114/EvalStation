"""Synthetic probes only. No solution files, candidate code, network or paid APIs."""
import json
from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/"src"),str(ROOT/"scripts")]
import midnight as m
from exam_console.race import answer_path,pack_ok

class MidnightTests(unittest.TestCase):
    def test_pins_and_validator(self):
        self.assertTrue(pack_ok(ROOT,"MIDNIGHT-01"))
        self.assertEqual(answer_path(ROOT,"MIDNIGHT-01"),ROOT/"scripts/midnight.py")
        self.assertEqual(len(list(m.PACK.iterdir())),9)
        validator=runpy.run_path(str(m.PACK/"validate_submission.py"))["validate"]
        doc=m.load("template.json")
        self.assertFalse(validator(doc))
        doc["E"]=["1a"]*10
        self.assertFalse(validator(doc))
        doc["A"][0][0]=[False]
        self.assertTrue(validator(doc))
        doc["A"][0][0]=[3,3]
        self.assertTrue(validator(doc))
        with self.assertRaises(ValueError):
            json.loads('{"A":[],"A":[]}',object_pairs_hook=m.unique_pairs)

    def test_partial_credit(self):
        doc=m.load("template.json")
        doc["A"][0][0]=[True]
        doc["B"][0][0]=1
        doc["C"][0]="N"
        doc["D"][0]="A"
        with patch.object(m,"possible",return_value=[[1]]*5), patch.object(m,"recover",return_value=[1]*5), \
             patch.object(m,"screen",side_effect=lambda w,f:min(3,f)),patch.object(m,"evaluate",return_value=95), \
             patch.object(m,"plan",return_value=(100,"B")):
            # Only a nonempty string is a plan in this miniature fixture.
            m.evaluate.side_effect=lambda t,w:95 if w=="A" else None
            r=m.grade(doc)
            self.assertEqual(r["profile"],dict(A=0,B=1,C=1,D=2,E=0))
            self.assertEqual(r["passed_tasks"],1)
            self.assertEqual(r["points"],4)
            self.assertEqual(sum(r["unattempted"].values()),56)

    def test_logs_and_limits(self):
        t=dict(length=5,events=[[1,0,1,3,1,3,0],[3,0,4,8,1,2,0],[2,0,0,5,4,1,0],[2,1,0,5,4,1,1]])
        self.assertEqual(m.recover(t),[3,2,3,2,25])
        t["events"].append([9,1,-1,10,5,0,0])
        self.assertEqual(m.recover(t),[0,0,0,5,0])
        for job in m.load("D.json"):
            opt,word=m.plan(job)
            self.assertEqual(opt,m.evaluate(job,word))
            self.assertIsNone(m.evaluate(job,word[:-1]))

    def test_distinguishable_with_public_machine(self):
        play=runpy.run_path(str(m.PACK/"player.py"))
        for group in play["GROUPS"]:
            word,_=m.probe(group)
            self.assertLessEqual(len(word),16)
            self.assertEqual(len({play["screen"](word,f) for f in [0]+group}),5)

    def test_partial_identification(self):
        sizes=[len(values) for reel in m.load("A.json") for values in m.possible(reel)]
        self.assertEqual(len(sizes),20)
        self.assertGreaterEqual(min(sizes),1)
        self.assertGreater(max(sizes),1)
        self.assertIn(1,sizes)
