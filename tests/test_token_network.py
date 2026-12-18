"""Optional integration tests against the actual SimAI binary."""

import csv
import unittest
from token_moe.runner import ROOT, execute, verify, resolve


def rows(d, name):
    with (d / (name + ".csv")).open() as f:
        return list(csv.DictReader(f))


@unittest.skipUnless((ROOT / "SimAI/bin/SimAI_simulator").is_file(), "build SimAI first")
class Network(unittest.TestCase):
    def case(self, profile="G1", n=8, b=1, k=4, r=1, **options):
        d = execute(
            resolve(world_size=n, profile=profile, tokens_per_rank=b, top_k=k, rounds=r, **options)
        )
        v = verify(d)
        self.assertEqual(v["status"], "PASS", str((v, d)))
        return d

    def test_semantics(self):
        pxn = self.case()
        delayed = self.case(delayed_rank=5, delay_ns=3000)
        direct = self.case(transport="direct")
        mixed = self.case("GM", 12, transport="mixed")
        self.assertEqual(len(rows(self.case("GL"), "chunks")), 0)
        self.assertEqual(len(rows(direct, "chunks")), 4)
        self.assertEqual({x["mode"] for x in rows(mixed, "chunks")}, {"direct", "pxn"})
        normal = rows(pxn, "chunks")
        self.assertEqual([x["bytes"] for x in normal], ["7208", "7176"])
        self.assertEqual(
            int(rows(delayed, "chunks")[1]["post_ns"]) - int(normal[1]["post_ns"]), 3000
        )
        self.assertEqual(rows(pxn, "results")[0]["value"], "15")

    def test_rotation_and_mtu(self):
        traces = []
        for p, expected in [("M2", [8, 8, 8, 4]), ("M3", [7] * 4)]:
            d = self.case("G2", b=7, k=8, r=4, policy=p)
            chunks = [x for x in rows(d, "chunks") if x["stage"] == "D"]
            planes = [0] * 4
            for x in chunks:
                planes[int(x["plane"])] += int(x["bytes"])
            self.assertEqual(planes, [7240 * x for x in expected])
            traces.append([x for x in chunks if x["round"] == "0"])
            rx = [
                int(x["t_ns"])
                for x in rows(d, "token_events")
                if x["event"] == "D_rx" and x["round"] == "0" and int(x["token_idx"]) < 2
            ]
            self.assertLess(rx[0], rx[1])
        self.assertEqual(*traces)

    def test_cyclic(self):
        d = self.case("G3", 64, k=3, policy="S4", scan_channels=1, window_per_rank=1)
        sent = sorted(rows(d, "chunks"), key=lambda x: int(x["first_tx_ns"]))
        self.assertEqual(
            [
                int(next(x for x in sent if x["src"] == str(a) and x["stage"] == "D")["dst"]) // 8
                for a in (0, 8, 16, 24)
            ],
            [1, 2, 3, 0],
        )

    def test_isolation(self):
        opts = resolve(
            world_size=8, profile="G2", tokens_per_rank=7, top_k=8, rounds=4, policy="MF"
        )
        faults = [
            (t, "Fplane", -1, -1, 3, event, epoch)
            for t, event, epoch in [
                (1257, "isolate", 1),
                (10000, "probe", 2),
                (11000, "rebuild", 3),
                (12000, "healthy", 4),
                (13000, "isolate", 1),
            ]
        ]
        d = execute(opts, faults)
        self.assertEqual(verify(d)["status"], "PASS")
        x = next(
            x
            for x in rows(d, "chunks")
            if x["stage"] == "D" and x["round"] == "0" and x["chunk_index"] == "3"
        )
        self.assertEqual(x["plane"], "0")
        self.assertIn("ignored", {x["event"] for x in rows(d, "recovery")})
        self.assertIn("reuse", {x["event"] for x in rows(d, "recovery")})
        timeout = execute(opts, [(1000, "Fall", -1, -1, -1, "isolate", 1)])
        self.assertEqual(verify(timeout)["status"], "TIMEOUT")
        self.assertEqual(len(rows(timeout, "chunks")), 0)
