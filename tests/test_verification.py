"""Check send-generation eligibility and the arrival-order control."""
from pathlib import Path
import runpy
import unittest

audit = runpy.run_path(str(Path(__file__).resolve().parents[1] / "summarize-verification.py"))["audit"]


class AuditTest(unittest.TestCase):
    def setUp(self):
        self.row = dict(scenario="pulse64", seed=26, mode="ecn-verify", run_strong_cuts=1)
        self.text = ("[ecn-trials] started=1 delayed=1 accepted=2 enough=1\n"
                     "[ecn-verify] 32000,0,5,101,2,3,2,1,1,0,0,0,0,0.6,8,4\n"
                     "[ecn-verify] 96000,0,5,101,2,3,4,1,0,1,1,2,2,0.6,4,1\n")

    def test_later_generation_and_restore(self):
        self.assertEqual(len(audit(self.text, self.row)), 1)
        self.assertEqual(self.row["after_restore"], 1)
        self.assertEqual(self.row["old_trigger"], 0)

    def test_reject_old_and_out_of_window(self):
        for a, b in (("3,4,1", "3,2,1"), ("96000", "95999"), ("96000", "288001"),
                     ("2,2,0.6", "4,2,0.6"), ("2,2,0.6", "2,1,0.6")):
            with self.assertRaises(ValueError):
                audit(self.text.replace(a, b), self.row)

    def test_arrival_includes_old_feedback(self):
        self.row["mode"] = "ecn-arrival"
        audit(self.text.replace("3,4,1", "3,2,1"), self.row)
        self.assertEqual(self.row["old_trigger"], 1)
