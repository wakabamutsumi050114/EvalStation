"""One no-key, no-network first-run example using the real quick grader."""
from __future__ import annotations

import json

from . import quick
from .gateway import Halt

# A fixed expected response, independent of the generator's output.
FIXTURE = {
    "paper": "N1-260415", "orders": ["J", "B", "A", "G"],
    "finish": [13, 10, 17, 26], "stock": [2, 0, 2, 2], "rule": [5, 7, 3, 5],
}


def run() -> dict:
    _, expected = quick.make("260415")
    good = quick.grade(expected, json.dumps(FIXTURE))
    partial = quick.grade(expected, json.dumps(dict(FIXTURE, stock=[1, 1, 1, 1])))
    try:
        quick.grade(expected, json.dumps(dict(FIXTURE, paper="N1-260416")))
        rejected = False
    except Halt as error:
        rejected = error.code == "FORMAT"
    passed = good["parts"] == [25] * 4 and good["total"] == 100 and partial["total"] == 75 and rejected
    return {
        "schema": 1, "mode": "offline-fixture", "passed": passed,
        "paper": good["paper"], "sample_score": good["total"], "partial_sample_score": partial["total"],
        "wrong_paper_rejected": rejected, "model_calls": 0, "api_key_used": False, "real_sandbox": False,
        "next": "Start-Here.html",
    }
