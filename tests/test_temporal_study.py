"""Invariants for matched sampling experiments and diagnostic replays."""
from pathlib import Path
import runpy
import unittest

from rdma_metrics import SIGNAL_MODES

LAB = Path(__file__).resolve().parents[1]
study = runpy.run_path(str(LAB / "summarize-temporal-study.py"))
trace_events = runpy.run_path(str(LAB / "trace-temporal-pulses.py"))["trace_events"]


class TemporalStudyTest(unittest.TestCase):
    def rows(self):
        return [dict(scenario="pulse64", size_mib=16, stride=k, mode=mode, seed=21,
                     opportunities=5, triples=5, three_ce=3, spaced=4, both=2,
                     run_weights=6, run_strong_cuts=cuts, primary_us=10, sha256="sim",
                     input_sha256="inputs", fct_sha256="trace")
                for k in (1, 2) for mode, cuts in zip(SIGNAL_MODES, (0, 3, 4, 2))]

    def test_matched(self):
        self.assertEqual(len(list(study["aggregate"](self.rows()))), 8)

    def test_invalid_or_unmatched_runs(self):
        cases = [(0, "triples", 4), (1, "both", 1), (3, "run_strong_cuts", 3),
                 (4, "fct_sha256", "different"), (5, "input_sha256", "different")]
        for index, field, value in cases:
            rows = self.rows()
            rows[index][field] = value
            with self.assertRaises(ValueError):
                list(study["aggregate"](rows))
        for rows in (self.rows()[:-1], self.rows() + self.rows()[:1]):
            with self.assertRaises(ValueError):
                list(study["aggregate"](rows))

    def test_pulse_boundary_and_route(self):
        text = "[eecn-route] 100,0,8,10000,0,2,20,6\n"
        for now in (32000, 65000, 96000):
            text += f"[eecn-ack] {now},0,8,10000,2,4,1,1\n"
        text += "[eecn-joint] 96000,0,8,10000,2,4,1,8,1,0.25\n"
        event, = trace_events(text, 64, 21)
        self.assertEqual((event["spine"], event["strong"], event["after_restore"]), (25, 1, 1))
        self.assertEqual(trace_events(text.replace("65000,0,8,10000,2,4,1,1", "65000,0,8,10000,2,4,0,1"),
                                      64, 21)[0]["strong"], 0)
