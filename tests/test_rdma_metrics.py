"""Regression checks for the two distinct stop times and the ablation counters."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from rdma_metrics import background_metrics, foreground_metrics


class BackgroundTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run_dir = Path(tmp.name)
        self.plan = [(0, 4, 1, 1, 40000), (1, 5, 2, 8, 40001)]
        self.lines = ["0b000001 0b000401 40000 65000 1000 1000 1500 100",
                      "0b000101 0b000501 40001 65001 2000 8000 5000 100"]
        self.log = ("[background-foreground] time_ns=4000 planned=2 completed=1 acked=1000 remaining=2000 tx=1000\n"
                    "[background-sample] time_ns=9000 planned=2 completed=1 acked=1700 remaining=1300 tx=2000\n"
                    "[background-complete] time_ns=13000 planned=2 completed=2 acked=3000 remaining=0 tx=3050\n")

    def analyze(self, sample=9):
        (self.run_dir / "run.log").write_text(self.log)
        (self.run_dir / "fct.txt").write_text("\n".join(self.lines))
        return background_metrics(self.run_dir, self.plan, sample)

    def test_future_batch_and_partial_progress(self):
        r = self.analyze()
        self.assertEqual(r["bg_at_fg_qps"], 1)
        self.assertEqual(r["bg_sample_ack_bytes"], 1700)
        self.assertEqual(r["bg_extra_bytes"], 50)
        self.assertEqual(r["bg_p99_fct_us"], 5)
        self.assertEqual(r["experiment_end_us"], 13)

    def test_invalid_flow_records(self):
        originals = self.lines[:]
        for lines in (originals[:1], originals + originals[:1],
                      [originals[0], originals[1].replace("2000", "1000")]):
            self.lines = lines
            with self.assertRaises(ValueError):
                self.analyze()

    def test_sample_after_both_workloads(self):
        self.log = "\n".join(l for l in self.log.splitlines() if "-sample" not in l)
        with self.assertRaises(ValueError):
            self.analyze()
        self.assertEqual(self.analyze(15)["bg_sample_ack_bytes"], 3000)

    def test_foreground_partition_order(self):
        (self.run_dir / "topology.txt").write_text("header\nnodes\n0 1 200Gbps 0.000025ms 0\n")
        self.lines.insert(1, "0b000001 0b000101 10000 100 1000 1000 11996 100")
        self.log = self.log.replace("time_ns=4000", "time_ns=13001").replace(
            "time_ns=13000", "time_ns=13001")
        self.assertEqual(self.analyze()["bg_at_fg_qps"], 1)
        self.log = self.log.replace("time_ns=13001", "time_ns=13026")
        with self.assertRaises(ValueError):
            self.analyze()

    def test_reduction_boundaries(self):
        log = "[rdma-foreground] tx_bytes=110 decrease_checks=2 scaled_decreases=1"
        for mode in ("ecn-fixed-25", "ecn-gated-75", "eecn-joint", "ecn-hard", "ecn-persist", "ecn-duration", "ecn-span"):
            self.assertEqual(foreground_metrics(log, mode, 100)["run_cross_extra_bytes"], 10)
        for mode in ("ecn-fixed-100", "ecn-gated-100", "eecn-joint-lb", "random-rr"):
            with self.assertRaises(ValueError):
                foreground_metrics(log, mode, 100)
